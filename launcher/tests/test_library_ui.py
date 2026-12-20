#!/usr/bin/env python3
"""Tests for couchmix_launcher/library_ui.py: what the library and game
pages say, from the supervisor's records. Standard library only.

  python3 -m unittest tests.test_library_ui     (from launcher/)
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from couchmix_launcher import library_ui as lib  # noqa: E402

NOW = 1_800_000_000.0


class Names(unittest.TestCase):
    def test_display_name(self):
        self.assertEqual(lib.display_name({"id":"dev:app", "name":"Game"}), "Game")
        self.assertEqual(lib.display_name({"repo":"studio/game"}), "studio/game")



class Sorting(unittest.TestCase):
    def test_recently_played_first_then_newest_added(self):
        games = [
            {"id": "a", "name": "Old", "last_played": NOW - 9000, "added": NOW - 99999},
            {"id": "b", "name": "New", "added": NOW - 10},
            {"id": "c", "name": "Recent", "last_played": NOW - 10},
            {"id": "d", "name": "alpha", "added": NOW - 500},
            {"id": "e", "name": "Beta", "added": NOW - 500},
        ]
        self.assertEqual([g["id"] for g in lib.sort_games(games)], ["c", "a", "b", "d", "e"])


class States(unittest.TestCase):
    def test_row_labels(self):
        cases = [
            (None, "Downloading"),
            ({"state": "connecting"}, "Connecting..."),
            ({"state": "downloading", "got": 42, "total": 100}, "Downloading 42%"),
            ({"state": "downloading", "got": 5}, "Downloading"),
            ({"state": "verifying"}, "Checking..."),
            ({"state": "verifying", "checked": 3 << 30, "to_check": 8 << 30}, "Checking 37%"),
            ({"state": "verifying", "checked": 5, "to_check": 0}, "Checking..."),
        ]
        for dl, want in cases:
            self.assertEqual(lib.row_status(dl), want, dl)

    def test_a_newer_event_wins_until_the_record_catches_up(self):
        for rec, dl, want in [({"state": "failed"}, {"state": "connecting"}, "downloading"),
                              ({"state": "downloading"}, {"state": "installed"}, "installed"),
                              ({"state": "downloading"}, {"state": "cancelled"}, "not_installed"),
                              ({"state": "downloading"}, {"state": "interrupted"}, "failed"),
                              ({}, None, "not_installed")]:
            self.assertEqual(lib.state_of(rec, dl), want, (rec, dl))

    def test_old_event_doesnt_override_a_settled_record(self):
        self.assertEqual(lib.state_of({"state": "installed"}, {"state": "failed"}), "installed")

    def test_error_from_event_or_record(self):
        dl = {"state": "failed", "error": {"kind": "offline", "retryable": True}}
        self.assertEqual(lib.error_of({"state": "downloading"}, dl)["kind"], "offline")
        self.assertEqual(lib.error_of({"state": "failed", "error": {"kind": "no_space"}})["kind"], "no_space")
        self.assertEqual(lib.error_of({"state": "downloading"}, {"state": "interrupted"})["kind"], "interrupted")
        self.assertIsNone(lib.error_of({"state": "installed"}))



    def test_web_runtime_install(self):
        msg = {"state": "web_runtime", "updating": True}
        self.assertIn(msg["state"], lib.ACTIVE)
        self.assertEqual(lib.row_status(msg), "Web runtime")
        self.assertIsNone(lib.progress(msg)[0])
        self.assertEqual(lib.progress(dict(msg, got=5, total=10))[0], 0.5)
        self.assertIn("Installing", lib.progress(dict(msg, got=10, total=10))[1])

    def test_preparing_shaders_install(self):
        msg = {"state": "preparing_shaders", "got": 0, "total": 0}
        self.assertIn(msg["state"], lib.ACTIVE)
        self.assertEqual(lib.state_of({"state": "not_installed"}, msg), "downloading")
        self.assertEqual(lib.row_status(msg), "Shaders…")
        self.assertEqual(lib.progress(msg), (None, "Preparing shaders…"))
        self.assertEqual(lib.status({"state": "not_installed"}, msg),
                         ("busy", "Preparing shaders…", None, -1.0))
        self.assertEqual(lib.actions({"state": "not_installed"}, msg),
                         [("Skip shader preparation", "skip_prepare")])
        counted = {"state": "preparing_shaders", "got": 3, "total": 10}
        self.assertEqual(lib.row_status(counted), "Shaders 30%")
        self.assertEqual(lib.progress(counted), (0.3, "Preparing shaders… 30%"))
        self.assertEqual(lib.status({"state": "not_installed"}, counted),
                         ("busy", "Preparing shaders… 30%", None, 0.3))
        # Malformed booleans fall back safely.
        bad = {"state": "preparing_shaders", "got": True, "total": True}
        self.assertEqual(lib.progress(bad), (None, "Preparing shaders…"))
        self.assertEqual(lib.row_status(bad), "Shaders…")

    def test_status_lines(self):
        self.assertEqual(lib.status({"state": "installed"})[:2], ("ok", "Ready to play."))
        tone, text, detail, frac = lib.status({"state": "failed", "error": {"kind": "not_found", "detail": "HTTP 404"}})
        self.assertEqual((tone, text, detail, frac), ("bad", lib.ERRORS["not_found"], "HTTP 404", None))
        tone, text, detail, frac = lib.status({"state": "downloading"},
                                             {"state": "downloading", "got": 1_500_000, "total": 6_000_000,
                                              "rate": 2_000_000})
        self.assertEqual((tone, frac), ("busy", 0.25))
        self.assertEqual(text, "Downloading 1.5 MB of 6.0 MB")
        self.assertEqual(detail, "2.0 MB/s  ·  About 3 sec left")
        self.assertEqual(lib.transfer_detail({"rate": 0, "total": 100}), "0 bytes/s  ·  Waiting for data")
        self.assertEqual(lib.transfer_detail({"rate": 2_000_000}), "2.0 MB/s")
        self.assertEqual(lib.status({"state": "downloading"}, {"state": "connecting"})[3], -1.0)
        # Checking a big release is minutes on the Pi: how far it's got.
        tone, text, _, frac = lib.status({"state": "downloading"},
                                         {"state": "verifying", "checked": 1 << 30, "to_check": 4 << 30})
        self.assertEqual((tone, text, frac), ("busy", "Checking the release... 25%", 0.25))
        self.assertEqual(lib.status({"state": "downloading"}, {"state": "verifying"})[1:4:2],
                         ("Checking the release...", 1.0), "a worker that doesn't say")
        self.assertIn("save data is kept", lib.status({"state": "not_installed", "has_save": True})[1])
        self.assertEqual(lib.status({"state": "unplayable", "error": {"kind": "runtime_unsupported"}})[1],
                         lib.UNPLAYABLE["runtime_unsupported"])


class NoSpace(unittest.TestCase):
    def test_says_what_it_needs_and_whats_free(self):
        e = {"kind": "no_space", "retryable": True, "need": 17_400_000_000, "free": 4_100_000_000,
             "detail": "needs 16 GiB more and 256 MiB kept free; 3.8 GiB is free"}
        tone, text, detail, _ = lib.status({"state": "failed", "error": e})
        self.assertEqual(text, "Not enough free space: it needs 17.4 GB, and 4.1 GB is free. "
                               "Delete a game to make room.")
        self.assertIsNone(detail, "the sizes are in the sentence, in the units Storage uses")
        self.assertEqual(lib.status({"state": "not_installed", "error": e})[1], text)

    def test_without_sizes_the_plain_sentence(self):
        # A disk that filled up with no size known (no Content-Length).
        e = {"kind": "no_space", "free": 100, "detail": "the disk filled up"}
        self.assertEqual(lib.status({"state": "failed", "error": e})[1:3],
                         (lib.ERRORS["no_space"], "the disk filled up"))
        self.assertEqual(lib.error_sentence("no_space"), lib.ERRORS["no_space"])
        self.assertEqual(lib.error_sentence({"kind": "no_space", "need": True, "free": 1}),
                         lib.ERRORS["no_space"])




class Facts(unittest.TestCase):
    def test_unknown_until_downloaded(self):
        rec = {"state": "downloading", "id": "github:example/game/game"}
        for f in (lib.version_text, lib.players_text, lib.size_text):
            self.assertEqual(f(rec), lib.NOT_KNOWN, f.__name__)
        self.assertEqual(lib.size_text(rec, {"total": 2_500_000}), "2.5 MB")

    def test_players(self):
        for p, want in [(1, "1 player"), (2, "Up to 2 players"), (4, "Up to 4 players"),
                        (0, lib.NOT_PROVIDED), (5, "Up to 5 players"), (8, "Up to 8 players"), (9, lib.NOT_PROVIDED), (1.5, lib.NOT_PROVIDED),
                        (True, lib.NOT_PROVIDED), ("2", lib.NOT_PROVIDED), (None, lib.NOT_PROVIDED)]:
            self.assertEqual(lib.players_text({"validation": {}, "players": p}), want, p)

    def test_save_fact(self):
        """Game info's: left out when there's no save."""
        self.assertIsNone(lib.save_fact({}))
        self.assertIsNone(lib.save_fact({"save": {"state": "none"}, "has_save": True}))
        self.assertEqual(lib.save_fact({"has_save": True}), "On this console")
        self.assertEqual(lib.save_fact({"save": {"state": "saved", "last_saved": NOW - 300}}, NOW),
                         "Last written 5 minutes ago")
        self.assertEqual(lib.save_fact({"save": {"state": "saved", "last_saved": NOW - 30}}, NOW),
                         "Last written just now")
        self.assertEqual(lib.save_fact({"save": {"state": "cleared"}}), "Cleared")
        # A summary's keys, outside "save".
        self.assertEqual(lib.save_fact({"has_save": True, "last_saved": NOW - 7200}, NOW),
                         "Last written 2 hours ago")


    def test_formatting(self):
        self.assertEqual([lib.fmt_size(n) for n in (0, 999, 37_412, 1_500_000, 2_500_000_000)],
                         ["0 bytes", "999 bytes", "37 KB", "1.5 MB", "2.5 GB"])
        self.assertIsNone(lib.fmt_size(None))
        self.assertEqual(lib.fmt_ago(NOW - 59, NOW), "just now")
        self.assertEqual(lib.fmt_ago(NOW - 60, NOW), "1 minute ago")
        self.assertEqual(lib.fmt_ago(NOW - 3600, NOW), "1 hour ago")
        self.assertEqual(lib.fmt_ago(NOW - 100_000, NOW), "yesterday")
        self.assertEqual(lib.fmt_ago(NOW - 3 * 86400, NOW), "3 days ago")
        self.assertTrue(lib.fmt_ago(NOW - 30 * 86400, NOW).startswith("on "))
        self.assertEqual(lib.to_epoch(60), 60.0)
        self.assertIsNone(lib.to_epoch("yesterday"))


class Channels(unittest.TestCase):
    """Release channels and versions on Game info: what it says, and
    which buttons it has."""

    RELEASES = [{"tag": "v1.1.0-beta.1", "prerelease": True, "size": 5_200_000},
                {"tag": "v1.0.0", "prerelease": False, "size": 5_000_000}]

    def rec(self, **kw):
        return {"id": "github:example/comet/comet", "source": "github", "channel": "stable", "channel_override": None,
                "default_channel": "stable", **kw}

    def test_a_stable_only_game_stays_uncluttered(self):
        rec = self.rec(state="installed", tag="v1", has_prereleases=False,
                       releases=[{"tag": "v1", "prerelease": False, "size": 10}],
                       update={"state": "up_to_date", "version": "v1"})
        self.assertEqual(lib.actions(rec), [("Play", "play"), ("Check for update", "check_update"),
                                            ("Uninstall", "remove")])
        self.assertIsNone(lib.channel_text(rec))
        fresh = self.rec(state="not_installed", installable=True, releases=[{"tag": "v1", "prerelease": False}])
        self.assertEqual(lib.actions(fresh), [("Install", "download")])

    def test_stable_player_sees_a_newer_pre_release_without_being_nagged(self):
        rec = self.rec(state="installed", tag="v1.0.0", prerelease=False, has_prereleases=True,
                       latest_tag="v1.0.0", latest_prerelease_tag="v1.1.0-beta.1", releases=self.RELEASES,
                       update={"state": "up_to_date", "version": "v1.0.0", "prerelease": False})
        self.assertEqual(lib.status(rec)[:2], ("ok", "Ready to play. Up to date."))
        self.assertEqual(lib.prerelease_available(rec), "v1.1.0-beta.1")
        self.assertEqual(lib.channel_text(rec), "Stable (console default)")
        self.assertEqual([c for _, c in lib.actions(rec)],
                         ["play", "check_update", "channel", "version", "remove"])
        # On Pre-releases it's an update, and says what kind.
        on = dict(rec, channel="prerelease", channel_override="prerelease", latest_tag="v1.1.0-beta.1",
                  latest_prerelease=True, latest_prerelease_tag=None,
                  update={"state": "available", "version": "v1.1.0-beta.1", "prerelease": True})
        self.assertEqual(lib.status(on)[:2], ("accent", "Update available (v1.1.0-beta.1 · Pre-release)."))
        self.assertIsNone(lib.prerelease_available(on))
        self.assertEqual(lib.channel_text(on), "Pre-releases")
        self.assertEqual(lib.actions(on)[1], ("Update", "update"))

    def test_back_to_stable_offers_the_older_stable_release(self):
        rec = self.rec(state="installed", tag="v1.1.0-beta.1", prerelease=True, has_prereleases=True,
                       channel_override="stable", latest_tag="v1.0.0", releases=self.RELEASES,
                       update={"state": "available", "version": "v1.0.0", "prerelease": False, "downgrade": True})
        self.assertEqual(lib.status(rec)[:3], ("accent", "Stable release v1.0.0 is available.",
                                               "It's older than the installed pre-release."))
        self.assertEqual(lib.actions(rec)[1], ("Install stable release", "update"))
        self.assertEqual(lib.channel_text(rec), "Stable")
        self.assertIsNone(lib.prerelease_available(rec), "it's the one installed")
        # A failed attempt is still an Update to retry.
        self.assertEqual(lib.actions(rec, {"state": "failed", "updating": True})[1], ("Update", "update"))

    def test_an_older_release_that_isnt_stable_over_a_pre_release_says_so_plainly(self):
        for installed, offered in ((("v1.1.0", False), ("v1.0.0", False)),
                                   (("v2.0.0-beta.1", True), ("v1.9.0-rc.1", True)),
                                   (("v1.1.0", False), ("v1.0.0-rc.1", True))):
            with self.subTest(installed=installed, offered=offered):
                rec = self.rec(state="installed", tag=installed[0], prerelease=installed[1],
                               latest_tag=offered[0], releases=self.RELEASES,
                               update={"state": "available", "version": offered[0], "prerelease": offered[1],
                                       "downgrade": True})
                self.assertEqual(lib.status(rec)[1:3], (f"Release {offered[0]} is available.",
                                                        "It's older than the installed release."))
                self.assertEqual(lib.actions(rec)[1], ("Install older release", "update"))

    def test_a_pre_release_only_game_says_so_and_is_two_presses_from_installing(self):
        rec = self.rec(state="not_installed", installable=False, has_prereleases=True, latest_tag=None,
                       latest_prerelease_tag="v0.1.0-alpha.1",
                       releases=[{"tag": "v0.1.0-alpha.1", "prerelease": True, "size": 3_000_000}])
        tone, text, detail, _ = lib.status(rec)
        self.assertEqual((tone, text), ("dim", "Only a pre-release (v0.1.0-alpha.1) is available."))
        self.assertIn("Release channel", detail)
        self.assertEqual(lib.actions(rec), [("Release channel", "channel"), ("Switch version", "version")])
        on = dict(rec, channel="prerelease", channel_override="prerelease", installable=True,
                  latest_tag="v0.1.0-alpha.1", latest_prerelease=True, latest_prerelease_tag=None)
        self.assertEqual(lib.actions(on), [("Install", "download"), ("Release channel", "channel")])
        self.assertEqual(lib.status(on)[1], "Not installed.")
        # Without the supervisor's channel fields it's as before.
        self.assertEqual(lib.status({"state": "not_installed", "installable": False})[1],
                         "No compatible release.")

    def test_switch_version_needs_another_release(self):
        one = [{"tag": "v1", "prerelease": False}]
        self.assertFalse(lib.can_switch_version(self.rec(state="installed", tag="v1", releases=one)))
        self.assertTrue(lib.can_switch_version(self.rec(state="installed", tag="v0", releases=one)))
        self.assertFalse(lib.can_switch_version(self.rec(state="not_installed", installable=True, releases=one)))
        self.assertTrue(lib.can_switch_version(self.rec(state="not_installed", installable=True,
                                                        releases=one + [{"tag": "v0"}])))
        self.assertFalse(lib.can_switch_version({"id": "dev:x", "state": "installed", "releases": one + one}))

    def test_wrong_arch_has_a_specific_message_and_no_install_action(self):
        for arch, label in (("amd64", "x86_64"), ("arm64", "ARM64")):
            rec = self.rec(state="not_installed", installable=False,
                           release_status="unsupported_arch", available_arches=[arch])
            sentence = f"Available for {label} consoles only."
            self.assertEqual(lib.status(rec)[1], sentence)
            self.assertNotIn(("Install", "download"), lib.actions(rec))
            error = {"kind": "unsupported_arch", "available_arches": [arch]}
            self.assertEqual(lib.error_sentence(error), sentence)
        # Junk in the list is left out; each tag once.
        self.assertEqual([r["tag"] for r in lib.releases({"releases": [{"tag": "v2"}, {"tag": ""}, "v1", {"tag": 3},
                                                                       {"tag": "v2"}, {"tag": "v1", "size": True}]})],
                         ["v2", "v1"])

    def test_a_game_off_the_default_keeps_its_channel_button(self):
        rec = self.rec(state="installed", tag="v1", channel="prerelease", channel_override="prerelease",
                       has_prereleases=False, releases=[{"tag": "v1"}])
        self.assertIn(("Release channel", "channel"), lib.actions(rec))
        self.assertEqual(lib.channel_text(rec), "Pre-releases")
