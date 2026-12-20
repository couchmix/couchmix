#!/usr/bin/env python3
"""Release channels and versions in the launcher, headless, against the
fake library supervisor: Updates' Pre-releases, a pre-release-only game
installed from its page, and another release of an installed game.

Needs PySide6. With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_library_screens import Base, qt  # noqa: E402

if qt:
    from couchmix_launcher import console
    from couchmix_launcher import library_ui as lib

COMET = "github:example/comet/comet"
SPROUT = "github:example/sprout/sprout"


@unittest.skipIf(qt is None, "needs PySide6")
class ReleaseChannels(Base, unittest.TestCase):
    def open(self, gid):
        la = self.la
        la.open_game(gid)
        self.assertTrue(self.pump(lambda: "save" in (la.page_rec or {}) and la.page_rec.get("releases")))
        self.open_details()

    def choose(self, label):
        """In the list over the page, up or down to label, and A."""
        rows = [r["label"] for r in self.backend.views["picker"]["rows"]]
        at = next(i for i, r in enumerate(self.backend.views["picker"]["rows"]) if r["focused"])
        d = rows.index(label) - at
        self.tap("down" if d > 0 else "up", abs(d))
        self.assertEqual(next(r["label"] for r in self.backend.views["picker"]["rows"] if r["focused"]), label)
        self.tap("a")

    def test_a_pre_release_only_game_from_its_page(self):
        la = self.start(seed="channels")
        self.open(SPROUT)
        status = self.backend.views["pageStatus"]
        self.assertEqual(status["status"], "Only a pre-release (v0.1.0-alpha.1) is available.")
        self.assertEqual(self.backend.views["page"]["actions"], ["Release channel", "Switch version"])
        self.tap("a")
        v = self.backend.views["picker"]
        self.assertEqual((v["title"], [r["label"] for r in v["rows"]]),
                         ("Release channel", ["Console default (Stable)", "Stable", "Pre-releases"]))
        self.draw()
        self.assertTrue(self.item("picker").isVisible())
        self.on_screen("picker")
        self.both("game-info-release-channel")
        self.choose("Pre-releases")
        self.assertTrue(self.pump(lambda: la.page_actions()[:1] == [("Install", "download")]))
        self.assertEqual(self.fake.channels[SPROUT], "prerelease")
        facts = {f["label"]: f["value"] for f in self.backend.views["page"]["facts"]}
        self.assertEqual((facts["Latest release"], facts["Release channel"]),
                         ("v0.1.0-alpha.1 (Pre-release)", "Pre-releases"))
        self.assertEqual(la.page_actions()[la.page_index()][0], "Install")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.page_rec.get("state") == "installed", timeout=15))
        self.assertEqual((la.page_rec["tag"], la.page_rec["prerelease"]), ("v0.1.0-alpha.1", True))
        facts = {f["label"]: f["value"] for f in self.backend.views["page"]["facts"]}
        self.assertEqual(facts["Installed release"], "v0.1.0-alpha.1 (Pre-release)")
        self.shot("game-info-pre-release-installed")

    def test_a_stable_player_sees_the_beta_and_can_roll_back(self):
        la = self.start(seed="channels")
        self.open(COMET)
        self.assertEqual(self.backend.views["pageStatus"]["status"], "Ready to play. Up to date.")
        facts = {f["label"]: f["value"] for f in self.backend.views["page"]["facts"]}
        self.assertEqual((facts["Pre-release available"], facts["Release channel"]),
                         ("v1.1.0-beta.1", "Stable (console default)"))
        self.both("game-info-pre-release-available")
        self.tap_to("Switch version")
        self.tap("a")
        v = self.backend.views["picker"]
        self.assertEqual(v["title"], "Choose a version")
        self.assertEqual([(r["label"], r["check"]) for r in v["rows"]],
                         [("v1.1.0-beta.1", False), ("v1.0.0", True), ("v0.9.0", False)])
        self.on_screen("picker")
        self.shot("game-info-switch-version")
        self.choose("v0.9.0")
        self.assertTrue(self.pump(lambda: la.page_rec.get("tag") == "v0.9.0", timeout=15))
        self.assertTrue(self.pump(lambda: (la.page_rec.get("update") or {}).get("state") == "available"))
        self.assertEqual(self.backend.views["pageStatus"]["status"], "Update available (v1.0.0).")
        # The beta itself: its page moves to Pre-releases.
        self.tap_to("Switch version")
        self.tap("a")
        self.choose("v1.1.0-beta.1")
        self.assertTrue(self.pump(lambda: la.page_rec.get("tag") == "v1.1.0-beta.1", timeout=15))
        self.assertTrue(self.pump(lambda: la.page_rec.get("channel_override") == "prerelease"))
        self.assertEqual(self.backend.views["pageStatus"]["status"], "Ready to play. Up to date.")
        # Back on Stable, its stable release is an older one.
        self.tap_to("Release channel")
        self.tap("a")
        self.choose("Stable")
        self.assertTrue(self.pump(lambda: (la.page_rec.get("update") or {}).get("downgrade")))
        self.assertEqual(self.backend.views["pageStatus"]["status"], "Stable release v1.0.0 is available.")
        self.assertEqual(la.page_actions()[la.page_index()][0], "Install stable release")
        self.tap("b")
        self.assertEqual((la.screen, la.page_details), ("game", False))
        self.tap("b")
        self.assertEqual(la.screen, "home")

    def test_b_closes_the_list_and_not_the_page(self):
        la = self.start(seed="channels")
        self.open(COMET)
        self.tap_to("Release channel")
        self.tap("a")
        self.assertTrue(self.backend.views["picker"])
        self.tap("b")
        self.assertEqual((la.screen, la.picker, self.backend.views["picker"]), ("game", None, {}))
        self.tap("b")
        self.assertEqual((la.screen, la.page_details), ("game", False))
        self.tap("b")
        self.assertEqual(la.screen, "home")

    def test_updates_pre_releases(self):
        la = self.start(seed="channels")
        la.open_settings("updates")
        self.assertTrue(self.pump(lambda: la.section() == "updates" and la.has_library))
        self.tap("a")
        self.assertEqual(la.pane_key, ("channel_default",))
        self.tap("a")
        v = self.backend.views["picker"]
        self.assertEqual((v["title"], [r["label"] for r in v["rows"]]),
                         ("Pre-releases", ["Stable only", "Include pre-releases"]))
        self.on_screen("picker")
        self.both("settings-updates-pre-releases")
        self.choose("Include pre-releases")
        self.assertTrue(self.pump(lambda: la.default_channel == "prerelease"))
        self.assertEqual(self.fake.default_channel, "prerelease")
        row = next(r for g in la.settings_view()["groups"] for r in g["rows"] if r["label"] == "Pre-releases")
        self.assertEqual(row["detail"], "Included")
        self.on_screen("setPane")
        # Comet, following the console, is offered its beta now.
        la.open_game(COMET)
        self.assertTrue(self.pump(lambda: (la.page_rec.get("update") or {}).get("prerelease")))
        self.open_details()
        self.assertEqual(self.backend.views["pageStatus"]["status"], "Update available (v1.1.0-beta.1 · Pre-release).")
        facts = {f["label"]: f["value"] for f in self.backend.views["page"]["facts"]}
        self.assertEqual(facts["Release channel"], "Pre-releases (console default)")
        self.assertIn(lib.CHANNEL_WORDS["prerelease"], facts["Release channel"])
        self.assertTrue(console.GAME_PICKERS)


if __name__ == "__main__":
    unittest.main()
