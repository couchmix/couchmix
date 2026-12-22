"""Signed OTA verification, fixed partition writes and boot transaction recovery."""
import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[2]


def module(name, relative):
    spec = importlib.util.spec_from_file_location(name, REPO / relative)
    item = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(item)
    return item


artifacts = module("artifacts", "console/updater/artifacts.py")
slots = module("slots", "console/updater/slots.py")
device = module("device", "system/couchmix_system/device.py")
bootargs = module("bootargs", "system/couchmix_system/bootargs.py")
bootdisk = module("bootdisk", "system/couchmix_system/bootdisk.py")
with patch.dict(sys.modules, artifacts=artifacts, slots=slots, device=device, bootargs=bootargs, bootdisk=bootdisk):
    apply = module("apply", "system/updater/apply.py")
    early = module("earlyboot", "system/updater/earlyboot.py")
    with patch.dict(sys.modules, apply=apply, board_slot=Mock(), earlyboot=early):
        service = module("service", "system/updater/service.py")
    stage = module("stage", "console/updater/stage.py")
health = module("healthcheck", "console/updater/healthcheck.py")


class UpdateApply(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.stack = self.enterContext(contextlib.ExitStack())
        self.staging = self.work / "staging"
        self.staging.mkdir()
        self.keys = self.work / "signers"
        for obj, name, value in ((apply, "STAGE", self.staging), (apply, "CONTROL", self.work),
                                 (apply, "KEYS", self.keys), (service, "STATE", self.work / "state.json"),
                                 (early, "TRIAL_FLAG", self.work / "trial"),
                                 (early, "CONFIRMED", self.work / "confirmed"),
                                 (service, "REPAIRED", self.work / "repaired")):
            self.stack.enter_context(patch.object(obj, name, value))
        self.current = {"LAYOUT": "ab", "BOARD": "rock5c", "VERSION": "1.0.0", "SLOT": "A", "REVISION": "1234567"}
        self.profile = device.profile_for(self.current["BOARD"])
        self.stack.enter_context(patch.object(service, "load_profile", return_value=self.profile))
        self.manifest = {"schema": 1, "tag": "v1.1.0", "version": "1.1.0", "revision": "abcdef0",
                         "board": "rock5c", "channel": "stable", "asset": "couchmix-ota-rock5c-v1.1.0.tar.zst",
                         "size": 5, "sha256": hashlib.sha256(b"bytes").hexdigest()}

    def key(self, name):
        key = self.work / name
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
        with self.keys.open("a") as accepted:
            accepted.write("release@couchmix " + key.with_suffix(".pub").read_text())
        return key

    def sign(self, key, namespace="couchmix-ota-v1"):
        manifest = self.staging / "manifest.json"
        signature = self.staging / "manifest.json.sig"
        signature.unlink(missing_ok=True)
        manifest.write_text(json.dumps(self.manifest))
        subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-n", namespace, "-f", key, manifest], check=True)

    def test_inactive_write_stays_on_the_running_disk(self):
        for disk in ("mmcblk0", "mmcblk1"):
            for number, label in ((2, "ROOT_A"), (3, "ROOT_B")):
                part = self.work / disk / f"{disk}p{number}"
                part.mkdir(parents=True)
                (part / "partition").write_text(str(number))
                (part / "uevent").write_text("PARTNAME=" + label)
                (part / "size").write_text("8192")
        root = self.work / "mmcblk1/mmcblk1p2"
        with (patch.object(bootdisk, "mounted_partition", return_value=root),
              patch.object(bootdisk, "device_node", side_effect=lambda p: Path("/dev") / p.name)):
            self.assertEqual(apply.inactive_devices(self.profile, "B"), [(Path("/dev/mmcblk1p3"), 4194304)])
            with self.assertRaisesRegex(ValueError, "active root"):
                apply.inactive_devices(self.profile, "A")

    def test_only_verified_private_bytes_are_used(self):
        source = self.staging / "bundle.tar.zst"
        source.write_bytes(b"bytes")
        for signer in ("active", "recovery"):
            key = self.key(signer)
            self.sign(key)
            with apply.verified_bundle(self.current) as (doc, immutable):
                source.write_bytes(b"EVIL!")
                self.assertEqual((doc["tag"], immutable.read()), ("v1.1.0", b"bytes"))
            with self.assertRaisesRegex(ValueError, "checksum"):
                with apply.verified_bundle(self.current):
                    pass
            source.write_bytes(b"bytes")
        self.sign(key, "other")
        with self.assertRaisesRegex(ValueError, "signature"):
            with apply.verified_bundle(self.current):
                pass
        self.sign(key)
        (self.staging / "manifest.json").write_text(json.dumps({**self.manifest, "revision": "fffffff"}))
        with self.assertRaisesRegex(ValueError, "signature"):
            with apply.verified_bundle(self.current):
                pass
        self.sign(key)
        self.keys.write_text("")
        with self.assertRaisesRegex(ValueError, "signature"):
            with apply.verified_bundle(self.current):
                pass

    def test_root_policy_precedes_any_bundle_open(self):
        key = self.key("active")
        self.sign(key)
        for override in ({"BOARD": "pi5"}, {"VERSION": "1.1.0"}, {"VERSION": "1.2.0"}, {"VERSION": "broken"}):
            with self.assertRaisesRegex(ValueError, "incompatible"):
                with apply.verified_bundle({**self.current, **override}):
                    pass
        self.manifest["min_from_version"] = "1.0.1"
        self.sign(key)
        with self.assertRaisesRegex(ValueError, "incompatible"):
            with apply.verified_bundle(self.current):
                pass

    def test_stage_rejects_symlink_and_fifo(self):
        key = self.key("active")
        self.sign(key)
        source = self.staging / "bundle.tar.zst"
        source.symlink_to(self.work / "active")
        with self.assertRaises(OSError):
            with apply.verified_bundle(self.current):
                pass
        source.unlink()
        import os
        os.mkfifo(source)
        with self.assertRaisesRegex(ValueError, "regular"):
            with apply.verified_bundle(self.current):
                pass

    def test_local_stage_publishes_exact_files(self):
        key = self.key("release")
        self.sign(key)
        bundle = self.work / "release.tar.zst"
        bundle.write_bytes(b"bytes")
        dest = self.work / "local-stage"
        dest.mkdir()
        manifest, sig = self.staging / "manifest.json", self.staging / "manifest.json.sig"
        self.assertEqual(stage.stage(manifest, sig, bundle, dest, self.keys), self.manifest)
        self.assertEqual((dest / "bundle.tar.zst").read_bytes(), b"bytes")
        bundle.write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "checksum"):
            stage.stage(manifest, sig, bundle, dest, self.keys)
        self.assertEqual((dest / "bundle.tar.zst").read_bytes(), b"bytes")

    @unittest.skipUnless(shutil.which("zstd"), "requires the image's zstd decoder")
    def test_verified_tar_writes_expected_images_and_deltas_only(self):
        archive = self.work / "bundle.tar"
        names = ["rootfs.img", "rootfs-b.delta", "boot.img", "boot-b.delta"]
        def pack(names):
            with tarfile.open(archive, "w") as out:
                for name in names:
                    data = (slots.HEADER.pack(slots.MAGIC, 1024) + slots.RECORD.pack(512, 512) + b"b" * 512
                            + slots.RECORD.pack(1024, 0)) if name.endswith(".delta") else b"a" * 1024
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    out.addfile(info, io.BytesIO(data))
            compressed = archive.with_suffix(".tar.zst")
            subprocess.run(["zstd", "-q", "-f", archive, "-o", compressed], check=True)
            return compressed
        targets = [(self.work / "ROOT", 1024), (self.work / "BOOT", 1024)]
        for path, size in targets:
            path.write_bytes(b"c" * size)
        compressed = pack(names)
        for slot in ("A", "B"):
            with compressed.open("rb") as f:
                apply.write_devices(f, targets, slot, lambda _n: None)
            for path, _ in targets:
                self.assertEqual(path.read_bytes(), b"a" * 512 + (b"a" if slot == "A" else b"b") * 512)
        with compressed.open("rb") as f:
            apply.write_devices(f, [(path, 2048) for path, _ in targets], "B", lambda _n: None)
        with compressed.open("rb") as f, self.assertRaisesRegex(ValueError, "does not fit"):
            apply.write_devices(f, [(path, 512) for path, _ in targets], "B", lambda _n: None)
        with pack(["../DATA", *names]).open("rb") as f, self.assertRaisesRegex(ValueError, "expected regular"):
            apply.write_devices(f, targets, "B", lambda _n: None)
        self.assertFalse((self.work / "DATA").exists())

    def test_prepared_slot_pointers_and_regdom(self):
        root, boot = self.work, self.work / "boot"
        boot.mkdir()
        (root / "etc").mkdir()
        for board in ("rock5c", "opi5b", "pi5", "x86_64", "odin2portal", "odin3", "opi6"):
            for n in ("A", "B"):
                (root / "etc/couchmix-release").write_text(
                    f"BOARD={board}\nLAYOUT=ab\nSLOT={n}\nVERSION=1.1.0\nREVISION=abcdef0\n")
                fstab = (f"PARTLABEL=ROOT_{n} / ext4 defaults 0 1\nPARTLABEL=COUCHMIX /boot/couchmix-card vfat defaults 0 2\n"
                         f"PARTLABEL=DATA /data ext4 defaults 0 2\n")
                if board == "pi5":
                    fstab += f"PARTLABEL=BOOT_{n} /boot/firmware vfat defaults 0 2\n"
                    file = boot / "cmdline.txt"
                    file.write_text(f"root=PARTLABEL=ROOT_{n} rootwait cfg80211.ieee80211_regdom=US\n")
                elif board in ("x86_64", "odin2portal", "odin3", "opi6"):
                    file = boot / "couchmix-slot.cfg"
                    file.write_text(f"linux /vmlinuz root=PARTUUID=$couchmix_root_uuid couchmix.slot={n} ro cfg80211.ieee80211_regdom=US\n")
                else:
                    file = boot / "armbianEnv.txt"
                    file.write_text(f"rootdev=PARTLABEL=ROOT_{n}\nextraargs=panic=10 cfg80211.ieee80211_regdom=US\n")
                (root / "etc/fstab").write_text(fstab)
                pending = root / "etc/couchmix/fastboot-pending"
                if board in ("odin2portal", "odin3"):
                    pending.parent.mkdir(exist_ok=True)
                    pending.write_text("factory")
                apply.validate_slot(root, boot, device.profile_for(board), n, self.manifest, "CA")
                self.assertFalse(pending.exists())
                self.assertIn("cfg80211.ieee80211_regdom=CA", file.read_text())
                self.assertNotIn("=US", file.read_text())
                file.write_text("root=UUID=wont-boot\n")
                with self.assertRaisesRegex(ValueError, "wrong root"):
                    apply.validate_slot(root, boot, device.profile_for(board), n, self.manifest, None)

    def test_reconcile_requires_trial_health_then_sets_rollback(self):
        pending = {"state": "pending_boot", "target_version": "1.1.0", "target_revision": "abcdef0", "target_slot": "B",
                   "previous_version": "1.0.0", "previous_slot": "A", "pre_boot_hw": {}, "rollback_target": None}
        running = {**self.current, "SLOT": "B", "VERSION": "1.1.0", "REVISION": "abcdef0"}
        with patch.object(service, "health", side_effect=ValueError("lost wifi")), self.assertRaisesRegex(ValueError, "lost wifi"):
            service.reconcile(pending, running, {"trial": True})
        self.assertEqual(service.load()["state"], "verifying")
        with patch.object(service, "health"), patch.object(subprocess, "run"):
            service.reconcile(pending, running, {"trial": True})
        service.board_slot.run.assert_called_with("confirm")
        self.assertEqual((service.load()["state"], service.load()["rollback_target"]), ("idle", "1.0.0"))
        # Interrupted after FAT commit but before journal completion.
        pending.update(state="verifying", commit_intent=True)
        with patch.object(subprocess, "run"):
            service.reconcile(pending, running, {"trial": False})
        self.assertEqual(service.load()["state"], "idle")

    def test_install_confirm_then_optional_manual_rollback(self):
        current = self.current.copy()
        state = {"running": "A", "trial": False}
        calls = []
        def board_action(action):
            calls.append(action)
            if action == "trial":
                state["running"] = "B" if state["running"] == "A" else "A"
                state["trial"] = True
            elif action == "confirm":
                state["trial"] = False
        @contextlib.contextmanager
        def verified(_current):
            yield self.manifest, io.BytesIO(b"signed artifact")
        baseline = json.dumps({"bt_adapter": True, "wifi_iface": True, "drm_connected": True,
                               "display_audio_sink": True, "hdmi_audio_sink": True})
        with (patch.object(service, "release", return_value=current),
              patch.object(service, "policy"),
              patch.object(Path, "is_mount", return_value=True),
              patch.object(service.board_slot, "boot_status", return_value=state),
              patch.object(service.board_slot, "run", side_effect=board_action),
              patch.object(service, "health", return_value=baseline),
              patch.object(apply, "verified_bundle", verified),
              patch.object(apply, "inactive_devices", return_value=[]),
              patch.object(apply, "write_devices") as writer,
              patch.object(apply, "check_written") as checker,
              patch.object(subprocess, "run")):
            service.dispatch("install")
            writer.assert_called_once()
            self.assertEqual(service.load()["state"], "pending_boot")
            saved = service.load()["pre_boot_hw"]
            self.assertTrue(saved["hdmi_audio_sink"])
            self.assertNotIn("display_audio_sink", saved)
            self.assertIsNone(service.load()["rollback_target"])
            current.update(SLOT="B", VERSION="1.1.0", REVISION="abcdef0")
            service.dispatch("boot")
            self.assertEqual(service.load()["rollback_target"], "1.0.0")
            service.dispatch("rollback")
            self.assertEqual(service.load()["target_slot"], "A")
            current.update(self.current)
            service.dispatch("boot")
            self.assertEqual(service.load()["state"], "idle")
            self.assertIsNone(service.load()["rollback_target"])
            self.assertEqual(calls, ["trial", "confirm", "trial", "confirm"])
            self.assertEqual(checker.call_count, 2)

    def test_failed_manual_rollback_can_retry_with_full_previous_slot_identity(self):
        original = {"state": "idle", "attempt": "original-attempt", "rollback_target": "0.9.0",
                    "target_version": "1.0.0", "target_slot": "A", "target_revision": "1234567",
                    "previous_version": "0.9.0", "previous_slot": "B", "previous_revision": "1122334",
                    "pre_boot_hw": {"bt_adapter": True}, "manual_rollback": False}
        service.save(original.copy())
        with (patch.object(service, "release", return_value=self.current),
              patch.object(service, "policy"), patch.object(Path, "is_mount", return_value=True),
              patch.object(service.board_slot, "boot_status", return_value={"running": "A", "trial": False}),
              patch.object(service, "health", return_value="{}"),
              patch.object(apply, "inactive_devices", return_value=[]),
              patch.object(apply, "check_written") as validate,
              patch.object(service.board_slot, "run") as reboot):
            reboot.side_effect = subprocess.CalledProcessError(1, "systemctl")
            with self.assertRaises(subprocess.CalledProcessError):
                service.dispatch("rollback")
            failed = service.load()
            self.assertEqual(failed["state"], "error")
            for key, value in original.items():
                if key != "state":
                    self.assertEqual(failed[key], value, key)
            reboot.side_effect = subprocess.CalledProcessError(-15, "systemctl")
            service.dispatch("rollback")
            pending = service.load()
            self.assertEqual((pending["state"], pending["manual_rollback"], pending["target_version"],
                              pending["target_revision"], pending["target_slot"]),
                             ("pending_boot", True, "0.9.0", "1122334", "B"))
            self.assertNotEqual(pending["attempt"], original["attempt"])
            self.assertEqual(validate.call_count, 2)

    def test_interrupted_reboot_handoff_reconciles_the_actual_mounted_slot(self):
        # Abrupt termination is not a firmware rejection. No Python exception
        # handler runs on SIGTERM delivered to the installing process itself.
        state = {"state": "installing", "attempt": "new-install"}
        with (patch.object(service.board_slot, "run", side_effect=SystemExit(143)),
              self.assertRaises(SystemExit)):
            service.start_trial(state, self.current, "B", "1.1.0", "abcdef0", {}, rollback=False)
        self.assertEqual(service.load()["state"], "pending_boot")
        running = {**self.current, "SLOT": "B", "VERSION": "1.1.0", "REVISION": "abcdef0"}
        with (patch.object(service, "health"), patch.object(service.board_slot, "run") as confirm,
              patch.object(subprocess, "run")):
            service.reconcile(service.load(), running, {"trial": True})
        confirm.assert_called_once_with("confirm")
        self.assertEqual(service.load()["rollback_target"], "1.0.0")

    def test_install_failure_after_invalidation_keeps_boot_default(self):
        current = self.current.copy()
        state = {"running": "A", "trial": False}
        service.save({"state": "idle", "rollback_target": "0.9.0"})
        @contextlib.contextmanager
        def verified(_current):
            yield self.manifest, io.BytesIO(b"correctly signed, malformed filesystem")
        with (patch.object(service, "release", return_value=current),
              patch.object(service, "policy"),
              patch.object(Path, "is_mount", return_value=True),
              patch.object(service.board_slot, "boot_status", return_value=state),
              patch.object(service.board_slot, "run") as select,
              patch.object(service, "health", return_value="{}"),
              patch.object(apply, "verified_bundle", verified),
              patch.object(apply, "inactive_devices", return_value=[]),
              patch.object(apply, "write_devices"),
              patch.object(apply, "check_written", side_effect=ValueError("wrong root")),
              self.assertRaisesRegex(ValueError, "wrong root")):
            service.dispatch("install")
        select.assert_not_called()
        self.assertEqual(service.load()["state"], "error")
        self.assertIsNone(service.load()["rollback_target"])

    def test_failed_trial_and_manual_repair_reconciliation(self):
        pending = {"state": "pending_boot", "target_slot": "B", "target_version": "1.1.0"}
        service.reconcile(pending, self.current, {"trial": False})
        self.assertEqual(service.load()["failed_version"], "1.1.0")
        self.assertIsNone(service.load()["rollback_target"])
        service.REPAIRED.write_text("1.0.0\n")
        service.reconcile(pending, self.current, {"trial": False})
        self.assertEqual(service.load()["state"], "idle")
        self.assertFalse(service.REPAIRED.exists())

    def test_fastboot_repair_runs_before_broken_selector_and_stale_trial(self):
        current = {**self.current, "BOARD": "odin2portal", "SLOT": "B"}
        service.load_profile.return_value = device.profile_for("odin2portal")
        service.save({"state": "verifying", "target_slot": "A", "target_version": "1.1.0",
                      "rollback_target": "0.9.0"})
        with (patch.object(service, "release", return_value=current), patch.object(Path, "is_mount", return_value=True),
              patch.object(service.board_slot, "finish_repair", side_effect=[True, False]),
              patch.object(service.board_slot, "boot_status", return_value={
                  "running": "A", "default": "A", "trial": False}) as status,
              patch.object(subprocess, "run") as reboot):
            service.REPAIRED.write_text("1.0.0\n")
            service.dispatch("boot")
            status.assert_not_called()
            reboot.assert_called_once_with(["systemctl", "reboot"], check=True)
            current["SLOT"] = "A"
            service.dispatch("boot")
            self.assertEqual(service.load(), {"state": "idle", "rollback_target": None, "installed_version": "1.0.0"})
            self.assertFalse(service.REPAIRED.exists())

    def test_release_agrees_with_trusted_profile(self):
        release = self.work / "release"
        with patch.object(service, "RELEASE", release):
            for board in ("rock5c", "pi5"):
                fields = {**self.current, "BOARD": board}
                release.write_text("".join(f"{k}={v}\n" for k, v in fields.items()))
                if board == "rock5c":
                    self.assertEqual(service.release(), fields)
                else:
                    with self.assertRaises(ValueError):
                        service.release()
            service.load_profile.side_effect = ValueError("invalid configuration ownership")
            with self.assertRaisesRegex(ValueError, "ownership"):
                service.release()

    def test_trial_markers_on_pi_and_kernel_command_line(self):
        flag, cmdline = self.work / "tryboot", self.work / "cmdline"
        for arg, trial in (("quiet", False), ("couchmix.trial=1", True),
                           ("couchmix.spike_trial=1", True), ("couchmix.trial=11", False)):
            cmdline.write_text("root=PARTLABEL=ROOT_B " + arg)
            self.assertEqual(early.early_trial(flag, cmdline), trial)
        flag.write_bytes(bytes([0, 0, 0, 1]))
        self.assertTrue(early.early_trial(flag, cmdline))

    def test_deadline_uses_early_boot_flags_and_forces_fallback(self):
        with (patch.object(early, "early_trial", return_value=True), patch.object(early.time, "sleep"),
              patch.object(early, "keep_journal") as journal, patch.object(subprocess, "run") as reboot):
            early.deadline()
        journal.assert_called_once()
        reboot.assert_called_once_with(["systemctl", "reboot", "--force"], check=True)

    def test_emergency_reboots_on_trial_and_reveals_before_sulogin_otherwise(self):
        with (patch.object(early, "early_trial", return_value=True),
              patch.object(early, "keep_journal") as journal,
              patch.object(early, "reveal") as reveal,
              patch.object(early.os, "execv") as execv):
            early.emergency()
        journal.assert_called_once()
        reveal.assert_not_called()
        execv.assert_called_once_with("/usr/bin/systemctl", ["systemctl", "reboot", "--force"])

        with (patch.object(early, "early_trial", return_value=False),
              patch.object(early, "reveal", side_effect=RuntimeError("boom")) as reveal,
              patch.object(early.os, "execv") as execv):
            early.emergency()
        reveal.assert_called_once_with("emergency mode", show_cursor=True, mirror_stderr=True, include_session=False)
        execv.assert_called_once_with("/usr/lib/systemd/systemd-sulogin-shell", ["systemd-sulogin-shell", "emergency"])

    def test_reveal_skips_trial_and_writes_sanitized_summary_to_tty3(self):
        with (patch.object(early, "early_trial", return_value=True),
              patch.object(early, "activate_vt") as activate,
              patch.object(early, "_write_tty") as write_tty):
            self.assertFalse(early.reveal())
        activate.assert_not_called()
        write_tty.assert_not_called()

        # Once a trial is confirmed, reveal must work for the remainder of that boot.
        early.CONFIRMED.touch()
        tty3 = self.work / "tty3"
        tty3.write_bytes(b"")
        order = []
        with (patch.object(early, "early_trial", return_value=True),
              patch.object(early, "REVEAL_TTY", tty3),
              patch.object(early, "_write_tty", side_effect=lambda *_a: order.append("write") or True),
              patch.object(early, "activate_vt", side_effect=lambda *_a: order.append("activate") or True),
              patch.object(early, "_run", return_value=""),
              patch.object(early, "_user_account", return_value=None)):
            self.assertTrue(early.reveal())
        self.assertEqual(order, ["write", "activate"])
        early.CONFIRMED.unlink()

        release = self.work / "couchmix-release"
        release.write_text("BOARD=pi5\nVERSION=0.3.0\nSLOT=A\nLAYOUT=ab\n")
        console_active = self.work / "console-active"
        console_active.write_text("ttyFIQ0\n")

        def fake_run(cmd, **_kwargs):
            if cmd[:2] == ["ip", "-o"]:
                return "2: eth0    inet 192.168.1.42/24 brd 192.168.1.255 scope global eth0\n"
            if cmd[:2] == ["systemctl", "--failed"]:
                return "getty@tty1.service loaded failed failed Getty on tty1\n"
            if "tail" in cmd:
                return "\x1b[31mEGL init failed\x1b[0m\x07\na\u009b2Jb\n"
            if cmd[:1] == ["journalctl"]:
                return "[   12.345] \x1b]0;title\x07kernel: bad display\n-- No entries --\n"
            if "--user" in cmd:
                return "couchmix-launcher.service loaded failed failed Launcher\n"
            return ""

        account = Mock(pw_uid=1000, pw_name="couchmix", pw_dir="/home/couchmix")
        stderr = io.StringIO()
        stderr.isatty = lambda: True

        with (patch.object(early, "early_trial", return_value=False),
              patch.object(early, "RELEASE", release),
              patch.object(early, "REVEAL_TTY", tty3),
              patch.object(early, "CONSOLE_ACTIVE", console_active),
              patch.object(early, "activate_vt", return_value=True) as activate,
              patch.object(early, "_run", side_effect=fake_run),
              patch.object(early, "_user_account", return_value=account),
              patch.object(Path, "is_socket", return_value=True),
              patch.object(early.sys, "stderr", stderr)):
            self.assertTrue(early.reveal("emergency mode", show_cursor=True, mirror_stderr=True, include_session=True))

        activate.assert_called_once_with(early.REVEAL_VT)
        written = tty3.read_text()
        self.assertTrue(written.startswith("\x1b[?25h\n"))
        self.assertIn("Couchmix did not boot cleanly (emergency mode)", written)
        self.assertIn("Board: pi5  Version: 0.3.0  Slot: A  Layout: ab  IP: 192.168.1.42", written)
        self.assertIn("getty@tty1.service loaded failed failed Getty on tty1", written)
        self.assertIn("couchmix-launcher.service loaded failed failed Launcher", written)
        self.assertIn("EGL init failed", written)
        self.assertIn("  ab\n", written)
        self.assertIn("kernel: bad display", written)
        self.assertNotIn("\x1b[31m", written)
        self.assertNotIn("\x07", written)
        self.assertNotIn("\u009b", written)
        self.assertNotIn("-- No entries --", written)
        # Serial-only console (RK3588) also mirrors to stderr.
        self.assertIn("Board: pi5", stderr.getvalue())

        # When tty3 is already in console/active (Pi, UEFI, x86_64), do not duplicate on stderr.
        console_active.write_text("ttyS0 tty3\n")
        stderr2 = io.StringIO()
        stderr2.isatty = lambda: True
        with (patch.object(early, "early_trial", return_value=False),
              patch.object(early, "RELEASE", release),
              patch.object(early, "REVEAL_TTY", tty3),
              patch.object(early, "CONSOLE_ACTIVE", console_active),
              patch.object(early, "activate_vt", return_value=True),
              patch.object(early, "_run", return_value=""),
              patch.object(early, "_user_account", return_value=None),
              patch.object(early.sys, "stderr", stderr2)):
            self.assertTrue(early.reveal("emergency mode", mirror_stderr=True, include_session=False))
        self.assertEqual(stderr2.getvalue(), "")

    def test_reveal_tolerates_invalid_utf8_and_c1_controls(self):
        out = early._run([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ok \\xff bad\\n')"])
        self.assertEqual(out, "ok \ufffd bad\n")
        self.assertEqual(early._sanitize_lines("a\u009b2Jb\n\u0084ok\u009b\n", max_lines=5), ["ab", "ok"])
        with (patch.object(early, "_addresses", side_effect=RuntimeError("boom")),
              patch.object(early, "_run", side_effect=RuntimeError("boom")),
              patch.object(early, "_user_account", side_effect=RuntimeError("boom"))):
            report = early.diagnostic_report("emergency mode", include_session=True)
        self.assertIn("Couchmix did not boot cleanly (emergency mode)", report)
        self.assertIn("IP: none", report)

    def test_reveal_handles_missing_vt_devices_cleanly(self):
        missing = self.work / "no-such-device"
        with (patch.object(early, "early_trial", return_value=False),
              patch.object(early, "TTY0", missing),
              patch.object(early, "REVEAL_TTY", missing),
              patch.object(early, "_run", return_value=""),
              patch.object(early, "_user_account", return_value=None)):
            self.assertTrue(early.reveal())
        self.assertFalse(missing.exists())


class HealthTests(unittest.TestCase):
    def test_display_audio_and_legacy_name_report_the_same_hardware(self):
        for output in (None, "USB-C DisplayPort Audio"):
            status = {"network": {"wifi": []}, "display": {"outputs": ["DP-1"]}, "sound": {"output": output}}
            with patch.object(health, "request", side_effect=[{}, status]):
                baseline = health.hardware(None)
            self.assertEqual(baseline["display_audio_sink"], bool(output))
            self.assertEqual(baseline["hdmi_audio_sink"], bool(output))

    def test_baseline_diff_and_gpu_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Path(tmp)
            marker = runtime / "couchmix-launcher.ready"
            before = {"bt_adapter": True, "wifi_iface": True, "drm_connected": True, "hdmi_audio_sink": False}
            mark = {"pid": 123, "version": "1.1.0", "revision": "abcdef0", "frames_swapped": 1}
            marker.write_text(json.dumps(mark))
            with (patch.object(health, "user_units", return_value={"couchmix-launcher.service": 123}),
                  patch.object(health, "request", return_value={"versions": {"system": "abcdef0"}}),
                  patch.object(health, "hardware", return_value=before.copy()) as hw):
                health.check(runtime, "1.1.0", "abcdef0", before)
                hw.return_value["wifi_iface"] = False
                with self.assertRaisesRegex(ValueError, "wifi_iface"):
                    health.check(runtime, "1.1.0", "abcdef0", before)
                hw.return_value["wifi_iface"] = True
                marker.write_text(json.dumps({**mark, "frames_swapped": 0}))
                with self.assertRaisesRegex(ValueError, "frame"):
                    health.check(runtime, "1.1.0", "abcdef0", before)

    def test_healthy_soak_and_restarted_service(self):
        elapsed = [0]
        def sleep(seconds):
            elapsed[0] += seconds
        with patch.object(health, "check", return_value={"launcher": 1}):
            health.soak(None, "1.1.0", "abcdef0", {}, clock=lambda: elapsed[0], sleep=sleep)
        self.assertGreaterEqual(elapsed[0], 15)
        with (patch.object(health, "check", side_effect=[{"launcher": 1}, {"launcher": 2}]),
              self.assertRaisesRegex(ValueError, "PID")):
            health.soak(None, "1.1.0", "abcdef0", {}, clock=lambda: elapsed[0], sleep=sleep)


if __name__ == "__main__":
    unittest.main()
