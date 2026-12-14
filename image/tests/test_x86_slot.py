"""Power-loss recovery and monotonically updated signed UEFI boot paths."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

TOOL = Path(__file__).resolve().parents[1] / "boards/x86_64/slot.py"
spec = importlib.util.spec_from_file_location("x86_board_slot", TOOL)
slot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(slot)


class Selector(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "root"
        self.card = Path(tmp.name) / "esp"

    def packages(self, version):
        database = self.root / "var/lib/dpkg"
        (database / "info").mkdir(parents=True, exist_ok=True)
        status = []
        for name, path, _ in slot.SIGNED:
            file = self.root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            data = f"MZ fixture {name} {version}".encode()
            file.write_bytes(data)
            md5 = hashlib.md5(data, usedforsecurity=False).hexdigest()
            (database / "info" / f"{name}.md5sums").write_text(f"{md5}  {path}\n")
            status.append(f"Package: {name}\nStatus: install ok installed\nArchitecture: amd64\n"
                          f"Maintainer: Test <test@example.org>\nVersion: {version}\nDescription: Fixture\n")
        (database / "status").write_text("\n".join(status))

    def outputs(self):
        return {str(p.relative_to(self.card)): p.read_bytes() for p in self.card.glob("EFI/*/*.efi")} | {
            "EFI/BOOT/BOOTX64.EFI": (self.card / "EFI/BOOT/BOOTX64.EFI").read_bytes()}

    def test_refresh_repairs_missing_files_and_never_downgrades_on_manual_rollback(self):
        self.packages("1.0")
        slot.refresh_efi(self.card, self.root)
        old = self.outputs()
        self.packages("1.1")
        slot.refresh_efi(self.card, self.root)
        newer = self.outputs()
        self.assertEqual(len(newer), 6)
        self.assertTrue(all(old[k] != val for k, val in newer.items()))
        (self.card / "EFI/debian/grubx64.efi").unlink()
        self.packages("1.0")
        slot.refresh_efi(self.card, self.root)
        self.assertEqual(self.outputs(), newer)
        versions = json.loads((self.card / slot.STATE_DIR / "efi-versions.json").read_text())
        self.assertTrue(all(item["version"] == "1.1" for item in versions.values()))

    def test_cut_after_first_path_remains_bootable_and_same_version_retry_finishes(self):
        self.packages("1")
        slot.refresh_efi(self.card, self.root)
        old = self.outputs()
        self.packages("2")
        write = slot.durable_write
        def interrupt(path, data):
            if path.parent.name == "debian":
                raise OSError("interrupted")
            write(path, data)
        with patch.object(slot, "durable_write", side_effect=interrupt), self.assertRaises(OSError):
            slot.refresh_efi(self.card, self.root)
        mixed = self.outputs()
        self.assertTrue(all((mixed[k] == v) == k.startswith("EFI/debian/") for k, v in old.items()))
        slot.refresh_efi(self.card, self.root)
        self.assertTrue(all(self.outputs()[k] != v for k, v in old.items()))

    def test_older_live_repair_recovers_interruption_before_first_efi_write(self):
        self.packages("1")
        slot.refresh_efi(self.card, self.root)
        old = self.outputs()
        self.packages("2")
        write = slot.durable_write
        def interrupt(path, data):
            if path.suffix.lower() == ".efi":
                raise OSError("power cut")
            write(path, data)
        with patch.object(slot, "durable_write", side_effect=interrupt), self.assertRaises(OSError):
            slot.refresh_efi(self.card, self.root)
        self.packages("0.5")
        slot.refresh_efi(self.card, self.root)
        self.assertEqual(self.outputs(), old)
        records = json.loads((self.card / slot.STATE_DIR / "efi-versions.json").read_text())
        self.assertTrue(all(r["version"] == "1" and "previous" not in r for r in records.values()))

    def test_corrupt_signed_source_is_refused_before_either_path_changes(self):
        self.packages("1")
        slot.refresh_efi(self.card, self.root)
        old = self.outputs()
        self.packages("2")
        (self.root / slot.SIGNED[-1][1]).write_bytes(b"MZ invalid")
        with self.assertRaisesRegex(ValueError, "differs"):
            slot.refresh_efi(self.card, self.root)
        self.assertEqual(self.outputs(), old)

    def test_malformed_version_history_reports_recovery_without_overwriting_signed_files(self):
        self.packages("2")
        slot.refresh_efi(self.card, self.root)
        before = self.outputs()
        history = self.card / slot.STATE_DIR / "efi-versions.json"
        valid = json.loads(history.read_bytes())
        self.packages("1")
        for value in (b"{", b"null", b"{}", json.dumps({**valid, "shim-signed": {"version": 42}}).encode(),
                      json.dumps({**valid, "shim-signed": {**valid["shim-signed"], "previous": {}}}).encode()):
            with self.subTest(value=value):
                history.write_bytes(value)
                with self.assertRaisesRegex(ValueError, "restore this file from backup"):
                    slot.refresh_efi(self.card, self.root)
                self.assertEqual(self.outputs(), before)
        history.unlink()
        with self.assertRaisesRegex(ValueError, "Missing EFI version history"):
            slot.refresh_efi(self.card, self.root)
        self.assertEqual(self.outputs(), before)

    def test_each_slot_loads_its_paired_kernel_and_verified_partition(self):
        boot = self.root / "boot"
        boot.mkdir(parents=True)
        (boot / "vmlinuz-6.12").touch()
        with self.assertRaisesRegex(ValueError, "initrd"):
            slot.configure_boot(boot, "B")
        (boot / "initrd.img-6.12").touch()
        for bad in ("", " \n", "quiet\nconsole=tty3\n"):
            (boot / "couchmix-args").write_text(bad)
            with self.assertRaisesRegex(ValueError, "couchmix-args"):
                slot.configure_boot(boot, "B")
        (boot / "couchmix-args").write_text("quiet console=ttyS0,115200n8 console=tty3\n")
        slot.configure_boot(boot, "B")
        config = (boot / "couchmix-slot.cfg").read_text()
        self.assertEqual([w for w in config.split() if w.startswith("console=")],
                         ["console=ttyS0,115200n8", "console=tty3"])
        self.assertEqual(config.split().count("quiet"), 1)
        self.assertIn("root=PARTUUID=$couchmix_root_uuid", config)
        self.assertIn("couchmix.slot=B $couchmix_trial_arg", config)
        self.assertIn("initrd /boot/initrd.img-6.12", config)

    def test_status_rejects_mixed_disks_mismatched_partuuids_and_spoofed_slot(self):
        disk = self.root / "nvme0n1"
        for number, label in enumerate(("COUCHMIX", "ROOT_A", "ROOT_B"), 1):
            part = disk / f"p{number}"
            part.mkdir(parents=True)
            (part / "partition").write_text(str(number))
            (part / "uevent").write_text(f"PARTNAME={label}\n")
        state = self.card / slot.STATE_DIR
        slot.write_env(state / "slots.cfg", root_a_uuid="a", root_b_uuid="b")
        slot.write_env(state / "backup.env", backup_record="CMXA")
        # Fallback to backup if the primary was damaged during an earlier commit.
        (state / "grubenv").write_bytes(b"torn record")
        cmdline = self.root / "cmdline"
        cmdline.write_text("root=PARTUUID=b couchmix.slot=B couchmix.trial=1")
        uuids = {disk / "p2": "a", disk / "p3": "b"}
        with patch.object(slot, "CARD", self.card), patch.object(slot, "CMDLINE", cmdline), \
             patch.object(slot, "partition_uuid", side_effect=uuids.__getitem__), patch.object(slot, "mounted") as mounts:
            mounts.side_effect = [disk / "p3", disk / "p1"]
            self.assertEqual(slot.boot_status(), {"running": "B", "default": "A", "trial": True, "pending": "clear"})
            mounts.side_effect = [disk / "p3", self.root / "usb/p1"]
            with self.assertRaisesRegex(ValueError, "same disk"):
                slot.boot_status()
            mounts.side_effect = [disk / "p3", disk / "p1"]
            cmdline.write_text("root=PARTUUID=a couchmix.slot=A couchmix.trial=1")
            with self.assertRaisesRegex(ValueError, "disagree"):
                slot.boot_status()
            mounts.side_effect = [disk / "p3", disk / "p1"]
            uuids[disk / "p2"] = "wrong"
            with self.assertRaisesRegex(ValueError, "ROOT_A"):
                slot.boot_status()

    def test_failed_reboot_disarms_request_and_successful_confirm_backs_up_default(self):
        path = self.card / slot.STATE_DIR / "grubenv"
        base = {"running": "A", "default": "A", "trial": False, "pending": "clear"}
        slot.write_env(path, committed_slot="A", trial_slot="")
        with patch.object(slot, "CARD", self.card), patch.object(slot, "boot_status", return_value=base), \
             patch.object(slot.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "systemctl")), \
             self.assertRaises(subprocess.CalledProcessError):
            slot.run("trial")
        self.assertEqual(len(path.read_bytes()), 1024)
        self.assertEqual(slot.read_env(path), {"committed_slot": "A", "trial_slot": ""})
        with patch.object(slot, "CARD", self.card), patch.object(slot, "refresh_efi") as refresh, \
             patch.object(slot, "boot_status", return_value=dict(base, running="B", trial=True)):
            slot.run("confirm")
            refresh.assert_called_once_with(self.card, Path("/"))
        self.assertEqual(slot.read_env(path)["committed_slot"], "B")
        self.assertEqual(slot.read_env(path.with_name("backup.env")), {"backup_record": "CMXB"})


class CommittedSlotRecovery(unittest.TestCase):
    def test_confirm_refreshes_each_grub_menu_before_committing_and_can_retry(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(slot, "CARD", Path(tmp)), patch.object(slot, "refresh_efi"):
            state = slot.CARD / slot.STATE_DIR
            slot.write_env(state / "grubenv", committed_slot="A", trial_slot="")
            slot.write_env(state / "backup.env", backup_record="CMXA")
            paths = [slot.CARD / "EFI" / folder / "grub.cfg" for folder in ("BOOT", "debian")]
            for path in paths:
                path.parent.mkdir(parents=True)
                path.write_bytes(b"old installer menu")
            trial = {"running": "B", "default": "A", "trial": True, "pending": "clear"}
            expected = TOOL.with_name("grub.cfg.in").read_bytes()
            write = slot.durable_write
            def interrupted(path, data):
                if path == paths[1]:
                    raise OSError("interrupted")
                write(path, data)
            with patch.object(slot, "boot_status", return_value=trial):
                with patch.object(slot, "durable_write", side_effect=interrupted), self.assertRaises(OSError):
                    slot.run("confirm")
                self.assertEqual(paths[0].read_bytes(), expected)
                self.assertEqual(paths[1].read_bytes(), b"old installer menu")
                self.assertEqual(slot.read_env(state / "grubenv")["committed_slot"], "A")
                with patch.object(slot, "durable_write", wraps=write) as writes:
                    slot.run("confirm")
                    self.assertNotIn(paths[0], [c.args[0] for c in writes.call_args_list])
            self.assertEqual(paths[1].read_bytes(), expected)

    def test_second_update_and_torn_primary_keep_only_the_confirmed_slot(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(slot, "CARD", Path(directory)), \
             patch.object(slot, "refresh_efi"), patch.object(slot.subprocess, "run"):
            state = slot.CARD / slot.STATE_DIR
            primary, backup = state / "grubenv", state / "backup.env"
            slot.write_env(primary, committed_slot="A", trial_slot="")
            slot.write_env(backup, backup_record="CMXA")
            trial = {"running": "B", "default": "A", "trial": True, "pending": "clear"}
            with patch.object(slot, "boot_status", return_value=trial):
                slot.run("confirm")
            self.assertEqual(slot.read_env(backup)["backup_record"], "CMXB")
            # The second OTA will replace A. An interrupted previous confirm may
            # still have left its backup on A even though the primary committed B.
            slot.write_env(backup, backup_record="CMXA")
            stable = dict(trial, running="B", default="B", trial=False)
            with patch.object(slot, "boot_status", return_value=stable):
                slot.prepare_update()
                self.assertEqual(slot.read_env(backup)["backup_record"], "CMXB")
                slot.run("trial")
            self.assertEqual(slot.read_env(primary), {"committed_slot": "B", "trial_slot": "A"})
            primary.write_bytes(b"power cut during GRUB save_env")
            self.assertEqual(slot.read_env(backup)["backup_record"], "CMXB")

            # Losing power while repairing the primary must preserve the only
            # surviving copy of B. Retrying confirms A and converges both copies.
            with patch.object(slot, "boot_status", return_value=dict(trial, running="A", default="B")):
                with patch.object(slot, "write_env", side_effect=OSError("cut")) as writes, self.assertRaises(OSError):
                    slot.run("confirm")
                self.assertEqual(writes.call_args.args, (primary,))
                self.assertEqual(slot.read_env(backup)["backup_record"], "CMXB")
                slot.run("confirm")
            self.assertEqual(slot.read_env(primary)["committed_slot"], "A")
            self.assertEqual(slot.read_env(backup)["backup_record"], "CMXA")


class X86PerformanceTuning(unittest.TestCase):
    def test_x86_tune_script_and_bsp_wiring(self):
        board_dir = TOOL.parent
        tune = board_dir / "couchmix-x86-tune.sh"
        rootfs = board_dir / "rootfs"
        subprocess.run(["bash", "-n", str(board_dir / "bsp.sh")], check=True)
        subprocess.run(["/bin/sh", "-n", str(tune)], check=True)
        bsp = (board_dir / "bsp.sh").read_text()
        self.assertIn('install_rootfs_tree "$board_dir/rootfs"', bsp)
        self.assertIn("couchmix-x86-tune.service", bsp)
        sysctl = (rootfs / "etc/sysctl.d/60-couchmix-x86-perf.conf").read_text()
        self.assertIn("kernel.sched_autogroup_enabled = 0", sysctl)
        self.assertIn("vm.page-cluster = 0", sysctl)
        self.assertIn("vm.dirty_bytes = 134217728", sysctl)
        unit = (rootfs / "etc/systemd/system/couchmix-x86-tune.service").read_text()
        self.assertIn("ExecStart=/usr/local/libexec/couchmix-x86-tune", unit)
        udev = (rootfs / "etc/udev/rules.d/65-couchmix-x86-pm-qos.rules").read_text()
        self.assertIn('KERNEL=="cpu_dma_latency"', udev)
        self.assertIn('GROUP="video"', udev)
        self.assertIn('MODE="0660"', udev)
        # Boot script must stay scoped to memory/ZRAM (no unconditional CPU governor or C-state clamp).
        non_comments = "\n".join(
            ln for ln in tune.read_text().splitlines() if not ln.lstrip().startswith("#")
        )
        self.assertNotIn("scaling_governor", non_comments)
        self.assertNotIn("scaling_min_freq", non_comments)
        self.assertNotIn("cpuidle", non_comments)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            thp = root / "sys/kernel/mm/transparent_hugepage"
            thp.mkdir(parents=True)
            for name, initial in (("enabled", "madvise\n"), ("defrag", "madvise\n"), ("shmem_enabled", "never\n")):
                (thp / name).write_text(initial)

            proc = root / "proc"
            (proc / "sys/vm").mkdir(parents=True)
            (proc / "sys/vm/page-cluster").write_text("3\n")
            (proc / "swaps").write_text("Filename\tType\tSize\tUsed\tPriority\n")
            (proc / "meminfo").write_text("MemTotal:       14097408 kB\n")

            calls = root / "calls.log"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            # Mock modprobe to create sys/block/zram0 on demand, like zram.ko does.
            modprobe = bin_dir / "modprobe"
            modprobe.write_text(
                "#!/bin/sh\n"
                f'echo modprobe "$*" >> "{calls}"\n'
                f'mkdir -p "{root}/sys/block/zram0"\n'
                f'printf "[lz4] lz4hc zstd deflate\\n" > "{root}/sys/block/zram0/comp_algorithm"\n'
                f'printf "0\\n" > "{root}/sys/block/zram0/disksize"\n'
            )
            modprobe.chmod(0o755)
            for tool in ("mkswap", "swapon"):
                t = bin_dir / tool
                t.write_text(f'#!/bin/sh\necho {tool} "$*" >> "{calls}"\n')
                t.chmod(0o755)

            env = {
                "PATH": f"{bin_dir}:/usr/bin:/bin",
                "SYSFS_ROOT": str(root / "sys"),
                "PROC_ROOT": str(proc),
            }
            subprocess.run(["/bin/sh", str(tune)], env=env, check=True)

            self.assertEqual((thp / "enabled").read_text().strip(), "always")
            self.assertEqual((thp / "defrag").read_text().strip(), "defer+madvise")
            self.assertEqual((thp / "shmem_enabled").read_text().strip(), "within_size")
            zram = root / "sys/block/zram0"
            self.assertEqual((zram / "comp_algorithm").read_text().strip(), "lz4")
            self.assertEqual((zram / "disksize").read_text().strip(), str(4 * 1024 * 1024 * 1024))
            self.assertEqual((proc / "sys/vm/page-cluster").read_text().strip(), "0")
            self.assertEqual(calls.read_text().splitlines(), [
                "modprobe zram num_devices=1",
                "mkswap -q /dev/zram0",
                "swapon -p 100 /dev/zram0",
            ])

            # Active swap makes a second run idempotent (no second modprobe/mkswap/swapon).
            (proc / "swaps").write_text("Filename\tType\tSize\tUsed\tPriority\n/dev/zram0\tpartition\t4194300\t0\t100\n")
            subprocess.run(["/bin/sh", str(tune)], env=env, check=True)
            self.assertEqual(len(calls.read_text().splitlines()), 3)
