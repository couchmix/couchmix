#!/usr/bin/env python3
"""Unit tests for Settings in console.py
(its sections, and the settings in each), the power menu, the
display mode on trial, low storage, and home's place and the appearance setting
across a restart. couchmix-system's state comes from the real
service's Display (system/couchmix_system) over a recorded TV, so the
launcher reads what the service sends. Standard library only:

  python3 -m unittest tests.test_console_settings      (from launcher/)
"""

import json
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(REPO, "system"))
sys.path.insert(0, os.path.join(REPO, "system", "tests"))
sys.path.insert(0, HERE)

from couchmix_launcher.console import (KEEP_AFTER_S, LOW_STORAGE, NO_SYSTEM, PLACE_SAVE_S,  # noqa: E402
                                       POWER_GIVE_UP_S, Console, mode_of, read_place)
from couchmix_launcher.navigation import LauncherMenus  # noqa: E402
from couchmix_system.display import Display  # noqa: E402
from test_console import GAMES, TO_GEAR, Base, Clock, Sock, game  # noqa: E402
from test_display import FakeRandr, FakeSettings  # noqa: E402


def system_state(tv="samsung-4k30", volume=80, muted=False, power=None, trial=None):
    """A "system" event as couchmix-system sends it, for a recorded TV
    after its first pass (the 4K30 Samsung is then at 1080p60)."""
    d = Display(FakeRandr(tv), FakeSettings(), lambda *a, **k: None, time.monotonic)
    d.refresh("start")
    if trial:
        d.choose(None, trial)
    return {"event": "system", "display": d.wire(),
            "sound": {"volume": volume, "muted": muted, "step": 5,
                      "output": "Built-in Audio Digital Stereo (HDMI)", "error": None},
            "power": power}


class SystemBase(Base):
    def setUp(self):
        super().setUp()
        self.system = Sock()
        self.c = LauncherMenus(self.sup, self.inp, self.bt, self.log, self.timer, clock=self.clock,
                               system=self.system)

    def settings(self, **state):
        c = self.connect()
        c.on_system(system_state(**state))
        self.press(*TO_GEAR, "confirm")  # the header's gear
        self.assertEqual(c.screen, "settings")
        return c

    def to(self, section, row=None):
        """Settings' section, and with row, in among its settings on the
        one that says row."""
        c = self.c
        if c.browsing_tabs:
            self.press("down")
        if c.pane:
            self.press("back")
        distance = [s for s, _ in c.sections()].index(section) - c.set_sel
        self.press(*(["down" if distance > 0 else "up"] * abs(distance)))
        self.assertEqual(c.section(), section)
        if row is None:
            return
        self.press("confirm")
        for _ in range(60):
            if self.focused() == row:
                return
            self.press("down")
        self.fail(f"no {row!r} in {section}")

    def focused(self):
        return next((r["label"] for g in self.c.settings_view()["groups"] for r in g["rows"] if r["focused"]), None)

    def rows(self, group=None):
        """{label: detail} of the section's rows in view (one group's)."""
        groups = self.c.settings_view()["groups"]
        return {r["label"]: r["detail"] for g in (groups if group is None else [groups[group]]) for r in g["rows"]}

    def ticked(self):
        return [r["label"] for g in self.c.settings_view()["groups"] for r in g["rows"] if r["check"]]


class BluetoothAudio(SystemBase):
    BUDS = "AA:BB:CC:DD:EE:01"
    BOX = "AA:BB:CC:DD:EE:02"

    def sound(self):
        c = self.settings()
        c.on_system({**system_state(), "device": {"audio": {"bluetooth": True}}})
        self.to("sound", "Pair headphones or speaker")
        self.assertNotIn("audio_scan_start", self.bt.cmds())
        return c

    def found(self, sid, address, rssi, **props):
        self.c.on_bt(dict(event="found", session=sid, kind="audio", verdict="audio_candidate",
                          address=address, rssi=rssi, **props))

    def scan(self):
        c = self.sound()
        self.press("confirm")
        self.assertEqual(self.bt.sent[-1], dict(cmd="audio_scan_start", transport="bredr", rssi_min=-85))
        c.on_bt(dict(reply_to="audio_scan_start", ok=True, session={"id": 1}))
        return c

    def test_capability_and_adapter_required(self):
        c = self.sound()
        c.on_bt(dict(event="adapter", present=False))
        self.assertEqual(c.settings_view()["groups"][-1]["note"], "No Bluetooth adapter found.")
        self.bt.up = False
        c.on_bt_down()
        self.assertEqual(c.settings_view()["groups"][-1]["tone"], "bad")
        for audio in (None, {}, {"bluetooth": 1}, {"bluetooth": False}):
            c.on_system({**system_state(), "device": {"audio": audio}})
            self.assertNotIn("Bluetooth audio", [g["label"] for g in c.settings_view()["groups"]])
        self.assertNotIn("audio_scan_start", self.bt.cmds())

    def test_scan_follows_screen_and_ignores_obsolete_replies(self):
        c = self.sound()
        self.press("confirm", "back", "confirm")
        self.assertEqual(self.bt.cmds()[-3:], ["audio_scan_start", "audio_scan_stop", "audio_scan_start"])
        c.on_bt(dict(reply_to="audio_scan_start", ok=True, session={"id": 8}))
        self.found(8, self.BOX, -30)
        self.assertFalse(c.audiopair_view()["rows"])
        c.on_bt(dict(reply_to="audio_scan_start", ok=True, session={"id": 9}))
        self.found(9, self.BUDS, -56)
        c.on_bt(dict(event="session_done", session=8, result="canceled"))
        self.assertEqual(c.audiopair_view()["total"], 1)
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.assertEqual(self.bt.cmds()[-1], "audio_scan_stop")
        self.assertFalse(c.audiopair_view())

    def test_controller_pairing_takes_over_and_adapter_loss_stops_discovery(self):
        c = self.scan()
        self.found(1, self.BUDS, -45)
        c.on_bt(dict(event="adapter", present=False))
        self.assertEqual(self.bt.cmds()[-1], "audio_scan_stop")
        self.assertFalse(c.audiopair_view()["rows"])
        self.press("confirm")
        self.assertNotIn("pair_device", self.bt.cmds())
        c.on_bt(dict(event="adapter", present=True))
        self.assertEqual(self.bt.cmds()[-1], "audio_scan_start")
        c.open_pairing("no_pad")
        self.assertEqual(self.bt.cmds()[-2:], ["audio_scan_stop", "pair_start"])

    def test_selection_stays_on_same_address_as_stronger_devices_arrive(self):
        c = self.scan()
        self.found(1, self.BUDS, -72, name="Buds", paired=True)
        self.assertEqual(c.audiopair_view()["index"], 0)
        self.found(1, self.BOX, -51, name="Box")
        self.found(1, self.BUDS, -72, name="New name", paired=True)
        view = c.audiopair_view()
        self.assertEqual([d["name"] for d in view["rows"]], ["Box", "New name"])
        self.assertEqual(view["index"], 1)
        self.press("confirm", "confirm")
        self.assertEqual(self.bt.sent[-1], {"cmd": "connect", "address": self.BUDS})
        self.assertEqual(self.bt.cmds().count("connect"), 1)
        self.assertEqual(c.audiopair_view()["rows"][1]["state"], "connecting")
        c.on_bt(dict(reply_to="connect", ok=True, connected=True, address=self.BUDS))
        self.assertEqual(c.screen, "settings")
        self.assertIn("Connected to New name", c.toasts_said)

    def test_late_reply_cannot_finish_next_selection_and_session_done_is_terminal(self):
        c = self.sound()
        c.on_bt(dict(reply_to="list", ok=True, pads=[], audio=[
            dict(name="Buds", address=self.BUDS), dict(name="Box", address=self.BOX)]))
        c.audio_action("connect", self.BUDS)
        # A spontaneous connection can arrive before the command reply.
        c.on_bt(dict(event="connected", kind="audio", address=self.BUDS))
        c.audio_action("connect", self.BOX)
        c.on_bt(dict(reply_to="connect", ok=False, error="busy"))
        self.assertEqual(c.audio_job["address"], self.BOX)
        c.on_bt(dict(reply_to="connect", ok=True, address=self.BOX, session={"id": 3}))
        c.on_bt(dict(event="session_done", session=2, result="canceled"))
        self.assertEqual(c.audio_job["id"], 3)
        c.on_bt(dict(event="session_done", session=3, result="connected", address=self.BOX))
        self.assertIsNone(c.audio_job)
        self.assertEqual(c.toasts_said, ["Connected to Buds", "Connected to Box"])

    def test_forgetting_while_connecting_does_not_toast_a_failure(self):
        c = self.sound()
        c.on_bt(dict(reply_to="list", ok=True, pads=[], audio=[dict(name="Box", address=self.BOX)]))
        self.press("down", "confirm", "confirm")
        c.on_bt(dict(reply_to="connect", ok=True, address=self.BOX, session={"id": 7}))
        self.press("confirm", "down", "confirm", "left", "confirm")
        self.assertEqual(self.bt.sent[-1], dict(cmd="forget", address=self.BOX))
        c.on_bt(dict(event="failed", session=7, address=self.BOX, reason="canceled"))
        c.on_bt(dict(event="session_done", session=7, result="canceled"))
        c.on_bt(dict(event="forgotten", address=self.BOX, reason="forget"))
        self.assertIsNone(c.audio_job)
        self.assertEqual(c.toasts_said, [])

    def test_missing_failure_event_restarts_discovery_and_retries_the_saved_bond(self):
        c = self.scan()
        self.found(1, self.BUDS, -52, name="Buds")
        self.press("confirm")
        c.on_bt(dict(reply_to="pair_device", ok=True, address=self.BUDS, session={"id": 2}))
        c.on_bt(dict(event="paired", session=2, address=self.BUDS))
        c.on_bt(dict(event="session_done", session=2, result="connect_failed"))
        view = c.audiopair_view()
        self.assertTrue(view["scanning"])
        self.assertFalse(view["busy"])
        self.assertEqual(view["rows"][0]["error"], "Couldn't connect.")
        self.press("confirm")
        self.assertEqual(self.bt.sent[-1], dict(cmd="connect", address=self.BUDS))

    def test_refused_power_resumes_scan_and_gamepad_home_stops_it_before_resume(self):
        c = self.scan()
        c.start_powering("reboot")
        self.assertFalse(c.audiopair_view()["scanning"])
        c.on_system({"reply_to": "power", "ok": False, "error": "busy"})
        self.assertEqual(self.bt.cmds()[-1], "audio_scan_start")
        self.assertTrue(c.audiopair_view()["scanning"])
        c.state, c.game = "paused", "a1"
        c.on_input({"event": "press", "action": "home", "slot": 0, "sent": "resume"})
        self.assertTrue(c.resume_pending)
        self.assertFalse(c.audiopair_view()["scanning"])
        self.assertEqual(self.bt.cmds()[-1], "audio_scan_stop")

    def test_system_loss_disables_discovered_and_saved_actions(self):
        c = self.scan()
        self.found(1, self.BUDS, -42)
        self.system.up = False
        c.on_system_down()
        self.assertEqual(self.bt.cmds()[-1], "audio_scan_stop")
        self.assertFalse(c.audiopair_view()["rows"])
        self.press("confirm")
        self.assertNotIn("pair_device", self.bt.cmds())
        self.system.up = True
        c.on_system({**system_state(), "device": {"audio": {"bluetooth": True}}})
        self.press("back")
        c.on_bt(dict(reply_to="list", ok=True, pads=[], audio=[dict(name="Box", address=self.BOX)]))
        self.press("down", "confirm")
        self.assertEqual(c.picker["kind"], "btaudio")
        c.on_system({**system_state(), "device": {"audio": {"bluetooth": False}}})
        self.assertIsNone(c.picker)

    def test_failure_after_back_toasts_without_restarting_discovery(self):
        c = self.scan()
        self.found(1, self.BOX, -40, name="Box")
        self.press("confirm")
        self.assertEqual(self.bt.cmds()[-2:], ["audio_scan_stop", "pair_device"])
        c.on_bt(dict(reply_to="pair_device", ok=True, address=self.BOX, session={"id": 2}))
        self.press("back")
        c.on_bt(dict(event="failed", session=2, address=self.BOX, reason="pair_failed"))
        self.assertIn("Couldn't pair with Box.", c.toasts_said)
        self.assertEqual(c.screen, "settings")
        self.assertEqual(self.bt.cmds().count("audio_scan_start"), 1)

    def test_removed_and_repaired_devices_and_job_state_matching(self):
        c = self.scan()
        self.found(1, self.BUDS, -40, name="Buds", paired=True)
        self.found(1, self.BOX, -55, name="Box")
        # Removing a temporary audio device drops it from the picker immediately.
        c.on_bt(dict(event="found", session=1, kind="audio", verdict="removed", address=self.BOX, rssi=-55))
        self.assertEqual([r["address"] for r in c.audiopair_view()["rows"]], [self.BUDS])
        # Re-add Box, start pairing Buds, then remove Buds while Box remains: Box must not show "pairing".
        self.found(1, self.BOX, -55, name="Box")
        self.press("confirm")
        self.assertEqual(self.bt.sent[-1], dict(cmd="connect", address=self.BUDS))
        c.on_bt(dict(reply_to="connect", ok=True, address=self.BUDS, session={"id": 2}))
        c.on_bt(dict(event="forgotten", kind="audio", address=self.BUDS, reason="repair"))
        self.assertFalse(c.audio_found[self.BUDS]["paired"])
        saved_buds = c.audio_found.pop(self.BUDS)
        view = c.audiopair_view()
        self.assertEqual([r["state"] for r in view["rows"]], [""])
        c.audio_found[self.BUDS] = saved_buds
        c.on_bt(dict(event="failed", session=2, address=self.BUDS, reason="pair_failed"))
        # Failure prunes other devices discovered before the attempt while keeping the failed row's error.
        rows = c.audiopair_view()["rows"]
        self.assertEqual([(r["address"], r["error"]) for r in rows], [(self.BUDS, "Couldn't connect.")])
        # After repair cleared paired=False, retrying sends pair_device, not connect.
        self.press("confirm")
        self.assertEqual(self.bt.sent[-1], dict(cmd="pair_device", address=self.BUDS))

    def test_rssi_jitter_keeps_row_order_until_a_large_shift(self):
        c = self.scan()
        self.found(1, self.BUDS, -50, name="Buds")
        self.found(1, self.BOX, -52, name="Box")
        self.assertEqual([r["name"] for r in c.audiopair_view()["rows"]], ["Buds", "Box"])
        # Ordinary radio wobble updates live signal strength without swapping rows.
        self.found(1, self.BOX, -48, name="Box")
        self.found(1, self.BUDS, -55, name="Buds")
        rows = c.audiopair_view()["rows"]
        self.assertEqual([(r["name"], r["rssi"]) for r in rows], [("Buds", -55), ("Box", -48)])
        self.assertTrue(all("sort_rssi" not in r for r in rows))
        # A large signal jump (>= 10 dB) re-sorts while keeping focus on the same address.
        self.found(1, self.BOX, -35, name="Box")
        view = c.audiopair_view()
        self.assertEqual([(r["name"], r["rssi"]) for r in view["rows"]], [("Box", -35), ("Buds", -55)])
        self.assertEqual(view["index"], 1)

    def test_saved_devices_are_separate_from_pads_and_sorted_connected_first(self):
        c = self.sound()
        saved = [{"name": "Buds", "address": self.BUDS, "connected": True, "battery": 75},
                 {"name": "Amp", "address": self.BOX, "connected": False}]
        c.on_bt(dict(reply_to="list", ok=True, pads=[], audio=saved[::-1]))
        self.assertEqual(c.bt_pads, [])
        self.assertEqual(list(self.rows(-1).items()), [("Buds", "Battery 75%"), ("Amp", "Not connected")])
        self.press("down", "down", "confirm", "confirm")
        self.assertEqual(self.bt.sent[-1], dict(cmd="connect", address=self.BOX))
        self.assertEqual(self.rows()["Amp"], "Connecting...")
        c.on_bt(dict(reply_to="connect", ok=False, error="busy"))
        self.assertIn("Couldn't connect to Amp.", c.toasts_said)
        self.assertNotIn("audio_scan_start", self.bt.cmds())


class SettingsScreen(SystemBase):
    def test_from_the_gear(self):
        c = self.connect()
        self.press(*TO_GEAR, "confirm")
        self.assertEqual(c.screen, "settings")
        self.assertEqual(self.system.cmds(), ["info"])
        self.assertEqual(self.sup.cmds()[-1], "storage")
        self.press("back")
        self.assertEqual((c.screen, c.bar, c.browsing_tabs), ("settings", "gear", True))

    def test_the_sections_and_display(self):
        c = self.settings()
        c.on_sup({"reply_to": "storage", "ok": True, "free": 41_200_000_000, "total": 63_000_000_000})
        v = c.settings_view()
        self.assertEqual((v["focus"], v["pane"], v["title"]), (0, False, "Display"))
        self.assertEqual(v["sections"], [{"label": label} for label in
                         ("Display", "Sound", "Controllers", "Network", "Storage", "Restrictions",
                          "System", "Updates", "About")])
        self.assertEqual(self.rows(), {"TV mode": "Automatic · 1920 × 1080 at 60 Hz",
                                       "Screen off after": "5 minutes", "Appearance": "Automatic",
                                       "Background": "Paper waves · 55%"})
        group, = v["groups"]
        self.assertEqual(group["more"], "")
        for row in group["rows"]:
            self.assertEqual((row["kind"], row["opens"], row["focused"]), ("picker", True, False))

    def test_a_and_right_go_in_b_and_left_come_out(self):
        c = self.settings()
        self.press("left")
        self.assertEqual((c.screen, c.pane), ("settings", False))
        self.press("right")
        self.assertEqual((c.pane, self.focused()), (True, "TV mode"), "on the TV mode")
        self.press("left")
        self.assertFalse(c.pane)
        self.press("confirm", "down")
        self.assertEqual(self.focused(), "Screen off after")
        self.press("back")
        self.assertEqual((c.screen, c.pane, c.set_sel), ("settings", False, 0))
        self.press("back")
        self.assertEqual((c.screen, c.bar, c.browsing_tabs), ("settings", "gear", True))

    def test_hints_follow_the_controller_and_the_focused_control(self):
        c = self.settings()
        c.pads = [{"key": "dual", "slot": 0, "layout": "playstation"}]

        def hints():
            return [(h["key"], h["label"]) for h in c.settings_view()["hints"]]

        self.assertEqual(hints(), [("×", "Select"), ("○", "Back")])
        self.press("confirm")
        self.assertEqual(hints()[0], ("×", "Change"))
        self.to("sound", "Volume")
        self.assertEqual(hints(), [("horizontal", "Adjust volume"), ("○", "Back")])
        self.press("down")
        self.assertEqual(hints()[0], ("×", "Turn on"))
        c.on_system(system_state(muted=True))
        self.assertEqual(hints()[0], ("×", "Turn off"))
        mute = c.settings_view()["groups"][0]["rows"][1]
        self.assertEqual((mute["kind"], mute["check"], mute["opens"]), ("toggle", True, False))

    def test_automatic_and_pinned_appearance(self):
        c = self.settings()
        for hour in range(24):
            c.local_hour = hour
            self.assertEqual(c.theme_view()["light"], 5 <= hour < 19, hour)
        c.set_background("light")
        self.assertTrue(c.theme_view()["light"])
        c.set_background("auto")
        self.assertFalse(c.theme_view()["light"])
        c.set_background("dark")
        c.local_hour = 12
        self.assertFalse(c.theme_view()["light"])

    def test_background_preview_leaves_the_saved_choice_ticked_until_apply(self):
        c = self.settings()
        self.to("display", "Background")
        self.press("confirm", "down", "left")
        view = c.picker_view()
        self.assertEqual((view["title"], view["wallpaper"], view["strength"]), ("Background", "cover", 50))
        self.assertEqual([r["label"] for r in view["rows"]], ["Paper waves", "Cover light", "Fading dots", "Flat"])
        self.assertEqual([r["label"] for r in view["rows"] if r["check"]], ["Paper waves"])
        self.assertEqual([r["label"] for r in view["rows"] if r["focused"]], ["Cover light"])
        self.press("back")
        self.assertEqual((self.focused(), c.wallpaper_strength), ("Background", 55))
        self.press("confirm", "down", "down", "right", "confirm")
        self.assertEqual(self.rows()["Background"], "Fading dots · 60%")
        for hour in (12, 22):
            c.local_hour = hour
            theme = c.theme_view()
            self.assertEqual((theme["light"], theme["wallpaper"], theme["strength"]), (hour == 12, "dots", 60))
        self.press("confirm", "down", "right", "home")
        self.assertEqual((c.screen, c.picker, c.wallpaper, c.wallpaper_strength), ("home", None, "dots", 60))

    def test_strength_stops_at_the_limits_and_flat_keeps_the_previous_level(self):
        c = self.settings()
        self.to("display", "Background")
        self.press("confirm", *(["left"] * 21))
        self.assertEqual(c.picker_view()["strength"], 5)
        self.press(*(["right"] * 21))
        self.assertEqual(c.picker_view()["strength"], 100)
        self.press("down", "down", "down", "left")
        self.assertEqual(c.picker_view()["strength"], 100)
        self.press("confirm")
        self.assertEqual(self.rows()["Background"], "Flat")
        self.press("confirm", "up")
        self.assertEqual(c.picker_view()["strength"], 55)

    def test_controllers(self):
        """Pair a controller, then the pads, by player number: A on Pair
        opens the pairing screen, which comes back here."""
        c = self.settings()
        self.to("controllers")
        self.assertEqual(self.bt.cmds()[-1], "list", "the paired pads, as they are now")
        self.press("confirm")
        self.assertEqual(self.focused(), "Pair a controller")
        self.press("confirm")
        self.assertEqual(c.screen, "pairing")
        self.press("back")
        self.assertEqual((c.screen, c.section(), c.pane, self.focused()),
                         ("settings", "controllers", True, "Pair a controller"))

    def test_display_and_sound_errors_stand_out_from_waiting_notes(self):
        c = self.settings()
        for section in ("display", "sound"):
            self.to(section)
            c.sys[section] = {}
            self.assertEqual(c.settings_view()["groups"][0]["tone"], "muted")
            c.sys[section]["error"] = "No response"
            self.assertEqual(c.settings_view()["groups"][0]["tone"], "bad")

    def test_sound(self):
        c = self.settings()
        self.to("sound")
        self.assertEqual(self.rows(), {"Volume": "80%", "Mute": "Off", "Audio output": "Built-in Audio Digital Stereo (HDMI)"})
        self.press("confirm")
        self.press("right", "right", "left", "confirm")
        self.assertEqual(self.system.sent[-3:], [{"cmd": "volume", "step": 1}, {"cmd": "volume", "step": 1},
                                                 {"cmd": "volume", "step": -1}])
        self.assertTrue(c.pane, "left on the volume turns it down, and stays")
        self.press("down")
        self.press("confirm")
        self.assertEqual(self.system.sent[-1], {"cmd": "mute"})
        c.on_system(system_state(volume=85, muted=True))
        volume = c.settings_view()["groups"][0]["rows"][0]
        self.assertEqual((volume["detail"], volume["level"], volume["tone"]), ("Muted", 0.85, "muted"))
        self.assertEqual(self.ticked(), ["Mute"])

    def test_the_sections_stop_at_the_ends_and_about_asks_again(self):
        c = self.settings()
        self.press("up")
        self.assertEqual(c.set_sel, 0)
        self.to("about")
        self.assertEqual(self.system.cmds()[-1], "info", "uptime and temperature, fresh")
        self.press("down")
        self.assertEqual(c.section(), "about")
        self.press("up")
        self.assertEqual(c.section(), "updates")
        self.assertEqual(self.sup.cmds()[-1], "update_status")

    def test_accounts_visibility_preserves_section_and_row_focus(self):
        c = self.settings()
        self.to("system", "Game development")
        c.itch_enabled = True
        view = c.settings_view()
        self.assertEqual([s["label"] for s in view["sections"]][-5:],
                         ["Accounts", "Restrictions", "System", "Updates", "About"])
        self.assertEqual((view["focus"], view["title"], self.focused()), (7, "System", "Game development"))
        self.press("confirm")
        c.itch_enabled = False
        view = c.settings_view()
        self.assertEqual((view["focus"], view["title"], self.focused()),
                         (6, "Game development", "Game development laptops"))
        self.press("down", "back")
        self.assertEqual((c.section(), self.focused()), ("system", "Game development"))
        self.press("back", "up")
        self.assertEqual(c.settings_view()["title"], "Restrictions")
        self.assertEqual(self.rows(), {"Turn on restrictions": ""})

    def test_accounts_disappearing_returns_focus_to_the_sidebar(self):
        c = self.settings()
        c.itch_enabled = True
        self.to("accounts")
        self.press("confirm")
        self.assertTrue(c.pane)
        c.itch_enabled = False
        view = c.settings_view()
        self.assertEqual((view["title"], view["pane"], c.pane_key), ("Restrictions", False, None))
        self.assertEqual(view["sections"][view["focus"]]["label"], "Restrictions")

    def test_about(self):
        c = self.settings()
        c.on_system({"reply_to": "info", "ok": True, "uptime_s": 93784, "temperature_c": 57.4,
                     "throttled": {"raw": "0x50000", "now": [], "since_boot": ["under-voltage", "throttled"]},
                     "versions": {"runner": "440d811b6b0a", "launcher": "11c2ae0f00ba", "system": "11c2ae0f00ba",
                                  "console": "11c2ae0f00ba-dirty", "os": "Debian GNU/Linux 13 (trixie)",
                                  "kernel": "6.12.47+rpt-rpi-2712", "labwc": None}})
        self.to("about")
        self.assertEqual(self.rows(0), {"Name": "Not known", "Address": "Not known", "Console ID": "Not known"})
        c.on_system({**system_state(), "identity": {"id": "21a43c32dcb2", "name": "couchmix.local",
                                                    "addresses": ["192.168.1.40", "fd00::40"]}})
        self.assertEqual(self.rows(0), {"Name": "couchmix.local", "Address": "192.168.1.40",
                                        "Console ID": "21a43c32dcb2"})
        self.assertEqual(self.rows(1), {"Developer mode": "Off", "Technical details": ""})
        self.press("confirm")
        self.assertEqual((c.pane, self.focused()), (True, "Developer mode"))
        self.press("down", "confirm")
        self.assertEqual(c.settings_view()["title"], "Technical details")
        lines = self.rows()
        self.assertTrue({"Launcher", "System", "Runner", "Console"} <= lines.keys())
        self.assertEqual(lines["Runner"], "440d811b6b0a")
        self.assertEqual(lines["labwc"], "Not known")
        self.assertEqual(lines["Uptime"], "1 day, 2 hours")
        self.assertEqual(lines["Temperature"], "57 °C")
        self.assertEqual(lines["Throttled"], "Not now. Since it started: under-voltage, throttled")
        self.press("back")
        self.assertEqual((c.settings_view()["title"], self.focused()), ("About", "Technical details"))
        self.assertEqual(Console.throttle_text({"now": ["under-voltage"], "since_boot": []}), "Yes: under-voltage")
        self.assertEqual(Console.throttle_text({"now": [], "since_boot": []}), "No")

    def test_about_uses_live_device_capabilities(self):
        c = self.settings()
        c.on_system({**system_state(), "device": {"model": "MINISFORUM UM780L Slim",
                     "diagnostics": {"has_throttle_sensor": False},
                     "hardware_warnings": [{"summary": "NVIDIA graphics are unsupported."}],
                     "power": {"power_button_names": ["Power Button"]}}})
        self.to("about")
        self.assertEqual(self.rows()["Model"], "MINISFORUM UM780L Slim")
        self.assertEqual(self.rows()["Technical details"], "Hardware warning")
        self.press("confirm", "down", "confirm")
        self.assertNotIn("Throttled", self.rows())
        self.assertEqual(self.rows()["Hardware"], "NVIDIA graphics are unsupported.")
        self.assertEqual(c.sys["device"]["power_button_names"], ["Power Button"])

    def test_hardware_warnings_leave_all_diagnostics_reachable(self):
        c = self.settings()
        c.on_system({**system_state(), "device": {"diagnostics": {"has_throttle_sensor": True},
                     "hardware_warnings": [{"summary": "Missing firmware."}, {"summary": "No renderer."}]}})
        self.to("about", "Technical details")
        self.press("confirm")
        view = c.settings_view()
        self.assertEqual(view["title"], "Technical details · 1 of 2")
        self.assertEqual(view["hints"][0]["key"], "vertical")
        self.assertFalse(any(r["interactive"] for r in view["groups"][0]["rows"]))
        self.press("down", "down")
        self.assertEqual(c.settings_view()["title"], "Technical details · 2 of 2")
        self.assertIn("Throttled", self.rows())
        self.press("up")
        self.assertEqual(c.technical_page, 0)
        self.press("left")
        self.assertEqual((c.settings_detail, self.focused()), (None, "Technical details"))

    def test_about_model_and_non_pi_throttled(self):
        c = self.settings()
        # ROCK 5C: model present, throttled is None (no vcgencmd).
        c.on_system({"reply_to": "info", "ok": True, "uptime_s": 120, "temperature_c": 44.2, "throttled": None,
                     "versions": {"runner": "440d811b6b0a", "launcher": "11c2ae0f00ba", "system": "11c2ae0f00ba",
                                  "console": "11c2ae0f00ba", "model": "Radxa ROCK 5C",
                                  "os": "Armbian 25.02 (trixie)", "kernel": "6.12.20-rockchip64", "labwc": "0.8.4"}})
        self.to("about")
        self.assertEqual(self.rows()["Model"], "Radxa ROCK 5C")
        self.press("confirm", "down", "confirm")
        lines = self.rows()
        self.assertEqual(lines["Temperature"], "44 °C")
        self.assertNotIn("Throttled", lines)
        # Pi 5: both Model and Throttled are shown.
        c.on_system({"reply_to": "info", "ok": True, "uptime_s": 120, "temperature_c": 51.0,
                     "throttled": {"raw": "0x0", "now": [], "since_boot": []},
                     "versions": {"runner": "440d811b6b0a", "launcher": "11c2ae0f00ba", "system": "11c2ae0f00ba",
                                  "console": "11c2ae0f00ba", "model": "Raspberry Pi 5 Model B Rev 1.0",
                                  "os": "Debian GNU/Linux 13 (trixie)", "kernel": "6.12.47+rpt-rpi-2712",
                                  "labwc": "0.8.4"}})
        self.assertEqual(self.rows()["Throttled"], "No")
        self.press("back")
        self.assertEqual(self.rows()["Model"], "Raspberry Pi 5 Model B Rev 1.0")

    def test_storage(self):
        c = self.settings()
        self.to("storage")
        self.assertEqual(c.settings_view()["groups"][0]["note"], "The console hasn't said yet.")
        c.on_sup({"reply_to": "storage", "ok": True, "free": 41_200_000_000, "total": 63_000_000_000,
                  "reserve": 256 << 20, "games_bytes": 1_300_000_000, "saves_bytes": 12_288})
        self.assertEqual(self.rows(0), {"21.8 GB used": "41.2 GB free", "Total capacity": "63.0 GB",
                                       "Games": "1.3 GB", "Saves": "12 KB",
                                       "Reserved for saves and logs": "268.4 MB"})
        g = c.settings_view()["groups"][0]
        self.assertAlmostEqual(g["rows"][0]["level"], 1 - 41.2 / 63)
        self.assertEqual((g["note"], g["rows"][0]["tone"]), ("", ""))
        # Downloads that stopped part way, kept to resume: with big games,
        # gigabytes, so they're shown when there are any.
        c.on_sup({"reply_to": "storage", "ok": True, "free": 41_200_000_000, "total": 63_000_000_000,
                  "reserve": 256 << 20, "games_bytes": 1_300_000_000, "saves_bytes": 12_288,
                  "downloads_bytes": 9_800_000_000})
        self.assertEqual(list(self.rows(0).items())[4], ("Unfinished downloads", "9.8 GB"))
        # The games' shader caches, when there are any.
        c.on_sup({"reply_to": "storage", "ok": True, "free": 41_200_000_000, "total": 63_000_000_000,
                  "reserve": 256 << 20, "games_bytes": 1_300_000_000, "saves_bytes": 12_288,
                  "caches_bytes": 21_000_000})
        self.assertEqual(list(self.rows(0).items())[4], ("Game caches", "21.0 MB"))
        self.assertEqual(self.rows(1), {"Manage games": ""})
        self.press("right")
        self.assertEqual(self.focused(), "Manage games")
        self.press("confirm")
        self.assertEqual(c.screen, "all")
        self.press("up", "down")  # visiting the Library tab preserves the return path
        self.press("back")
        self.assertEqual((c.screen, c.section(), self.focused()), ("settings", "storage", "Manage games"))
        self.assertEqual(self.sup.cmds()[-1], "storage")
        self.press("back", "back")
        self.assertEqual((c.bar, c.browsing_tabs), ("gear", True))

    def test_power(self):
        c = self.settings()
        self.to("system")
        self.assertEqual(c.settings_view()["groups"][1]["label"], "Power")
        self.assertEqual(self.rows(1), {"Auto shut down": "Never", "Restart": "", "Shut down": ""})
        self.to("system", "Shut down")
        self.press("confirm")
        self.assertEqual((c.power_ask, c.dialog_view()["focus"]), ("poweroff", "no"))
        self.press("back")
        self.press("up", "up")
        self.assertEqual(self.focused(), "Auto shut down")
        self.press("confirm")
        picker = c.picker_view()
        self.assertEqual(picker["title"], "Auto shut down")
        self.assertEqual([r["label"] for r in picker["rows"]],
                         ["30 minutes", "1 hour", "2 hours", "4 hours", "Never"])
        self.assertEqual([r["label"] for r in picker["rows"] if r["check"]], ["Never"])
        self.press("up", "up", "confirm")  # 2 hours
        self.assertEqual(self.system.last("set_auto_poweroff"), {"cmd": "set_auto_poweroff", "seconds": 7200})
        c.on_system({**system_state(), "idle_power": {"poweroff_s": 7200}})
        self.assertEqual(self.rows(1)["Auto shut down"], "2 hours")
        self.press("confirm", "down", "down", "confirm")
        self.assertEqual(self.system.last("set_auto_poweroff"), {"cmd": "set_auto_poweroff", "seconds": 0})

    def test_without_couchmix_system(self):
        self.system.up = False
        c = self.settings()
        self.assertEqual(c.settings_view()["groups"][0]["note"], NO_SYSTEM)
        self.assertEqual(self.rows()["Appearance"], "Automatic", "appearance selection is available offline")
        self.to("sound")
        self.assertEqual(c.settings_view()["groups"][0]["note"], NO_SYSTEM)
        self.to("system", "Restart")
        self.press("confirm", "left", "confirm")
        self.assertEqual(c.toasts_said[-1], NO_SYSTEM)
        self.assertIsNone(c.powering)
        self.to("storage")
        self.assertNotEqual(c.settings_view()["groups"][0]["note"], NO_SYSTEM, "storage is the supervisor's")


class DisplayModes(SystemBase):
    def pick(self, label):
        """In the picker, on the mode that says label."""
        for _ in range(60):
            if next(r["label"] for r in self.c.picker_view()["rows"] if r["focused"]) == label:
                return
            self.press("down")
        self.fail(f"no {label!r} in the picker")

    def test_the_picker(self):
        """A on the TV mode opens the picker: every mode, Automatic first
        (saying what it picks, and that mode not listed again), the one in
        use ticked and focused, seven in view at a time."""
        c = self.settings()
        self.press("confirm")  # among Display's settings, on the TV mode
        self.assertEqual(self.focused(), "TV mode")
        self.press("confirm")
        v = c.picker_view()
        self.assertEqual(v["title"], "TV mode")
        self.assertEqual([(r["label"], r["detail"], r["check"], r["focused"]) for r in v["rows"][:3]],
                         [("Automatic", "1920 × 1080 at 60 Hz", True, True), ("3840 × 2160 at 30 Hz", "", False, False),
                          ("4096 × 2160 at 24 Hz", "", False, False)])
        self.assertEqual((len(v["rows"]), v["more"]), (7, "1–7 of 39"), "the 4K30 TV's 39, 1080p60 as Automatic")
        for _ in range(8):
            self.press("down")
            c.picker_view()  # as the backend does after each press: the window follows
        self.assertEqual(c.picker_view()["more"], "3–9 of 39", "scrolled to the focus")
        for _ in range(40):
            self.press("down")
        self.assertEqual(c.picker_view()["more"], "33–39 of 39", "no wrapping")
        self.press("back")
        self.assertEqual((c.picker_view(), c.screen, self.focused()), ({}, "settings", "TV mode"))
        self.assertEqual(self.system.cmds(), ["info"], "nothing chosen")

    def test_display_settings_fit_below_the_mode_picker(self):
        c = self.settings()
        self.press("confirm", "down")
        self.assertEqual(self.focused(), "Screen off after")
        self.assertEqual([row["label"] for row in c.settings_view()["groups"][0]["rows"]],
                         ["TV mode", "Screen off after", "Appearance", "Background"])

    def test_choose_then_keep(self):
        c = self.settings()
        self.to("display", "TV mode")
        self.press("confirm")
        self.pick("1280 × 720 at 60 Hz")
        self.press("confirm")
        self.assertEqual(self.system.last("set_mode"),
                         {"cmd": "set_mode", "mode": "1280x720@60000", "output": "HDMI-A-1"})
        self.assertEqual(c.picker_view(), {}, "it closes on a choice")
        c.on_system(system_state(trial="1280x720@60000"))
        d = c.dialog_view()
        self.assertEqual((d["kind"], d["title"], d["yes"], d["no"], d["focus"]),
                         ("keep", "Keep this display mode?", "Keep", "Go back", "yes"))
        self.assertEqual(d["body"], "1280 × 720 at 60 Hz. If you don't answer, it goes back in 15 s.")
        self.advance(5)
        self.assertIn("goes back in 10 s", c.dialog_view()["body"])
        self.press("down")  # nothing but left, right, A and B
        self.press("confirm")
        self.assertEqual(self.system.cmds()[-1], "keep_mode")
        self.assertEqual(c.dialog_view(), {})
        c.on_system(system_state(trial="1280x720@60000"))  # sent before the keep arrived
        self.assertEqual(c.dialog_view(), {}, "the same trial doesn't come back")

    def test_an_a_into_the_dark_doesnt_keep_it(self):
        """The A that chose the mode, pressed again while the TV is still
        dark taking it: not a Keep. B still goes back at once, and so does
        A on Go back."""
        c = self.settings()
        self.press("confirm", "confirm", "down", "confirm")
        self.assertEqual(self.system.last("set_mode")["mode"], "3840x2160@30000")
        c.on_system(system_state(trial="1280x720@60000"))
        self.press("confirm")
        self.assertNotIn("keep_mode", self.system.cmds())
        self.assertEqual(c.dialog_view()["kind"], "keep", "still asking")
        self.advance(KEEP_AFTER_S)
        self.press("confirm")
        self.assertEqual(self.system.cmds()[-1], "keep_mode")
        c.on_system(system_state(trial="1920x1080@50000"))
        self.press("back")
        self.assertEqual(self.system.cmds()[-1], "revert_mode")
        c.on_system(system_state(trial="1280x720@60000"))
        self.assertEqual(c.dialog_view()["focus"], "yes", "a new trial opens on Keep")
        self.press("right", "confirm")
        self.assertEqual(self.system.cmds()[-2:], ["revert_mode", "revert_mode"])

    def test_b_goes_back(self):
        c = self.settings()
        c.on_system(system_state(trial="1920x1080@50000"))
        self.press("back")
        self.assertEqual(self.system.cmds()[-1], "revert_mode")
        self.assertEqual(c.screen, "settings", "B answered the dialog, not the screen")

    def test_automatic_from_the_picker(self):
        self.settings()
        self.press("confirm", "confirm", "confirm")
        self.assertEqual(self.system.last("set_mode")["mode"], "auto")

    def test_a_tv_with_nothing_to_choose(self):
        """The sim's headless output: one mode, and nothing for Automatic
        to pick (it leaves the mode as it is): the row says the mode."""
        c = self.settings(tv="headless")
        g = c.settings_view()["groups"][0]
        self.assertEqual(g["rows"][0]["detail"], "Automatic · 1920 × 1080")
        self.press("confirm", "confirm")
        self.assertEqual([(r["label"], r["detail"], r["check"]) for r in c.picker_view()["rows"]],
                         [("Automatic", "", True), ("1920 × 1080", "", False)])
        self.assertEqual(c.picker_view()["more"], "")

    def test_a_mode_of_the_players_own_is_the_row_and_ticked(self):
        c = self.settings()
        d = system_state()
        d["display"]["outputs"][0]["override"] = d["display"]["outputs"][0]["modes"][1]
        c.on_system(d)
        self.assertEqual(self.rows()["TV mode"], "4096 × 2160 at 24 Hz")
        self.assertEqual(self.ticked(), [])
        self.press("confirm", "confirm")
        v = c.picker_view()
        self.assertEqual([r["label"] for r in v["rows"] if r["check"]], ["4096 × 2160 at 24 Hz"])
        self.assertEqual(next(r["label"] for r in v["rows"] if r["focused"]), "4096 × 2160 at 24 Hz",
                         "it opens on the one in use")

    def test_a_modes_name(self):
        """Settings names a mode by its size and rate: what couchmix-system
        calls it is only for one it can't size."""
        self.assertEqual(mode_of({"id": "1920x1080@59940", "width": 1920, "height": 1080, "hz": 59.94})["name"],
                         "1920 × 1080 at 59.94 Hz")
        self.assertEqual(mode_of({"id": "720x400@70082", "width": 720, "height": 400, "hz": 70.082})["name"],
                         "720 × 400 at 70.08 Hz")
        self.assertEqual(mode_of({"id": "x", "label": "Something"})["name"], "Something")
        self.assertIsNone(mode_of({"width": 5}))

    def test_display_4k60_hint_on_qualifying_hardware_and_tv(self):
        c = self.settings()
        d = system_state()
        output = d["display"]["outputs"][0]
        output["modes"].insert(0, {"id": "3840x2160@60000", "width": 3840, "height": 2160, "hz": 60.0})
        c.on_system(d)

        def hints():
            group = c.settings_view()["groups"][0]
            self.assertEqual(group["note"], "")
            by_label = {r["label"]: r["hint"] for r in group["rows"] if r["hint"]}
            self.assertEqual(by_label.pop("Screen off after"), "Games pause first, after 1 hour idle.")
            return by_label

        hardware = dict(arch="amd64", gpu_tier=4, cpu_tier=3, memory_total_mb=7716,
                        bench_needed=False, software_gpu=False)
        self.assertEqual(hints(), {})
        c.on_hardware_profile(dict(hardware, gpu_tier=3))
        self.assertEqual(hints(), {})
        c.on_hardware_profile(dict(hardware, memory_total_mb=4096))
        self.assertEqual(hints(), {})
        c.on_hardware_profile(hardware)
        self.assertEqual(hints(), {"TV mode": "Try 4K at 60 Hz for sharper menus."})

        # A docked handheld has Brightness first and calls the picker Display mode.
        d["display"]["brightness"] = {"percent": 70, "writable": True}
        output["modes"][0].update(id="3840x2160@59940", hz=59.94)
        c.on_system(d)
        self.assertEqual(hints(), {"Display mode": "Try 4K at 59.94 Hz for sharper menus."})

        output["override"] = output["mode"] = output["modes"][0]
        c.on_system(d)
        self.assertEqual(hints(), {})


class PowerMenu(SystemBase):
    """The Pi's power button: Restart, Shut down, Cancel,
    on Cancel. Home held does nothing now: turning an 8BitDo off is holding
    its Home, and the presses after it restarted the Pi."""

    def pad(self, action, key="p0"):
        self.c.on_input({"event": "press", "action": action, "slot": 0, "key": key, "repeat": False,
                         "via": "button", "sent": {"running": "home", "paused": "resume"}.get(self.c.state)
                         if action == "home" else None})

    def test_the_power_button_opens_it_on_cancel(self):
        c = self.connect()
        c.power_pressed()
        self.assertTrue(c.power_menu)
        v = c.power_view()
        self.assertEqual((v["title"], v["items"], v["focus"]), ("Power", ["Restart", "Shut down", "Cancel"], 2))
        self.assertEqual(self.kinds("power_menu")[-1]["why"], "power_button")
        self.press("confirm")  # Cancel
        self.assertEqual((c.power_menu, c.power_ask, c.dialog_view()), (False, None, {}))
        c.power_pressed()
        self.press("up", "confirm")  # Shut down
        self.assertFalse(c.power_menu)
        d = c.dialog_view()
        self.assertEqual((d["kind"], d["title"], d["yes"]), ("confirm", "Shut down the console?", "Shut down"))
        self.press("back")
        self.assertEqual((c.dialog_view(), c.power_ask), ({}, None))
        c.power_pressed()
        self.press("back")
        self.assertFalse(c.power_menu)
        self.assertNotIn("power", self.system.cmds())

    def test_it_never_opens_pairing(self):
        c = self.connect()
        c.on_bt_up()
        c.power_pressed()
        self.assertEqual(c.screen, "home")
        self.assertNotIn("pair_start", self.bt.cmds())
        self.assertEqual(self.kinds("power_button")[-1]["state"], "idle")

    def test_holding_home_does_nothing(self):
        c = self.connect()
        self.pad("home")
        self.advance(5)
        c.on_input({"event": "release", "action": "home", "slot": 0, "key": "p0"})
        self.assertFalse(c.power_menu)
        self.assertEqual(self.kinds("power_menu"), [])

    def test_a_pairing_prompt_shows_over_it(self):
        """A prompt takes A and B while it's up, so it's the prompt that's
        drawn, not the menu A would seem to choose from."""
        c = self.connect()
        c.power_pressed()
        c.on_bt({"event": "prompt", "id": 3, "request": "authorize_service", "address": "1C:00"})
        self.assertEqual(c.power_view(), {})
        self.assertEqual(c.dialog_view()["kind"], "prompt")
        self.press("back")
        self.assertEqual(self.bt.sent[-1], {"cmd": "answer", "id": 3, "accept": False})
        self.assertTrue(c.power_view()["menu"], "back once it's answered")
        self.assertNotIn("power", self.system.cmds())

    def test_one_press_that_comes_both_ways_counts_once(self):
        """On the Pi a press reaches the launcher from the button's evdev
        node and, 4-7 ms later, from labwc as a key: two power_button
        records for one press. Whichever way comes first,
        the other is its echo."""
        c = self.connect()
        c.power_pressed("button")
        self.advance(0.006)
        c.power_pressed("key")
        self.assertEqual([r["via"] for r in self.kinds("power_button")], ["button"])
        echo = self.kinds("power_button_echo")[-1]
        self.assertEqual((echo["via"], echo["first"], echo["after_ms"]), ("key", "button", 6.0))
        self.assertEqual(len(self.kinds("power_menu")), 1)
        self.press("back")
        self.assertFalse(c.power_menu)
        # The next press is a press of its own, whichever way comes first.
        self.advance(2)
        c.power_pressed("key")
        self.advance(0.004)
        c.power_pressed("button")
        self.assertEqual([r["via"] for r in self.kinds("power_button")], ["button", "key"])
        self.assertEqual(len(self.kinds("power_button_echo")), 2)
        self.assertTrue(c.power_menu)
        self.press("back")
        # The same way twice is two presses; so are two a while apart.
        self.advance(2)
        c.power_pressed("button")
        self.press("back")
        self.advance(0.6)
        c.power_pressed("key")
        self.assertEqual(len(self.kinds("power_button")), 4)
        self.assertEqual(len(self.kinds("power_button_echo")), 2)
        # Nor is one after another press, however soon.
        self.press("back")
        self.advance(2)
        c.power_pressed("button")
        self.press("back")
        self.advance(0.1)
        c.power_pressed("key")
        self.assertTrue(c.power_menu)
        self.assertEqual(len(self.kinds("power_button")), 6)
        self.assertEqual(len(self.kinds("power_button_echo")), 2)

    def test_over_a_game_both_ways_send_one_home(self):
        c = self.connect(state="running")
        c.power_pressed("button")
        self.advance(0.005)
        c.power_pressed("key")
        self.assertEqual(self.sup.cmds().count("home"), 1)
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertTrue(c.power_menu)
        self.assertEqual(len(self.kinds("power_menu")), 1)

    def test_over_a_running_game_it_pauses_first(self):
        c = self.connect(state="running")
        c.power_pressed()
        self.assertEqual(self.sup.last("home")["cmd"], "home")
        self.assertFalse(c.power_menu, "not over the game")
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual((c.look(), c.screen), ("content", "home"))
        self.assertTrue(c.power_menu)
        self.assertEqual(c.power_view()["focus"], 2)
        self.press("up", "up", "confirm")  # Restart
        d = c.dialog_view()
        self.assertEqual(d["body"], "The game is saved and closed first. It comes back on by itself.")
        self.press("left", "confirm")
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "reboot"})
        self.assertEqual(c.power_view()["title"], "Restarting...")

    def test_over_a_paused_game_at_once(self):
        c = self.connect(state="paused")
        c.power_pressed()
        self.assertTrue(c.power_menu)
        self.assertNotIn("home", self.sup.cmds())

    def test_during_a_launch_once_the_game_runs(self):
        c = self.connect()
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        c.power_pressed()
        self.assertNotIn("home", self.sup.cmds(), "a game starting can't be paused")
        self.advance(5)  # a slow start
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.assertEqual(self.sup.cmds()[-1], "home")
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertTrue(c.power_menu)

    def test_a_pause_long_after_isnt_the_power_buttons(self):
        c = self.connect(state="running")
        c.power_pressed()
        self.advance(4)  # the pause never came; the player pauses later
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertFalse(c.power_menu)

    def test_a_confirm_goes_with_the_pad_that_opened_it(self):
        """Settings' Restart, answered by the pad being turned off (holding
        its Home), would restart the console: the confirm goes with it."""
        c = self.settings()
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"},
                                               {"key": "p1", "slot": 1, "name": "Pro Controller"}]})
        self.to("system", "Restart")
        self.pad("confirm", key="p1")
        self.assertEqual(c.power_ask, "reboot")
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"}]})
        self.assertEqual((c.power_ask, c.dialog_view()), (None, {}))
        self.assertEqual(self.kinds("power_ask_dropped")[-1]["key"], "p1")
        # Another pad's going leaves it; so does any pad's for one the
        # keyboard opened.
        self.pad("confirm")
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"},
                                               {"key": "p2", "slot": 1, "name": "DualSense"}]})
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"}]})
        self.assertEqual(c.power_ask, "reboot")
        self.press("back")
        c.press("confirm", "keyboard")
        c.on_input({"event": "pads", "pads": []})
        self.assertEqual(c.power_ask, "reboot")
        self.assertNotIn("power", self.system.cmds())

    def test_the_power_buttons_menu_stays_when_a_pad_goes(self):
        c = self.connect()
        c.power_pressed()
        c.on_input({"event": "pads", "pads": []})
        self.assertTrue(c.power_menu)
        # Its confirm, chosen with a pad that then goes, goes with it.
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"}]})
        self.pad("up")
        self.pad("confirm")
        self.assertEqual(c.power_ask, "poweroff")
        c.on_input({"event": "pads", "pads": []})
        self.assertIsNone(c.power_ask)

    def test_gone_when_the_game_resumes(self):
        c = self.connect(state="paused")
        c.power_pressed()
        self.press("up", "up", "confirm")
        self.assertEqual(c.power_ask, "reboot")
        c.on_sup({"event": "state", "state": "running", "game": "a1"})  # resumed from elsewhere
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual((c.power_menu, c.power_ask, c.dialog_view()), (False, None, {}))

    def test_its_confirm_opens_on_cancel(self):
        """Restart and Shut down's confirm: A presses the button with the
        focus, which starts on Cancel."""
        c = self.settings()
        self.to("system", "Restart")
        self.press("confirm")
        d = c.dialog_view()
        self.assertEqual((d["title"], d["yes"], d["no"], d["focus"]),
                         ("Restart the console?", "Restart", "Cancel", "no"))
        self.press("confirm")  # Cancel
        self.assertEqual((c.power_ask, c.dialog_view(), c.screen), (None, {}, "settings"))
        self.assertEqual(self.kinds("power_cancel")[-1]["why"], "confirm")
        self.press("confirm")
        self.press("right")
        self.assertEqual(c.dialog_view()["focus"], "no", "Cancel is the right one: right stays there")
        self.press("left")
        self.assertEqual(c.dialog_view()["focus"], "yes", "Restart, at the left")
        self.press("up", "down")
        self.assertEqual(c.dialog_view()["focus"], "yes", "only left and right move it")
        self.press("back")  # B cancels wherever the focus is
        self.assertIsNone(c.power_ask)
        self.press("confirm")
        self.assertEqual(c.dialog_view()["focus"], "no", "on Cancel again")
        self.press("left", "confirm")
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "reboot"})

    def test_the_power_buttons_shut_down_asks_on_cancel_too(self):
        c = self.connect()
        c.power_pressed()
        self.press("up", "confirm")  # Shut down
        self.assertEqual((c.power_ask, c.dialog_view()["focus"]), ("poweroff", "no"))
        self.press("confirm")
        self.assertEqual((c.power_ask, c.power_menu), (None, False))
        self.assertNotIn("power", self.system.cmds())

    def test_nothing_while_restarting(self):
        c = self.connect()
        c.power_pressed()
        self.press("up", "up", "confirm", "left", "confirm")
        self.assertEqual(c.power_view()["title"], "Restarting...")
        c.power_pressed()
        self.assertFalse(c.power_menu)

class Restarting(SystemBase):
    def restart(self):
        c = self.settings()
        self.to("system", "Restart")
        self.press("confirm")
        self.assertEqual(c.dialog_view()["title"], "Restart the console?")
        self.press("left", "confirm")
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "reboot"})
        return c

    def test_a_download_under_way_is_mentioned(self):
        c = self.settings()
        c.on_sup({"event": "download", "id": "c3", "state": "downloading", "got": 10, "total": 100})
        self.to("system", "Restart")
        self.press("confirm")
        self.assertEqual(c.dialog_view()["body"],
                         "Gamma stops downloading. It comes back on by itself.")
        self.press("back")
        c.on_sup({"event": "download", "id": "c3", "state": "installed"})
        self.press("confirm")
        self.assertEqual(c.dialog_view()["body"], "It comes back on by itself.")

    def test_the_screen_while_it_happens(self):
        c = self.restart()
        self.assertEqual(c.power_view(), {"going": True, "title": "Restarting...", "detail": ""})
        self.press("back", "down")
        self.assertEqual(c.screen, "settings", "nothing to choose now")
        c.on_system(system_state(power={"action": "reboot", "state": "going", "detail": None}))
        self.assertTrue(c.power_view()["going"])

    def test_a_game_saved_first(self):
        """Asked over SSH while a game runs: the screen says so once the
        game is out of the way."""
        c = self.connect(state="running")
        c.on_system(system_state(power={"action": "poweroff", "state": "quitting", "detail": None}))
        self.assertEqual(c.power_view(), {"going": True, "title": "Shutting down...",
                                          "detail": "Saving and closing the game first."})

    def test_dry_run(self):
        c = self.restart()
        c.on_system(system_state(power={"action": "reboot", "state": "dry_run",
                                        "detail": "logind answers yes to CanReboot"}))
        self.assertEqual((c.powering, c.power_view()), (None, {}))
        self.assertEqual(c.toasts_said[-1], "Dry run, so no restart: logind answers yes to CanReboot.")

    def test_logind_says_no(self):
        c = self.restart()
        c.on_system(system_state(power={"action": "reboot", "state": "failed",
                                        "detail": "Call to Reboot failed: Access denied"}))
        self.assertIsNone(c.powering)
        self.assertEqual(c.toasts_said[-1], "The console couldn't restart. (Call to Reboot failed: Access denied)")

    def test_a_state_from_before_the_ask_is_no_answer(self):
        c = self.restart()
        c.on_system(system_state())  # sent before the service read the ask
        self.assertEqual(c.powering, "reboot")

    def test_the_service_restarted_instead(self):
        c = self.restart()
        c.on_system(system_state(power={"action": "reboot", "state": "going", "detail": None}))
        c.on_system_down()
        self.assertTrue(c.power_view()["going"], "going down is what a restart looks like")
        c.on_system(system_state())
        self.assertEqual((c.powering, c.toasts_said[-1]), (None, "The console didn't restart."))

    def test_the_service_went_before_it_answered(self):
        c = self.restart()
        c.on_system_down()
        c.on_system(system_state())
        self.assertIsNone(c.powering)

    def test_it_never_happened(self):
        c = self.restart()
        c.on_system(system_state(power={"action": "reboot", "state": "going", "detail": None}))
        self.advance(POWER_GIVE_UP_S)
        self.assertIsNone(c.powering)
        self.assertEqual(c.toasts_said[-1], "The console didn't restart.")
        self.press("down")
        self.assertEqual(c.pane_key, ("power", "poweroff"), "the screen answers again")

    def test_an_old_failure_isnt_news(self):
        c = self.connect()
        c.on_system(system_state(power={"action": "reboot", "state": "failed", "detail": "x"}))
        self.assertEqual(c.toasts_said, [])

    def test_refused(self):
        c = self.restart()
        c.on_system({"reply_to": "power", "ok": False, "error": "busy"})
        self.assertIsNone(c.powering)
        self.assertEqual(c.toasts_said[-1], "The console couldn't restart right now.")

    def test_firmware_setup_shown_only_when_supported_and_confirmed(self):
        c = self.settings()
        self.to("system")
        rows = [r["label"] for r in c.settings_view()["groups"][1]["rows"] if r["kind"] == "action"]
        self.assertEqual(rows, ["Restart", "Shut down"])
        c.on_system({**system_state(), "device": {"power": {"can_firmware_setup": True}}})
        rows = [r["label"] for r in c.settings_view()["groups"][1]["rows"] if r["kind"] == "action"]
        self.assertEqual(rows, ["Restart", "Shut down", "Restart to BIOS / UEFI"])
        self.to("system", "Restart to BIOS / UEFI")
        self.press("confirm")
        d = c.dialog_view()
        self.assertEqual((d["title"], d["yes"], d["no"], d["focus"]),
                         ("Restart to BIOS / UEFI?", "Restart", "Cancel", "no"))
        self.press("left", "confirm")
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "firmware_setup"})
        self.assertEqual(c.power_view(), {"going": True, "title": "Restarting to BIOS / UEFI...", "detail": ""})


class LowStorage(SystemBase):
    def test_a_toast_once_and_a_warning(self):
        c = self.connect()
        c.on_sup({"reply_to": "storage", "ok": True, "free": 800_000_000, "total": 30_000_000_000})
        self.assertEqual(c.toasts_said[-1], "Storage is almost full: 800.0 MB free. Delete a game to make room.")
        c.on_sup({"reply_to": "storage", "ok": True, "free": 700_000_000})
        c.on_sup({"reply_to": "storage", "ok": True, "free": LOW_STORAGE + 1000})  # barely back
        c.on_sup({"reply_to": "storage", "ok": True, "free": 900_000_000})
        self.assertEqual(len([t for t in c.toasts_said if t.startswith("Storage")]), 1)
        c.on_sup({"reply_to": "storage", "ok": True, "free": 5_000_000_000})  # room again
        c.on_sup({"reply_to": "storage", "ok": True, "free": 900_000_000})
        self.assertEqual(len([t for t in c.toasts_said if t.startswith("Storage")]), 2)
        self.press(*TO_GEAR, "confirm")
        self.to("storage")
        g = c.settings_view()["groups"][0]
        self.assertEqual((g["note"], g["tone"], g["rows"][0]["tone"]),
                         ("Low storage. Delete a game to free space.", "bad", "coral"))


class OddMessages(SystemBase):
    def test_nothing_from_couchmix_system_breaks_a_view(self):
        c = self.settings()
        odd = [
            {"event": "system"},
            {"event": "system", "display": [], "sound": "loud", "power": 5},
            {"event": "system", "display": {"outputs": [5, {"name": 7}, {"name": "X", "modes": [1, {"id": 3}],
                                                                       "mode": {"id": "a", "width": True,
                                                                                "hz": float("nan")}}],
                                            "trial": {"mode": {"id": None}}},
             "sound": {"volume": float("inf"), "muted": "yes"}, "power": {"state": "going", "action": "explode"}},
            {"event": "system", "display": {"outputs": [{"name": "X", "modes": [{"id": "1x1@1", "label": "\x00"}]}],
                                            "trial": {"mode": {"id": "1x1@1"}, "seconds": "soon"}}},
            {"reply_to": "info", "ok": True, "versions": [], "uptime_s": "long", "throttled": {"now": [1, None]}},
        ]
        for msg in odd:
            c.on_system(msg)
            for section, _ in c.sections():
                for pane in (False, True):
                    c.select_section(section)
                    c.pane = pane
                    json.dumps(c.settings_view())
            json.dumps([c.dialog_view(), c.power_view()])
        self.assertIsNone(c.powering)
        c.select_section("display")
        self.press("confirm", "confirm")


class Place(Base):
    """launcher-state.json: home's place and the appearance choice across a restart."""

    def setUp(self):
        super().setUp()
        self.path = os.path.join(tempfile.mkdtemp(prefix="place-"), "couchmix", "launcher-state.json")
        self.c = self.console()

    def console(self):
        self.timers = []
        return LauncherMenus(self.sup, self.inp, self.bt, self.log, self.timer, clock=self.clock, place_path=self.path)

    def many(self, n=11):
        return [game(f"g{i:02}", f"Game {i}", last_played=1000 - i) for i in range(n)]

    def test_place_pending_not_clobbered_by_pre_library_home_view_or_profile_switch(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        # Case 1: Restored game is gone; home_view() runs before on_library arrives.
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({
                "focus": ["game", "deleted"],
                "index": 2,
                "profile": "p1",
                "places": {"p2": {"focus": None, "index": 0}},
            }, f)
        c1 = self.console()
        c1.home_view()
        c1.home_view()
        c1.on_sup_up()
        c1.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c1.on_sup({"reply_to": "profiles", "ok": True, "active": "p1",
                   "profiles": [{"id": "p1", "name": "One", "avatar": 0}]})
        c1.home_view()
        c1.on_sup({"reply_to": "library", "ok": True, "games": [
            game("g0", "Zero", last_played=100),
            game("g1", "One", last_played=90),
            game("g2", "Two", last_played=80),
        ]})
        self.assertEqual(c1.row_index(), 2)

        # Case 2: Active profile switched from p1 -> p2 BEFORE on_library arrives!
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({
                "focus": ["game", "deleted"],
                "index": 2,
                "profile": "p1",
                "places": {"p2": {"focus": None, "index": 0}},
            }, f)
        c2 = self.console()
        c2.home_view()
        c2.on_sup_up()
        c2.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c2.on_sup({"reply_to": "profiles", "ok": True, "active": "p2",
                   "profiles": [{"id": "p1", "name": "One", "avatar": 0},
                                {"id": "p2", "name": "Two", "avatar": 1}]})
        self.assertEqual(c2.places["p1"]["index"], 2)
        c2.on_sup({"reply_to": "library", "ok": True, "games": [
            game("g0", "Zero", last_played=100),
            game("g1", "One", last_played=90),
            game("g2", "Two", last_played=80),
        ]})
        # p2's focus stays at 0, NOT p1's fallback index 2!
        self.assertEqual(c2.row_index(), 0)
        self.assertEqual(c2.places["p1"]["index"], 2)

    def test_kept_across_a_restart(self):
        c = self.connect(games=self.many())
        self.press("right", "right", "right")
        c.home_view()
        self.advance(PLACE_SAVE_S)
        self.assertEqual(read_place(self.path), {"focus": ("game", "g03"), "index": 3,
                                                "background": "auto", "wallpaper": "waves", "wallpaper_strength": 55,
                                                "profile": None, "places": {}})
        self.c = c = self.console()
        self.connect(games=self.many())
        self.assertEqual(c.row_index(), 3)
        self.assertTrue(self.kinds("place_restored"))

    def test_old_rooms_restore_their_palette(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        for scene, expected in (("dawn", "light"), ("midday", "light"), ("golden-hour", "light"),
                                ("dusk", "dark"), ("late-night", "dark"), ("unknown", "auto")):
            with self.subTest(scene=scene):
                with open(self.path, "w") as f:
                    json.dump({"background": scene, "index": 4}, f)
                self.assertEqual(self.console().background, expected)
                self.assertEqual(read_place(self.path)["index"], 4)

    def test_appearance_override_survives_restart(self):
        c = self.connect()
        c.open_settings()
        c.setting_do(("background",))
        self.assertEqual(c.picker_chosen(), "auto")
        self.press("down", "confirm")
        self.assertEqual(c.background, "light")
        self.advance(PLACE_SAVE_S)
        self.c = c = self.console()
        self.assertEqual(c.background, "light")
        self.connect()
        c.open_settings()
        c.setting_do(("background",))
        self.press("up", "confirm")
        self.advance(PLACE_SAVE_S)
        self.assertEqual(self.console().background, "auto")

    def test_preview_is_never_written_even_if_a_save_is_pending(self):
        c = self.connect()
        c.open_settings()
        c.set_background("dark")
        c.setting_do(("wallpaper",))
        self.press("down", "left")
        self.advance(PLACE_SAVE_S)
        saved = self.console()
        self.assertEqual((saved.background, saved.wallpaper, saved.wallpaper_strength), ("dark", "waves", 55))
        self.press("confirm")
        self.advance(PLACE_SAVE_S)
        saved = self.console()
        self.assertEqual((saved.background, saved.wallpaper, saved.wallpaper_strength), ("dark", "cover", 50))

    def test_invalid_background_preferences_do_not_discard_the_saved_palette_or_place(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        for strength in (0, 56, 105, True, "high", None):
            with self.subTest(strength=strength):
                with open(self.path, "w") as f:
                    json.dump({"index": 2, "background": "dusk", "wallpaper": [], "wallpaper_strength": strength}, f)
                saved = read_place(self.path)
                self.assertEqual((saved["index"], saved["background"]), (2, "dark"))
                self.assertEqual((saved["wallpaper"], saved["wallpaper_strength"]), ("waves", 55))

    def test_a_restart_under_a_suspended_game(self):
        """Killed with a game suspended, the launcher comes back to home
        with that game first and focused, over the place it kept, with its
        saved theme. A on it resumes."""
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            json.dump({"focus": ["all"], "index": 11, "background": "late-night"}, f)
        self.c = c = self.console()
        self.assertEqual(c.theme_view()["ground"], "#101527", "dark from the first frame")
        c.on_sup_up()
        c.on_sup({"reply_to": "list", "ok": True, "carts": []})
        c.on_sup({"reply_to": "status", "ok": True, "state": "paused", "game": "g07",
                  "slots": {"0": {"key": "p0"}}})
        c.on_sup({"reply_to": "library", "ok": True, "games": self.many()})
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"}]})
        self.assertEqual((c.look(), c.screen, c.background), ("content", "home", "dark"))
        self.assertEqual((c.row_items()[0][0], c.row_index(), c.bar), (("game", "g07"), 0, None))
        self.assertEqual(c.tile(*c.row_items()[0])["badge"], "Suspended")
        self.assertEqual(c.pairing_view(), {}, "its pad is here: no pairing screen")
        self.press("confirm")
        self.assertEqual(self.sup.last("resume")["cmd"], "resume")
        self.assertEqual(c.look(), "clear")

    def test_game_info_keeps_its_game_s_place(self):
        c = self.connect(games=self.many())
        self.press("right", "start")  # Game info
        self.assertEqual(c.screen, "game")
        c.home_view()
        self.advance(PLACE_SAVE_S)
        self.assertEqual(read_place(self.path)["focus"], ("game", "g01"))

    def test_a_removed_game_leaves_focus_where_it_was(self):
        c = self.connect(games=self.many())
        self.press("right", "right", "right", "right", "right", "right")
        c.home_view()
        self.advance(PLACE_SAVE_S)
        self.c = c = self.console()
        self.connect(games=[g for g in self.many() if g["id"] != "g06"])
        self.assertEqual(c.row_index(), 6)
        self.assertEqual(c.row_items()[6][0], ("game", "g07"))

    def test_written_once_a_burst_of_moves_settles(self):
        c = self.connect(games=self.many())
        for _ in range(4):
            self.press("right")
            c.home_view()
        self.assertEqual(len(self.timers), 1 + 2, "one save booked (and the start-up and sleep timers)")
        self.advance(PLACE_SAVE_S)
        self.assertEqual(read_place(self.path)["index"], 4)

    def test_with_the_supervisor_away_it_waits_for_the_library(self):
        """The restored place is a game, but with no supervisor there's no
        library: All games is all there is. The place comes back once the
        library is in, and nothing is written meanwhile."""
        c = self.connect(games=self.many())
        self.press("right", "right", "right")
        c.home_view()
        self.advance(PLACE_SAVE_S)
        self.sup.up = False
        self.c = c = self.console()
        c.state_timeout()
        self.assertEqual(c.look(), "content")
        self.assertEqual((c.row_index(), c.place_due), (0, False))
        self.sup.up = True
        self.connect(games=self.many())
        self.assertEqual(c.row_index(), 3)

    def test_a_broken_file_is_ignored(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        for text in ("", "{", "[1]", '{"focus": ["nope"], "index": -3}', '{"focus": [1, 2]}'):
            with open(self.path, "w") as f:
                f.write(text)
            self.c = c = self.console()
            self.connect()
            self.assertEqual((c.row_index(), c.background), (0, "auto"), text)

    def test_nowhere_to_write_is_logged(self):
        self.path = "/proc/no/such/dir/launcher-state.json"
        self.c = c = self.console()
        self.connect()
        self.press("right")
        c.home_view()
        self.advance(PLACE_SAVE_S)
        self.assertTrue(self.kinds("place_error"))

    def test_a_failed_write_leaves_no_half_written_copy(self):
        os.makedirs(self.path)  # a directory where the file goes: the rename fails
        self.c = c = self.console()
        self.connect()
        self.press("right")
        c.home_view()
        self.advance(PLACE_SAVE_S)
        self.assertTrue(self.kinds("place_error"))
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["launcher-state.json"])

    def test_without_a_path_nothing_is_written(self):
        c = LauncherMenus(Sock(), Sock(), Sock(), self.log, self.timer, clock=Clock())
        c.on_sup({"reply_to": "library", "ok": True, "games": GAMES})
        c.home_view()
        c.set_background("dark")
        self.assertFalse(c.place_due)


if __name__ == "__main__":
    unittest.main()
