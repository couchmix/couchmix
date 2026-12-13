from contextlib import ExitStack, contextmanager, nullcontext
from io import StringIO
import tempfile
import unittest
from uuid import UUID
from pathlib import Path
from unittest.mock import Mock, patch

from couchmix_system import installer as i


def internal():
    return {"path": "/dev/nvme0n1", "type": "disk", "tran": "nvme", "size": 32 << 30,
            "diskseq": "42", "maj:min": "259:1", "pttype": "gpt", "children": [
                {"type": "part", "partn": n, "partlabel": label, "partuuid": str(UUID(int=n)), "start": (2048, 1050624, 9439232, 17827840)[n-1],
                 "parttype": i.ESP_TYPE if n == 1 else i.LINUX_TYPE, "maj:min": f"259:{1+n}",
                 "size": (i.ESP_SIZE, i.SLOT_SIZE, i.SLOT_SIZE, 12 << 30)[n - 1],
                 "fstype": ("vfat", "ext4", None, "ext4")[n - 1]} for n, label in enumerate(i.LABELS, 1)]}


def live():
    return {"path": "/dev/sda", "type": "disk", "tran": "usb", "pttype": "gpt", "children": [
        {"type": "part", "partlabel": "COUCHMIX_USB", "mountpoints": ["/boot/couchmix-card"]},
        {"type": "part", "partlabel": "COUCHMIX_LIVE", "mountpoints": ["/"]}]}


class InstallerTests(unittest.TestCase):
    def test_usb_root_requires_both_live_labels_and_mounts_on_the_same_device(self):
        self.assertEqual(i.eligible_disks([live(), internal()])[0]["id"], "259:1:42:")
        for label in ("COUCHMIX", "ROOT_A"):
            usb = live()
            usb["children"][0]["partlabel"] = label
            self.assertFalse(i.eligible_disks([usb, internal()]))
        self.assertFalse(i.eligible_disks([dict(live(), tran=None, rm=True), internal()]))
        self.assertFalse(i.eligible_disks([live(), live(), internal()]))
        self.assertFalse(i.eligible_disks([internal()]))

    def test_skip_disk_without_identity_and_busy_removable_or_usb_targets(self):
        for change in ({"diskseq": ""}, {"tran": "usb"}, {"rm": True}, {"ro": True},
                       {"children": [{"type": "part", "mountpoints": ["[SWAP]"]}]},
                       {"children": [{"type": "part", "children": [{"type": "crypt"}]}]}):
            self.assertFalse(i.eligible_disks([live(), dict(internal(), **change)]))

    def test_repair_requires_exact_types_positions_sizes_and_data(self):
        disk = internal()
        self.assertTrue(i.repair_layout(disk))
        disk["children"][0]["fstype"] = None
        self.assertTrue(i.repair_layout(disk))
        for index, change in ((3, {"fstype": "xfs"}), (0, {"parttype": i.LINUX_TYPE}), (1, {"size": 1024}),
                              (3, {"partn": 5}), (1, {"partuuid": str(UUID(int=3))}), (3, {"start": 9439232}), (3, {"partlabel": "Other"})):
            disk = internal()
            disk["children"][index].update(change)
            self.assertFalse(i.eligible_disks([live(), disk])[0]["repair"])

    @patch.object(i, "device_tree", return_value=[live(), internal()])
    @patch.object(i, "live_release", return_value=True)
    def test_start_requires_current_identity_confirmation_and_boolean_repair(self, release, devices):
        service = i.Installer(lambda: None)
        disk, = service.wire()["disks"]
        valid = {"target": disk["path"], "id": disk["id"], "confirm": True}
        for params in ({"id": "stale"}, {"confirm": "yes"}, {"repair": "true"}, {"target": "/dev/sda"}):
            self.assertFalse(service.start(dict(valid, **params))["ok"])
        with patch.object(i.threading, "Thread") as thread:
            self.assertTrue(service.start(dict(valid, repair=True))["ok"])
            self.assertTrue(thread.call_args.kwargs["args"][1])
            self.assertFalse(service.start(valid)["ok"])

    def test_preseed_survives_live_consumption_and_is_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            card, seed, esp = root / "usb", root / "seed", root / "esp"
            card.mkdir()
            esp.mkdir()
            with patch.object(i, "CARD", card), patch.object(i, "PRESEED", seed), patch.object(i, "live_release", return_value=True):
                wifi = card / "couchmix-wifi.json"
                wifi.write_text('{"ssid":"test"}')
                i.cache_preseeds()
                wifi.unlink()
                # A second live-USB boot with no fresh preseeds keeps the cache.
                i.cache_preseeds()
                i.copy_preseeds(esp)
                self.assertEqual(seed.stat().st_mode & 0o777, 0o700)
                self.assertEqual((esp / wifi.name).read_text(), '{"ssid":"test"}')
                self.assertEqual((seed / wifi.name).stat().st_mode & 0o777, 0o600)

    def test_copy_live_state_carries_bt_wifi_and_country_privately(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bt, nm, country, data = root / "bt", root / "nm", root / "wifi-country", root / "data"
            pad = bt / "44:F7:9F:49:22:CA/E4:17:D8:C5:97:08"
            pad.mkdir(parents=True)
            (pad / "info").write_text("[General]\nName=Pro Controller\n")
            (pad / "escape").symlink_to("/etc/passwd")
            nm.mkdir()
            (nm / "Azule.nmconnection").write_text("[connection]\nid=Azule\n")
            (nm / "ignored.txt").write_text("nope")
            (nm / "link.nmconnection").symlink_to("/etc/passwd")
            country.write_text("US\n")
            with (patch.object(i, "LIVE_BLUETOOTH", bt), patch.object(i, "LIVE_NM_CONNECTIONS", nm),
                  patch.object(i, "LIVE_WIFI_COUNTRY", country)):
                i.copy_live_state(data)
            copied_bt = data / "system/bluetooth/44:F7:9F:49:22:CA/E4:17:D8:C5:97:08/info"
            self.assertEqual(copied_bt.read_text(), "[General]\nName=Pro Controller\n")
            self.assertEqual(copied_bt.stat().st_mode & 0o777, 0o600)
            self.assertFalse((copied_bt.parent / "escape").exists())
            copied_nm = data / "system/nm/system-connections/Azule.nmconnection"
            self.assertEqual(copied_nm.read_text(), "[connection]\nid=Azule\n")
            self.assertEqual(copied_nm.stat().st_mode & 0o777, 0o600)
            self.assertFalse((copied_nm.parent / "ignored.txt").exists())
            self.assertFalse((copied_nm.parent / "link.nmconnection").exists())
            self.assertEqual((data / "system/wifi-country").read_text(), "US\n")
            self.assertEqual((data / "system/wifi-country").stat().st_mode & 0o777, 0o644)

    def test_repair_marker_identifies_restored_slot_to_the_updater(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "etc").mkdir()
            (root / "esp").mkdir()
            release = root / "etc/couchmix-release"
            release.write_text("BOARD=x86_64\nVERSION=3.2.1-rc.1\nLAYOUT=ab\nSLOT=A\n")
            i.mark_repaired(root, root / "esp")
            self.assertEqual((root / "esp/couchmix-repaired").read_bytes(), b"3.2.1-rc.1\n")

    def test_boot_entry_matches_this_esp_and_signed_shim(self):
        existing = ("BootOrder: 0001,0002\nBoot0001* Couchmix HD(1,GPT,unrelated,0x1,0x100)/File(\\EFI\\debian\\shimx64.efi)\n"
                    "Boot0002* Couchmix HD(1,GPT,selected,0x1,0x100)/File(\\EFI\\debian\\shimx64.efi)\n")
        with patch.object(i.subprocess, "check_output", return_value=existing), patch.object(i, "run") as run:
            i.boot_entry("/dev/sda", "selected")
            run.assert_any_call("efibootmgr", "--bootorder", "0002,0001")
            i.boot_entry("/dev/sdb", "new")
            self.assertIn("--create", run.call_args.args)

    def test_install_succeeds_with_boot_menu_note_when_efibootmgr_fails(self):
        disk = internal()
        for err in (i.subprocess.CalledProcessError(1, ["efibootmgr"]), FileNotFoundError("efibootmgr")):
            with self.subTest(err=type(err).__name__), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                card, esp, root = [work / n for n in ("usb", "esp", "root")]
                for directory in (card, esp, root / "etc"):
                    directory.mkdir(parents=True)
                (card / "couchmix-boot.txt").write_text("couchmix-boot 1\nboard=x86_64\n")
                (root / "etc/couchmix-release").write_text("SLOT=A\nVERSION=1.2.3\n")
                for label in i.LABELS:
                    (work / label).write_bytes(label.encode())
                disk["path"] = "/dev/nvme0n1"
                reports = []

                @contextmanager
                def pin(node):
                    yield str(work / node.get("partlabel", "disk"))

                def fake_run(*args, **kwargs):
                    if args[0] == "dd":
                        (work / "ROOT_B").write_bytes(b"zero")

                with ExitStack() as stack:
                    for name, value in dict(
                        LOCK=work / "lock", CARD=card, selected=lambda *_: disk,
                        pin_device=pin,
                        mounted=lambda _dev, _path, fs: nullcontext(esp if fs == "vfat" else root),
                        run=fake_run, write_slot=lambda _: None,
                        boot_entry=Mock(side_effect=err),
                        report=lambda pct, msg: reports.append((pct, msg)),
                    ).items():
                        stack.enter_context(patch.object(i, name, value))
                    stack.enter_context(patch.object(i.subprocess, "run"))
                    with patch("sys.stderr", new_callable=StringIO) as stderr:
                        i.install(disk["path"], "identity", repair=True)
                self.assertEqual((work / "ROOT_B").read_bytes(), b"zero")
                self.assertEqual(reports[-1][0], 100)
                self.assertIn("UEFI boot menu", reports[-1][1])
                self.assertIn("fallback loader", stderr.getvalue())

    def test_repair_orders_slot_a_and_esp_before_clearing_standby(self):
        disk = internal()
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            card, esp, root = [work / n for n in ("usb", "esp", "root")]
            for directory in (card, esp, root / "etc"):
                directory.mkdir(parents=True)
            (card / "couchmix-boot.txt").write_text("couchmix-boot 1\nboard=x86_64\n")
            (root / "etc/couchmix-release").write_text("SLOT=A\nVERSION=1.2.3\n")
            for label in i.LABELS:
                (work / label).write_bytes(label.encode())
            disk["path"] = "/dev/nvme0n1"

            @contextmanager
            def pin(node):
                self.assertNotEqual(node.get("partlabel"), "DATA")
                yield str(work / node.get("partlabel", "disk"))

            def mount(device, path, fs):
                return nullcontext(esp if fs == "vfat" else root)

            for failure in ("selector", "sync", None):
                calls = []
                def checked_run(*args, **kwargs):
                    if "init-card" in args:
                        calls.append("selector")
                    elif args[:2] == ("sync", "-f") and args[-1] == esp:
                        calls.append("sync")
                    elif args[0] == "dd":
                        self.assertEqual(calls, ["write A", "selector", "sync", "boot entry"])
                        self.assertEqual((esp / "couchmix-boot.txt").read_text(), (card / "couchmix-boot.txt").read_text())
                        self.assertEqual((esp / "couchmix-repaired").read_text(), "1.2.3\n")
                        self.assertIn("of=" + str(work / "ROOT_B"), args)
                        (work / "ROOT_B").write_bytes(b"zero")
                    if failure and calls and calls[-1] == failure:
                        raise OSError("injected " + failure + " failure")

                with self.subTest(failure=failure), ExitStack() as stack:
                    for name, value in dict(LOCK=work/"lock", CARD=card, selected=lambda *_: disk,
                                            pin_device=pin, mounted=mount, run=checked_run,
                                            write_slot=lambda _: calls.append("write A"),
                                            boot_entry=lambda *_: calls.append("boot entry"), report=lambda *_: None).items():
                        stack.enter_context(patch.object(i, name, value))
                    stack.enter_context(patch.object(i.subprocess, "run"))
                    if failure:
                        with self.assertRaisesRegex(OSError, failure):
                            i.install(disk["path"], "identity", repair=True)
                        self.assertEqual((work / "ROOT_B").read_bytes(), b"ROOT_B")
                    else:
                        i.install(disk["path"], "identity", repair=True)
                        self.assertEqual((work / "ROOT_B").read_bytes(), b"zero")
                    self.assertEqual((work / "DATA").read_bytes(), b"DATA")

    def test_repair_formats_only_an_unusable_esp_and_does_not_retry_body_errors(self):
        mount_failure = i.subprocess.CalledProcessError(32, ["mount", "-t", "vfat"])
        for kind, attempts, formats in (("vfat", [nullcontext("kept")], 0),
                                        ("vfat", [mount_failure, nullcontext("rebuilt")], 1),
                                        (None, [nullcontext("rebuilt")], 1)):
            with (self.subTest(kind=kind, formats=formats), patch.object(i.subprocess, "run") as fsck,
                  patch.object(i, "run") as run, patch.object(i, "mounted", side_effect=attempts)):
                with self.assertRaisesRegex(ValueError, "EFI history"):
                    with i.mounted_esp("/pinned/esp", Path("/mnt"), True, kind) as esp:
                        self.assertEqual(esp, "rebuilt" if formats else "kept")
                        raise ValueError("EFI history")
                self.assertEqual(fsck.call_count, int(kind == "vfat"))
                self.assertEqual(run.call_count, formats)
                if formats:
                    run.assert_called_once_with("mkfs.vfat", "-F32", "-n", "COUCHMIX", "/pinned/esp")

    def test_helper_failure_includes_bounded_diagnostics_and_exit(self):
        with patch.object(i, "live_release", return_value=False):
            service = i.Installer(lambda: None)
        for code, lines, expected in ((127, "Not authorized by polkit.\n", "authorization failed"),
                                      (1, "x"*3500 + " could not read the ESP\n", "could not read the ESP"),
                                      (1, '{"error": "The target was disconnected."}\n', "target was disconnected")):
            with self.subTest(code=code, expected=expected):
                process = Mock(stdout=StringIO(lines))
                process.wait.return_value = code
                with patch.object(i.subprocess, "Popen", return_value=nullcontext(process)):
                    service._worker({"path": "/dev/nvme0n1", "id": "test"}, False)
                self.assertEqual(service.wire()["phase"], "error")
                self.assertIn(expected, service.wire()["message"])
                self.assertLessEqual(len(service.wire()["message"]), 640)
