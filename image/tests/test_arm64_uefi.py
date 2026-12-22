"""ARM64 GRUB handoff and on-disk formats for removable media and UFS."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


BOARDS = Path(__file__).resolve().parents[1] / "boards"
UEFI = Path(__file__).resolve().parents[1] / "families/arm64-uefi"


class Arm64Uefi(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.root = self.work / "root"
        self.updater = self.root / "usr/local/lib/couchmix-updater"
        self.updater.mkdir(parents=True)
        (self.updater / "BOOTAA64.EFI").write_bytes(b"MZ arm64-grub fixture")

    def test_acpi_slots_boot_with_standalone_installed_selector(self):
        boot = self.root / "boot"
        boot.mkdir()
        (boot / "vmlinuz-6.18-cix").write_bytes(b"kernel")
        (boot / "initrd.img-6.18-cix").write_bytes(b"initrd")
        (boot / "couchmix-args").write_text("quiet console=tty3 vt.global_cursor_default=0\n")
        (self.root / "etc/couchmix").mkdir(parents=True)
        (self.root / "etc/couchmix-release").write_text("BOARD=opi6\n")
        shutil.copyfile(BOARDS / "opi6/device.json", self.root / "etc/couchmix/device.json")
        tool = self.updater / "board_slot.py"
        shutil.copyfile(BOARDS / "opi6/slot.py", tool)
        for bad in ("", " \n", "quiet\nconsole=tty3\n"):
            (boot / "couchmix-args").write_text(bad)
            bad_run = subprocess.run([sys.executable, "-I", tool, "configure-boot", boot, "A"],
                                     capture_output=True, text=True)
            self.assertNotEqual(bad_run.returncode, 0)
            self.assertIn("couchmix-args", bad_run.stderr)
        (boot / "couchmix-args").write_text("quiet console=tty3 vt.global_cursor_default=0\n")
        for slot in ("A", "B"):
            subprocess.run([sys.executable, "-I", tool, "configure-boot", boot, slot], check=True)
            config = boot / "couchmix-slot.cfg"
            lines = config.read_text().splitlines()
            self.assertEqual(lines[0].split()[:3], ["linux", "/boot/vmlinuz-6.18-cix",
                                                    "root=PARTUUID=$couchmix_root_uuid"])
            self.assertIn(f"couchmix.slot={slot} $couchmix_trial_arg", lines[0])
            self.assertIn("quiet console=tty3 vt.global_cursor_default=0", lines[0])
            self.assertEqual([w for w in lines[0].split() if w.startswith("console=")], ["console=tty3"])
            self.assertEqual(lines[0].split().count("quiet"), 1)
            self.assertIn("acpi=force", lines[0].split())
            self.assertIn("clk_ignore_unused", lines[0].split())
            self.assertIn("rt_group_sched=0", lines[0].split())
            self.assertNotIn("efi=noruntime", lines[0])
            self.assertNotIn("devicetree", config.read_text())
            self.assertIn("  if initrd /boot/initrd.img-6.18-cix; then", lines)
            self.assertIn("    boot", lines)
            self.assertIn('if [ -n "$couchmix_trial_arg" ]; then reboot; fi', lines)
            if shutil.which("grub-script-check"):
                subprocess.run(["grub-script-check", config], check=True)

    @unittest.skipUnless(all(shutil.which(tool) for tool in
                             ("sfdisk", "mkfs.ext4", "mcopy", "mtype", "fsck.fat", "mkfs.fat")),
                         "ARM64 image tools required")
    def test_factory_esp_matches_media_and_points_to_both_gpt_slots(self):
        rootfs = self.work / "rootfs.img"
        with rootfs.open("wb") as stream:
            stream.truncate(4 * 1024**3)
            stream.write(b"factory-A")
        disk = self.work / "factory.img"
        for board, sector_size, fat_type in (("opi6", 512, b"FAT32"), ("odin2portal", 4096, b"FAT16"), ("odin3", 4096, b"FAT16")):
            with self.subTest(board=board):
                subprocess.run([sys.executable, UEFI / "pack.py", "factory", board, self.root, rootfs, disk],
                               check=True)
                table = json.loads(subprocess.check_output(["sfdisk", "--json", disk]))["partitiontable"]
                parts = table["partitions"]
                self.assertEqual([p["name"] for p in parts], ["COUCHMIX", "ROOT_A", "ROOT_B", "DATA"])
                self.assertEqual([p["size"] * 512 // 1024**2 for p in parts], [128, 4096, 4096, 128])
                self.assertEqual(parts[0]["type"].upper(), "C12A7328-F81F-11D2-BA4B-00A0C93EC93B")
                offset = parts[0]["start"] * 512
                with disk.open("rb") as stream:
                    stream.seek(offset)
                    boot = stream.read(512)
                    self.assertEqual(int.from_bytes(boot[11:13], "little"), sector_size)
                    self.assertIn(fat_type, boot)
                    stream.seek(parts[1]["start"] * 512)
                    self.assertEqual(stream.read(9), b"factory-A")
                    stream.seek(parts[2]["start"] * 512)
                    self.assertEqual(stream.read(4096), bytes(4096))

                def read(name):
                    return subprocess.check_output(["mtype", "-i", f"{disk}@@{offset}", "::/" + name])

                self.assertEqual(read("couchmix-boot.txt"), f"couchmix-boot 1\nboard={board}\n".encode())
                self.assertEqual(read("EFI/BOOT/BOOTAA64.EFI"), (self.updater / "BOOTAA64.EFI").read_bytes())
                menu = (UEFI / "grub.cfg.in").read_bytes()
                self.assertEqual(read("EFI/BOOT/grub.cfg"), menu)
                self.assertEqual(read("EFI/debian/grub.cfg"), menu)
                config = read("EFI/couchmix/slots.cfg").decode().splitlines()
                for slot, number in (("a", 2), ("b", 3)):
                    self.assertIn(f"root_{slot}_part={number}", config)
                    self.assertIn(f"root_{slot}_uuid={parts[number - 1]['uuid'].lower()}", config)
