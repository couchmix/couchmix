"""Handheld hardware helpers for couchmix-system: battery, OLED backlight, and volume keys.

All three degrade to no-ops on TVs / non-handheld profiles so TV boards do no
extra sysfs or input work.
"""

import os
import struct
import sys
import time

# Linux input_event on 64-bit vs 32-bit platforms.
INPUT_EVENT = struct.Struct("llHHi")
EV_KEY = 1
KEY_VOLUMEDOWN = 114
KEY_VOLUMEUP = 115
# QWERTY letter keys (linux/input-event-codes.h) to avoid grabbing full keyboards.
LETTERS = {*range(16, 26), *range(30, 39), *range(44, 51)}

BATTERY_EVERY_S = 15.0
BATTERY_LOW_PCT = 15
BATTERY_CRITICAL_PCT = 5
BATTERY_CRITICAL_POLLS = 2
BATTERY_KEEP_S = 60.0  # how long the last reading stands when the next ones fail
BATTERY_SLEEP_POWEROFF_PCT = 8
SLEEP_MAX_DISCHARGING_S = 4 * 3600  # power off after 4 hours asleep while discharging
SLEEP_CHECK_HIGH_S = 14400  # >30% or charging: wake every 4 hours to check battery
SLEEP_CHECK_MED_S = 3600    # 16-30% discharging: wake every 1 hour
SLEEP_CHECK_LOW_S = 1800    # <=15% discharging: wake every 30 minutes
SPURIOUS_SHORT_SLEEP_S = 10.0
SPURIOUS_BACKOFF_S = (1.0, 2.0, 4.0, 8.0, 16.0, 60.0)
SPURIOUS_CHECK_POLL_S = 0.25
BRIGHTNESS_STEP = 5
BRIGHTNESS_MIN_PCT = 5
BRIGHTNESS_MAX_PCT = 100
DEFAULT_RAW_MIN = 100
DEFAULT_RAW_MAX = 3413
VOLUME_REPEAT_DELAY_S = 0.35
VOLUME_REPEAT_EVERY_S = 0.09
VOLUME_REPEATS = 20  # from silent to full: a key held for longer is only stuck


def _read_text(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return None


def _read_int(path):
    raw = _read_text(path)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


class Battery:
    """Read system battery capacity and charging state from /sys/class/power_supply."""

    def __init__(self, enabled=False, sys_root="/sys/class/power_supply", clock=time.monotonic):
        self.enabled = bool(enabled)
        self.sys_root = sys_root
        self.clock = clock
        self.state = None
        self.read_at = None
        self.power = {}  # what each external supply last said
        self.critical_streak = 0

    def _find_battery(self):
        try:
            names = sorted(os.listdir(self.sys_root))
        except OSError:
            return None
        fallback = None
        for name in names:
            d = os.path.join(self.sys_root, name)
            if _read_text(os.path.join(d, "type")) != "Battery":
                continue
            if _read_text(os.path.join(d, "present")) == "0":
                continue
            scope = (_read_text(os.path.join(d, "scope")) or "").lower()
            if scope == "device":
                continue
            if not os.path.isfile(os.path.join(d, "capacity")):
                continue
            if scope == "system":
                return d
            if fallback is None:
                fallback = d
        return fallback

    def refresh(self):
        if not self.enabled:
            self.state = None
            self.critical_streak = 0
            return False
        path = self._find_battery()
        if not path:
            changed = self.state is not None
            self.state = None
            self.critical_streak = 0
            return changed
        cap = _read_int(os.path.join(path, "capacity"))
        if cap is None:
            if self.state and self.clock() - self.read_at < BATTERY_KEEP_S:
                return False  # its firmware can be too busy to answer
            changed = self.state is not None
            self.state = None
            self.critical_streak = 0
            return changed
        self.read_at = self.clock()
        percent = max(0, min(100, cap))
        raw_status = (_read_text(os.path.join(path, "status")) or "Unknown").lower().replace(" ", "_")
        if raw_status not in ("charging", "discharging", "full", "not_charging"):
            raw_status = "unknown"
        charging = raw_status in ("charging", "full")
        if percent <= BATTERY_CRITICAL_PCT and not charging:
            self.critical_streak += 1
        else:
            self.critical_streak = 0
        power = read_external_power_online(self.sys_root)
        nxt = {
            "percent": percent,
            "status": raw_status,
            "charging": charging,
            "low": percent <= BATTERY_LOW_PCT and not charging,
            # A full battery or a weak supply can say it isn't charging.
            "plugged_in": any({**self.power, **power}.values()),  # nor is one failed reading an unplugging
        }
        self.power = power
        changed = nxt != self.state
        self.state = nxt
        return changed

    @property
    def should_shutdown(self):
        return bool(self.state and self.critical_streak >= BATTERY_CRITICAL_POLLS)

    def wire(self):
        return dict(self.state) if self.state else None


def sleep_check_interval(battery_state):
    """Seconds until the next silent RTC battery check while suspended."""
    if not battery_state or battery_state.get("charging"):
        return SLEEP_CHECK_HIGH_S
    pct = battery_state.get("percent")
    if pct is None or pct > 30:
        return SLEEP_CHECK_HIGH_S
    if pct > BATTERY_LOW_PCT:
        return SLEEP_CHECK_MED_S
    return SLEEP_CHECK_LOW_S


class WakeAlarm:
    """Arm, clear, and detect RTC wake alarms via /sys/class/rtc/rtc0."""

    def __init__(self, *, enabled=False, rtc_dir="/sys/class/rtc/rtc0"):
        self.enabled = bool(enabled)
        self.rtc_dir = rtc_dir

    def _path(self, name):
        return os.path.join(self.rtc_dir, name)

    def now_epoch(self):
        return _read_int(self._path("since_epoch"))

    def read(self):
        raw = _read_text(self._path("wakealarm"))
        if raw is None:
            return None
        if raw == "":
            return 0
        try:
            return int(raw)
        except ValueError:
            return None

    def _write(self, text):
        try:
            with open(self._path("wakealarm"), "w", encoding="utf-8") as f:
                f.write(text)
            return True
        except OSError:
            return False

    def clear(self):
        if not self.enabled:
            return False
        return self._write("0\n")

    def arm(self, seconds):
        if not self.enabled or not seconds or seconds <= 0:
            return None
        now = self.now_epoch()
        if now is None:
            return None
        target = now + int(seconds)
        if not self._write("0\n"):
            return None
        if not self._write(f"{target}\n"):
            return None
        return target

    def fired(self, target_epoch, tolerance_s=10):
        """True if our armed RTC alarm reached target_epoch and fired."""
        if not self.enabled or target_epoch is None:
            return False
        now = self.now_epoch()
        if now is None or now < target_epoch - tolerance_s:
            return False
        rem = self.read()
        return rem in (0, None)


def read_irq_counts(names, proc_interrupts="/proc/interrupts"):
    """Sum per-CPU interrupt counts for each matching IRQ handler name."""
    wanted = tuple(n for n in (names or ()) if n)
    if not wanted:
        return None
    try:
        with open(proc_interrupts, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    if not lines:
        return None
    cpus = len(lines[0].split())
    if cpus <= 0:
        return None
    counts = {}
    for line in lines[1:]:
        if ":" not in line:
            continue
        _, rest = line.split(":", 1)
        fields = rest.split()
        if len(fields) <= cpus:
            continue
        try:
            total = sum(int(fields[i]) for i in range(cpus))
        except ValueError:
            continue
        desc = " ".join(fields[cpus:])
        tokens = [t.strip(",") for t in desc.split()]
        for name in wanted:
            if name in tokens or desc.endswith(name):
                counts[name] = counts.get(name, 0) + total
    return counts or None


def read_external_power_online(sys_root="/sys/class/power_supply"):
    """Return {supply_name: 0|1} for non-battery supplies (USB / Mains / Wireless)."""
    try:
        names = sorted(os.listdir(sys_root))
    except OSError:
        return {}
    out = {}
    for name in names:
        d = os.path.join(sys_root, name)
        ptype = _read_text(os.path.join(d, "type"))
        if not ptype or ptype == "Battery":
            continue
        val = _read_int(os.path.join(d, "online"))
        if val is not None:
            out[name] = 1 if val else 0
    return out


def read_external_displays(drm_root="/sys/class/drm"):
    """Return sorted tuple of connected non-internal external DRM connectors."""
    try:
        names = sorted(os.listdir(drm_root))
    except OSError:
        return ()
    connected = []
    for name in names:
        if "-" not in name or not name.startswith("card"):
            continue
        conn = name.split("-", 1)[1]
        if conn.startswith(("DSI-", "eDP-", "LVDS-", "Writeback-")):
            continue
        if _read_text(os.path.join(drm_root, name, "status")) == "connected":
            connected.append(conn)
    return tuple(connected)


def spurious_resuspend_delay(burst, schedule=SPURIOUS_BACKOFF_S):
    """Extra settle delay in seconds after `burst` consecutive sub-10s spurious wakes."""
    if burst <= 0 or not schedule:
        return 0.0
    return float(schedule[min(burst - 1, len(schedule) - 1)])


class WakeGuard:
    """Detect whether a handheld resume was caused by an intentional user trigger.

    Snapshots power-button IRQ counters (/proc/interrupts), external USB/AC
    power online flags, and connected external displays before suspend. Fails
    open (returns intentional=True) when no configured wake IRQ could be read
    before suspend so non-handheld or uninstrumented systems never stay dark.
    """

    def __init__(self, *, enabled=False, irq_names=(), proc_interrupts="/proc/interrupts",
                 sys_power_supply="/sys/class/power_supply", drm_root="/sys/class/drm"):
        self.enabled = bool(enabled)
        self.irq_names = tuple(irq_names or ())
        self.proc_interrupts = proc_interrupts
        self.sys_power_supply = sys_power_supply
        self.drm_root = drm_root

    def snapshot(self):
        if not self.enabled or not self.irq_names:
            return None
        irqs = read_irq_counts(self.irq_names, self.proc_interrupts)
        if not irqs:
            return None
        return {
            "irqs": irqs,
            "power": read_external_power_online(self.sys_power_supply),
            "displays": read_external_displays(self.drm_root),
        }

    def classify_resume(self, before):
        """Return (intentional: bool, reasons: list[str], after: dict | None)."""
        if not self.enabled or before is None:
            return True, ["unfiltered"], None
        after = self.snapshot()
        if after is None:
            return True, ["snapshot_unavailable"], None
        reasons = []
        for name, pre in before["irqs"].items():
            post = after["irqs"].get(name)
            if post is not None and post > pre:
                reasons.append(f"irq:{name}")
        for name in sorted(set(before["power"]) | set(after["power"])):
            if before["power"].get(name) != after["power"].get(name):
                reasons.append(f"power:{name}")
        for conn in sorted(set(after["displays"]) - set(before["displays"])):
            reasons.append(f"display:{conn}")
        return bool(reasons), reasons, after


class Backlight:
    """Read and safely control an internal OLED/LCD panel backlight via sysfs."""

    def __init__(self, settings, log, *, enabled=False, sys_root="/sys/class/backlight",
                 raw_min=DEFAULT_RAW_MIN, raw_max_cap=DEFAULT_RAW_MAX):
        self.settings = settings
        self.log = log
        self.enabled = bool(enabled)
        self.sys_root = sys_root
        self.raw_min = raw_min
        self.raw_max_cap = raw_max_cap
        self.device = None
        self.min_raw = raw_min
        self.max_raw = raw_max_cap
        self.percent = None
        self.writable = False

    def _find_device(self):
        try:
            names = sorted(os.listdir(self.sys_root))
        except OSError:
            return None
        for name in names:
            d = os.path.join(self.sys_root, name)
            if os.path.isfile(os.path.join(d, "brightness")) and os.path.isfile(os.path.join(d, "max_brightness")):
                return d
        return None

    def _raw_to_percent(self, raw):
        span = max(1, self.max_raw - self.min_raw)
        clamped = max(self.min_raw, min(self.max_raw, raw))
        frac = (clamped - self.min_raw) / span
        pct = BRIGHTNESS_MIN_PCT + frac * (BRIGHTNESS_MAX_PCT - BRIGHTNESS_MIN_PCT)
        return max(BRIGHTNESS_MIN_PCT, min(BRIGHTNESS_MAX_PCT, int(round(pct / BRIGHTNESS_STEP)) * BRIGHTNESS_STEP))

    def _percent_to_raw(self, pct):
        clamped = max(BRIGHTNESS_MIN_PCT, min(BRIGHTNESS_MAX_PCT, int(pct)))
        span = max(1, self.max_raw - self.min_raw)
        frac = (clamped - BRIGHTNESS_MIN_PCT) / (BRIGHTNESS_MAX_PCT - BRIGHTNESS_MIN_PCT)
        return max(self.min_raw, min(self.max_raw, int(round(self.min_raw + frac * span))))

    def refresh(self, *, apply_saved=False):
        if not self.enabled:
            self.device = None
            self.percent = None
            self.writable = False
            return False
        dev = self._find_device()
        if not dev:
            self.device = None
            self.percent = None
            self.writable = False
            return False
        self.device = dev
        hw_max = _read_int(os.path.join(dev, "max_brightness")) or self.raw_max_cap
        self.max_raw = min(hw_max, self.raw_max_cap) if self.raw_max_cap else hw_max
        self.min_raw = min(self.raw_min, max(1, self.max_raw // 20))
        bpath = os.path.join(dev, "brightness")
        self.writable = os.access(bpath, os.W_OK)
        saved = self.settings.data["display"].get("brightness")
        if apply_saved and saved is not None and self.writable:
            ok, _ = self.set_percent(saved, persist=False)
            if ok:
                return True
        cur = _read_int(bpath)
        self.percent = None if cur is None else self._raw_to_percent(cur)
        return self.percent is not None

    def set_percent(self, percent, *, persist=True):
        if not self.enabled or not self.device:
            return False, "No adjustable display backlight is available."
        pct = max(BRIGHTNESS_MIN_PCT, min(BRIGHTNESS_MAX_PCT,
                                          int(round(percent / BRIGHTNESS_STEP)) * BRIGHTNESS_STEP))
        raw = self._percent_to_raw(pct)
        bpath = os.path.join(self.device, "brightness")
        try:
            with open(bpath, "w", encoding="ascii") as f:
                f.write(f"{raw}\n")
        except OSError as e:
            self.writable = os.access(bpath, os.W_OK)
            self.log("brightness_error", percent=pct, raw=raw, error=str(e))
            return False, "Could not adjust screen brightness."
        self.writable = True
        self.percent = pct
        if persist:
            self.settings.data["display"]["brightness"] = pct
            self.settings.save()
        self.log("brightness", percent=pct, raw=raw)
        return True, None

    def step(self, delta):
        base = self.percent if self.percent is not None else 70
        return self.set_percent(base + delta * BRIGHTNESS_STEP)

    def wire(self):
        if not self.enabled or self.percent is None:
            return None
        return {"percent": self.percent, "writable": self.writable}


def _event_keys(node_name, sys_input="/sys/class/input"):
    """Parse Linux sysfs key capability bitmask without opening the evdev node."""
    cap_path = os.path.join(sys_input, node_name, "device", "capabilities", "key")
    raw = _read_text(cap_path)
    if not raw:
        return set()
    try:
        words = [int(w, 16) for w in raw.split()]
    except ValueError:
        return set()
    bits = 64 if sys.maxsize > 2**32 else 32
    return {i * bits + bit for i, word in enumerate(reversed(words))
            for bit in range(word.bit_length()) if word & (1 << bit)}


def is_volume_key_device(node_name, sys_input="/sys/class/input"):
    """True for dedicated chassis buttons that emit Vol+ or Vol- (never keyboards/pads)."""
    keys = _event_keys(node_name, sys_input)
    if not ({KEY_VOLUMEUP, KEY_VOLUMEDOWN} & keys):
        return False
    # BlueZ's AVRCP uinput keyboard has media keys but no letters.
    device = os.path.join(sys_input, node_name, "device")
    if (_read_text(os.path.join(device, "id", "bustype")) == "0005"
            or (_read_text(os.path.join(device, "name")) or "").endswith(" (AVRCP)")):
        return False
    if LETTERS & keys:
        return False
    if any(256 <= k <= 337 for k in keys):  # BTN_MISC..BTN_GAMEPAD
        return False
    return True


class VolumeKeys:
    """Watch dedicated hardware Volume Up / Down evdev nodes on a selectors loop."""

    def __init__(self, on_step, log, *, enabled=False, input_dir="/dev/input", sys_input="/sys/class/input",
                 after=None):
        self.on_step = on_step
        self.log = log
        self.enabled = bool(enabled)
        self.input_dir = input_dir
        self.sys_input = sys_input
        self.after = after
        self.fds = {}  # fd -> path
        self.held = {}  # (fd, code) -> +1 | -1
        self.repeat_seq = 0
        self.repeats = 0

    def open_all(self, sel):
        if not self.enabled:
            return
        try:
            names = sorted(n for n in os.listdir(self.input_dir) if n.startswith("event"))
        except OSError:
            return
        opened = []
        for name in names:
            if not is_volume_key_device(name, self.sys_input):
                continue
            path = os.path.join(self.input_dir, name)
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                continue
            self.fds[fd] = path
            sel.register(fd, 1, ("volkey", fd))  # selectors.EVENT_READ == 1
            opened.append(name)
        if opened:
            self.log("volume_keys", devices=opened)

    def _arm_repeat(self, delay):
        self.repeat_seq += 1
        self.repeats = 0
        if not self.after or not self.held:
            return
        seq = self.repeat_seq
        self.after(delay, lambda: self._repeat_tick(seq))

    def _repeat_tick(self, seq):
        if seq != self.repeat_seq or not self.held or self.repeats >= VOLUME_REPEATS:
            return
        self.repeats += 1
        delta = sum(self.held.values())
        if delta:
            self.on_step(delta)
        if seq == self.repeat_seq and self.held and self.after:
            self.after(VOLUME_REPEAT_EVERY_S, lambda: self._repeat_tick(seq))

    def handle_read(self, fd, sel):
        path = self.fds.get(fd)
        if path is None:
            return
        steps = 0
        held_changed = False
        try:
            while True:
                data = os.read(fd, INPUT_EVENT.size * 16)
                if not data:
                    self._drop(fd, sel)
                    break
                for off in range(0, len(data) - (len(data) % INPUT_EVENT.size), INPUT_EVENT.size):
                    _, _, ev_type, code, value = INPUT_EVENT.unpack_from(data, off)
                    if ev_type != EV_KEY or code not in (KEY_VOLUMEUP, KEY_VOLUMEDOWN):
                        continue
                    delta = 1 if code == KEY_VOLUMEUP else -1
                    if value == 1:
                        steps += delta
                        self.held[(fd, code)] = delta
                        held_changed = True
                    elif value == 0:
                        if self.held.pop((fd, code), None) is not None:
                            held_changed = True
                    elif value == 2 and self.after is None:
                        steps += delta
        except BlockingIOError:
            pass
        except OSError:
            self._drop(fd, sel)
        if held_changed:
            self._arm_repeat(VOLUME_REPEAT_DELAY_S)
        if steps:
            self.on_step(steps)

    def _drop(self, fd, sel):
        self.fds.pop(fd, None)
        dropped_held = False
        for key in [k for k in self.held if k[0] == fd]:
            self.held.pop(key, None)
            dropped_held = True
        if dropped_held:
            self._arm_repeat(VOLUME_REPEAT_DELAY_S)
        try:
            sel.unregister(fd)
        except (KeyError, ValueError):
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    def close(self, sel):
        self.held.clear()
        self.repeat_seq += 1
        for fd in list(self.fds):
            self._drop(fd, sel)
