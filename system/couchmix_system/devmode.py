"""Developer mode, as couchmix-system runs it.

Every console runs the same image: no SSH, and the console's user can't
sudo. Developer mode turns SSH on and off, for making games; a console
from the image turns it on at its first boot (devhelper's boot verb, how
"default"), and the household can turn it off in Settings, where it then
stays. It never makes the console's user root: system access (sudo
without a password, and the bench's extras), for working on Couchmix
itself, goes on only at boot, from a couchmix-system-dev file on the
card's boot partition, and off with developer mode. What needs root is
devhelper.py's, run as couchmix-devmode@on.service and @off.service,
which polkit lets this user start (devmode/install.sh); this side keeps
the state the launcher shows, starts those units, and pairs a computer
with the console.

Pairing: while developer mode is on (a locked console's too), this listens
on TCP port PORT, every address, for a computer's couchmix-dev pair. The
console's mDNS record (announce.py) says where. One JSON object per line,
each way:

  1. C->S {"pair": 1, "key": ssh public key line, "commit": sha256 hex of
     its nonce Nc, "name": what it calls itself (optional)}
  2. S->C {"ok": true, "id", "host_key": this console's ssh-ed25519 host
     key, "nonce": Ns, "user"}
  3. C->S {"reveal": Nc}
  4. S->C {"ok": true, "pending": true, "session", "for_s": PROMPT_S}, and
     the TV asks "Allow this computer?" with a 6-digit code made from both
     keys, the id and both nonces (pair_code).
  5. Later, on any connection: {"pair_wait": session}, held until the TV
     answers or the prompt runs out, then {"ok": true, "added", "user",
     "host", "id", "fingerprint"} or {"ok": false, "error": "declined" |
     "expired" | "unknown_session"}. An outcome is kept KEPT_S.

For game development only, message 1 adds "access": "development"
and a dedicated ed25519 key. Messages 2, 4 and the successful outcome
echo that access. The client requires the echo before revealing its
nonce. The code has its own domain, so changing either end's access
changes the code. Using a key already installed for the other kind
of access fails with key_in_use.

The computer works out the same code and checks it against the one the
person reads off the TV; only then does it pin the host key and tell them
to choose Allow. Its nonce is committed to before it sees ours, so
something in between (a relay, or whatever answered the mDNS question)
can't steer both ends to one code: a mismatch is caught there. Allow, on
the TV, is the only thing that adds the key to this user's
~/.ssh/authorized_keys (written as parsed, never as sent), so nothing on
the network gets a key in without someone with the controller. The code
is never logged and never sent over the network.

Pairing from the card (couchmix prepare-card): the card's boot partition
carried the computer's key (couchmix-dev.pub, in authorized_keys already)
and a secret, 32 random bytes as 64 hex, which the helper moved at boot to
CARD_SECRET in this user's home (0600). Nothing goes on the TV but a
toast; the secret is what proves the computer is the one that wrote the
card, and the console the one it went into:

  1. C->S {"card": 1, "card_id": the first 16 hex of sha256(secret),
     "nonce": Nc (64 hex), "name": what it calls itself (optional)}
  2. S->C {"ok": false, "error": "no_card"} with no secret here, or one
     whose id isn't that one (the same either way, so a wrong id learns
     nothing); else {"ok": true, "id", "host_key", "user", "nonce": Ns,
     "mac": hex HMAC-SHA256(secret, "couchmix-card-v1\n" Nc "\n" Ns "\n" id
     "\n" host_key "\n" user)}.
  3. C->S {"card_ack": hex HMAC-SHA256(secret, "couchmix-card-ack-v1\n"
     Ns)}, once it has checked the mac and pinned the host key. Checked
     here in constant time (bad_ack, and the secret stays: whatever is in
     between saw the id, and mustn't be able to spend it), the secret is
     removed, {"ok": true}, and the TV says "<name> is paired, from the
     card" (pair.last, result "card").

The secret works only while developer mode is on, and goes when it goes
off, after an ack, or CARD_MAX_S after it was first seen with the clock
set from the network (a first boot's clock is the image's, and the
network's can be months on: counted from the file's own time, a card
would be stale before anyone used it). Card requests take no prompt, so
neither the prompt's limits nor the first-time setup hold them up; the
listener's own do (nearby only, CONNS_MAX, CONN_S, LINE_MAX).

Limits: one prompt at a time ("busy"), one new request a TRY_GAP_S from
anyone (shared, so more addresses don't buy more prompts), and after
MISSES_MAX prompts declined or run out in MISSES_S none for COOLDOWN_S
(slow_down, with retry_s); a connection has CONN_S for each line and
CONNS_MAX are open at once; only from this network (nearby: a private
(RFC 1918), unique local, link-local or loopback address, or one on a
network the console is on). The first-time setup doesn't stop it: the
prompt goes over its screens. The other errors: not_on, bad_request,
bad_key (with detail), bad_reveal, not_nearby, no_host_key (no
/etc/ssh/ssh_host_ed25519_key.pub yet), no_id (no machine-id yet),
write_failed, and the card's no_card and bad_ack.

Who can turn it on: someone with the controller, in front of the TV, and
anything running as the console's user, which polkit lets start the
helper (the launcher is such a thing). Pairing keeps the network out; it
can't keep out code already running as that user. Neither can give that
user root: the helper's on never installs sudo.

A legacy console set up by the old setup.sh script (/etc/couchmix/devmode-setup-sh),
or whose user is in the sudo group, has developer mode on for good ("locked"): off is refused
here and in the helper, and pairing only adds a key. Its user can sudo
anyway, so it says system access is on.

In the state ("devmode"):
  {"available": bool (the helper is installed), "on": bool, "locked": null |
   "setup.sh" | "sudo group", "busy": null | "on" | "off", "how": null | "ui" |
   "boot" | "default", "ssh": "active" | "inactive" | ... | null, "keys": n,
   "development_keys": n, "keys_revision": n (shared by both lists),
   "user", "host", "system": bool (sudo: the helper's state.json says so, or
   locked), "system_how": null | "card" |
   "setup.sh" | "sudo group" | what the helper said,
   "extras": "none" | "installed" | "failed",
   "extras_error", "error": null | why the last on or off didn't work,
   "pair": {"listening": bool, "port": 7979, "error": null | "port_busy" | str,
            "pending": null | {"code": "482913", "fingerprint", "comment", "name",
                               "peer", "access": "full" | "development",
                               "n": prompt number, "for_s": seconds left} (on the TV),
            "last": null | {"result": "added" | "declined" | "expired" |
                            "write_failed" | "key_in_use" | "card", "fingerprint", "comment",
                            "name", "added": bool, "n": counts up, one per
                            outcome}}}
"""

import base64
import ctypes
import errno
import hashlib
import hmac
import ipaddress
import json
import math
import os
import pwd
import re
import secrets
import selectors
import socket
import stat
import subprocess
import threading
import time

from . import devhelper

PORT = 7979
CONN_S = 10.0  # a connection's time to send each line
CONNS_MAX = 4
TRY_GAP_S = 1.0  # one new pair request a second, from anyone
PROMPT_S = 300.0  # the TV's wait for Allow or Don't allow
KEPT_S = 600.0  # a session's outcome, kept for pair_wait after it's decided
MISSES_MAX = 5  # prompts declined or run out within MISSES_S before ...
MISSES_S = 600.0
COOLDOWN_S = 600.0  # ... no new ones for this long
NAME_MAX = 40
NETWORKS_S = 30.0  # the console's own networks read again at most this often (nearby)
LISTEN_RETRY_S = (5.0, 60.0)  # a listener that couldn't bind, tried again
LINE_MAX = devhelper.KEY_LINE_MAX + 512
JOB_S = 120.0  # systemctl start's wait for the helper (on and off)
HELPER = "/usr/local/libexec/couchmix-devmode"
UNIT = "couchmix-devmode@{}.service"
HOST_KEY = "/etc/ssh/ssh_host_ed25519_key.pub"
HOWS = ("ui", "boot", "default")
HEX64 = re.compile(r"[0-9a-f]{64}")
HEX16 = re.compile(r"[0-9a-f]{16}")
# The card's secret, where the helper puts it at boot (as this user, 0600).
CARD_SECRET = os.path.join("~", ".config", "couchmix", "dev-card-secret")
CARD_MAX_S = 30 * 86400.0  # a card secret's life, counted from when it was first seen with the network's time
CARD_CHECK_S = 3600.0  # how often a secret that's waiting is looked at for its age
STATE_CHECK_S = 2.0  # how often state.json/marker are stat'd so late boot updates are noticed
_DEFAULT_SYNCED = "/run/systemd/timesync/synchronized"
SYNCED = _DEFAULT_SYNCED  # systemd-timesyncd's: the clock is the network's
CARD_MAC = b"couchmix-card-v1\n"
CARD_ACK = b"couchmix-card-ack-v1\n"


def _kernel_clock_synced():
    """Whether the kernel clock is NTP-synchronized (adjtimex != TIME_ERROR).
    Works with both systemd-timesyncd (Pi 5) and chrony (ROCK 5C / Armbian)."""
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=False)
        rc = libc.adjtimex(ctypes.create_string_buffer(256))
        return 0 <= rc <= 4
    except (OSError, AttributeError):
        return False


def clock_synced():
    if os.path.exists(SYNCED):
        return True
    if SYNCED == _DEFAULT_SYNCED:
        return _kernel_clock_synced()
    return False


class Locked(Exception):
    """Developer mode stays on here."""


# ── the code (dev/couchmix-dev works it out the same way) ──

def commit(nc):
    return hashlib.sha256(b"couchmix-pair-commit\0" + nc).hexdigest()


def lp(b):
    return len(b).to_bytes(4, "big") + b


def pair_code(client_blob, host_blob, console_id, nc, ns, access="full"):
    """The six digits both ends show: everything the pairing binds, each
    length-prefixed so no two inputs run together."""
    domain = b"couchmix-pair-development-v1\0" if access == "development" else b"couchmix-pair-v1\0"
    d = hashlib.sha256(domain + lp(client_blob) + lp(host_blob) + lp(console_id.encode())
                       + lp(nc) + lp(ns)).digest()
    return f"{int.from_bytes(d[:8], 'big') % 1_000_000:06d}"


def access_fields(access):
    """Preserve the wire format of the original full-access protocol."""
    return {"access": "development"} if access == "development" else {}


def local_networks(if_inet6="/proc/net/if_inet6", run=subprocess.run):
    """The networks this console is on: its interfaces' IPv6 prefixes and
    IPv4 subnets (a home network can hand out global addresses)."""
    nets = []
    try:
        with open(if_inet6) as f:
            for line in f:
                p = line.split()
                if len(p) >= 3 and int(p[2], 16) < 128:
                    a = ":".join(p[0][i:i + 4] for i in range(0, 32, 4))
                    nets.append(ipaddress.ip_network(f"{a}/{int(p[2], 16)}", strict=False))
    except (OSError, ValueError):
        pass
    try:
        out = run(["ip", "-o", "-4", "addr", "show"], capture_output=True, text=True, timeout=3).stdout
        for word in (out or "").split():
            if "/" in word and word.count(".") == 3:
                nets.append(ipaddress.ip_network(word, strict=False))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return nets


# A home network's own addresses, named rather than ipaddress's is_private:
# that also takes Teredo (2001::/32) and 6to4 (2002::/16), which are on the
# internet, and the documentation and benchmarking ranges.
HOME_NETS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",  # RFC 1918
    "169.254.0.0/16", "127.0.0.0/8",  # link-local, loopback
    "fc00::/7", "fe80::/10", "::1/128"))  # unique local, link-local, loopback


def nearby(addr, networks=()):
    """A computer on this network: a private (RFC 1918), unique local,
    link-local or loopback address (IPv4 inside IPv6 too), or one on a
    network this console is on. A router forwarding the port from the
    internet doesn't make one."""
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip.version == n.version and ip in n for n in (*HOME_NETS, *networks))


def clean_name(name):
    """What a computer calls itself, as the TV shows it: printable, capped."""
    return "".join(ch for ch in name if ch.isprintable()).strip()[:NAME_MAX].strip()


# ── the card (dev/kit works these out the same way) ──

def card_id(secret):
    """What the computer names the card by: sha256 of the secret, its first
    16 hex. Enough to say which card, and nothing toward the secret."""
    return hashlib.sha256(secret).hexdigest()[:16]


def card_mac(secret, nc, ns, console_id, host_key, user):
    """Reply 2's mac: the secret's word that this console, this host key
    and this user answered this computer's nonce. Each a string as sent."""
    msg = CARD_MAC + "\n".join((nc, ns, console_id, host_key, user)).encode()
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def card_ack(secret, ns):
    """Message 3: the computer's word that it holds the secret too."""
    return hmac.new(secret, CARD_ACK + ns.encode(), hashlib.sha256).hexdigest()


class Card:
    """The card's secret, as the helper left it in this user's home (path),
    and when it was first seen with the network's time (path.since, ours:
    {"id": card_id, "since": the wall clock})."""

    def __init__(self, path, log, wall=time.time, synced=None):
        self.path, self.since_path, self.log = path, path + ".since", log
        self.wall = wall
        self.synced = synced or clock_synced

    def secret(self):
        """The 32 bytes, while there's a sound secret in date; else None. One
        that isn't sound (not a file, not 64 hex) or is out of date goes."""
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        except OSError as e:
            if e.errno == errno.ELOOP:  # a symlink: not the helper's
                self.remove("link")
            else:
                self.log("devmode_card_read", ok=False, error=str(e)[:200])
            return None
        try:
            data = os.read(fd, 256) if stat.S_ISREG(os.fstat(fd).st_mode) else b""
        except OSError:
            data = b""
        finally:
            os.close(fd)
        text = data.decode("ascii", "replace").strip()
        if not HEX64.fullmatch(text):
            self.remove("bad")
            return None
        secret = bytes.fromhex(text)
        if self.expired(secret):
            self.remove("expired")
            return None
        return secret

    def expired(self, secret):
        """CARD_MAX_S since it was first seen with the clock set from the
        network. Until the clock is, it's in date: a first boot's clock is
        the image's, and the network's can be months on."""
        if not self.synced():
            return False
        cid, now = card_id(secret), self.wall()
        try:
            with open(self.since_path) as f:
                rec = json.load(f)
            since = rec.get("since") if isinstance(rec, dict) and rec.get("id") == cid else None
        except (OSError, ValueError):
            since = None
        if not isinstance(since, (int, float)) or isinstance(since, bool) or since > now + 86400:
            # First seen now (or the clock went back a long way: counted again).
            try:
                tmp = self.since_path + ".tmp"
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "w") as f:
                    json.dump({"id": cid, "since": now}, f)
                os.replace(tmp, self.since_path)
            except OSError as e:
                self.log("devmode_card_since", ok=False, error=str(e)[:200])
            return False
        return now - since >= CARD_MAX_S

    def remove(self, why, **fields):
        """The secret gone, its since with it. Said in the log if there was one."""
        gone = False
        for p in (self.path, self.since_path):
            try:
                os.remove(p)
                gone = gone or p == self.path
            except FileNotFoundError:
                pass
            except OSError as e:
                self.log("devmode_card_removed", ok=False, why=why, error=str(e)[:200])
        if gone:
            self.log("devmode_card_removed", why=why, **fields)

    def holds(self, secret):
        """The file still holds this secret (and not a newer card's)."""
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return False
        try:
            data = os.read(fd, 256)
        except OSError:
            data = b""
        finally:
            os.close(fd)
        return hmac.compare_digest(data.decode("ascii", "replace").strip(), secret.hex())


class Pairer:
    """The pairing listener, its connections, the prompt on the TV and the
    sessions waiting on it. Lives on the service's loop: sel is its
    selector, after(s, fn) its timers. on_key(key, access, name) adds a key and says if
    it did; refusal() is why no pairing now ("not_on") or None;
    console_id() the id; changed() is news; card holds the card secret."""

    def __init__(self, sel, after, on_key, changed, log, user, host, refusal, console_id, port, host_key, card):
        self.sel, self.after, self.on_key, self.changed, self.log = sel, after, on_key, changed, log
        self.user, self.host, self.refusal, self.console_id = user, host, refusal, console_id
        self.card = card
        self.host_key = host_key
        self.nonce = secrets.token_bytes
        self.want_port = self.port = port  # 0: any (tests), and port is the one it got
        self.loopback = port == 0
        self.wanted = False
        self.listener = None
        self.error = None
        self.retry_s = LISTEN_RETRY_S[0]
        self.retrying = False
        self.retry_gen = 0
        # socket -> {"buf", "peer", "n", "stage": first|reveal|after|wait|card_ack, "hello", "session"}
        self.conns = {}
        self.conn_n = 0
        self.last_try = None
        self.misses = []  # when prompts were declined or ran out, within MISSES_S
        self.cooldown_until = None
        self.networks = []  # the console's own (nearby), read as it opens and now and then after
        self.networks_at = None
        self.pending = None  # the prompt on the TV: {"session", "key", "code", "name", "peer", "until", "n"}
        # A supervisor grant for a prompt mustn't match one after a restart.
        self.prompt_n = secrets.randbits(52)
        self.sessions = {}  # session -> the reply pair_wait gets, or None while it's on the TV
        self.last = None
        self.last_n = 0
        self.spent_cards = []  # recent secrets spent by card_done (prevents duplicate concurrent acks)

    def outcome(self, result, key=None, name="", added=False, access="full"):
        """How the last pairing went, as the state has it: n counts up, so
        the launcher tells one card pairing from the next."""
        self.last_n += 1
        self.last = {"result": result, "fingerprint": key.fingerprint() if key else "",
                     "comment": key.comment if key else "", "name": name, "added": added, "n": self.last_n,
                     **access_fields(access)}

    @property
    def listening(self):
        return self.listener is not None

    def wire(self):
        p = self.pending
        return {"listening": self.listening, "port": self.port, "error": self.error,
                "pending": {"code": p["code"], "fingerprint": p["key"].fingerprint(), "comment": p["key"].comment,
                            "name": p["name"], "peer": p["peer"], "access": p["access"], "n": p["n"],
                            "for_s": max(0, math.ceil(p["until"] - time.monotonic()))} if p else None,
                "last": self.last}

    # ── the listener ──
    def want(self, on):
        """Listening while on; closed (and anything on the TV declined)
        while off. Cheap to call often."""
        if on:
            self.wanted = True
            if self.listener is None and not self.retrying:
                self.open()
        elif self.wanted or self.listener:
            self.close()

    def open(self):
        self.networks, self.networks_at = local_networks(), time.monotonic()
        try:
            self.listener = self.listen()
        except OSError as e:
            self.error = "port_busy" if e.errno == errno.EADDRINUSE else str(e)[:200]
            self.log("devmode_pair_listen", ok=False, error=self.error, retry_s=self.retry_s)
            self.retrying = True
            gen = self.retry_gen
            self.after(self.retry_s, lambda gen=gen: self.retry(gen))
            self.retry_s = min(LISTEN_RETRY_S[1], self.retry_s * 2)
            return
        self.error = None
        self.retry_s = LISTEN_RETRY_S[0]
        self.port = self.listener.getsockname()[1]
        self.sel.register(self.listener, selectors.EVENT_READ, ("dev", self.accept))
        self.log("devmode_pair_listen", ok=True, port=self.port)

    def retry(self, gen):
        if gen != self.retry_gen:
            return
        self.retrying = False
        if self.wanted and self.listener is None:
            self.open()
            self.changed()

    def listen(self):
        """Test listeners stay private. Consoles also accept IPv6 where available."""
        if not self.loopback and socket.has_dualstack_ipv6():
            try:
                s = socket.create_server(("", self.want_port), family=socket.AF_INET6,
                                         dualstack_ipv6=True)
                s.setblocking(False)
                return s
            except OSError as e:
                if e.errno == errno.EADDRINUSE:
                    raise
        s = socket.create_server(("127.0.0.1" if self.loopback else "", self.want_port))
        s.setblocking(False)
        return s

    def close(self):
        """The listener closed, its connections dropped, and a prompt on
        the TV declined (nobody allowed it)."""
        self.wanted = False
        if self.pending:
            p, self.pending = self.pending, None
            self.log("devmode_pair_answer", accept=False, why="closed", fingerprint=p["key"].fingerprint())
            self.outcome("declined", p["key"], p["name"], access=p["access"])
            self.settle(p["session"], {"ok": False, "error": "declined"})
        if self.listener:
            try:
                self.sel.unregister(self.listener)
            except (KeyError, ValueError):
                pass
            self.listener.close()
            self.listener = None
            self.port = self.want_port
            self.log("devmode_pair_listen", ok=False, closed=True)
        for s in list(self.conns):
            self.finish(s, {"ok": False, "error": "not_on"})
        self.error = None
        self.retry_gen += 1
        self.retrying = False
        self.retry_s = LISTEN_RETRY_S[0]

    # ── connections ──
    def accept(self, mask):
        try:
            s, peer = self.listener.accept()
        except (OSError, AttributeError):
            return
        s.setblocking(False)
        addr = peer[0]
        if not nearby(addr, self.networks) and time.monotonic() - (self.networks_at or 0) >= NETWORKS_S:
            # A network joined since: the console's own are read again (not
            # more often than NETWORKS_S, whoever knocks).
            self.networks, self.networks_at = local_networks(), time.monotonic()
        if not nearby(addr, self.networks):
            self.log("devmode_pair_try", peer=addr, result="not_nearby")
            self.reply_and_close(s, {"ok": False, "error": "not_nearby"})
            return
        active = sum(1 for c in self.conns.values() if c["stage"] != "wait")
        if active >= CONNS_MAX or len(self.conns) >= CONNS_MAX * 2:
            self.reply_and_close(s, {"ok": False, "error": "busy"})
            return
        self.conns[s] = {"buf": b"", "peer": addr, "n": None, "stage": "first", "hello": None, "session": None}
        self.sel.register(s, selectors.EVENT_READ, ("dev", lambda mask, s=s: self.read(s)))
        self.renew(s)

    def renew(self, s):
        """CONN_S for its next line."""
        self.conn_n += 1
        n = self.conns[s]["n"] = self.conn_n
        self.after(CONN_S, lambda: self.timeout(s, n))

    def timeout(self, s, n):
        c = self.conns.get(s)
        if c and c["n"] == n and c["stage"] != "wait":
            self.log("devmode_pair_try", peer=c["peer"], result="timeout")
            self.drop(s)

    def drop(self, s):
        if self.conns.pop(s, None) is not None:
            try:
                self.sel.unregister(s)
            except (KeyError, ValueError):
                pass
        s.close()

    def finish(self, s, msg):
        """The last reply on a connection, and its end."""
        self.conns.pop(s, None)
        try:
            self.sel.unregister(s)
        except (KeyError, ValueError):
            pass
        self.reply_and_close(s, msg)

    @staticmethod
    def say(s, msg):
        """One reply on a connection that stays open: it's small, so a
        moment's blocking send."""
        try:
            s.setblocking(True)
            s.settimeout(1.0)
            s.sendall((json.dumps(msg) + "\n").encode())
            s.setblocking(False)
            return True
        except OSError:
            return False

    @staticmethod
    def reply_and_close(s, msg):
        try:
            s.setblocking(True)
            s.settimeout(1.0)
            s.sendall((json.dumps(msg) + "\n").encode())
        except OSError:
            pass
        s.close()

    def read(self, s):
        c = self.conns.get(s)
        if c is None:
            return
        try:
            data = s.recv(65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b""
        if not data:
            return self.drop(s)
        if c["stage"] == "wait":
            return  # waiting for the TV: nothing more is read
        c["buf"] += data
        while self.conns.get(s) is c and c["stage"] != "wait":
            if b"\n" not in c["buf"]:
                if len(c["buf"]) > LINE_MAX:
                    self.finish(s, {"ok": False, "error": "bad_request", "detail": "too long"})
                return
            line, c["buf"] = c["buf"].split(b"\n", 1)
            if len(line) > LINE_MAX:
                return self.finish(s, {"ok": False, "error": "bad_request", "detail": "too long"})
            self.line(s, c, line)

    def line(self, s, c, line):
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            msg = None
        if not isinstance(msg, dict):
            self.log("devmode_pair_try", peer=c["peer"], result="bad_request")
            return self.finish(s, {"ok": False, "error": "bad_request"})
        if "pair_wait" in msg and c["stage"] in ("first", "after"):
            return self.wait(s, c, msg["pair_wait"])
        if c["stage"] == "card_ack" and "card_ack" in msg:
            return self.finish(s, self.card_done(c, msg))
        if c["stage"] == "first" and "card" in msg:
            reply = self.card_hello(c, msg)
            nxt = "card_ack"
        elif c["stage"] == "first" and "pair" in msg:
            reply = self.hello(c, msg)
            nxt = "reveal"
        elif c["stage"] == "reveal" and "reveal" in msg:
            reply = self.reveal(c, msg)
            nxt = "after"
        else:
            self.log("devmode_pair_try", peer=c["peer"], result="bad_request", stage=c["stage"])
            return self.finish(s, {"ok": False, "error": "bad_request"})
        if not reply.get("ok"):
            return self.finish(s, reply)
        c["stage"] = nxt
        if not self.say(s, reply):
            return self.drop(s)
        self.renew(s)

    # ── the messages ──
    def hello(self, c, msg):
        """Message 1: the computer's key and its commitment. The refusals
        that cost nothing first, then the try (counted), then the key."""
        peer = c["peer"]
        why = self.refusal()
        if why:
            self.log("devmode_pair_try", peer=peer, result=why)
            return {"ok": False, "error": why}
        now = time.monotonic()
        if self.cooldown_until is not None and now < self.cooldown_until:
            self.log("devmode_pair_try", peer=peer, result="slow_down", cooldown=True)
            return {"ok": False, "error": "slow_down", "retry_s": math.ceil(self.cooldown_until - now)}
        if self.pending:
            self.log("devmode_pair_try", peer=peer, result="busy")
            return {"ok": False, "error": "busy"}
        if self.last_try is not None and now - self.last_try < TRY_GAP_S:
            self.log("devmode_pair_try", peer=peer, result="slow_down")
            return {"ok": False, "error": "slow_down", "retry_s": math.ceil(TRY_GAP_S - (now - self.last_try))}
        self.last_try = now
        name, access = msg.get("name"), msg.get("access", "full")
        if msg.get("pair") != 1 or isinstance(msg.get("pair"), bool) or not isinstance(msg.get("key"), str) \
                or not isinstance(msg.get("commit"), str) or not HEX64.fullmatch(msg["commit"]) \
                or not (name is None or isinstance(name, str)) or access not in ("full", "development"):
            self.log("devmode_pair_try", peer=peer, result="bad_request")
            return {"ok": False, "error": "bad_request"}
        try:
            key = devhelper.parse_key(msg["key"])
            if access == "development" and key.kind != "ssh-ed25519":
                raise ValueError("Game development requires a dedicated ed25519 key.")
        except ValueError as e:
            self.log("devmode_pair_try", peer=peer, result="bad_key", detail=str(e)[:200])
            return {"ok": False, "error": "bad_key", "detail": str(e)[:200]}
        host = self.read_host_key()
        if host is None:
            self.log("devmode_pair_try", peer=peer, result="no_host_key", path=self.host_key)
            return {"ok": False, "error": "no_host_key"}
        cid = self.console_id()
        if not cid:
            self.log("devmode_pair_try", peer=peer, result="no_id")
            return {"ok": False, "error": "no_id"}
        ns = self.nonce(32)
        c["hello"] = {"key": key, "commit": msg["commit"], "name": clean_name(name or ""), "host": host,
                      "id": cid, "ns": ns, "access": access}
        self.log("devmode_pair_try", peer=peer, result="hello", fingerprint=key.fingerprint(), comment=key.comment)
        return {"ok": True, "id": cid, "host_key": self.host_key_line(host),
                "nonce": ns.hex(), "user": self.user, **access_fields(access)}

    def host_key_line(self, host):
        return f"{host.kind} {base64.b64encode(host.blob).decode()}"

    # ── the card ──
    def card_hello(self, c, msg):
        """The card's message 1: no prompt, so none of the prompt's limits;
        the secret is the proof. A card that isn't this one's, or no card,
        is no_card either way."""
        peer = c["peer"]
        why = self.refusal()
        if why:
            self.log("devmode_card_try", peer=peer, result=why)
            return {"ok": False, "error": why}
        name, cid, nc = msg.get("name"), msg.get("card_id"), msg.get("nonce")
        if msg.get("card") != 1 or isinstance(msg.get("card"), bool) or not isinstance(cid, str) \
                or not HEX16.fullmatch(cid) or not isinstance(nc, str) or not HEX64.fullmatch(nc) \
                or not (name is None or isinstance(name, str)):
            self.log("devmode_card_try", peer=peer, result="bad_request")
            return {"ok": False, "error": "bad_request"}
        secret = self.card.secret()
        if secret is None or not hmac.compare_digest(card_id(secret), cid):
            self.log("devmode_card_try", peer=peer, result="no_card")
            return {"ok": False, "error": "no_card"}
        host = self.read_host_key()
        if host is None:
            self.log("devmode_card_try", peer=peer, result="no_host_key", path=self.host_key)
            return {"ok": False, "error": "no_host_key"}
        console = self.console_id()
        if not console:
            self.log("devmode_card_try", peer=peer, result="no_id")
            return {"ok": False, "error": "no_id"}
        ns, hk = self.nonce(32).hex(), self.host_key_line(host)
        c["hello"] = {"secret": secret, "ns": ns, "name": clean_name(name or "")}
        self.log("devmode_card_try", peer=peer, result="hello", name=c["hello"]["name"])
        return {"ok": True, "id": console, "host_key": hk, "user": self.user, "nonce": ns,
                "mac": card_mac(secret, nc, ns, console, hk, self.user)}

    def card_done(self, c, msg):
        """The card's message 3: the computer holds the secret too, and has
        pinned the host key. The secret is spent, and the TV says so."""
        h, peer = c["hello"], c["peer"]
        ack = msg.get("card_ack")
        if not isinstance(ack, str) or not HEX64.fullmatch(ack) or not hmac.compare_digest(ack, card_ack(h["secret"], h["ns"])):
            self.log("devmode_card_try", peer=peer, result="bad_ack")
            return {"ok": False, "error": "bad_ack"}
        if self.refusal():  # off meanwhile: its secret went with it
            return {"ok": False, "error": "not_on"}
        if h["secret"] in self.spent_cards:
            self.log("devmode_card_try", peer=peer, result="no_card")
            return {"ok": False, "error": "no_card"}
        if self.card.holds(h["secret"]):
            self.card.remove("used")
        self.spent_cards = (self.spent_cards + [h["secret"]])[-8:]
        self.log("devmode_card_try", peer=peer, result="paired", name=h["name"])
        self.outcome("card", name=h["name"], added=True)
        self.changed()
        return {"ok": True}

    def read_host_key(self):
        """sshd's ed25519 host key (world-readable), or None: none yet, or
        not one."""
        try:
            with open(self.host_key) as f:
                k = devhelper.parse_key(f.read(devhelper.KEY_LINE_MAX + 1))
        except (OSError, UnicodeDecodeError, ValueError):
            return None
        return k if k.kind == "ssh-ed25519" else None

    def reveal(self, c, msg):
        """Message 3: the computer's nonce, which must be the one it
        committed to. Then the prompt goes on the TV."""
        h, peer = c["hello"], c["peer"]
        r = msg.get("reveal")
        if not isinstance(r, str) or not HEX64.fullmatch(r):
            self.log("devmode_pair_try", peer=peer, result="bad_request", stage="reveal")
            return {"ok": False, "error": "bad_request"}
        nc = bytes.fromhex(r)
        if not hmac.compare_digest(commit(nc), h["commit"]):
            self.log("devmode_pair_try", peer=peer, result="bad_reveal")
            return {"ok": False, "error": "bad_reveal"}
        why = self.refusal()
        if why:
            self.log("devmode_pair_try", peer=peer, result=why, stage="reveal")
            return {"ok": False, "error": why}
        if self.pending:  # another computer's prompt went up meanwhile
            self.log("devmode_pair_try", peer=peer, result="busy", stage="reveal")
            return {"ok": False, "error": "busy"}
        key = h["key"]
        session = secrets.token_hex(16)
        self.prompt_n += 1
        n = self.prompt_n
        self.pending = {"session": session, "key": key, "name": h["name"], "n": n, "access": h["access"],
                        "code": pair_code(key.blob, h["host"].blob, h["id"], nc, h["ns"], h["access"]),
                        "peer": peer.split("%", 1)[0].removeprefix("::ffff:"), "until": time.monotonic() + PROMPT_S}
        self.sessions[session] = None
        self.after(PROMPT_S, lambda: self.expire(n))
        # Never the code.
        self.log("devmode_pair_prompt", peer=peer, fingerprint=key.fingerprint(), comment=key.comment,
                 name=h["name"], for_s=PROMPT_S)
        self.changed()
        return {"ok": True, "pending": True, "session": session, "for_s": int(PROMPT_S), **access_fields(h["access"])}

    def wait(self, s, c, session):
        """Message 5: the outcome, now if it's decided, else once it is."""
        if not isinstance(session, str):
            return self.finish(s, {"ok": False, "error": "bad_request"})
        if session not in self.sessions:
            self.log("devmode_pair_try", peer=c["peer"], result="unknown_session")
            return self.finish(s, {"ok": False, "error": "unknown_session"})
        reply = self.sessions[session]
        if reply is not None:
            return self.finish(s, reply)
        c["stage"], c["session"] = "wait", session

    # ── the TV's answer ──
    def expire(self, n):
        p = self.pending
        if p and p["n"] == n:
            self.pending = None
            self.log("devmode_pair_answer", accept=False, why="expired", fingerprint=p["key"].fingerprint())
            self.outcome("expired", p["key"], p["name"], access=p["access"])
            self.miss()
            self.settle(p["session"], {"ok": False, "error": "expired"})
            self.changed()

    def decide(self, accept):
        """Allow (accept) or Don't allow, on the TV, for the computer
        waiting there. (ok, error)."""
        p = self.pending
        if not p:
            return False, "not_pending"
        # Authorization can outlast the timer while the service is checking it.
        if time.monotonic() >= p["until"]:
            self.expire(p["n"])
            return False, "expired"
        self.pending = None
        key = p["key"]
        fp = key.fingerprint()
        if not accept:
            self.log("devmode_pair_answer", accept=False, fingerprint=fp)
            self.outcome("declined", key, p["name"], access=p["access"])
            self.miss()
            self.settle(p["session"], {"ok": False, "error": "declined"})
            self.changed()
            return True, None
        try:
            added = self.on_key(key, p["access"], p["name"])
        except OSError as e:
            error = "key_in_use" if isinstance(e, devhelper.KeyInUse) else "write_failed"
            self.log("devmode_pair_answer", accept=True, peer=p["peer"], result=error, error=str(e)[:200])
            self.outcome(error, key, p["name"], access=p["access"])
            self.settle(p["session"], {"ok": False, "error": error, "detail": str(e)[:200]})
            self.changed()
            return (False, error) if error == "key_in_use" else (True, None)
        self.log("devmode_pair_answer", accept=True, peer=p["peer"], fingerprint=fp, comment=key.comment,
                 name=p["name"], added=added)
        self.outcome("added", key, p["name"], added, p["access"])
        self.settle(p["session"], {"ok": True, "added": added, "user": self.user, "host": self.host,
                                   "id": self.console_id(), "fingerprint": fp, **access_fields(p["access"])})
        self.changed()
        return True, None

    def miss(self):
        """A prompt declined or run out: MISSES_MAX of those in MISSES_S
        and the TV gets a rest."""
        now = time.monotonic()
        self.misses = [t for t in self.misses if now - t < MISSES_S] + [now]
        if len(self.misses) >= MISSES_MAX:
            self.misses = []
            self.cooldown_until = now + COOLDOWN_S
            self.log("devmode_pair_cooldown", for_s=COOLDOWN_S)

    def settle(self, session, reply):
        """A session's outcome: to whoever's waiting on it, and kept KEPT_S
        for whoever asks after."""
        self.sessions[session] = reply
        for s, c in list(self.conns.items()):
            if c["stage"] == "wait" and c["session"] == session:
                self.finish(s, reply)
        self.after(KEPT_S, lambda: self.sessions.pop(session, None))


class DevMode:
    """The state, the jobs that turn it on and off (on a thread of their
    own: systemctl waits for the helper), and the Pairer, which listens
    while it's on (sync, on the loop). The card's secret is beside the
    keys: ~/.config/couchmix/dev-card-secret for ~/.ssh/authorized_keys."""

    def __init__(self, run, log, changed, sel, after, keys_path=None, paths=None, helper=HELPER, port=PORT,
                 groups=None, host_key=HOST_KEY, console_id=lambda: None):
        self.run, self.log, self.changed = run, log, changed
        self.after = after
        self.paths = paths or devhelper.Paths()
        self.helper = helper
        self.user = pwd.getpwuid(os.getuid()).pw_name
        self.keys_path = keys_path or os.path.join(os.path.expanduser("~"), ".ssh", "authorized_keys")
        self.host = socket.gethostname().split(".")[0]
        self.groups = groups
        self.lock = threading.Lock()
        self.status = {}
        self.busy = None
        self.error = None
        keys_dir = os.path.dirname(self.keys_path)
        card_path = os.path.join(os.path.dirname(keys_dir), CARD_SECRET.removeprefix("~" + os.sep))
        self.card = Card(card_path, log)
        self.card_checking = False  # check_card's round started (by the first sync)
        self.state_checking = False  # check_state's round started (catches late boot updates)
        self._state_sig = None
        self.pairer = Pairer(sel, after, self.add_key, changed, log, self.user, self.host, self.refusal, console_id,
                             port, host_key, self.card)
        self.thread = None

    # ── the state ──
    def _stat_state(self):
        out = []
        for p in (self.paths.state, self.paths.marker, self.keys_path):
            try:
                st = os.stat(p, follow_symlinks=False)
                out.append((st.st_ctime_ns, st.st_size, st.st_ino))
            except OSError:
                out.append(None)
        return tuple(out)

    def read(self):
        """Read the current SSH service state and authorized key count."""
        sig = self._stat_state()
        st = self.read_hardware()
        with self.lock:
            # Refresh the parent's review even when one key replaces another.
            changed = self._state_sig is None or self._state_sig[-1] != sig[-1]
            st["keys_revision"] = self.status.get("keys_revision", 0) + int(changed)
            self.status = st
            self._state_sig = sig
        return st

    def read_hardware(self):
        s = devhelper.read_json(self.paths.state)
        why = devhelper.locked_why(self.user, self.paths, self.groups)
        available = os.path.exists(self.helper) or bool(why)
        r = None
        if available:  # elsewhere (the sims) SSH is nothing of developer mode's
            try:
                r = self.run(["systemctl", "is-active", "ssh.service"], capture_output=True, text=True, timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        ssh = (r.stdout or "").strip() or None if r is not None else None
        x = s.get("extras") if isinstance(s.get("extras"), dict) else {}
        system, system_how = devhelper.system_access(s, why)
        st = {"available": available, "on": bool(s.get("on")) or bool(why),
              "locked": why, "how": s.get("how") if s.get("how") in HOWS else None, "ssh": ssh,
              "keys": devhelper.count_keys(self.keys_path),
              "development_keys": devhelper.count_keys(self.keys_path, development=True), "system": bool(system),
              "system_how": str(system_how)[:20] if system and system_how else None,
              "extras": x.get("state") if x.get("state") in ("none", "installed", "failed") else "none",
              "extras_error": str(x["error"])[:300] if x.get("error") else None}
        if why:
            st["extras"], st["extras_error"] = "none", None  # setup.sh's, not developer mode's
        return st

    def sync(self):
        """On the loop, whenever the state may have moved: the pairing
        listener up while developer mode is on, closed while it's off or
        going off."""
        with self.lock:
            on, busy = bool(self.status.get("on")), self.busy
        self.pairer.want(on and busy != "off")
        if not self.card_checking:
            self.card_checking = True
            self.check_card()
        if not self.state_checking:
            self.state_checking = True
            self.after(STATE_CHECK_S, self.check_state)

    def check_state(self):
        """Notice later changes to the state file, marker or authorized keys."""
        with self.lock:
            busy, prev_sig, prev = self.busy, self._state_sig, dict(self.status)
        if not busy and self._stat_state() != prev_sig:
            if self.read() != prev:
                self.changed()
        self.after(STATE_CHECK_S, self.check_state)

    def check_card(self):
        """Every CARD_CHECK_S, on the loop: a card nobody paired with goes
        once it's out of date, whether or not anyone asks (Card.secret
        removes it then)."""
        self.card.secret()
        self.after(CARD_CHECK_S, self.check_card)

    @property
    def listening(self):
        return self.pairer.listening

    def refusal(self):
        """Why a computer can't pair now, or None. The first-time setup
        isn't a reason: the prompt goes over its screens."""
        if not self.status.get("on"):
            return "not_on"
        return None

    def wire(self):
        """Developer mode state for the launcher, including ongoing status updates."""
        with self.lock:
            st = dict(self.status)
            busy, error = self.busy, self.error
        return {**st, "busy": busy, "error": error, "user": self.user, "host": self.host,
                "pair": self.pairer.wire()}

    # ── on and off ──
    def turn(self, on):
        """(ok, error). The job goes on a thread; the state says how it went."""
        if self.busy:
            return False, "busy"
        st = self.read()  # as it is now: setup.sh may have marked it since
        if not st.get("available"):
            return False, "not_installed"
        if not on and st.get("locked"):
            return False, "locked"
        if on and st.get("locked"):
            return True, None  # on already, for good: nothing to do
        if not on:
            self.pairer.want(False)  # nobody new pairs while it goes
        with self.lock:
            self.busy, self.error = ("on" if on else "off"), None
        self.log("devmode_turn", on=on)
        self.thread = threading.Thread(target=self.job, args=(on,), name="devmode", daemon=True)
        self.thread.start()
        return True, None

    def job(self, on):
        err = None
        try:
            if not on:
                if devhelper.locked_why(self.user, self.paths, self.groups):
                    raise Locked()  # marked since: nothing goes
                # The keys go first, as this user, and the card's secret:
                # whatever the helper manages after, nobody new gets in.
                for p in (self.keys_path, self.keys_path + "2"):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
                self.card.remove("off")
            r = self.run(["systemctl", "--no-ask-password", "start", UNIT.format("on" if on else "off")],
                         capture_output=True, text=True, timeout=JOB_S)
            if r.returncode != 0:
                text = (r.stderr or "").strip()
                if "not found" in text or "not loaded" in text:
                    err = "not_installed"
                elif "interactive authentication" in text.lower() or "access denied" in text.lower():
                    err = "not_allowed"
                else:
                    err = "failed"
                self.log("devmode_job", on=on, ok=False, rc=r.returncode, stderr=text[-300:])
        except subprocess.TimeoutExpired:
            err = "timeout"
        except Locked:
            err = "locked"
        except OSError as e:
            err = "failed"
            self.log("devmode_job", on=on, ok=False, error=str(e)[:200])
        st = self.read()
        if err is None and bool(st.get("on")) != on:
            err = "failed"  # the unit ran, and it isn't so
        if err is None:
            self.log("devmode_job", on=on, ok=True, ssh=st.get("ssh"), extras=st.get("extras"))
        with self.lock:
            self.busy, self.error = None, err
        self.changed()

    # ── approved computers ──
    def review(self, revoke=None, *, development=False):
        """Return the current credentials even after a partial revocation."""
        if not self.status.get("available"):
            return ({"ok": False, "error": "not_installed"} if revoke is not None
                    else {"ok": True, "keys": [], "keys_revision": 0})
        error = self.revoke(revoke, development=development) if revoke is not None else None
        names = {}
        try:
            keys = devhelper.installed_keys(self.keys_path, development=development, names=names)
        except OSError as e:
            self.log("devmode_keys_failed", error=str(e)[:200])
            return {"ok": False, "error": error or "read_failed"}
        last = self.pairer.last or {}
        if not development and last.get("result") == "added" and last.get("access") != "development":
            names[last["fingerprint"]] = last["name"]
        result = {"ok": not error, "keys_revision": self.status.get("keys_revision", 0),
                  "keys": [{"fingerprint": fp, "comment": comment, "name": names.get(fp, "")}
                           for fp, comment in keys.items()]}
        if error:
            result["error"] = error
        if error == "session_close_failed":
            result["detail"] = "Key removed. Restart the console to close any remaining connections."
        return result

    def revoke(self, fingerprint, *, development=False):
        if self.busy:
            return "busy"
        try:
            if not devhelper.revoke_key(self.keys_path, fingerprint, development=development):
                return "key_not_found"
        except OSError as e:
            self.log("devmode_revoke_failed", error=str(e)[:200])
            return "write_failed"
        if self.pairer.pending and self.pairer.pending["key"].fingerprint() == fingerprint:
            self.pairer.decide(False)
        if development:
            # Each installed development agent checks its own grant. The
            # supervisor gets a recheck request on the keys_revision change.
            self.log("development_revoke", fingerprint=fingerprint)
            self.read()
            return None
        # OpenSSH doesn't identify the key in a running session. Stop the
        # console user's SSH workers after removing the key. The root listener
        # stays up and other authorized computers can reconnect immediately.
        try:
            r = self.run(["pkill", "-KILL", "-u", str(os.getuid()), "-x", "sshd|sshd-session"],
                         capture_output=True, timeout=3)
            closed = r.returncode in (0, 1)  # no matching sessions is fine
        except (OSError, subprocess.TimeoutExpired):
            closed = False
        self.log("devmode_revoke", fingerprint=fingerprint, sessions_closed=closed)
        self.read()
        return None if closed else "session_close_failed"

    # ── pairing ──
    def answer(self, accept):
        """Allow or Don't allow, for the computer waiting on the TV."""
        return self.pairer.decide(accept)

    def add_key(self, key, access, name):
        added = devhelper.add_key(self.keys_path, key, development=access == "development", name=name)
        self.read()
        return added

    def close(self):
        self.pairer.close()
        if self.thread:
            self.thread.join(1)
