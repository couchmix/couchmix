"""Fastboot USB transport, CLI flags, console reboot, and repair tests for SM8550 handhelds."""
from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_find import cd, ed_key
from cli_common import Fail
from kit import fat, flash, flash_fastboot as fb, flash_host, flash_image, repair, sparse

PUBLIC = ed_key("fastboot-test", "developer")

OPENABL_GETVAR = """
(bootloader) version-bootloader:1.3
(bootloader) product:OpenABL
(bootloader) unlocked:yes
(bootloader) max-download-size:0x30000000
(bootloader) partition-size:userdata: 0x600000000
(bootloader) partition-size:COUCHMIX: 0x8000000
(bootloader) partition-size:ROOT_A: 0x100000000
(bootloader) partition-size:ROOT_B: 0x100000000
(bootloader) partition-size:DATA: 0x1150000000
all: Done!!
Finished. Total time: 0.012s
"""

STOCK_GETVAR = """
(bootloader) version-bootloader:Odin2Portal10221218
(bootloader) product:Odin2Portal
(bootloader) unlocked:yes
(bootloader) max-download-size:0x30000000
(bootloader) partition-size:userdata: 0x195c000000
all: Done!!
"""


STOCK_ODIN3_GETVAR = """
(bootloader) version-bootloader:
(bootloader) product:sun
(bootloader) unlocked:yes
(bootloader) max-download-size:0x30000000
(bootloader) battery-soc-ok:yes
(bootloader) battery-voltage:4069
(bootloader) partition-size:userdata: 0x1394000000
all: Done!!
"""


def _fake_bootimg(cmdline="console=tty0"):
    buf = bytearray(4096 * 3)
    buf[:8] = b"ANDROID!"
    enc = cmdline.encode("ascii")
    buf[64:64 + len(enc)] = enc
    return bytes(buf)


def _fake_uefi_sparse_bootstrap(path, cmdline="console=tty0 rdinit=/init"):
    import importlib.util
    repo = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("odin3_boot_builder", repo / "image/boards/odin3/build-bootstrap.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    blocks = mod._pack_uefi_fat32_blocks(b"\x1f\x8bkernel", b"\x1f\x8binitrd", b"\xd0\x0d\xfe\xeddtb", cmdline=cmdline)
    path.write_bytes(mod._encode_sparse_blocks(blocks))
    return path


class FastbootUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.enterContext(mock.patch.object(fb, "cache_root", return_value=self.root / "cache"))

    def test_parse_keep_android(self):
        self.assertIsNone(fb.parse_keep_android(None))
        for raw, expected in [("0", 0), ("0G", 0), ("none", 0), ("24G", 24), ("24GiB", 24),
                              ("8", 8), ("96g", 96), (" 32 GB ", 32)]:
            self.assertEqual(fb.parse_keep_android(raw), expected)
        for bad in ("4G", "7", "97G", "128G", "abc", "-5G"):
            with self.assertRaises(Fail):
                fb.parse_keep_android(bad)

    def test_parse_devices_and_getvar(self):
        self.assertEqual(fb.parse_devices("496cb7ec\tfastboot\nother\trecovery\n"), ["496cb7ec"])
        vars_map, parts = fb.parse_getvar_all(OPENABL_GETVAR)
        self.assertEqual(vars_map["product"], "OpenABL")
        self.assertEqual(vars_map["version-bootloader"], "1.3")
        self.assertEqual(vars_map["unlocked"], "yes")
        self.assertEqual(parts["COUCHMIX"], 128 * fb.MIB)
        self.assertEqual(parts["ROOT_A"], 4 * fb.GIB)
        self.assertEqual(parts["ROOT_B"], 4 * fb.GIB)
        self.assertEqual(parts["userdata"], 24 * fb.GIB)

        target = fb.FastbootTarget("496cb7ec", "OpenABL", True, vars_map["version-bootloader"],
                                   0x30000000, parts)
        self.assertTrue(target.is_openabl)
        self.assertIsNone(target.board)
        self.assertTrue(target.has_couchmix_layout)
        stock_target = fb.FastbootTarget("496cb7ec", "Odin2Portal", True, "Odin2Portal10221218", 0x30000000, {})
        self.assertFalse(stock_target.is_openabl)
        self.assertEqual(stock_target.board, "odin2portal")
        odin3_stock = fb.FastbootTarget("90324a39", "sun", True, "", 0x30000000, {})
        self.assertFalse(odin3_stock.is_openabl)
        self.assertEqual(odin3_stock.board, "odin3")

        bad_parts = dict(parts, ROOT_A=2 * fb.GIB)
        self.assertFalse(fb.FastbootTarget("496cb7ec", "Odin2Portal", True, "OpenABL-1.3", 1, bad_parts).has_couchmix_layout)

    def test_layout_persistence_and_resolution(self):
        self.assertIsNone(fb.load_layout("496cb7ec"))
        custom = {
            "root_a_part": 19,
            "root_b_part": 20,
            "root_a_uuid": "d8acc1ad-6b7f-4575-8e48-8980927b3c6b",
            "root_b_uuid": "be583280-e4d9-44a0-9c1e-b4e2103330ab",
        }
        fb.save_layout("496cb7ec", custom)
        self.assertEqual(fb.load_layout("496cb7ec"), custom)

        target = fb.FastbootTarget("496cb7ec", "Odin2Portal", True, "OpenABL-1.3", 1, {"userdata": 1})
        self.assertEqual(fb.resolve_slot_layout(target), custom)
        # Cached root_a_part=19 must be rejected if userdata was removed (live ROOT_A is now 18).
        no_userdata = fb.FastbootTarget("496cb7ec", "Odin2Portal", True, "OpenABL-1.3", 1, {
            "COUCHMIX": fb.MIN_ESP_SIZE, "ROOT_A": fb.ROOT_SLOT_SIZE,
            "ROOT_B": fb.ROOT_SLOT_SIZE, "DATA": fb.MIN_DATA_SIZE,
        })
        with self.assertRaisesRegex(Fail, "expects ROOT_A at partition 19.*expects 18"):
            fb.resolve_slot_layout(no_userdata)
        other = fb.FastbootTarget("99999999", "Odin2Portal", True, "OpenABL-1.3", 1, {})
        with self.assertRaisesRegex(Fail, "no cached UFS slot UUIDs"):
            fb.resolve_slot_layout(other)
        self.assertEqual(fb.resolve_slot_layout(other, allow_defaults=True)["root_a_part"], 18)
        with self.assertRaises(Fail):
            fb.save_layout("496cb7ec", {"root_a_part": 19, "root_b_part": 19,
                                        "root_a_uuid": fb.DEFAULT_ROOT_A_UUID, "root_b_uuid": fb.DEFAULT_ROOT_B_UUID})

    def test_patch_bootimg_cmdline(self):
        src = self.root / "boot.img"
        dst = self.root / "patched.img"
        src.write_bytes(_fake_bootimg("clk_ignore_unused"))
        fb.patch_bootimg_cmdline(src, dst, "couchmix.android_gib=24")
        raw = dst.read_bytes()
        self.assertEqual(len(raw), len(src.read_bytes()))
        self.assertEqual(raw[64:576].split(b"\x00", 1)[0], b"clk_ignore_unused couchmix.android_gib=24")
        with self.assertRaisesRegex(Fail, "exceeds 511"):
            fb.patch_bootimg_cmdline(src, dst, "x" * 512)
        bad = self.root / "bad.img"
        bad.write_bytes(b"NOTBOOT!" + bytes(2048))
        with self.assertRaisesRegex(Fail, "not a valid Android boot image"):
            fb.patch_bootimg_cmdline(bad, dst, "a=b")

    def test_odin3_probe_and_uefi_sparse_bootstrap_staging(self):
        dev = flash_host.Recovery("fastboot", "usb1", True)
        with mock.patch.object(fb, "run_fastboot", side_effect=["90324a39\tfastboot\n", STOCK_ODIN3_GETVAR]):
            target = fb.probe(Path("/bin/fastboot"), dev, self.root, board=None)
            self.assertEqual(target.serial, "90324a39")
            self.assertEqual(target.board, "odin3")
            self.assertFalse(target.is_openabl)
            self.assertEqual(target.battery_mv, 4069)
            fb.check_abl_battery(target)

        uefi_boot = _fake_uefi_sparse_bootstrap(self.root / "odin3-bootstrap.img")
        self.assertEqual(fb._verify_bootstrap_file(uefi_boot), uefi_boot)
        patched = self.root / "odin3-patched.img"
        uncompressed = fb.patch_uefi_bootstrap_cmdline(uefi_boot, patched, "couchmix.android_gib=0")
        self.assertEqual(uncompressed, 67584 * 4096)
        _, _, _, entry_bytes = fb._inspect_uefi_sparse_bootstrap(patched)
        self.assertIn(b"options console=tty0 rdinit=/init couchmix.android_gib=0", entry_bytes)

        # Verify ensure_partitions flashes userdata (or DATA fallback when userdata is absent) and reboots.
        openabl_odin3 = fb.FastbootTarget("90324a39", "OpenABL", True, "1.3", 0x30000000, {"userdata": 78 * fb.GIB})
        partitioned = fb.FastbootTarget("90324a39", "OpenABL", True, "1.3", 0x30000000, {
            "COUCHMIX": 128 * fb.MIB, "ROOT_A": 4 * fb.GIB, "ROOT_B": 4 * fb.GIB, "DATA": 90 * fb.GIB,
        })
        calls = []

        def fake_fb(exe, args, device, work, **kw):
            calls.append(list(map(str, args)))
            return ""

        with mock.patch.object(fb, "run_fastboot", side_effect=fake_fb), \
             mock.patch.object(fb, "wait_for_fastboot", return_value=(dev, partitioned)):
            _, after, layout = fb.ensure_partitions(
                Path("fastboot"), openabl_odin3, dev, self.root,
                board="odin3", keep_android_gib=0, bootstrap_path=uefi_boot,
            )
        self.assertEqual(layout["root_a_part"], 18)
        self.assertEqual(calls[0][:4], ["-s", "90324a39", "flash", "userdata"])
        self.assertEqual(calls[1], ["-s", "90324a39", "reboot"])

        # Re-partitioning from a Couchmix-only (no userdata) layout stages onto DATA.
        calls.clear()
        with mock.patch.object(fb, "run_fastboot", side_effect=fake_fb), \
             mock.patch.object(fb, "wait_for_fastboot", return_value=(dev, partitioned)):
            fb.ensure_partitions(
                Path("fastboot"), partitioned, dev, self.root,
                board="odin3", keep_android_gib=0, repartition=True, bootstrap_path=uefi_boot,
            )
        self.assertEqual(calls[0][:4], ["-s", "90324a39", "flash", "DATA"])
        self.assertEqual(calls[1], ["-s", "90324a39", "reboot"])

    def test_probe_checks_product_and_unlock(self):
        dev = flash_host.Recovery("fastboot", "usb1", True)
        # Stock ABL product "Odin2Portal" auto-identifies odin2portal even without --board.
        with mock.patch.object(fb, "run_fastboot", side_effect=["496cb7ec\tfastboot\n", STOCK_GETVAR]):
            target = fb.probe(Path("/bin/fastboot"), dev, self.root, board=None)
            self.assertEqual(target.serial, "496cb7ec")
            self.assertEqual(target.board, "odin2portal")
            self.assertFalse(target.is_openabl)
        # OpenABL v1.3 reports product "OpenABL" and version-bootloader "1.3".
        with mock.patch.object(fb, "run_fastboot", side_effect=["496cb7ec\tfastboot\n", OPENABL_GETVAR]):
            target = fb.probe(Path("/bin/fastboot"), dev, self.root, board="odin2portal")
            self.assertTrue(target.is_openabl)
            self.assertTrue(target.has_couchmix_layout)
        # Shared product "OpenABL" without --board asks for --board unless serial is already known.
        with mock.patch.object(fb, "run_fastboot", side_effect=["496cb7ec\tfastboot\n", OPENABL_GETVAR]):
            with self.assertRaisesRegex(Fail, "--board odin2portal"):
                fb.probe(Path("/bin/fastboot"), dev, self.root, board=None)
        fb.save_layout("496cb7ec", fb.default_layout(target), board="odin2portal")
        with mock.patch.object(fb, "run_fastboot", side_effect=["496cb7ec\tfastboot\n", OPENABL_GETVAR]):
            target = fb.probe(Path("/bin/fastboot"), dev, self.root, board=None)
            self.assertEqual(target.serial, "496cb7ec")
        with mock.patch.object(fb, "run_fastboot", side_effect=["496cb7ec\tfastboot\n",
                                                                OPENABL_GETVAR.replace("OpenABL", "Pixel9")]):
            with self.assertRaisesRegex(Fail, "board mismatch"):
                fb.probe(Path("/bin/fastboot"), dev, self.root, board="odin2portal")
        with mock.patch.object(fb, "run_fastboot", side_effect=["496cb7ec\tfastboot\n",
                                                                OPENABL_GETVAR.replace("unlocked:yes", "unlocked:no")]):
            with self.assertRaisesRegex(Fail, "locked"):
                fb.probe(Path("/bin/fastboot"), dev, self.root, board="odin2portal")
        # wait_for_fastboot fails immediately on permanent board mismatch instead of sleeping 90s.
        with mock.patch.object(flash_host, "recovery_devices", return_value=[dev]), \
             mock.patch.object(fb, "run_fastboot", side_effect=["496cb7ec\tfastboot\n",
                                                                OPENABL_GETVAR.replace("OpenABL", "Pixel9")]):
            with self.assertRaisesRegex(Fail, "board mismatch"):
                fb.wait_for_fastboot(Path("/bin/fastboot"), self.root, board="odin2portal",
                                     timeout=90, settle_disappear=False)

    def test_ensure_openabl_and_ensure_partitions(self):
        dev = flash_host.Recovery("fastboot", "usb1", True)
        stock = fb.FastbootTarget("496cb7ec", "Odin2Portal", True, "Odin2Portal10221218", 0x30000000,
                                  {"userdata": 100 * fb.GIB})
        openabl_target = fb.FastbootTarget("496cb7ec", "Odin2Portal", True, "OpenABL-1.3-SM8550", 0x30000000,
                                           {"userdata": 100 * fb.GIB})
        partitioned = fb.FastbootTarget("496cb7ec", "Odin2Portal", True, "OpenABL-1.3-SM8550", 0x30000000, {
            "userdata": 24 * fb.GIB, "COUCHMIX": 128 * fb.MIB,
            "ROOT_A": 4 * fb.GIB, "ROOT_B": 4 * fb.GIB, "DATA": 69 * fb.GIB,
        })
        abl_file = self.root / "abl_signed-SM8550.elf"
        abl_file.write_bytes(b"\x7fELF" + bytes(64))
        calls = []

        def fake_fb(exe, args, device, work, **kw):
            calls.append(list(map(str, args)))
            return ""

        with mock.patch.object(fb.flash_tools, "resolve_openabl", return_value=abl_file), \
             mock.patch.object(fb, "run_fastboot", side_effect=fake_fb), \
             mock.patch.object(fb, "wait_for_fastboot", return_value=(dev, openabl_target)):
            _, out_target = fb.ensure_openabl(Path("fastboot"), stock, dev, self.root, board="odin2portal")
        self.assertTrue(out_target.is_openabl)
        self.assertEqual(calls, [
            ["-s", "496cb7ec", "flash", "abl_a", str(abl_file)],
            ["-s", "496cb7ec", "flash", "abl_b", str(abl_file)],
            ["-s", "496cb7ec", "reboot", "bootloader"],
        ])

        low_soc = fb.FastbootTarget("496cb7ec", "Odin2Portal", True, "Odin2Portal10221218", 0x30000000, {},
                                    battery_soc_ok=False, battery_mv=4100)
        with self.assertRaisesRegex(Fail, "battery-soc-ok=no"):
            fb.check_abl_battery(low_soc)
        low_mv = fb.FastbootTarget("496cb7ec", "Odin2Portal", True, "Odin2Portal10221218", 0x30000000, {},
                                   battery_soc_ok=True, battery_mv=3500)
        with self.assertRaisesRegex(Fail, "voltage is too low"):
            fb.check_abl_battery(low_mv)
        for raw, expected_mv in [("3500mV", 3500), ("4301 mV", 4301), ("3500000uV", 3500),
                                 ("3.5V", 3500), ("4.25 V", 4250), ("0x0dac", 3500)]:
            with mock.patch.object(fb, "run_fastboot", side_effect=[
                "496cb7ec\tfastboot\n",
                STOCK_GETVAR + f"(bootloader) battery-voltage:{raw}\n(bootloader) battery-soc-ok:yes\n",
            ]):
                probed = fb.probe(Path("/bin/fastboot"), dev, self.root, board="odin2portal")
                self.assertEqual(probed.battery_mv, expected_mv)
                if expected_mv < fb.MIN_ABL_BATTERY_MV:
                    with self.assertRaisesRegex(Fail, "voltage is too low"):
                        fb.check_abl_battery(probed)
                else:
                    fb.check_abl_battery(probed)
        with mock.patch.object(fb, "run_fastboot", side_effect=[
            "496cb7ec\tfastboot\n",
            STOCK_GETVAR + "(bootloader) battery-voltage:unknown-mv\n",
        ]):
            bad_v = fb.probe(Path("/bin/fastboot"), dev, self.root, board="odin2portal")
            self.assertIsNone(bad_v.battery_mv)
            with self.assertRaisesRegex(Fail, "unrecognized bootloader battery-voltage"):
                fb.check_abl_battery(bad_v)

        # Cached bootstrap without a .sha256 sidecar or pinned digest must be refused.
        cache_tools = self.root / "cache" / "flash-tools"
        cache_tools.mkdir(parents=True, exist_ok=True)
        cached_boot = cache_tools / "odin2portal-bootstrap.img"
        cached_boot.write_bytes(_fake_bootimg("console=tty0"))
        with mock.patch.dict(fb.flash_tools.SHA256, {}, clear=True), \
             mock.patch.object(fb.flash_tools, "resolve_bootstrap", return_value=None):
            with self.assertRaisesRegex(Fail, "unverified cached bootstrap"):
                fb.resolve_bootstrap("odin2portal")
            import hashlib
            digest = hashlib.sha256(cached_boot.read_bytes()).hexdigest()
            (cache_tools / "odin2portal-bootstrap.img.sha256").write_text(f"{digest}  odin2portal-bootstrap.img\n")
            self.assertEqual(fb.resolve_bootstrap("odin2portal"), cached_boot)
            (cache_tools / "odin2portal-bootstrap.img.sha256").write_text(f"{'0' * 64}  odin2portal-bootstrap.img\n")
            with self.assertRaisesRegex(Fail, "SHA-256 mismatch"):
                fb.resolve_bootstrap("odin2portal")

        # When pinned in flash_tools.SHA256, resolve_bootstrap auto-downloads and verifies it.
        dl_boot = self.root / "downloaded-bootstrap.img"
        dl_boot.write_bytes(_fake_bootimg("console=tty0"))
        dl_sha = hashlib.sha256(dl_boot.read_bytes()).hexdigest()
        with mock.patch.dict(fb.flash_tools.SHA256, {"odin2portal-bootstrap.img": dl_sha}), \
             mock.patch.object(fb.flash_tools, "resolve_bootstrap", return_value=dl_boot) as p_dl:
            self.assertEqual(fb.resolve_bootstrap("odin2portal"), dl_boot)
            p_dl.assert_called_once_with("odin2portal")

        boot = self.root / "odin2portal-bootstrap.img"
        boot.write_bytes(_fake_bootimg("console=tty0"))
        fb.save_layout(partitioned.serial, {**fb.default_layout(partitioned), "root_a_part": 18, "root_b_part": 19},
                       board="odin2portal", panel="icna3512")
        calls.clear()
        with mock.patch.object(fb, "run_fastboot", side_effect=fake_fb), \
             mock.patch.object(fb, "wait_for_fastboot", return_value=(dev, partitioned)):
            _, after, layout = fb.ensure_partitions(
                Path("fastboot"), openabl_target, dev, self.root,
                board="odin2portal", keep_android_gib=24, bootstrap_path=boot,
            )
        self.assertTrue(after.has_couchmix_layout)
        self.assertEqual(layout["root_a_part"], 19)
        self.assertEqual(layout["panel"], "icna3512")
        self.assertEqual(fb.load_layout("496cb7ec"), {**layout, "board": "odin2portal"})
        self.assertEqual(calls[0][:3], ["-s", "496cb7ec", "boot"])
        patched_cmdline = Path(calls[0][3]).read_bytes()[64:576].split(b"\x00", 1)[0].decode("ascii")
        self.assertIn("couchmix.android_gib=24", patched_cmdline)
        self.assertIn(f"couchmix.root_a_uuid={fb.DEFAULT_ROOT_A_UUID}", patched_cmdline)

        # A failed --repartition that returns to Fastboot with an unchanged/wrong userdata
        # size (or userdata still present for --keep-android 0) must fail closed.
        for req_gib in (0, 48):
            with mock.patch.object(fb, "run_fastboot", side_effect=fake_fb), \
                 mock.patch.object(fb, "wait_for_fastboot", return_value=(dev, partitioned)):
                with self.assertRaisesRegex(Fail, "requested Android userdata layout"):
                    fb.ensure_partitions(
                        Path("fastboot"), partitioned, dev, self.root,
                        board="odin2portal", keep_android_gib=req_gib, repartition=True, bootstrap_path=boot,
                    )

    def test_flash_board_and_repair_slots(self):
        dev = flash_host.Recovery("fastboot", "usb1", True)
        esp_sz = 16 * 4096
        root_sz = 32 * 4096
        data_sz = 16 * 4096
        raw_img = (
            bytes(4096)
            + b"E" * esp_sz
            + (b"A" * 4096 + bytes(root_sz - 4096))
            + (b"D" * 4096 + bytes(data_sz - 4096))
        )
        parts = {
            "COUCHMIX": fat.Partition("odin2portal", 4096 // 512, esp_sz // 512, True),
            "ROOT_A": fat.Partition("odin2portal", (4096 + esp_sz) // 512, root_sz // 512, True),
            "DATA": fat.Partition("odin2portal", (4096 + esp_sz + root_sz) // 512, data_sz // 512, True),
        }
        target = fb.FastbootTarget("496cb7ec", "Odin2Portal", True, "OpenABL-1.3", 0x30000000, {
            "COUCHMIX": esp_sz, "ROOT_A": root_sz, "ROOT_B": root_sz, "DATA": data_sz,
        })
        layout = fb.default_layout(target)
        flashed = []

        def fake_fb(exe, args, device, work, **kw):
            if args[2] == "flash":
                flashed.append((args[3], Path(args[4]).read_bytes()))
            else:
                flashed.append((args[2], b""))
            return ""

        with mock.patch.object(fb, "run_fastboot", side_effect=fake_fb), \
             mock.patch.object(fat, "patch") as p_patch, \
             mock.patch.object(fat, "patch_subfile") as p_sub, \
             mock.patch.object(fat, "reset_boot_selector") as p_reset:
            fb.flash_board(
                Path("fastboot"), target, dev, self.root,
                source=io.BytesIO(raw_img), parts=parts, files={"couchmix.pub": b"key"},
                layout=layout, keep_data=False,
            )
        p_patch.assert_called_once()
        p_sub.assert_called_once()
        p_reset.assert_called_once()
        self.assertEqual([name for name, _ in flashed], ["ROOT_A", "DATA", "COUCHMIX", "reboot"])
        # Verify sparse-encoded ROOT_A decodes bit-identically back to the source slice.
        decoded = self.root / "decoded-root.img"
        simg_path = self.root / "root.simg"
        simg_path.write_bytes(flashed[0][1])
        with decoded.open("wb") as out_fh:
            sparse.decode(simg_path, out_fh)
        self.assertEqual(decoded.read_bytes(), b"A" * 4096 + bytes(root_sz - 4096))

        # Now verify keep_data=True skips DATA.
        flashed.clear()
        with mock.patch.object(fb, "run_fastboot", side_effect=fake_fb), \
             mock.patch.object(fat, "patch_subfile"), \
             mock.patch.object(fat, "reset_boot_selector"):
            fb.flash_board(
                Path("fastboot"), target, dev, self.root,
                source=io.BytesIO(raw_img), parts=parts, files=None,
                layout=layout, keep_data=True,
            )
        self.assertEqual([name for name, _ in flashed], ["ROOT_A", "COUCHMIX", "reboot"])

        # Verify both roots before flashing either. The repaired OS resets
        # the existing selector, keeping the device-specific files on the ESP.
        slot_target = fb.FastbootTarget("496cb7ec", "Odin2Portal", True, "OpenABL-1.3", 0x30000000, {
            "COUCHMIX": fb.MIN_ESP_SIZE, "ROOT_A": fb.ROOT_SLOT_SIZE,
            "ROOT_B": fb.ROOT_SLOT_SIZE, "DATA": fb.MIN_DATA_SIZE,
        })
        fake_a = self.root / "a.img"
        fake_b = self.root / "b.img"
        fake_a.write_bytes(b"A" * 4096)
        fake_b.write_bytes(b"B" * 4096)
        repaired = []
        small_target = fb.FastbootTarget("496cb7ec", "Odin2Portal", True, "OpenABL-1.3", 0x30000000, {
            "COUCHMIX": fb.MIN_ESP_SIZE, "ROOT_A": 4096, "ROOT_B": 4096, "DATA": fb.MIN_DATA_SIZE,
        })
        with mock.patch.object(fb, "run_fastboot", side_effect=lambda e, a, d, w, **kw: repaired.append(a[2:]) or ""), \
             mock.patch.object(fb.FastbootTarget, "has_couchmix_layout", new_callable=mock.PropertyMock, return_value=True):
            fake_a.write_bytes(b"short")
            with self.assertRaisesRegex(Fail, "ROOT_A image size"):
                fb.repair_slots(Path("fastboot"), small_target, dev, self.root, images={"ROOT_A": fake_a, "ROOT_B": fake_b})
            self.assertEqual(repaired, [])
            fake_a.write_bytes(b"A" * 4096)
            fb.repair_slots(Path("fastboot"), small_target, dev, self.root, images={"ROOT_A": fake_a, "ROOT_B": fake_b})
        self.assertEqual([c[0] if c[0] == "reboot" else (c[0], c[1]) for c in repaired],
                         [("flash", "ROOT_B"), ("flash", "ROOT_A"), "reboot"])
        self.assertTrue(slot_target.has_couchmix_layout)


class FastbootCliTests(unittest.TestCase):
    def setUp(self):
        stack = self.stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(self.home / "config"),
            "XDG_CACHE_HOME": str(self.home / "cache"),
            "LOCALAPPDATA": str(self.home / "cache"),
        }))
        stack.enter_context(mock.patch.object(fb, "cache_root", return_value=self.home / "cache" / "couchmix"))
        if hasattr(os, "geteuid"):
            stack.enter_context(mock.patch.object(os, "geteuid", return_value=1001))
        self.out = stack.enter_context(redirect_stdout(io.StringIO()))
        self.err = stack.enter_context(redirect_stderr(io.StringIO()))
        stack.enter_context(mock.patch.object(cd, "card_key", return_value=(PUBLIC, str(self.home / "private-key"))))
        stack.enter_context(mock.patch.object(flash, "private_windows_stage"))

    def run_cli(self, *flags):
        return cd.main(["flash", *map(str, flags)])

    def fail_cli(self, *flags, text):
        with self.assertRaises(SystemExit) as cm:
            self.run_cli(*flags)
        self.assertEqual(cm.exception.code, 1)
        self.assertIn(text, self.err.getvalue())

    def test_fastboot_flag_validation(self):
        self.fail_cli("--board", "pi5", "--console", "1995", "--yes", text="only supported for Fastboot")
        self.fail_cli("--board", "pi5", "--keep-data", "--yes", text="only supported for Fastboot")
        self.fail_cli("--board", "pi5", "--panel", "icna3512", "--yes", text="only supported for Fastboot")
        self.fail_cli("--board", "pi5", "--install-openabl", "--yes", text="only supported for Fastboot")
        self.fail_cli("--board", "odin2portal", "--device", "/dev/sdb", "--yes", text="remove --device")
        self.fail_cli("--board", "odin2portal", "--keep-data", "--repartition", "--yes", text="cannot be combined")
        self.fail_cli("--board", "odin2portal", "--keep-android", "4G", "--yes", text="between 8G and 96G")
        self.fail_cli("--repair", "--board", "odin2portal", "--keep-data", "--yes", text="already preserves COUCHMIX and DATA")
        self.fail_cli("--repair", "--board", "odin2portal", "--panel", "icna3512", "--yes", text="already preserves COUCHMIX and DATA")
        self.fail_cli("--repair", "--board", "pi5", "--console", "1995", "--yes", text="only supported for Fastboot")

    def test_stock_abl_requires_explicit_install_openabl_under_yes_and_panel_flows(self):
        img = self.home / "couchmix-launcher-odin2portal-test.img"
        img.write_bytes(bytes(8192))
        part = fat.Partition("odin2portal", 1, 2, True)
        parts = {"COUCHMIX": part, "ROOT_A": fat.Partition("odin2portal", 3, 2, True),
                 "DATA": fat.Partition("odin2portal", 5, 2, True)}
        dev = flash_host.Recovery("fastboot", "usb1", True)
        stock_target = fb.FastbootTarget("496cb7ec", "Odin2Portal", True, "Odin2Portal10221218", 0x30000000, {
            "COUCHMIX": fb.MIN_ESP_SIZE, "ROOT_A": fb.ROOT_SLOT_SIZE,
            "ROOT_B": fb.ROOT_SLOT_SIZE, "DATA": fb.MIN_DATA_SIZE,
        }, battery_soc_ok=True, battery_mv=4200)
        openabl_target = fb.FastbootTarget("496cb7ec", "OpenABL", True, "1.3", 0x30000000, stock_target.partitions,
                                           battery_soc_ok=True, battery_mv=4200)
        fb.save_layout("496cb7ec", fb.default_layout(stock_target), board="odin2portal")
        recorded = []
        with mock.patch.object(flash_host, "recovery_devices", return_value=[dev]), \
             mock.patch.object(flash.flash_tools, "resolve", return_value=mock.Mock(executable=Path("/bin/fastboot"))), \
             mock.patch.object(flash.flash_tools, "resolve_openabl", return_value=self.home / "abl.elf"), \
             mock.patch.object(fb, "probe", return_value=stock_target), \
             mock.patch.object(fb, "ensure_openabl", return_value=(dev, openabl_target)) as install_abl, \
             mock.patch.object(fb, "flash_board", side_effect=lambda *a, **kw: recorded.append(kw["panel"])), \
             mock.patch.object(fat, "locate", return_value=part), \
             mock.patch.object(fat, "locate_all", return_value=(part, parts)):
            # --yes without --install-openabl refuses to flash bootloader partitions.
            self.fail_cli("--board", "odin2portal", "--image", img, "--yes", text="--install-openabl")
            install_abl.assert_not_called()
            with mock.patch.object(flash.sys.stdin, "isatty", return_value=True), \
                 mock.patch("builtins.input", return_value="n"):
                self.fail_cli("--board", "odin2portal", "--image", img, text="cancelled before writing")
            self.assertIn("unable to boot", self.out.getvalue())
            self.assertIn("without warranty", self.out.getvalue())
            self.assertIn("at your own risk", self.out.getvalue())
            install_abl.assert_not_called()
            # With --install-openabl and --panel icna3512, OpenABL installs and panel propagates.
            self.assertEqual(
                self.run_cli("--board", "odin2portal", "--image", img, "--panel", "icna3512",
                             "--install-openabl", "--yes"),
                0,
            )
            install_abl.assert_called_once()
            self.assertEqual(recorded, ["icna3512"])

    def test_console_handsfree_reflash_confirms_before_reboot(self):
        img = self.home / "couchmix-launcher-odin2portal-test.img"
        img.write_bytes(bytes(8192))
        part = fat.Partition("odin2portal", 1, 2, True)
        parts = {"COUCHMIX": part, "ROOT_A": fat.Partition("odin2portal", 3, 2, True),
                 "DATA": fat.Partition("odin2portal", 5, 2, True)}
        dev = flash_host.Recovery("fastboot", "usb1", True)
        target = fb.FastbootTarget("496cb7ec", "Odin2Portal", True, "OpenABL-1.3", 0x30000000, {
            "COUCHMIX": fb.MIN_ESP_SIZE, "ROOT_A": fb.ROOT_SLOT_SIZE,
            "ROOT_B": fb.ROOT_SLOT_SIZE, "DATA": fb.MIN_DATA_SIZE,
        })
        layout = fb.default_layout(target)
        fake_console = mock.Mock()
        fake_console.__str__ = lambda self: "Couchmix 1995 (192.168.1.160)"
        events = []

        with mock.patch.object(cd, "make_target", return_value=fake_console), \
             mock.patch.object(fb, "read_console_layout",
                               side_effect=lambda c: (events.append("read_console"), ("odin2portal", "496cb7ec", layout))[1]), \
             mock.patch.object(fb, "reboot_console_to_fastboot", side_effect=lambda c: events.append("reboot_console")), \
             mock.patch.object(fb, "wait_for_fastboot", side_effect=lambda *a, **kw: (events.append("wait_fb"), (dev, target))[1]), \
             mock.patch.object(fb, "flash_board", side_effect=lambda *a, **kw: events.append(("flash_board", kw["keep_data"]))), \
             mock.patch.object(flash.flash_tools, "resolve", return_value=mock.Mock(executable=Path("/bin/fastboot"))), \
             mock.patch.object(fat, "locate", return_value=part), \
             mock.patch.object(fat, "locate_all", return_value=(part, parts)):
            # First test cancellation at interactive prompt: console must NOT reboot!
            with mock.patch.object(flash.sys.stdin, "isatty", return_value=True), \
                 mock.patch("builtins.input", return_value="n"):
                self.fail_cli("--console", "1995", "--image", img, "--keep-data", text="cancelled before writing")
            self.assertEqual(events, ["read_console"])

            # Now confirm with --yes: full hands-free flow executes in order.
            events.clear()
            self.assertEqual(self.run_cli("--console", "1995", "--image", img, "--keep-data", "--yes"), 0)
            self.assertEqual(events, ["read_console", "reboot_console", "wait_fb", ("flash_board", True)])
            self.assertNotIn("unable to boot", self.out.getvalue())

            # A live panel wins over the cache, an explicit choice over both.
            layout["panel"] = "icna3512"
            boot = self.home / "bootstrap.img"
            boot.write_bytes(_fake_bootimg())
            fb.save_layout(target.serial, layout, board="odin2portal", panel="vtdr6130")
            with mock.patch.object(fb, "run_fastboot"), mock.patch.object(fb, "flash_board") as flashed:
                for flags, expected in [((), "icna3512"), (("--panel", "vtdr6130"), "vtdr6130")]:
                    self.assertEqual(self.run_cli("--console", "1995", "--image", img, "--repartition",
                                                  "--keep-android", "0", "--bootstrap", boot, *flags, "--yes"), 0)
                    self.assertEqual(flashed.call_args.kwargs["panel"], expected)
                    self.assertEqual(fb.load_layout(target.serial)["panel"], expected)
            self.assertIn("unable to boot", self.out.getvalue())

    def test_console_repair_flow(self):
        candidate = self.home / "couchmix-ota-odin2portal-v1.2.3.tar.zst"
        signers = self.home / "update-signers"
        images = {"ROOT_A": self.home / "a.img", "ROOT_B": self.home / "b.img"}
        dev = flash_host.Recovery("fastboot", "usb1", True)
        target = fb.FastbootTarget("496cb7ec", "Odin2Portal", True, "OpenABL-1.3", 0x30000000, {
            "COUCHMIX": fb.MIN_ESP_SIZE, "ROOT_A": fb.ROOT_SLOT_SIZE,
            "ROOT_B": fb.ROOT_SLOT_SIZE, "DATA": fb.MIN_DATA_SIZE,
        })
        layout = fb.default_layout(target)
        fake_console = mock.Mock()
        fake_console.__str__ = lambda self: "Couchmix 1995 (192.168.1.160)"
        events = []

        with mock.patch.object(cd, "make_target", return_value=fake_console), \
             mock.patch.object(repair.shutil, "which", return_value="ssh-keygen"), \
             mock.patch.object(fb, "read_console_layout", return_value=("odin2portal", "496cb7ec", layout)), \
             mock.patch.object(fb, "reboot_console_to_fastboot", side_effect=lambda c: events.append("reboot")), \
             mock.patch.object(fb, "wait_for_fastboot", return_value=(dev, target)), \
             mock.patch.object(fb, "repair_slots", side_effect=lambda *a, **kw: events.append("repair_slots")), \
             mock.patch.object(flash.flash_tools, "resolve", return_value=mock.Mock(executable=Path("/bin/fastboot"))), \
             mock.patch.object(repair, "repair_assets", return_value=nullcontext(("v1.2.3", images))):
            self.assertEqual(
                self.run_cli("--repair", "--console", "1995", "--image", candidate,
                             "--repair-signers", signers, "--yes"),
                0,
            )
        self.assertEqual(events, ["reboot", "repair_slots"])

    def test_direct_flash_fails_closed_without_cached_uuids_or_console(self):
        img = self.home / "couchmix-odin2portal-v1.img"
        img.write_bytes(bytes(4096 * 4))
        part = fat.Partition("odin2portal", 1, 2, True)
        parts = {"COUCHMIX": part, "ROOT_A": fat.Partition("odin2portal", 3, 2, True),
                 "DATA": fat.Partition("odin2portal", 5, 2, True)}
        dev = flash_host.Recovery("fastboot", "usb1", True)
        target = fb.FastbootTarget("496cb7ec", "OpenABL", True, "1.3", 0x30000000, {
            "COUCHMIX": fb.MIN_ESP_SIZE, "ROOT_A": fb.ROOT_SLOT_SIZE,
            "ROOT_B": fb.ROOT_SLOT_SIZE, "DATA": fb.MIN_DATA_SIZE,
        })
        with mock.patch.object(flash, "choose_target", return_value=("recovery", dev)), \
             mock.patch.object(flash, "still_connected", return_value=dev), \
             mock.patch.object(fb, "probe", return_value=target), \
             mock.patch.object(fb, "flash_board") as p_flash, \
             mock.patch.object(flash.flash_tools, "resolve", return_value=mock.Mock(executable=Path("/bin/fastboot"))), \
             mock.patch.object(fat, "locate", return_value=part), \
             mock.patch.object(fat, "locate_all", return_value=(part, parts)):
            self.fail_cli("--board", "odin2portal", "--image", img, "--yes", text="no cached UFS slot UUIDs")
        p_flash.assert_not_called()


if __name__ == "__main__":
    unittest.main()
