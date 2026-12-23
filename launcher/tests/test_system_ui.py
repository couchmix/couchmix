#!/usr/bin/env python3
"""System screens in the launcher, headless (as test_launcher_ui): Settings,
the pairing screen, the power menu and the screen while the console goes
down, toasts, every dialog and the starting screen, in light and dark.

Against the fake library supervisor's design seed, couchmix-bt's fake
(console/tests/fake_bt.py) with a Pro Controller paired, and the real
couchmix-system over a four-mode test TV. Needs PySide6: in the launcher test
image (console/sim/Dockerfile.launcher), from the repo root,

  docker run --rm -v "$PWD":/repo:ro -w /repo/launcher couchmix-sim-launcher python3 -m unittest -v tests.test_system_ui

With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import os
import sys
import tempfile
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from driver import Driver, CONSOLE, qt  # noqa: E402
from test_settings_ui import System  # noqa: E402

sys.path.insert(0, os.path.join(CONSOLE, "tests"))

if qt:
    from couchmix_launcher import console
    from couchmix_system.display import Mode, Output

PRO = "E4:17:D8:00:00:01"


def design_tv():
    """A four-mode test TV: Automatic picks 1080p60, and it offers 1080p50,
    720p60 and 4K30 besides."""
    modes = [Mode(1920, 1080, 60000), Mode(1920, 1080, 50000), Mode(1280, 720, 60000), Mode(3840, 2160, 30000)]
    return [Output("HDMI-A-1", "Samsung", "QE55Q60", None, True, modes, modes[3], modes[3])]


@unittest.skipIf(qt is None, "needs PySide6")
class Screens(Driver, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="system-")
        self.sock = os.path.join(self.tmp, "sup.sock")

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])

    def pro(self, **kw):
        return {"key": PRO.lower(), "slot": 0, "name": "Pro Controller", "battery": None, "has_home": True,
                "silent": False, "layout": "nintendo", **kw}

    def ready(self, launch_seconds=0.2, system=True, tv=None):
        """The launcher on home, the design seed's library in, the Pro
        Controller connected as player 1, couchmix-system's TV known
        (design_tv's four modes, or the recorded tv)."""
        import fake_bt
        import fake_library_supervisor as fls
        self.bt = fake_bt.FakeBt(os.path.join(self.tmp, "bt.sock"))
        self.addCleanup(self.bt.close)
        self.bt.paired[PRO] = {"name": "Pro Controller", "connected": True}
        self.fake = fls.Fake(types.SimpleNamespace(socket=self.sock, seed="design", play_seconds=600,
                                                   launch_seconds=launch_seconds))
        self.fake.start()
        self.addCleanup(self.fake.close)
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)
        self.sys = None
        if system:
            self.sys = System(self.tmp, self.sock, tv=tv or "samsung-4k30", outs=None if tv else design_tv())
            self.addCleanup(self.sys.close)
        la = self.launcher(bt_socket=self.bt.path, system_socket=self.sys.path if system else None)
        self.input({"event": "pads", "pads": [self.pro()]})
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.bt.up and la.bt_pads
                                  and la.look() == "content" and (not system or la.output() and la.sys_info),
                                  timeout=10))
        self.backend.wrap(self.no_toasts)()  # the driver's pad going, ours coming
        return la

    def no_toasts(self):
        self.la.toast_queue.clear()
        self.la.toast = None

    def both(self, name, then=None, toasts=False):
        """A screenshot in light and in dark; then(mode) checks each. The
        toasts the test's pads brought are let go first."""
        if not toasts:
            self.backend.wrap(self.no_toasts)()
        for mode in ("light", "dark"):
            self.look(mode)
            self.shot(f"{name}-{mode}")
            if then:
                then(mode)
        self.look("light")

    def on_screen(self, name):
        """Nothing item name draws is off the window."""
        self.draw()
        w, h = self.view.width(), self.view.height()
        for it, (left, top, right, bottom) in self.drawn(self.item(name)):
            where = f"{name}: {it.objectName() or type(it).__name__} at {(left, top, right, bottom)}"
            self.assertTrue(left >= 0 and top >= 0 and right <= w and bottom <= h, where)


    def to_section(self, name):
        la = self.la
        if la.pane:
            self.tap("b")
        step = [s for s, _ in la.sections()].index(name) - la.set_sel
        if step:
            self.tap("down" if step > 0 else "up", abs(step))
        self.assertEqual(la.section(), name)

    def open_settings(self):
        la = self.la
        self.tap("up")
        self.tap("right", 5)
        self.tap("a")
        self.assertEqual(la.screen, "settings")
        self.assertTrue(self.pump(lambda: la.storage and la.storage.get("total") and la.sys_info))
        return la

    def test_settings_and_pairing_in_both_modes(self):
        """Render Settings and an active pairing session in both palettes."""
        la = self.ready()
        self.open_settings()
        v = la.settings_view()
        row = v["groups"][0]["rows"][0]
        self.assertEqual((row["label"], row["detail"]), ("TV mode", "Automatic · 1920 × 1080 at 60 Hz"))
        self.assertIn({"label": "Storage"}, v["sections"])
        for mode in ("light", "dark"):
            self.look(mode)
            self.shot(f"design-settings-{mode}")
        self.look("light")
        self.to_section("controllers")
        self.tap("a")  # among its settings: Pair a controller
        self.tap("a")
        self.assertEqual(la.screen, "pairing")
        self.assertTrue(self.pump(lambda: la.pair_session and la.pair_session["id"] and self.bt.session))
        self.assertEqual(self.backend.views["pairing"]["pads"],
                         [{"label": "Pro Controller", "player": "Player 1", "status": "", "tone": "ok"}])
        self.assertIn("pairing", self.backend.anims, "the spinner turns while it looks")
        looking = self.box(self.item("pairLooking"))
        rows = [self.box(it) for it in self.item("pairRows").childItems() if it.objectName() == "pairRow"]
        self.assertEqual(round(looking[3] - looking[1]), round(rows[0][3] - rows[0][1]),
                         "the looking row is as tall as a pad's")
        for mode in ("light", "dark"):
            self.look(mode)
            self.shot(f"design-pairing-{mode}")
        self.look("light")
        self.tap("b")
        self.assertEqual((la.screen, la.section(), la.pane), ("settings", "controllers", True))
        self.assertTrue(self.pump(lambda: "pairing" not in self.backend.anims))

    # ── Settings ──
    def test_every_section_in_both_modes(self):
        la = self.ready()
        # A second pad, paired but not connected, and one by cable.
        self.bt.paired["1C:A0:B8:00:00:02"] = {"name": "Wireless Controller", "connected": False}
        self.input({"event": "pads", "pads": [self.pro(battery="80%"),
                                              {"key": "usb-045e-028e", "slot": 1, "name": "Xbox 360 Controller",
                                               "battery": None, "has_home": True, "silent": False}]})
        self.open_settings()
        self.both("settings-display")
        self.tap("a")  # in among them: on the TV mode
        self.assertEqual(la.pane_key, ("modes",))
        self.assertTrue([it for it, _ in self.drawn(self.item("setPane")) if it.objectName() == "setChevron"],
                        "A opens a list")
        self.both("settings-display-in", lambda m: (self.on_screen("setPane"), self.readable("setPane")))
        self.tap("down")
        self.assertEqual(la.pane_key, ("screen_off",))
        self.tap("down")
        self.assertEqual(la.pane_key, ("background",))
        self.tap("b")
        self.to_section("sound")
        self.both("settings-sound")
        self.tap("a")
        self.tap("right")
        self.assertTrue(self.pump(lambda: la.sys["sound"]["volume"] == 85))
        self.both("settings-sound-in")
        self.tap("down")
        self.tap("a")  # Mute
        self.assertTrue(self.pump(lambda: la.sys["sound"]["muted"]))
        self.both("settings-sound-muted")
        self.tap("a")
        self.assertTrue(self.pump(lambda: not la.sys["sound"]["muted"]))
        self.tap("b")
        self.to_section("controllers")
        self.assertTrue(self.pump(lambda: len(la.bt_pads) == 2))
        rows = [(r["label"] + (" · " + r["player"] if r["player"] else ""), r["detail"]) for g in la.settings_view()["groups"] for r in g["rows"]]
        self.assertEqual(rows, [("Pair a controller", ""), ("Change player order", ""),
                                ("Pro Controller · Player 1", "Battery 80%"),
                                ("Xbox 360 Controller · Player 2", "Wired"), ("Wireless Controller", "Not connected")])
        self.both("settings-controllers")
        self.tap("a")
        self.tap("down", 2)
        self.both("settings-controllers-in", lambda m: (self.on_screen("setPane"), self.readable("setPane")))
        self.tap("b")
        self.to_section("storage")
        self.both("settings-storage", lambda m: self.on_screen("setPane"))
        self.tap("a")
        self.assertEqual((la.pane, la.pane_key), (True, ("manage_games",)))
        self.tap("b")
        self.to_section("about")
        self.assertTrue(self.pump(lambda: la.sys_info))
        self.both("settings-about", lambda m: self.on_screen("setPane"))
        self.tap("a")
        self.tap("down")
        self.tap("a")
        visible = {r["label"]: r["detail"] for r in la.settings_view()["groups"][0]["rows"]}
        self.assertIn("labwc", visible)
        facts = {r["label"]: r["detail"] for r in la.technical_rows()}
        self.assertEqual((facts["labwc"], facts["Throttled"]), ("0.8.4", "No"))
        self.both("settings-technical", lambda m: self.on_screen("setPane"))
        self.tap("b")
        self.to_section("system")
        self.tap("a")
        self.both("settings-system-in")
        self.tap("b")
        self.tap("b")
        self.assertEqual((la.screen, la.bar), ("settings", "gear"), "back on the tab")

    def test_the_picker_with_a_long_list_of_modes(self):
        """A TV with 39 modes: the picker shows seven at a time, scrolled
        to the focus, and how far it has gone at the title's right;
        Appearance stays in reach under the one TV mode row."""
        la = self.ready(tv="samsung-4k30")
        self.assertGreater(len(la.output()["modes"]), 30)
        self.open_settings()
        self.assertEqual([r["label"] for r in la.settings_view()["groups"][0]["rows"]],
                         ["TV mode", "Screen off after", "Appearance", "Background"])
        self.on_screen("setPane")
        self.tap("a")
        self.tap("a")  # the picker
        self.assertTrue(self.item("picker").isVisible())

        def has_enlarged_row(name):
            self.draw()
            for item, _ in self.drawn(self.item(name)):
                row = item.parentItem()
                if row.property("focused") is True:
                    left, _, right, _ = self.box(row)
                    if right - left > row.width() + 1:
                        return True
            return False

        self.assertFalse(has_enlarged_row("setPane"))
        self.assertTrue(has_enlarged_row("picker"))
        v = self.backend.views["picker"]
        self.assertEqual((len(v["rows"]), v["more"]), (7, f"1–7 of {len(la.output()['modes'])}"))
        self.both("settings-display-picker", lambda m: (self.inside("picker"), self.readable("picker")))
        self.tap("down", 9)
        v = self.backend.views["picker"]
        self.assertEqual([r["focused"] for r in v["rows"]], [False] * 6 + [True])
        self.assertTrue(v["more"].startswith("4–10 of"))
        self.both("settings-display-picker-scrolled", lambda m: self.readable("picker"))
        self.tap("b")
        self.assertFalse(self.item("picker").isVisible())
        self.assertTrue(has_enlarged_row("setPane"))
        self.assertEqual((la.screen, la.pane_key), ("settings", ("modes",)))

    def test_a_display_mode_tried_kept_and_undone(self):
        la = self.ready()
        self.open_settings()
        self.tap("a")
        self.tap("a")  # the picker, on Automatic
        self.tap("down")  # 1920 × 1080 at 50 Hz
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.backend.views["dialog"].get("kind") == "keep"))
        self.assertTrue(self.backend.views["dialog"]["body"].startswith("1920 × 1080 at 50 Hz. If you don't answer"))
        self.assertEqual(self.backend.views["dialog"]["focus"], "yes")
        self.both("dialog-keep-mode")
        self.tap("b")  # Go back
        self.assertTrue(self.pump(lambda: la.output()["mode"]["id"] == "1920x1080@60000"
                                  and not la.sys["display"]["trial"]))
        self.tap("a")
        self.tap("down", 2)
        self.tap("a")  # 1280 × 720, kept
        self.assertTrue(self.pump(lambda: self.backend.views["dialog"].get("kind") == "keep"))
        time.sleep(console.KEEP_AFTER_S)
        self.tap("a")
        self.assertTrue(self.pump(lambda: (la.output()["override"] or {}).get("id") == "1280x720@60000"))
        rows = [(r["label"], r["detail"]) for r in la.settings_view()["groups"][0]["rows"]]
        self.assertEqual(rows[0], ("TV mode", "1280 × 720 at 60 Hz"), "the row says the mode in use")
        self.shot("settings-display-yours")
        self.tap("a")  # the picker, on it, ticked
        self.assertEqual([r["label"] for r in self.backend.views["picker"]["rows"] if r["check"]],
                         ["1280 × 720 at 60 Hz"])
        self.tap("up", 2)
        self.tap("a")  # Automatic again
        self.assertTrue(self.pump(lambda: la.output()["override"] is None))
        self.assertEqual(self.backend.views["dialog"], {}, "automatic needs no keeping")

    def test_player_order_in_both_modes(self):
        """Settings > Controllers > Change player order,
        with two pads: A on the second makes it player 1."""
        la = self.ready()
        xbox = {"key": "usb-045e-028e", "slot": 1, "name": "Xbox 360 Controller", "battery": None,
                "has_home": True, "silent": False, "layout": "xbox"}
        self.input({"event": "pads", "pads": [self.pro(), xbox]})
        self.open_settings()
        self.to_section("controllers")
        self.tap("a")
        self.tap("down")
        self.tap("a")
        self.assertEqual(la.screen, "order")
        self.assertFalse(self.item("orderDone").isVisible(), "no Done until a pad has pressed")
        self.both("order", lambda m: (self.on_screen("orderPage"), self.readable("orderPage"),
                                      self.fits_under_the_bar("orderPage")))
        self.input({"event": "press", "action": "confirm", "slot": 1, "key": xbox["key"], "repeat": False})
        self.assertEqual([(r["label"], r["player"], r["status"]) for r in self.backend.views["order"]["pads"]],
                         [("Xbox 360 Controller", "Player 1", ""), ("Pro Controller", "Player 2", "Press A")])
        self.both("order-one-pressed", lambda m: self.readable("orderPage"))
        self.assertTrue(self.item("orderDone").isVisible(), "early Start Done appears once 1 pad confirms")
        self.assertFalse(self.item("orderDone").property("focused"))
        self.input({"event": "press", "action": "confirm", "slot": 0, "key": PRO.lower(), "repeat": False})
        self.assertTrue(self.item("orderDone").isVisible(), "every pad has pressed: Done")
        self.assertTrue(self.item("orderDone").property("focused"))
        self.both("order-done", lambda m: self.readable("orderPage"))
        self.tap("b")
        self.assertEqual((la.screen, la.pane_key), ("settings", ("order",)))

    def test_without_couchmix_system(self):
        la = self.ready(system=False)
        la.open_settings()
        self.both("settings-no-system")
        self.tap("a")
        self.assertEqual(la.pane_key, ("screen_off",))
        self.to_section("sound")
        self.both("settings-sound-no-system")

    # ── the dialogs ──
    def test_every_dialog_in_both_modes(self):
        la = self.ready()
        # Forget, from Controllers.
        self.open_settings()
        self.to_section("controllers")
        self.tap("a")
        self.tap("down", 2)
        self.tap("a")  # Test, Disconnect and Forget
        self.tap("down", 2)
        self.tap("a")
        self.assertEqual(self.backend.views["dialog"]["title"], "Forget Pro Controller?")
        self.assertEqual(self.backend.views["dialog"]["focus"], "no")
        self.both("dialog-forget", lambda m: (self.inside("dialogBox"), self.balanced("dialogBody", 928),
                                              self.left_of("dialogYes", "dialogNo")))
        self.tap("b")
        self.assertEqual(self.bt.sent("forget"), [])
        # Restart, from Power: on Cancel.
        self.to_section("system")
        self.tap("a")
        self.tap("down", la.setting_acts().index(("power", "reboot")))
        self.tap("a")
        self.assertEqual(self.backend.views["dialog"]["focus"], "no")
        self.both("dialog-restart", lambda m: self.balanced("dialogBody", 928))
        self.tap("left")
        self.assertEqual(self.backend.views["dialog"]["focus"], "yes")
        self.shot("dialog-restart-yes-light")
        self.tap("b")
        self.tap("b")
        self.tap("b")
        self.tap("b")  # from the gear to the row
        self.assertEqual((la.screen, la.bar), ("home", None))
        # A controller asking BlueZ.
        self.bt.prompt(PRO, "Pro Controller", "authorize_service")
        self.assertTrue(self.pump(lambda: self.backend.views["dialog"].get("kind") == "prompt"))
        self.assertEqual(self.backend.views["dialog"]["focus"], "yes")
        self.both("dialog-prompt")
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.bt.sent("answer")))
        # Uninstall, from Game info: on Cancel.
        self.tap("start")
        self.assertEqual(self.backend.views["page"]["actions"][2], "Uninstall")
        self.tap("down")
        self.tap("a")
        self.assertEqual((self.backend.views["dialog"]["title"], self.backend.views["dialog"]["focus"]),
                         ("Uninstall Breakout?", "no"))
        self.both("dialog-delete", lambda m: (self.inside("dialogBox"), self.balanced("dialogBody", 928)))
        self.tap("b")
        self.tap("b")  # back to Home
        # Another game while one is suspended.
        self.tap("right")
        self.tap("a")  # Planetoid starts
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        self.tap("right")
        self.tap("a")  # Breakout
        self.assertEqual(self.backend.views["dialog"]["title"], "Close Planetoid and start Breakout?")
        self.assertEqual(self.backend.views["dialog"]["focus"], "yes", "on the action")
        self.both("dialog-switch", lambda m: (self.inside("dialogBox"), self.balanced("dialogBody", 928)))
        self.tap("b")
        self.fake_quit()

    def readable(self, name):
        """Every word on a panel's rows in item name (Settings' setting
        rows, the pairing screen's pads) holds 4.5:1 against the row's
        fill, including the tint when it has focus."""
        from couchmix_launcher import theme
        t = self.backend.views["theme"]
        seen = []

        def walk(it, fill):
            if it.objectName() in ("setRow", "pickerRow"):
                fill = it.property("fill").name() if it.property("focused") else t["raised"]
            elif it.objectName() in ("pairRow", "pairLooking", "orderRow", "picker", "testPad"):
                fill = t["raised"]
            elif it.objectName() == "testKey":  # the test screen's buttons: lit while held
                fill = it.property("faceColor").name()
            if not it.isVisible():
                return
            if fill and it.inherits("QQuickText") and it.property("text"):
                c = it.property("color").name()
                seen.append(it.property("text"))
                self.assertGreaterEqual(theme.contrast(c, fill), 4.5, f"{it.property('text')!r}: {c} on {fill}")
            for child in it.childItems():
                walk(child, fill)
        walk(self.item(name), None)
        self.assertTrue(seen, f"no rows in {name}")

    def balanced(self, name, most):
        """item name, a wrapping text at most px wide, takes as few lines
        as it must, and they're even: none is left with a word or two."""
        import math
        from PySide6.QtGui import QFontMetricsF
        it = self.item(name)
        text = it.property("text")
        fm = QFontMetricsF(it.property("font"))
        total = fm.horizontalAdvance(text)
        lines = max(1, math.ceil(total / most))
        self.assertEqual(it.property("lineCount"), lines, text)
        if lines > 1:
            longest = max(fm.horizontalAdvance(w + " ") for w in text.split(" "))
            self.assertLessEqual(it.width(), total / lines + longest + 3, f"{text}: not balanced")

    def fits_under_the_bar(self, name):
        """item name is on the window, below the top bar."""
        self.on_screen(name)
        bar = self.box(self.item("topBar"))
        for it, (left, top, right, bottom) in self.drawn(self.item(name)):
            self.assertGreaterEqual(top, bar[3], f"{it.objectName() or type(it).__name__} is up in the top bar")

    def left_of(self, a, b):
        """The action at the left, Cancel at the right."""
        self.assertLess(self.box(self.item(a))[2], self.box(self.item(b))[0])

    def inside(self, name):
        """What item name draws is inside it: no text spills out."""
        outer = self.box(self.item(name))
        for it, (left, top, right, bottom) in self.drawn(self.item(name)):
            where = f"{it.objectName() or type(it).__name__} at {(left, top, right, bottom)}"
            self.assertTrue(left >= outer[0] - 1 and right <= outer[2] + 1 and top >= outer[1] - 1
                            and bottom <= outer[3] + 1, f"{where} is outside {name} at {outer}")

    def fake_quit(self):
        import json
        import socket
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(self.sock)
        s.sendall((json.dumps({"cmd": "quit"}) + "\n").encode())
        s.recv(65536)
        s.close()

    # ── the power menu ──
    def test_the_power_menu_and_the_screen_while_it_goes(self):
        la = self.ready()
        self.backend.wrap(la.power_pressed)()
        self.assertTrue(self.item("powerMenu").isVisible())
        self.assertEqual(self.backend.views["powerScreen"]["focus"], 2, "on Cancel")
        self.both("power-menu", lambda m: self.inside("powerMenu"))
        self.tap("up")
        self.tap("a")
        self.assertEqual(self.backend.views["dialog"]["title"], "Shut down the console?")
        self.both("dialog-shutdown")
        self.tap("b")
        self.backend.wrap(la.on_system)({"event": "system", "display": {}, "sound": {},
                                         "power": {"action": "reboot", "state": "quitting"}})
        self.assertTrue(self.item("powerGoing").isVisible())
        self.both("power-restarting")

    # ── the pairing screen ──
    def test_pairing_as_pads_come(self):
        """Opened with no controller, after the grace; a pad pairing, one
        that didn't, and Bluetooth gone, in both modes."""
        la = self.ready()
        self.input({"event": "pads", "pads": []})
        self.assertTrue(self.pump(lambda: la.screen == "pairing", timeout=6))
        self.assertTrue(self.pump(lambda: self.bt.session))
        self.both("pairing-no-controller")
        self.backend.wrap(self.bt.advertise)("1C:A0:B8:00:00:02", "Wireless Controller")
        self.assertTrue(self.pump(lambda: any(r["status"] == "Pairing..." for r in
                                              self.backend.views["pairing"]["pads"])))
        self.both("pairing-pairing")
        self.input({"event": "pads", "pads": [self.pro(), {"key": "1c:a0:b8:00:00:02", "slot": 1,
                                                           "name": "Wireless Controller", "layout": "playstation"}]})
        self.backend.wrap(la.on_bt)({"event": "failed", "session": la.pair_session["id"],
                                     "address": "98:B6:E9:00:00:03", "name": "8BitDo", "reason": "pair_failed"})
        self.input({"event": "pads", "pads": [self.pro(), {"key": "1c:a0:b8:00:00:02", "slot": 1,
                                                           "name": "Wireless Controller", "silent": True}]})
        self.assertTrue(self.pump(lambda: len(self.backend.views["pairing"]["pads"]) == 3))
        self.both("pairing-three", lambda m: (self.on_screen("pairPage"), self.readable("pairPage")))
        many = [self.pro()] + [{"key": f"p{i}", "slot": i, "name": f"Controller {i + 1}"} for i in range(1, 5)]
        self.input({"event": "pads", "pads": many})
        self.assertTrue(self.pump(lambda: len(self.backend.views["pairing"]["pads"]) == 5))
        self.both("pairing-five", lambda m: (self.fits_under_the_bar("pairPage"), self.on_screen("pairPage")))
        os.remove(self.bt.path)  # gone, and not coming back
        self.bt.close()
        self.assertTrue(self.pump(lambda: self.backend.views["pairing"]["tone"] == "bad", timeout=5))
        self.assertIn("Bluetooth isn't running", self.backend.views["pairing"]["status"])
        self.both("pairing-no-bluetooth")
        self.tap("a")  # Done
        self.assertEqual(la.screen, "home")

    # ── toasts and the starting screen ──
    def test_toasts(self):
        la = self.ready()
        self.backend.wrap(la.say)("Pro Controller (player 1) connected.")
        self.assertTrue(self.pump(lambda: self.backend.views.get("toast")))
        self.pump(timeout=0.4)
        box = self.box(self.item("toastText").parentItem())
        self.assertLess(abs((box[0] + box[2]) / 2 - 960), 2, "centred")
        self.assertLess(box[2], self.box(self.item("clock"))[0], "clear of the time")
        self.both("toast", toasts=True)
        self.backend.wrap(la.next_toast)()
        self.backend.wrap(la.say)("Dry run, so no restart: power_dry_run is set, so nothing happened at all, "
                                  "which is how the sim and the tests run the console's power button.", True)
        self.assertTrue(self.pump(lambda: self.backend.views.get("toastQuiet")))
        self.pump(timeout=0.4)
        long_toast = self.box(self.item("toastText").parentItem())
        self.assertFalse(self.item("pageTabs").isVisible())
        self.assertGreater(long_toast[0], self.box(self.item("wordmark"))[2])
        self.assertLess(long_toast[2], self.box(self.item("clock"))[0])
        self.both("toast-quiet-long", toasts=True)
        # Two lines at most, so it never reaches a screen's title at 160
        # px.
        self.assertEqual(self.item("toastText").property("lineCount"), 2)
        self.assertLessEqual(self.box(self.item("toastText").parentItem())[3], 160)
        # A game blocked for failing: one line, and balanced when two.
        self.backend.wrap(la.next_toast)()
        self.backend.wrap(la.on_sup)({"event": "rejected", "game": la.games[0]["id"], "reason": "repeated_failures"})
        self.assertTrue(self.pump(lambda: "keeps failing" in (self.backend.views.get("toast") or "")))
        self.pump(timeout=0.4)
        self.assertEqual(self.item("toastText").property("lineCount"), 1)
        self.both("toast-blocked", toasts=True)
        self.backend.wrap(la.next_toast)()
        self.backend.wrap(la.say)("Pathfinder's save data didn't match the game, so it was set aside and the "
                                  "game started fresh.")
        self.assertTrue(self.pump(lambda: "set aside" in (self.backend.views.get("toast") or "")))
        self.pump(timeout=0.4)
        self.balanced("toastText", 976)
        self.both("toast-two-lines", toasts=True)

    def test_the_starting_screen(self):
        la = self.ready(launch_seconds=3.0)
        self.tap("a")  # Breakout, slow to start
        self.assertTrue(self.pump(lambda: self.backend.look_ == "launching", timeout=4))
        self.assertEqual(self.item("launchTitle").property("text"), "Starting Breakout...")
        self.assertTrue(self.item("launchCover").isVisible())
        def check_launch(mode):
            background = self.item("pageBackground")
            self.assertTrue(background.isVisible())
            self.assertEqual(background.property("color").name().upper(), la.theme_view()["ground"])
        self.both("starting", check_launch)
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_, timeout=6))
        self.fake_quit()

    # ── a slow launch, the test screen, the screen going off ──
    def test_cancel_on_the_starting_screen(self):
        """B on the starting screen: the launch stops, and home is back,
        on the same tile."""
        la = self.ready(launch_seconds=6.0)
        self.tap("right")
        self.tap("a")  # the second game, slow to start
        self.assertTrue(self.pump(lambda: self.backend.look_ == "launching", timeout=4))
        self.tap("b")
        self.assertTrue(self.pump(lambda: la.state == "idle" and self.backend.look_ == "content", timeout=3))
        self.assertEqual((la.screen, la.row_index(), la.toast_queue, la.toast), ("home", 1, [], None))
        self.assertEqual(self.logged("launch_cancel")[-1]["state"], "launching")
        self.assertFalse(self.fake.running)
        self.shot("cancelled-home")

    def test_appearance_follows_clock_and_picker(self):
        la = self.ready()
        self.open_settings()
        background = self.item("pageBackground")
        for hour, light in [(0, False), (5, True), (18, True), (19, False)]:
            self.backend.setLocalHour(hour)
            self.assertEqual(self.backend.views["theme"]["light"], light)
            self.assertEqual(background.property("color").name(), "#f4f5f7" if light else "#101527")
            self.assertIn("emerald" if light else "lilac", self.item("wordmark").property("source").toString())
        self.tap("a")
        self.tap("down", 2)
        self.tap("a")
        picker = la.picker_view()
        self.assertEqual(picker["title"], "Appearance")
        self.assertEqual([r["label"] for r in picker["rows"]], ["Automatic", "Soft white", "Midnight"])
        self.tap("down")
        self.tap("a")
        self.backend.setLocalHour(23)
        self.assertTrue(self.backend.views["theme"]["light"])
        self.tap("b", 3)
        self.assertEqual(la.screen, "home")
        for action in ("right", "down"):
            self.tap(action)
            self.assertTrue(background.isVisible())
            self.assertEqual(background.property("color").name(), "#f4f5f7")

    def test_screen_off_after(self):
        la = self.ready()
        self.open_settings()
        self.tap("a")
        self.tap("down")  # past the TV mode
        self.assertEqual(la.pane_key, ("screen_off",))
        self.both("settings-display-screen-off", lambda m: (self.on_screen("setPane"),
                                                            self.readable("setPane")))
        self.tap("a")
        v = self.backend.views["picker"]
        self.assertEqual((v["title"], [r["label"] for r in v["rows"] if r["check"]]),
                         ("Screen off after", ["5 minutes"]))
        self.both("settings-screen-off-picker", lambda m: (self.inside("picker"), self.readable("picker")))
        self.tap("down")
        self.tap("a")  # 15 minutes
        self.assertTrue(self.pump(lambda: la.screen_setting() == 900))
        row = next(r for r in la.settings_view()["groups"][0]["rows"] if r["focused"])
        self.assertEqual((row["label"], row["detail"]), ("Screen off after", "15 minutes"))
        self.assertEqual(la.sleep_times(), (300, 900))

    def test_a_pads_test_and_forget(self):
        """A on a connected pad's row offers Test beside Forget; the test
        screen shows what's held, the sticks and the triggers."""
        la = self.ready()
        self.open_settings()
        self.to_section("controllers")
        self.tap("a")
        self.tap("down", 2)  # the Pro Controller
        self.tap("a")
        v = self.backend.views["picker"]
        self.assertEqual((v["title"], [r["label"] for r in v["rows"]]), ("Pro Controller", ["Test", "Disconnect", "Forget"]))
        self.both("settings-pad-menu", lambda m: (self.inside("picker"), self.readable("picker")))
        self.tap("a")
        self.assertEqual(la.screen, "padtest")
        self.assertFalse(self.item("testHold").isVisible())
        self.both("padtest", lambda m: (self.on_screen("testPage"), self.readable("testPage"),
                                        self.fits_under_the_bar("testPage")))
        model = self.item("controllerModel")

        def pull(left, right, buttons=()):
            self.input({"event": "pad_state", "key": PRO.lower(), "buttons": list(buttons),
                        "axes": {"lt": left, "rt": right}})

        pull(0, 0, ["lb", "rb"])
        self.assertFalse(model.property("rearView"))
        for left, right in [(16000, 0), (16000, 32767), (0, 32767)]:
            pull(left, right)
            self.assertTrue(self.pump(lambda: model.property("pitch") == 54))
        pull(0, 1200)  # Hysteresis keeps slight changes near release steady.
        self.assertTrue(model.property("rearView"))
        pull(0, 0)
        self.assertTrue(self.pump(lambda: model.property("pitch") == 0))
        self.input({"event": "pad_state", "key": PRO.lower(), "buttons": ["b", "lb", "up", "ls"],
                    "axes": {"lx": -24000, "ly": -20000, "rx": 30000, "ry": 0, "lt": 16000, "rt": 32767}})
        self.assertEqual(self.backend.views["padtest"]["held"], ["b", "lb", "ls", "up"])
        self.both("padtest-held", lambda m: self.readable("testPage"))
        self.tap("home")  # shown, not acted on
        self.tap("start")
        self.assertEqual(la.screen, "padtest")
        # Its own B (the Pro Controller's bottom button): a tap only shows;
        # held 2 s, it leaves, the ring round the hint filling meanwhile.
        self.input({"event": "press", "action": "back", "slot": 0, "key": PRO.lower(), "repeat": False})
        self.input({"event": "pad_state", "key": PRO.lower(), "buttons": ["a"],
                    "axes": {"lx": 0, "ly": 0, "rx": 0, "ry": 0, "lt": 0, "rt": 0}})
        self.assertEqual(la.screen, "padtest")
        self.pump(timeout=1.0)
        self.assertGreater(self.item("testHoldRing").property("progress"), 0.3)
        self.both("padtest-holding-b")
        self.assertTrue(self.pump(lambda: la.screen == "settings", timeout=2.5))
        self.assertEqual((la.screen, la.pane_key), ("settings", ("padmenu", PRO, PRO.lower())))
        self.assertEqual(self.logged("test_close")[-1]["why"], "held")

    def test_dim_then_off_then_awake(self):
        """Dimmed, the window freezes on the veil's last frame and draws
        nothing more; off, black; any press wakes it and does nothing else."""
        la = self.ready()
        self.no_toasts()
        for mode in ("dark", "light"):  # the appearance first: nothing changes on screen while it's dim
            self.look(mode)
            self.backend.wrap(la.go_dark)("dim", 300)
            self.assertTrue(self.pump(lambda: self.backend.frozen_, timeout=3))
            self.assertEqual(self.logged("frozen")[-1]["why"], "sleep")
            self.assertNotIn("focusPulse", self.backend.anims)
            self.assertNotIn("sleep", self.backend.anims)
            self.assertEqual(self.item("veil").opacity(), 0.7)
            self.shot(f"dim-{mode}")
            if mode == "dark":
                self.tap("left")  # wakes it, and does nothing else
                self.assertTrue(self.pump(lambda: not self.backend.frozen_))
        swaps = self.backend.frames.count
        self.backend.wrap(la.say)("Breakout is ready to play.")
        self.pump(timeout=0.5)
        self.assertEqual(self.backend.frames.count, swaps, "no frame while it's dim")
        self.assertEqual(self.logged("hidden_frame"), [])
        # A held update pending in Qt when the test grabs a screenshot must
        # not leak through QSGSoftwareRenderLoop::grab() as a hidden_frame.
        self.view.update()
        self.draw()
        self.assertEqual(self.backend.frames.count, swaps)
        self.assertEqual(self.logged("hidden_frame"), [])
        self.backend.wrap(la.go_dark)("off", 900)
        self.assertTrue(self.pump(lambda: self.backend.frozen_ and la.dark_sent, timeout=3))
        self.assertEqual(self.item("veil").opacity(), 1.0)
        self.assertNotIn("sleep", self.backend.anims)
        # The clock stood still while it slept: as if minutes went by, it
        # says the time it froze at. Awake, it's right in the first frame.
        clock = self.item("clock")
        clock.setProperty("text", "0:00 AM")
        before = time.strftime("%-I:%M %p")
        self.tap("right")
        self.assertTrue(self.pump(lambda: not self.backend.frozen_))
        self.assertEqual((la.sleep, la.row_index()), ("awake", 0))
        self.assertIn(clock.property("text"), (before, time.strftime("%-I:%M %p")), "the clock caught up")
        self.assertTrue(self.pump(lambda: self.backend.views.get("toast") == "Breakout is ready to play."))
        self.assertEqual(self.logged("hidden_frame"), [])


if __name__ == "__main__":
    unittest.main()
