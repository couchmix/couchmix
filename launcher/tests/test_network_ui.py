#!/usr/bin/env python3
"""The network screens in the launcher, headless (as test_system_ui):
Settings > Network, the password keyboard, joining (Connected, and a wrong
password going back), forgetting the network in use, Ethernet above
Wi-Fi, and the first-time setup's four steps, in light and dark.

Against the fake library supervisor's design seed, couchmix-bt's fake, and
the real couchmix-system with the sim's pretend nmcli
(system/sim/fake_nmcli.py) in place of NetworkManager. Needs PySide6: in
the launcher test image (console/sim/Dockerfile.launcher), from the repo root,

  docker run --rm -v "$PWD":/repo:ro -w /repo/launcher couchmix-sim-launcher python3 -m unittest -v tests.test_network_ui

With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import copy
import os
import sys
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from keyboard_driver import plan_password

from driver import Driver, CONSOLE, qt  # noqa: E402

sys.path.insert(0, os.path.join(CONSOLE, "tests"))
sys.path.insert(0, os.path.join(os.path.dirname(CONSOLE), "system", "sim"))

if qt:
    from couchmix_launcher import netsetup, osk, theme
    from test_settings_ui import System
    from test_system_ui import design_tv
    import fake_iw
    import fake_nmcli

PRO = "E4:17:D8:00:00:01"


class NetSystem(System if qt else object):
    """couchmix-system in a thread, as test_settings_ui's, with NetworkManager
    the pretend nmcli's world, and the setup's marker in tmp. With radio
    (the Wi-Fi country), iw and the country's root helper
    are fake_iw's, over a cmdline.txt in tmp with no country, and the
    countries tzdata's (the launcher test image has it)."""

    def __init__(self, tmp, sup_sock, world, setup=False, radio=None, outs=None, **more):
        self.nm = fake_nmcli.Fake(world)
        self.marker = os.path.join(tmp, "first-setup")
        if setup:
            open(self.marker, "w").close()
        self.boot = os.path.join(tmp, "cmdline.txt")
        with open(self.boot, "w") as f:
            f.write("console=tty1 root=PARTUUID=8b185d7a-02 rootwait quiet\n")
        self.radio = fake_iw.Fake(self.boot, radio) if radio is not None else None
        if self.radio:
            self.radio.hold = threading.Event()  # finding, until the test lets it go on
        super().__init__(tmp, sup_sock, outs=outs if outs is not None else design_tv(), nmcli="nmcli",
                         setup_marker=self.marker, boot_cmdline=self.boot,
                         regdb=os.path.join(tmp, "no-regdb"), **more)
        self.svc.network.scan_wait = 0  # the pretend radio's scan is done at once

    def go_on(self):
        """The country's finding goes on, its scans done at once."""
        self.svc.country.scan_wait = 0
        self.radio.hold.set()

    def close(self):
        if self.radio:
            self.radio.hold.set()  # its thread, let go, ends with the service
        super().close()

    def run(self, args, **kw):
        if self.radio and (os.path.basename(args[0]) == "iw" or (args[0] == "systemctl" and "start" in args)):
            return self.radio.run(args)
        if args[0] == "nmcli":
            return self.nm.run(args)
        return System.run(args, **kw)


@unittest.skipIf(qt is None, "needs PySide6")
class Network(Driver, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="network-")
        self.sock = os.path.join(self.tmp, "sup.sock")

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])

    def world(self, **changes):
        w = copy.deepcopy(fake_nmcli.WORLD)
        w.update(join_s=0.4, **changes)
        return w

    def ready(self, world=None, setup=False, pads=True, radio=None, outs=None):
        import fake_bt
        import fake_library_supervisor as fls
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
        self.netsys = NetSystem(self.tmp, self.sock, world or self.world(), setup, radio, outs=outs)
        self.addCleanup(self.netsys.close)
        la = self.launcher(bt_socket=self.bt.path, system_socket=self.netsys.path)
        if pads:
            self.input({"event": "pads", "pads": [{"key": PRO.lower(), "slot": 0, "name": "Pro Controller",
                                                   "battery": None, "has_home": True, "silent": False,
                                                   "layout": "nintendo"}]})
        self.assertTrue(self.pump(lambda: la.has_library and la.look() == "content" and la.output()
                                  and (la.net or {}).get("available"), timeout=10))
        self.backend.wrap(self.no_toasts)()
        return la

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


    def readable(self, name, fill_of=None):
        """Every word in item name holds 4.5:1 against what's under it."""
        t = self.backend.views["theme"]
        seen = []

        def walk(it, fill):
            if fill_of:
                fill = fill_of(it, fill)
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

    def panel_fill(self, it, fill):
        t = self.backend.views["theme"]
        n = it.objectName()
        if n == "setHintKey":
            return it.property("color").name()
        if n in ("setRow", "setupWifiRow", "setupTvButton", "joinButton"):
            return it.property("fill").name() if it.property("focused") else t["raised"]
        if n == "joinRow":
            return t["raised"]
        return fill

    def to_network(self):
        la = self.la
        self.tap("up")
        self.tap("right", 5)
        self.tap("a")
        self.assertEqual(la.screen, "settings")
        self.tap("down", [s for s, _ in la.sections()].index("network"))
        self.assertEqual(la.section(), "network")
        self.assertTrue(self.pump(lambda: la.net.get("scanned")))
        return la

    def on_row(self, label):
        la = self.la
        for _ in range(12):
            if next((r["label"] for g in la.settings_view()["groups"] for r in g["rows"] if r["focused"]),
                    None) == label:
                return
            self.tap("down")
        self.fail(f"no row {label}")

    # ── Settings > Network ──
    def test_the_network_screen(self):
        la = self.ready()
        self.to_network()
        g = {x["label"]: x for x in la.settings_view()["groups"]}
        self.assertEqual(list(g), ["Wi-Fi", "Nearby networks"])
        self.assertEqual((g["Wi-Fi"]["rows"][0]["label"], g["Wi-Fi"]["rows"][0]["detail"]),
                         ("Couchmix Home", "Connected"))
        self.assertEqual([r["label"] for r in g["Nearby networks"]["rows"]],
                         ["Upstairs", "Neighbours 5G", "Cafe Guest", "Printer-7F3A", "Garage"])
        locks = [it for it, _ in self.drawn(self.item("setPane")) if it.objectName() == "setRowLock"]
        self.assertEqual(len(locks), 5, "a lock on each secured network")
        self.both("settings-network", lambda m: (self.on_screen("setPane"),
                                                 self.readable("setPane", self.panel_fill)))
        self.tap("a")
        self.both("settings-network-in", lambda m: self.readable("setPane", self.panel_fill))
        # Ethernet, plugged in: above Wi-Fi.
        self.netsys.nm.w["devices"][1]["plugged"] = True
        self.netsys.nm.w["active"]["eth0"] = fake_nmcli.ETH_UUID
        self.netsys.svc.network.refresh("monitor")
        self.assertTrue(self.pump(lambda: la.net.get("ethernet")))
        self.assertEqual([x["label"] for x in la.settings_view()["groups"]], ["Ethernet", "Wi-Fi", "Nearby networks"])
        self.both("settings-network-ethernet", lambda m: self.on_screen("setPane"))

    def test_joining_with_a_password_then_a_wrong_one(self):
        la = self.ready()
        self.to_network()
        self.tap("a")
        self.on_row("Upstairs")
        self.tap("a")
        self.assertEqual(la.screen, "wifipass")
        self.both("wifi-password", lambda m: self.on_screen("passKeys"))
        for a in plan_password("up the stairs")[:-1]:
            self.tap(a)
        self.assertEqual(self.backend.views["wifipass"]["text"], "•" * 12 + "s")
        self.assertTrue(self.pump(lambda: self.backend.views["wifipass"]["text"] == "•" * 13, timeout=4))
        self.both("wifi-password-typed", lambda m: self.on_screen("passKeys"))
        la.wifi["kb"].hidden = False
        self.backend.refresh()
        self.both("wifi-password-shown")
        self.tap("start")
        self.assertEqual(la.screen, "wifijoin")
        self.both("wifi-joining", lambda m: (self.on_screen("joinPage"), self.readable("joinPage", self.panel_fill)))
        self.assertTrue(self.pump(lambda: self.backend.views["wifijoin"].get("done"), timeout=10))
        self.assertEqual(self.backend.views["wifijoin"]["title"], "Connected to Upstairs")
        self.both("wifi-joined", lambda m: self.readable("joinPage", self.panel_fill))
        self.tap("a")
        self.assertEqual((la.screen, la.net["wifi"]["ssid"]), ("settings", "Upstairs"))
        # Back to Couchmix Home with a wrong password: it goes back to Upstairs.
        self.on_row("Couchmix Home")
        self.tap("a")
        self.tap("down")  # Forget is second; Join first
        self.tap("up")
        self.tap("a")  # Join: saved, so straight away
        self.assertTrue(self.pump(lambda: self.backend.views["wifijoin"].get("done"), timeout=10))
        self.tap("a")
        self.on_row("Neighbours 5G")
        self.tap("a")
        self.backend.wrap(la.type_text)("not the password")
        self.tap("start")
        self.assertTrue(self.pump(lambda: self.backend.views["wifijoin"].get("done"), timeout=10))
        v = self.backend.views["wifijoin"]
        self.assertEqual((v["title"], v["line"], v["button"]),
                         ("Couldn't join Neighbours 5G", "That password didn't work. Back on Couchmix Home.",
                          "Try again"))
        self.both("wifi-wrong-password", lambda m: self.readable("joinPage", self.panel_fill))
        self.tap("b")
        self.assertEqual(la.screen, "settings")
        self.netsys.svc.log_f.flush()  # all it logged of the join
        self.assertNotIn("not the password", open(os.path.join(self.tmp, "system.jsonl")).read())

    def test_password_peek_and_auto_mask_in_qml(self):
        from PySide6.QtCore import Qt
        self.addCleanup(setattr, netsetup, "PASSWORD_PEEK_S", netsetup.PASSWORD_PEEK_S)
        netsetup.PASSWORD_PEEK_S = 0.25
        la = self.ready()
        self.to_network()
        self.tap("a")
        self.on_row("Upstairs")
        self.tap("a")
        self.assertEqual(la.screen, "wifipass")
        # Real USB keyboard single key press peeks in QML, second key replaces peek, timer auto-masks.
        self.key(Qt.Key.Key_A, "a")
        self.assertEqual(self.item("passText").property("text"), "a")
        self.key(Qt.Key.Key_B, "b")
        self.assertEqual(self.item("passText").property("text"), "•b")
        self.assertTrue(self.pump(lambda: self.item("passText").property("text") == "••", timeout=2))
        # Paste never reveals in QML.
        self.backend.wrap(la.type_text)("cd", True)
        self.pump(timeout=0.05)
        self.assertEqual(self.item("passText").property("text"), "••••")
        # Single char peeked then Backspace clears immediately without revealing previous char.
        self.key(Qt.Key.Key_E, "e")
        self.assertEqual(self.item("passText").property("text"), "••••e")
        self.key(Qt.Key.Key_Backspace)
        self.assertEqual(self.item("passText").property("text"), "••••")
        # Nothing logged of the password.
        for log in self.launcher_logs:
            log.flush()
        with open(os.path.join(self.tmp, "launcher.jsonl")) as f:
            logged = f.read()
        self.assertNotIn("abcde", logged)

    def test_password_symbols_layer_and_eye_toggle_in_qml(self):
        la = self.ready()
        self.to_network()
        self.tap("a")
        self.on_row("Upstairs")
        self.tap("a")
        self.assertEqual(la.screen, "wifipass")
        # Switch to #+= symbols layer (bottom-left: down 4 -> confirm).
        self.tap("down", 4)
        self.assertEqual(la.wifi["kb"].focused().action, osk.SYMBOLS)
        self.tap("a")
        self.assertTrue(self.backend.views["wifipass"]["symbols"])
        self.both("wifi-password-symbols", lambda m: self.on_screen("passKeys"))
        # Type '!' (row 1, col 0) and toggle back to letters.
        self.tap("up", 3)
        self.tap("a")
        self.assertEqual(la.wifi["kb"].text, "!")
        self.tap("down", 3)
        self.tap("a")  # abc -> back to letters
        self.assertFalse(self.backend.views["wifipass"]["symbols"])
        # Navigate up from top-right Backspace to the eye Show/Hide toggle and press A.
        self.tap("up", 4)  # row 0, col 0 ('1')
        self.tap("left")   # wraps to top-right Backspace (cols 10-11)
        self.tap("up")     # eye Show/Hide toggle beside field
        self.assertTrue(self.backend.views["wifipass"]["showFocused"])
        self.assertEqual(self.item("passShowLabel").property("text"), "Show")
        self.tap("a")
        self.assertFalse(self.backend.views["wifipass"]["hidden"])
        self.assertEqual(self.item("passShowLabel").property("text"), "Hide")
        self.assertEqual(self.item("passText").property("text"), "!")
        self.on_screen("passShow")

    def test_a_slow_way_back(self):
        """After a wrong password the old network's access point refuses
        the console for a while. The
        title says the join failed at once, the line how the way back goes,
        B leaves meanwhile, and a toast says when it's back."""
        from couchmix_system import network as sysnet
        for name, v in (("BACK_SLOW_S", 1.0), ("BACK_LONG_S", 2.5)):
            self.addCleanup(setattr, sysnet, name, getattr(sysnet, name))
            setattr(sysnet, name, v)
        la = self.ready(self.world(refuse_s=6))
        self.to_network()
        self.tap("a")
        self.on_row("Upstairs")
        self.tap("a")
        self.backend.wrap(la.type_text)("not the password")
        self.tap("start")
        self.assertTrue(self.pump(lambda: self.backend.views["wifijoin"].get("title") == "Couldn't join Upstairs",
                                  timeout=10))
        v = self.backend.views["wifijoin"]
        self.assertEqual((v["line"], v["done"]), ("That password didn't work. Going back to Couchmix Home...", False))
        self.both("wifi-going-back", lambda m: (self.on_screen("joinPage"), self.readable("joinPage", self.panel_fill)))
        self.assertTrue(self.pump(lambda: "Still trying" in self.backend.views["wifijoin"].get("line", ""), timeout=10))
        self.both("wifi-still-trying", lambda m: self.readable("joinPage", self.panel_fill))
        self.assertTrue(self.pump(lambda: "restarting the router" in self.backend.views["wifijoin"].get("line", ""),
                                  timeout=10))
        self.both("wifi-way-back-long", lambda m: (self.on_screen("joinPage"),
                                                   self.readable("joinPage", self.panel_fill)))
        self.tap("b")
        self.assertEqual(la.screen, "settings")
        self.assertTrue(self.pump(lambda: "Back on Couchmix Home." in la.toasts_said, timeout=15))
        self.assertEqual(la.net["wifi"]["ssid"], "Couchmix Home")
        self.assertFalse([t for t in la.toasts_said if "didn't come back" in t])

    def test_forgetting_the_network_in_use(self):
        la = self.ready()
        self.to_network()
        self.tap("a")
        self.tap("a")
        self.assertEqual(la.picker_view()["title"], "Couchmix Home")
        self.both("network-menu")
        self.tap("down")
        self.tap("a")
        self.both("dialog-forget-network")
        self.tap("left")
        self.tap("a")
        self.assertEqual(self.backend.views["dialog"]["title"], "Forget the network in use?")
        self.both("dialog-forget-network-in-use")
        self.tap("a")  # Cancel
        self.assertEqual([n["ssid"] for n in la.net["networks"] if n["saved"]], ["Couchmix Home"])

    def test_a_long_network_name_stays_in_its_menu(self):
        """32 characters, the most a network's name has: the network menu's
        title is cut short inside its panel, not run out over Settings."""
        name = "VIRGIN-MEDIA-HUB3-GUEST-WWWWWWWW"
        w = self.world()
        w["aps"][0]["ssid"] = name
        w["profiles"][0]["ssid"] = name
        la = self.ready(w)
        self.to_network()
        self.tap("a")
        self.tap("a")
        self.assertEqual(la.picker_view()["title"], name)
        self.draw()
        title, panel = self.box(self.item("pickerTitle")), self.box(self.item("picker"))
        self.assertLessEqual(title[2], panel[2], f"title {title} past the panel {panel}")
        self.both("network-menu-long", lambda m: self.on_screen("picker"))

    # ── the first-time setup ──
    def test_the_first_time_setup(self):
        la = self.ready(self.world(active={"wlan0": None, "eth0": None}), setup=True)
        self.assertTrue(self.pump(lambda: la.setup and la.screen == "pairing"))
        self.assertEqual(self.item("setupStep").property("text"), "Step 1 of 3")
        self.assertFalse(self.item("gear").isVisible())
        self.assertEqual(self.backend.views["pairing"]["done"], "Next")
        self.both("setup-1-pairing", lambda m: self.on_screen("pairPage"))
        self.tap("a")
        self.assertEqual(la.screen, "setupwifi")
        self.assertEqual(self.item("setupStep").property("text"), "Step 2 of 3")
        self.assertTrue(self.pump(lambda: len(self.backend.views["setupwifi"]["rows"]) > 1))
        rows = self.backend.views["setupwifi"]["rows"]
        self.assertEqual((len(rows), rows[-1]["label"]), (5, "Set up Wi-Fi later"), "later always in view")
        self.both("setup-2-wifi", lambda m: (self.on_screen("setupWifiPage"),
                                             self.readable("setupWifiPage", self.panel_fill)))
        time.sleep(netsetup.SETTLE_S)  # no A taken just as the step opens
        self.tap("a")  # Couchmix Home: saved, joined straight away
        self.assertTrue(self.pump(lambda: self.backend.views["wifijoin"].get("done"), timeout=10))
        self.assertEqual(self.backend.views["wifijoin"]["button"], "Next")
        self.both("setup-2-joined")
        self.tap("a")
        self.assertEqual(la.screen, "profile")
        self.assertEqual(self.item("setupStep").property("text"), "Step 3 of 3")
        self.assertEqual(self.backend.views["pform"]["title"], "Who's playing?")
        self.draw()
        keys = [it.property("text") for it, _ in self.drawn(self.item("profileKeys"))
                if it.inherits("QQuickText")]
        self.assertIn("Done", keys, "Who's playing is the last step, so its Done key says Done")
        self.both("setup-3-profile", lambda m: self.on_screen("profileKeys"))
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "home" and not la.setup))
        self.assertTrue(self.pump(lambda: not os.path.exists(self.netsys.marker)))
        self.assertTrue(self.item("gear").isVisible())

    def test_first_time_setup_with_tv_check(self):
        from couchmix_system.display import Mode, Output
        modes = [Mode(1280, 720, 60000), Mode(1280, 720, 50000)]
        tv720 = [Output("HDMI-A-1", "Sharp", "LC-32", None, True, modes, modes[0], modes[0])]
        la = self.ready(self.world(active={"wlan0": None, "eth0": None}), setup=True, outs=tv720)
        self.assertTrue(self.pump(lambda: la.setup and la.screen == "pairing"))
        self.assertEqual(self.item("setupStep").property("text"), "Step 1 of 4")
        self.tap("a")
        self.assertEqual(la.screen, "setuptv")
        self.assertEqual(self.item("setupStep").property("text"), "Step 2 of 4")
        # Immediate second A is guarded by SETTLE_S.
        self.tap("a")
        self.assertEqual(la.screen, "setuptv")
        self.both("setup-2-tv", lambda m: (self.on_screen("setupTvPage"),
                                           self.readable("setupTvPage", self.panel_fill)))
        self.tap("right")
        self.tap("a")
        self.assertEqual(self.backend.views["picker"]["title"], "TV mode")
        self.both("setup-2-tv-modes")
        self.tap("b")
        self.tap("left")
        self.tap("a")  # Keep -> advances to Wi-Fi
        self.assertTrue(self.pump(lambda: la.screen == "setupwifi"))
        self.assertEqual(self.item("setupStep").property("text"), "Step 3 of 4")

    def test_first_time_setup_post_bench_4k60_offer_and_trial(self):
        from couchmix_system.display import Mode, Output
        modes = [Mode(3840, 2160, 60000), Mode(1920, 1080, 60000), Mode(1280, 720, 60000)]
        tv4k60 = [Output("HDMI-A-1", "LG", "OLED65C4", None, True, modes, modes[0], modes[0])]
        la = self.ready(self.world(), setup=True, outs=tv4k60)
        self.sup_msg({
            "event": "hardware_changed",
            "hardware": {
                "arch": "amd64", "memory_total_mb": 15872, "memory_max_mb": 15360,
                "graphics": {"gles": "3.2", "vulkan": "1.4"},
                "gpu_tier": None, "cpu_tier": None, "bench_needed": True, "software_gpu": False,
                "details": {
                    "vulkan_device": "AMD Radeon 780M Graphics (RADV PHOENIX)",
                    "cpu_model": "AMD Ryzen 7 7840HS w/ Radeon 780M Graphics",
                    "cpu_cores": 16,
                },
            },
        })
        self.assertTrue(self.pump(lambda: la.setup and la.screen == "pairing"))
        self.tap("a")  # Pairing -> Who's playing (TV clean at 1080p60, online over Ethernet)
        self.assertTrue(self.pump(lambda: la.screen == "profile"))
        self.tap("start")  # Save profile -> hwbench
        self.assertTrue(self.pump(lambda: la.screen == "hwbench"))
        done_hw = {
            "arch": "amd64", "memory_total_mb": 15872, "memory_max_mb": 15360,
            "graphics": {"gles": "3.2", "vulkan": "1.4"},
            "gpu_tier": 4, "cpu_tier": 3, "bench_needed": False, "software_gpu": False,
        }
        self.sup_msg({"event": "hardware_changed", "hardware": done_hw})
        self.sup_msg({"event": "hardware_bench", "state": "done", "hardware": done_hw, "gpu_tier": 4, "cpu_tier": 3})
        self.assertTrue(self.pump(lambda: la.screen == "setup4k"))
        self.draw()
        self.assertFalse(self.item("setupStep").isVisible())
        self.assertFalse(self.item("clock").isVisible())
        self.assertFalse(self.item("gear").isVisible())
        self.assertEqual(self.item("setupTvTitle").property("text"), "Use 4K?")
        self.both("setup-4-4k60", lambda m: (self.on_screen("setupTvPage"),
                                             self.readable("setupTvPage", self.panel_fill)))
        # Wait past SETTLE_S and press A on Try 4K to start the real couchmix-system trial.
        time.sleep(0.65)
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.dialog_view().get("kind") == "keep", timeout=5))
        self.assertEqual(self.item("dialogTitle").property("text"), "Keep 4K?")
        self.assertNotIn("Hz", self.item("dialogBody").property("text"))
        self.both("setup-4-4k60-trial", lambda m: self.on_screen("dialogBox"))
        # Wait past KEEP_AFTER_S and confirm Keep -> finishes setup at 4K@60 Hz on Home.
        time.sleep(1.3)
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.screen == "home" and not la.setup, timeout=5))
        self.assertEqual(la.output()["override"]["id"], "3840x2160@60000")
        self.assertTrue(self.pump(lambda: not os.path.exists(self.netsys.marker), timeout=5))

    # ── the Wi-Fi country ──
    def setup_offline(self, aps):
        """The setup on a console from the image: no country, Wi-Fi blocked,
        these access points nearby; on to step 2, where it's finding."""
        la = self.ready(self.world(active={"wlan0": None, "eth0": None}), setup=True,
                        radio={"aps": aps, "blocked": True})
        self.assertTrue(self.pump(lambda: la.setup and la.screen == "pairing"))
        self.assertTrue(self.pump(lambda: la.wcountry.get("state") == "finding"))
        self.tap("a")
        self.assertEqual(la.screen, "setupwifi")
        return la

    def rows(self):
        return [r["label"] for r in self.backend.views["setupwifi"]["rows"]]

    def test_setup_with_an_announced_country(self):
        """The Pi's own scan (all US): "Finding Wi-Fi...", then the networks,
        and the country is on cmdline.txt."""
        la = self.setup_offline(fake_iw.recorded("pi5-scan-dump.txt"))
        v = self.backend.views["setupwifi"]
        self.assertEqual((v["status"], self.rows()), ("Finding Wi-Fi...", ["Set up Wi-Fi later"]))
        self.assertEqual(self.item("setupWifiStatus").property("text"), "Finding Wi-Fi...")
        self.both("setup-2-finding", lambda m: (self.on_screen("setupWifiPage"),
                                                self.readable("setupWifiPage", self.panel_fill)))
        self.netsys.go_on()
        self.assertTrue(self.pump(lambda: la.wcountry.get("state") == "set", timeout=10))
        self.assertEqual((la.wcountry["country"], la.wcountry["how"]), ("US", "announced"))
        self.assertTrue(self.pump(lambda: self.backend.views["setupwifi"].get("title") == "Connect to Wi-Fi"
                                  and len(self.rows()) > 1))
        self.assertEqual(self.rows()[0], "Couchmix Home")
        self.assertFalse(self.item("setupWifiStatus").isVisible())
        with open(self.netsys.boot) as f:
            self.assertIn("cfg80211.ieee80211_regdom=US", f.read())
        self.assertEqual(self.netsys.radio.helper_runs, ["world", "US"])

    def test_setup_with_no_country_announced(self):
        """No access point says: "Choose your country", the United States
        first; Canada chosen, set, and the networks."""
        la = self.setup_offline([fake_iw.ap(1, "Couchmix Home", -50, country=None),
                                 fake_iw.ap(2, "Upstairs", -61, country=None)])
        self.netsys.go_on()
        self.assertTrue(self.pump(lambda: self.backend.views["setupwifi"].get("title") == "Choose your country",
                                  timeout=10))
        v = self.backend.views["setupwifi"]
        self.assertEqual(v["title"], "Choose your country")
        self.assertEqual(self.rows()[0], "United States")
        self.assertEqual(self.rows()[-1], "Set up Wi-Fi later")
        focused = lambda: next(r for r in self.backend.views["setupwifi"]["rows"] if r["focused"])["label"]  # noqa
        self.assertEqual(focused(), "Set up Wi-Fi later", "where it was while finding")
        self.assertEqual(len(self.rows()), 5)
        self.assertRegex(v["more"], r"^1–4 of \d+ countries$")
        self.assertEqual(self.item("setupWifiTitle").property("text"), "Choose your country")
        self.both("setup-2-country", lambda m: (self.on_screen("setupWifiPage"),
                                                self.readable("setupWifiPage", self.panel_fill)))
        # Round to the United States, RB to the Cs, then down to Canada.
        self.tap("down")
        self.assertEqual(focused(), "United States")
        self.tap("rb", 3)
        self.assertTrue(next(r for r in self.backend.views["setupwifi"]["rows"] if r["focused"])["label"]
                        .startswith("C"))
        for _ in range(12):
            if next(r for r in self.backend.views["setupwifi"]["rows"] if r["focused"])["label"] == "Canada":
                break
            self.tap("down")
        self.both("setup-2-country-c")
        time.sleep(netsetup.SETTLE_S)
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.wcountry.get("state") == "set", timeout=10))
        self.assertEqual((la.wcountry["country"], la.wcountry["how"]), ("CA", "picked"))
        self.assertTrue(self.pump(lambda: self.backend.views["setupwifi"].get("title") == "Connect to Wi-Fi"
                                  and len(self.rows()) > 1))
        self.assertEqual(self.backend.views["setupwifi"]["title"], "Connect to Wi-Fi")
        self.assertEqual(self.rows()[-2:], ["Wi-Fi country", "Set up Wi-Fi later"], "picked: it can be chosen again")
        self.both("setup-2-picked")
        with open(self.netsys.boot) as f:
            self.assertIn("cfg80211.ieee80211_regdom=CA", f.read())
        time.sleep(netsetup.SETTLE_S)
        self.tap("a")  # Couchmix Home: saved, joined straight away
        self.assertTrue(self.pump(lambda: self.backend.views["wifijoin"].get("done"), timeout=10))
        self.assertEqual(self.backend.views["wifijoin"]["button"], "Next")


if __name__ == "__main__":
    unittest.main()
