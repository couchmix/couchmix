"""The player picker with Qt and the supervisor."""
import unittest

from test_console_sessions import GAME
from test_library_screens import Base as Screens, qt


@unittest.skipIf(qt is None, "needs PySide6")
class SessionScreens(Screens, unittest.TestCase):
    def test_grid_and_join_over_a_game_with_real_supervisor(self):
        from game_fixture import Supervisor, fake_runner, stage_game

        proxy = "http://127.0.0.1:1"
        sup = Supervisor(self.tmp, runner=fake_runner(self.tmp), env={
            "https_proxy": proxy, "HTTPS_PROXY": proxy, "no_proxy": "", "NO_PROXY": "",
        })
        self.addCleanup(sup.cleanup)
        client = sup.start()

        def call(cmd, **kw):
            reply = client.call(cmd, **kw)
            self.assertTrue(reply.get("ok"), reply)
            return reply

        stage_game(sup.dirs["dev"], "trial", {"multi_profile": True, "players": 4})
        call("dev_register", slug="trial", title="Time Trial")
        sam = call("add_profile", name="Sam")["id"]
        call("set_pads", pads={"0": "test-pad"})
        self.sock = sup.sock
        c = self.launcher()
        self.assertTrue(self.pump(lambda: c.has_library and c.has_profiles))
        self.assertEqual(c.screen, "whos")
        self.tap("a")
        self.assertEqual(c.screen, "home")
        self.tap("a")
        self.assertIsNone(c.session_grid)
        self.assertTrue(self.pump(lambda: c.state == "running"), sup.output())
        self.assertEqual(call("status")["session_players"], [dict(key="test-pad", slot=0, profile="default")])
        self.assertTrue(self.pump(lambda: self.backend.frozen_))
        looks = []
        self.backend.lookChanged.connect(lambda: looks.append(c.look()))
        call("pad_join_pending", key="new")
        self.assertTrue(self.pump(lambda: c.look() == "overlay"), sup.output())
        self.on_screen("sessionPanel")
        self.assertTrue(self.item("sessionScrim").isVisible())
        self.assertFalse(self.item("topBar").isVisible())
        self.assertFalse(self.item("pageBackground").isVisible())
        self.assertEqual(c.session_grid.cursors, {"new": sam})
        self.both("players-join")
        self.input(dict(event="press", action="back", key="new"))
        self.assertTrue(self.pump(lambda: c.state == "running"))
        self.assertNotIn("content", looks)
        call("home")
        self.assertTrue(self.pump(lambda: c.state == "paused"))
        call("pad_join_pending", key="spare")
        self.assertTrue(self.pump(lambda: c.session_state.get("pending") == ["spare"]))
        self.tap("start")
        self.tap_to("Players")
        self.tap("a")
        self.assertEqual(c.session_grid.mode, "home")
        # Both spare controllers can move, but the first to confirm gets P2,
        # even if it's the second cursor (the previously dismissed pad).
        self.assertEqual(c.session_grid.cursors, {"spare": sam, "new": None})
        self.assertIn("Join as P2", c.session_view()["controls"])
        self.assertEqual([it.property("unassigned") for it in self.under("sessionBoard", "sessionCursor")],
                         [False, True, True])
        self.both("players-home")
        self.input(dict(event="press", action="left", key="new"))
        self.input(dict(event="press", action="confirm", key="new"))
        self.assertTrue(self.pump(lambda: len(c.session_grid.joined) == 2))
        self.assertEqual(c.state, "paused")
        self.assertEqual(call("status")["session_players"][1], dict(key="new", slot=1, profile=sam))
        self.assertIn("Join as P3", c.session_view()["controls"])
        call("pad_join_cancelled", key="spare")
        self.tap("b")
        self.assertEqual(c.screen, "game")
        self.assertEqual(c.page_actions()[c.page_index()][1], "players")
        self.tap_to("Resume")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.state == "running"))
        # Two sleeping controllers wake in Home. Resume must advance the
        # prompts one at a time without showing Home again between them.
        call("home")
        call("pad_join_pending", key="next")
        call("pad_join_pending", key="last")
        self.assertTrue(self.pump(lambda: c.session_state.get("pending") == ["next", "last"]))
        self.assertEqual(c.screen, "home")
        looks.clear()
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.look() == "overlay"))
        self.assertEqual(c.session_grid.cursors, {"next": None})
        self.input(dict(event="press", action="confirm", key="next"))
        self.assertTrue(self.pump(lambda: c.session_grid.cursors == {"last": None}))
        self.input(dict(event="press", action="confirm", key="last"))
        self.assertTrue(self.pump(lambda: c.state == "running"))
        self.assertNotIn("content", looks)
        self.assertEqual(len(call("status")["session_players"]), 4)
        call("quit")
        self.assertTrue(self.pump(lambda: c.state == "idle"))

        # Swap controller order. The choice follows the pad, not slot 0.
        call("set_pads", pads={"0": "new", "1": "test-pad"})
        self.input(dict(event="pads", pads=[dict(slot=0, key="new"), dict(slot=1, key="test-pad")]))
        self.tap("a")
        self.assertEqual(c.screen, "session_players")
        self.assertEqual(len(self.under("sessionBoard", "sessionTile")), 3)
        self.both("players-launch")
        self.assertEqual(c.session_grid.cursors, {"new": sam, "test-pad": "default"})
        self.input(dict(event="press", action="confirm", key="new", slot=0))
        self.tap("a")
        self.tap("start")
        self.assertTrue(self.pump(lambda: c.state == "running"), sup.output())
        self.assertEqual([p["profile"] for p in call("status")["session_players"]], [sam, "default"])
        call("quit")
        self.assertTrue(self.pump(lambda: c.state == "idle"))

    def test_nine_tiles_four_cursors_fit_in_both_themes(self):
        c = self.start(seed="design")
        c.on_profiles(dict(active="0", profiles=[dict(id=str(i), name="WWWWWWWWWWWWWWWW", avatar=i)
                                                  for i in range(8)]))
        self.input(dict(event="pads", pads=[dict(slot=i, key=str(i)) for i in range(4)]))
        c.choose_players(dict(cmd="launch", game=GAME["id"]), dict(GAME, players=4))
        for key in ("0", "1", "2", "3"):
            self.input(dict(event="press", action="confirm", key=key))
        self.assertEqual(len(self.under("sessionBoard", "sessionCursor")), 4)
        self.assertTrue(c.session_view()["ready"])
        self.both("players-full")
        self.on_screen("sessionBoard")

    def test_docked_handheld_end_to_end_with_real_input_supervisor_and_launcher(self):
        import os
        import queue
        import sys
        import threading
        import time
        import types
        from game_fixture import Supervisor, fake_runner, stage_game

        input_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "console", "input"))
        if input_dir not in sys.path:
            sys.path.insert(0, input_dir)
        import couchmix_input as ci

        proxy = "http://127.0.0.1:1"
        sup = Supervisor(self.tmp, runner=fake_runner(self.tmp), env={
            "https_proxy": proxy, "HTTPS_PROXY": proxy, "no_proxy": "", "NO_PROXY": "",
        })
        self.addCleanup(sup.cleanup)
        client = sup.start()

        def call(cmd, **kw):
            reply = client.call(cmd, **kw)
            self.assertTrue(reply.get("ok"), reply)
            return reply

        stage_game(sup.dirs["dev"], "trial", {"multi_profile": True, "players": 4})
        call("dev_register", slug="trial", title="Time Trial")
        call("add_profile", name="Sam")

        inp_sock = os.path.join(self.tmp, "input.sock")
        args = types.SimpleNamespace(listen=inp_sock, socket=sup.sock, results=self.tmp,
                                     pads_dir=os.path.join(self.tmp, "pads"), pad_idle_timeout=0)
        svc = ci.Service(args)
        svc.make_virtual = lambda slot, p: None  # no /dev/uinput needed
        pending_ops = queue.Queue()

        def run_svc():
            try:
                svc.listen()
                while svc.running:
                    while True:
                        try:
                            fn, done = pending_ops.get_nowait()
                        except queue.Empty:
                            break
                        try:
                            fn()
                        finally:
                            done.set()
                    svc.step(max_wait=0.05)
            finally:
                svc.close()

        def on_svc(fn):
            done = threading.Event()
            pending_ops.put((fn, done))
            try:
                os.write(svc.wake_w, b"x")
            except OSError:
                pass
            self.assertTrue(done.wait(3.0))

        svc_thread = threading.Thread(target=run_svc, daemon=True)
        svc_thread.start()

        def stop_svc():
            svc.stop()
            svc_thread.join(3)

        self.addCleanup(stop_svc)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not (os.path.exists(inp_sock) and svc.synced):
            time.sleep(0.01)
        self.assertTrue(os.path.exists(inp_sock) and svc.synced)

        # Both built-in Odin pad and one BT pad connect before docking is announced.
        odin = ci.Pad(10, None, "odin-pad", None, "AYN Odin3 Gamepad", 8, True, "nintendo")
        odin.builtin = True
        odin.identity = {"vendor": "2020", "product": "3001"}
        bt1 = ci.Pad(11, None, "bt-1", None, "Pro Controller", 8, True, "nintendo")
        bt1.wireless = True
        bt1.identity = {"vendor": "057e", "product": "2009"}
        bt2 = ci.Pad(12, None, "bt-2", None, "DualSense", 8, True, "playstation")
        bt2.wireless = True
        bt2.identity = {"vendor": "054c", "product": "0ce6"}
        on_svc(lambda: (svc.pad_added(odin), svc.pad_added(bt1)))

        def tap_pad(iid, action):
            def do():
                now = time.monotonic()
                svc.emit(svc.actions.button(iid, action, True, now))
                svc.emit(svc.actions.button(iid, action, False, now + 0.02))
            on_svc(do)

        self.sock = sup.sock
        c = self.launcher(input_socket=inp_sock)
        self.assertTrue(self.pump(lambda: c.has_library and c.has_profiles and len(c.pads) == 2))

        docked_sys = {
            "event": "system",
            "device": {"display": {"internal_panel": True}, "input": {"builtin_pad": True}},
            "display": {"outputs": [{"name": "HDMI-A-1", "display": "TV", "modes": []}],
                        "trial": None, "error": None, "screen": {"off_s": 300, "power": "on"}},
            "sound": {}, "power": None, "idle_power": {},
        }
        undocked_sys = {
            **docked_sys,
            "display": {"outputs": [{"name": "DSI-1", "display": "DSI-1", "modes": []}],
                        "trial": None, "error": None, "screen": {"off_s": 300, "power": "on"}},
        }
        # Dock: launcher notifies couchmix-input -> Odin suppresses and BT1 compacts to slot 0!
        c.on_system(docked_sys)
        self.assertTrue(self.pump(lambda: [(p["key"], p["slot"]) for p in c.pads] == [("bt-1", 0)]))
        self.assertTrue(call("status")["docked"])

        # Dismiss Who's playing profile gate, then launch solo directly from BT1 without Who's playing?
        self.assertEqual(c.screen, "whos")
        tap_pad(11, "confirm")
        self.assertTrue(self.pump(lambda: c.screen == "home"))
        tap_pad(11, "confirm")
        self.assertTrue(self.pump(lambda: c.state == "running"), sup.output())
        self.assertIsNone(c.session_grid)
        self.assertEqual(call("status")["session_players"], [dict(key="bt-1", slot=0, profile="default")])

        # Undock mid-game: Odin enters standby silently, game stays running with no join overlay.
        c.on_system(undocked_sys)
        self.assertTrue(self.pump(lambda: "odin-pad" in svc.standby_builtin and len(c.pads) == 2))
        self.assertEqual(c.state, "running")
        self.assertEqual(call("status")["pending_pads"], [])

        # First button press on undocked Odin hands P1 over to Odin keeping P1's profile!
        tap_pad(10, "confirm")
        self.assertTrue(self.pump(lambda: call("status")["session_players"] == [
            dict(key="odin-pad", slot=0, profile="default")]))
        self.assertEqual([p["key"] for p in call("status")["unassigned_pads"]], ["bt-1"])
        self.assertEqual(call("status")["pending_pads"], [])

        # Re-dock mid-game: BT1 smoothly takes P1 back and Odin suppresses again!
        c.on_system(docked_sys)
        self.assertTrue(self.pump(lambda: call("status")["session_players"] == [
            dict(key="bt-1", slot=0, profile="default")] and "odin-pad" in svc.suppressed))

        # Quit, connect 2nd BT pad while docked -> Who's playing? shows ONLY the 2 BT pads (slots 0 & 1).
        call("quit")
        self.assertTrue(self.pump(lambda: c.state == "idle"))
        on_svc(lambda: svc.pad_added(bt2))
        self.assertTrue(self.pump(lambda: [(p["key"], p["slot"]) for p in c.pads] == [("bt-1", 0), ("bt-2", 1)]))
        tap_pad(11, "confirm")
        self.assertTrue(self.pump(lambda: c.screen == "session_players"))
        self.assertEqual(c.session_grid.slots, {"bt-1": 0, "bt-2": 1})
        tap_pad(11, "back")
        self.assertTrue(self.pump(lambda: c.screen == "home"))

        # Start undocked solo on Odin (both BT pads off), then dock and turn on BT1 mid-game:
        # BT1 takes over slot 0 with P1's profile and Odin suppresses, with no join overlay.
        on_svc(lambda: (svc.pad_removed(11), svc.pad_removed(12)))
        c.on_system(undocked_sys)
        self.assertTrue(self.pump(lambda: [(p["key"], p["slot"]) for p in c.pads] == [("odin-pad", 0)]))
        tap_pad(10, "confirm")
        self.assertTrue(self.pump(lambda: c.state == "running"), sup.output())
        self.assertEqual(call("status")["session_players"], [dict(key="odin-pad", slot=0, profile="default")])
        c.on_system(docked_sys)
        self.assertTrue(self.pump(lambda: call("status")["docked"] is True))
        bt1_again = ci.Pad(13, None, "bt-1", None, "Pro Controller", 8, True, "nintendo")
        bt1_again.wireless = True
        bt1_again.identity = {"vendor": "057e", "product": "2009"}
        on_svc(lambda: svc.pad_added(bt1_again))
        self.assertTrue(self.pump(lambda: call("status")["session_players"] == [
            dict(key="bt-1", slot=0, profile="default")] and "odin-pad" in svc.suppressed))
        self.assertEqual(call("status")["pending_pads"], [])
        call("quit")
        self.assertTrue(self.pump(lambda: c.state == "idle"))
