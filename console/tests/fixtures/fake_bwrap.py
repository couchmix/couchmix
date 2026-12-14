#!/usr/bin/env python3
# A stand-in for bwrap and the game in its jail: reads the
# arguments the supervisor gives bwrap, says the jail's first process on
# --info-fd as bwrap does, and runs a fake game under a fake reaper there,
# as bwrap's reaper runs the game. The game does what <dir>/fake-mode says:
# a compositor notification when its first window maps, saves in /save, and the
# selected crash, signal, thread, or storage behavior for that test.
from pathlib import Path
import ctypes, json, os, signal, sys, threading, time
here = os.path.dirname(os.path.abspath(__file__))
mpath = os.path.join(here, "fake-mode")
mode = open(mpath).read().strip() if os.path.exists(mpath) else "run"
argv = sys.argv[1:]
with open(os.path.join(here, "fake-argv.jsonl"), "a") as f:
    f.write(json.dumps(argv) + "\n")
ARITY = {"--fixture-map-fd": 1, "--setenv": 2, "--bind": 2, "--ro-bind": 2, "--ro-bind-try": 2, "--dev-bind": 2, "--dev-bind-try": 2,
         "--symlink": 2, "--file": 2, "--perms": 1, "--size": 1, "--tmpfs": 1, "--dir": 1, "--proc": 1,
         "--dev": 1, "--chdir": 1, "--hostname": 1, "--seccomp": 1, "--info-fd": 1, "--remount-ro": 1,
         "--ro-bind-data": 2, "--block-fd": 1, "--sync-fd": 1}
map_fd = None
env, binds, info_fd, cmd, i = {}, {}, None, [], 0
while i < len(argv):
    a = argv[i]
    if a == "--":
        cmd = argv[i + 1:]
        break
    n = ARITY.get(a, 0)
    if a == "--setenv":
        env[argv[i + 1]] = argv[i + 2]
    elif a in ("--bind", "--ro-bind", "--dev-bind"):
        binds[argv[i + 2]] = argv[i + 1]
    elif a == "--fixture-map-fd":
        map_fd = int(argv[i + 1])
    elif a == "--info-fd":
        info_fd = int(argv[i + 1])
    i += 1 + n
if mode == "jail_failed":
    print("bwrap: Creating new namespace failed: Operation not permitted", file=sys.stderr, flush=True)
    sys.exit(1)
save_dir = binds.get("/save")
cache_dir = binds.get("/var/cache/mesa")
xdg_cache_dir = binds.get("/var/cache/xdg")



def die_with(sig=signal.SIGKILL):
    # As the jail's processes die with its first: the kernel kills a pid
    # namespace's processes when its init goes.
    try:
        ctypes.CDLL(None).prctl(1, int(sig), 0, 0, 0)  # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass


def game():
    die_with()
    # The reaper's SIG_IGN isn't the game's: a game dies of SIGTERM unless
    # it handles it, as SDL's does.
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    if mode == "missing_library":
        print(f"{cmd[0]}: error while loading shared libraries: libfoo.so.1: cannot open shared object file: "
              "No such file or directory", file=sys.stderr, flush=True)
        os._exit(127)
    def map_window():
        if map_fd is None:
            return  # An offscreen test can run without a compositor.
        try:
            os.write(map_fd, b"M\n")
        except BrokenPipeError:
            pass  # A detached game can outlive the supervisor.
        os.close(map_fd)

    glfw = mode in ("glfw", "glfw_deaf", "glfw_slow", "glfw_gone")
    window, closed = os.path.join(here, "fake-window"), os.path.join(here, "fake-closed")
    for f in (window, closed):
        if os.path.exists(f):
            os.remove(f)
    def spawn_until_refused(limit=512):
        gate = threading.Event()
        n = 0
        while n < limit:
            try:
                threading.Thread(target=gate.wait, daemon=True).start()
            except RuntimeError:
                print(f"fake: thread {n + 1} refused", flush=True)
                return n
            n += 1
        print(f"fake: {n} threads and none refused", flush=True)
        return n
    if mode == "threads_at_start":
        print("fake: starting", flush=True)
        spawn_until_refused()
        os.abort()
    if mode in ("stall", "slow_info"):
        print("fake: starting", flush=True)
        while True:
            time.sleep(1)
    if mode == "stall_deaf":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        print("fake: starting", flush=True)
        while True:
            time.sleep(1)
    if mode == "map_after_term":
        term = []
        signal.signal(signal.SIGTERM, lambda *_: term.append(1))
        print("fake: starting", flush=True)
        Path(here, "fake-waiting-for-term").touch()
        while not term:
            time.sleep(0.02)
        map_window()
        time.sleep(0.3)
        os._exit(0)
    if mode == "slow_start":
        time.sleep(1.0)
    if mode == "chatty":
        print("fake: a chatty game", flush=True)
    stop = []
    if not glfw:
        signal.signal(signal.SIGTERM, lambda *_: stop.append(1))

    if mode == "stuck_exit":
        # A sleeping worker in the game lets the quit-timeout sampler see both threads.
        threading.Thread(target=threading.Event().wait, daemon=True).start()
    map_window()
    frame = 0
    while not stop:
        frame += 1
        if frame == 1 and glfw:
            open(window, "w").close()
        if glfw and mode != "glfw_deaf" and os.path.exists(closed):
            break
        if frame == 1 and mode in ("crash", "trap"):
            os.kill(os.getpid(), signal.SIGSEGV)
        if frame == 1 and mode == "store_trace":
            print("couchmix-backtrace: 0000000000001234", flush=True)
            print("couchmix-fault-lib: libvulkan_panfrost.so 0x0000000000004321", flush=True)
            os.kill(os.getpid(), signal.SIGSEGV)
        if frame == 3 and mode == "crash_after_log":
            print(f"{cmd[0]}: error while loading shared libraries: liblate.so.1: cannot open shared object "
                  "file: No such file or directory", flush=True)
            print("bwrap: not the jail's: a line of the game's own", flush=True)
            os._exit(127)
        if frame == 5 and save_dir and mode not in ("no_save", "save_on_quit") and not glfw:
            with open(os.path.join(save_dir, "save.tmp"), "wb") as f:
                f.write(b"fakesave")
            os.replace(os.path.join(save_dir, "save.tmp"), os.path.join(save_dir, "save.bin"))
        if (frame, mode) in ((10, "big_save"), (90, "big_save_late")) and save_dir:
            with open(os.path.join(save_dir, "huge.bin"), "wb") as f:
                f.truncate(257 << 20)
        if frame == 3 and cache_dir and mode == "cache":
            os.makedirs(os.path.join(cache_dir, "mesa_shader_cache_db", "part0"), exist_ok=True)
            with open(os.path.join(cache_dir, "mesa_shader_cache_db", "part0", "mesa_cache.db"), "wb") as f:
                f.write(b"s" * (128 << 10))
            if xdg_cache_dir:
                with open(os.path.join(xdg_cache_dir, "app.cache"), "wb") as f:
                    f.write(b"x" * (64 << 10))
        if frame == 10 and cache_dir and mode == "big_cache":
            with open(os.path.join(cache_dir, "huge.bin"), "wb") as f:
                f.truncate((256 << 20) + 1)
        if frame == 10 and xdg_cache_dir and mode == "big_xdg_cache":
            with open(os.path.join(xdg_cache_dir, "huge-xdg.bin"), "wb") as f:
                f.truncate((256 << 20) + 1)
        if frame == 10 and save_dir and mode == "many_saves":
            os.makedirs(os.path.join(save_dir, "many"), exist_ok=True)
            for n in range(10001):
                open(os.path.join(save_dir, "many", str(n)), "w").close()
        if mode == "save_sync_probe" and frame % 10 == 0:
            pending = Path(here, "fake-ticks.tmp")
            pending.write_text(str(frame))
            pending.replace(Path(here, "fake-ticks"))
        if mode == "chatty":
            print(f"chatty {frame} " + "x" * 2000, flush=True)
        if frame == 30 and mode == "spin":
            while True:
                pass
        if frame == 30 and mode.startswith("threads_"):
            spawn_until_refused()
            if mode == "threads_abort":
                os.abort()
            if mode == "threads_load":
                time.sleep(3)
            while mode == "threads_hang":
                time.sleep(1)
        if frame == 12 and mode == "exit_early":
            os._exit(0)
        time.sleep(1 / 60)
    if mode == "save_on_quit" and save_dir:
        with open(os.path.join(save_dir, "save.tmp"), "wb") as f:
            f.write(b"quitsave")
        os.replace(os.path.join(save_dir, "save.tmp"), os.path.join(save_dir, "save.bin"))
    if glfw:
        if mode == "glfw_slow":
            time.sleep(2.4)
        if mode == "glfw_gone":
            os.remove(window)
            time.sleep(1.5)
        if save_dir:
            with open(os.path.join(save_dir, "save.tmp"), "wb") as f:
                f.write(b"closesave")
            os.replace(os.path.join(save_dir, "save.tmp"), os.path.join(save_dir, "save.bin"))
        if os.path.exists(window):
            os.remove(window)
    if mode == "stuck_exit":
        print("fake: saved, and stuck on the way out", flush=True)
        while True:
            time.sleep(1)
    os._exit(0)


def status(st):
    code = os.waitstatus_to_exitcode(st)
    return 128 - code if code < 0 else code


reaper = os.fork()
if reaper == 0:
    if "--die-with-parent" in argv:
        die_with()
    signal.signal(signal.SIGTERM, signal.SIG_IGN)  # a pid namespace's init has no handler
    pid = os.fork()
    if pid == 0:
        try:
            game()
        finally:
            os._exit(1)
    with open(os.path.join(here, "fake-pids.jsonl"), "a") as f:
        f.write(json.dumps({"jail": os.getpid(), "game": pid}) + "\n")
    _, st = os.waitpid(pid, 0)
    os._exit(status(st))
if info_fd is not None:
    if mode == "slow_info":
        time.sleep(2.0)  # a bwrap slow to say its jail's pid
    os.write(info_fd, json.dumps({"child-pid": reaper}).encode())
    os.close(info_fd)
_, st = os.waitpid(reaper, 0)
sys.exit(status(st))
