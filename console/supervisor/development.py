"""Restricted Local Dev sessions, serialized with profile, launch and PIN decisions.

A paired credential survives a reboot. A session lasts until the next sleep,
profile change or revocation. A watch is narrower still: only the connection
that launched a playtest may stop it for an edit.
"""
from contextlib import ExitStack, closing
from dataclasses import dataclass, field
import fcntl
import re
import sqlite3
import threading
import time

from library.registry import SLUG, directory_record, parts
from supervisor import dev_credentials
from supervisor.guest_agent import exchange, fsync_directory
from supervisor.parental import DENIED, INVALID


@dataclass
class Upload:
    slug: str
    locks: ExitStack
    publishing: bool = False
    cancelled: threading.Event = field(default_factory=threading.Event)


@dataclass
class Watch:
    credential: str
    identity: object = field(default_factory=object)
    project: str | None = None
    upload: Upload | None = None
    preparing: bool = False


class Development:
    def __init__(self, sup):
        self.sup = sup
        self.store = sup.library.store
        self.home = self.store.root.parent
        self.watches = {}
        # Keep the shelf after 'push' or 'run' disconnects. Attach, status,
        # logs and stats alone never start a session.
        self.active = {}
        self.next_check = 0
        self.last_log = None

    def authorized(self, credential):
        return dev_credentials.authorized(self.home, credential)

    def disconnect(self, conn):
        watch = self.watches.pop(conn, None)
        if watch and watch.upload:
            watch.upload.cancelled.set()
            if not watch.upload.publishing:
                watch.upload.locks.close()
        if watch and watch.preparing and watch.project:
            self.sup.cancel_prepare(reason="cancelled", gid=watch.project)

    def expire(self, *, all_sessions=False):
        """Close the agent sockets as well as invalidating their game access."""
        credentials = self.active.keys() | {w.credential for w in self.watches.values()}
        expired = {c for c in credentials if all_sessions or not self.authorized(c)}
        if not expired:
            return
        for conn, watch in list(self.watches.items()):
            if watch.credential in expired:
                self.sup.drop_client(conn)
        changed = False
        for credential in expired:
            if self.active.pop(credential, None) is not None:
                changed = True
        game = self.sup.game
        if game and game.dev_credential in expired:
            # Mark this particular run as permanently expired, even if the
            # same credential starts another session during graceful shutdown.
            game.dev_expired = True
            self.sup.quit()
        if changed and not all_sessions:
            self.sup.parental.refresh()

    def tick(self, now):
        if now >= self.next_check and (self.active or self.watches):
            self.next_check = now + 1
            self.expire()

    def activate(self, watch):
        # The latest explicit action sponsors playtests started on the TV.
        new = not self.active
        self.active.pop(watch.credential, None)
        self.active[watch.credential] = watch.identity
        if new:
            self.sup.parental.refresh()

    def sponsor(self):
        self.expire()
        return next(reversed(self.active), None)

    def internet(self, gid):
        """A separate setting keyed by slug. No inheritance from the manifest
        or from the per-game preference used by full-console developers."""
        row = self.store.db.execute("SELECT internet FROM development_projects WHERE game=?", (gid,)).fetchone()
        return bool(row[0]) if row else False

    def shared(self, gid):
        if not isinstance(gid, str) or not gid.startswith("dev:"):
            return False
        # A temporary unlock must not restore a legacy project's manifest
        # permission. Keep ordinary full-access workflows when controls are off.
        return bool(self.sup.parental.enabled or self.active or self.store.db.execute(
            "SELECT 1 FROM development_projects WHERE game=?", (gid,)).fetchone())

    def projects(self):
        return [dict(g, child_internet=self.internet(g["id"])) for g in self.store.games()
                if self.shared(g["id"])]

    def set_internet(self, gid, enabled):
        if (not isinstance(gid, str) or not gid.startswith("dev:") or type(enabled) is not bool
                or not self.sup.parental.installed(gid)):
            return INVALID
        gid = ":".join(parts(gid))
        if not self.shared(gid):
            return INVALID
        with self.store.db as db:
            db.execute("INSERT OR REPLACE INTO development_projects VALUES (?,?)", (gid, enabled))
        self.sup.parental.enforce_current()
        self.sup.parental.refresh()
        return {"ok": True, "id": gid, "internet": enabled}

    def begin(self, watch, slug):
        """Hold both locks here so a forced SSH disconnect cannot release
        them under a worker that still has a directory exchange to undo."""
        if (not isinstance(slug, str) or not SLUG.fullmatch(slug) or slug != slug.lower()
                or watch.upload or watch.project and watch.project != "dev:" + slug):
            return INVALID
        with ExitStack() as locks:
            try:
                update = locks.enter_context((self.store.meta / "update-install.lock").open("a"))
                fcntl.flock(update, fcntl.LOCK_SH | fcntl.LOCK_NB)
                locks.enter_context(self.store._publication("dev:" + slug))
            except (OSError, ValueError):
                return {"ok": False, "error": "The console or game is being updated. Try again shortly."}
            watch.upload = Upload(slug, locks.pop_all())
        return {"ok": True}

    def publish(self, upload, msg, authorized):
        """Inventory and sync off the command loop and outside the SQLite
        writer transaction. The publication lock also excludes launches."""
        slug = upload.slug
        source, dest = self.store.dev / msg["stage"], self.store.dev / slug
        if not authorized() or dest.is_symlink():
            raise ValueError("Publication refused.")
        st = source.lstat()
        record = directory_record("dev:" + slug, source, msg.get("title"), msg.get("pinned"),
                                  asset_id=f"dev:{st.st_dev}:{st.st_ino}")
        if not authorized():
            raise ValueError("Game development access expired.")
        replacing = dest.exists()
        if replacing:
            exchange(source, dest)
        else:
            source.rename(dest)
        try:
            fsync_directory(self.store.dev)
            self.store.register(slug, msg.get("title"), msg.get("pinned"),
                                development_check=authorized, prepared=record)
        except Exception:
            if replacing:
                exchange(source, dest)
            else:
                dest.rename(source)
            fsync_directory(self.store.dev)
            raise

    def worker(self, conn, watch, msg):
        upload = watch.upload

        def authorized():
            # Never acquire the supervisor lock inside a SQLite write.
            return self.authorized(watch.credential) and not self.sup.stopping and not upload.cancelled.is_set()

        result = {"ok": False, "error": "The project could not be published. Check the game package and access."}
        try:
            self.publish(upload, msg, authorized)
            result = {"ok": True}
        except (OSError, ValueError, sqlite3.Error):
            pass
        except Exception as exc:
            self.sup.events.write("development_publish_error", error=repr(exc))
        finally:
            self.sup.library.slots.release()
        # Activation can read the current game's policy on this worker.
        with closing(self.store), self.sup.lock:
            upload.publishing = False
            if upload.cancelled.is_set():
                upload.locks.close()
            if result["ok"]:
                gid = "dev:" + upload.slug
                self.sup.library.dev_published(gid)
                if authorized():
                    watch.project = gid
                    self.activate(watch)
            self.sup.reply(conn, {"reply_to": "development", **result})

    def _prepare_worker(self, conn, watch, gid, show_stats):
        try:
            res = self.sup.prepare_shaders(
                gid,
                trigger="dev",
                show_stats=show_stats,
                force=True,
                cancelled=lambda: conn not in self.watches,
            )
            if res.get("status") == "busy":
                reply = {"ok": False, "error": res.get("detail") or "Shader preparation is busy."}
            elif res.get("status") == "not_declared":
                reply = {"ok": False, "error": "This game does not declare prepare_shaders in couchmix.json."}
            elif res.get("status") == "incompatible":
                reply = {"ok": False, "error": res.get("detail") or "Incompatible hardware."}
            elif res.get("status") == "unsupported_runtime":
                reply = {"ok": False, "error": "Update the web game runtime to run shader preparation."}
            elif res.get("status") == "failed" and not res.get("ran"):
                reply = {"ok": False, "error": res.get("detail") or res.get("reason") or "Shader preparation failed."}
            else:
                reply = {"ok": True, **res}
        except Exception as exc:  # noqa: BLE001
            self.sup.events.write("development_prepare_error", game=gid, error=repr(exc))
            reply = {"ok": False, "error": "Shader preparation failed."}
        finally:
            self.sup.library.slots.release()
        with self.sup.lock:
            watch.preparing = False
            self.sup.reply(conn, {"reply_to": "development", **reply})

    def command(self, conn, msg):
        """This socket is private to the installed program. It never accepts
        a command or a path supplied verbatim by the laptop."""
        op = msg.get("op")
        watch = self.watches.get(conn)
        if not watch:
            credential = msg.get("credential")
            if op != "attach" or not self.authorized(credential):
                return DENIED
            self.watches[conn] = Watch(credential)
            return {"ok": True, "arch": self.store.client.arch}

        if not self.authorized(watch.credential):
            self.expire()
            return DENIED
        if watch.upload and watch.upload.publishing or watch.preparing:
            return INVALID
        if op == "finish":
            if watch.upload:
                watch.upload.locks.close()
                watch.upload = None
            return {"ok": True}
        if op == "check":
            return {"ok": True}
        game = self.sup.game
        dev = game if game and game.game_id.startswith("dev:") else None
        if op == "status":
            if not dev:
                return {"ok": True, "state": "idle", "game": None,
                        "multi_profile_sessions": True, "dev_hardware_overrides": True}
            return {"ok": True, "state": self.sup.state, "game": dev.game_id,
                    "multi_profile_sessions": True, "dev_hardware_overrides": True,
                    "preparing": dev.proc is None, "uptime_s": round(time.monotonic() - dev.started, 2)}
        if op == "logs":
            return {"ok": True, "log": self.last_log}
        if op == "stats":
            # Private to the installed agent. Do not use a PID from the laptop.
            if dev and dev.pid and not dev.exited.is_set():
                return {"ok": True, "pid": dev.pid, "ticks": dev.pid_start_ticks}
            return {"ok": True}
        if op in ("home", "quit"):
            if not dev or dev.dev_watch is not watch.identity:
                return {"ok": False, "error": "This watch can only control its own playtest."}
            return self.sup.home() if op == "home" else self.sup.quit()
        if self.sup.updates.blocked():
            return {"ok": False, "error": "system_update_in_progress"}
        if op == "begin":
            return self.begin(watch, msg.get("slug"))
        if op == "publish":
            upload, stage = watch.upload, msg.get("stage")
            if (not upload or upload.slug != msg.get("slug") or not isinstance(stage, str)
                    or not re.fullmatch(r"\." + re.escape(upload.slug) + r"\.stage-[a-z0-9_]{8}", stage)):
                return INVALID
            if not self.sup.library.slots.acquire(blocking=False):
                return {"ok": False, "error": "Library is busy. Try again shortly."}
            upload.publishing = True
            self.sup.library.pool.submit(self.worker, conn, watch, msg)
            return None
        if op == "launch":
            gid = msg.get("id")
            if not isinstance(gid, str) or not gid.startswith("dev:") or not self.sup.parental.installed(gid):
                return INVALID
            gid = ":".join(parts(gid))
            if game or watch.upload or watch.project and watch.project != gid:
                return {"ok": False, "error": "Close the current game on the console first."}
            # A laptop can run a previously installed project without uploading.
            # Keep that project on the shared policy after the session ends.
            with self.store.db as db:
                db.execute("INSERT OR IGNORE INTO development_projects VALUES (?,0)", (gid,))
            watch.project = gid
            self.activate(watch)
            result = self.sup.launch(gid, watch=watch, dev_players=msg.get("dev_players"),
                                     dev_hardware=msg.get("dev_hardware"))
            if result is None:
                return {"ok": True}
            if not result.get("ok") and result.get("detail"):
                return {"ok": False, "error": result["detail"]}
            return result
        if op == "prepare":
            gid = msg.get("id")
            if not isinstance(gid, str) or not gid.startswith("dev:") or not self.sup.parental.installed(gid):
                return INVALID
            gid = ":".join(parts(gid))
            if (game or self.sup.preparing or self.sup.bench_running or watch.upload
                    or watch.project and watch.project != gid):
                return {"ok": False, "error": "Close the current game or wait for background work to finish."}
            if not self.sup.library.slots.acquire(blocking=False):
                return {"ok": False, "error": "Library is busy. Try again shortly."}
            watch.project = gid
            watch.preparing = True
            self.activate(watch)
            show_stats = bool(msg.get("show_stats", True))
            self.sup.library.pool.submit(self._prepare_worker, conn, watch, gid, show_stats)
            return None
        return INVALID

    @staticmethod
    def event(msg):
        """Only the minimal playtest lifecycle used by the development kit."""
        kind = msg.get("event")
        gid = msg.get("game")
        if not isinstance(gid, str) or not gid.startswith("dev:"):
            return None
        if kind == "state":
            return {"event": kind, "state": msg["state"], "game": gid}
        if kind in ("terminated", "rejected"):
            out = {"event": kind, "game": gid, "reason": msg.get("reason")}
            if kind == "terminated" and isinstance(msg.get("playtest_summary"), dict):
                out["playtest_summary"] = msg["playtest_summary"]
            return out
        return None
