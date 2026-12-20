#!/usr/bin/env python3
"""Unit tests for the time zone in the launcher
(couchmix_launcher/timezone.py): Settings > System > Time zone and what it says of
how the zone came to be, the regions and then the cities over it (LB and RB
a letter at a time, B back a level), the household's choice sent and seen
through, and the clock's zone in the header. couchmix-system's side is
faked: its state and its list, as timezone.py in system/ sends them.
Standard library only:

  python3 -m unittest tests.test_console_timezone      (from launcher/)
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from couchmix_launcher import timezone  # noqa: E402
from couchmix_launcher.console import NO_SYSTEM, PICKER_SHOWN  # noqa: E402
from test_console_network import network  # noqa: E402
from test_console_settings import SystemBase, system_state  # noqa: E402

ZONES = [["America/Argentina/Buenos_Aires", "Americas", "Buenos Aires", "Argentina"],
         ["America/Bogota", "Americas", "Bogota", "Colombia"],
         ["America/Chicago", "Americas", "Chicago", "United States"],
         ["America/Denver", "Americas", "Denver", "United States"],
         ["America/Indiana/Knox", "Americas", "Knox, Indiana", "United States"],
         ["America/Lima", "Americas", "Lima", "Peru"],
         ["America/Los_Angeles", "Americas", "Los Angeles", "United States"],
         ["America/Mexico_City", "Americas", "Mexico City", "Mexico"],
         ["America/New_York", "Americas", "New York", "United States"],
         ["America/Toronto", "Americas", "Toronto", "Canada"],
         ["Asia/Tokyo", "Asia", "Tokyo", "Japan"],
         ["Europe/Amsterdam", "Europe", "Amsterdam", "Netherlands"],
         ["Europe/London", "Europe", "London", "United Kingdom"]]


def tz(zone="Europe/London", auto=True, busy=None, how=None, error=None, gave_up=False):
    z = next((x for x in ZONES if x[0] == zone), [zone, "", zone.split("/")[-1], ""])
    return {"zone": zone, "region": z[1], "city": z[2], "country": z[3], "auto": auto, "busy": busy, "how": how,
            "error": error, "gave_up": gave_up}


class TzBase(SystemBase):
    def state(self, net=None, **t):
        msg = system_state()
        msg["time_zone"] = tz(**t)
        msg["network"] = net or network(in_use=None, connectivity="none")
        self.c.on_system(msg)

    def to_tz(self, **t):
        c = self.settings()
        self.state(**t)
        self.to("system")
        return c

    def zones(self):
        self.c.on_system({"reply_to": "time_zone", "ok": True, "time_zone": tz(), "zones": ZONES})

    def picker(self):
        v = self.c.picker_view()
        return v["title"], [r["label"] for r in v["rows"] if r["focused"]], [r["label"] for r in v["rows"]
                                                                              if r["check"]]


class Section(TzBase):
    def test_the_section_says_the_zone(self):
        c = self.to_tz()
        self.assertEqual(c.settings_view()["title"], "System")
        self.assertEqual(self.system.cmds()[-1], "time_zone", "the list asked for as the section shows")
        g = c.settings_view()["groups"]
        self.assertEqual([(r["kind"], r["label"], r["detail"]) for r in g[0]["rows"]],
                         [("picker", "Time zone", "London, United Kingdom")])
        self.assertFalse(g[0]["note"])
        self.assertEqual(g[0]["rows"][0]["hint"], "Choose a time zone or go online to set it automatically.")

    def test_how_it_came_to_be(self):
        c = self.to_tz()

        def group(**t):
            self.state(**t)
            return c.settings_view()["groups"][0]

        self.assertEqual(group(busy="looking")["note"], "Detecting time zone…")
        self.assertEqual(group(error="lookup_failed")["note"],
                         "Couldn't detect your time zone. We'll try again later.")
        self.assertEqual(c.settings_view()["groups"][0]["tone"], "bad")
        self.assertEqual(group(busy="looking", error="lookup_failed")["note"], "Detecting time zone…")
        self.assertEqual(c.settings_view()["groups"][0]["tone"], "muted")
        detected = group(zone="America/Los_Angeles", auto=False, how="looked_up")
        self.assertFalse(detected["note"])
        self.assertEqual(detected["rows"][0]["hint"], "Detected from your internet connection.")
        for how in ("chosen", None):  # chosen manually or set by setup.sh
            chosen = group(zone="America/Los_Angeles", auto=False, how=how)
            self.assertFalse(chosen["note"] or chosen["rows"][0]["hint"])
        self.state(net=network(), auto=True)
        self.assertEqual(c.settings_view()["groups"][0]["note"], "Detecting time zone…",
                         "online and never chosen: it's on its way")
        self.state(net=network(), auto=True, error="lookup_failed", gave_up=True)
        self.assertEqual(c.settings_view()["groups"][0]["note"],
                         "Couldn't detect your time zone. Choose one here.", "given up")
        self.state(net=network(in_use=None, ethernet={"connected": True}, connectivity="limited"), auto=True)
        self.assertEqual(c.settings_view()["groups"][0]["rows"][0]["hint"],
                         "Choose a time zone or go online to set it automatically.",
                         "Ethernet with no way out: couchmix-system doesn't look it up, so it isn't said to")

    def test_without_couchmix_system(self):
        c = self.to_tz()
        self.system.up = False
        self.assertEqual(c.settings_view()["groups"][0]["note"], NO_SYSTEM)


class Pickers(TzBase):
    def test_a_region_then_a_city(self):
        c = self.to_tz(zone="America/Los_Angeles", auto=False, how="looked_up")
        self.zones()
        self.press("confirm", "confirm")  # in among its settings, A on the zone
        self.assertEqual(self.picker(), ("Time zone", ["Americas"], ["Americas"]), "on the region in use")
        v = c.picker_view()
        self.assertEqual([r["label"] for r in v["rows"]], ["Americas", "Asia", "Europe"])
        self.press("confirm")
        v = c.picker_view()
        self.assertEqual((v["title"], v["more"]), ("Americas", f"4–{3 + PICKER_SHOWN} of 10"))
        self.assertEqual(self.picker()[1:], (["Los Angeles"], ["Los Angeles"]), "on the zone in use, ticked")
        self.assertEqual(next(r["detail"] for r in v["rows"] if r["focused"]), "United States")
        self.press("down", "down")
        self.assertEqual(self.picker()[1], ["New York"])
        self.press("confirm")
        self.assertEqual(self.system.last("time_zone"), {"cmd": "time_zone", "set": "America/New_York"})
        self.assertEqual((c.screen, c.picker, c.pane), ("settings", None, True))
        self.state(zone="America/New_York", auto=False, how="chosen")
        self.assertIsNone(c.tz_picked)
        self.assertEqual(c.settings_view()["groups"][0]["rows"][0]["detail"], "New York, United States")
        self.assertEqual(c.header_view()["zone"], "America/New_York", "the clock drawn again")
        self.assertEqual(c.toasts_said, [])

    def test_letters_and_b_back_a_level(self):
        c = self.to_tz()
        self.zones()
        self.press("confirm", "confirm")
        self.assertEqual(self.picker()[1], ["Europe"])
        self.press("up", "up", "confirm")  # Americas, from London: none ticked there
        self.assertEqual(self.picker(), ("Americas", ["Buenos Aires"], []))
        self.press("rb")
        self.assertEqual(self.picker()[1], ["Chicago"], "B")
        self.press("rb")
        self.assertEqual(self.picker()[1], ["Denver"], "C")
        self.press("rb", "rb", "rb")
        self.assertEqual(self.picker()[1], ["Mexico City"], "D, K, L")
        self.press("down", "lb")
        self.assertEqual(self.picker()[1], ["Mexico City"], "within N: to the start of M")
        self.press("lb")
        self.assertEqual(self.picker()[1], ["Lima"])
        self.press("back")
        self.assertEqual(self.picker(), ("Time zone", ["Americas"], ["Europe"]), "the regions, on the one left")
        self.press("back")
        self.assertEqual((c.screen, c.picker), ("settings", None))
        self.assertEqual(self.system.last("time_zone"), {"cmd": "time_zone"}, "nothing chosen")

    def test_a_before_the_list_came(self):
        c = self.to_tz()
        self.press("confirm", "confirm")
        self.assertIsNone(c.picker)
        self.assertEqual(self.system.last("time_zone"), {"cmd": "time_zone"})
        self.zones()
        self.assertEqual(self.picker()[0], "Time zone", "it opens when the list comes")

    def test_late_zone_list_does_not_interrupt_power_settings(self):
        c = self.to_tz()
        self.press("confirm", "confirm", "down")
        self.zones()
        self.assertIsNone(c.picker)
        self.assertEqual(self.focused(), "Auto shut down")

    def test_choosing_while_never_chosen_ends_the_looking(self):
        """London kept on purpose is a choice: couchmix-system is told,
        and never looks it up after."""
        self.to_tz()
        self.zones()
        self.press("confirm", "confirm", "confirm")
        self.assertEqual(self.picker()[1], ["London"])
        self.press("confirm")
        self.assertEqual(self.system.last("time_zone"), {"cmd": "time_zone", "set": "Europe/London"})

    def test_the_zone_in_use_chosen_again_sends_nothing(self):
        self.to_tz(auto=False, how="chosen")
        self.zones()
        n = len(self.system.sent)
        self.press("confirm", "confirm", "confirm", "confirm")
        self.assertEqual(len(self.system.sent), n)

    def test_a_choice_that_didnt_take(self):
        c = self.to_tz(auto=False)
        self.zones()
        self.press("confirm", "confirm", "up", "confirm", "confirm")  # Asia, Tokyo
        self.assertEqual(self.system.last("time_zone"), {"cmd": "time_zone", "set": "Asia/Tokyo"})
        self.state(auto=False, busy="setting")
        self.assertEqual(c.toasts_said, [])
        self.state(auto=False, error="denied")
        self.assertEqual(c.toasts_said, [timezone.TZ_FAILED])
        self.assertIsNone(c.tz_picked)

    def test_refused(self):
        c = self.to_tz(auto=False)
        self.zones()
        self.press("confirm", "confirm", "up", "confirm", "confirm")
        c.on_system({"reply_to": "time_zone", "ok": False, "error": "unknown_zone"})
        self.assertEqual(c.toasts_said, [timezone.TZ_FAILED])

    def test_the_list_cleaned(self):
        bad = [["../../etc/passwd", "Europe", "x", "y"], ["Europe/Paris", "", "Paris", "France"], "Europe/Rome",
               ["Europe/Rome", "Europe", "Rome"], ["Europe/Oslo", "Europe", "Oslo", "Norway"],
               ["Europe/Oslo", "Europe", "Oslo again", "Norway"]]
        self.assertEqual(timezone.clean_zones(bad, lambda s, n: s[:n]), [("Europe/Oslo", "Europe", "Oslo", "Norway")])
        self.assertIsNone(timezone.clean_zones("nope", lambda s, n: s))
        self.assertEqual(timezone.clean_tz({"zone": "../x", "auto": "yes", "busy": "rm"}, lambda s, n: s)["zone"],
                         None)


if __name__ == "__main__":
    unittest.main()
