#!/usr/bin/env python3
"""Run Couchmix games and serve the RoomGlass control socket.

One JSON command per line. Library and GitHub commands are implemented in
library_service. A launch identifies its installation by dev:slug or
github:owner/repo/slug. The process, pad, save and watchdog lifecycle lives here.
"""

import argparse
import contextlib
import errno
import json
import math
import os
import re
import secrets
import selectors
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from library.github import ReleaseError
from library.registry import parts
from updater.service import COMMANDS as UPDATE_COMMANDS, UpdateService
from supervisor.sessions import InvalidPlayers, Session, assignments, resolve_names
from supervisor.development import Development  # noqa: E402
from supervisor.parental import ParentalControls, DENIED, identity  # noqa: E402
from supervisor.library_service import LibraryService, LIBRARY_COMMANDS, LIBRARY_MUTATIONS  # noqa: E402
from supervisor import shader_prepare as shader_prep  # noqa: E402
from runner import device_profile, hardware, jail as cartjail, manifest as cartmanifest  # noqa: E402
from runner import shader_prepare as runner_prepare  # noqa: E402
from runner.saves import (PRESSURE_SCAN_INTERVAL, MultiSaveWatch, SaveWatch, below_reserve, cache_over, cache_usage,  # noqa: E402
                          data_over, data_usage, growth_over_reserve)
from runner.audio_fader import GameAudioFader
from runner.crash import store_trace
from runner.diagnostics import ThreadSampler, launcher_identity, process_stat, symbolize_crash  # noqa: E402

RAISE_RETRY_S = 0.1  # a raise that failed is tried once more after this
SCOPE_QUERY_SECONDS = 1.0


# Client output backlogs: past LAGGING, download progress is skipped for
# that client; past BACKLOG, it isn't reading and is dropped. A game page
# reply can carry a manifest of up to 1 MiB.
CLIENT_LAGGING = 64 * 1024
CLIENT_BACKLOG = 8 * 1024 * 1024
CLIENT_MAX_LINE = 1024 * 1024  # a command longer than this is junk

RUN_FILE = re.compile(r"^(\d+)-.*\.(log|frames|frames\.1)$")
RUN_LOG_HEAD = 64 * 1024  # what's kept of a run's .log when it's cut back


# ─── Small helpers ────────────────────────────────────────────────────────

# Lines in a run's log that say why a game never started: the dynamic
# loader's, and bwrap's own (the jail couldn't be built).
MISSING_LIBRARY = re.compile(r"error while loading shared libraries: ([^:\n]+)")
JAIL_FAILED = re.compile(r"^bwrap: (.*)$", re.M)
DRM_CONNECTOR = re.compile(r"^card\d+-(.+)$")

def has_connected_display(drm_root="/sys/class/drm"):
    """Whether at least one real DRM connector in drm_root is connected, or True
    when drm_root is disabled, absent, or has no non-Writeback connector status
    files (headless / Docker / unit tests)."""
    if not drm_root:
        return True
    try:
        entries = sorted(os.listdir(drm_root))
    except OSError:
        return True
    saw_connector = False
    for name in entries:
        m = DRM_CONNECTOR.match(name)
        if not m or m.group(1).lower().startswith("writeback"):
            continue
        try:
            with open(os.path.join(drm_root, name, "status")) as f:
                status = f.read().strip()
        except OSError:
            continue
        saw_connector = True
        if status == "connected":
            return True
    return not saw_connector


def oom_kills_in(cgroup):
    """The cgroup's count of OOM kills (memory.events), 0 when it can't be read."""
    try:
        with open(os.path.join(cgroup, "memory.events")) as f:
            for line in f:
                k, v = line.split()
                if k == "oom_kill":
                    return int(v)
    except (OSError, ValueError, TypeError):
        pass
    return 0


def tasks_refused_in(cgroup):
    """How many times a new task (a thread or a process) was refused for a
    pids.max: pids.events' max, 0 when it can't be read. On kernels with
    pids.events.local (the Pi's 6.18, the Docker VM's 6.12) it takes in the
    cgroup's children: see pids_hierarchical."""
    try:
        with open(os.path.join(cgroup, "pids.events")) as f:
            for line in f:
                k, v = line.split()
                if k == "max":
                    return int(v)
    except (OSError, ValueError, TypeError):
        pass
    return 0


_LOCAL_EVENTS = []


def pids_hierarchical(cgroup):
    """Whether cgroup's pids.events counts its children's refusals too: a
    kernel with pids.events.local, unless cgroup2 is mounted with
    pids_localevents for the old, local counts."""
    if not os.path.exists(os.path.join(cgroup, "pids.events.local")):
        return False
    if not _LOCAL_EVENTS:
        try:
            with open("/proc/self/mounts") as f:
                _LOCAL_EVENTS.append(any(len(line.split()) > 3 and line.split()[2] == "cgroup2"
                                         and "pids_localevents" in line.split()[3].split(",") for line in f))
        except OSError:
            _LOCAL_EVENTS.append(True)
    return not _LOCAL_EVENTS[0]


def read_number(path):
    try:
        with open(path) as f:
            return int(f.read().split()[0])
    except (OSError, ValueError, IndexError, TypeError):
        return None


def thread_count(pid):
    """/proc/<pid>/status Threads, or None once it's gone."""
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("Threads:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def may_have_input_capability(bitmap, bit):
    """Linux input sysfs prints unsigned long words with the lowest word last.
    Missing or unreadable sysfs falls back to the evdev capability check."""
    try:
        with open(bitmap) as stream:
            words = [int(word, 16) for word in stream.read().split()]
    except (OSError, ValueError):
        return True
    if not words:
        return True
    word, offset = divmod(bit, struct.calcsize("L") * 8)
    return word < len(words) and bool(words[-1 - word] & (1 << offset))


def catches_sigterm(pid):
    """Whether pid has a handler for SIGTERM (/proc/<pid>/status SigCgt):
    SDL's turns it into SDL_QUIT; GLFW has none, and dies of it. None if
    it can't be read (gone)."""
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("SigCgt:"):
                    return bool(int(line.split()[1], 16) & (1 << (signal.SIGTERM - 1)))
    except (OSError, ValueError, IndexError):
        pass
    return None


def parse_bytes(s):
    s = str(s).strip().upper()
    mult = {"K": 1 << 10, "M": 1 << 20, "G": 1 << 30}
    if s and s[-1] in mult:
        return int(float(s[:-1]) * mult[s[-1]])
    return int(s)


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def resolve_memory_max(spec, meminfo="/proc/meminfo"):
    if str(spec).strip().lower() != "auto":
        return max(0, parse_bytes(spec))
    return hardware.auto_memory_max(hardware.memtotal_bytes(meminfo))


def hardware_override(spec):
    """Read an operator-supplied profile at argument parsing time."""
    try:
        if spec.lstrip().startswith("{"):
            profile = json.loads(spec)
        else:
            with open(spec) as f:
                profile = json.load(f)
        if not isinstance(profile, dict):
            raise ValueError("expected a profile object")
        if "tier" in profile:
            raise ValueError('"tier" is no longer supported; use "gpu_tier" and "cpu_tier"')
        for key in ("gpu_tier", "cpu_tier"):
            if key in profile and profile[key] is not None:
                if type(profile[key]) is not int or not 1 <= profile[key] <= 10:
                    raise ValueError(f"{key} must be an integer from 1 to 10")
        if "bench_needed" in profile and type(profile["bench_needed"]) is not bool:
            raise ValueError("bench_needed must be a boolean")
        if profile.get("preferred_graphics", "gles") not in ("gles", "vulkan"):
            raise ValueError("invalid preferred_graphics")
        graphics = profile.get("graphics")
        if not isinstance(graphics, dict) or not all(
                isinstance(v, str) and re.fullmatch(r"[0-9]+\.[0-9]+", v) for v in graphics.values()):
            raise ValueError("graphics must map API names to major.minor versions")
        for key in ("memory_total_mb", "memory_max_mb"):
            if key in profile and (type(profile[key]) is not int or profile[key] < 0):
                raise ValueError(f"{key} must be a nonnegative integer")
        return profile
    except (ValueError, OSError) as e:
        raise argparse.ArgumentTypeError(str(e)) from e


def resolve_vram_budget(spec, mem_max):
    """Advertised Vulkan heap budget in bytes (COUCHMIX_VRAM_BUDGET): 'auto'
    sets the heap budget to half of MemoryMax; '0' or <= 0 disables clamping."""
    if isinstance(spec, (int, float)):
        val = int(spec)
        return val if val > 0 else 0
    s = str(spec).strip()
    if s.lower() == "auto":
        return max(0, int(mem_max) // 2)
    val = parse_bytes(s)
    return val if val > 0 else 0


def set_oom_score_adj(pid, score=300, proc_root="/proc"):
    """Write score to /proc/<pid>/oom_score_adj so any host-wide OOM prefers the
    game over labwc, PipeWire, and the launcher. Silently ignores OSError."""
    if not pid:
        return False
    try:
        with open(f"{proc_root}/{int(pid)}/oom_score_adj", "w") as f:
            f.write(f"{int(score)}\n")
        return True
    except OSError:
        return False


FDINFO_UNITS = {"": 1, "KiB": 1 << 10, "MiB": 1 << 20, "GiB": 1 << 30}


def fdinfo_bytes(value):
    fields = value.split()
    if not fields or len(fields) > 2 or not fields[0].isascii() or not fields[0].isdigit():
        return 0
    return int(fields[0]) * FDINFO_UNITS.get(fields[1] if len(fields) == 2 else "", 0)


def drm_driver_bytes(pid, accounting, proc_root="/proc", cgroup=None):
    """Count driver allocations once per DRM client across the game's processes."""
    pids = {str(pid)}
    if cgroup:
        try:
            with open(os.path.join(cgroup, "cgroup.procs")) as f:
                pids.update(line.strip() for line in f if line.strip().isdigit())
        except OSError:
            pass
    total, seen = 0, set()
    for process in pids:
        directory = os.path.join(proc_root, process, "fdinfo")
        try:
            fds = os.listdir(directory)
        except OSError:
            continue
        for fd in fds:
            try:
                with open(os.path.join(directory, fd)) as f:
                    info = {}
                    for line in f:
                        if line.startswith(("drm-", "panthor-")):
                            field, _, value = line.partition(":")
                            info[field] = value.strip()
            except (OSError, UnicodeError):
                continue
            client = info.get("drm-client-id", "")
            driver = info.get("drm-driver")
            key = (driver, info.get("drm-pdev"), client)
            if not client.isdigit() or key in seen:
                continue
            seen.add(key)
            if accounting == "panthor-fdinfo" and driver == "panthor":
                # User buffers are charged to the cgroup. Only add Panthor's
                # kernel-thread allocations (tiler heaps, ring buffers).
                total += fdinfo_bytes(info.get("panthor-resident-memory", ""))
            elif accounting == "drm-fdinfo" and driver == "amdgpu":
                for region in ("vram", "gtt"):
                    # Older amdgpu exports drm-memory as the resident alias.
                    resident = info.get("drm-resident-" + region, info.get("drm-memory-" + region, ""))
                    # Shared/imported BOs can appear in multiple clients.
                    shared = info.get("drm-shared-" + region, "")
                    total += max(0, fdinfo_bytes(resident) - fdinfo_bytes(shared))
            # msm (Adreno) GEM BOs are shmem-backed and already charged to the
            # game's cgroup (like v3d); adding fdinfo would double-count them.
    return total


def detect_game_graphics(pid, proc_root="/proc", cgroup=None):
    """Best-effort detection of the active native graphics API from /proc/<pid>/maps.

    Prefers loaded Vulkan ICDs / implicit layers over libGLESv2 over libGL so
    engines that link libEGL for Wayland WSI while rendering Vulkan report vulkan.
    """
    if not pid:
        return None
    pids = {str(pid)}
    if cgroup:
        try:
            with open(os.path.join(cgroup, "cgroup.procs")) as f:
                pids.update(line.strip() for line in f if line.strip().isdigit())
        except OSError:
            pass
    found = set()
    for process in pids:
        try:
            with open(os.path.join(proc_root, process, "maps"), errors="replace") as f:
                for line in f:
                    parts_line = line.split(None, 5)
                    if len(parts_line) < 6:
                        continue
                    path = parts_line[5].strip()
                    if path.endswith(" (deleted)"):
                        path = path[:-10]
                    base = os.path.basename(path)
                    if not base or ".so" not in base:
                        continue
                    if base.startswith("libvulkan_") or base == "libVkLayer_couchmix_vram.so":
                        return "vulkan"
                    if base.startswith(("libGLESv2.so", "libGLESv3.so")):
                        found.add("gles")
                    elif base.startswith(("libGL.so", "libOpenGL.so")):
                        found.add("gl")
        except OSError:
            continue
    if "gles" in found:
        return "gles"
    if "gl" in found:
        return "gl"
    return None


def read_proc_rss_peak(pid, proc_root="/proc"):
    """Fallback RSS high-water mark in bytes for unscoped dev runs."""
    if not pid:
        return None
    try:
        with open(os.path.join(proc_root, str(pid), "status"), errors="replace") as f:
            for line in f:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def later(seconds, fn, *args):
    """fn(*args) after a while, on a thread that doesn't hold up the exit.
    threading.Timer's own is joined at exit: stopped within 3 s of a Quit,
    the supervisor waited out the quit grace, and so did every shutdown
    with a game running."""
    t = threading.Timer(seconds, fn, args=args)
    t.daemon = True
    t.start()
    return t


def sd_notify(msg):
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(msg.encode(), addr)
    except OSError:
        pass


class JsonLog:
    """JSON lines appended to path, kept bounded: once it passes max_bytes
    it becomes path.1 (replacing the last one) and a new file starts, so it
    never takes more than twice that, and the newest lines are always in
    path. Every service's log follows the same rule (couchmix-input's
    JsonLog); each has its own copy, as each is deployed on its own.

    A worker writes the log so a slow card cannot block the serve loop
    under the supervisor lock. Lines are in the file
    a moment after write_line returns; flush() waits for them, and after()
    runs something once they're there."""

    gate = None  # tests only: see main()

    def __init__(self, path, max_bytes):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.path, self.max_bytes = path, max_bytes
        self.boot_fields = {"boot_id": os.environ.get("COUCHMIX_BOOT_ID")}
        self.f = open(path, "a", buffering=1)
        self.size = os.fstat(self.f.fileno()).st_size
        self.cv = threading.Condition()
        self.queue, self.busy, self.closed = [], False, False
        self.thread = threading.Thread(target=self.writer, daemon=True, name=f"log {os.path.basename(path)}")
        self.thread.start()

    def write_line(self, line):
        """One line, newline included. json.dumps writes ASCII, so its
        length is its size."""
        with self.cv:
            if not self.closed:
                self.queue.append(line)
                self.cv.notify_all()

    def after(self, fn):
        """fn() on the writer's thread, once every line written before it is
        in the file: an answer that says so (sync_log) without the loop
        waiting. At once if the log is closed."""
        with self.cv:
            if not self.closed:
                self.queue.append(fn)
                self.cv.notify_all()
                return
        fn()

    def writer(self):
        while True:
            with self.cv:
                while not self.queue and not self.closed:
                    self.cv.wait()
                if not self.queue:
                    break
                items, self.queue, self.busy = self.queue, [], True
            for item in items:
                if callable(item):
                    try:
                        item()
                    except Exception:  # noqa: BLE001
                        traceback.print_exc()  # its own trouble, not the log's
                else:
                    self.append(item)
            with self.cv:
                self.busy = False
                self.cv.notify_all()
        try:
            self.f.close()
        except OSError:
            pass

    def append(self, line):
        while self.gate and os.path.exists(self.gate):
            time.sleep(0.02)
        try:
            if self.size and self.size + len(line) > self.max_bytes:
                self.f.close()
                try:
                    os.replace(self.path, self.path + ".1")
                except OSError:
                    pass
                self.f = open(self.path, "a", buffering=1)
                self.size = os.fstat(self.f.fileno()).st_size
            # Keep a boot boundary within the reporter's bounded log tail,
            # including after rotation. The marker never leaves the console.
            if not self.size or self.size // 262144 != (self.size + len(line)) // 262144:
                if self.boot_fields["boot_id"]:
                    marker = json.dumps({"kind": "log_boot", **self.boot_fields, "t": time.monotonic()}) + "\n"
                    self.f.write(marker)
                    self.size += len(marker)
            self.f.write(line)
            self.size += len(line)
        except (OSError, ValueError):
            pass  # a full or failing card loses the line, not the game

    def flush(self, timeout=10.0):
        """Wait until every line written so far is in the file. Never with
        the supervisor's lock held: what after() runs may take it."""
        end = time.monotonic() + timeout
        with self.cv:
            while (self.queue or self.busy) and time.monotonic() < end:
                self.cv.wait(max(0.0, end - time.monotonic()))

    def close(self, timeout=10.0):
        """What's queued goes to the file first, then the file closes."""
        with self.cv:
            self.closed = True
            self.cv.notify_all()
        if threading.current_thread() is not self.thread:
            self.thread.join(timeout)


class EventLog(JsonLog):
    def write(self, kind, /, **fields):
        # Positional-only: a client's command can carry a field named "kind".
        rec = {"t": time.monotonic(), **fields, "kind": kind}
        self.write_line(json.dumps(rec) + "\n")
        return rec


# ─── Game process ─────────────────────────────────────────────────────────

class Game:
    """One launch, from the moment it's asked for. Its process comes with
    start(): until then (a launch waiting for its pads) proc is None, and
    nothing but a kill's reason is sent its way."""

    def __init__(self, cart, log_path, game_id=None, save_path=None,
                 profile=None, man=None, tree=None, stem=None, cache_path=None,
                 shared_cache_path=None):
        self.cart = cart            # dev cart file name, or the library id
        self.game_id = game_id      # library id, or None for a dev cart
        self.profile = profile      # launcher context for parental controls and resume
        self.session = None         # only an opted-in game can have multiple save owners
        self.save_path = save_path
        self.cache_path = cache_path  # the primary profile's XDG cache root, or None with only Guests
        self.shared_cache_path = shared_cache_path  # the game's shared Mesa cache root
        self.mesa_cache_dir = None  # /var/cache/mesa host path actually mounted by the jail
        self.shader_cache_dir = None  # /var/cache/shaders host path actually mounted by the jail
        self.web_cache_dir = None   # shared web GPU shader cache root actually mounted by the jail
        self.xdg_cache_dir = None   # /var/cache/xdg host path actually mounted by the jail
        self.cache_dirs = ()        # the cache directories actually mounted by the jail
        self.preempted_prepare = None  # background prepare job cancelled when this launch started
        self.data_path = None
        self.initial_data = None
        self.data_thread = None
        self.internet = True
        self.performance_mode = False
        self.effective_performance_mode = False
        self.dev_hardware = None
        self.effective_mem_max = None
        self.adult_run = True
        self.play_once_request = self.play_once = False
        self.release_identity = None
        self.release_channel = None
        self.form_factor = None
        self.dev_credential = self.dev_watch = None
        self.dev_expired = False
        self.quit_after_discovery = False
        self.man, self.tree = man, tree  # its manifest and its tree, for the jail
        self.publication = self.directory_fd = None
        self.stem = stem
        self.started_wall = time.time()
        self.launch_id = f"{stem or 'launch'}-{time.monotonic_ns()}"
        self.mem_peak = None        # the scope's memory.peak, when there's a scope
        self.rss_peak = None        # fallback VmHWM for unscoped dev playtest summaries
        self.gpu_mem_peak = 0       # peak kernel GPU driver bytes outside the scope
        self.gpu_check_at = 0.0     # when the watchdog next reads its GPU driver memory
        self.detected_graphics = None
        self.graphics_check_at = 0.0
        self.graphics_checks = 0
        self.active_s = 0.0         # foreground running seconds (excludes load & pause)
        self.proc = None
        self.pid = None             # bwrap's
        self.waiter = None          # wait_game's, which ends it
        self.unit = None
        self.scope_result = None  # retained before stopping the scope
        self.scope_cleanup_error = None
        self.exit_rc = None
        self.reaped = False
        self.scope_retrying = False
        self.scope_retry_at = 0.0
        self.scope_retry_delay = 0.5
        self.log_path = log_path
        self.log_checked = 0.0  # when the run's .log size was last looked at
        self.started = time.monotonic()  # from start(), once there's a process
        # A launch waiting for its pads (Supervisor.start_when_ready): set by
        # pads_ready or a kill; the nodes pads_ready named; when it goes
        # ahead without them.
        self.go = threading.Event()
        self.pads = None
        self.pad_devs = {}  # node -> the device number pads_ready said it has
        self.pads_due = None
        self.mapped_at = None
        self.frame_summary = None
        self.proxy_thread = None
        self.term_at = None
        self.closed = False  # asked to close its window for a quit (close_window), not SIGTERMed
        self.paused = False
        self.paused_at = None
        self.lost_pad = None  # keep the reconnect panel through status and paused-to-paused updates
        self.sigstop_fallback = False
        self.cgroup_frozen = False
        self.rumble_muted = False
        self.dev_trace = False
        self.crash_trace = False
        self.crash_evidence = {}
        self.web_runtime = None
        self.log_lock = threading.Lock()
        self.raise_pending = False  # first frame out, held below the launcher
        self.kill_reason = None  # set when the supervisor decides to kill
        self.kill_detail = None
        self.kill_by = None  # SIGTERMed for tasks_max: SIGKILL after this
        self.cgroup = None
        self.oom_kills = 0
        self.oom_base = 0  # its cgroup's OOM kills before it started
        # Tasks refused at TasksMax (read_tasks): counted in its scope while
        # it runs, and in tasks_where (a cgroup that outlives the scope)
        # from tasks_base, for a runner that died before the scope was read.
        self.tasks_refused = 0
        self.tasks_where = None
        self.tasks_base = 0
        self.tasks_rebased = False  # tasks_where moved to its scope's parent
        self.tasks_limit = None  # retain the scope's pids.max after it disappears
        self.tasks_peak = None  # the scope's pids.peak, or the most threads seen
        # The jail: bwrap is proc; the game itself is
        # game_pid, found from bwrap's info fd, and jail_pid is the jail's
        # first process (bwrap's reaper), whose death takes all of it.
        self.jail = None
        self.pid_start_ticks = None
        self.game_pid = None
        self.game_start_ticks = None
        self.jail_start_ticks = None
        self.saves = None  # SaveWatch
        self.save_scan = threading.Event()  # pause or exit requests a final snapshot
        self.initial_cache = None
        self.save_thread = None  # watch_saves'; joined before terminated
        self.sync_thread = None  # sync_loop's, which syncs the saves; joined before terminated too
        self.sync_wanted = threading.Event()  # a save has settled, or the watcher is done
        self.watch_done = False  # watch_saves has looked for the last time
        # bwrap has exited: watch_saves looks once more, now, and nothing
        # more is done to it (kill_game, to_game) while its last save syncs.
        self.exited = threading.Event()
        # A launch under way, from bwrap's start until it has launched
        # (Supervisor.launched) or ended; on disk meanwhile, so a supervisor
        # that dies first counts it.
        self.pending = False
        self.played_before = None  # mark_played's: the profile's history before this launch, for a cancel
        self.front_since = None  # running in front since then, its playtime not yet added
        self.takeover_token = None  # pending resume_takeover handshake with couchmix-input
        self.takeover_t_press = None
        self.takeover_conn = None

    @property
    def history_profiles(self):
        return self.session.participants if self.session else self.profile

    def session_fields(self):
        fields = {**self.session.state(), "internet": self.internet} if self.session else {}
        if self.lost_pad is not None:
            fields.update(pause_reason="pad_lost", lost_pad=self.lost_pad)
        return fields

    def launch_metadata(self):
        fields = {"launch_id": self.launch_id}
        if self.release_identity:
            fields.update(game_version=self.release_identity[0], game_channel=self.release_channel)
        if self.man:
            fields["game_runtime"] = "web" if self.man.arch == "web" else "native"
        return fields

    def start(self, proc, unit, oom_base=0, tasks_where=None, tasks_base=0):
        self.proc, self.pid, self.unit = proc, proc.pid, unit
        self.started = time.monotonic()
        self.oom_base, self.tasks_where, self.tasks_base = oom_base, tasks_where, tasks_base
        self.pending = True


class Client:
    def __init__(self, sock):
        self.sock = sock
        self.out = bytearray()  # lines not yet taken by the socket
        self.inbuf = b""        # a command not yet ended by a newline
        self.makes_pads = False  # couchmix-input: a launch may wait for its pads_ready


CPU_DMA_LATENCY_US = 10  # blocks AMD C2/C3 (18/350 us) and Intel C6+ (>=100 us); keeps C1/C1E


class CpuDmaLatency:
    """Hold /dev/cpu_dma_latency open while a game is actively launching/running.

    Closing the fd (including on supervisor crash) lets the kernel immediately
    restore deep C-states. Logs once via on_error when the node can't be opened
    or written (e.g. root-only on ARM/handhelds or missing udev rule on x86_64).
    """

    def __init__(self, path="/dev/cpu_dma_latency", target_us=CPU_DMA_LATENCY_US, on_error=None):
        self.path = path
        self.target_us = target_us
        self.on_error = on_error
        self._lock = threading.Lock()
        self._fd = None
        self._error_logged = False

    @property
    def active(self):
        with self._lock:
            return self._fd is not None

    def set_active(self, active):
        err = None
        with self._lock:
            if active:
                if self._fd is not None:
                    return
                fd = None
                try:
                    fd = os.open(self.path, os.O_WRONLY | os.O_CLOEXEC)
                    os.write(fd, struct.pack("i", self.target_us))
                    self._fd = fd
                    fd = None
                    self._error_logged = False
                except OSError as exc:
                    if not self._error_logged:
                        self._error_logged = True
                        err = exc
                finally:
                    if fd is not None:
                        try:
                            os.close(fd)
                        except OSError:
                            pass
            else:
                self._close_locked()
        if err is not None and self.on_error is not None:
            try:
                self.on_error(err)
            except Exception:  # noqa: BLE001
                pass

    def release(self):
        with self._lock:
            self._close_locked()

    def _close_locked(self):
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None


class Supervisor:
    def __init__(self, args, audio_fader=None, cpu_dma_latency=None):
        self.audio_fader = audio_fader if audio_fader is not None else GameAudioFader()
        self.args = args
        args.results = args.results or os.path.join(args.home, "results")
        self.events = EventLog(os.path.join(args.results, "events.jsonl"), parse_bytes(args.log_max))
        self.cpu_dma_latency = (
            cpu_dma_latency if cpu_dma_latency is not None
            else CpuDmaLatency(on_error=self._log_cpu_dma_latency_error)
        )
        self.run_dir = os.path.join(args.results, "runs")
        self.run_log_max = parse_bytes(args.run_log_max)
        self.prune_lock = threading.Lock()
        self.thread_sampler = ThreadSampler(
            launcher_identity(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              cartjail.find_shim())
        )
        self.lock = threading.RLock()
        self.clients = []
        # Player slots: {"0": {"key": ..., "connected": bool}}, the library's
        # numbering, from couchmix-input (set_pads). They stay as they were
        # during a game, whose pads couchmix-input numbers from them; a
        # launch waits for the game's pads only when there are some here.
        self.slots = {}
        # An order set during a game, for after it (set_pads with later),
        # or None: the slots once the game ends.
        self.later_slots = None
        self.docked = False  # handheld docked to an external display, from couchmix-input (set_docked)
        self.state = "idle"
        self.game = None
        self.preparing = None
        self.mesa_fingerprint = runner_prepare.mesa_fingerprint()
        self.display_lost_since = None
        self.raise_hold = False  # the launcher asked: see hold_raise()
        # Cart or game id -> consecutive abnormal exits, never 0. On disk
        # (save_failures), and read back at start (load_failures).
        self.failures = {}
        self.launch_seq = self.last_run()
        self.proc_root = "/proc"
        self.mem_max = resolve_memory_max(args.memory_max)
        total = hardware.memtotal_bytes()
        self.allow_software_gpu = args.allow_software_gpu or hardware.software_gpu_allowed()
        self.device = device_profile.load_profile()
        self.hardware_profile = {
            "arch": self.device["arch"], "graphics": None,
            "gpu_tier": None, "cpu_tier": None,
            "bench_needed": False, "bench_throttled": False, "bench_degraded": False,
            "memory_total_mb": total >> 20 if total is not None else None,
            "memory_max_mb": self.mem_max >> 20, "preferred_graphics": "gles",
            "software_gpu": False, "details": {},
        }
        if args.hardware_profile is not None:
            # A simulated console can constrain the real game scope.
            self.hardware_profile.update(args.hardware_profile)
            if not self.hardware_profile.get("bench_needed"):
                if "gpu_tier" not in args.hardware_profile:
                    self.hardware_profile["gpu_tier"] = 1
                if "cpu_tier" not in args.hardware_profile:
                    self.hardware_profile["cpu_tier"] = 1
            if "memory_max_mb" in args.hardware_profile:
                self.mem_max = min(self.mem_max, args.hardware_profile["memory_max_mb"] << 20)
            elif "memory_total_mb" in args.hardware_profile:
                simulated_max = hardware.auto_memory_max(args.hardware_profile["memory_total_mb"] << 20)
                self.mem_max = min(self.mem_max, simulated_max)
            if total is not None and total < hardware.MEMORY_RESERVE:
                self.mem_max = 0
            self.hardware_profile["memory_max_mb"] = self.mem_max >> 20
        self.bench_running = False
        self.bench_pending = None
        self.probe_stop = threading.Event()
        self.vram_budget = resolve_vram_budget(getattr(args, "vram_budget", "auto"), self.mem_max)
        if self.thread_sampler.identity.get("gpu_render_error"):
            self.events.write("gpu_render_error", detail=self.thread_sampler.identity["gpu_render_error"])
        self.library = LibraryService(self, args.home)
        self.development = Development(self)
        self.parental = ParentalControls(self)
        # Wakes the serve loop when a client has output waiting.
        self.stopping = False
        self.wake_r, self.wake_w = os.pipe()
        os.set_blocking(self.wake_r, False)
        os.set_blocking(self.wake_w, False)
        self.updates = UpdateService(self)
        if attempt := self.updates.trial_attempt():
            self.events.boot_fields = {**self.events.boot_fields, "trial_attempt": attempt}

    def probe_hardware(self):
        cmd = [sys.executable, "-m", "runner.hardware",
               "--memory-max-mb", str(self.mem_max >> 20),
               "--home", self.args.home]
        if self.allow_software_gpu:
            cmd.append("--allow-software")
        try:
            result = subprocess.run(cmd, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                    capture_output=True, timeout=5, check=True)
            profile = json.loads(result.stdout)
            if not isinstance(profile, dict) or not isinstance(profile.get("graphics"), dict):
                raise ValueError("incomplete graphics probe")
            return profile
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            stderr = getattr(e, "stderr", None)
            detail = str(e)
            if stderr:
                detail += "\n" + stderr[-1024:].decode("utf-8", "replace").strip()
            self.events.write("hardware_probe_failed", detail=detail)
            return None

    def run_hardware_bench_process(self, *, accept_degraded=False, quick=False):
        cmd = [sys.executable, "-m", "runner.hardware", "--bench", "--home", self.args.home]
        if self.allow_software_gpu:
            cmd.append("--allow-software")
        if accept_degraded:
            cmd.append("--accept-degraded")
        if quick:
            cmd.append("--quick")
        try:
            result = hardware.run_in_process_group(
                cmd,
                cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                timeout=hardware.BENCH_OUTER_TIMEOUT_S,
            )
        except (OSError, subprocess.SubprocessError) as e:
            return {"ok": False, "error": f"Performance test failed: {e}"}
        if not result.stdout:
            detail = (result.stderr or f"exit status {result.returncode}").strip()
            return {"ok": False, "error": detail or "Performance test failed."}
        try:
            data = json.loads(result.stdout)
            return data if isinstance(data, dict) else {"ok": False, "error": "Invalid benchmark output."}
        except ValueError as e:
            return {"ok": False, "error": f"Invalid benchmark output: {e}"}

    def _apply_bench_result(self, res):
        profile = dict(self.hardware_profile)
        profile["gpu_tier"] = res["gpu_tier"]
        profile["cpu_tier"] = res["cpu_tier"]
        profile["bench_needed"] = False
        profile["bench_throttled"] = bool(res.get("throttled"))
        profile["bench_degraded"] = bool(res.get("degraded"))
        profile["bench_fallback"] = bool(res.get("fallback"))
        if res.get("fingerprint"):
            profile["bench_fingerprint"] = res["fingerprint"]
        self.hardware_profile = profile
        return profile

    def _run_hardware_bench_worker(self, *, accept_degraded=False, quick=False):
        res = self.run_hardware_bench_process(accept_degraded=accept_degraded, quick=quick)
        with self.lock:
            self.bench_running = False
            if self.stopping:
                return
            if not res.get("ok"):
                detail = str(res.get("error") or "Performance test failed.")
                self.events.write("hardware_bench_failed", detail=detail)
                self.broadcast({"event": "hardware_bench", "state": "error", "detail": detail})
                return
            if res.get("saved") or res.get("save_error"):
                self.bench_pending = None
                profile = self._apply_bench_result(res)
                if res.get("save_error"):
                    self.events.write("hardware_bench_save_failed", detail=res["save_error"],
                                      gpu_tier=profile["gpu_tier"], cpu_tier=profile["cpu_tier"])
                else:
                    self.events.write("hardware_bench_done", gpu_tier=profile["gpu_tier"],
                                      cpu_tier=profile["cpu_tier"], throttled=profile["bench_throttled"],
                                      degraded=profile["bench_degraded"])
                self.broadcast({"event": "hardware_changed", "hardware": profile})
                event = {
                    "event": "hardware_bench",
                    "state": "done",
                    "hardware": profile,
                    "gpu_tier": profile["gpu_tier"],
                    "cpu_tier": profile["cpu_tier"],
                    "throttled": bool(res.get("throttled")),
                    "throttle_reasons": list(res.get("throttle_reasons") or []),
                    "unstable_reasons": list(res.get("unstable_reasons") or []),
                }
                if res.get("save_error"):
                    event["save_error"] = res["save_error"]
                self.broadcast(event)
                return
            self.bench_pending = res
            t_reasons = list(res.get("throttle_reasons") or [])
            u_reasons = list(res.get("unstable_reasons") or [])
            if t_reasons:
                detail = f"Console was throttled during the test ({', '.join(t_reasons)}). Check power supply or cooling."
            elif u_reasons:
                detail = "Performance measurements varied too much while the console was busy."
            else:
                detail = "Performance measurements were degraded."
            self.events.write("hardware_bench_warning", gpu_tier=res.get("gpu_tier"),
                              cpu_tier=res.get("cpu_tier"), throttle_reasons=t_reasons,
                              unstable_reasons=u_reasons)
            self.broadcast({
                "event": "hardware_bench",
                "state": "warning",
                "gpu_tier": res.get("gpu_tier"),
                "cpu_tier": res.get("cpu_tier"),
                "throttled": bool(res.get("throttled")),
                "throttle_reasons": t_reasons,
                "unstable_reasons": u_reasons,
                "detail": detail,
            })

    def retry_hardware_probe(self):
        while not self.probe_stop.wait(30):
            profile = self.probe_hardware()
            if profile is not None:
                with self.lock:
                    if self.stopping:
                        return
                    self.hardware_profile = profile
                    self.events.write("hardware_probe_recovered")
                    self.broadcast({"event": "hardware_changed", "hardware": profile})
                return

    def running_game_id(self):
        return self.game.game_id if self.game else None

    # ── client I/O ──
    #
    # Nothing here ever waits on a client. Sends happen under the lock, and
    # a client that stopped reading (a stuck tool, a hung launcher) would
    # otherwise fill its socket buffer within minutes of download progress
    # and block the supervisor there until the systemd watchdog killed it,
    # game and all. So each client has an output buffer: a line goes out as
    # far as the socket takes it now, and the serve loop sends the rest when
    # the socket is writable. Progress is skipped for a client that's
    # behind, and one that's far behind is dropped (the launcher reconnects).
    # Every send is under the lock, so lines never interleave.

    def send_line(self, c, line, droppable=False):
        if c not in self.clients:
            return
        if droppable and len(c.out) > CLIENT_LAGGING:
            return
        c.out += line
        self.flush_client(c)
        if c.out:
            if len(c.out) > CLIENT_BACKLOG:
                self.events.write("client_dropped", why="not reading", backlog=len(c.out))
                self.drop_client(c)
            else:
                self.wake_serve()

    def flush_client(self, c):
        while c.out:
            try:
                n = c.sock.send(c.out)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                self.drop_client(c)
                return
            del c.out[:n]

    def broadcast(self, msg, droppable=False):
        with self.lock:
            policy = getattr(self, "parental", None)
            development = getattr(self, "development", None)
            if development and development.watches:
                event = development.event(msg)
                if event:
                    for client in list(development.watches):
                        self.reply(client, event)
            if policy and (policy.enabled or development and development.active):
                msg = policy.event(msg)
                if msg is None:
                    return
            line = (json.dumps(msg) + "\n").encode()
            for c in list(self.clients):
                if not development or c not in development.watches:
                    self.send_line(c, line, droppable)

    def reply(self, conn, msg, *, droppable=False):
        with self.lock:
            self.send_line(conn, (json.dumps(msg) + "\n").encode(), droppable=droppable)

    def drop_client(self, c):
        """Stop sending to a client. The serve loop owns the socket: shutting
        it down makes it read as closed there, and the loop unregisters and
        closes it, so no closed fd is left in the selector to be reused."""
        if c in self.clients:
            self.clients.remove(c)
            if getattr(getattr(self, "library", None), "itch", None):
                self.library.itch.cancel(c)
            if getattr(self, "development", None):
                self.development.disconnect(c)
            if getattr(self, "parental", None):
                self.parental.disconnect(c)
        c.out.clear()
        try:
            c.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def wake_serve(self):
        try:
            os.write(self.wake_w, b"x")
        except OSError:
            pass  # full: it's awake already

    def _log_cpu_dma_latency_error(self, exc):
        self.events.write(
            "cpu_dma_latency_unavailable",
            path=self.cpu_dma_latency.path,
            errno=exc.errno,
            error=str(exc),
        )

    def set_state(self, state):
        if state != "launching":
            self.raise_hold = False
        self.state = state
        qos = getattr(self, "cpu_dma_latency", None)
        if qos is not None:
            qos.set_active(state in ("launching", "running"))
        cart = self.game.cart if self.game else None
        gid = self.game.game_id if self.game else None
        self.events.write("state", state=state, cart=cart, game=gid)
        self.broadcast_state()

    def broadcast_state(self):
        game = self.game
        extra = {}
        if game and not game.session and self.state == "launching" and self.slots:
            extra["slots"] = self.slots
        self.broadcast({"event": "state", "state": self.state, "cart": game.cart if game else None,
                        "game": game.game_id if game else None,
                        **extra,
                        **(game.launch_metadata() if game else {}),
                        **(game.session_fields() if game else {})})

    # ── focus ──
    def hold_raise(self):
        """The game's window maps below the launcher's (console/setup/labwc/rc.xml),
        which may still show the starting screen. Raised with its first
        frame, the game would cover that screen before the launcher had
        cleared it: the launcher's last frame is what a later Home shows
        for a moment, and a covered window's frames stall Qt 100 ms each.
        So the launcher asks this as a launch begins, and says "cleared"
        once its window is clear; the game is raised then, or after
        --raise-hold."""
        with self.lock:
            if self.state != "launching":
                return {"ok": False, "error": f"no game launching (state {self.state})"}
            self.raise_hold = True
            return {"ok": True}

    def cleared(self):
        with self.lock:
            if self.game and self.game.raise_pending:
                self.raise_game(self.game, "cleared")
        return {"ok": True}

    def raise_game(self, game, via):
        with self.lock:
            if self.game is not game or not game.raise_pending or game.kill_reason:
                return  # nor one on its way out (a quit just after its first frame)
            game.raise_pending = False
            self.events.write("raise", cart=game.cart, game=game.game_id, via=via,
                              waited=time.monotonic() - game.mapped_at)
            # Home may have come first: the launcher is up, and stays.
            if self.state == "running":
                self.raise_window(game)

    def refocus(self):
        """A launcher that started with a game in front: labwc focused its
        new window and raised it as it mapped. The game gets both back here
        rather than from the launcher's own wlrctl, which landed up to
        240 ms later in the soak, after a Home pressed meanwhile had raised
        the menu, and put the game over it. Under the lock, so Home and this
        can't cross. Not while the raise is held (the hold raises it), nor
        once the game isn't in front."""
        with self.lock:
            game = self.game
            if not game or self.state != "running" or game.raise_pending:
                return {"ok": True, "focused": False}
            return {"ok": True, "focused": self.focus("couchmix-game")}

    def raise_window(self, game):
        """Activate the game's window, which labwc also raises. Once more
        after RAISE_RETRY_S if wlrctl fails, and logged if that fails too:
        the window maps below the launcher's, so unraised it would stay
        there."""
        if not self.focus("couchmix-game"):
            later(RAISE_RETRY_S, self.raise_again, game)

    def raise_again(self, game):
        with self.lock:
            if self.game is not game or self.state != "running":
                return
            if not self.focus("couchmix-game"):
                self.events.write("raise_failed", cart=game.cart, game=game.game_id)

    def focus(self, app_id):
        t0 = time.monotonic()
        ok = True
        if self.args.focus == "wlrctl":
            try:
                r = subprocess.run(["wlrctl", "toplevel", "focus", f"app_id:{app_id}"],
                                   capture_output=True, timeout=1.0)
                ok = r.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                ok = False
        self.events.write("focus", app_id=app_id, ok=ok, took=time.monotonic() - t0)
        return ok

    # ── launch ──
    def new_game(self, key, gid, profile, label, save_dir, cache_dir, man=None, tree=None,
                 shared_cache_dir=None):
        self.display_lost_since = None
        self.launch_seq += 1
        os.makedirs(self.run_dir, exist_ok=True)
        # Leave room for log suffixes even with a maximal owner/repo/slug.
        stem = f"{self.launch_seq:06d}-{label[:220]}"
        return Game(key, os.path.join(self.run_dir, stem + ".log"),
                    game_id=gid, save_path=save_dir,
                    cache_path=cache_dir, shared_cache_path=shared_cache_dir,
                    profile=profile, man=man, tree=tree, stem=stem)

    def precheck_limits(self, key):
        """The checks that depend on this supervisor's history."""
        if self.failures.get(key, 0) >= self.args.max_failures:
            return ("repeated_failures",
                    f"failed {self.failures[key]} times in a row; reset to try again")
        return None

    def reject(self, key, gid, reason, detail, **extra):
        ev = {"event": "rejected", "t": time.monotonic(), "cart": key, "game": gid, "reason": reason, "detail": detail}
        for k, v in extra.items():
            if v is not None:
                ev[k] = v
        self.broadcast(ev)
        return {"ok": False, "reason": reason, "detail": detail}

    def _validate_dev_hardware(self, raw):
        """Validate per-launch dev: hardware overrides without mutating self.hardware_profile."""
        if raw is None:
            return None, None
        if not isinstance(raw, dict) or not raw:
            return None, "dev_hardware must be a non-empty object."
        extra = set(raw) - {"gpu_tier", "cpu_tier", "memory_max"}
        if extra:
            return None, "dev_hardware only accepts gpu_tier, cpu_tier, and memory_max."
        out = {}
        for key in ("gpu_tier", "cpu_tier"):
            if key in raw:
                val = raw[key]
                if type(val) is not int or not cartmanifest.MIN_HARDWARE_TIER <= val <= cartmanifest.MAX_HARDWARE_TIER:
                    return None, f"{key} must be an integer from {cartmanifest.MIN_HARDWARE_TIER} to {cartmanifest.MAX_HARDWARE_TIER}."
                out[key] = val
        if "memory_max" in raw:
            val = raw["memory_max"]
            if type(val) is not int or not (1 << 20) <= val <= (1 << 40):
                return None, "memory_max must be an integer between 1 MiB and 1 TiB."
            if self.mem_max > 0 and val > self.mem_max:
                return None, f"memory_max ({val >> 20} MiB) cannot exceed this console's game memory limit ({self.mem_max >> 20} MiB)."
            out["memory_max"] = val
        return out, None

    def _promoted_slots(self, lead_key):
        """Compute promoted/compacted slots for a non-picker launch without
        mutating self.slots until all launch checks succeed."""
        items = [
            (int(s), dict(v))
            for s, v in sorted(self.slots.items(), key=lambda kv: int(kv[0]))
            if isinstance(s, str) and s.isascii() and s.isdigit()
            and isinstance(v, dict) and v.get("connected", True) and isinstance(v.get("key"), str) and v["key"]
        ]
        if not items:
            return self.slots, None, None
        clean = (lead_key if isinstance(lead_key, str) and 1 <= len(lead_key) <= 256 and "\0" not in lead_key
                 else None)
        if clean is not None:
            idx = next((i for i, (_, v) in enumerate(items) if v["key"] == clean), None)
            if idx is not None and items[idx][0] != 0:
                ordered = [items[idx], *[x for i, x in enumerate(items) if i != idx]]
                return {str(i): v for i, (_, v) in enumerate(ordered)}, "lead_pad_promoted", clean
        if items[0][0] != 0:
            return {str(i): v for i, (_, v) in enumerate(items)}, "slots_compacted", None
        return self.slots, None, None

    def launch(self, game, conn=None, *, once=None, watch=None, players=None, dev_players=None,
               spare_keys=None, dev_hardware=None, lead_key=None):
        """Hold the installation stable through startup and its files until exit."""
        with self.lock:
            if self.game:
                return {"ok": False, "error": "a game is already running"}
            if getattr(self, "bench_running", False):
                return {"ok": False, "error": "busy",
                        "detail": "Wait for the console performance check to finish."}
            try:
                game = ":".join(parts(game))
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            if dev_hardware is not None and not game.startswith("dev:"):
                return {"ok": False, "error": "bad_request",
                        "detail": "Hardware overrides are only supported for Local Dev games."}
            validated_hw, hw_err = self._validate_dev_hardware(dev_hardware)
            if hw_err is not None:
                return {"ok": False, "error": "bad_request", "detail": hw_err}
            policy = getattr(self, "parental", None)
            restricted = policy and policy.restricted
            dev = getattr(self, "development", None) if game.startswith("dev:") else None
            sponsor = dev.sponsor() if dev else None
            if watch and (not sponsor or watch.credential != sponsor):
                return DENIED
            if restricted and not once and not policy.visible(game):
                return DENIED
            if game in self.library.installing:
                return {"ok": False, "error": "downloading", "detail": "Wait for this installation to finish."}
            store = self.library.store
            profile = store.active
            problem = self.precheck_limits(game)
            if problem:
                return self.reject(game, game, *problem)
            publication = directory = None
            try:
                publication, directory = store.hold_launch(game)
                rec = store.game(game)
                if once:
                    if not restricted or once != identity(rec):
                        return DENIED
                    internet = False
                elif dev and dev.shared(game):
                    internet = dev.internet(game)
                elif restricted:
                    internet = policy.approval(rec)
                    if internet is None:
                        return DENIED
                else:
                    internet = store.internet(game)
                tree = rec["install_dir"]
                # Pin controller ownership before broadcasting launching. Inventory
                # and verify the same installed tree on the worker as usual.
                header = cartmanifest.installed_manifest(tree)
                session = None
                if dev_players is not None:
                    if not dev or not header.multi_profile or players is not None:
                        raise InvalidPlayers("--players requires a multi-profile Local Dev game.")
                    players = resolve_names(dev_players, store.profiles())
                promoted_slots, promote_event, promoted_key = (
                    self._promoted_slots(lead_key) if players is None else (self.slots, None, None)
                )
                if header.multi_profile:
                    session = Session(players, promoted_slots, store.profiles(), profile, header.players,
                                      spare_keys=spare_keys)
                elif players is not None:
                    default = assignments(players, promoted_slots, {profile}, profile, 1)
                    if default[0]["slot"] != 0 or default[0]["profile"] != profile:
                        return {"ok": False, "error": "bad_request"}
                # With no profile, only Guests are playing. The jail gives
                # them a save and a cache that end with the game.
                owner = session.primary if session else profile
                save_dir = str(store.save_dir(game, owner)) if owner else None
                cache_dir = str(store.cache_dir(game, owner)) if owner else None
                shared_cache = str(store.shared_cache_dir(game))
                for path in (save_dir, cache_dir, shared_cache):
                    if path:
                        os.makedirs(path, exist_ok=True)
                data_dir = store.data_dir(game)
                initial = store.downloads.usage(data_dir)
                label = game.replace(":", "-").replace("/", "-")
                g = self.new_game(game, game, profile, label, save_dir, cache_dir,
                                  shared_cache_dir=shared_cache, tree=tree)
                g.session = session
                g.publication, g.directory_fd = publication, directory
                publication = directory = None
            except InvalidPlayers as exc:
                return {"ok": False, "error": exc.error, "detail": str(exc)}
            except cartmanifest.Refused as exc:
                return self.reject(game, game, exc.reason, exc.detail)
            except BlockingIOError:
                return self.reject(game, game, "busy", "This game is being updated. Try again shortly.")
            except (ValueError, OSError) as exc:
                return self.reject(game, game, "not_installed", str(exc))
            finally:
                if publication is not None:
                    publication.close()
                if directory is not None:
                    os.close(directory)
            if getattr(self.library, "itch", None):
                self.library.itch.cancel(keep_download=True)
            if getattr(self, "preparing", None) is not None:
                g.preempted_prepare = self.cancel_prepare(reason="preempted")
            g.release_identity = (rec.get("tag"), rec.get("asset_id"))
            if game.startswith("github:"):
                g.release_channel = "prerelease" if rec.get("prerelease") else "stable"
            elif game.startswith("itch:"):
                itch_rel = rec.get("itch_release")
                g.release_channel = itch_rel.get("channel") if isinstance(itch_rel, dict) else None
            if promote_event is not None:
                self.slots = promoted_slots
                extra = {"key": promoted_key} if promoted_key is not None else {}
                self.events.write(promote_event, slots=self.slots, **extra)
            g.initial_data = initial
            self.game = g
            g.data_path = str(data_dir)
            g.internet = internet
            g.performance_mode = store.performance_mode(game)
            g.dev_hardware = validated_hw
            g.dev_credential = sponsor
            g.dev_watch = watch.identity if watch else None
            g.play_once_request = g.play_once = once is not None
            g.adult_run = not restricted
            wait = self.pads_wait()
            # couchmix-input makes the game's pads on this, and says so.
            g.pads_due = time.monotonic() + wait if wait else 0.0
            self.set_state("launching")
            if once:
                self.library.changed()
            threading.Thread(target=self.start_when_ready, args=(g, conn, rec["title"]), daemon=True).start()
            return None

    def pads_wait(self):
        """How long a launch may wait for its pads before bwrap starts:
        --pads-wait while couchmix-input is here to make them and there are
        pads in the slots for it to make; else nothing."""
        if not any(c.makes_pads for c in self.clients):
            return 0.0
        if not any(isinstance(v, dict) and v.get("key") and v.get("connected", True) for v in self.slots.values()):
            return 0.0
        return max(0.0, self.args.pads_wait)

    def pads_ready(self, pads):
        """couchmix-input made the launching game's pads: the game may start
        once their nodes are where its jail looks, each the device it names
        (a node named for its slot may still be the slot's last clone's,
        until udev's remove for it has run). Anything else (a launch that
        went ahead without them, no launch at all) is too late, and
        nothing."""
        g = self.game
        nodes, devs = [], {}
        for p in pads if isinstance(pads, list) else []:
            if not (isinstance(p, dict) and isinstance(p.get("node"), str) and os.path.isabs(p["node"])):
                continue
            nodes.append(p["node"])
            dev = p.get("dev")
            if isinstance(dev, list) and len(dev) == 2 and all(type(x) is int and x >= 0 for x in dev):
                devs[p["node"]] = os.makedev(*dev)
        if not g or g.proc is not None or g.go.is_set():
            return {"ok": True, "waited": False}
        g.pads, g.pad_devs = nodes, devs
        g.go.set()
        return {"ok": True, "waited": True}

    @staticmethod
    def pad_there(game, node):
        """node is in place: there, and the device pads_ready said, if it
        said one."""
        want = game.pad_devs.get(node)
        try:
            st = os.stat(node)
        except OSError:
            return False
        return want is None or st.st_rdev == want

    def start_when_ready(self, game, conn, title):
        """A launch waiting for its pads, on a thread of its own: bwrap
        starts once pads_ready has come and the nodes it named are there, or
        at game.pads_due without them, whichever is first. Not under the
        lock, which pads_ready and a cancel need. Killed meanwhile (a quit
        cancels it), the launch ends here with nothing started."""
        # A prior run may have ended before its final /data scan. Establish
        # the reserve baseline before bwrap starts, off the command loop.
        initial = game.initial_data
        problem = None
        try:
            # A full tree can take seconds to inventory on an SD card.
            # The publication lock pins this version while controls stay responsive.
            game.man = cartmanifest.load_tree(game.tree, title=title)
            if (game.man.multi_profile != bool(game.session)
                    or game.session and game.session.limit != min(game.man.players, 4)):
                raise cartmanifest.Refused("manifest_damaged", "The game changed during launch. Try again.")
            compatibility = hardware.evaluate(game.man.hardware, self.hardware_profile)
            if compatibility["status"] == "incompatible":
                raise cartmanifest.Refused(compatibility["reason"], compatibility["detail"])
            if game.preempted_prepare is not None:
                game.preempted_prepare.done.wait(timeout=8.0)
            if game.man.arch == "web" and not game.kill_reason:
                game.web_runtime = self.library.prepare_web_game(game)
            if (game.man.prepare_exec() and not game.kill_reason
                    and not (game.game_id or "").startswith("dev:")):
                def _launch_prepare_progress(state, got, total):
                    self.broadcast(
                        {"event": "prepare_shaders", "game": game.game_id, "state": state,
                         "got": got, "total": total},
                        droppable=0 < got < total,
                    )

                try:
                    res = self.prepare_shaders(
                        game.game_id,
                        trigger="launch",
                        progress=_launch_prepare_progress,
                        game=game,
                        man=game.man,
                        rec={"install_dir": game.tree, "title": title,
                             "asset_id": game.release_identity[1] if game.release_identity else None},
                        shared_cache_dir=game.shared_cache_path,
                        web_runtime_path=game.web_runtime,
                    )
                    if res.get("ran"):
                        self.broadcast({"event": "prepare_shaders", "game": game.game_id,
                                        "state": res["status"], "got": 0, "total": 0})
                except Exception as exc:  # noqa: BLE001
                    self.events.write("prepare_failed", game=game.game_id, trigger="launch",
                                      reason="internal_error", detail=repr(exc))
                    self.broadcast({"event": "prepare_shaders", "game": game.game_id,
                                    "state": "failed", "got": 0, "total": 0})
            if game.data_path and initial is None:
                initial = data_usage(game.data_path)
            if not game.kill_reason:
                game.form_factor = hardware.resolve_form_factor(self.device, drm_root=self.args.drm)
        except cartmanifest.Refused as exc:
            problem = (exc.reason, exc.detail)
        except ReleaseError as exc:
            problem = (exc.kind, exc.detail)
        except OSError as exc:
            problem = ("not_installed", str(exc))
        except Exception as exc:
            # Never strand a launch (or its install lock) on a worker failure.
            self.events.write("launch_error", game=game.game_id, trace=traceback.format_exc())
            problem = ("internal_error", str(exc))
        game.go.wait(max(0.0, game.pads_due - time.monotonic()))
        nodes = game.pads or []
        # On the console udev makes the nodes (couchmix-pad-node), a moment
        # after couchmix-input has made the clones.
        while (nodes and not game.kill_reason and time.monotonic() < game.pads_due
               and not all(self.pad_there(game, n) for n in nodes)):
            time.sleep(0.005)
        with self.lock:
            if self.game is not game:
                return  # nothing but this ends a launch that hasn't started
            if game.dev_credential and not game.kill_reason:
                # A grant may have changed while waiting for pads or a web
                # runtime. Cancel before spawning even if the system service
                # hasn't delivered the key change yet.
                self.development.expire()
            if game.kill_reason:
                self.game_ended(game, None)
                r = {"ok": True, "pid": None, "unit": None, "ended": game.kill_reason}
            elif problem:
                r = self.abandon(game, *problem)
                self.back_to_idle()
            else:
                game.initial_data = initial
                if game.pads_due:
                    self.events.write("pads", cart=game.cart, game=game.game_id, ready=game.pads is not None,
                                      nodes=nodes, missing=[n for n in nodes if not self.pad_there(game, n)],
                                      waited=time.monotonic() - game.started)
                r = self.start_game(game)
                if not r.get("ok"):
                    if conn is None and not r.get("reason"):
                        self.reject(game.cart, game.game_id, r.get("error", "internal_error"),
                                    r.get("detail") or r.get("error", "launch failed"))
                    self.back_to_idle()
            if conn is not None:
                reply_to = "parental_play_once" if getattr(game, "play_once_request", False) else "launch"
                cancelled = r.get("ok") and r.get("ended") == "cancelled"
                if not cancelled and getattr(self, "parental", None) and not self.parental.visible(game.game_id):
                    r = DENIED
                self.reply(conn, {**r, "reply_to": reply_to})

    def start_game(self, g):
        """spawn_game, whose own failures are refusals. Anything else it
        raises before wait_game follows the game ends the launch here as an
        internal_error (command_crashed in the log), and kills bwrap if it
        had started. The Game has been in self.game since the launch: left
        there with nothing to end it, it would refuse every launch after
        it, and a launch that waited for its pads would be launching for
        ever."""
        try:
            return self.spawn_game(g)
        except Exception as e:  # noqa: BLE001
            if g.waiter is not None:
                raise  # wait_game ends it, as it ends any game
            self.events.write("command_crashed", cmd="launch", cart=g.cart, game=g.game_id, error=repr(e),
                              trace=traceback.format_exc())
            if g.proc is not None:
                try:
                    os.killpg(g.pid, signal.SIGKILL)
                except OSError:
                    pass
                try:
                    g.proc.wait(5)
                except subprocess.TimeoutExpired:
                    pass
            if g.jail is not None:
                g.jail.release()
            self.release_install(g)
            if self.game is g:
                self.game = None
            qos = getattr(self, "cpu_dma_latency", None)
            if qos is not None:
                qos.release()
            self.write_pidfile()
            return {"ok": False, "error": "internal_error", "detail": repr(e)}

    def spawn_game(self, g):
        """bwrap, the game in its jail, and the threads that follow it.
        Under the lock. -> launch's reply. A jail that can't be built or a
        bwrap that won't start is a refusal, and the launch is gone again
        (abandon)."""
        key, gid, profile, save_dir, man = g.cart, g.game_id, g.profile, g.save_path, g.man
        if g.data_path:
            if g.initial_data is None:
                g.initial_data = data_usage(g.data_path)  # fresh installation with no /data yet
            self.library.publish_data(g.data_path, g.initial_data)
            detail = data_over(g.data_path, g.initial_data, g.initial_data)
            if detail:
                return self.abandon(g, "data_too_large", detail)
        if g.session:
            store = self.library.store
            shared = store.shared_save_dir(gid)
            saves = {pid: store.save_dir(gid, pid) for pid in g.session.profiles}
            for path in [shared, *saves.values()]:
                path.mkdir(parents=True, exist_ok=True)
            g.save_path = save_dir = str(saves[g.session.primary]) if g.session.primary else None
            g.saves = MultiSaveWatch(saves, shared, sync_root=store.root)
        elif save_dir:
            g.saves = SaveWatch(save_dir, sync_root=self.library.store.root)
        env = dict(os.environ)
        if g.session and not env.get("XDG_RUNTIME_DIR"):
            env["XDG_RUNTIME_DIR"] = self.args.runtime_dir
        # Explicit, so SDL2 goes to Wayland without trying X11 first: the
        # jail has no X server to reach.
        if self.args.video_driver:
            env["SDL_VIDEODRIVER"] = self.args.video_driver
        extra_env = {}
        for kv in self.args.game_env:
            k, _, v = kv.partition("=")
            extra_env[k] = v
        trace_requested = extra_env.pop("COUCHMIX_DEV_TRACE", None) == "1"
        store_requested = extra_env.pop("COUCHMIX_CRASH_TRACE", None) == "1"
        frame_trace_requested = extra_env.pop("COUCHMIX_FRAME_TRACE", None) == "1"
        g.dev_trace = ((gid or "").startswith("dev:") and not man.static_elf and man.arch != "web"
                       and (trace_requested or getattr(self.args, "dev_backtraces", False)))
        g.crash_trace = ((gid or "").startswith(("github:", "itch:")) and not man.static_elf and man.arch != "web"
                         and (store_requested or getattr(self.args, "crash_traces", False)))
        if g.dev_trace:
            extra_env["COUCHMIX_DEV_TRACE"] = "1"
        elif g.crash_trace:
            extra_env["COUCHMIX_CRASH_TRACE"] = "1"
        dev_hw = getattr(g, "dev_hardware", None) or {}
        # Only per-launch dev_hardware["memory_max"] changes actual cgroup enforcement;
        # operator --game-env COUCHMIX_MEMORY_MAX remains advertise-only.
        scope_mem_max = dev_hw["memory_max"] if "memory_max" in dev_hw else self.mem_max
        g.effective_mem_max = scope_mem_max
        advertised_mem_max = scope_mem_max
        if "memory_max" not in dev_hw and "COUCHMIX_MEMORY_MAX" in extra_env:
            try:
                parsed_mem = int(extra_env["COUCHMIX_MEMORY_MAX"])
                if parsed_mem >= 0:
                    advertised_mem_max = parsed_mem
            except ValueError:
                pass

        vram_budget = getattr(self, "vram_budget", 0)
        if "COUCHMIX_VRAM_BUDGET" in extra_env:
            try:
                parsed_vram = int(extra_env["COUCHMIX_VRAM_BUDGET"])
                effective_vram_budget = parsed_vram if parsed_vram > 0 else 0
            except ValueError:
                effective_vram_budget = vram_budget
            if "memory_max" in dev_hw and scope_mem_max > 0 and effective_vram_budget > scope_mem_max:
                effective_vram_budget = scope_mem_max // 2
        elif "memory_max" in dev_hw:
            vram_spec = getattr(self.args, "vram_budget", "auto")
            effective_vram_budget = resolve_vram_budget(vram_spec, scope_mem_max)
            if scope_mem_max > 0 and effective_vram_budget > scope_mem_max:
                effective_vram_budget = scope_mem_max // 2
            if effective_vram_budget <= 0:
                env.pop("COUCHMIX_VRAM_BUDGET", None)
        else:
            effective_vram_budget = vram_budget
            if vram_budget <= 0:
                env.pop("COUCHMIX_VRAM_BUDGET", None)
        if effective_vram_budget > 0:
            extra_env["COUCHMIX_VRAM_BUDGET"] = str(effective_vram_budget)
        else:
            extra_env.pop("COUCHMIX_VRAM_BUDGET", None)
            env.pop("COUCHMIX_VRAM_BUDGET", None)

        effective_profile = dict(self.hardware_profile or {})
        for env_key, prof_key in (("COUCHMIX_GPU_TIER", "gpu_tier"), ("COUCHMIX_CPU_TIER", "cpu_tier")):
            if env_key in extra_env:
                try:
                    parsed_tier = int(extra_env[env_key])
                    if parsed_tier >= 1:
                        effective_profile[prof_key] = parsed_tier
                except ValueError:
                    pass
        for key in ("gpu_tier", "cpu_tier"):
            if key in dev_hw:
                effective_profile[key] = dev_hw[key]
        if extra_env.get("COUCHMIX_PREFERRED_GRAPHICS") in ("gles", "vulkan"):
            effective_profile["preferred_graphics"] = extra_env["COUCHMIX_PREFERRED_GRAPHICS"]
        if getattr(man, "arch", None) == "web":
            g.detected_graphics = "web"
            g.graphics_checks = 3

        form_factor = (g.form_factor if getattr(g, "form_factor", None) is not None
                       else hardware.resolve_form_factor(self.device, drm_root=self.args.drm, environ=env))
        if "COUCHMIX_HARDWARE_MODE" in extra_env:
            hardware_mode = "performance" if extra_env["COUCHMIX_HARDWARE_MODE"] == "performance" else "default"
        else:
            hardware_mode = "performance" if getattr(g, "performance_mode", False) else "default"
        g.effective_performance_mode = hardware_mode == "performance"
        hardware_snapshot = hardware.game_snapshot(
            effective_profile,
            memory_max_bytes=advertised_mem_max,
            vram_budget_bytes=effective_vram_budget,
            form_factor=form_factor,
            mode=hardware_mode,
        )
        extra_env["COUCHMIX_GPU_TIER"] = str(hardware_snapshot["gpu_tier"])
        extra_env["COUCHMIX_CPU_TIER"] = str(hardware_snapshot["cpu_tier"])
        extra_env["COUCHMIX_HARDWARE_MODE"] = hardware_snapshot["mode"]
        extra_env["COUCHMIX_PREFERRED_GRAPHICS"] = hardware_snapshot["graphics"]["preferred"]
        extra_env["COUCHMIX_MEMORY_MAX"] = str(advertised_mem_max)
        shared_cache = (g.shared_cache_path
                        or (str(self.library.store.shared_cache_dir(gid)) if gid and g.cache_path else None))
        jail_kwargs = {
            "gpu_prefixes": self.device["gpu"]["env_prefixes"],
            "allow_software_gpu": self.allow_software_gpu,
            "fullscreen": self.args.fullscreen,
            "environ": env,
            "extra_env": extra_env,
            "bwrap": self.args.bwrap,
            "die_with_parent": False,
            "cache_dir": g.cache_path,
            "shared_cache_dir": shared_cache,
            "data_dir": g.data_path,
            "network": g.internet,
            "web_runtime": g.web_runtime,
            "hardware_snapshot": hardware_snapshot,
            "cap_height": hardware.PERFORMANCE_CAP_HEIGHT if hardware_mode == "performance" else None,
        }
        if g.stem and ((gid or "").startswith("dev:") or frame_trace_requested
                       or getattr(self.args, "frame_trace", False)):
            jail_kwargs["frame_trace_path"] = os.path.join(self.run_dir, f"{g.stem}.frames")
        if g.session:
            jail_kwargs.update(shared_save_dir=str(shared), player_saves={k: str(v) for k, v in saves.items()},
                               session=g.session.snapshot())
        j = None
        try:
            j = cartjail.Jail(g.tree, save_dir, man, **jail_kwargs)
            jail_cmd, fds = j.build()
            # Only count the mounted trees. An old profile-local mesa/ may
            # still be waiting for background cleanup alongside xdg/.
            g.mesa_cache_dir = j.mesa_cache_dir
            g.shader_cache_dir = getattr(j, "shader_cache_dir", None)
            g.web_cache_dir = j.web_cache_dir
            g.xdg_cache_dir = j.xdg_cache_dir
            g.cache_dirs = j.cache_dirs
            if g.cache_dirs:
                g.initial_cache = cache_usage(g.cache_dirs)
        except (OSError, RuntimeError, ValueError, cartmanifest.Refused) as e:
            if j is not None:
                j.release()
            reason = e.reason if isinstance(e, cartmanifest.Refused) else "jail_failed"
            detail = e.detail if isinstance(e, cartmanifest.Refused) else f"the jail couldn't be set up: {e}"
            return self.abandon(g, reason, detail)
        g.jail = j  # from here, for start_game to release if it must
        cmd = jail_cmd
        unit = None
        if self.args.scope:
            unit = f"couchmix-game-{os.getpid()}-{self.launch_seq}"
            cmd = ["systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}",
                   "-p", f"MemoryMax={scope_mem_max}",
                   "-p", "MemorySwapMax=0",
                   "-p", f"TasksMax={self.args.tasks_max or '15%'}",
                   "-p", "CPUWeight=50",
                   # A stale scope's stop (reap_stale): SIGTERM, then
                   # SIGKILL this long after, not systemd's 90 s.
                   "-p", f"TimeoutStopSec={max(1, round(self.args.quit_grace))}s",
                   "--", *jail_cmd]
        # Without a scope the game shares our cgroup, whose OOM count
        # has every earlier game's kills in it: count from here.
        ours = self.cgroup_of(os.getpid())
        oom_base = 0 if unit else oom_kills_in(ours)
        tasks_where = self.tasks_fallback(unit, ours)
        tasks_base = tasks_refused_in(tasks_where) if tasks_where else 0
        # Appending, so cut_run_log can truncate it under the game.
        self.audio_fader.reset_open()
        logf = open(g.log_path, "a")
        if gid and gid.startswith("dev:"):
            self.development.last_log = g.log_path
        try:
            proc = subprocess.Popen(cmd, env=env, pass_fds=fds, stdin=subprocess.DEVNULL,
                                    stdout=logf, stderr=subprocess.STDOUT, start_new_session=True)
        except BaseException as e:
            logf.close()
            j.close()
            j.release()
            g.jail = None
            if isinstance(e, OSError):
                return self.abandon(g, "jail_failed", f"bwrap didn't start: {e}")
            raise
        j.close()
        logf.close()
        oom_adj = getattr(self.args, "oom_score_adj", 0)
        if oom_adj != 0:
            set_oom_score_adj(proc.pid, oom_adj, getattr(self, "proc_root", "/proc"))
        g.start(proc, unit, oom_base=oom_base, tasks_where=tasks_where, tasks_base=tasks_base)
        self.thread_sampler.watch(g)
        self.write_pidfile()
        self.save_failures(key)  # the launch is pending
        self.events.write(
            "launch",
            started=g.started,
            cart=key,
            game=gid,
            pid=proc.pid,
            unit=unit,
            cmd=cmd,
            video_driver=env.get("SDL_VIDEODRIVER"),
            log=g.log_path,
            save=save_dir,
            cache=g.cache_path,
            shared_cache=shared_cache,
            profile=profile,
            launch_id=g.launch_id,
            **self.thread_sampler.identity,
        )
        if j.proxy:
            pipe = j.proxy.take_notification()
            g.proxy_thread = threading.Thread(target=self.read_proxy_notify, args=(g, pipe), daemon=True)
            g.proxy_thread.start()
        else:
            self.window_mapped(g)  # Headless runs have no compositor.
        if g.data_path:
            g.data_thread = threading.Thread(target=self.watch_data, args=(g,), daemon=True)
            g.data_thread.start()
        g.waiter = threading.Thread(target=self.wait_game, args=(g,), daemon=True)
        g.waiter.start()
        threading.Thread(target=self.connect_and_find_game, args=(g,), daemon=True).start()
        if g.saves is not None or g.cache_dirs:
            g.save_thread = threading.Thread(target=self.watch_saves, args=(g,), daemon=True)
            g.save_thread.start()
        if g.saves is not None:
            g.sync_thread = threading.Thread(target=self.sync_loop, args=(g,), daemon=True)
            g.sync_thread.start()
        # Off the loop: deleting files on the card can take a while.
        threading.Thread(target=self.prune_runs, args=(g.stem,), daemon=True).start()
        return {
            "ok": True,
            "pid": proc.pid,
            "unit": unit,
            "launch_id": g.launch_id,
            **self.thread_sampler.identity,
        }

    def abandon(self, game, reason, detail):
        """A launch whose game never started: as if it hadn't been asked
        for, but for the refusal, which every client hears. The caller puts
        the state back, if it had gone to launching."""
        if self.game is game:
            self.game = None
        self.release_install(game)
        return self.reject(game.cart, game.game_id, reason, detail, **game.launch_metadata())

    @staticmethod
    def release_install(game):
        if getattr(game, "publication", None) is not None:
            game.publication.close()
            game.publication = None
        if getattr(game, "directory_fd", None) is not None:
            os.close(game.directory_fd)
            game.directory_fd = None

    def connect_and_find_game(self, game):
        """Configure the held namespace off the command loop, then watch its transport."""
        try:
            game.jail.start_network()
        except Exception as exc:
            with self.lock:
                if self.game is game and not game.kill_reason and game.proc.poll() is None:
                    self.kill_game("jail_failed", f"couldn't set up the game's internet access: {exc}")
            return
        try:
            self.find_game(game)
        finally:
            game.jail.wait_network()

    def find_game(self, game):
        """The game's pid outside the jail, from bwrap's info fd: the pid
        signals go to. Then the pidfile says it too."""
        pid = game.jail.game_pid(timeout=10.0)
        oom_adj = getattr(getattr(self, "args", None), "oom_score_adj", 0)
        proc_root = getattr(self, "proc_root", "/proc")
        if oom_adj != 0:
            child_pid = getattr(game.jail, "child_pid", None)
            if child_pid:
                set_oom_score_adj(child_pid, oom_adj, proc_root)
            if pid and pid != child_pid:
                set_oom_score_adj(pid, oom_adj, proc_root)
        identity = process_stat(pid, proc_root)
        verified = identity and identity["parent"] == game.jail.child_pid
        jail_child_pid = getattr(game.jail, "child_pid", None)
        jail_identity = process_stat(jail_child_pid, proc_root) if jail_child_pid else None
        with self.lock:
            game.game_start_ticks = identity["start_ticks"] if verified else None
            if jail_identity:
                game.jail_start_ticks = jail_identity["start_ticks"]
            game.game_pid = pid
            if (game.quit_after_discovery and verified and self.game is game
                    and game.kill_reason == "quit" and not game.exited.is_set()):
                game.quit_after_discovery = False
                try:
                    self.to_game(game, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            sampler = getattr(self, "thread_sampler", None)
            source = sampler.identity.get("launcher_source_sha256") if sampler else None
            fields = {
                "cart": game.cart,
                "pid": pid,
                "game_pid": pid,
                "wrapper_pid": game.pid,
                "jail_pid": game.jail.child_pid,
                "process_start_ticks": game.game_start_ticks,
                "unit": game.unit,
                "launch_id": game.launch_id,
                "launcher_source_sha256": source,
            }
            self.events.write("game_pid", **fields)
            self.broadcast({"event": "game_pid", "t": time.monotonic(), **fields})
            if self.game is game:
                self.write_pidfile()

    def watch_saves(self, game):
        """Watch save and cache growth independently of disk sync and flush
        the last changes on exit. A Guest's game may have only caches."""
        try:
            self._watch_saves(game)
        finally:
            game.watch_done = True
            game.sync_wanted.set()

    def watch_data(self, game):
        """Count downloads off the save worker, spacing out expensive tree walks."""
        delay = 1.0
        last_frozen_at = None
        while True:
            gone = game.exited.wait(delay)
            with self.lock:
                if self.game is not game:
                    return
                # A cooperative pause can leave download threads running.
                # Once the whole scope is frozen, count its last writes once.
                # A resume and another freeze between polls have a new paused_at.
                frozen_at = game.paused_at if game.cgroup_frozen else None
            if not gone and frozen_at is not None and frozen_at == last_frozen_at:
                continue
            last_frozen_at = frozen_at
            started = time.monotonic()
            usage = data_usage(game.data_path)
            # Allow roughly four times the scan duration for play, with a
            # bounded interval for quota and disk-reserve enforcement.
            delay = max(1.0, min(4.0, 4 * (time.monotonic() - started)))
            detail = data_over(game.data_path, usage, game.initial_data)
            with self.lock:
                if self.game is not game:
                    return
                self.library.publish_data(game.data_path, usage)
                self.enforce_quota(game, "data_too_large", detail, gone)
            if gone:
                return

    def enforce_quota(self, game, reason, detail, gone):
        if detail and self.game is game and not game.kill_reason:
            if not gone:
                self.kill_game(reason, detail)
            if not game.kill_reason:
                # May have exited while its files were being counted.
                game.kill_reason, game.kill_detail = reason, detail

    def _watch_saves(self, game):
        delay = 0.5
        next_cache_scan = 0
        next_sync = 0
        pending_sync = False
        while True:
            if not game.exited.is_set() and game.proc.poll() is None:
                game.save_scan.wait(delay)
            flush = game.save_scan.is_set()
            if flush:
                game.save_scan.clear()
            gone = game.exited.is_set() or game.proc.poll() is not None
            started = time.monotonic()
            saved, over = False, None
            try:
                if game.saves is not None:
                    saved, over = game.saves.poll(final=gone or flush)
            except OSError as e:
                self.events.write("save_scan_failed", cart=game.cart, game=game.game_id, error=str(e))
            with self.lock:
                if saved:
                    self.events.write("saved", cart=game.cart, game=game.game_id, bytes=game.saves.total)
                    self.broadcast({"event": "saved", "cart": game.cart, "game": game.game_id,
                                    "profiles": game.saves.changed_profiles if game.session else [game.profile],
                                    "shared": game.saves.changed_shared if game.session else False})
                self.enforce_quota(game, "disk_full", over, gone)
            now = time.monotonic()
            pending_sync |= saved
            if flush or gone or (pending_sync and now >= next_sync):
                game.sync_wanted.set()
                pending_sync = False
                next_sync = now + 5
            if game.initial_cache and not over and (gone or now >= next_cache_scan):
                try:
                    cache_root = game.cache_dirs[0]
                    if below_reserve(cache_root):
                        usage = cache_usage(game.cache_dirs, game.initial_cache.entries)
                        detail = growth_over_reserve(cache_root, usage, game.initial_cache, "shader cache")
                        if detail:
                            with self.lock:
                                self.enforce_quota(game, "disk_full", detail, gone)
                except OSError as e:
                    self.events.write("cache_scan_failed", cart=game.cart, game=game.game_id, error=str(e))
                next_cache_scan = time.monotonic() + PRESSURE_SCAN_INTERVAL
            if gone:
                if game.cache_dirs:
                    self.evict_oversized_cache(game)
                return
            delay = max(0.5, min(4.0, 4 * (now - started)))

    def evict_oversized_cache(self, game):
        evictions = []
        for path in game.cache_dirs:
            if path == game.xdg_cache_dir:
                label = "XDG cache"
            elif path == game.web_cache_dir:
                label = "web shader cache"
            elif path == game.shader_cache_dir:
                label = "engine shader cache"
            else:
                label = "shader cache"
            try:
                excess = cache_over(path, cartjail.CACHE_DIR_CAP, label=label)
            except OSError as e:
                self.events.write("cache_scan_failed", cart=game.cart, game=game.game_id, error=str(e))
                continue
            if excess:
                evictions.append((path, excess))
        if not evictions:
            return
        # A long final scan can outlive wait_game's sync deadline.
        # Never evict a cache that the next launch is already using.
        shared_evicted = False
        with self.lock:
            if self.game is not game:
                return
            for path, excess in evictions:
                try:
                    self.library.clear_cache(path)
                    self.events.write("cache_cleared", cart=game.cart, game=game.game_id, detail=excess)
                    if path != game.xdg_cache_dir:
                        shared_evicted = True
                except OSError as e:
                    self.events.write("cache_clear_failed", cart=game.cart, game=game.game_id, error=str(e))
        if shared_evicted and game.shared_cache_path:
            try:
                stamp = runner_prepare.stamp_path(game.shared_cache_path)
                if os.path.lexists(stamp) and not os.path.islink(stamp):
                    os.unlink(stamp)
            except OSError:
                pass

    def sync_loop(self, game):
        """The saves watch_saves says have settled, synced one sync after
        another (sync_saves), until the watcher is done and its last is.
        Saves that settle while a sync waits for the card go in the next."""
        while True:
            game.sync_wanted.wait()
            game.sync_wanted.clear()
            done = game.watch_done
            self.sync_saves(game)
            if done:
                return

    def sync_saves(self, game):
        """The save that just settled, on the card for good: what changed
        since the last sync, fsynced file by file, then their directories
        (SaveWatch.sync). Games don't: SDL leaves it to the game, and
        Defold's sys.save renames a file it never synced. Not under the
        lock: on the Pi's card an fsync can wait seconds behind someone
        else's writes."""
        if game.saves is None:
            return
        t0 = time.monotonic()

        def progress(record):
            self.events.write("save_sync_phase", cart=game.cart, game=game.game_id,
                              pid=game.game_pid, unit=game.unit, run=game.stem, **record)

        try:
            files, dirs = game.saves.sync(observer=progress)
        except OSError as e:
            self.events.write("save_sync_failed", cart=game.cart, game=game.game_id, error=str(e),
                              errno=e.errno, progress=game.saves.sync_progress())
            return
        if files or dirs:
            self.events.write("save_synced", cart=game.cart, game=game.game_id, files=files, dirs=dirs,
                              s=round(time.monotonic() - t0, 4), progress=game.saves.sync_progress())

    # ── signals to the game in its jail ──
    def to_game(self, game, sig):
        """Send SIGTERM to the game, SIGKILL to the jail's reaper, and
        no-scope pause/resume signals to the process group."""
        if game.proc is None or game.exited.is_set():
            return
        if sig in (signal.SIGSTOP, signal.SIGCONT):
            try:
                os.killpg(game.pid, sig)
            except OSError:
                pass
            return
        if sig == signal.SIGTERM:
            # Not jail.game_pid() here: find_game is reading bwrap's info
            # fd, and two readers of it crash each other.
            if game.game_pid:
                os.kill(game.game_pid, sig)
                return
            if game.dev_expired and game.mapped_at is not None and game.kill_reason == "quit":
                # The first frame can arrive before bwrap's PID. Let this
                # playtest save when find_game identifies it. The usual
                # quit deadline still bounds a missing PID or stuck game.
                game.quit_after_discovery = True
                return
            sig = signal.SIGKILL  # moments old: take the jail down
        if not game.jail.child_pid:
            # bwrap hasn't said its jail's pid yet: its process group,
            # which the jail is in, or the jail would outlive bwrap.
            try:
                os.killpg(game.pid, sig)
            except ProcessLookupError:
                pass
            return
        for pid in (game.jail.child_pid, game.pid):
            if pid:
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    pass

    # ── run logs ──
    def last_run(self):
        """The highest run number in runs/: numbering carries on from it,
        so the first launch after a restart or a reboot doesn't overwrite
        runs/001-*, the log most likely to say why the last session
        ended."""
        try:
            names = os.listdir(self.run_dir)
        except OSError:
            return 0
        return max((int(m.group(1)) for m in map(RUN_FILE.match, names) if m), default=0)

    def prune_runs(self, current):
        """Delete the oldest runs, by number, beyond --runs-keep or
        --runs-max-bytes. Never the current run's files, whatever their
        size."""
        with self.prune_lock:
            runs = {}  # number -> [(path, size)]
            try:
                names = os.listdir(self.run_dir)
            except OSError:
                return
            for name in names:
                m = RUN_FILE.match(name)
                if not m or name.startswith(current + "."):
                    continue
                path = os.path.join(self.run_dir, name)
                try:
                    runs.setdefault(int(m.group(1)), []).append((path, os.path.getsize(path)))
                except OSError:
                    pass
            kept, total, gone = 1, 0, []  # the current run counts as one kept
            for n in sorted(runs, reverse=True):
                size = sum(sz for _, sz in runs[n])
                if kept < self.args.runs_keep and total + size <= parse_bytes(self.args.runs_max_bytes):
                    kept, total = kept + 1, total + size
                    continue
                for path, _ in runs[n]:
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                gone.append(n)
            if gone:
                self.events.write("runs_pruned", runs=len(gone), oldest=min(gone), newest=max(gone),
                                  kept=kept, kept_bytes=total)

    def _cut_run_log_locked(self, game):
        exited = getattr(game, "exited", None)
        if exited is not None and exited.is_set():
            return
        max_bytes = getattr(self, "run_log_max", None)
        log_path = getattr(game, "log_path", None)
        if max_bytes is None or not log_path:
            return
        try:
            size = os.path.getsize(log_path)
            if size <= max_bytes:
                return
            head = min(size, RUN_LOG_HEAD)
            with open(log_path, "ab") as f:
                f.truncate(head)
                f.write(f"\ncouchmix-supervisor: log cut back to its first {head} bytes "
                        f"at {max_bytes} bytes\n".encode())
            self.events.write("run_log_cut", cart=getattr(game, "cart", None),
                              game=getattr(game, "game_id", None), log=log_path)
        except OSError:
            pass

    def cut_run_log(self, game):
        """A cart that logs every frame would fill the card. Past
        --run-log-max the run's log is cut back to its first RUN_LOG_HEAD
        bytes, which hold the load (the loader's and bwrap's lines
        classify_exit reads), and a note; the game's later lines go after
        it, since its stdout appends. Its last lines, which
        classify_exit reads, are the newest ones either way. Cut where it
        is, not emptied and written again: a line the game appended in
        between went to the empty file's start, before the head (a chatty
        cart's log began "chatty 111" in the library tests)."""
        with (getattr(game, "log_lock", None) or contextlib.nullcontext()):
            self._cut_run_log_locked(game)

    def check_log(self, game, now):
        if not getattr(game, "log_path", None):
            return
        with (getattr(game, "log_lock", None) or contextlib.nullcontext()):
            if now - getattr(game, "log_checked", 0.0) > 1.0:  # a stat a second, off the loop
                game.log_checked = now
                self._cut_run_log_locked(game)

    def read_proxy_notify(self, game, pipe):
        with pipe:
            for raw in iter(lambda: pipe.readline(8192), b""):
                if raw == b"M\n":
                    self.window_mapped(game)
                elif raw == b"A\n":
                    with self.lock:
                        if self.game is game and self.state == "running":
                            self.broadcast({"event": "game_activity"}, droppable=True)
                elif raw.startswith(b"P ") and raw.endswith(b"\n"):
                    try:
                        summary = json.loads(raw[2:].decode("utf-8"))
                    except (UnicodeDecodeError, ValueError):
                        summary = None
                    if isinstance(summary, dict):
                        game.frame_summary = summary

    def window_mapped(self, game):
        with self.lock:
            if self.game is not game or self.state != "launching" or game.kill_reason or game.exited.is_set():
                return
            game.mapped_at = time.monotonic()
            self.events.write("window_mapped", cart=game.cart, game=game.game_id,
                              launch_s=game.mapped_at - game.started)
            if game.publication is not None:
                game.publication.close()
                game.publication = None
            self.library.mark_started(game.game_id, game.history_profiles)
            if game.session:
                self.library.remember_players(game.session.players)
            game.raise_pending = self.raise_hold
            self.broadcast({"event": "loaded", "cart": game.cart, "game": game.game_id})
            self.set_state("running")
            self.front(game)
            if game.session and (game.session.pending or game.session.deferred):
                self.attach_waiting_pads(game)
                if game.session.pending and len(game.session.profiles) > 1:
                    game.session.resume_requested = True
                    self.home()
                    # Home owns focus now. Resume raises the game itself, even
                    # if the picker replaced the launcher's clear-frame reply.
                    game.raise_pending = False
                    return
            if game.raise_pending:
                later(self.args.raise_hold, self.raise_game, game, "timeout")
            else:
                self.raise_window(game)

    def quit_by(self, game):
        return (game.term_at or time.monotonic()) + self.args.quit_grace

    def quit_within(self, game):
        scope = self.scope_cleanup_within() if game.unit else 0
        return round(self.args.quit_grace + self.args.save_sync_wait + scope, 1)

    def scope_cleanup_within(self):
        """The client wait budget for scope stop and its bounded metadata calls."""
        return max(1, round(self.args.quit_grace)) + 5 * SCOPE_QUERY_SECONDS

    def pad_lost(self, key, why, t_seen=None, game_slot=None):
        """A pad playing this game dropped: pause, as a console does.

        Pausing also stops the game acting on the input the pad was holding
        when it went, which it would otherwise keep until the kernel gave up
        on the link.

        Its slot is couchmix-input's (game_slot), the game's numbering: a
        pad that came mid-game took the next free one, which self.slots,
        the library's, never had. Without one, self.slots'.
        """
        valid_slot = type(game_slot) is int and 0 <= game_slot < 64
        valid_key = isinstance(key, str) and bool(key) and "\0" not in key and len(key) <= 256
        if not valid_slot and not valid_key:
            return {"ok": False, "error": "bad_pad", "detail": "pad_lost requires a valid key or slot"}
        if key is not None and not valid_key:
            return {"ok": False, "error": "bad_pad", "detail": "invalid pad key"}
        if game_slot is not None and not valid_slot:
            return {"ok": False, "error": "bad_pad", "detail": "invalid pad slot"}
        clean_why = why if isinstance(why, str) and len(why) <= 64 else None
        clean_t = t_seen if isinstance(t_seen, (int, float)) and not isinstance(t_seen, bool) else None
        with self.lock:
            slot = game_slot if valid_slot else next(
                (int(s) for s, v in self.slots.items()
                 if isinstance(s, str) and s.isascii() and s.isdigit()
                 and isinstance(v, dict) and v.get("key") == key),
                None,
            )
            self.events.write("pad_lost", key=key, slot=slot, why=clean_why, t_seen=clean_t)
            if (slot is None or self.state != "running"
                    or self.game and self.game.session and (
                        not key or self.game.session.assigned.get(str(slot)) != key)):
                return {"ok": True, "paused": False}
            # Include the cause in the very first paused frame. Waiting for
            # the separate event would let the launcher paint Home first.
            lost = {"key": key, "slot": slot, "why": clean_why}
            if clean_t is not None:
                lost["t_seen"] = clean_t  # same clock as couchmix-input's pad lists
            r = self.home(clean_t, lost_pad=lost)
            if r.get("ok"):
                self.broadcast({"event": "pad_lost", **lost})
            return {"ok": True, "paused": r.get("ok", False)}

    @staticmethod
    def mute_rumble(mute, sys_input="/sys/class/input"):
        """Silence every pad's force feedback, or bring it back.

        A runner stopped with SIGSTOP can't stop a rumble it started. FF_GAIN
        scales every effect on the device, from every process, and any
        process allowed to open the node can set it.
        """
        try:
            from evdev import InputDevice, ecodes, list_devices
        except ImportError:
            return 0
        n = 0
        for path in list_devices():
            # Closing even an unused evdev node can wait for a kernel RCU
            # grace period. Skip HDMI, power buttons and other non-rumble nodes.
            bitmap = os.path.join(sys_input, os.path.basename(path), "device", "capabilities", "ff")
            if not may_have_input_capability(bitmap, ecodes.FF_GAIN):
                continue
            try:
                with contextlib.closing(InputDevice(path)) as dev:
                    if ecodes.FF_GAIN in dev.capabilities().get(ecodes.EV_FF, []):
                        dev.write(ecodes.EV_FF, ecodes.FF_GAIN, 0 if mute else 0xFFFF)
                        n += 1
            except OSError:
                pass
        return n

    def cgroup_of(self, pid):
        try:
            with open(f"/proc/{pid}/cgroup") as f:
                for line in f:
                    if line.startswith("0::"):
                        return "/sys/fs/cgroup" + line[3:].strip()
        except OSError:
            pass
        return None

    def game_cgroup(self, game):
        """The game's cgroup, once it's in it. systemd-run starts in our
        cgroup and moves itself into the scope before it execs bwrap,
        so a look too early finds ours: then the game's memory peak was the
        supervisor's (19-20 MB on the Pi), and its OOM count
        ours. With a scope, only the scope will do; None means look again."""
        path = self.cgroup_of(game.pid)
        if game.unit and (not path or os.path.basename(path) not in (game.unit, game.unit + ".scope")):
            return None
        return path

    def _safe_cgroup_path(self, cg, unit):
        """Canonical cgroup path when cg belongs to unit's dedicated scope and is
        neither the supervisor's own cgroup nor any ancestor of it."""
        if not cg or not unit:
            return None
        ours = self.cgroup_of(os.getpid())
        if not ours:
            return None
        cg_real = os.path.realpath(cg)
        ours_real = os.path.realpath(ours)
        base_unit = unit[:-6] if unit.endswith(".scope") else unit
        if os.path.basename(cg_real) not in (base_unit, base_unit + ".scope"):
            return None
        cg_prefix = cg_real.rstrip(os.sep) + os.sep
        if ours_real == cg_real or ours_real.startswith(cg_prefix):
            return None
        return cg_real

    def _eligible_game_cgroup(self, game):
        """True only when game has a dedicated scope cgroup distinct from and
        not an ancestor of the supervisor's."""
        return self._safe_cgroup_path(getattr(game, "cgroup", None), getattr(game, "unit", None)) is not None

    def _thaw_cgroup_path(self, cg, unit) -> bool:
        """Best-effort thaw of a dedicated scope cgroup path."""
        safe = self._safe_cgroup_path(cg, unit)
        if not safe:
            return False
        try:
            with open(os.path.join(safe, "cgroup.freeze"), "w") as f:
                f.write("0")
            return True
        except OSError:
            return False

    def _freeze_game_cgroup(self, game) -> bool:
        """Freeze the game's dedicated cgroup v2 scope, never the supervisor's own cgroup."""
        if not getattr(game, "unit", None):
            return False
        if game.cgroup is None:
            game.cgroup = self.game_cgroup(game)
        safe = self._safe_cgroup_path(game.cgroup, game.unit)
        if not safe:
            return False
        try:
            with open(os.path.join(safe, "cgroup.freeze"), "w") as f:
                f.write("1")
            return True
        except OSError:
            return False

    def _thaw_game_cgroup(self, game) -> bool:
        """Best-effort thaw of a frozen game scope; always clears game.cgroup_frozen."""
        thawed = self._thaw_cgroup_path(getattr(game, "cgroup", None), getattr(game, "unit", None))
        game.cgroup_frozen = False
        return thawed

    def read_mem_peak(self, game):
        """The game scope's memory high-water mark, to calibrate the memory
        caps. Only with a scope: without one the cgroup is the supervisor's."""
        if not (game.unit and game.cgroup):
            return
        try:
            with open(os.path.join(game.cgroup, "memory.peak")) as f:
                game.mem_peak = max(game.mem_peak or 0, int(f.read().split()[0]))
        except (OSError, ValueError, IndexError):
            pass

    def read_oom_kills(self, game):
        """OOM kills in the game's cgroup since it was launched. A scope's
        count starts at 0. Without one (--no-scope: the container
        harness) it's our cgroup, and a game that failed after an earlier
        game's OOM kill was said to have run out of memory itself."""
        if game.cgroup:
            game.oom_kills = max(game.oom_kills, oom_kills_in(game.cgroup) - game.oom_base)

    # ── TasksMax ──
    def tasks_fallback(self, unit, ours):
        """Where to count a game's refused tasks if it dies before the
        watchdog has read its scope (a runner that aborts the moment a
        thread is refused can be gone within milliseconds, scope and all):
        a cgroup that outlives the game and whose count takes in the
        scope's. With a scope, our parent until the scope is found (on the
        Pi it's the scope's too, app.slice), then the scope's parent; only
        where the count takes in the children's (pids_hierarchical).
        Without one, our own cgroup, which the game shares."""
        if not ours:
            return None
        if not unit:
            return ours
        parent = os.path.dirname(ours)
        return parent if pids_hierarchical(parent) else None

    def read_tasks(self, game, ended=False):
        """Tasks the game was refused at TasksMax since it started, and the
        most it had: its scope's pids.peak, or without a scope (or a kernel
        without pids.peak) the most threads seen. Once it has ended, its
        scope is gone and the count comes from tasks_where."""
        if game.cgroup and not ended:
            n = tasks_refused_in(game.cgroup)
            if not game.unit:
                n -= game.tasks_base  # our cgroup: count from the launch
            elif not game.tasks_rebased:
                # The scope's parent counts its refusals from here on:
                # whatever it counted before, less the scope's own so far,
                # was someone else's.
                game.tasks_rebased = True
                game.tasks_limit = read_number(os.path.join(game.cgroup, "pids.max"))
                parent = os.path.dirname(game.cgroup)
                game.tasks_where = parent if pids_hierarchical(parent) else None
                if game.tasks_where:
                    game.tasks_base = tasks_refused_in(parent) - n
            game.tasks_refused = max(game.tasks_refused, n)
            peak = read_number(os.path.join(game.cgroup, "pids.peak")) if game.unit else None
            peak = peak or thread_count(game.game_pid or game.pid)
            if peak:
                game.tasks_peak = max(game.tasks_peak or 0, peak)
        if ended and game.tasks_where:
            game.tasks_refused = max(game.tasks_refused,
                                     tasks_refused_in(game.tasks_where) - game.tasks_base)

    def tasks_reason(self, game, reason, detail):
        """A thread refused, then whatever the runner made of it (an abort,
        a hang, an exit) before the watchdog could end it: the refusal is
        why, and what came after is in the detail. Not over an OOM kill,
        the player's quit or cancel, or the runner's refusal of the cart.
        -> (reason, detail, what it would have been)."""
        if not game.tasks_refused or reason in ("tasks_max", "oom", "quit", "cancelled", "missing_library"):
            return reason, detail, None
        return ("tasks_max", f"{self.tasks_detail(game)}; then {reason}" + (f" ({detail})" if detail else ""),
                reason)

    def tasks_detail(self, game):
        limit = read_number(os.path.join(game.cgroup, "pids.max")) if game.cgroup else None
        if limit is None and game.unit:
            limit = game.tasks_limit if game.tasks_limit is not None else self.args.tasks_max
        if limit is None:
            return "a new thread was refused by the cgroup task limit"
        return f"a new thread was refused at TasksMax={limit}"

    def wait_game(self, game):
        def log_err(phase, exc):
            try:
                events = getattr(self, "events", None)
                if events is not None:
                    events.write("wait_game_error", cart=getattr(game, "cart", None),
                                 game=getattr(game, "game_id", None), phase=phase, error=str(exc)[:300])
            except Exception:
                pass

        def step(phase, fn):
            try:
                fn()
            except Exception as exc:
                log_err(phase, exc)

        rc = None
        jail_released = False
        try:
            try:
                rc = game.proc.wait()
            except Exception as exc:
                log_err("proc_wait", exc)
            game.exited.set()
            game.save_scan.set()
            qos = getattr(self, "cpu_dma_latency", None)
            if qos is not None:
                qos.release()
            # bwrap killed by itself leaves its jail running: the rest of its
            # process group, which the jail is in. Empty when the game ended.
            try:
                os.killpg(game.pid, signal.SIGKILL)
            except OSError:
                pass
            except Exception as exc:
                log_err("killpg", exc)
            if getattr(game, "jail", None) is not None:
                jail_released = True
                try:
                    game.jail.release()  # its Wayland socket goes with it
                except Exception as exc:
                    log_err("jail_release", exc)
            if getattr(game, "proxy_thread", None) is not None:
                try:
                    game.proxy_thread.join(1.0)
                except Exception as exc:
                    log_err("proxy_thread_join", exc)
            # Its playtime ends with it, not after the sync below.
            def _add_pt():
                with self.lock:
                    self.add_playtime(game, self.behind(game))
            step("add_playtime", _add_pt)
            # What it saved as it quit, synced before terminated says it's over. A card
            # that takes longer than --save-sync-wait doesn't hold the console:
            # the sync goes on, and the game is over. Meanwhile it's still
            # self.game, but gone (game.exited): the watchdog, a quit's timer
            # and kill_game leave it be, so a Close game it obeyed isn't a
            # quit_timeout.
            def _join_saves():
                t0 = time.monotonic()
                for t in (getattr(game, "save_thread", None), getattr(game, "sync_thread", None)):
                    if t is not None:
                        t.join(max(0.0, self.args.save_sync_wait - (time.monotonic() - t0)))
                pending = [t for t in (getattr(game, "save_thread", None), getattr(game, "sync_thread", None))
                           if t is not None and t.is_alive()]
                if pending:
                    self.events.write("save_sync_late", cart=game.cart, game=game.game_id,
                                      waited=round(time.monotonic() - t0, 3),
                                      progress=game.saves.sync_progress() if game.saves else None)
                if getattr(game, "data_thread", None):
                    remaining = self.args.save_sync_wait - (time.monotonic() - t0)
                    game.data_thread.join(max(0.0, min(0.5, remaining)))
            step("save_sync_join", _join_saves)
            step("read_oom_kills", lambda: self.read_oom_kills(game))
            step("read_mem_peak", lambda: self.read_mem_peak(game))
            step("read_tasks", lambda: self.read_tasks(game, ended=True))
            def _trace():
                if game.kill_reason or not cartjail.exit_reason(rc)[0]:
                    return
                if game.dev_trace:
                    game.crash_frames = symbolize_crash(game, self.args.bwrap)
                elif game.crash_trace and game.jail.shim:
                    game.crash_evidence = store_trace(game.log_path)
            step("crash_trace", _trace)
        finally:
            game.exited.set()
            game.save_scan.set()
            qos = getattr(self, "cpu_dma_latency", None)
            if qos is not None:
                qos.release()
            if getattr(game, "jail", None) is not None and not jail_released:
                jail_released = True
                try:
                    game.jail.release()
                except Exception as exc:
                    log_err("jail_release", exc)
            try:
                self.finish_game_scope(game, rc)
            except Exception as exc:
                log_err("finish_game_scope", exc)
                if not getattr(game, "reaped", False):
                    try:
                        self.game_ended(game, rc)
                    except Exception as exc2:
                        log_err("game_ended_fallback", exc2)
                if self.game is game:
                    with self.lock:
                        if self.game is game:
                            try:
                                if getattr(game, "cgroup_frozen", False):
                                    self._thaw_game_cgroup(game)
                            except Exception:
                                pass
                            try:
                                if (getattr(game, "rumble_muted", False)
                                        or (getattr(game, "paused", False) and getattr(game, "sigstop_fallback", False))):
                                    self.mute_rumble(False)
                                    game.rumble_muted = False
                            except Exception:
                                pass
                            self.game = None
                            try:
                                self.write_pidfile()
                            except Exception:
                                pass
                            try:
                                self.back_to_idle()
                            except Exception:
                                self.state = "idle"

    def finish_game_scope(self, game, rc):
        with self.lock:
            exit_rc = getattr(game, "exit_rc", None)
            if exit_rc is None and rc is not None:
                game.exit_rc = rc
                exit_rc = rc
            rc = exit_rc if rc is None else rc
            if getattr(game, "reaped", False) or getattr(game, "scope_retrying", False):
                return
            if not getattr(game, "unit", None):
                self.game_ended(game, rc)
                return
            game.scope_retrying = True
        try:
            stopped = self.stop_game_scope(game)
        finally:
            with self.lock:
                game.scope_retrying = False
        if not stopped:
            with self.lock:
                delay = getattr(game, "scope_retry_delay", 0.5)
                game.scope_retry_at = time.monotonic() + delay
                game.scope_retry_delay = min(delay * 2.0, 5.0)
            return
        self.game_ended(game, rc)

    def game_scope_state(self, unit):
        reply = subprocess.run(["systemctl", "--user", "show", unit,
                                "-p", "LoadState", "-p", "ActiveState", "-p", "TasksCurrent"],
                               capture_output=True, text=True, timeout=SCOPE_QUERY_SECONDS)
        if reply.returncode != 0:
            raise RuntimeError(f"cannot read {unit}: {reply.stderr.strip()}")
        return dict(line.split("=", 1) for line in reply.stdout.splitlines() if "=" in line)

    def stop_game_scope(self, game):
        """Confirm this launch's scope stopped before reporting its end. Off the lock."""
        unit = game.unit + ".scope"
        try:
            self._thaw_game_cgroup(game)
            # Cancellation can kill systemd-run before the scope gets a process.
            # Its exit does not prove that the named scope became inactive.
            if getattr(game, "scope_result", None) is None:
                game.scope_result = self.unit_result(game.unit)
            subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True,
                           timeout=max(1, round(self.args.quit_grace)) + SCOPE_QUERY_SECONDS)
            state = self.game_scope_state(unit)
            active = state.get("ActiveState")
            # A stop timeout can leave processes in a failed scope. Keep its failure visible.
            if active == "failed" and state.get("TasksCurrent") not in ("0", "", None, "[not set]"):
                raise RuntimeError(f"{unit} failed with unconfirmed remaining tasks: {state}")
            if state.get("LoadState") == "loaded" and active in ("inactive", "failed"):
                subprocess.run(["systemctl", "--user", "reset-failed", unit],
                               capture_output=True, timeout=SCOPE_QUERY_SECONDS)
                state = self.game_scope_state(unit)
            load = state.get("LoadState")
            active = state.get("ActiveState")
            if load == "not-found" and active in ("inactive", "", None):
                pass
            elif load != "loaded" or active != "inactive":
                raise RuntimeError(f"cannot confirm {unit} stopped: {state}")
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            with self.lock:
                game.scope_cleanup_error = str(error)[:500]
                self.events.write("scope_cleanup_failed", cart=game.cart, unit=unit,
                                  detail=game.scope_cleanup_error)
                self.write_pidfile()  # never keep reaped PIDs for the next supervisor
                self.broadcast({"event": "scope_cleanup_failed", "cart": game.cart, "unit": unit,
                                "detail": game.scope_cleanup_error})
            return False
        with self.lock:
            game.scope_cleanup_error = None
        return True

    def game_ended(self, game, rc):
        """The end of a launch: its count, its record, terminated, and then
        idle. rc is bwrap's, or None for a launch
        killed while it waited for its pads, which never started."""
        with self.lock:
            if getattr(game, "reaped", False):
                return
            game.reaped = True
            self._abort_takeover(game, "the game has ended")
            if game.data_thread and game.data_thread.is_alive():
                # A late final scan mustn't supply a stale baseline to the next launch.
                self.library.forget_data_size(game.data_path)
            game.scope_cleanup_error = None
            reason, detail = game.kill_reason, game.kill_detail
            if not reason:
                reason, detail = self.classify_exit(game, rc)
            reason, detail, after = self.tasks_reason(game, reason, detail)
            normal = reason in ("exited", "quit")
            # A cart the runner refuses outright will never run here, so it
            # isn't a failure to count: it's unplayable, with the reason.
            # Nor is a jail bwrap couldn't build: that's the console's
            # trouble, and the same game plays once it's put right.
            unplayable = reason == "missing_library"
            if normal and game.mapped_at is not None:
                self.failures.pop(game.cart, None)  # a launch that worked
            elif (not normal and not unplayable
                  and reason not in ("cancelled", "jail_failed")
                  and game.proc is not None):
                self.failures[game.cart] = self.failures.get(game.cart, 0) + 1
            # A cancel is neither: the player gave up waiting, and the count
            # stays where it was. So is a launch killed before it started
            # (while it waited for its pads): the game never ran.
            game.pending = False
            self.save_failures(game.cart)
            self.add_playtime(game, self.behind(game))
            ran_s = time.monotonic() - game.started
            evidence = game.crash_evidence if reason == "crashed" else {}
            frame_summary = getattr(game, "frame_summary", None)
            if frame_summary and game.game_id and hasattr(self.library, "record_performance"):
                rel_id = ""
                if game.release_identity:
                    rel_id = str(game.release_identity[1] or game.release_identity[0] or "")
                try:
                    self.library.record_performance(
                        game.game_id, frame_summary,
                        release_id=rel_id,
                        performance_mode=bool(getattr(game, "effective_performance_mode",
                                                      getattr(game, "performance_mode", False))),
                    )
                except Exception as exc:  # noqa: BLE001
                    self.events.write("frame_summary_store_failed", cart=game.cart,
                                      game=game.game_id, error=str(exc)[:200])
            playtest_summary = None
            if (game.game_id or "").startswith("dev:"):
                prof = self.hardware_profile or {}
                base_peak = game.mem_peak if game.mem_peak is not None else getattr(game, "rss_peak", None)
                gpu_peak = getattr(game, "gpu_mem_peak", 0) or 0
                peak_bytes = (base_peak + gpu_peak) if base_peak is not None else (gpu_peak or None)
                gfx_api = getattr(game, "detected_graphics", None)
                console_gfx = prof.get("graphics") if isinstance(prof.get("graphics"), dict) else {}
                gfx_ver = console_gfx.get(gfx_api) if gfx_api in ("vulkan", "gles", "gl") else None
                playtest_summary = {
                    "ran_s": round(getattr(game, "active_s", 0.0), 2),
                    "peak_memory_bytes": peak_bytes,
                    "cgroup_peak_bytes": game.mem_peak,
                    "gpu_peak_bytes": gpu_peak if gpu_peak > 0 else None,
                    "console_memory_max_mb": (self.mem_max >> 20) if self.mem_max > 0 else None,
                    "graphics_api": gfx_api,
                    "graphics_version": gfx_ver,
                    "console_gpu_tier": prof.get("gpu_tier"),
                    "console_cpu_tier": prof.get("cpu_tier"),
                    **({"overrides": dict(game.dev_hardware)} if getattr(game, "dev_hardware", None) else {}),
                }
            rec = self.events.write("terminated", cart=game.cart, game=game.game_id, rc=rc, reason=reason,
                                    detail=detail, ran_s=ran_s, memory_peak=game.mem_peak, **game.launch_metadata(),
                                    **evidence,
                                    **({"frame_summary": frame_summary} if frame_summary else {}),
                                    **({"playtest_summary": playtest_summary} if playtest_summary else {}),
                                    tasks_peak=game.tasks_peak, tasks_refused=game.tasks_refused,
                                    **({"after": after} if after else {}),
                                    **({} if game.proc else {"started": False}),
                                    consecutive_failures=self.failures.get(game.cart, 0))
            had_directory = getattr(game, "directory_fd", None) is not None
            self.release_install(game)
            if had_directory and game.game_id.startswith("dev:") and not self.stopping:
                self.library.collect_dev_stages(game.game_id)
            if self.game is game:
                self.game = None
            if getattr(game, "cgroup_frozen", False):
                self._thaw_game_cgroup(game)
            if getattr(game, "rumble_muted", False) or (game.paused and game.sigstop_fallback):
                self.mute_rumble(False)
                game.rumble_muted = False
            self.write_pidfile()
            self.broadcast({"event": "terminated", "cart": rec["cart"], "game": game.game_id,
                            "reason": reason, "detail": detail, **game.launch_metadata(), **evidence,
                            **{k: rec[k] for k in ("t", "rc", "ran_s", "memory_peak", "tasks_peak",
                                                  "tasks_refused", "consecutive_failures")},
                            **({"run": game.stem} if (game.game_id or "").startswith("dev:") and game.stem else {}),
                            **({"playtest_summary": playtest_summary} if playtest_summary else {}),
                            **({"backtrace": game.crash_frames} if reason == "crashed"
                               and getattr(game, "crash_frames", None) else {})})
            self.back_to_idle()

    def back_to_idle(self):
        """No game, and none coming: the library's again. Under the lock."""
        self.display_lost_since = None
        if self.later_slots is not None:
            # The order set during the game, for the next one, even if
            # couchmix-input isn't there to say it again.
            self.slots, self.later_slots = self.later_slots, None
            self.events.write("later_slots_applied", slots=self.slots)
        self.focus("couchmix-launcher")
        self.set_state("idle")
        if getattr(self, "parental", None) and self.parental.enabled:
            self.library.changed()

    # ── playtime ──
    def front(self, game):
        """The state is running for game from now: its playtime counts.
        Library games only."""
        if game.game_id and game.front_since is None:
            game.front_since = time.monotonic()

    def behind(self, game):
        """It isn't running in front any more: the seconds since front()
        that aren't in its record yet. The caller adds them (add_playtime)
        when it suits, after Home's menu is up."""
        if game.front_since is None:
            return 0.0
        played, game.front_since = time.monotonic() - game.front_since, None
        if played > 0:
            game.active_s = getattr(game, "active_s", 0.0) + played
        return played

    def add_playtime(self, game, seconds):
        if game.game_id and seconds > 0:
            self.library.add_playtime(game.game_id, seconds, game.history_profiles)

    def playtime_tick(self, game, now):
        """While it runs, from the watchdog: the time so far into its record
        whenever its total passes a whole --playtime-step, so a supervisor
        that dies takes less than that with it, and the record's whole
        minutes stay right."""
        if now - game.front_since >= self.args.playtime_step:
            delta = now - game.front_since
            game.active_s = getattr(game, "active_s", 0.0) + delta
            self.add_playtime(game, delta)
            game.front_since = now

    # ── the failure count ──
    def launched(self, game, now):
        """It has run --launched-after seconds past its first frame: the
        launch worked, and the count starts again. A later crash counts
        from 0."""
        game.pending = False
        before = self.failures.pop(game.cart, 0)
        self.events.write("launched", cart=game.cart, game=game.game_id, ran_s=now - game.started,
                          failures_before=before)
        self.save_failures(game.cart)

    def save_failures(self, key):
        if key:
            g = self.game
            self.library.set_failures(key, self.failures.get(key, 0), bool(g and g.cart == key and g.pending))

    def load_failures(self):
        self.failures.update(self.library.restore_failures())

    def classify_exit(self, game, rc):
        """Why the game ended, from its exit, its cgroup and its log: the
        loader's line for a library the cart needs and the console
        lacks, bwrap's for a jail that couldn't be built, or the signal or
        exit code (bwrap exits 128 + n for a game killed by signal n)."""
        log = ""
        try:
            with open(game.log_path, errors="replace") as logf:
                log = logf.read()[-20000:]
        except OSError:
            pass
        result = getattr(game, "scope_result", None)
        if game.unit and result is None:
            try:
                result = self.unit_result(game.unit)
            except (OSError, subprocess.SubprocessError):
                result = None
        if game.oom_kills or result == "oom-kill":
            if game.unit:
                limit = getattr(game, "effective_mem_max", None)
                if limit is None:
                    limit = self.mem_max
                return "oom", f"killed at MemoryMax={limit >> 20} MiB"
            return "oom", "killed by the kernel OOM killer"
        if game.mapped_at is None:
            m = MISSING_LIBRARY.search(log)
            if m:
                return "missing_library", f"the console doesn't have {m.group(1).strip()}, which the game needs"
            m = JAIL_FAILED.search(log)
            if m:
                return "jail_failed", f"the jail couldn't be set up: {m.group(1).strip()}"
        if rc is None:
            return "crashed", "unknown exit status"
        sig, code = cartjail.exit_reason(rc)
        if code == 0:
            return "exited", None
        if sig:
            try:
                return "crashed", f"signal {signal.Signals(sig).name}"
            except ValueError:
                return "crashed", f"signal {sig}"
        return "crashed", f"exit code {code}"

    def unit_result(self, unit):
        r = subprocess.run(["systemctl", "--user", "show", "-p", "Result", "--value",
                            unit + ".scope"], capture_output=True, text=True, timeout=SCOPE_QUERY_SECONDS)
        return r.stdout.strip()

    def prepare_shaders(self, gid, *, trigger, progress=None, game=None, man=None, rec=None,
                        shared_cache_dir=None, web_runtime_path=None, show_stats=False, force=False,
                        cancelled=None):
        return shader_prep.run_prepare(
            self, gid, trigger=trigger, progress=progress, game=game, man=man, rec=rec,
            shared_cache_dir=shared_cache_dir, web_runtime_path=web_runtime_path,
            show_stats=show_stats, force=force, cancelled=cancelled, oom_kills_fn=oom_kills_in,
        )

    def cancel_prepare(self, *, reason, gid=None, game=None):
        return shader_prep.cancel_prepare(self, reason=reason, gid=gid, game=game)

    def skip_prepare(self, gid=None):
        job = self.cancel_prepare(reason="skipped", gid=gid)
        return {"ok": True, "skipped": job is not None, "id": job.gid if job else gid}

    def _prepare_worker(self, conn, gid, show_stats, force):
        try:
            result = self.prepare_shaders(gid, trigger="dev", show_stats=show_stats, force=force)
            if result.get("status") == "busy":
                reply = {"ok": False, "error": "busy", "detail": result.get("detail"), "id": gid}
            elif result.get("status") == "not_declared":
                reply = {"ok": False, "error": "not_declared",
                         "detail": "This game does not declare prepare_shaders in couchmix.json.", "id": gid}
            elif result.get("status") == "incompatible":
                reply = {"ok": False, "error": result.get("reason") or "incompatible",
                         "detail": result.get("detail"), "id": gid}
            elif result.get("status") == "unsupported_runtime":
                reply = {"ok": False, "error": "web_runtime_outdated",
                         "detail": "Update the web game runtime to run shader preparation.", "id": gid}
            elif result.get("status") == "failed" and not result.get("ran"):
                reply = {"ok": False, "error": result.get("reason") or "prepare_failed",
                         "detail": result.get("detail"), "id": gid}
            else:
                reply = {"ok": True, "id": gid, **result}
        except Exception as exc:  # noqa: BLE001
            self.events.write("command_crashed", cmd="prepare_shaders", game=gid,
                              error=repr(exc), trace=traceback.format_exc())
            reply = {"ok": False, "error": "internal_error", "detail": repr(exc), "id": gid}
        finally:
            self.library.slots.release()
        with self.lock:
            policy = getattr(self, "parental", None)
            if policy and not policy.visible(gid):
                reply = DENIED
            self.reply(conn, {"reply_to": "prepare_shaders", **reply})

    # ── control ──
    def kill_game(self, reason, detail, sig=signal.SIGKILL):
        game = self.game
        if not game or game.exited.is_set():
            # One that has exited is still self.game while wait_game syncs
            # what it saved as it quit (--save-sync-wait): how it ended is
            # settled (its exit, or the kill already under way), and there's
            # nothing left to signal. Not a quit_timeout, which would count
            # against it.
            return
        game.kill_reason, game.kill_detail = reason, detail
        if game.proc is None:
            # Still waiting for its pads or shader preparation: it never
            # starts, and the launch ends with this reason (start_when_ready).
            self.cancel_prepare(reason="cancelled", game=game)
            self.events.write(
                "kill",
                cart=game.cart,
                reason=reason,
                detail=detail,
                sig=None,
                started=False,
            )
            game.go.set()
            return
        capture = reason in ("quit_timeout", "tasks_max") or (
            reason in ("cancelled", "quit") and sig == signal.SIGKILL
        )
        if sig == signal.SIGTERM and game.term_at is None:
            if reason in ("quit", "cancelled"):
                if game.paused:
                    self.audio_fader.silence()
                else:
                    self.audio_fader.fade_out()
            game.term_at = time.monotonic()
        if game.cgroup_frozen or game.sigstop_fallback:
            self._continue_game_process(game)
        # A game closed already is closing: a second quit (the power button
        # during Close game) lets it
        # finish. Its window may be down while it saves, and wlrctl, finding
        # none, would have it SIGTERMed mid-save.
        closed = (
            sig == signal.SIGTERM
            and reason in ("quit", "cancelled")
            and (game.closed or self.close_window(game))
        )
        trigger_ns = fresh = None
        if capture and sig == signal.SIGTERM:
            # A SIGTERM-first kill (tasks_max) has no deadline: sample once
            # after the trigger, so the evidence shows the game at the refusal.
            trigger_ns = time.monotonic_ns()
            fresh = self.fresh_evidence(game)
        signal_ns = time.monotonic_ns()
        try:
            if not closed:
                self.to_game(game, sig)
        except ProcessLookupError:
            pass
        finally:
            # Diagnostic failures cannot prevent the signal request.
            extra = self.kill_evidence(game, signal_ns, trigger_ns, fresh) if capture else {}
            self.events.write(
                "kill",
                cart=game.cart,
                reason=reason,
                detail=detail,
                sig="close" if closed else sig.name,
                **extra,
            )
            self.broadcast(
                {
                    "event": "kill",
                    "t": time.monotonic(),
                    "cart": game.cart,
                    "reason": reason,
                    "detail": detail,
                    "sig": "close" if closed else sig.name,
                    **extra,
                }
            )

    def fresh_evidence(self, game):
        """One bounded sample on the kill path, never for a SIGKILL."""
        sampler = getattr(self, "thread_sampler", None)
        try:
            return sampler.capture(game) if sampler else None
        except Exception as error:
            sampler.failed(game, error)
            return None

    def kill_evidence(self, game, signal_ns, trigger_ns=None, fresh=None):
        """Read cached evidence after enforcing the deadline."""
        sampler = getattr(self, "thread_sampler", None)
        try:
            captured = sampler.snapshot(game, signal_ns, trigger_ns, fresh) if sampler else None
        except Exception as error:
            captured = {
                "version": 1,
                "launch_id": game.launch_id,
                "cart": game.cart,
                "wrapper_pid": game.pid,
                "game_pid": game.game_pid,
                "unit": game.unit,
                "signal_ns": signal_ns,
                "sample_status": "observer_failed",
                "sampler_error": str(error)[:160],
            }
        return {"diagnostics": captured}

    def close_window(self, game):
        """Ask the compositor to close a window whose game has no SIGTERM
        handler, so the game can save before exiting. The proxy gives every
        game window the same app ID. A failed close falls back to SIGTERM."""
        if self.args.focus != "wlrctl" or not game.game_pid or catches_sigterm(game.game_pid) is not False:
            return False
        t0 = time.monotonic()
        try:
            r = subprocess.run(["wlrctl", "toplevel", "close", f"app_id:{cartjail.APP_ID}"],
                               capture_output=True, timeout=1.0)
            ok = r.returncode == 0  # 1: no such window
        except (OSError, subprocess.SubprocessError):
            ok = False
        self.events.write("close", cart=game.cart, game=game.game_id, ok=ok, took=time.monotonic() - t0)
        if ok:
            game.closed = True
        return ok

    def notify_proxy(self, game, frozen):
        proxy = getattr(getattr(game, "jail", None), "proxy", None)
        if proxy and not proxy.set_frozen(frozen):
            self.events.write("proxy_control_failed", cart=game.cart, frozen=frozen)

    def _pause_game_process(self, game):
        self.notify_proxy(game, True)
        if game.unit:
            if not self._freeze_game_cgroup(game):
                # The scope can vanish as the game exits. The Home menu stays
                # accessible even when the kernel refuses a freeze.
                self.notify_proxy(game, False)
                self.events.write("pause_freeze_failed", cart=game.cart, unit=game.unit)
                return "failed"
            game.cgroup_frozen = True
            mode = "cgroup_freeze"
        else:
            self.to_game(game, signal.SIGSTOP)
            game.sigstop_fallback = True
            mode = "sigstop"
        return mode

    def _continue_game_process(self, game):
        if game.cgroup_frozen:
            if not self._thaw_game_cgroup(game):
                game.cgroup_frozen = True  # keep the menu available for retry/quit
                return False
        elif game.sigstop_fallback:
            self.to_game(game, signal.SIGCONT)
            game.sigstop_fallback = False
        self.notify_proxy(game, False)
        return True

    # ── controller joins ──
    def session_command(self, cmd, msg):
        game, key = self.game, msg.get("key")
        if (not game or not game.session or game.kill_reason or game.exited.is_set()
                or msg.get("pad_session", game.session.pad_session) != game.session.pad_session):
            return {"ok": False, "error": "game"}
        if not isinstance(key, str) or not 1 <= len(key) <= 256 or not key.isprintable():
            return {"ok": False, "error": "bad_pad"}
        session = game.session
        if cmd == "pad_accepted":
            if key in session.accepting:
                slot, node, dev = msg.get("slot"), msg.get("node"), msg.get("dev")
                if type(slot) is not int or session.assigned.get(str(slot)) != key:
                    return {"ok": False, "error": "bad_pad"}
                if node == os.path.join(cartjail.PADS_DIR, f"event{slot}"):
                    if (isinstance(dev, list) and len(dev) == 2
                            and all(type(d) is int and 0 <= d < 1 << 20 for d in dev)):
                        game.pad_devs[node] = os.makedev(*dev)
                    later(0, self.wait_for_pad, game, key, node)
                else:
                    self.pad_ready(game, key)
            return {"ok": True}

        if cmd == "pad_join_cancelled":
            if key in session.unassigned or key in session.deferred:
                session.drop(key)
                self.advance_join(game)
            return {"ok": True}
        if cmd == "pad_join_pending":
            if key in session.assigned.values() or key in session.pending:
                return {"ok": True}
            # A developer can seed numbered synthetic pads before connecting them.
            # A new physical pad must always go through the join flow.
            for player in session.players:
                if player["key"] is None and key == f'dev-pad-{player["slot"] + 1}':
                    session.deferred[key] = player
                    return self.attach_waiting_pads(game)
            if session.full or len(session.unassigned) >= 64:
                return {"ok": True}
            session.unassigned[key] = {"key": key, **{k: msg[k][:128] for k in ("name", "layout")
                                                      if isinstance(msg.get(k), str)}}
            if key not in session.dismissed:
                session.pending.append(key)
                if len(session.profiles) == 1:
                    return self.attach_waiting_pads(game)
                if self.state == "running":
                    session.resume_requested = True
                    return self.home()
            if self.state == "paused":
                self.broadcast_state()
            return {"ok": True}

        if self.state != "paused":
            return {"ok": False, "error": "bad_request"}
        if not self.parental.can_resume(game):
            return DENIED
        if self.updates.blocked():
            return {"ok": False, "error": "system_update_in_progress"}
        if cmd == "assign_player" and "profile" in msg:
            return self.join_player(game, key, msg["profile"])
        if cmd == "dismiss_pad_join" and session.pending[:1] == [key]:
            session.pending.pop(0)
            session.dismissed.add(key)
            self.advance_join(game)
            return {"ok": True}
        return {"ok": False, "error": "bad_request"}

    def attach_waiting_pads(self, game):
        """Drain in connection order only after launch and while play is allowed."""
        session = game.session
        result = {"ok": True}
        if (self.state == "launching" or self.updates.blocked() or not self.parental.can_resume(game)):
            return result
        changed = bool(session.deferred)
        for key, player in session.deferred.items():
            player["key"] = key
            self.release_pad(game, player)
        session.deferred.clear()
        if len(session.profiles) == 1:
            while session.pending:
                result = self.join_player(game, session.pending[0], None, advance=False)
                if not result["ok"]:
                    break
                changed = True
        if changed:
            self.broadcast_state()
        return result

    def join_player(self, game, key, profile, *, advance=True):
        try:
            player = game.session.join(key, profile, game.jail)
        except InvalidPlayers as exc:
            return {"ok": False, "error": exc.error, "detail": str(exc)}
        except OSError:
            return {"ok": False, "error": "session_write_failed"}
        self.release_pad(game, player)
        if profile:
            self.library.mark_started(game.game_id, profile)
            self.library.remember_players([player])
        if advance:
            self.advance_join(game)
        return {"ok": True, "slot": player["slot"]}

    def release_pad(self, game, player):
        # The snapshot is already published. Don't block the control socket
        # while waiting for the input service's reply or for udev.
        key = player["key"]
        if self.state == "paused" and any(c.makes_pads for c in self.clients):
            game.session.accepting.add(key)
            later(self.args.pads_wait, self.pad_ready, game, key)
        self.broadcast({"event": "accept_pad", "game": game.game_id, "pad_session": game.session.pad_session,
                        "key": key, "slot": player["slot"]})

    def wait_for_pad(self, game, key, node):
        until = time.monotonic() + self.args.pads_wait
        while time.monotonic() < until and not game.exited.is_set() and not self.pad_there(game, node):
            time.sleep(0.005)
        self.pad_ready(game, key)

    def pad_ready(self, game, key):
        with self.lock:
            if (self.game is game and not game.kill_reason and not game.exited.is_set()
                    and key in game.session.accepting):
                game.session.accepting.remove(key)
                self.advance_join(game)

    def advance_join(self, game):
        session = game.session
        if session.resume_requested and not session.pending:
            if session.accepting:
                return
            session.resume_requested = False
            if not self.updates.blocked() and self.resume().get("ok"):
                return
        self.broadcast_state()

    def home(self, t_press=None, *, lost_pad=None):
        with self.lock:
            game = self.game
            if game:
                self._abort_takeover(game, "resume cancelled")
            if (game and self.state == "paused" and lost_pad is None
                    and (game.lost_pad is not None or game.session and game.session.resume_requested)):
                # Home from a game overlay leaves the game frozen.
                game.lost_pad = None
                if game.session:
                    game.session.resume_requested = False
                self.broadcast_state()
                return {"ok": True}
            if not game or self.state != "running":
                return {"ok": False, "error": f"no running game (state {self.state})"}
            if game.exited.is_set():
                return {"ok": False, "error": "the game has ended"}  # terminated is on its way
            if game.kill_reason:
                return {"ok": False, "error": f"the game is closing ({game.kill_reason})"}
            t0 = time.monotonic()
            game.paused = True
            game.lost_pad = lost_pad
            played = self.behind(game)
            # Wake RoomGlass before asking the compositor to focus it. The
            # lock orders an immediate Resume or Close after the fade and freeze.
            self.set_state("paused")
            self.focus("couchmix-launcher")
            pads = self.mute_rumble(True)
            game.rumble_muted = True
            self.audio_fader.fade_out()
            mode = self._pause_game_process(game)
            game.paused_at = time.monotonic()
            game.save_scan.set()
            self.events.write("pause", t_press=t_press, mode=mode, pads=pads)
            self.events.write("home_done", t_press=t_press, took=time.monotonic() - t0)
            # The playtime after the menu is up too: it's a record to write.
            self.add_playtime(game, played)
            return {"ok": True}

    def _abort_takeover(self, game, error):
        """Cancel any pending resume_takeover handshake and answer its caller."""
        conn = getattr(game, "takeover_conn", None)
        had = getattr(game, "takeover_token", None) is not None
        game.takeover_token = None
        game.takeover_t_press = None
        game.takeover_conn = None
        if conn is not None:
            self.reply(conn, {"reply_to": "resume", "ok": False, "error": error})
        elif had:
            self.broadcast({"event": "resume_failed", "error": error})

    def _finish_takeover_resume(self, t_press, conn):
        res = self.resume(t_press, _after_takeover=True)
        if conn is not None:
            self.reply(conn, {"reply_to": "resume", **res})
        if not res.get("ok"):
            self.broadcast({"event": "resume_failed", "error": res.get("error")})
        return res

    def resume(self, t_press=None, *, lead_key=None, _after_takeover=False, conn=None):
        with self.lock:
            game = self.game
            if not game or self.state != "paused":
                return {"ok": False, "error": f"no paused game (state {self.state})"}
            if game.exited.is_set():
                return {"ok": False, "error": "the game has ended"}
            if getattr(self, "parental", None) and not self.parental.can_resume(game):
                return DENIED
            if getattr(getattr(self, "library", None), "itch", None):
                self.library.itch.cancel(keep_download=True)
            if game.kill_reason:
                # On its way out (a Quit saving, or a kill): in front again
                # it would show its last moments and drop back to the menu,
                # and a launcher waiting to start another game after it
                # would be told it's running.
                return {"ok": False, "error": f"the game is closing ({game.kill_reason})"}
            if game.session and self.updates.blocked():
                return {"ok": False, "error": "system_update_in_progress"}
            clean_lead = (lead_key if isinstance(lead_key, str) and 1 <= len(lead_key) <= 256
                          and "\0" not in lead_key else None)
            if not _after_takeover and clean_lead and any(c.makes_pads for c in self.clients):
                if game.takeover_token is not None:
                    self._abort_takeover(game, "resume superseded")
                token = secrets.token_hex(8)
                game.takeover_token = token
                game.takeover_t_press = t_press
                game.takeover_conn = conn
                extra = {}
                if game.session:
                    extra["pad_session"] = game.session.pad_session
                    extra["guest_slots"] = [p["slot"] for p in game.session.players if p["profile"] is None]
                self.broadcast({
                    "event": "resume_takeover",
                    "game": game.game_id,
                    "key": clean_lead,
                    "token": token,
                    **extra,
                })
                later(self.args.pads_wait, self._takeover_timeout, game, token)
                return None if conn is not None else {"ok": True}
            if game.session:
                joined = self.attach_waiting_pads(game)
                if not joined["ok"]:
                    return joined
                if game.session.pending or game.session.accepting:
                    game.lost_pad = None
                    game.session.resume_requested = True
                    self.broadcast_state()
                    return {"ok": True}
            self.focus("couchmix-game")
            if not self._continue_game_process(game):
                self.focus("couchmix-launcher")
                return {"ok": False, "error": "could not thaw the game's scope"}
            game.paused = False
            game.paused_at = None
            game.lost_pad = None
            if game.rumble_muted:
                self.mute_rumble(False)
                game.rumble_muted = False
            self.audio_fader.fade_in()
            self.display_lost_since = None
            self.events.write("resume", t_press=t_press)
            self.set_state("running")
            self.front(game)
            return {"ok": True}

    def takeover_done(self, msg):
        with self.lock:
            game = self.game
            token = msg.get("token")
            if not game or self.state != "paused" or not token or game.takeover_token != token:
                return {"ok": True, "ignored": True}
            game.takeover_token = None
            t_press = game.takeover_t_press
            conn = game.takeover_conn
            game.takeover_t_press = None
            game.takeover_conn = None
            if game.kill_reason or game.exited.is_set():
                if conn is not None:
                    self.reply(conn, {"reply_to": "resume", "ok": False,
                                      "error": f"the game is closing ({game.kill_reason})" if game.kill_reason
                                      else "the game has ended"})
                return {"ok": True, "ignored": True}
            if msg.get("swapped"):
                key = msg.get("key")
                slot = msg.get("slot", 0)
                old_key = msg.get("old_key")
                old_connected = msg.get("old_connected") is True
                if game.session and type(slot) is int and isinstance(key, str):
                    keep_old = None
                    if old_connected and msg.get("old_slot") is None and isinstance(old_key, str) and old_key:
                        keep_old = {}
                        if isinstance(msg.get("old_name"), str):
                            keep_old["name"] = msg["old_name"][:128]
                        if isinstance(msg.get("old_layout"), str):
                            keep_old["layout"] = msg["old_layout"][:128]
                    game.session.replace_key(slot, key, keep_old=keep_old)
                elif type(slot) is int and isinstance(key, str):
                    new_slots = {s: v for s, v in self.slots.items()
                                 if not (isinstance(v, dict) and v.get("key") == key)}
                    if old_connected and msg.get("old_slot") is None:
                        new_slots = {s: v for s, v in new_slots.items()
                                     if not (isinstance(v, dict) and v.get("key") == old_key)}
                    elif type(msg.get("old_slot")) is int and isinstance(old_key, str):
                        new_slots[str(msg["old_slot"])] = {"key": old_key, "connected": old_connected}
                    new_slots[str(slot)] = {"key": key, "connected": True}
                    self.slots = new_slots
                self.events.write("resume_takeover", game=game.game_id, key=key, old_key=old_key,
                                  slot=slot, recreated=bool(msg.get("recreated")))
                if msg.get("recreated"):
                    node = msg.get("node")
                    dev = msg.get("dev")
                    if isinstance(node, str) and node == os.path.join(cartjail.PADS_DIR, f"event{slot}"):
                        if (isinstance(dev, list) and len(dev) == 2
                                and all(type(d) is int and 0 <= d < 1 << 20 for d in dev)):
                            game.pad_devs[node] = os.makedev(*dev)
                        later(0, self._wait_takeover_pad, game, node, t_press, conn)
                        return {"ok": True}
            self._finish_takeover_resume(t_press, conn)
            return {"ok": True}

    def slot_handover(self, msg):
        """Record a mid-game slot 0 handover initiated by couchmix-input (e.g.
        docking a handheld with an external controller, or pressing a button on
        an undocked handheld during solo play)."""
        with self.lock:
            game = self.game
            if not game or self.state not in ("launching", "running", "paused"):
                return {"ok": True, "ignored": True}
            if game.kill_reason or game.exited.is_set():
                return {"ok": True, "ignored": True}
            slot = msg.get("slot")
            key = msg.get("key")
            old_key = msg.get("old_key")
            if type(slot) is not int or slot != 0:
                return {"ok": False, "error": "bad_request", "detail": "slot_handover only supports slot 0"}
            if not isinstance(key, str) or not 1 <= len(key) <= 256 or "\0" in key or not key.isprintable():
                return {"ok": False, "error": "bad_pad"}
            if game.session:
                if msg.get("pad_session") != game.session.pad_session:
                    return {"ok": True, "ignored": True}
                if old_key is not None and game.session.assigned.get("0") != old_key:
                    return {"ok": True, "ignored": True}
                old_suppressed = msg.get("old_suppressed") is True
                keep_old = None
                if not old_suppressed and isinstance(old_key, str) and old_key:
                    keep_old = {}
                    if isinstance(msg.get("old_name"), str):
                        keep_old["name"] = msg["old_name"][:128]
                    if isinstance(msg.get("old_layout"), str):
                        keep_old["layout"] = msg["old_layout"][:128]
                if not game.session.replace_key(0, key, keep_old=keep_old, old_suppressed=old_suppressed):
                    return {"ok": True, "ignored": True}
            else:
                new_slots = {s: v for s, v in self.slots.items()
                             if not (isinstance(v, dict) and v.get("key") in (key, old_key))}
                new_slots["0"] = {"key": key, "connected": True}
                self.slots = new_slots
            if msg.get("recreated"):
                node = msg.get("node")
                dev = msg.get("dev")
                if isinstance(node, str) and node == os.path.join(cartjail.PADS_DIR, "event0"):
                    if (isinstance(dev, list) and len(dev) == 2
                            and all(type(d) is int and 0 <= d < 1 << 20 for d in dev)):
                        game.pad_devs[node] = os.makedev(*dev)
            if game.lost_pad and (game.lost_pad.get("slot") == 0 or game.lost_pad.get("key") == old_key):
                game.lost_pad = None
            reason = msg.get("reason") if isinstance(msg.get("reason"), str) else None
            self.events.write("slot_handover", game=game.game_id, slot=0, key=key, old_key=old_key,
                              recreated=bool(msg.get("recreated")), reason=reason)
            self.broadcast_state()
            return {"ok": True}

    def _wait_takeover_pad(self, game, node, t_press, conn):
        until = time.monotonic() + self.args.pads_wait
        while time.monotonic() < until and not game.exited.is_set() and not self.pad_there(game, node):
            time.sleep(0.005)
        with self.lock:
            if self.game is game and self.state == "paused" and not game.kill_reason and not game.exited.is_set():
                self._finish_takeover_resume(t_press, conn)
            elif conn is not None:
                self.reply(conn, {"reply_to": "resume", "ok": False, "error": "the game has ended"})

    def _takeover_timeout(self, game, token):
        with self.lock:
            if self.game is game and self.state == "paused" and game.takeover_token == token:
                game.takeover_token = None
                t_press = game.takeover_t_press
                conn = game.takeover_conn
                game.takeover_t_press = None
                game.takeover_conn = None
                self._finish_takeover_resume(t_press, conn)

    def quit(self):
        with self.lock:
            if not self.game:
                return {"ok": False, "error": "no game"}
            game = self.game
            self._abort_takeover(game, "the game is closing (quit)")
            if game.exited.is_set() and game.scope_cleanup_error:
                # Retry only the unconfirmed scope. The process and saves already ended.
                if not game.scope_retrying and not game.reaped:
                    game.scope_cleanup_error = None
                    rc = game.exit_rc if game.exit_rc is not None else game.proc.returncode
                    game.waiter = threading.Thread(target=self.finish_game_scope,
                                                   args=(game, rc), daemon=True)
                    game.waiter.start()
                return {"ok": True, "within_s": self.scope_cleanup_within()}
            # Launching with no first frame yet: the player gave up waiting.
            if (self.state == "launching" and game.mapped_at is None
                    and game.kill_reason in (None, "cancelled")):
                return self.cancel(game)
            if self.game.kill_reason in ("oom", "tasks_max"):
                # Already SIGKILLed over its GPU driver memory, or on its
                # way out over its threads: keep why.
                return {"ok": True, "within_s": self.quit_within(game)}
            self.kill_game("quit", None, signal.SIGTERM)
            later(self.args.quit_grace, self._quit_timeout, game)
            return {"ok": True, "within_s": self.quit_within(game)}

    def cancel(self, game):
        """B on the starting screen: the launch stops as Close game would,
        SIGTERM then SIGKILL after --quit-grace, with reason cancelled
        either way. Not a failure, nor a play (wait_game), and the game
        never comes to the front (window_mapped, raise_game)."""
        if game.kill_reason != "cancelled":
            self.events.write("cancel", cart=game.cart, game=game.game_id,
                              waited=time.monotonic() - game.started)
            self.kill_game("cancelled", "cancelled while starting", signal.SIGTERM)
            later(self.args.quit_grace, self._quit_timeout, game)
        return {"ok": True, "cancelled": True, "within_s": self.quit_within(game)}

    def _quit_timeout(self, game):
        with self.lock:
            if self.game is not game or game.proc is None or game.exited.is_set():
                return  # gone within the grace: a quit, whatever its sync takes
            now = time.monotonic()
            left = self.quit_by(game) - now
            if left > 0:
                later(left, self._quit_timeout, game)
                return
            if game.closed:
                detail = f"did not close within {self.args.quit_grace}s"
            else:
                detail = f"did not exit within {self.args.quit_grace}s of SIGTERM"
            if game.kill_reason == "cancelled":
                # Still cancelled: a slow exit isn't the game's failure here.
                self.kill_game("cancelled", f"cancelled while starting; {detail}")
            elif game.closed:
                # Asked to close its window, which a game may take no
                # notice of (or ask the player first): a quit still, as
                # the SIGTERM such a game dies of would have made it.
                self.kill_game("quit", detail)
            else:
                self.kill_game("quit_timeout", detail)

    def tasks_max_hit(self, game, now):
        """The game was refused a thread (or a process). A game refused one
        may wait forever for it (Mesa's disk cache, a library's workers) or
        play on without SDL's audio thread; and the limit
        has room for several times what any game uses, so it's in trouble. End it with SIGTERM so
        it saves if it can, as Quit does; the watchdog sends SIGKILL after
        --quit-grace, or as a quit waits for a load (quit_by), keeping the
        reason. No timer thread: without a scope
        the game's cgroup is ours, and it may have no room for one."""
        self.kill_game("tasks_max", self.tasks_detail(game), signal.SIGTERM)
        game.kill_by = now + self.args.quit_grace

    def update_display_loss(self, game, now):
        """Track DRM connector loss while a game is active, returning whether
        all non-Writeback connectors are currently disconnected."""
        if not game or self.state not in ("launching", "running", "paused"):
            self.display_lost_since = None
            return False
        if not has_connected_display(getattr(self.args, "drm", "")):
            if getattr(self, "display_lost_since", None) is None:
                self.display_lost_since = now
            return True
        if getattr(self, "display_lost_since", None) is not None:
            self.display_lost_since = None
        return False

    # ── watchdog ──
    def watchdog(self):
        last_ping = 0.0
        while True:
            time.sleep(0.05)
            now = time.monotonic()
            if now - last_ping > 1.0:
                sd_notify("WATCHDOG=1")
                last_ping = now
            self.watchdog_tick()

    def watchdog_tick(self, now=None):
        a = self.args
        # Read the GPU driver's memory once a second, outside the lock: with
        # many open files /proc can be slow, and commands wait on the lock.
        g, kernel_gpu, sampled_rss, sampled_gfx = self.game, 0, None, None
        t = time.monotonic() if now is None else now
        if g and g.proc is not None and not g.exited.is_set():
            self.check_log(g, t)
        accounting = self.device["gpu"]["memory_accounting"]
        is_dev_game = bool(g and (getattr(g, "game_id", None) or "").startswith("dev:"))
        # Only pass the cgroup to proc helpers when the game owns its own scope;
        # unscoped runs share the supervisor's cgroup.
        scoped_cg = g.cgroup if (g and g.unit) else None
        if (g and g.game_pid and t >= g.gpu_check_at
                and (g.unit or is_dev_game)):
            g.gpu_check_at = t + 1.0
            if accounting in ("panthor-fdinfo", "drm-fdinfo"):
                kernel_gpu = drm_driver_bytes(g.game_pid, accounting, self.proc_root, scoped_cg)
            if not g.unit and is_dev_game:
                sampled_rss = read_proc_rss_peak(g.game_pid, self.proc_root)
        if (is_dev_game and g.game_pid and getattr(g, "mapped_at", None) is not None
                and getattr(g, "detected_graphics", None) is None
                and getattr(g, "graphics_checks", 0) < 3
                and t >= getattr(g, "graphics_check_at", 0.0)):
            g.graphics_check_at = t + 2.0
            g.graphics_checks = getattr(g, "graphics_checks", 0) + 1
            sampled_gfx = detect_game_graphics(g.game_pid, self.proc_root, scoped_cg)
        with self.lock:
            t0 = time.monotonic() if now is None else now
            if getattr(self, "development", None):
                self.development.tick(t0)
            game = self.game
            if game and (game.proc is None or game.exited.is_set()):
                # Waiting for its pads, nothing running yet; or exited,
                # its last save syncing before wait_game says so.
                if (game.exited.is_set() and getattr(game, "scope_cleanup_error", None)
                        and not getattr(game, "reaped", False) and not getattr(game, "scope_retrying", False)
                        and t0 >= getattr(game, "scope_retry_at", 0.0)):
                    game.scope_retry_at = t0 + getattr(game, "scope_retry_delay", 0.5)
                    threading.Thread(target=self.finish_game_scope,
                                     args=(game, getattr(game, "exit_rc", None)), daemon=True).start()
                return
            if game and game.kill_by and t0 > max(game.kill_by, self.quit_by(game)):
                game.kill_by = None
                still = f"{game.kill_detail}; still running {a.quit_grace}s after SIGTERM"
                self.kill_game("tasks_max", still)
            if game and game.front_since is not None:
                self.playtime_tick(game, t0)
            if not game or game.kill_reason:
                self.update_display_loss(None, t0)
                return
            if game.cgroup is None:
                game.cgroup = self.game_cgroup(game)
            self.read_oom_kills(game)
            self.read_mem_peak(game)
            self.read_tasks(game)
            if game is g:
                if kernel_gpu:
                    game.gpu_mem_peak = max(getattr(game, "gpu_mem_peak", 0), kernel_gpu)
                if sampled_rss:
                    game.rss_peak = max(getattr(game, "rss_peak", None) or 0, sampled_rss)
                if sampled_gfx and game.detected_graphics is None:
                    game.detected_graphics = sampled_gfx
            if kernel_gpu and game is g and game.unit and game.cgroup:
                used = (read_number(os.path.join(game.cgroup, "memory.current")) or 0) + kernel_gpu
                limit = getattr(game, "effective_mem_max", None)
                if limit is None:
                    limit = self.mem_max
                if limit > 0 and used > limit:
                    self.kill_game("oom", f"{used >> 20} MiB with {kernel_gpu >> 20} MiB of GPU driver memory "
                                          f"outside the scope, over MemoryMax={limit >> 20} MiB")
                    return
            if now is None:
                now = time.monotonic()
            if game.tasks_refused:
                self.tasks_max_hit(game, now)
                return
            if game.pending and game.mapped_at is not None and now - game.mapped_at >= a.launched_after:
                self.launched(game, now)
            display_lost = self.update_display_loss(game, now)
            pause_after = getattr(a, "display_loss_pause", 0.0)
            if (display_lost and self.state == "running" and pause_after > 0
                    and now - self.display_lost_since >= pause_after):
                disconnected_s = round(now - self.display_lost_since, 3)
                self.events.write("display_loss_pause", cart=game.cart, game=game.game_id,
                                  disconnected_s=disconnected_s)
                if self.home().get("ok"):
                    self.broadcast({"event": "display_loss_pause", "cart": game.cart,
                                    "game": game.game_id, "disconnected_s": disconnected_s})

    # ── stale games from a previous supervisor ──
    def pidfile(self):
        return os.path.join(self.args.runtime_dir, "couchmix-game.pid")

    def _start_ticks_of(self, pid):
        if not pid or pid <= 0:
            return 0
        st = process_stat(pid, getattr(self, "proc_root", "/proc"))
        return (st.get("start_ticks") or 0) if st else 0

    def _pgrp_reused(self, pid, expected_ticks):
        if not pid or pid <= 0:
            return True
        if expected_ticks and expected_ticks > 0:
            st = process_stat(pid, getattr(self, "proc_root", "/proc"))
            if st is not None and st.get("start_ticks") != expected_ticks:
                return True
        return False

    def _stale_pid_alive(self, pid, expected_ticks):
        if not pid or pid <= 0:
            return False
        if expected_ticks and expected_ticks > 0:
            proc_root = getattr(self, "proc_root", "/proc")
            st = process_stat(pid, proc_root)
            if st is not None:
                return st.get("start_ticks") == expected_ticks
            if os.path.isdir(proc_root):
                return False
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return not (expected_ticks and expected_ticks > 0)

    def write_pidfile(self):
        try:
            if self.game and self.game.proc and not self.game.exited.is_set():
                g = self.game
                jail_pid = (g.jail and g.jail.child_pid) or 0
                pid_ticks = g.pid_start_ticks
                if not pid_ticks:
                    pid_ticks = self._start_ticks_of(g.pid)
                    g.pid_start_ticks = pid_ticks
                game_ticks = g.game_start_ticks or self._start_ticks_of(g.game_pid)
                jail_ticks = g.jail_start_ticks
                if not jail_ticks and jail_pid:
                    jail_ticks = self._start_ticks_of(jail_pid)
                    g.jail_start_ticks = jail_ticks
                with open(self.pidfile(), "w") as f:
                    f.write(f"{g.pid} {g.unit or '-'} {g.game_pid or 0} {jail_pid} "
                            f"{pid_ticks or 0} {game_ticks or 0} {jail_ticks or 0}\n")
            elif os.path.exists(self.pidfile()):
                os.remove(self.pidfile())
        except OSError:
            pass

    def reap_stale(self):
        """Ask a game orphaned by a supervisor crash to save and exit."""
        if self.args.scope:
            try:
                r = subprocess.run(["systemctl", "--user", "list-units", "--plain", "--no-legend",
                                    "couchmix-game-*.scope", "couchmix-prepare-*.scope"],
                                   capture_output=True, text=True, timeout=2.0, check=True)
                units = [line.split()[0] for line in r.stdout.splitlines() if line.split()]
            except (OSError, subprocess.SubprocessError) as e:
                self.events.write("reap_stale_failed", detail=str(e))
                units = []  # Still try the pidfile below.
            for unit in units:
                try:
                    cg_r = subprocess.run(
                        ["systemctl", "--user", "show", "-p", "ControlGroup", "--value", unit],
                        capture_output=True, text=True, timeout=2.0,
                    )
                    cg_rel = cg_r.stdout.strip() if cg_r.returncode == 0 else ""
                except (OSError, subprocess.SubprocessError):
                    cg_rel = ""
                if cg_rel:
                    self._thaw_cgroup_path("/sys/fs/cgroup/" + cg_rel.lstrip("/"), unit)
                self.events.write("reap_stale", unit=unit)
                try:
                    subprocess.run(["systemctl", "--user", "stop", unit],
                                   capture_output=True, timeout=5.0, check=True)
                except (OSError, subprocess.SubprocessError) as e:
                    self.events.write("reap_stale_failed", unit=unit, detail=str(e))
        try:
            # bwrap's pid, its unit, the game's pid, the jail's first
            # process, and their start_ticks (see write_pidfile).
            with open(self.pidfile()) as pf:
                wrapper, unit_col, game, jail, wrapper_start, game_start, jail_start = pf.read().split()
            unit_name = unit_col if unit_col != "-" else None
            pid, game_pid, jail_pid = int(wrapper), int(game), int(jail)
            pid_ticks, game_ticks, jail_ticks = int(wrapper_start), int(game_start), int(jail_start)
            if pid <= 0 or min(game_pid, jail_pid, pid_ticks, game_ticks, jail_ticks) < 0:
                raise ValueError("invalid pidfile")

            pgrp_ok = not self._pgrp_reused(pid, pid_ticks)
            game_ok = self._stale_pid_alive(game_pid, game_ticks) if game_pid else False

            if unit_name and (game_ok or pgrp_ok):
                cg = self.cgroup_of(game_pid if game_ok else pid)
                if cg:
                    self._thaw_cgroup_path(cg, unit_name)

            if pgrp_ok:
                try:
                    os.killpg(pid, signal.SIGCONT)
                except OSError:
                    pass

            def to_game(sig):
                # Without the game's pid (the last supervisor went before
                # bwrap said it), bwrap's process group, which the game is in.
                if game_pid:
                    if not self._stale_pid_alive(game_pid, game_ticks):
                        raise ProcessLookupError
                    os.kill(game_pid, sig)
                elif pgrp_ok and not self._pgrp_reused(pid, pid_ticks):
                    os.killpg(pid, sig)
                else:
                    raise ProcessLookupError

            # A thawed game can handle SIGTERM and finish its last save.
            if game_ok or (not game_pid and pgrp_ok):
                try:
                    to_game(signal.SIGTERM)
                    self.events.write("reap_stale", pid=pid, game_pid=game_pid)
                    for _ in range(30):
                        time.sleep(0.1)
                        try:
                            to_game(0)
                        except ProcessLookupError:
                            break
                except (ProcessLookupError, PermissionError):
                    pass
            for p, ticks in ((jail_pid, jail_ticks), (pid, pid_ticks)):
                if p and self._stale_pid_alive(p, ticks):
                    try:
                        os.kill(p, signal.SIGKILL)
                    except OSError:
                        pass
            if not jail_pid:
                try:
                    to_game(signal.SIGKILL)
                except OSError:
                    pass
        except (OSError, ValueError, IndexError):
            pass
        self.write_pidfile()

    @staticmethod
    def _validate_pads(raw_pads):
        if not isinstance(raw_pads, dict):
            return None, "pads must be an object"
        if len(raw_pads) > 64:
            return None, "too many pad slots"
        slots = {}
        for k, v in raw_pads.items():
            if type(k) is int:
                idx = k
            elif isinstance(k, str) and k.isascii() and k.isdigit():
                idx = int(k)
            else:
                return None, f"invalid slot key: {k!r}"
            if idx < 0 or idx >= 64:
                return None, f"slot out of range: {idx}"
            slot_key = str(idx)
            if slot_key in slots:
                return None, f"duplicate slot key: {k!r}"
            if not isinstance(v, str) or not v or "\0" in v or len(v) > 256:
                return None, "pad key must be a non-empty string"
            slots[slot_key] = {"key": v, "connected": True}
        return slots, None

    # ── main loop ──
    def handle(self, conn, msg):
        cmd = msg.get("cmd")
        if not isinstance(cmd, str):
            return {"ok": False, "error": "expected a command name"}
        policy = getattr(self, "parental", None)
        development = getattr(self, "development", None)
        if development and (cmd == "development" or conn is not None and conn in development.watches):
            if cmd != "development":
                return DENIED
            return development.command(conn, msg)
        if cmd == "development_revoked":
            development.expire()
            return {"ok": True}
        if cmd.startswith("parental_"):
            result = policy.command(conn, msg)
            if result is None:
                return None  # Play once replies when startup finishes.
            return {**result, "parental": policy.state()}
        self.events.write("cmd", cmd=cmd, t_client=msg.get("t"))
        if cmd in UPDATE_COMMANDS:
            return self.updates.command(cmd, msg, conn=conn)
        if (cmd in ("launch", "resume", "prepare_shaders") or cmd in LIBRARY_MUTATIONS) and self.updates.blocked():
            return {"ok": False, "error": "system_update_in_progress"}
        if cmd == "launch":
            return self.launch(msg.get("game") or msg.get("id"), conn=conn, players=msg.get("players"),
                               dev_players=msg.get("dev_players"), spare_keys=msg.get("spare_keys"),
                               dev_hardware=msg.get("dev_hardware"), lead_key=msg.get("lead_key"))
        if cmd == "skip_prepare":
            raw_gid = msg.get("id") or msg.get("game")
            gid = None
            if raw_gid is not None:
                try:
                    gid = ":".join(parts(raw_gid))
                except ValueError as exc:
                    return {"ok": False, "error": "bad_request", "detail": str(exc)}
                if policy and not policy.visible(gid):
                    return DENIED
            elif policy and self.preparing and not policy.visible(self.preparing.gid):
                return DENIED
            return self.skip_prepare(gid)
        if cmd == "prepare_shaders":
            try:
                gid = ":".join(parts(msg.get("id") or msg.get("game")))
            except ValueError as exc:
                return {"ok": False, "error": "bad_request", "detail": str(exc)}
            if policy and not policy.visible(gid):
                return DENIED
            if gid in self.library.installing:
                return {"ok": False, "error": "downloading", "detail": "Wait for this installation to finish."}
            if self.game or self.preparing or self.bench_running:
                return {"ok": False, "error": "busy",
                        "detail": "Close the current game or wait for background work to finish."}
            if not self.library.slots.acquire(blocking=False):
                return {"ok": False, "error": "busy", "detail": "Library is busy. Try again shortly."}
            show_stats = bool(msg.get("show_stats", False))
            force = bool(msg.get("force", True))
            self.library.pool.submit(self._prepare_worker, conn, gid, show_stats, force)
            return None
        if cmd in ("pad_join_pending", "pad_join_cancelled", "pad_accepted", "assign_player", "dismiss_pad_join"):
            return self.session_command(cmd, msg)
        if cmd == "pads_ready":
            return self.pads_ready(msg.get("pads"))
        if cmd == "takeover_done":
            return self.takeover_done(msg)
        if cmd == "slot_handover":
            return self.slot_handover(msg)
        if cmd in LIBRARY_COMMANDS:
            return self.library.command(cmd, msg, conn)
        if cmd == "home":
            # The launcher can notice the last pad went during startup,
            # before input was able to report a loss in a running game.
            return self.home(msg.get("t"), lost_pad={} if msg.get("pause_reason") == "pad_lost" else None)
        if cmd == "resume":
            return self.resume(msg.get("t"), lead_key=msg.get("lead_key"), conn=conn)
        if cmd == "quit":
            return self.quit()
        if cmd == "hold_raise":
            return self.hold_raise()
        if cmd == "cleared":
            return self.cleared()
        if cmd == "refocus":
            return self.refocus()
        if cmd == "status":
            if msg.get("makes_pads") is True:
                conn.makes_pads = True
            g = self.game
            hidden = g and policy and not policy.visible(g.game_id)
            session_fields = g.session_fields() if g else {}
            if hidden:
                # A restarted input service must still withhold spare pads.
                # Give it controller routing only, never the roster or join UI.
                session_fields = {}
                if conn.makes_pads and g.session:
                    session_fields = g.session.routing()
                g = None
            sampler = getattr(self, "thread_sampler", None)
            source = sampler.identity.get("launcher_source_sha256") if sampler else None
            prep = getattr(self, "preparing", None)
            prep_gid = None
            if prep is not None:
                prep_gid = "restricted" if (policy and not policy.visible(prep.gid)) else prep.gid
            return {
                "ok": True, "update": self.updates.status(), "multi_profile_sessions": True,
                "dev_hardware_overrides": True,
                "state": self.state,
                "preparing_shaders": prep_gid,
                "failures": policy.failures_for_player() if policy else dict(self.failures),
                "parental": policy.state() if policy else None,
                "hardware": self.hardware_profile,
                "hardware_bench": {"running": getattr(self, "bench_running", False)},
                "cart": g.cart if g else None,
                "game": "restricted" if hidden else g.game_id if g else None,
                "pid": g.pid if g else None,
                "game_pid": g.game_pid if g else None,
                "unit": g.unit if g else None,
                "process_start_ticks": g.game_start_ticks if g else None,
                **(g.launch_metadata() if g else {"launch_id": None}),
                "launcher_source_sha256": source,
                **session_fields,
                "slots": self.slots,
                "later_slots": self.later_slots,
                "docked": getattr(self, "docked", False),
                "profile": self.library.store.active,
                "guest": self.library.store.active is None,
                "uptime_s": round(time.monotonic() - g.started, 2) if g and g.proc else None,
                "scope_cleanup_error": g.scope_cleanup_error if g else None,
            }
        if cmd == "pad_lost":
            return self.pad_lost(msg.get("key"), msg.get("why"), msg.get("t"), msg.get("slot"))
        if cmd == "set_docked":
            docked = msg.get("docked")
            if not isinstance(docked, bool):
                return {"ok": False, "error": "bad_request", "detail": "docked must be a boolean"}
            self.docked = docked
            return {"ok": True, "docked": docked}
        if cmd == "set_pads":
            raw_pads = msg["pads"] if "pads" in msg and msg["pads"] is not None else (
                {} if "pads" not in msg else None
            )
            slots, pad_err = self._validate_pads(raw_pads)
            if pad_err is not None:
                return {"ok": False, "error": "bad_pads", "detail": pad_err}
            if msg.get("later") and self.game:
                # Change player order with a game suspended: the game keeps
                # its numbering, and the next one gets this (wait_game).
                self.later_slots = slots
                return {"ok": True, "later": True}
            self.later_slots = None  # a newer order than the one kept for later
            if self.game:
                return {"ok": False, "error": "the game owns the slots while it runs"}
            self.slots = slots
            return {"ok": True}
        if cmd == "reset_failures":
            try:
                key = ":".join(parts(msg.get("id") or msg.get("game") or msg.get("cart")))
            except ValueError as exc:
                return {"ok": False, "error": "bad_request", "detail": str(exc)}
            if policy and not policy.visible(key):
                return DENIED
            self.failures.pop(key, None)
            self.save_failures(key)
            return {"ok": True}
        if cmd == "run_hardware_bench":
            if self.game:
                return {"ok": False, "error": "busy", "detail": "Close the running game before testing performance."}
            if self.preparing:
                return {"ok": False, "error": "busy", "detail": "Wait for shader preparation to finish before testing performance."}
            if self.bench_running:
                return {"ok": False, "error": "busy", "detail": "Performance test is already running."}
            self.bench_running = True
            self.bench_pending = None
            accept_degraded = bool(msg.get("accept_degraded"))
            quick = bool(msg.get("quick"))
            self.broadcast({"event": "hardware_bench", "state": "running"})
            threading.Thread(
                target=self._run_hardware_bench_worker,
                kwargs={"accept_degraded": accept_degraded, "quick": quick},
                daemon=True,
            ).start()
            return {"ok": True, "running": True}
        if cmd == "accept_hardware_bench":
            if self.bench_running:
                return {"ok": False, "error": "busy", "detail": "Performance test is still running."}
            pending = self.bench_pending
            if pending is not None:
                cache_keys = ("bench_version", "calibration_mesa", "provisional_thresholds",
                              "fingerprint", "fingerprint_inputs", "gpu_tier", "cpu_tier",
                              "stable", "unstable_reasons", "throttled", "throttle_reasons",
                              "degraded", "drm_render_node", "bench", "measured_at")
                record = {k: pending[k] for k in cache_keys if k in pending}
                try:
                    hardware.save_bench_cache(hardware.bench_cache_path(self.args.home), record)
                except OSError as exc:
                    return {"ok": False, "error": "disk_error", "detail": str(exc)}
                self.bench_pending = None
                profile = self._apply_bench_result(pending)
                self.events.write("hardware_bench_accepted", gpu_tier=profile["gpu_tier"],
                                  cpu_tier=profile["cpu_tier"], throttled=profile["bench_throttled"])
                self.broadcast({"event": "hardware_changed", "hardware": profile})
                self.broadcast({"event": "hardware_bench", "state": "done", "hardware": profile,
                                "gpu_tier": profile["gpu_tier"], "cpu_tier": profile["cpu_tier"],
                                "throttled": bool(pending.get("throttled")),
                                "throttle_reasons": list(pending.get("throttle_reasons") or []),
                                "unstable_reasons": list(pending.get("unstable_reasons") or [])})
                return {"ok": True, "hardware": profile}
            if msg.get("fallback"):
                gpu_tier = self.hardware_profile.get("gpu_tier")
                cpu_tier = self.hardware_profile.get("cpu_tier")
                fp = self.hardware_profile.get("bench_fingerprint")
                if not fp:
                    fp = hardware.compute_fingerprint(hardware.fingerprint_inputs(
                        arch=self.hardware_profile.get("arch", self.device["arch"]),
                        memory_total_mb=self.hardware_profile.get("memory_total_mb"),
                        software_gpu=bool(self.hardware_profile.get("software_gpu")),
                        device=self.device,
                    ))
                record = hardware.fallback_bench_record(
                    fp, arch=self.hardware_profile.get("arch"),
                    gpu_tier=gpu_tier, cpu_tier=cpu_tier,
                )
                saved = False
                save_error = None
                try:
                    hardware.save_bench_cache(hardware.bench_cache_path(self.args.home), record)
                    saved = True
                except OSError as exc:
                    save_error = str(exc)
                    self.events.write("hardware_bench_save_failed", detail=save_error,
                                      gpu_tier=gpu_tier, cpu_tier=cpu_tier)
                profile = self._apply_bench_result(record)
                self.events.write("hardware_bench_skipped", saved=saved)
                self.broadcast({"event": "hardware_changed", "hardware": profile})
                out = {"ok": True, "hardware": profile, "saved": saved}
                if save_error:
                    out["save_error"] = save_error
                return out
            return {"ok": False, "error": "nothing_pending", "detail": "No pending performance test result."}
        if cmd in ("sync", "sync_log"):
            self.events.after(lambda: self.reply(conn, {"ok": True, "reply_to": cmd}))
            return None
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    def read_client(self, sel, c):
        """Read what a client has sent, and answer its commands."""
        if c not in self.clients:
            return  # dropped since the select: the loop closes it
        try:
            data = c.sock.recv(65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b""
        if not c.makes_pads:
            # couchmix-input's messages first. It sends its new numbers here
            # before the launcher, whose launch goes by them.
            with self.lock:
                first = [p for p in self.clients if p.makes_pads]
            for p in first:
                self.read_client(sel, p)
        c.inbuf += data
        if not data or len(c.inbuf) > CLIENT_MAX_LINE and b"\n" not in c.inbuf:
            sel.unregister(c.sock)
            with self.lock:
                self.drop_client(c)
            c.sock.close()
            return
        while b"\n" in c.inbuf:
            line, c.inbuf = c.inbuf.split(b"\n", 1)
            try:
                if len(line) > CLIENT_MAX_LINE:
                    raise ValueError("oversize command")
                msg = json.loads(line)
                if not isinstance(msg, dict):
                    raise ValueError("not an object")
            except (ValueError, RecursionError):
                self.reply(c, {"ok": False, "error": "bad json"})
                continue
            with self.lock:
                # A reply or another thread may have disconnected
                # this client with commands still buffered.
                if c not in self.clients:
                    break
                try:
                    resp = self.handle(c, msg)
                except Exception as e:  # noqa: BLE001
                    # A bug in one command is that command's error,
                    # not the end of every game and download.
                    self.events.write("command_crashed", cmd=msg.get("cmd"), error=repr(e),
                                      trace=traceback.format_exc())
                    resp = {"ok": False, "error": "internal_error", "detail": repr(e)}
                if resp is not None:  # None: answered later
                    self.reply(c, {**resp, "reply_to": msg.get("cmd")})

    def serve(self):
        path = self.args.socket
        if os.path.lexists(path):
            os.remove(path)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o177)
        try:
            srv.bind(path)
        finally:
            os.umask(old_umask)
        os.chmod(path, 0o600)
        srv.listen(8)
        sel = selectors.DefaultSelector()
        sel.register(srv, selectors.EVENT_READ, "listen")
        sel.register(self.wake_r, selectors.EVENT_READ, "wake")
        try:
            if self.args.hardware_profile is None:
                profile = self.probe_hardware()
                if profile is not None:
                    self.hardware_profile = profile
            self.reap_stale()
            self.load_failures()
            if self.hardware_profile["graphics"] is None:
                threading.Thread(target=self.retry_hardware_probe, daemon=True).start()
            threading.Thread(target=self.watchdog, daemon=True).start()
            self.events.write("supervisor_start", **self.events.boot_fields,
                              pid=os.getpid(), args=vars(self.args))
            sd_notify("READY=1")
            print(f"couchmix-supervisor: listening on {path}", flush=True)
            while not self.stopping:
                # Ask for writability only where output is waiting.
                with self.lock:
                    for key in list(sel.get_map().values()):
                        c = key.data
                        if isinstance(c, Client):
                            if c not in self.clients:
                                sel.unregister(c.sock)
                                c.sock.close()
                                continue
                            want = selectors.EVENT_READ | (selectors.EVENT_WRITE if c.out else 0)
                            if key.events != want:
                                sel.modify(c.sock, want, c)
                for key, events in sel.select(timeout=1.0):
                    if key.data == "listen":
                        if self.stopping:
                            break
                        sock, _ = srv.accept()
                        sock.setblocking(False)
                        c = Client(sock)
                        sel.register(sock, selectors.EVENT_READ, c)
                        with self.lock:
                            self.clients.append(c)
                        continue
                    if key.data == "wake":
                        try:
                            while os.read(self.wake_r, 4096):
                                pass
                        except BlockingIOError:
                            pass
                        if self.stopping:
                            break
                        continue
                    c = key.data
                    if events & selectors.EVENT_WRITE:
                        with self.lock:
                            self.flush_client(c)
                    if events & selectors.EVENT_READ:
                        self.read_client(sel, c)
        finally:
            self.probe_stop.set()
            qos = getattr(self, "cpu_dma_latency", None)
            if qos is not None:
                qos.release()
            for key in list(sel.get_map().values()):
                c = key.data
                if isinstance(c, Client):
                    try:
                        sel.unregister(c.sock)
                    except Exception:  # noqa: BLE001
                        pass
                    c.sock.close()
            sel.close()
            srv.close()


def default_runtime_dir():
    env = os.environ.get("XDG_RUNTIME_DIR")
    if env:
        return env
    run_user = f"/run/user/{os.getuid()}"
    try:
        st = os.lstat(run_user)
        if stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid():
            return run_user
    except OSError:
        pass
    return "/tmp"


def arg_parser():
    rt = default_runtime_dir()
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p.add_argument("--runtime-dir", default=rt)
    p.add_argument("--home", default=os.path.expanduser("~/couchmix"), help="Couchmix data directory")
    p.add_argument("--results", help="supervisor events and game logs (default: HOME/results)")
    p.add_argument("--bwrap", default="bwrap", help="bubblewrap, which builds each game's jail")
    p.add_argument("--fullscreen", action="store_true", help="make game windows fullscreen")
    p.add_argument("--dev-backtraces", action="store_true",
                   help="symbolize local developer games' crashes for couchmix dev")
    p.add_argument("--crash-traces", action="store_true",
                   help="opt in to raw crash offsets for dynamically linked store games")
    p.add_argument("--frame-trace", action="store_true",
                   help="record raw Wayland commit intervals into runs/<stem>.frames for calibration")
    p.add_argument("--game-env", action="append", default=[], help="KEY=VALUE for the game")
    p.add_argument("--video-driver", default="wayland" if os.environ.get("WAYLAND_DISPLAY") else "",
                   help="SDL video driver for games (default: wayland when WAYLAND_DISPLAY is set)")
    p.add_argument("--focus", choices=["wlrctl", "none"], default="wlrctl")
    p.add_argument("--pads-wait", type=float, default=1.0,
                   help="the longest a launch waits for couchmix-input's pads_ready before bwrap starts "
                        "(see Pads before the game)")
    p.add_argument("--raise-hold", type=float, default=0.5,
                   help="at most this long after a game's first frame, the launcher on top (hold_raise)")
    p.add_argument("--scope", action=argparse.BooleanOptionalAction, default=True,
                   help="run each game in a systemd user scope (default on)")
    p.add_argument("--allow-software-gpu", action="store_true",
                   help="include software graphics drivers in the profile and jail")
    p.add_argument("--hardware-profile", type=hardware_override, metavar="JSON-OR-PATH",
                   help="simulate a hardware profile for development")
    p.add_argument("--memory-max", default="auto",
                   help="each game scope's memory limit, or 'auto' to reserve 512 MiB of MemTotal "
                        "(ignored with --no-scope)")
    p.add_argument("--vram-budget", default="auto",
                   help="Vulkan heap budget advertised via COUCHMIX_VRAM_BUDGET: 'auto' clamps advertised "
                        "Vulkan heaps to MemoryMax/2; '0' disables clamping")
    p.add_argument("--oom-score-adj", type=int, default=300,
                   help="oom_score_adj written to /proc/<pid>/oom_score_adj for game processes (0 leaves "
                        "unchanged)")
    p.add_argument("--tasks-max", type=positive_int, metavar="N",
                   help="set a positive task count for each game scope (default: 15%% of the system-wide task limit)")
    p.add_argument("--quit-grace", type=float, default=3.0)
    p.add_argument("--prepare-timeout", type=float, default=shader_prep.DEFAULT_PREPARE_TIMEOUT_S,
                   help="maximum seconds for a game's prepare_shaders hook before termination")
    p.add_argument("--save-sync-wait", type=float, default=5.0,
                   help="the longest a game's end waits for its last save to be synced before terminated")
    p.add_argument("--drm", default="/sys/class/drm",
                   help="sysfs DRM class directory to check connector status (empty disables checks)")
    p.add_argument("--display-loss-pause", type=float, default=5.0,
                   help="seconds with zero connected DRM display connectors before a running game is "
                        "paused (<= 0 disables auto-pause)")
    p.add_argument("--max-failures", type=int, default=3,
                   help="abnormal exits in a row before a game is refused until reset_failures")
    p.add_argument("--launched-after", type=float, default=10.0,
                   help="seconds after the game maps before its launch clears the failure count")
    # Tests only: playtime reaches the record each time it passes a whole one of these.
    p.add_argument("--playtime-step", type=float, default=60.0, help=argparse.SUPPRESS)
    p.add_argument("--log-max", default="8M", help="events.jsonl rotates to events.jsonl.1 past this")
    p.add_argument("--runs-keep", type=int, default=40, help="the newest games' run logs kept in runs/")
    p.add_argument("--runs-max-bytes", default="100M", help="and no more than this of them")
    p.add_argument("--run-log-max", default="16M", help="a run's .log is cut back past this")
    return p


def install_sigterm_handler(sup):
    def on_sigterm(*_):
        sup.stopping = True
        sup.wake_serve()

    signal.signal(signal.SIGTERM, on_sigterm)
    return on_sigterm


def main():
    args = arg_parser().parse_args()
    slow_fsync_for_tests()
    # Tests only: each log append waits while this file exists, like one on
    # the Pi's SD card behind a big synced write (JsonLog).
    JsonLog.gate = os.environ.get("COUCHMIX_TEST_LOG_GATE") or None
    sup = Supervisor(args)
    install_sigterm_handler(sup)
    try:
        try:
            sup.serve()
        except KeyboardInterrupt:
            pass
    finally:
        # Stopped (SIGTERM from systemd, or ^C): what the writer has queued
        # reaches the disk before we go, and no download starts meanwhile.
        with sup.lock:
            if sup.game:  # the next supervisor stops it: its playtime ends here
                sup.add_playtime(sup.game, sup.behind(sup.game))
                if getattr(sup.game, "cgroup_frozen", False):
                    sup._thaw_game_cgroup(sup.game)
                if (getattr(sup.game, "rumble_muted", False)
                        or (getattr(sup.game, "paused", False) and getattr(sup.game, "sigstop_fallback", False))):
                    sup.mute_rumble(False)
                    sup.game.rumble_muted = False
        prep = sup.cancel_prepare(reason="shutdown")
        if prep is not None:
            prep.done.wait(timeout=3.0)
        sup.audio_fader.close()
        sup.updates.close()
        sup.library.close()
        sup.events.close()  # what it had queued is in events.jsonl


def slow_fsync_for_tests():
    """Tests only: every fsync in this process made slow, like one on the
    Pi's SD card behind someone else's writeback, to show none of them is on
    the loop. COUCHMIX_TEST_FSYNC_DELAY is seconds added to each;
    COUCHMIX_TEST_FSYNC_GATE is a file each waits on while it exists;
    COUCHMIX_TEST_FSYNC_LOG is a file each done fsync appends its path to,
    as a JSON line with its CLOCK_MONOTONIC time; COUCHMIX_TEST_FSYNC_EIO is
    a file holding a path: while it's there, an fsync of anything under
    that path fails with EIO, as a failing card's does."""
    delay = float(os.environ.get("COUCHMIX_TEST_FSYNC_DELAY") or 0)
    gate = os.environ.get("COUCHMIX_TEST_FSYNC_GATE")
    log = os.environ.get("COUCHMIX_TEST_FSYNC_LOG")
    eio = os.environ.get("COUCHMIX_TEST_FSYNC_EIO")
    if not delay and not gate and not log and not eio:
        return
    real = os.fsync

    def path_of(fd):
        try:
            return os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            return None

    def fsync(fd):
        time.sleep(delay)
        while gate and os.path.exists(gate):
            time.sleep(0.02)
        if eio:
            try:
                under = open(eio).read().strip()
            except OSError:
                under = None
            path = path_of(fd)
            if under and path and (path == under or path.startswith(under.rstrip("/") + "/")):
                raise OSError(errno.EIO, os.strerror(errno.EIO))
        real(fd)
        if log:
            with open(log, "a") as f:
                f.write(json.dumps({"t": time.monotonic(), "path": path_of(fd)}) + "\n")
    os.fsync = fsync


if __name__ == "__main__":
    main()
