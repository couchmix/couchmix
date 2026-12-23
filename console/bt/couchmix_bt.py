#!/usr/bin/env python3
"""couchmix-bt: the Bluetooth manager.

Pairs controllers with no keyboard, forgets them, and passes BlueZ's
authorization requests on as yes/no prompts. Runs as the couchmix-bt user
service and keeps a NoInputNoOutput agent registered as the default for its
whole life, because the adapter only keeps bonds while an agent is registered
(or Pairable is on). Talks to the launcher over a Unix socket using one JSON
object per line, like the supervisor does.

On boards with Bluetooth playback, audio_scan_start reports classic
headphones and speakers without pairing. Only an explicit address can start
an audio pairing. Selecting a new output releases the previous one once
connected. At boot the last active trusted output gets one attempt, which
yields to any new pairing or discovery session.

Pads pair only when someone asks: there's no discovery outside a pair or
scan session. The launcher's pairing screen, like the Switch's, runs a multi
session for as long as it's open. Its discovery runs in
bursts for as long as the screen is open: the Pi 5's Wi-Fi shares the chip
and antenna with Bluetooth, and inquiry back to back takes the Wi-Fi down.
While someone's likely pairing, for 2 minutes (--fast-for) after the
session starts, a pad connects or a new one is heard, they're 5 s long
(--burst-on) and 10 s apart (--burst-off), so a pad in pairing mode, which
keeps answering inquiries, is found within about 15 s. Otherwise they're
1.5 s long (--idle-on) and 58.5 s apart (--idle-off), and the Wi-Fi is
left alone 97.5% of the time: the screen opens by itself whenever no pad is
connected, so it can be open for hours, and every burst holds up most of
the Wi-Fi's packets while it lasts. Every gamepad in pairing mode it hears
at --multi-rssi-min (-85 dBm) or stronger is paired, trusted and connected
in turn, one at a time, with discovery paused meanwhile, and a fresh burst
starts after each. A pad that fails doesn't end the session: it's left
alone for a few seconds and tried again once it's heard again, three times
at most. A pad already paired that reconnects is just reported connected.

A pad the Pi already has a pairing for, heard by inquiry on the pairing
screen and not connecting by itself (--repair-grace, 2 s), is in pairing
mode: its own key is gone, so it's paired fresh, the stale pairing removed
first. The 8BitDo, put in pairing mode mid-game, drops its pairing; trying
it with the old bond fails, and the bond made by a pairing whose Connect
then fails blocks every Pair after with AlreadyExists, until the three
tries run out. So each time it's heard
like that its stale pairing goes and its tries start over (MULTI_FRESH
times a session at most), and a pad forgotten from anywhere starts over
too, as long as it was paired: an unpaired pad BlueZ drops 30 s after it
last heard it keeps its tries. Connect follows a Pair at once: nothing in
BlueZ opens a pad's HID after a Pair, and the link a Pair leaves up isn't
it.

No discovery around a connection. A gamepad's connection
changing holds the bursts: BlueZ saying it's Connected, or Paired, ends a
burst under way at once and the next waits. The hold lasts while its driver
sets it up (connected with no input device yet, up to --input-wait) and
--settle seconds (15) after its input device appears; without the input
check, --settle after the change. Paired coming after Connected, as it does
when the Pi pairs a pad, doesn't cut that short. A pad this service
disconnected to make it reconnect (below) holds it too, so it pages back in
with the radio quiet; any other pad's hold ends when it disconnects (a
pairing that failed, a pad turned off), so the next burst needn't wait for
a pad that's gone. Each hold is logged ("hold", with "discovering": whether
a burst was on), each that ends early ("unhold"), and each burst that's due
but waits ("bursts_held", with the reason and the pad). BlueZ only says
Connected once the pad has paged in, so a pad that pages in during a burst
still finds inquiry on; StopDiscovery returns before its driver starts (on
the Pi, 80 ms before). ServicesResolved can't gate it: BlueZ sets it after
a pairing's SDP, but for a bonded pad that reconnects by itself it stays
false the whole connection. The session has no timeout: it runs until
pair_cancel, or until the client that started it hangs up (a restarted
launcher starts a new one), and waits out bluetoothd or the adapter going
away. A pair_start without "multi" pairs the first gamepad it finds and
ends, as before.

Commands (client -> manager):
  {"cmd": "status"}
  {"cmd": "list"}                      paired/trusted pads and audio devices, separately
  {"cmd": "audio_scan_start"}          burst discovery until audio_scan_stop, selection,
                                       controller pairing or client hangup. No auto-pair.
  {"cmd": "audio_scan_stop"}
  {"cmd": "pair_device", "address": ...}
  {"cmd": "connect", "address": ...}   select one audio device; connected or failed follows
  {"cmd": "disconnect", "address": ...}
  {"cmd": "disconnect_pad", "address": ...}
                                       disconnect one connected Bluetooth gamepad (no hold)
  {"cmd": "disconnect_pads"}           disconnect every connected Bluetooth gamepad (no hold)
  {"cmd": "pair_start", "multi": true, "transport": ..., "rssi_min": -85,
   "burst_on": 5, "burst_off": 10, "idle_on": 1.5, "idle_off": 58.5, "fast_for": 120}
                                       the pairing screen: pair every gamepad
                                       in pairing mode until pair_cancel. Sent
                                       while one runs, the sender takes it
                                       over ("joined": true in the reply).
                                       The bursts default to the flags of
                                       the same names; burst_off and
                                       idle_off both 0 discover nonstop
  {"cmd": "pair_start", "transport": "bredr|auto|le", "rssi_min": -80, "timeout": 60}
                                       pair the first gamepad discovery finds
  {"cmd": "scan", "seconds": 20, "transport": ...}
                                       discovery only: report what's around, pair nothing
  {"cmd": "pair_cancel"}               stop a pair or scan session
  {"cmd": "pair_liven"}                return a running multi session to fast
                                       bursts (ending any rest now) and clear
                                       per-pad failure counts so they can try
                                       again
  {"cmd": "forget", "address": "E4:17:D8:C5:97:08"}
  {"cmd": "answer", "id": 3, "accept": true}
                                       answer a prompt
  {"cmd": "fake", "op": ...}           fake backend only, see FakeBackend.fake
  {"cmd": "sync_log"}                  replies once everything logged before
                                       it is in bt-events.jsonl (for the
                                       tests); not logged itself

Events (manager -> every client):
  {"event": "discovering", "session": 1, "on": true, "transport": "bredr"}
  {"event": "found", "session": 1, "address": ..., "name": ..., "icon": ..., "kind": "gamepad|audio|other",
   "class": "0x002508", "rssi": -52, "paired": false,
   "verdict": "candidate|audio_candidate|not_gamepad|not_audio|weak_signal|connected|removed"}
  {"event": "pairing", "session": 1, "address": ..., "name": ..., "rssi": ...}
  {"event": "paired", "session": 1, "address": ..., "name": ..., "bonded": true}
  {"event": "failed", "session": 1, "reason": ..., "address": ..., "error": ..., "detail": ...}
  {"event": "session_done", "session": 1, "mode": "pair|scan|audio_scan|pair_device|connect", "result": ..., "address": ..., "found": [...]}
      a multi session's also has "multi": true and "paired": [addresses]
  {"event": "connected" | "disconnected", "address": ..., "name": ..., "icon": ..., "kind": ...}
  {"event": "forgotten", "address": ..., "name": ..., "kind": ...,
   "reason": "forget|repair|unpaired|removed"}
  {"event": "prompt", "id": 3, "request": "authorize_service|authorization|confirmation",
   "address": ..., "name": ..., "icon": ..., "uuid": ..., "passkey": ..., "timeout": 30}
  {"event": "prompt_closed", "id": 3, "result": "accepted|rejected|timeout|canceled"}
  {"event": "bluez", "up": true}
  {"event": "adapter", "present": true}
  {"event": "no_input", "address": ..., "name": ..., "action": "disconnect|backoff",
   "nudges": 1, "after_s": 12.0}
      a connected gamepad with no input device (below)
  {"event": "silent_pad", "address": ..., "name": ..., "action": "disconnect|backoff",
   "nudges": 1, "after_s": 5.3, "input_after_s": 0.3, "nodes": ["event5", "event6"]}
      a gamepad with a motion sensor that sent nothing (below)

In a multi session each pad gets pairing, then paired and connected, or a
failed with its address (pair_failed, already_exists, not_bonded,
connect_failed, error, or canceled when the session ends mid-pair). A failed
without an address is the session's own: discovery_failed (the adapter won't
discover; it's tried again every few seconds). It ends with one session_done,
result "canceled" (pair_cancel) or "client_gone", with no failed before it.
Its bursts show as discovering on and off (status says "resting" between
them, "settling" while a pad's connection holds them, and "fast"
while someone's likely pairing); only the first goes to the journal, and a
"bursts" line each time they change pace.

A gamepad that's connected but has no input device --input-wait seconds
(12) after it connected is disconnected once, so that it reconnects and its
driver probes it again. On the Pi, hid-nintendo's probe of a pad that
connected while the radio was choked timed out, and BlueZ kept the pad
connected with nothing reading it until it was turned off and on.
An input device is a node in /sys/class/input whose uniq is the pad's
address, or whose HID device's HID_UNIQ is. A pad disconnected for this
isn't disconnected for it again for a minute (--input-backoff), then two,
four, up to 16; once it's set up and talking that starts over. Each
connection is looked at once, and only with the bluez backend.

A gamepad whose input devices include a motion sensor and that sends
nothing at all on any of them, buttons, sticks or sensor, in the
--silent-wait seconds (5) after they appear is disconnected the same way,
with the same backoff (they share it), as "silent_pad". On the Pi the
8BitDo came up like that three times in a day, each time right after a
pairing: hid-nintendo set it up, every command it sent was answered, and
then not one report came, until the pad was disconnected and reconnected.
The sensor is what makes silence mean something: a
connected Switch or PlayStation pad's motion sensor reports a hundred times
a second or more while it lies still (hid-nintendo, hid-playstation, each
report with its MSC_TIMESTAMP). A pad without one (an Xbox pad, which
reports only on a change, or a generic HID pad) is never called silent: a
still one looks just like a dead one. This service reads the pad's event
nodes itself, read-only, for those few seconds: it has the connection and
the disconnect, and it already finds the pad's nodes by address. Each
checked connection is logged ("pad_setup": when its input device came and
its first event, or none).

Every gamepad's link gets a link supervision timeout of --link-timeout
seconds (5) once it's connected, and so does each one already connected
when this service starts. The spec's default is 20 s, and
that's how long a pad that goes quiet (put into pairing mode, turned off,
out of range) would stay connected, and the pairing screen would wait for
it. The 8BitDo's own stalls, up to 3.5 s, ride under 5 s. Writing it takes the
link's handle and CAP_NET_RAW, which a user unit can't grant, so a small
helper does it (--lsto-helper, couchmix_lsto.c, which the image builder
builds with that file capability); each is logged ("link_timeout", with
the value before and after, or why not), and status lists them.

A client that connects while a prompt is open gets that prompt event too,
with the time left as its timeout, so a restarted supervisor can answer it.

Every pair or scan session ends with exactly one session_done. A single
pair session's result is "paired" on success, "scanned" for a scan, or the
failure reason (timeout, canceled, pair_failed, already_exists, not_bonded,
connect_failed, bluez_gone, error), which a failed event explains first.

Everything is also appended to <results>/bt-events.jsonl (8 MB, then it
becomes bt-events.jsonl.1 and a new one starts) with a
CLOCK_MONOTONIC timestamp, the clock the supervisor and launcher log in,
including every RSSI reading discovery reports.

--backend fake runs without BlueZ or D-Bus (the Mac, the Docker sim), and
--read-only runs against a real adapter without pairing, trusting,
connecting or removing anything: discovery and the agent only, and the agent
rejects every request. Registering the agent still makes BlueZ turn Pairable
on while it runs and off when it exits, so on exit it puts Pairable back the
way it found it.
"""

import argparse
import asyncio
import json
import math
import os
from pathlib import Path
import signal
import socket
import stat
import sys
import tempfile
import threading
import time

LOG_MAX = 8 << 20  # bt-events.jsonl rotates to bt-events.jsonl.1 past this
BLUEZ = "org.bluez"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
BATTERY = "org.bluez.Battery1"
AGENT_MANAGER = "org.bluez.AgentManager1"
AGENT = "org.bluez.Agent1"
PROPS = "org.freedesktop.DBus.Properties"
OBJECT_MANAGER = "org.freedesktop.DBus.ObjectManager"
AGENT_PATH = "/couchmix/bt/agent"

GAMEPAD_ICON = "input-gaming"
A2DP_SINK_UUID = "0000110b-0000-1000-8000-00805f9b34fb"
AUDIO_ICONS = frozenset(("audio-headphones", "audio-headset", "audio-speakers", "audio-card"))
AUDIO_MAJOR_CLASS = 0x04
AUDIO_OUTPUT_CLASSES = (0x01, 0x02, 0x05, 0x06, 0x07, 0x08, 0x0a)
AUDIO_TARGETS = ("pair_device", "connect")
HID_UUID = "00001124-0000-1000-8000-00805f9b34fb"
TRANSPORTS = ("bredr", "auto", "le")
REJECTED = "org.bluez.Error.Rejected"

STOP_TRIES = 30  # StopDiscovery, 0.1 s apart, while BlueZ says a start is in progress
# A multi session (the pairing screen):
MULTI_TRIES = 3  # a pad that failed this often is given up on for the session
MULTI_STALE_S = 15.0  # a candidate last heard longer ago than this waits to be heard again
# A pad with a pairing, heard by inquiry: this long for it to connect by
# itself (a pad waking up) and stay connected STAYS_S, before its pairing is
# taken as stale (it's in pairing mode, its key gone) and removed.
REPAIR_GRACE_S = 2.0
STAYS_S = 1.0
MULTI_FRESH = 3  # a pad's stale pairing is removed, and its tries start over, at most this often a session
DISCOVERY_RETRY_S = 2.0  # StartDiscovery failed: try again after this
# The pairing screen's discovery, in bursts for the Wi-Fi's sake (it shares
# the radio). While someone's likely pairing (FAST_FOR_S after the screen
# opens, a pad connects or a new one is heard): BURST_ON_S on, BURST_OFF_S
# off, so a pad in pairing mode is found within about 15 s; a 5 s inquiry
# goes through both of its trains, so one burst finds any pad that's
# listening. Otherwise IDLE_ON_S on, IDLE_OFF_S off: still longer than a
# pad's inquiry scan interval (1.28 s). On the Pi about 90% of the pings
# sent during a burst came back late or not at all, and almost none sent
# between them: 5 s every 15 s put 12-30% of them over
# 100 ms, 2.5 s every minute 4% on top of the Wi-Fi's own 1-3%, enough to
# push p95 past 100 ms; 1.5 s every minute leaves it alone 97.5% of the
# time.
BURST_ON_S = 5.0
BURST_OFF_S = 10.0
IDLE_ON_S = 1.5
IDLE_OFF_S = 58.5
FAST_FOR_S = 120.0
# No discovery for this long after a gamepad's connection changes (once its
# driver has set it up, with the input check): hid-nintendo's setup of the
# 8BitDo took 0.2-5 s, and timed out (9.2 s) with discovery choking the
# radio. The fake backend has no radio, and keeps the 5 s the sims were
# built with.
SETTLE_S = 15.0
FAKE_SETTLE_S = 5.0
REST = "rest"  # take(): the burst is over
# A connected gamepad with no input device:
INPUT_WAIT_S = 12.0  # looked for this long after it connected; a failing probe took 9.2 s on the Pi
INPUT_BACKOFF_S = 60.0  # disconnected again no sooner than this, doubling,
INPUT_BACKOFF_MAX_S = 960.0  # up to this
INPUT_POLL_S = 0.25  # sysfs looked at this often until its input device appears
# A gamepad with a motion sensor that sends nothing once it's set up:
SILENT_WAIT_S = 5.0  # read this long; a still pad's sensor reports every 5-15 ms
READ_POLL_S = 0.1  # its event nodes read this often meanwhile
RELIST_S = 0.5  # and its nodes listed again this often (they appear one by one)
SENSOR_GRACE_S = 1.0  # a pad with no motion-sensor node this long after its first node has none
EVENT_READ = 24 * 64  # bytes per read: whole struct input_events on a 64-bit kernel
SYS_INPUT = "/sys/class/input"
DEV_INPUT = "/dev/input"
INPUT_PROP_ACCELEROMETER = 0x06  # a motion sensor's node has this property
# A gamepad's link supervision timeout: 5 s, in the
# controller's 0.625 ms slots. Linux leaves the spec's 20 s.
LINK_TIMEOUT_S = 5.0
LSTO_HELPER = "/usr/local/libexec/couchmix-lsto"
LSTO_TRIES = 4  # the helper is tried this often, 0.5 s apart, for a link the kernel doesn't know yet
LSTO_RETRY_S = 0.5
LSTO_SLOTS = (1600, 0xFFFF)  # what the helper writes: 1 s to the spec's most, 40.9 s
# Every RSSI reading goes to the event log, not journald.
QUIET = ("rssi",)


class BtError(Exception):
    """An error reply from BlueZ, e.g. org.bluez.Error.AlreadyExists."""

    def __init__(self, name, text=""):
        super().__init__(f"{name}: {text}" if text else name)
        self.name = name
        self.text = text

    @property
    def short(self):
        return self.name.rsplit(".", 1)[-1]


class SessionFailed(Exception):
    def __init__(self, reason, address=None, error=None, detail=None):
        super().__init__(reason)
        self.reason = reason
        self.address = address
        self.error = error
        self.detail = detail


def sd_notify(msg):
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(msg.encode(), addr)
    except OSError:
        pass


class JsonLog:
    """JSON lines appended to path, kept bounded: once it passes max_bytes
    it becomes path.1 (replacing the last one) and a new file starts, so it
    never takes more than twice that, and the newest lines are always in
    path. Every service's log follows the same rule (the supervisor's
    JsonLog); each has its own copy.

    Written by a thread of its own, as the supervisor's and couchmix-input's
    are: on the Pi, under a big synced write elsewhere, one append waited
    3 to 9.5 s on the SD card, and the event loop would have waited with
    it. Lines are in the file a moment after write_line
    returns; flush() waits for them, and sync_log answers once they're
    there."""

    def __init__(self, path, max_bytes=LOG_MAX):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.path, self.max_bytes = path, max_bytes
        self.f = open(path, "a", buffering=1)
        self.size = os.fstat(self.f.fileno()).st_size
        self.cv = threading.Condition()
        self.queue, self.busy, self.closed = [], False, False
        self.thread = threading.Thread(target=self.writer, daemon=True, name=os.path.basename(path))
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
        try:
            self.f.close()
        except OSError:
            pass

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
        """What's queued goes to the file first, then the file closes."""
        with self.cv:
            self.closed = True
            self.cv.notify_all()
        self.thread.join(timeout)


class EventLog(JsonLog):
    def write(self, kind, **fields):
        rec = {"t": time.monotonic(), "kind": kind, **fields}
        self.write_line(json.dumps(rec) + "\n")
        return rec


class Device:
    """One org.bluez.Device1 object, as plain Python values."""

    def __init__(self, path, props):
        self.path = path
        self.props = props
        self.battery = None  # org.bluez.Battery1 Percentage, when BlueZ has one

    address = property(lambda self: str(self.props.get("Address", "")).upper())
    name = property(lambda self: self.props.get("Alias") or self.props.get("Name") or self.address)
    icon = property(lambda self: self.props.get("Icon"))
    rssi = property(lambda self: self.props.get("RSSI"))
    paired = property(lambda self: bool(self.props.get("Paired")))
    bonded = property(lambda self: bool(self.props.get("Bonded")))
    trusted = property(lambda self: bool(self.props.get("Trusted")))
    connected = property(lambda self: bool(self.props.get("Connected")))

    @property
    def cls(self):
        c = self.props.get("Class")
        return None if c is None else f"0x{c:06x}"

    @property
    def a2dp_sink(self):
        return any(uuid.lower() == A2DP_SINK_UUID for uuid in self.props.get("UUIDs", ()))

    @property
    def kind(self):
        if self.icon == GAMEPAD_ICON:
            return "gamepad"
        # Before SDP completes, classic inquiry often has only Class of Device.
        cod = self.props.get("Class") or 0
        if (self.a2dp_sink or self.icon in AUDIO_ICONS or
                ((cod >> 8) & 0x1f == AUDIO_MAJOR_CLASS and (cod >> 2) & 0x3f in AUDIO_OUTPUT_CLASSES)):
            return "audio"
        return "other"

    def summary(self):
        return {"kind": self.kind, "address": self.address, "name": self.name, "icon": self.icon,
                "connected": self.connected, "paired": self.paired, "bonded": self.bonded,
                "trusted": self.trusted, "battery": self.battery}


def address_from_path(path):
    """/org/bluez/hci0/dev_E4_17_D8_C5_97_08 -> E4:17:D8:C5:97:08"""
    leaf = path.rsplit("/", 1)[-1]
    return leaf[4:].replace("_", ":").upper() if leaf.startswith("dev_") else ""


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def _is_pads(node, want):
    if _read(os.path.join(node, "uniq")).lower() == want:
        return True
    for line in _read(os.path.join(node, "device", "uevent")).splitlines():
        if line.startswith("HID_UNIQ=") and line[len("HID_UNIQ="):].strip().lower() == want:
            return True
    return False


def _has_prop(node, prop):
    """Whether sysfs's properties bitmap (hex words, the lowest last) has
    this INPUT_PROP_* bit."""
    words = _read(os.path.join(node, "properties")).split()
    try:
        return bool(words) and bool(int(words[-1 - prop // 64], 16) >> (prop % 64) & 1)
    except (ValueError, IndexError):
        return False


def input_nodes_of(address, root=SYS_INPUT):
    """Every input node the kernel made for this Bluetooth device, in name
    order: [{"input": "input50", "event": "event5" or None, "sensor": True}].
    hid-nintendo makes two (the pad, and its motion sensor, "... (IMU)"),
    hid-playstation three. Matched by its uniq, which hid-nintendo sets to
    the MAC the pad reports, in capitals, or by its HID device's HID_UNIQ,
    which bluetoothd sets to the address for every HID pad. Raises OSError
    if root can't be listed: not knowing isn't the same as none."""
    want = address.lower()
    out = []
    for name in sorted(os.listdir(root)):
        if not name.startswith("input"):
            continue
        node = os.path.join(root, name)
        if not _is_pads(node, want):
            continue
        try:
            events = sorted(e for e in os.listdir(node) if e.startswith("event"))
        except OSError:
            events = []
        out.append({"input": name, "event": events[0] if events else None,
                    "sensor": _has_prop(node, INPUT_PROP_ACCELEROMETER)})
    return out


# ─── BlueZ backend ────────────────────────────────────────────────────────

class BluezBackend:
    """bluetoothd over the system bus, with dbus-fast's asyncio API.

    Uses raw messages rather than proxy objects so nothing depends on
    introspection (python-dbusmock's is incomplete), and a raw handler for the
    agent so it can check that the caller is bluetoothd."""

    name = "bluez"
    checks_input = True  # its pads have input devices in sysfs

    def __init__(self, args):
        self.args = args
        self.core = None
        self.bus = None
        self.owner = None          # unique bus name of bluetoothd, None while it's down
        self.adapter_path = None
        self.adapter = {}
        self.devices = {}          # address -> Device
        self.paths = {}            # object path -> address
        self.agent_registered = False
        self.agent_default = False
        self.generation = 0        # bumped on every bluetoothd (re)start
        self.stopping = False
        self.pairable_at_start = None  # --read-only puts it back on exit

    # ── plumbing ──
    async def call(self, path, iface, member, sig="", body=(), dest=BLUEZ, timeout=None):
        from dbus_fast import Message, MessageType
        msg = Message(destination=dest, path=path, interface=iface, member=member,
                      signature=sig, body=list(body))
        reply = await asyncio.wait_for(self.bus.call(msg), timeout or self.args.dbus_timeout)
        if reply.message_type == MessageType.ERROR:
            raise BtError(reply.error_name, reply.body[0] if reply.body else "")
        return reply.body

    async def set_prop(self, path, iface, name, sig, value):
        from dbus_fast import Variant
        await self.call(path, PROPS, "Set", "ssv", [iface, name, Variant(sig, value)])

    @staticmethod
    def unwrap(props):
        return {k: getattr(v, "value", v) for k, v in props.items()}

    async def start(self, core):
        from dbus_fast import BusType
        from dbus_fast.aio import MessageBus
        self.core = core
        self.bus = await MessageBus(bus_type=BusType.SYSTEM, negotiate_unix_fd=False).connect()
        self.bus.add_message_handler(self.on_message)
        for rule in (
            f"type='signal',sender='{BLUEZ}',interface='{OBJECT_MANAGER}'",
            f"type='signal',sender='{BLUEZ}',interface='{PROPS}',member='PropertiesChanged'",
            "type='signal',sender='org.freedesktop.DBus',interface='org.freedesktop.DBus',"
            f"member='NameOwnerChanged',arg0='{BLUEZ}'",
        ):
            await self.call("/org/freedesktop/DBus", "org.freedesktop.DBus", "AddMatch", "s", [rule],
                            dest="org.freedesktop.DBus")
        try:
            (owner,) = await self.call("/org/freedesktop/DBus", "org.freedesktop.DBus", "GetNameOwner",
                                       "s", [BLUEZ], dest="org.freedesktop.DBus")
        except BtError:
            owner = None
            core.log("bluez_wait", detail="bluetoothd isn't on the bus yet")
        if owner:
            self.owner = owner
            self.core.spawn(self.bluez_up(), "bluez_up")

    async def stop(self):
        # Unregistering the last agent turns Pairable off (below); don't turn
        # it back on on our way out.
        self.stopping = True
        if self.owner and self.agent_registered:
            try:
                await self.call("/org/bluez", AGENT_MANAGER, "UnregisterAgent", "o", [AGENT_PATH], timeout=2)
            except (BtError, asyncio.TimeoutError):
                pass
            else:
                if self.args.read_only:
                    await self.restore_pairable()
        if self.bus:
            self.bus.disconnect()

    async def restore_pairable(self):
        """--read-only promises to leave the adapter as it found it. But with
        AlwaysPairable off (the default), BlueZ makes the adapter bondable
        while any agent is registered and clears that when the last one goes.
        So if Pairable was on before we started, unregistering our agent
        turns it off, and we turn it back on. If it was off, it ends off."""
        if self.pairable_at_start is not True or not self.adapter_path:
            return
        deadline = time.monotonic() + 1.0
        while self.adapter.get("Pairable") is not False and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        if self.adapter.get("Pairable") is False:
            try:
                await self.set_prop(self.adapter_path, ADAPTER, "Pairable", "b", True)
                self.core.log("adapter_restored", name="Pairable", value=True)
            except (BtError, asyncio.TimeoutError) as e:
                self.core.log("adapter_error", name="Pairable", error=getattr(e, "name", "timeout"))

    async def wait_closed(self):
        await self.bus.wait_for_disconnect()

    @property
    def info(self):
        a = self.adapter
        adapter = None
        if self.adapter_path:
            adapter = {"path": self.adapter_path, "address": a.get("Address"), "alias": a.get("Alias"),
                       "powered": a.get("Powered"), "pairable": a.get("Pairable"),
                       "pairable_timeout": a.get("PairableTimeout"),
                       "discoverable": a.get("Discoverable"), "connectable": a.get("Connectable"),
                       "discovering": a.get("Discovering")}
        return {"bluez": self.owner is not None, "adapter": adapter,
                "agent": {"path": AGENT_PATH, "registered": self.agent_registered,
                          "default": self.agent_default},
                "bus_name": self.bus.unique_name if self.bus else None}

    @property
    def ready(self):
        return self.owner is not None and self.adapter_path is not None

    # ── bluetoothd coming and going ──
    async def bluez_up(self):
        """bluetoothd just appeared (or was there at start). It can own its
        name a moment before its objects answer, so keep trying until it
        does or goes away again."""
        self.generation += 1
        gen = self.generation
        delay = 0.2
        while gen == self.generation:
            try:
                await self.load(gen)
                return
            except (BtError, asyncio.TimeoutError) as e:
                self.core.log("bluez_not_ready", error=getattr(e, "name", "timeout"), retry_in=delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 5.0)

    async def load(self, gen):
        (objects,) = await self.call("/", OBJECT_MANAGER, "GetManagedObjects")
        if gen != self.generation:
            return
        self.adapter_path, self.adapter = None, {}
        self.devices, self.paths = {}, {}
        for path in sorted(objects):
            ifaces = objects[path]
            if ADAPTER in ifaces and self.adapter_path is None and self.wanted_adapter(path):
                self.adapter_path, self.adapter = path, self.unwrap(ifaces[ADAPTER])
        for path, ifaces in objects.items():
            if DEVICE in ifaces and self.adapter_path and path.startswith(self.adapter_path + "/"):
                dev = Device(path, self.unwrap(ifaces[DEVICE]))
                if BATTERY in ifaces:
                    dev.battery = self.unwrap(ifaces[BATTERY]).get("Percentage")
                self.devices[dev.address] = dev
                self.paths[path] = dev.address
        if self.pairable_at_start is None and self.adapter_path:
            self.pairable_at_start = self.adapter.get("Pairable")  # before our agent changes it
        await self.register_agent()
        if self.adapter_path:
            await self.setup_adapter()
        else:
            self.core.log("no_adapter", detail="waiting for an adapter to appear")
        self.core.on_bluez(True)

    def bluez_down(self):
        self.generation += 1
        self.owner = None
        self.agent_registered = self.agent_default = False
        self.adapter_path, self.adapter = None, {}
        self.devices, self.paths = {}, {}
        self.core.on_bluez(False)

    def wanted_adapter(self, path):
        return not self.args.adapter or path.rsplit("/", 1)[-1] == self.args.adapter

    async def register_agent(self):
        try:
            await self.call("/org/bluez", AGENT_MANAGER, "RegisterAgent", "os", [AGENT_PATH, "NoInputNoOutput"])
        except BtError as e:
            if e.short != "AlreadyExists":
                raise
        self.agent_registered = True
        await self.call("/org/bluez", AGENT_MANAGER, "RequestDefaultAgent", "o", [AGENT_PATH])
        self.agent_default = True
        self.core.log("agent_registered", path=AGENT_PATH, default=True)

    async def setup_adapter(self):
        """Powered and Pairable on. Connectable and Discoverable stay as they
        are (off): bonded pads still get in, because the kernel page-scans for
        devices on its accept list."""
        a = self.adapter
        self.core.log("adapter", path=self.adapter_path, **{k: a.get(k) for k in (
            "Address", "Powered", "Pairable", "PairableTimeout", "Discoverable", "Connectable")})
        if self.args.read_only:
            return
        wants = [("Powered", "b", True), ("Pairable", "b", True)]
        # A nonzero timeout turns Pairable back off by itself.
        if a.get("PairableTimeout"):
            wants.append(("PairableTimeout", "u", 0))
        for name, sig, value in wants:
            if a.get(name) != value:
                try:
                    await self.set_prop(self.adapter_path, ADAPTER, name, sig, value)
                    self.core.log("adapter_set", name=name, value=value)
                except BtError as e:
                    self.core.log("adapter_error", name=name, error=e.name, detail=e.text)

    # ── incoming messages ──
    def on_message(self, msg):
        from dbus_fast import Message, MessageType
        if msg.message_type == MessageType.METHOD_CALL:
            if msg.path != AGENT_PATH or msg.interface != AGENT:
                return None
            # Anyone on the bus can call an exported object; only bluetoothd's
            # requests mean anything.
            if not self.owner or msg.sender != self.owner:
                return Message.new_error(msg, REJECTED, "only bluetoothd may call the agent")
            self.core.spawn(self.agent_call(msg), "agent")
            return True
        if msg.message_type == MessageType.SIGNAL:
            try:
                self.on_signal(msg)
            except Exception as e:  # noqa: BLE001 -- keep the bus handler alive
                self.core.log("error", where="signal", member=msg.member, detail=repr(e))
        return None

    def on_signal(self, msg):
        if msg.member == "NameOwnerChanged" and msg.sender == "org.freedesktop.DBus":
            name, _, new = msg.body
            if name != BLUEZ:
                return
            if self.owner:
                self.bluez_down()
            if new:
                self.owner = new
                self.core.spawn(self.bluez_up(), "bluez_up")
            return
        if not self.owner or msg.sender != self.owner:
            return
        if msg.interface == OBJECT_MANAGER and msg.member == "InterfacesAdded":
            path, ifaces = msg.body
            self.added(path, {k: self.unwrap(v) for k, v in ifaces.items()})
        elif msg.interface == OBJECT_MANAGER and msg.member == "InterfacesRemoved":
            self.removed(*msg.body)
        elif msg.interface == PROPS and msg.member == "PropertiesChanged":
            iface, changed, invalidated = msg.body
            self.changed(msg.path, iface, self.unwrap(changed), invalidated)

    def added(self, path, ifaces):
        if ADAPTER in ifaces and self.adapter_path is None and self.wanted_adapter(path):
            self.adapter_path, self.adapter = path, ifaces[ADAPTER]
            if self.pairable_at_start is None:
                self.pairable_at_start = self.adapter.get("Pairable")
            self.core.spawn(self.setup_adapter(), "setup_adapter")
            self.core.adapter_changed()
        if DEVICE in ifaces and self.adapter_path and path.startswith(self.adapter_path + "/"):
            props = ifaces[DEVICE]
            address = str(props.get("Address", address_from_path(path))).upper()
            dev = self.devices.get(address)
            if dev is None:
                dev = Device(path, props)
                self.devices[address] = dev
                self.paths[path] = address
                self.core.on_device_added(dev)
            else:
                self.changed(path, DEVICE, props, [])
        if BATTERY in ifaces and path in self.paths:
            self.devices[self.paths[path]].battery = ifaces[BATTERY].get("Percentage")

    def removed(self, path, names):
        if DEVICE in names and path in self.paths:
            dev = self.devices.pop(self.paths.pop(path))
            self.core.on_device_removed(dev)
        elif BATTERY in names and path in self.paths:
            self.devices[self.paths[path]].battery = None
        if ADAPTER in names and path == self.adapter_path:
            # Not ready before the callbacks: these pads went with the
            # adapter, and their bonds are still on disk for when it's back.
            gone = list(self.devices.values())
            self.adapter_path, self.adapter = None, {}
            self.devices, self.paths = {}, {}
            for dev in gone:
                self.core.on_device_removed(dev)
            self.core.log("no_adapter", detail="adapter removed")
            self.core.adapter_changed()

    def changed(self, path, iface, changed, invalidated):
        if iface == ADAPTER and path == self.adapter_path:
            self.adapter.update(changed)
            for k in invalidated:
                self.adapter.pop(k, None)
            if changed.get("Pairable") is False and not self.args.read_only and not self.stopping:
                self.core.log("adapter_pairable_off", detail="turning it back on")
                self.core.spawn(self.setup_adapter(), "setup_adapter")
        elif iface == DEVICE and path in self.paths:
            dev = self.devices[self.paths[path]]
            before = dict(dev.props)
            dev.props.update(changed)
            for k in invalidated:
                dev.props.pop(k, None)
            self.core.on_device_changed(dev, before, changed, invalidated)
        elif iface == BATTERY and path in self.paths:
            self.devices[self.paths[path]].battery = changed.get("Percentage")

    # ── the agent ──
    async def agent_call(self, msg):
        from dbus_fast import Message
        m, args = msg.member, msg.body
        address = address_from_path(args[0]) if args and isinstance(args[0], str) else None
        reply = Message.new_method_return(msg)
        try:
            if m == "Release":
                self.agent_registered = self.agent_default = False
                self.core.log("agent_released")
            elif m == "Cancel":
                self.core.agent_cancel()
            elif m in ("DisplayPinCode", "DisplayPasskey"):
                # NoInputNoOutput means BlueZ shouldn't ask us to show anything.
                self.core.log("agent_display", method=m, address=address, value=args[1])
            elif m == "AuthorizeService":
                if not await self.core.agent_request("authorize_service", address, uuid=args[1]):
                    reply = Message.new_error(msg, REJECTED, "not authorized")
            elif m == "RequestAuthorization":
                if not await self.core.agent_request("authorization", address):
                    reply = Message.new_error(msg, REJECTED, "not authorized")
            elif m == "RequestConfirmation":
                if not await self.core.agent_request("confirmation", address, passkey=args[1]):
                    reply = Message.new_error(msg, REJECTED, "not confirmed")
            elif m == "RequestPinCode":
                if await self.core.agent_request("pin_code", address):
                    reply = Message.new_method_return(msg, "s", ["0000"])
                else:
                    reply = Message.new_error(msg, REJECTED, "no PIN")
            elif m == "RequestPasskey":
                if await self.core.agent_request("passkey", address):
                    reply = Message.new_method_return(msg, "u", [0])
                else:
                    reply = Message.new_error(msg, REJECTED, "no passkey")
            else:
                reply = Message.new_error(msg, "org.freedesktop.DBus.Error.UnknownMethod", m)
        except Exception as e:  # noqa: BLE001 -- always answer bluetoothd
            self.core.log("error", where="agent", method=m, detail=repr(e))
            reply = Message.new_error(msg, REJECTED, "agent error")
        if self.bus and self.bus.connected:
            self.bus.send(reply)

    # ── operations ──
    def dev_path(self, address):
        dev = self.devices.get(address)
        if dev is None:
            raise BtError("org.bluez.Error.DoesNotExist", f"no device {address}")
        return dev.path

    async def start_discovery(self, transport, first=True):
        # Always with a filter: BlueZ then restarts an inquiry that ends
        # straight away, rather than after its 5 s idle gap, and reports
        # every RSSI change rather than only big ones.
        await self.call(self.adapter_path, ADAPTER, "SetDiscoveryFilter", "a{sv}",
                        [{"Transport": _variant("s", transport)}])
        try:
            await self.call(self.adapter_path, ADAPTER, "StartDiscovery")
        except BtError as e:
            if e.short != "InProgress":
                raise

    async def stop_discovery(self):
        # BlueZ refuses StopDiscovery (InProgress) while our StartDiscovery's
        # reply is still on its way, and discovery would then run on: a
        # pairing screen closed at once would leave it inquiring through the
        # next game. Try again until the start has landed.
        for attempt in range(STOP_TRIES):
            if not self.adapter_path:
                return
            try:
                await self.call(self.adapter_path, ADAPTER, "StopDiscovery")
                return
            except BtError as e:
                if e.short == "InProgress" and attempt < STOP_TRIES - 1:
                    await asyncio.sleep(0.1)
                    continue
                self.core.log("stop_discovery", error=e.name, detail=e.text)
                return

    async def pair(self, address):
        await self.call(self.dev_path(address), DEVICE, "Pair", timeout=self.args.pair_call_timeout)

    async def cancel_pairing(self, address):
        await self.call(self.dev_path(address), DEVICE, "CancelPairing")

    async def get_bonded(self, address):
        """Fresh read of Bonded; None if this BlueZ has no such property."""
        try:
            (v,) = await self.call(self.dev_path(address), PROPS, "Get", "ss", [DEVICE, "Bonded"])
            return bool(v.value)
        except BtError:
            return None

    async def set_trusted(self, address, value):
        await self.set_prop(self.dev_path(address), DEVICE, "Trusted", "b", value)

    async def connect(self, address):
        await self.call(self.dev_path(address), DEVICE, "Connect", timeout=self.args.pair_call_timeout)

    async def connect_audio_profile(self, address):
        await self.call(self.dev_path(address), DEVICE, "ConnectProfile", "s", [A2DP_SINK_UUID])

    async def remove(self, address):
        await self.call(self.adapter_path, ADAPTER, "RemoveDevice", "o", [self.dev_path(address)])

    async def disconnect(self, address):
        await self.call(self.dev_path(address), DEVICE, "Disconnect")


def _variant(sig, value):
    from dbus_fast import Variant
    return Variant(sig, value)


# ─── Fake backend ─────────────────────────────────────────────────────────

class FakeBackend:
    """No radio, no D-Bus: a pretend adapter for building the launcher's
    screens on the Mac or in the sim. It starts with one paired, connected
    pad. Every discovery finds a neighbour's phone. A pair or scan session
    also finds, after two seconds, a new gamepad in pairing mode, as if the
    player put one in pairing mode when the screen opened (one a session:
    a multi session restarting discovery between pads gets no more). The
    fake command adds pads in pairing mode, even while discovery runs, and
    makes pads drop, wake, unplug themselves or ask for authorization."""

    name = "fake"
    checks_input = False  # its pads have no input devices

    def __init__(self, args):
        self.args = args
        self.core = None
        self.owner = "fake"
        self.adapter_path = f"/org/bluez/{args.adapter or 'hci0'}"
        self.adapter = {"Address": "D8:3A:DD:00:00:01", "Alias": "couchmix", "Powered": True,
                        "Pairable": False, "PairableTimeout": 0, "Discoverable": False,
                        "Connectable": False, "Discovering": False}
        self.devices = {}
        self.discovering = False
        self.advertising = []   # pads waiting to be found by the next discovery
        self.timers = []
        self.seq = 0

    ready = property(lambda self: True)

    @property
    def info(self):
        a = self.adapter
        return {"bluez": True, "adapter": {"path": self.adapter_path, "address": a["Address"],
                                           "alias": a["Alias"], "powered": a["Powered"],
                                           "pairable": a["Pairable"], "pairable_timeout": 0,
                                           "discoverable": False, "connectable": False,
                                           "discovering": self.discovering},
                "agent": {"path": AGENT_PATH, "registered": True, "default": True},
                "bus_name": None}

    async def start(self, core):
        self.core = core
        if not self.args.read_only:
            self.adapter["Pairable"] = True
        self.add({"Address": "E4:17:D8:00:00:01", "Name": "Pro Controller", "Icon": GAMEPAD_ICON,
                  "Class": 0x002508, "Paired": True, "Bonded": True, "Trusted": True,
                  "Connected": True})
        core.on_bluez(True)

    async def stop(self):
        for t in self.timers:
            t.cancel()

    async def wait_closed(self):
        await asyncio.Event().wait()

    def add(self, props):
        props.setdefault("Paired", False)
        props.setdefault("Bonded", False)
        props.setdefault("Trusted", False)
        props.setdefault("Connected", False)
        address = props["Address"].upper()
        dev = Device(self.adapter_path + "/dev_" + address.replace(":", "_"), props)
        self.devices[address] = dev
        self.core.on_device_added(dev)
        return dev

    def update(self, dev, **changed):
        before = dict(dev.props)
        invalidated = [k for k, v in changed.items() if v is None]
        for k in invalidated:
            dev.props.pop(k, None)
            del changed[k]
        dev.props.update(changed)
        self.core.on_device_changed(dev, before, changed, invalidated)

    def later(self, delay, fn, *args):
        loop = asyncio.get_running_loop()
        now = loop.time()  # a pairing screen left open for hours mustn't pile them up
        self.timers = [t for t in self.timers if t.when() > now and not t.cancelled()]
        self.timers.append(loop.call_later(delay, fn, *args))

    def appear(self, pad, advertised=False):
        if not self.discovering:
            return
        if advertised and not any(p is pad for p in self.advertising):
            return  # out of pairing mode (paired) since this discovery began
        dev = self.devices.get(pad["Address"])
        if dev:
            self.update(dev, RSSI=pad["RSSI"])
        else:
            self.add({k: v for k, v in pad.items() if k[0].isupper()})

    async def start_discovery(self, transport, first=True):
        self.discovering = True
        if first and self.core.session.mode == "audio_scan" and not self.advertising:
            self.advertising.append({"after": 0.8, "Address": "E4:17:D8:00:03:01",
                                     "Name": "Studio Headphones", "Icon": "audio-headphones",
                                     "UUIDs": [A2DP_SINK_UUID], "RSSI": -45})
        elif not self.advertising and first:
            self.seq += 1
            self.advertising.append({"after": 2.0, "Address": f"E4:17:D8:00:01:{self.seq:02X}",
                                     "Name": "Pro Controller", "Icon": GAMEPAD_ICON,
                                     "Class": 0x002508, "RSSI": -55})
        self.later(0.5, self.appear, {"Address": "5C:F9:38:00:00:01", "Name": "Neighbour's phone",
                                      "Icon": "phone", "Class": 0x5a020c, "RSSI": -78})
        for pad in self.advertising:
            self.later(pad.pop("after", 1.0), self.appear, pad, True)

    async def stop_discovery(self):
        self.discovering = False
        for dev in self.devices.values():
            if dev.rssi is not None:
                self.update(dev, RSSI=None)

    async def pair(self, address):
        dev = self.devices[address]
        await asyncio.sleep(1.0)
        pad = next((p for p in self.advertising if p["Address"] == address), {})
        if pad.get("pair_error"):
            self.advertising.remove(pad)
            raise BtError(pad["pair_error"], "fake failure")
        if dev.paired:
            raise BtError("org.bluez.Error.AlreadyExists", "Already Exists")
        if pad:
            self.advertising.remove(pad)  # out of pairing mode once paired
        self.update(dev, Connected=True, Paired=True, Bonded=True)

    async def cancel_pairing(self, address):
        pass

    async def get_bonded(self, address):
        return self.devices[address].bonded

    async def set_trusted(self, address, value):
        self.update(self.devices[address], Trusted=value)

    async def connect(self, address):
        await asyncio.sleep(0.3)
        dev = self.devices[address]
        if getattr(dev, "stale", False):
            # Its key is gone: the link comes up and drops.
            self.update(dev, Connected=True)
            await asyncio.sleep(0.1)
            self.update(dev, Connected=False)
            raise BtError("org.bluez.Error.Failed", "br-connection-create-socket")
        self.update(dev, Connected=True)

    async def disconnect(self, address):
        self.update(self.devices[address], Connected=False)

    async def remove(self, address):
        dev = self.devices.pop(address)
        self.core.on_device_removed(dev)

    async def fake(self, msg):
        """Commands for driving the fake from a test or a terminal:
          advertise  {"address", "name", "icon", "rssi", "after", "pair_error"}
                     a pad in pairing mode: discovery finds it, "after"
                     seconds after it starts (or now, if it's running), and
                     every time it starts again, until it's paired
          disconnect {"address"}   the pad sleeps or leaves
          connect    {"address"}   the pad wakes and reconnects
          unplug     {"address"}   the pad drops its bond (virtual cable unplug)
          authorize  {"address"}   a DualShock 4 plugged in by cable asks to pair
          stale      {"address"}   a paired pad put in pairing mode drops its own key, as
                                   the 8BitDo does mid-game: it disconnects
                                   and is heard by inquiry still paired here; Pair says
                                   AlreadyExists and Connect fails (its link flapping up
                                   and down) until the Pi's pairing is removed
        """
        op = msg.get("op")
        address = str(msg.get("address", "")).upper()
        dev = self.devices.get(address)
        if op == "advertise":
            self.seq += 1
            self.advertising.append({
                "after": float(msg.get("after", 1.0)),
                "Address": address or f"E4:17:D8:00:02:{self.seq:02X}",
                "Name": msg.get("name", "Pro Controller"), "Icon": msg.get("icon", GAMEPAD_ICON),
                "Class": int(msg.get("class", 0x002508)), "RSSI": int(msg.get("rssi", -55)),
                "UUIDs": msg.get("uuids", []), "pair_error": msg.get("pair_error")})
            if self.discovering:  # a pairing screen that's open already hears it
                pad = self.advertising[-1]
                self.later(pad.pop("after"), self.appear, pad, True)
            return {"ok": True}
        if op == "authorize":
            if dev is None:
                dev = self.add({"Address": address or "1C:A0:B8:00:00:01", "Name": "Wireless Controller",
                                "Icon": GAMEPAD_ICON, "Class": 0x002508})
            self.core.spawn(self.cable_pair(dev), "cable_pair")
            return {"ok": True}
        if dev is None:
            return {"ok": False, "error": f"no device {address}"}
        if op == "stale":
            dev.stale = True
            self.update(dev, Connected=False)
            self.seq += 1
            self.advertising.append({"after": float(msg.get("after", 0.5)), "Address": address,
                                     "Name": dev.name or "Pro Controller", "Icon": dev.icon or GAMEPAD_ICON,
                                     "Class": dev.props.get("Class", 0x002508), "RSSI": int(msg.get("rssi", -60))})
            if self.discovering:
                pad = self.advertising[-1]
                self.later(pad.pop("after"), self.appear, pad, True)
            return {"ok": True}
        if op == "disconnect":
            self.update(dev, Connected=False)
        elif op == "connect":
            self.update(dev, Connected=True)
        elif op == "unplug":
            self.update(dev, Connected=False, Paired=False, Bonded=False)
        else:
            return {"ok": False, "error": f"unknown fake op {op!r}"}
        return {"ok": True}

    async def cable_pair(self, dev):
        if await self.core.agent_request("authorize_service", dev.address, uuid=HID_UUID):
            # A real DS4 bonds when it first connects without the cable.
            await asyncio.sleep(1.0)
            self.update(dev, Paired=True, Bonded=True, Connected=True)


# ─── The manager ──────────────────────────────────────────────────────────

class Session:
    """One pair_start or scan: discovery, then (for a single pair) one pad.
    A multi session (the pairing screen) pairs pad after pad until it's
    canceled."""

    def __init__(self, sid, mode, transport, rssi_min, window, multi=False, owner=None,
                 burst=(BURST_ON_S, BURST_OFF_S, IDLE_ON_S, IDLE_OFF_S, FAST_FOR_S)):
        self.id = sid
        self.mode = mode
        self.multi = multi
        self.owner = owner       # a multi session ends when this client hangs up
        self.transport = transport
        self.rssi_min = rssi_min
        self.window = window     # None: no timeout (a multi session)
        # A multi session's bursts (both offs 0: nonstop), and until when
        # they're burst_on/burst_off rather than idle_on/idle_off.
        self.burst_on, self.burst_off, self.idle_on, self.idle_off, self.fast_for = burst
        self.fast_until = time.monotonic() + self.fast_for
        self.burst_end = None    # this burst's discovery stops then
        self.wake = asyncio.Event()  # a rest is cut short (someone's here), or a hold changed
        self.rest_cut = False    # pair_liven: end the rest under way right now
        self.fast_bursts = None  # the last burst's pace, for the log
        self.deadline = None if window is None else time.monotonic() + window
        self.state = "starting"
        self.discovering = False
        self.discoveries = 0     # StartDiscovery calls so far
        self.seen = {}           # address -> what discovery reported in this session
        self.candidates = asyncio.Queue()  # addresses; None wakes a multi session
        self.queued = set()      # a multi session's addresses in candidates
        self.target = None       # the device being paired or connected
        self.repaired = set()
        self.fresh = {}          # address -> stale pairings removed in this multi session
        self.paired = []         # a multi session's pads, in order
        self.tries = {}          # address -> failures in this multi session
        self.retry_at = {}       # address -> not before this again
        self.task = None
        self.early_cancel = None  # a cancel that came before the task ran
        self.canceling = False
        self.result = None

    def cancel(self, reason=None):
        """End the session early. A task canceled before its first step is
        closed without running its try/finally, and a cancel landing in the
        cleanup skips the rest of it. Either way there'd be no StopDiscovery
        and no session_done, and the session would stay stuck, refusing every
        later pair_start. So a cancel before the task runs is left for
        run_session to find, and one during the cleanup is dropped."""
        if self.state in ("stopping", "done"):
            return
        self.canceling = True
        if self.state == "starting":
            self.early_cancel = self.early_cancel or reason or "canceled"
        elif self.task:
            self.task.cancel(reason)

    def describe(self):
        remaining = None if self.deadline is None else max(0.0, round(self.deadline - time.monotonic(), 1))
        d = {"id": self.id, "mode": self.mode, "multi": self.multi, "state": self.state,
             "transport": self.transport, "rssi_min": self.rssi_min, "target": self.target,
             "remaining": remaining}
        if self.multi:
            d["paired"] = list(self.paired)
            d["burst"] = {"on": self.burst_on, "off": self.burst_off, "idle_on": self.idle_on,
                          "idle_off": self.idle_off, "fast_for": self.fast_for}
            d["fast"] = self.fast
        return d

    @property
    def fast(self):
        """Bursts of burst_on, burst_off apart (someone's likely pairing),
        not idle_on, idle_off apart."""
        return time.monotonic() < self.fast_until

    @property
    def pace(self):
        """(on, off) for the burst starting now, or the rest under way."""
        return (self.burst_on, self.burst_off) if self.fast else (self.idle_on, self.idle_off)

    @property
    def nonstop(self):
        return not self.burst_off and not self.idle_off

    def liven(self, immediate=False):
        """Someone's at the console: bursts every burst_off again, for
        fast_for, starting with the rest under way. With immediate, a rest
        under way ends now."""
        self.fast_until = max(self.fast_until, time.monotonic() + self.fast_for)
        if immediate and self.state == "resting":
            self.rest_cut = True
        self.wake.set()

    def interrupt(self):
        """A gamepad's connection changed (Manager.hold): a burst under way
        ends now, and a rest or a hold under way looks again."""
        if self.discovering:
            self.burst_end = time.monotonic()
            self.candidates.put_nowait(None)  # wakes take(), which then finds the burst over
        self.wake.set()


class Prompt:
    def __init__(self, pid, kind, address, timeout):
        self.id = pid
        self.kind = kind
        self.address = address
        self.timeout = timeout
        self.deadline = time.monotonic() + timeout
        self.future = asyncio.get_running_loop().create_future()
        self.event = {}  # the prompt event, for clients that connect later


class Manager:
    def __init__(self, args, backend):
        self.args = args
        self.backend = backend
        self.events = EventLog(os.path.join(args.results, "bt-events.jsonl"))
        self.clients = []
        self.session = None
        self.session_seq = 0
        self.prompts = {}
        self.prompt_seq = 0
        self.announced = {}             # address -> kind, survives loss of the BlueZ object
        self.audio_path = Path(args.results) / "bt-audio.json"
        self.last_audio = None
        self.audio_loss = None
        self.boot_connect = None
        self.boot_checked = False
        self.boot_deadline = time.monotonic() + 15
        self.audio_enabled = backend.name == "fake"
        if backend.name == "bluez":
            # The shared loader also identifies older images by release or DT.
            # A missing loader or unusable profile leaves only controllers on.
            try:
                sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runner"))
                from device_profile import load_profile
                self.audio_enabled = load_profile()["audio"]["bluetooth"] is True
            except (ImportError, OSError, ValueError, KeyError, TypeError) as e:
                self.log("audio_profile_failed", detail=str(e))
        self.removing = {}              # address -> our RemoveDevice calls in flight
        self.removed_at = {}            # address -> when our last RemoveDevice returned
        self.input_watch = {}           # address -> (connection number, when) awaiting its input check
        self.input_seq = 0
        self.nudges = {}                # address -> (disconnects for no input or silence, when the last was)
        self.expect_back = set()        # pads we disconnected for that: their reconnection holds discovery
        self.holds = {}                 # address -> (monotonic until, reason): no discovery till then
        self.link_timeouts = {}         # address -> the link supervision timeout set on its link, in ms
        if args.settle is None:
            args.settle = FAKE_SETTLE_S if isinstance(backend, FakeBackend) else SETTLE_S
        self.tasks = set()
        self.stopping = False           # on the way out: no new sessions

    # ── output ──
    def spawn(self, coro, where):
        """Run a coroutine in the background, logging what it raises. The
        loop keeps only weak references to tasks, so hold one until it ends."""
        async def run():
            try:
                await coro
            except asyncio.CancelledError:
                pass
            except Exception as e:  # noqa: BLE001
                self.log("error", where=where, detail=repr(e))
        task = asyncio.ensure_future(run())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def log(self, kind, quiet=False, **fields):
        """To the event log, and the journal unless it's quiet."""
        self.events.write(kind, **fields)
        if kind not in QUIET and not quiet:
            print(f"couchmix-bt: {kind} {json.dumps(fields)}", flush=True)

    def emit(self, event, quiet=False, **fields):
        # "kind" is already the record type in the local event log.
        logged = fields.copy()
        if "kind" in logged:
            logged["device_kind"] = logged.pop("kind")
        self.log("event", quiet=quiet, event=event, **logged)
        line = (json.dumps({"event": event, **fields}) + "\n").encode()
        for w in list(self.clients):
            self.send(w, line)

    def send(self, writer, line):
        if writer.is_closing():
            if writer in self.clients:
                self.clients.remove(writer)
            return
        writer.write(line)

    # ── backend callbacks ──
    def on_bluez(self, up):
        self.emit("bluez", up=up)
        if up:
            # Pads already connected at start (or after a bluetoothd restart)
            # aren't news, and hold no discovery: they were set up long ago.
            self.announced = {d.address: d.kind for d in self.backend.devices.values() if d.paired and d.connected}
            for address in sorted(self.announced):
                if self.announced[address] == "gamepad":
                    self.watch_input(self.backend.devices[address], fresh=False)
                    self.set_link_timeout(self.backend.devices[address])
            self.reconnect_audio()
        else:
            if self.boot_connect:
                self.boot_connect.cancel()
            self.input_watch.clear()
            for address in sorted(self.announced):
                self.emit("disconnected", address=address, kind=self.announced[address])
            self.announced.clear()
            s = self.session
            if s and not s.multi:
                s.cancel("bluez_gone")
            self.agent_cancel()
        self.adapter_changed()

    def adapter_changed(self):
        """bluetoothd or the adapter came or went. A multi session waits
        them out: its discovery went with them, and it starts discovery
        again once they're back."""
        self.emit("adapter", present=self.backend.ready)
        s = self.session
        if not s or not s.multi:
            return
        if not self.backend.ready and s.discovering:
            s.discovering = False
            self.emit("discovering", session=s.id, on=False)
        s.candidates.put_nowait(None)

    def expected_removal(self, address):
        """Whether we removed this pad ourselves. BlueZ's InterfacesRemoved
        can come before RemoveDevice's reply or just after it, and for a
        connected pad the reply waits for the link to drop, which takes as
        long as a dying link takes. So count the call while it's in flight
        and for a few seconds after it returns."""
        if self.removing.get(address):
            return True
        return time.monotonic() - self.removed_at.get(address, float("-inf")) < 5.0

    def on_device_added(self, dev):
        # A USB adapter and its saved devices can arrive after bluetoothd.
        if dev.address == self.last_audio and not self.boot_checked:
            self.reconnect_audio()
        self.check_connected(dev)
        self.observe(dev, dev.props)

    def on_device_changed(self, dev, before, changed, invalidated):
        if changed.get("Paired") is False and before.get("Paired"):
            if not self.expected_removal(dev.address):
                # A pad that sends a virtual cable unplug makes BlueZ drop
                # its bond, with nobody asking.
                self.emit("forgotten", kind=dev.kind, address=dev.address, name=dev.name, reason="unpaired")
        self.connection_changed(dev, before, changed)
        if self.last_audio == dev.address and not self.stopping:
            if changed.get("Paired") is False:
                self.remember_audio(None)
            elif changed.get("Connected") is False and before.get("Connected"):
                # bluetoothd can drop the ACL before our SIGTERM on shutdown.
                # Allow a short interruption before retiring an idle output.
                if self.audio_loss:
                    self.audio_loss.cancel()
                self.audio_loss = asyncio.get_running_loop().call_later(15, self.audio_disconnected, dev)
            elif not self.boot_checked:
                self.reconnect_audio()
        self.check_connected(dev)
        self.observe(dev, changed)

    # ── no discovery around a connection ──
    def checks_pads(self):
        return self.args.input_wait > 0 and not self.args.read_only and self.backend.checks_input

    def connection_changed(self, dev, before, changed):
        """A gamepad's connection is changing: hold discovery. While its
        driver sets it up too, when check_pad is there to say it's done."""
        if dev.kind != "gamepad":
            return
        if "Connected" in changed and bool(changed["Connected"]) != bool(before.get("Connected")):
            if changed["Connected"]:
                setting_up = self.args.input_wait if self.checks_pads() else 0.0
                self.hold(dev, "connected", self.args.settle + setting_up)
            elif dev.address in self.expect_back:
                # We disconnected it so it would come back: let it page in
                # with the radio quiet.
                self.expect_back.discard(dev.address)
                self.hold(dev, "reconnecting")
            else:
                # It's gone (a pairing that failed, a pad turned off or out
                # of range): nothing of it to keep the radio quiet for.
                self.unhold(dev.address)
        elif changed.get("Paired") and not before.get("Paired"):
            self.hold(dev, "paired")

    def hold(self, dev, reason, seconds=None):
        """No discovery for seconds (--settle) from now, for this pad, or
        longer if it's held longer already: Paired comes after Connected
        when the Pi pairs a pad, and mustn't cut short the hold for its
        driver's setup. Only set_up, its driver done, ends a hold sooner. A
        burst under way ends at once."""
        seconds = self.args.settle if seconds is None else seconds
        if self.args.settle <= 0:
            return
        now = time.monotonic()
        until = now + seconds
        last = self.holds.get(dev.address)
        if last and last[0] > until and reason != "set_up":
            until = last[0]
        self.holds[dev.address] = (until, reason)
        s = self.session
        cut = bool(s and s.multi and s.discovering)
        self.log("hold", address=dev.address, name=dev.name, reason=reason, seconds=round(until - now, 1),
                 discovering=cut, **({"session": s.id} if s else {}))
        if s and s.multi:
            s.interrupt()

    def unhold(self, address):
        """This pad's hold is over: it disconnected, or is gone."""
        if self.holds.pop(address, None) is None:
            return
        self.log("unhold", address=address)
        s = self.session
        if s and s.multi:
            s.wake.set()  # a burst held back for it looks again (hush)

    def held(self):
        """(until, reason, address) of the hold that lasts longest, or None."""
        now = time.monotonic()
        best = None
        for address, (until, reason) in list(self.holds.items()):
            if until <= now:
                del self.holds[address]
            elif best is None or until > best[0]:
                best = (until, reason, address)
        return best

    def on_device_removed(self, dev):
        self.input_watch.pop(dev.address, None)
        self.expect_back.discard(dev.address)
        self.unhold(dev.address)
        if dev.address in self.announced:
            self.announced.pop(dev.address, None)
            self.emit("disconnected", kind=dev.kind, address=dev.address, name=dev.name, icon=dev.icon)
        if not self.expected_removal(dev.address) and dev.paired:
            if self.backend.ready and self.last_audio == dev.address:
                self.remember_audio(None)
            self.emit("forgotten", kind=dev.kind, address=dev.address, name=dev.name, reason="removed")
        if self.session:
            seen = self.session.seen.pop(dev.address, None)
            if seen and self.session.mode == "audio_scan" and seen.get("verdict") == "audio_candidate":
                self.emit("found", kind=dev.kind, session=self.session.id, address=dev.address,
                          name=dev.name, icon=dev.icon, **{"class": dev.cls},
                          rssi=seen.get("rssi"), paired=False, verdict="removed")
            if not self.expected_removal(dev.address) and dev.paired:
                # Forgotten from elsewhere (Settings' Forget, bluetoothctl):
                # a fresh start for it, however often it failed before. Not
                # a pad that was never paired: BlueZ drops those itself
                # (TemporaryTimeout, 30 s after it last heard one), and a
                # pad that failed three times stays given up on.
                self.session.tries.pop(dev.address, None)
                self.session.retry_at.pop(dev.address, None)

    def check_connected(self, dev):
        s = self.session
        if s and s.target == dev.address and (s.mode in AUDIO_TARGETS or s.state in ("pairing", "connecting")):
            return  # the session reports its own pad once it's done with it
        up = dev.connected and dev.paired
        if up and dev.address not in self.announced:
            self.announced[dev.address] = dev.kind
            if dev.kind == "audio" and dev.trusted:
                self.remember_audio(dev.address)
            self.emit("connected", kind=dev.kind, address=dev.address, name=dev.name, icon=dev.icon)
            if dev.kind == "gamepad":
                self.watch_input(dev)
                self.set_link_timeout(dev)
            if s and s.multi:
                s.liven()  # a player's here, and may have a new pad to pair too
        elif not dev.connected and dev.address in self.announced:
            self.announced.pop(dev.address, None)
            self.input_watch.pop(dev.address, None)
            self.link_timeouts.pop(dev.address, None)
            self.emit("disconnected", kind=dev.kind, address=dev.address, name=dev.name, icon=dev.icon)

    # ── a gamepad's link supervision timeout ──
    def set_link_timeout(self, dev):
        """A gamepad just connected (or was connected at start): its link
        drops after --link-timeout seconds of silence, not the spec's 20."""
        if (self.args.link_timeout <= 0 or self.args.read_only or self.backend.name != "bluez"
                or dev.kind != "gamepad"):
            return
        self.spawn(self.link_timeout(dev.address, dev.name), "link_timeout")

    async def link_timeout(self, address, name):
        slots = max(LSTO_SLOTS[0], min(LSTO_SLOTS[1], round(self.args.link_timeout / 0.000625)))
        adapter = (self.backend.adapter_path or "/hci0").rsplit("/", 1)[-1]
        out = {}
        for attempt in range(LSTO_TRIES):
            dev = self.backend.devices.get(address)
            if not (dev and dev.connected):
                return  # gone meanwhile
            out = await self.run_lsto(adapter, address, slots)
            if out.get("ok") or out.get("error") != "not_connected":
                break
            await asyncio.sleep(LSTO_RETRY_S)
        fields = {k: out.get(k) for k in ("handle", "role", "error", "detail") if out.get(k) is not None}
        if out.get("ok"):
            self.link_timeouts[address] = out.get("ms")
            fields.update(ms=out.get("ms"), was_ms=round(out.get("was", 0) * 0.625, 1))
        self.log("link_timeout", address=address, name=name, ok=bool(out.get("ok")),
                 want_ms=round(slots * 0.625, 1), tries=attempt + 1, **fields)

    async def run_lsto(self, adapter, address, slots):
        """The helper's one line of JSON, or what went wrong running it."""
        try:
            proc = await asyncio.create_subprocess_exec(
                self.args.lsto_helper, "-i", adapter, address, str(slots),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        except OSError as e:
            return {"ok": False, "error": "no_helper", "detail": f"{self.args.lsto_helper}: {e.strerror or e}"}
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), 5.0)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return {"ok": False, "error": "helper_timeout", "detail": "no answer in 5 s"}
        try:
            out = json.loads(stdout.decode(errors="replace").strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {"ok": False, "error": "helper_failed",
                    "detail": (stderr or stdout).decode(errors="replace").strip()[:200]}
        return out if isinstance(out, dict) else {"ok": False, "error": "helper_failed", "detail": str(out)[:200]}

    # ── a connected gamepad with no input device, or one that says nothing ──
    def watch_input(self, dev, fresh=True):
        """It just connected (fresh), or was connected when this service
        started: check its driver sets it up, and that it talks."""
        if not self.checks_pads() or dev.kind != "gamepad":
            return
        self.input_seq += 1
        self.input_watch[dev.address] = (self.input_seq, time.monotonic())
        self.spawn(self.check_pad(dev.address, self.input_seq, fresh), "check_pad")

    def watching(self, address, n):
        """Whether the check numbered n is still this pad's: it's still
        connected, and hasn't reconnected since."""
        watch = self.input_watch.get(address)
        dev = self.backend.devices.get(address)
        return bool(watch and watch[0] == n and dev and dev.connected and dev.paired)

    def busy(self, address):
        """Being paired, or asking something: no input device yet is no
        sign of trouble."""
        s = self.session
        return bool((s and s.target == address) or any(p.address == address for p in self.prompts.values()))

    async def check_pad(self, address, n, fresh=True):
        """A gamepad that just connected. With no input device --input-wait
        seconds on, it's disconnected once so that its driver probes it
        again when it reconnects. Once it has one, a pad with a motion
        sensor has --silent-wait seconds to send something (listen). Not
        while it's asking something, or being paired."""
        since = self.input_watch[address][1]
        deadline = since + self.args.input_wait
        while True:
            if not self.watching(address, n):
                return  # it disconnected, or reconnected and has a newer check
            try:
                nodes = input_nodes_of(address, self.args.sys_input)
            except OSError as e:
                del self.input_watch[address]
                self.log("input_check_failed", address=address, detail=repr(e))
                return
            now = time.monotonic()
            if nodes:
                break
            if now >= deadline:
                if self.busy(address):
                    deadline = now + self.args.input_wait
                else:
                    del self.input_watch[address]
                    await self.nudge(address, "no_input", since)
                    return
            await asyncio.sleep(max(0.01, min(INPUT_POLL_S, deadline - now)))
        set_up = time.monotonic()
        dev = self.backend.devices[address]
        if fresh:
            self.hold(dev, "set_up")  # its driver's done: --settle from now
        heard = await self.listen(address, n, set_up) if self.args.silent_wait > 0 else None
        if not self.watching(address, n):
            return
        del self.input_watch[address]
        fields = dict(address=address, name=dev.name, input_after_s=round(set_up - since, 2))
        if heard is None:  # --silent-wait 0: an input device is all it takes
            self.nudges.pop(address, None)
            self.log("pad_setup", **fields, first_event_after_s=None)
            return
        fields.update(sensor=bool(heard["sensors"]), nodes=heard["read"])
        if heard["first"] is not None:
            self.nudges.pop(address, None)  # set up and talking: the backoff starts over
            self.log("pad_setup", **fields, first_event_after_s=round(heard["first"] - set_up, 2))
            return
        self.log("pad_setup", **fields, first_event_after_s=None)
        if heard["sensors"] and not heard["sensors_read"]:
            self.log("input_check_failed", address=address,
                     detail=f"can't read its motion sensor: {heard['unreadable']}")
            return
        if not heard["sensors"]:
            # A still pad without a motion sensor reports nothing: no
            # telling it from a silent one.
            self.nudges.pop(address, None)
            return
        if self.busy(address):
            return
        await self.nudge(address, "silent_pad", since, input_after_s=fields["input_after_s"],
                         nodes=heard["read"])

    async def listen(self, address, n, set_up):
        """Read the pad's event nodes, read-only, until one has an event,
        or --silent-wait seconds after its first motion-sensor node opened.
        A pad with no such node SENSOR_GRACE_S after set_up has none (a
        driver makes them all at once), and isn't listened to longer than
        that: its silence means nothing. Reading doesn't take
        anything from anyone: every reader of an evdev node gets every
        event. Returns {"first": when the first event came or None,
        "sensors": its motion-sensor nodes, "sensors_read": those opened,
        "read": the nodes opened, "unreadable": {node: error}}, or None
        if it went meanwhile."""
        fds, unreadable, sensors = {}, {}, set()
        sensor_at, listed = None, 0.0
        out = {"first": None}
        try:
            while True:
                if not self.watching(address, n):
                    return None
                now = time.monotonic()
                if now - listed >= RELIST_S:
                    listed = now
                    try:
                        nodes = input_nodes_of(address, self.args.sys_input)
                    except OSError:
                        nodes = []
                    for node in nodes:
                        ev = node["event"]
                        if not ev or ev in fds:
                            continue
                        if node["sensor"]:
                            sensors.add(ev)
                        try:
                            fds[ev] = os.open(os.path.join(self.args.dev_input, ev),
                                              os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
                            unreadable.pop(ev, None)
                        except OSError as e:
                            unreadable[ev] = e.strerror or repr(e)  # udev may not have opened it up yet
                if sensor_at is None and sensors & fds.keys():
                    sensor_at = now
                for ev, fd in list(fds.items()):
                    try:
                        data = os.read(fd, EVENT_READ)
                    except BlockingIOError:
                        continue
                    except OSError:  # the node went (ENODEV)
                        os.close(fds.pop(ev))
                        continue
                    if data:
                        out["first"] = now
                        break
                if out["first"] is not None:
                    break
                if sensor_at is not None:
                    if now >= sensor_at + self.args.silent_wait:
                        break
                elif now >= set_up + (self.args.silent_wait if sensors else min(SENSOR_GRACE_S,
                                                                                self.args.silent_wait)):
                    break  # none, or one it can't open
                await asyncio.sleep(READ_POLL_S)
        finally:
            read = sorted(fds)
            for fd in fds.values():
                os.close(fd)
        out.update(sensors=sorted(sensors), sensors_read=sorted(sensors & set(read)), read=read,
                   unreadable=unreadable)
        return out

    async def nudge(self, address, event, since, **extra):
        """Disconnect a pad whose connection came up broken (no_input,
        silent_pad), so it reconnects and its driver sets it up afresh.
        A pad that comes back no better isn't disconnected again for
        --input-backoff seconds, then twice that, up to 16 minutes."""
        dev = self.backend.devices.get(address)
        now = time.monotonic()
        nudges, last = self.nudges.get(address, (0, None))
        fields = dict(address=address, name=dev.name if dev else address, after_s=round(now - since, 1), **extra)
        if nudges:
            wait = min(self.args.input_backoff * 2 ** (nudges - 1), INPUT_BACKOFF_MAX_S)
            if now - last < wait:
                # It came back no better: not again so soon. Turning it off
                # and on still makes the driver probe it again.
                self.emit(event, **fields, action="backoff", nudges=nudges,
                          next_in=round(wait - (now - last), 1))
                return
        self.nudges[address] = (nudges + 1, now)
        self.emit(event, **fields, action="disconnect", nudges=nudges + 1)
        self.expect_back.add(address)
        try:
            await self.backend.disconnect(address)
        except (BtError, asyncio.TimeoutError) as e:
            self.expect_back.discard(address)
            self.log(f"{event}_disconnect_failed", address=address, error=getattr(e, "name", "timeout"),
                     detail=getattr(e, "text", ""))

    # ── discovery ──
    def verdict(self, s, dev):
        if dev.connected:
            return "connected"   # already in use, not in pairing mode
        if s.mode == "audio_scan":
            if dev.kind != "audio":
                return "not_audio"
        elif dev.kind != "gamepad":
            return "not_gamepad"
        rssi = s.seen[dev.address]["rssi"]
        if s.rssi_min is not None and rssi < s.rssi_min:
            return "weak_signal"
        return "audio_candidate" if s.mode == "audio_scan" else "candidate"

    def may_try(self, s, address):
        """A multi session tries a pad again a while after it failed, a few
        times at most, and never while it's already on it."""
        return (address != s.target and s.tries.get(address, 0) < MULTI_TRIES
                and s.retry_at.get(address, 0.0) <= time.monotonic())

    def observe(self, dev, changed):
        s = self.session
        if s and s.discovering:
            self.observe_in(s, dev, changed)
        elif s and s.mode == "audio_scan" and dev.address in s.seen and (
                changed.keys() & {"Name", "Alias", "Icon", "UUIDs", "Class", "Paired", "Connected"}):
            # SDP or connection state can change between bursts.
            self.observe_in(s, dev, changed)

    def observe_in(self, s, dev, changed):
        """Look at a device discovery reported during a session. A device
        counts as found only once it reports an RSSI during this session;
        objects BlueZ already had, like bonded pads that are asleep, don't."""
        rssi = changed.get("RSSI")
        if rssi is not None:
            seen = s.seen.setdefault(dev.address, {"rssi_max": rssi})
            seen["rssi"] = rssi
            seen["rssi_max"] = max(seen["rssi_max"], rssi)
            seen["at"] = time.monotonic()
            self.log("rssi", session=s.id, address=dev.address, name=dev.name, icon=dev.icon,
                     cls=dev.cls, rssi=rssi)
        seen = s.seen.get(dev.address)
        if seen is None:
            return
        verdict = self.verdict(s, dev)
        news = verdict != seen.get("verdict") or dev.name != seen.get("name")
        rssi_only = False
        if s.mode == "audio_scan":
            if changed.keys() & {"Name", "Alias", "Icon", "UUIDs", "Class", "Paired"}:
                news = True
            if verdict == "audio_candidate" and seen.get("reported_rssi") != seen["rssi"]:
                seen["reported_rssi"] = seen["rssi"]
                if not news:
                    rssi_only = True
                news = True
        if news:
            seen.update(verdict=verdict, name=dev.name, icon=dev.icon, cls=dev.cls)
            self.emit("found", quiet=rssi_only, kind=dev.kind, session=s.id, address=dev.address,
                      name=dev.name, icon=dev.icon, **{"class": dev.cls}, rssi=seen["rssi"],
                      paired=dev.paired, verdict=verdict)
        if verdict != "candidate" or s.mode != "pair":
            return
        if s.multi:
            # Every reading counts: a pad that failed is tried again when
            # it's heard after its wait.
            if dev.address not in s.queued and self.may_try(s, dev.address):
                s.queued.add(dev.address)
                s.candidates.put_nowait(dev.address)
                s.liven()  # someone's pairing; maybe more than one pad
        elif news:
            s.candidates.put_nowait(dev.address)

    async def discover(self, s, on, quiet=False):
        if on == s.discovering:
            return
        # Flip the flag before the call. Results can arrive before
        # StartDiscovery's reply. And if the call fails, times out or is
        # canceled, BlueZ may have started discovery anyway, so the session's
        # cleanup must still send StopDiscovery; discovery is tied to our bus
        # connection and would otherwise run until the service exits.
        # Devices already reporting RSSI from someone else's discovery are
        # judged when their next reading arrives.
        s.discovering = on
        if on:
            first = s.discoveries == 0
            s.discoveries += 1
            try:
                await self.backend.start_discovery(s.transport, first)
            except BtError:
                # An error reply means BlueZ didn't start it. A multi session
                # tries again, and shouldn't send StopDiscovery each time.
                if s.multi:
                    s.discovering = False
                raise
        else:
            await self.backend.stop_discovery()
        self.emit("discovering", quiet=quiet, session=s.id, on=on,
                  **({"transport": s.transport} if on else {}))

    async def next_candidate(self, s):
        while True:
            remaining = s.deadline - time.monotonic()
            if remaining <= 0:
                raise SessionFailed("timeout", detail=f"no gamepad found in {s.window:g} s")
            try:
                address = await asyncio.wait_for(s.candidates.get(), remaining)
            except asyncio.TimeoutError:
                continue
            dev = self.backend.devices.get(address)
            if dev and address in s.seen and self.verdict(s, dev) == "candidate":
                return dev

    async def take(self, s, until=None):
        """A multi session's next candidate, still one when it's taken, or
        None (woken for something else, or it's no longer one), or REST
        once the monotonic time until has come with nothing queued."""
        if until is not None and s.candidates.empty():
            left = until - time.monotonic()
            if left <= 0:
                return REST
            try:
                address = await asyncio.wait_for(s.candidates.get(), left)
            except asyncio.TimeoutError:
                return REST
        else:
            address = await s.candidates.get()
        if address is None:
            return None
        s.queued.discard(address)
        dev = self.backend.devices.get(address)
        seen = s.seen.get(address)
        if not dev or not seen or self.verdict(s, dev) != "candidate" or not self.may_try(s, address):
            return None
        if time.monotonic() - seen["at"] > MULTI_STALE_S:
            # Queued while another pad took its time: it may have left
            # pairing mode since. Its next reading queues it again.
            return None
        return dev

    # ── selected audio output ──
    def audio_disconnected(self, dev):
        self.audio_loss = None
        if (not self.stopping and self.last_audio == dev.address and not dev.connected
                and self.backend.devices.get(dev.address) is dev and self.backend.ready):
            self.remember_audio(None)

    def remember_audio(self, address):
        """Persist just the last active trusted output for the next boot."""
        if self.audio_loss:
            self.audio_loss.cancel()
            self.audio_loss = None
        if self.args.read_only or not self.audio_enabled or address == self.last_audio:
            return
        try:
            if address is None:
                self.audio_path.unlink(missing_ok=True)
            else:
                tmp = tempfile.NamedTemporaryFile("w", dir=self.audio_path.parent, delete=False)
                try:
                    with tmp:
                        json.dump({"address": address}, tmp)
                    os.replace(tmp.name, self.audio_path)
                except OSError:
                    Path(tmp.name).unlink(missing_ok=True)
                    raise
            self.last_audio = address
            self.boot_checked = True
        except OSError as e:
            self.log("audio_state_failed", detail=str(e))

    def reconnect_audio(self):
        if self.boot_checked or self.args.read_only or not self.audio_enabled:
            return
        if self.last_audio is None:
            for dev in self.backend.devices.values():
                if dev.kind == "audio" and dev.connected and dev.paired and dev.trusted:
                    self.boot_checked = True
                    self.remember_audio(dev.address)
                    return
            try:
                saved = json.loads(self.audio_path.read_text())
                if isinstance(saved, dict) and isinstance(saved.get("address"), str):
                    addr = saved["address"].strip().upper()
                    if addr:
                        self.last_audio = addr
            except (OSError, ValueError):
                pass
        if not self.last_audio or self.session or time.monotonic() > self.boot_deadline:
            self.boot_checked = True
            return
        dev = self.backend.devices.get(self.last_audio)
        if dev and dev.kind == "audio" and dev.paired and dev.trusted:
            self.boot_checked = True
            if not dev.connected:
                self.boot_connect = asyncio.create_task(self.try_audio_once(dev.address))

    async def try_audio_once(self, address):
        try:
            await asyncio.wait_for(self.connect_once(address, audio=True), 8)
        except asyncio.CancelledError:
            # Cancel the BlueZ operation too. Dropping a D-Bus call doesn't
            # stop the controller paging a sleeping headset.
            if not self.stopping and self.backend.ready and address not in self.announced:
                await self.abort_connect(address)
        except (BtError, asyncio.TimeoutError) as e:
            self.log("boot_audio_failed", error=getattr(e, "name", "timeout"))
            if isinstance(e, asyncio.TimeoutError):
                await self.abort_connect(address)
            if self.last_audio == address and self.backend.ready:
                self.remember_audio(None)
        finally:
            self.boot_connect = None

    async def cancel_boot_connect(self):
        task = self.boot_connect
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if self.boot_connect is task:  # canceled before it started
                self.boot_connect = None

    async def abort_connect(self, address):
        try:
            await asyncio.wait_for(self.backend.disconnect(address), 2)
        except (BtError, asyncio.TimeoutError):
            pass

    async def select_audio(self, dev):
        # With two A2DP sinks, PipeWire would keep the old default. Only
        # release it once the new output has connected successfully.
        for other in list(self.backend.devices.values()):
            if other is not dev and other.kind == "audio" and other.connected:
                try:
                    await self.backend.disconnect(other.address)
                except BtError as e:
                    if e.short != "NotConnected":
                        raise

    async def audio_flow(self, s):
        address = s.target
        dev = self.backend.devices.get(address)
        if not dev or dev.kind != "audio":
            raise SessionFailed("not_audio", address)
        if s.mode == "pair_device":
            s.state = "pairing"
            self.emit("pairing", session=s.id, kind="audio", address=address, name=dev.name)
            try:
                await self.bond(address)
            except BtError as e:
                if e.short != "AlreadyExists" or dev.connected:
                    raise SessionFailed("pair_failed", address, e.name, e.text)
                await self.remove(dev, "repair")
                # Some adapters drop Device1 entirely. Only the picker may
                # restart discovery; let it find the device again in that case.
                dev = await self.wait_device(address, 1.0)
                if not dev or dev.kind != "audio":
                    raise SessionFailed("pair_failed", address, e.name, "select the device again")
                try:
                    await self.bond(address)
                except BtError as retry:
                    raise SessionFailed("pair_failed", address, retry.name, retry.text)
            bonded = await self.wait_bonded(address)
            if bonded is False:
                try:
                    await self.remove(dev, None)
                except (BtError, asyncio.TimeoutError) as e:
                    self.log("remove_failed", address=address, detail=repr(e))
                raise SessionFailed("not_bonded", address, detail="BlueZ kept no bond")
        else:
            s.state = "connecting"
        if not dev.trusted:
            await self.backend.set_trusted(address, True)
        if s.mode == "pair_device":
            self.emit("paired", session=s.id, kind="audio", address=address, name=dev.name, bonded=bonded)
        s.state = "connecting"
        try:
            await asyncio.wait_for(self.connect(address, audio=True), 20)
        except asyncio.TimeoutError:
            raise SessionFailed("connect_failed", address, "timeout", "no answer to Connect")
        if self.backend.devices.get(address) is not dev or not dev.connected:
            raise SessionFailed("connect_failed", address, detail="the device went away")
        await self.select_audio(dev)
        if not dev.connected:
            raise SessionFailed("connect_failed", address, detail="the device went away")
        s.state = "connected"
        return "connected"

    # ── pairing ──
    async def run_session(self, s):
        result = "error"
        try:
            if s.early_cancel:
                raise asyncio.CancelledError(s.early_cancel)
            if s.mode in AUDIO_TARGETS:
                result = await self.audio_flow(s)
            elif s.mode == "scan":
                s.state = "discovering"
                await self.discover(s, True)
                await asyncio.sleep(max(0.0, s.deadline - time.monotonic()))
                result = "scanned"
            elif s.multi:
                await self.multi_flow(s)  # runs until canceled
            else:
                result = await self.pair_flow(s)
        except SessionFailed as e:
            result = e.reason
            self.emit("failed", session=s.id, reason=e.reason, address=e.address, error=e.error,
                      detail=e.detail)
        except asyncio.CancelledError as e:
            result = (e.args[0] if e.args else None) or "canceled"
            # A multi session ending is no failure, but a pad it was
            # pairing then is.
            if not s.multi or s.target:
                self.emit("failed", session=s.id, reason=result, address=s.target)
        except BtError as e:
            self.emit("failed", session=s.id, reason="error", address=s.target, error=e.name, detail=e.text)
        except Exception as e:  # noqa: BLE001 -- the session fails, the service lives
            self.log("error", where="session", detail=repr(e))
            self.emit("failed", session=s.id, reason="error", address=s.target, detail=repr(e))
        finally:
            s.state = "stopping"  # no more cancels, see Session.cancel
            if s.discovering and self.backend.ready:
                try:
                    await self.discover(s, False)
                except (BtError, asyncio.TimeoutError):
                    pass
            s.discovering = False
            dev = self.backend.devices.get(s.target) if s.target else None
            if dev and s.mode in AUDIO_TARGETS and result != "connected":
                # Pair can leave the ACL link up even when no audio profile
                # connected. Don't report that as successful playback.
                if dev.address not in self.announced:
                    await self.abort_connect(dev.address)
            s.state = "done"
            s.result = result
            if self.session is s:
                self.session = None
            if dev and (s.mode not in AUDIO_TARGETS or result == "connected"):
                self.check_connected(dev)  # held back until the profile connected
            found = [{"address": a, "name": v.get("name"), "icon": v.get("icon"), "class": v.get("cls"),
                      "rssi": v.get("rssi"), "rssi_max": v.get("rssi_max"), "verdict": v.get("verdict")}
                     for a, v in sorted(s.seen.items(), key=lambda kv: -kv[1]["rssi_max"])]
            done = {"session": s.id, "mode": s.mode, "result": result,
                    "address": s.target if result in ("paired", "connected") else None, "found": found}
            if s.multi:
                done.update(multi=True, paired=list(s.paired))
            self.emit("session_done", **done)

    async def bond(self, address):
        """Pair, and take it back if we give up on it."""
        try:
            await self.backend.pair(address)
        except asyncio.CancelledError:
            try:
                await asyncio.wait_for(self.backend.cancel_pairing(address), 2)
            except (BtError, asyncio.TimeoutError):
                pass
            raise
        except asyncio.TimeoutError:
            try:
                await asyncio.wait_for(self.backend.cancel_pairing(address), 2)
            except (BtError, asyncio.TimeoutError):
                pass
            raise SessionFailed("pair_failed", address, "timeout",
                                f"no answer to Pair in {self.args.pair_call_timeout:g} s")

    async def pair_flow(self, s):
        while True:
            s.state, s.target = "discovering", None
            await self.discover(s, True)
            dev = await self.next_candidate(s)
            if await self.pair_pad(s, dev) == "paired":
                return "paired"

    async def multi_flow(self, s):
        """The pairing screen's session: discovery in bursts, and each
        candidate paired in turn, until it's canceled. Nothing that goes
        wrong with one pad, or with discovery, ends it."""
        failing = False  # StartDiscovery failed last time
        bursts = 0
        while True:
            s.target = None
            if not self.backend.ready:
                s.state = "no_adapter"
                await self.take(s)  # adapter_changed wakes it
                continue
            s.state = "discovering"
            if s.discovering:
                pass  # woken mid-burst
            elif (h := self.held()) is not None:
                await self.hush(s, h)
                continue
            else:
                try:
                    await self.discover(s, True, quiet=bursts > 0)
                except Exception as e:  # noqa: BLE001 -- an error reply, a timeout, the adapter gone mid-call
                    await self.discovery_failed(s, e, failing)
                    failing = True
                    continue
                failing = False
                bursts += 1
                on, off = s.pace
                s.burst_end = None if s.nonstop else time.monotonic() + on
                if self.held():
                    s.burst_end = time.monotonic()  # a pad connected as it started: over at once
                if s.fast != s.fast_bursts and not s.nonstop:
                    s.fast_bursts = s.fast
                    self.log("bursts", session=s.id, on=on, every=on + off)
            dev = await self.take(s, s.burst_end)
            if dev not in (REST, None) and self.held():
                # Heard just as another pad connected: paired once the
                # hold's over, in the next burst.
                s.queued.add(dev.address)
                s.candidates.put_nowait(dev.address)
                dev = REST
            if dev is REST:
                await self.rest(s)
                continue
            if dev is None:
                continue
            address = dev.address
            try:
                if await self.pair_pad(s, dev) == "paired":
                    s.paired.append(address)
            except SessionFailed as e:
                self.pad_failed(s, address, e.reason, e.error, e.detail)
            except (BtError, asyncio.TimeoutError) as e:
                self.pad_failed(s, address, "error", getattr(e, "name", "timeout"), getattr(e, "text", ""))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 -- one pad's bug mustn't close the screen's session
                self.log("error", where="multi", address=address, detail=repr(e))
                self.pad_failed(s, address, "error", None, repr(e))
            # The next burst starts now, for the player's next pad.
            s.state, s.target = "discovering", None
            dev = self.backend.devices.get(address)
            if dev:
                self.check_connected(dev)  # its "connected", held back while it paired

    async def rest(self, s):
        """Between bursts: discovery off, the Wi-Fi's turn, for burst_off
        seconds while someone's likely pairing and idle_off otherwise. A
        pad connecting meanwhile shortens it to burst_off; the hold its
        connection brings is waited out after (hush). Nothing's found while
        it lasts."""
        s.rest_cut = False
        s.state = "resting"
        try:
            await self.discover(s, False, quiet=True)
        except (BtError, asyncio.TimeoutError) as e:
            self.log("stop_discovery", session=s.id, error=getattr(e, "name", "timeout"))
        began = time.monotonic()
        while True:
            s.wake.clear()
            if s.rest_cut:
                s.rest_cut = False
                return
            left = began + s.pace[1] - time.monotonic()
            if left <= 0:
                return
            try:
                await asyncio.wait_for(s.wake.wait(), left)
            except asyncio.TimeoutError:
                return

    async def hush(self, s, h):
        """A burst is due, but a gamepad's connection holds discovery
        (hold): none until the hold's over. Logged once each time."""
        s.state = "settling"
        until, reason, address = h
        self.log("bursts_held", session=s.id, reason=reason, address=address,
                 for_s=round(until - time.monotonic(), 1))
        while (h := self.held()) is not None:
            s.wake.clear()  # a newer hold may end sooner (set_up after connected)
            try:
                await asyncio.wait_for(s.wake.wait(), max(0.0, h[0] - time.monotonic()))
            except asyncio.TimeoutError:
                pass

    async def discovery_failed(self, s, e, failing):
        """StartDiscovery failed (an error reply, a timeout, the adapter
        gone mid-call): said once, not every few seconds, and tried again
        in a moment."""
        name = getattr(e, "name", "timeout" if isinstance(e, asyncio.TimeoutError) else repr(e))
        text = getattr(e, "text", "")
        self.log("discovery_failed", session=s.id, error=name, detail=text)
        if not failing:
            self.emit("failed", session=s.id, reason="discovery_failed", address=None,
                      error=name, detail=text)
        if s.discovering:  # a timeout: it may have started anyway
            try:
                await self.discover(s, False)
            except (BtError, asyncio.TimeoutError):
                s.discovering = False
        await asyncio.sleep(DISCOVERY_RETRY_S)

    def pad_failed(self, s, address, reason, error, detail):
        s.tries[address] = s.tries.get(address, 0) + 1
        s.retry_at[address] = time.monotonic() + self.args.retry_after
        self.emit("failed", session=s.id, reason=reason, address=address, error=error, detail=detail)

    async def pair_pad(self, s, dev):
        """Pair, trust and connect one candidate. Returns "paired", or
        "again" when it held an old bond, now dropped, and discovery has to
        find it afresh. Raises SessionFailed."""
        address = dev.address
        s.state, s.target = "pairing", address
        # Inquiry and paging share the radio; Batocera pauses discovery
        # while it connects, and so do we.
        await self.discover(s, False)
        self.emit("pairing", session=s.id, address=address, name=dev.name, rssi=s.seen[address]["rssi"])
        if s.multi and dev.paired:
            # The Pi has a pairing for it, and it answers inquiry: unless
            # it's just waking up, it's in pairing mode and its key is
            # gone. Paired fresh, the stale pairing removed first, not
            # tried as it is.
            if await self.reconnects(dev):
                self.log("reconnected", session=s.id, address=address)
                return "again"
            return await self.drop_stale(s, dev)
        try:
            await self.bond(address)
        except BtError as e:
            if e.short != "AlreadyExists":
                raise SessionFailed("pair_failed", address, e.name, e.text)
            if s.multi and dev.connected:
                # It reconnected with the bond it has: a pad already
                # paired, not one to pair again.
                self.log("reconnected", session=s.id, address=address)
                return "again"
            if s.multi:
                return await self.drop_stale(s, dev)
            if address in s.repaired:
                raise SessionFailed("already_exists", address, e.name,
                                    "still bonded after removing the old bond")
            # The Pi still holds a bond for this pad: it was reset, or
            # paired to another host since. Drop the old bond, then pair
            # it when discovery finds it again.
            s.repaired.add(address)
            await self.remove(dev, "repair")
            s.seen.pop(address, None)
            return "again"
        bonded = await self.wait_bonded(address)
        if bonded is False:
            # Paired but not bonded: it works until it disconnects, then
            # can't come back. Don't leave that half-state behind, but
            # report not_bonded even if the cleanup fails.
            try:
                await self.remove(dev, None)
            except (BtError, asyncio.TimeoutError) as e:
                self.log("remove_failed", address=address, detail=repr(e))
            raise SessionFailed("not_bonded", address, None,
                                "Pair succeeded but BlueZ kept no bond; is the agent registered "
                                "and Pairable on?")
        # Trusted before Connect, so the pad's own connection doesn't wait
        # on an AuthorizeService round trip.
        await self.backend.set_trusted(address, True)
        self.emit("paired", session=s.id, address=address, name=dev.name, bonded=bonded)
        s.state = "connecting"
        # Connect at once. BlueZ answers a Pair after its service discovery
        # and connects no profile: the link Pair leaves up (Connected) isn't
        # the pad's HID, which only this Connect, or the pad, opens. One the
        # pad is opening already is waited for, and one that's up is
        # AlreadyConnected, which connect() takes as done.
        await self.connect(address)
        s.state = "connected"
        return "paired"

    async def reconnects(self, dev):
        """A paired pad heard by inquiry: does it connect by itself within
        --repair-grace, and stay connected STAYS_S? A pad waking up pages
        the Pi with its bond; one in pairing mode with its key gone
        doesn't, or drops at once."""
        address = dev.address
        deadline = time.monotonic() + self.args.repair_grace
        since = None
        while True:
            d = self.backend.devices.get(address)
            if d is None:
                return False
            now = time.monotonic()
            since = (since or now) if d.connected else None
            if since is not None and now - since >= min(STAYS_S, self.args.repair_grace):
                return True
            if now >= deadline and since is None:
                return False
            if now >= deadline + STAYS_S:
                return since is not None
            await asyncio.sleep(0.05)

    async def drop_stale(self, s, dev):
        """A pairing the pad no longer has: removed, and the pad's tries in
        this session start over, so a pad that needs a fresh pairing isn't
        locked out by failures that came of the stale one. Discovery finds
        it afresh. At most MULTI_FRESH times a session, so a pad that keeps
        coming back paired (a removal that doesn't take) ends up failed."""
        address = dev.address
        n = s.fresh.get(address, 0)
        if n >= MULTI_FRESH:
            raise SessionFailed("already_exists", address, "org.bluez.Error.AlreadyExists",
                                f"its old pairing came back {n} times")
        s.fresh[address] = n + 1
        self.log("stale_pairing", session=s.id, address=address, name=dev.name, fresh=n + 1,
                 tries_before=s.tries.get(address, 0))
        await self.remove(dev, "repair")
        s.seen.pop(address, None)
        s.tries.pop(address, None)
        s.retry_at.pop(address, None)
        return "again"

    async def wait_bonded(self, address):
        bonded = await self.backend.get_bonded(address)
        if bonded is None:
            self.log("bonded_unknown", address=address, detail="this BlueZ has no Bonded property")
            return None
        deadline = time.monotonic() + self.args.bonded_wait
        while not bonded and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
            dev = self.backend.devices.get(address)
            bonded = bool(dev and dev.bonded)
        return bonded

    async def connect_once(self, address, audio):
        try:
            await self.backend.connect(address)
        except BtError as e:
            if e.short == "AlreadyConnected":
                return
            dev = self.backend.devices.get(address)
            # A radio failure such as a page timeout takes the regular retry
            # path. Only try the specific profile for a service error.
            profile_error = (e.short in ("NotAvailable", "NotSupported", "NotReady") or
                             (e.short == "Failed" and "profile" in e.text.lower()))
            if not (audio and dev and dev.a2dp_sink and profile_error):
                raise
            try:
                await self.backend.connect_audio_profile(address)
            except BtError as profile_err:
                if profile_err.short != "AlreadyConnected":
                    raise

    async def connect(self, address, audio=False):
        last = None
        for attempt in range(1, self.args.connect_attempts + 1):
            if address not in self.backend.devices:
                raise SessionFailed("connect_failed", address, None, "the device went away")
            try:
                await self.connect_once(address, audio)
                return
            except BtError as e:
                if e.short == "AlreadyConnected":
                    return
                last = e
            except asyncio.TimeoutError:
                last = BtError("timeout", "no answer to Connect")
            self.log("connect_retry", address=address, attempt=attempt, error=last.name, detail=last.text)
            if attempt < self.args.connect_attempts:
                await asyncio.sleep(self.args.connect_delay)
        raise SessionFailed("connect_failed", address, last.name,
                            last.text or "Connect kept failing")

    async def remove(self, dev, reason):
        address = dev.address
        was_paired = dev.paired
        self.removing[address] = self.removing.get(address, 0) + 1
        try:
            await self.backend.remove(address)
        finally:
            self.removing[address] -= 1
            if not self.removing[address]:
                del self.removing[address]
            self.removed_at[address] = time.monotonic()
        if reason and (was_paired or reason == "forget"):
            self.emit("forgotten", kind=dev.kind, address=address, name=dev.name, reason=reason)

    # ── prompts ──
    async def agent_request(self, kind, address, **fields):
        """BlueZ is asking the agent something. Returns True to accept."""
        self.log("agent_request", request=kind, address=address, **fields)
        if self.args.read_only:
            return False
        s = self.session
        if s and s.target == address and s.state in ("pairing", "connecting"):
            # Our own pairing: BlueZ asks while it bonds, or when the pad
            # opens its HID channels before Trusted is set.
            if s.mode in AUDIO_TARGETS and (s.canceling or kind in ("pin_code", "passkey")):
                return False
            self.log("agent_auto_accept", request=kind, address=address, mode=s.mode)
            return True
        if kind in ("pin_code", "passkey"):
            return False  # nobody on the sofa can type one
        if not self.clients:
            self.log("agent_reject", request=kind, address=address, detail="no client to ask")
            return False
        # BlueZ can ask about a device before its InterfacesAdded reaches
        # us (a DualShock 4 just plugged in): give it a moment, for the name.
        dev = await self.wait_device(address, 1.0)
        if dev and dev.kind == "audio":
            # Incoming audio pairing must never bypass explicit selection.
            return False
        self.prompt_seq += 1
        p = Prompt(self.prompt_seq, kind, address, self.args.prompt_timeout)
        self.prompts[p.id] = p
        p.event = dict(id=p.id, request=kind, address=address, name=dev.name if dev else address,
                       icon=dev.icon if dev else None, timeout=p.timeout, **fields)
        self.emit("prompt", **p.event)
        try:
            accepted = await asyncio.wait_for(asyncio.shield(p.future), p.timeout)
            result = {True: "accepted", False: "rejected", None: "canceled"}[accepted]
        except asyncio.TimeoutError:
            accepted, result = False, "timeout"
        finally:
            self.prompts.pop(p.id, None)
        self.emit("prompt_closed", id=p.id, result=result)
        if accepted and kind == "authorize_service":
            # BlueZ never trusts a DualShock 4 paired by cable; without this
            # every later connection would ask again.
            self.spawn(self.trust(address), "trust")
        return bool(accepted)

    async def wait_device(self, address, timeout):
        deadline = time.monotonic() + timeout
        while (dev := self.backend.devices.get(address)) is None and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        return dev

    async def trust(self, address):
        await asyncio.sleep(0)  # let the agent's reply go out first
        # Look the device up again: it may not have been on the bus yet when
        # BlueZ asked.
        dev = await self.wait_device(address, 5.0)
        if dev is None:
            self.log("trust_failed", address=address, detail="the device never appeared")
            return
        if dev.trusted:
            return
        try:
            await self.backend.set_trusted(address, True)
            self.log("trusted", address=address)
        except (BtError, KeyError, asyncio.TimeoutError) as e:
            self.log("trust_failed", address=address, detail=repr(e))

    def agent_cancel(self):
        for p in list(self.prompts.values()):
            if not p.future.done():
                p.future.set_result(None)

    # ── commands ──
    async def start_session(self, mode, msg, client=None):
        multi = msg.get("multi", False) if mode == "pair" else mode == "audio_scan"
        if not isinstance(multi, bool):
            return {"ok": False, "error": "multi must be true or false"}
        if self.stopping:
            # The launcher asks again when its session ends, and ours just
            # did: started now, a session would only die with the process.
            return {"ok": False, "error": "couchmix-bt is stopping"}
        await self.cancel_boot_connect()
        s = self.session
        if s and s.mode == "audio_scan" and (mode == "pair" or mode in AUDIO_TARGETS):
            s.cancel()
        if s and s.task and (s.canceling or s.state in ("stopping", "done")):
            # One on its way out, as when the pairing screen closes and opens
            # again at once: wait for its session_done rather than refuse.
            await asyncio.wait([s.task], timeout=10)
            s = self.session
        if s:
            if mode in AUDIO_TARGETS:
                return {"ok": False, "error": "busy"}
            if multi and s.multi and mode == s.mode:
                # The launcher asking again (it reconnected, say): it's
                # theirs now, and ends when they hang up.
                s.owner = client
                self.log("session_joined", session=s.id)
                return {"ok": True, "session": s.describe(), "joined": True}
            return {"ok": False, "error": f"a {s.mode} session is running", "session": s.describe()}
        if not self.backend.ready and not multi:
            return {"ok": False, "error": "no bluetooth adapter"}  # a multi session waits for one
        transport = msg.get("transport", "bredr" if mode == "audio_scan" else self.args.transport)
        if mode == "audio_scan" and transport not in ("bredr", "auto"):
            return {"ok": False, "error": "audio transport must be bredr or auto"}
        if transport not in TRANSPORTS:
            return {"ok": False, "error": f"transport must be one of {', '.join(TRANSPORTS)}"}
        if mode in AUDIO_TARGETS:
            window = rssi_min = None
        elif mode == "scan":
            raw_window = msg.get("seconds", self.args.scan_seconds)
            if (isinstance(raw_window, bool) or not isinstance(raw_window, (int, float))
                    or not math.isfinite(raw_window) or raw_window <= 0):
                return {"ok": False, "error": "seconds must be a finite number above 0"}
            window = float(raw_window)
            rssi_min = None
        else:
            if multi:
                window = None
            else:
                raw_window = msg.get("timeout", self.args.pair_window)
                if (isinstance(raw_window, bool) or not isinstance(raw_window, (int, float))
                        or not math.isfinite(raw_window) or raw_window <= 0):
                    return {"ok": False, "error": "timeout must be a finite number above 0"}
                window = float(raw_window)
            rssi_min = msg.get("rssi_min", self.args.multi_rssi_min if multi else self.args.rssi_min)
            # Checked here: a bad value would fail in the signal handler on
            # every reading, and the session would just never find anything.
            if rssi_min is not None and (isinstance(rssi_min, bool) or not isinstance(rssi_min, (int, float))
                                         or not math.isfinite(rssi_min)):
                return {"ok": False, "error": "rssi_min must be a number or null"}
        burst_keys = ("burst_on", "burst_off", "idle_on", "idle_off", "fast_for")
        burst = tuple((msg.get(k, getattr(self.args, k)) if multi else getattr(self.args, k))
                      for k in burst_keys)
        if (any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 for v in burst)
                or not burst[0] or not burst[2]):
            return {"ok": False, "error": "burst_on and idle_on must be numbers above 0; burst_off, "
                                          "idle_off and fast_for 0 or more"}
        if self.stopping:
            return {"ok": False, "error": "couchmix-bt is stopping"}
        self.session_seq += 1
        s = Session(self.session_seq, mode, transport, rssi_min, window, multi, client if multi else None,
                    tuple(float(v) for v in burst))
        if mode in AUDIO_TARGETS:
            s.target = msg["address"].upper()
        self.session = s
        s.task = asyncio.ensure_future(self.run_session(s))
        return {"ok": True, "session": s.describe(), **({"address": s.target} if s.target else {})}

    async def handle(self, msg, client=None):
        cmd = msg.get("cmd")
        if cmd == "sync_log":
            # Not logged: the tests ask in loops. The wait is the log's
            # thread's, off the event loop.
            await asyncio.get_running_loop().run_in_executor(None, self.events.flush)
            return {"ok": True}
        self.log("cmd", msg=msg)
        if cmd == "status":
            h = self.held()
            return {"ok": True, "backend": self.backend.name, "read_only": self.args.read_only,
                    **self.backend.info,
                    "hold": h and {"reason": h[1], "address": h[2], "left": round(h[0] - time.monotonic(), 1)},
                    "link_timeouts": dict(self.link_timeouts),
                    "session": self.session.describe() if self.session else None,
                    "prompts": [{"id": p.id, "request": p.kind, "address": p.address}
                                for p in self.prompts.values()]}
        if cmd == "list":
            saved = sorted((d for d in self.backend.devices.values() if d.paired or d.trusted),
                           key=lambda d: (d.name or "", d.address))
            return {"ok": True, "pads": [d.summary() for d in saved if d.kind == "gamepad"],
                    "audio": [d.summary() for d in saved if d.kind == "audio"]}
        if cmd == "audio_scan_stop":
            if not self.session or self.session.mode != "audio_scan":
                return {"ok": False, "error": "no audio scan"}
            self.session.cancel()
            return {"ok": True}
        if cmd in ("audio_scan_start", "pair_device", "connect", "disconnect"):
            if self.args.read_only:
                return {"ok": False, "error": "read-only"}
            if not self.audio_enabled:
                return {"ok": False, "error": "Bluetooth audio disabled"}
            if cmd == "audio_scan_start":
                return await self.start_session("audio_scan", msg, client)
            address = str(msg.get("address", "")).upper()
            dev = self.backend.devices.get(address)
            if not dev or dev.kind != "audio":
                return {"ok": False, "error": "no such audio device"}
            if cmd == "connect" and not dev.paired:
                return {"ok": False, "error": "device is not paired"}
            if cmd != "disconnect":
                if self.session and self.session.mode in AUDIO_TARGETS:
                    return {"ok": False, "error": "busy"}
                if dev.connected and dev.paired:
                    await self.cancel_boot_connect()
                    if self.session and self.session.mode == "audio_scan":
                        self.session.cancel()
                    try:
                        if not dev.trusted:
                            await self.backend.set_trusted(address, True)
                        await self.select_audio(dev)
                    except BtError as e:
                        return {"ok": False, "error": e.name, "detail": e.text}
                    self.remember_audio(address)
                    return {"ok": True, "address": address, "connected": True}
                return await self.start_session(cmd, msg, client)
            if self.session and self.session.target == address:
                return {"ok": False, "error": "busy"}
            if address == self.last_audio:
                await self.cancel_boot_connect()
                self.remember_audio(None)
            try:
                await self.backend.disconnect(address)
            except BtError as e:
                if e.short != "NotConnected":
                    return {"ok": False, "error": e.name, "detail": e.text}
            return {"ok": True}
        if cmd == "disconnect_pad":
            if self.args.read_only:
                return {"ok": False, "error": "read-only"}
            address = str(msg.get("address", "")).upper()
            dev = self.backend.devices.get(address)
            if not dev or dev.kind != "gamepad":
                return {"ok": False, "error": "no such gamepad"}
            if self.session and self.session.target == address:
                return {"ok": False, "error": "busy"}
            self.expect_back.discard(address)
            self.input_watch.pop(address, None)
            if not dev.connected:
                return {"ok": True, "address": address, "disconnected": False}
            try:
                await self.backend.disconnect(address)
            except BtError as e:
                if e.short == "NotConnected":
                    return {"ok": True, "address": address, "disconnected": False}
                return {"ok": False, "error": e.name, "detail": e.text}
            except asyncio.TimeoutError:
                return {"ok": False, "error": "timeout", "detail": "no answer to Disconnect"}
            return {"ok": True, "address": address, "disconnected": True}
        if cmd == "disconnect_pads":
            if self.args.read_only:
                return {"ok": False, "error": "read-only"}
            targets = [d for d in sorted(self.backend.devices.values(), key=lambda d: d.address)
                       if d.kind == "gamepad" and d.connected
                       and not (self.session and self.session.target == d.address)]
            disconnected, errors = [], {}
            for dev in targets:
                address = dev.address
                self.expect_back.discard(address)
                self.input_watch.pop(address, None)
                try:
                    await self.backend.disconnect(address)
                    disconnected.append(address)
                except BtError as e:
                    if e.short != "NotConnected":
                        errors[address] = e.name
                        self.log("disconnect_pad_failed", address=address, error=e.name, detail=e.text)
                except asyncio.TimeoutError:
                    errors[address] = "timeout"
                    self.log("disconnect_pad_failed", address=address, error="timeout")
            return {"ok": True, "disconnected": disconnected, **({"errors": errors} if errors else {})}
        if cmd == "pair_start":
            if self.args.read_only:
                return {"ok": False, "error": "read-only: use scan"}
            return await self.start_session("pair", msg, client)
        if cmd == "scan":
            return await self.start_session("scan", msg, client)
        if cmd == "pair_cancel":
            if not self.session:
                return {"ok": False, "error": "no session"}
            self.session.cancel()
            return {"ok": True}
        if cmd == "pair_liven":
            s = self.session
            if not s or not s.multi or s.canceling or s.state in ("stopping", "done"):
                return {"ok": False, "error": "no multi session"}
            cleared = sorted(set(s.tries) | set(s.fresh))
            s.tries.clear()
            s.retry_at.clear()
            s.fresh.clear()
            s.liven(immediate=True)
            if s.discovering and s.burst_end is not None and not self.held():
                s.burst_end = max(s.burst_end, time.monotonic() + s.burst_on)
            self.log("pair_liven", session=s.id, cleared=cleared)
            return {"ok": True, "session": s.describe()}
        if cmd == "forget":
            if self.args.read_only:
                return {"ok": False, "error": "read-only"}
            address = str(msg.get("address", "")).upper()
            dev = self.backend.devices.get(address)
            if dev is None:
                return {"ok": False, "error": f"no device {address}"}
            s = self.session
            if s and s.target == address and not s.multi:
                s.cancel()  # a multi session's pad just fails, and the session goes on
                if s.mode in AUDIO_TARGETS:
                    await s.task
            if address == self.last_audio:
                await self.cancel_boot_connect()
                self.remember_audio(None)
            if address not in self.backend.devices:
                self.emit("forgotten", kind=dev.kind, address=address, name=dev.name, reason="forget")
                return {"ok": True}
            try:
                await self.remove(dev, "forget")
            except BtError as e:
                return {"ok": False, "error": e.name, "detail": e.text}
            return {"ok": True}
        if cmd == "answer":
            p = self.prompts.get(msg.get("id"))
            if p is None or p.future.done():
                return {"ok": False, "error": "no such prompt"}
            p.future.set_result(bool(msg.get("accept")))
            return {"ok": True}
        if cmd == "fake":
            if not isinstance(self.backend, FakeBackend):
                return {"ok": False, "error": "only the fake backend takes fake commands"}
            return await self.backend.fake(msg)
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    async def on_client(self, reader, writer):
        self.clients.append(writer)
        # A client that connects mid-prompt, like a restarted supervisor,
        # still gets to answer it.
        for p in list(self.prompts.values()):
            if not p.future.done():
                remaining = round(max(0.0, p.deadline - time.monotonic()), 1)
                self.send(writer, (json.dumps({"event": "prompt", **p.event, "timeout": remaining}) + "\n").encode())
        try:
            while True:
                try:
                    line = await reader.readline()
                except (asyncio.LimitOverrunError, ValueError):
                    break
                if not line:
                    break
                try:
                    msg = json.loads(line)
                    if not isinstance(msg, dict):
                        raise ValueError
                except ValueError:
                    self.send(writer, b'{"ok": false, "error": "bad json"}\n')
                    continue
                try:
                    resp = await self.handle(msg, writer)
                except Exception as e:  # noqa: BLE001 -- a bad command mustn't kill the client
                    self.log("error", where="command", cmd=msg.get("cmd"), detail=repr(e))
                    resp = {"ok": False, "error": repr(e)}
                resp["reply_to"] = msg.get("cmd")
                self.send(writer, (json.dumps(resp) + "\n").encode())
        except ConnectionError:
            pass
        finally:
            if writer in self.clients:
                self.clients.remove(writer)
            writer.close()
            s = self.session
            if s and s.multi and s.owner is writer:
                # The pairing screen's launcher is gone (it crashed, or
                # restarted): nobody would close it, and it would scan on
                # through every game. A launcher that comes back with the
                # screen up starts a new one.
                s.cancel("client_gone")

    async def run(self):
        path = self.args.socket
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        old_umask = os.umask(0o177)
        try:
            server = await asyncio.start_unix_server(self.on_client, path=path)
        finally:
            os.umask(old_umask)
        os.chmod(path, 0o600)
        self.log("start", boot_id=os.environ.get("COUCHMIX_BOOT_ID"), pid=os.getpid(), args=vars(self.args))
        try:
            await self.backend.start(self)
            sd_notify("READY=1")
            print(f"couchmix-bt: listening on {path} ({self.backend.name} backend)", flush=True)
            stop = asyncio.get_running_loop().create_future()
            for sig in (signal.SIGTERM, signal.SIGINT):
                asyncio.get_running_loop().add_signal_handler(sig, lambda: stop.done() or stop.set_result(0))
            closed = asyncio.ensure_future(self.backend.wait_closed())
            await asyncio.wait([stop, closed], return_when=asyncio.FIRST_COMPLETED)
            code = 0 if stop.done() else 1
            if closed.done():
                self.log("bus_lost", detail="the system bus connection closed")
            self.stopping = True
            s = self.session
            if self.boot_connect:
                self.boot_connect.cancel()
            if s and s.task:
                s.cancel()
                await asyncio.gather(s.task, return_exceptions=True)
            await self.backend.stop()
        finally:
            server.close()
            for w in list(self.clients):
                w.close()
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
        self.log("stop", code=code)
        return code


def send(path, line, follow):
    """--send: one command, its reply, then events until the session it
    started ends or --follow seconds pass. For poking at it over SSH."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(path)
        s.sendall(line.encode() + b"\n")
        s.settimeout(1.0)
        deadline = time.monotonic() + follow
        buf, replied = b"", False
        while not replied or time.monotonic() < deadline:
            try:
                data = s.recv(65536)
            except socket.timeout:
                continue
            if not data:
                break
            buf += data
            while b"\n" in buf:
                msg, buf = buf.split(b"\n", 1)
                print(msg.decode(), flush=True)
                rec = json.loads(msg)
                replied = replied or "reply_to" in rec
                if rec.get("event") == "session_done":
                    return 0
    return 0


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
    env = os.environ if environ is None else environ
    rt = runtime_dir(env)
    env_adapter = (env.get("COUCHMIX_BT_ADAPTER") or "").strip() or None
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--backend", choices=["bluez", "fake"], default="bluez")
    p.add_argument("--socket", default=os.path.join(rt, "couchmix-bt.sock"))
    p.add_argument("--results", default=os.path.expanduser("~/couchmix/results"))
    p.add_argument("--adapter", default=env_adapter,
                   help="adapter name, e.g. hci0 (default: COUCHMIX_BT_ADAPTER, else the first)")
    p.add_argument("--transport", choices=TRANSPORTS, default="bredr",
                   help="discovery transport; bredr finds classic pads fastest, auto adds LE pads")
    p.add_argument("--rssi-min", type=int, default=-80,
                   help="a single pair_start ignores gamepads weaker than this (dBm)")
    p.add_argument("--pair-window", type=float, default=60.0,
                   help="seconds a single pair_start looks for a pad")
    p.add_argument("--scan-seconds", type=float, default=20.0)
    p.add_argument("--pair-call-timeout", type=float, default=40.0,
                   help="seconds to wait for Pair or Connect to answer")
    p.add_argument("--bonded-wait", type=float, default=2.0,
                   help="seconds to wait for Bonded after Pair returns")
    p.add_argument("--connect-attempts", type=int, default=5)
    p.add_argument("--connect-delay", type=float, default=1.0)
    p.add_argument("--prompt-timeout", type=float, default=30.0,
                   help="seconds before an unanswered prompt is rejected (BlueZ gives up at 60)")
    p.add_argument("--dbus-timeout", type=float, default=10.0)
    p.add_argument("--read-only", action="store_true",
                   help="discovery and agent registration only: never pair, trust, connect, remove "
                        "or change the adapter, and reject every agent request")
    p.add_argument("--multi-rssi-min", type=int, default=-85,
                   help="the pairing screen's session ignores gamepads weaker than this (dBm): a pad "
                        "across the street, not across the room")
    p.add_argument("--repair-grace", type=float, default=REPAIR_GRACE_S,
                   help="seconds a paired pad heard by inquiry has to connect by itself before its pairing "
                        "is taken as stale, removed, and the pad paired fresh")
    p.add_argument("--retry-after", type=float, default=5.0,
                   help="seconds a pad that failed in the pairing screen's session waits before it's "
                        "tried again (three tries at most)")
    p.add_argument("--burst-on", type=float, default=BURST_ON_S,
                   help="the pairing screen's discovery runs in bursts, for the Wi-Fi, which shares "
                        "the radio: this many seconds long while someone's likely pairing")
    p.add_argument("--burst-off", type=float, default=BURST_OFF_S,
                   help="and this many seconds apart")
    p.add_argument("--idle-on", type=float, default=IDLE_ON_S,
                   help="this many seconds long otherwise")
    p.add_argument("--idle-off", type=float, default=IDLE_OFF_S,
                   help="and this many seconds apart (with --burst-off 0 too: discovery nonstop)")
    p.add_argument("--fast-for", type=float, default=FAST_FOR_S,
                   help="someone's likely pairing for this long after the screen opens, a pad "
                        "connects or a new one is found")
    p.add_argument("--settle", type=float, default=None,
                   help="the pairing screen's discovery stays off while a gamepad connects, and this many "
                        f"seconds after it's set up (default {SETTLE_S:g}, {FAKE_SETTLE_S:g} with the fake "
                        "backend; 0: never held)")
    p.add_argument("--input-wait", type=float, default=INPUT_WAIT_S,
                   help="seconds after a gamepad connects to look for its input device; one with none "
                        "is disconnected, so its driver probes it again when it reconnects (0: never)")
    p.add_argument("--input-backoff", type=float, default=INPUT_BACKOFF_S,
                   help="seconds before a pad disconnected for having no input device is disconnected "
                        "for it again, doubling each time")
    p.add_argument("--silent-wait", type=float, default=SILENT_WAIT_S,
                   help="seconds a gamepad with a motion sensor has to send something once its input "
                        "devices appear; one that sends nothing is disconnected like one with no input "
                        "device (0: never)")
    p.add_argument("--link-timeout", type=float, default=LINK_TIMEOUT_S,
                   help="seconds of silence after which a gamepad's link drops (its link supervision "
                        "timeout, set once it connects; the spec's default is 20; 0: left alone; else 1 to 40.9)")
    p.add_argument("--lsto-helper", default=LSTO_HELPER,
                   help="the program that sets it (couchmix_lsto.c, with cap_net_raw)")
    p.add_argument("--sys-input", default=SYS_INPUT, help=argparse.SUPPRESS)
    p.add_argument("--dev-input", default=DEV_INPUT, help=argparse.SUPPRESS)
    p.add_argument("--send", metavar="JSON", help="send one command to a running manager and print "
                   "what comes back, e.g. --send '{\"cmd\": \"scan\"}'")
    p.add_argument("--follow", type=float, default=0.0,
                   help="with --send: keep printing events for this many seconds")
    args = p.parse_args(argv)
    if args.adapter is not None:
        args.adapter = args.adapter.strip() or None
    return args


def main():
    args = parse_args()
    if args.send:
        sys.exit(send(args.socket, args.send, args.follow))
    backend = FakeBackend(args) if args.backend == "fake" else BluezBackend(args)
    mgr = Manager(args, backend)
    try:
        code = asyncio.run(mgr.run())
    finally:
        mgr.events.close()  # what's queued, before its thread goes with the process
    sys.exit(code)


if __name__ == "__main__":
    main()
