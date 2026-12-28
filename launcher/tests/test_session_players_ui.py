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
