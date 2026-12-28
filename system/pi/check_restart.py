#!/usr/bin/env python3
"""Restart for real, over a game with a save.

On the Pi, with the diagnostic probe running:

  python3 check_restart.py press     notes the save's counter, the time and
                                     the launcher's place, then asks
                                     couchmix-system to restart
  python3 check_restart.py after     once it's back: the time from the press
                                     to the launcher's first frame, the save,
                                     the services, display, volume and place

The press time is the wall clock, which the Pi keeps across the restart
(its RTC, then NTP). The launcher's first frame is CLOCK_MONOTONIC, put on
the wall clock with the offset between the two as it is when "after" runs.
Run it once the clock is synchronized (timedatectl), or the offset is off by
however much NTP still has to step it.
"""

import json
import os
import socket
import struct
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
RT = os.environ.get("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
RESULTS = os.path.join(HOME, "couchmix", "results")
PRESS = os.path.join(RESULTS, "hardware-checks", "restart-press.json")
SERVICES = ["couchmix-supervisor", "couchmix-input", "couchmix-launcher", "couchmix-bt", "couchmix-system"]


def call(sock, msg, timeout=10):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    s.connect(os.path.join(RT, sock))
    s.sendall((json.dumps(msg) + "\n").encode())
    f = s.makefile("rb")
    for line in f:
        m = json.loads(line)
        if m.get("reply_to") == msg["cmd"]:
            s.close()
            return m
    raise RuntimeError(f"no reply to {msg}")


def save_path(st):
    game = st.get("game")
    if game not in ("dev:probe", "dev:soak-run-probe"):
        return None
    return os.path.join(HOME, "couchmix", "saves", st["profile"],
                        "dev", game.removeprefix("dev:"), "probe.sav")


def saved_count(data):
    """The probe writes an eight-byte little-endian signature and frame count on quit."""
    if not isinstance(data, bytes) or len(data) != 8:
        return None
    signature, frames = struct.unpack("<II", data)
    return frames if signature == 0x5A5EDA7A else None


def counter(path):
    if path:
        try:
            with open(path, "rb") as f:
                return saved_count(f.read(9))
        except OSError:
            return None


def text(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def jsonl(path):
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


def pick(r, *keys):
    return {k: r[k] for k in keys if r.get(k) is not None}


def this_boot(records):
    """The records since CLOCK_MONOTONIC last went back (this boot)."""
    start = 0
    for i in range(1, len(records)):
        if records[i].get("t", 0) < records[i - 1].get("t", 0) - 1:
            start = i
    return records[start:]


def current_mode():
    for line in (text(["wlr-randr"]) or "").splitlines():
        if "current" in line:
            return line.strip()
    return None


def boot_id():
    with open("/proc/sys/kernel/random/boot_id") as f:
        return f.read().strip()


def press():
    st = call("couchmix.sock", {"cmd": "status"})
    if not st.get("profile"):
        sys.exit("Choose a profile on the TV first. A Guest's save isn't kept.")
    path = save_path(st)
    if not path or st.get("state") not in ("running", "paused"):
        sys.exit("Start the Local Dev diagnostic probe before running this restart check.")
    rec = {"boot_id": boot_id(), "supervisor": st, "save": path, "save_counter_before": counter(path),
           "save_mtime_before": os.path.getmtime(path) if path and os.path.exists(path) else None,
           "launcher_state": read_json(os.path.join(HOME, "couchmix", "launcher-state.json")),
           "settings": read_json(os.path.join(HOME, "couchmix", "settings.json")),
           "mode": current_mode(), "volume": text(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])}
    rec["press_realtime"], rec["press_monotonic"] = time.time(), time.monotonic()
    os.makedirs(os.path.dirname(PRESS), exist_ok=True)
    with open(PRESS, "w") as f:
        json.dump(rec, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    print(json.dumps(rec, indent=1), flush=True)
    print(json.dumps(call("couchmix-system.sock", {"cmd": "power", "action": "reboot"})), flush=True)


def after():
    p = read_json(PRESS)
    if not p:
        sys.exit(f"no {PRESS}: run press first")
    out = {"rebooted": boot_id() != p["boot_id"],
           "clock_synchronized": text(["timedatectl", "show", "-P", "NTPSynchronized"]) == "yes"}
    offset = time.time() - time.monotonic()
    launcher = this_boot(jsonl(os.path.join(RESULTS, "launcher.jsonl")))
    first = next((r for r in launcher if r.get("kind") == "first_frame"), None)
    start = next((r for r in launcher if r.get("kind") == "launcher_start"), None)
    if first:
        out["press_to_first_frame_s"] = round(first["t"] + offset - p["press_realtime"], 2)
        out["boot_to_first_frame_s"] = round(first["t"], 2)
        out["launcher_size"] = start and start.get("size")
    # The old boot's records after the press: what happened before logind.
    sysrecs = [r for r in jsonl(os.path.join(RESULTS, "system.jsonl"))
               if p["press_monotonic"] <= r.get("t", 0) <= p["press_monotonic"] + 60]
    out["power"] = [pick(r, "t", "kind", "why", "ok", "state") for r in sysrecs
                    if r.get("kind") in ("power", "power_go", "power_called")]
    events = [r for r in jsonl(os.path.join(RESULTS, "events.jsonl"))
              if p["press_monotonic"] <= r.get("t", 0) <= p["press_monotonic"] + 60]
    out["game"] = [pick(r, "t", "kind", "reason", "sig", "rc") for r in events
                   if r.get("kind") in ("kill", "saved", "terminated")]
    now = counter(p["save"])
    out["save"] = {"before": p["save_counter_before"], "after": now,
                   "kept": now is not None and now > (p["save_counter_before"] or 0),
                   "written_after_press_s": round(os.path.getmtime(p["save"]) - p["press_realtime"], 3)
                   if p["save"] and os.path.exists(p["save"]) else None}
    out["services"] = {s: text(["systemctl", "--user", "is-active", s]) for s in SERVICES}
    out["mode"] = current_mode()
    out["volume"] = text(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
    out["settings_same"] = read_json(os.path.join(HOME, "couchmix", "settings.json")) == p["settings"]
    restored = next((r for r in launcher if r.get("kind") == "place_restored"), None)
    out["place"] = {"before": p["launcher_state"], "restored": restored and
                    {k: restored.get(k) for k in ("focus", "index", "background", "profile")}}
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    {"press": press, "after": after}.get(sys.argv[1] if len(sys.argv) > 1 else "", lambda: sys.exit(__doc__))()
