"""The standard Orange Pi 6 is a local ARM64 image with a dedicated boot disk."""
from pathlib import Path
import re
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]


class OrangePi6(unittest.TestCase):
    def test_default_cursor_is_one_transparent_pixel(self):
        install = runpy.run_path(str(REPO / "image/install-blank-cursor.py"))["install"]
        with tempfile.TemporaryDirectory() as tmp:
            icons = Path(tmp)
            install(icons)
            install(icons)  # Reinstall over existing aliases.
            self.assertEqual((icons / "default/index.theme").read_text(),
                             "[Icon Theme]\nInherits=couchmix-blank\n")
            theme = icons / "couchmix-blank/cursors"
            for name in ("default", "left_ptr", "grab", "grabbing", "text", "nw-resize"):
                self.assertEqual((theme / name).readlink(), Path("blank"))
            data = (theme / "default").read_bytes()
            self.assertEqual(struct.unpack_from("<4s6I", data), (b"Xcur", 16, 65536, 1, 0xfffd0002, 1, 28))
            self.assertEqual(struct.unpack("<10I", data[28:]), (36, 0xfffd0002, 1, 1, 1, 1, 0, 0, 0, 0))

    def test_audio_buffering_only_matches_sky1_hdmi_outputs(self):
        rule = (REPO / "image/boards/opi6/60-couchmix-opi6-hdmi.conf").read_text()
        pattern = re.search(r'node\.name\s*=\s*"~([^"]+)"', rule).group(1)
        for node in ("alsa_output.platform-CIXH6070_00.HiFi__HDMI4__sink",
                     "alsa_output.platform-CIXH6070_01.HiFi__HDMI1__sink"):
            self.assertRegex(node, pattern)
        for node in ("alsa_output.usb-audio.stereo", "alsa_output.platform-CIXH6070_00.HiFi__Headphones__sink",
                     "alsa_output.pci-0000_00_1f.3.HiFi__HDMI4__sink"):
            self.assertNotRegex(node, pattern)
        self.assertIn("api.alsa.period-size = 256", rule)
        self.assertIn("api.alsa.headroom = 512", rule)

    def test_performance_tuning_configs_and_script(self):
        board = REPO / "image/boards/opi6"
        perf = (board / "60-couchmix-opi6-perf.conf").read_text()
        self.assertIn("kernel.sched_energy_aware = 0", perf)
        self.assertIn("kernel.sched_autogroup_enabled = 0", perf)
        self.assertIn("vm.dirty_bytes = 67108864", perf)
        self.assertNotIn("tcp_congestion_control", perf)
        self.assertNotIn("default_qdisc", perf)

        rt = (board / "50-couchmix-rt.conf").read_text()
        self.assertIn("LimitRTPRIO=95", rt)
        self.assertIn("LimitNICE=-19", rt)
        self.assertIn("LimitMEMLOCK=67108864", rt)
        self.assertNotIn("infinity", rt)

        user_limits = (board / "50-couchmix-user-limits.conf").read_text()
        self.assertIn("DefaultLimitRTPRIO=0:0", user_limits)
        self.assertIn("DefaultLimitNICE=0:0", user_limits)
        self.assertIn("DefaultLimitMEMLOCK=8388608:8388608", user_limits)

        storage = (board / "65-couchmix-opi6-storage.rules").read_text()
        self.assertIn('SUBSYSTEMS=="usb"', storage)
        self.assertIn('ATTR{queue/rotational}="0"', storage)
        self.assertIn('ATTR{queue/scheduler}="none"', storage)

        tune = board / "couchmix-opi6-tune.sh"
        subprocess.run(["/bin/sh", "-n", str(tune)], check=True)
        tune_text = tune.read_text()
        tune_code = "\n".join(ln for ln in tune_text.splitlines() if not ln.lstrip().startswith("#"))
        self.assertIn("hugepages-64kB/enabled", tune_code)
        self.assertIn("zram0", tune_code)
        self.assertIn("scaling_governor", tune_code)
        self.assertIn("CIXH5000:00/power/control", tune_code)
        self.assertIn("smp_affinity_list", tune_code)
        self.assertNotIn("scaling_min_freq", tune_code)
        self.assertNotIn("power_allocator", tune_code)
        self.assertNotIn("sched_energy_aware", tune_code)

        svc = (board / "couchmix-opi6-tune.service").read_text()
        self.assertIn("ExecStart=/usr/local/libexec/couchmix-opi6-tune", svc)
        self.assertIn("WantedBy=multi-user.target", svc)

        stage_sh = board / "couchmix-opi6-stage.sh"
        subprocess.run(["/bin/sh", "-n", str(stage_sh)], check=True)
        subprocess.run(["/bin/sh", "-n", str(board / "couchmix-opi6-initramfs-hook")], check=True)
        subprocess.run(["/bin/sh", "-n", str(board / "couchmix-opi6-display.sh")], check=True)
        subprocess.run(["bash", "-n", str(board / "build-kernel.sh")], check=True)

        stage_svc = (board / "couchmix-opi6-stage.service").read_text()
        self.assertIn("ExecStart=/usr/local/libexec/couchmix-opi6-stage", stage_svc)
        self.assertIn("Before=getty@tty1.service NetworkManager.service bluetooth.service couchmix-opi6-tune.service", stage_svc)

        modprobe_cfg = (board / "couchmix-opi6.conf").read_text()
        for mod in ("cix_virtual", "linlon_dp", "trilin_dpsub", "panthor"):
            self.assertIn(f"blacklist {mod}", modprobe_cfg)

        self.assertLess("couchmix-opi6-display.sh", "couchmix-session.sh")

        # Exercise couchmix-opi6-tune.sh against a mocked sysfs/proc tree.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            thp = root / "sys/kernel/mm/transparent_hugepage"
            for rel in (
                "enabled", "defrag", "shmem_enabled",
                "hugepages-64kB/enabled", "hugepages-128kB/enabled",
                "hugepages-256kB/enabled", "hugepages-512kB/enabled",
                "hugepages-2048kB/enabled",
            ):
                p = thp / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("madvise\n")
            zram = root / "sys/block/zram0"
            zram.mkdir(parents=True)
            (zram / "comp_algorithm").write_text("lzo [lz4]\n")
            (zram / "disksize").write_text("0\n")
            for pol in ("policy0", "policy2", "policy6"):
                p = root / "sys/devices/system/cpu/cpufreq" / pol
                p.mkdir(parents=True)
                (p / "scaling_governor").write_text("schedutil\n")
            for cpu in ("cpu0", "cpu6"):
                for st in ("state0", "state1", "state2"):
                    p = root / "sys/devices/system/cpu" / cpu / "cpuidle" / st
                    p.mkdir(parents=True)
                    (p / "disable").write_text("0\n")
            gpu_pm = root / "sys/bus/platform/devices/CIXH5000:00/power"
            gpu_pm.mkdir(parents=True)
            (gpu_pm / "control").write_text("auto\n")
            gpu_df = root / "sys/class/devfreq/CIXH5000:00"
            gpu_df.mkdir(parents=True)
            (gpu_df / "available_governors").write_text("simple_ondemand\n")
            (gpu_df / "available_frequencies").write_text(
                "72000000 216000000 350000000 600000000 800000000 1000000000\n"
            )
            (gpu_df / "governor").write_text("simple_ondemand\n")
            (gpu_df / "max_freq").write_text("1000000000\n")
            (gpu_df / "min_freq").write_text("72000000\n")
            proc = root / "proc"
            proc.mkdir()
            (proc / "swaps").write_text("Filename\tType\tSize\tUsed\tPriority\n")
            (proc / "meminfo").write_text("MemTotal:       16384000 kB\n")
            (proc / "interrupts").write_text("\n".join([
                "           CPU0       CPU1",
                " 79:     574490          0    GICv3 356 Level     CIXH5010:04",
                " 80:    5080615          0    GICv3 269 Level     panthor-job",
                " 82:     171401          0    GICv3 271 Level     panthor-gpu",
                "115:      86844          0    PDCv1 278 Level     CIXH2031:08, xhci-hcd:usb3",
                "117:     100623          0    PDCv1 281 Level     CIXH2031:09, xhci-hcd:usb4",
            ]) + "\n")
            for irq in ("79", "80", "82", "115", "117"):
                p = proc / "irq" / irq
                p.mkdir(parents=True)
                (p / "smp_affinity_list").write_text("0-11\n")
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
            subprocess.run(["/bin/sh", str(tune)], env=env, check=True)
            self.assertEqual((thp / "enabled").read_text().strip(), "always")
            self.assertEqual((thp / "defrag").read_text().strip(), "defer+madvise")
            self.assertEqual((thp / "shmem_enabled").read_text().strip(), "within_size")
            self.assertEqual((thp / "hugepages-64kB/enabled").read_text().strip(), "always")
            self.assertEqual((thp / "hugepages-512kB/enabled").read_text().strip(), "madvise")
            self.assertEqual((thp / "hugepages-2048kB/enabled").read_text().strip(), "inherit")
            self.assertEqual((zram / "comp_algorithm").read_text().strip(), "lz4")
            self.assertEqual((zram / "disksize").read_text().strip(), str(4 * 1024 * 1024 * 1024))
            self.assertEqual(calls.read_text().splitlines(), [
                "mkswap -q /dev/zram0",
                "swapon -p 100 /dev/zram0",
            ])
            for pol in ("policy0", "policy2", "policy6"):
                self.assertEqual(
                    (root / "sys/devices/system/cpu/cpufreq" / pol / "scaling_governor").read_text().strip(),
                    "performance",
                )
            for cpu in ("cpu0", "cpu6"):
                self.assertEqual((root / "sys/devices/system/cpu" / cpu / "cpuidle/state0/disable").read_text().strip(), "0")
                self.assertEqual((root / "sys/devices/system/cpu" / cpu / "cpuidle/state1/disable").read_text().strip(), "1")
                self.assertEqual((root / "sys/devices/system/cpu" / cpu / "cpuidle/state2/disable").read_text().strip(), "1")
            self.assertEqual((gpu_pm / "control").read_text().strip(), "on")
            self.assertEqual((gpu_df / "governor").read_text().strip(), "simple_ondemand")
            self.assertEqual((gpu_df / "min_freq").read_text().strip(), "600000000")
            self.assertEqual((proc / "irq/79/smp_affinity_list").read_text().strip(), "7")
            self.assertEqual((proc / "irq/80/smp_affinity_list").read_text().strip(), "6")
            self.assertEqual((proc / "irq/82/smp_affinity_list").read_text().strip(), "6")
            self.assertEqual((proc / "irq/115/smp_affinity_list").read_text().strip(), "2")
            self.assertEqual((proc / "irq/117/smp_affinity_list").read_text().strip(), "2")

            # Keep simple_ondemand DVFS even if a future kernel builds the performance governor,
            # and skip clamping min_freq if the expected 600 MHz OPP is absent.
            (gpu_df / "available_governors").write_text("simple_ondemand performance\n")
            (gpu_df / "available_frequencies").write_text("72000000 1000000000\n")
            (gpu_df / "min_freq").write_text("72000000\n")
            subprocess.run(["/bin/sh", str(tune)], env=env, check=True)
            self.assertEqual((gpu_df / "governor").read_text().strip(), "simple_ondemand")
            self.assertEqual((gpu_df / "min_freq").read_text().strip(), "72000000")

    def test_stage_service_probes_sky1_display_gpu_and_radio_and_noops_elsewhere(self):
        stage_sh = REPO / "image/boards/opi6/couchmix-opi6-stage.sh"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            calls = root / "calls.log"
            (bin_dir / "modprobe").write_text(f'#!/bin/sh\necho "modprobe $*" >> "{calls}"\n')
            (bin_dir / "modprobe").chmod(0o755)
            (bin_dir / "sleep").write_text(f'#!/bin/sh\necho "sleep $*" >> "{calls}"\n')
            (bin_dir / "sleep").chmod(0o755)

            # Non-Sky1 (container / QEMU): no-op cleanly with zero calls.
            sys_empty = root / "sys-empty"
            proc_empty = root / "proc-empty"
            run_empty = root / "run-empty"
            for d in (sys_empty, proc_empty, run_empty):
                d.mkdir()
            base_env = {
                "PATH": f"{bin_dir}:/usr/bin:/bin",
                "MODPROBE": str(bin_dir / "modprobe"),
                "SLEEP": str(bin_dir / "sleep"),
            }
            subprocess.run(["/bin/sh", str(stage_sh)], env={
                **base_env, "SYSFS_ROOT": str(sys_empty), "PROC_ROOT": str(proc_empty), "RUN_ROOT": str(run_empty),
            }, check=True)
            self.assertFalse(calls.exists())
            self.assertFalse((run_empty / "systemd").exists())

            # Sky1 hardware with Panthor and deferred radio slot.
            sys_hw = root / "sys-hw"
            proc_hw = root / "proc-hw"
            run_hw = root / "run-hw"
            for rel in (
                "bus/platform/devices/CIXH5010:04",
                "bus/platform/devices/CIXH5000:00",
                "bus/platform/devices/sky1-pcie.2.auto",
                "bus/platform/devices/sky1-pcie.4.auto",
                "class/drm/renderD128/device",
            ):
                (sys_hw / rel).mkdir(parents=True)
            (sys_hw / "class/drm/renderD128/device/driver").symlink_to("/sys/bus/platform/drivers/panthor")
            (sys_hw / "bus/platform/devices/sky1-pcie.2.auto/driver_override").write_text("sky1-port-pending\n")
            (sys_hw / "bus/platform/devices/sky1-pcie.4.auto/driver_override").write_text("sky1-radio-pending\n")
            (sys_hw / "bus/platform/drivers_probe").write_text("")
            proc_hw.mkdir()
            (proc_hw / "uptime").write_text("12.50 20.00\n")
            run_hw.mkdir()
            subprocess.run(["/bin/sh", str(stage_sh)], env={
                **base_env, "SYSFS_ROOT": str(sys_hw), "PROC_ROOT": str(proc_hw), "RUN_ROOT": str(run_hw),
            }, check=True)
            self.assertEqual(calls.read_text().splitlines(), [
                "modprobe linlon_dp",
                "sleep 1",
                "modprobe trilin_dpsub",
                "sleep 1",
                "modprobe panthor",
                "modprobe btusb",
                "modprobe iwlwifi",
            ])
            self.assertEqual((sys_hw / "bus/platform/devices/sky1-pcie.4.auto/driver_override").read_text().strip(),
                             "sky1-pcie-cix")
            self.assertEqual((sys_hw / "bus/platform/devices/sky1-pcie.2.auto/driver_override").read_text().strip(),
                             "sky1-port-pending")
            self.assertEqual((sys_hw / "bus/platform/drivers_probe").read_text().strip(), "sky1-pcie.4.auto")
            self.assertFalse((run_hw / "systemd/user/couchmix-launcher.service.d/cmx-raster.conf").exists())

            # Sky1 hardware without Panthor render node falls back to software Qt.
            (sys_hw / "class/drm/renderD128/device/driver").unlink()
            (sys_hw / "bus/platform/devices/sky1-pcie.4.auto/driver_override").write_text("sky1-pcie-cix\n")
            calls.unlink()
            subprocess.run(["/bin/sh", str(stage_sh)], env={
                **base_env, "SYSFS_ROOT": str(sys_hw), "PROC_ROOT": str(proc_hw), "RUN_ROOT": str(run_hw),
            }, check=True)
            fallback = (run_hw / "systemd/user/couchmix-launcher.service.d/cmx-raster.conf").read_text()
            self.assertIn("QT_QUICK_BACKEND=software", fallback)
            self.assertIn("LIBGL_ALWAYS_SOFTWARE=1", fallback)

    def test_session_uses_the_card_with_the_tv_and_panthor_when_present(self):
        # Each Linlon controller has a separate DRM device. Reproduce the
        # five controllers observed on BIOS 0.8, then vary probe order,
        # checking both software fallback and hardware Panthor render selection.
        profile = REPO / "image/boards/opi6/couchmix-opi6-display.sh"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, body in (
                ("id", "echo couchmix"),
                ("tty", "echo /dev/tty1"),
            ):
                tool = root / name
                tool.write_text("#!/bin/sh\n" + body + "\n")
                tool.chmod(0o755)
            probe = '\necho "${WLR_RENDERER:-auto} ${LIBGL_ALWAYS_SOFTWARE:-0} ${WLR_DRM_DEVICES:-auto} ${WLR_RENDER_DRM_DEVICE:-none}"\n'
            script = profile.read_text().replace("/sys/class/drm/", '"$HOME"/').replace("/dev/dri/", '"$HOME"/') + probe
            for n in range(5):
                (root / f"card{n}").symlink_to("/dev/null")
            outputs = ["card0-DP-1", "card1-DP-2", "card2-eDP-1", "card3-DP-3", "card4-DP-4"]
            for output in [*outputs, "card0-Writeback-1", "card5-DP-5"]:
                (root / output).mkdir()
                (root / output / "status").write_text("connected\n")
            env = {"PATH": f"{tmp}:/usr/bin:/bin", "HOME": tmp}
            for active, expected in [("card4-DP-4", "card4"), ("card1-DP-2", "card1"), (None, None)]:
                with self.subTest(mode="software", output=active):
                    for output in outputs:
                        status = "connected" if output == active else "disconnected"
                        (root / output / "status").write_text(status + "\n")
                    out = subprocess.check_output(["/bin/sh", "-ec", script], env=env, text=True).strip()
                    device = root / expected if expected else "auto"
                    self.assertEqual(out, f"pixman 1 {device} none")

            # Add a Panthor render node and verify hardware compositing is selected.
            rnode = root / "renderD128"
            (rnode / "device").mkdir(parents=True)
            (rnode / "device/driver").symlink_to("/sys/bus/platform/drivers/panthor")
            devdir = root / "dri"
            devdir.mkdir()
            for n in range(5):
                (devdir / f"card{n}").symlink_to("/dev/null")
            (devdir / "renderD128").symlink_to("/dev/null")
            hw_script = profile.read_text().replace("/sys/class/drm/", '"$HOME"/').replace("/dev/dri/", '"$HOME"/dri/') + probe
            for output in outputs:
                (root / output / "status").write_text("connected\n" if output == "card4-DP-4" else "disconnected\n")
            out = subprocess.check_output(["/bin/sh", "-ec", hw_script], env=env, text=True).strip()
            self.assertEqual(out, f"auto 0 {devdir / 'card4'} {devdir / 'renderD128'}")

    def test_manual_build_only_and_self_built_kernel_pinned_from_mirror(self):
        with patch.object(sys, "path", [str(REPO / "image"), *sys.path]):
            import apt_policy
            import board_matrix
            import publish

        self.assertIn("opi6", publish.BOARDS)
        self.assertNotIn("opi6", publish.PUBLIC_BOARDS)
        self.assertEqual(board_matrix.matrix(REPO, "opi6")["include"],
                         [{"board": "opi6", "arch": "arm64", "runner": "ubuntu-24.04-arm"}])
        with self.assertRaisesRegex(ValueError, "unavailable"):
            board_matrix.matrix(REPO, "opi6", release=True)
        meta = board_matrix.profiles(REPO)["opi6"]
        self.assertTrue(meta["BSP_MIRROR"].startswith("https://github.com/couchmix/flash-tools/releases/download/bsp-sky1-"))
        vendor, host, locked, pins = apt_policy.vendor_pins(REPO, "opi6")
        self.assertEqual((vendor, host), ("couchmix", ""))
        kernel, = locked
        self.assertEqual(kernel["package"], "linux-image-7.0.14-couchmix-opi6")
        self.assertEqual(kernel["arch"], "arm64")
        self.assertEqual(pins, {kernel["package"]: kernel["version"]})
        self.assertTrue(kernel["upstream"].startswith(meta["BSP_MIRROR"] + "/"))

    @unittest.skipUnless(shutil.which("sfdisk"), "requires sfdisk")
    def test_firstboot_only_grows_data_on_a_standalone_esp_disk(self):
        with patch.object(sys, "path", [str(REPO / "system/couchmix_system"), *sys.path]):
            firstboot = runpy.run_path(str(REPO / "image/firstboot/couchmix-firstboot"))
        pack = runpy.run_path(str(REPO / "image/families/arm64-uefi/pack.py"))
        labels = firstboot["layout"](["BOARD=opi6", "LAYOUT=ab"])
        self.assertEqual(labels, ["COUCHMIX", "ROOT_A", "ROOT_B", "DATA"])
        with tempfile.TemporaryDirectory() as tmp:
            disk = Path(tmp) / "sd.img"
            create = pack["create_gpt"]
            layout = pack["LAYOUT"]
            create(disk, layout, 2048)
            with self.assertRaisesRegex(ValueError, "partition layout"):
                firstboot["grow_table"](disk, labels, esp=True)
            create(disk, (("unrelated", 1024**2), *layout), 2048, card_type=pack["ESP_TYPE"])
            with self.assertRaisesRegex(ValueError, "partition layout"):
                firstboot["grow_table"](disk, labels, esp=True)
            before = list(create(disk, layout, 2048, card_type=pack["ESP_TYPE"]).values())
            with disk.open("r+b") as out:
                out.truncate(disk.stat().st_size + 64 * 1024**2)
            firstboot["grow_table"](disk, labels, esp=True)
            after = firstboot["partition_table"](disk, labels, esp=True)["partitions"]
            self.assertGreater(after[-1]["size"], before[-1]["size"])
            self.assertEqual(after, [*before[:-1], {**before[-1], "size": after[-1]["size"]}])
