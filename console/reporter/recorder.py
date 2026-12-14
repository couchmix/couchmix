"""One sample a second, kept in RAM. Missing sensors are missing fields."""

from collections import deque
import os
from pathlib import Path
import re
import subprocess
import threading
import time


WINDOW = 120
PI_THROTTLE_INTERVAL = 5
THROTTLE = ("under-voltage", "frequency capped", "throttled", "soft temperature limit")


def read(path, size=256):
    try:
        with path.open("rb") as f:
            return f.read(size).decode("ascii", "replace").strip()
    except OSError:
        return ""


def memory(proc):
    mem = {}
    for line in read(proc / "meminfo", 4096).splitlines():
        m = re.fullmatch(r"(MemTotal|MemAvailable):\s+([0-9]{1,14}) kB", line)
        if m:
            mem[m[1]] = int(m[2]) * 1024
    if "MemTotal" in mem and 0 <= mem.get("MemAvailable", -1) <= mem["MemTotal"]:
        return {"ram_total": mem["MemTotal"], "ram_available": mem["MemAvailable"],
                "ram_used": mem["MemTotal"] - mem["MemAvailable"]}
    return {}


def _sensors(sys):
    # Prefer an x86 die/package to thermal_zone0 (often an ACPI sensor).
    for hw in (sys / "class/hwmon").glob("hwmon[0-9]*"):
        if read(hw / "name") in ("k10temp", "coretemp", "zenpower"):
            for label in hw.glob("temp[0-9]*_label"):
                if read(label) in ("Tdie", "Package id 0", "Tctl"):
                    yield hw / label.name.replace("_label", "_input")
    yield sys / "class/thermal/thermal_zone0/temp"


def _cooling(sys):
    for node in (sys / "class/thermal").glob("cooling_device[0-9]*"):
        kind = read(node / "type").lower()
        if "fan" not in kind and any(x in kind for x in ("cpufreq", "devfreq", "processor", "gpu")):
            yield node / "cur_state"


def _pi_throttle():
    try:
        result = subprocess.run(["/usr/bin/vcgencmd", "get_throttled"], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=0.4)
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = re.fullmatch(rb"throttled=0x([a-fA-F0-9]{1,8})", result.stdout.strip())
    if value and not result.returncode:
        bits = int(value[1], 16)
        return {when: [name for i, name in enumerate(THROTTLE) if bits & (1 << (i + shift))]
                for when, shift in (("now", 0), ("since_boot", 16))}
    return None


class Recorder:
    """The sampler owns the sensors. Readers never wait for procfs or the firmware."""

    def __init__(self, *, proc=Path("/proc"), sys=Path("/sys"), clock=time.monotonic):
        self.proc, self.clock = proc, clock
        self.samples = deque(maxlen=WINDOW)
        self.lock = threading.Lock()
        self.ticks = None
        self.temps = list(_sensors(sys))
        self.cooling = list(_cooling(sys))
        self.pi = os.access("/usr/bin/vcgencmd", os.X_OK)
        self._pi_at = None
        self._pi_flags = None

    def _cpu(self, row):
        # Guest time is already included in user/nice. Count iowait as idle.
        first_line = read(self.proc / "stat").partition("\n")[0].split()
        try:
            counts = list(map(int, first_line[1:9]))
            total, idle = sum(counts), counts[3] + counts[4]
        except (IndexError, ValueError):
            return
        if self.ticks:
            dt, di = total - self.ticks[0], idle - self.ticks[1]
            if dt > 0 and 0 <= di <= dt:
                row["cpu_pct"] = round(100 * (dt - di) / dt, 1)
        self.ticks = total, idle

    def sample(self):
        now = self.clock()
        row = {"t": round(now, 6), **memory(self.proc)}
        self._cpu(row)
        uptime = re.match(r"[0-9]+(?:\.[0-9]+)?", read(self.proc / "uptime"))
        if uptime:
            row["uptime_s"] = float(uptime[0])
        for name in ("cpu", "memory", "io"):
            for mode, avg in re.findall(r"^(some|full) avg10=([0-9.]+) ", read(self.proc / "pressure" / name), re.M):
                if re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,5})?", avg) and float(avg) <= 100:
                    row[f"psi_{name}_{mode}_avg10"] = float(avg)
        for sensor in self.temps:
            try:
                temperature = int(read(sensor))
            except ValueError:
                continue
            if -50000 <= temperature <= 200000:
                row["temperature_c"] = round(temperature / 1000, 1)
                break
        flags = None
        if self.pi:
            if self._pi_at is None or now - self._pi_at >= PI_THROTTLE_INTERVAL:
                self._pi_at = now
                self._pi_flags = _pi_throttle()
            flags = self._pi_flags
        if flags is not None:
            row["throttle"] = flags
        else:
            cooling = [val for sensor in self.cooling if (val := read(sensor)).isdigit()]
            if cooling:
                row["thermal_capped"] = any(int(val) > 0 for val in cooling)
        with self.lock:
            self.samples.append(row)

    def snapshot(self):
        cutoff = self.clock() - WINDOW
        with self.lock:
            return [row for row in self.samples if row["t"] > cutoff]
