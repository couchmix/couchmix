"""The supervisor's library socket commands. Network I/O runs off its control loop."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, closing
from pathlib import Path
import shutil
import sqlite3
import threading
import time

from library import catalog, web_runtime
from library.github import CHANNELS, ReleaseError
from library.registry import github_target, parts
from library.store import MissingGame, Store
from runner import hardware as runner_hardware, web_runtime_pins
from runner.manifest import Refused
from runner.saves import chmod_dirs_nofollow
from supervisor.parental import DENIED, identity
from supervisor.itch_service import COMMANDS as ITCH_COMMANDS, ItchService, failure as itch_failure
from library.itch_store import validate_identity

PROFILE_COMMANDS = {"profiles", "add_profile", "edit_profile", "set_profile", "delete_profile", "set_pad_profiles"}
LIBRARY_COMMANDS = PROFILE_COMMANDS | ITCH_COMMANDS | {
    "library", "game", "github_search", "github_cover", "dev_register", "download", "update", "check_update",
    "remove", "set_internet", "set_performance_mode", "clear_save", "clear_shared_save", "clear_data", "storage",
    "set_channel", "set_default_channel", "web_runtime", "install_web_runtime",
}
LIBRARY_MUTATIONS = LIBRARY_COMMANDS - {"profiles", "library", "game", "storage", "github_search", "github_cover",
                                        "check_update", "web_runtime", "itch_cancel", "itch_account"}
# Commands that name no game, or validate their own.
UNSCOPED = PROFILE_COMMANDS | {"library", "storage", "github_search", "dev_register", "set_default_channel",
                              "web_runtime", "install_web_runtime"}
ERRORS = (ValueError, OSError, sqlite3.Error, Refused)


class _PollDeferred(Exception):
    """The poller no longer has a slot for a follow-up request."""


def release_tag(tag):
    """A GitHub release tag the player picked: None for the channel's own."""
    if tag is None:
        return None
    if (
        not isinstance(tag, str)
        or not 0 < len(tag) <= 257
        or not tag.isprintable()
        or any(c.isspace() for c in tag)
        or "\\" in tag
        or any(part in ("", ".", "..") for part in tag.split("/"))
    ):
        raise ValueError("Invalid release tag.")
    return tag


def bad_request(detail, gid=None):
    return {"ok": False, "error": "bad_request", "detail": detail, "id": gid}


class LibraryService:
    def __init__(self, supervisor, home, *, poll_startup_delay=60, poll_spacing=600, poll_interval=8 * 3600):
        self.sup = supervisor
        self.store = Store(home)
        self.store.downloads.on_change = self.changed
        self.store.db.execute("""CREATE TABLE IF NOT EXISTS launch_failures (
            game TEXT PRIMARY KEY, count INTEGER NOT NULL, pending INTEGER NOT NULL)""")
        self.installing = {}
        self.failed_downloads = OrderedDict()
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="library")
        self.slots = threading.BoundedSemaphore(16)
        self.cover_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cover")
        self.cover_slots = threading.BoundedSemaphore(8)
        self.poll_spacing = poll_spacing
        self.poll_interval = poll_interval
        self.poll_stop = threading.Event()
        self.poll_thread = threading.Thread(target=self._poll_loop, args=(poll_startup_delay,),
                                            name="update-poller", daemon=True)
        self.poll_thread.start()
        directory = self.store.client.directory
        directory.changed = self.catalog_changed
        # Production consoles refresh at boot. Simulated consoles can install
        # an offline transport before the first discovery request.
        self.catalog_active = getattr(getattr(supervisor, "args", None), "scope", False)
        self.catalog_wake = threading.Event()
        self.itch = ItchService(self)
        self.catalog_thread = threading.Thread(target=self._catalog_loop, name="catalog", daemon=True)
        self.catalog_thread.start()

    def close(self):
        self.poll_stop.set()
        self.catalog_wake.set()
        self.itch.catalog_wake.set()
        with self.sup.lock:
            self.itch.cancel()
        self.itch.thread.join()
        self.itch.poll_thread.join()
        self.poll_thread.join()
        self.catalog_thread.join()
        self.cover_pool.shutdown(wait=True, cancel_futures=True)
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.store.close()

    def changed(self):
        self.sup.broadcast({"event": "library_changed"})

    def catalog_changed(self, generation):
        self.sup.broadcast({"event": "catalog_changed", "catalog_generation": generation})

    def _catalog_loop(self):
        directory = self.store.client.directory
        generation, fresh = directory.freshness()
        while not self.poll_stop.is_set():
            if self.catalog_active:
                try:
                    current, eligible = directory.freshness()
                    # Publication notifies on new generations. Also reevaluate
                    # unchanged snapshots on clock changes and expiry.
                    if current == generation and eligible != fresh:
                        directory.notify()
                    generation, fresh = current, eligible
                    directory.refresh_background()
                except Exception as exc:
                    if not self.poll_stop.is_set():
                        self.sup.events.write("catalog_refresh_error", error=str(exc))
            self.catalog_wake.wait(5)
            self.catalog_wake.clear()

    def _poll_loop(self, delay):
        while not self.poll_stop.wait(delay):
            try:
                self.poll_once()
            except Exception as exc:
                if not self.poll_stop.is_set():
                    self.sup.events.write("update_poll_error", error=repr(exc))
            delay = self.poll_spacing

    def _poll_candidate(self, claim=None):
        if self.poll_stop.is_set() or self.installing:
            return None
        return self.store.next_due(interval=self.poll_interval, spacing=self.poll_spacing, claim=claim)

    def poll_once(self):
        """Check all due games in one repository without starting a download."""
        try:
            candidate = self._poll_candidate()
            if not candidate:
                return
            repo, games = candidate

            def claim_request():
                if not self._poll_candidate(claim=candidate):
                    raise _PollDeferred

            def before_next_request():
                # A redirect or stable release outside the first page needs its own slot.
                wait_for = self.poll_spacing
                while True:
                    if self.poll_stop.wait(wait_for):
                        raise _PollDeferred
                    wait_for = self.store.poll_wait(spacing=self.poll_spacing)
                    if wait_for <= 0:
                        return

            checked_at = time.time()
            try:
                listed, checked_at = self.store.client.release_page(
                    repo, stable=any(channel == "stable" for _, channel in games), refresh=True,
                    before_next_request=before_next_request, claim_request=claim_request,
                )
            except _PollDeferred:
                return
            except ReleaseError as exc:
                if exc.kind in ("offline", "rate_limited"):
                    return
                listed = []
            except ValueError:
                listed = []
            changed = False
            for gid, channel in games:
                if self.poll_stop.is_set():
                    return
                found = self.store.client.select_release(gid, listed, channel=channel)
                changed |= self.store.record_check(gid, channel, found["selected"], now=checked_at)
            if changed:
                self.changed()
        finally:
            self.store.close()

    @contextmanager
    def write_run_state(self):
        # Window notification, wait and startup threads live for one game. Release their
        # thread-local SQLite handles after each infrequent history write.
        try:
            with self.store.db as db:
                yield db
        finally:
            self.store.close()

    def collect_dev_stages(self, gid):
        # The SSH publisher can replace the live folder while a game is running.
        # Its previous inode became eligible for deletion when the game exited.
        def collect():
            try:
                self.store.collect_dev_stages(gid)
            except OSError as exc:
                self.sup.events.write("dev_cleanup_failed", game=gid, detail=str(exc))
        self.pool.submit(collect)

    def dev_published(self, gid):
        # Registration has committed. A failure to clear old launch counters
        # must not tell either publisher that its deployment was rejected.
        self.sup.failures.pop(gid, None)
        try:
            self.sup.save_failures(gid)
        except (OSError, sqlite3.Error) as exc:
            self.sup.events.write("failure_reset_error", game=gid, detail=str(exc))
        self.changed()

    def set_failures(self, gid, count, pending):
        with self.write_run_state() as db:
            if count or pending:
                db.execute("INSERT OR REPLACE INTO launch_failures VALUES (?,?,?)", (gid, count, pending))
            else:
                db.execute("DELETE FROM launch_failures WHERE game=?", (gid,))

    def restore_failures(self):
        with self.store.db as db:
            db.execute("UPDATE launch_failures SET count=count+1,pending=0 WHERE pending=1")
            return dict(db.execute("SELECT game,count FROM launch_failures"))

    def publish_data(self, path, usage):
        self.store.downloads.publish(Path(path), usage)

    def forget_data_size(self, path):
        self.store.downloads.invalidate(Path(path))

    def clear_cache(self, path):
        chmod_dirs_nofollow(path)
        shutil.rmtree(path)

    def remember_players(self, players):
        choices = {p["key"]: p["profile"] for p in players if p["key"] and p["profile"]}
        if choices:
            try:
                with self.write_run_state():
                    self.store.set_pad_profiles(choices)
                self.sup.broadcast({"event": "profiles", **self.store.profile_command("profiles", {}, None)})
            except ERRORS:
                self.sup.events.write("pad_preferences_failed")

    def attach_hardware_compat(self, rec):
        """Evaluate manifest hardware requirements against the console profile."""
        if not isinstance(rec, dict):
            return rec
        profile = getattr(self.sup, "hardware_profile", None)
        if not isinstance(profile, dict):
            return rec
        compat = runner_hardware.evaluate(rec.get("hardware"), profile)
        rec["hardware_compat"] = compat
        gid = rec.get("id")
        if rec.get("state") == "installed" and isinstance(gid, str) and gid:
            if compat["status"] == "incompatible" or rec.get("performance_mode"):
                rec["suggest_performance_mode"] = False
            else:
                rel_id = str(rec.get("asset_id") or rec.get("tag") or "")
                try:
                    rec["suggest_performance_mode"] = self.store.suggest_performance_mode(gid, release_id=rel_id)
                except ERRORS:
                    rec["suggest_performance_mode"] = False
        return rec

    def record_performance(self, gid, summary, *, release_id="", performance_mode=False):
        with self.write_run_state():
            self.store.record_performance(gid, summary, release_id=release_id, performance_mode=performance_mode)

    def mark_started(self, gid, profile):
        with self.write_run_state():
            self.store.played(gid, started=True, profiles=profile if isinstance(profile, list) else [profile])

    def add_playtime(self, gid, seconds, profile):
        with self.write_run_state():
            self.store.played(gid, seconds=seconds, profiles=profile if isinstance(profile, list) else [profile])

    def command(self, cmd, msg, conn):
        gid = msg.get("id")
        is_itch = isinstance(gid, str) and gid.startswith("itch:")
        if cmd in ITCH_COMMANDS:
            try:
                return self.itch.command(cmd, msg, conn)
            except ReleaseError as exc:
                return dict(ok=False, operation=msg.get("operation"), **itch_failure(exc, self.itch.games.directory))
            except ERRORS:
                return dict(ok=False, error="bad_request", detail="Check the itch.io request and try again.",
                            operation=msg.get("operation"))
        if cmd == "game" and not is_itch:
            self.itch.close_page(conn)
        if is_itch and cmd in ("game", "check_update") and "request_id" in msg and type(msg["request_id"]) is not int:
            return bad_request("Invalid page request.", gid)
        if "catalog_identity" in msg:
            expected = msg["catalog_identity"]
            if is_itch:
                try:
                    validate_identity(gid, expected)
                except ValueError:
                    return bad_request("Invalid itch.io identity.", gid)
            elif (not isinstance(expected, dict) or expected.keys() != {"repo_id", "owner_id"}
                    or not all(catalog.numeric_id(i) for i in expected.values())):
                return bad_request("Invalid catalog identity.", gid)
        if cmd not in UNSCOPED:
            try:
                gid = ":".join(parts(gid))
            except ValueError as exc:
                return {"ok": False, "error": "bad_request", "detail": str(exc)}
            msg = {**msg, "id": gid}
        policy = getattr(self.sup, "parental", None)
        if policy and policy.restricted:
            if cmd == "game":
                if not policy.visible(gid):
                    return self.denied(cmd, msg)
            elif cmd not in ("profiles", "edit_profile", "set_profile", "set_pad_profiles",
                             "library", "storage", "web_runtime"):
                return DENIED
        try:
            if cmd in PROFILE_COMMANDS:
                old = self.store.active
                try:
                    game = self.sup.game
                    locked = {game.profile} if game else set()
                    if game and game.session:
                        locked.update(game.session.profiles)
                    result = self.store.profile_command(cmd, msg, self.sup.running_game_id(), locked_profiles=locked)
                finally:
                    # Deleting the active player can change the database even
                    # if cleanup of their save directory fails afterwards.
                    if self.store.active != old:
                        self.itch.cancel()
                        if policy:
                            policy.lock("profile")
                    if cmd == "delete_profile":
                        self.itch.credentials.cleanup()
                if cmd != "profiles" and result.get("ok", True):
                    self.sup.broadcast({"event": "profiles", **self.store.profile_command("profiles", {}, None)})
                    self.changed()
                return {"ok": True, **result}
            if cmd == "library":
                games = {g["id"]: self.attach_hardware_compat(policy.tile(g) if policy else g)
                         for g in self.store.games()}
                if policy and policy.restricted:
                    return {"ok": True, "games": [g for g in games.values() if policy.visible(g["id"], tile=g)],
                            "failures": policy.failures_for_player(), "parental": policy.state(),
                            "profile": self.store.active, "downloads": {}, "default_channel": self.store.default_channel()}
                for key, status in self.failed_downloads.items():
                    if key in games:
                        games[key]["download"] = status
                installing = {k: v for k, v in self.installing.items() if not k.startswith("itch:") or
                              self.itch.active and self.itch.active.conn is conn}
                for key, status in installing.items():
                    source, slug = parts(key)
                    repo, slug = github_target(key) if source == "github" else (None, "itch.io")
                    row = games.setdefault(key, {"id": key, "name": slug, "repo": repo,
                                                "source": source, "state": "downloading"})
                    row["download"] = status
                for key, (profile, revision, asset, needed) in self.itch.updates.items():
                    if (key in games and games[key].get("asset_id") == asset and profile == self.store.active
                            and self.itch.permitted(conn) and revision == self.itch._revision(profile)):
                        games[key]["update_needed"] = needed
                downloads = {**self.failed_downloads, **installing}
                return {"ok": True, "games": list(games.values()), "failures": dict(self.sup.failures),
                        "itch_enabled": True, "itch_pilot": self.itch.pilot,
                        "profile": self.store.active, "downloads": downloads,
                        "parental": policy.state() if policy else None,
                        "default_channel": self.store.default_channel()}
            if cmd == "set_default_channel":
                if msg.get("channel") not in CHANNELS:
                    return bad_request("The release channel must be stable or prerelease.")
                result = self.store.set_default_channel(msg["channel"])
                self.changed()
                return {"ok": True, **result}
            if cmd == "set_channel":
                # Only a preference: allowed before install, while playing or downloading.
                channel = msg.get("channel")
                if "channel" not in msg or (channel is not None and channel not in CHANNELS):
                    return bad_request("The release channel must be stable, prerelease or null.", gid)
                if not gid.startswith("github:"):
                    return bad_request("Only GitHub games have release channels.", gid)
                result = self.store.set_channel(gid, channel)
                self.changed()
                return {"ok": True, **result}
            if cmd == "web_runtime":
                pin = web_runtime_pins.ASSETS[self.store.client.arch]
                return {"ok": True, "release": web_runtime_pins.RELEASE, **pin,
                        "installed": self.store.web_runtime() is not None}
            if cmd == "install_web_runtime":
                stage = msg.get("stage")
                if not isinstance(stage, str) or not web_runtime.UPLOAD.fullmatch(stage):
                    return bad_request("Invalid runtime upload.")
                return self.submit(cmd, msg, conn)
            if cmd == "dev_register":
                key = self.store.register(msg.get("slug"), msg.get("title"), msg.get("pinned", False),
                                          generation=msg.get("generation"))
                self.dev_published(key)
                return {"ok": True, "game": key, "id": key}
            if cmd in ("game", "github_search", "github_cover", "check_update", "storage"):
                if (is_itch or msg.get("providers") is True) and not self.itch.permitted(conn):
                    if cmd != "game" or not policy.restricted:
                        return self.denied(cmd, msg)
                return self.submit(cmd, msg, conn)
            if self.sup.running_game_id() == gid:
                return {"ok": False, "error": "running", "detail": "Close this game first."}
            if gid in self.installing:
                return {"ok": False, "error": "downloading", "detail": "An installation is in progress."}
            if cmd in ("download", "update"):
                if not gid.startswith("github:"):
                    raise ValueError("Only GitHub games have release downloads.")
                try:
                    release_tag(msg.get("tag"))
                except ValueError as exc:
                    return bad_request(str(exc), gid)
                if cmd == "update":
                    self.store.game(gid)
                return self.submit(cmd, msg, conn)
            if cmd == "set_internet":
                if policy and self.sup.development.shared(gid):
                    return self.sup.development.set_internet(gid, msg.get("enabled"))
                result = self.store.set_internet(gid, msg.get("enabled"))
            elif cmd == "set_performance_mode":
                result = self.store.set_performance_mode(gid, msg.get("enabled"))
            else:
                result = getattr(self.store, cmd)(gid)
                if cmd == "remove":
                    if is_itch:
                        self.itch.updates.pop(gid, None)
                        active = self.itch.active
                        if active and active.gid == gid:
                            self.itch.interrupt("itch_changed", "The installed game was removed.")
                    self.failed_downloads.pop(gid, None)
                    self.sup.failures.pop(gid, None)
                    self.sup.save_failures(gid)
            self.changed()
            return {"ok": True, "id": gid, **result}
        except ERRORS as exc:
            return {"ok": False, "error": "library_error", "detail": str(exc), "id": gid}

    @staticmethod
    def denied(cmd, msg):
        # Match a late denial to its original page without returning private
        # metadata. A newer page may already be open when the reply arrives.
        if cmd == "game" and type(msg.get("request_id")) is int:
            return {**DENIED, "request_id": msg["request_id"]}
        return DENIED

    def submit(self, cmd, msg, conn):
        pool, slots = (self.cover_pool, self.cover_slots) if cmd == "github_cover" else (self.pool, self.slots)
        if not slots.acquire(blocking=False):
            return {"ok": False, "error": "busy", "detail": "Library is busy. Try again shortly.",
                    "id": msg.get("id"), "query": msg.get("query"), "ref": msg.get("ref"),
                    "request_id": msg.get("request_id")}
        install = cmd in ("download", "update")
        if install:
            status = {"event": "download", "id": msg["id"], "state": "downloading",
                      "updating": cmd == "update"}
            self.installing[msg["id"]] = status
            self.failed_downloads.pop(msg["id"], None)
            self.sup.broadcast(status)
        policy = getattr(self.sup, "parental", None)
        approved = None
        if policy and policy.enabled and install:
            rec = policy.installed(msg["id"])
            if policy.approval(rec) is not None:
                approved = rec
        local = bool(policy and policy.restricted)
        if (cmd in ("game", "check_update") and not local and msg["id"].startswith("itch:")):
            op = self.itch.page(msg, conn, checking=cmd == "check_update")
            if op is None:
                slots.release()
                return dict(ok=False, id=msg["id"], request_id=msg.get("request_id"), error="busy",
                            detail="Already checking for an update.")
            msg = {**msg, "_itch_page": op}
        else:
            msg = {**msg, "_itch_page": None}
        pool.submit(self.worker, cmd, msg, conn, slots,
                    local=local, before=approved)
        if install:
            return {"ok": True, "id": msg["id"]}
        return None

    def prepare_web_game(self, game):
        """The active slot can request a new pin after an OS upgrade.
        Run on the launch worker so the TV can still cancel or open Home."""
        installed = self.store.web_runtime()
        if game.session and not web_runtime.supports_sessions(installed):
            raise Refused("web_runtime_outdated", "Update Couchmix to play this multi-profile web game.")
        if installed:
            return installed
        last = 0

        def interrupted():
            with self.sup.lock:
                return bool(game.kill_reason or self.sup.game is not game)

        def progress(state, got, total):
            nonlocal last
            with self.sup.lock:
                if interrupted():
                    raise ReleaseError("cancelled", "Launch cancelled.")
                now = time.monotonic()
                if got and got != total and now - last < 0.25:
                    return
                if got:
                    last = now
                self.sup.broadcast({"event": "web_runtime", "game": game.game_id, "state": state,
                                    "got": got, "total": total}, droppable=0 < got < total)

        try:
            progress("web_runtime", 0, 0)
            runtime = self.store.ensure_web_runtime(progress=progress, interrupted=interrupted)
            progress("ready", 0, 0)
            return runtime
        finally:
            self.store.close()

    def install(self, cmd, gid, tag=None, expected=None):
        started = time.monotonic()
        last = 0

        def progress(state, got, total):
            nonlocal last
            now = time.monotonic()
            if state in ("downloading", "web_runtime") and 0 < got < total and now - last < 0.25:
                return
            last = now
            rate = 0 if state == "preparing_shaders" else int(got / max(now - started, 0.001))
            event = {"event": "download", "id": gid, "state": state, "updating": cmd == "update",
                     "got": got, "total": total, "rate": rate}
            with self.sup.lock:
                self.installing[gid] = event
                self.sup.broadcast(event, droppable=state in ("downloading", "web_runtime", "preparing_shaders")
                                   and 0 < got < total)

        game = self.store.install(gid, progress=progress, tag=tag, expected=expected,
                                  hardware_profile=getattr(self.sup, "hardware_profile", None))
        try:
            self.sup.prepare_shaders(gid, trigger="install", progress=progress)
        except Exception as exc:  # noqa: BLE001
            self.sup.events.write("prepare_failed", game=gid, trigger="install", reason="internal_error",
                                  detail=repr(exc))
        return game

    def worker(self, cmd, msg, conn, slots, *, local=False, before=None):
        gid = msg.get("id")
        install = cmd in ("download", "update")
        updating = cmd == "update"
        expected = msg.get("catalog_identity")
        try:
            if msg.get("_itch_page") is not None:
                with closing(self.store):
                    self.itch.detail(msg["_itch_page"])
                return
            if cmd == "github_search":
                query = msg.get("query", "")
                if isinstance(query, str) and "/" not in query and not self.catalog_active:
                    self.catalog_active = True
                    self.catalog_wake.set()
                if msg.get("providers") is True:
                    if isinstance(query, str) and "/" not in query and not self.itch.catalog_active:
                        self.itch.catalog_active = True
                        self.itch.catalog_wake.set()
                    payload = self.store.itch.search(query, msg.get("cursor"))
                    payload.update(query=query, catalog_generation=payload["generations"]["github"])
                else:
                    generation, games = self.store.search_page(query)
                    payload = {"games": games, "query": query, "catalog_generation": generation}
            elif cmd == "github_cover":
                ref = msg.get("ref", "HEAD")
                cover = self.store.itch.cover if gid.startswith("itch:") else self.store.tile_cover
                payload = {"cover_file": cover(gid, ref), "ref": ref}
            elif cmd == "storage":
                payload = self.store.storage()
            elif cmd == "install_web_runtime":
                archive = self.store.meta / msg["stage"] / "bundle"
                self.store.ensure_web_runtime(archive=archive)
                payload = {"installed": True}
            elif cmd == "game" and local:
                payload = {"game": self.store.summary(self.store.game(gid), detail=True)}
            elif install:
                payload = {"game": self.install(cmd, gid, release_tag(msg.get("tag")), expected)}
            else:
                try:
                    rec = self.store.preview(gid, refresh=(cmd == "check_update"), expected=expected)
                except ERRORS as exc:
                    if cmd == "check_update" or getattr(exc, "kind", None) == "catalog_mismatch":
                        raise
                    # Installed games stay playable offline.
                    try:
                        rec = self.store.summary(self.store.game(gid), detail=True)
                    except ValueError:
                        raise exc
                else:
                    if rec.get("state") == "installed" and "latest_tag" in rec:
                        rec["update"] = {"state": "available" if rec["update_needed"] else "up_to_date",
                                         "version": rec.get("latest_tag"),
                                         "prerelease": bool(rec.get("latest_prerelease")),
                                         "downgrade": bool(rec.get("downgrade"))}
                observed = rec.pop("_observed", None)
                payload = {"game": rec}
                if cmd == "game":
                    generation, support = self.store.support(gid, observed)
                    payload.update(catalog_generation=generation, support=support)
            result = {"ok": True, **payload}
        except MissingGame as exc:
            result = {"ok": False, "error": "no_such_game", "detail": str(exc)}
        except ReleaseError as exc:
            result = {"ok": False, "error": exc.kind, "detail": str(exc)}
            if exc.available_arches:
                result["available_arches"] = exc.available_arches
        except ERRORS as exc:
            result = {"ok": False, "error": "library_error", "detail": str(exc)}
        except Exception as exc:
            self.sup.events.write("library_error", cmd=cmd, error=repr(exc))
            result = {"ok": False, "error": "internal_error", "detail": str(exc)}
        finally:
            slots.release()
        # Final policy checks can also open the worker's thread-local DB.
        with closing(self.store), self.sup.lock:
            if install:
                self.installing.pop(gid, None)
                if result["ok"]:
                    self.sup.failures.pop(gid, None)
                    self.sup.save_failures(gid)
                event = {"event": "download", "id": gid, "updating": updating,
                         "state": "installed" if result["ok"] else "failed",
                         "error": None if result["ok"] else {"kind": result["error"], "detail": result["detail"]}}
                if result["ok"] and before and identity(before) != identity(result["game"]):
                    event.update(renew_approval=True, previous_notes=before.get("content_notes"))
                if not result["ok"] and result["error"] != "catalog_mismatch":
                    if "available_arches" in result:
                        event["error"]["available_arches"] = result["available_arches"]
                    self.failed_downloads[gid] = event
                    if len(self.failed_downloads) > 64:
                        self.failed_downloads.popitem(last=False)
                self.sup.broadcast(event)
                self.changed()
            else:
                policy = getattr(self.sup, "parental", None)
                if policy and policy.restricted and cmd != "storage":
                    # An adult search, preview or cover may finish after relock.
                    if (cmd != "game" or not local or not result["ok"] or not policy.visible(gid)
                            or identity(result["game"]) != identity(policy.installed(gid))):
                        self.sup.reply(conn, {"reply_to": cmd, **self.denied(cmd, msg)})
                        return
                if cmd == "game" and result["ok"] and policy:
                    policy.tile(result["game"])
                if cmd in ("game", "check_update") and result["ok"] and isinstance(result.get("game"), dict):
                    self.attach_hardware_compat(result["game"])
                if cmd == "github_search" and result["ok"] and isinstance(result.get("games"), list):
                    for item in result["games"]:
                        self.attach_hardware_compat(item)
                if cmd == "game" and result["ok"] and not local:
                    transfer = self.installing.get(gid) or self.failed_downloads.get(gid)
                    if transfer:
                        result["game"]["download"] = transfer
                if cmd == "check_update" and result["ok"] and "update" in result["game"]:
                    self.sup.broadcast({"event": "update_check", "id": gid, "update": result["game"]["update"]})
                if cmd == "game" and type(msg.get("request_id")) is int:
                    result["request_id"] = msg["request_id"]
                self.sup.reply(conn, {"reply_to": cmd, "id": gid, "query": msg.get("query"),
                                      "ref": msg.get("ref"), **result})
