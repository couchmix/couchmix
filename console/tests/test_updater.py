"""Exercise release selection, range resumption and supervisor update guards."""
import contextlib
import fcntl
import hashlib
import io
import json
import sqlite3
import subprocess
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library.store import Store
from updater import releases
from updater.service import UpdateService


class Updates(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / "games")
        self.addCleanup(self.store.close)
        self.sup = Mock(lock=threading.RLock(), game=None)
        self.sup.library.store = self.store
        self.sup.library.installing = {}
        self.service = UpdateService(self.sup, system=self.root)
        self.service.release = {"BOARD": "pi5", "SLOT": "A", "LAYOUT": "ab", "VERSION": "1.1.0-beta.4"}
        labels = self.root / "dev/disk/by-partlabel"
        labels.mkdir(parents=True)
        for name in ("ROOT_A", "ROOT_B", "DATA", "COUCHMIX"):
            (labels / name).touch()

    def test_command_policy_and_independent_channel(self):
        cmd = self.service.command
        self.assertTrue(cmd("update_status", {})["update"]["eligible"])
        self.assertTrue(cmd("update_set_channel", {"channel": "beta"})["ok"])
        self.assertEqual(self.service.setting("update_channel"), "beta")
        self.assertEqual(self.store.default_channel(), "stable")
        self.service.state = "ready"
        self.sup.library.installing["game"] = {}
        self.assertEqual(cmd("update_apply", {})["error"], "install_in_progress")
        self.sup.library.installing.clear()
        with (self.store.locks / "demo.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(cmd("update_apply", {})["error"], "install_in_progress")
        with (self.store.meta / "update-install.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            self.assertEqual(cmd("update_apply", {})["error"], "install_in_progress")
        (self.root / "run").mkdir()
        (self.root / "run/couchmix-dev-override").touch()
        self.assertEqual(cmd("update_check", {})["error"], "dev_override")
        self.service.release["OTA"] = "unprovisioned"
        self.assertEqual(cmd("update_check", {})["error"], "unprovisioned")
        del self.service.release["OTA"]
        self.service.release["LAYOUT"] = "live_usb"
        self.assertEqual(cmd("update_check", {})["error"], "live_usb")
        self.service.release.pop("LAYOUT")
        self.assertEqual(cmd("update_check", {})["error"], "dev_console")

    def test_parent_approval_is_bound_to_signed_channel_action_and_version(self):
        from supervisor.parental import ParentalControls
        policy = self.sup.parental = ParentalControls(self.sup)
        policy.set_pin("0001")
        s = self.service
        requester = object()
        def request(cmd, **kw):
            return s.command(cmd, kw, conn=requester)
        def authorized(cmd, target):
            return policy.grant(requester, cmd, target)["token"]

        self.assertEqual(request("update_set_channel", channel="beta")["error"], "parent_required")
        grant = authorized("update_set_channel", "beta")
        self.assertTrue(request("update_set_channel", channel="beta", token=grant)["ok"])
        self.assertTrue(request("update_set_channel", channel="stable")["ok"])
        s.available = {"version": "2", "channel": "beta"}
        s.root = {"rollback_target": "1"}
        s.state = "ready"
        with patch.object(s, "start") as start:
            for token in (grant, authorized("update_apply", "3"), authorized("update_rollback", "1")):
                self.assertEqual(request("update_apply", token=token, channel="stable")["error"], "parent_required")
            self.assertEqual(request("update_rollback")["error"], "parent_required")
            start.assert_not_called()
            for action in ("update_rollback", "update_apply"):
                target = "1" if action == "update_rollback" else "2"
                self.assertTrue(request(action, token=authorized(action, target))["ok"])
                s.install_lock.close()
                s.state = "ready"
            s.available["channel"] = "stable"
            self.assertTrue(request("update_apply")["ok"])
            s.install_lock.close()
            self.assertEqual(start.call_count, 3)

    def test_fallback_and_verification_block(self):
        s = self.service
        s.root = {"state": "pending_boot", "target_slot": "A"}
        self.assertTrue(s.blocked())
        self.assertEqual(s.status()["state"], "verifying")
        s.root.update(state="rolled_back", failed_version="1.2.0", attempt="first")
        self.assertFalse(s.blocked())
        self.assertFalse(s.status()["rollback"]["seen"])
        self.assertTrue(s.command("update_ack_rollback", {})["ok"])
        self.assertTrue(s.status()["rollback"]["seen"])
        s.root["attempt"] = "second"
        self.assertFalse(s.status()["rollback"]["seen"])

    def test_trial_log_marker_only_on_the_running_candidate(self):
        s = self.service
        s.release["REVISION"] = "c" * 40
        attempt = "009acf49-3587-48fe-8097-f371cc8d36a7"
        pending = dict(state="pending_boot", attempt=attempt, target_slot="A",
                       target_version=s.release["VERSION"], target_revision=s.release["REVISION"])
        for state in ("pending_boot", "verifying"):
            s.root = dict(pending, state=state)
            self.assertEqual(s.trial_attempt(), attempt)
            for mismatch in (dict(target_slot="B"), dict(target_revision="b" * 40),
                             dict(target_version="1.2.0"), dict(attempt=None), dict(attempt="untrusted")):
                s.root = dict(pending, state=state, **mismatch)
                self.assertIsNone(s.trial_attempt())
        for state in ("idle", "installing", "rolled_back", "error"):
            s.root = dict(pending, state=state)
            self.assertIsNone(s.trial_attempt())

    def test_supervisor_blocks_resume_and_mutating_commands_during_install(self):
        from supervisor.couchmix_supervisor import Supervisor
        self.sup.updates = self.service
        self.service.change("installing")
        for cmd in ("launch", "resume", "clear_save", "clear_data", "delete_profile", "remove", "download"):
            with self.subTest(cmd=cmd):
                self.assertEqual(Supervisor.handle(self.sup, None, {"cmd": cmd}),
                                 {"ok": False, "error": "system_update_in_progress"})
        self.sup.library.command.return_value = {"ok": True}
        self.assertEqual(Supervisor.handle(self.sup, None, {"cmd": "library"}), {"ok": True})

    def test_verified_update_remains_installable_when_discovery_goes_offline(self):
        service = self.service
        service.state = "ready"
        service.available = {"version": "1.2.0"}
        worker = threading.Event()
        with patch.object(releases, "candidate", side_effect=OSError("offline")), \
                patch.object(self.store, "close", side_effect=worker.set):
            service.start(service.check, True)
            self.assertTrue(worker.wait(5))
        self.assertEqual(service.status()["state"], "ready")
        self.assertEqual(service.status()["available"], {"version": "1.2.0"})

    def run_command(self, cmd):
        with self.sup.lock:
            self.assertTrue(self.service.command(cmd, {})["ok"])
            worker = self.service.worker
        worker.join(5)
        self.assertIsNone(self.service.worker)
        return self.service.status()

    def test_sqlite_check_failure_and_unexpected_install_failure_leave_transient_states(self):
        service = self.service
        service.root = {"state": "rolled_back", "attempt": "previous"}
        with patch.object(releases, "candidate", return_value=None), \
                patch.object(service, "setting", side_effect=sqlite3.OperationalError("database is full")):
            status = self.run_command("update_check")
        self.assertFalse(status["rollback"]["seen"])
        self.assertEqual((status["state"], status["error"]), ("error", "database is full"))
        service.state = "ready"
        service.available = {"version": "1.2.0", "channel": "stable"}
        self.sup.game = object()
        self.sup.quit.side_effect = RuntimeError("unexpected failure")
        status = self.run_command("update_apply")
        self.assertEqual((status["state"], status["error"]), ("error", "unexpected failure"))
        self.assertFalse(service.blocked())
        self.assertIsNone(service.install_lock)

    def test_preflight_failures_keep_the_verified_update_ready_for_offline_retry(self):
        service = self.service
        service.stage.mkdir(parents=True)
        service.available = {"version": "1.2.0", "channel": "stable"}
        service.state = "ready"
        self.sup.game = object()
        self.sup.quit.return_value = {"ok": False, "error": "still saving"}
        status = self.run_command("update_apply")
        self.assertEqual((status["state"], status["error"]), ("ready", "still saving"))
        self.sup.game = None
        with (service.stage / ".stage.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            status = self.run_command("update_apply")
            self.assertEqual(status["state"], "ready")
            self.assertIn("staged", status["error"])
        with patch.object(service, "staged_manifest", return_value=service.available), \
                patch("updater.service.subprocess.run") as run:
            self.assertEqual(self.run_command("update_apply")["state"], "rebooting")
            run.assert_called_once()

    def test_interrupted_publication_leaves_no_manifest_and_resumes(self):
        service = self.service
        service.stage.mkdir(parents=True)
        data = b"download"
        doc = {"board": "pi5", "channel": "stable", "version": "1.2.0",
               "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        raw = json.dumps(doc).encode()
        partial = service.stage / (doc["sha256"] + ".part")
        partial.write_bytes(data)
        manifest = service.stage / "manifest.json"
        signature = service.stage / "manifest.json.sig"
        manifest.write_bytes(raw)
        signature.write_bytes(b"signature")
        service.restore()  # A previous release published its manifest before the bundle.
        self.assertFalse(manifest.exists())
        self.assertTrue(partial.exists())
        replace = Path.replace

        def fail_bundle(path, target):
            if path == partial:
                raise OSError("interrupted")
            return replace(path, target)

        with patch.object(releases, "candidate", return_value=(doc, raw, b"signature", "canonical")):
            with patch.object(Path, "replace", fail_bundle), \
                    self.assertRaisesRegex(OSError, "interrupted"):
                service.check(True)
            self.assertFalse(manifest.exists())
            self.assertTrue(partial.exists())
            service.check(True)
        self.assertEqual(service.state, "ready")
        self.assertEqual(manifest.read_bytes(), raw)
        self.assertEqual(signature.read_bytes(), b"signature")
        service.state, service.available = "idle", None
        with patch("updater.service.verify_manifest", return_value=doc):
            service.restore()
        self.assertEqual((service.state, service.available), ("ready", doc))

    def test_apply_reports_the_root_error_until_the_next_successful_check(self):
        s = self.service
        journal = self.root / "data/system/updater/state.json"
        journal.parent.mkdir(parents=True)
        journal.write_text(json.dumps({"state": "error", "reason": "Inactive partition is mounted"}))
        with patch("updater.service.subprocess.run", side_effect=subprocess.CalledProcessError(1, "systemctl")):
            with self.assertRaisesRegex(ValueError, "Inactive partition is mounted"):
                s.apply("rollback")
        self.assertEqual(s.status()["error"], "Inactive partition is mounted")
        s.change("up_to_date")
        self.assertIsNone(s.status()["error"])

    def test_replaced_local_stage_cannot_install_a_different_release_than_confirmed(self):
        service = self.service
        service.stage.mkdir(parents=True)
        service.available = {"version": "1.2.0"}
        with patch.object(service, "staged_manifest", return_value={"version": "1.3.0"}), \
                patch("updater.service.subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "staged release changed"):
                service.apply("install")
            run.assert_not_called()

    def test_selection_compares_signed_versions_and_skips_incompatible_releases(self):
        docs = {}
        rows = [{"tag_name": "images-111", "assets": []}]
        for tag in ["v1.0.0", "v1.2.0", "v1.3.0", "v1.2.1-rc.2"]:
            version = tag[1:]
            base = "couchmix-ota-pi5-" + tag
            doc = {"version": version, "tag": tag, "board": "pi5", "asset": base + ".tar.zst",
                   "min_from_version": "1.2.0" if tag == "v1.3.0" else None}
            name = base + "-manifest.json"
            rows.append({"tag_name": tag, "assets": [{"name": n} for n in (name, name + ".sig", doc["asset"])]})
            docs[name] = json.dumps(doc).encode()
            docs[name + ".sig"] = b"signature"
        client = Mock()
        client.api.return_value = rows
        client.fetch.side_effect = lambda url, **kwargs: docs[url.rsplit("/", 1)[1]]
        with patch.object(releases, "verify_manifest", side_effect=lambda raw, *_: json.loads(raw)):
            def choose(channel, installed="1.1.0-beta.4", failed=None):
                result = releases.candidate(client, "pi5", installed, channel, None, failed)
                return result[0]["version"] if result else None
            self.assertEqual(choose("stable"), "1.2.0")
            self.assertEqual(choose("beta"), "1.2.1-rc.2")
            self.assertEqual(choose("beta", failed="1.2.1-rc.2"), "1.2.0")
            self.assertIsNone(choose("stable", installed="2.0.0-beta.1"))
            self.assertEqual(choose("stable", installed="1.2.0-dev.2"), "1.2.0")
            self.assertEqual(choose("beta", installed="1.2.1-0.dev.5", failed="1.3.0"), "1.2.1-rc.2")

    def test_dropped_connection_resumes_from_the_canonical_url(self):
        data = b"123456789"
        doc = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        requests = []
        @contextlib.contextmanager
        def request(url, range_start, timeout):
            requests.append((url, range_start))
            response = io.BytesIO(data[4:] if range_start else data[:4])
            response.status = 206 if range_start else 200
            response.headers = {"Content-Range": "bytes 4-8/9"}
            yield response
        path = releases.download(Mock(request=request), "canonical", self.root, doc, lambda: False, lambda _: None)
        self.assertEqual(path.read_bytes(), data)
        self.assertEqual(requests, [("canonical", 0), ("canonical", 4)])

    def test_resume_partial_and_reject_bad_ranges_and_digests(self):
        data = b"updating a small test image"
        digest = hashlib.sha256(data).hexdigest()
        doc = {"sha256": digest, "size": len(data)}
        path = self.root / (digest + ".part")
        path.write_bytes(data[:4])
        client = Mock()
        @contextlib.contextmanager
        def request(url, range_start, timeout):
            self.assertEqual(url, "canonical")
            self.assertEqual(range_start, 4)
            stream = io.BytesIO(data[4:])
            stream.status = 206
            stream.headers = headers
            yield stream
        client.request = request
        headers = {"Content-Range": "bytes 3-7/8"}
        with self.assertRaisesRegex(ValueError, "resume position"):
            releases.download(client, "canonical", self.root, doc, lambda: False, lambda _: None)
        headers["Content-Range"] = f"bytes 4-{len(data)-1}/{len(data)}"
        self.assertEqual(releases.download(client, "canonical", self.root, doc, lambda: False,
                                           lambda _: None).read_bytes(), data)
        path.write_bytes(b"X" * len(data))
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            releases.download(client, "canonical", self.root, doc, lambda: False, lambda _: None)
        self.assertFalse(path.exists())
