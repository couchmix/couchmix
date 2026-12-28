"""The launcher's logic, without Qt: what's on screen, what each press does,
and what goes to the supervisor, couchmix-input and couchmix-bt.

Console handles device state, games and shared controls. LauncherMenus in
navigation.py adds the Home shelves, header navigation and Search. The Qt
backend feeds that class socket messages and button presses, then publishes
its views to QML. Tests can drive the same logic with fake sockets.

Sockets are any objects with send(**msg) -> bool and an `up` attribute.
timer(seconds, fn) runs fn later; every timer callback checks it still
applies, so nothing ever needs cancelling.

Start opens Game info from Home, Library and Search for GitHub, itch.io
and games pushed from a laptop. The profile and Settings tabs cover the
rest of the console.

Home during a game suspends it and focuses its tile on Home. A or Home
resumes the game. X asks to close it. look() says what the window shows:
"content" (the screens), "launching" (a game that's slow to start: its
name and a moving bar) or "clear" (nothing, while a game starts or is in
front). Mid-game pairing and the player picker use "overlay" over the
frozen game.

Pads pair on the pairing screen and nowhere else, as on a
Switch: while it's up couchmix-bt pairs every pad put in pairing mode, and
each shows up with its player number. It stays until the player closes it
(B, or Done). It opens by itself when no controller has been connected for
NO_PAD_GRACE_S at start or when the last pad sleeps or is forgotten.
Losing a player's controller during play pauses the game straight into
pairing. A resumes, B or Home leaves the game paused on Home.

Settings > Controllers > Change player order is a screen of its own
(order): A on each pad in turn numbers them, and couchmix-input takes the
order (set_slots), which reaches games through the supervisor's sticky
slots from their next start. A on a connected pad's row there offers Test
(padtest): its buttons, sticks and triggers live, from
couchmix-input's test_pad stream. Every press is only shown; holding B for
2 s leaves, and the triggers drive its motors.

After inactivity the display dims, then goes off (sleep, check_sleep).
A running game keeps its controls while dim and pauses before screen-off.
On the launcher the waking press does nothing else. B on the starting
screen cancels a slow launch.

Profiles: the supervisor keeps them and the active one, and
saves, playtime and the library's recent order are the active profile's.
The top bar's avatar is the active profile's; A on it opens the profile
pane (pmenu) to edit the active player or change
profiles. Adding a player opens the name and avatar form (profile). Choosing another profile with a game suspended
asks to close it first. With two or more profiles, Who's playing (whos)
comes up at boot and when the screen wakes from off. With one profile it
does only when the screen wakes with a Guest playing (ask_who).

Wi-Fi and the first-time setup are netsetup.py's, mixed in:
Settings > Network, the password keyboard (wifipass), the join screen
(wifijoin), and the setup's own steps (setupwifi, setuptv, setup4k) around the
pairing screen and the profile form.

Developer mode is devmode.py's, mixed in too: Settings >
About's Developer mode row opens its screen (devmode), About's Name,
Address and Console ID say how a computer finds the console, and a
computer asking to pair puts its prompt over every screen (the dialog
kind "devpair"). And
the time zone is timezone.py's: Settings > System > Time zone and
its region and city pickers.
"""

import functools
import json
import math
import os
import pathlib
import stat
import tempfile
import time

from . import qr
from .btaudio import BluetoothAudio
from .itch_ui import ItchScreens, destination, error_message
from . import covers
from . import library_ui as lib
from . import devmode
from . import hwbench
from . import netsetup
from . import osk
from . import profiles as prof
from . import updates
from .installation import InstallationScreens
from .parental import KEY_COMMANDS, KEY_MODES, Parental
from .report_ui import REPORT_DETAIL, Reports
from . import timezone
from .theme import THEMES
from .session_players import ONLINE_NOTE, SessionScreens

GAME_FRONT = ("launching", "running")
SCREENS = ("content", "overlay")  # the looks with something to choose on them
STATE_WAIT_S = 1.5  # show the library without a supervisor after this
# A launch shows the starting screen once it has taken LAUNCH_SHOW_S: most
# games are in front sooner (0.5-0.9 s on the Pi), a slow one takes 9 s.
# And from LAUNCH_SLOW_S, a line that some games take a while.
LAUNCH_SHOW_S = 1.0
LAUNCH_SLOW_S = 5.0
# No controller connected for this long opens the pairing screen: long
# enough that a pad reconnecting after a launcher restart or a brief drop
# doesn't flash it up.
NO_PAD_GRACE_S = 3.0
# Mid-game, a pad silent this long after couchmix-input says so (0.5 s into
# the silence) counts as gone. The game and HUD react at once, but discovery
# waits for about 5 s of silence. The 8BitDo's own stalls, up to 3.5 s,
# ride under it.
SILENT_GONE_S = 4.5
# A wireless pad that bounces straight back after a sleep or idle disconnect
# must not wake the screen or enter a disconnect/reconnect loop. Kept short so
# a player waking a pad right after the screen dims off still wakes on one press.
DISCONNECT_BOUNCE_S = 3.0
# Switching games waits this long for couchmix-input to number the
# controllers again. It takes milliseconds, plus letting go of the game's pads.
NUMBERING_S = 2.0
# Suppress routine "disconnected" toasts for pads we intentionally disconnected.
QUIET_DISCONNECT_S = 10.0
PAIR_RSSI_MIN = -85  # the pairing screen's cutoff: a pad across the street, not across the room
PAIR_RETRY_S = 5.0  # a session couchmix-bt refused or ended is asked for again this often
POWER_PAUSE_S = 3.0  # wait this long for a pause before the power menu or idle sleep
# The Pi's power button reaches the launcher twice: from its evdev node
# (power.py) and, 4-7 ms later, from labwc as a key (libinput takes the
# button for a keyboard). A press by the other way this soon after, with no
# other press between, is the same press.
POWER_ECHO_S = 0.5
ADD_TIMEOUT_S = 10.0  # no reply to "add" by then: say so
TOAST_QUEUE = 4  # toasts waiting beyond this drop the oldest
TOASTS_KEPT = 100  # toasts_said keeps the latest: the launcher runs for weeks
# Home's row: this many games, then All games (a Switch shows twelve).
HOME_MAX = 12
COLS = 6  # All games' columns (qml/AllGames.qml lays out the same)
# The top bar's monogram, shown until the profiles arrive.
PROFILE_INITIAL = "C"
WHOS_TITLE = "Who's playing?"
# What the supervisor's refusals of a profile change mean.
PROFILE_ERRORS = {"bad_name": "That name can't be used. Try another.",
                  "name_taken": "Another profile has that name.",
                  "too_many": f"There can be {prof.MAX} profiles at most.",
                  "no_such_profile": "That profile isn't there anymore.",
                  "last_profile": "The last profile can't be deleted."}
GUEST_TOAST = "Playing as Guest. Your progress won't be saved."
APPEARANCE = {"auto": "Automatic", "light": "Soft white", "dark": "Midnight"}
# Appearance is stored under the original "background" key. The pattern
# is independent, so Automatic can switch palettes without replacing it.
WALLPAPERS = {"waves": "Paper waves", "cover": "Cover light", "dots": "Fading dots", "flat": "Flat"}
DEFAULT_WALLPAPER = "waves"
DEFAULT_STRENGTH = 55
STRENGTH_STEP = 5
# The original room choices also pinned a palette. Keep that preference on upgrade.
ROOM_PALETTES = {"dawn": "light", "midday": "light", "golden-hour": "light",
                 "dusk": "dark", "late-night": "dark"}
STICK_LIGHT_COLORS = [
    ("#ff6b2c", "Orange"),
    ("#ff2e2e", "Red"),
    ("#ffaa00", "Amber"),
    ("#22e555", "Green"),
    ("#00d4ff", "Cyan"),
    ("#2e6bff", "Blue"),
    ("#9b4dff", "Purple"),
    ("#ff4da6", "Pink"),
    ("#ffffff", "White"),
]
STICK_LIGHT_COLOR_NAMES = dict(STICK_LIGHT_COLORS)
STICK_LIGHT_MODES = {
    "solid": "Solid",
    "breathe": "Breathing",
    "rainbow": "Rainbow",
    "pulse": "Pulse",
}
NOT_ANSWERING = "The console isn't answering. Try again in a moment."

REASONS = {
    "oom": "ran out of memory",
    "tasks_max": "tried to run more threads than this console allows",
    "crashed": "crashed",
    "quit_timeout": "did not quit in time and was stopped",
    "malformed": "has invalid game files",
    "repeated_failures": "keeps failing, so it was blocked",
    "format_unsupported": "is in a format this console doesn't play",
    "web_runtime_offline": "needs the web game runtime. Connect to the internet and try again",
    "web_runtime_outdated": "needs a newer Couchmix web runtime. Check for system updates",
    "web_runtime_failed": "couldn't start because the web game runtime failed to install",
    "no_space": "needs more storage space. Uninstall a game and try again",
    "runtime_unsupported": "was built for a different version of this console's software",
    "hardware_graphics": "can't run on this console's graphics hardware",
    "hardware_memory": "needs more memory than this console has for games",
    "bad_exec": "couldn't be started: the game is missing an executable",
    "bad_env": "asks for settings this console doesn't allow",
    "bad_elf": "isn't built for this console",
    "bad_tree": "has files in it that this console doesn't accept",
    "disk_full": "ran out of storage space on the console",
    "data_too_large": "ran out of room for downloaded data",
    "missing_library": "needs software this console doesn't have",
    "jail_failed": "couldn't be started: the console couldn't set up its sandbox",
    "not_installed": "isn't installed",
    "unplayable": "can't be played on this console",
    "disk_error": "couldn't be started: the console couldn't read its storage",
    "bad_id": "couldn't be started: the game has no valid id",
}
# How a game ended that needs no toast: the player chose it.
QUIET_ENDS = ("quit", "exited", "cancelled")

PAIR_TITLE = "Connect a controller"
PAIR_LINE = "Press a button on a paired controller, or hold the pairing button on a new one."
RECONNECT_LINE = ("Press Home or turn the controller off and on. "
                  "For a new controller, hold its pairing button.")
# Pads listed on the pairing screen: as many as fit at 1080p under its
# line and above its Done (qml/Pairing.qml).
PAIR_ROWS = 5
ORDER_TITLE = "Change player order"
ORDER_LINE = "Press A on each controller in the order you want them."
# Under it while a game is suspended: that game keeps the order it started
# with until it's started again (the supervisor's sticky slots).
ORDER_LATER = "The suspended game keeps its order until it's started again."
ORDER_SLEEP_NOTE = "Unused wireless controllers will sleep when you finish."
MAX_PLAYERS = 4  # couchmix-input's slots

# Settings, the power menu and the library's place, with
# couchmix-system (system/ at the repo root) behind the first two.
LOW_STORAGE = 1 << 30  # under this free: a warning in Settings, and a toast once
PLACE_SAVE_S = 0.3  # the library's place is written this long after it last moved
POWER_GIVE_UP_S = 60.0  # "Restarting..." and still here: it isn't happening
# A TV goes dark for a few seconds while it takes a new mode, and a second
# A pressed into the dark would keep a mode nobody has seen: Keep counts
# only from this long after the dialog came up (Go back always does).
KEEP_AFTER_S = 2.0
NO_SYSTEM = "The console's system service isn't running, so this isn't available right now."
# Settings: the sections at the left, the focused one's settings at the right.
SECTIONS = [("display", "Display"), ("sound", "Sound"), ("controllers", "Controllers"), ("network", "Network"),
            ("storage", "Storage"), ("accounts", "Accounts"), ("parent", "Restrictions"),
            ("system", "System"), ("updates", "Updates"), ("about", "About")]
SETTING_DETAILS = {"development": "Game development", "technical": "Technical details"}
DETAILS_PER_PAGE = 11
# Rows in view at once, where a list can run long: it scrolls past them.
PICKER_SHOWN = 7  # the TV's modes, in their picker (a TV can offer 44)
GAME_PICKERS = ("channel", "version")  # the lists over Game info
GAME_DETAILS_ONLY = {"check_update", "channel", "version",
                     "set_internet", "set_performance_mode",
                     "clear_save", "clear_shared_save", "clear_data", "report"}
GAME_DETAILS_SHARED = {"update", "itch_update", "download", "skip_prepare", "remove"}
PADS_SHOWN = 4  # the pads in Controllers, under Pair a controller and Change player order
POWER_MENU = [("Restart", "reboot"), ("Shut down", "poweroff"), ("Cancel", "cancel")]
POWER_CANCEL = 2  # the menu opens on Cancel
# A dialog's focus starts on its action, except where the action can't be
# taken back: then on Cancel, and A takes a move left first (Restart and
# Shut down too). Forget is one: the pad has to be paired again.
DESTRUCTIVE = ("update_apply", "update_rollback", "remove", "clear_save", "clear_shared_save", "clear_data", "forget",
               "delete_profile", "forget_net", "devmode_off", "install", "repair")
POWER_WORDS = {
    "suspend": ("Sleep", "Going to sleep..."),
    "reboot": ("Restart", "Restarting..."),
    "poweroff": ("Shut down", "Shutting down..."),
    "firmware_setup": ("Restart to BIOS / UEFI", "Restarting to BIOS / UEFI..."),
}
NO_BT = "Bluetooth isn't running, so pairing and forgetting don't work right now."

# Settings > Display's "Screen off after" and System's power timers,
# kept by couchmix-system in settings.json. Zero is Never.
SCREEN_OFF_CHOICES = [(300, "5 minutes"), (900, "15 minutes"), (1800, "30 minutes"), (3600, "1 hour"),
                      (0, "Never")]
SCREEN_OFF_DEFAULT = 300
AUTO_SLEEP_CHOICES = [(300, "5 minutes"), (600, "10 minutes"), (900, "15 minutes"), (1800, "30 minutes"),
                      (3600, "1 hour"), (0, "Never")]
AUTO_SLEEP_DEFAULT = 900
AUTO_POWEROFF_CHOICES = [(1800, "30 minutes"), (3600, "1 hour"), (7200, "2 hours"), (14400, "4 hours"),
                         (0, "Never")]
AUTO_POWEROFF_DEFAULT = 0
DIM_FLOOR_S = 120  # dimming comes a third of the way in, but not before this
# Longer over a game, whose player may be watching a scene or waiting for
# someone else's turn, and longest on a TV, where nothing runs flat.
GAME_DIM_S = 300
GAME_OFF_HANDHELD_S = 600
GAME_OFF_S = 3600
SLEEP_LEVELS = ("awake", "dim", "off")
# couchmix-system couldn't turn the output on (wlopm failed or hung): asked
# again after these, then every last one, and on a press at most every
# SCREEN_ON_PRESS_S, until it's on. Otherwise the TV stays dark with the
# launcher awake, and no press would ask again.
SCREEN_ON_RETRY_S = (2.0, 5.0, 10.0, 30.0)
SCREEN_ON_PRESS_S = 2.0
# The test screen (Settings > Controllers): the pad's buttons by position,
# named as its own labels say. Positions are SDL's: a is the bottom face
# button, b the right, x the left, y the top.
FACE_LABELS = {"nintendo": {"a": "B", "b": "A", "x": "Y", "y": "X"},
               "playstation": {"a": "×", "b": "○", "x": "□", "y": "△"}}
PAD_LABELS = {"nintendo": {"lb": "L", "rb": "R", "lt": "ZL", "rt": "ZR", "back": "−", "start": "+",
                           "guide": "Home", "ls": "L", "rs": "R"},
              "playstation": {"lb": "L1", "rb": "R1", "lt": "L2", "rt": "R2", "back": "Create", "start": "≡",
                              "guide": "PS", "ls": "L3", "rs": "R3"},
              "xbox": {"lb": "LB", "rb": "RB", "lt": "LT", "rt": "RT", "back": "View", "start": "≡",
                       "guide": "Home", "ls": "LS", "rs": "RS"},
              "generic": {"lb": "LB", "rb": "RB", "lt": "LT", "rt": "RT", "back": "Select", "start": "Start",
                          "guide": "Home", "ls": "LS", "rs": "RS"}}
TEST_TITLE = "Test controller"
# Holding B this long leaves the test screen; a tap only shows. B by its
# label: a Nintendo pad's bottom button, else the right one
# (SDL's positions, as pad_state names them).
TEST_HOLD_S = 2.0
BACK_POSITION = {"nintendo": "a"}


def safe(text, limit=400):
    """Text that's fine to draw: no control characters or lone surrogates
    (a manifest name can carry either), and not absurdly long."""
    text = str(text)[:limit]
    if text.isprintable():
        return text
    return "".join(ch if ch.isprintable() else " " if ch.isspace() else "" for ch in text)


def battery_text(b):
    """couchmix-bt says a percentage, couchmix-input a level ("80%", "low")."""
    if number(b) is not None:
        return f"{int(b)}%"
    return safe(b, 20) if isinstance(b, str) else ""


@functools.lru_cache(maxsize=64)
def repo_qr(repo):
    return qr.encode("https://github.com/" + repo)


# What comes off the sockets is checked here, where it comes in, so the rest
# can trust its types: a list that's a number, an id that's a dict or a NaN
# would otherwise raise in a view, and every refresh after it would too.

def string(v):
    """v if it's a non-empty string, else None."""
    return v if isinstance(v, str) and v else None


def number(v):
    """v if it's a finite number (not a bool), else None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return v if v == v and abs(v) != float("inf") else None


def slot_of(v):
    """A player slot: a small non-negative int, else None."""
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 64 else None


def dicts(v):
    """The dicts in v, if v is a list."""
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def clean_download(d, gid):
    """A download event, or a record's download, with every field the views
    read of the type they expect."""
    err = d.get("error")
    return {**d, "id": gid, "state": string(d.get("state")), "got": number(d.get("got")),
            "total": number(d.get("total")), "rate": number(d.get("rate")),
            "checked": number(d.get("checked")), "to_check": number(d.get("to_check")),
            "updating": bool(d.get("updating")),
            "error": err if isinstance(err, dict) else None}


@functools.lru_cache(maxsize=512)
def _path_uri(path):
    return pathlib.Path(path).as_uri()


def cover_view(key, path=None):
    """Use the supervisor's installed or cached local artwork when available."""
    path = string(path)
    if path and os.path.isabs(path) and os.path.isfile(path):
        return {"image": _path_uri(path), "title": "#ffffff", "bg": "#161820"}
    return covers.cover(key)


class NoSocket:
    """A service that isn't there: a Console made without couchmix-system."""
    up = False

    def send(self, **msg):
        return False


def format_hz(hz):
    return f"{hz:.2f}".rstrip("0").rstrip(".")


def mode_of(v):
    """A display mode from couchmix-system, checked: {id, name, width, height, hz},
    the name as Settings says it ("1920 × 1080 at 60 Hz"), or None."""
    if not isinstance(v, dict) or not string(v.get("id")):
        return None
    w, h, hz = pixels(v.get("width")), pixels(v.get("height")), number(v.get("hz"))
    name = f"{w} × {h}" if w and h else safe(v.get("label") or v["id"], 80)
    if w and h and hz:
        name += " at " + format_hz(hz) + " Hz"
    return {"id": safe(v["id"], 40), "name": safe(name, 80), "width": w, "height": h, "hz": hz}


def pixels(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 < v < 100000 else None


def fmt_uptime(s):
    s = number(s)
    if s is None:
        return None
    d, h, m = int(s // 86400), int(s % 86400 // 3600), int(s % 3600 // 60)
    if d:
        return f"{lib.plural(d, 'day')}, {lib.plural(h, 'hour')}"
    if h:
        return f"{lib.plural(h, 'hour')}, {lib.plural(m, 'minute')}"
    return lib.plural(m, "minute")


def focus_of(focus):
    """A kept focus as a tile's key, or None: a focus on a tile that's gone
    (Controllers, Settings) is dropped."""
    ok = (isinstance(focus, list) and 1 <= len(focus) <= 2 and all(isinstance(k, str) for k in focus)
          and focus[0] in ("game", "repo", "search", "devmode", "all"))
    return tuple(focus) if ok else None


def read_place(path):
    """What launcher-state.json keeps: home's place and display preferences,
    {"focus": (...) or None, "index": n, "background": an appearance choice,
    "wallpaper": a pattern, "wallpaper_strength": its intensity in percent,
    "profile": the profile that place is, "places": {profile: {"focus",
    "index"}} for the others}, or None."""
    try:
        with open(path) as f:
            p = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(p, dict):
        return None
    background = string(p.get("background"))
    background = ROOM_PALETTES.get(background, background)
    wallpaper = string(p.get("wallpaper"))
    strength = p.get("wallpaper_strength")
    if type(strength) is not int or not STRENGTH_STEP <= strength <= 100 or strength % STRENGTH_STEP:
        strength = DEFAULT_STRENGTH
    places = p.get("places") if isinstance(p.get("places"), dict) else {}
    return {**{key: p[key] for key in ("update_notice", "rollback_notice") if isinstance(p.get(key), str)},
            "focus": focus_of(p.get("focus")), "index": slot_of(p.get("index")) or 0,
            "background": background if background in APPEARANCE else "auto",
            "wallpaper": wallpaper if wallpaper in WALLPAPERS else DEFAULT_WALLPAPER,
            "wallpaper_strength": strength,
            "profile": string(p.get("profile")),
            "places": {k: {"focus": focus_of(v.get("focus")), "index": slot_of(v.get("index")) or 0}
                       for k, v in places.items() if string(k) and isinstance(v, dict)}}


def write_place(path, place):
    """Atomically (a temporary file renamed over it), but not fsynced: an
    fsync on the GUI thread can wait seconds behind a download's writeback
    on the SD card. A kill or crash keeps what was written, and a restart
    from the menu syncs as the system goes down; a power cut may lose the
    last move, which is harmless."""
    tmp = path + ".tmp"
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    places = {k: {"focus": list(v["focus"]) if v["focus"] else None, "index": v["index"]}
              for k, v in (place.get("places") or {}).items()}
    try:
        with open(tmp, "w") as f:
            json.dump({**{key: place[key] for key in ("update_notice", "rollback_notice") if place.get(key)},
                       "focus": list(place["focus"]) if place["focus"] else None, "index": place["index"],
                       "background": place.get("background", "auto"),
                       "wallpaper": place.get("wallpaper", DEFAULT_WALLPAPER),
                       "wallpaper_strength": place.get("wallpaper_strength", DEFAULT_STRENGTH),
                       "profile": place.get("profile"),
                       "places": places}, f)
        os.replace(tmp, path)
    except OSError:
        # A full disk: the last place stays, and no half-written copy is left.
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def runtime_dir():
    """Where the runtime sockets and --boot-mark live when nothing says:
    XDG_RUNTIME_DIR if set, else /run/user/<uid> if owned by us, else a
    0o700 per-uid directory in the temp directory."""
    rt = os.environ.get("XDG_RUNTIME_DIR")
    if rt:
        return rt
    uid = os.getuid()
    run_user = f"/run/user/{uid}"
    try:
        st = os.lstat(run_user)
    except OSError:
        st = None
    if st is not None and stat.S_ISDIR(st.st_mode) and st.st_uid == uid and (st.st_mode & 0o022) == 0:
        return run_user
    fallback = os.path.join(tempfile.gettempdir(), f"couchmix-{uid}")
    try:
        os.mkdir(fallback, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(fallback)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid:
        raise RuntimeError(f"unsafe runtime directory: {fallback}")
    if (st.st_mode & 0o777) != 0o700:
        os.chmod(fallback, 0o700)
    return fallback


def write_boot_mark(path, text):
    """Write --boot-mark without following symlinks or touching anything
    that isn't our own regular file."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        st = None
    if st is not None and (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()):
        raise OSError(f"unsafe boot mark path: {path}")
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | os.O_TRUNC
    fd = os.open(path, flags, 0o600)
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or fst.st_uid != os.getuid():
            raise OSError(f"unsafe boot mark file: {path}")
        os.fchmod(fd, 0o600)
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)


class Console(BluetoothAudio, Reports, ItchScreens, Parental, updates.Updates, netsetup.NetSetup, devmode.DevModeScreen,
              hwbench.HardwareBenchScreen, timezone.TimeZoneScreens, InstallationScreens, SessionScreens):
    NO_SYSTEM = NO_SYSTEM
    NO_BT = NO_BT
    safe_text = staticmethod(safe)

    def __init__(self, sup, inp, bt, log, timer, clock=time.monotonic, system=None, place_path=None,
                 boot_path=None, wall_clock=time.time, reporter=None, on_game_volume=None):
        self.sup, self.inp, self.bt = sup, inp, bt
        self.log = log
        self.timer = timer
        self.clock = clock
        self.wall_clock = wall_clock
        self.started = clock()
        # The supervisor.
        self.init_sessions()
        self.state = "idle"
        self.state_known = False  # nothing on screen until it says what's in front
        self.system_update = {}
        self.update_notified = self.rollback_notified = None
        self.game = None  # the library game in front, if any
        self.has_library = None  # None until the library first answers
        self.games = []  # records, recently played first
        self.downloads = {}  # id -> the latest download event
        self.storage = None
        self.blocked = set()  # games refused for repeated failures
        # command -> [id, ...] in the order sent, for replies that don't name
        # the game: the supervisor answers one connection's commands in order.
        self.pending = {}
        # Launching: the window clears first (see backend.py), then "launch".
        self.launch_cmd = None
        self.launch_waiting = False  # sent; until the state changes or it fails
        # What's starting, from the press until its first frame (or until
        # it doesn't start): {"game"}, and since when.
        self.starting = None
        self.starting_since = None
        # The supervisor holds the game's window below ours from its first
        # frame until we say "cleared" (hold_raise): asked when a launch
        # begins, and True once it agreed.
        self.raise_held = False
        self.resume_pending = False  # Resume chosen: clear until the game is in front
        self.switch = None  # ("game", id) to play once the suspended game has quit
        self.switch_key = None  # pad key that confirmed the switch, for slot promotion
        self.closing = False  # Close game sent: the suspended game is on its way out
        # couchmix-input.
        self.pads = []
        self.pads_seen = False  # the first list after a (re)connect isn't news
        self.docked_sent = None  # last docked bool sent to couchmix-input
        self.window_focused = None
        self.pads_at = None  # time of couchmix-input's latest pad list
        self.pads_state = "idle"  # and the state it numbers them for
        self.last_pad = None  # the key of the pad pressed last
        self.press_key = None  # the pad whose press is being handled, None for the keyboard
        # No controller connected: when the pairing screen is due (None
        # while there is one), and whether that should still open it. It's
        # armed when the last pad goes (or the first list is empty), and
        # spent when the screen opens; a player who closes the screen with
        # no pad (from the keyboard) isn't asked again until a pad comes
        # and goes.
        self.no_pad_at = None
        self.no_pad_armed = False
        self.counted = set()  # the keys of the pads that counted as connected at the last look
        self.silent_since = {}  # key -> when couchmix-input first said the pad is silent
        self.game_pad_lost = False  # the last pad dropped while a game was in front or paused
        self.pad_pause_sent = False
        self.lost_pad = None  # the supervisor's pad_lost pause, including on launcher restart
        # couchmix-bt.
        self.bt_pads = []
        self.sleep_disconnected = {}  # key.lower() -> monotonic time of sleep/idle disconnect
        self.no_auto_disconnect = set()  # keys that bounced back: skip auto-disconnect until pressed
        self.quiet_disconnects = {}  # key.lower() -> monotonic time of intentional disconnect
        self.manual_pad_disconnects = 0  # in-flight manual Disconnect requests, for error toasts
        self.init_bt_audio()
        self.bt_adapter_present = None
        self.prompt = None
        # The pairing screen: where B goes, and the pads pairing on it
        # ({address: {"name", "state", "reason", "n"}}).
        self.pair_return = "home"
        self.pair_pads = {}
        self.pair_seen = 0
        self.pair_error = None
        # Our session with couchmix-bt, while one runs: {"n", "id"}. The
        # replies to pair_start come in order, so each is matched to the
        # start it answers (pair_starts) and one for a session cancelled
        # meanwhile is ignored.
        self.pair_session = None
        self.pair_n = 0
        self.pair_starts = []
        self.pair_retry_at = None  # refused or ended: asked for again from then
        self.pair_stale = False  # waiting for a session we didn't start (a last launcher's) to end
        # Screens.
        self.screen = "home"
        self.row_key = None  # home's selected tile, kept across re-sorts
        self.row_idx = 0
        self.bar = None  # the focused header tab (navigation.TABS), or None: the page has it
        self.browsing_tabs = False
        self.all_from_storage = False  # return to Settings > Storage after Manage games
        self.all_key = None  # All games' focused tile
        self.all_idx = 0
        self.all_row = 0  # All games' first row in view
        self.page = None  # Game info's game
        self.page_rec = None
        self.page_identity = None  # expected GitHub identity for a catalog selection
        self.page_request = 0
        self.catalog_generation = 0
        self.page_support = None  # never merged into a game record or the library
        self.support_open = False
        self.support_checked = None
        self.support_timer = False
        self.page_sel = None  # the focused action, stable when its label changes
        self.page_idx = 0
        self.page_details = False
        self.detail_page = 0
        self.page_from = "home"  # where B on Game info goes
        self.background = "auto"
        self.wallpaper = DEFAULT_WALLPAPER
        self.wallpaper_strength = DEFAULT_STRENGTH
        self.local_hour = time.localtime().tm_hour
        self.confirm = None  # {"cmd", "id", "name"} while asking
        # The dialog on screen (dialog_key) and its focused button, "yes"
        # (the action, at the left) or "no" (Cancel, at the right).
        self.dlg = None
        self.dlg_focus = "yes"
        self.order = None  # Change player order: {"pressed": [key], "before": [key]} while it's up
        # The test screen: {"key", "state": couchmix-input's pad_state} while it's up.
        self.test = None
        # A list over Settings while it's up: {"kind", "idx", "first"}, kind
        # "modes" (the TV's), "screen_off" (Screen off after) or "pad" (a
        # pad's Test and Forget, with its "address" and "key"),
        # "channel_default" (Updates' Pre-releases). Over Game info, with
        # the game's "id": "channel" (its release channel) or "version"
        # (a release to install).
        self.picker = None
        # The library's default release channel, "stable" or "prerelease":
        # a game follows it unless its page chose for itself.
        self.default_channel = "stable"
        # Toasts: one on screen at a time, the rest wait their turn.
        self.toast = None
        self.toast_queue = []
        self.pad_toasts = set()  # connection notices superseded by the live reconnect panel
        self.toasts_said = []  # the latest toasts (TOASTS_KEPT), for tests
        self.quiet = set()  # toasts drawn quietly: news, but nothing to act on
        # couchmix-system: Settings, the power menu.
        self.system = system or NoSocket()
        self.sys = {}  # its latest state: display, sound, power, battery
        self.seen_displays = None  # {(name, display)} from the last system event, to notice hotplugs
        self.sound_key_seq = None  # last seen hardware volume-key sequence number
        self.volume_toast = {}  # text and level from the last hardware press, even while queued
        self.on_game_volume = on_game_volume
        self.sys_info = None  # its answer to "info": versions and facts
        # Settings: the focused section; whether its rows have the focus
        # (pane), and which (what it does, else its place); a long list's
        # first row in view (the TV's modes, the pads).
        self.select_section("display")
        self.trial_until = None  # a display mode on trial goes back by itself then
        self.trial_id = None
        self.trial_answered = None  # answered here: hidden until the service agrees
        self.trial_seq = 0
        self.trial_since = None  # when this trial's dialog came up
        self.power_menu = False
        self.power_sel = POWER_CANCEL
        self.power_ask = None  # "reboot" or "poweroff" while its confirm is up
        self.power_ask_key = None  # the pad that opened the confirm: it goes if the pad does
        self.power_ask_n = 0  # one more for each confirm, so each opens on Cancel
        self.powering = None  # the action under way, from the press until the console goes down
        self.power_seen = False  # couchmix-system has said it's under way
        self.power_n = 0
        # The power button over a game: the menu waits for the pause it
        # asked for, until then (a launch's, until the game runs).
        self.power_wait_until = None
        self.power_last = None  # (when, via) of the last power press, for its echo
        self.low_storage = False  # said, until there's room again
        self.low_battery = False  # said, until charged or above hysteresis threshold
        self.resume_seq = None  # last seen suspend-resume sequence from couchmix-system
        self.idle_power_sent = False  # idle suspend/poweroff already sent for this idle period
        self.idle_inhibited_was = False  # whether couchmix-system held an active idle inhibit
        # Home's place and display preferences, kept in launcher-state.json
        # across restarts.
        self.place_path = place_path
        self.place_saved = None
        self.place_due = False
        self.place_pending = None  # restored, until the library is in
        # Count from the last input or the start of this stretch of play
        # or launcher use. Only an idle pause carries the clock over to Home.
        self.sleep = "awake"
        self.active_at = clock()
        self.idle_since = None
        self.idle_pause_at = None  # Home requested before screen-off, waiting for paused
        self.left_running = False  # the game is paused, but not by its player
        self.docked = False  # drove a TV, and hasn't left the dock's power since
        self.sleep_timer = None
        self.wake_hold = False
        self.dark_sent = False  # the output's been asked to go off
        self.screen_on_asked = None  # when the output was last asked to go on
        self.screen_on_tries = 0  # ... and how often since it last said on
        self.screen_on_retry = None  # when the next ask is due
        # B on the starting screen: the quit is on its way, and the screens
        # are back (look), with nothing to press until the launch is gone.
        self.cancelling = False
        # Profiles, as the supervisor says: [{id, name,
        # avatar}], the active one's id, and whether it has said yet.
        self.profiles = []
        self.profile = None
        self.has_profiles = None
        self.pmenu = None  # the Profile grid focus
        self.pform = None  # Add profile (profiles.Form), the "profile" screen
        self.whos = None  # Who's playing: {"idx", "why"}, up or due once the pairing screen closes
        self.profile_sent = None  # a set_profile of ours on its way: the id
        self.profile_deleting = None  # a delete_profile on its way: (name, was active)
        # Who's playing comes up once a boot: a file in the runtime directory
        # (a tmpfs, empty at every boot) says it has, so a launcher that
        # restarts doesn't ask again. Without one, once a Console.
        self.boot_path = boot_path
        self.boot_checked = False
        self.places = {}  # profile -> home's place, for the profiles not in use
        self.init_itch()
        self.init_reports(reporter or NoSocket())
        self.init_parental()
        self.init_installation()
        self.init_netsetup()
        self.init_devmode()
        self.init_hwbench()
        self.init_tz()
        self.restore_place()
        timer(STATE_WAIT_S, self.state_timeout)

    # ── small helpers ──
    def say(self, text, quiet=False):
        text = safe(text, 300)
        self.toasts_said.append(text)
        del self.toasts_said[:-TOASTS_KEPT]
        self.log("toast", text=text, **({"quiet": True} if quiet else {}))
        if quiet:
            self.quiet.add(text)
        else:
            self.quiet.discard(text)
        if text == self.toast or text in self.toast_queue:
            return
        self.toast_queue.append(text)
        del self.toast_queue[:-TOAST_QUEUE]

    def next_toast(self):
        """The Qt side shows a toast for a few seconds, then calls this for
        the next one (None when there's none)."""
        self.toast = self.toast_queue.pop(0) if self.toast_queue else None
        self.quiet &= set(self.toast_queue) | {self.toast}
        self.pad_toasts &= set(self.toast_queue) | {self.toast}
        return self.toast

    def set_screen(self, name):
        if name != self.screen:
            if name in ("home", "settings", "whos"):
                self.all_from_storage = False
            self.picker = None
            self.cancel_itch()
            self.itch_notice = ""
            if self.screen == "session_players":
                self.leave_players()
            if self.screen in ("game", "session_players") and name not in ("game", "session_players"):
                self.page_identity = None
                self.clear_support()
        if self.screen == "devmode" and name != "devmode":
            self.devmode_left()
        if name != self.screen:
            if self.screen == "wifipass":
                self.clear_wifipass_peek()
            if "wifipass" in (name, self.screen):
                # The password keyboard: couchmix-input logs presses unnamed
                # while it's up, as on_input does.
                self.inp.send(cmd="quiet", on=name == "wifipass")
            self.browsing_tabs = False
            self.screen = name
            self.sync_audio_scan()
            focus = self.row_index() if name == "home" else self.all_index() if name == "all" else None
            self.log("screen", screen=name, id=self.page if name == "game" else None, focus=focus)
            if name == "home":
                self.check_hwbench()

    def look(self):
        if not self.state_known or self.state == "running":
            return "clear"
        if self.cancelling:
            # Back where it was at once: the cancelled game is held below
            # us and never raised.
            return "content"
        starting = "launching" if self.starting_shown() else "clear"
        if self.state == "launching":
            return starting
        if self.state == "paused":
            if (self.lost_pad is not None and not self.resume_pending
                    or self.session_grid and self.session_grid.mode == "overlay"):
                return "overlay"
            # Home, with the game suspended (and while a switch closes it,
            # until the launch).
            return "clear" if self.resume_pending or self.session_state.get("waiting_for_pads") else "content"
        if self.launch_cmd or self.launch_waiting:
            return starting
        return "content"

    def starting_shown(self):
        """The starting screen is up once a launch has taken LAUNCH_SHOW_S,
        until the game's first frame: the game's window maps below ours,
        and the supervisor raises it once we say the window is clear
        (hold_raise). The frame we draw last is what a later Home raises
        for a frame or two, so it has to be clear, and drawn while we're
        on top: a covered window's frames stall Qt for 100 ms each.

        Without the hold (not answered yet, or refused), the supervisor
        raises the game with its first frame: then the screen goes at
        "loaded", the runner having loaded the game, for a head start on
        that frame. It's a race, and on the Pi it was lost often."""
        s = self.starting
        return (s is not None and (self.raise_held or not s.get("loaded"))
                and self.clock() - self.starting_since >= LAUNCH_SHOW_S)

    def at_screens(self):
        """The screens are up: nothing running, or a game suspended."""
        return self.state in ("idle", "paused")

    def paused_key(self):
        """The suspended game's tile key, ("game", id)."""
        if self.state != "paused":
            return None
        if string(self.game):
            return ("game", self.game)
        return None

    def quitting(self):
        """The suspended game is closing (Close game, or Yes to closing it
        for another): it saves and exits, which can take up to the
        supervisor's --quit-grace. Until it's gone there's nothing to
        choose, and nothing resumes it: the supervisor refuses that too."""
        return bool(self.switch or self.closing)

    def state_timeout(self):
        if not self.state_known:
            self.state_known = True
            self.log("state_unknown", waited_ms=int(STATE_WAIT_S * 1000))
            self.check_no_pad()
            self.check_sleep()
            self.check_setup()

    def game_rec(self, gid):
        if self.page_rec and self.page_rec.get("id") == gid:
            return self.page_rec
        return next((g for g in self.games if g.get("id") == gid), None)

    def name_of(self, gid):
        rec = self.game_rec(gid)
        if rec:
            return lib.display_name(rec)
        return "The game"

    def known(self, gid):
        return bool(string(gid) and self.game_rec(gid))

    def other_game(self, gid):
        """The name of the game that's in the way (the one
        downloading)."""
        return self.name_of(gid) if self.known(gid) else "Another game"

    def title_of(self, msg):
        gid = msg.get("game") or msg.get("id")
        if self.known(gid):
            return self.name_of(gid)
        return "The game"

    def numbered(self):
        """The pads that have a player number, by number."""
        return sorted((p for p in self.pads if slot_of(p.get("slot")) is not None), key=lambda p: p["slot"])

    # ── presses ──
    def press(self, action, source, key=None):
        """An action from a pad (couchmix-input, which says which pad as
        key) or the keyboard."""
        self.press_key = key
        self.power_last = None  # a power press after this is a press of its own, not an echo
        if self.powering or self.update_blocking():
            return  # restarting or shutting down: nothing to choose now
        if action == "back" and self.look() == "launching":
            return self.cancel_launch(source)
        if action == "x" and self.look() == "launching" and self.starting and self.starting.get("prepare_shaders"):
            return self.skip_launch_prepare(source)
        if self.cancelling:
            return  # the cancelled game is on its way out
        if self.pin or self.review:
            if action != "home":
                return self.press_parent(action)
            self.close_parent()
        if action == "home" and self.screen == "padtest" and self.at_screens():
            return  # shown on the test screen, not acted on: only B leaves it
        if action == "home" and self.setup and self.at_screens():
            self.log("home_press", source=source, state=self.state, setup=self.setup["step"])
            return  # the first-time setup ends on home, by its own steps
        if action == "home":  # from the keyboard or the power button
            self.cancel_itch()
            self.log("home_press", source=source, state=self.state)
            if self.state in GAME_FRONT or self.look() == "overlay" or self.session_state.get("waiting_for_pads"):
                self.sup.send(cmd="home")
            elif self.state == "paused" and not self.quitting():
                # Not while it closes (Close game, or a switch): that quit
                # is already on its way, and Home must not race a resume
                # against it. Otherwise resume, and drop any dialog (resume
                # does), so it can't come back stale once the game ends.
                self.resume(source)
            elif self.state == "idle":
                self.go_home(source)
            return
        # The game owns every other input while it is in front, and there's
        # nothing to choose while one starts.
        if self.state in GAME_FRONT or self.look() not in SCREENS:
            return
        if self.prompt or self.devpair_shown():
            return self.press_dialog(action)
        if self.quitting():
            return  # nor while the suspended game closes
        if self.power_menu:
            return self.press_power_menu(action)
        if self.dialog_key():
            return self.press_dialog(action)
        if self.browsing_tabs:
            return self.press_bar(action)
        if self.picker:
            return self.press_picker(action)
        if self.pmenu:
            return self.press_pmenu(action)
        if self.screen == "settings":
            return self.press_settings(action)
        handler = {"audiopair": self.press_audiopair, "pairing": self.press_pairing, "order": self.press_order,
                   "game": self.press_game, "all": self.press_all, "session_players": self.press_session,
                   "padtest": self.press_padtest, "whos": self.press_whos,
                   "profile": self.press_pform, "wifipass": self.press_wifipass,
                   "wifijoin": self.press_wifijoin, "setupwifi": self.press_setupwifi,
                   "install": self.press_install, "setuptv": self.press_setuptv, "setup4k": self.press_setup4k,
                   "devmode": self.press_devmode, "hwbench": self.press_hwbench}.get(self.screen, self.press_home)
        handler(action)

    # ── dialogs ──
    def dialog_key(self):
        """What's asking, in the order dialog_view draws them: (kind, which),
        or None. A new question (a new dict, a new confirm, a new trial) is a
        new key, and its focus starts afresh."""
        if self.prompt:
            return ("prompt", self.prompt)
        if self.devpair_shown():
            return ("devpair", self.devpair_key())
        if self.power_ask:
            return ("power", self.power_ask_n)
        if self.trial_shown():
            return ("keep", self.trial_seq)
        if self.confirm and self.at_screens():
            return ("confirm", self.confirm)
        if self.itch_flow and self.at_screens():
            return ("itch", self.itch_flow)
        if self.support_open and self.at_screens():
            return ("support", self.page)
        report = self.current_report()
        if report:
            return ("report", report)
        return None

    def dialog_focus(self):
        """The focused button, "yes" (the action, at the left) or "no"
        (Cancel, at the right): on the action when a dialog opens, unless
        the action can't be taken back (DESTRUCTIVE, Restart and Shut
        down, and closing a Guest's game)."""
        key = self.dialog_key()
        if key is None:
            self.dlg = None
            return None
        old = self.dlg
        same = old is not None and old[0] == key[0] and (
            old[1] is key[1] if isinstance(key[1], dict) else old[1] == key[1])
        if not same:
            self.dlg = key
            cmd = key[1].get("cmd") if key[0] == "confirm" else None
            risky = (key[0] in ("power", "devpair") or cmd in DESTRUCTIVE
                     or cmd in ("close", "switch", "profile_switch") and all(self.guests_playing()))
            if key[0] == "itch":
                risky = key[1]["state"] not in ("checkout", "recovery")
            self.dlg_focus = "no" if risky else "yes"
            if key[0] == "devpair":
                self.devpair_since = self.clock()  # no A taken for a moment (devmode.py)
        if key[0] == "report":
            buttons = self.report_buttons(key[1])
            if not buttons:
                self.dlg_focus = None  # Preparing a report. Ignore presses until there's a result.
            elif not same or self.dlg_focus not in (k for k, _ in buttons):
                self.dlg_focus = buttons[-1][0]  # Dismiss, or Done. Y is always the send shortcut.
        return self.dlg_focus

    def press_dialog(self, action):
        """Left and right move the focus, A presses the focused button, B
        cancels: on every dialog."""
        focus = self.dialog_focus()
        key = self.dlg
        if focus is None:
            return
        if key[0] == "report":
            return self.press_report(key[1], action)
        if key[0] == "itch":
            if action in ("left", "right") and self.itch_flow.get("button"):
                self.dlg_focus = "yes" if action == "left" else "no"
            elif action == "back":
                self.answer_itch(False)
            elif action == "confirm" and self.itch_flow["state"] != "waiting":
                self.answer_itch(focus == "yes")
            return
        if key[0] == "support":
            if action in ("confirm", "back"):
                self.support_open = False
            return
        if action in ("left", "right"):
            new = "yes" if action == "left" else "no"
            if new != focus:
                self.dlg_focus = new
                self.log("focus_moved", screen="dialog", **{"from": focus, "to": new})
        elif action in ("confirm", "back"):
            self.answer_dialog(key, action == "confirm" and focus == "yes", action)

    def answer_dialog(self, key, yes, why):
        kind, which = key
        if kind == "prompt":
            self.log("prompt_answer", id=which.get("id"), accept=yes)
            self.bt.send(cmd="answer", id=which.get("id"), accept=yes)
            self.prompt = None
        elif kind == "devpair":
            self.answer_devpair(which, yes, why)
        elif kind == "power":
            what = self.power_ask
            if yes:
                self.power_ask = None
                self.log("power_press", action=what, state=self.state, game=self.game)
                def proceed(**grant):
                    if self.send_system("power", action=what, **grant):
                        self.start_powering(what)

                if what == "firmware_setup":
                    self.authorize("power", what, "Restart into firmware setup", proceed)
                else:
                    proceed()
            else:
                self.log("power_cancel", action=what, why=why)
                self.power_ask = None
        elif kind == "keep":
            if yes and self.clock() < self.trial_since + KEEP_AFTER_S:
                self.log("mode_keep_too_soon", mode=self.trial_id)
                return
            self.log("mode_answer", mode=self.trial_id, keep=yes)
            self.trial_answered, self.trial_id, self.trial_until = self.trial_id, None, None
            self.trial_seq += 1
            self.send_system("keep_mode" if yes else "revert_mode")
        else:
            self.answer_confirm(which, yes)

    def answer_confirm(self, c, yes):
        cmd = c["cmd"]
        if not yes:
            self.log("confirm_cancel", cmd=cmd, id=c["id"])
            self.confirm = None
            return
        if cmd in ("switch", "profile_switch"):
            return self.start_switch()
        if cmd == "close":
            self.confirm = None
            return self.close_suspended(c.get("source", "tile"))
        if cmd == "forget_net":
            return self.forget_net_answered(c)
        if cmd in ("install", "repair"):
            return self.start_install(c)
        if cmd == "devmode_off":
            return self.devmode_off_answered()
        self.confirm = None
        if cmd in ("update_apply", "update_rollback"):
            def proceed(**grant):
                if c["id"] != self.update_target(cmd):
                    self.expired_authorization(grant, "The update changed. Check the version and try again.")
                elif not self.sup.send(cmd=cmd, version=c["id"], **grant):
                    self.expired_authorization(grant, NOT_ANSWERING)

            available = self.system_update.get("available") or {}
            if cmd == "update_rollback" or available.get("channel", self.system_update.get("channel")) == "beta":
                title = "Roll back system software" if cmd == "update_rollback" else "Install a beta system update"
                self.authorize(cmd, c["id"], title, proceed)
            else:
                proceed()
            return
        if cmd == "delete_profile":
            self.log("delete_profile_press", id=c["id"])
            if self.sup.send(cmd="delete_profile", id=c["id"]):
                self.profile_deleting = (c["name"], c["id"] == self.profile)
            else:
                self.say(NOT_ANSWERING)
            return
        if cmd == "forget":
            self.log("forget_press", address=c["id"])
            if not self.bt.send(cmd="forget", address=c["id"]):
                self.say(NO_BT)
            elif self.audio_job and self.audio_job["address"] == c["id"]:
                # The manager cancels Connect before it reports forgotten.
                self.audio_job = None
            return
        self.log(cmd + "_press", id=c["id"])  # remove_press (Delete), clear_save_press
        if not self.send_game_cmd(cmd, c["id"]):
            self.say(NOT_ANSWERING)

    def on_input(self, msg):
        """A message from couchmix-input. Returns False when the event is a no-op."""
        ev = msg.get("event")
        if ev == "release":
            return False
        if ev == "game_activity":
            return self.game_activity("gamepad")
        if ev == "pads":
            self.pads_at = number(msg.get("t"))
            self.pads_state = msg.get("state", "idle")
            self.pads_changed(msg.get("pads"))
            if self.switch and self.state == self.pads_state == "idle":
                self.switched()
        elif ev == "pad_idle":
            key = string(msg.get("key"))
            if not key or self.sleep == "off" or key.lower() in self.no_auto_disconnect:
                return False
            now = self.clock()
            quiet = {k for k, t in self.quiet_disconnects.items() if now - t < QUIET_DISCONNECT_S}
            active = [p for p in self.connected() if p["key"].lower() not in quiet]
            if len(active) <= 1:
                return False  # keep the last connected pad awake until screen-off
            bt_pad = self.bt_pad_by_key(key)
            if bt_pad and self.bt.up:
                self.disconnect_bt_pad(bt_pad["address"], why="idle", key=key)
            return False
        elif ev == "pad_state":
            return self.on_pad_state(msg)
        elif ev == "press":
            action, slot = msg.get("action"), msg.get("slot")
            if self.update_blocking():
                return
            if self.pin:
                if msg.get("repeat"):
                    return
            elif self.screen == "wifipass" and self.wifi:
                # Not logged: the presses in order spell the password. Only
                # counted, for wifipass_close.
                self.wifi["presses"] = self.wifi.get("presses", 0) + 1
            else:
                self.log("pad_button", action=action, slot=slot, repeat=msg.get("repeat"),
                         focused=self.window_focused)
            if string(msg.get("key")):
                self.last_pad = msg["key"]
                self.no_auto_disconnect.discard(msg["key"].lower())
            if self.woken_by(f"pad{slot}", action, msg.get("repeat") is True):
                return
            if action == "home" and self.screen == "padtest" and self.at_screens():
                return  # couchmix-input held it back from the supervisor too
            if action == "home":
                self.close_parent()
                # couchmix-input has already paused or resumed the game.
                self.log("home_press", source=f"pad{slot}", state=self.state, sent=msg.get("sent"))
                # Only for the pause on screen: couchmix-input can see "paused"
                # a moment longer than we do, and a second Home in that moment
                # sends a resume the supervisor refuses. Taken as pending, it
                # would hide the next pause's home screen. Nor while the game
                # closes: the supervisor refuses that resume too.
                if (msg.get("sent") == "resume" and self.state == "paused" and not self.quitting()
                        and not self.resume_locked and self.look() != "overlay"):
                    self.resume_pending = True
                    self.sync_audio_scan()
                    # Back to the game: a dialog (a switch question, or
                    # Delete on another game) is moot and must not reappear
                    # stale when it ends.
                    self.confirm = None
                    self.support_open = False
                    self.clear_report()
                    self.cancel_itch()
                elif self.state == "paused" and self.resume_locked and not self.quitting():
                    self.resume(f"pad{slot}")  # show why Home couldn't resume
                elif not msg.get("sent") and self.state == "idle":
                    self.go_home(f"pad{slot}")
            elif action:
                key = string(msg.get("key"))
                if self.session_grid and key is None:
                    key = next((k for k, s in self.session_grid.slots.items() if s == slot_of(slot)), None)
                    if key is None:
                        return
                self.press(action, f"pad{slot}", key)
        elif msg.get("reply_to") == "set_slots" and not msg.get("ok"):
            self.log("order_refused", error=msg.get("error"))
        elif msg.get("reply_to") == "test_pad" and not msg.get("ok") and self.screen == "padtest":
            self.log("test_refused", error=msg.get("error"))
            self.close_padtest("refused")
        else:
            return False

    def on_input_up(self):
        """couchmix-input (re)connected: it forgets a test and a sleep with
        the last connection."""
        if self.screen == "padtest" and self.test:
            self.inp.send(cmd="test_pad", key=self.test["key"])
        if self.sleep != "awake" and self.state != "running":
            self.inp.send(cmd="screen", asleep=True)
        if self.screen == "wifipass" or self.pin:
            self.inp.send(cmd="quiet", on=True)
        self.sync_docked(force=True)
        if self.state == "running":
            self.check_sleep()

    def on_input_down(self):
        self.pads = []
        self.pads_at = None
        self.docked_sent = None
        self.refresh_players()
        self.pads_seen = False
        self.no_pad_at = None  # not known: no pad is gone
        self.counted = set()
        self.silent_since = {}
        if self.state == "running":
            self.check_sleep()

    def connected(self):
        """The pads that count as connected, for the pairing screen: every
        one couchmix-input lists, a silent one too, except mid-game once it
        has been silent about 5 s (SILENT_GONE_S after couchmix-input said
        so). In the library a silent pad counts: on the Pi the 8BitDo's
        reports stalled for up to 3.5 s at a time while it sat connected
        with nothing scanning, and the screen came up over it; one that's
        really gone the kernel drops within its link supervision timeout,
        which couchmix-bt sets to 5 s. Mid-game the reconnect panel comes
        up with the pause and says the pad isn't responding. Only discovery
        waits for that timeout or a confirmed removal."""
        if self.state not in ("launching", "running", "paused"):
            return self.pads
        now = self.clock()
        return [p for p in self.pads
                if not (p.get("silent") and now - self.silent_since.get(p["key"], now) >= SILENT_GONE_S)]

    def apply_pad_loss(self, lost):
        """The pause and the pad list arrive on different sockets. Don't
        offer Resume for a stale pad, or discard a faster reconnect."""
        when = number(lost.get("t_seen"))
        if when is not None and self.pads_at is not None and self.pads_at >= when:
            return
        key = string(lost.get("key"))
        if not any(p["key"] == key and not p.get("silent") for p in self.pads):
            return
        if lost.get("why") == "silent":
            self.pads_changed([dict(p, silent=True) if p["key"] == key else p for p in self.pads], notify=False)
        else:
            self.pads_changed([p for p in self.pads if p["key"] != key], notify=False)

    def pads_changed(self, pads, *, notify=True):
        """Toasts for pads coming and going (the first list after a
        (re)connect isn't news), the pairing screen when the last one goes,
        and a power confirm whose pad went."""
        before = {p.get("key"): p for p in self.pads}
        first, self.pads_seen = not self.pads_seen, True
        self.pads = [p for p in dicts(pads) if string(p.get("key"))]
        self.refresh_players()
        now = self.clock()
        self.sleep_disconnected = {k: t for k, t in self.sleep_disconnected.items()
                                   if now - t < DISCONNECT_BOUNCE_S}
        self.quiet_disconnects = {k: t for k, t in self.quiet_disconnects.items()
                                  if now - t < QUIET_DISCONNECT_S}
        for p in self.pads:
            if not p.get("silent"):
                self.silent_since.pop(p["key"], None)
            elif p["key"] not in self.silent_since:
                self.silent_since[p["key"]] = now
                self.timer(SILENT_GONE_S + 0.06, self.silence_due)
        if self.power_ask and self.power_ask_key and self.power_ask_key not in {p["key"] for p in self.pads}:
            # Its pad went: turning a pad off is holding Home, and the
            # presses on the way could be what answered it.
            self.log("power_ask_dropped", action=self.power_ask, key=self.power_ask_key)
            self.power_ask = self.power_ask_key = None
        self.note_no_pad()
        if self.lost_pad is not None:
            self.sync_pairing()
        self.maybe_install_pairing()
        if self.screen == "order":
            self.order_changed()
        if self.screen == "padtest" and self.test and self.test["key"] not in {p["key"] for p in self.pads}:
            self.close_padtest("gone")
        if first:
            return
        cur = {p.get("key"): p for p in self.pads}
        added = [key for key in cur if key not in before]
        wake_added = []
        for key in added:
            kl = key.lower()
            self.quiet_disconnects.pop(kl, None)
            if kl in self.sleep_disconnected:
                self.sleep_disconnected.pop(kl, None)
                self.no_auto_disconnect.add(kl)
                self.log("pad_disconnect_bounced", key=key, sleep=self.sleep)
            elif cur[key].get("builtin") is not True:
                wake_added.append(key)
        if wake_added:
            # A sleeping pad comes back with a press that doesn't reach us as
            # one: it wakes the screen too.
            self.woken_by("pad_connected", None, False)
        if not notify or self.lost_pad is not None:
            return
        for key in added:
            if self.sleep != "off" and key in wake_added:
                self.pad_notice(cur[key], "connected")
        for key, p in before.items():
            if key not in cur:
                quiet = self.quiet_disconnects.pop(key.lower(), None) is not None
                if self.sleep == "off" or quiet or p.get("builtin") is True:
                    continue
                self.pad_notice(p, "disconnected")

    def pad_notice(self, pad, change):
        text = f"{self.pad_name(pad)} {change}."
        self.say(text)
        self.pad_toasts.add(text)
        self.pad_toasts.intersection_update([self.toast, *self.toast_queue])

    @staticmethod
    def pad_name(p):
        name = safe(p.get("name") or "A controller", 60)
        slot = p.get("slot")
        return f"{name} (player {slot + 1})" if slot_of(slot) is not None else name

    # ── home: the row ──
    def game_items(self):
        """The library records, in recent-play order."""
        items = [(("game", g["id"]), g) for g in self.games]
        paused = self.paused_key()
        if paused:
            items.sort(key=lambda item: item[0] != paused)
        return items

    def empty_library(self):
        """Nothing to play yet: no installed games."""
        return self.has_library and not self.games

    def row_items(self):
        """Home's row: the suspended game first, then up to HOME_MAX games
        in all, then All games. With nothing to play yet, how to get a
        game on: Add a game, and developer mode."""
        if self.empty_library():
            if self.restricted:
                return []
            return [(("search",), None), (("repo",), None), (("devmode",), None)]
        games = self.game_items()
        recent = [(key, game) for key, game in games if game.get("last_played") or key == self.paused_key()]
        return (recent or games)[:HOME_MAX] + [(("all",), None)]

    def all_items(self):
        return self.game_items() + ([(("repo",), None)] if self.has_library and not self.restricted else [])

    @staticmethod
    def find(items, key, idx):
        """The index of key in items, or, when it's gone (removed, or not
        loaded yet), the same position, kept in range."""
        for i, (k, _) in enumerate(items):
            if k == key:
                return i
        return max(0, min(idx, len(items) - 1))

    def row_index(self, items=None):
        idx = self.find(self.row_items() if items is None else items, self.row_key, self.row_idx)
        if self.place_pending is None:
            self.row_idx = idx
        return idx

    def all_index(self, items=None):
        self.all_idx = self.find(self.all_items() if items is None else items, self.all_key, self.all_idx)
        return self.all_idx

    def go_home(self, source):
        """Home with nothing suspended: back to home from wherever, the row
        focused. Not over the system's own questions (a BlueZ prompt, the
        power menu, a display mode on trial), which want an answer."""
        if (self.powering or self.look() not in SCREENS or self.prompt or self.power_menu or self.power_ask
                or self.trial_shown() or self.devpair_shown() or self.setup or self.screen == "install"
                or (self.screen == "hwbench" and self.hwbench and self.hwbench["state"] == "running")):
            return
        self.log("go_home", source=source, screen=self.screen)
        self.to_home()

    def to_home(self):
        """Home, as it is when a game is suspended or Home is pressed: every
        other screen and menu closed (what was typed into Add a game is
        kept), the row focused."""
        self.close_screens()
        self.whos = None
        self.set_screen("home")

    def close_screens(self):
        """Every screen and menu closed, for home or Who's playing."""
        self.close_parent()
        self.clear_report()
        self.confirm = None
        self.picker = None
        self.pmenu = None
        if self.screen == "pairing":
            self.pair_return = "home"
            self.close_pairing("home")
        elif self.screen == "order":
            self.close_order("home")
        elif self.screen == "padtest":
            self.close_padtest("home")
        elif self.screen == "profile":
            self.log("profile_form_close", why="home")
        elif self.screen in ("wifipass", "wifijoin", "setupwifi", "setuptv", "setup4k"):
            if self.screen == "wifipass":
                self.clear_wifipass_peek()
            elif self.screen == "wifijoin":
                self.join_screen_closed()
            self.wifi = None
        elif self.screen == "hwbench":
            self.hwbench = None
        self.pform = None
        self.page = self.page_rec = None
        self.bar = None
        self.browsing_tabs = False

    def press_home(self, action):
        items = self.row_items()
        if not items:
            return
        i = self.row_index(items)
        j = i
        if action == "left":
            j = max(0, i - 1)
        elif action == "right":
            j = min(len(items) - 1, i + 1)
        elif action == "confirm" and items:
            self.choose(items[i][0])
        elif action == "start" and items and items[i][0][0] == "game":
            self.open_game(items[i][0][1])
        elif action == "x" and items and self.can_close(items[i][0]):
            self.ask_close("home")
        if j != i:
            self.row_key, self.row_idx = items[j][0], j
            self.place_pending = None
            self.log("focus_moved", screen="home", **{"from": i, "to": j})

    def focus_tab(self, tab):
        """Move controller focus into the header without changing the page."""
        self.bar = tab
        self.browsing_tabs = True

    def press_bar(self, action):
        """Back, down and A on the Library, controllers, avatar and gear tabs.
        navigation.LauncherMenus moves along the header and owns the rest."""
        if action == "back":
            self.to_home()
        elif action == "down":
            # Return to the visible pane, even if a different tab is focused.
            self.bar = ("avatar" if self.pmenu else
                        "controllers" if self.screen == "settings" and self.section() == "controllers"
                        and self.bar == "controllers" else
                        {"all": "library", "settings": "gear"}.get(self.screen))
            self.browsing_tabs = False
            if self.bar == "controllers" and self.screen == "settings" and self.section() == "controllers":
                acts = self.setting_acts()
                if acts:
                    self.pane = True
                    if self.pane_key not in acts:
                        self.pane_key = acts[0]
        elif action == "confirm":
            self.log(self.bar + "_press")
            if self.bar == "avatar":
                if not self.current():
                    return
                self.set_screen("home")
                if not self.pmenu:
                    self.open_pmenu()
            else:
                self.pmenu = None
                if self.bar == "controllers":
                    if self.screen != "settings" or self.section() != "controllers":
                        self.open_settings("controllers")
                    acts = self.setting_acts()
                    if acts:
                        self.pane = True
                        if self.pane_key not in acts:
                            self.pane_key = acts[0]
                elif self.bar == "gear" and self.screen != "settings":
                    self.open_settings()
                elif self.bar == "library" and self.screen != "all":
                    self.open_all()
            self.browsing_tabs = False

    def choose(self, key):
        """A on a tile, on home or All games."""
        kind = key[0]
        if kind == "all":
            return self.open_all()
        if kind in ("search", "repo"):
            return self.start_search(repo=kind == "repo")
        if kind == "devmode":
            return self.open_devmode(back_to="home")
        if key == self.paused_key() and not self.resume_locked:
            return self.resume("tile")
        gid = key[1]
        rec = self.game_rec(gid) or {}
        dl = self.downloads.get(gid)
        state = lib.state_of(rec, dl)
        self.log("tile_press", id=gid, state=state, blocked=gid in self.blocked)
        if state == "installed" and gid not in self.blocked:
            if self.paused_key():
                return self.ask_switch(key, self.name_of(gid))
            return self.start_play(gid)
        self.open_game(gid)

    def resume(self, source):
        if self.resume_locked:
            self.to_home()
            self.say("Lift restrictions to resume, or choose a game to start again." if self.restricted else
                     "Close this game and start it again to apply its current settings.")
            return
        self.log("resume_press", source=source)
        # A dialog (a switch question, or Delete on another game) is moot
        # once we go back to the game, and would reappear stale when it ends.
        self.confirm = None
        self.support_open = False
        self.clear_report()
        self.cancel_itch()
        # Clear at once: the game is in front again before the next frame.
        self.resume_pending = True
        self.sync_pairing()
        extra = {}
        if self.press_key:
            pad = self.pad_by_key(self.press_key)
            slot0 = next((p for p in self.pads if slot_of(p.get("slot")) == 0 and not p.get("silent")), None)
            # Undocked, Player 1 can move between the built-in pad and
            # another one. couchmix-input decides if this resume does that.
            if pad and pad.get("slot") != 0 and (
                    not slot0 or (pad.get("slot") is None and not self.is_docked()
                                  and True in (pad.get("builtin"), slot0.get("builtin")))):
                extra["lead_key"] = pad["key"]
        if not self.sup.send(cmd="resume", t=self.clock(), **extra):
            self.resume_pending = False
            self.sync_pairing()
            self.say(NOT_ANSWERING)

    def can_close(self, key):
        """Whether X on this tile (or Game info) offers to close the suspended game."""
        return key == self.paused_key() and not self.resume_locked and not self.quitting()

    def ask_close(self, source="tile"):
        """Ask before closing the suspended game."""
        if not self.paused_key() or self.quitting():
            return
        self.confirm = {"cmd": "close", "id": self.game, "name": self.paused_title(), "source": source}
        self.log("confirm_open", cmd="close", id=self.game, source=source)

    def close_suspended(self, source):
        """Close game: Quit, which saves, and the supervisor stops it by
        force if it doesn't go in time. Until it's gone its tile says
        Closing, and nothing resumes it."""
        self.log("close_press", source=source, game=self.game)
        if self.sup.send(cmd="quit", t=self.clock()):
            self.closing = True
        else:
            self.say(NOT_ANSWERING)

    def suspended(self):
        """Prepare Home with the paused game's tile focused, including
        when the player will see a game overlay first."""
        self.to_home()
        self.row_key = self.paused_key()
        self.row_idx = 0
        self.place_pending = None

    def start_switch(self):
        """Yes to closing the suspended game for another: Quit (it saves),
        and play the other once it's gone (game_gone)."""
        c, self.confirm = self.confirm, None
        self.log("switch_press", quit=self.game, play=list(c["play"]))
        self.switch = c["play"]
        self.switch_key = self.press_key
        if not self.sup.send(cmd="quit", t=self.clock()):
            self.switch = self.switch_key = None
            self.say(NOT_ANSWERING)

    def game_gone(self):
        """The suspended game is gone. The next one waits for couchmix-input's
        list for idle: until then we have the last game's numbers, and the
        supervisor would refuse them."""
        if self.switch[0] == "profile" or self.pads_state == "idle":
            self.switched()
        else:
            switch = self.switch
            self.timer(NUMBERING_S, lambda: self.switch is switch and self.switched())

    def switched(self):
        """Play the game chosen, as its A would, or switch to the profile."""
        kind, key = self.switch
        lead_key = self.switch_key
        self.switch = self.switch_key = None
        if kind == "profile":
            self.send_profile(key)
        elif kind == "once":
            if len(key) == 3:
                self.choose_players(key[0], key[1], lead_key=key[2])
            else:
                self.choose_players(*key)
        elif kind == "game":
            if self.game_rec(key):
                self.start_play(key, lead_key=lead_key)

    def ask_switch(self, play, name):
        """Play another game while one is suspended: the supervisor runs one
        at a time, so ask to close the suspended one first."""
        self.confirm = {"cmd": "switch", "id": play[1], "name": name, "play": play,
                        "paused": self.paused_title()}
        self.log("confirm_open", cmd="switch", id=play[1])

    def download(self, gid, tag=None):
        if gid.startswith("itch:"):
            return
        self.log("download_press", id=gid, state=(self.game_rec(gid) or {}).get("state"), tag=tag)
        if self.send_game_cmd("download", gid, **({"tag": tag} if tag else {})):
            self.downloads.pop(gid, None)  # the last attempt's result is stale now
        else:
            self.say(NOT_ANSWERING)

    def check_update(self, gid):
        self.log("check_update_press", id=gid)
        if not self.send_game_cmd("check_update", gid):
            self.say(NOT_ANSWERING)

    def update_game(self, gid, tag=None):
        if gid.startswith("itch:"):
            return
        self.log("update_press", id=gid, tag=tag)
        if self.send_game_cmd("update", gid, **({"tag": tag} if tag else {})):
            self.downloads.pop(gid, None)
        else:
            self.say(NOT_ANSWERING)

    # ── release channels and versions ──
    def set_channel(self, gid, channel):
        """The game's own channel, or None to follow the console's."""
        self.log("channel_press", id=gid, channel=channel)
        if not self.send_game_cmd("set_channel", gid, channel=channel):
            self.say(NOT_ANSWERING)

    def set_default_channel(self, channel):
        self.log("default_channel_press", channel=channel)
        if not self.sup.send(cmd="set_default_channel", channel=channel):
            self.say(NOT_ANSWERING)

    def choose_version(self, gid, tag):
        """Install the release tagged tag: the game's first install, or in
        place of the installed one (newer or older)."""
        rec = self.page_rec if self.page == gid and self.page_rec else (self.game_rec(gid) or {})
        if tag == lib.installed_tag(rec):
            return
        if lib.state_of(rec, self.downloads.get(gid)) == "installed":
            self.update_game(gid, tag)
        else:
            self.download(gid, tag)

    def on_default_channel(self, msg):
        if not msg.get("ok"):
            self.say(safe(lib.command_error(msg), 200))
            self.log("command_refused", cmd="set_default_channel", error=msg.get("error"),
                     detail=msg.get("detail"))
            return
        if msg.get("default_channel") in lib.CHANNELS:
            self.default_channel = msg["default_channel"]
        self.refresh_library()

    # ── All games ──
    def open_all(self):
        """All games, from the header or its tile on home: the whole library, focus on the
        first game."""
        items = self.all_items()
        self.all_key, self.all_idx, self.all_row = (items[0][0] if items else None), 0, 0
        self.set_screen("all")

    def close_all(self):
        if self.all_from_storage:
            self.all_from_storage = False
            self.bar = "gear"
            self.set_screen("settings")
            self.section_shown()
            return
        if self.bar == "library":
            return self.focus_tab("library")
        self.row_key = ("all",)
        self.place_pending = None
        self.set_screen("home")

    def press_all(self, action):
        items = self.all_items()
        if not items:
            if action == "up":
                self.focus_tab("library")
            elif action == "back":
                self.close_all()
            return
        i = self.all_index(items)
        if action == "x" and self.can_close(items[i][0]):
            return self.ask_close("all")
        n = len(items)
        j = i
        if action == "left":
            j = max(0, i - 1)
        elif action == "right":
            j = min(n - 1, i + 1)
        elif action == "up":
            if i < COLS:
                return self.focus_tab("library")
            j = i - COLS
        elif action == "down":
            j = min(n - 1, i + COLS) if i // COLS < (n - 1) // COLS else i
        elif action == "back":
            return self.close_all()
        elif action == "confirm":
            return self.choose(items[i][0])
        elif action == "start" and items[i][0][0] == "game":
            return self.open_game(items[i][0][1])
        if j != i:
            self.all_key, self.all_idx = items[j][0], j
            self.log("focus_moved", screen="all", **{"from": i, "to": j})

    def all_first_row(self):
        """All games' first row in view: two rows show, and it scrolls a
        row at a time to keep the focused tile in them."""
        r = self.all_index() // COLS
        if r < self.all_row:
            self.all_row = r
        elif r > self.all_row + 1:
            self.all_row = r - 1
        return self.all_row

    def refresh_library(self):
        """Ask for everything the library screens show."""
        self.sup.send(cmd="library")
        if self.has_library:
            self.refresh_details()

    def refresh_details(self):
        self.sup.send(cmd="storage")
        if self.page and not self.itch_flow:
            self.send_game_cmd("game", self.page)
        if (not self.itch_flow and self.sleep == "awake"
                and (self.itch_notice or self.screen == "settings" and self.section() == "accounts")):
            self.ask_itch_account()

    def send_game_cmd(self, cmd, gid, **args):
        if cmd == "game":
            # A reply can arrive after leaving and reopening the very same game.
            self.page_request += 1
            args["request_id"] = self.page_request
        if gid.startswith("itch:") and cmd == "check_update":
            args["request_id"] = self.page_request
        if gid == self.page and self.page_identity and cmd in ("game", "check_update", "download", "update"):
            args["catalog_identity"] = self.page_identity
        if not self.sup.send(cmd=cmd, id=gid, **args):
            return False
        if cmd == "game":
            # Only the latest page can accept a reply. Denials omit the ID
            # of the hidden game, so remember which request they apply to.
            self.pending[cmd] = [gid]
        else:
            self.pending.setdefault(cmd, []).append(gid)
        return True

    def replied(self, cmd, gid=None):
        q = self.pending.get(cmd)
        if gid:
            if q and gid in q:
                q.remove(gid)
            return gid
        return q.pop(0) if q else None

    # ── Game info ──
    def open_game(self, gid, *, catalog_identity=None):
        self.cancel_itch()
        self.clear_support()
        rec = self.game_rec(gid) or {"id": gid}
        self.page_from = self.screen
        if self.screen == "all":
            self.all_key = ("game", gid)
        elif self.screen == "home":
            self.row_key = ("game", gid)
            self.place_pending = None
        self.page, self.page_rec = gid, dict(rec)
        self.page_identity = catalog_identity
        self.page_sel, self.page_idx = None, 0
        self.page_details = False
        self.detail_page = 0
        self.set_screen("game")
        if not self.send_game_cmd("game", gid):
            self.say(NOT_ANSWERING)
        self.log("game_open", id=gid, state=rec.get("state"))

    def close_game(self):
        if self.picker and self.picker.get("kind") in GAME_PICKERS:
            self.picker = None
        self.confirm = self.page = self.page_rec = None
        self.set_screen(self.page_from)

    def clear_support(self):
        self.page_support = None
        self.support_open = False
        self.support_checked = None
        if self.page_sel == "support":
            self.page_sel, self.page_idx = None, 0

    def set_support(self, value):
        destination = lib.support_destination(value)
        if (self.restricted or not destination or not self.page.startswith("github:")
                or self.paused_key() == ("game", self.page)):
            self.clear_support()
            return
        if not self.page_support or destination["url"] != self.page_support["url"]:
            self.support_open = False
            self.page_support = destination
        else:
            self.page_support["expires_at"] = destination["expires_at"]
        self.check_support()

    def check_support(self):
        """Timers use elapsed time. Also check UTC on activation and wake
        in case the wall clock jumped or the console was suspended."""
        if not self.page_support:
            return
        now = self.wall_clock()
        expires = self.page_support["expires_at"]
        if (not self.sup.up or now >= expires or
                self.support_checked is not None and now < self.support_checked):
            self.clear_support()
            return
        self.support_checked = now
        # The hidden launcher is frozen. Wake and return from a game both
        # recheck the deadline before showing the page again.
        if not self.support_timer and self.sleep == "awake" and self.state not in GAME_FRONT:
            self.support_timer = True
            self.timer(max(0.001, min(1, expires - now)), self.support_tick)

    def support_tick(self):
        self.support_timer = False
        self.check_support()

    def can_allow(self, gid, rec):
        return bool(self.unlocked and isinstance(gid, str) and gid.startswith(("github:", "itch:"))
                    and rec.get("state") == "installed" and not rec.get("approved"))

    def game_actions(self):
        rec = self.page_rec or {}
        allow = [("Allow for everyone", "allow")] if self.can_allow(self.page, rec) else []
        content = [("Content information", "content")] if "content_notes" in rec else []
        report = [("Report a problem", "report")] if self.manual_reports else []
        if ("game", self.page) == self.paused_key() and not self.resume_locked:
            players = [("Players", "players")] if self.session_state and len(self.profiles) >= 2 else []
            return [("Resume", "resume"), ("Close game", "close")] + players + allow + content + report
        acts = lib.actions(rec, self.downloads.get(self.page), support=bool(self.page_support))
        if not self.itch_pilot and self.page and self.page.startswith("itch:"):
            acts = [act for act in acts if not act[1].startswith("itch_") and act[1] != "check_update"]
        if self.restricted:
            acts = [act for act in acts if act[1] == "play"]
        elif self.controls and rec.get("shared_dev"):
            # Manage the shared rule in System > Game development even during an unlock.
            acts = [act for act in acts if act[1] != "set_internet"]
        if self.page in self.blocked:
            acts = [("Play anyway", "play") if cmd == "play" else (label, cmd) for label, cmd in acts]
        # Keep Uninstall at the end of Overview, and Report a problem after it in Details.
        remove = [a for a in acts if a[1] == "remove"]
        acts = [a for a in acts if a[1] != "remove"]
        return acts + allow + content + remove + report

    def page_actions(self):
        """Only the visible actions can receive focus or be activated."""
        if self.quitting() and self.paused_key() == ("game", self.page):
            return []
        acts = self.game_actions()
        if self.page_details:
            # Keep Install, Update, Uninstall and Skip shader preparation
            # alongside the release and storage controls in Details.
            return [a for a in acts if a[1] in GAME_DETAILS_ONLY or a[1] in GAME_DETAILS_SHARED]
        main = [a for a in acts if a[1] not in GAME_DETAILS_ONLY]
        # Keep the top pair in place as optional actions arrive.
        main.insert(1, ("Details", "details"))
        return main

    def page_index(self, acts=None):
        """The focused button. When it goes away (Clear save data, once
        cleared), focus stays where it was — except Report a problem, whose
        disappearance falls back safely instead of landing on Uninstall."""
        commands = [a[1] for a in (self.page_actions() if acts is None else acts)]
        if self.page_sel in commands:
            self.page_idx = commands.index(self.page_sel)
        elif self.page_sel == "report":
            self.page_idx = 0
            self.page_sel = commands[0] if commands else None
        else:
            self.page_idx = max(0, min(self.page_idx, len(commands) - 1))
        return self.page_idx

    def press_game(self, action):
        """The overview has two columns. Details has one scrolling list."""
        if action == "back":
            if self.page_details:
                self.page_details = False
                self.page_sel, self.page_idx = "details", 0
                self.detail_page = 0
                return
            return self.close_game()
        if action == "x" and self.can_close(("game", self.page)):
            return self.ask_close("game_info")
        if action in ("lb", "rb"):
            # Only the layout knows how many lines or facts fit on screen.
            self.detail_page += 1 if action == "rb" else -1
            return
        acts = self.page_actions()
        if not acts:
            return
        i = self.page_index(acts)
        if action in ("up", "down", "left", "right"):
            if action in ("left", "right"):
                j = i + (1 if action == "right" else -1)
                if self.page_details or j // 2 != i // 2:
                    return
            else:
                step = 1 if self.page_details or len(acts) <= 2 else 2
                j = i + (step if action == "down" else -step)
                if j == len(acts) and i < len(acts) - 1:
                    j -= 1  # The last row has only a left button.
            if 0 <= j < len(acts):
                self.page_sel, self.page_idx = acts[j][1], j
                self.log("focus_moved", screen="game", **{"from": i, "to": j})
        elif action == "confirm":
            self.page_sel = acts[i][1]
            self.game_action(acts[i][1])

    def game_action(self, cmd):
        gid = self.page
        if cmd == "details":
            self.page_details = True
            self.page_sel, self.page_idx = None, 0
            self.detail_page = 0
        elif cmd.startswith("itch_"):
            self.start_itch(cmd[5:])
        elif cmd == "content":
            self.open_review("info", game=self.page_rec)
        elif cmd == "support":
            self.check_support()
            if self.page_support:
                if "qr" not in self.page_support:
                    self.page_support["qr"] = qr.encode(self.page_support["url"])
                self.support_open = True
        elif cmd == "players":
            self.open_players()
        elif cmd == "resume":
            self.resume("game_info")
        elif cmd == "close":
            self.ask_close("game_info")
        elif cmd == "allow":
            self.open_review("allow", game=self.page_rec)
        elif cmd == "report":
            self.send_report("manual", game=gid)
        elif cmd == "play" and self.paused_key():
            self.ask_switch(("game", gid), self.name_of(gid))
        elif cmd == "play":
            self.start_play(gid)
        elif cmd == "download":
            self.download(gid)
        elif cmd == "skip_prepare":
            self.log("prepare_skip", source="game_page", game=gid)
            if not self.sup.send(cmd="skip_prepare", id=gid):
                self.say(NOT_ANSWERING)
        elif cmd == "check_update":
            self.check_update(gid)
        elif cmd == "update":
            self.update_game(gid)
        elif cmd in ("channel", "version"):
            self.open_picker(cmd, id=gid)
        elif cmd == "set_internet":
            if not self.send_game_cmd(cmd, gid, enabled=not self.page_rec["internet"]):
                self.say(NOT_ANSWERING)
        elif cmd == "set_performance_mode":
            if not self.send_game_cmd(cmd, gid, enabled=not self.page_rec.get("performance_mode")):
                self.say(NOT_ANSWERING)
        elif cmd in lib.CONFIRM:
            self.ask_confirm(cmd, gid)

    def ask_confirm(self, cmd, gid):
        """Confirm destructive actions on this game."""
        self.confirm = {"cmd": cmd, "id": gid, "name": self.name_of(gid)}
        if cmd == "remove":
            self.confirm["rec"] = dict(self.game_rec(gid) or {})
            if self.page != gid:
                self.send_game_cmd("game", gid)
        self.log("confirm_open", cmd=cmd, id=gid)

    def start_play(self, gid, *, lead_key=None):
        self.log("play_press", id=gid, anyway=gid in self.blocked)
        if gid in self.blocked:
            self.blocked.discard(gid)
            self.sup.send(cmd="reset_failures", game=gid)
        self.choose_players({"cmd": "launch", "game": gid}, self.game_rec(gid) or {}, lead_key=lead_key)

    def play(self, cmd):
        """Clear the window, then launch: backend.py sends it once a clear
        frame is out (send_launch), so a later Home raises an empty window
        over the game, not a stale library."""
        if not self.sup.up:
            self.say(NOT_ANSWERING)
            return
        self.launch_cmd = cmd
        self.begin_launch({"game": cmd.get("game") or cmd.get("id")})
        self.log("play", **{k: v for k, v in cmd.items() if k not in ("cmd", "token", "players", "spare_keys")})
        self.check_sleep()

    def begin_launch(self, what):
        """What the starting screen names. Its clock starts with the
        launch's first state."""
        if self.starting is None:
            self.starting_since = self.clock()
            # Wake a refresh then: the starting screen comes up, and later
            # says it's taking a while. A little after: Qt's timers can
            # fire up to 5% early.
            self.timer(LAUNCH_SHOW_S + 0.06, lambda: None)
            self.timer(LAUNCH_SLOW_S + 0.06, lambda: None)
        self.starting = {**(self.starting or {}), **{k: v for k, v in what.items() if v is not None}}

    def raise_cleared(self):
        """The window is clear, and frozen on it (backend.py), with the
        game's first frame out: the supervisor may raise the game now."""
        if self.raise_held and self.state == "running":
            self.raise_held = False
            self.log("cleared_sent", state=self.state)
            self.sup.send(cmd="cleared")

    def send_launch(self, via="frame"):
        cmd, self.launch_cmd = self.launch_cmd, None
        if not cmd:
            return
        self.log("launch_sent", via=via)
        if self.sup.send(**cmd):
            self.launch_waiting = True  # clear until the state changes or it fails
        else:
            self.say(NOT_ANSWERING)

    def cancel_launch(self, source):
        """B on the starting screen: the supervisor stops the
        launch as Close game would (its quit: SIGTERM, then a kill), which
        doesn't count toward the failure block, and the screens are back
        where they were at once. Nothing on them takes a press until the
        cancelled game has gone (cancelling)."""
        s = self.starting or {}
        self.log("launch_cancel", source=source, game=s.get("game"), state=self.state,
                 waited_s=round(self.clock() - self.starting_since, 2) if self.starting_since else None)
        if self.launch_cmd:  # not sent yet: nothing to stop
            if self.session_grid:
                self.set_screen(self.session_grid.back)
            elif self.launch_cmd.get("token"):
                self.sup.send(cmd="parental_end", token=self.launch_cmd["token"])
            self.launch_cmd = None
            self.starting = None
            self.check_sleep()
            return
        if self.sup.send(cmd="quit", t=self.clock()):
            self.cancelling = True
        else:
            self.say(NOT_ANSWERING)

    def skip_launch_prepare(self, source):
        """X on the starting screen during launch-time shader preparation."""
        s = self.starting or {}
        gid = s.get("game")
        self.log("prepare_skip", source=source, game=gid)
        sent = self.sup.send(cmd="skip_prepare", id=gid) if gid else self.sup.send(cmd="skip_prepare")
        if not sent:
            self.say(NOT_ANSWERING)
            return
        if self.starting is not None:
            self.starting["prepare_skipped"] = True
            self.starting.pop("prepare_shaders", None)

    def launch_failed(self):
        self.launch_cmd = None
        self.launch_waiting = False
        self.cancelling = False
        if self.state not in GAME_FRONT:
            self.starting = None

    def type_text(self, text, paste=False):
        """Text from a real keyboard, or the clipboard. Not while a BlueZ
        prompt is over the keyboard: that takes yes or no."""
        if not self.typing():
            return
        if self.pmenu and self.pmenu.get("editor") == "name":
            form = self.pmenu["form"]
            if form.pending is None and form.kb.type_text(text, paste=paste):
                form.kb.focus_field()
                form.error = None
            return
        if self.screen == "profile":
            f = self.pform
            if f.pending or self.confirm:
                return
            if f.kb.type_text(text, paste=paste):
                f.kb.focus_field()
                f.area, f.error = "field", None  # Enter saves
            return
        if self.screen == "wifipass":
            kb = self.wifi["kb"]
            peek_before = kb.peek
            if kb.type_text(text, paste=paste):
                kb.focus_field()  # Enter joins
                self.wifi["error"] = None
                if kb.peek is not None:
                    self.schedule_wifipass_peek()
                elif peek_before is not None:
                    self.wifi_peek_seq += 1
            elif peek_before is not None and kb.peek is None:
                self.wifi_peek_seq += 1
            return

    def typing(self):
        """Is a real keyboard typing into Add a game's field, a profile's
        name, or a Wi-Fi password?"""
        if self.prompt or self.devpair_shown() or self.look() != "content":
            return False
        return self.text_kb() is not None

    def text_kb(self):
        """The keyboard a real keyboard types into here, or None."""
        if self.pmenu and self.pmenu.get("editor") == "name":
            return self.pmenu["form"].kb
        if self.screen == "profile" and self.pform and self.pform.area != "avatars":
            return self.pform.kb
        if self.screen == "wifipass" and self.wifi:
            return self.wifi.get("kb")
        return None

    def caret_home_end(self, end):
        if self.typing():
            kb = self.text_kb()
            if kb:
                peek_before = kb.peek
                kb.caret_end() if end else kb.caret_home()
                if self.screen == "wifipass" and peek_before is not None and kb.peek is None:
                    self.wifi_peek_seq += 1

    def people(self):
        """Everyone who can play here: the profiles, {id, name, avatar}, then Guest."""
        return [*self.profiles, prof.GUEST_PLAYER] if self.profiles else []

    def current(self):
        """Who's playing, or None until the supervisor says."""
        return next((p for p in self.people() if p["id"] == self.profile), None)

    def profile_name(self, pid):
        p = next((p for p in self.people() if p["id"] == pid), None)
        return p["name"] if p else "That profile"

    def ask_who(self):
        """Whether there's anything to ask. One profile answers for itself,
        unless a Guest was playing: its owner would go on without saves."""
        return len(self.profiles) >= 2 or self.profile == prof.GUEST

    def on_profiles(self, msg):
        """The supervisor's list, in reply to "profiles" or as its event
        after any change: who's here, and who's playing."""
        if not msg.get("ok", True):
            return
        old = self.profile
        ps = []
        listed = dicts(msg.get("profiles"))[:prof.MAX * 2]
        for p in listed:
            pid = string(p.get("id"))
            if pid and pid not in {q["id"] for q in ps}:
                ps.append({"id": safe(pid, 64), "name": safe(p.get("name") or "Player", 40),
                           "avatar": prof.avatar_index(p)})
        old_tiles = self.pmenu_items() if self.pmenu else []
        self.profiles = ps
        self.has_profiles = True
        ids = [p["id"] for p in ps]
        active = string(msg.get("active"))
        if ids and "active" in msg and msg["active"] is None:
            self.profile = prof.GUEST
        else:
            self.profile = active if active in ids else (ids[0] if ids else None)
        if isinstance(msg.get("pad_profiles"), dict):
            self.pad_profiles = {key: pid for key, pid in msg["pad_profiles"].items() if pid in ids}
        if self.session_grid and self.session_grid.mode == "launch" and old != self.profile:
            self.to_home()
        self.refresh_players()
        if old_tiles:
            tile = old_tiles[min(self.pmenu["idx"], len(old_tiles) - 1)]
            tiles = self.pmenu_items()
            self.pmenu["idx"] = tiles.index(tile) if tile in tiles else min(self.pmenu["idx"], len(tiles) - 1)
        for pid in list(self.places):
            if pid not in ids:
                del self.places[pid]  # deleted, and its place with it
        if old is not None and old != self.profile:
            # Restoring a different saved focus on boot isn't a live player change.
            if self.development:
                self.end_development()
            self.close_parent()
        if old is None and self.place_saved and self.place_saved.get("profile") not in (None, self.profile):
            # The place restored is another profile's (one chosen elsewhere
            # since): that one's is kept, and this one's comes in.
            old = self.place_saved["profile"]
        if old is not None and old != self.profile:
            self.profile_changed(old)
        if self.pform and self.pform.pid and self.pform.pid not in ids:
            self.close_pform("gone")
        if self.whos and not self.ask_who():
            self.close_whos("one_left")
        self.setup_profiles()
        self.check_boot()

    def profile_changed(self, old):
        """Another profile is playing: home's place is each profile's own
        (its recent games come in their order with the library). Ours (the
        menu, Who's playing, a new profile): home, from the start of the
        row unless that profile was somewhere."""
        self.clear_itch()
        self.clear_report()
        if self.page and self.page.startswith("itch:"):
            self.page_request += 1
            self.to_home()
        if self.screen == "settings" and self.section() == "accounts":
            self.ask_itch_account()
        new = self.profile
        if old in {p["id"] for p in self.profiles}:
            self.places[old] = {"focus": self.row_key, "index": self.row_idx}
        p = self.places.pop(new, None) or {"focus": None, "index": 0}
        self.row_key, self.row_idx = p["focus"], p["index"]
        if self.place_pending is not None:
            self.place_pending = dict(p)
        self.log("profile", id=new, **{"from": old}, ours=self.profile_sent == new)
        self.pmenu = None
        if self.profile_sent == new:
            self.profile_sent = None
            if self.at_screens() and self.screen in ("home", "whos", "profile"):
                self.to_home()
                self.row_key, self.row_idx = p["focus"], p["index"]
        if self.place_pending is None:
            self.keep_place()
        self.toast_queue = [t for t in self.toast_queue if t != GUEST_TOAST]
        if self.toast == GUEST_TOAST:
            self.toast = None
        if new == prof.GUEST:
            self.say(GUEST_TOAST)

    def check_boot(self):
        """Who's playing, once a boot, when the profiles first come in with
        two or more of them and nothing is in front."""
        if self.screen == "install" or self.boot_checked or not self.has_profiles or not self.state_known:
            return
        self.boot_checked = True
        if self.boot_path:
            try:
                st = os.lstat(self.boot_path)
            except FileNotFoundError:
                st = None
            except OSError as e:
                self.log("boot_mark_error", error=str(e))
                st = None
            if st is not None:
                if stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid():
                    return
                self.log("boot_mark_error", error=f"unsafe boot mark path: {self.boot_path}")
            else:
                try:
                    write_boot_mark(self.boot_path, f"{self.profile or ''}\n")
                except OSError as e:
                    self.log("boot_mark_error", error=str(e))
        if self.at_screens() and not self.powering and not self.setup_wanted and not self.session_grid:
            self.open_whos("boot")

    def send_profile(self, pid):
        """set_profile: the supervisor switches, and its profiles event
        brings home (profile_changed)."""
        self.log("profile_set_sent", id=pid, **{"from": self.profile})
        if self.sup.send(cmd="set_profile", id=prof.supervisor_id(pid)):
            self.profile_sent = pid
        else:
            self.say(NOT_ANSWERING)

    def choose_profile(self, pid, source):
        """A on a profile: the menu's, Who's playing's, or a new one's. The
        one playing already: home. Another, with a game suspended: close
        it first? (Its save is its profile's.) Otherwise switch."""
        self.pmenu = None
        self.log("profile_press", id=pid, source=source, active=self.profile)
        if pid == self.profile:
            if self.screen in ("home", "whos", "profile"):
                paused = self.paused_key()
                self.to_home()
                if paused:
                    self.row_key, self.row_idx = paused, 0
                    self.place_pending = None
            return
        if self.state == "paused":
            self.confirm = {"cmd": "profile_switch", "id": pid, "name": self.profile_name(pid),
                            "play": ("profile", pid), "paused": self.paused_title(switching=True)}
            self.log("confirm_open", cmd="profile_switch", id=pid)
            return
        self.send_profile(pid)

    def on_profile_reply(self, rt, msg):
        inline = self.pmenu.get("form") if self.pmenu and rt == "edit_profile" else None
        f = inline or self.pform
        if f and rt in ("add_profile", "edit_profile"):
            f.pending = None
        if not msg.get("ok"):
            err = string(msg.get("error")) or ""
            self.log("command_refused", cmd=rt, error=err, detail=msg.get("detail"))
            if err == "game":
                text = f"Close {self.title_of({'game': self.game})} first."
            else:
                text = PROFILE_ERRORS.get(err) or safe(msg.get("detail") or err or "That didn't work.", 200)
            if f and rt in ("add_profile", "edit_profile") and (inline or self.screen == "profile"):
                f.error = text
            else:
                self.say(text)
            if rt == "set_profile":
                self.profile_sent = None
            elif rt == "delete_profile":
                self.profile_deleting = None
            return
        if rt == "add_profile":
            pid = string(msg.get("id"))
            if f and self.screen == "profile":
                self.close_pform("added")
            if pid:
                self.choose_profile(pid, "added")
        elif inline:
            self.pmenu.pop("form")
            self.pmenu.pop("editor")
        elif rt == "edit_profile" and f and self.screen == "profile" and f.setup:
            self.log("profile_form_close", why="saved", setup=True)
            self.pform = None
            self.setup_profile_saved()
        elif rt == "edit_profile" and f and self.screen == "profile":
            self.close_pform("saved")
        elif rt == "delete_profile":
            name, was_active = self.profile_deleting or ("the profile", False)
            self.profile_deleting = None
            self.say(f"Deleted {name}.")
            if self.screen == "profile":
                self.close_pform("deleted")
            if was_active and len(self.profiles) >= 2:
                self.open_whos("deleted")
            elif not was_active and self.screen == "home":
                self.open_pmenu()

    # The profile menu, under the avatar.
    def pmenu_items(self):
        """Player tiles followed by the add tile while there is room."""
        items = [("profile", p["id"]) for p in self.people()]
        if len(self.profiles) < prof.MAX and not self.restricted:
            items.append(("add", None))
        return items

    def open_pmenu(self):
        if not self.has_profiles or not self.current():
            return
        self.pmenu = {"idx": self.pmenu_items().index(("profile", self.profile)), "section": 1, "inside": False}
        self.log("profile_menu_open", profiles=len(self.profiles), active=self.profile)

    def press_pmenu(self, action):
        menu = self.pmenu
        if not menu["inside"]:
            first = 1 if self.profile == prof.GUEST else 0  # Guest has nothing to edit
            if action == "back" or (action == "up" and menu["section"] == first):
                self.focus_tab("avatar")
            elif action in ("up", "down"):
                menu["section"] = min(1, max(first, menu["section"] + (1 if action == "down" else -1)))
            elif action in ("confirm", "right"):
                menu["inside"] = True
                if menu["section"] == 0:
                    self.log("profile_form_open", id=self.profile, deletable=self.profile_deletable())
            return
        if menu["section"] == 0:
            return self.press_profile_editor(action)
        if action == "back" or (action == "left" and menu["idx"] % prof.GRID_COLUMNS == 0):
            menu["inside"] = False
            return
        tiles = self.pmenu_items()
        last = len(tiles) - 1
        i = self.pmenu["idx"]
        j = i
        if action == "left":
            j = max(0, i - 1)
        elif action == "right":
            j = min(last, i + 1)
        elif action in ("up", "down"):
            columns = prof.GRID_COLUMNS
            row_start = i - i % columns
            next_start = row_start + (-columns if action == "up" else columns)
            if next_start < 0:
                return self.focus_tab("avatar")
            if next_start <= last:
                # The last row is centered. Move to its nearest visible column.
                count = min(columns, len(tiles) - row_start)
                next_count = min(columns, len(tiles) - next_start)
                # Truncate half-column ties symmetrically for the return trip.
                offset = int((next_count - count) / 2)
                j = next_start + max(0, min(next_count - 1, i % columns + offset))
        elif action == "confirm":
            kind, pid = tiles[i]
            if kind == "add":
                self.pmenu = None
                self.open_pform()
            else:
                self.choose_profile(pid, "menu")
        if j != i:
            self.pmenu["idx"] = j
            self.log("focus_moved", screen="profile_menu", **{"from": i, "to": j})

    def press_profile_editor(self, action):
        menu = self.pmenu
        form = menu.get("form")
        if form:
            if form.pending is not None:
                return
            if action == "back":
                menu.pop("form")
                menu.pop("editor")
                return
            kb = form.kb
            if menu["editor"] == "avatar":
                if action in osk.MOVES:
                    form.move(*osk.MOVES[action])
                elif action == "confirm":
                    form.avatar = form.avatar_cursor
                    self.submit_pform(form)
            elif action in osk.MOVES:
                kb.move(*osk.MOVES[action])
            elif action == "x":
                kb.backspace()
            elif action == "delete":
                kb.delete()
            elif action == "y":
                kb.toggle_shift()
            elif action in ("lb", "rb"):
                kb.caret(-1 if action == "lb" else 1)
            elif action == "start" or (action == "confirm" and kb.press() == "submit"):
                self.submit_pform(form)
            return

        last = 2 if self.profile_deletable() else 1
        row = min(menu.get("editRow", 0), last)
        if action in ("back", "left"):
            menu["inside"] = False
        elif action in ("up", "down"):
            menu["editRow"] = min(last, max(0, row + (1 if action == "down" else -1)))
        elif action == "confirm":
            player = self.current()
            if row == 2:
                self.confirm = {"cmd": "delete_profile", "id": self.profile, "name": player["name"]}
                self.log("confirm_open", cmd="delete_profile", id=self.profile)
            else:
                form = prof.Form(self.profile, player["name"], avatar=player["avatar"])
                if row == 1:
                    form.area = "avatars"
                menu.update(editor="avatar" if row else "name", form=form)

    def profile_deletable(self):
        return len(self.profiles) > 1 and self.state != "paused" and not self.restricted

    # Add profile. Edit profile is the profile menu's own (press_pmenu).
    def open_pform(self):
        """The name keyboard and avatar chooser, for a new profile."""
        self.pform = prof.Form(avatar=prof.random_avatar(self.profiles))
        self.bar = "avatar"  # where B comes back to
        self.set_screen("profile")
        self.log("profile_form_open", id=None, deletable=False)

    def close_pform(self, why):
        self.log("profile_form_close", why=why)
        pid = self.pform.pid if self.pform else None
        self.pform = None
        if self.screen == "profile":
            self.set_screen("home")
            if why in ("cancel", "saved"):
                self.open_pmenu()
                tiles = self.pmenu_items()
                tile = ("profile", pid) if pid else ("add", None)
                if self.pmenu and tile in tiles:
                    self.pmenu["idx"] = tiles.index(tile)

    def press_pform(self, action):
        f = self.pform
        if f is None:
            return self.set_screen("home")
        if f.area == "avatars":
            if action == "back":
                f.area = "avatar"
            elif action == "confirm":
                f.press()
            elif action in osk.MOVES:
                f.move(*osk.MOVES[action])
            return
        if action == "back":
            if f.setup:
                return self.setup_back()
            return self.close_pform("cancel")
        if f.pending:
            return  # waiting for the supervisor's answer
        kb, before = f.kb, f.kb.text
        moves = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
        if action in moves:
            focus = f.focus()
            f.move(*moves[action])
            if f.focus() != focus:
                self.log("focus_moved", screen="profile", **{"from": focus, "to": f.focus()})
        elif action in ("confirm", "start"):
            what = f.press() if action == "confirm" else "submit"
            if what == "submit":
                return self.submit_pform()
        elif action == "x":
            kb.backspace()
        elif action == "delete":
            kb.delete()
        elif action == "y":
            kb.toggle_shift()
        elif action in ("lb", "rb"):
            kb.caret(-1 if action == "lb" else 1)
        if kb.text != before:
            f.error = None

    def submit_pform(self, form=None):
        f = form or self.pform
        name = f.kb.value()
        if not name:
            f.error = "Type a name first."
            return
        if any(p["name"].lower() == name.lower() and p["id"] != f.pid for p in self.profiles):
            f.error = PROFILE_ERRORS["name_taken"]
            return
        if f.setup and not f.pid:
            # The setup renames the first profile, which isn't in yet: an
            # add_profile would make a second one.
            f.error = netsetup.WAITING
            return
        cmd = {"cmd": "edit_profile", "id": f.pid} if f.pid else {"cmd": "add_profile"}
        self.log("profile_submit", id=f.pid, name=name, avatar=f.avatar)
        if self.sup.send(**cmd, name=name, avatar=f.avatar):
            sent = f.pending = self.clock()
            self.timer(ADD_TIMEOUT_S, lambda: self.pform_timeout(f, sent))
        else:
            f.error = NOT_ANSWERING

    def pform_timeout(self, form, sent):
        if form.pending == sent:
            form.pending = None
            form.error = "The console didn't answer. Try again."

    # Who's playing.
    def open_whos(self, why):
        """Every player's avatar, the one playing focused, so one A carries
        on. Over the pairing screen it waits for that to close."""
        if not self.ask_who() or self.powering or self.setup or self.look() == "overlay":
            return
        ids = [p["id"] for p in self.people()]
        self.whos = {"idx": ids.index(self.profile) if self.profile in ids else 0, "why": why}
        if self.screen == "pairing" and self.at_screens():
            self.pair_return = "whos"
            self.log("whos_due", why=why)
            return
        self.close_screens()
        self.set_screen("whos")
        self.log("whos_open", why=why, profiles=len(self.profiles), focus=self.profile)

    def close_whos(self, why):
        self.log("whos_close", why=why)
        self.whos = None
        if self.screen == "whos":
            self.set_screen("home")

    def press_whos(self, action):
        """Left and right along the avatars, A plays as the one focused.
        Nothing else: someone has to say who's playing."""
        if not self.whos:
            return self.set_screen("home")
        people = self.people()
        n = len(people)
        i = self.whos["idx"] = max(0, min(self.whos["idx"], n - 1))
        if action in ("left", "right"):
            j = max(0, min(n - 1, i + (1 if action == "right" else -1)))
            if j != i:
                self.whos["idx"] = j
                self.log("focus_moved", screen="whos", **{"from": i, "to": j})
        elif action == "confirm" and n:
            self.choose_profile(people[i]["id"], "whos")

    # ── pairing ──
    def open_pairing(self, why, *, lost_pad=None):
        """Share discovery and pairing progress between the launcher page
        and a controller lost during play. Only the latter offers Resume."""
        if self.state in GAME_FRONT or self.powering or not self.state_known:
            return False
        if self.screen == "pairing" and self.at_screens() and lost_pad is None:
            return True
        if self.screen == "install" and why != "install" and self.at_screens():
            return True
        if why == "install":
            self.pair_return = "install"
        elif self.setup:
            self.pair_return = "setup"  # back to the step it came over (the first step is this screen)
        elif self.screen == "settings" and self.section() == "controllers" and self.at_screens():
            self.pair_return = "settings"
        elif self.screen == "whos" and self.whos:
            self.pair_return = "whos"  # someone still has to say who's playing
        else:
            self.pair_return = "home"
        self.close_parent()
        self.log("pair_open", why=why, state=self.state, pads=len(self.connected()))
        if self.session_grid and self.session_grid.mode == "overlay":
            self.sup.send(cmd="home")
        self.confirm = None  # a question about what was under it has no answer now
        self.picker = None
        self.pmenu = None
        if self.screen == "order":
            self.close_order("pairing")
        elif self.screen == "padtest":
            self.close_padtest("pairing")
        elif self.screen == "profile":
            self.close_pform("pairing") if not (self.pform and self.pform.setup) else None
        elif self.screen == "wifipass":
            self.clear_wifipass_peek()
            self.inp.send(cmd="quiet", on=False)
            self.wifi = None
        elif self.screen == "wifijoin":
            self.join_screen_closed()
            self.wifi = None
        self.page = self.page_rec = None
        self.pair_pads = {}
        self.pair_error = None
        self.lost_pad = lost_pad
        if lost_pad is not None:
            # A queued "connected" or "disconnected" from behind the game
            # may already be stale. Keep unrelated notifications.
            self.toast_queue = [t for t in self.toast_queue if t not in self.pad_toasts]
            if self.toast in self.pad_toasts:
                self.toast = None
            self.pad_toasts.clear()
        self.no_pad_armed = False
        self.set_screen("pairing")
        self.sync_pairing()
        return True

    def close_pairing(self, why):
        """B, or Done: back where it came from. A game taking the screen
        closes it too (why "game")."""
        if self.screen != "pairing":
            return
        new = [a for a, p in self.pair_pads.items() if p["state"] != "failed"]
        self.log("pair_close", why=why, state=self.state, paired=len(new), pads=len(self.connected()))
        back = self.pair_return
        if self.lost_pad is not None:
            self.lost_pad = None
            self.no_pad_armed = False  # Back must not reopen pairing on Home
        self.pair_pads = {}
        self.pair_error = None
        if back == "install" and why not in ("game", "home") and self.installer.get("available") and not self.try_usb:
            self.set_screen("install")
        elif back == "setup" and self.setup and why not in ("game", "home"):
            if self.setup["step"] == "pairing":
                self.setup_go("tv")  # Next
            else:
                self.setup_show()
        elif back == "settings" and why not in ("game", "home"):
            self.set_screen("settings")  # on Controllers, where it was
        elif back == "whos" and self.whos and why != "home":
            self.set_screen("whos")
            people = self.people()
            i = max(0, min(self.whos["idx"], len(people) - 1))
            focus = people[i]["id"] if people else None
            self.log("whos_open", why=self.whos["why"], profiles=len(self.profiles), focus=focus)
        else:
            self.set_screen("home")
        self.sync_pairing()  # the scanning stops first
        if self.screen == "settings":
            self.bt.send(cmd="list")

    def press_pairing(self, action):
        """During play A resumes and B goes to Home. On the launcher
        page A is Done and B closes it. In setup A is Next and B does
        nothing on the first step."""
        if self.lost_pad is not None:
            if action == "confirm" and self.can_resume_play():
                self.resume("pairing")
            elif action == "back" and not self.sup.send(cmd="home"):
                self.say(NOT_ANSWERING)
            return
        if self.setup_first_step():
            if action == "confirm":
                self.close_pairing("done")
            return
        if action in ("back", "confirm"):
            self.close_pairing("done" if action == "confirm" else "back")

    def setup_first_step(self):
        return bool(self.setup) and self.setup["step"] == "pairing" and self.screen == "pairing"

    def can_resume_play(self):
        """Use actual input devices, not a successful Bluetooth bond. A
        pending controller gets the normal player picker before thawing."""
        pending = self.session_state.get("pending", ())
        slot0_lost = self.lost_pad is not None and slot_of(self.lost_pad.get("slot")) in (None, 0)
        return not self.resume_locked and any(
            not p.get("silent") and (slot_of(p.get("slot")) is not None
                                     or p["key"] in pending
                                     or (slot0_lost and p.get("builtin") is True))
            for p in self.pads)

    def lost_pad_present(self, *, allow_silent=False):
        """The game's slots are stable across a reconnect. Keep the radio
        quiet through a brief input stall and once that player is back."""
        slot = slot_of(self.lost_pad.get("slot"))
        return any((slot is None or p.get("slot") == slot) and slot_of(p.get("slot")) is not None
                   and (allow_silent or not p.get("silent"))
                   for p in self.connected())

    def pair_wanted(self):
        """A session runs while the pairing screen is up, and only then:
        scanning disturbs a connected pad."""
        if self.lost_pad is not None and (self.resume_pending or self.lost_pad_present(allow_silent=True)):
            return False
        return (self.screen in ("pairing", "install") and self.at_screens() and bool(self.bt.up) and not self.powering)

    def sync_pairing(self):
        """Start or stop our session to match the screen."""
        self.sync_audio_scan()
        want = self.pair_wanted()
        if want and self.pair_session is None and not self.pair_stale and (
                self.pair_retry_at is None or self.clock() >= self.pair_retry_at):
            self.pair_retry_at = None
            self.pair_n += 1
            if self.bt.send(cmd="pair_start", multi=True, rssi_min=PAIR_RSSI_MIN):
                self.pair_starts.append(self.pair_n)
                self.pair_session = {"n": self.pair_n, "id": None}
                self.log("pair_start_sent", n=self.pair_n)
        elif not want and self.pair_session is not None:
            self.log("pair_cancel_sent", session=self.pair_session["id"])
            self.bt.send(cmd="pair_cancel")
            self.pair_session = None
        if not want:
            self.pair_retry_at = None

    def liven_pairing(self, why):
        """Someone's back at the pairing screen (woke it, or plugged in a
        display): bring discovery back to fast bursts and let pads that
        failed earlier try again."""
        if self.pair_session is not None and self.pair_wanted():
            if self.bt.send(cmd="pair_liven"):
                self.log("pair_liven_sent", session=self.pair_session["id"], why=why)

    def pair_retry(self, at):
        if self.pair_retry_at == at:
            self.pair_retry_at = None
            self.sync_pairing()

    def retry_later(self):
        at = self.pair_retry_at = self.clock() + PAIR_RETRY_S
        self.timer(PAIR_RETRY_S + 0.06, lambda: self.pair_retry(at))

    def ours(self, msg):
        """A session event from our session. couchmix-bt's events carry
        its id, and its reply to a pair_start comes before any event of the
        session it starts, so an event naming a session is ours only once
        the reply has said that one's ours. Not one from a session we
        cancelled: closing the screen and opening it again at once, the old
        one's session_done comes before the new one's reply. Nor from
        whatever we cancelled before couchmix-bt restarted, which numbers
        its sessions from 1 again, so no list of cancelled ids would do."""
        s = self.pair_session
        return s is not None and s["id"] == msg.get("session")

    def on_pair_start(self, msg):
        n = self.pair_starts.pop(0) if self.pair_starts else None
        s = self.pair_session
        session = msg.get("session") if isinstance(msg.get("session"), dict) else {}
        if s is None or s["n"] != n:
            return  # cancelled meanwhile: the pair_cancel after it stops it
        if msg.get("ok"):
            sid = session.get("id")
            s["id"] = sid if isinstance(sid, int) and not isinstance(sid, bool) else None
            self.pair_error = None
            return
        self.pair_session = None
        self.log("pair_refused", error=msg.get("error"), session=session or None)
        if session:
            # Someone else's session: one a launcher before this one left
            # running, or a tool's. The screen's comes first.
            self.pair_stale = True
            self.bt.send(cmd="pair_cancel")
        else:
            self.pair_error = f"Can't pair right now: {safe(msg.get('error') or 'Bluetooth said no', 120)}."
            self.retry_later()

    def on_pair_done(self, msg):
        result = string(msg.get("result"))
        if self.ours(msg):
            self.pair_session = None
            self.log("pair_done", result=result, session=msg.get("session"))
            if self.pair_wanted():
                # It ended without our pair_cancel: start another. One that
                # paired a pad and stopped, timed out or was cancelled from
                # elsewhere goes again now; a failure, after a while.
                if result in ("paired", "timeout", "canceled", None):
                    self.sync_pairing()
                else:
                    self.pair_error = f"Pairing stopped ({safe(result, 40)}). Trying again..."
                    self.retry_later()
        elif self.pair_stale:
            self.pair_stale = False
            self.sync_pairing()

    def pair_pad(self, msg, state):
        """A pad on the pairing screen, as couchmix-bt goes through it."""
        address = string(msg.get("address"))
        if not address or self.screen != "pairing" or not self.ours(msg):
            return
        p = self.pair_pads.get(address)
        if p is None:
            if len(self.pair_pads) >= 32:
                return
            self.pair_seen += 1
            p = self.pair_pads[address] = {"n": self.pair_seen}
            # A pad in pairing mode: someone's there, and wants to see it
            # pair (or fail to).
            self.woken_by("pairing", None, False)
        if p.get("state") != state:
            self.log("pair_pad", address=address, state=state, reason=msg.get("reason"))
        p.update(name=safe(msg.get("name") or p.get("name") or address, 60), state=state,
                 reason=safe(msg.get("reason") or "", 40))

    def on_bt_up(self):
        # A new connection: whatever session we had went with the last one
        # (couchmix-bt ends a pairing screen's session when its launcher
        # hangs up, and a restarted one has none), even if on_bt_down came
        # in a muddled order.
        self.on_bt_down()
        self.bt.send(cmd="list")
        self.bt.send(cmd="status")
        self.sync_pairing()
        self.maybe_install_pairing()
        self.check_no_pad()

    def on_bt_down(self):
        self.audio_lost()
        self.bt_adapter_present = None
        self.manual_pad_disconnects = 0
        self.pair_session = None
        self.pair_starts = []
        self.pair_stale = False
        self.pair_retry_at = None  # a new couchmix-bt is asked at once
        self.pair_error = None
        self.prompt = None

    def bt_pad_by_key(self, key):
        """The Bluetooth pad couchmix-bt lists for key, if connected."""
        key = str(key or "").lower()
        if not key:
            return None
        return next((p for p in self.bt_pads
                     if p["address"].lower() == key and p.get("connected") is True), None)

    def disconnect_bt_pad(self, address, *, why="manual", key=None):
        """Ask couchmix-bt to disconnect a connected Bluetooth gamepad."""
        if not address or not self.bt.up:
            return False
        now = self.clock()
        k = str(key or address).lower()
        self.quiet_disconnects[k] = now
        self.quiet_disconnects[address.lower()] = now
        if why in ("sleep", "idle"):
            self.sleep_disconnected[k] = now
            self.sleep_disconnected[address.lower()] = now
        if not self.bt.send(cmd="disconnect_pad", address=address):
            return False
        if why == "manual":
            self.manual_pad_disconnects += 1
        self.log("pad_disconnect_sent", address=address, why=why)
        return True

    def disconnect_pads_for_sleep(self):
        """Disconnect connected Bluetooth gamepads when the screen turns off so
        they power down cleanly. Skip pads that previously bounced back until
        the user presses a button on them."""
        if not self.bt.up:
            return
        if self.no_auto_disconnect:
            for pad in self.bt_pads:
                if pad.get("connected") is True and pad["address"].lower() not in self.no_auto_disconnect:
                    self.disconnect_bt_pad(pad["address"], why="sleep")
            return
        now = self.clock()
        for pad in self.bt_pads:
            if pad.get("connected") is True:
                k = pad["address"].lower()
                self.sleep_disconnected[k] = now
                self.quiet_disconnects[k] = now
        for p in self.pads:
            k = p["key"].lower()
            if ":" in k:
                self.sleep_disconnected[k] = now
                self.quiet_disconnects[k] = now
        if self.bt.send(cmd="disconnect_pads"):
            self.log("pads_disconnect_sent", state=self.state, count=len(self.pads))

    def on_bt(self, msg):
        self.on_audio_bt(msg)
        ev, rt = msg.get("event"), msg.get("reply_to")
        if rt == "list" and msg.get("ok"):
            self.bt_pads = [p for p in dicts(msg.get("pads")) if string(p.get("address"))
                            and p.get("kind", "gamepad") == "gamepad"]
            self.bt_audio = [p for p in dicts(msg.get("audio")) if string(p.get("address"))
                             and p.get("kind", "audio") == "audio"]
            if (self.picker or {}).get("kind") == "btaudio" and not self.picker_items():
                self.picker = None
        elif rt == "status" and msg.get("ok"):
            if "adapter" in msg:
                self.bt_adapter_present = msg["adapter"] is not None
                self.sync_audio_scan()
            # A session the last launcher left running (couchmix-bt keeps a
            # session going until it's cancelled): not ours to leave on.
            s = msg.get("session")
            if isinstance(s, dict) and s.get("multi") is True and self.pair_session is None \
                    and not self.pair_wanted() and self.audio_scan is None:
                self.log("pair_cancel_sent", session=s.get("id"), why="left_running")
                self.bt.send(cmd="pair_cancel")
        elif rt == "pair_start":
            self.on_pair_start(msg)
        elif rt == "pair_cancel":
            if not msg.get("ok") and self.pair_stale:
                self.pair_stale = False  # it had ended already
                self.sync_pairing()
        elif rt == "disconnect_pad":
            manual = self.manual_pad_disconnects > 0
            if manual:
                self.manual_pad_disconnects -= 1
            if not msg.get("ok"):
                self.log("pad_disconnect_failed", address=msg.get("address"), error=msg.get("error"))
                if manual:
                    self.say("Couldn't disconnect the controller.")
            else:
                self.bt.send(cmd="list")
        elif rt == "disconnect_pads":
            if not msg.get("ok"):
                self.log("pads_disconnect_failed", error=msg.get("error"))
            else:
                now = self.clock()
                for address in msg.get("disconnected") or ():
                    if isinstance(address, str) and address:
                        k = address.lower()
                        self.sleep_disconnected[k] = now
                        self.quiet_disconnects[k] = now
                if msg.get("disconnected"):
                    self.bt.send(cmd="list")
        elif ev == "adapter" and isinstance(msg.get("present"), bool):
            self.bt_adapter_present = msg["present"]
            self.sync_audio_scan()
        elif ev == "discovering" and msg.get("on") is True and self.ours(msg):
            self.bt_adapter_present = True
            self.pair_session.pop("discovery_failed", None)
        elif ev == "pairing":
            self.pair_pad(msg, "pairing")
        elif ev == "paired":
            self.pair_pad(msg, "connecting")
        elif ev == "failed":
            if msg.get("reason") == "discovery_failed" and self.ours(msg):
                self.pair_session["discovery_failed"] = True
            else:
                self.pair_pad(msg, "failed")
        elif ev == "session_done":
            self.on_pair_done(msg)
            self.bt.send(cmd="list")
        elif ev in ("forgotten", "connected", "disconnected"):
            address = string(msg.get("address"))
            if ev == "connected" and address in self.pair_pads:
                self.pair_pads[address]["state"] = "connected"
            self.bt.send(cmd="list")
        elif ev == "prompt":
            self.prompt = msg
            self.log("prompt", id=msg.get("id"), request=msg.get("request"), address=msg.get("address"))
            # Someone's connecting a pad, and BlueZ gives them 15 s to say
            # yes: a dark screen would hide the question until it's gone.
            self.woken_by("prompt", None, False)
        elif ev == "prompt_closed":
            if self.prompt and self.prompt.get("id") == msg.get("id"):
                self.prompt = None

    # ── Change player order ──
    def open_order(self):
        """From Settings' Controllers: A on each pad in turn makes it the
        next player. The pads that haven't pressed keep their order after
        those that have. Each press goes to couchmix-input at once, so each
        pad's player LEDs follow it."""
        before = [p["key"] for p in sorted(self.pads, key=lambda p: (slot_of(p.get("slot")) is None,
                                                                    slot_of(p.get("slot")) or 0))]
        self.order = {"pressed": [], "before": before}
        self.log("order_open", pads=before, state=self.state)
        self.set_screen("order")

    def order_keys(self):
        """The connected pads in their new order: those pressed, in the
        order they pressed, then the rest as they were (a pad that came
        meanwhile last)."""
        o = self.order or {"pressed": [], "before": []}
        here = [p["key"] for p in sorted(self.pads, key=lambda p: (slot_of(p.get("slot")) is None,
                                                                  slot_of(p.get("slot")) or 0))]
        keys = [k for k in o["pressed"] if k in here]
        keys += [k for k in o["before"] if k in here and k not in keys]
        return keys + [k for k in here if k not in keys]

    def send_order(self):
        slots = {str(i): k for i, k in enumerate(self.order_keys()[:MAX_PLAYERS])}
        self.log("player_order", slots=slots, pressed=len(self.order["pressed"]), state=self.state)
        if not self.inp.send(cmd="set_slots", slots=slots):
            self.say("The controllers' service isn't running, so the order can't change right now.")

    def order_all_pressed(self):
        """Every pad connected has pressed A."""
        here = {p["key"] for p in self.pads}
        return bool(here) and here <= set(self.order["pressed"])

    def unconfirmed_bt_pads(self):
        """Connected Bluetooth pads that haven't confirmed on the order screen."""
        if not self.order:
            return []
        pressed = {k.lower() for k in self.order["pressed"]}
        return [p for p in self.bt_pads
                if p.get("connected") is True and p["address"].lower() not in pressed]

    def finish_order(self):
        """Finish player order, sleeping any unconfirmed wireless controllers."""
        for pad in self.unconfirmed_bt_pads():
            self.disconnect_bt_pad(pad["address"], why="order_done")
        self.close_order("done")

    def press_order(self, action):
        """A on a pad that hasn't pressed yet: the next player. Once at least
        one pad has confirmed, Start finishes early and sleeps unconfirmed
        wireless pads; once every pad has confirmed, A also finishes. B leaves
        at any time, keeping what was pressed without disconnecting pads."""
        if action == "back":
            return self.close_order("back")
        if action == "start":
            if self.order["pressed"]:
                return self.finish_order()
            return
        if action != "confirm":
            return
        if self.order_all_pressed():
            return self.finish_order()
        key = self.press_key
        if key and key in {p["key"] for p in self.pads} and key not in self.order["pressed"]:
            self.order["pressed"].append(key)
            self.log("order_press", key=key, player=len(self.order["pressed"]),
                     done=self.order_all_pressed())
            self.send_order()

    def order_changed(self):
        """A pad came or went while the screen is up: a pad that went is
        dropped from the pressed list, so the next press takes its number."""
        here = {p["key"] for p in self.pads}
        self.order["pressed"] = [k for k in self.order["pressed"] if k in here]

    def close_order(self, why):
        if self.order is None:
            return
        self.log("order_close", why=why, pressed=len(self.order["pressed"]), order=self.order_keys())
        self.order = None
        if why in ("back", "done"):
            self.set_screen("settings")  # on Controllers, on Change player order
        elif why in ("home", "game"):
            self.set_screen("home")

    def order_view(self):
        if self.screen != "order" or not self.order:
            return {}
        names = {p["key"]: p for p in self.pads}
        rows = []
        for i, key in enumerate(self.order_keys()):
            p = names[key]
            pressed = key in self.order["pressed"]
            rows.append({"label": safe(p.get("name") or "Controller", 60),
                         "player": self.player(i if i < MAX_PLAYERS else None),
                         # Its own A: a DualSense's row says Press ×.
                         "status": "" if pressed else f"Press {self.glyph('A', p.get('layout') or 'generic')}",
                         "tone": "ok" if pressed else "muted"})
        all_pressed = self.order_all_pressed()
        any_pressed = bool(self.order["pressed"])
        notes = []
        if self.state == "paused":
            notes.append(ORDER_LATER)
        if any_pressed and not all_pressed and self.unconfirmed_bt_pads():
            notes.append(ORDER_SLEEP_NOTE)
        done = "Done" if all_pressed else (f"{self.control_names()[0]}  Done" if any_pressed else "")
        return {"title": ORDER_TITLE, "line": ORDER_LINE.replace("Press A", f"Press {self.glyph('A')}"),
                "note": " ".join(notes),
                "pads": rows[:PAIR_ROWS], "done": done, "ready": all_pressed}

    # ── the test screen ──
    def pad_by_key(self, key):
        """The pad couchmix-input lists under key (a Bluetooth pad's key is
        its address, in either case)."""
        key = str(key or "").lower()
        return next((p for p in self.pads if p["key"].lower() == key), None) if key else None

    def open_padtest(self, key):
        """From a pad's row in Settings' Controllers: its buttons, sticks
        and triggers, live (couchmix-input's test_pad stream). None of its
        presses act: B leaves only when held (press_padtest), and its
        triggers drive its motors in couchmix-input."""
        p = self.pad_by_key(key)
        if not p:
            return
        self.test = {"key": p["key"], "state": None}
        self.picker = None
        self.log("test_open", key=p["key"], layout=p.get("layout"))
        self.set_screen("padtest")
        self.inp.send(cmd="test_pad", key=p["key"])

    def close_padtest(self, why):
        """B (back to Controllers, on its row), its pad gone, or something
        taking the screen (home, a game, the pairing screen)."""
        if self.test is None:
            return
        self.log("test_close", why=why, key=self.test["key"])
        self.inp.send(cmd="test_pad", key=None)
        self.test = None
        if self.screen == "padtest":
            self.set_screen("settings" if why in ("back", "held", "gone", "refused") else "home")

    def press_padtest(self, action):
        """Every press of the pad under test is shown (pad_state), and none
        acts: its B lights up like any button, and only held for
        TEST_HOLD_S does it leave (on_pad_state). Its triggers drive its
        motors in couchmix-input. B from anything else (the keyboard,
        another pad) leaves at once."""
        if action == "back" and self.press_key != self.test["key"]:
            return self.close_padtest("back")

    def back_position(self):
        """Where the tested pad's B is, by SDL's positions."""
        p = self.pad_by_key(self.test["key"]) or {}
        return BACK_POSITION.get(p.get("layout"), "b")

    def hold_due(self, since):
        """B held TEST_HOLD_S, or nearly (Qt's timers can fire early)."""
        t = self.test
        if not t or t.get("hold_since") != since or self.screen != "padtest":
            return
        left = since + TEST_HOLD_S - self.clock()
        if left > 0:
            self.timer(left + 0.03, lambda: self.hold_due(since))
            return
        self.log("test_hold", key=t["key"], held_s=round(self.clock() - since, 2))
        self.close_padtest("held")

    def on_pad_state(self, msg):
        if not self.test or msg.get("key") != self.test["key"]:
            return False
        if msg.get("gone"):
            return self.close_padtest("gone")
        buttons = msg.get("buttons")
        axes = msg.get("axes") if isinstance(msg.get("axes"), dict) else {}
        st = self.test["state"] = {"buttons": [b for b in buttons if isinstance(b, str)][:32]
                                   if isinstance(buttons, list) else [],
                                   "axes": {k: number(axes.get(k)) or 0 for k in ("lx", "ly", "rx", "ry", "lt", "rt")}}
        # B held: it leaves once it's been held TEST_HOLD_S, and the ring
        # round the hint fills meanwhile.
        if self.back_position() in st["buttons"]:
            if self.test.get("hold_since") is None:
                since = self.test["hold_since"] = self.clock()
                self.timer(TEST_HOLD_S + 0.03, lambda: self.hold_due(since))
        else:
            self.test["hold_since"] = None
        # What the screen shows, coarsely, logged as it changes: each
        # button, a stick past halfway, a trigger past halfway. The bench
        # checks every input reaches the screen by these.
        shown = {"held": sorted(set(st["buttons"])),
                 "axes": {k: (v > 16384) - (v < -16384) for k, v in st["axes"].items() if abs(v) > 16384}}
        if shown != self.test.get("shown"):
            self.test["shown"] = shown
            self.log("test_input", key=self.test["key"], **shown)
            # A stick or trigger moved well is someone using it, though it
            # isn't a press. Not any change: a pad's sticks can drift by a
            # count or two at rest, and the screen would never sleep.
            self.active_at = self.clock()

    def padtest_view(self):
        """The test screen: the pad, what's held (by SDL's positions: a is
        the bottom face button), the sticks from -1 to 1 (y down) and the
        triggers from 0 to 1, and the names its own labels give each."""
        if self.screen != "padtest" or not self.test:
            return {}
        p = self.pad_by_key(self.test["key"]) or {}
        layout = p.get("layout") if p.get("layout") in PAD_LABELS else "xbox"
        st = self.test["state"] or {}
        axes = st.get("axes") or {}

        def stick(k):
            return round(max(-1.0, min(1.0, axes.get(k, 0) / 32767)), 3)

        def trigger(k):
            return round(max(0.0, min(1.0, axes.get(k, 0) / 32767)), 3)

        name, player = safe(p.get("name") or "Controller", 60), self.player(slot_of(p.get("slot")))
        labels = PAD_LABELS[layout]
        return {"title": TEST_TITLE,
                "line": f"{name} · {player}" if player else name,
                # The triggers drive the motors.
                "motors": f"Pull {labels['lt']} and {labels['rt']} to feel each motor.",
                "labels": {**{"a": "A", "b": "B", "x": "X", "y": "Y"}, **FACE_LABELS.get(layout, {}), **labels},
                "held": sorted(set(st.get("buttons") or [])),
                "lx": stick("lx"), "ly": stick("ly"), "rx": stick("rx"), "ry": stick("ry"),
                "lt": trigger("lt"), "rt": trigger("rt"),
                # Hold B to leave: the ring fills while B is held.
                "hold": {"before": "Hold", "button": self.glyph("B", layout), "after": "to leave",
                         "held": self.test.get("hold_since") is not None, "ms": int(TEST_HOLD_S * 1000)}}

    # No controller connected.
    def note_no_pad(self):
        """After a pads list, a state change or a silent pad's time running
        out: if the last pad went (or there was none to start with), the
        pairing screen is due once the grace is over. Mid-game, for pads
        that had gone silent before they went (or were taken as gone for
        it), it's due SILENT_GONE_S after they went quiet, as if the kernel
        had kept them that long."""
        pads = self.connected()
        keys = {p["key"] for p in pads}
        gone, self.counted = self.counted - keys, keys
        try:
            if pads:
                self.no_pad_at = None
                return
            had = bool(gone)
            if not had and self.no_pad_at is not None:
                return
            now = self.clock()
            due = now + NO_PAD_GRACE_S
            silent = [self.silent_since[k] for k in gone if k in self.silent_since]
            if silent and len(silent) == len(gone) and self.state in ("launching", "running", "paused"):
                due = min(due, max(silent) + SILENT_GONE_S)
            self.no_pad_at = due
            self.no_pad_armed = True
            if had and self.state in ("launching", "running", "paused") and self.sleep != "off":
                self.game_pad_lost = True
            self.log("no_pad", state=self.state, had=had, **({"silent_s": round(now - max(silent), 2)}
                                                             if silent else {}))
            self.timer(max(0.0, due - now) + 0.06, self.no_pad_due)
        finally:
            listed = {p["key"] for p in self.pads}
            self.silent_since = {k: v for k, v in self.silent_since.items() if k in listed}

    def silence_due(self):
        """A pad has been silent SILENT_GONE_S, or nearly (Qt's timers can
        fire up to 5% early: then it looks again when it really has)."""
        now = self.clock()
        listed = {p["key"] for p in self.pads if p.get("silent")}
        left = [since + SILENT_GONE_S - now for k, since in self.silent_since.items() if k in listed]
        if any(x > 0 for x in left):
            self.timer(min(x for x in left if x > 0) + 0.06, self.silence_due)
        self.note_no_pad()
        if self.lost_pad is not None:
            self.sync_pairing()
        self.check_no_pad()

    def no_pad_due(self):
        """The grace is over, or nearly: Qt's timers this long may fire up
        to 5% early, and then it looks again when it really is."""
        if self.no_pad_at is not None:
            left = self.no_pad_at - self.clock()
            if left > 0:
                self.timer(left + 0.06, self.no_pad_due)
                return
        self.check_no_pad()

    @staticmethod
    def slots_named(slots):
        """Whether the supervisor's slots ({"0": {"key", "connected"}, ...})
        name a pad."""
        return isinstance(slots, dict) and any(
            isinstance(v, dict) and string(v.get("key")) for v in slots.values())

    def check_no_pad(self):
        """The pairing screen, if no controller has been connected for
        NO_PAD_GRACE_S (or mid-game, the last was silent about 5 s) and
        nothing's in the way. In a game it waits for the pause: the
        supervisor pauses a game whose pad dropped, and if it didn't (the
        pad went while the game started), we ask."""
        if (not self.no_pad_armed or self.no_pad_at is None or self.connected() or not self.pads_seen
                or self.clock() < self.no_pad_at or (not self.bt.up and self.state != "running")
                or not self.state_known or self.powering or self.sleep == "off"):
            return
        if self.screen in ("pairing", "install") and self.at_screens():
            self.no_pad_armed = False  # it's up already
            return
        if self.screen == "hwbench" and self.hwbench and self.hwbench["state"] == "running":
            return  # wait until the static benchmark finishes before opening pairing
        if self.state == "running" and self.game_pad_lost and not self.pad_pause_sent:
            self.pad_pause_sent = True
            self.log("no_pad_pause", state=self.state)
            self.sup.send(cmd="home", t=self.clock(), pause_reason="pad_lost")
            return
        if self.state == "paused" and not self.game_pad_lost or self.state != "paused" and self.state != "idle":
            return
        if self.switch or self.launch_cmd or self.launch_waiting or self.resume_pending:
            return  # something's on its way; the state it brings looks again
        self.open_pairing("no_controller")

    # ── the supervisor ──
    def on_sup_up(self):
        self.has_library = None  # it may be a different supervisor now
        self.storage = None
        self.sup.send(cmd="status")
        self.refresh_library()
        self.sup.send(cmd="profiles")

    def on_sup_down(self):
        self.session_state = {}
        if self.lost_pad is not None:
            self.resume_pending = False
            self.sync_pairing()
        if self.session_grid:
            self.to_home()
        self.report_policy_known = False
        self.clear_report()
        self.close_parent()
        self.parent_pending.clear()
        self.lock_pending = 0
        if self.development:
            self.end_development()
        if self.controls:
            self.unlocked = False
            self.clear_private()
        self.catalog_generation = 0
        self.itch_generation = 0
        self.itch_enabled = self.itch_pilot = False
        self.clear_itch()
        self.clear_support()
        self.page_request += 1  # invalidate any reply queued by the old connection
        self.switch = self.switch_key = None
        self.closing = False
        self.profile_sent = self.profile_deleting = None
        form = self.pform or (self.pmenu or {}).get("form")
        if form and form.pending is not None:
            form.pending = None
            form.error = "Lost touch with the console. Try again in a moment."
        if self.hwbench and self.hwbench["state"] == "running":
            self.hwbench["state"] = "error"
            self.hwbench["focus"] = 0
            self.hwbench["detail"] = "Lost touch with the console. Try again in a moment."
        self.raise_held = False  # a supervisor that comes back holds nothing
        # Replies to what was asked won't come now, and a download that was
        # running may have ended without an event: drop both, or a stale
        # "downloading" would outrank the record forever.
        self.pending.clear()
        self.downloads.clear()
        self.launch_failed()
        if self.state == "running":
            self.check_sleep()

    def set_state(self, msg, event):
        state = msg.get("state") or "idle"
        if not isinstance(state, str):
            return
        old = self.state
        reconnect = state == "paused" and msg.get("pause_reason") == "pad_lost" and not self.resume_locked
        lost = msg.get("lost_pad") if isinstance(msg.get("lost_pad"), dict) else {}
        if reconnect and old == "running":
            self.apply_pad_loss(lost)
        if self.restricted and state == "idle" and old != "idle":
            # A play-once tile is visible only while that run exists.
            self.games = [g for g in self.games if g.get("approved") or g.get("shared_dev")]
            if self.page and not any(g.get("id") == self.page for g in self.games):
                self.to_home()
        if state == "launching" and old != "launching":
            # A launch begins (ours or anyone's): ask that the
            # game's window stay below ours until we're clear.
            self.raise_held = False
            self.sup.send(cmd="hold_raise")
        elif state not in GAME_FRONT:
            self.raise_held = False
        self.state = state
        self.state_known = True
        self.game = msg.get("game")
        if state != "paused" or old != "paused":
            # A Resume asked for under an earlier pause is no answer to this one.
            self.resume_pending = False
        if state != "paused":
            self.closing = False  # gone (or, from elsewhere, resumed)
            self.left_running = False
        elif old != "paused" and msg.get("pause_reason"):
            self.left_running = True  # a controller came or went
        # A reconnect can replace the paused game without an intervening idle event.
        if (self.confirm and self.confirm["cmd"] == "close"
                and not self.can_close(("game", self.confirm["id"]))):
            self.confirm = None
        if state in GAME_FRONT:
            # The toast timer stops during play. Don't replay an old level on Home.
            self.set_volume_toast()
            self.close_parent()
            self.clear_report()
            self.switch = None  # a game started meanwhile, from somewhere else
            self.pmenu = None
            self.support_open = False
            self.cancel_itch()
            self.itch_notice = ""
        elif old in GAME_FRONT:
            self.check_support()
        if state == "launching":
            # Ours, or started from elsewhere (a tool, the bench): either
            # way the starting screen names what the supervisor says.
            mine = self.starting and self.starting.get("game") == msg.get("game")
            self.begin_launch({} if mine else {"game": msg.get("game")})
        elif (state == "running" or (state == "paused" and old != "paused")
              or (state == "idle" and (event or old != "idle"))):
            # Idle from a status reply too, if it wasn't idle before (the
            # supervisor restarted mid-launch): kept, the next launch's
            # starting screen would show at once, its clock long run.
            # Idle to idle keeps it: a Play waiting on its clear frame.
            self.starting = None
        if state in GAME_FRONT:
            self.power_menu, self.power_ask = False, None  # the game took the screen back
            if self.screen == "pairing":
                # Resumed with Home, or a game started from elsewhere: the
                # screen goes (nothing pairs during a game). If no pad is
                # here, it's due again once the game's over.
                self.close_pairing("game")
                self.no_pad_armed = self.no_pad_armed or (self.pads_seen and not self.connected())
            elif self.screen == "audiopair":
                self.set_screen("home")
            elif self.screen == "order":
                self.close_order("game")
            elif self.screen == "padtest":
                self.close_padtest("game")
            self.picker = None
        if self.cancelling and state != "launching" and (event or state != old):
            # The cancelled launch is gone (or it got its first frame first,
            # and the quit closes it as Close game would).
            self.cancelling = False
        if state != old:
            self.pad_pause_sent = False
            self.update_notices()
        if state == "idle":
            self.game_pad_lost = False
        elif not event and self.slots_named(msg.get("slots")):
            # A status reply (we've just started, or the supervisor came
            # back): the game's slots say it had a pad, and if none is
            # connected it's gone, though we never saw it go. Otherwise a
            # launcher that restarted with the pairing screen up over the
            # paused game would leave it closed, and nothing scanning.
            self.game_pad_lost = True
        if state != "idle":
            self.launch_cmd = None
            self.launch_waiting = False
        elif event:
            self.launch_waiting = False  # it started and ended, or never started
        if self.lost_pad is not None and not reconnect:
            self.close_pairing("home")
            if state == "idle":
                self.no_pad_at = None  # start the library's grace again if no pad came back
        if state == "paused" and old != "paused" and msg.get("pause_reason") != "player_join":
            self.suspended()
        self.session_changed(msg)
        if reconnect and self.lost_pad is None:
            self.open_pairing("pad_lost", lost_pad=lost)
        if event:
            self.log("state", state=state)
        self.power_wait(old)
        if state == "idle" and self.switch:
            self.game_gone()
        self.sync_pairing()
        if self.pads_seen:
            self.note_no_pad()  # a silent pad counts in the library, not mid-game
        self.check_no_pad()
        self.maybe_install_pairing()
        if (old == "running") != (state == "running"):
            idle = self.idle_pause_at is not None and state == "paused" and not msg.get("pause_reason")
            self.left_running = self.left_running or idle
            self.idle_pause_at = None
            if not idle:
                self.idle_since = None
                if self.sleep != "awake" and self.powering != "suspend":
                    self.wake("game" if state in GAME_FRONT else "screens", None)
        self.check_sleep()
        if state == "idle" and old != "idle" and self.setup and self.screen not in (
                "install", "pairing", "setupwifi", "setuptv", "setup4k", "profile", "wifipass", "wifijoin", "hwbench"):
            self.setup_show()  # a game from elsewhere took the screen meanwhile
        self.check_setup()
        self.check_hwbench()

    def on_sup(self, msg):
        ev, rt = msg.get("event"), msg.get("reply_to")
        if ev == "game_activity":
            return self.game_activity("wayland")
        # Ignore older views while a lock is on its way. In particular, a
        # response queued before screen-off must never reopen adult access.
        if self.lock_pending:
            if rt == "parental_lock":
                self.lock_pending -= 1
            elif rt in ("library", "game", "status") or (msg.get("parental") or {}).get("unlocked"):
                # Consume even a cancelled PIN response so the next prompt
                # will receive its own reply rather than the previous one's.
                if self.parent_pending.get(rt):
                    self.parent_pending[rt].pop(0)
                return
        self.parent_policy(msg.get("parental"), msg.get("reason") if ev == "parental" else None)
        if ev == "itch" or isinstance(rt, str) and rt.startswith("itch_"):
            self.on_itch(msg)
        elif ev == "itch_detail":
            self.on_itch_detail(msg)
        elif isinstance(rt, str) and rt.startswith("parental_") and rt != "parental_play_once":
            self.parent_reply(msg)
        elif ev == "system_update" or isinstance(rt, str) and rt.startswith("update_"):
            self.update_message(msg)
        elif ev == "state":
            self.set_state(msg, True)
        elif ev == "pad_lost":
            slot = msg.get("slot")
            if self.lost_pad is None:  # older supervisors didn't include the cause in state
                who = f"Player {slot + 1}'s controller" if slot_of(slot) is not None else "A controller"
                text = f"{who} disconnected. Reconnect it, then resume."
                self.say(text)
                self.pad_toasts.add(text)
                self.pad_toasts.intersection_update([self.toast, *self.toast_queue])
            self.log("pad_lost_seen", slot=slot, why=msg.get("why"))
        elif ev == "display_loss_pause":  # the TV went off
            self.left_running = self.state == "paused"
        elif ev == "resume_failed":
            self.resume_pending = False
            self.sync_pairing()
            self.log("command_refused", cmd="resume", error=msg.get("error"))
        elif ev in ("terminated", "rejected"):
            self.on_ended(msg)
        elif ev == "loaded":
            # The runner has loaded the game; its window maps with its first
            # frame. Unless the supervisor holds it below ours, clear now,
            # while we're still in front (starting_shown).
            if self.starting is not None and self.state == "launching":
                self.starting["loaded"] = True
            self.log("loaded_seen", game=msg.get("game"))
        elif ev == "web_runtime":
            if self.starting and self.starting.get("game") == msg.get("game"):
                if msg.get("state") == "ready":
                    self.starting.pop("web_runtime", None)
                else:
                    self.starting["web_runtime"] = msg
        elif ev == "prepare_shaders":
            if self.starting and self.starting.get("game") == msg.get("game"):
                if msg.get("state") == "preparing_shaders":
                    if not self.starting.get("prepare_skipped"):
                        self.starting["prepare_shaders"] = msg
                else:
                    self.starting.pop("prepare_shaders", None)
        elif ev == "download":
            self.on_download(msg)
        elif ev == "update_check":
            self.on_update_check(msg)
        elif ev == "hardware_bench":
            self.on_hardware_bench_event(msg)
        elif rt in ("run_hardware_bench", "accept_hardware_bench"):
            self.on_hardware_bench_reply(rt, msg)
        elif ev == "hardware_changed":
            self.on_hardware_profile(msg.get("hardware"))
            self.refresh_library()
            self.check_hwbench()
        elif ev == "library_changed":
            self.refresh_library()
        elif ev == "profiles" or rt == "profiles":
            self.on_profiles(msg)
        elif rt in ("add_profile", "edit_profile", "set_profile", "delete_profile"):
            self.on_profile_reply(rt, msg)
        elif ev == "saved":
            self.on_saved(msg)
        elif rt == "status" and msg.get("ok"):
            self.report_policy_known = True
            self.on_hardware_profile(msg.get("hardware"))
            self.set_state(msg, False)
            if "update" in msg:
                self.update_message(msg)
        elif rt == "library":
            self.on_library(msg)
        elif rt == "game":
            self.on_game(msg)
        elif rt == "storage":
            if msg.get("ok"):
                self.storage = msg
                self.check_storage()
        elif rt in ("download", "remove", "clear_save", "clear_shared_save", "clear_data", "set_internet",
                    "set_performance_mode", "check_update", "update", "set_channel"):
            self.on_done(msg)
        elif rt == "set_default_channel":
            self.on_default_channel(msg)
        elif rt == "hold_raise":
            self.raise_held = bool(msg.get("ok")) and self.state == "launching"
            if not msg.get("ok"):
                self.log("command_refused", cmd=rt, error=msg.get("error"))
        elif rt in ("home", "resume") and not msg.get("ok"):
            # A race with couchmix-input, which sends these too: nothing for
            # the player to act on. A refused Resume leaves the game paused,
            # so the menu comes back.
            self.log("command_refused", cmd=rt, error=msg.get("error"))
            if rt == "home" and self.idle_pause_at is not None:
                self.idle_pause_failed(self.idle_pause_at)
            if rt == "resume":
                self.resume_pending = False
                self.sync_pairing()
                if self.lost_pad is not None:
                    self.say("Couldn’t resume the game. Try again.")
        elif rt == "quit" and not msg.get("ok") and self.switch and self.state == "idle":
            self.game_gone()  # already
        elif rt == "quit" and not msg.get("ok") and (self.closing or self.state == "idle"):
            # Close game with nothing to close: it had already gone, and
            # its idle is here or on the way. Not news.
            self.closing = False
            self.log("command_refused", cmd=rt, error=msg.get("error"))
        elif rt in ("assign_player", "dismiss_pad_join") and not msg.get("ok"):
            if self.session_grid:
                self.session_grid.sending, self.session_grid.fading = None, False
                self.say("Couldn’t skip this controller. Try again." if rt == "dismiss_pad_join" else
                         "Couldn’t join. Check the controller and try again.")
                self.sup.send(cmd="status")
        elif rt in ("launch", "parental_play_once") and not msg.get("ok"):
            self.launch_failed()
            if self.session_grid and self.session_grid.mode == "launch":
                if msg.get("error") == "pads_changed":
                    self.session_grid.locked.clear()
                    self.refresh_players()
                    self.say("Controllers changed. Choose your players again.")
                    return
                self.set_screen(self.session_grid.back)
            if rt == "parental_play_once":
                if msg.get("error") == "pads_changed":
                    # The supervisor kept the grant for a picker retry, but
                    # a solo launch has no picker to retry or cancel from.
                    self.sup.send(cmd="parental_end")
                self.say("Couldn’t start that release. Ask a parent to review it again.")
            elif msg.get("reason"):
                # A refusal with a reason was broadcast as "rejected" first,
                # and that says it better than the bare detail would.
                self.log("launch_refused", reason=msg.get("reason"), detail=msg.get("detail"))
            else:
                detail = string(msg.get("detail"))
                self.say(safe(lib.sentence(detail) if detail else msg.get("error") or "That game didn't start.", 200))
        elif rt and not msg.get("ok") and rt not in ("library", "reset_failures", "refocus"):
            reason = string(msg.get("reason"))
            self.say(safe(msg.get("detail") or msg.get("error") or REASONS.get(reason, reason)
                          or "That didn't work.", 200))

    def on_ended(self, msg):
        reason = string(msg.get("reason"))
        if reason == "repeated_failures" and string(msg.get("game")):
            self.blocked.add(msg["game"])
            text = f"{self.title_of(msg)} keeps failing. Choose Play anyway to try again."
        else:
            text = f"{self.title_of(msg)} {REASONS.get(reason, reason or 'stopped')}."
        if reason not in QUIET_ENDS and not self.report_failure(msg, text):
            if reason == "data_too_large" and msg.get("game"):
                text += " Open Details in Game info and choose Clear downloaded data to free space."
            if msg.get("detail") and reason not in ("web_runtime_offline", "repeated_failures"):
                text += f" ({safe(msg['detail'], 120)})"
            self.say(text)
        if msg.get("event") == "rejected":
            self.launch_failed()
        self.refresh_library()

    def on_library(self, msg):
        if not msg.get("ok"):
            return
        self.itch_capabilities(msg)
        first = not self.has_library
        self.has_library = True
        if msg.get("default_channel") in lib.CHANNELS:
            self.default_channel = msg["default_channel"]
        if first:
            self.refresh_details()
        games = msg.get("games")
        self.games = lib.sort_games([g for g in dicts(games) if string(g.get("id"))])
        if isinstance(msg.get("downloads"), dict):
            updated = {}
            for gid, event in msg["downloads"].items():
                if isinstance(gid, str) and isinstance(event, dict):
                    updated[gid] = clean_download(event, gid)
            self.downloads = updated
        for g in self.games:
            self.sync_download(g)
        self.place_arrived()
        if self.restricted and self.page and not any(g.get("id") == self.page for g in self.games):
            self.to_home()
        if self.unlocked and not self.pin and not self.review and self.at_screens():
            for g in self.games:
                old = self.renew.get(g["id"])
                if old and not g.get("approved") and g.get("state") == "installed":
                    self.renew.pop(g["id"])
                    self.open_review("renew", game=g, previous=old)
                    break

    def sync_download(self, rec):
        """Recover downloads in progress when the launcher connects mid-install."""
        gid = rec.get("id")
        dl = rec.get("download")
        if not isinstance(dl, dict) or dl.get("state") not in (*lib.ACTIVE, "failed", "interrupted"):
            return
        if gid not in self.downloads:
            self.downloads[gid] = clean_download(dl, gid)

    def on_game(self, msg):
        rec = msg.get("game")
        gid = string(msg.get("id")) or (string(rec.get("id")) if isinstance(rec, dict) else None)
        request_id = msg.get("request_id")
        if request_id is not None and (type(request_id) is not int or request_id != self.page_request):
            return
        asked = self.replied("game", gid)
        if asked and asked.startswith("itch:"):
            if self.page != asked or self.screen != "game" or request_id is None:
                return
            if msg.get("ok") and isinstance(rec, dict) and rec.get("id") == asked:
                self.sync_download(rec)
                self.page_rec = rec
                return
        generation = msg.get("catalog_generation")
        if type(generation) is int and generation < self.catalog_generation:
            return
        if self.page and asked == self.page and self.screen == "game":
            if (msg.get("ok") and isinstance(rec, dict) and rec.get("id") == self.page
                    and request_id is not None and type(generation) is int):
                self.catalog_generation = generation
                self.set_support(msg.get("support"))
            else:
                self.clear_support()
        if not msg.get("ok"):
            if msg.get("error") == "parent_required" and asked:
                if asked == self.page:
                    self.to_home()
                self.forget_game(asked)
                return
            if msg.get("error") == "no_such_game" and asked:
                was_open = self.page == asked
                self.forget_game(asked)
                if was_open:
                    self.say("That game isn't in the library anymore.")
                return
            if self.page and asked == self.page and self.screen == "game":
                self.page_rec["preview_error"] = safe(msg.get("detail") or "Couldn't load the game details.", 200)
                self.say(safe(msg.get("detail") or "Couldn't load the game details.", 200))
            return
        if not isinstance(rec, dict):
            return
        self.apply_game(rec)

    def apply_game(self, rec):
        gid = string(rec.get("id"))
        if not gid:
            return
        self.sync_download(rec)
        if rec.get("default_channel") in lib.CHANNELS:
            self.default_channel = rec["default_channel"]
        if gid == self.page:
            self.page_rec = rec
        if self.confirm and self.confirm.get("cmd") == "remove" and self.confirm.get("id") == gid:
            self.confirm["rec"] = rec
        for game in self.games:
            if game.get("id") == gid:
                if "update_needed" in rec and "update" not in rec:
                    # An offline summary carries the badge flag alone. Discard older live details.
                    game.pop("update", None)
                game.update(rec)

    def forget_game(self, gid):
        self.games = [game for game in self.games if game.get("id") != gid]
        self.downloads.pop(gid, None)
        if self.page == gid:
            self.close_game()

    def update_game_fields(self, gid, **fields):
        for game in self.games + ([self.page_rec] if self.page_rec else []):
            if game.get("id") == gid:
                game.update(fields)

    def on_update_check(self, msg):
        gid = string(msg.get("id"))
        if not gid:
            return
        upd = msg.get("update") if isinstance(msg.get("update"), dict) else None
        self.update_game_fields(gid, update=upd, update_needed=bool(upd and upd.get("state") == "available"))

    def on_done(self, msg):
        """A reply to a command on a game: from its tile or Game info."""
        cmd = msg["reply_to"]
        gid = self.replied(cmd, string(msg.get("id")))
        if gid and gid.startswith("itch:") and cmd == "check_update":
            if msg.get("request_id") != self.page_request or gid != self.page or self.restricted:
                return
            if msg.get("ok") and isinstance(msg.get("game"), dict) and msg["game"].get("id") == gid:
                self.page_rec = msg["game"]
            else:
                self.say(error_message(msg))
            return
        if not msg.get("ok"):
            if gid and msg.get("error") == "no_such_game":
                self.forget_game(gid)
            self.say(lib.command_error(msg, self.other_game))
            self.log("command_refused", cmd=cmd, id=gid, error=msg.get("error"), detail=msg.get("detail"))
            return
        if cmd in ("download", "update"):
            return  # The download events carry the outcome.
        if cmd == "check_update" and isinstance(msg.get("game"), dict):
            self.apply_game(msg["game"])
            return
        rec = self.game_rec(gid) if gid else None
        name = lib.display_name(rec) if rec else "the game"
        if cmd == "remove":
            kept = " Its save data is kept." if msg.get("save_kept") else ""
            self.forget_game(gid)
            self.say(f"Uninstalled {name}.{kept}")
        elif cmd == "clear_shared_save":
            self.update_game_fields(gid, has_shared_save=False, shared_save_bytes=0)
            self.say("Shared data cleared.")
        elif cmd == "clear_save":
            self.update_game_fields(gid, has_save=False, save={"state": "cleared"})
            self.say("Save data cleared.")
        elif cmd == "set_internet" and isinstance(msg.get("internet"), bool):
            self.update_game_fields(gid, internet=msg["internet"])
        elif cmd == "set_performance_mode" and isinstance(msg.get("performance_mode"), bool):
            fields = {"performance_mode": msg["performance_mode"]}
            if msg["performance_mode"]:
                fields["suggest_performance_mode"] = False
            self.update_game_fields(gid, **fields)
        elif cmd == "clear_data":
            self.update_game_fields(gid, data_bytes=0, has_data=False)
            self.say("Downloaded data cleared.")
        elif cmd == "set_channel" and gid:
            fields = {k: msg[k] for k in ("channel", "channel_override", "default_channel")
                      if k in msg and (msg[k] in lib.CHANNELS or k == "channel_override" and msg[k] is None)}
            self.update_game_fields(gid, **fields)
            if fields.get("default_channel"):
                self.default_channel = fields["default_channel"]
            if gid == self.page:
                # On to what the new channel offers, once the page has it:
                # its Install or Update, if there's one.
                installed = lib.state_of(self.page_rec or {}, self.downloads.get(gid)) == "installed"
                self.page_sel = "update" if installed else "download"
        self.refresh_library()

    def on_download(self, msg):
        gid = string(msg.get("id"))
        if not gid:
            return
        if self.restricted:
            return
        if self.unlocked and msg.get("renew_approval"):
            previous = msg.get("previous_notes") or (self.game_rec(gid) or {}).get("content_notes")
            self.renew[gid] = {"content_notes": previous}
        msg = clean_download(msg, gid)
        st = msg["state"]
        prev = self.downloads.get(gid)
        self.downloads[gid] = msg
        if prev and prev.get("state") == st:
            return
        if gid == self.page:
            self.clear_support()
            if gid.startswith("itch:") and st == "installed":
                self.page_sel, self.page_idx = "play", 0
        err = msg["error"] or {}
        self.log("download_seen", id=gid, state=st, got=msg.get("got"), total=msg.get("total"),
                 error=err.get("kind"))
        if st in ("failed", "interrupted") and self.page == gid and self.screen == "game":
            self.log("error_shown", id=gid, error=err.get("kind") or st)
            self.say(safe(err.get("detail") or lib.error_sentence(err), 200))
        if st in ("installed", "up_to_date", "failed", "cancelled", "interrupted"):
            self.refresh_library()
            if not (self.screen == "game" and self.page == gid):
                name = self.name_of(gid)
                updating = bool(msg.get("updating"))
                if st == "up_to_date":
                    self.say(f"{name} is up to date.")
                elif st == "installed":
                    self.say(f"Updated {name}." if updating else f"{name} is ready to play.")
                elif err.get("kind") == "no_space":
                    self.say(f"{name} didn't {'update' if updating else 'download'}: there isn't enough free space.")
                elif st != "cancelled":
                    self.say(f"{name} didn't {'update' if updating else 'download'}.")

    def on_saved(self, msg):
        gid = msg.get("game")
        self.log("save_seen", id=gid)
        if isinstance(msg.get("profiles"), list) and self.profile in msg["profiles"]:
            self.update_game_fields(gid, has_save=True, save={"state": "saved", "last_saved": time.time()})
        if msg.get("shared") is True:
            self.update_game_fields(gid, has_shared_save=True)

    # ── what the screens show (read by backend.py after every change) ──
    def tile(self, key, rec):
        """One tile for Home or All games. A game's badge shows its install,
        update or suspended state. The full label is read aloud and the brief
        label is drawn on the tile. Progress is a fraction, -1 for an unknown
        total, or -2 when idle."""
        t = {"key": ":".join(key), "kind": key[0], "name": "", "badge": "", "brief": "", "tone": "text",
             "icon": "", "progress": -2.0, "cover": {}}
        if key[0] == "game":
            dl = self.downloads.get(key[1])
            st = lib.state_of(rec, dl)
            art = cover_view(key[1], rec.get("cover_file"))
            t.update(name=safe(lib.display_name(rec), 120), cover=art)
            if st == "downloading":
                status = lib.row_status(dl)
                frac, _ = lib.progress(dl)
                t.update(badge=status, tone="sky", icon="busy",
                         progress=-1.0 if frac is None else float(frac))
            elif st == "installed" and lib.failed_update(dl):
                t.update(badge="Update failed", brief="Failed", tone="coral", icon="bad")
            elif st == "installed" and lib.hardware_incompatible(rec):
                t.update(badge="Can't run", brief="Can't run", tone="coral", icon="bad")
            elif st == "installed" and (rec.get("update_needed") or lib.update_info(rec).get("state") == "available"):
                t.update(badge="Update available", brief="Update", tone="sky", icon="busy")
            elif st == "not_installed":
                if lib.hardware_incompatible(rec):
                    t.update(badge="Can't run", brief="Can't run", tone="coral", icon="bad")
                else:
                    t.update(badge="Not installed", tone="muted", icon="busy")
            elif st == "failed":
                t.update(badge="Download failed", brief="Failed", tone="coral", icon="bad")
            elif st == "unplayable":
                reason = (rec.get("unplayable") or {}).get("reason")
                if reason in ("hardware_memory", "hardware_graphics"):
                    t.update(badge="Can't run", brief="Can't run", tone="coral", icon="bad")
                else:
                    t.update(badge="Can't be played", brief="Can't play", tone="coral", icon="bad")
        elif key[0] == "all":
            t.update(name="All games")
        elif key[0] == "devmode":
            t.update(name="Pair a laptop")
        elif key[0] == "repo":
            t.update(name="Add owner/repo")
        elif key[0] == "search":
            t.update(name="Search catalog")
        if key == self.paused_key() and not self.resume_locked:
            # Closing once Close game (or a switch) has sent its quit, until
            # the game's gone.
            if self.quitting():
                words = "Closing..."
            else:
                words = "Suspended"
            t.update(badge=words, brief=words, tone="text", icon="pause", progress=-2.0)
        return t

    def tile_hint(self, entry, name=None, *, allow_info=True):
        """Describe what confirm, X (Close) and Start (Game info) do on this tile."""
        key, rec = entry
        if name is None:
            name = safe(lib.display_name(rec), 120) if key[0] == "game" else self.tile(key, rec)["name"]
        layout = self.pad_layout()
        hint = {"button": self.glyph("A", layout), "label": name}
        if key[0] == "all":
            hint["label"] = "Open library"
        elif key[0] == "game":
            if not allow_info:
                verb = "View"
            elif key == self.paused_key() and not self.resume_locked:
                if self.quitting():
                    return {}
                verb = "Resume"
            elif lib.state_of(rec, self.downloads.get(key[1])) == "installed" and key[1] not in self.blocked:
                verb = "Play"
            else:
                verb = "View"
            hint["label"] = f"{verb} {name}"
            if allow_info and self.can_close(key):
                hint["close"] = self.glyph("X", layout)
            if allow_info and verb != "View":
                hint["info"] = PAD_LABELS.get(layout, PAD_LABELS["xbox"])["start"]
        return hint

    def all_tiles(self):
        return [self.tile(k, rec) for k, rec in self.all_items()]

    def all_view(self):
        active = self.screen == "all"
        items = self.all_items()
        focus = self.all_index(items)
        hint = self.tile_hint(items[focus]) if active and items else {}
        return {"focus": focus, "row": self.all_first_row() if active else self.all_row,
                "ring": active, "hint": hint}

    def theme_view(self):
        mode = self.background
        if mode == "auto":
            mode = "light" if 5 <= self.local_hour < 19 else "dark"
        return {**THEMES[mode], "wallpaper": self.wallpaper, "strength": self.wallpaper_strength}

    def header_view(self):
        """The active player badge, or the startup monogram until profiles arrive."""
        p = self.current()
        # The first-time setup: "Step 2 of 4" where the buttons are. The
        # zone: the clock is drawn again as soon as it changes.
        step = {"pads": len(self.connected())}
        if self.setup:
            step["setup"] = True
            step_label = self.step_text()
            if step_label:
                step["step"] = step_label
        if self.controls:
            step.update(restricted=self.restricted, unlocked=self.unlocked)
        if self.itch_notice and not self.restricted:
            step["itchNotice"] = self.itch_notice
        if self.browsing_tabs:
            step["tabFocus"] = self.bar
        if self.screen == "settings" and self.section() == "controllers" and self.bar == "controllers":
            step["tab"] = "controllers"
        if self.tz.get("zone"):
            step["zone"] = self.tz["zone"]
        bat = self.sys.get("battery")
        if bat:
            step["battery"] = bat
        if not p:
            return {"initial": PROFILE_INITIAL, **step}
        badge = prof.avatar(p)
        del badge["name"]
        return {**badge, **step}

    def pmenu_view(self):
        """Profile grid contents and controller focus."""
        if not self.pmenu or self.screen != "home" or not self.at_screens():
            return {}
        rows = [{"kind": "guest" if p["id"] == prof.GUEST else "profile", "label": p["name"],
                 "check": p["id"] == self.profile, "art": prof.avatar(p)["art"]} for p in self.people()]
        if len(self.profiles) < prof.MAX and not self.restricted:
            rows.append({"kind": "add", "label": "Add profile", "check": False})
        form = self.pmenu.get("form")
        kb = form.kb if form else None
        k = kb.focused() if kb else None
        return {"editRow": min(self.pmenu.get("editRow", 0), 2 if self.profile_deletable() else 1),
                "editor": self.pmenu.get("editor", ""), "avatars": list(prof.AVATARS),
                "columns": prof.GRID_COLUMNS, "art": prof.avatar(self.current())["art"],
                "cursor": form.avatar_cursor if form else 0, "keyRow": k.row if k else (-1 if kb else 0),
                "keyCol": k.col if k else -1,
                "before": kb.before() if kb else "", "after": kb.after() if kb else "",
                "note": (form.error or ("Saving…" if form.pending is not None else "")) if form else "",
                "shiftMode": kb.shift_mode if kb else osk.SHIFT_OFF,
                "deletable": self.profile_deletable(), "guest": self.profile == prof.GUEST,
                "rows": rows, "focus": self.pmenu["idx"], "section": self.pmenu["section"],
                "inside": self.pmenu["inside"], "player": self.profile_name(self.profile)}

    def whos_view(self):
        """Who's playing: every player's avatar, the focused one."""
        if self.screen != "whos" or not self.whos:
            return {}
        people = self.people()
        return {"title": WHOS_TITLE, "focus": max(0, min(self.whos["idx"], len(people) - 1)),
                "profiles": [prof.avatar(p) for p in people]}

    def pform_view(self):
        """Add profile, or the setup's Who's playing: the name (as kb_view
        has the address), the avatar preview and current focus."""
        f = self.pform
        if self.screen != "profile" or not f:
            return {}
        kb, k = f.kb, f.kb.focused() if f.area == "keys" else None
        if f.pending:
            note, tone = "Saving..." if f.pid else "Adding...", "busy"
        elif f.error:
            note, tone = f.error, "bad"
        else:
            note, tone = "", "dim"
        return {"title": "Who's playing?" if f.setup else "Add profile",
                "line": "Choose a name and avatar.",
                "avatars": list(prof.AVATARS) if f.area == "avatars" else [],
                "avatarCursor": f.avatar_cursor, "avatarColumns": prof.AVATAR_COLUMNS,
                "text": kb.text, "before": kb.before(),
                "shiftMode": kb.shift_mode, "area": f.area,
                "row": k.row if k else -1, "col": k.col if k else 0,
                "note": note, "tone": tone, "hints": self.kb_hints("Done"),
                "avatar": {"art": prof.AVATARS[f.avatar]}}

    def page_status_view(self):
        """Game info's state line and progress, apart from the rest of
        the page: they change with every download event, the rest seldom.
        icon is the tile's badge's (busy, bad, pause) or ""."""
        if self.screen != "game" or not self.page:
            return {}
        if ("game", self.page) == self.paused_key() and not self.resume_locked:
            if not self.page_details:
                return {}  # Resume already shows the game's state on the overview.
            return {"tone": "accent", "status": "Suspended.", "icon": "pause",
                    "detail": "", "progress": -2.0}
        rec, dl = self.page_rec or {"id": self.page}, self.downloads.get(self.page)
        st = lib.state_of(rec, dl)
        if self.page in self.blocked and st == "installed":
            return {"tone": "bad", "status": "It kept failing, so it was blocked. Play anyway tries again.",
                    "icon": "bad", "detail": "", "progress": -2.0}
        tone, sentence, detail, frac = lib.status(rec, dl)
        if not self.page_details:
            # The primary button already says Play or Install. Keep problems
            # and live progress here, with diagnostic text in Details.
            detail = None
            if tone == "ok" or (tone == "dim" and rec.get("installable") is not False):
                sentence = ""
            elif st == "downloading" and dl:
                sentence = "Getting ready to play…" if dl.get("state") == "web_runtime" else lib.row_status(dl)
            elif tone == "accent":
                older = lib.downgrade_words(rec, lib.update_info(rec))
                sentence = "Older release available." if older else "Update available."
            elif tone == "dim" and rec.get("latest_prerelease_tag") and rec.get("release_status") != "unsupported_arch":
                sentence = "Only a pre-release is available. See Details."
            elif tone == "bad" and lib.hardware_incompatible(rec) and lib.update_info(rec).get("state") == "available":
                sentence = f"{sentence} An update is available."
        if not self.restricted and self.page.startswith("itch:") and rec.get("itch_note") and frac is None:
            detail = rec["itch_note"]
        icon = {"busy": "busy", "bad": "bad"}.get(tone, "")
        return {"tone": tone, "status": safe(sentence, 300), "icon": icon, "detail": safe(detail or "", 300),
                "progress": -2.0 if frac is None else float(frac)}

    def page_view(self):
        """Game info: the name, the cover, the facts the record has (a fact
        it doesn't have, or that isn't known until the game is downloaded,
        is left out), the notes, and the buttons."""
        if self.screen != "game" or not self.page:
            return {}
        rec = self.page_rec or {"id": self.page}
        dl = self.downloads.get(self.page)
        missing = (lib.NOT_PROVIDED, lib.NOT_KNOWN, None, "")
        repo, subtitle = "", "Local Dev"
        if self.page.startswith("github:"):
            target = self.page.removeprefix("github:")
            repo, _, slug = target.rpartition("/")
            subtitle = repo if slug == repo.rsplit("/", 1)[-1] else target
        installed = (rec.get("tag") or rec.get("version")) if rec.get("state") == "installed" else None
        latest = rec.get("latest_tag") or rec.get("release_tag")
        pre = " (Pre-release)"
        facts = [("Installed release", f"{installed}{pre}" if installed and rec.get("prerelease") is True else installed),
                 ("Latest release", None if latest == installed else
                  f"{latest}{pre}" if latest and rec.get("latest_prerelease") is True else latest),
                 ("Pre-release available", lib.prerelease_available(rec)),
                 ("Release channel", lib.channel_text(rec)),
                 ("Size", lib.size_text(rec, dl)), ("Players", lib.players_text(rec)),
                 ("Requirements", lib.hardware_requirements_fact(rec)),
                 ("Played", lib.playtime_text(rec)), ("Last played", lib.last_played_text(rec)),
                 ("Save data", "Not kept for Guest" if self.profile == prof.GUEST and rec.get("state") == "installed"
                  else lib.save_fact(rec))]
        listing = ""
        if self.page.startswith("itch:"):
            project = rec.get("project")
            url = destination(project)
            prefix = "itch.io · Unlisted project" if rec.get("direct") else "itch.io"
            subtitle = f"{prefix} · {url[8:]}" if url else prefix
            listing = subtitle if not self.restricted else ""
            if installed:
                edition = "Demo" if rec.get("edition") == "demo" else "Full game"
                facts.insert(0, ("Installed edition", edition))
                facts.insert(1, ("Platform", rec.get("target")))
            elif rec.get("price") and "buy" in rec.get("itch_actions", []):
                facts.insert(0, ("itch.io price", rec["price"]))
                if listing:
                    listing += f" · {rec['price']}"
            if rec.get("direct") and not self.restricted:
                facts.insert(0, ("Project", "Unlisted · Check the creator before continuing."))
                listing += " · Check the creator before continuing."
        if self.restricted:
            if not rec.get("shared_dev"):
                repo = subtitle = ""
            facts = [f for f in facts if f[0] not in ("Latest release", "Pre-release available", "Release channel")]
        online = rec.get("child_internet") if self.restricted else rec.get("internet")
        if self.page.startswith("itch:") and not installed and isinstance(online, bool):
            facts.append(("Requests internet", "Yes" if online else "No"))
        elif isinstance(online, bool):
            facts.append(("Internet", "Allowed" if online else "Blocked"))
        if not self.restricted and rec.get("state") == "installed" and isinstance(rec.get("performance_mode"), bool):
            facts.append(("Performance mode", "On" if rec["performance_mode"] else "Off"))
        if rec.get("shared_save_bytes"):
            facts.append(("Shared data", lib.fmt_size(rec["shared_save_bytes"])))
        if rec.get("data_bytes"):
            facts.append(("Downloads", lib.fmt_size(rec["data_bytes"])))
        acts = self.page_actions()
        page_notes = [safe(n, 300) for n in lib.notes(rec, include_hardware=False)]
        # Mark the short facts shown alongside the title. Keep their display
        # strings here along with the other rows, independent of the layout.
        highlights = {"Size": "storage", "Players": "pad", "Played": "clock"}
        rows = []
        for label, value in facts:
            if value not in missing:
                row = {"label": label, "value": safe(value, 300)}
                if label in highlights:
                    row["icon"] = highlights[label]
                rows.append(row)
        focus = self.page_index(acts)
        action_note = (REPORT_DETAIL + ". Details at couchmix.gg/privacy."
                       if self.page_details and 0 <= focus < len(acts) and acts[focus][1] == "report" else "")
        return {
            "name": safe(lib.display_name(rec), 200), "cover": cover_view(self.page, rec.get("cover_file")),
            "subtitle": safe(subtitle), "disclosure": ONLINE_NOTE if online and rec.get("multi_profile") else "",
            "qr": repo_qr(repo) if self.page_details and repo and repo.isascii() and len(repo) <= 140 else {},
            "description": safe(rec.get("description") or "", 2000).strip(),
            "listing": safe(listing), "details": self.page_details, "back": self.glyph("B"),
            "facts": rows,
            "detailPage": self.detail_page, "previous": self.glyph("LB"), "next": self.glyph("RB"),
            "notes": page_notes,
            "hardwareNote": safe(" ".join(lib.hardware_warnings(rec, allow_performance_mode=not self.restricted)), 300),
            "hardwareTone": lib.hardware_tone(rec),
            "actionNote": action_note,
            "actions": [a[0] for a in acts], "commands": [a[1] for a in acts], "focus": focus,
        }

    @staticmethod
    def player(slot):
        """A pad's player, as Settings and the pairing screen say it after
        its name ("Pro Controller · Player 1"), so a long name is cut short
        before it, not the number: "" before it has one."""
        return f"Player {slot + 1}" if slot is not None else ""

    def pairing_view(self):
        """The pairing screen: what to do, and
        every pad, by player number: those connected (ticked), then those
        couchmix-bt is pairing that couchmix-input hasn't listed yet. Under
        them, a last line that says it's looking, or what's wrong."""
        if self.screen != "pairing":
            return {}
        rows, listed = [], set()
        for p in sorted(self.pads, key=lambda p: (slot_of(p.get("slot")) is None, p.get("slot") or 0)):
            listed.add(p["key"].lower())
            silent = bool(p.get("silent"))
            rows.append({"label": safe(p.get("name") or "Controller", 60), "player": self.player(slot_of(p.get("slot"))),
                         "status": "Not responding" if silent else "", "tone": "bad" if silent else "ok"})
        for address, p in sorted(self.pair_pads.items(), key=lambda kv: kv[1]["n"]):
            if address.lower() in listed:
                continue
            status, tone = {"pairing": ("Pairing...", "busy"), "connecting": ("Connecting...", "busy"),
                            "connected": ("Connecting...", "busy"),
                            "failed": ("Didn't pair: hold its pairing button again", "bad")}[p["state"]]
            rows.append({"label": p["name"], "player": "", "status": status, "tone": tone})
        line = PAIR_LINE
        if not self.bt.up:
            status, tone = "Bluetooth isn't running, so nothing can pair. It starts again by itself.", "bad"
        elif self.bt_adapter_present is False:
            line = "Plug in a controller with a USB data cable or use its USB receiver."
            status, tone = "Waiting for a Bluetooth adapter", "bad"
        elif self.pair_session and self.pair_session.get("discovery_failed"):
            status, tone = "Bluetooth scan failed. Trying again...", "bad"
        elif self.pair_error:
            status, tone = self.pair_error, "bad"
        else:
            # Holding Pair on an already bonded 8BitDo starts a fresh pairing.
            # Keep Settings > Pair and first setup focused on adding a pad.
            if not rows and self.pair_return == "home" and any(p.get("paired") for p in self.bt_pads):
                line = RECONNECT_LINE
            status, tone = "Looking for controllers", "busy"
        view = {"title": PAIR_TITLE, "line": line, "pads": rows[:PAIR_ROWS], "status": status, "tone": tone,
                "active": self.pair_session is not None,
                "done": "Next" if self.setup_first_step() or self.pair_return == "install" else "Done"}
        if self.lost_pad is not None:
            player = self.player(slot_of(self.lost_pad.get("slot")))
            view.update(overlay=True, done="Resume", ready=self.can_resume_play(),
                        confirm=self.glyph("A"), back=self.glyph("B"))
            if self.lost_pad_present():
                view.update(title=f"{player} is back" if player else "Controller connected",
                            line="Resume when you’re ready.", status="", tone="ok")
            else:
                view["title"] = f"Reconnect {player}’s controller" if player else "Reconnect a controller"
                if not self.bt.up or self.bt_adapter_present is False:
                    view["line"] = "Plug in a controller with a USB data cable or use its USB receiver."
                elif self.lost_pad_present(allow_silent=True):
                    view.update(line="Press a button on your controller or turn it back on.", status="")
                elif any(p.get("paired") and p["address"].lower() == (string(self.lost_pad.get("key")) or "").lower()
                         for p in self.bt_pads):
                    view["line"] = RECONNECT_LINE
                else:
                    view["line"] = ("Turn it back on or plug it in with a USB cable. "
                                    "To pair a new controller, hold its pairing button.")
        return view

    def dialog_view(self):
        """The dialog on screen: its question, a line on what it means,
        its two buttons (yes, the action, drawn at the left; no, Cancel or
        what stands for it, at the right) and which has the focus."""
        d = self.dialog_words()
        if d:
            d["focus"] = self.dialog_focus()
        return d

    def guests_playing(self):
        """For each player in the suspended game, whether they're a Guest."""
        return self.session_guests or [self.profile == prof.GUEST]

    def closes_words(self, paused, how="closed first", note=""):
        """What becomes of the suspended game. Guests lose their progress."""
        guests = self.guests_playing()
        return (f"{paused} is {'' if all(guests) else 'saved and '}{how}."
                + (" Guest progress isn't saved." if any(guests) else note))

    def dialog_words(self):
        if self.prompt:
            who = safe(self.prompt.get("name") or self.prompt.get("address") or "A controller", 60)
            if self.prompt.get("request") == "confirmation":
                return {"kind": "prompt", "title": f"Pair {who}?", "body": "", "yes": "Pair", "no": "Cancel"}
            return {"kind": "prompt", "title": f"Let {who} connect?", "body": "", "yes": "Connect", "no": "Cancel"}
        if self.devpair_shown():
            return self.devpair_words()  # a computer asking to pair (devmode.py)
        if self.power_ask or self.trial_shown():
            return self.system_dialog()
        if self.confirm and self.at_screens() and self.confirm["cmd"] in ("update_apply", "update_rollback"):
            return self.update_dialog(self.confirm["cmd"])
        if self.confirm and self.at_screens() and self.confirm["cmd"] in ("install", "repair"):
            return self.install_dialog(self.confirm)
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "close":
            c = self.confirm
            paused = "The paused game" if c["name"] == "the paused game" else c["name"]
            return {"kind": "confirm", "title": safe(f"Close {c['name']}?", 300),
                    "body": safe(self.closes_words(paused, "closed"), 400),
                    "yes": "Close game", "no": "Cancel"}
        if self.confirm and self.at_screens() and self.confirm["cmd"] in ("switch", "profile_switch"):
            c = self.confirm
            paused = "The paused game" if c["paused"] == "the paused game" else c["paused"]
            if c["cmd"] == "profile_switch":
                who = safe((self.current() or {}).get("name") or "this profile", 40)
                saved = " Each player keeps their own save." if self.session_guests else f" Its save stays with {who}."
                return {"kind": "confirm", "title": safe(f"Close {c['paused']} and switch to {c['name']}?", 300),
                        "body": safe(self.closes_words(paused, note=saved), 400),
                        "yes": "Close and switch", "no": "Cancel"}
            return {"kind": "confirm", "title": safe(f"Close {c['paused']} and start {c['name']}?", 300),
                    "body": safe(self.closes_words(paused, note=" One game runs at a time."), 400),
                    "yes": "Close and start", "no": "Cancel"}
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "delete_profile":
            name = self.confirm["name"]
            return {"kind": "confirm", "title": safe(f"Delete {name} and {name}'s saves?", 300),
                    "body": ("Their playtime and recent games go too. This can't be undone. "
                             "Shared leaderboards may keep their name until you choose Clear shared data in each game."),
                    "yes": "Delete", "no": "Cancel"}
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "forget_net":
            return self.forget_net_words(self.confirm)
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "devmode_off":
            return self.devmode_off_words()
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "forget":
            return {"kind": "confirm", "title": safe(f"Forget {self.confirm['name']}?", 300),
                    "body": ("To use it again, pair it again." if self.confirm.get("audio")
                             else "To play with it again, pair it again."), "yes": "Forget", "no": "Cancel"}
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "remove":
            c = self.confirm
            rec = {**(c.get("rec") or {}), "name": c["name"]}
            title, body, yes = lib.remove_words(rec)
            return {"kind": "confirm", "title": safe(title, 300), "body": safe(body, 400), "yes": yes, "no": "Cancel"}
        if self.confirm and self.at_screens():
            title, body, yes = lib.CONFIRM[self.confirm["cmd"]]
            return {"kind": "confirm", "title": safe(title.format(name=self.confirm["name"]), 300),
                    "body": body, "yes": yes, "no": "Cancel"}
        if self.itch_flow and self.at_screens():
            return self.itch_dialog()
        if self.support_open and self.at_screens():
            return {"kind": "support", "title": safe(lib.display_name(self.page_rec), 256),
                    "host": self.page_support["host"], "qr": self.page_support["qr"]}
        report = self.current_report()
        if report:
            return self.report_dialog(report)
        return {}

    def pad_layout(self):
        """What the buttons of the pad in use say (couchmix-input's
        layout): the pad pressed last, else player 1's."""
        pads = [p for p in self.pads if p.get("key") == self.last_pad] or self.numbered() or self.pads
        layout = pads[0].get("layout") if pads else None
        return layout if isinstance(layout, str) else "xbox"

    def glyph(self, label, layout=None):
        # Input maps the A and B actions to the printed labels on Nintendo pads.
        layout = layout or self.pad_layout()
        if label in ("LB", "RB"):
            return PAD_LABELS.get(layout, PAD_LABELS["xbox"])[label.lower()]
        if layout == "playstation":
            return FACE_LABELS["playstation"].get(label.lower(), label)
        return label

    def kb_hints(self, submit, shift=True):
        """Controller shortcut hints under an on-screen keyboard, labelled for
        the active pad."""
        layout = self.pad_layout()
        labels = PAD_LABELS.get(layout, PAD_LABELS["xbox"])
        start = {"nintendo": "+", "playstation": "Options", "xbox": "Menu"}.get(layout, "Start")
        hints = [{"keys": [self.glyph("X", layout)], "label": "Delete"}]
        if shift:
            hints.append({"keys": [self.glyph("Y", layout)], "label": "Shift"})
        hints.append({"keys": [labels["lb"], labels["rb"]], "label": "Move cursor"})
        hints.append({"keys": [start], "label": submit})
        return hints

    def launch_view(self):
        """The starting screen, for a game that's slow to start: on the Pi
        one took 9 s to its first frame, which was a blank screen."""
        if self.look() != "launching":
            return {}
        if not self.starting:
            return {}
        gid = string(self.starting.get("game"))
        # A library game's name is in its record, which a launcher that has
        # just started may not have yet.
        name = self.name_of(gid) if gid and self.game_rec(gid) else None
        slow = self.clock() - self.starting_since >= LAUNCH_SLOW_S
        art = (self.game_rec(gid) or {}).get("cover_file") if gid else None
        if runtime := self.starting.get("web_runtime"):
            fraction, note = lib.progress(runtime)
            return {"title": safe(name or "Starting a game…", 200), "note": note,
                    "cover": cover_view(gid, art) if name else {}, "name": safe(name or "", 120),
                    "progress": fraction if fraction is not None else -1}
        if prep := self.starting.get("prepare_shaders"):
            fraction, note = lib.progress(prep)
            return {"title": safe(name or "Starting a game…", 200), "note": note,
                    "cover": cover_view(gid, art) if name else {}, "name": safe(name or "", 120),
                    "progress": fraction if fraction is not None else -1,
                    "skip_hint": f"Press {self.glyph('X')} to skip"}
        return {"title": safe(f"Starting {name}..." if name else "Starting a game...", 200),
                "cover": cover_view(gid, art) if name else {}, "name": safe(name or "", 120),
                "note": "Some games take a while to start." if slow else ""}

    # ── the screen dimming and going off ──
    def screen_setting(self):
        """The screen-off timeout in seconds. Zero keeps the screen on."""
        screen = (self.sys.get("display") or {}).get("screen") or {}
        return screen.get("off_s", SCREEN_OFF_DEFAULT)

    def can_suspend(self):
        return bool((self.sys.get("device") or {}).get("can_suspend"))

    def is_docked(self):
        """A handheld with an internal panel currently driving an external display."""
        dev = self.sys.get("device") or {}
        if not dev.get("internal_panel"):
            return False
        outs = (self.sys.get("display") or {}).get("outputs") or []
        return any(not o["name"].startswith(netsetup.INTERNAL_CONNECTORS) for o in outs)

    def on_handheld(self):
        """The launcher and games are on a handheld's own screen. Not when
        couchmix-system couldn't read the outputs: it lists none then."""
        return bool((self.sys.get("device") or {}).get("internal_panel") and self.output()) and not self.is_docked()

    def sync_docked(self, *, force=False):
        """Tell couchmix-input when a handheld is docked to an external display.
        The display alone, not self.docked: its controls are due back at once."""
        dev = self.sys.get("device") or {}
        if not dev.get("internal_panel"):
            if self.docked_sent:
                if self.inp.send(cmd="docked", docked=False):
                    self.docked_sent = False
            return
        docked = self.is_docked()
        if not force and docked == self.docked_sent:
            return
        if self.inp.send(cmd="docked", docked=docked):
            self.docked_sent = docked

    def auto_sleep_setting(self):
        idle = self.sys.get("idle_power") or {}
        return idle.get("sleep_s", AUTO_SLEEP_DEFAULT)

    def auto_poweroff_setting(self):
        idle = self.sys.get("idle_power") or {}
        return idle.get("poweroff_s", AUTO_POWEROFF_DEFAULT)

    def idle_power_inhibited(self):
        return bool((self.sys.get("idle_power") or {}).get("inhibited"))

    def idle_power_setting(self):
        """(action, seconds) for idle sleep (handhelds with suspend, unless
        docked) or idle poweroff (wired consoles and docked handhelds), or
        (None, None) when disabled/unavailable/inhibited."""
        if not self.system.up or self.idle_power_inhibited():
            return None, None
        if self.can_suspend() and not self.docked:
            s = self.auto_sleep_setting()
            return ("suspend", s) if s else (None, None)
        if self.state == "running" or self.left_running:
            return None, None  # never quit a game its player left running for Auto shut down
        s = self.auto_poweroff_setting()
        return ("poweroff", s) if s else (None, None)

    def sleep_times(self, suspend_after=None, playing=False):
        """Dim before the earlier of screen-off and suspend, even when the
        display timer alone is set to Never. A game gets longer than the
        launcher's own screens, unless the setting is longer still."""
        off = self.screen_setting()
        if suspend_after and (not off or suspend_after < off):
            off = suspend_after
        if not off:
            return None, None
        dim = max(off / 3, DIM_FLOOR_S)
        if playing:
            off = max(off, GAME_OFF_HANDHELD_S if self.on_handheld() else GAME_OFF_S)
            off = min(off, suspend_after or off)
            if GAME_DIM_S < off:
                dim = max(dim, GAME_DIM_S)
        return (dim if dim < off else None), off

    def idle_applies(self):
        if (not self.state_known or self.powering or self.update_blocking()
                or self.install_busy() or self.cancelling):
            return False
        if self.state == "running":
            # Don't infer inactivity while disconnected from either source
            # of game input, or pause a game without knowing what
            # couchmix-system says: the settings, or that a soak is on.
            return self.inp.up and self.sup.up and bool(self.sys) and not self.idle_power_inhibited()
        return self.at_screens() and self.look() in SCREENS

    def game_activity(self, source):
        """Input goes to the game as usual. Only a wake needs a UI refresh."""
        return self.state == "running" and self.woken_by(source, None, False)

    def check_sleep(self):
        """Dim, pause any game before screen-off, then apply the power timer.
        Recheck at least every 30 s since Qt's coarse timers can be 5% late."""
        now = self.clock()
        if not self.idle_applies():
            self.idle_since = None
            self.idle_pause_at = None
            self.idle_power_sent = False
            if self.sleep != "awake" and self.powering != "suspend":
                self.wake("game" if self.state in GAME_FRONT else "screens", None)
            return
        if self.idle_since is None:
            self.idle_since = now
            self.idle_power_sent = False
        idle_action, idle_after = self.idle_power_setting()
        dim, off = self.sleep_times(idle_after if idle_action == "suspend" else None, self.state == "running")
        if self.itch_flow or (self.report or {}).get("qr") or self.idle_power_inhibited():
            # The next input comes from the phone. Keep the QR legible until
            # its own timeout or the configured display-off time. The same
            # for couchmix screenshot, or whoever claimed the console.
            dim = None
        if off is None and idle_after is None:
            return
        since = max(self.active_at, self.idle_since)
        elapsed = now - since
        if self.state == "running" and off is not None and elapsed >= off:
            # Home freezes the game and silences audio and rumble. Leave
            # the display and controllers alone until the supervisor agrees.
            if self.idle_pause_at is None:
                self.idle_pause_at = now
                if self.sup.send(cmd="home", t=now):
                    self.timer(POWER_PAUSE_S, lambda: self.idle_pause_failed(now))
                else:
                    self.idle_pause_failed(now)
            return
        if off is not None:
            want = "off" if elapsed >= off else "dim" if dim is not None and elapsed >= dim else "awake"
            if SLEEP_LEVELS.index(want) > SLEEP_LEVELS.index(self.sleep):
                self.go_dark(want, elapsed)
        if idle_after is not None and not self.idle_power_sent and elapsed >= idle_after:
            self.idle_power_sent = True
            self.log("idle_" + idle_action, after_s=round(elapsed, 1), state=self.state, screen=self.screen)
            if idle_action == "suspend":
                self.do_suspend(idle=True)
            else:
                self.start_powering("poweroff")
                self.system.send(cmd="power", action="poweroff")
            return
        candidates = []
        if off is not None:
            nxt_screen = {"awake": dim if dim is not None else off, "dim": off}.get(self.sleep)
            if nxt_screen is not None:
                candidates.append(nxt_screen)
        if idle_after is not None and not self.idle_power_sent:
            candidates.append(idle_after)
        if candidates:
            due = since + min(candidates)
            if self.sleep_timer is None or due < self.sleep_timer:
                self.sleep_timer = due
                self.timer(min(max(0.0, due - now) + 0.06, 30.0), lambda: self.sleep_due(due))

    def sleep_due(self, due):
        if self.sleep_timer == due:
            self.sleep_timer = None
        self.check_sleep()

    def idle_pause_failed(self, at):
        if self.idle_pause_at == at:
            self.log("idle_pause_failed")
            self.woken_by("pause_failed", None, False)

    def go_dark(self, level, quiet):
        """Dim (the screen under a black veil at 70%), or off: black, then
        the output off once that frame is out (dark_drawn). Either way the
        launcher draws nothing more until it wakes (backend.py freezes)."""
        old, self.sleep = self.sleep, level
        self.sync_audio_scan()
        self.dark_sent = False
        self.log("screen_" + level, after_s=round(quiet, 1), state=self.state, screen=self.screen,
                 **{"from": old})
        if self.state != "running":
            # While a game is dim, input still belongs to it. Once paused,
            # Home must only wake the display, never resume by itself.
            self.inp.send(cmd="screen", asleep=True)
        if level == "off":
            self.clear_report()
            self.clear_itch(keep_download=not self.controls)
            self.lock_parental("screen_off")
            self.disconnect_pads_for_sleep()
        if level == "off" and self.screen == "padtest" and self.test:
            # couchmix-input silences the motors while it's dark; the test
            # itself ends with the screen.
            self.close_padtest("asleep")

    def dark_drawn(self):
        """The black frame is out (backend.py): couchmix-system turns the
        output off, and the TV shows no signal and can sleep."""
        if self.sleep == "off" and not self.dark_sent:
            self.dark_sent = True
            self.log("screen_power", on=False)
            self.system.send(cmd="screen_power", on=False)

    def woken_by(self, source, action, repeat):
        """A press, the power button or a pad connecting: the last activity.
        If the screen is dim or off it wakes, and that press does nothing
        else, nor do the repeats of it held. True when it's taken."""
        if self.powering == "suspend":
            return True  # the system service distinguishes real wakes from silent battery checks
        if repeat:
            return self.wake_hold or self.sleep != "awake"  # a stick left pushed over isn't input
        self.wake_hold = False
        self.active_at = self.clock()
        pending_pause = self.idle_pause_at is not None
        self.idle_pause_at = None
        self.idle_power_sent = False
        if self.sleep == "awake":
            if pending_pause:
                # The pause replaced the sleep timer. If we skipped dimming
                # there is no wake() below to restart it.
                self.check_sleep()
            if self.output_dark() and self.clock() - (self.screen_on_asked or -1e9) >= SCREEN_ON_PRESS_S:
                self.screen_on("press")  # still dark from an on that failed: try again
            return False
        self.wake(source, action)
        self.wake_hold = action is not None
        return True

    def wake(self, source, action):
        old, self.sleep = self.sleep, "awake"
        self.idle_since = None
        self.check_support()
        self.log("screen_wake", source=source, action=None if self.pin else action, state=self.state, **{"from": old})
        self.inp.send(cmd="screen", asleep=False)
        if old == "off" or self.dark_sent:
            self.screen_on(None)
        self.dark_sent = False
        if old == "off" and self.at_screens() and self.look() in SCREENS:
            # Back from off, it may be someone else on the sofa.
            self.open_whos("wake")
        if old == "off" and self.pads_seen and not self.connected() and self.no_pad_armed:
            # Give sleeping pads a fresh grace window after waking with 0 pads.
            self.no_pad_at = self.clock() + NO_PAD_GRACE_S
            self.timer(NO_PAD_GRACE_S + 0.06, self.no_pad_due)
        self.join_screen_seen()
        self.sync_audio_scan()
        if old != "awake":
            self.refresh_itch()
            self.scan_now()  # a list of networks up: none were asked for in the dark
            if source != "pairing":
                self.liven_pairing(source)
        self.check_sleep()

    def output_power(self):
        """Whether the output is on, as couchmix-system last said."""
        return ((self.sys.get("display") or {}).get("screen") or {}).get("power")

    def output_dark(self):
        """The output is off, and we want it on."""
        p = self.sys.get("power") or {}
        if self.powering == "suspend" or (p.get("action") == "suspend" and p.get("state") in ("quitting", "going")):
            return False
        return self.sleep != "off" and self.output_power() == "off"

    def screen_on(self, why):
        self.screen_on_asked = self.clock()
        self.log("screen_power", on=True, **({"why": why} if why else {}))
        self.system.send(cmd="screen_power", on=True)

    def screen_power_replied(self, msg):
        """couchmix-system's answer, with the output's power as it is now.
        An on that didn't take is asked again (SCREEN_ON_RETRY_S). An off
        refused (no wlopm, say) leaves the screen black, drawn by us."""
        screen = (self.sys.get("display") or {}).get("screen")
        if screen is not None and msg.get("power") in ("on", "off"):
            screen["power"] = msg["power"]
        if not msg.get("ok"):
            self.log("system_refused", cmd="screen_power", error=msg.get("error"), detail=msg.get("detail"),
                     power=msg.get("power"))
        if not self.output_dark():
            self.screen_on_tries = 0
            return
        if self.screen_on_retry is not None:
            return
        wait = SCREEN_ON_RETRY_S[min(self.screen_on_tries, len(SCREEN_ON_RETRY_S) - 1)]
        self.screen_on_tries += 1
        at = self.screen_on_retry = self.clock() + wait
        self.timer(wait, lambda: self.screen_on_due(at))

    def screen_on_due(self, at):
        if self.screen_on_retry != at:
            return
        self.screen_on_retry = None
        if self.output_dark():
            self.screen_on("retry")

    def screen_power_seen(self):
        """couchmix-system says the output is off while we're not (a
        launcher before this one turned it off, say): on again. Not again
        within SCREEN_ON_PRESS_S of the last ask: a wlopm that hangs holds
        couchmix-system up for its timeout each time."""
        if self.output_dark() and self.clock() - (self.screen_on_asked or -1e9) >= SCREEN_ON_PRESS_S:
            self.screen_on("was_off")

    def sleep_view(self):
        return self.sleep

    # ── couchmix-system: Settings and the power menu ──
    def on_system_up(self):
        self.system.send(cmd="info")

    def on_system_down(self):
        if self.review and self.review["mode"] in KEY_MODES:
            self.review.update(busy=False, confirming=False, rows=[], error="Lost contact with the system service.")
            self.keys_revision = None
        for cmd in KEY_COMMANDS:
            self.parent_pending.pop(cmd, None)
        if self.install_busy():
            self.install_error("Connection to the installer was interrupted. Check the selected drive before retrying.")
        self.sys = {}
        self.sync_audio_scan()
        self.sound_key_seq = None
        self.set_volume_toast()
        self.low_battery = False
        self.resume_seq = None
        self.idle_power_sent = False
        self.idle_inhibited_was = False
        self.on_dev_state(None)
        self.devpair_answered = None
        self.devpair_since = None
        self.identity = {}
        self.tz = {}
        self.trial_until = self.trial_id = None
        if self.setup and self.setup.get("step") == "4k":
            self.setup["fourk_trying"] = None
            self.setup["fourk_trial_seen"] = False
        self.on_net_down()
        # A restart takes the service down with everything else, so the
        # screen stays as it is; if the service comes back instead, its
        # first state ends it.
        self.power_seen = bool(self.powering)

    def on_system(self, msg):
        """A message from couchmix-system."""
        ev, rt = msg.get("event"), msg.get("reply_to")
        if isinstance(msg.get("installer"), dict):
            self.update_installer(msg["installer"])
        if rt == "install_start" and not msg.get("ok"):
            self.install_error(msg.get("error") or "Installation could not start.")
        if ev == "system":
            power = msg.get("power")
            sound = self.clean_sound(msg.get("sound"))
            idle_power = self.clean_idle_power(msg.get("idle_power"))
            self.sys = {"device": self.clean_device(msg.get("device")),
                        "display": self.clean_display(msg.get("display")),
                        "sound": sound,
                        "battery": self.clean_battery(msg.get("battery")),
                        "stick_lights": self.clean_stick_lights(msg.get("stick_lights")),
                        "idle_power": idle_power,
                        "power": power if isinstance(power, dict) else None}
            # A TV in standby can drop its connection, which looks like
            # leaving the dock. Only the dock's power tells them apart, and
            # no controller can wake a console that suspends there.
            self.docked = self.is_docked() or (self.docked and (self.sys["battery"] or {}).get("plugged_in", False))
            # The first snapshot on each connection includes earlier key
            # presses and resumes. Only act on advances we see from here.
            key_seq = sound["key_seq"]
            if self.sound_key_seq is None:
                self.sound_key_seq = key_seq
            elif key_seq > self.sound_key_seq:
                self.sound_key_seq = key_seq
                if self.sleep != "off":  # a key squeezed in a bag lights nothing
                    self.woken_by("volume", None, False)
                self.on_volume_key_state(sound)
            rseq = idle_power["resume_seq"]
            if self.resume_seq is None:
                self.resume_seq = rseq
            elif rseq > self.resume_seq:
                self.resume_seq = rseq
                self.on_resume()
            now_inhibited = bool(idle_power.get("inhibited"))
            if self.idle_inhibited_was and not now_inhibited:
                self.active_at = self.clock()
                self.idle_power_sent = False
            elif now_inhibited and self.sleep == "dim":
                self.woken_by("inhibit", None, False)
            self.idle_inhibited_was = now_inhibited
            now_displays = {(o["name"], o["display"]) for o in self.sys["display"]["outputs"]}
            new_display = self.seen_displays is not None and bool(now_displays - self.seen_displays)
            self.seen_displays = now_displays
            self.sync_docked()
            self.trial_changed()
            self.sync_setup_4k()
            self.power_changed()
            if self.screen == "audiopair" and not self.audio_supported():
                self.set_screen("settings")
            self.sync_audio_scan()
            if new_display and not self.woken_by("display", None, False):
                self.liven_pairing("display")
            self.screen_power_seen()
            self.check_sleep()  # Screen off after may have changed
            self.check_battery()
            self.on_country_state(msg.get("wifi_country"))
            self.on_net_state(msg.get("network"))
            self.on_setup_state(msg.get("setup"))
            self.on_dev_state(msg.get("devmode"))
            self.keys_changed(msg.get("devmode"))
            self.on_identity(msg.get("identity"))
            self.on_tz_state(msg.get("time_zone"))
        elif rt == "info" and msg.get("ok"):
            self.sys_info = msg
        elif rt == "screen_power":
            self.screen_power_replied(msg)
        elif rt in ("wifi_join", "wifi_forget"):
            self.on_net_reply(rt, msg)
        elif rt == "setup":
            self.on_setup_reply(msg)
        elif rt in KEY_COMMANDS:
            self.parent_reply(msg)
        elif rt in ("devmode", "devmode_pair"):
            self.on_dev_reply(rt, msg)
        elif rt == "wifi_country":
            self.on_country_reply(msg)
        elif rt == "time_zone":
            self.on_tz_reply(msg)
        elif rt in ("set_screen_off", "set_auto_sleep", "set_auto_poweroff") and not msg.get("ok"):
            self.log("system_refused", cmd=rt, error=msg.get("error"), detail=msg.get("detail"))
            self.say(safe(msg.get("error") or "That didn't work.", 200))
        elif rt in ("set_mode", "keep_mode", "revert_mode", "volume", "mute", "brightness", "stick_lights", "power") and not msg.get("ok"):
            self.log("system_refused", cmd=rt, error=msg.get("error"), detail=msg.get("detail"))
            if rt == "set_mode":
                self.on_setup_4k_refused()
            if rt == "power":
                action, self.powering = self.powering, None
                verb = POWER_WORDS.get(action, ("do that",))[0].lower()
                if action == "suspend" and self.sleep != "awake":
                    self.wake("suspend_failed", None)
                self.sync_pairing()
                self.say(f"The console couldn't {verb} right now.")
            else:
                self.say(safe(msg.get("error") or "That didn't work.", 200))

    def on_resume(self):
        """The console woke from real suspend: clear Going to sleep, reset the
        idle timer, and wake the UI without popping up the Power menu."""
        self.clear_itch()
        self.clear_report()
        self.lock_parental("sleep")
        if self.powering == "suspend":
            self.powering = None
            self.power_seen = False
            self.sync_pairing()
        self.active_at = self.clock()
        self.idle_since = None
        self.idle_power_sent = False
        self.log("power_resumed", seq=self.resume_seq)
        if self.sleep != "awake":
            self.wake("resume", None)
        else:
            self.check_support()
            self.refresh_itch()

    def check_battery(self):
        """A toast once when handheld battery drops to low (<=15% discharging),
        re-armed once plugged in or back above 20%."""
        bat = self.sys.get("battery")
        if not bat:
            return
        if bat["low"] and not self.low_battery:
            self.say(f"Battery is low ({bat['percent']}%). Plug in to charge.")
            self.low_battery = True
        elif bat["charging"] or bat["percent"] >= 20:
            self.low_battery = False

    def on_volume_key_state(self, sound):
        """A physical volume key goes to the visible surface, never both."""
        vol = sound.get("volume")
        if vol is None or self.sleep != "awake":
            return
        volume = ({"text": "Muted", "level": 0} if sound.get("muted")
                  else {"text": f"Volume {vol}%", "level": vol / 100})
        if self.state == "running":
            if self.on_game_volume:
                self.on_game_volume(volume)
            return
        if not self.at_screens() or (self.screen == "settings" and self.section() == "sound"):
            return
        self.set_volume_toast(volume)

    def set_volume_toast(self, volume=None):
        """Replace a visible level in place, or drop it and any queued level."""
        prev = self.volume_toast.get("text")
        self.volume_toast = volume or {}
        text = self.volume_toast.get("text")
        if prev:
            self.quiet.discard(prev)
            if prev in self.toast_queue:
                self.toast_queue.remove(prev)
            if self.toast == prev:
                self.toast = text
        if text:
            self.say(text, quiet=True)  # say skips queuing what's already visible

    @staticmethod
    def clean_device(value):
        if not isinstance(value, dict):
            return {}
        power = value.get("power")
        disp = value.get("display")
        inp = value.get("input")
        diagnostics = value.get("diagnostics")
        names = power.get("power_button_names") if isinstance(power, dict) else None
        device = {"model": string(value.get("model")),
                  "warnings": [safe(w["summary"], 200) for w in dicts(value.get("hardware_warnings"))
                               if string(w.get("summary"))]}
        audio = value.get("audio")
        if isinstance(audio, dict):
            device["bluetooth_audio"] = audio.get("bluetooth") is True
        if isinstance(names, list) and all(string(n) for n in names):
            device["power_button_names"] = names
        if isinstance(power, dict) and isinstance(power.get("can_firmware_setup"), bool):
            device["can_firmware_setup"] = power["can_firmware_setup"]
        if isinstance(power, dict) and isinstance(power.get("has_battery"), bool):
            device["has_battery"] = power["has_battery"]
        if isinstance(power, dict) and isinstance(power.get("can_suspend"), bool):
            device["can_suspend"] = power["can_suspend"]
        if isinstance(disp, dict) and isinstance(disp.get("internal_panel"), bool):
            device["internal_panel"] = disp["internal_panel"]
        if isinstance(inp, dict) and isinstance(inp.get("builtin_pad"), bool):
            device["builtin_pad"] = inp["builtin_pad"]
        if isinstance(diagnostics, dict) and isinstance(diagnostics.get("has_throttle_sensor"), bool):
            device["has_throttle_sensor"] = diagnostics["has_throttle_sensor"]
        return device

    @staticmethod
    def clean_idle_power(p):
        p = p if isinstance(p, dict) else {}
        def secs(v, default):
            return v if isinstance(v, int) and not isinstance(v, bool) and (v == 0 or 10 <= v <= 86400) else default
        seq = p.get("resume_seq")
        return {
            "sleep_s": secs(p.get("sleep_s"), AUTO_SLEEP_DEFAULT),
            "poweroff_s": secs(p.get("poweroff_s"), AUTO_POWEROFF_DEFAULT),
            "resume_seq": seq if isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0 else 0,
            "inhibited": p.get("inhibited") is True,
        }

    @staticmethod
    def clean_battery(b):
        if not isinstance(b, dict):
            return None
        pct = number(b.get("percent"))
        if pct is None:
            return None
        status = string(b.get("status")) or "unknown"
        charging = b.get("charging") is True
        return {"percent": int(max(0, min(100, pct))), "status": safe(status, 20),
                "charging": charging, "low": b.get("low") is True, "plugged_in": b.get("plugged_in") is True}

    @staticmethod
    def clean_stick_lights(v):
        if not isinstance(v, dict):
            return None
        br = number(v.get("brightness"))
        color = string(v.get("color"))
        mode = string(v.get("mode"))
        if br is None or not color or not mode:
            return None
        color = color.lower()
        if len(color) != 7 or color[0] != "#" or not all(ch in "0123456789abcdef" for ch in color[1:]):
            return None
        raw_modes = v.get("modes") if isinstance(v.get("modes"), list) else []
        modes = [safe(m, 32) for m in raw_modes if string(m)] or [safe(mode, 32)]
        return {
            "enabled": v.get("enabled") is True,
            "mode": safe(mode, 32),
            "modes": modes,
            "color": color,
            "brightness": int(max(5, min(100, br))),
            "writable": v.get("writable") is True,
            "backend": safe(v.get("backend") or "", 40),
        }

    @staticmethod
    def stick_light_color_label(color):
        return STICK_LIGHT_COLOR_NAMES.get((color or "").lower()) or safe((color or "").upper(), 16)

    @staticmethod
    def clean_display(d):
        d = d if isinstance(d, dict) else {}
        outs = []
        for o in dicts(d.get("outputs")):
            name = string(o.get("name"))
            if name:
                outs.append({"name": safe(name, 40), "display": safe(o.get("display") or name, 120),
                             "mode": mode_of(o.get("mode")), "auto": mode_of(o.get("auto")),
                             "rule": string(o.get("rule")), "override": mode_of(o.get("override")),
                             "modes": [m for m in map(mode_of, dicts(o.get("modes"))[:200]) if m]})
        t = d.get("trial") if isinstance(d.get("trial"), dict) else {}
        mode = mode_of(t.get("mode"))
        trial = {"mode": mode, "seconds": number(t.get("seconds")) or 0} if mode else None
        raw_br = d.get("brightness") if isinstance(d.get("brightness"), dict) else None
        pct = number(raw_br.get("percent")) if raw_br else None
        brightness = ({"percent": int(max(5, min(100, pct))), "writable": raw_br.get("writable") is True}
                      if pct is not None else None)
        return {"outputs": outs, "trial": trial, "error": string(d.get("error")),
                "screen": Console.clean_screen(d.get("screen")), "brightness": brightness}

    @staticmethod
    def clean_screen(s):
        """Read the timeout and current output power from couchmix-system."""
        s = s if isinstance(s, dict) else {}
        off = s.get("off_s")
        off = off if isinstance(off, int) and not isinstance(off, bool) and 0 <= off <= 86400 else SCREEN_OFF_DEFAULT
        return {"off_s": off, "power": "off" if s.get("power") == "off" else "on"}

    @staticmethod
    def clean_sound(s):
        s = s if isinstance(s, dict) else {}
        vol = number(s.get("volume"))
        seq = s.get("key_seq")
        return {"volume": None if vol is None else int(max(0, min(100, vol))), "muted": s.get("muted") is True,
                "output": string(s.get("output")), "error": string(s.get("error")),
                "key_seq": seq if isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0 else 0}

    def output(self):
        """The display the launcher is on: couchmix-system's first."""
        outs = (self.sys.get("display") or {}).get("outputs") or []
        return outs[0] if outs else None

    # The display mode on trial: Keep, or it goes back by itself.
    def trial_changed(self):
        t = self.sys["display"]["trial"]
        if not t:
            self.trial_until = self.trial_id = self.trial_answered = None
        elif t["mode"]["id"] not in (self.trial_id, self.trial_answered):
            self.trial_id = t["mode"]["id"]
            self.trial_until = self.clock() + t["seconds"]  # its clock may not be ours: count from now
            self.trial_since = self.clock()
            self.trial_seq += 1
            self.trial_tick(self.trial_seq)

    def trial_tick(self, seq):
        """Once a second while the trial counts down, so the dialog's time
        is worked out again."""
        if seq == self.trial_seq and self.trial_until and self.clock() < self.trial_until:
            self.timer(min(1.0, self.trial_until - self.clock()), lambda: self.trial_tick(seq))

    def trial_shown(self):
        return bool(self.trial_id) and self.look() in SCREENS

    # The power menu, its confirm, and the screen while it happens.
    def power_pressed(self, via="button"):
        """The Pi's power button (power.py, via "button"), or a keyboard's
        power key (the compositor's key event, via "key"): the power menu.
        Over a game it pauses the game first, as Home does, and the menu
        comes up over the Home menu once it has. It doesn't open pairing:
        the pairing screen comes up by itself when no pad is here. On the Pi one press of the button comes both ways; the
        second is its echo, logged as power_button_echo and dropped."""
        now = self.clock()
        last, self.power_last = self.power_last, (now, via)
        if last and last[1] != via and now - last[0] < POWER_ECHO_S:
            self.power_last = None  # the next one, whichever way, is a press of its own
            self.log("power_button_echo", via=via, first=last[1], after_ms=round((now - last[0]) * 1000, 1))
            return
        self.log("power_button", state=self.state, via=via)
        if self.install_busy() or self.woken_by("power", None, False) or self.powering or self.update_blocking():
            return
        if self.state in GAME_FRONT:
            self.power_wait_until = self.clock() + POWER_PAUSE_S
            if self.state == "running":
                self.sup.send(cmd="home", t=self.clock())
            return  # a launch: paused once it runs (power_wait)
        self.close_parent()
        self.open_power_menu("power_button")

    def power_wait(self, old):
        """The state changed while the power button waits for its pause."""
        if self.power_wait_until is None:
            return
        if self.state == "running" and old == "launching":
            self.power_wait_until = self.clock() + POWER_PAUSE_S
            self.sup.send(cmd="home", t=self.clock())
        elif self.state == "paused" and old != "paused" and self.clock() <= self.power_wait_until:
            self.power_wait_until = None
            self.open_power_menu("power_button")
        elif self.state not in GAME_FRONT or self.clock() > self.power_wait_until:
            self.power_wait_until = None

    def power_menu_items(self):
        if self.can_suspend():
            return [("Sleep", "suspend"), *POWER_MENU]
        return list(POWER_MENU)

    def open_power_menu(self, why):
        """It stays until it's answered or cancelled, from any pad or the
        keyboard. A BlueZ prompt shows over it (power_view)."""
        if self.powering or self.install_busy() or self.state not in ("idle", "paused") or self.look() not in SCREENS:
            return
        if not self.power_menu:
            self.cancel_itch(retry=True)
            items = self.power_menu_items()
            self.power_menu, self.power_sel = True, len(items) - 1
        self.log("power_menu", why=why, state=self.state)

    def press_power_menu(self, action):
        items = self.power_menu_items()
        n = len(items)
        if action in ("up", "left"):
            self.power_sel = (self.power_sel - 1) % n
        elif action in ("down", "right"):
            self.power_sel = (self.power_sel + 1) % n
        elif action == "back":
            self.power_menu = False
        elif action == "confirm":
            self.power_menu = False
            what = items[self.power_sel][1]
            if what == "suspend":
                self.do_suspend()
            elif what in POWER_WORDS:
                self.ask_power(what)

    def do_suspend(self, *, idle=False):
        """Sleep keeps paused games, except for Local Dev playtests that must close."""
        self.power_menu, self.power_ask = False, None
        if self.sleep != "off":
            self.go_dark("off", 0)
        self.lock_parental("sleep")
        self.start_powering("suspend")
        if not self.send_system("power", action="suspend"):
            self.powering = None
            self.wake("suspend_failed", None)

    def ask_power(self, action):
        """The confirm, with the focus on Cancel: Restart or Shut down is
        A only once the focus is moved to it. If the pad that opened it
        disconnects, it goes (pads_changed): turning a pad off takes
        presses."""
        self.power_ask = action
        self.power_ask_key = self.press_key
        self.power_ask_n += 1
        self.log("power_ask", action=action, state=self.state, key=self.press_key)

    def start_powering(self, action):
        """Nothing to choose until the console goes down. If it hasn't
        after POWER_GIVE_UP_S, the screen comes back."""
        if self.powering == action:
            return
        self.clear_itch()
        self.clear_report()
        self.powering, self.power_seen = action, False
        self.power_menu, self.power_ask = False, None
        self.power_n += 1
        n = self.power_n
        self.timer(POWER_GIVE_UP_S, lambda: self.power_done(None, "", n))
        self.sync_pairing()  # going down: nothing more to pair

    def power_changed(self):
        """couchmix-system says how a restart or shutdown is going: under
        way, failed, or (a dry run) not done. Once it has said it's under
        way, a state with no power in it means it stopped (the service
        restarted, say)."""
        p = self.sys.get("power") or {}
        state, action = string(p.get("state")), p.get("action")
        if state in ("quitting", "going") and action in POWER_WORDS:
            self.start_powering(action)  # asked here, or from elsewhere (a tool over SSH)
            self.power_seen = True
        elif self.powering and (state in ("failed", "dry_run") or self.power_seen):
            self.power_done(state, safe(p.get("detail") or "", 160))

    def power_done(self, state, detail, n=None):
        if not self.powering or n is not None and n != self.power_n:
            return
        if (state is None and n is not None and self.powering == "suspend"
                and self.power_seen and self.system.up
                and (self.sys.get("power") or {}).get("action") == "suspend"
                and (self.sys.get("power") or {}).get("state") in ("quitting", "going")):
            # A silent RTC wake briefly returns to "quitting" while the
            # supervisor prepares for the next suspend. Keep the display off.
            self.timer(POWER_GIVE_UP_S, lambda: self.power_done(None, "", n))
            return
        was = self.powering
        verb = POWER_WORDS[was][0].lower()
        self.powering = None
        self.log("power_stopped", state=state, detail=detail)
        self.sync_pairing()
        if was == "suspend" and self.sleep != "awake":
            self.wake("power_stopped", None)
        if state == "dry_run":
            self.say(f"Dry run, so no {verb}: {detail}.", quiet=True)
        elif detail:
            self.say(f"The console couldn't {verb}. ({detail})")
        else:
            self.say(f"The console didn't {verb}.")

    def system_dialog(self):
        """The power confirm, or Keep this display mode."""
        if self.power_ask:
            verb = POWER_WORDS[self.power_ask][0]
            game = self.closes_words("The game") + " " if self.state == "paused" else ""
            busy = [g for g, d in self.downloads.items() if d.get("state") in lib.ACTIVE]
            if len(busy) == 1:  # cut off, it's "interrupted" after the restart
                game += f"{self.name_of(busy[0])} stops downloading. "
            elif len(busy) > 1:
                game += f"{len(busy)} downloads stop. "
            if self.power_ask == "reboot":
                return {"kind": "confirm", "title": "Restart the console?",
                        "body": game + "It comes back on by itself.", "yes": verb, "no": "Cancel"}
            if self.power_ask == "firmware_setup":
                return {"kind": "confirm", "title": "Restart to BIOS / UEFI?",
                        "body": game + "The console restarts into its firmware setup screen. Use a wired keyboard there.",
                        "yes": "Restart", "no": "Cancel"}
            return {"kind": "confirm", "title": "Shut down the console?",
                    "body": game + "To turn it on again, press its power button.", "yes": verb, "no": "Cancel"}
        mode = self.sys["display"]["trial"]["mode"]
        left = max(0, math.ceil(self.trial_until - self.clock())) if self.trial_until else 0
        if self.setup:
            resolution = netsetup.setup_resolution(mode)
            return {"kind": "keep", "title": f"Keep {resolution}?" if resolution else "Keep this picture?",
                    "body": f"The picture will switch back in {lib.plural(left, 'second')} unless you choose Keep.",
                    "yes": "Keep", "no": "Go back"}
        return {"kind": "keep", "title": "Keep this display mode?",
                "body": f"{mode['name']}. If you don't answer, it goes back in {left} s.",
                "yes": "Keep", "no": "Go back"}

    def power_view(self):
        state = self.system_update.get("state")
        if state in updates.BUSY:
            view = {"going": True, "updating": True, "title": updates.BUSY[state],
                    "detail": "Keep your console plugged in."}
            if state == "installing":
                progress = self.system_update.get("progress", 0)
                view.update(progress=progress, detail=f"{progress:.0%} · {view['detail']}")
            elif state == "verifying":
                view["detail"] = "Keep your console on for the final checks."
            return view
        if self.powering:
            quitting = (self.sys.get("power") or {}).get("state") == "quitting" and self.powering != "suspend"
            closing = "Closing the game first." if all(self.guests_playing()) else "Saving and closing the game first."
            return {"going": True, "title": POWER_WORDS[self.powering][1], "detail": closing if quitting else ""}
        # A pairing prompt (a pad's, or a computer's) takes the keys over
        # the menu (press), so it's on screen instead; the menu comes back
        # once it's answered.
        if self.power_menu and not self.prompt and not self.devpair_shown():
            items = self.power_menu_items()
            return {"menu": True, "title": "Power", "items": [m[0] for m in items],
                    "focus": min(self.power_sel, len(items) - 1)}
        return {}

    # Settings, from the top bar's gear: the sections at the left,
    # the focused one's settings at the right. A
    # or right goes in among them, B or left comes back out, and B from
    # the sections goes back to the gear.
    def sections(self):
        if self.itch_enabled and not self.restricted:
            return SECTIONS
        return [s for s in SECTIONS if s[0] != "accounts"]

    def select_section(self, section):
        # Accounts can appear or disappear while another section has focus.
        self.set_key = section
        self.pane = False
        self.pane_key, self.pane_idx, self.rows_first = None, 0, 0
        self.settings_detail = None
        self.technical_page = 0
        self.tz_open = False

    def open_settings(self, section="display"):
        self.select_section(section)
        self.set_screen("settings")
        self.system.send(cmd="info")
        if self.has_library:
            self.sup.send(cmd="storage")
        if section in ("controllers", "updates", "accounts", "sound", "system", "network"):
            self.section_shown()

    def section(self):
        if self.set_key == "accounts" and (not self.itch_enabled or self.restricted):
            self.select_section("parent")
        return self.set_key

    @property
    def set_sel(self):
        return [key for key, _ in self.sections()].index(self.section())

    def section_shown(self):
        """A section came into view: ask again for what it shows."""
        what = self.section()
        if what == "accounts":
            self.ask_itch_account()
        elif what == "updates":
            self.sup.send(cmd="update_status")
        elif what == "about":
            self.system.send(cmd="info")  # uptime and temperature, as they are now
        elif what == "controllers" or (what == "sound" and self.audio_supported()):
            self.bt.send(cmd="list")
        elif what == "storage" and self.has_library:
            self.sup.send(cmd="storage")
        elif what == "network":
            self.scan_now()
        elif what == "system":
            self.ask_zones()  # the pickers' list, before A asks for it

    def send_system(self, cmd, **kw):
        self.log("system_cmd", cmd=cmd, **{k: v for k, v in kw.items() if k != "token"})
        if not self.system.send(cmd=cmd, **kw):
            self.say(NO_SYSTEM)
            return False
        return True

    def press_settings(self, action):
        if self.settings_detail and action in ("back", "left"):
            self.pane_key = (self.settings_detail,)
            self.settings_detail = None
            return
        if self.settings_detail == "technical":
            if action in ("up", "lb"):
                self.technical_page = max(0, self.technical_page - 1)
            elif action in ("down", "rb"):
                self.technical_page = min(self.technical_page + 1, (len(self.technical_rows()) - 1) // DETAILS_PER_PAGE)
            return
        if action == "y" and self.section() == "updates" and self.rollback_report():
            return self.setting_do(("report_rollback",))
        acts = self.setting_acts()
        if self.pane and acts:
            return self.press_pane(action, acts)
        self.pane = False
        i = self.set_sel
        if action == "up" and i == 0:
            return self.focus_tab("gear")
        if action in ("up", "down"):
            j = max(0, min(len(self.sections()) - 1, i + (1 if action == "down" else -1)))
            if j != i:
                self.select_section(self.sections()[j][0])
                self.log("focus_moved", screen="settings", **{"from": i, "to": j})
                self.section_shown()
        elif action in ("confirm", "right") and acts:
            self.pane = True
            if self.pane_key not in acts:
                self.pane_key = acts[0]  # its first row: Display's is the TV mode
            self.log("focus_moved", screen="settings", **{"from": i, "to": list(self.pane_key)})
        elif action == "back":
            if self.bar in ("gear", "controllers"):
                self.focus_tab("controllers" if self.bar == "controllers" and self.section() == "controllers" else "gear")
            else:
                self.set_screen("home")

    def press_pane(self, action, acts):
        """Among a section's settings: up and down move, left and right
        change the volume on its row, A does what the row says."""
        i = self.setting_index(acts)
        act = acts[i]
        if action in ("up", "down"):
            j = max(0, min(len(acts) - 1, i + (1 if action == "down" else -1)))
            if j != i:
                self.tz_open = False
                self.pane_key, self.pane_idx = acts[j], j
                self.log("focus_moved", screen="settings", **{"from": list(act), "to": list(acts[j])})
        elif action in ("left", "right") and act[0] == "volume":
            self.send_system("volume", step=1 if action == "right" else -1)
        elif action in ("left", "right") and act[0] == "brightness":
            self.send_system("brightness", step=1 if action == "right" else -1)
        elif action in ("left", "right") and act[0] == "stick_lights_brightness":
            self.send_system("stick_lights", step=1 if action == "right" else -1)
        elif action == "back" and self.bar == "controllers" and self.section() == "controllers":
            self.tz_open = False
            self.pane = False
            self.focus_tab("controllers")
        elif action in ("back", "left"):
            self.tz_open = False
            self.pane = False
            if self.bar == "controllers":
                self.bar = "gear"
            self.log("focus_moved", screen="settings", **{"from": list(act), "to": self.set_sel})
        elif action == "confirm":
            self.setting_do(act)

    def setting_do(self, act):
        what = act[0]
        if what == "manage_games":
            self.all_from_storage = True
            self.open_all()
        elif what in SETTING_DETAILS:
            self.settings_detail = what
            if what == "technical":
                self.technical_page = 0
                self.system.send(cmd="info")
            else:
                self.pane_key, self.pane_idx = self.setting_acts()[0], 0
        elif what == "report":
            self.send_report("manual")
        elif what == "report_rollback":
            if version := self.rollback_report():
                self.send_report("rollback", failed_version=version)
        elif what == "itch_account":
            self.ask_itch_account()
        elif what in ("itch_connect", "itch_disconnect"):
            self.start_itch(what[5:])
        elif what == "parent":
            self.parent_action(act[1])
        elif what in ("update_apply", "update_rollback"):
            target = self.update_target(what)
            if target:
                self.confirm = {"cmd": what, "id": target}
        elif what in ("update_check", "update_cancel", "update_ack_rollback"):
            if not self.sup.send(cmd=what):
                self.say(NOT_ANSWERING)
        elif what in ("modes", "screen_off", "auto_sleep", "auto_poweroff", "background", "wallpaper",
                      "channel_default", "update_channel", "stick_lights_color", "stick_lights_mode"):
            self.open_picker(what)
        elif what == "padmenu":
            self.open_picker("pad", address=act[1], key=act[2])
        elif what == "test":
            self.open_padtest(act[1])
        elif what == "mute":
            self.send_system("mute")
        elif what == "pair":
            self.open_pairing("menu")
        elif what == "audiopair":
            self.open_audiopair()
        elif what == "btaudio":
            self.open_picker("btaudio", address=act[1])
        elif what == "order":
            self.open_order()
        elif what == "forget":
            self.confirm = {"cmd": "forget", "id": act[1], "name": self.bt_name(act[1])}
            self.log("confirm_open", cmd="forget", id=act[1])
        elif what == "power":
            if act[1] == "suspend":
                self.do_suspend()
            else:
                self.ask_power(act[1])
        elif what == "netmenu":
            self.open_picker("net", ssid=act[1])
        elif what == "devmode":
            self.open_devmode()  # devmode.py
        elif what == "hwbench":
            self.open_hwbench("settings")
        elif what == "tz":
            self.open_tz()  # the regions, then the cities (timezone.py)
        elif what == "netjoin":
            x = self.network_of(act[1])
            if x and x["saved"]:
                self.open_picker("net", ssid=act[1])  # Join, Forget
            else:
                self.choose_network(act[1], "settings")

    def bt_name(self, address):
        device = next((p for p in self.bt_pads + self.bt_audio if p["address"] == address), {})
        return safe(device.get("name") or address, 60)

    # Lists over Settings, chosen from as the power menu is: the TV's modes
    # (a TV can offer 44, and listed in Display they would push other
    # settings off the screen), Screen off after, and a pad's Test and
    # Forget.
    def picker_items(self, kind=None):
        """[(id, name, detail)] for the picker's kind. The TV's: Automatic
        first, saying what it would pick (and that mode not listed again
        unless it's the player's own), then every mode the TV offers."""
        kind = kind or (self.picker or {}).get("kind", "modes")
        if kind == "update_channel":
            return [("stable", "Stable", ""), ("beta", "Beta", "Include pre-release console updates.")]
        if kind == "channel_default":
            return [("stable", "Stable only", ""), ("prerelease", "Include pre-releases", lib.PRERELEASE_NOTE)]
        if kind == "channel":
            rec = self.picker_game() or {}
            default = rec.get("default_channel")
            default = default if default in lib.CHANNELS else self.default_channel
            return [("default", f"Console default ({lib.CHANNEL_WORDS[default]})", ""),
                    ("stable", lib.CHANNEL_WORDS["stable"], ""),
                    ("prerelease", lib.CHANNEL_WORDS["prerelease"], lib.PRERELEASE_NOTE)]
        if kind == "version":
            out = []
            for r in lib.releases(self.picker_game() or {}):
                words = (["Pre-release"] if r["prerelease"] else []) + ([lib.fmt_size(r["size"])] if r["size"] else [])
                out.append((r["tag"], r["tag"], " · ".join(words)))
            return out
        if kind == "background":
            return [(key, label, "Local time" if key == "auto" else "") for key, label in APPEARANCE.items()]
        if kind == "wallpaper":
            return [(key, label, "Follows game art" if key == "cover" else "") for key, label in WALLPAPERS.items()]
        if kind == "screen_off":
            return [(s, label, "") for s, label in SCREEN_OFF_CHOICES]
        if kind == "auto_sleep":
            return [(s, label, "") for s, label in AUTO_SLEEP_CHOICES]
        if kind == "auto_poweroff":
            return [(s, label, "") for s, label in AUTO_POWEROFF_CHOICES]
        if kind == "stick_lights_color":
            items = [("off", "Off", "")] + [(hex_code, name, "") for hex_code, name in STICK_LIGHT_COLORS]
            sl = self.sys.get("stick_lights") or {}
            cur = sl.get("color")
            if sl.get("enabled") and cur and cur not in STICK_LIGHT_COLOR_NAMES:
                items.append((cur, cur.upper(), ""))
            return items
        if kind == "stick_lights_mode":
            modes = (self.sys.get("stick_lights") or {}).get("modes") or ()
            return [(m, STICK_LIGHT_MODES.get(m, m.capitalize()), "") for m in modes]
        if kind == "btaudio":
            return self.audio_picker_items((self.picker or {}).get("address"))
        if kind == "pad":
            p = self.picker or {}
            items = [("test", "Test", "")] if self.pad_by_key(p.get("key")) else []
            if self.bt.up and self.bt_pad_by_key(p.get("address")):
                items.append(("disconnect", "Disconnect", ""))
            return items + [("forget", "Forget", "")]
        if kind == "net":
            return self.net_picker_items((self.picker or {}).get("ssid"))
        if kind in ("tzregion", "tzcity"):
            return self.tz_items(kind, (self.picker or {}).get("region"))
        o = self.output()
        if not o or not o["modes"]:
            return []
        mine, auto = (o["override"] or {}).get("id"), o["auto"]
        items = [("auto", "Automatic", auto["name"] if auto else "")]
        items += [(m["id"], m["name"], "") for m in o["modes"]
                  if not (auto and m["id"] == auto["id"] and m["id"] != mine)]
        return items

    def picker_chosen(self, kind=None):
        """The id ticked: the mode in use, or Screen off after's setting;
        a pad's list has none."""
        kind = kind or (self.picker or {}).get("kind", "modes")
        if kind == "update_channel":
            return self.system_update.get("channel", "stable")
        if kind == "channel_default":
            return self.default_channel
        if kind == "channel":
            return lib.channel_override(self.picker_game() or {}) or "default"
        if kind == "version":
            return lib.installed_tag(self.picker_game() or {})
        if kind == "background":
            return self.background
        if kind == "wallpaper":
            return self.wallpaper
        if kind == "screen_off":
            return self.screen_setting()
        if kind == "auto_sleep":
            return self.auto_sleep_setting()
        if kind == "auto_poweroff":
            return self.auto_poweroff_setting()
        if kind == "stick_lights_color":
            sl = self.sys.get("stick_lights") or {}
            return sl.get("color") if sl.get("enabled") else "off"
        if kind == "stick_lights_mode":
            return (self.sys.get("stick_lights") or {}).get("mode")
        if kind in ("pad", "net", "btaudio"):
            return None
        if kind in ("tzregion", "tzcity"):
            return self.tz_chosen(kind)
        o = self.output() or {}
        return (o.get("override") or {}).get("id") or "auto"

    def picker_game(self):
        """The game a picker over Game info is for: its page's record, while
        that page is up."""
        gid = (self.picker or {}).get("id")
        return self.page_rec if gid and gid == self.page and self.screen == "game" else None

    def open_picker(self, kind="modes", focus=None, **more):
        """The list for kind, on the one chosen, or on focus."""
        self.picker = {"kind": kind, **more}  # what picker_items reads for a pad's list
        if kind == "wallpaper":
            # Both preview values live only in the picker until confirmed.
            self.picker["strength"] = self.wallpaper_strength
        items = self.picker_items(kind)
        if not items:
            self.picker = None
            return
        ids = [i for i, _, _ in items]
        chosen = self.picker_chosen(kind) if focus is None else focus
        at = ids.index(chosen) if chosen in ids else 0
        self.picker.update(idx=at, first=max(0, min(at - PICKER_SHOWN // 2, len(items) - PICKER_SHOWN)))
        self.log("picker_open", list=kind, items=len(items), focus=at)

    def press_picker(self, action):
        """Up and down along the list, A chooses (a mode goes on trial: the
        Keep dialog follows), B goes back to Settings."""
        items = self.picker_items()
        if not items or not self.picker_on_screen():
            self.picker = None
            return
        i = max(0, min(self.picker["idx"], len(items) - 1))
        if self.picker["kind"] == "wallpaper" and action in ("left", "right"):
            if items[i][0] != "flat":
                step = STRENGTH_STEP if action == "right" else -STRENGTH_STEP
                self.picker["strength"] = max(STRENGTH_STEP, min(100, self.picker["strength"] + step))
            return
        if action in ("up", "down") or (action in ("lb", "rb") and self.picker["kind"] == "tzcity"):
            if action in ("up", "down"):
                j = max(0, min(len(items) - 1, i + (1 if action == "down" else -1)))
            else:
                j = self.tz_letter(items, i, 1 if action == "rb" else -1)
            if j != i:
                self.picker["idx"] = j
                self.log("focus_moved", screen="picker", **{"from": i, "to": j})
        elif action == "back" and self.picker["kind"] == "tzcity":
            self.log("picker_close", why="back", list="tzcity")
            self.tz_back(self.picker.get("region"))  # to the regions, on this one
        elif action == "back":
            self.picker = None
            self.log("picker_close", why="back")
        elif action == "confirm":
            ticked = self.picker_chosen()
            p, self.picker = self.picker, None
            chosen = items[i][0]
            self.log("picker_close", why="chosen", list=p["kind"], chosen=chosen)
            if p["kind"] == "update_channel":
                if chosen == "beta":
                    self.authorize("update_set_channel", "beta", "Switch to the Beta channel",
                                   lambda **grant: self.sup.send(cmd="update_set_channel", channel="beta", **grant))
                else:
                    self.sup.send(cmd="update_set_channel", channel=chosen)
            elif p["kind"] == "channel_default":
                if chosen != self.default_channel:
                    self.set_default_channel(chosen)
            elif p["kind"] == "channel":
                if chosen != ticked:
                    self.set_channel(p["id"], None if chosen == "default" else chosen)
            elif p["kind"] == "version":
                self.choose_version(p["id"], chosen)
            elif p["kind"] == "background":
                self.set_background(chosen)
            elif p["kind"] == "wallpaper":
                self.wallpaper = chosen
                if chosen != "flat":
                    self.wallpaper_strength = p["strength"]
                self.keep_place()
            elif p["kind"] == "screen_off":
                self.send_system("set_screen_off", seconds=chosen)
            elif p["kind"] == "auto_sleep":
                self.send_system("set_auto_sleep", seconds=chosen)
            elif p["kind"] == "auto_poweroff":
                self.send_system("set_auto_poweroff", seconds=chosen)
            elif p["kind"] == "stick_lights_color":
                if chosen == "off":
                    self.send_system("stick_lights", enabled=False)
                else:
                    self.send_system("stick_lights", enabled=True, color=chosen)
            elif p["kind"] == "stick_lights_mode":
                self.send_system("stick_lights", mode=chosen)
            elif p["kind"] == "pad" and chosen == "test":
                self.open_padtest(p["key"])
            elif p["kind"] == "pad" and chosen == "disconnect":
                if not self.disconnect_bt_pad(p["address"], why="manual", key=p.get("key")):
                    self.say(NO_BT)
            elif p["kind"] == "tzregion":
                self.open_picker("tzcity", region=chosen)
            elif p["kind"] == "tzcity":
                self.choose_tz(chosen)
            elif p["kind"] == "net" and chosen == "join":
                self.start_join(p["ssid"], None, "settings")
            elif p["kind"] == "net" and chosen == "password":
                self.open_wifipass(p["ssid"], "settings")
            elif p["kind"] == "net":
                self.ask_forget_net(p["ssid"])
            elif p["kind"] == "btaudio" and chosen != "forget":
                self.audio_action(chosen, p["address"])
            elif p["kind"] in ("pad", "btaudio"):
                self.confirm = {"cmd": "forget", "id": p["address"], "name": self.bt_name(p["address"])}
                if p["kind"] == "btaudio":
                    self.confirm["audio"] = True
                self.log("confirm_open", cmd="forget", id=p["address"])
            else:
                self.send_system("set_mode", mode=chosen, output=self.output()["name"])

    def picker_title(self):
        p = self.picker or {}
        if p.get("kind") == "background":
            return "Appearance"
        if p.get("kind") == "wallpaper":
            return "Background"
        if p.get("kind") == "screen_off":
            return "Screen off after"
        if p.get("kind") == "auto_sleep":
            return "Auto sleep"
        if p.get("kind") == "auto_poweroff":
            return "Auto shut down"
        if p.get("kind") == "stick_lights_color":
            return "Stick lights"
        if p.get("kind") == "stick_lights_mode":
            return "Stick lights effect"
        if p.get("kind") in ("pad", "btaudio"):
            return self.bt_name(p.get("address"))
        if p.get("kind") == "net":
            return safe(p.get("ssid") or "", 64)
        if p.get("kind") == "tzregion":
            return "Time zone"
        if p.get("kind") == "tzcity":
            return safe(p.get("region") or "", 40)
        if p.get("kind") == "update_channel":
            return "Console update channel"
        if p.get("kind") == "channel_default":
            return "Pre-releases"
        if p.get("kind") == "channel":
            return "Release channel"
        if p.get("kind") == "version":
            return "Choose a version"
        if (self.sys.get("display") or {}).get("brightness"):
            return "Display mode"
        return "TV mode"

    def picker_on_screen(self):
        """Settings' lists over Settings (and the first-time TV setup);
        a game's over its own Game info, and only while it's up."""
        p = self.picker or {}
        if p.get("kind") in ("stick_lights_color", "stick_lights_mode"):
            return self.screen == "settings" and bool(self.sys.get("stick_lights"))
        if p.get("kind") in GAME_PICKERS:
            return self.picker_game() is not None
        return self.screen in ("settings", "setuptv")

    def picker_view(self):
        """{title, rows: [{label, detail, check, focused}], more: "1-7 of
        44"}, the rows cut to PICKER_SHOWN around the focus, or {}."""
        if not self.picker or not self.picker_on_screen() or not self.at_screens() or self.prompt or self.devpair_shown():
            return {}
        items = self.picker_items()
        if not items:
            return {}
        n = len(items)
        i = self.picker["idx"] = max(0, min(self.picker["idx"], n - 1))
        first = max(0, min(self.picker["first"], n - PICKER_SHOWN))
        first = self.picker["first"] = max(i - PICKER_SHOWN + 1, min(first, i))
        chosen = self.picker_chosen()
        is_color = self.picker.get("kind") == "stick_lights_color"
        rows = [{"label": safe(name, 80), "detail": safe(detail, 80), "check": mid == chosen, "focused": k == i,
                 "swatch": mid if is_color and mid != "off" else ""}
                for k, (mid, name, detail) in enumerate(items)][first:first + PICKER_SHOWN]
        view = {"title": self.picker_title(), "rows": rows,
                "more": f"{first + 1}–{min(n, first + PICKER_SHOWN)} of {n}" if n > PICKER_SHOWN else ""}
        if self.picker["kind"] == "wallpaper":
            view.update(wallpaper=items[i][0], strength=self.picker["strength"],
                        apply=self.glyph("A"), cancel=self.glyph("B"))
        return view

    def set_background(self, mode):
        if mode in APPEARANCE and mode != self.background:
            self.background = mode
            self.keep_place()

    # A section's settings: groups of rows with optional headings.
    # A row's act is what A (or left
    # and right) does on it: a tuple, also how its focus is kept while the
    # rows change under it; None on a row that's only to read.
    @staticmethod
    def setting_row(kind, label, detail="", act=None, check=False, tone="", icon="", level=-1.0, player="",
                    signal=-1, lock=False, swatch="", opens=False, hint=""):
        """kind: "toggle" (on or off), "picker" (what's
        chosen; A opens the list to choose from), "action" (an optional
        level from 0 to 1 shows progress inside the button),
        "pad" (with its player after its name), "volume" (a bar at level,
        0 to 1), "bar" (the same, under the words), "info" (a label and
        its value, detail) or "net" (a network: its signal, 0 to 4 bars,
        and a lock when it's secured).
        A hint follows focus. Group notes stay visible for status and warnings."""
        if act:
            opens = opens or kind == "picker" or act[0] in SETTING_DETAILS or act[0] in (
                "manage_games", "devmode", "pair", "order", "padmenu", "test",
                "audiopair", "btaudio", "netmenu", "itch_connect") or (act[0] == "parent" and act[1] != "lock")
        return {"kind": kind, "label": safe(label, 120), "player": player, "detail": safe(detail, 200), "act": act,
                "opens": opens, "interactive": act is not None,
                "check": check, "tone": tone, "icon": icon, "level": float(level), "signal": signal, "lock": lock,
                "swatch": swatch, "hint": hint}

    @staticmethod
    def setting_group(label="", rows=(), note="", tone="muted", window=0):
        """window: rows in view at once, scrolled to the focus (0: all)."""
        return {"label": label, "rows": list(rows), "note": safe(note, 400), "tone": tone, "window": window}

    def setting_groups(self):
        if self.settings_detail == "development":
            return [self.development_group()]
        return {"display": self.display_groups, "sound": self.sound_groups, "controllers": self.controller_groups,
                "network": self.network_groups, "storage": self.storage_groups, "system": self.system_groups,
                "updates": self.update_groups, "about": self.about_groups, "parent": self.parental_groups,
                "accounts": self.itch_settings}[self.section()]()

    def setting_acts(self):
        return [r["act"] for g in self.setting_groups() for r in g["rows"] if r["act"]]

    def setting_index(self, acts):
        """The focused row among acts: the same setting while it's there,
        else the same place."""
        if self.pane_key in acts:
            self.pane_idx = acts.index(self.pane_key)
        else:
            self.pane_idx = max(0, min(self.pane_idx, len(acts) - 1))
            self.pane_key = acts[self.pane_idx]
        return self.pane_idx

    def display_groups(self):
        """Brightness (on handhelds with an internal panel), the display/TV mode
        picker, Screen off after, Appearance, and Background."""
        R, G = self.setting_row, self.setting_group
        rows = []
        br = (self.sys.get("display") or {}).get("brightness")
        if br and br.get("percent") is not None:
            pct = br["percent"]
            writable = br.get("writable") is True
            rows.append(R("volume", "Brightness", f"{pct}%", ("brightness",) if writable else None,
                          level=pct / 100, tone="" if writable else "muted"))
        note = ""
        tone = "muted"
        o = self.output()
        if not self.system.up:
            note = NO_SYSTEM
            tone = "bad"
        elif not o or not o["modes"]:
            err = (self.sys.get("display") or {}).get("error")
            note = f"No display information: {err}" if err else "No display information yet."
            if err:
                tone = "bad"
        else:
            mode = o["override"] or o["auto"] or o["mode"] or {}
            title = "Display mode" if br else "TV mode"
            value = mode.get("name", "")
            if not o["override"]:
                value = "Automatic" + (" · " + value if value else "")
            mode_4k = self.offer_4k60_mode()
            hint = f"Try 4K at {format_hz(mode_4k['hz'])} Hz for sharper menus." if mode_4k else ""
            rows.append(R("picker", title, value, ("modes",), hint=hint))
        off = self.screen_setting()
        label = dict(SCREEN_OFF_CHOICES).get(off) or lib.plural(round(off / 60), "minute")
        idle_action, idle_after = self.idle_power_setting()
        _, game_off = self.sleep_times(idle_after if idle_action == "suspend" else None, playing=True)
        strength = "" if self.wallpaper == "flat" else f" · {self.wallpaper_strength}%"
        rows.extend([R("picker", "Screen off after", label, ("screen_off",),
                       hint=f"Games pause first, after {self.idle_duration_label(game_off, ())} idle." if game_off else ""),
                     R("picker", "Appearance", APPEARANCE[self.background], ("background",)),
                     R("picker", "Background", WALLPAPERS[self.wallpaper] + strength, ("wallpaper",))])
        return [G(rows=rows, note=note, tone=tone)]

    def sound_groups(self):
        R, G = self.setting_row, self.setting_group
        if not self.system.up:
            return [G(note=NO_SYSTEM, tone="bad")]
        s = self.sys.get("sound") or {}
        vol = s.get("volume")
        if vol is None:
            err = s.get("error")
            return [G(note=f"No sound information: {err}", tone="bad") if err else G(note="No sound information yet.")]
        muted = s.get("muted") is True
        out = [G(rows=[R("volume", "Volume", "Muted" if muted else f"{vol}%", ("volume",), level=vol / 100,
                         tone="muted" if muted else ""),
                       R("toggle", "Mute", "On" if muted else "Off", ("mute",), muted)])]
        if s.get("output"):
            out.append(G(rows=[R("info", "Audio output", s["output"])]))
        return out + self.audio_groups()

    def controller_groups(self):
        """Pair a controller, then the pads: those playing by player
        number, then the rest paired over Bluetooth. A on a connected
        paired one offers Test and Forget, on one that
        isn't connected asks to forget it, and on one by cable (nothing
        to forget) opens Test."""
        R, G = self.setting_row, self.setting_group
        connected = {p["key"].lower(): p for p in self.pads}
        out = [G(note=NO_BT, tone="bad")] if not self.bt.up else []
        actions = [R("action", "Pair a controller", act=("pair",), icon="add")]
        if self.pads:
            actions.append(R("action", "Change player order", act=("order",), icon="order"))
        out.append(G(rows=actions))
        pads = []  # (slot or None, row)
        for pad in self.bt_pads:
            address = pad["address"]
            p = connected.pop(address.lower(), None)
            name = safe(pad.get("name") or (p or {}).get("name") or address, 60)
            slot = slot_of((p or {}).get("slot"))
            detail, tone = self.pad_state(p, pad.get("connected") is True, pad.get("battery"), "Connected")
            act = ("padmenu", address, p["key"] if p else address) if (p or (self.bt.up and pad.get("connected") is True)) else ("forget", address)
            pads.append((slot, R("pad", name, detail, act, tone=tone, icon="pad", player=self.player(slot))))
        for key, p in connected.items():
            slot = slot_of(p.get("slot"))
            detail, tone = self.pad_state(p, True, None, "Wired")
            pads.append((slot, R("pad", safe(p.get("name") or "Controller", 60), detail, ("test", p["key"]),
                                 tone=tone, icon="pad", player=self.player(slot))))
        rows = [row for _, row in sorted(pads, key=lambda s: (s[0] is None, s[0] or 0))]
        sl = self.sys.get("stick_lights")
        pad_window = (1 if not self.bt.up else 2) if sl else PADS_SHOWN
        out.append(G("Devices", rows or [R("info", "No controllers yet")], window=pad_window))
        if sl:
            writable = sl["writable"]
            enabled = sl["enabled"]
            color = sl["color"]
            sl_rows = [R("picker", "Color", self.stick_light_color_label(color) if enabled else "Off",
                         ("stick_lights_color",) if writable else None, swatch=color if enabled else "")]
            if enabled and len(sl["modes"]) > 1:
                sl_rows.append(R("picker", "Effect", STICK_LIGHT_MODES.get(sl["mode"], sl["mode"].capitalize()),
                                 ("stick_lights_mode",) if writable else None))
            if enabled:
                br = sl["brightness"]
                sl_rows.append(R("volume", "Brightness", f"{br}%",
                                 ("stick_lights_brightness",) if writable else None,
                                 level=br / 100, tone="" if writable else "muted"))
            out.append(G("Stick lights", sl_rows,
                         note="" if writable else "Stick lights can't be changed right now."))
        return out

    @staticmethod
    def pad_state(p, connected, battery, plain):
        """What a pad's row says at its right end, from couchmix-input's p
        if it lists the pad, else from couchmix-bt; plain when there's
        nothing more to say of a connected pad."""
        if p and p.get("silent"):
            return "Not responding", "coral"
        b = battery_text((p or {}).get("battery") or battery)
        if p or connected:
            return (f"Battery {b}" if b else plain), "muted"
        return "Not connected", "muted"

    def storage_groups(self):
        R, G = self.setting_row, self.setting_group
        st = self.storage or {}
        free, total = number(st.get("free")), number(st.get("total"))
        manage = [G(rows=[R("action", "Manage games", act=("manage_games",))])] if self.has_library else []
        if free is None:
            return [G(note="The console hasn't said yet." if self.sup.up else "Waiting for the console..."), *manage]
        low = self.storage_low()
        size = lib.fmt_size
        reserve = size(st.get("reserve"))
        rows = []
        if total:
            used = max(0, total - free)
            rows.append(R("bar", f"{size(used)} used", f"{size(free)} free", level=used / total,
                          tone="coral" if low else ""))
            rows.append(R("info", "Total capacity", size(total)))
        else:
            rows.append(R("info", "Available space", size(free), tone="coral" if low else ""))
        rows += [R("info", k, v or "Not known", tone="" if v else "muted") for k, v in (
            ("Games", size(st.get("games_bytes"))), ("Saves", size(st.get("saves_bytes"))))]
        data = number(st.get("data_bytes"))
        if data:
            rows.append(R("info", "Downloaded game data", size(data)))
        # Downloads that stopped part way keep what they got, to resume:
        # with big games that's gigabytes. The game's Discard download
        # gives it back, and Delete takes it with the game.
        parts = number(st.get("downloads_bytes"))
        if parts:
            rows.append(R("info", "Unfinished downloads", size(parts)))
        runtimes = number(st.get("runtimes_bytes"))
        if runtimes:
            rows.append(R("info", "Game runtimes", size(runtimes)))
        # Each game's shared shader caches and per-profile XDG caches, up to
        # 128 MiB per mounted cache directory, gone when the game is uninstalled.
        caches = number(st.get("caches_bytes"))
        if caches:
            rows.append(R("info", "Game caches", size(caches)))
        rows.append(R("info", "Reserved for saves and logs", reserve or "Not known"))
        return [G(rows=rows, note="Low storage. Delete a game to free space." if low else "",
                  tone="bad"), *manage]

    def about_groups(self):
        R, G = self.setting_row, self.setting_group
        report = [R("action", "Report a problem", REPORT_DETAIL, ("report",))] if self.manual_reports else []
        if not self.system.up:
            return [G(rows=report, note=NO_SYSTEM, tone="bad")]
        device = self.sys.get("device", {})
        versions = (self.sys_info or {}).get("versions")
        model = device.get("model") or (string(versions.get("model")) if isinstance(versions, dict) else None)
        facts = [R("info", k, val, tone="" if known else "muted") for k, val, known in self.identity_rows()]
        version = self.system_update.get("current_version")
        if version:
            facts.append(R("info", "Version", f"v{version}"))
        if model:
            facts.append(R("info", "Model", model))
        perf_label = self.hardware_performance_label()
        if perf_label:
            facts.append(R("info", "Performance", perf_label))
        dev = R("action", devmode.TITLE, "On" if self.dev.get("on") else "Off", ("devmode",))
        rebench = ([R("action", "Re-run performance test", perf_label or "Not measured", ("hwbench",))]
                   if self.hardware_bench_available() else [])
        details = R("action", SETTING_DETAILS["technical"], "Hardware warning" if device.get("warnings") else "",
                    ("technical",), tone="bad" if device.get("warnings") else "")
        return [G(rows=facts), G(rows=[dev, details, *rebench, *report])]

    def technical_rows(self):
        """The diagnostic values on About's read-only second level."""
        i = self.sys_info or {}
        v = i.get("versions") if isinstance(i.get("versions"), dict) else {}
        temp = number(i.get("temperature_c"))
        device = self.sys.get("device", {})
        throttled = self.throttle_text(i.get("throttled"))
        facts = [("Hardware", warning) for warning in device.get("warnings", [])]
        facts += [("OS", v.get("os")), ("Kernel", v.get("kernel")), ("labwc", v.get("labwc"))]
        if self.system_update.get("active_slot"):
            facts.append(("System slot", "Slot " + self.system_update["active_slot"]))
        facts += [("Launcher", v.get("launcher")), ("System", v.get("system")), ("Runner", v.get("runner")),
                  ("Console", v.get("console")), ("Uptime", fmt_uptime(i.get("uptime_s"))),
                  ("Temperature", None if temp is None else f"{temp:.0f} °C")]
        if device.get("has_throttle_sensor", throttled is not None or not self.sys_info):
            facts.append(("Throttled", throttled))
        return [self.setting_row("info", key, value if isinstance(value, str) and value else "Not known",
                                 tone="bad" if key == "Hardware" else "" if value else "muted")
                for key, value in facts]

    @staticmethod
    def idle_duration_label(seconds, choices):
        found = dict(choices).get(seconds)
        if found:
            return found
        if seconds % 3600 == 0:
            return lib.plural(seconds // 3600, "hour")
        return lib.plural(max(1, round(seconds / 60)), "minute")

    def system_groups(self):
        R, G = self.setting_row, self.setting_group
        actions = (["suspend"] if self.can_suspend() else []) + ["reboot", "poweroff"]
        if self.sys.get("device", {}).get("can_firmware_setup"):
            actions.append("firmware_setup")
        if self.can_suspend() and not self.docked:
            label = self.idle_duration_label(self.auto_sleep_setting(), AUTO_SLEEP_CHOICES)
            idle = R("picker", "Auto sleep", label, ("auto_sleep",))
        else:
            label = self.idle_duration_label(self.auto_poweroff_setting(), AUTO_POWEROFF_CHOICES)
            hint = ("Auto sleep pauses when docked so wireless controllers can wake the TV."
                    if self.can_suspend() else "")
            idle = R("picker", "Auto shut down", label, ("auto_poweroff",), hint=hint)
        power = G("Power", [idle, *(R("action", POWER_WORDS[a][0], act=("power", a)) for a in actions)])
        development = R("action", SETTING_DETAILS["development"], act=("development",))
        return [*self.tz_groups(), power, G(rows=[development])]

    def settings_hints(self, row, has_actions, pages):
        hints = []
        if self.settings_detail == "technical":
            if pages > 1:
                hints.append({"key": "vertical", "label": "Change page"})
        elif row and row["kind"] == "volume":
            hints.append({"key": "horizontal", "label": "Adjust " + row["label"].lower()})
        elif has_actions:
            label = "Select"
            if row:
                if row["kind"] == "picker":
                    label = "Change"
                elif row["kind"] == "toggle":
                    label = "Turn off" if row["check"] else "Turn on"
                elif self.pane_key[0] == "forget":
                    label = "Forget…"
                elif self.pane_key[0] in ("report", "report_rollback"):
                    label = "Send report"
                elif self.pane_key[0] == "update_check":
                    label = "Check for updates"
                elif row["opens"]:
                    label = "Open"
                elif row["kind"] == "net":
                    label = "Connect"
                else:
                    label = "Confirm"
            hints.append({"key": self.glyph("A"), "label": label})
        return [*hints, {"key": self.glyph("B"), "label": "Back"}]

    def settings_view(self):
        """Settings: the sections, the focused one, and its settings, the
        focused row marked (when the focus is among them), long lists cut
        to their window."""
        if self.screen != "settings":
            return {}
        sections = self.sections()
        focus = self.set_sel
        title = SETTING_DETAILS.get(self.settings_detail, sections[focus][1])
        pages = 0
        if self.settings_detail == "technical":
            rows = self.technical_rows()
            pages = (len(rows) + DETAILS_PER_PAGE - 1) // DETAILS_PER_PAGE
            self.technical_page = min(self.technical_page, pages - 1)
            start = self.technical_page * DETAILS_PER_PAGE
            groups = [self.setting_group(rows=rows[start:start + DETAILS_PER_PAGE])]
            if pages > 1:
                title += f" · {self.technical_page + 1} of {pages}"
        else:
            groups = self.setting_groups()
        acts = [r["act"] for g in groups for r in g["rows"] if r["act"]]
        pane = self.pane and bool(acts)
        key = acts[self.setting_index(acts)] if pane else None
        focused = None
        for g in groups:
            for r in g["rows"]:
                act = r.pop("act")
                r["focused"] = act == key and key is not None
                if r["focused"]:
                    focused = r
            n, w = len(g["rows"]), g.pop("window")
            g["more"] = ""
            if w and n > w:
                # Return to the first row when focus moves back to the sections.
                at = next((k for k, r in enumerate(g["rows"]) if r["focused"]), None if pane else 0)
                first = max(0, min(self.rows_first, n - w))
                if at is not None:
                    first = at if at < first else at - w + 1 if at >= first + w else first
                self.rows_first = first
                g["rows"] = g["rows"][first:first + w]
                g["more"] = f"{first + 1}–{first + w} of {n}"
        return {"focus": focus, "pane": pane or self.settings_detail is not None,
                "title": title, "groups": groups, "hints": self.settings_hints(focused, bool(acts), pages),
                "sections": [{"label": label} for _, label in sections]}

    @staticmethod
    def throttle_text(t):
        if not isinstance(t, dict):
            return None
        now = [safe(x, 40) for x in t.get("now") or [] if isinstance(x, str)]
        before = [safe(x, 40) for x in t.get("since_boot") or [] if isinstance(x, str)]
        if now:
            return "Yes: " + ", ".join(now)
        if before:
            return "Not now. Since it started: " + ", ".join(before)
        return "No"

    # Storage running low.
    def storage_low(self):
        free = number((self.storage or {}).get("free"))
        return free is not None and free < LOW_STORAGE

    def check_storage(self):
        """A toast once when free space drops under LOW_STORAGE, and again
        only after there's been a quarter more than that."""
        if self.installer.get("available") or self.system_update.get("reason") == "live_usb":
            return
        free = number(self.storage.get("free"))
        if free is None:
            return
        if free < LOW_STORAGE and not self.low_storage:
            self.say(f"Storage is almost full: {lib.fmt_size(free)} free. Delete a game to make room.")
        self.low_storage = free < LOW_STORAGE or (self.low_storage and free < LOW_STORAGE * 1.25)

    # ── home's place and display preferences, across restarts (launcher-state.json) ──
    def restore_place(self):
        p = read_place(self.place_path) if self.place_path else None
        if not p:
            return
        self.update_notified = p.get("update_notice")
        self.rollback_notified = p.get("rollback_notice")
        self.background = p["background"]
        self.wallpaper = p["wallpaper"]
        self.wallpaper_strength = p["wallpaper_strength"]
        self.row_key, self.row_idx = p["focus"], p["index"]
        self.places = {k: dict(v) for k, v in p["places"].items() if k != p["profile"]}
        self.place_pending = self.place_saved = p
        self.log("place_restored", focus=list(p["focus"]) if p["focus"] else None, index=p["index"],
                 background=self.background, profile=p["profile"])

    def place_arrived(self):
        """The library is in. A restored game that's gone leaves focus at
        its position."""
        p, self.place_pending = self.place_pending, None
        if p:
            if self.row_key not in [k for k, _ in self.row_items()]:
                self.row_idx = p["index"]
            self.row_index()
            self.keep_place()

    def place(self):
        """Home's place for the profile playing (and which it is, once the
        supervisor has said), the other profiles' places, and display preferences."""
        return {**({"update_notice": self.update_notified} if self.update_notified else {}),
                **({"rollback_notice": self.rollback_notified} if self.rollback_notified else {}),
                "focus": self.row_key, "index": self.row_idx,
                "background": self.background,
                "wallpaper": self.wallpaper, "wallpaper_strength": self.wallpaper_strength,
                "profile": self.profile if self.profile is not None else (self.place_saved or {}).get("profile"),
                "places": {k: dict(v) for k, v in self.places.items()}}

    def keep_place(self):
        """Book a save of the place, if it moved. Called on every refresh
        (home_view), once the restored place has met the library, and when
        display preferences change."""
        if self.place_path and not self.place_due and self.place() != self.place_saved:
            self.place_due = True
            self.timer(PLACE_SAVE_S, self.save_place)

    def save_place(self):
        self.place_due = False
        place = self.place()
        if place == self.place_saved:
            return
        self.place_saved = place
        try:
            write_place(self.place_path, place)
        except OSError as e:
            self.log("place_error", error=str(e))
