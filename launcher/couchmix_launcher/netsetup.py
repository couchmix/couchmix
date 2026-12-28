"""Wi-Fi from the controller and the first-time setup, as
part of the Console (console.py mixes this in). Without Qt, so a press's
effect is testable (tests/test_console_network.py).

couchmix-system does the work, through NetworkManager; the launcher only
draws and asks. Its state's "network" says what's there: the network in
use and its signal, Ethernet when plugged in, what's nearby, and the join
or forget under way.

Settings > Network: Ethernet (when plugged in), the Wi-Fi network in use
(A: Enter password, Forget), and the networks nearby, strongest first, a
lock on the secured ones (A: join; a saved one offers Join, Enter password
and Forget). Enter password joins with a password typed again (the
router's changed, say) as a new network would be: the connection that
works now stays until the new one does. A secured
network that isn't saved asks for its password on the password keyboard
(wifipass), its characters hidden until Show. Joining has a screen of its
own (wifijoin): progress, then Connected or a plain sentence (wrong
password, out of range, no internet) and, once couchmix-system is back on
the network that was in use, "Back on X". A failed join's title says so
at once ("Couldn't join X"), and the line follows the way back, which
lasts as long as it takes: "Still trying to get back on X..." past 20 s,
what to do past 3 minutes, never that it failed while anything is still
trying. The join is followed apart from its screen (net_job): left by B,
Home or the pairing screen, a toast says how it went ("Back on X." alone
when why it failed was on screen; and, if it's slow, that it failed, at
20 s, and what to do at 3 minutes unless the screen said so), and nothing
else starts meanwhile, except during the way back: a new join or forget
may start, and once it does its toast is the one said (the way back
itself goes on, Settings showing its network connecting). A result that
comes in while the screen is off, on the join screen, is said if waking
closes it (Who's playing). Forgetting asks first, on Cancel, and the
network in use asks twice. No press on the password keyboard is logged
by name, here or in couchmix-input.

The first-time setup runs while couchmix-system says it's wanted (its
marker file in the persistent home directory). Numbered steps run in order
with dynamic "Step N of M" in the top bar: the pairing screen; the TV check
("Does this look right?", Keep or the mode picker — skipped when the TV is
already cleanly in its automatic 1080p60/59.94 mode); Wi-Fi (skipped if the
console is online already; its list's focus kept by network, Set up Wi-Fi
later always in view); Who's playing, the Add profile screen renaming the
first profile; and the static hardware performance check (when tiers aren't
cached yet). After the check, qualifying consoles (GPU tier 4+, nominal
8 GB+ RAM, hardware GPU) on a 4K@60/59.94 Hz TV see an optional unnumbered
"Use 4K?" prompt that uses the existing 15-second Keep/Go back trial before
landing on Home, and couchmix-system takes the marker away.

The Wi-Fi country: a console from the image has none, and
couchmix-system listens for the one the access points nearby announce
(its state's wifi_country). While it does, the Wi-Fi step says "Finding
Wi-Fi..." (for FINDING_MAX_S at most: then the networks, whatever it's
doing), with Set up Wi-Fi later in view. If no access point announces one,
the step asks first, "Choose your country": the United States, then the
rest by name, LB and RB a letter at a time, laid out as the networks are.
The choice goes to couchmix-system, "Finding Wi-Fi..." again until it's
set, and then the networks, with "Wi-Fi country" among them to choose
again while the setup runs. A press can't choose by accident: no A is
taken for SETTLE_S after the step opens or what it shows changes (a
second A on step 1's Next, or one meant for Set up Wi-Fi later as the
countries replace "Finding Wi-Fi...", where the focus stays). Not in
Settings: a console that moves takes the new country the same way, by
itself.
"""

import unicodedata

from . import hwbench, osk
from . import profiles as prof

INTERNAL_CONNECTORS = ("DSI-", "eDP-", "LVDS-")

SCAN_EVERY_S = 20.0  # while the Network screen, or the setup's Wi-Fi step, is up
NETS_SHOWN = 5  # nearby networks in view at once in Settings (3 with Ethernet above)
NETS_SHOWN_ETH = 3
SETUP_NETS_SHOWN = 5  # rows on the setup's Wi-Fi step: four networks, then always "Set up Wi-Fi later"
SETUP_DONE_AGAIN_S = 5.0  # the marker's removal asked again at most this often, while it's still there
WAITING = "Waiting for the console's profiles..."
PASSWORD_MIN = 8
PASSWORD_PEEK_S = 1.2  # a newly typed character stays visible briefly while the password is hidden
NO_NM = "NetworkManager isn't answering, so Wi-Fi can't be set up here."
JOINING = {"starting": "Connecting...", "connecting": "Connecting...", "checking": "Checking the internet...",
           "forgetting": "Forgetting..."}
# The Wi-Fi country.
FINDING = "Finding Wi-Fi..."
FINDING_MAX_S = 60.0  # the Wi-Fi step waits this long for the country at most, then shows the networks
COUNTRIES_AGAIN_S = 5.0  # the picker's list, asked again this often until couchmix-system answers
COUNTRY_STATES = ("unknown", "set", "unset", "finding", "pick", "setting", "failed")
COUNTRY_WAITING = ("unset", "finding", "setting")
COUNTRY_FAILED = "The console couldn't set its Wi-Fi country."
SETTLE_S = 0.6  # no A taken on the Wi-Fi step for this long after it opens, or what it shows changes
FOUR_K_TRY_TIMEOUT_S = 10.0  # unlock the 4K prompt if set_mode never enters a trial


def setup_resolution(mode):
    """A short name for setup. The mode picker shows the full refresh rate."""
    if not mode or not mode.get("width") or not mode.get("height"):
        return ""
    w, h = mode["width"], mode["height"]
    return {(3840, 2160): "4K", (2560, 1440): "1440p", (1920, 1080): "1080p", (1280, 720): "720p"}.get(
        (w, h), f"{w} × {h}")


def initial(name):
    """A country's letter, accents aside (Åland under A), as couchmix-system
    sorts them."""
    plain = unicodedata.normalize("NFKD", name or "")
    return next((ch.upper() for ch in plain if not unicodedata.combining(ch)), "")


def clean_country(c, safe):
    """couchmix-system's wifi_country, every field the views read checked."""
    if not isinstance(c, dict) or c.get("state") not in COUNTRY_STATES:
        return {}
    code = c.get("country")
    code = code if isinstance(code, str) and len(code) == 2 and code.isascii() and code.isupper() else None
    name = c.get("name")
    return {"state": c["state"], "country": code, "name": safe(name, 80) if isinstance(name, str) else None,
            "how": c.get("how") if c.get("how") in ("announced", "picked", "moved") else None,
            "error": safe(c.get("error"), 40) if isinstance(c.get("error"), str) else None}


def clean_countries(rows, safe):
    """The picker's list from couchmix-system: [(code, name)], in its order."""
    out, seen = [], set()
    for r in rows if isinstance(rows, list) else []:
        if (isinstance(r, list) and len(r) == 2 and isinstance(r[0], str) and len(r[0]) == 2 and r[0].isascii()
                and r[0].isupper() and isinstance(r[1], str) and r[1] and r[0] not in seen):
            seen.add(r[0])
            out.append((r[0], safe(r[1], 80)))
    return out[:300] or None


def signal_bars(signal):
    """0 to 4, as a Wi-Fi fan shows a network's signal."""
    if not isinstance(signal, (int, float)) or isinstance(signal, bool) or signal <= 0:
        return 0
    return 4 if signal >= 75 else 3 if signal >= 50 else 2 if signal >= 25 else 1


def why(error, ssid):
    """The plain sentence for why a join didn't work."""
    return {"wrong_password": "That password didn't work.",
            "timed_out": f"{ssid} didn't respond in time.",
            "timed_out_password": f"{ssid} still didn't respond in time. Check the password.",
            "busy": "The console is busy with another network. Try again in a moment.",
            "out_of_range": f"{ssid} is out of range.",
            "no_internet": f"{ssid} has no internet.",
            "portal": f"{ssid} wants you to sign in on a web page, which the console can't do.",
            "needs_password": f"{ssid} needs a password.",
            "unsupported": f"The console can't join {ssid}: its security isn't one it supports.",
            "no_wifi": "This console has no Wi-Fi.",
            "no_network_manager": NO_NM}.get(error, "That didn't work. Try again in a moment.")


def on_its_way(job, b=None):
    """How it's going while couchmix-system follows NetworkManager: the way
    back to the network that was in use after a failed join (falling_back),
    or a join of a network NetworkManager is bringing up already. It keeps
    at it however long that takes, so nothing here says it failed: slow
    says it's still trying, long says what to do. b: on the join screen,
    the pad's name for B, which leaves for the list of networks. The way
    back to the network that was being joined (Enter password on the one
    in use) is to its saved password."""
    back = job.get("state") == "falling_back"
    net = (job.get("back_to") if back else job.get("ssid")) or "the network"
    same = " with the saved password" if back and job.get("back_to") == job.get("ssid") else ""
    if job.get("long"):
        if job.get("in_range") is False:
            line = f"{net} isn't in range. The console joins it by itself when it is."
        elif back:
            line = (f"Still trying to get back on {net}{same}. If it isn't back in a few minutes, try restarting "
                    "the router.")
        else:
            line = f"Still trying to join {net}. If it hasn't joined in a few minutes, try restarting the router."
        return line + (f" To use another network, press {b} and choose it." if b else "")
    if job.get("slow"):
        return f"Still trying to get back on {net}{same}..." if back else f"Still trying to join {net}..."
    if same:
        return "Going back to the saved password..."
    return f"Going back to {net}..." if back else "Connecting..."


def back_line(job):
    """How the way back ended, for someone who saw why the join failed."""
    back = job.get("back_to")
    if job.get("result") == "fallback_failed":
        return f"{back} isn't saved any more, so the console is offline."
    if job.get("instead"):
        return f"On {back} now."
    return f"Back on {back} with the saved password." if back == job.get("ssid") else f"Back on {back}."


def join_words(job, b=None):
    """(title, line, tone) for a join, as it goes and once it's done.
    tone: busy, ok or bad. Once a join has failed the title says so, while
    the line says how the way back is going ("Joining Azule-guest" mustn't
    stay over "Going back to Azule").
    b: on the join screen, the pad's name for B (on_its_way)."""
    ssid = job.get("ssid") or "the network"
    error = job.get("error")
    if job.get("state") == "falling_back":
        line = on_its_way(job, b)
        return f"Couldn't join {ssid}", f"{why(error, ssid)} {line}" if error and not job.get("long") else line, \
            "busy"
    if job.get("state") != "done":
        if job.get("following"):
            return f"Joining {ssid}", on_its_way(job, b), "busy"
        return f"Joining {ssid}", JOINING.get(job.get("state"), "Connecting..."), "busy"
    result = job.get("result")
    if error == "lost":
        # couchmix-system restarted mid-join: how it went isn't known,
        # unless it had failed already (its way back, under way).
        if job.get("failed"):
            return f"Couldn't join {ssid}", f"{why(job['failed'], ssid)} Settings > Network shows the network " \
                                            "the console is on.", "bad"
        return f"Joining {ssid}", "The console lost track of it. Settings > Network shows the network it's on.", \
            "bad"
    if result == "joined":
        if error == "no_internet":
            return f"Connected to {ssid}", "It has no internet, though.", "bad"
        if error == "portal":
            return f"Connected to {ssid}", why("portal", ssid), "bad"
        return f"Connected to {ssid}", "", "ok"
    if result in ("fell_back", "fallback_failed"):
        return f"Couldn't join {ssid}", f"{why(error, ssid)} {back_line(job)}", "bad"
    return f"Couldn't join {ssid}", why(error, ssid), "bad"


def clean_network(n, safe):
    """couchmix-system's network state, every field the views read checked."""
    if not isinstance(n, dict):
        return {}

    def s(v, limit=64):
        return safe(v, limit) if isinstance(v, str) and v else None

    wifi = n.get("wifi") if isinstance(n.get("wifi"), dict) else None
    eth = n.get("ethernet") if isinstance(n.get("ethernet"), dict) else None
    nets = []
    for x in n.get("networks") if isinstance(n.get("networks"), list) else []:
        if isinstance(x, dict) and s(x.get("ssid")):
            nets.append({"ssid": s(x["ssid"]), "signal": x.get("signal") if isinstance(x.get("signal"), int) else 0,
                         "secure": x.get("secure") is True, "kind": s(x.get("kind"), 20) or "psk",
                         "in_use": x.get("in_use") is True, "saved": x.get("saved") is True})
    job = n.get("job") if isinstance(n.get("job"), dict) else None
    if job:
        job = {"n": job.get("n") if isinstance(job.get("n"), int) else None, "kind": s(job.get("kind"), 20),
               "ssid": s(job.get("ssid")), "state": s(job.get("state"), 20), "result": s(job.get("result"), 20),
               "error": s(job.get("error"), 30), "back_to": s(job.get("back_to")),
               "following": job.get("following") is True, "slow": job.get("slow") is True,
               "long": job.get("long") is True, "instead": job.get("instead") is True,
               "in_range": job.get("in_range") if isinstance(job.get("in_range"), bool) else None}
    conn = n.get("connectivity")
    back = s(n.get("back"))
    return {"available": n.get("available") if isinstance(n.get("available"), bool) else None,
            "ethernet": {"connected": eth.get("connected") is True} if eth else None,
            "wifi": {"ssid": s(wifi.get("ssid")), "connected": wifi.get("connected") is True,
                     "signal": wifi.get("signal") if isinstance(wifi.get("signal"), int) else None,
                     "security": s(wifi.get("security"), 40)} if wifi else None,
            "connectivity": conn if conn in ("full", "limited", "portal", "none", "unknown") else "unknown",
            "networks": nets[:64], "scanning": n.get("scanning") is True, "scanned": n.get("scanned") is True,
            "job": job, "back": back}


class NetSetup:
    """Mixed into Console: Settings > Network, the password keyboard, the
    join screen, and the first-time setup."""

    def init_netsetup(self):
        self.net = {}  # couchmix-system's network, cleaned
        # The password keyboard and the join screen: {"ssid", "kb" (the
        # password keyboard, for a secured network), "error", "from":
        # "settings" | "setup", "presses" (on the keyboard, only counted)}.
        self.wifi = None
        self.wifi_peek_seq = 0  # invalidates stale password-peek hide timers
        # Our join or forget, from the ask until how it went is seen, on the
        # join screen or, once that's been left (B, Home, the pairing
        # screen), in a toast: {"kind", "ssid", "n" (couchmix-system's job,
        # once it replied), "from", "done" (the job as it ended)}. Kept
        # apart from the screen, so leaving it loses nothing.
        self.net_job = None
        self.net_scan_at = None  # the next scan's due time, while a list of networks is up
        # The first-time setup: {"step", "tv_skipped", "wifi_skipped",
        # "wifi_later"} while it runs.
        self.setup = None
        self.setup_sel = 0  # the setup's Wi-Fi list's focus, or the TV check's button
        self.setup_key = None  # the Wi-Fi list's focused row: its network's name, or "later"
        self.setup_first = 0
        self.setup_wanted = False
        # Done, and couchmix-system told: a state from before it took the
        # marker away still says wanted, and mustn't start it again.
        self.setup_finished = False
        # When the marker's removal was last asked, until a state says it's
        # gone: asked again if couchmix-system wasn't there or refused.
        self.setup_done_asked = None
        # The Wi-Fi country: couchmix-system's, cleaned; the
        # picker's list once it's sent it, and when it was asked for; the
        # household's pick, until couchmix-system has set it (or failed);
        # when the Wi-Fi step began waiting for it; and what the step shows
        # (list, finding, pick), so a change of it starts the focus afresh.
        self.wcountry = {}
        self.countries = None
        self.countries_asked = None
        self.country_picked = None
        self.finding_since = None
        self.setup_mode = None
        self.setup_settle_at = None  # when the Wi-Fi step opened, or what it shows changed (SETTLE_S)
        self.country_repick = False  # the countries again, from the step's Wi-Fi country row
        self.setup_focus_next = None  # the row the focus goes to as what the step shows changes

    # ── couchmix-system's news ──
    def on_net_state(self, n):
        was_online = self.online()
        self.net = clean_network(n, self.safe_text)
        self.follow_job()
        if self.setup and self.setup["step"] == "wifi" and self.screen == "setupwifi" and not was_online \
                and self.online():
            # Online after all, while the list is up (a cable plugged in,
            # NetworkManager's own autoconnect): nothing to set up here. Only
            # as it comes online: back on this step by B, online already,
            # the list stays.
            self.log("setup_wifi_online", connectivity=self.net.get("connectivity"))
            self.setup_go("profile", skipped=True)

    def follow_job(self):
        """Our join or forget, as couchmix-system's state has it: over, or
        lost (a restarted couchmix-system has no job, or another's)."""
        j = self.net_job
        if not j or j.get("done") or j.get("n") is None:
            return
        job = (self.net or {}).get("job")
        if job and job.get("n") == j["n"]:
            if job.get("state") == "done":
                self.job_over(job)
            elif job.get("state") == "falling_back":
                self.follow_back(j, job)
        else:
            self.log("wifi_job_lost", n=j["n"], now=(job or {}).get("n"))
            self.job_over({"n": j["n"], "kind": j["kind"], "ssid": j["ssid"], "state": "done", "result": "failed",
                           "error": "lost", "back_to": None, "failed": j.get("failed")})

    def on_join_screen(self, j):
        return self.screen == "wifijoin" and (self.wifi or {}).get("ssid") == j["ssid"]

    def follow_back(self, j, job):
        """A failed join's way back. Seen on the join screen, why it failed
        isn't said again at the end, only "Back on X". Away from it, a slow
        one says it failed (at 20 s: the way back has no end in time), and
        a long one what to do, once, unless the screen said just that.
        What's said is taken back at the end if nobody has seen it yet
        (drop_held)."""
        j["failed"] = "timed_out_password" if self.timed_out_again(job, j) else (job.get("error") or "failed")
        if self.on_join_screen(j):
            j["seen"] = True
            if job.get("long"):
                j["long_line"] = on_its_way(job)
            return
        if not j.get("seen") and (job.get("slow") or job.get("long")):
            j["seen"] = True
            title, line, _ = join_words({**self.display_job(job, j), "long": False})
            j["told"] = f"{title}. {line}"
            self.say(j["told"])
            j.setdefault("said", []).append(j["told"])
        if job.get("long") and not j.get("said_long"):
            j["said_long"] = True
            line = on_its_way(job)
            if line != j.get("long_line"):
                self.say(line)
                j.setdefault("said", []).append(line)

    def drop_held(self, j):
        """The way back's toasts that are still waiting (held while the
        screen's dark or a game's in front) are out of date once it's over.
        If the one saying the join failed goes, the last says it all."""
        gone = [t for t in j.get("said", []) if t in self.toast_queue]
        for t in gone:
            self.toast_queue.remove(t)
        if j.get("told") in gone:
            j["seen"] = False

    def on_setup_state(self, s):
        wanted = isinstance(s, dict) and s.get("wanted") is True
        if not wanted:
            self.setup_finished = False
            self.setup_done_asked = None
        elif self.setup_finished:
            self.ask_setup_done()  # its removal didn't take: asked again
            return
        if wanted != self.setup_wanted:
            self.setup_wanted = wanted
            self.log("setup_wanted", wanted=wanted)
        self.check_setup()
        self.check_hwbench()

    def online(self):
        n = self.net or {}
        return n.get("connectivity") == "full" or bool((n.get("ethernet") or {}).get("connected"))

    def send_net(self, cmd, **kw):
        """To couchmix-system, logged without a password."""
        self.log("system_cmd", cmd=cmd, **{k: (bool(v) if k == "password" else v) for k, v in kw.items()})
        if not self.system.send(cmd=cmd, **kw):
            self.say(self.NO_SYSTEM)
            return False
        return True

    def on_net_reply(self, rt, msg):
        j = self.net_job
        if not j or j.get("n") is not None or j.get("done") or j["kind"] != rt[5:]:
            return
        if msg.get("ok") and isinstance(msg.get("n"), int) and not isinstance(msg.get("n"), bool):
            j["n"] = msg["n"]
            job = (self.net or {}).get("job") or {}
            if job.get("n") == j["n"] and job.get("state") == "done":
                self.job_over(job)  # over before its reply was read
        else:
            err = msg.get("error")
            self.log("system_refused", cmd=rt, error=err)
            self.job_over({"kind": j["kind"], "ssid": j["ssid"], "state": "done", "result": "failed",
                           "error": "busy" if err == "busy" else "failed", "back_to": None})

    def on_net_down(self):
        """couchmix-system disconnected: any in-flight join or forget is over
        as lost, even before its reply gave it an n or after leaving the
        join screen."""
        j = self.net_job
        if j and not j.get("done"):
            self.log("wifi_job_lost", n=j.get("n"), now=None)
            self.job_over({"n": j.get("n"), "kind": j["kind"], "ssid": j["ssid"], "state": "done",
                           "result": "failed", "error": "lost", "back_to": None, "failed": j.get("failed")})

    def net_busy(self):
        """A join or forget of ours is under way: said, and nothing else
        starts (couchmix-system would refuse it, and its result would be
        lost). Not while couchmix-system only follows NetworkManager (a
        failed join's way back, however long it takes): a new join or
        forget takes over from it."""
        j = self.net_job
        if not j or j.get("done"):
            return False
        if self.join_job().get("following"):
            return False
        self.say(f"Still {'joining' if j['kind'] == 'join' else 'forgetting'} {j['ssid']}.")
        return True

    def new_net_job(self, kind, ssid, frm):
        j = self.net_job
        if j and not j.get("done"):
            self.log("wifi_job_taken_over", n=j.get("n"), ssid=j["ssid"], by=kind)
        self.net_job = {"kind": kind, "ssid": ssid, "n": None, "from": frm, "done": None}

    def on_setup_reply(self, msg):
        self.log("setup_reply", ok=msg.get("ok"), wanted=msg.get("wanted"), error=msg.get("error"))
        if msg.get("ok") and msg.get("wanted") is False:
            self.setup_done_asked = None

    # ── the Wi-Fi country ──
    def on_country_state(self, c):
        was = self.wcountry
        self.wcountry = clean_country(c, self.safe_text)
        st = self.wcountry.get("state")
        if (st, self.wcountry.get("country")) != (was.get("state"), was.get("country")):
            self.log("wifi_country", state=st, country=self.wcountry.get("country"), how=self.wcountry.get("how"),
                     error=self.wcountry.get("error"))
        if self.countries is None and self.setup and (
                st == "pick" or st == "set" and self.wcountry.get("how") == "picked"):
            self.ask_countries()  # the picker's list (or, picked already, to choose again: a launcher restarted)
        if st not in COUNTRY_WAITING and st != "pick":
            self.finding_since = None
        if self.country_picked and (st in ("failed", "unknown", None) or st == "set" and (
                self.wcountry.get("country") == self.country_picked or self.wcountry.get("how") != "picked")):
            # Over (a pick that's still the old one's, set already, is the
            # one being changed: not yet).
            self.log("country_pick_over", country=self.country_picked, state=st)
            self.country_picked = None
        if st != "set" or self.wcountry.get("how") != "picked":
            self.country_repick = False
        if st == "failed" and was.get("state") != "failed" and self.setup and self.screen == "setupwifi":
            self.say(COUNTRY_FAILED)

    def ask_countries(self):
        now = self.clock()
        if self.countries_asked is not None and now - self.countries_asked < COUNTRIES_AGAIN_S:
            return
        self.countries_asked = now
        self.log("countries_ask", sent=self.system.send(cmd="wifi_country"))
        self.timer(COUNTRIES_AGAIN_S + 0.05, self.countries_due)

    def countries_due(self):
        if self.countries is None and self.wcountry.get("state") == "pick" and self.setup:
            self.ask_countries()

    def on_country_reply(self, msg):
        if "countries" in msg:
            got = clean_countries(msg.get("countries"), self.safe_text)
            if got and self.countries is None:
                self.log("countries", n=len(got))
            self.countries = got or self.countries
            return
        if not msg.get("ok"):
            # The pick refused: set already (announced at the last moment),
            # or a country couchmix-system doesn't know.
            self.log("system_refused", cmd="wifi_country", error=msg.get("error"))
            picked, self.country_picked = self.country_picked, None
            if picked and msg.get("error") != "set_already":
                self.say(COUNTRY_FAILED)
                self.setup_focus_next = "country " + picked  # back on it, to choose it again

    def setup_wifi_mode(self):
        """What the setup's Wi-Fi step shows: finding (the country's being
        found or set), pick (none announced: the household chooses) or list
        (the networks). Finding lasts FINDING_MAX_S at most."""
        st = self.wcountry.get("state")
        picked = self.country_picked
        waiting = st in COUNTRY_WAITING or (st == "pick" and (picked or not self.countries)) or (
            st == "set" and bool(picked))  # a pick changed, until it's set
        if self.country_repick and not waiting and self.countries:
            return "pick"
        if waiting:
            if self.finding_since is None:
                self.finding_since = self.clock()
                self.timer(FINDING_MAX_S + 0.05, lambda: None)  # the screen looked at again then
            if self.clock() - self.finding_since < FINDING_MAX_S:
                return "finding"
            return "list"
        return "pick" if st == "pick" else "list"

    def pick_country(self, code):
        self.log("country_pick", country=code)
        if not self.system.send(cmd="wifi_country", set=code):
            self.say(self.NO_SYSTEM)
            return
        self.country_picked = code
        self.country_repick = False
        self.finding_since = None  # a fresh wait for it to be set

    # ── scanning, while a list of networks is up ──
    def scanning_wanted(self):
        """Only while someone's looking: not with the screen dim or off."""
        return self.at_screens() and self.sleep == "awake" and (self.screen == "setupwifi" or (
            self.screen == "settings" and self.section() == "network"))

    def scan_now(self):
        if self.scanning_wanted():
            self.log("wifi_scan_sent", screen=self.screen)
            self.system.send(cmd="wifi_scan")
            at = self.net_scan_at = self.clock() + SCAN_EVERY_S
            self.timer(SCAN_EVERY_S + 0.06, lambda: self.scan_due(at))

    def scan_due(self, at):
        if self.net_scan_at == at:
            self.net_scan_at = None
            self.scan_now()

    # ── Settings > Network ──
    def network_groups(self):
        R, G = self.setting_row, self.setting_group
        if not self.system.up:
            return [G(note=self.NO_SYSTEM, tone="bad")]
        n = self.net or {}
        if n.get("available") is None:
            return [G(note="Looking at the network...")]
        if not n.get("available"):
            return [G(note=NO_NM, tone="bad")]
        out = []
        eth = n.get("ethernet")
        if eth:
            # Above Wi-Fi when plugged in.
            out.append(G("Ethernet", [R("net", "Ethernet", "Connected" if eth["connected"] else "Not connected",
                                        icon="ethernet")]))
        wifi = n.get("wifi")
        if not wifi:
            return out + [G("Wi-Fi", note="This console has no Wi-Fi.")]
        job = n.get("job") or {}
        if wifi["connected"] and wifi["ssid"]:
            here = next((x for x in n["networks"] if x["ssid"] == wifi["ssid"]), {})
            status = {"full": "Connected", "portal": "Needs signing in", "limited": "No internet",
                      "none": "No internet"}.get(n.get("connectivity"), "Connected")
            cur = R("net", wifi["ssid"], status, ("netmenu", wifi["ssid"]), signal=signal_bars(wifi["signal"]),
                    lock=bool(here.get("secure", bool(wifi.get("security")))),
                    tone="" if status == "Connected" else "coral")
        elif job.get("kind") == "join" and job.get("state") != "done":
            # On its way back after a failed join, it's the old network
            # that's connecting, not the one that failed.
            name = job.get("back_to") if job.get("state") == "falling_back" else job.get("ssid")
            cur = R("net", name or "", "Connecting...", signal=0)
        elif n.get("back"):
            # A way back that another job took over from (a forget of
            # another network), or that couchmix-system carried on after a
            # restart: still under way.
            cur = R("net", n["back"], "Connecting...", signal=0)
        else:
            cur = R("net", "Not connected", "", signal=0, tone="muted")
        out.append(G("Wi-Fi", [cur]))
        near = [x for x in n["networks"] if not x["in_use"]]
        rows = [R("net", x["ssid"], "Saved" if x["saved"] else "", ("netjoin", x["ssid"]),
                  signal=signal_bars(x["signal"]), lock=x["secure"],
                  opens=x["saved"] or (x["secure"] and x["kind"] != "unsupported")) for x in near]
        note = "" if rows else "Looking for networks..." if n.get("scanning") or not n.get("scanned") \
            else "No other networks nearby."
        out.append(G("Nearby networks", rows, note=note, window=NETS_SHOWN_ETH if eth else NETS_SHOWN))
        return out

    def network_of(self, ssid):
        return next((x for x in (self.net or {}).get("networks") or [] if x["ssid"] == ssid), None)

    def choose_network(self, ssid, frm):
        """A on a network: joined straight away if it's saved or open, else
        its password first. One the console can't join says so."""
        x = self.network_of(ssid) or {"ssid": ssid, "secure": True, "kind": "psk", "saved": False}
        self.log("network_press", ssid=ssid, saved=x["saved"], secure=x["secure"], frm=frm)
        if self.net_busy():
            return
        if x["kind"] == "unsupported" and not x["saved"]:
            self.say(why("unsupported", ssid))
            return
        if x["saved"] or not x["secure"]:
            return self.start_join(ssid, None, frm)
        self.open_wifipass(ssid, frm)

    def net_picker_items(self, ssid):
        """A saved network's list: Join (unless it's the one in use), Enter
        password (a secured one) and Forget."""
        wifi = (self.net or {}).get("wifi") or {}
        here = wifi.get("connected") and wifi.get("ssid") == ssid
        x = self.network_of(ssid) or {"secure": True}
        return (([] if here else [("join", "Join", "")]) + ([("password", "Enter password", "")] if x["secure"] else [])
                + [("forget", "Forget", "")])

    def ask_forget_net(self, ssid):
        if self.net_busy():
            return
        self.confirm = {"cmd": "forget_net", "id": ssid, "name": ssid}
        self.log("confirm_open", cmd="forget_net", id=ssid)

    def forget_net_answered(self, c):
        """Yes to forgetting a network. The one in use asks again: the
        console goes offline."""
        wifi = (self.net or {}).get("wifi") or {}
        if wifi.get("connected") and wifi.get("ssid") == c["id"] and not c.get("again"):
            self.confirm = {"cmd": "forget_net", "id": c["id"], "name": c["name"], "again": True}
            self.log("confirm_open", cmd="forget_net", id=c["id"], again=True)
            return
        self.confirm = None
        self.log("forget_net_press", ssid=c["id"])
        if self.net_busy():
            return
        if self.send_net("wifi_forget", ssid=c["id"]):
            self.new_net_job("forget", c["id"], "settings")

    def forget_net_words(self, c):
        if c.get("again"):
            return {"kind": "confirm", "title": "Forget the network in use?",
                    "body": self.safe_text(f"The console is on {c['name']} now. It goes offline until it joins "
                                           "another network.", 400),
                    "yes": "Forget", "no": "Cancel"}
        # An open network has no password to type.
        secure = (self.network_of(c["id"]) or {"secure": True})["secure"]
        return {"kind": "confirm", "title": self.safe_text(f"Forget {c['name']}?", 300),
                "body": "To join it again, type its password." if secure else
                "The console won't join it by itself any more.", "yes": "Forget", "no": "Cancel"}

    # ── the password keyboard ──
    def schedule_wifipass_peek(self):
        """Arm (or invalidate) the auto-mask timer for a peeked password char."""
        self.wifi_peek_seq += 1
        w = self.wifi
        if self.screen == "wifipass" and w and w.get("kb") and w["kb"].peek is not None:
            seq = self.wifi_peek_seq
            self.timer(PASSWORD_PEEK_S, lambda: self.wifipass_peek_due(seq))

    def wifipass_peek_due(self, seq):
        if seq != self.wifi_peek_seq:
            return
        w = self.wifi
        if w and w.get("kb"):
            w["kb"].hide_peek()

    def clear_wifipass_peek(self):
        """Immediately mask any peeked password character and invalidate timers."""
        self.wifi_peek_seq += 1
        w = self.wifi
        if w and w.get("kb"):
            w["kb"].hide_peek()

    def open_wifipass(self, ssid, frm, keep=None):
        """The password keyboard. While it's up no press is logged by name,
        here or in couchmix-input (quiet, set_screen): in order they'd
        spell the password."""
        kb = keep or osk.Keyboard("", password=True)
        kb.hide_peek()
        self.wifi_peek_seq += 1
        self.wifi = {"ssid": ssid, "kb": kb, "error": None, "from": frm, "presses": 0}
        self.picker = None
        self.set_screen("wifipass")
        self.log("wifipass_open", ssid=ssid, frm=frm, again=keep is not None)

    def close_wifipass(self, why_):
        self.clear_wifipass_peek()
        w = self.wifi or {}
        self.log("wifipass_close", why=why_, presses=w.get("presses"))
        self.wifi = None
        self.net_screen_back(w.get("from"))

    def net_screen_back(self, frm):
        """Back where the network was chosen: Settings > Network, or the
        setup's Wi-Fi step."""
        if frm == "setup" and self.setup:
            self.setup_show()
        else:
            self.set_screen("settings")
            self.scan_now()

    def press_wifipass(self, action):
        w = self.wifi
        kb = w["kb"]
        if action == "back":
            return self.close_wifipass("cancel")
        before = kb.text
        peek_before = kb.peek
        moves = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
        if action in moves:
            kb.move(*moves[action])  # not logged: the keys in order are the password
        elif action == "confirm":
            if kb.press() == "submit":
                return self.submit_wifipass()
        elif action == "start":
            return self.submit_wifipass()
        elif action == "x":
            kb.backspace()
        elif action == "delete":
            kb.delete()
        elif action == "y":
            kb.toggle_shift()
        elif action in ("lb", "rb"):
            kb.caret(-1 if action == "lb" else 1)
        if kb.text != before:
            w["error"] = None
        if kb.text != before and kb.peek is not None:
            self.schedule_wifipass_peek()
        elif peek_before is not None and kb.peek is None:
            self.wifi_peek_seq += 1

    def submit_wifipass(self):
        self.clear_wifipass_peek()
        w = self.wifi
        pw = w["kb"].value()
        if len(pw) < PASSWORD_MIN:
            w["error"] = "A Wi-Fi password has at least 8 characters."
            return
        if len(pw) > 63 and not (len(pw) == 64 and all(c in "0123456789abcdefABCDEF" for c in pw)):
            w["error"] = "That's too long for a Wi-Fi password."
            return
        if self.net_busy():
            return
        self.log("wifipass_close", why="join", presses=w.get("presses"))
        self.start_join(w["ssid"], pw, w["from"], kb=w["kb"])

    def wifipass_view(self):
        w = self.wifi
        if self.screen != "wifipass" or not w or not w.get("kb"):
            return {}
        kb = w["kb"]
        k = kb.focused()
        if w.get("error"):
            note, tone = w["error"], "bad"
        else:
            note, tone = "", "dim"
        shown = kb.shown()
        return {"title": self.safe_text(w["ssid"], 64), "line": "Type the network's password.",
                "text": shown, "before": kb.before(),
                "shiftMode": kb.shift_mode, "symbols": kb.symbols,
                "hidden": kb.hidden, "show": "Show" if kb.hidden else "Hide",
                "fieldFocused": kb.row == osk.FIELD and not kb.field_show,
                "showFocused": kb.row == osk.FIELD and kb.field_show,
                "row": -1 if k is None else k.row, "col": 0 if k is None else k.col,
                "note": note, "tone": tone, "hints": self.kb_hints("Join", shift=not kb.symbols)}

    # ── joining ──
    def start_join(self, ssid, password, frm, kb=None, timeouts=0):
        """Ask couchmix-system to join; the join screen follows it."""
        self.log("wifi_join_press", ssid=ssid, password=password is not None, frm=frm)
        if self.net_busy():
            return
        if not self.send_net("wifi_join", ssid=ssid, **({"password": password} if password else {})):
            return
        self.new_net_job("join", ssid, frm)
        secure = bool(kb) or (self.network_of(ssid) or {"secure": True})["secure"]
        self.net_job["timeouts"] = timeouts
        self.net_job["secure"] = secure
        self.wifi = {"ssid": ssid, "kb": kb, "error": None, "from": frm, "timeouts": timeouts, "secure": secure}
        self.picker = None
        self.set_screen("wifijoin")

    def join_job(self):
        """Our join's job, as couchmix-system says it (or as it ended), or
        what it is until it has replied."""
        j = self.net_job or {}
        if j.get("done"):
            return j["done"]
        job = (self.net or {}).get("job") or {}
        if j.get("n") is not None and job.get("n") == j["n"]:
            return job
        return {"ssid": j.get("ssid") or (self.wifi or {}).get("ssid"), "state": "starting"}

    def job_over(self, job):
        """Our join or forget is over. The join screen, if it's still up for
        it, shows how; otherwise (B left it, or Home, or the pairing screen
        came up) a toast says."""
        j = self.net_job
        j["done"] = {**job, "kind": j["kind"], "ssid": job.get("ssid") or j["ssid"]}
        job = j["done"]
        self.log("wifi_result", job=j["kind"], ssid=job.get("ssid"), result=job.get("result"),
                 error=job.get("error"), back_to=job.get("back_to"))
        if j["kind"] == "forget":
            self.net_job = None
            if job.get("result") == "forgotten":
                self.say(f"Forgot {job.get('ssid')}.")
            elif job.get("error") == "busy":
                self.say(why("busy", job.get("ssid")))
            else:
                self.say(f"Couldn't forget {job.get('ssid')}.")
            return
        self.drop_held(j)
        if self.on_join_screen(j):
            # On the join screen; done with when that closes. If the screen
            # is dark, waking may close it unseen (join_screen_closed).
            j["dark"] = self.sleep != "awake"
            return
        self.say_join(j)

    def say_join(self, j):
        job = j["done"]
        if j.get("seen") and job.get("result") in ("fell_back", "fallback_failed"):
            self.say(back_line(job))  # why it failed was on the screen, or in a toast
        else:
            title, line, _ = join_words(self.display_job(job, j))
            self.say(f"{title}. {line}" if line else f"{title}.")
        self.net_job = None

    def join_screen_closed(self):
        """The join screen closed by something besides its own buttons:
        Home, pairing, or Who's playing as the screen wakes from off. A
        result that came in while the screen was dark hasn't been seen: it's
        said; one already seen on the screen is cleared."""
        j = self.net_job
        if j and j.get("done") and j["kind"] == "join":
            if j.get("dark"):
                self.say_join(j)
            else:
                self.net_job = None

    def join_screen_seen(self):
        """Woken with the join screen still up: its result is seen there."""
        if self.screen == "wifijoin" and self.net_job:
            self.net_job["dark"] = False

    def press_wifijoin(self, action):
        """While it joins B leaves (the toast says how it went); once it's
        done A is Done (Next in the setup), Try again after a wrong password
        or second consecutive timeout (back to the keyboard) or a first
        timeout (retry immediately with the same password), or Enter password
        for a saved network whose password failed or timed out twice, and B is
        Done."""
        job = self.join_job()
        w = self.wifi or {}
        if job.get("state") != "done":
            if action == "back":
                self.log("wifijoin_leave", ssid=w.get("ssid"))
                self.wifi = None
                self.net_screen_back(w.get("from"))
            return
        if action == "confirm" and self.join_again(job):
            self.net_job = None
            return self.open_wifipass(w["ssid"], w["from"], keep=w["kb"])
        if action == "confirm" and self.retry_join(job):
            self.net_job = None
            pw = w["kb"].value() if w.get("kb") else None
            return self.start_join(w["ssid"], pw, w["from"], kb=w.get("kb"), timeouts=w.get("timeouts", 0) + 1)
        if action == "confirm" and self.password_again(job):
            self.net_job = None
            return self.open_wifipass(w["ssid"], w["from"])
        if action in ("confirm", "back"):
            self.finish_join(job, next_step=action == "confirm")

    def wrong_password(self, job):
        return job.get("error") == "wrong_password" and job.get("result") != "joined"

    def timed_out_again(self, job, meta=None):
        """Second (or later) consecutive timeout on a secured network: some
        routers silently drop a bad password instead of rejecting it, so point
        the user back to the password."""
        m = self.wifi if meta is None else meta
        return (job.get("error") == "timed_out" and job.get("result") != "joined"
                and bool((m or {}).get("secure")) and (m or {}).get("timeouts", 0) >= 1)

    def display_job(self, job, meta=None):
        if self.timed_out_again(job, meta):
            return {**job, "error": "timed_out_password"}
        return job

    def join_again(self, job):
        """Try again: back to the keyboard, with what was typed."""
        return (self.wrong_password(job) or self.timed_out_again(job)) and bool((self.wifi or {}).get("kb"))

    def retry_join(self, job):
        """Try again: first association timeout (or an open network's timeout),
        retry immediately without making the user re-type their password."""
        return (job.get("error") == "timed_out" and job.get("result") != "joined"
                and not self.timed_out_again(job))

    def password_again(self, job):
        """A saved secured network joined as it was, whose password didn't work
        (or timed out twice in a row): the keyboard, empty, where Done alone
        would leave nothing to do."""
        return (self.wrong_password(job) or self.timed_out_again(job)) and not (self.wifi or {}).get("kb")

    def finish_join(self, job, next_step):
        w = self.wifi or {}
        self.wifi = None
        self.net_job = None
        ok = job.get("result") == "joined"
        self.log("wifijoin_close", ssid=w.get("ssid"), result=job.get("result"))
        if w.get("from") == "setup" and self.setup:
            if ok and next_step:
                return self.setup_go("profile")
            return self.setup_show()
        self.set_screen("settings")
        self.scan_now()

    def wifijoin_view(self):
        if self.screen != "wifijoin" or not self.wifi:
            return {}
        job = self.join_job()
        title, line, tone = join_words(self.display_job(job), b=self.glyph("B"))
        done = job.get("state") == "done"
        setup = (self.wifi or {}).get("from") == "setup" and self.setup
        button = "" if not done else "Try again" if (self.join_again(job) or self.retry_join(job)) \
            else "Enter password" if self.password_again(job) else "Next" if setup and job.get("result") == "joined" \
            else "Done"
        return {"title": self.safe_text(title, 120), "line": self.safe_text(line, 300), "tone": tone,
                "done": done, "button": button}

    # ── the first-time setup ──
    def check_setup(self):
        """Start it when couchmix-system wants it and nothing's in the
        way: no game, the screens up."""
        if (self.screen != "install"
                and not (self.screen == "pairing" and self.pair_return == "install")
                and self.setup is None and self.setup_wanted and self.state_known and self.state == "idle"
                and not self.powering and not self.switch and self.look() == "content"):
            self.start_setup()

    def setup_pad_builtin(self):
        return bool((self.sys.get("device") or {}).get("builtin_pad"))

    def start_setup(self):
        builtin = self.setup_pad_builtin()
        self.setup = {"step": "pairing", "pairing_skipped": builtin, "tv_skipped": None,
                      "wifi_skipped": None, "bench_skipped": None, "fourk_skipped": None}
        self.log("setup_start", pairing_skipped=builtin)
        self.close_screens()
        self.whos = None
        if builtin or (self.install_paired and self.connected()):
            self.setup_go("tv")
        else:
            self.setup_show()

    def offer_4k60_mode(self):
        """Return the TV's 3840x2160@60/59.94 mode dict when this console and
        display qualify for a 4K60 suggestion, else None."""
        if not self.system.up:
            return None
        hw = self.hardware
        gpu = hw.get("gpu_tier")
        mem = hw.get("memory_total_mb")
        if (hw.get("software_gpu") or hw.get("bench_needed") or hw.get("bench_fallback")
                or type(gpu) is not int or gpu < hwbench.FOUR_K_MIN_GPU_TIER
                or type(mem) is not int or mem < hwbench.FOUR_K_MIN_MEMORY_MB):
            return None
        o = self.output()
        if not o or not o["modes"] or o["override"] or o["name"].startswith(INTERNAL_CONNECTORS):
            return None
        cur = o["mode"]
        if cur and cur.get("width") == 3840 and cur.get("height") == 2160:
            return None
        candidates = [m for m in o["modes"]
                      if m.get("width") == 3840 and m.get("height") == 2160
                      and m.get("hz") is not None and abs(m["hz"] - 60.0) <= 0.5]
        if not candidates:
            return None
        return min(candidates, key=lambda m: abs(m["hz"] - 60.0))

    def setup_tv_clean(self):
        """True when couchmix-system is up and the display is cleanly in its
        automatic mode (1080p60 on a TV, or the native mode of a handheld's
        internal panel), so the TV check can be skipped."""
        if not self.system.up:
            return False
        o = self.output()
        if not o:
            return False
        mode, auto = o.get("mode"), o.get("auto")
        if not (mode and auto and mode.get("id") == auto.get("id")):
            return False
        if o.get("rule") == "1080p60":
            return True
        return bool((self.sys.get("device") or {}).get("internal_panel")) and o["name"].startswith(INTERNAL_CONNECTORS)

    def setup_active_steps(self):
        """Numbered setup steps in order: optional pairing, optional TV check,
        optional Wi-Fi, Who's playing, and optional performance check. The
        post-benchmark 4K offer is unnumbered so the step count never grows
        mid-setup."""
        s = self.setup
        if not s:
            return ()
        pair_skip = bool(s.get("pairing_skipped"))
        tv_skip = self.setup_tv_clean() if s["tv_skipped"] is None else s["tv_skipped"]
        wifi_skip = self.online() if s["wifi_skipped"] is None else s["wifi_skipped"]
        bench_skip = (not self.hardware_bench_needed()) if s.get("bench_skipped") is None else s["bench_skipped"]
        steps = [] if pair_skip else ["pairing"]
        if not tv_skip:
            steps.append("tv")
        if not wifi_skip:
            steps.append("wifi")
        steps.append("profile")
        if not bench_skip:
            steps.append("bench")
        return tuple(steps)

    def step_text(self):
        s = self.setup
        if not s or s["step"] == "4k":
            return ""
        steps = self.setup_active_steps()
        i = steps.index(s["step"]) + 1 if s["step"] in steps else 1
        return f"Step {i} of {len(steps)}"

    def setup_go(self, step, skipped=False):
        s = self.setup
        if s is None:
            return
        if step == "tv":
            if skipped or self.setup_tv_clean():
                s["tv_skipped"] = True
                step = "wifi"
                skipped = False
            else:
                s["tv_skipped"] = False
        if step == "wifi":
            if skipped or self.online():
                s["wifi_skipped"] = True
                step = "profile"
            else:
                s["wifi_skipped"] = False
        elif step == "profile" and skipped:
            s["wifi_skipped"] = True
        if step == "bench":
            if skipped or not self.hardware_bench_needed():
                s["bench_skipped"] = True
                step = "4k"
                skipped = False
            else:
                s["bench_skipped"] = False
        if step == "4k":
            if skipped or not self.offer_4k60_mode():
                s["fourk_skipped"] = True
                step = "done"
            else:
                s["fourk_skipped"] = False
        if step == "done":
            return self.finish_setup()
        old, s["step"] = s["step"], step
        self.log("setup_step", step=step, **{"from": old}, tv_skipped=s["tv_skipped"],
                 wifi_skipped=s["wifi_skipped"])
        self.setup_show()

    def setup_back(self):
        """B goes back a step across only the steps that were shown (after
        Set up Wi-Fi later, back to its list)."""
        s = self.setup
        if not s or s["step"] in ("pairing", "bench", "4k"):
            return
        steps = self.setup_active_steps()
        i = steps.index(s["step"]) if s["step"] in steps else 0
        if i <= 0:
            return
        back = steps[i - 1]
        if back == "pairing":
            s["tv_skipped"] = None
            s["wifi_skipped"] = None
        elif back == "tv":
            s["wifi_skipped"] = None
        old, s["step"] = s["step"], back
        self.log("setup_step", step=back, **{"from": old}, back=True)
        self.setup_show()

    def setup_show(self):
        """The current step's screen."""
        s = self.setup
        self.picker = None
        self.pform = None
        if s["step"] == "pairing":
            if self.screen != "pairing":
                self.open_pairing("setup")
            self.pair_return = "setup"  # up already (no pad), it's the first step now
        elif s["step"] == "tv":
            self.setup_sel = 0
            self.setup_settle_at = self.clock()
            self.set_screen("setuptv")
        elif s["step"] == "wifi":
            self.setup_sel, self.setup_first, self.setup_key = 0, 0, None
            self.setup_settle_at = self.clock()
            self.country_repick = False
            self.set_screen("setupwifi")
            self.scan_now()
            if self.wcountry.get("state") == "pick" and self.countries is None:
                self.ask_countries()
            self.setup_wifi_items()  # what it shows, from now: finding's clock starts
        elif s["step"] == "bench":
            if not self.hardware_bench_needed():
                self.setup_go("4k")
            else:
                self.open_hwbench("setup")
        elif s["step"] == "4k":
            if not self.offer_4k60_mode():
                self.setup_go("done")
            else:
                s["fourk_trying"] = None
                s["fourk_trial_seen"] = False
                self.setup_sel = 0
                self.setup_settle_at = self.clock()
                self.set_screen("setup4k")
        else:
            # On the first profile, renamed. Before the supervisor's list is
            # in there's none yet: the form waits for it (setup_profiles).
            p = self.setup_profile() or {}
            self.pform = prof.Form(p.get("id"), p.get("name") or "", avatar=p.get("avatar"))
            self.pform.setup = True
            self.set_screen("profile")
            self.log("profile_form_open", id=self.pform.pid, deletable=False, setup=True)

    def setup_profile(self):
        """The profile to name: the one playing, or the first if that's a Guest."""
        return self.profiles[0] if self.profile == prof.GUEST else self.current()

    def finish_setup(self):
        self.log("setup_done", tv_skipped=self.setup["tv_skipped"], wifi_skipped=self.setup["wifi_skipped"],
                 wifi_later=self.setup.get("wifi_later"), fourk_skipped=self.setup.get("fourk_skipped"))
        self.setup = None
        self.setup_wanted = False
        self.setup_finished = True
        self.setup_done_asked = None
        self.ask_setup_done()
        self.to_home()

    def ask_setup_done(self):
        """The marker's removal, asked for, and again (every
        SETUP_DONE_AGAIN_S at most) while couchmix-system's state still
        says wanted: down at the time, or the removal refused. Otherwise
        the next start would run the setup again."""
        now = self.clock()
        if self.setup_done_asked is not None and now - self.setup_done_asked < SETUP_DONE_AGAIN_S:
            return
        sent = self.system.send(cmd="setup", done=True)
        self.log("setup_done_ask", sent=sent)
        if sent:
            self.setup_done_asked = now  # else couchmix-system's first state, when it's back, asks again

    def setup_profiles(self):
        """The supervisor's profiles came in: Who's playing, opened before
        them, renames the first profile now."""
        f, p = self.pform, self.setup_profile()
        if self.setup and f and f.setup and not f.pid and p:
            f.pid = p["id"]
            if not f.picked_avatar:
                f.avatar = p["avatar"]
            if not f.kb.text:
                f.kb.type_text(p.get("name") or "")
            if f.error == WAITING:
                f.error = None
            self.log("profile_form_profile", id=f.pid, setup=True)

    # Step 2: Wi-Fi.
    def setup_wifi_items(self):
        """The step's rows for what it shows (setup_wifi_mode): the networks,
        the countries, or, while the country's being found, only Set up
        Wi-Fi later. A change of what it shows starts the focus afresh."""
        mode = self.setup_wifi_mode()
        if mode != self.setup_mode:
            was = self.setup_mode
            if was is not None:
                self.log("setup_wifi_mode", mode=mode, **{"from": was})
            self.setup_mode = mode
            self.setup_sel, self.setup_first, self.setup_key = 0, 0, None
            self.setup_settle_at = self.clock()
            if self.setup_focus_next:
                self.setup_key, self.setup_focus_next = self.setup_focus_next, None
            elif mode == "pick" and was == "finding":
                # The countries in place of "Finding Wi-Fi...": the focus
                # stays on Set up Wi-Fi later, where a press meant for it lands.
                self.setup_key = "later"
        if mode == "finding":
            return [("later", None)]
        if mode == "pick":
            return [("country", c) for c in self.countries or []] + [("later", None)]
        nets = [("net", x) for x in (self.net or {}).get("networks") or []]
        c = self.wcountry
        if c.get("state") == "set" and c.get("how") == "picked" and self.countries:
            nets.append(("repick", c))  # chosen in this setup: it can be chosen again
        return nets + [("later", None)]

    def setup_index(self, items):
        """The focused row, kept by what it is (its network, or later), not
        where it is: a scan reorders the list under it, and A mustn't land
        on a network nobody chose. Gone, the focus
        stays where it was."""
        keys = ["later" if kind == "later" else "repick" if kind == "repick" else
                "country " + x[0] if kind == "country" else x["ssid"] for kind, x in items]
        i = keys.index(self.setup_key) if self.setup_key in keys else max(0, min(self.setup_sel, len(items) - 1))
        self.setup_sel, self.setup_key = i, keys[i]
        return i

    def letter_jump(self, items, i, step):
        """LB and RB on the countries: to the first of the previous or next
        letter (the United States, first, is a letter of its own). From
        within a letter, LB goes to its first."""
        names = [initial(x[1]) if kind == "country" else None for kind, x in items]
        starts = [k for k in range(len(items)) if names[k] is not None and (k == 0 or names[k] != names[k - 1])]
        if not starts:
            return i
        if step > 0:
            return next((k for k in starts if k > i), i)
        return next((k for k in reversed(starts) if k < i), i)

    def press_setupwifi(self, action):
        """Up and down the list; Up from the first row goes round to Set up
        Wi-Fi later, which is always in view at the bottom. On the
        countries, LB and RB go a letter at a time."""
        items = self.setup_wifi_items()
        i = self.setup_index(items)
        last = len(items) - 1
        j = i
        if action in ("up", "down"):
            j = last if action == "up" and i == 0 else max(0, min(last, i + (1 if action == "down" else -1)))
            if action == "down" and i == last and self.setup_mode == "pick":
                j = 0  # round to the first country, from Set up Wi-Fi later
        elif action in ("lb", "rb") and self.setup_mode == "pick":
            j = self.letter_jump(items, i, 1 if action == "rb" else -1)
        elif action == "back":
            if self.country_repick:
                self.log("country_repick", cancel=True)
                self.country_repick = False
                self.setup_focus_next = "repick"
            else:
                self.setup_back()
        elif action == "confirm" and self.clock() - (self.setup_settle_at or 0) < SETTLE_S:
            self.log("setup_wifi_press_early", mode=self.setup_mode, row=self.setup_key)
        elif action == "confirm":
            kind, x = items[i]
            if kind == "repick":
                self.log("country_repick", country=x.get("country"))
                self.country_repick = True
                self.setup_focus_next = "country " + x["country"] if x.get("country") else None
            elif kind == "later":
                self.log("setup_wifi_later", mode=self.setup_mode)
                self.setup["wifi_later"] = True
                self.setup_go("profile")  # shown, not skipped: B comes back to it
            elif kind == "country":
                self.pick_country(x[0])
            else:
                self.choose_network(x["ssid"], "setup")
        if j != i:
            self.setup_sel, self.setup_key = j, None
            self.setup_index(items)
            self.log("focus_moved", screen="setupwifi", **{"from": i, "to": j})

    def setupwifi_view(self):
        """A window of rows around the focus, and Set up Wi-Fi later always
        as the last row (the Wi-Fi country's above it, once one was
        picked): the networks, the countries, or (finding) that alone."""
        if self.screen != "setupwifi" or not self.setup:
            return {}
        items = self.setup_wifi_items()
        mode = self.setup_mode
        # The networks or countries scroll; the Wi-Fi country row (once one
        # was picked) and Set up Wi-Fi later stay in view below them.
        tail = sum(1 for kind, _ in items if kind in ("repick", "later"))
        n = len(items) - tail  # networks, or countries
        i = self.setup_index(items)
        shown = SETUP_NETS_SHOWN - tail
        first = max(0, min(self.setup_first, n - shown))
        if i < n:
            first = i if i < first else i - shown + 1 if i >= first + shown else first
        self.setup_first = first
        rows = []
        wifi = (self.net or {}).get("wifi") or {}
        for k, (kind, x) in list(enumerate(items[:n]))[first:first + shown] + list(enumerate(items))[n:]:
            if kind == "later":
                rows.append({"label": "Set up Wi-Fi later", "detail": "", "signal": -1, "lock": False,
                             "focused": k == i, "plain": True})
            elif kind == "country":
                rows.append({"label": x[1], "detail": "", "signal": -1, "lock": False, "focused": k == i,
                             "plain": True})
            elif kind == "repick":
                rows.append({"label": "Wi-Fi country", "detail": x.get("name") or x.get("country") or "",
                             "signal": -1, "lock": False, "focused": k == i, "plain": True})
            else:
                # Connected already (the card's couchmix-wifi.json, say),
                # though not online yet: it's said, and the step goes on
                # by itself once it is (on_net_state).
                here = x["in_use"] and wifi.get("connected") and wifi.get("ssid") == x["ssid"]
                rows.append({"label": x["ssid"], "detail": "Connected" if here else "Saved" if x["saved"] else "",
                             "signal": signal_bars(x["signal"]), "lock": x["secure"], "focused": k == i,
                             "plain": False})
        net = self.net or {}
        if not self.system.up:
            status, tone = self.NO_SYSTEM, "bad"
        elif mode == "finding":
            status, tone = FINDING, "busy"
        elif mode == "pick":
            status, tone = "", ""
        elif net.get("available") is False:
            status, tone = NO_NM, "bad"
        elif n == 0 and self.wcountry.get("state") == "failed":
            status, tone = COUNTRY_FAILED, "bad"  # Wi-Fi may well be blocked: no networks to wait for
        elif n == 0 and net.get("wifi") is None and self.wcountry.get("state") == "unknown":
            status, tone = "No Wi-Fi adapter found. Connect Ethernet or set up Wi-Fi later.", "bad"
        elif n == 0:
            status, tone = "Looking for networks...", "busy"
        else:
            status, tone = "", ""
        if mode == "pick":
            return {"title": "Choose your country",
                    "line": "Wi-Fi uses the channels your country allows, and no network nearby says which it is.",
                    "rows": rows, "status": status, "tone": tone,
                    "more": f"{first + 1}–{min(n, first + shown)} of {n} countries" if n > shown else ""}
        return {"title": "Connect to Wi-Fi", "line": "Choose your network. You can change it later in Settings.",
                "rows": rows, "status": status, "tone": tone,
                "more": f"{first + 1}–{min(n, first + shown)} of {n} networks" if n > shown else ""}

    # Final step: who's playing (the profile form, profile_* in console.py).
    def setup_profile_saved(self):
        if self.setup and self.setup["step"] == "profile":
            if self.profile == prof.GUEST:
                self.send_profile(self.setup_profile()["id"])
            self.setup_go("bench")

    # Optional TV check (right after pairing when the TV isn't cleanly at 1080p60).
    TV_BUTTONS = ("Keep", "Choose another")

    def press_setuptv(self, action):
        i = self.setup_sel = max(0, min(self.setup_sel, len(self.TV_BUTTONS) - 1))
        if action in ("left", "right"):
            j = 0 if action == "left" else 1
            if j != i:
                self.setup_sel = j
                self.log("focus_moved", screen="setuptv", **{"from": i, "to": j})
        elif action == "back":
            self.setup_back()
        elif action == "confirm" and self.clock() - (self.setup_settle_at or 0) < SETTLE_S:
            self.log("setup_tv_press_early", button=self.TV_BUTTONS[i])
        elif action == "confirm":
            if i == 0:
                self.log("setup_tv", answer="keep", mode=self.setup_tv_mode().get("name"))
                self.setup_go("wifi")
            else:
                self.log("setup_tv", answer="choose")
                self.open_picker("modes")

    def setup_tv_mode(self):
        o = self.output() or {}
        return o.get("override") or o.get("mode") or o.get("auto") or {}

    def setuptv_view(self):
        if self.screen == "setup4k":
            return self.setup4k_view()
        if self.screen != "setuptv" or not self.setup:
            return {}
        o = self.output()
        mode = self.setup_tv_mode()
        name = setup_resolution(mode)
        if not self.system.up:
            line = "The console can't read the TV right now. Keep goes on, and Settings has the TV's modes later."
        elif not o or not mode:
            line = "The console couldn't read the TV's modes. Settings has them later."
        elif not name:
            line = "Make sure you can see the whole picture and read the text."
        elif o["override"] or (o["mode"] and o["auto"] and o["mode"].get("id") != o["auto"].get("id")):
            line = f"The TV is showing {name}."
        else:
            line = f"Couchmix chose {name} for your TV."
        return {"title": "Does this look right?", "line": self.safe_text(line, 300),
                "buttons": list(self.TV_BUTTONS), "focus": self.setup_sel}

    # Optional post-benchmark 4K offer on qualifying hardware and TVs.
    FOUR_K_BUTTONS = ("Try 4K", "Not now")

    def press_setup4k(self, action):
        s = self.setup
        if not s or s.get("step") != "4k":
            return
        if s.get("fourk_trying"):
            return
        i = self.setup_sel = max(0, min(self.setup_sel, len(self.FOUR_K_BUTTONS) - 1))
        if action in ("left", "right"):
            j = 0 if action == "left" else 1
            if j != i:
                self.setup_sel = j
                self.log("focus_moved", screen="setup4k", **{"from": i, "to": j})
        elif action == "confirm" and self.clock() - (self.setup_settle_at or 0) < SETTLE_S:
            self.log("setup_4k_press_early", button=self.FOUR_K_BUTTONS[i])
        elif action == "confirm":
            if i == 0:
                mode = self.offer_4k60_mode()
                o = self.output()
                if not mode or not o:
                    self.setup_go("done")
                    return
                seq = s.get("fourk_try_seq", 0) + 1
                s["fourk_try_seq"] = seq
                s["fourk_trying"] = mode["id"]
                s["fourk_trial_seen"] = False
                self.log("setup_4k", answer="try", mode=mode["id"])
                if not self.send_system("set_mode", mode=mode["id"], output=o["name"]):
                    s["fourk_trying"] = None
                    self.setup_sel = 1
                else:
                    self.timer(FOUR_K_TRY_TIMEOUT_S, lambda seq=seq: self.setup_4k_try_timeout(seq))
            else:
                self.log("setup_4k", answer="stay")
                self.setup_go("done")

    def setup_4k_try_timeout(self, seq):
        """Recover if set_mode never enters a display trial or refuses."""
        s = self.setup
        if (not s or s.get("step") != "4k" or self.screen != "setup4k"
                or not s.get("fourk_trying") or s.get("fourk_trial_seen")
                or s.get("fourk_try_seq") != seq):
            return
        mode = s["fourk_trying"]
        s["fourk_trying"] = None
        s["fourk_trial_seen"] = False
        self.setup_sel = 1
        self.log("setup_4k", answer="timeout", mode=mode)
        self.say("The TV didn't switch to 4K.")

    def sync_setup_4k(self):
        """Follow the 4K60 trial started from setup: finish setup when kept,
        return focus to Not now when reverted, or finish if 4K60 vanished."""
        s = self.setup
        if not s or s.get("step") != "4k" or self.screen != "setup4k":
            return
        t = (self.sys.get("display") or {}).get("trial")
        trying = s.get("fourk_trying")
        o = self.output()
        if trying:
            if t and t["mode"]["id"] == trying:
                s["fourk_trial_seen"] = True
                return
            if not t and o and o["override"] and o["override"]["id"] == trying:
                s["fourk_trying"] = None
                s["fourk_trial_seen"] = False
                self.log("setup_4k", answer="kept", mode=trying)
                self.setup_go("done")
                return
            if s.get("fourk_trial_seen") and not t:
                s["fourk_trying"] = None
                s["fourk_trial_seen"] = False
                self.log("setup_4k", answer="reverted", mode=trying)
                if self.offer_4k60_mode():
                    self.setup_sel = 1
                else:
                    self.setup_go("done")
            return
        if not t and not self.offer_4k60_mode():
            self.setup_go("done")

    def on_setup_4k_refused(self):
        s = self.setup
        if s and s.get("step") == "4k" and s.get("fourk_trying"):
            s["fourk_trying"] = None
            s["fourk_trial_seen"] = False
            self.setup_sel = 1

    def setup4k_view(self):
        if self.screen != "setup4k" or not self.setup:
            return {}
        return {"title": "Use 4K?",
                "line": "Your console and TV both support 4K. Menus and some games look sharper.",
                "buttons": list(self.FOUR_K_BUTTONS), "focus": self.setup_sel}
