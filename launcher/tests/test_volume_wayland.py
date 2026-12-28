"""Check the launcher layers over a fullscreen game in a private labwc session."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest


LAUNCHER = Path(__file__).resolve().parents[1]
TOOLS = "labwc", "grim", "wlrctl", "wlr-randr"


def wait_for(predicate, description):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if result := predicate():
            return result
        time.sleep(0.02)
    raise AssertionError(f"Timed out waiting for {description}")


class GameLayers(unittest.TestCase):
    @unittest.skipUnless(all(map(shutil.which, TOOLS)), "needs " + ", ".join(TOOLS))
    def test_game_keeps_focus_under_volume_and_dim(self):
        try:
            from PySide6.QtCore import QLibraryInfo
        except ImportError:
            self.skipTest("needs PySide6")
        qml = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.QmlImportsPath))
        if not (qml / "org/kde/layershell/qmldir").exists():
            self.skipTest("needs qml6-module-org-kde-layershell")

        with tempfile.TemporaryDirectory(prefix="volume-") as tmp:
            # With keys to plug in a TV and to unplug it: an output that's
            # only turned off doesn't take the layers on it along.
            rc = (LAUNCHER.parent / "console/setup/labwc/rc.xml").read_text()
            keys = "".join(f'<keybind key="{key}"><action name="VirtualOutput{does}" output_name="TV"/></keybind>'
                           for key, does in (("a", "Add"), ("r", "Remove")))
            (Path(tmp) / "rc.xml").write_text(rc.replace("<keyboard>", "<keyboard>" + keys, 1))
            env = dict(os.environ, HOME=tmp, XDG_RUNTIME_DIR=tmp, XDG_CONFIG_HOME=tmp,
                       WAYLAND_DISPLAY="wayland-0", WLR_BACKENDS="headless", WLR_RENDERER="pixman",
                       WLR_HEADLESS_OUTPUTS="1", QT_QPA_PLATFORM="wayland", LIBGL_ALWAYS_SOFTWARE="1")
            # OpenGL, as on a console: Qt's software renderer keeps
            # animations going in cases where OpenGL doesn't.
            env.pop("QT_QUICK_BACKEND", None)
            with subprocess.Popen(["labwc", "-C", tmp], env=env) as compositor:
                try:
                    wait_for((Path(tmp) / "wayland-0").is_socket, "private Wayland socket")
                    # The rest of the launcher suite has an offscreen QGuiApplication.
                    subprocess.run([sys.executable, __file__, "--check"], cwd=LAUNCHER,
                                   env=env, check=True, timeout=40)
                finally:
                    compositor.terminate()


def game():
    """A blue fullscreen window that says when it gains or loses focus."""
    from PySide6.QtGui import QColor, QGuiApplication
    from PySide6.QtQuick import QQuickView

    app = QGuiApplication([])
    view = QQuickView()
    view.setColor(QColor("#0000ff"))  # exact on RGB565 and RGB888 surfaces
    app.focusWindowChanged.connect(lambda window: print("focused" if window is view else "unfocused", flush=True))
    view.showFullScreen()
    app.exec()


def check():
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QColor, QGuiApplication, QImage

    sys.path.insert(0, str(LAUNCHER))
    from couchmix_launcher.app import build, parse_args

    blue = QColor("#0000ff")

    def run(*command):
        return subprocess.run(command, check=True, timeout=5, stdout=subprocess.PIPE).stdout

    # A docked handheld: its own screen is off.
    def dock():
        run("wlrctl", "keyboard", "type", "a")
        wait_for(lambda: b"TV " in run("wlr-randr"), "the TV")
        run("wlr-randr", "--output", "HEADLESS-1", "--off", "--output", "TV", "--pos", "0,0")

    # The TV's output goes, and couchmix-system turns the handheld's own
    # screen on after it.
    def undock():
        run("wlrctl", "keyboard", "type", "r")
        gone = time.monotonic()
        until(lambda: time.monotonic() - gone > 0.5, "a while without an output")
        run("wlr-randr", "--output", "HEADLESS-1", "--on", "--pos", "0,0")

    dock()
    app = QGuiApplication([])
    backend, view, _ = build(parse_args([]), lambda *_a, **_kw: None, power=False)
    view.showFullScreen()
    backend.wrap(backend.on_sup)({"event": "state", "state": "running", "game": "a1"})

    def until(predicate, description):
        def pump():
            app.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            return predicate()
        return wait_for(pump, description)

    screen = app.primaryScreen().size()
    # Capture the whole bar so both halves of the fill are visible.
    bar_area = f"{screen.width() * 3 // 8},0 {screen.width() // 4}x{screen.height() // 6}"

    def capture(*area):
        return QImage.fromData(run("grim", *area, "-t", "ppm", "-"))

    def frame():
        return capture("-g", bar_area)

    def changed(*old):
        image = frame()
        return image if image not in old else None

    def volume(seq, level):
        backend.wrap(backend.on_system)({"event": "system", "sound": {"key_seq": seq, "volume": level}})

    def layer():
        window, = (w for w in app.topLevelWindows() if w is not view and w.isVisible())
        assert window.flags() & Qt.WindowTransparentForInput
        return window

    until(lambda: backend.frozen_, "launcher freeze")
    focus = []
    # Its own process, as every game is: a second window in this one would
    # keep Qt's animations going behind the frozen launcher.
    with subprocess.Popen([sys.executable, __file__, "--game"], stdout=subprocess.PIPE, text=True) as player:
        threading.Thread(target=lambda: focus.extend(map(str.strip, player.stdout)), daemon=True).start()
        try:
            volume(0, 90)
            until(lambda: focus and frame().pixelColor(100, 40) == blue, "fullscreen game")
            before = frame()
            swaps = backend.frames.count
            volume(1, 0)
            empty = until(lambda: changed(before), "empty bar above the game")
            overlay = layer()
            volume(2, 50)
            half = until(lambda: changed(before, empty), "half-full bar")
            volume(3, 100)
            until(lambda: changed(before, empty, half), "full bar")
            assert layer() is overlay
            until(lambda: not backend.gameVolume and frame() == before, "game alone after timeout")

            def dim():
                backend.wrap(backend.console.go_dark)("dim", 120)

            def blue_now():
                return frame().pixelColor(100, 40).blue()

            def dimmed(when):
                until(lambda: 70 <= blue_now() <= 80, f"dimmed game {when}")
                image = capture()
                for x in (0, image.width() - 1):
                    for y in (0, image.height() - 1):
                        assert 70 <= image.pixelColor(x, y).blue() <= 80
                layer()
                assert backend.frozen_

            def bright():
                backend.wrap(backend.on_input)({"event": "game_activity"})
                until(lambda: frame() == before, "game back at full brightness")

            dim()
            dimmed("at first")
            # The layer goes with its output, whatever it was doing.
            undock()
            dimmed("on the other screen")
            bright()
            dim()
            dimmed("again")
            bright()
            dock()
            dim()
            until(lambda: blue_now() < 250, "the start of a fade")
            undock()
            bright()
            dim()
            dimmed("after a fade cut short")
            bright()
            assert focus == ["focused"], focus
            assert backend.frames.count == swaps, "the frozen launcher drew"
        finally:
            player.terminate()
    backend.close()
    view.close()
    view.deleteLater()
    backend.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        check()
    elif sys.argv[1:] == ["--game"]:
        game()
    else:
        unittest.main()
