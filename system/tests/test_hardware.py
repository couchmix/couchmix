"""DRM inventory for integrated PC graphics and split display/render SoCs."""
from pathlib import Path
import sys
import json
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from couchmix_system import hardware, hw_check
from couchmix_system.device import profile_for


class Graphics(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "firmware/efi").mkdir(parents=True)
        (self.root / "dri").mkdir()

    def gpu(self, driver, card, *, pci=None, render=True, connected=True):
        if pci:
            device = self.root / "bus/pci/devices/0000:06:00.0"
            device.mkdir(parents=True)
            for key, value in (("class", "0x030000"), ("vendor", pci[0]), ("device", pci[1])):
                (device / key).write_text(value)
        else:
            device = self.root / "devices/platform" / driver
            device.mkdir(parents=True)
        (device / "driver").symlink_to(f"/drivers/{driver}")
        drm = self.root / "class/drm"
        node = drm / f"card{card}"
        node.mkdir(parents=True)
        (node / "device").symlink_to(device)
        if render:
            node = drm / f"renderD{128+card}"
            node.mkdir()
            (node / "device").symlink_to(device)
            (self.root / "dri" / node.name).touch()
        port = drm / f"card{card}-DP-1"
        port.mkdir()
        (port / "status").write_text("connected" if connected else "disconnected")

    def inventory(self, board):
        return hardware.classify(profile_for(board), sys_root=self.root, dev_root=self.root)

    def test_vega_and_780m(self):
        self.gpu("amdgpu", 0, pci=("0x1002", "0x15d8"))
        pci = self.root / "bus/pci/devices/0000:06:00.0"
        for device_id in ("0x15d8", "0x15bf"):
            (pci / "device").write_text(device_id)
            result = self.inventory("x86_64")
            self.assertEqual(result["warnings"], [])
            self.assertEqual(result["gpus"][0]["device"], device_id)

    def test_v3d_separate_from_vc4(self):
        self.gpu("vc4-drm", 0, render=False)
        self.gpu("v3d", 1, connected=False)
        self.assertEqual(self.inventory("pi5")["warnings"], [])

    def test_panthor_separate_from_vop(self):
        self.gpu("rockchip-drm", 0, render=False)
        self.gpu("panthor", 1, connected=False)
        self.assertEqual(self.inventory("rock5c")["warnings"], [])

    def test_sky1_needs_acpi_and_separate_panthor_renderer(self):
        self.gpu("linlon-dp", 0, render=False)
        self.gpu("panthor", 1, connected=False)
        self.assertEqual([w["code"] for w in self.inventory("opi6")["warnings"]], ["no_acpi"])
        dsdt = self.root / "firmware/acpi/tables/DSDT"
        dsdt.parent.mkdir(parents=True)
        dsdt.touch()
        self.assertEqual(self.inventory("opi6")["warnings"], [])
        self.assertEqual(hw_check.firmware_package("arm/mali/arch12.8/mali_csffw.bin"), "firmware-misc-nonfree")

    def test_radio_firmware_diagnostics(self):
        for blob, package in (
            ("intel/iwlwifi/iwlwifi-ty-a0-gf-a0-89.ucode", "iwlwifi"),
            ("intel/ibt-0041-0041.sfi", "iwlwifi"),
            ("rtl_bt/rtl8761bu_fw.bin", "realtek"),
            ("mediatek/BT_RAM_CODE_MT7961_1_2_hdr.bin", "mediatek"),
            ("htc_9271.fw", "atheros"),
            ("qca/rampatch_usb_00000302.bin", "atheros"),
            ("brcm/brcmfmac4356-pcie.bin", "brcm80211"),
            ("brcm/BCM-0a5c-6410.hcd", "misc-nonfree"),
        ):
            with self.subTest(blob=blob):
                self.assertEqual(hw_check.firmware_package(blob), f"firmware-{package}")
        self.assertIn("Bluetooth", hw_check.firmware_package("brcm/BCM-unknown.hcd"))

    def test_msm_dpu_adreno_on_odin2portal(self):
        self.gpu("msm_dpu", 0, render=True, connected=True)
        self.assertEqual(self.inventory("odin2portal")["warnings"], [])

    def test_device_firmware_missing_warning(self):
        self.gpu("msm_dpu", 0, render=True, connected=True)
        run_dir = self.root / "run"
        run_dir.mkdir()
        (run_dir / "couchmix-firmware-error").write_text(
            "couchmix-odin2portal-firmware: missing super partition\n"
        )
        result = hardware.classify(profile_for("odin2portal"),
                                   sys_root=self.root, dev_root=self.root, run_root=run_dir)
        self.assertEqual([w["code"] for w in result["warnings"]], ["device_firmware_missing"])
        self.assertIn("missing super partition", result["warnings"][0]["action"])

    def test_handheld_diagnostics_checks_speakers_and_qcom_firmware(self):
        sink = {"id": 42, "type": "PipeWire:Interface:Node",
                "info": {"props": {"media.class": "Audio/Sink",
                                   "node.name": "alsa_output.platform-sound.HiFi__Speaker__sink",
                                   "node.description": "AYN-Odin2 Speaker"}}}
        def run(args):
            if args == ["pw-dump"]:
                return True, json.dumps([sink])
            if args[0] == "journalctl":
                return True, "Direct firmware load for qcom/a740_sqe.fw failed"
            return True, "active"
        with unittest.mock.patch.object(hw_check, "load_profile", return_value=profile_for("odin2portal")):
            report = hw_check.collect(sys_root=self.root, dev_root=self.root,
                                      console_dir=self.root / "missing", run=run)
        checks = {row["check"]: row for row in report["checks"]}
        self.assertEqual(checks["Audio sink"]["level"], "PASS")
        self.assertEqual(checks["Audio sink"]["detail"], "AYN-Odin2 Speaker")
        self.assertIn("firmware-qcom-soc", checks["Missing firmware"]["detail"])

    def test_nvidia_port(self):
        self.gpu("nouveau", 0, pci=("0x10de", "0x1234"))
        self.assertEqual(self.inventory("x86_64")["warnings"][0]["code"], "nvidia_unsupported")


    def test_diagnostics_reports_display_audio_and_unavailable_driver(self):
        sink = {"id": 12, "type": "PipeWire:Interface:Node",
                "info": {"props": {"media.class": "Audio/Sink", "node.name": "DP-1",
                                   "node.description": "DisplayPort monitor"}}}
        def run(args):
            if args == ["pw-dump"]:
                return True, json.dumps([sink])
            if args[0] == "journalctl":
                return True, "Direct firmware load for amdgpu/foo.bin failed"
            return True, "active"
        report = hw_check.collect(sys_root=self.root, dev_root=self.root,
                                  console_dir=self.root / "missing", run=run)
        checks = {row["check"]: row for row in report["checks"]}
        self.assertEqual(checks["TV audio sink"]["detail"], "DisplayPort monitor")
        self.assertEqual(checks["TV audio sink"]["level"], "PASS")
        self.assertEqual(checks["Runner graphics probe unavailable"]["level"], "WARN")
        self.assertIn("firmware-amd-graphics", checks["Missing firmware"]["detail"])

    def test_diagnostics_warns_on_unbound_pci_wifi_controller(self):
        wifi = self.root / "bus/pci/devices/0000:03:00.0"
        wifi.mkdir(parents=True)
        for key, value in (("class", "0x028000"), ("vendor", "0x14c3"), ("device", "0x7902")):
            (wifi / key).write_text(value)
        report = hw_check.collect(sys_root=self.root, dev_root=self.root,
                                  console_dir=self.root / "missing", run=lambda args: (True, "[]"))
        checks = {row["check"]: row for row in report["checks"]}
        self.assertEqual(checks["Unbound Wi-Fi controller"]["level"], "WARN")
        self.assertIn("14c3:7902", checks["Unbound Wi-Fi controller"]["detail"])

    def test_can_firmware_setup_reads_efi_os_indications(self):
        efivar = self.root / hardware.EFI_OS_INDICATIONS_SUPPORTED
        self.assertFalse(hardware.can_firmware_setup(self.root))
        efivar.parent.mkdir(parents=True, exist_ok=True)
        efivar.write_bytes(b"\x06\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00")
        self.assertFalse(hardware.can_firmware_setup(self.root))
        efivar.write_bytes(b"\x06\x00\x00\x00\x01\x00")
        self.assertFalse(hardware.can_firmware_setup(self.root))
        efivar.write_bytes(b"\x06\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00\x00")
        self.assertTrue(hardware.can_firmware_setup(self.root))
        snap = hardware.snapshot(profile_for("x86_64"), "wo-we H7", False, sys_root=self.root, dev_root=self.root)
        self.assertTrue(snap["power"]["can_firmware_setup"])

    def test_hw_check_reports_vulkan_submit_pass_and_failure(self):
        passing_probe = {
            "graphics": {"gles": "3.1", "vulkan": "1.4"},
            "software_gpu": False,
            "details": {"gl_renderer": "Mali-G720 MC10", "vulkan_device": "Mali-G720 MC10"},
        }
        failing_probe = {
            "graphics": {"gles": "3.2"},
            "software_gpu": False,
            "details": {
                "gl_renderer": "FD740",
                "vulkan_device": None,
                "vulkan_error": "Turnip Adreno (TM) 740: vkQueueSubmit returned VK_ERROR_DEVICE_LOST (-4)",
            },
        }
        with unittest.mock.patch.object(hardware, "runner_probe", return_value=passing_probe):
            rep = hw_check.collect(sys_root=self.root, dev_root=self.root, run=lambda args: (True, "[]"))
        checks = {row["check"]: row for row in rep["checks"]}
        self.assertEqual(checks["Vulkan queue submit"]["level"], "PASS")
        self.assertEqual(checks["Vulkan queue submit"]["detail"], "Mali-G720 MC10")

        with unittest.mock.patch.object(hardware, "runner_probe", return_value=failing_probe):
            rep = hw_check.collect(sys_root=self.root, dev_root=self.root, run=lambda args: (True, "[]"))
        checks = {row["check"]: row for row in rep["checks"]}
        self.assertEqual(checks["Vulkan queue submit"]["level"], "FAIL")
        self.assertIn("VK_ERROR_DEVICE_LOST", checks["Vulkan queue submit"]["detail"])

    def test_hw_check_rebench_reports_tiers_and_degraded_warning(self):
        probe_after = {
            "graphics": {"gles": "3.1"},
            "software_gpu": False,
            "gpu_tier": 3,
            "cpu_tier": 2,
            "bench_needed": False,
            "details": {"gl_renderer": "Mali-G720 MC10"},
        }
        clean_bench = {"ok": True, "saved": True, "gpu_tier": 3, "cpu_tier": 2, "degraded": False}
        with unittest.mock.patch.object(hardware, "runner_bench", return_value=clean_bench) as rb, \
             unittest.mock.patch.object(hardware, "runner_probe", return_value=probe_after):
            rep = hw_check.collect(sys_root=self.root, dev_root=self.root, run=lambda args: (True, "[]"),
                                   rebench=True, supervisor_bench=lambda **_: None)
        rb.assert_called_once()
        checks = {row["check"]: row for row in rep["checks"]}
        self.assertEqual(checks["Performance benchmark"]["level"], "PASS")
        self.assertIn("GPU tier 3, CPU tier 2", checks["Performance benchmark"]["detail"])
        self.assertEqual(checks["Performance tiers"]["level"], "PASS")

        # When supervisor is reachable and busy (game running), --rebench fails cleanly without running runner_bench.
        busy = {"ok": False, "error": "Close the running game before testing performance."}
        with unittest.mock.patch.object(hardware, "runner_bench") as rb_busy, \
             unittest.mock.patch.object(hardware, "runner_probe", return_value=probe_after):
            rep_busy = hw_check.collect(sys_root=self.root, dev_root=self.root, run=lambda args: (True, "[]"),
                                        rebench=True, supervisor_bench=lambda **_: busy)
        rb_busy.assert_not_called()
        checks_busy = {row["check"]: row for row in rep_busy["checks"]}
        self.assertEqual(checks_busy["Performance benchmark"]["level"], "FAIL")
        self.assertIn("Close the running game", checks_busy["Performance benchmark"]["detail"])

        degraded_bench = {
            "ok": True, "saved": False, "gpu_tier": 2, "cpu_tier": 1, "degraded": True,
            "throttle_reasons": ["under-voltage"], "unstable_reasons": [],
        }
        with unittest.mock.patch.object(hardware, "runner_bench", return_value=degraded_bench), \
             unittest.mock.patch.object(hardware, "runner_probe", return_value=probe_after):
            rep2 = hw_check.collect(sys_root=self.root, dev_root=self.root, run=lambda args: (True, "[]"),
                                    rebench=True, supervisor_bench=lambda **_: None)
        checks2 = {row["check"]: row for row in rep2["checks"]}
        self.assertEqual(checks2["Performance benchmark degraded"]["level"], "WARN")
        self.assertIn("under-voltage", checks2["Performance benchmark degraded"]["detail"])
