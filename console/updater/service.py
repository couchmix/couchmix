"""Supervisor side of console updates. Only the fixed root jobs can change slots."""
import fcntl
import json
import os
import sqlite3
import subprocess
import threading
import time
import uuid
from pathlib import Path

from . import releases, stage
from .artifacts import MAX_MANIFEST, semver_key, verify_manifest, verify_bundle

COMMANDS = {"update_status", "update_check", "update_apply", "update_cancel",
            "update_set_channel", "update_ack_rollback", "update_rollback"}
BLOCKING = {"installing", "verifying", "rebooting"}


class _ApplyDeferred(ValueError):
    """The install could not start and the verified update is still staged."""


class UpdateService:
    def __init__(self, supervisor, *, system=Path("/"), startup_delay=90):
        self.sup = supervisor
        self.store = supervisor.library.store
        self.system = system
        self.stage = system / "data/updater/staging"
        self.signers = system / "etc/couchmix/update-keys/update-signers"
        try:
            lines = (system / "etc/couchmix-release").read_text().splitlines()
        except FileNotFoundError:
            lines = []
        self.release = dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
        self.state = "idle"
        self.available = None
        self.error = None
        self.progress = 0
        self.worker = None
        self.monitor = None
        self.stop = threading.Event()
        self.cancel = threading.Event()
        self.manual_at = float("-inf")
        self.next_check = time.monotonic() + startup_delay
        self.last_checked = None
        self.root = {}
        self.install_lock = None
        if self.release.get("LAYOUT") == "ab":
            self.channel = self.setting("update_channel") or "stable"
            self.last_checked = self.setting("update_last_checked")
            self.read_root()
            self.monitor = threading.Thread(target=self.loop, name="console-update", daemon=True)
            self.monitor.start()
        else:
            self.channel = "stable"

    def setting(self, key, value=None):
        db = self.store.db
        if value is None:
            row = db.execute("SELECT value FROM library_settings WHERE key=?", (key,)).fetchone()
            return row[0] if row else None
        with db:
            db.execute("INSERT OR REPLACE INTO library_settings(key,value) VALUES(?,?)", (key, str(value)))

    def disabled(self):
        if self.release.get("LAYOUT") == "live_usb":
            return "live_usb"
        if self.release.get("OTA") == "unprovisioned":
            return "unprovisioned"
        if self.release.get("LAYOUT") != "ab" or (self.system / "etc/couchmix/devmode-setup-sh").exists():
            return "dev_console"
        if (self.system / "run/couchmix-dev-override").exists() or os.path.ismount(self.system / "opt/couchmix"):
            return "dev_override"
        labels = self.system / "dev/disk/by-partlabel"
        if (not all((labels / name).exists() for name in ("ROOT_A", "ROOT_B", "DATA", "COUCHMIX"))
                or self.release.get("SLOT") not in ("A", "B") or semver_key(self.release.get("VERSION")) is None):
            return "invalid_layout"
        return None

    def read_root(self):
        try:
            root = json.loads((self.system / "data/system/updater/state.json").read_bytes())
            if isinstance(root, dict):
                self.root = root
        except (OSError, ValueError):
            pass

    def trial_attempt(self):
        """Identify this boot for local diagnostics, even before the health check starts."""
        root = self.root
        # On fallback the old slot can start while the journal still says
        # verifying. Only the release actually being tried may mark its logs.
        if (root.get("state") not in ("pending_boot", "verifying")
                or self.release.get("SLOT") not in ("A", "B")
                or any(not self.release.get(field) or root.get("target_" + field.lower()) != self.release[field]
                       for field in ("SLOT", "VERSION", "REVISION"))):
            return None
        attempt = root.get("attempt")
        if isinstance(attempt, str):
            try:
                return str(uuid.UUID(attempt))
            except ValueError:
                pass
        return None

    def effective_state(self):
        state = self.root.get("state")
        if state == "pending_boot":
            return "verifying" if self.root.get("target_slot") == self.release.get("SLOT") else "rebooting"
        if state in BLOCKING:
            return state
        if state == "error" and self.state == "idle":
            return "error"
        return self.state

    def blocked(self):
        return self.effective_state() in BLOCKING

    def status(self):
        disabled = self.disabled()
        state = self.effective_state()
        root = self.root
        target = root.get("rollback_target")
        if isinstance(target, str):
            target = {"version": target, "slot": "B" if self.release.get("SLOT") == "A" else "A"}
        rollback = None
        if root.get("state") == "rolled_back":
            try:
                seen = self.setting("update_ack") == root.get("attempt")
            except sqlite3.Error:
                # Keep the rollback notice visible. A failed settings read
                # must not prevent publishing the worker's state or error.
                seen = False
            rollback = {"failed_version": root.get("failed_version"), "rolled_back_to": self.release.get("VERSION"),
                        "reason": root.get("reason"), "seen": seen, "attempt": root.get("attempt")}
        return {"eligible": disabled is None, "reason": disabled, "board": self.release.get("BOARD"),
                "current_version": self.release.get("VERSION"), "active_slot": self.release.get("SLOT"),
                "channel": self.channel, "state": state, "available": self.available,
                "progress": root.get("progress", 0) if root.get("state") == "installing" else self.progress,
                "error": self.error or (root.get("reason") if state == "error" else None),
                "last_checked": self.last_checked, "rollback_target": target, "rollback": rollback}

    def publish(self):
        self.sup.broadcast({"event": "system_update", "update": self.status()})

    def change(self, state, *, error=None, progress=0):
        with self.sup.lock:
            self.state, self.error, self.progress = state, error, progress
            self.publish()

    def dev_busy(self):
        # Older dev kits lock only the per-game file; unlocked files persist.
        for path in self.store.locks.glob("*.lock"):
            try:
                with path.open("rb") as handle:
                    fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            except FileNotFoundError:
                continue
        return False

    def busy(self):
        return bool(self.sup.game or self.sup.library.installing or self.dev_busy())

    def start(self, fn, *args):
        self.cancel.clear()
        ready = fn == self.check and self.state == "ready"
        def work():
            try:
                fn(*args)
            except InterruptedError:
                if ready and self.state == "checking":
                    self.change("ready", progress=1)
                else:
                    self.change("idle")
            except Exception as exc:
                # This is the worker boundary. Even a failed SQLite write must
                # leave the UI out of checking/downloading/installing.
                if fn == self.check and (isinstance(exc, OSError) or getattr(exc, "kind", None) in
                                         ("offline", "rate_limited", "forbidden")):
                    self.next_check = min(self.next_check, time.monotonic() + 900)
                if ready and self.state == "checking":
                    # Discovery did not modify the already verified offline update.
                    self.change("ready", progress=1)
                else:
                    self.change("error", error=str(exc))
                if not isinstance(exc, (ValueError, OSError, subprocess.SubprocessError)):
                    self.sup.events.write("update_worker_error", error=repr(exc))
            finally:
                with self.sup.lock:
                    self.worker = None
                self.store.close()
        self.worker = threading.Thread(target=work, daemon=True, name="console-update-worker")
        self.worker.start()

    def staged_manifest(self):
        with (self.stage / "manifest.json").open("rb") as manifest, (self.stage / "manifest.json.sig").open("rb") as sig:
            return verify_manifest(manifest.read(MAX_MANIFEST + 1), sig.read(4097), self.signers)

    def restore(self):
        # Local staging and a reboot during download both use the same directory.
        if not self.stage.is_dir():
            return
        with (self.stage / ".stage.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            # Older versions could leave the manifest behind after a partial
            # publication. Keep resumable digest-specific .part files.
            if not all((self.stage / name).is_file() for name in stage.FILES):
                for name in stage.FILES:
                    (self.stage / name).unlink(missing_ok=True)
                return
            doc = self.staged_manifest()
            if (doc["board"] != self.release["BOARD"] or semver_key(doc["version"]) <= semver_key(self.release["VERSION"])
                    or (doc.get("min_from_version") and semver_key(doc["min_from_version"]) > semver_key(self.release["VERSION"]))
                    or self.channel == "stable" and doc["channel"] == "beta"
                    or doc["version"] == self.root.get("failed_version")):
                return
            verify_bundle(self.stage / "bundle.tar.zst", doc)
        if self.cancel.is_set() or self.disabled():
            raise InterruptedError()
        with self.sup.lock:
            self.available = doc
            self.change("ready", progress=1)

    def loop(self):
        with self.sup.lock:
            if not self.disabled() and not self.blocked():
                self.start(self.restore)
        try:
            while not self.stop.wait(1):
                with self.sup.lock:
                    old = self.root
                    self.read_root()
                    if self.root != old:
                        self.publish()
                    if (time.monotonic() >= self.next_check and not self.disabled() and not self.busy()
                            and not self.worker and not self.blocked()):
                        self.next_check = time.monotonic() + 86400
                        self.start(self.check, False)
        finally:
            self.store.close()

    def background_page(self):
        while not self.cancel.is_set() and not self.stop.is_set():
            if self.disabled() or self.busy():
                self.next_check = time.monotonic() + 30
                break
            delay = self.store.claim_console_poll(self.sup.library.poll_spacing)
            if not delay:
                return
            self.cancel.wait(min(delay, 5))
        raise InterruptedError("Console update check paused")

    def check(self, manual):
        before = self.state
        self.change("checking")
        found = releases.candidate(self.store.client, self.release["BOARD"], self.release["VERSION"],
                                   self.channel, self.signers, None if manual else self.root.get("failed_version"),
                                   refresh=manual, before_page=None if manual else self.background_page)
        self.last_checked = int(time.time())
        self.setting("update_last_checked", self.last_checked)
        if self.cancel.is_set() or self.disabled():
            raise InterruptedError()
        if not found:
            self.available = None
            self.change("up_to_date")
            return
        doc, raw, sig, url = found
        if before == "ready" and doc == self.available and (self.stage / "bundle.tar.zst").is_file():
            self.change("ready", progress=1)
            return
        self.stage.mkdir(mode=0o700, parents=True, exist_ok=True)
        def interrupted():
            if self.cancel.is_set() or self.stop.is_set() or self.disabled():
                return True
            if self.busy():
                self.next_check = time.monotonic() + 30
                return True
            return False
        with (self.stage / ".stage.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if interrupted():
                raise InterruptedError()
            self.available = doc
            self.change("downloading")
            # Once a replacement is selected its previous staged archive no
            # longer needs to occupy DATA alongside the partial download.
            for name in stage.FILES:
                (self.stage / name).unlink(missing_ok=True)
            for old in self.stage.glob("*.part"):
                if old.name != doc["sha256"] + ".part":
                    old.unlink(missing_ok=True)
            def progress(fraction):
                if fraction - self.progress >= .01 or fraction == 1:
                    self.change("downloading", progress=fraction)
            path = releases.download(self.store.client, url, self.stage, doc, interrupted, progress)
            if interrupted():
                raise InterruptedError()
            stage.publish(self.stage, path, raw, sig)
            self.change("ready", progress=1)

    def apply(self, action):
        try:
            with self.sup.lock:
                if self.sup.game:
                    reply = self.sup.quit()
                    if not reply["ok"]:
                        raise _ApplyDeferred(reply["error"])
            end = time.monotonic() + 120
            while self.sup.game:
                if self.stop.wait(.2) or time.monotonic() >= end:
                    raise _ApplyDeferred("Game did not finish saving before the update")
            if self.disabled() or self.sup.library.installing or self.dev_busy():
                raise _ApplyDeferred("An installation or developer deployment is active")
            unit = ["systemctl", "--no-ask-password", "start", f"couchmix-update-{action}.service"]
            if action == "install":
                # A local SSH staging command uses the same lock. Keep the
                # player's confirmed manifest in place until root consumes it.
                with (self.stage / ".stage.lock").open("a") as lock:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    except BlockingIOError:
                        raise _ApplyDeferred("Another update is being staged. Try again shortly.") from None
                    if self.staged_manifest() != self.available:
                        raise ValueError("The staged release changed. Check for updates again.")
                    subprocess.run(unit, check=True, timeout=1800)
            else:
                subprocess.run(unit, check=True, timeout=1800)
            self.change("rebooting")
        except _ApplyDeferred as error:
            if action != "install":
                raise
            # Retry offline. A changed manifest or a failure in the root job
            # still takes the normal error path and requires a fresh check.
            self.change("ready", progress=1, error=str(error))
        except subprocess.CalledProcessError:
            with self.sup.lock:
                self.read_root()
                if self.root.get("state") == "error" and self.root.get("reason"):
                    raise ValueError(self.root["reason"]) from None
            raise
        finally:
            with self.sup.lock:
                if self.install_lock:
                    self.install_lock.close()
                    self.install_lock = None

    def command(self, cmd, msg, conn=None):
        policy = getattr(self.sup, "parental", None)
        if cmd == "update_status":
            return {"ok": True, "update": self.status()}
        reason = self.disabled()
        if reason:
            return {"ok": False, "error": reason}
        if cmd == "update_ack_rollback":
            if self.root.get("attempt"):
                self.setting("update_ack", self.root["attempt"])
        elif cmd == "update_cancel":
            if self.state not in ("checking", "downloading"):
                return {"ok": False, "error": "not_downloading"}
            self.cancel.set()
            self.next_check = time.monotonic() + 86400
        elif self.worker or self.blocked():
            return {"ok": False, "error": "update_in_progress"}
        elif cmd == "update_set_channel":
            channel = msg.get("channel")
            if channel not in ("stable", "beta"):
                return {"ok": False, "error": "invalid_channel"}
            if channel == "beta" and policy and not policy.allowed(msg, cmd, channel, conn=conn):
                return {"ok": False, "error": "parent_required"}
            self.setting("update_channel", channel)
            self.channel = channel
            self.available = None
            self.state, self.error = "idle", None
            self.next_check = time.monotonic()
        elif cmd == "update_check":
            if time.monotonic() - self.manual_at < 30:
                return {"ok": False, "error": "rate_limited"}
            self.manual_at = time.monotonic()
            self.next_check = self.manual_at + 86400
            self.start(self.check, True)
        elif cmd in ("update_apply", "update_rollback"):
            if self.sup.library.installing or self.dev_busy():
                return {"ok": False, "error": "install_in_progress"}
            if cmd == "update_apply" and self.state != "ready":
                return {"ok": False, "error": "update_not_ready"}
            if cmd == "update_rollback" and not self.root.get("rollback_target"):
                return {"ok": False, "error": "no_rollback"}
            handle = (self.store.meta / "update-install.lock").open("a")
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                handle.close()
                return {"ok": False, "error": "install_in_progress"}
            expected = (self.available or {}).get("version") if cmd == "update_apply" else self.root.get("rollback_target")
            if "version" in msg and expected != msg["version"]:
                handle.close()
                return {"ok": False, "error": "update_target_changed"}
            # available is the verified manifest. apply() verifies it again
            # under the staging lock and requires an exact match before install.
            protected = cmd == "update_rollback" or (self.available or {}).get("channel") != "stable"
            if protected and policy and not policy.allowed(msg, cmd, expected or "", conn=conn):
                handle.close()
                return {"ok": False, "error": "parent_required"}
            self.install_lock = handle
            self.change("installing")
            self.start(self.apply, "install" if cmd == "update_apply" else "rollback")
        self.publish()
        return {"ok": True, "update": self.status()}

    def close(self):
        self.cancel.set()
        self.stop.set()
        if self.monitor:
            self.monitor.join()
