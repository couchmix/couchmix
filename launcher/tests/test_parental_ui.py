"""Exercise controller, headless Qt, and supervisor together with a fake game."""
import unittest

from test_library_screens import Base, qt


@unittest.skipIf(qt is None, "requires PySide6")
class FamilyConsole(Base, unittest.TestCase):
    def ready(self, multi_profile=False):
        from game_fixture import Supervisor, fake_runner, stage_game
        from library.registry import directory_record
        from library.store import Store

        proxy = "http://127.0.0.1:1"
        sup = Supervisor(self.tmp, runner=fake_runner(self.tmp), env={
            "https_proxy": proxy, "HTTPS_PROXY": proxy, "no_proxy": "", "NO_PROXY": "",
        })
        self.addCleanup(sup.cleanup)
        store = Store(self.tmp)
        with store.db:
            for name in ("Orbit", "Towers"):
                slug = name.lower()
                gid = "github:studio/arcade/" + slug
                tree = stage_game(store.root / "staging", slug,
                                  {"title": name, "internet": True,
                                   **({"players": 2, "multi_profile": True} if multi_profile else {}),
                                   "content_rating": {"oars-1.1": {"money-advertising": "moderate"}}})
                path = store.github / "studio/arcade" / slug / "release-1"
                path.parent.mkdir(parents=True)
                tree.rename(path)
                store._upsert(directory_record(gid, path, tag="v1", asset_id=slug + "-1"))
        store.close()
        self.client = sup.start()
        self.sock = sup.sock
        c = self.launcher()
        self.assertTrue(self.pump(lambda: c.has_profiles and len(c.games) == 2))
        return c

    def enter_pin(self):
        for key in ("rb", "up", "right", "down"):
            self.tap(key)
        self.assertEqual(self.backend.views["parentPanel"]["mask"], "● " * 4)
        self.tap("start")

    def settings(self, down=0):
        self.tap("up")
        self.tap("right", 5)
        self.tap("a")
        self.tap("down", [key for key, _ in self.la.sections()].index("parent"))
        self.assertEqual(self.la.section(), "parent")
        self.assertEqual(self.backend.views["settings"]["title"], "Restrictions")
        self.tap("a")
        self.tap("down", down)
        self.tap("a")

    def test_play_once_player_picker_preserves_the_offline_release_grant(self):
        c = self.ready(multi_profile=True)
        sam = self.client.call("add_profile", name="Sam")["id"]
        self.client.call("set_pads", pads={"0": "test-pad", "1": "spare"})
        self.input(dict(event="pads", pads=[self.PAD, dict(slot=1, key="spare")]))
        self.client.call("parental_setup", pin="0123")
        self.assertTrue(self.pump(lambda: c.restricted and len(c.profiles) == 2 and not c.games))

        def choose():
            self.backend.wrap(c.parent_action)("once")
            self.enter_pin()
            self.assertTrue(self.pump(lambda: c.review and c.review["rows"]))
            self.tap("a", 2)
            self.assertEqual(c.screen, "session_players")
            self.assertFalse(c.session_view()["disclosure"])

        choose()
        self.tap("b")
        self.assertEqual(c.screen, "home")
        self.assertFalse(c.games)
        choose()
        self.tap("right")
        self.tap("a")
        self.tap("start")
        self.assertTrue(self.pump(lambda: c.state == "running"), self.backend.errors_logged)
        state = self.client.call("status")
        self.assertFalse(state["internet"])
        self.assertEqual(state["session_players"], [dict(key="test-pad", slot=0, profile=sam)])
        self.assertEqual(c.profile, "default")
        self.client.call("quit")
        self.assertTrue(self.pump(lambda: c.state == "idle" and not c.games))

    def test_setup_approve_lift_and_restore_with_a_paused_game(self):
        c = self.ready()
        self.settings()
        self.on_screen("parentPanel")
        self.shot("parent-pin")
        self.enter_pin()
        self.tap("select")
        self.on_screen("parentPanel")
        self.shot("parent-keypad")
        self.tap("select")
        self.enter_pin()
        self.assertTrue(self.pump(lambda: c.restricted and c.review), self.backend.errors_logged)
        self.assertIn("Write down your PIN", self.item("parentNote").property("text"))
        self.assertFalse(self.item("searchTab").isVisible())
        self.assertFalse(c.games)
        self.tap("start")  # continue despite the unavailable system fixture
        self.assertTrue(self.pump(lambda: len(c.review["rows"]) == 2))
        self.assertIn("Advertising — Moderate", self.backend.views["parentPanel"]["lines"])
        self.on_screen("parentPanel")
        self.shot("parent-approval")
        self.tap("a")
        self.tap("x")
        self.tap("start")
        self.tap("a")
        self.assertTrue(self.pump(lambda: len(c.games) == 1 and not c.review), self.backend.errors_logged)
        self.assertTrue(c.games[0]["child_internet"])
        self.tap("home")
        self.settings()
        self.enter_pin()
        self.assertTrue(self.pump(lambda: c.unlocked and len(c.games) == 2))
        self.assertTrue(self.item("restrictionsLifted").isVisible())
        self.tap("right")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.state == "running"), self.backend.errors_logged)
        self.tap("home")
        self.assertTrue(self.pump(lambda: c.state == "paused"))
        self.settings()
        self.assertTrue(self.pump(lambda: c.restricted and c.resume_locked and len(c.games) == 1))
        self.assertFalse(self.item("restrictionsLifted").isVisible())
        self.assertNotIn("Towers", str(self.backend.views))
        self.tap("home", 2)
        self.assertEqual(c.state, "paused")
        self.assertEqual(c.look(), "content")
        self.assertFalse(self.backend.errors_logged)
        self.client.call("quit")
        self.assertTrue(self.pump(lambda: c.state == "idle"))
        self.settings(1)
        self.enter_pin()
        self.assertTrue(self.pump(lambda: c.review and len(c.review["rows"]) == 1))
        self.tap("a")
        self.assertIn("Player 1", self.item("parentNote").property("text"))
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.state == "running"), self.backend.errors_logged)
        self.assertTrue(c.restricted)
        self.tap("home")
        self.assertTrue(self.pump(lambda: c.state == "paused" and c.known("github:studio/arcade/towers")))
        self.tap("home")
        self.assertTrue(self.pump(lambda: c.state == "running"))
        self.client.call("quit")
        self.assertTrue(self.pump(lambda: c.state == "idle" and len(c.games) == 1))
        self.assertNotIn("Towers", str(self.backend.views))
