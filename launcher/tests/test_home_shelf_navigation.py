"""Controller navigation within and across the Home viewport in the launcher."""
import os
import sys
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from test_library_screens import Base, qt  # noqa: E402


@unittest.skipIf(qt is None, "requires PySide6")
class HomeShelfNavigation(Base, unittest.TestCase):

    def start_empty(self):
        """The launcher on a library with nothing in it: no game, no dev cart."""
        import fake_library_supervisor as fls
        self.fake = fls.Fake(types.SimpleNamespace(socket=self.sock, seed="empty", play_seconds=600,
                                                   launch_seconds=0.2))
        self.fake.start()
        self.addCleanup(self.fake.close)
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)
        la = self.launcher()
        self.input({"event": "pads", "pads": [dict(self.PAD, layout="nintendo")]})
        self.assertTrue(self.pump(lambda: la.has_library and la.look() == "content"))
        return la

    def test_an_empty_library_says_how_to_get_a_game_on(self):
        la = self.start_empty()
        browse = la.home_view()["browse"]
        self.assertEqual([r["title"] for r in browse["rows"]], ["Get started", "Discover"])
        self.assertEqual([c["kind"] for c in browse["rows"][0]["cards"]], ["search", "repo", "devmode"])
        self.assertEqual(self.item("homeAction").property("text"), "Search catalog")
        self.draw()
        cards = self.under("homeShelfFeed", "startCard")
        self.assertEqual([c.property("title") for c in cards], ["Search catalog", "Add owner/repo", "Pair a laptop"])
        self.assertAlmostEqual(self.box(cards[0])[0], 120, delta=14)
        self.assertAlmostEqual(self.box(cards[-1])[2], 1800, delta=6)
        images = self.under("homeShelfFeed", "startArt")
        self.assertEqual(len(images), 3)
        self.assertTrue(all(image.property("progress") == 1 for image in images))
        self.tap("a")
        self.assertEqual(la.screen, "search")
        self.tap("home")
        self.tap("right", 2)
        self.tap("a")
        self.assertEqual(la.screen, "devmode")
        self.tap("b")
        self.assertEqual(la.screen, "home")

    def test_a_library_with_games_replaces_get_started(self):
        la = self.start(seed="design")
        self.assertNotIn("Get started", [r["title"] for r in la.home_view()["browse"]["rows"]])

    def test_cards_and_covers_keep_the_panel_border_inside_the_focus_ring(self):
        la = self.start_empty()
        self.view.rootObject().setProperty("focusPulseAmount", 0)
        self.assertTrue(self.pump(lambda: la.discover))
        self.tap("down")
        for mode, height in (("light", 1080), ("dark", 720)):
            self.look(mode)
            self.view.resize(height * 16 // 9, height)
            frame = self.draw()
            cards = self.under("homeShelfFeed", "startCard")
            covers = [t for t in self.under("homeShelfFeed", "shelfTile") if t.isVisible()]
            self.assertTrue(covers[0].property("ring"))
            for item in (cards[0], covers[0], covers[1]):
                left, top, right, bottom = self.box(item)
                for x, y in ((left - 1, (top + bottom) / 2), ((left + right) / 2, top - 1)):
                    self.assertEqual(frame.pixelColor(round(x), round(y)).name().upper(),
                                     la.theme_view()["raised2"], (mode, item.objectName(), x, y))

    def test_home_hints_match_the_shelf_and_controller(self):
        la = self.start(seed="design")
        self.assertEqual(la.home_view()["browse"]["hint"],
                         {"button": "A", "label": "Play Breakout", "info": "+"})
        self.input({"event": "pads", "pads": [dict(self.PAD, layout="playstation")]})
        self.assertEqual(la.home_view()["browse"]["hint"]["button"], "×")
        self.tap("up")
        self.assertFalse(self.item("homeHints").isVisible())
        self.tap("down")
        self.tap("down")
        self.assertEqual(la.home_view()["browse"]["hint"]["info"], "≡")
        self.tap("down")
        self.assertTrue(self.item("homeHints").isVisible())
        hint = la.home_view()["browse"]["hint"]
        self.assertNotIn("info", hint)
        self.assertNotIn("close", hint)
        self.assertTrue(hint["label"].startswith("View "))

    def test_focus_outline_is_visible_at_the_shelf_edges(self):
        self.start(seed="design")
        self.view.rootObject().setProperty("focusPulseAmount", 0)
        for mode, height in (("light", 720), ("dark", 1080)):
            self.look(mode)
            self.view.resize(height * 16 // 9, height)
            for row in range(3):
                if row:
                    self.tap("down")
                self.pump(timeout=.32)
                frame = self.draw()
                tile = next(t for t in self.under("homeShelfFeed", "shelfTile") if t.property("ring"))
                x, y, right, bottom = self.box(tile)
                offset = 7 * height / 1080
                for sx, sy in [(x - offset, (y + bottom) / 2), ((x + right) / 2, bottom + offset),
                               ((x + right) / 2, y - offset), (right + offset, (y + bottom) / 2)]:
                    self.assertEqual(frame.pixelColor(round(sx), round(sy)).name().upper(),
                                     self.la.theme_view()["accent"], (mode, row, sx, sy))
            self.tap("home")

    def test_library_and_search_from_the_home_header(self):
        la = self.start(seed="design")
        self.tap("up")
        self.tap("right")
        self.tap("a")
        self.assertEqual(la.screen, "all")
        self.draw()
        self.assertTrue(self.item("libraryHints").isVisible())
        self.tap("home")
        self.tap("up")
        self.tap("right", 2)
        self.tap("a")
        self.assertEqual(la.screen, "search")
        self.tap("a")
        self.assertTrue(la.editing_search)
        self.backend.wrap(la.type_text)("plan")
        self.tap("start")
        self.assertEqual(la.search_query, "plan")

    def test_search_key_keeps_focus_across_both_rows(self):
        la = self.start_empty()
        self.tap("a", 2)  # Search catalog, then edit
        self.tap("down", 4)
        self.tap("right", 3)
        self.assertEqual(la.search_keys.focused().label, "itch:")
        [itch_key] = [k for k in self.under("searchKeyboard", "searchKey") if k.property("focused")]
        self.tap("right")
        self.assertEqual(la.search_keys.focused().label, "Search")
        [search] = [k for k in self.under("searchKeyboard", "searchKey") if k.property("focused")]
        self.assertLess(search.y(), itch_key.y())
        self.assertAlmostEqual(search.y() + search.height(), itch_key.y() + itch_key.height())
        self.tap("left")
        self.assertTrue(itch_key.property("focused"))

    def test_start_opens_game_info_and_library_tab_shows_matching_hints(self):
        la = self.start(seed="design")
        self.tap("down")
        self.pump(timeout=.35)
        self.assertEqual((la.screen, la.shelf), ("shelves", 1))
        self.tap("right")
        key, _ = la.entries(la.shelf)[1]
        self.tap("start")
        self.assertEqual((la.screen, la.page), ("game", key[1]))
        self.tap("b")
        self.assertEqual((la.screen, la.shelf, la.item_index), ("shelves", 1, 1))
        # Full Library tab shows matching bottom hints without overlapping the grid.
        la.open_all()
        self.draw()
        self.assertTrue(self.item("libraryHints").isVisible())
        self.assertEqual(la.all_view()["hint"],
                         {"button": "A", "label": "Play Breakout", "info": "+"})
        self.assertLess(self.box(self.item("allView"))[3], self.box(self.item("libraryHints"))[1])
        self.on_screen("libraryHints")
        self.tap("up")
        self.assertFalse(self.item("libraryHints").isVisible())
        self.tap("down")
        self.assertTrue(self.item("libraryHints").isVisible())
        self.tap("start")
        self.assertEqual((la.screen, la.page), ("game", la.all_items()[0][0][1]))
        self.tap("b")
        self.assertEqual(la.screen, "all")

    def test_last_row_stops_at_the_bottom_padding(self):
        self.start(seed="design")
        feed = self.item("homeShelfFeed")
        last = len(self.la.home_view()["browse"]["rows"]) - 1
        self.tap("down", last)
        self.pump(timeout=.35)
        self.assertEqual(self.la.shelf, last)
        end = feed.y()
        self.assertFalse(self.item("homeBottomFade").isVisible())

        # Moving focus up leaves the last row at its resting card size.
        self.tap("up")
        self.pump(timeout=.35)
        self.assertEqual(feed.y(), end)
        card_bottom = max(self.box(t)[3] for t in self.under("homeShelfFeed", "shelfTile"))
        self.assertAlmostEqual(card_bottom, self.view.height() - 180)
        # Shadows can extend past the cards but must stay clear of the hints.
        self.assertLess(max(bounds[3] for _, bounds in self.drawn(feed)), self.box(self.item("homeHints"))[1])

        self.tap("up")
        self.pump(timeout=.35)
        self.assertGreater(feed.y(), end)
        self.assertTrue(self.item("homeBottomFade").isVisible())

    def test_shelf_fades_only_toward_the_outer_edge(self):
        self.start(seed="design")
        self.tap("down", 2)
        self.pump(timeout=.3)
        for name in ("homeTopFade", "homeBottomFade"):
            with self.subTest(name=name):
                grab = self.item(name).grabToImage()
                self.assertTrue(self.pump(lambda: not grab.image().isNull()))
                image = grab.image()
                alpha = [image.pixelColor(image.width() // 2, y).alpha() for y in range(image.height())]
                if name == "homeBottomFade":
                    alpha.reverse()
                self.assertGreater(alpha[0], 240)
                self.assertLess(alpha[-1], 16)
                self.assertTrue(all(inner <= outer + 1 for outer, inner in zip(alpha, alpha[1:])), alpha)

    def test_shelf_fade_preserves_the_pattern_between_headings(self):
        la = self.start(seed="design")
        la.wallpaper_strength = 100
        self.look("light")
        frame = self.draw()
        edge = self.item("homeBottomFade")
        y = round(self.box(edge)[3]) - 4  # the opaque end of the fade
        edge.setVisible(False)
        bare = self.draw()
        # Clear of the Discover label, the wash should match the original
        # paper within the rounding error of scaling the cached raster.
        for x in range(350, 1000, 10):
            a, b = frame.pixelColor(x, y), bare.pixelColor(x, y)
            self.assertLessEqual(max(abs(i - j) for i, j in zip(a.getRgb(), b.getRgb())), 3, x)

    def test_window_only_moves_when_focus_crosses_an_edge(self):
        self.start(seed="design")
        feed = self.item("homeShelfFeed")
        viewport = feed.parentItem()
        top = feed.y()
        self.assertGreater(self.box(feed)[1], self.box(self.item("topBar"))[3])
        self.assertFalse(self.item("homeTopFade").isVisible())
        self.assertTrue(self.item("homeBottomFade").isVisible())
        self.tap("down")
        self.pump(timeout=.3)
        self.assertEqual(self.la.shelf, 1)
        self.assertEqual(feed.y(), top)

        # Couch Co-op, the last shelf, isn't all in view: the feed moves up
        # until it is, and no further.
        self.tap("down")
        self.pump(timeout=.3)
        middle = feed.y()
        self.assertLess(middle, top)
        self.assertGreaterEqual(middle + viewport.property("pitch"), viewport.property("edgeFadeHeight"))
        self.assertTrue(self.item("homeTopFade").isVisible())
        self.assertFalse(self.item("homeBottomFade").isVisible())
        self.tap("up")
        self.pump(timeout=.3)
        self.assertEqual(self.la.shelf, 1)
        self.assertEqual(feed.y(), middle)

        self.tap("up")
        self.pump(timeout=.3)
        self.assertEqual(self.la.screen, "home")
        self.assertEqual(feed.y(), top)
