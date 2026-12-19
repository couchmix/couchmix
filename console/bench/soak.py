#!/usr/bin/env python3
"""Hours of play against the live console, sampled.

  soak.py run [--hours 7] [--seed 1] [--pad uinput|none] [--scale 1] [...]
  soak.py summarize <run dir>        (re)writes <run dir>/soak.md
  soak.py clean                      removes the soak's games from the library after
  soak.py leak --mb-per-min 1        a process that only grows, to try the sampler on

It talks to the running services through the supervisor's socket, a
uinput pad and the services' JSON-lines logs, on a live development
console.

The driver plays one game after another, with a fixed seed choosing what
happens:
  - a diagnostic game from --games-dir, copied into a dedicated Local Dev
    folder and registered with the supervisor;
  - 20-120 s of play (--play), a pad pressing buttons, the d-pad and the
    sticks a few times a second;
  - Home 1-5 times per game: Resume (A on the suspended game, first on
    home), or browse along home's row and back first;
  - Close game (Options, then A: the supervisor's Quit); then the save is
    checked.
On its own clock (--every, --scale), between games or in the middle of one:
  - every ~20 min: register a diagnostic folder, remove it, then register it again;
  - every ~10 min: unplug the pad and plug it back, mid-game and in the
    library in turn;
  - every ~30 min: SIGKILL the launcher; every ~90 min: the supervisor.
    Both need the systemd units, which restart them; never more often than
    every 30 s, so they can't reach the units' start limit (KILL_MIN_S);
    none after --kill-until of the run, which leaves each a long life for
    its trend (see LONG_LIFE_S).
Every action has a deadline (--deadline-scale stretches them). A missed
one is a failure: written with a snapshot of every service and its recent
log lines, then the console is brought back to the library and the run
goes on. A watchdog thread ends the run (stacks dumped, exit 3) if the
driver or the sampler stalls for --stall seconds; it quits the game and
writes the summary first. At its end, stopped or stalled, the run leaves
no game running and no pad plugged in (a SIGKILL can leave the game); the
planted leak ends with it however it ends.

The sampler (its own thread, every --sample-every s) reads /proc, the
units, the logs since the last sample, and the disk: per service (the
supervisor, launcher, couchmix-input, couchmix-system, couchmix-bt, labwc,
PipeWire and the game) PSS, RSS, anonymous memory, open files and
threads; results/ and runs/, the library, saves and free disk;
temperature and throttling; the launcher's dropped frames; saves written; unit restarts; OOM kills (the user
manager's memory.events and the supervisor's terminated reasons); and any
line couchmix-reboot@ adds to results/reboot.log.

run and clean wait while someone else holds the Pi's claim
(setup/claim.py): --who is yours, --no-wait gives up (exit 75).

A run writes <results>/soak-<time>/: run.json, samples.jsonl,
actions.jsonl, failures.jsonl, soak.log, and soak.md at the end (see
summarize). Standard library only, but the pad needs python3-evdev.
"""

import argparse
import functools
import json
import math
import os
from pathlib import Path
import platform
import random
import re
import select
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections import Counter, deque

HERE = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, CONSOLE)
from couchmix_bench import Pad, Sup, claim  # noqa: E402
from runner.saves import scan as scan_saves  # noqa: E402

SOAK_MARKER = ".couchmix-soak"
PAD_KEY = "couchmix-soak/pad0"
GAME_COMM = "bwrap"  # a game's jail: bwrap and its reaper, the game under them
# The supervisor's saved event for a save written on Quit comes a poll or
# two (0.25 s each) after the game has gone: the quit waits this long for it.
QUIT_SAVE_WAIT_S = 2.0

EVERY = {"churn": 20 * 60, "pad_replug": 10 * 60, "kill_launcher": 30 * 60, "kill_supervisor": 90 * 60}
# Where each periodic action happens, in turn.
WHERE = {"churn": ("library",), "pad_replug": ("game", "library"), "kill_launcher": ("game", "library"),
         "kill_supervisor": ("library", "game")}
OVERDUE_S = 180  # then it runs wherever the console is
# The supervisor's and launcher's units allow five starts in 60 s
# (StartLimitBurst=5, StartLimitIntervalSec=60). A kill every 30 s, 24 with
# the jitter, is three starts in any minute at most, and the recovery's
# restart of couchmix.target comes after a reset-failed, which empties the
# count.
KILL_MIN_S = 30

DEADLINES = {"launch": 30, "home": 3, "resume": 3, "browse": 6, "quit": 15, "pad_replug": 30,
             "kill_launcher": 30, "kill_supervisor": 40, "add": 90, "remove": 10, "readd": 90}

UNITS = ["couchmix-supervisor.service", "couchmix-launcher.service", "couchmix-input.service",
         "couchmix-system.service", "couchmix-bt.service"]
# name, unit, and how to find it without the unit: a cmdline regex, comm:<name> or pid:<n>
SERVICES = [("supervisor", "couchmix-supervisor.service", r"couchmix_supervisor\.py"),
            ("launcher", "couchmix-launcher.service", r"couchmix_launcher"),
            ("input", "couchmix-input.service", r"couchmix_input\.py"),
            ("system", "couchmix-system.service", r"couchmix_system"),
            ("bt", "couchmix-bt.service", r"couchmix_bt\.py"),
            ("labwc", None, "comm:labwc"),
            ("pipewire", None, "comm:pipewire"),
            ("pipewire-pulse", None, "comm:pipewire-pulse"),
            ("wireplumber", None, "comm:wireplumber")]
LOGS = {"events": "events.jsonl", "launcher": "launcher.jsonl", "input": "input.jsonl",
        "system": "system.jsonl", "bt": "bt-events.jsonl"}

# The summary's leak rules: a series is flagged when its slope over the
# run's last 2/3 is over the limit and it grew by at least "least" there,
# so a short run's noise isn't called a leak.
TRENDS = {"pss_mb": (1.0, 2.0), "fds": (1.0, 2.0), "threads": (0.5, 2.0), "procs": (0.5, 2.0)}
WARMUP_S = 300  # a restarted service's first minutes, left out of its trend
WARMUP_MAX_S = 30 * 60  # or its first half, up to this
# A service with more than one life is judged on the lives this long only.
# The launcher takes about 20 minutes to settle after it starts (in the
# sim: 294 MB at 5 min, 299 at 20, flat after): in the half-hour lives the
# soak's kills give it, settling and a leak look the same.
LONG_LIFE_S = 45 * 60
DISK_TRENDS = {"library_mb": (1.0, 2.0), "downloads_mb": (1.0, 2.0), "saves_mb": (1.0, 2.0)}
# The logs' bounds: five services' logs at 2 x 8 MiB, 100 MB of old
# runs and 48 MB for the running game's: about 230 MB.
LOG_MAX = 8 << 20
LOGS_BOUND = 230 << 20
RUNS_KEEP = 40
RUNS_MAX = 100 << 20
LOW_DISK = 1 << 30
EXPECTED_ENDS = {"quit", "exited"}
BAD_KINDS = {"events": {"command_crashed", "writer_error", "record_write_failed", "sync_failed", "library_error",
                        "raise_failed", "client_dropped"},
             "launcher": {"error", "hidden_frame", "freeze_without_clear_frame"}}


def now():
    return time.monotonic()


def ms(x):
    return None if x is None else round(x * 1000, 1)


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(round(p / 100 * (len(xs) - 1)))))]


class Stop(Exception):
    """The run is being stopped (SIGTERM, or --hours are up mid-action)."""


# ─── logs ─────────────────────────────────────────────────────────────────


def _stat(path):
    try:
        return os.stat(path)
    except OSError:
        return None


def json_record(line):
    try:
        r = json.loads(line)
    except ValueError:
        return None
    return r if isinstance(r, dict) else None


def text_line(line):
    return line.decode("utf-8", "replace").strip() or None


class Tail:
    """The records a service appends to its JSON-lines log, from where the
    log ended when the tail was made (or its top). The services rotate a
    log by renaming it to path.1: a changed inode means the rest of ours
    is there. A line not yet ended is left for the next read. parse turns
    a line into a record (None skips it): text_line for a plain log."""

    def __init__(self, path, from_start=False, parse=json_record):
        self.path = path
        self.parse = parse
        st = _stat(path)
        self.ino = st.st_ino if st else None
        self.off = st.st_size if st and not from_start else 0

    def read(self):
        st = _stat(self.path)
        if st is None:
            return []
        out = []
        if self.ino is None:
            self.ino, self.off = st.st_ino, 0
        elif st.st_ino != self.ino:
            old = _stat(self.path + ".1")
            if old is not None and old.st_ino == self.ino:
                out += self._records(self.path + ".1", self.off, whole=True)[0]
            self.ino, self.off = st.st_ino, 0
        elif st.st_size < self.off:  # replaced, and the inode handed straight back
            self.off = 0
        recs, self.off = self._records(self.path, self.off)
        return out + recs

    def _records(self, path, off, whole=False):
        try:
            with open(path, "rb") as f:
                f.seek(off)
                data = f.read()
        except OSError:
            return [], off
        end = len(data) if whole else data.rfind(b"\n") + 1
        recs = [r for r in map(self.parse, data[:end].splitlines()) if r is not None]
        return recs, off + end


class Recent:
    """A log's records since the soak started, the last few thousand of
    them, for the driver to look things up in."""

    def __init__(self, path, keep=2000):
        self.tail = Tail(path)
        self.recs = deque(maxlen=keep)

    def poll(self):
        self.recs.extend(self.tail.read())

    def all(self, kind, since, **match):
        return [r for r in self.recs if r.get("kind") == kind and r.get("t", 0) >= since
                and all(r.get(k) == v for k, v in match.items())]

    def find(self, kind, since, **match):
        found = self.all(kind, since, **match)
        return found[0] if found else None


def tail_lines(path, n=25, width=400):
    """The last n lines of a text file, each cut to width."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 64 * 1024))
            data = f.read()
    except (OSError, TypeError):
        return []
    lines = data.decode("utf-8", "replace").splitlines()[-n:]
    return [ln[:width] for ln in lines]


# ─── processes, units, disk, heat ─────────────────────────────────────────


def scan_procs():
    """{pid: (comm, cmdline)} for every process we can see."""
    out = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/comm") as f:
                comm = f.read().strip()
            with open(f"/proc/{name}/cmdline", "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
        except OSError:
            continue
        out[int(name)] = (comm, cmd)
    return out


def game_pids(procs):
    """The game's processes: each jail (bwrap, its reaper) and everything
    running in it, the game's own children too."""
    out, todo = [], [p for p, (comm, _) in procs.items() if comm == GAME_COMM]
    while todo:
        p = todo.pop()
        if p in out:
            continue
        out.append(p)
        try:
            with open(f"/proc/{p}/task/{p}/children") as f:
                todo += [int(x) for x in f.read().split()]
        except OSError:
            pass
    return sorted(out)


def match_pids(procs, how, exclude=()):
    if how.startswith("pid:"):
        pid = int(how[4:])
        return [pid] if pid in procs else []
    if how.startswith("comm:"):
        return sorted(p for p, (comm, _) in procs.items() if comm == how[5:] and p not in exclude)
    rx = re.compile(how)
    return sorted(p for p, (_, cmd) in procs.items() if cmd and rx.search(cmd) and p not in exclude)


def proc_stats(pid):
    """Memory (kB), open files and threads of one process, or None."""
    st = {}
    try:
        with open(f"/proc/{pid}/smaps_rollup") as f:
            for line in f:
                k, _, v = line.partition(":")
                if k in ("Rss", "Pss", "Private_Clean", "Private_Dirty", "Anonymous", "Swap"):
                    st[k] = int(v.split()[0])
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("Threads:"):
                    st["threads"] = int(line.split()[1])
        st["fds"] = len(os.listdir(f"/proc/{pid}/fd"))
    except (OSError, ValueError, IndexError):
        return None
    return {"pss_kb": st.get("Pss", 0), "rss_kb": st.get("Rss", 0), "anon_kb": st.get("Anonymous", 0),
            "uss_kb": st.get("Private_Clean", 0) + st.get("Private_Dirty", 0), "swap_kb": st.get("Swap", 0),
            "fds": st["fds"], "threads": st.get("threads", 0)}


def group_stats(pids):
    """proc_stats summed over a service's processes."""
    out, seen = None, []
    for pid in pids:
        s = proc_stats(pid)
        if s is None:
            continue
        seen.append(pid)
        out = s if out is None else {k: out[k] + s[k] for k in out}
    if out is not None:
        out["procs"] = len(seen)
        out["pids"] = seen[:8]
    return out


def proc_state(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return None


def systemctl(*args, timeout=10):
    try:
        return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None


def unit_show(units):
    """{unit: {active, sub, result, nrestarts, main_pid, cgroup}} for the
    units that exist."""
    r = systemctl("show", "-p", "Id,LoadState,ActiveState,SubState,Result,NRestarts,MainPID,ControlGroup",
                  *units)
    out = {}
    if not r or r.returncode != 0:
        return out
    for block in r.stdout.strip().split("\n\n"):
        kv = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if kv.get("LoadState") != "loaded":
            continue
        out[kv["Id"]] = {"active": kv.get("ActiveState"), "sub": kv.get("SubState"), "result": kv.get("Result"),
                         "nrestarts": int(kv.get("NRestarts") or 0), "main_pid": int(kv.get("MainPID") or 0),
                         "cgroup": kv.get("ControlGroup") or None}
    return out


def cgroup_pids(cg):
    pids = []
    for root, _, files in os.walk("/sys/fs/cgroup" + cg):
        if "cgroup.procs" in files:
            try:
                with open(os.path.join(root, "cgroup.procs")) as f:
                    pids += [int(x) for x in f.read().split()]
            except (OSError, ValueError):
                pass
    return sorted(set(pids))


def oom_events_path():
    """The memory.events that counts every OOM kill under the user manager
    (games' scopes included: its counts are hierarchical), or the nearest
    we can find."""
    try:
        with open("/proc/self/cgroup") as f:
            cg = next(line[3:].strip() for line in f if line.startswith("0::"))
    except (OSError, StopIteration):
        cg = ""
    parts = cg.strip("/").split("/") if cg.strip("/") else []
    for i in range(len(parts), 0, -1):
        if re.match(r"user@\d+\.service$", parts[i - 1]):
            p = "/sys/fs/cgroup/" + "/".join(parts[:i]) + "/memory.events"
            if os.path.exists(p):
                return p
    uid = os.getuid()
    for p in (f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/memory.events",
              "/sys/fs/cgroup/memory.events"):
        if os.path.exists(p):
            return p
    return None


def read_oom(path):
    try:
        with open(path) as f:
            for line in f:
                k, v = line.split()
                if k == "oom_kill":
                    return int(v)
    except (OSError, ValueError, TypeError):
        pass
    return None


def dir_bytes(path):
    total, stack = 0, [path]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


RUN_FILE = re.compile(r"^(\d+)-")


def disk_sample(results, dev, github, data, saves):
    """results/ split into the services' logs (its top-level files), runs/,
    and reports (soak-*); the library, downloads and saves; free space."""
    out = {"files": {}, "logs_bytes": 0, "runs_bytes": 0, "runs": 0, "reports_bytes": 0}
    try:
        entries = list(os.scandir(results))
    except OSError:
        entries = []
    for e in entries:
        try:
            if e.is_file(follow_symlinks=False):
                size = e.stat(follow_symlinks=False).st_size
                out["files"][e.name] = size
                out["logs_bytes"] += size
            elif e.name == "runs":
                names = os.listdir(e.path)
                out["runs"] = len({m.group(1) for m in map(RUN_FILE.match, names) if m})
                out["runs_bytes"] = dir_bytes(e.path)
            elif e.is_dir(follow_symlinks=False):
                out["reports_bytes"] += dir_bytes(e.path)
        except OSError:
            pass
    out["logs_bytes"] += out["runs_bytes"]
    out["library_bytes"] = dir_bytes(dev) + dir_bytes(github)
    out["downloads_bytes"] = dir_bytes(data)
    if saves:
        out["saves_bytes"] = dir_bytes(saves)
    try:
        st = os.statvfs(results)
        out["free_bytes"] = st.f_bavail * st.f_frsize
    except OSError:
        out["free_bytes"] = None
    return out


PASSIVE_COOLING_TYPES = ("cpufreq", "devfreq", "processor", "gpu")


def _linux_throttled(thermal_root="/sys/class/thermal", cpufreq_root="/sys/devices/system/cpu/cpufreq"):
    """Detect active CPU/GPU thermal frequency capping on non-Pi Linux consoles
    (e.g. Radxa ROCK 5C RK3588S2). Returns True/False when cooling devices or
    cpufreq policies are readable, else None."""
    seen = False
    try:
        for entry in os.listdir(thermal_root):
            if not entry.startswith("cooling_device"):
                continue
            cdir = os.path.join(thermal_root, entry)
            try:
                with open(os.path.join(cdir, "type")) as f:
                    ctype = f.read().strip().lower()
                if "fan" in ctype or not any(kind in ctype for kind in PASSIVE_COOLING_TYPES):
                    continue
                with open(os.path.join(cdir, "cur_state")) as f:
                    cur = int(f.read().strip())
                seen = True
                if cur > 0:
                    return True
            except (OSError, ValueError):
                pass
    except OSError:
        pass
    try:
        for entry in os.listdir(cpufreq_root):
            if not entry.startswith("policy"):
                continue
            pdir = os.path.join(cpufreq_root, entry)
            try:
                with open(os.path.join(pdir, "scaling_max_freq")) as f:
                    smax = int(f.read().strip())
                with open(os.path.join(pdir, "cpuinfo_max_freq")) as f:
                    cmax = int(f.read().strip())
                if cmax > 0 and smax > 0:
                    seen = True
                    if smax < cmax:
                        return True
            except (OSError, ValueError):
                pass
    except OSError:
        pass
    return False if seen else None


def thermal_sample(state, thermal_root="/sys/class/thermal", cpufreq_root="/sys/devices/system/cpu/cpufreq"):
    """{temp_c, throttled | linux_throttled}: vcgencmd on a Pi, else sysfs thermal zones and cooling."""
    out = {}
    if state.get("vcgencmd", True) and shutil.which("vcgencmd"):
        try:
            t = subprocess.run(["vcgencmd", "measure_temp"], capture_output=True, text=True, timeout=5).stdout
            th = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=5).stdout
            out["temp_c"] = float(re.search(r"temp=([\d.]+)", t).group(1))
            out["throttled"] = int(th.strip().split("=")[1], 16)
        except (OSError, subprocess.TimeoutExpired, AttributeError, IndexError, ValueError):
            state["vcgencmd"] = False
    if "temp_c" not in out:
        temps = []
        try:
            for z in os.listdir(thermal_root):
                if z.startswith("thermal_zone"):
                    try:
                        with open(os.path.join(thermal_root, z, "temp")) as f:
                            temps.append(int(f.read()) / 1000)
                    except (OSError, ValueError):
                        pass
        except OSError:
            pass
        if temps:
            out["temp_c"] = max(temps)
        linux_th = _linux_throttled(thermal_root, cpufreq_root)
        if linux_th is not None:
            out["linux_throttled"] = linux_th
    return out


# ─── the sampler ──────────────────────────────────────────────────────────


class Sampler(threading.Thread):
    def __init__(self, soak):
        super().__init__(name="sampler", daemon=True)
        self.s = soak
        a = soak.a
        self.every = a.sample_every
        self.out = open(os.path.join(soak.dir, "samples.jsonl"), "a", buffering=1)
        self.tails = {name: Tail(os.path.join(a.results, f)) for name, f in LOGS.items()}
        # couchmix-reboot@'s log: a line is the reboot fallback firing (or,
        # in dry run, saying it would have).
        self.reboots = Tail(os.path.join(a.results, "reboot.log"), parse=text_line)
        self.oom_path = oom_events_path()
        self.heat = {}
        self.done = threading.Event()
        self.beat = now()
        self.lock = threading.Lock()  # one sample at a time (the last one is the main thread's)
        self.wlock = threading.Lock()
        self.errors = 0

    def run(self):
        next_t = now()
        while not self.done.is_set():
            self.write(self.sample())
            self.beat = now()
            next_t += self.every
            if next_t < now():
                next_t = now()
            self.done.wait(next_t - now())

    def finish(self):
        self.done.set()
        self.join(timeout=30)
        self.write(self.sample())
        with self.wlock:
            self.out.close()

    def write(self, rec):
        """A sample to samples.jsonl. A failed write (a full disk) is
        counted, not raised: the sampler goes on, and the watchdog still
        sees it beat."""
        try:
            with self.wlock:
                self.out.write(json.dumps(rec, default=str) + "\n")
        except (OSError, ValueError):
            self.errors += 1

    def sample(self):
        with self.lock:
            t = now()
            try:
                rec = self.take(t)
            except Exception as e:  # noqa: BLE001 -- a bad sample mustn't end the sampler
                rec = {"t": t, "error": repr(e), "trace": traceback.format_exc()[-2000:]}
            rec["took_ms"] = ms(now() - t)
            return rec

    def take(self, t):
        s, a = self.s, self.s.a
        rec = {"t": t, "wall": time.time(), "elapsed": round(t - s.t0, 1), "state": s.state}
        procs = scan_procs()
        units = unit_show(s.units) if s.systemd else {}
        rec["units"] = {u: {k: v for k, v in d.items() if k != "cgroup"} for u, d in units.items()}
        services = {}
        for name, unit, how in s.watch:
            pids = []
            if unit and (units.get(unit) or {}).get("cgroup"):
                pids = cgroup_pids(units[unit]["cgroup"])
            if not pids and how:
                pids = match_pids(procs, how, exclude=(os.getpid(),))
            st = group_stats(pids) if pids else None
            if st:
                # Which process this is: a restart starts a new life.
                main = (units.get(unit) or {}).get("main_pid") if unit else None
                st["main"] = main if main in st["pids"] else st["pids"][0]
                services[name] = st
        rec["services"] = services
        pids = game_pids(procs)
        rec["game"] = group_stats(pids) if pids else None
        if rec["game"]:
            rec["game"]["slug"] = s.game and s.game.get("slug")
        rec["disk"] = disk_sample(a.results, a.dev, a.github, a.data, a.saves)
        rec["thermal"] = thermal_sample(self.heat)
        rec["oom_kill"] = read_oom(self.oom_path)
        reboots = self.reboots.read()
        if reboots:
            rec["reboot_log"] = reboots[:20]
        self.read_logs(rec)
        return rec

    def read_logs(self, rec):
        kinds, saves, ends = {}, Counter(), Counter()
        lf = {"records": 0, "n": 0, "dropped": 0, "hitches": 0, "p99_ms_max": None, "max_ms": None}
        for name, tail in self.tails.items():
            recs = tail.read()
            kinds[name] = dict(Counter(r.get("kind") for r in recs))
            for r in recs:
                k = r.get("kind")
                if name == "events":
                    if k == "saved":
                        saves[k] += 1
                    elif k == "terminated":
                        ends[r.get("reason")] += 1
                elif name == "launcher" and k == "frames":
                    lf["records"] += 1
                    lf["n"] += r.get("n") or 0
                    lf["dropped"] += r.get("dropped") or 0
                    lf["hitches"] += r.get("hitches") or 0
                    for key, field in (("p99_ms_max", "p99_ms"), ("max_ms", "max_ms")):
                        v = r.get(field)
                        if v is not None and (lf[key] is None or v > lf[key]):
                            lf[key] = v
        rec["logs"] = kinds
        rec["saves"] = dict(saves)
        rec["terminated"] = dict(ends)
        rec["launcher_frames"] = lf


def owned_project(path):
    return not path.is_symlink() and (path / SOAK_MARKER).is_file()


def remove_project(con, directory):
    """Only retire a copy this bench owns, even after an interrupted registration."""
    if not owned_project(directory):
        raise RuntimeError(f"{directory} belongs to another project")
    gid = "dev:" + directory.name
    library = con.call("library")
    if not library.get("ok"):
        raise RuntimeError(f"cannot read the library: {library}")
    if gid in {game["id"] for game in library["games"]}:
        reply = con.call("remove", id=gid)
        if not reply.get("ok"):
            raise RuntimeError(f"{gid}: {reply}")
    elif directory.exists():
        shutil.rmtree(directory)


def register_project(con, source, dev, slug):
    """Copy a QA build to a dedicated dev folder and register the finished tree."""
    if not re.fullmatch(r"soak-[a-zA-Z0-9][a-zA-Z0-9._-]{0,122}", slug):
        raise ValueError(f"invalid soak slug {slug!r}")
    slug = slug.lower()
    if not (source / "couchmix.json").is_file():
        raise ValueError(f"{source} needs a built diagnostic game with couchmix.json")
    gid = "dev:" + slug
    dest = dev / slug
    dev.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(dest) and not owned_project(dest):
        raise RuntimeError(f"{dest} belongs to another project")
    with tempfile.TemporaryDirectory(dir=dev, prefix=".soak-") as stage:
        tree = Path(stage) / "game"
        shutil.copytree(source, tree, symlinks=True)
        # This diagnostic copy has its own dev ID and save directory.
        manifest = tree / "couchmix.json"
        if manifest.is_symlink():
            raise ValueError("The diagnostic manifest must be a regular file")
        entry, = json.loads(manifest.read_bytes())["games"].values()
        manifest.write_text(json.dumps({"games": {slug: entry}}))
        (tree / SOAK_MARKER).touch(exist_ok=False)
        if dest.exists():
            remove_project(con, dest)
        tree.rename(dest)
    reply = con.call("dev_register", slug=slug)
    if not reply.get("ok") or reply.get("id") != gid:
        raise RuntimeError(f"{slug}: registration failed: {reply}")
    return gid


# ─── the console, from outside ────────────────────────────────────────────


def close_sup(sup):
    """Shut down, then close: a close alone doesn't wake the Sup's reader
    thread in its recv, which would keep the connection (and the
    supervisor's end of it) open until the next event."""
    try:
        sup.sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sup.sock.close()
    except OSError:
        pass


class Console:
    """The supervisor's socket. Reconnects when it's gone (a killed
    supervisor), and starts a fresh connection when the event list gets
    long, so hours of events don't pile up."""

    def __init__(self, path):
        self.path = path
        self.sup = None

    def connect(self, timeout=20):
        self.close()
        self.sup = Sup(self.path, timeout=timeout)

    def close(self):
        if self.sup:
            close_sup(self.sup)
        self.sup = None

    def alive(self):
        if self.sup is None:
            return False
        with self.sup.cv:
            return not (self.sup.events and self.sup.events[-1].get("event") == "disconnected")

    def call(self, cmd, timeout=5, **kw):
        if not self.alive():
            self.connect()
        try:
            return self.sup.call(cmd, timeout, **kw)
        except OSError:  # it went away under us: once more, on a new connection
            self.connect()
            return self.sup.call(cmd, timeout, **kw)

    def mark(self):
        return self.sup.mark()

    def refresh(self):
        if self.sup and len(self.sup.events) + len(self.sup.replies) > 5000:
            self.connect()


class Hands:
    """The soak's uinput pad, and a player's way with it."""

    def __init__(self, rng):
        self.rng = rng
        self.pad = None

    def plug(self):
        if self.pad is None:
            self.pad = Pad(phys=PAD_KEY, settle=1.5)

    def unplug(self):
        if self.pad is not None:
            self.release_all()
            self.pad.close()
            self.pad = None

    def tap(self, name, hold=0.08):
        return self.pad.tap(name, hold)

    def abs(self, axis, value):
        self.pad.ui.write(self.pad.e.EV_ABS, axis, value)
        self.pad.ui.syn()

    def release_all(self):
        if self.pad is None:
            return
        e = self.pad.e
        try:
            for axis in (e.ABS_X, e.ABS_Y, e.ABS_RX, e.ABS_RY, e.ABS_Z, e.ABS_RZ, e.ABS_HAT0X, e.ABS_HAT0Y):
                self.pad.ui.write(e.EV_ABS, axis, 0)
            for b in ("a", "b", "x", "y", "start", "select"):
                self.pad.ui.write(e.EV_KEY, self.pad.keys[b], 0)
            self.pad.ui.syn()
        except OSError:
            pass

    def play(self, until, ok, beat):
        """Press things until then, or until ok() says stop: a button tap,
        a d-pad hold, the left stick held somewhere (now and then the right
        stick or a trigger), a few times a second, sometimes two at once.
        Returns how many things were pressed."""
        rng, e, pad = self.rng, self.pad.e, self.pad
        held = {}  # control -> (release at, release fn)
        n, next_at = 0, now() + rng.uniform(0.2, 0.6)
        while now() < until and ok():
            t = now()
            for c, (at, fn) in list(held.items()):
                if at <= t:
                    fn()
                    del held[c]
            if t >= next_at:
                r = rng.random()
                if r < 0.45:
                    b = rng.choice(["a", "a", "b", "x", "y"])
                    if b not in held:
                        pad.set(b, True)
                        held[b] = (t + rng.uniform(0.04, 0.3), functools.partial(pad.set, b, False))
                elif r < 0.7 and "dpad" not in held:
                    d = rng.choice(["up", "down", "left", "right"])
                    pad.set(d, True)
                    held["dpad"] = (t + rng.uniform(0.1, 1.2), functools.partial(pad.set, d, False))
                elif r < 0.9 and "lstick" not in held:
                    ang, mag = rng.uniform(0, 2 * math.pi), rng.uniform(0.3, 1.0)
                    self.abs(e.ABS_X, int(32767 * mag * math.cos(ang)))
                    self.abs(e.ABS_Y, int(32767 * mag * math.sin(ang)))
                    held["lstick"] = (t + rng.uniform(0.2, 2.0),
                                      lambda: (self.abs(e.ABS_X, 0), self.abs(e.ABS_Y, 0)))
                elif r < 0.95 and "rstick" not in held:
                    self.abs(e.ABS_RX, rng.randint(-32767, 32767))
                    self.abs(e.ABS_RY, rng.randint(-32767, 32767))
                    held["rstick"] = (t + rng.uniform(0.2, 1.0),
                                      lambda: (self.abs(e.ABS_RX, 0), self.abs(e.ABS_RY, 0)))
                elif r < 0.98 and "trigger" not in held:
                    axis = rng.choice([e.ABS_Z, e.ABS_RZ])
                    self.abs(axis, rng.randint(64, 255))
                    held["trigger"] = (t + rng.uniform(0.1, 0.8), functools.partial(self.abs, axis, 0))
                elif "start" not in held:
                    pad.set("start", True)
                    held["start"] = (t + 0.1, functools.partial(pad.set, "start", False))
                n += 1
                next_at = t + rng.uniform(0.15, 0.8)
            beat()
            time.sleep(0.02)
        for _, fn in held.values():
            fn()
        return n


# ─── the driver ───────────────────────────────────────────────────────────


def is_state(e, state):
    return e.get("event") == "state" and e.get("state") == state


def intervals(scale, overrides=()):
    """Seconds between each periodic action: EVERY / scale, then any
    KIND=SECONDS in overrides. A kill can't come more often than KILL_MIN_S:
    the units' start limit is five starts in 60 s, past which systemd stops
    restarting them and starts couchmix-reboot@ (a reboot, out of dry run)."""
    every = {k: v / scale for k, v in EVERY.items()}
    for kv in overrides:
        k, _, v = kv.partition("=")
        if k not in EVERY:
            raise SystemExit(f"--every: no periodic action {k!r} (they are {', '.join(EVERY)})")
        every[k] = float(v)
    for k in ("kill_launcher", "kill_supervisor"):
        if every[k] < KILL_MIN_S:
            raise SystemExit(f"{k} every {every[k]:.0f} s: under {KILL_MIN_S} s, the kills could reach the "
                             f"units' start limit (5 in 60 s) and trip couchmix-reboot@")
    return every


def plan_session(rng, names, play_range):
    """What one game will be, drawn all at once so that a session cut
    short doesn't change the ones after it: the game, the play time split
    between Home presses (1-5 of them, each followed by Resume, or Browse
    library and the tile)."""
    label = rng.choice(names)
    total = rng.uniform(*play_range)
    homes = rng.randint(1, 5)
    browse_at = rng.randrange(homes) if rng.random() < 0.3 else None
    cuts = sorted(rng.uniform(0, total) for _ in range(homes))
    segs = [max(3.0, b - a) for a, b in zip([0.0] + cuts, cuts + [total])]
    after = ["browse" if i == browse_at else "resume" for i in range(homes)]
    return {"slug": label, "segments": segs, "after_home": after}


class Watchdog(threading.Thread):
    """Ends the run if the driver or the sampler stops making progress:
    every thread's stack to stall-<time>.txt, a failure, exit 3."""

    def __init__(self, soak, limit):
        super().__init__(name="watchdog", daemon=True)
        self.s, self.limit = soak, limit

    def run(self):
        while True:
            time.sleep(5)
            stalled = []
            if now() - self.s.beat_t > self.limit:
                stalled.append("driver")
            sp = self.s.sampler
            if sp and sp.is_alive() and now() - sp.beat > max(self.limit, 3 * sp.every):
                stalled.append("sampler")
            if stalled:
                self.bail(stalled)

    def bail(self, stalled):
        path = os.path.join(self.s.dir, f"stall-{time.strftime('%H%M%S')}.txt")
        try:
            names = {t.ident: t.name for t in threading.enumerate()}
            with open(path, "w") as f:
                f.write(f"stalled: {', '.join(stalled)}\n\n")
                for ident, frame in sys._current_frames().items():
                    f.write(f"--- {names.get(ident, ident)}\n{''.join(traceback.format_stack(frame))}\n")
            self.s.write("failures", {"t": now(), "wall": time.time(), "elapsed": round(now() - self.s.t0, 1),
                                      "kind": "stall", "reason": f"no progress for {self.limit:.0f} s: "
                                      f"{', '.join(stalled)}", "stacks": path})
            self.s.log(f"STALLED ({', '.join(stalled)}): stacks in {path}; exiting")
        except Exception:  # noqa: BLE001 -- a full disk, say: exit all the same
            pass
        # What teardown would do, on a thread of its own and with a time
        # limit: the stuck thread may hold what these need.
        t = threading.Thread(target=self.s.last_rites, name="last-rites", daemon=True)
        t.start()
        t.join(60)
        os._exit(3)


class IdleInhibitor:
    """Hold a socket-bound idle-power inhibit on couchmix-system for the
    lifetime of a soak run. If the soak exits or is killed, the kernel closes
    the socket and couchmix-system releases the inhibit automatically."""

    def __init__(self, path, reason="soak", log=None):
        self.path = path
        self.reason = reason
        self.log = log
        self.sock = None

    def _alive(self):
        if self.sock is None:
            return False
        try:
            r, _, _ = select.select([self.sock], [], [], 0)
            while r:
                chunk = self.sock.recv(4096)
                if not chunk:
                    return False
                r, _, _ = select.select([self.sock], [], [], 0)
            return True
        except OSError:
            return False

    def acquire(self):
        self.release()
        if not self.path or not os.path.exists(self.path):
            return False
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(2.0)
            s.connect(self.path)
            s.sendall((json.dumps({"cmd": "inhibit_idle", "reason": self.reason}) + "\n").encode())
            buf = b""
            deadline = time.monotonic() + 2.0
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
                        if msg.get("ok"):
                            s.settimeout(None)
                            self.sock = s
                            return True
                        s.close()
                        return False
        except (OSError, ValueError):
            pass
        try:
            s.close()
        except OSError:
            pass
        return False

    def ensure(self):
        """Drain unread events and re-acquire if couchmix-system restarted."""
        if self._alive():
            return True
        ok = self.acquire()
        if ok and self.log:
            self.log("re-acquired couchmix-system idle inhibit")
        return ok

    def release(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None


class Soak:
    def __init__(self, a):
        self.a = a
        self.t0 = now()
        self.wall0 = time.time()
        self.end = self.t0 + a.hours * 3600
        self.dir = a.out or os.path.join(a.results, "soak-" + time.strftime("%Y%m%d-%H%M%S"))
        os.makedirs(self.dir, exist_ok=True)
        self.files = {k: open(os.path.join(self.dir, k + ".jsonl"), "a", buffering=1)
                      for k in ("actions", "failures")}
        self.logf = open(os.path.join(self.dir, "soak.log"), "a", buffering=1)
        self.wlock = threading.Lock()
        self.plan_rng = random.Random(a.seed)
        self.input_rng = random.Random(a.seed * 7919 + 1)
        self.time_rng = random.Random(a.seed * 7919 + 2)
        self.stop = threading.Event()
        self.beat_t = now()
        self.state = "starting"
        self.game = None  # {"slug", "gid", "t", "launch"} while one runs
        self.kills = Counter()
        self.counts = Counter()
        self.snapshots = 0
        self.sampler = None
        self.leak = None
        self.logs = {name: Recent(os.path.join(a.results, f)) for name, f in LOGS.items()}
        self.con = Console(a.socket)
        self.inhibitor = IdleInhibitor(getattr(a, "system_socket", None), log=self.log)
        self.hands = Hands(self.input_rng) if a.pad == "uinput" else None
        self.systemd = shutil.which("systemctl") is not None and \
            (unit_show(["couchmix-supervisor.service"]).get("couchmix-supervisor.service") or {}).get(
                "active") == "active"
        self.units = list(UNITS)
        self.watch = list(SERVICES) + [("soak", None, f"pid:{os.getpid()}")]
        self.every = intervals(a.scale, a.every)
        self.next_due = {k: self.t0 + v * self.time_rng.uniform(0.5, 1.0) for k, v in self.every.items()}
        self.turn = Counter()

    # ── bookkeeping ──
    def log(self, msg):
        line = f"[{(now() - self.t0) / 60:7.2f} min] {msg}"
        try:
            print(line, flush=True)
        except (OSError, ValueError):
            pass  # stdout gone (a pipe whose reader died): soak.log has it
        try:
            self.logf.write(line + "\n")
        except (OSError, ValueError):
            pass

    def write(self, name, rec):
        with self.wlock:
            self.files[name].write(json.dumps(rec, default=str) + "\n")

    def beat(self):
        self.beat_t = now()

    def sleep(self, seconds):
        """Sleep, but not through a stop."""
        end = now() + seconds
        while now() < end:
            if self.stop.wait(min(1.0, end - now())):
                raise Stop()
            self.beat()

    def human(self, lo, hi):
        self.sleep(self.input_rng.uniform(lo, hi))

    def write_run(self, **extra):
        a = self.a
        info = {"args": vars(a), "t0": self.t0, "wall0": self.wall0,
                "seed": a.seed, "host": platform.node(), "machine": platform.machine(),
                "kernel": platform.release(), "python": platform.python_version(),
                "model": self.model(), "systemd": self.systemd, "every_s": self.every,
                "units": self.units, "games": getattr(self, "games", {}), "kills": dict(self.kills),
                "reboot_dry_run": getattr(self, "reboot_dry_run", None),
                "counts": dict(self.counts), "limits": {"logs_bound": a.logs_bound, "log_max": LOG_MAX,
                                                        "runs_keep": RUNS_KEEP, "runs_max": RUNS_MAX,
                                                        "home_ms": a.home_limit_ms}, **extra}
        with open(os.path.join(self.dir, "run.json.part"), "w") as f:
            json.dump(info, f, indent=1, default=str)
        os.replace(os.path.join(self.dir, "run.json.part"), os.path.join(self.dir, "run.json"))

    @staticmethod
    def model():
        try:
            with open("/proc/device-tree/model") as f:
                return f.read().strip("\0\n ")
        except OSError:
            return None

    # ── waiting ──
    def wait_ev(self, pred, mark, until):
        """The first supervisor event since mark that pred likes, or None at until."""
        while True:
            left = until - now()
            e = self.con.sup.wait(pred, mark, max(0.0, min(1.0, left)))
            if e or left <= 0:
                return e
            if self.stop.is_set():
                raise Stop()
            self.beat()

    def wait_state(self, state, mark, until):
        return self.wait_ev(lambda e: is_state(e, state), mark, until)

    def wait_rec(self, log, kind, since, until, **match):
        """The first record of kind in a service's log since then."""
        lg = self.logs[log]
        while True:
            lg.poll()
            r = lg.find(kind, since, **match)
            if r or now() >= until:
                return r
            if self.stop.is_set():
                raise Stop()
            self.beat()
            time.sleep(0.03)

    def bad_event(self, mark, allow=()):
        """A supervisor event since mark that means the game isn't playing
        on: it ended, paused by itself, or the supervisor went away."""
        with self.con.sup.cv:
            evs = list(self.con.sup.events[mark:])
        for e in evs:
            ev = e.get("event")
            if ev in ("terminated", "disconnected") and ev not in allow:
                return e
            if ev == "state" and e.get("state") != "running" and e.get("state") not in allow:
                return e
        return None

    # ── actions ──
    def act(self, kind, fn, **kw):
        """Run one action against its deadline. Its record goes to
        actions.jsonl; a failure (missed deadline, wrong outcome, an
        exception) also to failures.jsonl, with a snapshot, and the console
        is brought back to the library."""
        self.beat()
        self.con.refresh()
        t0, wall = now(), time.time()
        dl = kw.pop("deadline", None) or DEADLINES[kind] * self.a.deadline_scale
        try:
            res = fn(t0 + dl, **kw) or {}
        except Stop:
            res = {"ok": True, "cut": "stopped"}
        except Exception as e:  # noqa: BLE001 -- recorded, and the run goes on
            res = {"ok": False, "reason": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-3000:]}
        res.setdefault("ok", True)
        took = now() - t0
        if res["ok"] and took > dl + 1.0 and not res.get("cut"):
            res.update(ok=False, reason=f"took {took:.1f} s; the deadline is {dl:.0f} s")
        self.counts[kind] += 1
        rec = {"t": t0, "wall": wall, "elapsed": round(t0 - self.t0, 1), "kind": kind, "took_s": round(took, 3),
               "deadline_s": dl, **kw, **res}
        self.write("actions", rec)
        brief = f"{rec.get('latency_ms')} ms" if rec.get("latency_ms") is not None else f"{took:.1f} s"
        label = kw.get("slug") or kw.get("where")
        self.log(f"{kind}{' ' + str(label) if label else ''}: "
                 f"{'ok' if res['ok'] else 'FAILED: ' + str(res.get('reason'))} ({brief})")
        if not res["ok"]:
            self.fail(kind, rec)
        return rec

    def fail(self, kind, rec):
        self.counts["failures"] += 1
        snap = None
        if self.snapshots < self.a.max_snapshots:
            self.snapshots += 1
            try:
                snap = self.snapshot()
            except Exception as e:  # noqa: BLE001
                snap = {"error": repr(e)}
        self.write("failures", {"t": now(), "wall": time.time(), "elapsed": round(now() - self.t0, 1),
                                "kind": kind, "reason": rec.get("reason"),
                                "action": {k: v for k, v in rec.items() if k != "trace"},
                                "trace": rec.get("trace"), "snapshot": snap})
        self.recover()

    def snapshot(self):
        """Every service's state and its last log lines."""
        snap = {"t": now(), "driver_state": self.state, "game": self.game}
        if self.systemd:
            snap["units"] = unit_show(self.units)
            r = systemctl("list-units", "--plain", "--no-legend", "couchmix-game-*.scope")
            snap["game_scopes"] = r.stdout.strip().splitlines() if r else None
        procs = scan_procs()
        snap["processes"] = {}
        for name, _, how in self.watch:
            pids = match_pids(procs, how, exclude=(os.getpid(),)) if how else []
            if pids:
                snap["processes"][name] = [{"pid": p, "state": proc_state(p), "cmd": procs[p][1][:200]}
                                           for p in pids]
        snap["processes"]["game"] = [{"pid": p, "state": proc_state(p)} for p in game_pids(procs)]
        for name, path in (("supervisor", self.a.socket),
                           ("input", os.path.join(os.path.dirname(self.a.socket), "couchmix-input.sock"))):
            try:
                c = Sup(path, timeout=2)
                try:
                    snap[name + "_status"] = c.call("status", 3)
                finally:
                    close_sup(c)
            except (OSError, TimeoutError) as e:
                snap[name + "_status"] = {"error": repr(e)}
        snap["logs"] = {name: tail_lines(os.path.join(self.a.results, f)) for name, f in LOGS.items()}
        launch = (self.game or {}).get("launch") or {}
        if not launch:
            self.logs["events"].poll()
            launches = self.logs["events"].all("launch", 0)
            launch = launches[-1] if launches else {}
        if launch.get("log"):
            snap["logs"]["game"] = tail_lines(launch["log"])
        return snap

    def ensure_idle(self):
        st = self.con.call("status")
        if st.get("state") == "idle":
            return True
        # A game that doesn't go on a quit is killed by its within_s.
        m = self.con.mark()
        r = self.con.call("quit")
        if self.wait_state("idle", m, now() + (r.get("within_s") or 12) + 5):
            return True
        return self.con.call("status").get("state") == "idle"

    def recover(self):
        """Back to the library, the pad plugged in: the run goes on."""
        self.log("recovering")
        self.game = None
        for attempt in range(3):
            try:
                if self.hands:
                    self.hands.plug()
                    self.hands.release_all()
                if not self.con.alive():
                    self.con.connect(30)
                if self.ensure_idle():
                    break
            except Stop:
                raise
            except Exception as e:  # noqa: BLE001
                self.log(f"recovery attempt {attempt + 1}: {type(e).__name__}: {e}")
            if attempt == 1 and self.systemd:
                # The console is wedged or down for good: what a reboot
                # would do, short of one.
                self.log("recovery: restarting couchmix.target")
                self.counts["target_restarts"] += 1
                systemctl("reset-failed", *self.units)
                systemctl("restart", "couchmix.target", timeout=60)
            self.sleep(5)
        self.state = "idle"
        try:
            if self.hands and self.hands.pad and self.con.call("status").get("state") == "idle":
                self.sleep(1)
                self.hands.tap("b")  # close a page or dialog left open
                self.sleep(0.5)
                self.hands.tap("b")
        except Stop:
            raise
        except Exception as e:  # noqa: BLE001 -- the next action fails and recovers again
            self.log(f"recovery: {type(e).__name__}: {e}")
        self.sleep(2)

    # ── setup ──
    def setup(self):
        a = self.a
        if self.inhibitor.acquire():
            self.log("held couchmix-system idle inhibit for this soak")
        self.con.connect(30)
        self.ensure_idle()
        self.reboot_dry_run = os.path.exists(os.path.expanduser("~/.config/couchmix/reboot-dry-run"))
        if self.systemd and not self.reboot_dry_run:
            self.log("the reboot fallback isn't in dry run (~/.config/couchmix/reboot-dry-run): a unit "
                     "hitting its start limit would reboot the console and end the run")
        if self.hands:
            self.hands.plug()
        self.games = {}
        for name in self.names:
            self.games[name] = register_project(self.con, Path(a.games_dir, name), Path(a.dev), "soak-run-" + name)
            self.beat()
        self.churn_slug = "soak-churn-" + self.names[0].lower()
        self.churn_gid = "dev:" + self.churn_slug
        if a.plant_leak:
            self.plant_leak()
        self.write_run()
        self.log(f"ready: {len(self.games)} diagnostic games, systemd {self.systemd}, "
                 f"pad {a.pad}, reboot dry run {self.reboot_dry_run}, "
                 f"every {json.dumps({k: round(v) for k, v in self.every.items()})}")

    def plant_leak(self):
        """A process that grows by --plant-leak MB a minute, watched like
        the services: the summary must flag it."""
        # It ends with the soak however the soak ends (SIGKILL, the
        # watchdog): it watches our pid, and its unit has a time limit.
        cmd = [sys.executable, os.path.abspath(__file__), "leak", "--mb-per-min", str(self.a.plant_leak),
               "--until-pid", str(os.getpid())]
        if self.systemd:
            systemctl("stop", "soak-leak.service")
            systemctl("reset-failed", "soak-leak.service")
            limit = int(self.a.hours * 3600 + 1800)
            r = subprocess.run(["systemd-run", "--user", "--unit=soak-leak", "--collect", "--quiet",
                                f"--property=RuntimeMaxSec={limit}", *cmd],
                               capture_output=True, text=True, timeout=30)
            if r.returncode != 0:
                raise RuntimeError(f"systemd-run for the leak: {r.stderr.strip()}")
            self.units.append("soak-leak.service")
            self.watch.append(("planted-leak", "soak-leak.service", None))
        else:
            self.leak = subprocess.Popen(cmd)
            self.watch.append(("planted-leak", None, f"pid:{self.leak.pid}"))

    def stop_leak(self):
        if self.a.plant_leak and self.systemd:
            systemctl("stop", "soak-leak.service")
        if self.leak:
            self.leak.terminate()
            self.leak.wait()

    # ── the run ──
    def run(self):
        a = self.a
        self.names = [n for n in a.games.split(",") if n]
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: self.stop.set())
        self.log(f"soak {self.dir}: {a.hours} h, seed {a.seed}")
        status = 0
        try:
            if not self.names or any(not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,116}", n) for n in self.names):
                raise ValueError("--games needs comma-separated diagnostic folder names")
            if len({name.lower() for name in self.names}) != len(self.names):
                raise ValueError("--games needs distinct folder names, ignoring case")
            self.beat()
            Watchdog(self, a.stall).start()
            self.setup()
            self.sampler = Sampler(self)
            self.sampler.start()
            while not self.stop.is_set() and now() < self.end:
                self.beat()
                self.inhibitor.ensure()
                try:
                    self.periodic("library")
                    if self.stop.is_set() or now() >= self.end:
                        break
                    self.session()
                except Stop:
                    break
                except Exception as e:  # noqa: BLE001 -- never let one bad session end the run
                    try:
                        self.fail("session", {"reason": f"{type(e).__name__}: {e}",
                                              "trace": traceback.format_exc()[-3000:]})
                    except Stop:
                        break
                    except Exception as e2:  # noqa: BLE001
                        self.log(f"recovery failed: {type(e2).__name__}: {e2}")
                        self.sleep(10)  # not a tight loop of failures
        except Stop:
            pass
        except Exception as e:  # noqa: BLE001
            self.log(f"setup failed: {type(e).__name__}: {e}")
            self.write("failures", {"t": now(), "wall": time.time(), "elapsed": round(now() - self.t0, 1),
                                    "kind": "setup", "reason": f"{type(e).__name__}: {e}",
                                    "trace": traceback.format_exc()[-3000:]})
            status = 2
        finally:
            self.teardown()
        return status

    def teardown(self):
        # A fresh stop, so a stopped run's waits here aren't cut short (a
        # second SIGTERM still cuts them).
        self.stop = threading.Event()
        self.end = now()

        def idle():
            if self.con.sup:
                self.ensure_idle()
        steps = [("idle", idle), ("pad", self.hands.unplug if self.hands else None),
                 ("sampler", self.sampler.finish if self.sampler else None), ("leak", self.stop_leak),
                 ("idle_inhibit", self.inhibitor.release if getattr(self, "inhibitor", None) else None),
                 ("run.json", lambda: self.write_run(t_end=now(), wall_end=time.time()))]
        # Each on its own: the console left idle, the pad unplugged, the
        # leak stopped even when one of them fails.
        for name, step in steps:
            if step is None:
                continue
            try:
                step()
            except Stop:
                self.log(f"teardown: {name} cut short by a second stop")
            except Exception as e:  # noqa: BLE001
                self.log(f"teardown: {name}: {type(e).__name__}: {e}")
        try:
            summarize(self.dir)
            self.log(f"summary: {os.path.join(self.dir, 'soak.md')}")
        except Exception as e:  # noqa: BLE001
            self.log(f"summary failed: {type(e).__name__}: {e}\n{traceback.format_exc()}")

    def last_rites(self):
        """The watchdog's teardown, with the driver stuck: quit the game on
        a connection of our own (the pad goes when the process does), stop
        the planted leak, and write run.json and the summary. Each step on
        its own: one failing doesn't stop the rest."""
        def quit_game():
            c = Sup(self.a.socket, timeout=3)
            try:
                if c.call("status", 3).get("state") != "idle":
                    c.call("quit", 3)
            finally:
                close_sup(c)
        steps = [quit_game, self.stop_leak,
                 lambda: self.write_run(t_end=now(), wall_end=time.time(), stalled=True),
                 lambda: summarize(self.dir)]
        for step in steps:
            try:
                step()
            except Exception as e:  # noqa: BLE001
                self.log(f"after the stall: {type(e).__name__}: {e}")

    def periodic(self, where):
        """The periodic actions that are due and belong here (a game or the
        library), or are long overdue."""
        for kind in EVERY:
            if self.stop.is_set() or now() >= self.end:
                return
            if now() < self.next_due[kind]:
                continue
            if where == "game" and (self.game is None or self.state != "running"):
                return
            turn = WHERE[kind][self.turn[kind] % len(WHERE[kind])]
            if turn != where and now() < self.next_due[kind] + OVERDUE_S / max(1.0, self.a.scale):
                continue
            skip = None
            if kind == "pad_replug" and not self.hands:
                skip = "no pad (--pad none)"
            elif kind.startswith("kill_") and not self.systemd:
                skip = "needs the systemd units, which restart it"
            elif kind in self.a.skip:
                skip = "--skip"
            elif kind.startswith("kill_") and now() >= self.t0 + self.a.kill_until * self.a.hours * 3600:
                skip = f"--kill-until {self.a.kill_until:g}: none in the rest of the run"
            if skip:
                self.next_due[kind] = float("inf")
                self.write("actions", {"t": now(), "elapsed": round(now() - self.t0, 1), "kind": kind,
                                       "skipped": skip})
                self.log(f"{kind}: skipped for the run: {skip}")
                continue
            self.turn[kind] += 1
            self.next_due[kind] = now() + self.every[kind] * self.time_rng.uniform(0.8, 1.2)
            if kind == "churn":
                self.churn()
            else:
                self.act(kind, getattr(self, "do_" + kind), where=where)
                if kind.startswith("kill_"):
                    try:
                        self.write_run()  # the kills so far, should the run die before its end
                    except OSError:
                        pass
            if where == "game" and (self.game is None or self.state != "running"):
                return

    def session(self):
        """One game: launch, play with Home between, quit."""
        p = plan_session(self.plan_rng, self.names, self.a.play_range)
        slug, segs, after = p["slug"], p["segments"], p["after_home"]
        if not self.ensure_idle():
            raise RuntimeError("the console isn't idle")
        self.state = "idle"
        if not self.act("launch", self.do_launch, slug=slug)["ok"]:
            return
        for i, seg in enumerate(segs):
            seg = max(3.0, min(seg, self.end - now()))
            if not self.act("play", self.do_play, seconds=round(seg, 1), deadline=seg + 15,
                            slug=slug)["ok"]:
                return
            if self.stop.is_set():
                break
            self.periodic("game")
            if self.game is None:
                return  # the supervisor was killed under it
            if self.state != "running":
                raise RuntimeError(f"the game is {self.state} after the periodic actions")
            if i == len(after) or now() >= self.end:
                break
            if not self.act("home", self.do_home, slug=slug)["ok"]:
                return
            step = after[i]
            if step == "browse" and not self.hands:
                step = "resume"  # browsing home takes a pad
            if not self.act(step, getattr(self, "do_" + step), slug=slug)["ok"]:
                return
        if self.act("home", self.do_home, slug=slug)["ok"]:
            self.act("quit", self.do_quit, slug=slug)

    def do_launch(self, until, slug):
        gid = self.games[slug]
        self.con.call("reset_failures", game=gid)
        m = self.con.mark()
        t = now()
        r = self.con.call("launch", game=gid)
        if not r.get("ok"):
            return {"ok": False, "reason": f"refused: {r.get('reason') or r.get('error')}", "reply": r}
        self.state = "launching"
        e = self.wait_ev(lambda e: e.get("event") in ("terminated", "rejected", "disconnected")
                         or is_state(e, "running"), m, until)
        if not e:
            return {"ok": False, "reason": "missed the deadline: no first frame"}
        if e.get("event") != "state":
            self.state = "idle"
            return {"ok": False, "reason": f"ended before its window mapped: {e.get('event')} {e.get('reason')}"}
        launch = self.wait_rec("events", "launch", t, until, game=gid)
        self.game = {"slug": slug, "gid": gid, "t": t, "launch": launch or {}}
        self.state = "running"
        return {"latency_ms": ms(e["t_recv"] - t), "pid": r.get("pid")}

    def do_play(self, until, seconds, slug):
        m = self.con.mark()
        t = now()
        stop_at = min(t + seconds, until - 10)
        bad = []

        def ok():
            e = self.bad_event(m)
            if e:
                bad.append(e)
            return not e and not self.stop.is_set()
        if self.hands:
            presses = self.hands.play(stop_at, ok, self.beat)
        else:
            presses = 0
            while now() < stop_at and ok():
                self.beat()
                time.sleep(0.1)
        out = {"presses": presses, "played_s": round(now() - t, 1)}
        if bad:
            e = bad[0]
            if e.get("event") == "terminated" or e.get("event") == "disconnected":
                self.game, self.state = None, "idle"
            else:
                self.state = e.get("state")
            return {**out, "ok": False, "reason": f"the game stopped playing: {e.get('event')} "
                    f"{e.get('state') or e.get('reason') or ''} {e.get('detail') or ''}".strip()}
        if self.stop.is_set():
            return {**out, "cut": "stopped"}
        return out

    def press_home(self):
        if self.hands:
            return self.hands.tap("home")
        t = now()
        self.con.call("home", t=t)
        return t

    def do_home(self, until, slug):
        m = self.con.mark()
        t = self.press_home()
        e = self.wait_state("paused", m, until)
        if not e:
            return {"ok": False, "reason": "never paused"}
        self.state = "paused"
        out = {"paused_ms": ms(e["t_recv"] - t)}
        p = self.wait_rec("launcher", "painted", t, until, state="paused")
        if not p:
            return {**out, "ok": False, "reason": "home was never painted over the game"}
        out["latency_ms"] = ms(p["t"] - t)
        return out

    def resumed(self, until, m, t):
        e = self.wait_state("running", m, until)
        if not e:
            return {"ok": False, "reason": "the game never ran again"}
        self.state = "running"
        return {"latency_ms": ms(e["t_recv"] - t)}

    def do_resume(self, until, slug):
        self.human(0.3, 1.5)
        m = self.con.mark()
        if self.hands:
            t = self.hands.tap("a")  # the suspended game, first and focused on home
        else:
            t = now()
            self.con.call("resume", t=t)
        return self.resumed(until, m, t)

    def do_browse(self, until, slug):
        """Along home's row and back (Home shows home, the suspended game
        first and focused), then A on the game's tile, which resumes it."""
        self.human(0.4, 1.0)
        t = now()
        n = self.input_rng.randint(1, 4)
        for b in ["right"] * n + ["left"] * n:
            self.hands.tap(b)
            self.sleep(0.25)
        moved = self.wait_rec("launcher", "focus_moved", t, min(until, now() + 1.0), screen="home")
        if not moved:
            return {"ok": False, "reason": "home's focus didn't move"}
        self.human(0.5, 2.0)
        m = self.con.mark()
        t_res = self.hands.tap("a")
        out = self.resumed(until, m, t_res)
        press = self.wait_rec("launcher", "resume_press", t, min(until, now() + 1.0))
        out["source"] = press and press.get("source")
        if out.get("ok", True) and out["source"] != "tile":
            out.update(ok=False, reason=f"resumed from {out['source']!r}, not the game's tile")
        return out

    def do_quit(self, until, slug):
        """Close game: Options (Start) on the suspended game, then A on
        Close game, first on its menu (the supervisor's Quit)."""
        self.human(0.4, 1.0)
        save = ((self.game or {}).get("launch") or {}).get("save")
        before = scan_saves(save) if save else None
        m = self.con.mark()
        if self.hands:
            self.hands.tap("start")
            self.sleep(0.4)
            t = self.hands.tap("a")
        else:
            t = now()
            self.con.call("quit")
        term = self.wait_ev(lambda e: e.get("event") in ("terminated", "disconnected"), m, until)
        idle = self.wait_state("idle", m, until)
        g, self.game = self.game, None
        self.state = "idle" if idle else self.state
        if not term or term.get("reason") != "quit":
            return {"ok": False, "reason": f"ended as {term and term.get('reason')}, not quit"}
        if not idle:
            return {"ok": False, "reason": "never back to idle"}
        return {"latency_ms": ms(idle["t_recv"] - t), **self.check_save(g, before, t, until)}

    def check_save(self, g, before=None, t_quit=None, until=None):
        """A game that wrote saves (the supervisor's saved events) has them
        on disk once it's gone, in its save directory.

        before is the directory's scan as the quit was sent, at t_quit. A
        save the game wrote as it quit (probe saves only then) is said by
        the supervisor's watcher once it has settled, a poll after the game
        has gone, which is often after the idle state the quit waited for:
        when the directory changed, a moment's wait for that saved event
        (until the action's deadline at most), or the save would go
        unchecked. One that doesn't come is noted, not failed."""
        if not g:
            return {}
        ev = self.logs["events"]
        ev.poll()
        path = g["launch"].get("save")
        on_quit = bool(path and before is not None and t_quit is not None
                       and scan_saves(path)[2] != before[2])
        if on_quit:
            deadline = min(now() + QUIT_SAVE_WAIT_S, until or float("inf"))
            while not ev.all("saved", t_quit, game=g["gid"]) and now() < deadline:
                time.sleep(0.05)
                ev.poll()
        saved = ev.all("saved", g["t"], game=g["gid"])
        out = {"saves": len(saved)}
        if on_quit and not ev.all("saved", t_quit, game=g["gid"]):
            out["watcher"] = "the supervisor sent no saved event for the save on Quit"
        if (saved or on_quit) and path:
            total, files, _ = scan_saves(path)
            out.update(save_bytes=total, save_files=files)
            if not files:
                return {**out, "ok": False, "reason": f"save missing: nothing in {path}"}
        return out

    def do_pad_replug(self, until, where):
        if where == "game":
            m = self.con.mark()
            t = now()
            self.hands.unplug()
            e = self.wait_state("paused", m, until)
            if not e:
                return {"ok": False, "reason": "the game didn't pause when its pad went"}
            self.state = "paused"
            out = {"latency_ms": ms(e["t_recv"] - t)}
            if not self.wait_rec("launcher", "pair_open", t, until, why="pad_lost"):
                return {**out, "ok": False, "reason": "the reconnect panel didn't open over the game"}
            out["pairing_screen"] = True
            self.human(1.0, 3.0)
            t2 = now()
            self.hands.plug()
            # couchmix-input gives a game's slots, and says so in its log.
            back = self.wait_rec("input", "game_slot", t2, until, key=PAD_KEY)
            if not back:
                return {**out, "ok": False, "reason": "the pad didn't get its slot back"}
            out.update(slot=back.get("slot"), back_ms=ms(back["t"] - t2))
            m = self.con.mark()
            t3 = self.hands.tap("a")  # Resume directly from the reconnect panel
            r = self.resumed(until, m, t3)
            out["resume_ms"] = r.get("latency_ms")
            if not r.get("ok", True):
                return {**out, "ok": False, "reason": f"Resume after the pad came back: {r['reason']}"}
            return out
        t = now()
        self.hands.unplug()
        gone = self.wait_rec("input", "pad_removed", t, until, key=PAD_KEY)
        if not gone:
            return {"ok": False, "reason": "couchmix-input didn't see the pad go"}
        self.human(1.0, 3.0)
        t2 = now()
        self.hands.plug()
        added = self.wait_rec("input", "pad_added", t2, until, key=PAD_KEY)
        if not added:
            return {"ok": False, "reason": "couchmix-input didn't see the pad come back"}
        return {"latency_ms": ms(gone["t"] - t), "back_ms": ms(added["t"] - t2), "slot": added.get("slot"),
                "pairing_screen": self.close_pairing_screen(t, until)}

    def close_pairing_screen(self, t, until):
        """The pad was gone long enough for the launcher's pairing screen to
        come up by itself (no controller for 3 s), which
        stays until it's closed: B, as a player would. Whether it came up."""
        self.sleep(0.5)  # it can come up just as the pad comes back
        if not self.wait_rec("launcher", "pair_open", t, now(), why="no_controller"):
            return False
        t2 = self.hands.tap("b")
        self.wait_rec("launcher", "pair_close", t2, min(until, now() + 3))
        self.sleep(0.3)
        return True

    def kill(self, unit):
        """SIGKILL a unit's main process, as a crash would; counted only
        when systemctl did it, so the summary expects exactly the restarts
        the soak caused. Not the whole unit: that's a write to its
        cgroup.kill, and on kernels 6.14 to 7.2 (the Pi's 6.18) a process
        cloned straight into a cgroup after its cgroup.kill, as systemd
        starts a service, dies at birth (fixed by 8e3599202166).
        RestartMode=direct sometimes starts the unit again in the same
        cgroup, and that start died: a soak saw a restart it didn't
        cause. systemd ends the rest of the unit itself
        (KillMode=)."""
        r = systemctl("kill", "--kill-whom=main", "-s", "KILL", unit)
        if not r or r.returncode != 0:
            raise RuntimeError(f"systemctl kill {unit}: {r and r.stderr.strip()}")
        self.kills[unit] += 1

    def do_kill_launcher(self, until, where):
        t = now()
        self.kill("couchmix-launcher.service")
        start = self.wait_rec("launcher", "launcher_start", t, until)
        if not start:
            return {"ok": False, "reason": "the launcher didn't start again"}
        first = self.wait_rec("launcher", "first_frame", t, until)
        if not first:
            return {"ok": False, "reason": "the launcher started but drew no frame",
                    "start_ms": ms(start["t"] - t)}
        return {"latency_ms": ms(first["t"] - t), "start_ms": ms(start["t"] - t)}

    def do_kill_supervisor(self, until, where):
        game = self.game
        old = (unit_show(["couchmix-supervisor.service"]).get("couchmix-supervisor.service") or {}).get("main_pid")
        t = now()
        self.kill("couchmix-supervisor.service")
        self.con.close()
        self.game, self.state = None, "idle"
        # Wait for systemd to start a new one: until the old one is reaped
        # (a zombie leader still holds its listening socket while its
        # threads die), a connection can land in the old backlog and wait
        # for an answer that never comes.
        new = None
        while now() < until:
            new = (unit_show(["couchmix-supervisor.service"]).get("couchmix-supervisor.service") or {}).get(
                "main_pid")
            if new and new != old:
                break
            self.sleep(0.05)
        st = None
        while now() < until and st is None:
            try:
                self.con.connect(timeout=max(0.5, min(5.0, until - now())))
                st = self.con.call("status", timeout=5)
            except (OSError, TimeoutError):
                self.sleep(0.2)
        if st is None:
            return {"ok": False, "reason": "the supervisor didn't come back"}
        out = {"latency_ms": ms(now() - t), "state": st.get("state"), "with_game": bool(game), "pid": new}
        if st.get("state") != "idle":
            return {**out, "ok": False, "reason": f"back {st.get('state')}, not idle"}
        if game:
            reaped = self.wait_rec("events", "reap_stale", t, until)
            r = systemctl("list-units", "--plain", "--no-legend", "--state=active", "couchmix-game-*.scope")
            left = r.stdout.strip() if r else ""
            out["reaped"] = bool(reaped)
            if not reaped or left:
                return {**out, "ok": False, "reason": f"the old game wasn't reaped ({left or 'no reap_stale'})"}
        # The launcher requests profiles on reconnect. This driver never
        # requests profiles, so its own status probes cannot satisfy the wait.
        back = self.wait_rec("events", "cmd", t, until, cmd="profiles")
        if not back:
            return {**out, "ok": False, "reason": "the launcher didn't reconnect"}
        out["launcher_back_ms"] = ms(back["t"] - t)
        return out

    def churn(self):
        """Register and remove a separate copy while the selected game stays installed."""
        if self.act("add", self.do_add)["ok"] and self.act("remove", self.do_remove)["ok"]:
            self.act("readd", self.do_add)

    def do_add(self, until):
        t = now()
        gid = register_project(self.con, Path(self.a.games_dir, self.names[0]), Path(self.a.dev), self.churn_slug)
        rec = self.con.call("game", id=gid).get("game") or {}
        if rec.get("state") != "installed":
            return {"ok": False, "reason": f"registration did not install {gid}"}
        return {"latency_ms": ms(now() - t), "size": rec.get("size")}

    def do_remove(self, until):
        t = now()
        r = self.con.call("remove", id=self.churn_gid)
        if not r.get("ok"):
            return {"ok": False, "reason": f"remove refused: {r}"}
        if self.con.call("game", id=self.churn_gid).get("game"):
            return {"ok": False, "reason": "still in the library"}
        if os.path.exists(os.path.join(self.a.dev, self.churn_slug)):
            return {"ok": False, "reason": "its dev folder is still on disk"}
        return {"latency_ms": ms(now() - t)}


# ─── the summary ──────────────────────────────────────────────────────────


def theil_sen(points, strata=True):
    """The median of the slopes between every two points (t, y[, stratum]).
    With strata, only between points of the same stratum (a game running
    or not): a service's memory steps when a game shares its libraries,
    and a run that happens to have more games late on would otherwise
    look like a leak (the seasonal Kendall slope). None with no pairs."""
    pts = list(points)
    if len(pts) > 400:  # every pair is O(n^2): an even subsample is plenty
        step = len(pts) / 400
        pts = [pts[int(i * step)] for i in range(400)]
    slopes = []
    for i, p in enumerate(pts):
        for q in pts[i + 1:]:
            if q[0] <= p[0]:
                continue
            if strata and len(p) > 2 and p[2] != q[2]:
                continue
            slopes.append((q[1] - p[1]) / (q[0] - p[0]))
    return statistics.median(slopes) if slopes else None


def after_warmup(points, warm=None):
    """points are (t, y, (stratum, life)), life being the process's pid:
    leaves out the start of each life that began during the run: its first
    half, but at least warm seconds (WARMUP_S) and at most WARMUP_MAX_S. A
    restarted service loads and caches as it starts, and some of it waits
    for its first use (the first Home, the first pad unplugged);
    the launcher takes about 20 minutes to settle. A leak shows in a
    life's later part as much as in its start. A life there from the first
    point on is kept whole."""
    warm = WARMUP_S if warm is None else warm
    if not points:
        return []
    spans = life_spans(points)
    first = {}
    for p in points:
        first.setdefault(p[2][1], p[0])
    t_first = points[0][0]
    return [p for p in points if first[p[2][1]] == t_first
            or p[0] >= first[p[2][1]] + max(warm, min(spans[p[2][1]] / 2, WARMUP_MAX_S))]


def life_spans(points):
    """{life: seconds from its first point to its last} for points as
    after_warmup takes them."""
    first, last = {}, {}
    for p in points:
        first.setdefault(p[2][1], p[0])
        last[p[2][1]] = p[0]
    return {life: last[life] - first[life] for life in first}


def judged(points, spans, long_s=None):
    """With more than one life (spans), only the points of the lives that
    lasted long_s or more: a short one may not have settled yet. A single
    life is judged whatever its length."""
    long_s = LONG_LIFE_S if long_s is None else long_s
    if len(spans) < 2:
        return points
    return [p for p in points if spans[p[2][1]] >= long_s]


def trend(points, t0, t_end, limit, least, per=3600.0):
    """The slope per hour over the run's last 2/3, and whether it flags.
    The growth is that slope over the window's length: what a process
    restarted in the meantime would have grown by, had it lived."""
    w = [p for p in points if p[0] >= t0 + (t_end - t0) / 3]
    out = {"n": len(w), "first": points[0][1] if points else None, "last": points[-1][1] if points else None,
           "max": max((p[1] for p in points), default=None), "slope_h": None, "growth": None, "flag": False}
    if len(w) < 6:
        out["note"] = "too few samples"
        return out
    s = theil_sen(w)
    if s is None:
        out["note"] = "no pairs"
        return out
    span = w[-1][0] - w[0][0]
    out["slope_h"] = s * per
    out["growth"] = s * span
    out["flag"] = out["slope_h"] > limit and out["growth"] >= least
    return out


def slowed(first, last):
    """Whether an action got slower between two windows: its p95 half as
    much again and more than 20 ms (500 ms for one that takes seconds).
    The p95 of a handful is its slowest, so under 10 a window compares
    medians (3 at least), and says which: (slowed, percentile)."""
    n = min(len(first), len(last))
    if n < 3:
        return False, 95
    p = 95 if n >= 10 else 50
    a, b = pct(first, p), pct(last, p)
    return b > 1.5 * a and b - a > (20 if a < 1000 else 500), p


def restarts_seen(counts):
    """Automatic restarts over a unit's NRestarts, one per sample. systemd
    puts the count back to 0 on a manual start or reset-failed: a drop
    means it counted again from 0."""
    n = 0
    for a, b in zip(counts, counts[1:]):
        n += b - a if b >= a else b
    return n


def read_records(path):
    out = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def hms(s):
    s = int(s)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


def fmt(v, digits=1):
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


def windows(t0, t_end):
    """The first and last hour; the first and last third of a run under 3 h."""
    dur = t_end - t0
    if dur >= 3 * 3600:
        return (t0, t0 + 3600), (t_end - 3600, t_end), "hour"
    return (t0, t0 + dur / 3), (t_end - dur / 3, t_end), "third"


def summarize(d):
    """soak.md (and summary.json) from a run's files: what's flagged first,
    then each service's trend (TRENDS, over the last 2/3 of the run, one
    process's life at a time), the logs against their bounds and free
    disk, every failed action, saves, how games ended, each action's
    latency in the first and last hour (third, for a run under 3 h), Home's
    p95 per hour against the limit, restarts the soak didn't cause, OOM
    kills, frame drops and the log records worth a look. Works on a run
    that died too."""
    run = {}
    try:
        with open(os.path.join(d, "run.json")) as f:
            run = json.load(f)
    except (OSError, ValueError):
        pass
    samples = [s for s in read_records(os.path.join(d, "samples.jsonl")) if "services" in s]
    actions = [a for a in read_records(os.path.join(d, "actions.jsonl")) if "skipped" not in a]
    skipped = [a for a in read_records(os.path.join(d, "actions.jsonl")) if "skipped" in a]
    failures = read_records(os.path.join(d, "failures.jsonl"))
    limits = run.get("limits") or {}
    args = run.get("args") or {}
    ts = [s["t"] for s in samples] + [a["t"] for a in actions] + [f["t"] for f in failures]
    t0 = run.get("t0") or (min(ts) if ts else 0)
    t_end = run.get("t_end") or (max(ts) if ts else t0)
    dur = max(1.0, t_end - t0)
    flags = []
    unjudged = []  # growth that can't be told from settling: worth a look, not a flag
    L = []  # noqa: N806
    summary = {"dir": d, "duration_s": dur, "samples": len(samples), "actions": len(actions),
               "failures": len(failures)}

    # ── trends ──
    def stratum(s, n):
        """A game running or not, and the service's process: the soak
        restarts the launcher and the supervisor, which resets them, so
        only samples of one process are compared."""
        svc = s["services"][n]
        return ("game" if s.get("game") else "idle", svc.get("main") or (svc.get("pids") or [None])[0])

    def series(present, n, src, div):
        pts = [(s["t"], s["services"][n][src] / div, stratum(s, n)) for s in present
               if s["services"][n].get(src) is not None]
        return after_warmup(pts), life_spans(pts)

    def judge(present, n, src, div, limit, least):
        """The trend over the lives long enough to judge, or, with none,
        over them all for the numbers, unflagged, and a note saying why."""
        pts, spans = series(present, n, src, div)
        kept = judged(pts, spans)
        if kept or not pts:
            return trend(kept, t0, t_end, limit, least)
        tr = trend(pts, t0, t_end, limit, least)
        short = statistics.median(spans.values()) / 60
        would = tr["slope_h"] is not None and tr["slope_h"] > limit and tr["growth"] >= least
        tr.update(flag=False, unjudged=would,
                  note=f"lives of ~{short:.0f} min, too short to tell settling from a leak "
                       f"(judged on lives of {LONG_LIFE_S // 60} min or more)")
        return tr

    names = []
    for s in samples:
        for n in s.get("services", {}):
            if n not in names:
                names.append(n)
    rows, mem_rows, trends = [], [], {}
    for n in names:
        present = [s for s in samples if n in s["services"]]
        if len(present) < max(3, len(samples) // 2):
            continue
        lives = len({stratum(s, n)[1] for s in present})
        for field in ("pss_mb", "fds", "threads", "procs"):
            src = "pss_kb" if field == "pss_mb" else field
            div = 1024 if field == "pss_mb" else 1
            limit, least = TRENDS[field]
            tr = judge(present, n, src, div, limit, least)
            tr["lives"] = lives
            trends[f"{n}.{field}"] = tr
            mark = ""
            if n == "soak":
                tr["flag"], tr["unjudged"], mark = False, False, " (the soak itself; not flagged)"
            elif n == "planted-leak":
                mark = " (planted)"
            if tr["flag"]:
                flags.append(f"{n} {field} grows {tr['slope_h']:.2f}/h")
            if tr.get("unjudged"):
                unjudged.append(f"{n} {field} grows {tr['slope_h']:.2f}/h within lives too short to see it "
                                f"level off")
            rows.append(f"| {n}{mark} | {field} | {lives} | {tr['n']} | {fmt(tr['first'])} | {fmt(tr['last'])} | "
                        f"{fmt(tr['max'])} | {fmt(tr['slope_h'], 2)} | {fmt(tr['growth'], 2)} | "
                        f"{limit}/h, {least} | {'**FLAG**' if tr['flag'] else tr.get('note', '')} |")
        info = []
        for field, src in (("rss_mb", "rss_kb"), ("anon_mb", "anon_kb"), ("uss_mb", "uss_kb")):
            tr = judge(present, n, src, 1024, float("inf"), 0)
            info.append(f"{fmt(tr['last'])}" + (f" ({tr['slope_h']:.2f}/h)" if tr["slope_h"] is not None else ""))
        mem_rows.append(f"| {n} | " + " | ".join(info) + " |")
    disk_rows = []
    for field, src in (("library_mb", "library_bytes"), ("downloads_mb", "downloads_bytes"),
                       ("saves_mb", "saves_bytes")):
        pts = [(s["t"], s["disk"][src] / 2**20) for s in samples if (s.get("disk") or {}).get(src) is not None]
        if not pts:
            continue
        limit, least = DISK_TRENDS[field]
        tr = trend(pts, t0, t_end, limit, least)
        trends[field] = tr
        if tr["flag"]:
            flags.append(f"{field} grows {tr['slope_h']:.2f} MB/h")
        disk_rows.append(f"| {field} | {tr['n']} | {fmt(tr['first'])} | {fmt(tr['last'])} | {fmt(tr['max'])} | "
                         f"{fmt(tr['slope_h'], 2)} | {fmt(tr['growth'], 2)} | {limit}/h, {least} | "
                         f"{'**FLAG**' if tr['flag'] else tr.get('note', '')} |")
    summary["trends"] = trends

    # ── logs and disk ──
    disks = [s["disk"] for s in samples if s.get("disk")]
    bound = limits.get("logs_bound") or LOGS_BOUND
    log_max = limits.get("log_max") or LOG_MAX
    runs_keep = limits.get("runs_keep") or RUNS_KEEP
    runs_max = limits.get("runs_max") or RUNS_MAX
    disk_lines = []
    if disks:
        mb = 2**20
        # Files in results/ the run never changed (left by older bench runs
        # or milestones): no service wrote them, so they don't count against
        # the bound or the rotation.
        sizes = {}
        for x in disks:
            for name, size in (x.get("files") or {}).items():
                sizes.setdefault(name, set()).add(size)
        first_files = disks[0].get("files") or {}
        static = {n: first_files[n] for n, v in sizes.items() if n in first_files and len(v) == 1
                  and all(n in (x.get("files") or {}) for x in disks)}
        static_bytes = sum(static.values())
        logs = [x["logs_bytes"] - static_bytes for x in disks]
        pts = [(s["t"], (s["disk"]["logs_bytes"] - static_bytes) / mb) for s in samples if s.get("disk")]
        tr = trend(pts, t0, t_end, float("inf"), 0)
        disk_lines.append(f"- The services' logs and runs/: {max(logs) / mb:.1f} MB at most, {logs[-1] / mb:.1f} MB at "
                          f"the end, growing {fmt(tr['slope_h'], 2)} MB/h over the last 2/3; the bound is "
                          f"{bound / mb:.0f} MB.")
        if max(logs) > bound:
            flags.append(f"results/ logs reached {max(logs) / mb:.1f} MB, over the {bound / mb:.0f} MB bound")
        biggest = {}
        for x in disks:
            for name, size in (x.get("files") or {}).items():
                if name not in static:
                    biggest[name] = max(biggest.get(name, 0), size)
        over = {n: v for n, v in biggest.items() if re.search(r"\.jsonl(\.1)?$", n) and v > log_max + 65536}
        top = sorted(biggest.items(), key=lambda kv: -kv[1])[:6]
        disk_lines.append("- Largest logs: " + ", ".join(f"{n} {v / mb:.2f} MB" for n, v in top) + ".")
        if static:
            disk_lines.append(f"- Not written during the run, so left out: {len(static)} files, "
                              f"{static_bytes / mb:.1f} MB.")
        for n, v in over.items():
            flags.append(f"{n} reached {v / mb:.1f} MB, past its {log_max / mb:.0f} MB rotation")
        runs = max(x.get("runs", 0) for x in disks)
        runs_bytes = max(x.get("runs_bytes", 0) for x in disks)
        disk_lines.append(f"- runs/: {runs} runs at most (keeps {runs_keep}, plus the running game's), "
                          f"{runs_bytes / mb:.1f} MB at most.")
        if runs > runs_keep + 1:
            flags.append(f"runs/ held {runs} runs, more than {runs_keep} and the running game's")
        if runs_bytes > runs_max + 48 * mb:
            flags.append(f"runs/ reached {runs_bytes / mb:.0f} MB")
        free = [x["free_bytes"] for x in disks if x.get("free_bytes") is not None]
        if free:
            pts = [(s["t"], s["disk"]["free_bytes"] / mb) for s in samples
                   if (s.get("disk") or {}).get("free_bytes") is not None]
            tr = trend(pts, t0, t_end, float("inf"), 0)
            disk_lines.append(f"- Free disk: {free[0] / mb:.0f} MB at the start, {min(free) / mb:.0f} MB at the "
                              f"least, {fmt(tr['slope_h'], 1)} MB/h over the last 2/3.")
            if min(free) < LOW_DISK:
                flags.append(f"free disk went down to {min(free) / mb:.0f} MB")
        soak_mb = dir_bytes(d) / mb
        disk_lines.append(f"- This run's own files: {soak_mb:.1f} MB.")

    # ── heat ──
    heat = [s["thermal"] for s in samples if s.get("thermal")]
    temps = [h["temp_c"] for h in heat if h.get("temp_c") is not None]
    bits = [h["throttled"] for h in heat if h.get("throttled") is not None]
    linux_th = [bool(h["linux_throttled"]) for h in heat if h.get("linux_throttled") is not None]
    heat_line = "No temperature readings (no vcgencmd or thermal zones here)."
    if temps:
        span = f"{min(temps):.1f} to {max(temps):.1f} °C, median {statistics.median(temps):.1f}"
        if bits:
            throttled = functools.reduce(lambda a, b: a | b, bits, 0)
            # get_throttled's low bits are now (under-voltage, capped, throttled,
            # soft limit); bits 16-19 are the same since boot, so an under-voltage
            # before the run shows in every sample: only new ones count.
            new = (throttled & 0xF) | (throttled & 0xF0000 & ~bits[0])
            heat_line = f"{span}; throttled bits seen: 0x{throttled:x} (0x{bits[0]:x} at the start)."
            if new:
                flags.append(f"the console reported throttling or under-voltage during the run (0x{new:x})")
        elif linux_th:
            throttled_n = sum(linux_th)
            if throttled_n:
                heat_line = f"{span}; thermal throttling seen in {throttled_n}/{len(linux_th)} samples."
                flags.append(f"the console reported thermal throttling during the run ({throttled_n}/{len(linux_th)} samples)")
            else:
                heat_line = f"{span}; thermal throttling: none seen."
        else:
            heat_line = f"{span}."

    # ── failures ──
    fail_kinds = Counter(f.get("kind") for f in failures)
    if failures:
        flags.append(f"{len(failures)} failed actions ({', '.join(f'{k} {v}' for k, v in fail_kinds.items())})")

    # ── saves, ends, restarts, OOM ──
    def total(key):
        c = Counter()
        for s in samples:
            c.update(s.get(key) or {})
        return c
    saves = total("saves")
    ends = total("terminated")
    missing = [a for a in actions if not a.get("ok", True) and str(a.get("reason", "")).startswith("save")]
    unsaid = [a for a in actions if a.get("watcher")]  # saves on Quit with no saved event
    if missing:
        flags.append(f"saves: {len(missing)} missing after a quit")
    odd_ends = {k: v for k, v in ends.items() if k not in EXPECTED_ENDS}
    if odd_ends:
        flags.append("games ended badly: " + ", ".join(f"{k} {v}" for k, v in odd_ends.items()))
    kills = Counter(run.get("kills") or {})
    if not kills:  # run.json from a run that died: count them from the actions
        for a in actions:
            if str(a.get("reason", "")).startswith("RuntimeError: systemctl kill"):
                continue  # systemctl didn't kill it
            if a["kind"] == "kill_launcher":
                kills["couchmix-launcher.service"] += 1
            elif a["kind"] == "kill_supervisor":
                kills["couchmix-supervisor.service"] += 1
    restart_rows = []
    unit_names = []
    for s in samples:
        for u in s.get("units") or {}:
            if u not in unit_names:
                unit_names.append(u)
    for u in unit_names:
        seen = [s["units"][u] for s in samples if u in (s.get("units") or {})]
        delta = restarts_seen([x.get("nrestarts") or 0 for x in seen])
        failed = sum(1 for x in seen if x.get("active") == "failed")
        limit_hit = sum(1 for x in seen if x.get("result") == "start-limit-hit")
        unexpected = delta - kills.get(u, 0)
        restart_rows.append(f"| {u} | {seen[0]['nrestarts']} | {seen[-1]['nrestarts']} | {delta} | "
                            f"{kills.get(u, 0)} | {unexpected} | {failed} | {seen[-1].get('active')} |")
        if unexpected > 0:
            flags.append(f"{u} restarted {unexpected} times the soak didn't cause")
        if failed:
            flags.append(f"{u} was failed in {failed} samples")
        if limit_hit:
            flags.append(f"{u} hit its start limit ({limit_hit} samples)")
    ooms = [s.get("oom_kill") for s in samples if s.get("oom_kill") is not None]
    oom_delta = (ooms[-1] - ooms[0]) if ooms else None
    if oom_delta:
        flags.append(f"{oom_delta} OOM kills")
    reboot_lines = [line for s in samples for line in s.get("reboot_log") or []]
    if reboot_lines:
        flags.append(f"the reboot fallback fired {len(reboot_lines)} times: {reboot_lines[0][:160]}")

    # ── log anomalies ──
    kinds_by_log = {}
    for s in samples:
        for log, kinds in (s.get("logs") or {}).items():
            kinds_by_log.setdefault(log, Counter()).update(kinds)
    anomalies = []
    for log, kinds in kinds_by_log.items():
        for k, v in sorted(kinds.items(), key=lambda kv: str(kv[0])):
            if k in BAD_KINDS.get(log, ()) or re.search(r"error|fail|crash|exception|timeout|refused|silent",
                                                        str(k)):
                anomalies.append((log, k, v))
                if k in BAD_KINDS.get(log, ()):
                    flags.append(f"{log}: {v} '{k}' records")

    # ── latencies ──
    (f0, f1), (l0, l1), wname = windows(t0, t_end)
    lat_rows = []
    kinds = []
    for a in actions:
        if a["kind"] not in kinds:
            kinds.append(a["kind"])
    for k in kinds:
        acts = [a for a in actions if a["kind"] == k]
        bad = sum(1 for a in acts if not a.get("ok", True))
        first = [a["latency_ms"] for a in acts if a.get("latency_ms") is not None and f0 <= a["t"] < f1]
        last = [a["latency_ms"] for a in acts if a.get("latency_ms") is not None and l0 <= a["t"] <= l1]
        allv = [a["latency_ms"] for a in acts if a.get("latency_ms") is not None]
        slow, p = slowed(first, last)
        if slow:
            flags.append(f"{k} slowed: p{p} {pct(first, p)} ms in the first {wname}, {pct(last, p)} ms in the last")
        lat_rows.append(f"| {k} | {len(acts)} | {bad} | {fmt(pct(allv, 50))} | {fmt(pct(allv, 95))} | "
                        f"{len(first)} | {fmt(pct(first, 50))} | {fmt(pct(first, 95))} | {len(last)} | "
                        f"{fmt(pct(last, 50))} | {fmt(pct(last, 95))} | {'**slower**' if slow else ''} |")
    home_limit = limits.get("home_ms") or 30
    bin_s = 3600 if dur >= 2 * 3600 else max(60.0, dur / 4)
    home_rows = []
    homes = [a for a in actions if a["kind"] == "home" and a.get("latency_ms") is not None]
    nb = int(math.ceil(dur / bin_s))
    for b in range(nb):
        lo, hi = t0 + b * bin_s, t0 + (b + 1) * bin_s
        v = [a["latency_ms"] for a in homes if lo <= a["t"] < hi]
        if not v:
            continue
        p95 = pct(v, 95)
        over = p95 > home_limit
        if over:
            flags.append(f"Home p95 {p95} ms in {hms(lo - t0)}-{hms(hi - t0)}, over {home_limit} ms")
        home_rows.append(f"| {hms(lo - t0)}-{hms(min(hi, t_end) - t0)} | {len(v)} | {pct(v, 50)} | {p95} | "
                         f"{max(v)} | {'over' if over else 'ok'} |")

    # ── frames ──
    lf = [s.get("launcher_frames") or {} for s in samples]

    def drops_per_k(ss):
        n = sum((s.get("launcher_frames") or {}).get("n", 0) for s in ss)
        dr = sum((s.get("launcher_frames") or {}).get("dropped", 0) for s in ss)
        return n, dr, (round(1000 * dr / n, 1) if n else None)
    lf_all = drops_per_k(samples)
    lf_first = drops_per_k([s for s in samples if f0 <= s["t"] < f1])
    lf_last = drops_per_k([s for s in samples if l0 <= s["t"] <= l1])
    if lf_first[2] is not None and lf_last[2] is not None and lf_last[2] > 2 * lf_first[2] + 5:
        flags.append(f"the launcher drops more frames: {lf_first[2]} per 1000 in the first {wname}, "
                     f"{lf_last[2]} in the last")
    game_mem = {}
    for s in samples:
        g = s.get("game")
        if g:
            slug = g.get("slug") or g.get("cart")  # older saved soak reports
            if slug:
                game_mem.setdefault(slug, []).append(g["pss_kb"] / 1024)

    # ── write ──
    summary["flags"] = flags
    summary["unjudged"] = unjudged
    started = time.strftime("%Y-%m-%d %H:%M", time.localtime(run["wall0"])) if run.get("wall0") else "?"
    L += [f"# Soak {os.path.basename(os.path.normpath(d))}", "",
          f"{hms(dur)} on {run.get('host', '?')} ({run.get('model') or run.get('machine', '?')}), from "
          f"{started}, seed {run.get('seed')}, pad {args.get('pad')}, scale {args.get('scale')}, "
          f"samples every {args.get('sample_every')} s; periodic actions every "
          f"{', '.join(f'{k} {v:.0f} s' for k, v in (run.get('every_s') or {}).items())}"
          + (f", no kills after {hms(args['kill_until'] * args.get('hours', 0) * 3600)}"
             if args.get("kill_until", 1) < 1 else "") + ". "
          f"systemd: {run.get('systemd')}. {len(actions)} actions, {len(failures)} failed, {len(samples)} samples.",
          ""]
    if flags:
        L += [f"**{len(flags)} flagged:**", ""] + [f"- {x}" for x in flags] + [""]
    else:
        L += ["**Nothing flagged.**", ""]
    if unjudged:
        L += ["**Not judged** (the soak's kills keep these lives short; `--kill-until` leaves a long one):", ""]
        L += [f"- {x}" for x in unjudged] + [""]
    counts = Counter(a["kind"] for a in actions)
    L += ["## What it did", "", ", ".join(f"{k} {v}" for k, v in counts.items()) + "."]
    if skipped:
        L += ["", "Skipped for the run: " + "; ".join(f"{a['kind']} ({a['skipped']})" for a in skipped) + "."]
    L += ["", "## Trends", "",
          "Theil-Sen slope over the run's last 2/3, per hour, between samples taken alike: of the same process "
          f"(a restart starts a new life; its first half, {WARMUP_S // 60} to {WARMUP_MAX_S // 60} min of it, is "
          f"left out, and with more than one life only those of {LONG_LIFE_S // 60} min or more are judged) and "
          "both with a game running or both without. Growth is that slope over the window. Flagged when the "
          "slope is over the limit and the growth at least the second number. Memory is PSS in MB, summed over "
          "a unit's processes.", "",
          "| Service | Series | Lives | n | First | Last | Max | Slope/h | Growth | Limit | |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    L += rows
    L += ["", "| Disk | n | First | Last | Max | Slope/h | Growth | Limit | |", "|---|---|---|---|---|---|---|---|---|"]
    L += disk_rows
    L += ["", "Other memory, at the end (slope/h over the last 2/3, not flagged):", "",
          "| Service | RSS MB | Anonymous MB | USS MB |", "|---|---|---|---|"] + mem_rows
    L += ["", "## Logs and disk", ""] + disk_lines
    L += ["", "## Heat", "", heat_line]
    L += ["", "## Failed actions", ""]
    if failures:
        L += [", ".join(f"{k}: {v}" for k, v in fail_kinds.items()) + ".", "",
              "| At | Action | Why |", "|---|---|---|"]
        for f in failures:
            L.append(f"| {hms(f.get('elapsed', f['t'] - t0))} | {f.get('kind')} | "
                     f"{str(f.get('reason')).replace('|', '/')[:200]} |")
    else:
        L += ["None."]
    L += ["", "## Saves", "",
          f"{saves.get('saved', 0)} written; {len(missing)} missing after a quit."
          + (f" {len(unsaid)} written on Quit without a saved event from the supervisor." if unsaid else "")]
    L += ["", "## Games' ends", "", ", ".join(f"{k}: {v}" for k, v in ends.most_common()) or "None seen."]
    L += ["", f"## Latency, first {wname} and last", "",
          "ms. launch, resume, browse (the tile's A): to the running state; home: to home painted; "
          "quit: to idle; remove: to its reply; pad_replug: unplugged to paused (a game) or to couchmix-input seeing "
          "it go; kill_launcher: to its first frame; kill_supervisor: to its answer; add, readd: to installed.",
          "",
          f"| Action | n | Failed | p50 | p95 | First {wname} n | p50 | p95 | Last {wname} n | p50 | p95 | |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|"] + lat_rows
    L += ["", f"## Home, p95 per {'hour' if bin_s == 3600 else f'{bin_s / 60:.0f} min'}", "",
          f"Press to home painted over the game; the limit is {home_limit} ms.", "",
          "| When | n | p50 | p95 | Max | |", "|---|---|---|---|---|---|"] + home_rows
    L += ["", "## Restarts and OOM kills", "",
          "Restarts are systemd's automatic ones (NRestarts), summed between samples: a manual start or "
          "reset-failed (the soak's recovery restarts couchmix.target) puts the count back to 0.", "",
          "| Unit | NRestarts first | last | Restarts | The soak's kills | Others | Failed samples | At the end |",
          "|---|---|---|---|---|---|---|---|"] + restart_rows
    target_restarts = (run.get("counts") or {}).get("target_restarts")
    if target_restarts:
        L += ["", f"The soak restarted couchmix.target {target_restarts} times to recover."]
    L += ["", f"OOM kills under the user manager: {oom_delta if oom_delta is not None else 'not readable'}; "
              f"games ended as oom: {ends.get('oom', 0)}."]
    dry = run.get("reboot_dry_run")
    L += ["", f"Reboot fallback (couchmix-reboot@, results/reboot.log): {len(reboot_lines)} lines during the run"
              + (f"; dry run {'on' if dry else 'OFF'}" if dry is not None else "") + "."]
    L += [f"- {line[:200]}" for line in reboot_lines[:10]]
    L += ["", "## Frames", "",
          f"Launcher (while animating): {lf_all[0]} frames, {lf_all[1]} dropped ({lf_all[2]} per 1000); first "
          f"{wname} {lf_first[2]} per 1000, last {lf_last[2]}. Its records: "
          f"{sum(x.get('records', 0) for x in lf)}."]
    if game_mem:
        L += ["", "Games' PSS (MB, median and max over samples): " +
              ", ".join(f"{label} {statistics.median(v):.0f}/{max(v):.0f}"
                        for label, v in sorted(game_mem.items(), key=lambda kv: str(kv[0]))) + "."]
    if anomalies:
        L += ["", "## Log records worth a look", "", "| Log | Kind | Count |", "|---|---|---|"]
        L += [f"| {log} | {k} | {v} |" for log, k, v in anomalies]
    L.append("")
    with open(os.path.join(d, "soak.md"), "w") as f:
        f.write("\n".join(L))
    with open(os.path.join(d, "summary.json"), "w") as f:
        json.dump(summary, f, indent=1, default=str)
    return summary


# ─── the leak, for trying the sampler ─────────────────────────────────────


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def leak_main(a):
    """Grow by --mb-per-min, in steps every --every s, written to so the
    pages are resident; up to --max-mb, and only while --until-pid lives."""
    chunks = []
    step = int(a.mb_per_min * (1 << 20) / 60 * a.every)
    cap = a.max_mb * (1 << 20)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    while a.until_pid is None or pid_alive(a.until_pid):
        if step and len(chunks) * step + step <= cap:
            chunks.append(b"\x5a" * step)
        time.sleep(a.every)


def clean_main(a):
    """Remove the soak's games from the library (their saves stay), so the
    launcher shows only the player's own. A later run adds them again."""
    con = Console(a.socket)
    con.connect(10)
    try:
        for directory in sorted(Path(a.dev).glob("soak-*")):
            if owned_project(directory):
                remove_project(con, directory)
                print(f"dev:{directory.name} removed")
    finally:
        con.close()
    return 0


# ─── main ─────────────────────────────────────────────────────────────────


def main(argv=None):
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    home = os.path.expanduser("~/couchmix")
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="play and sample for --hours")
    r.add_argument("--hours", type=float, default=7.0)
    r.add_argument("--seed", type=int, default=1)
    r.add_argument("--pad", choices=["uinput", "none"], default="uinput")
    r.add_argument("--scale", type=float, default=1.0,
                   help="divides the periodic actions' intervals (a short trial: 10)")
    r.add_argument("--every", action="append", default=[], metavar="KIND=SECONDS",
                   help="a periodic action's interval: " + ", ".join(EVERY))
    r.add_argument("--skip", default="", help="periodic actions not to do, comma-separated")
    r.add_argument("--kill-until", type=float, default=1.0, metavar="FRACTION",
                   help="no kills after this fraction of the run (0.5, say), so the launcher and the "
                        "supervisor each have one long life to judge their trends on")
    r.add_argument("--play", default="20,120", help="seconds of play per game, MIN,MAX")
    r.add_argument("--games", default="probe", help="comma-separated diagnostic folder names")
    r.add_argument("--games-dir", default=os.path.join(CONSOLE, "carts", "out"),
                   help="built QA projects produced by console/carts/Makefile")
    r.add_argument("--dev", default=os.path.join(home, "dev"))
    r.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    r.add_argument("--system-socket", default=claim.default_system_socket())
    r.add_argument("--results", default=os.path.join(home, "results"))
    r.add_argument("--github", default=os.path.join(home, "github"))
    r.add_argument("--data", default=os.path.join(home, "data"))
    r.add_argument("--saves", default=os.path.join(home, "saves"))
    r.add_argument("--sample-every", type=float, default=60.0)
    r.add_argument("--stall", type=float, default=300.0, help="the watchdog's limit, s")
    r.add_argument("--deadline-scale", type=float, default=1.0)
    r.add_argument("--plant-leak", type=float, default=0.0, metavar="MB_PER_MIN",
                   help="also run (and watch) a process that grows this fast")
    r.add_argument("--max-snapshots", type=int, default=100)
    r.add_argument("--logs-bound", type=int, default=LOGS_BOUND)
    r.add_argument("--home-limit-ms", type=float, default=30.0)
    r.add_argument("--out", help="the run's directory (default <results>/soak-<time>)")
    claim.add_args(r)
    s = sub.add_parser("summarize", help="write <dir>/soak.md")
    s.add_argument("dir")
    c = sub.add_parser("clean", help="remove the soak's games from the library (saves stay)")
    c.add_argument("--dev", default=os.path.join(home, "dev"))
    c.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    claim.add_args(c)
    k = sub.add_parser("leak", help="a process that only grows")
    k.add_argument("--mb-per-min", type=float, default=1.0)
    k.add_argument("--every", type=float, default=1.0)
    k.add_argument("--max-mb", type=float, default=1024.0, help="stop growing here")
    k.add_argument("--until-pid", type=int, help="exit once this process is gone")
    a = p.parse_args(argv)

    if a.cmd == "summarize":
        res = summarize(a.dir)
        print(open(os.path.join(a.dir, "soak.md")).read())
        return 1 if res["flags"] else 0
    if a.cmd == "leak":
        leak_main(a)
        return 0
    claim.require(a)  # run and clean drive the console
    if a.cmd == "clean":
        return clean_main(a)
    lo, _, hi = a.play.partition(",")
    a.play_range = (float(lo), float(hi or lo))
    a.skip = set(filter(None, a.skip.split(",")))
    return Soak(a).run()


if __name__ == "__main__":
    sys.exit(main())
