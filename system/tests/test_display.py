#!/usr/bin/env python3
"""Mode selection against wlr-randr's output for four kinds of TV, and the
Display that keeps each output in its mode. Standard library only:

  python3 -m unittest discover -s tests      (from system/)

The samples in wlr-randr/ are what wlr-randr 0.4.1 prints with --json, for
TVs whose EDID mode lists are typical of their kind. They were built, not
captured (only the Pi's own TV has been seen, preferring 4K at
30 Hz): refresh rates in mHz the way wlroots computes them from each
mode's CEA or VESA timing, interlaced modes left out as wlroots does,
modes in the order DRM sorts them, and numbers printed through wlr-randr's
float, as its source does (59.939999). headless.json is the sim's labwc,
captured.
"""

import copy
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from couchmix_system.display import (AUTO, RETRY_S, SCANOUT_SETTLE_S, Display, Mode, Output, Randr,  # noqa: E402
                                     parse_json, pick, scale_for)

SAMPLES = os.path.join(HERE, "wlr-randr")
TVS = ("samsung-4k30", "lg-1080p", "sharp-720p", "vizio-1080p5994")


def sample(name):
    with open(os.path.join(SAMPLES, f"{name}.json")) as f:
        return f.read()


def outputs(name):
    return parse_json(sample(name))


def mode(text):
    """"1920x1080@59940" to a Mode."""
    return Mode.from_key(text)


class FakeSettings:
    def __init__(self):
        self.data = {"display": {"overrides": {}}, "sound": {"volume": 80, "muted": False}}
        self.saves = 0

    def save(self):
        self.saves += 1


class FakeRandr:
    """A compositor with outputs from the samples: set_mode changes the
    current mode (and the scale, given one) the way wlr-randr would,
    refusing modes not listed; set_scale the scale. sets has the modes
    asked for, scales the scales asked for on their own."""

    def __init__(self, *names):
        self.plug(*names)
        self.sets = []
        self.scales = []
        self.refuse = set()
        self.refuse_scale = False
        self.recreates = []
        self.refuse_recreate = False
        self.on_recreate = None
        self.error = None
        self.down = False

    def plug(self, *names):
        self.outs = [o for n in names for o in outputs(n)]

    def outputs(self):
        if self.down:
            self.error = "failed to connect to display"
            return None
        return [Output(o.name, o.make, o.model, o.serial, o.enabled, list(o.modes), o.preferred, o.current,
                       o.scale, o.transform) for o in self.outs]

    def set_mode(self, name, m, scale=None, transform=None):
        self.sets.append((name, m.key) if transform is None else (name, m.key, transform))
        o = next(o for o in self.outs if o.name == name)
        if m not in o.modes or m.key in self.refuse:
            return False, "failed to apply configuration"
        o.current = m
        if scale is not None:
            o.scale = float(scale)
        if transform is not None:
            o.transform = transform
        return True, None

    def set_enabled(self, name, enabled):
        o = next(o for o in self.outs if o.name == name)
        o.enabled = enabled
        return True, None

    def set_scale(self, name, scale):
        self.scales.append((name, scale))
        if self.refuse_scale:
            return False, "failed to apply configuration"
        next(o for o in self.outs if o.name == name).scale = float(scale)
        return True, None

    def recreate(self, output):
        self.recreates.append(output.name)
        if self.refuse_recreate:
            return False, "failed to recreate output"
        if self.on_recreate is not None:
            self.on_recreate(output)
        return True, None


class FakeScanout:
    def __init__(self, observations=None):
        self.observations = observations or {}
        self.reads = []
        self.error = None

    def read(self, name):
        self.reads.append(name)
        value = self.observations.get(name)
        if isinstance(value, list):
            value = value.pop(0) if len(value) > 1 else value[0]
        return copy.deepcopy(value)


class Parsing(unittest.TestCase):
    def test_the_samsung(self):
        (o,) = outputs("samsung-4k30")
        self.assertEqual((o.name, o.display), ("HDMI-A-1", "Samsung Electric Company SAMSUNG 0x01000E00"))
        self.assertEqual(o.preferred, mode("3840x2160@30000"))
        self.assertEqual(o.current, o.preferred)
        self.assertIn(mode("1920x1080@59940"), o.modes)
        self.assertEqual(len(o.modes), 39)

    def test_no_serial(self):
        (o,) = outputs("sharp-720p")
        self.assertEqual((o.serial, o.display), (None, "Sharp Corporation SHARP HDMI"))

    def test_headless_has_no_refresh_and_no_name(self):
        (o,) = outputs("headless")
        self.assertEqual((o.current, o.preferred, o.display), (Mode(1920, 1080, 0), None, "HEADLESS-1"))

    def test_the_scale(self):
        self.assertEqual(outputs("headless")[0].scale, 1.0)
        (j,) = parse_json(sample("headless").replace('"scale": 1.000000', '"scale": 2.000000'))
        self.assertEqual(j.scale, 2.0)

    def test_two_outputs_and_a_disabled_one(self):
        (lg,) = json.loads(sample("lg-1080p"))
        lg.update(name="HDMI-A-2", enabled=False)
        a, b = parse_json(json.dumps(json.loads(sample("samsung-4k30")) + [lg]))
        self.assertEqual((a.name, a.enabled, b.name, b.enabled), ("HDMI-A-1", True, "HDMI-A-2", False))
        self.assertEqual(b.display, "Goldstar Company Ltd LG TV 0x01010101")

    def test_every_mode_round_trips_through_wlr_randr(self):
        """--mode is matched on the exact mHz, after wlr-randr's
        round(strtod(refresh) * 1000)."""
        for tv in TVS:
            for m in outputs(tv)[0].modes:
                arg = m.arg()
                size, rate = arg.split("@")
                self.assertEqual(round(float(rate.removesuffix("Hz")) * 1000), m.mhz, arg)
                self.assertEqual(size, f"{m.width}x{m.height}")

    def test_labels(self):
        self.assertEqual(mode("1920x1080@59940").label(), "1080p (1920x1080), 59.94 Hz")
        self.assertEqual(mode("3840x2160@30000").label(), "4K (3840x2160), 30 Hz")
        self.assertEqual(mode("1024x768@60004").label(), "1024x768, 60 Hz")
        self.assertEqual(mode("1920x1080@23976").label(), "1080p (1920x1080), 23.98 Hz")
        self.assertEqual(Mode(1920, 1080).label(), "1080p (1920x1080)")

    def test_keys(self):
        self.assertEqual(Mode.from_key("1280x720@60000"), Mode(1280, 720, 60000))
        for bad in ("auto", "1280x720", "1280x720@", "x@1", None, 5, "1280x720@60000 "):
            self.assertIsNone(Mode.from_key(bad), bad)


class Picking(unittest.TestCase):
    def check(self, tv, want, rule):
        (o,) = outputs(tv)
        got, why = pick(o)
        self.assertEqual((got and got.key, why), (want, rule), tv)

    def test_a_4k30_tv_gets_1080p60(self):
        self.check("samsung-4k30", "1920x1080@60000", "1080p60")

    def test_a_1080p_tv_keeps_1080p60(self):
        self.check("lg-1080p", "1920x1080@60000", "1080p60")

    def test_a_720p_tv_gets_720p60(self):
        """Not 1080p at 24 Hz (too slow), nor the 5:4 1280x1024 (larger,
        but not the TV's shape)."""
        self.check("sharp-720p", "1280x720@60000", "largest")

    def test_a_tv_with_1080p_only_at_59_94(self):
        self.check("vizio-1080p5994", "1920x1080@59940", "1080p60")

    def test_the_sim_is_left_alone(self):
        self.check("headless", None, None)

    def test_60_beats_59_94_when_both_are_there(self):
        o = Output("HDMI-A-1", modes=[mode("1920x1080@59940"), mode("1920x1080@60000")])
        self.assertEqual(pick(o)[0], mode("1920x1080@60000"))

    def test_a_50_hz_tv(self):
        o = Output("HDMI-A-1", modes=[mode("3840x2160@25000"), mode("1920x1080@50000"),
                                      mode("1920x1080@25000"), mode("1280x720@50000")])
        o.preferred = o.modes[0]
        self.assertEqual(pick(o), (mode("1920x1080@50000"), "largest"))

    def test_a_tv_with_nothing_fast_enough_gets_its_preferred_mode(self):
        o = Output("HDMI-A-1", modes=[mode("3840x2160@30000"), mode("1920x1080@24000")])
        o.preferred = o.modes[0]
        self.assertEqual(pick(o), (mode("3840x2160@30000"), "preferred"))

    def test_a_monitor_without_1080p_keeps_its_shape(self):
        o = Output("DP-1", modes=[mode("1920x1200@59950"), mode("1680x1050@59883"), mode("1280x1024@60020"),
                                  mode("1440x900@59887")])
        o.preferred = o.modes[0]
        self.assertEqual(pick(o), (mode("1680x1050@59883"), "largest"))

    def test_shape_only_when_the_preferred_mode_has_one_to_match(self):
        o = Output("HDMI-A-1", modes=[mode("2560x1080@60000"), mode("1280x1024@60020"), mode("1024x768@60004")])
        o.preferred = o.modes[0]
        self.assertEqual(pick(o), (mode("1280x1024@60020"), "largest"))

    def test_closest_to_60_among_the_same_size(self):
        o = Output("HDMI-A-1", modes=[mode("1280x720@50000"), mode("1280x720@75000"), mode("1280x720@59940")])
        self.assertEqual(pick(o)[0], mode("1280x720@59940"))

    def test_the_players_choice_if_listed(self):
        (o,) = outputs("samsung-4k30")
        self.assertEqual(pick(o, mode("1280x720@50000")), (mode("1280x720@50000"), "yours"))
        self.assertEqual(pick(o, mode("1366x768@59790")), (mode("1920x1080@60000"), "1080p60"))


class Scales(unittest.TestCase):
    def test_4k_is_scale_2(self):
        """Its logical size, a game's window, is 1920x1080."""
        self.assertEqual(scale_for(mode("3840x2160@60000")), 2)
        self.assertEqual(scale_for(mode("3840x2160@30000")), 2)
        self.assertEqual(scale_for(mode("4096x2160@24000")), 2)  # 2048x1080

    def test_up_to_twice_1080p_each_way_is_scale_1(self):
        for key in ("1920x1080@60000", "2560x1440@60000", "1280x720@60000", "720x576@50000", "3840x1600@60000"):
            self.assertEqual(scale_for(mode(key)), 1, key)
        self.assertEqual(scale_for(Mode(1920, 1080, 0)), 1)  # the sim's
        self.assertEqual(scale_for(None), 1)

    def test_8k_is_scale_4(self):
        self.assertEqual(scale_for(mode("7680x4320@60000")), 4)


class Wlr(unittest.TestCase):
    def runner(self, replies):
        calls = []

        def run(args, **kw):
            calls.append(args[1:])
            out = replies[tuple(args[1:])]
            if isinstance(out, list):
                out = out.pop(0)
            if isinstance(out, Exception):
                raise out
            rc, stdout, stderr = out
            return subprocess.CompletedProcess(args, rc, stdout, stderr)
        return run, calls

    def test_json_first(self):
        run, calls = self.runner({("--json",): (0, sample("samsung-4k30"), "")})
        self.assertEqual(Randr(run=run).outputs(), outputs("samsung-4k30"))
        self.assertEqual(calls, [["--json"]])

    def test_output_that_isnt_json(self):
        run, _ = self.runner({("--json",): (0, "HDMI-A-1\n", "")})
        r = Randr(run=run)
        self.assertIsNone(r.outputs())
        self.assertEqual(r.error, "wlr-randr's output couldn't be read")

    def test_no_compositor(self):
        run, _ = self.runner({("--json",): (1, "", "failed to connect to display\n")})
        r = Randr(run=run)
        self.assertIsNone(r.outputs())
        self.assertEqual(r.error, "failed to connect to display")

    def test_not_installed(self):
        run, _ = self.runner({("--json",): FileNotFoundError()})
        r = Randr(run=run)
        self.assertIsNone(r.outputs())
        self.assertEqual(r.error, "wlr-randr isn't installed")

    def test_setting_a_mode(self):
        run, calls = self.runner({("--output", "HDMI-A-1", "--mode", "1920x1080@59.940Hz"): (0, "", ""),
                                  ("--output", "HDMI-A-1", "--mode", "3840x2160@60.000Hz"):
                                      (1, "", "unknown mode: 3840x2160@60.000Hz\n")})
        r = Randr(run=run)
        self.assertEqual(r.set_mode("HDMI-A-1", mode("1920x1080@59940")), (True, None))
        self.assertEqual(r.set_mode("HDMI-A-1", mode("3840x2160@60000")),
                         (False, "unknown mode: 3840x2160@60.000Hz"))

    def test_a_mode_with_its_scale_and_a_scale_alone(self):
        run, calls = self.runner({("--output", "HDMI-A-1", "--mode", "3840x2160@30.000Hz", "--scale", "2"): (0, "", ""),
                                  ("--output", "HDMI-A-1", "--scale", "1"): (0, "", "")})
        r = Randr(run=run)
        self.assertEqual(r.set_mode("HDMI-A-1", mode("3840x2160@30000"), 2), (True, None))
        self.assertEqual(r.set_scale("HDMI-A-1", 1), (True, None))
        self.assertEqual(len(calls), 2)

    def test_recreate_releases_the_output_before_enabling_its_known_mode(self):
        output = outputs("lg-1080p")[0]
        off = ("--output", output.name, "--off")
        on = ("--output", output.name, "--on", "--mode", "1920x1080@60.000Hz", "--scale", "1")
        run, calls = self.runner({off: (0, "", ""), on: (0, "", "")})
        self.assertEqual(Randr(run=run).recreate(output), (True, None))
        self.assertEqual(calls, [list(off), list(on)])

    def test_recreate_disable_failure_does_not_change_the_mode(self):
        output = outputs("lg-1080p")[0]
        off = ("--output", output.name, "--off")
        run, calls = self.runner({off: (1, "", "disable refused")})
        self.assertEqual(Randr(run=run).recreate(output), (False, "disable refused"))
        self.assertEqual(calls, [list(off)])

    def test_recreate_enable_failure_restores_the_known_mode(self):
        output = outputs("lg-1080p")[0]
        off = ("--output", output.name, "--off")
        on = ("--output", output.name, "--on", "--mode", "1920x1080@60.000Hz", "--scale", "1")
        run, calls = self.runner({off: (0, "", ""),
                                  on: [(1, "", "enable refused"), (0, "", "")]})
        self.assertEqual(Randr(run=run).recreate(output), (False, "enable refused"))
        self.assertEqual(calls, [list(off), list(on), list(on)])

    def test_recreate_restore_failure_still_tries_to_enable_the_output(self):
        output = outputs("lg-1080p")[0]
        off = ("--output", output.name, "--off")
        on = ("--output", output.name, "--on", "--mode", "1920x1080@60.000Hz", "--scale", "1")
        fallback = ("--output", output.name, "--on")
        run, calls = self.runner({off: (0, "", ""), on: (1, "", "mode refused"),
                                  fallback: (1, "", "enable refused")})
        ok, error = Randr(run=run).recreate(output)
        self.assertFalse(ok)
        self.assertIn("restoring the output failed: mode refused", error)
        self.assertIn("enabling the output failed: enable refused", error)
        self.assertEqual(calls, [list(off), list(on), list(on), list(fallback)])

    def test_recreate_leaves_unknown_or_disabled_outputs_alone(self):
        for current, enabled in ((None, True), (mode("1920x1080@60000"), False)):
            with self.subTest(current=current, enabled=enabled):
                output = Output("HDMI-A-1", enabled=enabled, current=current)
                run, calls = self.runner({})
                self.assertFalse(Randr(run=run).recreate(output)[0])
                self.assertEqual(calls, [])


class Keeping(unittest.TestCase):
    def setUp(self):
        self.randr = FakeRandr("samsung-4k30")
        self.settings = FakeSettings()
        self.logged = []
        self.now = 100.0
        self.scanout = FakeScanout()
        self.d = Display(self.randr, self.settings, lambda kind, **f: self.logged.append({"kind": kind, **f}),
                         lambda: self.now, scanout=self.scanout)

    def current(self):
        return self.randr.outs[0].current.key

    def test_the_4k30_tv_is_put_in_1080p60_once(self):
        self.assertTrue(self.d.refresh("start"))
        self.assertEqual(self.current(), "1920x1080@60000")
        set_ = [r for r in self.logged if r["kind"] == "mode_set"]
        self.assertEqual([(r["mode"], r["rule"], r["was"]) for r in set_],
                         [("1920x1080@60000", "1080p60", "3840x2160@30000")])
        self.assertEqual(self.d.wire()["outputs"][0]["mode"]["id"], "1920x1080@60000")
        self.assertFalse(self.d.refresh("poll"))
        self.assertEqual(len(self.randr.sets), 1)

    def test_put_back_after_a_replug(self):
        """labwc brings a replugged TV up in its preferred mode."""
        self.d.refresh("start")
        self.randr.outs[0].current = self.randr.outs[0].preferred
        self.d.refresh("hotplug")
        self.assertEqual(self.current(), "1920x1080@60000")

    def test_a_trial_goes_back_unless_kept(self):
        self.d.refresh("start")
        self.assertIsNone(self.d.choose(None, "1280x720@60000"))
        self.assertEqual(self.current(), "1280x720@60000")
        trial = self.d.wire()["trial"]
        self.assertEqual((trial["output"], trial["mode"]["id"], trial["seconds"]), ("HDMI-A-1", "1280x720@60000", 15))
        self.assertEqual(self.d.wire()["outputs"][0]["override"], None)
        self.assertFalse(self.d.refresh("poll"), "a poll doesn't undo the trial")
        self.d.revert("timeout")
        self.assertEqual(self.current(), "1920x1080@60000")
        self.assertEqual(self.settings.data["display"]["overrides"], {})

    def test_a_trial_ends_when_its_tv_does(self):
        """Another TV on the port mid-trial, listing the same mode: it gets
        its own rules, and Keep has nothing to remember for either TV."""
        self.d.refresh("start")
        self.d.choose(None, "1280x720@60000")
        self.randr.plug("lg-1080p")
        self.d.refresh("hotplug")
        self.assertIsNone(self.d.wire()["trial"])
        self.assertEqual(self.current(), "1920x1080@60000")
        self.assertEqual(self.d.keep(), "There's no mode to keep.")
        self.assertEqual(self.settings.data["display"]["overrides"], {})

    def test_kept_is_kept_for_this_tv_only(self):
        self.d.refresh("start")
        self.d.choose("HDMI-A-1", "1280x720@60000")
        self.assertIsNone(self.d.keep())
        name = "Samsung Electric Company SAMSUNG 0x01000E00"
        self.assertEqual(self.settings.data["display"]["overrides"], {name: "1280x720@60000"})
        self.assertGreater(self.settings.saves, 0)
        self.d.refresh("poll")
        self.assertEqual(self.current(), "1280x720@60000")
        self.assertEqual(self.d.wire()["outputs"][0]["override"]["id"], "1280x720@60000")
        # Another TV on the same port: its own rules.
        self.randr.plug("vizio-1080p5994")
        self.d.refresh("hotplug")
        self.assertEqual(self.current(), "1920x1080@59940")
        # The Samsung back: the player's choice again.
        self.randr.plug("samsung-4k30")
        self.d.refresh("hotplug")
        self.assertEqual(self.current(), "1280x720@60000")
        # Automatic forgets it.
        self.assertIsNone(self.d.choose(None, AUTO))
        self.assertEqual(self.current(), "1920x1080@60000")
        self.assertEqual(self.settings.data["display"]["overrides"], {})

    def test_a_mode_the_tv_doesnt_list(self):
        self.d.refresh("start")
        self.assertEqual(self.d.choose(None, "1366x768@59790"), "This display doesn't offer that mode.")
        self.assertEqual(self.d.choose(None, "nonsense"), "This display doesn't offer that mode.")
        self.assertEqual(self.d.keep(), "There's no mode to keep.")
        self.assertEqual(self.current(), "1920x1080@60000")

    def test_a_mode_the_display_refuses(self):
        self.d.refresh("start")
        self.randr.refuse.add("1280x720@50000")
        self.assertEqual(self.d.choose(None, "1280x720@50000"), "The display didn't take that mode.")
        self.assertIsNone(self.d.trial)
        self.assertEqual(self.settings.data["display"]["overrides"], {})
        self.assertEqual(self.current(), "1920x1080@60000")

    def test_a_choice_is_tried_even_after_a_failure(self):
        self.d.refresh("start")
        self.randr.refuse.add("1280x720@60000")
        self.assertEqual(self.d.choose(None, "1280x720@60000"), "The display didn't take that mode.")
        self.randr.refuse.clear()
        self.assertIsNone(self.d.choose(None, "1280x720@60000"))
        self.assertEqual(self.current(), "1280x720@60000")

    def test_a_trial_goes_back_even_to_a_mode_that_once_failed(self):
        """1080p60 failed once at start (the TV stayed at 4K30, and polls
        leave it be); a trial going back must still leave the trial mode."""
        self.randr.refuse.add("1920x1080@60000")
        self.d.refresh("start")
        self.randr.refuse.clear()
        self.d.choose(None, "1280x720@60000")
        self.d.revert("timeout")
        self.assertEqual(self.current(), "1920x1080@60000")

    def test_a_bad_choice_leaves_a_trial_running(self):
        self.d.refresh("start")
        self.d.choose(None, "1280x720@60000")
        self.d.choose(None, "1366x768@59790")
        self.assertIsNotNone(self.d.trial)

    def test_a_mode_that_wont_apply_isnt_tried_on_every_poll(self):
        self.randr.refuse.add("1920x1080@60000")
        self.d.refresh("start")
        self.d.refresh("poll")
        self.assertEqual(self.randr.sets, [("HDMI-A-1", "1920x1080@60000")])
        self.assertEqual(self.current(), "3840x2160@30000")
        # Another TV: tried again.
        self.randr.plug("lg-1080p")
        self.randr.outs[0].current = mode("1280x720@60000")
        self.randr.refuse.clear()
        self.d.refresh("hotplug")
        self.assertEqual(self.current(), "1920x1080@60000")

    def test_but_again_every_few_minutes(self):
        """A failure at boot mustn't leave a 4K30 TV at 4K30 until it's
        unplugged."""
        self.randr.refuse.add("1920x1080@60000")
        self.d.refresh("start")
        self.randr.refuse.clear()
        self.now += RETRY_S - 1
        self.d.refresh("poll")
        self.assertEqual(self.current(), "3840x2160@30000")
        self.now += 1
        self.d.refresh("poll")
        self.assertEqual(self.current(), "1920x1080@60000")

    def scale(self):
        return self.randr.outs[0].scale

    def test_1080p_stays_at_scale_1(self):
        self.d.refresh("start")
        self.assertEqual((self.current(), self.scale()), ("1920x1080@60000", 1.0))
        self.assertEqual(self.randr.scales, [])
        self.assertEqual([r.get("scale") for r in self.logged if r["kind"] == "mode_set"], [1])

    def test_4k_comes_with_scale_2_and_goes_with_it(self):
        """In the one configuration as its mode, a trial's and the way
        back's: no second commit, no scale left behind."""
        self.d.refresh("start")
        self.assertIsNone(self.d.choose(None, "3840x2160@30000"))
        self.assertEqual((self.current(), self.scale()), ("3840x2160@30000", 2.0))
        self.assertEqual(self.d.wire()["outputs"][0]["scale"], 2.0)
        self.d.revert("timeout")
        self.assertEqual((self.current(), self.scale()), ("1920x1080@60000", 1.0))
        self.assertEqual(self.randr.scales, [], "never a scale on its own")
        self.assertFalse(self.d.refresh("poll"))

    def test_a_console_found_at_4k_at_scale_1_gets_its_scale_alone(self):
        """Updated while the player's 4K was kept: no mode change, which
        would have the TV resync, just the scale."""
        self.settings.data["display"]["overrides"]["Samsung Electric Company SAMSUNG 0x01000E00"] = "3840x2160@30000"
        self.assertTrue(self.d.refresh("start"))
        self.assertEqual(self.randr.sets, [])
        self.assertEqual(self.randr.scales, [("HDMI-A-1", 2)])
        self.assertEqual(self.scale(), 2.0)
        (r,) = [r for r in self.logged if r["kind"] == "scale_set"]
        self.assertEqual((r["mode"], r["scale"], r["was"], r["ok"]), ("3840x2160@30000", 2, 1.0, True))
        self.assertFalse(self.d.refresh("poll"))
        self.assertEqual(len(self.randr.scales), 1)

    def test_a_scale_someone_changed_is_put_back(self):
        self.d.refresh("start")
        self.randr.outs[0].scale = 2.0
        self.d.refresh("poll")
        self.assertEqual((self.randr.scales, self.scale()), ([("HDMI-A-1", 1)], 1.0))

    def test_a_mode_the_rules_leave_alone_gets_its_scale(self):
        """A headless output at a custom 4K mode, which no rule picks."""
        self.randr.plug("headless")
        self.randr.outs[0].modes = [Mode(3840, 2160, 0)]
        self.randr.outs[0].current = Mode(3840, 2160, 0)
        self.d.refresh("start")
        self.assertEqual((self.randr.sets, self.randr.scales), ([], [("HEADLESS-1", 2)]))

    def test_a_scale_that_wont_apply_isnt_asked_for_on_every_poll(self):
        self.settings.data["display"]["overrides"]["Samsung Electric Company SAMSUNG 0x01000E00"] = "3840x2160@30000"
        self.randr.refuse_scale = True
        self.d.refresh("start")
        self.d.refresh("poll")
        self.assertEqual(self.randr.scales, [("HDMI-A-1", 2)])
        self.now += RETRY_S
        self.randr.refuse_scale = False
        self.d.refresh("poll")
        self.assertEqual(self.scale(), 2.0)

    def test_no_compositor(self):
        self.randr.down = True
        self.assertTrue(self.d.refresh("start"))
        self.assertEqual(self.d.wire(), {"outputs": [], "trial": None, "error": "failed to connect to display"})
        self.assertEqual(self.d.choose(None, AUTO), "No display is connected.")
        self.randr.down = False
        self.assertTrue(self.d.refresh("poll"))
        self.assertIsNone(self.d.wire()["error"])

    def test_what_the_launcher_is_told(self):
        self.d.refresh("start")
        out = self.d.wire()["outputs"][0]
        self.assertEqual(out["display"], "Samsung Electric Company SAMSUNG 0x01000E00")
        self.assertEqual((out["auto"]["id"], out["rule"]), ("1920x1080@60000", "1080p60"))
        self.assertEqual(out["preferred"]["label"], "4K (3840x2160), 30 Hz")
        self.assertEqual(len(out["modes"]), 39)
        json.dumps(out)  # it goes over a socket


class ScanoutRecovery(unittest.TestCase):
    def setUp(self):
        self.randr = FakeRandr("lg-1080p")
        self.scanout = FakeScanout()
        self.settings = FakeSettings()
        self.logged = []
        self.now = 100.0
        self.d = Display(self.randr, self.settings, lambda kind, **f: self.logged.append({"kind": kind, **f}),
                         lambda: self.now, scanout=self.scanout)

    def primary(self, destination=(0, 0, 3840, 2160), dimensions=(1920, 1080), plane=83, fb=686):
        return {"connector": 35, "crtc": 94, "mode": list(dimensions),
                "destination": list(destination), "plane": plane, "fb": fb, "source": [0, 0, 3840, 2160]}

    def test_reported_1080p_with_a_confirmed_4k_destination_is_recreated(self):
        bad = self.primary()
        self.scanout.observations["HDMI-A-1"] = bad
        self.randr.on_recreate = lambda output: self.scanout.observations.update(
            {output.name: self.primary(destination=(0, 0, 1920, 1080))})
        self.d.refresh("poll")
        self.assertEqual(self.randr.recreates, ["HDMI-A-1"])
        self.assertEqual(self.randr.sets, [], "the reported mode was already correct")
        (event,) = [event for event in self.logged if event["kind"] == "scanout_recovery"]
        self.assertEqual((event["observed"], event["ok"], event["error"]), (bad, True, None))
        self.d.refresh("poll")
        self.assertEqual(self.randr.recreates, ["HDMI-A-1"])

    def test_a_4k_source_scaled_to_a_1080p_destination_is_healthy(self):
        self.scanout.observations["HDMI-A-1"] = self.primary(destination=(0, 0, 1920, 1080))
        self.d.refresh("poll")
        self.assertEqual(self.randr.recreates, [])

    def test_confirmation_allows_framebuffer_rotation(self):
        self.scanout.observations["HDMI-A-1"] = [self.primary(fb=686), self.primary(fb=688)]
        self.d.refresh("poll")
        self.assertEqual(self.randr.recreates, ["HDMI-A-1"])

    def test_a_transient_or_changing_mismatch_is_left_alone(self):
        for second in (None, self.primary(destination=(0, 0, 1920, 1080)),
                       self.primary(plane=95), self.primary(destination=(0, 0, 2560, 1440)),
                       {**self.primary(), "connector": 44}, {**self.primary(), "crtc": 106}):
            with self.subTest(second=second):
                self.scanout.observations["HDMI-A-1"] = [self.primary(), second]
                self.d.refresh("poll")
                self.assertEqual(self.randr.recreates, [])

    def test_a_post_modeset_plane_can_settle_before_confirmation(self):
        self.scanout.observations["HDMI-A-1"] = self.primary()

        def settle(seconds):
            self.assertEqual(seconds, SCANOUT_SETTLE_S)
            self.scanout.observations["HDMI-A-1"] = self.primary(destination=(0, 0, 1920, 1080))

        with patch("couchmix_system.display.time.sleep", side_effect=settle) as waited:
            self.d.refresh("poll")
        waited.assert_called_once_with(SCANOUT_SETTLE_S)
        self.assertEqual(self.randr.recreates, [])

    def test_a_mode_transition_is_left_alone(self):
        self.scanout.observations["HDMI-A-1"] = self.primary(dimensions=(3840, 2160))
        self.d.refresh("poll")
        self.assertEqual(self.randr.recreates, [])

    def test_unavailable_scanout_does_not_reset_the_output(self):
        self.scanout.error = "Cannot open DRM device"
        self.d.refresh("poll")
        self.assertEqual(self.randr.recreates, [])

    def test_disabled_or_unknown_outputs_are_not_inspected(self):
        self.randr.outs[0].enabled = False
        self.d.refresh("poll")
        self.randr.plug("headless")
        self.randr.outs[0].current = None
        self.d.refresh("poll")
        self.assertEqual(self.scanout.reads, [])
        self.assertEqual(self.randr.recreates, [])

    def test_failed_recovery_is_not_repeated_on_every_poll(self):
        self.scanout.observations["HDMI-A-1"] = self.primary()
        self.randr.refuse_recreate = True
        self.d.refresh("poll")
        self.d.refresh("poll")
        self.now += RETRY_S - 1
        self.d.refresh("poll")
        self.assertEqual(self.randr.recreates, ["HDMI-A-1"])
        self.now += 1
        self.d.refresh("poll")
        self.assertEqual(self.randr.recreates, ["HDMI-A-1", "HDMI-A-1"])
        self.assertFalse(self.logged[-1]["ok"])

    def test_a_persistent_mismatch_is_bounded_even_after_success(self):
        self.scanout.observations["HDMI-A-1"] = self.primary()
        self.d.refresh("poll")
        self.d.refresh("poll")
        self.assertEqual(self.randr.recreates, ["HDMI-A-1"])

    def test_only_the_oversized_output_is_recreated(self):
        self.randr.plug("lg-1080p", "lg-1080p")
        self.randr.outs[1].name = "HDMI-A-2"
        self.scanout.observations = {"HDMI-A-1": self.primary(),
                                     "HDMI-A-2": self.primary(destination=(0, 0, 1920, 1080), plane=95)}
        self.d.refresh("poll")
        self.assertEqual(self.randr.recreates, ["HDMI-A-1"])
        self.assertTrue(all(output.enabled for output in self.randr.outs))
        self.assertEqual([output.current for output in self.randr.outs], [mode("1920x1080@60000")] * 2)


class HandheldDisplay(unittest.TestCase):
    def _panel(self, transform="270"):
        m120 = Mode(1080, 1920, 120000)
        m60 = Mode(1080, 1920, 60000)
        o = Output("DSI-1", enabled=True, transform=transform)
        o.add(m120, preferred=True, current=m120)
        o.add(m60)
        return o

    def test_rotated_portrait_panel_picks_1080p60_by_default_and_120hz_when_high_refresh_preferred(self):
        panel = self._panel("270")
        picked, rule = pick(panel)
        self.assertEqual((picked, rule), (Mode(1080, 1920, 60000), "1080p60"))
        self.assertEqual(scale_for(picked, "270"), 1)
        self.assertEqual(picked.wire("270")["label"], "1080p (1920x1080), 60 Hz")
        self.assertEqual(picked.wire("270")["width"], 1920)
        self.assertEqual(picked.wire("270")["height"], 1080)
        self.assertEqual(picked.wire("270")["id"], "1080x1920@60000")

        fast, fast_rule = pick(panel, prefer_high_refresh=True)
        self.assertEqual((fast, fast_rule), (Mode(1080, 1920, 120000), "1080p"))
        self.assertEqual(fast.wire("270")["label"], "1080p (1920x1080), 120 Hz")
        self.assertEqual(fast.wire("270")["hz"], 120.0)
        # Player override still wins over high-refresh auto selection.
        self.assertEqual(pick(panel, Mode(1080, 1920, 60000), prefer_high_refresh=True),
                         (Mode(1080, 1920, 60000), "yours"))

    def test_unrotated_portrait_internal_panel_auto_rotates_to_90_at_120hz(self):
        randr = FakeRandr()
        randr.outs = [self._panel("normal")]
        d = Display(randr, FakeSettings(), lambda *a, **kw: None, lambda: 10.0,
                    scanout=FakeScanout(), internal_panel=True, dockable=True)
        d.refresh("start")
        self.assertEqual(randr.outs[0].transform, "90")
        self.assertEqual(randr.outs[0].current, Mode(1080, 1920, 120000))
        out = d.wire()["outputs"][0]
        self.assertEqual(out["mode"]["label"], "1080p (1920x1080), 120 Hz")
        self.assertEqual(out["auto"]["id"], "1080x1920@120000")
        self.assertEqual(out["rule"], "1080p")

    def test_docked_external_120hz_tv_still_picks_1080p60(self):
        randr = FakeRandr()
        dsi = self._panel("90")
        dp = Output("DP-1", make="LG", model="TV", enabled=True)
        dp.add(Mode(1920, 1080, 120000), preferred=True, current=Mode(1920, 1080, 120000))
        dp.add(Mode(1920, 1080, 60000))
        randr.outs = [dsi, dp]
        d = Display(randr, FakeSettings(), lambda *a, **kw: None, lambda: 10.0,
                    scanout=FakeScanout(), internal_panel=True, dockable=True)
        d.refresh("hotplug")
        self.assertEqual(randr.outs[1].current, Mode(1920, 1080, 60000))
        self.assertEqual(d.wire()["outputs"][0]["rule"], "1080p60")

    def test_docking_switches_between_internal_dsi_and_external_dp(self):
        randr = FakeRandr()
        dsi = self._panel("270")
        dp = Output("DP-1", make="LG", model="TV", enabled=True)
        dp_mode = Mode(1920, 1080, 60000)
        dp.add(dp_mode, preferred=True, current=dp_mode)
        randr.outs = [dsi, dp]
        d = Display(randr, FakeSettings(), lambda *a, **kw: None, lambda: 10.0,
                    scanout=FakeScanout(), internal_panel=True, dockable=True)
        d.refresh("hotplug")
        self.assertFalse(randr.outs[0].enabled)
        self.assertTrue(randr.outs[1].enabled)
        self.assertEqual(d.first().name, "DP-1")
        # Undock: DP-1 disappears, DSI-1 turns back on.
        randr.outs = [randr.outs[0]]
        d.refresh("hotplug")
        self.assertTrue(randr.outs[0].enabled)
        self.assertEqual(d.first().name, "DSI-1")

    def test_docking_keeps_internal_panel_on_if_external_enable_fails(self):
        randr = FakeRandr()
        dsi = self._panel("90")
        dp = Output("DP-1", make="LG", model="TV", enabled=False)
        dp_mode = Mode(1920, 1080, 60000)
        dp.add(dp_mode, preferred=True)
        randr.outs = [dsi, dp]
        real_set = randr.set_enabled
        randr.set_enabled = lambda name, on: (False, "failed") if (name == "DP-1" and on) else real_set(name, on)
        d = Display(randr, FakeSettings(), lambda *a, **kw: None, lambda: 10.0,
                    scanout=FakeScanout(), internal_panel=True, dockable=True)
        d.refresh("hotplug")
        self.assertTrue(randr.outs[0].enabled)
        self.assertFalse(randr.outs[1].enabled)
        self.assertEqual(d.first().name, "DSI-1")

    def test_undock_retries_internal_panel_enable_quickly_after_transient_failure(self):
        randr = FakeRandr()
        dsi = self._panel("90")
        dsi.enabled = False
        randr.outs = [dsi]
        now = [10.0]
        attempts = [0]
        real_set = randr.set_enabled

        def flaky_enable(name, on):
            if name == "DSI-1" and on:
                attempts[0] += 1
                if attempts[0] == 1:
                    return False, "transient CRTC busy"
            return real_set(name, on)

        randr.set_enabled = flaky_enable
        d = Display(randr, FakeSettings(), lambda *a, **kw: None, lambda: now[0],
                    scanout=FakeScanout(), internal_panel=True, dockable=True)
        # First hotplug attempt hits a transient failure.
        d.refresh("hotplug")
        self.assertFalse(randr.outs[0].enabled)
        self.assertEqual(attempts[0], 1)
        # An immediate settle check inside the 1 s window does not hammer wlr-randr.
        now[0] += 0.5
        d.refresh("settled")
        self.assertFalse(randr.outs[0].enabled)
        self.assertEqual(attempts[0], 1)
        # The next hotplug follow-up (1.5 s later, well under RETRY_S=300) recovers the screen.
        now[0] += 1.0
        d.refresh("hotplug")
        self.assertTrue(randr.outs[0].enabled)
        self.assertEqual(d.first().name, "DSI-1")
        self.assertEqual(attempts[0], 2)


if __name__ == "__main__":
    unittest.main()
