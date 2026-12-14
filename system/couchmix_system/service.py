"""couchmix-system: the box itself. A small service like
couchmix-input: it keeps the display in a good mode, the sound on HDMI at
the player's volume, restarts and shuts down the console, joins Wi-Fi
(network.py), and knows its versions and health, so the
launcher only needs a socket.

Events (service -> every client), one JSON object per line, on connect and
whenever something in them changes:
  {"event": "system", "t": T,
   "display": {"outputs": [{"name": "HDMI-A-1", "display": EDID name, "mode": MODE,
                            "scale": 1.0 (2.0 at 4K: display.py), "auto": MODE,
                            "rule": "1080p60|largest|preferred",
                            "override": MODE | null, "preferred": MODE | null,
                            "modes": [MODE, ...]}, ...],
               "trial": {"output", "mode": MODE, "seconds": 15} | null,
               "error": null | why there's no list of outputs,
               "screen": {"off_s": 900, "power": "on" | "off"}},
   "sound": {"volume": 80, "muted": false, "step": 5, "output": sink description | null,
             "error": null | "No TV audio output." | "PipeWire isn't answering."},
   "device": {board, family, arch, form_factor, model, install_method, power, audio, display,
              input, diagnostics, gpus, hardware_warnings},
   "power": null | {"action": "reboot|poweroff|firmware_setup",
                    "state": "quitting|going|failed|dry_run", "detail": ...},
   "network": {"available": bool, "error": str | null,
               "ethernet": null | {"device", "state", "connected"},   (only when plugged in)
               "wifi": null | {"device", "state", "connected", "ssid", "uuid", "signal", "security"},
               "connectivity": "full|limited|portal|none|unknown",
               "networks": [{"ssid", "signal", "security", "secure", "kind", "in_use", "saved"}, ...],
               "saved": [ssid, ...], "scanning": bool, "scanned": bool,
               "job": null | {"n", "kind": "join|forget", "ssid",
                              "state": "starting|connecting|checking|falling_back|forgetting|done",
                              "result": null | "joined|fell_back|fallback_failed|failed|forgotten",
                              "error": null | "wrong_password|timed_out|out_of_range|no_internet|portal|needs_password|
                                               unsupported|no_wifi|failed", "back_to": ssid | null,
                              "following": bool, "slow": bool, "long": bool, "in_range": bool | null,
                              "instead": bool},
               "back": ssid | null},
   "wifi_country": {"state": "unknown|set|unset|finding|pick|setting|failed",
                    "country": "US" | null, "name": "United States" | null,
                    "how": null | "announced|picked|moved", "announced": {"US": {"aps", "best"}},
                    "aps": n | null, "error": null | "no_helper|denied|failed|not_set|..."},
   "setup": {"wanted": bool},
   "time_zone": {"zone": "Europe/London" | null, "region": "Europe", "city": "London",
                 "country": "United Kingdom" | "", "auto": bool, "busy": null | "looking" | "setting",
                 "how": null | "looked_up" | "chosen", "error": null | "lookup_failed" | "bad_answer" |
                 "denied" | "no_timedatectl" | "not_set" | "failed", "gave_up": bool},
   "devmode": {"available", "on", "locked", "busy", "how", "ssh", "keys", "development_keys",
               "keys_revision", "system", "system_how", "extras",
               "error", "user", "host",
               "pair": {"listening": bool, "port": 7979, "error": null | "port_busy" | ...,
                        "pending": null | {"code", "fingerprint", "comment", "name", "peer", "for_s"},
                        "last": null | {"result": "added|declined|expired|write_failed|card",
                                        "fingerprint", "comment", "name", "added", "n"}}},
   "identity": {"id": "21a43c32dcb2" | null, "name": "couchmix.local",
                "addresses": ["192.168.1.20", "fd00::20", ...]},
   "stick_lights": {"enabled": bool, "mode": "solid", "modes": ["solid", ...],
                    "color": "#ff6b2c", "brightness": 50, "writable": bool,
                    "backend": "sysfs-multicolor"}   (only when stick LED hardware is present)}
  MODE: {"id": "1920x1080@60000", "width", "height", "hz", "label"}. The
  first output is the one the launcher shows. failed and dry_run are said
  once; power is null again after them.
  job: a failed join is falling_back, with its error and back_to, until
  the network that was in use is up again (fell_back; instead: up on
  another saved network) however long that takes; fallback_failed only
  if its connection is gone. following: couchmix-system only follows
  NetworkManager (the way back, or a join of a network it's bringing up
  already), and a new join or forget may start. slow past 20 s, long
  past 3 minutes, in_range: its name in the last scan (network.py).
  back: the network a way back is bringing back, while it runs, whichever
  job is the state's (a forget of another network leaves it going, and
  so does a join that fails before it brings anything up), and after a
  restart of this service mid-way back (--way-back).
  wifi_country (wificountry.py): the regulatory country.
  unknown: no iw or no Wi-Fi, nothing to wait for. unset, finding: none
  set, and the access points' beacons are being listened to; pick: none
  announces one, so the setup asks; setting: the root helper is at it;
  failed: it couldn't (error). how: how this service set it, since it
  started (announced, picked, moved: a console that's offline among
  access points announcing another country). announced: what the last
  look heard, per country (access points, the strongest's dBm).
  time_zone (timezone.py): the zone in use (/etc/localtime's) and what the
  picker calls it. auto: never chosen (the image's marker), so it's looked
  up once the console is online; busy: a look or a choice under way; how:
  how it was set, while it's still that zone (kept in
  ~/couchmix/time-zone.json; null on a console nobody set it on, the dev
  Pi); error: the last look's or choice's failure (a look is tried again
  later); gave_up: never chosen, and looked up timezone.LOOKS times
  without an answer: not looked up again, Settings is the way.
  screen: the setting (settings.py) and whether the outputs
  are on, as wlopm last left them or said at start. The launcher runs the
  idle timer, as it sees the presses; this service turns the outputs off
  and on when asked, and on by itself only when a game comes to the front
  (the supervisor says launching or running), so a game never plays to a
  dark TV.
  devmode (devmode.py): developer mode, and pairing: while
  it's on, a listener on TCP 7979 for couchmix-dev pair, and pending is
  the "Allow this computer?" prompt the launcher puts over whatever is up
  (the first-time setup's screens too), with the code the person reads to
  their computer. system: sudo for the console's user (from the card's
  couchmix-system-dev or a locked console);
  last "card": a computer paired from the card (couchmix prepare-card),
  which the launcher says in a toast.
  identity: what this console is known by. id: info.console_id (a hash of
  the machine-id, null before there is one); name: the mDNS host name
  avahi has (announce.py), else <hostname>.local; addresses: the network's
  (network.py), IPv4 first, no link-local or loopback.

The mDNS record (announce.py): _couchmix._tcp on port 7979, always, every
interface, with TXT txtvers=1, id=<id> and state=dev (developer mode on
and the pairing listener up, first-time setup or not), setup (the
first-time setup's marker is there, and no pairing) or off. Kept up to
date as those change (sync_devmode).

Commands (client -> service), answered {"reply_to": cmd, "ok": ...}:
  {"cmd": "status"}                     -> the whole state, as in the "system" event
                                           (display, sound, power, network, wifi_country,
                                           setup, time_zone, devmode)
  {"cmd": "info"}                       -> versions {runner, launcher, console, system,
                                           model, os, kernel, labwc}, uptime_s,
                                           temperature_c, throttled {raw, now, since_boot}, device
  {"cmd": "set_mode", "mode": id | "auto", "output": name}
                                        output defaults to the first; a mode is a
                                        trial, back by itself in 15 s, unless kept
  {"cmd": "keep_mode"}, {"cmd": "revert_mode"}
  {"cmd": "volume", "step": integer}
                                        a change plays a short tick on the HDMI
                                        sink at the new level (-> "ticked"), at
                                        most one every 0.12 s
  {"cmd": "mute"}                       toggle
  {"cmd": "stick_lights", "enabled": bool, "color": "#rrggbb", "brightness": 5-100,
                          "step": integer, "mode": "solid"}
                                        any subset of fields; persists to settings.json
  {"cmd": "set_screen_off", "seconds": 0 | 10-86400}
  {"cmd": "screen_power", "on": true | false}
                                        every enabled output through wlopm
                                        -> power; off is refused while a game
                                        is launching or running
  {"cmd": "power", "action": "reboot" | "poweroff" | "firmware_setup"}
      quits a game in front the way Quit does, so it saves; waits for it to
      exit (up to 10 s, or as long as the supervisor's reply says the quit
      can take, which is longer while a game loads: at most 60 s); then
      calls logind through systemctl. With
      --power-dry-run it asks logind whether it would (CanReboot,
      CanPowerOff, CanRebootToFirmwareSetup) instead, and does nothing.
  {"cmd": "wifi_scan"}                  a fresh look at what's nearby, at most every 10 s
                                        (the launcher asks while its Network screen is up)
  {"cmd": "wifi_join", "ssid": name, "password": "..." (a secured network that isn't saved)}
                                        -> n: the job, whose progress and result are in
                                        network.job; refused ("busy") while one runs, unless
                                        it's only following. The network in use stays until
                                        the new one works, and comes back if it doesn't
                                        (network.py)
  {"cmd": "wifi_forget", "ssid": name}  every saved connection for it -> n
  {"cmd": "setup", "run": true}         the first-time setup, again: its marker is made
                                        (a hidden way in, for testing), and the launcher
                                        runs it when it sees setup.wanted
  {"cmd": "setup", "done": true}        the launcher has run it: the marker goes
  {"cmd": "wifi_country"}               -> wifi_country, and countries: [[code, name], ...],
                                        the United States first, then by name (the
                                        setup's picker)
  {"cmd": "wifi_country", "set": "XX"}  the household's pick, only while none is set, or
                                        while the first-time setup runs and it was picked
                                        (refused: set_already, unknown_country, busy,
                                        no_wifi)
  {"cmd": "time_zone"}                  -> time_zone, and zones: [[zone, region, city, country],
                                        ...] by region then city (the picker's, from
                                        tzdata's zone.tab)
  {"cmd": "time_zone", "set": zone}     the household's choice, one of zones: set through
                                        timedated, and never looked up after (refused:
                                        unknown_zone)
  {"cmd": "devmode"}                    -> devmode, read again first
  {"cmd": "devmode", "on": true | false}
                                        developer mode on or off
                                        (devmode.py): the root helper's unit, started
                                        through polkit; busy in the state until it's
                                        done. Off is refused ("locked") on a console
                                        setup.sh set up
  {"cmd": "devmode_pair", "accept": true | false}
                                        Allow or Don't allow, on the TV, for the
                                        computer asking to pair (devmode.pair.pending).
                                        Echo fingerprint, access and n for development.
                                        Only Allow adds its key (refused: not_pending or key_in_use)
  {"cmd": "devmode_keys"}               -> keys: [{fingerprint, comment, name}, ...]
  {"cmd": "devmode_revoke", "fingerprint": fp}
                                        remove one credential and close SSH sessions
  {"cmd": "development_keys"}           -> same fields, game development grants only
  {"cmd": "development_revoke", "fingerprint": fp}
                                        remove one game development grant
  Protected commands include a supervisor-issued token, checked against the
  action and its target. Passwords, PINs and tokens stay out of the log.

The first-time setup runs on a console with the marker
file (--setup-marker, ~/couchmix/first-setup). A new factory installation supplies this marker.
Completing setup removes it from the persistent home directory.

From the supervisor ($XDG_RUNTIME_DIR/couchmix.sock): status on connect,
then its state events, to know whether a game is in front.

The display is read at start, whenever a DRM connector's status or EDID
changes (polled in sysfs, which costs nothing), and every 30 s. Sound is
read at start and whenever PipeWire's objects change (pw-dump --monitor).
Whether the outputs are on is read from wlopm at start, as an earlier run
may have left them off (no wlopm: on).
Everything goes to <results>/system.jsonl, timestamped with
CLOCK_MONOTONIC like the other services; past 8 MB it becomes
system.jsonl.1 and a new one starts.
"""

import argparse
import heapq
import json
import math
import os
import re
import selectors
import shlex
import signal
import socket
import stat
import subprocess
import threading
import time
import traceback

from . import announce, devhelper, devmode, display, edid, handheld, hardware, info, installer, network, stick_lights, timezone, wificountry
from .device import load_profile
from .display import TRIAL_S, Display, Randr, Wlopm
from .settings import Settings, screen_off_ok
from .sound import STEP, Sound, Wpctl

GAME_STATES = ("launching", "running", "paused")
FRONT_STATES = ("launching", "running")  # a game on the screen: the outputs go on
LOG_MAX = 8 << 20  # system.jsonl rotates to system.jsonl.1 past this
# The wait for a game to quit before power goes. The supervisor kills a game
# after --quit-grace, then waits up to
# --save-sync-wait (5 s) for what the game saved as it went to be synced;
# its quit reply says how long all that can be (within_s),
# and the wait is that plus QUIT_MARGIN_S. Without one, 10 s.
# Never more than QUIT_WAIT_MAX_S: systemd gives the game's scope 90 s at
# shutdown in any case.
QUIT_WAIT_S = 10.0
QUIT_MARGIN_S = 2.0
QUIT_WAIT_MAX_S = 60.0
SUSPEND_WATCH_S = 20.0
SUSPEND_POLL_S = 0.25
SLEEP_BATTERY_SETTLE_S = 1.0
IDLE_LEASE_MAX_S = 7 * 86400  # 7 days cap for timed idle-power inhibits
SUP_RETRY_S = 1.0
DRM_EVERY_S = 1.0
HOTPLUG_CHECKS_S = (0.5, 2.0, 5.0)  # labwc takes a moment to bring an output up
DISPLAY_EVERY_S = 30.0
DISPLAY_SETTLE_S = 0.5  # check scanout after mode, fullscreen and wake commits
SOUND_EVERY_S = 60.0
SOUND_SETTLE_S = 1.0  # PipeWire changes come in bursts
MONITOR_RETRY_S = (5.0, 60.0)  # PipeWire away: look again after 5 s, then less often
NETWORK_EVERY_S = 60.0  # the network read again this often, besides what nmcli monitor says
NETWORK_SETTLE_S = 0.5  # nmcli monitor's lines come in bursts
TIME_ZONE_EVERY_S = 30.0  # a look at whether the time zone's look-up is due, besides the network's news
CLIENT_BACKLOG = 1 << 20


def boottime_offset():
    """Cumulative seconds spent suspended since boot (CLOCK_BOOTTIME - CLOCK_MONOTONIC)."""
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()
    return 0.0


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
            except (ValueError, RecursionError):
                continue
            if isinstance(msg, dict):
                out.append(msg)
        return None if len(self.inbuf) > CLIENT_BACKLOG else out

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class JsonLog:
    """JSON lines appended to path, kept bounded: once it passes max_bytes
    it becomes path.1 (replacing the last one) and a new file starts, so it
    never takes more than twice that, and the newest lines are always in
    path. Every service's log follows the same rule (the supervisor's
    JsonLog); each has its own copy, as each is deployed on its own.

    Written by a thread of its own, as the supervisor's and couchmix-input's
    are: on the Pi, under a big synced write elsewhere, one
    append waited 3 to 9.5 s on the SD card, and every command to the loop
    would have waited with it. write_line is safe from any thread (the
    network's logs from its own). Lines are in the file a moment after it
    returns; flush() waits for them."""

    def __init__(self, path, max_bytes=LOG_MAX):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.path, self.max_bytes = path, max_bytes
        self.f = open(path, "a", buffering=1)
        self.size = os.fstat(self.f.fileno()).st_size
        self.cv = threading.Condition()
        self.queue, self.busy, self.closed = [], False, False
        self.thread = threading.Thread(target=self.writer, daemon=True, name="system.jsonl")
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
            pass  # a full or failing card loses the line, not the service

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


class Service:
    def __init__(self, args, randr=None, audio=None, run=subprocess.run, announcer=None,
                 boot_offset=None, sleep_check_s=None, sleep_settle_s=SLEEP_BATTERY_SETTLE_S,
                 spurious_backoff_s=None, spurious_poll_s=handheld.SPURIOUS_CHECK_POLL_S,
                 sleep_max_discharging_s=handheld.SLEEP_MAX_DISCHARGING_S):
        self.args = args
        self.run = run
        self.boot_offset = boot_offset or boottime_offset
        self.sleep_check_s = sleep_check_s or handheld.sleep_check_interval
        self.sleep_settle_s = sleep_settle_s
        self.spurious_backoff_s = (
            handheld.SPURIOUS_BACKOFF_S if spurious_backoff_s is None else tuple(spurious_backoff_s)
        )
        self.spurious_poll_s = spurious_poll_s
        self.sleep_max_discharging_s = sleep_max_discharging_s
        self.last_boot_offset = self.boot_offset()
        self.resume_seq = 0
        self.suspend_alarm = None
        self.suspend_wake = None
        self.idle_socket_inhibits = {}  # Conn -> reason
        self.idle_leases = {}  # key -> {"until": monotonic, "reason": str}
        os.makedirs(args.results, exist_ok=True)
        # Before anything logs: the settings' load does, for a file it can't
        # read.
        self.log_f = JsonLog(os.path.join(args.results, "system.jsonl"))
        self.settings = Settings(args.settings, self.log)
        self.profile = load_profile()
        cmdline = edid.read_cmdline(args.kernel_cmdline)
        self.display = Display(randr or Randr(args.wlr_randr, run), self.settings, self.log, time.monotonic,
                               invented=lambda name: edid.invented(name, cmdline, args.drm),
                               scanout=display.Scanout(root=args.drm),
                               internal_panel=self.profile["display"]["internal_panel"],
                               dockable=self.profile["display"]["dockable"],
                               internal_transform=self.profile["display"].get("internal_transform", "90"))
        self.audio = audio or Wpctl(run)
        self.sound = Sound(self.audio, self.settings, self.log, policy=self.profile["audio"]["policy"])
        self.battery = handheld.Battery(
            enabled=self.profile["power"]["has_battery"],
            sys_root=getattr(args, "power_supply", None) or "/sys/class/power_supply",
        )
        self.wake_alarm = handheld.WakeAlarm(
            enabled=self.profile["power"]["has_battery"] and self.profile["power"].get("can_suspend", False),
            rtc_dir=getattr(args, "rtc_dir", None) or "/sys/class/rtc/rtc0",
        )
        self.wake_guard = handheld.WakeGuard(
            enabled=self.profile["form_factor"] == "handheld" and self.profile["power"].get("can_suspend", False),
            irq_names=(self.profile.get("input") or {}).get("power_button_names") or (),
            proc_interrupts=getattr(args, "proc_interrupts", None) or "/proc/interrupts",
            sys_power_supply=getattr(args, "power_supply", None) or "/sys/class/power_supply",
            drm_root=getattr(args, "drm", None) or "/sys/class/drm",
        )
        self.backlight = handheld.Backlight(
            self.settings, self.log,
            enabled=self.profile["display"]["internal_panel"],
            sys_root=getattr(args, "backlight", None) or "/sys/class/backlight",
        )
        self.stick_lights = stick_lights.StickLights(
            self.settings, self.log,
            config=(self.profile.get("leds") or {}).get("stick_lights"),
            sys_leds=getattr(args, "leds", None) or "/sys/class/leds",
        )
        self.volkeys = handheld.VolumeKeys(
            self.on_volume_key, self.log,
            enabled=self.profile["form_factor"] == "handheld",
            input_dir=getattr(args, "input_dir", None) or "/dev/input",
            sys_input=getattr(args, "sys_input", None) or "/sys/class/input",
            after=self.after,
        )
        self.volume_key_seq = 0
        self.battery_shutdown_asked = False
        self.device = {}
        self.wlopm = Wlopm(args.wlopm, run)
        self.screen_power = "on"  # until wlopm says otherwise at start
        self.sel = selectors.DefaultSelector()
        self.timers = []  # heap of (when, n, fn)
        self.timer_n = 0
        self.clients = []
        self.listener = None
        self.sup = None
        self.sup_state = None  # the supervisor's, None while it isn't connected
        self.power = None  # {"action", "state", "detail", "n"} once asked
        self.power_n = 0
        self.monitor = None
        self.monitor_retry = MONITOR_RETRY_S[0]
        self.sound_due = False
        self.display_due = False
        self.drm = None
        self.sent = None  # the last state broadcast
        self.versions = {}
        self.running = True
        # The network: its work runs on a thread of its own,
        # which wakes this loop through a pipe when there's news.
        self.wake_r, self.wake_w = os.pipe()
        os.set_blocking(self.wake_r, False)
        os.set_blocking(self.wake_w, False)
        self.network = network.Network(network.Nmcli(getattr(args, "nmcli", None) or "nmcli", run), self.log,
                                       self.net_changed, back_file=getattr(args, "way_back", None),
                                       scanned=lambda: self.country.after_scan())
        self.installer = installer.Installer(self.net_changed)
        # The Wi-Fi country: a thread of its own too.
        self.country = wificountry.WifiCountry(
            run, self.log, self.net_changed, nm=self.network.nm, net_state=self.network.wire,
            scanned=self.network.scan, iw=getattr(args, "iw", None) or wificountry.IW,
            boot_cmdline=getattr(args, "boot_cmdline", None) or wificountry.BOOT_CMDLINE,
            iso_path=getattr(args, "iso3166", None) or wificountry.ISO3166,
            regdb_path=getattr(args, "regdb", None) or wificountry.REGDB,
            setup_running=lambda: self.setup_wanted())
        # The time zone: looked up once online, while
        # it's never been chosen; a thread of its own too.
        self.tz = timezone.TimeZone(
            run, self.log, self.net_changed, marker=getattr(args, "time_zone_marker", None),
            online=self.network.online, localtime=getattr(args, "localtime", None) or timezone.LOCALTIME,
            zoneinfo=getattr(args, "zoneinfo", None) or timezone.ZONEINFO,
            timedatectl=getattr(args, "timedatectl", None) or timezone.TIMEDATECTL,
            url=getattr(args, "time_zone_url", None) or timezone.LOOKUP_URL,
            how_file=getattr(args, "time_zone_how", None))
        self.nm_monitor = None
        self.nm_retry = MONITOR_RETRY_S[0]
        self.net_due = False
        self.setup_marker = getattr(args, "setup_marker", None)
        self.machine_id = getattr(args, "machine_id", None) or "/etc/machine-id"
        self.cid = None  # the console's id, once there's a machine-id
        # Developer mode: its jobs run on a thread of their
        # own, and wake this loop as the network's do.
        root = getattr(args, "devmode_root", None) or "/"
        port = getattr(args, "devmode_port", None)
        self.devmode = devmode.DevMode(
            run, self.log, self.net_changed, self.sel, self.after, paths=devhelper.Paths(root),
            helper=getattr(args, "devmode_helper", None) or devmode.HELPER,
            port=devmode.PORT if port is None else port,  # 0: any (tests)
            keys_path=getattr(args, "devmode_keys", None),
            host_key=getattr(args, "devmode_host_key", None) or devmode.HOST_KEY,
            console_id=self.console_id,
            groups=getattr(args, "devmode_groups", None))  # the sudo group's members: tests only
        # The mDNS record: always up, from start to close.
        self.announcer = announcer if announcer is not None else announce.Announcer(
            self.log, self.after, self.sel, self.net_changed, port=port or devmode.PORT,
            publish=shlex.split(getattr(args, "mdns_publish", None) or "") or None)

    def log(self, kind, **fields):
        self.log_f.write_line(json.dumps({"t": time.monotonic(), "kind": kind, **fields}) + "\n")

    def after(self, seconds, fn):
        self.timer_n += 1
        heapq.heappush(self.timers, (time.monotonic() + seconds, self.timer_n, fn))

    # ── who this is (the mDNS record, and About) ──
    def console_id(self):
        """info.console_id, read until there is one (a first boot makes the
        machine-id as it starts), then kept."""
        if self.cid is None:
            self.cid = info.console_id(self.machine_id)
        return self.cid

    def announced(self):
        """The record's state: dev while a computer can pair (the
        first-time setup's too: the prompt goes over its screens), else
        setup while the first-time setup runs, else off."""
        if self.devmode.status.get("on") and self.devmode.listening:
            return "dev"
        if self.setup_wanted():
            return "setup"
        return "off"

    def sync_devmode(self):
        """On the loop, before every publish: the pairing listener follows
        developer mode, and the record follows both and the setup."""
        self.devmode.sync()
        try:
            self.announcer.update(self.console_id(), self.announced())
        except Exception as e:  # noqa: BLE001
            self.log("announce_failed", error=repr(e)[:300])

    def identity(self):
        try:
            w = self.announcer.wire() or {}
        except Exception:  # noqa: BLE001
            w = {}
        name = (w.get("host") or "").rstrip(".") or f"{socket.gethostname().split('.')[0]}.local"
        return {"id": self.console_id(), "name": name,
                "addresses": list(self.network.wire().get("addresses") or [])}

    # ── what goes out ──
    def device_state(self):
        return {**self.device,
                "audio": {**self.profile["audio"], "output": self.sound.wire()["output"]},
                "display": {**self.profile["display"], "outputs": [o.name for o in self.display.outputs if o.enabled]}}

    def state(self):
        p = self.power
        d = self.settings.data["display"]
        pwr = self.settings.data["power"]
        screen = {"off_s": d["screen_off_s"], "power": self.screen_power}
        idle_power = {"sleep_s": pwr["sleep_s"], "poweroff_s": pwr["poweroff_s"]}
        if self.resume_seq:
            idle_power["resume_seq"] = self.resume_seq
        if self.idle_inhibited():
            idle_power["inhibited"] = True
        disp = {**self.display.wire(), "screen": screen}
        br = self.backlight.wire()
        if br is not None:
            disp["brightness"] = br
        snd = self.sound.wire()
        if self.volume_key_seq:
            snd = {**snd, "key_seq": self.volume_key_seq}
        st = {"device": self.device_state(), "display": disp, "sound": snd,
              "power": {k: p[k] for k in ("action", "state", "detail")} if p else None,
              "idle_power": idle_power,
              "network": self.network.wire(), "wifi_country": self.country.wire(),
              "setup": {"wanted": self.setup_wanted()}, "time_zone": self.tz.wire(),
              "devmode": self.devmode.wire(), "identity": self.identity(), "installer": self.installer.wire()}
        bat = self.battery.wire()
        if bat is not None:
            st["battery"] = bat
        sl = self.stick_lights.wire()
        if sl is not None:
            st["stick_lights"] = sl
        return st

    def publish(self):
        self.sync_devmode()
        st = self.state()
        if st == self.sent:
            return
        if self.sent and "keys_revision" in self.sent["devmode"]:
            old, new = self.sent["devmode"], st["devmode"]
            if old["keys_revision"] != new["keys_revision"] or (old["on"] and not new["on"]):
                self.to_sup(cmd="development_revoked")
        self.sent = st
        msg = {"event": "system", "t": time.monotonic(), **st}
        for c in list(self.clients):
            self.send(c, msg)

    def send(self, c, msg):
        if not c.send(msg):
            self.drop_client(c)
        elif c.out:
            self.sel.modify(c.sock, selectors.EVENT_READ | selectors.EVENT_WRITE, ("client", c))

    # ── the display ──
    def refresh_display(self, why):
        if why == "hotplug":
            self.device = hardware.snapshot(self.profile, self.versions["model"],
                                            self.device["diagnostics"]["has_throttle_sensor"])
        first = self.display.first()
        if self.display.refresh(why):
            self.log("display", why=why, **self.display.wire())
            if why == "hotplug":
                power, err = self.read_screen_power()
                self.log("output_power_read", outputs=power, error=err, power=self.screen_power)
            now = self.display.first()
            if (first and first.name) != (now and now.name):
                self.sound_soon()  # the HDMI sink to use is the one on its port
            self.check_display_soon()
        self.publish()

    def check_display_soon(self):
        """Check the physical plane after the compositor has settled."""
        if not self.display_due:
            self.display_due = True
            self.after(DISPLAY_SETTLE_S, self.display_now)

    def display_now(self):
        self.display_due = False
        if self.screen_power == "on":
            self.refresh_display("settled")

    def display_poll(self):
        self.refresh_display("poll")
        self.after(DISPLAY_EVERY_S, self.display_poll)

    def watch_drm(self):
        now = display.connectors(self.args.drm)
        if self.drm is not None and now != self.drm:
            self.log("hotplug", connectors={k: v[0] for k, v in now.items()})
            for s in HOTPLUG_CHECKS_S:
                self.after(s, lambda: self.refresh_display("hotplug"))
        self.drm = now
        if os.path.isdir(self.args.drm):
            self.after(DRM_EVERY_S, self.watch_drm)

    def trial_due(self, trial):
        if self.display.trial is trial:
            self.display.revert("timeout")
            self.check_display_soon()
            self.publish()

    # ── the screen's power ──
    def read_screen_power(self):
        """What wlopm says: off if any output the display knows (or any at
        all, if it knows none) is off. Unanswered, it stays as it was."""
        power, err = self.wlopm.read()
        if power is not None:
            known = {o.name for o in self.display.outputs if o.enabled}
            ons = [v for k, v in power.items() if k in known] or list(power.values())
            self.screen_power = "on" if all(ons) else "off"
        return power, err

    def set_screen_power(self, on, why):
        """Every enabled output on or off. The error, or None."""
        # No outputs known (wlr-randr failing, say): all of them.
        names = [o.name for o in self.display.outputs if o.enabled] or ["*"]
        t0 = time.monotonic()
        err = None
        for name in names:
            ok, err = self.wlopm.set(name, on)
            if not ok:
                break
        if err is None:
            self.screen_power = "on" if on else "off"
        else:
            self.read_screen_power()  # some of it may have taken
        self.log("output_power", on=on, outputs=names, ok=err is None, error=err,
                 took_ms=round((time.monotonic() - t0) * 1000), why=why, power=self.screen_power)
        if err is None:
            if on:
                if self.backlight.enabled:
                    self.backlight.refresh(apply_saved=True)
                self.stick_lights.resume()
                self.check_display_soon()
            else:
                self.stick_lights.suspend()
        if not on and self.screen_power == "off" and why != "suspend":
            self.to_sup(cmd="parental_lock", reason="screen_off")
        return err

    # ── handheld battery & volume keys ──
    def _check_battery_shutdown(self):
        if not self.battery.should_shutdown:
            if self.battery.state and self.battery.state.get("charging"):
                self.battery_shutdown_asked = False
            return
        if self.battery_shutdown_asked or self.power:
            return
        self.battery_shutdown_asked = True
        self.log("battery_critical_poweroff", **(self.battery.wire() or {}))
        r = self.power_start("poweroff")
        if r.get("ok"):
            self.publish()
        else:
            self.battery_shutdown_asked = False

    def battery_poll(self):
        if self.battery.refresh():
            self.log("battery", **(self.battery.wire() or {}))
            self.publish()
        self._check_battery_shutdown()
        if self.battery.enabled and self.running:
            self.after(handheld.BATTERY_EVERY_S, self.battery_poll)

    def on_volume_key(self, step):
        value = max(0, min(100, self.sound.want["volume"] + step * STEP))
        before = self.sound.want["volume"], self.sound.want["muted"]
        self.sound.change(volume=value)
        self.volume_key_seq += 1
        ticked = (self.sup_state not in FRONT_STATES
                  and before != (self.sound.want["volume"], self.sound.want["muted"])
                  and self.sound.tick())
        self.log("volume_key", step=step, volume=self.sound.want["volume"],
                 muted=self.sound.want["muted"], ticked=ticked)
        self.publish()

    # ── sound ──
    def sync_sound(self):
        first = self.display.first()
        if self.sound.sync(first.name if first else None):
            self.log("sound", **self.sound.wire())
        self.publish()

    def sound_soon(self):
        if not self.sound_due:
            self.sound_due = True
            self.after(SOUND_SETTLE_S, self.sound_now)

    def sound_now(self):
        self.sound_due = False
        self.sync_sound()

    def sound_poll(self):
        self.sync_sound()
        self.after(SOUND_EVERY_S, self.sound_poll)

    def start_monitor(self):
        if self.monitor or not hasattr(self.audio, "monitor"):
            return
        p = self.audio.monitor()
        if p is None:
            return
        os.set_blocking(p.stdout.fileno(), False)
        self.sel.register(p.stdout, selectors.EVENT_READ, ("monitor", p))
        self.monitor = p

    def monitor_io(self, p):
        try:
            data = os.read(p.stdout.fileno(), 1 << 16)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        self.sound_soon()
        if data:
            self.monitor_retry = MONITOR_RETRY_S[0]
            return
        # pw-dump quit: PipeWire stopped or restarted. Look again soon.
        self.sel.unregister(p.stdout)
        p.stdout.close()
        p.wait()
        self.monitor = None
        self.log("pipewire_monitor_ended", rc=p.returncode, retry_s=self.monitor_retry)
        self.after(self.monitor_retry, self.start_monitor)
        self.monitor_retry = min(MONITOR_RETRY_S[1], self.monitor_retry * 2)

    # ── the network ──
    def net_changed(self):
        """From the network's thread (and developer mode's): wake the
        loop, which publishes."""
        try:
            os.write(self.wake_w, b"n")
        except (BlockingIOError, OSError):
            pass  # a wake is pending already

    def woken(self):
        try:
            while os.read(self.wake_r, 4096):
                pass
        except (BlockingIOError, OSError):
            pass
        if not self.running:
            return
        self.tz.poke()  # online now, perhaps: the time zone's look-up
        self.publish()

    def time_zone_poll(self):
        self.tz.poke()
        self.after(TIME_ZONE_EVERY_S, self.time_zone_poll)

    def network_poll(self):
        """A disconnected Wi-Fi device still gets its retry during a game."""
        if self.sup_state not in FRONT_STATES or (self.network.wire()["wifi"] or {}).get("state") == "disconnected":
            self.network.refresh("poll")
        self.after(NETWORK_EVERY_S, self.network_poll)

    def network_soon(self):
        if not self.net_due:
            self.net_due = True
            self.after(NETWORK_SETTLE_S, self.network_now)

    def network_now(self):
        self.net_due = False
        self.network.refresh("monitor")

    def start_nm_monitor(self):
        """nmcli monitor: a line whenever NetworkManager's state changes,
        so the network is read again then rather than polled."""
        if self.nm_monitor or not self.running:
            return
        try:
            p = subprocess.Popen([getattr(self.args, "nmcli", None) or "nmcli", "monitor"], stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, env=self.network.nm.env)
        except OSError:
            return  # no nmcli: the network says so, and nothing watches
        os.set_blocking(p.stdout.fileno(), False)
        self.sel.register(p.stdout, selectors.EVENT_READ, ("nm_monitor", p))
        self.nm_monitor = p

    def nm_monitor_io(self, p):
        try:
            data = os.read(p.stdout.fileno(), 1 << 16)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if data:
            self.nm_retry = MONITOR_RETRY_S[0]
            return self.network_soon()
        self.sel.unregister(p.stdout)
        p.stdout.close()
        p.wait()
        self.nm_monitor = None
        self.log("nm_monitor_ended", rc=p.returncode, retry_s=self.nm_retry)
        self.network_soon()
        self.after(self.nm_retry, self.start_nm_monitor)
        self.nm_retry = min(MONITOR_RETRY_S[1], self.nm_retry * 2)

    # ── the first-time setup ──
    def setup_wanted(self):
        return bool(self.setup_marker) and os.path.exists(self.setup_marker)

    def setup_cmd(self, msg):
        if not self.setup_marker:
            return {"ok": False, "error": "no setup marker configured"}
        if msg.get("run") is True:
            os.makedirs(os.path.dirname(self.setup_marker) or ".", exist_ok=True)
            with open(self.setup_marker, "w") as f:
                f.write("asked for again\n")
            self.log("setup", wanted=True, why="asked")
        elif msg.get("done") is True:
            try:
                os.remove(self.setup_marker)
            except FileNotFoundError:
                pass
            self.log("setup", wanted=False, why="done")
        return {"ok": True, "wanted": self.setup_wanted()}

    # ── power ──
    def suspending(self):
        p = self.power
        return p is not None and p["action"] == "suspend" and p["state"] in ("quitting", "going")

    def power_start(self, action):
        if self.installer.wire()["phase"] == "installing":
            return {"ok": False, "error": "Disk installation is in progress."}
        if action not in ("reboot", "poweroff", "firmware_setup", "suspend"):
            return {"ok": False, "error": "action is reboot, poweroff, firmware_setup, or suspend"}
        if action == "suspend" and not self.profile["power"].get("can_suspend"):
            return {"ok": False, "error": "This console doesn't support sleep."}
        if self.power and self.power["state"] in ("quitting", "going"):
            return {"ok": False, "error": "busy", "detail": f"already doing {self.power['action']}"}
        self.power_n += 1
        n = self.power_n
        self.power = {"action": action, "state": "quitting", "detail": None, "n": n}
        self.log("power", action=action, game_state=self.sup_state, dry_run=self.args.power_dry_run)
        if action == "suspend":
            self.prepare_suspend(n, "suspend")
            return {"ok": True}
        # Connected, but its status hasn't come back yet (this service just
        # started, or the supervisor did): a game may be in front, so it's
        # asked to quit anyway. With none, it says so and power goes on.
        game = self.sup_state in GAME_STATES or (self.sup is not None and self.sup_state is None)
        if game and self.to_sup(cmd="quit"):
            self.power["wait_until"] = time.monotonic() + QUIT_WAIT_S
            self.after(QUIT_WAIT_S, lambda: self.power_wait(n))
        else:
            self.after(0, lambda: self.power_go(n, "no_game"))  # after the reply goes out
        return {"ok": True}

    def prepare_suspend(self, n, why):
        # Only the supervisor knows if sleep ends a playtest. Wait for
        # this lock's reply, then for that game's saves to flush if needed.
        # A single deadline covers both steps, even on a silent re-suspend.
        self.power.update(sleep_reason=why, wait_for_idle=False)
        if not self.args.power_dry_run and self.to_sup(cmd="parental_lock", reason="sleep", sleep_request=n):
            self.after(QUIT_WAIT_S, lambda: self.power_wait(n))
        else:
            self.after(0, lambda: self.power_go(n, why))

    def power_wait(self, n):
        """The wait for a quit is over, unless the supervisor said it could
        take longer (handle_sup)."""
        p = self.power
        if not p or p["n"] != n or p["state"] != "quitting":
            return
        left = p.get("wait_until", 0.0) - time.monotonic()
        if left > 0:
            return self.after(left, lambda: self.power_wait(n))
        waiting_for_lock = p["action"] == "suspend" and not p["wait_for_idle"]
        self.power_go(n, "sleep_lock_timeout" if waiting_for_lock else "quit_timeout")

    def power_go(self, n, why):
        p = self.power
        if not p or p["n"] != n or p["state"] != "quitting":
            return
        p["state"] = "going"
        p["checking"] = False
        if p.get("wake_kind") != "spurious":
            p["spurious_burst"] = 0
        if not p.get("wake_kind"):
            p["sleep_discharging_s"] = 0.0
        self.log("power_go", action=p["action"], why=why)
        self.publish()
        self.settings.flush()
        pre_offset = self.boot_offset()
        if p["action"] == "suspend" and not self.args.power_dry_run:
            if self.battery.enabled:
                self.battery.refresh()
            self.stick_lights.suspend()
            if self.screen_power != "off":
                self.set_screen_power(False, "suspend")
            self.suspend_alarm = None
            if self.wake_alarm.enabled:
                interval = self.sleep_check_s(self.battery.state)
                if (self.sleep_max_discharging_s and self.battery.state
                        and not self.battery.state.get("charging")):
                    rem = self.sleep_max_discharging_s - p.get("sleep_discharging_s", 0.0)
                    if rem > 0:
                        interval = max(1, min(interval, int(math.ceil(rem))))
                target = self.wake_alarm.arm(interval)
                self.suspend_alarm = target
                self.log("sleep_alarm_armed", seconds=interval, epoch=target,
                         battery=self.battery.wire())
            self.suspend_wake = self.wake_guard.snapshot()
        ok, detail = self.logind(p["action"])
        p["state"] = "dry_run" if self.args.power_dry_run else "going" if ok else "failed"
        p["detail"] = detail
        self.log("power_called", action=p["action"], ok=ok, state=p["state"], detail=detail)
        self.publish()
        if p["state"] != "going":
            if p["action"] == "suspend" and not self.args.power_dry_run:
                self.suspend_wake = None
                if self.suspend_alarm is not None:
                    self.wake_alarm.clear()
                    self.suspend_alarm = None
                if self.screen_power != "on":
                    self.set_screen_power(True, "suspend_failed")
                else:
                    self.stick_lights.resume()
            self.power = None  # said once: not news to whoever connects next
        elif p["action"] == "suspend":
            deadline = time.monotonic() + SUSPEND_WATCH_S
            self.after(SUSPEND_POLL_S, lambda: self._watch_resume(n, pre_offset, deadline))

    def _watch_resume(self, n, pre_offset, deadline):
        p = self.power
        if not p or p["n"] != n or p["action"] != "suspend" or p.get("checking"):
            return
        slept = self.boot_offset() - pre_offset
        if slept >= 0.25:
            alarm = self.suspend_alarm
            rtc_fired = alarm is not None and self.wake_alarm.fired(alarm)
            intentional, reasons, after = self.wake_guard.classify_resume(self.suspend_wake)
            explicit_user = intentional and reasons not in (["unfiltered"], ["snapshot_unavailable"])
            if rtc_fired and not explicit_user:
                self.suspend_alarm = None
                self.last_boot_offset = self.boot_offset()
                p["checking"] = True
                p["slept_s"] = slept
                p["wake_kind"] = "rtc"
                p["spurious_burst"] = 0
                self.log("sleep_battery_wake", slept_s=round(slept, 2), epoch=alarm)
                ready_at = time.monotonic() + self.sleep_settle_s
                self.after(min(self.sleep_settle_s, self.spurious_poll_s),
                           lambda: self._wait_sleep_check(n, slept, ready_at))
                return
            if not rtc_fired and not intentional:
                self.last_boot_offset = self.boot_offset()
                if slept < handheld.SPURIOUS_SHORT_SLEEP_S:
                    p["spurious_burst"] = p.get("spurious_burst", 0) + 1
                else:
                    p["spurious_burst"] = 0
                burst = p["spurious_burst"]
                delay = max(self.sleep_settle_s,
                            handheld.spurious_resuspend_delay(burst, self.spurious_backoff_s))
                p["checking"] = True
                p["slept_s"] = slept
                p["wake_kind"] = "spurious"
                self.log("sleep_spurious_wake", slept_s=round(slept, 2), burst=burst,
                         delay_s=round(delay, 2), irqs=(after or {}).get("irqs"))
                ready_at = time.monotonic() + delay
                self.after(min(delay, self.spurious_poll_s),
                           lambda: self._wait_sleep_check(n, slept, ready_at))
                return
            self._finish_resume(slept, why="resumed", reasons=reasons if explicit_user else None)
            return
        if time.monotonic() >= deadline:
            if self.suspend_alarm is not None:
                self.wake_alarm.clear()
                self.suspend_alarm = None
            self._finish_resume(0.0, why="timeout")
            return
        self.after(SUSPEND_POLL_S, lambda: self._watch_resume(n, pre_offset, deadline))

    def _wait_sleep_check(self, n, slept_s, ready_at):
        p = self.power
        if not p or p["n"] != n or p["action"] != "suspend" or not p.get("checking"):
            return
        intentional, reasons, _ = self.wake_guard.classify_resume(self.suspend_wake)
        if intentional and reasons not in (["unfiltered"], ["snapshot_unavailable"]):
            self._finish_resume(slept_s, why="user_during_check", reasons=reasons)
            return
        rem = ready_at - time.monotonic()
        if rem <= 0:
            self._finish_sleep_battery_check(n, slept_s)
            return
        self.after(min(rem, self.spurious_poll_s),
                   lambda: self._wait_sleep_check(n, slept_s, ready_at))

    def _silent_sleep_poweroff(self, slept_s, refused_why):
        if self.suspend_alarm is not None:
            self.wake_alarm.clear()
            self.suspend_alarm = None
        self.suspend_wake = None
        self.last_boot_offset = self.boot_offset()
        self.power = None
        r = self.power_start("poweroff")
        if r.get("ok"):
            self.publish()
        else:
            self._finish_resume(slept_s, why=refused_why)

    def _finish_sleep_battery_check(self, n, slept_s):
        p = self.power
        if not p or p["n"] != n or p["action"] != "suspend" or not p.get("checking"):
            return
        if self.battery.enabled:
            self.battery.refresh()
        st = self.battery.state
        if st and not st["charging"] and st["percent"] <= handheld.BATTERY_SLEEP_POWEROFF_PCT:
            self.log("sleep_battery_poweroff", slept_s=round(slept_s, 2), **st)
            self._silent_sleep_poweroff(slept_s, "battery_poweroff_refused")
            return
        intentional, reasons, _ = self.wake_guard.classify_resume(self.suspend_wake)
        if intentional and reasons not in (["unfiltered"], ["snapshot_unavailable"]):
            self._finish_resume(slept_s, why="user_during_check", reasons=reasons)
            return
        if st and st["charging"]:
            p["sleep_discharging_s"] = 0.0
        else:
            p["sleep_discharging_s"] = p.get("sleep_discharging_s", 0.0) + slept_s
        limit = self.sleep_max_discharging_s
        tol = min(30.0, limit * 0.05) if limit else 0.0
        if limit and st and not st["charging"] and p["sleep_discharging_s"] >= limit - tol:
            self.log("sleep_timeout_poweroff", slept_s=round(slept_s, 2),
                     total_slept_s=round(p["sleep_discharging_s"], 2), limit_s=limit, **st)
            self._silent_sleep_poweroff(slept_s, "sleep_timeout_poweroff_refused")
            return
        wake_kind = p.get("wake_kind", "rtc")
        self.log("sleep_battery_ok", slept_s=round(slept_s, 2),
                 total_slept_s=round(p["sleep_discharging_s"], 2),
                 wake_kind=wake_kind, **(st or {}))
        p["checking"] = False
        p["state"] = "quitting"
        why = "spurious_wake_resuspend" if wake_kind == "spurious" else "battery_check_resuspend"
        # Previous lock replies and timeout callbacks may still be queued.
        self.power_n += 1
        p["n"] = self.power_n
        self.prepare_suspend(p["n"], why)

    def _finish_resume(self, slept_s, why, reasons=None):
        # The supervisor connection may have been unavailable before suspend.
        self.to_sup(cmd="parental_lock", reason="sleep")
        self.suspend_wake = None
        if self.suspend_alarm is not None:
            self.wake_alarm.clear()
            self.suspend_alarm = None
        self.last_boot_offset = self.boot_offset()
        self.resume_seq += 1
        if self.power and self.power["action"] == "suspend":
            self.power = None
        extra = {"reasons": reasons} if reasons else {}
        self.log("power_resumed", slept_s=round(slept_s, 2), why=why, seq=self.resume_seq, **extra)
        if self.screen_power != "on":
            err = self.set_screen_power(True, "resume")
            if err is not None:
                if self.backlight.enabled:
                    self.backlight.refresh(apply_saved=True)
                self.stick_lights.resume()
        else:
            if self.backlight.enabled:
                self.backlight.refresh(apply_saved=True)
            self.stick_lights.resume()
        if self.battery.enabled:
            self.battery.refresh()
        self.sound_soon()
        self.network_soon()
        self.publish()

    def logind(self, action):
        """(ok, detail). systemctl asks logind over D-Bus; polkit lets the
        user of the active seat session reboot, power off, suspend, and enter UEFI setup."""
        if self.args.power_dry_run:
            method = {"reboot": "CanReboot", "poweroff": "CanPowerOff",
                      "firmware_setup": "CanRebootToFirmwareSetup",
                      "suspend": "CanSuspend"}[action]
            out = info.run_text(self.run, ["busctl", "call", "org.freedesktop.login1", "/org/freedesktop/login1",
                                           "org.freedesktop.login1.Manager", method])
            m = re.search(r'"([\w-]+)"', out or "")
            return True, f"logind answers {m[1] if m else 'nothing'} to {method}"
        command = (["systemctl", "--no-ask-password", "reboot", "--firmware-setup"]
                   if action == "firmware_setup" else ["systemctl", "--no-ask-password", action])
        try:
            r = self.run(command, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, str(e)[:300]
        return r.returncode == 0, (r.stderr or "").strip()[:300] or None

    # ── the supervisor ──
    def sup_connect(self):
        if self.sup or not self.running:
            return
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.connect(self.args.socket)
        except OSError:
            s.close()
            self.after(SUP_RETRY_S, self.sup_connect)
            return
        self.sup = Conn(s)
        self.sel.register(s, selectors.EVENT_READ, ("sup", None))
        self.log("supervisor", connected=True)
        self.to_sup(cmd="status")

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

    def sup_lost(self):
        if not self.sup:
            return
        try:
            self.sel.unregister(self.sup.sock)
        except (KeyError, ValueError):
            pass
        self.sup.close()
        self.sup = None
        self.sup_state = None
        self.log("supervisor", connected=False)
        if self.running and self.power and self.power["state"] == "quitting":
            self.power_go(self.power["n"], "supervisor_gone")
        if self.running:
            self.after(SUP_RETRY_S, self.sup_connect)

    def handle_sup(self, msg):
        was = self.sup_state
        p = self.power
        if msg.get("reply_to") == "status" and msg.get("ok"):
            self.sup_state = msg.get("state")
        elif msg.get("event") == "state":
            self.sup_state = msg.get("state")
        elif msg.get("reply_to") == "quit" and p and p["action"] == "suspend":
            # Suspend only sent a lock. A late reply from an earlier
            # shutdown must neither bypass the lock nor extend its deadline.
            return
        elif msg.get("reply_to") == "quit" and msg.get("ok"):
            # How long the quit can take (the supervisor waits for a load).
            within = msg.get("within_s")
            if p and p["state"] == "quitting" and isinstance(within, (int, float)) and "wait_until" in p:
                wait = min(max(within, 0) + QUIT_MARGIN_S, QUIT_WAIT_MAX_S)
                p["wait_until"] = max(p["wait_until"], time.monotonic() + wait)
                self.log("power_quit_wait", within_s=within, wait_s=round(wait, 1))
        elif msg.get("reply_to") == "quit" and not msg.get("ok"):
            # Nothing to quit: no game after all, or it had just ended.
            self.log("quit_refused", error=msg.get("error"))
            self.sup_state = None if self.sup_state in GAME_STATES else self.sup_state
            if self.power and self.power["state"] == "quitting":
                return self.power_go(self.power["n"], "nothing_to_quit")
        # A game coming to the front gets the screen on. Only as it comes:
        # a wlopm that won't answer isn't asked again on every message.
        if (self.sup_state in FRONT_STATES and self.sup_state != was
                and self.screen_power == "off" and not self.suspending()):
            self.set_screen_power(True, "game")
            self.publish()
        if self.sup_state in FRONT_STATES and self.sup_state != was:
            self.check_display_soon()
        if not p or p["state"] != "quitting":
            return
        if p["action"] == "suspend":
            if p["wait_for_idle"]:
                if msg.get("event") == "state" and self.sup_state == "idle":
                    self.power_go(p["n"], p["sleep_reason"])
            elif (msg.get("reply_to") == "parental_lock" and msg.get("ok")
                  and msg.get("sleep_request") == p["n"]):
                if msg.get("wait_for_idle"):
                    p["wait_for_idle"] = True
                else:
                    self.power_go(p["n"], p["sleep_reason"])
        # Only a state the supervisor has said counts: any other message can
        # come in before its status reply.
        elif self.sup_state is not None and self.sup_state not in GAME_STATES:
            self.power_go(p["n"], "game_quit")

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

    # ── idle-power inhibits (soaks and claims) ──
    def prune_idle_inhibits(self):
        now = time.monotonic()
        expired = [k for k, v in self.idle_leases.items() if v["until"] <= now]
        for k in expired:
            v = self.idle_leases.pop(k)
            self.log("idle_inhibit_expired", key=k, reason=v["reason"])
        if expired:
            self.publish()

    def idle_inhibited(self):
        now = time.monotonic()
        return bool(self.idle_socket_inhibits) or any(v["until"] > now for v in self.idle_leases.values())

    def inhibit_idle_cmd(self, msg, client=None):
        raw_s = msg.get("seconds")
        reason = msg.get("reason")
        reason = reason.strip()[:80] if isinstance(reason, str) and reason.strip() else "unspecified"
        key = msg.get("key")
        if key is not None and (not isinstance(key, str) or not key.strip() or len(key) > 64):
            return {"ok": False, "error": "key must be a non-empty string (<= 64 chars)"}
        if raw_s == 0 and not isinstance(raw_s, bool):
            if key is not None:
                removed = self.idle_leases.pop(key.strip(), None) is not None
                self.log("idle_inhibit_released", mode="lease", key=key.strip(), had=removed)
            elif client is not None and client in self.idle_socket_inhibits:
                self.idle_socket_inhibits.pop(client, None)
                self.log("idle_inhibit_released", mode="socket", had=True)
            else:
                removed = self.idle_leases.pop("default", None) is not None
                self.log("idle_inhibit_released", mode="lease", key="default", had=removed)
            return {"ok": True, "inhibited": self.idle_inhibited(), "mode": "released"}
        if raw_s is None:
            if client is None:
                return {"ok": False, "error": "socket-bound inhibit requires a client connection"}
            self.idle_socket_inhibits[client] = reason
            self.log("idle_inhibit", mode="socket", reason=reason)
            return {"ok": True, "inhibited": True, "mode": "socket"}
        if isinstance(raw_s, bool) or not isinstance(raw_s, (int, float)) or not (0 < raw_s <= IDLE_LEASE_MAX_S):
            return {"ok": False, "error": f"seconds is omitted (socket), 0 (release), or up to {IDLE_LEASE_MAX_S}"}
        lease_key = key.strip() if key is not None else "default"
        secs = float(raw_s)
        self.idle_leases[lease_key] = {"until": time.monotonic() + secs, "reason": reason}
        self.after(secs, self.prune_idle_inhibits)
        self.log("idle_inhibit", mode="lease", key=lease_key, seconds=round(secs, 2), reason=reason)
        return {"ok": True, "inhibited": True, "mode": "lease", "key": lease_key, "seconds": secs}

    # ── clients ──
    def authorize_system(self, msg, target):
        """Consult the supervisor for this operation, including when controls
        may have changed since a pairing prompt appeared. A separate socket
        keeps the answer independent of the status/event stream."""
        cmd = "parental_authorize_system"
        request = {"cmd": cmd, "action": msg["cmd"], "target": target, "token": msg.get("token")}
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(2)
                s.connect(self.args.socket)
                s.sendall((json.dumps(request) + "\n").encode())
                with s.makefile("rb") as replies:
                    deadline = time.monotonic() + 2
                    while time.monotonic() < deadline:
                        line = replies.readline(65536)
                        if not line.endswith(b"\n"):
                            break
                        reply = json.loads(line)
                        if isinstance(reply, dict) and reply.get("reply_to") == cmd:
                            return reply.get("ok") is True
        except (OSError, ValueError, RecursionError):
            pass
        return False

    def parental_check(self, msg):
        """Derive the real target locally. The caller cannot assert that
        restrictions are off, or substitute an approved action or key."""
        cmd = msg.get("cmd")
        if cmd == "devmode_pair" and isinstance(msg.get("accept"), bool):
            pending = self.devmode.pairer.pending
            if not pending:
                return "not_pending"
            fp, access, n = pending["key"].fingerprint(), pending["access"], pending["n"]
            # Older launchers only know full access. They cannot answer
            # development prompts, even for an already paired fingerprint.
            if access == "development" and ("fingerprint" not in msg or "n" not in msg):
                return "not_pending"
            if msg.get("access", "full") != access or msg.get("fingerprint", fp) != fp:
                return "not_pending"
            if "n" in msg and (type(msg["n"]) is not int or msg["n"] != n):
                return "not_pending"
            if not msg["accept"]:
                return None
            target = f"development:{fp}:{n}" if access == "development" else fp
            if msg.get("target", target) != target:
                return "not_pending"
        elif cmd == "devmode" and isinstance(msg.get("on"), bool):
            target = "on" if msg["on"] else "off"
        elif cmd in ("devmode_keys", "development_keys"):
            target = ""
        elif cmd in ("devmode_revoke", "development_revoke"):
            target = msg.get("fingerprint")
            if not isinstance(target, str) or not target:
                return "bad_request"
        elif cmd == "time_zone" and "set" in msg:
            target = msg["set"]
        elif cmd == "power" and msg.get("action") == "firmware_setup":
            target = "firmware_setup"
        elif cmd == "install_start":
            target = ("repair:" if msg.get("repair") else "install:") + str(msg.get("id", ""))
        else:
            return None
        if not self.authorize_system(msg, target):
            return "parent_required"
        if cmd == "devmode_pair" and self.devmode.pairer.pending is not pending:
            return "not_pending"
        return None

    def command(self, msg, client=None):
        denied = self.parental_check(msg)
        if denied:
            return {"ok": False, "error": denied}
        cmd = msg.get("cmd")
        if cmd == "install_status":
            self.installer.refresh()
            return {"ok": True, "installer": self.installer.wire()}
        if cmd == "install_start":
            if self.power:
                return {"ok": False, "error": "The console is already powering down."}
            return self.installer.start(msg)
        if cmd == "status":
            return {"ok": True, **self.state()}
        if cmd == "info":
            return {"ok": True, "versions": self.versions, "device": self.device_state(), **info.facts(self.run)}
        if cmd == "set_mode":
            mode = msg.get("mode")
            err = self.display.choose(msg.get("output"), mode if isinstance(mode, str) else None)
            if self.display.trial:
                trial = self.display.trial
                self.after(TRIAL_S, lambda: self.trial_due(trial))
            self.check_display_soon()
            return {"ok": False, "error": err} if err else {"ok": True}
        if cmd == "keep_mode":
            err = self.display.keep()
            return {"ok": False, "error": err} if err else {"ok": True}
        if cmd == "revert_mode":
            self.display.revert()
            self.check_display_soon()
            return {"ok": True}
        if cmd == "volume":
            step = msg.get("step")
            if not isinstance(step, int) or isinstance(step, bool):
                return {"ok": False, "error": "volume takes an integer step"}
            value = max(0, min(100, self.sound.want["volume"] + step * STEP))
            before = self.sound.want["volume"], self.sound.want["muted"]
            self.sound.change(volume=value)
            # A tick at the new level, if it moved.
            ticked = before != (self.sound.want["volume"], self.sound.want["muted"]) and self.sound.tick()
            return {"ok": True, "volume": self.sound.want["volume"], "ticked": ticked}
        if cmd == "mute":
            self.sound.change(muted=not self.sound.want["muted"])
            return {"ok": True, "muted": self.sound.want["muted"]}
        if cmd == "brightness":
            step = msg.get("step")
            percent = msg.get("percent")
            if step is not None:
                if not isinstance(step, int) or isinstance(step, bool):
                    return {"ok": False, "error": "brightness takes an integer step"}
                ok, err = self.backlight.step(step)
            elif percent is not None:
                if not isinstance(percent, int) or isinstance(percent, bool):
                    return {"ok": False, "error": "brightness takes an integer percent"}
                ok, err = self.backlight.set_percent(percent)
            else:
                return {"ok": False, "error": "brightness takes step or percent"}
            return {"ok": True, "percent": self.backlight.percent} if ok else {"ok": False, "error": err}
        if cmd == "stick_lights":
            ok, err = self.stick_lights.configure(
                enabled=msg.get("enabled"),
                color=msg.get("color"),
                brightness=msg.get("brightness"),
                step=msg.get("step"),
                mode=msg.get("mode"),
            )
            return {"ok": True, "stick_lights": self.stick_lights.wire()} if ok else {"ok": False, "error": err}
        if cmd == "set_screen_off":
            off = msg.get("seconds")
            if not screen_off_ok(off):
                return {"ok": False, "error": "seconds is 0 (never) or 10 to 86400"}
            d = self.settings.data["display"]
            d["screen_off_s"] = off
            self.settings.save()
            self.log("screen_off_set", off_s=off)
            return {"ok": True, "seconds": off}
        if cmd == "set_auto_sleep":
            off = msg.get("seconds")
            if not screen_off_ok(off):
                return {"ok": False, "error": "seconds is 0 (never) or 10 to 86400"}
            self.settings.data["power"]["sleep_s"] = off
            self.settings.save()
            self.log("auto_sleep_set", sleep_s=off)
            return {"ok": True, "seconds": off}
        if cmd == "set_auto_poweroff":
            off = msg.get("seconds")
            if not screen_off_ok(off):
                return {"ok": False, "error": "seconds is 0 (never) or 10 to 86400"}
            self.settings.data["power"]["poweroff_s"] = off
            self.settings.save()
            self.log("auto_poweroff_set", poweroff_s=off)
            return {"ok": True, "seconds": off}
        if cmd == "inhibit_idle":
            return self.inhibit_idle_cmd(msg, client=client)
        if cmd == "screen_power":
            on = msg.get("on")
            if not isinstance(on, bool):
                return {"ok": False, "error": "on is true or false"}
            if on and self.suspending():
                if self.power.get("checking"):
                    self._finish_resume(self.power.get("slept_s", 0.0), why="user_during_check")
                    return {"ok": True, "power": self.screen_power}
                return {"ok": False, "error": "suspending", "power": self.screen_power}
            if not on and self.sup_state in FRONT_STATES:
                return {"ok": False, "error": "a game is in front", "power": self.screen_power}
            err = self.set_screen_power(on, "asked")
            return {"ok": False, "error": err, "power": self.screen_power} if err else \
                {"ok": True, "power": self.screen_power}
        if cmd == "power":
            return self.power_start(msg.get("action"))
        if cmd == "wifi_scan":
            return {"ok": True, "scanning": self.network.scan()}
        if cmd == "wifi_join":
            pw = msg.get("password")
            n, err = self.network.join(msg.get("ssid"), pw if pw not in (None, "") else None)
            return {"ok": False, "error": err} if err else {"ok": True, "n": n}
        if cmd == "wifi_forget":
            n, err = self.network.forget(msg.get("ssid"))
            return {"ok": False, "error": err} if err else {"ok": True, "n": n}
        if cmd == "setup":
            return self.setup_cmd(msg)
        if cmd in ("devmode_keys", "development_keys"):
            return self.devmode.review(development=cmd == "development_keys")
        if cmd in ("devmode_revoke", "development_revoke"):
            return self.devmode.review(revoke=msg["fingerprint"], development=cmd == "development_revoke")
        if cmd == "devmode":
            on = msg.get("on")
            if on is None:
                self.devmode.read()
                return {"ok": True, "devmode": self.devmode.wire()}
            if not isinstance(on, bool):
                return {"ok": False, "error": "on is true or false"}
            ok, err = self.devmode.turn(on)
            return {"ok": True} if ok else {"ok": False, "error": err}
        if cmd == "devmode_pair":
            if not isinstance(msg.get("accept"), bool):
                return {"ok": False, "error": "accept is true or false"}
            ok, err = self.devmode.answer(msg["accept"])
            return {"ok": True} if ok else {"ok": False, "error": err}
        if cmd == "wifi_country":
            return self.country_cmd(msg)
        if cmd == "time_zone":
            return self.time_zone_cmd(msg)
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    def time_zone_cmd(self, msg):
        """The household's choice, or the state and the picker's list."""
        if "set" in msg:
            ok, err = self.tz.choose(msg.get("set"))
            return {"ok": True} if ok else {"ok": False, "error": err}
        return {"ok": True, "time_zone": self.tz.wire(), "zones": [list(z) for z in self.tz.list()]}

    def country_cmd(self, msg):
        """The Wi-Fi country: a pick, or the state and the picker's list."""
        if "set" in msg:
            ok, err = self.country.pick(msg.get("set"))
            return {"ok": True} if ok else {"ok": False, "error": err}
        return {"ok": True, "wifi_country": self.country.wire(),
                "countries": [list(c) for c in self.country.list()]}

    def accept(self):
        try:
            s, _ = self.listener.accept()
        except OSError:
            return
        c = Conn(s)
        self.clients.append(c)
        self.sel.register(s, selectors.EVENT_READ, ("client", c))
        self.send(c, {"event": "system", "t": time.monotonic(), **self.state()})

    def drop_client(self, c):
        if c in self.clients:
            self.clients.remove(c)
            try:
                self.sel.unregister(c.sock)
            except (KeyError, ValueError):
                pass
            c.close()
        if c in self.idle_socket_inhibits:
            reason = self.idle_socket_inhibits.pop(c)
            self.log("idle_inhibit_released", mode="socket", reason=reason, why="disconnect")
            self.publish()

    def client_io(self, c, mask):
        if c not in self.clients:
            return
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
                if c not in self.clients:  # send or publish dropped this connection
                    return
                # Never a Wi-Fi password: only that there was one.
                self.log("cmd", **{k: (bool(v) if k == "password" else v) for k, v in msg.items()
                                   if k not in ("t", "pin", "new_pin", "confirm_pin", "digits", "token")})
                try:
                    r = self.command(msg, client=c)
                except Exception as e:  # noqa: BLE001
                    # A bug in one command is that command's error, not the
                    # end of the service.
                    self.log("command_crashed", cmd=msg.get("cmd"), error=repr(e),
                             trace=traceback.format_exc()[-2000:])
                    r = {"ok": False, "error": "internal_error", "detail": repr(e)[:300]}
                r["reply_to"] = msg.get("cmd")
                if c not in self.clients:
                    return
                self.send(c, r)
                self.publish()

    # ── the loop ──
    def listen(self):
        path = self.args.listen
        try:
            os.remove(path)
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

    def start(self):
        self.listen()
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.versions = info.versions({"launcher": self.args.launcher_dir, "console": self.args.console_dir,
                                       "system": here}, self.args.runner_stamp, self.run)
        self.device = hardware.snapshot(self.profile, self.versions["model"], info.throttled(self.run) is not None)
        self.log("system_start", boot_id=os.environ.get("COUCHMIX_BOOT_ID"), pid=os.getpid(), versions=self.versions,
                 settings=self.settings.data, dry_run=self.args.power_dry_run)
        # The mode first: the launcher's unit waits for READY (Before=), so
        # its first frame is already in the right mode.
        self.display_poll()
        self.check_display_soon()
        self.backlight.refresh(apply_saved=True)
        self.battery.refresh()
        power, err = self.read_screen_power()
        self.stick_lights.suspended = self.screen_power == "off"
        self.stick_lights.refresh(apply_saved=True)
        self.log("output_power_read", outputs=power, error=err, power=self.screen_power)
        sd_notify("READY=1")
        if self.battery.enabled:
            self.after(handheld.BATTERY_EVERY_S, self.battery_poll)
        self.volkeys.open_all(self.sel)
        self.sound_poll()
        self.start_monitor()
        self.watch_drm()
        self.sel.register(self.wake_r, selectors.EVENT_READ, ("wake", None))
        self.devmode.read()
        self.sync_devmode()  # the record from the start, whatever the network
        self.network.start()
        self.country.start()
        self.tz.start()
        self.time_zone_poll()
        self.after(NETWORK_EVERY_S, self.network_poll)
        self.start_nm_monitor()
        if installer.live_release():
            self.after(5, self.poll_installer)
        self.sup_connect()

    def poll_installer(self):
        self.installer.refresh()
        self.publish()
        self.after(5, self.poll_installer)

    def step(self, max_wait=None):
        now = time.monotonic()
        wait = max(0.0, self.timers[0][0] - now) if self.timers else 1.0
        if max_wait is not None:
            wait = min(wait, max_wait)
        for key, mask in self.sel.select(wait):
            kind, obj = key.data
            if kind == "listen":
                self.accept()
            elif kind == "client":
                self.client_io(obj, mask)
            elif kind == "sup":
                self.sup_io(mask)
            elif kind == "monitor":
                self.monitor_io(obj)
            elif kind == "nm_monitor":
                self.nm_monitor_io(obj)
            elif kind == "wake":
                self.woken()
            elif kind == "volkey":
                self.volkeys.handle_read(obj, self.sel)
            elif kind == "dev":
                try:
                    obj(mask)  # pairing's listener and connections, and the mDNS publisher's output
                except Exception as e:  # noqa: BLE001
                    self.log("error", error=repr(e), trace=traceback.format_exc()[-2000:])
        now = time.monotonic()
        if not (self.power and self.power["action"] == "suspend"):
            slept = self.boot_offset() - self.last_boot_offset
            if slept >= 1.0:
                self._finish_resume(slept, why="external")
        while self.timers and self.timers[0][0] <= now:
            _, _, fn = heapq.heappop(self.timers)
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                self.log("error", error=repr(e), trace=traceback.format_exc()[-2000:])

    def request_stop(self, *_):
        self.running = False
        self.net_changed()

    def run_forever(self):
        try:
            self.start()
            while self.running:
                self.step()
        finally:
            self.close()

    def close(self):
        self.running = False
        for c in list(self.clients):
            self.drop_client(c)
        self.sup_lost()
        if self.monitor:
            self.monitor.kill()
            self.monitor.wait()
        if self.nm_monitor:
            self.nm_monitor.kill()
            self.nm_monitor.wait()
            self.nm_monitor.stdout.close()
        self.network.stop()
        self.devmode.close()
        self.announcer.close()  # the record withdrawn
        self.country.stop()
        self.tz.stop()
        if self.listener:
            self.listener.close()
            try:
                os.remove(self.args.listen)
            except OSError:
                pass
        self.settings.flush()
        self.volkeys.close(self.sel)
        self.sel.close()
        for fd in (self.wake_r, self.wake_w):
            os.close(fd)
        self.log_f.close()


def send(path, line, follow=0.0):
    """--send: one command, printing the reply (and events for --follow s)."""
    msg = json.loads(line)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(path)
    s.sendall((json.dumps(msg) + "\n").encode())
    f = s.makefile("rb")
    s.settimeout(10)
    replied = False
    deadline = None
    while True:
        try:
            raw = f.readline()
        except (socket.timeout, OSError):
            break
        if not raw:
            break
        got = json.loads(raw)
        if got.get("reply_to") == msg.get("cmd"):
            print(json.dumps(got, indent=2))
            replied = True
            if not follow:
                break
            deadline = time.monotonic() + follow
            s.settimeout(follow)
        elif replied and follow:
            print(json.dumps(got, indent=2))
        if deadline and time.monotonic() >= deadline:
            break
    return 0 if replied else 1


def default_runtime_dir(env=None, uid=None):
    """Prefer XDG_RUNTIME_DIR, then /run/user/<uid> when owned by <uid>,
    falling back to /tmp."""
    env = os.environ if env is None else env
    uid = os.getuid() if uid is None else uid
    rt = env.get("XDG_RUNTIME_DIR")
    if rt:
        return rt
    run_user = f"/run/user/{uid}"
    try:
        st = os.stat(run_user)
        if stat.S_ISDIR(st.st_mode) and st.st_uid == uid:
            return run_user
    except OSError:
        pass
    return "/tmp"


def main(argv=None):
    rt = default_runtime_dir()
    home = os.path.expanduser("~")
    ab = os.path.isdir("/opt/couchmix/console")
    code_dir = lambda name: f"/opt/couchmix/{name}" if ab else os.path.join(home, f"couchmix-{name}")
    native = "/opt/couchmix/lib" if ab else os.path.join(home, "couchmix", "lib")
    p = argparse.ArgumentParser(prog="couchmix_system", description=__doc__.split("\n")[0])
    p.add_argument("--listen", default=os.path.join(rt, "couchmix-system.sock"))
    p.add_argument("--socket", default=os.getenv("COUCHMIX_SOCKET", os.path.join(rt, "couchmix.sock")),
                   help="the supervisor's")
    p.add_argument("--results", default=os.path.join(home, "couchmix", "results"))
    p.add_argument("--settings", default=os.path.join(home, "couchmix", "settings.json"))
    p.add_argument("--wlr-randr", default="wlr-randr", help="the wlr-randr command")
    p.add_argument("--wlopm", default="wlopm", help="the wlopm command, to turn the outputs off and on")
    p.add_argument("--drm", default="/sys/class/drm", help="where the DRM connectors are, to notice hotplugs")
    p.add_argument("--power-supply", default="/sys/class/power_supply", help="where battery sysfs entries live")
    p.add_argument("--rtc-dir", default="/sys/class/rtc/rtc0", help="where RTC wakealarm sysfs entries live")
    p.add_argument("--proc-interrupts", default="/proc/interrupts",
                   help="where interrupt counts live (to distinguish user wakeups from spurious SoC wakes)")
    p.add_argument("--backlight", default="/sys/class/backlight", help="where internal panel backlight sysfs entries live")
    p.add_argument("--leds", default="/sys/class/leds", help="where LED class sysfs entries live (for stick lights)")
    p.add_argument("--input-dir", default="/dev/input", help="where evdev nodes live (for handheld volume keys)")
    p.add_argument("--sys-input", default="/sys/class/input", help="where evdev sysfs capabilities live")
    p.add_argument("--nmcli", default="nmcli", help="the nmcli command, for Wi-Fi (NetworkManager)")
    p.add_argument("--way-back", default=os.path.join(rt, "couchmix-system-way-back.json"),
                   help="a way back to the network in use after a failed join, kept here while the service "
                        "restarts (network.py)")
    p.add_argument("--setup-marker", default=os.path.join(home, "couchmix", "first-setup"),
                   help="while this file is there the launcher runs the first-time setup")
    p.add_argument("--iw", default=wificountry.IW, help="the iw command, for the Wi-Fi country (wificountry.py)")
    p.add_argument("--boot-cmdline", default=wificountry.BOOT_CMDLINE,
                   help="the boot config (cmdline.txt, with fallback to /boot/armbianEnv.txt) where the Wi-Fi country is kept")
    p.add_argument("--time-zone-marker", default=os.path.join(home, "couchmix", "time-zone-auto"),
                   help="while this file is there the time zone was never chosen, and it's looked up once "
                        "the console is online (timezone.py)")
    p.add_argument("--time-zone-how", default=os.path.join(home, "couchmix", "time-zone.json"),
                   help="how the time zone in use was set (looked up or chosen), kept for Settings")
    p.add_argument("--timedatectl", default=timezone.TIMEDATECTL, help="the timedatectl command")
    p.add_argument("--kernel-cmdline", default="/proc/cmdline",
                   help="its video= mode is checked against the TV's EDID (see edid.py)")
    p.add_argument("--devmode-port", type=int, default=devmode.PORT,
                   help="developer mode's pairing listens here while it's on (and the mDNS record says so)")
    p.add_argument("--devmode-keys", help="authorized_keys file used for pairing")
    p.add_argument("--devmode-host-key", default=devmode.HOST_KEY,
                   help="sshd's ed25519 host key, which pairing hands the computer to pin")
    p.add_argument("--machine-id", default="/data/system/console-id" if ab else "/etc/machine-id", help="what the console's id is made from (info.py)")
    p.add_argument("--devmode-root", default="/", help="where developer mode's files are (a test harness's own)")
    p.add_argument("--devmode-helper", default=devmode.HELPER,
                   help="the root helper, installed (it's there: developer mode is available)")
    p.add_argument("--mdns-publish", default=None,
                   help="what publishes the console's mDNS record (announce.py), taking avahi-publish's arguments "
                        "(default: mdns.py, through avahi-daemon's D-Bus)")
    p.add_argument("--power-dry-run", action="store_true",
                   help="Restart and Shut down only ask logind whether they could")
    p.add_argument("--launcher-dir", default=code_dir("launcher"))
    p.add_argument("--console-dir", default=code_dir("console"))
    p.add_argument("--runner-stamp", default=os.path.join(native, "couchmix-shim.stamp"),
                   help="source hash recorded when building the native runner helpers, shown in About")
    p.add_argument("--send", metavar="JSON", help="send one command to a running service and print the reply")
    p.add_argument("--follow", type=float, default=0.0, help="with --send: print events for this long too")
    args = p.parse_args(argv)
    if args.send:
        return send(args.listen, args.send, args.follow)
    svc = Service(args)
    signal.signal(signal.SIGTERM, svc.request_stop)
    svc.run_forever()
    return 0
