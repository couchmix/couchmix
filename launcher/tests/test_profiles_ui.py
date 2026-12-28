#!/usr/bin/env python3
"""The profile screens in the launcher, headless (as test_system_ui):
the avatar, the profile menu, Add and Edit profile with the keyboard and
the avatar chooser, Delete's question, Who's playing, and the question before
a switch with a game suspended, in light and dark. Against the fake
library supervisor's design seed and its profiles.

Needs PySide6: in the launcher test image (console/sim/Dockerfile.launcher),
from the repo root,

  docker run --rm -v "$PWD":/repo:ro -w /repo/launcher couchmix-sim-launcher python3 -m unittest -v tests.test_profiles_ui

With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import os
import sys
import tempfile
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from driver import Driver, CONSOLE, qt  # noqa: E402

sys.path.insert(0, CONSOLE)
sys.path.insert(0, os.path.join(CONSOLE, "tests"))

if qt:
    from couchmix_launcher import osk, profiles as prof, theme

SAM = {"id": "p00000001", "name": "Sam", "avatar": 7}
KIM = {"id": "p00000002", "name": "Kim", "avatar": 22}
ONE = [{"id": "default", "name": "Player 1", "avatar": 31}]


class AvatarRegistry(unittest.TestCase):
    def test_session_art_matches_profile_indices(self):
        from pathlib import Path
        from couchmix_launcher import profiles
        from library import avatars

        self.assertEqual(tuple(a.lower() for a in profiles.AVATARS), avatars.AVATAR_SLUGS)
        assets = Path(HERE).parent / "assets" / "avatars"
        self.assertEqual({p.stem for p in assets.glob("*.png")}, set(avatars.AVATAR_SLUGS))


@unittest.skipIf(qt is None, "needs PySide6")
class Profiles(Driver, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="profiles-")
        self.sock = os.path.join(self.tmp, "sup.sock")

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])

    def ready(self, people=None, active="default"):
        """The launcher on home (or Who's playing), the design seed's library in,
        and the profiles the fake was given before it started."""
        import fake_library_supervisor as fls
        self.fake = fls.Fake(types.SimpleNamespace(socket=self.sock, seed="design", play_seconds=600,
                                                   launch_seconds=0.2))
        if people:
            self.fake.handle({"cmd": "fake", "op": "profiles", "profiles": people, "active": active})
        self.fake.start()
        self.addCleanup(self.fake.close)
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.has_profiles and la.look() == "content",
                                  timeout=10))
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


    def readable(self, name, fill_of):
        """Every word in item name holds 4.5:1 against what's under it
        (fill_of(item, fill above) says, or the ground)."""
        t = self.backend.views["theme"]
        seen = []

        def walk(it, fill):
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

    def type_name(self, name):
        """On the pad, key by key, as test_console_profiles does."""
        f = self.la.pform
        for ch in name:
            want = ch.lower()
            target = next(k for row in osk.NAMES for k in row if not k.action and k.label == want)
            if ch.isalpha() and ch.isupper() != f.kb.shift:
                self.tap("y")
            for _ in range(12):
                if f.area == "keys" and f.kb.focused() is target:
                    break
                r = next(i for i, row in enumerate(osk.NAMES) if target in row)
                if f.area != "keys" or f.kb.row < r:
                    self.tap("down")
                elif f.kb.row > r:
                    self.tap("up")
                else:
                    self.tap("right" if f.kb.focused().col < target.col else "left")
            self.tap("a")

    def test_one_profile_is_home_as_before(self):
        la = self.ready()
        self.look("light")
        self.assertEqual((la.screen, la.whos, la.profile), ("home", None, "default"))
        self.assertEqual(self.item("headerAvatar").property("art"), prof.AVATARS[self.fake.profiles[0]["avatar"]])
        self.draw()

    def test_avatar_art_includes_the_disc(self):
        from PySide6.QtGui import QImage

        for art in prof.AVATARS:
            with self.subTest(art=art):
                image = QImage(os.path.join(HERE, "..", "assets", "avatars", art.lower() + ".png"))
                self.assertFalse(image.isNull())
                side = image.width()
                self.assertEqual(side, image.height())
                for edge in (1, side - 2):
                    self.assertEqual(image.pixelColor(edge, side // 2).alpha(), 255)
                    self.assertEqual(image.pixelColor(side // 2, edge).alpha(), 255)
                    for other in (1, side - 2):
                        self.assertEqual(image.pixelColor(edge, other).alpha(), 0)

    # ── the menu, Add, Edit, Delete ──
    def test_visible_wordmark_is_centered_with_navigation(self):
        self.ready(ONE)
        for height in (720, 1080, 2160):
            self.view.resize(height * 16 // 9, height)
            for mode in ("light", "dark"):
                with self.subTest(height=height, mode=mode):
                    self.look(mode)
                    frame = self.draw()
                    left, top, right, bottom = map(round, self.box(self.item("wordmark")))
                    _, tab_top, _, tab_bottom = self.box(self.item("homeTab"))
                    paper = frame.pixelColor(0, 0).lightness()
                    # Measure the sofa and the lowercase letters before the tall h and i.
                    gap = left + (right - left) // 4
                    for start, end in ((left, gap), (gap, (left + right) // 2)):
                        rows = [y for y in range(top, bottom) if any(
                            abs(frame.pixelColor(x, y).lightness() - paper) > 100 for x in range(start, end))]
                        self.assertTrue(rows)
                        self.assertAlmostEqual((rows[0] + rows[-1] + 1) / 2,
                                               (tab_top + tab_bottom) / 2, delta=1)

    def test_avatar_has_equal_visible_gaps_to_controllers_and_gear(self):
        self.ready([{"id": "default", "name": "Sam", "avatar": 22}])
        self.look("dark")
        self.item("clock").setProperty("text", "11:00 AM")
        # Two pads connected lights up the count pill in Theme.accent so its visible edge is crisp.
        self.input({"event": "pads", "pads": [
            {"key": "p0", "slot": 0, "name": "Pad 1"},
            {"key": "p1", "slot": 1, "name": "Pad 2"},
        ]})
        for height in (720, 1080):
            with self.subTest(height=height):
                self.view.resize(height * 16 // 9, height)
                frame = self.draw()

                def visible_edges(name):
                    left, top, right, bottom = map(round, self.box(self.item(name)))
                    # Saturated badge colors can have low HSL lightness even
                    # when a channel is as bright as the clock on Midnight.
                    columns = [x for x in range(left, right) if any(
                        frame.pixelColor(x, y).value() > 165 for y in range(top, bottom))]
                    self.assertTrue(columns, name)
                    return columns[0], columns[-1] + 1

                _, clock_end = visible_edges("clock")
                ctrl_start, ctrl_end = visible_edges("controllers")
                badge_start, badge_end = visible_edges("headerAvatar")
                gear_start, _ = visible_edges("gear")
                self.assertAlmostEqual(badge_start - ctrl_end, gear_start - badge_end, delta=2)
                self.assertAlmostEqual(ctrl_start - clock_end, gear_start - badge_end, delta=4)

    def test_focused_nav_pill_alignment(self):
        self.ready(ONE)
        self.look("light")
        self.tap("up")
        self.tap("right")
        baselines = []
        for name in ("avatar", "gear"):
            self.tap("right", 3 if name == "avatar" else 1)
            with self.subTest(name=name):
                pill = self.item(name)
                self.assertTrue(self.pump(lambda: pill.property("expansion") == 1))
                frame = self.draw()
                left, top, right, bottom = self.box(pill)
                if name == "avatar":
                    badge = self.box(self.item("headerAvatar"))
                    for rim in (badge[0] - left, badge[1] - top, bottom - badge[3]):
                        self.assertAlmostEqual(rim, 10, delta=1)
                label, bounds = next((it, box) for it, box in self.drawn(pill)
                                     if it.property("text") == pill.property("title"))
                ink = label.property("color").lightness()

                def is_ink(x, y):
                    return abs(frame.pixelColor(x, y).lightness() - ink) <= 8

                if name == "gear":
                    # Read the teeth themselves, since the icon canvas includes transparent space.
                    teeth = [(x, y) for x in range(round(left), round(bounds[0]) - 2)
                             for y in range(round(top), round(bottom))
                             if is_ink(x, y)]
                    self.assertTrue(teeth)
                    gx, gy = zip(*teeth)
                    gaps = (min(gx) - left, min(gy) - top, bottom - max(gy) - 1)
                    self.assertLessEqual(max(gaps) - min(gaps), 1)
                baselines.append(bounds[1] + label.baselineOffset())
                pixels = [(x, y) for x in range(round(bounds[0]), round(bounds[2]))
                          for y in range(round(bounds[1]), round(bounds[3]))
                          if is_ink(x, y)]
                self.assertTrue(pixels)
                xs = {x for x, y in pixels}
                # The first glyph is a capital in all three labels. Measure its ink separately
                # so a trailing y or g can't pull the rest of the word above the icon.
                end = next(x for x in range(min(xs), max(xs) + 1) if x not in xs)
                cap = [y for x, y in pixels if x < end]
                self.assertAlmostEqual((min(cap) + max(cap) + 1) / 2, (top + bottom) / 2, delta=1.5)
                self.assertAlmostEqual(right - max(xs) - 1, 20, delta=3)
        self.assertLessEqual(max(baselines) - min(baselines), 0.01)

    def test_header_distinguishes_the_current_page_from_controller_focus(self):
        self.ready(ONE)
        self.look("light")
        home, library = self.item("homeTab"), self.item("library")
        self.tap("up")
        self.tap("right")
        self.assertTrue(home.property("current"))
        self.assertFalse(home.property("on"))
        self.assertTrue(library.property("on"))
        self.assertFalse(library.property("current"))
        self.assertNotEqual(home.property("color"), library.property("color"))
        self.tap("a")
        self.assertTrue(library.property("current"))
        self.assertFalse(library.property("on"))
        self.assertFalse(home.property("current"))
        self.assertEqual(library.property("color").name(), "#0a0a0c")

    def test_header_and_page_stay_aligned_through_a_quick_reversal(self):
        self.ready()
        self.tap("up")
        self.tap("right")
        self.tap("a")
        self.draw()
        grid = self.item("allView")
        resting = self.box(grid)
        logo = self.box(self.item("wordmark"))
        self.tap("up")
        self.tap("right", 3)
        self.tap("a")
        self.assertTrue(self.item("profileMenu").isVisible())
        self.tap("b")
        self.tap("left", 3)
        self.tap("a")
        self.draw()
        self.assertTrue(grid.isVisible())
        self.assertEqual(self.box(grid), resting)
        self.assertEqual(self.box(self.item("wordmark")), logo)
        self.assertFalse(self.item("profileMenu").isVisible())

    def test_profile_form_and_avatar_grid_use_the_same_gutter(self):
        la = self.ready(ONE)
        self.look("light")
        self.backend.wrap(la.open_pform)()
        pane = self.item("profileFormPane")
        for height in (720, 1080):
            self.view.resize(height * 16 // 9, height)
            for area in ("edit", "avatars"):
                if area == "avatars":
                    while la.pform.area not in ("field", "avatar"):
                        self.tap("up")
                    if la.pform.area == "field":
                        self.tap("right")
                    self.tap("a")
                frame = self.draw()
                left, top, right, bottom = self.box(pane)
                gap = 48 * height / 1080
                # Include the heading's font bearings in the comparison with the cover and keys.
                ink = [(x, y) for x in range(round(left + gap) - 4, round(left + gap) + 80)
                       for y in range(round(top + gap) - 4, round(top + gap) + 35)
                       if frame.pixelColor(x, y).lightness() < 80]
                self.assertTrue(ink)
                xs, ys = zip(*ink)
                bounds = self.box(self.item("avatarGrid" if area == "avatars" else "profileKeys"))
                for inset in (min(xs) - left, bounds[0] - left, right - bounds[2], bottom - bounds[3]):
                    self.assertAlmostEqual(inset, gap, delta=2)
                # Add profile's A comes to a point, so at 720 its first dark
                # pixel is a little under the other capitals' tops.
                self.assertAlmostEqual(min(ys) - top, gap, delta=3)
                self.assertLess(bottom, self.view.height())
            self.tap("b")  # return from the chooser to the form

    def test_menu_add_edit_and_delete(self):
        la = self.ready()
        self.tap("up")
        self.tap("right", 4)
        self.assertFalse(self.item("profileMenu").isVisible())
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.item("profileMenu").isVisible() and not self.view.rootObject().property("shelfHome")))
        self.assertTrue(self.item("pageBackground").isVisible())
        self.assertEqual([r["label"] for r in self.backend.views["pmenu"]["rows"]],
                         ["Player 1", "Guest", "Add profile"])

        def menu_fill(it, fill):
            t = self.backend.views["theme"]
            if it.objectName() == "profileMenu":
                return t["ground"]
            if it.property("focused") and it.property("fill"):
                return it.property("fill").name()
            if it.objectName() == "profileCaption" and it.property("color").alpha():
                return it.property("color").name()
            return fill
        self.both("profile-menu", lambda m: (self.on_screen("profileMenu"),
                                             self.readable("profileMenu", menu_fill)))
        self.tap("right", 3)
        self.tap("a")  # Add profile
        self.assertEqual(la.screen, "profile")
        self.assertEqual(self.backend.views["pform"]["title"], "Add profile")
        self.both("profile-add", lambda m: self.on_screen("profileKeys"))
        original_art = self.item("headerAvatar").property("art")
        self.type_name("Sam")
        field_box = self.box(self.item("profileField"))
        preview_box = self.box(self.item("profilePreview"))
        action_box = self.box(self.item("profileActions"))
        keys_box = self.box(self.item("profileKeys"))
        self.assertLess(field_box[2], action_box[0])
        self.assertGreater(preview_box[0], action_box[0])
        self.assertLess(preview_box[2], action_box[2])
        self.assertAlmostEqual(action_box[1], field_box[1], delta=1)
        self.assertAlmostEqual(action_box[2], keys_box[2], delta=1)
        while la.pform.area not in ("field", "avatar"):
            self.tap("up")
        if la.pform.area == "field":
            self.tap("right")
        self.assertEqual(la.pform.area, "avatar")
        self.tap("a")
        self.assertEqual(la.pform.area, "avatars")
        self.tap("left", 7)
        self.tap("up", 3)
        self.tap("down", 2)
        self.tap("right", 3)
        self.both("avatar-picker", lambda _: self.on_screen("avatarGrid"))
        self.assertFalse(any(it.inherits("QQuickText") for it, _ in self.drawn(self.item("avatarGrid"))))
        self.tap("a")
        self.assertEqual(self.item("profilePreview").property("art"), "Robot")
        self.tap("a")
        self.tap("right")
        self.tap("b")
        self.assertEqual(self.item("profilePreview").property("art"), "Robot")
        self.both("profile-add-typed", lambda m: (self.on_screen("profileKeys"),
                                                  self.on_screen("profileActions")))
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.profile and la.profile != "default" and la.screen == "home"))
        self.assertEqual((self.fake.active, self.item("headerAvatar").property("art")), (la.profile, "Robot"))
        self.assertIsNone(la.whos, "nobody asked who's playing")
        # Sam's home: nothing played yet, so not Player 1's order.
        self.assertTrue(self.pump(lambda: not any(g.get("last_played") for g in la.games)))
        self.tap("up")
        self.tap("right", 4)
        self.tap("a")
        self.both("profile-menu-two")
        self.tap("up")
        self.tap("right")
        self.tap("down")
        self.both("profile-edit")
        self.tap("a")
        self.assertEqual(la.pmenu_view()["editor"], "avatar")
        grid = self.item("profileAvatarGrid")
        self.both("profile-avatar-grid", lambda _: self.on_screen("profileAvatarGrid"))
        panel = self.item("profileMenu")
        self.assertAlmostEqual(self.box(grid)[1] - self.box(panel)[1], panel.property("padding"), delta=1)
        portraits = [it for it, _ in self.drawn(grid) if it.objectName() == "avatarArt"]
        self.assertEqual(len(portraits), len(prof.AVATARS))
        current = la.pmenu_view()["cursor"]

        def diameter(index):
            left, _, right, _ = self.box(portraits[index])
            return right - left

        resting = diameter(current + 1)
        self.assertGreater(diameter(current), resting)
        self.tap("right")
        self.assertTrue(self.pump(lambda: abs(diameter(current) - resting) < 0.1
                                  and "focus" not in self.backend.anims
                                  and "focusPulse" not in self.backend.anims))
        focused = diameter(current + 1)
        self.assertGreater(focused, resting)
        self.assertFalse(any(it.inherits("QQuickText") for it, _ in self.drawn(grid)))
        self.assertFalse(any(it.inherits("QQuickText") and it.property("text") == "Choose avatar"
                             for it, _ in self.drawn(self.item("profileMenu"))))
        self.tap("b")
        self.tap("down")
        self.tap("a")
        d = self.backend.views["dialog"]
        self.assertEqual((d["title"], d["focus"]), ("Delete Sam and Sam's saves?", "no"))
        self.both("dialog-delete-profile")
        self.tap("a")  # Cancel
        self.assertEqual((la.screen, len(self.fake.profiles)), ("home", 2))
        self.tap("a")
        self.tap("left")
        self.tap("a")  # Delete
        self.assertTrue(self.pump(lambda: len(self.fake.profiles) == 1 and la.screen == "home"))
        self.assertEqual((la.profile, self.item("headerAvatar").property("art")), ("default", original_art))

    def test_playing_as_guest(self):
        la = self.ready(ONE)
        self.tap("up")
        self.tap("right", 4)
        self.tap("a")
        self.tap("right", 2)
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.profile == prof.GUEST and la.screen == "home"))
        self.assertIsNone(self.fake.active)
        badge = self.item("headerAvatar")

        def outlined():
            return "guestAvatar" in [it.objectName() for it, _ in self.drawn(badge)]
        self.both("home-guest", lambda _: self.assertEqual((outlined(), badge.property("art")), (True, "")))
        self.tap("up")
        self.tap("right", 4)
        self.tap("a")
        words = [it.property("text") for it, _ in self.drawn(self.item("profileMenu")) if it.inherits("QQuickText")]
        self.assertEqual(words, ["Change profile", "Player 1", "Guest", "Add profile"])
        self.both("profile-menu-guest", lambda _: self.on_screen("profileMenu"))
        self.tap("right")
        self.tap("left")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.profile == "default" and la.screen == "home"))
        self.draw()
        self.assertFalse(outlined())

    # ── Who's playing ──
    def test_whos_playing_at_boot(self):
        la = self.ready(ONE + [SAM, KIM], active=SAM["id"])
        self.assertEqual(la.screen, "whos")
        v = self.backend.views["whos"]
        self.assertEqual(([p["name"] for p in v["profiles"]], v["focus"]), (["Player 1", "Sam", "Kim", "Guest"], 1))
        self.assertFalse(self.item("avatar").isVisible(), "no avatar in the top bar: nobody's playing yet")
        self.both("whos-playing", lambda m: (self.on_screen("whosRow"),
                                             self.readable("whosRow", lambda it, fill: fill)))
        self.tap("b")
        self.assertEqual(la.screen, "whos")
        self.tap("right")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.profile == KIM["id"] and la.screen == "home"))
        self.assertEqual(self.item("headerAvatar").property("art"), "Wizard")

    def test_selected_avatar_grows_and_gets_the_focus_outline(self):
        from PySide6.QtGui import QColor

        self.ready(ONE + [SAM], active=SAM["id"])

        def sizes(focused):
            frame = self.draw()
            accent = QColor(self.la.theme_view()["accent"])
            portraits = [bounds for item, bounds in self.drawn(self.item("whosRow"))
                         if item.objectName() == "avatarArt"]
            for index, (left, top, right, _) in enumerate(portraits):
                outline = frame.pixelColor(round((left + right) / 2), round(top - 6))
                delta = max(abs(a - b) for a, b in zip(outline.getRgb(), accent.getRgb()))
                self.assertEqual(delta <= 3, index == focused)
            return [round(right - left) for left, _, right, _ in portraits]

        self.look("light")
        before = sizes(1)
        self.assertEqual(len(before), 3)
        self.assertGreater(before[1], before[0])
        self.tap("left")
        self.look("dark")
        after = sizes(0)
        self.assertEqual(after[1], before[0])
        self.assertGreater(after[0], after[1])

    def test_eight_fit(self):
        people = ONE + [{"id": f"p{i}", "name": n, "avatar": i}
                        for i, n in enumerate(["Sam", "Kim", "Alexandra-Maria", "Jo", "Ravi", "Ana", "Lee"], 1)]
        la = self.ready(people)
        self.assertEqual(la.screen, "whos")
        self.both("whos-playing-eight", lambda m: self.on_screen("whosRow"))
        self.tap("a")
        self.tap("up")
        self.tap("right", 4)
        self.tap("a")
        menu = self.item("profileMenu")
        self.assertTrue(menu.isVisible())
        self.assertEqual(len(la.pmenu_view()["rows"]), 9)
        labels = [it for it, _ in self.drawn(menu) if it.objectName() == "profileLabel"]
        tops = sorted({round(self.box(label)[1]) for label in labels})
        self.assertEqual(len(tops), 3)
        self.assertEqual(sum(round(self.box(label)[1]) == tops[0] for label in labels), prof.GRID_COLUMNS)
        tiles = [self.box(label.parentItem().parentItem()) for label in labels]
        left, top, right, bottom = self.box(self.item("profileGrid"))
        for row_top in {box[1] for box in tiles}:
            row = [box for box in tiles if box[1] == row_top]
            self.assertAlmostEqual(min(box[0] for box in row) - left,
                                   right - max(box[2] for box in row), delta=1)
        self.assertAlmostEqual(min(box[1] for box in tiles) - top,
                               bottom - max(box[3] for box in tiles), delta=1)
        for label in labels:
            if len(label.property("text")) <= 8:
                self.assertFalse(label.property("truncated"), label.property("text"))
        self.assertLess(self.box(menu)[3], self.view.height())
        self.on_screen("profileMenu")

    def test_a_switch_with_a_game_suspended_asks(self):
        la = self.ready(ONE + [SAM])
        self.tap("a")  # Who's playing: Player 1
        self.assertEqual(la.screen, "home")
        self.tap("a")  # the first game starts
        self.assertTrue(self.pump(lambda: la.state == "running", timeout=5))
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and la.look() == "content"))
        self.tap("up")
        self.tap("right", 4)
        self.tap("a")
        self.tap("right", 2)
        self.tap("a")  # Sam
        d = self.backend.views["dialog"]
        self.assertEqual((d["title"], d["yes"], d["focus"]), ("Close Breakout and switch to Sam?", "Close and switch",
                                                              "yes"))
        self.both("dialog-profile-switch")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.profile == SAM["id"] and la.state == "idle" and la.screen == "home",
                                  timeout=5))


if __name__ == "__main__":
    unittest.main()
