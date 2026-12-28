#!/usr/bin/env python3
"""Unit tests for handheld UX in the launcher's logic:
TopBar battery indicator, Settings > Display Brightness slider, physical volume
key toasts, and first-time setup auto-skipping controller pairing & internal panel check.
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_console import TO_GEAR  # noqa: E402
from test_console_network import NetBase, network  # noqa: E402
from test_console_profiles import ONE, profiles_msg  # noqa: E402
from test_console_settings import SystemBase, system_state  # noqa: E402


ODIN_DEVICE = {
    "board": "odin2portal",
    "form_factor": "handheld",
    "model": "AYN Odin 2 Portal",
    "power": {"has_battery": True, "can_suspend": True, "power_button_names": ["pmic_pwrkey"],
              "can_firmware_setup": False},
    "display": {"internal_panel": True, "dockable": True, "internal_transform": "90", "outputs": ["DSI-1"]},
    "input": {"builtin_pad": True},
    "diagnostics": {"has_throttle_sensor": False},
    "hardware_warnings": [],
}

ODIN_DSI_DISPLAY = {
    "outputs": [{
        "name": "DSI-1",
        "display": "DSI-1",
        "mode": {"id": "1080x1920@120000", "width": 1080, "height": 1920, "hz": 120.0, "label": "1080x1920@120"},
        "auto": {"id": "1080x1920@120000", "width": 1080, "height": 1920, "hz": 120.0, "label": "1080x1920@120"},
        "rule": "largest",
        "override": None,
        "preferred": {"id": "1080x1920@120000", "width": 1080, "height": 1920, "hz": 120.0, "label": "1080x1920@120"},
        "modes": [{"id": "1080x1920@120000", "width": 1080, "height": 1920, "hz": 120.0, "label": "1080x1920@120"}],
    }],
    "trial": None,
    "error": None,
    "screen": {"off_s": 300, "power": "on"},
    "brightness": {"percent": 70, "writable": True},
}


class HandheldSettingsAndHeader(SystemBase):
    def test_header_battery_present_on_handheld_and_absent_on_tv(self):
        c = self.connect()
        tv = system_state()
        c.on_system(tv)
        self.assertNotIn("battery", c.header_view())

        msg = {**tv, "device": ODIN_DEVICE,
               "battery": {"percent": 68, "status": "discharging", "charging": False, "low": False}}
        c.on_system(msg)
        self.assertEqual(c.header_view()["battery"], {"percent": 68, "status": "discharging", "charging": False,
                                                      "low": False, "plugged_in": False})
        self.assertEqual(c.toasts_said, [])

        # Dropping to low battery shows a one-shot toast, does not spam on 14%, re-arms after charging.
        c.on_system({**msg, "battery": {"percent": 15, "status": "discharging", "charging": False, "low": True}})
        self.assertEqual(c.toasts_said, ["Battery is low (15%). Plug in to charge."])
        c.on_system({**msg, "battery": {"percent": 14, "status": "discharging", "charging": False, "low": True}})
        self.assertEqual(len(c.toasts_said), 1)
        c.on_system({**msg, "battery": {"percent": 14, "status": "charging", "charging": True, "low": False}})
        c.on_system({**msg, "battery": {"percent": 13, "status": "discharging", "charging": False, "low": True}})
        self.assertEqual(c.toasts_said[-1], "Battery is low (13%). Plug in to charge.")

    def test_display_brightness_slider_and_commands(self):
        c = self.connect()
        msg = {**system_state(), "device": ODIN_DEVICE, "display": ODIN_DSI_DISPLAY}
        c.on_system(msg)
        self.press(*TO_GEAR, "confirm")
        self.to("display")
        groups = c.settings_view()["groups"]
        self.assertEqual(groups[0]["label"], "")
        self.assertEqual(groups[0]["rows"][1]["label"], "Display mode")
        row = groups[0]["rows"][0]
        self.assertEqual((row["kind"], row["label"], row["detail"]), ("volume", "Brightness", "70%"))
        self.assertAlmostEqual(row["level"], 0.7)

        # Enter Display pane: focus lands on Brightness; left/right sends brightness commands.
        self.press("confirm")
        self.assertEqual(self.focused(), "Brightness")
        self.system.sent.clear()
        self.press("left", "right")
        self.assertEqual(self.system.sent, [
            {"cmd": "brightness", "step": -1},
            {"cmd": "brightness", "step": 1},
        ])

        # Mode picker modal title says "Display mode" on handhelds.
        self.press("down", "confirm")
        self.assertEqual(c.picker_view()["title"], "Display mode")

    def test_tv_display_settings_unchanged_without_brightness(self):
        c = self.settings()
        self.to("display")
        groups = c.settings_view()["groups"]
        self.assertEqual(groups[0]["rows"][0]["label"], "TV mode")
        self.assertNotIn("Brightness", [r["label"] for g in groups for r in g["rows"]])
        self.press("confirm", "confirm")
        self.assertEqual(c.picker_view()["title"], "TV mode")

    def test_hardware_volume_key_toast_updates_in_place_and_skips_sound(self):
        c = self.connect()
        base = {**system_state(volume=70), "device": ODIN_DEVICE}
        c.on_system(base)
        self.assertEqual(c.toasts_said, [])

        # Press Vol+ on Home: quiet toast appears.
        c.on_system({**base, "sound": {**base["sound"], "volume": 75, "key_seq": 1}})
        self.assertEqual(c.toast_queue, ["Volume 75%"])
        self.assertEqual(c.next_toast(), "Volume 75%")
        self.assertIn("Volume 75%", c.quiet)

        # Press Vol+ again while toast is visible: replaces active toast in place without queuing.
        c.on_system({**base, "sound": {**base["sound"], "volume": 80, "key_seq": 2}})
        self.assertEqual(c.toast, "Volume 80%")
        self.assertEqual(c.toast_queue, [])

        # Clear toast, move to Settings > Sound: no toast while user is already watching the Volume slider.
        c.toast = None
        self.press(*TO_GEAR, "confirm")
        self.to("sound")
        c.on_system({**base, "sound": {**base["sound"], "volume": 85, "key_seq": 3}})
        self.assertIsNone(c.toast)
        self.assertEqual(c.toast_queue, [])

    def test_in_game_volume_only_follows_new_physical_presses(self):
        c = self.connect()
        shown = []
        c.on_game_volume = shown.append
        base = {**system_state(), "device": ODIN_DEVICE}

        def sound(seq, volume, muted=False):
            c.on_system({**base, "sound": {"key_seq": seq, "volume": volume, "muted": muted}})

        sound(0, 80)
        sound(1, 85)
        self.assertEqual(c.next_toast(), "Volume 85%")
        c.say("The game is ready to play.")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.assertIsNone(c.toast)
        sound(2, 90)
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        sound(2, 90)
        self.assertEqual(shown, [])
        sound(3, 95)
        sound(4, 100)
        sound(5, 100)  # holding at the limit still extends the display
        sound(5, 50)  # output change without a press
        sound(6, 45)
        sound(7, 45, muted=True)
        c.on_system_down()
        sound(9, 35)  # first snapshot after reconnect
        self.assertEqual([v["text"] for v in shown],
                         ["Volume 95%", "Volume 100%", "Volume 100%", "Volume 45%", "Muted"])
        self.assertEqual([v["level"] for v in shown], [0.95, 1, 1, 0.45, 0])
        self.assertEqual((c.state, c.look()), ("running", "clear"))
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertIsNone(c.toast)
        self.assertEqual(c.toast_queue, ["The game is ready to play."])
        sound(10, 30)
        self.assertEqual(c.toast_queue[-1], "Volume 30%")
        self.assertEqual(len(shown), 5)
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.assertEqual(c.toast_queue, ["The game is ready to play."])

    def test_controllers_stick_lights_hidden_without_hardware_and_controls_when_present(self):
        c = self.settings()
        self.to("controllers")
        self.assertNotIn("Stick lights", [g["label"] for g in c.settings_view()["groups"]])

        # Handheld with stick lights (initially off).
        sl_off = {
            "enabled": False,
            "mode": "solid",
            "modes": ["solid"],
            "color": "#ff6b2c",
            "brightness": 50,
            "writable": True,
            "backend": "sysfs-multicolor",
        }
        base = {**system_state(), "device": ODIN_DEVICE, "display": ODIN_DSI_DISPLAY, "stick_lights": sl_off}
        c.on_system(base)
        groups = c.settings_view()["groups"]
        sl_group = next(g for g in groups if g["label"] == "Stick lights")
        self.assertEqual([(r["kind"], r["label"], r["detail"], r["swatch"]) for r in sl_group["rows"]],
                         [("picker", "Color", "Off", "")])

        # Navigate into Controllers -> Stick lights -> Color and open the color picker.
        self.press("confirm")
        while self.focused() != "Color":
            self.press("down")
        self.press("confirm")
        pv = c.picker_view()
        self.assertEqual(pv["title"], "Stick lights")
        self.assertEqual(pv["rows"][0]["label"], "Off")
        self.assertTrue(pv["rows"][0]["check"])
        self.assertEqual(pv["rows"][0]["swatch"], "")
        self.assertEqual(pv["rows"][1]["label"], "Orange")
        self.assertEqual(pv["rows"][1]["swatch"], "#ff6b2c")

        # Choose Orange -> enables stick lights with #ff6b2c.
        self.system.sent.clear()
        self.press("down", "confirm")
        self.assertEqual(self.system.sent, [{"cmd": "stick_lights", "enabled": True, "color": "#ff6b2c"}])
        self.assertEqual(c.picker_view(), {})

        # Once enabled, Brightness slider appears and Left/Right steps brightness.
        sl_on = {**sl_off, "enabled": True, "color": "#ff6b2c", "brightness": 50}
        c.on_system({**base, "stick_lights": sl_on})
        sl_group = next(g for g in c.settings_view()["groups"] if g["label"] == "Stick lights")
        self.assertEqual([(r["kind"], r["label"], r["detail"], r["swatch"]) for r in sl_group["rows"]], [
            ("picker", "Color", "Orange", "#ff6b2c"),
            ("volume", "Brightness", "50%", ""),
        ])
        self.press("down")
        self.assertEqual(self.focused(), "Brightness")
        self.system.sent.clear()
        self.press("right", "left")
        self.assertEqual(self.system.sent, [
            {"cmd": "stick_lights", "step": 1},
            {"cmd": "stick_lights", "step": -1},
        ])

        # Turning off from the Color picker sends enabled=False.
        self.press("up", "confirm")
        self.assertEqual([r["label"] for r in c.picker_view()["rows"] if r["check"]], ["Orange"])
        self.system.sent.clear()
        self.press("up", "confirm")
        self.assertEqual(self.system.sent, [{"cmd": "stick_lights", "enabled": False}])

    def test_stick_lights_effect_picker_for_multimode_hardware_and_readonly_state(self):
        c = self.settings()
        self.to("controllers")
        sl_multi = {
            "enabled": True,
            "mode": "solid",
            "modes": ["solid", "breathe", "rainbow"],
            "color": "#00d4ff",
            "brightness": 70,
            "writable": True,
            "backend": "hid-aura",
        }
        base = {**system_state(), "device": ODIN_DEVICE, "stick_lights": sl_multi}
        c.on_system(base)
        sl_group = next(g for g in c.settings_view()["groups"] if g["label"] == "Stick lights")
        self.assertEqual([r["label"] for r in sl_group["rows"]], ["Color", "Effect", "Brightness"])

        self.press("confirm")
        while self.focused() != "Effect":
            self.press("down")
        self.press("confirm")
        self.assertEqual(c.picker_view()["title"], "Stick lights effect")
        self.system.sent.clear()
        self.press("down", "confirm")
        self.assertEqual(self.system.sent, [{"cmd": "stick_lights", "mode": "breathe"}])

        # Read-only hardware shows a note and disables interaction.
        c.on_system({**base, "stick_lights": {**sl_multi, "writable": False}})
        sl_group = next(g for g in c.settings_view()["groups"] if g["label"] == "Stick lights")
        self.assertIn("can't be changed", sl_group["note"])


class HandheldFirstSetup(NetBase):
    def test_builtin_pad_and_internal_panel_skip_pairing_and_tv_check(self):
        c = self.connect()
        msg = system_state()
        msg["device"] = ODIN_DEVICE
        msg["display"] = ODIN_DSI_DISPLAY
        msg["network"] = network(in_use=None, connectivity="none", saved=())
        msg["setup"] = {"wanted": True}
        c.on_system(msg)

        # Jumps straight past controller pairing AND TV check to Wi-Fi as Step 1 of 2!
        self.assertEqual(c.screen, "setupwifi")
        self.assertEqual(c.header_view()["step"], "Step 1 of 2")

        # Pressing B on the first step stays on Wi-Fi instead of backing into skipped pairing.
        self.press("back")
        self.assertEqual(c.screen, "setupwifi")

    def test_back_keeps_the_profile_form_when_it_is_the_only_setup_step(self):
        c = self.connect(games=[])
        c.on_sup(profiles_msg(ONE))
        msg = system_state()
        msg["device"] = ODIN_DEVICE
        msg["display"] = ODIN_DSI_DISPLAY
        msg["network"] = network()  # online already
        msg["setup"] = {"wanted": True}
        c.on_system(msg)

        self.assertEqual(c.screen, "profile")
        self.assertEqual(c.header_view()["step"], "Step 1 of 1")

        # With no previous step, Back must leave the keyboard and draft intact.
        self.pad("x")
        draft = c.pform_view()
        self.pad("back")
        self.assertEqual(c.pform_view(), draft)
        self.pad("confirm")
        self.assertEqual(c.screen, "profile")
        self.assertNotEqual(c.pform_view()["text"], draft["text"])

        self.pad("start")
        self.assertEqual(self.sup.last("edit_profile")["name"], c.pform_view()["text"])
        c.on_sup({"reply_to": "edit_profile", "ok": True})
        self.assertEqual(c.screen, "home")
        self.assertNotIn("step", c.header_view())
        self.pad(*TO_GEAR, "confirm")
        self.assertEqual(c.screen, "settings")

    def test_docked_handheld_still_skips_pairing_but_keeps_tv_check_when_not_1080p60(self):
        c = self.connect()
        msg = system_state()
        msg["device"] = ODIN_DEVICE
        msg["display"]["outputs"][0]["rule"] = "largest"
        msg["network"] = network(in_use=None, connectivity="none", saved=())
        msg["setup"] = {"wanted": True}
        c.on_system(msg)

        self.assertEqual(c.screen, "setuptv")
        self.assertEqual(c.header_view()["step"], "Step 1 of 3")


class HandheldSleepAndPower(SystemBase):
    def odin_state(self, **extra):
        return {**system_state(), "device": ODIN_DEVICE, "display": ODIN_DSI_DISPLAY,
                "idle_power": {"sleep_s": 900, "poweroff_s": 0}, **extra}

    def idle(self, seconds, step=5.0):
        end = self.clock() + seconds
        while self.clock() < end:
            self.advance(min(step, end - self.clock()))

    def test_prior_resumes_and_volume_keys_are_not_replayed_on_connect(self):
        c = self.connect()
        c.development = True

        def snapshot(resumes, keys):
            return self.odin_state(idle_power={"resume_seq": resumes},
                                   sound={"volume": 75, "key_seq": keys})

        c.on_system(snapshot(2, 5))
        c.on_system_down()
        c.on_system(snapshot(3, 6))
        c.on_system(snapshot(3, 6))
        self.assertTrue(c.development)
        self.assertIsNone(self.sup.last("parental_lock"))
        self.assertEqual(self.kinds("power_resumed"), [])
        self.assertEqual(c.toasts_said, [])

        c.on_system(snapshot(4, 7))
        c.on_system(snapshot(4, 7))
        self.assertEqual(self.sup.last("parental_lock"), {"cmd": "parental_lock", "reason": "sleep"})
        self.assertEqual(len(self.kinds("power_resumed")), 1)
        self.assertEqual(c.toasts_said, ["Volume 75%"])

    def test_power_menu_sleep_and_clean_resume(self):
        c = self.connect()
        c.on_system(self.odin_state())
        c.power_pressed("button")
        pv = c.power_view()
        self.assertEqual(pv["items"], ["Sleep", "Restart", "Shut down", "Cancel"])
        self.assertEqual(pv["focus"], 3)

        # Navigate up to Sleep and press confirm -> suspends immediately without confirmation dialog.
        self.press("up", "up", "up", "confirm")
        self.assertEqual(c.dialog_view(), {})
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "suspend"})
        self.assertEqual(c.powering, "suspend")
        self.assertEqual(c.sleep, "off", "wake power press will not pop the Power menu")

        # System announces going -> then resumes with resume_seq=1: wakes silently with no error toast.
        c.on_system(self.odin_state(power={"action": "suspend", "state": "going", "detail": None}))
        c.on_system(self.odin_state(idle_power={"resume_seq": 1}))
        self.assertIsNone(c.powering)
        self.assertEqual(c.sleep, "awake")
        self.assertEqual(c.toasts_said, [])

    def test_external_suspend_does_not_trigger_was_off_wake(self):
        c = self.connect()
        c.on_system(self.odin_state())
        self.system.sent.clear()
        off_disp = {**ODIN_DSI_DISPLAY, "screen": {"off_s": 300, "power": "off"}}
        c.on_system(self.odin_state(display=off_disp, power={"action": "suspend", "state": "going", "detail": None}))
        self.assertEqual([m for m in self.system.sent if m["cmd"] == "screen_power"], [])
        c.on_system(self.odin_state(idle_power={"resume_seq": 1}))
        self.assertIsNone(c.powering)
        self.assertEqual(c.sleep, "awake")

    def test_suspend_refusal_wakes_the_display(self):
        c = self.connect()
        c.on_system(self.odin_state())
        c.do_suspend()
        c.on_system(dict(reply_to="power", ok=False, error="busy"))
        self.assertEqual(c.sleep, "awake")
        self.assertIsNone(c.powering)
        self.assertIn("couldn't sleep", c.toasts_said[-1])

    def test_settings_power_shows_sleep_and_auto_sleep_picker(self):
        c = self.connect()
        c.on_system(self.odin_state())
        self.press(*TO_GEAR, "confirm")
        self.to("system")
        groups = c.settings_view()["groups"]
        self.assertEqual([r["label"] for r in groups[1]["rows"][1:]], ["Sleep", "Restart", "Shut down"])
        self.assertEqual(groups[1]["rows"][0]["label"], "Auto sleep")
        self.assertEqual(groups[1]["rows"][0]["detail"], "15 minutes")

        self.to("system", "Auto sleep")
        self.press("confirm")
        self.assertEqual(c.picker_view()["title"], "Auto sleep")
        self.press("down", "confirm")  # 30 minutes
        self.assertEqual(self.system.last("set_auto_sleep"), {"cmd": "set_auto_sleep", "seconds": 1800})

    def test_idle_auto_sleep_timeline_in_launcher_and_game(self):
        c = self.connect()
        c.on_system(self.odin_state())
        self.idle(121)
        self.assertEqual(c.sleep, "dim")
        self.idle(180)
        self.assertEqual(c.sleep, "off")
        self.assertIsNone(self.system.last("power"))
        self.idle(590)
        self.assertIsNone(self.system.last("power"))
        self.idle(15)
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "suspend"})

        # Start a game after resume. The pause at screen-off counts toward
        # the same 15 minutes as the time spent idle in the game.
        c.on_system(self.odin_state(idle_power={"resume_seq": 1}))
        self.system.sent.clear()
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.idle(299)
        self.assertEqual(c.sleep, "awake")
        self.idle(2)
        self.assertEqual((c.sleep, c.state), ("dim", "running"))
        self.idle(298)
        self.assertNotIn("home", self.sup.cmds())
        self.idle(2)
        self.assertIsNotNone(self.sup.last("home"))
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual(c.sleep, "off")
        self.idle(290)
        self.assertIsNone(self.system.last("power"))
        self.idle(15)
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "suspend"})
        c.on_system(self.odin_state(idle_power={"resume_seq": 2}))
        self.assertEqual((c.sleep, c.state, c.game), ("awake", "paused", "a1"))
        self.assertNotIn("quit", self.sup.cmds())

    def test_shorter_suspend_timer_still_dims_and_waits_for_game_pause(self):
        c = self.connect(state="running")
        display = {**ODIN_DSI_DISPLAY, "screen": {"off_s": 0, "power": "on"}}
        c.on_system(self.odin_state(display=display, idle_power={"sleep_s": 300}))
        self.idle(121)
        self.assertEqual(c.sleep, "dim")
        self.idle(180)
        self.assertIsNotNone(self.sup.last("home"))
        self.assertIsNone(self.system.last("power"))
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "suspend"})
        c.on_system({"reply_to": "power", "ok": False, "error": "busy"})
        self.idle(119)
        self.assertEqual((c.sleep, c.state), ("awake", "paused"))
        self.assertEqual(self.system.cmds().count("power"), 1)

    def test_input_while_waiting_for_pause_rearms_timer_even_if_dim_was_skipped(self):
        c = self.connect(state="running")
        c.on_system(self.odin_state(idle_power={"sleep_s": 60}))  # shorter than the dimming floor
        self.idle(61, step=1)
        self.assertEqual((self.sup.cmds().count("home"), c.sleep), (1, "awake"))
        c.on_input({"event": "game_activity"})
        self.idle(61, step=1)
        self.assertEqual(self.sup.cmds().count("home"), 2)

    def test_game_idle_inhibit_and_hardware_volume_keys(self):
        c = self.connect(state="running")
        c.on_system(self.odin_state(idle_power={"inhibited": True}))
        self.idle(1800, step=30)
        self.assertEqual(c.sleep, "awake")
        c.on_system(self.odin_state())
        self.idle(301)
        self.assertEqual(c.sleep, "dim")
        c.on_system(self.odin_state(sound={"volume": 75, "key_seq": 1}))
        self.idle(299)
        self.assertEqual(c.sleep, "awake")
        self.assertNotIn("home", self.sup.cmds())
        self.assertIsNone(self.system.last("power"))

    def test_a_volume_key_neither_lights_a_dark_screen_nor_puts_off_suspend(self):
        c = self.connect()
        c.on_system(self.odin_state())
        self.idle(301)
        self.assertEqual(c.sleep, "off")
        for key in range(1, 60):
            self.idle(10)
            c.on_system(self.odin_state(sound={"volume": 75, "key_seq": key}))
            self.assertEqual(c.sleep, "off")
        self.idle(15)
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "suspend"})

    def test_docked_game_pauses_with_the_display_without_suspending(self):
        c = self.connect(state="running")
        c.on_system({**system_state(), "device": ODIN_DEVICE})
        self.idle(301)
        self.assertEqual(c.sleep, "dim")
        self.idle(3290, step=10)
        self.assertNotIn("home", self.sup.cmds())
        self.idle(10)
        self.assertIsNotNone(self.sup.last("home"))
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.idle(3600, step=60)
        self.assertEqual(c.sleep, "off")
        self.assertIsNone(self.system.last("power"))

    def test_a_game_on_the_tv_keeps_its_hour_when_the_outputs_cant_be_read(self):
        docked = {**system_state(), "device": ODIN_DEVICE}
        c = self.connect(state="running")
        c.on_system(docked)
        self.idle(700)
        c.on_system({**docked, "display": {**docked["display"], "outputs": []}})
        self.idle(60)
        self.assertNotIn("home", self.sup.cmds())

    def test_a_tv_in_standby_does_not_suspend_the_console_in_its_dock(self):
        """The TV loses its signal, goes to standby and drops the connection:
        the same outputs as out of the dock, but still on the dock's power.
        Suspended, it would take its power button to wake it, not a controller."""
        plugged = {"percent": 100, "status": "not_charging", "charging": False, "low": False, "plugged_in": True}
        home = {"event": "press", "action": "home", "slot": 0, "key": "p0", "repeat": False}
        c = self.connect()
        c.on_system({**system_state(), "device": ODIN_DEVICE, "battery": plugged})
        self.idle(301)
        self.assertEqual(c.sleep, "off")
        c.on_system(self.odin_state(battery=plugged))
        self.assertFalse(c.is_docked())
        self.idle(7200, step=60)
        self.assertEqual(c.sleep, "off")
        self.assertIsNone(self.system.last("power"))
        c.on_input(home)
        self.assertEqual(c.sleep, "awake")
        self.press(*TO_GEAR, "confirm")
        self.to("system")
        self.assertIn("docked", c.settings_view()["groups"][1]["rows"][0]["hint"])

        # A game goes by the screen it's on, the handheld's own.
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.idle(601)
        self.assertIsNotNone(self.sup.last("home"))
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.idle(7200, step=60)
        self.assertIsNone(self.system.last("power"))

        # Lifted out, and later put on a charger: a handheld again.
        c.on_input(home)
        c.on_system(self.odin_state(battery={**plugged, "status": "discharging", "plugged_in": False}))
        c.on_system(self.odin_state(battery=plugged))
        self.idle(890)
        self.assertIsNone(self.system.last("power"))
        self.idle(15)
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "suspend"})

    def test_handheld_without_suspend_support_still_pauses_and_turns_off_display(self):
        c = self.connect(state="running")
        device = {**ODIN_DEVICE, "power": {"has_battery": True, "can_suspend": False}}
        c.on_system(self.odin_state(device=device))
        self.idle(301)
        self.assertEqual(c.sleep, "dim")
        self.assertNotIn("home", self.sup.cmds())
        self.idle(300)
        self.assertIsNotNone(self.sup.last("home"))
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.idle(900, step=30)
        self.assertEqual(c.sleep, "off")
        self.assertIsNone(self.system.last("power"))

    def test_docked_handheld_pauses_auto_sleep_and_stays_on_by_default(self):
        c = self.connect()
        c.on_system({**system_state(), "device": ODIN_DEVICE})
        self.assertTrue(c.is_docked())

        # Settings > System > Power keeps Sleep action, switches idle picker to Auto shut down with docked note.
        self.press(*TO_GEAR, "confirm")
        self.to("system")
        groups = c.settings_view()["groups"]
        self.assertEqual([r["label"] for r in groups[1]["rows"][1:]], ["Sleep", "Restart", "Shut down"])
        self.assertEqual(groups[1]["rows"][0]["label"], "Auto shut down")
        self.assertEqual(groups[1]["rows"][0]["detail"], "Never")
        self.assertIn("docked", groups[1]["rows"][0]["hint"])
        self.assertFalse(groups[1]["note"])

        self.idle(14410, step=60)
        self.assertEqual(c.sleep, "off")
        self.assertIsNone(self.system.last("power"))

        # Undocking back to DSI-1 restores Auto sleep (15m).
        c.on_system(self.odin_state())
        self.assertFalse(c.is_docked())
        self.assertEqual(c.settings_view()["groups"][1]["rows"][0]["label"], "Auto sleep")

    def test_docked_handheld_honors_auto_poweroff_when_enabled(self):
        c = self.connect()
        c.on_system({**system_state(), "device": ODIN_DEVICE,
                     "idle_power": {"sleep_s": 900, "poweroff_s": 14400}})
        self.idle(14390, step=60)
        self.assertIsNone(self.system.last("power"))
        self.idle(15)
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "poweroff"})

    def test_long_suspend_across_rtc_checks_does_not_false_timeout(self):
        c = self.connect()
        c.on_system(self.odin_state())
        c.do_suspend()
        c.on_system(self.odin_state(power={"action": "suspend", "state": "going", "detail": None}))
        # Cumulative monotonic time past POWER_GIVE_UP_S while system still holds suspend/going.
        self.advance(65)
        self.assertEqual(c.powering, "suspend")
        self.assertEqual(c.toasts_said, [])
        # Another RTC check crosses the next deadline while the supervisor
        # is acknowledging the lock for a silent return to sleep.
        self.advance(59)
        c.on_system(self.odin_state(power={"action": "suspend", "state": "quitting", "detail": None}))
        c.woken_by("pad_connected", None, False)
        self.advance(2)
        self.assertEqual(c.powering, "suspend")
        self.assertEqual(c.sleep, "off")
        self.assertIsNone(self.system.last("screen_power"))
        self.assertEqual(c.toasts_said, [])
        c.on_system(self.odin_state(idle_power={"resume_seq": 1}))
        self.assertIsNone(c.powering)
        self.assertEqual(c.sleep, "awake")
        self.assertEqual(c.toasts_said, [])

    def test_idle_inhibit_blocks_idle_power_and_resets_countdown_on_release(self):
        # Wired console: screen still turns off at 5m, but 4h auto-poweroff stays blocked while inhibited.
        c = self.connect()
        wired_inhibited = {**system_state(), "idle_power": {"sleep_s": 900, "poweroff_s": 14400, "inhibited": True}}
        c.on_system(wired_inhibited)
        self.idle(20000, step=60)
        self.assertEqual(c.sleep, "off")
        self.assertIsNone(self.system.last("power"))

        # Releasing the inhibit starts a fresh 4h countdown without immediately shutting down or waking screen.
        wired_free = {**system_state(), "idle_power": {"sleep_s": 900, "poweroff_s": 14400}}
        c.on_system(wired_free)
        self.assertEqual(c.sleep, "off")
        self.assertIsNone(self.system.last("power"))
        self.idle(14300, step=60)
        self.assertIsNone(self.system.last("power"))
        self.idle(120, step=10)
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "poweroff"})

        # Handheld: auto-sleep blocked while inhibited, then fires 15m after release.
        c2 = self.connect()
        c2.on_system(self.odin_state(idle_power={"inhibited": True}))
        self.system.sent.clear()
        self.idle(1800, step=30)
        self.assertIsNone(self.system.last("power"))
        c2.on_system(self.odin_state())
        self.idle(880, step=20)
        self.assertIsNone(self.system.last("power"))
        self.idle(30, step=5)
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "suspend"})


if __name__ == "__main__":
    unittest.main()
