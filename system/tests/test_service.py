#!/usr/bin/env python3
"""couchmix-system over its socket, with a fake compositor, fake PipeWire,
a fake supervisor and a fake mDNS announcer: the state on connect, volume
and mute, a display mode tried and kept, a TV plugged in, power with and
without a game in front, the screen turned off and on, settings across a
restart, and the console's identity and the record it announces.
Standard library only."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from couchmix_system import devmode, display, network, service  # noqa: E402
from couchmix_system.service import Service  # noqa: E402
from test_display import FakeRandr, FakeScanout  # noqa: E402
from test_edid import CMDLINE, TV_720P, sharp_with_the_kernels_mode  # noqa: E402
from test_sound import BT, HDMI0, HDMI1, FakeAudio  # noqa: E402


class Lines:
    """A JSON-lines client: what came in, and waiting for it."""

    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        for _ in range(200):
            try:
                self.sock.connect(path)
                break
            except OSError:
                time.sleep(0.01)
        self.cv = threading.Condition()
        self.msgs = []
        self.mark = 0  # where the messages stood when the last command went
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        buf = b""
        while True:
            try:
                data = self.sock.recv(65536)
            except OSError:
                return
            if not data:
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                with self.cv:
                    self.msgs.append(json.loads(line))
                    self.cv.notify_all()

    def send(self, msg):
        with self.cv:
            self.mark = len(self.msgs)
        self.sock.sendall((json.dumps(msg) + "\n").encode())

    def wait(self, pred, timeout=5.0, since=0):
        deadline = time.monotonic() + timeout
        with self.cv:
            while True:
                for m in self.msgs[since:]:
                    if pred(m):
                        return m
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.cv.wait(left)

    def call(self, cmd, **kw):
        n = len(self.msgs)
        self.send({"cmd": cmd, **kw})
        return self.wait(lambda m: m.get("reply_to") == cmd, since=n)

    def state(self, pred, timeout=5.0):
        """The first system event since the last command that pred
        accepts: it may have come in before its reply."""
        return self.wait(lambda m: m.get("event") == "system" and pred(m), timeout, since=self.mark)

    def close(self):
        self.sock.close()


class FakeSupervisor:
    """status, and quit: the game "saves" and exits after a moment (unless
    hang), then it's idle."""

    def __init__(self, path, state="idle", hang=False, status_delay=0.0, quit_s=0.3, within_s=None,
                 status_gate=None):
        self.state, self.hang = state, hang
        self.status_delay = status_delay  # a slow status reply, with a download event before it
        self.status_gate = status_gate
        self.status_seen = threading.Event()
        self.quit_s = quit_s  # how long the game takes to go
        self.within_s = within_s  # what the quit reply says it can take
        self.cmds = []
        self.authorizations = []
        self.authorize = lambda msg: True  # controls off
        self.locks = []
        self.sleep_request = None
        self.conns = []
        self.idle_at = None
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(4)
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            self.conns.append(c)
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    def say(self, msg):
        for c in list(self.conns):
            try:
                c.sendall((json.dumps(msg) + "\n").encode())
            except OSError:
                pass

    def serve(self, c):
        try:
            f = c.makefile("rb")
            for line in f:
                msg = json.loads(line)
                self.cmds.append(msg["cmd"])
                if msg["cmd"] == "status":
                    if self.status_delay or self.status_gate is not None:
                        self.say({"event": "download", "id": "g2", "state": "downloading"})
                        self.status_seen.set()
                        if self.status_gate is not None:
                            self.status_gate.wait(5.0)
                        if self.status_delay:
                            time.sleep(self.status_delay)
                    else:
                        self.status_seen.set()
                    reply = {"ok": True, "state": self.state}
                elif msg["cmd"] == "quit" and self.state != "idle":
                    reply = {"ok": True, **({"within_s": self.within_s} if self.within_s is not None else {})}
                    if not self.hang:
                        threading.Timer(self.quit_s, self.quit_done).start()
                elif msg["cmd"] == "parental_authorize_system":
                    self.authorizations.append(msg)
                    reply = {"ok": self.authorize(msg)}
                elif msg["cmd"] == "parental_lock":
                    self.locks.append(msg["reason"])
                    if "sleep_request" in msg:
                        self.sleep_request = msg["sleep_request"]
                        continue  # the test controls when the lock finishes
                    reply = {"ok": True}
                else:
                    reply = {"ok": False, "error": "no game"}
                c.sendall((json.dumps({**reply, "reply_to": msg["cmd"]}) + "\n").encode())
        except OSError:
            return
        finally:
            c.close()

    def quit_done(self):
        self.say({"event": "saved", "game": "g1"})
        self.say({"event": "terminated", "game": "g1", "reason": "quit"})
        self.state = "idle"
        self.idle_at = time.monotonic()
        self.say({"event": "state", "state": "idle"})

    def close(self):
        if self.status_gate is not None:
            self.status_gate.set()
        self.srv.shutdown(socket.SHUT_RDWR)
        self.srv.close()
        for c in self.conns:
            c.close()


MACHINE_ID = "0123456789abcdef0123456789abcdef"
CONSOLE_ID = "21a43c32dcb2"  # info.console_id's, for MACHINE_ID


class FakeAnnouncer:
    """announce.Announcer, pretended: each (id, state) it was told that
    differs from the one before, what its wire() says (host: avahi's name),
    and how often it was closed."""

    def __init__(self, host="couchmix.local"):
        self.updates = []
        self.host = host
        self.closed = 0

    def update(self, console_id, state):
        if not self.updates or self.updates[-1] != (console_id, state):
            self.updates.append((console_id, state))

    def wire(self):
        return {"advertised": self.host is not None, "name": "Couchmix 21a4", "host": self.host, "error": None}

    def close(self):
        self.closed += 1


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sys-")
        self.drm = os.path.join(self.tmp, "drm")
        self.connector("connected", b"samsung")
        self.randr = FakeRandr("samsung-4k30")
        self.audio = FakeAudio([HDMI0, HDMI1], default=HDMI1.name)
        self.ran = []  # (when, args) of every command the service ran
        self.replies = {}
        self.power = {"HDMI-A-1": "on"}  # what the fake wlopm has
        self.wlopm_fails = ()  # its operations that fail ("--on", "--off")
        self.nmcli = None  # NetworkManager, through the sim's pretend nmcli
        self.sup = None
        self.announcer = FakeAnnouncer()
        with open(os.path.join(self.tmp, "machine-id"), "w") as f:
            f.write(MACHINE_ID + "\n")
        # Quicker than for real, so the tests don't wait.
        self.patch(service, "DRM_EVERY_S", 0.05)
        self.patch(service, "HOTPLUG_CHECKS_S", (0.05, 0.3))
        self.patch(service, "SOUND_SETTLE_S", 0.05)
        self.patch(service, "MONITOR_RETRY_S", (0.1, 0.2))

    def patch(self, mod, name, value):
        old = getattr(mod, name)
        setattr(mod, name, value)
        self.addCleanup(setattr, mod, name, old)

    def connector(self, status, edid):
        d = os.path.join(self.drm, "card1-HDMI-A-1")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "status"), "w") as f:
            f.write(status + "\n")
        with open(os.path.join(d, "edid"), "wb") as f:
            f.write(edid)

    def run_cmd(self, args, **kw):
        self.ran.append((time.monotonic(), list(args)))
        if args[0] == "wlopm" and "wlopm" not in self.replies:
            return self.fake_wlopm(args)
        if args[0] == "nmcli" and self.nmcli:
            return self.nmcli.run(args)
        rc, out, err = self.replies.get(args[0], (0, "", ""))
        if rc is None:
            raise FileNotFoundError(args[0])
        return subprocess.CompletedProcess(args, rc, out, err)

    def fake_wlopm(self, args):
        """wlopm over self.power: {output: "on" | "off"}, or None when it
        isn't installed."""
        if self.power is None:
            raise FileNotFoundError(args[0])
        if len(args) == 1:
            return subprocess.CompletedProcess(args, 0, "".join(f"{k} {v}\n" for k, v in self.power.items()), "")
        op, name = args[1:]
        if op in self.wlopm_fails:
            return subprocess.CompletedProcess(args, 1, "", "ERROR: failed to set power mode\n")
        if name == "*":
            for k in self.power:
                self.power[k] = op[2:]
            return subprocess.CompletedProcess(args, 0, "", "")
        if name not in self.power:
            return subprocess.CompletedProcess(args, 1, "", f"ERROR: output {name} not found\n")
        self.power[name] = op[2:]
        return subprocess.CompletedProcess(args, 0, "", "")

    def wlopm_calls(self):
        return [a[1:] for _, a in self.ran if a[0] == "wlopm"]

    def args(self, dry_run=True):
        return types.SimpleNamespace(
            listen=os.path.join(self.tmp, "system.sock"), socket=os.path.join(self.tmp, "sup.sock"),
            results=self.tmp, settings=os.path.join(self.tmp, "settings.json"), wlr_randr="wlr-randr", wlopm="wlopm",
            drm=self.drm, kernel_cmdline=self.cmdline_path(), power_dry_run=dry_run,
            launcher_dir=os.path.join(self.tmp, "launcher"), nmcli="nmcli",
            devmode_keys=os.path.join(self.tmp, ".ssh", "authorized_keys"),
            devmode_root=self.tmp, devmode_helper=os.path.join(self.tmp, "no-helper"), devmode_groups=[],
            setup_marker=os.path.join(self.tmp, "first-setup"), machine_id=os.path.join(self.tmp, "machine-id"),
            console_dir=os.path.join(self.tmp, "console"), runner_stamp=os.path.join(self.tmp, "stamp"))

    def cmdline_path(self):
        return os.path.join(self.tmp, "cmdline")

    def start(self, dry_run=True, sup_state=None, hang=False, status_delay=0.0, **sup):
        if sup_state and not self.sup:
            self.sup = FakeSupervisor(os.path.join(self.tmp, "sup.sock"), sup_state, hang, status_delay, **sup)
            self.addCleanup(self.sup.close)
        self.svc = Service(self.args(dry_run), randr=self.randr, audio=self.audio, run=self.run_cmd,
                           announcer=self.announcer)
        self.svc.start()
        self.thread = threading.Thread(target=self.loop, args=(self.svc,), daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        self.c = Lines(self.svc.args.listen)
        self.addCleanup(self.c.close)
        self.c.wait(lambda m: m.get("event") == "system")  # the state on connect
        return self.c

    def loop(self, svc):
        while svc.running:
            svc.step(0.02)

    def stop(self):
        if self.svc.running:
            self.svc.running = False
            self.thread.join(5)
            self.svc.close()

    def logged(self, kind):
        self.svc.log_f.flush()  # its thread writes the lines a moment after they're logged
        with open(os.path.join(self.tmp, "system.jsonl")) as f:
            return [r for r in map(json.loads, f) if r["kind"] == kind]

    def eventually(self, fn, timeout=3.0):
        """fn's answer once it's true: the loop publishes (and tells the
        announcer) just after a command's reply."""
        deadline = time.monotonic() + timeout
        while True:
            got = fn()
            if got or time.monotonic() > deadline:
                return got
            time.sleep(0.01)

    def systemctl(self):
        """Power's: not developer mode's look at whether SSH is up."""
        return [(t, a) for t, a in self.ran if a[0] == "systemctl" and a[1:2] != ["is-active"]]


class Basics(Base):
    def test_a_stalled_card_doesnt_hold_the_loop(self):
        """The Pi's SD card held one append for 3 to 9.5 s under a big
        synced write: the loop logs every command, and
        answers it regardless."""
        c = self.start()
        card = threading.Event()
        self.addCleanup(card.set)  # before the service closes
        real = self.svc.log_f.append
        self.svc.log_f.append = lambda line: (card.wait(5), real(line))
        t = time.monotonic()
        for _ in range(3):
            self.assertTrue((c.call("status") or {}).get("ok"))
        self.assertLess(time.monotonic() - t, 1.0, "the loop waited for the card")
        card.set()
        self.assertEqual(len([r for r in self.logged("cmd") if r["cmd"] == "status"]), 3)

    def test_the_state_on_connect(self):
        c = self.start()
        first = c.wait(lambda m: m.get("event") == "system")
        out = first["display"]["outputs"][0]
        self.assertEqual((out["name"], out["mode"]["id"], out["rule"]), ("HDMI-A-1", "1920x1080@60000", "1080p60"))
        self.assertEqual(first["sound"], {"volume": 80, "muted": False, "step": 5,
                                          "output_kind": "display",
                                          "output": "Built-in Audio Digital Stereo (HDMI)", "error": None})
        self.assertIs(first["device"]["audio"]["bluetooth"], self.svc.profile["audio"]["bluetooth"])
        self.assertEqual(first["device"], c.call("info")["device"])
        self.assertIn(first["device"]["arch"], ("amd64", "arm64"))
        self.assertIn("power_button_names", first["device"]["power"])
        self.assertIsNone(first["power"])
        self.assertEqual(self.audio.default, HDMI0.name, "the HDMI port the TV is on")
        self.assertEqual(c.call("status")["display"], first["display"])

    def test_volume_and_mute(self):
        c = self.start()
        r = c.call("volume", step=1)
        self.assertEqual((r["volume"], r["ticked"]), (85, True))
        self.assertEqual(self.audio.played[-1][0], HDMI0.name, "a tick at the new level")
        self.assertTrue(c.state(lambda m: m["sound"]["volume"] == 85, timeout=1) or c.call("status"))
        self.assertEqual(self.audio.levels[57], [85, False])
        self.assertTrue(c.call("mute")["muted"])
        self.assertEqual(self.audio.levels[57], [85, True])
        self.assertEqual(c.call("volume", step=-1)["volume"], 80)
        self.assertEqual(self.audio.levels[57], [80, False])
        n = len(self.audio.played)
        self.assertEqual(c.call("mute")["muted"], True)
        self.assertEqual(c.call("mute")["muted"], False)
        self.assertEqual(len(self.audio.played), n, "mute and unmute don't tick")
        self.audio.playing = 0
        time.sleep(0.15)
        self.assertEqual(c.call("volume", step=-14)["volume"], 10)
        self.assertEqual(len(self.audio.played), n + 1)
        self.audio.playing = 0
        time.sleep(0.15)
        self.assertEqual(c.call("volume", step=0)["ticked"], False, "nothing moved, so no tick")
        self.assertFalse(c.call("volume", step="up")["ok"])
        self.svc.settings.flush()
        with open(self.svc.args.settings) as f:
            self.assertEqual(json.load(f)["sound"], {"volume": 10, "muted": False,
                                                    "bluetooth": {"volume": 50, "muted": False}})

    def test_info(self):
        c = self.start()
        r = c.call("info")
        self.assertTrue(r["ok"])
        self.assertEqual(set(r["versions"]), {"runner", "launcher", "console", "system", "model", "os", "kernel", "labwc"})
        self.assertEqual(set(r) - {"ok", "reply_to", "versions"}, {"device", "uptime_s", "temperature_c", "throttled"})

    def test_send_from_the_command_line(self):
        import contextlib
        import io
        self.start()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = service.send(self.svc.args.listen, '{"cmd": "volume", "step": -1}')
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue())["volume"], 75)

    def test_odd_input_is_answered_and_survived(self):
        c = self.start()
        c.sock.sendall(b"not json\n[1, 2]\n")
        self.assertEqual(c.call("nope")["error"], "unknown command 'nope'")
        self.assertFalse(c.call("power", action="explode")["ok"])
        self.assertFalse(c.call("set_mode", mode=["x"])["ok"])
        self.assertTrue(c.call("status")["ok"])


class Display(Base):
    def test_a_mode_tried_then_kept(self):
        c = self.start()
        self.assertTrue(c.call("set_mode", mode="1280x720@60000")["ok"])
        m = c.state(lambda m: m["display"]["trial"] is not None, timeout=1) or c.call("status")
        self.assertEqual(m["display"]["trial"]["mode"]["id"], "1280x720@60000")
        self.assertEqual(self.randr.outs[0].current.key, "1280x720@60000")
        self.assertTrue(c.call("keep_mode")["ok"])
        st = c.call("status")["display"]
        self.assertIsNone(st["trial"])
        self.assertEqual(st["outputs"][0]["override"]["id"], "1280x720@60000")

    def test_a_trial_goes_back_by_itself(self):
        self.patch(display, "TRIAL_S", 0.3)
        self.patch(service, "TRIAL_S", 0.3)
        c = self.start()
        self.assertTrue(c.call("set_mode", mode="1920x1080@50000")["ok"])
        trial = c.state(lambda m: m["display"]["trial"] is not None)
        self.assertIsNotNone(trial)
        # Several startup snapshots can report the old mode before the trial begins.
        back = c.wait(lambda m: m.get("event") == "system" and m["display"]["trial"] is None,
                      since=c.msgs.index(trial) + 1, timeout=3)
        self.assertIsNotNone(back)
        self.assertEqual(back["display"]["outputs"][0]["mode"]["id"], "1920x1080@60000")
        self.assertEqual([r["why"] for r in self.logged("mode_reverted")], ["timeout"])

    def test_a_tv_plugged_in(self):
        c = self.start()
        c.wait(lambda m: m.get("event") == "system")
        self.randr.plug("lg-1080p")
        self.randr.outs[0].current = display.Mode(1280, 720, 60000)
        self.connector("connected", b"lg")
        got = c.state(lambda m: m["display"]["outputs"][0]["display"].startswith("Goldstar")
                      and m["display"]["outputs"][0]["mode"]["id"] == "1920x1080@60000", timeout=3)
        self.assertTrue(got, self.logged("mode_set"))
        self.assertTrue(self.logged("hotplug"))

    def test_a_720p_tv_isnt_put_in_the_kernels_1080p60(self):
        """The kernel command line's video= mode, made up for a TV without
        it: the service reads /proc/cmdline and the EDID in sysfs itself."""
        with open(self.cmdline_path(), "w") as f:
            f.write(CMDLINE + "\n")
        self.connector("connected", TV_720P)
        self.randr = sharp_with_the_kernels_mode()
        first = self.start().wait(lambda m: m.get("event") == "system")
        out = first["display"]["outputs"][0]
        self.assertEqual(out["mode"]["id"], "1280x720@60000")
        self.assertNotIn("1920x1080@60001", [m["id"] for m in out["modes"]])

    def test_settings_survive_a_restart(self):
        c = self.start()
        c.call("volume", step=-9)
        c.call("set_mode", mode="1280x720@50000")
        c.call("keep_mode")
        self.stop()
        self.audio = FakeAudio([HDMI0, HDMI1], default=HDMI1.name)  # PipeWire restarted too
        self.randr.outs[0].current = self.randr.outs[0].preferred
        c = self.start()
        first = c.wait(lambda m: m.get("event") == "system")
        self.assertEqual(first["sound"]["volume"], 35)
        self.assertEqual(self.audio.levels[57], [35, False])
        self.assertEqual(first["display"]["outputs"][0]["mode"]["id"], "1280x720@50000")

    def test_a_corrupt_settings_file_starts_on_the_defaults(self):
        """The load logs what was wrong with the file, so the log has to be
        ready before the settings are read."""
        with open(self.args().settings, "w") as f:
            f.write("{not json")
        first = self.start().wait(lambda m: m.get("event") == "system")
        self.assertEqual(first["sound"]["volume"], 80)
        self.assertTrue(self.logged("settings_unreadable"))


class ScanoutRecovery(Base):
    def setUp(self):
        super().setUp()
        self.patch(service, "DISPLAY_SETTLE_S", 0.05)

    def arm_oversized_plane(self):
        # Let the initial healthy display check finish before the event under test.
        time.sleep(0.15)
        probe = FakeScanout({"HDMI-A-1": {
            "connector": 35, "crtc": 94, "plane": 83, "fb": 686,
            "mode": [1920, 1080], "destination": [0, 0, 3840, 2160],
        }})
        self.svc.display.scanout = probe
        self.randr.on_recreate = lambda output: probe.observations.update({output.name: None})

    def wait_for_recovery(self):
        deadline = time.monotonic() + 3
        while not self.logged("scanout_recovery") and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.randr.recreates, ["HDMI-A-1"])
        self.assertTrue(self.logged("scanout_recovery")[0]["ok"])

    def test_resume_checks_the_physical_plane_without_waiting_for_the_poll(self):
        self.start(sup_state="paused")
        self.arm_oversized_plane()
        self.sup.say({"event": "state", "state": "running"})
        self.wait_for_recovery()

    def test_screen_wake_checks_the_physical_plane(self):
        client = self.start(sup_state="paused")
        self.assertTrue(client.call("screen_power", on=False)["ok"])
        self.arm_oversized_plane()
        self.assertTrue(client.call("screen_power", on=True)["ok"])
        self.wait_for_recovery()


class Sound(Base):
    def test_volume_and_mute_during_bluetooth_handoff(self):
        profile = service.load_profile()
        profile["audio"]["bluetooth"] = True
        self.patch(service, "load_profile", lambda: profile)
        self.audio = FakeAudio([HDMI0, BT], default=BT.name)
        c = self.start()
        self.assertEqual(c.call("status")["sound"]["volume"], 50)
        self.assertTrue(c.call("mute")["muted"])

        # Bluetooth vanishes before the next monitor refresh. The player
        # mutes HDMI, whose own saved state was unmuted.
        self.audio.sinks.remove(BT)
        del self.audio.levels[BT.id]
        self.assertTrue(c.call("mute")["muted"])
        self.assertEqual(self.audio.levels[HDMI0.id], [80, True])
        self.assertEqual(self.audio.default, HDMI0.name)

        # Conversely the first press after connection uses the 50% bucket.
        self.audio.levels[BT.id] = [100, False]
        self.audio.sinks.append(BT)
        self.assertEqual(c.call("volume", step=-1)["volume"], 45)
        self.assertEqual(self.audio.levels[BT.id], [45, False])
        self.assertEqual(self.audio.levels[HDMI0.id], [80, True])
        self.audio.sinks.remove(BT)
        del self.audio.levels[BT.id]
        self.assertEqual(c.call("volume", step=-1)["volume"], 75)
        self.assertEqual(self.audio.levels[HDMI0.id], [75, False])
        self.assertTrue(self.svc.settings.flush())
        with open(self.svc.args.settings) as f:
            self.assertEqual(json.load(f)["sound"], {"volume": 75, "muted": False,
                                                    "bluetooth": {"volume": 45, "muted": False}})

    def test_pipewire_restarting_is_noticed(self):
        """pw-dump --monitor ends when PipeWire goes: the service looks
        again, and puts the volume back on the new sink."""
        procs = []

        def monitor():
            p = subprocess.Popen([sys.executable, "-c", "print('[]', flush=True)"], stdout=subprocess.PIPE)
            procs.append(p)
            return p
        self.audio.monitor = monitor
        self.start()
        self.assertEqual(self.audio.levels[57], [80, False])
        self.audio.restart()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and (self.audio.levels[157] != [80, False] or len(procs) < 2):
            time.sleep(0.05)
        self.assertEqual(self.audio.levels[157], [80, False])
        self.assertGreaterEqual(len(procs), 2, "the monitor was started again")
        self.assertTrue(self.logged("pipewire_monitor_ended"))


class Screen(Base):
    """The screen-off setting, and the outputs off and on
    through wlopm."""

    def test_the_setting_and_its_state(self):
        c = self.start()
        first = c.wait(lambda m: m.get("event") == "system")
        self.assertEqual(first["display"]["screen"], {"off_s": 300, "power": "on"})
        r = c.call("set_screen_off", seconds=60)
        self.assertEqual((r["ok"], r["seconds"]), (True, 60))
        self.assertTrue(c.state(lambda m: m["display"]["screen"] == {"off_s": 60, "power": "on"}))
        self.assertTrue(c.call("set_screen_off", seconds=0)["ok"], "never")
        for bad in ({"seconds": 5}, {"seconds": 86401}, {"seconds": True}, {"seconds": "900"}, {}):
            self.assertFalse(c.call("set_screen_off", **bad)["ok"], bad)
        self.assertEqual(c.call("status")["display"]["screen"]["off_s"], 0)
        self.svc.settings.flush()
        with open(self.svc.args.settings) as f:
            saved = json.load(f)["display"]
        self.assertEqual(saved["screen_off_s"], 0)

    def test_off_and_on(self):
        c = self.start()
        r = c.call("screen_power", on=False)
        self.assertEqual((r["ok"], r["power"]), (True, "off"))
        self.assertEqual(self.power, {"HDMI-A-1": "off"})
        self.assertTrue(c.state(lambda m: m["display"]["screen"]["power"] == "off"))
        self.assertTrue(c.call("screen_power", on=True)["ok"])
        self.assertEqual(self.power, {"HDMI-A-1": "on"})
        self.assertEqual(self.wlopm_calls(), [[], ["--off", "HDMI-A-1"], ["--on", "HDMI-A-1"]])
        self.assertFalse(c.call("screen_power")["ok"])
        logged = self.logged("output_power")
        self.assertEqual([(r["on"], r["outputs"], r["ok"], r["why"]) for r in logged],
                         [(False, ["HDMI-A-1"], True, "asked"), (True, ["HDMI-A-1"], True, "asked")])
        self.assertIsInstance(logged[0]["took_ms"], int)

    def test_no_wlopm(self):
        self.power = None
        c = self.start()
        self.assertEqual(c.call("status")["display"]["screen"]["power"], "on", "assumed on")
        r = c.call("screen_power", on=False)
        self.assertEqual((r["ok"], r["error"], r["power"]), (False, "wlopm isn't installed", "on"))
        self.assertEqual(self.logged("output_power")[0]["error"], "wlopm isn't installed")

    def test_wlopm_refusing(self):
        self.replies["wlopm"] = (1, "", "")
        c = self.start()
        r = c.call("screen_power", on=False)
        self.assertEqual((r["ok"], r["error"]), (False, "wlopm exited with 1"))

    def test_an_on_that_fails_says_its_still_off(self):
        """What the launcher asks again on: the
        reply says the power as wlopm reads it after the failure."""
        c = self.start()
        self.assertTrue(c.call("screen_power", on=False)["ok"])
        self.wlopm_fails = ("--on",)
        r = c.call("screen_power", on=True)
        self.assertEqual((r["ok"], r["power"]), (False, "off"))
        self.assertIn("failed to set power mode", r["error"])
        self.wlopm_fails = ()
        self.assertEqual(c.call("screen_power", on=True)["power"], "on")

    def test_left_off_by_an_earlier_run(self):
        self.power = {"HDMI-A-1": "off", "HDMI-A-2": "on"}
        c = self.start()
        self.assertEqual(c.call("status")["display"]["screen"]["power"], "off")
        self.assertEqual(self.logged("output_power_read")[0]["outputs"], {"HDMI-A-1": False, "HDMI-A-2": True})
        self.assertEqual(self.power["HDMI-A-1"], "off", "nothing turns it on by itself")

    def test_a_game_coming_to_the_front_turns_it_on(self):
        c = self.start(sup_state="idle")
        time.sleep(0.2)  # the status reply
        c.call("screen_power", on=False)
        self.sup.say({"event": "state", "state": "paused"})
        time.sleep(0.2)
        self.assertEqual(self.power["HDMI-A-1"], "off", "a suspended game isn't in front")
        self.sup.say({"event": "state", "state": "launching"})
        self.assertTrue(c.wait(lambda m: m.get("event") == "system" and m["display"]["screen"]["power"] == "on",
                               since=c.mark))
        self.assertEqual(self.power["HDMI-A-1"], "on")
        self.assertEqual(self.logged("output_power")[-1]["why"], "game")
        r = c.call("screen_power", on=False)
        self.assertEqual((r["ok"], r["error"]), (False, "a game is in front"))
        self.assertEqual(self.power["HDMI-A-1"], "on")

    def test_a_game_running_at_start_turns_it_on(self):
        self.power = {"HDMI-A-1": "off"}
        c = self.start(sup_state="running")
        self.assertTrue(c.wait(lambda m: m.get("event") == "system" and m["display"]["screen"]["power"] == "on"))
        self.assertEqual(self.power["HDMI-A-1"], "on")

    def test_hotplug_refreshes_output_power(self):
        """Hotplugging a TV while screen_power was off re-reads wlopm so
        screen.power matches the new output."""
        self.randr.outs = []
        self.power = {}
        self.connector("disconnected", b"")
        c = self.start()
        c.wait(lambda m: m.get("event") == "system")
        self.assertTrue(c.call("screen_power", on=False)["ok"])
        self.assertEqual(c.call("status")["display"]["screen"]["power"], "off")
        self.randr.plug("lg-1080p")
        self.power = {"HDMI-A-1": "on"}
        self.connector("connected", b"lg")
        got = c.state(lambda m: bool(m["display"]["outputs"]) and m["display"]["screen"]["power"] == "on",
                      timeout=3)
        self.assertTrue(got, self.logged("output_power_read"))


class Network(Base):
    """Wi-Fi over the socket: the state, a join that falls
    back, and no password in the log. network.py's own tests have the rest
    (test_network.py)."""

    def setUp(self):
        super().setUp()
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), "sim"))
        import fake_nmcli
        w = dict(fake_nmcli.WORLD, join_s=0)
        self.nmcli = fake_nmcli.Fake(w, sleep=lambda s: None)
        self.patch(network, "CHECK_S", 0.5)

    def test_the_state_and_a_join_that_falls_back(self):
        c = self.start()
        st = c.state(lambda m: m["network"]["available"])["network"]
        self.assertEqual((st["wifi"]["ssid"], st["connectivity"]), ("Couchmix Home", "full"))
        self.assertEqual(st["networks"][0]["ssid"], "Couchmix Home")
        r = c.call("wifi_join", ssid="Upstairs", password="not it, sorry")
        self.assertTrue(r["ok"], r)
        n = r["n"]
        done = c.state(lambda m: (m["network"]["job"] or {}).get("n") == n
                       and m["network"]["job"]["state"] == "done", timeout=10)["network"]["job"]
        self.assertEqual((done["result"], done["error"], done["back_to"]),
                         ("fell_back", "wrong_password", "Couchmix Home"))
        self.assertEqual(c.call("wifi_join", ssid="Upstairs", password="short")["error"], "bad_password")
        self.svc.log_f.flush()
        with open(os.path.join(self.tmp, "system.jsonl")) as f:
            text = f.read()
        self.assertNotIn("not it, sorry", text)
        cmd = next(r for r in self.logged("cmd") if r.get("cmd") == "wifi_join")
        self.assertIs(cmd["password"], True, "only that there was one")

    def test_scan_and_forget(self):
        c = self.start()
        self.assertTrue(c.call("wifi_scan")["scanning"])
        self.assertFalse(c.call("wifi_scan")["scanning"], "not again so soon")
        n = c.call("wifi_forget", ssid="Couchmix Home")["n"]
        job = c.state(lambda m: (m["network"]["job"] or {}).get("n") == n
                      and m["network"]["job"]["state"] == "done", timeout=10)["network"]["job"]
        self.assertEqual(job["result"], "forgotten")
        self.assertEqual(c.call("status")["network"]["saved"], [])

    def test_the_setup_marker(self):
        c = self.start()
        self.assertFalse(c.state(lambda m: True)["setup"]["wanted"])
        self.assertTrue(c.call("setup", run=True)["wanted"])
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "first-setup")))
        self.assertTrue(c.state(lambda m: m["setup"]["wanted"]))
        self.assertFalse(c.call("setup", done=True)["wanted"])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "first-setup")))


class Identity(Base):
    """Who the console is (the state's identity) and the mDNS record it
    keeps up (announce.py's, faked here): its id from the machine-id, the
    name avahi has, and the record's state following the setup's marker."""

    def test_the_identity(self):
        c = self.start()
        ident = c.call("status")["identity"]
        self.assertEqual(ident["id"], CONSOLE_ID)
        self.assertEqual(ident["name"], "couchmix.local")
        self.assertIsInstance(ident["addresses"], list)
        self.assertNotIn(MACHINE_ID, json.dumps(c.call("status")), "never the machine-id itself")

    def test_avahis_name_and_the_networks_addresses(self):
        self.announcer.host = "couchmix-2.local."
        self.start()
        real = self.svc.network.wire
        self.svc.network.wire = lambda: {**real(), "addresses": ["192.168.1.20", "fd00::20"]}
        ident = self.c.call("status")["identity"]
        self.assertEqual((ident["name"], ident["addresses"]), ("couchmix-2.local", ["192.168.1.20", "fd00::20"]))

    def test_no_name_from_avahi_yet(self):
        self.announcer.host = None
        self.start()
        self.assertEqual(self.c.call("status")["identity"]["name"], f"{socket.gethostname().split('.')[0]}.local")

    def test_no_machine_id_yet(self):
        os.remove(os.path.join(self.tmp, "machine-id"))
        self.start()
        self.assertIsNone(self.c.call("status")["identity"]["id"])
        self.assertEqual(self.announcer.updates, [(None, "off")])
        with open(os.path.join(self.tmp, "machine-id"), "w") as f:
            f.write(MACHINE_ID + "\n")  # systemd made it as the first boot went on
        self.assertEqual(self.c.call("status")["identity"]["id"], CONSOLE_ID)
        self.assertTrue(self.eventually(lambda: self.announcer.updates[-1] == (CONSOLE_ID, "off")))

    def test_the_record_follows_the_setup(self):
        with open(os.path.join(self.tmp, "first-setup"), "w") as f:
            f.write("image\n")
        c = self.start()
        self.assertEqual(self.announcer.updates, [(CONSOLE_ID, "setup")], "from the start")
        c.call("setup", done=True)
        self.assertTrue(self.eventually(lambda: self.announcer.updates == [(CONSOLE_ID, "setup"), (CONSOLE_ID, "off")]),
                        self.announcer.updates)
        c.call("setup", run=True)
        self.assertTrue(self.eventually(lambda: self.announcer.updates[-1] == (CONSOLE_ID, "setup")))

    def test_closed_with_the_service(self):
        self.start()
        self.stop()
        self.assertEqual(self.announcer.closed, 1)

    def test_pairing_requires_a_pending_request_and_boolean_answer(self):
        c = self.start()
        self.assertEqual(c.call("devmode_pair", accept="yes")["error"], "accept is true or false")
        self.assertEqual(c.call("devmode_pair", accept=True)["error"], "not_pending")


class MakeAnnouncer(Base):
    def test_service_configures_the_publisher(self):
        args = self.args()
        args.mdns_publish = "/usr/bin/avahi-publish --x"
        svc = Service(args, randr=self.randr, audio=self.audio, run=self.run_cmd)
        self.addCleanup(svc.close)
        self.assertEqual(svc.announcer.publish, ["/usr/bin/avahi-publish", "--x"])
        self.assertEqual(svc.announcer.port, devmode.PORT)
        self.assertIs(svc.announcer.sel, svc.sel)
        self.assertEqual(svc.announcer.changed, svc.net_changed)


class ParentAuthorization(Base):
    def test_permissions_fail_closed_when_supervisor_is_unavailable(self):
        c = self.start()
        self.assertEqual(c.call("time_zone", set="Asia/Tokyo", token="offline")["error"], "parent_required")
        self.assertEqual(c.call("devmode", on=True)["error"], "parent_required")
        self.assertEqual(c.call("power", action="firmware_setup")["error"], "parent_required")
        self.assertTrue(c.call("time_zone")["ok"])
        self.assertTrue(c.call("wifi_scan")["ok"])
        self.assertTrue(c.call("devmode")["ok"])
        self.assertTrue(c.call("power", action="reboot")["ok"])

    def test_check_protected_actions_against_their_actual_targets(self):
        c = self.start(sup_state="idle")
        self.sup.authorize = lambda m: False
        for cmd, args, target in (
            ("devmode", {"on": True}, "on"),
            ("devmode", {"on": False}, "off"),
            ("power", {"action": "firmware_setup"}, "firmware_setup"),
            ("time_zone", {"set": "Asia/Tokyo"}, "Asia/Tokyo"),
            ("install_start", {"id": "disk", "target": "/dev/test"}, "install:disk"),
            ("install_start", {"id": "disk", "repair": True}, "repair:disk"),
        ):
            reply = c.call(cmd, **args, token="private-token", pin="00001234", authorized=True, parental=False)
            self.assertEqual(reply["error"], "parent_required")
            self.assertEqual(self.sup.authorizations[-1],
                             {"cmd": "parental_authorize_system", "action": cmd,
                              "target": target, "token": "private-token"})
        self.assertFalse(self.systemctl())
        log = json.dumps(self.logged("cmd"))
        self.assertNotIn("private-token", log)
        self.assertNotIn("00001234", log)
        self.assertNotIn("private-token", json.dumps(c.msgs))
        self.assertTrue(c.call("wifi_scan")["ok"])
        self.assertTrue(c.call("screen_power", on=False)["ok"])
        self.assertEqual(self.eventually(lambda: self.sup.locks), ["screen_off"])
        self.assertEqual(len(self.sup.authorizations), 6)


class Power(Base):
    def wait_for_power_call(self):
        # "going" reaches clients before pending settings are flushed and logind is called.
        calls = self.eventually(self.systemctl)
        self.assertEqual(len(calls), 1)
        return calls[0]

    def test_no_game_dry_run(self):
        self.replies["busctl"] = (0, 's "yes"\n', "")
        c = self.start(dry_run=True)
        self.assertTrue(c.call("power", action="reboot")["ok"])
        done = c.state(lambda m: (m["power"] or {}).get("state") == "dry_run")
        self.assertEqual(done["power"], {"action": "reboot", "state": "dry_run",
                                         "detail": "logind answers yes to CanReboot"})
        self.assertEqual(self.systemctl(), [])
        busctl = [a for _, a in self.ran if a[0] == "busctl"]
        self.assertEqual(busctl[0][-1], "CanReboot")
        self.assertTrue(c.call("power", action="poweroff")["ok"], "it can be asked again")

    def test_a_running_game_is_quit_and_saved_first(self):
        c = self.start(dry_run=False, sup_state="running")
        time.sleep(0.2)  # the status reply
        self.assertTrue(c.call("power", action="reboot")["ok"])
        quitting = c.wait(lambda m: m.get("event") == "system" and (m["power"] or {}).get("state") == "quitting")
        self.assertTrue(quitting)
        going = c.state(lambda m: (m["power"] or {}).get("state") == "going")
        self.assertTrue(going)
        self.assertEqual(self.sup.cmds.count("quit"), 1)
        called_at, command = self.wait_for_power_call()
        self.assertEqual(command, ["systemctl", "--no-ask-password", "reboot"])
        self.assertGreaterEqual(called_at, self.sup.idle_at, "logind after the game was gone")
        self.assertEqual(self.logged("power_go")[0]["why"], "game_quit")
        self.assertFalse(c.call("power", action="poweroff")["ok"], "one at a time")

    def test_suspend_waits_for_lock_then_playtest_save(self):
        c = self.start(dry_run=False, sup_state="paused")
        self.svc.profile["power"]["can_suspend"] = True
        self.assertTrue(c.call("screen_power", on=False)["ok"])
        self.assertTrue(c.call("power", action="suspend")["ok"])
        n = self.eventually(lambda: self.sup.sleep_request)
        self.assertTrue(n)
        # Even an idle event, or a late reply to a different lock, must not
        # advance this request. The service still answers clients meanwhile.
        self.sup.say({"event": "state", "state": "idle"})
        self.sup.say({"reply_to": "parental_lock", "ok": True, "sleep_request": n - 1, "wait_for_idle": False})
        self.sup.say({"reply_to": "quit", "ok": False, "error": "no game"})
        self.sup.say({"event": "state", "state": "running"})
        self.assertTrue(self.eventually(lambda: self.svc.sup_state == "running"))
        self.assertEqual(c.call("status")["power"]["state"], "quitting")
        self.assertEqual(self.power["HDMI-A-1"], "off", "late game events must not wake a suspending display")
        self.sup.say({"reply_to": "parental_lock", "ok": True, "sleep_request": n, "wait_for_idle": True})
        self.sup.say({"event": "state", "state": "paused"})
        self.assertTrue(self.eventually(lambda: self.svc.sup_state == "paused"))
        self.assertFalse(self.systemctl())
        self.sup.quit_done()
        when, cmd = self.wait_for_power_call()
        self.assertEqual(cmd, ["systemctl", "--no-ask-password", "suspend"])
        self.assertGreaterEqual(when, self.sup.idle_at)
        self.assertNotIn("quit", self.sup.cmds)

    def test_suspend_deadline_applies_even_if_lock_reply_missing(self):
        self.patch(service, "QUIT_WAIT_S", 0.25)
        c = self.start(dry_run=False, sup_state="idle")
        self.svc.profile["power"]["can_suspend"] = True
        started = time.monotonic()
        self.assertTrue(c.call("power", action="suspend")["ok"])
        when, cmd = self.wait_for_power_call()
        self.assertEqual(cmd, ["systemctl", "--no-ask-password", "suspend"])
        self.assertGreaterEqual(when - started, 0.25)
        self.assertEqual(self.logged("power_go")[0]["why"], "sleep_lock_timeout")

    def test_late_quit_reply_cannot_extend_sleep_deadline(self):
        self.patch(service, "QUIT_WAIT_S", 0.4)
        c = self.start(dry_run=False, sup_state="running")
        self.svc.profile["power"]["can_suspend"] = True
        started = time.monotonic()
        self.assertTrue(c.call("power", action="suspend")["ok"])
        n = self.eventually(lambda: self.sup.sleep_request)
        self.assertTrue(n)
        self.sup.say({"reply_to": "parental_lock", "ok": True, "sleep_request": n, "wait_for_idle": True})
        self.sup.say({"reply_to": "quit", "ok": True, "within_s": 60})
        when, cmd = self.wait_for_power_call()
        self.assertEqual(cmd, ["systemctl", "--no-ask-password", "suspend"])
        self.assertGreaterEqual(when - started, 0.4)
        self.assertEqual(self.logged("power_go")[0]["why"], "quit_timeout")

    def test_a_game_that_wont_quit_doesnt_stop_it(self):
        self.patch(service, "QUIT_WAIT_S", 0.4)
        c = self.start(dry_run=False, sup_state="paused", hang=True)
        time.sleep(0.2)
        c.call("power", action="poweroff")
        self.assertTrue(c.state(lambda m: (m["power"] or {}).get("state") == "going", timeout=3))
        self.assertEqual(self.wait_for_power_call()[1], ["systemctl", "--no-ask-password", "poweroff"])
        self.assertEqual(self.logged("power_go")[0]["why"], "quit_timeout")

    def test_a_quit_that_waits_for_a_load(self):
        """The supervisor says the quit may take a while (a game mid-load,
        which it lets finish): power waits that long, plus a margin."""
        self.patch(service, "QUIT_WAIT_S", 0.3)
        self.patch(service, "QUIT_MARGIN_S", 0.3)
        c = self.start(dry_run=False, sup_state="running", quit_s=1.0, within_s=1.2)
        time.sleep(0.2)
        t0 = time.monotonic()
        c.call("power", action="reboot")
        self.assertTrue(c.state(lambda m: (m["power"] or {}).get("state") == "going", timeout=5))
        self.assertEqual(self.logged("power_go")[0]["why"], "game_quit")
        self.assertGreaterEqual(self.wait_for_power_call()[0], self.sup.idle_at, "logind after the game was gone")
        self.assertEqual(self.logged("power_quit_wait")[0]["within_s"], 1.2)
        self.assertGreater(self.sup.idle_at - t0, 0.9)

    def test_but_not_for_ever(self):
        self.patch(service, "QUIT_WAIT_S", 0.3)
        self.patch(service, "QUIT_MARGIN_S", 0.3)
        self.patch(service, "QUIT_WAIT_MAX_S", 1.0)
        c = self.start(dry_run=False, sup_state="running", hang=True, within_s=30.0)
        time.sleep(0.2)
        t0 = time.monotonic()
        c.call("power", action="poweroff")
        self.assertTrue(c.state(lambda m: (m["power"] or {}).get("state") == "going", timeout=5))
        self.assertEqual(self.logged("power_go")[0]["why"], "quit_timeout")
        elapsed = self.wait_for_power_call()[0] - t0
        self.assertTrue(0.9 <= elapsed <= 1.6, elapsed)
        self.assertEqual(self.logged("power_quit_wait")[0]["wait_s"], 1.0)

    def test_a_game_is_quit_before_the_supervisors_status_is_back(self):
        """Asked straight after this service (or the supervisor) started:
        what's in front isn't known yet, and a download event that comes
        first isn't an answer. The game is asked to quit anyway."""
        gate = threading.Event()
        c = self.start(dry_run=False, sup_state="running", status_gate=gate)
        self.assertTrue(self.sup.status_seen.wait(3.0))
        self.assertTrue(c.call("power", action="reboot")["ok"])
        gate.set()
        self.assertTrue(c.state(lambda m: (m["power"] or {}).get("state") == "going", timeout=3))
        self.assertEqual(self.sup.cmds, ["status", "quit"])
        self.assertGreaterEqual(self.wait_for_power_call()[0], self.sup.idle_at, "logind after the game was gone")
        self.assertEqual(self.logged("power_go")[0]["why"], "game_quit")

    def test_nothing_in_front_before_the_status_is_back(self):
        gate = threading.Event()
        c = self.start(dry_run=False, sup_state="idle", status_gate=gate)
        self.assertTrue(self.sup.status_seen.wait(3.0))
        self.assertTrue(c.call("power", action="poweroff")["ok"])
        gate.set()
        self.assertTrue(c.state(lambda m: (m["power"] or {}).get("state") == "going", timeout=3))
        self.assertTrue(self.eventually(lambda: len(self.sup.cmds) >= 2))
        self.assertEqual(self.sup.cmds, ["status", "quit"])
        self.assertNotEqual(self.logged("power_go")[0]["why"], "quit_timeout", "the status said idle")

    def test_logind_says_no(self):
        self.replies["systemctl"] = (1, "", "Call to Reboot failed: Access denied\n")
        c = self.start(dry_run=False)
        c.call("power", action="reboot")
        failed = c.state(lambda m: (m["power"] or {}).get("state") == "failed")
        self.assertEqual(failed["power"]["detail"], "Call to Reboot failed: Access denied")

    def test_firmware_setup_dry_run(self):
        self.replies["busctl"] = (0, 's "yes"\n', "")
        c = self.start(dry_run=True, sup_state="idle")
        self.assertTrue(c.call("power", action="firmware_setup")["ok"])
        done = c.state(lambda m: (m["power"] or {}).get("state") == "dry_run")
        self.assertEqual(done["power"], {"action": "firmware_setup", "state": "dry_run",
                                         "detail": "logind answers yes to CanRebootToFirmwareSetup"})
        self.assertEqual(self.systemctl(), [])

    def test_firmware_setup_passes_flag(self):
        c = self.start(dry_run=False, sup_state="idle")
        self.assertTrue(c.call("power", action="firmware_setup")["ok"])
        self.assertTrue(c.state(lambda m: (m["power"] or {}).get("state") == "going"))
        self.assertEqual(self.wait_for_power_call()[1],
                         ["systemctl", "--no-ask-password", "reboot", "--firmware-setup"])


class LogFile(unittest.TestCase):
    def test_system_jsonl_rotates_by_size(self):
        tmp = tempfile.mkdtemp(prefix="logrot-")
        path = os.path.join(tmp, "system.jsonl")
        log = service.JsonLog(path, max_bytes=600)
        for i in range(100):
            log.write_line(json.dumps({"t": i, "kind": "x", "pad": "p" * 20}) + "\n")
        log.close()
        with open(path) as f:
            now = [json.loads(line) for line in f]
        with open(path + ".1") as f:
            before = [json.loads(line) for line in f]
        self.assertLessEqual(os.path.getsize(path), 600)
        self.assertLessEqual(os.path.getsize(path + ".1"), 600)
        self.assertEqual(now[-1]["t"], 99)
        self.assertEqual(before[-1]["t"] + 1, now[0]["t"], "no line lost at the rotation")
        # Opened again, it counts what's there.
        log = service.JsonLog(path, max_bytes=600)
        log.write_line(json.dumps({"t": 100, "kind": "x", "pad": "p" * 400}) + "\n")
        log.close()
        self.assertLessEqual(os.path.getsize(path), 600)


class Hardening(Base):
    def test_failed_reply_stops_the_rest_of_the_batch(self):
        svc = Service(self.args(), randr=self.randr, audio=self.audio, run=self.run_cmd, announcer=self.announcer)
        self.addCleanup(svc.close)
        server, peer = socket.socketpair()
        conn = service.Conn(server)
        svc.clients.append(conn)
        with peer:
            peer.sendall(b'{"cmd":"status"}\n{"cmd":"inhibit_idle","reason":"download"}\n')
            peer.shutdown(socket.SHUT_RD)
            svc.client_io(conn, service.selectors.EVENT_READ)
        self.assertNotIn(conn, svc.clients)
        self.assertNotIn(conn, svc.idle_socket_inhibits)

    def test_socket_mode_is_0600_even_under_permissive_umask(self):
        import stat
        old = os.umask(0)
        try:
            self.start()
        finally:
            os.umask(old)
        mode = stat.S_IMODE(os.stat(self.svc.args.listen).st_mode)
        self.assertEqual(mode, 0o600)

    def test_default_runtime_dir_prefers_xdg_then_owned_run_user_over_tmp(self):
        from unittest import mock
        uid = os.getuid()
        self.assertEqual(service.default_runtime_dir({"XDG_RUNTIME_DIR": "/custom/rt"}, uid), "/custom/rt")
        with mock.patch("os.stat") as mstat:
            mstat.return_value = os.stat_result((0o040700, 1, 1, 1, uid, uid, 0, 0, 0, 0))
            self.assertEqual(service.default_runtime_dir({}, uid), f"/run/user/{uid}")
            mstat.return_value = os.stat_result((0o040700, 1, 1, 1, uid + 1, uid + 1, 0, 0, 0, 0))
            self.assertEqual(service.default_runtime_dir({}, uid), "/tmp")
            mstat.side_effect = FileNotFoundError
            self.assertEqual(service.default_runtime_dir({}, uid), "/tmp")

    def test_sigterm_stops_loop_cleanly_and_finishes_close(self):
        import signal
        sock_path = os.path.join(self.tmp, "system.sock")
        sup_path = os.path.join(self.tmp, "sup.sock")
        settings_path = os.path.join(self.tmp, "settings.json")
        proc = subprocess.Popen(
            [sys.executable, "-m", "couchmix_system",
             "--listen", sock_path,
             "--socket", sup_path,
             "--results", self.tmp,
             "--settings", settings_path,
             "--wlr-randr", "/nonexistent-wlr-randr",
             "--wlopm", "/nonexistent-wlopm",
             "--drm", self.drm,
             "--nmcli", "/nonexistent-nmcli",
             "--way-back", os.path.join(self.tmp, "way-back.json"),
             "--iw", "/nonexistent-iw",
             "--boot-cmdline", os.path.join(self.tmp, "no-cmdline"),
             "--timedatectl", "/nonexistent-timedatectl",
             "--devmode-root", self.tmp,
             "--devmode-keys", os.path.join(self.tmp, "authorized_keys"),
             "--devmode-helper", os.path.join(self.tmp, "no-helper")],
            env={**os.environ, "PYTHONPATH": os.path.dirname(HERE)},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        deadline = time.monotonic() + 5
        while not os.path.exists(sock_path):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        proc.send_signal(signal.SIGTERM)
        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=5)
        proc.stdout.close()
        err = proc.stderr.read()
        proc.stderr.close()
        self.assertEqual(rc, 0, err)
        self.assertFalse(os.path.exists(sock_path), "close() finished and removed system.sock")

    def test_deploy_sh_rejects_invalid_host_arguments(self):
        deploy = os.path.join(os.path.dirname(HERE), "deploy.sh")
        for bad in ("-oProxyCommand=id", "--help", "pi@-oProxyCommand=id", "-pi@host", "pi@host -oProxyCommand=id",
                    "pi@host\nid", "@host", "pi@", "a@b@c", "host..bad", ".bad", "foo:bar"):
            r = subprocess.run(["sh", deploy, bad], capture_output=True, text=True)
            self.assertEqual(r.returncode, 2, (bad, r.stderr))


if __name__ == "__main__":
    unittest.main()
