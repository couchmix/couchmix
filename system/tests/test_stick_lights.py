#!/usr/bin/env python3
"""Unit and integration tests for extensible thumbstick RGB LED support."""

import argparse
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from couchmix_system import device, service, stick_lights  # noqa: E402
from couchmix_system.settings import Settings  # noqa: E402
from couchmix_system.sound import Sink  # noqa: E402
from test_display import FakeRandr  # noqa: E402
from test_service import FakeAnnouncer, Lines  # noqa: E402
from test_sound import FakeAudio  # noqa: E402


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read().strip()


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _make_multicolor_led(root, name, *, multi_index="blue green red", max_brightness=255):
    d = os.path.join(root, name)
    _write(os.path.join(d, "brightness"), "0\n")
    _write(os.path.join(d, "max_brightness"), f"{max_brightness}\n")
    _write(os.path.join(d, "multi_index"), f"{multi_index}\n")
    _write(os.path.join(d, "multi_intensity"), "255 255 255\n")
    return d


def _make_monochrome_led(root, name, *, max_brightness=255):
    d = os.path.join(root, name)
    _write(os.path.join(d, "brightness"), "0\n")
    _write(os.path.join(d, "max_brightness"), f"{max_brightness}\n")
    return d


class FakeMultiModeBackend(stick_lights.StickLightsBackend):
    """Simulated future handheld backend (e.g. HID Aura / Legion Go) with hardware effects."""

    name = "fake-hid-rgb"
    modes = ("solid", "breathe", "rainbow")

    def __init__(self, *, present=True, is_writable=True):
        self.present = present
        self.is_writable = is_writable
        self.calls = []

    def probe(self):
        return self.present

    def writable(self):
        return self.present and self.is_writable

    def apply(self, enabled, rgb, brightness, mode="solid"):
        if mode not in self.modes:
            return False, f"unsupported mode: {mode}"
        self.calls.append((enabled, rgb, brightness, mode))
        return True, None


class SysfsMulticolorBackendTests(unittest.TestCase):
    def test_odin_bgr_channel_order_and_scaling(self):
        with tempfile.TemporaryDirectory() as tmp:
            names = [f"rgb:{side}{i}" for side in ("l", "r") for i in range(1, 5)]
            for name in names:
                _make_multicolor_led(tmp, name, multi_index="blue green red", max_brightness=255)

            backend = stick_lights.SysfsMulticolorBackend(names, sys_leds=tmp)
            self.assertTrue(backend.probe())
            self.assertTrue(backend.writable())

            # Couchmix signal orange #ff6b2c = R:255, G:107, B:44 -> BGR "44 107 255".
            ok, err = backend.apply(True, (255, 107, 44), 50)
            self.assertTrue(ok)
            self.assertIsNone(err)
            for name in names:
                self.assertEqual(_read(os.path.join(tmp, name, "multi_intensity")), "44 107 255")
                self.assertEqual(_read(os.path.join(tmp, name, "brightness")), "128")

            # Turning off sets brightness to 0 across all 8 LEDs.
            ok, err = backend.apply(False, (255, 107, 44), 50)
            self.assertTrue(ok)
            self.assertIsNone(err)
            for name in names:
                self.assertEqual(_read(os.path.join(tmp, name, "brightness")), "0")

    def test_other_board_rgb_order_and_custom_max_brightness(self):
        with tempfile.TemporaryDirectory() as tmp:
            _make_multicolor_led(tmp, "joystick_left", multi_index="red green blue", max_brightness=511)
            _make_multicolor_led(tmp, "joystick_right", multi_index="green red blue", max_brightness=100)

            backend = stick_lights.SysfsMulticolorBackend(["joystick_left", "joystick_right"], sys_leds=tmp)
            self.assertTrue(backend.probe())
            ok, err = backend.apply(True, (10, 20, 30), 50)
            self.assertTrue(ok)
            self.assertIsNone(err)
            self.assertEqual(_read(os.path.join(tmp, "joystick_left", "multi_intensity")), "10 20 30")
            self.assertEqual(_read(os.path.join(tmp, "joystick_left", "brightness")), "256")
            self.assertEqual(_read(os.path.join(tmp, "joystick_right", "multi_intensity")), "20 10 30")
            self.assertEqual(_read(os.path.join(tmp, "joystick_right", "brightness")), "50")

    def test_missing_or_readonly_leds(self):
        with tempfile.TemporaryDirectory() as tmp:
            backend = stick_lights.SysfsMulticolorBackend(["rgb:l1"], sys_leds=tmp)
            self.assertFalse(backend.probe())
            self.assertFalse(backend.writable())

            d = _make_multicolor_led(tmp, "rgb:l1")
            bpath = os.path.join(d, "brightness")
            os.chmod(bpath, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            try:
                self.assertTrue(backend.probe())
                # Root ignores file mode bits, so only assert writable=False for non-root.
                if os.geteuid() != 0:
                    self.assertFalse(backend.writable())
            finally:
                os.chmod(bpath, 0o644)


class SysfsDiscreteRgbBackendTests(unittest.TestCase):
    def test_odin3_discrete_htr3212_channels_and_scaling(self):
        cfg = device.profile_for("odin3")["leds"]["stick_lights"]
        with tempfile.TemporaryDirectory() as tmp:
            for ch in ("red", "green", "blue"):
                for name in cfg["channels"][ch]:
                    _make_monochrome_led(tmp, name, max_brightness=255)

            backend = stick_lights.create_backend(cfg, sys_leds=tmp)
            self.assertIsInstance(backend, stick_lights.SysfsDiscreteRgbBackend)
            self.assertEqual(backend.name, "sysfs-discrete-rgb")
            self.assertTrue(backend.writable())

            # #ff6b2c @ 50% -> R=128, G=54, B=22 across all 8 discrete RGB triplets.
            ok, err = backend.apply(True, (255, 107, 44), 50)
            self.assertTrue(ok, err)
            for name in cfg["channels"]["red"]:
                self.assertEqual(_read(os.path.join(tmp, name, "brightness")), "128")
            for name in cfg["channels"]["green"]:
                self.assertEqual(_read(os.path.join(tmp, name, "brightness")), "54")
            for name in cfg["channels"]["blue"]:
                self.assertEqual(_read(os.path.join(tmp, name, "brightness")), "22")

            # Zero channel stays 0, tiny non-zero channel clamps to >= 1.
            ok, err = backend.apply(True, (0, 1, 255), 5)
            self.assertTrue(ok, err)
            self.assertEqual(_read(os.path.join(tmp, "l:r1", "brightness")), "0")
            self.assertEqual(_read(os.path.join(tmp, "l:g1", "brightness")), "1")
            self.assertEqual(_read(os.path.join(tmp, "l:b1", "brightness")), "13")

            # Disabled turns every channel to 0.
            ok, err = backend.apply(False, (255, 107, 44), 100)
            self.assertTrue(ok, err)
            for ch in ("red", "green", "blue"):
                for name in cfg["channels"][ch]:
                    self.assertEqual(_read(os.path.join(tmp, name, "brightness")), "0")

    def test_missing_and_readonly_discrete_leds(self):
        cfg = {"backend": "sysfs-discrete-rgb", "channels": {"red": ["l:r1"], "green": ["l:g1"], "blue": ["l:b1"]}}
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(stick_lights.create_backend(cfg, sys_leds=tmp))
            d = _make_monochrome_led(tmp, "l:r1")
            bpath = os.path.join(d, "brightness")
            os.chmod(bpath, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            try:
                backend = stick_lights.create_backend(cfg, sys_leds=tmp)
                self.assertIsNotNone(backend)
                if os.geteuid() != 0:
                    self.assertFalse(backend.writable())
            finally:
                os.chmod(bpath, 0o644)


class StickLightsControllerTests(unittest.TestCase):
    def test_persistence_restore_and_screen_sleep_blanking(self):
        with tempfile.TemporaryDirectory() as tmp:
            leds_dir = os.path.join(tmp, "leds")
            _make_multicolor_led(leds_dir, "rgb:l1", multi_index="blue green red")
            settings_path = os.path.join(tmp, "settings.json")
            log = lambda *a, **k: None
            settings = Settings(settings_path, log)
            cfg = {"backend": "sysfs-multicolor", "devices": ["rgb:l1"]}

            sl = stick_lights.StickLights(settings, log, config=cfg, sys_leds=leds_dir)
            self.assertTrue(sl.refresh(apply_saved=True))
            self.assertEqual(sl.wire(), {
                "enabled": False,
                "mode": "solid",
                "modes": ["solid"],
                "color": "#ff6b2c",
                "brightness": 50,
                "writable": True,
                "backend": "sysfs-multicolor",
            })

            ok, err = sl.configure(enabled=True, color="#00D4FF", brightness=80)
            self.assertTrue(ok)
            self.assertIsNone(err)
            self.assertEqual(_read(os.path.join(leds_dir, "rgb:l1", "multi_intensity")), "255 212 0")
            self.assertEqual(_read(os.path.join(leds_dir, "rgb:l1", "brightness")), "204")
            settings.flush()

            # Screen sleep blanks physical LEDs without changing saved state.
            sl.suspend()
            self.assertEqual(_read(os.path.join(leds_dir, "rgb:l1", "brightness")), "0")
            self.assertTrue(sl.enabled)

            # Screen wake restores LEDs.
            sl.resume()
            self.assertEqual(_read(os.path.join(leds_dir, "rgb:l1", "brightness")), "204")

            # Restarting restores saved settings from disk.
            _write(os.path.join(leds_dir, "rgb:l1", "brightness"), "0\n")
            settings2 = Settings(settings_path, log)
            sl2 = stick_lights.StickLights(settings2, log, config=cfg, sys_leds=leds_dir)
            self.assertTrue(sl2.refresh(apply_saved=True))
            self.assertTrue(sl2.enabled)
            self.assertEqual(sl2.color, "#00d4ff")
            self.assertEqual(sl2.brightness, 80)
            self.assertEqual(_read(os.path.join(leds_dir, "rgb:l1", "brightness")), "204")

    def test_extensible_multimode_and_auto_prober(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(os.path.join(tmp, "settings.json"), lambda *a, **k: None)
            fake = FakeMultiModeBackend()
            with patch.object(stick_lights, "AUTO_PROBERS", [lambda *, sys_leds: fake]):
                sl = stick_lights.StickLights(settings, lambda *a, **k: None, config={"backend": "auto"})
                self.assertTrue(sl.refresh(apply_saved=True))
                self.assertEqual(sl.wire()["modes"], ["solid", "breathe", "rainbow"])
                self.assertEqual(sl.wire()["backend"], "fake-hid-rgb")

                ok, err = sl.configure(enabled=True, color="#2e6bff", mode="breathe")
                # Wait for the background save before the temporary directory is removed.
                self.assertTrue(settings.flush())
                self.assertTrue(ok)
                self.assertIsNone(err)
                self.assertEqual(fake.calls[-1], (True, (46, 107, 255), 50, "breathe"))

                ok, err = sl.configure(mode="nonexistent")
                self.assertFalse(ok)
                self.assertTrue(err)

    def test_no_config_is_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(os.path.join(tmp, "settings.json"), lambda *a, **k: None)
            sl = stick_lights.StickLights(settings, lambda *a, **k: None, config=None)
            self.assertFalse(sl.refresh(apply_saved=True))
            self.assertIsNone(sl.wire())
            ok, err = sl.configure(enabled=True)
            self.assertFalse(ok)
            self.assertTrue(err)


class StickLightsServiceTests(unittest.TestCase):
    def _make_args(self, tmp, leds_dir):
        return argparse.Namespace(
            listen=os.path.join(tmp, "system.sock"),
            socket=os.path.join(tmp, "sup.sock"),
            results=os.path.join(tmp, "results"),
            settings=os.path.join(tmp, "settings.json"),
            wlr_randr="wlr-randr",
            wlopm="wlopm",
            drm=os.path.join(tmp, "no-drm"),
            kernel_cmdline=os.path.join(tmp, "no-cmdline"),
            power_supply=os.path.join(tmp, "no-ps"),
            backlight=os.path.join(tmp, "no-bl"),
            leds=leds_dir,
            input_dir=os.path.join(tmp, "no-input"),
            sys_input=os.path.join(tmp, "no-sys-input"),
            power_dry_run=True,
            launcher_dir=tmp,
            console_dir=tmp,
            runner_stamp=os.path.join(tmp, "no-stamp"),
            nmcli="no-nmcli",
            way_back=os.path.join(tmp, "way-back.json"),
            setup_marker=os.path.join(tmp, "first-setup"),
            iw="no-iw",
            boot_cmdline=os.path.join(tmp, "no-boot-cmdline"),
            iso3166=os.path.join(tmp, "no-iso"),
            regdb=os.path.join(tmp, "no-regdb"),
            time_zone_marker=os.path.join(tmp, "no-tz-marker"),
            time_zone_how=os.path.join(tmp, "tz.json"),
            timedatectl="no-timedatectl",
            time_zone_url="",
            localtime=os.path.join(tmp, "no-localtime"),
            zoneinfo=os.path.join(tmp, "no-zoneinfo"),
            machine_id=os.path.join(tmp, "no-machine-id"),
            devmode_root=tmp,
            devmode_port=0,
            devmode_keys=os.path.join(tmp, "auth_keys"),
            devmode_host_key=os.path.join(tmp, "host_key"),
            devmode_helper=os.path.join(tmp, "no-helper"),
            devmode_groups=(),
            mdns_publish=None,
        )

    def test_service_stick_lights_command_and_screen_sleep(self):
        with tempfile.TemporaryDirectory() as tmp:
            leds_dir = os.path.join(tmp, "leds")
            for name in device.profile_for("odin2portal")["leds"]["stick_lights"]["devices"]:
                _make_multicolor_led(leds_dir, name, multi_index="blue green red")

            args = self._make_args(tmp, leds_dir)
            profile = device.profile_for("odin2portal")
            speaker = Sink(55, "alsa_output.platform-sound.HiFi__Speaker__sink", "Speaker", "Audio")
            audio = FakeAudio([speaker], default=speaker.name)
            run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", "")
            with patch.object(service, "load_profile", return_value=profile):
                svc = service.Service(args, randr=FakeRandr("samsung-4k30"), audio=audio,
                                      run=run, announcer=FakeAnnouncer())
            ready = threading.Event()

            def run_svc():
                try:
                    svc.start()
                    ready.set()
                    while svc.running:
                        svc.step(0.05)
                finally:
                    ready.set()
                    svc.close()

            th = threading.Thread(target=run_svc, daemon=True)
            th.start()
            self.assertTrue(ready.wait(5.0))
            try:
                cli = Lines(args.listen)
                first = cli.wait(lambda m: m.get("event") == "system")
                self.assertEqual(first["stick_lights"]["enabled"], False)
                self.assertEqual(first["stick_lights"]["color"], "#ff6b2c")
                self.assertEqual(first["stick_lights"]["brightness"], 50)
                self.assertTrue(first["stick_lights"]["writable"])

                rep = cli.call("stick_lights", enabled=True, color="#22e555")
                self.assertTrue(rep["ok"])
                self.assertTrue(rep["stick_lights"]["enabled"])
                self.assertEqual(rep["stick_lights"]["color"], "#22e555")
                ev = cli.state(lambda m: (m.get("stick_lights") or {}).get("enabled") is True)
                self.assertIsNotNone(ev)
                self.assertEqual(_read(os.path.join(leds_dir, "rgb:l1", "multi_intensity")), "85 229 34")
                self.assertEqual(_read(os.path.join(leds_dir, "rgb:r4", "brightness")), "128")

                # Step brightness up by 2 steps (50 -> 60%).
                rep = cli.call("stick_lights", step=2)
                self.assertTrue(rep["ok"])
                self.assertEqual(rep["stick_lights"]["brightness"], 60)

                # Screen off blanks LEDs; screen on restores them.
                rep = cli.call("screen_power", on=False)
                self.assertTrue(rep["ok"])
                self.assertEqual(_read(os.path.join(leds_dir, "rgb:l1", "brightness")), "0")
                rep = cli.call("screen_power", on=True)
                self.assertTrue(rep["ok"])
                self.assertEqual(_read(os.path.join(leds_dir, "rgb:l1", "brightness")), "153")

                # Invalid inputs are rejected cleanly.
                for bad in ({"enabled": "yes"}, {"color": "green"}, {"step": True}, {"mode": "strobe"}, {}):
                    rep = cli.call("stick_lights", **bad)
                    self.assertFalse(rep["ok"], bad)

                cli.close()
            finally:
                svc.request_stop()
                th.join(5.0)

    def test_tv_profile_omits_stick_lights(self):
        with tempfile.TemporaryDirectory() as tmp:
            leds_dir = os.path.join(tmp, "leds")
            _make_multicolor_led(leds_dir, "rgb:l1")
            args = self._make_args(tmp, leds_dir)
            profile = device.profile_for("pi5")
            audio = FakeAudio([], default=None)
            run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", "")
            with patch.object(service, "load_profile", return_value=profile):
                svc = service.Service(args, randr=FakeRandr("samsung-4k30"), audio=audio,
                                      run=run, announcer=FakeAnnouncer())
            svc.start()
            try:
                self.assertNotIn("stick_lights", svc.state())
            finally:
                svc.close()


if __name__ == "__main__":
    unittest.main()
