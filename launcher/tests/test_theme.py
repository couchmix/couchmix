#!/usr/bin/env python3
"""Theme palettes, contrast invariants, and procedural covers. Standard library only:

  python3 -m unittest tests.test_theme      (from launcher/)
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from couchmix_launcher import covers, theme  # noqa: E402


class Theme(unittest.TestCase):
    def test_appearance_and_focus(self):
        for mode, ground, accent in (("light", "#F4F5F7", "#1D5BFF"), ("dark", "#101527", "#BDFA60")):
            palette = theme.THEMES[mode]
            self.assertEqual((palette["ground"], palette["accent"]), (ground, accent))
            self.assertGreaterEqual(theme.contrast(palette["accentInk"], accent), 4.5)
            for surface in ("ground", "raised", "raised2"):
                self.assertGreaterEqual(theme.contrast(accent, palette[surface]), 3.2, (mode, surface))

    def test_menus_dim_the_page(self):
        for palette in theme.THEMES.values():
            scrim = palette["scrim"]
            self.assertLess(theme.lum(scrim[3:]), theme.lum(palette["ground"]))
            self.assertLess(int(scrim[1:3], 16), 255)
            self.assertGreater(int(scrim[1:3], 16), 0)

    def test_text_on_the_page_and_panels_clears_contrast(self):
        for mode, palette in theme.THEMES.items():
            for surface in ("ground", "raised", "raised2"):
                for ink in ("text", "muted", "sky", "coral"):
                    self.assertGreaterEqual(theme.contrast(palette[ink], palette[surface]), 4.5,
                                            (mode, ink, surface))


class Covers(unittest.TestCase):
    def test_cover_is_deterministic_and_complete(self):
        first = covers.cover("breakout")
        self.assertEqual(first, covers.cover("breakout"))
        self.assertIn(first["bg"], {f["bg"] for f in covers.FAMILIES})
        self.assertTrue(first["shapes"])
        for shape in first["shapes"]:
            for key in ("x", "y", "w", "h", "clip", "rx", "ry", "rw", "rh", "radius", "rot", "border", "color", "fill"):
                self.assertIn(key, shape)

    def test_every_family_turns_up(self):
        seen = {covers.cover(f"game-{i}")["bg"] for i in range(400)}
        self.assertEqual(seen, {f["bg"] for f in covers.FAMILIES})

    def test_hero_motifs(self):
        parts = {"circle": 1, "rainbow": 3, "sunrise": 2, "target": 3, "eclipse": 2, "quarter": 1}
        for kind in covers.HEROES:
            shapes = covers.Shapes()
            shapes.motif(kind, 0, 0, 200, 90, "black", "white", "gray")
            self.assertEqual(len(shapes.out), parts[kind], kind)

    def test_everything_stays_on_the_cover(self):
        for i in range(200):
            for s in covers.cover(f"g{i}")["shapes"]:
                self.assertGreaterEqual(min(s["x"], s["y"]), 0)
                self.assertLessEqual(max(s["x"] + s["w"], s["y"] + s["h"]), 400)

    def test_cover_uri_roundtrip_and_second_color(self):
        gen = covers.gen_cover_uri("github:studio/my game#1")
        self.assertEqual(covers.parse_cover_id(gen[len("image://cover/"):]),
                         ("gen", "github:studio/my game#1", None, 0))
        local = covers.file_cover_uri("dev:a/b", "/tmp/my cover #1.png", 123456789)
        self.assertEqual(covers.parse_cover_id(local[len("image://cover/"):]),
                         ("file", "dev:a/b", "/tmp/my cover #1.png", 123456789))
        spec = covers.cover("breakout")
        self.assertEqual(covers.cover_second(spec), spec["shapes"][0]["color"])
        self.assertEqual(covers.cover_second({}), "#aa90ff")


if __name__ == "__main__":
    unittest.main()
