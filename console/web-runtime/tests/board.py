#!/usr/bin/env python3
"""Run the standalone web probe on a claimed, idle Couchmix console.

From a directory containing the extracted runtime/ and the probe/ game:
  python3 board.py --who NAME
  python3 board.py --who NAME --profile ./state term close pause

A sequence shares one profile so each launch checks the previous save.
FPS, driver memory and physical audio/rumble still need human review.
"""
import argparse
import inspect
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
import time

SHM_BYTES = 256 << 20
FAILURES = {"missing": "HTTP 404", "nogpu": "Hardware WebGL2 is unavailable",
            "crash": "reason: 'killed'", "gpucrash": "type: 'GPU'"}
MODES = ("term", "close", "pause", "network", "redirect", *FAILURES)
SESSIONS = {"team": ["p1", "p2"], "solo": ["p2"], "guest": [None]}


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def processes(group):
    return [Path("/proc") / pid for pid in (group / "cgroup.procs").read_text().split()]


def measure(group, pid):
    pss, clients = 0, {}
    for proc in processes(group):
        try:
            for line in (proc / "smaps_rollup").read_text().splitlines():
                if line.startswith("Pss:"):
                    pss += int(line.split()[1])
            for fd in (proc / "fdinfo").iterdir():
                fields = {k: v.strip() for k, _, v in map(lambda s: s.partition(":"), fd.read_text().splitlines())}
                if "drm-client-id" in fields:
                    # A single client can have several fds, even across processes.
                    key = tuple(fields.get(k) for k in ("drm-driver", "drm-pdev", "drm-client-id"))
                    clients[key] = {k: v for k, v in fields.items() if k.startswith(
                        ("drm-resident-", "drm-shared-", "drm-memory-", "drm-total-", "panthor-resident-"))}
        except OSError:  # Short lived processes or descriptors.
            continue
    for key, sizes in clients.items():
        print("DRM client", *key, sizes)
    shm = os.statvfs(f"/proc/{pid}/root/dev/shm")
    print("PSS KiB", pss, "memory.current", (group / "memory.current").read_text().strip(),
          "shm bytes", (shm.f_blocks - shm.f_bfree) * shm.f_frsize, "of", shm.f_blocks * shm.f_frsize)
    check(shm.f_blocks * shm.f_frsize == SHM_BYTES, "unexpected /dev/shm size")
    check(pss, "could not measure PSS")


def pause(group, proxy):
    from runner.audio_fader import GameAudioFader
    fader = GameAudioFader()
    check(fader.helper, "missing game bus fader")
    try:
        fader.fade_out()
        check(proxy.set_frozen(True), "cannot freeze Wayland proxy")
        (group / "cgroup.freeze").write_text("1")
        time.sleep(1.5)
        check("frozen 1" in (group / "cgroup.events").read_text(), "scope did not freeze")
    finally:
        try:
            (group / "cgroup.freeze").write_text("0")
            check(proxy.set_frozen(False), "cannot thaw Wayland proxy")
        finally:
            fader.fade_in()
            fader.close()
    time.sleep(4)


def exercise(game, process, mode, unit, seconds):
    game.close()
    game.start_network()
    if mode in ("missing", "nogpu"):
        return process.wait(12)
    pid = game.game_pid(timeout=5)
    check(pid, "no game pid")
    group = Path("/sys/fs/cgroup" + Path(f"/proc/{pid}/cgroup").read_text().strip().split("::")[-1])
    check(group.name == unit, f"unexpected scope {group}")
    time.sleep(seconds)
    check(process.poll() is None, "exited during startup")
    measure(group, pid)
    if mode in ("pause", "network"):
        pause(group, game.proxy)
    start = time.monotonic()
    if mode in ("crash", "gpucrash"):
        flag = b"--type=renderer" if mode == "crash" else b"--type=gpu-process"
        for proc in processes(group):
            if flag in (proc / "cmdline").read_bytes().replace(b"\0", b" ").split():
                os.kill(int(proc.name), signal.SIGKILL)
                break
        else:
            raise RuntimeError(f"no {flag!r} process")
    elif mode == "close":
        subprocess.run(["wlrctl", "toplevel", "close", "app_id:couchmix-game"], timeout=2, check=True)
    else:
        os.kill(pid, signal.SIGTERM)
    status = process.wait(3)
    print("shutdown ms", round(1000 * (time.monotonic() - start)))
    return status


def validate(mode, status, output, started, previous, tokens):
    print(mode, "exit", status)
    if mode in FAILURES:
        check(status == 1 and FAILURES[mode] in output, f"{mode} did not fail as expected")
        return None
    check(status == 0, f"{mode} failed")
    events = [json.loads(s.partition("WEB_PROBE ")[2]) for s in output.splitlines() if "WEB_PROBE " in s]
    last = {e["event"]: e for e in events}
    check("error" not in last, last.get("error"))
    start = last["start"]
    check(start["crossOriginIsolated"] and start["sharedMemory"] and not start["nodeGlobals"], "isolation")
    print("first draw ms", last["first-frame"]["epochMs"] - started, last["webgl"]["renderer"])
    sample = last["sample"]
    check(sample["audio"] == "running" and sample["audioDeltaMs"] > 0, "WebAudio stopped")
    if mode in ("pause", "network"):
        check(any(e["event"] == "gap" and e["gapMs"] >= 1400 and e["frame"] < sample["frame"]
                  for e in events), "missing freeze or post-thaw sample")
    saved = next(e for e in events if e["event"] == "saves")
    if mode in SESSIONS:
        ids = [pid for pid in SESSIONS[mode] if pid]
        event = last["players"]
        check(event["generation"] == 1 and event["count"] == len(SESSIONS[mode]), "unexpected roster")
        check(len(event["previous"]) == len(ids), "wrong number of writable profile areas")
        for pid, value in zip([None] + ids, [event["oldShared"]] + event["previous"]):
            check(pid not in tokens or tokens[pid] == value, "session save did not persist")
            tokens[pid] = event["token"]
        if mode == "guest":
            check(saved["local"] is None and saved["idb"] is None, "guest webdata persisted")
        return None
    check("players" not in last, "bridge installed without opt-in")
    if previous is not None:
        check(saved["local"] == saved["idb"] == previous, "save did not persist across launches")
    return last["saves"]["written"]


def require_claim(console, who):
    # Load the claim helper shipped alongside this console's runner. Older
    # images used pi/. Importing "setup" by name can pick up another package.
    helper = console / "setup/claim.py"
    if not helper.is_file():
        helper = console / "pi/claim.py"
    holder = runpy.run_path(str(helper))["holder"]()
    check(who and holder and holder["who"] == who, "claim this console first with setup/claim.sh")


def run(args, mode, profile, previous, tokens):
    from runner import jail, manifest
    require_claim(Path(jail.__file__).resolve().parents[1], args.who)
    windows = subprocess.check_output(["wlrctl", "toplevel", "list"], text=True, timeout=3)
    check("couchmix-game:" not in windows, "close the running game before testing")
    print(f"Running {mode} with {profile}", flush=True)
    save = profile / "save"
    save.mkdir(parents=True, exist_ok=True)
    entry = mode + ".html" if mode in ("missing", "redirect") else "index.html"
    legacy = "web_runtime" not in inspect.signature(jail.Jail).parameters
    if legacy:
        # Test a candidate on a console that predates web support.
        man = manifest.Manifest({"exec": [entry]})
        options = {"extra_env": {"LD_LIBRARY_PATH": "/runtime/lib"}}
    else:
        man = manifest.load_tree(args.probe)
        man.entry = entry
        options = {"web_runtime": args.runtime}
    if mode in SESSIONS:
        from supervisor.sessions import Session
        man.players, man.multi_profile = 2, True
        profiles = [dict(id=pid, name=pid, avatar=i) for i, pid in enumerate(SESSIONS["team"])]
        players = [dict(slot=i, profile=pid) for i, pid in enumerate(SESSIONS[mode])]
        session = Session(players, {}, profiles, "p1", man.players)
        saves = {p["id"]: profile / p["id"] for p in profiles}
        save = saves.get(session.primary)
        options.update(session=session.snapshot(), player_saves=saves, shared_save_dir=profile / "shared")
    game = jail.Jail(args.probe, save, man, fullscreen=True, cache_dir=profile / "cache",
                     dri=[] if mode == "nogpu" else None, network=mode == "network", **options)
    unit = f"web-probe-{os.getpid()}-{time.monotonic_ns()}.scope"
    try:
        argv, fds = game.build()
        check(game.proxy, "no Wayland proxy")
        if legacy:
            pos = argv.index("--dev") + 2
            if "/dev/shm" not in argv:
                argv[pos:pos] = ["--perms", "1777", "--size", str(SHM_BYTES), "--tmpfs", "/dev/shm"]
            argv[pos:pos] = ["--ro-bind", str(args.runtime.resolve()), "/runtime"]
            argv.insert(-1, "/runtime/couchmix-web")
        cmd = ["systemd-run", "--user", "--scope", "--quiet", "--unit=" + unit, "-p", "MemoryMax=2G",
               "-p", "MemorySwapMax=0", "-p", "TasksMax=15%", "-p", "CPUWeight=50", "--", *argv]
        with tempfile.TemporaryFile("w+", errors="replace") as log:
            started = time.time_ns() // 1_000_000
            process = subprocess.Popen(cmd, pass_fds=fds, stdin=subprocess.DEVNULL, stdout=log,
                                       stderr=subprocess.STDOUT, start_new_session=True)
            try:
                status = exercise(game, process, mode, unit, args.seconds)
            finally:
                if process.poll() is None:
                    subprocess.run(["systemctl", "--user", "kill", "--signal=KILL", unit], timeout=4)
                    process.wait(4)
                log.seek(0)
                output = log.read()
                print(output, end="", flush=True)
            return validate(mode, status, output, started, previous, tokens)
    finally:
        game.release()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--who", default=os.environ.get("COUCHMIX_WHO"))
    parser.add_argument("--runtime", type=Path, default=Path("runtime"))
    parser.add_argument("--probe", type=Path, default=Path("probe"))
    parser.add_argument("--profile", type=Path, help="keep save/ and cache/ under this directory")
    parser.add_argument("--seconds", type=int, default=7, help="seconds before pause or shutdown")
    parser.add_argument("modes", nargs="*", choices=(*MODES, *SESSIONS), help="default: non-session modes")
    args = parser.parse_args()
    if not args.who or args.seconds < 4:
        parser.error("supply your claim with --who and allow at least 4 seconds to sample")
    if not os.environ.get("WAYLAND_DISPLAY"):
        env = subprocess.check_output(["systemctl", "--user", "show-environment"], text=True)
        os.environ["WAYLAND_DISPLAY"] = dict(s.split("=", 1) for s in env.splitlines() if "=" in s)["WAYLAND_DISPLAY"]
    with tempfile.TemporaryDirectory() as temp:
        previous = None
        tokens = {}
        for mode in args.modes or MODES:
            previous = run(args, mode, args.profile or Path(temp), previous, tokens)


if __name__ == "__main__":
    sys.path.insert(0, "/opt/couchmix/console")
    main()
