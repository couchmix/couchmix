#!/usr/bin/env python3
"""The launcher itself, headless: the backend and its QML in an offscreen
window, driven with pad presses and keys against the fake library
supervisor (console/tests/fake_library_supervisor.py): the screens, the
clear frame before a launch, the gate behind a game, toasts, and QML
that never warns.

Needs PySide6: in the launcher test image
(console/sim/Dockerfile.launcher), from the repo root,

  docker run --rm -v "$PWD":/repo:ro -w /repo/launcher couchmix-sim-launcher python3 -m unittest -v tests.test_launcher_ui

With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import gc
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from driver import Driver, CONSOLE, qt  # noqa: E402

sys.path.insert(0, os.path.join(CONSOLE, "tests"))

from couchmix_launcher import render

if qt:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    from couchmix_launcher import backend, console, osk, sockets
    from couchmix_launcher import library_ui as lib


def bt_call(path, **msg):
    """One command to couchmix-bt, and its reply."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(path)
        s.sendall((json.dumps(msg) + "\n").encode())
        f = s.makefile("rb")
        while True:
            reply = json.loads(f.readline())
            if reply.get("reply_to") == msg["cmd"]:
                return reply


@unittest.skipIf(qt is None, "needs PySide6")
class Headless(Driver, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ui-")
        self.sock = os.path.join(self.tmp, "sup.sock")

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])

    def start_fake(self, play_seconds=0.6, seed="demo"):
        import fake_library_supervisor as fls
        args = types.SimpleNamespace(socket=self.sock, seed=seed, play_seconds=play_seconds,
                                     launch_seconds=0.5)
        self.fake = fls.Fake(args)
        self.fake.start()
        self.addCleanup(self.fake.close)
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)

    def fake_call(self, msg):
        """Send the fake supervisor a command on a connection of our own."""
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(self.sock)
        s.sendall((json.dumps(msg) + "\n").encode())
        s.recv(65536)
        s.close()

    def ready(self):
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        return la

    def test_generated_cover_stays_inside_the_rounded_corners(self):
        self.start_fake(seed="empty")
        with self.fake.lock:
            self.fake.games["dev:base-profile"] = {"id":"dev:base-profile","name":"Base Profile",
                                                  "state":"installed","players":1}
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.games and la.look() == "content"))
        tile = next(item for item in self.continue_playing_tiles() if item.property("name") == "Base Profile")
        # Keep the focus outline in both frames. It runs through the corner samples.
        cover = next(child for child in tile.childItems() if child.objectName() == "tileCover")
        self.view.rootObject().setProperty("focusPulseAmount", 0.0)
        for width, height in ((1920, 1080), (1280, 720)):
            with self.subTest(width=width):
                self.view.resize(width, height)
                cover.setOpacity(1)
                self.pump(timeout=0.4)
                shown = self.draw()
                left, top, right, bottom = map(round, self.box(tile))
                cover.setOpacity(0)
                background = self.draw()
                # Include the outermost row and column; a fractional canvas
                # side used to leave a one-pixel square around the curve.
                for x in (*range(left - 1, left + 4), *range(right - 4, right + 1)):
                    for y in (*range(top - 1, top + 4), *range(bottom - 4, bottom + 1)):
                        self.assertEqual(shown.pixel(x, y), background.pixel(x, y), (x, y))
                self.assertNotEqual(shown.pixel(right - 30, top + 30), background.pixel(right - 30, top + 30))

    def test_held_game_pulses_while_its_neighbor_stays_still(self):
        self.ready()
        tiles = self.continue_playing_tiles()

        def width(tile):
            left, _, right, _ = self.box(tile)
            return right - left

        # Focus entry does a single bounce pulse while neighbors stay still,
        # then settles to a fixed width with no idle animation running.
        neighbor = width(tiles[1])
        self.assertTrue(self.pump(lambda: width(tiles[0]) > 265, timeout=1))
        self.assertAlmostEqual(width(tiles[1]), neighbor)
        left, _, right, _ = self.box(tiles[0])
        self.assertAlmostEqual((left + right) / 2, sum(self.box(tiles[0].parentItem())[::2]) / 2, delta=0.01)
        self.assertTrue(self.pump(lambda: "focusPulse" not in self.backend.anims and width(tiles[0]) < 260, timeout=1))
        self.assertAlmostEqual(width(tiles[1]), neighbor)

        # Moving focus triggers the one-shot bounce on the new tile, then settles.
        self.tap("right")
        self.assertTrue(self.pump(lambda: width(tiles[1]) > 265, timeout=1))
        self.assertAlmostEqual(width(tiles[0]), neighbor)
        self.assertTrue(self.pump(lambda: "focusPulse" not in self.backend.anims and width(tiles[1]) < 260, timeout=1))
        self.assertAlmostEqual(width(tiles[0]), neighbor)




    def test_ctrl_v_pastes(self):
        la = self.ready()
        la.start_search(repo=True)
        QGuiApplication.clipboard().setText("studio/pasted")
        self.key(Qt.Key_V, "v", Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(la.search_keys.text, "studio/pasted")
        self.key(Qt.Key_Home)
        self.assertEqual(la.search_keys.cursor, 0)

    def test_a_held_key_repeats_only_where_a_pad_would(self):
        """A held key that repeats on a pad (the arrows) repeats; one that
        doesn't (Enter, Start) doesn't: a held Enter must not press Uninstall
        in the confirm its first press opened."""
        la = self.ready()
        self.key(Qt.Key_F3)  # Game info
        self.assertEqual(la.screen, "game")
        self.assertEqual(self.backend.views["page"]["actions"], ["Play", "Details", "Uninstall"])
        self.key(Qt.Key_Down)
        self.key(Qt.Key_Down, repeat=True)
        self.assertEqual(self.backend.views["page"]["focus"], 2)
        self.key(Qt.Key_Return)
        self.assertEqual(la.confirm["cmd"], "remove")
        self.key(Qt.Key_Left)  # onto Uninstall
        for _ in range(5):
            self.key(Qt.Key_Return, repeat=True)
        self.assertIsNotNone(la.confirm, "the held Enter didn't answer the question")
        self.assertEqual(self.logged("remove_press"), [])
        self.key(Qt.Key_Escape)
        self.assertIsNone(la.confirm)


    def test_pad_home_is_left_to_couchmix_input(self):
        """couchmix-input pauses the game itself; the launcher sending home
        too would get an error back."""
        la = self.ready()
        sent = []
        orig = la.sup.send
        la.sup.send = lambda **m: sent.append(m["cmd"]) or orig(**m)
        la.state = "running"
        self.input({"event": "press", "action": "home", "slot": 0, "key": "test-pad", "sent": "home"})
        self.assertNotIn("home", sent)
        self.assertEqual(self.logged("home_press")[-1]["sent"], "home")
        # F1 on a real keyboard isn't a pad: the launcher sends it.
        self.key(Qt.Key_F1)
        self.assertEqual(sent, ["home"])
        la.state = "idle"

    def test_home_over_a_game_and_nothing_drawn_behind_it(self):
        """Home suspends the game: home, its tile first, focused and marked
        Suspended. A on it resumes; X asks to close it."""
        self.start_fake(play_seconds=30)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        self.tap("right")
        self.tap("a")  # Hello GL starts
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.assertTrue(self.backend.gate.closed)
        swaps = self.backend.frames.count
        self.pump(timeout=0.5)
        self.assertEqual(self.backend.frames.count, swaps, "no frames while the game is in front")
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.logged("painted")
                                  and self.logged("painted")[-1]["state"] == "paused"))
        self.assertEqual((self.backend.look_, la.screen), ("content", "home"))
        tile = self.shelf_cards()[0]
        self.assertEqual((tile["name"], tile["badge"]), ("Hello GL", "Suspended"))
        self.assertEqual(self.shelf_index(), 0)
        self.shot("home-suspended")
        self.tap("right")
        self.assertEqual(self.shelf_index(), 1)
        self.tap("left")
        self.tap("a")  # Resume
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        self.tap("x")
        self.assertEqual(self.backend.views["dialog"]["title"], "Close Hello GL?")
        self.shot("close-suspended")
        self.tap("a")  # Close game
        self.assertTrue(self.pump(lambda: la.state == "idle" and la.look() == "content", timeout=8))
        self.assertEqual(self.shelf_cards()[la.row_index()]["badge"], "")
        self.assertEqual(self.logged("hidden_frame"), [])

    def test_home_and_focus_do_not_repaint_cached_canvases(self):
        """Focus changes, Home/Resume and theme switches reuse cached covers."""
        self.start_fake(play_seconds=30)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        self.look("dark")
        self.draw()

        prov = self.backend.cover_provider
        self.assertGreater(prov.requests, 0)
        base = prov.requests
        wallpaper_paints = []
        self.item("wallpaperArt").painted.connect(lambda: wallpaper_paints.append(True))
        # Moving focus on Home scales tiles without re-rasterizing covers or paper.
        self.tap("right")
        self.draw()
        self.tap("left")
        self.draw()
        self.assertEqual(prov.requests, base)
        self.assertFalse(wallpaper_paints)

        # First Home after launching the already-first game only adds the
        # Suspended badge: unchanged covers stay in Qt's texture cache.
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.logged("painted")
                                  and self.logged("painted")[-1]["state"] == "paused"))
        self.draw()
        self.assertEqual(prov.requests, base)

        # Second Home after Resume also reuses the covers.
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        self.draw()
        self.assertEqual(prov.requests, base)

        # Switching appearance updates the page without re-rasterizing covers.
        self.look("light")
        self.draw()
        self.assertEqual(self.item("pageBackground").property("color").name(), "#f4f5f7")
        self.assertTrue(wallpaper_paints, "the paper has a different palette")
        self.assertEqual(prov.requests, base)

        self.fake_call({"cmd": "quit"})
        self.assertTrue(self.pump(lambda: la.state == "idle" and la.look() == "content", timeout=8))
        self.assertEqual(self.logged("hidden_frame"), [])

    def test_release_skips_refresh_and_home_return_keeps_delegates(self):
        la = self.ready()
        self.draw()
        before = self.continue_playing_tiles()
        prov = self.backend.cover_provider
        base_requests = prov.requests

        refreshes = []
        orig_refresh = self.backend.refresh
        def count_refresh(*a, **kw):
            refreshes.append(1)
            return orig_refresh(*a, **kw)
        self.backend.refresh = count_refresh
        try:
            self.input({"event": "release", "t": time.monotonic(), "action": "right", "slot": 0, "key": "test-pad"})
            self.assertEqual(refreshes, [], "button release must not trigger refresh()")
        finally:
            self.backend.refresh = orig_refresh

        # Game info loads just the selected game's larger jacket. Changing
        # focus and returning to Home reuse the existing textures.
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "game"))
        self.draw()
        self.assertGreaterEqual(self.item("pageCover").property("rasterSide"), self.item("pageCover").width())
        page_requests = prov.requests
        self.assertLessEqual(page_requests, base_requests + 1)
        self.tap("down")
        self.draw()
        self.assertEqual(prov.requests, page_requests)
        self.tap("b")
        self.assertTrue(self.pump(lambda: la.screen == "home"))
        self.draw()
        self.assertEqual(self.continue_playing_tiles(), before)
        self.assertEqual(prov.requests, page_requests)

    def test_settings_reuses_delegates_and_download_tick_keeps_discover_cover(self):
        la = self.ready()
        self.assertEqual(self.backend.cover_loader._max_cached, 24)

        def section_items():
            return [ch for ch in self.item("setSections").childItems() if ch.objectName() == "setSection"]

        # Settings reuses section delegates across presses and across close/reopen.
        la.open_settings()
        self.assertTrue(self.pump(lambda: la.screen == "settings"))
        self.draw()
        sections = section_items()
        self.assertGreaterEqual(len(sections), 5)
        self.tap("down", 2)
        self.draw()
        self.assertEqual(section_items(), sections)
        self.tap("up", 2)
        self.draw()
        self.assertEqual(section_items(), sections)
        self.tap("b")
        self.assertTrue(self.pump(lambda: la.screen == "home"))
        la.open_settings()
        self.assertTrue(self.pump(lambda: la.screen == "settings"))
        self.draw()
        self.assertEqual(section_items(), sections)
        self.tap("b")
        self.assertTrue(self.pump(lambda: la.screen == "home"))

        # A downloading Discover game keeps its cached catalog cover across progress ticks.
        cover_path = os.path.join(self.tmp, "discover-cover.png")
        from PySide6.QtGui import QColor, QImage
        img = QImage(32, 32, QImage.Format.Format_ARGB32)
        img.fill(QColor("#e84393"))
        self.assertTrue(img.save(cover_path))
        gid = "github:studio/discover-dl"
        la.discover = [{"id": gid, "name": "Discover DL", "cover_ref": "abc123", "state": "not_installed"}]
        la.cover_cache[(gid, "abc123")] = (cover_path, la.clock())
        self.backend.on_sup({"event": "download", "id": gid, "state": "downloading", "got": 100, "total": 1000})
        self.backend.refresh()
        self.draw()
        disc_row = next(r for s in self.backend.shelves_ for r in s.rows if r["key"] == f"game:{gid}")
        self.assertTrue(disc_row["hasArtwork"], "initial Discover download card uses cover_cache")
        orig_url = disc_row["coverUrl"]
        # Second progress tick takes the O(1) download fast path.
        self.backend.wrap(self.backend.on_sup)(
            {"event": "download", "id": gid, "state": "downloading", "got": 500, "total": 1000}
        )
        disc_row_after = next(r for s in self.backend.shelves_ for r in s.rows if r["key"] == f"game:{gid}")
        self.assertTrue(disc_row_after["hasArtwork"], "progress tick must preserve cached Discover cover")
        self.assertEqual(disc_row_after["coverUrl"], orig_url)
        self.assertAlmostEqual(disc_row_after["progress"], 0.5, places=2)

    def test_tiles_unchanged_shortcut_and_invalidation(self):
        la = self.ready()
        self.draw()
        calls = []
        orig = la.all_tiles
        def count_all_tiles():
            calls.append(1)
            return orig()
        la.all_tiles = count_all_tiles
        try:
            # Pure directional moves on Home, Library, and Settings + storage replies skip all_tiles().
            self.input({"event": "press", "t": time.monotonic(), "action": "right", "slot": 0, "key": "test-pad"})
            self.input({"event": "press", "t": time.monotonic(), "action": "left", "slot": 0, "key": "test-pad"})
            self.backend.wrap(self.backend.on_sup)({"reply_to": "storage", "ok": True, "free": 10**10, "total": 10**11})
            self.assertEqual(calls, [], "Home nav and storage reply must skip all_tiles()")

            la.open_settings()
            self.backend.refresh()
            calls.clear()
            self.input({"event": "press", "t": time.monotonic(), "action": "down", "slot": 0, "key": "test-pad"})
            self.input({"event": "press", "t": time.monotonic(), "action": "up", "slot": 0, "key": "test-pad"})
            self.assertEqual(calls, [], "Settings up/down must skip all_tiles()")

            la.open_all()
            self.backend.refresh()
            calls.clear()
            self.input({"event": "press", "t": time.monotonic(), "action": "right", "slot": 0, "key": "test-pad"})
            self.input({"event": "press", "t": time.monotonic(), "action": "left", "slot": 0, "key": "test-pad"})
            self.assertEqual(calls, [], "Library directional nav must skip all_tiles()")

            # Library refreshes still invalidate and rebuild all_tiles().
            self.backend.wrap(self.backend.on_sup)({"reply_to": "library", "ok": True, "games": list(la.games)})
            self.assertEqual(len(calls), 1, "Library refresh must rebuild all_tiles()")
        finally:
            la.all_tiles = orig

    def test_icon_provider_matches_canvas_for_every_icon(self):
        import re
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QColor
        from PySide6.QtQuick import QQuickView
        from couchmix_launcher.cover_provider import render_icon

        qml_path = os.path.join(self.tmp, "icon_parity.qml")
        with open(qml_path, "w", encoding="utf-8") as f:
            f.write("""import QtQuick
Canvas {
    width: 48; height: 48
    property string iconPath: ""
    property int painted: 0
    antialiasing: true
    onIconPathChanged: requestPaint()
    onPaint: {
        const ctx = getContext("2d")
        ctx.reset()
        if (iconPath !== "") {
            ctx.scale(width / 24, height / 24)
            ctx.lineWidth = 2
            ctx.lineCap = "round"
            ctx.lineJoin = "round"
            ctx.strokeStyle = "#ffffff"
            ctx.path = iconPath
            ctx.stroke()
        }
        painted += 1
    }
}
""")
        view = QQuickView()
        self.addCleanup(view.close)
        view.setColor(QColor("#000000"))
        view.setSource(QUrl.fromLocalFile(qml_path))
        view.resize(48, 48)
        view.show()
        root = view.rootObject()
        with open(os.path.join(os.path.dirname(HERE), "qml", "Theme.qml"), encoding="utf-8") as f:
            theme_src = f.read()
        icons = re.findall(r'(\w+):\s*"(M[^"]+)"', theme_src) + [
            ("topbar_lock", "M7 11V7a4.5 4.5 0 0 1 9-1M5 11h14v10H5zM12 15v2"),
            ("topbar_bolt", "M13 3L5 14h6l-1 7 8-11h-6l1-7"),
            ("start_arrow", "M4 12h16M14 6l6 6-6 6"),
            ("track", "M12 4a8 8 0 1 1 0 16a8 8 0 1 1 0-16z"),
            ("arcPath", "M12 4a8 8 0 0 1 8 8"),
        ]
        self.assertGreaterEqual(len(icons), 30)
        for name, d in icons:
            before = root.property("painted")
            root.setProperty("iconPath", d)
            for _ in range(40):
                qt.processEvents()
                if root.property("painted") > before:
                    break
            c_img = view.grabWindow()
            p_img = render_icon(d, "#ffffff", 2.0, 48, 48)
            inter = union = 0
            for y in range(48):
                for x in range(48):
                    ca = c_img.pixelColor(x, y).red()
                    pa = p_img.pixelColor(x, y).alpha()
                    if ca >= 64 and pa >= 64:
                        inter += 1
                    if ca >= 64 or pa >= 64:
                        union += 1
            self.assertGreater(union, 0, f"icon {name} rendered empty")
            self.assertGreaterEqual(inter / union, 0.98, f"icon {name} diverged from Canvas")

    def test_fader_reaches_full_opacity_in_software_renderer(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QColor
        from PySide6.QtQuick import QQuickItem, QQuickView

        qml_url = QUrl.fromLocalFile(os.path.join(os.path.dirname(HERE), "qml")).toString()
        qml_path = os.path.join(self.tmp, "fader_opacity.qml")
        with open(qml_path, "w", encoding="utf-8") as f:
            f.write(f"""import QtQuick
import "{qml_url}" as Launcher
Rectangle {{
    id: root
    property bool live: false
    property int fade: 180
    width: 32; height: 32
    color: "#101527"
    Launcher.Fader {{
        id: fader
        objectName: "fader"
        anchors.fill: parent
        active: false
        Rectangle {{ anchors.fill: parent; color: "#e0109a" }}
    }}
}}
""")
        view = QQuickView()
        self.addCleanup(view.close)
        view.setColor(QColor("#101527"))
        view.setSource(QUrl.fromLocalFile(qml_path))
        self.assertEqual(view.status(), QQuickView.Status.Ready, [e.toString() for e in view.errors()])
        view.resize(32, 32)
        view.show()
        fader = view.rootObject().findChild(QQuickItem, "fader")
        self.assertIsNotNone(fader)
        # Step through the tail of an ease-out curve where Qt's software
        # renderer compares node opacity with float qFuzzyCompare (1e-5).
        for progress in (0.5, 0.9985, 0.999998, 1.0):
            fader.setProperty("fadeProgress", progress)
            qt.processEvents()
            img = view.grabWindow()
        self.assertEqual(fader.opacity(), 1.0)
        self.assertEqual(img.pixelColor(16, 16).name(), "#e0109a")

    def test_another_game_over_a_suspended_one(self):
        """A on another game while one is suspended asks to close it first,
        then starts the other."""
        la = self.ready()
        hello = next(g["id"] for g in la.games if g["name"] == "Hello GL")
        probe = next(g["id"] for g in la.games if g["name"] == "Probe")
        self.assertNotEqual(la.row_items()[0][0], ("game", hello))
        self.fake.args.play_seconds = 30
        self.fake_call({"cmd": "launch", "game": hello})
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"
                                  and not self.backend.frozen_))
        self.assertEqual(la.row_items()[0][0], ("game", hello))
        self.assertEqual(la.row_items()[1][0], ("game", probe))
        self.tap("right")
        self.tap("a")
        self.assertEqual(self.backend.views["dialog"]["title"], "Close Hello GL and start Probe?")
        self.shot("close-and-start")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "running" and len(self.fake.launches) == 2))
        self.assertEqual(self.fake.launches, [hello, probe])
        self.assertTrue(self.pump(lambda: self.backend.frozen_))
        self.fake_call({"cmd": "quit"})

    def test_a_slow_start_shows_the_starting_screen(self):
        """A game that takes more than a second: its cover, "Starting
        Probe..." and a sweeping bar, until the game's first frame. The
        supervisor holds the game's window below ours until we've drawn a
        clear frame and said "cleared"."""
        self.start_fake(play_seconds=30)
        self.fake.args.launch_seconds = 1.8
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        t = time.monotonic()
        self.tap("a")  # Probe starts
        self.assertTrue(self.pump(lambda: la.state == "launching" and self.backend.frozen_))
        self.assertTrue(self.pump(lambda: la.raise_held))
        self.assertEqual(self.logged("launch_shown"), [])
        self.assertTrue(self.pump(lambda: self.logged("launch_shown")))
        self.assertGreater(self.logged("launch_shown")[-1]["t"] - t, 1.0)
        self.assertEqual(self.backend.look_, "launching")
        self.assertFalse(self.backend.frozen_)
        self.assertTrue(self.pump(lambda: self.backend.gate.still),
                        "exposes held once it's out: the game's window maps below ours")
        self.assertEqual(self.item("launchTitle").property("text"), "Starting Probe...")
        self.assertTrue(self.item("launchCover").isVisible())
        self.assertIn("progress", self.backend.anims)
        self.shot("starting")
        # "loaded", a moment before the first frame, leaves it up (held);
        # the first frame clears it, it freezes on that, then "cleared".
        self.assertTrue(self.pump(lambda: self.logged("cleared_sent")))
        loaded = self.logged("loaded_seen")[-1]
        running = next(r for r in self.logged("state") if r["state"] == "running")
        shown = self.logged("launch_shown")[-1]
        frozen = [r for r in self.logged("frozen") if r["t"] > shown["t"]]
        self.assertEqual(len(frozen), 1)
        self.assertEqual((self.backend.look_, frozen[0]["state"]), ("clear", "running"))
        self.assertGreater(frozen[0]["t"], running["t"])
        self.assertGreater(running["t"], loaded["t"])
        self.assertGreaterEqual(self.logged("cleared_sent")[-1]["t"], frozen[0]["t"])
        self.assertTrue(self.pump(lambda: self.fake.raises))
        self.assertEqual(self.fake.raises, ["cleared"])
        self.assertEqual(self.logged("freeze_without_clear_frame"), [])
        self.assertNotIn("progress", self.backend.anims)
        swaps = self.backend.frames.count
        self.pump(timeout=0.3)
        self.assertEqual(self.backend.frames.count, swaps)
        self.assertEqual(self.logged("hidden_frame"), [])
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        self.fake_call({"cmd": "quit"})

    def test_a_fast_start_is_raised_when_cleared(self):
        """The usual launch: the window clears and freezes before the game's
        first frame, so "cleared" goes the moment the game runs, and the
        supervisor raises it then. Swaps are timed from the launch until
        the freeze."""
        self.start_fake(play_seconds=30)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        self.assertFalse(self.backend.watching)
        self.fake_call({"cmd": "launch", "game": la.games[0]["id"]})
        self.assertTrue(self.pump(lambda: la.state == "launching" and la.raise_held))
        self.assertTrue(self.backend.watching or self.backend.frozen_)
        self.assertTrue(self.pump(lambda: self.backend.frozen_))
        # The hold acknowledgement can arrive either side of the clear frame,
        # so the stopped timer can retain either interval.
        self.assertFalse(self.backend.freeze_timer.isActive())
        self.assertTrue(self.backend.clear_drawn)
        self.assertFalse(self.backend.clear_fallback)
        self.assertFalse(self.backend.watching)
        self.assertTrue(self.pump(lambda: self.logged("cleared_sent")))
        running = next(r for r in self.logged("state") if r["state"] == "running")
        self.assertGreaterEqual(self.logged("cleared_sent")[-1]["t"], running["t"])
        self.assertLess(self.logged("frozen")[-1]["t"], running["t"])
        self.assertTrue(self.pump(lambda: self.fake.raises))
        self.assertEqual(self.fake.raises, ["cleared"])
        self.assertEqual(self.logged("launch_shown"), [])
        self.assertEqual(self.logged("slow_swap"), [])
        self.fake_call({"cmd": "quit"})

    def test_no_cleared_for_a_freeze_without_a_clear_frame(self):
        """Held below us, the game waits for a clear frame: the fallback
        waits past the supervisor's own timeout, and a freeze on it says
        nothing, so the game isn't raised early over a stale screen."""
        from couchmix_launcher.backend import FREEZE_HELD_FALLBACK_MS
        self.start_fake(play_seconds=30)
        self.fake.args.launch_seconds = 3
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        gid = la.games[0]["id"]
        self.fake_call({"cmd": "launch", "game": gid})
        self.assertTrue(self.pump(lambda: self.logged("launch_shown") and la.raise_held))
        # The game's first frame, as the supervisor would say it, and no
        # clear frame drawn yet.
        self.sup_msg({"event": "state", "state": "running", "game": gid})
        self.assertEqual(self.backend.look_, "clear")
        self.assertFalse(self.backend.frozen_)
        self.assertTrue(self.backend.freeze_timer.isActive())
        self.assertEqual(self.backend.freeze_timer.interval(), FREEZE_HELD_FALLBACK_MS)
        self.backend.freeze_anyway()
        self.assertTrue(self.backend.frozen_)
        self.assertTrue(self.logged("freeze_without_clear_frame")[-1]["held"])
        self.pump(timeout=0.3)
        self.assertEqual(self.logged("cleared_sent"), [])
        self.fake_call({"cmd": "quit"})

    def test_a_launch_by_someone_else_freezes_after_a_clear_frame(self):
        """A game started from outside the launcher (the bench, a tool): the
        library was on screen, so a clear frame goes out before the gate
        closes, or a later Home would raise the library over the game. A
        fast start shows no starting screen."""
        la = self.ready()
        self.assertTrue(self.pump(lambda: self.logged("first_content")))
        self.fake_call({"cmd": "launch", "game": la.games[0]["id"]})
        self.assertTrue(self.pump(lambda: self.backend.frozen_ and la.state == "launching"))
        self.assertEqual(self.backend.look_, "clear")
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.assertTrue(self.backend.frozen_)
        self.assertEqual(self.logged("freeze_without_clear_frame"), [])
        self.assertEqual(self.logged("launch_shown"), [])
        swaps = self.backend.frames.count
        self.pump(timeout=0.5)
        self.assertEqual(self.backend.frames.count, swaps, "no frames once frozen")
        self.fake_call({"cmd": "quit"})

    def test_an_expose_while_resuming_is_held(self):
        """The game is in front before the supervisor says it's running, and
        losing focus to it brings an expose: drawn, its frame would wait on
        a frame callback the covered window never gets, with the GUI thread
        blocked. Held instead, and given back if the Resume is refused."""
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QExposeEvent, QRegion
        self.start_fake(play_seconds=30)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        self.tap("a")  # Probe starts
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        gate = self.backend.gate
        send = la.sup.send
        la.sup.send = lambda **m: True  # the supervisor hasn't answered yet
        self.tap("a")  # Resume
        self.assertTrue(la.resume_pending and gate.still and not gate.closed)
        self.pump(timeout=0.3)  # the clear frame is drawn
        self.assertEqual(self.backend.look_, "clear")
        QGuiApplication.sendEvent(self.view, QExposeEvent(QRegion(0, 0, 1920, 1080)))
        self.assertEqual(gate.held, {QEvent.Type.Expose})
        la.sup.send = send
        self.sup_msg({"reply_to": "resume", "ok": False, "error": "no paused game (state paused)"})
        self.assertTrue(self.pump(lambda: self.backend.look_ == "content"))
        self.assertFalse(gate.still)
        self.assertEqual(gate.held, set())

    def test_home_and_resume_rebuild_nothing(self):
        """A paused game leads Continue Playing. Library moves its existing
        tile once, and a running game receives no QML updates."""
        la = self.ready()
        b = self.backend
        game = la.games[-1]["id"]
        self.assertNotEqual(self.shelf_cards()[0]["key"], f"game:{game}")
        self.fake.args.play_seconds = 30
        self.fake_call({"cmd": "launch", "game": game})
        self.assertTrue(self.pump(lambda: la.state == "running" and b.frozen_))
        resets, moves, handed = [], [], []
        b.all_.modelReset.connect(lambda: resets.append(la.state))
        b.all_.rowsMoved.connect(lambda *a: moves.append(la.state))
        for name in b.VIEWS:
            getattr(b, name + "Changed").connect(lambda n=name: handed.append((n, la.state)))
        moved = []
        for _ in range(2):
            self.fake_call({"cmd": "home"})
            self.assertTrue(self.pump(lambda: la.state == "paused" and b.look_ == "content" and not b.frozen_))
            self.assertEqual((self.shelf_cards()[0]["key"], self.shelf_cards()[0]["badge"]), (f"game:{game}", "Suspended"))
            moved.append(len(moves))
            # Resume, and the supervisor's "running" in before a frame is drawn.
            send = la.sup.send
            la.sup.send = lambda **m: True
            self.input({"event": "press", "action": "confirm", "slot": 0, "key": "test-pad"})
            self.assertEqual(b.look_, "clear")
            self.sup_msg({"event": "state", "state": "running", "game": game})
            self.assertFalse(b.frozen_, "no clear frame yet")
            la.sup.send = send
            self.fake_call({"cmd": "resume"})
            self.assertTrue(self.pump(lambda: b.frozen_))
        self.assertEqual(self.logged("freeze_without_clear_frame"), [])
        self.assertEqual(resets, [])
        self.assertEqual([h for h in handed if h[1] != "paused"], [])
        self.assertGreater(moved[0], 0)
        self.assertEqual(moved[1], moved[0], "in place since the first Home")
        self.assertEqual(set(moves), {"paused"})
        self.fake_call({"cmd": "quit"})
        self.assertTrue(self.pump(lambda: la.state == "idle" and b.look_ == "content"))
        self.assertEqual(resets, [])

    def test_home_over_a_game_off_the_row_rebuilds_nothing(self):
        """An off-shelf game leads Continue Playing when suspended and after it closes.
        The visible shelf delegates keep their identity."""
        self.start_fake()
        with self.fake.lock:
            for i in range(20):
                gid = f"dev:game-{i}"
                self.fake.games[gid] = {"id":gid, "name":gid, "state":"installed", "last_played":i + 1}
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        b = self.backend
        on_row = [k for k, _ in la.row_items()]
        off = next(k for k, rec in la.game_items() if k not in on_row and rec["state"] == "installed")
        self.fake.args.play_seconds = 30
        self.fake_call({"cmd": "launch", "game": off[1]})
        self.assertTrue(self.pump(lambda: la.state == "running" and b.frozen_))
        before = self.continue_playing_tiles()
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and b.look_ == "content" and not b.frozen_))
        self.assertEqual([r["key"] for r in self.shelf_cards()], [":".join(k) for k, _ in la.row_items()[:6]])
        self.assertEqual((self.shelf_cards()[0]["key"], self.shelf_cards()[0]["badge"]), (":".join(off), "Suspended"))
        after = self.continue_playing_tiles()
        self.assertEqual(after[0].property("name"), self.shelf_cards()[0]["name"])
        self.assertEqual(before, after, "the visible shelf slots keep their delegates")
        self.shot("home-suspended-off-the-row")
        self.fake_call({"cmd": "quit"})
        self.assertTrue(self.pump(lambda: la.state == "idle" and la.games[0]["id"] == off[1]))
        self.assertEqual([r["key"] for r in self.shelf_cards()], [":".join(k) for k in [off, *on_row[:5]]])
        self.assertFalse(self.shelf_cards()[0]["badge"])

    def test_toasts_come_and_go(self):
        self.ready()
        self.fake_call({"cmd": "fake", "op": "event", "event": {"event": "download", "id": "nope",
                                                                "state": "installed"}})
        self.assertTrue(self.pump(lambda: self.backend.views.get("toast") == "The game is ready to play."))
        self.shot("library-toast")
        self.assertTrue(self.pump(lambda: self.backend.views.get("toast") == "", timeout=6))

    def test_handheld_volume_bar_tracks_only_the_volume_toast(self):
        la = self.ready()
        b = self.backend

        def volume(seq, level):
            b.wrap(b.on_system)({"event": "system", "sound": {"key_seq": seq, "volume": level}})

        volume(0, 60)
        b.wrap(la.say)("Controller connected.", True)
        volume(1, 65)
        self.assertFalse(self.item("volumeTrack").isVisible())
        volume(1, 40)  # no press, so keep the queued level
        b.wrap(la.next_toast)()
        self.shot("handheld-volume")
        label, track, fill = [self.item(name) for name in ("volumeLabel", "volumeTrack", "volumeFill")]
        self.assertTrue(label.isVisible())
        self.assertTrue(track.isVisible())
        self.assertFalse(self.item("toastText").isVisible())
        self.assertEqual(label.property("text"), "Volume")
        self.assertLess(label.implicitWidth(), label.width())
        self.assertLessEqual(self.box(label)[2], self.box(track)[0])
        self.assertAlmostEqual(fill.width(), track.width() * 0.65)
        bounds = self.box(track)
        for seq, level in enumerate((0, 5, 100), 2):
            volume(seq, level)
            self.assertEqual(label.property("text"), "Volume")
            self.assertFalse(self.item("toastText").isVisible())
            self.assertEqual(self.box(track), bounds)
            self.assertAlmostEqual(fill.width(), track.width() * level / 100)
        b.wrap(la.say)("Download complete.")
        b.wrap(la.next_toast)()
        self.assertFalse(label.isVisible())
        self.assertFalse(track.isVisible())
        self.assertTrue(self.item("toastText").isVisible())

    def test_game_volume_expires_while_launcher_stays_frozen_and_clears_on_home(self):
        la = self.launcher()
        b = self.backend
        self.sup_msg({"event": "state", "state": "running", "game": "a1"})
        self.assertTrue(self.pump(lambda: b.frozen_))
        swaps = b.frames.count

        def volume(seq, level):
            b.wrap(b.on_system)({"event": "system", "sound": {"key_seq": seq, "volume": level}})

        volume(0, 95)
        self.assertEqual(b.gameVolume, {})
        volume(1, 100)
        self.assertEqual(b.gameVolume, {"text": "Volume 100%", "level": 1})
        first = b.volume_timer.timerId()
        volume(2, 100)
        self.assertNotEqual(b.volume_timer.timerId(), first)
        self.assertTrue(self.pump(lambda: not b.gameVolume, timeout=2.5))
        self.assertTrue(b.frozen_)
        self.assertEqual(b.frames.count, swaps)
        volume(3, 95)
        self.assertEqual(b.gameVolume, {"text": "Volume 95%", "level": 0.95})
        self.sup_msg({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual(b.gameVolume, {})
        self.assertFalse(b.volume_timer.isActive())
        self.assertIsNone(la.toast)
        self.assertEqual(la.toast_queue, [])

    def test_nav_pills_keep_their_gap_when_focus_reverses_mid_slide(self):
        la = self.ready()
        self.tap("up")
        self.tap("right", 4)
        self.assertEqual(la.bar, "avatar")
        self.draw()
        clock, library, controllers, avatar, gear = [
            self.item(name) for name in ("clock", "library", "controllers", "avatar", "gear")]
        logo, tabs = (self.box(self.item(name)) for name in ("wordmark", "pageTabs"))
        self.assertLess(logo[2], tabs[0])
        self.assertLess(tabs[2], self.box(clock)[0])
        clock_left = self.box(clock)[0]
        gap = 28 * self.view.rootObject().property("u")
        for direction in ("right", "left", "right"):
            self.tap(direction)
            for _ in range(4):
                self.pump(timeout=0.016)
                self.view.grabWindow()
                c, l, ct, a, g = (self.box(it) for it in (clock, library, controllers, avatar, gear))
                self.assertLess(l[2], c[0])
                self.assertAlmostEqual(c[0], clock_left, delta=1)
                self.assertAlmostEqual(ct[0] - c[2], gap, delta=1)
                self.assertAlmostEqual(a[0] - ct[2], gap, delta=1)
                self.assertAlmostEqual(g[0] - a[2], gap, delta=1)
        self.draw()
        self.assertGreater(gear.width(), avatar.width() * 3)
        settled = self.box(gear)
        for _ in range(4):
            self.pump(timeout=0.22)
            self.assertEqual(self.box(gear), settled)

    def test_up_to_the_top_bar_the_tile_goes_back_to_its_size(self):
        """With the avatar or gear focused, the selected game tile is the
        others' size and has no ring: only what A presses is highlighted.
        Down again, it grows back."""
        la = self.ready()
        def first():
            return self.continue_playing_tiles()[0]

        self.draw()
        self.assertEqual((round(first().width()), first().property("ring")), (258, True))
        self.tap("up")
        self.assertEqual(la.bar, "home")
        self.draw()
        self.assertEqual((round(first().width()), first().property("ring")), (246, False))
        self.tap("right", 5)
        self.assertEqual(la.bar, "gear")
        self.assertEqual(self.item("topBar").property("heading"), "Home")
        self.tap("a")
        self.assertEqual(self.item("topBar").property("heading"), "Settings")
        self.tap("b", 2)
        self.draw()
        self.assertEqual((round(first().width()), first().property("ring")), (258, True))

    def test_controllers_header_badge_and_shortcut(self):
        la = self.ready()
        ctrl = self.item("controllers")
        badge = self.item("controllersBadge")
        count = self.item("controllersCount")
        toast = self.item("toast")
        hints = self.item("homeHints")
        tabs = self.item("pageTabs")
        theme = self.backend.views["theme"]
        self.draw()
        self.assertTrue(badge.isVisible())
        self.assertEqual(count.property("text"), "1")
        self.assertEqual(badge.property("color").name().lower(), theme["raised2"].lower())
        self.assertTrue(hints.isVisible())
        # Connecting a 2nd pad lights up the count badge, places the controller
        # notification at the bottom, keeps top nav tabs visible, and hides bottom hints.
        self.input({"event": "pads", "pads": [
            dict(self.PAD), dict(self.PAD, key="p2", slot=1, name="Pro Controller")]})
        self.assertTrue(self.pump(lambda: toast.isVisible() and toast.property("opacity") == 1))
        self.draw()
        self.assertEqual(count.property("text"), "2")
        self.assertEqual(badge.property("color").name().lower(), theme["accent"].lower())
        self.assertTrue(toast.property("atBottom"))
        self.assertGreater(self.box(toast)[1], self.view.height() / 2)
        self.assertTrue(tabs.isVisible(), "bottom controller toast does not hide top tabs")
        self.assertFalse(hints.isVisible(), "bottom button hints hide while controller toast is shown")
        # Clear the toast -> bottom hints return.
        self.backend.wrap(lambda: (setattr(la, "toast", None), la.toast_queue.clear()))()
        self.assertTrue(self.pump(lambda: not toast.isVisible()))
        self.assertTrue(hints.isVisible())
        # Focusing or opening Controllers keeps the compact pill width (no "Controllers" label).
        resting_w = ctrl.width()
        self.tap("up")
        self.tap("right", 3)
        self.assertEqual(la.bar, "controllers")
        self.draw()
        self.assertAlmostEqual(ctrl.width(), resting_w, delta=1)
        self.assertFalse(any(it.property("text") == "Controllers" for it, _ in self.drawn(ctrl)))
        self.tap("a")
        self.assertEqual((la.screen, la.section(), la.pane), ("settings", "controllers", True))
        self.assertEqual(self.item("topBar").property("heading"), "Controllers")
        self.draw()
        self.assertAlmostEqual(ctrl.width(), resting_w, delta=1)
        self.tap("b", 2)
        self.assertEqual((la.screen, la.bar), ("home", None))
        # 0 pads hides the badge cleanly.
        self.input({"event": "pads", "pads": []})
        self.draw()
        self.assertFalse(badge.isVisible())

    def test_repeats_and_the_players_line(self):
        la = self.ready()
        self.tap("right")
        for _ in range(2):
            self.button("right", repeat=True)
        self.assertEqual(la.row_index(), 3)
        self.input({"event": "pads", "pads": [
            dict(self.PAD, battery="80%"), dict(self.PAD, key="p2", slot=1, name="DualSense", silent=True),
            dict(self.PAD, key="p3", slot=None, name="Unnumbered")]})
        self.assertEqual([p["slot"] for p in la.numbered()], [0, 1])
        self.assertEqual(la.toasts_said[-2:], ["DualSense (player 2) connected.", "Unnumbered connected."])
        self.backend.wrap(la.on_input_down)()
        self.assertEqual(la.pads, [])

    def test_every_game_page_renders(self):
        la = self.ready()
        for g in list(la.games):
            la.open_game(g["id"])
            self.assertTrue(self.pump(lambda: "save" in la.page_rec))  # the full record
            self.shot("game-" + lib.display_name(g).split()[0].lower())
            la.close_game()
        # And home at the end of its row, and All games.
        la.row_key = ("all",)
        self.shot("home-end")
        la.open_all()
        self.shot("all-games")

    def fake_bt(self):
        """couchmix-bt's pairing protocol, from console/tests/fake_bt.py."""
        import fake_bt
        bt = fake_bt.FakeBt(os.path.join(self.tmp, "bt.sock"))
        self.addCleanup(bt.close)
        return bt

    def pairing_ready(self, pads=None):
        """The fake supervisor and couchmix-bt, and the launcher talking to
        both; pads: couchmix-input's first list (the test pad by default)."""
        bt = self.fake_bt()
        self.start_fake()
        la = self.launcher(bt_socket=bt.path)
        if pads is not None:
            self.input({"event": "pads", "pads": pads})
        self.assertTrue(self.pump(lambda: la.has_library and la.bt.up and la.look() == "content", timeout=10))
        return la, bt

    def rows(self):
        return [(r["label"] + (" · " + r["player"] if r["player"] else ""), r["status"]) for r in self.backend.views["pairing"].get("pads", [])]

    def test_two_pads_pair_in_one_visit(self):
        """Settings, Controllers, Pair a controller: one session the whole
        visit, each pad listed as it pairs and then by its player number,
        and B closes it."""
        la, bt = self.pairing_ready()
        la.open_settings("controllers")
        self.tap("a")  # among them, on Pair a controller
        self.shot("settings-controllers-pair")
        self.tap("a")
        self.assertEqual(la.screen, "pairing")
        self.assertTrue(self.pump(lambda: bt.session and la.pair_session and la.pair_session["id"]))
        self.assertEqual({k: v for k, v in bt.sent("pair_start")[-1].items() if k != "t"},
                         {"cmd": "pair_start", "multi": True, "rssi_min": -85})
        self.assertTrue(self.item("pairDone").isVisible())
        self.shot("pairing")
        for i, (address, name) in enumerate([("E4:17:D8:00:00:01", "Pro Controller"),
                                             ("1C:A0:B8:00:00:02", "Wireless Controller")]):
            bt.advertise(address, name)
            self.assertTrue(self.pump(lambda: (name in [r[0] for r in self.rows()]
                                               and bt.paired.get(address)), timeout=5))
            pads = self.backend.console.pads + [{"key": address.lower(), "slot": i + 1, "name": name,
                                                 "battery": None, "has_home": True, "silent": False}]
            self.input({"event": "pads", "pads": pads})  # couchmix-input lists it
            self.assertTrue(self.pump(lambda: (f"{name} · Player {i + 2}", "") in self.rows()))
        self.assertEqual([r[0] for r in self.rows()], ["Xbox 360 Controller · Player 1", "Pro Controller · Player 2",
                                                       "Wireless Controller · Player 3"])
        self.shot("pairing-two-paired")
        self.assertEqual(len(bt.sessions), 1, "one session the whole visit")
        self.assertEqual(bt.sent("pair_cancel"), [])
        self.tap("up")
        self.tap("x")
        self.assertEqual(la.screen, "pairing", "only B or Done closes it")
        self.tap("b")
        self.assertEqual((la.screen, la.section(), la.pane_key), ("settings", "controllers", ("pair",)))
        self.assertTrue(self.pump(lambda: bt.session is None and bt.sent("pair_cancel")))
        self.assertTrue(self.pump(lambda: la.pair_session is None))
        self.pump(timeout=0.3)
        self.assertEqual(len(bt.sessions), 1, "nothing scans once it's closed")
        self.assertTrue(self.pump(lambda: len(la.bt_pads) == 2))
        self.tap("down", 3)  # past Change player order and the test's pad (by cable, player 1)
        self.tap("a")  # connected: Test, Disconnect and Forget
        self.assertEqual([r["label"] for r in self.backend.views["picker"]["rows"]], ["Test", "Disconnect", "Forget"])
        self.tap("down", 2)
        self.tap("a")  # Forget it?
        self.assertEqual(self.backend.views["dialog"]["title"], "Forget Pro Controller?")
        self.shot("dialog-forget")
        self.tap("left")
        self.tap("a")
        self.assertEqual(self.logged("forget_press")[-1]["address"], "E4:17:D8:00:00:01")
        self.assertTrue(self.pump(lambda: bt.sent("forget")))
        self.tap("b")
        self.assertEqual((la.screen, la.pane), ("settings", False), "back to Settings' sections")

    def start_bt_manager(self):
        bt_sock = os.path.join(self.tmp, "bt.sock")
        bt = subprocess.Popen([sys.executable, os.path.join(CONSOLE, "bt", "couchmix_bt.py"),
                               "--backend", "fake", "--socket", bt_sock, "--results", self.tmp,
                               "--connect-delay", "0.1"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(bt.wait)
        self.addCleanup(bt.terminate)
        return bt_sock

    def test_pairing_against_couchmix_bt(self):
        """The same screen against couchmix_bt.py's fake backend: a pad put
        in pairing mode pairs on it, and B closes it and its session."""
        bt_sock = self.start_bt_manager()
        self.start_fake()
        la = self.launcher(bt_socket=bt_sock)
        self.assertTrue(self.pump(lambda: la.has_library and la.bt.up, timeout=10))
        la.open_settings("controllers")
        self.tap("a")
        self.tap("a")  # Pair a controller
        self.assertTrue(self.pump(lambda: la.pair_session and la.pair_session["id"], timeout=5))
        bt_call(bt_sock, cmd="fake", op="advertise", address="E4:17:D8:00:06:01", name="Pro Controller",
                after=0.2)
        self.assertTrue(self.pump(lambda: "E4:17:D8:00:06:01" in la.pair_pads
                                  and la.pair_pads["E4:17:D8:00:06:01"]["state"] in ("connecting", "connected"),
                                  timeout=15))
        self.assertEqual(la.screen, "pairing")
        self.tap("b")
        self.assertEqual(la.screen, "settings")
        self.assertTrue(self.pump(lambda: not (bt_call(bt_sock, cmd="status").get("session")), timeout=5),
                        "nothing scans once it's closed")
        self.assertIn("E4:17:D8:00:06:01", [p["address"] for p in bt_call(bt_sock, cmd="list")["pads"]])

    def test_bluetooth_audio_against_couchmix_bt(self):
        """Use the real manager, with only its BlueZ transport replaced, throughout."""
        from test_settings_ui import System
        from couchmix_system import device, service
        from couchmix_system.sound import Sink
        bt_sock = self.start_bt_manager()
        self.start_fake()
        with mock.patch.object(service, "load_profile", return_value=device.profile_for("odin2portal")):
            system = System(self.tmp, self.sock)
        self.addCleanup(system.close)
        la = self.launcher(bt_socket=bt_sock, system_socket=system.path)
        self.assertTrue(self.pump(lambda: la.has_library and la.bt.up and la.bt_pads and la.output(), timeout=10))
        la.open_settings("sound")
        self.tap("a")
        self.tap("down", 2)
        self.assertEqual(la.pane_key, ("audiopair",))
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.backend.views["audiopair"].get("rows")))
        self.assertEqual([row["name"] for row in self.backend.views["audiopair"]["rows"]],
                         ["Studio Headphones"], "the phone is filtered out")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.screen == "settings" and la.bt_audio, timeout=10))
        self.assertEqual(la.section(), "sound")
        self.assertTrue(self.pump(lambda: not bt_call(bt_sock, cmd="status")["session"]))
        # Simulate the new PipeWire node appearing just after BlueZ connects.
        headphones = Sink(80, "bluez_output.E4_17_D8_00_03_01.1", "Studio Headphones")
        system.audio.levels[headphones.id] = [100, False]
        system.audio.sinks.append(headphones)
        system.svc.after(0, system.svc.sync_sound)
        self.assertTrue(self.pump(lambda: la.sys["sound"]["output"] == headphones.description))
        self.assertEqual(la.settings_view()["groups"][0]["rows"][0]["detail"], "50%")
        self.shot("settings-bluetooth-audio")

        def saved():
            return {r["label"]: r["detail"] for g in la.settings_view()["groups"] for r in g["rows"]}

        def menu(action):
            self.tap("a")
            self.assertEqual(la.picker["kind"], "btaudio")
            self.assertEqual(self.item("pickerTitle").property("text"), "Studio Headphones")
            self.assertEqual([r["label"] for r in self.backend.views["picker"]["rows"]], [action, "Forget"])

        self.assertIn("Pair headphones or speaker", saved())
        self.assertEqual(saved()["Studio Headphones"], "Connected")
        self.tap("down")  # from Pair to the new device
        menu("Disconnect")
        self.tap("a")
        self.assertTrue(self.pump(lambda: saved().get("Studio Headphones") == "Not connected"))
        system.audio.sinks.remove(headphones)
        system.svc.after(0, system.svc.sync_sound)
        self.assertTrue(self.pump(lambda: la.sys["sound"]["volume"] == 80))
        menu("Connect")
        self.tap("a")
        self.assertTrue(self.pump(lambda: saved().get("Studio Headphones") == "Connected"))
        menu("Disconnect")
        self.tap("down")
        self.tap("a")
        dialog = self.backend.views["dialog"]
        self.assertEqual((dialog["title"], dialog["focus"]), ("Forget Studio Headphones?", "no"))
        self.assertTrue(bt_call(bt_sock, cmd="list")["audio"], "still paired until confirmed")
        self.tap("left")
        self.tap("a")
        self.assertTrue(self.pump(lambda: "Studio Headphones" not in saved()))
        devices = bt_call(bt_sock, cmd="list")
        self.assertEqual(devices["audio"], [])
        self.assertEqual([p["name"] for p in devices["pads"]], ["Pro Controller"])

    def test_opens_by_itself_with_no_pad(self):
        """At start with no controller: the pairing screen after the
        grace, saying to wake a paired pad or pair a new one. It stays when
        one connects, until Done."""
        la, bt = self.pairing_ready(pads=[])
        t0 = time.monotonic()
        self.assertTrue(self.pump(lambda: la.screen == "pairing", timeout=6))
        self.assertGreaterEqual(time.monotonic() - t0, 2.0, "not before the grace")
        self.assertEqual(self.logged("pair_open")[-1]["why"], "no_controller")
        self.assertTrue(self.pump(lambda: bt.session and bt.session["multi"]))
        self.assertEqual(self.item("pairLine").property("text"),
                         "Press a button on a paired controller, or hold the pairing button on a new one.")
        self.shot("pairing-no-controller")
        # A saved controller may still be lit after the console rebooted.
        # Don't send its owner straight into making a new pairing.
        bt.paired["E4:17:D8:00:06:01"] = {"name": "Pro Controller", "connected": False}
        la.bt.send(cmd="list")
        self.assertTrue(self.pump(lambda: self.item("pairLine").property("text") == console.RECONNECT_LINE))
        self.shot("pairing-reconnect")
        self.input({"event": "pads", "pads": [dict(self.PAD)]})  # a paired pad wakes
        self.pump(timeout=0.5)
        self.assertEqual(self.item("pairLine").property("text"), console.PAIR_LINE)
        self.assertEqual(la.screen, "pairing", "it stays until it's closed")
        self.assertEqual(self.rows(), [("Xbox 360 Controller · Player 1", "")])
        self.tap("a")  # Done
        self.assertEqual(la.screen, "home")
        self.assertTrue(self.pump(lambda: bt.session is None))

    def test_a_brief_drop_shows_nothing(self):
        la, bt = self.pairing_ready()
        self.input({"event": "pads", "pads": []})
        self.pump(timeout=1.5)
        self.input({"event": "pads", "pads": [dict(self.PAD)]})
        self.pump(timeout=3.0)
        self.assertEqual(la.screen, "home")
        self.assertEqual(bt.sessions, [])

    def test_opens_after_the_last_pad_is_forgotten(self):
        la, bt = self.pairing_ready()
        bt.paired["E4:17:D8:00:00:05"] = {"name": "Pro Controller", "connected": True}
        self.input({"event": "pads", "pads": [dict(self.PAD, key="e4:17:d8:00:00:05", name="Pro Controller")]})
        la.open_settings("controllers")
        self.assertTrue(self.pump(lambda: la.bt_pads))
        self.tap("a")
        self.tap("down", 2)
        self.tap("a")  # Test, Disconnect and Forget
        self.tap("down", 2)
        self.tap("a")
        self.tap("left")
        self.tap("a")  # Forget Pro Controller: it disconnects
        self.assertTrue(self.pump(lambda: bt.sent("forget")))
        self.input({"event": "pads", "pads": []})
        self.assertTrue(self.pump(lambda: la.screen == "pairing", timeout=5))
        self.assertTrue(self.pump(lambda: bt.session is not None))

    def test_over_a_game_whose_last_pad_dropped(self):
        """Go straight from play to pairing and back, without a Home frame."""
        la, bt = self.pairing_ready()
        self.fake.args.play_seconds = 60
        self.fake_call({"cmd": "launch", "game": la.games[0]["id"]})
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        looks = []
        self.backend.lookChanged.connect(lambda: looks.append(self.backend.look_))
        self.input({"event": "pads", "pads": []})
        self.fake_call({"cmd": "pad_lost", "key": "test-pad", "slot": 0, "why": "removed"})
        self.assertTrue(self.pump(lambda: la.screen == "pairing" and self.backend.look_ == "overlay"))
        self.assertEqual((la.state, self.fake.state), ("paused", "paused"))
        self.assertFalse(self.backend.frozen_)
        self.assertTrue(self.pump(lambda: bt.session and la.pair_session["id"]))
        self.assertTrue(self.item("pairScrim").isVisible())
        self.assertTrue(self.item("pairPanel").isVisible())
        self.assertFalse(self.item("topBar").isVisible())
        self.assertFalse(self.item("pageBackground").isVisible())
        self.assertFalse(self.backend.views["toast"])
        self.assertIn("Player 1", self.item("pairTitle").property("text"))
        self.assertFalse(self.item("pairDone").isEnabled())
        self.look("light")
        self.shot("pairing-over-a-paused-game")
        self.look("dark")
        self.shot("pairing-over-a-paused-game-dark")
        self.tap("a")
        self.assertEqual(self.fake.state, "paused")
        self.input({"event": "pads", "pads": [dict(self.PAD)]})
        self.assertTrue(self.pump(lambda: bt.session is None))
        self.assertTrue(self.item("pairDone").isEnabled())
        self.assertEqual(self.fake.state, "paused")
        self.assertEqual(self.rows(), [("Xbox 360 Controller · Player 1", "")])
        self.shot("pairing-ready-to-resume")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.assertEqual(looks, ["overlay", "clear"])
        self.assertEqual(self.logged("hidden_frame"), [])
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.screen == "home" and self.backend.look_ == "content"))
        self.assertEqual(self.shelf_index(), 0)
        self.assertFalse(self.item("pairPanel").isVisible())
        self.fake_call({"cmd": "quit"})

    def test_pair_again_without_leaving_the_paused_game(self):
        """Run the Bluetooth manager with a fake radio. A bond by itself
        must not enable Resume before the pad reaches couchmix-input."""
        bt_sock = self.start_bt_manager()
        self.start_fake(play_seconds=60)
        la = self.launcher(bt_socket=bt_sock)
        self.view.resize(1280, 720)
        self.assertTrue(self.pump(lambda: la.has_library and la.bt.up, timeout=10))
        address = "E4:17:D8:00:06:01"
        pad = dict(self.PAD, key=address.lower(), name="Pro Controller", layout="nintendo")
        self.input(dict(event="pads", pads=[pad]))
        self.fake_call(dict(cmd="launch", game=la.games[0]["id"]))
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.fake_call(dict(cmd="pad_lost", key=pad["key"], slot=0, why="removed"))
        self.assertTrue(self.pump(lambda: la.pair_session and la.pair_session["id"]))
        self.input(dict(event="pads", pads=[]))
        bt_call(bt_sock, cmd="fake", op="advertise", address=address, name=pad["name"], after=0.1)
        self.assertTrue(self.pump(lambda: self.rows() == [(pad["name"], "Connecting...")], timeout=15))
        self.assertEqual((la.look(), self.fake.state), ("overlay", "paused"))
        self.assertFalse(self.item("pairDone").isEnabled())
        self.draw()
        for item, (left, top, right, bottom) in self.drawn(self.item("pairPage")):
            self.assertTrue(0 <= left <= right <= 1280 and 0 <= top <= bottom <= 720, item.objectName())
        self.shot("pairing-over-game-connecting-720p")
        self.input(dict(event="pads", pads=[pad]))
        self.assertTrue(self.pump(lambda: not bt_call(bt_sock, cmd="status").get("session")))
        self.assertEqual(self.rows(), [("Pro Controller · Player 1", "")])
        self.assertTrue(self.item("pairDone").isEnabled())
        self.assertFalse(self.item("pairLooking").isVisible())
        self.input(dict(event="press", action="back", key=pad["key"], slot=0))
        self.assertTrue(self.pump(lambda: la.look() == "content" and la.screen == "home"))
        self.assertEqual(self.fake.state, "paused")
        self.assertEqual(self.shelf_index(), 0)
        self.fake_call({"cmd": "quit"})

    def test_the_power_button_opens_the_power_menu(self):
        la, bt = self.pairing_ready()
        self.backend.wrap(la.power_pressed)()
        self.assertTrue(self.pump(lambda: self.item("powerMenu").isVisible()))
        self.assertEqual(self.backend.views["powerScreen"]["focus"], 2)
        self.shot("power-menu")
        self.assertNotEqual(la.screen, "pairing")
        self.assertEqual(bt.sessions, [])
        self.tap("a")  # Cancel
        self.assertFalse(self.item("powerMenu").isVisible())
        self.key(Qt.Key_PowerOff)  # a keyboard's power key
        self.assertTrue(self.item("powerMenu").isVisible())
        self.tap("b")
        self.assertFalse(self.item("powerMenu").isVisible())
        # On the Pi one press of the button comes both ways, from its evdev
        # node and from labwc as a key: one press.
        n = len(self.logged("power_button"))
        self.backend.wrap(la.power_pressed)("button")
        self.key(Qt.Key_PowerOff)
        self.assertTrue(self.item("powerMenu").isVisible())
        self.assertEqual([r["via"] for r in self.logged("power_button")[n:]], ["button"])
        self.assertEqual([r["via"] for r in self.logged("power_button_echo")], ["key"])
        self.tap("b")
        self.assertFalse(self.item("powerMenu").isVisible())

    def test_bluetooth_prompt_on_home_with_a_playstation_pad(self):
        la = self.ready()
        self.input({"event": "pads", "pads": [dict(self.PAD, layout="playstation")]})
        self.tap("right")
        self.shot("home-playstation")
        self.backend.wrap(la.on_bt)({"event": "prompt", "id": 4, "request": "authorize_service",
                                     "address": "1C:A0:B8:00:00:01", "name": "Wireless Controller"})
        self.assertEqual(self.backend.views["dialog"]["kind"], "prompt")
        self.shot("prompt-playstation")
        self.backend.wrap(la.on_bt)({"event": "prompt_closed", "id": 4})

    def test_a_prompt_over_the_library(self):
        la = self.ready()
        self.backend.wrap(la.on_bt)({"event": "prompt", "id": 4, "request": "authorize_service",
                                     "address": "1C:A0:B8:00:00:01", "name": "Wireless Controller"})
        self.assertEqual(self.backend.views["dialog"]["kind"], "prompt")
        self.shot("prompt")

    def test_a_name_that_cant_be_drawn(self):
        la = self.ready()
        bad = {"id": "badbadbadbadbad0", "name": "Evil\x00Game\ud800\x1b[2J", "state": "installed",
               "url": "https://[::1/game", "notes": ["a note with a \x00 in it"], "version": "1\x00"}
        la.games.insert(0, bad)
        la.row_key = ("game", bad["id"])
        self.draw()
        la.open_game(bad["id"])
        la.page_rec = dict(bad, save={"state": "saved", "last_saved": time.time()})
        self.draw()
        la.say(bad["name"] + " is ready to play.")
        self.draw()

    def test_long_text_fits_at_1080p(self):
        """Names, addresses and notes as long as the sockets allow, four
        players, and more paired pads than the screen has rows: nothing runs
        off the screen."""
        la = self.ready()
        long = "Super Ultra Mega Extreme Championship Edition Wireless Controller XL"

        def on_screen(name):
            self.draw()

            drawn = self.drawn(self.item(name))
            self.assertTrue(drawn, name)
            for it, (left, top, right, bottom) in drawn:
                where = f"{name}: {it.objectName() or type(it).__name__} at {(left, top, right, bottom)}"
                self.assertTrue(left >= 0 and top >= 0 and right <= 1920 and bottom <= 1080, where)
            return drawn

        self.input({"event": "pads", "pads": [
            {"key": f"k{i}", "slot": i, "name": long, "battery": "80%", "silent": i == 2} for i in range(4)]})
        la.games[0]["name"] = long + " " + long
        on_screen("topBar")  # home: the row runs off the right edge by design
        la.open_game(la.games[0]["id"])
        self.assertTrue(self.pump(lambda: "save" in la.page_rec))
        la.page_rec = dict(
            la.page_rec, name=long + " " + long, state="failed", latest_tag="1.0-" + "x" * 80, players=4,
            repo="owner/" + "x" * 100,
            error={"kind": "publisher_unavailable", "detail": "HTTP 503 " + "y" * 200},
            notes=[long + " " + long + " " + long, "players is 9 in the manifest"],
            has_save=True, save={"state": "saved", "last_saved": time.time()})
        on_screen("about")
        self.open_details()
        on_screen("about")
        details = on_screen("details")
        self.assertIn("Latest release", [it.property("text") for it, _ in details], "the facts are still there")

        la.page_rec = dict(la.page_rec, state="installed", error=None, internet=True, has_data=True)
        la.blocked.add(la.page)
        self.assertEqual(len(la.page_actions()), 5)
        la.page_idx, la.page_sel = 4, None
        buttons = on_screen("buttons")
        labels = [it.property("text") for it, _ in buttons if it.property("text")]
        self.assertEqual(labels, [a[0] for a in la.page_actions()])
        boxes = sorted((self.box(it) for it in self.item("buttons").childItems()
                        if it.objectName() == "pageButton"), key=lambda b: b[1])
        self.assertEqual(len(boxes), 5)
        self.assertTrue(all(a[3] <= b[1] for a, b in zip(boxes, boxes[1:])), f"buttons overlap: {boxes}")
        self.shot("game-most-buttons")

        la.close_game()
        la.open_settings("controllers")
        la.bt_pads = [{"address": f"AA:{i:02X}", "name": long, "connected": i % 2 == 0, "battery": 50 + i}
                      for i in range(9)]
        self.tap("a")  # among them
        self.tap("down", 13)  # to the last pad: the list scrolls to it
        drawn = on_screen("setPane")
        rows = {}
        for it, b in drawn:
            if it.objectName() in ("setRowLabel", "setRowDetail"):
                rows.setdefault(self.box(it.parentItem()), {})[it.objectName()] = b
        self.assertTrue(any("setRowDetail" in r for r in rows.values()))
        for r in rows.values():
            if "setRowDetail" in r:
                self.assertLessEqual(r["setRowLabel"][2], r["setRowDetail"][0], "a name runs into its battery")
        self.assertEqual(sum(1 for r in la.settings_view()["groups"][-1]["rows"] if r["focused"]), 1,
                         "the focused row is in view")
        self.shot("settings-controllers-full")

        # The pairing screen at its fullest: four players and four more
        # pairing, every name as long as can be: as many as fit.
        self.assertTrue(la.open_pairing("menu"))
        for i in range(4):
            la.pair_pads[f"AA:00:00:00:00:{i:02X}"] = {"n": i, "name": long, "state": "failed", "reason": ""}
        drawn = on_screen("pairPage")
        self.assertEqual(len([it for it in self.item("pairRows").childItems() if it.objectName() == "pairRow"]),
                         console.PAIR_ROWS)
        self.assertGreaterEqual(self.box(self.item("pairTitle"))[1], 160, "clear of a two-line notification")
        self.shot("pairing-full")

    def test_a_bug_on_one_message_doesnt_stop_the_screen(self):
        """A handler or a view that raises is logged once and skipped: what
        comes after it still reaches the screen."""
        la = self.ready()
        real = la.on_download

        def boom(msg):
            if msg.get("id") == "boom":
                raise KeyError("boom")
            real(msg)
        la.on_download = boom
        self.sup_msg({"event": "download", "id": "boom", "state": "installed"})
        self.sup_msg({"event": "download", "id": "nope", "state": "installed"})
        self.assertTrue(self.pump(lambda: self.backend.views.get("toast") == "The game is ready to play."))
        self.assertEqual([e["where"] for e in self.logged("error")], ["handler"])
        la.all_tiles = lambda: 1 / 0
        self.tap("right")
        self.assertEqual(self.shelf_index(), 1)
        self.tap("right")
        self.assertEqual(self.shelf_index(), 2)
        self.assertEqual([e["where"] for e in self.logged("error")], ["handler", "all_tiles"])

    def test_the_power_button_is_watched_from_the_first_frame(self):
        """Its scan, systemd-inhibit and python3-evdev's import (which pulls
        in asyncio) were 0.15 s of the launcher's cold start at boot, before
        its first frame. Now they come right after it."""
        from unittest import mock
        from couchmix_launcher import backend as be
        made = []

        class Button:
            def __init__(self, on_press, parent=None, names=()):
                self.names = names
                made.append(time.monotonic())
                self.on_press = on_press
                self.closed = False

            def set_names(self, names):
                self.names = names

            def close(self):
                self.closed = True

        with mock.patch.object(be, "PowerButton", Button):
            self.start_fake()
            self.launcher(power=True, before_show=lambda b: self.assertIsNone(b.power))
            self.assertTrue(self.pump(lambda: made and self.logged("first_frame")))
            self.pump(timeout=0.2)
        self.assertEqual(len(made), 1)
        self.assertIsInstance(self.backend.power, Button)
        self.assertGreaterEqual(made[0], self.logged("first_frame")[0]["t"])
        self.backend.power.on_press()  # the power menu
        self.assertTrue(self.pump(lambda: self.logged("power_button") and self.backend.console.power_menu))

    def test_starts_clear_under_a_running_game(self):
        """A launcher restarted while a game is in front draws nothing over
        it: its first frame is clear, then it freezes."""
        self.start_fake(play_seconds=30)
        self.fake_call({"cmd": "launch", "game": next(iter(self.fake.games))})
        time.sleep(0.8)  # launching, then running after 0.5 s
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.assertEqual(self.logged("first_content"), [])
        self.assertTrue(self.logged("refocus_game"))
        self.fake_call({"cmd": "quit"})

    def test_starts_clear_when_it_hears_running_before_its_first_expose(self):
        """The same, when the supervisor's "running" arrives before the
        window's first expose. The gate, still while a game runs, held that
        expose: the window never mapped until Home, nothing handed the focus
        back, and the next Home waited for a first frame."""
        self.start_fake(play_seconds=30)
        self.fake_call({"cmd": "launch", "game": next(iter(self.fake.games))})
        time.sleep(0.8)
        running = {"reply_to": "status", "ok": True, "state": "running", "game": None,
                   "pid": None, "slots": {}}
        held = []

        def hear_running_first(backend):
            self.sup_msg(running)
            held.append(backend.gate.still)
        la = self.launcher(before_show=hear_running_first)
        # Offscreen, Qt draws a first frame without the expose, so ask the
        # gate: it mustn't be holding exposes yet.
        self.assertEqual(held, [False], "the first expose would be held")
        self.assertTrue(self.pump(lambda: self.logged("first_frame") and self.backend.frozen_))
        self.assertEqual(self.logged("first_content"), [])
        self.assertTrue(self.logged("refocus_game"))
        self.assertEqual(la.state, "running")
        self.fake_call({"cmd": "quit"})

    def test_a_restart_under_a_game_asks_the_supervisor_for_the_focus(self):
        """Restarted under a running game, the launcher hands the focus back
        through the supervisor, which owns it and gives it to the game only
        while the game is still in front. Its own wlrctl, a process of its
        own, landed up to 240 ms later in the soak: after a Home pressed
        meanwhile had raised the menu, which it then covered, so the menu
        was gone and the Resume after it froze without a clear frame."""
        self.start_fake(play_seconds=30)
        self.fake_call({"cmd": "launch", "game": next(iter(self.fake.games))})
        time.sleep(0.8)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: self.backend.frozen_ and self.fake.refocused))
        self.assertEqual(self.fake.refocused, ["running"])
        self.assertTrue(self.logged("refocus_game"))
        self.pump(timeout=0.2)
        self.assertEqual(la.toasts_said, [])
        self.fake_call({"cmd": "quit"})

    def test_a_resume_under_a_frame_in_flight_freezes_on_a_clear_frame(self):
        """Resume with a frame of ours in flight: the game's window covers
        ours before that frame's callback, which wlroots never sends a
        covered surface, and Qt Wayland holds the window's update requests
        until it comes. The clear frame never came, and the launcher froze
        on its fallback over a stale menu: every Resume inside the menu's
        fade-in in a container, and in the soak after a launcher
        restart. Here the update requests are held the same way, all but
        the one the backend posts itself once the clear frame is late: it
        has to draw the clear frame and freeze on it all the same."""
        from PySide6.QtCore import QEvent, QObject
        from couchmix_launcher.backend import FREEZE_FALLBACK_MS
        self.start_fake(play_seconds=30)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        self.fake_call({"cmd": "launch", "game": la.games[0]["id"]})
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        test = self

        class Covered(QObject):
            def eventFilter(self, obj, ev):
                return ev.type() == QEvent.Type.UpdateRequest and not test.logged("clear_nudged")
        covered = Covered()
        self.view.installEventFilter(covered)  # after the gate, so it sees each event first
        self.addCleanup(self.view.removeEventFilter, covered)
        swaps = self.backend.frames.count
        self.tap("a")  # Resume
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_, timeout=2))
        self.assertEqual(self.backend.freeze_timer.interval(), FREEZE_FALLBACK_MS)
        self.assertEqual(self.logged("freeze_without_clear_frame"), [])
        self.assertGreater(self.backend.frames.count, swaps, "a clear frame was drawn")
        self.assertTrue(self.backend.clear_drawn)
        self.assertFalse(self.backend.clear_fallback)
        self.view.removeEventFilter(covered)
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        self.fake_call({"cmd": "quit"})

    def test_wakes_the_size_of_its_screen(self):
        """The screen off, the TV turned on came back at its own 4K, and
        couchmix-system set 1080p again 0.6 s later. Asleep, the launcher
        drew nothing at 4K, so labwc took it to be the size it last drew
        and sent nothing for 1080p: it woke 4K on a 1080p screen, its UI at
        double size (seen on the Pi; see render.Gate.fit). Waking, the
        window takes its screen's size. The offscreen platform won't
        resize a fullscreen window, so this one only says it's fullscreen."""
        from PySide6.QtGui import QWindow
        la = self.ready()
        b = self.backend
        self.view.visibility = lambda: QWindow.Visibility.FullScreen
        b.wrap(la.go_dark)("off", 900)
        self.assertTrue(self.pump(lambda: b.frozen_))
        self.view.resize(3840, 2160)  # labwc's 4K configure, as Qt Wayland applies it
        self.pump(timeout=0.1)
        self.assertEqual(self.view.rootObject().width(), 1920, "held while asleep")
        self.tap("right")  # wakes it
        self.assertTrue(self.pump(lambda: not b.frozen_))
        self.pump(timeout=0.2)
        size = self.view.screen().size()
        root = self.view.rootObject()
        self.assertEqual(self.view.size(), size)
        self.assertEqual((root.width(), root.height()), (size.width(), size.height()))
        self.assertEqual(self.logged("window_fit")[-1]["was"], [3840, 2160])

    def test_a_stale_configure_while_awake_is_fitted_too(self):
        """The fit at waking isn't the end of it: wlroots kept labwc's 4K,
        and labwc's next configure for anything else (focus, as Home comes
        back from a game) said 4K again, on a 1080p screen. Any size other than the screen's is
        fitted, and the UI is never laid out at it meanwhile."""
        from PySide6.QtGui import QWindow
        la = self.ready()
        b = self.backend
        self.view.visibility = lambda: QWindow.Visibility.FullScreen
        b.wrap(la.go_dark)("off", 900)
        self.assertTrue(self.pump(lambda: b.frozen_))
        self.view.resize(3840, 2160)
        self.tap("right")
        self.assertTrue(self.pump(lambda: not b.frozen_))
        self.pump(timeout=0.2)
        size = self.view.screen().size()
        root = self.view.rootObject()
        widths = []
        root.widthChanged.connect(lambda: widths.append(root.width()))
        self.view.resize(3840, 2160)  # labwc's focus configure, with the size wlroots kept
        self.pump(timeout=0.3)
        self.assertEqual(self.view.size(), size)
        self.assertEqual((root.width(), root.height()), (size.width(), size.height()))
        self.assertEqual(widths, [], "never laid out at 4K")
        self.assertEqual([r["was"] for r in self.logged("window_fit")], [[3840, 2160], [3840, 2160]])

    def test_hours_of_play_level_off(self):
        """Each soak cycle launches a game, suspends and resumes it, browses
        Game info from Home, resumes again and closes the game. Some cycles
        also reconnect a pad and change the library (every tile rebuilt).
        Once settled, more cycles add next to nothing: a delegate kept
        alive, a JS object kept per Home or a list that only grows would
        show here. The Pi's soak saw the launcher grow 11 MB in its first
        two hours, then level off."""
        la = self.ready()
        b = self.backend
        self.fake.args.play_seconds = 3600
        self.fake.args.launch_seconds = 0.05
        hello = next(g["id"] for g in la.games if g["name"] == "Hello GL")
        games = [g["id"] for g in la.games if g.get("state") == "installed" and g["name"] != "Save Hog"]

        def wait(cond, what):
            self.assertTrue(self.pump(cond, timeout=8), what)

        def home():
            self.fake_call({"cmd": "home"})
            wait(lambda: la.state == "paused" and b.look_ == "content" and not b.frozen_, "home, suspended")

        def in_front():
            wait(lambda: la.state == "running" and b.frozen_, "the game in front")

        def cycle(i):
            self.fake_call({"cmd": "launch", "game": games[i % len(games)]})
            in_front()
            home()
            self.tap("a")  # Resume
            in_front()
            home()
            self.tap("right")  # along the row, into Game info and back
            self.tap("start")
            self.tap("b")
            self.tap("left")
            self.tap("start")
            self.tap("b")
            self.tap("a")  # Resume
            in_front()
            home()
            if i % 2:
                self.fake_call({"cmd": "quit"})
            else:
                self.tap("x")
                self.tap("a")  # Close game
            wait(lambda: la.state == "idle" and la.look() == "content", "back on home")
            if i % 3 == 0:
                self.input({"event": "pads", "pads": []})
                self.input({"event": "pads", "pads": [dict(self.PAD)]})
            if i % 4 == 1:
                self.fake_call({"cmd": "remove", "id": hello})
                wait(lambda: hello not in [g["id"] for g in la.games], "Hello GL removed")
                self.fake_call({"cmd": "fake", "op": "seed", "seed": "demo"})
                wait(lambda: hello in [g["id"] for g in la.games], "Hello GL back")

        def measure():
            self.pump(timeout=0.2)
            gc.collect()
            with open("/proc/self/status") as f:
                anon = next(int(line.split()[1]) for line in f if line.startswith("RssAnon:"))
            return anon / 1024, len(gc.get_objects())

        for i in range(20):  # settling: caches, the JS heap, malloc's high-water
            cycle(i)
        anon0, objects0 = measure()
        for i in range(20, 50):
            cycle(i)
        anon1, objects1 = measure()
        # Settled, 30 cycles grew 0.4-0.8 MB in a container, and 85-94 objects,
        # the fake's own (a download thread per reseed, its launches list).
        # With deleteLater never run, every dropped delegate kept: 12 MB.
        self.assertLess(anon1 - anon0, 3.0, f"{anon0:.1f} MB to {anon1:.1f} MB")
        self.assertLess(objects1 - objects0, 300, f"{objects0} to {objects1} Python objects")
        self.assertLessEqual(len(la.toasts_said), console.TOASTS_KEPT)
        self.assertEqual(self.logged("freeze_without_clear_frame"), [])


@unittest.skipIf(qt is None, "needs PySide6")
class Design(Driver, unittest.TestCase):
    """Render Home, a suspended game and its close dialog in both themes."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="design-")
        self.sock = os.path.join(self.tmp, "sup.sock")

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])

    def test_home_suspended_and_close_dialog_in_both_modes(self):
        import fake_library_supervisor as fls
        self.fake = fls.Fake(types.SimpleNamespace(socket=self.sock, seed="design", play_seconds=600,
                                                   launch_seconds=0.2))
        self.fake.start()
        self.addCleanup(self.fake.close)
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)
        la = self.launcher()
        self.input({"event": "pads", "pads": [dict(self.PAD, layout="nintendo")]})
        self.assertTrue(self.pump(lambda: la.games and la.look() == "content" and la.downloads.get("snowline")))
        self.assertEqual([g["name"] for g in la.games][:3], ["Breakout", "Planetoid", "Snowline"])
        for mode in ("light", "dark"):
            self.look(mode)
            self.shot(f"design-home-{mode}")
        self.tap("right")
        self.tap("a")  # Planetoid starts
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        for mode in ("light", "dark"):
            self.look(mode)
            self.shot(f"design-suspended-{mode}")
            self.tap("x")
            self.assertEqual(self.backend.views["dialog"]["title"], "Close Planetoid?")
            self.shot(f"design-close-{mode}")
            self.tap("b")
        self.fake_call({"cmd": "quit"})

    def fake_call(self, msg):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(self.sock)
        s.sendall((json.dumps(msg) + "\n").encode())
        s.recv(65536)
        s.close()


class BackendLifecycleTest(unittest.TestCase):
    @unittest.skipIf(qt is None, "needs PySide6")
    def test_backend_close_and_schedule_toast_dropped(self):
        backend.QGuiApplication.instance() or backend.QGuiApplication([])
        tmp = tempfile.mkdtemp(prefix="backend-test-")
        self.addCleanup(shutil.rmtree, tmp, True)

        class FakeLS:
            def __init__(self, path, on_msg, on_up=None, on_down=None, parent=None, *,
                         line_max=sockets.LINE_MAX):
                self.path = path
                self.line_max = line_max
                self.up = True
                self.closed = False

            def send(self, **_msg):
                return True

            def close(self):
                self.closed = True

        args = types.SimpleNamespace(
            socket=os.path.join(tmp, "s1"),
            input_socket=os.path.join(tmp, "s2"),
            bt_socket=os.path.join(tmp, "s3"),
            system_socket=os.path.join(tmp, "s4"),
            state=None,
            boot_mark=None,
        )
        with mock.patch.object(backend, "LineSocket", FakeLS):
            b = backend.Backend(args, lambda *_a, **_k: None, power=True)
            self.assertEqual(b.sup.line_max, sockets.SUPERVISOR_LINE_MAX)
            for channel in (b.inp, b.bt, b.system):
                self.assertEqual(channel.line_max, sockets.LINE_MAX)
            b.look_ = "content"
            b.console.sleep = "awake"
            # A toast up and timed; once it's dropped, its timer stops.
            b.console.say("Saved.")
            b.schedule_toast()
            self.assertIsNotNone(b.console.toast)
            self.assertTrue(b.toast_timer.isActive())
            self.assertEqual(b.toast_timed, b.console.toast)

            b.console.toast = None
            self.assertIsNone(b.console.toast)
            b.schedule_toast()
            self.assertFalse(b.toast_timer.isActive())
            self.assertIsNone(b.toast_timed)

            # Arm all timers + attach a fake PowerButton, then close() and verify everything stops.
            fake_power = mock.MagicMock()
            b.power = fake_power
            for t in (b.launch_timer, b.freeze_timer, b.nudge_timer, b.sleep_fade, b.toast_timer):
                t.start(500)
            b.close()
            fake_power.close.assert_called_once()
            self.assertIsNone(b.power)
            for s in (b.sup, b.inp, b.bt, b.system):
                self.assertTrue(s.closed)
            for t in (b.launch_timer, b.freeze_timer, b.nudge_timer, b.sleep_fade, b.toast_timer):
                self.assertFalse(t.isActive())
            # Late watch_power() after close() is a no-op.
            with mock.patch.object(backend, "PowerButton") as pb_cls:
                b.watch_power()
                pb_cls.assert_not_called()

    @unittest.skipIf(qt is None, "needs PySide6")
    def test_sleep_settled_waits_for_veil_and_skips_push_while_closing(self):
        backend.QGuiApplication.instance() or backend.QGuiApplication([])
        tmp = tempfile.mkdtemp(prefix="backend-sleep-")
        self.addCleanup(shutil.rmtree, tmp, True)

        class FakeLS:
            def __init__(self, path, on_msg, on_up=None, on_down=None, parent=None, *,
                         line_max=sockets.LINE_MAX):
                self.path = path
                self.up = True
                self.closed = False

            def send(self, **_msg):
                return True

            def close(self):
                self.closed = True

        args = types.SimpleNamespace(
            socket=os.path.join(tmp, "s1"),
            input_socket=os.path.join(tmp, "s2"),
            bt_socket=os.path.join(tmp, "s3"),
            system_socket=os.path.join(tmp, "s4"),
            state=None,
            boot_mark=None,
        )
        logged = []
        with mock.patch.object(backend, "LineSocket", FakeLS):
            b = backend.Backend(args, lambda k, **kw: logged.append((k, kw)), power=False)
            self.addCleanup(b.close)
            b.view = mock.MagicMock()
            b.gate = types.SimpleNamespace(closed=False, still=False, close=mock.MagicMock(),
                                           open=mock.MagicMock(), set_still=mock.MagicMock())
            b.frames = types.SimpleNamespace(count=0, frozen_count=0, launch_seq=None, restart=False, rendered=None)
            b.console.sleep = "dim"
            self.assertFalse(b.sleep_changed("dim"))
            b.anims["sleep"] = 1
            b.sleep_settled()
            self.assertEqual(b.sleep_done, 0, "waits while veil fade still runs")
            b.view.update.assert_not_called()
            self.assertEqual(logged[-1], ("sleep_waits", {"anims": ["sleep"]}))
            self.assertTrue(b.sleep_fade.isActive())
            self.assertEqual(b.sleep_fade.interval(), 100)

            b.anims.pop("sleep")
            b.sleep_settled()
            self.assertEqual(b.sleep_done, b.sleep_seq)
            b.view.update.assert_called_once()

            # Once the settled frame is requested (sleep_done == sleep_seq),
            # refresh() skips push() until the sleep level changes again.
            with mock.patch.object(b, "push") as push:
                b.refresh()
                push.assert_not_called()
                b.console.sleep = "off"
                b.refresh()
                push.assert_called_once()


class RenderThreadSnapshotTest(unittest.TestCase):
    def test_frames_swapped_uses_synced_snapshot_without_reading_console_on_render_thread(self):
        logged = []

        class ExplodingConsole:
            def __getattr__(self, name):
                raise AssertionError(f"render thread read console.{name} unsafely!")

        class FakeBackend:
            LOOPS = ("progress",)

            def __init__(self):
                self.console = types.SimpleNamespace(state="idle", launch_cmd={"cmd": "launch"})
                self.gate = types.SimpleNamespace(closed=False)
                self.first_done = True
                self.look_ = "clear"
                self.look_seq = 7
                self.sleep_done = 3
                self.frozen_ = False
                self.pending_paint = None
                self.anims = {}
                self.started = 0.0
                self.firstFrame = mock.MagicMock()
                self.cleared = mock.MagicMock()
                self.clearDrawn = mock.MagicMock()
                self.launchDrawn = mock.MagicMock()
                self.sleepDrawn = mock.MagicMock()

        b = FakeBackend()
        f = render.Frames(b, lambda k, **kw: logged.append((k, kw)), 1.0 / 60.0)
        f.synced()
        self.assertEqual((f.sync_state, f.sync_launch_cmd), ("idle", True))

        # Replace b.console with an object that explodes on any attribute read during swapped()!
        b.console = ExplodingConsole()
        f.swapped()
        b.cleared.emit.assert_called_once()
        b.clearDrawn.emit.assert_called_once_with(7)
        b.sleepDrawn.emit.assert_called_once_with(3)

if __name__ == "__main__":
    unittest.main()
