#!/usr/bin/env python3
"""settings.json (loading what's there, writing it atomically) and the
About facts. Standard library only."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from couchmix_system import info  # noqa: E402
from couchmix_system.settings import DEFAULTS, Settings, load  # noqa: E402


class SettingsFile(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="couchmix-settings-")
        self.path = os.path.join(self.dir, "couchmix", "settings.json")

    def write(self, text):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            f.write(text)

    def test_missing_or_broken_is_the_defaults(self):
        self.assertEqual(load(self.path), DEFAULTS)
        for text in ("", "{", "[]", '"x"', '{"sound": 5, "display": []}'):
            self.write(text)
            self.assertEqual(load(self.path), DEFAULTS, text)

    def test_what_makes_sense_is_kept(self):
        self.write(json.dumps({"sound": {"volume": 42, "muted": "yes"},
                               "display": {"overrides": {"TV": "1280x720@60000", "Bad": 5}}, "extra": 1}))
        self.assertEqual(load(self.path), {"display": {"overrides": {"TV": "1280x720@60000"},
                                                       "screen_off_s": 300},
                                           "power": {"sleep_s": 900, "poweroff_s": 0},
                                           "sound": {"volume": 40, "muted": False,
                                                     "bluetooth": {"volume": 50, "muted": False}}})
        self.write(json.dumps({"sound": {"volume": 300, "muted": True}}))
        self.assertEqual(load(self.path)["sound"], {**DEFAULTS["sound"], "muted": True})

    def test_bluetooth_levels_are_independent_and_sanitized(self):
        for bad in (None, "yes", {"volume": 101, "muted": 1}, {"volume": True, "muted": "no"}):
            self.write(json.dumps({"sound": {"volume": 100, "muted": True, "bluetooth": bad}}))
            self.assertEqual(load(self.path)["sound"]["bluetooth"], {"volume": 50, "muted": False})
        self.write('{"sound": {"volume": 100, "bluetooth": {"volume": 34, "muted": true}}}')
        self.assertEqual(load(self.path)["sound"]["bluetooth"], {"volume": 35, "muted": True})

    def test_stick_lights_settings_sanitized(self):
        self.write(json.dumps({
            "stick_lights": {"enabled": True, "color": "#FF6B2C", "brightness": 73, "mode": "breathe"},
        }))
        self.assertEqual(load(self.path)["stick_lights"], {
            "enabled": True, "color": "#ff6b2c", "brightness": 75, "mode": "breathe",
        })
        self.write(json.dumps({
            "stick_lights": {"enabled": "yes", "color": "orange", "brightness": True, "mode": "../bad"},
        }))
        self.assertNotIn("stick_lights", load(self.path))

    def test_the_screen_off_timer(self):
        def screen(display):
            self.write(json.dumps({"display": display}))
            d = load(self.path)["display"]
            return d["screen_off_s"]
        self.assertEqual(screen({}), 300)
        self.assertEqual(screen({"screen_off_s": 3600}), 3600)
        self.assertEqual(screen({"screen_off_s": 0}), 0, "never")
        for bad in (5, 86401, -1, 900.0, True, "900", None):
            self.assertEqual(screen({"screen_off_s": bad}), 300, bad)

    def test_idle_power_timers(self):
        def power(p):
            self.write(json.dumps({"power": p}))
            return load(self.path)["power"]
        self.assertEqual(power({}), {"sleep_s": 900, "poweroff_s": 0})
        self.assertEqual(power({"sleep_s": 1800, "poweroff_s": 7200}), {"sleep_s": 1800, "poweroff_s": 7200})
        self.assertEqual(power({"sleep_s": 0, "poweroff_s": 0}), {"sleep_s": 0, "poweroff_s": 0})
        for bad in (5, 86401, -1, 900.0, True, "900", None):
            self.assertEqual(power({"sleep_s": bad, "poweroff_s": bad}), {"sleep_s": 900, "poweroff_s": 0}, bad)

    def test_saved_four_hour_poweroff_survives_a_volume_change(self):
        # The old default and a deliberate four-hour choice look identical on disk.
        self.write('{"power": {"poweroff_s": 14400}}')
        s = Settings(self.path, lambda *a, **k: None)
        s.data["sound"]["volume"] = 35
        s.save()
        self.assertTrue(s.flush())
        self.assertEqual(load(self.path)["power"]["poweroff_s"], 14400)

    def test_saved_and_read_back(self):
        s = Settings(self.path, lambda *a, **k: None)
        s.data["sound"]["volume"] = 35
        s.save()
        s.data["sound"]["muted"] = True
        s.data["sound"]["bluetooth"]["volume"] = 20
        s.data["display"]["screen_off_s"] = 60
        s.save()
        self.assertTrue(s.flush())
        self.assertEqual(load(self.path)["sound"], {"volume": 35, "muted": True,
                                                   "bluetooth": {"volume": 20, "muted": False}})
        self.assertEqual(load(self.path)["display"], {"overrides": {}, "screen_off_s": 60})
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["settings.json"], "no temporary file left")

    def test_a_write_that_fails_is_logged(self):
        logged = []
        os.makedirs(self.path)  # a directory where the file goes
        s = Settings(self.path, lambda kind, **f: logged.append(kind))
        s.save()
        self.assertTrue(s.flush())
        self.assertEqual(logged, ["settings_unreadable", "settings_error"])
        self.assertFalse(os.path.exists(self.path + ".tmp"), "no half-written copy left")

    def test_a_full_disk_keeps_the_old_file(self):
        self.write('{"sound": {"volume": 35, "muted": false}}')
        logged = []
        s = Settings(self.path, lambda kind, **f: logged.append(kind))
        real = os.fsync

        def full(fd):
            raise OSError(28, "No space left on device")
        os.fsync = full
        try:
            s.data["sound"]["volume"] = 50
            s.save()
            self.assertTrue(s.flush())
        finally:
            os.fsync = real
        self.assertEqual(logged, ["settings_error"])
        self.assertEqual(load(self.path)["sound"]["volume"], 35)
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["settings.json"])

    def test_a_broken_file_is_logged_and_replaced(self):
        self.write('{"sound": {"volu')
        logged = []
        s = Settings(self.path, lambda kind, **f: logged.append(kind))
        self.assertEqual(s.data, DEFAULTS)
        self.assertEqual(logged, ["settings_unreadable"])
        s.save()
        self.assertTrue(s.flush())
        self.assertEqual(load(self.path), DEFAULTS)


def runner(replies):
    def run(args, **kw):
        out = replies.get(tuple(args))
        if out is None:
            raise FileNotFoundError(args[0])
        return subprocess.CompletedProcess(args, out[0], out[1], "")
    return run


class About(unittest.TestCase):
    def test_throttled_bits(self):
        self.assertEqual(info.decode_throttled(0), {"now": [], "since_boot": []})
        self.assertEqual(info.decode_throttled(0x50005), {"now": ["under-voltage", "throttled"],
                                                         "since_boot": ["under-voltage", "throttled"]})
        self.assertEqual(info.decode_throttled(0x80000), {"now": [], "since_boot": ["soft temperature limit"]})

    def test_vcgencmd(self):
        run = runner({("vcgencmd", "get_throttled"): (0, "throttled=0x20002\n")})
        self.assertEqual(info.throttled(run), {"raw": "0x20002", "now": ["frequency capped"],
                                               "since_boot": ["frequency capped"]})
        self.assertIsNone(info.throttled(runner({})), "no vcgencmd off the Pi")

    def test_revisions(self):
        d = tempfile.mkdtemp(prefix="couchmix-rev-")
        with open(os.path.join(d, "REVISION"), "w") as f:
            f.write("11c2ae0f00ba-dirty\n")
        self.assertEqual(info.revision(d, runner({})), "11c2ae0f00ba-dirty")
        e = tempfile.mkdtemp(prefix="couchmix-rev-")
        run = runner({("git", "-C", e, "describe", "--always", "--dirty", "--abbrev=12"): (0, "8d7ccbd0a1b2\n")})
        self.assertEqual(info.revision(e, run), "8d7ccbd0a1b2")
        self.assertIsNone(info.revision(e, runner({})))

    def test_versions(self):
        d = tempfile.mkdtemp(prefix="couchmix-ver-")
        stamp = os.path.join(d, "couchmix-shim.stamp")
        model = os.path.join(d, "model")
        with open(stamp, "w") as f:
            f.write("440d811b6b0a882f3b1f892880e90ebb1c022fbc\n")
        with open(model, "wb") as f:
            f.write(b"Radxa ROCK 5C\x00")
        run = runner({("labwc", "--version"): (0, "labwc 0.8.4 (+xwayland +nls +rsvg +libsfdo)\n")})
        v = info.versions({"launcher": d}, stamp, run, model_path=model)
        self.assertEqual((v["runner"], v["labwc"], v["launcher"], v["model"]),
                         ("440d811b6b0a", "0.8.4", None, "Radxa ROCK 5C"))
        self.assertTrue(v["kernel"])

    def test_device_model(self):
        d = tempfile.mkdtemp(prefix="couchmix-model-")
        p = os.path.join(d, "model")
        with open(p, "wb") as f:
            f.write(b"Raspberry Pi 5 Model B Rev 1.0\x00\n")
        self.assertEqual(info.model_name(p), "Raspberry Pi 5 Model B Rev 1.0")
        with open(p, "wb") as f:
            f.write(b"\x00  \x00")
        self.assertIsNone(info.model_name(p, dmi=d))
        Path(d, "sys_vendor").write_text("MINISFORUM")
        Path(d, "product_name").write_text("UM780L Slim")
        self.assertEqual(info.model_name(p, dmi=d), "MINISFORUM UM780L Slim")
        Path(d, "sys_vendor").write_text("Default string")
        self.assertEqual(info.model_name(p, dmi=d), "UM780L Slim")
        Path(p).write_text("Radxa ROCK 5C")
        self.assertEqual(info.model_name(p, dmi=d), "Radxa ROCK 5C")

    def test_os_release(self):
        d = tempfile.mkdtemp(prefix="couchmix-os-")
        p = os.path.join(d, "os-release")
        with open(p, "w") as f:
            f.write('NAME="Debian GNU/Linux"\nPRETTY_NAME="Debian GNU/Linux 13 (trixie)"\n')
        self.assertEqual(info.os_name(p), "Debian GNU/Linux 13 (trixie)")
        self.assertIsNone(info.os_name(os.path.join(d, "none")))

    def test_console_id(self):
        d = tempfile.mkdtemp(prefix="couchmix-id-")
        p = os.path.join(d, "machine-id")
        with open(p, "w") as f:
            f.write("0123456789abcdef0123456789abcdef\n")
        self.assertEqual(info.console_id(p), "21a43c32dcb2")
        for text in ("", "\n", "uninitialized\n"):
            with open(p, "w") as f:
                f.write(text)
            self.assertIsNone(info.console_id(p), text)
        self.assertIsNone(info.console_id(os.path.join(d, "missing")))

    def test_uptime_and_temperature(self):
        d = tempfile.mkdtemp(prefix="couchmix-facts-")
        up, temp = os.path.join(d, "uptime"), os.path.join(d, "temp")
        with open(up, "w") as f:
            f.write("8123.45 31000.00\n")
        with open(temp, "w") as f:
            f.write("57350\n")
        self.assertEqual((info.uptime_s(up), info.temperature_c(temp, d)), (8123.45, 57.4))
        self.assertEqual((info.uptime_s(temp + "x"), info.temperature_c(up, d)), (None, None))
        for number, driver, value in ((0, "amdgpu", "53000"), (1, "k10temp", "42000")):
            chip = Path(d, f"hwmon{number}")
            chip.mkdir()
            (chip / "name").write_text(driver)
            (chip / "temp1_input").write_text(value)
        self.assertEqual(info.temperature_c(temp, d), 42.0)
        Path(d, "hwmon1/temp1_input").write_text("unavailable")
        self.assertEqual(info.temperature_c(temp, d), 53.0)


if __name__ == "__main__":
    unittest.main()
