#!/usr/bin/env python3
"""Tests for couchmix_bt.py.

BluezTest runs the manager against python-dbusmock's bluez5 template on a
private system bus. The template is shallow where Couchmix cares: Pair never
calls the agent, there's no Bonded, discovery finds nothing by itself, and
nothing fails. So each test extends it at runtime: AddDevice plus
UpdateProperties for pads that turn up during discovery, AddMethod for Pair
and Connect that fail or bond the way a test needs, and a CallAgent helper
that calls the manager's agent from the mock, which owns org.bluez, the way
bluetoothd does. Run them in Docker (from console/):

    bt/run-tests.sh
    bt/run-tests.sh BluezTest.test_repair_after_already_exists
    bt/run-tests.sh -k multi                 the pairing screen's sessions

FakeBackendTest needs only Python, so it also runs on the Mac:

    python3 bt/test_couchmix_bt.py FakeBackendTest

Set CMBT_VERBOSE=1 to print the manager's and the mock's logs after each test.
"""

import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BT = os.path.join(HERE, "couchmix_bt.py")

try:
    import dbus
    import dbusmock
except ImportError:
    dbus = dbusmock = None

DEVICE = "org.bluez.Device1"
ADAPTER = "org.bluez.Adapter1"
AGENT_MANAGER = "org.bluez.AgentManager1"
PROPS = "org.freedesktop.DBus.Properties"
TEST_IFACE = "com.couchmix.Test"
AGENT_PATH = "/couchmix/bt/agent"
ADAPTER_PATH = "/org/bluez/hci0"
HID_UUID = "00001124-0000-1000-8000-00805f9b34fb"
A2DP_SINK = "0000110b-0000-1000-8000-00805f9b34fb"
EARBUDS = "A0:00:00:00:00:01"
SPEAKER = "A0:00:00:00:00:02"
GAMEPAD_CLASS = 0x002508
KEYBOARD_CLASS = 0x002540


def wait_until(fn, timeout=10.0, what="condition"):
    deadline = time.monotonic() + timeout
    while True:
        v = fn()
        if v:
            return v
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.05)


class Client:
    """A socket client, like the supervisor will be: replies come back in
    order, events queue up and can be waited for in sequence."""

    def __init__(self, path, timeout=10.0):
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.connect(path)
                break
            except OSError:
                self.sock.close()
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        self.replies = queue.Queue()
        self.events = []
        self.cursor = 0
        self.cond = threading.Condition()
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        try:
            for line in self.sock.makefile("rb"):
                msg = json.loads(line)
                if "event" in msg:
                    with self.cond:
                        self.events.append(msg)
                        self.cond.notify_all()
                else:
                    self.replies.put(msg)
        except (OSError, ValueError):
            pass

    def cmd(self, cmd, **kw):
        self.sock.sendall((json.dumps({"cmd": cmd, **kw}) + "\n").encode())
        reply = self.replies.get(timeout=15)
        assert reply.get("reply_to") == cmd, reply
        return reply

    @staticmethod
    def matches(e, event, match):
        return e["event"] == event and all(e.get(k) == v for k, v in match.items())

    def wait(self, event, timeout=10.0, **match):
        """The next event like this after the last one waited for."""
        deadline = time.monotonic() + timeout
        with self.cond:
            while True:
                for i in range(self.cursor, len(self.events)):
                    if self.matches(self.events[i], event, match):
                        self.cursor = i + 1
                        return self.events[i]
                left = deadline - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"no {event} {match}; events: {self.events[self.cursor:]}")
                self.cond.wait(left)

    def all(self, event, **match):
        with self.cond:
            return [e for e in self.events if self.matches(e, event, match)]

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class ManagerProcess:
    def __init__(self, tmp, backend, extra):
        self.sock = os.path.join(tmp, "bt.sock")
        self.log_path = os.path.join(tmp, "manager.log")
        # The input check is off unless a test turns it on: the container's
        # /sys/class/input has none of the mock's pads. So is the hold
        # around a pad's connection, which would only slow the other tests,
        # and the link supervision timeout, which has no helper here. A
        # paired pad heard by inquiry has half a second to show it's only
        # reconnecting.
        cmd = [sys.executable, BT, "--backend", backend, "--socket", self.sock, "--results", tmp,
               "--prompt-timeout", "2", "--connect-delay", "0.1", "--bonded-wait", "0.5",
               "--pair-window", "10", "--input-wait", "0", "--settle", "0", "--link-timeout", "0",
               "--repair-grace", "0.5",
               "--sys-input", os.path.join(tmp, "sys-input"), "--dev-input", os.path.join(tmp, "dev-input"),
               *extra]
        self.log = open(self.log_path, "w")
        self.proc = subprocess.Popen(cmd, stdout=self.log, stderr=subprocess.STDOUT)
        self.log_client = None  # sync_log's own connection

    def sync_log(self):
        """Everything the manager has logged so far in bt-events.jsonl: it
        writes it from a thread of its own (JsonLog), a moment after the
        reply or event it goes with. Nothing to wait for once it has
        stopped: SIGTERM flushes the log."""
        if self.proc.poll() is not None:
            return
        try:
            if self.log_client is None:
                self.log_client = Client(self.sock, timeout=2.0)
            self.log_client.cmd("sync_log")
        except (OSError, queue.Empty):
            pass  # gone meanwhile: what's in the file is all there is

    def stop(self):
        if self.log_client:
            self.log_client.close()
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.log.close()
        return self.proc.returncode


# ─── Code run inside the mock (python-dbusmock AddMethod snippets) ────────
# They run with `self` as the mock object, `args`, the `dbus` module and the
# mock's `objects` table.

# Pair the way BlueZ does once the adapter is bondable: Paired and Bonded.
# Also records whether discovery was still running at the time.
PAIR = """
props = self.props["org.bluez.Device1"]
self.discovering_at_pair = bool(objects[props["Adapter"]].props["org.bluez.Adapter1"]["Discovering"])
if props["Paired"]:
    raise dbus.exceptions.DBusException("Already Exists", name="org.bluez.Error.AlreadyExists")
self.UpdateProperties("org.bluez.Device1", {"Paired": dbus.Boolean(True), "Bonded": dbus.Boolean(BONDED)})
"""
PAIR_OK = PAIR.replace("BONDED", "True")
PAIR_NOT_BONDED = PAIR.replace("BONDED", "False")

# Pair as BlueZ does it for a pad that isn't connected: the link comes up
# first (Connected, from the kernel's Device Connected), then the bond
# (Paired), in two PropertiesChanged.
PAIR_CONNECTS_FIRST = """
self.UpdateProperties("org.bluez.Device1", {"Connected": dbus.Boolean(True)})
time.sleep(0.3)
""" + PAIR_OK

# The link comes up, and then the pad refuses to bond. The test drops the
# link itself a moment later, as the kernel does once nobody holds it.
PAIR_CONNECTS_THEN_FAILS = """
self.UpdateProperties("org.bluez.Device1", {"Connected": dbus.Boolean(True)})
time.sleep(0.3)
raise dbus.exceptions.DBusException("Authentication Failed", name="org.bluez.Error.AuthenticationFailed")
"""


# A pad whose own key is gone, connected with the Pi's old one: the link
# comes up and drops, and Connect fails.
CONNECT_FLAPS = """
self.UpdateProperties("org.bluez.Device1", {"Connected": dbus.Boolean(True)})
time.sleep(0.1)
self.UpdateProperties("org.bluez.Device1", {"Connected": dbus.Boolean(False)})
raise dbus.exceptions.DBusException("br-connection-create-socket", name="org.bluez.Error.Failed")
"""


def pair_error(name):
    return f'raise dbus.exceptions.DBusException("pairing failed", name="{name}")'


def connect_flaky(failures):
    return f"""
self.connect_tries = getattr(self, "connect_tries", 0) + 1
if self.connect_tries <= {failures}:
    raise dbus.exceptions.DBusException("Page Timeout", name="org.bluez.Error.Failed")
self.UpdateProperties("org.bluez.Device1", {{"Connected": dbus.Boolean(True)}})
"""


def pair_asking_agent(manager_bus_name, device_path):
    """Pair that, like bluetoothd mid-bond, asks the default agent first."""
    return f"""
try:
    self.connection.call_blocking("{manager_bus_name}", "{AGENT_PATH}", "org.bluez.Agent1",
        "RequestConfirmation", "ou", [dbus.ObjectPath("{device_path}"), dbus.UInt32(123456)], timeout=5)
    self.agent_said = "ok"
except dbus.exceptions.DBusException as e:
    self.agent_said = e.get_dbus_name()
""" + PAIR_OK


# Call the manager's agent from the mock (the org.bluez owner) without
# blocking the mock, so the test can answer the prompt in the meantime.
CALL_AGENT = """
bus_name, method, device, extra = args
if not hasattr(self, "agent_replies"):
    self.agent_replies = {}
key = str(len(self.agent_replies))
self.agent_replies[key] = ""
if method == "AuthorizeService":
    sig, values = "os", [dbus.ObjectPath(device), str(extra)]
elif method == "RequestConfirmation":
    sig, values = "ou", [dbus.ObjectPath(device), dbus.UInt32(int(extra or 0))]
elif method == "Cancel":
    sig, values = "", []
else:  # RequestAuthorization, RequestPinCode, RequestPasskey
    sig, values = "o", [dbus.ObjectPath(device)]
def ok(*r, _s=self, _k=key):
    _s.agent_replies[_k] = "ok " + " ".join(str(x) for x in r)
def err(e, _s=self, _k=key):
    _s.agent_replies[_k] = "error " + e.get_dbus_name()
self.connection.call_async(bus_name, "/couchmix/bt/agent", "org.bluez.Agent1", method, sig, values, ok, err)
ret = key
"""
AGENT_REPLY = 'ret = self.agent_replies.get(args[0], "")'
GET_ATTR = 'ret = str(getattr(self, args[0], ""))'

# Pair for a pad that takes a while to bond.
SLOW_PAIR = "time.sleep(1.5)\n" + PAIR_OK

# StopDiscovery as BlueZ answers it while a StartDiscovery's reply is pending.
STOP_BUSY_TWICE = """
self.stop_tries = getattr(self, "stop_tries", 0) + 1
if self.stop_tries <= 2:
    raise dbus.exceptions.DBusException("Operation already in progress", name="org.bluez.Error.InProgress")
self.UpdateProperties("org.bluez.Adapter1", {"Discovering": dbus.Boolean(False)})
"""

# Adapter discovery calls that take a while to answer, as BlueZ's do while
# the controller works. The mock blocks meanwhile, which is fine: the
# manager is a separate process.
SLOW_START_DISCOVERY = """
time.sleep(1.0)
self.UpdateProperties("org.bluez.Adapter1", {"Discovering": dbus.Boolean(True)})
"""
SLOW_STOP_DISCOVERY = """
time.sleep(1.0)
self.UpdateProperties("org.bluez.Adapter1", {"Discovering": dbus.Boolean(False)})
"""

# RemoveDevice on a connected pad whose link is dying: BlueZ answers only
# once the disconnect completes, which can take as long as the link
# supervision timeout.
SLOW_REMOVE_DEVICE = """
time.sleep(5.5)
self.RemoveObject(args[0])
objects["/"].EmitSignal("org.freedesktop.DBus.ObjectManager", "InterfacesRemoved", "oas",
                        [dbus.ObjectPath(args[0]), ["org.bluez.Device1"]])
"""

# Disconnect as BlueZ does it: Connected goes false. (The template's only
# signals it, and leaves the property as it was.)
DISCONNECT = 'self.UpdateProperties("org.bluez.Device1", {"Connected": dbus.Boolean(False)})'

# BlueZ with AlwaysPairable=false: the adapter stops being bondable when the
# last agent goes away.
UNREGISTER_CLEARS_PAIRABLE = """
self.agent_paths.remove(args[0])
objects["/org/bluez/hci0"].UpdateProperties("org.bluez.Adapter1", {"Pairable": dbus.Boolean(False)})
"""


@unittest.skipIf(dbusmock is None, "needs python-dbusmock and dbus-python (run bt/run-tests.sh)")
class BluezTest(dbusmock.DBusTestCase if dbusmock else unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.start_system_bus()
        cls.dbus_con = cls.get_dbus(system_bus=True)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmbt-")
        self.mgr = None
        self.client = None
        self.mock_proc = None
        self.start_bluez()

    def tearDown(self):
        if self.client:
            self.client.close()
        if self.mgr:
            self.mgr.stop()
        self.stop_bluez()
        if os.environ.get("CMBT_VERBOSE"):
            for name in ("manager.log", "bluez-mock.log"):
                path = os.path.join(self.tmp, name)
                if os.path.exists(path):
                    with open(path) as f:
                        print(f"\n--- {self._testMethodName}: {name}\n" + f.read())
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ── the mock ──
    def start_bluez(self, pairable=False):
        self.mock_log = open(os.path.join(self.tmp, "bluez-mock.log"), "a")
        self.mock_proc, obj = self.spawn_server_template("bluez5", {}, stdout=self.mock_log)
        self.bluez = dbus.Interface(obj, "org.bluez.Mock")
        self.bluez.AddAdapter("hci0", "couchmix")
        # The Pi after boot: no agent registered, so not pairable.
        self.mock(ADAPTER_PATH).UpdateProperties(ADAPTER, {"Pairable": dbus.Boolean(pairable)})
        root = self.mock("/")
        root.AddMethod(TEST_IFACE, "CallAgent", "ssss", "s", CALL_AGENT)
        root.AddMethod(TEST_IFACE, "AgentReply", "s", "s", AGENT_REPLY)

    def stop_bluez(self):
        if self.mock_proc and self.mock_proc.poll() is None:
            self.mock_proc.terminate()
            self.mock_proc.wait()
        self.mock_log.close()

    def mock(self, path):
        return dbus.Interface(self.dbus_con.get_object("org.bluez", path), dbusmock.MOCK_IFACE)

    def helpers(self, path):
        return dbus.Interface(self.dbus_con.get_object("org.bluez", path), TEST_IFACE)

    def prop(self, path, iface, name):
        return self.dbus_con.get_object("org.bluez", path).Get(iface, name, dbus_interface=PROPS)

    def calls(self, path, method):
        return [list(args) for _, m, args in self.mock(path).GetCalls() if m == method]

    def add_device(self, address, name="Pro Controller", rssi=-55, icon="input-gaming",
                   cls=GAMEPAD_CLASS, pair=PAIR_OK, connect=None, **props):
        """A device as discovery reports it: AddDevice gives a phone, which is
        then updated to what the test wants in one PropertiesChanged."""
        path = self.bluez.AddDevice("hci0", address, name)
        dev = self.mock(path)
        dev.AddProperty(DEVICE, "Bonded", dbus.Boolean(False))
        if pair:
            dev.AddMethod(DEVICE, "Pair", "", "", pair)
        if connect:
            dev.AddMethod(DEVICE, "Connect", "", "", connect)
        dev.AddMethod(TEST_IFACE, "GetAttr", "s", "s", GET_ATTR)
        update = {"Icon": icon, "Class": dbus.UInt32(cls)}
        if icon == "input-gaming":
            update["UUIDs"] = dbus.Array([HID_UUID], signature="s")
        if rssi is not None:
            update["RSSI"] = dbus.Int16(rssi)
        update.update(props)
        dev.UpdateProperties(DEVICE, update)
        return path

    def add_paired_pad(self, address, connected=False, **props):
        """A pad the Pi already has a bond for, as if from a previous boot."""
        path = self.add_device(address, rssi=None, Paired=dbus.Boolean(True), Bonded=dbus.Boolean(True),
                               Trusted=dbus.Boolean(True), **props)
        if connected:
            self.bluez.ConnectDevice("hci0", address)
        return path

    def add_audio(self, address=EARBUDS, saved=False, **props):
        if saved:
            props.update(Paired=dbus.Boolean(True), Bonded=dbus.Boolean(True), Trusted=dbus.Boolean(True))
        path = self.add_device(address, "Earbuds" if address == EARBUDS else "Speaker", icon="audio-card",
                               cls=0x240418, UUIDs=dbus.Array([A2DP_SINK], signature="s"), **props)
        self.mock(path).AddMethod(DEVICE, "Disconnect", "", "", DISCONNECT)
        return path

    def attr(self, path, name):
        return self.helpers(path).GetAttr(name)

    def events_log(self):
        """The manager's bt-events.jsonl: everything logged so far."""
        if self.mgr:
            self.mgr.sync_log()
        try:
            with open(os.path.join(self.tmp, "bt-events.jsonl")) as f:
                return [json.loads(line) for line in f]
        except FileNotFoundError:
            return []

    def logged(self, kind, **match):
        """Records of this kind in the manager's bt-events.jsonl."""
        return [r for r in self.events_log() if r["kind"] == kind and all(r.get(k) == v for k, v in match.items())]

    def wait_logged(self, kind, timeout=10.0, after=0.0, **match):
        return wait_until(lambda: [r for r in self.logged(kind, **match) if r["t"] > after],
                          timeout, f"{kind} {match}")[0]

    def call_agent(self, method, device="/", extra=""):
        return self.helpers("/").CallAgent(self.bus_name, method, device, str(extra))

    def agent_reply(self, key, timeout=10.0):
        return wait_until(lambda: str(self.helpers("/").AgentReply(key)), timeout, "agent reply").strip()

    # ── the manager ──
    def start_manager(self, *extra, connect=True):
        self.mgr = ManagerProcess(self.tmp, "bluez", extra)
        if not connect:
            return
        self.client = Client(self.mgr.sock)
        status = wait_until(lambda: (lambda s: s if s["agent"]["default"] and s["adapter"] else None)(
            self.client.cmd("status")), what="agent registration")
        self.bus_name = status["bus_name"]
        return status

    # ── startup ──
    def test_startup_registers_default_agent_and_turns_pairable_on(self):
        status = self.start_manager()
        self.assertEqual(self.calls("/org/bluez", "RegisterAgent"), [[AGENT_PATH, "NoInputNoOutput"]])
        self.assertEqual(self.calls("/org/bluez", "RequestDefaultAgent"), [[AGENT_PATH]])
        wait_until(lambda: self.prop(ADAPTER_PATH, ADAPTER, "Pairable"), what="Pairable")
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Discoverable"))
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Discovering"))
        self.assertTrue(status["bluez"])
        self.assertEqual(self.client.cmd("status")["adapter"]["pairable"], True)

    def test_read_only_changes_nothing_and_rejects_the_agent(self):
        pad = self.add_paired_pad("E4:17:D8:00:00:01")
        self.start_manager("--read-only")
        time.sleep(0.3)
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Pairable"))
        self.assertFalse(self.client.cmd("pair_start")["ok"])
        self.assertFalse(self.client.cmd("forget", address="E4:17:D8:00:00:01")["ok"])
        self.assertEqual(self.agent_reply(self.call_agent("AuthorizeService", pad, HID_UUID)),
                         "error org.bluez.Error.Rejected")
        self.assertEqual(self.client.all("prompt"), [])
        r = self.client.cmd("scan", seconds=0.5)
        self.assertTrue(r["ok"])
        self.assertEqual(self.client.wait("session_done")["result"], "scanned")
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [])

    def test_read_only_puts_pairable_back_on_exit(self):
        # Pairable was on before we started, as on the Pi. Unregistering our
        # agent clears it; read-only mode has to leave it as it found it.
        self.mock(ADAPTER_PATH).UpdateProperties(ADAPTER, {"Pairable": dbus.Boolean(True)})
        self.mock("/org/bluez").AddMethod(AGENT_MANAGER, "UnregisterAgent", "o", "", UNREGISTER_CLEARS_PAIRABLE)
        self.start_manager("--read-only")
        self.assertEqual(self.mgr.stop(), 0)
        self.assertEqual(self.calls("/org/bluez", "UnregisterAgent"), [[AGENT_PATH]])
        self.assertTrue(self.prop(ADAPTER_PATH, ADAPTER, "Pairable"))

    def test_stop_leaves_pairable_to_bluez(self):
        # Outside read-only mode, Pairable going off as the agent goes is
        # BlueZ's call; the manager mustn't turn it back on on its way out.
        self.mock("/org/bluez").AddMethod(AGENT_MANAGER, "UnregisterAgent", "o", "", UNREGISTER_CLEARS_PAIRABLE)
        self.start_manager()
        wait_until(lambda: self.prop(ADAPTER_PATH, ADAPTER, "Pairable"), what="Pairable")
        self.assertEqual(self.mgr.stop(), 0)
        time.sleep(0.3)
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Pairable"))

    # ── pairing ──
    def test_pairs_the_first_gamepad_and_ignores_everything_else(self):
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("pair_start", rssi_min=-80)["ok"])
        c.wait("discovering", on=True, transport="bredr")
        self.assertEqual(self.calls(ADAPTER_PATH, "SetDiscoveryFilter"), [[{"Transport": "bredr"}]])

        phone = self.add_device("5C:F9:38:00:00:01", "Neighbour's phone", rssi=-40, icon="phone",
                                cls=0x5a020c, pair=None)
        keyboard = self.add_device("DC:2C:26:00:00:02", "Keyboard", rssi=-40, icon="input-keyboard",
                                   cls=KEYBOARD_CLASS)
        weak = self.add_device("E4:17:D8:00:00:03", "Next door's pad", rssi=-92)
        c.wait("found", address="DC:2C:26:00:00:02", verdict="not_gamepad")
        c.wait("found", address="E4:17:D8:00:00:03", verdict="weak_signal")
        pad = self.add_device("E4:17:D8:00:00:04", rssi=-52)

        found = c.wait("found", address="E4:17:D8:00:00:04", verdict="candidate")
        self.assertEqual(found["class"], "0x002508")
        self.assertEqual(found["rssi"], -52)
        c.wait("discovering", on=False)
        c.wait("pairing", address="E4:17:D8:00:00:04")
        self.assertTrue(c.wait("paired", address="E4:17:D8:00:00:04")["bonded"])
        c.wait("connected", address="E4:17:D8:00:00:04")
        done = c.wait("session_done")
        self.assertEqual((done["result"], done["address"]), ("paired", "E4:17:D8:00:00:04"))
        verdicts = {f["address"]: f["verdict"] for f in done["found"]}
        self.assertEqual(verdicts, {"5C:F9:38:00:00:01": "not_gamepad", "DC:2C:26:00:00:02": "not_gamepad",
                                    "E4:17:D8:00:00:03": "weak_signal", "E4:17:D8:00:00:04": "candidate"})

        for other in (phone, keyboard, weak):
            self.assertEqual(self.calls(other, "Pair"), [], other)
        self.assertEqual(len(self.calls(pad, "Pair")), 1)
        self.assertEqual(self.attr(pad, "discovering_at_pair"), "False")
        self.assertTrue(self.prop(pad, DEVICE, "Trusted"))
        self.assertEqual(len(self.calls(pad, "Connect")), 1)
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Discovering"))
        pads = c.cmd("list")["pads"]
        self.assertEqual([(p["address"], p["bonded"], p["trusted"], p["connected"]) for p in pads],
                         [("E4:17:D8:00:00:04", True, True, True)])

    def test_auto_transport_and_rssi_floor_from_the_command(self):
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("pair_start", transport="auto", rssi_min=-60)["ok"])
        c.wait("discovering", on=True, transport="auto")
        self.assertEqual(self.calls(ADAPTER_PATH, "SetDiscoveryFilter"), [[{"Transport": "auto"}]])
        self.add_device("E4:17:D8:00:00:01", rssi=-70)
        c.wait("found", address="E4:17:D8:00:00:01", verdict="weak_signal")
        # The pad is carried closer: its next reading is above the floor.
        self.mock("/org/bluez/hci0/dev_E4_17_D8_00_00_01").UpdateProperties(DEVICE, {"RSSI": dbus.Int16(-50)})
        c.wait("found", address="E4:17:D8:00:00:01", verdict="candidate")
        self.assertEqual(c.wait("session_done")["result"], "paired")

    def test_bonded_pad_that_is_asleep_is_not_found(self):
        # Objects BlueZ already has don't count until discovery reports them.
        self.add_paired_pad("E4:17:D8:00:00:01")
        self.start_manager()
        c = self.client
        c.cmd("pair_start", timeout=1)
        self.assertEqual(c.wait("session_done")["result"], "timeout")
        self.assertEqual(c.all("found"), [])
        self.assertEqual(self.calls("/org/bluez/hci0/dev_E4_17_D8_00_00_01", "Pair"), [])

    def test_repair_after_already_exists(self):
        # The Pi still holds a bond for this pad, but the pad was paired to a
        # Switch since and is now in pairing mode again.
        path = self.add_paired_pad("E4:17:D8:00:00:01")
        self.start_manager()
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        self.mock(path).UpdateProperties(DEVICE, {"RSSI": dbus.Int16(-50)})  # inquiry finds it
        c.wait("pairing", address="E4:17:D8:00:00:01")
        c.wait("forgotten", address="E4:17:D8:00:00:01", reason="repair")
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [[path]])
        c.wait("discovering", on=True)
        # BlueZ forgot the device with its bond; discovery finds it afresh.
        self.add_device("E4:17:D8:00:00:01", rssi=-50)
        c.wait("pairing", address="E4:17:D8:00:00:01")
        done = c.wait("session_done")
        self.assertEqual((done["result"], done["address"]), ("paired", "E4:17:D8:00:00:01"))
        self.assertTrue(self.prop(path, DEVICE, "Bonded"))
        self.assertTrue(self.prop(path, DEVICE, "Trusted"))
        self.assertEqual(c.all("failed"), [])

    def test_already_exists_twice_gives_up(self):
        self.start_manager()
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        # BlueZ keeps saying it holds a bond, even for the rediscovered pad.
        always = pair_error("org.bluez.Error.AlreadyExists")
        bonded = {"Paired": dbus.Boolean(True), "Bonded": dbus.Boolean(True)}
        self.add_device("E4:17:D8:00:00:01", rssi=-50, pair=always, **bonded)
        c.wait("forgotten", address="E4:17:D8:00:00:01", reason="repair")
        c.wait("discovering", on=True)
        self.add_device("E4:17:D8:00:00:01", rssi=-50, pair=always, **bonded)
        self.assertEqual(c.wait("failed")["reason"], "already_exists")
        self.assertEqual(c.wait("session_done")["result"], "already_exists")

    def test_pair_error_fails_the_session(self):
        self.start_manager()
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        pad = self.add_device("E4:17:D8:00:00:01", pair=pair_error("org.bluez.Error.AuthenticationFailed"))
        failed = c.wait("failed")
        self.assertEqual((failed["reason"], failed["error"], failed["address"]),
                         ("pair_failed", "org.bluez.Error.AuthenticationFailed", "E4:17:D8:00:00:01"))
        self.assertEqual(c.wait("session_done")["result"], "pair_failed")
        self.assertFalse(self.prop(pad, DEVICE, "Trusted"))
        self.assertEqual(self.calls(pad, "Connect"), [])
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Discovering"))

    def test_paired_but_not_bonded_is_removed(self):
        self.start_manager()
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        pad = self.add_device("E4:17:D8:00:00:01", pair=PAIR_NOT_BONDED)
        self.assertEqual(c.wait("failed")["reason"], "not_bonded")
        self.assertEqual(c.wait("session_done")["result"], "not_bonded")
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [[pad]])
        self.assertEqual(c.all("paired"), [])
        self.assertEqual(c.all("forgotten"), [])

    def test_not_bonded_is_reported_even_if_removing_fails(self):
        self.mock(ADAPTER_PATH).AddMethod(ADAPTER, "RemoveDevice", "o", "", pair_error("org.bluez.Error.Failed"))
        self.start_manager()
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        self.add_device("E4:17:D8:00:00:01", pair=PAIR_NOT_BONDED)
        self.assertEqual(c.wait("failed")["reason"], "not_bonded")
        self.assertEqual(c.wait("session_done")["result"], "not_bonded")

    def test_connect_is_retried(self):
        self.start_manager()
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        pad = self.add_device("E4:17:D8:00:00:01", connect=connect_flaky(2))
        c.wait("connected", address="E4:17:D8:00:00:01")
        self.assertEqual(c.wait("session_done")["result"], "paired")
        self.assertEqual(len(self.calls(pad, "Connect")), 3)

    def test_connect_gives_up(self):
        self.start_manager("--connect-attempts", "3")
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        pad = self.add_device("E4:17:D8:00:00:01", connect=connect_flaky(99))
        c.wait("paired")
        failed = c.wait("failed")
        self.assertEqual((failed["reason"], failed["error"]), ("connect_failed", "org.bluez.Error.Failed"))
        self.assertEqual(c.wait("session_done")["result"], "connect_failed")
        self.assertEqual(len(self.calls(pad, "Connect")), 3)
        self.assertTrue(self.prop(pad, DEVICE, "Trusted"))  # it may still connect by itself

    def test_timeout_and_cancel_stop_discovery(self):
        self.start_manager()
        c = self.client
        c.cmd("pair_start", timeout=0.5)
        self.assertEqual(c.wait("failed")["reason"], "timeout")
        self.assertEqual(c.wait("session_done")["result"], "timeout")
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Discovering"))

        c.cmd("pair_start")
        c.wait("discovering", on=True)
        self.assertTrue(c.cmd("pair_cancel")["ok"])
        self.assertEqual(c.wait("failed")["reason"], "canceled")
        self.assertEqual(c.wait("session_done")["result"], "canceled")
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Discovering"))
        self.assertEqual(len(self.calls(ADAPTER_PATH, "StopDiscovery")), 2)
        self.assertFalse(c.cmd("pair_cancel")["ok"])

    def test_cancel_while_discovery_starts_still_stops_it(self):
        # The user backs out of pairing at once. BlueZ starts discovery
        # anyway, and it would run as long as the manager does.
        self.mock(ADAPTER_PATH).AddMethod(ADAPTER, "StartDiscovery", "", "", SLOW_START_DISCOVERY)
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("pair_start")["ok"])
        time.sleep(0.3)  # the filter is set; StartDiscovery hasn't answered yet
        self.assertTrue(c.cmd("pair_cancel")["ok"])
        self.assertEqual(c.wait("session_done")["result"], "canceled")
        wait_until(lambda: not self.prop(ADAPTER_PATH, ADAPTER, "Discovering"), what="discovery stopped")
        self.assertEqual(len(self.calls(ADAPTER_PATH, "StopDiscovery")), 1)

    def test_cancel_before_the_session_runs(self):
        # Both commands in one read, so the cancel lands before the session's
        # task has taken its first step.
        self.start_manager()
        c = self.client
        c.sock.sendall(b'{"cmd": "pair_start"}\n{"cmd": "pair_cancel"}\n')
        self.assertTrue(c.replies.get(timeout=5)["ok"])
        self.assertTrue(c.replies.get(timeout=5)["ok"])
        self.assertEqual(c.wait("session_done")["result"], "canceled")
        self.assertEqual(self.calls(ADAPTER_PATH, "StartDiscovery"), [])
        self.assertTrue(c.cmd("pair_start")["ok"])
        c.wait("discovering", on=True)

    def test_cancel_during_cleanup_still_ends_the_session(self):
        self.mock(ADAPTER_PATH).AddMethod(ADAPTER, "StopDiscovery", "", "", SLOW_STOP_DISCOVERY)
        self.start_manager()
        c = self.client
        c.cmd("pair_start", timeout=0.3)
        self.assertEqual(c.wait("failed")["reason"], "timeout")
        # The session is stopping discovery now, and the user backs out.
        self.assertTrue(c.cmd("pair_cancel")["ok"])
        self.assertEqual(c.wait("session_done")["result"], "timeout")
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Discovering"))
        self.assertTrue(c.cmd("pair_start")["ok"])

    def test_rssi_min_must_be_a_number(self):
        self.start_manager()
        self.assertFalse(self.client.cmd("pair_start", rssi_min="-70")["ok"])
        self.assertIsNone(self.client.cmd("status")["session"])

    def test_one_session_at_a_time(self):
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("pair_start")["ok"])
        r = c.cmd("scan")
        self.assertFalse(r["ok"])
        self.assertEqual(r["session"]["mode"], "pair")

    def test_scan_reports_everything_and_pairs_nothing(self):
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("scan", seconds=1.5, transport="auto")["ok"])
        c.wait("discovering", on=True, transport="auto")
        self.add_device("5C:F9:38:00:00:01", "Neighbour's phone", rssi=-71, icon="phone", cls=0x5a020c,
                        pair=None)
        pad = self.add_device("E4:17:D8:00:00:02", rssi=-58)
        self.mock(pad).UpdateProperties(DEVICE, {"RSSI": dbus.Int16(-49)})
        done = c.wait("session_done")
        self.assertEqual(done["result"], "scanned")
        self.assertEqual([(f["address"], f["rssi_max"], f["verdict"]) for f in done["found"]],
                         [("E4:17:D8:00:00:02", -49, "candidate"), ("5C:F9:38:00:00:01", -71, "not_gamepad")])
        self.assertEqual(self.calls(pad, "Pair"), [])
        # Every reading is in the event log for the RSSI-by-room question.
        readings = [r["rssi"] for r in self.logged("rssi", address="E4:17:D8:00:00:02")]
        self.assertEqual(readings[-2:], [-58, -49])

    # ── the audio picker ──
    def test_audio_scan_reclassifies_devices_without_pairing(self):
        self.start_manager()
        c = self.client
        scan = c.cmd("audio_scan_start")["session"]
        self.assertEqual((scan["mode"], scan["multi"]), ("audio_scan", True))
        c.wait("discovering", on=True, transport="bredr")
        self.assertEqual(self.calls(ADAPTER_PATH, "SetDiscoveryFilter"), [[{"Transport": "bredr"}]])

        # No icon yet. The SDP record and a useful name arrive after RSSI.
        buds = self.add_device(EARBUDS, "Unknown", icon="", cls=0)
        c.wait("found", address=EARBUDS, verdict="not_audio", kind="other")
        self.mock(buds).UpdateProperties(DEVICE, {"UUIDs": dbus.Array([A2DP_SINK.upper()], signature="s")})
        c.wait("found", address=EARBUDS, verdict="audio_candidate", kind="audio")
        self.mock(buds).UpdateProperties(DEVICE, {"Alias": "Earbuds"})
        c.wait("found", address=EARBUDS, name="Earbuds", verdict="audio_candidate")
        speaker = self.add_device(SPEAKER, "Speaker", icon="", cls=0x240414, rssi=-86)
        c.wait("found", address=SPEAKER, kind="audio", verdict="weak_signal")
        self.mock(speaker).UpdateProperties(DEVICE, {"RSSI": dbus.Int16(-85)})
        c.wait("found", address=SPEAKER, verdict="audio_candidate")
        pad = self.add_device(self.PAD)
        c.wait("found", address=self.PAD, kind="gamepad", verdict="not_audio")
        for address, icon, cls in (("5C:F9:38:00:00:01", "phone", 0x5a020c),
                                   ("DC:2C:26:00:00:02", "input-keyboard", KEYBOARD_CLASS)):
            self.add_device(address, icon=icon, cls=cls)
            c.wait("found", address=address, kind="other", verdict="not_audio")
        self.assertTrue(c.cmd("audio_scan_stop")["ok"])
        c.wait("session_done", session=scan["id"])
        self.assertFalse(self.discovering())
        self.assertEqual(c.all("pairing"), [])
        for path in (buds, speaker, pad):
            self.assertEqual(self.calls(path, "Pair"), [])
            self.assertEqual(self.calls(path, "Connect"), [])

    def test_audio_scan_bursts_and_stops_on_cancel_or_client_loss(self):
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("audio_scan_start", transport="auto", burst_on=0.25, burst_off=0.2)["ok"])
        c.wait("discovering", on=True, transport="auto")
        c.wait("discovering", on=False, timeout=2)
        c.wait("discovering", on=True, timeout=2)
        self.assertTrue(c.cmd("pair_cancel")["ok"])
        c.wait("session_done")
        self.assertFalse(self.discovering())
        screen = Client(self.mgr.sock)
        try:
            sid = screen.cmd("audio_scan_start")["session"]["id"]
            c.wait("discovering", on=True, session=sid)
        finally:
            screen.close()
        c.wait("session_done", result="client_gone", session=sid)
        self.assertFalse(self.discovering())

    def test_audio_scan_cannot_join_or_cancel_controller_pairing(self):
        buds = self.add_audio(rssi=None)
        sid = self.start_multi()
        c = self.client
        self.assertFalse(c.cmd("audio_scan_start")["ok"])
        self.assertFalse(c.cmd("audio_scan_stop")["ok"])
        self.mock(buds).UpdateProperties(DEVICE, {"RSSI": dbus.Int16(-55)})
        c.wait("found", session=sid, address=EARBUDS, verdict="not_gamepad", kind="audio")
        self.assertTrue(c.cmd("pair_cancel")["ok"])
        c.wait("session_done", session=sid)
        self.assertEqual(c.all("pairing"), [])

    def test_audio_scan_stops_before_controller_pairing(self):
        self.start_manager()
        c = self.client
        sid = c.cmd("audio_scan_start")["session"]["id"]
        c.wait("discovering", session=sid, on=True)
        pads = c.cmd("pair_start", multi=True)["session"]
        c.wait("discovering", session=sid, on=False)
        c.wait("session_done", session=sid)
        c.wait("discovering", session=pads["id"], on=True)
        self.assertEqual(pads["mode"], "pair")
        self.assertEqual(self.discovery_calls(), ["StartDiscovery", "StopDiscovery", "StartDiscovery"])

    def test_audio_pair_only_the_selected_device_after_discovery_stops(self):
        self.start_manager()
        c = self.client
        sid = c.cmd("audio_scan_start")["session"]["id"]
        c.wait("discovering", on=True)
        other = self.add_audio(SPEAKER)
        c.wait("found", address=SPEAKER, verdict="audio_candidate")
        buds = self.add_audio()
        self.mock(buds).AddMethod(DEVICE, "Pair", "", "", pair_asking_agent(self.bus_name, buds))
        c.wait("found", address=EARBUDS, verdict="audio_candidate")
        self.assertTrue(c.cmd("pair_device", address=EARBUDS.lower())["ok"])
        c.wait("session_done", session=sid)
        c.wait("pairing", address=EARBUDS)
        c.wait("paired", address=EARBUDS, bonded=True)
        c.wait("connected", address=EARBUDS, kind="audio")
        self.assertEqual(self.attr(buds, "agent_said"), "ok")
        self.assertEqual(c.all("prompt"), [])
        self.assertEqual(self.attr(buds, "discovering_at_pair"), "False")
        self.assertTrue(self.prop(buds, DEVICE, "Trusted"))
        self.assertEqual(self.calls(buds, "Connect"), [[]])
        self.assertEqual(self.calls(other, "Pair"), [])
        self.assertEqual(self.calls(other, "Connect"), [])
        self.assertFalse(self.discovering())
        listed = c.cmd("list")
        self.assertEqual(listed["pads"], [])
        self.assertEqual([(d["kind"], d["address"], d["connected"]) for d in listed["audio"]],
                         [("audio", EARBUDS, True)])

    def test_audio_pair_requires_a_bond_and_excludes_other_operations(self):
        buds = self.add_audio(pair="time.sleep(0.3)\n" + PAIR_NOT_BONDED)
        other = self.add_audio(SPEAKER, saved=True)
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("pair_device", address=EARBUDS)["ok"])
        c.wait("pairing", address=EARBUDS)
        for cmd in ("connect", "pair_device"):
            self.assertEqual(c.cmd(cmd, address=SPEAKER)["error"], "busy")
        c.wait("failed", reason="not_bonded", address=EARBUDS)
        self.assertEqual(c.all("connected"), [])
        self.assertEqual(c.all("paired"), [])
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [[buds]])
        self.assertEqual(self.calls(other, "Connect"), [])

    def test_audio_pair_does_not_auto_confirm_a_different_device(self):
        other = self.add_audio(SPEAKER)
        buds = self.add_audio()
        self.start_manager("--prompt-timeout", "0.25")
        self.mock(buds).AddMethod(DEVICE, "Pair", "", "", pair_asking_agent(self.bus_name, other))
        self.assertTrue(self.client.cmd("pair_device", address=EARBUDS)["ok"])
        self.client.wait("connected", address=EARBUDS)
        self.assertEqual(self.attr(buds, "agent_said"), "org.bluez.Error.Rejected")
        self.assertFalse(self.prop(other, DEVICE, "Trusted"))

    def test_audio_pair_retries_a_stale_bond_once(self):
        # Remove the bond but keep the object on the bus for the retry.
        buds = self.add_audio(saved=True)
        self.mock(ADAPTER_PATH).AddMethod(ADAPTER, "RemoveDevice", "o", "", """
objects[args[0]].UpdateProperties("org.bluez.Device1", {
    "Paired": dbus.Boolean(False), "Bonded": dbus.Boolean(False), "Trusted": dbus.Boolean(False)})
""")
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("pair_device", address=EARBUDS)["ok"])
        c.wait("connected", address=EARBUDS, kind="audio")
        self.assertEqual(self.calls(buds, "Pair"), [[], []])
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [[buds]])
        self.assertTrue(self.prop(buds, DEVICE, "Trusted"))

    def test_audio_forget_during_pair_cannot_start_a_late_connect(self):
        buds = self.add_audio(pair=SLOW_PAIR)
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("pair_device", address=EARBUDS)["ok"])
        c.wait("pairing", address=EARBUDS)
        self.assertTrue(c.cmd("forget", address=EARBUDS)["ok"])
        c.wait("forgotten", address=EARBUDS, kind="audio")
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [[buds]])
        self.assertEqual(c.cmd("list")["audio"], [])
        self.assertEqual(c.all("paired") + c.all("connected"), [])

    def test_audio_pair_does_not_announce_a_link_without_a_profile(self):
        # Connected=True from Pair alone does not mean A2DP came up.
        buds = self.add_audio(pair=PAIR_CONNECTS_FIRST, connect=pair_error("org.bluez.Error.NotAvailable"))
        self.mock(buds).AddMethod(DEVICE, "ConnectProfile", "s", "", pair_error("org.bluez.Error.Failed"))
        self.start_manager("--connect-attempts", "1")
        c = self.client
        self.assertTrue(c.cmd("pair_device", address=EARBUDS)["ok"])
        c.wait("paired", address=EARBUDS)
        failed = c.wait("failed", address=EARBUDS)
        self.assertEqual(failed["reason"], "connect_failed")
        self.assertTrue(failed["error"] and failed["detail"])
        c.wait("session_done", session=failed["session"])
        self.assertEqual(c.all("connected"), [])
        self.assertFalse(c.cmd("list")["audio"][0]["connected"])

    def test_audio_connect_falls_back_to_remote_sink_profile(self):
        buds = self.add_audio(saved=True, connect=pair_error("org.bluez.Error.NotAvailable"))
        self.mock(buds).AddMethod(DEVICE, "ConnectProfile", "s", "", connect_flaky(0))
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("connect", address=EARBUDS)["ok"])
        c.wait("connected", kind="audio", address=EARBUDS)
        self.assertEqual(self.calls(buds, "ConnectProfile"), [[A2DP_SINK]])
        self.assertEqual(self.calls(buds, "Pair"), [])
        self.assertTrue(c.cmd("disconnect", address=EARBUDS)["ok"])
        c.wait("disconnected", kind="audio", address=EARBUDS)
        self.assertEqual(self.calls(buds, "Disconnect"), [[]])
        self.assertFalse(c.cmd("list")["audio"][0]["connected"])
        self.assertTrue(c.cmd("forget", address=EARBUDS)["ok"])
        c.wait("forgotten", kind="audio", address=EARBUDS, reason="forget")
        self.assertEqual(c.cmd("list")["audio"], [])

    def test_audio_switch_keeps_old_output_until_new_one_is_connected(self):
        pad = self.add_paired_pad(self.PAD, connected=True)
        buds = self.add_audio(saved=True, Connected=dbus.Boolean(True))
        speaker = self.add_audio(SPEAKER, connect=connect_flaky(1))
        self.start_manager("--connect-attempts", "1")
        c = self.client
        self.assertTrue(c.cmd("pair_device", address=SPEAKER)["ok"])
        c.wait("failed", address=SPEAKER, reason="connect_failed")
        c.wait("session_done")
        self.assertFalse(self.calls(buds, "Disconnect"))
        # A saved bond may need trusting after interrupted pairing.
        self.mock(speaker).UpdateProperties(DEVICE, {"Trusted": dbus.Boolean(False)})
        self.assertTrue(c.cmd("connect", address=SPEAKER)["ok"])
        c.wait("disconnected", address=EARBUDS)
        c.wait("connected", address=SPEAKER)
        self.assertTrue(self.prop(speaker, DEVICE, "Trusted"))
        self.assertEqual(self.calls(buds, "Disconnect"), [[]])
        self.assertFalse(self.calls(pad, "Disconnect"))
        self.assertEqual([a["address"] for a in c.cmd("list")["audio"] if a["connected"]], [SPEAKER])
        with open(os.path.join(self.tmp, "bt-audio.json")) as f:
            self.assertEqual(json.load(f), {"address": SPEAKER})

    def test_audio_cancel_aborts_pending_paging_even_before_connected(self):
        buds = self.add_audio(saved=True, connect="time.sleep(0.5)")
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("connect", address=EARBUDS)["ok"])
        wait_until(lambda: c.cmd("status")["session"]["state"] == "connecting")
        self.assertTrue(c.cmd("pair_cancel")["ok"])
        c.wait("session_done", result="canceled")
        self.assertEqual(self.calls(buds, "Disconnect"), [[]])
        self.assertFalse(c.all("connected"))

    def test_audio_commands_reject_unknown_unpaired_and_non_audio_targets(self):
        self.add_audio()
        self.add_paired_pad(self.PAD)
        self.start_manager()
        c = self.client
        for address in (SPEAKER, self.PAD):
            for cmd in ("connect", "disconnect", "pair_device"):
                self.assertFalse(c.cmd(cmd, address=address)["ok"], (cmd, address))
        self.assertFalse(c.cmd("connect", address=EARBUDS)["ok"])

    def test_audio_read_only_cannot_pair_connect_disconnect_or_forget(self):
        buds = self.add_audio(saved=True)
        self.add_audio(SPEAKER)
        self.start_manager("--read-only")
        for cmd in ("pair_device", "connect", "disconnect", "forget"):
            self.assertFalse(self.client.cmd(cmd, address=SPEAKER if cmd == "pair_device" else EARBUDS)["ok"])
        self.assertEqual(self.calls(buds, "Connect"), [])
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [])

    def test_audio_boot_reconnect_pages_only_last_device_once_without_discovery(self):
        buds = self.add_audio(saved=True, connect=connect_flaky(0))
        speaker = self.add_audio(SPEAKER, saved=True)
        pad = self.add_paired_pad(self.PAD)
        self.start_manager()
        self.assertTrue(self.client.cmd("connect", address=EARBUDS)["ok"])
        self.client.wait("connected", address=EARBUDS)
        self.client.close()
        self.assertEqual(self.mgr.stop(), 0)

        # On next boot the last device is out of range. The normal connect
        # retries must not run, nor should we try every saved device in turn.
        self.bluez.DisconnectDevice("hci0", EARBUDS)
        self.mock(buds).AddMethod(DEVICE, "Connect", "", "", connect_flaky(99))
        self.start_manager("--connect-attempts", "4")
        wait_until(lambda: len(self.calls(buds, "Connect")) >= 2, what="boot reconnect")
        time.sleep(0.5)  # past three --connect-delay intervals
        self.assertEqual(len(self.calls(buds, "Connect")), 2)
        self.assertEqual(self.calls(buds, "ConnectProfile"), [])
        self.assertEqual(self.calls(speaker, "Connect") + self.calls(pad, "Connect"), [])
        self.assertEqual(self.discovery_calls(), [])

    def test_audio_boot_late_device_profile_fallback_and_shutdown_disconnect(self):
        # bluetoothd may enumerate the adapter and bonds after our startup.
        state = os.path.join(self.tmp, "bt-audio.json")
        with open(state, "w") as f:
            json.dump({"address": EARBUDS}, f)
        self.start_manager()
        # Add the method before the saved device becomes eligible.
        buds = self.add_audio(connect=pair_error("org.bluez.Error.NotAvailable"))
        self.mock(buds).AddMethod(DEVICE, "ConnectProfile", "s", "", connect_flaky(0))
        self.mock(buds).UpdateProperties(DEVICE, {"Paired": dbus.Boolean(True), "Bonded": dbus.Boolean(True),
                                                "Trusted": dbus.Boolean(True)})
        self.client.wait("connected", kind="audio", address=EARBUDS)
        self.assertEqual(self.calls(buds, "Connect"), [[]])
        self.assertEqual(self.calls(buds, "ConnectProfile"), [[A2DP_SINK]])
        self.assertFalse(self.discovery_calls())
        self.bluez.DisconnectDevice("hci0", EARBUDS)
        self.client.wait("disconnected", kind="audio", address=EARBUDS)
        self.client.close()
        self.assertEqual(self.mgr.stop(), 0)
        self.assertTrue(os.path.exists(state))

    def test_audio_scan_reports_removed_temporary_candidates(self):
        self.start_manager()
        c = self.client
        sid = c.cmd("audio_scan_start")["session"]["id"]
        c.wait("discovering", on=True)
        buds = self.add_audio()
        c.wait("found", session=sid, address=EARBUDS, verdict="audio_candidate")
        dbus.Interface(self.dbus_con.get_object("org.bluez", ADAPTER_PATH), ADAPTER).RemoveDevice(buds)
        c.wait("found", session=sid, address=EARBUDS, verdict="removed")
        self.assertTrue(c.cmd("audio_scan_stop")["ok"])
        c.wait("session_done", session=sid)

    def test_audio_boot_lowercase_state_and_already_connected_profile(self):
        state = os.path.join(self.tmp, "bt-audio.json")
        with open(state, "w") as f:
            json.dump({"address": EARBUDS.lower()}, f)
        buds = self.add_audio(saved=True, connect=pair_error("org.bluez.Error.NotAvailable"))
        self.mock(buds).AddMethod(DEVICE, "ConnectProfile", "s", "",
                                  pair_error("org.bluez.Error.AlreadyConnected"))
        self.start_manager()
        wait_until(lambda: len(self.calls(buds, "ConnectProfile")) == 1, what="profile fallback")
        time.sleep(0.2)
        self.assertTrue(os.path.exists(state), "AlreadyConnected on profile fallback must not clear bt-audio.json")
        self.assertEqual(self.logged("boot_audio_failed"), [])

    def test_audio_connect_already_connected_surfaces_bt_error_cleanly(self):
        buds = self.add_audio(saved=True, Connected=dbus.Boolean(True))
        speaker = self.add_audio(SPEAKER, saved=True, Connected=dbus.Boolean(True))
        self.mock(speaker).AddMethod(DEVICE, "Disconnect", "", "", pair_error("org.bluez.Error.Failed"))
        self.start_manager()
        reply = self.client.cmd("connect", address=EARBUDS)
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["error"], "org.bluez.Error.Failed")
        self.assertEqual(self.calls(buds, "Connect"), [])

    def test_audio_boot_attempt_yields_to_inquiry(self):
        with open(os.path.join(self.tmp, "bt-audio.json"), "w") as f:
            json.dump({"address": EARBUDS}, f)
        buds = self.add_audio(saved=True, connect="time.sleep(0.75)")
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("audio_scan_start")["ok"])
        c.wait("discovering", on=True)
        self.assertEqual(self.calls(buds, "Disconnect"), [[]])
        self.assertTrue(c.cmd("audio_scan_stop")["ok"])

    def test_audio_disconnect_and_forget_clear_boot_reconnect(self):
        buds = self.add_audio(saved=True, connect=connect_flaky(0))
        for action in ("disconnect", "forget"):
            self.start_manager()
            c = self.client
            self.assertTrue(c.cmd("connect", address=EARBUDS)["ok"])
            c.wait("connected", address=EARBUDS)
            self.assertTrue(c.cmd(action, address=EARBUDS)["ok"])
            c.close()
            self.assertEqual(self.mgr.stop(), 0)
            if action == "forget":
                # Even if another program restores the bond before reboot.
                buds = self.add_audio(saved=True, connect=connect_flaky(0))
            calls = self.calls(buds, "Connect")
            self.start_manager()
            time.sleep(0.3)
            self.assertEqual(self.calls(buds, "Connect"), calls, action)
            self.client.close()
            self.assertEqual(self.mgr.stop(), 0)

    def test_audio_connections_never_hold_discovery_or_trigger_pad_watchdogs(self):
        os.mkdir(os.path.join(self.tmp, "sys-input"))
        buds = self.add_audio(saved=True, Connected=dbus.Boolean(True))
        speaker = self.add_audio(SPEAKER, saved=True)
        self.add_paired_pad(self.PAD)
        self.add_paired_pad("DC:2C:26:00:00:02", icon="input-keyboard", cls=KEYBOARD_CLASS)
        self.start_manager("--link-timeout", "5", "--lsto-helper", self.fake_lsto(), "--input-wait", "0.2",
                           "--settle", "5")
        c = self.client
        self.bluez.ConnectDevice("hci0", SPEAKER)
        c.wait("connected", address=SPEAKER, kind="audio")
        listed = c.cmd("list")
        self.assertEqual([d["address"] for d in listed["pads"]], [self.PAD])
        self.assertEqual([d["address"] for d in listed["audio"]], [EARBUDS, SPEAKER])
        time.sleep(0.5)  # past the input deadline
        self.assertIsNone(c.cmd("status")["hold"])
        self.assertEqual(self.lsto_calls(), [])
        for path in (buds, speaker):
            self.assertEqual(self.calls(path, "Disconnect"), [])
        self.assertEqual(c.all("no_input") + c.all("silent_pad"), [])

    # ── the agent and prompts ──
    def test_authorize_service_prompt_accepted_trusts_the_pad(self):
        # A DualShock 4 plugged in by cable: BlueZ's sixaxis plugin asks the
        # agent about a temporary, untrusted device.
        self.start_manager()
        c = self.client
        ds4 = self.add_device("1C:A0:B8:00:00:01", "Wireless Controller", rssi=None, pair=None)
        key = self.call_agent("AuthorizeService", ds4, HID_UUID)
        p = c.wait("prompt", request="authorize_service")
        self.assertEqual((p["address"], p["name"], p["uuid"], p["timeout"]),
                         ("1C:A0:B8:00:00:01", "Wireless Controller", HID_UUID, 2.0))
        self.assertTrue(c.cmd("answer", id=p["id"], accept=True)["ok"])
        self.assertEqual(self.agent_reply(key), "ok")
        self.assertEqual(c.wait("prompt_closed", id=p["id"])["result"], "accepted")
        wait_until(lambda: self.prop(ds4, DEVICE, "Trusted"), what="Trusted")
        self.assertFalse(c.cmd("answer", id=p["id"], accept=True)["ok"])

    def test_cable_ds4_announced_after_the_request_is_still_trusted(self):
        # BlueZ can ask the agent about a DS4 it just created before its
        # InterfacesAdded reaches the manager.
        self.start_manager()
        c = self.client
        key = self.call_agent("AuthorizeService", "/org/bluez/hci0/dev_1C_A0_B8_00_00_01", HID_UUID)
        time.sleep(0.2)
        ds4 = self.add_device("1C:A0:B8:00:00:01", "Wireless Controller", rssi=None, pair=None)
        p = c.wait("prompt", request="authorize_service")
        self.assertEqual(p["name"], "Wireless Controller")
        c.cmd("answer", id=p["id"], accept=True)
        self.assertEqual(self.agent_reply(key), "ok")
        wait_until(lambda: self.prop(ds4, DEVICE, "Trusted"), what="Trusted")

    def test_prompt_survives_the_client_reconnecting(self):
        self.start_manager("--prompt-timeout", "10")
        ds4 = self.add_device("1C:A0:B8:00:00:01", "Wireless Controller", rssi=None, pair=None)
        key = self.call_agent("AuthorizeService", ds4, HID_UUID)
        first = self.client.wait("prompt")
        # The supervisor restarts while the prompt is up.
        self.client.close()
        self.client = Client(self.mgr.sock)
        p = self.client.wait("prompt", id=first["id"])
        self.assertEqual((p["address"], p["name"], p["uuid"]), ("1C:A0:B8:00:00:01", "Wireless Controller", HID_UUID))
        self.assertLessEqual(p["timeout"], 10)
        self.assertTrue(self.client.cmd("answer", id=p["id"], accept=True)["ok"])
        self.assertEqual(self.agent_reply(key), "ok")
        wait_until(lambda: self.prop(ds4, DEVICE, "Trusted"), what="Trusted")

    def test_prompt_rejected(self):
        self.start_manager()
        c = self.client
        ds4 = self.add_device("1C:A0:B8:00:00:01", "Wireless Controller", rssi=None, pair=None)
        key = self.call_agent("AuthorizeService", ds4, HID_UUID)
        p = c.wait("prompt")
        c.cmd("answer", id=p["id"], accept=False)
        self.assertEqual(self.agent_reply(key), "error org.bluez.Error.Rejected")
        self.assertEqual(c.wait("prompt_closed")["result"], "rejected")
        time.sleep(0.2)
        self.assertFalse(self.prop(ds4, DEVICE, "Trusted"))

    def test_unanswered_prompt_times_out_and_rejects(self):
        self.start_manager()
        c = self.client
        ds4 = self.add_device("1C:A0:B8:00:00:01", "Wireless Controller", rssi=None, pair=None)
        t0 = time.monotonic()
        key = self.call_agent("AuthorizeService", ds4, HID_UUID)
        c.wait("prompt")
        self.assertEqual(self.agent_reply(key), "error org.bluez.Error.Rejected")
        self.assertGreaterEqual(time.monotonic() - t0, 1.9)
        self.assertEqual(c.wait("prompt_closed")["result"], "timeout")
        self.assertFalse(self.prop(ds4, DEVICE, "Trusted"))

    def test_bluez_cancel_closes_the_prompt(self):
        self.start_manager("--prompt-timeout", "10")
        c = self.client
        ds4 = self.add_device("1C:A0:B8:00:00:01", "Wireless Controller", rssi=None, pair=None)
        key = self.call_agent("AuthorizeService", ds4, HID_UUID)
        c.wait("prompt")
        self.assertEqual(self.agent_reply(self.call_agent("Cancel")), "ok")
        self.assertEqual(c.wait("prompt_closed")["result"], "canceled")
        self.assertEqual(self.agent_reply(key), "error org.bluez.Error.Rejected")

    def test_repair_confirmation_is_a_prompt(self):
        # JustWorksRepairing=confirm: BlueZ asks RequestAuthorization when a
        # pad it holds a bond for pairs again on its own.
        path = self.add_paired_pad("E4:17:D8:00:00:01")
        self.start_manager()
        c = self.client
        key = self.call_agent("RequestAuthorization", path)
        p = c.wait("prompt", request="authorization", address="E4:17:D8:00:00:01")
        c.cmd("answer", id=p["id"], accept=True)
        self.assertEqual(self.agent_reply(key), "ok")

    def test_agent_accepts_for_the_pad_being_paired(self):
        status = self.start_manager()
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        path = "/org/bluez/hci0/dev_E4_17_D8_00_00_01"
        self.add_device("E4:17:D8:00:00:01", pair=pair_asking_agent(status["bus_name"], path))
        self.assertEqual(c.wait("session_done")["result"], "paired")
        self.assertEqual(self.attr(path, "agent_said"), "ok")
        self.assertEqual(c.all("prompt"), [])

    def test_agent_refuses_pins_and_strangers(self):
        self.start_manager()
        c = self.client
        pad = self.add_device("E4:17:D8:00:00:01", rssi=None)
        # No PIN outside our own pairing.
        self.assertEqual(self.agent_reply(self.call_agent("RequestPinCode", pad)), "error org.bluez.Error.Rejected")
        self.assertEqual(self.agent_reply(self.call_agent("RequestPasskey", pad)), "error org.bluez.Error.Rejected")
        # Only bluetoothd may use the agent.
        with self.assertRaises(dbus.exceptions.DBusException) as e:
            self.dbus_con.call_blocking(self.bus_name, AGENT_PATH, "org.bluez.Agent1", "AuthorizeService",
                                        "os", [dbus.ObjectPath(pad), HID_UUID])
        self.assertEqual(e.exception.get_dbus_name(), "org.bluez.Error.Rejected")
        # With nobody connected to ask, reject at once rather than time out.
        c.close()
        self.client = None
        time.sleep(0.2)
        t0 = time.monotonic()
        self.assertEqual(self.agent_reply(self.call_agent("AuthorizeService", pad, HID_UUID)),
                         "error org.bluez.Error.Rejected")
        self.assertLess(time.monotonic() - t0, 1.5)

    # ── paired pads ──
    def test_list_and_battery(self):
        path = self.add_paired_pad("E4:17:D8:00:00:01", connected=True)
        self.mock(path).AddProperties("org.bluez.Battery1", {"Percentage": dbus.Byte(80)})
        self.add_device("5C:F9:38:00:00:01", "Neighbour's phone", icon="phone", pair=None)
        self.start_manager()
        self.assertEqual(self.client.cmd("list")["pads"], [{
            "address": "E4:17:D8:00:00:01", "name": "Pro Controller", "icon": "input-gaming", "kind": "gamepad",
            "connected": True, "paired": True, "bonded": True, "trusted": True, "battery": 80}])
        # Connected at startup isn't news.
        self.assertEqual(self.client.all("connected"), [])

    def test_connect_and_disconnect_events(self):
        self.add_paired_pad("E4:17:D8:00:00:01")
        self.start_manager()
        c = self.client
        self.bluez.ConnectDevice("hci0", "E4:17:D8:00:00:01")
        c.wait("connected", address="E4:17:D8:00:00:01", name="Pro Controller")
        self.bluez.DisconnectDevice("hci0", "E4:17:D8:00:00:01")
        c.wait("disconnected", address="E4:17:D8:00:00:01")

    def test_forget(self):
        path = self.add_paired_pad("E4:17:D8:00:00:01", connected=True)
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("forget", address="e4:17:d8:00:00:01")["ok"])
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [[path]])
        c.wait("disconnected", address="E4:17:D8:00:00:01")
        c.wait("forgotten", address="E4:17:D8:00:00:01", reason="forget")
        self.assertEqual(c.cmd("list")["pads"], [])
        self.assertEqual(len(c.all("forgotten")), 1)
        self.assertFalse(c.cmd("forget", address="E4:17:D8:00:00:01")["ok"])

    def test_forget_a_pad_slow_to_disconnect_is_forgotten_once(self):
        self.add_paired_pad("E4:17:D8:00:00:01", connected=True)
        self.mock(ADAPTER_PATH).AddMethod(ADAPTER, "RemoveDevice", "o", "", SLOW_REMOVE_DEVICE)
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("forget", address="E4:17:D8:00:00:01")["ok"])
        c.wait("forgotten", address="E4:17:D8:00:00:01", reason="forget")
        time.sleep(0.3)
        self.assertEqual([e["reason"] for e in c.all("forgotten")], ["forget"])

    def test_pad_dropping_its_own_bond_is_forgotten(self):
        # A virtual cable unplug from the pad makes BlueZ drop the bond.
        path = self.add_paired_pad("E4:17:D8:00:00:01")
        self.start_manager()
        c = self.client
        self.mock(path).UpdateProperties(DEVICE, {"Paired": dbus.Boolean(False), "Bonded": dbus.Boolean(False)})
        c.wait("forgotten", address="E4:17:D8:00:00:01", reason="unpaired")

    def test_removed_by_someone_else_is_forgotten(self):
        path = self.add_paired_pad("E4:17:D8:00:00:01")
        self.start_manager()
        c = self.client
        dbus.Interface(self.dbus_con.get_object("org.bluez", ADAPTER_PATH), ADAPTER).RemoveDevice(path)
        c.wait("forgotten", address="E4:17:D8:00:00:01", reason="removed")

    # ── bluetoothd restarts ──
    def test_bluetoothd_restart(self):
        self.add_paired_pad("E4:17:D8:00:00:01", connected=True)
        self.start_manager()
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        self.stop_bluez()
        c.wait("bluez", up=False)
        c.wait("disconnected", address="E4:17:D8:00:00:01")
        self.assertEqual(c.wait("session_done")["result"], "bluez_gone")
        self.assertFalse(c.cmd("pair_start")["ok"])

        self.start_bluez()
        c.wait("bluez", up=True)
        wait_until(lambda: c.cmd("status")["agent"]["default"], what="agent re-registered")
        self.assertEqual(self.calls("/org/bluez", "RegisterAgent"), [[AGENT_PATH, "NoInputNoOutput"]])
        wait_until(lambda: self.prop(ADAPTER_PATH, ADAPTER, "Pairable"), what="Pairable again")
        self.assertTrue(c.cmd("pair_start")["ok"])
        c.wait("discovering", on=True)

    def test_sigterm_unregisters_the_agent(self):
        self.start_manager()
        self.client.cmd("pair_start")
        self.client.wait("discovering", on=True)
        self.assertEqual(self.mgr.stop(), 0)
        self.assertEqual(self.calls("/org/bluez", "UnregisterAgent"), [[AGENT_PATH]])
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Discovering"))

    def test_no_new_session_while_stopping(self):
        # Stopping ends the pairing screen's session, and the launcher asks
        # again at once, on the same connection: on the Pi that started a
        # session in the dying process, whose cleanup then failed on the
        # closed bus. Refused now, and the next couchmix-bt gets the ask.
        self.mock(ADAPTER_PATH).AddMethod(ADAPTER, "StopDiscovery", "", "", SLOW_STOP_DISCOVERY)
        self.start_manager()
        c = self.client
        sid = c.cmd("pair_start", multi=True)["session"]["id"]
        c.wait("discovering", on=True)
        self.mgr.proc.terminate()
        time.sleep(0.3)  # the session's cleanup is under way (StopDiscovery takes 1 s)
        r = c.cmd("pair_start", multi=True)
        self.assertEqual((r["ok"], r["error"]), (False, "couchmix-bt is stopping"))
        self.assertEqual(c.wait("session_done")["session"], sid)
        self.assertEqual(self.mgr.stop(), 0)
        self.assertEqual(len(c.all("session_done")), 1)
        with open(self.mgr.log_path) as f:
            self.assertNotIn("Traceback", f.read())

    # ── the pairing screen: a multi session ──
    PAD_A = "E4:17:D8:00:00:0A"
    PAD_B = "E4:17:D8:00:00:0B"

    def discovering(self):
        return bool(self.prop(ADAPTER_PATH, ADAPTER, "Discovering"))

    def discovery_calls(self):
        return [m for _, m, _ in self.mock(ADAPTER_PATH).GetCalls() if m in ("StartDiscovery", "StopDiscovery")]

    def session(self):
        return self.client.cmd("status")["session"]

    def start_multi(self, *extra, **kw):
        """The manager, and a multi session discovering, as the launcher
        opens the pairing screen."""
        self.start_manager(*extra)
        r = self.client.cmd("pair_start", multi=True, **kw)
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["session"]["multi"])
        self.client.wait("discovering", on=True)
        return r["session"]["id"]

    def advertise(self, pads, until, timeout=10.0, what="condition"):
        """Pads in pairing mode answer every inquiry: while discovery runs,
        report each one's RSSI ({path: rssi}) every 0.2 s, until until()."""
        deadline = time.monotonic() + timeout
        while True:
            v = until()
            if v:
                return v
            if time.monotonic() > deadline:
                raise AssertionError(f"timed out waiting for {what}")
            if self.discovering():
                for path, rssi in pads.items():
                    self.mock(path).UpdateProperties(DEVICE, {"RSSI": dbus.Int16(rssi)})
            time.sleep(0.2)

    def test_multi_pairs_two_pads_one_after_the_other(self):
        sid = self.start_multi()
        c = self.client
        a = self.add_device(self.PAD_A, rssi=None)
        b = self.add_device(self.PAD_B, rssi=None)
        self.advertise({a: -60, b: -70}, lambda: c.all("connected", address=self.PAD_A)
                       and c.all("connected", address=self.PAD_B), what="both connected")
        for address, path in ((self.PAD_A, a), (self.PAD_B, b)):
            self.assertTrue(c.all("paired", session=sid, address=address)[0]["bonded"])
            self.assertEqual(self.attr(path, "discovering_at_pair"), "False")
            self.assertTrue(self.prop(path, DEVICE, "Trusted"))
            self.assertEqual(len(self.calls(path, "Connect")), 1)
        # Still open for more: discovering again, no session_done.
        wait_until(self.discovering, what="discovery back on")
        s = self.session()
        self.assertEqual((s["id"], s["state"], s["paired"], s["remaining"]),
                         (sid, "discovering", [self.PAD_A, self.PAD_B], None))
        self.assertEqual(c.all("session_done") + c.all("failed"), [])
        # One pad at a time: B's pairing began after A was connected.
        kinds = [(e["event"], e.get("address")) for e in c.events
                 if e["event"] in ("pairing", "paired", "connected")]
        self.assertEqual(kinds, [("pairing", self.PAD_A), ("paired", self.PAD_A), ("connected", self.PAD_A),
                                 ("pairing", self.PAD_B), ("paired", self.PAD_B), ("connected", self.PAD_B)])
        self.assertTrue(c.cmd("pair_cancel")["ok"])
        done = c.wait("session_done", session=sid)
        self.assertEqual((done["result"], done["multi"], done["paired"]), ("canceled", True, [self.PAD_A, self.PAD_B]))
        self.assertEqual(c.all("failed"), [], "closing the screen isn't a failure")
        self.assertFalse(self.discovering())
        self.assertEqual(len(c.all("session_done")), 1)
        self.assertEqual([(p["address"], p["connected"]) for p in c.cmd("list")["pads"]],
                         [(self.PAD_A, True), (self.PAD_B, True)])

    def test_multi_runs_until_canceled(self):
        # No timeout: not the single session's --pair-window, nor one sent.
        self.start_multi("--pair-window", "0.5", timeout=0.5)
        c = self.client
        time.sleep(2.0)
        self.assertEqual(c.all("session_done") + c.all("failed"), [])
        self.assertEqual(self.session()["state"], "discovering")
        self.assertTrue(self.discovering())
        self.assertEqual(self.discovery_calls(), ["StartDiscovery"])
        self.assertTrue(c.cmd("pair_cancel")["ok"])
        self.assertEqual(c.wait("session_done")["result"], "canceled")
        self.assertFalse(self.discovering())
        self.assertEqual(self.discovery_calls(), ["StartDiscovery", "StopDiscovery"])
        self.assertIsNone(self.session())
        self.assertFalse(c.cmd("pair_cancel")["ok"])

    def test_multi_cancel_mid_pair(self):
        sid = self.start_multi()
        c = self.client
        self.add_device(self.PAD_A, rssi=-60, pair=SLOW_PAIR)
        c.wait("pairing", address=self.PAD_A)
        self.assertTrue(c.cmd("pair_cancel")["ok"])
        failed = c.wait("failed", session=sid)
        self.assertEqual((failed["reason"], failed["address"]), ("canceled", self.PAD_A))
        done = c.wait("session_done", session=sid)
        self.assertEqual((done["result"], done["paired"]), ("canceled", []))
        self.assertFalse(self.discovering())

    def test_multi_one_pad_failing_doesnt_end_it(self):
        # A fails every time: tried three times, each after it's heard again
        # past --retry-after, while B pairs in between.
        sid = self.start_multi("--retry-after", "0.5")
        c = self.client
        a = self.add_device(self.PAD_A, rssi=None, pair=pair_error("org.bluez.Error.AuthenticationFailed"))
        b = self.add_device(self.PAD_B, rssi=None)
        self.advertise({a: -60}, lambda: c.all("failed", address=self.PAD_A), what="A failing")
        failed = c.all("failed", address=self.PAD_A)[0]
        self.assertEqual((failed["session"], failed["reason"], failed["error"]),
                         (sid, "pair_failed", "org.bluez.Error.AuthenticationFailed"))
        self.advertise({a: -60, b: -65}, lambda: c.all("connected", address=self.PAD_B), what="B connected")
        self.advertise({a: -60, b: -65}, lambda: len(c.all("failed", address=self.PAD_A)) >= 3,
                       what="A tried three times")
        t = time.monotonic()
        self.advertise({a: -60}, lambda: time.monotonic() - t > 2.0, what="a while")
        self.assertEqual(len(self.calls(a, "Pair")), 3, "given up on after three tries")
        self.assertEqual(len(self.calls(b, "Pair")), 1)
        self.assertEqual(c.all("session_done"), [])
        self.assertEqual(self.session()["paired"], [self.PAD_B])
        self.assertFalse(self.prop(a, DEVICE, "Trusted"))

    def test_multi_signal_cutoff_is_85(self):
        sid = self.start_multi()
        c = self.client
        weak = self.add_device("E4:17:D8:00:00:01", "Across the street", rssi=-86)
        c.wait("found", address="E4:17:D8:00:00:01", verdict="weak_signal")
        ok = self.add_device(self.PAD_A, "Across the room", rssi=-85)
        c.wait("found", address=self.PAD_A, verdict="candidate")
        c.wait("connected", address=self.PAD_A)
        self.assertEqual(self.calls(weak, "Pair"), [])
        self.assertEqual(len(self.calls(ok, "Pair")), 1)
        self.assertEqual(self.session()["rssi_min"], -85)
        c.cmd("pair_cancel")
        self.assertEqual(c.wait("session_done", session=sid)["paired"], [self.PAD_A])

    def test_multi_already_paired_pads_reconnect_without_pairing(self):
        asleep = self.add_paired_pad(self.PAD_A)
        self.start_multi()
        c = self.client
        # It wakes and reconnects with its bond.
        self.bluez.ConnectDevice("hci0", self.PAD_A)
        c.wait("connected", address=self.PAD_A)
        # Heard by inquiry just as it reconnects: it's the bond's, not a new
        # pairing, and its pairing isn't stale.
        other = self.add_device(self.PAD_B, rssi=None, Paired=dbus.Boolean(True),
                                Bonded=dbus.Boolean(True), Trusted=dbus.Boolean(True))
        self.mock(other).UpdateProperties(DEVICE, {"RSSI": dbus.Int16(-60)})
        time.sleep(0.15)
        self.bluez.ConnectDevice("hci0", self.PAD_B)
        c.wait("connected", address=self.PAD_B)
        self.wait_logged("reconnected", address=self.PAD_B)
        time.sleep(0.3)
        self.assertEqual(self.calls(asleep, "Pair") + self.calls(other, "Pair"), [])
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [], "no bond dropped")
        self.assertEqual(c.all("forgotten") + c.all("failed") + c.all("paired"), [])
        self.assertEqual(self.session()["state"], "discovering")

    # ── a pad whose own key is gone ──
    def hear(self, address, until, timeout=15.0, what="condition"):
        """A pad in pairing mode answers every inquiry: while discovery
        runs, report its RSSI, whichever object BlueZ has for it now (its
        old one is removed, a new one added), until until()."""
        path = ADAPTER_PATH + "/dev_" + address.replace(":", "_")
        deadline = time.monotonic() + timeout
        while True:
            v = until()
            if v:
                return v
            if time.monotonic() > deadline:
                raise AssertionError(f"timed out waiting for {what}")
            if self.discovering():
                try:
                    self.mock(path).UpdateProperties(DEVICE, {"RSSI": dbus.Int16(-60)})
                except dbus.exceptions.DBusException:
                    pass  # removed, not added again yet
            time.sleep(0.2)

    def found_afresh(self, address, **kw):
        """Once BlueZ has dropped the pad with its pairing, inquiry finds it
        as a new device."""
        wait_until(lambda: address not in [p["address"] for p in self.client.cmd("list")["pads"]]
                   and not self.calls(ADAPTER_PATH, "RemoveDevice") == [], what="the old one gone")
        time.sleep(0.2)
        return self.add_device(address, rssi=None, **kw)

    def test_multi_a_pad_whose_key_is_gone_is_paired_fresh(self):
        """The hands-on case: the 8BitDo put in pairing mode
        dropped its own key. The Pi still has its pairing; heard by inquiry
        and not reconnecting, the pairing is removed first and the pad
        paired fresh, never tried as it was."""
        stale = self.add_paired_pad(self.PAD_A, connect=CONNECT_FLAPS)
        sid = self.start_multi()
        c = self.client
        self.hear(self.PAD_A, lambda: c.all("forgotten", address=self.PAD_A), what="its pairing removed")
        self.assertEqual(c.all("forgotten", address=self.PAD_A)[0]["reason"], "repair")
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [[stale]])
        self.assertEqual(self.wait_logged("stale_pairing", address=self.PAD_A)["fresh"], 1)
        self.found_afresh(self.PAD_A)
        self.hear(self.PAD_A, lambda: c.all("connected", address=self.PAD_A), what="paired fresh")
        self.assertEqual(c.all("failed"), [])
        kinds = [(e["event"], e.get("reason")) for e in c.events
                 if e["event"] in ("pairing", "paired", "connected", "forgotten") and e.get("address") == self.PAD_A]
        self.assertEqual(kinds, [("pairing", None), ("forgotten", "repair"), ("pairing", None), ("paired", None),
                                 ("connected", None)])
        self.assertEqual(self.session()["paired"], [self.PAD_A])
        c.cmd("pair_cancel")
        c.wait("session_done", session=sid)

    def test_multi_a_pairing_that_wont_connect_isnt_locked_out(self):
        """After a fresh Pair whose Connect fails, the Pi holds a pairing the
        pad never kept. Heard again, it's dropped and the pad's tries start
        over: the hands-on's two AlreadyExists and the three-tries limit
        don't come. Three such failures, and the fourth pairing works."""
        sid = self.start_multi("--retry-after", "0.3", "--connect-attempts", "2")
        c = self.client
        self.add_device(self.PAD_A, rssi=None, connect=CONNECT_FLAPS)
        for n in range(1, 4):
            self.hear(self.PAD_A, lambda: len(c.all("failed", address=self.PAD_A)) >= n, what=f"failure {n}")
            self.assertEqual(c.all("failed", address=self.PAD_A)[-1]["reason"], "connect_failed")
            self.hear(self.PAD_A, lambda: len(c.all("forgotten", address=self.PAD_A)) >= n, what=f"drop {n}")
            self.found_afresh(self.PAD_A, connect=CONNECT_FLAPS if n < 3 else None)
        self.hear(self.PAD_A, lambda: c.all("connected", address=self.PAD_A), what="connected at last")
        self.assertEqual([f["reason"] for f in c.all("failed")], ["connect_failed"] * 3)
        self.assertEqual(self.session()["paired"], [self.PAD_A])
        c.cmd("pair_cancel")
        c.wait("session_done", session=sid)

    def test_multi_a_stale_pairing_that_keeps_coming_back_fails_in_the_end(self):
        """A removal that doesn't take: the pad's pairing is back each time.
        Dropped three times, then it's a failure, not a loop."""
        self.mock(ADAPTER_PATH).AddMethod(ADAPTER, "RemoveDevice", "o", "", "")  # does nothing
        stale = self.add_paired_pad(self.PAD_A, connect=CONNECT_FLAPS)
        self.start_multi()
        c = self.client
        self.hear(self.PAD_A, lambda: c.all("failed", address=self.PAD_A), what="failed")
        self.assertEqual(c.all("failed", address=self.PAD_A)[0]["reason"], "already_exists")
        self.assertEqual(len(self.calls(ADAPTER_PATH, "RemoveDevice")), 3)
        self.assertEqual(self.calls(stale, "Pair") + self.calls(stale, "Connect"), [])

    def test_multi_connect_follows_a_pair_that_leaves_the_link_up(self):
        """BlueZ's Pair brings the link up and leaves it up, and connects
        no profile: the pad's HID needs our Connect all the same. Waiting
        for Connected instead isn't enough: the Pair's own link sets it at
        once, so Connect would never come."""
        sid = self.start_multi()
        c = self.client
        pad = self.add_device(self.PAD_A, rssi=-60, pair=PAIR_CONNECTS_FIRST)
        c.wait("connected", address=self.PAD_A)
        self.assertEqual(len(self.calls(pad, "Connect")), 1)
        self.assertEqual(c.all("failed"), [])
        c.cmd("pair_cancel")
        self.assertEqual(c.wait("session_done", session=sid)["paired"], [self.PAD_A])

    def test_multi_forgetting_a_pad_starts_its_tries_over(self):
        """A paired pad forgotten from elsewhere (bluetoothctl), after it
        had used its three tries, is tried again."""
        sid = self.start_multi("--retry-after", "0.3")
        c = self.client
        a = self.add_device(self.PAD_A, rssi=None, pair=pair_error("org.bluez.Error.AuthenticationFailed"))
        self.hear(self.PAD_A, lambda: len(c.all("failed", address=self.PAD_A)) >= 3, what="three tries")
        # Paired meanwhile from elsewhere, then forgotten there.
        self.mock(a).UpdateProperties(DEVICE, {"Paired": dbus.Boolean(True), "Bonded": dbus.Boolean(True)})
        time.sleep(0.2)
        dbus.Interface(self.dbus_con.get_object("org.bluez", ADAPTER_PATH), ADAPTER).RemoveDevice(a)
        c.wait("forgotten", address=self.PAD_A, reason="removed")
        time.sleep(0.3)
        self.add_device(self.PAD_A, rssi=None)
        self.hear(self.PAD_A, lambda: c.all("connected", address=self.PAD_A), what="tried again")
        c.cmd("pair_cancel")
        self.assertEqual(c.wait("session_done", session=sid)["paired"], [self.PAD_A])

    def test_multi_an_unpaired_pad_bluez_drops_keeps_its_tries(self):
        """BlueZ removes an unpaired device TemporaryTimeout (30 s) after it
        last heard it, between idle bursts. A pad that failed three times
        and is still in pairing mode then comes back as a new object: it
        stays given up on, not three more Pairs and two more minutes of
        fast bursts each time."""
        self.start_multi("--retry-after", "0.3")
        c = self.client
        a = self.add_device(self.PAD_A, rssi=None, pair=pair_error("org.bluez.Error.ConnectionAttemptFailed"))
        self.hear(self.PAD_A, lambda: len(c.all("failed", address=self.PAD_A)) >= 3, what="three tries")
        dbus.Interface(self.dbus_con.get_object("org.bluez", ADAPTER_PATH), ADAPTER).RemoveDevice(a)
        time.sleep(0.5)
        b = self.add_device(self.PAD_A, rssi=None, pair=pair_error("org.bluez.Error.ConnectionAttemptFailed"))
        end = time.monotonic() + 3.0
        self.hear(self.PAD_A, lambda: time.monotonic() > end, what="three seconds heard")
        self.assertEqual(self.calls(b, "Pair"), [])
        self.assertEqual(len(c.all("failed", address=self.PAD_A)), 3)
        self.assertEqual(c.all("forgotten"), [], "never paired: not forgotten")

    def test_multi_ends_when_its_client_hangs_up(self):
        self.start_manager()
        c = self.client
        screen = Client(self.mgr.sock)
        try:
            sid = screen.cmd("pair_start", multi=True)["session"]["id"]
            # Asked again, by it or by another client: the same session.
            again = screen.cmd("pair_start", multi=True)
            self.assertEqual((again["ok"], again["joined"], again["session"]["id"]), (True, True, sid))
            self.assertFalse(c.cmd("pair_start")["ok"], "no single session meanwhile")
            self.assertFalse(c.cmd("scan")["ok"])
            c.wait("discovering", on=True)
        finally:
            screen.close()  # the launcher crashes
        done = c.wait("session_done", session=sid)
        self.assertEqual(done["result"], "client_gone")
        wait_until(lambda: not self.discovering(), what="discovery stopped")
        # The one that asked last owns it.
        sid = c.cmd("pair_start", multi=True)["session"]["id"]
        other = Client(self.mgr.sock)
        self.assertTrue(other.cmd("pair_start", multi=True)["joined"])
        c.close()
        time.sleep(0.5)
        self.assertEqual(other.all("session_done"), [])
        other.close()
        self.client = Client(self.mgr.sock)
        wait_until(lambda: self.session() is None, what="the session to end")

    def test_multi_reopened_at_once_waits_for_the_last_one(self):
        # The screen closes and opens again before the first session has
        # stopped discovery: the second pair_start waits rather than fails.
        self.mock(ADAPTER_PATH).AddMethod(ADAPTER, "StopDiscovery", "", "", SLOW_STOP_DISCOVERY)
        sid = self.start_multi()
        c = self.client
        c.sock.sendall(b'{"cmd": "pair_cancel"}\n{"cmd": "pair_start", "multi": true}\n')
        self.assertTrue(c.replies.get(timeout=5)["ok"])
        r = c.replies.get(timeout=5)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["session"]["id"], sid + 1)
        self.assertEqual(c.wait("session_done")["session"], sid)
        c.wait("discovering", on=True, session=sid + 1)
        wait_until(self.discovering, what="discovery on again")

    def test_multi_waits_out_bluetoothd(self):
        self.add_paired_pad("E4:17:D8:00:00:01", connected=True)
        sid = self.start_multi()
        c = self.client
        self.stop_bluez()
        c.wait("bluez", up=False)
        c.wait("discovering", on=False, session=sid)
        wait_until(lambda: self.session()["state"] == "no_adapter", what="waiting for bluetoothd")
        self.start_bluez()
        # As soon as the adapter is back, maybe before the "bluez" event.
        c.wait("discovering", on=True, session=sid)
        wait_until(self.discovering, what="discovery after the restart")
        self.add_device(self.PAD_A, rssi=-60)
        c.wait("paired", session=sid, address=self.PAD_A)
        self.assertEqual(c.all("session_done"), [])

    def test_multi_waits_for_an_adapter_to_start(self):
        self.start_manager()
        c = self.client
        self.stop_bluez()
        c.wait("bluez", up=False)
        c.wait("adapter", present=False)
        self.assertIsNone(c.cmd("status")["adapter"])
        self.assertFalse(c.cmd("pair_start")["ok"], "a single session still needs one")
        r = c.cmd("pair_start", multi=True)
        self.assertTrue(r["ok"], r)
        wait_until(lambda: self.session()["state"] == "no_adapter", what="waiting")
        self.start_bluez()
        c.wait("adapter", present=True)
        c.wait("discovering", on=True, session=r["session"]["id"])
        wait_until(self.discovering, what="discovery")

    def test_multi_adapter_that_wont_discover(self):
        # rfkill'd, say: said once, tried again every 2 s, and the session
        # stays up for when it works.
        self.mock(ADAPTER_PATH).AddMethod(ADAPTER, "StartDiscovery", "", "", pair_error("org.bluez.Error.NotReady"))
        self.start_manager()
        c = self.client
        sid = c.cmd("pair_start", multi=True)["session"]["id"]
        failed = c.wait("failed", session=sid)
        self.assertEqual((failed["reason"], failed["address"], failed["error"]),
                         ("discovery_failed", None, "org.bluez.Error.NotReady"))
        wait_until(lambda: len(self.calls(ADAPTER_PATH, "StartDiscovery")) >= 2, timeout=5, what="a retry")
        self.assertEqual(len(c.all("failed")), 1)
        self.assertEqual(self.calls(ADAPTER_PATH, "StopDiscovery"), [])
        c.cmd("pair_cancel")
        self.assertEqual(c.wait("session_done")["result"], "canceled")

    def test_stop_discovery_refused_mid_start_is_tried_again(self):
        # BlueZ answers StopDiscovery with InProgress while our StartDiscovery
        # is still being answered; a pairing screen closed at once then
        # mustn't leave discovery running.
        self.mock(ADAPTER_PATH).AddMethod(ADAPTER, "StopDiscovery", "", "", STOP_BUSY_TWICE)
        self.start_multi()
        self.client.cmd("pair_cancel")
        self.client.wait("session_done")
        wait_until(lambda: not self.discovering(), timeout=3, what="discovery to stop")
        self.assertEqual(len(self.calls(ADAPTER_PATH, "StopDiscovery")), 3)

    def test_no_discovery_without_a_session(self):
        # The background watch is gone: idle, nothing scans.
        self.start_manager()
        c = self.client
        self.add_device(self.PAD_A, rssi=-50)  # a pad in pairing mode, nobody on the screen
        time.sleep(2.0)
        self.assertEqual(self.discovery_calls(), [])
        self.assertEqual(self.calls("/org/bluez/hci0/dev_E4_17_D8_00_00_0A", "Pair"), [])
        self.assertNotIn("auto_pair", c.cmd("status"))
        # Nor after a pairing screen closes.
        c.cmd("pair_start", multi=True)
        c.wait("discovering", on=True)
        self.mock("/org/bluez/hci0/dev_E4_17_D8_00_00_0A").UpdateProperties(DEVICE, {"RSSI": dbus.Int16(-50)})
        c.wait("connected", address=self.PAD_A)
        c.cmd("pair_cancel")
        c.wait("session_done")
        n = len(self.discovery_calls())
        time.sleep(1.0)
        self.assertEqual(len(self.discovery_calls()), n)
        self.assertFalse(self.discovering())

    # ── the pairing screen's bursts ──
    def test_multi_discovers_in_bursts(self):
        # The Pi's Wi-Fi shares the radio: discovery on for burst_on, off
        # for burst_off, again and again, for as long as the screen is open.
        sid = self.start_multi("--burst-on", "0.8", "--burst-off", "1.2")
        c = self.client
        s = self.session()
        self.assertEqual((s["burst"], s["fast"]),
                         ({"on": 0.8, "off": 1.2, "idle_on": 1.5, "idle_off": 58.5, "fast_for": 120.0}, True))
        for _ in range(2):
            c.wait("discovering", on=False, session=sid, timeout=3)
            t = time.monotonic()
            self.assertEqual(self.session()["state"], "resting")
            self.assertFalse(self.discovering())
            c.wait("discovering", on=True, session=sid, timeout=3)
            self.assertGreater(time.monotonic() - t, 0.9, "rested for burst_off")
            self.assertTrue(self.discovering())
            self.assertEqual(self.session()["state"], "discovering")
        self.assertEqual(self.discovery_calls(), ["StartDiscovery", "StopDiscovery"] * 2 + ["StartDiscovery"])
        self.assertEqual(c.all("session_done") + c.all("failed"), [])
        c.cmd("pair_cancel")
        self.assertEqual(c.wait("session_done", session=sid)["result"], "canceled")
        self.assertFalse(self.discovering())
        # Only the first burst and the end go to the journal; every one is
        # in bt-events.jsonl.
        with open(self.mgr.log_path) as f:
            journal = [line for line in f if '"discovering"' in line]
        self.assertEqual(len(journal), 2, journal)
        logged = [r for r in self.events_log() if '"discovering"' in json.dumps(r)]
        self.assertGreaterEqual(len(logged), 6)

    def test_multi_pad_found_in_the_next_burst(self):
        # A pad put in pairing mode while discovery rests keeps answering
        # inquiries, so the next burst finds it. Then a fresh burst for the
        # next pad, and closing the screen mid-rest has nothing to stop.
        sid = self.start_multi("--burst-on", "0.6", "--burst-off", "1.5")
        c = self.client
        c.wait("discovering", on=False, session=sid, timeout=3)
        a = self.add_device(self.PAD_A, rssi=None)
        t = time.monotonic()
        self.advertise({a: -60}, lambda: c.all("connected", address=self.PAD_A), what="A connected")
        self.assertGreater(time.monotonic() - t, 1.0, "found once the rest was over")
        self.assertEqual(self.attr(a, "discovering_at_pair"), "False")
        wait_until(lambda: self.session()["state"] == "resting", what="the rest after the next burst")
        n = len(self.calls(ADAPTER_PATH, "StopDiscovery"))
        c.cmd("pair_cancel")
        done = c.wait("session_done", session=sid)
        self.assertEqual((done["result"], done["paired"]), ("canceled", [self.PAD_A]))
        self.assertEqual(len(self.calls(ADAPTER_PATH, "StopDiscovery")), n, "already stopped")
        self.assertFalse(self.discovering())

    def test_multi_bursts_space_out_when_nobody_is_pairing(self):
        # burst_on long and burst_off apart for fast_for after the screen
        # opens, then idle_on long and idle_off apart. A pad connecting (a
        # player's here) cuts the long rest short and brings back the
        # short ones.
        self.add_paired_pad(self.PAD_A)  # asleep
        sid = self.start_multi("--burst-on", "0.4", "--burst-off", "0.6", "--idle-on", "0.2",
                               "--idle-off", "3", "--fast-for", "1.5")
        c = self.client
        wait_until(lambda: not self.session()["fast"], what="the bursts to space out")
        with c.cond:
            c.cursor = len(c.events)
        c.wait("discovering", on=True, session=sid, timeout=5)  # a slow burst
        t = time.monotonic()
        c.wait("discovering", on=False, session=sid, timeout=3)
        self.assertLess(time.monotonic() - t, 0.35, "idle_on long")
        t = time.monotonic()
        c.wait("discovering", on=True, session=sid, timeout=5)
        self.assertGreater(time.monotonic() - t, 2.5, "idle_off apart")
        with open(self.mgr.log_path) as f:
            paces = [(r["on"], r["every"]) for r in (json.loads(line.split(" ", 2)[2]) for line in f
                                                    if "couchmix-bt: bursts " in line)]
        self.assertEqual(paces, [(0.4, 1.0), (0.2, 3.2)])
        # A pad wakes mid-rest: the next burst comes burst_off after the
        # rest began, not idle_off.
        c.wait("discovering", on=False, session=sid, timeout=5)
        t = time.monotonic()
        time.sleep(0.2)
        self.bluez.ConnectDevice("hci0", self.PAD_A)
        c.wait("connected", address=self.PAD_A)
        self.assertTrue(self.session()["fast"])
        c.wait("discovering", on=True, session=sid, timeout=3)
        self.assertLess(time.monotonic() - t, 1.5)
        c.cmd("pair_cancel")
        self.assertEqual(c.wait("session_done", session=sid)["result"], "canceled")
        self.assertFalse(self.discovering())

    def test_multi_pair_liven_cuts_idle_rest_and_clears_failed_tries(self):
        """pair_liven brings an idle multi session back to fast bursts right
        away (ending a long rest) and lets pads that exhausted MULTI_TRIES
        try again."""
        sid = self.start_multi("--retry-after", "0.2", "--burst-on", "0.4", "--burst-off", "0.4",
                               "--idle-on", "0.2", "--idle-off", "20", "--fast-for", "1.5")
        c = self.client
        a = self.add_device(self.PAD_A, rssi=None, pair=pair_error("org.bluez.Error.AuthenticationTimeout"))
        self.hear(self.PAD_A, lambda: len(c.all("failed", address=self.PAD_A)) >= 3, what="three tries")
        wait_until(lambda: not self.session()["fast"] and self.session()["state"] == "resting",
                   timeout=8, what="idle rest")
        # Now the pad will succeed if tried again; without pair_liven it is
        # stuck in a 20 s rest and locked out by MULTI_TRIES.
        self.mock(a).AddMethod(DEVICE, "Pair", "", "", PAIR_OK)
        with c.cond:
            c.cursor = len(c.events)
        t = time.monotonic()
        r = c.cmd("pair_liven")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["session"]["fast"])
        c.wait("discovering", on=True, session=sid, timeout=2)
        self.assertLess(time.monotonic() - t, 1.5, "idle rest ended immediately")
        self.hear(self.PAD_A, lambda: c.all("connected", address=self.PAD_A), what="pad pairs after liven")
        self.assertEqual(self.logged("pair_liven")[-1]["cleared"], [self.PAD_A])
        c.cmd("pair_cancel")
        self.assertEqual(c.wait("session_done", session=sid)["result"], "canceled")
        self.assertFalse(c.cmd("pair_liven")["ok"], "refused with no multi session")

    # ── the settle: a pad that just connected is set up with the radio quiet ──
    def test_multi_waits_while_a_new_pad_is_set_up(self):
        # On the Pi hid-nintendo's setup of a pad timed out with inquiry
        # choking the radio: after a pad pairs, the next burst waits.
        sid = self.start_multi("--settle", "1.5", "--burst-on", "0.6", "--burst-off", "0.3")
        c = self.client
        a = self.add_device(self.PAD_A, rssi=None)
        self.advertise({a: -60}, lambda: c.all("connected", address=self.PAD_A), what="A connected")
        with c.cond:
            c.cursor = len(c.events)
        wait_until(lambda: self.session()["state"] == "settling", timeout=1, what="settling")
        self.assertFalse(self.discovering())
        self.assertEqual(self.client.cmd("status")["hold"]["address"], self.PAD_A)
        c.wait("discovering", on=True, session=sid, timeout=5)
        # Paired, then Connected: each holds discovery for the settle, from
        # when BlueZ said so.
        holds = self.logged("hold", address=self.PAD_A)
        self.assertEqual([h["reason"] for h in holds], ["paired", "connected"])
        self.assertEqual([h["discovering"] for h in holds], [False, False], "paused to pair")
        on = [r for r in self.logged("event", event="discovering", on=True) if r["t"] > holds[-1]["t"]]
        self.assertGreater(on[0]["t"] - holds[-1]["t"], 1.45, "not before the settle")
        held = self.logged("bursts_held", session=sid)
        self.assertEqual((held[-1]["reason"], held[-1]["address"]), ("connected", self.PAD_A))
        # A second pad pairs in the burst after it.
        b = self.add_device(self.PAD_B, rssi=None)
        self.advertise({b: -60}, lambda: c.all("connected", address=self.PAD_B), what="B connected")
        self.assertEqual(self.attr(b, "discovering_at_pair"), "False")
        c.cmd("pair_cancel")
        self.assertEqual(c.wait("session_done", session=sid)["paired"], [self.PAD_A, self.PAD_B])
        self.assertFalse(self.discovering())

    def test_multi_a_pad_waking_ends_the_burst(self):
        # A paired pad wakes mid-burst (the screen opened by itself while
        # it slept): discovery stops at once, not at the burst's end, and
        # the next burst waits for the settle.
        self.add_paired_pad(self.PAD_A)  # asleep
        sid = self.start_multi("--settle", "1.5", "--burst-on", "5", "--burst-off", "0.3")
        c = self.client
        time.sleep(0.3)
        self.assertTrue(self.discovering())
        t = time.monotonic()
        self.bluez.ConnectDevice("hci0", self.PAD_A)
        c.wait("connected", address=self.PAD_A)
        c.wait("discovering", on=False, session=sid, timeout=2)
        self.assertLess(time.monotonic() - t, 1.0, "the burst ended when the pad connected")
        wait_until(lambda: not self.discovering(), timeout=1, what="discovery off")
        c.wait("discovering", on=True, session=sid, timeout=5)
        self.assertGreater(time.monotonic() - t, 1.3, "not before the settle")
        self.assertEqual(c.all("session_done") + c.all("failed"), [])
        c.cmd("pair_cancel")
        c.wait("session_done", session=sid)
        self.assertFalse(self.discovering())

    def test_multi_a_pad_heard_as_another_connects_pairs_after_the_settle(self):
        self.add_paired_pad(self.PAD_A)  # asleep
        b = self.add_device(self.PAD_B, rssi=None)  # not heard until it reports an RSSI in the session
        sid = self.start_multi("--settle", "1.5", "--burst-on", "3", "--burst-off", "0.3")
        c = self.client
        time.sleep(0.3)
        self.assertEqual(c.all("pairing"), [])
        t = time.monotonic()
        self.bluez.ConnectDevice("hci0", self.PAD_A)
        self.mock(b).UpdateProperties(DEVICE, {"RSSI": dbus.Int16(-60)})
        self.advertise({b: -60}, lambda: c.all("pairing", address=self.PAD_B), what="B pairing")
        self.assertGreater(time.monotonic() - t, 1.3, "B waited for A's settle")
        c.wait("connected", address=self.PAD_B)
        self.assertEqual(self.attr(b, "discovering_at_pair"), "False")
        self.assertEqual(c.all("failed"), [])
        c.cmd("pair_cancel")
        self.assertEqual(c.wait("session_done", session=sid)["paired"], [self.PAD_B])

    def test_multi_burst_off_zero_is_nonstop(self):
        self.start_manager()
        c = self.client
        for bad in ({"burst_on": 0}, {"burst_off": -1}, {"burst_on": "5"}, {"burst_off": True},
                    {"idle_on": 0}, {"idle_off": -1}, {"fast_for": "x"}):
            r = c.cmd("pair_start", multi=True, **bad)
            self.assertFalse(r["ok"], bad)
        self.assertIsNone(self.session())
        r = c.cmd("pair_start", multi=True, burst_on=0.3, burst_off=0, idle_on=0.2, idle_off=0, fast_for=0)
        self.assertEqual(r["session"]["burst"],
                         {"on": 0.3, "off": 0.0, "idle_on": 0.2, "idle_off": 0.0, "fast_for": 0.0})
        c.wait("discovering", on=True)
        time.sleep(1.5)
        self.assertEqual(self.discovery_calls(), ["StartDiscovery"])
        self.assertEqual(self.session()["state"], "discovering")
        # A single pair_start doesn't take bursts.
        c.cmd("pair_cancel")
        c.wait("session_done")
        self.assertTrue(c.cmd("pair_start", burst_on=0, timeout=0.5)["ok"])
        self.assertEqual(c.wait("session_done")["result"], "timeout")

    # ── a connected pad with no input device ──
    PAD = "E4:17:D8:C5:97:08"

    def input_node(self, name, uniq="", hid_uniq=None, event=None, sensor=False):
        """A node in the manager's /sys/class/input, as the kernel makes for
        a pad its driver took: hid-nintendo sets uniq to the pad's MAC in
        capitals, and the HID device under it has bluetoothd's HID_UNIQ.
        With an event node (an empty file in the manager's /dev/input, which
        send_events writes to), and the accelerometer property in
        properties for a motion sensor's."""
        node = os.path.join(self.tmp, "sys-input", name)
        os.makedirs(os.path.join(node, "device"), exist_ok=True)
        with open(os.path.join(node, "uniq"), "w") as f:
            f.write(uniq + "\n")
        with open(os.path.join(node, "properties"), "w") as f:
            f.write("40\n" if sensor else "0\n")
        if hid_uniq is not None:
            with open(os.path.join(node, "device", "uevent"), "w") as f:
                f.write(f"DRIVER=nintendo\nHID_ID=0005:0000057E:00002009\nHID_NAME=Pro Controller\n"
                        f"HID_UNIQ={hid_uniq}\nMODALIAS=hid:b0005g0000v0000057Ep00002009\n")
        if event:
            os.makedirs(os.path.join(node, event), exist_ok=True)
            os.makedirs(os.path.join(self.tmp, "dev-input"), exist_ok=True)
            open(os.path.join(self.tmp, "dev-input", event), "wb").close()

    def pad_nodes(self, address=PAD, sensor=True):
        """The two input devices hid-nintendo makes for a Pro Controller:
        its motion sensor's (input30, event5) and its own (input29,
        event6)."""
        if sensor:
            self.input_node("input30", uniq=address, hid_uniq=address.lower(), event="event5", sensor=True)
        self.input_node("input29", uniq=address, hid_uniq=address.lower(), event="event6")

    def send_events(self, event, n=1):
        """n struct input_events from the pad, on that node."""
        with open(os.path.join(self.tmp, "dev-input", event), "ab") as f:
            f.write(b"\0" * 24 * n)

    def quiet(self):
        """A fresh open of an evdev node sees only new events: forget the
        ones the last connection's sent."""
        for name in os.listdir(os.path.join(self.tmp, "dev-input")):
            open(os.path.join(self.tmp, "dev-input", name), "wb").close()

    def pad_with_no_input(self, address=PAD, **kw):
        """A bonded pad, asleep, whose Disconnect works like BlueZ's; the
        Pi's own input nodes are there, none of them its."""
        self.input_node("input0")  # pwr_button
        self.input_node("input1")  # vc4-hdmi-0
        path = self.add_paired_pad(address, **kw)
        self.mock(path).AddMethod(DEVICE, "Disconnect", "", "", DISCONNECT)
        return path

    def test_no_input_device_disconnects_it_once(self):
        # hid-nintendo's probe timed out: BlueZ keeps the pad connected, and
        # nothing reads it. Disconnected once, so it probes again when it
        # reconnects; if it comes back no better, left alone for a while.
        path = self.pad_with_no_input()
        self.start_manager("--input-wait", "0.5", "--input-backoff", "2")
        c = self.client
        self.bluez.ConnectDevice("hci0", self.PAD)
        c.wait("connected", address=self.PAD)
        ev = c.wait("no_input", address=self.PAD, timeout=3)
        self.assertEqual((ev["action"], ev["nudges"], ev["name"]), ("disconnect", 1, "Pro Controller"))
        self.assertGreaterEqual(ev["after_s"], 0.5)
        c.wait("disconnected", address=self.PAD)
        self.assertEqual(len(self.calls(path, "Disconnect")), 1)
        # It reconnects, and its probe fails again: not straight away.
        self.bluez.ConnectDevice("hci0", self.PAD)
        c.wait("connected", address=self.PAD)
        ev = c.wait("no_input", address=self.PAD, timeout=3)
        self.assertEqual((ev["action"], ev["nudges"]), ("backoff", 1))
        self.assertLessEqual(ev["next_in"], 2)
        time.sleep(1.0)
        self.assertEqual(len(self.calls(path, "Disconnect")), 1, "no loop")
        self.assertEqual(len(c.all("no_input")), 2, "each connection looked at once")
        # Past the backoff, a connection with no input is disconnected
        # again, and the next backoff is twice as long.
        self.bluez.DisconnectDevice("hci0", self.PAD)
        c.wait("disconnected", address=self.PAD)
        time.sleep(1.5)
        self.bluez.ConnectDevice("hci0", self.PAD)
        ev = c.wait("no_input", address=self.PAD, timeout=3)
        self.assertEqual((ev["action"], ev["nudges"]), ("disconnect", 2))
        c.wait("disconnected", address=self.PAD)
        self.bluez.ConnectDevice("hci0", self.PAD)
        ev = c.wait("no_input", address=self.PAD, timeout=3)
        self.assertEqual(ev["action"], "backoff")
        self.assertGreater(ev["next_in"], 2.5)
        self.assertEqual(len(self.calls(path, "Disconnect")), 2)
        # This time the driver takes it: that starts the count over (a pad
        # with no motion sensor is looked at for a second more).
        self.bluez.DisconnectDevice("hci0", self.PAD)
        c.wait("disconnected", address=self.PAD)
        self.input_node("input29", uniq=self.PAD, hid_uniq=self.PAD.lower())
        t = time.monotonic()
        self.bluez.ConnectDevice("hci0", self.PAD)
        setup = self.wait_logged("pad_setup", timeout=3, address=self.PAD)
        self.assertLess(setup["input_after_s"], 0.5)
        self.assertEqual((setup["sensor"], setup["first_event_after_s"]), (False, None))
        self.assertLess(time.monotonic() - t, 2.0)
        self.assertEqual(len(c.all("no_input")), 4)
        self.bluez.DisconnectDevice("hci0", self.PAD)
        c.wait("disconnected", address=self.PAD)
        shutil.rmtree(os.path.join(self.tmp, "sys-input", "input29"))
        self.bluez.ConnectDevice("hci0", self.PAD)
        ev = c.wait("no_input", address=self.PAD, timeout=3)
        self.assertEqual((ev["action"], ev["nudges"]), ("disconnect", 1))

    def test_pads_with_an_input_device_are_left_alone(self):
        # Found by uniq (hid-nintendo's, in capitals) or by the HID device's
        # HID_UNIQ (bluetoothd's) when the driver sets some other uniq.
        a = self.pad_with_no_input("E4:17:D8:00:00:0A")
        b = self.pad_with_no_input("1C:A0:B8:00:00:0B", name="Wireless Controller")
        self.input_node("input7", uniq="E4:17:D8:00:00:0A")
        self.input_node("input8", uniq="", hid_uniq="1c:a0:b8:00:00:0b")
        # Not a gamepad: not looked at.
        kb = self.add_paired_pad("DC:2C:26:00:00:02", icon="input-keyboard", cls=KEYBOARD_CLASS)
        self.mock(kb).AddMethod(DEVICE, "Disconnect", "", "", DISCONNECT)
        self.start_manager("--input-wait", "0.3")
        c = self.client
        for address in ("E4:17:D8:00:00:0A", "1C:A0:B8:00:00:0B", "DC:2C:26:00:00:02"):
            self.bluez.ConnectDevice("hci0", address)
            c.wait("connected", address=address)
        time.sleep(1.0)
        self.assertEqual(c.all("no_input"), [])
        for path in (a, b, kb):
            self.assertEqual(self.calls(path, "Disconnect"), [], path)

    def test_no_input_device_at_startup(self):
        # Connected with no input device before the manager started (it was
        # restarted, or deployed), as the 8BitDo was at 15:41.
        path = self.pad_with_no_input(connected=True)
        self.start_manager("--input-wait", "0.3")
        c = self.client
        self.assertEqual(c.wait("no_input", address=self.PAD, timeout=3)["action"], "disconnect")
        c.wait("disconnected", address=self.PAD)
        self.assertEqual(len(self.calls(path, "Disconnect")), 1)

    def test_no_input_check_waits(self):
        # Gone before its time is up: nothing. Back again: its own full wait.
        path = self.pad_with_no_input()
        self.start_manager("--input-wait", "1.0")
        c = self.client
        self.bluez.ConnectDevice("hci0", self.PAD)
        c.wait("connected", address=self.PAD)
        time.sleep(0.6)
        self.bluez.DisconnectDevice("hci0", self.PAD)
        c.wait("disconnected", address=self.PAD)
        self.bluez.ConnectDevice("hci0", self.PAD)
        t = time.monotonic()
        c.wait("connected", address=self.PAD)
        ev = c.wait("no_input", address=self.PAD, timeout=3)
        self.assertGreater(time.monotonic() - t, 0.9)
        self.assertGreaterEqual(ev["after_s"], 1.0)
        self.assertEqual(len(c.all("no_input")), 1)
        self.assertEqual(len(self.calls(path, "Disconnect")), 1)

    def test_no_input_check_waits_for_a_prompt(self):
        # A DualShock 4 paired by cable asks to connect: until it's answered
        # it has no input device, and that's no reason to drop it.
        path = self.pad_with_no_input(name="Wireless Controller")
        self.start_manager("--input-wait", "0.5")
        c = self.client
        self.bluez.ConnectDevice("hci0", self.PAD)
        c.wait("connected", address=self.PAD)
        key = self.call_agent("AuthorizeService", path, HID_UUID)
        p = c.wait("prompt", address=self.PAD)
        time.sleep(1.2)
        self.assertEqual(c.all("no_input"), [])
        # Answered, its driver takes it.
        self.input_node("input9", uniq="", hid_uniq=self.PAD.lower())
        c.cmd("answer", id=p["id"], accept=True)
        self.assertEqual(self.agent_reply(key), "ok")
        time.sleep(1.0)
        self.assertEqual(c.all("no_input"), [])
        self.assertEqual(self.calls(path, "Disconnect"), [])

    def test_read_only_never_disconnects(self):
        path = self.pad_with_no_input(connected=True)
        self.start_manager("--read-only", "--input-wait", "0.3")
        time.sleep(1.0)
        self.assertEqual(self.client.all("no_input"), [])
        self.assertEqual(self.calls(path, "Disconnect"), [])

    # ── a gamepad that says nothing ──
    def talking(self, address=PAD):
        return [r for r in self.logged("pad_setup", address=address) if r["first_event_after_s"] is not None]

    def test_silent_pad_is_disconnected_once(self):
        # On the Pi the 8BitDo came up set up and silent after a pairing:
        # not even its motion sensor, which a live pad streams nonstop.
        # Disconnected once, so it reconnects; no better, left alone for the
        # backoff, which it shares with the no-input check.
        path = self.pad_with_no_input()
        self.pad_nodes()
        self.start_manager("--input-wait", "3", "--silent-wait", "0.8", "--input-backoff", "3",
                           "--settle", "0.5")
        c = self.client
        t = time.monotonic()
        self.bluez.ConnectDevice("hci0", self.PAD)
        c.wait("connected", address=self.PAD)
        ev = c.wait("silent_pad", address=self.PAD, timeout=4)
        self.assertEqual((ev["action"], ev["nudges"], ev["name"]), ("disconnect", 1, "Pro Controller"))
        self.assertEqual(ev["nodes"], ["event5", "event6"])
        self.assertGreaterEqual(ev["after_s"], 0.8)
        self.assertLess(time.monotonic() - t, 2.5, "the silent wait, not the input wait")
        c.wait("disconnected", address=self.PAD)
        self.assertEqual(len(self.calls(path, "Disconnect")), 1)
        setup = self.logged("pad_setup", address=self.PAD)[-1]
        self.assertEqual((setup["sensor"], setup["first_event_after_s"]), (True, None))
        # The disconnect holds discovery, so it pages back in with the radio quiet.
        self.assertEqual(self.logged("hold", address=self.PAD)[-1]["reason"], "reconnecting")
        # It reconnects, silent again: left alone.
        self.bluez.ConnectDevice("hci0", self.PAD)
        ev = c.wait("silent_pad", address=self.PAD, timeout=4)
        self.assertEqual((ev["action"], ev["nudges"]), ("backoff", 1))
        self.assertLessEqual(ev["next_in"], 3)
        self.assertEqual(len(self.calls(path, "Disconnect")), 1, "no loop")
        self.assertEqual(c.all("no_input"), [])
        # Turned off and on, it talks: that starts the count over.
        self.bluez.DisconnectDevice("hci0", self.PAD)
        c.wait("disconnected", address=self.PAD)
        self.bluez.ConnectDevice("hci0", self.PAD)
        time.sleep(0.3)
        self.send_events("event5", 3)
        wait_until(self.talking, timeout=3, what="it talking")
        self.bluez.DisconnectDevice("hci0", self.PAD)
        c.wait("disconnected", address=self.PAD)
        self.quiet()
        self.bluez.ConnectDevice("hci0", self.PAD)
        ev = c.wait("silent_pad", address=self.PAD, timeout=4)
        self.assertEqual((ev["action"], ev["nudges"]), ("disconnect", 1))
        self.assertEqual(len(self.calls(path, "Disconnect")), 2)

    def test_a_still_pad_with_a_motion_sensor_is_left_alone(self):
        # Nobody touches it, but its sensor streams: that's a working pad.
        path = self.pad_with_no_input()
        self.pad_nodes()
        self.start_manager("--input-wait", "3", "--silent-wait", "1.0")
        c = self.client
        self.bluez.ConnectDevice("hci0", self.PAD)
        c.wait("connected", address=self.PAD)
        time.sleep(0.4)
        self.send_events("event5")
        setup = wait_until(self.talking, timeout=3, what="it talking")[0]
        self.assertGreaterEqual(setup["first_event_after_s"], 0.3)
        time.sleep(1.2)
        self.assertEqual(c.all("silent_pad") + c.all("no_input"), [])
        self.assertEqual(self.calls(path, "Disconnect"), [])

    def test_a_press_counts_too(self):
        # A pad whose sensor says nothing but whose buttons do is no silent pad.
        path = self.pad_with_no_input()
        self.pad_nodes()
        self.start_manager("--input-wait", "3", "--silent-wait", "1.0")
        c = self.client
        self.bluez.ConnectDevice("hci0", self.PAD)
        c.wait("connected", address=self.PAD)
        time.sleep(0.3)
        self.send_events("event6", 2)
        wait_until(self.talking, timeout=3, what="it talking")
        time.sleep(1.2)
        self.assertEqual(c.all("silent_pad"), [])
        self.assertEqual(self.calls(path, "Disconnect"), [])

    def test_a_pad_without_a_motion_sensor_is_never_silent(self):
        # An Xbox pad reports only on a change: still, it says nothing, and
        # that's no sign it's broken.
        path = self.pad_with_no_input()
        self.pad_nodes(sensor=False)
        self.start_manager("--input-wait", "3", "--silent-wait", "0.5")
        c = self.client
        self.bluez.ConnectDevice("hci0", self.PAD)
        c.wait("connected", address=self.PAD)
        setup = self.wait_logged("pad_setup", timeout=3, address=self.PAD)
        self.assertEqual((setup["sensor"], setup["first_event_after_s"], setup["nodes"]),
                         (False, None, ["event6"]))
        time.sleep(1.0)
        self.assertEqual(c.all("silent_pad") + c.all("no_input"), [])
        self.assertEqual(self.calls(path, "Disconnect"), [])

    def test_a_motion_sensor_it_cant_read_isnt_judged(self):
        path = self.pad_with_no_input()
        self.pad_nodes()
        os.chmod(os.path.join(self.tmp, "dev-input", "event5"), 0)
        if os.access(os.path.join(self.tmp, "dev-input", "event5"), os.R_OK):
            self.skipTest("running as root: nothing is unreadable")
        self.start_manager("--input-wait", "3", "--silent-wait", "0.5")
        c = self.client
        self.bluez.ConnectDevice("hci0", self.PAD)
        c.wait("connected", address=self.PAD)
        failed = self.wait_logged("input_check_failed", timeout=3, address=self.PAD)
        self.assertIn("event5", failed["detail"])
        time.sleep(0.5)
        self.assertEqual(c.all("silent_pad"), [])
        self.assertEqual(self.calls(path, "Disconnect"), [])

    def test_the_silent_wait_starts_once_its_driver_has_set_it_up(self):
        # hid-nintendo took 5 s to set the 8BitDo up once: nothing's
        # expected of it before its input devices are there.
        path = self.pad_with_no_input()
        self.start_manager("--input-wait", "4", "--silent-wait", "0.6")
        c = self.client
        t = time.monotonic()
        self.bluez.ConnectDevice("hci0", self.PAD)
        c.wait("connected", address=self.PAD)
        time.sleep(1.0)
        self.assertEqual(c.all("silent_pad"), [])
        self.pad_nodes()
        ev = c.wait("silent_pad", address=self.PAD, timeout=3)
        self.assertGreater(time.monotonic() - t, 1.5)
        self.assertGreaterEqual(ev["input_after_s"], 0.9)
        c.wait("disconnected", address=self.PAD)
        self.assertEqual(len(self.calls(path, "Disconnect")), 1)

    def test_silent_wait_zero_never_listens(self):
        path = self.pad_with_no_input()
        self.pad_nodes()
        self.start_manager("--input-wait", "1", "--silent-wait", "0")
        c = self.client
        self.bluez.ConnectDevice("hci0", self.PAD)
        c.wait("connected", address=self.PAD)
        setup = self.wait_logged("pad_setup", timeout=3, address=self.PAD)
        self.assertIsNone(setup["first_event_after_s"])
        time.sleep(0.5)
        self.assertEqual(c.all("silent_pad") + c.all("no_input"), [])
        self.assertEqual(self.calls(path, "Disconnect"), [])

    # ── no discovery around a connection ──
    def test_hold_lasts_while_its_driver_sets_it_up(self):
        # A pad wakes mid-burst: the burst ends at once, and none starts
        # while its driver sets it up, nor --settle after its input device
        # appears.
        path = self.pad_with_no_input()
        sid = self.start_multi("--input-wait", "4", "--silent-wait", "0.3", "--settle", "0.8",
                               "--burst-on", "5", "--burst-off", "0.3")
        c = self.client
        time.sleep(0.3)
        self.assertTrue(self.discovering())
        self.bluez.ConnectDevice("hci0", self.PAD)
        c.wait("connected", address=self.PAD)
        c.wait("discovering", on=False, session=sid, timeout=2)
        hold = self.logged("hold", address=self.PAD)[-1]
        self.assertEqual((hold["reason"], hold["discovering"], hold["session"]), ("connected", True, sid))
        self.assertEqual(hold["seconds"], 4.8, "--settle plus --input-wait at most")
        time.sleep(1.2)  # past --settle, with no input device yet
        self.assertFalse(self.discovering())
        self.assertEqual(self.session()["state"], "settling")
        held = self.logged("bursts_held", session=sid)[-1]
        self.assertEqual((held["reason"], held["address"]), ("connected", self.PAD))
        self.pad_nodes()
        self.send_events("event5")
        t = time.monotonic()
        wait_until(lambda: self.logged("hold", address=self.PAD, reason="set_up"), timeout=2, what="set up")
        c.wait("discovering", on=True, session=sid, timeout=3)
        self.assertGreater(time.monotonic() - t, 0.6, "--settle after it was set up")
        self.assertLess(time.monotonic() - t, 2.0)
        self.assertEqual(self.calls(path, "Disconnect"), [])
        c.cmd("pair_cancel")
        c.wait("session_done", session=sid)

    def test_a_screen_opened_as_a_pad_connects_waits(self):
        # The screen opens by itself while the pads sleep; one wakes just
        # as it opens: its first burst waits.
        self.add_paired_pad(self.PAD_A)
        self.start_manager("--settle", "1.2")
        c = self.client
        self.bluez.ConnectDevice("hci0", self.PAD_A)
        c.wait("connected", address=self.PAD_A)
        t = time.monotonic()
        sid = c.cmd("pair_start", multi=True)["session"]["id"]
        c.wait("discovering", on=True, session=sid, timeout=4)
        self.assertGreater(time.monotonic() - t, 0.9)
        held = self.logged("bursts_held", session=sid)
        self.assertEqual([(h["reason"], h["address"]) for h in held], [("connected", self.PAD_A)])
        self.assertFalse(self.logged("hold", address=self.PAD_A)[-1]["discovering"], "no session yet")
        self.assertIsNone(c.cmd("status")["hold"])
        c.cmd("pair_cancel")
        c.wait("session_done", session=sid)

    def test_paired_after_connected_keeps_the_hold_for_its_setup(self):
        # When the Pi pairs a pad, BlueZ says Connected (the link) before
        # Paired (the bond). The bond's hold mustn't cut short the one for
        # its driver's setup: no burst until it has its input devices.
        self.input_node("input0")  # pwr_button
        path = self.add_device(self.PAD, rssi=None, pair=PAIR_CONNECTS_FIRST)
        self.mock(path).AddMethod(DEVICE, "Disconnect", "", "", DISCONNECT)
        sid = self.start_multi("--input-wait", "4", "--silent-wait", "0.3", "--settle", "0.6",
                               "--burst-on", "0.6", "--burst-off", "0.3")
        c = self.client
        self.advertise({path: -60}, lambda: c.all("connected", address=self.PAD), what="connected")
        holds = self.logged("hold", address=self.PAD)
        self.assertEqual([h["reason"] for h in holds], ["connected", "paired"])
        self.assertGreater(holds[1]["seconds"], 3.0, "Paired kept the setup's hold")
        time.sleep(1.5)  # well past --settle after Paired, with no input device yet
        self.assertFalse(self.discovering())
        self.assertEqual(self.session()["state"], "settling")
        self.pad_nodes()
        self.send_events("event5")
        t = time.monotonic()
        c.wait("discovering", on=True, session=sid, timeout=3)
        self.assertGreater(time.monotonic() - t, 0.4, "--settle after it was set up")
        self.assertEqual([h["reason"] for h in self.logged("hold", address=self.PAD)][-1], "set_up")
        self.assertEqual(self.calls(path, "Disconnect"), [])
        c.cmd("pair_cancel")
        c.wait("session_done", session=sid)

    def test_a_pad_that_disconnects_holds_nothing(self):
        # A pairing that fails once the link is up: the burst after it
        # waits only while the link lasts, not the setup's hold.
        path = self.add_device(self.PAD, rssi=None, pair=PAIR_CONNECTS_THEN_FAILS)
        sid = self.start_multi("--input-wait", "4", "--settle", "4", "--retry-after", "30",
                               "--burst-on", "0.6", "--burst-off", "0.3")
        c = self.client
        self.advertise({path: -60}, lambda: c.all("failed", address=self.PAD), what="failed")
        self.assertEqual(self.logged("hold", address=self.PAD)[-1]["reason"], "connected")
        time.sleep(0.3)
        self.assertFalse(self.discovering(), "not while the link is up")
        t = time.monotonic()
        self.mock(path).UpdateProperties(DEVICE, {"Connected": dbus.Boolean(False)})
        c.wait("discovering", on=True, session=sid, timeout=2)
        self.assertLess(time.monotonic() - t, 1.0)
        self.assertTrue(self.logged("unhold", address=self.PAD))
        self.assertIsNone(c.cmd("status")["hold"])
        # A pad turned off after it was set up: the same.
        a = self.add_paired_pad(self.PAD_A)
        self.input_node("input40", uniq=self.PAD_A, event="event9")
        self.bluez.ConnectDevice("hci0", self.PAD_A)
        c.wait("connected", address=self.PAD_A)
        self.send_events("event9")
        wait_until(lambda: self.logged("hold", address=self.PAD_A, reason="set_up"), timeout=3, what="set up")
        self.assertFalse(self.discovering())
        self.mock(a).UpdateProperties(DEVICE, {"Connected": dbus.Boolean(False)})
        c.wait("disconnected", address=self.PAD_A)
        wait_until(self.discovering, timeout=1.5, what="discovery back on")
        c.cmd("pair_cancel")
        c.wait("session_done", session=sid)

    def test_the_screen_closing_during_a_hold(self):
        # The screen closes while a pad's connection holds its burst back
        # (the launcher closes it once a pad is here): the session ends at
        # once with nothing scanning, and the next one waits out the hold.
        self.add_paired_pad(self.PAD_A)
        sid = self.start_multi("--settle", "1.5", "--burst-on", "5", "--burst-off", "0.3")
        c = self.client
        self.bluez.ConnectDevice("hci0", self.PAD_A)
        c.wait("connected", address=self.PAD_A)
        wait_until(lambda: self.session()["state"] == "settling", timeout=2, what="settling")
        t = time.monotonic()
        c.cmd("pair_cancel")
        done = c.wait("session_done", session=sid, timeout=2)
        self.assertLess(time.monotonic() - t, 0.5)
        self.assertEqual(done["result"], "canceled")
        self.assertEqual(c.all("failed"), [])
        self.assertFalse(self.discovering())
        self.assertIsNone(self.session())
        sid2 = c.cmd("pair_start", multi=True)["session"]["id"]
        wait_until(lambda: self.session()["state"] == "settling", timeout=1, what="settling again")
        c.wait("discovering", on=True, session=sid2, timeout=3)
        self.assertGreater(time.monotonic() - t, 0.9)
        c.cmd("pair_cancel")
        c.wait("session_done", session=sid2)
        self.assertFalse(self.discovering())

    def test_pads_connected_at_start_hold_nothing(self):
        # couchmix-bt restarted (a deploy) with the pairing screen open and
        # a pad connected long ago: its check runs, but it holds nothing.
        self.pad_with_no_input(connected=True)
        self.pad_nodes()
        self.start_manager("--input-wait", "3", "--silent-wait", "1.0", "--settle", "5")
        c = self.client
        t = time.monotonic()
        sid = c.cmd("pair_start", multi=True)["session"]["id"]
        self.send_events("event5")
        c.wait("discovering", on=True, session=sid, timeout=2)
        self.assertLess(time.monotonic() - t, 1.0)
        wait_until(self.talking, timeout=3, what="it talking")
        self.assertEqual(self.logged("hold") + self.logged("bursts_held"), [])
        c.cmd("pair_cancel")
        c.wait("session_done", session=sid)

    # ── a gamepad's link supervision timeout ──
    FAKE_LSTO = """#!/usr/bin/env python3
# couchmix-lsto as the tests have it: records its arguments, and answers as
# lsto-mode.json says (fail this many times with this error, then work).
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "lsto-calls.jsonl"), "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
try:
    mode = json.load(open(os.path.join(here, "lsto-mode.json")))
except OSError:
    mode = {}
calls = sum(1 for _ in open(os.path.join(here, "lsto-calls.jsonl")))
address, slots = sys.argv[3], int(sys.argv[4])
if calls <= mode.get("fail", 0):
    print(json.dumps({"ok": False, "address": address, "error": mode.get("error", "not_connected"),
                      "detail": "x"}))
    sys.exit(1)
print(json.dumps({"ok": True, "address": address, "adapter": sys.argv[2], "handle": 12, "role": "central",
                  "was": 32000, "slots": slots, "ms": slots * 0.625}))
"""

    def fake_lsto(self, **mode):
        path = os.path.join(self.tmp, "couchmix-lsto")
        with open(path, "w") as f:
            f.write(self.FAKE_LSTO)
        os.chmod(path, 0o755)
        with open(os.path.join(self.tmp, "lsto-mode.json"), "w") as f:
            json.dump(mode, f)
        return path

    def lsto_calls(self):
        try:
            with open(os.path.join(self.tmp, "lsto-calls.jsonl")) as f:
                return [json.loads(line) for line in f]
        except FileNotFoundError:
            return []

    def test_a_pads_link_drops_after_5_s_of_silence_not_20(self):
        """Once it connects, its link supervision timeout is 5 s (8000
        slots of 0.625 ms), set by the helper on hci0, logged with what it
        was, and listed in status until the pad goes."""
        self.add_paired_pad(self.PAD)
        self.start_manager("--link-timeout", "5", "--lsto-helper", self.fake_lsto())
        self.bluez.ConnectDevice("hci0", self.PAD)
        self.client.wait("connected", address=self.PAD)
        rec = self.wait_logged("link_timeout", address=self.PAD)
        self.assertEqual({k: rec[k] for k in ("ok", "ms", "was_ms", "want_ms", "handle", "role", "tries")},
                         {"ok": True, "ms": 5000.0, "was_ms": 20000.0, "want_ms": 5000.0, "handle": 12,
                          "role": "central", "tries": 1})
        self.assertEqual(self.lsto_calls(), [["-i", "hci0", self.PAD, "8000"]])
        self.assertEqual(self.client.cmd("status")["link_timeouts"], {self.PAD: 5000.0})
        self.bluez.DisconnectDevice("hci0", self.PAD)
        self.client.wait("disconnected", address=self.PAD)
        self.assertEqual(self.client.cmd("status")["link_timeouts"], {})
        # Each connection gets it: the controller forgets it with the link.
        self.bluez.ConnectDevice("hci0", self.PAD)
        wait_until(lambda: len(self.lsto_calls()) == 2, what="the second connection's")

    def test_pads_connected_at_start_get_it_too(self):
        self.add_paired_pad(self.PAD, connected=True)
        self.start_manager("--link-timeout", "4", "--lsto-helper", self.fake_lsto())
        self.wait_logged("link_timeout", address=self.PAD, ok=True)
        self.assertEqual(self.lsto_calls(), [["-i", "hci0", self.PAD, "6400"]])

    def test_a_timeout_out_of_the_helpers_range_is_brought_into_it(self):
        """The helper writes 1 s to 40.9 s: under a second a pad's own
        stalls would drop it."""
        self.add_paired_pad(self.PAD, connected=True)
        self.start_manager("--link-timeout", "0.2", "--lsto-helper", self.fake_lsto())
        self.wait_logged("link_timeout", address=self.PAD, ok=True)
        self.assertEqual(self.lsto_calls(), [["-i", "hci0", self.PAD, "1600"]])

    def test_a_link_the_kernel_hasnt_got_yet_is_tried_again(self):
        self.add_paired_pad(self.PAD)
        self.start_manager("--link-timeout", "5", "--lsto-helper", self.fake_lsto(fail=2))
        self.bluez.ConnectDevice("hci0", self.PAD)
        rec = self.wait_logged("link_timeout", address=self.PAD)
        self.assertEqual((rec["ok"], rec["tries"]), (True, 3))

    def test_what_went_wrong_is_logged(self):
        """The Pi as the link's peripheral (only the central may set it),
        or no helper at all: logged, and nothing else changes."""
        self.add_paired_pad(self.PAD)
        self.start_manager("--link-timeout", "5", "--lsto-helper", self.fake_lsto(fail=9, error="not_central"))
        self.bluez.ConnectDevice("hci0", self.PAD)
        rec = self.wait_logged("link_timeout", address=self.PAD)
        self.assertEqual((rec["ok"], rec["error"], rec["tries"]), (False, "not_central", 1))
        self.assertEqual(self.client.cmd("status")["link_timeouts"], {})
        self.mgr.stop()
        self.client.close()
        self.start_manager("--link-timeout", "5", "--lsto-helper", os.path.join(self.tmp, "nowhere"))
        rec = self.wait_logged("link_timeout", address=self.PAD, after=rec["t"])
        self.assertEqual((rec["ok"], rec["error"]), (False, "no_helper"))

    def test_only_gamepads_and_not_read_only_or_off(self):
        self.add_paired_pad("DC:2C:26:00:00:02", icon="input-keyboard", cls=KEYBOARD_CLASS)
        helper = self.fake_lsto()
        self.start_manager("--link-timeout", "5", "--lsto-helper", helper)
        self.bluez.ConnectDevice("hci0", "DC:2C:26:00:00:02")
        self.client.wait("connected", address="DC:2C:26:00:00:02")
        time.sleep(0.5)
        self.assertEqual(self.lsto_calls(), [], "a keyboard")
        self.mgr.stop()
        self.client.close()
        self.add_paired_pad(self.PAD, connected=True)
        for flags in (("--link-timeout", "0"), ("--read-only",)):
            self.start_manager("--link-timeout", "5", "--lsto-helper", helper, *flags)
            time.sleep(0.5)
            self.assertEqual(self.lsto_calls(), [], flags)
            self.mgr.stop()
            self.client.close()
        self.mgr = self.client = None

    def test_a_keyboard_connecting_holds_nothing(self):
        self.add_paired_pad("DC:2C:26:00:00:02", icon="input-keyboard", cls=KEYBOARD_CLASS)
        sid = self.start_multi("--settle", "5", "--burst-on", "0.5", "--burst-off", "0.3")
        c = self.client
        self.bluez.ConnectDevice("hci0", "DC:2C:26:00:00:02")
        c.wait("discovering", on=False, session=sid, timeout=2)
        c.wait("discovering", on=True, session=sid, timeout=2)
        self.assertEqual(self.logged("hold"), [])
        c.cmd("pair_cancel")
        c.wait("session_done", session=sid)


class InputNodesOf(unittest.TestCase):
    """Which input nodes are a Bluetooth pad's, read from sysfs."""

    def setUp(self):
        sys.path.insert(0, HERE)
        import couchmix_bt
        self.of = couchmix_bt.input_nodes_of
        self.root = tempfile.mkdtemp(prefix="sysinput-")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def node(self, name, uniq, uevent=None):
        os.makedirs(os.path.join(self.root, name, "device"))
        with open(os.path.join(self.root, name, "uniq"), "w") as f:
            f.write(uniq + "\n")
        if uevent is not None:
            with open(os.path.join(self.root, name, "device", "uevent"), "w") as f:
                f.write(uevent)

    def test_matches_uniq_or_hid_uniq_whatever_the_case(self):
        self.node("input0", "")
        self.node("input29", "E4:17:D8:C5:97:08", "HID_UNIQ=e4:17:d8:c5:97:08\n")
        self.node("input31", "", "HID_ID=0005:0000054C:000005C4\nHID_UNIQ=1c:a0:b8:00:00:01\n")
        self.node("mice", "")
        self.assertEqual([n["input"] for n in self.of("e4:17:d8:c5:97:08", self.root)], ["input29"])
        self.assertEqual([n["input"] for n in self.of("1C:A0:B8:00:00:01", self.root)], ["input31"])
        self.assertEqual(self.of("E4:17:D8:00:00:01", self.root), [])

    def test_no_sysfs_is_an_error_not_none(self):
        with self.assertRaises(OSError):
            self.of("E4:17:D8:C5:97:08", os.path.join(self.root, "missing"))

    def test_all_of_a_pads_nodes_and_which_is_its_motion_sensor(self):
        import couchmix_bt
        self.node("input29", "E4:17:D8:C5:97:08", "HID_UNIQ=e4:17:d8:c5:97:08\n")
        self.node("input30", "E4:17:D8:C5:97:08", "HID_UNIQ=e4:17:d8:c5:97:08\n")
        self.node("input0", "")
        os.makedirs(os.path.join(self.root, "input29", "event6"))
        os.makedirs(os.path.join(self.root, "input30", "event5"))
        os.makedirs(os.path.join(self.root, "input29", "js0"))
        for name, props in (("input29", "0"), ("input30", "40"), ("input0", "0")):
            with open(os.path.join(self.root, name, "properties"), "w") as f:
                f.write(props + "\n")
        self.assertEqual(couchmix_bt.input_nodes_of("e4:17:d8:c5:97:08", self.root), [
            {"input": "input29", "event": "event6", "sensor": False},
            {"input": "input30", "event": "event5", "sensor": True}])
        self.assertEqual(couchmix_bt.input_nodes_of("E4:17:D8:00:00:01", self.root), [])
        # A node whose event node isn't there yet, and no properties file.
        self.node("input31", "", "HID_UNIQ=1c:a0:b8:00:00:01\n")
        self.assertEqual(couchmix_bt.input_nodes_of("1C:A0:B8:00:00:01", self.root),
                         [{"input": "input31", "event": None, "sensor": False}])


class FakeBackendTest(unittest.TestCase):
    """The fake backend the launcher is built against on the Mac."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmbt-")
        self.mgr = ManagerProcess(self.tmp, "fake", ["--connect-delay", "0.1"])
        self.client = Client(self.mgr.sock)

    def tearDown(self):
        self.client.close()
        self.mgr.stop()
        if os.environ.get("CMBT_VERBOSE"):
            with open(self.mgr.log_path) as f:
                print(f.read())
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_pair_forget_and_fake_events(self):
        c = self.client
        status = wait_until(lambda: c.cmd("status"))
        self.assertEqual((status["backend"], status["adapter"]["pairable"]), ("fake", True))
        self.assertEqual([p["address"] for p in c.cmd("list")["pads"]], ["E4:17:D8:00:00:01"])

        self.assertTrue(c.cmd("pair_start")["ok"])
        c.wait("found", verdict="not_gamepad")
        new = c.wait("found", verdict="candidate")["address"]
        c.wait("paired", address=new)
        c.wait("connected", address=new)
        self.assertEqual(c.wait("session_done")["result"], "paired")
        self.assertEqual(len(c.cmd("list")["pads"]), 2)

        self.assertTrue(c.cmd("fake", op="disconnect", address=new)["ok"])
        c.wait("disconnected", address=new)
        self.assertTrue(c.cmd("fake", op="connect", address=new)["ok"])
        c.wait("connected", address=new)
        self.assertTrue(c.cmd("forget", address=new)["ok"])
        c.wait("forgotten", address=new, reason="forget")
        c.cmd("fake", op="unplug", address="E4:17:D8:00:00:01")
        c.wait("forgotten", address="E4:17:D8:00:00:01", reason="unpaired")

        c.cmd("fake", op="authorize", address="1C:A0:B8:00:00:01")
        p = c.wait("prompt", request="authorize_service")
        c.cmd("answer", id=p["id"], accept=True)
        c.wait("connected", address="1C:A0:B8:00:00:01")
        ds4 = [p for p in c.cmd("list")["pads"] if p["address"] == "1C:A0:B8:00:00:01"]
        self.assertTrue(ds4[0]["trusted"])

    def test_fake_audio_scan_pick_and_saved_device_commands(self):
        c = self.client
        self.assertTrue(c.cmd("fake", op="advertise", address=EARBUDS, icon="audio-headphones",
                              name="Earbuds", after=0.1)["ok"])
        self.assertTrue(c.cmd("audio_scan_start")["ok"])
        c.wait("found", address=EARBUDS, kind="audio", verdict="audio_candidate")
        self.assertTrue(c.cmd("pair_device", address=EARBUDS)["ok"])
        c.wait("connected", address=EARBUDS, kind="audio")
        listed = c.cmd("list")
        self.assertEqual([p["address"] for p in listed["pads"]], ["E4:17:D8:00:00:01"])
        self.assertEqual([p["address"] for p in listed["audio"]], [EARBUDS])
        for cmd, event in (("disconnect", "disconnected"), ("connect", "connected"), ("forget", "forgotten")):
            self.assertTrue(c.cmd(cmd, address=EARBUDS)["ok"])
            c.wait(event, address=EARBUDS, kind="audio")
        self.assertEqual(c.cmd("list")["audio"], [])

    def test_fake_pair_failure(self):
        c = self.client
        c.cmd("fake", op="advertise", address="E4:17:D8:00:09:01", after=0.2,
              pair_error="org.bluez.Error.AuthenticationFailed")
        c.cmd("pair_start")
        failed = c.wait("failed")
        self.assertEqual((failed["reason"], failed["error"]), ("pair_failed", "org.bluez.Error.AuthenticationFailed"))
        self.assertEqual(c.wait("session_done")["result"], "pair_failed")

    def test_multi_session(self):
        """The pairing screen in the sim: the fake's own pad (the player's,
        put in pairing mode as the screen opened) and two more advertised
        while it's open all pair; one that fails doesn't end it."""
        c = self.client
        sid = c.cmd("pair_start", multi=True)["session"]["id"]
        own = c.wait("paired", session=sid, timeout=8)["address"]
        c.cmd("fake", op="advertise", address="E4:17:D8:00:07:01", after=0.2)
        c.cmd("fake", op="advertise", address="E4:17:D8:00:07:02", after=0.4,
              pair_error="org.bluez.Error.AuthenticationFailed")
        c.cmd("fake", op="advertise", address="E4:17:D8:00:07:03", after=0.6)
        c.wait("connected", address="E4:17:D8:00:07:01", timeout=8)
        c.wait("failed", session=sid, address="E4:17:D8:00:07:02", timeout=8)
        c.wait("connected", address="E4:17:D8:00:07:03", timeout=8)
        time.sleep(2.5)  # it stays open, and the fake offers no more pads of its own
        self.assertEqual(c.all("session_done"), [])
        c.cmd("pair_cancel")
        done = c.wait("session_done", session=sid)
        self.assertEqual(done["paired"], [own, "E4:17:D8:00:07:01", "E4:17:D8:00:07:03"])
        self.assertFalse(c.cmd("status")["adapter"]["discovering"])

    def test_multi_pair_liven_restores_fast_bursts_and_retries(self):
        """pair_liven ends a long idle rest immediately, restores fast bursts,
        and clears per-pad failure counts so a pad that failed three times can
        pair again."""
        c = self.client
        self.assertFalse(c.cmd("pair_liven")["ok"], "refused with no session")
        addr = "E4:17:D8:00:08:01"
        # Use a fast retry-after manager for this test.
        c.close()
        self.mgr.stop()
        self.mgr = ManagerProcess(self.tmp, "fake", ["--connect-delay", "0.05", "--retry-after", "0.05",
                                                     "--settle", "0"])
        self.client = c = Client(self.mgr.sock)
        c.cmd("fake", op="advertise", address=addr, after=0.05,
              pair_error="org.bluez.Error.AuthenticationTimeout")
        r = c.cmd("pair_start", multi=True, burst_on=0.5, burst_off=0.2,
                  idle_on=0.2, idle_off=20.0, fast_for=1.5)
        self.assertTrue(r["ok"], r)
        sid = r["session"]["id"]
        for n in range(1, 4):
            wait_until(lambda: len(c.all("failed", address=addr)) >= n, timeout=5, what=f"try {n}")
            if n < 3:
                time.sleep(0.1)  # past retry_after
                c.cmd("fake", op="advertise", address=addr, after=0.05,
                      pair_error="org.bluez.Error.AuthenticationTimeout")
        wait_until(lambda: (s := c.cmd("status")["session"]) and not s["fast"] and s["state"] == "resting",
                   timeout=8, what="idle rest")
        # Re-advertise the same pad without pair_error: stuck in a 20 s rest
        # and locked out by MULTI_TRIES until pair_liven arrives.
        c.cmd("fake", op="advertise", address=addr, after=0.05)
        with c.cond:
            c.cursor = len(c.events)
        t = time.monotonic()
        lr = c.cmd("pair_liven")
        self.assertTrue(lr["ok"], lr)
        self.assertTrue(lr["session"]["fast"])
        c.wait("discovering", on=True, session=sid, timeout=2)
        self.assertLess(time.monotonic() - t, 1.5, "idle rest ended immediately")
        c.wait("connected", address=addr, timeout=5)
        c.cmd("pair_cancel")
        self.assertEqual(c.wait("session_done", session=sid)["result"], "canceled")
        self.assertFalse(c.cmd("pair_liven")["ok"], "refused after cancel")

    def test_socket_permissions_and_cleanup_on_stop(self):
        import stat
        wait_until(lambda: self.client.cmd("status"))
        self.assertEqual(stat.S_IMODE(os.stat(self.mgr.sock).st_mode), 0o600)
        self.client.close()
        self.mgr.stop()
        self.assertFalse(os.path.exists(self.mgr.sock))


class FakeStaleTest(unittest.TestCase):
    """The hands-on case in the sim's fake backend: its own pad, bonded and
    connected, put in pairing mode drops its key."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmbt-")
        self.mgr = ManagerProcess(self.tmp, "fake", ["--connect-delay", "0.1"])
        self.client = Client(self.mgr.sock)

    def tearDown(self):
        self.client.close()
        self.mgr.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_bonded_pad_whose_key_no_longer_works_is_paired_fresh(self):
        c = self.client
        pad = "E4:17:D8:00:00:01"
        wait_until(lambda: c.cmd("status"))
        sid = c.cmd("pair_start", multi=True)["session"]["id"]
        own = c.wait("paired", session=sid, timeout=8)["address"]  # the fake's own new pad first
        c.wait("connected", address=own, timeout=8)
        self.assertTrue(c.cmd("fake", op="stale", address=pad)["ok"])
        c.wait("disconnected", address=pad)
        c.wait("forgotten", address=pad, reason="repair", timeout=20)
        c.wait("connected", address=pad, timeout=30)
        self.assertEqual(c.all("failed"), [])
        listed = {p["address"]: p for p in c.cmd("list")["pads"]}
        self.assertTrue(listed[pad]["connected"] and listed[pad]["paired"])
        c.cmd("pair_cancel")
        self.assertEqual(c.wait("session_done", session=sid)["paired"], [own, pad])


class LogFile(unittest.TestCase):
    def test_bt_events_jsonl_rotates_by_size(self):
        sys.path.insert(0, HERE)
        import couchmix_bt
        tmp = tempfile.mkdtemp(prefix="logrot-")
        path = os.path.join(tmp, "bt-events.jsonl")
        log = couchmix_bt.EventLog(path, max_bytes=600)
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
        log = couchmix_bt.EventLog(path, max_bytes=600)
        log.write_line(json.dumps({"t": 100, "kind": "x", "pad": "p" * 400}) + "\n")
        log.close()
        self.assertLessEqual(os.path.getsize(path), 600)

    def test_a_stalled_card_doesnt_hold_the_loop(self):
        """The Pi's SD card held one append for 3 to 9.5 s under a big
        synced write: the event loop that logs goes on regardless."""
        sys.path.insert(0, HERE)
        import couchmix_bt
        tmp = tempfile.mkdtemp(prefix="logstall-")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "bt-events.jsonl")
        log = couchmix_bt.EventLog(path)
        card = threading.Event()
        real = log.append
        log.append = lambda line: (card.wait(5), real(line))
        t = time.monotonic()
        for i in range(50):
            log.write("rssi", n=i)
        self.assertLess(time.monotonic() - t, 0.5, "write waited for the card")
        card.set()
        log.flush()
        with open(path) as f:
            self.assertEqual([json.loads(line)["n"] for line in f], list(range(50)))
        log.close()


class AdapterEnvFallback(unittest.TestCase):
    def test_couchmix_bt_adapter_env_is_used_unless_overridden_on_cli(self):
        sys.path.insert(0, HERE)
        import couchmix_bt

        self.assertIsNone(couchmix_bt.parse_args([], environ={}).adapter)
        self.assertIsNone(couchmix_bt.parse_args([], environ={"COUCHMIX_BT_ADAPTER": "  "}).adapter)
        self.assertEqual(couchmix_bt.parse_args([], environ={"COUCHMIX_BT_ADAPTER": "hci1"}).adapter, "hci1")
        self.assertEqual(
            couchmix_bt.parse_args(["--adapter", "hci0"], environ={"COUCHMIX_BT_ADAPTER": "hci1"}).adapter,
            "hci0",
        )
        self.assertIsNone(
            couchmix_bt.parse_args(["--adapter", ""], environ={"COUCHMIX_BT_ADAPTER": "hci1"}).adapter
        )
        fake = couchmix_bt.FakeBackend(couchmix_bt.parse_args([], environ={"COUCHMIX_BT_ADAPTER": "hci1"}))
        self.assertEqual(fake.adapter_path, "/org/bluez/hci1")


class ValidationAndSocketTest(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, HERE)
        import couchmix_bt
        self.bt = couchmix_bt
        self.tmp = tempfile.mkdtemp(prefix="cmbt-val-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def make_manager(self, extra_argv=()):
        args = self.bt.parse_args([
            "--backend", "fake",
            "--socket", os.path.join(self.tmp, "bt.sock"),
            "--results", self.tmp,
            "--input-wait", "0",
            "--settle", "0",
            "--link-timeout", "0",
            *extra_argv,
        ], environ={})
        backend = self.bt.FakeBackend(args)
        mgr = self.bt.Manager(args, backend)
        self.addCleanup(mgr.events.close)
        return mgr, backend

    def test_tv_gate_refuses_audio_but_keeps_controller_pairing(self):
        import asyncio
        from pathlib import Path
        from unittest.mock import patch

        async def check(enabled):
            mgr, backend = self.make_manager()
            self.assertIs(mgr.audio_enabled, enabled)
            if enabled:
                return
            await backend.start(mgr)
            backend.add(dict(Address=EARBUDS, Icon="audio-headphones", Paired=True, Trusted=True))
            for cmd in ("audio_scan_start", "pair_device", "connect", "disconnect"):
                reply = await mgr.handle({"cmd": cmd, "address": EARBUDS})
                self.assertEqual(reply, {"ok": False, "error": "Bluetooth audio disabled"})
            self.assertIsNone(mgr.session)
            self.assertTrue((await mgr.handle({"cmd": "pair_start", "multi": True}))["ok"])
            mgr.session.cancel()
            await mgr.session.task
            await backend.stop()

        # Use the production loader with only its reads of root-owned files
        # replaced. An unusable device.json must never turn audio on.
        system = str(Path(HERE).resolve().parents[1] / "system")
        with patch.object(sys, "path", [system, *sys.path]), patch.object(self.bt.FakeBackend, "name", "bluez"):
            from couchmix_system import device
            for board, enabled in (("pi5", False), ("odin2portal", True)):
                profile = device.profile_for(board)
                profile["audio"].pop("bluetooth")  # schema 1 before Bluetooth playback
                with self.subTest(profile=board), patch.object(device, "trusted_text", return_value=json.dumps(profile)):
                    asyncio.run(check(enabled))
                release = [FileNotFoundError(), f"BOARD={board}\n"]
                with self.subTest(release=board), patch.object(device, "trusted_text", side_effect=release):
                    asyncio.run(check(enabled))
            for bad in ("{}", OSError("dangling symlink")):
                with self.subTest(invalid=bad), patch.object(device, "trusted_text", side_effect=[bad]):
                    asyncio.run(check(False))
            with patch.dict(sys.modules, {"device_profile": None}):
                asyncio.run(check(False))

    def test_audio_device_kind_from_sink_uuid_icon_or_output_class(self):
        def kind(**props):
            return self.bt.Device("/device", props).kind

        self.assertEqual(kind(Icon="input-gaming", UUIDs=[A2DP_SINK]), "gamepad")
        self.assertEqual(kind(UUIDs=[A2DP_SINK.upper()]), "audio")
        self.assertEqual(kind(UUIDs=["0000110a-0000-1000-8000-00805f9b34fb"]), "other")
        for icon in ("audio-headphones", "audio-headset", "audio-speakers", "audio-card"):
            self.assertEqual(kind(Icon=icon), "audio", icon)
        for minor in (1, 2, 5, 6, 7, 8, 10):
            self.assertEqual(kind(Class=0x240400 | minor << 2), "audio", minor)
        for cls in (0x240410, 0x5a020c, KEYBOARD_CLASS, 0):
            self.assertEqual(kind(Class=cls), "other", cls)

    def test_start_session_rejects_non_finite_and_invalid_windows_rssi_and_bursts(self):
        import asyncio

        async def check():
            mgr, backend = self.make_manager()
            await backend.start(mgr)
            bad_numbers = (float("nan"), float("inf"), float("-inf"), True, False, "5")

            # scan seconds
            for bad in (*bad_numbers, 0, -1):
                resp = await mgr.handle({"cmd": "scan", "seconds": bad})
                self.assertFalse(resp["ok"], f"scan seconds={bad!r}")
                self.assertIn("seconds", resp["error"])

            # single pair_start timeout
            for bad in (*bad_numbers, 0, -1):
                resp = await mgr.handle({"cmd": "pair_start", "timeout": bad})
                self.assertFalse(resp["ok"], f"pair_start timeout={bad!r}")
                self.assertIn("timeout", resp["error"])

            # rssi_min on both single and multi sessions
            for multi in (False, True):
                for bad in bad_numbers:
                    resp = await mgr.handle({"cmd": "pair_start", "multi": multi, "rssi_min": bad})
                    self.assertFalse(resp["ok"], f"multi={multi} rssi_min={bad!r}")
                    self.assertIn("rssi_min", resp["error"])

            # multi burst parameters
            for key in ("burst_on", "idle_on"):
                for bad in (*bad_numbers, 0, -0.5):
                    resp = await mgr.handle({"cmd": "pair_start", "multi": True, key: bad})
                    self.assertFalse(resp["ok"], f"multi {key}={bad!r}")
                    self.assertIn("burst_on", resp["error"])
            for key in ("burst_off", "idle_off", "fast_for"):
                for bad in (*bad_numbers, -0.5):
                    resp = await mgr.handle({"cmd": "pair_start", "multi": True, key: bad})
                    self.assertFalse(resp["ok"], f"multi {key}={bad!r}")
                    self.assertIn("burst_off", resp["error"])

            # non-multi pair_start ignores caller burst_* fields consistently
            for val in (0, "bad", float("nan")):
                resp = await mgr.handle({"cmd": "pair_start", "timeout": 0.2, "burst_on": val})
                self.assertTrue(resp["ok"], f"single pair_start burst_on={val!r}: {resp}")
                await mgr.handle({"cmd": "pair_cancel"})
                await asyncio.wait([mgr.session.task], timeout=2) if mgr.session and mgr.session.task else None
                while mgr.session is not None:
                    await asyncio.sleep(0.01)

            await backend.stop()

        asyncio.run(check())

    def test_disconnect_pad_and_disconnect_pads(self):
        import asyncio

        async def check():
            mgr, backend = self.make_manager(["--settle", "5"])
            mgr.audio_enabled = False  # works on TV consoles without BT audio
            await backend.start(mgr)
            pad1 = "E4:17:D8:00:00:01"
            pad2 = "E4:17:D8:00:00:02"
            backend.add({"Address": pad2, "Name": "Pro Controller 2", "Icon": "input-gaming",
                         "Class": 0x002508, "Paired": True, "Bonded": True, "Trusted": True,
                         "Connected": True})
            backend.add({"Address": EARBUDS, "Name": "Earbuds", "Icon": "audio-headphones",
                         "Paired": True, "Bonded": True, "Trusted": True, "Connected": True})

            # Rejects audio devices and unknown addresses.
            self.assertFalse((await mgr.handle({"cmd": "disconnect_pad", "address": EARBUDS}))["ok"])
            self.assertFalse((await mgr.handle({"cmd": "disconnect_pad", "address": "00:11:22:33:44:55"}))["ok"])

            # Disconnects one gamepad cleanly without setting expect_back or holding discovery.
            mgr.hold(backend.devices[pad1], "connected", 5.0)
            mgr.expect_back.add(pad1)
            r = await mgr.handle({"cmd": "disconnect_pad", "address": pad1.lower()})
            self.assertEqual(r, {"ok": True, "address": pad1, "disconnected": True})
            self.assertFalse(backend.devices[pad1].connected)
            self.assertNotIn(pad1, mgr.expect_back)
            self.assertNotIn(pad1, mgr.holds)

            # Disconnecting an already-disconnected gamepad is idempotent and succeeds.
            r2 = await mgr.handle({"cmd": "disconnect_pad", "address": pad1})
            self.assertEqual(r2, {"ok": True, "address": pad1, "disconnected": False})

            # disconnect_pads disconnects remaining connected gamepads but leaves audio alone.
            r_all = await mgr.handle({"cmd": "disconnect_pads"})
            self.assertEqual(r_all, {"ok": True, "disconnected": [pad2]})
            self.assertFalse(backend.devices[pad2].connected)
            self.assertTrue(backend.devices[EARBUDS].connected)
            self.assertEqual(mgr.expect_back, set())
            self.assertEqual(mgr.holds, {})

            # Read-only mode refuses both commands.
            mgr.args.read_only = True
            self.assertEqual(await mgr.handle({"cmd": "disconnect_pad", "address": pad1}),
                             {"ok": False, "error": "read-only"})
            self.assertEqual(await mgr.handle({"cmd": "disconnect_pads"}),
                             {"ok": False, "error": "read-only"})

            await backend.stop()

        asyncio.run(check())

        # Non-finite CLI burst default is also rejected cleanly.
        async def check_cli_nan():
            mgr, backend = self.make_manager(["--burst-on", "nan"])
            await backend.start(mgr)
            resp = await mgr.handle({"cmd": "pair_start", "timeout": 0.5})
            self.assertFalse(resp["ok"])
            self.assertIn("burst_on", resp["error"])
            await backend.stop()

        asyncio.run(check_cli_nan())

    def test_on_client_handles_limit_overrun_cleanly(self):
        import asyncio

        class DummyWriter:
            def __init__(self):
                self.buf = []
                self.closed = False

            def is_closing(self):
                return self.closed

            def write(self, data):
                self.buf.append(data)

            def close(self):
                self.closed = True

        async def check():
            mgr, backend = self.make_manager()
            await backend.start(mgr)

            # 1. Real StreamReader with small limit fed an oversized line without newline:
            #    StreamReader.readline() converts LimitOverrunError -> ValueError internally;
            #    verify client is closed cleanly, owned multi session is canceled, and no error is logged.
            reader = asyncio.StreamReader(limit=64)
            writer = DummyWriter()
            task = asyncio.create_task(mgr.on_client(reader, writer))
            reader.feed_data(b'{"cmd": "pair_start", "multi": true}\n')
            await asyncio.sleep(0.05)
            self.assertIsNotNone(mgr.session)
            session_task = mgr.session.task
            reader.feed_data(b"x" * 256)
            reader.feed_eof()
            await asyncio.wait_for(task, timeout=2.0)
            self.assertTrue(writer.closed)
            self.assertNotIn(writer, mgr.clients)
            await asyncio.wait_for(session_task, timeout=2.0)
            self.assertIsNone(mgr.session)

            # 2. Direct LimitOverrunError from reader.readline() is also caught without traceback/error log.
            class OverrunReader:
                async def readline(self):
                    raise asyncio.LimitOverrunError("Separator is not found", 128)

            writer2 = DummyWriter()
            await asyncio.wait_for(mgr.on_client(OverrunReader(), writer2), timeout=2.0)
            self.assertTrue(writer2.closed)
            self.assertNotIn(writer2, mgr.clients)

            await asyncio.get_running_loop().run_in_executor(None, mgr.events.flush)
            with open(os.path.join(self.tmp, "bt-events.jsonl")) as f:
                errors = [json.loads(line) for line in f if json.loads(line).get("kind") == "error"]
            self.assertEqual(errors, [])
            await backend.stop()

        asyncio.run(check())

    def test_runtime_dir_and_socket_permissions_and_unlink(self):
        import asyncio
        import signal
        import stat

        uid = os.getuid()
        run_user = os.path.join(self.tmp, "run-user")
        cand = os.path.join(run_user, str(uid))
        os.makedirs(cand, mode=0o700)

        self.assertEqual(self.bt.runtime_dir({"XDG_RUNTIME_DIR": "/custom/rt"}, uid=uid, run_user_dir=run_user),
                         "/custom/rt")
        self.assertEqual(self.bt.runtime_dir({}, uid=uid, run_user_dir=run_user), cand)
        self.assertEqual(self.bt.runtime_dir({"XDG_RUNTIME_DIR": ""}, uid=uid, run_user_dir=run_user), cand)
        self.assertEqual(self.bt.runtime_dir({}, uid=uid + 1, run_user_dir=run_user), "/tmp")

        link_run = os.path.join(self.tmp, "run-link")
        os.makedirs(link_run)
        os.symlink(cand, os.path.join(link_run, str(uid)))
        self.assertEqual(self.bt.runtime_dir({}, uid=uid, run_user_dir=link_run), "/tmp")

        # Verify Manager.run() sets 0o600 on the socket and unlinks it on shutdown.
        sock_dir = tempfile.mkdtemp(prefix="cmbt-s-", dir="/tmp")
        self.addCleanup(shutil.rmtree, sock_dir, True)
        sock_path = os.path.join(sock_dir, "bt.sock")

        async def check_run():
            args = self.bt.parse_args([
                "--backend", "fake",
                "--socket", sock_path,
                "--results", self.tmp,
                "--input-wait", "0",
                "--settle", "0",
                "--link-timeout", "0",
            ], environ={})
            backend = self.bt.FakeBackend(args)
            mgr = self.bt.Manager(args, backend)
            try:
                run_task = asyncio.create_task(mgr.run())
                for _ in range(100):
                    if os.path.exists(sock_path):
                        break
                    await asyncio.sleep(0.01)
                self.assertTrue(os.path.exists(sock_path))
                self.assertEqual(stat.S_IMODE(os.stat(sock_path).st_mode), 0o600)
                os.kill(os.getpid(), signal.SIGTERM)
                code = await asyncio.wait_for(run_task, timeout=3.0)
                self.assertEqual(code, 0)
                self.assertFalse(os.path.exists(sock_path))
            finally:
                mgr.events.close()

        asyncio.run(check_run())


if __name__ == "__main__":
    unittest.main()
