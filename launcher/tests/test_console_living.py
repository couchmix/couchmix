#!/usr/bin/env python3
"""Unit tests for console.py: the screen dimming and going
off, cancelling a slow launch, playtime in Game info, and the controller
test screen. Standard library only:

  python3 -m unittest tests.test_console_living      (from launcher/)
"""

import datetime
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from couchmix_launcher import library_ui as lib  # noqa: E402
from couchmix_launcher.console import Console  # noqa: E402
from test_console import Base, Sock, game  # noqa: E402


def screen(off_s=300, power="on", outputs=(), sleep_s=900, poweroff_s=0, resume_seq=0):
    """couchmix-system's "system" event, with only what these read."""
    idle_power = {"sleep_s": sleep_s, "poweroff_s": poweroff_s}
    if resume_seq:
        idle_power["resume_seq"] = resume_seq
    return {"event": "system", "display": {"outputs": list(outputs), "trial": None, "error": None,
                                           "screen": {"off_s": off_s, "power": power}},
            "sound": {}, "power": None, "idle_power": idle_power}


class LivingBase(Base):
    def setUp(self):
        super().setUp()
        self.timers, self.logged = [], []  # not the first Console's
        self.system = Sock()
        self.c = Console(self.sup, self.inp, self.bt, self.log, self.timer, clock=self.clock, system=self.system)

    def idle(self, seconds, step=5.0):
        """Time passing with nobody pressing anything."""
        end = self.clock() + seconds
        while self.clock() < end:
            self.advance(min(step, end - self.clock()))

    def play(self, **setting):
        """A game in front, on a TV unless couchmix-system says otherwise."""
        c = self.connect(state="running")
        c.on_system(screen(**setting))
        return c

    def pad(self, action, repeat=False, slot=0, key="p0", **more):
        self.c.on_input({"event": "press", "action": action, "slot": slot, "key": key, "repeat": repeat, **more})


class Sleep(LivingBase):
    """After 2 minutes with no press the screen dims, after 5 it goes off
    (the defaults); any press wakes it, and does nothing else."""

    def test_dims_at_two_minutes_then_off_at_five(self):
        c = self.connect()
        self.idle(119)
        self.assertEqual(c.sleep, "awake")
        self.idle(2)
        self.assertEqual(c.sleep, "dim")
        self.assertAlmostEqual(self.kinds("screen_dim")[-1]["after_s"], 120, delta=1.1)
        self.assertEqual(self.inp.last("screen"), {"cmd": "screen", "asleep": True},
                         "couchmix-input holds back the waking Home")
        self.idle(178)
        self.assertEqual(c.sleep, "dim")
        self.idle(3)
        self.assertEqual(c.sleep, "off")
        self.assertIsNone(self.system.last("screen_power"), "not before the black frame is out")
        c.dark_drawn()
        c.dark_drawn()
        self.assertEqual([m for m in self.system.sent if m["cmd"] == "screen_power"],
                         [{"cmd": "screen_power", "on": False}])

    def test_the_waking_press_does_nothing_else(self):
        c = self.connect()
        self.idle(301)
        self.pad("right")
        self.assertEqual((c.sleep, c.row_index()), ("awake", 0))
        self.assertEqual(self.kinds("screen_wake")[-1]["source"], "pad0")
        self.assertEqual(self.inp.last("screen"), {"cmd": "screen", "asleep": False})
        self.pad("right", repeat=True)  # still held: part of the waking press
        self.assertEqual(c.row_index(), 0)
        self.pad("right")
        self.assertEqual(c.row_index(), 1, "the next press acts")

    def test_a_waking_a_doesnt_start_a_game(self):
        c = self.connect()
        self.idle(400)
        self.pad("confirm")
        self.assertEqual((c.look(), c.launch_cmd), ("content", None))

    def test_waking_from_off_turns_the_output_on(self):
        c = self.connect()
        self.idle(901)
        c.dark_drawn()
        self.pad("back")
        self.assertEqual((c.sleep, self.system.last("screen_power")), ("awake", {"cmd": "screen_power", "on": True}))
        self.assertEqual(c.screen, "home")

    def test_presses_put_it_off(self):
        c = self.connect()
        self.idle(100)
        self.pad("right")
        self.idle(100)
        self.assertEqual(c.sleep, "awake", "two minutes from the last press")
        self.idle(21)
        self.assertEqual(c.sleep, "dim")

    def test_game_and_launcher_get_fresh_timers_on_normal_transitions(self):
        c = self.connect()
        c.on_system(screen())
        self.idle(100)
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.idle(301)
        self.assertEqual(c.sleep, "awake")
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.idle(299)
        self.assertEqual(c.sleep, "awake")
        self.idle(2)
        self.assertEqual((c.sleep, c.look()), ("dim", "clear"))
        c.on_sup({"event": "state", "state": "idle"})
        self.idle(119)
        self.assertEqual(c.sleep, "awake", "from when the screens came back")
        self.idle(2)
        self.assertEqual(c.sleep, "dim")

    def test_a_game_on_a_tv_dims_at_five_minutes_and_pauses_after_an_hour(self):
        c = self.play()
        self.idle(299)
        self.assertEqual(c.sleep, "awake")
        self.idle(2)
        self.assertEqual(c.sleep, "dim")
        self.idle(3297, step=10)
        self.assertEqual((c.sleep, c.state), ("dim", "running"))
        self.assertNotIn("home", self.sup.cmds())
        self.idle(3)
        self.assertEqual(self.sup.cmds().count("home"), 1)

    def test_game_activity_defers_sleep_and_undims_without_pausing(self):
        c = self.play()
        for _ in range(20):
            self.idle(280)
            self.assertFalse(c.on_input({"event": "game_activity"}))
        self.idle(301)
        self.assertEqual(c.sleep, "dim")
        c.on_sup({"event": "game_activity"})
        self.assertEqual((c.sleep, c.state), ("awake", "running"))
        self.idle(301)
        self.assertTrue(c.on_input({"event": "game_activity"}))
        self.assertEqual(c.sleep, "awake")
        self.assertNotIn("home", self.sup.cmds())

    def test_pause_before_screen_off_then_wake_on_home_with_game_saved_in_ram(self):
        c = self.play()
        self.idle(3601)
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        c.on_system(screen())
        c.dark_drawn()
        self.assertEqual(self.sup.cmds().count("home"), 1)
        self.assertEqual(c.sleep, "dim")
        self.assertIsNone(self.inp.last("screen"))
        self.assertIsNone(self.bt.last("disconnect_pads"))
        self.assertIsNone(self.system.last("screen_power"))
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual(c.sleep, "off")
        self.assertEqual(self.inp.last("screen"), {"cmd": "screen", "asleep": True})
        c.dark_drawn()
        self.assertEqual(self.system.last("screen_power"), {"cmd": "screen_power", "on": False})
        self.idle(10)
        c.on_input({"event": "game_activity"})  # late from before the pause
        self.assertEqual(c.sleep, "off")
        self.pad("home", sent=None)
        self.assertEqual((c.sleep, c.screen, c.paused_key()), ("awake", "home", ("game", "a1")))
        self.assertFalse(c.resume_pending)
        self.assertNotIn("quit", self.sup.cmds())
        self.assertIsNone(self.system.last("power"))

    def test_input_during_idle_pause_keeps_home_awake(self):
        c = self.play()
        self.idle(3601)
        self.assertIsNotNone(self.sup.last("home"))
        c.on_input({"event": "game_activity"})
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.idle(119)
        self.assertEqual(c.sleep, "awake")
        self.assertIsNone(self.system.last("screen_power"))

    def test_refused_or_missing_pause_cannot_blank_a_running_game(self):
        c = self.play()
        self.idle(3601)
        c.on_sup({"reply_to": "home", "ok": False, "error": "busy"})
        self.assertEqual(c.sleep, "awake")
        self.idle(3601)
        self.assertEqual(self.sup.cmds().count("home"), 2)
        self.idle(5)
        self.assertEqual(c.sleep, "awake")
        self.assertFalse(self.kinds("screen_off"))

    def test_input_service_loss_cannot_look_like_idle_gameplay(self):
        c = self.play()
        self.idle(301)
        self.inp.up = False
        c.on_input_down()
        self.idle(4000)
        self.inp.up = True
        c.on_input_up()
        self.idle(299)
        self.assertEqual(c.sleep, "awake")
        self.assertNotIn("home", self.sup.cmds())
        self.idle(2)
        self.assertEqual(c.sleep, "dim")

    def test_a_game_waits_for_couchmix_system_to_say_the_settings(self):
        c = self.connect(state="running")
        self.idle(8000, step=60)
        self.assertEqual((c.sleep, "home" in self.sup.cmds()), ("awake", False), "it may hold Never, or a soak")
        c.on_system(screen())
        self.idle(301)
        self.assertEqual(c.sleep, "dim")
        self.system.up = False
        c.on_system_down()
        self.idle(8000, step=60)
        self.assertEqual((c.sleep, "home" in self.sup.cmds()), ("awake", False))

    def test_a_suspended_game_counts_as_idle(self):
        c = self.connect(state="running")
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.idle(121)
        self.assertEqual(c.sleep, "dim")

    def test_home_on_a_suspended_game_only_wakes(self):
        """couchmix-input, told the screen is asleep, sent no resume; the
        launcher doesn't either."""
        c = self.connect(state="running")
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.idle(301)
        self.pad("home", sent=None)
        self.assertEqual((c.sleep, c.resume_pending, c.look()), ("awake", False, "content"))
        self.assertNotIn("resume", self.sup.cmds())

    def test_the_power_button_wakes_without_the_menu(self):
        c = self.connect()
        self.idle(301)
        c.power_pressed("button")
        self.clock.t += 0.005
        c.power_pressed("key")  # its echo through labwc
        self.assertEqual((c.sleep, c.power_menu), ("awake", False))
        self.assertEqual(self.kinds("power_button_echo")[-1]["via"], "key")
        c.power_pressed("button")
        self.assertTrue(c.power_menu, "the next press opens it")

    def test_a_keyboard_wakes_it(self):
        c = self.connect()
        self.idle(301)
        self.assertTrue(c.woken_by("keyboard", "confirm", False))
        self.assertTrue(c.woken_by("keyboard", "confirm", True), "its autorepeat too")
        self.assertFalse(c.woken_by("keyboard", "confirm", False))
        self.assertEqual(c.sleep, "awake")

    def test_a_pad_connecting_wakes_it(self):
        c = self.connect()
        self.idle(121)
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"},
                                              {"key": "p1", "slot": 1, "name": "Pad"}]})
        self.assertEqual((c.sleep, self.kinds("screen_wake")[-1]["source"]), ("awake", "pad_connected"))
        self.idle(121)
        c.on_input({"event": "pads", "pads": [{"key": "p1", "slot": 1, "name": "Pad"}]})
        self.assertEqual(c.sleep, "dim", "one going doesn't")

    def test_a_game_from_elsewhere_wakes_it(self):
        c = self.connect()
        self.idle(901)
        c.dark_drawn()
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.assertEqual((c.sleep, self.kinds("screen_wake")[-1]["source"]), ("awake", "game"))
        self.assertEqual(self.system.last("screen_power"), {"cmd": "screen_power", "on": True})

    def test_the_setting(self):
        c = self.connect()
        c.on_system(screen(off_s=300))
        self.idle(119)
        self.assertEqual(c.sleep, "awake")
        self.idle(2)
        self.assertEqual(c.sleep, "dim", "a third of 5 minutes is under the 2-minute floor")
        self.idle(180)
        self.assertEqual(c.sleep, "off")

    def test_dimming_a_third_of_the_way_in(self):
        for off, dim in ((900, 300), (1800, 600), (3600, 1200), (300, 120)):
            c = self.c = Console(self.sup, self.inp, self.bt, self.log, self.timer, clock=self.clock,
                                 system=self.system)
            c.on_system(screen(off_s=off))
            self.assertEqual(c.sleep_times(), (dim, off))

    def test_a_hold_brightens_the_launcher_and_puts_off_only_its_dimming(self):
        """couchmix screenshot takes one, whether or not the console is claimed."""
        c = self.connect()
        c.on_system(screen())
        self.idle(121)
        self.assertEqual(c.sleep, "dim")
        c.on_system({**screen(), "idle_power": {"inhibited": True}})
        self.assertEqual(c.sleep, "awake")
        self.idle(299)
        self.assertEqual(c.sleep, "awake")
        self.idle(2)
        self.assertEqual(c.sleep, "off")

    def test_it_goes_dark_again_once_an_update_is_done(self):
        c = self.connect()
        c.on_sup({"event": "system_update", "update": {"state": "verifying"}})
        self.idle(600)
        self.assertEqual(c.sleep, "awake")
        c.on_sup({"event": "system_update", "update": {"state": "idle"}})
        self.idle(121)
        self.assertEqual(c.sleep, "dim")

    def test_a_direction_left_held_over_doesnt_keep_it_on(self):
        """As by a controller lying on its stick."""
        c = self.connect()
        self.pad("right")
        for level, seconds in (("awake", 119), ("dim", 180), ("off", 60)):
            for _ in range(seconds):
                self.idle(1)
                self.pad("right", repeat=True)
            self.assertEqual(c.sleep, level)
        self.pad("left")
        self.assertEqual(c.sleep, "awake")

    def test_a_game_keeps_to_a_longer_setting(self):
        for off, times in ((60, (300, 3600)), (300, (300, 3600)), (1800, (600, 3600)), (3600, (1200, 3600)),
                           (7200, (2400, 7200)), (0, (None, None))):
            with self.subTest(off=off):
                self.c.on_system(screen(off_s=off))
                self.assertEqual(self.c.sleep_times(playing=True), times)

    def test_never(self):
        c = self.connect()
        c.on_system(screen(off_s=0, poweroff_s=0))
        self.idle(7200, step=60)
        self.assertEqual(c.sleep, "awake")

    def test_wired_console_stays_on_by_default(self):
        c = self.connect()
        c.on_system(screen())
        self.idle(20000, step=60)
        self.assertEqual(c.sleep, "off")
        self.assertIsNone(self.system.last("power"))
        self.pad("confirm")
        self.assertEqual(c.sleep, "awake")

    def test_auto_poweroff_after_four_hours_even_with_screen_off_never(self):
        c = self.connect()
        c.on_system(screen(off_s=0, poweroff_s=14400))
        self.idle(14390, step=60)
        self.assertIsNone(self.system.last("power"))
        self.idle(15, step=5)
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "poweroff"})

    def test_auto_poweroff_never_fires_over_a_running_game(self):
        c = self.play(off_s=0, poweroff_s=14400)
        self.idle(20000, step=60)
        self.assertEqual(c.sleep, "awake")
        self.assertNotIn("home", self.sup.cmds())
        self.assertIsNone(self.system.last("power"))

    def test_auto_poweroff_spares_a_game_that_was_left_running(self):
        """Paused for the screen to go off, it's still not one its player
        was done with: shutting down would lose what they hadn't saved."""
        c = self.play(poweroff_s=1800)
        self.idle(3601)
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual(c.sleep, "off")
        self.idle(20000, step=60)
        self.assertIsNone(self.system.last("power"))
        self.pad("confirm")  # a look at Home, and away again
        self.idle(20000, step=60)
        self.assertEqual(c.sleep, "off")
        self.assertIsNone(self.system.last("power"))

        # Resumed, and paused by its player: as any other game.
        self.pad("confirm")
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.idle(1801)
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "poweroff"})

    def test_auto_poweroff_spares_a_game_whose_controller_or_tv_went(self):
        """A controller turns itself off long before the idle timer pauses
        the game, and people walk away by switching off the TV."""
        paused = {"event": "state", "state": "paused", "game": "a1"}
        for why, events in {
                "controller": [{**paused, "pause_reason": "pad_lost", "lost_pad": {"key": "p0", "slot": 0}}],
                "TV": [paused, {"event": "display_loss_pause", "game": "a1", "disconnected_s": 5.0}],
                "another controller": [{**paused, "pause_reason": "player_join"}]}.items():
            with self.subTest(why):
                self.setUp()
                c = self.play(poweroff_s=1800)
                self.idle(600)
                for event in events:
                    c.on_sup(event)
                self.idle(20000, step=60)
                self.assertEqual(c.sleep, "off")
                self.assertIsNone(self.system.last("power"))

                # Resumed, and paused by its player.
                self.pad("confirm")
                c.on_sup({"event": "state", "state": "running", "game": "a1"})
                c.on_sup(paused)
                self.idle(1801)
                self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "poweroff"})

    def test_auto_poweroff_after_a_game_that_was_left_running_is_closed(self):
        c = self.play(poweroff_s=1800)
        self.idle(3601)
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        c.on_sup({"event": "state", "state": "idle"})
        self.idle(1801)
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "poweroff"})

    def test_left_off_by_a_launcher_before(self):
        c = self.connect()
        c.on_system(screen(power="off"))
        self.assertEqual(self.system.last("screen_power"), {"cmd": "screen_power", "on": True})

    def ons(self):
        return [m for m in self.system.sent if m == {"cmd": "screen_power", "on": True}]

    def off_now(self):
        """Off, with couchmix-system saying so."""
        c = self.connect()
        self.idle(901)
        c.dark_drawn()
        c.on_system({"reply_to": "screen_power", "ok": True, "power": "off"})
        c.on_system(screen(power="off"))
        self.assertEqual((c.sleep, self.ons()), ("off", []))
        return c

    def test_an_on_that_fails_is_asked_again(self):
        """wlopm failing or hung as the screen wakes: the launcher is awake,
        and without asking again the TV would stay dark until the next
        sleep, whatever was pressed (review)."""
        c = self.off_now()
        self.pad("confirm")
        self.assertEqual((c.sleep, len(self.ons())), ("awake", 1))
        c.on_system({"reply_to": "screen_power", "ok": False, "error": "wlopm didn't answer", "power": "off"})
        self.advance(1.9)
        self.assertEqual(len(self.ons()), 1)
        self.advance(0.2)
        self.assertEqual(len(self.ons()), 2, "asked again after 2 s")
        self.assertEqual(self.kinds("screen_power")[-1]["why"], "retry")
        c.on_system({"reply_to": "screen_power", "ok": False, "error": "wlopm didn't answer", "power": "off"})
        self.advance(1.0)
        self.pad("right")
        self.assertEqual(len(self.ons()), 2, "not more than every 2 s")
        self.advance(1.0)
        self.pad("right")
        self.assertEqual(len(self.ons()), 3, "a press asks again too")
        self.assertEqual(c.row_index(), 2, "and acts: the launcher is awake")
        c.on_system({"reply_to": "screen_power", "ok": True, "power": "on"})
        self.idle(120, step=1)
        self.assertEqual(len(self.ons()), 3, "on now: nothing more")
        self.pad("right")
        self.assertEqual(len(self.ons()), 3)

    def test_the_retries_back_off(self):
        c = self.off_now()
        self.pad("confirm")
        at = []
        for _ in range(6):
            c.on_system({"reply_to": "screen_power", "ok": False, "error": "x", "power": "off"})
            n = len(self.ons())
            start = self.clock()
            while len(self.ons()) == n:
                self.advance(0.5)
            at.append(round(self.clock() - start))
        self.assertEqual(at, [2, 5, 10, 30, 30, 30])

    def test_an_off_refused_isnt_retried(self):
        """No wlopm: off fails, and the screen is just black."""
        c = self.connect()
        self.idle(901)
        c.dark_drawn()
        c.on_system({"reply_to": "screen_power", "ok": False, "error": "wlopm isn't installed", "power": "on"})
        self.idle(120, step=1)
        self.assertEqual((c.sleep, self.ons()), ("off", []))

    def test_a_bluez_prompt_wakes_it(self):
        """Someone connecting a pad has 15 s to say yes: not to a dark
        screen (review)."""
        c = self.off_now()
        c.on_bt_up()
        c.on_bt({"event": "prompt", "id": 1, "request": "authorize_service", "address": "AA:01",
                 "name": "Wireless Controller"})
        self.assertEqual((c.sleep, len(self.ons())), ("awake", 1))
        self.assertEqual(self.kinds("screen_wake")[-1]["source"], "prompt")
        self.assertEqual(c.dialog_view()["title"], "Let Wireless Controller connect?")

    def test_a_pad_pairing_wakes_it(self):
        c = self.connect()
        c.on_input({"event": "pads", "pads": []})
        self.advance(4)
        self.assertEqual(c.screen, "pairing")
        c.on_bt_up()
        c.on_bt({"reply_to": "pair_start", "ok": True, "session": {"id": 7}})
        self.idle(121)
        self.assertEqual(c.sleep, "dim", "the pairing screen with nobody there dims")
        c.on_bt({"event": "pairing", "session": 7, "address": "AA:02", "name": "8BitDo"})
        self.assertEqual((c.sleep, self.kinds("screen_wake")[-1]["source"]), ("awake", "pairing"))
        self.idle(121)
        c.on_bt({"event": "pairing", "session": 7, "address": "AA:02", "name": "8BitDo"})
        self.assertEqual(c.sleep, "dim", "only a pad that's new to the screen")

    def test_toasts_and_screens_change_under_it_but_it_stays_dark(self):
        c = self.connect()
        self.idle(121)
        c.on_sup({"event": "download", "id": "b2", "state": "installed"})
        self.assertEqual(c.sleep, "dim")

    def test_display_hotplug_wakes_and_livens_pairing(self):
        """Booted headless, slept to off, then HDMI is plugged in: wakes,
        turns output power on, and livens the pairing session."""
        c = self.connect()
        c.on_system(screen(outputs=[]))
        c.on_input({"event": "pads", "pads": []})
        self.advance(4)
        self.assertEqual(c.screen, "pairing")
        c.on_bt_up()
        c.on_bt({"reply_to": "pair_start", "ok": True, "session": {"id": 1}})
        self.idle(901)
        self.assertEqual(c.sleep, "off")
        c.dark_drawn()
        c.on_system({"reply_to": "screen_power", "ok": True, "power": "off"})
        c.on_system(screen(power="off", outputs=[{"name": "HDMI-A-1", "display": "LG TV"}]))
        self.assertEqual(c.sleep, "awake")
        self.assertEqual(self.kinds("screen_wake")[-1]["source"], "display")
        self.assertEqual(self.ons(), [{"cmd": "screen_power", "on": True}])
        self.assertEqual([m for m in self.bt.sent if m["cmd"] == "pair_liven"], [{"cmd": "pair_liven"}])

    def test_display_hotplug_while_awake_resets_idle_and_livens_pairing(self):
        """HDMI plugged in before dim (e.g. after fast_for elapsed): resets
        the idle timer and still livens pairing."""
        c = self.connect()
        c.on_system(screen(outputs=[]))
        c.on_input({"event": "pads", "pads": []})
        self.advance(4)
        c.on_bt_up()
        c.on_bt({"reply_to": "pair_start", "ok": True, "session": {"id": 1}})
        self.idle(100)
        c.on_system(screen(outputs=[{"name": "HDMI-A-1", "display": "LG TV"}]))
        self.assertEqual([m for m in self.bt.sent if m["cmd"] == "pair_liven"], [{"cmd": "pair_liven"}])
        self.idle(80)
        self.assertEqual(c.sleep, "awake", "idle timer restarted on hotplug")

    def test_same_display_on_system_reconnect_does_not_wake_but_replug_does(self):
        tv = [{"name": "HDMI-A-1", "display": "LG TV"}]
        c = self.connect()
        c.on_system(screen(outputs=tv))
        self.idle(121)
        self.assertEqual(c.sleep, "dim")
        c.on_system_down()
        c.on_system(screen(outputs=tv))
        self.assertEqual(c.sleep, "dim", "same TV across service restart doesn't wake")
        c.on_system(screen(outputs=[]))
        self.assertEqual(c.sleep, "dim", "unplugging doesn't wake")
        c.on_system(screen(outputs=tv))
        self.assertEqual((c.sleep, self.kinds("screen_wake")[-1]["source"]), ("awake", "display"))

    def test_waking_on_pairing_screen_livens_unless_woken_by_pairing(self):
        c = self.connect()
        c.on_input({"event": "pads", "pads": []})
        self.advance(4)
        c.on_bt_up()
        c.on_bt({"reply_to": "pair_start", "ok": True, "session": {"id": 7}})
        self.idle(301)
        c.on_bt({"event": "pairing", "session": 7, "address": "AA:02", "name": "8BitDo"})
        self.assertEqual(c.sleep, "awake")
        self.assertEqual([m for m in self.bt.sent if m["cmd"] == "pair_liven"], [],
                         "couchmix-bt already livened itself for a new pad")
        self.idle(301)
        c.power_pressed("button")
        self.assertEqual(c.sleep, "awake")
        self.assertEqual([m for m in self.bt.sent if m["cmd"] == "pair_liven"], [{"cmd": "pair_liven"}])


class CancelLaunch(LivingBase):
    """B on the starting screen cancels: the supervisor stops the launch,
    and the screens are back where they were."""

    def start(self):
        c = self.c
        self.press("confirm")  # A on Alpha
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.advance(1.1)
        self.assertEqual(c.look(), "launching")
        return c

    def test_b_cancels(self):
        c = self.connect()
        self.start()
        self.pad("back")
        self.assertEqual(self.sup.last("quit")["cmd"], "quit")
        self.assertEqual((c.look(), c.screen, c.row_index()), ("content", "home", 0))
        self.press("right")
        self.assertEqual(c.row_index(), 0)
        c.on_sup({"event": "terminated", "game": "a1", "cart": "a1", "reason": "cancelled"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual((c.cancelling, c.toast_queue), (False, []))
        self.press("right")
        self.assertEqual(c.row_index(), 1)
        self.assertEqual(self.kinds("launch_cancel")[-1]["game"], "a1")

    def test_not_before_the_starting_screen(self):
        c = self.connect()
        self.press("confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.advance(0.5)
        self.pad("back")
        self.assertNotIn("quit", self.sup.cmds())

    def test_back_to_all_games(self):
        c = self.connect()
        c.open_all()  # on Alpha
        self.start()
        self.pad("back")
        self.assertEqual((c.look(), c.screen), ("content", "all"))

    def test_back_to_game_info(self):
        c = self.connect()
        c.open_game("a1")
        self.press("confirm")  # Play
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.advance(1.1)
        self.pad("back")
        self.assertEqual((c.look(), c.screen, c.page), ("content", "game", "a1"))

    def test_its_first_frame_came_first(self):
        """Then the quit closes it as Close game would."""
        c = self.connect()
        self.start()
        self.pad("back")
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.assertEqual(c.look(), "clear")
        c.on_sup({"event": "terminated", "game": "a1", "cart": "a1", "reason": "quit"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual((c.look(), c.cancelling, c.toast_queue), ("content", False, []))

    def test_from_the_keyboard(self):
        c = self.connect()
        self.start()
        c.press("back", "keyboard")
        self.assertEqual(c.look(), "content")

    def test_the_supervisor_away(self):
        c = self.connect()
        self.start()
        self.sup.up = False
        self.pad("back")
        self.assertFalse(c.cancelling)
        self.assertEqual(c.toasts_said[-1], "The console isn't answering. Try again in a moment.")


class Playtime(LivingBase):
    def facts(self, **rec):
        c = self.connect(games=[game("a1", "Alpha", **rec)])
        c.open_game("a1")
        return {f["label"]: f["value"] for f in c.page_view()["facts"]}

    def test_played_and_last_played(self):
        now = time.time()
        f = self.facts(playtime_s=3 * 3600 + 20 * 60 + 59, last_played=now - 86400)
        self.assertEqual((f["Played"], f["Last played"]), ("3 h 20 min", "Yesterday"))
        self.assertEqual(list(f)[:2], ["Played", "Last played"])

    def test_nothing_for_a_game_never_played(self):
        f = self.facts(playtime_s=0, last_played=None)
        self.assertNotIn("Played", f)
        self.assertNotIn("Last played", f)

    def test_a_game_from_before_playtime(self):
        f = self.facts(last_played=time.time())
        self.assertEqual((f.get("Played"), f["Last played"]), (None, "Today"))

    def test_the_words(self):
        self.assertEqual([lib.playtime_text({"playtime_s": s}) for s in (0, 30, 60, 3599, 3600, 7260, None, True)],
                         [None, "Less than a minute", "1 min", "59 min", "1 h", "2 h 1 min", None, None])
        now = datetime.datetime(2026, 10, 5, 9, 0).timestamp()
        day = 86400
        self.assertEqual([lib.last_played_text({"last_played": now - d}, now) for d in (60, 10 * 3600, day, 3 * day)],
                         ["Today", "Yesterday", "Yesterday", "Oct 2"])
        old = datetime.datetime(2025, 12, 24, 20, 0).timestamp()
        self.assertEqual(lib.last_played_text({"last_played": old}, now), "Dec 24, 2025")


class PadTest(LivingBase):
    """Settings > Controllers: A on a pad's row offers Test beside Forget;
    the test screen shows every input, and only B held for 2 s leaves
    (a tap of B lights up like any button)."""

    PADS = [{"key": "aa:00", "slot": 0, "name": "Pro Controller", "layout": "nintendo"}]

    def open(self):
        c = self.connect()
        c.on_input({"event": "pads", "pads": self.PADS})
        c.on_bt_up()
        c.on_bt({"reply_to": "list", "ok": True,
                 "pads": [{"address": "AA:00", "name": "Pro Controller", "connected": True}]})
        c.open_settings("controllers")
        self.press("confirm", "down", "down")
        self.press("confirm")
        return c

    def test_test_beside_forget(self):
        c = self.open()
        v = c.picker_view()
        self.assertEqual((v["title"], [r["label"] for r in v["rows"]]), ("Pro Controller", ["Test", "Disconnect", "Forget"]))
        self.assertTrue(v["rows"][0]["focused"])
        self.press("down", "down", "confirm")
        self.assertEqual(c.dialog_view()["title"], "Forget Pro Controller?")

    def test_manual_disconnect_from_pad_menu(self):
        c = self.open()
        self.press("down", "confirm")  # Disconnect
        self.assertEqual(c.picker_view(), {})
        self.assertEqual(c.dialog_view(), {}, "no confirmation dialog for disconnect")
        self.assertEqual(self.bt.last("disconnect_pad"), {"cmd": "disconnect_pad", "address": "AA:00"})
        # Routine disconnect toast is suppressed for intentional manual disconnect.
        toasts_before = list(c.toasts_said)
        c.on_bt({"reply_to": "disconnect_pad", "ok": True, "address": "AA:00"})
        c.on_input({"event": "pads", "pads": []})
        self.assertEqual(c.toasts_said, toasts_before)
        # A failure toasts an error.
        c.on_input({"event": "pads", "pads": self.PADS})
        self.press("confirm", "down", "confirm")
        c.on_bt({"reply_to": "disconnect_pad", "ok": False, "address": "AA:00", "error": "failed"})
        self.assertEqual(c.toasts_said[-1], "Couldn't disconnect the controller.")

    def test_the_test_screen(self):
        c = self.open()
        self.press("confirm")
        self.assertEqual(c.screen, "padtest")
        self.assertEqual(self.inp.last("test_pad"), {"cmd": "test_pad", "key": "aa:00"})
        v = c.padtest_view()
        self.assertEqual((v["title"], v["line"]), ("Test controller", "Pro Controller · Player 1"))
        self.assertEqual((v["labels"]["a"], v["labels"]["b"], v["labels"]["lt"], v["labels"]["start"]),
                         ("B", "A", "ZL", "+"), "a Nintendo pad's own labels, by position")
        c.on_input({"event": "pad_state", "key": "aa:00", "buttons": ["b", "lb", "guide"],
                    "axes": {"lx": -32768, "ly": 16384, "rx": 0, "ry": 0, "lt": 32767, "rt": 0}})
        v = c.padtest_view()
        self.assertEqual((v["held"], v["lx"], v["ly"], v["lt"], v["rt"]),
                         (["b", "guide", "lb"], -1.0, 0.5, 1.0, 0.0))
        rec = self.kinds("test_input")[-1]
        self.assertEqual((rec["held"], rec["axes"]), (["b", "guide", "lb"], {"lx": -1, "lt": 1}))
        c.on_input({"event": "pad_state", "key": "aa:00", "buttons": ["b", "lb", "guide"],
                    "axes": {"lx": -32000, "ly": 16000, "rx": 0, "ry": 0, "lt": 32767, "rt": 0}})
        self.assertEqual(len(self.kinds("test_input")), 1, "logged only as what it shows changes")
        # No Rumble button: the triggers drive the motors,
        # in couchmix-input. The screen draws its own hint, Hold B to leave.
        self.assertEqual(v["motors"], "Pull ZL and ZR to feel each motor.")
        self.assertEqual(c.padtest_view()["hold"], {"before": "Hold", "button": "B", "after": "to leave",
                                                    "held": False, "ms": 2000})

    def test_every_press_is_shown_not_acted_on(self):
        c = self.open()
        self.press("confirm")
        for a in ("up", "down", "left", "right", "start", "x", "y", "lb", "rb"):
            self.pad(a, key="aa:00")
        self.pad("home", key="aa:00", sent=None)
        c.press("home", "keyboard")
        self.assertEqual((c.screen, c.picker, c.dialog_view()), ("padtest", None, {}))
        self.pad("confirm", key="aa:00")
        self.assertIsNone(self.inp.last("rumble"), "A rumbles nothing")
        self.pad("back", key="aa:00")
        self.assertEqual(c.screen, "padtest", "a tap of B is only shown")
        c.press("back", "keyboard")
        self.assertEqual((c.screen, self.inp.last("test_pad")), ("settings", {"cmd": "test_pad", "key": None}))
        self.assertEqual(c.pane_key, ("padmenu", "AA:00", "aa:00"), "back on its row")

    def state(self, *buttons):
        self.c.on_input({"event": "pad_state", "key": "aa:00", "buttons": list(buttons),
                         "axes": {"lx": 0, "ly": 0, "rx": 0, "ry": 0, "lt": 0, "rt": 0}})

    def test_holding_b_for_2_s_leaves(self):
        """The Pro Controller's B is its bottom button, SDL's a."""
        c = self.open()
        self.press("confirm")
        self.state("a")
        self.pad("back", key="aa:00")
        self.assertTrue(c.padtest_view()["hold"]["held"])
        self.advance(1.0)
        self.state()  # let go after a second: nothing
        self.assertFalse(c.padtest_view()["hold"]["held"])
        self.advance(1.5)
        self.assertEqual(c.screen, "padtest")
        self.state("b")  # A, its right button: no hold
        self.advance(2.5)
        self.assertEqual(c.screen, "padtest")
        self.state("a")
        self.advance(1.0)
        self.state("a", "lb")  # more pressed with it: still held
        self.advance(0.9)
        self.assertEqual(c.screen, "padtest")
        self.advance(0.2)
        self.assertEqual((c.screen, c.pane_key), ("settings", ("padmenu", "AA:00", "aa:00")))
        self.assertEqual(self.kinds("test_close")[-1]["why"], "held")
        self.assertEqual(self.inp.last("test_pad"), {"cmd": "test_pad", "key": None})

    def test_an_xbox_pads_b_is_its_right_button(self):
        c = self.connect()
        c.on_input({"event": "pads", "pads": [{"key": "usb-1", "slot": 0, "name": "Xbox 360 Pad",
                                               "layout": "xbox"}]})
        c.open_settings("controllers")
        self.press("confirm", "down", "down", "confirm")
        self.assertEqual(c.screen, "padtest")
        c.on_input({"event": "pad_state", "key": "usb-1", "buttons": ["a"], "axes": {}})
        self.advance(2.1)
        self.assertEqual(c.screen, "padtest")
        c.on_input({"event": "pad_state", "key": "usb-1", "buttons": ["b"], "axes": {}})
        self.assertEqual(c.padtest_view()["motors"], "Pull LT and RT to feel each motor.")
        self.advance(2.1)
        self.assertEqual(c.screen, "settings")

    def test_another_pads_b_leaves_at_once(self):
        c = self.open()
        c.on_input({"event": "pads", "pads": self.PADS + [{"key": "bb:00", "slot": 1, "name": "Pad"}]})
        self.press("confirm")
        self.assertEqual(c.screen, "padtest")
        self.pad("back", key="bb:00")
        self.assertEqual(c.screen, "settings")

    def test_its_pad_going_ends_it(self):
        c = self.open()
        self.press("confirm")
        c.on_input({"event": "pads", "pads": []})
        self.assertEqual(c.screen, "settings")
        self.assertEqual(self.kinds("test_close")[-1]["why"], "gone")

    def test_a_drifting_stick_doesnt_keep_it_awake(self):
        """A pad's sticks can wander a count or two at rest, and each
        change is a pad_state: only what the screen shows changing counts
        as someone there (review)."""
        c = self.open()
        self.press("confirm")

        def state(lx=0, lt=0):
            c.on_input({"event": "pad_state", "key": "aa:00", "buttons": [],
                        "axes": {"lx": lx, "ly": 0, "rx": 0, "ry": 0, "lt": lt, "rt": 0}})

        for i in range(100):
            state(lx=i % 3)
            self.advance(1)
        state(lt=30000)  # a trigger pulled is someone using it
        state()
        for i in range(119):
            state(lx=i % 3)
            self.advance(1)
        self.assertEqual(c.sleep, "awake")
        self.advance(2)
        self.assertEqual((c.sleep, c.screen), ("dim", "padtest"))

    def test_a_pad_by_cable_opens_it_straight_away(self):
        c = self.connect()
        c.on_input({"event": "pads", "pads": [{"key": "usb-1", "slot": 0, "name": "Xbox 360 Pad",
                                               "layout": "xbox"}]})
        c.open_settings("controllers")
        self.press("confirm", "down", "down", "confirm")
        self.assertEqual(c.screen, "padtest")
        self.assertEqual(c.padtest_view()["labels"]["a"], "A")

    def test_a_game_taking_the_screen_closes_it(self):
        c = self.open()
        self.press("confirm")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.assertEqual(c.screen, "home")
        self.assertEqual(self.inp.last("test_pad"), {"cmd": "test_pad", "key": None})

    def test_the_screen_going_off_ends_it(self):
        """A trigger held steady isn't a press: the screen dims and goes off
        with the test up. couchmix-input silences the motors in the dark;
        the test itself ends with the screen."""
        c = self.open()
        self.press("confirm")
        c.on_pad_state({"event": "pad_state", "key": "aa:00", "buttons": [],
                        "axes": {"lx": 0, "ly": 0, "rx": 0, "ry": 0, "lt": 32767, "rt": 0}})
        self.idle(2 * 60 + 1)
        self.assertEqual((c.sleep, c.screen), ("dim", "padtest"))
        self.idle(3 * 60)
        self.assertEqual(c.sleep, "off")
        self.assertEqual(self.inp.last("test_pad"), {"cmd": "test_pad", "key": None})
        self.assertNotEqual(c.screen, "padtest")

    def test_couchmix_input_restarting(self):
        c = self.open()
        self.press("confirm")
        c.on_input_down()
        c.on_input_up()
        self.assertEqual(self.inp.last("test_pad"), {"cmd": "test_pad", "key": "aa:00"})
        c.on_input({"event": "pads", "pads": self.PADS})
        self.assertEqual(c.screen, "padtest")


class ScreenOffSetting(LivingBase):
    """Settings > Display: Screen off after, one row; A opens the choices."""

    def settings(self):
        c = self.connect()
        c.on_system(screen())
        c.open_settings()
        self.press("confirm")
        return c

    def test_the_row_and_its_choices(self):
        c = self.settings()
        row = c.settings_view()["groups"][0]["rows"][0]
        self.assertEqual((row["kind"], row["label"], row["detail"], row["focused"]),
                         ("picker", "Screen off after", "5 minutes", True))
        self.press("confirm")
        v = c.picker_view()
        self.assertEqual((v["title"], [r["label"] for r in v["rows"]]),
                         ("Screen off after", ["5 minutes", "15 minutes", "30 minutes", "1 hour", "Never"]))
        self.assertEqual([r["label"] for r in v["rows"] if r["check"]], ["5 minutes"])
        self.assertEqual([r["label"] for r in v["rows"] if r["focused"]], ["5 minutes"])
        self.press("down", "down", "down", "down", "confirm")
        self.assertEqual(self.system.last("set_screen_off"), {"cmd": "set_screen_off", "seconds": 0})
        self.assertEqual(c.picker_view(), {})
        c.on_system(screen(off_s=0))
        self.assertEqual(c.settings_view()["groups"][0]["rows"][0]["detail"], "Never")


class SleepAndIdlePadDisconnect(LivingBase):
    """Screen-off BT pad disconnect, pairing suppression while asleep,
    bounce-back guard, and per-pad idle timeout disconnect."""

    def setup_bt(self, state="idle"):
        c = self.connect(state=state)
        c.on_bt_up()
        c.on_bt({"reply_to": "list", "ok": True, "pads": [
            {"address": "AA:00", "name": "Pro 1", "connected": True},
            {"address": "BB:00", "name": "Pro 2", "connected": True},
        ]})
        c.on_input({"event": "pads", "pads": [
            {"key": "aa:00", "slot": 0, "name": "Pro 1", "layout": "nintendo"},
            {"key": "bb:00", "slot": 1, "name": "Pro 2", "layout": "nintendo"},
        ]})
        c.toasts_said.clear()
        return c

    def test_screen_off_disconnects_bt_pads_and_suppresses_pairing_while_asleep(self):
        for state in ("idle", "paused"):
            with self.subTest(state=state):
                self.setUp()
                c = self.setup_bt(state=state)
                if state == "paused":
                    c.on_sup({"event": "state", "state": "paused", "game": "a1"})
                self.idle(301)
                self.assertEqual(c.sleep, "off")
                self.assertEqual(self.bt.last("disconnect_pads"), {"cmd": "disconnect_pads"})
                # Both BT pads drop while asleep: no toasts, no Pairing, no BT scan, no game_pad_lost.
                c.on_input({"event": "pads", "pads": []})
                self.advance(10)
                self.assertEqual(c.screen, "home")
                self.assertFalse(c.game_pad_lost)
                self.assertEqual(c.toasts_said, [])
                self.assertNotIn("pair_start", self.bt.cmds())
                # Picking up pad 2 wakes the screen cleanly with no Pairing flash.
                self.advance(5)
                c.on_input({"event": "pads", "pads": [{"key": "bb:00", "slot": 0, "name": "Pro 2"}]})
                self.assertEqual((c.sleep, c.screen), ("awake", "home"))
                self.assertEqual(self.kinds("screen_wake")[-1]["source"], "pad_connected")

    def test_wake_from_off_with_no_pads_waits_fresh_grace_before_pairing(self):
        c = self.setup_bt(state="idle")
        self.idle(301)
        c.on_input({"event": "pads", "pads": []})
        self.advance(10)
        self.assertEqual(c.screen, "home")
        # Wake from keyboard with 0 pads connected: doesn't open Pairing immediately.
        c.woken_by("keyboard", "confirm", False)
        self.assertEqual((c.sleep, c.screen), ("awake", "home"))
        self.advance(2.0)
        self.assertEqual(c.screen, "home", "still inside fresh grace window")
        self.advance(2.0)
        self.assertEqual(c.screen, "pairing")

    def test_bounce_back_guard_prevents_sleep_wake_loop_and_allows_prompt_real_wake(self):
        c = self.setup_bt(state="idle")
        self.idle(301)
        self.assertEqual(c.sleep, "off")
        c.on_input({"event": "pads", "pads": []})
        # Misbehaving pad reconnects 1.5 s after idle(301) (< 3 s since screen-off): must NOT wake screen.
        self.advance(1.5)
        c.on_input({"event": "pads", "pads": [
            {"key": "aa:00", "slot": 0, "name": "Pro 1"},
            {"key": "bb:00", "slot": 1, "name": "Pro 2"},
        ]})
        self.assertEqual(c.sleep, "off")
        self.assertIn("aa:00", c.no_auto_disconnect)
        self.assertEqual(c.toasts_said, [])
        # Wake via keyboard; pad_idle for bounced pad is suppressed until user actually presses it.
        c.woken_by("keyboard", "confirm", False)
        n = len(self.bt.sent)
        c.on_input({"event": "pad_idle", "key": "aa:00", "slot": 0, "idle_s": 900.0})
        self.assertEqual(self.bt.sent[n:], [])
        # Real button press clears bounce flag; future pad_idle disconnects it (while bb:00 stays).
        c.on_input({"event": "press", "action": "right", "slot": 0, "key": "aa:00", "repeat": False})
        self.assertNotIn("aa:00", c.no_auto_disconnect)
        c.on_input({"event": "pad_idle", "key": "aa:00", "slot": 0, "idle_s": 900.0})
        self.assertEqual(self.bt.last("disconnect_pad"), {"cmd": "disconnect_pad", "address": "AA:00"})
        # A real user picking up a pad 4 s (> 3 s) after screen-off wakes cleanly on the first reconnect.
        c2 = self.setup_bt(state="idle")
        self.idle(301)
        c2.on_input({"event": "pads", "pads": []})
        self.advance(4.0)
        c2.on_input({"event": "pads", "pads": [{"key": "aa:00", "slot": 0, "name": "Pro 1"}]})
        self.assertEqual(c2.sleep, "awake")

    def test_pad_idle_ignores_last_connected_pad_while_awake(self):
        for state in ("idle", "paused"):
            with self.subTest(state=state):
                self.setUp()
                c = self.connect(state=state)
                c.on_system(screen(off_s=0))  # Screen off: Never
                c.on_bt_up()
                c.on_bt({"reply_to": "list", "ok": True,
                         "pads": [{"address": "AA:00", "name": "Pro 1", "connected": True}]})
                c.on_input({"event": "pads", "pads": [{"key": "aa:00", "slot": 0, "name": "Pro 1"}]})
                if state == "paused":
                    c.on_sup({"event": "state", "state": "paused", "game": "a1"})
                n = len(self.bt.sent)
                c.on_input({"event": "pad_idle", "key": "aa:00", "slot": 0, "idle_s": 900.0})
                self.assertEqual(self.bt.sent[n:], [])
                self.advance(5.0)
                self.assertEqual(c.screen, "home")
                self.assertNotIn("pair_start", self.bt.cmds())
        # Two pads going idle back-to-back in one tick: only the first disconnects so one remains awake.
        self.setUp()
        c = self.setup_bt(state="idle")
        n = len(self.bt.sent)
        c.on_input({"event": "pad_idle", "key": "bb:00", "slot": 1, "idle_s": 900.0})
        c.on_input({"event": "pad_idle", "key": "aa:00", "slot": 0, "idle_s": 900.0})
        self.assertEqual([m for m in self.bt.sent[n:] if m["cmd"] == "disconnect_pad"],
                         [{"cmd": "disconnect_pad", "address": "BB:00"}])

    def test_pad_idle_disconnects_connected_bt_pad_silently_and_ignores_wired(self):
        c = self.setup_bt(state="idle")
        c.on_input({"event": "pads", "pads": [
            {"key": "aa:00", "slot": 0, "name": "Pro 1"},
            {"key": "usb-1", "slot": 1, "name": "Wired Pad"},
        ]})
        c.toasts_said.clear()
        # Wired pad key has no BT entry -> ignored.
        n = len(self.bt.sent)
        c.on_input({"event": "pad_idle", "key": "usb-1", "slot": 1, "idle_s": 900.0})
        self.assertEqual(self.bt.sent[n:], [])
        # Connected BT pad -> disconnect_pad sent, disconnect toast suppressed.
        c.on_input({"event": "pad_idle", "key": "aa:00", "slot": 0, "idle_s": 900.0})
        self.assertEqual(self.bt.last("disconnect_pad"), {"cmd": "disconnect_pad", "address": "AA:00"})
        c.on_input({"event": "pads", "pads": [{"key": "usb-1", "slot": 1, "name": "Wired Pad"}]})
        self.assertEqual(c.toasts_said, [])

    def test_resume_failed_event_restores_launcher_window(self):
        c = self.setup_bt(state="paused")
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        c.on_input({"event": "press", "action": "home", "slot": 1, "key": "bb:00", "sent": "resume"})
        self.assertTrue(c.resume_pending)
        self.assertEqual(c.look(), "clear")
        c.on_sup({"event": "resume_failed", "error": "could not thaw the game's scope"})
        self.assertFalse(c.resume_pending)
        self.assertEqual(c.look(), "content")

    def test_handheld_syncs_docked_state_and_suppresses_builtin_wake_and_toasts(self):
        c = self.connect(state="idle")
        c.on_bt_up()
        c.on_bt({"reply_to": "list", "ok": True,
                 "pads": [{"address": "AA:00", "name": "Pro 1", "connected": True}]})
        docked_sys = {
            **screen(off_s=300, outputs=[{"name": "HDMI-A-1", "display": "TV", "modes": []}]),
            "device": {"display": {"internal_panel": True}, "input": {"builtin_pad": True}},
        }
        undocked_sys = {
            **screen(off_s=300, outputs=[{"name": "DSI-1", "display": "DSI-1", "modes": []}]),
            "device": {"display": {"internal_panel": True}, "input": {"builtin_pad": True}},
        }
        # TV console sends no docked command to couchmix-input.
        n = len(self.inp.sent)
        c.on_system(screen(off_s=300))
        self.assertEqual([m for m in self.inp.sent[n:] if m["cmd"] == "docked"], [])

        # Handheld syncs docked=True / docked=False and resyncs on input reconnect.
        c.on_system(docked_sys)
        self.assertEqual(self.inp.last("docked"), {"cmd": "docked", "docked": True})
        n = len(self.inp.sent)
        c.on_system(docked_sys)
        self.assertEqual([m for m in self.inp.sent[n:] if m["cmd"] == "docked"], [])
        c.on_input_down()
        c.on_input_up()
        self.assertEqual(self.inp.last("docked"), {"cmd": "docked", "docked": True})
        c.on_system(undocked_sys)
        self.assertEqual(self.inp.last("docked"), {"cmd": "docked", "docked": False})
        c.on_system(docked_sys)

        # Screen turns off -> BT disconnects -> built-in pad reappears in couchmix-input's list:
        # screen MUST stay off (no wake loop) and no built-in toast fires.
        c.on_input({"event": "pads", "pads": [{"key": "aa:00", "slot": 0, "name": "Pro 1", "builtin": False}]})
        c.toasts_said.clear()
        self.advance(301)
        self.assertEqual(c.sleep, "off")
        c.on_input({"event": "pads", "pads": [
            {"key": "odin", "slot": 0, "name": "AYN Odin3 Gamepad", "builtin": True},
        ]})
        self.assertEqual(c.sleep, "off")
        self.assertEqual(c.toasts_said, [])
        # A real button press on the built-in pad still wakes the screen.
        c.on_input({"event": "press", "action": "confirm", "slot": 0, "key": "odin"})
        self.assertEqual(c.sleep, "awake")

        # Awake (past the sleep bounce-back window): connecting BT suppresses Odin ->
        # only BT toast appears, no "Odin disconnected" toast.
        self.advance(30)
        c.toasts_said.clear()
        c.on_input({"event": "pads", "pads": [{"key": "aa:00", "slot": 0, "name": "Pro 1", "builtin": False}]})
        self.assertEqual(c.toasts_said, ["Pro 1 (player 1) connected."])
        c.toasts_said.clear()
        c.on_input({"event": "pads", "pads": [
            {"key": "odin", "slot": 0, "name": "AYN Odin3 Gamepad", "builtin": True},
        ]})
        self.assertEqual(c.toasts_said, ["Pro 1 (player 1) disconnected."])

    def test_paused_resume_from_standby_builtin_pad_sends_lead_key(self):
        c = self.connect(state="paused")
        docked_sys = {
            **screen(off_s=0, outputs=[{"name": "HDMI-A-1", "display": "TV", "modes": []}]),
            "device": {"display": {"internal_panel": True}, "input": {"builtin_pad": True}},
        }
        undocked_sys = {
            **screen(off_s=0, outputs=[{"name": "DSI-1", "display": "DSI-1", "modes": []}]),
            "device": {"display": {"internal_panel": True}, "input": {"builtin_pad": True}},
        }
        # 1. BT pad lost while docked -> Odin un-suppressed with slot=None -> reconnect screen offers Resume
        # and pressing A on Odin sends resume(lead_key="odin").
        c.on_system(docked_sys)
        c.on_sup({"event": "state", "state": "paused", "game": "a1", "pause_reason": "pad_lost",
                  "lost_pad": {"key": "aa:00", "slot": 0, "why": "removed"}})
        c.on_input({"event": "pads", "pads": [
            {"key": "odin", "slot": None, "name": "AYN Odin3 Gamepad", "builtin": True},
        ]})
        self.assertTrue(c.pairing_view()["ready"])
        c.on_input({"event": "press", "action": "confirm", "slot": None, "key": "odin"})
        self.assertEqual(self.sup.last("resume")["lead_key"], "odin")

        # 2. Undocked paused solo game (BT still slot 0, Odin in standby slot=None):
        # resuming from Home on Odin sends resume(lead_key="odin").
        c.on_system(undocked_sys)
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        c.on_input({"event": "pads", "pads": [
            {"key": "aa:00", "slot": 0, "name": "Pro 1", "builtin": False},
            {"key": "odin", "slot": None, "name": "AYN Odin3 Gamepad", "builtin": True},
        ]})
        c.to_home()
        n = len(self.sup.sent)
        c.on_input({"event": "press", "action": "confirm", "slot": None, "key": "odin"})
        resumes = [m for m in self.sup.sent[n:] if m["cmd"] == "resume"]
        self.assertEqual(len(resumes), 1)
        self.assertEqual(resumes[0].get("lead_key"), "odin")

        # 3. And back: with Odin in slot 0, resuming from the BT pad it took over from sends the BT pad's key.
        for sys_state, lead in ((undocked_sys, "aa:00"), (docked_sys, None)):
            c.on_system(sys_state)
            c.on_sup({"event": "state", "state": "running", "game": "a1"})
            c.on_sup({"event": "state", "state": "paused", "game": "a1"})
            c.on_input({"event": "pads", "pads": [
                {"key": "odin", "slot": 0, "name": "AYN Odin3 Gamepad", "builtin": True},
                {"key": "aa:00", "slot": None, "name": "Pro 1", "builtin": False},
            ]})
            c.to_home()
            c.on_input({"event": "press", "action": "confirm", "slot": None, "key": "aa:00"})
            self.assertEqual(self.sup.last("resume").get("lead_key"), lead)


if __name__ == "__main__":
    unittest.main()
