#!/usr/bin/env python3
"""All games, Game info and Add a game in the launcher, headless:
drawn in light and dark modes and checked for what they show and where:
nothing off the screen, the focus where the console says.

Needs PySide6: in the launcher test image
(console/sim/Dockerfile.launcher), from the repo root,

  docker run --rm -v "$PWD":/repo:ro -w /repo/launcher couchmix-sim-launcher python3 -m unittest -v tests.test_library_screens

With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import json
import os
import socket
import sys
import tempfile
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from driver import Driver, CONSOLE, qt  # noqa: E402

sys.path.insert(0, os.path.join(CONSOLE, "tests"))

if qt:
    from couchmix_launcher import console, osk
    from couchmix_launcher import library_ui as lib

MODES = ("light", "dark")


class Base(Driver):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="library-")
        self.sock = os.path.join(self.tmp, "sup.sock")

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])

    def start(self, seed="demo", layout="nintendo"):
        """Start the seeded library fixture and connect a controller."""
        import fake_library_supervisor as fls
        self.fake = fls.Fake(types.SimpleNamespace(socket=self.sock, seed=seed, play_seconds=600,
                                                   launch_seconds=0.2))
        self.fake.start()
        self.addCleanup(self.fake.close)
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)
        la = self.launcher()
        self.input({"event": "pads", "pads": [dict(self.PAD, layout=layout)]})
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        return la

    def both(self, name):
        """A shot of what's on screen in light and in dark, back in light."""
        for mode in MODES:
            self.look(mode)
            self.shot(f"{name}-{mode}")
        self.look("light")

    def fake_call(self, msg):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(self.sock)
        s.sendall((json.dumps(msg) + "\n").encode())
        s.recv(65536)
        s.close()

    def on_screen(self, name, size=(1920, 1080)):
        """The named item and its children fit on the screen."""
        self.draw()

        drawn = self.drawn(self.item(name))
        self.assertTrue(drawn, name)
        for it, (left, top, right, bottom) in drawn:
            where = f"{name}: {it.objectName() or type(it).__name__} at {(left, top, right, bottom)}"
            self.assertTrue(left >= 0 and top >= 0 and right <= size[0] and bottom <= size[1], where)
        return drawn

    def under(self, name, kind):
        """The items named kind anywhere under the item named name."""
        out = []

        def walk(it):
            for child in it.childItems():
                if child.objectName() == kind:
                    out.append(child)
                walk(child)
        walk(self.item(name))
        return out


@unittest.skipIf(qt is None, "needs PySide6")
class Design(Base, unittest.TestCase):
    """Library content in both palettes."""

    def test_all_games_in_both_modes(self):
        la = self.start("design")
        self.assertTrue(self.pump(lambda: (la.downloads.get("snowline") or {}).get("state") == "downloading"))
        # From home: its last tile.
        self.tap("right", len(la.row_items()) - 1)
        self.tap("a")
        self.assertEqual((la.screen, la.all_index()), ("all", 0))
        self.assertEqual([t["name"] for t in self.backend.all_.rows],
                         [*(lib.display_name(g) for g in la.games), "Add owner/repo"])
        snow = next(t for t in self.backend.all_.rows if t["key"] == "game:snowline")
        self.assertEqual((snow["brief"], snow["tone"], snow["icon"], snow["progress"]), ("", "sky", "busy", 0.35))
        for mode in MODES:
            self.look(mode)
            self.shot(f"design-all-{mode}")
            self.assertTrue(self.item("pageBackground").isVisible())


@unittest.skipIf(qt is None, "needs PySide6")
class AllGames(Base, unittest.TestCase):
    def more_games(self, n):
        """n more installed games, played longest ago."""
        now = time.time()
        with self.fake.lock:
            for i in range(n):
                gid = f"extra{i:02d}"
                self.fake.games[gid] = dict(id=gid, name=f"Extra {i + 1}",
                                            state="installed", has_cart=True, size=1_000_000, players=1,
                                            version="1", net_domains=[], network=None, added=now - 99 * 86400)
        self.fake.changed()

    def tiles(self):
        """The grid's tiles that are drawn: [(item, box)]."""
        return [(t, self.box(t)) for t in self.under("allView", "allTile") if t.isVisible()]

    def test_two_whole_rows_the_next_peeking_and_the_grid_slides_to_it(self):
        """Two rows, whole, and the next peeking in under
        them, its top quarter in view, so it's plain there's more.
        Its badges wait until it's in view: the clip would
        cut through them."""
        la = self.start()
        self.more_games(8)
        self.assertTrue(self.pump(lambda: len(la.all_items()) > 2 * console.COLS))
        la.open_all()
        self.draw()
        view = self.box(self.item("allView"))
        row_top = round(self.tiles()[1][1][1])  # an unfocused tile in the first row
        peek_top = row_top + 2 * (246 + 40)
        self.assertEqual(round(view[1]), row_top - 28)
        whole = [(t, b) for t, b in self.tiles() if round(b[1]) < peek_top]
        peek = [(t, b) for t, b in self.tiles() if round(b[1]) == peek_top]
        self.assertEqual(len(whole), 2 * console.COLS)
        self.assertEqual(len(peek), min(console.COLS, len(la.all_items()) - 2 * console.COLS))
        self.assertEqual(round(view[3]) - peek_top, round(246 / 4), "a quarter of a tile")
        self.assertTrue(all(t.property("badge") == "" for t, _ in peek), "no badges cut in half")
        self.assertEqual(len(self.tiles()), len(whole) + len(peek), "nothing below the peek")
        self.both("all-games-more")

        # Down twice: the grid slides up a row, and the row that left is
        # clipped at the view's top, under the heading.
        self.tap("down", 2)
        self.assertEqual((la.all_index(), self.backend.views["allGames"]["row"]), (2 * console.COLS, 1))
        self.draw()
        focused = next(b for t, b in self.tiles() if t.property("focused"))
        self.assertAlmostEqual((focused[1] + focused[3]) / 2, row_top + 286 + 123, places=3, msg="center of the second row")
        self.assertGreaterEqual(focused[3] - focused[1], 266)
        self.assertLess(focused[3], peek_top, "pulse stays above the next row")
        self.assertGreaterEqual(min(round(b[1]) for it, b in self.drawn(self.item("allView"))), round(view[1]))
        self.shot("all-games-scrolled")
        target = la.all_items()[la.all_index()][0][1]
        self.tap("start")
        self.assertEqual((la.screen, la.page), ("game", target))
        self.tap("b")
        self.assertEqual((la.screen, self.backend.views["allGames"]["row"]), ("all", 1))
        self.tap("up", 2)
        self.assertEqual(self.backend.views["allGames"]["row"], 0)

    def test_large_library_virtualizes_delegates_and_reorders_cleanly(self):
        la = self.start()
        self.more_games(60)
        self.assertTrue(self.pump(lambda: len(la.all_items()) >= 60))
        la.open_all()
        self.draw()
        # GridView only instantiates visible rows + cacheBuffer, not all 60+ games.
        instantiated = self.under("allView", "allTile")
        self.assertLess(len(instantiated), 40)
        self.assertGreaterEqual(len(self.tiles()), 3 * console.COLS)
        reordered = list(reversed(la.games))
        self.backend.wrap(la.on_sup)({"reply_to": "library", "ok": True, "games": reordered})
        self.draw()
        self.assertLess(len(self.under("allView", "allTile")), 40)
        self.assertTrue(any(t.property("focused") for t, _ in self.tiles()))

    def test_library_hints_and_start_open_game_info(self):
        la = self.start()
        la.open_all()
        for width, height in ((1280, 720), (1920, 1080)):
            self.view.resize(width, height)
            self.draw()
            self.assertTrue(self.item("libraryHints").isVisible())
            self.on_screen("libraryHints", (width, height))
            self.assertLess(self.box(self.item("allView"))[3], self.box(self.item("libraryHints"))[1])
        first_gid = la.all_items()[0][0][1]
        self.assertEqual(la.all_view()["hint"]["info"], "+")
        self.tap("start")
        self.assertEqual((la.screen, la.page), ("game", first_gid))
        self.tap("b")
        self.assertEqual((la.screen, la.all_index()), ("all", 0))
        # Add owner/repo hides Game info shortcut and ignores Start.
        la.all_key = ("repo",)
        self.backend.refresh()
        self.draw()
        self.assertEqual(la.all_view()["hint"], {"button": "A", "label": "Add owner/repo"})
        self.tap("start")
        self.assertEqual((la.screen, la.page), ("all", None))

    def test_badges(self):
        """Active downloads have an icon-only badge, including before the size is known."""
        la = self.start()
        la.open_all()
        self.assertTrue(self.pump(lambda: any(t["badge"].startswith("Downloading")
                                              for t in self.backend.all_.rows)))
        rows = {t["name"]: t for t in self.backend.all_.rows}
        self.assertEqual((rows["Missing"]["brief"], rows["Missing"]["tone"]), ("Failed", "coral"))
        self.assertEqual((rows["Neon Drift"]["brief"], rows["Neon Drift"]["tone"]), ("Can't play", "coral"))
        self.assertEqual((rows["Lantern Keep"]["brief"], rows["Lantern Keep"]["tone"]), ("", "muted"))
        # A download whose size isn't known: no percentage, ever.
        with self.fake.lock:
            self.fake.games["nosize1"] = dict(id="nosize1", name="No Size",
                                              state="not_installed", network=None, added=time.time(),
                                              _plan={"speed": 0, "total": None})
            self.fake.start_download("nosize1")
        self.fake.changed()
        self.assertTrue(self.pump(lambda: (la.downloads.get("nosize1") or {}).get("state") == "downloading"))
        tile = next(t for t in self.backend.all_.rows if t["key"] == "game:nosize1")
        self.assertEqual((tile["badge"], tile["brief"], tile["progress"]), ("Downloading", "", -1.0))
        self.draw()
        disc = [b for b in (self.box(it) for it in self.under("allView", "tileBadge") if it.isVisible())
                if b[2] - b[0] < 60]
        self.assertTrue(disc, "a download with no percentage is its icon in a disc")
        self.assertEqual(round(disc[0][2] - disc[0][0]), round(disc[0][3] - disc[0][1]))
        self.both("all-games-badges")

    def test_checked_game_shows_update_pill_on_home_and_in_the_library(self):
        la = self.start()
        gid = "github:example/probe/probe"
        with self.fake.lock:
            self.fake.games[gid]["update_needed"] = True
        self.fake.changed()
        self.assertTrue(self.pump(lambda: la.game_rec(gid).get("update_needed")))
        for view in ("homeShelfFeed", "allView"):
            if view == "allView":
                la.open_all()
            self.draw()
            badge = next(b for b in self.under(view, "tileBadge")
                         if b.isVisible() and b.parentItem().property("name") == "Probe")
            tile = badge.parentItem()
            self.assertEqual((tile.property("badge"), badge.property("words"), tile.property("tone"),
                              tile.property("icon"), tile.property("progress")),
                             ("Update available", "Update", "sky", "busy", -2.0))
            self.assertGreater(badge.width(), badge.height())

    def test_download_progress_changes_the_badge_ring(self):
        la = self.start()
        la.open_all()
        gid = next(game["id"] for game in la.games if lib.display_name(game) == "Lantern Keep")
        self.pump(timeout=.4)  # let the Library pane settle before sampling its tiles
        samples = []
        for got in (25, 75):
            self.fake.emit(gid, "downloading", got, 100)
            self.assertTrue(self.pump(lambda: (la.downloads.get(gid) or {}).get("got") == got))
            image = self.draw()
            badge = next(item for item in self.under("allView", "tileBadge")
                         if item.isVisible() and item.parentItem().property("name") == "Lantern Keep")
            self.assertEqual(badge.property("words"), "")
            self.assertEqual(badge.width(), badge.height())
            left, top, right, bottom = self.box(badge)
            # Six o'clock changes from the faint track to the filled arc.
            ring_point = round((left + right) / 2), round(bottom - (bottom - top) * .08)
            ring = image.pixelColor(*ring_point)
            left, top, right, bottom = self.box(badge.parentItem())
            cover = image.pixelColor(round((left + right) / 2), round(bottom - 6))
            samples.append((ring, cover))
        self.assertNotEqual(samples[0][0], samples[1][0])
        self.assertEqual(samples[0][1], samples[1][1])
        for mode in MODES:
            with self.subTest(mode=mode):
                self.look(mode)
                fill = self.draw().pixelColor(*ring_point)
                self.assertEqual(fill.name().upper(), la.theme_view()["accent"])


@unittest.skipIf(qt is None, "needs PySide6")
class GameInfo(Base, unittest.TestCase):
    def open(self, name):
        la = self.la
        gid = next(g["id"] for g in la.games if lib.display_name(g).startswith(name))
        la.open_game(gid)
        self.assertTrue(self.pump(lambda: "save" in (la.page_rec or {})))  # the full record
        return gid

    def test_support_dialog_shows_one_qr_and_the_entire_host_in_both_modes(self):
        la = self.start(seed="channels")
        gid = next(g["id"] for g in la.games if g["name"] == "Comet Dash")
        host = "ko-fi.com.example.org"
        url = f"https://{host}/arcade?from=tv#support"
        with self.fake.lock:
            self.fake.games[gid].update(data_bytes=123, save={"state": "saved"})
            self.fake.support[gid] = {"host": host, "url": url, "expires_at": int(time.time()) + 600}
        self.open("Comet Dash")
        self.assertTrue(self.pump(lambda: la.page_support))
        self.assertEqual(la.page_actions(), [("Play", "play"), ("Details", "details"),
                                             ("Support developer", "support"), ("Uninstall", "remove")])
        self.assertEqual(la.page_index(), 0)
        self.draw()
        self.assertFalse(self.item("repoQr").isVisible())
        self.on_screen("buttons")
        for label in self.under("buttons", "pageActionLabel")[2:]:
            self.assertEqual(label.property("font").pixelSize(), 32)
            self.assertFalse(label.property("truncated"))
        self.both("game-info-support")
        width = self.item("buttons").width()
        self.tap_to("Support developer")
        self.tap("a")
        self.assertFalse(self.item("repoQr").isVisible())
        self.assertEqual(self.item("buttons").width(), width)
        self.assertTrue(self.item("supportQr").isVisible())
        self.assertEqual(self.item("supportHost").property("text"), host)
        self.assertEqual(self.item("supportGame").property("text"), "Comet Dash")
        self.assertEqual(self.backend.views["dialog"]["qr"], console.qr.encode(url))
        self.both("support-developer")
        self.tap("b")
        self.assertFalse(self.item("repoQr").isVisible())
        self.assertEqual(la.page_actions()[la.page_index()][1], "support")
        with self.fake.lock:
            host = ".".join(["w" * 62] * 4)
            url = f"https://{host}/".ljust(458, "x")
            title = "<b>" + "W" * 249 + "</b>"
            self.fake.games[gid]["title"] = title
            self.fake.support[gid] = {"host": host, "url": url, "expires_at": int(time.time()) + 600}
            self.fake.changed()
        self.assertTrue(self.pump(lambda: la.page_support and la.page_support["url"] == url))
        self.view.resize(1280, 720)
        self.tap("a")
        self.on_screen("supportPanel", (1280, 720))
        self.assertEqual(self.item("supportGame").property("text"), title)
        self.assertFalse(self.item("supportGame").property("truncated"))
        self.assertEqual(self.item("supportHost").property("text"), host)
        self.assertFalse(self.item("supportHost").property("truncated"))
        self.shot("support-long")
        with self.fake.lock:
            self.fake.support.clear()
            self.fake.catalog_generation += 1
            self.fake.broadcast({"event": "catalog_changed", "catalog_generation": self.fake.catalog_generation})
        self.assertTrue(self.pump(lambda: not la.support_open and not la.pending["game"]))
        self.assertEqual(la.page_index(), 0)
        self.assertFalse(self.item("repoQr").isVisible())
        self.assertNotIn("Support developer", self.backend.views["page"]["actions"])

    def test_hardware_note_stays_visible_on_a_full_game_page(self):
        la = self.start()
        self.open("Probe")
        warning = "Made for faster consoles — may run slowly on this one."
        la.page_rec["hardware_compat"] = {"status": "warn", "warnings": [warning]}
        la.page_rec["notes"] = ["Publisher note."] * 10
        self.view.resize(1280, 720)
        drawn = self.on_screen("hardwareNote", size=(1280, 720))
        self.assertEqual(drawn[0][0].property("text"), warning)
        self.assertIn("Play", self.backend.views["page"]["actions"])

    def test_overview_prioritizes_the_game_and_keeps_management_in_details(self):
        la = self.start()
        self.open("Blocks Party")
        for width, height in ((1280, 720), (1920, 1080)):
            self.view.resize(width, height)
            self.draw()
            self.assertEqual(la.page_view()["actions"], ["Play", "Details", "Uninstall"])
            self.assertFalse(self.item("repoQr").isVisible())
            self.assertFalse(self.item("pageSubtitle").isVisible())
            self.assertFalse(self.item("details").isVisible())
            self.assertFalse(self.item("backToGame").isVisible())
            self.assertFalse(self.item("pageState").isVisible())
            labels = [it.property("text") for it, _ in self.on_screen("about", (width, height))]
            self.assertIn("Up to 4 players", labels)
            self.assertIn(la.page_rec["description"], labels)
            self.assertNotIn(lib.size_text(la.page_rec), labels)
            cover = self.item("pageCover")
            self.assertGreater(cover.property("paintedWidth"), width * .40)
            self.assertLess(self.box(cover)[2], self.box(self.item("pageName"))[0])
            self.assertLess(self.box(self.item("gameDescription"))[3], self.box(self.item("buttons"))[1])
            first, second, third = self.under("buttons", "pageButton")[:3]
            self.assertLess(self.box(first)[2], self.box(second)[0])
            self.assertAlmostEqual(self.box(third)[0], self.box(self.item("buttons"))[0], delta=1)
            self.assertGreater(self.box(third)[1], self.box(first)[3])
            third_label = self.under("buttons", "pageActionLabel")[2]
            self.assertLess(self.box(third_label)[0], (self.box(third)[0] + self.box(third)[2]) / 2)
            self.open_details()
            self.draw()
            self.assertTrue(self.item("details").isVisible())
            self.assertFalse(self.item("gameDescription").isVisible())
            hint = self.item("backToGame")
            self.assertTrue(hint.isVisible())
            _, top, right, bottom = self.box(hint)
            self.assertAlmostEqual(right, self.box(self.item("pageName"))[2], delta=1)
            self.assertTrue(height * .9 < bottom < height)
            for section in ("buttons", "details"):
                self.assertLess(self.box(self.item(section))[3], top)
            self.assertIn("Uninstall", la.page_view()["actions"])
            self.tap("b")
            self.assertEqual(la.page_actions()[la.page_index()][1], "details")
            self.tap("left")

    def test_long_description_pages_in_whole_lines_without_moving_focus(self):
        la = self.start()
        self.open("Probe")
        la.page_rec.update(description="A surprisingly long game description. " * 48 + "The end.")
        self.view.resize(1280, 720)
        self.on_screen("about", (1280, 720))
        pager, text = self.item("descriptionPager"), self.item("gameDescription")
        self.assertTrue(pager.isVisible())
        self.assertTrue(text.property("text").endswith("The end."))
        self.assertGreater(pager.property("pages"), 1)
        self.tap("rb")
        self.draw()
        self.assertEqual(pager.property("current"), 1)
        self.assertLess(text.y(), 0)
        self.assertAlmostEqual(text.y() % text.property("lineHeight"), 0)
        self.tap("lb", 2)
        self.draw()
        self.assertEqual(pager.property("current"), pager.property("pages") - 1)
        self.assertLessEqual(self.box(text)[3], self.box(pager)[1])
        self.assertEqual(la.page_index(), 0)
        self.open_details()
        self.assertEqual(la.detail_page, 0)

    def test_game_jacket_and_action_columns_at_both_tv_sizes(self):
        la = self.start()
        self.open("Probe")
        la.page_rec.update(players=8, playtime_s=30, size=3_000_000_000_000)
        self.open_details()
        for width, height in ((1280, 720), (1920, 1080)):
            self.view.resize(width, height)
            for action in ("down", "up"):
                self.tap(action)
                self.draw()
                left, _, right, bottom = self.box(self.item("pageCover"))
                self.assertEqual(round(left), width // 16)
                self.assertEqual(round(self.box(self.item("wordmark"))[0]), round(left))
                self.assertGreaterEqual(right - left, width * .3)
                qr = self.box(self.item("repoQr"))
                self.assertTrue(left < qr[0] < qr[2] <= right and bottom < qr[1] < qr[3] < height)
                title = self.box(self.item("pageName"))
                self.assertGreater(title[0], right)
                self.assertLessEqual(self.box(self.item("gameHighlights"))[2], title[2] + 1)
                self.assertEqual(self.box(self.item("buttons"))[0], title[0])
                labels = self.under("buttons", "pageActionLabel")
                self.assertEqual(len(labels), 4)
                for label in labels:
                    self.assertAlmostEqual(self.box(label)[0], self.box(labels[0])[0], delta=1)
                self.assertLess(max(self.box(b)[2] for b in self.under("buttons", "pageButton")),
                                self.box(self.item("details"))[0])
            self.assert_qr("https://github.com/example/probe")

    def test_long_action_list_and_fact_pages_are_independently_reachable(self):
        la = self.start(seed="channels")
        self.open("Comet Dash")
        la.page_rec.update(
            description="Jump to the next planet. " * 6, has_shared_save=True, has_data=True, data_bytes=999,
            save={"state": "saved"}, content_notes=[], internet=True, multi_profile=True,
            hardware_compat={"status": "warn", "warnings": ["Made for faster consoles."]},
            notes=["First note.", "Last note."])
        self.open_details()
        self.view.resize(1280, 720)
        self.draw()
        actions = la.page_actions()
        self.assertGreater(len(actions), self.item("buttons").property("capacity"))
        for index, (label, _) in enumerate(actions):
            if index:
                self.tap("down")
            buttons = [b for b in self.under("buttons", "pageButton") if b.isVisible()]
            focused = [b for b in buttons if b.property("focused")]
            self.assertEqual([b.property("index") for b in focused], [index], label)
            self.assertGreaterEqual(focused[0].height(), 40)
        self.on_screen("buttons", (1280, 720))
        self.assertTrue(self.item("detailPager").isVisible())
        pager, back = self.box(self.item("detailPager")), self.box(self.item("backToGame"))
        self.assertLess(pager[2], back[0])
        self.assertAlmostEqual(pager[3], back[3], delta=1)
        seen = set()
        for _ in range(self.item("details").property("pages")):
            seen.update(it.property("text") for it, _ in self.on_screen("details", (1280, 720)))
            self.tap("rb")
        self.assertTrue({"Installed release", "Downloads", "Last note."} <= seen)
        self.assertEqual(self.item("details").property("current"), 0)
        self.tap("lb")
        self.assertEqual(self.item("details").property("current"), self.item("details").property("pages") - 1)
        self.assertEqual(la.page_index(), len(actions) - 1)
        self.tap("b", 2)
        self.open("Comet Dash")
        self.assertEqual(la.detail_page, 0)

    def test_game_page_shares_the_home_background_and_flat_is_solid(self):
        la = self.start(seed="design")
        self.look("light")
        home = self.draw()
        self.open("Mansion")
        page = self.draw()
        self.assertNotEqual(page.pixelColor(48, 624), self.view.rootObject().property("ground"))
        self.assertEqual(page.copy(0, 400, 64, 680), home.copy(0, 400, 64, 680))
        la.wallpaper = "flat"
        for mode in MODES:
            self.look(mode)
            frame = self.draw()
            for x, y in [(0, 0), (48, 624), (1500, 320), (1919, 1079)]:
                self.assertEqual(frame.pixelColor(x, y), self.view.rootObject().property("ground"))

    def test_every_state_in_both_modes(self):
        """Installed, asking for the network, downloading, failed, can't be
        played, not installed with a save, and a name too long to fit:
        only the available facts and every button in view."""
        la = self.start()
        for name in ("Probe", "Blocks Party", "Starfield Racer", "Missing", "Neon Drift", "Lantern Keep",
                     "The Extraordinarily"):
            self.open(name)
            v = self.backend.views["page"]
            values = [f["value"] for f in v["facts"]]
            self.assertFalse({"Creator", "Description", "Details"} & {f["label"] for f in v["facts"]}, name)
            self.assertFalse({lib.NOT_PROVIDED, lib.NOT_KNOWN} & set(values), name)
            if la.page_rec["state"] in ("installed", "unplayable"):
                self.assertIn("Uninstall", v["actions"], name)
            self.on_screen("about")
            self.on_screen("buttons")
            self.both("game-info-" + name.split()[0].lower())
            self.open_details()
            v = self.backend.views["page"]
            if la.page_rec["state"] in ("installed", "unplayable"):
                self.assertIn("Uninstall", v["actions"], name)
            self.on_screen("about")
            self.on_screen("details")
            if v["actions"]:
                self.on_screen("buttons")
            drawn = [it.property("text") for it, _ in self.drawn(self.item("buttons")) if it.property("text")]
            self.assertEqual(drawn, v["actions"], name)
            self.both("game-details-" + name.split()[0].lower())
            la.close_game()
        self.open("Probe")
        self.assertEqual(self.backend.views["page"]["actions"], ["Play", "Details", "Uninstall"])
        self.open_details()
        self.assertEqual(self.backend.views["page"]["actions"],
                         ["Check for update", "Block internet", "Clear save data", "Uninstall"])
        facts = {f["label"]: f["value"] for f in self.backend.views["page"]["facts"]}
        self.assertEqual(facts["Save data"], "Last written 20 minutes ago")

    def test_toggle_internet_and_clear_shared_downloads_from_the_controller(self):
        la = self.start()
        gid = self.open("Probe")
        with self.fake.lock:
            self.fake.games[gid]["data_bytes"] = 2_000_000
        self.fake.changed()
        self.assertTrue(self.pump(lambda: la.page_rec.get("has_data")))
        self.open_details()
        self.tap_to("Block internet")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.page_rec.get("internet") is False))
        self.assertEqual(la.page_actions()[la.page_index()][0], "Allow internet")
        self.tap_to("Clear downloaded data")
        self.tap("a")
        self.assertEqual(la.dialog_view()["focus"], "no")
        self.tap("left")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.page_rec.get("has_data") is False))
        self.assertIn("Clear save data", self.backend.views["page"]["actions"])
        self.assertNotIn("Clear downloaded data", self.backend.views["page"]["actions"])

    def test_the_focus_moves_with_the_buttons(self):
        la = self.start()
        self.open("Blocks Party")
        self.assertEqual(la.page_actions()[0][0], "Play")
        self.tap("right")
        self.draw()
        buttons = self.under("buttons", "pageButton")
        self.assertEqual([i for i, button in enumerate(buttons) if button.property("focused")], [1])
        button = buttons[1]
        left, _, right, _ = self.box(button)
        self.assertGreater(right - left, button.width())
        self.shot("game-info-focus")

    def test_downloading_then_ready(self):
        la = self.start()
        self.open("Lantern Keep")
        self.tap("a")  # Install
        self.assertTrue(self.pump(lambda: (la.downloads.get(la.page) or {}).get("state") == "downloading"))
        self.assertEqual(la.page_actions(), [("Details", "details")])
        self.assertEqual(self.backend.views["pageStatus"]["icon"], "busy")
        self.both("game-info-downloading")
        self.assertTrue(self.pump(lambda: la.page_rec.get("state") == "installed", timeout=15))
        self.assertEqual(la.page_actions()[0][0], "Play")
        self.shot("game-info-ready")

    def test_suspended(self):
        la = self.start()
        gid = next(g["id"] for g in la.games if g.get("name") == "Probe")
        la.row_key = ("game", gid)
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        self.assertEqual(la.home_view()["browse"]["hint"],
                         {"button": "A", "label": "Resume Probe", "close": "X", "info": "+"})
        self.tap("start")
        self.assertEqual((la.screen, la.page), ("game", gid))
        self.assertEqual(la.page_actions(), [("Resume", "resume"), ("Details", "details"), ("Close game", "close")])
        self.draw()
        self.assertFalse(self.item("pageState").isVisible())
        self.both("game-info-suspended")
        self.tap("x")
        self.assertEqual(self.backend.views["dialog"]["title"], "Close Probe?")
        self.tap("b")
        self.tap("a")  # Resume
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.fake_call({"cmd": "quit"})




@unittest.skipIf(qt is None, "needs PySide6")
class At720p(Base, unittest.TestCase):
    """A TV in 720p: the same screens, scaled, still on the screen and
    fully on screen."""

    def test_the_three_screens(self):
        la = self.start()
        self.view.resize(1280, 720)
        la.open_all()
        self.assertTrue(self.pump(lambda: self.drawn(self.item("allView"))))
        self.on_screen("allView", (1280, 720))
        self.shot("all-games-1280x720")
        la.open_game(next(g["id"] for g in la.games if g.get("name") == "Blocks Party"))
        self.assertTrue(self.pump(lambda: "save" in (la.page_rec or {})))
        for part in ("about", "buttons"):
            self.on_screen(part, (1280, 720))
        self.shot("game-info-1280x720")
        self.open_details()
        for part in ("about", "buttons", "details"):
            self.on_screen(part, (1280, 720))
        self.shot("game-details-1280x720")
        la.close_game()
        la.start_search(repo=True)
        self.draw()
        self.assertTrue(la.editing_search)


@unittest.skipIf(qt is None, "needs PySide6")
class CoverArt(Base, unittest.TestCase):
    """A cart's cover art, a real PNG, drawn on its tile, in Game info and
    on the starting screen: a library game's cover_file and a dev cart's
    entry in the list's covers."""

    ART = "#e0109a"

    def png(self, path, color):
        from PySide6.QtGui import QColor, QImage
        img = QImage(64, 64, QImage.Format.Format_RGB32)
        img.fill(QColor(color))
        self.assertTrue(img.save(path, "PNG"))
        return path

    def art_on(self, item, color=ART):
        """Whether item's cover shows color a third of the way down its
        middle, clear of the name and its shade: the image, drawn (the
        Canvas loads it on its own time)."""
        from PySide6.QtGui import QColor
        want = QColor(color)
        for _ in range(15):
            img = self.draw()
            left, top, right, bottom = self.box(item)
            got = img.pixelColor(round((left + right) / 2), round(top + (bottom - top) / 3))
            if max(abs(got.red() - want.red()), abs(got.green() - want.green()),
                   abs(got.blue() - want.blue())) <= 4:
                return True
        return False

    def tile_named(self, name):
        return next(t for t in self.continue_playing_tiles() if t.property("name") == name)

    def test_cover_light_follows_generated_and_local_art_on_home_and_in_library(self):
        la = self.start("design")
        la.wallpaper = "cover"
        la.wallpaper_strength = 100
        self.look("dark")

        def corner():
            return self.draw().pixelColor(20, 20)

        before = corner()
        art = self.png(os.path.join(self.tmp, "pink.png"), self.ART)
        self.fake_call({"cmd": "fake", "op": "cover", "id": "breakout", "file": art})
        self.assertTrue(self.pump(lambda: la.game_rec("breakout").get("cover_file") == art))
        pink = corner()
        self.assertGreater(pink.red(), pink.green() + 40)
        self.assertNotEqual(before, pink)
        self.tap("right")
        next_game = corner()
        self.assertNotEqual(next_game, pink)
        self.tap("up")
        self.tap("right")
        self.tap("a")
        self.assertEqual(la.screen, "all")
        self.assertEqual(corner(), pink)
        self.tap("right")
        self.assertEqual(corner(), next_game)

    def test_discover_uses_generated_art_until_the_cached_image_arrives(self):
        from pathlib import Path

        c = self.start("design")
        self.assertTrue(self.pump(lambda: "" not in c.search_pending))
        gid = "github:studio/orbit/orbit"
        game = {"id": gid, "name": "Orbit", "cover_ref": "main", "source": "github",
                "state": "not_installed", "cover_url": "https://raw.githubusercontent.com/studio/orbit/main/cover.png"}
        c.discover = [game]
        c.cover_pending.add((gid, "main"))
        before = c.cards([(("game", gid), game)], covers_visible=True)[0]
        self.assertNotIn("image", before["cover"])
        image = self.png(str(Path(self.tmp, "cover.jpg")), self.ART)
        c.on_sup({"reply_to": "github_cover", "ok": True, "id": gid, "ref": "main", "cover_file": image})
        self.backend.refresh()
        self.tap("down", 2)
        self.pump(timeout=.35)
        tile = next(it for it in self.under("homeShelfFeed", "shelfTile") if it.property("name") == "Orbit")
        self.assertTrue(self.art_on(tile))

    def test_wide_art_is_fitted_only_on_the_game_page(self):
        from PySide6.QtGui import QColor, QImage

        la = self.start("design")
        path = os.path.join(self.tmp, "wide.png")
        wide = QImage(200, 100, QImage.Format.Format_RGB32)
        wide.fill(QColor(self.ART))
        self.assertTrue(wide.save(path))
        self.fake_call({"cmd": "fake", "op": "cover", "id": "breakout", "file": path})
        self.assertTrue(self.pump(lambda: la.game_rec("breakout").get("cover_file") == path))
        tile = self.tile_named("Breakout")
        self.assertTrue(self.art_on(tile))

        # At this size both images use the same 266 px raster bucket.
        # A cached square tile must not replace the uncropped 2:1 cover.
        self.view.resize(624, 351)
        self.assertTrue(self.pump(lambda: self.view.rootObject().width() == 624))
        la.open_game("breakout")
        cover = self.item("pageCover")
        self.assertEqual(cover.property("rasterSide"), 266)
        self.assertTrue(self.pump(lambda: cover.property("artworkReady")
                                  and "screen" not in self.backend.anims))
        frame = self.draw()
        left, top, right, bottom = self.box(cover)
        mid = round((left + right) / 2)
        for fraction in (.2, .3, .7, .8):
            pixel = frame.pixelColor(mid, round(top + (bottom - top) * fraction))
            self.assertEqual(pixel.name() == self.ART, .25 < fraction < .75,
                             f"fraction={fraction}, pixel={pixel.name()}")

    def test_a_library_games_cover_on_its_tile_its_page_and_the_starting_screen(self):
        la = self.start("design")
        self.view.rootObject().setProperty("focusPulseAmount", 0.0)
        art = self.png(os.path.join(self.tmp, "cover.png"), self.ART)
        self.assertFalse(self.art_on(self.tile_named("Breakout")), "the generated cover first")
        self.fake_call({"cmd": "fake", "op": "cover", "id": "breakout", "file": art})
        self.assertTrue(self.pump(lambda: la.game_rec("breakout").get("cover_file") == art))
        self.assertTrue(self.art_on(self.tile_named("Breakout")))
        self.assertFalse(self.art_on(self.tile_named("Planetoid")), "only the game with art")
        self.both("cover-art-home")
        la.open_game("breakout")
        self.assertTrue(self.pump(lambda: la.screen == "game" and self.backend.views["page"].get("cover", {})
                                  .get("image")))
        self.assertTrue(self.art_on(self.item("pageCover")))
        self.shot("cover-art-game-info")
        self.tap("b")
        self.fake.args.launch_seconds = 4.0
        self.fake_call({"cmd": "launch", "game": "breakout"})
        self.assertTrue(self.pump(lambda: self.backend.look_ == "launching", 4))
        self.assertTrue(self.art_on(self.item("launchCover")))
        self.shot("cover-art-starting")
        self.fake_call({"cmd": "quit"})



if __name__ == "__main__":
    unittest.main()
