#!/usr/bin/env python3
"""Unit tests for couchmix_launcher/console.py: the launcher's logic, with
fake sockets and timers. Standard library only, so they run anywhere:

  python3 -m unittest tests.test_console      (from launcher/)
"""

import json
import os
import random
import shutil
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from couchmix_launcher import covers, qr  # noqa: E402
from couchmix_launcher import library_ui as lib  # noqa: E402
from couchmix_launcher import osk  # noqa: E402
from couchmix_launcher.console import COLS, HOME_MAX, PAIR_LINE, TOASTS_KEPT, Console, safe  # noqa: E402
from couchmix_launcher.navigation import LauncherMenus
from couchmix_launcher.log import Log  # noqa: E402

NOW = 1_800_000_000.0


class Sock:
    def __init__(self, up=True):
        self.up = up
        self.sent = []

    def send(self, **msg):
        if not self.up:
            return False
        self.sent.append(msg)
        return True

    def cmds(self):
        return [m["cmd"] for m in self.sent]

    def last(self, cmd):
        return next((m for m in reversed(self.sent) if m["cmd"] == cmd), None)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def game(gid, name, state="installed", **kw):
    return {"id": gid, "name": name, "state": state, "source": "github", "installable": True, **kw}


GAMES = [
    game("a1", "Alpha", last_played=NOW - 100),
    game("b2", "Beta", state="not_installed", added=NOW - 50, last_played=NOW-300),
    game("c3", "Gamma", state="downloading", added=NOW - 10, last_played=NOW-200),
    game("d4", "Delta", last_played=NOW-400, state="failed", error={"kind": "not_found", "detail": "HTTP 404"}),
]


# From home's row, up to the header's Home tab and right along
# navigation.TABS (LauncherMenus): to controllers, the avatar, and the gear.
TO_CONTROLLERS = ("up", "right", "right", "right")
TO_AVATAR = TO_CONTROLLERS + ("right",)
TO_GEAR = TO_AVATAR + ("right",)


class Base(unittest.TestCase):
    console_class = LauncherMenus

    def setUp(self):
        self.sup, self.inp, self.bt = Sock(), Sock(), Sock()
        self.logged = []
        self.timers = []
        self.clock = Clock()
        self.c = self.console_class(self.sup, self.inp, self.bt, self.log, self.timer, clock=self.clock)

    def log(self, kind, **fields):
        self.logged.append({"kind": kind, **fields})

    def timer(self, seconds, fn):
        self.timers.append((self.clock() + seconds, fn))

    def advance(self, seconds):
        self.clock.t += seconds
        due = [t for t in self.timers if t[0] <= self.clock()]
        self.timers = [t for t in self.timers if t[0] > self.clock()]
        for _, fn in due:
            fn()

    def kinds(self, kind):
        return [r for r in self.logged if r["kind"] == kind]

    def connect(self, games=GAMES, state="idle"):
        c = self.c
        c.on_sup_up()
        c.on_sup({"reply_to": "status", "ok": True, "state": state})
        c.on_sup({"reply_to": "library", "ok": True, "games": [dict(g) for g in games]})
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"}]})
        return c

    def press(self, *actions):
        for a in actions:
            self.c.press(a, "pad0")

    def open_details(self):
        if self.c.page_actions()[0][1] != "details":
            self.press("right")
        self.assertEqual(self.c.page_actions()[self.c.page_index()][1], "details")
        self.press("confirm")
        self.assertTrue(self.c.page_details)

    def to_pair(self):
        """Settings' Controllers, on Pair a controller: A opens the pairing
        screen."""
        self.c.open_settings("controllers")
        self.press("confirm")
        self.assertEqual(self.c.pane_key, ("pair",))


class Look(Base):
    def test_clear_until_the_supervisor_says_whats_in_front(self):
        self.assertEqual(self.c.look(), "clear")
        self.c.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        self.assertEqual(self.c.look(), "content")

    def test_clear_under_a_running_game(self):
        self.c.on_sup({"reply_to": "status", "ok": True, "state": "running", "game": "a1"})
        self.assertEqual(self.c.look(), "clear")

    def test_no_supervisor_shows_home_after_a_while(self):
        self.advance(1.0)
        self.assertEqual(self.c.look(), "clear")
        self.advance(1.0)
        self.assertEqual((self.c.look(), self.c.screen), ("content", "home"))
        self.assertTrue(self.kinds("state_unknown"))

    def test_suspended_is_home(self):
        c = self.connect(state="running")
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual((c.look(), c.screen), ("content", "home"))


def keys(items):
    return [k for k, _ in items]


class Home(Base):
    """Continue Playing, the Home shelves and the header tabs."""

    console_class = LauncherMenus

    def test_recently_played_first_then_all_games(self):
        c = self.connect()
        self.assertEqual(keys(c.row_items()), [("game", "a1"), ("game", "c3"), ("game", "b2"), ("game", "d4"),
                                               ("all",)])
        home = c.home_view()
        row = home["browse"]["rows"][0]
        self.assertEqual((row["title"], row["index"]), ("Continue Playing", 0))
        tiles = {tile["key"]: tile for tile in row["cards"]}
        self.assertEqual(tiles["game:a1"]["badge"], "", "installed says nothing")
        self.assertEqual((tiles["game:b2"]["badge"], tiles["game:b2"]["tone"]), ("Not installed", "muted"))
        self.assertEqual((tiles["game:d4"]["badge"], tiles["game:d4"]["tone"]), ("Download failed", "coral"))
        self.assertEqual((tiles["game:c3"]["badge"], tiles["game:c3"]["icon"]), ("Downloading", "busy"))
        self.assertEqual((tiles["all"]["name"], tiles["all"]["cover"]), ("All games", {}))
        self.assertEqual(tiles["game:a1"]["cover"], covers.cover("a1"), "the generated cover for its id")
        self.assertEqual(c.row_index(), 0)

    def test_transfer_and_suspension_badges_take_priority_over_an_update(self):
        c = self.connect(games=[game("a1", "Alpha", update_needed=True)])
        key = ("game", "a1")
        for state, expected in (("downloading", "Updating"), ("failed", "Update failed")):
            with self.subTest(state=state):
                c.on_sup({"event": "download", "id": "a1", "updating": True, "state": state})
                self.assertEqual(c.tile(key, c.game_rec("a1"))["badge"], expected)
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual(c.tile(key, c.game_rec("a1"))["badge"], "Suspended")
        c.close_suspended("home")
        self.assertEqual(c.tile(key, c.game_rec("a1"))["badge"], "Closing...")

    def test_the_shelves_and_search(self):
        c = self.connect(games=GAMES + [game("dev:duo", "Duo", players=2)])
        rows = c.home_view()["browse"]["rows"]
        self.assertEqual([r["title"] for r in rows], ["Continue Playing", "Library", "Discover", "Local Dev"])
        self.assertEqual(rows[-1]["cards"][0]["key"], "game:dev:duo")
        c.start_search()
        c.type_text("arcade")
        self.press("start")
        self.assertEqual(self.sup.last("github_search"), {"cmd": "github_search", "query": "arcade"})
        c.on_sup({"reply_to": "github_search", "query": "arcade", "ok": True,
                  "games": [game("github:studio/arcade/hop", "Hop", "not_installed")]})
        self.assertEqual([t["name"] for t in c.home_view()["browse"]["cards"]], ["Hop"])
        self.press("confirm")
        self.assertEqual((c.screen, c.page), ("game", "github:studio/arcade/hop"))
        self.press("back")
        self.assertEqual(c.screen, "search")

    def test_the_row_holds_twelve_games(self):
        games = [game(f"g{i:02}", f"Game {i}", last_played=NOW - i) for i in range(15)]
        c = self.connect(games=games)
        items = keys(c.row_items())
        self.assertEqual(len(items), HOME_MAX + 1)
        self.assertEqual((items[0], items[-2], items[-1]), (("game", "g00"), ("game", "g11"), ("all",)))
        self.assertEqual(len(c.all_items()), 16, "All games has every one, and Add a game")

    def test_along_the_row_and_no_further(self):
        c = self.connect()
        self.press("left")
        self.assertEqual(c.row_index(), 0)
        self.press("right", "right")
        self.assertEqual(c.row_index(), 2)
        moved = self.kinds("focus_moved")[-1]
        self.assertEqual((moved["screen"], moved["from"], moved["to"]), ("home", 1, 2))
        self.press("right", "right", "right", "right")
        self.assertEqual(c.row_items()[c.row_index()][0], ("all",))
        self.press("down")
        self.assertEqual((c.screen, c.shelf), ("shelves", 1))
        self.press("up")
        self.assertEqual((c.screen, c.row_index()), ("home", 4))

    def test_focus_follows_the_game_when_the_order_changes(self):
        c = self.connect()
        self.press("right")  # Gamma, the most recently added
        self.assertEqual(c.row_items()[c.row_index()][0], ("game", "c3"))
        played = [dict(g) for g in GAMES]
        played[2]["last_played"] = NOW
        c.on_sup({"reply_to": "library", "ok": True, "games": played})
        self.assertEqual(c.row_index(), 0)
        self.assertEqual(c.row_items()[0][0], ("game", "c3"))

    def test_empty_library(self):
        # Get started: Add a game, and developer mode.
        c = self.connect(games=[])
        self.assertEqual(keys(c.row_items()), [("search",), ("repo",), ("devmode",)])
        self.press("confirm")
        self.assertEqual(c.screen, "search")
        self.assertEqual(keys(c.all_items()), [("repo",)])


    def test_up_to_the_top_bar_and_the_gear_opens_settings(self):
        c = self.connect()
        self.press("right", "up")
        self.assertEqual((c.row_index(), c.bar), (1, "home"))
        self.press("left")
        self.assertEqual(c.bar, "home")
        self.press("right", "right", "right")
        self.assertEqual(c.bar, "controllers")
        self.press("right")
        self.press("confirm")  # the profile: nothing to open yet
        self.assertEqual((c.screen, self.kinds("avatar_press")[-1]["kind"]), ("home", "avatar_press"))
        self.press("left", "left")
        self.assertEqual(c.bar, "search")
        self.press("left")
        self.assertEqual((c.screen, c.browsing_tabs), ("home", True))
        self.assertEqual(c.bar, "library")
        self.press("confirm")
        self.assertEqual(c.screen, "all")
        self.press("back")
        self.assertEqual((c.screen, c.bar, c.row_index()), ("all", "library", 1))
        self.press("right", "right")
        self.assertEqual((c.screen, c.browsing_tabs), ("all", True))
        self.press("down")
        self.assertEqual((c.screen, c.browsing_tabs), ("all", False))
        self.press("up", "right", "right", "right", "right")
        self.assertEqual(c.bar, "gear")
        self.press("right")
        self.assertEqual(c.bar, "gear")
        self.press("confirm")
        self.assertEqual(c.screen, "settings")
        self.press("back")
        self.assertEqual((c.screen, c.bar), ("settings", "gear"), "back on the gear")
        self.press("back")
        self.assertEqual((c.screen, c.row_index(), c.bar), ("home", 1, None))
        self.press("up")
        self.assertEqual(c.bar, "home")
        self.press("back")
        self.assertIsNone(c.bar)

    def test_controllers_tab_opens_controllers_pane_in_one_hop(self):
        c = self.connect()
        c.on_bt_up()
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad 1"},
                                              {"key": "p1", "slot": 1, "name": "Pad 2"}]})
        self.assertEqual(c.header_view()["pads"], 2)
        self.press(*TO_CONTROLLERS)
        self.assertEqual((c.bar, c.browsing_tabs), ("controllers", True))
        self.press("confirm")
        self.assertEqual((c.screen, c.section(), c.pane, c.pane_key, c.bar),
                         ("settings", "controllers", True, ("pair",), "controllers"))
        self.assertEqual(c.header_view().get("tab"), "controllers")
        # Back returns straight to the header's Controllers tab, then Home.
        self.press("back")
        self.assertEqual((c.screen, c.bar, c.browsing_tabs), ("settings", "controllers", True))
        self.press("down")
        self.assertEqual((c.screen, c.pane, c.bar), ("settings", True, "controllers"))
        # Left steps out to the Settings sidebar so other sections are reachable.
        self.press("left")
        self.assertEqual((c.screen, c.pane, c.bar), ("settings", False, "gear"))
        self.assertIsNone(c.header_view().get("tab"))

    def test_moves_along_the_header_are_logged(self):
        """The bench and the sim follow the header by its focus_moved."""
        self.connect()
        self.press("right", "up")
        self.assertEqual(self.kinds("focus_moved")[-1],
                         {"kind": "focus_moved", "screen": "home", "from": 1, "to": "home"})
        n = len(self.kinds("focus_moved"))
        self.press("right", "right", "right", "right", "right", "right")  # no further than the gear
        self.assertEqual([(m["screen"], m["from"], m["to"]) for m in self.kinds("focus_moved")[n:]],
                         [("home", "home", "library"), ("home", "library", "search"),
                          ("home", "search", "controllers"), ("home", "controllers", "avatar"),
                          ("home", "avatar", "gear")])

    def test_the_top_bar_has_the_profile(self):
        self.assertEqual(self.connect().header_view(), {"initial": "C", "pads": 1})

    def test_non_slot0_pad_attaches_lead_key_on_launch_switch_and_resume(self):
        c = self.connect()
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad 1"},
                                              {"key": "p1", "slot": 1, "name": "Pad 2"}]})
        # Launching from slot 1 attaches lead_key; slot 0 does not.
        c.on_input({"event": "press", "action": "confirm", "slot": 1, "key": "p1", "repeat": False})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "a1", "lead_key": "p1"})
        c.launch_cmd = None
        c.on_input({"event": "press", "action": "confirm", "slot": 0, "key": "p0", "repeat": False})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "a1"})
        c.launch_cmd = None
        # Switch from paused game carries lead_key of confirming pad.
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        c.on_input({"event": "press", "action": "right", "slot": 1, "key": "p1", "repeat": False})
        c.on_sup({"reply_to": "library", "ok": True,
                  "games": [dict(GAMES[0]), dict(GAMES[1], state="installed")]})
        c.on_input({"event": "press", "action": "confirm", "slot": 1, "key": "p1", "repeat": False})
        self.assertEqual(c.confirm["cmd"], "switch")
        c.on_input({"event": "press", "action": "confirm", "slot": 1, "key": "p1", "repeat": False})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "b2", "lead_key": "p1"})
        c.launch_cmd = None
        # Resume from slot 1 when slot 0 is absent sends lead_key; when slot 0 is connected, omits it.
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        c.on_input({"event": "press", "action": "confirm", "slot": 1, "key": "p1", "repeat": False})
        self.assertNotIn("lead_key", self.sup.last("resume"))
        c.resume_pending = False
        c.on_input({"event": "pads", "pads": [{"key": "p1", "slot": 1, "name": "Pad 2"}]})
        c.on_input({"event": "press", "action": "confirm", "slot": 1, "key": "p1", "repeat": False})
        self.assertEqual(self.sup.last("resume")["lead_key"], "p1")


class GitHubSearch(Base):
    def test_add_by_repository_or_exact_game_keeps_the_repository_qr(self):
        c = self.connect(games=[])
        for query, slug, subtitle in (("studio/arcade", "arcade", "studio/arcade"),
                                      ("studio/arcade/hop", "hop", "studio/arcade/hop")):
            with self.subTest(query=query):
                c.start_search(repo=True)
                c.type_text(query, paste=True)
                self.press("start")
                self.assertEqual(self.sup.last("github_search"), {"cmd": "github_search", "query": query})
                gid = f"github:studio/arcade/{slug}"
                c.on_sup({"reply_to": "github_search", "query": query, "ok": True,
                          "games": [game(gid, slug.title(), "not_installed")]})
                self.press("confirm")
                self.assertEqual(self.sup.last("game"), {"cmd": "game", "id": gid, "request_id": c.page_request})
                self.assertFalse(c.page_view()["qr"])
                self.open_details()
                self.assertEqual(c.page_view()["subtitle"], subtitle)
                self.assertEqual(c.page_view()["qr"], qr.encode("https://github.com/studio/arcade"))
                self.press("back", "back")

    def test_repo_search_accepts_maximum_length_game_and_rejects_bad_paths(self):
        c = self.connect(games=[])
        target = "/".join(("s" * 39, "r" * 100, "g" * 128))
        c.start_search(repo=True)
        c.type_text(target, paste=True)
        self.press("start")
        self.assertEqual(self.sup.last("github_search")["query"], target)
        for query in ("studio", "studio/arcade/", "studio//hop", "studio/arcade/hop/extra", "a/b/c d"):
            c.start_search(repo=True)
            c.type_text(query, paste=True)
            self.press("start")
            self.assertIn("owner/repo/slug", c.search_status)
            self.assertEqual(self.sup.last("github_search")["query"], target)

    def test_empty_search_keeps_focus_and_an_editable_cursor(self):
        c = self.connect(games=[])
        c.start_search()
        c.on_sup({"reply_to": "github_search", "query": "", "ok": True, "games": []})
        self.press("down")
        self.assertTrue(c.search_field)
        c.type_text("puzzlle")
        self.press("lb", "lb", "delete")
        self.assertEqual(c.search_keys.value(), "puzzle")
        self.assertEqual(c.home_view()["browse"]["before"], "puzzl")
        self.press("rb", "start")
        c.on_sup({"reply_to": "github_search", "query": "puzzle", "ok": True, "games": []})
        self.assertTrue(c.search_field)
        self.assertFalse(c.editing_search)

    def test_catalog_selection_keeps_identity_after_library_overlay_and_retires_stale_tile(self):
        gid = "github:studio/arcade/hop"
        identity = {"repo_id": 22, "owner_id": 44}
        c = self.connect(games=[game(gid, "Hop", tag="v1")])
        c.on_sup({"reply_to": "github_search", "query": "", "ok": True, "catalog_generation": 20,
                  "games": [game(gid, "Hop", "not_installed", catalog_identity=identity)]})
        self.press("down", "confirm")
        self.assertEqual((c.page, c.page_rec["state"]), (gid, "installed"))
        for cmd in ("game", "check_update", "download", "update"):
            c.send_game_cmd(cmd, gid)
            self.assertEqual(self.sup.last(cmd)["catalog_identity"], identity)
        c.on_sup({"reply_to": "game", "ok": False, "id": gid, "request_id": c.page_request,
                  "error": "catalog_mismatch"})
        self.assertEqual((c.screen, c.discover), ("shelves", []))
        self.assertTrue(c.known(gid))
        c.to_home()
        c.open_game(gid)
        self.assertNotIn("catalog_identity", self.sup.last("game"))

    def test_mismatched_download_does_not_follow_the_game_into_direct_lookup(self):
        c = self.connect(games=[])
        gid = "github:studio/arcade/hop"
        c.open_game(gid, catalog_identity={"repo_id": 22, "owner_id": 44})
        c.on_sup({"event": "download", "id": gid, "state": "downloading"})
        c.on_sup({"event": "download", "id": gid, "state": "failed",
                  "error": {"kind": "catalog_mismatch"}})
        self.assertNotIn(gid, c.downloads)
        self.assertNotEqual(c.screen, "game")
        c.open_game(gid)
        self.assertNotIn("catalog_identity", self.sup.last("game"))
        c.catalog_generation = 25
        c.on_sup_down()
        self.assertEqual(c.catalog_generation, 0)

    def test_catalog_change_reloads_discover_and_current_keywords_once_but_leaves_direct_queries_alone(self):
        c = self.connect(games=[])
        c.start_search()
        c.type_text("hop")
        self.press("start")
        for generation in (21, 22):
            c.on_sup({"event": "catalog_changed", "catalog_generation": generation})
        for query in ("", "hop"):
            c.on_sup({"reply_to": "github_search", "query": query, "ok": True, "catalog_generation": 20,
                      "games": [game("github:studio/arcade/hop", "Hop")]})
        self.assertEqual((c.discover, c.search_results), ([], []))
        self.assertEqual([m["query"] for m in self.sup.sent if m["cmd"] == "github_search"], ["", "hop", "", "hop"])
        for query in ("", "hop"):
            c.on_sup({"reply_to": "github_search", "query": query, "ok": True, "catalog_generation": 22,
                      "games": []})
        self.assertFalse(c.search_pending)
        self.assertIn("catalog", c.search_status)
        c.start_search(repo=True)
        c.type_text("studio/arcade", paste=True)
        self.press("start")
        c.on_sup({"reply_to": "github_search", "query": "studio/arcade", "ok": True,
                  "games": [game("github:studio/arcade/hop", "Hop")]})
        c.on_sup({"event": "catalog_changed", "catalog_generation": 23})
        self.assertEqual(c.search_pending, {""})
        self.assertEqual(c.search_results[0]["name"], "Hop")

    def test_cover_requests_are_bounded_deduplicated_and_tied_to_the_ref(self):
        c = self.connect(games=[])
        rows = [(("game", f"github:studio/arcade/game{i}"), {"id": f"github:studio/arcade/game{i}", "cover_ref": "main"})
                for i in range(6)]
        for _ in range(2):
            c.cards(rows, covers_visible=True)
        self.assertEqual(len(c.cover_pending), 4)
        self.assertEqual(self.sup.cmds().count("github_cover"), 4)
        gid = rows[0][1]["id"]
        c.on_sup({"reply_to": "github_cover", "id": gid, "ref": "main", "ok": True, "cover_file": None})
        self.assertNotIn("image", c.cards(rows, covers_visible=True)[0]["cover"])
        self.assertEqual(self.sup.cmds().count("github_cover"), 5)
        c.on_sup({"reply_to": "github_cover", "id": gid, "ref": "stale", "ok": True, "cover_file": "/tmp/old"})
        self.assertNotIn((gid, "stale"), c.cover_cache)

    def test_only_the_current_query_changes_results(self):
        c = self.connect(games=[])
        c.start_search()
        for query in ("puzzle", "platform"):
            c.search_keys.text = query
            c.submit_search()
        c.on_sup({"reply_to": "github_search", "query": "platform", "ok": True,
                  "games": [{"id": "github:dev/stairs/stairs"}]})
        c.on_sup({"reply_to": "github_search", "query": "puzzle", "ok": True,
                  "games": [{"id": "github:dev/blocks/blocks"}]})
        self.assertEqual([row["id"] for row in c.search_results], ["github:dev/stairs/stairs"])
        c.on_sup({"reply_to": "github_search", "query": "", "ok": False, "detail": "GitHub is offline."})
        self.assertEqual(c.discover_status, "GitHub is offline.")
        self.assertEqual(c.search_status, "")


class DeveloperSupport(Base):
    gid = "github:alice/arcade/pong"

    def setUp(self):
        super().setUp()
        self.record = game(self.gid, "Pong", tag="v1")
        self.connect(games=[self.record])
        self.c.wall_clock = self.clock
        self.c.open_game(self.gid)
        self.link = {"url": "https://alice.example/tip?game=pong#thanks", "host": "alice.example",
                     "expires_at": int(self.clock()) + 10}

    def reply(self, value, **fields):
        self.c.on_sup({"reply_to": "game", "id": self.gid, "request_id": self.c.page_request,
                       "catalog_generation": 10, "ok": True, "game": self.record, "support": value, **fields})

    def show(self):
        self.reply(self.link)
        self.press("down", "confirm")
        self.assertEqual(self.c.dialog_view()["kind"], "support")

    def test_late_link_preserves_focus_and_stays_out_of_the_library(self):
        c = self.c
        self.press("right")
        self.reply(self.link)
        self.assertEqual(c.page_actions()[c.page_index()][1], "details")
        self.assertEqual(c.page_index(), 1)
        self.assertNotIn("support", c.page_rec)
        self.assertNotIn("support", c.games[0])
        self.press("left", "down", "confirm")
        self.assertEqual(c.dialog_view()["qr"], qr.encode(self.link["url"]))
        self.press("confirm")
        self.assertEqual(c.page_sel, "support")
        self.assertEqual(c.dialog_view(), {})
        self.press("confirm")
        c.prompt = {"name": "Pad"}
        self.assertEqual(c.dialog_view()["kind"], "prompt")
        self.press("back")
        self.assertEqual(c.dialog_view()["kind"], "support")
        self.press("back")
        self.assertEqual((c.screen, c.page_sel), ("game", "support"))

    def test_expiry_closes_dialog_and_returns_to_primary_without_launching(self):
        self.show()
        self.advance(9)
        self.assertTrue(self.c.support_open)
        self.advance(1)
        self.assertEqual(self.c.dialog_view(), {})
        self.assertEqual(self.c.page_index(), 0)
        self.assertIsNone(self.c.launch_cmd)
        self.assertNotIn(("Support developer", "support"), self.c.page_actions())

    def test_clock_change_checked_at_activation_and_wake(self):
        c = self.c
        self.reply(self.link)
        self.press("down")
        self.clock.t += 10
        self.press("confirm")
        self.assertIsNone(c.page_support)
        self.assertIsNone(c.launch_cmd)
        self.link["expires_at"] += 10
        self.show()
        c.sleep = "off"
        self.clock.t -= 5
        c.wake("pad", "confirm")
        self.assertEqual(c.dialog_view(), {})
        self.assertIsNone(c.page_support)

    def test_hardware_resume_checks_expiry_even_when_the_screen_did_not_sleep(self):
        self.show()
        self.assertEqual(self.c.sleep, "awake")
        self.clock.t += 10
        self.c.on_resume()
        self.assertEqual(self.c.dialog_view(), {})
        self.assertIsNone(self.c.page_support)

    def test_sleep_stops_timer_and_wake_checks_expiry_before_redrawing(self):
        self.show()
        c = self.c
        c.go_dark("off", 300)
        self.advance(2)
        self.assertFalse(c.support_timer)
        c.wake("pad", "confirm")
        self.assertTrue(c.support_timer)
        c.go_dark("off", 300)
        self.advance(2)
        self.clock.t += 6
        c.on_resume()
        self.assertEqual(c.dialog_view(), {})
        self.assertIsNone(c.page_support)

    def test_resuming_another_game_with_home_closes_the_modal_immediately(self):
        c = self.c
        c.state, c.game = "paused", "dev:other"
        self.show()
        self.press("home")
        self.assertFalse(c.support_open)
        c.on_sup({"reply_to": "resume", "ok": False})
        self.assertEqual(c.dialog_view(), {})
        self.press("confirm")
        self.assertTrue(c.support_open)
        c.on_input({"event": "press", "action": "home", "slot": 0, "sent": "resume"})
        self.assertFalse(c.support_open)

    def test_external_game_closes_modal_and_pauses_timer_until_return(self):
        self.show()
        c = self.c
        c.on_sup({"event": "state", "state": "launching", "game": "dev:other"})
        self.assertFalse(c.support_open)
        c.on_sup({"event": "state", "state": "running", "game": "dev:other"})
        self.advance(2)
        self.assertFalse(c.support_timer)
        c.on_sup({"event": "state", "state": "idle"})
        self.assertTrue(c.support_timer)
        self.assertEqual(c.dialog_view(), {})
        self.press("confirm")
        self.assertTrue(c.support_open)
        c.on_sup({"event": "state", "state": "running", "game": self.gid})
        self.assertFalse(c.support_open)
        self.clock.t += 10
        c.on_sup({"event": "state", "state": "idle"})
        self.assertIsNone(c.page_support)

    def test_changed_link_needs_a_new_press_and_null_or_missing_clears_it(self):
        self.show()
        c = self.c
        c.send_game_cmd("game", self.gid)
        self.reply({**self.link, "url": "https://alice.example/new"})
        self.assertEqual(c.dialog_view(), {})
        self.press("confirm")
        self.assertEqual(c.dialog_view()["qr"], qr.encode("https://alice.example/new"))
        self.reply(None)
        self.assertFalse(c.support_open)
        self.show()
        c.on_sup({"reply_to": "game", "id": self.gid, "game": self.record, "ok": True})
        self.assertIsNone(c.page_support)

    def test_expired_malformed_or_mismatched_sidecar_cannot_display_a_qr(self):
        for fields in ({"url": "http://alice.example"}, {"url": "https://alice.example@elsewhere.example"},
                       {"url": "https://alice.example/" + "x" * 460}, {"host": "other.example"},
                       {"url": "https://alice.example:0/", "host": "alice.example:0"},
                       {"url": "https://faß.example/", "host": "fass.example"},
                       {"expires_at": "forever"}, {"expires_at": int(self.clock())}):
            self.reply({**self.link, **fields})
            self.assertIsNone(self.c.page_support)
        for request_id in (True, float(self.c.page_request)):
            self.reply(self.link, request_id=request_id)
            self.assertIsNone(self.c.page_support)
        self.reply(self.link, game=game("github:someone/else/other", "Other"))
        self.assertIsNone(self.c.page_support)

    def test_catalog_revocation_and_new_page_supersede_outstanding_replies(self):
        self.show()
        c = self.c
        old = c.page_request
        c.on_sup({"event": "catalog_changed", "catalog_generation": 11})
        self.assertFalse(c.support_open)
        self.reply(None, catalog_generation=11)
        self.reply(self.link, request_id=old)
        self.reply(self.link, request_id=c.page_request)
        self.assertIsNone(c.page_support)
        old = c.page_request
        c.close_game()
        c.open_game(self.gid)
        self.reply(self.link, catalog_generation=11, request_id=old)
        self.assertIsNone(c.page_support)
        self.reply(self.link, catalog_generation=11)
        self.assertTrue(c.page_support)
        c.on_sup_down()
        self.assertIsNone(c.page_support)

    def test_support_does_not_change_shortcuts_paused_game_or_downloads(self):
        c = self.c
        self.reply(self.link)
        c.state, c.game = "paused", self.gid
        self.assertEqual(c.page_actions(), [("Resume", "resume"), ("Details", "details"), ("Close game", "close")])
        c.state, c.game = "idle", None
        c.on_sup({"event": "download", "id": self.gid, "state": "downloading"})
        self.assertEqual(c.page_actions(), [("Details", "details")])
        self.assertIsNone(c.page_support)


class APlays(Base):
    """A on a game: installed, it starts; not installed, it downloads; can't
    be played (or downloading), Game info."""

    def at(self, gid, **kw):
        c = self.connect(**kw)
        c.row_key = ("game", gid)
        return c

    def test_installed_starts(self):
        c = self.at("a1")
        self.press("confirm")
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "a1"})
        self.assertEqual(c.look(), "clear")
        self.assertEqual(self.kinds("tile_press")[-1], {"kind": "tile_press", "id": "a1", "state": "installed",
                                                         "blocked": False})

    def test_install_from_game_page(self):
        c = self.at("b2")
        self.press("confirm")
        self.assertEqual(c.screen, "game")
        self.press("confirm")
        self.assertEqual(self.sup.last("download"), {"cmd": "download", "id": "b2"})
        self.press("back")
        c.on_sup({"event": "download", "id": "b2", "state": "downloading", "got": 35, "total": 100})
        t = next(t for t in c.all_tiles() if t["key"] == "game:b2")
        self.assertEqual((t["badge"], t["brief"], t["progress"]), ("Downloading 35%", "", 0.35))
        c.on_sup({"event": "download", "id": "b2", "state": "installed"})
        self.assertEqual(c.toasts_said[-1], "Beta is ready to play.")


    def test_a_refused_download_says_why(self):
        c = self.at("b2")
        self.press("confirm")
        c.on_sup({"reply_to": "download", "ok": False, "error": "busy", "busy": "c3"})
        self.assertEqual(c.toasts_said[-1], "Gamma is downloading. Wait for it to finish.")

    def test_cant_be_played_opens_game_info(self):
        c = self.at("u6", games=GAMES + [game("u6", "Upsilon", state="unplayable", last_played=NOW,
                                              unplayable={"reason": "runtime_unsupported"})])
        t = next(t for t in c.all_tiles() if t["key"] == "game:u6")
        self.assertEqual((t["badge"], t["tone"]), ("Can't be played", "coral"))
        self.press("confirm")
        self.assertEqual((c.screen, c.page), ("game", "u6"))
        self.assertEqual(c.page_status_view()["status"], lib.UNPLAYABLE["runtime_unsupported"])
        self.assertIsNone(c.launch_cmd)

    def test_downloading_opens_game_info(self):
        c = self.at("c3")
        self.press("confirm")
        self.assertEqual((c.screen, c.page), ("game", "c3"))

    def test_no_supervisor_no_launch(self):
        c = self.at("a1")
        self.sup.up = False
        self.press("confirm")
        self.assertIsNone(c.launch_cmd)
        self.assertEqual(c.toasts_said[-1], "The console isn't answering. Try again in a moment.")

    def test_a_game_that_keeps_failing(self):
        """Blocked by the supervisor: A opens Game info, which says so and
        has Play anyway, which resets the count."""
        c = self.at("a1")
        c.on_sup({"event": "rejected", "game": "a1", "reason": "repeated_failures"})
        self.assertEqual(c.toasts_said[-1], "Alpha keeps failing. Choose Play anyway to try again.")
        self.press("confirm")
        self.assertEqual((c.screen, c.page_view()["actions"][0]), ("game", "Play anyway"))
        self.assertIn("blocked", c.page_status_view()["status"])
        self.press("confirm")
        self.assertEqual(self.sup.cmds()[-1], "reset_failures")
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "a1"})


class GameShortcuts(Base):
    """Start (+, Menu, Options) opens Game info directly; X on a suspended
    game asks to close it."""

    console_class = LauncherMenus

    def open(self, gid, **kw):
        c = self.connect(**kw)
        c.row_key = ("game", gid)
        self.press("start")
        return c

    def test_start_pins_target_key_across_library_reorder(self):
        g_list = [game(f"g{i}", f"Game {i}", last_played=1000 - i) for i in range(8)]
        c = self.connect(games=g_list)
        # Without moving from index 0, row_key is None until Game info opens on g0.
        self.assertIsNone(c.row_key)
        c.press("start", "pad0")
        self.assertEqual((c.screen, c.page), ("game", "g0"))
        reordered = [
            game("g2", "Game 2", last_played=2000),
            game("g0", "Game 0", last_played=1000),
            game("g1", "Game 1", last_played=999),
        ] + g_list[3:]
        c.on_sup({"reply_to": "library", "ok": True, "games": reordered})
        c.press("back", "pad0")
        self.assertEqual((c.screen, c.home_view()["browse"]["rows"][0]["index"]), ("home", 1))

        # Same on All games.
        c.open_all()
        c.press("start", "pad0")  # open Game info on first tile (g2)
        self.assertEqual((c.screen, c.page), ("game", "g2"))
        reordered2 = [
            game(f"g{i}", f"Game {i}", last_played=3000 - i) for i in range(3, 8)
        ] + [
            game("g2", "Game 2", last_played=2000),
            game("g0", "Game 0", last_played=1000),
            game("g1", "Game 1", last_played=999),
        ]
        c.on_sup({"reply_to": "library", "ok": True, "games": reordered2})
        c.press("back", "pad0")
        self.assertEqual((c.screen, c.all_view()["focus"]), ("all", 5))

    def test_library_shelf_opens_game_info_and_uninstalls(self):
        c = self.connect()
        self.press("down")
        c.item_index = keys(c.entries(c.shelf)).index(("game", "a1"))
        browse = c.home_view()["browse"]
        self.assertEqual((c.screen, browse["rows"][c.shelf]["title"]), ("shelves", "Library"))
        self.assertIn("info", browse["hint"])
        self.press("start")
        self.assertEqual((c.screen, c.page), ("game", "a1"))
        self.assertEqual(c.page_view()["actions"], ["Play", "Details", "Uninstall"])
        self.press("down", "confirm")
        self.assertEqual(c.dialog_view()["title"], "Uninstall Alpha?")
        self.press("left", "confirm")
        self.assertEqual(self.sup.last("remove"), {"cmd": "remove", "id": "a1"})
        c.on_sup({"reply_to": "remove", "ok": True, "save_kept": True})
        self.assertEqual(c.screen, "shelves")
        self.assertNotIn(("game", "a1"), keys(c.entries(c.shelf)))

    def test_discover_shelf_opens_game_info_without_redundant_hint(self):
        c = self.connect()
        c.discover = [game("a1", "Alpha")]
        self.press("down", "down")
        browse = c.home_view()["browse"]
        self.assertEqual(browse["rows"][browse["current"]]["title"], "Discover")
        self.assertNotIn("info", browse["hint"])
        self.assertNotIn("close", browse["hint"])
        self.press("start")
        self.assertEqual((c.screen, c.page), ("game", "a1"))

    def test_delete_from_game_info_asks_first_on_cancel(self):
        """Uninstall asks, with the focus on Cancel: A there,
        or B, keeps the game; left, then A, deletes it, cart and all, and
        the save stays (the supervisor's remove)."""
        c = self.open("a1")
        self.press("down", "confirm")  # Uninstall on Overview
        d = c.dialog_view()
        self.assertEqual((d["kind"], d["title"], d["yes"], d["no"], d["focus"]),
                         ("confirm", "Uninstall Alpha?", "Uninstall", "Cancel", "no"))
        self.assertEqual(d["body"], "Saved games are kept. You can install it again later.")
        self.press("confirm")
        self.assertEqual(c.dialog_view(), {}, "A on Cancel")
        self.press("confirm", "back")
        self.assertEqual(c.dialog_view(), {}, "B")
        self.assertNotIn("remove", self.sup.cmds())
        self.press("confirm", "left")
        self.assertEqual(c.dialog_view()["focus"], "yes")
        self.assertEqual(self.kinds("focus_moved")[-1], {"kind": "focus_moved", "screen": "dialog",
                                                        "from": "no", "to": "yes"})
        self.press("confirm")
        self.assertEqual(self.sup.last("remove"), {"cmd": "remove", "id": "a1"})
        self.assertTrue(self.kinds("remove_press"))
        c.on_sup({"reply_to": "remove", "ok": True, "save_kept": True})
        self.assertEqual(c.screen, "home")
        self.assertNotIn(("game", "a1"), keys(c.row_items()))
        self.assertEqual(c.toasts_said[-1], "Uninstalled Alpha. Its save data is kept.")

    def test_game_info_and_back(self):
        c = self.open("a1")
        self.assertEqual((c.screen, c.page), ("game", "a1"))
        self.assertEqual(self.sup.last("game"), {"cmd": "game", "id": "a1", "request_id": c.page_request})
        self.press("back")
        self.assertEqual((c.screen, c.row_items()[c.row_index()][0]), ("home", ("game", "a1")))

    def test_a_removed_game_closes_its_game_info(self):
        c = self.open("a1")
        c.pending.setdefault("remove", []).append("a1")
        c.on_sup({"reply_to": "remove", "ok": True, "save_kept": False})
        self.assertEqual((c.screen, c.page), ("home", None))

    def test_start_does_nothing_on_non_game_tiles(self):
        c = self.connect()
        c.row_key = ("all",)
        self.press("start")
        self.assertEqual((c.screen, c.page), ("home", None))
        c.open_all()
        c.all_key = ("repo",)
        self.assertNotIn("info", c.all_view()["hint"])
        self.press("start")
        self.assertEqual((c.screen, c.page), ("all", None))


class AllGames(Base):
    """All games: every game as a grid six across, then Add a game."""

    console_class = LauncherMenus

    def open(self, n=9, **kw):
        games = [game(f"g{i}", f"Game {i}", last_played=NOW - i) for i in range(n)]
        c = self.connect(games=games, **kw)
        c.row_key = ("all",)
        self.press("confirm")
        self.assertEqual((c.screen, c.all_index()), ("all", 0))
        return c

    def test_the_grid_moves(self):
        c = self.open()  # 9 games and Add a game: rows of six and four
        self.press("left", "up")
        self.assertEqual((c.bar, c.browsing_tabs), ("library", True))
        self.press("down")
        self.assertEqual(c.all_index(), 0)
        self.press("right", "right", "down")
        self.assertEqual(c.all_index(), 2 + COLS)
        self.press("down")
        self.assertEqual(c.all_index(), 2 + COLS, "no row below")
        self.press("up", "right", "right", "right", "right")
        self.assertEqual(c.all_index(), 6, "into the next row")
        moved = self.kinds("focus_moved")[-1]
        self.assertEqual((moved["screen"], moved["from"], moved["to"]), ("all", 5, 6))

    def test_down_onto_a_short_last_row(self):
        c = self.open()
        self.press("right", "right", "right", "right", "right", "down")
        self.assertEqual(c.all_items()[c.all_index()][0], ("repo",), "the last tile, under the end of the row")

    def test_two_rows_show_and_it_scrolls_a_row_at_a_time(self):
        c = self.open(n=20)
        self.assertEqual(c.all_view()["row"], 0)
        self.press("down", "down")
        self.assertEqual((c.all_index(), c.all_view()["row"]), (12, 1))
        self.press("down")
        self.assertEqual(c.all_view()["row"], 2)
        self.press("up")
        self.assertEqual(c.all_view()["row"], 2)
        self.press("up", "up")
        self.assertEqual(c.all_view()["row"], 0)

    def test_b_goes_back_to_its_tile(self):
        c = self.open()
        self.press("right", "back")
        self.assertEqual((c.screen, c.row_items()[c.row_index()][0]), ("home", ("all",)))
        self.press("confirm")
        self.assertEqual(c.all_index(), 0, "it opens on the first game")

    def test_a_plays_and_start_opens_game_info(self):
        c = self.open()
        self.press("right")
        self.assertEqual(c.all_view()["hint"]["label"], "Play Game 1")
        self.assertIn("info", c.all_view()["hint"])
        self.press("start")
        self.assertEqual((c.screen, c.page), ("game", "g1"))
        self.press("back")
        self.assertEqual((c.screen, c.all_index()), ("all", 1))
        self.press("confirm")
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "g1"})

    def test_add_a_game_and_back(self):
        c = self.open()
        self.press("down", "right", "right", "right", "confirm")
        self.assertEqual(c.screen, "search")
        self.press("back")
        self.assertEqual((c.screen, c.all_items()[c.all_index()][0]), ("all", ("repo",)))


class GameInfo(Base):
    """Game info: what A on its tile does first, then Delete and Clear
    save data; the facts the record has, no others; B goes back."""

    def open(self, gid, games=GAMES, **kw):
        c = self.connect(games=games, **kw)
        c.row_key = ("game", gid)
        c.open_game(gid)
        self.assertEqual((c.screen, c.page), ("game", gid))
        expected = {"cmd": "game", "id": gid, "request_id": c.page_request}
        self.assertEqual(self.sup.last("game"), expected)
        return c

    def test_restored_failure_offers_retry_and_preserves_the_previous_install(self):
        gid = "github:studio/orbit/orbit"
        installed = game(gid, "Orbit", tag="1.0")
        c = self.open(gid, [installed])
        failure = {"id": gid, "state": "failed", "updating": True,
                   "error": {"kind": "rate_limited", "detail": "Try again at 10:00."}}
        c.on_sup({"reply_to": "library", "ok": True, "games": [installed], "downloads": {gid: failure}})
        self.assertEqual(self.labels(), ["Play", "Details", "Update", "Uninstall"])
        self.assertEqual(c.page_status_view()["tone"], "bad")
        self.open_details()
        self.assertEqual(c.page_status_view()["detail"], "Try again at 10:00.")
        self.assertEqual(self.labels()[0], "Update")
        c.on_sup({"event": "download", "id": gid, "state": "downloading",
                  "updating": True, "got": 30, "total": 100, "rate": 10})
        self.assertEqual(c.page_status_view()["progress"], 0.3)
        c.on_sup({"event": "download", "id": gid, "state": "verifying", "updating": True})
        self.assertEqual(c.page_status_view()["status"], "Checking the update...")

    def test_unowned_failed_install_survives_reconnect(self):
        gid = "github:studio/orbit/orbit"
        c = self.connect(games=[])
        c.on_sup({"reply_to": "library", "ok": True, "games": [], "downloads": {
            gid: {"id": gid, "state": "failed", "error": {"kind": "bad_archive", "detail": "Invalid release."}}}})
        self.assertTrue(c.empty_library())
        c.open_game(gid)
        self.assertEqual(self.labels(), ["Install", "Details"])
        self.open_details()
        self.assertEqual(c.page_status_view()["detail"], "Invalid release.")
        self.assertEqual(self.labels(), ["Install"])

    def test_action_replies_update_both_the_game_page_and_its_library_record(self):
        c = self.open("a1")
        c.on_sup({"reply_to": "game", "ok": True,
                  "game": game("a1", "Alpha", has_save=True, has_data=True, internet=True)})
        c.ask_confirm("remove", "a1")
        self.assertIn("Downloaded content", c.dialog_view()["body"])
        c.confirm = None
        for cmd in ("clear_data", "clear_save", "set_internet"):
            c.on_sup({"reply_to": cmd, "id": "a1", "ok": True, "internet": False})
        for rec in (c.page_rec, next(row for row in c.games if row["id"] == "a1")):
            self.assertFalse(rec["has_save"] or rec["has_data"] or rec["internet"])

    def test_out_of_order_game_replies_only_update_the_requested_page(self):
        c = self.open("a1")
        c.close_game()
        c.open_game("b2")
        c.on_sup({"reply_to": "game", "id": "b2", "ok": True, "game": dict(GAMES[1])})
        c.on_sup({"reply_to": "game", "id": "a1", "ok": False, "error": "no_such_game"})
        self.assertEqual((c.screen, c.page), ("game", "b2"))
        self.assertEqual(c.pending["game"], [])

    def test_in_progress_install_survives_interim_library_replies(self):
        c = self.open("b2")
        c.on_sup({"event": "download", "id": "b2", "state": "downloading"})
        c.on_sup({"reply_to": "library", "ok": True, "games": GAMES})
        c.on_sup({"reply_to": "game", "id": "b2", "ok": True, "game": dict(GAMES[1])})
        self.assertEqual(c.page_actions(), [("Details", "details")])
        c.on_sup({"event": "download", "id": "b2", "state": "failed",
                  "error": {"detail": "Release download failed."}})
        self.assertEqual(c.toasts_said[-1], "Release download failed.")

    def labels(self):
        return [a[0] for a in self.c.page_actions()]

    def focused(self):
        return self.labels()[self.c.page_index()]

    def test_details_round_trip_keeps_the_game_and_focus(self):
        c = self.open("a1")
        self.assertFalse(c.page_view()["details"])
        self.assertEqual(self.labels(), ["Play", "Details", "Uninstall"])
        self.assertFalse(c.page_status_view()["status"])
        self.open_details()
        self.assertEqual(self.focused(), "Check for update")
        self.press("down", "rb", "back")
        self.assertEqual((c.screen, c.page, self.focused()), ("game", "a1", "Details"))
        self.assertFalse(c.page_details)
        self.assertEqual(c.detail_page, 0)
        self.press("confirm")
        self.assertTrue(c.page_details)
        self.assertEqual(self.focused(), "Check for update")
        self.press("back", "back")
        self.assertEqual(c.screen, "home")

    def test_the_page_says_what_the_record_says(self):
        c = self.open("a1")
        c.on_sup({"reply_to": "game", "ok": True, "game": game(
            "a1", "Alpha", version="1.2", size=5_000_000, players=2,
            save={"state": "saved", "last_saved": None}, has_save=True)})
        self.open_details()
        v, st = c.page_view(), c.page_status_view()
        self.assertEqual((v["name"], st["status"], st["tone"], st["icon"]), ("Alpha", "Ready to play.", "ok", ""))
        self.assertEqual([(f["label"], f["value"]) for f in v["facts"]], [
            ("Installed release", "1.2"), ("Size", "5.0 MB"), ("Players", "Up to 2 players"),
            ("Save data", "On this console")])
        self.assertEqual(v["actions"], ["Check for update", "Clear save data", "Uninstall"])
        self.assertEqual(v["focus"], 0)
        self.assertEqual(st["progress"], -2.0)

    def test_facts_it_doesnt_have_are_left_out(self):
        """A failed download may still have no catalog or manifest data."""
        c = self.open("d4")
        self.assertFalse(c.page_view()["description"])
        self.open_details()
        v, st = c.page_view(), c.page_status_view()
        self.assertEqual((st["status"], st["detail"], st["icon"]), (lib.ERRORS["not_found"], "HTTP 404", "bad"))
        self.assertEqual([fact["label"] for fact in v["facts"]], ["Last played"])
        self.assertEqual(v["actions"], ["Install"])
        c.page_rec = game("d4", "Delta", players=None, version=None, size=1000, state="installed",
                          validation={}, save={"state": "none"}, url="")
        self.assertEqual([f["label"] for f in c.page_view()["facts"]], ["Size"])

    def test_play(self):
        c = self.open("a1")
        self.press("confirm")
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "a1"})
        self.assertEqual(self.kinds("play_press")[-1]["id"], "a1")

    def test_internet_toggle_keeps_focus_and_shows_the_saved_setting(self):
        c = self.open("a1")
        rec = game("a1", "Alpha", internet=True)
        c.on_sup({"reply_to": "game", "ok": True, "game": rec})
        self.assertIn({"label": "Internet", "value": "Allowed"}, c.page_view()["facts"])
        self.open_details()
        self.press("down", "confirm")
        self.assertEqual(self.sup.last("set_internet"), {"cmd": "set_internet", "id": "a1", "enabled": False})
        c.on_sup({"reply_to": "set_internet", "ok": True})
        c.on_sup({"reply_to": "game", "ok": True, "game": {**rec, "internet": False}})
        self.assertEqual(self.focused(), "Allow internet")
        self.assertIn({"label": "Internet", "value": "Blocked"}, c.page_view()["facts"])
        self.press("confirm")
        self.assertEqual(self.sup.last("set_internet")["enabled"], True)
        c.on_sup({"reply_to": "set_internet", "ok": False, "error": "running"})
        self.assertEqual(c.toasts_said[-1], "Close the game first.")
        self.assertEqual(self.focused(), "Allow internet")

    def test_clear_downloaded_data_after_quota_exit(self):
        c = self.open("a1")
        rec = game("a1", "Alpha", data_bytes=2_000_000, has_data=True, has_save=True)
        c.on_sup({"reply_to": "game", "ok": True, "game": rec})
        c.on_ended({"game": "a1", "reason": "data_too_large"})
        self.assertIn("Clear downloaded data", c.toasts_said[-1])
        self.assertIn({"label": "Downloads", "value": "2.0 MB"}, c.page_view()["facts"])
        # An entry-count limit can be exceeded entirely by zero-byte files.
        c.on_sup({"reply_to": "game", "ok": True, "game": {**rec, "data_bytes": 0}})
        self.open_details()
        self.press("down", "down", "confirm")
        self.assertEqual(c.dialog_view()["focus"], "no")
        self.assertIn("every player", c.dialog_view()["body"])
        self.press("confirm")
        self.assertIsNone(self.sup.last("clear_data"))
        self.press("confirm", "left", "confirm")
        self.assertEqual(self.sup.last("clear_data"), {"cmd": "clear_data", "id": "a1"})
        c.on_sup({"reply_to": "clear_data", "ok": True})
        self.assertNotIn("Clear downloaded data", self.labels())
        self.assertIn("Clear save data", self.labels())


    def test_up_and_down_no_wrap(self):
        c = self.open("a1")
        c.on_sup({"reply_to": "game", "ok": True, "game": game("a1", "Alpha", has_save=True,
                                                               save={"state": "saved"})})
        self.press("up")
        self.assertEqual(self.focused(), "Play")
        self.open_details()
        self.press("down", "down", "down", "down", "left", "right")
        self.assertEqual(self.focused(), "Uninstall")
        self.assertEqual([(m["from"], m["to"]) for m in self.kinds("focus_moved") if m["screen"] == "game"],
                         [(0, 1), (0, 1), (1, 2)])

    def test_progress(self):
        c = self.open("c3")
        c.on_sup({"event": "download", "id": "c3", "state": "connecting"})
        self.assertEqual(c.page_status_view()["progress"], -1.0)
        c.on_sup({"event": "download", "id": "c3", "state": "downloading", "got": 10, "total": 100})
        page = c.page_view()
        c.on_sup({"event": "download", "id": "c3", "state": "downloading", "got": 25, "total": 100})
        self.assertEqual(c.page_status_view()["progress"], 0.25)
        self.assertEqual(c.page_status_view()["status"], "Downloading 25%")
        self.assertEqual(c.page_view(), page, "progress alone leaves the rest of the page as it was")
        self.assertEqual(next(t for t in c.all_tiles() if t["key"] == "game:c3")["progress"], 0.25)

    def test_clear_save_data_asks_first(self):
        c = self.open("a1")
        c.on_sup({"reply_to": "game", "ok": True, "game": game("a1", "Alpha", has_save=True,
                                                               save={"state": "saved"})})
        self.open_details()
        self.press("down")
        self.assertEqual(self.focused(), "Clear save data")
        self.press("confirm")
        d = c.dialog_view()
        self.assertEqual((d["title"], d["yes"], d["focus"]), ("Clear the save data for Alpha?", "Clear save data", "no"))
        self.press("left", "confirm")
        self.assertEqual(self.sup.last("clear_save"), {"cmd": "clear_save", "id": "a1"})
        c.on_sup({"reply_to": "clear_save", "ok": True})
        self.assertEqual((c.page_view()["actions"], c.toasts_said[-1]),
                         (["Check for update", "Uninstall"], "Save data cleared."))
        self.assertEqual({f["label"]: f["value"] for f in c.page_view()["facts"]}["Save data"], "Cleared")
        self.assertEqual(self.focused(), "Uninstall", "the focus stays where it was")


    def test_delete_asks_first_then_closes_it(self):
        c = self.open("a1")
        self.open_details()
        self.press("down", "confirm")
        self.assertEqual((c.dialog_view()["title"], c.dialog_view()["focus"]), ("Uninstall Alpha?", "no"))
        self.press("confirm")
        self.assertEqual((c.dialog_view(), c.screen), ({}, "game"), "A on Cancel keeps it")
        self.assertNotIn("remove", self.sup.cmds())
        self.press("confirm", "left", "confirm")
        self.assertEqual(self.sup.last("remove"), {"cmd": "remove", "id": "a1"})
        c.on_sup({"reply_to": "remove", "ok": True, "save_kept": False})
        self.assertEqual(c.screen, "home")
        self.assertEqual(c.toasts_said[-1], "Uninstalled Alpha.")


    def test_resume_on_the_suspended_game(self):
        c = self.open("a1", state="running")
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        c.open_game("a1")
        self.assertEqual(c.page_status_view(), {})
        self.assertEqual(self.labels(), ["Resume", "Details", "Close game"])
        self.press("confirm")
        self.assertEqual(self.sup.last("resume")["cmd"], "resume")
        self.assertEqual(self.kinds("resume_press")[-1]["source"], "game_info")
        self.assertEqual(c.look(), "clear")

    def test_play_while_another_is_suspended_asks_first(self):
        c = self.open("e5", games=GAMES + [game("e5", "Epsilon")], state="running")
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        c.open_game("e5")
        self.assertEqual(self.labels()[0], "Play")
        self.press("confirm")
        self.assertEqual(c.dialog_view()["title"], "Close Alpha and start Epsilon?")
        self.assertIsNone(c.launch_cmd)

    def test_a_game_that_left_the_library_closes_its_page(self):
        c = self.open("a1")
        c.on_sup({"reply_to": "game", "ok": False, "error": "no_such_game"})
        self.assertEqual(c.screen, "home")
        self.assertEqual(c.toasts_said[-1], "That game isn't in the library anymore.")

    def test_check_update_and_apply_update_flow(self):
        c = self.open("a1")
        self.open_details()
        self.assertEqual(self.labels(), ["Check for update", "Uninstall"])
        self.press("confirm")
        self.assertEqual(self.sup.last("check_update"), {"cmd": "check_update", "id": "a1"})
        c.on_sup({"reply_to": "check_update", "ok": True})
        c.on_sup({"event": "update_check", "id": "a1", "state": "checking",
                  "update": {"state": "checking", "phase": "check"}})
        self.assertEqual(c.page_status_view()["status"], "Checking for updates...")

        avail = {"state": "available", "version": "2.0.0", "size": 4_000_000}
        c.on_sup({"event": "update_check", "id": "a1", "state": "available", "update": avail})
        self.assertEqual(c.page_status_view()["tone"], "accent")
        self.assertEqual(c.page_status_view()["status"], "Update available (2.0.0).")
        self.assertEqual(self.labels(), ["Update", "Uninstall"])

        # Game info overview exposes Update when available.
        self.press("back")
        self.assertEqual(self.labels(), ["Play", "Details", "Update", "Uninstall"])
        self.open_details()

        self.press("confirm")
        self.assertEqual(self.sup.last("update"), {"cmd": "update", "id": "a1"})
        c.on_sup({"event": "download", "id": "a1", "state": "downloading",
                  "got": 1_000_000, "total": 4_000_000, "rate": 1_000_000, "updating": True})
        self.assertEqual(c.page_status_view()["status"], "Updating 1.0 MB of 4.0 MB")
        self.assertEqual(self.labels(), [])
        self.press("back")
        self.assertEqual(self.labels(), ["Details"])

        # Navigating back to home and receiving completion shows Updated toast.
        self.press("back")
        c.on_sup({"event": "download", "id": "a1", "state": "installed",
                  "got": 4_000_000, "total": 4_000_000, "updating": True})
        self.assertEqual(c.toasts_said[-1], "Updated Alpha.")

    def test_older_release_badge_and_actions_across_library_refresh(self):
        installed = game("a1", "Alpha", tag="v2")
        c = self.open("a1", [installed])
        key = ("game", "a1")
        c.on_sup({"event": "update_check", "id": "a1", "update": {
            "state": "available", "version": "v1", "downgrade": True}})
        self.assertEqual(c.tile(key, c.game_rec("a1"))["badge"], "Update available")
        self.assertEqual(c.page_status_view()["status"], "Older release available.")
        self.assertIn("Install older release", self.labels())
        self.open_details()
        self.assertIn("Install older release", self.labels())

        c.close_game()
        c.on_sup({"event": "library_changed"})
        c.on_sup({"reply_to": "library", "ok": True, "games": [dict(installed, update_needed=True)]})
        self.assertEqual(c.tile(key, c.game_rec("a1"))["brief"], "Update")

        c.open_game("a1")
        self.assertIn(("Update", "update"), c.page_actions())
        c.on_sup({"event": "update_check", "id": "a1", "update": {"state": "up_to_date"}})
        self.assertNotIn(("Update", "update"), c.page_actions())
        self.open_details()
        self.assertIn("Check for update", self.labels())
        c.close_game()
        self.assertEqual(c.tile(key, c.game_rec("a1"))["badge"], "")

    def test_offline_summary_replaces_a_previous_live_update_on_the_tile(self):
        c = self.open("a1", [game("a1", "Alpha")])
        c.on_sup({"event": "update_check", "id": "a1", "update": {"state": "available", "version": "v2"}})
        c.on_sup({"reply_to": "game", "id": "a1", "ok": True,
                  "game": game("a1", "Alpha", update_needed=False)})
        c.close_game()
        self.assertEqual(c.tile(("game", "a1"), c.game_rec("a1"))["badge"], "")


class Launching(Base):
    def test_clear_first_then_launch(self):
        c = self.connect()
        self.press("confirm")  # A on Alpha
        self.assertEqual(c.look(), "clear")
        self.assertNotIn("launch", self.sup.cmds())
        self.press("right")  # nothing on screen: ignored
        self.assertEqual(c.row_index(), 0)
        c.send_launch("frame")
        self.assertEqual(self.sup.last("launch"), {"cmd": "launch", "game": "a1"})
        self.assertEqual(self.kinds("launch_sent")[-1]["via"], "frame")
        self.assertEqual(c.look(), "clear")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        c.on_sup({"event": "loaded", "game": "a1", "cart": "a1"})
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.assertEqual((c.look(), c.launch_view()), ("clear", {}))
        self.advance(2)
        self.assertEqual(c.look(), "clear", "a fast start never shows the starting screen")
        self.press("confirm")  # the game owns the pad
        self.assertEqual(self.sup.cmds().count("launch"), 1)
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual((c.look(), c.screen), ("content", "home"))

    def test_a_slow_start_shows_the_starting_screen(self):
        """From a second in. With no hold from the supervisor (here it never
        answers hold_raise), only until the runner has loaded the cart: then
        clear again, before the game's window shows over ours."""
        c = self.connect()
        self.press("confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.advance(0.9)
        self.assertEqual(c.look(), "clear")
        self.advance(0.2)
        self.assertEqual(c.look(), "launching")
        v = c.launch_view()
        self.assertEqual((v["title"], v["name"], v["note"]), ("Starting Alpha...", "Alpha", ""))
        self.assertEqual(v["cover"], covers.cover("a1"))
        self.press("right")  # nothing to choose
        self.assertEqual(c.row_index(), 0)
        self.advance(4)
        self.assertEqual(c.launch_view()["note"], "Some games take a while to start.")
        c.on_sup({"event": "loaded", "game": "a1", "cart": "a1"})
        self.assertEqual((c.look(), c.launch_view()), ("clear", {}))
        self.assertEqual(self.kinds("loaded_seen")[-1]["game"], "a1")
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.assertEqual(c.look(), "clear")

    def test_the_game_waits_below_until_the_window_is_clear(self):
        """A launch asks the supervisor to hold the game's window below ours
        from its first frame. Held, the starting screen stays past "loaded"
        until that frame (a slow cart: seconds), and "cleared" goes once,
        when the backend has frozen on a clear frame."""
        c = self.connect()
        self.press("confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.assertEqual(self.sup.cmds()[-1], "hold_raise")
        c.on_sup({"reply_to": "hold_raise", "ok": True})
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.assertEqual(self.sup.cmds().count("hold_raise"), 1, "once a launch")
        self.advance(1.1)
        c.on_sup({"event": "loaded", "game": "a1", "cart": "a1"})
        self.advance(3)
        self.assertEqual((c.look(), c.launch_view()["title"]), ("launching", "Starting Alpha..."))
        c.raise_cleared()  # not before the game's first frame
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.assertEqual((c.look(), c.launch_view()), ("clear", {}))
        self.assertNotIn("cleared", self.sup.cmds())
        c.raise_cleared()
        c.raise_cleared()
        self.assertEqual(self.sup.cmds().count("cleared"), 1)
        self.assertEqual(self.kinds("cleared_sent")[-1]["state"], "running")

    def test_a_hold_the_supervisor_refuses(self):
        """Then "loaded" clears the screen, and nothing is said."""
        c = self.connect()
        self.press("confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        c.on_sup({"reply_to": "hold_raise", "ok": False, "error": "no game launching (state running)"})
        self.advance(1.1)
        self.assertEqual(c.look(), "launching")
        c.on_sup({"event": "loaded", "game": "a1", "cart": "a1"})
        self.assertEqual(c.look(), "clear")
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        c.raise_cleared()
        self.assertNotIn("cleared", self.sup.cmds())
        self.assertEqual(c.toasts_said, [], "nothing for the player to act on")
        self.assertEqual(self.kinds("command_refused")[-1]["cmd"], "hold_raise")

    def test_a_fast_start_says_cleared_at_its_first_frame(self):
        """The usual launch: no starting screen, the window clear (and the
        backend frozen on it) before the game's first frame, so "cleared"
        goes as soon as the game runs."""
        c = self.connect()
        self.press("confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        c.on_sup({"reply_to": "hold_raise", "ok": True})
        c.on_sup({"event": "loaded", "game": "a1", "cart": "a1"})
        self.advance(0.3)
        self.assertEqual(c.look(), "clear")
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        c.raise_cleared()
        self.assertEqual(self.sup.cmds()[-1], "cleared")

    def test_a_supervisor_restarted_mid_launch(self):
        """Its status says idle: the launch is over, and the next one gets
        its own starting screen clock, not the dead one's."""
        c = self.connect()
        self.press("confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        c.on_sup({"reply_to": "hold_raise", "ok": True})
        self.advance(1.5)
        self.assertEqual(c.look(), "launching")
        c.on_sup_down()
        self.assertFalse(c.raise_held)
        self.advance(2)
        self.connect()  # back, and idle
        self.assertIsNone(c.starting)
        self.assertEqual(c.look(), "content")
        self.press("confirm")  # again
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.assertEqual(c.look(), "clear")
        self.advance(0.5)
        self.assertEqual(c.look(), "clear", "a fast start shows no starting screen")
        self.advance(0.6)
        self.assertEqual(c.look(), "launching")

    def test_a_launch_that_fails_drops_the_hold(self):
        c = self.connect()
        self.press("confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        c.on_sup({"reply_to": "hold_raise", "ok": True})
        c.on_sup({"event": "terminated", "game": "a1", "reason": "crashed"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertFalse(c.raise_held)
        c.raise_cleared()
        self.assertNotIn("cleared", self.sup.cmds())

    def test_loaded_before_the_screen_is_due(self):
        c = self.connect()
        self.press("confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        c.on_sup({"event": "loaded", "game": "a1", "cart": "a1"})
        self.advance(1.5)  # a first frame that takes its time
        self.assertEqual(c.look(), "clear")

    def test_the_next_launch_starts_its_own_clock(self):
        c = self.connect()
        self.press("confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.advance(5.1)
        self.assertEqual(c.launch_view()["note"], "Some games take a while to start.")
        c.on_sup({"event": "terminated", "game": "a1", "reason": "crashed"})
        c.on_sup({"event": "state", "state": "idle"})
        self.press("confirm")  # Play again
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.assertEqual(c.look(), "clear")
        self.advance(1.1)
        self.assertEqual((c.look(), c.launch_view()["note"]), ("launching", ""))

    def test_started_from_elsewhere(self):
        """The bench or a tool launches: the screen names what the
        supervisor says is starting."""
        c = self.connect()
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.assertEqual(c.look(), "clear", "the library goes at once")
        self.advance(1.1)
        self.assertEqual((c.look(), c.launch_view()["title"]), ("launching", "Starting Alpha..."))
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        c.on_sup({"event": "state", "state": "idle"})
        c.on_sup({"event": "state", "state": "launching", "game": "d4", "cart": "d4"})
        self.advance(1.1)
        self.assertEqual(c.launch_view()["title"], "Starting Delta...")

    def test_a_restarted_launcher_under_a_starting_game(self):
        c = self.c
        c.on_sup({"reply_to": "status", "ok": True, "state": "launching", "game": "a1"})
        self.assertEqual(c.look(), "clear")
        self.advance(1.1)
        self.assertEqual(c.look(), "launching")
        self.assertEqual(c.launch_view(), {"title": "Starting a game...", "cover": {}, "name": "", "note": ""})
        self.connect(state="launching")  # the library comes in
        self.assertEqual(c.launch_view()["title"], "Starting Alpha...")

    def test_runtime_progress_and_offline_launch(self):
        c = self.connect()
        self.press("confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.advance(1.1)
        msg = {"event": "web_runtime", "state": "web_runtime", "got": 5, "total": 10}
        c.on_sup(dict(msg, game="other"))
        self.assertNotIn("progress", c.launch_view())
        c.on_sup(dict(msg, game="a1"))
        self.assertEqual(c.launch_view()["progress"], 0.5)
        self.assertIn("web game runtime", c.launch_view()["note"])
        c.on_sup(dict(msg, game="a1", state="ready"))
        self.assertNotIn("progress", c.launch_view())
        self.assertEqual(c.launch_view()["title"], "Starting Alpha...")
        c.on_sup({"event": "rejected", "game": "a1", "reason": "web_runtime_offline",
                  "detail": "Connect to the internet to download the web runtime."})
        self.assertEqual(c.toasts_said[-1].count("Connect to the internet"), 1)

    def test_prepare_shaders_launch_progress_and_skip(self):
        c = self.connect()
        self.press("confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.advance(1.1)
        msg = {"event": "prepare_shaders", "state": "preparing_shaders", "got": 4, "total": 10}
        c.on_sup(dict(msg, game="other"))
        self.assertNotIn("progress", c.launch_view())
        c.on_sup(dict(msg, game="a1"))
        view = c.launch_view()
        self.assertEqual(view["progress"], 0.4)
        self.assertEqual(view["note"], "Preparing shaders… 40%")
        self.assertEqual(view["skip_hint"], "Press X to skip")
        # PlayStation pad uses □ instead of X.
        c.on_input({"event": "pads", "pads": [{"key": "ps", "slot": 0, "name": "DualSense",
                                               "layout": "playstation"}]})
        self.assertEqual(c.launch_view()["skip_hint"], "Press □ to skip")
        # Pressing X skips and suppresses late progress events until teardown completes.
        self.press("x")
        self.assertIn({"cmd": "skip_prepare", "id": "a1"}, c.sup.sent)
        self.assertNotIn("skip_hint", c.launch_view())
        c.on_sup({"event": "prepare_shaders", "game": "a1", "state": "preparing_shaders", "got": 5, "total": 10})
        self.assertNotIn("skip_hint", c.launch_view())
        self.assertNotIn("progress", c.launch_view())
        c.on_sup({"event": "prepare_shaders", "game": "a1", "state": "skipped", "got": 0, "total": 0})
        self.assertNotIn("progress", c.launch_view())

    def test_prepare_shaders_install_skip_action_on_game_page(self):
        c = self.connect()
        c.open_game("a1")
        c.on_sup({"event": "download", "id": "a1", "state": "preparing_shaders", "got": 2, "total": 5})
        self.assertEqual(c.page_actions(), [("Skip shader preparation", "skip_prepare"), ("Details", "details")])
        self.press("confirm")
        self.assertIn({"cmd": "skip_prepare", "id": "a1"}, c.sup.sent)
        c.sup.sent.clear()
        self.open_details()
        self.assertEqual(c.page_actions(), [("Skip shader preparation", "skip_prepare")])
        self.press("confirm")
        self.assertIn({"cmd": "skip_prepare", "id": "a1"}, c.sup.sent)

    def test_a_refused_launch_shows_home_again(self):
        c = self.connect()
        self.press("confirm")
        c.send_launch("timer")
        c.on_sup({"event": "rejected", "game": "a1", "reason": "not_installed"})
        c.on_sup({"reply_to": "launch", "ok": False, "reason": "not_installed"})
        self.assertEqual(c.look(), "content")
        self.assertEqual(c.toasts_said[-1], "Alpha isn't installed.")

    def test_no_supervisor_no_launch(self):
        c = self.connect()
        self.sup.up = False
        self.press("confirm")
        self.assertIsNone(c.launch_cmd)
        self.assertEqual(c.toasts_said[-1], "The console isn't answering. Try again in a moment.")


class CoverArt(Base):
    """Local artwork for GitHub releases and games pushed from a laptop."""

    console_class = LauncherMenus

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp(prefix="covers-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.art = self.file("alpha cover#1.png")
        self.probe_art = self.file("probe.png")

    def file(self, name):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n")
        return path

    def connect_with_art(self):
        games = [dict(GAMES[0], cover_file=self.art)] + GAMES[1:]
        games.append(game("dev:probe", "Probe", cover_file=self.probe_art, last_played=NOW-500))
        games.append(game("dev:walls", "Walls", last_played=NOW-600))
        return self.connect(games=games)

    def test_a_file_is_an_image_and_anything_else_the_generated_cover(self):
        from couchmix_launcher.console import cover_view
        uri = "file://" + self.tmp + "/alpha%20cover%231.png"
        self.assertEqual(cover_view("a1", self.art), {"image": uri, "title": "#ffffff", "bg": "#161820"})
        for path in (None, "", 7, os.path.join(self.tmp, "gone.png"), self.tmp, "alpha cover#1.png"):
            with self.subTest(path=path):
                self.assertEqual(cover_view("a1", path), covers.cover("a1"))

    def test_tiles_show_the_art(self):
        c = self.connect_with_art()
        tiles = {t["key"]: t for t in c.home_view()["browse"]["rows"][0]["cards"]}
        self.assertEqual(tiles["game:a1"]["cover"]["image"], "file://" + self.tmp + "/alpha%20cover%231.png")
        self.assertEqual(tiles["game:dev:probe"]["cover"]["image"], "file://" + self.probe_art)
        self.assertEqual(tiles["game:b2"]["cover"], covers.cover("b2"), "no cover_file")
        self.assertEqual(tiles["game:dev:walls"]["cover"], covers.cover("dev:walls"), "not in covers")
        c.open_all()
        alltiles = {t["key"]: t for t in c.all_tiles()}
        self.assertEqual(alltiles["game:a1"]["cover"], tiles["game:a1"]["cover"])
        # Its file gone (the game deleted, say): the generated cover.
        os.remove(self.art)
        self.assertEqual(c.tile(("game", "a1"), c.game_rec("a1"))["cover"], covers.cover("a1"))


    def test_game_info_uses_the_shelf_art_before_the_preview_arrives(self):
        c = self.connect(games=[])
        gid = "github:studio/orbit/orbit"
        c.discover = [game(gid, "Orbit", "not_installed", cover_ref="main")]
        c.cover_pending.add((gid, "main"))
        c.open_game(gid)
        self.assertNotIn("image", c.page_view()["cover"])
        c.on_sup(dict(reply_to="github_cover", ok=True, id=gid, ref="main", cover_file=self.art))
        self.assertIn("image", c.page_view()["cover"])
        c.close_game()
        c.open_game(gid)
        self.assertIn("image", c.page_view()["cover"])
        c.close_game()
        c.discover[0]["cover_ref"] = "next"
        c.open_game(gid)
        self.assertNotIn("image", c.page_view()["cover"])

    def test_game_info_shows_the_art_from_the_game_reply(self):
        c = self.connect()
        c.open_game("b2")
        self.assertEqual(c.page_view()["cover"], covers.cover("b2"))
        c.on_sup({"reply_to": "game", "ok": True, "game": dict(GAMES[1], cover_file=self.art)})
        self.assertEqual(c.page_view()["cover"]["image"], "file://" + self.tmp + "/alpha%20cover%231.png")
        tile = c.tile(("game", "b2"), next(g for g in c.games if g["id"] == "b2"))
        self.assertEqual(tile["cover"], c.page_view()["cover"], "the tile has it too")

    def test_the_starting_screen_shows_the_art(self):
        c = self.connect_with_art()
        for what, image in (({"game": "a1"}, "file://" + self.tmp + "/alpha%20cover%231.png"),
                            ({"game": "dev:probe"}, "file://" + self.probe_art)):
            with self.subTest(what=what):
                c.on_sup({"event": "state", "state": "launching", **what})
                self.advance(1.1)
                self.assertEqual(c.look(), "launching")
                self.assertEqual(c.launch_view()["cover"]["image"], image)
                c.on_sup({"event": "state", "state": "idle"})
        c.on_sup({"event": "state", "state": "launching", "game": "dev:walls"})
        self.advance(1.1)
        self.assertEqual(c.launch_view()["cover"], covers.cover("dev:walls"))


class Suspend(Base):
    """Home during a game suspends it and shows home, the game's tile first
    and focused: A on it or Home again resumes, X asks to close it, and
    another game's A asks to close it first."""
    ECHO = game("e5", "Echo", last_played=NOW - 1000)

    def suspended(self, gid="e5"):
        c = self.connect(games=GAMES + [self.ECHO], state="running")
        c.on_sup({"event": "state", "state": "running", "game": gid})
        self.press("right", "right")  # the game owns the pad
        c.on_sup({"event": "state", "state": "paused", "game": gid})
        return c

    def test_home_shows_the_suspended_game_first(self):
        c = self.suspended()
        self.assertEqual((c.look(), c.screen), ("content", "home"))
        self.assertEqual(c.row_items()[0][0], ("game", "e5"))
        self.assertEqual(c.row_index(), 0, "focused")
        tile = c.tile(*c.row_items()[0])
        self.assertEqual((tile["name"], tile["badge"], tile["icon"], tile["tone"]),
                         ("Echo", "Suspended", "pause", "text"))
        self.assertEqual([t["badge"] for t in c.all_tiles()].count("Suspended"), 1)
        # Not suspended any more: back in its usual place.
        c.on_sup({"event": "state", "state": "running", "game": "e5"})
        self.assertNotEqual(c.row_items()[0][0], ("game", "e5"))

    def test_from_any_screen(self):
        c = self.connect(state="running")
        c.screen = "settings"
        c.bar = "gear"
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual((c.screen, c.bar, c.row_index()), ("home", None, 0))

    def test_a_on_it_resumes(self):
        c = self.suspended()
        self.press("confirm")
        self.assertEqual(self.sup.cmds()[-1], "resume")
        self.assertEqual(c.look(), "clear")
        self.assertEqual(self.kinds("resume_press")[-1]["source"], "tile")
        c.on_sup({"event": "state", "state": "running", "game": "e5"})
        self.assertEqual(c.look(), "clear")

    def test_home_again_resumes(self):
        c = self.suspended()
        self.press("home")  # from the keyboard: sent here
        self.assertEqual(self.sup.cmds()[-1], "resume")
        self.assertEqual(c.look(), "clear")
        self.setUp()
        c = self.suspended()
        n = len(self.sup.sent)
        c.on_input({"event": "press", "action": "home", "slot": 0, "key": "p0", "sent": "resume"})
        self.assertEqual(len(self.sup.sent), n, "couchmix-input sent it")
        self.assertEqual(c.look(), "clear")

    def test_b_does_nothing(self):
        c = self.suspended()
        self.press("back")
        self.assertEqual((c.look(), c.screen), ("content", "home"))
        self.assertNotIn("resume", self.sup.cmds())

    def test_close_game_with_x_and_confirm(self):
        """X on a suspended game asks first; confirming sends Quit, with its
        save; the supervisor stops it by force if it won't go."""
        c = self.suspended()
        hint = c.home_view()["browse"]["hint"]
        self.assertEqual((hint["close"], hint["info"]), ("X", "≡"))
        self.press("x")
        d = c.dialog_view()
        self.assertEqual((d["kind"], d["title"], d["yes"], d["no"], d["focus"]),
                         ("confirm", "Close Echo?", "Close game", "Cancel", "yes"))
        self.assertEqual(d["body"], "Echo is saved and closed.")
        self.press("back")
        self.assertEqual(c.dialog_view(), {})
        self.assertNotIn("quit", self.sup.cmds())
        self.press("x", "confirm")
        self.assertEqual(self.sup.last("quit")["cmd"], "quit")
        self.assertEqual(self.kinds("close_press")[-1]["game"], "e5")
        self.assertEqual(c.tile(*c.row_items()[0])["badge"], "Closing...")
        c.on_sup({"event": "terminated", "game": "e5", "reason": "quit"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual((c.look(), c.screen), ("content", "home"))
        self.assertEqual(c.row_items()[c.row_index()][0], ("game", "e5"), "still on its tile")
        self.assertEqual(c.tile(*c.row_items()[c.row_index()])["badge"], "")
        self.assertEqual(c.toasts_said, [])

    def test_close_confirmation_is_for_the_same_paused_game_only(self):
        c = self.suspended()
        self.press("x")
        self.assertEqual(c.dialog_view()["title"], "Close Echo?")
        c.on_sup({"reply_to": "status", "ok": True, "state": "paused", "game": "e5"})
        self.assertEqual(c.dialog_view()["title"], "Close Echo?")
        c.on_sup({"reply_to": "status", "ok": True, "state": "paused", "game": "a1"})
        self.assertEqual(c.dialog_view(), {})
        self.press("confirm")
        self.assertNotIn("quit", self.sup.cmds())

    def test_close_game_from_library_shelf_and_library_tab(self):
        c = self.suspended()
        self.press("down")  # Library shelf (e5 is first)
        self.assertEqual(c.home_view()["browse"]["hint"]["close"], "X")
        self.press("x")
        self.assertEqual(c.dialog_view()["title"], "Close Echo?")
        self.press("back")
        c.open_all()
        self.assertEqual(c.all_view()["hint"]["close"], "X")
        self.press("x")
        self.assertEqual(c.dialog_view()["title"], "Close Echo?")
        self.press("back")
        # On a non-suspended game in Library, X does nothing.
        self.press("right", "x")
        self.assertEqual((c.dialog_view(), c.screen, c.all_index()), ({}, "all", 1))

    def test_only_what_works_on_a_running_game(self):
        """The supervisor refuses Delete (remove) and Clear save data on the
        game that's running (store.py), so the suspended game's Game info
        offers Resume, Details and Close game, not Uninstall or Clear save."""
        c = self.suspended()
        self.press("start")  # Game info
        self.assertEqual((c.screen, c.page), ("game", "e5"))
        self.assertEqual([label for label, _ in c.page_actions()], ["Resume", "Details", "Close game"])
        self.open_details()
        self.assertEqual(c.page_status_view()["status"], "Suspended.")
        self.assertEqual(c.page_actions(), [])
        self.press("back", "left", "confirm")
        self.assertEqual(self.sup.cmds()[-1], "resume")
        for cmd in ("remove", "clear_save"):
            self.assertNotIn(cmd, self.sup.cmds())
        # Close game button on Game info also asks before closing.
        c.on_sup({"event": "state", "state": "running", "game": "e5"})
        c.on_sup({"event": "state", "state": "paused", "game": "e5"})
        self.press("start", "down", "confirm")
        self.assertEqual(c.dialog_view()["title"], "Close Echo?")
        self.press("back")
        # Its own refusal, should one come, says Close.
        self.assertEqual(lib.command_error({"error": "running", "detail": "quit the game first"}),
                         "Close the game first.")

    def test_nothing_resumes_a_game_that_is_closing(self):
        """Close game sent: until the game's gone, A, Home, X and Start on it
        do nothing (the supervisor refuses a resume now too), and a pad's
        Home, which couchmix-input sent as a resume, doesn't clear the
        screen."""
        c = self.suspended()
        self.press("x", "confirm")  # Close game
        n = len(self.sup.sent)
        self.press("confirm", "home", "start", "x", "right")
        self.assertEqual(len(self.sup.sent), n, "nothing sent")
        self.assertEqual((c.row_index(), c.look()), (0, "content"))
        c.on_input({"event": "press", "action": "home", "slot": 0, "key": "p0", "sent": "resume"})
        c.on_sup({"reply_to": "resume", "ok": False, "error": "the game is closing (quit)"})
        self.assertEqual((c.look(), c.resume_pending, c.screen), ("content", False, "home"))
        self.assertEqual(c.tile(*c.row_items()[0])["badge"], "Closing...")
        c.on_sup({"event": "terminated", "game": "e5", "reason": "quit"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertFalse(c.closing)
        i = c.row_index()
        self.press("right")
        self.assertEqual(c.row_index(), i + 1, "presses work again")

    def test_close_game_with_nothing_left_to_close(self):
        c = self.suspended()
        self.press("x", "confirm")
        c.on_sup({"event": "state", "state": "idle"})  # it ended on its own meanwhile
        c.on_sup({"reply_to": "quit", "ok": False, "error": "no game"})
        self.assertEqual((c.closing, c.toasts_said), (False, []))

    def test_a_pad_s_home_during_a_switch_leaves_it_to_finish(self):
        """Close and start confirmed, then a pad's Home: couchmix-input sent
        a resume, which the supervisor refuses. The screen stays, and the
        chosen game starts once the other has gone."""
        c = self.suspended()
        self.press("right", "confirm", "confirm")
        self.assertEqual(c.switch, ("game", "a1"))
        self.assertEqual(c.tile(*c.row_items()[0])["badge"], "Closing...")
        c.on_input({"event": "press", "action": "home", "slot": 0, "key": "p0", "sent": "resume"})
        self.assertEqual((c.look(), c.switch), ("content", ("game", "a1")))
        c.on_sup({"event": "terminated", "game": "e5", "reason": "quit"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "a1"})

    def test_close_game_that_had_to_be_stopped(self):
        c = self.suspended()
        self.press("x", "confirm")
        c.on_sup({"event": "terminated", "game": "e5", "reason": "quit_timeout"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual(c.toasts_said, ["Echo did not quit in time and was stopped."])

    def test_no_supervisor_to_close_it(self):
        c = self.suspended()
        self.sup.up = False
        self.press("x", "confirm")
        self.assertEqual(c.toasts_said, ["The console isn't answering. Try again in a moment."])

    def test_resume_clears_at_once_and_a_refused_one_brings_home_back(self):
        c = self.suspended()
        self.press("confirm")
        self.assertEqual(c.look(), "clear")
        c.on_sup({"reply_to": "resume", "ok": False, "error": "no paused game"})
        self.assertEqual((c.look(), c.screen), ("content", "home"))
        self.assertEqual(c.toasts_said, [])

    def test_a_refused_second_home_doesnt_hide_the_next_home(self):
        """Home twice, fast: couchmix-input still saw "paused" for the second
        and sent a resume the supervisor refused. That press reaches us after
        the game is running again; the next pause must still show home."""
        c = self.suspended()
        c.on_input({"event": "press", "action": "home", "slot": 0, "sent": "resume"})
        c.on_sup({"event": "state", "state": "running", "game": "e5"})
        c.on_input({"event": "press", "action": "home", "slot": 0, "sent": "resume"})  # refused
        c.on_sup({"event": "state", "state": "paused", "game": "e5"})
        self.assertEqual(c.look(), "content")
        # And a resume from home still clears until the game is back.
        self.press("confirm")
        c.on_sup({"reply_to": "status", "ok": True, "state": "paused", "game": "e5"})
        self.assertEqual(c.look(), "clear")

    def test_the_suspended_game_is_focused_every_time(self):
        c = self.suspended()
        self.press("right", "right")
        c.focus_tab("library")
        c.on_sup({"event": "state", "state": "running", "game": "e5"})
        c.on_sup({"event": "state", "state": "paused", "game": "e5"})
        self.assertEqual((c.row_index(), c.bar), (0, None))

    def test_legacy_pad_lost_notification_without_a_pause_reason(self):
        c = self.connect(state="running")
        c.on_sup({"event": "pad_lost", "slot": 1, "why": "silent"})
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual(c.toasts_said, ["Player 2's controller disconnected. Reconnect it, then resume."])
        self.assertEqual((c.look(), c.screen), ("content", "home"))

    def test_another_game_asks_to_close_the_suspended_one(self):
        c = self.suspended()
        self.press("right")  # Alpha, second now
        self.assertEqual(c.row_items()[c.row_index()][0], ("game", "a1"))
        self.press("confirm")
        self.assertEqual(c.dialog_view()["title"], "Close Echo and start Alpha?")
        self.assertEqual((c.dialog_view()["yes"], c.dialog_view()["no"]), ("Close and start", "Cancel"))
        self.press("back")
        self.assertIsNone(c.confirm)
        self.assertNotIn("quit", self.sup.cmds())
        self.press("confirm", "confirm")
        self.assertEqual(self.sup.cmds()[-1], "quit")
        self.assertEqual(c.look(), "content", "home, while the suspended game closes")
        self.press("left")  # nothing to choose meanwhile
        self.assertEqual(c.row_index(), 1)
        self.assertIsNone(c.launch_cmd, "not until the suspended game is gone")
        c.on_sup({"reply_to": "quit", "ok": True})
        c.on_sup({"event": "terminated", "game": "e5", "reason": "quit"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "a1"})
        self.assertEqual(c.look(), "clear")
        c.send_launch("frame")
        self.assertEqual(self.sup.last("launch"), {"cmd": "launch", "game": "a1"})

    def test_a_download_doesnt_ask(self):
        c = self.suspended()
        c.row_key = ("game", "b2")
        self.press("confirm")
        self.press("confirm")
        self.assertEqual((self.sup.last("download"), c.confirm), ({"cmd": "download", "id": "b2"}, None))
        self.assertEqual(c.state, "paused")

    def test_home_while_the_switch_question_is_up_resumes_and_drops_it(self):
        # The question, then Home: the game resumes and the question mustn't
        # come back over home when the game later ends.
        for home in ("input", "key"):
            with self.subTest(home=home):
                self.setUp()
                c = self.suspended()
                self.press("right", "confirm")  # Alpha: "Close Echo and start Alpha?"
                self.assertEqual(c.confirm["cmd"], "switch")
                if home == "input":
                    c.on_input({"event": "press", "action": "home", "slot": 0, "key": "p0", "sent": "resume"})
                else:
                    self.press("home")
                self.assertIsNone(c.confirm, home)
                self.assertNotIn("quit", self.sup.cmds())
                c.on_sup({"event": "state", "state": "running", "game": "e5"})
                c.on_sup({"event": "state", "state": "idle"})
                self.assertEqual(c.dialog_view(), {}, "no stale dialog once it ends")
                self.assertIsNone(c.switch)

    def test_home_while_the_close_question_is_up_resumes_and_drops_it(self):
        c = self.suspended()
        self.press("x")
        self.assertEqual(c.confirm["cmd"], "close")
        c.on_input({"event": "press", "action": "home", "slot": 0, "key": "p0", "sent": "resume"})
        c.on_sup({"event": "state", "state": "running", "game": "e5"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual((c.confirm, c.dialog_view()), (None, {}))

    def test_home_during_a_committed_switch_doesnt_race_a_resume(self):
        # Once "Close and start" is confirmed the quit is on its way; a Home
        # press (keyboard/power) must not send a resume against it.
        c = self.suspended()
        self.press("right", "confirm", "confirm")
        self.assertEqual(c.switch, ("game", "a1"))
        self.assertEqual(self.sup.cmds()[-1], "quit")
        before = list(self.sup.cmds())
        self.press("home")
        self.assertEqual(self.sup.cmds(), before, "no resume while the switch quit is in flight")
        c.on_sup({"event": "terminated", "game": "e5", "reason": "quit"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "a1"})

    def test_the_suspended_game_already_gone(self):
        c = self.suspended()
        self.press("right", "confirm", "confirm")
        c.on_sup({"event": "state", "state": "idle"})  # it ended on its own meanwhile
        c.on_sup({"reply_to": "quit", "ok": False, "error": "no game"})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "a1"})


    def test_the_rest_of_the_screens(self):
        c = self.suspended()
        self.press("right", "start", "down", "confirm")  # Alpha's Uninstall, which asks
        self.assertEqual(c.dialog_view()["title"], "Uninstall Alpha?")
        self.press("back", "back")
        c.row_key = ("all",)
        self.press("confirm")
        self.assertEqual((c.screen, c.all_items()[0][0], c.all_tiles()[0]["badge"]),
                         ("all", ("game", "e5"), "Suspended"))
        self.press("confirm")  # the suspended game: resumes from here too
        self.assertEqual(self.sup.cmds()[-1], "resume")
        c.on_sup({"reply_to": "resume", "ok": False, "error": "no paused game"})
        self.press("back")
        c.focus_tab("gear")
        self.press("confirm")  # Settings, from the gear
        self.assertEqual(c.screen, "settings")
        self.to_pair()
        self.press("confirm")  # Pair controllers: the game stays suspended under it
        self.assertEqual((c.screen, c.state, c.look()), ("pairing", "paused", "content"))
        self.press("back")
        self.assertEqual((c.screen, c.pane), ("settings", True))
        self.press("back")
        self.assertEqual((c.screen, c.pane), ("settings", False))
        c.start_search(repo=True)
        self.assertEqual(c.screen, "search")
        self.assertTrue(c.typing())

    def test_the_game_ending_while_suspended(self):
        c = self.suspended()
        c.on_sup({"event": "terminated", "game": "e5", "reason": "crashed", "detail": "signal SIGSEGV"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual((c.look(), c.screen), ("content", "home"))
        self.assertNotIn("Suspended", [t["badge"] for t in c.all_tiles()])
        self.assertEqual(c.toasts_said[-1], "Echo crashed. (signal SIGSEGV)")


class HomeButton(Base):
    """Home with nothing suspended: back to home, from any screen."""

    def test_from_every_screen(self):
        c = self.connect()
        for open_ in (c.open_all, c.open_settings, lambda: c.open_settings("controllers"), c.start_search, lambda: c.open_game("a1"),
                      lambda: c.open_pairing("menu")):
            open_()
            self.assertNotEqual(c.screen, "home")
            self.press("home")
            self.assertEqual(c.screen, "home")
        self.assertEqual(self.kinds("go_home")[-1]["screen"], "pairing")
        self.assertNotIn("home", self.sup.cmds(), "nothing to suspend")

    def test_from_couchmix_input(self):
        c = self.connect()
        c.open_all()
        c.on_input({"event": "press", "action": "home", "slot": 0, "key": "p0", "sent": None})
        self.assertEqual(c.screen, "home")

    def test_it_closes_menus_and_dialogs_and_keeps_a_draft(self):
        c = self.connect()
        self.press("start")
        self.assertEqual(c.screen, "game")
        self.press("home")
        self.assertEqual(c.screen, "home")
        self.press("start", "down", "confirm")  # Uninstall asks
        self.assertEqual(c.confirm["cmd"], "remove")
        self.press("home")
        self.assertEqual((c.confirm, c.screen), (None, "home"))
        c.start_search(repo=True)
        c.type_text("studio/game")
        self.press("home")
        self.assertEqual(c.screen, "home")

    def test_not_over_the_systems_questions(self):
        c = self.connect()
        c.open_settings()
        c.on_bt({"event": "prompt", "id": 3, "request": "authorize_service", "address": "AA:00"})
        self.press("home")
        self.assertEqual((c.screen, bool(c.prompt)), ("settings", True))


class Controllers(Base):
    """Settings' Controllers: Pair a controller, Change
    player order (with a pad here), then the pads, those
    playing by player number; A on a paired one asks to forget it."""
    PADS = [{"address": "AA:00", "name": "DualSense", "connected": True, "battery": 80},
            {"address": "BB:00", "name": "Pro Controller", "connected": False, "battery": None}]

    def open(self):
        c = self.connect()
        c.on_bt_up()
        c.on_bt({"reply_to": "list", "ok": True, "pads": self.PADS})
        c.open_settings()  # Settings, then Controllers
        self.press("down", "down")
        self.assertEqual((c.screen, c.section()), ("settings", "controllers"))
        return c

    def rows(self):
        return [(r["label"] + (" · " + r["player"] if r["player"] else ""), r["detail"], r["tone"])
                for g in self.c.settings_view()["groups"] for r in g["rows"]]

    def test_the_list(self):
        c = self.open()
        # connect()'s pad, by cable, is player 1.
        self.assertEqual(self.rows(), [("Pair a controller", "", ""), ("Change player order", "", ""),
                                       ("Pad · Player 1", "Wired", "muted"),
                                       ("DualSense", "Battery 80%", "muted"),
                                       ("Pro Controller", "Not connected", "muted")])
        # couchmix-input lists the DualSense as player 2; then it goes
        # silent.
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"},
                                              {"key": "aa:00", "slot": 1, "name": "DualSense", "battery": "full"}]})
        self.assertEqual(self.rows(), [("Pair a controller", "", ""), ("Change player order", "", ""),
                                       ("Pad · Player 1", "Wired", "muted"),
                                       ("DualSense · Player 2", "Battery full", "muted"),
                                       ("Pro Controller", "Not connected", "muted")])
        c.on_input({"event": "pads", "pads": [{"key": "aa:00", "slot": 1, "name": "DualSense", "silent": True}]})
        self.assertEqual(self.rows()[2], ("DualSense · Player 2", "Not responding", "coral"))
        c.on_input({"event": "pads", "pads": []})
        c.on_bt({"reply_to": "list", "ok": True, "pads": []})
        self.assertEqual(self.rows(), [("Pair a controller", "", ""), ("No controllers yet", "", "")])

    def test_forget_asks_first(self):
        c = self.open()
        c.on_input({"event": "pads", "pads": []})  # no pad by cable: connected DualSense is first
        self.press("confirm", "down")
        self.press("confirm")
        # Connected wireless pad offers Disconnect and Forget in its picker.
        self.assertEqual([r["label"] for r in c.picker_view()["rows"]], ["Disconnect", "Forget"])
        self.press("down", "confirm")
        d = c.dialog_view()
        self.assertEqual((d["title"], d["yes"], d["no"], d["focus"]), ("Forget DualSense?", "Forget", "Cancel", "no"),
                         "it has to be paired again: the focus starts on Cancel")
        self.press("back")
        self.assertEqual((c.dialog_view(), self.bt.last("forget")), ({}, None))
        self.press("confirm", "down", "confirm", "confirm")
        self.assertEqual((c.dialog_view(), self.bt.last("forget")), ({}, None), "A on Cancel")
        self.press("confirm", "down", "confirm", "left", "confirm")
        self.assertEqual(self.bt.last("forget"), {"cmd": "forget", "address": "AA:00"})
        self.assertEqual((c.screen, c.dialog_view()), ("settings", {}))
        self.bt.up = False
        self.press("down", "confirm", "left", "confirm")
        self.assertEqual(c.toasts_said[-1], "Bluetooth isn't running, so pairing and forgetting don't work right now.")

    def test_a_pad_by_cable_has_nothing_to_forget(self):
        """Its A opens Test straight away: there's no
        Forget to offer beside it."""
        c = self.open()
        c.on_bt({"reply_to": "list", "ok": True, "pads": []})
        self.press("confirm", "down", "down")
        self.press("confirm")
        self.assertEqual((c.dialog_view(), c.picker_view(), c.screen), ({}, {}, "padtest"))
        self.assertEqual(self.inp.last("test_pad"), {"cmd": "test_pad", "key": "p0"})

    def test_without_bluetooth(self):
        c = self.open()
        self.bt.up = False
        g = c.settings_view()["groups"][0]
        self.assertEqual((g["note"], g["tone"]),
                         ("Bluetooth isn't running, so pairing and forgetting don't work right now.", "bad"))

    def test_a_prompt_has_two_buttons(self):
        """Connect on the left, with the focus, Cancel on the right."""
        c = self.connect()
        c.on_bt({"event": "prompt", "id": 3, "request": "authorize_service", "address": "1C:00",
                 "name": "Wireless Controller"})
        d = c.dialog_view()
        self.assertEqual((d["title"], d["yes"], d["no"], d["focus"]),
                         ("Let Wireless Controller connect?", "Connect", "Cancel", "yes"))
        self.press("right")  # the dialog's focus, not the row's
        self.assertEqual((c.row_index(), c.dialog_view()["focus"]), (0, "no"))
        self.press("left", "confirm")
        self.assertEqual(self.bt.last("answer"), {"cmd": "answer", "id": 3, "accept": True})
        self.assertEqual(c.dialog_view(), {})
        c.on_bt({"event": "prompt", "id": 4, "request": "authorize_service", "address": "1C:00"})
        self.assertEqual(c.dialog_view()["focus"], "yes", "each opens on its action")
        self.press("right", "confirm")
        self.assertEqual(self.bt.last("answer"), {"cmd": "answer", "id": 4, "accept": False})


class Pairing(Base):
    """The pairing screen: one multi-pad session with
    couchmix-bt for as long as it's up, every pad on it by player number,
    and only B or Done closes it."""

    START = {"cmd": "pair_start", "multi": True, "rssi_min": -85}

    def open(self, session=7):
        c = self.connect()
        c.on_bt_up()
        self.to_pair()
        self.press("confirm")  # Settings, Controllers, Pair a controller
        self.assertEqual(c.screen, "pairing")
        self.assertEqual(self.bt.last("pair_start"), self.START)
        self.reply(session)
        return c

    def reply(self, session=7, ok=True, **kw):
        self.c.on_bt({"reply_to": "pair_start", "ok": ok, **({"session": {"id": session, "mode": "pair",
                                                                           "multi": True}} if session else {}),
                      **kw})

    def ev(self, event, address, name, session=7, **kw):
        self.c.on_bt({"event": event, "session": session, "address": address, "name": name, **kw})

    def pads(self, *extra):
        self.c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"}, *extra]})

    def rows(self):
        return [(r["label"] + (" · " + r["player"] if r["player"] else ""), r["status"]) for r in self.c.pairing_view()["pads"]]

    def test_missing_adapter_and_hotplug_during_pairing(self):
        c = self.open()
        c.on_bt({"reply_to": "status", "ok": True, "adapter": None})
        v = c.pairing_view()
        self.assertEqual((v["status"], v["tone"]), ("Waiting for a Bluetooth adapter", "bad"))
        self.assertIn("USB", v["line"])
        self.assertEqual(v["pads"][0]["player"], "Player 1")
        c.on_bt({"event": "adapter", "present": True})
        self.assertEqual(c.pairing_view()["line"], PAIR_LINE)
        self.assertEqual(c.pairing_view()["status"], "Looking for controllers")
        c.on_bt({"event": "adapter", "present": False})
        self.assertEqual(c.pairing_view()["tone"], "bad")
        self.assertEqual(self.bt.cmds().count("pair_start"), 1)
        c.on_bt_up()
        c.on_bt({"reply_to": "status", "ok": True, "adapter": {"path": "/org/bluez/hci0"}})
        self.assertEqual(c.pairing_view()["status"], "Looking for controllers")

    def test_scan_failure_and_recovery_belong_to_current_session(self):
        c = self.open()
        self.ev("failed", None, None, session=6, reason="discovery_failed")
        self.assertEqual(c.pairing_view()["tone"], "busy")
        self.ev("failed", None, None, reason="discovery_failed")
        self.assertIn("scan failed", c.pairing_view()["status"])
        c.on_bt({"event": "discovering", "session": 6, "on": True})
        self.assertEqual(c.pairing_view()["tone"], "bad")
        c.on_bt({"event": "discovering", "session": 7, "on": True})
        self.assertEqual(c.pairing_view()["status"], "Looking for controllers")
        c.on_bt({"event": "discovering", "session": 7, "on": False})
        self.assertEqual(c.pairing_view()["tone"], "busy")

    def test_two_pads_pair_in_one_visit(self):
        c = self.open()
        v = c.pairing_view()
        self.assertEqual((v["title"], v["line"], v["status"], v["tone"], v["active"], v["done"]),
                         ("Connect a controller", PAIR_LINE, "Looking for controllers", "busy", True, "Done"))
        self.assertEqual(c.pairing_view()["pads"], [{"label": "Pad", "player": "Player 1", "status": "", "tone": "ok"}])
        self.ev("pairing", "E4:17:D8:00:00:01", "Pro Controller", rssi=-80)
        self.assertEqual(self.rows()[1], ("Pro Controller", "Pairing..."))
        self.ev("paired", "E4:17:D8:00:00:01", "Pro Controller", bonded=True)
        self.assertEqual(self.rows()[1], ("Pro Controller", "Connecting..."))
        c.on_bt({"event": "connected", "address": "E4:17:D8:00:00:01", "name": "Pro Controller"})
        self.pads({"key": "e4:17:d8:00:00:01", "slot": 1, "name": "Pro Controller", "battery": "full"})
        self.assertEqual(self.rows()[1], ("Pro Controller · Player 2", ""))
        self.assertEqual(c.toasts_said[-1], "Pro Controller (player 2) connected.")
        # The second one, without leaving the screen.
        self.ev("pairing", "1C:A0:B8:00:00:02", "Wireless Controller")
        self.ev("paired", "1C:A0:B8:00:00:02", "Wireless Controller")
        self.pads({"key": "e4:17:d8:00:00:01", "slot": 1, "name": "Pro Controller"},
                  {"key": "1c:a0:b8:00:00:02", "slot": 2, "name": "Wireless Controller"})
        self.assertEqual([r[0] for r in self.rows()],
                         ["Pad · Player 1", "Pro Controller · Player 2", "Wireless Controller · Player 3"])
        self.assertEqual(c.screen, "pairing")
        self.assertEqual(self.bt.cmds().count("pair_start"), 1, "one session the whole visit")
        self.assertNotIn("pair_cancel", self.bt.cmds())
        self.press("back")
        self.assertEqual((c.screen, c.section(), c.pane_key), ("settings", "controllers", ("pair",)))
        self.assertEqual(self.bt.cmds()[-2:], ["pair_cancel", "list"])
        c.on_bt({"event": "session_done", "session": 7, "result": "canceled"})
        self.assertEqual(self.bt.cmds().count("pair_start"), 1, "nothing scans once it's closed")
        self.assertEqual(self.kinds("pair_close")[-1]["paired"], 2)

    def test_only_b_or_done_closes_it(self):
        c = self.open()
        for action in ("up", "down", "left", "right", "x", "y", "start", "lb", "rb", "select"):
            self.press(action)
        self.assertEqual(c.screen, "pairing")
        self.press("confirm")  # Done
        self.assertEqual(c.screen, "settings")
        self.assertEqual(self.kinds("pair_close")[-1]["why"], "done")
        self.assertEqual(self.bt.last("pair_cancel"), {"cmd": "pair_cancel"})

    def test_a_pad_that_didnt_pair_says_so_and_the_session_goes_on(self):
        c = self.open()
        self.ev("pairing", "E4:17:D8:00:00:01", "Pro Controller")
        self.ev("failed", "E4:17:D8:00:00:01", "Pro Controller", reason="pair_failed")
        self.assertEqual(self.rows()[1], ("Pro Controller", "Didn't pair: hold its pairing button again"))
        self.assertEqual(c.pairing_view()["pads"][1]["tone"], "bad")
        self.assertTrue(c.pairing_view()["active"])
        self.assertEqual(self.bt.cmds().count("pair_start"), 1)

    def test_another_sessions_pads_arent_shown(self):
        self.open()
        self.ev("pairing", "E4:17:D8:00:00:09", "Not ours", session=99)
        self.assertEqual(len(self.rows()), 1)

    def test_a_bluez_prompt_on_the_screen(self):
        c = self.open()
        c.on_bt({"event": "prompt", "id": 4, "request": "confirmation", "address": "1C:00", "name": "DualShock"})
        self.assertEqual((c.dialog_view()["title"], c.dialog_view()["yes"]), ("Pair DualShock?", "Pair"))
        self.press("confirm")
        self.assertEqual(self.bt.last("answer"), {"cmd": "answer", "id": 4, "accept": True})
        self.assertEqual(c.screen, "pairing", "the answer isn't the screen's Done")
        c.on_bt({"event": "prompt", "id": 5, "request": "authorization", "address": "1C:00"})
        self.press("back")
        self.assertEqual((c.screen, self.bt.last("answer")["accept"]), ("pairing", False))

    def test_bluetooth_restarting_starts_another_session(self):
        c = self.open()
        self.bt.up = False
        c.on_bt_down()
        v = c.pairing_view()
        self.assertEqual((v["active"], v["tone"]), (False, "bad"))
        self.assertIn("Bluetooth isn't running", v["status"])
        self.press("up")
        self.bt.up = True
        c.on_bt_up()
        self.assertEqual(self.bt.cmds().count("pair_start"), 2)
        self.assertEqual(c.screen, "pairing")
        self.assertEqual(self.bt.cmds()[-3:], ["list", "status", "pair_start"])

    def test_a_session_the_last_launcher_left_running(self):
        """couchmix-bt keeps a session until it's cancelled: one a launcher
        left behind when it restarted is cancelled, and ours starts after."""
        c = self.connect()
        c.on_bt_up()
        self.to_pair()
        self.press("confirm")
        c.on_bt({"reply_to": "pair_start", "ok": False, "error": "a pair session is running",
                 "session": {"id": 3, "mode": "pair", "multi": True}})
        self.assertEqual(self.bt.cmds()[-1], "pair_cancel")
        self.assertFalse(c.pairing_view()["active"])
        c.on_bt({"event": "session_done", "session": 3, "result": "canceled"})
        self.assertEqual(self.bt.last("pair_start"), self.START)
        self.assertEqual(self.bt.cmds().count("pair_start"), 2)
        self.reply(4)
        self.assertTrue(c.pairing_view()["active"])
        # With the screen closed, a launcher that starts finds one and stops it.
        self.press("back")
        n = len(self.bt.sent)
        c.on_bt_up()
        c.on_bt({"reply_to": "status", "ok": True, "session": {"id": 4, "mode": "pair", "multi": True}})
        self.assertEqual(self.bt.cmds()[n:], ["list", "status", "pair_cancel"])
        # A tool's single-pad session isn't ours to stop.
        n = len(self.bt.sent)
        c.on_bt({"reply_to": "status", "ok": True, "session": {"id": 5, "mode": "pair"}})
        self.assertEqual(self.bt.sent[n:], [])

    def test_a_refusal_is_said_and_asked_again(self):
        c = self.connect()
        c.on_bt_up()
        self.to_pair()
        self.press("confirm")
        self.reply(None, ok=False, error="no bluetooth adapter")
        v = c.pairing_view()
        self.assertEqual((v["status"], v["tone"], v["active"]), ("Can't pair right now: no bluetooth adapter.", "bad",
                                                                False))
        self.advance(5.1)
        self.assertEqual(self.bt.cmds().count("pair_start"), 2)
        self.reply(8)
        self.assertEqual(c.pairing_view()["status"], "Looking for controllers")

    def test_a_session_that_ends_by_itself_starts_again(self):
        c = self.open()
        # A session that paired one pad and stopped.
        c.on_bt({"event": "session_done", "session": 7, "result": "paired", "address": "E4:17:D8:00:00:01"})
        self.assertEqual(self.bt.cmds().count("pair_start"), 2)
        self.reply(8)
        c.on_bt({"event": "session_done", "session": 8, "result": "bluez_gone"})
        self.assertEqual(c.pairing_view()["status"], "Pairing stopped (bluez_gone). Trying again...")
        self.assertEqual(self.bt.cmds().count("pair_start"), 2)
        self.advance(5.1)
        self.assertEqual(self.bt.cmds().count("pair_start"), 3)

    def test_closed_before_couchmix_bt_answered(self):
        c = self.connect()
        c.on_bt_up()
        self.to_pair()
        self.press("confirm", "back")
        self.assertEqual(self.bt.cmds()[-3:], ["pair_start", "pair_cancel", "list"])
        self.reply(7)  # the answer to the start the cancel stopped
        self.assertFalse(c.pairing_view())
        self.press("confirm")  # open again
        self.assertEqual(self.bt.cmds().count("pair_start"), 2)
        self.reply(8)
        self.ev("pairing", "E4:17:D8:00:00:01", "Pro Controller", session=8)
        self.assertEqual(len(self.rows()), 2)

    def test_closed_and_opened_again_at_once(self):
        """couchmix-bt holds the new start until the old session is done,
        so the old one's session_done comes before the new one's reply:
        it isn't the new session's, and starts no third."""
        c = self.open()
        self.press("back", "confirm")
        self.assertEqual(self.bt.cmds()[-3:], ["pair_cancel", "list", "pair_start"])
        c.on_bt({"reply_to": "pair_cancel", "ok": True})
        c.on_bt({"event": "session_done", "session": 7, "result": "canceled", "multi": True})
        self.reply(8)
        self.assertEqual(self.bt.cmds().count("pair_start"), 2)
        self.ev("pairing", "E4:17:D8:00:00:01", "Pro Controller", session=8)
        self.assertEqual(len(self.rows()), 2)
        self.assertTrue(c.pairing_view()["active"])
        # Likewise closed and opened twice before couchmix-bt answers.
        self.press("back", "confirm", "back", "confirm")
        self.assertEqual(self.bt.cmds().count("pair_start"), 4)
        c.on_bt({"event": "session_done", "session": 8, "result": "canceled", "multi": True})
        self.reply(9)  # the start the second close stopped
        c.on_bt({"event": "session_done", "session": 9, "result": "canceled", "multi": True})
        self.reply(10)
        self.assertEqual(self.bt.cmds().count("pair_start"), 4)
        self.ev("pairing", "E4:17:D8:00:00:02", "Pro Controller", session=10)
        self.assertEqual(len(self.rows()), 2)
        self.assertTrue(c.pairing_view()["active"])

    def test_a_restarted_couchmix_bt_numbers_its_sessions_from_1_again(self):
        """A session we cancelled before couchmix-bt restarted has the same
        id as the new one's first: the new one's pads still show, and its
        end is still ours."""
        c = self.open(session=1)
        self.press("back")  # session 1 cancelled
        c.on_bt({"event": "session_done", "session": 1, "result": "canceled", "multi": True})
        self.bt.up = False
        c.on_bt_down()
        self.bt.up = True
        c.on_bt_up()
        self.press("confirm")  # Pair controllers again
        self.assertEqual(self.bt.cmds().count("pair_start"), 2)
        self.reply(1)
        self.ev("pairing", "E4:17:D8:00:00:01", "Pro Controller", session=1)
        self.assertEqual(self.rows()[1], ("Pro Controller", "Pairing..."))
        c.on_bt({"event": "session_done", "session": 1, "result": "error", "multi": True})
        self.assertIn("Pairing stopped (error)", c.pairing_view()["status"])
        self.advance(5.1)
        self.assertEqual(self.bt.cmds().count("pair_start"), 3, "asked for again")

    def test_couchmix_bt_stopping_mid_session(self):
        """On the Pi: couchmix-bt, stopping, ended the screen's session; the
        launcher asked again on the dying connection, and the write that
        found it gone took it down in the middle of the asking. The session
        it then thought it had was nobody's, and nothing scanned after
        couchmix-bt came back. A new connection starts afresh."""
        c = self.open(session=2)
        bt = self.bt
        orig = bt.send

        def send_and_die(**msg):
            ok = orig(**msg)
            if msg.get("cmd") == "pair_start":
                bt.send = orig
                bt.up = False
                c.on_bt_down()  # from inside the send, as the socket did
            return ok
        bt.send = send_and_die
        c.on_bt({"event": "session_done", "session": 2, "result": "canceled", "multi": True})
        n = bt.cmds().count("pair_start")
        bt.up = True
        c.on_bt_up()
        self.assertEqual(bt.cmds().count("pair_start"), n + 1, "asked again on the new connection")
        self.reply(1)
        self.ev("pairing", "E4:17:D8:00:00:01", "Pro Controller", session=1)
        self.assertEqual(self.rows()[1], ("Pro Controller", "Pairing..."))

    def test_a_refusal_before_couchmix_bt_restarts_isnt_waited_out(self):
        c = self.open()
        c.on_bt({"event": "session_done", "session": 7, "result": "error", "multi": True})
        self.assertIn("Trying again", c.pairing_view()["status"])
        n = self.bt.cmds().count("pair_start")
        self.bt.up = False
        c.on_bt_down()
        self.bt.up = True
        c.on_bt_up()
        self.assertEqual(self.bt.cmds().count("pair_start"), n + 1)
        self.assertEqual(c.pairing_view()["status"], "Looking for controllers")

    def test_from_controllers_over_a_paused_game(self):
        c = self.connect()
        c.on_bt_up()
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.to_pair()
        self.press("confirm")  # Pair controllers
        self.assertEqual((c.screen, c.look(), c.state), ("pairing", "content", "paused"))
        self.assertEqual(self.bt.last("pair_start"), self.START)
        self.press("back")
        self.assertEqual((c.screen, c.look()), ("settings", "content"))
        self.assertEqual(self.bt.cmds()[-2:], ["pair_cancel", "list"])

    def test_without_bluetooth(self):
        c = self.connect()
        self.bt.up = False
        self.to_pair()
        self.press("confirm")
        v = c.pairing_view()
        self.assertEqual((c.screen, v["active"], v["tone"]), ("pairing", False, "bad"))
        self.assertNotIn("pair_start", self.bt.cmds())


class PadFixture(Base):
    def start(self, pads=(), state="idle", bt=True):
        c = self.c
        c.on_sup_up()
        c.on_sup({"reply_to": "status", "ok": True, "state": state, "game": "a1" if state != "idle" else None})
        c.on_sup({"reply_to": "library", "ok": True, "games": [dict(g) for g in GAMES]})
        if bt:
            c.on_bt_up()
        else:
            self.bt.up = False
        c.on_input({"event": "pads", "pads": list(pads)})
        return c

    def pads(self, *keys):
        self.c.on_input({"event": "pads", "pads": [{"key": k, "slot": i, "name": f"Pad {k}"}
                                                   for i, k in enumerate(keys)]})

    def rows_status(self):
        return [r["status"] for r in self.c.pairing_view()["pads"]]

    def lost(self, slot=0, why="removed"):
        pad = dict(slot=slot, key=f"p{slot}", why=why)
        self.c.on_sup(dict(event="state", state="paused", game="a1", pause_reason="pad_lost", lost_pad=pad))
        self.c.on_sup(dict(event="pad_lost", **pad))


class NoPad(PadFixture):
    """No controller connected for NO_PAD_GRACE_S opens the pairing screen
    by itself, and it stays until it's closed."""

    def test_saved_controller_can_wake_without_pairing_again(self):
        c = self.start()
        self.advance(3.1)
        self.assertEqual(c.pairing_view()["line"], PAIR_LINE)
        saved = {"address": "AA:00", "name": "Pro Controller", "paired": True, "connected": False}
        c.on_bt({"reply_to": "list", "ok": True, "pads": [saved]})
        view = c.pairing_view()
        self.assertIn("Press Home", view["line"])
        self.assertIn("turn the controller off and on", view["line"])
        self.assertIn("For a new controller, hold its pairing button", view["line"])
        self.assertEqual(view["status"], "Looking for controllers")
        c.on_bt({"reply_to": "status", "ok": True, "adapter": None})
        self.assertIn("USB", c.pairing_view()["line"])
        c.on_bt({"event": "adapter", "present": True})
        self.assertEqual(c.pairing_view()["line"], view["line"])
        self.pads("aa:00")
        self.assertEqual(c.pairing_view()["line"], PAIR_LINE)
        self.assertEqual(self.bt.cmds().count("pair_start"), 1)

    def test_at_start_with_no_pad(self):
        c = self.start()
        self.advance(2.9)
        self.assertEqual(c.screen, "home")
        self.advance(0.2)
        self.assertEqual((c.screen, c.look()), ("pairing", "content"))
        self.assertEqual(self.kinds("pair_open")[-1]["why"], "no_controller")
        self.assertEqual(c.pairing_view()["line"],
                         "Press a button on a paired controller, or hold the pairing button on a new one.")
        self.assertEqual(c.pairing_view()["pads"], [])
        self.assertEqual(self.bt.last("pair_start"), Pairing.START)
        # A pad wakes: the screen stays, and lists it.
        self.pads("p0")
        self.advance(10)
        self.assertEqual(c.screen, "pairing")
        self.assertEqual(c.pairing_view()["pads"][0]["tone"], "ok")
        self.c.on_input({"event": "press", "action": "back", "slot": 0, "key": "p0", "repeat": False})
        self.assertEqual(c.screen, "home")
        self.assertEqual(self.bt.last("pair_cancel"), {"cmd": "pair_cancel"})

    def test_a_timer_that_fires_early_looks_again(self):
        """Qt fires a timer this long up to 5% early."""
        c = self.start()
        due = [(t, fn) for t, fn in self.timers if getattr(fn, "__name__", "") == "no_pad_due"]
        self.assertEqual(len(due), 1)
        self.timers.remove(due[0])
        self.clock.t += 2.91
        due[0][1]()
        self.assertEqual(c.screen, "home")
        self.advance(0.2)
        self.assertEqual(c.screen, "pairing")

    def test_a_brief_drop_shows_nothing(self):
        c = self.start(pads=[{"key": "p0", "slot": 0, "name": "Pad"}])
        self.pads()
        self.advance(2.5)
        self.pads("p0")
        self.advance(10)
        self.assertEqual(c.screen, "home")
        self.assertEqual(self.kinds("pair_open"), [])
        self.assertNotIn("pair_start", self.bt.cmds())

    def test_a_pad_reconnecting_after_a_launcher_restart_shows_nothing(self):
        c = self.start(pads=[{"key": "p0", "slot": 0, "name": "Pad"}])
        self.advance(10)
        self.assertEqual(c.screen, "home")

    def test_after_the_last_pad_sleeps_or_is_forgotten(self):
        c = self.start(pads=[{"key": "p0", "slot": 0, "name": "Pad"}, {"key": "p1", "slot": 1, "name": "Pad"}])
        self.press("start", "down", "confirm")  # Alpha's Uninstall, which asks
        self.assertTrue(c.dialog_view())
        self.pads("p1")
        self.advance(5)
        self.assertEqual((c.screen, bool(c.dialog_view())), ("game", True), "a pad is still here")
        self.pads()  # forgotten from Controllers, or asleep
        self.advance(3.1)
        self.assertEqual((c.screen, c.dialog_view()), ("pairing", {}))
        self.press("back")
        self.assertEqual(c.screen, "home")

    def test_a_silent_pad_is_still_connected(self):
        """On the Pi the 8BitDo's reports stalled for up to 3.5 s while it
        sat connected in the library with nothing scanning, and the screen
        came up over it. A pad that's really gone, the kernel removes."""
        pad = {"key": "p0", "slot": 0, "name": "Pad"}
        c = self.start(pads=[pad])
        for _ in range(3):
            c.on_input({"event": "pads", "pads": [dict(pad, silent=True)]})
            self.advance(3.5)
            c.on_input({"event": "pads", "pads": [pad]})
            self.advance(1)
        c.on_input({"event": "pads", "pads": [dict(pad, silent=True)]})
        self.advance(30)
        self.assertEqual(c.screen, "home")
        self.assertEqual(self.kinds("pair_open"), [])
        self.assertNotIn("pair_start", self.bt.cmds())
        # It shows on the pairing screen as not responding.
        self.to_pair()
        self.press("confirm")
        self.assertEqual(self.rows_status(), ["Not responding"])
        self.press("back")
        # Gone: the screen, after the grace.
        self.pads()
        self.advance(3.1)
        self.assertEqual(c.screen, "pairing")
        self.assertEqual(self.kinds("pair_open")[-1]["why"], "no_controller")

    def test_the_last_pad_going_while_another_is_silent(self):
        c = self.start(pads=[{"key": "p0", "slot": 0, "name": "Pad"}, {"key": "p1", "slot": 1, "name": "Pad"}])
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad", "silent": True},
                                              {"key": "p1", "slot": 1, "name": "Pad"}]})
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad", "silent": True}]})
        self.advance(10)
        self.assertEqual(c.screen, "home", "p0 is still connected")

    def test_closed_with_no_pad_it_stays_closed_until_one_comes_and_goes(self):
        c = self.start()
        self.advance(3.1)
        c.press("back", "keyboard")
        self.assertEqual(c.screen, "home")
        self.advance(30)
        self.assertEqual(c.screen, "home", "the player closed it")
        self.pads("p0")
        self.pads()
        self.advance(3.1)
        self.assertEqual(c.screen, "pairing")

    def test_not_without_bluetooth_until_it_comes(self):
        c = self.start(bt=False)
        self.advance(5)
        self.assertEqual(c.screen, "home")
        self.bt.up = True
        c.on_bt_up()
        self.assertEqual(c.screen, "pairing")

    def test_not_before_couchmix_input_says(self):
        c = self.c
        c.on_sup_up()
        c.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c.on_bt_up()
        self.advance(10)
        self.assertEqual(c.screen, "home")
        c.on_input_down()
        self.advance(10)
        self.assertEqual(c.screen, "home")

    def test_over_a_game_whose_last_pad_dropped(self):
        c = self.start(pads=[{"key": "p0", "slot": 0, "name": "Pad"}], state="running")
        self.pads()
        self.lost()
        self.assertEqual((c.screen, c.look(), c.state), ("pairing", "overlay", "paused"))
        self.assertEqual(self.bt.last("pair_start"), Pairing.START)
        self.assertFalse(c.pairing_view()["ready"])
        self.press("confirm")
        self.assertNotIn("resume", self.sup.cmds())
        self.pads("p0")  # it's back
        self.advance(5)
        self.assertEqual(c.screen, "pairing", "it stays until it's closed")
        self.assertFalse(c.toast_queue)
        self.assertTrue(c.pairing_view()["ready"])
        self.assertEqual(self.bt.last("pair_cancel"), {"cmd": "pair_cancel"})
        self.press("confirm", "confirm")
        self.assertEqual(self.sup.cmds().count("resume"), 1)
        self.assertEqual(c.look(), "clear")
        c.on_sup(dict(event="state", state="running", game="a1"))
        self.assertIsNone(c.lost_pad)
        self.assertEqual(c.pairing_view(), {})
        c.on_sup(dict(event="state", state="paused", game="a1"))
        self.assertEqual((c.look(), c.screen), ("content", "home"))

    def test_a_launcher_restarted_over_a_game_whose_pad_dropped(self):
        """The screen was up over the paused game when the launcher
        restarted. Restore the panel, even if the first pad list is late."""
        for pads_first in (True, False):
            self.setUp()
            c = self.c
            c.on_sup_up()
            c.on_bt_up()
            status = {"reply_to": "status", "ok": True, "state": "paused", "game": "a1",
                      "pause_reason": "pad_lost", "lost_pad": dict(slot=0, key="p0", why="removed"),
                      "slots": {"0": {"key": "p0", "connected": False}}}
            if pads_first:
                c.on_input({"event": "pads", "pads": []})
                c.on_sup(status)
            else:
                c.on_sup(status)
                c.on_input({"event": "pads", "pads": []})
            c.on_sup({"reply_to": "library", "ok": True, "games": [dict(g) for g in GAMES]})
            self.assertEqual((c.screen, c.look(), c.state), ("pairing", "overlay", "paused"))
            self.assertEqual(self.bt.last("pair_start"), Pairing.START)
            c.on_sup(status)
            self.assertEqual(self.bt.cmds().count("pair_start"), 1)
            c.press("back", "keyboard")
            self.assertEqual(self.sup.cmds()[-1], "home")
            c.on_sup(dict(event="state", state="paused", game="a1"))
            self.advance(5)
            self.assertEqual((c.look(), c.screen), ("content", "home"))
            self.assertEqual(self.bt.cmds()[-1], "pair_cancel")
            self.assertNotIn("resume", self.sup.cmds())

    def test_a_launcher_restarted_over_a_game_with_no_pad_ever(self):
        """The bench's: no slots, no screen."""
        c = self.start(state="paused")
        c.on_sup({"reply_to": "status", "ok": True, "state": "paused", "game": "a1", "slots": {}})
        self.advance(5)
        self.assertEqual((c.look(), c.screen), ("content", "home"))

    def test_over_another_screen_over_the_game_too(self):
        c = self.start(pads=[{"key": "p0", "slot": 0, "name": "Pad"}], state="paused")
        c.open_game("a1")
        self.pads()
        self.advance(3.1)
        self.assertEqual((c.screen, c.look()), ("pairing", "content"))
        c.press("back", "keyboard")
        self.assertEqual((c.look(), c.screen), ("content", "home"))

    def test_over_a_game_that_wasnt_paused_it_asks_for_the_pause(self):
        """The pad went while the game started, so nothing paused it."""
        c = self.start(pads=[{"key": "p0", "slot": 0, "name": "Pad"}], state="launching")
        self.pads()
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.advance(3.1)
        self.assertEqual(self.sup.cmds()[-1], "home")
        self.assertEqual(self.sup.last("home")["pause_reason"], "pad_lost")
        self.assertEqual(self.kinds("no_pad_pause")[-1]["state"], "running")
        c.on_sup(dict(event="state", state="paused", game="a1", pause_reason="pad_lost", lost_pad={}))
        self.assertEqual((c.screen, c.look()), ("pairing", "overlay"))

    def test_not_over_a_game_that_never_had_one(self):
        """The bench plays with no pad at all: no pause, no screen over the
        game, and the screen once it's back in the library."""
        c = self.start(state="running")
        self.advance(5)
        self.assertNotIn("home", self.sup.cmds())
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.advance(5)
        self.assertEqual((c.look(), c.screen), ("content", "home"))
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual(c.screen, "pairing")

    def test_a_game_from_elsewhere_takes_it_down_and_it_comes_back_after(self):
        c = self.start()
        self.advance(3.1)
        self.assertEqual(c.screen, "pairing")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.assertNotEqual(c.screen, "pairing")
        self.assertEqual(self.bt.cmds()[-1], "pair_cancel", "nothing scans during a game")
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.advance(5)
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual(c.screen, "pairing")
        self.assertEqual(self.bt.cmds().count("pair_start"), 2)

    def test_resumed_with_home_takes_it_down(self):
        c = self.start(pads=[{"key": "p0", "slot": 0, "name": "Pad"}], state="running")
        self.pads()
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.advance(3.1)
        self.pads("p0")
        self.c.on_input({"event": "press", "action": "home", "slot": 0, "key": "p0", "repeat": False,
                         "via": "button", "sent": "resume"})
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.assertEqual(c.look(), "clear")
        self.assertEqual(self.bt.cmds()[-1], "pair_cancel")
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual((c.look(), c.screen), ("content", "home"), "the next Home is home")

    def test_the_power_button_never_opens_it(self):
        c = self.start(pads=[{"key": "p0", "slot": 0, "name": "Pad"}])
        c.power_pressed()
        self.assertNotEqual(c.screen, "pairing")
        self.assertTrue(c.power_menu)


class LostPad(PadFixture):
    """The panel opens with the pause. Only discovery waits out a stall."""

    PAD = {"key": "p0", "slot": 0, "name": "Pad"}

    def test_the_pause_can_arrive_before_the_pad_list(self):
        for why in ("removed", "silent"):
            with self.subTest(why=why):
                self.setUp()
                c = self.start(pads=[self.PAD], state="running")
                self.lost(why=why)
                self.assertFalse(c.toasts_said)
                self.assertFalse(c.pairing_view()["ready"])
                self.assertEqual(c.pairing_view()["active"], why == "removed")
                self.assertEqual(self.rows_status(), [] if why == "removed" else ["Not responding"])
                self.pads("p0")
                self.assertTrue(c.pairing_view()["ready"])

    def test_a_faster_reconnect_is_already_on_the_latest_list(self):
        c = self.start(pads=[self.PAD], state="running")
        self.pads()
        c.on_input(dict(event="pads", pads=[self.PAD], t=11))
        c.on_sup(dict(event="state", state="paused", game="a1", pause_reason="pad_lost",
                      lost_pad=dict(key="p0", slot=0, why="removed", t_seen=10)))
        self.assertTrue(c.pairing_view()["ready"])
        self.assertFalse(c.pairing_view()["active"])
        self.assertFalse(c.toast_queue)

    def test_wake_the_saved_controller_before_trying_a_new_pairing(self):
        c = self.start(pads=[self.PAD], state="running")
        c.on_bt(dict(reply_to="list", ok=True, pads=[dict(address="P0", paired=True)]))
        self.lost()
        self.assertIn("Press Home", c.pairing_view()["line"])
        self.assertIn("For a new controller", c.pairing_view()["line"])

    def test_restrictions_cover_the_frozen_game_immediately(self):
        c = self.start(pads=[self.PAD], state="running")
        self.lost()
        c.on_sup(dict(event="parental", parental=dict(enabled=True, resume_locked=True), reason="sleep"))
        self.assertEqual((c.look(), c.screen), ("content", "home"))
        self.assertIsNone(c.lost_pad)
        self.assertEqual(self.bt.cmds()[-1], "pair_cancel")

    def test_game_ending_without_a_pad_restores_the_library_grace(self):
        c = self.start(pads=[self.PAD], state="running")
        self.lost()
        self.advance(5)
        c.on_sup(dict(event="state", state="idle"))
        self.assertEqual((c.look(), c.screen), ("content", "home"))
        self.advance(3.1)
        self.assertEqual((c.look(), c.screen), ("content", "pairing"))
        self.assertNotIn("overlay", c.pairing_view())

    def silent_mid_game(self):
        c = self.start(pads=[self.PAD], state="running")
        c.on_input({"event": "pads", "pads": [dict(self.PAD, silent=True)]})
        self.lost(why="silent")
        self.assertEqual((c.look(), c.screen), ("overlay", "pairing"))
        self.assertFalse(c.pairing_view()["ready"])
        self.assertEqual(self.rows_status(), ["Not responding"])
        return c

    def test_discovery_about_5_s_into_the_silence(self):
        c = self.silent_mid_game()
        self.advance(4.4)
        self.assertIsNone(self.bt.last("pair_start"), "still within the 8BitDo's own stalls' reach")
        self.advance(0.2)
        self.assertEqual((c.screen, c.state, c.look()), ("pairing", "paused", "overlay"))
        self.assertEqual(self.kinds("pair_open")[-1]["why"], "pad_lost")
        self.assertEqual(self.bt.last("pair_start"), Pairing.START)
        self.assertEqual(self.kinds("no_pad")[-1]["state"], "paused")
        # It shows as not responding on the screen, and when the kernel
        # drops it, it's gone from there.
        self.assertEqual(self.rows_status(), ["Not responding"])
        self.pads()
        self.assertEqual(c.screen, "pairing")
        self.assertEqual(self.rows_status(), [])

    def test_confirmed_removal_starts_discovery_immediately(self):
        c = self.silent_mid_game()
        self.advance(1.5)
        self.pads()
        self.assertTrue(c.pairing_view()["active"])
        self.advance(5)
        self.assertEqual(self.bt.cmds().count("pair_start"), 1)

    def test_a_stall_recovers_without_scanning_or_resuming(self):
        c = self.silent_mid_game()
        self.advance(3.5)
        c.on_input({"event": "pads", "pads": [self.PAD]})
        self.advance(10)
        self.assertTrue(c.pairing_view()["ready"])
        self.assertNotIn("resume", self.sup.cmds())
        self.assertNotIn("pair_start", self.bt.cmds())
        c.on_input({"event": "pads", "pads": [dict(self.PAD, silent=True)]})
        self.advance(3.0)
        self.assertFalse(c.pairing_view()["active"], "a new silence counts from its own start")
        self.advance(1.6)
        self.assertTrue(c.pairing_view()["active"])

    def test_a_timer_that_fires_early_looks_again(self):
        c = self.silent_mid_game()
        due = [(t, fn) for t, fn in self.timers if getattr(fn, "__name__", "") == "silence_due"]
        self.assertEqual(len(due), 1)
        self.timers.remove(due[0])
        self.clock.t += 4.3
        due[0][1]()
        self.assertFalse(c.pairing_view()["active"])
        self.advance(0.3)
        self.assertTrue(c.pairing_view()["active"])

    def test_another_player_can_wait_for_the_missing_pad_or_resume(self):
        c = self.start(pads=[self.PAD], state="running")
        c.say("Ready to play.")
        self.pads("p0", "p1")
        self.pads("p0")
        self.lost(1)
        self.assertEqual(c.look(), "overlay")
        self.assertEqual(c.toast_queue, ["Ready to play."])
        self.assertIn("Player 2", c.pairing_view()["title"])
        self.assertTrue(c.pairing_view()["active"])
        self.assertTrue(c.pairing_view()["ready"])
        self.press("confirm")
        self.assertEqual(self.bt.cmds()[-1], "pair_cancel")
        c.on_sup(dict(reply_to="resume", ok=False, error="could not thaw"))
        self.assertEqual(c.look(), "overlay")
        self.assertTrue(c.pairing_view()["active"])
        self.pads("p0", "p1")
        self.assertFalse(c.pairing_view()["active"])
        self.press("home")
        self.assertEqual(self.sup.cmds()[-1], "home")
        c.on_sup(dict(event="state", state="paused", game="a1"))
        self.assertEqual((c.look(), c.screen), ("content", "home"))

    def test_usb_recovery_without_bluetooth_and_game_exit(self):
        c = self.start(pads=[self.PAD], state="running", bt=False)
        self.pads()
        self.lost()
        self.assertEqual(c.look(), "overlay")
        self.assertIn("USB", c.pairing_view()["line"])
        self.assertNotIn("pair_start", self.bt.cmds())
        c.on_input(dict(event="pads", pads=[dict(self.PAD, layout="playstation")]))
        self.assertTrue(c.pairing_view()["ready"])
        self.assertEqual(c.pairing_view()["confirm"], "×")
        c.on_sup(dict(event="state", state="idle"))
        self.assertEqual((c.look(), c.screen), ("content", "home"))
        self.assertIsNone(c.lost_pad)

    def test_in_the_library_a_silent_pad_still_counts(self):
        """There the kernel decides: the 8BitDo stalled up to 3.5 s sitting
        in the library, and with couchmix-bt's 5 s link
        supervision timeout a pad that's really gone is dropped about as
        soon."""
        c = self.start(pads=[self.PAD])
        c.on_input({"event": "pads", "pads": [dict(self.PAD, silent=True)]})
        self.advance(30)
        self.assertEqual(c.screen, "home")
        self.pads()
        self.advance(3.1)
        self.assertEqual(c.screen, "pairing")

    def test_a_game_started_from_the_library_with_a_long_silent_pad(self):
        """Silent in the library for a while, then a game: it doesn't count
        there, and the game asks for the pause."""
        c = self.start(pads=[self.PAD])
        c.on_input({"event": "pads", "pads": [dict(self.PAD, silent=True)]})
        self.advance(10)
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.advance(0.1)
        self.assertEqual(self.sup.cmds()[-1], "home")
        self.assertEqual(self.sup.last("home")["pause_reason"], "pad_lost")
        c.on_sup(dict(event="state", state="paused", game="a1", pause_reason="pad_lost", lost_pad={}))
        self.assertEqual((c.screen, c.look()), ("pairing", "overlay"))


class Dialogs(Base):
    """Every dialog has two buttons, the action at the left and Cancel at
    the right; left and right move the focus, A presses the focused one, B
    cancels; the focus starts on the action unless it can't be taken back."""

    def suspended(self):
        c = self.connect(games=GAMES + [game("e5", "Epsilon", last_played=NOW - 50)], state="running")
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        return c

    def test_the_switch_question(self):
        c = self.suspended()
        self.press("right", "confirm")  # Epsilon, with Alpha suspended
        d = c.dialog_view()
        self.assertEqual((d["title"], d["yes"], d["no"], d["focus"]),
                         ("Close Alpha and start Epsilon?", "Close and start", "Cancel", "yes"))
        self.press("right", "right")
        self.assertEqual(c.dialog_view()["focus"], "no")
        self.press("confirm")
        self.assertEqual((c.dialog_view(), self.sup.last("quit")), ({}, None), "A on Cancel: nothing sent")
        self.assertEqual(self.kinds("confirm_cancel")[-1]["cmd"], "switch")
        self.press("confirm")
        self.assertEqual(c.dialog_view()["focus"], "yes", "asked again, on the action again")
        self.press("confirm")
        self.assertEqual(self.sup.last("quit")["cmd"], "quit")
        self.assertEqual(c.switch, ("game", "e5"))

    def test_where_each_starts(self):
        c = self.connect(games=GAMES + [game("s9", "Saver", has_save=True, save={"state": "saved"})])
        starts = {}
        c.confirm = {"cmd": "remove", "id": "a1", "name": "Alpha"}
        starts["remove"] = c.dialog_view()["focus"]
        c.confirm = {"cmd": "clear_save", "id": "s9", "name": "Saver"}
        starts["clear_save"] = c.dialog_view()["focus"]
        c.confirm = {"cmd": "forget", "id": "AA:00", "name": "Pad"}
        starts["forget"] = c.dialog_view()["focus"]
        c.confirm = None
        c.ask_power("reboot")
        starts["reboot"] = c.dialog_view()["focus"]
        c.power_ask = None
        c.ask_power("poweroff")
        starts["poweroff"] = c.dialog_view()["focus"]
        c.power_ask = None
        c.on_bt({"event": "prompt", "id": 1, "request": "confirmation", "address": "1C:00"})
        starts["prompt"] = c.dialog_view()["focus"]
        self.assertEqual(starts, {"remove": "no", "clear_save": "no", "forget": "no",
                                  "reboot": "no", "poweroff": "no", "prompt": "yes"})

    def test_bluetooth_prompt_takes_input_over_power_menu_and_delete_dialog(self):
        c = self.connect()
        c.confirm = {"cmd": "remove", "id": "a1", "name": "Alpha"}
        c.power_pressed()
        self.assertTrue(c.power_menu)
        c.on_bt({"event": "prompt", "id": 1, "request": "confirmation", "address": "1C:00"})
        self.press("confirm")
        self.assertEqual((self.bt.last("answer")["accept"], c.power_menu), (True, True))
        self.press("back")
        self.assertEqual((c.power_menu, c.dialog_view()["kind"]), (False, "confirm"))

    def test_a_moved_focus_doesnt_carry_to_the_next(self):
        c = self.connect()
        c.ask_power("reboot")
        self.press("left")
        self.assertEqual(c.dialog_view()["focus"], "yes")
        self.press("back")
        c.ask_power("reboot")
        self.assertEqual(c.dialog_view()["focus"], "no")


class PlayerOrder(Base):
    """Settings > Controllers > Change player order: A on
    each pad in the order wanted; each press goes to couchmix-input as the
    whole numbering (set_slots), so the pads' LEDs follow at once; the pads
    that never press keep their order after the others; B, or Done, ends
    it."""

    PADS = [{"key": "p0", "slot": 0, "name": "Pro Controller", "layout": "nintendo"},
            {"key": "p1", "slot": 1, "name": "DualSense", "layout": "playstation"},
            {"key": "p2", "slot": 2, "name": "Xbox Controller", "layout": "xbox"}]

    def open(self, state="idle"):
        c = self.connect(state=state, **({"games": GAMES} if state == "idle" else {}))
        c.on_input({"event": "pads", "pads": [dict(p) for p in self.PADS]})
        if state == "paused":
            c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        c.on_bt_up()
        c.open_settings("controllers")
        self.press("confirm", "down")
        self.assertEqual(c.pane_key, ("order",))
        self.press("confirm")
        self.assertEqual(c.screen, "order")
        return c

    def tap(self, key, action="confirm"):
        slot = next(p["slot"] for p in self.PADS if p["key"] == key)
        self.c.on_input({"event": "press", "action": action, "slot": slot, "key": key, "repeat": False})

    def rows(self):
        return [(r["label"], r["player"], r["status"]) for r in self.c.order_view()["pads"]]

    def test_a_on_each_pad_in_turn(self):
        c = self.open()
        v = c.order_view()
        self.assertEqual((v["title"], v["line"], v["note"], v["done"]),
                         ("Change player order", "Press A on each controller in the order you want them.", "", ""),
                         "no Done until every pad has pressed")
        self.assertEqual(self.rows(), [("Pro Controller", "Player 1", "Press A"), ("DualSense", "Player 2", "Press ×"),
                                       ("Xbox Controller", "Player 3", "Press A")], "each names its own A")
        self.tap("p2")
        self.assertEqual(self.inp.last("set_slots"), {"cmd": "set_slots", "slots": {"0": "p2", "1": "p0", "2": "p1"}})
        self.assertEqual(self.rows(), [("Xbox Controller", "Player 1", ""), ("Pro Controller", "Player 2", "Press A"),
                                       ("DualSense", "Player 3", "Press ×")],
                         "the rest keep their order after it")
        self.assertEqual(c.order_view()["line"], "Press A on each controller in the order you want them.")
        self.tap("p1")
        self.assertEqual(self.inp.last("set_slots")["slots"], {"0": "p2", "1": "p1", "2": "p0"})
        # couchmix-input numbers them as it was told, and says so.
        c.on_input({"event": "pads", "pads": [{"key": "p2", "slot": 0, "name": "Xbox Controller"},
                                              {"key": "p1", "slot": 1, "name": "DualSense"},
                                              {"key": "p0", "slot": 2, "name": "Pro Controller"}]})
        self.assertEqual([r[0] for r in self.rows()], ["Xbox Controller", "DualSense", "Pro Controller"])
        self.assertEqual(self.inp.cmds().count("set_slots"), 2)
        # A again on one that has pressed, before the last has: nothing
        # (Start finishes early, while A waits for the rest).
        self.tap("p2")
        c.press("confirm", "keyboard")
        self.assertEqual((c.screen, c.order_view()["ready"], c.order_view()["done"]),
                         ("order", False, "Menu  Done"))
        self.assertEqual(self.inp.cmds().count("set_slots"), 2)
        # The last pad: Done comes, focused, and A presses it.
        self.tap("p0")
        self.assertEqual(self.inp.last("set_slots")["slots"], {"0": "p2", "1": "p1", "2": "p0"})
        self.assertEqual((c.order_view()["done"], c.order_view()["ready"]), ("Done", True))
        self.tap("p1")
        self.assertEqual((c.screen, c.section(), c.pane_key), ("settings", "controllers", ("order",)))
        self.assertEqual(self.inp.cmds().count("set_slots"), 3, "nothing more to send")
        self.assertEqual(self.kinds("order_close")[-1]["why"], "done")
        self.assertEqual([p["kind"] for p in self.logged if p["kind"].startswith("order_")],
                         ["order_open", "order_press", "order_press", "order_press", "order_close"])

    def test_start_finishes_early_and_disconnects_unconfirmed_wireless_pads(self):
        c = self.connect()
        pads = [{"key": "aa:00", "slot": 0, "name": "Pro 1", "layout": "nintendo"},
                {"key": "bb:00", "slot": 1, "name": "Pro 2", "layout": "nintendo"},
                {"key": "usb-1", "slot": 2, "name": "Wired Pad", "layout": "xbox"}]
        c.on_input({"event": "pads", "pads": pads})
        c.on_bt_up()
        c.on_bt({"reply_to": "list", "ok": True, "pads": [
            {"address": "AA:00", "name": "Pro 1", "connected": True},
            {"address": "BB:00", "name": "Pro 2", "connected": True},
        ]})
        c.open_settings("controllers")
        self.press("confirm", "down", "confirm")
        self.assertEqual(c.screen, "order")
        # Start before anyone confirms does nothing.
        c.on_input({"event": "press", "action": "start", "slot": 1, "key": "bb:00", "repeat": False})
        self.assertEqual(c.screen, "order")
        # Pad 2 confirms as Player 1.
        c.on_input({"event": "press", "action": "confirm", "slot": 1, "key": "bb:00", "repeat": False})
        v = c.order_view()
        self.assertEqual((v["done"], v["ready"]), ("+  Done", False))
        self.assertIn("Unused wireless controllers will sleep", v["note"])
        # Start finishes early and disconnects unconfirmed wireless AA:00, leaving BB:00 and wired pad alone.
        c.on_input({"event": "press", "action": "start", "slot": 1, "key": "bb:00", "repeat": False})
        self.assertEqual(c.screen, "settings")
        self.assertEqual([m for m in self.bt.sent if m["cmd"] == "disconnect_pad"],
                         [{"cmd": "disconnect_pad", "address": "AA:00"}])
        # Suppresses routine disconnect toast when AA:00 drops.
        toasts_before = list(c.toasts_said)
        c.on_input({"event": "pads", "pads": [pads[1], pads[2]]})
        self.assertEqual(c.toasts_said, toasts_before)

    def test_b_in_order_does_not_disconnect_unconfirmed_wireless_pads(self):
        c = self.connect()
        pads = [{"key": "aa:00", "slot": 0, "name": "Pro 1", "layout": "nintendo"},
                {"key": "bb:00", "slot": 1, "name": "Pro 2", "layout": "nintendo"}]
        c.on_input({"event": "pads", "pads": pads})
        c.on_bt_up()
        c.on_bt({"reply_to": "list", "ok": True, "pads": [
            {"address": "AA:00", "name": "Pro 1", "connected": True},
            {"address": "BB:00", "name": "Pro 2", "connected": True},
        ]})
        c.open_settings("controllers")
        self.press("confirm", "down", "confirm")
        c.on_input({"event": "press", "action": "confirm", "slot": 1, "key": "bb:00", "repeat": False})
        c.on_input({"event": "press", "action": "back", "slot": 1, "key": "bb:00", "repeat": False})
        self.assertEqual(c.screen, "settings")
        self.assertEqual([m for m in self.bt.sent if m["cmd"] == "disconnect_pad"], [])

    def test_b_ends_it_and_keeps_what_was_pressed(self):
        c = self.open()
        self.tap("p1")
        self.tap("p0", "back")
        self.assertEqual(c.screen, "settings")
        self.assertEqual(self.inp.last("set_slots")["slots"], {"0": "p1", "1": "p0", "2": "p2"})
        self.assertEqual(self.kinds("order_close")[-1]["why"], "back")

    def test_from_the_keyboard_enter_is_done_once_every_pad_has_pressed(self):
        c = self.open()
        c.press("confirm", "keyboard")
        self.assertEqual(c.screen, "order", "no Done yet")
        for key in ("p0", "p1", "p2"):
            self.tap(key)
        c.press("confirm", "keyboard")
        self.assertEqual(c.screen, "settings")

    def test_a_pad_arriving_takes_done_away_until_it_presses(self):
        c = self.open()
        for key in ("p0", "p1", "p2"):
            self.tap(key)
        self.assertEqual(c.order_view()["done"], "Done")
        c.on_input({"event": "pads", "pads": [dict(p) for p in self.PADS] + [{"key": "p3", "slot": 3, "name": "Pad"}]})
        self.assertEqual((c.order_view()["ready"], c.order_view()["done"]), (False, "Menu  Done"))
        self.tap("p0")
        self.assertEqual(c.screen, "order", "A on a pad that pressed waits for the new one")
        c.on_input({"event": "press", "action": "confirm", "slot": 3, "key": "p3", "repeat": False})
        self.assertEqual((c.order_view()["done"], c.order_view()["ready"]), ("Done", True))
        # One that hadn't pressed leaving brings it back too.
        c.on_input({"event": "pads", "pads": [dict(p) for p in self.PADS] + [{"key": "p4", "slot": 3, "name": "Pad"}]})
        self.assertEqual((c.order_view()["ready"], c.order_view()["done"]), (False, "+  Done"))
        c.on_input({"event": "pads", "pads": [dict(p) for p in self.PADS]})
        self.assertEqual((c.order_view()["done"], c.order_view()["ready"]), ("Done", True))

    def test_nothing_else_does_anything(self):
        c = self.open()
        for action in ("up", "down", "left", "right", "x", "y", "start", "lb", "rb"):
            self.tap("p0", action)
        self.assertEqual(c.screen, "order")
        self.assertNotIn("set_slots", self.inp.cmds())

    def test_pads_that_come_and_go(self):
        c = self.open()
        self.tap("p1")
        c.on_input({"event": "pads", "pads": [dict(self.PADS[0]), dict(self.PADS[2])]})  # p1 went
        self.assertEqual([r[0] for r in self.rows()], ["Pro Controller", "Xbox Controller"])
        self.assertEqual(self.rows()[0][2], "Press A", "its number is free again")
        self.assertEqual(c.order["pressed"], [])
        c.on_input({"event": "pads", "pads": [dict(self.PADS[0]), dict(self.PADS[2]),
                                              {"key": "p3", "slot": 1, "name": "Pad"}]})
        self.tap("p2")
        self.assertEqual(self.inp.last("set_slots")["slots"], {"0": "p2", "1": "p0", "2": "p3"}, "a new one last")

    def test_more_than_four(self):
        c = self.open()
        pads = [dict(p) for p in self.PADS] + [{"key": f"p{i}", "slot": i, "name": "Pad"} for i in (3, 4)]
        c.on_input({"event": "pads", "pads": pads})
        c.on_input({"event": "press", "action": "confirm", "slot": 4, "key": "p4", "repeat": False})
        self.assertEqual(self.inp.last("set_slots")["slots"], {"0": "p4", "1": "p0", "2": "p1", "3": "p2"})
        self.assertEqual(self.rows()[-1], ("Pad", "", "Press A"), "the fifth has no number")

    def test_with_a_game_suspended_it_says_when(self):
        """The suspended game keeps the order it started with: couchmix-
        input takes the new one for the next start."""
        c = self.open(state="paused")
        self.assertEqual(c.order_view()["note"], "The suspended game keeps its order until it's started again.")
        self.tap("p1")
        self.assertEqual(self.inp.last("set_slots")["slots"], {"0": "p1", "1": "p0", "2": "p2"})
        self.assertEqual(self.kinds("player_order")[-1]["state"], "paused")

    def test_home_or_a_game_takes_it_down(self):
        c = self.open()
        c.press("home", "keyboard")
        self.assertEqual((c.screen, c.order), ("home", None))
        self.setUp()
        c = self.open()
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.assertEqual((c.screen, c.order), ("home", None))

    def test_only_with_a_pad_here(self):
        c = self.connect()
        c.on_input({"event": "pads", "pads": []})
        c.open_settings("controllers")
        self.assertNotIn("Change player order",
                         [r["label"] for g in c.settings_view()["groups"] for r in g["rows"]])

    def test_a_refusal_is_logged(self):
        c = self.open()
        c.on_input({"reply_to": "set_slots", "ok": False, "error": "slots are 0 to 3, one key each"})
        self.assertEqual(self.kinds("order_refused")[-1]["error"], "slots are 0 to 3, one key each")
        self.inp.up = False
        self.tap("p1")
        self.assertEqual(c.toasts_said[-1], "The controllers' service isn't running, so the order can't change right now.")


class ButtonNames(Base):
    """Instructions name the buttons of the pad in use (couchmix-input says
    each pad's layout). A Nintendo pad's A confirms, as couchmix-input
    maps it, so A is A there too."""

    PADS = [{"key": "xb", "slot": 0, "name": "Xbox 360 Controller", "layout": "xbox"},
            {"key": "ns", "slot": 1, "name": "Pro Controller", "layout": "nintendo"},
            {"key": "ps", "slot": 2, "name": "DualSense", "layout": "playstation"}]

    def setUp(self):
        super().setUp()
        self.connect()
        self.c.on_input({"event": "pads", "pads": [dict(p) for p in self.PADS]})

    def pad(self, key, action="right"):
        self.c.on_input({"event": "press", "action": action, "slot": 0, "key": key, "repeat": False})

    def test_player_ones_until_another_pad_presses(self):
        c = self.c
        self.assertEqual(c.glyph("A"), "A")
        self.pad("ps", "left")
        self.assertEqual(c.glyph("A"), "×")
        self.pad("ns", "left")
        self.assertEqual(c.pad_layout(), "nintendo")
        c.open_all()
        c.all_key = ("repo",)
        self.pad("ns", "confirm")
        self.pad("ns", "down")
        self.pad("ns", "down")
        self.pad("ps", "confirm")
        self.assertTrue(c.typing())
        self.pad("xb", "back")
        self.assertEqual(c.pad_layout(), "xbox")

    def test_the_keyboard_keeps_the_last_pads(self):
        c = self.c
        self.pad("ps")
        c.press("right", "keyboard")
        self.assertEqual(c.glyph("A"), "×")

    def test_a_pad_that_goes_hands_over_to_player_one(self):
        c = self.c
        self.pad("ps")
        c.on_input({"event": "pads", "pads": [dict(p) for p in self.PADS[:2]]})
        self.assertEqual(c.glyph("A"), "A")
        c.on_input({"event": "pads", "pads": [{"key": "x", "slot": 0, "layout": 5}]})
        self.assertEqual(c.glyph("A"), "A", "a layout that isn't one")


class Toasts(Base):
    def test_pads_coming_and_going(self):
        c = self.connect()  # the first pads list isn't news
        self.assertEqual(c.toasts_said, [])
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"},
                                               {"key": "p1", "slot": 1, "name": "DualSense"}]})
        c.on_input({"event": "pads", "pads": [{"key": "p1", "slot": 1, "name": "DualSense"}]})
        self.assertEqual(c.toasts_said, ["DualSense (player 2) connected.", "Pad (player 1) disconnected."])

    def test_downloads_done_or_failed(self):
        c = self.connect()
        c.on_sup({"event": "download", "id": "c3", "state": "installed"})
        c.on_sup({"event": "download", "id": "b2", "state": "failed", "error": {"kind": "offline"}})
        c.on_sup({"event": "download", "id": "b2", "state": "failed", "error": {"kind": "offline"}})
        self.assertEqual(c.toasts_said, ["Gamma is ready to play.", "Beta didn't download."])
        c.on_sup({"event": "download", "id": "c3", "state": "failed", "error": {"kind": "no_space"}})
        self.assertEqual(c.toasts_said[-1], "Gamma didn't download: there isn't enough free space.")

    def test_not_on_its_own_page(self):
        c = self.connect()
        c.row_key = ("game", "c3")
        self.press("confirm")
        c.on_sup({"event": "download", "id": "c3", "state": "installed"})
        self.assertEqual(c.toasts_said, [])

    def test_a_crash(self):
        c = self.connect()
        c.on_sup({"event": "terminated", "game": "a1", "reason": "crashed"})
        self.assertEqual(c.toasts_said[-1], "Alpha crashed.")
        c.on_sup({"event": "terminated", "game": "a1", "reason": "quit"})
        self.assertEqual(len(c.toasts_said), 1)

    def test_a_game_the_console_cant_run(self):
        """The supervisor's refusals, at the launch and as the game starts:
        a sentence of the launcher's own, then the supervisor's detail."""
        c = self.connect()
        c.on_sup({"event": "rejected", "game": "a1", "reason": "bad_elf",
                  "detail": "the program bin/game is built for another machine"})
        self.assertEqual(c.toasts_said[-1], "Alpha isn't built for this console. "
                                            "(the program bin/game is built for another machine)")
        c.on_sup({"event": "terminated", "game": "a1", "reason": "missing_library",
                  "detail": "libfoo.so.1"})
        self.assertEqual(c.toasts_said[-1], "Alpha needs software this console doesn't have. (libfoo.so.1)")
        c.on_sup({"event": "terminated", "game": "a1", "reason": "disk_full"})
        self.assertEqual(c.toasts_said[-1], "Alpha ran out of storage space on the console.")
        for reason in ("format_unsupported", "runtime_unsupported", "bad_exec", "bad_env",
                       "bad_tree", "jail_failed"):
            c.on_sup({"event": "rejected", "game": "a1", "reason": reason})
            said = c.toasts_said[-1]
            self.assertTrue(said.startswith("Alpha ") and said.endswith("."), said)
            self.assertNotIn(reason, said)

    def test_too_many_threads(self):
        """The supervisor's tasks_max: a sentence, not the code."""
        c = self.connect(state="running")
        c.on_sup({"event": "terminated", "game": "a1", "cart": "a1", "reason": "tasks_max",
                  "detail": "a new thread was refused at TasksMax=64"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual(c.toasts_said[-1], "Alpha tried to run more threads than this console allows. "
                                            "(a new thread was refused at TasksMax=64)")

    def test_one_at_a_time_in_order(self):
        c = self.connect()
        for text in ("one", "two", "two", "three"):
            c.say(text)
        self.assertEqual(c.next_toast(), "one")
        self.assertEqual(c.next_toast(), "two")
        self.assertEqual(c.next_toast(), "three")
        self.assertIsNone(c.next_toast())

    def test_the_queue_keeps_the_newest(self):
        c = self.connect()
        for i in range(10):
            c.say(f"t{i}")
        self.assertEqual(c.toast_queue, ["t6", "t7", "t8", "t9"])

    def test_the_toasts_kept_are_bounded(self):
        """A pad unplugged twice an hour is a toast each time, for as long
        as the launcher runs: only the latest are kept."""
        c = self.connect()
        for i in range(TOASTS_KEPT + 50):
            c.say(f"t{i}")
        self.assertEqual(len(c.toasts_said), TOASTS_KEPT)
        self.assertEqual(c.toasts_said[-1], f"t{TOASTS_KEPT + 49}")


class Robustness(Base):
    console_class = LauncherMenus  # as the backend builds it

    def test_text_thats_safe_to_draw(self):
        self.assertEqual(safe("Evil\x00Game\ud800\tx"), "EvilGame x")
        c = self.connect(games=[game("e1", "Evil\x00Game\ud800\x1b[2J")])
        self.assertEqual(c.tile(*c.row_items()[0])["name"], "EvilGame[2J")

    def test_a_stale_download_doesnt_outlive_the_supervisor(self):
        c = self.connect()
        c.on_sup({"event": "download", "id": "c3", "state": "downloading", "got": 1, "total": 2})
        c.on_sup_down()
        self.assertEqual(c.downloads, {})

    def test_replies_are_matched_to_games_in_order(self):
        c = self.connect()
        c.download("a1")
        c.download("d4")
        c.on_sup({"reply_to": "download", "ok": False, "error": "already_installed"})
        self.assertEqual(self.kinds("command_refused")[-1]["id"], "a1")
        self.assertEqual(c.toasts_said[-1], "It's already installed.")


    def test_odd_values_from_the_sockets(self):
        """Wrong types, NaNs, huge numbers, NULs and missing fields in
        anything the sockets say: no handler or view raises."""
        rnd = random.Random(5)
        odd = [None, 0, -1, 1.5, 10**30, float("nan"), float("inf"), True, "", "x", "\x00", "\ud800",
               "a" * 3000, [], [1], {}, {"a": 1}]
        states = ["idle", "running", "paused", "launching", "installed", "downloading", "failed",
                  "unplayable", "not_installed"]
        fields = ["id", "name", "state", "url", "size", "has_save", "last_played", "added", "version",
                  "players", "notes", "error", "download", "save", "manifest", "unplayable", "partial",
                  "validation", "has_cart", "reason", "detail"]

        def any_():
            r = rnd.random()
            if r < 0.6:
                return rnd.choice(odd)
            if r < 0.8:
                return rnd.choice(states)
            return {"state": rnd.choice(states), "got": rnd.choice(odd), "total": rnd.choice(odd),
                    "kind": rnd.choice(odd), "reason": rnd.choice(odd)}

        def rec():
            r = {k: any_() for k in rnd.sample(fields, rnd.randint(0, len(fields)))}
            r["id"] = rnd.choice(["a1", "b2", any_()])
            return r

        def sup_msg():
            m = rnd.choice([{"event": rnd.choice(["state", "pad_lost", "terminated", "rejected", "download",
                                                  "library_changed", "saved"])},
                            {"reply_to": rnd.choice(["list", "status", "library", "game", "add", "storage",
                                                     "download", "remove", "clear_save", "resume", "launch",
                                                     "quit"]), "ok": rnd.choice([True, False, any_()])}])
            for k in rnd.sample(["state", "game", "cart", "id", "reason", "detail", "error", "carts", "free",
                                 "got", "total", "slot", "duplicate", "started", "busy"], rnd.randint(0, 6)):
                m[k] = any_()
            if rnd.random() < 0.3:
                m["games"] = [rec() for _ in range(3)]
            if rnd.random() < 0.2:
                m["game"] = rec()
            return m

        for _ in range(300):
            self.setUp()
            c = self.c
            c.state_known = True
            for _ in range(30):
                r = rnd.random()
                if r < 0.5:
                    c.on_sup(sup_msg())
                elif r < 0.6:
                    c.on_input({"event": rnd.choice(["pads", "press"]), "action": rnd.choice(
                        ["up", "confirm", "back", "home", None, 5]), "sent": rnd.choice(["resume", any_()]),
                        "slot": any_(), "pads": rnd.choice([any_(), [{"key": rnd.choice(["k", any_()]),
                                                                      "slot": any_(), "name": any_(),
                                                                      "battery": any_()}]])})
                elif r < 0.7:
                    c.on_bt({"event": rnd.choice(["found", "pairing", "paired", "failed", "session_done", "prompt",
                                                  "connected", None]),
                             "reply_to": rnd.choice([None, "list", "pair_start", "pair_cancel", "status"]),
                             "ok": any_(), "session": rnd.choice([7, any_(), {"id": any_(), "multi": any_()}]),
                             "verdict": "candidate", "pads": rnd.choice([any_(), [{"address": any_(),
                                                                                   "name": any_(),
                                                                                   "battery": any_()}]]),
                             "name": any_(), "address": rnd.choice(["E4:17:D8:00:00:07", any_()]),
                             "reason": any_(), "error": any_(), "result": any_()})
                elif r < 0.75:
                    rnd.choice([c.power_pressed, c.on_bt_up, c.on_bt_down, c.on_input_down])()
                    self.advance(rnd.choice([0, 1, 3.1]))
                else:
                    c.press(rnd.choice(["up", "down", "left", "right", "confirm", "back", "x", "start"]), "pad0",
                            rnd.choice([None, "e4:17:d8:00:00:07"]))
                if rnd.random() < 0.2:
                    c.on_input({"event": "pads", "pads": rnd.choice([[], [{"key": "k", "slot": 0,
                                                                         "layout": any_(), "silent": any_()}]])})
                for view in (c.all_tiles, c.home_view, c.all_view, c.theme_view,
                             c.header_view, c.settings_view, c.page_status_view, c.page_view,
                             c.picker_view, c.pairing_view, c.dialog_view,
                             c.power_view):
                    json.dumps(view())

    def test_presses_are_logged_with_window_focus(self):
        c = self.connect()
        c.window_focused = False
        c.on_input({"event": "press", "action": "right", "slot": 0, "repeat": False})
        self.assertEqual(self.kinds("pad_button")[-1], {"kind": "pad_button", "action": "right", "slot": 0,
                                                        "repeat": False, "focused": False})


class LogFile(unittest.TestCase):
    def test_launcher_jsonl_rotates_by_size(self):
        tmp = tempfile.mkdtemp(prefix="logrot-")
        path = os.path.join(tmp, "launcher.jsonl")
        log = Log(tmp, max_bytes=600)
        for i in range(100):
            log("x", t=i, pad="p" * 20)
        log.close()
        with open(path) as f:
            now = [json.loads(line) for line in f]
        with open(path + ".1") as f:
            before = [json.loads(line) for line in f]
        self.assertLessEqual(os.path.getsize(path), 600)
        self.assertLessEqual(os.path.getsize(path + ".1"), 600)
        self.assertEqual(now[-1]["t"], 99)
        self.assertEqual(before[-1]["t"] + 1, now[0]["t"], "no line lost at the rotation")
        log = Log(tmp, max_bytes=600)  # opened again, it counts what's there
        log("x", t=100, pad="p" * 400)
        log.close()
        self.assertLessEqual(os.path.getsize(path), 600)

    def test_a_stalled_card_doesnt_hold_the_screen(self):
        """The Pi's SD card held one append for 3 to 9.5 s under a big
        synced write: the GUI and render threads that log
        go on regardless."""
        tmp = tempfile.mkdtemp(prefix="logstall-")
        self.addCleanup(shutil.rmtree, tmp, True)
        log = Log(tmp)
        card = threading.Event()
        real = log.append
        log.append = lambda line: (card.wait(5), real(line))
        t = time.monotonic()
        for i in range(50):
            log("painted", t=i)
        self.assertLess(time.monotonic() - t, 0.5, "the caller waited for the card")
        card.set()
        log.flush()
        with open(os.path.join(tmp, "launcher.jsonl")) as f:
            self.assertEqual([json.loads(line)["t"] for line in f], list(range(50)))
        log.close()


if __name__ == "__main__":
    unittest.main()
