import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parents[1] / "boards/pi5"
spec = importlib.util.spec_from_file_location("pi_factory", HERE / "pack.py")
pack = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pack)


@unittest.skipUnless(all(shutil.which(tool) for tool in
                         ("sfdisk", "mkfs.ext4", "mcopy", "mtype", "fsck.fat", "mkfs.fat")), "Pi image tools required")
class PiFactory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.firmware = self.work / "firmware"
        self.firmware.mkdir()
        for name in ("kernel_2712.img", "bcm2712-rpi-5-b.dtb", "LICENCE.broadcom", "initramfs_2712"):
            (self.firmware / name).write_bytes(name.encode() + b"\n")
        (self.firmware / "config.txt").write_text("[all]\nauto_initramfs=1\n")
        (self.firmware / "cmdline.txt").write_text("console=tty3 root=PARTLABEL=ROOT_A ro quiet vt.global_cursor_default=0\n")

    def test_missing_notice_or_symlink_stops_before_publication(self):
        out = self.work / "boot.img"
        notice = self.firmware / "LICENCE.broadcom"
        notice.unlink()
        with self.assertRaisesRegex(ValueError, "LICENCE.broadcom"):
            pack.firmware_image(self.firmware, "B", out)
        notice.symlink_to(self.firmware / "kernel_2712.img")
        with self.assertRaisesRegex(ValueError, "non-FAT"):
            pack.firmware_image(self.firmware, "A", out)
        self.assertFalse(out.exists())

    def test_shipping_geometry_complete_firmware_slots_and_blank_factory_standby(self):
        def read(volume, name):
            return subprocess.check_output(["mtype", "-i", str(volume), "::/" + name])

        original = (self.firmware / "cmdline.txt").read_bytes()
        for slot, filename in (("A", "boot.img"), ("B", "boot-b.img")):
            image = self.work / filename
            pack.firmware_image(self.firmware, slot, image)
            self.assertEqual(original, (self.firmware / "cmdline.txt").read_bytes())
            args = read(image, "cmdline.txt").split()
            self.assertIn(f"root=PARTLABEL=ROOT_{slot}".encode(), args)
            self.assertTrue({b"console=tty3", b"quiet", b"vt.global_cursor_default=0"} <= set(args))
            self.assertIn(b"kernel_watchdog_timeout=60", read(image, "config.txt").splitlines())
            self.assertEqual(image.stat().st_size, 256 * pack.MIB)
            for name in ("kernel_2712.img", "bcm2712-rpi-5-b.dtb", "initramfs_2712", "LICENCE.broadcom"):
                self.assertEqual(read(image, name), (self.firmware / name).read_bytes())
        with (self.work / "rootfs.img").open("wb") as root:
            root.truncate(pack.ROOT_SIZE)
            root.write(b"factory-A")
        disk = self.work / "factory.img"
        pack.factory(self.work, disk)
        table = json.loads(subprocess.check_output(["sfdisk", "--json", disk]))["partitiontable"]
        parts = table["partitions"]
        self.assertEqual([p["name"] for p in parts], ["COUCHMIX", "BOOT_A", "BOOT_B", "ROOT_A", "ROOT_B", "DATA"])
        self.assertEqual([p["size"] * pack.SECTOR // pack.MIB for p in parts], [32, 256, 256, 4096, 4096, 128])
        self.assertEqual(len({p["uuid"] for p in parts}), 6)
        self.assertEqual(parts[0]["start"], 2048)
        self.assertEqual({p["type"].upper() for p in parts[:3]}, {"EBD0A0A2-B9E5-4433-87C0-68B6B72699C7"})
        self.assertEqual({p["type"].upper() for p in parts[3:]}, {"0FC63DAF-8483-4772-8E79-3D69D8477DE4"})
        card = f"{disk}@@{parts[0]['start'] * 512}"
        self.assertEqual(read(card, "couchmix-boot.txt"), b"couchmix-boot 1\nboard=pi5\n")
        self.assertEqual(read(card, "autoboot.txt"), b"[all]\ntryboot_a_b=1\nboot_partition=2\n[tryboot]\nboot_partition=3\n")
        self.assertEqual(read(f"{disk}@@{parts[1]['start'] * 512}", "cmdline.txt"), read(self.work / "boot.img", "cmdline.txt"))
        with disk.open("rb") as src:
            for part in (parts[2], parts[4]):
                src.seek(part["start"] * 512)
                self.assertEqual(src.read(4096), bytes(4096))
            src.seek(parts[3]["start"] * 512)
            self.assertEqual(src.read(9), b"factory-A")
            # ext4 log_block_size at offset 24 after the 1 KiB superblock.
            src.seek(parts[5]["start"] * 512 + 1024 + 24)
            self.assertEqual(int.from_bytes(src.read(4), "little"), 2)
