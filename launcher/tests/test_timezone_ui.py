#!/usr/bin/env python3
"""Exercise time zone selection during first-time setup and from Settings.
The launcher renders its region and city pickers and redraws the clock after
the time zone changes. The lookup fixture supplies a GeoJS response when the
console connects to Wi-Fi.

Against the fake library supervisor, couchmix-bt's fake, the real
couchmix-system with the sim's pretend nmcli, and tzdata's zones (the launcher
test image has them). The pretend timedated points a link in tmp at the zone,
and TZ in this process (the launcher's clock reads the zone as Qt does,
afresh at each tick). Needs PySide6: in the launcher test image
(console/sim/Dockerfile.launcher), from the repo root,

  docker run --rm -v "$PWD":/repo:ro -w /repo/launcher couchmix-sim-launcher python3 -m unittest -v tests.test_timezone_ui

With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import copy
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from driver import Driver, CONSOLE, qt  # noqa: E402

sys.path.insert(0, os.path.join(CONSOLE, "tests"))
sys.path.insert(0, os.path.join(os.path.dirname(CONSOLE), "system", "sim"))
sys.path.insert(0, os.path.join(os.path.dirname(CONSOLE), "system", "tests"))

ZONEINFO = "/usr/share/zoneinfo"

if qt:
    from couchmix_launcher import netsetup, theme
    from test_network_ui import NetSystem, PRO
    from test_timezone import geojs
    import fake_nmcli


class TzSystem(NetSystem if qt else object):
    """NetSystem with the time zone: /etc/localtime a link in tmp, the
    never-chosen marker there when marked, and
    timedatectl pretended (the link, and TZ for this process's clock)."""

    def __init__(self, tmp, sup_sock, world, setup, marked):
        self.localtime = os.path.join(tmp, "localtime")
        self.point("Europe/London")
        self.tz_marker = os.path.join(tmp, "time-zone-auto")
        if marked:
            with open(self.tz_marker, "w") as f:
                f.write("never chosen\n")
        self.set_calls = []
        super().__init__(tmp, sup_sock, world, setup, time_zone_marker=self.tz_marker, localtime=self.localtime,
                         zoneinfo=ZONEINFO, timedatectl="timedatectl")

    def point(self, zone):
        if os.path.lexists(self.localtime):
            os.remove(self.localtime)
        os.symlink(os.path.join(ZONEINFO, zone), self.localtime)
        os.environ["TZ"] = zone

    def run(self, args, **kw):
        if os.path.basename(args[0]) == "timedatectl" and args[-2:-1] == ["set-timezone"]:
            self.set_calls.append(args[-1])
            self.point(args[-1])
            return subprocess.CompletedProcess(args, 0, "", "")
        return NetSystem.run(self, args, **kw)


def clock_text():
    """What the top bar's clock says now ("h:mm AP"), in this process's TZ."""
    time.tzset()
    t = time.localtime()
    return f"{t.tm_hour % 12 or 12}:{t.tm_min:02d} {'AM' if t.tm_hour < 12 else 'PM'}"


@unittest.skipIf(qt is None, "needs PySide6")
@unittest.skipUnless(os.path.exists(os.path.join(ZONEINFO, "zone.tab")), "needs tzdata")
class TimeZone(Driver, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="timezone-")
        self.sock = os.path.join(self.tmp, "sup.sock")
        tz_was = os.environ.get("TZ")
        self.addCleanup(self.restore_tz, tz_was)

    @staticmethod
    def restore_tz(was):
        if was is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = was
        time.tzset()

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])

    def ready(self, world, setup, marked):
        import fake_bt
        import fake_library_supervisor as fls
        # The system suite exercises the HTTP client and socket with a local server.
        # Keep this GUI fixture independent of the transport while exercising the real lookup worker.
        self.lookup = self.enterContext(mock.patch("couchmix_system.timezone.lookup", return_value=(geojs(), None)))
        self.bt = fake_bt.FakeBt(os.path.join(self.tmp, "bt.sock"))
        self.addCleanup(self.bt.close)
        self.bt.paired[PRO] = {"name": "Pro Controller", "connected": True}
        self.fake = fls.Fake(types.SimpleNamespace(socket=self.sock, seed="design", play_seconds=600,
                                                   launch_seconds=0.2))
        self.fake.start()
        self.addCleanup(self.fake.close)
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)
        w = copy.deepcopy(fake_nmcli.WORLD)
        w.update(join_s=0.4, **world)
        self.sys = TzSystem(self.tmp, self.sock, w, setup, marked)
        self.addCleanup(self.sys.close)
        la = self.launcher(bt_socket=self.bt.path, system_socket=self.sys.path)
        self.input({"event": "pads", "pads": [{"key": PRO.lower(), "slot": 0, "name": "Pro Controller",
                                               "battery": None, "has_home": True, "silent": False,
                                               "layout": "nintendo"}]})
        self.assertTrue(self.pump(lambda: la.has_library and la.look() == "content" and la.output()
                                  and (la.net or {}).get("available") and la.tz.get("zone"), timeout=10))
        self.backend.wrap(self.no_toasts)()
        return la

    def named(self, item, name):
        """item's descendants with this objectName."""
        out = []
        for child in item.childItems():
            if child.objectName() == name:
                out.append(child)
            out += self.named(child, name)
        return out

    def no_toasts(self):
        self.la.toast_queue.clear()
        self.la.toast = None

    def both(self, name, then=None):
        self.backend.wrap(self.no_toasts)()
        for mode in ("light", "dark"):
            self.look(mode)
            self.shot(f"{name}-{mode}")
            if then:
                then(mode)
        self.look("light")

    def on_screen(self, name):
        self.draw()
        w, h = self.view.width(), self.view.height()
        for it, (left, top, right, bottom) in self.drawn(self.item(name)):
            self.assertTrue(left >= 0 and top >= 0 and right <= w and bottom <= h,
                            f"{name}: {it.objectName() or type(it).__name__} at {(left, top, right, bottom)}")

    def readable(self, name, panel=None):
        """Every word in item name holds 4.5:1 against the ground (or the
        panel it's on)."""
        t = self.backend.views["theme"]
        seen = []

        def walk(it, fill):
            n = it.objectName()
            if n in ("setRow", "pickerRow", "setupTvButton"):
                background = it.property("fill")
                fill = background.name() if background.alpha() else t["raised"]
            elif n == "picker":
                fill = t["raised"]
            elif n == "setHintKey":
                fill = it.property("color").name()
            if not it.isVisible():
                return
            if it.inherits("QQuickText") and it.property("text"):
                c = it.property("color").name()
                seen.append(it.property("text"))
                self.assertGreaterEqual(theme.contrast(c, fill or t["ground"]), 4.5,
                                        f"{it.property('text')!r}: {c} on {fill or t['ground']}")
            for child in it.childItems():
                walk(child, fill)
        walk(self.item(name), None)
        self.assertTrue(seen, name)

    # ── the setup ──
    def test_the_setup_looks_up_the_zone_for_home_clock(self):
        la = self.ready({"active": {"wlan0": None, "eth0": None}}, setup=True, marked=True)
        self.assertTrue(self.pump(lambda: la.setup and la.screen == "pairing"))
        self.assertEqual((la.tz["zone"], la.tz["auto"]), ("Europe/London", True))
        self.lookup.assert_not_called()
        self.tap("a")
        self.assertEqual(la.screen, "setupwifi")
        self.assertTrue(self.pump(lambda: len(self.backend.views["setupwifi"]["rows"]) > 1))
        time.sleep(netsetup.SETTLE_S)
        self.tap("a")  # Couchmix Home: saved, joined straight away
        self.assertTrue(self.pump(lambda: self.backend.views["wifijoin"].get("done"), timeout=10))
        self.tap("a")
        self.assertEqual(la.screen, "profile")
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "home" and not la.setup))
        self.assertTrue(self.pump(lambda: la.tz.get("how") == "looked_up", timeout=10), la.tz)
        self.assertEqual(self.sys.set_calls, ["America/Los_Angeles"])
        self.lookup.assert_called_once()
        self.assertFalse(os.path.exists(self.sys.tz_marker), "never looked up again")
        self.assertTrue(self.pump(lambda: self.item("clock").property("text") == clock_text(), timeout=5),
                        "the clock in Los Angeles")

    # ── Settings ──
    def to_section(self):
        la = self.la
        self.tap("up")
        self.tap("right", 4)
        self.tap("a")
        self.assertEqual(la.screen, "settings")
        self.tap("down", [s for s, _ in la.sections()].index("system"))
        self.assertEqual(la.section(), "system")

    def focused(self):
        return next((r["label"] for r in self.backend.views["picker"]["rows"] if r["focused"]), None)

    def test_settings_a_region_then_a_city_and_the_clock(self):
        """setup.sh's console: no marker, never looked up. Chosen here."""
        la = self.ready({}, setup=False, marked=False)
        self.assertTrue(self.pump(lambda: la.online()))
        self.to_section()
        v = self.backend.views["settings"]
        self.assertEqual(v["title"], "System")
        self.assertEqual([(r["kind"], r["label"], r["detail"]) for r in v["groups"][0]["rows"]],
                         [("picker", "Time zone", "London, United Kingdom")])
        self.assertTrue(self.pump(lambda: la.tz_zones, timeout=5), "the list asked for as the section shows")
        sections = self.box(self.item("setSections"))
        self.assertLess(sections[3], self.view.height() - 56, "all sections fit")
        self.both("tz-settings", lambda m: (self.on_screen("setSections"), self.readable("setPane")))
        self.tap("a")  # in among its settings
        self.tap("a")  # the regions
        p = self.backend.views["picker"]
        self.assertEqual((p["title"], self.focused()), ("Time zone", "Europe"))
        self.assertEqual([r for r, _, _ in la.tz_items("tzregion")],
                         ["Africa", "Americas", "Antarctica", "Arctic", "Asia", "Atlantic", "Australia", "Europe",
                          "Indian Ocean", "Pacific"])
        self.both("tz-regions", lambda m: (self.on_screen("picker"), self.readable("picker")))
        for _ in range(10):
            if self.focused() == "Asia":
                break
            self.tap("up")
        self.assertEqual(self.focused(), "Asia")
        self.tap("a")
        p = self.backend.views["picker"]
        self.assertEqual(p["title"], "Asia")
        self.assertRegex(p["more"], r"^1–7 of \d+$")
        for _ in range(40):
            if (self.focused() or "").startswith("T"):
                break
            self.tap("rb")
        for _ in range(20):
            if self.focused() == "Tokyo":
                break
            self.tap("down")
        self.assertEqual(self.focused(), "Tokyo")
        self.assertEqual(next(r["detail"] for r in self.backend.views["picker"]["rows"] if r["focused"]), "Japan")
        self.both("tz-cities", lambda m: (self.on_screen("picker"), self.readable("picker")))
        self.backend.wrap(la.set_background)("auto")
        self.assertTrue(self.pump(lambda: self.item("clock").property("text") == clock_text(), timeout=2),
                        "London's time")
        before = self.item("clock").property("text")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.tz.get("zone") == "Asia/Tokyo", timeout=5))
        self.assertEqual(self.sys.set_calls, ["Asia/Tokyo"])
        self.lookup.assert_not_called()
        # Drawn again as the zone changes, not at the next minute.
        self.assertTrue(self.pump(lambda: self.item("clock").property("text") == clock_text(), timeout=2),
                        (self.item("clock").property("text"), clock_text()))
        self.assertNotEqual(self.item("clock").property("text"), before)
        self.assertEqual(la.local_hour, time.localtime().tm_hour)
        self.assertEqual(self.backend.views["theme"]["light"], 5 <= la.local_hour < 19)
        v = self.backend.views["settings"]
        self.assertEqual(v["groups"][0]["rows"][0]["detail"], "Tokyo, Japan")
        self.both("tz-chosen", lambda m: self.readable("setPane"))


if __name__ == "__main__":
    unittest.main()
