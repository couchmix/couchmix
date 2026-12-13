import importlib.util
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch


os.environ["PATH"] += os.pathsep + "/usr/sbin"
BOARDS = Path(__file__).resolve().parents[1] / "boards"
FAMILIES = Path(__file__).resolve().parents[1] / "families"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pack = load("rk_pack", FAMILIES / "rk3588/pack.py")
slot = load("rk_slot", FAMILIES / "rk3588/slot.py")


class SelectorUpdates(unittest.TestCase):
    def test_old_current_and_matching_dual_selector_arguments(self):
        for name, allowed in (("slot", ("A", "B")), ("trial", ("0", "1"))):
            current = f"couchmix.{name}="
            old = f"couchmix.spike_{name}="
            for value in allowed:
                for args in ([old + value], [current + value], [old + value, current + value]):
                    with self.subTest(args=args):
                        self.assertEqual(slot.selector_argument(args, name, allowed), value)
            for args in ([], [current + "bad"], [old + "bad"], [current + allowed[0], old + allowed[1]],
                         [current + allowed[0]] * 2, [old + allowed[0]] * 2,
                         [current + allowed[0], old + allowed[0], old + allowed[0]]):
                with self.subTest(args=args), self.assertRaises(ValueError):
                    slot.selector_argument(args, name, allowed)

    def test_confirmation_converges_both_records_before_next_update(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(slot, "CARD", Path(tmp)):
            card = Path(tmp)
            slot.write_record(card, "backup.env", "A")
            (card / "default.env").write_bytes(b"CMX")
            state = {"running": "B", "default": "A", "trial": True, "pending": "clear"}
            with patch.object(slot, "boot_status", return_value=state), patch.object(
                    slot, "write_record", wraps=slot.write_record) as write:
                slot.run("confirm")
                self.assertEqual([c.args[1:] for c in write.call_args_list], [
                    ("default.env", "A"), ("default.env", "B"), ("backup.env", "B")])
            # If the primary was torn during the NEXT trial, its backup must
            # still refer to the confirmed slot whose bytes are untouched.
            (card / "default.env").write_bytes(b"CMX")
            state.update(trial=False, default="B")
            with patch.object(slot, "boot_status", return_value=state):
                slot.prepare_update()
            self.assertEqual(slot.read_record(card, "default.env"), "B")
            self.assertEqual(slot.read_record(card, "backup.env"), "B")

    def test_repair_refuses_to_replace_a_conflicting_valid_default(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(slot, "CARD", Path(tmp)):
            slot.write_record(Path(tmp), "default.env", "A")
            slot.write_record(Path(tmp), "backup.env", "B")
            with self.assertRaisesRegex(ValueError, "consistent"):
                slot.heal_committed("B")
            self.assertEqual(slot.read_record(Path(tmp), "default.env"), "A")

    def test_boards_share_the_production_selector(self):
        shared = (FAMILIES / "rk3588/slot.py").resolve()
        for board in pack.BOARDS:
            self.assertEqual((BOARDS / board / "slot.py").resolve(), shared)

    def test_boot_script_accepts_vendor_and_mainline_filesize_formats(self):
        # Rockchip's vendor U-Boot 2017.09 formats env_set_hex as "0x%lx" ("0x4"),
        # while mainline U-Boot (used in QEMU selector tests) formats "%lx" ("4").
        script = (FAMILIES / "rk3588/boot.cmd").read_text()
        self.assertIn('test "${filesize}" = "4" -o "${filesize}" = "0x4"', script)

    def test_rk3588_shared_tuning_invariants(self):
        rk = FAMILIES / "rk3588"
        rk_rootfs = rk / "rootfs"
        for rel in (
            "bsp.sh",
            "couchmix-rk3588-tune",
            "rootfs/etc/systemd/system/couchmix-rk3588-tune.service",
            "rootfs/etc/udev/rules.d/60-couchmix-rk3588-tuning.rules",
            "rootfs/etc/sysctl.d/99-couchmix-rk3588-perf.conf",
            "rootfs/etc/security/limits.d/30-couchmix-nice.conf",
            "rootfs/etc/systemd/user.conf.d/10-couchmix-default-nice.conf",
        ):
            self.assertTrue((rk / rel).is_file(), f"missing {rel}")
        for script in (FAMILIES / "lib.sh", rk / "bsp.sh", rk / "couchmix-rk3588-tune",
                       BOARDS / "opi5b/bsp.sh", BOARDS / "rock5c/bsp.sh"):
            subprocess.run(["bash", "-n", str(script)], check=True)

        # Shared RK3588 tuning applies to both opi5b and rock5c without forking couchmix-session.sh.
        rk_bsp = (rk / "bsp.sh").read_text()
        self.assertIn("install_rk3588_tuning", rk_bsp)
        self.assertIn('install_rootfs_tree "$rk_dir/rootfs"', rk_bsp)
        for board in ("opi5b", "rock5c"):
            bsp_text = (BOARDS / board / "bsp.sh").read_text()
            self.assertIn("install_rk3588_kernel", bsp_text)
            self.assertNotIn("couchmix-session.sh", bsp_text)
        self.assertNotIn("couchmix-session.sh", rk_bsp)

        # Udev triggers devfreq/GPU tuning directly on module bind (no boot-order race with panthor).
        rules = (rk_rootfs / "etc/udev/rules.d/60-couchmix-rk3588-tuning.rules").read_text()
        self.assertIn('SUBSYSTEM=="devfreq", KERNEL=="fb000000.gpu-panthor|dmc|fdab0000.npu"', rules)
        self.assertIn("/usr/local/libexec/couchmix-rk3588-tune devfreq %k", rules)
        self.assertIn('ATTR{queue/scheduler}="kyber"', rules)
        tune = (rk / "couchmix-rk3588-tune").read_text()
        self.assertIn("/sys/devices/platform/fb000000.gpu-panthor/power/control", tune)
        self.assertIn("/sys/class/devfreq/fb000000.gpu-panthor/governor", tune)
        self.assertIn("/sys/class/devfreq/dmc/governor", tune)
        # Keep min_freq / scaling_min_freq unclamped so thermal cooling stays unconstrained.
        self.assertNotIn("> \"$p/scaling_min_freq\"", tune)
        self.assertNotIn("> \"$gpu/min_freq\"", tune)
        self.assertNotIn("> \"$dmc/min_freq\"", tune)

        # Nice limits stay isolated: no RTPRIO elevation, default user units to nice 0,
        # and clamp couchmix-supervisor explicitly so jailed games cannot set negative nice.
        all_rk_text = rk_bsp + "\n" + "\n".join(p.read_text() for p in sorted(rk_rootfs.rglob("*")) if p.is_file())
        self.assertNotIn("usermod -aG pipewire", all_rk_text)
        self.assertNotIn("LimitRTPRIO", all_rk_text)
        self.assertNotIn("rtprio", all_rk_text)
        self.assertIn("couchmix - nice -12", (rk_rootfs / "etc/security/limits.d/30-couchmix-nice.conf").read_text())
        self.assertIn("DefaultLimitNICE=0", (rk_rootfs / "etc/systemd/user.conf.d/10-couchmix-default-nice.conf").read_text())
        repo = BOARDS.parents[1]
        sup_unit = (repo / "console/setup/systemd/couchmix-supervisor.service").read_text()
        self.assertIn("LimitNICE=0", sup_unit)

        # No dead sysctls or RT runtime override.
        sysctl = (rk_rootfs / "etc/sysctl.d/99-couchmix-rk3588-perf.conf").read_text()
        self.assertNotIn("sched_rt_runtime_us", sysctl)
        self.assertNotIn("vm.swappiness", sysctl)

    def test_rk3588_zram_activates_lzo_rle_or_lz4_capped_at_4gib(self):
        tune = FAMILIES / "rk3588/couchmix-rk3588-tune"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zram = root / "sys/block/zram0"
            zram.mkdir(parents=True)
            (zram / "comp_algorithm").write_text("[lzo-rle] lzo zstd\n")
            (zram / "disksize").write_text("0\n")
            proc = root / "proc"
            (proc / "sys/vm").mkdir(parents=True)
            (proc / "sys/vm/page-cluster").write_text("3\n")
            (proc / "swaps").write_text("Filename\tType\tSize\tUsed\tPriority\n")
            (proc / "meminfo").write_text("MemTotal:       16384000 kB\n")
            calls = root / "calls.log"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            for tool in ("mkswap", "swapon"):
                t = bin_dir / tool
                t.write_text(f"#!/bin/sh\necho {tool} \"$*\" >> \"{calls}\"\n")
                t.chmod(0o755)
            env = {
                "PATH": f"{bin_dir}:/usr/bin:/bin",
                "SYSFS_ROOT": str(root / "sys"),
                "PROC_ROOT": str(proc),
            }
            subprocess.run(["bash", str(tune), "zram"], env=env, check=True)
            self.assertEqual((zram / "comp_algorithm").read_text().strip(), "lzo-rle")
            self.assertEqual((zram / "disksize").read_text().strip(), str(4 * 1024 * 1024 * 1024))
            self.assertEqual((proc / "sys/vm/page-cluster").read_text().strip(), "0")
            self.assertEqual(calls.read_text().splitlines(), [
                "mkswap -q /dev/zram0",
                "swapon -p 100 /dev/zram0",
            ])

            # Second run with active swap is a no-op.
            (proc / "swaps").write_text("Filename\tType\tSize\tUsed\tPriority\n/dev/zram0\tpartition\t4194300\t0\t100\n")
            subprocess.run(["bash", str(tune), "zram"], env=env, check=True)
            self.assertEqual(len(calls.read_text().splitlines()), 2)


class DiskPacking(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.image = self.work / "factory.img"
        self.root = self.work / "installed"
        self.rootfs = self.work / "ROOT_A"
        with self.rootfs.open("wb") as root:
            root.truncate(pack.ROOT_SIZE)
            root.write(b"installed ROOT_A, beginning")
            root.seek(-32, os.SEEK_END)
            root.write(b"installed ROOT_A, end")

    def loaders(self, board):
        directory = self.root / f"usr/lib/linux-u-boot-vendor-{pack.BOARDS[board]}"
        directory.mkdir(parents=True)
        for name, _, _ in pack.STAGES:
            (directory / name).write_bytes((board + name).encode() * 53)
        return directory

    def test_overlapping_or_missing_boot_stage_rejected_before_packing(self):
        directory = self.loaders("opi5b")
        for name, start, end in pack.STAGES:
            file = directory / name
            data = file.read_bytes()
            for invalid_size in (0, (end - start) * pack.SECTOR + 1):
                with file.open("wb") as out:
                    out.truncate(invalid_size)
                with self.assertRaisesRegex(ValueError, name):
                    pack.pack("opi5b", self.root, self.rootfs, self.image)
                self.assertFalse(self.image.exists())
            file.write_bytes(data)

    @unittest.skipUnless(all(shutil.which(tool) for tool in (
        "sfdisk", "mkfs.ext4", "mkimage", "mkfs.fat", "fsck.fat", "mcopy", "mtype")), "RK image tools required")
    def test_exact_loaders_empty_inactive_slot_and_board_marker_for_each_board(self):
        for board in pack.BOARDS:
            with self.subTest(board=board):
                loaders = self.loaders(board)
                pack.pack(board, self.root, self.rootfs, self.image)
                table = json.loads(subprocess.check_output(["sfdisk", "--json", self.image]))["partitiontable"]
                parts = table["partitions"]
                self.assertEqual(table["label"], "gpt")
                self.assertEqual([p["name"] for p in parts], ["COUCHMIX", "ROOT_A", "ROOT_B", "DATA"])
                self.assertIn("LegacyBIOSBootable", parts[0]["attrs"])
                self.assertEqual(parts[0]["start"], 32768)
                self.assertEqual([p["size"] * 512 for p in parts], [size for _, size in pack.LAYOUT])
                with self.image.open("rb") as image:
                    for name, start, _ in pack.STAGES:
                        stage = (loaders / name).read_bytes()
                        image.seek(start * 512)
                        self.assertEqual(image.read(len(stage)), stage)
                    image.seek(parts[1]["start"] * 512)
                    self.assertTrue(image.read(32).startswith(b"installed ROOT_A, beginning"))
                    image.seek((parts[2]["start"] * 512) - 32)
                    self.assertTrue(image.read(32).startswith(b"installed ROOT_A, end"))
                    self.assertEqual(image.read(2048), bytes(2048))
                    image.seek(parts[3]["start"] * 512 + 1024 + 24)
                    self.assertEqual(1024 << struct.unpack("<I", image.read(4))[0], 4096)
                    image.seek(parts[3]["start"] * 512 + 1024 + 56)
                    self.assertEqual(image.read(2), b"\x53\xef")  # ext4 superblock
                fat = f"{self.image}@@{parts[0]['start'] * 512}"
                marker = subprocess.check_output(["mtype", "-i", fat, "::/couchmix-boot.txt"])
                self.assertEqual(marker, f"couchmix-boot 1\nboard={board}\n".encode())
                script = subprocess.check_output(["mtype", "-i", fat, "::/boot.scr"])
                for part in parts[1:3]:
                    self.assertIn(part["uuid"].lower().encode(), script)


if __name__ == "__main__":
    unittest.main()
