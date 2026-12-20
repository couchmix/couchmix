#!/usr/bin/env python3
"""Unit tests for release channels and versions in console.py: Updates'
Pre-releases, and Game info's Release channel and Switch version lists
over the page. Standard library only:

  python3 -m unittest tests.test_console_channels      (from launcher/)
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_console import NOW, Base, game  # noqa: E402

COMET = "github:example/comet/comet"
SPROUT = "github:example/sprout/sprout"
RELEASES = [{"tag": "v1.1.0-beta.1", "prerelease": True, "size": 5_200_000, "published_at": NOW - 86400},
            {"tag": "v1.0.0", "prerelease": False, "size": 5_000_000, "published_at": NOW - 2 * 86400},
            {"tag": "v0.9.0", "prerelease": False, "size": 4_800_000, "published_at": NOW - 3 * 86400}]


def comet(**kw):
    """Installed from Stable, with a newer beta on GitHub."""
    return game(COMET, "Comet Dash", **{
        "tag": "v1.0.0", "prerelease": False, "channel": "stable", "channel_override": None,
        "default_channel": "stable", "has_prereleases": True, "latest_tag": "v1.0.0", "latest_prerelease": False,
        "latest_prerelease_tag": "v1.1.0-beta.1", "releases": RELEASES,
        "update": {"state": "up_to_date", "version": "v1.0.0", "prerelease": False, "downgrade": False}, **kw})


def sprout(**kw):
    """Only an alpha on GitHub, not installed."""
    return game(SPROUT, "Sprout", **{
        "state": "not_installed", "installable": False, "channel": "stable", "channel_override": None,
        "default_channel": "stable", "has_prereleases": True, "latest_tag": None,
        "latest_prerelease_tag": "v0.1.0-alpha.1",
        "releases": [{"tag": "v0.1.0-alpha.1", "prerelease": True, "size": 3_000_000}], **kw})


class Page(Base):
    def open(self, rec):
        c = self.connect(games=[rec])
        c.open_game(rec["id"])
        c.on_sup({"reply_to": "game", "id": rec["id"], "ok": True, "game": dict(rec)})
        self.open_details()
        return c

    def labels(self):
        return [a[0] for a in self.c.page_actions()]

    def to(self, label):
        """Game info's focus on the button that says label."""
        for _ in range(12):
            if self.labels()[self.c.page_index()] == label:
                return
            self.press("down")
        self.fail(f"no {label!r} button")

    def facts(self):
        return {f["label"]: f["value"] for f in self.c.page_view()["facts"]}

    def picked(self, label):
        """In the open list, on the row that says label."""
        for _ in range(12):
            v = self.c.picker_view()
            if next(r["label"] for r in v["rows"] if r["focused"]) == label:
                return
            self.press("down")
        self.fail(f"no {label!r} in the list")


class StablePlayer(Page):
    def test_a_newer_pre_release_is_a_fact_not_an_update(self):
        c = self.open(comet())
        self.assertEqual(c.page_status_view()["status"], "Ready to play. Up to date.")
        facts = self.facts()
        self.assertEqual(facts["Installed release"], "v1.0.0")
        self.assertNotIn("Latest release", facts, "it's the one installed")
        self.assertEqual(facts["Pre-release available"], "v1.1.0-beta.1")
        self.assertEqual(facts["Release channel"], "Stable (console default)")
        self.assertEqual(self.labels(), ["Check for update", "Release channel", "Switch version",
                                         "Uninstall"])

    def test_release_channel_list_over_the_page(self):
        c = self.open(comet())
        self.to("Release channel")
        self.press("confirm")
        v = c.picker_view()
        self.assertEqual(v["title"], "Release channel")
        self.assertEqual([(r["label"], r["check"], r["focused"]) for r in v["rows"]],
                         [("Console default (Stable)", True, True), ("Stable", False, False),
                          ("Pre-releases", False, False)])
        # Choosing what's ticked changes nothing.
        self.press("confirm")
        self.assertIsNone(c.picker)
        self.assertIsNone(self.sup.last("set_channel"))
        self.press("confirm")
        self.picked("Pre-releases")
        self.press("confirm")
        self.assertEqual(self.sup.last("set_channel"), {"cmd": "set_channel", "id": COMET, "channel": "prerelease"})
        self.assertIsNone(c.picker)
        before = len([m for m in self.sup.sent if m["cmd"] == "game"])
        c.on_sup({"reply_to": "set_channel", "id": COMET, "ok": True, "channel": "prerelease",
                  "channel_override": "prerelease", "default_channel": "stable"})
        self.assertEqual((c.page_rec["channel"], c.page_rec["channel_override"]), ("prerelease", "prerelease"))
        self.assertGreater(len([m for m in self.sup.sent if m["cmd"] == "game"]), before, "the page asks again")
        # Its update, once the supervisor says.
        c.on_sup({"reply_to": "game", "id": COMET, "ok": True, "game": comet(
            channel="prerelease", channel_override="prerelease", latest_tag="v1.1.0-beta.1", latest_prerelease=True,
            latest_prerelease_tag=None,
            update={"state": "available", "version": "v1.1.0-beta.1", "prerelease": True, "downgrade": False})})
        self.assertEqual(c.page_status_view()["status"], "Update available (v1.1.0-beta.1 · Pre-release).")
        self.assertEqual(self.labels()[c.page_index()], "Update", "on to what the channel offers")
        facts = self.facts()
        self.assertEqual((facts["Latest release"], facts["Release channel"]),
                         ("v1.1.0-beta.1 (Pre-release)", "Pre-releases"))
        self.assertNotIn("Pre-release available", facts)
        # Back to the console's default.
        self.to("Release channel")
        self.press("confirm")
        self.assertEqual(next(r["label"] for r in c.picker_view()["rows"] if r["check"]), "Pre-releases")
        self.press("up", "up", "confirm")
        self.assertEqual(self.sup.last("set_channel"), {"cmd": "set_channel", "id": COMET, "channel": None})

    def test_a_refused_channel_says_why(self):
        c = self.open(comet())
        self.to("Release channel")
        self.press("confirm", "down", "confirm")
        c.on_sup({"reply_to": "set_channel", "id": COMET, "ok": False, "error": "library_error",
                  "detail": "the library is busy"})
        self.assertEqual(c.toasts_said[-1], "The library is busy.")
        self.assertEqual(c.page_rec["channel_override"], None)

    def test_switch_version_installs_an_older_release_in_place(self):
        c = self.open(comet())
        self.to("Switch version")
        self.press("confirm")
        v = c.picker_view()
        self.assertEqual(v["title"], "Choose a version")
        self.assertEqual([(r["label"], r["detail"], r["check"]) for r in v["rows"]],
                         [("v1.1.0-beta.1", "Pre-release · 5.2 MB", False), ("v1.0.0", "5.0 MB", True),
                          ("v0.9.0", "4.8 MB", False)])
        self.assertTrue(v["rows"][1]["focused"], "on the installed one")
        self.press("confirm")  # the installed one: nothing to do
        self.assertIsNone(c.picker)
        self.assertIsNone(self.sup.last("update"))
        self.press("confirm", "down", "confirm")
        self.assertEqual(self.sup.last("update"), {"cmd": "update", "id": COMET, "tag": "v0.9.0"})
        self.assertIsNone(c.picker)

    def test_switch_version_distinguishes_a_shared_tag_from_a_game_tag(self):
        c = self.open(comet(releases=[{"tag": "comet/v1.0.0"}, {"tag": "v1.0.0"}]))
        self.to("Switch version")
        self.press("confirm")
        self.assertEqual([(r["label"], r["check"]) for r in c.picker_view()["rows"]],
                         [("comet/v1.0.0", False), ("v1.0.0", True)])
        self.press("up", "confirm")
        self.assertEqual(self.sup.last("update"), {"cmd": "update", "id": COMET, "tag": "comet/v1.0.0"})

    def test_the_list_goes_with_the_page(self):
        c = self.open(comet())
        self.to("Switch version")
        self.press("confirm")
        self.assertTrue(c.picker_view())
        self.press("back")
        self.assertEqual((c.picker, c.screen), (None, "game"), "B closes the list, not the page")
        self.press("confirm")
        self.assertTrue(c.picker_view())
        c.close_game()
        self.assertIsNone(c.picker)
        self.assertEqual(c.picker_view(), {})
        # A page whose record loses its releases closes its list.
        c.open_game(COMET)
        c.on_sup({"reply_to": "game", "id": COMET, "ok": True, "game": comet()})
        self.open_details()
        self.to("Switch version")
        self.press("confirm")
        c.on_sup({"reply_to": "game", "id": COMET, "ok": True, "game": comet(releases=[])})
        self.assertEqual(c.picker_view(), {})
        self.press("confirm")
        self.assertIsNone(c.picker)
        self.assertIsNone(self.sup.last("update"))

    def test_back_on_stable_offers_the_stable_release(self):
        c = self.open(comet(tag="v1.1.0-beta.1", prerelease=True, channel_override="stable",
                            latest_prerelease_tag=None,
                            update={"state": "available", "version": "v1.0.0", "prerelease": False,
                                    "downgrade": True}))
        st = c.page_status_view()
        self.assertEqual((st["status"], st["detail"]),
                         ("Stable release v1.0.0 is available.", "It's older than the installed pre-release."))
        self.assertEqual(self.facts()["Installed release"], "v1.1.0-beta.1 (Pre-release)")
        self.assertEqual(self.labels()[0], "Install stable release")
        self.to("Install stable release")
        self.press("confirm")
        self.assertEqual(self.sup.last("update"), {"cmd": "update", "id": COMET})


class PreReleaseOnly(Page):
    def test_opt_in_before_installing(self):
        c = self.open(sprout())
        st = c.page_status_view()
        self.assertEqual(st["status"], "Only a pre-release (v0.1.0-alpha.1) is available.")
        self.assertEqual(self.facts()["Pre-release available"], "v0.1.0-alpha.1")
        self.assertEqual(self.labels(), ["Release channel", "Switch version"])
        self.press("confirm")
        self.picked("Pre-releases")
        self.press("confirm")
        self.assertEqual(self.sup.last("set_channel"), {"cmd": "set_channel", "id": SPROUT, "channel": "prerelease"})
        c.on_sup({"reply_to": "set_channel", "id": SPROUT, "ok": True, "channel": "prerelease",
                  "channel_override": "prerelease", "default_channel": "stable"})
        c.on_sup({"reply_to": "game", "id": SPROUT, "ok": True, "game": sprout(
            installable=True, channel="prerelease", channel_override="prerelease", latest_tag="v0.1.0-alpha.1",
            latest_prerelease=True, latest_prerelease_tag=None)})
        self.assertEqual(self.labels(), ["Install", "Release channel"])
        self.assertEqual(self.labels()[c.page_index()], "Install", "on to what the channel offers")
        self.assertEqual(self.facts()["Latest release"], "v0.1.0-alpha.1 (Pre-release)")
        self.press("confirm")
        self.assertEqual(self.sup.last("download"), {"cmd": "download", "id": SPROUT})

    def test_or_pick_the_alpha_itself(self):
        c = self.open(sprout())
        self.to("Switch version")
        self.press("confirm")
        self.assertEqual([r["check"] for r in c.picker_view()["rows"]], [False], "nothing installed")
        self.press("confirm")
        self.assertEqual(self.sup.last("download"), {"cmd": "download", "id": SPROUT, "tag": "v0.1.0-alpha.1"})


class DefaultChannel(Page):
    def test_the_library_and_its_games_say_the_default(self):
        c = self.connect(games=[comet()])
        self.assertEqual(c.default_channel, "stable")
        c.on_sup({"reply_to": "library", "ok": True, "games": [comet()], "default_channel": "prerelease"})
        self.assertEqual(c.default_channel, "prerelease")
        c.on_sup({"reply_to": "library", "ok": True, "games": [comet()], "default_channel": "nightly"})
        self.assertEqual(c.default_channel, "prerelease", "only a channel it knows")
        c.open_game(COMET)
        c.on_sup({"reply_to": "game", "id": COMET, "ok": True, "game": comet(default_channel="stable")})
        self.assertEqual(c.default_channel, "stable")
        self.open_details()
        self.to("Release channel")
        self.press("confirm")
        self.assertEqual(c.picker_view()["rows"][0]["label"], "Console default (Stable)")

    def storage_says(self, **free):
        self.c.on_sup({"reply_to": "storage", "ok": True, "free": 41_200_000_000, "total": 63_000_000_000,
                       "reserve": 256 << 20, "games_bytes": 1_300_000_000, "saves_bytes": 12_288, **free})

    def test_updates_pre_releases(self):
        c = self.connect()
        c.open_settings("updates")
        self.storage_says()
        groups = c.settings_view()["groups"]
        self.assertEqual([r["label"] for r in groups[1]["rows"]], ["Pre-releases"], "under Games")
        row = groups[1]["rows"][0]
        self.assertEqual((row["kind"], row["detail"]), ("picker", "Stable only"))
        self.assertEqual(groups[1]["label"], "Games")
        self.assertEqual(groups[1]["note"], "")
        self.assertEqual(row["hint"], "Override in Game info → Details.")
        # The only row that takes the focus: A goes straight to it.
        self.press("confirm")
        self.assertEqual((c.pane, c.pane_key), (True, ("channel_default",)))
        self.press("down")
        self.assertEqual(c.pane_key, ("channel_default",))
        self.press("confirm")
        v = c.picker_view()
        self.assertEqual((v["title"], [(r["label"], r["check"]) for r in v["rows"]]),
                         ("Pre-releases", [("Stable only", True), ("Include pre-releases", False)]))
        self.press("down", "confirm")
        self.assertEqual(self.sup.last("set_default_channel"),
                         {"cmd": "set_default_channel", "channel": "prerelease"})
        self.assertEqual(c.default_channel, "stable", "until the supervisor says")
        c.on_sup({"reply_to": "set_default_channel", "ok": True, "default_channel": "prerelease"})
        self.assertEqual(c.default_channel, "prerelease")
        row = next(r for g in c.settings_view()["groups"] for r in g["rows"] if r["label"] == "Pre-releases")
        self.assertEqual(row["detail"], "Included")
        # Refused: it says why, and stays.
        c.on_sup({"reply_to": "set_default_channel", "ok": False, "error": "library_error",
                  "detail": "database is locked"})
        self.assertEqual((c.toasts_said[-1], c.default_channel), ("Database is locked.", "prerelease"))

    def test_before_storage_says_and_without_couchmix_system(self):
        self.c.system.up = False
        c = self.connect()
        c.open_settings("updates")
        groups = c.settings_view()["groups"]
        self.assertEqual(groups[0]["label"], "Console")
        self.assertEqual([r["label"] for g in groups for r in g["rows"]], ["Pre-releases"])
        c.open_settings("about")
        self.assertNotIn("Pre-releases", [r["label"] for g in c.settings_view()["groups"] for r in g["rows"]])

    def test_without_a_supervisor_it_says_so(self):
        c = self.connect()
        c.open_settings("updates")
        self.press("confirm", "confirm")
        self.sup.up = False
        self.press("down", "confirm")
        self.assertEqual(c.toasts_said[-1], "The console isn't answering. Try again in a moment.")


if __name__ == "__main__":
    unittest.main()
