import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from couchmix_system import device


class DeviceProfiles(unittest.TestCase):
    def test_every_image_has_a_valid_profile(self):
        boards = {"pi5": ("arm64", "pi-tryboot", "V3D_"),
                  "rock5c": ("arm64", "rk-uboot", "PAN_"),
                  "opi5b": ("arm64", "rk-uboot", "PAN_"),
                  "opi6": ("arm64", "uefi-grub", "PAN_"),
                  "odin2portal": ("arm64", "uefi-grub", "FD_"),
                  "odin3": ("arm64", "uefi-grub", "FD_"),
                  "x86_64": ("amd64", "uefi-grub", "RADV_")}
        for board, (arch, backend, gpu) in boards.items():
            path = Path(__file__).resolve().parents[2] / "image/boards" / board / "device.json"
            with self.subTest(board=board), patch.object(device, "trusted_text", return_value=path.read_text()):
                p = device.load_profile()
                self.assertEqual((p["board"], p["arch"], p["boot"]["backend"]), (board, arch, backend))
                self.assertIs(p["audio"]["bluetooth"], board in ("odin2portal", "odin3"))
                self.assertIn(gpu, p["gpu"]["env_prefixes"])
                self.assertEqual(p, device.profile_for(board))

    def test_invalid_profile_is_never_guessed(self):
        profile = device.profile_for("pi5")
        for bad in ({}, dict(profile, boot={}), dict(profile, input=dict(power_button_names=["", None])),
                    dict(profile, audio={**profile["audio"], "bluetooth": 1}),
                    dict(profile, schema=True), dict(profile, schema=999), dict(profile, arch="amd64"),
                    dict(profile, boot={**profile["boot"], "grow_data": "yes"}),
                    dict(profile, boot={**profile["boot"], "esp_sector_size": 1024}),
                    dict(profile, boot={**profile["boot"], "esp_sector_size": True}),
                    dict(profile, boot={**profile["boot"], "dtb": "../evil.dtb"}),
                    dict(profile, boot={**profile["boot"], "dtb": 123}),
                    dict(profile, boot={**profile["boot"], "initrd_overlay": "../evil.cpio"}),
                    dict(profile, boot={**profile["boot"], "initrd_overlay": "sub/dir.cpio"}),
                    dict(profile, boot={**profile["boot"], "initrd_overlay": 123}),
                    dict(profile, boot={**profile["boot"], "panels": ["../evil"]}),
                    dict(profile, boot={**profile["boot"], "panels": "vtdr6130"}),
                    dict(profile, boot={**profile["boot"], "panels": [123]}),
                    dict(profile, boot={**profile["boot"], "kargs": 123}),
                    dict(profile, leds="bad"),
                    dict(profile, leds={"stick_lights": {"backend": ""}}),
                    dict(profile, leds={"stick_lights": {"backend": "sysfs-multicolor", "devices": ["../evil"]}}),
                    dict(profile, leds={"stick_lights": {"backend": "sysfs-discrete-rgb", "channels": {}}}),
                    dict(profile, leds={"stick_lights": {"backend": "sysfs-discrete-rgb", "channels": {"amber": ["l:r1"]}}}),
                    dict(profile, leds={"stick_lights": {"backend": "sysfs-discrete-rgb", "channels": {"red": ["../evil"]}}})):
            with self.subTest(value=bad), patch.object(device, "trusted_text", return_value=json.dumps(bad)):
                with self.assertRaises(ValueError):
                    device.load_profile()

    def test_older_profile_inherits_audio_capability_from_its_board(self):
        for board in ("pi5", "odin2portal"):
            older = device.profile_for(board)
            older["audio"].pop("bluetooth")
            with self.subTest(board=board), patch.object(device, "trusted_text", return_value=json.dumps(older)):
                self.assertEqual(device.load_profile(), device.profile_for(board))

    def test_older_installed_profile_inherits_optional_leds_and_boot_fields(self):
        older = json.loads(json.dumps(device.profile_for("odin2portal")))
        older.pop("leds", None)
        for field in device.OPTIONAL_BOOT_FIELDS:
            older["boot"].pop(field, None)
        with patch.object(device, "trusted_text", return_value=json.dumps(older)):
            loaded = device.load_profile()
            self.assertEqual(loaded, device.profile_for("odin2portal"))

    def test_legacy_release_dt_and_simulator(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dt = root / "proc/device-tree/compatible"
            dt.parent.mkdir(parents=True)
            for compat, board in ((b"xunlong,orangepi-5b", "opi5b"), (b"radxa,rock-5c", "rock5c"),
                                  (b"brcm,bcm2712", "pi5"), (b"ayn,odin2portal", "odin2portal"),
                                  (b"ayn,odin3", "odin3")):
                dt.write_bytes(compat + b"\0")
                self.assertEqual(device.load_profile(root=root)["board"], board)
            dt.write_bytes(b"rockchip,rk3588s-orangepi-5\0rockchip,rk3588\0")
            dt.with_name("model").write_bytes(b"Orange Pi 5B\0")
            self.assertEqual(device.load_profile(root=root)["board"], "opi5b")
            dt.with_name("model").write_bytes(b"Orange Pi 5\0")
            with self.assertRaises(ValueError):
                device.load_profile(root=root)
            dt.unlink()
            with patch.object(device.platform, "machine", return_value="x86_64"):
                self.assertEqual(device.load_profile(root=root)["board"], "x86_64")
            with patch.object(device, "trusted_text", side_effect=[FileNotFoundError(), "BOARD=rock5c\n"]):
                self.assertEqual(device.load_profile(root=root)["board"], "rock5c")

    def test_writable_or_linked_profile_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "etc/couchmix/device.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(device.profile_for("x86_64")))
            path.chmod(0o666)
            with self.assertRaises(ValueError):
                device.load_profile(root=root)
            path.unlink()
            path.symlink_to("/etc/passwd")
            with self.assertRaises(OSError):
                device.load_profile(root=root)
