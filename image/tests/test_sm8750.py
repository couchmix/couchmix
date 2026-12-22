"""SM8750 / AYN Odin 3 UEFI GRUB selector, APT policy, firmware extractor, bootstrap builder, and tuning tests."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
SLOT_TOOL = REPO / "image/boards/odin3/slot.py"
spec = importlib.util.spec_from_file_location("sm8750_board_slot", SLOT_TOOL)
slot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(slot)

FW_TOOL = REPO / "image/boards/odin3/extract-firmware.py"
fw_spec = importlib.util.spec_from_file_location("odin3_extract_firmware", FW_TOOL)
fw = importlib.util.module_from_spec(fw_spec)
fw_spec.loader.exec_module(fw)

BOOT_TOOL = REPO / "image/boards/odin3/build-bootstrap.py"
boot_spec = importlib.util.spec_from_file_location("odin3_build_bootstrap", BOOT_TOOL)
boot_builder = importlib.util.module_from_spec(boot_spec)
boot_spec.loader.exec_module(boot_builder)

TUNE_TOOL = REPO / "image/boards/odin3/tune-odin3.py"
tune_spec = importlib.util.spec_from_file_location("odin3_tune", TUNE_TOOL)
tune = importlib.util.module_from_spec(tune_spec)
tune_spec.loader.exec_module(tune)


def _make_pil_elf32(directory, stem, segs):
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
    mdt = directory / f"{stem}.mdt"
    mdt.write_bytes(b00 + (segs[0][1] if segs else b""))
    (directory / f"{stem}.b00").write_bytes(b00)
    for idx, (_offset, data) in enumerate(segs, start=1):
        (directory / f"{stem}.b{idx:02d}").write_bytes(data)
    return mdt, b00


def _make_aw883xx_acf(i2sctrl1_vals=(0x04E8, 0x08E8)):
    """Build a minimal valid Awinic ACF container with one multi-bin DDE per channel."""
    ddes = []
    blobs = []
    hdr_size = 80
    dde_size = 64
    data_cursor = hdr_size + dde_size * len(i2sctrl1_vals)
    for idx, i2s_val in enumerate(i2sctrl1_vals):
        regs = [(0x0004, 0x5640), (0x0006, i2s_val), (0x0007, 0x0010)]
        reg_payload = struct.pack("<I", len(regs)) + b"".join(struct.pack("<HH", a, v) for a, v in regs)
        sub_hdr = bytearray(60)
        struct.pack_into("<IIIII", sub_hdr, 0, 0, 0x01000000, fw.ACF_BIN_DATA_TYPE_REG, 1, len(reg_payload))
        sub_bin = bytearray(sub_hdr) + reg_payload
        struct.pack_into("<I", sub_bin, 0, sum(sub_bin[4:]) & 0xFFFFFFFF)

        # Multi-bin header: 60-byte bin header + bin_num(4) + 1*(rel(4), size(4))
        sub_rel = 12  # offset from outer+60
        multi_table = struct.pack("<III", 1, sub_rel, len(sub_bin))
        outer_hdr = bytearray(60)
        struct.pack_into("<IIIII", outer_hdr, 0, 0, 0x01000000, 0x00002000, 1, len(multi_table) + len(sub_bin))
        outer_bin = bytearray(outer_hdr) + multi_table + sub_bin
        struct.pack_into("<I", outer_bin, 0, sum(outer_bin[4:]) & 0xFFFFFFFF)

        dde = bytearray(dde_size)
        struct.pack_into(
            "<I16sHHHHIIII", dde, 0,
            0, b"aw88166", idx, 0, 0x34 + idx, 0,
            fw.ACF_SEC_TYPE_MULTIPLE_BIN, len(outer_bin), data_cursor, fw._aw_crc8(outer_bin),
        )
        ddes.append(bytes(dde))
        blobs.append(bytes(outer_bin))
        data_cursor += len(outer_bin)

    hdr = bytearray(hdr_size)
    struct.pack_into(
        "<I24s16s4sIIIII", hdr, 0,
        fw.ACF_FILE_ID, b"odin3-test", b"ayn", b"v1", 0,
        dde_size * len(ddes), len(ddes), hdr_size, 1,
    )
    return bytes(hdr) + b"".join(ddes) + b"".join(blobs)


class Sm8750Selector(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "root"
        self.card = Path(tmp.name) / "esp"
        efi = self.root / slot.EFI_SOURCE
        efi.parent.mkdir(parents=True)
        efi.write_bytes(b"MZ arm64-grub fixture")

    def test_configure_boot_for_odin3(self):
        a = "11111111-2222-3333-4444-555555555555"
        b = "66666666-7777-8888-9999-aaaaaaaaaaaa"
        slot.init_card(self.card, a, b, self.root, root_a_part=19, root_b_part=20)
        boot = self.root / "boot"
        (boot / "dtb-7.3.7-edge-sm8750/qcom").mkdir(parents=True)
        (boot / "vmlinuz-7.3.7-edge-sm8750").write_bytes(b"kernel")
        (boot / "initrd.img-7.3.7-edge-sm8750").write_bytes(b"initrd")
        (boot / "couchmix-args").write_text("quiet console=tty3 vt.global_cursor_default=0\n")
        (boot / "dtb-7.3.7-edge-sm8750/qcom/cq8725s-ayn-odin3.dtb").write_bytes(b"dtb")
        (self.root / "etc/couchmix").mkdir(parents=True, exist_ok=True)
        (self.root / "etc/couchmix-release").write_text("BOARD=odin3\n")
        (self.root / "etc/couchmix/device.json").write_bytes(
            (REPO / "image/boards/odin3/device.json").read_bytes())

        slot.configure_boot(boot, "A")
        cfg = (boot / "couchmix-slot.cfg").read_text()
        self.assertIn("root=PARTUUID=$couchmix_root_uuid", cfg)
        self.assertIn("efi=noruntime", cfg)
        self.assertIn("video=efifb:off", cfg)
        self.assertIn("irqaffinity=0-1", cfg)
        self.assertIn("nosoftlockup", cfg)
        self.assertEqual([w for w in cfg.split() if w.startswith("console=")], ["console=tty3"])
        self.assertIn("couchmix.slot=A", cfg)
        self.assertIn('if [ -n "$cmx_state" -a -f "$cmx_state/odin3-zap.cpio" ]; then', cfg)
        self.assertIn('initrd /boot/initrd.img-7.3.7-edge-sm8750 "$cmx_state/odin3-zap.cpio"', cfg)
        self.assertIn("set cmx_dtb=/boot/dtb-7.3.7-edge-sm8750/qcom/cq8725s-ayn-odin3.dtb", cfg)
        self.assertNotIn("&&", cfg)
        self.assertNotIn("||", cfg)
        if shutil.which("grub-script-check"):
            subprocess.run(["grub-script-check", str(boot / "couchmix-slot.cfg")], check=True)


class Sm8750BoardRegistration(unittest.TestCase):
    def test_odin3_registration_and_armbian_pins(self):
        sys.path.insert(0, str(REPO / "image"))
        import apt_policy
        import board_matrix
        import publish

        self.assertIn("odin3", publish.PUBLIC_BOARDS)
        self.assertIn("odin3", publish.BOARDS)
        expected = [{"board": "odin3", "arch": "arm64", "runner": "ubuntu-24.04-arm"}]
        self.assertEqual(board_matrix.matrix(REPO, "odin3")["include"], expected)
        self.assertEqual(board_matrix.matrix(REPO, "odin3", release=True)["include"], expected)
        self.assertEqual(
            board_matrix.profiles(REPO)["odin3"]["BSP_MIRROR"],
            "https://github.com/couchmix/flash-tools/releases/download/bsp-sm8750-26.11.9",
        )
        vendor, host, locked, pins = apt_policy.vendor_pins(REPO, "odin3")
        self.assertEqual((vendor, host), ("armbian", "apt.armbian.com"))
        self.assertEqual(set(pins), {"linux-image-edge-sm8750", "linux-dtb-edge-sm8750"})
        self.assertEqual(len(locked), 4)
        self.assertNotIn("armbian-firmware", {row["package"] for row in locked})

    def test_firstboot_accepts_trailing_esp_layout_on_odin3(self):
        with patch.object(sys, "path", [str(REPO / "system/couchmix_system"), *sys.path]):
            fb = runpy.run_path(str(REPO / "image/firstboot/couchmix-firstboot"))
        self.assertEqual(fb["layout"](["LAYOUT=ab", "BOARD=odin3"]),
                         ["COUCHMIX", "ROOT_A", "ROOT_B", "DATA"])


class Odin3FirmwareExtractorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_build_ath12k_board2_container(self):
        bdwlan = b"BDWLAN" * 17  # 102 bytes (needs 2-byte pad)
        regdb = b"REGDB" * 11    # 55 bytes (needs 1-byte pad)
        out = fw.build_ath12k_board2(bdwlan, regdb)
        self.assertTrue(out.startswith(fw.ATH12K_BOARD2_MAGIC))
        self.assertEqual(len(out) % 4, 0)
        pos = len(fw.ATH12K_BOARD2_MAGIC)
        seen = {}
        while pos < len(out):
            ie_id, ie_len = struct.unpack_from("<II", out, pos)
            pos += 8
            body = out[pos:pos + ie_len]
            pos += (ie_len + 3) & ~3
            p2 = 0
            names, payload = [], None
            while p2 < len(body):
                sub_id, sub_len = struct.unpack_from("<II", body, p2)
                p2 += 8
                sub_data = body[p2:p2 + sub_len]
                p2 += (sub_len + 3) & ~3
                if sub_id == fw.ATH12K_BD_SUB_NAME:
                    names.append(sub_data)
                elif sub_id == fw.ATH12K_BD_SUB_DATA:
                    payload = sub_data
            seen[ie_id] = (tuple(names), payload)
        self.assertEqual(seen[fw.ATH12K_BD_IE_BOARD], (fw.WCN7860_BOARD_NAMES, bdwlan))
        self.assertEqual(seen[fw.ATH12K_BD_IE_REGDB], (fw.WCN7860_BOARD_NAMES, regdb))

    def test_patch_aw883xx_acf_16bit_i2s_and_checksums(self):
        raw = _make_aw883xx_acf((0x04E8, 0x08E8))
        patched = fw.patch_aw883xx_acf(raw)
        self.assertNotEqual(patched, raw)
        # Idempotent once patched.
        self.assertEqual(fw.patch_aw883xx_acf(patched), patched)
        # Verify both channels' I2SCTRL1 cleared from 0x04e8/0x08e8 -> 0x0408/0x0808,
        # and every sub-bin checksum, outer checksum, and DDE CRC-8 verifies cleanly.
        seen_vals = []
        for idx in range(2):
            dde_off = 80 + idx * 64
            _, _, _, _, _, _, dtype, dsize, doff, dcrc = struct.unpack_from("<I16sHHHHIIII", patched, dde_off)
            self.assertEqual(dtype, fw.ACF_SEC_TYPE_MULTIPLE_BIN)
            self.assertEqual(fw._aw_crc8(patched[doff:doff + dsize]), dcrc)
            outer_cs = struct.unpack_from("<I", patched, doff)[0]
            self.assertEqual(outer_cs, sum(patched[doff + 4:doff + dsize]) & 0xFFFFFFFF)
            sub_rel, sub_size = struct.unpack_from("<II", patched, doff + 64)
            sub_off = doff + 60 + sub_rel
            sub_cs = struct.unpack_from("<I", patched, sub_off)[0]
            self.assertEqual(sub_cs, sum(patched[sub_off + 4:sub_off + sub_size]) & 0xFFFFFFFF)
            regs = dict(struct.unpack_from("<HH", patched, sub_off + 64 + r * 4) for r in range(3))
            seen_vals.append(regs[0x0006])
        self.assertEqual(seen_vals, [0x0408, 0x0808])

        with self.assertRaises(ValueError):
            fw.patch_aw883xx_acf(b"NOT_AN_ACF" * 16)

    def test_extract_from_mounts_and_idempotency(self):
        modem = self.root / "modem"
        bt = self.root / "bt"
        vendor = self.root / "vendor"
        dest = self.root / "dest"
        (modem / "image/peach").mkdir(parents=True)
        (bt / "image").mkdir(parents=True)
        (vendor / "firmware").mkdir(parents=True)

        for stem in ("adsp", "adsp_dtb", "cdsp", "cdsp_dtb"):
            _make_pil_elf32(modem / "image", stem, [(0x1000, stem.encode() * 8)])
        (modem / "image/soccp.mbn").write_bytes(b"\x7fELFSOCCP")
        for jsn in ("adspr.jsn", "adsps.jsn", "adspua.jsn", "adspuo.jsn", "battmgr.jsn", "cdspr.jsn"):
            (modem / "image" / jsn).write_text('{"ok": true}\n')
        for name, data in (
            ("amss20.bin", b"AMSS20"),
            ("aux_ucode20.elf", b"AUX20"),
            ("phy_ucode20.elf", b"PHY20"),
            ("bdwlan.elf", b"BDWLAN-ODIN3"),
            ("regdb.bin", b"REGDB-ODIN3"),
            ("qdss_trace_config_v2.cfg", b"QDSS"),
        ):
            (modem / "image/peach" / name).write_bytes(data)

        (bt / "image/gngbtfw20.mbn").write_bytes(b"BTFW20")
        (bt / "image/gngbtnv20.bin").write_bytes(b"BTNV20")
        (bt / "image/gngbtnv20.b01").write_bytes(b"BTNV20-B01")

        (vendor / "firmware/gen80000_zap.mbn").write_bytes(b"\x7fELFzap830")
        raw_acf = _make_aw883xx_acf((0x04E8, 0x08E8))
        (vendor / "firmware/aw883xx_acf.bin").write_bytes(raw_acf)

        self.assertFalse(fw.is_extracted(dest))
        manifest = fw.extract_from_mounts(modem, bt, vendor, dest)
        self.assertTrue(set(fw.REQUIRED_FILES).issubset(manifest))
        self.assertIn("qca/gngbtnv20.b01", manifest)
        self.assertTrue(fw.is_extracted(dest))
        self.assertEqual((dest / fw.ZAP_REL).read_bytes(), b"\x7fELFzap830")
        self.assertEqual((dest / fw.AW883XX_ACF_REL).read_bytes(), fw.patch_aw883xx_acf(raw_acf))
        self.assertEqual((dest / "ath12k/WCN7860/hw2.0/amss.bin").read_bytes(), b"AMSS20")
        self.assertEqual((dest / "qca/gngbtfw20.mbn").read_bytes(), b"BTFW20")
        self.assertEqual((dest / "qca/gngbtnv20.b01").read_bytes(), b"BTNV20-B01")
        self.assertTrue((dest / fw.BOARD2_REL).read_bytes().startswith(fw.ATH12K_BOARD2_MAGIC))

        with patch.object(fw, "parse_super_partitions", side_effect=AssertionError("should not parse")):
            self.assertFalse(fw.extract_firmware(dest, self.root / "no-devs"))

        (dest / fw.BOARD2_REL).unlink()
        self.assertFalse(fw.is_extracted(dest))

    def test_zap_overlay_and_module_loading(self):
        dest = self.root / "dest"
        (dest / "qcom/sm8750/ayn/odin3").mkdir(parents=True)
        zap_bytes = b"\x7fELF" + b"ZAP830!!" * 100
        (dest / fw.ZAP_REL).write_bytes(zap_bytes)

        overlay = self.root / "esp/EFI/couchmix/odin3-zap.cpio"
        self.assertTrue(fw.sync_zap_overlay(dest, overlay))
        self.assertFalse(fw.sync_zap_overlay(dest, overlay))
        if shutil.which("cpio"):
            unpacked = self.root / "unpacked"
            unpacked.mkdir()
            subprocess.run(["cpio", "-id", "--quiet"], input=overlay.read_bytes(), cwd=unpacked, check=True)
            self.assertEqual((unpacked / fw.ZAP_OVERLAY_REL).read_bytes(), zap_bytes)

        loaded = []
        fw.load_board_modules(run=lambda cmd, **kw: loaded.append(cmd))
        self.assertEqual(loaded, [
            ["modprobe", "qcom_q6v5_pas"],
            ["modprobe", "qcom_battmgr"],
            ["modprobe", "ath12k_wifi7"],
            ["modprobe", "hci_uart"],
        ])


class Odin3BootstrapBuilderTests(unittest.TestCase):
    def test_build_sparse_uefi_fat32_bootstrap_and_fingerprint(self):
        sys.path.insert(0, str(REPO / "dev"))
        from kit import flash_fastboot as fb, sparse

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            kernel = root / "vmlinuz"
            dtb = root / "odin3.dtb"
            bb = root / "busybox"
            sg = root / "sgdisk"
            out = root / "odin3-bootstrap.img"
            kernel.write_bytes(b"KERNEL-IMAGE" * 100)
            dtb.write_bytes(b"\xd0\x0d\xfe\xed" + b"DTB" * 32)
            bb.write_bytes(b"\x7fELFbb")
            sg.write_bytes(b"\x7fELFsg")

            boot_builder.build(kernel, dtb, bb, sg, None, out)
            uncompressed, _off, size, entry = fb._inspect_uefi_sparse_bootstrap(out)
            self.assertEqual(uncompressed, boot_builder.TOTAL_SECTORS * boot_builder.SECTOR)
            self.assertEqual(size, boot_builder.BOOT_ENTRY_SIZE)
            self.assertIn(b"title Couchmix Odin 3 Bootstrap\n", entry)
            self.assertIn(b"devicetree /odin3.dtb\n", entry)

            # Verify sparse image decodes cleanly to the full 264 MiB FAT32 volume.
            decoded = io.BytesIO()
            self.assertEqual(sparse.decode(out, decoded), uncompressed)
            raw = decoded.getvalue()
            self.assertEqual(struct.unpack_from("<H", raw, 11)[0], 4096)
            self.assertEqual(raw[82:90], b"FAT32   ")

        # Verify Odin 3 stock p1..p16 fingerprint (misc at p11, super at p15, rawdump at p16)
        # and SM8750 PMIC SDAM reboot-reason fastboot handoff.
        self.assertIn("1:nvdata1 5:persist 11:misc 12:metadata 13:vbmeta_system_a 14:vbmeta_system_b 15:super 16:rawdump",
                      boot_builder.INIT_SCRIPT)
        self.assertIn('if [ "$num" -le 16 ]; then', boot_builder.INIT_SCRIPT)
        self.assertIn("reboot-reason@48,1", boot_builder.INIT_SCRIPT)


class Odin3PerformanceTuningTests(unittest.TestCase):
    SAMPLE_INTERRUPTS = "\n".join([
        "           CPU0       CPU1       CPU2       CPU3       CPU4       CPU5       CPU6       CPU7",
        " 13:        245          0          0          0          0          0          0          0  GICv3 261 Level     ipcc_0",
        "198:      52772          0          0          0          0          0          0          0  GICv3 494 Level     qcom_geni_serial_uart2",
        "201:         10          0          0          0          0          0          0          0  GICv3 390 Level     a94000.i2c",
        "215:      84294          0          0          0          0          0          0          0  GICv3 332 Level     gpu-irq",
        "250:         17          0          0          0          0          0          0          0  GICv3 528 Edge      soundwire",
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

    def test_tune_gpu_and_irqs(self):
        self._put(self.sys_root / "class/devfreq/3d00000.gpu/polling_interval", "50\n")
        self._put(self.sys_root / "kernel/debug/dri/1/devfreq/upthreshold", "50\n")
        self._put(self.sys_root / "kernel/debug/dri/1/devfreq/downdifferential", "10\n")
        self._put(self.sys_root / "devices/platform/soc@0/3d00000.gpu/power/autosuspend_delay_ms", "66\n")
        self._put(self.proc_root / "interrupts", self.SAMPLE_INTERRUPTS)
        for irq in ("13", "198", "201", "215", "250"):
            self._put(self.proc_root / "irq" / irq / "smp_affinity_list", "0-7\n")

        status, errors = tune.tune_gpu(self.sys_root)
        self.assertEqual(errors, [])
        self.assertTrue(all(status.values()))
        applied, irq_errors = tune.tune_irqs(self.proc_root, require_late=True)
        self.assertEqual(irq_errors, [])
        self.assertEqual(applied, {
            "gpu-irq:215": "5",
            "qcom_geni_serial_uart2:198": "2",
            "ipcc_0:13": "2",
            "soundwire:250": "2",
            "a94000.i2c:201": "2",
        })

    def test_bsp_scripts_and_rt_isolation(self):
        board_dir = REPO / "image/boards/odin3"
        rootfs = board_dir / "rootfs"
        for script in (REPO / "image/families/sm8750/bsp.sh", board_dir / "bsp.sh",
                       board_dir / "build-topology.sh",
                       rootfs / "etc/initramfs-tools/hooks/couchmix-sm8750-firmware"):
            subprocess.run(["bash", "-n", str(script)], check=True)
        self.assertTrue((rootfs / "etc/initramfs-tools/hooks/couchmix-sm8750-firmware").stat().st_mode & 0o111)
        rt_default = (rootfs / "etc/systemd/user.conf.d/50-couchmix-odin3-rt-default.conf").read_text()
        self.assertIn("DefaultLimitRTPRIO=0", rt_default)
        self.assertIn("DefaultLimitNICE=0", rt_default)
        all_files = {p.relative_to(rootfs).as_posix(): p for p in rootfs.rglob("*") if p.is_file()}
        self.assertNotIn("etc/pipewire/pipewire.conf.d/50-couchmix-game-bus.conf", all_files)
        all_non_comments = "\n".join(
            ln for text in ((board_dir / "bsp.sh").read_text(), *(p.read_text() for p in all_files.values()))
            for ln in text.splitlines() if not ln.lstrip().startswith("#")
        )
        self.assertNotIn("LimitMEMLOCK=infinity", all_non_comments)


if __name__ == "__main__":
    unittest.main()
