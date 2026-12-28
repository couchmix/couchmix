"""Check the volume indicator on top of a fullscreen client in a private labwc session."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


LAUNCHER = Path(__file__).resolve().parents[1]


def wait_for(predicate, description):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if result := predicate():
            return result
        time.sleep(0.02)
    raise AssertionError(f"Timed out waiting for {description}")


class VolumeLayer(unittest.TestCase):
    @unittest.skipUnless(shutil.which("labwc") and shutil.which("grim"), "needs labwc and grim")
    def test_game_keeps_focus_under_volume(self):
        try:
            from PySide6.QtCore import QLibraryInfo
        except ImportError:
            self.skipTest("needs PySide6")
        qml = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.QmlImportsPath))
        if not (qml / "org/kde/layershell/qmldir").exists():
            self.skipTest("needs qml6-module-org-kde-layershell")

        with tempfile.TemporaryDirectory(prefix="volume-") as tmp:
            shutil.copy(LAUNCHER.parent / "console/setup/labwc/rc.xml", tmp)
            env = dict(os.environ, HOME=tmp, XDG_RUNTIME_DIR=tmp, XDG_CONFIG_HOME=tmp,
                       WAYLAND_DISPLAY="wayland-0", WLR_BACKENDS="headless", WLR_RENDERER="pixman",
                       WLR_HEADLESS_OUTPUTS="1", QT_QPA_PLATFORM="wayland", QT_QUICK_BACKEND="software")
            with subprocess.Popen(["labwc", "-C", tmp], env=env) as compositor:
                try:
                    wait_for((Path(tmp) / "wayland-0").is_socket, "private Wayland socket")
                    # The rest of the launcher suite has an offscreen QGuiApplication.
                    subprocess.run([sys.executable, __file__, "--check"], cwd=LAUNCHER,
                                   env=env, check=True, timeout=25)
                finally:
                    compositor.terminate()


def check():
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QColor, QGuiApplication, QImage
    from PySide6.QtQuick import QQuickView

    sys.path.insert(0, str(LAUNCHER))
    from couchmix_launcher.app import build, parse_args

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

    def frame():
        data = subprocess.check_output(["grim", "-g", bar_area, "-t", "ppm", "-"], timeout=3)
        return QImage.fromData(data)

    def changed(*old):
        image = frame()
        return image if image not in old else None

    def volume(seq, level):
        backend.wrap(backend.on_system)({"event": "system", "sound": {"key_seq": seq, "volume": level}})

    until(lambda: backend.frozen_, "launcher freeze")
    game = QQuickView()
    game.setColor(QColor("#0000ff"))  # exact on RGB565 and RGB888 surfaces
    game.showFullScreen()
    volume(0, 90)
    until(lambda: app.focusWindow() is game and frame().pixelColor(100, 40) == game.color(), "fullscreen game")
    before = frame()
    swaps = backend.frames.count
    volume(1, 0)
    empty = until(lambda: changed(before), "empty bar above the game")
    overlay, = (w for w in app.topLevelWindows() if w not in (game, view) and w.isVisible())
    assert overlay.flags() & Qt.WindowTransparentForInput
    assert app.focusWindow() is game
    volume(2, 50)
    half = until(lambda: changed(before, empty), "half-full bar")
    volume(3, 100)
    until(lambda: changed(before, empty, half), "full bar")
    assert overlay.isVisible() and app.focusWindow() is game
    until(lambda: not backend.gameVolume and frame() == before, "game alone after timeout")
    assert app.focusWindow() is game and backend.frames.count == swaps
    backend.close()


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        check()
    else:
        unittest.main()
