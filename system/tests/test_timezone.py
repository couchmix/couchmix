#!/usr/bin/env python3
"""The time zone (timezone.py): tzdata's zones as the
picker lists them, the zone in use read from /etc/localtime, the look-up
(one GET to GeoJS, its answer's time zone and nothing else of it), and the
flow against a pretend timedated and look-up: looked up once online on a
console never chosen, never on one set up from a computer (no marker),
only one of the picker's zones taken, tried again later when it fails but
LOOKS times at most, a restart neither hurrying nor forgetting that, an
answer timedated refused set again without asking again, how the zone was
set kept, and the household's choice, which ends the looking for good.
Then the same over couchmix-system's socket. Standard library only:

  python3 -m unittest tests.test_timezone      (from system/)

The polkit rule that lets the console's user set it, against the real
timedated, is checked on the image itself (image/test-firstboot.sh).
"""

import http.server
import json
import os
import shutil
import ssl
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

from couchmix_system import timezone as tz  # noqa: E402

# tzdata's, cut down: Debian's zone.tab and iso3166.tab lines as they are.
ZONE_TAB = """# tzdb timezone descriptions (deprecated version)
#
#codes\tcoordinates\tTZ\tcomments
AR\t-3436-05827\tAmerica/Argentina/Buenos_Aires\tBuenos Aires (BA, CF)
GB\t+513030-0000731\tEurope/London
JP\t+353916+1394441\tAsia/Tokyo
NL\t+5222+00454\tEurope/Amsterdam
US\t+404251-0740023\tAmerica/New_York\tEastern (most areas)
US\t+411745-0863730\tAmerica/Indiana/Knox\tCentral - IN (Starke)
US\t+340308-1181434\tAmerica/Los_Angeles\tPacific
IN\t+2232+08822\tAsia/Kolkata
IO\t-0720+07225\tIndian/Chagos
"""
ISO = """#country-
#code\tname of country, territory, area, or subdivision
AR\tArgentina
GB\tBritain (UK)
IN\tIndia
IO\tBritish Indian Ocean Territory
JP\tJapan
NL\tNetherlands
US\tUnited States
"""
ZONES = ["America/Argentina/Buenos_Aires", "Europe/London", "Asia/Tokyo", "Europe/Amsterdam", "America/New_York",
         "America/Indiana/Knox", "America/Los_Angeles", "Asia/Kolkata", "Indian/Chagos", "Etc/UTC", "Factory"]


def geojs(zone="America/Los_Angeles", **more):
    """GeoJS's answer for an address (get.geojs.io/v1/ip/geo.json), as it
    sends it: where the address is thought to be, the zone among it."""
    d = {"organization_name": "Example ISP", "region": "California", "accuracy": 20, "asn": 64500,
         "organization": "AS64500 Example ISP", "timezone": zone, "longitude": "-122.4194", "country_code3": "USA",
         "area_code": "0", "ip": "203.0.113.7", "city": "Somewhere Town", "country": "United States",
         "continent_code": "NA", "country_code": "US", "latitude": "37.7749"}
    d.update(more)
    return json.dumps(d)


def zoneinfo(tmp):
    """A zoneinfo directory: these zones' files (only their TZif magic),
    zone.tab and iso3166.tab."""
    root = os.path.join(tmp, "zoneinfo")
    for z in ZONES:
        os.makedirs(os.path.join(root, os.path.dirname(z)), exist_ok=True)
        with open(os.path.join(root, z), "wb") as f:
            f.write(b"TZif2" + b"\0" * 40)
    with open(os.path.join(root, "zone.tab"), "w") as f:
        f.write(ZONE_TAB)
    with open(os.path.join(root, "iso3166.tab"), "w") as f:
        f.write(ISO)
    with open(os.path.join(root, "not-a-zone"), "w") as f:
        f.write("hello")
    # tzdata's links that aren't zones (trixie's): one out to /etc/localtime
    # (here, tmp's), one in to New York.
    os.symlink(os.path.join(tmp, "localtime"), os.path.join(root, "localtime"))
    os.symlink("America/New_York", os.path.join(root, "posixrules"))
    os.symlink("Etc/UTC", os.path.join(root, "UTC"))
    return root


class Timedated:
    """timedatectl set-timezone, as timedated does it: /etc/localtime (here
    tmp's) pointed at the zone's file; or refused, as polkit refuses."""

    def __init__(self, tmp, root, zone="Europe/London"):
        self.localtime, self.root = os.path.join(tmp, "localtime"), root
        self.point(zone)
        self.calls = []
        self.deny = False

    def point(self, zone):
        if os.path.lexists(self.localtime):
            os.remove(self.localtime)
        os.symlink(os.path.join(self.root, zone), self.localtime)

    def run(self, args, **kw):
        self.calls.append(list(args))
        if os.path.basename(args[0]) != "timedatectl":
            raise FileNotFoundError(args[0])
        if self.deny:
            return subprocess.CompletedProcess(args, 1, "", "Failed to set time zone: Access denied\n")
        self.point(args[-1])
        return subprocess.CompletedProcess(args, 0, "", "")


class Parsing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tz-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root = zoneinfo(self.tmp)

    def test_the_pickers_zones(self):
        countries = {c: tz.NAMES.get(c, n) for c, n in tz.iso3166(ISO).items()}
        zones = tz.zone_tab(ZONE_TAB, countries)
        self.assertEqual(zones, [
            ("America/Argentina/Buenos_Aires", "Americas", "Buenos Aires", "Argentina"),
            ("America/Indiana/Knox", "Americas", "Knox, Indiana", "United States"),
            ("America/Los_Angeles", "Americas", "Los Angeles", "United States"),
            ("America/New_York", "Americas", "New York", "United States"),
            ("Asia/Kolkata", "Asia", "Kolkata", "India"),
            ("Asia/Tokyo", "Asia", "Tokyo", "Japan"),
            ("Europe/Amsterdam", "Europe", "Amsterdam", "Netherlands"),
            ("Europe/London", "Europe", "London", "United Kingdom"),
            ("Indian/Chagos", "Indian Ocean", "Chagos", "British Indian Ocean Territory")])

    def test_debians_own_tables(self):
        """The real zone.tab, where there is one: every zone named once,
        each under a region, none a bare name."""
        if not os.path.exists("/usr/share/zoneinfo/zone.tab"):
            self.skipTest("no tzdata here")
        t = tz.TimeZone(None, lambda *a, **k: None, zoneinfo="/usr/share/zoneinfo")
        zones = t.list()
        self.assertGreater(len(zones), 300)
        self.assertEqual(len({z[0] for z in zones}), len(zones))
        self.assertTrue(all(z[1] and z[2] for z in zones))
        self.assertIn(("America/Los_Angeles", "Americas", "Los Angeles", "United States"), zones)
        self.assertIn(("Europe/London", "Europe", "London", "United Kingdom"), zones)

    def test_a_zone_this_console_has(self):
        Timedated(self.tmp, self.root)  # tmp's /etc/localtime, at London
        for good in ("Europe/London", "America/Argentina/Buenos_Aires", "Etc/UTC"):
            self.assertTrue(tz.zone_ok(good, self.root), good)
        for bad in ("Mars/Olympus", "../../etc/passwd", "Europe/../../x", "/etc/passwd", "not-a-zone", "", None,
                    "Europe/London\n", "<html>", "Europe/London; rm", "posix/Europe/London", 42,
                    '{"error": true, "reason": "RateLimited"}', "localtime"):
            self.assertFalse(tz.zone_ok(bad, self.root), repr(bad))

    def test_only_the_pickers_zones(self):
        """An answer counts only if it's one of the picker's zones: not
        tzdata's "localtime" (set, it would point /etc/localtime at itself),
        "Factory", "posixrules", UTC or Etc's."""
        Timedated(self.tmp, self.root)
        t = tz.TimeZone(None, lambda *a, **k: None, zoneinfo=self.root)
        self.assertTrue(t.known("America/Los_Angeles"))
        for bad in ("localtime", "Factory", "posixrules", "UTC", "Etc/UTC", "Mars/Olympus", None, 42):
            self.assertFalse(t.known(bad), repr(bad))

    def test_what_an_answer_says(self):
        self.assertEqual(tz.said_zone(geojs()), "America/Los_Angeles")
        self.assertEqual(tz.said_zone(geojs(" Asia/Tokyo ")), "Asia/Tokyo")
        for none in (geojs(None), json.dumps({"ip": "203.0.113.7"}), "[1, 2]", "{not json", '{"timezone": 7}', None,
                     "Europe/London", '"Europe/London"'):
            self.assertIsNone(tz.said_zone(none), repr(none))

    def test_the_zone_in_use(self):
        td = Timedated(self.tmp, self.root, "America/Los_Angeles")
        t = tz.TimeZone(td.run, lambda *a, **k: None, localtime=td.localtime, zoneinfo=self.root)
        self.assertEqual(t.read(), "America/Los_Angeles")
        self.assertEqual(tz.zone_of_link("../usr/share/zoneinfo/Europe/London"), "Europe/London")
        self.assertEqual(tz.zone_of_link("/usr/share/zoneinfo/Etc/UTC"), "Etc/UTC")
        self.assertIsNone(tz.zone_of_link("/somewhere/else"))
        td.point("Etc/UTC")
        t.start()
        self.addCleanup(t.stop)
        self.assertEqual({k: t.wire()[k] for k in ("zone", "region", "city", "country")},
                         {"zone": "Etc/UTC", "region": "", "city": "UTC", "country": ""}, "in no region")
        os.remove(td.localtime)
        with open(td.localtime, "wb") as f:
            f.write(b"TZif2")  # a copy, not a link: not known
        self.assertIsNone(t.read())

    def test_the_lookup_is_https(self):
        self.assertTrue(tz.LOOKUP_URL.startswith("https://"), tz.LOOKUP_URL)

    def test_the_service(self):
        """GeoJS, whose terms allow a console's one request; not ipapi.co,
        whose keyless tier is a trial "not meant for use in production"."""
        self.assertEqual(tz.LOOKUP_URL, "https://get.geojs.io/v1/ip/geo.json")


class Server:
    """A look-up service on localhost: answers with body (and status), and
    keeps what each request sent."""

    def __init__(self, body=geojs().encode(), status=200, tls=None):
        self.body, self.status, self.seen = body, status, []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                n = int(self.headers.get("Content-Length") or 0)
                outer.seen.append({"method": "GET", "path": self.path, "headers": dict(self.headers),
                                   "body": self.rfile.read(n) if n else b""})
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(outer.body)

            def do_POST(self):
                outer.seen.append({"method": "POST"})
                self.send_response(405)
                self.end_headers()

            def log_message(self, *a):
                pass

        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), H)
        if tls:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(*tls)
            self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"{'https' if tls else 'http'}://127.0.0.1:{self.httpd.server_address[1]}/timezone/"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Lookup(unittest.TestCase):
    def test_one_get_and_nothing_else(self):
        """No User-Agent: nothing says a Couchmix console is asking."""
        s = Server()
        self.addCleanup(s.close)
        body, err = tz.lookup(s.url)
        self.assertIsNone(err)
        self.assertEqual(tz.said_zone(body), "America/Los_Angeles")
        self.assertEqual(len(s.seen), 1)
        req = s.seen[0]
        self.assertEqual((req["method"], req["path"], req["body"]), ("GET", "/timezone/", b""))
        self.assertEqual(sorted(k.lower() for k in req["headers"]), ["accept", "accept-encoding", "connection", "host"])
        self.assertEqual(req["headers"]["Accept-Encoding"], "identity")

    def test_a_refusal_or_no_answer(self):
        s = Server(b'{"error": true, "reason": "RateLimited"}', status=429)
        self.addCleanup(s.close)
        self.assertEqual(tz.lookup(s.url), (None, "http_429"))
        s.close()
        answer, err = tz.lookup(s.url, timeout=2)
        self.assertIsNone(answer)
        self.assertTrue(err)

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl to make a certificate")
    def test_a_certificate_nobody_signed_is_refused(self):
        """HTTPS checks the server's certificate against the system's: a
        network that answers in the service's place gets nowhere."""
        tmp = tempfile.mkdtemp(prefix="tz-tls-")
        self.addCleanup(shutil.rmtree, tmp)
        cert, key = os.path.join(tmp, "c.pem"), os.path.join(tmp, "k.pem")
        r = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert,
                            "-days", "1", "-subj", "/CN=127.0.0.1"], capture_output=True)
        if r.returncode != 0:
            self.skipTest("openssl couldn't make a certificate")
        s = Server(tls=(cert, key))
        self.addCleanup(s.close)
        answer, err = tz.lookup(s.url, timeout=5)
        self.assertIsNone(answer)
        self.assertIn("SSL", err)
        self.assertEqual(s.seen, [], "nothing asked of it")


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Flow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tz-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root = zoneinfo(self.tmp)
        self.td = Timedated(self.tmp, self.root)
        self.marker = os.path.join(self.tmp, "time-zone-auto")
        self.how_file = os.path.join(self.tmp, "time-zone.json")
        self.logs = []
        self.answers = []  # what the look-up says, in turn
        self.asked = 0
        self.is_online = True
        self.clock = Clock()

    def make(self, marked=True):
        """couchmix-system's TimeZone, started afresh: called again, a
        restart (the marker and the how-file as the last one left them)."""
        if marked:
            with open(self.marker, "w") as f:
                f.write("never chosen (couchmix-20261008-test): looked up once the console is online\n")
        t = tz.TimeZone(self.td.run, lambda kind, **f: self.logs.append((kind, f)), marker=self.marker,
                        online=lambda: self.is_online, localtime=self.td.localtime, zoneinfo=self.root,
                        fetch=self.fetch, clock=self.clock, how_file=self.how_file)
        self.addCleanup(t.stop)
        return t

    def restart(self, t):
        t.stop()
        return self.make(marked=False)

    def kept(self):
        with open(self.marker) as f:
            return json.load(f)

    def fetch(self):
        self.asked += 1
        return self.answers.pop(0) if self.answers else (None, "ConnectionRefusedError")

    def settle(self, t):
        """The thread's jobs done."""
        for _ in range(200):
            if t.jobs.empty() and not t.looking and t.wire()["busy"] is None:
                return t.wire()
            time.sleep(0.01)
        raise AssertionError(f"still busy: {t.wire()}")

    def test_looked_up_once_online(self):
        t = self.make()
        self.answers = [(geojs("America/Los_Angeles"), None)]
        self.is_online = False
        t.start()
        st = t.wire()
        self.assertEqual((st["zone"], st["city"], st["region"], st["country"], st["auto"]),
                         ("Europe/London", "London", "Europe", "United Kingdom", True))
        self.assertFalse(t.poke(), "offline: not looked up")
        self.assertEqual(self.asked, 0)
        self.is_online = True
        self.assertTrue(t.poke())
        st = self.settle(t)
        self.assertEqual((st["zone"], st["city"], st["auto"], st["how"], st["error"]),
                         ("America/Los_Angeles", "Los Angeles", False, "looked_up", None))
        self.assertEqual(self.td.calls, [["timedatectl", "--no-ask-password", "set-timezone", "America/Los_Angeles"]])
        self.assertFalse(os.path.exists(self.marker), "never looked up again, after a restart too")
        self.clock.t += 100000
        self.assertFalse(t.poke())
        self.assertEqual(self.asked, 1, "one request")
        logged = json.dumps(self.logs)
        for where in ("37.7749", "-122.4194", "Somewhere Town", "203.0.113.7", "Example ISP", "California"):
            self.assertNotIn(where, logged, "nothing of the answer but the zone")

    def test_never_on_a_console_set_up_from_a_computer(self):
        """setup.sh writes no marker: the dev Pi's America/Los_Angeles stays,
        online or not, and nothing is asked of anyone."""
        self.td.point("America/Los_Angeles")
        t = self.make(marked=False)
        self.answers = [(geojs("Asia/Tokyo"), None)]
        t.start()
        for _ in range(5):
            self.clock.t += 3600
            self.assertFalse(t.poke())
        time.sleep(0.05)
        st = t.wire()
        self.assertEqual((st["zone"], st["auto"], st["how"]), ("America/Los_Angeles", False, None))
        self.assertEqual((self.asked, self.td.calls), (0, []))

    def test_tried_again_later(self):
        t = self.make()
        self.answers = [(None, "ConnectionRefusedError"), (None, "http_429"), (geojs("Mars/Olympus"), None),
                        ("<html>", None), (geojs("Asia/Tokyo"), None)]
        t.start()
        waits = []
        for _ in range(4):
            self.assertTrue(t.poke())
            st = self.settle(t)
            self.assertEqual((st["zone"], st["auto"]), ("Europe/London", True), "nothing set")
            self.assertIn(st["error"], ("lookup_failed", "bad_answer"))
            self.assertFalse(t.poke(), "not straight away")
            wait = t.next_look - self.clock.t
            waits.append(wait)
            self.clock.t += wait - 1
            self.assertFalse(t.poke())
            self.clock.t += 1
        self.assertEqual(waits, [60.0, 300.0, 1800.0, 3600.0])
        self.assertTrue(t.poke())
        st = self.settle(t)
        self.assertEqual((st["zone"], st["how"], st["error"], st["auto"]), ("Asia/Tokyo", "looked_up", None, False))
        self.assertEqual(self.asked, 5, "one request each time")
        self.assertEqual(len(self.td.calls), 1, "only a zone is ever set")
        errors = [f["error"] for k, f in self.logs if k == "time_zone_look_failed"]
        self.assertEqual(errors, ["lookup_failed", "lookup_failed", "bad_answer", "bad_answer"])
        self.assertEqual([f.get("answer") for k, f in self.logs if k == "time_zone_look_failed"][2:],
                         ["Mars/Olympus", None], "only what it said the zone was")

    def test_not_for_ever(self):
        """A service that never answers is asked LOOKS times, no more:
        then never again, and Settings > System > Time zone is the way."""
        t = self.make()
        t.start()
        waits = []
        while t.poke():
            self.settle(t)
            if t.wire()["gave_up"]:
                break
            waits.append(t.next_look - self.clock.t)
            self.clock.t = t.next_look
        self.assertEqual(waits, [60.0, 300.0, 1800.0, 3600.0, 3600.0, 3600.0, 3600.0])
        self.assertEqual(self.asked, tz.LOOKS)
        for _ in range(48):
            self.clock.t += 3600
            self.assertFalse(t.poke())
        st = t.wire()
        self.assertEqual((st["zone"], st["auto"], st["gave_up"], st["error"]),
                         ("Europe/London", True, True, "lookup_failed"))
        self.assertEqual(self.asked, 8, "8 requests in all")
        t = self.restart(t)
        t.start()
        self.clock.t += 100000
        self.assertFalse(t.poke(), "after a restart too")
        self.assertTrue(t.wire()["gave_up"])
        self.assertEqual(self.asked, 8)
        self.assertTrue(t.choose("Asia/Tokyo")[0], "chosen in Settings instead")
        st = self.settle(t)
        self.assertEqual((st["zone"], st["auto"], st["gave_up"], st["how"]), ("Asia/Tokyo", False, False, "chosen"))

    def test_a_restart_neither_hurries_nor_forgets(self):
        """The failures are kept in the marker: couchmix-system starting
        again (a crash, a reboot) waits as the last failure said, and goes
        on counting."""
        t = self.make()
        t.start()
        t.poke()
        self.settle(t)
        self.clock.t += 60
        t.poke()
        self.settle(t)
        self.assertEqual(self.asked, 2)
        self.assertEqual(self.kept(), {"failures": 2, "error": "lookup_failed", "zone": None})
        for _ in range(5):  # restarts in a row, online all along
            t = self.restart(t)
            t.start()
            self.assertEqual(t.wire()["error"], "lookup_failed")
            self.assertFalse(t.poke(), "not straight away")
            self.clock.t += 10
        self.assertEqual(self.asked, 2, "no request for a restart")
        self.clock.t += 300
        self.answers = [(geojs("Asia/Tokyo"), None)]
        self.assertTrue(t.poke())
        st = self.settle(t)
        self.assertEqual((st["zone"], st["how"], st["auto"]), ("Asia/Tokyo", "looked_up", False))
        self.assertEqual(self.asked, 3)

    def test_how_its_set_after_a_restart(self):
        t = self.make()
        self.answers = [(geojs("America/Los_Angeles"), None)]
        t.start()
        t.poke()
        self.assertEqual(self.settle(t)["how"], "looked_up")
        t = self.restart(t)
        t.start()
        self.assertEqual((t.wire()["zone"], t.wire()["how"]), ("America/Los_Angeles", "looked_up"))
        self.assertTrue(t.choose("Asia/Tokyo")[0])
        self.settle(t)
        t = self.restart(t)
        t.start()
        self.assertEqual((t.wire()["zone"], t.wire()["how"]), ("Asia/Tokyo", "chosen"))
        self.td.point("Europe/Amsterdam")  # set by something else (sudo timedatectl, say)
        t = self.restart(t)
        t.start()
        self.assertEqual((t.wire()["zone"], t.wire()["how"]), ("Europe/Amsterdam", None), "not said of another")

    def test_only_one_of_the_pickers_zones(self):
        """tzdata's names that aren't the picker's zones are bad answers:
        "localtime" would point /etc/localtime at itself."""
        t = self.make()
        self.answers = [(geojs(z), None) for z in ("localtime", "Factory", "posixrules", "UTC", "Etc/UTC")]
        t.start()
        for _ in range(5):
            self.assertTrue(t.poke())
            st = self.settle(t)
            self.assertEqual((st["zone"], st["error"], st["auto"]), ("Europe/London", "bad_answer", True))
            self.clock.t = t.next_look
        self.assertEqual(self.td.calls, [], "nothing set")
        self.assertTrue(os.path.exists(self.marker))

    def test_timedated_saying_no(self):
        """The answer's kept, in the marker too, and only the setting is
        tried again: online or not, after a restart too, and never another
        request."""
        t = self.make()
        self.td.deny = True
        self.answers = [(geojs("Asia/Tokyo"), None), (geojs("Europe/Amsterdam"), None)]
        t.start()
        t.poke()
        st = self.settle(t)
        self.assertEqual((st["zone"], st["auto"], st["error"]), ("Europe/London", True, "denied"))
        self.assertTrue(os.path.exists(self.marker), "still never chosen")
        self.assertEqual(self.kept(), {"failures": 1, "error": "denied", "zone": "Asia/Tokyo"})
        self.is_online = False
        self.clock.t += 60
        self.assertTrue(t.poke(), "offline: nothing's asked of anyone")
        st = self.settle(t)
        self.assertEqual((st["zone"], st["error"]), ("Europe/London", "denied"))
        t = self.restart(t)
        t.start()
        self.td.deny = False
        self.assertTrue(t.poke(), "straight away after a restart: no request")
        st = self.settle(t)
        self.assertEqual((st["zone"], st["auto"], st["error"], st["how"]), ("Asia/Tokyo", False, None, "looked_up"))
        self.assertEqual(self.asked, 1, "one request")
        self.assertEqual([c[-1] for c in self.td.calls], ["Asia/Tokyo"] * 3)

    def test_the_households_choice(self):
        t = self.make()
        self.is_online = False
        t.start()
        self.assertEqual(t.choose("Mars/Olympus"), (False, "unknown_zone"))
        self.assertEqual(t.choose("Etc/UTC"), (False, "unknown_zone"), "only the picker's")
        self.assertEqual(t.choose(None), (False, "unknown_zone"))
        self.assertEqual(t.choose("America/Indiana/Knox"), (True, None))
        st = self.settle(t)
        self.assertEqual((st["zone"], st["city"], st["country"], st["how"], st["auto"]),
                         ("America/Indiana/Knox", "Knox, Indiana", "United States", "chosen", False))
        self.is_online = True
        self.answers = [(geojs("Asia/Tokyo"), None)]
        self.assertFalse(t.poke(), "chosen: never looked up")
        self.assertEqual(self.asked, 0)
        self.assertTrue(t.choose("Europe/Amsterdam")[0], "and chosen again whenever")
        self.assertEqual(self.settle(t)["zone"], "Europe/Amsterdam")

    def test_a_choice_made_while_the_look_is_out_stands(self):
        t = self.make()
        gate = threading.Event()

        def slow():
            gate.wait(5)
            self.asked += 1
            return geojs("Asia/Tokyo"), None
        t.fetch = slow
        t.start()
        self.assertTrue(t.poke())
        for _ in range(100):
            if t.wire()["busy"] == "looking":
                break
            time.sleep(0.01)
        self.assertTrue(t.choose("America/New_York")[0])
        os.remove(self.marker)  # as the choice will once it's its turn: the look sees it gone
        gate.set()
        st = self.settle(t)
        self.assertEqual((st["zone"], st["how"]), ("America/New_York", "chosen"))
        self.assertEqual([c[-1] for c in self.td.calls], ["America/New_York"], "the look's answer wasn't set")

    def test_no_timedatectl(self):
        t = self.make()
        t.timedatectl = "/nowhere/timedatectl-missing"

        def run(args, **kw):
            raise FileNotFoundError(args[0])
        t.run = run
        t.start()
        self.assertTrue(t.choose("Asia/Tokyo")[0])
        st = self.settle(t)
        self.assertEqual((st["zone"], st["error"], st["auto"]), ("Europe/London", "no_timedatectl", True))


class OverTheSocket(unittest.TestCase):
    """couchmix-system with the pretend timedated and look-up: online, the
    state says it's looked up; the picker's list; a choice."""

    def setUp(self):
        from test_service import FakeSupervisor, Lines
        from couchmix_system.service import Service
        from test_display import FakeRandr
        from test_sound import HDMI0, HDMI1, FakeAudio
        self.tmp = tempfile.mkdtemp(prefix="tz-svc-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        root = zoneinfo(self.tmp)
        self.td = Timedated(self.tmp, root)
        self.marker = os.path.join(self.tmp, "time-zone-auto")
        open(self.marker, "w").close()
        self.server = Server(geojs("America/New_York").encode())
        self.addCleanup(self.server.close)
        args = types.SimpleNamespace(
            listen=os.path.join(self.tmp, "system.sock"), socket=os.path.join(self.tmp, "sup.sock"),
            results=self.tmp, settings=os.path.join(self.tmp, "settings.json"), wlr_randr="wlr-randr",
            wlopm="wlopm", drm=os.path.join(self.tmp, "drm"), kernel_cmdline=os.path.join(self.tmp, "none"),
            power_dry_run=True, launcher_dir=self.tmp, console_dir=self.tmp, runner_stamp=os.path.join(self.tmp, "s"),
            nmcli="nmcli", boot_cmdline=os.path.join(self.tmp, "none"), iw="/nowhere/iw",
            devmode_keys=os.path.join(self.tmp, ".ssh", "authorized_keys"), devmode_groups=[],
            time_zone_marker=self.marker, localtime=self.td.localtime, zoneinfo=root, time_zone_url=self.server.url)
        self.sup = FakeSupervisor(args.socket)
        self.addCleanup(self.sup.close)
        self.svc = Service(args, randr=FakeRandr("samsung-4k30"), audio=FakeAudio([HDMI0, HDMI1]), run=self.td.run)
        self.svc.start()
        threading.Thread(target=self.loop, daemon=True).start()
        self.c = Lines(args.listen)
        self.addCleanup(self.close)

    def loop(self):
        while self.svc.running:
            self.svc.step(0.02)

    def close(self):
        self.c.close()
        self.svc.running = False
        time.sleep(0.05)
        self.svc.close()

    def test_looked_up_once_online_then_chosen(self):
        c = self.c
        st = c.wait(lambda m: m.get("event") == "system" and m["network"]["available"] is False, timeout=5)
        self.assertIsNotNone(st, "the network read once (no nmcli here)")
        self.assertEqual({k: st["time_zone"][k] for k in ("zone", "city", "auto", "how")},
                         {"zone": "Europe/London", "city": "London", "auto": True, "how": None})
        self.assertEqual(self.server.seen, [], "offline (no NetworkManager here): not looked up")
        self.svc.network.set(connectivity="full")  # as NetworkManager would say, on the network's thread
        st = c.state(lambda m: m["time_zone"]["how"] == "looked_up", timeout=5)
        self.assertEqual((st["time_zone"]["zone"], st["time_zone"]["city"], st["time_zone"]["country"],
                          st["time_zone"]["auto"]), ("America/New_York", "New York", "United States", False))
        self.assertEqual(len(self.server.seen), 1)
        r = c.call("time_zone")
        self.assertEqual(r["time_zone"]["zone"], "America/New_York")
        self.assertEqual(r["zones"][0], ["America/Argentina/Buenos_Aires", "Americas", "Buenos Aires", "Argentina"])
        self.assertEqual(len(r["zones"]), 9)
        self.assertEqual(c.call("time_zone", set="Mars/Olympus"),
                         {"reply_to": "time_zone", "ok": False, "error": "unknown_zone"})
        self.assertTrue(c.call("time_zone", set="Asia/Kolkata")["ok"])
        st = c.state(lambda m: m["time_zone"]["zone"] == "Asia/Kolkata", timeout=5)
        self.assertEqual((st["time_zone"]["how"], st["time_zone"]["city"]), ("chosen", "Kolkata"))
        self.assertEqual(len(self.server.seen), 1, "looked up once")


if __name__ == "__main__":
    unittest.main()
