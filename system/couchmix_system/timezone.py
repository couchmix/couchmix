"""The time zone.

The image starts in Debian's default time zone. The household's zone can
be selected automatically once the console is online.

  - While the factory marker ~/couchmix/time-zone-auto exists and
    NetworkManager reports full connectivity,
    the zone is looked up: one HTTPS GET of LOOKUP_URL, which answers with
    what it makes of the address the request comes from, its time zone
    among it. Nothing else is sent: no cookie, no identifier, no
    User-Agent; the request line, Host, Accept, Accept-Encoding
    (http.client's "identity") and Connection. Only the time zone is read
    from the answer; nothing else of it is kept or logged.
  - The answer counts only if it's one of the picker's zones (tzdata's
    zone.tab) with its TZif file here. It's set through systemd-timedated
    (`timedatectl set-timezone`), which polkit lets the console's user do
    and nothing else of timedated's (the rule console/setup/steps/time.sh
    writes). Then the marker goes: it's never looked up again, here or
    after a restart. The how-file (~/couchmix/time-zone.json) says it was
    looked up, so Settings can say so after a restart too.
  - A look that fails (no answer, a refusal, an answer that isn't one of
    the zones) is tried again later, while still online: RETRY_S after the
    first failure, longer after each, then every hour, LOOKS requests at
    most; then never again, and Settings > System > Time zone is the way. The
    failures are kept in the marker, so a restart neither starts the count
    again nor looks before the wait is over. An answer timedated refused is
    kept there too, and only the setting is tried again: no second request.
  - The household's choice (Settings > System > Time zone: a region, then a city,
    from tzdata's zone.tab) is set the same way and takes the marker away
    too. A zone someone chose is never changed by itself.

The zone in use is /etc/localtime's, as timedatectl reads it. The work
(a request, timedatectl) runs on a thread of its own, one job at a time,
so a choice made while a look is out lands after it; changed() tells the
service's loop.
"""

import http.client
import json
import os
import queue
import re
import ssl
import subprocess
import threading
import time
import urllib.parse

from .wificountry import NAMES, iso3166, read_text, sort_key

ZONEINFO = "/usr/share/zoneinfo"
LOCALTIME = "/etc/localtime"
TIMEDATECTL = "timedatectl"
# GeoJS (geojs.io): free, no key, HTTPS only. Its terms ask only that
# nobody makes an excessive number of requests (a console makes one, LOOKS
# at most, ever), and its privacy policy says it keeps no access logs. It
# answers with JSON about the address (a few hundred bytes), the zone in
# "timezone". Not ipapi.co: its keyless tier is a trial, "not meant for use
# in production or deployments" (its pricing page, 2026-10-08).
# worldtimeapi.org/api/ip reset the connection that day.
LOOKUP_URL = "https://get.geojs.io/v1/ip/geo.json"
LOOKUP_S = 10.0  # the request's timeout; the whole look (a name lookup can hang) gets a few more
RETRY_S = (60.0, 300.0, 1800.0, 3600.0)  # after the 1st, 2nd, 3rd failure; then the last, each time
LOOKS = 8  # failures, and then no more looks: 8 requests at most, over about 5 hours online
CALL_S = 20.0
ANSWER_MAX = 4096  # bytes of the answer read
# The regions of tzdata's names, as the picker says them.
REGION_NAMES = {"America": "Americas", "Indian": "Indian Ocean"}
ZONE = re.compile(r"[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+){0,2}")
ERRORS = ("lookup_failed", "bad_answer", "denied", "no_timedatectl", "not_set", "failed")
HOWS = ("looked_up", "chosen")


def zone_ok(name, zoneinfo=ZONEINFO):
    """A time zone this console has: a tzdata name with its TZif file,
    and not a link out of zoneinfo (tzdata's "localtime" is one, to
    /etc/localtime)."""
    if not isinstance(name, str) or not ZONE.fullmatch(name) or name.split("/")[0] in ("posix", "right"):
        return False
    path = os.path.join(zoneinfo, name)
    try:
        if os.path.islink(path) and os.path.isabs(os.readlink(path)):
            return False
        if not os.path.realpath(path).startswith(os.path.realpath(zoneinfo) + os.sep):
            return False
        with open(path, "rb") as f:
            return f.read(4) == b"TZif"
    except OSError:
        return False


def region_of(zone):
    """The picker's region of a zone: "" for Etc's (UTC and the fixed
    offsets), which belong to none."""
    first = (zone or "").split("/")[0]
    return REGION_NAMES.get(first, first) if "/" in (zone or "") and first != "Etc" else ""


def city_of(zone, country=None):
    """What a zone is called in the picker: its city, and the part of the
    country between when that isn't the country (Knox, Indiana; but
    Buenos Aires, not Buenos Aires, Argentina)."""
    parts = (zone or "").replace("_", " ").split("/")
    city = parts[-1]
    middle = parts[1:-1]
    if middle and middle[0] != country:
        city = f"{city}, {middle[0]}"
    return city


def zone_tab(text, countries):
    """[(zone, region, city, country)] from tzdata's zone.tab, by region
    then city; countries: {code: name} (iso3166.tab's)."""
    out, seen = [], set()
    for line in (text or "").splitlines():
        if line.startswith("#"):
            continue
        f = line.split("\t")
        if len(f) < 3 or not ZONE.fullmatch(f[2]) or "/" not in f[2] or f[2] in seen:
            continue
        seen.add(f[2])
        country = countries.get(f[0])
        out.append((f[2], region_of(f[2]), city_of(f[2], country), country or ""))
    return sorted(out, key=lambda z: (sort_key(z[1]), sort_key(z[2]), z[0]))


def zone_of_link(target, zoneinfo=ZONEINFO):
    """The zone /etc/localtime points to ("../usr/share/zoneinfo/Europe/London")."""
    for root in (zoneinfo.rstrip("/") + "/", "/zoneinfo/"):
        if root in (target or ""):
            return target.split(root, 1)[1]
    return None


def said_zone(body):
    """The zone an answer names: GeoJS's JSON's "timezone". None when
    there's none, or the answer isn't a JSON object."""
    if not isinstance(body, str):
        return None
    try:
        d = json.loads(body)
    except ValueError:
        return None
    said = d.get("timezone") if isinstance(d, dict) else None
    return said.strip() if isinstance(said, str) else None


def lookup(url=LOOKUP_URL, timeout=LOOKUP_S):
    """One GET of url: (what it answered, None) or (None, why not). HTTPS
    with the system's certificates, checked. Only the request line and its
    headers go: Host and Accept-Encoding (http.client's), Accept and
    Connection; no User-Agent."""
    u = urllib.parse.urlsplit(url)
    try:
        if u.scheme == "https":
            c = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout,
                                            context=ssl.create_default_context())
        elif u.scheme == "http":  # tests: a local server
            c = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
        else:
            return None, "bad_url"
        try:
            c.request("GET", u.path or "/", headers={"Accept": "application/json",
                                                     "Connection": "close"})
            r = c.getresponse()
            body = r.read(ANSWER_MAX)
        finally:
            c.close()
    except (OSError, http.client.HTTPException, ValueError) as e:
        return None, type(e).__name__
    if r.status != 200:
        return None, f"http_{r.status}"
    return body.decode("utf-8", "replace").strip(), None


class TimeZone:
    """The state, and a thread that does the work. online: whether the
    console is online now (the network's connectivity full). marker: the
    never-chosen marker's path, or None (never looked up). how_file: where
    how the zone was set is kept, or None."""

    def __init__(self, run, log, changed=lambda: None, marker=None, online=lambda: False, localtime=LOCALTIME,
                 zoneinfo=ZONEINFO, timedatectl=TIMEDATECTL, url=LOOKUP_URL, fetch=None, clock=time.monotonic,
                 how_file=None):
        self.run, self.log, self.changed, self.online = run, log, changed, online
        self.marker, self.localtime, self.zoneinfo = marker, localtime, zoneinfo
        self.timedatectl, self.url, self.clock, self.how_file = timedatectl, url, clock, how_file
        self.fetch = fetch or (lambda: self.fetch_within(LOOKUP_S + 5))
        self.lock = threading.Lock()
        self.jobs = queue.Queue()
        self.thread = None
        self.running = False
        self.zones = None  # [(zone, region, city, country)], read once
        self.looking = False  # a look queued or under way
        self.failures = 0  # in a row, kept in the marker
        self.kept = None  # a looked-up zone timedated hasn't set yet: set again, not looked up again
        self.next_look = 0.0  # clock(): no look before
        self.st = {"zone": None, "region": "", "city": "", "country": "", "auto": False, "busy": None,
                   "how": None, "error": None, "gave_up": False}

    # ── what goes out ──
    def wire(self):
        with self.lock:
            return dict(self.st)

    def set(self, **kw):
        told = ("zone", "auto", "how", "error", "gave_up")
        with self.lock:
            before = dict(self.st)
            self.st.update(kw)
            if "zone" in kw:
                z = next((x for x in self.zones or [] if x[0] == kw["zone"]), None)
                self.st.update(region=z[1] if z else region_of(kw["zone"]),
                               city=z[2] if z else city_of(kw["zone"]) if kw["zone"] else "",
                               country=z[3] if z else "")
            after = dict(self.st)
        if before != after:
            if {k: before[k] for k in told} != {k: after[k] for k in told}:
                self.log("time_zone", **{k: after[k] for k in told})
            self.changed()

    def list(self):
        """[(zone, region, city, country)] for the picker, by region then city."""
        if self.zones is None:
            countries = {c: NAMES.get(c, n) for c, n in iso3166(
                read_text(os.path.join(self.zoneinfo, "iso3166.tab"))).items()}
            self.zones = zone_tab(read_text(os.path.join(self.zoneinfo, "zone.tab")), countries)
        return self.zones

    def known(self, zone):
        """One of the picker's zones, with its file here."""
        return isinstance(zone, str) and zone in {z[0] for z in self.list()} and zone_ok(zone, self.zoneinfo)

    def auto(self):
        """Never chosen: the marker's there."""
        return bool(self.marker) and os.path.exists(self.marker)

    def gave_up(self):
        """Looked up LOOKS times and never answered: Settings is the way."""
        return self.kept is None and self.failures >= LOOKS and self.auto()

    def read(self):
        """The zone in use: the one /etc/localtime links to."""
        try:
            z = zone_of_link(os.readlink(self.localtime), self.zoneinfo)
        except OSError:
            return None
        return z if z and ZONE.fullmatch(z) else None

    # ── what's kept: the marker's failures, and how the zone was set ──
    def read_json(self, path):
        try:
            d = json.loads(read_text(path) or "")
        except ValueError:
            return {}
        return d if isinstance(d, dict) else {}

    def write_json(self, path, d, what):
        """Written whole, or not at all."""
        tmp = os.path.join(os.path.dirname(path), "." + os.path.basename(path) + ".new")
        try:
            with open(tmp, "w") as f:
                json.dump(d, f)
                f.write("\n")
            os.replace(tmp, path)
        except OSError as e:
            self.log("time_zone_" + what, ok=False, error=str(e)[:200])

    def save_marker(self):
        """The failures so far, and an answer still to be set, in the marker
        (customize.sh's line of text before the first)."""
        if self.auto():
            self.write_json(self.marker, {"failures": self.failures, "error": self.wire()["error"],
                                          "zone": self.kept}, "marker")

    def read_how(self, zone):
        d = self.read_json(self.how_file) if self.how_file else {}
        return d.get("how") if d.get("how") in HOWS and zone and d.get("zone") == zone else None

    def write_how(self, how, zone):
        if self.how_file:
            self.write_json(self.how_file, {"how": how, "zone": zone}, "how")

    # ── asks, from the service's loop ──
    def start(self):
        self.list()
        zone, auto = self.read(), self.auto()
        m = self.read_json(self.marker) if auto else {}
        f = m.get("failures")
        self.failures = min(f, LOOKS) if isinstance(f, int) and not isinstance(f, bool) and f > 0 else 0
        self.kept = m.get("zone") if self.known(m.get("zone")) else None
        error = m.get("error") if m.get("error") in ERRORS else "lookup_failed" if self.failures else None
        if self.failures and self.kept is None:
            # A restart waits as the last failure said, and doesn't count again.
            self.next_look = self.clock() + RETRY_S[min(self.failures, len(RETRY_S)) - 1]
        self.set(zone=zone, auto=auto, how=None if auto else self.read_how(zone), error=error if auto else None,
                 gave_up=self.gave_up())
        self.running = True
        self.thread = threading.Thread(target=self.work, name="time-zone", daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        self.jobs.put(None)
        if self.thread:
            self.thread.join(5)

    def poke(self):
        """The network changed, or a while went by: a look, if one's due
        (never chosen, online, not too soon after the last that failed, not
        given up), or the setting of an answer timedated refused (online or
        not: nothing's asked of anyone)."""
        if not self.running or self.looking or not self.auto():
            return False
        if self.kept is None and (self.failures >= LOOKS or not self.online()):
            return False
        if self.clock() < self.next_look:
            return False
        self.looking = True
        self.jobs.put(("look", {}))
        return True

    def choose(self, zone):
        """The household's choice. (ok, error)."""
        if not self.known(zone):
            return False, "unknown_zone"
        self.jobs.put(("choose", {"zone": zone}))
        return True, None

    # ── the thread ──
    def work(self):
        while self.running:
            item = self.jobs.get()
            if item is None:
                break
            kind, kw = item
            try:
                getattr(self, "do_" + kind)(**kw)
            except Exception as e:  # noqa: BLE001 -- a bug in one job mustn't stop the next
                import traceback
                self.log("time_zone_error", job=kind, error=repr(e), trace=traceback.format_exc()[-1500:])
                self.set(busy=None, error="failed")
            finally:
                if kind == "look":
                    self.looking = False

    def fetch_within(self, seconds):
        """lookup(), given seconds at most: a name lookup can hang far
        longer than the request's own timeout."""
        out = []
        t = threading.Thread(target=lambda: out.append(lookup(self.url, LOOKUP_S)), name="time-zone-lookup",
                             daemon=True)
        t.start()
        t.join(seconds)
        return out[0] if out else (None, "timeout")

    def failed(self, error, **more):
        self.failures += 1
        wait = RETRY_S[min(self.failures, len(RETRY_S)) - 1]
        self.next_look = self.clock() + wait
        self.set(busy=None, error=error, zone=self.read(), auto=self.auto(), gave_up=self.gave_up())
        self.log("time_zone_look_failed", error=error, again_s=None if self.gave_up() else wait,
                 failures=self.failures, kept=self.kept, **more)
        self.save_marker()

    def do_look(self):
        if not self.auto():
            return self.set(zone=self.read(), auto=False, gave_up=False)
        answer = self.kept
        if answer is None:
            if self.failures >= LOOKS:
                return None
            self.set(busy="looking")
            t0 = self.clock()
            body, err = self.fetch()
            took = round((self.clock() - t0) * 1000)
            if err:
                return self.failed("lookup_failed", detail=err, took_ms=took)
            said = said_zone(body)
            if not self.known(said):
                # Only what it said the zone was, never the rest of the answer.
                return self.failed("bad_answer", answer=None if said is None else said[:64], took_ms=took)
            answer = said
            if not self.auto():
                # Chosen while the look was out: the choice stands.
                self.log("time_zone_looked_up", zone=answer, took_ms=took, used=False)
                return self.set(busy=None, zone=self.read(), auto=False)
            self.log("time_zone_looked_up", zone=answer, took_ms=took, used=True)
        else:
            self.set(busy="setting")
        ok, err = self.apply(answer)
        if not ok:
            self.kept = answer  # set again later; never looked up again
            return self.failed(err, zone_wanted=answer)
        self.failures, self.kept = 0, None
        self.unmark()
        self.write_how("looked_up", answer)
        self.set(busy=None, zone=self.read(), auto=self.auto(), how="looked_up", error=None, gave_up=False)

    def do_choose(self, zone):
        self.set(busy="setting")
        ok, err = self.apply(zone)
        if ok:
            self.failures, self.kept = 0, None
            self.unmark()
            self.write_how("chosen", zone)
        self.set(busy=None, zone=self.read(), auto=self.auto(), how="chosen" if ok else self.wire()["how"],
                 error=None if ok else err, gave_up=self.gave_up())

    def unmark(self):
        if not self.marker:
            return
        try:
            os.remove(self.marker)
        except FileNotFoundError:
            pass
        except OSError as e:
            self.log("time_zone_marker", ok=False, error=str(e)[:200])

    def apply(self, zone):
        """timedated sets it (through polkit); then it's read back. (ok, error)."""
        t0 = time.monotonic()
        try:
            r = self.run([self.timedatectl, "--no-ask-password", "set-timezone", zone], capture_output=True,
                         text=True, timeout=CALL_S)
            rc, err = r.returncode, (r.stderr or "").strip()
        except FileNotFoundError:
            rc, err = None, "not installed"
        except subprocess.TimeoutExpired:
            rc, err = 124, "timed out"
        except OSError as e:
            rc, err = None, str(e)
        e = err.lower()
        error = None if rc == 0 else "no_timedatectl" if rc is None else "denied" if (
            "access denied" in e or "authentication" in e or "not authorized" in e) else "failed"
        now = self.read()
        if rc == 0 and now != zone:
            error = "not_set"
        self.log("time_zone_set", zone=zone, ok=error is None, rc=rc, error=error, detail=err[:300] or None,
                 now=now, took_ms=round((time.monotonic() - t0) * 1000))
        return error is None, error
