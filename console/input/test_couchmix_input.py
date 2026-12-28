#!/usr/bin/env python3
"""Tests for couchmix_input.py.

Most need only Python: the slot and button logic, the silence watchdog with
pretend sensor nodes, and the service's protocol against a pretend
supervisor and a client on real Unix sockets, with pads put in by hand. From
console/, anywhere:

    python3 input/test_couchmix_input.py

UinputTest runs the real service (SDL through ctypes) against a uinput
Xbox 360 pad, and SensorMemoryTest streams a uinput motion sensor through
the silence watchdog. They need libSDL2, python3-evdev and a writable
/dev/uinput, so they're skipped elsewhere. In the sim, from console/, in a
container with a /dev of its own:

    docker run --rm -u root --privileged -v "$PWD":/console -w /console couchmix-sim \\
      sh -c 'groupadd -f input && python3 input/test_couchmix_input.py'

Every uinput device they make has TAG, unique to the run, in its name, so
it can't be taken for anyone else's: the Docker VM's /sys/class/input is
every container's. Such a container has no udev and its /dev isn't a
devtmpfs, so nothing makes a node for a device made after it started:
DevMirror makes them, for this run's devices alone. With /dev bound in
(-v /dev:/dev, the Docker VM's devtmpfs) the kernel makes them, and the
tests see everyone's devices.
"""

import collections
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import couchmix_input as ci  # noqa: E402

TAG = f"cmx-input-{os.getpid()}"  # in the name of every uinput device made here


def dev_fstype():
    """What /dev is mounted as here: devtmpfs, or a container's tmpfs."""
    try:
        with open("/proc/self/mountinfo") as f:
            for line in f:
                parts = line.split()
                if parts[4] == "/dev":
                    return parts[parts.index("-") + 1]
    except (OSError, ValueError, IndexError):
        pass
    return None


class DevMirror(threading.Thread):
    """udev's part, in a container with a /dev of its own: /dev/input/eventN
    for this run's devices (TAG in their names) as they come, gone as they
    go, and no node for anything else, such as what the container's /dev
    was given of the Docker VM's at the start."""

    def __init__(self):
        super().__init__(daemon=True, name="dev-mirror")
        self.halt = threading.Event()
        self.doubted = {}  # eventN -> looks it's been seen as not ours


    def run(self):
        while not self.halt.wait(0.01):
            self.sync()

    def sync(self):
        want, unsure = {}, set()  # eventN -> its device number if it's ours, else None
        for n in os.listdir("/sys/class/input"):
            if not n.startswith("event"):
                continue
            try:
                with open(f"/sys/class/input/{n}/device/name") as f:
                    name = f.read()
                with open(f"/sys/class/input/{n}/dev") as f:
                    major, minor = f.read().strip().split(":")
            except (OSError, ValueError):  # coming or going: left as it is till the next look
                unsure.add(n)
                continue
            want[n] = os.makedev(int(major), int(minor)) if TAG in name else None
        for n in os.listdir("/dev/input"):
            path = f"/dev/input/{n}"
            try:
                if not n.startswith("event") or n in unsure or os.stat(path).st_rdev == want.get(n):
                    self.doubted.pop(n, None)
                    continue
                # Three looks running: a device being made is in sysfs a
                # moment before its /sys/class/input link.
                self.doubted[n] = self.doubted.get(n, 0) + 1
                if self.doubted[n] >= 3:
                    os.remove(path)
                    del self.doubted[n]
            except OSError:
                pass
        for n, dev in want.items():
            if dev is not None:
                try:
                    os.mknod(f"/dev/input/{n}", 0o660 | 0o020000, dev)
                except FileExistsError:
                    pass

    def stop(self):
        self.halt.set()
        self.join(1)
        for n in os.listdir("/dev/input"):
            if n.startswith("event"):
                try:
                    os.remove(f"/dev/input/{n}")
                except OSError:
                    pass


MIRROR = None


def setUpModule():
    global MIRROR
    if (sys.platform.startswith("linux") and os.geteuid() == 0 and os.path.exists("/dev/uinput")
            and dev_fstype() not in (None, "devtmpfs")):
        os.makedirs("/dev/input", exist_ok=True)
        MIRROR = DevMirror()
        MIRROR.sync()
        MIRROR.start()


def tearDownModule():
    if MIRROR:
        MIRROR.stop()


class Keys(unittest.TestCase):
    def test_like_the_runner(self):
        self.assertEqual(ci.clean_key("E4:17:D8:C5:97:08"), "e4:17:d8:c5:97:08")
        self.assertEqual(ci.clean_key("usb-0000:01:00.0-1/input0"), "usb-0000:01:00.0-1/input0")
        self.assertEqual(ci.clean_key("a b,c=d\x7f"), "a_b_c_d_")
        self.assertEqual(len(ci.clean_key("x" * 100)), 63)


class Layouts(unittest.TestCase):
    def test_from_sdls_type_then_the_vendor(self):
        cases = [((5, 0), "nintendo"), ((13, 0), "nintendo"), ((0, 0x057E), "nintendo"),
                 ((4, 0), "playstation"), ((7, 0x054C), "playstation"), ((0, 0x054C), "playstation"),
                 ((1, 0x045E), "xbox"), ((2, 0), "xbox"), ((0, 0x2DC8), "generic"), ((0, 0), "generic"),
                 # The type wins: a Switch Pro Controller made by someone else.
                 ((5, 0x2DC8), "nintendo")]
        for (ctype, vendor), want in cases:
            self.assertEqual(ci.layout_of(ctype, vendor), want, (ctype, vendor))
        self.assertEqual(ci.layout_of(0, 0x2020, 0x3001, "AYN Odin3 Gamepad"), "nintendo")
        self.assertEqual(ci.layout_of(0, 0x2020, 0x3001, "AYN Odin2 Gamepad"), "generic")
        self.assertEqual(ci.layout_of(0, 0x2020, 0x3001, "Other Serial Pad"), "generic")

    def test_a_nintendo_pads_face_buttons_follow_its_labels(self):
        nin = ci.Pad(1, None, "k", None, "Pro Controller", 5, True, "nintendo").buttons
        self.assertEqual([nin[b] for b in range(4)], ["back", "confirm", "y", "x"],
                         "SDL's A, B, X, Y are the bottom, right, left and top buttons")
        for layout in ("xbox", "playstation", "generic"):
            pos = ci.Pad(1, None, "k", None, "Pad", 5, True, layout).buttons
            self.assertEqual([pos[b] for b in range(4)], ["confirm", "back", "x", "y"], layout)
        self.assertEqual({b: a for b, a in nin.items() if b > 3}, {b: a for b, a in ci.BUTTONS.items() if b > 3})

    def test_switch_pro_with_legacy_sdl_face_bindings_on_rock(self):
        sdl = object.__new__(ci.SDL)
        binds = [types.SimpleNamespace(type=1, a=1), types.SimpleNamespace(type=1, a=0)]
        sdl.lib = types.SimpleNamespace(SDL_GameControllerGetBindForButton=lambda gc, b: binds[b])
        identity = {"vendor": "057e", "product": "2009", "version": "8000",
                    "name": "Nintendo Switch Pro Controller"}
        p = ci.Pad(1, None, "k", "event4", "Pro Controller", 12, True, "nintendo")
        with patch.object(ci, "read_sys", lambda path: identity[os.path.basename(path)]):
            p.swap_ab = sdl.switch_ab_reversed(p.gc, p.node)
            self.assertEqual([p.buttons[p.position(b)] for b in (0, 1, 3, 2)],
                             ["confirm", "back", "x", "y"])
            binds.reverse()
            self.assertFalse(sdl.switch_ab_reversed(p.gc, p.node))
            binds.reverse()
            identity["version"] = "0001"
            self.assertFalse(sdl.switch_ab_reversed(p.gc, p.node))

    def test_reports_in_what_was_read(self):
        ev = ci.EVENT.pack
        data = ev(0, 0, 1, 304, 1) + ev(0, 0, 0, 0, 0) + ev(0, 0, 3, 0, 900) + ev(0, 0, 0, 0, 0)
        self.assertEqual(ci.syn_reports(data), 2)
        self.assertEqual(ci.syn_reports(data[:-3]), 1, "a part event isn't one")
        self.assertEqual(ci.syn_reports(ev(0, 0, 0, 2, 0)), 0, "SYN_MT_REPORT isn't a report")


class Leds(unittest.TestCase):
    """Player LEDs in a pretend sysfs, named as the drivers name them."""

    def pad(self, names, lit=()):
        root = tempfile.mkdtemp()
        base = os.path.join(root, "event5", "device", "device", "leds")
        for name in names:
            os.makedirs(os.path.join(base, name))
            with open(os.path.join(base, name, "brightness"), "w") as f:
                f.write("1\n" if name in lit else "0\n")
        return root, base

    def lit(self, base):
        out = []
        for name in sorted(os.listdir(base)):
            with open(os.path.join(base, name, "brightness")) as f:
                if f.read().strip() != "0":
                    out.append(name.split(":", 3)[-1])
        return out

    def test_a_pro_controllers_home_led_isnt_a_player_led(self):
        # hid-nintendo: four green player LEDs, and Home as blue:player-5.
        dev = "0005:057E:2009.0003"
        names = [f"{dev}:green:player-{i}" for i in range(1, 5)] + [f"{dev}:blue:player-5"]
        root, base = self.pad(names, lit=[f"{dev}:green:player-1"])
        for slot, want in [(0, ["green:player-1"]), (2, ["green:player-3"]), (3, ["green:player-4"])]:
            self.assertTrue(ci.set_pad_leds("event5", slot, root=root))
            self.assertEqual(self.lit(base), want, slot)

    def test_a_dualsense_shows_players_as_a_ps5_does(self):
        dev = "0005:054C:0CE6.0004"
        root, base = self.pad([f"{dev}:white:player-{i}" for i in range(1, 6)])
        self.assertTrue(ci.set_pad_leds("event5", 1, root=root))
        self.assertEqual(self.lit(base), ["white:player-2", "white:player-4"])

    def test_unassigned_pads_lose_player_lights_but_keep_the_home_light(self):
        dev = "0005:057E:2009.0003"
        names = [f"{dev}:green:player-{i}" for i in range(1, 5)] + [f"{dev}:blue:player-5"]
        root, base = self.pad(names, lit=[names[1], names[-1]])
        self.assertTrue(ci.set_pad_leds("event5", None, root=root))
        self.assertEqual(self.lit(base), ["blue:player-5"])

        colors = [f"0005:054C:05C4.0002:{c}" for c in ("red", "green", "blue")]
        root, base = self.pad(colors, lit=colors)
        self.assertTrue(ci.set_pad_leds("event5", None, root=root))
        self.assertEqual(self.lit(base), [])

    def test_only_a_change_is_written(self):
        dev = "0005:057E:2009.0003"
        root, base = self.pad([f"{dev}:green:player-{i}" for i in range(1, 5)], lit=[f"{dev}:green:player-1"])
        writes = []
        real = ci.write_sys
        ci.write_sys = lambda path, value: writes.append((os.path.basename(os.path.dirname(path)), value)) \
            or real(path, value)
        try:
            self.assertTrue(ci.set_pad_leds("event5", 0, root=root))
            self.assertEqual(writes, [], "player 1's LED is lit already")
            self.assertTrue(ci.set_pad_leds("event5", 1, root=root))
            self.assertEqual(writes, [(f"{dev}:green:player-1", 0), (f"{dev}:green:player-2", 1)])
        finally:
            ci.write_sys = real


class Inotify(unittest.TestCase):
    def test_only_event_nodes_count(self):
        r, w = os.pipe()
        os.set_blocking(r, False)

        def ev(mask, name):
            name = name.encode() + b"\0" * (16 - len(name))
            return struct.pack("iIII", 1, mask, 0, len(name)) + name

        os.write(w, ev(ci.IN_ATTRIB, "js0") + ev(ci.IN_CREATE, "event7") + ev(ci.IN_DELETE, "by-id"))
        self.assertEqual(ci.inotify_changes(r), ci.IN_CREATE)
        self.assertEqual(ci.inotify_changes(r), 0)
        os.close(r)
        os.close(w)


class SlotsTest(unittest.TestCase):
    def test_connection_order_and_lowest_free(self):
        s = ci.Slots()
        self.assertEqual([s.assign(k) for k in "abcd"], [0, 1, 2, 3])
        self.assertIsNone(s.assign("e"), "four slots")
        self.assertEqual(s.assign("c"), 2, "a known pad keeps its slot")
        self.assertTrue(s.release("b"))
        self.assertFalse(s.release("b"))
        self.assertEqual(s.assign("e"), 1)
        self.assertEqual(s.wire(), {"0": "a", "1": "e", "2": "c", "3": "d"})

    def test_adopt_keeps_their_numbers_for_pads_still_here(self):
        s = ci.Slots()
        for k in "ab":
            s.assign(k)
        # The game moved b to 2 and gave c 1; d left during the game; e and
        # f came back in that order without a number.
        s.adopt({"0": "a", "2": "b", "1": "c", "3": "d"}, ["a", "b", "c", "e", "f"])
        self.assertEqual(s.wire(), {"0": "a", "1": "c", "2": "b", "3": "e"})
        s.adopt({}, ["f", "a"])
        self.assertEqual(s.wire(), {"0": "f", "1": "a"}, "nothing to keep: connection order")


def run(acts, *calls):
    """Collect what a series of Actions calls returns."""
    out = []
    for name, *args in calls:
        out += getattr(acts, name)(*args)
    return [(kind, action, via, rep) for _, kind, action, via, rep in out]


class ActionsTest(unittest.TestCase):
    def test_press_and_release(self):
        a = ci.Actions()
        self.assertEqual(run(a, ("button", 1, "confirm", True, 0.0), ("button", 1, "confirm", False, 0.1)),
                         [("press", "confirm", "button", False), ("release", "confirm", "button", False)])
        self.assertEqual(run(a, ("button", 1, "confirm", False, 0.2)), [], "no release without a press")

    def test_held_direction_repeats_and_stops(self):
        a = ci.Actions(delay=0.4, every=0.08)
        run(a, ("button", 1, "down", True, 0.0))
        self.assertEqual(a.next_due(), 0.4)
        self.assertEqual(run(a, ("due", 0.3)), [])
        self.assertEqual(run(a, ("due", 0.41)), [("press", "down", "button", True)])
        # A stalled loop gets one repeat, not a burst.
        self.assertEqual(run(a, ("due", 2.0)), [("press", "down", "button", True)])
        self.assertEqual(run(a, ("button", 1, "down", False, 2.05)), [("release", "down", "button", False)])
        self.assertEqual(run(a, ("due", 5.0)), [])
        self.assertIsNone(a.next_due())

    def test_only_directions_and_editing_keys_repeat(self):
        a = ci.Actions()
        run(a, ("button", 1, "confirm", True, 0.0), ("button", 1, "x", True, 0.0))
        self.assertEqual(run(a, ("due", 1.0)), [("press", "x", "button", True)])

    def test_stop_repeats_keeps_the_release(self):
        a = ci.Actions()
        run(a, ("button", 1, "right", True, 0.0))
        a.stop_repeats()
        self.assertEqual(run(a, ("due", 1.0)), [])
        self.assertEqual(run(a, ("button", 1, "right", False, 1.1)), [("release", "right", "button", False)])

    def test_stick_is_a_dpad_with_hysteresis(self):
        a = ci.Actions()
        got = run(a, ("axis", 1, ci.AXIS_LEFTY, 25000, 0.0), ("axis", 1, ci.AXIS_LEFTY, 30000, 0.01),
                  ("axis", 1, ci.AXIS_LEFTY, 15000, 0.02))  # one push, with noise
        self.assertEqual(got, [("press", "down", "stick", False)])
        self.assertEqual(run(a, ("axis", 1, ci.AXIS_LEFTY, 0, 0.1)), [("release", "down", "stick", False)])
        got = run(a, ("axis", 1, ci.AXIS_LEFTX, -25000, 0.2), ("axis", 1, ci.AXIS_LEFTX, 25000, 0.3))
        self.assertEqual(got, [("press", "left", "stick", False), ("release", "left", "stick", False),
                               ("press", "right", "stick", False)])
        self.assertEqual(run(a, ("axis", 1, 2, 30000, 0.4)), [], "the right stick isn't a d-pad")

    def test_start_on_a_pad_with_home(self):
        a = ci.Actions()
        self.assertEqual(run(a, ("button", 1, "start", True, 0.0, True)), [("press", "start", "button", False)])
        self.assertEqual(run(a, ("due", 5.0)), [], "held Start isn't Home on a pad that has one")

    def test_start_held_on_a_pad_without_home_is_home_not_start(self):
        a = ci.Actions(hold=2.0)
        self.assertEqual(run(a, ("button", 1, "start", True, 0.0, False)), [])
        self.assertEqual(a.next_due(), 2.0)
        self.assertEqual(run(a, ("due", 1.9)), [])
        self.assertEqual(run(a, ("due", 2.0)), [("press", "home", "hold", False),
                                                 ("release", "home", "hold", False)])
        self.assertEqual(run(a, ("due", 9.0)), [], "once per hold")
        self.assertEqual(run(a, ("button", 1, "start", False, 9.1, False)), [], "and not Start too")
        # A short press is Start, on release.
        self.assertEqual(run(a, ("button", 1, "start", True, 10.0, False)), [])
        self.assertEqual(run(a, ("button", 1, "start", False, 10.2, False)),
                         [("press", "start", "button", False), ("release", "start", "button", False)])

    def test_home_is_a_button_that_doesnt_repeat(self):
        a = ci.Actions()
        run(a, ("button", 1, "home", True, 0.0))
        self.assertEqual(run(a, ("due", 3.0)), [])

    def test_forget(self):
        a = ci.Actions()
        run(a, ("button", 1, "up", True, 0.0), ("button", 2, "up", True, 0.0),
            ("button", 1, "start", True, 0.0, False), ("axis", 1, ci.AXIS_LEFTX, 30000, 0.0))
        a.forget(1)
        self.assertEqual([k[0] for k in a.held], [2])
        self.assertEqual((a.sticks, a.starts), ({}, {}))


class FakeSensor:
    """A motion-sensor node, as a pipe: PadWatch reads the read end (fd)
    and owns it. Each report is two events, an axis and its SYN_REPORT."""

    def __init__(self, test):
        self.fd, self.w = os.pipe()
        os.set_blocking(self.fd, False)
        test.addCleanup(os.close, self.w)

    def send(self, reports):
        ev = ci.EVENT.pack
        os.write(self.w, (ev(0, 0, 3, 0, 900) + ev(0, 0, 0, 0, 0)) * reports)


class WatchTest(unittest.TestCase):
    def test_a_streaming_pad_that_goes_quiet_is_lost_then_back(self):
        w = ci.PadWatch(every=0.05)
        sensor = FakeSensor(self)
        w.watch("p", None, fds=[sensor.fd])
        t = 100.0
        for _ in range(20):  # a second of reports
            sensor.send(3)
            t += 0.05
            self.assertEqual(w.poll(t), ([], []))
        self.assertTrue(w.streams("p"))
        for _ in range(9):  # 0.45 s of nothing
            t += 0.05
            self.assertEqual(w.poll(t), ([], []))
        t += 0.1
        self.assertEqual(w.poll(t), (["p"], []))
        self.assertEqual(w.poll(t + 0.05), ([], []), "once")
        sensor.send(1)
        self.assertEqual(w.poll(t + 0.1), ([], ["p"]))
        self.assertEqual(w.reports["p"], 61, "its reports are counted")
        w.forget("p")
        self.assertNotIn("p", w.reports)

    def test_a_pad_that_doesnt_stream_is_never_lost(self):
        w = ci.PadWatch(every=0.05)
        sensor = FakeSensor(self)
        w.watch("p", None, fds=[sensor.fd])
        t = 100.0
        for i in range(60):  # a report now and then
            sensor.send(1 if i % 6 == 0 else 0)
            t += 0.05
            self.assertEqual(w.poll(t), ([], []))
        self.assertFalse(w.streams("p"))
        w.forget("p")

    def test_no_sensor_no_watching(self):
        w = ci.PadWatch()
        w.watch("p", None, fds=[])
        self.assertFalse(w.active())
        w.forget("p")
        self.assertEqual(w.nodes, {})

    def test_the_sensor_node_is_the_accelerometer_with_the_pads_key(self):
        # As hid-nintendo leaves sysfs: the pad's node and its IMU node share
        # its MAC, and only the IMU node says it's an accelerometer.
        tmp = tempfile.mkdtemp(prefix="cmx-input-sn-")
        self.addCleanup(shutil.rmtree, tmp)
        root, dev = os.path.join(tmp, "sys"), os.path.join(tmp, "dev")
        os.makedirs(dev)
        for node, uniq, props in (("event7", "E4:17:D8:C5:97:08", "0"), ("event8", "E4:17:D8:C5:97:08", "40"),
                                  ("event9", "aa:bb:cc:00:15:01", "40"), ("input8", "E4:17:D8:C5:97:08", "40")):
            os.makedirs(os.path.join(root, node, "device"))
            for name, value in (("uniq", uniq), ("properties", props)):
                with open(os.path.join(root, node, "device", name), "w") as f:
                    f.write(value + "\n")
            open(os.path.join(dev, node), "w").close()
        self.assertEqual([ci.is_motion_sensor(n, root) for n in ("event7", "event8", "event5")],
                         [False, True, False])
        fds = ci.PadWatch.sensor_nodes("e4:17:d8:c5:97:08", root, dev)
        try:
            self.assertEqual([os.fstat(fd).st_ino for fd in fds], [os.stat(os.path.join(dev, "event8")).st_ino])
        finally:
            for fd in fds:
                os.close(fd)
        self.assertEqual(ci.PadWatch.sensor_nodes("e4:17:d8:c5:97:08", os.path.join(tmp, "none"), dev), [])


class FakeSDL:
    """What the service asks of SDL, for pads plugged in by hand: no
    nodes, Home on raw button 8."""

    def __init__(self):
        self.queue = []
        self.devices = {}  # device index -> (instance id, name, (type, vendor, product))
        self.nodes = {}  # device index -> its event node, for those that have one
        self.held = {}  # instance id -> SDL buttons held, for a snapshot
        self.axes = {}  # instance id -> {axis: value}
        self.rumbles = []  # (gc, low, high, ms) as asked

    def plug(self, index, iid, name, ctype=0, vendor=0, product=0, node=None):
        self.devices[index] = (iid, name, (ctype, vendor, product))
        if node:
            self.nodes[index] = node
        self.queue.append((ci.SDL.CADDED, index, None, None))

    def tap(self, iid, button):
        self.queue += [(ci.SDL.CBUTTONDOWN, iid, button, 1), (ci.SDL.CBUTTONUP, iid, button, 0)]

    def events(self):
        q, self.queue = self.queue, []
        yield from q

    def controllers(self):
        return [(i, d[0]) for i, d in sorted(self.devices.items())]

    def node(self, index):
        return self.nodes.get(index)

    def open(self, index):
        iid, name, _ = self.devices[index]
        return f"gc{iid}", name, self.nodes.get(index), 8, True

    def rumble(self, gc, low, high, ms):
        self.rumbles.append((gc, low, high, ms))
        return True

    def identity(self, gc):
        return next(d[2] for d in self.devices.values() if f"gc{d[0]}" == gc)

    def switch_ab_reversed(self, gc, node):
        return False

    def remapped(self, gc):
        return 8, True

    def button(self, gc, b):
        return b in self.held.get(int(gc[2:]), ())

    def axis(self, gc, a):
        return self.axes.get(int(gc[2:]), {}).get(a, 0)

    def stick_axes(self, gc):
        return {0, 1, 3, 4}

    def close(self, gc):
        pass


# ── the service, against a pretend supervisor ──

class FakeSupervisor:
    """Accepts the service, records its commands, answers them, and sends
    the events a test asks for. Pauses on home and resumes on resume, as the
    real one does."""

    def __init__(self, path, state="idle", slots=None):
        self.state, self.slots = state, dict(slots or {})
        self.later = None  # set_pads with later: the slots once the game ends
        self.docked = False
        self.cmds = []
        self.pads_seen = []  # each pads_ready's [(slot, node, whether the node was there as it came)]
        self.conn = None
        self.lock = threading.Lock()
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(2)
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            self.conn = conn
            buf = b""
            while True:
                try:
                    data = conn.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    conn.close()  # and wait for the service again
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    self.handle(json.loads(line))

    def handle(self, msg):
        if msg["cmd"] == "pads_ready":  # before a test can see the command
            self.pads_seen.append([(p["slot"], p["node"], os.path.exists(p["node"])) for p in msg["pads"]])
        with self.lock:
            self.cmds.append(msg)
        cmd = msg["cmd"]
        r = {"reply_to": cmd, "ok": True}
        if cmd == "status":
            r.update(state=self.state, slots=self.slots, later_slots=self.later, docked=self.docked)
        elif cmd == "set_docked":
            self.docked = bool(msg.get("docked"))
        elif cmd == "set_pads" and msg.get("later"):
            self.later = {s: {"key": k, "connected": True} for s, k in msg["pads"].items()}
        elif cmd == "set_pads":
            self.slots = {s: {"key": k, "connected": True} for s, k in msg["pads"].items()}
            self.later = None
        self.send(r)
        if cmd == "home" and self.state == "running":
            self.set_state("paused")
        elif cmd == "resume" and self.state == "paused":
            self.set_state("running")

    def set_state(self, state):
        if state == "idle" and self.later is not None:
            self.slots = self.later
            self.later = None
        self.state = state
        self.send({"event": "state", "state": state, "cart": "x.cmx", "game": None})

    def send(self, msg):
        try:
            self.conn.sendall((json.dumps(msg) + "\n").encode())
        except (OSError, AttributeError):
            pass

    def sent(self, cmd):
        with self.lock:
            return [c for c in self.cmds if c["cmd"] == cmd]

    def close(self):
        # shutdown first: on Linux a close doesn't end a recv() another
        # thread is blocked in, and the peer wouldn't see the end.
        for s in (self.srv, self.conn):
            if s:
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                s.close()


class UI:
    """A client of the service: reads its lines without blocking."""

    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(path)
        self.sock.setblocking(False)
        self.buf = b""
        self.msgs = []

    def read(self):
        try:
            while True:
                data = self.sock.recv(65536)
                if not data:
                    break
                self.buf += data
        except BlockingIOError:
            pass
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            self.msgs.append(json.loads(line))

    def send(self, **msg):
        self.sock.sendall((json.dumps(msg) + "\n").encode())

    def events(self, kind):
        return [m for m in self.msgs if m.get("event") == kind]

    def presses(self):
        return [m["action"] for m in self.events("press")]


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmx-input-")
        self.sup_path = os.path.join(self.tmp, "sup.sock")
        self.args = types.SimpleNamespace(listen=os.path.join(self.tmp, "input.sock"), socket=self.sup_path,
                                          results=self.tmp)
        self.sup = None
        self.svc = ci.Service(self.args)
        self.svc.listen()
        self.ui = None

    def tearDown(self):
        self.svc.close()
        if self.ui:
            self.ui.sock.close()
        if self.sup:
            self.sup.close()

    def start(self, state="idle", slots=None, ui=True):
        self.sup = FakeSupervisor(self.sup_path, state, slots)
        self.until(lambda: self.svc.synced)
        if ui:
            self.ui = UI(self.args.listen)
            self.until(lambda: self.ui.events("pads"))

    def until(self, pred, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.svc.step(max_wait=0.01)
            if self.ui:
                self.ui.read()
            if pred():
                return True
        self.fail("timed out")

    def settle(self, s=0.1):
        deadline = time.monotonic() + s
        while time.monotonic() < deadline:
            self.svc.step(max_wait=0.01)
            if self.ui:
                self.ui.read()

    def add_pad(self, iid, key, has_home=True):
        self.svc.pad_added(ci.Pad(iid, None, key, None, f"Pad {key}", 8 if has_home else None, has_home))

    def tap(self, iid, action, has_home=True):
        now = time.monotonic()
        self.svc.emit(self.svc.actions.button(iid, action, True, now, has_home))
        self.svc.emit(self.svc.actions.button(iid, action, False, now + 0.05, has_home))

    def test_pads_and_slots_reach_the_ui_and_the_supervisor(self):
        self.start()
        first = self.ui.events("pads")[0]
        self.assertEqual((first["state"], first["pads"]), ("idle", []))
        self.add_pad(10, "pad-a")
        self.add_pad(11, "pad-b")
        self.until(lambda: len(self.ui.events("pads")[-1]["pads"]) == 2)
        pads = self.ui.events("pads")[-1]["pads"]
        self.assertEqual([(p["key"], p["slot"], p["has_home"], p["silent"]) for p in pads],
                         [("pad-a", 0, True, False), ("pad-b", 1, True, False)])
        self.assertEqual(set(pads[0]), {"key", "slot", "name", "battery", "has_home", "silent", "layout", "builtin"})
        self.until(lambda: self.sup.slots.get("1", {}).get("key") == "pad-b")
        self.svc.pad_removed(10)
        self.until(lambda: "0" not in self.sup.slots)
        self.add_pad(12, "pad-c")
        self.until(lambda: self.sup.slots.get("0", {}).get("key") == "pad-c")

    def test_presses_with_slot_and_time(self):
        self.start()
        self.add_pad(10, "pad-a")
        self.add_pad(11, "pad-b")
        self.tap(11, "confirm")
        self.until(lambda: self.ui.events("release"))
        press, release = self.ui.events("press")[0], self.ui.events("release")[0]
        self.assertEqual({k: press[k] for k in ("action", "slot", "key", "repeat", "via")},
                         {"action": "confirm", "slot": 1, "key": "pad-b", "repeat": False, "via": "button"})
        self.assertAlmostEqual(press["t"], time.monotonic(), delta=1.0)
        self.assertEqual((release["action"], release["slot"]), ("confirm", 1))

    def test_synthetic_slots_edges_and_client_ownership(self):
        self.start()
        self.add_pad(12, "real")
        other = UI(self.args.listen)
        self.addCleanup(other.sock.close)
        self.assertFalse(self.ask(cmd="dev_input", op="connect", pad=1)["ok"])
        self.assertFalse(self.ask(cmd="dev_input", op="state", pad=True)["ok"])
        self.assertFalse(self.ask(cmd="dev_input", op="state", pad=2, buttons=[{}])["ok"])
        for slot in (2, 3, 4):
            self.assertTrue(self.ask(cmd="dev_input", op="connect", pad=slot)["ok"])
            self.assertEqual(self.svc.slot_of(f"dev-pad-{slot}"), slot-1)
        self.assertFalse(self.ask(other, cmd="dev_input", op="disconnect", pad=3)["ok"])
        for _ in range(2):
            self.assertTrue(self.ask(cmd="dev_input", op="state", pad=3, buttons=["a", "right"])["ok"])
        self.assertEqual(self.ui.presses(), ["confirm", "right"])
        self.ask(cmd="dev_input", op="release", pad=3)
        self.assertEqual([m["action"] for m in self.ui.events("release")], ["confirm", "right"])
        self.ask(other, cmd="dev_input", op="state", pad=3, buttons=["guide"])
        self.assertEqual(self.ui.presses()[-1], "home")
        other.sock.close()
        self.until(lambda: self.svc.slot_of("dev-pad-3") is None)
        self.assertNotIn(-3, self.svc.pads)
        self.assertFalse(any(iid == -3 for iid, _ in self.svc.actions.held))
        self.assertEqual(self.svc.slot_of("real"), 0)

    def test_synthetic_game_report_reaches_real_evdev(self):
        if not (sys.platform.startswith("linux") and can_uinput() and os.geteuid() == 0):
            self.skipTest("requires a Linux test guest with uinput and root to publish the node")
        from evdev import InputDevice
        self.args.pads_dir = os.path.join(self.tmp, "pads")
        self.start(state="running")
        self.assertTrue(self.ask(cmd="dev_input", op="connect", pad=4)["ok"])
        device = InputDevice(os.path.join(self.args.pads_dir, "event3"))
        self.addCleanup(device.close)
        self.ask(cmd="dev_input", op="state", pad=4, buttons=["a", "right"], axes=[23000, 0, 0, 0, 0, 0])
        events = [(e.type, e.code, e.value) for e in device.read()]
        self.assertIn((1, 0x130, 1), events)
        self.assertIn((3, 16, 1), events)
        self.assertIn((3, 0, 23000), events)
        self.ask(cmd="dev_input", op="disconnect", pad=4)
        events = [(e.type, e.code, e.value) for e in device.read()]
        self.assertIn((1, 0x130, 0), events)
        self.assertIn((3, 16, 0), events)
        self.assertIn((3, 0, 0), events)
        self.until(lambda: self.sup.sent("pad_lost"))
        self.assertEqual(self.sup.sent("pad_lost")[0]["slot"], 3)

    def test_home_goes_to_the_supervisor_and_toggles(self):
        self.start(state="running")
        self.add_pad(10, "pad-a")
        self.tap(10, "home")
        self.until(lambda: self.svc.state == "paused")
        self.tap(10, "home")
        self.until(lambda: self.svc.state == "running")
        self.assertEqual([c["cmd"] for c in self.sup.cmds if c["cmd"] in ("home", "resume")], ["home", "resume"])
        self.until(lambda: len(self.ui.events("press")) == 2)
        self.assertEqual([p["sent"] for p in self.ui.events("press")], ["home", "resume"])
        # In the library Home goes nowhere, and the UI hears it.
        self.sup.set_state("idle")
        self.until(lambda: self.svc.state == "idle")
        self.tap(10, "home")
        self.until(lambda: len(self.ui.events("press")) == 3)
        self.assertIsNone(self.ui.events("press")[-1]["sent"])
        self.assertEqual(len(self.sup.sent("home")), 1)

    def test_held_start_is_home_on_a_pad_without_one(self):
        self.svc.actions.hold = 0.2
        self.start(state="running")
        self.add_pad(10, "pad-a", has_home=False)
        self.svc.emit(self.svc.actions.button(10, "start", True, time.monotonic(), False))
        self.until(lambda: self.sup.sent("home"))
        self.assertEqual(self.ui.events("press")[-1]["via"], "hold")

    def test_the_game_has_the_pads_while_it_runs(self):
        self.start(state="running")
        self.add_pad(10, "pad-a")
        self.tap(10, "confirm")
        self.tap(10, "home")
        self.until(lambda: self.svc.state == "paused")
        self.tap(10, "down")
        self.until(lambda: "down" in self.ui.presses())
        self.assertEqual(self.ui.presses(), ["home", "down"], "nothing but Home while it ran")

    def test_held_direction_stops_repeating_when_home_opens(self):
        self.svc.actions.delay, self.svc.actions.every = 0.05, 0.02
        self.start()
        self.add_pad(10, "pad-a")
        self.svc.emit(self.svc.actions.button(10, "right", True, time.monotonic()))
        self.until(lambda: len(self.ui.events("press")) >= 3)
        self.assertTrue(all(p["repeat"] for p in self.ui.events("press")[1:]))
        self.sup.set_state("launching")
        self.until(lambda: self.svc.state == "launching")
        n = len(self.ui.events("press"))
        self.sup.set_state("paused")
        self.until(lambda: self.svc.state == "paused")
        self.settle(0.2)
        self.assertEqual(len(self.ui.events("press")), n)

    def test_game_slots_while_it_runs_then_back_in_the_library(self):
        """A game's slots are couchmix-input's to give: the
        library's numbering as it launches, the next free slot for a pad
        that joins, the slot kept for one that goes; and back in the
        library, the game's numbering for the pads still here."""
        self.start()
        self.add_pad(10, "pad-a")
        self.add_pad(11, "pad-b")
        self.sup.set_state("launching")
        self.until(lambda: self.svc.state == "launching")
        self.assertEqual(self.svc.slot_of("pad-b"), 1, "the game starts from the library's numbering")
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")
        self.add_pad(12, "pad-c")
        self.until(lambda: self.svc.slot_of("pad-c") == 2)
        self.assertIsNone(self.svc.slots.of("pad-c"), "the library's numbering waits for the game to end")
        # Everyone hears whose numbers these are, a launcher that restarts now included.
        later = UI(self.args.listen)
        self.addCleanup(later.sock.close)
        self.until(lambda: later.read() or later.events("pads"))
        self.assertEqual([ui.events("pads")[-1]["state"] for ui in (self.ui, later)], ["running"] * 2)
        pads = {p["key"]: p["slot"] for p in self.ui.events("pads")[-1]["pads"]}
        self.assertEqual(pads, {"pad-a": 0, "pad-b": 1, "pad-c": 2})
        self.ui.send(cmd="set_slots", slots={"0": "pad-b"})
        self.until(lambda: any(m.get("reply_to") == "set_slots" for m in self.ui.msgs))
        self.assertFalse([m for m in self.ui.msgs if m.get("reply_to") == "set_slots"][0]["ok"])
        # b leaves during the game: the game pauses, and its slot waits for it.
        self.svc.pad_removed(11)
        self.until(lambda: self.sup.sent("pad_lost"))
        lost = self.sup.sent("pad_lost")[0]
        self.assertEqual((lost["key"], lost.get("slot")), ("pad-b", 1))
        self.assertEqual(self.svc.game_slots[1], {"key": "pad-b", "connected": False})
        # The launcher starts another game on the first list that says idle,
        # so the supervisor must have been sent the new slots by then.
        sent, to_sup, publish = [], self.svc.to_sup, self.svc.publish
        self.svc.to_sup = lambda **m: sent.append(m["cmd"]) or to_sup(**m)
        self.svc.publish = lambda m, to=None: sent.append((m["event"], m["state"])) or publish(m, to)
        self.sup.set_state("idle")
        self.until(lambda: self.svc.state == "idle")
        self.assertEqual(sent, ["set_pads", ("pads", "idle")])
        self.until(lambda: self.sup.slots.get("2", {}).get("key") == "pad-c")
        self.assertEqual(self.svc.slots.wire(), {"0": "pad-a", "2": "pad-c"})

    def test_a_player_order_in_the_library(self):
        """The launcher's Change player order: each press sends the whole
        numbering; the supervisor has it for the next game, and it sticks
        as slots do."""
        self.start()
        for iid, key in ((10, "pad-a"), (11, "pad-b"), (12, "pad-c")):
            self.add_pad(iid, key)
        self.ui.send(cmd="set_slots", slots={"0": "pad-c", "1": "pad-a", "2": "pad-b"})
        self.until(lambda: self.sup.slots.get("0", {}).get("key") == "pad-c")
        self.assertEqual([(p["key"], p["slot"]) for p in self.ui.events("pads")[-1]["pads"]],
                         [("pad-c", 0), ("pad-a", 1), ("pad-b", 2)])
        # The first player sleeps and comes back: its slot is still free.
        self.svc.pad_removed(12)
        self.add_pad(13, "pad-c")
        self.assertEqual(self.svc.slots.wire(), {"0": "pad-c", "1": "pad-a", "2": "pad-b"})

    def test_a_player_order_numbers_the_pads_here_and_only_those(self):
        """The launcher's view can be a moment old: a pad that went is
        dropped from the order, and one that came (or one it didn't name)
        is numbered in the lowest free slot, as a new pad is. No pad is left
        without a number, and none holds two."""
        self.start()
        for iid, key in ((10, "pad-a"), (11, "pad-b"), (12, "pad-c")):
            self.add_pad(iid, key)
        self.ui.send(cmd="set_slots", slots={"0": "pad-c", "1": "pad-gone"})
        self.until(lambda: any(m.get("reply_to") == "set_slots" for m in self.ui.msgs))
        r = [m for m in self.ui.msgs if m.get("reply_to") == "set_slots"][-1]
        self.assertEqual((r["ok"], r["slots"]), (True, {"0": "pad-c", "1": "pad-a", "2": "pad-b"}))
        self.until(lambda: self.sup.slots.get("0", {}).get("key") == "pad-c")
        self.assertEqual({s: v["key"] for s, v in self.sup.slots.items()}, {"0": "pad-c", "1": "pad-a", "2": "pad-b"})
        self.assertEqual(sorted(p["slot"] for p in self.ui.events("pads")[-1]["pads"]), [0, 1, 2])

    def test_a_player_order_with_a_game_suspended(self):
        """Set while a game is suspended, the order waits for it to end: the
        game keeps its numbering (the supervisor refuses set_pads while it
        runs), the LEDs show the new order meanwhile and the game's again
        once it resumes, and back in the library it's the new order, not
        the game's, that goes to the next game."""
        self.start()
        self.add_pad(10, "pad-a")
        self.add_pad(11, "pad-b")
        self.sup.set_state("launching")
        self.sup.set_state("running")
        self.sup.set_state("paused")
        self.until(lambda: self.svc.state == "paused")
        shown = []
        orig = ci.set_pad_leds
        ci.set_pad_leds = lambda node, slot: shown.append(slot) or True
        try:
            self.ui.send(cmd="set_slots", slots={"0": "pad-b", "1": "pad-a"})
            self.until(lambda: any(m.get("reply_to") == "set_slots" for m in self.ui.msgs))
            r = [m for m in self.ui.msgs if m.get("reply_to") == "set_slots"][-1]
            self.assertEqual((r["ok"], r["later"]), (True, True))
            self.assertEqual(sorted(shown), [0, 1], "each pad's LEDs show its new number")
            self.until(lambda: self.sup.later)
            self.assertEqual(self.sup.later, {"0": {"key": "pad-b", "connected": True},
                                              "1": {"key": "pad-a", "connected": True}}, "kept for after the game")
            self.assertEqual([c["pads"] for c in self.sup.sent("set_pads") if not c.get("later")][-1],
                             {"0": "pad-a", "1": "pad-b"}, "the game's numbering isn't touched")
            self.assertEqual({p["key"]: p["slot"] for p in self.ui.events("pads")[-1]["pads"]},
                             {"pad-a": 0, "pad-b": 1}, "the game's numbering while it's suspended")
            # A pad arriving while it's still suspended doesn't put the
            # game's numbering back on the LEDs.
            shown.clear()
            self.add_pad(12, "pad-c")
            self.settle()
            self.assertEqual(shown, [])
            self.svc.pad_removed(12)
            self.sup.set_state("running")  # resumed
            self.until(lambda: self.svc.state == "running")
            self.assertEqual(sorted(shown), [0, 1], "the game's numbering on the LEDs again")
            self.sup.set_state("idle")
            self.until(lambda: self.svc.state == "idle")
            self.until(lambda: self.sup.slots.get("0", {}).get("key") == "pad-b")
            self.assertEqual(self.svc.slots.wire(), {"0": "pad-b", "1": "pad-a"})
            self.assertFalse(self.svc.ordered)
        finally:
            ci.set_pad_leds = orig

    def test_a_player_order_survives_a_supervisor_restart(self):
        """Set while a game was suspended, then the supervisor restarted and
        the game with it: what it kept is the game's numbering from before,
        and the order set since is newer. It gets ours."""
        self.clones()
        self.start()
        self.svc.pad_added(ci.Pad(10, None, "pad-a", "event-a", "Pad a", 8, True))
        self.svc.pad_added(ci.Pad(11, None, "pad-b", "event-b", "Pad b", 8, True))
        self.sup.set_state("launching")
        self.sup.set_state("running")
        self.sup.set_state("paused")
        self.until(lambda: self.svc.state == "paused")
        self.ui.send(cmd="set_slots", slots={"0": "pad-b", "1": "pad-a"})
        self.until(lambda: self.svc.ordered)
        self.assertEqual(len(self.svc.virtual), 2)
        kept = self.sup.slots
        self.sup.close()
        self.until(lambda: self.svc.sup is None)
        self.assertEqual(self.svc.virtual, {})
        os.remove(self.sup_path)
        self.sup = FakeSupervisor(self.sup_path, "idle", kept)
        self.until(lambda: self.svc.synced and self.sup.sent("set_pads"))
        self.assertEqual(self.sup.sent("set_pads")[-1]["pads"], {"0": "pad-b", "1": "pad-a"})
        self.assertFalse(self.svc.ordered)

    def test_a_restarted_service_takes_the_supervisors_numbering(self):
        self.add_pad(10, "pad-a")
        self.add_pad(11, "pad-b")
        self.assertEqual(self.svc.slots.wire(), {"0": "pad-a", "1": "pad-b"})
        self.start(slots={"0": {"key": "pad-b", "connected": True}, "3": {"key": "pad-a", "connected": True}})
        self.assertEqual(self.svc.slots.wire(), {"0": "pad-b", "3": "pad-a"})

    def test_a_restarted_supervisor_gets_ours(self):
        self.add_pad(10, "pad-a")
        self.start()
        self.until(lambda: self.sup.sent("set_pads"))
        self.assertEqual(self.sup.sent("set_pads")[-1]["pads"], {"0": "pad-a"})

    def test_commands(self):
        self.start()
        self.add_pad(10, "pad-a")
        self.add_pad(11, "pad-b")

        def ask(**msg):
            self.ui.send(**msg)
            n = len([m for m in self.ui.msgs if m.get("reply_to") == msg["cmd"]])
            self.until(lambda: len([m for m in self.ui.msgs if m.get("reply_to") == msg["cmd"]]) > n)
            return [m for m in self.ui.msgs if m.get("reply_to") == msg["cmd"]][-1]

        st = ask(cmd="status")
        self.assertEqual([p["key"] for p in st["pads"]], ["pad-a", "pad-b"])
        self.assertEqual((st["state"], st["supervisor"], st["slots"]), ("idle", True, {"0": "pad-a", "1": "pad-b"}))
        r = ask(cmd="set_slots", slots={"0": "pad-b", "2": "pad-a"})
        self.assertTrue(r["ok"], r)
        self.until(lambda: self.sup.slots.get("2", {}).get("key") == "pad-a")
        self.assertEqual([(p["key"], p["slot"]) for p in self.ui.events("pads")[-1]["pads"]],
                         [("pad-b", 0), ("pad-a", 2)])
        self.assertFalse(ask(cmd="set_slots", slots={"7": "pad-a"})["ok"])
        self.assertFalse(ask(cmd="set_slots", slots={"0": "pad-a", "1": "pad-a"})["ok"])
        self.assertFalse(ask(cmd="set_slots", slots=["pad-a"])["ok"])
        self.assertIn("unknown command", ask(cmd="frobnicate")["error"])

    def test_survives_a_supervisor_restart(self):
        self.start(state="running")
        self.add_pad(10, "pad-a")
        self.sup.close()
        self.until(lambda: self.svc.sup is None)
        self.assertIsNone(self.svc.state)
        self.tap(10, "home")  # nowhere to send it
        self.until(lambda: self.ui.events("press"))
        self.assertIsNone(self.ui.events("press")[-1]["sent"])
        os.remove(self.sup_path)
        self.sup = FakeSupervisor(self.sup_path, "idle")
        self.until(lambda: self.svc.synced and self.sup.sent("set_pads"))
        self.assertEqual(self.sup.sent("set_pads")[-1]["pads"], {"0": "pad-a"})

    def test_confirm_and_back_follow_a_nintendo_pads_labels(self):
        """SDL says what each pad is; a Switch Pro Controller (an 8BitDo in
        Switch mode is one, to SDL) confirms with its right button."""
        sdl = self.svc.sdl = FakeSDL()
        self.start()
        sdl.plug(0, 10, "Pro Controller", ctype=5, vendor=0x057E, product=0x2009)
        sdl.plug(1, 11, "Xbox 360 Controller", ctype=1, vendor=0x045E, product=0x028E)
        sdl.plug(2, 12, "8BitDo SN30 Pro", ctype=0, vendor=0x057E, product=0x2009)  # an older SDL
        sdl.plug(3, 13, "AYN Odin3 Gamepad", ctype=0, vendor=0x2020, product=0x3001)
        self.svc.pump(time.monotonic())  # as /dev/input changing would
        self.until(lambda: len(self.ui.events("pads")[-1]["pads"]) == 4)
        layouts = {p["key"]: p["layout"] for p in self.ui.events("pads")[-1]["pads"]}
        self.assertEqual(layouts, {"sdl-10": "nintendo", "sdl-11": "xbox",
                                   "sdl-12": "nintendo", "sdl-13": "nintendo"})
        builtins = {p["key"]: p["builtin"] for p in self.ui.events("pads")[-1]["pads"]}
        self.assertEqual(builtins, {"sdl-10": False, "sdl-11": False, "sdl-12": False, "sdl-13": True})
        for iid in (10, 11, 12, 13):
            for button in (0, 1, 2, 3):  # SDL's A, B, X, Y: bottom, right, left, top
                sdl.tap(iid, button)
        self.until(lambda: len(self.ui.events("press")) == 16)
        got = [(p["key"], p["action"]) for p in self.ui.events("press")]
        self.assertEqual(got[:4], [("sdl-10", "back"), ("sdl-10", "confirm"), ("sdl-10", "y"), ("sdl-10", "x")])
        self.assertEqual(got[4:8], [("sdl-11", "confirm"), ("sdl-11", "back"), ("sdl-11", "x"), ("sdl-11", "y")])
        self.assertEqual([a for _, a in got[8:12]], ["back", "confirm", "y", "x"])
        self.assertEqual([a for _, a in got[12:]], ["back", "confirm", "y", "x"])
        added = [r for r in self.logged() if r["kind"] == "pad_added"]
        self.assertEqual((added[0]["layout"], added[0]["type"], added[0]["vendor"], added[0]["product"]),
                         ("nintendo", 5, "057e", "2009"))

    def test_a_new_pads_reports_over_its_first_30_s(self):
        self.start()
        self.add_pad(10, "pad-a")
        p = self.svc.pads[10]
        r, w = os.pipe()
        os.set_blocking(r, False)
        self.addCleanup(os.close, w)
        p.fd = r  # its node, as far as drain() knows
        ev = ci.EVENT.pack
        os.write(w, (ev(0, 0, 3, 0, 900) + ev(0, 0, 0, 0, 0)) * 7)
        self.svc.drain(p)
        self.tap(10, "confirm")
        self.assertEqual((p.reports, p.presses), (7, 1))
        p.added -= 5.01
        self.settle(0.05)
        os.write(w, ev(0, 0, 0, 0, 0) * 3)
        self.svc.drain(p)
        p.added -= 5.0
        self.settle(0.05)
        p.added -= 20.0
        self.settle(0.05)
        os.write(w, ev(0, 0, 0, 0, 0) * 3)
        self.svc.drain(p)
        self.assertEqual(p.reports, 10, "not counted after 30 s")
        recs = [r for r in self.logged() if r["kind"] == "pad_reports"]
        self.assertEqual([(r["after_s"], r["reports"], r["presses"], r["sensor_reports"]) for r in recs],
                         [(5.0, 7, 1, None), (10.0, 10, 1, None), (30.0, 10, 1, None)])
        self.assertEqual(recs[0]["key"], "pad-a")
        # One that goes inside its first 30 s says what it sent.
        self.add_pad(11, "pad-b")
        self.svc.pad_removed(11)
        gone = [r for r in self.logged() if r["kind"] == "pad_removed"][-1]
        self.assertEqual((gone["key"], gone["reports"], gone["presses"]), ("pad-b", 0, 0))

    def test_a_motion_sensor_that_sends_nothing_says_0_not_null(self):
        # The 8BitDo after a pairing: its sensor node is there and sends
        # nothing, and a null in the log would read as a pad with no sensor
        # at all.
        self.start()
        self.add_pad(10, "silent")
        self.svc.watch.watch("silent", None, fds=[FakeSensor(self).fd])
        self.add_pad(11, "streaming")
        streaming = FakeSensor(self)
        self.svc.watch.watch("streaming", None, fds=[streaming.fd])
        self.add_pad(12, "xbox")  # no sensor node
        streaming.send(4)
        self.svc.watch.poll(time.monotonic())
        for iid in (10, 11, 12):
            self.svc.pads[iid].added -= 5.01
        self.settle(0.05)
        recs = {r["key"]: r for r in self.logged() if r["kind"] == "pad_reports"}
        self.assertEqual({k: (r["sensor_reports"], r["sensor_nodes"]) for k, r in recs.items()},
                         {"silent": (0, 1), "streaming": (4, 1), "xbox": (None, 0)})

    def logged(self):
        self.svc.log_f.flush()
        with open(os.path.join(self.tmp, "input.jsonl")) as f:
            return [json.loads(line) for line in f]

    def test_a_ui_that_goes_away_is_dropped(self):
        self.start()
        self.ui.sock.close()
        self.add_pad(10, "pad-a")
        self.ui = None
        self.settle(0.1)
        self.assertEqual(self.svc.clients, [])

    def ask(self, ui=None, **msg):
        ui = ui or self.ui
        n = len([m for m in ui.msgs if m.get("reply_to") == msg["cmd"]])
        ui.send(**msg)
        self.until(lambda: ui.read() or len([m for m in ui.msgs if m.get("reply_to") == msg["cmd"]]) > n)
        return [m for m in ui.msgs if m.get("reply_to") == msg["cmd"]][-1]

    def test_back_cancels_a_launch_and_nothing_else_goes_out(self):
        """The starting screen's B: back, press and release,
        reaches the launcher while a game launches. Everything else is the
        game's, and once it's running so is back."""
        self.start()
        self.add_pad(10, "pad-a")
        self.sup.set_state("launching")
        self.until(lambda: self.svc.state == "launching")
        for action in ("confirm", "back", "down", "start", "x"):
            self.tap(10, action)
        self.until(lambda: self.ui.events("release"))
        self.settle(0.05)
        self.assertEqual(self.ui.presses(), ["back"])
        self.assertEqual([(r["action"], r["slot"]) for r in self.ui.events("release")], [("back", 0)])
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")
        self.tap(10, "back")
        self.settle(0.05)
        self.assertEqual(self.ui.presses(), ["back"], "a running game has back too")

    def fake_pad(self, state="idle"):
        """A pad through the fake SDL (key sdl-10, Home on raw button 8),
        so pump() reads its events."""
        sdl = self.svc.sdl = FakeSDL()
        self.start(state=state)
        sdl.plug(0, 10, "Pad")
        self.svc.pump(time.monotonic())  # as /dev/input changing would
        self.until(lambda: self.ui.events("pads")[-1]["pads"])
        return sdl

    def states(self, ui=None):
        return (ui or self.ui).events("pad_state")

    def test_a_pad_test_starts_with_a_snapshot_and_follows_every_input(self):
        S = ci.SDL
        sdl = self.fake_pad()
        sdl.held[10] = {0, 9}  # A and LB, held from before the test
        sdl.axes[10] = {ci.AXIS_LEFTY: -32768, 4: 32767}
        r = self.ask(cmd="test_pad", key="sdl-10")
        self.assertTrue(r["ok"], r)
        self.until(self.states)
        snap = self.states()[0]
        self.assertLess(self.ui.msgs.index(r), self.ui.msgs.index(snap), "the reply, then the snapshot")
        self.assertEqual({k: snap[k] for k in ("key", "layout", "buttons", "axes")},
                         {"key": "sdl-10", "layout": "generic", "buttons": ["a", "lb"],
                          "axes": {"lx": 0, "ly": -32768, "rx": 0, "ry": 0, "lt": 32767, "rt": 0}})
        self.assertIsInstance(snap["t"], float)
        # Every button, not only those that press (ls and misc aren't
        # actions); Home from its raw button, and not from SDL's Guide,
        # whose release SDL holds; and every axis.
        sdl.queue += [(S.CBUTTONUP, 10, 0, 0), (S.CBUTTONDOWN, 10, 7, 1), (S.CBUTTONDOWN, 10, 15, 1),
                      (S.JOYBUTTONDOWN, 10, 8, 1), (S.CBUTTONDOWN, 10, ci.GUIDE, 1),
                      (S.CAXIS, 10, 2, -20000), (S.CAXIS, 10, 5, 1000)]
        self.until(lambda: self.states()[-1]["axes"]["rt"] == 1000)
        last = self.states()[-1]
        self.assertEqual(last["buttons"], ["guide", "ls", "lb", "misc"])
        self.assertEqual(last["axes"], {"lx": 0, "ly": -32768, "rx": -20000, "ry": 0, "lt": 32767, "rt": 1000})
        sdl.queue += [(S.JOYBUTTONUP, 10, 8, 0)]  # SDL's Guide still down: the raw button counts
        self.until(lambda: "guide" not in self.states()[-1]["buttons"])
        # Unchanged input sends nothing.
        n = len(self.states())
        sdl.queue += [(S.CAXIS, 10, 2, -20000), (S.CBUTTONDOWN, 10, 7, 1)]
        self.settle(0.1)
        self.assertEqual(len(self.states()), n)
        self.assertEqual(self.ask(cmd="test_pad", key="nope"), {"reply_to": "test_pad", "ok": False,
                                                                 "error": "no such pad"})

    def test_a_pad_test_sends_at_most_60_a_second_and_always_the_latest(self):
        S = ci.SDL
        sdl = self.fake_pad()
        self.ask(cmd="test_pad", key="sdl-10")
        self.until(self.states)
        n = len(self.states())
        p = self.svc.pads[10]
        for v in range(1, 21):  # a stick swept faster than 60 Hz
            sdl.queue.append((S.CAXIS, 10, ci.AXIS_LEFTX, v * 1000))
            self.svc.pump(time.monotonic())
            self.svc.send_states(time.monotonic())
        if p.state_due:  # the trailing one is a timer
            self.svc.pumped = time.monotonic() + 60
            self.assertAlmostEqual(self.svc.timers(), p.state_sent + ci.TEST_EVERY_S)
            self.svc.pumped = time.monotonic()
        self.until(lambda: self.states()[-1]["axes"]["lx"] == 20000)
        sent = self.states()[n - 1:]
        self.assertLessEqual(len(sent), 3, "the snapshot, maybe one at once, and the latest")
        gaps = [b["t"] - a["t"] for a, b in zip(sent, sent[1:])]
        self.assertTrue(all(g >= ci.TEST_EVERY_S for g in gaps), gaps)
        # Stopped, nothing more.
        self.assertTrue(self.ask(cmd="test_pad", key=None)["ok"])
        n = len(self.states())
        sdl.queue.append((S.CAXIS, 10, ci.AXIS_LEFTX, 0))
        self.settle(0.1)
        self.assertEqual(len(self.states()), n)
        self.assertEqual(self.svc.testing, {})

    def test_a_pad_test_ends_when_the_pad_goes(self):
        sdl = self.fake_pad()
        self.ask(cmd="test_pad", key="sdl-10")
        self.until(self.states)
        sdl.queue.append((ci.SDL.CREMOVED, 10, None, None))
        self.until(lambda: self.states()[-1].get("gone"))
        self.assertEqual({k: v for k, v in self.states()[-1].items() if k != "t"},
                         {"event": "pad_state", "key": "sdl-10", "gone": True})
        self.assertEqual(self.svc.testing, {})

    def test_home_during_a_pad_test_is_only_shown(self):
        """On the test screen every press is shown, not acted on: Home
        would resume the suspended game behind it. Never kept from a game
        that's playing, though."""
        S = ci.SDL
        sdl = self.fake_pad(state="paused")
        self.ask(cmd="test_pad", key="sdl-10")
        sdl.queue += [(S.JOYBUTTONDOWN, 10, 8, 1)]
        self.until(lambda: "home" in self.ui.presses())
        self.until(lambda: "guide" in self.states()[-1]["buttons"])
        sdl.queue += [(S.JOYBUTTONUP, 10, 8, 0)]
        self.until(lambda: self.ui.events("release"))
        self.assertIsNone(self.ui.events("press")[-1]["sent"])
        self.assertEqual(self.sup.sent("resume"), [])
        self.assertEqual(self.svc.state, "paused")
        home = [r for r in self.logged() if r["kind"] == "home_press"][-1]
        self.assertEqual((home["sent"], home["kept"]), (None, "pad_test"))
        self.ask(cmd="test_pad", key=None)
        sdl.queue += [(S.JOYBUTTONDOWN, 10, 8, 1), (S.JOYBUTTONUP, 10, 8, 0)]
        self.until(lambda: self.svc.state == "running")
        self.ask(cmd="test_pad", key="sdl-10")
        sdl.queue += [(S.JOYBUTTONDOWN, 10, 8, 1), (S.JOYBUTTONUP, 10, 8, 0)]
        self.until(lambda: self.svc.state == "paused")
        self.assertEqual([p["sent"] for p in self.ui.events("press")], [None, "resume", "home"])

    def switch_pad(self):
        """A Pro Controller as hid-nintendo makes one: event7, with a hidraw
        node (a plain file here) behind it."""
        tmp = SwitchRumbleTest.sysfs(self)
        self.svc.args.sys = os.path.join(tmp, "sys")
        self.svc.args.dev = os.path.join(tmp, "dev")
        os.makedirs(self.svc.args.dev)
        self.hidraw = os.path.join(self.svc.args.dev, "hidraw3")
        open(self.hidraw, "wb").close()
        sdl = self.svc.sdl = FakeSDL()
        self.start()
        sdl.plug(0, 10, "Pro Controller", ctype=5, vendor=0x057E, product=0x2009, node="event7")
        self.svc.pump(time.monotonic())
        self.until(lambda: self.ui.events("pads")[-1]["pads"])
        return sdl

    def test_a_tested_pads_triggers_drive_its_motors_through_hidraw(self):
        """On the test screen ZL drives the left motor and ZR the right, as
        hard as each is pulled, through the pad's hidraw node: through the
        kernel the 8BitDo feels nothing."""
        S = ci.SDL
        sdl = self.switch_pad()
        self.ask(cmd="test_pad", key="sdl-10")
        self.assertEqual([(r["path"], r["node"]) for r in self.logged() if r["kind"] == "rumble_path"],
                         [("hidraw", self.hidraw)])
        sdl.queue.append((S.CAXIS, 10, 4, 32767))  # ZL all the way
        self.until(lambda: len(SwitchRumbleTest.reports(self, self.hidraw)) >= 1)
        self.assertEqual(SwitchRumbleTest.reports(self, self.hidraw)[0][2:], ci.switch_motor(65534) + ci.switch_motor(0))
        self.settle(0.3)  # held: refreshed every 40 ms or so
        n = len(SwitchRumbleTest.reports(self, self.hidraw))
        self.assertGreaterEqual(n, 5)
        sdl.queue += [(S.CAXIS, 10, 4, 0), (S.CAXIS, 10, 5, 16384)]  # ZR half way
        self.until(lambda: SwitchRumbleTest.reports(self, self.hidraw)[-1][2:]
                   == ci.switch_motor(0) + ci.switch_motor(32768))
        sdl.queue += [(S.CAXIS, 10, 5, 300)]  # let go (a trigger at rest can read a little)
        self.until(lambda: SwitchRumbleTest.reports(self, self.hidraw)[-1][2:] == ci.switch_motor(0) * 2)
        n = len(SwitchRumbleTest.reports(self, self.hidraw))
        self.settle(0.2)
        self.assertEqual(len(SwitchRumbleTest.reports(self, self.hidraw)), n, "silent: nothing more")
        self.assertEqual(sdl.rumbles, [], "nothing through SDL (the kernel)")
        # A pull, then the test ends: the motors stop with it.
        sdl.queue.append((S.CAXIS, 10, 5, 32767))
        self.until(lambda: SwitchRumbleTest.reports(self, self.hidraw)[-1][2:] != ci.switch_motor(0) * 2)
        self.ask(cmd="test_pad", key=None)
        self.assertEqual(SwitchRumbleTest.reports(self, self.hidraw)[-1][2:], ci.switch_motor(0) * 2)
        on = [r["on"] for r in self.logged() if r["kind"] == "motors"]
        self.assertEqual(on, [True, False, True, False], "logged as they start and stop")

    def test_without_a_test_the_triggers_rumble_nothing(self):
        S = ci.SDL
        sdl = self.switch_pad()
        sdl.queue.append((S.CAXIS, 10, 4, 32767))
        self.settle(0.2)
        self.assertEqual(SwitchRumbleTest.reports(self, self.hidraw), [])

    def test_the_test_ends_with_its_client_and_the_motors_stop(self):
        S = ci.SDL
        sdl = self.switch_pad()
        other = UI(self.args.listen)
        self.ask(ui=other, cmd="test_pad", key="sdl-10")
        sdl.queue.append((S.CAXIS, 10, 5, 32767))
        self.until(lambda: SwitchRumbleTest.reports(self, self.hidraw))
        other.sock.close()
        self.until(lambda: SwitchRumbleTest.reports(self, self.hidraw)[-1][2:] == ci.switch_motor(0) * 2)
        self.assertEqual(self.svc.testing, {})

    def test_another_pad_rumbles_through_sdl(self):
        """An Xbox pad: SDL, asked a quarter of a second at a time, renewed
        while it lasts, and stopped with a zero."""
        S = ci.SDL
        sdl = self.fake_pad()
        self.ask(cmd="test_pad", key="sdl-10")
        sdl.queue.append((S.CAXIS, 10, 4, 32767))
        self.until(lambda: sdl.rumbles)
        self.assertEqual(sdl.rumbles[0], ("gc10", 65534, 0, 250.0))
        self.settle(0.35)
        self.assertGreaterEqual(len(sdl.rumbles), 3, "renewed while held")
        sdl.queue.append((S.CAXIS, 10, 4, 0))
        self.until(lambda: sdl.rumbles[-1] == ("gc10", 0, 0, 0))
        self.assertEqual([r["path"] for r in self.logged() if r["kind"] == "rumble_path"], ["sdl"])

    def test_the_screen_going_off_stops_a_tested_pads_motors(self):
        """A trigger held on the test screen (a pad lying on it) doesn't buzz
        through dim and off: silent while asleep, back as the triggers stand
        once it wakes."""
        S = ci.SDL
        sdl = self.switch_pad()
        self.ask(cmd="test_pad", key="sdl-10")
        sdl.queue.append((S.CAXIS, 10, 4, 32767))  # ZL held
        self.until(lambda: SwitchRumbleTest.reports(self, self.hidraw))
        self.ask(cmd="screen", asleep=True)
        self.until(lambda: SwitchRumbleTest.reports(self, self.hidraw)[-1][2:] == ci.switch_motor(0) * 2)
        n = len(SwitchRumbleTest.reports(self, self.hidraw))
        self.settle(0.3)
        self.assertEqual(len(SwitchRumbleTest.reports(self, self.hidraw)), n, "nothing while asleep")
        self.ask(cmd="screen", asleep=False)
        self.until(lambda: SwitchRumbleTest.reports(self, self.hidraw)[-1][2:]
                   == ci.switch_motor(65534) + ci.switch_motor(0))

    def test_a_game_ends_a_pad_test_and_its_motors(self):
        """couchmix-input doesn't wait for the launcher: a game taking the
        pads ends the test, silences the motors before the game drives them
        through its virtual pad, and test_pad is refused while it runs."""
        S = ci.SDL
        sdl = self.switch_pad()
        self.ask(cmd="test_pad", key="sdl-10")
        sdl.queue.append((S.CAXIS, 10, 5, 32767))  # ZR held
        self.until(lambda: SwitchRumbleTest.reports(self, self.hidraw))
        self.sup.set_state("launching")
        self.until(lambda: self.svc.state == "launching")
        self.assertEqual(self.svc.testing, {})
        self.assertEqual(SwitchRumbleTest.reports(self, self.hidraw)[-1][2:], ci.switch_motor(0) * 2)
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")
        n = len(SwitchRumbleTest.reports(self, self.hidraw))
        sdl.queue.append((S.CAXIS, 10, 4, 32767))  # ZL, in the game
        self.settle(0.3)
        self.assertEqual(len(SwitchRumbleTest.reports(self, self.hidraw)), n, "nothing written during the game")
        self.assertEqual(self.ask(cmd="test_pad", key="sdl-10")["error"], "the game has the pads")
        self.assertTrue(self.ask(cmd="test_pad", key=None)["ok"], "stopping is always fine")

    def test_quiet_presses_are_logged_without_their_action(self):
        """The launcher's password keyboard: the presses in order would spell
        the password, so they're logged unnamed while it's up."""
        self.start()
        self.add_pad(10, "pad-a")
        self.tap(10, "left")
        self.assertTrue(self.ask(cmd="quiet", on=True)["ok"])
        for a in ("right", "confirm", "down", "x"):
            self.tap(10, a)
        self.until(lambda: len(self.ui.events("press")) == 5)
        self.assertEqual(self.ui.presses(), ["left", "right", "confirm", "down", "x"], "the launcher still hears them")
        self.ask(cmd="quiet", on=False)
        self.tap(10, "up")
        self.until(lambda: len(self.ui.events("press")) == 6)
        presses = [r.get("action") for r in self.logged() if r["kind"] == "press"]
        self.assertEqual(presses, ["left", None, None, None, None, "up"])
        self.assertFalse(self.ask(cmd="quiet", on="yes")["ok"])
        # It ends with the client that asked.
        self.ask(cmd="quiet", on=True)
        self.ui.sock.close()
        self.ui = None
        self.until(lambda: self.svc.quiet is None)

    def test_secret_entry_is_private_to_the_requesting_connection(self):
        self.start()
        self.add_pad(10, "pad-a")
        other = UI(self.args.listen)
        self.addCleanup(other.sock.close)
        self.assertTrue(self.ask(cmd="quiet", on=True)["ok"])
        for value in (True, False):
            self.assertFalse(self.ask(other, cmd="quiet", on=value)["ok"])
        self.ask(other, cmd="test_pad", key="pad-a")
        for action in ("left", "confirm", "x", "right"):
            self.tap(10, action)
        self.until(lambda: len(self.ui.events("release")) == 4)
        self.ask(other, cmd="status")
        for kind in ("press", "release", "pad_state"):
            self.assertEqual(other.events(kind), [])
        self.assertFalse(any("via" in r for r in self.logged() if r["kind"] == "press"))
        self.assertTrue(self.ask(cmd="quiet", on=False)["ok"])
        self.tap(10, "up")
        self.until(lambda: other.read() or other.presses())
        self.assertEqual(other.presses(), ["up"])

    def test_asleep_home_only_wakes_the_screen(self):
        """The screen off: the press that wakes it does
        nothing else, so Home doesn't resume the suspended game. Any press
        wakes it, and still goes out: the launcher drops it."""
        self.start(state="paused")
        self.add_pad(10, "pad-a")
        self.assertEqual(self.ask(cmd="screen", asleep=True), {"reply_to": "screen", "ok": True, "asleep": True})
        self.tap(10, "home")
        self.until(lambda: self.ui.events("release"))
        self.assertIsNone(self.ui.events("press")[-1]["sent"])
        self.assertIsNone(self.svc.asleep, "the press woke it")
        self.assertEqual(self.sup.sent("resume"), [])
        self.tap(10, "home")
        self.until(lambda: self.svc.state == "running")
        self.sup.set_state("idle")
        self.until(lambda: self.svc.state == "idle")
        self.ask(cmd="screen", asleep=True)
        self.tap(10, "down")
        self.until(lambda: "down" in self.ui.presses())
        self.assertIsNone(self.svc.asleep)
        self.ask(cmd="screen", asleep=True)
        self.assertEqual(self.ask(cmd="screen", asleep=False)["asleep"], False)
        self.assertIsNone(self.svc.asleep)
        self.assertFalse(self.ask(cmd="screen", asleep="yes")["ok"])
        screen = [(r["asleep"], r.get("why")) for r in self.logged() if r["kind"] == "screen"]
        self.assertEqual(screen, [(True, None), (False, "press"), (True, None), (False, "press"),
                                  (True, None), (False, None)])

    def test_asleep_and_a_pad_test_end_with_their_client(self):
        self.start(state="paused")
        self.add_pad(10, "pad-a")
        other = UI(self.args.listen)
        self.ask(other, cmd="screen", asleep=True)
        self.ask(other, cmd="test_pad", key="pad-a")
        self.until(lambda: other.read() or other.events("pad_state"))
        self.assertEqual(other.events("pad_state")[0]["buttons"], [], "a pad without SDL: what's been seen")
        self.ask(cmd="screen", asleep=False)  # another client can say it's awake
        self.ask(other, cmd="screen", asleep=True)
        other.sock.close()
        self.until(lambda: self.svc.asleep is None and not self.svc.testing)
        self.tap(10, "home")
        self.until(lambda: self.svc.state == "running")
        self.assertEqual([r.get("why") for r in self.logged() if r["kind"] == "screen" and not r["asleep"]],
                         [None, "client gone"])

    def clones(self):
        """Stand-in clones (virtualpad.VirtualPad) that publish a file for a
        node in pads_dir, named for the slot as a clone's is: -> (what
        happened, in order; pads_dir)."""
        made = []
        pads_dir = os.path.join(self.tmp, "pads")
        self.args.pads_dir = pads_dir

        class Clone:
            def __init__(clone, slot, source, home_button=None, pads_dir=None, stick_axes=None):
                clone.slot, clone.source, clone.pads_dir = slot, source, pads_dir
                clone.node, clone.published = f"event{40 + slot}", None  # the kernel's
                clone.dev = (13, 104 + slot)
                clone.r, clone.w = os.pipe()
                os.set_blocking(clone.r, False)
                clone.pending, clone.read_on = [], []
                made.append(("made", slot, source))

            @property
            def fd(clone):
                return clone.r

            @property
            def path(clone):
                return os.path.join(clone.pads_dir, f"event{clone.slot}")

            def publish(clone):
                os.makedirs(clone.pads_dir, exist_ok=True)
                clone.published = clone.path
                open(clone.published, "w").close()
                made.append(("published", clone.slot))
                return clone.published

            def zero(clone):
                pass

            def play(clone, *plays):
                """A game's upload and play: the clone's fd readable."""
                clone.pending.extend(plays)
                os.write(clone.w, b"x")

            def read_ff(clone):
                try:
                    os.read(clone.r, 64)
                except BlockingIOError:
                    pass
                clone.read_on.append(threading.current_thread().name)
                plays, clone.pending[:] = list(clone.pending), []
                return plays

            def close(clone):
                os.remove(clone.published)
                os.close(clone.r)
                os.close(clone.w)
                made.append(("closed", clone.slot))
        orig = ci.virtualpad.VirtualPad
        ci.virtualpad.VirtualPad = Clone
        self.addCleanup(setattr, ci.virtualpad, "VirtualPad", orig)
        return made, pads_dir

    def test_pads_ready_once_a_launching_games_clones_are_published(self):
        """As a game launches each slot's clone is made and
        published, in slot order, and then pads_ready names their nodes, in
        slot order: the supervisor starts the game on it, so a game that
        looks for pads only as it starts finds them."""
        made, pads_dir = self.clones()
        self.start()
        self.assertIs(self.sup.sent("status")[0].get("makes_pads"), True)
        self.svc.pad_added(ci.Pad(10, None, "pad-a", "event-a", "Pad a", 8, True))
        self.svc.pad_added(ci.Pad(11, None, "pad-b", "event-b", "Pad b", 8, True))
        self.ask(cmd="set_slots", slots={"0": "pad-b", "1": "pad-a"})
        self.sup.set_state("launching")
        self.until(lambda: self.sup.sent("pads_ready"))
        # Named for the slot, not the kernel's node (event40, event41): the
        # game numbers its pads by their names.
        nodes = [os.path.join(pads_dir, "event0"), os.path.join(pads_dir, "event1")]
        self.assertEqual(self.sup.sent("pads_ready")[0]["pads"], [{"slot": 0, "node": nodes[0], "dev": [13, 104]},
                                                                  {"slot": 1, "node": nodes[1], "dev": [13, 105]}])
        self.assertEqual(self.sup.pads_seen, [[(0, nodes[0], True), (1, nodes[1], True)]],
                         "every node there before pads_ready")
        self.assertEqual(made, [("made", 0, "event-b"), ("published", 0), ("made", 1, "event-a"),
                                ("published", 1)])
        # Once a launch: not as it runs, nor for a restart's launching, which
        # keeps the clones it has.
        for state in ("running", "paused", "launching", "running"):
            self.sup.set_state(state)
            self.until(lambda: self.svc.state == state)
        self.settle(0.1)
        self.assertEqual(len(self.sup.sent("pads_ready")), 1)
        self.sup.set_state("idle")
        self.until(lambda: ("closed", 1) in made)
        self.assertEqual(os.listdir(pads_dir), [])
        self.assertEqual([r["kind"] for r in self.logged() if r["kind"] == "pads_ready"], ["pads_ready"])

    def test_session_clears_lights_on_spares_and_waiting_pads_until_they_get_a_slot(self):
        self.clones()
        self.start()
        shown = {}

        def connect(i):
            self.svc.pad_added(ci.Pad(i, None, f"pad-{i}", f"event-{i}", "Pad", 8, True))

        def show(node, slot):
            shown[node] = slot
            return True

        with patch.object(ci, "set_pad_leds", show):
            connect(10)
            connect(11)
            self.assertEqual(shown, {"event-10": 0, "event-11": 1})
            self.sup.send({"event": "state", "state": "launching", "pad_session": "launch",
                           "gate_new_pads": True, "assigned_slots": {"0": "pad-10"},
                           "waiting_keys": ["pad-11"], "max_players": 2})
            self.until(lambda: self.sup.sent("pads_ready"))
            self.assertIsNone(shown["event-11"])
            self.sup.set_state("running")
            self.until(lambda: self.svc.state == "running")
            connect(12)
            self.assertIsNone(shown["event-12"], "a new pad may have kernel-assigned lights")
            self.sup.set_state("paused")
            self.until(lambda: self.svc.state == "paused")
            self.sup.send({"event": "accept_pad", "key": "pad-12", "slot": 1, "pad_session": "launch"})
            self.until(lambda: self.sup.sent("pad_accepted"))
            self.assertEqual(shown, {"event-10": 0, "event-11": None, "event-12": 1})
            self.sup.set_state("idle")
            self.until(lambda: self.svc.state == "idle")
            self.assertEqual(shown, {"event-10": 0, "event-11": 2, "event-12": 1})

    def test_session_gates_new_pads_and_restores_existing_slots(self):
        made, _ = self.clones()
        self.start()

        def connect(i):
            self.svc.pad_added(ci.Pad(i, None, f"pad-{i}", f"event-{i}", "Pad", 8, True))

        connect(10)
        connect(11)
        self.sup.send({"event": "state", "state": "launching", "pad_session": "launch", "gate_new_pads": True,
                       "assigned_slots": {"1": "pad-11"}, "waiting_keys": ["pad-10"], "max_players": 3})
        self.until(lambda: self.sup.sent("pads_ready"))
        self.assertEqual(list(self.svc.virtual), [1])
        self.assertEqual(self.sup.sent("pad_join_pending"), [])
        connect(12)
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")
        connect(13)
        self.sup.send({"event": "state", "state": "paused", "pause_reason": "player_join"})
        self.until(lambda: self.svc.state == "paused")
        connect(14)
        self.until(lambda: len(self.sup.sent("pad_join_pending")) == 3)
        self.assertEqual([p["key"] for p in self.sup.sent("pad_join_pending")], ["pad-12", "pad-13", "pad-14"])
        self.assertEqual(list(self.svc.virtual), [1])
        self.svc.pad_removed(13)
        self.until(lambda: self.sup.sent("pad_join_cancelled"))
        self.sup.send({"event": "accept_pad", "key": "pad-12", "slot": 0, "pad_session": "launch"})
        self.until(lambda: self.sup.sent("pad_accepted"))
        self.assertEqual(self.svc.game_slot("pad-12"), 0)
        self.svc.pad_removed(12)
        connect(12)
        self.assertEqual(self.svc.game_slot("pad-12"), 0)
        self.assertEqual(made.count(("published", 0)), 1)
        self.svc.home("pad-11", 1, "button")
        self.until(lambda: self.sup.sent("home"))
        self.assertFalse(self.sup.sent("resume"))
        self.sup.set_state("idle")
        self.until(lambda: not self.svc.virtual)
        self.assertFalse(self.svc.pending_pads)

    def test_home_leaves_reconnect_overlay_without_thawing(self):
        self.start()
        self.add_pad(10, "pad-a")
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")
        self.sup.send({"event": "state", "state": "paused", "pause_reason": "pad_lost"})
        self.until(lambda: self.svc.state == "paused")
        self.tap(10, "home")
        self.until(lambda: self.sup.sent("home"))
        self.assertFalse(self.sup.sent("resume"))
        self.sup.set_state("paused")
        self.until(lambda: not self.svc.pause_overlay)
        self.tap(10, "home")
        self.until(lambda: self.sup.sent("resume"))

    def test_pad_lost_says_the_games_slot(self):
        """A pad that comes during a game takes the next free slot, the
        game's, which the supervisor's slots (the library's) never had:
        pad_lost says the slot, so the supervisor pauses the game for it as
        for any other. Removed or gone silent."""
        self.start()
        self.add_pad(10, "pad-a")
        self.sup.set_state("launching")
        self.until(lambda: self.svc.state == "launching")
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")
        self.add_pad(11, "pad-b")
        self.add_pad(12, "pad-c")
        self.assertEqual((self.svc.game_slot("pad-b"), self.svc.game_slot("pad-c")), (1, 2))
        self.assertIsNone(self.svc.slots.of("pad-b"), "the library's numbering has no slot for it")
        self.svc.pad_removed(11)
        self.until(lambda: self.sup.sent("pad_lost"))
        silent, poll = [(["pad-c"], [])], self.svc.watch.poll  # pad-c goes silent, once
        self.svc.watch.poll = lambda now: silent.pop() if silent else poll(now)
        self.svc.check_silence(time.monotonic())
        self.until(lambda: len(self.sup.sent("pad_lost")) == 2)
        self.assertEqual([(m["key"], m["why"], m["slot"]) for m in self.sup.sent("pad_lost")],
                         [("pad-b", "removed", 1), ("pad-c", "silent", 2)])

    def test_pads_ready_with_no_pads_too(self):
        """No pads here, or none that could be cloned: pads_ready says so at
        once, and the game needn't wait for the supervisor's timeout."""
        made, _ = self.clones()
        self.start()
        self.sup.set_state("launching")
        self.until(lambda: self.sup.sent("pads_ready"))
        self.assertEqual(self.sup.sent("pads_ready")[0]["pads"], [])
        self.assertEqual(made, [])

    def test_a_games_rumble_is_answered_off_the_loop_and_played_on_it(self):
        """A game's force-feedback upload waits in the kernel, holding its
        thread and its pad node, until it's answered: the force-feedback
        thread answers it with the loop not running at all (here no step
        until it has). What the game played reaches the real pad's motors
        from the loop."""
        made, _ = self.clones()
        self.start()
        self.svc.pad_added(ci.Pad(10, None, "pad-a", "event-a", "Pad a", 8, True))
        self.sup.set_state("launching")
        self.until(lambda: self.sup.sent("pads_ready"))
        clone = self.svc.virtual[0]
        clone.play((0xC000, 0x4000, 300))
        deadline = time.monotonic() + 2
        while not clone.read_on and time.monotonic() < deadline:
            time.sleep(0.01)  # no step: the loop does nothing meanwhile
        self.assertEqual(clone.read_on, ["force-feedback"])
        self.until(lambda: [r for r in self.logged() if r["kind"] == "motors"])
        [m] = [r for r in self.logged() if r["kind"] == "motors"]
        self.assertEqual((m["key"], m["on"], m["low"], m["high"]), ("pad-a", True, 0xC000, 0x4000))
        # Played just as its game ends: answered, but the clone's gone by
        # the time the loop looks, and nothing reaches the pad.
        self.svc.set_motors(self.svc.pad_of("pad-a"), 0, 0, time.monotonic())
        clone.play((0xFFFF, 0xFFFF, 0))
        deadline = time.monotonic() + 2
        while len(clone.read_on) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.svc.drop_virtual()
        self.assertIn(("closed", 0), made)
        self.settle(0.2)
        self.assertEqual(len([r for r in self.logged() if r["kind"] == "motors" and r["on"]]), 1)

    def test_supervisor_loss_stops_rumble_and_releases_all_game_pads(self):
        made, pads_dir = self.clones()
        self.start()
        self.svc.pad_added(ci.Pad(10, None, "pad-a", "event-a", "Pad a", 8, True))
        self.svc.pad_added(ci.Pad(11, None, "pad-b", "event-b", "Pad b", 8, True))
        self.sup.set_state("running")
        self.until(lambda: len(self.svc.virtual) == 2)
        self.svc.pad_removed(11)  # the game still holds its slot
        self.svc.virtual[0].play((100, 200, 0))
        self.until(lambda: self.svc.pads[10].motors == (100, 200))
        self.sup.close()
        self.until(lambda: self.svc.sup is None)
        self.assertEqual(self.svc.pads[10].motors, (0, 0))
        self.assertEqual(self.svc.virtual, {})
        self.assertEqual(self.svc.ff.pads, {})
        self.assertEqual(os.listdir(pads_dir), [])
        self.assertEqual(self.svc.slots.wire(), {"0": "pad-a"})

        self.svc.pad_removed(10)
        self.svc.pad_added(ci.Pad(12, None, "pad-c", "event-c", "Pad c", 8, True))
        os.remove(self.sup_path)
        self.sup = FakeSupervisor(self.sup_path, "idle")
        self.until(lambda: self.svc.synced)
        self.sup.set_state("launching")
        self.until(lambda: self.sup.sent("pads_ready"))
        self.assertEqual(self.sup.pads_seen, [[(0, os.path.join(pads_dir, "event0"), True)]])
        self.assertIn(("made", 0, "event-c"), made)

    def test_failed_pads_ready_discards_the_rest_of_the_supervisor_batch(self):
        self.clones()
        self.start()
        self.svc.pad_added(ci.Pad(10, None, "pad-a", "event-a", "Pad a", 8, True))
        self.until(lambda: self.sup.slots.get("0", {}).get("key") == "pad-a")
        batch = [{"event": "state", "state": state} for state in ("launching", "running")]
        sup = self.svc.sup
        with patch.object(sup, "lines", return_value=batch), patch.object(sup, "send", return_value=False):
            self.svc.sup_io(ci.selectors.EVENT_READ)
        self.assertIsNone(self.svc.state)
        self.assertEqual(self.svc.virtual, {})

    def test_pads_ready_after_a_restart_of_this_service_mid_launch(self):
        """Restarted while a launch waits for its pads: the status reply
        says launching, the clones are made again, and pads_ready goes."""
        made, pads_dir = self.clones()
        self.svc.pad_added(ci.Pad(10, None, "pad-a", "event-a", "Pad a", 8, True))
        self.start(state="launching", slots={"0": {"key": "pad-a", "connected": True}})
        self.until(lambda: self.sup.sent("pads_ready"))
        self.assertEqual(self.sup.pads_seen, [[(0, os.path.join(pads_dir, "event0"), True)]])
        self.assertEqual(made, [("made", 0, "event-a"), ("published", 0)])

    def test_a_player_order_survives_a_restart_of_this_service(self):
        """Set while a game is suspended: the
        supervisor keeps it too, so a restarted couchmix-input picks it up
        from status as if it had been set here: on the LEDs, and the
        numbering once the game ends."""
        self.start()
        self.add_pad(10, "pad-a")
        self.add_pad(11, "pad-b")
        self.sup.set_state("launching")
        self.sup.set_state("running")
        self.sup.set_state("paused")
        self.until(lambda: self.svc.state == "paused")
        self.ask(cmd="set_slots", slots={"0": "pad-b", "1": "pad-a"})
        self.until(lambda: self.sup.later)
        later = self.sup.sent("set_pads")[-1]
        self.assertEqual((later["pads"], later["later"]), ({"0": "pad-b", "1": "pad-a"}, True))
        self.svc.close()
        self.ui.sock.close()
        self.ui = None
        shown = {}
        orig = ci.set_pad_leds
        ci.set_pad_leds = lambda node, slot: shown.__setitem__(node, slot) or True
        self.addCleanup(setattr, ci, "set_pad_leds", orig)
        self.svc = ci.Service(self.args)
        self.svc.listen()
        self.svc.pad_added(ci.Pad(10, None, "pad-a", "event-a", "Pad a", 8, True))
        self.svc.pad_added(ci.Pad(11, None, "pad-b", "event-b", "Pad b", 8, True))
        self.until(lambda: self.svc.synced)
        self.assertTrue(self.svc.ordered)
        self.assertEqual(self.svc.slots.wire(), {"0": "pad-b", "1": "pad-a"})
        self.assertEqual(shown, {"event-a": 1, "event-b": 0}, "the new order on the LEDs")
        self.assertEqual({p["key"]: p["slot"] for p in self.svc.pad_list()}, {"pad-a": 0, "pad-b": 1},
                         "the game's numbering while it's suspended")
        self.sup.set_state("idle")
        self.until(lambda: self.svc.state == "idle")
        self.until(lambda: not self.sup.sent("set_pads")[-1].get("later"))
        self.assertEqual(self.sup.sent("set_pads")[-1]["pads"], {"0": "pad-b", "1": "pad-a"})
        self.assertEqual(self.svc.slots.wire(), {"0": "pad-b", "1": "pad-a"})
        self.assertFalse(self.svc.ordered)

    def test_is_bluetooth_node(self):
        root = os.path.join(self.tmp, "sys-input")
        for node, bustype, want in (
            ("event10", "0005", True),
            ("event11", "0003", False),
            ("event12", "0013", False),
            ("event13", "", None),
        ):
            d = os.path.join(root, node, "device", "id")
            os.makedirs(d, exist_ok=True)
            if bustype:
                with open(os.path.join(d, "bustype"), "w") as f:
                    f.write(bustype + "\n")
            self.assertEqual(ci.is_bluetooth_node(node, root), want, node)
        self.assertIsNone(ci.is_bluetooth_node(None, root))

    def test_is_builtin_node_and_pad_detection(self):
        sys_root = os.path.join(self.tmp, "sys")
        sys_input = os.path.join(sys_root, "class", "input")
        udev_data = os.path.join(self.tmp, "udev-data")
        os.makedirs(udev_data, exist_ok=True)

        def make_node(node, major, minor, *, bustype="0003", udev_lines=()):
            d = os.path.join(sys_input, node, "device", "id")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(sys_input, node, "dev"), "w") as f:
                f.write(f"{major}:{minor}\n")
            with open(os.path.join(d, "bustype"), "w") as f:
                f.write(bustype + "\n")
            if udev_lines is not None:
                with open(os.path.join(udev_data, f"c{major}:{minor}"), "w") as f:
                    f.write("\n".join(udev_lines) + "\n")

        make_node("event1", 13, 65, udev_lines=("E:ID_INPUT_JOYSTICK=1", "E:COUCHMIX_BUILTIN_PAD=1"))
        make_node("event2", 13, 66, udev_lines=("E:ID_INPUT_JOYSTICK=1",))
        make_node("event3", 13, 67, bustype="0005", udev_lines=("E:COUCHMIX_BUILTIN_PAD=1",))
        make_node("event4", 13, 68, udev_lines=None)
        os.makedirs(os.path.join(sys_input, "event5"), exist_ok=True)
        with open(os.path.join(sys_input, "event5", "dev"), "w") as f:
            f.write("../bad:dev\n")

        self.assertTrue(ci.is_builtin_node("event1", sys_input, udev_data))
        self.assertFalse(ci.is_builtin_node("event2", sys_input, udev_data))
        self.assertFalse(ci.is_builtin_node("event4", sys_input, udev_data))
        self.assertFalse(ci.is_builtin_node("event5", sys_input, udev_data))
        self.assertFalse(ci.is_builtin_node(None, sys_input, udev_data))

        self.assertTrue(ci.is_builtin_pad(0x2020, 0x3001, "AYN Odin2 Gamepad"))
        self.assertTrue(ci.is_builtin_pad(0x2020, 0x3001, "AYN Odin3 Gamepad"))
        self.assertFalse(ci.is_builtin_pad(0x045E, 0x028E, "Xbox 360 Controller", "event2", sys_input, udev_data))
        self.assertTrue(ci.is_builtin_pad(0x045E, 0x028E, "Handheld USB Pad", "event1", sys_input, udev_data))

        # rescan tags udev-marked wired pads as builtin, but never Bluetooth pads.
        self.args.sys = sys_root
        self.args.udev_data = udev_data
        sdl = self.svc.sdl = FakeSDL()
        self.start()
        sdl.plug(0, 10, "Handheld USB Pad", node="event1", ctype=1, vendor=0x045E, product=0x028E)
        sdl.plug(1, 11, "USB Controller", node="event2", ctype=1, vendor=0x045E, product=0x028E)
        sdl.plug(2, 12, "AYN Odin3 Gamepad", node="event3", ctype=0, vendor=0x2020, product=0x3001)
        self.svc.pump(time.monotonic())
        self.until(lambda: len(self.ui.events("pads")[-1]["pads"]) == 3)
        by_name = {p["name"]: p["builtin"] for p in self.ui.events("pads")[-1]["pads"]}
        self.assertEqual(by_name, {"Handheld USB Pad": True, "USB Controller": False, "AYN Odin3 Gamepad": False})

    def test_pad_idle_skips_sole_in_game_pad_when_unassigned_builtin_spare_exists(self):
        self.args.pad_idle_timeout = 10.0
        self.start()
        builtin = ci.Pad(10, None, "builtin-pad", None, "AYN Odin3 Gamepad", 8, True, "nintendo")
        builtin.builtin = True
        bt1 = ci.Pad(11, None, "bt-1", None, "Pro Controller", 8, True, "nintendo")
        bt1.wireless = True
        bt2 = ci.Pad(12, None, "bt-2", None, "Pro Controller", 8, True, "nintendo")
        bt2.wireless = True
        for p in (builtin, bt1, bt2):
            self.svc.pad_added(p)

        self.sup.send({
            "event": "state", "state": "launching",
            "gate_new_pads": True, "max_players": 4, "pad_session": "s1",
            "assigned_slots": {"0": "bt-1"}, "waiting_keys": ["builtin-pad", "bt-2"],
        })
        self.until(lambda: self.svc.state == "launching" and self.svc.gate_new_pads)
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")

        now = time.monotonic()
        for p in (builtin, bt1, bt2):
            p.last_active = now - 30.0
        self.svc.check_idle(now)
        self.until(lambda: self.ui.events("pad_idle"))
        # Unassigned wireless spare bt-2 times out, while sole in-game pad bt-1 and builtin do not.
        self.assertEqual([e["key"] for e in self.ui.events("pad_idle")], ["bt-2"])
        self.assertFalse(bt1.idle)
        self.assertFalse(builtin.idle)
        self.assertTrue(bt2.idle)

    def test_docked_builtin_spare_is_held_silently_while_new_bt_pad_triggers_join(self):
        made, _ = self.clones()
        self.start()
        builtin = ci.Pad(10, None, "builtin-pad", "event0", "AYN Odin3 Gamepad", 8, True, "nintendo")
        builtin.builtin = True
        bt1 = ci.Pad(11, None, "bt-1", "event1", "Pro Controller", 8, True, "nintendo")
        bt1.wireless = True
        self.svc.pad_added(builtin)
        self.svc.pad_added(bt1)
        self.assertEqual(self.svc.slots.wire(), {"0": "builtin-pad", "1": "bt-1"})

        self.sup.send({
            "event": "state", "state": "launching",
            "gate_new_pads": True, "max_players": 4, "pad_session": "s2",
            "assigned_slots": {"0": "bt-1"}, "waiting_keys": ["builtin-pad"],
        })
        self.until(lambda: self.svc.state == "launching" and self.svc.gate_new_pads)
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")
        self.assertEqual(made, [("made", 0, "event1"), ("published", 0)])
        self.assertEqual(self.sup.sent("pad_join_pending"), [])

        # A brand-new BT controller connecting mid-game still prompts to join.
        bt2 = ci.Pad(12, None, "bt-2", "event2", "Pro Controller", 8, True, "nintendo")
        bt2.wireless = True
        self.svc.pad_added(bt2)
        self.until(lambda: self.sup.sent("pad_join_pending"))
        self.assertEqual([m["key"] for m in self.sup.sent("pad_join_pending")], ["bt-2"])

        # After exit, bt-1 keeps slot 0 and the built-in pad takes slot 1.
        self.sup.set_state("idle")
        self.until(lambda: self.svc.state == "idle")
        self.assertEqual(self.svc.slots.wire(), {"0": "bt-1", "1": "builtin-pad", "2": "bt-2"})

    def test_docked_suppresses_builtin_pad_when_external_present_and_compacts_slots(self):
        self.start()
        builtin = ci.Pad(10, None, "builtin-pad", None, "AYN Odin3 Gamepad", 8, True, "nintendo")
        builtin.builtin = True
        bt1 = ci.Pad(11, None, "bt-1", None, "Pro Controller", 8, True, "nintendo")
        bt1.wireless = True
        bt2 = ci.Pad(12, None, "bt-2", None, "DualSense", 8, True, "playstation")
        bt2.wireless = True

        # Docked with ONLY built-in pad: stays active in slot 0 (display glasses / pairing fallback).
        self.svc.pad_added(builtin)
        self.assertEqual(self.ask(cmd="docked", docked=True), {"reply_to": "docked", "ok": True, "docked": True})
        self.until(lambda: self.sup.sent("set_docked") and self.sup.docked is True)
        self.assertEqual(self.svc.slots.wire(), {"0": "builtin-pad"})
        self.assertEqual([p["key"] for p in self.svc.pad_list()], ["builtin-pad"])

        # Hold a button on the built-in pad, then connect bt-1 while docked:
        # built-in emits its release, suppresses cleanly, and bt-1 compacts to slot 0.
        self.svc.emit(self.svc.actions.button(10, "confirm", True, time.monotonic()))
        self.until(lambda: any(e.get("action") == "confirm" for e in self.ui.events("press")))
        self.svc.pad_added(bt1)
        self.until(lambda: [p["key"] for p in self.ui.events("pads")[-1]["pads"]] == ["bt-1"])
        self.assertEqual(self.svc.slots.wire(), {"0": "bt-1"})
        self.assertEqual(self.svc.pad_list()[0]["slot"], 0)
        self.assertIn("builtin-pad", self.svc.suppressed)
        self.assertTrue(any(e.get("key") == "builtin-pad" and e.get("action") == "confirm"
                            for e in self.ui.events("release")))
        # Suppressed built-in pad cannot be tested and its presses/Home are ignored.
        self.assertFalse(self.ask(cmd="test_pad", key="builtin-pad")["ok"])
        presses_before = len(self.ui.events("press"))
        self.svc.emit(self.svc.actions.button(10, "confirm", True, time.monotonic()))
        self.svc.emit(self.svc.actions.button(10, "home", True, time.monotonic()))
        self.svc.step(0.02)
        self.assertEqual(len(self.ui.events("press")), presses_before)

        # Client disconnect does NOT clear docked physical state.
        self.ui.sock.close()
        self.ui = None
        self.until(lambda: not self.svc.clients)
        self.assertTrue(self.svc.docked)
        self.assertIn("builtin-pad", self.svc.suppressed)
        self.ui = UI(self.args.listen)
        self.until(lambda: self.ui.events("pads"))
        self.assertEqual([p["key"] for p in self.ui.events("pads")[-1]["pads"]], ["bt-1"])

        # Undocking restores built-in pad in slot 1; re-docking with 2 BT pads compacts both to 0 and 1.
        self.assertTrue(self.ask(cmd="docked", docked=False)["ok"])
        self.until(lambda: [p["key"] for p in self.ui.events("pads")[-1]["pads"]] == ["bt-1", "builtin-pad"])
        self.svc.pad_added(bt2)
        self.svc.command({"cmd": "set_slots", "slots": {"0": "builtin-pad", "1": "bt-1", "2": "bt-2"}})
        self.assertEqual(self.svc.slots.wire(), {"0": "builtin-pad", "1": "bt-1", "2": "bt-2"})
        self.assertTrue(self.ask(cmd="docked", docked=True)["ok"])
        self.assertEqual(self.svc.slots.wire(), {"0": "bt-1", "1": "bt-2"})
        self.assertEqual([(p["key"], p["slot"]) for p in self.svc.pad_list()], [("bt-1", 0), ("bt-2", 1)])

        # Dropping all external pads while docked restores the built-in pad in slot 0.
        self.svc.pad_removed(11)
        self.svc.pad_removed(12)
        self.assertEqual(self.svc.slots.wire(), {"0": "builtin-pad"})
        self.assertEqual([(p["key"], p["slot"]) for p in self.svc.pad_list()], [("builtin-pad", 0)])
        self.assertNotIn("builtin-pad", self.svc.suppressed)

    def test_docked_mid_game_handover_when_builtin_is_p1_and_2p_coop_protection(self):
        made, _ = self.clones()
        self.start()
        builtin = ci.Pad(10, None, "builtin-pad", "event0", "AYN Odin3 Gamepad", 8, True, "nintendo")
        builtin.builtin = True
        builtin.identity = {"vendor": "2020", "product": "3001"}
        bt1 = ci.Pad(11, None, "bt-1", "event1", "Pro Controller", 8, True, "nintendo")
        bt1.wireless = True
        bt1.identity = {"vendor": "057e", "product": "2009"}
        bt2 = ci.Pad(12, None, "bt-2", "event2", "DualSense", 8, True, "playstation")
        bt2.wireless = True
        bt2.identity = {"vendor": "054c", "product": "0ce6"}

        # Start undocked solo multi-profile game with Odin as P1.
        self.svc.pad_added(builtin)
        self.sup.send({
            "event": "state", "state": "launching",
            "gate_new_pads": True, "max_players": 4, "pad_session": "s-dock",
            "assigned_slots": {"0": "builtin-pad"}, "waiting_keys": [],
        })
        self.until(lambda: self.svc.state == "launching" and self.svc.gate_new_pads)
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")

        # Dock without any BT pad yet: Odin stays active as P1.
        self.assertTrue(self.ask(cmd="docked", docked=True)["ok"])
        self.assertNotIn("builtin-pad", self.svc.suppressed)
        self.assertEqual(self.svc.game_slots, {0: {"key": "builtin-pad", "connected": True}})

        # Turn on BT1 while docked: BT1 seamlessly takes over slot 0, Odin suppresses, no join prompt.
        made.clear()
        self.svc.pad_added(bt1)
        self.until(lambda: self.sup.sent("slot_handover"))
        ho = self.sup.sent("slot_handover")[-1]
        self.assertEqual((ho["slot"], ho["key"], ho["old_key"], ho["reason"], ho["old_suppressed"], ho["recreated"]),
                         (0, "bt-1", "builtin-pad", "dock_handover", True, True))
        self.assertEqual(self.sup.sent("pad_join_pending"), [])
        self.assertEqual(self.svc.game_slots, {0: {"key": "bt-1", "connected": True}})
        self.assertIn("builtin-pad", self.svc.suppressed)
        self.assertIn(("made", 0, "event1"), made)
        self.assertEqual([p["key"] for p in self.svc.pad_list()], ["bt-1"])

        # End game, undock, start 2P co-op (Odin = P1, BT1 = P2): docking must NOT evict Odin.
        self.sup.set_state("idle")
        self.until(lambda: self.svc.state == "idle")
        self.assertTrue(self.ask(cmd="docked", docked=False)["ok"])
        self.sup.send({
            "event": "state", "state": "launching",
            "gate_new_pads": True, "max_players": 4, "pad_session": "s-2p",
            "assigned_slots": {"0": "builtin-pad", "1": "bt-1"}, "waiting_keys": [],
        })
        self.until(lambda: self.svc.state == "launching" and self.svc.game_slot("builtin-pad") == 0)
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")
        ho_before = len(self.sup.sent("slot_handover"))
        self.assertTrue(self.ask(cmd="docked", docked=True)["ok"])
        self.assertNotIn("builtin-pad", self.svc.suppressed)
        self.assertEqual(self.svc.game_slots[0]["key"], "builtin-pad")
        self.assertEqual(len(self.sup.sent("slot_handover")), ho_before)

        # If 2P co-op ends while still docked with Odin never replaced, Odin suppresses and BT1 compacts to slot 0.
        self.sup.set_state("idle")
        self.until(lambda: self.svc.state == "idle")
        self.assertEqual(self.svc.slots.wire(), {"0": "bt-1"})
        self.assertIn("builtin-pad", self.svc.suppressed)

        # Start 2P co-op again undocked (Odin = P1, BT1 = P2), dock, then connect free BT2:
        # BT2 takes over P1 from docked Odin, keeping BT1 in P2.
        self.assertTrue(self.ask(cmd="docked", docked=False)["ok"])
        self.sup.send({
            "event": "state", "state": "launching",
            "gate_new_pads": True, "max_players": 4, "pad_session": "s-2p-b",
            "assigned_slots": {"0": "builtin-pad", "1": "bt-1"}, "waiting_keys": [],
        })
        self.until(lambda: self.svc.state == "launching" and self.svc.game_slot("builtin-pad") == 0)
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")
        self.assertTrue(self.ask(cmd="docked", docked=True)["ok"])
        self.assertNotIn("builtin-pad", self.svc.suppressed)
        ho_before = len(self.sup.sent("slot_handover"))
        self.svc.pad_added(bt2)
        self.until(lambda: len(self.sup.sent("slot_handover")) == ho_before + 1)
        ho2 = self.sup.sent("slot_handover")[-1]
        self.assertEqual((ho2["key"], ho2["old_key"], ho2["old_suppressed"]), ("bt-2", "builtin-pad", True))
        self.assertEqual(self.svc.game_slots[0]["key"], "bt-2")
        self.assertEqual(self.svc.game_slots[1]["key"], "bt-1")
        self.assertIn("builtin-pad", self.svc.suppressed)

    def test_undocked_mid_game_standby_first_press_handover_and_redock_roundtrip(self):
        made, _ = self.clones()
        self.args.pad_idle_timeout = 10.0
        self.start()
        builtin = ci.Pad(10, None, "builtin-pad", "event0", "AYN Odin3 Gamepad", 8, True, "nintendo")
        builtin.builtin = True
        builtin.identity = {"vendor": "2020", "product": "3001"}
        bt1 = ci.Pad(11, None, "bt-1", "event1", "Pro Controller", 8, True, "nintendo")
        bt1.wireless = True
        bt1.identity = {"vendor": "057e", "product": "2009"}
        bt2 = ci.Pad(12, None, "bt-2", "event2", "DualSense", 8, True, "playstation")
        bt2.wireless = True
        bt2.identity = {"vendor": "054c", "product": "0ce6"}

        # Start solo docked game (BT1 = P1, Odin suppressed).
        self.svc.pad_added(builtin)
        self.svc.pad_added(bt1)
        self.assertTrue(self.ask(cmd="docked", docked=True)["ok"])
        self.sup.send({
            "event": "state", "state": "launching",
            "gate_new_pads": True, "max_players": 4, "pad_session": "s-undock",
            "assigned_slots": {"0": "bt-1"}, "waiting_keys": [],
        })
        self.until(lambda: self.svc.state == "launching" and self.svc.gate_new_pads)
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")

        # Undock while BT1 is still on: Odin enters standby (no join prompt yet, BT1 stays P1).
        self.assertTrue(self.ask(cmd="docked", docked=False)["ok"])
        self.assertNotIn("builtin-pad", self.svc.suppressed)
        self.assertIn("builtin-pad", self.svc.standby_builtin)
        self.assertEqual(self.sup.sent("pad_join_pending"), [])
        self.assertEqual(self.svc.game_slots, {0: {"key": "bt-1", "connected": True}})

        # Home on standby Odin pauses without hijacking P1 yet.
        self.tap(10, "home")
        self.until(lambda: self.svc.state == "paused")
        self.assertEqual(self.svc.game_slots[0]["key"], "bt-1")
        self.assertEqual(self.sup.sent("slot_handover"), [])
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")

        # First gameplay button press on undocked Odin takes over P1; BT1 becomes a silent spare.
        made.clear()
        self.tap(10, "confirm")
        self.until(lambda: self.sup.sent("slot_handover"))
        ho = self.sup.sent("slot_handover")[-1]
        self.assertEqual((ho["slot"], ho["key"], ho["old_key"], ho["reason"], ho["old_suppressed"], ho["recreated"]),
                         (0, "builtin-pad", "bt-1", "undock_press", False, True))
        self.assertEqual(self.svc.game_slots, {0: {"key": "builtin-pad", "connected": True}})
        self.assertNotIn("builtin-pad", self.svc.standby_builtin)
        self.assertIn("bt-1", self.svc.pending_pads)
        self.assertIn(("made", 0, "event0"), made)

        # Re-docking while BT1 is still connected hands P1 cleanly back to BT1 and suppresses Odin!
        self.assertTrue(self.ask(cmd="docked", docked=True)["ok"])
        self.until(lambda: len(self.sup.sent("slot_handover")) == 2)
        ho2 = self.sup.sent("slot_handover")[-1]
        self.assertEqual((ho2["key"], ho2["old_key"], ho2["reason"], ho2["old_suppressed"]),
                         ("bt-1", "builtin-pad", "dock_handover", True))
        self.assertIn("builtin-pad", self.svc.suppressed)
        self.assertNotIn("bt-1", self.svc.pending_pads)

        # Undock again, take P1 on Odin, then let displaced BT1 disconnect: NO pad_lost!
        self.assertTrue(self.ask(cmd="docked", docked=False)["ok"])
        self.tap(10, "confirm")
        self.until(lambda: len(self.sup.sent("slot_handover")) == 3)
        self.svc.pad_removed(11)
        self.until(lambda: self.sup.sent("pad_join_cancelled"))
        self.assertEqual(self.sup.sent("pad_lost"), [])

        # Multiplayer undock (2 BT pads): undocking stays quiet; pressing A on Odin joins as P3, doesn't steal P1.
        self.sup.set_state("idle")
        self.until(lambda: self.svc.state == "idle")
        bt1_new = ci.Pad(13, None, "bt-1", "event1", "Pro Controller", 8, True, "nintendo")
        bt1_new.wireless = True
        self.svc.pad_added(bt1_new)
        self.svc.pad_added(bt2)
        self.assertTrue(self.ask(cmd="docked", docked=True)["ok"])
        self.sup.send({
            "event": "state", "state": "launching",
            "gate_new_pads": True, "max_players": 4, "pad_session": "s-mp",
            "assigned_slots": {"0": "bt-1", "1": "bt-2"}, "waiting_keys": [],
        })
        self.until(lambda: self.svc.state == "launching" and self.svc.gate_new_pads)
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")
        self.assertTrue(self.ask(cmd="docked", docked=False)["ok"])
        self.assertIn("builtin-pad", self.svc.standby_builtin)
        self.assertEqual(self.sup.sent("pad_join_pending"), [])
        self.tap(10, "confirm")
        self.until(lambda: self.sup.sent("pad_join_pending"))
        self.assertEqual(self.sup.sent("pad_join_pending")[-1]["key"], "builtin-pad")
        self.assertEqual(self.svc.game_slots[0]["key"], "bt-1")

    def test_paused_takeover_for_bt_loss_silence_and_undocked_solo_resume(self):
        self.start()
        builtin = ci.Pad(10, None, "builtin-pad", "event0", "AYN Odin3 Gamepad", 8, True, "nintendo")
        builtin.builtin = True
        builtin.identity = {"vendor": "2020", "product": "3001"}
        bt1 = ci.Pad(11, None, "bt-1", "event1", "Pro Controller", 8, True, "nintendo")
        bt1.wireless = True
        bt1.identity = {"vendor": "057e", "product": "2009"}
        self.svc.pad_added(builtin)
        self.svc.pad_added(bt1)
        self.assertTrue(self.ask(cmd="docked", docked=True)["ok"])
        self.sup.send({
            "event": "state", "state": "launching",
            "gate_new_pads": True, "max_players": 4, "pad_session": "s-fb",
            "assigned_slots": {"0": "bt-1"}, "waiting_keys": [],
        })
        self.until(lambda: self.svc.state == "launching" and self.svc.gate_new_pads)
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")

        # 1. BT1 goes silent while docked -> supervisor pauses -> Odin un-suppresses into standby ->
        # resume_takeover succeeds even while BT1's kernel device is still present (silent).
        self.svc.watch.lost.add("bt-1")
        self.sup.set_state("paused")
        self.until(lambda: self.svc.state == "paused")
        self.assertNotIn("builtin-pad", self.svc.suppressed)
        self.assertIn("builtin-pad", self.svc.standby_builtin)
        self.assertEqual(self.sup.sent("pad_join_pending"), [])
        self.sup.send({"event": "resume_takeover", "key": "builtin-pad", "token": "t-silent",
                       "pad_session": "s-fb", "guest_slots": []})
        self.until(lambda: self.sup.sent("takeover_done"))
        done = self.sup.sent("takeover_done")[-1]
        self.assertTrue(done["swapped"])
        self.assertEqual(done["key"], "builtin-pad")
        self.assertTrue(done["old_connected"])
        self.assertEqual(self.svc.game_slots[0]["key"], "builtin-pad")
        # Returning to running while BT1 is still silent keeps Odin as P1 (does not hand back to dead BT1).
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")
        self.assertEqual(self.svc.game_slots[0]["key"], "builtin-pad")
        # Once BT1 comes back while still docked, BT1 smoothly takes P1 back!
        self.svc.watch.lost.discard("bt-1")
        self.svc.sync_suppressed()
        self.until(lambda: self.sup.sent("slot_handover"))
        self.assertEqual(self.svc.game_slots[0]["key"], "bt-1")
        self.assertIn("builtin-pad", self.svc.suppressed)

        # 2. Undocked solo game paused while BT1 is still connected: resuming from standby Odin takes P1!
        self.assertTrue(self.ask(cmd="docked", docked=False)["ok"])
        self.sup.set_state("paused")
        self.until(lambda: self.svc.state == "paused")
        self.assertIn("builtin-pad", self.svc.standby_builtin)
        self.sup.send({"event": "resume_takeover", "key": "builtin-pad", "token": "t-undock",
                       "pad_session": "s-fb", "guest_slots": []})
        self.until(lambda: len(self.sup.sent("takeover_done")) == 2)
        done2 = self.sup.sent("takeover_done")[-1]
        self.assertTrue(done2["swapped"])
        self.assertTrue(done2["old_connected"])
        self.assertEqual(self.svc.game_slots[0]["key"], "builtin-pad")
        self.assertIn("bt-1", self.svc.pending_pads)

        # 3. Docked BT disconnects completely while running: pad_lost fires, Odin enters standby (no pad_join_pending).
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")
        self.assertTrue(self.ask(cmd="docked", docked=True)["ok"])
        self.until(lambda: self.svc.game_slots[0]["key"] == "bt-1")
        self.svc.pad_removed(11)
        self.until(lambda: self.sup.sent("pad_lost"))
        self.assertEqual(self.sup.sent("pad_join_pending"), [])
        self.assertIn("builtin-pad", self.svc.standby_builtin)
        self.sup.set_state("paused")
        self.until(lambda: self.svc.state == "paused")
        self.sup.send({"event": "resume_takeover", "key": "builtin-pad", "token": "t-gone",
                       "pad_session": "s-fb", "guest_slots": []})
        self.until(lambda: len(self.sup.sent("takeover_done")) == 3)
        self.assertTrue(self.sup.sent("takeover_done")[-1]["swapped"])
        self.assertEqual(self.svc.game_slots[0]["key"], "builtin-pad")

    def test_undocked_solo_resume_hands_player_1_back_to_the_external_pad(self):
        self.clones()
        self.start()
        builtin = ci.Pad(10, None, "builtin-pad", "event0", "AYN Odin3 Gamepad", 8, True, "nintendo")
        builtin.builtin = True
        builtin.identity = {"vendor": "2020", "product": "3001"}
        bt1 = ci.Pad(11, None, "bt-1", "event1", "Pro Controller", 8, True, "nintendo")
        bt1.wireless = True
        bt1.identity = {"vendor": "057e", "product": "2009"}
        self.svc.pad_added(builtin)
        self.svc.pad_added(bt1)
        self.assertTrue(self.ask(cmd="docked", docked=True)["ok"])
        self.sup.send({
            "event": "state", "state": "launching",
            "gate_new_pads": True, "max_players": 4, "pad_session": "s-back",
            "assigned_slots": {"0": "bt-1"}, "waiting_keys": [],
        })
        self.until(lambda: self.svc.state == "launching" and self.svc.gate_new_pads)
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")
        self.assertTrue(self.ask(cmd="docked", docked=False)["ok"])
        self.tap(10, "confirm")
        self.assertEqual(self.svc.game_slots[0]["key"], "builtin-pad")

        # Presses in the game don't: the pad could be in a bag.
        self.tap(11, "confirm")
        self.assertEqual(self.svc.game_slots[0]["key"], "builtin-pad")

        def resume(key, n):
            self.sup.set_state("paused")
            self.until(lambda: self.svc.state == "paused")
            self.sup.send({"event": "resume_takeover", "key": key, "token": f"t{n}",
                           "pad_session": "s-back", "guest_slots": []})
            self.until(lambda: len(self.sup.sent("takeover_done")) == n)
            self.sup.set_state("running")
            self.until(lambda: self.svc.state == "running")
            return self.sup.sent("takeover_done")[-1]

        # Off and on again meanwhile, it can still take Player 1 back.
        self.svc.pad_removed(11)
        self.svc.pad_added(bt1)
        done = resume("bt-1", 1)
        self.assertEqual((done["swapped"], done["key"], done["old_key"], done["old_connected"]),
                         (True, "bt-1", "builtin-pad", True))
        self.assertEqual(self.svc.game_slots, {0: {"key": "bt-1", "connected": True}})
        self.assertIn(0, self.svc.virtual)

        # The built-in pad is ready to take over again, by a press or by Resume.
        self.tap(10, "confirm")
        self.assertEqual(self.svc.game_slots[0]["key"], "builtin-pad")
        self.assertTrue(resume("bt-1", 2)["swapped"])
        self.assertTrue(resume("builtin-pad", 3)["swapped"])
        self.assertTrue(resume("bt-1", 4)["swapped"])

        # A pad nobody took Player 1 from doesn't get it by resuming.
        bt2 = ci.Pad(12, None, "bt-2", "event2", "DualSense", 8, True, "playstation")
        bt2.wireless = True
        self.tap(10, "confirm")
        self.svc.pad_added(bt2)
        self.assertFalse(resume("bt-2", 5)["swapped"])
        self.assertEqual(self.svc.game_slots[0]["key"], "builtin-pad")

    def test_resume_takeover_keeps_a_clone_for_a_silent_player_1(self):
        pads = {}
        for multi in (True, False):
            with self.subTest(multi_profile=multi):
                if multi:
                    self.clones()
                    self.start()
                    for iid, key, vendor in ((11, "bt-1", "057e"), (12, "bt-2", "054c")):
                        pads[key] = ci.Pad(iid, None, key, f"event{iid}", key, 8, True, "nintendo")
                        pads[key].wireless = True
                        pads[key].identity = {"vendor": vendor, "product": "2009"}
                        self.svc.pad_added(pads[key])
                    game = {"gate_new_pads": True, "max_players": 4, "pad_session": "s-quiet",
                            "assigned_slots": {"0": "bt-1", "1": "bt-2"}, "waiting_keys": []}
                else:
                    self.sup.set_state("idle")
                    self.until(lambda: self.svc.state == "idle")
                    game = {"slots": {"0": {"key": "bt-1", "connected": True},
                                      "1": {"key": "bt-2", "connected": True}}}
                self.sup.send({"event": "state", "state": "launching", **game})
                self.until(lambda: self.svc.state == "launching")
                self.assertEqual(self.svc.game_slots[0]["key"], "bt-1")
                self.svc.watch.lost.add("bt-1")
                self.sup.set_state("paused")
                self.until(lambda: self.svc.state == "paused")
                n = len(self.sup.sent("takeover_done"))
                self.sup.send({"event": "resume_takeover", "key": "bt-2", "token": "t-quiet",
                               "pad_session": "s-quiet", "guest_slots": [1]})
                self.until(lambda: len(self.sup.sent("takeover_done")) > n)
                self.assertTrue(self.sup.sent("takeover_done")[-1]["swapped"])
                # bt-1 was only quiet. When it's back it's player 2, with a clone of its own.
                self.svc.watch.lost.discard("bt-1")
                self.assertEqual([self.svc.game_slots[s]["key"] for s in (0, 1)], ["bt-2", "bt-1"])
                self.assertEqual({s: v.source for s, v in self.svc.virtual.items()}, {0: "event12", 1: "event11"})

    def test_input_restart_mid_game_restores_docked_without_spurious_join(self):
        # Supervisor already holds docked=True and an active solo multi-profile session for bt-1.
        self.sup = FakeSupervisor(self.sup_path, state="running")
        self.sup.docked = True
        orig_handle = self.sup.handle

        def handle_with_session(msg):
            if msg["cmd"] == "status":
                with self.sup.lock:
                    self.sup.cmds.append(msg)
                self.sup.send({
                    "reply_to": "status", "ok": True, "state": "running", "docked": True,
                    "gate_new_pads": True, "max_players": 4, "pad_session": "s-restart",
                    "assigned_slots": {"0": "bt-1"}, "waiting_keys": [], "slots": {}, "later_slots": None,
                })
                return
            orig_handle(msg)

        self.sup.handle = handle_with_session
        builtin = ci.Pad(10, None, "builtin-pad", None, "AYN Odin3 Gamepad", 8, True, "nintendo")
        builtin.builtin = True
        bt1 = ci.Pad(11, None, "bt-1", None, "Pro Controller", 8, True, "nintendo")
        bt1.wireless = True
        self.svc.pad_added(builtin)
        self.svc.pad_added(bt1)
        self.until(lambda: self.svc.state == "running" and self.svc.synced)
        self.assertTrue(self.svc.docked)
        self.assertIn("builtin-pad", self.svc.suppressed)
        self.assertEqual(self.sup.sent("pad_join_pending"), [])
        self.assertEqual([p["key"] for p in self.svc.pad_list()], ["bt-1"])

    def test_activity_tracking_ignores_drift_and_resets_on_real_input(self):
        p = ci.Pad(10, None, "pad-a", None, "Pro Controller", 8, True, "nintendo")
        t0 = p.last_active = 100.0
        # Resting stick jitter and trigger noise don't count as activity.
        self.assertFalse(p.record_activity(110.0, axis=0, value=2500))
        self.assertFalse(p.record_activity(111.0, axis=1, value=-8000))
        self.assertFalse(p.record_activity(112.0, axis=4, value=900))
        self.assertEqual(p.last_active, t0)
        # Deliberate stick deflection counts once, then tiny stuck-drift wiggles don't.
        self.assertTrue(p.record_activity(120.0, axis=0, value=16000))
        self.assertEqual(p.last_active, 120.0)
        self.assertFalse(p.record_activity(130.0, axis=0, value=16800))
        self.assertFalse(p.record_activity(131.0, axis=0, value=15200))
        self.assertEqual(p.last_active, 120.0)
        # Deliberate movement by >= STICK_MOVE counts again.
        self.assertTrue(p.record_activity(140.0, axis=0, value=25000))
        self.assertEqual(p.last_active, 140.0)
        # Returning stick to center counts once.
        self.assertTrue(p.record_activity(145.0, axis=0, value=0))
        self.assertEqual(p.last_active, 145.0)
        # Trigger pull >= TRIGGER_ACTIVE counts, button press counts, release alone doesn't.
        self.assertTrue(p.record_activity(150.0, axis=5, value=10000))
        self.assertEqual(p.last_active, 150.0)
        self.assertFalse(p.record_activity(160.0, button=0, down=False))
        self.assertEqual(p.last_active, 150.0)
        p.idle = True
        self.assertTrue(p.record_activity(165.0, button=0, down=True))
        self.assertEqual((p.last_active, p.idle), (165.0, False))

    def test_game_activity_reports_deliberate_input_without_forwarding_controls(self):
        self.start(state="running")
        self.add_pad(10, "built-in")
        self.add_pad(11, "second")
        pad, other = self.svc.pads.values()
        pad.wireless = False
        move = self.svc.pad_moved
        start = time.monotonic()
        move(pad, axis=0, value=900, now=start)
        move(pad, axis=5, value=250, now=start + 1)
        move(pad, axis=2, value=22000, now=start + 2)
        move(pad, axis=2, value=30000, now=start + 2.1)  # same burst
        move(pad, axis=2, value=30005, now=start + 5)    # jitter
        move(other, button=7, down=True, now=start + 6)
        move(pad, axis=4, value=19000, now=start + 8)
        self.sup.set_state("paused")
        self.until(lambda: self.svc.state == "paused")
        move(pad, axis=2, value=0, now=start + 10)
        self.ask(cmd="status")  # drain prior events
        self.assertEqual(self.ui.events("game_activity"),
                         [{"event": "game_activity", "t": start + t} for t in (2, 6, 8)])
        self.assertFalse(self.ui.presses())

    def test_a_control_held_still_is_play_for_ten_minutes(self):
        self.start(state="running")
        self.add_pad(10, "pad")
        pad, = self.svc.pads.values()
        start = time.monotonic()

        def checked(*at, down=(), **axes):
            """The times counted as play, with these held since start."""
            seen = len(self.ui.events("game_activity"))
            pad.down = set(down)
            pad.axes = [axes.get(a, 0) for a in ci.PAD_AXES]
            pad.last_active = start
            self.svc.game_activity_at = start
            for t in at:
                self.svc.check_held(start + t)
            self.ask(cmd="status")
            return [round(e["t"] - start) for e in self.ui.events("game_activity")[seen:]]

        self.assertEqual(checked(10, 300, 590, 610, 3600, rt=32767, lx=5000), [10, 300, 590], "accelerating")
        self.assertEqual(checked(10, ly=-32768), [10], "walking on")
        self.assertEqual(checked(10, rx=6000, ry=6000), [10], "turning slowly")
        self.assertEqual(checked(10, down=[0]), [10])
        self.assertEqual(checked(10, lx=4000, ly=-3500, rx=900, lt=500), [], "a worn stick at rest")
        self.sup.set_state("paused")
        self.until(lambda: self.svc.state == "paused")
        self.assertEqual(checked(10, down=[0]), [])

    def test_the_loop_checks_held_controls_while_playing(self):
        self.start(state="running")
        self.add_pad(10, "pad")
        pad, = self.svc.pads.values()
        pad.last_active = time.monotonic()
        pad.down = {0}
        self.assertFalse(self.ui.events("game_activity"))
        self.svc.held_checked -= ci.HELD_EVERY_S
        self.ask(cmd="status")
        self.until(lambda: self.ui.events("game_activity"))

    def test_a_docked_built_in_pad_that_is_off_is_not_play(self):
        self.start(state="running")
        self.add_pad(10, "built-in")
        built_in, = self.svc.pads.values()
        built_in.builtin = True
        self.svc.pad_moved(built_in, axis=0, value=32767)  # pressed against something in the dock
        self.until(lambda: self.ui.events("game_activity"))
        self.assertTrue(self.ask(cmd="docked", docked=True)["ok"])
        self.add_pad(11, "second")
        self.assertEqual(self.svc.suppressed, {built_in.key})
        built_in.down = {0}

        def activity():
            seen = len(self.ui.events("game_activity"))
            self.svc.game_activity_at = -ci.GAME_ACTIVITY_S
            self.svc.check_held(time.monotonic())
            self.ask(cmd="status")
            return len(self.ui.events("game_activity")) - seen

        self.assertEqual(activity(), 0)
        built_in.down = set()
        self.assertTrue(self.ask(cmd="docked", docked=False)["ok"])
        self.assertEqual(activity(), 0, "where its stick was before isn't where it is now")

    def test_pad_idle_skips_wired_and_sole_running_pad_and_suppresses_spare_pad_lost(self):
        self.args.pad_idle_timeout = 10.0
        self.start()
        p0 = ci.Pad(10, None, "pad-a", None, "Pro Controller", 8, True, "nintendo")
        p0.wireless = True
        p1 = ci.Pad(11, None, "pad-b", None, "Pro Controller", 8, True, "nintendo")
        p1.wireless = True
        p_usb = ci.Pad(12, None, "usb-pad", None, "Wired Pad", 8, True, "xbox")
        p_usb.wireless = False
        for p in (p0, p1, p_usb):
            self.svc.pad_added(p)

        # In launcher: wireless pads time out, wired pad never does.
        now = time.monotonic()
        p0.last_active = now - 5.0
        p1.last_active = now - 15.0
        p_usb.last_active = now - 100.0
        self.svc.check_idle(now)
        self.until(lambda: self.ui.events("pad_idle"))
        idles = self.ui.events("pad_idle")
        self.assertEqual([(e["key"], e["slot"]) for e in idles], [("pad-b", 1)])
        self.assertTrue(p1.idle)
        self.assertFalse(p0.idle)
        self.assertFalse(p_usb.idle)

        # Real input clears idle flag.
        self.svc.pad_moved(p1, button=0, down=True, now=now + 1.0)
        self.assertFalse(p1.idle)

        # During a running game: unused spare times out AND disconnecting it (or
        # going silent first) does NOT emit pad_lost while pad-a stays active.
        self.svc.pad_removed(12)  # drop wired pad so only p0 & p1 remain
        self.sup.set_state("launching")
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")
        now2 = time.monotonic()
        p0.last_active = now2 - 1.0
        p1.last_active = now2 - 20.0
        self.svc.check_idle(now2)
        self.until(lambda: len(self.ui.events("pad_idle")) == 2)
        self.assertEqual(self.ui.events("pad_idle")[-1]["key"], "pad-b")
        self.assertTrue(p1.idle)
        # Silence watchdog on idle spare does not trip pad_lost.
        silent, poll = [(["pad-b"], [])], self.svc.watch.poll
        self.svc.watch.poll = lambda t: silent.pop() if silent else poll(t)
        self.svc.check_silence(now2)
        # Removal of idle spare does not trip pad_lost either.
        self.svc.pad_removed(11)
        self.svc.step(0.02)
        self.assertEqual(self.sup.sent("pad_lost"), [])

        # Sole connected pad while running NEVER emits pad_idle (A2).
        p0.last_active = now2 - 100.0
        self.svc.check_idle(now2 + 5.0)
        self.svc.step(0.02)
        self.assertFalse(p0.idle)
        self.assertEqual(len(self.ui.events("pad_idle")), 2)

    def test_game_started_adopts_promoted_slots_and_resume_takeover(self):
        made, _ = self.clones()
        self.start()
        p0 = ci.Pad(10, None, "pad-a", "event-a", "Pro Controller", 8, True, "nintendo")
        p0.identity = {"vendor": "057e", "product": "2009"}
        p1 = ci.Pad(11, None, "pad-b", "event-b", "Pro Controller", 8, True, "nintendo")
        p1.identity = {"vendor": "057e", "product": "2009"}
        self.svc.pad_added(p0)
        self.svc.pad_added(p1)

        # Supervisor launches with pad-b promoted to slot 0.
        self.sup.send({
            "event": "state", "state": "launching",
            "slots": {"0": {"key": "pad-b", "connected": True}, "1": {"key": "pad-a", "connected": True}},
        })
        self.until(lambda: self.svc.state == "launching" and self.svc.game_slot("pad-b") == 0)
        self.assertEqual(self.svc.game_slot("pad-a"), 1)
        self.sup.set_state("running")
        self.until(lambda: self.svc.state == "running")
        self.sup.set_state("paused")
        self.until(lambda: self.svc.state == "paused")

        # Slot 0 (pad-b) disconnects while paused; pad-a (same hardware!) resumes and takes over slot 0.
        self.svc.pad_removed(11)
        self.assertEqual(self.svc.game_slots[0], {"key": "pad-b", "connected": False})
        made.clear()
        self.sup.send({"event": "resume_takeover", "key": "pad-a", "token": "t1"})
        self.until(lambda: self.sup.sent("takeover_done"))
        done = self.sup.sent("takeover_done")[-1]
        self.assertTrue(done["swapped"])
        self.assertFalse(done["recreated"], "identical hardware reuses VirtualPad in-place")
        self.assertEqual(made, [])
        self.assertEqual(self.svc.game_slots[0], {"key": "pad-a", "connected": True})
        self.assertEqual(self.svc.game_slots[1], {"key": "pad-b", "connected": False})

        # Now slot 0 (pad-a) disconnects and a DIFFERENT hardware model (DualSense) takes over: recreates clone!
        self.svc.pad_removed(10)
        p2 = ci.Pad(12, None, "pad-ds", "event-ds", "DualSense", 8, True, "playstation")
        p2.identity = {"vendor": "054c", "product": "0ce6"}
        self.svc.pad_added(p2)
        made.clear()
        self.sup.send({"event": "resume_takeover", "key": "pad-ds", "token": "t2"})
        self.until(lambda: len(self.sup.sent("takeover_done")) == 2)
        done2 = self.sup.sent("takeover_done")[-1]
        self.assertTrue(done2["swapped"])
        self.assertTrue(done2["recreated"], "different hardware recreates VirtualPad at slot 0")
        self.assertIn(("made", 0, "event-ds"), made)
        self.assertEqual(self.svc.game_slots[0], {"key": "pad-ds", "connected": True})

        # Home press from a non-slot-0 pad while paused includes lead_key on resume command.
        self.svc.pad_removed(12)  # slot 0 absent again
        p3 = ci.Pad(13, None, "pad-c", "event-c", "Xbox Pad", 8, True, "xbox")
        self.svc.pad_added(p3)  # lands in slot 2
        self.tap(13, "home")
        self.until(lambda: self.sup.sent("resume"))
        self.assertEqual(self.sup.sent("resume")[-1].get("lead_key"), "pad-c")

    def test_resume_takeover_in_multi_profile_session(self):
        self.start()
        p0 = ci.Pad(10, None, "pad-a", None, "Pro Controller", 8, True, "nintendo")
        p1 = ci.Pad(11, None, "pad-b", None, "Pro Controller", 8, True, "nintendo")
        self.svc.pad_added(p0)
        self.svc.pad_added(p1)
        self.sup.send({
            "event": "state", "state": "launching",
            "gate_new_pads": True, "max_players": 4, "pad_session": "s1",
            "assigned_slots": {"0": "pad-a", "1": "pad-b"}, "waiting_keys": [],
        })
        self.until(lambda: self.svc.state == "launching" and self.svc.gate_new_pads)
        self.sup.set_state("paused")
        self.until(lambda: self.svc.state == "paused")
        # Slot 0 disconnects; already-assigned named P2 (pad-b) cannot steal P1's profile.
        self.svc.pad_removed(10)
        self.sup.send({"event": "resume_takeover", "key": "pad-b", "token": "t1", "pad_session": "s1",
                       "guest_slots": []})
        self.until(lambda: self.sup.sent("takeover_done"))
        self.assertFalse(self.sup.sent("takeover_done")[-1]["swapped"])
        # When P2 (pad-b) is a Guest slot (e.g. 1-profile console with 2 pads), it swaps into slot 0.
        self.sup.send({"event": "resume_takeover", "key": "pad-b", "token": "t1g", "pad_session": "s1",
                       "guest_slots": [1]})
        self.until(lambda: len(self.sup.sent("takeover_done")) == 2)
        self.assertTrue(self.sup.sent("takeover_done")[-1]["swapped"])
        self.assertEqual(self.svc.game_slots[0], {"key": "pad-b", "connected": True})
        self.assertEqual(self.svc.game_slots[1], {"key": "pad-a", "connected": False})
        # Now slot 0 disconnects again; unassigned new pad (pad-c) takes over absent slot 0 cleanly.
        self.svc.pad_removed(11)
        p2 = ci.Pad(12, None, "pad-c", None, "Pro Controller", 8, True, "nintendo")
        self.svc.pad_added(p2)
        self.assertIn("pad-c", self.svc.pending_pads)
        self.sup.send({"event": "resume_takeover", "key": "pad-c", "token": "t2", "pad_session": "s1",
                       "guest_slots": [1]})
        self.until(lambda: len(self.sup.sent("takeover_done")) == 3)
        self.assertTrue(self.sup.sent("takeover_done")[-1]["swapped"])
        self.assertEqual(self.svc.game_slots[0], {"key": "pad-c", "connected": True})
        self.assertNotIn("pad-c", self.svc.pending_pads)


# ── the real thing, with a uinput pad ──

def can_uinput():
    try:
        import evdev  # noqa: F401
        ci.SDL()
    except (ImportError, OSError):
        return False
    return os.access("/dev/uinput", os.W_OK)


class CloneAxesTest(unittest.TestCase):
    def test_unsigned_sticks_center_while_triggers_release(self):
        v = ci.virtualpad
        abs_info = collections.namedtuple("AbsInfo", "value min max")
        for codes, maximum, mapped, centers in (
            # Same unsigned range on all six axes, with different SDL mappings.
            ([0, 1, 2, 3, 4, 5], 255, (0, 1, 3, 4), {0, 1, 3, 4}),
            ([0, 1, 2, 3, 4, 5], 255, (0, 1, 2, 5), {0, 1, 2, 5}),
            # Z/RZ and separate gas/brake triggers on a Bluetooth pad.
            ([0, 1, 2, 5, 9, 10], 65535, (0, 1, 2, 3), {0, 1, 2, 5}),
        ):
            with self.subTest(codes=codes, mapped=mapped):
                sdl = object.__new__(ci.SDL)
                sdl.lib = types.SimpleNamespace(
                    SDL_GameControllerGetBindForAxis=lambda gc, a: ci.SDL.Bind(2, mapped[a], 0))
                axes = [(code, abs_info(maximum, 0, maximum)) for code in codes]
                axes.append((16, abs_info(1, -1, 1)))  # d-pad
                events = []
                ui = types.SimpleNamespace(fd=None, write=lambda *e: events.append(e))
                with patch.object(v, "InputDevice") as device, patch.object(v, "UInput", return_value=ui) as create:
                    device.return_value.capabilities.return_value = {v.EV_ABS: axes}
                    vp = v.VirtualPad(0, "event0", stick_axes=sdl.stick_axes("pad"))
                expected = [(code, (maximum + 1) // 2 if code in centers else 0) for code, _ in axes]
                initial = create.call_args.args[0][v.EV_ABS]
                self.assertEqual([(code, ai.value) for code, ai in initial], expected)
                vp.forward([(v.EV_ABS, code, ai.max) for code, ai in axes])
                events.clear()
                vp.zero()
                self.assertEqual(events, [(v.EV_ABS, *pair) for pair in expected] + [(v.EV_SYN, 0, 0)])


class SwitchRumbleTest(unittest.TestCase):
    """A Switch pad's rumble written to its hidraw node."""

    def test_the_encoding_is_the_runners(self):
        for mag, want in ((0, "00014040"), (4753, "001bc046"), (19303, "00594056"), (38703, "00994066"),
                          (65535, "00c94072")):
            self.assertEqual(ci.switch_motor(mag).hex(), want, mag)

    def sysfs(self, driver="nintendo", hid_id="0005:0000057E:00002009", hidraw="hidraw3"):
        tmp = tempfile.mkdtemp(prefix="cmx-switch-")
        dev = os.path.join(tmp, "sys", "class", "input", "event7", "device", "device")
        os.makedirs(dev)
        with open(os.path.join(dev, "uevent"), "w") as f:
            f.write(f"DRIVER={driver}\nHID_ID={hid_id}\nHID_NAME=Pro Controller\n")
        if hidraw:
            os.makedirs(os.path.join(dev, "hidraw", hidraw))
        return tmp

    def test_only_a_switch_pad_hid_nintendo_drives(self):
        tmp = self.sysfs()
        self.assertEqual(ci.switch_hidraw("event7", os.path.join(tmp, "sys"), "/dev"), "/dev/hidraw3")
        self.assertIsNone(ci.switch_hidraw("event8", os.path.join(tmp, "sys")))
        self.assertIsNone(ci.switch_hidraw(None, os.path.join(tmp, "sys")))
        for kw in ({"driver": "playstation"}, {"hid_id": "0005:0000054C:00000CE6"},
                   {"hid_id": "0005:0000057E:00002017"}, {"hidraw": None}):
            tmp = self.sysfs(**kw)
            self.assertIsNone(ci.switch_hidraw("event7", os.path.join(tmp, "sys")), kw)

    def reports(self, path):
        with open(path, "rb") as f:
            data = f.read()
        self.assertEqual(len(data) % 10, 0)
        return [data[i:i + 10] for i in range(0, len(data), 10)]

    def test_a_held_rumble_is_refreshed_and_a_stop_is_one_silent_report(self):
        path = os.path.join(tempfile.mkdtemp(prefix="cmx-switch-"), "hidraw0")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT)
        r = ci.SwitchRumble(fd)
        t = 100.0
        self.assertTrue(r.set(65535, 0, t))
        r.set(65535, 0, t + 0.01)  # the same: nothing new
        self.assertEqual(r.due(), t + ci.SWITCH_REFRESH_S)
        r.set(0, 65535, t + 0.02)  # changed too soon after: waits for the gap
        self.assertEqual(len(self.reports(path)), 1)
        r.tick(t + 0.031)
        r.tick(t + 0.05)
        r.tick(t + 0.072)
        reps = self.reports(path)
        self.assertEqual([x[0] for x in reps], [0x10] * 3)
        self.assertEqual([x[1] for x in reps], [0, 1, 2], "the packet counter")
        self.assertEqual(reps[0][2:], ci.switch_motor(65535) + ci.switch_motor(0))
        self.assertEqual(reps[1][2:], ci.switch_motor(0) + ci.switch_motor(65535))
        self.assertTrue(r.stop(t + 0.08))
        self.assertEqual(self.reports(path)[-1][2:], ci.switch_motor(0) * 2)
        self.assertIsNone(r.due())
        self.assertTrue(r.stop(t + 0.2))
        self.assertEqual(len(self.reports(path)), 4, "a second stop sends nothing")
        os.close(fd)

    def test_a_strength_that_encodes_to_silence_is_off(self):
        path = os.path.join(tempfile.mkdtemp(prefix="cmx-switch-"), "hidraw0")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT)
        r = ci.SwitchRumble(fd)
        self.assertTrue(r.set(30, 0, 100.0))  # code 0
        self.assertEqual((r.on, r.due(), self.reports(path)), (False, None, []))
        self.assertTrue(r.tick(100.5))
        os.close(fd)


@unittest.skipUnless(sys.platform.startswith("linux") and can_uinput(),
                     "needs Linux, libSDL2, python3-evdev and /dev/uinput (run it in the sim)")
class UinputTest(unittest.TestCase):
    """The bench's pad: a uinput clone of a wired Xbox 360 pad."""

    def setUp(self):
        from evdev import AbsInfo, UInput, ecodes as e
        self.e = e
        self.tmp = tempfile.mkdtemp(prefix="cmx-input-u-")
        self.sup = FakeSupervisor(os.path.join(self.tmp, "sup.sock"), "running")
        self.listen = os.path.join(self.tmp, "input.sock")
        env = dict(os.environ, SDL_JOYSTICK_DISABLE_UDEV="1")  # no udev in a container
        self.pads_dir = os.path.join(self.tmp, "pads")
        self.proc = subprocess.Popen([sys.executable, os.path.join(HERE, "couchmix_input.py"),
                                      "--listen", self.listen, "--socket", self.sup.srv.getsockname(),
                                      "--results", self.tmp, "--pads-dir", self.pads_dir], env=env)
        stick = AbsInfo(0, -32768, 32767, 16, 128, 0)
        hat = AbsInfo(0, -1, 1, 0, 0, 0)
        caps = {e.EV_KEY: [e.BTN_A, e.BTN_B, e.BTN_X, e.BTN_Y, e.BTN_TL, e.BTN_TR, e.BTN_SELECT,
                           e.BTN_START, e.BTN_MODE, e.BTN_THUMBL, e.BTN_THUMBR],
                e.EV_ABS: [(e.ABS_X, stick), (e.ABS_Y, stick), (e.ABS_Z, AbsInfo(0, 0, 255, 0, 0, 0)),
                           (e.ABS_RX, stick), (e.ABS_RY, stick), (e.ABS_RZ, AbsInfo(0, 0, 255, 0, 0, 0)),
                           (e.ABS_HAT0X, hat), (e.ABS_HAT0Y, hat)]}
        self.pad = UInput(caps, name=f"Microsoft X-Box 360 pad {TAG}", vendor=0x045E, product=0x028E,
                          version=0x110, bustype=e.BUS_USB, phys="cmx-input-test/pad0")
        for _ in range(100):
            if os.path.exists(self.listen):
                break
            time.sleep(0.05)
        self.ui = UI(self.listen)
        self.wait(lambda: any(p["key"] == "cmx-input-test/pad0" for p in self.ui.events("pads")[-1]["pads"]))

    def tearDown(self):
        self.pad.close()
        self.ui.sock.close()
        self.proc.terminate()
        self.proc.wait(5)
        self.sup.close()

    def wait(self, pred, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.ui.read()
            if self.ui.events("pads") and pred():
                return True
            time.sleep(0.005)
        self.fail(f"timed out; got {self.ui.msgs[-5:]}")

    def write(self, typ, code, value):
        self.pad.write(typ, code, value)
        self.pad.syn()

    def test_buttons_hat_and_stick_by_position(self):
        e = self.e
        self.sup.set_state("idle")
        time.sleep(0.2)
        for code in (e.BTN_A, e.BTN_B, e.BTN_SELECT):
            self.write(e.EV_KEY, code, 1)
            self.write(e.EV_KEY, code, 0)
        self.write(e.EV_ABS, e.ABS_HAT0Y, -1)
        self.write(e.EV_ABS, e.ABS_HAT0Y, 0)
        self.write(e.EV_ABS, e.ABS_Y, 30000)
        self.write(e.EV_ABS, e.ABS_Y, 0)
        self.wait(lambda: len(self.ui.events("press")) >= 5)
        got = [(p["action"], p["via"], p["slot"]) for p in self.ui.events("press")]
        self.assertEqual(got, [("confirm", "button", 0), ("back", "button", 0), ("select", "button", 0),
                               ("up", "button", 0), ("down", "stick", 0)])

    def nintendo_pad(self):
        """A uinput copy of a Switch Pro Controller as hid-nintendo makes it
        over Bluetooth (the 8BitDo in Switch mode): its buttons, Nintendo's
        IDs and the driver's version, so SDL types it and maps it, by
        position, as it does the real one."""
        from evdev import AbsInfo, UInput, ecodes as e
        stick = AbsInfo(0, -32767, 32767, 16, 128, 0)
        hat = AbsInfo(0, -1, 1, 0, 0, 0)
        caps = {e.EV_KEY: [e.BTN_SOUTH, e.BTN_EAST, e.BTN_NORTH, e.BTN_WEST, e.BTN_Z, e.BTN_TL, e.BTN_TR,
                           e.BTN_TL2, e.BTN_TR2, e.BTN_SELECT, e.BTN_START, e.BTN_MODE, e.BTN_THUMBL,
                           e.BTN_THUMBR],
                e.EV_ABS: [(e.ABS_X, stick), (e.ABS_Y, stick), (e.ABS_RX, stick), (e.ABS_RY, stick),
                           (e.ABS_HAT0X, hat), (e.ABS_HAT0Y, hat)]}
        return UInput(caps, name=f"Pro Controller {TAG}", vendor=0x057E, product=0x2009, version=0x8001,
                      bustype=e.BUS_BLUETOOTH, phys="cmx-input-test/pad1")

    def test_a_nintendo_pad_confirms_with_a_and_an_xbox_pad_with_its_bottom_button(self):
        e = self.e
        self.sup.set_state("idle")
        nin = self.nintendo_pad()
        self.addCleanup(nin.close)
        self.wait(lambda: any(p["key"] == "cmx-input-test/pad1" for p in self.ui.events("pads")[-1]["pads"]))
        layouts = {p["key"]: p["layout"] for p in self.ui.events("pads")[-1]["pads"]}
        self.assertEqual(layouts, {"cmx-input-test/pad0": "xbox", "cmx-input-test/pad1": "nintendo"})
        time.sleep(0.2)
        # The bottom, right, left and top buttons, in each driver's codes:
        # xpad sends the left one as BTN_X (which is also BTN_NORTH), and
        # hid-nintendo sends them by position.
        presses = [(self.pad, [e.BTN_A, e.BTN_B, e.BTN_X, e.BTN_Y]),
                   (nin, [e.BTN_SOUTH, e.BTN_EAST, e.BTN_WEST, e.BTN_NORTH])]
        for dev, codes in presses:
            for code in codes:
                dev.write(e.EV_KEY, code, 1)
                dev.syn()
                dev.write(e.EV_KEY, code, 0)
                dev.syn()
        self.wait(lambda: len(self.ui.events("press")) >= 8)
        got = {}
        for p in self.ui.events("press"):  # SDL may read the two pads in either order
            got.setdefault(p["key"][-4:], []).append(p["action"])
        self.assertEqual(got, {"pad0": ["confirm", "back", "x", "y"], "pad1": ["back", "confirm", "y", "x"]},
                         "an Xbox pad by position; a Nintendo one by its labels, B A Y X")

    def virtual_events(self, dev, want, timeout=3.0):
        """(type, code, value) from the virtual pad until want of them (SYN
        aside), or the timeout."""
        got, deadline = [], time.monotonic() + timeout
        while len(got) < want and time.monotonic() < deadline:
            try:
                for ev in dev.read():
                    if ev.type != self.e.EV_SYN:
                        got.append((ev.type, ev.code, ev.value))
            except BlockingIOError:
                time.sleep(0.01)
        return got

    def test_a_game_gets_a_virtual_pad(self):
        """A game's pad is a uinput copy of the real one in
        its slot, published where its jail looks, fed while the game has
        the pads, never with Home, let go at a pause and gone at the end."""
        from evdev import InputDevice
        e = self.e
        self.sup.set_state("idle")
        time.sleep(0.3)
        self.sup.set_state("launching")
        node = None
        for _ in range(200):
            nodes = sorted(os.listdir(self.pads_dir)) if os.path.isdir(self.pads_dir) else []
            if nodes:
                node = nodes[0]
                break
            time.sleep(0.02)
        self.assertIsNotNone(node, "a virtual pad's node in the pads directory")
        dev = InputDevice(os.path.join(self.pads_dir, node))
        self.addCleanup(dev.close)
        # A clone: the real pad's name and IDs, so the game's SDL maps it as that pad.
        self.assertEqual((dev.name, dev.info.vendor, dev.info.product, dev.phys),
                         (f"Microsoft X-Box 360 pad {TAG}", 0x045E, 0x028E, "couchmix/pad0"))
        os.set_blocking(dev.fd, False)
        self.sup.set_state("running")
        time.sleep(0.3)
        self.write(e.EV_KEY, e.BTN_A, 1)
        self.write(e.EV_KEY, e.BTN_A, 0)
        self.write(e.EV_KEY, e.BTN_X, 1)  # xpad's left button
        self.write(e.EV_KEY, e.BTN_X, 0)
        self.write(e.EV_ABS, e.ABS_HAT0X, 1)
        self.write(e.EV_ABS, e.ABS_HAT0X, 0)
        self.write(e.EV_ABS, e.ABS_X, 20000)
        self.assertEqual(self.virtual_events(dev, 7), [
            (e.EV_KEY, e.BTN_A, 1), (e.EV_KEY, e.BTN_A, 0),
            (e.EV_KEY, e.BTN_X, 1), (e.EV_KEY, e.BTN_X, 0),
            (e.EV_ABS, e.ABS_HAT0X, 1), (e.EV_ABS, e.ABS_HAT0X, 0),
            (e.EV_ABS, e.ABS_X, 20000)])
        # Home is the console's: the supervisor gets it, the game nothing.
        self.write(e.EV_KEY, e.BTN_B, 1)
        self.assertEqual(self.virtual_events(dev, 1), [(e.EV_KEY, e.BTN_B, 1)])
        self.write(e.EV_KEY, e.BTN_MODE, 1)
        self.write(e.EV_KEY, e.BTN_MODE, 0)
        self.wait(lambda: self.sup.state == "paused")
        # Paused: B and the stick let go; then nothing reaches the game.
        self.assertEqual(sorted(self.virtual_events(dev, 2)), [(e.EV_KEY, e.BTN_B, 0), (e.EV_ABS, e.ABS_X, 0)])
        self.write(e.EV_KEY, e.BTN_A, 1)
        self.write(e.EV_KEY, e.BTN_A, 0)
        self.assertEqual(self.virtual_events(dev, 1, timeout=0.5), [])
        self.sup.set_state("idle")
        for _ in range(200):
            if not os.listdir(self.pads_dir):
                break
            time.sleep(0.02)
        self.assertEqual(os.listdir(self.pads_dir), [], "its node gone with the game")

    def test_pads_ready_once_the_clones_are_there_in_slot_order(self):
        """Two real pads, and a launch. pads_ready comes once
        both clones' nodes are in the pads directory, slot 0's first, each
        the clone of the pad in its slot: the supervisor starts the game on
        it, and a game that opens its pads only as it starts has them."""
        from evdev import InputDevice
        self.sup.set_state("idle")
        nin = self.nintendo_pad()
        self.addCleanup(nin.close)
        self.wait(lambda: len(self.ui.events("pads")[-1]["pads"]) == 2)
        real = {"cmx-input-test/pad0": f"Microsoft X-Box 360 pad {TAG}", "cmx-input-test/pad1": f"Pro Controller {TAG}"}
        names = {p["slot"]: real[p["key"]] for p in self.ui.events("pads")[-1]["pads"]}
        self.assertEqual(sorted(names), [0, 1])
        time.sleep(0.3)
        self.assertIs(self.sup.sent("status")[0].get("makes_pads"), True)
        self.sup.set_state("launching")
        deadline = time.monotonic() + 5
        while not self.sup.pads_seen and time.monotonic() < deadline:
            time.sleep(0.01)
        [seen] = self.sup.pads_seen
        self.assertEqual([(slot, there) for slot, _, there in seen], [(0, True), (1, True)])
        [ready] = self.sup.sent("pads_ready")
        for (slot, node, _), said in zip(seen, ready["pads"]):
            # Named for its slot, whatever the kernel numbered it: GLFW
            # numbers a game's pads by their nodes' names.
            self.assertEqual(node, os.path.join(self.pads_dir, f"event{slot}"))
            self.assertEqual(os.makedev(*said["dev"]), os.stat(node).st_rdev)
            dev = InputDevice(node)
            self.addCleanup(dev.close)
            self.assertEqual((dev.phys, dev.name), (f"couchmix/pad{slot}", names[slot]))
        self.sup.set_state("idle")
        for _ in range(200):
            if not os.listdir(self.pads_dir):
                break
            time.sleep(0.02)
        self.assertEqual(os.listdir(self.pads_dir), [])

    def test_a_games_rumble_reaches_the_real_pad(self):
        """Force feedback the game uploads and plays on its clone drives the
        real pad's motors: here a second uinput pad with rumble, whose
        uploads a thread answers and records."""
        import select
        import threading
        from evdev import AbsInfo, InputDevice, UInput, ecodes as e
        stick = AbsInfo(0, -32768, 32767, 16, 128, 0)
        caps = {e.EV_KEY: [e.BTN_A, e.BTN_B, e.BTN_X, e.BTN_Y, e.BTN_TL, e.BTN_TR, e.BTN_SELECT, e.BTN_START,
                           e.BTN_MODE, e.BTN_THUMBL, e.BTN_THUMBR],
                e.EV_ABS: [(e.ABS_X, stick), (e.ABS_Y, stick), (e.ABS_RX, stick), (e.ABS_RY, stick),
                           (e.ABS_Z, AbsInfo(0, 0, 255, 0, 0, 0)), (e.ABS_RZ, AbsInfo(0, 0, 255, 0, 0, 0)),
                           (e.ABS_HAT0X, AbsInfo(0, -1, 1, 0, 0, 0)), (e.ABS_HAT0Y, AbsInfo(0, -1, 1, 0, 0, 0))],
                e.EV_FF: [e.FF_RUMBLE]}
        real = UInput(caps, name=f"Rumble pad {TAG}", vendor=0x045E, product=0x028E, version=0x110,
                      bustype=e.BUS_USB, phys="cmx-input-test/ffpad", max_effects=16)
        got, stop = [], threading.Event()

        def answer():
            effects = {}
            while not stop.is_set():
                try:
                    if not select.select([real.fd], [], [], 0.05)[0]:
                        continue
                    events = list(real.read())
                except (OSError, ValueError):  # closed under it at the end
                    return
                for ev in events:
                    if ev.type == e.EV_UINPUT and ev.code == e.UI_FF_UPLOAD:
                        up = real.begin_upload(ev.value)
                        r = up.effect.u.ff_rumble_effect
                        effects[up.effect.id] = (r.strong_magnitude, r.weak_magnitude)
                        up.retval = 0
                        real.end_upload(up)
                    elif ev.type == e.EV_UINPUT and ev.code == e.UI_FF_ERASE:
                        er = real.begin_erase(ev.value)
                        er.retval = 0
                        real.end_erase(er)
                    elif ev.type == e.EV_FF and ev.value:
                        got.append(effects.get(ev.code))
        t = threading.Thread(target=answer, daemon=True)
        t.start()
        self.addCleanup(real.close)
        self.addCleanup(stop.set)
        self.wait(lambda: any(p["key"] == "cmx-input-test/ffpad" for p in self.ui.events("pads")[-1]["pads"]))
        self.sup.set_state("idle")
        time.sleep(0.3)
        self.sup.set_state("running")
        clone = None
        for _ in range(200):
            for n in sorted(os.listdir(self.pads_dir)) if os.path.isdir(self.pads_dir) else []:
                d = InputDevice(os.path.join(self.pads_dir, n))
                name = d.name
                d.close()
                if name == f"Rumble pad {TAG}":
                    clone = os.path.join(self.pads_dir, n)
                    break
            if clone:
                break
            time.sleep(0.02)
        self.assertIsNotNone(clone, "the rumble pad's clone")
        # The game, in a process of its own as a game is: this one answers
        # the real pad's uploads, which python-evdev's blocking upload
        # (holding the GIL) would keep it from.
        def game(length, then):
            return subprocess.Popen([sys.executable, "-c", f"""
import time
from evdev import InputDevice, ecodes as e, ff
dev = InputDevice({clone!r})
eff = ff.Effect(e.FF_RUMBLE, -1, 0, ff.Trigger(0, 0), ff.Replay({length}, 0),
                ff.EffectType(ff_rumble_effect=ff.Rumble(strong_magnitude=0xC000, weak_magnitude=0x4000)))
eid = dev.upload_effect(eff)
dev.write(e.EV_FF, eid, 1)
time.sleep({then})
"""], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def motors(since):
            with open(os.path.join(self.tmp, "input.jsonl")) as f:
                return [json.loads(line) for line in f.read()[since:].splitlines() if '"motors"' in line]

        def wait_for(pred, timeout=3):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline and not pred():
                time.sleep(0.02)
            return pred()

        # 300 ms, then stopped by itself.
        g = game(300, 0.6)
        self.assertEqual(g.wait(40), 0, g.stderr.read())
        self.assertTrue(wait_for(lambda: got), "the real pad was played")
        self.assertEqual(got[0], (0xC000, 0x4000))
        m = motors(0)
        self.assertTrue(m and m[0]["on"] and m[0]["key"] == "cmx-input-test/ffpad", m)
        self.assertEqual((m[0]["low"], m[0]["high"]), (0xC000, 0x4000))
        self.assertTrue(wait_for(lambda: any(x["on"] is False for x in motors(0))), "stopped after its 300 ms")

        # Until stopped: a pause stops it.
        n = len(open(os.path.join(self.tmp, "input.jsonl")).read())
        g = game(0, 5)
        self.addCleanup(g.kill)
        self.assertTrue(wait_for(lambda: any(x["on"] for x in motors(n))), "played again")
        n = len(open(os.path.join(self.tmp, "input.jsonl")).read())
        self.sup.set_state("paused")
        self.assertTrue(wait_for(lambda: any(x["on"] is False for x in motors(n))), "a pause stops the game's rumble")

        # And a game that lets go of its pad stops what it played.
        self.sup.set_state("running")
        g.kill()
        g.wait()
        n = len(open(os.path.join(self.tmp, "input.jsonl")).read())
        g = game(0, 0.3)
        self.assertTrue(wait_for(lambda: any(x["on"] for x in motors(n))), "played a third time")
        g.wait(40)
        self.assertTrue(wait_for(lambda: any(x["on"] is False for x in motors(n))), "the game gone, it stops")

    def test_home_twice_inside_250_ms(self):
        """SDL's controller layer would drop the second press: it holds
        Guide's release for 250 ms and ignores a press inside that window."""
        e = self.e
        t0 = time.monotonic()
        self.write(e.EV_KEY, e.BTN_MODE, 1)
        self.write(e.EV_KEY, e.BTN_MODE, 0)
        self.wait(lambda: self.sup.state == "paused")
        time.sleep(0.05)
        self.write(e.EV_KEY, e.BTN_MODE, 1)
        self.write(e.EV_KEY, e.BTN_MODE, 0)
        self.wait(lambda: self.sup.state == "running")
        took = time.monotonic() - t0
        self.assertLess(took, 0.25)
        self.assertEqual([c["cmd"] for c in self.sup.cmds if c["cmd"] in ("home", "resume")], ["home", "resume"])
        homes = [p for p in self.ui.events("press") if p["action"] == "home"]
        self.assertEqual([p["sent"] for p in homes], ["home", "resume"])
        # Press to the supervisor's command, from the service's own log.
        with open(os.path.join(self.tmp, "input.jsonl")) as f:
            logged = [json.loads(line) for line in f]
        self.assertEqual(len([r for r in logged if r["kind"] == "home_press"]), 2)

    def test_a_pad_test_sees_a_button_a_stick_and_a_trigger(self):
        """The launcher's controller test, on SDL's own
        state: a snapshot, then each change, and gone when the pad goes."""
        e = self.e
        self.sup.set_state("paused")
        self.ui.send(cmd="test_pad", key="cmx-input-test/pad0")
        self.wait(lambda: self.ui.events("pad_state"))
        snap = self.ui.events("pad_state")[0]
        self.assertEqual((snap["layout"], snap["buttons"], snap["axes"]["lt"], snap["axes"]["rt"]),
                         ("xbox", [], 0, 0))

        def last():
            return self.ui.events("pad_state")[-1]

        self.write(e.EV_KEY, e.BTN_A, 1)
        self.write(e.EV_KEY, e.BTN_THUMBR, 1)
        self.wait(lambda: last()["buttons"] == ["a", "rs"])
        self.write(e.EV_ABS, e.ABS_RX, 30000)
        self.wait(lambda: last()["axes"]["rx"] > 25000)
        self.write(e.EV_ABS, e.ABS_Z, 255)  # the left trigger, all the way
        self.wait(lambda: last()["axes"]["lt"] == 32767)
        self.write(e.EV_KEY, e.BTN_MODE, 1)  # Home, from its raw button: shown, not sent
        self.wait(lambda: "guide" in last()["buttons"])
        for typ, code in ((e.EV_KEY, e.BTN_A), (e.EV_KEY, e.BTN_THUMBR), (e.EV_KEY, e.BTN_MODE),
                          (e.EV_ABS, e.ABS_RX), (e.EV_ABS, e.ABS_Z)):
            self.write(typ, code, 0)
        self.wait(lambda: last()["buttons"] == [] and last()["axes"]["rx"] == 0 and last()["axes"]["lt"] == 0)
        self.assertEqual([p["sent"] for p in self.ui.events("press") if p["action"] == "home"], [None])
        self.assertEqual(self.sup.state, "paused")
        sent = self.ui.events("pad_state")
        self.assertTrue(all(b["t"] - a["t"] >= ci.TEST_EVERY_S for a, b in zip(sent, sent[1:])))
        self.pad.close()
        self.wait(lambda: last().get("gone"))


def rss_kb():
    with open("/proc/self/status") as f:
        return next(int(line.split()[1]) for line in f if line.startswith("VmRSS:"))


@unittest.skipUnless(sys.platform.startswith("linux") and can_uinput(),
                     "needs Linux, python3-evdev and /dev/uinput (run it in the sim)")
class SensorMemoryTest(unittest.TestCase):
    """A Pro Controller's motion sensor streams about 200 reports a second
    for as long as it's connected, and PadWatch reads them all. Through
    python-evdev 1.9.1's read_one each event kept about 90 bytes:
    couchmix-input grew 8 MB a minute with one connected (in a soak). Read
    raw, they keep nothing."""

    def test_a_streaming_sensor_costs_no_memory(self):
        from evdev import AbsInfo, UInput, ecodes as e
        axes = (e.ABS_X, e.ABS_Y, e.ABS_Z, e.ABS_RX, e.ABS_RY, e.ABS_RZ)
        acc = AbsInfo(0, -32767, 32767, 0, 0, 4096)
        imu = UInput({e.EV_ABS: [(a, acc) for a in axes], e.EV_MSC: [e.MSC_TIMESTAMP]},
                     name=f"Nintendo Switch Pro Controller IMU {TAG}", vendor=0x057E, product=0x2009,
                     bustype=e.BUS_BLUETOOTH, phys="cmx-input-test/imu", input_props=[e.INPUT_PROP_ACCELEROMETER])
        self.addCleanup(imu.close)
        w = ci.PadWatch()
        w.watch("cmx-input-test/imu", os.path.basename(imu.device.path))
        self.addCleanup(w.forget, "cmx-input-test/imu")
        self.assertEqual(len(w.nodes["cmx-input-test/imu"]), 1, "its sensor node, found by its key")
        k = 0

        def stream(reports):
            # Ten reports (80 events) between polls: the node's buffer holds 128.
            nonlocal k
            for _ in range(reports // 10):
                for _ in range(10):
                    k += 1
                    for a in axes:
                        imu.write(e.EV_ABS, a, k % 2000 - 1000 + a)
                    imu.write(e.EV_MSC, e.MSC_TIMESTAMP, k * 5000 % (1 << 31))
                    imu.syn()
                w.poll(time.monotonic())

        stream(1000)
        before = rss_kb()
        stream(10000)  # 80,000 events: 7 MB through read_one
        grew = rss_kb() - before
        self.assertEqual(w.reports["cmx-input-test/imu"], 11000)
        self.assertLess(grew, 1024, f"RSS grew {grew} kB reading 80,000 events")


def has_group(name):
    try:
        import grp
        grp.getgrnam(name)
        return True
    except (ImportError, KeyError):
        return False


@unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() == 0 and shutil.which("mknod")
                     and has_group("input"),
                     "needs Linux, root (for mknod) and an input group, as the console has (in the sim: "
                     "groupadd -f input first)")
class PadNodeTest(unittest.TestCase):
    """setup/udev/couchmix-pad-node, as udev runs it on the console for each
    clone (71-couchmix-pads.rules): its node made as event<slot>, from its
    phys, over one the slot's last clone left; a remove takes only the
    node of the device removed, which may have lost its name to the
    slot's next clone by then. In a directory of the test's own."""

    SCRIPT = os.path.join(os.path.dirname(HERE), "setup", "udev", "couchmix-pad-node")

    def setUp(self):
        self.dir = os.path.join(tempfile.mkdtemp(prefix="cmx-input-padnode-"), "pads")
        self.addCleanup(shutil.rmtree, os.path.dirname(self.dir), True)

    def run_node(self, *args):
        return subprocess.run(["sh", self.SCRIPT, *map(str, args)], env=dict(os.environ, COUCHMIX_PADS_DIR=self.dir),
                              capture_output=True, text=True)

    def nodes(self):
        out = {}
        for n in sorted(os.listdir(self.dir)) if os.path.isdir(self.dir) else []:
            st = os.lstat(os.path.join(self.dir, n))
            out[n] = (os.major(st.st_rdev), os.minor(st.st_rdev))
        return out

    def test_named_for_the_slot(self):
        self.assertEqual(self.run_node("add", "event17", 13, 81, "couchmix/pad2").returncode, 0)
        self.assertEqual(self.nodes(), {"event2": (13, 81)})
        st = os.lstat(os.path.join(self.dir, "event2"))
        import grp
        self.assertEqual(grp.getgrgid(st.st_gid).gr_name, "input")
        # The slot's next clone, before udev's remove for the last one.
        self.assertEqual(self.run_node("add", "event18", 13, 82, "couchmix/pad2").returncode, 0)
        self.assertEqual(self.run_node("add", "event9", 13, 73, "couchmix/pad0").returncode, 0)
        self.assertEqual(self.nodes(), {"event0": (13, 73), "event2": (13, 82)})
        self.assertEqual(self.run_node("remove", "event17", 13, 81).returncode, 0)
        self.assertEqual(self.nodes(), {"event0": (13, 73), "event2": (13, 82)}, "not the next clone's")
        self.assertEqual(self.run_node("remove", "event18", 13, 82).returncode, 0)
        self.assertEqual(self.nodes(), {"event0": (13, 73)})

    def test_a_remove_takes_a_node_with_the_kernels_name(self):
        """A clone made before nodes were named for slots, still there when
        the console is set up again: its node has the kernel's name, and
        its remove takes it, by its number, as it takes a slot's."""
        os.makedirs(self.dir)
        os.mknod(os.path.join(self.dir, "event17"), 0o660 | 0o020000, os.makedev(13, 81))
        os.mknod(os.path.join(self.dir, "event103"), 0o660 | 0o020000, os.makedev(13, 167))
        self.assertEqual(self.run_node("add", "event18", 13, 82, "couchmix/pad1").returncode, 0)
        self.assertEqual(self.run_node("remove", "event17", 13, 81).returncode, 0)
        self.assertEqual(self.nodes(), {"event1": (13, 82), "event103": (13, 167)})
        self.assertEqual(self.run_node("remove", "event103", 13, 167).returncode, 0)
        self.assertEqual(self.nodes(), {"event1": (13, 82)})

    def test_a_remove_waits_for_an_add_under_way(self):
        """udev runs a remove and the add of the slot's next clone (another
        device number) at once: each holds the directory's lock, so the
        remove can't look at the old node and then delete the new one."""
        import fcntl
        self.assertEqual(self.run_node("add", "event17", 13, 81, "couchmix/pad2").returncode, 0)
        fd = os.open(self.dir, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)  # an add under way
        rm = subprocess.Popen(["sh", self.SCRIPT, "remove", "event17", "13", "81"],
                              env=dict(os.environ, COUCHMIX_PADS_DIR=self.dir))
        self.addCleanup(rm.kill)
        time.sleep(0.3)
        self.assertIsNone(rm.poll(), "the remove waits")
        os.remove(os.path.join(self.dir, "event2"))
        os.mknod(os.path.join(self.dir, "event2"), 0o660 | 0o020000, os.makedev(13, 82))  # the next clone's
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.assertEqual(rm.wait(5), 0)
        self.assertEqual(self.nodes(), {"event2": (13, 82)}, "not the next clone's")

    def test_refusals(self):
        for args in (("add", "event17", 13, 81, "cmx-input-test/pad0"), ("add", "event17", 13, 81, "couchmix/pad10"),
                     ("add", "js0", 13, 81, "couchmix/pad0"), ("add", "event17", "x", 81, "couchmix/pad0"),
                     ("add", "event17", 13, "x", "couchmix/pad0"), ("add", "event17", 13, "", "couchmix/pad0"),
                     ("add", "event17", "", 81, "couchmix/pad0"), ("remove", "event17", 13),
                     ("remove", "event17", 13, ""), ("eat", "event17", 13, 81)):
            self.assertEqual(self.run_node(*args).returncode, 2, args)
        self.assertEqual(self.nodes(), {})


@unittest.skipUnless(sys.platform.startswith("linux") and can_uinput() and os.geteuid() == 0,
                     "needs Linux, python3-evdev, /dev/uinput and root (run it in the sim, as root)")
class CloneNodeTest(unittest.TestCase):
    """A clone's node is event<slot> (a game's pad index is its slot).
    Published over a node the slot's last
    clone left, and on close not removed if the slot's next clone has the
    name by then."""

    def test_named_for_its_slot_over_the_last_ones(self):
        import virtualpad
        from evdev import UInput, ecodes as e
        real = UInput({e.EV_KEY: [e.BTN_A, e.BTN_B, e.BTN_MODE]}, name=f"clone node {TAG}",
                      phys=f"cmx-input-test/node{os.getpid()}")
        self.addCleanup(real.close)
        tmp = tempfile.mkdtemp(prefix="cmx-input-node-")
        self.addCleanup(shutil.rmtree, tmp, True)
        null = os.stat("/dev/null").st_rdev
        stale = os.path.join(tmp, "event2")
        os.mknod(stale, 0o660 | 0o020000, null)  # the slot's last clone's
        vp = virtualpad.VirtualPad(2, os.path.basename(real.device.path), pads_dir=tmp)
        self.addCleanup(vp.close)
        self.assertNotEqual(vp.node, "event2", "the kernel's name isn't the slot's here")
        self.assertEqual(vp.publish(), stale)
        self.assertEqual(os.stat(stale).st_rdev, os.makedev(*vp.dev))
        self.assertTrue(vp.is_ours(stale))
        self.assertEqual(vp.publish(), stale, "once")
        # The slot's next clone has the name before this one closes.
        os.remove(stale)
        os.mknod(stale, 0o660 | 0o020000, null)
        vp.close()
        self.assertEqual(os.stat(stale).st_rdev, null, "the next clone's node stays")


@unittest.skipUnless(sys.platform.startswith("linux") and can_uinput(),
                     "needs Linux, python3-evdev and /dev/uinput (run it in the sim, as root)")
class CloneCloseTest(unittest.TestCase):
    """Closing a game's clone while the game waits on a rumble upload we
    haven't answered (seen on the Pi): with python-evdev's own
    handle on the clone's node, close() waited 30 s on the node's lock,
    which the game's upload held, and couchmix-input read nothing."""

    def test_closing_a_clone_doesnt_wait_for_the_games_upload(self):
        import virtualpad
        from evdev import AbsInfo, UInput, ecodes as e
        stick = AbsInfo(0, -32768, 32767, 16, 128, 0)
        real = UInput({e.EV_KEY: [e.BTN_A, e.BTN_B, e.BTN_MODE], e.EV_ABS: [(e.ABS_X, stick)],
                       e.EV_FF: [e.FF_RUMBLE]},
                      name=f"Microsoft X-Box 360 pad {TAG}", vendor=0x045E, product=0x028E, phys="cmx-input-test/ffreal",
                      max_effects=16)
        self.addCleanup(real.close)
        tmp = tempfile.mkdtemp(prefix="cmx-input-clone-")
        self.addCleanup(shutil.rmtree, tmp, True)
        vp = virtualpad.VirtualPad(0, os.path.basename(real.device.path), pads_dir=tmp)
        self.assertIsNone(getattr(vp.ui, "device", None), "nothing of ours open on the clone's node")
        self.assertIsNotNone(vp.node, "the clone's event node")
        # The game: its upload waits for an answer that never comes.
        game = subprocess.Popen([sys.executable, "-c", f"""
import sys
from evdev import InputDevice, ecodes as e, ff
dev = InputDevice("/dev/input/{vp.node}")
eff = ff.Effect(e.FF_RUMBLE, -1, 0, ff.Trigger(0, 0), ff.Replay(1000, 0),
                ff.EffectType(ff_rumble_effect=ff.Rumble(strong_magnitude=0xC000, weak_magnitude=0x4000)))
print("uploading", flush=True)
try:
    dev.upload_effect(eff)
    print("answered", flush=True)
except OSError as x:
    print("refused", x.errno, flush=True)
"""], stdout=subprocess.PIPE, text=True)
        self.addCleanup(game.kill)
        self.assertEqual(game.stdout.readline().strip(), "uploading")

        def waiting():
            try:
                with open(f"/proc/{game.pid}/wchan") as f:
                    return f.read().startswith("uinput")
            except OSError:
                return False
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not waiting():
            time.sleep(0.02)
        self.assertTrue(waiting(), "the game's upload waiting on us")
        t = time.monotonic()
        vp.close()
        took = time.monotonic() - t
        self.assertLess(took, 2.0, f"closing the clone took {took:.1f} s")
        out, _ = game.communicate(timeout=5)
        self.assertTrue(out.startswith("refused"), out)


@unittest.skipUnless(sys.platform.startswith("linux") and can_uinput() and os.geteuid() == 0,
                     "needs Linux, python3-evdev, /dev/uinput and root (run it in the sim, as root)")
class ForceFeedbackTest(unittest.TestCase):
    """A game's rumble upload to its clone is answered by a thread of its
    own (virtualpad.ForceFeedback), whatever couchmix-input's loop is doing:
    here the loop is this test's main thread, busy in Python the whole time
    (it was SDL opening a pad plugged in, and a clone made, that held
    uploads up to 133 ms in the sim). The game's play comes back for the
    loop."""

    GAME = """
import json, sys, time
from evdev import InputDevice, ecodes as e, ff
dev = InputDevice(sys.argv[1])
eff = ff.Effect(e.FF_RUMBLE, -1, 0, ff.Trigger(0, 0), ff.Replay(300, 0),
                ff.EffectType(ff_rumble_effect=ff.Rumble(strong_magnitude=0xC000, weak_magnitude=0x4000)))
took = []
for _ in range(20):
    t = time.perf_counter()
    eff.id = dev.upload_effect(eff)
    took.append(time.perf_counter() - t)
    time.sleep(0.02)
dev.write(e.EV_FF, eff.id, 1)
print(json.dumps(took), flush=True)
"""

    def test_an_upload_is_answered_with_the_loop_busy(self):
        import select
        import virtualpad
        from evdev import UInput, ecodes as e
        real = UInput({e.EV_KEY: [e.BTN_A, e.BTN_B, e.BTN_MODE], e.EV_FF: [e.FF_RUMBLE]},
                      name=f"ff pad {TAG}", phys=f"cmx-input-test/ff{os.getpid()}", max_effects=16)
        self.addCleanup(real.close)
        tmp = tempfile.mkdtemp(prefix="cmx-input-ff-")
        self.addCleanup(shutil.rmtree, tmp, True)
        vp = virtualpad.VirtualPad(0, os.path.basename(real.device.path), pads_dir=tmp)
        self.addCleanup(vp.close)
        node = vp.publish()
        self.assertIsNotNone(node)
        fb = virtualpad.ForceFeedback()
        self.addCleanup(fb.close)
        fb.add(vp)
        game = subprocess.Popen([sys.executable, "-c", self.GAME, node], stdout=subprocess.PIPE, text=True)
        self.addCleanup(game.kill)
        n, deadline = 0, time.monotonic() + 30
        while game.poll() is None and time.monotonic() < deadline:
            n += 1  # the loop, never free: Python, holding the GIL as it may
        out, _ = game.communicate(timeout=5)
        took = json.loads(out)
        self.assertEqual(len(took), 20)
        self.assertLess(max(took), 0.05, f"uploads took up to {max(took) * 1000:.1f} ms")
        # Its play, for the loop; then, the game gone, its effect erased as
        # it plays: a stop.
        plays, deadline = [], time.monotonic() + 3
        while len(plays) < 2 and time.monotonic() < deadline:
            if select.select([fb.fd], [], [], 0.1)[0]:
                plays += [(v, p) for v, ps in fb.plays() for p in ps]
        self.assertEqual(plays, [(vp, (0xC000, 0x4000, 300)), (vp, (0, 0, 0))])
        self.assertEqual(vp.effects, {})
        fb.remove(vp)


class LogFile(unittest.TestCase):
    def test_input_jsonl_rotates_by_size(self):
        tmp = tempfile.mkdtemp(prefix="logrot-")
        path = os.path.join(tmp, "input.jsonl")
        log = ci.JsonLog(path, max_bytes=600)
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
        log = ci.JsonLog(path, max_bytes=600)
        log.write_line(json.dumps({"t": 100, "kind": "x", "pad": "p" * 400}) + "\n")
        log.close()
        self.assertLessEqual(os.path.getsize(path), 600)

    def test_a_stalled_card_doesnt_hold_the_loop(self):
        """The Pi's SD card can hold one append for 3 s under a big write:
        the loop that logs a press goes on regardless."""
        tmp = tempfile.mkdtemp(prefix="logstall-")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "input.jsonl")
        log = ci.JsonLog(path)
        card = threading.Event()
        real = log.append
        log.append = lambda line: (card.wait(5), real(line))
        t = time.monotonic()
        for i in range(50):
            log.write_line(json.dumps({"t": i, "kind": "press"}) + "\n")
        self.assertLess(time.monotonic() - t, 0.5, "write_line waited for the card")
        card.set()
        log.flush()
        with open(path) as f:
            self.assertEqual([json.loads(line)["t"] for line in f], list(range(50)))
        log.close()


class PadNodeValidationTest(unittest.TestCase):
    """couchmix-pad-node argument validation before mknod (needs only sh)."""

    SCRIPT = os.path.join(os.path.dirname(HERE), "setup", "udev", "couchmix-pad-node")

    @unittest.skipUnless(shutil.which("sh"), "needs sh")
    def test_major_and_minor_validated_separately(self):
        tmp = tempfile.mkdtemp(prefix="cmx-input-padval-")
        self.addCleanup(shutil.rmtree, tmp, True)
        pads_dir = os.path.join(tmp, "pads")
        for args in (
            ("add", "event0", "13", "", "couchmix/pad0"),
            ("add", "event0", "", "81", "couchmix/pad0"),
            ("add", "event0", "13a", "81", "couchmix/pad0"),
            ("add", "event0", "13", "81b", "couchmix/pad0"),
            ("add", "event0", "-1", "81", "couchmix/pad0"),
            ("remove", "event0", "13"),
            ("remove", "event0", "13", ""),
            ("remove", "event0", "", "81"),
        ):
            r = subprocess.run(["sh", self.SCRIPT, *args],
                               env=dict(os.environ, COUCHMIX_PADS_DIR=pads_dir),
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 2, (args, r.stderr))
            self.assertIn("no device number", r.stderr, args)


class ForceFeedbackResilienceTest(unittest.TestCase):
    """VirtualPad.read_ff() and ForceFeedback survive mid-rumble OSErrors."""

    def make_vp_stub(self, ui):
        import virtualpad
        if not hasattr(ui, "fd"):
            ui.fd = -1
        vp = object.__new__(virtualpad.VirtualPad)
        vp.slot = 0
        vp.ui = ui
        vp.effects = {}
        vp.playing = None
        vp.published = None
        return vp

    def test_read_ff_catches_oserror_on_upload_and_erase(self):
        import virtualpad

        ev_upload = types.SimpleNamespace(type=virtualpad.EV_UINPUT, code=virtualpad.UI_FF_UPLOAD, value=1)
        ev_erase = types.SimpleNamespace(type=virtualpad.EV_UINPUT, code=virtualpad.UI_FF_ERASE, value=2)
        ev_play = types.SimpleNamespace(type=virtualpad.EV_FF, code=7, value=1)

        class FailBeginUI:
            def read(self):
                return [ev_upload, ev_erase, ev_play]

            def begin_upload(self, _):
                raise OSError(19, "No such device")

            def begin_erase(self, _):
                raise OSError(19, "No such device")

        vp = self.make_vp_stub(FailBeginUI())
        vp.effects[7] = (0x8000, 0x4000, 200)
        self.assertEqual(vp.read_ff(), [(0x8000, 0x4000, 200)])

        class FailEndUI:
            def read(self):
                return [ev_upload, ev_erase]

            def begin_upload(self, _):
                rumble = types.SimpleNamespace(strong_magnitude=0xAAAA, weak_magnitude=0x5555)
                eff = types.SimpleNamespace(
                    id=3,
                    type=virtualpad.FF_RUMBLE,
                    u=types.SimpleNamespace(ff_rumble_effect=rumble),
                    ff_replay=types.SimpleNamespace(length=100),
                )
                return types.SimpleNamespace(effect=eff, retval=0)

            def end_upload(self, _):
                raise OSError(19, "No such device")

            def begin_erase(self, _):
                return types.SimpleNamespace(effect_id=3, retval=0)

            def end_erase(self, _):
                raise OSError(19, "No such device")

        vp2 = self.make_vp_stub(FailEndUI())
        vp2.playing = 3
        self.assertEqual(vp2.read_ff(), [(0, 0, 0)])

    @unittest.skipUnless(hasattr(__import__("select"), "poll"), "needs select.poll")
    def test_force_feedback_isolates_per_pad_oserror_and_wakes_waiters_on_exit(self):
        import select
        import virtualpad

        r_bad, w_bad = os.pipe()
        r_good, w_good = os.pipe()
        for fd in (r_bad, w_bad, r_good, w_good):
            os.set_blocking(fd, False)
            self.addCleanup(lambda f=fd: os.close(f) if not self._closed_fd(f) else None)

        class BadPad:
            fd = r_bad

            def read_ff(self):
                os.read(r_bad, 64)
                raise OSError(19, "No such device")

        class GoodPad:
            fd = r_good

            def read_ff(self):
                os.read(r_good, 64)
                return [(0xC000, 0x2000, 150)]

        fb = virtualpad.ForceFeedback()
        self.addCleanup(fb.close)
        bad, good = BadPad(), GoodPad()
        fb.add(bad)
        fb.add(good)

        os.write(w_bad, b"1")
        time.sleep(0.05)
        self.assertTrue(fb.thread.is_alive(), "per-pad OSError must not kill force-feedback thread")

        os.write(w_good, b"1")
        deadline = time.monotonic() + 2.0
        got = []
        while not got and time.monotonic() < deadline:
            if select.select([fb.fd], [], [], 0.05)[0]:
                got = fb.plays()
        self.assertEqual(got, [(good, [(0xC000, 0x2000, 150)])])

        t0 = time.monotonic()
        fb.remove(bad, timeout=2.0)
        self.assertLess(time.monotonic() - t0, 0.3)
        fb.close()

        # Simulate unexpected fatal error inside ForceFeedback.run: finally must
        # set closed=True and wake remove() immediately instead of hanging.
        class CrashPad:
            fd = r_good

            def read_ff(self):
                os.read(r_good, 64)
                raise RuntimeError("boom")

        fb2 = virtualpad.ForceFeedback()
        self.addCleanup(fb2.close)
        crash = CrashPad()
        old_hook = threading.excepthook
        threading.excepthook = lambda _args: None
        try:
            fb2.add(crash)
            os.write(w_good, b"1")
            fb2.thread.join(1.0)
        finally:
            threading.excepthook = old_hook
        self.assertFalse(fb2.thread.is_alive())
        self.assertTrue(fb2.closed)
        t0 = time.monotonic()
        fb2.remove(crash, timeout=2.0)
        self.assertLess(time.monotonic() - t0, 0.2)

    @staticmethod
    def _closed_fd(fd):
        try:
            os.fstat(fd)
            return False
        except OSError:
            return True


class RuntimeAndShutdownTest(unittest.TestCase):
    """runtime_dir fallback, 0600 socket mode, and clean SIGTERM virtual-pad cleanup."""

    def test_runtime_dir_prefers_xdg_then_run_user_uid_then_tmp(self):
        tmp = tempfile.mkdtemp(prefix="cmx-input-rt-")
        self.addCleanup(shutil.rmtree, tmp, True)
        uid = os.getuid()
        user_dir = os.path.join(tmp, str(uid))
        os.makedirs(user_dir, mode=0o700)

        self.assertEqual(ci.runtime_dir({"XDG_RUNTIME_DIR": "/custom/xdg"}, uid=uid, run_user_dir=tmp), "/custom/xdg")
        self.assertEqual(ci.runtime_dir({}, uid=uid, run_user_dir=tmp), user_dir)
        self.assertEqual(ci.runtime_dir({"XDG_RUNTIME_DIR": ""}, uid=uid, run_user_dir=tmp), user_dir)
        # Wrong UID falls back to /tmp.
        self.assertEqual(ci.runtime_dir({}, uid=uid + 1, run_user_dir=tmp), "/tmp")
        # Symlink is rejected in favor of /tmp.
        sym_root = os.path.join(tmp, "sym")
        os.makedirs(sym_root)
        os.symlink(user_dir, os.path.join(sym_root, str(uid)))
        self.assertEqual(ci.runtime_dir({}, uid=uid, run_user_dir=sym_root), "/tmp")

    def test_listen_socket_is_mode_0600_and_stop_cleans_virtual_pads(self):
        import stat as stat_mod

        tmp = tempfile.mkdtemp(prefix="cmx-input-stop-")
        self.addCleanup(shutil.rmtree, tmp, True)
        sock_path = os.path.join(tmp, "input.sock")
        pads_dir = os.path.join(tmp, "pads")
        os.makedirs(pads_dir)
        fake_node = os.path.join(pads_dir, "event0")
        with open(fake_node, "w") as f:
            f.write("clone")

        closed_slots = []

        class FakeVP:
            slot = 0

            def close(self):
                closed_slots.append(self.slot)
                if os.path.exists(fake_node):
                    os.remove(fake_node)

        args = types.SimpleNamespace(listen=sock_path, socket=os.path.join(tmp, "sup.sock"),
                                     results=tmp, pads_dir=pads_dir)
        svc = ci.Service(args)
        svc.virtual[0] = FakeVP()
        started = threading.Event()
        orig_listen = svc.listen

        def listen_and_flag():
            orig_listen()
            started.set()

        svc.listen = listen_and_flag
        t = threading.Thread(target=svc.run, daemon=True)
        t.start()
        self.assertTrue(started.wait(2.0))
        self.assertEqual(stat_mod.S_IMODE(os.stat(sock_path).st_mode), 0o600)

        # Repeated stop() calls (as from repeated SIGTERMs) wake select() cleanly
        # and run close() -> drop_virtual() exactly once.
        svc.stop()
        svc.stop()
        t.join(2.0)
        self.assertFalse(t.is_alive())
        self.assertEqual(closed_slots, [0])
        self.assertFalse(os.path.exists(fake_node))
        self.assertFalse(os.path.exists(sock_path))
        # Idempotent close().
        svc.close()
        self.assertEqual(closed_slots, [0])

    def test_sdl_open_reclaims_leaked_blocking_ro_fd_only(self):
        """SDL2 2.32.4's GetSensorByJoystick leaks an O_RDONLY|O_CLOEXEC (no
        O_NONBLOCK) fd on the event node when EVIOCGUNIQ fails. SDL.open must
        close that newly leaked probe fd while leaving both pre-existing fds
        and SDL's own O_NONBLOCK joystick fd open."""
        tmp = tempfile.mkdtemp(prefix="cmx-input-fdleak-")
        self.addCleanup(shutil.rmtree, tmp, True)
        node_path = os.path.join(tmp, "event7")
        with open(node_path, "wb"):
            pass

        # Pre-existing blocking O_RDONLY fd on the same path must not be closed.
        pre_fd = os.open(node_path, os.O_RDONLY | os.O_CLOEXEC)
        self.addCleanup(lambda: os.close(pre_fd) if _fd_open(pre_fd) else None)
        opened_fds = {}

        class FakeLib:
            def SDL_JoystickPathForIndex(self, idx):
                return b"/dev/input/event7"

            def SDL_GameControllerOpen(self, idx):
                # Simulate SDL2 leaking a blocking O_RDONLY probe fd alongside
                # opening its real O_NONBLOCK joystick fd.
                opened_fds["leaked"] = os.open(node_path, os.O_RDONLY | os.O_CLOEXEC)
                if idx == 0:
                    opened_fds["kept"] = os.open(node_path, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
                    return 0x1234
                return 0

            def SDL_GameControllerName(self, gc):
                return b"X360 Controller"

            def SDL_GameControllerGetBindForButton(self, gc, btn):
                return ci.SDL.Bind(1, 8, 0)

        def _fd_open(fd):
            try:
                os.fstat(fd)
                return True
            except OSError:
                return False

        sdl = object.__new__(ci.SDL)
        sdl.lib = FakeLib()
        orig_blocking = ci.blocking_ro_fds

        def fake_blocking(path):
            return orig_blocking(node_path if path == "/dev/input/event7" else path)

        ci.blocking_ro_fds = fake_blocking
        self.addCleanup(setattr, ci, "blocking_ro_fds", orig_blocking)

        res = sdl.open(0)
        self.assertIsNotNone(res)
        self.assertEqual(res[2], "event7")
        self.assertFalse(_fd_open(opened_fds["leaked"]), "leaked blocking O_RDONLY probe fd must be closed")
        self.assertTrue(_fd_open(opened_fds["kept"]), "SDL's O_NONBLOCK joystick fd must stay open")
        self.assertTrue(_fd_open(pre_fd), "pre-existing fd must stay open")
        os.close(opened_fds["kept"])

        # Even if SDL_GameControllerOpen fails (returns 0), a probe fd leaked
        # before failure must still be closed.
        self.assertIsNone(sdl.open(1))
        self.assertFalse(_fd_open(opened_fds["leaked"]), "probe fd leaked on failed open must be closed")
        self.assertTrue(_fd_open(pre_fd))


if __name__ == "__main__":
    unittest.main()
