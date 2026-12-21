"""The hardware gate, CPU-renderer filtering and the profile exposed to games."""

import ctypes
from pathlib import Path
import struct
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from runner import graphics_probe as gpu, hardware, jail, manifest


class Evaluation(unittest.TestCase):
    profile = {
        "graphics": {"gles": "3.10", "gl": "4.5"},
        "memory_max_mb": 1024,
        "gpu_tier": 2,
        "cpu_tier": 2,
    }

    def test_numeric_versions_and_alternatives(self):
        for requirement in ({"gles": "3.2", "vulkan": "1.3"}, {"gl": "04.05"}, {"webgpu": "1.0", "gl": "3.1"}):
            result = hardware.evaluate({"graphics": requirement}, self.profile)
            self.assertEqual(result, {"status": "compatible", "reason": None, "detail": None, "warnings": []})
        for requirement in ({"gles": "3.11", "vulkan": "1.2"}, {"webgpu": "1.0"}, {"gles": "5" * 5000 + ".0"}):
            res = hardware.evaluate({"graphics": requirement}, self.profile)
            self.assertEqual((res["status"], res["reason"]), ("incompatible", "hardware_graphics"))

    def test_unknown_after_probe_error_differs_from_known_gpu_absence(self):
        req = {"graphics": {"gles": "2.0"}}
        self.assertEqual(hardware.evaluate(req, {**self.profile, "graphics": {}})["reason"], "hardware_graphics")
        self.assertEqual(hardware.evaluate(req, {**self.profile, "graphics": None})["status"], "compatible")
        result = hardware.evaluate({**req, "memory_mb": 1025}, {**self.profile, "graphics": None})
        self.assertEqual((result["status"], result["reason"]), ("incompatible", "hardware_memory"))
        self.assertIn("1,024 MiB", result["detail"])

    def test_memory_unknown_and_tier_states(self):
        self.assertEqual(hardware.evaluate({"memory_mb": 1024}, self.profile)["status"], "compatible")
        for minimum in ({"memory_total_mb": 511}, {"memory_max_mb": 0}):
            res = hardware.evaluate(None, {**self.profile, **minimum})
            self.assertEqual((res["status"], res["reason"]), ("incompatible", "hardware_memory"))

        # Unknown only when hardware is omitted or empty {}.
        for empty in (None, {}):
            res = hardware.evaluate(empty, self.profile)
            self.assertEqual(res["status"], "unknown")
            self.assertEqual(res["warnings"], [])

        # GPU-only below_min, CPU-only below_min, both below_min.
        gpu_low = hardware.evaluate({"gpu_tier": {"min": 3}}, self.profile)
        self.assertEqual(gpu_low["status"], "below_min")
        self.assertIn("graphics chip", gpu_low["warnings"][0])

        cpu_low = hardware.evaluate({"cpu_tier": {"min": 3}}, self.profile)
        self.assertEqual(cpu_low["status"], "below_min")
        self.assertIn("processor", cpu_low["warnings"][0])

        both_low = hardware.evaluate({"gpu_tier": {"min": 3}, "cpu_tier": {"min": 3}}, self.profile)
        self.assertEqual(both_low["status"], "below_min")
        self.assertIn("graphics chip and processor", both_low["warnings"][0])

        # below_best (meets min, below best) vs compatible.
        scaled = hardware.evaluate({"gpu_tier": {"min": 1, "best": 3}}, self.profile)
        self.assertEqual(scaled["status"], "below_best")
        self.assertIn("reduced settings", scaled["warnings"][0])

        ok = hardware.evaluate({"gpu_tier": {"min": 1, "best": 2}, "cpu_tier": {"min": 2}}, self.profile)
        self.assertEqual(ok["status"], "compatible")
        self.assertEqual(ok["warnings"], [])

        # Uncalibrated console (None tiers) abstains from tier warnings rather than failing.
        uncal = hardware.evaluate({"gpu_tier": {"min": 3}}, {**self.profile, "gpu_tier": None, "cpu_tier": None})
        self.assertEqual(uncal["status"], "compatible")


class GraphicsProbe(unittest.TestCase):
    def test_egl_renderer_identification(self):
        egl = mock.Mock()
        def choose(display, attrs, config, size, count):
            count._obj.value = 1
            return True
        egl.choose.side_effect = choose
        for name, software in (("llvmpipe", True), ("softpipe", True), ("swrast", True),
                               ("SwiftShader", True), ("zink (Mesa V3D)", False)):
            with self.subTest(name=name):
                get_string = {0x1F01: name.encode(), 0x1F02: b"OpenGL ES 3.2 Mesa"}.get
                with mock.patch.object(gpu, "_bind", side_effect=[get_string, mock.Mock()]):
                    d = gpu.EGL.context(egl, 1, 4, gpu.attrs(), None, "gles", False)
                self.assertEqual((d.version, d.software), ("3.2", software))

    def test_surfaceless_context_on_window_only_wayland_config(self):
        egl = mock.Mock()

        def choose(display, attrs, config, size, count):
            # Only window-capable configs exist on this display.
            count._obj.value = int(attrs[1] == 0)
            return True

        egl.choose.side_effect = choose
        renderer = gpu.Device("gles", "3.1", "Mali", False)
        with mock.patch.object(gpu, "gl_device", return_value=renderer):
            self.assertEqual(gpu.EGL.context(egl, 1, 4, gpu.attrs(), None, "gles", False), renderer)
        egl.pbuffer.assert_not_called()
        egl.destroy.assert_called_once()

    def test_selects_pbuffer_config_when_surfaceless_binding_fails(self):
        egl = mock.Mock()
        chosen = []

        def choose(display, attrs, config, size, count):
            chosen.append(attrs[1])
            config._obj.value = 11 if attrs[1] == 0 else 22
            count._obj.value = 1
            return True

        egl.choose.side_effect = choose
        egl.create.side_effect = lambda display, config, *unused: config.value
        egl.pbuffer.side_effect = lambda display, config, attrs: 88 if config.value == 22 else None
        egl.current.side_effect = lambda display, draw, read, ctx: ctx is None or (draw, read, ctx) == (88, 88, 22)
        renderer = gpu.Device("gles", "3.1", "Mali", False)
        with mock.patch.object(gpu, "gl_device", return_value=renderer):
            self.assertEqual(gpu.EGL.context(egl, 1, 4, gpu.attrs(), None, "gles", False), renderer)
        self.assertEqual(chosen, [0, 1])
        self.assertEqual(egl.destroy.call_args_list, [mock.call(1, 11), mock.call(1, 22)])
        egl.destroy_surface.assert_called_once_with(1, 88)

    def test_display_failures_are_indeterminate_if_hardware_was_available(self):
        sw = gpu.Device("gles", "3.2", "llvmpipe", True)
        with mock.patch.object(gpu, "_library", return_value=True), mock.patch.object(gpu, "EGL") as factory:
            egl = factory.return_value
            egl.displays.return_value = [(1, False, "surfaceless"), (2, True, "device")]
            egl.init.side_effect = lambda display, *unused: display == 2
            egl.context.return_value = sw
            with mock.patch.object(gpu.glob, "glob", return_value=["/dev/dri/renderD128"]):
                with self.assertRaises(gpu.EGLFailure):
                    list(gpu.egl_devices())
                with mock.patch.object(gpu, "vulkan_devices", return_value=[]):
                    self.assertEqual(gpu.detect(allow_software=True), {"gles": sw})
                # A failed fallback to X on a headless system is expected.
                egl.displays.return_value = [(1, False, "default"), (2, True, "device")]
                self.assertTrue(all(d.software for d in gpu.egl_devices()))
            with mock.patch.object(gpu.glob, "glob", return_value=[]):
                egl.displays.return_value = [(1, False, "device"), (2, True, "device")]
                with self.assertRaises(gpu.EGLFailure):
                    list(gpu.egl_devices())
                egl.displays.return_value = [(1, False, "device"), (2, False, "surfaceless")]
                egl.context.return_value = gpu.Device("gles", "3.2", "Mali", False)
                self.assertTrue(any(not d.software for d in gpu.egl_devices()))

    def test_vulkan_cpu_device_and_version(self):
        def enumerate_devices(instance, count, devices):
            count._obj.value = 1
            if devices is not None:
                devices[0] = 42
            return 0
        def properties(device, buf):
            struct.pack_into("=5I", buf, 0, (1 << 22) | (3 << 12) | 287, 0, 0, 0, 4)
            ctypes.memmove(ctypes.addressof(buf) + 20, b"lavapipe", 8)
        destroy = mock.Mock()
        with mock.patch.object(gpu, "_library", return_value=True), \
             mock.patch.object(gpu, "_vulkan_submit_check", return_value=None) as submit, \
             mock.patch.object(gpu, "_bind", side_effect=[mock.Mock(return_value=0), enumerate_devices, properties, destroy]):
            self.assertEqual(list(gpu.vulkan_devices()), [gpu.Device("vulkan", "1.3", "lavapipe", True)])
        submit.assert_called_once()
        destroy.assert_called_once()

    def test_vulkan_submit_failure_excludes_device_and_reports_error(self):
        def qfp(phys, count, props):
            count._obj.value = 1
            if props is not None:
                props[0].queueFlags = 0x3
                props[0].queueCount = 1

        def create_device(phys, info, alloc, dev):
            dev._obj.value = 101
            return 0

        def create_pool(dev, info, alloc, pool):
            pool._obj.value = 202
            return 0

        def create_fence(dev, info, alloc, fence):
            fence._obj.value = 303
            return 0

        destroy_fence = mock.Mock()
        destroy_pool = mock.Mock()
        destroy_dev = mock.Mock()
        binds = [
            qfp, create_device, destroy_dev, mock.Mock(),
            create_pool, destroy_pool, mock.Mock(return_value=0),
            mock.Mock(return_value=0), mock.Mock(return_value=0),
            create_fence, destroy_fence,
            mock.Mock(return_value=-4),  # VK_ERROR_DEVICE_LOST
            mock.Mock(return_value=0),
        ]
        with mock.patch.object(gpu, "_bind", side_effect=binds):
            err = gpu._vulkan_submit_check(object(), 42)
        self.assertEqual(err, "vkQueueSubmit returned VK_ERROR_DEVICE_LOST (-4)")
        self.assertEqual(destroy_fence.call_args.args[0].value, 101)
        self.assertEqual(destroy_fence.call_args.args[1:], (303, None))
        self.assertEqual(destroy_pool.call_args.args[0].value, 101)
        self.assertEqual(destroy_pool.call_args.args[1:], (202, None))
        self.assertEqual(destroy_dev.call_args.args[0].value, 101)
        self.assertEqual(destroy_dev.call_args.args[1:], (None,))

        egl = gpu.Device("gles", "3.2", "FD740", False, 16384)
        broken_vk = gpu.Device("vulkan", "1.4", "Turnip Adreno (TM) 740", False, submit_error=err)
        with mock.patch.object(gpu, "egl_devices", return_value=[egl]), \
             mock.patch.object(gpu, "vulkan_devices", return_value=[broken_vk]):
            prof = hardware.probe(False, 3000)
        self.assertEqual(prof["graphics"], {"gles": "3.2"})
        self.assertEqual(prof["preferred_graphics"], "gles")
        self.assertIsNone(prof["details"]["vulkan_device"])
        self.assertEqual(prof["details"]["vulkan_error"],
                         "Turnip Adreno (TM) 740: vkQueueSubmit returned VK_ERROR_DEVICE_LOST (-4)")

    def test_profile_filters_software(self):
        egl = gpu.Device("gles", "3.2", "llvmpipe", True, 16384)
        vk = gpu.Device("vulkan", "1.4", "lavapipe", True)
        with mock.patch.object(gpu, "egl_devices", return_value=[egl]), mock.patch.object(
                gpu, "vulkan_devices", return_value=[vk]):
            self.assertEqual(hardware.probe(False, 3000)["graphics"], {})
            sim = hardware.probe(True, 3000)
        self.assertEqual(sim["graphics"], {"gles": "3.2", "vulkan": "1.4"})
        self.assertTrue(sim["software_gpu"])
        self.assertEqual((sim["preferred_graphics"], sim["gpu_tier"], sim["cpu_tier"], sim["bench_needed"]),
                         ("gles", 1, 1, False))

    def test_anchor_classification_and_1t_floor(self):
        # Reference boards: Pi 5 (1,1), OPi 5B (2,1), OPi 6 (3,2), UM780L 780M (4,3).
        for label, gpu_s, c1, c4, want in (
            ("pi5-est", 220.0, 1750.0, 7000.0, (1, 1)),
            ("opi5b", 682.5, 1835.6, 7333.5, (2, 1)),
            ("opi6", 1716.8, 3257.5, 12782.0, (3, 2)),
            ("um780l", 8312.2, 5056.5, 19924.8, (4, 3)),
            # All-E-core CPU with high 4T but low 1T stays capped by its 1T floor.
            ("all-e-core", 1500.0, 1900.0, 18500.0, (3, 1)),
        ):
            with self.subTest(label=label):
                got = hardware.classify_bench({
                    "gpu": {"best_mpix_s": gpu_s},
                    "cpu_1t": {"best_chunks_s": c1},
                    "cpu_4t": {"best_chunks_s": c4},
                })
                self.assertEqual(got, want)

    def test_hardware_only_fingerprint_and_cache_invalidation(self):
        import json as _json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Simulate multi-node RK3588: renderD128=rockchip-drm, renderD129=RKNPU, renderD130=panthor.
            for name, drv, modalias in (
                ("renderD128", "rockchip-drm", "of:Ndisplay"),
                ("renderD129", "RKNPU", "of:Nnpu"),
                ("renderD130", "panthor", "of:Ngpu-panthorT(null)Crockchip,rk3588-mali"),
            ):
                dev_dir = root / "sys/devices/platform" / name
                dev_dir.mkdir(parents=True)
                (dev_dir / "driver").symlink_to(f"/sys/bus/platform/drivers/{drv}")
                (dev_dir / "modalias").write_text(modalias + "\n")
                drm_node = root / "sys/class/drm" / name
                drm_node.mkdir(parents=True)
                (drm_node / "device").symlink_to(dev_dir)
                dev_file = root / "dev/dri" / name
                dev_file.parent.mkdir(parents=True, exist_ok=True)
                dev_file.touch()

            cpuinfo = root / "cpuinfo"
            cpuinfo.write_text("CPU implementer\t: 0x41\nCPU part\t: 0xd0b\n\nCPU implementer\t: 0x41\nCPU part\t: 0xd05\n")
            meminfo = root / "meminfo"
            meminfo.write_text("MemTotal:        8119260 kB\n")
            device = {"board": "opi5b", "family": "rk3588", "arch": "arm64"}
            cache = root / "home/meta/hardware-bench.json"

            # Check multi-node filter skips rockchip-drm and RKNPU.
            gpus = hardware.gpu_hardware_ids(sys_root=root / "sys", dev_root=root / "dev", device=device)
            self.assertEqual(len(gpus), 1)
            self.assertEqual(gpus[0]["driver"], "panthor")

            # First probe misses cache -> bench_needed=True.
            egl = gpu.Device("gles", "3.1", "Mali-G610 MC4 (Panfrost) Mesa 26.1.6", False, 16384)
            with mock.patch.object(gpu, "egl_devices", return_value=[egl]), \
                 mock.patch.object(gpu, "vulkan_devices", return_value=[]):
                p1 = hardware.probe(
                    False, 3000, cache_path=cache, sys_root=root / "sys", dev_root=root / "dev",
                    cpuinfo=cpuinfo, meminfo=meminfo, device=device,
                )
            self.assertTrue(p1["bench_needed"])
            self.assertIsNone(p1["gpu_tier"])
            self.assertIsNone(p1["cpu_tier"])

            # Fake benchmark writes cache atomically.
            fake_out = _json.dumps({
                "bench_version": 1, "online_cpus": 8, "stable": True, "unstable_reasons": [],
                "gpu": {"software": False, "drm_render_node": "/dev/dri/renderD130", "best_mpix_s": 682.5},
                "cpu_1t": {"best_chunks_s": 1835.6},
                "cpu_4t": {"best_chunks_s": 7333.5},
            })
            fake_proc = mock.Mock(returncode=0, stdout=fake_out, stderr="")
            with mock.patch("os.cpu_count", return_value=8):
                # Ensure online_cpus matches between probe and bench.
                bench_res = hardware.benchmark(
                    bench_bin="/bin/true", cache_path=cache, sys_root=root / "sys", dev_root=root / "dev",
                    cpuinfo=cpuinfo, meminfo=meminfo, device=device,
                    run=mock.Mock(return_value=fake_proc),
                    throttle_reader=lambda: {"vc_now": [], "vc_since_boot": [], "thermal_count": 0},
                )
                self.assertTrue(bench_res["ok"] and bench_res["saved"])
                self.assertEqual((bench_res["gpu_tier"], bench_res["cpu_tier"]), (2, 1))

                # Changing GL_RENDERER (Mesa/LLVM/kernel update) MUST hit cache.
                egl_new_mesa = gpu.Device("gles", "3.2", "Mali-G610 MC4 (Mesa 27.0.0, 7.5.0)", False, 16384)
                with mock.patch.object(gpu, "egl_devices", return_value=[egl_new_mesa]), \
                     mock.patch.object(gpu, "vulkan_devices", return_value=[]):
                    p2 = hardware.probe(
                        False, 3000, cache_path=cache, sys_root=root / "sys", dev_root=root / "dev",
                        cpuinfo=cpuinfo, meminfo=meminfo, device=device,
                    )
                self.assertFalse(p2["bench_needed"])
                self.assertEqual((p2["gpu_tier"], p2["cpu_tier"]), (2, 1))

                # Changing MemTotal significantly invalidates cache.
                meminfo.write_text("MemTotal:       16384000 kB\n")
                with mock.patch.object(gpu, "egl_devices", return_value=[egl_new_mesa]), \
                     mock.patch.object(gpu, "vulkan_devices", return_value=[]):
                    p3 = hardware.probe(
                        False, 3000, cache_path=cache, sys_root=root / "sys", dev_root=root / "dev",
                        cpuinfo=cpuinfo, meminfo=meminfo, device=device,
                    )
                self.assertTrue(p3["bench_needed"])
                self.assertIsNone(p3["gpu_tier"])

    def test_throttle_guard_holds_cache_unless_accepted(self):
        import json as _json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "meta/hardware-bench.json"
            fake_out = _json.dumps({
                "bench_version": 1, "online_cpus": 4, "stable": True, "unstable_reasons": [],
                "gpu": {"software": False, "drm_render_node": "/dev/dri/renderD128", "best_mpix_s": 250.0},
                "cpu_1t": {"best_chunks_s": 1800.0},
                "cpu_4t": {"best_chunks_s": 7100.0},
            })
            fake_proc = mock.Mock(returncode=0, stdout=fake_out, stderr="")
            snaps = iter([
                {"vc_now": [], "vc_since_boot": [], "thermal_count": 0},
                {"vc_now": ["under-voltage"], "vc_since_boot": ["under-voltage"], "thermal_count": 0},
            ])
            res = hardware.benchmark(
                bench_bin="/bin/true", cache_path=cache, device={"board": "pi5", "family": "bcm2712", "arch": "arm64"},
                run=mock.Mock(return_value=fake_proc), throttle_reader=lambda: next(snaps),
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["throttled"])
            self.assertTrue(res["degraded"])
            self.assertFalse(res["saved"])
            self.assertFalse(cache.exists())
            self.assertIn("under-voltage", res["throttle_reasons"])

            # Accepting degraded saves it cleanly.
            snaps2 = iter([
                {"vc_now": [], "vc_since_boot": [], "thermal_count": 2},
                {"vc_now": [], "vc_since_boot": [], "thermal_count": 5},
            ])
            res2 = hardware.benchmark(
                bench_bin="/bin/true", cache_path=cache, accept_degraded=True,
                device={"board": "x86_64", "family": "debian-amd64", "arch": "amd64"},
                run=mock.Mock(return_value=fake_proc), throttle_reader=lambda: next(snaps2),
            )
            self.assertTrue(res2["throttled"] and res2["saved"])
            self.assertIn("thermal throttling", res2["throttle_reasons"])
            self.assertTrue(cache.is_file())

    def test_pre_gles3_skips_bench_and_fallback_cache_stops_nagging(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "meta/hardware-bench.json"
            # GLES 2.0-only or GL-only hardware skips GLES 3.0 benchmark cleanly.
            for devs in ([gpu.Device("gles", "2.0", "VC4", False, 4096)],
                         [gpu.Device("gl", "3.3", "OldGL", False, 4096)]):
                with mock.patch.object(gpu, "egl_devices", return_value=devs), \
                     mock.patch.object(gpu, "vulkan_devices", return_value=[]):
                    p = hardware.probe(False, 3000, cache_path=cache)
                self.assertFalse(p["bench_needed"])
                self.assertEqual((p["gpu_tier"], p["cpu_tier"]), (1, 1))

            # Fallback cache record satisfies future probes so skipped consoles don't nag,
            # while leaving tiers unmeasured (None) so Phase 2 produces no false warnings.
            egl3 = gpu.Device("gles", "3.1", "Mali", False, 16384)
            with mock.patch.object(gpu, "egl_devices", return_value=[egl3]), \
                 mock.patch.object(gpu, "vulkan_devices", return_value=[]):
                p_miss = hardware.probe(False, 3000, cache_path=cache)
                self.assertTrue(p_miss["bench_needed"])
                rec = hardware.fallback_bench_record(p_miss["bench_fingerprint"], arch=p_miss["arch"])
                hardware.save_bench_cache(cache, rec)
                p_hit = hardware.probe(False, 3000, cache_path=cache)
            self.assertFalse(p_hit["bench_needed"])
            self.assertTrue(p_hit["bench_fallback"])
            self.assertEqual((p_hit["gpu_tier"], p_hit["cpu_tier"]), (None, None))
            self.assertEqual(hardware.evaluate({"gpu_tier": {"min": 4}}, p_hit)["status"], "compatible")
            self.assertEqual(hardware.evaluate({"memory_mb": 16384}, p_hit)["status"], "incompatible")

            # Legacy fallback caches that persisted (1, 1) also normalize to unmeasured (None, None).
            legacy_rec = {**rec, "gpu_tier": 1, "cpu_tier": 1}
            hardware.save_bench_cache(cache, legacy_rec)
            loaded = hardware.load_bench_cache(cache, p_miss["bench_fingerprint"])
            self.assertIsNotNone(loaded)
            self.assertEqual((loaded["gpu_tier"], loaded["cpu_tier"]), (None, None))

    def test_cache_write_oserror_keeps_measured_tiers_and_timeout_kills_process_group(self):
        import json as _json
        import os
        import subprocess
        import tempfile
        import time

        fake_out = _json.dumps({
            "bench_version": 1, "online_cpus": 4, "stable": True, "unstable_reasons": [],
            "gpu": {"software": False, "drm_render_node": "/dev/dri/renderD128", "best_mpix_s": 1700.0},
            "cpu_1t": {"best_chunks_s": 3250.0},
            "cpu_4t": {"best_chunks_s": 12700.0},
        })
        fake_proc = mock.Mock(returncode=0, stdout=fake_out, stderr="")
        with mock.patch.object(hardware, "save_bench_cache", side_effect=OSError("No space left on device")):
            res = hardware.benchmark(
                bench_bin="/bin/true",
                device={"board": "opi6", "family": "sky1", "arch": "arm64"},
                run=mock.Mock(return_value=fake_proc),
                throttle_reader=lambda: {"vc_now": [], "vc_since_boot": [], "thermal_count": 0},
            )
        self.assertTrue(res["ok"])
        self.assertFalse(res["saved"])
        self.assertIn("No space left", res["save_error"])
        self.assertEqual((res["gpu_tier"], res["cpu_tier"]), (3, 2))

        # Verify outer process-group kill tears down nested benchmark subprocesses too
        # (wrapper is session leader, inner child runs with new_session=False).
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = Path(tmp) / "child.pid"
            inner_py = (
                "import os, pathlib, sys; "
                f"sys.path.insert(0, {str(Path(hardware.__file__).resolve().parents[1])!r}); "
                "from runner import hardware; "
                "hardware.run_in_process_group(['sh', '-c', "
                f"'echo $$ > {pidfile}; exec sleep 30'], timeout=10, "
                "new_session=(os.getpid() != os.getpgrp()))"
            )
            with self.assertRaises(subprocess.TimeoutExpired):
                hardware.run_in_process_group([sys.executable, "-c", inner_py], timeout=0.5)
            self.assertTrue(pidfile.is_file())
            child_pid = int(pidfile.read_text().strip())
            time.sleep(0.05)
            with self.assertRaises(ProcessLookupError):
                os.kill(child_pid, 0)

    def test_resolve_form_factor_tv_vs_handheld_docked_and_undocked(self):
        import json as _json
        import tempfile

        tv_dev = {"board": "opi6", "form_factor": "tv"}
        handheld_dev = {"board": "odin2portal", "form_factor": "handheld"}

        # TV consoles always return "tv" without running wlr-randr.
        called = mock.Mock()
        self.assertEqual(hardware.resolve_form_factor(tv_dev, environ={"WAYLAND_DISPLAY": "wayland-0"}, run=called), "tv")
        called.assert_not_called()

        # Undocked handheld via wlr-randr (internal DSI-1 enabled).
        undocked_out = _json.dumps([{"name": "DSI-1", "enabled": True}])
        self.assertEqual(
            hardware.resolve_form_factor(
                handheld_dev,
                environ={"WAYLAND_DISPLAY": "wayland-0"},
                run=mock.Mock(return_value=mock.Mock(returncode=0, stdout=undocked_out)),
            ),
            "handheld",
        )

        # Docked handheld via wlr-randr (external DP-1 enabled, DSI-1 disabled).
        docked_out = _json.dumps([{"name": "DSI-1", "enabled": False}, {"name": "DP-1", "enabled": True}])
        self.assertEqual(
            hardware.resolve_form_factor(
                handheld_dev,
                environ={"WAYLAND_DISPLAY": "wayland-0"},
                run=mock.Mock(return_value=mock.Mock(returncode=0, stdout=docked_out)),
            ),
            "tv",
        )

        # Fallback to DRM sysfs when wlr-randr is absent: undocked vs docked vs disabled external.
        with tempfile.TemporaryDirectory() as tmp:
            drm = Path(tmp)
            (drm / "card0-DSI-1").mkdir()
            (drm / "card0-DSI-1/status").write_text("connected\n")
            (drm / "card0-DSI-1/enabled").write_text("enabled\n")
            (drm / "card0-DP-1").mkdir()
            (drm / "card0-DP-1/status").write_text("disconnected\n")
            (drm / "card0-DP-1/enabled").write_text("disabled\n")
            self.assertEqual(hardware.resolve_form_factor(handheld_dev, drm_root=str(drm), environ={}), "handheld")

            # Docked: DP-1 connected and enabled, DSI-1 disabled.
            (drm / "card0-DP-1/status").write_text("connected\n")
            (drm / "card0-DP-1/enabled").write_text("enabled\n")
            (drm / "card0-DSI-1/enabled").write_text("disabled\n")
            self.assertEqual(hardware.resolve_form_factor(handheld_dev, drm_root=str(drm), environ={}), "tv")

            # External cable plugged in but disabled while internal panel is active -> handheld.
            (drm / "card0-DP-1/enabled").write_text("disabled\n")
            (drm / "card0-DSI-1/enabled").write_text("enabled\n")
            self.assertEqual(hardware.resolve_form_factor(handheld_dev, drm_root=str(drm), environ={}), "handheld")

        # No wlr-randr and empty drm_root on handheld defaults to handheld.
        self.assertEqual(hardware.resolve_form_factor(handheld_dev, drm_root="", environ={}), "handheld")

    def test_game_snapshot_schema_defaults_and_privacy(self):
        profile = {
            "arch": "arm64",
            "memory_total_mb": 8192,
            "memory_max_mb": 7680,
            "graphics": {"gles": "3.2", "vulkan": "1.4"},
            "preferred_graphics": "vulkan",
            "gpu_tier": 3,
            "cpu_tier": 2,
            "bench_fingerprint": "secret-fp",
            "bench": {"gpu": {"best_mpix_s": 1716.8}},
            "details": {
                "gl_renderer": "Mali-G720 MC10 (Panfrost)",
                "vulkan_device": "Mali-G720 MC10",
                "cpu_model": "CIX P1",
                "cpu_cores": 12,
                "max_texture_size": 16384,
            },
        }
        snap = hardware.game_snapshot(
            profile,
            memory_max_bytes=7680 << 20,
            vram_budget_bytes=3840 << 20,
            form_factor="handheld",
            mode="performance",
        )
        self.assertEqual(snap, {
            "version": 1,
            "gpu_tier": 3,
            "cpu_tier": 2,
            "memory": {"total_mb": 8192, "game_max_mb": 7680, "vram_budget_mb": 3840},
            "cpu": {"arch": "arm64", "cores": 12},
            "graphics": {"preferred": "vulkan", "apis": {"gles": "3.2", "vulkan": "1.4"}, "max_texture_size": 16384},
            "form_factor": "handheld",
            "mode": "performance",
        })
        self.assertNotIn("unified", snap["memory"])
        self.assertNotIn("bench", snap)
        self.assertNotIn("bench_fingerprint", snap)
        self.assertNotIn("details", snap)

        # Unmeasured tiers default to 1; disabled VRAM budget maps to None.
        unmeasured = hardware.game_snapshot(
            {"arch": "amd64", "memory_total_mb": 4096, "graphics": {"gles": "3.1"},
             "preferred_graphics": "gles", "gpu_tier": None, "cpu_tier": None, "details": {"cpu_cores": 4}},
            memory_max_bytes=3584 << 20,
            vram_budget_bytes=0,
        )
        self.assertEqual((unmeasured["gpu_tier"], unmeasured["cpu_tier"]), (1, 1))
        self.assertIsNone(unmeasured["memory"]["vram_budget_mb"])
        self.assertEqual(unmeasured["form_factor"], "tv")
        self.assertEqual(unmeasured["mode"], "default")

    def test_slow_session_classifier_avoids_false_positives_and_flags_stutter(self):
        # 1. Locked 60 fps on 60 Hz or 120 Hz panel -> NOT slow.
        locked_60_on_120 = {
            "v": 1, "refresh_hz": 120.0, "total_commits": 1801, "active_frames": 1800,
            "idle_intervals": 0, "active_ms": 30000.0,
            "dt_buckets": [0, 0, 1798, 2, 0, 0, 0, 0, 0, 0],
            "jitter_buckets": [1790, 8, 1, 0, 0, 0, 0, 0],
        }
        self.assertFalse(hardware.is_slow_session(locked_60_on_120))

        # 2. Locked 30 fps (33.3 ms in dt[5]) -> NOT slow.
        locked_30 = {
            "v": 1, "refresh_hz": 60.0, "total_commits": 901, "active_frames": 900,
            "idle_intervals": 0, "active_ms": 30000.0,
            "dt_buckets": [0, 0, 0, 0, 0, 895, 5, 0, 0, 0],
            "jitter_buckets": [880, 15, 4, 0, 0, 0, 0, 0],
        }
        self.assertFalse(hardware.is_slow_session(locked_30))

        # 3. Half 30 fps cutscene + half 60 fps gameplay (low consecutive jitter) -> NOT slow.
        cutscene_then_play = {
            "v": 1, "refresh_hz": 60.0, "total_commits": 1351, "active_frames": 1350,
            "idle_intervals": 0, "active_ms": 30000.0,
            "dt_buckets": [0, 0, 900, 0, 0, 450, 0, 0, 0, 0],
            "jitter_buckets": [1340, 8, 0, 0, 0, 1, 0, 0],
        }
        self.assertFalse(hardware.is_slow_session(cutscene_then_play))

        # 4. Dirty-repaint card game (frequent >200 ms idle gaps) -> NOT slow.
        card_game = {
            "v": 1, "refresh_hz": 60.0, "total_commits": 320, "active_frames": 260,
            "idle_intervals": 55, "active_ms": 22000.0,
            "dt_buckets": [0, 0, 40, 0, 0, 20, 60, 80, 60, 55],
            "jitter_buckets": [50, 20, 20, 30, 40, 40, 30, 20],
        }
        self.assertFalse(hardware.is_slow_session(card_game))

        # 5. Short smoke session (<15 s) -> NOT slow.
        short_run = {
            "v": 1, "refresh_hz": 60.0, "total_commits": 250, "active_frames": 245,
            "idle_intervals": 0, "active_ms": 11000.0,
            "dt_buckets": [0, 0, 0, 0, 0, 0, 245, 0, 0, 0],
            "jitter_buckets": [244, 0, 0, 0, 0, 0, 0, 0],
        }
        self.assertFalse(hardware.is_slow_session(short_run))

        # 5b. Steady low-fps and deliberate-pacing sessions -> NOT slow.
        for label, summary in (
            ("locked-24fps", {
                "v": 1, "refresh_hz": 60.0, "total_commits": 721, "active_frames": 720,
                "idle_intervals": 0, "active_ms": 30000.0,
                "dt_buckets": [0, 0, 0, 0, 0, 0, 720, 0, 0, 0],
                "jitter_buckets": [719, 0, 0, 0, 0, 0, 0, 0],
            }),
            ("locked-25fps-50hz-pal", {
                "v": 1, "refresh_hz": 50.0, "total_commits": 751, "active_frames": 750,
                "idle_intervals": 0, "active_ms": 30000.0,
                "dt_buckets": [0, 0, 0, 0, 0, 0, 750, 0, 0, 0],
                "jitter_buckets": [749, 0, 0, 0, 0, 0, 0, 0],
            }),
            ("locked-20fps", {
                "v": 1, "refresh_hz": 60.0, "total_commits": 601, "active_frames": 600,
                "idle_intervals": 0, "active_ms": 30000.0,
                "dt_buckets": [0, 0, 0, 0, 0, 0, 0, 600, 0, 0],
                "jitter_buckets": [599, 0, 0, 0, 0, 0, 0, 0],
            }),
            ("steady-12fps-sprite", {
                "v": 1, "refresh_hz": 60.0, "total_commits": 361, "active_frames": 360,
                "idle_intervals": 0, "active_ms": 30000.0,
                "dt_buckets": [0, 0, 0, 0, 0, 0, 0, 0, 360, 0],
                "jitter_buckets": [359, 0, 0, 0, 0, 0, 0, 0],
            }),
            ("timer-30fps-with-30pct-37ms", {
                "v": 1, "refresh_hz": 60.0, "total_commits": 901, "active_frames": 900,
                "idle_intervals": 0, "active_ms": 30900.0,
                "dt_buckets": [0, 0, 0, 0, 0, 630, 270, 0, 0, 0],
                "jitter_buckets": [420, 420, 59, 0, 0, 0, 0, 0],
            }),
            ("60fps-with-15fps-menu", {
                "v": 1, "refresh_hz": 60.0, "total_commits": 1441, "active_frames": 1440,
                "idle_intervals": 0, "active_ms": 38400.0,
                "dt_buckets": [0, 0, 1152, 0, 0, 0, 0, 288, 0, 0],
                "jitter_buckets": [1437, 0, 0, 0, 0, 0, 0, 2],
            }),
            # Recorded Orange Pi 6 (labwc 1920x1080@60 Hz) smooth 60 Hz commit trace.
            ("opi6-recorded-60hz", {
                "v": 1, "refresh_hz": 60.0, "total_commits": 1200, "active_frames": 1199,
                "idle_intervals": 0, "active_ms": 19986.4,
                "dt_buckets": [0, 0, 1196, 3, 0, 0, 0, 0, 0, 0],
                "jitter_buckets": [1192, 6, 0, 0, 0, 0, 0, 0],
            }),
        ):
            with self.subTest(label=label):
                self.assertFalse(hardware.is_slow_session(summary))

        # 6. Genuinely struggling ~22 fps 3D game -> SLOW.
        sluggish_22 = {
            "v": 1, "refresh_hz": 60.0, "total_commits": 661, "active_frames": 660,
            "idle_intervals": 0, "active_ms": 30000.0,
            "dt_buckets": [0, 0, 0, 0, 0, 120, 480, 60, 0, 0],
            "jitter_buckets": [300, 150, 120, 80, 9, 0, 0, 0],
        }
        self.assertTrue(hardware.is_slow_session(sluggish_22))

        # 7. Frame-by-frame 16/33 ms judder (~42 fps, unstable pacing) -> SLOW.
        juddery_42 = {
            "v": 1, "refresh_hz": 60.0, "total_commits": 1261, "active_frames": 1260,
            "idle_intervals": 0, "active_ms": 30000.0,
            "dt_buckets": [0, 0, 630, 0, 0, 630, 0, 0, 0, 0],
            "jitter_buckets": [200, 100, 100, 60, 0, 799, 0, 0],
        }
        self.assertTrue(hardware.is_slow_session(juddery_42))

        # suggest_performance_mode respects release_id, ignores short runs & perf-mode runs.
        self.assertTrue(hardware.suggest_performance_mode([
            {"release_id": "v1", "performance_mode": True, "summary": locked_60_on_120},
            {"release_id": "v1", "performance_mode": False, "summary": short_run},
            {"release_id": "v1", "performance_mode": False, "summary": sluggish_22},
        ], current_release_id="v1"))
        self.assertFalse(hardware.suggest_performance_mode([
            {"release_id": "v1", "performance_mode": False, "summary": sluggish_22},
        ], current_release_id="v2"))

    def test_software_overrides_and_icd_mask(self):
        for env in ({"WLR_RENDERER": "pixman"}, {"WLR_BACKENDS": "headless"}, {"LIBGL_ALWAYS_SOFTWARE": "1"},
                    {"COUCHMIX_ALLOW_SOFTWARE_GPU": "1"}):
            self.assertTrue(hardware.software_gpu_allowed(env))
        self.assertFalse(hardware.software_gpu_allowed({}))
        path = "/usr/share/vulkan/icd.d/lvp_icd.aarch64.json"
        game = manifest.Manifest({"exec": ["game"],
                                  "env": {"VK_DRIVER_FILES": path}})
        with mock.patch.object(jail.glob, "glob", return_value=[path]):
            def masked(allow):
                argv = jail.Jail("/games/example", None, game, allow_software_gpu=allow).argv(3, 4, 5, 6)
                return any(argv[i:i + 3] == ["--ro-bind", "/dev/null", path] for i in range(len(argv)))
            self.assertTrue(masked(False))
            self.assertFalse(masked(True))

    def test_msm_syncobj_timeline_detection(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            node = root / "sys/class/drm/renderD128"
            (node / "device").mkdir(parents=True)
            (node / "device/driver").symlink_to("/sys/bus/platform/drivers/msm_dpu")
            dev = root / "dev/dri/renderD128"
            dev.parent.mkdir(parents=True)
            dev.touch()

            def fake_ioctl_zero(fd, req, buf):
                self.assertEqual(req, gpu.DRM_IOCTL_GET_CAP)
                cap, _ = struct.unpack("QQ", buf)
                self.assertEqual(cap, gpu.DRM_CAP_SYNCOBJ_TIMELINE)
                buf[:] = struct.pack("QQ", cap, 0)
                return 0

            def fake_ioctl_one(fd, req, buf):
                cap, _ = struct.unpack("QQ", buf)
                buf[:] = struct.pack("QQ", cap, 1)
                return 0

            with mock.patch.object(gpu.fcntl, "ioctl", side_effect=fake_ioctl_zero):
                self.assertTrue(gpu.msm_lacks_syncobj_timeline(root / "sys", root / "dev"))
            with mock.patch.object(gpu.fcntl, "ioctl", side_effect=fake_ioctl_one):
                self.assertFalse(gpu.msm_lacks_syncobj_timeline(root / "sys", root / "dev"))

            (node / "device/driver").unlink()
            (node / "device/driver").symlink_to("/sys/bus/platform/drivers/panthor")
            with mock.patch.object(gpu.fcntl, "ioctl", side_effect=fake_ioctl_zero):
                self.assertFalse(gpu.msm_lacks_syncobj_timeline(root / "sys", root / "dev"))

    @unittest.skipUnless(jail.seccomp, "requires python3-seccomp")
    def test_jail_seccomp_blocks_msm_set_param_only_when_requested(self):
        import os
        fd_on = jail.seccomp_filter_fd(disable_msm_vm_bind=True)
        fd_off = jail.seccomp_filter_fd(disable_msm_vm_bind=False)
        try:
            bpf_on = os.read(fd_on, 65536)
            bpf_off = os.read(fd_off, 65536)
        finally:
            os.close(fd_on)
            os.close(fd_off)
        self.assertGreater(len(bpf_on), len(bpf_off))
        for cmd in (jail.DRM_IOCTL_MSM_SET_PARAM_IOWR, jail.DRM_IOCTL_MSM_SET_PARAM_IOW):
            self.assertIn(struct.pack("<I", cmd), bpf_on)
            self.assertNotIn(struct.pack("<I", cmd), bpf_off)

    @unittest.skipUnless(jail.seccomp, "requires python3-seccomp")
    def test_install_msm_novmbind_seccomp_filters_both_encodings_in_child(self):
        import subprocess
        probe = """
import errno, fcntl, os, sys
sys.path.insert(0, sys.argv[1])
from runner import jail

assert jail.install_msm_novmbind_seccomp(force=True) is True
fd = os.open("/dev/null", os.O_RDWR)
def call(cmd):
    try:
        fcntl.ioctl(fd, cmd, bytearray(24))
        return 0
    except OSError as exc:
        return exc.errno

print(call(jail.DRM_IOCTL_MSM_SET_PARAM_IOWR), call(jail.DRM_IOCTL_MSM_SET_PARAM_IOW), call(0x541B))
"""
        res = subprocess.run(
            [sys.executable, "-c", probe, str(Path(__file__).resolve().parents[2])],
            capture_output=True, text=True, check=True,
        )
        e_iowr, e_iow, e_other = [int(x) for x in res.stdout.split()]
        self.assertEqual((e_iowr, e_iow), (22, 22))
        self.assertNotEqual(e_other, 22)
