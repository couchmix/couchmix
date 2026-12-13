#!/usr/bin/env python3
"""The Pi's claim: who is using the Pi for tests, and until when.

People and Claude sessions share the Pi. Whoever deploys to it or runs the
soak or a hardware check on it claims it first, with setup/claim.sh
from the Mac, and releases it after. The claim is ~/couchmix/claim.json on
the Pi:

  {"who": "<who>", "what": "<what>", "until": <epoch s>, "since": <epoch s>}

soak.py and the deploy scripts (setup/deploy.sh, launcher/deploy.sh, system/deploy.sh) wait
while someone else holds an unexpired claim, and say who and what;
--no-wait gives up instead (exit 75). An expired claim counts as none.
--who (or $COUCHMIX_WHO) is your own name on it, so your claim doesn't
stop you. A name is one session's or agent's alone: under the same name,
two don't wait for each other.

On the Pi (setup/claim.sh runs it there over ssh, with --no-wait, and does
the waiting on the Mac, so an interrupted claim.sh leaves nothing behind
that would take the Pi later):

  claim.py                            who holds it
  claim.py WHO WHAT MINUTES           take it, or renew your own
  claim.py release WHO [--force]      give it back (--force: someone else's)
  claim.py wait [WHO]                 wait until no one else holds it

Taking it, and wait, wait while someone else holds it, or exit 75 with
--no-wait. Standard library only; the times are the Pi's clock.
"""

import argparse
import contextlib
import fcntl
import json
import os
import socket
import sys
import time

GAVE_UP = 75  # EX_TEMPFAIL: someone else holds the Pi, try later
POLL_S = 10.0
IDLE_LEASE_MAX_S = 7 * 86400


def default_system_socket():
    env = os.environ.get("COUCHMIX_SYSTEM_SOCKET")
    if env:
        return env
    candidates = []
    rt = os.environ.get("XDG_RUNTIME_DIR")
    if rt:
        candidates.append(os.path.join(rt, "couchmix-system.sock"))
    candidates.append(f"/run/user/{os.getuid()}/couchmix-system.sock")
    candidates.append("/tmp/couchmix-system.sock")
    for p in candidates:
        if os.path.exists(p):
            return p
    return candidates[0]


def inhibit_idle(seconds, *, reason="claim", key="claim", sock_path=None):
    """Best-effort timed idle-power lease (or release when seconds == 0) on
    couchmix-system so a claimed console doesn't auto-sleep or auto-shut down."""
    path = sock_path or default_system_socket()
    if not path or not os.path.exists(path):
        return False
    secs = 0 if seconds <= 0 else min(max(1, int(seconds + 0.5)), IDLE_LEASE_MAX_S)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(1.0)
        s.connect(path)
        s.sendall((json.dumps({"cmd": "inhibit_idle", "key": key, "reason": reason, "seconds": secs}) + "\n").encode())
        buf = b""
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            s.settimeout(max(0.05, deadline - time.monotonic()))
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                msg = json.loads(line)
                if msg.get("reply_to") == "inhibit_idle":
                    return bool(msg.get("ok"))
    except (OSError, ValueError):
        return False
    finally:
        try:
            s.close()
        except OSError:
            pass
    return False


def default_path():
    return os.path.expanduser("~/couchmix/claim.json")


def read(path=None):
    """The claim as a dict, or None: no file, or one that isn't a claim
    (said on stderr, and counted as none)."""
    path = path or default_path()
    try:
        with open(path) as f:
            c = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        print(f"{path}: not a claim ({e}); taking it as none", file=sys.stderr)
        return None
    if not isinstance(c, dict) or not isinstance(c.get("until"), (int, float)):
        print(f"{path}: not a claim (no until); taking it as none", file=sys.stderr)
        return None
    return c


def live(c, now=None):
    """The claim if it hasn't expired, else None."""
    if c and c["until"] > (time.time() if now is None else now):
        return c
    return None


def holder(path=None, now=None):
    return live(read(path), now)


def theirs(c, me):
    """Whether claim c stops `me`: it's live and not in my name."""
    return bool(c) and (not me or c.get("who") != me)


def when(t, now=None):
    now = time.time() if now is None else now
    fmt = "%H:%M" if time.localtime(t)[:3] == time.localtime(now)[:3] else "%Y-%m-%d %H:%M"
    return time.strftime(fmt, time.localtime(t))


def describe(c, me=None):
    """One line, the same on every poll while the claim doesn't change."""
    s = f"The Pi is claimed by {c.get('who')!r} for {c.get('what')!r} until {when(c['until'])}."
    if not me:
        s += " If that's you, pass your name (--who, or COUCHMIX_WHO)."
    return s


def say(line):
    print(line, flush=True)


def wait_turn(me=None, no_wait=False, path=None, log=say, poll=None):
    """Return True once no one but `me` holds an unexpired claim; at once if
    no one does. With no_wait, False instead of waiting. Says who holds it,
    once, and again whenever the claim changes."""
    said = None
    while True:
        c = holder(path)
        if not theirs(c, me):
            if said:
                log("The Pi's claim is gone; going on.")
            return True
        line = describe(c, me)
        if line != said:
            log(line if no_wait or said else line + " Waiting; --no-wait gives up instead.")
            said = line
        if no_wait:
            return False
        time.sleep(POLL_S if poll is None else poll)


# ─── for the soak ────────────────────────────────────────────────────────


def add_args(p):
    p.add_argument("--who", default=os.environ.get("COUCHMIX_WHO") or None,
                   help="your name on the Pi's claim (setup/claim.sh), so your own claim doesn't stop "
                        "you; default $COUCHMIX_WHO")
    p.add_argument("--no-wait", action="store_true",
                   help=f"exit {GAVE_UP} when someone else holds the Pi's claim, instead of waiting")


def require(args):
    """Wait for our turn on the Pi, or exit 75 with --no-wait."""
    if not wait_turn(args.who, args.no_wait):
        say("Giving up (--no-wait).")
        sys.exit(GAVE_UP)


# ─── taking and releasing ────────────────────────────────────────────────


@contextlib.contextmanager
def locked(path):
    """Two takers at once: one wins. Readers need no lock: writes rename."""
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, ".claim.lock"), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def write(path, c):
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(c, f)
        f.write("\n")
    os.replace(tmp, path)


def try_take(who, what, minutes, path=None, now=None):
    """(True, claim) if it's now ours, or (False, the holder's claim)."""
    path = path or default_path()
    with locked(path):
        now = time.time() if now is None else now
        c = live(read(path), now)
        if theirs(c, who):
            return False, c
        mine = {"who": who, "what": what, "until": int(now + minutes * 60 + 0.5),
                "since": c["since"] if c and "since" in c else int(now)}
        write(path, mine)
        return True, mine


def release(who, force=False, path=None):
    """(True, message) if there's no claim of anyone else's left, or
    (False, message) if someone else's live claim stays."""
    path = path or default_path()
    with locked(path):
        c = read(path)
        if c is None and not os.path.exists(path):
            return True, "No claim."
        if live(c) and theirs(c, who) and not force:
            return False, describe(c, who) + " Not yours to release (--force releases it all the same)."
        os.unlink(path)
        if live(c) and theirs(c, who):
            return True, f"Released {c.get('who')!r}'s claim."
        return True, "Released."


# ─── command line ─────────────────────────────────────────────────────────


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="claim.py", description=__doc__.split("\n")[0],
        usage="claim.py [WHO WHAT MINUTES | release WHO [--force] | wait [WHO]] [--no-wait]")
    p.add_argument("words", nargs="*", help=argparse.SUPPRESS)
    p.add_argument("--no-wait", action="store_true", help=f"exit {GAVE_UP} instead of waiting")
    p.add_argument("--force", action="store_true", help="release: someone else's claim too")
    p.add_argument("--file", default=None, help="the claim (default ~/couchmix/claim.json)")
    p.add_argument("--system-socket", default=None, help="couchmix-system socket for idle-power leases")
    a = p.parse_intermixed_args(argv)
    w = a.words

    if not w:
        c = read(a.file)
        if live(c):
            left = (c["until"] - time.time()) / 60
            print(f"{c.get('who')!r} holds the Pi for {c.get('what')!r} until {when(c['until'])} "
                  f"({left:.0f} min left).")
        elif c:
            print(f"No claim ({c.get('who')!r}'s ran out at {when(c['until'])}).")
        else:
            print("No claim.")
        return 0
    if w[0] == "release" and len(w) == 2:
        ok, msg = release(w[1], a.force, a.file)
        if ok:
            inhibit_idle(0, reason=f"claim:{w[1]}", key="claim", sock_path=a.system_socket)
        print(msg)
        return 0 if ok else 1
    if w[0] == "wait" and len(w) <= 2:
        return 0 if wait_turn(w[1] if len(w) == 2 else None, a.no_wait, a.file) else GAVE_UP
    if len(w) == 3:
        who, what, minutes = w
        try:
            minutes = float(minutes)
        except ValueError:
            p.error(f"MINUTES is a number, not {minutes!r}")
        if not who.strip() or not what.strip() or not 0 < minutes < float("inf"):
            p.error("WHO and WHAT can't be empty, and MINUTES is more than 0")
        while True:
            ok, c = try_take(who, what, minutes, a.file)
            if ok:
                inhibit_idle(minutes * 60, reason=f"claim:{who}", key="claim", sock_path=a.system_socket)
                print(f"Claimed by {who!r} for {what!r} until {when(c['until'])}.")
                return 0
            if not wait_turn(who, a.no_wait, a.file):
                return GAVE_UP
    p.error("expected nothing, WHO WHAT MINUTES, release WHO, or wait [WHO]")


if __name__ == "__main__":
    sys.exit(main())
