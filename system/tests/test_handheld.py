#!/usr/bin/env python3
"""Unit tests for handheld hardware support in couchmix-system:
battery sysfs, internal panel backlight, hardware volume keys, and Service wiring.
"""

import argparse
import json
import os
import selectors
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from couchmix_system import device, handheld, service  # noqa: E402
from couchmix_system.settings import Settings  # noqa: E402
from couchmix_system.sound import Sink  # noqa: E402
from test_display import FakeRandr  # noqa: E402
from test_service import FakeAnnouncer, Lines  # noqa: E402
from test_sound import BT, FakeAudio  # noqa: E402


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read().strip()


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _key_mask(*codes):
    bits = 64 if sys.maxsize > 2**32 else 32
    top = max(codes) // bits
    words = [0] * (top + 1)
    for code in codes:
        words[code // bits] |= 1 << (code % bits)
    return " ".join(f"{w:x}" for w in reversed(words))


class BatteryTests(unittest.TestCase):
    def test_disabled_is_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(os.path.join(tmp, "battery", "type"), "Battery\n")
            _write(os.path.join(tmp, "battery", "capacity"), "72\n")
            bat = handheld.Battery(enabled=False, sys_root=tmp)
            self.assertFalse(bat.refresh())
            self.assertIsNone(bat.wire())

    def test_reads_battery_and_ignores_ac_and_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(os.path.join(tmp, "ac", "type"), "Mains\n")
            _write(os.path.join(tmp, "ac", "capacity"), "100\n")
            _write(os.path.join(tmp, "ac", "online"), "0\n")
            _write(os.path.join(tmp, "absent", "type"), "Battery\n")
            _write(os.path.join(tmp, "absent", "present"), "0\n")
            _write(os.path.join(tmp, "absent", "capacity"), "5\n")
            _write(os.path.join(tmp, "qcom-battery", "type"), "Battery\n")
            _write(os.path.join(tmp, "qcom-battery", "present"), "1\n")
            _write(os.path.join(tmp, "qcom-battery", "capacity"), "14\n")
            _write(os.path.join(tmp, "qcom-battery", "status"), "Discharging\n")

            bat = handheld.Battery(enabled=True, sys_root=tmp)
            self.assertTrue(bat.refresh())
            self.assertEqual(bat.wire(), {"percent": 14, "status": "discharging", "charging": False, "low": True,
                                          "plugged_in": False})
            self.assertFalse(bat.refresh())

            # Plugging in clears low even at 14%.
            _write(os.path.join(tmp, "qcom-battery", "status"), "Charging\n")
            _write(os.path.join(tmp, "ac", "online"), "1\n")
            self.assertTrue(bat.refresh())
            self.assertEqual(bat.wire(), {"percent": 14, "status": "charging", "charging": True, "low": False,
                                          "plugged_in": True})

            _write(os.path.join(tmp, "qcom-battery", "capacity"), "100\n")
            _write(os.path.join(tmp, "qcom-battery", "status"), "Full\n")
            self.assertTrue(bat.refresh())
            self.assertEqual(bat.wire(), {"percent": 100, "status": "full", "charging": True, "low": False,
                                          "plugged_in": True})
            self.assertFalse(bat.should_shutdown)

            # Topped up in its dock, then taken out of it.
            _write(os.path.join(tmp, "qcom-battery", "status"), "Not charging\n")
            self.assertTrue(bat.refresh())
            self.assertEqual((bat.wire()["charging"], bat.wire()["plugged_in"]), (False, True))
            _write(os.path.join(tmp, "ac", "online"), "0\n")
            self.assertTrue(bat.refresh())
            self.assertFalse(bat.wire()["plugged_in"])

    def test_a_failed_reading_is_no_news_for_a_minute(self):
        """In a dock whose TV is in standby, only its power says it's docked."""
        with tempfile.TemporaryDirectory() as tmp:
            capacity, online = os.path.join(tmp, "bat", "capacity"), os.path.join(tmp, "ac", "online")
            _write(os.path.join(tmp, "bat", "type"), "Battery\n")
            _write(os.path.join(tmp, "bat", "status"), "Not charging\n")
            _write(os.path.join(tmp, "ac", "type"), "Mains\n")
            now = [0.0]
            bat = handheld.Battery(enabled=True, sys_root=tmp, clock=lambda: now[0])
            _write(online, "1\n")
            _write(capacity, "80\n")
            bat.refresh()
            before = bat.wire()
            self.assertTrue(before["plugged_in"])
            for path in (online, capacity):
                with open(path) as f:
                    said = f.read()
                _write(path, "")
                now[0] += 15
                self.assertFalse(bat.refresh())
                self.assertEqual(bat.wire(), before)
                _write(path, said)
                now[0] += 15
                self.assertFalse(bat.refresh())

            # Silent for longer, asleep or not, it isn't known any more.
            _write(capacity, "")
            now[0] += 59
            self.assertFalse(bat.refresh())
            now[0] += 1
            self.assertTrue(bat.refresh())
            self.assertIsNone(bat.wire())

    def test_critical_shutdown_requires_sustained_polls_and_cancels_on_charge(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(os.path.join(tmp, "battery", "type"), "Battery\n")
            _write(os.path.join(tmp, "battery", "present"), "1\n")
            _write(os.path.join(tmp, "battery", "capacity"), "5\n")
            _write(os.path.join(tmp, "battery", "status"), "Discharging\n")

            bat = handheld.Battery(enabled=True, sys_root=tmp)
            bat.refresh()
            self.assertFalse(bat.should_shutdown, "single dip must not trigger immediate shutdown")
            bat.refresh()
            self.assertTrue(bat.should_shutdown, "two consecutive critical discharging polls trigger shutdown")

            # Plugging in clears the shutdown condition immediately.
            _write(os.path.join(tmp, "battery", "status"), "Charging\n")
            bat.refresh()
            self.assertFalse(bat.should_shutdown)

    def test_ignores_device_scoped_controller_batteries(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Gamepad supplies sort before qcom-battmgr-bat and must never be
            # read as the handheld's system battery or trigger critical poweroff.
            for pad in ("hid-98:7a:14:00:00:02-battery", "ps-controller-battery-a0:ab:51:00:00:01"):
                _write(os.path.join(tmp, pad, "type"), "Battery\n")
                _write(os.path.join(tmp, pad, "present"), "1\n")
                _write(os.path.join(tmp, pad, "scope"), "Device\n")
                _write(os.path.join(tmp, pad, "capacity"), "5\n")
                _write(os.path.join(tmp, pad, "status"), "Discharging\n")
            _write(os.path.join(tmp, "qcom-battmgr-bat", "type"), "Battery\n")
            _write(os.path.join(tmp, "qcom-battmgr-bat", "present"), "1\n")
            _write(os.path.join(tmp, "qcom-battmgr-bat", "scope"), "System\n")
            _write(os.path.join(tmp, "qcom-battmgr-bat", "capacity"), "82\n")
            _write(os.path.join(tmp, "qcom-battmgr-bat", "status"), "Charging\n")

            bat = handheld.Battery(enabled=True, sys_root=tmp)
            bat.refresh()
            bat.refresh()
            self.assertEqual(bat.wire(), {"percent": 82, "status": "charging", "charging": True, "low": False,
                                          "plugged_in": False})
            self.assertFalse(bat.should_shutdown)

    def test_device_scoped_battery_alone_reports_no_system_battery(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(os.path.join(tmp, "ps-controller-battery-a0:ab:51:00:00:01", "type"), "Battery\n")
            _write(os.path.join(tmp, "ps-controller-battery-a0:ab:51:00:00:01", "present"), "1\n")
            _write(os.path.join(tmp, "ps-controller-battery-a0:ab:51:00:00:01", "scope"), "Device\n")
            _write(os.path.join(tmp, "ps-controller-battery-a0:ab:51:00:00:01", "capacity"), "5\n")
            _write(os.path.join(tmp, "ps-controller-battery-a0:ab:51:00:00:01", "status"), "Discharging\n")

            bat = handheld.Battery(enabled=True, sys_root=tmp)
            bat.refresh()
            bat.refresh()
            self.assertIsNone(bat.wire())
            self.assertFalse(bat.should_shutdown)

    def test_prefers_system_scoped_battery_over_unscoped_supply(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(os.path.join(tmp, "aaa-unscoped-bat", "type"), "Battery\n")
            _write(os.path.join(tmp, "aaa-unscoped-bat", "present"), "1\n")
            _write(os.path.join(tmp, "aaa-unscoped-bat", "capacity"), "10\n")
            _write(os.path.join(tmp, "aaa-unscoped-bat", "status"), "Discharging\n")
            _write(os.path.join(tmp, "qcom-battmgr-bat", "type"), "Battery\n")
            _write(os.path.join(tmp, "qcom-battmgr-bat", "present"), "1\n")
            _write(os.path.join(tmp, "qcom-battmgr-bat", "scope"), "System\n")
            _write(os.path.join(tmp, "qcom-battmgr-bat", "capacity"), "67\n")
            _write(os.path.join(tmp, "qcom-battmgr-bat", "status"), "Discharging\n")

            bat = handheld.Battery(enabled=True, sys_root=tmp)
            bat.refresh()
            self.assertEqual(bat.wire(), {"percent": 67, "status": "discharging", "charging": False, "low": False,
                                          "plugged_in": False})


class BacklightTests(unittest.TestCase):
    def test_scaling_persistence_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            bl_dir = os.path.join(tmp, "backlight", "ae96000.dsi.0")
            _write(os.path.join(bl_dir, "max_brightness"), "3413\n")
            _write(os.path.join(bl_dir, "brightness"), "2400\n")
            settings_path = os.path.join(tmp, "settings.json")
            log = lambda *a, **k: None
            settings = Settings(settings_path, log)

            bl = handheld.Backlight(settings, log, enabled=True, sys_root=os.path.join(tmp, "backlight"))
            self.assertTrue(bl.refresh(apply_saved=True))
            self.assertEqual(bl.wire(), {"percent": 70, "writable": True})

            ok, err = bl.step(-2)
            self.assertTrue(ok)
            self.assertIsNone(err)
            self.assertEqual(bl.percent, 60)
            self.assertEqual(settings.data["display"]["brightness"], 60)
            raw_60 = int(_read(os.path.join(bl_dir, "brightness")))
            self.assertGreaterEqual(raw_60, 100)
            self.assertLessEqual(raw_60, 3413)

            # Clamps at safe floor (5% -> raw 100) and ceiling (100% -> raw 3413).
            ok, _ = bl.set_percent(0)
            self.assertTrue(ok)
            self.assertEqual(bl.percent, 5)
            self.assertEqual(int(_read(os.path.join(bl_dir, "brightness"))), 100)

            ok, _ = bl.set_percent(120)
            self.assertTrue(ok)
            self.assertEqual(bl.percent, 100)
            self.assertEqual(int(_read(os.path.join(bl_dir, "brightness"))), 3413)

            # Saved brightness restores on a new Backlight instance.
            bl.set_percent(45)
            settings.flush()
            _write(os.path.join(bl_dir, "brightness"), "3000\n")
            settings2 = Settings(settings_path, log)
            bl2 = handheld.Backlight(settings2, log, enabled=True, sys_root=os.path.join(tmp, "backlight"))
            self.assertTrue(bl2.refresh(apply_saved=True))
            self.assertEqual(bl2.percent, 45)
            self.assertLess(int(_read(os.path.join(bl_dir, "brightness"))), 2000)

    def test_disabled_or_missing_is_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(os.path.join(tmp, "settings.json"), lambda *a, **k: None)
            bl = handheld.Backlight(settings, lambda *a, **k: None, enabled=False, sys_root=tmp)
            self.assertFalse(bl.refresh(apply_saved=True))
            self.assertIsNone(bl.wire())
            ok, err = bl.step(1)
            self.assertFalse(ok)
            self.assertTrue(err)


class VolumeKeysTests(unittest.TestCase):
    def test_bluetooth_and_avrcp_are_not_chassis_buttons(self):
        with tempfile.TemporaryDirectory() as tmp:
            node = os.path.join(tmp, "event6", "device")
            _write(os.path.join(node, "capabilities", "key"), _key_mask(28, 103, 105, 106, 108, 114, 115))
            for bus, name in (("0005", "Headset"), ("0006", "Headset (AVRCP)"), ("0005", "Headset (AVRCP)")):
                _write(os.path.join(node, "id", "bustype"), bus + "\n")
                _write(os.path.join(node, "name"), name + "\n")
                self.assertFalse(handheld.is_volume_key_device("event6", tmp), (bus, name))

    def test_capability_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Odin 2 Portal exact masks: pmic_resin (Vol-) and gpio-keys (Vol+).
            _write(os.path.join(tmp, "event1", "device", "capabilities", "key"), "4000000000000 0\n")
            _write(os.path.join(tmp, "event3", "device", "capabilities", "key"), "8000000000000 0\n")
            # Power button only (KEY_POWER=116): ignored.
            _write(os.path.join(tmp, "event0", "device", "capabilities", "key"), _key_mask(116) + "\n")
            # Keyboard with media keys: rejected because it has letter keys.
            _write(os.path.join(tmp, "event4", "device", "capabilities", "key"),
                   _key_mask(16, 17, 114, 115) + "\n")
            # Gamepad with volume key: rejected because of BTN_GAMEPAD (304).
            _write(os.path.join(tmp, "event5", "device", "capabilities", "key"),
                   _key_mask(115, 304) + "\n")

            self.assertFalse(handheld.is_volume_key_device("event0", tmp))
            self.assertTrue(handheld.is_volume_key_device("event1", tmp))
            self.assertTrue(handheld.is_volume_key_device("event3", tmp))
            self.assertFalse(handheld.is_volume_key_device("event4", tmp))
            self.assertFalse(handheld.is_volume_key_device("event5", tmp))

    def test_evdev_event_decoding(self):
        steps = []
        vk = handheld.VolumeKeys(steps.append, lambda *a, **k: None, enabled=True)
        sel = selectors.DefaultSelector()
        r_fd, w_fd = os.pipe()
        os.set_blocking(r_fd, False)
        vk.fds[r_fd] = "/dev/input/event3"
        sel.register(r_fd, selectors.EVENT_READ, ("volkey", r_fd))
        try:
            # Press Vol+ (1), repeat Vol+ (2), release Vol+ (0 - ignored), unrelated key (ignored).
            payload = (
                handheld.INPUT_EVENT.pack(1, 0, handheld.EV_KEY, handheld.KEY_VOLUMEUP, 1)
                + handheld.INPUT_EVENT.pack(1, 100, handheld.EV_KEY, handheld.KEY_VOLUMEUP, 2)
                + handheld.INPUT_EVENT.pack(1, 200, handheld.EV_KEY, handheld.KEY_VOLUMEUP, 0)
                + handheld.INPUT_EVENT.pack(1, 300, handheld.EV_KEY, 116, 1)
            )
            os.write(w_fd, payload)
            vk.handle_read(r_fd, sel)
            self.assertEqual(steps, [2])

            os.write(w_fd, handheld.INPUT_EVENT.pack(2, 0, handheld.EV_KEY, handheld.KEY_VOLUMEDOWN, 1))
            vk.handle_read(r_fd, sel)
            self.assertEqual(steps, [2, -1])
        finally:
            vk.close(sel)
            sel.close()
            os.close(w_fd)

    def test_hold_to_repeat_and_release_cancels(self):
        steps = []
        scheduled = []
        vk = handheld.VolumeKeys(steps.append, lambda *a, **k: None, enabled=True,
                                 after=lambda delay, fn: scheduled.append((delay, fn)))
        sel = selectors.DefaultSelector()
        r_fd, w_fd = os.pipe()
        os.set_blocking(r_fd, False)
        vk.fds[r_fd] = "/dev/input/event3"
        sel.register(r_fd, selectors.EVENT_READ, ("volkey", r_fd))
        try:
            # Press Vol+ without releasing: immediate step + initial delay timer armed.
            os.write(w_fd, handheld.INPUT_EVENT.pack(1, 0, handheld.EV_KEY, handheld.KEY_VOLUMEUP, 1))
            vk.handle_read(r_fd, sel)
            self.assertEqual(steps, [1])
            self.assertEqual(len(scheduled), 1)
            self.assertEqual(scheduled[0][0], handheld.VOLUME_REPEAT_DELAY_S)

            # Fire initial delay tick -> repeats and schedules steady cadence.
            _, fn1 = scheduled.pop(0)
            fn1()
            self.assertEqual(steps, [1, 1])
            self.assertEqual(len(scheduled), 1)
            self.assertEqual(scheduled[0][0], handheld.VOLUME_REPEAT_EVERY_S)

            # Fire steady repeat tick -> steps again.
            _, fn2 = scheduled.pop(0)
            fn2()
            self.assertEqual(steps, [1, 1, 1])
            self.assertEqual(len(scheduled), 1)

            # Release Vol+ -> pending repeat timer becomes a no-op.
            os.write(w_fd, handheld.INPUT_EVENT.pack(2, 0, handheld.EV_KEY, handheld.KEY_VOLUMEUP, 0))
            vk.handle_read(r_fd, sel)
            _, stale = scheduled.pop(0)
            stale()
            self.assertEqual(steps, [1, 1, 1])
            self.assertEqual(scheduled, [])

            # Kernel EV_REP (value=2) is ignored when timer repeat is active (no double stepping).
            os.write(w_fd, handheld.INPUT_EVENT.pack(3, 0, handheld.EV_KEY, handheld.KEY_VOLUMEDOWN, 1))
            os.write(w_fd, handheld.INPUT_EVENT.pack(3, 1, handheld.EV_KEY, handheld.KEY_VOLUMEDOWN, 2))
            vk.handle_read(r_fd, sel)
            self.assertEqual(steps, [1, 1, 1, -1])
            # Closing cancels any held repeat.
            vk.close(sel)
            for _, fn in scheduled:
                fn()
            self.assertEqual(steps, [1, 1, 1, -1])
        finally:
            vk.close(sel)
            sel.close()
            os.close(w_fd)

    def test_a_key_stuck_down_stops_counting(self):
        """Squeezed in a bag it would keep the console awake for good."""
        steps, scheduled = [], []
        vk = handheld.VolumeKeys(steps.append, lambda *a, **k: None, enabled=True,
                                 after=lambda delay, fn: scheduled.append(fn))
        for _ in range(2):  # and let go, it works as before
            vk.held = {(3, handheld.KEY_VOLUMEDOWN): -1}
            vk._arm_repeat(handheld.VOLUME_REPEAT_DELAY_S)
            for _ in range(100):
                if scheduled:
                    scheduled.pop(0)()
            self.assertEqual((steps, scheduled), ([-1] * 20, []))
            steps.clear()


class HandheldServiceTests(unittest.TestCase):
    @staticmethod
    def paused_supervisor(svc):
        svc.sup_state = "paused"
        sent = []

        def fake_to_sup(**msg):
            sent.append(msg)
            if msg.get("cmd") == "quit":
                svc.after(0, lambda: svc.handle_sup({"event": "state", "state": "idle"}))
            elif "sleep_request" in msg:
                reply = {"reply_to": "parental_lock", "ok": True,
                         "sleep_request": msg["sleep_request"], "wait_for_idle": False}
                svc.after(0, lambda: svc.handle_sup(reply))
            return True

        svc.to_sup = fake_to_sup
        return sent

    def test_service_exposes_battery_brightness_and_volume_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            ps_dir = os.path.join(tmp, "power_supply")
            _write(os.path.join(ps_dir, "battery", "type"), "Battery\n")
            _write(os.path.join(ps_dir, "battery", "present"), "1\n")
            _write(os.path.join(ps_dir, "battery", "capacity"), "84\n")
            _write(os.path.join(ps_dir, "battery", "status"), "Discharging\n")

            bl_dir = os.path.join(tmp, "backlight")
            _write(os.path.join(bl_dir, "ae96000.dsi.0", "max_brightness"), "3413\n")
            _write(os.path.join(bl_dir, "ae96000.dsi.0", "brightness"), "2400\n")

            args = argparse.Namespace(
                listen=os.path.join(tmp, "system.sock"),
                socket=os.path.join(tmp, "sup.sock"),
                results=os.path.join(tmp, "results"),
                settings=os.path.join(tmp, "settings.json"),
                wlr_randr="wlr-randr",
                wlopm="wlopm",
                drm=os.path.join(tmp, "no-drm"),
                kernel_cmdline=os.path.join(tmp, "no-cmdline"),
                power_supply=ps_dir,
                backlight=bl_dir,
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

            profile = device.profile_for("odin2portal")
            speaker = Sink(55, "alsa_output.platform-sound.HiFi__Speaker__sink",
                           "Built-in Audio Speaker", "Audio")
            audio = FakeAudio([speaker], default=speaker.name)
            run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", "")
            with patch.object(service, "load_profile", return_value=profile):
                svc = service.Service(args, randr=FakeRandr("samsung-4k30"), audio=audio,
                                      run=run, announcer=FakeAnnouncer())
            s_r, s_w = socket.socketpair()
            s_r.setblocking(False)
            r_fd = s_r.detach()
            ready = threading.Event()

            def run_svc():
                try:
                    svc.start()
                    svc.volkeys.fds[r_fd] = "/dev/input/event3"
                    svc.sel.register(r_fd, selectors.EVENT_READ, ("volkey", r_fd))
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
                self.assertEqual(first["battery"],
                                 {"percent": 84, "status": "discharging", "charging": False, "low": False,
                                  "plugged_in": False})
                self.assertEqual(first["display"]["brightness"], {"percent": 70, "writable": True})
                self.assertTrue(first["device"]["input"]["builtin_pad"])
                self.assertTrue(first["device"]["audio"]["bluetooth"])
                self.assertEqual(first["sound"]["output_kind"], "builtin")
                self.assertNotIn("key_seq", first["sound"])

                # Adjust brightness via command.
                rep = cli.call("brightness", step=-2)
                self.assertEqual(rep, {"ok": True, "percent": 60, "reply_to": "brightness"})
                ev = cli.state(lambda m: m["display"].get("brightness", {}).get("percent") == 60)
                self.assertIsNotNone(ev)

                # Reject invalid brightness args.
                bad = cli.call("brightness", step=True)
                self.assertFalse(bad["ok"])

                # Physical volume key press updates PipeWire volume and increments key_seq.
                s_w.sendall(b"".join(handheld.INPUT_EVENT.pack(1, 0, handheld.EV_KEY, handheld.KEY_VOLUMEUP, v)
                                    for v in (1, 0)))
                ev = cli.wait(lambda m: m.get("event") == "system" and m["sound"].get("key_seq") == 1)
                self.assertIsNotNone(ev)
                self.assertEqual(ev["sound"]["volume"], 85)

                # Chassis buttons and the launcher both follow the active output.
                audio.levels[BT.id] = [100, False]
                audio.sinks.append(BT)
                svc.after(0, svc.sync_sound)
                ev = cli.state(lambda m: m["sound"]["output_kind"] == "bluetooth")
                self.assertEqual(ev["sound"]["volume"], 50)
                s_w.sendall(b"".join(handheld.INPUT_EVENT.pack(2, 0, handheld.EV_KEY, handheld.KEY_VOLUMEDOWN, v)
                                    for v in (1, 0)))
                ev = cli.state(lambda m: m["sound"].get("key_seq") == 2)
                self.assertEqual(ev["sound"]["volume"], 45)
                self.assertTrue(cli.call("mute")["muted"])
                self.assertEqual(audio.levels[BT.id], [45, True])
                audio.sinks.remove(BT)
                del audio.levels[BT.id]
                # Volume Down can precede the next PipeWire monitor refresh.
                s_w.sendall(b"".join(handheld.INPUT_EVENT.pack(3, 0, handheld.EV_KEY, handheld.KEY_VOLUMEDOWN, v)
                                    for v in (1, 0)))
                ev = cli.state(lambda m: m["sound"].get("key_seq") == 3)
                self.assertEqual(ev["sound"]["output_kind"], "builtin")
                self.assertEqual(audio.levels[speaker.id], [80, False])
                self.assertEqual(svc.settings.data["sound"]["bluetooth"], {"volume": 45, "muted": True})

                # Sustained critical discharging battery triggers clean poweroff (dry-run in test).
                _write(os.path.join(ps_dir, "battery", "capacity"), "4\n")
                _write(os.path.join(ps_dir, "battery", "status"), "Discharging\n")
                svc.after(0, svc.battery_poll)
                ev = cli.wait(lambda m: m.get("event") == "system" and m.get("battery", {}).get("percent") == 4)
                self.assertIsNotNone(ev)
                self.assertIsNone(ev["power"])
                svc.after(0, svc.battery_poll)
                ev = cli.wait(lambda m: m.get("event") == "system"
                              and (m.get("power") or {}).get("action") == "poweroff")
                self.assertIsNotNone(ev)
                cli.close()
            finally:
                svc.request_stop()
                th.join(5.0)
                s_w.close()

    def test_idle_power_commands_and_handheld_suspend_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            bl_dir = os.path.join(tmp, "backlight")
            _write(os.path.join(bl_dir, "ae96000.dsi.0", "max_brightness"), "3413\n")
            _write(os.path.join(bl_dir, "ae96000.dsi.0", "brightness"), "2400\n")

            args = argparse.Namespace(
                listen=os.path.join(tmp, "system.sock"),
                socket=os.path.join(tmp, "sup.sock"),
                results=os.path.join(tmp, "results"),
                settings=os.path.join(tmp, "settings.json"),
                wlr_randr="wlr-randr",
                wlopm="wlopm",
                drm=os.path.join(tmp, "no-drm"),
                kernel_cmdline=os.path.join(tmp, "no-cmdline"),
                power_supply=os.path.join(tmp, "no-ps"),
                backlight=bl_dir,
                input_dir=os.path.join(tmp, "no-input"),
                sys_input=os.path.join(tmp, "no-sys-input"),
                power_dry_run=False,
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

            cmds = []
            offset = [0.0]

            def fake_run(cmd, **kw):
                cmds.append(list(cmd))
                if cmd and cmd[0] == "wlopm":
                    if len(cmd) == 1:
                        return subprocess.CompletedProcess(cmd, 0, "HDMI-A-1 on\n", "")
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                if cmd and cmd[0] == "systemctl" and "suspend" in cmd:
                    # Simulate kernel waking after 5s of suspend.
                    offset[0] += 5.0
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            profile = device.profile_for("odin2portal")
            self.assertTrue(profile["power"]["can_suspend"])
            audio = FakeAudio([Sink(55, "alsa_output.speaker", "Speaker", "Audio")], default="alsa_output.speaker")
            with patch.object(service, "load_profile", return_value=profile):
                svc = service.Service(args, randr=FakeRandr("samsung-4k30"), audio=audio,
                                      run=fake_run, announcer=FakeAnnouncer(),
                                      boot_offset=lambda: offset[0])
            ready = threading.Event()

            def run_svc():
                try:
                    svc.start()
                    ready.set()
                    while svc.running:
                        svc.step(0.02)
                finally:
                    ready.set()
                    svc.close()

            th = threading.Thread(target=run_svc, daemon=True)
            th.start()
            self.assertTrue(ready.wait(5.0))
            try:
                cli = Lines(args.listen)
                first = cli.wait(lambda m: m.get("event") == "system")
                self.assertTrue(first["device"]["power"]["can_suspend"])
                self.assertEqual(first["idle_power"], {"sleep_s": 900, "poweroff_s": 0})

                # Set auto sleep and auto poweroff, validate bad values, verify persistence.
                self.assertEqual(cli.call("set_auto_sleep", seconds=1800),
                                 {"ok": True, "seconds": 1800, "reply_to": "set_auto_sleep"})
                self.assertEqual(cli.call("set_auto_poweroff", seconds=14400),
                                 {"ok": True, "seconds": 14400, "reply_to": "set_auto_poweroff"})
                timers = {"sleep_s": 1800, "poweroff_s": 14400}
                ev = cli.state(lambda m: m["idle_power"] == timers)
                self.assertIsNotNone(ev)
                self.assertFalse(cli.call("set_auto_sleep", seconds=5)["ok"])
                self.assertFalse(cli.call("set_auto_poweroff", seconds=True)["ok"])
                self.assertEqual(cli.call("status")["idle_power"], timers)
                self.assertTrue(svc.settings.flush())
                with open(args.settings) as f:
                    self.assertEqual(json.load(f)["power"], timers)
                self.assertTrue(cli.call("set_auto_poweroff", seconds=0)["ok"])
                self.assertEqual(cli.call("status")["idle_power"]["poweroff_s"], 0)

                # Suspend with a paused game in memory: does not quit the game, blanks display,
                # calls systemctl suspend, detects boottime jump, restores display & increments resume_seq.
                sup_sent = self.paused_supervisor(svc)
                r = cli.call("power", action="suspend")
                self.assertEqual(r, {"ok": True, "reply_to": "power"})
                resumed = cli.wait(lambda m: m.get("event") == "system"
                                   and m.get("idle_power", {}).get("resume_seq") == 1
                                   and m.get("power") is None)
                self.assertIsNotNone(resumed)
                self.assertEqual(sup_sent, [{"cmd": "parental_lock", "reason": "sleep", "sleep_request": 1},
                                            {"cmd": "parental_lock", "reason": "sleep"}],
                                 "lock before and after suspend without closing the paused game")
                self.assertEqual(resumed["display"]["screen"]["power"], "on")
                self.assertIn(["wlopm", "--off", "HDMI-A-1"], cmds)
                self.assertIn(["systemctl", "--no-ask-password", "suspend"], cmds)
                self.assertIn(["wlopm", "--on", "HDMI-A-1"], cmds)
                cli.close()
            finally:
                svc.request_stop()
                th.join(5.0)

    def test_suspend_refused_on_non_suspendable_console(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = argparse.Namespace(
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
            profile = device.profile_for("pi5")
            self.assertFalse(profile["power"]["can_suspend"])
            audio = FakeAudio([Sink(55, "alsa_output.hdmi", "HDMI", "Audio")], default="alsa_output.hdmi")
            with patch.object(service, "load_profile", return_value=profile):
                svc = service.Service(args, randr=FakeRandr("samsung-4k30"), audio=audio,
                                      run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", ""),
                                      announcer=FakeAnnouncer())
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
                cli.wait(lambda m: m.get("event") == "system")
                r = cli.call("power", action="suspend")
                self.assertFalse(r["ok"])
                self.assertIn("doesn't support sleep", r["error"])
                cli.close()
            finally:
                svc.request_stop()
                th.join(5.0)

    def test_rtc_battery_check_resuspends_silently_then_powers_off_when_low(self):
        with tempfile.TemporaryDirectory() as tmp:
            ps_dir = os.path.join(tmp, "power_supply")
            _write(os.path.join(ps_dir, "battery", "type"), "Battery\n")
            _write(os.path.join(ps_dir, "battery", "present"), "1\n")
            _write(os.path.join(ps_dir, "battery", "capacity"), "60\n")
            _write(os.path.join(ps_dir, "battery", "status"), "Discharging\n")

            rtc_dir = os.path.join(tmp, "rtc0")
            epoch = [1700000000]
            _write(os.path.join(rtc_dir, "since_epoch"), f"{epoch[0]}\n")
            _write(os.path.join(rtc_dir, "wakealarm"), "\n")

            args = argparse.Namespace(
                listen=os.path.join(tmp, "system.sock"),
                socket=os.path.join(tmp, "sup.sock"),
                results=os.path.join(tmp, "results"),
                settings=os.path.join(tmp, "settings.json"),
                wlr_randr="wlr-randr",
                wlopm="wlopm",
                drm=os.path.join(tmp, "no-drm"),
                kernel_cmdline=os.path.join(tmp, "no-cmdline"),
                power_supply=ps_dir,
                rtc_dir=rtc_dir,
                backlight=os.path.join(tmp, "no-bl"),
                input_dir=os.path.join(tmp, "no-input"),
                sys_input=os.path.join(tmp, "no-sys-input"),
                power_dry_run=False,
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

            cmds = []
            offset = [0.0]
            suspend_count = [0]

            def fake_run(cmd, **kw):
                cmds.append(list(cmd))
                if cmd and cmd[0] == "wlopm":
                    if len(cmd) == 1:
                        return subprocess.CompletedProcess(cmd, 0, "HDMI-A-1 on\n", "")
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                if cmd and cmd[0] == "systemctl" and "suspend" in cmd:
                    suspend_count[0] += 1
                    armed = int(_read(os.path.join(rtc_dir, "wakealarm")))
                    # Advance RTC to the alarm and clear wakealarm (simulating kernel RTC wake).
                    epoch[0] = armed
                    _write(os.path.join(rtc_dir, "since_epoch"), f"{epoch[0]}\n")
                    _write(os.path.join(rtc_dir, "wakealarm"), "\n")
                    offset[0] += 3600.0
                    # On the second silent wake, battery has reached the 8% cutoff.
                    if suspend_count[0] == 2:
                        _write(os.path.join(ps_dir, "battery", "capacity"), "8\n")
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            profile = device.profile_for("odin2portal")
            audio = FakeAudio([Sink(55, "alsa_output.speaker", "Speaker", "Audio")], default="alsa_output.speaker")
            with patch.object(service, "load_profile", return_value=profile):
                svc = service.Service(args, randr=FakeRandr("samsung-4k30"), audio=audio,
                                      run=fake_run, announcer=FakeAnnouncer(),
                                      boot_offset=lambda: offset[0],
                                      sleep_check_s=lambda st: 3600,
                                      sleep_settle_s=0.05)
            ready = threading.Event()

            def run_svc():
                try:
                    svc.start()
                    ready.set()
                    while svc.running:
                        svc.step(0.02)
                finally:
                    ready.set()
                    svc.close()

            th = threading.Thread(target=run_svc, daemon=True)
            th.start()
            self.assertTrue(ready.wait(5.0))
            try:
                cli = Lines(args.listen)
                cli.wait(lambda m: m.get("event") == "system")
                sup_sent = self.paused_supervisor(svc)
                self.assertEqual(cli.call("power", action="suspend"), {"ok": True, "reply_to": "power"})

                # First RTC wake (60%) silently re-suspends; second RTC wake (8%) cleanly quits paused
                # game and triggers poweroff — never turning the display on or incrementing resume_seq.
                ev = cli.wait(lambda m: m.get("event") == "system"
                              and (m.get("power") or {}).get("action") == "poweroff"
                              and (m.get("power") or {}).get("state") == "going")
                self.assertIsNotNone(ev)
                self.assertEqual(suspend_count[0], 2)
                self.assertEqual(sup_sent, [{"cmd": "parental_lock", "reason": "sleep", "sleep_request": 1},
                                            {"cmd": "parental_lock", "reason": "sleep", "sleep_request": 2},
                                            {"cmd": "quit"}],
                                 "each sleep locks access, then the game saves and closes before poweroff")
                self.assertIn(["systemctl", "--no-ask-password", "poweroff"], cmds)
                self.assertNotIn(["wlopm", "--on", "HDMI-A-1"], cmds, "screen stayed off during silent wakes")
                self.assertNotIn("resume_seq", ev["idle_power"])
                cli.close()
            finally:
                svc.request_stop()
                th.join(5.0)

    def test_user_wake_before_rtc_alarm_clears_alarm_and_wakes_screen(self):
        with tempfile.TemporaryDirectory() as tmp:
            ps_dir = os.path.join(tmp, "power_supply")
            _write(os.path.join(ps_dir, "battery", "type"), "Battery\n")
            _write(os.path.join(ps_dir, "battery", "present"), "1\n")
            _write(os.path.join(ps_dir, "battery", "capacity"), "80\n")
            _write(os.path.join(ps_dir, "battery", "status"), "Discharging\n")

            rtc_dir = os.path.join(tmp, "rtc0")
            _write(os.path.join(rtc_dir, "since_epoch"), "1700000000\n")
            _write(os.path.join(rtc_dir, "wakealarm"), "\n")

            args = argparse.Namespace(
                listen=os.path.join(tmp, "system.sock"),
                socket=os.path.join(tmp, "sup.sock"),
                results=os.path.join(tmp, "results"),
                settings=os.path.join(tmp, "settings.json"),
                wlr_randr="wlr-randr",
                wlopm="wlopm",
                drm=os.path.join(tmp, "no-drm"),
                kernel_cmdline=os.path.join(tmp, "no-cmdline"),
                power_supply=ps_dir,
                rtc_dir=rtc_dir,
                backlight=os.path.join(tmp, "no-bl"),
                input_dir=os.path.join(tmp, "no-input"),
                sys_input=os.path.join(tmp, "no-sys-input"),
                power_dry_run=False,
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

            cmds = []
            offset = [0.0]

            def fake_run(cmd, **kw):
                cmds.append(list(cmd))
                if cmd and cmd[0] == "wlopm":
                    if len(cmd) == 1:
                        return subprocess.CompletedProcess(cmd, 0, "HDMI-A-1 on\n", "")
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                if cmd and cmd[0] == "systemctl" and "suspend" in cmd:
                    # User wakes the device after 120 s (well before the 14400 s RTC alarm).
                    _write(os.path.join(rtc_dir, "since_epoch"), "1700000120\n")
                    offset[0] += 120.0
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            profile = device.profile_for("odin2portal")
            audio = FakeAudio([Sink(55, "alsa_output.speaker", "Speaker", "Audio")], default="alsa_output.speaker")
            with patch.object(service, "load_profile", return_value=profile):
                svc = service.Service(args, randr=FakeRandr("samsung-4k30"), audio=audio,
                                      run=fake_run, announcer=FakeAnnouncer(),
                                      boot_offset=lambda: offset[0])
            ready = threading.Event()

            def run_svc():
                try:
                    svc.start()
                    ready.set()
                    while svc.running:
                        svc.step(0.02)
                finally:
                    ready.set()
                    svc.close()

            th = threading.Thread(target=run_svc, daemon=True)
            th.start()
            self.assertTrue(ready.wait(5.0))
            try:
                cli = Lines(args.listen)
                cli.wait(lambda m: m.get("event") == "system")
                self.assertEqual(cli.call("power", action="suspend"), {"ok": True, "reply_to": "power"})
                resumed = cli.wait(lambda m: m.get("event") == "system"
                                   and m.get("idle_power", {}).get("resume_seq") == 1
                                   and m.get("power") is None)
                self.assertIsNotNone(resumed)
                self.assertEqual(_read(os.path.join(rtc_dir, "wakealarm")), "0")
                self.assertIn(["wlopm", "--on", "HDMI-A-1"], cmds)
                cli.close()
            finally:
                svc.request_stop()
                th.join(5.0)


class WakeAlarmTests(unittest.TestCase):
    def test_intervals_and_arm_clear_fired(self):
        self.assertEqual(handheld.sleep_check_interval({"percent": 80, "charging": False}),
                         handheld.SLEEP_CHECK_HIGH_S)
        self.assertEqual(handheld.sleep_check_interval({"percent": 10, "charging": True}),
                         handheld.SLEEP_CHECK_HIGH_S)
        self.assertEqual(handheld.sleep_check_interval({"percent": 25, "charging": False}),
                         handheld.SLEEP_CHECK_MED_S)
        self.assertEqual(handheld.sleep_check_interval({"percent": 15, "charging": False}),
                         handheld.SLEEP_CHECK_LOW_S)

        with tempfile.TemporaryDirectory() as tmp:
            _write(os.path.join(tmp, "since_epoch"), "1000\n")
            _write(os.path.join(tmp, "wakealarm"), "\n")
            wa = handheld.WakeAlarm(enabled=True, rtc_dir=tmp)
            target = wa.arm(600)
            self.assertEqual(target, 1600)
            self.assertEqual(wa.read(), 1600)
            self.assertFalse(wa.fired(target), "not reached yet")
            _write(os.path.join(tmp, "since_epoch"), "1601\n")
            self.assertFalse(wa.fired(target), "alarm still set means it did not fire")
            _write(os.path.join(tmp, "wakealarm"), "\n")
            self.assertTrue(wa.fired(target))
            self.assertTrue(wa.clear())
            self.assertEqual(wa.read(), 0)

        # Disabled or missing rtc_dir degrades cleanly to no-op.
        self.assertIsNone(handheld.WakeAlarm(enabled=False).arm(60))
        self.assertIsNone(handheld.WakeAlarm(enabled=True, rtc_dir="/no/such/rtc").arm(60))


def _fake_interrupts(pwrkey_cpu0=0, pwrkey_cpu1=0, glink_count=1000):
    return (
        "           CPU0       CPU1       CPU2       CPU3\n"
        f" 33:   {pwrkey_cpu0:8d}   {pwrkey_cpu1:8d}          0          0 pmic_arb 20382256 Edge      pmic_pwrkey\n"
        f"180:          0          0          0          0 pmic_arb 102826547 Edge      pm8xxx_rtc_alarm\n"
        f"249: {glink_count:10d}          0          0          0     ipcc 196608 Edge      glink-smem\n"
    )


class WakeGuardTests(unittest.TestCase):
    def test_snapshot_and_classify_triggers(self):
        with tempfile.TemporaryDirectory() as tmp:
            irqs_path = os.path.join(tmp, "interrupts")
            ps_dir = os.path.join(tmp, "power_supply")
            drm_dir = os.path.join(tmp, "drm")
            _write(irqs_path, _fake_interrupts(0, 0, 1000))
            _write(os.path.join(ps_dir, "battery", "type"), "Battery\n")
            _write(os.path.join(ps_dir, "qcom-battmgr-usb", "type"), "USB\n")
            _write(os.path.join(ps_dir, "qcom-battmgr-usb", "online"), "0\n")
            _write(os.path.join(drm_dir, "card0-DSI-1", "status"), "connected\n")
            _write(os.path.join(drm_dir, "card0-DP-1", "status"), "disconnected\n")

            wg = handheld.WakeGuard(
                enabled=True, irq_names=("pmic_pwrkey",),
                proc_interrupts=irqs_path, sys_power_supply=ps_dir, drm_root=drm_dir,
            )
            before = wg.snapshot()
            self.assertEqual(before["irqs"], {"pmic_pwrkey": 0})
            self.assertEqual(before["power"], {"qcom-battmgr-usb": 0})
            self.assertEqual(before["displays"], ())

            # Only glink-smem advanced (ADSP battery tick) -> spurious wake.
            _write(irqs_path, _fake_interrupts(0, 0, 1008))
            ok, reasons, _ = wg.classify_resume(before)
            self.assertFalse(ok)
            self.assertEqual(reasons, [])

            # Power button pressed -> intentional wake.
            _write(irqs_path, _fake_interrupts(1, 1, 1008))
            ok, reasons, _ = wg.classify_resume(before)
            self.assertTrue(ok)
            self.assertEqual(reasons, ["irq:pmic_pwrkey"])

            # Charger plugged in without power button -> intentional wake.
            _write(irqs_path, _fake_interrupts(0, 0, 1012))
            _write(os.path.join(ps_dir, "qcom-battmgr-usb", "online"), "1\n")
            ok, reasons, _ = wg.classify_resume(before)
            self.assertTrue(ok)
            self.assertEqual(reasons, ["power:qcom-battmgr-usb"])

            # External DP dock connected -> intentional wake.
            _write(os.path.join(ps_dir, "qcom-battmgr-usb", "online"), "0\n")
            _write(os.path.join(drm_dir, "card0-DP-1", "status"), "connected\n")
            ok, reasons, _ = wg.classify_resume(before)
            self.assertTrue(ok)
            self.assertEqual(reasons, ["display:DP-1"])

            # Fails open when IRQ is absent from /proc/interrupts or guard is disabled.
            missing = handheld.WakeGuard(enabled=True, irq_names=("no_such_irq",), proc_interrupts=irqs_path)
            self.assertIsNone(missing.snapshot())
            self.assertEqual(missing.classify_resume(None)[:2], (True, ["unfiltered"]))


class SpuriousResumeTests(unittest.TestCase):
    def _make_args(self, tmp, ps_dir, rtc_dir, irqs_path, drm_dir):
        return argparse.Namespace(
            listen=os.path.join(tmp, "system.sock"),
            socket=os.path.join(tmp, "sup.sock"),
            results=os.path.join(tmp, "results"),
            settings=os.path.join(tmp, "settings.json"),
            wlr_randr="wlr-randr",
            wlopm="wlopm",
            drm=drm_dir,
            kernel_cmdline=os.path.join(tmp, "no-cmdline"),
            power_supply=ps_dir,
            rtc_dir=rtc_dir,
            proc_interrupts=irqs_path,
            backlight=os.path.join(tmp, "no-bl"),
            input_dir=os.path.join(tmp, "no-input"),
            sys_input=os.path.join(tmp, "no-sys-input"),
            power_dry_run=False,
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

    def test_spurious_adsp_wake_stays_dark_and_resuspends_until_power_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            ps_dir = os.path.join(tmp, "power_supply")
            rtc_dir = os.path.join(tmp, "rtc0")
            drm_dir = os.path.join(tmp, "drm")
            irqs_path = os.path.join(tmp, "interrupts")
            _write(os.path.join(ps_dir, "battery", "type"), "Battery\n")
            _write(os.path.join(ps_dir, "battery", "present"), "1\n")
            _write(os.path.join(ps_dir, "battery", "capacity"), "70\n")
            _write(os.path.join(ps_dir, "battery", "status"), "Discharging\n")
            _write(os.path.join(ps_dir, "qcom-battmgr-usb", "type"), "USB\n")
            _write(os.path.join(ps_dir, "qcom-battmgr-usb", "online"), "0\n")
            _write(os.path.join(rtc_dir, "since_epoch"), "1700000000\n")
            _write(os.path.join(rtc_dir, "wakealarm"), "\n")
            _write(irqs_path, _fake_interrupts(4, 0, 1000))
            _write(os.path.join(drm_dir, "card0-DSI-1", "status"), "connected\n")

            args = self._make_args(tmp, ps_dir, rtc_dir, irqs_path, drm_dir)
            cmds = []
            offset = [0.0]
            epoch = [1700000000]
            suspends = [0]

            def fake_run(cmd, **kw):
                cmds.append(list(cmd))
                if cmd and cmd[0] == "wlopm":
                    if len(cmd) == 1:
                        return subprocess.CompletedProcess(cmd, 0, "DSI-1 on\n", "")
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                if cmd and cmd[0] == "systemctl" and "suspend" in cmd:
                    suspends[0] += 1
                    if suspends[0] <= 2:
                        # Spurious ADSP battery wakes after 600s each (no pmic_pwrkey delta).
                        epoch[0] += 600
                        offset[0] += 600.0
                        _write(os.path.join(rtc_dir, "since_epoch"), f"{epoch[0]}\n")
                        _write(irqs_path, _fake_interrupts(4, 0, 1000 + suspends[0] * 10))
                    else:
                        # Real user Power press on the 3rd wake.
                        epoch[0] += 120
                        offset[0] += 120.0
                        _write(os.path.join(rtc_dir, "since_epoch"), f"{epoch[0]}\n")
                        _write(irqs_path, _fake_interrupts(6, 0, 1050))
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            profile = device.profile_for("odin2portal")
            audio = FakeAudio([Sink(55, "alsa_output.speaker", "Speaker", "Audio")], default="alsa_output.speaker")
            with patch.object(service, "load_profile", return_value=profile):
                svc = service.Service(args, randr=FakeRandr("samsung-4k30"), audio=audio,
                                      run=fake_run, announcer=FakeAnnouncer(),
                                      boot_offset=lambda: offset[0],
                                      sleep_settle_s=0.05, spurious_backoff_s=(0.02, 0.04))
            ready = threading.Event()

            def run_svc():
                try:
                    svc.start()
                    ready.set()
                    while svc.running:
                        svc.step(0.02)
                finally:
                    ready.set()
                    svc.close()

            th = threading.Thread(target=run_svc, daemon=True)
            th.start()
            self.assertTrue(ready.wait(5.0))
            try:
                cli = Lines(args.listen)
                cli.wait(lambda m: m.get("event") == "system")
                self.assertEqual(cli.call("power", action="suspend"), {"ok": True, "reply_to": "power"})
                resumed = cli.wait(lambda m: m.get("event") == "system"
                                   and m.get("idle_power", {}).get("resume_seq") == 1
                                   and m.get("power") is None, timeout=6.0)
                self.assertIsNotNone(resumed)
                self.assertEqual(suspends[0], 3, "two spurious wakes silently re-suspended before user Power press")
                self.assertEqual(cmds.count(["wlopm", "--on", "HDMI-A-1"]), 1)
                self.assertEqual(_read(os.path.join(rtc_dir, "wakealarm")), "0")
                svc.log_f.flush()
                with open(os.path.join(args.results, "system.jsonl")) as fh:
                    logs = [json.loads(l) for l in fh]
                spurious_logs = [r for r in logs if r.get("kind") == "sleep_spurious_wake"]
                self.assertEqual(len(spurious_logs), 2)
                self.assertEqual([r["burst"] for r in spurious_logs], [0, 0])
                res_logs = [r for r in logs if r.get("kind") == "power_resumed"]
                self.assertEqual(res_logs[-1]["reasons"], ["irq:pmic_pwrkey"])
                cli.close()
            finally:
                svc.request_stop()
                th.join(5.0)

    def test_spurious_wake_low_battery_shuts_down_dark_and_clears_alarm(self):
        with tempfile.TemporaryDirectory() as tmp:
            ps_dir = os.path.join(tmp, "power_supply")
            rtc_dir = os.path.join(tmp, "rtc0")
            drm_dir = os.path.join(tmp, "drm")
            irqs_path = os.path.join(tmp, "interrupts")
            _write(os.path.join(ps_dir, "battery", "type"), "Battery\n")
            _write(os.path.join(ps_dir, "battery", "present"), "1\n")
            _write(os.path.join(ps_dir, "battery", "capacity"), "12\n")
            _write(os.path.join(ps_dir, "battery", "status"), "Discharging\n")
            _write(os.path.join(rtc_dir, "since_epoch"), "1700000000\n")
            _write(os.path.join(rtc_dir, "wakealarm"), "\n")
            _write(irqs_path, _fake_interrupts(2, 0, 500))
            _write(os.path.join(drm_dir, "card0-DSI-1", "status"), "connected\n")

            args = self._make_args(tmp, ps_dir, rtc_dir, irqs_path, drm_dir)
            cmds = []
            offset = [0.0]
            poweroff_called = threading.Event()

            def fake_run(cmd, **kw):
                cmds.append(list(cmd))
                if cmd and cmd[0] == "wlopm":
                    return subprocess.CompletedProcess(cmd, 0, "DSI-1 on\n" if len(cmd) == 1 else "", "")
                if cmd and cmd[0] == "systemctl" and "poweroff" in cmd:
                    poweroff_called.set()
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                if cmd and cmd[0] == "systemctl" and "suspend" in cmd:
                    offset[0] += 300.0
                    _write(os.path.join(rtc_dir, "since_epoch"), "1700000300\n")
                    _write(os.path.join(ps_dir, "battery", "capacity"), "7\n")
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            profile = device.profile_for("odin2portal")
            audio = FakeAudio([Sink(55, "alsa_output.speaker", "Speaker", "Audio")], default="alsa_output.speaker")
            with patch.object(service, "load_profile", return_value=profile):
                svc = service.Service(args, randr=FakeRandr("samsung-4k30"), audio=audio,
                                      run=fake_run, announcer=FakeAnnouncer(),
                                      boot_offset=lambda: offset[0],
                                      sleep_settle_s=0.05, spurious_backoff_s=(0.02,))
            ready = threading.Event()

            def run_svc():
                try:
                    svc.start()
                    ready.set()
                    while svc.running:
                        svc.step(0.02)
                finally:
                    ready.set()
                    svc.close()

            th = threading.Thread(target=run_svc, daemon=True)
            th.start()
            self.assertTrue(ready.wait(5.0))
            try:
                cli = Lines(args.listen)
                cli.wait(lambda m: m.get("event") == "system")
                self.assertEqual(cli.call("power", action="suspend"), {"ok": True, "reply_to": "power"})
                ev = cli.wait(lambda m: m.get("event") == "system"
                              and (m.get("power") or {}).get("action") == "poweroff"
                              and (m.get("power") or {}).get("state") == "going")
                self.assertIsNotNone(ev)
                self.assertTrue(poweroff_called.wait(5.0))
                self.assertIn(["systemctl", "--no-ask-password", "poweroff"], cmds)
                self.assertNotIn(["wlopm", "--on", "HDMI-A-1"], cmds)
                self.assertEqual(_read(os.path.join(rtc_dir, "wakealarm")), "0")
                cli.close()
            finally:
                svc.request_stop()
                th.join(5.0)

    def test_spurious_wake_storm_stays_dark_at_capped_backoff_and_wakes_on_power(self):
        with tempfile.TemporaryDirectory() as tmp:
            ps_dir = os.path.join(tmp, "power_supply")
            rtc_dir = os.path.join(tmp, "rtc0")
            drm_dir = os.path.join(tmp, "drm")
            irqs_path = os.path.join(tmp, "interrupts")
            _write(os.path.join(ps_dir, "battery", "type"), "Battery\n")
            _write(os.path.join(ps_dir, "battery", "present"), "1\n")
            _write(os.path.join(ps_dir, "battery", "capacity"), "80\n")
            _write(os.path.join(ps_dir, "battery", "status"), "Discharging\n")
            _write(os.path.join(rtc_dir, "since_epoch"), "1700000000\n")
            _write(os.path.join(rtc_dir, "wakealarm"), "\n")
            _write(irqs_path, _fake_interrupts(1, 0, 100))
            _write(os.path.join(drm_dir, "card0-DSI-1", "status"), "connected\n")

            args = self._make_args(tmp, ps_dir, rtc_dir, irqs_path, drm_dir)
            cmds = []
            offset = [0.0]
            suspends = [0]
            capped_wake_t = [None]

            def fake_run(cmd, **kw):
                cmds.append(list(cmd))
                if cmd and cmd[0] == "wlopm":
                    return subprocess.CompletedProcess(cmd, 0, "DSI-1 on\n" if len(cmd) == 1 else "", "")
                if cmd and cmd[0] == "systemctl" and "suspend" in cmd:
                    suspends[0] += 1
                    # Continuous 1s spurious wake storm.
                    offset[0] += 1.0
                    _write(os.path.join(rtc_dir, "since_epoch"), str(1700000000 + suspends[0]) + "\n")
                    if suspends[0] == 5:
                        # 5th wake enters the long 5.0s capped backoff after SUSPEND_POLL_S (0.15s);
                        # press Power at 0.30s to prove responsive polling wakes promptly instead of waiting 5s.
                        capped_wake_t[0] = time.monotonic()
                        threading.Timer(0.30, lambda: _write(irqs_path, _fake_interrupts(3, 0, 120))).start()
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            profile = device.profile_for("odin2portal")
            audio = FakeAudio([Sink(55, "alsa_output.speaker", "Speaker", "Audio")], default="alsa_output.speaker")
            with patch.object(service, "load_profile", return_value=profile):
                svc = service.Service(args, randr=FakeRandr("samsung-4k30"), audio=audio,
                                      run=fake_run, announcer=FakeAnnouncer(),
                                      boot_offset=lambda: offset[0],
                                      sleep_settle_s=0.02,
                                      spurious_backoff_s=(0.02, 0.02, 0.02, 0.04, 5.0),
                                      spurious_poll_s=0.05)
            ready = threading.Event()

            def run_svc():
                try:
                    svc.start()
                    ready.set()
                    while svc.running:
                        svc.step(0.01)
                finally:
                    ready.set()
                    svc.close()

            th = threading.Thread(target=run_svc, daemon=True)
            th.start()
            self.assertTrue(ready.wait(5.0))
            try:
                cli = Lines(args.listen)
                cli.wait(lambda m: m.get("event") == "system")
                self.assertEqual(cli.call("power", action="suspend"), {"ok": True, "reply_to": "power"})
                resumed = cli.wait(lambda m: m.get("event") == "system"
                                   and m.get("idle_power", {}).get("resume_seq") == 1
                                   and m.get("power") is None, timeout=3.0)
                woke_dt = time.monotonic() - capped_wake_t[0]
                self.assertIsNotNone(resumed)
                self.assertEqual(suspends[0], 5, "stayed dark through 5 spurious wakes without aborting screen-on")
                self.assertLess(woke_dt, 1.5, "Power press woke promptly during 5s capped backoff")
                self.assertEqual(_read(os.path.join(rtc_dir, "wakealarm")), "0")
                svc.log_f.flush()
                with open(os.path.join(args.results, "system.jsonl")) as fh:
                    logs = [json.loads(l) for l in fh]
                spurious = [r for r in logs if r.get("kind") == "sleep_spurious_wake"]
                self.assertEqual([r["burst"] for r in spurious], [1, 2, 3, 4, 5])
                self.assertEqual(spurious[-1]["delay_s"], 5.0)
                self.assertFalse(any(r.get("kind") == "sleep_spurious_abort" for r in logs))
                res = [r for r in logs if r.get("kind") == "power_resumed"][-1]
                self.assertEqual(res["why"], "user_during_check")
                self.assertEqual(res["reasons"], ["irq:pmic_pwrkey"])
                cli.close()
            finally:
                svc.request_stop()
                th.join(5.0)

    def test_discharging_sleep_powers_off_on_first_four_hour_alarm_even_if_early(self):
        for slept_s in (14400, 14398):
            with self.subTest(slept_s=slept_s):
                self._check_discharging_sleep(rtc_sleep_s=slept_s, expected_alarms=[14400])

    def test_discharging_sleep_clamps_rtc_alarm_after_spurious_wake(self):
        # Round the remaining 4399.75 seconds up to a whole RTC second.
        self._check_discharging_sleep(spurious_s=10000.25, rtc_sleep_s=4400, expected_alarms=[14400, 4400])

    def _check_discharging_sleep(self, *, rtc_sleep_s, expected_alarms, spurious_s=0):
        with tempfile.TemporaryDirectory() as tmp:
            ps_dir = os.path.join(tmp, "power_supply")
            rtc_dir = os.path.join(tmp, "rtc0")
            drm_dir = os.path.join(tmp, "drm")
            irqs_path = os.path.join(tmp, "interrupts")
            _write(os.path.join(ps_dir, "battery", "type"), "Battery\n")
            _write(os.path.join(ps_dir, "battery", "present"), "1\n")
            _write(os.path.join(ps_dir, "battery", "capacity"), "75\n")
            _write(os.path.join(ps_dir, "battery", "status"), "Discharging\n")
            _write(os.path.join(rtc_dir, "since_epoch"), "1700000000\n")
            _write(os.path.join(rtc_dir, "wakealarm"), "\n")
            _write(irqs_path, _fake_interrupts(2, 0, 100))
            _write(os.path.join(drm_dir, "card0-DSI-1", "status"), "connected\n")

            args = self._make_args(tmp, ps_dir, rtc_dir, irqs_path, drm_dir)
            cmds = []
            offset = [0.0]
            suspends = [0]
            poweroff_called = threading.Event()

            def fake_run(cmd, **kw):
                cmds.append(list(cmd))
                if cmd and cmd[0] == "wlopm":
                    return subprocess.CompletedProcess(cmd, 0, "DSI-1 on\n" if len(cmd) == 1 else "", "")
                if cmd and cmd[0] == "systemctl" and "poweroff" in cmd:
                    poweroff_called.set()
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                if cmd and cmd[0] == "systemctl" and "suspend" in cmd:
                    suspends[0] += 1
                    if spurious_s and suspends[0] == 1:
                        offset[0] += spurious_s
                    else:
                        offset[0] += rtc_sleep_s
                        _write(os.path.join(rtc_dir, "wakealarm"), "\n")
                    _write(os.path.join(rtc_dir, "since_epoch"), f"{1700000000 + int(offset[0])}\n")
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            profile = device.profile_for("odin2portal")
            audio = FakeAudio([Sink(55, "alsa_output.speaker", "Speaker", "Audio")], default="alsa_output.speaker")
            with patch.object(service, "load_profile", return_value=profile):
                svc = service.Service(args, randr=FakeRandr("samsung-4k30"), audio=audio,
                                      run=fake_run, announcer=FakeAnnouncer(),
                                      boot_offset=lambda: offset[0],
                                      sleep_settle_s=0.03, spurious_backoff_s=(0.03,),
                                      spurious_poll_s=0.02)
            ready = threading.Event()

            def run_svc():
                try:
                    svc.start()
                    ready.set()
                    while svc.running:
                        svc.step(0.01)
                finally:
                    ready.set()
                    svc.close()

            th = threading.Thread(target=run_svc, daemon=True)
            th.start()
            self.assertTrue(ready.wait(5.0))
            try:
                cli = Lines(args.listen)
                cli.wait(lambda m: m.get("event") == "system")
                self.assertEqual(cli.call("power", action="suspend"), {"ok": True, "reply_to": "power"})
                powered_off = cli.wait(lambda m: m.get("event") == "system"
                                       and (m.get("power") or {}).get("action") == "poweroff"
                                       and (m.get("power") or {}).get("state") == "going", timeout=5.0)
                self.assertIsNotNone(powered_off)
                self.assertTrue(poweroff_called.wait(5.0))
                self.assertEqual(suspends[0], len(expected_alarms))
                self.assertIn(["systemctl", "--no-ask-password", "poweroff"], cmds)
                self.assertFalse(any(c[:2] == ["wlopm", "--on"] for c in cmds),
                                 "never turned screen on before timeout poweroff")
                svc.log_f.flush()
                with open(os.path.join(args.results, "system.jsonl")) as fh:
                    logs = [json.loads(l) for l in fh]
                armed = [r["seconds"] for r in logs if r.get("kind") == "sleep_alarm_armed"]
                self.assertEqual(armed, expected_alarms)
                self.assertEqual([r["slept_s"] for r in logs if r.get("kind") == "sleep_battery_wake"], [rtc_sleep_s])
                to_logs = [r for r in logs if r.get("kind") == "sleep_timeout_poweroff"]
                self.assertEqual(len(to_logs), 1)
                self.assertEqual(to_logs[0]["limit_s"], 14400)
                self.assertEqual(to_logs[0]["total_slept_s"], spurious_s + rtc_sleep_s)
                cli.close()
            finally:
                svc.request_stop()
                th.join(5.0)

    def test_charging_sleep_does_not_power_off_after_max_duration(self):
        with tempfile.TemporaryDirectory() as tmp:
            ps_dir = os.path.join(tmp, "power_supply")
            rtc_dir = os.path.join(tmp, "rtc0")
            drm_dir = os.path.join(tmp, "drm")
            irqs_path = os.path.join(tmp, "interrupts")
            _write(os.path.join(ps_dir, "battery", "type"), "Battery\n")
            _write(os.path.join(ps_dir, "battery", "present"), "1\n")
            _write(os.path.join(ps_dir, "battery", "capacity"), "8\n")
            _write(os.path.join(ps_dir, "battery", "status"), "Charging\n")
            _write(os.path.join(rtc_dir, "since_epoch"), "1700000000\n")
            _write(os.path.join(rtc_dir, "wakealarm"), "\n")
            _write(irqs_path, _fake_interrupts(2, 0, 100))
            _write(os.path.join(drm_dir, "card0-DSI-1", "status"), "connected\n")

            args = self._make_args(tmp, ps_dir, rtc_dir, irqs_path, drm_dir)
            cmds = []
            offset = [0.0]
            epoch = [1700000000]
            suspends = [0]

            def fake_run(cmd, **kw):
                cmds.append(list(cmd))
                if cmd and cmd[0] == "wlopm":
                    return subprocess.CompletedProcess(cmd, 0, "DSI-1 on\n" if len(cmd) == 1 else "", "")
                if cmd and cmd[0] == "systemctl" and "suspend" in cmd:
                    suspends[0] += 1
                    offset[0] += 14400.0
                    epoch[0] += 14400
                    _write(os.path.join(rtc_dir, "since_epoch"), f"{epoch[0]}\n")
                    if suspends[0] <= 2:
                        _write(os.path.join(rtc_dir, "wakealarm"), "\n")
                    else:
                        _write(irqs_path, _fake_interrupts(4, 0, 120))
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            profile = device.profile_for("odin2portal")
            audio = FakeAudio([Sink(55, "alsa_output.speaker", "Speaker", "Audio")], default="alsa_output.speaker")
            with patch.object(service, "load_profile", return_value=profile):
                svc = service.Service(args, randr=FakeRandr("samsung-4k30"), audio=audio,
                                      run=fake_run, announcer=FakeAnnouncer(),
                                      boot_offset=lambda: offset[0],
                                      sleep_settle_s=0.03, spurious_backoff_s=(0.03,),
                                      spurious_poll_s=0.02)
            ready = threading.Event()

            def run_svc():
                try:
                    svc.start()
                    ready.set()
                    while svc.running:
                        svc.step(0.01)
                finally:
                    ready.set()
                    svc.close()

            th = threading.Thread(target=run_svc, daemon=True)
            th.start()
            self.assertTrue(ready.wait(5.0))
            try:
                cli = Lines(args.listen)
                cli.wait(lambda m: m.get("event") == "system")
                self.assertEqual(cli.call("power", action="suspend"), {"ok": True, "reply_to": "power"})
                resumed = cli.wait(lambda m: m.get("event") == "system"
                                   and m.get("idle_power", {}).get("resume_seq") == 1
                                   and m.get("power") is None, timeout=5.0)
                self.assertIsNotNone(resumed)
                self.assertEqual(suspends[0], 3, "stayed asleep past limit while charging until Power wake")
                self.assertNotIn(["systemctl", "--no-ask-password", "poweroff"], cmds)
                cli.close()
            finally:
                svc.request_stop()
                th.join(5.0)

    def test_power_key_during_spurious_settle_wakes_immediately_and_clears_alarm(self):
        with tempfile.TemporaryDirectory() as tmp:
            ps_dir = os.path.join(tmp, "power_supply")
            rtc_dir = os.path.join(tmp, "rtc0")
            drm_dir = os.path.join(tmp, "drm")
            irqs_path = os.path.join(tmp, "interrupts")
            _write(os.path.join(ps_dir, "battery", "type"), "Battery\n")
            _write(os.path.join(ps_dir, "battery", "present"), "1\n")
            _write(os.path.join(ps_dir, "battery", "capacity"), "80\n")
            _write(os.path.join(ps_dir, "battery", "status"), "Discharging\n")
            _write(os.path.join(rtc_dir, "since_epoch"), "1700000000\n")
            _write(os.path.join(rtc_dir, "wakealarm"), "\n")
            _write(irqs_path, _fake_interrupts(3, 0, 100))
            _write(os.path.join(drm_dir, "card0-DSI-1", "status"), "connected\n")

            args = self._make_args(tmp, ps_dir, rtc_dir, irqs_path, drm_dir)
            cmds = []
            offset = [0.0]
            suspends = [0]

            def fake_run(cmd, **kw):
                cmds.append(list(cmd))
                if cmd and cmd[0] == "wlopm":
                    return subprocess.CompletedProcess(cmd, 0, "DSI-1 on\n" if len(cmd) == 1 else "", "")
                if cmd and cmd[0] == "systemctl" and "suspend" in cmd:
                    suspends[0] += 1
                    offset[0] += 120.0
                    _write(os.path.join(rtc_dir, "since_epoch"), "1700000120\n")
                    # Spurious wake initially; schedule a Power press midway through the 0.35s settle.
                    threading.Timer(0.15, lambda: _write(irqs_path, _fake_interrupts(5, 0, 110))).start()
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            profile = device.profile_for("odin2portal")
            audio = FakeAudio([Sink(55, "alsa_output.speaker", "Speaker", "Audio")], default="alsa_output.speaker")
            with patch.object(service, "load_profile", return_value=profile):
                svc = service.Service(args, randr=FakeRandr("samsung-4k30"), audio=audio,
                                      run=fake_run, announcer=FakeAnnouncer(),
                                      boot_offset=lambda: offset[0],
                                      sleep_settle_s=0.35, spurious_backoff_s=(0.05,))
            ready = threading.Event()

            def run_svc():
                try:
                    svc.start()
                    ready.set()
                    while svc.running:
                        svc.step(0.02)
                finally:
                    ready.set()
                    svc.close()

            th = threading.Thread(target=run_svc, daemon=True)
            th.start()
            self.assertTrue(ready.wait(5.0))
            try:
                cli = Lines(args.listen)
                cli.wait(lambda m: m.get("event") == "system")
                self.assertEqual(cli.call("power", action="suspend"), {"ok": True, "reply_to": "power"})
                resumed = cli.wait(lambda m: m.get("event") == "system"
                                   and m.get("idle_power", {}).get("resume_seq") == 1
                                   and m.get("power") is None, timeout=5.0)
                self.assertIsNotNone(resumed)
                self.assertEqual(suspends[0], 1, "did not re-suspend after Power press during settle")
                self.assertEqual(_read(os.path.join(rtc_dir, "wakealarm")), "0")
                self.assertIn(["wlopm", "--on", "HDMI-A-1"], cmds)
                cli.close()
            finally:
                svc.request_stop()
                th.join(5.0)


class IdleInhibitTests(unittest.TestCase):
    def test_socket_bound_and_keyed_timed_leases(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = argparse.Namespace(
                listen=os.path.join(tmp, "system.sock"),
                socket=os.path.join(tmp, "sup.sock"),
                results=os.path.join(tmp, "results"),
                settings=os.path.join(tmp, "settings.json"),
                wlr_randr="wlr-randr",
                wlopm="wlopm",
                drm=os.path.join(tmp, "no-drm"),
                kernel_cmdline=os.path.join(tmp, "no-cmdline"),
                power_supply=os.path.join(tmp, "no-ps"),
                rtc_dir=os.path.join(tmp, "no-rtc"),
                backlight=os.path.join(tmp, "no-bl"),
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
            profile = device.profile_for("pi5")
            audio = FakeAudio([Sink(55, "alsa_output.hdmi", "HDMI", "Audio")], default="alsa_output.hdmi")
            with patch.object(service, "load_profile", return_value=profile):
                svc = service.Service(args, randr=FakeRandr("samsung-4k30"), audio=audio,
                                      run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", ""),
                                      announcer=FakeAnnouncer())
            ready = threading.Event()

            def run_svc():
                try:
                    svc.start()
                    ready.set()
                    while svc.running:
                        svc.step(0.02)
                finally:
                    ready.set()
                    svc.close()

            th = threading.Thread(target=run_svc, daemon=True)
            th.start()
            self.assertTrue(ready.wait(5.0))
            try:
                obs = Lines(args.listen)
                first = obs.wait(lambda m: m.get("event") == "system")
                self.assertNotIn("inhibited", first["idle_power"])

                # 1. Socket-bound inhibit holds while connected, releases automatically on disconnect.
                soak_cli = Lines(args.listen)
                soak_cli.wait(lambda m: m.get("event") == "system")
                mark = len(obs.msgs)
                rep = soak_cli.call("inhibit_idle", reason="soak")
                self.assertEqual(rep, {"ok": True, "inhibited": True, "mode": "socket", "reply_to": "inhibit_idle"})
                ev = obs.wait(lambda m: m.get("event") == "system" and m["idle_power"].get("inhibited") is True,
                              since=mark)
                self.assertIsNotNone(ev)
                mark = len(obs.msgs)
                soak_cli.sock.shutdown(socket.SHUT_RDWR)
                soak_cli.close()
                ev = obs.wait(lambda m: m.get("event") == "system" and "inhibited" not in m["idle_power"],
                              since=mark)
                self.assertIsNotNone(ev)

                # 2. Timed lease holds and auto-expires.
                t0 = time.monotonic()
                rep = obs.call("inhibit_idle", key="claim", reason="claim:test", seconds=0.25)
                self.assertTrue(rep["ok"] and rep["inhibited"] and rep["mode"] == "lease")
                ev = obs.state(lambda m: m["idle_power"].get("inhibited") is True)
                self.assertIsNotNone(ev)
                mark = len(obs.msgs)
                ev = obs.wait(lambda m: m.get("event") == "system" and "inhibited" not in m["idle_power"],
                              since=mark)
                self.assertIsNotNone(ev)
                self.assertGreaterEqual(time.monotonic() - t0, 0.2)

                # 3. Multiple keyed leases: releasing one keeps inhibit until all are released.
                self.assertTrue(obs.call("inhibit_idle", key="claim", seconds=600)["inhibited"])
                self.assertTrue(obs.call("inhibit_idle", key="other", seconds=600)["inhibited"])
                rep = obs.call("inhibit_idle", key="claim", seconds=0)
                self.assertEqual((rep["ok"], rep["inhibited"], rep["mode"]), (True, True, "released"))
                rep = obs.call("inhibit_idle", key="other", seconds=0)
                self.assertEqual((rep["ok"], rep["inhibited"], rep["mode"]), (True, False, "released"))

                # 4. Bad arguments rejected.
                for bad in ({"seconds": True}, {"seconds": -5}, {"seconds": service.IDLE_LEASE_MAX_S + 1},
                            {"key": "", "seconds": 60}):
                    self.assertFalse(obs.call("inhibit_idle", **bad)["ok"], bad)
                obs.sock.shutdown(socket.SHUT_RDWR)
                obs.close()
            finally:
                svc.request_stop()
                th.join(5.0)


if __name__ == "__main__":
    unittest.main()
