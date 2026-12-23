"""Console-wide parental controls. Commands are serialized by the supervisor lock.

Only the PIN verifier, failure window and release approvals survive a restart.
Temporary access belongs to the launcher connection. A one-run exception lives
on the game itself, so failed launches cannot leave reusable permission behind.
"""
import hashlib
import hmac
import json
import math
from pathlib import Path
import secrets
import time

WINDOW = 30 * 60
LIMIT = 6
DENIED = {"ok": False, "error": "parent_required"}
INVALID = {"ok": False, "error": "bad_request"}


def valid_pin(pin):
    return isinstance(pin, str) and 4 <= len(pin) <= 8 and pin.isascii() and pin.isdigit()


def digest(pin, salt):
    return hashlib.pbkdf2_hmac("sha256", pin.encode("ascii"), salt, 600_000)


def boot_seconds():
    # Includes suspend time, but never changes when Wi-Fi sets the clock.
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def boot_id():
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return None


def identity(game):
    if not game or not str(game.get("id")).startswith(("github:", "itch:")):
        return None
    release = (game["id"], game.get("tag"), game.get("asset_id"))
    if all(isinstance(v, str) and v for v in release):
        return release
    return None


class ParentalControls:
    def __init__(self, sup):
        self.sup = sup
        self.store = sup.library.store
        self.owner = None
        self.grants = {}
        db = self.store.db
        # games uses INSERT OR REPLACE on publication. The old approval is
        # deleted atomically with the outgoing installation, even on downgrade.
        db.executescript("""
            CREATE TABLE IF NOT EXISTS parent_pin (
                slot INTEGER PRIMARY KEY CHECK(slot=1), salt BLOB NOT NULL,
                verifier BLOB NOT NULL, failures TEXT NOT NULL DEFAULT '[]',
                until REAL NOT NULL DEFAULT 0, boot TEXT, epoch REAL);
            CREATE TABLE IF NOT EXISTS approvals (
                game TEXT PRIMARY KEY REFERENCES games(id) ON DELETE CASCADE,
                tag TEXT NOT NULL, asset_id TEXT NOT NULL, internet INTEGER NOT NULL);
        """)
        columns = {r[1] for r in db.execute("PRAGMA table_info(parent_pin)")}
        if "boot" not in columns:
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("ALTER TABLE parent_pin ADD COLUMN boot TEXT")
                db.execute("ALTER TABLE parent_pin ADD COLUMN epoch REAL")
        self.boot = boot_id()
        self.load()

    def load(self):
        row = self.store.db.execute("SELECT * FROM parent_pin WHERE slot=1").fetchone()
        self.enabled = row is not None
        self.salt = row["salt"] if row else None
        self.verifier = row["verifier"] if row else None
        self.failures, self.until = [], 0
        if not row:
            return
        # Persist wall timestamps for a reboot and their clock origin for a
        # service restart. Within one boot, only elapsed time counts. Across
        # boots a stale RTC can never impose more than one full window.
        now = boot_seconds()
        failures = json.loads(row["failures"])
        if self.boot and self.boot == row["boot"]:
            self.epoch = row["epoch"]
        else:
            # A board may boot before time sync. Anchor this boot no earlier
            # than the last attempt, without moving the saved wall deadline
            # backwards. A second reboot after sync must still see it.
            latest = max(max(failures, default=0), row["until"] - WINDOW)
            self.epoch = max(time.time(), latest) - now
            if failures or row["until"]:
                with self.store.db as db:
                    db.execute("UPDATE parent_pin SET boot=?,epoch=?", (self.boot, self.epoch))
        self.failures = [t - self.epoch for t in failures if t - self.epoch > now - WINDOW]
        self.until = max(0, row["until"] - self.epoch)

    def save_attempts(self):
        epoch = time.time() - boot_seconds()
        if len(self.failures) > 1:
            # Keep earlier guesses in the same timeline if the wall clock
            # moved back during a rolling window.
            epoch = max(self.epoch, epoch)
        self.epoch = epoch
        failures = [t + epoch for t in self.failures]
        until = self.until + epoch if self.until else 0
        with self.store.db as db:
            db.execute("UPDATE parent_pin SET failures=?,until=?,boot=?,epoch=?",
                       (json.dumps(failures), until, self.boot, epoch))

    @property
    def restricted(self):
        return self.enabled and self.owner is None

    def state(self):
        return {"enabled": self.enabled, "unlocked": self.owner is not None,
                "development": bool(self.sup.development.active),
                "retry_after": max(0, math.ceil(self.until - boot_seconds())),
                "resume_locked": bool(self.sup.game and not self.can_resume(self.sup.game))}

    def set_pin(self, pin):
        with self.store.db as db:
            if pin is None:
                db.execute("DELETE FROM parent_pin")
                db.execute("DELETE FROM approvals")
            else:
                salt = secrets.token_bytes(16)
                db.execute("INSERT OR REPLACE INTO parent_pin(slot,salt,verifier) VALUES(1,?,?)",
                           (salt, digest(pin, salt)))
        self.load()

    def verify(self, pin):
        now = boot_seconds()
        if now < self.until:
            return "cooldown"
        if not valid_pin(pin):
            return "invalid_pin"
        self.failures = [t for t in self.failures if t > now - WINDOW]
        if hmac.compare_digest(self.verifier, digest(pin, self.salt)):
            if self.until:
                # A fully served cooldown must not reappear on a stale RTC.
                self.until = 0
                self.save_attempts()
            return None
        self.failures.append(now)
        self.until = now + WINDOW if len(self.failures) >= LIMIT else 0
        self.save_attempts()
        return "cooldown" if self.until > now else "wrong_pin"

    def grant(self, conn, action, target=""):
        # At most one prompt per client. Management is a modal list, not
        # general adult access. System commands may redeem a single exact
        # (action, target) via couchmix-system's separate socket.
        self.end(conn)
        token = secrets.token_urlsafe(32)
        self.grants[token] = (conn, action, target)
        return {"ok": True, "token": token}

    def end(self, conn, token=None):
        self.grants = {k: g for k, g in self.grants.items()
                       if g[0] is not conn or token is not None and token != k}

    def allowed(self, msg, action, target="", *, conn=None, system=False):
        # A new laptop key outlives temporary access. Confirm it even
        # when a parent has already opened the unrestricted library.
        confirm = self.enabled and action == "devmode_pair"
        if not self.restricted and not confirm:
            return True
        key = msg.get("token")
        grant = self.grants.get(key) if isinstance(key, str) else None
        if not grant or (not system and grant[0] is not conn):
            return False
        _, scope, bound = grant
        if scope in ("setup", "manage") and action in (
                "parental_games", "parental_approve", "parental_projects", "parental_project_internet"):
            return True
        if scope in ("setup", "keys") and action in (
                "devmode_keys", "devmode_revoke", "development_keys", "development_revoke"):
            return True
        if scope == "play_once" and action in ("parental_games", "parental_play_once"):
            return True
        if scope == action and bound == target and not action.startswith("parental_"):
            del self.grants[key]
            return True
        return False

    def disconnect(self, conn):
        self.end(conn)
        if self.owner is conn:
            self.lock("disconnect")

    def refresh(self, reason=None):
        self.sup.broadcast({"event": "parental", "parental": self.state(), "reason": reason})
        if self.sup.game:
            self.sup.broadcast_state()
        self.sup.library.changed()

    def lock(self, reason):
        if getattr(self.sup.library, "itch", None):
            self.sup.library.itch.cancel(keep_download=reason == "screen_off" and not self.enabled)
        self.owner = None
        self.grants.clear()
        if reason in ("sleep", "profile", "setup"):
            self.sup.development.expire(all_sessions=True)
        if self.sup.game and reason in ("sleep", "profile", "setup", "disable"):
            self.sup.game.play_once = False
        self.enforce_current()
        self.refresh(reason)

    def enforce_current(self):
        game = self.sup.game
        # Expiring a development session already asked its game to quit.
        # Freezing it now would stop the game's save handler from finishing.
        if game and not game.kill_reason and not self.can_resume(game):
            game.lost_pad = None
            if game.session:
                game.session.resume_requested = False
            if self.sup.state == "running":
                self.sup.home()
            elif self.sup.state == "launching":
                self.sup.cancel(game)

    def approval(self, rec):
        key = identity(rec)
        if not key:
            return None
        row = self.store.db.execute(
            "SELECT internet FROM approvals WHERE game=? AND tag=? AND asset_id=?", key).fetchone()
        return bool(row[0]) if row else None

    def installed(self, gid):
        try:
            return self.store.game(gid)
        except ValueError:
            return None

    def visible(self, gid, *, tile=None):
        """Use the already resolved tile when filtering the entire library."""
        if not self.restricted:
            return True
        if gid and gid.startswith("dev:"):
            return bool(self.sup.development.active and (tile or self.installed(gid)))
        game = self.sup.game
        if game and game.game_id == gid and game.play_once and self.can_resume(game):
            return True
        if tile is not None:
            return tile["approved"]
        return self.approval(self.installed(gid)) is not None

    def failures_for_player(self):
        return {k: v for k, v in self.sup.failures.items() if self.visible(k)}

    def event(self, msg):
        # Service events are multicast, including on the input socket's
        # supervisor connection. Preserve state transitions even when the
        # title, paths, diagnostics and old download notifications are private.
        kind = msg["event"]
        if self.restricted:
            if kind in ("download", "update_check"):
                return None
            gid = msg.get("game") or msg.get("cart")
            if gid and not self.visible(gid):
                if kind not in ("state", "terminated", "scope_cleanup_failed"):
                    return None
                msg = {"event": kind, "game": "restricted", "cart": None,
                       **{k: msg[k] for k in ("state", "reason") if k in msg}}
        if kind == "state":
            msg = {**msg, "parental": self.state()}
        return msg

    def tile(self, rec):
        dev = self.sup.development
        if dev.shared(rec["id"]):
            internet = dev.internet(rec["id"])
            rec.update(shared_dev=True, internet=internet, child_internet=internet, approved=False)
            return rec
        if not self.enabled:
            return rec
        approved = self.approval(rec)
        rec.update(approved=approved is not None, child_internet=bool(approved))
        if self.restricted:
            rec.update(internet=bool(approved), update_needed=False)
            for field in ("download", "update", "repo", "latest_tag", "project", "creator", "catalog_identity"):
                rec.pop(field, None)
        return rec

    def can_resume(self, game):
        dev = self.sup.development
        if game.dev_expired:
            return False
        if not self.enabled and game.adult_run and not dev.shared(game.game_id):
            return True
        if game.profile != self.store.active:
            return False
        rec = self.installed(game.game_id)
        if not rec or game.release_identity != (rec.get("tag"), rec.get("asset_id")):
            return False
        if game.dev_credential:
            return (game.dev_credential in dev.active and dev.authorized(game.dev_credential)
                    and dev.internet(game.game_id) == game.internet)
        if dev.shared(game.game_id):
            return not self.restricted and dev.internet(game.game_id) == game.internet
        if game.play_once_request and self.enabled:
            return game.play_once and not game.internet
        if self.restricted:
            return not game.adult_run and self.approval(rec) == game.internet
        return self.store.internet(game.game_id) == game.internet

    def approve(self, entries):
        if not isinstance(entries, list) or not entries:
            return INVALID
        seen = set()
        for item in entries:
            if (not isinstance(item, dict) or identity(item) is None
                    or type(item.get("approved")) is not bool or type(item.get("internet")) is not bool
                    or item["id"] in seen):
                return INVALID
            seen.add(item["id"])
        skipped = []
        with self.store.db as db:
            db.execute("BEGIN IMMEDIATE")
            for item in entries:
                gid = item["id"]
                rec = self.installed(gid)
                if (gid in self.sup.library.installing or identity(rec) != identity(item)
                        or item["internet"] and not rec.get("default_internet")):
                    skipped.append(gid)
                    continue
                if item["approved"]:
                    db.execute("INSERT OR REPLACE INTO approvals VALUES(?,?,?,?)",
                               (*identity(item), item["internet"]))
                else:
                    db.execute("DELETE FROM approvals WHERE game=?", (gid,))
        self.enforce_current()
        self.refresh()
        return {"ok": True, "skipped": skipped}

    def command(self, conn, msg):
        cmd = msg["cmd"]
        pin = msg.get("pin")
        if cmd == "parental_authorize_system":
            action, target = msg.get("action"), msg.get("target", "")
            if not isinstance(action, str) or not isinstance(target, str) or action.startswith("parental_"):
                return INVALID
            return {"ok": True} if self.allowed(msg, action, target, system=True) else DENIED
        if cmd == "parental_setup":
            if self.enabled:
                return DENIED
            if not valid_pin(pin):
                return {"ok": False, "error": "invalid_pin"}
            self.set_pin(pin)
            self.lock("setup")
            return self.grant(conn, "setup")
        if cmd == "parental_end":
            self.end(conn, msg.get("token"))
            return {"ok": True}
        if cmd == "parental_lock":
            if self.enabled or msg.get("reason") in ("sleep", "screen_off"):
                reason = msg.get("reason")
                self.lock(reason if reason in ("sleep", "screen_off") else "manual")
                if reason == "sleep" and type(msg.get("sleep_request")) is int:
                    game = self.sup.game
                    return {"ok": True, "sleep_request": msg["sleep_request"],
                            "wait_for_idle": bool(game and game.dev_expired)}
            return {"ok": True}
        if cmd in ("parental_projects", "parental_project_internet"):
            if not self.allowed(msg, cmd, conn=conn):
                return DENIED
            dev = self.sup.development
            if cmd == "parental_projects":
                return {"ok": True, "games": dev.projects()}
            return dev.set_internet(msg.get("id"), msg.get("internet"))
        if not self.enabled:
            return DENIED
        if cmd in ("parental_unlock", "parental_change", "parental_disable", "parental_verify"):
            error = self.verify(pin)
            if error:
                return {"ok": False, "error": error}
            if cmd == "parental_verify":
                action, target = msg.get("action"), msg.get("target", "")
                if not isinstance(action, str) or action == "setup" or not isinstance(target, str):
                    return INVALID
                return self.grant(conn, action, target)
            if cmd == "parental_unlock":
                self.owner = conn
                self.grants.clear()
                self.refresh()
            elif cmd == "parental_change":
                if not valid_pin(msg.get("new_pin")):
                    return {"ok": False, "error": "invalid_pin"}
                self.set_pin(msg["new_pin"])
                self.lock("change")
            else:
                self.set_pin(None)
                self.lock("disable")
            return {"ok": True}
        if not self.allowed(msg, cmd, conn=conn):
            return DENIED
        if cmd == "parental_games":
            return {"ok": True, "games": [self.tile(g) for g in self.store.games()
                                          if g["source"] in ("github", "itch")]}
        if cmd == "parental_approve":
            return self.approve(msg.get("games"))
        if cmd == "parental_play_once":
            if self.owner or not identity(msg) or self.sup.updates.blocked():
                self.end(conn)
                return INVALID
            result = self.sup.launch(msg["id"], conn=conn, once=identity(msg),
                                     players=msg.get("players"), spare_keys=msg.get("spare_keys"),
                                     lead_key=msg.get("lead_key"))
            if not result or result.get("error") != "pads_changed":
                self.end(conn)
            return result
        return INVALID
