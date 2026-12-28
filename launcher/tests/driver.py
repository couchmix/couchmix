"""The real launcher, in-process and headless, for tests: the backend and
its QML in an offscreen window drawn by Qt Quick's software renderer, with
Qt's event loop pumped by the test. Presses go in the way couchmix-input
sends them.

Every QML warning is collected: a binding that throws only warns, so tests
assert there were none. Needs PySide6 (the development console image has it); `qt` is
None without it, and the tests that need it skip.
"""

import json
import os
import sys
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
LAUNCHER = os.path.dirname(HERE)
CONSOLE = os.path.join(os.path.dirname(LAUNCHER), "console")
sys.path.insert(0, LAUNCHER)

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["QT_QUICK_BACKEND"] = "software"


try:
    from PySide6.QtCore import QCoreApplication, QEvent, Qt, QtMsgType, qInstallMessageHandler
    from PySide6.QtGui import QGuiApplication
except ImportError:
    qt = None
else:
    qt = QGuiApplication.instance() or QGuiApplication([])
    WARNINGS = []

    def _collect(kind, ctx, text):
        if kind != QtMsgType.QtDebugMsg:
            WARNINGS.append(text)

    qInstallMessageHandler(_collect)
    from couchmix_launcher.app import build  # noqa: E402
    from couchmix_launcher.log import Log  # noqa: E402


class Driver:
    """Mixed into a TestCase. Needs self.tmp (results go there) and
    self.sock (the supervisor's socket)."""

    PAD = {"key": "test-pad", "slot": 0, "name": "Xbox 360 Controller", "battery": None,
           "has_home": True, "silent": False}
    shots = os.environ.get("COUCHMIX_SCREENS")

    def launcher(self, bt_socket=None, system_socket=None, input_socket=None, state=None, before_show=None, power=False):
        """before_show: called with the backend once it's built, before
        the window is shown (so before its first expose). power: watch the
        power button as the real launcher does (patch backend.PowerButton)."""
        args = types.SimpleNamespace(
            socket=self.sock, input_socket=input_socket or os.path.join(self.tmp, "no-input.sock"),
            bt_socket=bt_socket or os.path.join(self.tmp, "no-bt.sock"), results=self.tmp,
            system_socket=system_socket or os.path.join(self.tmp, "no-system.sock"), state=state, boot_mark=None)
        del WARNINGS[:]
        log = Log(self.tmp)
        self.addCleanup(log.close)  # after close_launcher's: cleanups run last first
        self.launcher_logs = getattr(self, "launcher_logs", []) + [log]
        self.backend, self.view, _ = build(args, log, power=power)
        self.view.resize(1920, 1080)
        if before_show:
            before_show(self.backend)
        self.view.show()
        self.la = self.backend.console
        self.addCleanup(self.close_launcher, self.backend, self.view)
        if input_socket is None:
            self.input({"event": "pads", "pads": [dict(self.PAD)]})
        return self.la

    def close_launcher(self, backend=None, view=None):
        """A launcher (the latest by default), once: one a test closed
        itself is gone by its cleanup."""
        backend, view = backend or self.backend, view or self.view
        if getattr(backend, "closed_by_test", False):
            return
        backend.closed_by_test = True
        backend.close()
        view.close()
        view.deleteLater()
        backend.deleteLater()
        deadline = time.monotonic() + 0.05
        while time.monotonic() < deadline:  # not pump(): no refresh of a launcher on its way out
            qt.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            time.sleep(0.005)

    def input(self, msg):
        """A message from couchmix-input, through the backend as the socket would."""
        self.backend.wrap(self.backend.on_input)(msg)

    def sup_msg(self, msg):
        """A message as if from the supervisor."""
        self.backend.wrap(self.backend.on_sup)(msg)

    def pump(self, until=None, timeout=5.0):
        # Tests call the Console directly too (open_add, type_text, ...),
        # which the backend doesn't see: hand QML the result first.
        self.backend.refresh()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            qt.processEvents()
            # deleteLater too, as app.exec() would: processEvents() outside
            # any event loop leaves it queued, so every delegate a Repeater
            # let go of stayed alive, about 0.4 MB a Home-to-Quit cycle.
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            if until and until():
                return True
            time.sleep(0.005)
        return until is None

    def button(self, action, repeat=False):
        """A press and release from couchmix-input. Home it sends to the
        supervisor itself before the launcher hears of it, so this does too."""
        msg = {"event": "press", "t": time.monotonic(), "action": action, "slot": 0, "key": "test-pad",
               "repeat": repeat, "via": "button"}
        if action == "home":
            overlay = self.la.look() == "overlay" or self.la.session_state.get("waiting_for_pads")
            msg["sent"] = {"running": "home", "paused": "home" if overlay else "resume"}.get(self.la.state)
            if msg["sent"]:
                self.la.sup.send(cmd=msg["sent"])
        self.input(msg)
        if not repeat:
            self.input({"event": "release", "t": time.monotonic(), "action": action, "slot": 0,
                        "key": "test-pad"})
        self.pump(timeout=0.03)

    def look(self, mode):
        self.backend.wrap(self.la.set_background)(mode)

    def tap(self, name, n=1):
        """A button by name. The A button confirms."""
        action = {"a": "confirm", "b": "back"}.get(name, name)
        for _ in range(n):
            self.button(action)

    def tap_to(self, label):
        """Move through the Game info grid or the list in Details."""
        acts = self.la.page_actions()
        labels = [a[0] for a in acts]
        target, current = labels.index(label), self.la.page_index(acts)
        columns = 1 if self.la.page_details else 2
        d = target // columns - current // columns
        self.tap("down" if d > 0 else "up", abs(d))
        if columns == 2 and target != self.la.page_index():
            self.tap("right" if target % 2 else "left")
        self.assertEqual(self.la.page_actions()[self.la.page_index()][0], label)

    def open_details(self):
        self.tap_to("Details")
        self.tap("a")
        self.assertTrue(self.la.page_details)

    def key(self, key, text="", mods=None, repeat=False):
        """A key on a real keyboard, through the window's event filter;
        repeat is the auto-repeat of a held key."""
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        ev = QKeyEvent(QEvent.Type.KeyPress, key, mods or Qt.KeyboardModifier.NoModifier, text, repeat)
        QGuiApplication.sendEvent(self.view, ev)
        self.pump(timeout=0.03)

    def assert_qr(self, expected):
        """Independently scan the rendered frame when the decoder is installed."""
        try:
            import zxingcpp
        except ImportError:
            return
        from PySide6.QtGui import QImage
        image = self.draw().convertToFormat(QImage.Format.Format_Grayscale8)
        pixels = image.constBits().cast("B", (image.height(), image.bytesPerLine()))
        self.assertEqual([code.text for code in zxingcpp.read_barcodes(pixels)], [expected])

    def draw(self):
        """Render the window as it is now; returns the image."""
        self.pump(timeout=0.3)  # let fades finish
        if not self.backend.gate.closed:
            return self.view.grabWindow()
        # QSGSoftwareRenderLoop::grab() runs renderWindow() directly,
        # bypassing Gate, and emits frameSwapped() if any held UpdateRequest
        # left Qt's internal updatePending flag set. Detach Frames for this
        # test-only grab so it isn't logged as a hidden_frame.
        frames = self.backend.frames
        self.view.afterSynchronizing.disconnect(frames.synced)
        self.view.frameSwapped.disconnect(frames.swapped)
        try:
            return self.view.grabWindow()
        finally:
            self.view.afterSynchronizing.connect(frames.synced, Qt.DirectConnection)
            self.view.frameSwapped.connect(frames.swapped, Qt.DirectConnection)

    def shot(self, name):
        img = self.draw()
        if self.shots:
            os.makedirs(self.shots, exist_ok=True)
            img.save(os.path.join(self.shots, name + ".png"))

    def shelf_index(self):
        return self.backend.views["home"]["browse"]["rows"][0]["index"]

    def shelf_cards(self):
        return self.backend.shelves_[0].rows

    def continue_playing_tiles(self):
        feed = self.item("homeShelfFeed")
        strip = next(child for row in feed.childItems() for child in row.childItems()
                     if child.objectName() == "continuePlaying")
        return [tile for card in strip.childItems() if card.property("jacket") for tile in card.childItems()
                if tile.objectName() == "shelfTile"]

    def item(self, name):
        """The QML item with this objectName."""
        from PySide6.QtQuick import QQuickItem
        found = self.view.rootObject().findChild(QQuickItem, name)
        self.assertIsNotNone(found, name)
        return found

    @staticmethod
    def box(item):
        """An item's rectangle in the window: (left, top, right, bottom)."""
        from PySide6.QtCore import QRectF
        r = item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))
        return r.left(), r.top(), r.right(), r.bottom()

    def drawn(self, item):
        """The boxes of what item and its descendants draw (text, rectangles:
        not the containers that only lay them out), clipped to any ancestor
        that clips."""
        from PySide6.QtQuick import QQuickItem
        out = []

        def walk(it, clip):
            if not it.isVisible() or it.opacity() == 0:
                return
            b = self.box(it)
            if it.clip():
                clip = b if clip is None else (max(clip[0], b[0]), max(clip[1], b[1]),
                                               min(clip[2], b[2]), min(clip[3], b[3]))
            if clip is not None:
                b = (max(clip[0], b[0]), max(clip[1], b[1]), min(clip[2], b[2]), min(clip[3], b[3]))
            paints = bool(it.flags() & QQuickItem.Flag.ItemHasContents)
            if paints and b[2] > b[0] and b[3] > b[1] and it.width() > 0 and it.height() > 0:
                out.append((it, b))
            for child in it.childItems():
                walk(child, clip)
        walk(item, None)
        return out

    def logged(self, kind):
        for log in getattr(self, "launcher_logs", ()):
            log.flush()  # its thread writes the lines a moment after they're logged
        with open(os.path.join(self.tmp, "launcher.jsonl")) as f:
            return [r for r in map(json.loads, f) if r["kind"] == kind]

    def qml_warnings(self):
        return [w for w in WARNINGS if "qml" in w.lower() or "TypeError" in w or "ReferenceError" in w]
