"""The bridge between Console (the launcher's logic) and QML.

Every socket message, press, key and timer goes to the Console, and then
refresh() works out what changed: each view (the theme, home's row, Game
info, the keyboard, ...) is recomputed and handed to QML only if it
differs. While the window is clear for a game (starting or in front) its
views stay frozen. The volume bar and dimming layer update separately.
The views catch up the moment the game leaves the front, before the first frame.

The backend also owns what needs Qt: the render gate and frame records
(render.py), clearing the window before a launch, toasts' timing, the
keyboard and clipboard, and asking the supervisor to hand the focus back
to a game after a restart.
"""

import functools
import os
import time
import traceback
from urllib.parse import unquote, urlparse

from PySide6.QtCore import (QAbstractListModel, QByteArray, QModelIndex, QObject, QTimer,
                            Qt, Property, Signal, Slot)
from PySide6.QtGui import QGuiApplication

from . import covers, osk
from .cover_provider import CoverLoader
from .navigation import LauncherMenus
from .console import GAME_FRONT, SCREENS
from .power import POWER_BUTTONS, PowerButton
from .sockets import LineSocket, SUPERVISOR_LINE_MAX

LAUNCH_FALLBACK_MS = 150  # send launch even if the clearing frame never comes
# A clear frame that hasn't come this long after the game went in front:
# ask for it around Qt Wayland, which holds a window's update requests
# until its last frame's callback, and wlroots sends none to a covered
# surface. So a frame of ours in flight as the game's window covered
# ours (a Resume while the Home menu fades in) kept the clear frame from
# ever coming. Asked, Qt draws it, waits its 100 ms for that callback and
# swaps it anyway. Not sooner: the frame in flight may still be in that
# wait, and the GUI thread would wait on it to sync.
CLEAR_NUDGE_MS = 150
# Freeze behind a game even if the clear frame never comes. Past the nudge
# and its 100 ms.
FREEZE_FALLBACK_MS = 450
# The same while the supervisor holds the game's window below ours: we're
# on top, so the clear frame will come. Past its --raise-hold (0.5 s), when
# it raises the game anyway.
FREEZE_HELD_FALLBACK_MS = 1000
# The veil over the screen as it dims (to 30%) and goes black before the
# output goes off, and as it lifts (Main.qml's).
SLEEP_FADE_MS = {"dim": 800, "off": 400, "awake": 150}
TOAST_MS = 4500
TOAST_GAP_MS = 350  # between one toast leaving and the next arriving
GAME_VOLUME_MS = 1500  # from the last press, including repeats at 0% and 100%
# Keys that repeat while held, as couchmix-input repeats a pad's buttons.
REPEATS = ("up", "down", "left", "right", "x", "lb", "rb", "delete")
NAV_ACTIONS = frozenset(("up", "down", "left", "right"))
MAX_SHELVES = 6


@functools.lru_cache(maxsize=512)
def _uri_to_path(uri):
    if isinstance(uri, str) and uri.startswith("file://"):
        return unquote(urlparse(uri).path)
    return None


def _file_mtime_ns(path, cache=None):
    if cache is not None and path in cache:
        return cache[path]
    try:
        mtime = os.stat(path).st_mtime_ns
    except OSError:
        mtime = 0
    if cache is not None:
        cache[path] = mtime
    return mtime


def _qml_cover(cover, gid, mtime_cache=None, *, jacket=False):
    """Compact QML cover metadata (no procedural shapes array)."""
    if not isinstance(cover, dict) or not cover:
        return {}
    image = cover.get("image")
    if isinstance(image, str) and image.startswith("file:"):
        path = _uri_to_path(image)
        url = (covers.file_cover_uri(gid, path, _file_mtime_ns(path, mtime_cache), jacket=jacket)
               if path else covers.gen_cover_uri(gid))
        return {"url": url, "image": image, "bg": cover.get("bg", "#161820"),
                "title": cover.get("title", "#ffffff"), "second": "#aa90ff", "hasArtwork": True}
    if "bg" in cover:
        return {"url": covers.gen_cover_uri(gid), "bg": cover["bg"],
                "title": cover.get("title", "#ffffff"), "second": covers.cover_second(cover), "hasArtwork": False}
    return {}


def _wp_cover(qcov, kind):
    if kind == "repo":
        return {"bg": "#13b872"}
    if kind == "devmode":
        return {"bg": "#ff5596"}
    if not qcov:
        return None
    out = {}
    for k in ("bg", "second", "image"):
        if k in qcov:
            out[k] = qcov[k]
    return out or None


def _qml_tile(row, mtime_cache=None):
    key = row.get("key", "")
    kind = row.get("kind", "")
    gid = key[5:] if key.startswith("game:") else key
    qcov = _qml_cover(row.get("cover"), gid, mtime_cache) if kind == "game" else {}
    return {
        "key": key,
        "kind": kind,
        "name": row.get("name", ""),
        "badge": row.get("badge", ""),
        "brief": row.get("brief", ""),
        "tone": row.get("tone", ""),
        "icon": row.get("icon", ""),
        "progress": row.get("progress", -2.0),
        "coverUrl": qcov.get("url", ""),
        "coverBg": qcov.get("bg", ""),
        "coverTitle": qcov.get("title", ""),
        "hasArtwork": qcov.get("hasArtwork", False),
        "_wp": _wp_cover(qcov, kind),
    }


class Tiles(QAbstractListModel):
    """Tile list model with primitive scalar roles (no nested dicts per tile).

    For the Library grid (in_place=False): insert, remove, and move individual
    tiles on small changes (like promoting a suspended game), and reset cleanly
    on bulk reorders (like sorting 200 games) for a virtualized GridView.
    For fixed 6-slot Home/Search shelves (in_place=True): update slots in place
    so visible shelf delegates keep their identity across paging and suspends.
    """

    ROLES = ("kind", "name", "badge", "brief", "tone", "icon", "progress",
             "coverUrl", "coverBg", "coverTitle", "hasArtwork")

    def __init__(self, parent=None, in_place=False):
        super().__init__(parent)
        self.rows = []
        self.in_place = in_place
        self._index_by_key = {}
        self.roles = {Qt.UserRole + i: QByteArray(r.encode()) for i, r in enumerate(self.ROLES)}

    def roleNames(self):
        return self.roles

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role):
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        i = role - Qt.UserRole
        return self.rows[index.row()].get(self.ROLES[i]) if 0 <= i < len(self.ROLES) else None

    def _rebuild_index(self):
        self._index_by_key = {r["key"]: i for i, r in enumerate(self.rows)}

    def update_row(self, key, row):
        i = self._index_by_key.get(key)
        if i is None:
            return False
        if self.rows[i] != row:
            self.rows[i] = row
            idx = self.index(i)
            self.dataChanged.emit(idx, idx)
        return True

    def _replace_in_place(self, rows):
        old_n, new_n = len(self.rows), len(rows)
        if new_n < old_n:
            self.beginRemoveRows(QModelIndex(), new_n, old_n - 1)
            del self.rows[new_n:]
            self.endRemoveRows()
        common_n = min(old_n, new_n)
        first = last = None
        for i in range(common_n):
            if self.rows[i] != rows[i]:
                self.rows[i] = rows[i]
                if first is None:
                    first = i
                last = i
        if first is not None:
            self.dataChanged.emit(self.index(first), self.index(last))
        if new_n > old_n:
            self.beginInsertRows(QModelIndex(), old_n, new_n - 1)
            self.rows.extend(rows[old_n:])
            self.endInsertRows()
        self._rebuild_index()

    def set_rows(self, rows):
        if rows == self.rows:
            return
        if self.in_place:
            self._replace_in_place(rows)
            return
        keys = [r["key"] for r in rows]
        old = [r["key"] for r in self.rows]
        gone = set(old) - set(keys)
        came = set(keys) - set(old)
        old_pos = {k: i for i, k in enumerate(old)}
        common = [old_pos[k] for k in keys if k in old_pos]
        out_of_order = sum(1 for a, b in zip(common, common[1:]) if b < a)
        if not self.rows or len(set(keys)) != len(keys):
            self.beginResetModel()
            self.rows = rows
            self._rebuild_index()
            self.endResetModel()
            return
        # Bulk reorder (e.g. a library refresh across 200 games): update rows
        # in place so GridView keeps its visible delegates instead of destroying
        # and recreating them on beginResetModel().
        if len(gone) + len(came) > 4 or out_of_order > 4:
            self._replace_in_place(rows)
            return
        for i in range(len(self.rows) - 1, -1, -1):
            if self.rows[i]["key"] in gone:
                self.beginRemoveRows(QModelIndex(), i, i)
                del self.rows[i]
                self.endRemoveRows()
        for i, row in enumerate(rows):
            key = row["key"]
            if i < len(self.rows) and self.rows[i]["key"] == key:
                continue
            if key in came:
                self.beginInsertRows(QModelIndex(), i, i)
                self.rows.insert(i, row)
                self.endInsertRows()
                continue
            j = next(j for j in range(i + 1, len(self.rows)) if self.rows[j]["key"] == key)
            self.beginMoveRows(QModelIndex(), j, j, QModelIndex(), i)
            self.rows.insert(i, self.rows.pop(j))
            self.endMoveRows()
        for i, (old_r, new_r) in enumerate(zip(self.rows, rows)):
            if old_r != new_r:
                self.rows[i] = new_r
                self.dataChanged.emit(self.index(i), self.index(i))
        self._rebuild_index()


def view_property(name, kind):
    """A read-only property for QML whose value lives in self.views."""
    signal = Signal()
    return signal, Property(kind, lambda self: self.views.get(name), notify=signal)


class Backend(QObject):
    # Animations that run on their own rather than in answer to a press:
    # the frame records' ui_* figures leave them out.
    LOOPS = ("progress", "pairing", "joining", "devmode")

    firstFrame = Signal()
    cleared = Signal()  # a frame with nothing on it was swapped (render thread)
    clearDrawn = Signal(int)  # the same, with the look_seq it was drawn under
    launchDrawn = Signal()  # the starting screen is out (render thread)
    sleepDrawn = Signal(int)  # the veil's last frame for that sleep_seq is out (render thread)

    lookChanged = Signal()
    frozenChanged = Signal()
    coverLoaded = Signal()
    themeChanged, theme = view_property("theme", "QVariantMap")
    screenChanged, screen = view_property("screen", str)
    homeChanged, home = view_property("home", "QVariantMap")
    searchChanged, search = view_property("search", "QVariantMap")
    allGamesChanged, allGames = view_property("allGames", "QVariantMap")
    headerChanged, header = view_property("header", "QVariantMap")
    pmenuChanged, pmenu = view_property("pmenu", "QVariantMap")
    sessionPlayersChanged, sessionPlayers = view_property("sessionPlayers", "QVariantMap")
    whosChanged, whos = view_property("whos", "QVariantMap")
    pformChanged, pform = view_property("pform", "QVariantMap")
    pageChanged, page = view_property("page", "QVariantMap")
    pageStatusChanged, pageStatus = view_property("pageStatus", "QVariantMap")
    audiopairChanged, audiopair = view_property("audiopair", "QVariantMap")
    pairingChanged, pairing = view_property("pairing", "QVariantMap")
    orderChanged, order = view_property("order", "QVariantMap")
    padtestChanged, padtest = view_property("padtest", "QVariantMap")
    # The password keyboard, the join screen, the setup's own.
    wifipassChanged, wifipass = view_property("wifipass", "QVariantMap")
    wifijoinChanged, wifijoin = view_property("wifijoin", "QVariantMap")
    setupwifiChanged, setupwifi = view_property("setupwifi", "QVariantMap")
    installChanged, install = view_property("install", "QVariantMap")
    setuptvChanged, setuptv = view_property("setuptv", "QVariantMap")
    # Developer mode's screen.
    devmodeChanged, devmode = view_property("devmode", "QVariantMap")
    # Hardware performance check screen.
    hwbenchChanged, hwbench = view_property("hwbench", "QVariantMap")
    sleepChanged, sleep = view_property("sleep", str)
    pickerChanged, picker = view_property("picker", "QVariantMap")
    dialogChanged, dialog = view_property("dialog", "QVariantMap")
    launchChanged, launch = view_property("launch", "QVariantMap")
    toastChanged, toast = view_property("toast", str)
    toastQuietChanged, toastQuiet = view_property("toastQuiet", bool)
    toastBottomChanged, toastBottom = view_property("toastBottom", bool)
    toastVolumeChanged, toastVolume = view_property("toastVolume", "QVariantMap")
    gameVolumeChanged, gameVolume = view_property("gameVolume", "QVariantMap")
    gameDimmedChanged, gameDimmed = view_property("gameDimmed", bool)
    parentPanelChanged, parentPanel = view_property("parentPanel", "QVariantMap")
    settingsChanged, settings = view_property("settings", "QVariantMap")
    powerScreenChanged, powerScreen = view_property("powerScreen", "QVariantMap")

    VIEWS = {
        # First: everything else is drawn in its colours.
        "theme": LauncherMenus.theme_view,
        "screen": lambda c: c.screen,
        "home": LauncherMenus.home_view,
        "search": LauncherMenus.home_view,
        "allGames": LauncherMenus.all_view,
        "header": LauncherMenus.header_view,
        "parentPanel": LauncherMenus.parent_view,
        "pmenu": LauncherMenus.pmenu_view,
        "whos": LauncherMenus.whos_view,
        "sessionPlayers": LauncherMenus.session_view,
        "pform": LauncherMenus.pform_view,
        "page": LauncherMenus.page_view,
        "pageStatus": LauncherMenus.page_status_view,
        "audiopair": LauncherMenus.audiopair_view,
        "pairing": LauncherMenus.pairing_view,
        "order": LauncherMenus.order_view,
        "padtest": LauncherMenus.padtest_view,
        "wifipass": LauncherMenus.wifipass_view,
        "wifijoin": LauncherMenus.wifijoin_view,
        "setupwifi": LauncherMenus.setupwifi_view,
        "setuptv": LauncherMenus.setuptv_view,
        "install": LauncherMenus.install_view,
        "devmode": LauncherMenus.devmode_view,
        "hwbench": LauncherMenus.hwbench_view,
        "sleep": LauncherMenus.sleep_view,
        "picker": LauncherMenus.picker_view,
        "dialog": LauncherMenus.dialog_view,
        "launch": LauncherMenus.launch_view,
        # Before toast: Toast.qml reads them when the text changes.
        "toastQuiet": lambda c: c.toast in c.quiet,
        "toastBottom": lambda c: c.toast in c.pad_toasts,
        "toastVolume": lambda c: c.volume_toast if c.toast == c.volume_toast.get("text") else {},
        "toast": lambda c: c.toast or "",
        "settings": LauncherMenus.settings_view,
        "powerScreen": LauncherMenus.power_view,
    }
    # Views that only ever produce non-empty data on specific screens; when
    # off-screen and already {}, push() skips recomputing them.
    SCREEN_VIEWS = {
        "pmenu": ("home",),
        "whos": ("whos",),
        "sessionPlayers": ("session_players",),
        "pform": ("profile",),
        "page": ("game",),
        "pageStatus": ("game",),
        "audiopair": ("audiopair",),
        "pairing": ("pairing",),
        "order": ("order",),
        "padtest": ("padtest",),
        "wifipass": ("wifipass",),
        "wifijoin": ("wifijoin",),
        "setupwifi": ("setupwifi",),
        "setuptv": ("setuptv", "setup4k"),
        "install": ("install",),
        "devmode": ("devmode",),
        "hwbench": ("hwbench",),
    }

    def __init__(self, args, log, started=None, power=True):
        super().__init__()
        self.log = log
        self.started = time.monotonic() if started is None else started
        self.view = None
        self.gate = None
        self.frames = None
        self.views = {"gameVolume": {}, "gameDimmed": False}
        self.look_ = "clear"
        self.look_seq = 0  # one more every time the look changes
        self.look_since = time.monotonic()  # when it last did
        self.clear_drawn = False  # a clear frame is out since the look became clear
        self.clear_fallback = False  # ... or, past FREEZE_FALLBACK_MS, taken as out
        self.watching = False  # afterRendering connected: see watch_swaps()
        self.frozen_ = False
        self.first_done = False
        self.refocused = False
        self.pending_paint = None  # the state whose first frame to log as painted
        self.anims = {}
        self.errors_logged = set()
        self.all_ = Tiles(self)  # All games
        self.shelves_ = [Tiles(self, in_place=True) for _ in range(MAX_SHELVES)]
        self.search_tiles_ = Tiles(self, in_place=True)
        self.cover_loader = CoverLoader(self)
        self.cover_loader.coverReady.connect(self.coverLoaded, Qt.QueuedConnection)
        self.cover_provider = None
        self.icon_provider = None
        self._cover_mtimes = {}
        self._tiles_dirty = True
        self._tiles_unchanged = False
        self._dl_tick_gid = None
        self.launch_armed = None
        self.launch_timer = QTimer(self)
        self.launch_timer.setSingleShot(True)
        self.launch_timer.timeout.connect(lambda: self.send_launch("timer"))
        self.cleared.connect(lambda: self.send_launch("frame"), Qt.QueuedConnection)
        self.clearDrawn.connect(self.on_clear_drawn, Qt.QueuedConnection)
        self.launchDrawn.connect(self.refresh, Qt.QueuedConnection)
        self.freeze_timer = QTimer(self)
        self.freeze_timer.setSingleShot(True)
        self.freeze_timer.setInterval(FREEZE_FALLBACK_MS)
        self.freeze_timer.timeout.connect(self.freeze_anyway)
        self.nudge_timer = QTimer(self)
        self.nudge_timer.setSingleShot(True)
        self.nudge_timer.setInterval(CLEAR_NUDGE_MS)
        self.nudge_timer.timeout.connect(self.nudge_clear)
        self.nudge_seq = None  # the look_seq the nudge timer last started for: once each
        self.firstFrame.connect(self.on_first_frame, Qt.QueuedConnection)
        # The screen's sleep (sleep_changed): its level as last handed to
        # QML, numbered; the number whose fade is over (sleep_done, which
        # Frames reads) and whose frame after it is out (sleep_drawn).
        self.sleep_level = "awake"
        self.sleep_seq = 0
        self.sleep_done = 0
        self.sleep_drawn = 0
        self.sleep_since = 0.0
        self.slept = None  # (when, frames.count) as it froze for the sleep
        self.sleep_fade = QTimer(self)
        self.sleep_fade.setSingleShot(True)
        self.sleep_fade.timeout.connect(self.sleep_settled)
        self.sleepDrawn.connect(self.on_sleep_drawn, Qt.QueuedConnection)
        self.toast_timer = QTimer(self)
        self.toast_timer.setSingleShot(True)
        self.toast_timer.setInterval(TOAST_MS)
        self.toast_timer.timeout.connect(self.toast_done)
        self.toast_gap = False
        self.toast_timed = None  # the toast the timer runs for
        self.volume_timer = QTimer(self)
        self.volume_timer.setSingleShot(True)
        self.volume_timer.setInterval(GAME_VOLUME_MS)
        self.volume_timer.timeout.connect(self.set_game_volume)
        self.sup = LineSocket(args.socket, self.wrap(self.on_sup), self.wrap(self.on_sup_up),
                              self.wrap(lambda: self.console.on_sup_down()), parent=self, line_max=SUPERVISOR_LINE_MAX)
        self.inp = LineSocket(args.input_socket, self.wrap(self.on_input),
                              self.wrap(lambda: self.console.on_input_up()),
                              self.wrap(lambda: self.console.on_input_down()), parent=self)
        self.bt = LineSocket(args.bt_socket, self.wrap(lambda m: self.console.on_bt(m)),
                             self.wrap(lambda: self.console.on_bt_up()),
                             self.wrap(lambda: self.console.on_bt_down()), parent=self)
        # couchmix-system: Settings and the power menu.
        self.system = LineSocket(args.system_socket,
                                 self.wrap(self.on_system),
                                 self.wrap(lambda: self.console.on_system_up()),
                                 self.wrap(lambda: self.console.on_system_down()), parent=self)
        report_path = getattr(args, "report_socket", os.path.join(os.path.dirname(args.socket), "couchmix-reporter.sock"))
        self.reporter = LineSocket(report_path, self.wrap(lambda m: self.console.on_report(m)),
                                   self.wrap(lambda: self.reporter.send(cmd="status")),
                                   self.wrap(lambda: self.console.report_down()), parent=self)
        self.console = LauncherMenus(self.sup, self.inp, self.bt, log, self.timer, system=self.system,
                                     place_path=args.state, boot_path=args.boot_mark, reporter=self.reporter,
                                     on_game_volume=self.set_game_volume)
        # The power button is watched from the first frame on (on_first_frame):
        # its scan, systemd-inhibit and python3-evdev's import are 0.15 s of a
        # cold start at boot, and nothing can show a press before then anyway.
        self.power = None
        self.power_wanted = power
        self.closed = False
        self.push()  # QML reads every view as it loads

    # ── plumbing ──
    def wrap(self, fn):
        """fn, then refresh (unless fn explicitly returned False for a no-op).
        A bug that raises on some message is logged and goes no further: the
        screen still follows everything after it."""
        def run(*a):
            self._tiles_unchanged = False
            self._dl_tick_gid = None
            changed = True
            try:
                if fn(*a) is False:
                    changed = False
            except Exception as e:  # noqa: BLE001
                self.error("handler", e)
            if changed:
                self.refresh(tiles_dirty=not self._tiles_unchanged, dl_gid=self._dl_tick_gid)
            self._tiles_unchanged = False
            self._dl_tick_gid = None
        return run

    def on_input(self, msg):
        c = self.console
        action = msg.get("action")
        no_overlay = not (c.pmenu or c.confirm or c.picker or c.power_menu
                          or c.power_ask or c.prompt or c.pin or c.itch_flow or c.current_report())
        nav_only = (msg.get("event") == "press" and no_overlay
                    and ((c.screen in ("home", "shelves", "all", "search") and action in NAV_ACTIONS)
                         or (c.screen == "settings" and action in ("up", "down"))))
        before = (c.screen, c.has_library, c.restricted) if nav_only else None
        res = c.on_input(msg)
        if nav_only and (c.screen, c.has_library, c.restricted) == before:
            self._tiles_unchanged = True
        return res

    def error(self, where, e):
        key = (where, type(e).__name__, str(e)[:200])
        if key not in self.errors_logged:  # once each: a view raising would repeat on every refresh
            self.errors_logged.add(key)
            self.log("error", where=where, error=repr(e)[:500], trace=traceback.format_exc()[-2000:])

    def timer(self, seconds, fn):
        QTimer.singleShot(int(seconds * 1000), self, self.wrap(fn))

    def attach(self, view, gate, frames):
        self.view, self.gate, self.frames = view, gate, frames
        self.refresh()

    def refresh(self, *, tiles_dirty=True, dl_gid=None):
        """Hand QML what changed, and open or close the gate."""
        if tiles_dirty and dl_gid is None:
            self._tiles_dirty = True
        if self.gate is None:
            return
        c = self.console
        look = c.look()
        if look != self.look_:
            self.look_seq += 1
            self.look_since = time.monotonic()
            self.clear_drawn = self.clear_fallback = False
        # Frozen while a game is in front, but only once a frame with
        # nothing on it is out: that's the frame a later Home raises over
        # the game, so it mustn't be a screen from before.
        # The first frame is also what maps the window.
        front = self.first_done and c.state in GAME_FRONT
        hidden = front and look == "clear"
        game_frozen = hidden and self.clear_drawn
        # A suspended view skips push(). Evict the one-use QR before freezing
        # so no hidden dialog survives a lock, a launch or a cancelled link.
        dialog = self.views.get("dialog", {})
        if ((not c.itch_flow and dialog.get("kind") == "itch")
                or (dialog.get("kind") == "report" and dialog.get("qr")
                    and (not c.manual_reports or not (c.report or {}).get("qr")))):
            self.views["dialog"] = {}
            self.dialogChanged.emit()
        # A covered launcher cannot draw its veil. Keep the game's layer
        # over Home until the black frame is out to avoid a bright flash.
        asleep = self.sleep_changed("awake" if c.state == "running" else c.sleep)
        dimmed = c.state == "running" and c.sleep == "dim"
        if self.views["gameDimmed"] and c.sleep == "off" and not asleep:
            dimmed = True
        if self.views["gameDimmed"] != dimmed:
            self.views["gameDimmed"] = dimmed
            self.gameDimmedChanged.emit()
        frozen = game_frozen or asleep
        if frozen and not self.frozen_:
            self.frozen_ = True
            self.gate.close()
            self.frozenChanged.emit()
            self.log("frozen", state=c.state, why="sleep" if asleep else "game",
                     clear_ms=round((time.monotonic() - self.look_since) * 1000, 1))
            if asleep:
                self.slept = (time.monotonic(), self.frames.count, self.frames.frozen_count)
        if game_frozen and c.state == "running" and not self.clear_fallback:
            c.raise_cleared()  # the game's window waits below ours for this
        # Frozen yet or not: pushed while the clear frame was on its way,
        # the running game's views (the library in another order) kept the
        # UI thread busy past it, 100 ms on the Pi, and the next Home had to
        # undo them before the menu. Not while the screen sleeps (or its
        # final settled veil frame is in flight): it catches up when it
        # wakes, before the gate opens.
        sleep_closing = asleep or (c.sleep != "awake" and self.sleep_done == self.sleep_seq)
        if not hidden and not sleep_closing:
            self.push(dl_gid=dl_gid)
        if look != self.look_:
            self.look_ = look
            self.lookChanged.emit()
        if not frozen and self.frozen_:
            if self.slept:
                # What the dark screen cost: frames swapped
                # since the freeze (the veil's last one can still be in
                # flight as it freezes), and drawn from anything after it
                # (none).
                since, count, hidden = self.slept
                self.log("slept", seconds=round(time.monotonic() - since, 1), frames=self.frames.count - count,
                         drawn=self.frames.frozen_count - hidden)
                self.slept = None
            self.frozen_ = False
            self.frames.restart = True
            self.gate.open()
            self.frozenChanged.emit()
        # From when the game went in front. With its window over ours and a
        # frame of ours in flight, Qt draws nothing more here until asked
        # around its hold (CLEAR_NUDGE_MS); unexposed, not even then. Held
        # below us, the game waits for the clear frame, which will come.
        if front and look == "clear" and not frozen:
            wait = FREEZE_HELD_FALLBACK_MS if c.raise_held else FREEZE_FALLBACK_MS
            if not self.freeze_timer.isActive() or self.freeze_timer.interval() != wait:
                self.freeze_timer.start(wait)
            if not c.raise_held and self.nudge_seq != self.look_seq:
                self.nudge_seq = self.look_seq
                self.nudge_timer.start()
        else:
            self.freeze_timer.stop()
            self.nudge_timer.stop()
        # Still (see render.Gate): a Resume on its way, or the game running
        # and the clear frame not out yet. The game's window is over ours,
        # or about to be, and an expose drawn under it would stall this
        # thread. Also once the starting screen is out: the game's window
        # maps below ours and takes the focus, and that expose, drawn with
        # the starting screen animating, held this thread for 40-70 ms in
        # the sim, past the "running" that clears it. Not before it's out:
        # the gate opening for it replays what it held, and an expose held
        # again then could keep it from ever being drawn. Nor before our
        # first frame, which is what maps the window: a launcher restarted
        # under a running game that heard "running" before its first expose
        # held that expose, and stayed unmapped until Home.
        starting_out = look == "launching" and self.frames is not None and self.frames.launch_seq == self.look_seq
        still = ((c.state == "paused" and c.resume_pending)
                 or (c.state == "running" and not frozen and self.first_done) or starting_out)
        if still != self.gate.still:
            self.gate.set_still(still)
        self.watch_swaps(not frozen and (front or (c.state == "paused" and c.resume_pending)))
        self.schedule_toast()
        self.schedule_launch()

    def sleep_changed(self, level):
        """Whether the window is to stay frozen for the screen's sleep: the
        console is dim or off, and the frame with the veil at its end is
        out (on_sleep_drawn). A new level numbers itself, so a frame drawn
        for the last one doesn't count."""
        if level != self.sleep_level:
            self.sleep_level = level
            self.sleep_seq += 1
            self.sleep_fade.stop()
            if level != "awake":
                self.sleep_since = time.monotonic()
                self.sleep_fade.start(SLEEP_FADE_MS[level] + 50)
        return level != "awake" and self.sleep_drawn == self.sleep_seq

    def sleep_settled(self):
        """The veil's fade is over: one more frame, which Frames reports
        once it's out (sleepDrawn), and then the window freezes. Not while
        the veil or a loop still runs (Main.qml stops every loop as the
        veil comes down): a render-thread animator frozen mid-run goes on
        drawing, and freezing mid-fade leaves the veil unfinished."""
        waiting = [n for n in (*self.LOOPS, "sleep") if n in self.anims]
        if waiting and time.monotonic() - self.sleep_since < 3.0:
            self.log("sleep_waits", anims=waiting)
            self.sleep_fade.start(100)
            return
        self.sleep_done = self.sleep_seq
        self.view.update()

    def on_sleep_drawn(self, seq):
        if seq == self.sleep_seq and self.sleep_level != "awake" and self.sleep_drawn != seq:
            self.sleep_drawn = seq
            if self.sleep_level == "off":
                self.console.dark_drawn()  # black: the output can go off
            self.refresh()

    def on_clear_drawn(self, seq):
        if seq == self.look_seq and not self.clear_drawn:
            self.clear_drawn = True
            self.refresh()

    def nudge_clear(self):
        """No clear frame yet, CLEAR_NUDGE_MS after the game went in front:
        ask for it with an update request posted to the window, which Qt
        Wayland's hold never sees."""
        c = self.console
        if (self.first_done and c.state in GAME_FRONT and c.look() == "clear" and not self.frozen_
                and not self.clear_drawn and not c.raise_held):
            self.log("clear_nudged", state=c.state, ms=round((time.monotonic() - self.look_since) * 1000, 1))
            self.gate.nudge()

    def freeze_anyway(self):
        """No clear frame came, even nudged (a window that isn't exposed
        draws none): freeze all the same, or the launcher would keep
        drawing behind the game. Not a clear frame, so no "cleared" for it:
        a game held below us waits for the supervisor's own timeout."""
        c = self.console
        if self.first_done and c.state in GAME_FRONT and c.look() == "clear" and not self.frozen_:
            self.log("freeze_without_clear_frame", state=c.state, held=c.raise_held)
            self.clear_drawn = self.clear_fallback = True
            self.refresh()

    def watch_swaps(self, on):
        """Time swaps (render.Frames' slow_swap) only while a game's window
        may cover ours with frames still to draw: while it starts or runs,
        up to the freeze, and while a Resume is on its way. The slot takes
        the GIL every frame, so not otherwise."""
        if on == self.watching:
            return
        self.watching = on
        self.frames.rendered = None  # a frame rendered before this isn't timed
        if on:
            self.view.afterRendering.connect(self.frames.rendered_now, Qt.DirectConnection)
        else:
            self.view.afterRendering.disconnect(self.frames.rendered_now)

    def _push_all_tiles(self, c, dl_gid=None):
        if dl_gid is not None and not self._tiles_dirty:
            rec = c.game_rec(dl_gid)
            if rec is not None:
                card = c.cards([(("game", dl_gid), rec)], covers_visible=False)[0]
                qtile = _qml_tile(card, self._cover_mtimes)
                key = f"game:{dl_gid}"
                self.all_.update_row(key, qtile)
                for shelf in self.shelves_:
                    shelf.update_row(key, qtile)
                self.search_tiles_.update_row(key, qtile)
                return True
        if not self._tiles_dirty:
            return False
        self.all_.set_rows([_qml_tile(r, self._cover_mtimes) for r in c.all_tiles()])
        self._tiles_dirty = False
        return False

    def _split_home(self, raw):
        browse = raw.get("browse") or {}
        rows = browse.get("rows") or []
        current = browse.get("current", 0)
        rows_meta = []
        for i, row in enumerate(rows[:MAX_SHELVES]):
            cards = [_qml_tile(card, self._cover_mtimes) for card in row.get("cards") or ()]
            self.shelves_[i].set_rows(cards)
            rows_meta.append({
                "title": row.get("title", ""),
                "index": row.get("index", 0),
                "status": row.get("status", ""),
                "listing": row.get("listing", ""),
                "count": len(cards),
            })
        for i in range(len(rows_meta), MAX_SHELVES):
            if self.shelves_[i].rows:
                self.shelves_[i].set_rows([])
        cur_card = None
        if 0 <= current < len(rows_meta):
            idx = rows_meta[current]["index"]
            srows = self.shelves_[current].rows
            if 0 <= idx < len(srows):
                cur_card = srows[idx]
        return {
            "browse": {
                "rows": rows_meta,
                "current": current,
                "first": browse.get("first", 0),
                "hint": browse.get("hint") or {},
                "cover": cur_card["_wp"] if cur_card else None,
            }
        }

    def _split_search(self, raw):
        browse = raw.get("browse") or {}
        cards = [_qml_tile(card, self._cover_mtimes) for card in browse.get("cards") or ()]
        self.search_tiles_.set_rows(cards)
        idx = browse.get("index", 0)
        cur_card = cards[idx] if 0 <= idx < len(cards) else None
        out = {k: v for k, v in browse.items() if k != "cards"}
        out["cover"] = cur_card["_wp"] if cur_card else None
        return out

    def _prepare_view(self, name, v, c):
        if name == "page" and isinstance(v, dict) and "cover" in v:
            return {**v, "cover": _qml_cover(v["cover"], c.page or "", self._cover_mtimes, jacket=True)}
        if name == "launch" and isinstance(v, dict) and "cover" in v:
            gid = (c.starting or {}).get("game") or ""
            return {**v, "cover": _qml_cover(v["cover"], gid, self._cover_mtimes)}
        if name == "allGames" and isinstance(v, dict):
            idx = v.get("focus", 0)
            wp = self.all_.rows[idx]["_wp"] if 0 <= idx < len(self.all_.rows) else None
            return {**v, "cover": wp}
        return v

    def push(self, *, dl_gid=None):
        """Each view on its own: one that raises keeps its last value, and
        the rest still update."""
        c = self.console
        dl_fast = False
        try:
            dl_fast = self._push_all_tiles(c, dl_gid=dl_gid)
        except Exception as e:  # noqa: BLE001
            self.error("all_tiles", e)
        screen = c.screen
        for name, fn in self.VIEWS.items():
            if name == "home":
                # Keep Home shelf models and metadata alive while on other screens
                # so returning to Home needs zero tile rebuilds.
                if screen not in ("home", "shelves") or c.pmenu:
                    if "home" not in self.views:
                        self.views["home"] = {}
                    continue
                if dl_fast:
                    continue
            elif name == "search":
                if screen != "search":
                    if "search" not in self.views:
                        self.views["search"] = {}
                    continue
                if dl_fast:
                    continue
            elif name == "settings":
                if screen != "settings":
                    if "settings" not in self.views:
                        self.views["settings"] = {}
                    continue
            else:
                active_screens = self.SCREEN_VIEWS.get(name)
                if active_screens is not None and screen not in active_screens and self.views.get(name) == {}:
                    continue
            try:
                raw = fn(c)
                if name == "home":
                    v = self._split_home(raw)
                elif name == "search":
                    v = self._split_search(raw)
                else:
                    v = self._prepare_view(name, raw, c)
            except Exception as e:  # noqa: BLE001
                self.error(name, e)
                continue
            if name not in self.views or self.views[name] != v:
                self.views[name] = v
                getattr(self, name + "Changed").emit()

    # ── properties and slots for QML ──
    look = Property(str, lambda self: self.look_, notify=lookChanged)
    frozen = Property(bool, lambda self: self.frozen_, notify=frozenChanged)
    allTiles = Property(QObject, lambda self: self.all_, constant=True)
    searchTiles = Property(QObject, lambda self: self.search_tiles_, constant=True)

    @Slot(int, result=QObject)
    def shelfModel(self, index):
        if 0 <= index < len(self.shelves_):
            return self.shelves_[index]
        return self.shelves_[0]

    @Slot(str, int, result=str)
    def coverSource(self, source, side):
        return self.cover_loader.resolve_source(source, side)

    @Slot(str, result="QVariantList")
    def coverLight(self, uri):
        path = _uri_to_path(uri)
        if not path:
            return []
        return self.cover_loader.get_corners(path, _file_mtime_ns(path, self._cover_mtimes))

    @staticmethod
    def _serialize_layout(layout):
        return [{"row": k.row, "col": k.col, "span": k.span, "rowspan": k.rowspan,
                 "label": k.label, "upper": k.caption(True), "action": k.action or "",
                 "icon": k.icon or "", "kind": k.kind}
                for k in osk.layout_keys(layout)]

    def _kb_layout(self):
        return self._serialize_layout(osk.LAYOUT)

    kbLayout = Property("QVariantList", _kb_layout, constant=True)

    def _name_layout(self):
        return self._serialize_layout(osk.NAMES)

    nameLayout = Property("QVariantList", _name_layout, constant=True)

    def _pass_layout(self):
        return self._serialize_layout(osk.PASSWORD)

    passLayout = Property("QVariantList", _pass_layout, constant=True)

    def _pass_symbols_layout(self):
        return self._serialize_layout(osk.PASSWORD_SYMBOLS)

    passSymbolsLayout = Property("QVariantList", _pass_symbols_layout, constant=True)

    @Slot(int)
    def setLocalHour(self, hour):
        if hour != self.console.local_hour:
            self.console.local_hour = hour
            theme = self.console.theme_view()
            if theme != self.views["theme"]:
                self.views["theme"] = theme
                self.themeChanged.emit()

    @Slot(str, bool)
    def anim(self, name, running):
        n = self.anims.get(name, 0) + (1 if running else -1)
        if n > 0:
            self.anims[name] = n
        else:
            self.anims.pop(name, None)

    # ── the supervisor ──
    def on_sup_up(self):
        self.console.on_sup_up()

    def on_sup(self, msg):
        c = self.console
        ev = msg.get("event")
        reply_to = msg.get("reply_to")
        if ev in ("library", "download") or reply_to in ("library", "game", "github_cover"):
            self._cover_mtimes.clear()
        gid = msg.get("id")
        was_dl = (ev == "download" and isinstance(gid, str)
                  and msg.get("state") == "downloading"
                  and (c.downloads.get(gid) or {}).get("state") == "downloading")
        if ev == "state":
            state = msg.get("state") or "idle"
            # Log the first frame after a state change,
            # unless nothing will be drawn.
            self.pending_paint = None if state in GAME_FRONT else state
        elif reply_to == "status" and msg.get("ok"):
            state = msg.get("state") or "idle"
            if state not in GAME_FRONT and c.state in GAME_FRONT:
                self.pending_paint = state
        if c.on_sup(msg) is False:
            return False
        if reply_to == "storage":
            self._tiles_unchanged = True
        if was_dl and (c.downloads.get(gid) or {}).get("state") == "downloading":
            self._dl_tick_gid = gid
        if reply_to == "status":
            self.refocus()

    def on_first_frame(self):
        self.first_done = True
        self.refresh()
        self.refocus()
        if self.power_wanted:
            self.power_wanted = False
            QTimer.singleShot(0, self, self.watch_power)

    def watch_power(self):
        if self.closed:
            return
        self.power = PowerButton(self.wrap(lambda: self.console.power_pressed("button")), self,
                                 names=self.console.sys.get("device", {}).get("power_button_names", POWER_BUTTONS))

    def on_system(self, msg):
        self.console.on_system(msg)
        if self.power and msg.get("event") == "system":
            self.power.set_names(self.console.sys["device"].get("power_button_names", POWER_BUTTONS))

    def refocus(self):
        """Started (or restarted) with a game in front: labwc gives a new
        window focus and puts it on top, so the supervisor hands both back
        to the game. Once, after the first frame has mapped us. Not wlrctl
        from here: the supervisor's state can have moved on by the time it
        lands (Home, a moment after our first frame), and it would put the
        game over the menu. The supervisor decides under the same lock as
        Home."""
        if self.refocused or not self.first_done or self.console.state not in GAME_FRONT:
            return
        self.refocused = True
        self.log("refocus_game", state=self.console.state)
        self.sup.send(cmd="refocus")

    # ── launching ──
    def schedule_launch(self):
        cmd = self.console.launch_cmd
        if cmd is not None and cmd is not self.launch_armed:
            self.launch_armed = cmd
            self.launch_timer.start(LAUNCH_FALLBACK_MS)

    def send_launch(self, via):
        self.launch_timer.stop()
        if self.console.launch_cmd is None:
            return
        self.console.send_launch(via)
        self.refresh()

    # ── toasts ──
    def set_game_volume(self, volume=None):
        """Update only the small layer above the game. The launcher stays frozen."""
        if volume:
            self.volume_timer.start()
        else:
            volume = {}
            self.volume_timer.stop()
        if self.views["gameVolume"] != volume:
            self.views["gameVolume"] = volume
            self.gameVolumeChanged.emit()

    def schedule_toast(self):
        c = self.console
        if self.views["gameVolume"] and (c.state != "running" or c.sleep != "awake" or c.sound_key_seq is None):
            self.set_game_volume()
        if (self.look_ not in SCREENS or c.sleep != "awake" or c.update_blocking()
                or (c.screen == "hwbench" and (c.hwbench or {}).get("state") == "running")):
            # Wait until the notification is visible before timing it.
            self.toast_timer.stop()
            self.toast_timed = None
            return
        if c.toast is None and c.toast_queue and not self.toast_gap:
            c.next_toast()
            self.push()
        if c.toast is None:
            self.toast_timer.stop()
            self.toast_timed = None
        elif not self.toast_timer.isActive() or c.toast != self.toast_timed:
            # A toast that took another's place gets its whole time.
            self.toast_timed = c.toast
            self.toast_timer.start()

    def toast_done(self):
        self.console.toast = None
        self.toast_timed = None
        self.toast_gap = True
        QTimer.singleShot(TOAST_GAP_MS, self, self.end_toast_gap)
        self.refresh()

    def end_toast_gap(self):
        self.toast_gap = False
        self.refresh()

    # ── the window ──
    def focus_changed(self, gained):
        self.console.window_focused = gained
        self.log("focus_gained" if gained else "focus_lost", state=self.console.state)

    KEYS = {Qt.Key_Up: "up", Qt.Key_Down: "down", Qt.Key_Left: "left", Qt.Key_Right: "right",
            Qt.Key_Return: "confirm", Qt.Key_Enter: "confirm", Qt.Key_Select: "confirm",
            Qt.Key_Escape: "back", Qt.Key_Back: "back", Qt.Key_Backspace: "x", Qt.Key_Delete: "delete",
            Qt.Key_PageUp: "lb", Qt.Key_PageDown: "rb", Qt.Key_F1: "home", Qt.Key_Home: "home",
            Qt.Key_F2: "y", Qt.Key_F4: "select", Qt.Key_F3: "start", Qt.Key_Menu: "start"}

    def key(self, ev):
        """A key on a real keyboard (for development, and the Mac later):
        arrows, Enter, Escape, Backspace (X), Page Up/Down (LB/RB), F1 or
        Home (Home), F2 (Y), F3 or the Menu key (Start: Options), the power
        key (the power menu). On Add a game, typing and Ctrl+V go
        into the field and Home/End move the caret. Held keys repeat only
        where a pad's would: a held Enter would choose again on the next
        screen, e.g. Remove in the confirm its first press opened."""
        c = self.console
        if c.update_blocking():
            return True
        k, mods = ev.key(), ev.modifiers()
        if k in (Qt.Key_PowerOff, Qt.Key_PowerDown):
            # A keyboard's power key: the power menu, as the Pi's button
            # opens it. power.py watches that one itself, and on the Pi its
            # press comes here too (labwc takes the button for a keyboard):
            # the console drops that echo.
            if not ev.isAutoRepeat():
                self.wrap(c.power_pressed)("key")
            return True
        # Any key wakes a dim or dark screen, and does nothing else; held,
        # its repeats don't either.
        try:
            woke = c.woken_by("keyboard", self.KEYS.get(k) or "key", ev.isAutoRepeat())
        except Exception as e:  # noqa: BLE001
            self.error("key", e)
            woke = False
        if woke:
            self.refresh()
            return True
        if c.typing():
            if k == Qt.Key_V and mods & (Qt.ControlModifier | Qt.MetaModifier):
                self.wrap(c.type_text)(QGuiApplication.clipboard().text(), True)
                return True
            if k in (Qt.Key_Home, Qt.Key_End):
                self.wrap(c.caret_home_end)(k == Qt.Key_End)
                return True
            if k not in self.KEYS and ev.text() and ev.text().isprintable():
                self.wrap(c.type_text)(ev.text())
                return True
        action = self.KEYS.get(k)
        if action and (not ev.isAutoRepeat() or action in REPEATS and not c.pin):
            def _press(a=action):
                if a in NAV_ACTIONS:
                    self._nav_press = True
                c.press(a, "keyboard")
            self.wrap(_press)()
        return True

    def close(self):
        """Stop talking to everything (tests make several backends)."""
        self.closed = True
        self.power_wanted = False
        self.set_game_volume()
        self.cover_loader.close()
        if self.power is not None:
            self.power.close()
            self.power = None
        for s in (self.sup, self.inp, self.bt, self.system, self.reporter):
            s.close()
        for t in (self.launch_timer, self.freeze_timer, self.nudge_timer, self.sleep_fade, self.toast_timer):
            t.stop()
        self.toast_timed = None
