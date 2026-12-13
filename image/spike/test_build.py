import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import build
with mock.patch.object(sys, "path", [str(Path(__file__).resolve().parents[2] / "system/couchmix_system"), *sys.path]):
    import firstboot


class Build(unittest.TestCase):
    def test_pi_growth_checks_firmware_provenance_before_touching_the_disk(self):
        profile = firstboot.device.profile_for("pi5")
        with (mock.patch.object(Path, "read_text", return_value="BOARD=pi5\nLAYOUT=ab\nSLOT=A"),
              mock.patch.object(firstboot.device, "load_profile", return_value=profile),
              mock.patch.object(firstboot.bootdisk, "mounted_partition", return_value=Path("/sys/mmcblk0p4")),
              mock.patch.object(firstboot.bootdisk, "verify_pi_root", side_effect=ValueError("ambiguous")) as guard,
              mock.patch.object(firstboot, "partition_table") as partition_table):
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                firstboot.grow_data()
        guard.assert_called_once_with(Path("/sys/mmcblk0p4"))
        partition_table.assert_not_called()

    def test_installed_pc_keeps_its_full_size_data_partition_mounted(self):
        disk = Path("/sys/block/nvme0n1")
        partitions = [disk / f"nvme0n1p{n}" for n in (2, 4, 1)]
        profile = firstboot.device.profile_for("x86_64")
        with mock.patch.object(Path, "read_text", side_effect=("BOARD=x86_64\nLAYOUT=ab\n", "1", "4", "2")), \
                mock.patch.object(firstboot.device, "load_profile", return_value=profile), \
                mock.patch.object(firstboot.bootdisk, "mounted_partition", side_effect=partitions), \
                mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1)) as run, \
                mock.patch.object(firstboot, "finish") as finish:
            firstboot.main("couchmix")
        run.assert_called_once_with(["systemd-detect-virt", "--container", "--quiet"])
        finish.assert_called_once_with("couchmix")

    @unittest.skipUnless(shutil.which("mkfs.ext4") or Path("/usr/sbin/mkfs.ext4").exists(), "requires e2fsprogs")
    def test_fs_shrinks_to_slot_capacity_despite_extra_bytes_in_container(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {
                "PATH": os.environ["PATH"] + os.pathsep + "/usr/sbin", "LC_ALL": "C"}):
            root = Path(tmp, "padded.img")
            build.sized_file(root, 48 * build.MIB)
            subprocess.run(["mkfs.ext4", "-q", root], check=True)
            # Keep the backing file long after resize like it would be on
            # an oversized source partition. Only filesystem blocks count.
            original_run = build.run
            def retain_padding(*args, **kwargs):
                result = original_run(*args, **kwargs)
                if args[:2] == ("resize2fs", "-M"):
                    with root.open("r+b") as image:
                        image.truncate(64 * build.MIB)
                return result
            with mock.patch.object(build, "run", side_effect=retain_padding):
                build.size_root(root, 32 * build.MIB)
            self.assertEqual(root.stat().st_size, 32 * build.MIB)
            self.assertLessEqual(build.ext4_bytes(root), root.stat().st_size)
            build.ext4_check(root)

    def test_v1_geometry_stays_at_four_gib_on_both_sides_of_spike_threshold(self):
        self.assertEqual(build.slot_mib(3 * 1024**3, False), 5120)
        for used in (2 * 1024**3, 3 * 1024**3, 5 * 1024**3):
            self.assertEqual(build.slot_mib(used, True), 4096)

    def test_fstab_uses_slot_and_preserves_source_mount_options(self):
        source = ("# custom options\nPARTUUID=old / ext4 defaults,errors=remount-ro 0 1\n"
                  "PARTUUID=old-boot /boot/firmware vfat defaults 0 2\n"
                  "proc /proc proc defaults 0 0\n")
        result = build.fstab(source, "pi5", "B")
        self.assertIn("PARTLABEL=ROOT_B\t/\text4\tdefaults,errors=remount-ro", result)
        self.assertIn("PARTLABEL=BOOT_B\t/boot/firmware", result)
        self.assertIn("proc /proc proc defaults 0 0", result)
        self.assertIn("PARTLABEL=COUCHMIX /boot/couchmix-card", result)
        self.assertIn("PARTLABEL=DATA /data", result)
        self.assertNotIn("PARTUUID=old", result)
        with self.assertRaises(ValueError):
            build.fstab("proc /proc proc defaults 0 0", "pi5", "A")

    def test_refuses_wrong_board_overlaps_and_truncated_source(self):
        table = {"label": "gpt", "sectorsize": 512, "partitions": [
            {"name": "rootfs", "start": 35000, "size": 500},
            {"name": "COUCHMIX", "start": 32768, "size": 512}]}
        self.assertEqual(build.source_parts(table, "rock5c", 36000 * 512)[0]["name"], "COUCHMIX")
        with self.assertRaises(ValueError):
            build.source_parts(table, "pi5", 36000 * 512)
        with self.assertRaises(ValueError):
            build.source_parts(table, "rock5c", 35000 * 512)
        table["partitions"][0]["start"] = 32900
        with self.assertRaises(ValueError):
            build.source_parts(table, "rock5c", 36000 * 512)

    def test_output_must_be_new_and_source_regular(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp, "system.img")
            target.write_bytes(b"unrelated file")
            for source, output in ((target, target), (Path("/dev/null"), Path(tmp, "new.img"))):
                proc = subprocess.run([sys.executable, build.__file__, "pi5", source, output],
                                      capture_output=True, text=True)
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(target.read_bytes(), b"unrelated file")
                self.assertFalse(Path(tmp, "new.img").exists())


class DataGrowth(unittest.TestCase):
    @unittest.skipUnless(shutil.which("debugfs") or Path("/usr/sbin/debugfs").exists(), "requires e2fsprogs")
    def test_grow_cleanly_unmounted_clone(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {
                "PATH": os.environ["PATH"] + os.pathsep + "/usr/sbin"}):
            disk = Path(tmp, "DATA")
            build.sized_file(disk, 32 * build.MIB)
            subprocess.run(["mkfs.ext4", "-q", disk], check=True)
            subprocess.run(["debugfs", "-w", "-R", "set_super_value lastcheck 20100101000000", disk], check=True)
            subprocess.run(["debugfs", "-w", "-R", "set_super_value mtime 20200101000000", disk], check=True)
            target = 64 * build.MIB
            with disk.open("rb+") as f:
                f.truncate(target)
            firstboot.grow_filesystem(disk, target)
            self.assertEqual(build.ext4_bytes(disk), target)

    @unittest.skipUnless(shutil.which("sfdisk") or Path("/usr/sbin/sfdisk").exists(), "requires sfdisk")
    def test_grows_only_data_on_larger_disk_and_preserves_bytes_and_guids(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {
            "PATH": os.environ["PATH"] + os.pathsep + "/usr/sbin"}):
            disk = Path(tmp, "card.img")
            before = build.gpt(disk, "rock5c", 2)
            for name, part in before.items():
                with disk.open("rb+") as raw:
                    raw.seek(part["start"] * 512)
                    raw.write(name.encode())
            with disk.open("rb+") as raw:
                raw.seek(64 * 512)
                raw.write(b"Rockchip loader")
                raw.truncate(disk.stat().st_size + 12 * build.MIB)
            # A mismatched expected layout must leave even DATA unchanged.
            with self.assertRaises(ValueError):
                firstboot.grow_table(disk, ["COUCHMIX", "BOOT_A", "BOOT_B", "ROOT_A", "ROOT_B", "DATA"])
            self.assertEqual(build.read_table(disk)["partitions"], list(before.values()))
            firstboot.grow_table(disk, list(before))
            after = build.read_table(disk)["partitions"]
            self.assertEqual(after[:-1], list(before.values())[:-1])
            self.assertGreater(after[-1]["size"], before["DATA"]["size"])
            self.assertEqual(after[-1], {**before["DATA"], "size": after[-1]["size"]})
            # Retrying between GPT growth and resizing ext4 is harmless.
            firstboot.grow_table(disk, list(before))
            self.assertEqual(build.read_table(disk)["partitions"], after)
            with disk.open("rb") as raw:
                raw.seek(64 * 512)
                self.assertEqual(raw.read(15), b"Rockchip loader")
                for part in after:
                    raw.seek(part["start"] * 512)
                    self.assertEqual(raw.read(len(part["name"])), part["name"].encode())


if __name__ == "__main__":
    unittest.main()
