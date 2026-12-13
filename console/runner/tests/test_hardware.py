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
    profile = {"graphics": {"gles": "3.10", "gl": "4.5"}, "memory_max_mb": 1024, "tier": "standard"}

    def test_numeric_versions_and_alternatives(self):
        for requirement in ({"gles": "3.2", "vulkan": "1.3"}, {"gl": "04.05"}, {"webgpu": "1.0", "gl": "3.1"}):
            result = hardware.evaluate({"graphics": requirement}, self.profile)
            self.assertEqual(result, {"status": "ok", "reason": None, "detail": None, "warnings": []})
        for requirement in ({"gles": "3.11", "vulkan": "1.2"}, {"webgpu": "1.0"}, {"gles": "5" * 5000 + ".0"}):
            self.assertEqual(hardware.evaluate({"graphics": requirement}, self.profile)["reason"], "hardware_graphics")

    def test_unknown_after_probe_error_differs_from_known_gpu_absence(self):
        req = {"graphics": {"gles": "2.0"}}
        self.assertEqual(hardware.evaluate(req, {**self.profile, "graphics": {}})["reason"], "hardware_graphics")
        self.assertEqual(hardware.evaluate(req, {**self.profile, "graphics": None})["status"], "ok")
        result = hardware.evaluate({**req, "memory_mb": 1025}, {**self.profile, "graphics": None})
        self.assertEqual(result["reason"], "hardware_memory")
        self.assertIn("1,024 MiB", result["detail"])

    def test_memory_and_tier(self):
        self.assertEqual(hardware.evaluate({"memory_mb": 1024}, self.profile)["status"], "ok")
        for minimum in ({"memory_total_mb": 511}, {"memory_max_mb": 0}):
            self.assertEqual(hardware.evaluate(None, {**self.profile, **minimum})["reason"], "hardware_memory")
        for requirement, console_tier, expected in ((None, "light", "warn"), ({}, "light", "ok"),
                                                    (None, "standard", "ok"), (None, "high", "ok"),
                                                    ({"tier": "high"}, "standard", "warn"),
                                                    ({"tier": "standard"}, "standard", "ok")):
            result = hardware.evaluate(requirement, {**self.profile, "tier": console_tier})
            self.assertEqual(result["status"], expected)
            self.assertEqual(bool(result["warnings"]), expected == "warn")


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
        self.assertEqual((sim["preferred_graphics"], sim["tier"]), ("gles", "standard"))

    def test_low_and_high_performance_signals(self):
        apis = {"gles": "3.2", "vulkan": "1.2"}
        tier = hardware.performance_tier
        self.assertEqual(tier(apis, 8192, {0xd03, 0xd05}, 8, "Mali-G610"), "light")
        self.assertEqual(tier(apis, 1000, {0xd0b}, 8, "Mali-G610"), "light")
        self.assertEqual(tier(apis, 3000, {0xd0b}, 4, "V3D 7.1.7"), "standard")
        self.assertEqual(tier(apis, 3000, {0xd0b}, 8, "other Vulkan GPU"), "high")
        self.assertEqual(tier(apis, 3000, {0xd80, 0xd81}, 12, "other Vulkan GPU"), "high")
        self.assertEqual(tier(apis, 3000, set(), 4, "Mali-G610"), "high")
        self.assertEqual(tier(apis, 3000, set(), 4, "Mali-G720 MC10"), "high")

    def test_x86_tiers_use_cpu_count_gpu_and_available_memory(self):
        apis = {"gles": "3.2", "vulkan": "1.3"}
        for gpu_name, cores in (("AMD Radeon Vega 8 (RADV RAVEN)", 4), ("AMD Radeon 780M", 16),
                                ("Intel Iris Xe Graphics", 8)):
            with self.subTest(gpu=gpu_name):
                self.assertEqual(hardware.performance_tier(apis, 3000, set(), cores, gpu_name, "amd64"), "high")
                self.assertEqual(hardware.performance_tier(apis, 1500, set(), cores, gpu_name, "amd64"), "standard")
                self.assertEqual(hardware.performance_tier(apis, 3000, set(), 2, gpu_name, "amd64"), "standard")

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
