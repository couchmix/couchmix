"""Couchmix Launcher: home, All games, Game info, Add a game, Settings and
pairing, in Qt Quick (QML) with Python for the sockets.

  python3 -m couchmix_launcher [--results DIR] [--windowed --size 1280x720]

Inputs: couchmix-input for every pad action, Home and player slots (its
socket, couchmix-input.sock); the supervisor for games and the library
(couchmix.sock); couchmix-bt for pairing (couchmix-bt.sock);
couchmix-system for Settings and the power menu (couchmix-system.sock);
couchmix-reporter for diagnostic reports (couchmix-reporter.sock);
the Pi's power button; a real keyboard for development. Every socket
reconnects on its own, so the services can start and restart in any
order. Home's place, appearance and background are kept in
--state (~/couchmix/launcher-state.json). --boot-mark, in the runtime
directory, says Who's playing has come up this boot.

The window is native Wayland with app_id couchmix-launcher, which the labwc
rules and the supervisor's focus switching (wlrctl) match. It starts
fullscreen, or Qt would draw a title bar first, and has an alpha channel:
the frame it freezes on behind a game is clear, so what a later Home
raises shows nothing stale. Until the supervisor says what's in front (or
1.5 s pass) the window is clear: a launcher restarted under a game draws
nothing over it.

Its type is Figtree (launcher/fonts, OFL), loaded before the QML, so
nothing depends on the system's fonts.

Logs to <results>/launcher.jsonl (see render.py and console.py for the
records); the bench reads launcher_start, first_frame, painted and frames.
"""

import argparse
import json
from pathlib import Path
import os
import signal
import sys
import time

STARTED = time.monotonic()  # before Qt loads
HERE = os.path.dirname(os.path.abspath(__file__))
QML = os.path.join(os.path.dirname(HERE), "qml", "Main.qml")
FONTS = os.path.join(os.path.dirname(HERE), "fonts")
APP_ID = "couchmix-launcher"

os.environ.setdefault("QT_QPA_PLATFORM", "wayland")
# No client-side title bar, ever: labwc's rule turns server decorations off.
os.environ.setdefault("QT_WAYLAND_DISABLE_WINDOWDECORATION", "1")
# Grey text edges. With desktop GL, Qt Quick's text is antialiased per
# subpixel, which a TV shows as orange and blue fringes.
os.environ.setdefault("QSG_DISTANCEFIELD_ANTIALIASING", "gray")

from PySide6.QtCore import QUrl, Qt  # noqa: E402
from PySide6.QtGui import QColor, QFontDatabase, QGuiApplication  # noqa: E402
from PySide6.QtQuick import QQuickView  # noqa: E402

from .backend import Backend  # noqa: E402
from .console import runtime_dir  # noqa: E402
from .cover_provider import CoverImageProvider, IconImageProvider  # noqa: E402
from .log import Log  # noqa: E402
from .render import Frames, Gate  # noqa: E402


def parse_args(argv=None):
    rt = runtime_dir()
    p = argparse.ArgumentParser(prog="couchmix_launcher", description=__doc__.split("\n")[0])
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p.add_argument("--input-socket", default=os.path.join(rt, "couchmix-input.sock"))
    p.add_argument("--bt-socket", default=os.path.join(rt, "couchmix-bt.sock"))
    p.add_argument("--system-socket", default=os.path.join(rt, "couchmix-system.sock"))
    p.add_argument("--report-socket", default=os.path.join(rt, "couchmix-reporter.sock"))
    p.add_argument("--state", default=os.path.expanduser("~/couchmix/launcher-state.json"),
                   help="where home's place, appearance and background are kept across restarts")
    p.add_argument("--boot-mark", default=os.path.join(rt, "couchmix-whos-playing"),
                   help="made once Who's playing has come up; the runtime directory empties at boot")
    p.add_argument("--results", default=os.path.expanduser("~/couchmix/results"))
    p.add_argument("--windowed", action="store_true")
    p.add_argument("--size", default="1280x720", help="window size with --windowed")
    return p.parse_args(argv)


def load_fonts(log=None):
    """Figtree's 600 to 800, once per process (tests build several
    launchers): QML asks for the family "Figtree" and a weight (Theme.qml's
    medium, semibold and bold)."""
    if getattr(load_fonts, "done", False):
        return
    load_fonts.done = True
    for name in sorted(os.listdir(FONTS)):
        if name.endswith(".ttf") and QFontDatabase.addApplicationFont(os.path.join(FONTS, name)) < 0 and log:
            log("error", where="fonts", error=f"couldn't load {name}")


def build(args, log, started=STARTED, power=True):
    """The backend and its window, not yet shown. Needs a QGuiApplication."""

    load_fonts(log)
    backend = Backend(args, log, started=started, power=power)
    ready = Path(args.socket).parent / "couchmix-launcher.ready"
    ready.unlink(missing_ok=True)
    def presented():
        release = Path("/etc/couchmix-release")
        if release.is_file():
            metadata = dict(line.split("=", 1) for line in release.read_text().splitlines() if "=" in line)
            if metadata.get("LAYOUT") == "ab":
                tmp = ready.with_suffix(".tmp")
                tmp.write_text(json.dumps({"pid": os.getpid(), "frames_swapped": 1,
                                           "revision": metadata["REVISION"], "version": metadata["VERSION"]}))
                tmp.replace(ready)
    backend.firstFrame.connect(presented, Qt.QueuedConnection)
    view = QQuickView()
    fmt = view.requestedFormat()
    fmt.setAlphaBufferSize(8)  # what's frozen behind a game is clear
    # Qt Quick draws opaque items front to back against the depth buffer;
    # without one, things behind paint over things in front.
    fmt.setDepthBufferSize(24)
    fmt.setStencilBufferSize(8)
    view.setFormat(fmt)
    view.setColor(QColor(0, 0, 0, 0))
    view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
    view.setTitle("Couchmix Launcher")
    view.setCursor(Qt.BlankCursor)
    gate = Gate(view, backend)
    view.installEventFilter(gate)
    backend.cover_provider = CoverImageProvider(backend.cover_loader)
    backend.icon_provider = IconImageProvider()
    view.engine().addImageProvider("cover", backend.cover_provider)
    view.engine().addImageProvider("icon", backend.icon_provider)
    view.rootContext().setContextProperty("backend", backend)
    view.setSource(QUrl.fromLocalFile(QML))
    if view.status() != QQuickView.Status.Ready:
        raise RuntimeError("\n".join(e.toString() for e in view.errors()))
    screen = view.screen()
    hz = screen.refreshRate() if screen and screen.refreshRate() > 1 else 60.0
    frames = Frames(backend, log, 1.0 / hz)
    if screen:
        # couchmix-system can change the mode (50 Hz on some TVs): frame
        # times are judged against the refresh the screen has now.
        screen.refreshRateChanged.connect(lambda r: setattr(frames, "period", 1.0 / r) if r > 1 else None)
    # Direct: these run on the render thread, and are timed there.
    view.afterSynchronizing.connect(frames.synced, Qt.DirectConnection)
    view.frameSwapped.connect(frames.swapped, Qt.DirectConnection)
    backend.attach(view, gate, frames)
    return backend, view, hz


def main(argv=None):
    args = parse_args(argv)
    # SIGTERM and SIGINT just end the process: a Python handler would need
    # the event loop to wake up for it.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    log = Log(args.results)
    app = QGuiApplication(sys.argv[:1])
    app.setDesktopFileName(APP_ID)  # Qt Wayland's xdg app_id
    app.setApplicationName(APP_ID)
    try:
        backend, view, hz = build(args, log)
    except RuntimeError as e:
        print(e, file=sys.stderr)
        log.close()
        return 1
    if args.windowed:
        w, h = (int(v) for v in args.size.split("x"))
        view.resize(w, h)
        view.show()
    else:
        view.showFullScreen()  # before the first frame: no decorated flash
    log("launcher_start", boot_id=os.environ.get("COUCHMIX_BOOT_ID"), size=[view.width(), view.height()],
        platform=QGuiApplication.platformName(), render_loop=os.environ.get("QSG_RENDER_LOOP", "default"), refresh_hz=round(hz, 2),
        startup_s=round(time.monotonic() - STARTED, 3), pid=os.getpid())
    code = app.exec()
    log.close()  # what's queued, before os._exit takes its thread
    # Skip teardown: closing the window waits on the render thread.
    os._exit(code)
