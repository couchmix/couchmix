#!/usr/bin/env python3
"""couchmix-dev find: the consoles on this network, from their always-on
_couchmix._tcp mDNS record. The answers come from a pretend responder on
127.0.0.1 that answers one-shot queries the way avahi does, with whatever
TXT a test gives it; the real avahi is system/sim/devmode/run.py's, in
Docker. Covers the DNS encoding, browse() hearing everyone who answers
(and saying when two machines answer as one console), what find makes of
the answers (each console's next step; link-local addresses and hostile
TXT dropped), the unicast queries to remembered consoles, the sweep when
multicast finds nothing, and the errors sending had.

  python3 -m unittest discover -s dev/tests -p test_find.py -v
"""

import base64
import contextlib
import errno
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import socket
import struct
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
TOOL = os.path.join(REPO, "dev", "couchmix-dev")

loader = importlib.machinery.SourceFileLoader("couchmix_dev_find", TOOL)
spec = importlib.util.spec_from_loader("couchmix_dev_find", loader)
cd = importlib.util.module_from_spec(spec)
loader.exec_module(cd)
from cli_common import NAME_MAX

ID = "21a43c32dcb2"


def ed_key(seed, comment=""):
    """An OpenSSH ed25519 public key line, from seed: the shape a real one
    has (its type, then 32 bytes), which is all couchmix-dev reads."""
    lp = lambda b: len(b).to_bytes(4, "big") + b  # noqa: E731
    blob = lp(b"ssh-ed25519") + lp(hashlib.sha256(seed.encode()).digest())
    return ("ssh-ed25519 " + base64.b64encode(blob).decode() + (" " + comment if comment else "")).strip()


HOST_KEY = ed_key("the console", "root@couchmix")


def name(n):
    return cd.dns_name(n)


def rr(owner, rtype, rdata, compressed_owner=None):
    return (compressed_owner or name(owner)) + struct.pack("!HHIH", rtype, 0x8001, 120, len(rdata)) + rdata


def txt_rdata(items):
    return b"".join(bytes([len(x)]) + x for x in (i.encode() if isinstance(i, str) else i for i in items))


def console(cid=ID, state="dev", host="couchmix.local", addr="192.168.1.40", port=7979, name=None, txt=None,
            aaaa=()):
    """One console as Responder answers for it: txt replaces the TXT."""
    return {"name": name or f"Couchmix {cid[:4]}", "host": host, "addr": addr, "port": port, "aaaa": list(aaaa),
            "txt": txt if txt is not None else ["txtvers=1", f"id={cid}", f"state={state}"]}


class Responder:
    """A pretend mDNS responder on 127.0.0.1: consoles (console()), answered
    as avahi answers a one-shot query: the PTR with the SRV, TXT and A (and
    AAAA) in the additional records, or with only_ptr, the PTR alone (the
    querier asks for the rest). Silent until mute_until (time.monotonic())."""

    def __init__(self, consoles, only_ptr=False, mute_until=0.0):
        self.consoles, self.only_ptr = consoles, only_ptr
        self.mute_until = mute_until
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s.bind(("127.0.0.1", 0))
        self.addr = self.s.getsockname()
        self.port = self.addr[1]
        self.questions = []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                data, peer = self.s.recvfrom(9000)
            except OSError:
                return
            qid, _, qd = struct.unpack("!HHH", data[:6])
            i, qs = 12, []
            for _ in range(qd):
                n, i = cd.dns_read_name(data, i)
                qs.append((n.lower(), struct.unpack("!H", data[i:i + 2])[0]))
                i += 4
            self.questions.append(qs)
            if time.monotonic() < self.mute_until:
                continue
            answers, extra = [], []
            for n, t in qs:
                for c in self.consoles:
                    inst = f"{c['name']}.{cd.SERVICE}"
                    srv = rr(inst, 33, struct.pack("!HHH", 0, 0, c["port"]) + name(c["host"]))
                    txt = rr(inst, 16, txt_rdata(c["txt"]))
                    a = [rr(c["host"], 1, socket.inet_aton(c["addr"]))] if c["addr"] else []
                    a += [rr(c["host"], 28, socket.inet_pton(socket.AF_INET6, x)) for x in c["aaaa"]]
                    if t == 12 and n == cd.SERVICE.lower():
                        # The PTR's owner by a pointer to the question's name.
                        answers.append(rr(None, 12, name(inst), compressed_owner=b"\xc0\x0c"))
                        if not self.only_ptr:
                            extra += [srv, txt] + a
                    elif t == 33 and n == inst.lower():
                        answers.append(srv)
                    elif t == 1 and n == c["host"].lower():
                        answers += a
            if answers:
                q = data[12:i]
                self.s.sendto(struct.pack("!HHHHHH", qid, 0x8400, qd, len(answers), 0, len(extra)) + q
                              + b"".join(answers + extra), peer)

    def close(self):
        self.s.close()


def relay(case, *responders):
    """An address whose queries reach every responder, as multicast does,
    and whose answers come back from each."""
    r = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    r.bind(("127.0.0.1", 0))
    case.addCleanup(r.close)

    def fan():
        while True:
            try:
                data, peer = r.recvfrom(9000)
            except OSError:
                return
            for x in responders:
                fwd = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                fwd.bind(("127.0.0.1", 0))
                fwd.settimeout(0.5)
                fwd.sendto(data, x.addr)
                try:
                    resp, _ = fwd.recvfrom(9000)
                    r.sendto(resp, peer)
                except socket.timeout:
                    pass
                fwd.close()
    threading.Thread(target=fan, daemon=True).start()
    return r.getsockname()


def silent(case):
    """An address nothing answers at."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    case.addCleanup(s.close)
    return s.getsockname()


class State(unittest.TestCase):
    """A test with its own couchmix-dev state directory."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="couchmix-dev-find-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": os.path.join(self.tmp, "config")})
        env.start()
        self.addCleanup(env.stop)
        self.state = os.path.join(self.tmp, "config", "couchmix-dev")

    def remember(self, cid=ID, addrs=("127.0.0.40",), default=True, name="Couchmix 21a4"):
        store = cd.load_consoles()
        store["consoles"][cid] = {"name": name, "user": "couchmix", "addrs": list(addrs), "port": 7979,
                                  "key": os.path.join(self.tmp, "id_ed25519"), "paired_at": 1}
        if default:
            store["default"] = cid
        cd.save_consoles(store)
        cd.pin(cid, HOST_KEY.rsplit(" ", 1)[0])

    def net(self, dest, port=None, sweep=()):
        """Multicast to dest, unicast to port (else nothing there), the
        sweep's list, no interfaces of this machine's: nothing is sent
        past loopback."""
        for k, v in (("MDNS", dest), ("MDNS_PORT", port or silent(self)[1]), ("local_ipv4s", lambda: []),
                     ("sweep_hosts", lambda: list(sweep))):
            p = mock.patch.object(cd, k, v)
            p.start()
            self.addCleanup(p.stop)

    def find(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cd.main(["find", "--seconds", "0.5", *args])
            except SystemExit as e:
                rc = e.code
        return rc or 0, out.getvalue(), err.getvalue()

    def find_json(self, *args):
        rc, out, err = self.find("--json", *args)
        return rc, json.loads(out)


class Dns(unittest.TestCase):
    def test_a_query(self):
        q = cd.dns_query(0x1234, [(cd.SERVICE, 12)])
        self.assertEqual(q[:12], bytes.fromhex("123400000001000000000000"))
        self.assertEqual(q[12:], b"\x09_couchmix\x04_tcp\x05local\x00\x00\x0c\x00\x01")

    def test_garbage_is_nothing(self):
        for junk in (b"", b"\x00" * 11, os.urandom(40), b"\x12\x34\x84\x00\x00\x00\x00\x01\x00\x00\x00\x00\xc0\x0c"):
            self.assertIsInstance(cd.dns_records(junk), list)

    def test_browse_conflicts_and_random_qids_without_network(self):
        inst = f"Couchmix 21a4.{cd.SERVICE}"

        def pkt(ip):
            ans = [
                rr(cd.SERVICE, 12, name(inst)),
                rr(inst, 33, struct.pack("!HHH", 0, 0, 7979) + name("couchmix.local")),
                rr(inst, 16, txt_rdata(["txtvers=1", f"id={ID}", "state=dev"])),
                rr("couchmix.local", 1, socket.inet_aton(ip)),
            ]
            return struct.pack("!HHHHHH", 1, 0x8400, 0, len(ans), 0, 0) + b"".join(ans)

        sent, ifs = [], []
        replies = [(pkt("10.0.0.66"), ("10.0.0.66", 5353)), (pkt("10.0.0.7"), ("10.0.0.7", 5353))]

        class FakeUDP:
            def setsockopt(self, level, opt, value):
                if opt == socket.IP_MULTICAST_IF:
                    ifs.append(socket.inet_ntoa(value))
            def bind(self, *a): pass
            def settimeout(self, *a): pass
            def close(self): pass
            def sendto(self, data, dest):
                sent.append((struct.unpack("!H", data[:2])[0], dest))
            def recvfrom(self, _n):
                if replies:
                    return replies.pop(0)
                time.sleep(0.02)
                raise socket.timeout

        with mock.patch.object(cd.socket, "socket", return_value=FakeUDP()):
            found = cd.browse(seconds=0.15, ifaces=["192.168.1.5", "10.0.0.5"])
            replies.extend([(pkt("10.0.0.66"), ("10.0.0.66", 5353))])
            cd.browse(seconds=0.5)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["conflict"], [("10.0.0.66", 7979), ("10.0.0.7", 7979)])
        self.assertEqual(found[0]["name"], "Couchmix 21a4", "the instance's own case, for showing")
        # Out of each of this machine's addresses, to the mDNS group.
        self.assertEqual(ifs[:2], ["192.168.1.5", "10.0.0.5"])
        self.assertEqual([d for _, d in sent[:2]], [cd.MDNS, cd.MDNS])
        qids = [q for q, _ in sent]
        self.assertTrue(all(q != 0 for q in qids), qids)
        self.assertGreater(len(set(qids)), 1, qids)

    def test_one_console_in_one_answer(self):
        r = Responder([console(addr="192.168.1.40")])
        self.addCleanup(r.close)
        found = cd.browse(seconds=1.0, dest=r.addr)
        self.assertEqual(found, [{"name": "Couchmix 21a4", "host": "couchmix.local", "port": 7979,
                                  "addrs": ["192.168.1.40"], "peers": ["127.0.0.1"],
                                  "txt": {"txtvers": "1", "id": ID, "state": "dev"}}])
        self.assertEqual(len(r.questions), 1, "everything in the first answer: no more asked")

    def test_not_only_the_first_to_answer(self):
        """Anything on the network can answer: browse hears them all, and
        two machines giving one name different places is said."""
        first = Responder([console(host="spoof.local", addr="10.0.0.66")])
        second = Responder([console(addr="10.0.0.7")])
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        found = cd.browse(seconds=0.8, dest=relay(self, first, second))
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["conflict"], [("couchmix.local", 7979), ("spoof.local", 7979)])

    def test_conflicting_ipv4_a_records_for_same_srv_target_flagged(self):
        first = Responder([console(addr="10.0.0.66")])
        second = Responder([console(addr="10.0.0.7")])
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        found = cd.browse(seconds=0.8, dest=relay(self, first, second))
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["conflict"], [("10.0.0.66", 7979), ("10.0.0.7", 7979)])

    def test_query_ids_are_randomized(self):
        qids = []
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", 0))
        self.addCleanup(s.close)

        def collect():
            while True:
                try:
                    data, _ = s.recvfrom(9000)
                except OSError:
                    return
                if len(data) >= 2:
                    qids.append(struct.unpack("!H", data[:2])[0])
        threading.Thread(target=collect, daemon=True).start()
        cd.browse(seconds=0.6, dest=s.getsockname())
        cd.browse(seconds=0.6, dest=s.getsockname())
        self.assertGreaterEqual(len(qids), 4)
        self.assertTrue(all(q != 0 for q in qids), qids)
        self.assertGreater(len(set(qids)), 1, qids)

    def test_the_rest_asked_for(self):
        r = Responder([console(host="den.local", addr="10.0.0.7")], only_ptr=True)
        self.addCleanup(r.close)
        found = cd.browse(seconds=1.5, dest=r.addr)
        self.assertEqual([(f["host"], f["addrs"], f["port"]) for f in found], [("den.local", ["10.0.0.7"], 7979)])
        asked = [t for qs in r.questions for _, t in qs]
        self.assertIn(33, asked)
        self.assertIn(1, asked)

    def test_the_rest_asked_of_a_console_found_by_unicast(self):
        """A console a unicast query found is asked for the rest itself:
        the mDNS group may not reach it."""
        r = Responder([console(host="den.local", addr="10.0.0.7")], only_ptr=True)
        self.addCleanup(r.close)
        found = cd.browse(seconds=1.5, dest=None, sweep=[r.addr])
        self.assertEqual([(f["host"], f["addrs"]) for f in found], [("den.local", ["10.0.0.7"])])

    def test_nobody(self):
        r = Responder([])
        self.addCleanup(r.close)
        t0 = time.monotonic()
        self.assertEqual(cd.browse(seconds=0.5, dest=r.addr), [])
        self.assertLess(time.monotonic() - t0, 1.0)


class Find(State):
    def test_each_consoles_next_step(self):
        ids = ["aaaaaaaaaaaa", "bbbbbbbbbbbb", "cccccccccccc", "dddddddddddd"]
        r = Responder([console(ids[0], "dev", host="a.local", addr="192.168.1.10"),
                       console(ids[1], "off", host="b.local", addr="192.168.1.11"),
                       console(ids[2], "setup", host="c.local", addr="192.168.1.12"),
                       console(ids[3], "dev", host="d.local", addr="192.168.1.13")])
        self.addCleanup(r.close)
        self.net(r.addr)
        self.remember(ids[3], addrs=["127.0.0.13"])
        rc, out = self.find_json()
        self.assertEqual(rc, 0)
        self.assertEqual(out["tried"], ["multicast", "unicast"])
        self.assertEqual(out["errors"], [])
        got = {c["id"]: c for c in out["consoles"]}
        self.assertEqual({i: got[i]["next"] for i in ids},
                         {ids[0]: "pair", ids[1]: "turn_on_developer_mode", ids[2]: "finish_setup",
                          ids[3]: "ready"})
        self.assertEqual(got[ids[3]], {"id": ids[3], "name": "Couchmix dddd", "host": "d.local",
                                       "addrs": ["192.168.1.13"], "port": 7979, "state": "dev", "paired": True,
                                       "default": True, "conflict": False, "next": "ready"})
        self.assertFalse(got[ids[0]]["paired"] or got[ids[0]]["default"])

    def test_paired_needs_the_pin_too(self):
        r = Responder([console()])
        self.addCleanup(r.close)
        self.net(r.addr)
        self.remember()
        cd.unpin(ID)
        _, out = self.find_json()
        self.assertEqual((out["consoles"][0]["paired"], out["consoles"][0]["next"]), (False, "pair"))

    def test_one_id_from_two_places_is_verify(self):
        """Two instances, one id, different SRV targets: one of them isn't
        the console, and find says to check rather than pair."""
        r = Responder([console(name="Couchmix 21a4", host="couchmix.local", addr="192.168.1.40"),
                       console(name="Couchmix totally", host="evil.local", addr="192.168.1.66")])
        self.addCleanup(r.close)
        self.net(r.addr)
        rc, out = self.find_json()
        self.assertEqual(rc, 0)
        self.assertEqual(len(out["consoles"]), 1)
        c = out["consoles"][0]
        self.assertEqual((c["conflict"], c["next"]), (True, "verify"))
        self.assertIn("Settings > About", out["hint"])

    def test_two_machines_one_instance_is_verify(self):
        first = Responder([console(addr="10.0.0.66")])
        second = Responder([console(addr="10.0.0.7")])
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        self.net(relay(self, first, second))
        _, out = self.find_json()
        self.assertEqual([c["next"] for c in out["consoles"]], ["verify"])

    def test_link_local_dropped(self):
        r = Responder([console(addr="192.168.1.40", aaaa=["fe80::1", "2001:db8::5", "ff02::1"])])
        self.addCleanup(r.close)
        self.net(r.addr)
        _, out = self.find_json()
        self.assertEqual(out["consoles"][0]["addrs"], ["192.168.1.40", "2001:db8::5"])

    def test_hostile_answers_dropped(self):
        """TXT that isn't a console's, and names or hosts that aren't
        names, are dropped; a name with escapes in it is cleaned."""
        r = Responder([
            console("111111111111", txt=["txtvers=2", "id=111111111111", "state=dev"], host="a.local"),
            console("222222222222", txt=["txtvers=1", "id=22222222222Z", "state=dev"], host="b.local"),
            console("333333333333", txt=["txtvers=1", "id=333333333333", "state=root"], host="c.local"),
            console("444444444444", txt=["txtvers=1", "id=444444444444"], host="d.local"),
            console("555555555555", host="-oProxyCommand=x.local"),
            console("666666666666", txt=["txtvers=1", "id=666666666666", "state=dev", "user=root; rm -rf /"],
                    name="Couchmix \x1b[2J‮hello", host="f.local"),
            console("777777777777", txt=["txtvers=1", "id=777777777777777", "state=dev"], host="g.local"),
        ])
        self.addCleanup(r.close)
        self.net(r.addr)
        rc, out = self.find_json()
        self.assertEqual(rc, 0)
        self.assertEqual([c["id"] for c in out["consoles"]], ["666666666666"])
        c = out["consoles"][0]
        self.assertEqual(c["name"], "Couchmix [2Jhello")
        self.assertNotIn("user", c)

    def test_each_console_keeps_its_validated_host(self):
        found = [{"host": host, "port": 7979,
                  "txt": {"txtvers": "1", "id": str(i) * 12, "state": "dev"}}
                 for i, host in enumerate(["one.local", "two.local", "invalid..local"], 1)]
        consoles = cd.consoles_from(found, {"consoles": {}, "default": None}, {})
        self.assertEqual([c["host"] for c in consoles], ["one.local", "two.local"])

    def test_names_are_cleaned_and_capped(self):
        self.assertEqual(cd.clean_text("  a\tb\nc\x00\u200bd  "), "abcd")
        self.assertEqual(len(cd.clean_text("x" * 500)), NAME_MAX)
        self.assertEqual(len(cd.clean_text("x" * 500, 40)), 40)

    def test_remembered_consoles_are_asked_by_unicast(self):
        """A network that drops multicast: the console is asked at the
        address it had."""
        r = Responder([console(addr="127.0.0.1")])
        self.addCleanup(r.close)
        self.net(silent(self), port=r.port, sweep=["127.0.0.9"])
        self.remember(addrs=["127.0.0.1"])
        rc, out = self.find_json()
        self.assertEqual(rc, 0, out)
        self.assertEqual(out["tried"], ["multicast", "unicast"], "found without a sweep")
        self.assertEqual(out["consoles"][0]["next"], "ready")

    def test_the_sweep_when_multicast_finds_nothing(self):
        r = Responder([console(addr="127.0.0.1")])
        self.addCleanup(r.close)
        self.net(silent(self), port=r.port, sweep=["127.0.0.2", "127.0.0.1", "127.0.0.3"])
        rc, out = self.find_json()
        self.assertEqual(rc, 0, out)
        self.assertEqual(out["tried"], ["multicast", "sweep"])
        self.assertEqual([c["id"] for c in out["consoles"]], [ID])
        self.assertEqual(out["consoles"][0]["next"], "pair")
        self.assertEqual(r.questions[0], [(cd.SERVICE, 12)])

    def test_a_console_looked_for_is_swept_for(self):
        """Looked for by its id (a paired console gone from its address):
        the sweep runs when others answer but it doesn't."""
        other = Responder([console("eeeeeeeeeeee", host="e.local", addr="127.0.0.1")])
        mine = Responder([console(addr="127.0.0.1")])
        self.addCleanup(other.close)
        self.addCleanup(mine.close)
        self.net(other.addr, port=mine.port, sweep=["127.0.0.1"])
        consoles, tried, _ = cd.discover(seconds=0.5, want=ID)
        self.assertEqual(tried, ["multicast", "sweep"])
        self.assertEqual(sorted(c["id"] for c in consoles), sorted(["eeeeeeeeeeee", ID]))
        consoles, tried, _ = cd.discover(seconds=0.5)
        self.assertEqual(tried, ["multicast"], "anything answering is enough for find")

    def test_host_and_subnet(self):
        r = Responder([console(addr="127.0.0.1")])
        self.addCleanup(r.close)
        self.net(silent(self), port=r.port)
        rc, out = self.find_json("--host", "127.0.0.1")
        self.assertEqual((rc, out["tried"]), (0, ["multicast", "unicast"]))
        rc, out = self.find_json("--subnet", "127.0.0.0/30")
        self.assertEqual((rc, out["tried"]), (0, ["multicast", "sweep"]))
        rc, _, err = self.find("--subnet", "10.0.0.0/8")
        self.assertEqual(rc, 1)
        self.assertIn("at most", err)

    def test_nobody_answered(self):
        self.net(silent(self), sweep=[])
        rc, out = self.find_json()
        self.assertEqual(rc, 1)
        self.assertEqual(out["consoles"], [])
        self.assertTrue(out["hint"].startswith("Nobody answered"), out["hint"])
        rc, text, err = self.find()
        self.assertEqual(rc, 1)
        self.assertIn("Nobody answered", err)

    def test_couldnt_send_isnt_nobody_answered(self):
        """macOS's Local Network privacy refuses a send with EHOSTUNREACH:
        that's said, with what to do, not taken for an empty network."""
        class Refused:
            def setsockopt(self, *a): pass
            def bind(self, *a): pass
            def settimeout(self, *a): pass
            def close(self): pass
            def sendto(self, data, dest):
                raise OSError(errno.EHOSTUNREACH, "No route to host")
            def recvfrom(self, _n):
                time.sleep(0.02)
                raise socket.timeout
        self.net(("224.0.0.251", 5353), sweep=["192.168.1.2", "192.168.1.3"])
        with mock.patch.object(cd.socket, "socket", side_effect=lambda *a, **k: Refused()):
            rc, out = self.find_json()
        self.assertEqual(rc, 1)
        self.assertEqual(out["tried"], ["multicast", "sweep"])
        self.assertTrue(out["hint"].startswith("Couldn't send"), out["hint"])
        self.assertIn("Local Network", out["hint"])
        by = {e["via"]: e for e in out["errors"]}
        self.assertEqual(by["multicast"]["errno"], "EHOSTUNREACH")
        self.assertEqual(by["sweep"]["count"], 2, "none of the sweep got out: said")

    def test_a_sweeps_dead_addresses_arent_errors(self):
        r = Responder([])
        self.addCleanup(r.close)
        report = cd.new_report()
        report["sent"]["sweep"] = 200
        report["errors"].append(("sweep", "192.168.1.9", errno.EHOSTUNREACH, "No route to host"))
        report["errors"].append(("multicast", "224.0.0.251", errno.EPERM, "Operation not permitted"))
        errs = cd.send_errors(report)
        self.assertEqual([(e["via"], e["errno"]) for e in errs], [("multicast", "EPERM")])
        self.assertIn("sandbox", errs[0]["hint"])

    def test_wait_asks_again_until_something_answers(self):
        r = Responder([console(addr="127.0.0.1")], mute_until=time.monotonic() + 1.2)
        self.addCleanup(r.close)
        self.net(r.addr, sweep=[])
        t0 = time.monotonic()
        rc, out = self.find_json("--wait", "10")
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(out["consoles"]), 1)
        self.assertLess(time.monotonic() - t0, 5.0)

    def test_wait_is_for_the_default_console(self):
        other = console("eeeeeeeeeeee", host="e.local", addr="127.0.0.1")
        r = Responder([other])
        self.addCleanup(r.close)
        self.net(r.addr, sweep=[])
        self.remember(addrs=["127.0.0.21"])
        t0 = time.monotonic()
        rc, out = self.find_json("--wait", "1.2")
        self.assertGreaterEqual(time.monotonic() - t0, 1.0, "kept asking for the default one")
        self.assertEqual([c["id"] for c in out["consoles"]], ["eeeeeeeeeeee"])

    def test_a_paired_console_seen_somewhere_new_is_remembered_there(self):
        r = Responder([console(addr="192.168.1.77")])
        self.addCleanup(r.close)
        self.net(r.addr)
        self.remember(addrs=["127.0.0.40"])
        self.find_json()
        self.assertEqual(cd.load_consoles()["consoles"][ID]["addrs"], ["192.168.1.77", "127.0.0.40"])

    def test_what_a_person_reads(self):
        r = Responder([console()])
        self.addCleanup(r.close)
        self.net(r.addr)
        rc, out, _ = self.find()
        self.assertEqual(rc, 0)
        self.assertIn(f"Couchmix 21a4  id {ID}  192.168.1.40 (couchmix.local)  dev", out)
        self.assertIn(f"pair with it: couchmix-dev pair --console {ID}", out)


if __name__ == "__main__":
    unittest.main()
