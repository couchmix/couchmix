"""Connection-scoped itch transactions. Only public games cross the library boundary."""

import base64
from contextlib import closing
from dataclasses import dataclass, field, replace
import hashlib
import re
import secrets
import threading
import time

from library import itch, itch_directory, itch_store
from library.github import ReleaseError
from library.itch_player import Player, guarded
from library.registry import parts
from library.store import MissingGame
from runner import hardware as runner_hardware
from supervisor import itch_config
from supervisor.itch_credentials import Credentials
from supervisor.parental import DENIED, identity

COMMANDS = {"itch_account", "itch_start", "itch_cancel", "itch_confirm", "itch_disconnect", "itch_recheck"}
ACTIONS = {"connect", "buy", "install", "demo", "update", "recheck"}


class Canceled(Exception):
    pass


def failure(exc, directory):
    # Never pass through URLs, response bodies, JSON errors, OAuth data or tracebacks.
    if isinstance(exc, ReleaseError):
        result = dict(error=exc.kind, detail=exc.detail)
        if exc.kind in ("catalog_expired", "catalog_refresh"):
            result["itch_generation"] = directory.state.generation
        return result
    if isinstance(exc, TimeoutError):
        return dict(error="expired", detail="This request expired. Start again on the TV.")
    if isinstance(exc, OSError):
        return dict(error="offline", detail="Check the console's connection and try again.")
    return dict(error="itch_unavailable", detail="Could not verify this itch.io request. Please try again.")


def elapsed():
    return time.clock_gettime(time.CLOCK_BOOTTIME) if hasattr(time, "CLOCK_BOOTTIME") else time.monotonic()


def asking_price(row):
    """Only positive minimum prices can lead to checkout. Never infer file access."""
    value = row.get("price")
    return value if value and re.search("[1-9]", value) else None


@dataclass(eq=False)
class Operation:
    conn: object
    profile: str | None  # None for Guest
    revision: str | None
    request: int | None
    gid: str | None
    expected: dict | None
    epoch: int
    action: str
    name: str = ""
    state: str = "checking"
    signal: threading.Event = field(default_factory=threading.Event)
    deadline: float = 0
    purchasing: bool = False
    confirmed: bool = False
    manual: bool = False
    downloading: bool = False
    previous: str | None = None


class ItchService:
    def __init__(self, library):
        self.library, self.sup, self.store = library, library.sup, library.store
        self.games = self.store.itch
        self.credentials = Credentials(self.store)
        self.player = Player()
        self.device_poll_scale = 1
        self.active = None
        self.pages = {}
        self.checks = set()
        self.epoch = 0
        self.updates = {}
        self.poll_intervals = (5, 5, 10, 15, 20, 30)
        self.games.directory.changed = self.changed
        self.catalog_active = False
        self.catalog_wake = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="itch-catalog", daemon=True)
        self.poll_thread = threading.Thread(target=self._poll_loop, name="itch-poller", daemon=True)
        self.thread.start()
        self.poll_thread.start()

    @property
    def pilot(self):
        return bool(itch_config.CLIENT_ID)

    def permitted(self, conn):
        policy = getattr(self.sup, "parental", None)
        return (not policy or not policy.enabled or policy.owner is conn and conn is not None)

    def _revision(self, profile):
        link = self.credentials.get(profile, metadata_only=True)
        return link.revision if link else None

    def _new(self, conn, msg, action):
        profile = self.store.active
        expected = msg.get("catalog_identity")
        return Operation(conn, profile, self._revision(profile), msg.get("request_id"), msg.get("id"),
                         expected.copy() if isinstance(expected, dict) else expected,
                         self.epoch, action, msg.get("operation", ""))

    def _valid(self, op):
        return (not self.library.poll_stop.is_set() and self.epoch == op.epoch
                and self.store.active == op.profile and self.permitted(op.conn)
                and (op.conn is None or op.conn in self.sup.clients)
                and self._revision(op.profile) == op.revision)

    def _check(self, op):
        with self.sup.lock:
            if self.active is not op or not self._valid(op):
                raise Canceled()
            if op.deadline and elapsed() >= op.deadline:
                # This guard can run inside the HTTP adapter. Its socket
                # timeout handler must not turn an expired QR into a retry.
                raise ReleaseError("expired", "This request expired. Start again on the TV.")
            if op.gid:
                self.games.expected(op.gid, op.expected, checkout=op.purchasing, advance=True)
                if self.sup.running_game_id() == op.gid:
                    raise ReleaseError("running", "Close this game first.")
                if self.sup.updates.blocked():
                    raise ReleaseError("system_update", "Wait for the system update to finish.")

    def _emit(self, op, state, **data):
        with self.sup.lock:
            self._check(op)
            op.state = state
            if state == "done" or state == "connected" and not data["continuing"]:
                self._finish(op)
            self.sup.reply(op.conn, dict(event="itch", operation=op.name, state=state, **data))

    def _finish(self, op):
        """Retire the operation under the same lock as its terminal reply.

        For a canceled transfer the worker retains the install slot until it
        has actually unwound staging. Never release a later transfer's slot.
        """
        if self.active is op:
            self.active = None
        if op.downloading:
            op.downloading = False
            self.library.installing.pop(op.gid, None)
            self.library.changed()

    def cancel(self, conn=None, *, keep_download=False):
        """Called under the supervisor lock, also on sleep, profile changes and relock."""
        op = self.active
        if conn is None:
            # Entering a game or blanking an unrestricted screen ends any QR
            # session. Only an already authorized transfer may keep running.
            preserve = keep_download and op and op.downloading and self._valid(op)
            self.epoch += 1
            self.updates.clear()
            self.pages.clear()
            if preserve:
                op.epoch = self.epoch
                return
        else:
            self.pages.pop(conn, None)
        if op and (conn is None or op.conn is conn):
            self.active = None
            op.signal.set()
            if op.downloading and op.gid:
                self.sup.cancel_prepare(reason="cancelled", gid=op.gid)

    def close_page(self, conn):
        self.pages.pop(conn, None)
        op = self.active
        if op and op.conn is conn and not op.downloading:
            self.cancel(conn)

    def interrupt(self, kind, detail):
        """End a flow from another socket or background job. Notify only its owner."""
        op = self.active
        if not op:
            return
        if op.conn in self.sup.clients and self.permitted(op.conn) and op.profile == self.store.active:
            if op.downloading:
                self.sup.reply(op.conn, dict(event="download", id=op.gid, state="failed",
                               updating=bool(op.previous), error=dict(kind=kind, detail=detail)))
            self.sup.reply(op.conn, dict(event="itch", operation=op.name, state="error",
                           error=kind, detail=detail))
        self.cancel(op.conn)

    def changed(self, generation):
        with self.sup.lock:
            op = self.active
            notice = dict(event="catalog_changed", provider="itch", catalog_generation=generation)
            if op and op.expected and "generation" in op.expected:
                try:
                    self.games.expected(op.gid, op.expected, checkout=op.purchasing, advance=True)
                except ReleaseError as exc:
                    if exc.kind == "catalog_expired":
                        # Give the open page the new generation before closing
                        # checkout. The ensuing reload must use that generation.
                        self.sup.broadcast(notice)
                        self.interrupt(exc.kind, exc.detail)
                        return
                    self.interrupt(exc.kind, exc.detail)
            self.sup.broadcast(notice)

    def _loop(self):
        directory = self.games.directory
        generation, fresh = directory.freshness()
        while not self.library.poll_stop.is_set():
            try:
                if self.catalog_active or getattr(getattr(self.sup, "args", None), "scope", False):
                    current, eligible = directory.freshness()
                    if current == generation and fresh != eligible:
                        directory.notify()
                    generation, fresh = current, eligible
                    directory.refresh_background()
            except Exception:
                if not self.library.poll_stop.is_set():
                    self.sup.events.write("itch_refresh_error")
            finally:
                self.store.close()
            self.catalog_wake.wait(5)
            self.catalog_wake.clear()

    def _poll_loop(self):
        delay = 60
        while not self.library.poll_stop.wait(delay):
            try:
                self.poll_once()
            except Canceled:
                pass
            except Exception:
                if not self.library.poll_stop.is_set():
                    self.sup.events.write("itch_update_poll_error")
            finally:
                self.store.close()
            delay = self.library.poll_spacing

    def poll_once(self):
        with self.sup.lock:
            owner = getattr(getattr(self.sup, "parental", None), "owner", None)
            if self.active or not self.permitted(owner) or self.library.installing:
                return
            gid = self.games.next_check(self.library.poll_interval)
            if not gid or gid in self.checks:
                return
            op = self._new(owner, {"id": gid}, "poll")
        game = self.store.game(gid)
        started = time.time()
        row = None
        try:
            row = self.games.live(gid, None, editions=(game["itch_release"]["edition"],))
            if self.pilot and op.revision:
                with guarded(lambda: self._guard(op)):
                    self._details(op, game, row)
        except Canceled:
            raise
        except Exception as exc:
            # Rotate past failures, but retry network errors at the next poll
            # opportunity instead of treating them as a successful check.
            transient = isinstance(exc, OSError) or (
                isinstance(exc, ReleaseError) and exc.kind in ("offline", "server", "rate_limit", "busy"))
            retry = started + self.library.poll_spacing if transient else None
            self.games.observed(game, row, started, retry_at=retry)
            if isinstance(exc, ReleaseError):
                self._invalidate(op, exc)
                return
            raise
        self.games.observed(game, row, started)

    def _invalidate(self, op, exc):
        if isinstance(exc, ReleaseError) and exc.kind == "itch_auth":
            with self.sup.lock:
                if self._valid(op) and op.revision and self.credentials.invalidate(op.profile, op.revision):
                    # An active request reports its own failure in _run. A
                    # concurrent check must first close any superseded QR.
                    if self.active is not op:
                        self.interrupt("itch_auth", "Reconnect this profile to itch.io.")
                    self.updates.clear()
                    op.revision = self._revision(op.profile)
                    if op.action in ("page", "check"):
                        return True  # Deliver the scoped failure before refreshing the library.
                    self.library.changed()
        return False

    def command(self, cmd, msg, conn):
        if not self.permitted(conn):
            return DENIED
        common = {"cmd", "t", "request_id"}
        names = common | ({"operation"} if cmd not in ("itch_account", "itch_disconnect") else set())
        if cmd == "itch_start":
            names |= {"action", "id", "catalog_identity"}
        if msg.keys() - names or "request_id" in msg and type(msg["request_id"]) is not int:
            return {"ok": False, "error": "bad_request"}
        if cmd in ("itch_account", "itch_disconnect"):
            profile = self.store.active
            if cmd == "itch_disconnect":
                self.interrupt("itch_auth", "Reconnect this profile to itch.io.")
                self.cancel()
                self.credentials.disconnect(profile)
                self.library.changed()
            link = self.credentials.get(profile, metadata_only=True)
            return dict(ok=True, profile=profile, request_id=msg.get("request_id"), enabled=self.pilot,
                        connected=bool(link and link.connected), username=link.username if link else None)
        name = msg.get("operation")
        if not isinstance(name, str) or not re.fullmatch("[0-9a-f]{16,64}", name):
            return dict(ok=False, error="bad_request")
        op = self.active
        same = op is not None and op.conn is conn and op.name == name
        if cmd != "itch_start":
            if not same or not self._valid(op):
                return dict(ok=False, operation=name, error="expired")
            if cmd == "itch_cancel":
                self.cancel(conn)
            elif cmd == "itch_confirm" and op.state in ("replace", "confirm_update"):
                op.state = "checking"
                op.confirmed = True
                op.signal.set()
            elif cmd == "itch_recheck" and op.state in ("checkout", "recovery"):
                op.manual = True
                op.signal.set()
            else:
                return dict(ok=False, operation=name, error="bad_request")
            return dict(ok=True, operation=name)
        if not self.pilot or msg.get("action") == "buy" and not itch_config.BUY_INSTALL:
            return dict(ok=False, operation=name, error="itch_disabled", detail="itch.io installs are not enabled.")
        if self.store.active is None:
            return dict(ok=False, operation=name, error="guest", detail="Switch to a profile to use itch.io.")
        if op:
            if (same and self._valid(op) and msg.get("action") == op.action and msg.get("id") == op.gid
                    and msg.get("request_id") == op.request and msg.get("catalog_identity") == op.expected):
                return dict(ok=True, operation=name)
            return dict(ok=False, operation=name, error="busy", detail="Finish the current itch.io request first.")
        action, gid = msg.get("action"), msg.get("id")
        if not isinstance(action, str) or action not in ACTIONS or (
                gid is None and (action != "connect" or "catalog_identity" in msg)):
            return dict(ok=False, operation=name, error="bad_request")
        op = self._new(conn, msg, action)
        if gid is not None:
            page = self.pages.get(conn)
            if (parts(gid)[0] != "itch" or not page or type(op.request) is not int
                    or page.request != op.request or page.gid != gid
                    or page.expected != op.expected or not self._valid(page)):
                return dict(ok=False, operation=name, error="expired", detail="Reopen this game to continue.")
            self.games.expected(gid, op.expected)
            if gid in self.library.installing or gid == self.sup.running_game_id():
                return dict(ok=False, operation=name, error="running", detail="Close the game or wait for its install.")
            op.previous = self._installed(gid).get("asset_id")
        if not self.library.slots.acquire(blocking=False):
            return dict(ok=False, operation=name, error="busy")
        self.active = op
        self.library.pool.submit(self._run, op)
        return dict(ok=True, operation=name)

    def _installed(self, gid):
        try:
            return self.store.game(gid)
        except MissingGame:
            return {}

    def page(self, msg, conn, checking=False):
        op = self._new(conn, msg, "check" if checking else "page")
        if checking:
            if op.gid in self.checks:
                return None
            self.checks.add(op.gid)
        else:
            current = self.active
            if current and current.conn is conn and not current.downloading and (
                    current.gid != op.gid or current.request != op.request):
                self.cancel(conn)
            self.pages[conn] = op
        return op

    def _page_valid(self, op):
        if not self._valid(op) or op.action == "page" and self.pages.get(op.conn) is not op:
            raise Canceled()
        self.games.expected(op.gid, op.expected)

    def _guard(self, op):
        with self.sup.lock:
            if op.name:
                self._check(op)
            else:
                self._page_valid(op)

    def _decorate(self, op, tile):
        policy = getattr(self.sup, "parental", None)
        if policy and tile.get("asset_id"):
            policy.tile(tile)
        self.library.attach_hardware_compat(tile)
        if ((tile.get("hardware_compat") or {}).get("status") == "incompatible"
                and tile.get("state") != "installed" and isinstance(tile.get("itch_actions"), list)):
            tile["itch_actions"] = [a for a in tile["itch_actions"] if a not in ("demo", "install", "buy")]
        if self.active and self.active.conn is op.conn and op.gid in self.library.installing:
            tile["download"] = self.library.installing[op.gid]

    def detail(self, op):
        try:
            self._detail(op)
        finally:
            if op.action == "check":
                with self.sup.lock:
                    self.checks.discard(op.gid)

    def _detail(self, op):
        result = dict(id=op.gid, request_id=op.request)
        sent = invalidated = False
        try:
            installed = self._installed(op.gid)
            if op.action == "page":
                row = self.games.expected(op.gid, op.expected)
                if installed:
                    tile = self.store.summary(installed, detail=True)
                elif "title" in row:
                    tile = itch_directory.tile(row, op.expected["generation"])
                else:
                    tile = itch_directory.tile(self.games.live(op.gid, op.expected, refresh=False))
                tile.update(direct=bool(op.expected and "generation" not in op.expected),
                            catalog_identity=op.expected, itch_actions=[])
                with self.sup.lock:
                    self._page_valid(op)
                    self._decorate(op, tile)
                    self.sup.reply(op.conn, dict(reply_to="game", ok=True, game=tile, **result))
                    sent = True
            started = time.time()
            editions = ("full",) if installed.get("itch_release", {}).get("edition") == "full" else ("full", "demo")
            row = self.games.live(op.gid, op.expected, refresh=not sent, editions=editions)
            with guarded(lambda: self._guard(op)):
                tile = self._details(op, installed, row)
            if installed:
                self.games.observed(installed, row, started)
            result.update(ok=True, game=tile)
        except Canceled:
            result.update(ok=False, error="expired")
        except Exception as exc:
            invalidated = self._invalidate(op, exc)
            result.update(ok=False, **failure(exc, self.games.directory))
        with self.sup.lock:
            if self._valid(op) and (op.action != "page" or self.pages.get(op.conn) is op):
                if result["ok"]:
                    self._decorate(op, result["game"])
                if sent:
                    self.sup.reply(op.conn, dict(event="itch_detail", **result))
                else:
                    self.sup.reply(op.conn, dict(reply_to="check_update" if op.action == "check" else "game", **result))
            elif not sent and op.conn in self.sup.clients:
                self.sup.reply(op.conn, dict(reply_to="check_update" if op.action == "check" else "game",
                               ok=False, error="expired", request_id=op.request))
            if invalidated:
                self.library.changed()

    def _account(self, op):
        with self.sup.lock:
            if not self._valid(op):
                raise Canceled()
            link = self.credentials.get(op.profile)
        if not link or not link.connected:
            return None
        account, username = self.player.profile(link.token)
        if account != link.account_id:
            raise ReleaseError("account_mismatch", "Reconnect the itch.io account for this profile.")
        return replace(link, username=username)

    def _target(self, row, edition, release=None):
        order = [self.store.client.arch, "web"]
        if release and release["edition"] == edition:
            order.insert(0, release["arch"])
        for arch in order:
            channel = itch.channel(arch, edition)
            if channel in row["channels"]:
                return channel
        return None

    def _access(self, op, link, row, channel):
        with self.sup.lock:
            if op.name:
                self._check(op)
            else:
                self._page_valid(op)
        access = self.player.access(link, row["game_id"], channel)
        if access.build and access.build.version != row["channels"][channel]:
            raise ReleaseError("processing", "This release is still being published. Check again later.")
        return access

    def _details(self, op, installed, row):
        release = installed.get("itch_release")
        game = self.store.summary(installed, detail=True) if installed else itch_directory.tile(row)
        game.update(catalog_identity=op.expected, direct=bool(op.expected and "generation" not in op.expected),
                    project=row["project"], creator=row["project"].split("/")[0], itch_actions=[])
        if not self.pilot:
            game["itch_note"] = "itch.io installs are not enabled on this console."
            return game
        if op.profile is None:  # Each itch.io account belongs to a profile. Guest has none.
            game["itch_note"] = ("Switch to a profile to check itch.io for updates." if installed
                                 else "Switch to a profile to install this game from itch.io.")
            return game
        actions = game["itch_actions"]
        link = self._account(op)

        def available(channel):
            try:
                return self._access(op, link, row, channel)
            except ReleaseError as exc:
                if exc.kind not in ("processing", "missing_upload", "unsupported_arch"):
                    raise
                game["itch_note"] = exc.detail
                return None

        if release:
            channel = self._target(row, release["edition"], release)
            if channel and link:
                access = available(channel)
                build = access and access.build
                if build:
                    action = itch_store.compare(release, build)
                    needed = action != "current"
                    game.update(update_needed=needed, latest_tag=build.version,
                                update=dict(state="available" if needed else "up_to_date", version=build.version))
                    if needed:
                        actions.append("update")
                    with self.sup.lock:
                        self._page_valid(op)
                        self.updates[op.gid] = (op.profile, op.revision, installed["asset_id"], needed)
                        if op.action in ("check", "poll"):
                            self.library.changed()
            if not link:
                actions.append("connect")
            elif not channel:
                game["itch_note"] = "The installed edition has no compatible published update."
            if release["edition"] == "full" or op.action == "poll":
                return game
        full = self._target(row, "full")
        demo = self._target(row, "demo")
        if demo and not installed:
            actions.append("demo")
        if full:
            access = available(full) if link else None
            if access and access.build:
                actions.append("install")
            elif access and access.owned:
                actions.append("recheck")
                game["itch_note"] = "A key exists. Check the file or claim it from your itch.io library."
            elif link and not access:
                actions.append("recheck")
            elif not asking_price(row):
                actions.append("recheck" if link else "install")
                game["itch_note"] = "Check file access with itch.io. This won't start a purchase."
            elif itch_config.BUY_INSTALL:
                if not op.expected or "generation" not in op.expected or self.games.directory.freshness()[1]:
                    actions.append("buy")
                    game["price"] = row["price"]
                else:
                    game["itch_note"] = "Refresh Discover to buy this game."
            else:
                game["itch_note"] = "Purchases are not enabled on this console."
        if not link and "connect" not in actions:
            actions.append("connect")
        if not actions:
            actions.append("recheck")
            game.setdefault("itch_note", "No compatible game file is available.")
        return game

    def _confirm(self, op, state, **data):
        with self.sup.lock:
            op.signal.clear()
            op.confirmed = False
            self._emit(op, state, **data)
        while not op.signal.wait(1):
            self._check(op)
        with self.sup.lock:
            self._check(op)
            if not op.confirmed:
                raise Canceled()
            op.signal.clear()

    def _poll_device(self, op, auth):
        delay = auth.interval
        while True:
            # Start the interval after each response, even if the poll blocked.
            wait = max(delay * self.device_poll_scale, self.player.retry_at - self.player.clock())
            until = min(op.deadline, elapsed() + wait)
            while elapsed() < until and not op.signal.wait(min(1, max(0, until - elapsed()))):
                self._check(op)
            self._check(op)
            try:
                status, code = self.player.device_poll(itch_config.CLIENT_ID, auth.device_code)
            except ReleaseError as exc:
                if exc.kind == "rate_limit":
                    # Keep the slower cadence for the remainder of this login.
                    delay = min(60, delay * 2)
                elif exc.kind not in ("offline", "server", "busy"):
                    raise
                continue
            if status == "approved":
                return code
            if status == "denied":
                raise ReleaseError("declined", "Account connection declined. Your previous connection is unchanged.")
            if status == "expired":
                raise ReleaseError("expired", "This request expired. Start again on the TV.")

    def _pair(self, op, free=None):
        verifier = secrets.token_urlsafe(32)
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        auth = self.player.device_start(itch_config.CLIENT_ID, itch_config.SCOPES, challenge)
        lifetime = min(300, auth.expires_in)
        op.deadline = elapsed() + lifetime
        self._emit(op, "pairing", url=auth.verification_uri_complete, comparison=auth.user_code,
                   expires_at=int(time.time() + lifetime), free=free)
        code = self._poll_device(op, auth)
        self._check(op)
        # An exchange failure can never invalidate the existing link.
        try:
            new = self.player.exchange(code, verifier, itch_config.CLIENT_ID, itch_config.REDIRECT_URI,
                                       itch_config.SCOPES)
        except ReleaseError as exc:
            if exc.kind == "itch_auth":
                raise ReleaseError("itch_scope", "itch.io did not connect. Try signing in again.") from None
            raise
        self._check(op)
        old = self.credentials.get(op.profile, metadata_only=True)
        different = bool(old and old.account_id != new["account_id"])
        if different:
            # The grant was redeemed in time. Give the TV confirmation its own window.
            op.deadline = elapsed() + 300
            self._confirm(op, "replace", previous=old.username, username=new["username"])
        with self.sup.lock:
            self._check(op)
            link = self.credentials.save(op.profile, expected=op.revision, replace=different, **new)
            self.updates.clear()
            op.revision = link.revision
            # Only the explicitly continued operation can use the new link.
            self.pages.clear()
            op.deadline = 0
            self._emit(op, "connected", username=link.username, continuing=op.action != "connect")
            self.library.changed()
        return link

    def _checkout(self, op, link, row, channel, *, recovery=False):
        if not itch_config.BUY_INSTALL:
            raise ReleaseError("itch_disabled", "Purchases are not enabled on this console.")
        # The same project URL is shown for recovery and checkout.
        op.purchasing = True
        op.deadline = elapsed() + 300
        project = row["project"]
        target = dict(username=link.username, url=itch.project_url(project), expires_at=int(time.time()+300),
                      creator=project.split("/")[0], title=row["title"])
        if not recovery:
            self._emit(op, "checkout", price=row["price"], **target)
        else:
            self._emit(op, "recovery", **target,
                       detail=f"Sign in as @{link.username}, or claim the game from your receipt. "
                              "Check again without paying twice.")
        index = 0
        while True:
            with self.sup.lock:
                self._check(op)
                manual, op.manual = op.manual, False
                op.signal.clear()
            # Poll only the filtered keys until ownership changes or the player explicitly retries.
            if manual or self.player.keys(link, row["game_id"]):
                row = self.games.live(op.gid, op.expected, checkout=op.purchasing, advance=True, editions=("full",))
                if self._target(row, "full") != channel:
                    raise itch_store.changed()
                access = self._access(op, link, row, channel)
                if access.build:
                    op.purchasing = False
                    if op.action == "recheck":
                        return None
                    return access.build
                if manual or access.owned and not recovery:
                    self._emit(op, "recovery", **target,
                               detail=f"Sign in as @{link.username}, or claim the game from your receipt. "
                                      "Check again without paying twice.")
                    recovery = True
            delay = self.poll_intervals[min(index, len(self.poll_intervals)-1)]
            index += 1
            until = elapsed() + delay
            while elapsed() < until and not op.signal.wait(min(1, max(0, until-elapsed()))):
                self._check(op)

    def _perform(self, op):
        self._check(op)
        if op.action == "connect":
            self._pair(op)
            return
        game = self._installed(op.gid)
        if game.get("asset_id") != op.previous:
            raise itch_store.changed()
        installed = game.get("itch_release")
        if op.action == "recheck" and (not op.revision or installed and installed["edition"] == "full"):
            self._emit(op, "done")
            return
        if op.action == "update":
            if not installed:
                raise itch_store.changed()
            edition = installed["edition"]
        else:
            edition = "demo" if op.action == "demo" else "full"
            if installed and (installed["edition"] == "full" or edition == "demo"):
                raise ReleaseError("edition", "This game is already installed.")
        row = self.games.live(op.gid, op.expected, advance=True, editions=(edition,))
        if op.action in ("install", "demo", "buy", "update") and row.get("hardware"):
            profile = getattr(self.sup, "hardware_profile", None)
            if isinstance(profile, dict):
                compat = runner_hardware.evaluate(row.get("hardware"), profile)
                if compat["status"] == "incompatible":
                    raise ReleaseError(compat["reason"] or "hardware_graphics",
                                       compat["detail"] or "This game cannot run on this console.")
        channel = self._target(row, edition, installed)
        if not channel:
            if op.action == "recheck":
                self._emit(op, "done")
                return
            raise ReleaseError("unsupported_arch", "No compatible Couchmix build was published for this console.")
        self._check(op)
        link = self._account(op)
        if not link and op.action == "recheck":
            self._emit(op, "done")
            return
        if not link:
            free = "demo" if edition == "demo" else None
            link = self._pair(op, free)
            row = self.games.live(op.gid, op.expected, advance=True, editions=(edition,))
            if op.action in ("install", "demo", "buy", "update") and row.get("hardware"):
                profile = getattr(self.sup, "hardware_profile", None)
                if isinstance(profile, dict):
                    compat = runner_hardware.evaluate(row.get("hardware"), profile)
                    if compat["status"] == "incompatible":
                        raise ReleaseError(compat["reason"] or "hardware_graphics",
                                           compat["detail"] or "This game cannot run on this console.")
            if self._target(row, edition, installed) != channel:
                raise itch_store.changed()
        access = self._access(op, link, row, channel)
        build = access.build
        if op.action == "recheck" and (build or not access.owned or not itch_config.BUY_INSTALL):
            self._emit(op, "done")
            return
        if not build:
            if edition == "demo" or op.action == "update" or not asking_price(row):
                raise ReleaseError("denied", "This file is not available to this account. Check itch.io.")
            if op.action not in ("buy", "recheck") or not row.get("price"):
                raise ReleaseError("pending", "Check access or claim your purchase from your itch.io receipt.")
            build = self._checkout(op, link, row, channel, recovery=access.owned)
            if not build:
                self._emit(op, "done")
                return
        if itch_store.compare(installed, build) == "confirm":
            op.deadline = elapsed() + 300
            self._confirm(op, "confirm_update", detail=f"Change to {build.target} {build.version}? "
                          "The channel changed or this build may be older.")
        self._check(op)
        op.deadline = 0
        self._install(op, link, build, game)

    def _install(self, op, link, build, before):
        gid, updating = op.gid, bool(before)
        started = elapsed()
        last = 0

        def progress(state, got, total):
            nonlocal last
            now = elapsed()
            intermediate = state in ("downloading", "web_runtime") and got > 0 and got != total
            if intermediate and now - last < 0.25:
                return
            last = now
            status = dict(event="download", id=gid, state=state, updating=updating,
                          got=got, total=total, rate=int(got / max(now-started, 0.001)))
            with self.sup.lock:
                self._check(op)
                self.library.installing[gid] = status
                self.sup.reply(op.conn, status, droppable=intermediate)

        with self.sup.lock:
            self._check(op)
            if gid in self.library.installing:
                raise ReleaseError("busy", "An installation is already in progress.")
            policy = self.sup.parental
            approved = before and policy and policy.enabled and policy.approval(before) is not None
            op.downloading = True
            self._emit(op, "installing")
            progress("downloading", 0, 0)
        result = self.games.install(self.player, link, build, op.expected, previous=op.previous,
                                    check=lambda: self._check(op), publish=lambda: self.sup.lock, progress=progress,
                                    hardware_profile=getattr(self.sup, "hardware_profile", None))

        def prepare_progress(state, got, total):
            intermediate = got > 0 and got != total
            status = dict(event="download", id=gid, state=state, updating=updating,
                          got=got, total=total, rate=0)
            with self.sup.lock:
                self.library.installing[gid] = status
                if self.active is op and self._valid(op):
                    self.sup.reply(op.conn, status, droppable=intermediate)

        try:
            self.sup.prepare_shaders(
                gid,
                trigger="install",
                progress=prepare_progress,
                cancelled=lambda: not (self.active is op and self._valid(op)),
            )
        except Exception as exc:  # noqa: BLE001
            self.sup.events.write("prepare_failed", game=gid, trigger="install", reason="internal_error",
                                  detail=repr(exc))
        with self.sup.lock:
            self.updates.pop(gid, None)
            self.sup.failures.pop(gid, None)
            self.sup.save_failures(gid)
            if self.active is op and self._valid(op):
                event = dict(event="download", id=gid, state="installed", updating=updating, error=None)
                if approved and identity(before) != identity(result):
                    event.update(renew_approval=True, previous_notes=before.get("content_notes"))
                self.sup.reply(op.conn, event)
                self.sup.reply(op.conn, dict(event="itch", operation=op.name, state="done"))
            self._finish(op)

    def _run(self, op):
        try:
            with guarded(lambda: self._guard(op)):
                self._perform(op)
        except Canceled:
            pass
        except Exception as exc:
            self._invalidate(op, exc)
            with self.sup.lock:
                if self.active is op and self._valid(op):
                    error = failure(exc, self.games.directory)
                    if op.downloading:
                        self.sup.reply(op.conn, dict(event="download", id=op.gid, state="failed",
                                       updating=bool(op.previous),
                                       error=dict(kind=error["error"], detail=error["detail"])))
                    self.sup.reply(op.conn, dict(event="itch", operation=op.name, state="error", **error))
                self._finish(op)
        finally:
            with closing(self.store), self.sup.lock:
                self._finish(op)  # Canceled or failed before reaching a terminal reply.
            self.library.slots.release()
