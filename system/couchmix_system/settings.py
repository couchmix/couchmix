"""~/couchmix/settings.json: what the player chose, kept across restarts.

  {"display": {"overrides": {"<EDID name>": "1280x720@60000"},
               "screen_off_s": 300},
   "sound": {"volume": 80, "muted": false, "bluetooth": {"volume": 50, "muted": false}},
   "power": {"sleep_s": 900, "poweroff_s": 0}}

After screen_off_s of inactivity, the launcher turns off the display output.
Undocked handhelds suspend after power.sleep_s. Wired consoles and docked
handhelds shut down after power.poweroff_s. Zero disables the respective
timer, so idle shutdown is off by default.

Written atomically: a temporary file next to it, fsynced, renamed over it,
and the directory fsynced. On a thread of its own, because an fsync can
wait tens of seconds behind a download's writeback on the SD card, and the
service's loop answers the launcher. Saves that pile up while one is
written collapse into the latest.
"""

import copy
import json
import os
import re
import threading

DEFAULTS = {"display": {"overrides": {}, "screen_off_s": 300},
            "sound": {"volume": 80, "muted": False, "bluetooth": {"volume": 50, "muted": False}},
            "power": {"sleep_s": 900, "poweroff_s": 0}}


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def screen_off_ok(v):
    """0 (never), or 10 s to a day."""
    return is_int(v) and (v == 0 or 10 <= v <= 86400)


def load(path, log=None):
    """The settings, with defaults for whatever the file lacks or has
    wrong. A missing or unreadable file is all defaults; one that's there
    but unreadable is logged, as the next save replaces it."""
    data = copy.deepcopy(DEFAULTS)
    try:
        with open(path) as f:
            saved = json.load(f)
    except FileNotFoundError:
        return data
    except (OSError, ValueError) as e:
        if log:
            log("settings_unreadable", error=str(e)[:300])
        return data
    if not isinstance(saved, dict):
        if log:
            log("settings_unreadable", error=f"not an object: {type(saved).__name__}")
        return data
    disp = saved.get("display") if isinstance(saved.get("display"), dict) else {}
    over = disp.get("overrides")
    if isinstance(over, dict):
        data["display"]["overrides"] = {str(k): v for k, v in over.items() if isinstance(v, str)}
    if screen_off_ok(disp.get("screen_off_s")):
        data["display"]["screen_off_s"] = disp["screen_off_s"]
    br = disp.get("brightness")
    if isinstance(br, (int, float)) and not isinstance(br, bool) and 5 <= br <= 100:
        data["display"]["brightness"] = max(5, min(100, int(round(br / 5)) * 5))
    sound = saved.get("sound") if isinstance(saved.get("sound"), dict) else {}
    for src, dst in ((sound, data["sound"]), (sound.get("bluetooth"), data["sound"]["bluetooth"])):
        if not isinstance(src, dict):
            continue
        vol = src.get("volume")
        if isinstance(vol, (int, float)) and not isinstance(vol, bool) and 0 <= vol <= 100:
            dst["volume"] = int(round(vol / 5)) * 5
        if isinstance(src.get("muted"), bool):
            dst["muted"] = src["muted"]
    pwr = saved.get("power") if isinstance(saved.get("power"), dict) else {}
    if screen_off_ok(pwr.get("sleep_s")):
        data["power"]["sleep_s"] = pwr["sleep_s"]
    if screen_off_ok(pwr.get("poweroff_s")):
        data["power"]["poweroff_s"] = pwr["poweroff_s"]
    sl = saved.get("stick_lights")
    if isinstance(sl, dict):
        out = {}
        if isinstance(sl.get("enabled"), bool):
            out["enabled"] = sl["enabled"]
        color = sl.get("color")
        if isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            out["color"] = color.lower()
        sbr = sl.get("brightness")
        if isinstance(sbr, (int, float)) and not isinstance(sbr, bool) and 5 <= sbr <= 100:
            out["brightness"] = max(5, min(100, int(round(sbr / 5)) * 5))
        mode = sl.get("mode")
        if isinstance(mode, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", mode):
            out["mode"] = mode
        if out:
            data["stick_lights"] = out
    return data


def write_atomically(path, text):
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    tmp = f"{path}.tmp"
    try:
        with open(tmp, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError:
        # A full disk, say: the old file is as it was, and no half-written
        # copy is left taking up room.
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Settings:
    def __init__(self, path, log):
        self.path, self.log = path, log
        self.data = load(path, log)
        self.cv = threading.Condition()
        self.pending = None  # the text to write next
        self.busy = False
        threading.Thread(target=self.writer, daemon=True).start()

    def save(self):
        with self.cv:
            self.pending = json.dumps(self.data, indent=2, sort_keys=True) + "\n"
            self.cv.notify_all()

    def writer(self):
        while True:
            with self.cv:
                while self.pending is None:
                    self.cv.wait()
                text, self.pending, self.busy = self.pending, None, True
            try:
                write_atomically(self.path, text)
            except OSError as e:
                self.log("settings_error", error=str(e))
            with self.cv:
                self.busy = False
                self.cv.notify_all()

    def flush(self, timeout=10.0):
        """Wait until what was saved is on disk (before a restart)."""
        with self.cv:
            return self.cv.wait_for(lambda: self.pending is None and not self.busy, timeout)
