"""SM8550 / AYN Odin 2 Portal UEFI GRUB selector, APT policy, firmware extractor, and shared-UFS firstboot tests."""
import hashlib
import importlib.util
import json
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
SLOT_TOOL = REPO / "image/boards/odin2portal/slot.py"
spec = importlib.util.spec_from_file_location("sm8550_board_slot", SLOT_TOOL)
slot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(slot)

FW_TOOL = REPO / "image/boards/odin2portal/extract-firmware.py"
fw_spec = importlib.util.spec_from_file_location("odin2portal_extract_firmware", FW_TOOL)
fw = importlib.util.module_from_spec(fw_spec)
fw_spec.loader.exec_module(fw)

TUNE_TOOL = REPO / "image/boards/odin2portal/tune-odin2portal.py"
tune_spec = importlib.util.spec_from_file_location("odin2portal_tune", TUNE_TOOL)
tune = importlib.util.module_from_spec(tune_spec)
tune_spec.loader.exec_module(tune)


class Sm8550Selector(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "root"
        self.card = Path(tmp.name) / "esp"
        efi = self.root / slot.EFI_SOURCE
        efi.parent.mkdir(parents=True)
        efi.write_bytes(b"MZ arm64-grub fixture")

    def test_init_card_and_configure_boot_for_shared_ufs_slots(self):
        a = "11111111-2222-3333-4444-555555555555"
        b = "66666666-7777-8888-9999-aaaaaaaaaaaa"
        slot.init_card(self.card, a, b, self.root, root_a_part=19, root_b_part=20)
        self.assertEqual((self.card / "EFI/BOOT/BOOTAA64.EFI").read_bytes(), b"MZ arm64-grub fixture")
        self.assertEqual((self.card / "EFI/BOOT/grub.cfg").read_bytes(),
                         (REPO / "image/families/arm64-uefi/grub.cfg.in").read_bytes())
        slots = slot.read_env(self.card / slot.STATE_DIR / "slots.cfg")
        self.assertEqual(slots, {"root_a_uuid": a, "root_b_uuid": b, "root_a_part": "19", "root_b_part": "20"})
        self.assertEqual(slot.read_env(self.card / slot.STATE_DIR / "grubenv"),
                         {"committed_slot": "A", "trial_slot": ""})
        self.assertEqual(slot.read_env(self.card / slot.STATE_DIR / "backup.env"),
                         {"backup_record": "CMXA"})

        boot = self.root / "boot"
        (boot / "dtb-6.18.67-current-sm8550/qcom").mkdir(parents=True)
        (boot / "vmlinuz-6.18.67-current-sm8550").write_bytes(b"kernel")
        (boot / "initrd.img-6.18.67-current-sm8550").write_bytes(b"initrd")
        (boot / "couchmix-args").write_text("quiet console=tty3 vt.global_cursor_default=0\n")
        (boot / "dtb-6.18.67-current-sm8550/qcom/qcs8550-ayn-odin2portal.dtb").write_bytes(b"dtb")
        (self.root / "etc/couchmix").mkdir(parents=True, exist_ok=True)
        (self.root / "etc/couchmix-release").write_text("BOARD=odin2portal\n")
        (self.root / "etc/couchmix/device.json").write_bytes(
            (REPO / "image/boards/odin2portal/device.json").read_bytes())
        slot.configure_boot(boot, "A")
        cfg = (boot / "couchmix-slot.cfg").read_text()
        self.assertIn("root=PARTUUID=$couchmix_root_uuid", cfg)
        self.assertIn("efi=noruntime", cfg)
        self.assertIn("quiet console=tty3 vt.global_cursor_default=0", cfg)
        self.assertEqual([w for w in cfg.split() if w.startswith("console=")], ["console=tty3"])
        self.assertNotIn("fbcon=rotate:", cfg)
        self.assertIn("couchmix.slot=A", cfg)
        self.assertIn('if [ -n "$cmx_state" -a -f "$cmx_state/odin2portal-zap.cpio" ]; then', cfg)
        self.assertIn('initrd /boot/initrd.img-6.18.67-current-sm8550 "$cmx_state/odin2portal-zap.cpio"', cfg)
        self.assertIn("initrd /boot/initrd.img-6.18.67-current-sm8550;", cfg)
        self.assertIn("set cmx_dtb=/boot/dtb-6.18.67-current-sm8550/qcom/qcs8550-ayn-odin2portal.dtb", cfg)
        self.assertIn("/boot/dtb-6.18.67-current-sm8550/qcom/qcs8550-ayn-odin2portal-$couchmix_panel.dtb", cfg)
        self.assertIn('devicetree "$cmx_dtb"', cfg)
        # GRUB2 script does not support POSIX && / || inside `if` headers.
        grub_cfg = (REPO / "image/families/arm64-uefi/grub.cfg.in").read_text()
        self.assertIn("export cmx_state", grub_cfg)
        self.assertNotIn("&&", grub_cfg)
        self.assertNotIn("||", grub_cfg)
        self.assertNotIn("&&", cfg)
        self.assertNotIn("||", cfg)
        import shutil, subprocess
        if shutil.which("grub-script-check"):
            subprocess.run(["grub-script-check", str(REPO / "image/families/arm64-uefi/grub.cfg.in")], check=True)
            subprocess.run(["grub-script-check", str(boot / "couchmix-slot.cfg")], check=True)

        # A console whose installed profile predates boot.panels still accepts them.
        older = json.loads((self.root / "etc/couchmix/device.json").read_text())
        del older["boot"]["panels"]
        platform = str(REPO / "system/couchmix_system")
        with patch.object(slot, "PLATFORM", platform), patch.object(sys, "path", [platform, *sys.path]):
            import device
            with patch.object(device, "trusted_text", return_value=json.dumps(older)):
                slot.set_panel(self.card, "icna3512")
                self.assertEqual(slot.read_env(self.card / slot.STATE_DIR / "slots.cfg")["panel"], "icna3512")
                self.assertEqual(slot.read_env(self.card / slot.STATE_DIR / "slots.cfg")["root_a_uuid"], a)
                slot.set_panel(self.card, "default")
                self.assertNotIn("panel", slot.read_env(self.card / slot.STATE_DIR / "slots.cfg"))
                with self.assertRaises(ValueError):
                    slot.set_panel(self.card, "unknown-panel")

    def test_boot_status_supports_trailing_ufs_partition_numbers(self):
        a = "11111111-2222-3333-4444-555555555555"
        b = "66666666-7777-8888-9999-aaaaaaaaaaaa"
        slot.init_card(self.card, a, b, self.root, root_a_part=19, root_b_part=20)
        with tempfile.TemporaryDirectory() as sys_tmp:
            disk = Path(sys_tmp) / "sda"
            parts = {}
            for num, label in ((17, "userdata"), (18, "COUCHMIX"), (19, "ROOT_A"), (20, "ROOT_B"), (21, "DATA")):
                p = disk / f"sda{num}"
                p.mkdir(parents=True)
                (p / "partition").write_text(f"{num}\n")
                (p / "uevent").write_text(f"PARTNAME={label}\n")
                (p / "dev").write_text(f"8:{num}\n")
                parts[label] = p
            cmdline = Path(sys_tmp) / "cmdline"
            cmdline.write_text(f"root=PARTUUID={a} couchmix.slot=A efi=noruntime\n")
            uuids = {parts["ROOT_A"]: a, parts["ROOT_B"]: b}
            with patch.object(slot, "CARD", self.card), \
                 patch.object(slot, "CMDLINE", cmdline), \
                 patch.object(slot, "mounted", side_effect=[parts["ROOT_A"], parts["COUCHMIX"]]), \
                 patch.object(slot, "partition_uuid", side_effect=lambda p: uuids[p]):
                info = slot.boot_status()
        self.assertEqual(info, {"running": "A", "default": "A", "trial": False, "pending": "clear"})

    def test_fastboot_repair_recovers_both_selectors_once_without_losing_panel(self):
        slot.init_card(self.card, "11111111-2222-3333-4444-555555555555",
                       "66666666-7777-8888-9999-aaaaaaaaaaaa", self.root, panel="icna3512")
        state = self.card / slot.STATE_DIR
        layout = (state / "slots.cfg").read_bytes()
        pending = self.root / "fastboot-pending"
        (self.root / "dev").write_text("8:19\n")
        current = {"VERSION": "1.2.3", "SLOT": "A"}
        with (patch.object(slot, "CARD", self.card), patch.object(slot, "PENDING", pending),
              patch.object(slot, "running_slots") as mounted,
              patch.object(slot.subprocess, "run") as read):
            mounted.return_value = ("A", [], self.root)
            # A blank factory B, a different release or a consumed marker on
            # the old root cannot turn a real trial into a repair.
            for sibling in (b"", b"different\n"):
                pending.write_bytes(b"pair\n")
                slot.write_env(state / "grubenv", committed_slot="B", trial_slot="A")
                read.return_value = subprocess.CompletedProcess([], 0, sibling)
                self.assertFalse(slot.finish_repair(current))
                self.assertFalse(pending.exists())
                self.assertFalse((self.card / "couchmix-repaired").exists())
                self.assertEqual(slot.read_env(state / "grubenv")["trial_slot"], "A")

            read.return_value = subprocess.CompletedProcess([], 0, b"pair\n")
            for running, args, reboot in (("A", [], False), ("A", ["couchmix.trial=1"], True), ("B", [], True)):
                current["SLOT"] = running
                mounted.return_value = (running, args, self.root)
                pending.write_bytes(b"pair\n")
                (state / "grubenv").write_bytes(b"broken")
                (state / "backup.env").write_bytes(b"broken")
                with patch.object(slot, "write_env", side_effect=OSError("power cut")), self.assertRaises(OSError):
                    slot.finish_repair(current)
                self.assertTrue(pending.exists())
                self.assertEqual(slot.finish_repair(current), reboot)
                self.assertEqual((self.card / "couchmix-repaired").read_bytes(), b"1.2.3\n")
                self.assertEqual(slot.read_env(state / "grubenv"), {"committed_slot": "A", "trial_slot": ""})
                self.assertEqual(slot.read_env(state / "backup.env"), {"backup_record": "CMXA"})
                self.assertEqual((state / "slots.cfg").read_bytes(), layout)
                self.assertFalse(pending.exists())
                (self.card / "couchmix-repaired").unlink()
                self.assertFalse(slot.finish_repair(current))
                self.assertFalse((self.card / "couchmix-repaired").exists())


class Sm8550BoardRegistration(unittest.TestCase):
    def test_odin2portal_is_release_enabled_and_uses_armbian_pins(self):
        sys.path.insert(0, str(REPO / "image"))
        import apt_policy
        import board_matrix
        import publish

        self.assertIn("odin2portal", publish.PUBLIC_BOARDS)
        self.assertIn("odin2portal", publish.BOARDS)
        expected = [{"board": "odin2portal", "arch": "arm64", "runner": "ubuntu-24.04-arm"}]
        self.assertEqual(board_matrix.matrix(REPO, "odin2portal")["include"], expected)
        self.assertEqual(board_matrix.matrix(REPO, "odin2portal", release=True)["include"], expected)
        vendor, host, locked, pins = apt_policy.vendor_pins(REPO, "odin2portal")
        self.assertEqual((vendor, host), ("armbian", "apt.armbian.com"))
        self.assertEqual(set(pins), {"linux-image-current-sm8550", "linux-dtb-current-sm8550"})
        self.assertEqual(len(locked), 7)
        self.assertNotIn("armbian-firmware", {row["package"] for row in locked})

    def test_firstboot_accepts_trailing_esp_layout_on_shared_ufs_disk(self):
        with patch.object(sys, "path", [str(REPO / "system/couchmix_system"), *sys.path]):
            fb = runpy.run_path(str(REPO / "image/firstboot/couchmix-firstboot"))
        self.assertEqual(fb["layout"](["LAYOUT=ab", "BOARD=odin2portal"]),
                         ["COUCHMIX", "ROOT_A", "ROOT_B", "DATA"])
        fake_table = {
            "partitiontable": {
                "label": "gpt",
                "unit": "sectors",
                "sectorsize": 4096,
                "partitions": [
                    {"name": "userdata", "type": "1b81e7e6-f50d-419b-a739-2aamma000001", "start": 1000, "size": 6291456},
                    {"name": "COUCHMIX", "type": "C12A7328-F81F-11D2-BA4B-00A0C93EC93B", "start": 6292456, "size": 32768},
                    {"name": "ROOT_A", "type": "0FC63DAF-8483-4772-8E79-3D69D8477DE4", "start": 6325224, "size": 1048576},
                    {"name": "ROOT_B", "type": "0FC63DAF-8483-4772-8E79-3D69D8477DE4", "start": 7373800, "size": 1048576},
                    {"name": "DATA", "type": "0FC63DAF-8483-4772-8E79-3D69D8477DE4", "start": 8422376, "size": 18000000},
                ],
            }
        }
        with patch.object(fb["subprocess"], "check_output", return_value=json.dumps(fake_table).encode()):
            table = fb["partition_table"](Path("/dev/sda"), ["COUCHMIX", "ROOT_A", "ROOT_B", "DATA"],
                                          trailing=True, esp=True)
            self.assertEqual(len(table["partitions"]), 5)
            with self.assertRaises(ValueError):
                fb["partition_table"](Path("/dev/sda"), ["COUCHMIX", "ROOT_A", "ROOT_B", "DATA"],
                                      trailing=False, esp=False)


def _make_pil_elf32(directory, stem, segs):
    """Create a synthetic ELF32 PIL .mdt + .bXX split firmware set."""
    e_phoff = 52
    e_phentsize = 32
    e_phnum = len(segs) + 1
    hdr_sz = e_phoff + e_phentsize * e_phnum
    phdrs = [struct.pack("<8I", 0, 0, 0, 0, hdr_sz, 0, 0, 0)]
    for offset, data in segs:
        phdrs.append(struct.pack("<8I", 1, offset, 0, 0, len(data), len(data), 5, 0x1000))
    ehdr = bytearray(52)
    ehdr[0:16] = b"\x7fELF\x01\x01\x01" + bytes(9)
    struct.pack_into("<I", ehdr, 28, e_phoff)
    struct.pack_into("<HH", ehdr, 42, e_phentsize, e_phnum)
    b00 = bytes(ehdr) + b"".join(phdrs)
    assert len(b00) == hdr_sz
    mdt = directory / f"{stem}.mdt"
    mdt.write_bytes(b00 + (segs[0][1] if segs else b""))
    (directory / f"{stem}.b00").write_bytes(b00)
    for idx, (_offset, data) in enumerate(segs, start=1):
        (directory / f"{stem}.b{idx:02d}").write_bytes(data)
    return mdt, b00


def _make_pil_elf64(directory, stem, segs):
    """Create a synthetic ELF64 PIL .mdt + .bXX split firmware set."""
    e_phoff = 64
    e_phentsize = 56
    e_phnum = len(segs) + 1
    hdr_sz = e_phoff + e_phentsize * e_phnum
    phdrs = [struct.pack("<IIQQQQQQ", 0, 0, 0, 0, 0, hdr_sz, 0, 0)]
    for offset, data in segs:
        phdrs.append(struct.pack("<IIQQQQQQ", 1, 5, offset, 0, 0, len(data), len(data), 0x1000))
    ehdr = bytearray(64)
    ehdr[0:16] = b"\x7fELF\x02\x01\x01" + bytes(9)
    struct.pack_into("<Q", ehdr, 32, e_phoff)
    struct.pack_into("<HH", ehdr, 54, e_phentsize, e_phnum)
    b00 = bytes(ehdr) + b"".join(phdrs)
    mdt = directory / f"{stem}.mdt"
    mdt.write_bytes(b00)
    (directory / f"{stem}.b00").write_bytes(b00)
    for idx, (_offset, data) in enumerate(segs, start=1):
        (directory / f"{stem}.b{idx:02d}").write_bytes(data)
    return mdt, b00


def _make_super_image(path, partitions, *, corrupt_primary_geom=False, header_size=256):
    """Build a valid Android LP v10.2 `super` metadata image for testing."""
    max_size = 65536
    slot_count = 2
    buf = bytearray(0x3000 + 2 * slot_count * max_size)

    geom = bytearray(52)
    struct.pack_into("<II", geom, 0, fw.LP_GEOMETRY_MAGIC, 52)
    struct.pack_into("<III", geom, 40, max_size, slot_count, 4096)
    geom[8:40] = hashlib.sha256(geom).digest()
    buf[0x1000:0x1000 + 52] = b"\xff" * 52 if corrupt_primary_geom else geom
    buf[0x2000:0x2000 + 52] = geom

    part_entries = bytearray()
    ext_entries = bytearray()
    ext_idx = 0
    for name, extents in partitions:
        raw_name = name.encode("ascii").ljust(36, b"\x00")
        part_entries += struct.pack("<36s4I", raw_name, 0, ext_idx, len(extents), 0)
        for start_sector, num_sectors in extents:
            ext_entries += struct.pack("<QIQI", num_sectors, fw.LP_TARGET_TYPE_LINEAR, start_sector, 0)
            ext_idx += 1

    part_off = 0
    ext_off = len(part_entries)
    tables = bytes(part_entries + ext_entries)
    hdr = bytearray(header_size)
    struct.pack_into("<IHHI", hdr, 0, fw.LP_HEADER_MAGIC, 10, 2, header_size)
    struct.pack_into("<I", hdr, 44, len(tables))
    hdr[48:80] = hashlib.sha256(tables).digest()
    struct.pack_into("<3I", hdr, 80, part_off, len(partitions), 52)
    struct.pack_into("<3I", hdr, 92, ext_off, ext_idx, 24)
    hdr[12:44] = hashlib.sha256(hdr).digest()

    buf[0x3000:0x3000 + header_size] = hdr
    buf[0x3000 + header_size:0x3000 + header_size + len(tables)] = tables
    path.write_bytes(buf)


class OdinFirmwareExtractorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_pil_squash_elf32_and_elf64_and_errors(self):
        src = self.root / "pil"
        src.mkdir()
        hash_seg = b"HASH" * 16
        code_seg = b"CODE" * 32
        mdt32, b00_32 = _make_pil_elf32(src, "adsp_dtb", [(0x1000, hash_seg), (0x3000, code_seg)])
        out32 = self.root / "adsp_dtb.mbn"
        digest = fw.pil_squash(mdt32, out32)
        raw32 = out32.read_bytes()
        self.assertEqual(digest, hashlib.sha256(raw32).hexdigest())
        self.assertEqual(len(raw32), 0x3000 + len(code_seg))
        self.assertEqual(raw32[:len(b00_32)], b00_32)
        self.assertEqual(raw32[len(b00_32):0x1000], bytes(0x1000 - len(b00_32)))
        self.assertEqual(raw32[0x1000:0x1000 + len(hash_seg)], hash_seg)
        self.assertEqual(raw32[0x1000 + len(hash_seg):0x3000], bytes(0x2000 - len(hash_seg)))
        self.assertEqual(raw32[0x3000:], code_seg)

        mdt64, b00_64 = _make_pil_elf64(src, "cdsp", [(0x1000, hash_seg), (0x2000, code_seg)])
        out64 = self.root / "cdsp.mbn"
        fw.pil_squash(mdt64, out64)
        raw64 = out64.read_bytes()
        self.assertEqual(raw64[:len(b00_64)], b00_64)
        self.assertEqual(raw64[0x1000:0x1000 + len(hash_seg)], hash_seg)
        self.assertEqual(raw64[0x2000:0x2000 + len(code_seg)], code_seg)

        # Truncated segment must fail closed.
        (src / "cdsp.b02").write_bytes(b"short")
        with self.assertRaisesRegex(ValueError, "does not match p_filesz"):
            fw.pil_squash(mdt64, self.root / "bad.mbn")
        (src / "cdsp.b02").unlink()
        with self.assertRaises(FileNotFoundError):
            fw.pil_squash(mdt64, self.root / "missing.mbn")

    def test_parse_super_partitions_and_backup_geometry(self):
        super_img = self.root / "super.img"
        _make_super_image(super_img, [
            ("system_a", [(2048, 4096)]),
            ("vendor_a", [(4962304, 3420904)]),
            ("vendor_b", [(9000000, 1024), (9002048, 2048)]),
        ], corrupt_primary_geom=True)
        parsed = fw.parse_super_partitions(super_img)
        self.assertEqual(parsed["vendor_a"], [(4962304 * 512, 3420904 * 512)])
        self.assertEqual(parsed["vendor_b"], [(9000000 * 512, 1024 * 512), (9002048 * 512, 2048 * 512)])

        bad = self.root / "corrupt-super.img"
        bad.write_bytes(bytes(0x4000))
        with self.assertRaisesRegex(ValueError, "LP metadata geometry"):
            fw.parse_super_partitions(bad)

    def test_extract_from_mounts_and_idempotency(self):
        modem = self.root / "modem"
        vendor = self.root / "vendor"
        dest = self.root / "dest"
        (modem / "image").mkdir(parents=True)
        (vendor / "firmware").mkdir(parents=True)
        for stem in ("adsp", "adsp_dtb", "cdsp", "cdsp_dtb"):
            _make_pil_elf32(modem / "image", stem, [(0x1000, stem.encode() * 8)])
        for jsn in ("adspr.jsn", "adsps.jsn", "adspua.jsn", "battmgr.jsn"):
            (modem / "image" / jsn).write_text('{"ok": true}\n')
        (vendor / "firmware/a740_zap.mbn").write_bytes(b"\x7fELFzap")
        (vendor / "firmware/aw883xx_acf.bin").write_bytes(b"ACFDATA")

        self.assertFalse(fw.is_extracted(dest))
        manifest = fw.extract_from_mounts(modem, vendor, dest)
        self.assertEqual(set(manifest), set(fw.REQUIRED_FILES))
        self.assertTrue(fw.is_extracted(dest))
        self.assertEqual((dest / "a740_zap.mbn").read_bytes(), b"\x7fELFzap")
        self.assertEqual((dest / "odin2portal/aw883xx_acf.bin").read_bytes(), b"ACFDATA")
        stamp = json.loads((dest / fw.STAMP_NAME).read_text())
        self.assertEqual(stamp["version"], 1)
        self.assertEqual(stamp["files"], manifest)

        # Already extracted -> extract_firmware returns False without touching mounts or UFS.
        with patch.object(fw, "parse_super_partitions", side_effect=AssertionError("should not parse")):
            self.assertFalse(fw.extract_firmware(dest, self.root / "no-devs"))

        # Missing one required file invalidates extracted state.
        (dest / "cdsp.mbn").unlink()
        self.assertFalse(fw.is_extracted(dest))

    def test_main_writes_and_clears_error_status_file(self):
        dest = self.root / "dest"
        err_file = self.root / "couchmix-firmware-error"
        with patch.object(fw, "DEFAULT_DEST", dest), patch.object(fw, "ERROR_STATUS_PATH", err_file):
            with patch.object(fw, "extract_firmware", side_effect=RuntimeError("no super partition")):
                rc = fw.main(["--dest", str(dest), "--extract-only"])
            self.assertEqual(rc, 1)
            self.assertTrue(err_file.exists())
            self.assertIn("no super partition", err_file.read_text())

            with patch.object(fw, "extract_firmware", return_value=False):
                rc = fw.main(["--dest", str(dest), "--extract-only"])
            self.assertEqual(rc, 0)
            self.assertFalse(err_file.exists())

    def test_zap_overlay_cpio_and_reboot_gating(self):
        import shutil

        dest = self.root / "dest"
        dest.mkdir()
        zap_bytes = b"\x7fELF" + b"ZAPDATA!" * 150
        (dest / "a740_zap.mbn").write_bytes(zap_bytes)

        overlay = self.root / "esp/EFI/couchmix/odin2portal-zap.cpio"
        self.assertTrue(fw.sync_zap_overlay(dest, overlay))
        self.assertTrue(overlay.is_file())
        # Second call with identical ZAP bytes is a no-op (no unnecessary VFAT writes).
        self.assertFalse(fw.sync_zap_overlay(dest, overlay))

        if shutil.which("cpio"):
            listing = subprocess.run(["cpio", "-t", "--quiet"], input=overlay.read_bytes(),
                                     capture_output=True, check=True)
            entries = listing.stdout.decode("ascii").splitlines()
            self.assertIn(fw.ZAP_OVERLAY_REL, entries)
            unpacked = self.root / "unpacked"
            unpacked.mkdir()
            subprocess.run(["cpio", "-id", "--quiet"], input=overlay.read_bytes(),
                           cwd=unpacked, check=True)
            self.assertEqual((unpacked / fw.ZAP_OVERLAY_REL).read_bytes(), zap_bytes)

        # Updating a740_zap.mbn rewrites the overlay.
        (dest / "a740_zap.mbn").write_bytes(zap_bytes + b"v2")
        self.assertTrue(fw.sync_zap_overlay(dest, overlay))
        self.assertFalse(fw.sync_zap_overlay(dest, overlay))

        cmdline = self.root / "cmdline"
        grub_cfg = self.root / "grub.cfg"
        cmdline.write_text("root=PARTUUID=1234 couchmix.slot=A\n")
        grub_cfg.write_text((REPO / "image/families/arm64-uefi/grub.cfg.in").read_text())
        self.assertTrue(fw.should_reboot_for_zap_overlay(True, cmdline_path=cmdline, grub_cfg_path=grub_cfg))
        self.assertFalse(fw.should_reboot_for_zap_overlay(False, cmdline_path=cmdline, grub_cfg_path=grub_cfg))

        # Never reboot an unconfirmed A/B OTA trial (which would roll back).
        cmdline.write_text("root=PARTUUID=1234 couchmix.slot=B couchmix.trial=1\n")
        self.assertFalse(fw.should_reboot_for_zap_overlay(True, cmdline_path=cmdline, grub_cfg_path=grub_cfg))

        # Never reboot against a legacy grub.cfg that doesn't export cmx_state.
        cmdline.write_text("root=PARTUUID=1234 couchmix.slot=A\n")
        grub_cfg.write_text("export couchmix_root_uuid\nconfigfile ($root)/boot/couchmix-slot.cfg\n")
        self.assertFalse(fw.should_reboot_for_zap_overlay(True, cmdline_path=cmdline, grub_cfg_path=grub_cfg))

        # End-to-end main(): reboots once when overlay is newly installed, loads DSPs on next boot.
        grub_cfg.write_text((REPO / "image/families/arm64-uefi/grub.cfg.in").read_text())
        overlay.unlink()
        err_file = self.root / "err"
        orig_sync = fw.sync_zap_overlay
        with (patch.object(fw, "DEFAULT_DEST", dest),
              patch.object(fw, "DEFAULT_ZAP_OVERLAY", overlay),
              patch.object(fw, "DEFAULT_CMDLINE", cmdline),
              patch.object(fw, "DEFAULT_GRUB_CFG", grub_cfg),
              patch.object(fw, "ERROR_STATUS_PATH", err_file),
              patch.object(fw, "extract_firmware", return_value=True),
              patch.object(fw, "sync_zap_overlay", side_effect=lambda d, o: orig_sync(d, o, run=lambda *a, **k: subprocess.CompletedProcess([], 0))),
              patch.object(fw, "reboot_for_zap_overlay") as reboot,
              patch.object(fw, "load_dsp_modules") as load_dsp):
            self.assertEqual(fw.main(["--dest", str(dest)]), 0)
            reboot.assert_called_once()
            load_dsp.assert_not_called()

            # Second boot: overlay is already present and up to date -> no reboot, DSPs load.
            reboot.reset_mock()
            self.assertEqual(fw.main(["--dest", str(dest)]), 0)
            reboot.assert_not_called()
            load_dsp.assert_called_once()

            # --no-reboot suppresses reboot even when overlay is newly created.
            overlay.unlink()
            load_dsp.reset_mock()
            self.assertEqual(fw.main(["--dest", str(dest), "--no-reboot"]), 0)
            reboot.assert_not_called()
            load_dsp.assert_called_once()

        unit = (REPO / "image/boards/odin2portal/rootfs/etc/systemd/system/couchmix-odin2portal-firmware.service").read_text()
        self.assertIn("RequiresMountsFor=/boot/couchmix-card", unit)
        self.assertIn("couchmix-firstboot.service", unit)


class OdinPerformanceTuningTests(unittest.TestCase):
    SAMPLE_INTERRUPTS = "\n".join([
        "           CPU0       CPU1       CPU2       CPU3       CPU4       CPU5       CPU6       CPU7",
        " 25:       7834          0          0          0          0          0          0          0    GICv3 261 Level     ipcc_0",
        "181:     391204          0          0          0          0          0          0          0    GICv3 498 Level     988000.i2c",
        "200:     301700          0          0          0          0          0          0          0    GICv3 494 Level     qcom_geni_serial_uart2",
        "217:      84294          0          0          0          0          0          0          0    GICv3 332 Level     gpu-irq",
        "250:         17          0          0          0          0          0          0          0    GICv3 528 Edge      soundwire",
        "252:         18          0          0          0          0          0          0          0    GICv3 187 Edge      soundwire",
        "IPI0:         1          2          3          4          5          6          7          8    Rescheduling interrupts",
    ])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sys_root = self.root / "sys"
        self.proc_root = self.root / "proc"

    def _put(self, path: Path, content: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="ascii")

    def _populate_gpu_sysfs(self, dri_card="1"):
        self._put(self.sys_root / "class/devfreq/3d00000.gpu/polling_interval", "50\n")
        self._put(self.sys_root / f"kernel/debug/dri/{dri_card}/devfreq/upthreshold", "50\n")
        self._put(self.sys_root / f"kernel/debug/dri/{dri_card}/devfreq/downdifferential", "10\n")
        self._put(self.sys_root / "devices/platform/soc@0/3d00000.gpu/power/autosuspend_delay_ms", "66\n")

    def _populate_irqs(self, interrupts_text=None):
        self._put(self.proc_root / "interrupts", self.SAMPLE_INTERRUPTS if interrupts_text is None else interrupts_text)
        for irq in ("25", "181", "200", "217", "250", "252"):
            self._put(self.proc_root / "irq" / irq / "smp_affinity_list", "0-7\n")

    def test_tune_gpu_discovers_dri_card_dynamically_and_reports_missing_debugfs(self):
        self._populate_gpu_sysfs(dri_card="1")
        status, errors = tune.tune_gpu(self.sys_root)
        self.assertEqual(errors, [])
        self.assertEqual(status, {
            "polling_interval": True, "autosuspend_delay_ms": True,
            "upthreshold": True, "downdifferential": True,
        })
        self.assertEqual((self.sys_root / "class/devfreq/3d00000.gpu/polling_interval").read_text().strip(), "10")
        self.assertEqual((self.sys_root / "kernel/debug/dri/1/devfreq/upthreshold").read_text().strip(), "25")
        self.assertEqual((self.sys_root / "kernel/debug/dri/1/devfreq/downdifferential").read_text().strip(), "10")
        self.assertEqual(
            (self.sys_root / "devices/platform/soc@0/3d00000.gpu/power/autosuspend_delay_ms").read_text().strip(),
            "250",
        )

        # Missing debugfs path must be reported visibly, never swallowed silently.
        (self.sys_root / "kernel/debug/dri/1/devfreq/upthreshold").unlink()
        status, errors = tune.tune_gpu(self.sys_root)
        self.assertFalse(status["upthreshold"])
        self.assertFalse(status["downdifferential"])
        self.assertTrue(any("upthreshold" in e for e in errors), errors)

    def test_tune_irqs_pins_hot_handlers_and_handles_late_soundwire_probe(self):
        self._populate_irqs()
        applied, errors = tune.tune_irqs(self.proc_root, require_late=True)
        self.assertEqual(errors, [])
        self.assertEqual(applied, {
            "gpu-irq:217": "5",
            "qcom_geni_serial_uart2:200": "2",
            "ipcc_0:25": "2",
            "soundwire:250": "2",
            "soundwire:252": "2",
            "988000.i2c:181": "2",
        })
        self.assertEqual((self.proc_root / "irq/217/smp_affinity_list").read_text().strip(), "5")
        self.assertEqual((self.proc_root / "irq/250/smp_affinity_list").read_text().strip(), "2")

        # Early boot before ADSP finishes probing SoundWire: allowed unless require_late=True.
        no_sdw = "\n".join(ln for ln in self.SAMPLE_INTERRUPTS.splitlines() if "soundwire" not in ln)
        self._populate_irqs(no_sdw)
        applied, errors = tune.tune_irqs(self.proc_root, require_late=False)
        self.assertEqual(errors, [])
        self.assertIn("gpu-irq:217", applied)
        _, late_errors = tune.tune_irqs(self.proc_root, require_late=True)
        self.assertTrue(any("soundwire" in e for e in late_errors), late_errors)

        # Missing required IRQ (gpu-irq) must fail.
        no_gpu = "\n".join(ln for ln in self.SAMPLE_INTERRUPTS.splitlines() if "gpu-irq" not in ln)
        self._populate_irqs(no_gpu)
        _, gpu_errors = tune.tune_irqs(self.proc_root, require_late=False)
        self.assertTrue(any("gpu-irq" in e for e in gpu_errors), gpu_errors)

    def test_main_logs_actions_and_exits_nonzero_on_failure(self):
        import contextlib
        import io

        self._populate_gpu_sysfs(dri_card="0")
        self._populate_irqs()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = tune.main([], sys_root=self.sys_root, proc_root=self.proc_root)
        self.assertEqual(rc, 0, err.getvalue())
        self.assertIn("gpu applied", out.getvalue())
        self.assertIn("gpu-irq:217->cpu5", out.getvalue())
        self.assertEqual(err.getvalue(), "")

        # Removing GPU sysfs triggers a non-zero exit with explicit stderr diagnostics.
        (self.sys_root / "class/devfreq/3d00000.gpu/polling_interval").unlink()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = tune.main([], sys_root=self.sys_root, proc_root=self.proc_root)
        self.assertEqual(rc, 1)
        self.assertIn("polling_interval", err.getvalue())

    def test_tune_zram_activates_lz4_swap_and_is_idempotent(self):
        self._put(self.sys_root / "block/zram0/comp_algorithm", "[lzo-rle] lzo lz4 zstd\n")
        self._put(self.sys_root / "block/zram0/disksize", "0\n")
        self._put(self.proc_root / "swaps", "Filename\tType\tSize\tUsed\tPriority\n")
        self._put(self.proc_root / "meminfo", "MemTotal:       12288000 kB\n")
        self._put(self.proc_root / "sys/vm/page-cluster", "3\n")
        ran = []

        def fake_run(cmd, **kwargs):
            ran.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        state, errors = tune.tune_zram(
            self.sys_root, self.proc_root, run=fake_run, which=lambda name: f"/sbin/{name}"
        )
        self.assertEqual(errors, [])
        self.assertEqual(state, "4096MiB/lz4")
        self.assertEqual((self.sys_root / "block/zram0/comp_algorithm").read_text().strip(), "lz4")
        self.assertEqual((self.sys_root / "block/zram0/disksize").read_text().strip(), str(4 * 1024 * 1024 * 1024))
        self.assertEqual((self.proc_root / "sys/vm/page-cluster").read_text().strip(), "0")
        self.assertEqual(ran, [
            ["/sbin/mkswap", "-q", "/dev/zram0"],
            ["/sbin/swapon", "-p", "100", "/dev/zram0"],
        ])

        # Active swap makes a second run idempotent.
        self._put(self.proc_root / "swaps", "Filename\tType\tSize\tUsed\tPriority\n/dev/zram0\tpartition\t4194300\t0\t100\n")
        state2, errors2 = tune.tune_zram(self.sys_root, self.proc_root, run=fake_run, which=lambda name: f"/sbin/{name}")
        self.assertEqual((state2, errors2), ("already-active", []))
        self.assertEqual(len(ran), 2)

    def test_bsp_rt_isolation_and_game_bus_preservation(self):
        board_dir = REPO / "image/boards/odin2portal"
        rootfs = board_dir / "rootfs"
        bsp = (board_dir / "bsp.sh").read_text()
        subprocess.run(["bash", "-n", str(board_dir / "bsp.sh")], check=True)
        self.assertIn('install_rootfs_tree "$board_dir/rootfs"', bsp)
        rt_default = (rootfs / "etc/systemd/user.conf.d/50-couchmix-odin2portal-rt-default.conf").read_text()
        self.assertIn("DefaultLimitRTPRIO=0", rt_default)
        self.assertIn("DefaultLimitNICE=0", rt_default)
        all_files = {p.relative_to(rootfs).as_posix(): p for p in rootfs.rglob("*") if p.is_file()}
        self.assertNotIn("etc/pipewire/pipewire.conf.d/50-couchmix-game-bus.conf", all_files)
        self.assertNotIn("etc/udev/rules.d/65-couchmix-odin2portal-ufs.rules", all_files)
        self.assertNotIn("etc/pipewire/pipewire.conf.d/60-couchmix-odin2portal.conf", all_files)
        all_non_comments = "\n".join(
            ln for text in (bsp, *(p.read_text() for p in all_files.values()))
            for ln in text.splitlines() if not ln.lstrip().startswith("#")
        )
        self.assertNotIn("LimitMEMLOCK=infinity", all_non_comments)
        hook = rootfs / "etc/initramfs-tools/hooks/couchmix-sm8550-firmware"
        self.assertTrue(hook.stat().st_mode & 0o111, "initramfs firmware hook must be executable")
        subprocess.run(["bash", "-n", str(hook)], check=True)


if __name__ == "__main__":
    unittest.main()
