#!/usr/bin/env python3
"""couchmix-input: every gamepad, for whichever UI is in front.

The pad handling as a service with no window, so any UI only needs
sockets. It reads every pad through
SDL2's joystick and game controller subsystems (nothing else is
initialized: no video, no audio), with the same hints a game's jail sets
(runner/jail.py), and:

  - keys each pad by its input node's uniq, else its phys, and numbers
    players in connection order;
  - hands the numbering to the supervisor, takes the game's numbering back
    when the game ends, and lights each pad's player LEDs;
  - reads Home from the raw joystick button, not SDL's controller Guide
    (SDL holds Guide's release for 250 ms and drops a second press inside
    it), with Start held for 2 s as Home on a pad that has none;
  - follows each pad's labels for confirm and back: on a Nintendo-layout
    pad A (the right button) confirms and B (the bottom one) goes back;
  - logs each new pad's report count over its first 30 s, so a pad that
    connects and then sends nothing shows;
  - sends Home to the supervisor itself (pause while a game runs, leave a
    game overlay for Home, resume from Home), so a UI that's hidden or
    stalled can't delay it;
  - notices a streaming pad going silent and tells the supervisor;
  - streams one pad's buttons, sticks and triggers to a client that asks,
    for the launcher's controller test, and while it does, drives that
    pad's motors from its own triggers;
  - rumbles a Switch pad (hid-nintendo's) by writing its hidraw node:
    through the kernel each packet waits about 5 s in hid-nintendo's rate
    limiter, and the 8BitDo feels nothing. Other pads rumble through SDL;
  - gives a game its pads (virtualpad.py): for each player
    slot a uinput clone of the real pad in it (its name, IDs and buttons,
    so the game's SDL takes it for that pad), made as the game launches,
    fed the real pad's own input but Home while the game has the pads
    (launching, running), let go at a pause, and gone when it ends. The
    game's jail sees only clones, and a game's rumble on one comes back to
    the real pad's motors. A pad that drops keeps its slot and its clone,
    for when it comes back; a new one takes the next free slot. Once a
    launching game's clones are made it says pads_ready, and the
    supervisor starts the game: one that looks for pads only as it starts
    (Neverball) finds them there. Each clone's node is event<slot>, so the
    game orders the pads it finds at the start as the slots are (GLFW
    orders them by name); one that comes mid-game is added after them.

It sleeps until a pad's event node has input, /dev/input changes, or a timer
is due (key repeat, the Start hold, the silence watchdog, a pad test's
latest state), so it costs nothing while nobody touches a pad.

Events (service -> every client), one JSON object per line:
  {"event": "pads", "t": T, "state": "idle", "pads": [{"key": ...,
      "slot": 0, "name": ..., "battery": "80%" | null, "has_home": true,
      "silent": false, "layout": "nintendo|playstation|xbox|generic",
      "builtin": false}, ...]}
      on connect and whenever a pad, its slot, battery or silence changes;
      ordered by slot. slot is the library's numbering, or the game's while
      one runs (null for a pad the game hasn't numbered). state is the
      supervisor's that the slots are for, null without one. When a game
      ends, the supervisor has the new slots before "idle" says so. layout is what
      its buttons say, for a UI's hints: SDL's controller type, else the
      vendor (057E Nintendo, 054C Sony, 045E Microsoft).
  {"event": "press", "t": T, "action": A, "slot": 0, "key": ..., "repeat": false,
      "via": "button|stick|hold"}
  {"event": "release", "t": T, "action": A, "slot": 0, "key": ...}
      A is one of up down left right confirm back x y lb rb start select
      home. The face buttons follow the labels on a Nintendo-layout pad:
      A (right) is confirm, B (bottom) back, X (top) x and Y (left) y. On
      every other pad they're positions, which on Xbox and PlayStation pads
      are the same thing: the bottom button confirms, the right one goes
      back, the left one is x and the top one y. A game sees positions
      whatever the pad: its own SDL reads the pad's clone.
      Held directions, x, lb and rb repeat (repeat: true, no release
      between). The left stick is a d-pad (via "stick"). Start on a pad
      without Home presses on release, unless it was held into Home (via
      "hold"). While a game is launching or running, only home goes out,
      and back while it's launching (the starting screen's Cancel).
      A home press also has "sent": "home" | "resume" | null, what this
      service asked the supervisor for; a UI must not send it again. It's
      null with no game running or paused, and while the screen is asleep
      or a pad test is on (but never with a game playing): there Home is
      only a press.
  {"event": "game_activity", "t": T}
      While playing, tell the launcher about deliberate input at most once
      a second, without sending it the game's buttons or axis values. A
      control held still counts as well, every 10 s for up to 10 minutes.
  {"event": "pad_state", "t": T, "key": ..., "layout": ...,
      "buttons": ["a", "guide", ...], "axes": {"lx": 0, "ly": 0, "rx": 0,
      "ry": 0, "lt": 0, "rt": 0}}
      to a client testing that pad (test_pad) only: a snapshot after the
      reply, then on every change, at most once per 1/60 s with the latest
      always sent. buttons are what's held, by SDL's positions (a b x y
      back guide start ls rs lb rb up down left right misc; guide is
      Home), axes SDL's values: sticks -32768..32767, triggers 0..32767.
      {"event": "pad_state", "t": T, "key": ..., "gone": true} when the pad
      goes, which ends the test.
      While a pad is tested its triggers drive its motors: the left trigger
      the left (low-frequency) motor, the right trigger the right one, each
      as hard as it's pulled. They stop when the triggers
      are let go and when the test ends.
  {"event": "pad_idle", "t": T, "key": ..., "slot": 0 | null, "idle_s": 900.0}
      when a Bluetooth gamepad has had no real user input (buttons, triggers,
      or deliberate stick movement; ignoring motion sensors and resting stick
      drift) for --pad-idle-timeout seconds (default 900 s; 0 disables). Never
      emitted for wired/built-in pads or for the sole active pad while a game
      is launching or running. Re-emitted every 60 s if it remains untouched.
      If an idle-marked spare disconnects while another active pad remains in
      game_slots, pad_lost is suppressed so solo play is not interrupted.

Commands (client -> service), answered {"reply_to": cmd, "ok": ...}:
  {"cmd": "status"}                      -> "state", "supervisor", "slots", "pads", "game_slots"
                                         (during a game: {slot: {key, connected}}, its pads'
                                         slots, a dropped pad's kept)
  {"cmd": "dev_input", "pad": 1, "op": "state", "buttons": ["a"], "axes": [0,0,0,0,0,0]}
      On the private input socket, pad 1..4 follows the one-based CLI numbering.
      A full state report lists held positional buttons (guide for Home) and SDL-scaled
      lx, ly, rx, ry, lt, rt. Omitted controls are neutral. "connect" claims a free slot
      before launch. "release" neutralizes it for the next CLI call. "disconnect" or
      a lost connection releases its holds and reports the pad gone. One client owns
      a slot at a time. Physical controllers retain their slots.
  {"cmd": "set_slots", "slots": {"0": key, ...}}
                                         renumber the library's players (the
                                         launcher's Change player order);
                                         refused while a game is in front.
                                         With one suspended it's kept for when
                                         that game ends ("later": true), and the
                                         LEDs show it meanwhile
  {"cmd": "test_pad", "key": key}        stream that pad's state to this client
                                         (pad_state), in place of any it had;
                                         "key": null stops it, and so does the
                                         client going. "no such pad" for a key
                                         that isn't here
  {"cmd": "screen", "asleep": bool}      the launcher turned the screen off, or
                                         on. The next press of any pad wakes it
                                         and clears this, as does the client
                                         going. A tested pad's motors stop
                                         while it's off
  {"cmd": "quiet", "on": bool}           presses are logged without which they
                                         were, until off or the client goes:
                                         only this client receives presses,
                                         releases and pad snapshots during
                                         Wi-Fi password or parent PIN entry
  {"cmd": "docked", "docked": bool}      a handheld is docked to an external
                                         display (or undocked). While docked
                                         and at least one external controller
                                         is connected, built-in handheld pads
                                         are suppressed unless they already
                                         own an active game slot with no free
                                         external controller to take over.
                                         Persists across client disconnects.
  While a game has the pads (launching, running), a pad test ends, the
  motors stop, and test_pad is refused: the game's rumble
  writes the same hidraw node.

To the supervisor ($XDG_RUNTIME_DIR/couchmix.sock): status on connect
(with "makes_pads": true, so a launch waits for this service's
pads_ready), set_pads whenever the library's numbering changes, set_pads
with "later": true for an order set while a game is suspended, set_docked
when handheld dock state changes (so it survives restarts of this service),
home and resume (with lead_key when resuming from a non-slot-0 pad),
pad_lost (why: silent or removed; slot: the game's, which the supervisor's
slots never had for a pad that came mid-game) for a pad that drops while a
game runs, pads_ready ({"pads": [{"slot", "node", "dev"}, ...]}, in slot
order, the node where the game's jail finds each clone, event<slot>, and
its device's [major, minor]) once a launching game's clones are made,
slot_handover when docking/undocking hands slot 0 between a built-in pad
and an external pad mid-game, and takeover_done in reply to a supervisor
resume_takeover event (promoting a resuming pad into an absent slot 0 or an
undocked solo game's slot 0, reusing its virtual clone in-place when
hardware matches or recreating it otherwise). From it: state, to know who
owns input and slots (including promoted slots on launching),
resume_takeover, and in the status reply docked, slots and later_slots, an
order kept for after the game (one set before this service restarted).

Everything is also appended to <results>/input.jsonl with a CLOCK_MONOTONIC
timestamp, the clock the supervisor, the launcher and the runner use. Past
8 MB it becomes input.jsonl.1 and a new one starts. That includes a
pad_reports record for each pad 5, 10 and 30 s after it was added: the
input reports its node has sent so far (frames with a change in them, so a
pad nobody touches sends few), its motion sensor's (which stream the whole
time it's connected, on pads that have one) and its presses.
"""

import argparse
import ctypes
import ctypes.util
import fcntl
import json
import math
import os
import selectors
import signal
import socket
import stat
import struct
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import virtualpad  # noqa: E402

# Before SDL starts. With no window SDL doesn't drop pad input anyway; the
# hint is for parity with a game's jail. HIDAPI off: evdev and the kernel
# drivers only, or SDL would send pads its own init, LED and rumble
# commands. Button labels off: SDL's buttons are positions on every pad,
# as in a game's jail. LAYOUT_BUTTONS handles the Nintendo swap.
# No signal handlers: SIGTERM stops us.
os.environ.setdefault("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1")
os.environ.setdefault("SDL_JOYSTICK_HIDAPI", "0")
os.environ.setdefault("SDL_GAMECONTROLLER_USE_BUTTON_LABELS", "0")
os.environ.setdefault("SDL_NO_SIGNAL_HANDLERS", "1")

MAX_SLOTS = 4
LOG_MAX = 8 << 20  # input.jsonl rotates to input.jsonl.1 past this
HOME_HOLD_S = 2.0  # hold Start this long on a pad with no Home button
REPEAT_DELAY_S = 0.4
REPEAT_EVERY_S = 0.08
REPEATS = ("up", "down", "left", "right", "x", "lb", "rb")
STICK_ON, STICK_OFF = 20000, 12000  # left stick as a d-pad, with hysteresis
STICK_ACTIVE = STICK_OFF  # deliberate stick deflection for idle tracking
STICK_MOVE = 6000  # minimum delta while deflected (ignores stuck-stick drift/jitter)
TRIGGER_ACTIVE = 8000  # deliberate trigger pull for idle tracking
GAME_ACTIVITY_S = 1.0  # bound launcher wakeups even with several busy sticks
# A control held still is play too: the accelerator, a stick pushed all the
# way or turned a little. But something may be lying on the pad, so only
# for this long after its last deliberate input.
HELD_S = 600.0
HELD_EVERY_S = 10.0
STICK_HELD = 8000  # past the dead zone games use, short of STICK_ACTIVE
PAD_IDLE_TIMEOUT_S = 900.0  # 15 minutes untouched before emitting pad_idle (0 disables)
PAD_IDLE_REEMIT_S = 60.0  # re-emit pad_idle if still connected and untouched
LOST_AFTER_S = 0.5  # a pad that streams and goes this quiet has dropped
WATCH_EVERY_S = 0.05  # how often the silence watchdog reads motion sensors
BATTERY_EVERY_S = 10.0
HOTPLUG_PUMPS = (0.05, 0.2, 0.5, 1.0, 2.0)  # after /dev/input changes, for udev
BACKSTOP_S = 5.0  # pump SDL at least this often, whatever happens
SUP_RETRY_S = 0.5
CLIENT_BACKLOG = 1 << 20  # a client this far behind isn't reading: drop it
GAME_OWNS_INPUT = ("launching", "running")
GAME_OWNS_SLOTS = ("launching", "running", "paused")
# SDL_GameControllerButton -> action. GUIDE is missing on purpose: Home
# comes from the raw joystick button (see Pad.guide). SDL's buttons are
# positions: A the bottom face button, B the right, X the left, Y the top.
BUTTONS = {0: "confirm", 1: "back", 2: "x", 3: "y", 4: "select", 6: "start",
           9: "lb", 10: "rb", 11: "up", 12: "down", 13: "left", 14: "right"}
# A Nintendo-layout pad's labels are the other way round: A is the right
# button and B the bottom one, X the top and Y the left. The launcher's
# confirm and back follow the labels (on the 8BitDo, the player presses
# A, its right button, to confirm), and so do x and y, so
# a hint that says X names the button marked X.
LAYOUT_BUTTONS = {"nintendo": {**BUTTONS, 0: "back", 1: "confirm", 2: "y", 3: "x"}}
GUIDE = 5
AXIS_LEFTX, AXIS_LEFTY = 0, 1
# A pad test's names (test_pad): SDL's buttons and axes by position, in
# SDL's order. The paddles and the touchpad aren't shown.
PAD_BUTTONS = ("a", "b", "x", "y", "back", "guide", "start", "ls", "rs", "lb", "rb",
               "up", "down", "left", "right", "misc")
PAD_AXES = ("lx", "ly", "rx", "ry", "lt", "rt")
TEST_EVERY_S = 1 / 60  # at most one pad_state per pad this often

# SDL_GameControllerType, as SDL_GameControllerGetType says it (SDL 2.0.12;
# the Joy-Cons' own types from 2.24).
NINTENDO_TYPES = (5, 11, 12, 13)  # Switch Pro, Joy-Con left, right, pair
PLAYSTATION_TYPES = (3, 4, 7)  # PS3, PS4, PS5
XBOX_TYPES = (1, 2)  # Xbox 360, Xbox One
VENDORS = {0x057E: "nintendo", 0x054C: "playstation", 0x045E: "xbox"}
# Built-in handheld serial gamepads (rsinput) whose physical face buttons carry
# Nintendo legends (A right, B bottom, X top, Y left) under a generic VID/PID.
NAMED_LAYOUTS = {
    (0x2020, 0x3001, "AYN Odin3 Gamepad"): "nintendo",
}
# Known built-in handheld gamepads, used alongside udev's COUCHMIX_BUILTIN_PAD=1.
BUILTIN_PADS = frozenset({
    (0x2020, 0x3001, "AYN Odin2 Gamepad"),
    (0x2020, 0x3001, "AYN Odin3 Gamepad"),
})

# Rumble. A Switch pad hid-nintendo drives is written
# report 0x10 on its hidraw node: on a change, then every SWITCH_REFRESH_S
# while it lasts (the pad keeps its motors going ~150 ms past a packet),
# never closer than SWITCH_GAP_S (SDL's floor; faster can drop the link),
# and a silent one to stop. Any other pad goes through SDL, which runs an
# effect for as long as it's asked: SDL_RUMBLE_S at a time, renewed every
# SDL_REFRESH_S while it lasts.
SWITCH_REFRESH_S = 0.04
SWITCH_GAP_S = 0.03
SWITCH_PRODUCTS = (0x2009, 0x2006, 0x2007, 0x200E, 0x2019)  # those hid-nintendo gives rumble
SDL_RUMBLE_S = 0.25
SDL_REFRESH_S = 0.1
TRIGGER_DEAD = 1200  # a trigger at rest can read a few hundred

# A new pad's report counts go to the log this long after it was added.
REPORT_CHECKS = (5.0, 10.0, 30.0)
EVENT = struct.Struct("llHHi")  # struct input_event: a timeval, type, code, value
EV_SYN = SYN_REPORT = 0


# ── pure logic: keys, slots, buttons ──

def layout_of(ctype, vendor, product=0, name=""):
    """What a pad's face buttons say: "nintendo", "playstation", "xbox" or
    "generic". SDL's controller type first, then known built-in handheld pads,
    then the USB vendor: a third-party pad in Switch mode (the 8BitDo) says
    it's a Switch Pro Controller, with Nintendo's vendor ID."""
    if ctype in NINTENDO_TYPES:
        return "nintendo"
    if ctype in PLAYSTATION_TYPES:
        return "playstation"
    if ctype in XBOX_TYPES:
        return "xbox"
    named = NAMED_LAYOUTS.get((vendor, product, name))
    if named:
        return named
    return VENDORS.get(vendor, "generic")


def syn_reports(data):
    """How many input reports (SYN_REPORT events) are in what was read from
    an event node."""
    n = 0
    for _, _, typ, code, _ in EVENT.iter_unpack(data[:len(data) - len(data) % EVENT.size]):
        if typ == EV_SYN and code == SYN_REPORT:
            n += 1
    return n


def clean_key(key):
    """Sanitize a pad key (lowercase, control/delimiter chars to '_', max 63 chars)."""
    out = []
    for ch in key:
        if ch <= " " or ch in ",=" or ch == "\x7f":
            out.append("_")
        else:
            out.append(ch.lower())
    return "".join(out)[:63]


class Slots:
    """The library's player numbering: {slot: key}, in connection order.
    A pad keeps its slot while it's connected; a new one takes the lowest
    free slot."""

    def __init__(self, max_slots=MAX_SLOTS):
        self.max = max_slots
        self.by_slot = {}

    def of(self, key):
        return next((s for s, k in self.by_slot.items() if k == key), None)

    def assign(self, key):
        """The key's slot, giving it one if it has none. None when full."""
        slot = self.of(key)
        if slot is not None:
            return slot
        for slot in range(self.max):
            if slot not in self.by_slot:
                self.by_slot[slot] = key
                return slot
        return None

    def release(self, key):
        slot = self.of(key)
        if slot is None:
            return False
        del self.by_slot[slot]
        return True

    def adopt(self, theirs, here):
        """Take another numbering ({slot: key}, the game's or a restarted
        supervisor's) for the pads still here, then number the rest in
        connection order (here is the connected keys, in that order)."""
        self.by_slot = {int(s): k for s, k in theirs.items()
                        if k in here and 0 <= int(s) < self.max}
        for key in here:
            self.assign(key)

    def wire(self):
        return {str(s): k for s, k in sorted(self.by_slot.items())}


class Actions:
    """Turns pads' buttons and sticks into positional presses and releases:
    repeats for held directions, the left stick as a d-pad, and Start held
    as Home on a pad that has no Home button.

    Everything returns [(pad id, "press"|"release", action, via, repeat)].
    """

    def __init__(self, delay=REPEAT_DELAY_S, every=REPEAT_EVERY_S, hold=HOME_HOLD_S):
        self.delay, self.every, self.hold = delay, every, hold
        self.held = {}  # (pad, source) -> [action, via, next repeat or None]
        self.sticks = {}  # (pad, axis) -> direction
        self.starts = {}  # pad -> [when Start went down, held into Home]

    def _down(self, pad, src, action, via, now):
        self.held[(pad, src)] = [action, via, now + self.delay if action in REPEATS else None]
        return [(pad, "press", action, via, False)]

    def _up(self, pad, src):
        h = self.held.pop((pad, src), None)
        return [(pad, "release", h[0], h[1], False)] if h else []

    def button(self, pad, action, down, now, has_home=True):
        """A button by action name (home, start, confirm, ...)."""
        if action == "start" and not has_home:
            if down:
                self.starts[pad] = [now, False]
                return []
            st = self.starts.pop(pad, None)
            if st is None or st[1]:
                return []  # it was Home
            return [(pad, "press", "start", "button", False), (pad, "release", "start", "button", False)]
        if down:
            return self._down(pad, ("button", action), action, "button", now)
        return self._up(pad, ("button", action))

    def axis(self, pad, axis, value, now):
        if axis not in (AXIS_LEFTX, AXIS_LEFTY):
            return []
        neg, pos = ("left", "right") if axis == AXIS_LEFTX else ("up", "down")
        cur = self.sticks.get((pad, axis))
        if value <= -STICK_ON:
            want = neg
        elif value >= STICK_ON:
            want = pos
        else:
            want = cur if abs(value) > STICK_OFF else None
        if want == cur:
            return []  # stick noise
        self.sticks[(pad, axis)] = want
        out = self._up(pad, ("stick", axis))
        if want:
            out += self._down(pad, ("stick", axis), want, "stick", now)
        return out

    def due(self, now):
        out = []
        for (pad, _), h in self.held.items():
            if h[2] is not None and h[2] <= now:
                out.append((pad, "press", h[0], h[1], True))
                h[2] = now + self.every  # at most one per call: no burst after a stall
        for pad, st in self.starts.items():
            if not st[1] and now - st[0] >= self.hold:
                st[1] = True
                out += [(pad, "press", "home", "hold", False), (pad, "release", "home", "hold", False)]
        return out

    def next_due(self):
        times = [h[2] for h in self.held.values() if h[2] is not None]
        times += [st[0] + self.hold for st in self.starts.values() if not st[1]]
        return min(times) if times else None

    def stop_repeats(self):
        """The screen behind the pads changed (a game started, Home opened):
        what's held stops repeating, but still gets its release."""
        for h in self.held.values():
            h[2] = None

    def forget(self, pad):
        for k in [k for k in self.held if k[0] == pad]:
            del self.held[k]
        for k in [k for k in self.sticks if k[0] == pad]:
            del self.sticks[k]
        self.starts.pop(pad, None)


# ── sysfs: identity, battery, LEDs ──

def read_sys(path):
    try:
        with open(path) as f:
            return f.readline().strip()
    except OSError:
        return ""


def write_sys(path, value):
    try:
        with open(path, "w") as f:
            f.write(str(value))
        return True
    except OSError:
        return False


def node_key(node, root="/sys/class/input"):
    k = read_sys(f"{root}/{node}/device/uniq") or read_sys(f"{root}/{node}/device/phys")
    return clean_key(k) if k else ""


def is_bluetooth_node(node, root="/sys/class/input"):
    """Whether an input event node's bus is Bluetooth (BUS_BLUETOOTH = 0x0005).
    Returns None when node is absent or sysfs bustype cannot be read."""
    if not node:
        return None
    bt = read_sys(f"{root}/{node}/device/id/bustype").lower()
    if not bt:
        return None
    try:
        return int(bt, 16) == 0x0005
    except ValueError:
        return None


def is_builtin_node(node, root="/sys/class/input", udev_data="/run/udev/data"):
    """Whether udev tagged this input event node as a built-in handheld pad
    (ENV{COUCHMIX_BUILTIN_PAD}="1")."""
    if not node:
        return False
    dev = read_sys(f"{root}/{node}/dev")
    if not dev or ":" not in dev:
        return False
    major, minor = dev.split(":", 1)
    if not (major.isdigit() and minor.isdigit()):
        return False
    try:
        with open(f"{udev_data}/c{major}:{minor}") as f:
            return any(line.strip() == "E:COUCHMIX_BUILTIN_PAD=1" for line in f)
    except OSError:
        return False


def is_builtin_pad(vendor, product, name, node=None, sys_input="/sys/class/input", udev_data="/run/udev/data"):
    """Whether this controller is a handheld's built-in gamepad."""
    return (vendor, product, name) in BUILTIN_PADS or is_builtin_node(node, sys_input, udev_data)


INPUT_PROP_ACCELEROMETER = 0x06


def is_motion_sensor(node, root="/sys/class/input"):
    """The node says it's an accelerometer (INPUT_PROP_ACCELEROMETER), as
    hid-nintendo's and hid-playstation's motion-sensor nodes do. sysfs
    prints the property bits as hex words, the lowest last."""
    words = read_sys(f"{root}/{node}/device/properties").split()
    try:
        return bool(int(words[-1], 16) >> INPUT_PROP_ACCELEROMETER & 1)
    except (IndexError, ValueError):
        return False


def battery(node):
    """The pad's battery from sysfs, or None. SDL's evdev backend has none.

    The power supply hangs off the HID device, two levels up from the input
    node. hid-playstation gives a percentage; hid-nintendo only a level.
    """
    if not node:
        return None
    base = f"/sys/class/input/{node}/device/device/power_supply"
    try:
        supply = sorted(os.listdir(base))[0]
    except (OSError, IndexError):
        return None
    cap = read_sys(f"{base}/{supply}/capacity")
    level = read_sys(f"{base}/{supply}/capacity_level")
    status = read_sys(f"{base}/{supply}/status")
    text = f"{cap}%" if cap else (level.lower() if level and level != "Unknown" else "")
    if status == "Charging":
        text += " charging"
    return text or None


# Player LEDs, the way each console family numbers players. A pad's LED class
# devices hang off its HID device and are renamed on every reconnect, so they
# are found from the pad's current input node each time.
PLAYER_LEDS = {
    4: [{1}, {2}, {3}, {4}],                    # Switch: one LED per player
    5: [{3}, {2, 4}, {1, 3, 5}, {1, 2, 4, 5}],  # DualSense, as on a PS5
}
LIGHTBAR = [(0, 0, 64), (64, 0, 0), (0, 64, 0), (32, 0, 32)]  # DualShock 4, as on a PS4


def player_leds(leds):
    """A pad's player LEDs, in order. hid-nintendo names its Home LED
    <dev>:blue:player-5, next to four green player LEDs, so only the colour
    most of them share counts (DualSense: five white ones)."""
    players = [l for l in leds if ":player-" in l and l.rsplit("-", 1)[1].isdigit()]

    def colour(led):
        parts = led.split(":")
        return parts[-2] if len(parts) >= 3 else ""

    if players:
        counts = {}
        for led in players:
            counts[colour(led)] = counts.get(colour(led), 0) + 1
        top = max(sorted(counts), key=counts.get)
        players = [l for l in players if colour(l) == top]
    return sorted(players, key=lambda l: int(l.rsplit("-", 1)[1]))


def write_led(path, value):
    """Each LED write is a command to the pad, and hid-nintendo holds
    every command (rumble too) until the link is quiet: write only one that
    changes something."""
    if read_sys(path) == str(value):
        return True
    return write_sys(path, value)


def set_pad_leds(node, slot, root="/sys/class/input"):
    """Show the pad's player number or clear it for an unassigned pad.
    Without the image's udev rule the kernel's own numbering stays."""
    if not node:
        return False
    base = f"{root}/{node}/device/device/leds"
    try:
        leds = os.listdir(base)
    except OSError:
        return False
    players = player_leds(leds)
    ok = False
    patterns = PLAYER_LEDS.get(len(players))
    if patterns and (slot is None or slot < len(patterns)):
        lit = () if slot is None else patterns[slot]
        for i, led in enumerate(players, 1):
            ok = write_led(f"{base}/{led}/brightness", 1 if i in lit else 0) or ok
    colors = {l.rsplit(":", 1)[-1]: l for l in leds if l.rsplit(":", 1)[-1] in ("red", "green", "blue")}
    if len(colors) == 3 and (slot is None or slot < len(LIGHTBAR)):
        color = (0, 0, 0) if slot is None else LIGHTBAR[slot]
        for name, v in zip(("red", "green", "blue"), color):
            ok = write_led(f"{base}/{colors[name]}/brightness", v) or ok
    return ok


class PadWatch:
    """Notices a pad that stopped talking before the kernel does.

    A Bluetooth pad that goes out of range or loses power stays "connected"
    until the link supervision timeout, 20 s by the spec, and the game holds
    its last input all that time. Switch and PlayStation pads send reports
    continuously even when untouched (through their motion-sensor node), so
    silence from one of them means it's gone. Pads that only report on
    change (Xbox, uinput) never stream, and only the kernel can call them.

    poll() runs every `every` seconds while any pad has a sensor node, and
    drains what's waiting rather than waking on every report.

    The nodes are read raw (os.read), not through python-evdev: Debian
    trixie's python3-evdev 1.9.1 leaks about 90 bytes for every event its
    read_one() or read() returns, and a Pro Controller's sensor sends about
    200 reports a second, 1,600 events. couchmix-input grew 8 MB a minute
    while one was connected (in a soak) and never gave it back.
    """

    def __init__(self, every=WATCH_EVERY_S):
        self.every = every
        self.polls = max(2, int(round(0.5 / every)))  # data in this many polls within 1 s: it streams
        self.nodes = {}  # key -> [fd of a sensor node]
        self.last = {}  # key -> monotonic of the last report
        self.streaming = {}  # key -> recent poll times that had data
        self.lost = set()
        self.reports = {}  # key -> input reports read from its sensor nodes

    def watch(self, key, node, fds=None):
        """Start watching a pad's motion-sensor node, if it has one. Again
        for a pad with none yet: the sensor node can turn up after the pad's."""
        if self.nodes.get(key):
            return
        if fds is None:
            fds = self.sensor_nodes(key) if node else []
        self.nodes[key] = fds
        self.last.setdefault(key, time.monotonic())
        self.streaming.setdefault(key, [])

    @staticmethod
    def sensor_nodes(key, root="/sys/class/input", dev="/dev/input"):
        """Read-only fds on the pad's motion-sensor node: the event node that
        shares its key and says it's an accelerometer, the one that streams
        while nobody touches the pad."""
        try:
            names = sorted(os.listdir(root))
        except OSError:
            return []
        fds = []
        for n in names:
            if not n.startswith("event") or node_key(n, root) != key or not is_motion_sensor(n, root):
                continue
            try:
                fds.append(os.open(f"{dev}/{n}", os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC))
            except OSError:
                pass
        return fds

    def forget(self, key):
        for fd in self.nodes.pop(key, []):
            try:
                os.close(fd)
            except OSError:
                pass
        self.last.pop(key, None)
        self.streaming.pop(key, None)
        self.lost.discard(key)
        self.reports.pop(key, None)

    def active(self):
        return any(self.nodes.values())

    def poll(self, now):
        """Read what's waiting. Returns ([newly lost keys], [keys back])."""
        lost, back = [], []
        for key, fds in self.nodes.items():
            got = False
            n = 0
            for fd in fds:
                try:
                    while data := os.read(fd, 256 * EVENT.size):
                        got = True
                        n += syn_reports(data)
                except OSError:  # nothing waiting (EAGAIN), or the pad went (ENODEV)
                    pass
            if n:
                self.reports[key] = self.reports.get(key, 0) + n
            if got:
                self.last[key] = now
                times = self.streaming[key]
                times.append(now)
                del times[:-self.polls]
                if key in self.lost:
                    self.lost.discard(key)
                    back.append(key)
            elif key not in self.lost and self.streams(key) and now - self.last[key] > LOST_AFTER_S:
                self.lost.add(key)
                lost.append(key)
        return lost, back

    def streams(self, key):
        times = self.streaming.get(key) or []
        return len(times) >= self.polls and times[-1] - times[0] < 1.0


def blocking_ro_fds(path, proc_fd="/proc/self/fd"):
    """Open fds pointing to path that are O_RDONLY without O_NONBLOCK.

    Debian trixie's SDL2 2.32.4 leaks one such fd inside LINUX_JoystickOpen ->
    GetSensorByJoystick whenever a motion-sensor pad (Switch Pro, DualSense,
    ...) is connected and another pad with no evdev uniq (uinput, wired USB
    pads) is opened: it opens the event node O_RDONLY|O_CLOEXEC, calls
    EVIOCGUNIQ, and returns NULL on ENOENT without closing the fd. SDL2's own
    kept joystick fd always gets fcntl(F_SETFL, O_NONBLOCK) in
    PrepareJoystickHwdata, so closing any new blocking O_RDONLY fd on that path
    after SDL_GameControllerOpen reclaims only the leaked probe fd.
    """
    want = (path, path + " (deleted)")
    accmode = getattr(os, "O_ACCMODE", os.O_RDONLY | os.O_WRONLY | os.O_RDWR)
    try:
        names = os.listdir(proc_fd)
    except OSError:
        return set()
    found = set()
    for name in names:
        if not name.isdigit():
            continue
        fd = int(name)
        try:
            if os.readlink(os.path.join(proc_fd, name)) not in want:
                continue
            flags = fcntl.fcntl(fd, fcntl.F_GETFL)
        except OSError:
            continue
        if (flags & accmode) == os.O_RDONLY and not (flags & os.O_NONBLOCK):
            found.add(fd)
    return found


# ── SDL through ctypes ──

class SDL:
    """The few SDL2 calls this needs, through ctypes."""

    JOYBUTTONDOWN, JOYBUTTONUP, JOYDEVICEADDED, JOYDEVICEREMOVED = 0x603, 0x604, 0x605, 0x606
    CAXIS, CBUTTONDOWN, CBUTTONUP, CADDED, CREMOVED, CREMAPPED = 0x650, 0x651, 0x652, 0x653, 0x654, 0x655
    INIT_GAMECONTROLLER = 0x2000  # brings in the joystick and events subsystems

    class Bind(ctypes.Structure):
        _fields_ = [("type", ctypes.c_int), ("a", ctypes.c_int), ("b", ctypes.c_int)]

    def __init__(self):
        self.lib = self.load()
        L = self.lib
        vp, cp, i = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int
        sigs = {
            "SDL_Init": (i, [ctypes.c_uint32]),
            "SDL_GetError": (cp, []),
            "SDL_PollEvent": (i, [vp]),
            "SDL_NumJoysticks": (i, []),
            "SDL_IsGameController": (i, [i]),
            "SDL_JoystickGetDeviceInstanceID": (i, [i]),
            "SDL_JoystickPathForIndex": (cp, [i]),
            "SDL_GameControllerOpen": (vp, [i]),
            "SDL_GameControllerClose": (None, [vp]),
            "SDL_GameControllerName": (cp, [vp]),
            "SDL_GameControllerGetBindForButton": (self.Bind, [vp, i]),
            "SDL_GameControllerGetBindForAxis": (self.Bind, [vp, i]),
            "SDL_GameControllerRumble": (i, [vp, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_uint32]),
            "SDL_GameControllerGetButton": (ctypes.c_uint8, [vp, i]),
            "SDL_GameControllerGetAxis": (ctypes.c_int16, [vp, i]),
        }
        for name, (res, args) in sigs.items():
            f = getattr(L, name)
            f.restype, f.argtypes = res, args
        # What the pad is, for its layout: GetType is SDL 2.0.12's, the
        # vendor 2.0.6's. Either may be missing from an older SDL.
        self.optional = {}
        for name, res in (("SDL_GameControllerGetType", i), ("SDL_GameControllerGetVendor", ctypes.c_uint16),
                          ("SDL_GameControllerGetProduct", ctypes.c_uint16)):
            f = getattr(L, name, None)
            if f is not None:
                f.restype, f.argtypes = res, [vp]
                self.optional[name] = f
        self.buf = ctypes.create_string_buffer(56)  # sizeof(SDL_Event)

    @staticmethod
    def load():
        names = ["libSDL2-2.0.so.0", "libSDL2.so", ctypes.util.find_library("SDL2")]
        for name in filter(None, names):
            try:
                return ctypes.CDLL(name)
            except OSError:
                pass
        raise OSError("libSDL2 not found")

    def error(self):
        return (self.lib.SDL_GetError() or b"").decode(errors="replace")

    def init(self):
        if self.lib.SDL_Init(self.INIT_GAMECONTROLLER) < 0:
            raise OSError(f"SDL_Init: {self.error()}")

    def events(self):
        """Pump SDL and yield (type, which, a, b): a/b are the button and
        state, or the axis and value."""
        while self.lib.SDL_PollEvent(self.buf):
            raw = self.buf.raw
            typ, _, which = struct.unpack_from("<IIi", raw)
            if typ == self.CAXIS:
                axis, value = struct.unpack_from("<B3xh", raw, 12)
                yield typ, which, axis, value
            elif typ in (self.CBUTTONDOWN, self.CBUTTONUP, self.JOYBUTTONDOWN, self.JOYBUTTONUP):
                button, state = struct.unpack_from("<BB", raw, 12)
                yield typ, which, button, state
            elif typ in (self.JOYDEVICEADDED, self.JOYDEVICEREMOVED, self.CADDED, self.CREMOVED,
                         self.CREMAPPED):
                yield typ, which, None, None

    def controllers(self):
        """(device index, instance id) of every joystick SDL maps."""
        out = []
        for i in range(self.lib.SDL_NumJoysticks()):
            if self.lib.SDL_IsGameController(i):
                out.append((i, self.lib.SDL_JoystickGetDeviceInstanceID(i)))
        return out

    def node(self, index):
        """The device's event node (eventN), without opening it, or None."""
        path = self.lib.SDL_JoystickPathForIndex(index) or b""
        if path.startswith(b"/dev/input/") and b"/" not in path[11:]:
            return path[11:].decode()
        return None

    def open(self, index):
        """(controller, name, event node, raw Home button or None, has Home)."""
        node = self.node(index)
        path = f"/dev/input/{node}" if node else None
        before = blocking_ro_fds(path) if path else set()
        gc = self.lib.SDL_GameControllerOpen(index)
        if path:
            for fd in blocking_ro_fds(path) - before:
                try:
                    os.close(fd)
                except OSError:
                    pass
        if not gc:
            return None
        name = (self.lib.SDL_GameControllerName(gc) or b"").decode(errors="replace")
        bind = self.lib.SDL_GameControllerGetBindForButton(gc, GUIDE)
        # SDL_CONTROLLER_BINDTYPE_BUTTON: the raw button Home is mapped from.
        guide = bind.a if bind.type == 1 else None
        return gc, name, node, guide, bind.type != 0

    def switch_ab_reversed(self, gc, node):
        # On the ROCK's version-8000 hid-nintendo device the kernel reports
        # bottom/right as BTN_SOUTH/EAST (raw buttons 0/1). Some SDL2 DBs
        # still map those raw buttons as if the driver reported letters.
        base = f"/sys/class/input/{node}/device"
        if (read_sys(base + "/id/vendor") != "057e" or read_sys(base + "/id/product") != "2009"
                or read_sys(base + "/id/version") != "8000"
                or read_sys(base + "/name") != "Nintendo Switch Pro Controller"):
            return False
        south, east = (self.lib.SDL_GameControllerGetBindForButton(gc, b) for b in (0, 1))
        return south.type == east.type == 1 and (south.a, east.a) == (1, 0)

    def remapped(self, gc):
        bind = self.lib.SDL_GameControllerGetBindForButton(gc, GUIDE)
        return (bind.a if bind.type == 1 else None), bind.type != 0

    def identity(self, gc):
        """(SDL's controller type, vendor, product): 0 for what this SDL
        can't say."""
        def ask(name):
            f = self.optional.get(name)
            return int(f(gc)) if f else 0
        return (ask("SDL_GameControllerGetType"), ask("SDL_GameControllerGetVendor"),
                ask("SDL_GameControllerGetProduct"))

    def close(self, gc):
        self.lib.SDL_GameControllerClose(gc)

    def rumble(self, gc, low, high, ms):
        """The left (low-frequency) and right motors, 0 to 65535, for ms."""
        return self.lib.SDL_GameControllerRumble(gc, int(low), int(high), int(ms)) == 0

    def button(self, gc, button):
        return bool(self.lib.SDL_GameControllerGetButton(gc, button))

    def axis(self, gc, axis):
        return int(self.lib.SDL_GameControllerGetAxis(gc, axis))

    def stick_axes(self, gc):
        """Raw joystick axes bound to the two sticks, in SDL's numbering."""
        binds = (self.lib.SDL_GameControllerGetBindForAxis(gc, i) for i in range(4))
        return {b.a for b in binds if b.type == 2}  # SDL_CONTROLLER_BINDTYPE_AXIS


IN_ATTRIB, IN_MOVED_TO, IN_CREATE, IN_DELETE = 0x004, 0x080, 0x100, 0x200


def inotify_dev_input():
    """A non-blocking inotify fd on /dev/input, or None. It wakes the loop
    when a pad comes or goes; SDL notices it on the next pump."""
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
        fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if fd < 0:
            return None
        if libc.inotify_add_watch(fd, b"/dev/input", IN_ATTRIB | IN_CREATE | IN_DELETE | IN_MOVED_TO) < 0:
            os.close(fd)
            return None
        return fd
    except (OSError, AttributeError):
        return None


def inotify_changes(fd):
    """Drain the fd. Returns the OR of the masks of events on event nodes."""
    mask = 0
    try:
        while data := os.read(fd, 4096):
            off = 0
            while off + 16 <= len(data):
                _, m, _, n = struct.unpack_from("iIII", data, off)
                if data[off + 16:off + 16 + n].startswith(b"event"):
                    mask |= m
                off += 16 + n
    except OSError:
        pass
    return mask


# ── sockets ──

class Conn:
    """A non-blocking JSON-lines connection with an output buffer."""

    def __init__(self, sock):
        self.sock = sock
        sock.setblocking(False)
        self.inbuf = b""
        self.out = bytearray()

    def send(self, msg):
        self.out += (json.dumps(msg) + "\n").encode()
        return self.flush()

    def flush(self):
        """False if the connection is gone or hopelessly behind."""
        while self.out:
            try:
                n = self.sock.send(self.out)
            except (BlockingIOError, InterruptedError):
                return len(self.out) < CLIENT_BACKLOG
            except OSError:
                return False
            del self.out[:n]
        return True

    def lines(self):
        """Whole lines that have arrived, or None once it's closed."""
        try:
            data = self.sock.recv(65536)
        except (BlockingIOError, InterruptedError):
            return []
        except OSError:
            return None
        if not data:
            return None
        self.inbuf += data
        out = []
        while b"\n" in self.inbuf:
            line, self.inbuf = self.inbuf.split(b"\n", 1)
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict):
                out.append(msg)
        if len(self.inbuf) > CLIENT_BACKLOG:
            return None
        return out

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


# ── a Switch pad's rumble through hidraw ──

_AMPS = [0] + [int((2 ** (e / 4) / 120 if e < 16 else 2 ** (e / 16) / 17 if e < 32 else 2 ** (e / 32) / 8.7)
                   * 1000 + 0.5) for e in range(1, 101)]


def switch_code(mag):
    """One motor's amplitude code (0 to 100) for a strength of mag/65535,
    as hid-nintendo encodes it: the smallest code at least as strong, from
    the table in dekuNukem's Nintendo_Switch_Reverse_Engineering
    (rumble_data_table.md), 65535 being code 100."""
    want = int(int(mag) * 1003 // 65535)
    if want <= 0:
        return 0
    return next((e for e in range(1, 100) if _AMPS[e] >= want), 100)


def switch_motor(mag):
    """A motor's 4 bytes at hid-nintendo's default frequencies (160 Hz low
    band, 320 Hz high band), both bands at the same strength."""
    e = switch_code(mag)
    return bytes([0x00, 0x01 | (e << 1) & 0xFF, 0x40 | ((e & 1) << 7), 0x40 + e // 2])


def switch_hidraw(node, sys_root="/sys", dev_root="/dev"):
    """The hidraw node ("/dev/hidraw3") behind an event node ("event7") of
    a Switch pad that hid-nintendo drives and gives rumble, else None."""
    if not node:
        return None
    dev = os.path.join(sys_root, "class", "input", node, "device", "device")
    try:
        with open(os.path.join(dev, "uevent")) as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    if "DRIVER=nintendo" not in lines:
        return None
    hid = next((ln[7:] for ln in lines if ln.startswith("HID_ID=")), "")
    try:
        _, vendor, product = (int(x, 16) for x in hid.split(":"))
    except ValueError:
        return None
    if vendor != 0x057E or product not in SWITCH_PRODUCTS:
        return None
    try:
        names = sorted(n for n in os.listdir(os.path.join(dev, "hidraw")) if n.startswith("hidraw"))
    except OSError:
        return None
    return os.path.join(dev_root, names[0]) if names else None


class SwitchRumble:
    """Report 0x10 (rumble only) written to a Switch pad's hidraw node: on
    each change, then every SWITCH_REFRESH_S while either motor is on,
    never closer than SWITCH_GAP_S, and one silent report to stop.
    hid-nintendo keeps everything else (setup, input, LEDs); a rumble-only
    report gets no reply, so its subcommand handling isn't confused."""

    def __init__(self, fd):
        self.fd = fd
        self.num = 0
        self.sent = None  # when the last report went
        self.rumble = switch_motor(0) * 2
        self.on = False
        self.dirty = False

    def write(self, now):
        rep = bytes([0x10, self.num & 0x0F]) + self.rumble
        self.num = (self.num + 1) & 0x0F
        self.sent, self.dirty = now, False
        try:
            os.write(self.fd, rep)
        except BlockingIOError:
            pass
        except OSError as e:
            import errno
            if e.errno in (errno.ENODEV, errno.EIO, errno.EBADF):
                return False  # the pad went
        return True

    def gap_ok(self, now):
        return self.sent is None or now - self.sent >= SWITCH_GAP_S

    def set(self, low, high, now):
        """The left (low) and right (high) motors, 0 to 65535. Out now,
        unless the last report was too recent: then tick() sends it."""
        r = switch_motor(low) + switch_motor(high)
        # On is what's encoded: a strength too small for code 1 is silent,
        # and nothing goes out for it (on with no report sent would crash
        # tick()).
        self.on = r != switch_motor(0) * 2
        if r != self.rumble:
            self.rumble, self.dirty = r, True
        if self.dirty and self.gap_ok(now):
            return self.write(now)
        return True

    def stop(self, now):
        was = self.on or self.dirty
        self.rumble, self.on = switch_motor(0) * 2, False
        return self.write(now) if was else True

    def tick(self, now):
        if self.dirty and self.gap_ok(now):
            return self.write(now)
        if self.on and (self.sent is None or now - self.sent >= SWITCH_REFRESH_S):
            return self.write(now)
        return True

    def due(self):
        """When tick() next has something to send, or None."""
        if self.dirty:
            return (self.sent or 0.0) + SWITCH_GAP_S
        return (self.sent or 0.0) + SWITCH_REFRESH_S if self.on else None


class Pad:
    def __init__(self, iid, gc, key, node, name, guide, has_home, layout="generic"):
        self.iid, self.gc, self.key, self.node, self.name = iid, gc, key, node, name
        self.guide = guide  # the raw joystick button Home is mapped from, or None
        self.has_home = has_home
        self.layout = layout
        self.swap_ab = False
        self.buttons = LAYOUT_BUTTONS.get(layout, BUTTONS)  # SDL button -> action
        self.identity = {}  # SDL's type, vendor and product, for the log
        self.wireless = None  # True=Bluetooth, False=wired/built-in/dev, None=unknown
        self.builtin = False  # True=built-in handheld gamepad
        self.fd = None  # our own read-only handle on its event node, to wake on
        self.shown = -1  # LED slot, initially unknown (kernel default). None means cleared.
        self.battery = None
        # Its first 30 s: input reports read from its node, and presses,
        # logged at REPORT_CHECKS (Service.check_reports).
        self.added = time.monotonic()
        self.last_active = self.added
        self.axis_anchor = [0] * len(PAD_AXES)
        self.idle = False
        self.idle_sent_at = None
        self.checks = list(REPORT_CHECKS)
        self.reports = 0
        self.presses = 0
        # What's held (SDL's button numbers, Home from wherever Pad.guide
        # says) and where its axes are, for a pad test.
        self.down = set()
        self.axes = [0] * len(PAD_AXES)
        self.state_sent = 0.0  # when the last pad_state went
        self.state_due = False  # it changed since
        # Its motors: what they're asked for, (left, right)
        # 0-65535, until when (None: until changed), and how they're driven:
        # a SwitchRumble on its hidraw node, or SDL (renewed at sdl_due).
        self.motors = (0, 0)
        self.motors_until = None
        self.switch = None
        self.rumble_path = None  # "hidraw" or "sdl", once worked out
        self.sdl_due = None
        self.triggers_moved = False

    def position(self, button):
        return 1 - button if self.swap_ab and button in (0, 1) else button

    def hardware_id(self):
        return (self.identity.get("vendor"), self.identity.get("product"), self.name)

    def touch(self, now):
        self.last_active = now
        self.idle = False
        self.idle_sent_at = None

    def record_activity(self, now, button=None, down=False, axis=None, value=0):
        """Record deliberate user input (button press, trigger pull, or
        meaningful stick movement), ignoring resting jitter and stuck drift."""
        if button is not None:
            if down:
                self.touch(now)
                return True
            return False
        if axis is None or not 0 <= axis < len(PAD_AXES):
            return False
        name = PAD_AXES[axis]
        anchor = self.axis_anchor[axis]
        if name in ("lt", "rt"):
            if value >= TRIGGER_ACTIVE and (anchor < TRIGGER_ACTIVE or abs(value - anchor) >= STICK_MOVE):
                self.axis_anchor[axis] = value
                self.touch(now)
                return True
            if value < TRIGGER_DEAD:
                self.axis_anchor[axis] = 0
            return False
        if abs(value) >= STICK_ACTIVE:
            if abs(anchor) < STICK_ACTIVE or abs(value - anchor) >= STICK_MOVE:
                self.axis_anchor[axis] = value
                self.touch(now)
                return True
            return False
        if abs(anchor) >= STICK_ACTIVE and abs(value - anchor) >= STICK_MOVE:
            self.axis_anchor[axis] = value
            self.touch(now)
            return True
        if abs(value) < STICK_ACTIVE // 2:
            self.axis_anchor[axis] = 0
        return False

    def held(self):
        """A button, a trigger or a stick is being held."""
        lx, ly, rx, ry, lt, rt = self.axes
        return bool(self.down) or max(lt, rt) >= TRIGGER_ACTIVE or max(
            math.hypot(lx, ly), math.hypot(rx, ry)) >= STICK_HELD

    def state(self):
        return {"event": "pad_state", "key": self.key, "layout": self.layout,
                "buttons": [PAD_BUTTONS[b] for b in sorted(self.down)],
                "axes": dict(zip(PAD_AXES, self.axes))}


# ── the service ──

class DevPad(Pad):
    """Input from a development client. A negative instance ID is local to this service."""

    def __init__(self, slot):
        super().__init__(-slot - 1, None, f"dev-pad-{slot + 1}", None,
                         f"Couchmix Dev Pad {slot + 1}", None, True, "xbox")
        self.wireless = False
        self.owner = None

    def update(self, service, buttons, axes):
        changes = virtualpad.dev_events(self.down, buttons, self.axes, axes)
        if service.state in GAME_OWNS_INPUT and changes and service.game_slot(self.key) is not None:
            vp = service.virtual.get(service.game_slot(self.key))
            if vp is None:
                raise OSError("game pad unavailable: check /dev/uinput access")
            vp.forward(changes)
        now = time.monotonic()
        for i in sorted(self.down ^ buttons):
            down = i in buttons
            service.pad_moved(self, button=i, down=down)
            action = "home" if i == GUIDE else BUTTONS.get(i)
            if action:
                service.emit(service.actions.button(self.iid, action, down, now))
        for i, value in enumerate(axes):
            if value != self.axes[i]:
                service.pad_moved(self, axis=i, value=value)
                service.emit(service.actions.axis(self.iid, i, value, now))


class JsonLog:
    """JSON lines appended to path, kept bounded: once it passes max_bytes
    it becomes path.1 (replacing the last one) and a new file starts, so it
    never takes more than twice that, and the newest lines are always in
    path. Every service's log follows the same rule (the supervisor's
    JsonLog); each has its own copy.

    Written by a thread of its own: under a big write elsewhere (a game's
    save), the Pi's SD card can hold an append for 3 s, and with it every
    pad press, Home included. Lines are in the file a moment
    after write_line returns; flush() waits for them."""

    def __init__(self, path, max_bytes=LOG_MAX):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.path, self.max_bytes = path, max_bytes
        self.f = open(path, "a", buffering=1)
        self.size = os.fstat(self.f.fileno()).st_size
        self.cv = threading.Condition()
        self.queue, self.busy, self.closed = [], False, False
        self.thread = threading.Thread(target=self.writer, daemon=True, name="input.jsonl")
        self.thread.start()

    def write_line(self, line):
        """One line, newline included. json.dumps writes ASCII, so its
        length is its size."""
        with self.cv:
            if not self.closed:
                self.queue.append(line)
                self.cv.notify_all()

    def writer(self):
        while True:
            with self.cv:
                while not self.queue and not self.closed:
                    self.cv.wait()
                if not self.queue:
                    break
                lines, self.queue, self.busy = self.queue, [], True
            for line in lines:
                self.append(line)
            with self.cv:
                self.busy = False
                self.cv.notify_all()
        self.f.close()

    def append(self, line):
        try:
            if self.size and self.size + len(line) > self.max_bytes:
                self.f.close()
                try:
                    os.replace(self.path, self.path + ".1")
                except OSError:
                    pass
                self.f = open(self.path, "a", buffering=1)
                self.size = os.fstat(self.f.fileno()).st_size
            # Keep a boot boundary within the reporter's bounded log tail,
            # including after rotation. The marker never leaves the console.
            if not self.size or self.size // 262144 != (self.size + len(line)) // 262144:
                boot = os.environ.get("COUCHMIX_BOOT_ID")
                if boot:
                    marker = json.dumps({"kind": "log_boot", "boot_id": boot, "t": time.monotonic()}) + "\n"
                    self.f.write(marker)
                    self.size += len(marker)
            self.f.write(line)
            self.size += len(line)
        except (OSError, ValueError):
            pass  # a full or failing card loses the line, not the pads

    def flush(self, timeout=10.0):
        """Wait until every line written so far is in the file."""
        end = time.monotonic() + timeout
        with self.cv:
            while (self.queue or self.busy) and time.monotonic() < end:
                self.cv.wait(max(0.0, end - time.monotonic()))

    def close(self, timeout=10.0):
        with self.cv:
            self.closed = True
            self.cv.notify_all()
        self.thread.join(timeout)


class Service:
    def __init__(self, args, sdl=None):
        self.args = args
        self.sdl = sdl
        os.makedirs(args.results, exist_ok=True)
        self.log_f = JsonLog(os.path.join(args.results, "input.jsonl"))
        self.sel = selectors.DefaultSelector()
        self.pads = {}  # SDL instance id -> Pad, in connection order
        self.slots = Slots()
        self.game_slots = {}  # slot -> {"key", "connected"}: the game's numbering, while a game runs
        self.virtual = {}  # slot -> virtualpad.VirtualPad, while a game runs
        self.virtual_id = {}  # slot -> Pad.hardware_id() of the clone in that slot
        self.gate_new_pads = False
        self.pause_overlay = False
        self.pending_pads = {}
        self.pad_session = None
        self.docked = False  # handheld outputting to an external display
        self.docked_known = False  # a client explicitly told us docked state
        self.suppressed = set()  # built-in pad keys hidden while docked with external pad(s)
        self.standby_builtin = set()  # built-in pad keys un-suppressed mid-game, awaiting input
        self.displaced = None  # the external pad an undocked built-in one took slot 0 from
        self.ff = None  # virtualpad.ForceFeedback: the clones' uploads answered, from the first clone
        self.ignored = set()  # SDL instance ids of our own virtual pads
        # A player order set while a game was suspended (the launcher's
        # Change player order): the library's numbering from when that game
        # ends, rather than the game's.
        self.ordered = False
        self.state = None  # the supervisor's, None while it isn't connected
        self.sup = None  # Conn to the supervisor
        self.synced = False  # its status reply is in: slots can go out
        self.sup_tried = 0.0
        self.clients = []
        self.testing = {}  # client Conn -> the key of the pad it's testing (test_pad)
        self.asleep = None  # the client that said the screen is asleep, while it is
        self.game_activity_at = -GAME_ACTIVITY_S
        self.held_checked = 0.0
        self.quiet = None  # the client that asked for presses unnamed in the log, while it does
        self.actions = Actions()
        self.watch = PadWatch()
        self.watched = 0.0
        self.batteries_read = 0.0
        self.pumped = 0.0
        self.pump_at = []  # extra SDL pumps booked after a hotplug
        self.inotify = None
        self.listener = None
        self.running = True
        self.closed = False
        self.wake_r, self.wake_w = os.pipe()
        for fd in (self.wake_r, self.wake_w):
            os.set_blocking(fd, False)
        self.sel.register(self.wake_r, selectors.EVENT_READ, ("wake", None))

    def stop(self):
        self.running = False
        if self.wake_w is not None:
            try:
                os.write(self.wake_w, b"x")
            except OSError:
                pass

    def log(self, kind, **fields):
        self.log_f.write_line(json.dumps({"t": time.monotonic(), "kind": kind, **fields}) + "\n")

    # ── setup ──
    def listen(self):
        path = self.args.listen
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o177)
        try:
            s.bind(path)
        finally:
            os.umask(old_umask)
        os.chmod(path, 0o600)
        s.listen(8)
        s.setblocking(False)
        self.listener = s
        self.sel.register(s, selectors.EVENT_READ, ("listen", None))

    def start_sdl(self):
        self.sdl.init()
        self.inotify = inotify_dev_input()
        if self.inotify is not None:
            self.sel.register(self.inotify, selectors.EVENT_READ, ("inotify", None))
        self.pump(time.monotonic())

    # ── what goes out ──
    def active_pads(self):
        return [p for p in self.pads.values() if p.key not in self.suppressed]

    def has_external_pad(self):
        """Whether at least one external (non-built-in) controller is connected.
        While paused (e.g. a silent wireless pad triggered pad_lost), ignore
        silent pads so the built-in pad is immediately available as fallback."""
        if self.state == "paused":
            return any(not p.builtin and p.key not in self.watch.lost for p in self.pads.values())
        return any(not p.builtin for p in self.pads.values())

    def free_external_pad(self):
        """First connected, non-silent external pad not currently in a game slot."""
        for p in self.pads.values():
            if not p.builtin and p.key not in self.watch.lost and self.game_slot(p.key) is None:
                return p
        return None

    def clear_pad_leds(self, p):
        if p and p.shown is not None and set_pad_leds(p.node, None):
            p.shown = None
            self.log("pad_leds", key=p.key, slot=None)

    def suppress_pad(self, p):
        """Hide a built-in handheld pad while docked with external pad(s)."""
        if p.key in self.suppressed:
            return False
        prev_slot = self.slot_of(p.key)
        self.suppressed.add(p.key)
        self.standby_builtin.discard(p.key)
        self.stop_motors(p, time.monotonic())
        held = [e for e in self.actions.held if e[0] == p.iid]
        if held:
            self.emit([(p.iid, "release", self.actions.held[e][0], self.actions.held[e][1], False) for e in held],
                      key=p.key, slot=prev_slot)
        self.actions.forget(p.iid)
        p.down.clear()
        p.axes = [0] * len(PAD_AXES)  # its moves aren't read until it's back
        testers = [c for c, k in self.testing.items() if k == p.key]
        for c in testers:
            del self.testing[c]
        if testers:
            self.log("pad_test", key=p.key, gone=True)
            self.publish({"event": "pad_state", "key": p.key, "gone": True}, testers)
        self.clear_pad_leds(p)
        if self.pending_pads.pop(p.key, None) and self.gate_new_pads:
            self.to_sup(cmd="pad_join_cancelled", pad_session=self.pad_session, key=p.key)
        if self.state not in GAME_OWNS_SLOTS:
            self.slots.release(p.key)
            remaining = [k for _, k in sorted(self.slots.by_slot.items())]
            self.slots.by_slot = {i: k for i, k in enumerate(remaining)}
            for key in self.connected_keys():
                self.slots.assign(key)
        self.log("pad_suppressed", key=p.key, name=p.name, state=self.state)
        return True

    def unsuppress_pad(self, p):
        """Restore a previously suppressed built-in handheld pad."""
        if p.key not in self.suppressed:
            return False
        self.suppressed.discard(p.key)
        self.actions.forget(p.iid)
        p.down.clear()
        p.touch(time.monotonic())
        if self.state in GAME_OWNS_SLOTS:
            if self.game_slot(p.key) is None:
                self.standby_builtin.add(p.key)
        else:
            self.slots.assign(p.key)
        self.log("pad_unsuppressed", key=p.key, name=p.name, state=self.state,
                 standby=p.key in self.standby_builtin)
        return True

    def handover_slot0(self, new_p, *, reason, suppress_old=False):
        """Hand game slot 0 from its current pad to new_p while keeping Player 1's
        profile and slot number. Used when docking with a free external pad or
        pressing a button on an undocked built-in pad in a solo game."""
        if self.state not in GAME_OWNS_SLOTS or new_p is None or new_p.key in self.suppressed:
            return False
        s0 = self.game_slots.get(0)
        if s0 is None or s0.get("key") == new_p.key or self.game_slot(new_p.key) is not None:
            return False
        old_key = s0.get("key")
        old_p = self.pad_of(old_key, include_suppressed=True) if old_key else None
        if old_p is not None:
            self.stop_motors(old_p, time.monotonic())
        self.standby_builtin.discard(new_p.key)
        self.displaced = None
        self.pending_pads.pop(new_p.key, None)
        self.game_slots[0] = {"key": new_p.key, "connected": True}
        old_hw0 = self.virtual_id.get(0)
        same_hw = 0 in self.virtual and old_hw0 == new_p.hardware_id()
        recreated = False
        vp = self.virtual.get(0)
        if same_hw:
            vp.zero()
        else:
            if 0 in self.virtual:
                self.close_virtual_slot(0)
            vp = self.make_virtual(0, new_p)
            recreated = vp is not None
        old_suppressed = False
        if suppress_old and old_p is not None and old_p.builtin:
            self.suppress_pad(old_p)
            old_suppressed = True
        elif old_p is not None:
            self.displaced = old_key
            self.clear_pad_leds(old_p)
            if self.gate_new_pads and old_key:
                self.pending_pads[old_key] = {"key": old_key, "name": old_p.name, "layout": old_p.layout}
        self.to_sup(
            cmd="slot_handover",
            slot=0,
            key=new_p.key,
            old_key=old_key,
            reason=reason,
            old_suppressed=old_suppressed,
            recreated=recreated,
            **({"pad_session": self.pad_session} if self.gate_new_pads else {}),
            **({"old_name": old_p.name, "old_layout": old_p.layout}
               if old_p is not None and not old_suppressed else {}),
            **({"node": vp.path, "dev": list(vp.dev) if vp.dev else None}
               if recreated and vp else {}),
        )
        self.show_leds()
        self.log("slot_handover", slot=0, key=new_p.key, old_key=old_key, reason=reason,
                 old_suppressed=old_suppressed, recreated=recreated)
        return True

    def sync_suppressed(self, *, publish=True):
        """Maintain docked built-in pad suppression and dock-time P1 handover."""
        changed = False
        want_suppress = self.docked and self.has_external_pad()
        if want_suppress:
            if self.state in GAME_OWNS_SLOTS:
                s0 = self.game_slots.get(0)
                if s0 and s0.get("key"):
                    p0 = self.pad_of(s0["key"], include_suppressed=True)
                    if p0 and p0.builtin:
                        ext = self.free_external_pad()
                        if ext is not None and self.handover_slot0(ext, reason="dock_handover", suppress_old=True):
                            changed = True
            for p in list(self.pads.values()):
                if not p.builtin or p.key in self.suppressed:
                    continue
                if self.state in GAME_OWNS_SLOTS and self.game_slot(p.key) is not None:
                    continue  # never evict a built-in pad from an active slot without a replacement
                if self.suppress_pad(p):
                    changed = True
        else:
            for p in list(self.pads.values()):
                if p.key in self.suppressed and self.unsuppress_pad(p):
                    changed = True
        if changed:
            if self.state not in GAME_OWNS_SLOTS:
                self.push_slots()
            else:
                self.show_leds()
            if publish:
                self.publish_pads()
        return changed

    def standby_input(self, p):
        """First deliberate non-Home input on an un-suppressed built-in pad
        during a running game: take over Player 1 in solo play, or join as an
        additional player in multiplayer."""
        if self.state != "running" or p.key not in self.standby_builtin or p.key in self.suppressed:
            return
        if len(self.game_slots) == 1:
            s0 = self.game_slots.get(0)
            if s0 and s0.get("key") != p.key:
                old_p = self.pad_of(s0["key"], include_suppressed=True) if s0.get("key") else None
                if old_p is None or not old_p.builtin:
                    if self.handover_slot0(p, reason="undock_press", suppress_old=False):
                        self.publish_pads()
                        return
        self.standby_builtin.discard(p.key)
        slot = self.game_pad_added(p.key)
        self.show_leds()
        self.log("standby_joined", key=p.key, slot=slot)
        self.publish_pads()

    def slot_of(self, key):
        if key in self.suppressed:
            return None
        if self.state in GAME_OWNS_SLOTS:
            return next((s for s, v in self.game_slots.items() if v["key"] == key and v["connected"]), None)
        return self.slots.of(key)

    def pad_list(self):
        pads = [{"key": p.key, "slot": self.slot_of(p.key), "name": p.name, "battery": p.battery,
                 "has_home": p.has_home, "silent": p.key in self.watch.lost, "layout": p.layout,
                 "builtin": p.builtin}
                for p in self.active_pads()]
        return sorted(pads, key=lambda p: (p["slot"] is None, p["slot"] or 0))

    def publish(self, msg, to=None):
        """To every client, or to those in `to`."""
        msg.setdefault("t", time.monotonic())
        private = self.quiet if msg["event"] in ("press", "release", "pad_state") else None
        for c in list(self.clients if to is None else to):
            if private and c is not private:
                continue
            if not c.send(msg):
                self.drop_client(c)
            elif c.out:
                self.sel.modify(c.sock, selectors.EVENT_READ | selectors.EVENT_WRITE, ("client", c))

    def publish_pads(self):
        self.publish({"event": "pads", "state": self.state, "pads": self.pad_list()})

    def to_sup(self, **msg):
        if not self.sup:
            return False
        msg.setdefault("t", time.monotonic())
        if self.sup.send(msg):
            if self.sup.out:
                self.sel.modify(self.sup.sock, selectors.EVENT_READ | selectors.EVENT_WRITE, ("sup", None))
            return True
        self.sup_lost()
        return False

    def push_slots(self):
        """The library's numbering to the supervisor (which hands it to the
        next game) and onto the LEDs."""
        if self.synced:
            self.to_sup(cmd="set_pads", pads=self.slots.wire())
        self.log("slots", slots=self.slots.wire())
        self.show_leds()

    def show_leds(self):
        """Light each connected pad's LEDs for its current slot: with a game
        suspended and a player order set meanwhile, the new order's."""
        slot_of = self.slots.of if self.ordered and self.state == "paused" else self.slot_of
        for p in self.active_pads():
            slot = slot_of(p.key)
            # A spare's library number can belong to someone else in this game.
            if slot is None and not self.gate_new_pads:
                continue
            if p.shown != slot and set_pad_leds(p.node, slot):
                p.shown = slot
                self.log("pad_leds", key=p.key, slot=slot)

    def order_for_later(self):
        """A player order set while a game is suspended: the game keeps the
        numbering it has until it's started again, and this becomes the
        library's numbering, and so the next game's, once it ends. The pads'
        LEDs show the new order meanwhile, so each lights as it's pressed;
        a resume puts the game's back. The supervisor keeps it too
        (set_pads with later), so it outlives a restart of this service:
        the status reply gives it back as later_slots."""
        self.ordered = True
        if self.synced:
            self.to_sup(cmd="set_pads", pads=self.slots.wire(), later=True)
        self.log("slots", slots=self.slots.wire(), later=True, state=self.state)
        self.show_leds()
        return {"ok": True, "slots": self.slots.wire(), "later": True}

    # ── pads ──
    def pump(self, now):
        """Read everything SDL has, adding and removing pads as it says."""
        self.pumped = now
        rescan = False
        if self.sdl is None:
            return
        S = SDL
        for typ, which, a, b in self.sdl.events():
            if typ in (S.JOYDEVICEADDED, S.CADDED):
                rescan = True
            elif typ in (S.CREMOVED, S.JOYDEVICEREMOVED):
                self.ignored.discard(which)
                if which in self.pads:
                    self.pad_removed(which)
            elif typ == S.CREMAPPED and which in self.pads:
                p = self.pads[which]
                p.guide, p.has_home = self.sdl.remapped(p.gc)
                if p.node and p.layout == "nintendo":
                    p.swap_ab = self.sdl.switch_ab_reversed(p.gc, p.node)
            elif typ in (S.CBUTTONDOWN, S.CBUTTONUP):
                p = self.pads.get(which)
                if not p or p.key in self.suppressed:
                    continue
                if a == GUIDE:
                    if p.guide is None:  # Home isn't a plain button on this pad: take SDL's
                        self.pad_moved(p, button=a, down=b == 1)
                        self.emit(self.actions.button(which, "home", b == 1, time.monotonic()))
                else:
                    a = p.position(a)
                    self.pad_moved(p, button=a, down=b == 1)
                    if (b == 1 and self.state == "running" and p.key in self.standby_builtin
                            and not (a == 6 and not p.has_home)):
                        self.standby_input(p)
                    if a in p.buttons:
                        self.emit(self.actions.button(which, p.buttons[a], b == 1, time.monotonic(),
                                                      p.has_home))
            elif typ in (S.JOYBUTTONDOWN, S.JOYBUTTONUP):
                p = self.pads.get(which)
                if not p or p.key in self.suppressed:
                    continue
                if typ == S.JOYBUTTONDOWN and b == 1:
                    p.touch(now)
                    self.game_activity(now)  # includes buttons outside SDL's controller mapping
                if p.guide is not None and a == p.guide:
                    self.pad_moved(p, button=GUIDE, down=b == 1)
                    self.emit(self.actions.button(which, "home", b == 1, time.monotonic()))
            elif typ == S.CAXIS:
                p = self.pads.get(which)
                if p and p.key not in self.suppressed:
                    moved = self.pad_moved(p, axis=a, value=b)
                    if (moved and self.state == "running" and p.key in self.standby_builtin
                            and (a in (4, 5) and b >= TRIGGER_ACTIVE or a in (0, 1, 2, 3) and abs(b) >= STICK_ON)):
                        self.standby_input(p)
                    self.emit(self.actions.axis(which, a, b, time.monotonic()))
        if rescan:
            self.rescan()
        # A tested pad's triggers, as they stand after everything read:
        # both triggers moving in one pump is one change of the motors.
        for p in self.pads.values():
            if p.triggers_moved:
                p.triggers_moved = False
                if p.key in self.testing.values():
                    self.test_motors(p, now)

    def rescan(self):
        for index, iid in self.sdl.controllers():
            if iid in self.pads or iid in self.ignored:
                continue
            # A game's clone of a pad, which we feed, isn't opened: SDL
            # would upload a rumble effect to it, which only we can answer.
            node = self.sdl.node(index)
            if node and virtualpad.is_ours(read_sys(f"/sys/class/input/{node}/device/phys")):
                self.ignored.add(iid)
                continue
            opened = self.sdl.open(index)
            if not opened:
                continue
            gc, name, node, guide, has_home = opened
            sys_input = os.path.join(self.args_sys(), "class", "input")
            key = (node_key(node, sys_input) if node else "") or f"sdl-{iid}"
            ctype, vendor, product = self.sdl.identity(gc)
            p = Pad(iid, gc, key, node, name, guide, has_home, layout_of(ctype, vendor, product, name))
            p.wireless = is_bluetooth_node(node, sys_input)
            p.builtin = (p.wireless is not True
                         and is_builtin_pad(vendor, product, name, node, sys_input, self.args_udev_data()))
            if node and p.layout == "nintendo":
                p.swap_ab = self.sdl.switch_ab_reversed(gc, node)
            p.identity = {"type": ctype, "vendor": f"{vendor:04x}", "product": f"{product:04x}"}
            self.pad_added(p)

    def pad_added(self, p):
        self.pads[p.iid] = p
        if p.node:
            try:
                p.fd = os.open(f"/dev/input/{p.node}", os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
                self.sel.register(p.fd, selectors.EVENT_READ, ("pad", p))
            except OSError:
                p.fd = None
        p.battery = battery(p.node)
        self.watch.watch(p.key, p.node)
        suppressed_changed = self.sync_suppressed(publish=False)
        slot = None
        if p.key not in self.suppressed:
            if self.state not in GAME_OWNS_SLOTS:
                known = self.slots.of(p.key)
                slot = self.slots.assign(p.key)
                if slot != known and not suppressed_changed:
                    self.push_slots()
            else:
                existing = self.game_slot(p.key)
                if existing is not None and self.game_slots[existing].get("connected"):
                    slot = existing
                else:
                    slot = self.game_pad_added(p.key)
        self.show_leds()
        self.log("pad_added", name=p.name, key=p.key, node=p.node, slot=slot, has_home=p.has_home,
                 guide=p.guide, layout=p.layout, **({"builtin": True} if p.builtin else {}),
                 **({"suppressed": True} if p.key in self.suppressed else {}), **p.identity)
        self.publish_pads()

    def pad_removed(self, iid):
        p = self.pads.pop(iid)
        was_suppressed = p.key in self.suppressed
        if p.fd is not None:
            try:
                self.sel.unregister(p.fd)
            except (KeyError, ValueError):
                pass
            os.close(p.fd)
        if self.sdl and p.gc:
            self.sdl.close(p.gc)
        if p.switch:
            try:
                os.close(p.switch.fd)
            except OSError:
                pass
            p.switch = None
        held = [e for e in self.actions.held if e[0] == iid]
        if not was_suppressed:
            self.emit([(iid, "release", self.actions.held[e][0], self.actions.held[e][1], False) for e in held],
                      key=p.key, slot=self.slot_of(p.key))
        self.actions.forget(iid)
        if not any(q.key == p.key for q in self.pads.values()):
            self.suppressed.discard(p.key)
            self.standby_builtin.discard(p.key)
            testers = [c for c, k in self.testing.items() if k == p.key]
            for c in testers:
                del self.testing[c]
            if testers:
                self.log("pad_test", key=p.key, gone=True)
                self.publish({"event": "pad_state", "key": p.key, "gone": True}, testers)
            self.watch.forget(p.key)
            if not was_suppressed and self.should_report_pad_lost(p.key, pad=p):
                self.to_sup(cmd="pad_lost", key=p.key, why="removed", slot=self.game_slot(p.key))
            if self.state in GAME_OWNS_SLOTS and not was_suppressed:
                self.game_pad_removed(p.key)
            released = self.state not in GAME_OWNS_SLOTS and self.slots.release(p.key)
            suppressed_changed = self.sync_suppressed(publish=False)
            if released and not suppressed_changed:
                self.push_slots()
        # Inside its first 30 s: what it sent before it went.
        early = {"after_s": round(time.monotonic() - p.added, 1), "reports": p.reports,
                 "presses": p.presses} if p.checks else {}
        self.log("pad_removed", name=p.name, key=p.key, **early)
        self.publish_pads()

    # ── a game's pads ──
    def game_slot(self, key):
        return next((s for s, v in self.game_slots.items() if v["key"] == key), None)

    def make_virtual(self, slot, p):
        """slot's clone of the real pad p, made if it isn't there yet."""
        if slot in self.virtual:
            return self.virtual[slot]
        if p is None or not (p.node or isinstance(p, DevPad)):
            return None
        pads_dir = getattr(self.args, "pads_dir", virtualpad.PADS_DIR)
        try:
            if isinstance(p, DevPad):
                vp = virtualpad.dev_pad(slot, pads_dir)
            else:
                sticks = self.sdl.stick_axes(p.gc) if self.sdl and p.gc else None
                vp = virtualpad.VirtualPad(slot, p.node, home_button=p.guide, pads_dir=pads_dir,
                                           stick_axes=sticks)
        except (OSError, TypeError, AttributeError) as e:  # no /dev/uinput, no access, no evdev
            self.log("virtual_pad", slot=slot, error=str(e))
            return None
        self.virtual[slot] = vp
        self.virtual_id[slot] = p.hardware_id()
        if isinstance(p, DevPad):  # no motors on a synthetic pad
            vp.publish()
            return vp
        if self.ff is None:
            self.ff = virtualpad.ForceFeedback()
            self.sel.register(self.ff.fd, selectors.EVENT_READ, ("ff", None))
        self.ff.add(vp)
        self.log("virtual_pad", slot=slot, key=p.key, of=p.node, node=vp.node, published=vp.publish())
        return vp

    def close_virtual_slot(self, slot):
        vp = self.virtual.pop(slot, None)
        self.virtual_id.pop(slot, None)
        if vp is None:
            return
        if self.ff:
            self.ff.remove(vp)
        vp.close()
        self.log("virtual_pad", slot=slot, gone=True)

    def drop_virtual(self):
        for slot in list(sorted(self.virtual)):
            self.close_virtual_slot(slot)
        self.virtual_id.clear()

    def start_session(self, msg, *, restoring=False):
        """Keep the game's numbering, even across input-service restarts.
        A pad present but deliberately left out at launch is a Home-menu
        candidate. Only a new connection should interrupt the game."""
        self.gate_new_pads = True
        self.pad_session = msg.get("pad_session")
        self.max_players = msg["max_players"]
        self.game_slots = {int(s): {"key": k, "connected": self.pad_of(k) is not None}
                           for s, k in msg["assigned_slots"].items()}
        waiting = set(msg.get("waiting_keys", []))
        for key in waiting:
            if not self.pad_of(key):
                self.to_sup(cmd="pad_join_cancelled", pad_session=self.pad_session, key=key)
        self.make_clones()
        for key in self.connected_keys():
            if self.game_slot(key) is None:
                p = self.pad_of(key)
                if restoring and p is not None and p.builtin and key not in waiting:
                    # Undocked mid-game before this service restarted: keep the
                    # built-in pad in standby instead of firing a join prompt.
                    self.standby_builtin.add(key)
                    continue
                self.hold_pad(key, notify=key not in waiting)
        self.show_leds()

    def hold_pad(self, key, notify=True):
        if key in self.pending_pads or (len(self.game_slots) >= self.max_players
                                       and all(v["key"] for v in self.game_slots.values())):
            return
        pad = self.pad_of(key)
        info = {"key": key, "name": pad.name, "layout": pad.layout}
        self.pending_pads[key] = info
        if notify:
            self.to_sup(cmd="pad_join_pending", pad_session=self.pad_session, **info)

    def accept_pad(self, msg):
        key, slot = msg["key"], msg["slot"]
        if (not self.gate_new_pads or msg.get("pad_session") != self.pad_session
                or self.game_slots.get(slot, {}).get("key") not in (None, key)):
            return
        self.pending_pads.pop(key, None)
        pad = self.pad_of(key)
        self.game_slots[slot] = {"key": key, "connected": pad is not None}
        vp = self.make_virtual(slot, pad)
        self.show_leds()
        self.publish_pads()
        self.to_sup(cmd="pad_accepted", pad_session=self.pad_session, key=key, slot=slot,
                    node=vp.path if vp else None, dev=list(vp.dev) if vp and vp.dev else None)

    def game_started(self, slots=None):
        """A game launches: the library's numbering (or the supervisor's
        promoted order) is its, and each slot's virtual pad is made, in slot
        order (the order the game's SDL numbers them in)."""
        if isinstance(slots, dict) and slots:
            theirs = {int(s): v["key"] for s, v in slots.items()
                      if isinstance(v, dict) and isinstance(v.get("key"), str) and v["key"]
                      and str(s).isdigit() and 0 <= int(s) < self.slots.max}
            if theirs:
                self.slots.adopt(theirs, self.connected_keys())
        self.game_slots = {s: {"key": k, "connected": True} for s, k in self.slots.by_slot.items()}
        self.show_leds()
        self.make_clones()

    def resume_takeover(self, msg):
        """When resuming a paused game whose slot 0 controller is absent (or
        resuming an undocked solo game from a standby built-in pad, or from
        the external pad that one took slot 0 from), let the connected
        controller that asked to resume take over slot 0."""
        key = msg.get("key")
        token = msg.get("token")

        def reply(swapped=False, **extra):
            self.to_sup(cmd="takeover_done", token=token, swapped=swapped, **extra)

        if self.state != "paused":
            return reply(False)
        if self.gate_new_pads and msg.get("pad_session") != self.pad_session:
            return reply(False)
        p = self.pad_of(key)
        s0 = self.game_slots.get(0)
        if p is None or s0 is None:
            return reply(False)
        old_key = s0.get("key")
        old_slot = self.game_slot(key)
        if old_key == key:
            return reply(False)
        s0_absent = not s0.get("connected") or (old_key in self.watch.lost)
        old_p = self.pad_of(old_key, include_suppressed=True) if old_key else None
        undock_solo = (not self.docked and old_slot is None and len(self.game_slots) == 1
                       and (key in self.standby_builtin
                            or key == self.displaced and old_p is not None and old_p.builtin))
        if not s0_absent and not undock_solo:
            return reply(False)
        old_connected = bool(s0.get("connected") and old_p is not None)
        if old_p is not None:
            self.stop_motors(old_p, time.monotonic())
        if self.gate_new_pads:
            guest_slots = set(msg.get("guest_slots") or ())
            if old_slot is not None:
                if old_slot not in guest_slots:
                    return reply(False)  # don't steal P1's profile from another named player
                self.game_slots[old_slot] = {"key": old_key, "connected": old_connected}
            else:
                self.pending_pads.pop(key, None)
                if old_connected and old_key:
                    self.pending_pads[old_key] = {"key": old_key, "name": old_p.name, "layout": old_p.layout}
            self.game_slots[0] = {"key": key, "connected": True}
        else:
            if old_slot is not None:
                self.game_slots[old_slot] = {"key": old_key, "connected": old_connected}
            self.game_slots[0] = {"key": key, "connected": True}
        self.standby_builtin.discard(key)
        self.displaced = None
        if old_connected and old_slot is None:
            self.clear_pad_leds(old_p)
            if undock_solo and old_p.builtin:
                self.standby_builtin.add(old_key)  # as it was when undocked: a press takes over again
            elif undock_solo:
                self.displaced = old_key
        old_hw0 = self.virtual_id.get(0)
        same_hw = 0 in self.virtual and old_hw0 == p.hardware_id()
        recreated = False
        vp = self.virtual.get(0)
        if same_hw:
            vp.zero()
            if old_slot is not None and old_slot in self.virtual:
                self.virtual[old_slot].zero()
        else:
            if 0 in self.virtual:
                self.close_virtual_slot(0)
            if old_slot is not None and old_slot in self.virtual:
                if self.virtual_id.get(old_slot) != old_hw0:
                    self.close_virtual_slot(old_slot)
                else:
                    self.virtual[old_slot].zero()
            vp = self.make_virtual(0, p)
            recreated = vp is not None
        if old_connected and old_slot is not None:
            # Only silent, so it can come back without being added again.
            self.make_virtual(old_slot, old_p)
        self.show_leds()
        self.publish_pads()
        self.log("resume_takeover", key=key, old_key=old_key, old_slot=old_slot,
                 old_connected=old_connected, recreated=recreated)
        reply(True, slot=0, key=key, old_key=old_key, old_slot=old_slot,
              old_connected=old_connected, recreated=recreated,
              **({"old_name": old_p.name, "old_layout": old_p.layout}
                 if old_connected and old_slot is None and old_p is not None else {}),
              node=vp.path if recreated and vp else None,
              dev=list(vp.dev) if recreated and vp and vp.dev else None)

    def release_game_slots(self):
        """Keep the game's numbering for the pads still here, or the
        player order set during pause. Drop any disconnected pads."""
        order = self.slots.wire() if self.ordered or not self.game_slots else {
            s: v["key"] for s, v in self.game_slots.items()}
        self.slots.adopt({s: k for s, k in order.items() if k}, self.connected_keys())
        self.game_slots = {}
        self.gate_new_pads = self.pause_overlay = False
        self.pending_pads.clear()
        self.standby_builtin.clear()
        self.displaced = None
        self.pad_session = None

    def make_clones(self):
        """Each slot's clone, in slot order; then, while the game is
        launching, pads_ready, which bwrap waits for: a game that looks for
        pads only as it starts (Neverball opens one right after SDL_Init
        and no later) has them there. Said with none made too (no pads
        here, or no uinput), so the game needn't wait for the supervisor's
        timeout."""
        for slot, v in sorted(self.game_slots.items()):
            self.make_virtual(slot, self.pad_of(v["key"]))
        if self.state == "launching":
            # Each named for its slot (virtualpad), with its device number:
            # the supervisor waits for that node, not one the slot's last
            # clone left there.
            pads = [{"slot": slot, "node": vp.path, **({"dev": list(vp.dev)} if vp.dev else {})}
                    for slot, vp in sorted(self.virtual.items()) if vp.node]
            sent = self.to_sup(cmd="pads_ready", pads=pads)
            self.log("pads_ready", pads=pads, sent=sent)

    def pad_of(self, key, *, include_suppressed=False):
        if not include_suppressed and key in self.suppressed:
            return None
        return next((p for p in self.pads.values() if p.key == key), None)

    def game_pad_added(self, key):
        """A pad during a game: back in its slot, or the next free one, with
        a virtual pad for it. Its slot, or None with every slot taken."""
        slot = self.game_slot(key)
        if slot is None and self.gate_new_pads:
            self.hold_pad(key)
            return None
        if slot is None:
            slot = next((s for s in range(self.slots.max) if s not in self.game_slots), None)
            if slot is None:
                return None
        self.game_slots[slot] = {"key": key, "connected": True}
        self.make_virtual(slot, self.pad_of(key))
        self.log("game_slot", key=key, slot=slot)
        return slot

    def game_pad_removed(self, key):
        """A pad gone during a game: its slot and virtual pad wait for it,
        let go meanwhile."""
        if self.pending_pads.pop(key, None):
            self.to_sup(cmd="pad_join_cancelled", pad_session=self.pad_session, key=key)
        slot = self.game_slot(key)
        if slot is None:
            return
        self.game_slots[slot]["connected"] = False
        if slot in self.virtual:
            self.virtual[slot].zero()

    def virtual_rumble(self):
        """What the games played on their virtual pads (the force-feedback
        thread answered the uploads): the real pads' motors, for as long as
        each effect says (0: until it's stopped)."""
        now = time.monotonic()
        for vp, plays in self.ff.plays():
            if self.state not in GAME_OWNS_INPUT or self.virtual.get(vp.slot) is not vp:
                continue
            slot = self.game_slots.get(vp.slot)
            p = next((q for q in self.pads.values() if slot and q.key == slot["key"]), None)
            for strong, weak, ms in plays:
                if p is None:
                    continue
                until = now + ms / 1000.0 if ms and (strong or weak) else None
                self.set_motors(p, strong, weak, now, until=until)

    def drain(self, p):
        """Empty our handle on the pad's node: it wakes the loop, over the
        pad's first 30 s its reports are counted, and while a game has the
        pads they go on to its slot's clone."""
        vp = (self.virtual.get(self.game_slot(p.key))
              if self.state in GAME_OWNS_INPUT and p.key not in self.suppressed else None)
        try:
            while data := os.read(p.fd, 64 * EVENT.size):
                if p.checks:
                    p.reports += syn_reports(data)
                if vp is not None:
                    whole = data[:len(data) - len(data) % EVENT.size]
                    try:
                        vp.forward([(t, c, v) for _, _, t, c, v in EVENT.iter_unpack(whole)])
                    except OSError as e:
                        self.log("virtual_pad", slot=vp.slot, error=str(e))
                        vp = None
        except BlockingIOError:
            pass
        except OSError:  # gone (ENODEV): SDL says so on the pump
            self.sel.unregister(p.fd)
            os.close(p.fd)
            p.fd = None
            self.book_pumps(time.monotonic())

    def book_pumps(self, now):
        self.pump_at = sorted(set(self.pump_at + [now + d for d in HOTPLUG_PUMPS]))

    def game_activity(self, now):
        if self.state == "running" and now - self.game_activity_at >= GAME_ACTIVITY_S:
            self.game_activity_at = now
            self.publish({"event": "game_activity", "t": now})

    def check_held(self, now):
        self.held_checked = now
        if any(p.held() and now - p.last_active < HELD_S for p in self.active_pads()):
            self.game_activity(now)

    # ── pad tests ──
    def pad_moved(self, p, button=None, down=False, axis=None, value=0, now=None):
        """Keep what's held and the axes for a pad test (test_pad), and track
        deliberate user input for per-pad idle timeouts. Snapshots go out from
        send_states, at most every TEST_EVERY_S."""
        t = time.monotonic() if now is None else now
        if button is not None and button < len(PAD_BUTTONS):
            changed = (button in p.down) != down
            if down:
                p.down.add(button)
            else:
                p.down.discard(button)
            active = p.record_activity(t, button=button, down=down)
        elif axis is not None and axis < len(PAD_AXES):
            changed = p.axes[axis] != value
            p.axes[axis] = value
            active = p.record_activity(t, axis=axis, value=value)
        else:
            return False
        if active:
            self.game_activity(t)
        if changed and p.key in self.testing.values():
            p.state_due = True
            if axis is not None and PAD_AXES[axis] in ("lt", "rt"):
                p.triggers_moved = True  # the motors follow once this pump is read (pump)
        return active

    def send_states(self, now):
        """Each tested pad that changed, once its last pad_state is
        TEST_EVERY_S old. One that changes faster sends the latest at the
        end of each window."""
        for p in self.pads.values():
            if p.state_due and now - p.state_sent >= TEST_EVERY_S:
                p.state_due = False
                p.state_sent = now
                self.publish({**p.state(), "t": now}, [c for c, k in self.testing.items() if k == p.key])

    def test_pad(self, c, key):
        """Start (or move) this client's pad test, or stop it with key
        None. The snapshot goes out after the reply (client_io)."""
        if key is None:
            if (was := self.testing.pop(c, None)) is not None:
                self.log("pad_test", key=None)
                self.test_ended(was)
            return {"ok": True}
        if self.state in GAME_OWNS_INPUT:
            return {"ok": False, "error": "the game has the pads"}
        p = self.pad_of(key)
        if not p:
            return {"ok": False, "error": "no such pad"}
        if (was := self.testing.get(c)) not in (None, key):
            del self.testing[c]
            self.test_ended(was)
        if self.sdl and p.gc:
            # From SDL itself, which reads the raw buttons through the
            # mapping: Guide too, without the hold on its events' release.
            p.down = {p.position(b) for b in range(len(PAD_BUTTONS)) if self.sdl.button(p.gc, b)}
            p.axes = [self.sdl.axis(p.gc, a) for a in range(len(PAD_AXES))]
        self.testing[c] = key
        self.log("pad_test", key=key)
        self.rumble_path(p)  # worked out now, so the first pull is quick
        self.test_motors(p, time.monotonic())
        return {"ok": True}

    def tested_pads(self):
        keys = set(self.testing.values())
        return [p for p in self.pads.values() if p.key in keys]

    def retest_motors(self, now):
        """The screen asleep or awake again: each tested pad's motors as its
        triggers stand now (silent while asleep)."""
        for p in self.tested_pads():
            self.test_motors(p, now)

    def game_took_pads(self):
        """A game has the pads: every pad test ends and every motor stops
        here, whatever the launcher does about it, so test rumble never
        carries into the game."""
        now = time.monotonic()
        for c, key in list(self.testing.items()):
            del self.testing[c]
            self.log("pad_test", key=None, why="game")
        for p in self.pads.values():
            self.stop_motors(p, now)

    def test_ended(self, key):
        """A pad's test is over: its motors stop, unless another client is
        still testing it."""
        if key in self.testing.values():
            return
        for p in self.pads.values():
            if p.key == key:
                self.stop_motors(p, time.monotonic())

    def send_snapshot(self, c):
        p = next((p for p in self.pads.values() if p.key == self.testing.get(c)), None)
        if p:
            p.state_sent = time.monotonic()
            self.publish({**p.state(), "t": p.state_sent}, [c])

    # ── rumble ──
    def rumble_path(self, p):
        """How this pad's motors are driven: its hidraw node for a Switch
        pad hid-nintendo drives (opened once, logged), else SDL."""
        if p.rumble_path is None:
            path = switch_hidraw(p.node, self.args_sys(), getattr(self.args, "dev", None) or "/dev")
            why = None
            if path:
                try:
                    fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
                    p.switch, p.rumble_path = SwitchRumble(fd), "hidraw"
                except OSError as e:
                    why = f"{path}: {e.strerror}"
            if p.switch is None:
                p.rumble_path = "sdl"
            self.log("rumble_path", key=p.key, path=p.rumble_path, node=path, **({"why": why} if why else {}))
        return p.rumble_path

    def args_sys(self):
        return getattr(self.args, "sys", None) or "/sys"

    def args_udev_data(self):
        return getattr(self.args, "udev_data", None) or "/run/udev/data"

    def set_motors(self, p, low, high, now, until=None):
        """Drive the pad's motors, (left, right) 0-65535, until a time or
        until changed. False if it can't rumble."""
        low, high = max(0, min(0xFFFF, int(low))), max(0, min(0xFFFF, int(high)))
        was = p.motors
        p.motors, p.motors_until = (low, high), until if (low or high) else None
        if bool(low or high) != bool(was[0] or was[1]):
            self.log("motors", key=p.key, on=bool(low or high), low=low, high=high)
        if self.rumble_path(p) == "hidraw":
            ok = p.switch.set(low, high, now) if (low or high) else p.switch.stop(now)
            if not ok:
                self.drop_switch(p, "write failed")
            return True
        if not self.sdl or not p.gc:
            return False
        if not low and not high:
            p.sdl_due = None
            return self.sdl.rumble(p.gc, 0, 0, 0)
        p.sdl_due = now + SDL_REFRESH_S
        return self.sdl.rumble(p.gc, low, high, SDL_RUMBLE_S * 1000)

    def drop_switch(self, p, why):
        if p.switch:
            try:
                os.close(p.switch.fd)
            except OSError:
                pass
        p.switch, p.rumble_path = None, "sdl"
        self.log("rumble_path", key=p.key, path="sdl", why=why)

    def stop_motors(self, p, now):
        if p.motors != (0, 0) or (p.switch and (p.switch.on or p.switch.dirty)):
            self.set_motors(p, 0, 0, now)

    def tick_motors(self, now):
        """A rumble's refresh, a change that had to wait, and a timed one
        running out."""
        for p in self.pads.values():
            if p.motors_until is not None and now >= p.motors_until:
                self.set_motors(p, 0, 0, now)
            elif p.switch and not p.switch.tick(now):
                self.drop_switch(p, "write failed")
            elif p.sdl_due is not None and now >= p.sdl_due and p.motors != (0, 0) and self.sdl and p.gc:
                p.sdl_due = now + SDL_REFRESH_S
                self.sdl.rumble(p.gc, *p.motors, SDL_RUMBLE_S * 1000)

    def motors_due(self):
        due = []
        for p in self.pads.values():
            if p.motors_until is not None:
                due.append(p.motors_until)
            if p.switch and (d := p.switch.due()) is not None:
                due.append(d)
            if p.sdl_due is not None and p.motors != (0, 0):
                due.append(p.sdl_due)
        return min(due) if due else None

    def test_motors(self, p, now):
        """A tested pad's triggers drive its motors: left trigger, left
        motor; right trigger, right motor; as hard as each is pulled."""
        def mag(v):
            return 0 if v < TRIGGER_DEAD else min(0xFFFF, v * 2)
        low, high = mag(p.axes[PAD_AXES.index("lt")]), mag(p.axes[PAD_AXES.index("rt")])
        if self.asleep or self.state in GAME_OWNS_INPUT:
            # Not with the screen off (a pad lying on its trigger would buzz
            # all night), nor once a game has the pads.
            low = high = 0
        if (low, high) != p.motors or p.motors_until is not None:
            self.set_motors(p, low, high, now)

    # ── presses ──
    def emit(self, out, key=None, slot=None):
        for iid, kind, action, via, repeat in out:
            p = self.pads.get(iid)
            k = p.key if p else key
            if p and p.key in self.suppressed and kind == "press":
                continue
            if (p and kind == "press" and not repeat and action != "home"
                    and self.state == "running" and p.key in self.standby_builtin):
                self.standby_input(p)
            s = self.slot_of(k) if (p and p.key not in self.suppressed) else slot
            if p and kind == "press" and not repeat:
                p.presses += 1
            if action == "home":
                if kind == "press":
                    self.home(k, s, via)
                else:
                    self.publish({"event": "release", "action": "home", "slot": s, "key": k})
            elif self.state in GAME_OWNS_INPUT and not (self.state == "launching" and action == "back"):
                pass  # the game has the pads, but for back on the starting screen (its Cancel)
            elif kind == "press":
                if not repeat:
                    # Quiet: the password keyboard is up, and the presses
                    # in order would spell what was typed.
                    self.log("press", **({} if self.quiet else {"action": action, "via": via}), key=k, slot=s)
                self.publish({"event": "press", "action": action, "slot": s, "key": k,
                              "repeat": repeat, "via": via})
            else:
                self.publish({"event": "release", "action": action, "slot": s, "key": k})
            if kind == "press" and self.asleep:
                # It woke the screen. The launcher drops this press itself;
                # Home's, it was kept from the supervisor (home()).
                self.asleep = None
                self.log("screen", asleep=False, why="press", key=k,
                         **({} if self.quiet else {"action": action}))
                self.retest_motors(time.monotonic())

    def home(self, key, slot, via):
        """Home goes straight to the supervisor to pause the game in front,
        leave a pause overlay, or resume from Home. Not while the
        screen is asleep (the press only wakes it) or a pad test is on
        (every press is shown, not acted on), but never kept from a game
        that's playing."""
        t = time.monotonic()
        sent = {"running": "home", "paused": "home" if self.pause_overlay else "resume"}.get(self.state)
        kept = None
        if sent and self.state != "running":
            kept = "asleep" if self.asleep else "pad_test" if self.testing else None
        if kept:
            sent = None
        if sent and not self.to_sup(cmd=sent, t=t,
                                    **({"lead_key": key} if sent == "resume" and key and slot != 0 else {})):
            sent = None
        self.log("home_press", key=key, slot=slot, via=via, state=self.state, sent=sent,
                 took=time.monotonic() - t, **({"kept": kept} if kept else {}))
        self.publish({"event": "press", "action": "home", "slot": slot, "key": key, "repeat": False,
                      "via": via, "sent": sent, "t": t})

    # ── the supervisor ──
    def sup_connect(self, now):
        self.sup_tried = now
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.connect(self.args.socket)
        except OSError:
            s.close()
            return
        self.sup = Conn(s)
        self.synced = False
        self.sel.register(s, selectors.EVENT_READ, ("sup", None))
        self.log("supervisor", connected=True)
        self.to_sup(cmd="status", makes_pads=True)

    def sup_lost(self):
        if not self.sup:
            return
        try:
            self.sel.unregister(self.sup.sock)
        except (KeyError, ValueError):
            pass
        self.sup.close()
        self.sup = None
        self.synced = False
        self.sup_tried = time.monotonic()
        if self.state is not None:
            # We won't see the game's transition to idle. A supervisor
            # still running a game gives us its slots again in status.
            if self.state in GAME_OWNS_SLOTS:
                for p in self.pads.values():
                    self.stop_motors(p, self.sup_tried)
                self.drop_virtual()
                self.release_game_slots()
            self.state = None
            self.sync_suppressed(publish=False)
            self.publish_pads()
        self.log("supervisor", connected=False)

    def handle_sup(self, msg):
        ev = msg.get("event")
        if ev == "state" or msg.get("reply_to") == "status":
            self.pause_overlay = (msg.get("pause_reason") in ("player_join", "pad_lost")
                                  or bool(msg.get("waiting_for_pads")))
        if ev == "accept_pad":
            self.accept_pad(msg)
        elif ev == "resume_takeover":
            self.resume_takeover(msg)
        elif msg.get("reply_to") == "status" and msg.get("ok"):
            self.state = msg.get("state")
            if self.state in GAME_OWNS_INPUT:
                self.game_took_pads()
            slots = {s: v for s, v in (msg.get("slots") or {}).items() if isinstance(v, dict)}
            self.synced = True
            if self.docked_known:
                self.to_sup(cmd="set_docked", docked=self.docked)
            elif isinstance(msg.get("docked"), bool):
                self.docked = msg["docked"]
            if self.state in GAME_OWNS_SLOTS:
                assigned_keys = (set((msg.get("assigned_slots") or {}).values()) if msg.get("gate_new_pads")
                                 else {v.get("key") for v in slots.values() if isinstance(v.get("key"), str)})
                if self.docked and self.has_external_pad():
                    for p in list(self.pads.values()):
                        if p.builtin and p.key not in assigned_keys:
                            self.suppress_pad(p)
                # A restart of this service during a game: the numbering the
                # supervisor has, and virtual pads for it again.
                if msg.get("gate_new_pads"):
                    self.start_session(msg, restoring=True)
                else:
                    self.game_slots = {int(s): v for s, v in slots.items()}
                    if not self.game_slots:
                        for key in self.connected_keys():
                            self.slots.assign(key)
                        self.game_slots = {s: {"key": k, "connected": True} for s, k in self.slots.by_slot.items()}
                    else:
                        for p in self.active_pads():
                            if p.builtin and self.game_slot(p.key) is None:
                                self.standby_builtin.add(p.key)
                    self.make_clones()
                self.sync_suppressed(publish=False)
                # An order set while the game was suspended, before this
                # service restarted: the supervisor kept it for when the
                # game ends. It's ours again, as if set here.
                later = {s: v.get("key") for s, v in (msg.get("later_slots") or {}).items()
                         if isinstance(v, dict)}
                if later:
                    self.slots.adopt(later, self.connected_keys())
                    self.ordered = True
                    self.log("slots", slots=self.slots.wire(), later=True, state=self.state, restored=True)
            else:
                self.sync_suppressed(publish=False)
                # A restarted service picks the numbering up from the
                # supervisor, which kept it; a restarted supervisor gets ours.
                # An order set while a game was suspended is newer than
                # what the supervisor kept (it refuses set_pads during a game).
                if slots and not self.ordered:
                    theirs = {s: v.get("key") for s, v in slots.items()}
                    self.slots.adopt(theirs, self.connected_keys())
                self.ordered = False
                for key in self.connected_keys():
                    self.slots.assign(key)
                self.push_slots()
            self.show_leds()
            self.publish_pads()
        elif msg.get("reply_to") and not msg.get("ok"):
            self.log("supervisor_refused", cmd=msg.get("reply_to"), error=msg.get("error"))
        elif ev == "state":
            prev, self.state = self.state, msg.get("state")
            if prev != self.state:
                self.actions.stop_repeats()
            if self.state in GAME_OWNS_INPUT and prev not in GAME_OWNS_INPUT:
                self.game_took_pads()
            if self.state not in GAME_OWNS_INPUT and prev in GAME_OWNS_INPUT:
                for vp in self.virtual.values():  # paused or over: nothing held in the game
                    vp.zero()
                now = time.monotonic()
                for p in self.pads.values():  # nor a rumble the game left going
                    self.stop_motors(p, now)
            if self.state not in GAME_OWNS_SLOTS and prev in GAME_OWNS_SLOTS:
                self.drop_virtual()
            if self.state == "idle" and prev in GAME_OWNS_SLOTS:
                self.release_game_slots()
                self.ordered = False
                if not self.sync_suppressed(publish=False):
                    self.push_slots()
            elif self.state in GAME_OWNS_SLOTS and prev not in GAME_OWNS_SLOTS:
                if msg.get("gate_new_pads"):
                    self.start_session(msg)
                else:
                    self.game_started(msg.get("slots"))
                self.sync_suppressed(publish=False)
            else:
                self.sync_suppressed(publish=False)
                if self.state in GAME_OWNS_INPUT and self.ordered:
                    self.show_leds()  # resumed: the game's numbering on the LEDs again
            self.publish_pads()

    def connected_keys(self):
        keys = []
        for p in self.active_pads():
            if p.key not in keys:
                keys.append(p.key)
        return keys

    # ── clients ──
    def accept(self):
        try:
            s, _ = self.listener.accept()
        except OSError:
            return
        c = Conn(s)
        self.clients.append(c)
        self.sel.register(s, selectors.EVENT_READ, ("client", c))
        c.send({"event": "pads", "t": time.monotonic(), "state": self.state, "pads": self.pad_list()})

    def drop_client(self, c):
        for p in list(self.pads.values()):
            if isinstance(p, DevPad) and p.owner is c:
                p.owner = None
                self.pad_removed(p.iid)
        if (was := self.testing.pop(c, None)) is not None:
            self.log("pad_test", key=None, why="client gone")
            self.test_ended(was)
        if self.asleep is c:
            self.asleep = None
            self.log("screen", asleep=False, why="client gone")
            self.retest_motors(time.monotonic())
        if self.quiet is c:
            self.quiet = None
            self.log("quiet", on=False, why="client gone")
        if c in self.clients:
            self.clients.remove(c)
            try:
                self.sel.unregister(c.sock)
            except (KeyError, ValueError):
                pass
            c.close()

    def dev_input(self, msg, client):
        """Full gamepad reports on the 0600 input socket, with connection-owned holds."""
        number = msg.get("pad")
        op = msg.get("op")
        if type(number) is not int or not 1 <= number <= MAX_SLOTS or op not in (
                "connect", "state", "release", "disconnect"):
            return {"ok": False, "error": "expected pad 1..4 and connect/state/release/disconnect"}
        names = msg.get("buttons", [])
        axes = msg.get("axes", [0] * 6)
        if (not isinstance(names, list) or len(names) > 15
                or any(b not in PAD_BUTTONS[:15] for b in names)
                or not isinstance(axes, list) or len(axes) != 6
                or any(type(v) is not int or not (-32768 if i < 4 else 0) <= v <= 32767
                       for i, v in enumerate(axes))):
            return {"ok": False, "error": "invalid dev gamepad buttons or axes"}
        slot = number - 1
        in_game = self.state in GAME_OWNS_SLOTS
        key = (self.game_slots.get(slot, {}).get("key") if in_game else self.slots.by_slot.get(slot))
        if self.gate_new_pads:
            key = f"dev-pad-{number}"
        p = self.pad_of(key) if key else None
        if (p is not None and (not isinstance(p, DevPad) or p.owner not in (None, client))
                or p is None and key not in (None, f"dev-pad-{number}")):
            return {"ok": False, "error": "pad slot is occupied"}
        if op == "disconnect":
            if p:
                p.owner = None
                self.pad_removed(p.iid)
            return {"ok": True}
        created = p is None
        if created:
            if op == "release":
                return {"ok": True}
            p = DevPad(slot)
            if p.iid in self.pads:
                return {"ok": False, "error": "synthetic pad was assigned to another slot"}
            if not in_game:
                self.slots.by_slot[slot] = p.key
            elif not self.gate_new_pads:
                self.game_slots[slot] = {"key": p.key, "connected": True}
            self.pad_added(p)
            if not in_game:
                self.push_slots()
        p.owner = client
        try:
            if op == "release":
                p.update(self, set(), [0] * 6)
                p.owner = None
            elif op == "state":
                p.update(self, {PAD_BUTTONS.index(b) for b in names}, axes)
            elif in_game and self.game_slot(p.key) is not None and self.make_virtual(self.game_slot(p.key), p) is None:
                raise OSError("game pad unavailable: check /dev/uinput access")
        except OSError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "created": created}

    def command(self, msg, c=None):
        cmd = msg.get("cmd")
        if cmd == "dev_input":
            return self.dev_input(msg, c)
        if cmd == "test_pad":
            return self.test_pad(c, msg.get("key"))
        if cmd == "screen":
            asleep = msg.get("asleep")
            if not isinstance(asleep, bool):
                return {"ok": False, "error": "asleep is true or false"}
            if asleep != bool(self.asleep):
                self.log("screen", asleep=asleep)
            self.asleep = (c or True) if asleep else None
            self.retest_motors(time.monotonic())
            return {"ok": True, "asleep": asleep}
        if cmd == "quiet":
            on = msg.get("on")
            if not isinstance(on, bool):
                return {"ok": False, "error": "on is true or false"}
            if self.quiet and self.quiet is not (c or True):
                return {"ok": False, "error": "another client is entering a secret"}
            if on != bool(self.quiet):
                self.log("quiet", on=on)
            self.quiet = (c or True) if on else None
            return {"ok": True, "quiet": on}
        if cmd == "docked":
            docked = msg.get("docked")
            if not isinstance(docked, bool):
                return {"ok": False, "error": "docked is true or false"}
            self.docked_known = True
            if docked != self.docked:
                self.docked = docked
                self.log("docked", docked=docked, state=self.state)
                if self.synced:
                    self.to_sup(cmd="set_docked", docked=docked)
                self.sync_suppressed()
            elif self.synced:
                self.to_sup(cmd="set_docked", docked=docked)
            return {"ok": True, "docked": self.docked}
        if cmd == "status":
            return {"ok": True, "state": self.state, "supervisor": self.sup is not None,
                    "docked": self.docked, "slots": self.slots.wire(), "pads": self.pad_list(),
                    "game_slots": {str(s): dict(v) for s, v in sorted(self.game_slots.items())}}
        if cmd == "set_slots":
            if self.state in GAME_OWNS_INPUT:
                return {"ok": False, "error": "the game owns the slots while it runs"}
            slots = msg.get("slots")
            if not isinstance(slots, dict):
                return {"ok": False, "error": "slots must be {slot: key}"}
            try:
                new = {int(s): str(k) for s, k in slots.items() if k}
            except (TypeError, ValueError):
                return {"ok": False, "error": "slots must be {slot: key}"}
            if any(not 0 <= s < MAX_SLOTS for s in new) or len(set(new.values())) != len(new):
                return {"ok": False, "error": f"slots are 0 to {MAX_SLOTS - 1}, one key each"}
            # Only pads that are here, and every pad here numbered: one that
            # went or came after the launcher looked would otherwise hold a
            # slot it can't use, or have none.
            self.slots.adopt(new, self.connected_keys())
            if self.state in GAME_OWNS_SLOTS:
                return self.order_for_later()
            self.push_slots()
            self.publish_pads()
            return {"ok": True, "slots": self.slots.wire()}
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    # ── the loop ──
    def pump_every(self):
        if any(p.fd is None and not isinstance(p, DevPad) for p in self.pads.values()):
            return 1 / 60  # a pad with no node to wake on (not Linux): poll
        return BACKSTOP_S

    def timers(self):
        due = [self.pumped + self.pump_every()]
        if self.pump_at:
            due.append(self.pump_at[0])
        if (d := self.actions.next_due()) is not None:
            due.append(d)
        if self.watch.active():
            due.append(self.watched + self.watch.every)
        if self.pads:
            due.append(self.batteries_read + BATTERY_EVERY_S)
        due += [p.added + p.checks[0] for p in self.pads.values() if p.checks]
        if self.testing:  # a tested pad's trailing pad_state
            due += [p.state_sent + TEST_EVERY_S for p in self.pads.values() if p.state_due]
        if (d := self.motors_due()) is not None:
            due.append(d)
        if (d := self.idle_due()) is not None:
            due.append(d)
        if not self.sup:
            due.append(self.sup_tried + SUP_RETRY_S)
        return min(due)

    def pad_idle_timeout(self):
        return float(getattr(self.args, "pad_idle_timeout", PAD_IDLE_TIMEOUT_S))

    def idle_eligible(self, p):
        """Whether p may trigger pad_idle. Wired/built-in pads and tested pads
        never do; during a running game the sole active pad never does either."""
        if p.wireless is False or p.builtin or p.key in self.suppressed or p.key in self.testing.values():
            return False
        if self.state in GAME_OWNS_INPUT:
            if self.game_slot(p.key) is not None:
                return any(q.key != p.key and self.game_slot(q.key) is not None
                           and not q.idle and q.key not in self.watch.lost
                           for q in self.active_pads())
            return any(q.key != p.key and not q.idle and q.key not in self.watch.lost
                       for q in self.active_pads())
        return True

    def idle_due(self):
        timeout = self.pad_idle_timeout()
        if timeout <= 0:
            return None
        due = []
        for p in self.pads.values():
            if not self.idle_eligible(p):
                continue
            due.append(p.idle_sent_at + PAD_IDLE_REEMIT_S if p.idle_sent_at is not None
                       else p.last_active + timeout)
        return min(due) if due else None

    def check_idle(self, now):
        timeout = self.pad_idle_timeout()
        if timeout <= 0:
            return
        # Unassigned spares first, then highest slot down, so if multiple pads
        # time out together during a running game slot 0 stays connected.
        ordered = sorted(
            self.pads.values(),
            key=lambda p: (self.slot_of(p.key) is None,
                           self.slot_of(p.key) if self.slot_of(p.key) is not None else -1),
            reverse=True,
        )
        for p in ordered:
            if not self.idle_eligible(p):
                continue
            if now - p.last_active < timeout:
                continue
            if p.idle_sent_at is not None and now - p.idle_sent_at < PAD_IDLE_REEMIT_S:
                continue
            p.idle = True
            p.idle_sent_at = now
            slot = self.slot_of(p.key)
            idle_s = round(now - p.last_active, 1)
            self.log("pad_idle", key=p.key, slot=slot, idle_s=idle_s, state=self.state)
            self.publish({"event": "pad_idle", "key": p.key, "slot": slot, "idle_s": idle_s})

    def should_report_pad_lost(self, key, pad=None):
        """Whether losing key should pause the running game. Suppresses
        pad_lost for unassigned pads and for a spare pad we marked idle while
        another active pad stays."""
        if self.state != "running":
            return False
        if self.game_slot(key) is None:
            return False
        p = pad if pad is not None else self.pad_of(key)
        if p is not None and p.idle:
            if any(v["connected"] and v["key"] != key and v["key"] not in self.watch.lost
                   for v in self.game_slots.values()):
                return False
        return True

    def check_reports(self, now):
        """A new pad's input so far, at 5, 10 and 30 s: one that connected
        and then sent nothing shows here.
        sensor_reports is null for a pad with no motion-sensor node, and 0
        for one whose sensor sent nothing: the 8BitDo can come up that way
        after a pairing, and null couldn't tell the two apart."""
        for p in self.pads.values():
            while p.checks and now - p.added >= p.checks[0]:
                after = p.checks.pop(0)
                sensors = len(self.watch.nodes.get(p.key) or [])
                self.log("pad_reports", key=p.key, name=p.name, after_s=after, reports=p.reports,
                         sensor_reports=self.watch.reports.get(p.key, 0) if sensors else None,
                         sensor_nodes=sensors, presses=p.presses, silent=p.key in self.watch.lost)

    def step(self, max_wait=None):
        """One pass: wait for something, handle it."""
        now = time.monotonic()
        wait = max(0.0, self.timers() - now)
        if max_wait is not None:
            wait = min(wait, max_wait)
        woke_pad = False
        for key, mask in self.sel.select(wait):
            kind, obj = key.data
            if kind == "pad":
                if obj.fd is not None:
                    self.drain(obj)
                woke_pad = True
            elif kind == "ff":
                self.virtual_rumble()
            elif kind == "inotify":
                changes = inotify_changes(self.inotify)
                if changes & (IN_CREATE | IN_DELETE | IN_MOVED_TO):
                    self.book_pumps(time.monotonic())  # and again while udev catches up
                woke_pad = woke_pad or bool(changes)
            elif kind == "listen":
                self.accept()
            elif kind == "client":
                self.client_io(obj, mask)
            elif kind == "sup":
                self.sup_io(mask)
            elif kind == "wake":
                try:
                    while os.read(self.wake_r, 64):
                        pass
                except OSError:
                    pass
        if not self.running:
            return
        now = time.monotonic()
        if self.pump_at and self.pump_at[0] <= now:
            self.pump_at = [t for t in self.pump_at if t > now]
            woke_pad = True
            for p in self.pads.values():  # a sensor node can come after the pad's
                self.watch.watch(p.key, p.node)
        if woke_pad or now - self.pumped >= self.pump_every():
            self.pump(now)
        self.emit(self.actions.due(now))
        if self.testing:
            self.send_states(now)
        self.tick_motors(now)
        if self.watch.active() and now - self.watched >= self.watch.every:
            self.watched = now
            self.check_silence(now)
        self.check_idle(now)
        if self.state == "running" and now - self.held_checked >= HELD_EVERY_S:
            self.check_held(now)
        if any(p.checks and now - p.added >= p.checks[0] for p in self.pads.values()):
            self.check_reports(now)
        if self.pads and now - self.batteries_read >= BATTERY_EVERY_S:
            self.batteries_read = now
            changed = False
            for p in self.pads.values():
                b = battery(p.node)
                changed = changed or b != p.battery
                p.battery = b
            if changed:
                self.publish_pads()
        if not self.sup and now - self.sup_tried >= SUP_RETRY_S:
            self.sup_connect(now)

    def check_silence(self, now):
        lost, back = self.watch.poll(now)
        for key in lost:
            self.log("pad_silent", key=key, state=self.state)
            if self.should_report_pad_lost(key):
                self.to_sup(cmd="pad_lost", key=key, why="silent", t=now, slot=self.game_slot(key))
        for key in back:
            self.log("pad_back", key=key)
        if lost or back:
            self.sync_suppressed(publish=False)
            self.publish_pads()

    def client_io(self, c, mask):
        if mask & selectors.EVENT_WRITE:
            if not c.flush():
                return self.drop_client(c)
            if not c.out:
                self.sel.modify(c.sock, selectors.EVENT_READ, ("client", c))
        if mask & selectors.EVENT_READ:
            msgs = c.lines()
            if msgs is None:
                return self.drop_client(c)
            for msg in msgs:
                r = self.command(msg, c)
                r["reply_to"] = msg.get("cmd")
                if not c.send(r):
                    return self.drop_client(c)
                if c.out:
                    self.sel.modify(c.sock, selectors.EVENT_READ | selectors.EVENT_WRITE, ("client", c))
                if r["reply_to"] == "test_pad" and r["ok"] and msg.get("key") is not None:
                    self.send_snapshot(c)
                    if c not in self.clients:
                        return

    def sup_io(self, mask):
        if mask & selectors.EVENT_WRITE and self.sup:
            if not self.sup.flush():
                return self.sup_lost()
            if not self.sup.out:
                self.sel.modify(self.sup.sock, selectors.EVENT_READ, ("sup", None))
        if mask & selectors.EVENT_READ and self.sup:
            msgs = self.sup.lines()
            if msgs is None:
                return self.sup_lost()
            for msg in msgs:
                self.handle_sup(msg)
                if not self.sup:  # a reply failed, dropping this connection
                    return

    def run(self):
        try:
            self.listen()
            self.log("input_starting", boot_id=os.environ.get("COUCHMIX_BOOT_ID"))
            if self.sdl:
                self.start_sdl()
            self.log("input_start", pads=len(self.pads), pid=os.getpid())
            while self.running:
                self.step()
        finally:
            self.close()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.running = False
        for c in list(self.clients):
            self.drop_client(c)
        now = time.monotonic()
        for p in self.pads.values():
            self.stop_motors(p, now)
            if p.switch:
                try:
                    os.close(p.switch.fd)
                except OSError:
                    pass
                p.switch = None
        self.sup_lost()
        if self.listener:
            self.listener.close()
            self.listener = None
            try:
                os.remove(self.args.listen)
            except OSError:
                pass
        self.drop_virtual()
        if self.ff:
            try:
                self.sel.unregister(self.ff.fd)
            except (KeyError, ValueError):
                pass
            self.ff.close()
            self.ff = None
        if self.wake_r is not None:
            try:
                self.sel.unregister(self.wake_r)
            except (KeyError, ValueError):
                pass
        for attr in ("wake_r", "wake_w"):
            fd = getattr(self, attr, None)
            if fd is not None:
                setattr(self, attr, None)
                try:
                    os.close(fd)
                except OSError:
                    pass
        for fd in [p.fd for p in self.pads.values() if p.fd is not None] + [self.inotify]:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        for key in list(self.watch.nodes):
            self.watch.forget(key)
        self.sel.close()
        self.log_f.close()


def runtime_dir(environ=None, uid=None, run_user_dir="/run/user"):
    env = os.environ if environ is None else environ
    xdg = env.get("XDG_RUNTIME_DIR")
    if xdg:
        return xdg
    if uid is None:
        uid = os.getuid()
    cand = os.path.join(run_user_dir, str(uid))
    try:
        st = os.lstat(cand)
        if stat.S_ISDIR(st.st_mode) and st.st_uid == uid:
            return cand
    except OSError:
        pass
    return "/tmp"


def parse_args(argv=None, environ=None):
    rt = runtime_dir(environ)
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--listen", default=os.path.join(rt, "couchmix-input.sock"))
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"), help="the supervisor's")
    p.add_argument("--results", default=os.path.expanduser("~/couchmix/results"))
    p.add_argument("--pads-dir", default=virtualpad.PADS_DIR,
                   help="where a game's jail finds its virtual pads' nodes (made here as root, else by udev)")
    p.add_argument("--pad-idle-timeout", type=float, default=PAD_IDLE_TIMEOUT_S,
                   help="seconds of inactivity before emitting pad_idle for a wireless pad (0 disables)")
    return p.parse_args(argv)


def main():
    args = parse_args()
    stopped = False
    svc = None

    def on_stop(*_):
        nonlocal stopped
        stopped = True
        if svc is not None:
            svc.stop()

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, on_stop)
    try:
        sdl = SDL()
    except OSError as e:
        print(f"couchmix-input: {e}", file=sys.stderr)
        return 1
    svc = Service(args, sdl)
    if stopped:
        svc.stop()
    svc.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
