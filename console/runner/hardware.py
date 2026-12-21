"""Hardware profile, benchmark caching, and game compatibility evaluation.

Run this module in a subprocess to probe graphics drivers (`--memory-max-mb`),
or pass `--bench` to run `couchmix-hw-bench` and persist the calibrated tiers.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import time

from runner.device_profile import load_profile

HERE = os.path.dirname(os.path.abspath(__file__))

GRAPHICS_APIS = {"gles": "OpenGL ES", "gl": "OpenGL", "vulkan": "Vulkan"}
MEMORY_RESERVE = 512 << 20
MEMORY_MAX_FALLBACK = 3584 << 20
HARDWARE_SNAPSHOT_VERSION = 1
PERFORMANCE_CAP_HEIGHT = 720
SLOW_MIN_ACTIVE_MS = 15_000.0
SLOW_MIN_ACTIVE_FRAMES = 240
SLOW_MAX_IDLE_RATIO = 0.05
SLOW_MIN_AVG_FPS = 10.0
INTERNAL_CONNECTORS = ("DSI-", "eDP-", "LVDS-")
DRM_CONNECTOR_RE = re.compile(r"^card\d+-(.+)$")

BENCH_VERSION = 1
BENCH_INNER_TIMEOUT_S = 35
BENCH_OUTER_TIMEOUT_S = 45
# Recorded Mesa stack used to calibrate the thresholds below. Bump BENCH_VERSION
# and re-anchor if a major driver/compiler update shifts board placements.
BENCH_CALIBRATION_MESA = "26.1.6-1~bpo13+1"
# Provisional until Raspberry Pi 5 calibration and a real 3D game check complete.
BENCH_THRESHOLDS_PROVISIONAL = True

# Geometric-midpoint thresholds from Phase 0 pinned calibration (512x512 GLES 3,
# 100 ms batching, SMT-aware pinned CPU 1T/4T):
#   GPU 1: Raspberry Pi 5 (pending; provisional 1->2 midpoint = 400.0 Mpix/s)
#   GPU 2: Orange Pi 5B / RK3588 (682.5 Mpix/s)    -> 2->3 midpoint = 1082.0
#   GPU 3: Orange Pi 6 / Sky1    (1716.8 Mpix/s)   -> 3->4 midpoint = 3778.0
#   GPU 4: UM780L / Radeon 780M  (8312.2 Mpix/s)
#   CPU 1: Orange Pi 5B (1835.6 1T / 7333.5 4T)    -> 1->2 = 2445.0 / 9682.0
#   CPU 2: Orange Pi 6  (3257.5 1T / 12782.0 4T)   -> 2->3 = 4059.0 / 15959.0
#   CPU 3: UM780L 7840HS (5056.5 1T / 19924.8 4T)
GPU_THRESHOLDS = (400.0, 1082.0, 3778.0)
CPU_1T_THRESHOLDS = (2445.0, 4059.0)
CPU_4T_THRESHOLDS = (9682.0, 15959.0)

BENCH_PLACES = (
    os.path.join(HERE, "couchmix-hw-bench"),
    "/opt/couchmix/lib/couchmix-hw-bench",
    os.path.expanduser("~/couchmix/lib/couchmix-hw-bench"),
    "/usr/local/lib/couchmix/couchmix-hw-bench",
)

PLATFORM_GPU_DRIVERS = frozenset((
    "panthor", "panfrost", "v3d", "msm", "msm_dpu", "etnaviv",
    "lima", "freedreno", "adreno", "powervr", "asahi", "virtio_gpu",
))
NON_GPU_DRM_DRIVERS = frozenset((
    "rknpu", "rockchip-drm", "vc4", "sun4i-drm", "meson", "imx-drm",
    "exynos", "tegra", "simpledrm", "efifb",
))
VC_THROTTLE_BITS = {
    0: "under-voltage",
    1: "frequency capped",
    2: "throttled",
    3: "soft temperature limit",
}


def memtotal_bytes(meminfo="/proc/meminfo"):
    try:
        with open(meminfo) as stream:
            for line in stream:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def auto_memory_max(total_bytes):
    if total_bytes is None:
        return MEMORY_MAX_FALLBACK
    return max(0, ((total_bytes - MEMORY_RESERVE) >> 20) << 20)


def software_gpu_allowed(environ=None):
    env = os.environ if environ is None else environ
    return (env.get("COUCHMIX_ALLOW_SOFTWARE_GPU") == "1"
            or env.get("LIBGL_ALWAYS_SOFTWARE") == "1"
            or env.get("WLR_BACKENDS") == "headless"
            or env.get("WLR_RENDERER") == "pixman")


def version_key(value):
    """Compare arbitrary-length major.minor decimal components numerically."""
    parts = (part.lstrip("0") for part in value.split("."))
    return tuple((len(part), part) for part in parts)


def _api_names(versions, separator):
    return separator.join(f"{GRAPHICS_APIS.get(api, api)} {version}"
                          for api, version in versions.items())


def classify_gpu(mpix_s):
    """Map GPU benchmark throughput (best Mpix/s) onto the integer GPU ladder."""
    return 1 + sum(1 for threshold in GPU_THRESHOLDS if mpix_s >= threshold)


def classify_cpu(score_1t, score_4t):
    """Map CPU 1T + 4T benchmark scores onto the integer CPU ladder.

    Single-thread throughput acts as a floor (`min(tier_1t, tier_4t)`) so an
    all-efficiency-core chip with high 4T cannot outrank its single-thread speed.
    """
    tier_1t = 1 + sum(1 for threshold in CPU_1T_THRESHOLDS if score_1t >= threshold)
    tier_4t = 1 + sum(1 for threshold in CPU_4T_THRESHOLDS if score_4t >= threshold)
    return min(tier_1t, tier_4t)


def classify_bench(bench_data):
    """Classify a parsed `couchmix-hw-bench` JSON dict into (gpu_tier, cpu_tier)."""
    gpu_score = float(bench_data["gpu"]["best_mpix_s"])
    cpu_1t = float(bench_data["cpu_1t"]["best_chunks_s"])
    cpu_4t = float(bench_data["cpu_4t"]["best_chunks_s"])
    return classify_gpu(gpu_score), classify_cpu(cpu_1t, cpu_4t)


def _read_text(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _read_compat(path):
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return ""
    parts = [p.decode("utf-8", errors="replace").strip() for p in raw.split(b"\x00")]
    return ",".join(p for p in parts if p)


def _driver_name(device_dir):
    try:
        return (Path(device_dir) / "driver").readlink().name
    except OSError:
        return ""


def cpu_identity(cpuinfo="/proc/cpuinfo"):
    """Hardware-only CPU identity: model name (if present) + ARM implementer:part set."""
    model = ""
    parts = set()
    try:
        text = Path(cpuinfo).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"model": "", "parts": []}
    cur_impl = None
    for line in text.splitlines():
        if not line.strip():
            cur_impl = None
            continue
        key, sep, val = line.partition(":")
        if not sep:
            continue
        k = key.strip().lower()
        v = " ".join(val.split())
        if k == "model name" and v and not model:
            model = v
        elif k == "cpu implementer" and v:
            cur_impl = v.lower()
        elif k == "cpu part" and v:
            part = v.lower()
            parts.add(f"{cur_impl}:{part}" if cur_impl else part)
    return {"model": model, "parts": sorted(parts)}


def gpu_hardware_ids(sys_root="/sys", dev_root="/dev", device=None):
    """Hardware-only GPU identifiers from sysfs (never GL_RENDERER or Mesa version).

    PCI GPUs use (vendor, device) IDs. Platform/SoC GPUs use device.json
    (board, family), DRM driver name, and sysfs modalias/compatible, filtering
    out display/NPU render nodes like rockchip-drm and RKNPU.
    """
    sys_path = Path(sys_root)
    dev_path = Path(dev_root) if dev_root is not None else None
    board = (device or {}).get("board") or ""
    family = (device or {}).get("family") or ""
    seen = set()
    gpus = []
    drm_dir = sys_path / "class/drm"
    try:
        nodes = sorted(drm_dir.glob("renderD*"))
    except OSError:
        nodes = []

    for node in nodes:
        if not re.fullmatch(r"renderD\d+", node.name):
            continue
        if dev_path is not None and not (dev_path / "dri" / node.name).exists():
            continue
        try:
            dev_dir = (node / "device").resolve(strict=True)
        except (OSError, RuntimeError):
            continue

        # Check if this render node belongs to a PCI display/3D device.
        pci_entry = None
        for cand in (dev_dir, *dev_dir.parents):
            vendor = _read_text(cand / "vendor").lower()
            dev_id = _read_text(cand / "device").lower()
            cls = _read_text(cand / "class").lower()
            if vendor and dev_id and cls.startswith("0x03"):
                pci_entry = {"subsys": "pci", "vendor": vendor, "device": dev_id}
                break
        if pci_entry is not None:
            key = ("pci", pci_entry["vendor"], pci_entry["device"])
            if key not in seen:
                seen.add(key)
                gpus.append(pci_entry)
            continue

        driver = _driver_name(dev_dir)
        if driver.lower() in NON_GPU_DRM_DRIVERS:
            continue
        modalias = _read_text(dev_dir / "modalias") or _read_compat(dev_dir / "of_node/compatible")
        entry = {
            "subsys": "platform",
            "board": board,
            "family": family,
            "driver": driver,
            "modalias": modalias,
        }
        key = ("platform", board, family, driver, modalias)
        if key not in seen:
            seen.add(key)
            gpus.append(entry)

    # Prefer known 3D platform drivers if mixed with an unrecognized non-PCI node.
    if len(gpus) > 1 and any(g.get("subsys") == "platform" and g.get("driver", "").lower() in PLATFORM_GPU_DRIVERS
                             for g in gpus):
        gpus = [g for g in gpus if g.get("subsys") == "pci"
                or g.get("driver", "").lower() in PLATFORM_GPU_DRIVERS]

    if not gpus and (board or family):
        gpus.append({"subsys": "platform", "board": board, "family": family})

    gpus.sort(key=lambda g: json.dumps(g, sort_keys=True))
    return gpus


def fingerprint_inputs(*, arch, memory_total_mb, software_gpu, online_cpus=None,
                       cpuinfo="/proc/cpuinfo", sys_root="/sys", dev_root="/dev", device=None):
    """Canonical hardware-only inputs that determine whether a cached bench is valid."""
    mem_bucket = ((memory_total_mb + 32) // 64) * 64 if memory_total_mb is not None else None
    return {
        "bench_version": BENCH_VERSION,
        "arch": arch,
        "cpu": cpu_identity(cpuinfo),
        "online_cpus": int(online_cpus if online_cpus is not None else (os.cpu_count() or 1)),
        "memory_total_mb_64": mem_bucket,
        "gpus": gpu_hardware_ids(sys_root=sys_root, dev_root=dev_root, device=device),
        "software_gpu": bool(software_gpu),
    }


def compute_fingerprint(inputs):
    raw = json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def bench_cache_path(home=None):
    base = Path(home) if home else Path(os.path.expanduser("~/couchmix"))
    return base / "meta" / "hardware-bench.json"


def load_bench_cache(path, expected_fingerprint):
    """Return validated cached bench dict if fingerprint & version match, else None."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("bench_version") != BENCH_VERSION:
        return None
    if data.get("fingerprint") != expected_fingerprint:
        return None
    if data.get("fallback") is True:
        out = dict(data)
        out["gpu_tier"] = None
        out["cpu_tier"] = None
        return out
    gpu_tier, cpu_tier = data.get("gpu_tier"), data.get("cpu_tier")
    if type(gpu_tier) is not int or gpu_tier < 1 or type(cpu_tier) is not int or cpu_tier < 1:
        return None
    return data


def save_bench_cache(path, payload):
    """Persist benchmark cache atomically (temp file + fsync + replace)."""
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    serialized = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".hardware-bench-", suffix=".tmp", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(serialized)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, dest)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def read_throttle_snapshot(*, sys_root="/sys", run=subprocess.run):
    """Read current thermal/undervoltage throttle indicators (Pi vcgencmd + Linux sysfs)."""
    vc_now, vc_since = [], []
    try:
        proc = run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=2.0)
        if proc.returncode == 0:
            match = re.search(r"throttled=(0x[0-9a-fA-F]+)", proc.stdout or "")
            if match:
                bits = int(match.group(1), 16)
                vc_now = [label for bit, label in VC_THROTTLE_BITS.items() if (bits >> bit) & 1]
                vc_since = [label for bit, label in VC_THROTTLE_BITS.items() if (bits >> (bit + 16)) & 1]
    except (OSError, ValueError, subprocess.SubprocessError):
        pass

    thermal_count = 0
    cpu_dir = Path(sys_root) / "devices/system/cpu"
    try:
        for counter in cpu_dir.glob("cpu*/thermal_throttle/*_throttle_count"):
            val = _read_text(counter)
            if val.isdigit():
                thermal_count += int(val)
    except OSError:
        pass

    return {"vc_now": vc_now, "vc_since_boot": vc_since, "thermal_count": thermal_count}


def check_throttle_delta(before, after):
    """Compare before/after throttle snapshots and list any throttle reasons observed."""
    reasons = []
    for reason in (*(before.get("vc_now") or ()), *(after.get("vc_now") or ())):
        if reason not in reasons:
            reasons.append(reason)
    before_since = set(before.get("vc_since_boot") or ())
    for reason in after.get("vc_since_boot") or ():
        if reason not in before_since and reason not in reasons:
            reasons.append(reason)
    if (after.get("thermal_count") or 0) > (before.get("thermal_count") or 0):
        if "thermal throttling" not in reasons:
            reasons.append("thermal throttling")
    return {"throttled": bool(reasons), "reasons": reasons}


def find_bench_binary(places=BENCH_PLACES):
    for candidate in places:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def run_in_process_group(cmd, *, timeout, cwd=None, env=None, new_session=True):
    """Run a command and SIGKILL it (and its group when new_session=True) on timeout."""
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=new_session,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if new_session:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
        else:
            proc.kill()
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def fallback_bench_record(fingerprint, *, arch=None, gpu_tier=None, cpu_tier=None, reason="skipped"):
    """Persistable fallback cache record when benchmarking is unavailable or skipped.

    Tiers default to None (unmeasured) so skipping does not trigger false
    below_min/below_best warnings; launch env still defaults None to tier 1.
    """
    return {
        "bench_version": BENCH_VERSION,
        "calibration_mesa": BENCH_CALIBRATION_MESA,
        "provisional_thresholds": BENCH_THRESHOLDS_PROVISIONAL,
        "fingerprint": fingerprint,
        "gpu_tier": int(gpu_tier) if gpu_tier is not None else None,
        "cpu_tier": int(cpu_tier) if cpu_tier is not None else None,
        "stable": False,
        "unstable_reasons": [str(reason)] if reason else [],
        "throttled": False,
        "throttle_reasons": [],
        "degraded": True,
        "fallback": True,
        **({"arch": arch} if arch else {}),
        "measured_at": int(time.time()),
    }


def benchmark(*, allow_software=False, home=None, cache_path=None, bench_bin=None,
              accept_degraded=False, save=True, quick=False, extra_args=(),
              sys_root="/sys", dev_root="/dev", cpuinfo="/proc/cpuinfo",
              meminfo="/proc/meminfo", device=None, run=subprocess.run,
              throttle_reader=None):
    """Run `couchmix-hw-bench`, classify tiers, check throttling, and optionally cache."""
    binary = bench_bin or find_bench_binary()
    if not binary:
        return {"ok": False, "error": "couchmix-hw-bench binary not found"}

    dev_profile = device if device is not None else load_profile()
    arch = dev_profile["arch"]
    total = memtotal_bytes(meminfo)
    total_mb = total >> 20 if total is not None else None

    read_throttle = throttle_reader or (lambda: read_throttle_snapshot(sys_root=sys_root, run=run))
    before = read_throttle()

    cmd = [binary, "--strict"]
    if allow_software:
        cmd.append("--allow-software")
    if quick:
        cmd.append("--quick")
    cmd.extend(extra_args)

    try:
        if run is subprocess.run:
            # Stay in the caller's process group when already running as a
            # session/group leader (e.g. spawned by supervisor's run_in_process_group)
            # so an outer killpg terminates both wrapper and couchmix-hw-bench.
            proc = run_in_process_group(
                cmd,
                timeout=BENCH_INNER_TIMEOUT_S,
                new_session=(os.getpid() != os.getpgrp()),
            )
        else:
            proc = run(cmd, capture_output=True, text=True, errors="replace", timeout=BENCH_INNER_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": f"benchmark execution failed: {exc}"}

    after = read_throttle()
    throttle = check_throttle_delta(before, after)

    # Exit 0 = stable, exit 3 = ran cleanly but stability gate tripped.
    if proc.returncode not in (0, 3):
        detail = (proc.stderr or proc.stdout or "").strip() or f"exit status {proc.returncode}"
        return {"ok": False, "error": detail}

    try:
        data = json.loads(proc.stdout)
        gpu_tier, cpu_tier = classify_bench(data)
    except (ValueError, KeyError, TypeError) as exc:
        return {"ok": False, "error": f"invalid benchmark output: {exc}"}

    software_gpu = bool((data.get("gpu") or {}).get("software"))
    fp_inputs = fingerprint_inputs(
        arch=arch,
        memory_total_mb=total_mb,
        software_gpu=software_gpu,
        online_cpus=data.get("online_cpus"),
        cpuinfo=cpuinfo,
        sys_root=sys_root,
        dev_root=dev_root,
        device=dev_profile,
    )
    fp = compute_fingerprint(fp_inputs)

    stable = bool(data.get("stable"))
    unstable_reasons = [str(r) for r in (data.get("unstable_reasons") or []) if r]
    degraded = (not stable) or throttle["throttled"]

    record = {
        "bench_version": BENCH_VERSION,
        "calibration_mesa": BENCH_CALIBRATION_MESA,
        "provisional_thresholds": BENCH_THRESHOLDS_PROVISIONAL,
        "fingerprint": fp,
        "fingerprint_inputs": fp_inputs,
        "gpu_tier": gpu_tier,
        "cpu_tier": cpu_tier,
        "stable": stable,
        "unstable_reasons": unstable_reasons,
        "throttled": throttle["throttled"],
        "throttle_reasons": throttle["reasons"],
        "degraded": degraded,
        "drm_render_node": (data.get("gpu") or {}).get("drm_render_node"),
        "bench": data,
        "measured_at": int(time.time()),
    }

    dest = Path(cache_path) if cache_path is not None else bench_cache_path(home)
    saved = False
    save_error = None
    if save and (not degraded or accept_degraded):
        try:
            save_bench_cache(dest, record)
            saved = True
        except OSError as exc:
            save_error = f"could not save benchmark cache: {exc}"

    out = {"ok": True, "saved": saved, "cache_path": str(dest), **record}
    if save_error:
        out["save_error"] = save_error
    return out


def evaluate(requirements, profile):
    """Evaluate a parsed game hardware declaration against the console profile.

    Returns one of five statuses:
      - "incompatible": hard memory/graphics requirement failed (refuse install/launch)
      - "below_min":    soft gpu_tier.min or cpu_tier.min not met (warn, allow play)
      - "below_best":   meets min, below gpu_tier.best or cpu_tier.best (scaling note)
      - "compatible":   meets all declared requirements
      - "unknown":      requirements omitted or empty {} (hard checks still passed)
    Unknown graphics after probe failure (profile["graphics"] is None) abstain.
    """
    base = {"status": "compatible", "reason": None, "detail": None, "warnings": []}
    if profile is None:
        return base
    req = requirements or {}
    memory = profile.get("memory_max_mb")
    total = profile.get("memory_total_mb")
    if total is not None and total < 512:
        return {**base, "status": "incompatible", "reason": "hardware_memory",
                "detail": f"Games need at least 512 MiB of system memory. This console has {total} MiB."}
    if memory == 0:
        return {**base, "status": "incompatible", "reason": "hardware_memory",
                "detail": "This console has no memory available for games."}

    needed = req.get("graphics")
    graphics = profile.get("graphics")
    if needed and graphics is not None:
        if not any(api in GRAPHICS_APIS and api in graphics
                   and version_key(graphics[api]) >= version_key(version)
                   for api, version in needed.items()):
            available = (f"This console supports {_api_names(graphics, ', ')}." if graphics
                         else "This console has no supported graphics API.")
            return {**base, "status": "incompatible", "reason": "hardware_graphics",
                    "detail": f"Needs {_api_names(needed, ' or ')}. {available}"}
    required_memory = req.get("memory_mb")
    if required_memory is not None and memory is not None and required_memory > memory:
        return {**base, "status": "incompatible", "reason": "hardware_memory",
                "detail": f"Needs {required_memory:,} MiB of memory. This console has {memory:,} MiB for games."}

    if not req:
        return {**base, "status": "unknown", "detail": "Hardware requirements not specified."}

    console_gpu = profile.get("gpu_tier")
    console_cpu = profile.get("cpu_tier")
    gpu_req = req.get("gpu_tier") or {}
    cpu_req = req.get("cpu_tier") or {}

    gpu_below_min = (
        type(console_gpu) is int and type(gpu_req.get("min")) is int
        and console_gpu < gpu_req["min"]
    )
    cpu_below_min = (
        type(console_cpu) is int and type(cpu_req.get("min")) is int
        and console_cpu < cpu_req["min"]
    )
    if gpu_below_min or cpu_below_min:
        if gpu_below_min and cpu_below_min:
            msg = "Needs a faster graphics chip and processor — may run slowly on this console."
        elif gpu_below_min:
            msg = "Needs a faster graphics chip — may run slowly on this console."
        else:
            msg = "Needs a faster processor — may run slowly on this console."
        return {**base, "status": "below_min", "warnings": [msg]}

    gpu_below_best = (
        type(console_gpu) is int and type(gpu_req.get("best")) is int
        and console_gpu < gpu_req["best"]
    )
    cpu_below_best = (
        type(console_cpu) is int and type(cpu_req.get("best")) is int
        and console_cpu < cpu_req["best"]
    )
    if gpu_below_best or cpu_below_best:
        if gpu_below_best and cpu_below_best:
            msg = "Runs with reduced settings on this console; best with a faster graphics chip and processor."
        elif gpu_below_best:
            msg = "Runs with reduced settings on this console; best with a faster graphics chip."
        else:
            msg = "Runs with reduced settings on this console; best with a faster processor."
        return {**base, "status": "below_best", "warnings": [msg]}

    return base


def _is_internal_connector(name):
    return isinstance(name, str) and name.startswith(INTERNAL_CONNECTORS)


def resolve_form_factor(device_profile, *, drm_root="/sys/class/drm", environ=None,
                        run=subprocess.run):
    """Resolve the active launch form factor: 'handheld' or 'tv'.

    Returns 'handheld' when the board's profile is 'handheld' and the active
    output is an internal panel (DSI-/eDP-/LVDS-), or when no compositor or
    DRM connectors can be read on a handheld board. A docked handheld
    outputting to HDMI/DP reports 'tv'; TV consoles always report 'tv'.
    """
    if not isinstance(device_profile, dict) or device_profile.get("form_factor") != "handheld":
        return "tv"

    env = os.environ if environ is None else environ
    if env.get("WAYLAND_DISPLAY") and run is not None:
        try:
            proc = run(["wlr-randr", "--json"], capture_output=True, text=True,
                       timeout=1.5, env=env)
            if proc.returncode == 0 and proc.stdout:
                outputs = json.loads(proc.stdout)
                if isinstance(outputs, list):
                    enabled_internal = False
                    enabled_external = False
                    for item in outputs:
                        if not isinstance(item, dict) or not item.get("enabled"):
                            continue
                        name = item.get("name")
                        if not isinstance(name, str) or not name:
                            continue
                        if name.lower().startswith(("headless-", "writeback-")):
                            continue
                        if _is_internal_connector(name):
                            enabled_internal = True
                        else:
                            enabled_external = True
                    if enabled_external:
                        return "tv"
                    if enabled_internal:
                        return "handheld"
        except (OSError, subprocess.SubprocessError, ValueError, TypeError):
            pass

    if drm_root:
        try:
            entries = sorted(os.listdir(drm_root))
        except OSError:
            entries = []
        enabled_internal = False
        enabled_external = False
        connected_internal = False
        connected_external = False
        for entry in entries:
            m = DRM_CONNECTOR_RE.match(entry)
            if not m:
                continue
            conn = m.group(1)
            if conn.lower().startswith("writeback"):
                continue
            base_dir = os.path.join(drm_root, entry)
            try:
                status = Path(base_dir, "status").read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if status != "connected":
                continue
            internal = _is_internal_connector(conn)
            if internal:
                connected_internal = True
            else:
                connected_external = True
            try:
                en = Path(base_dir, "enabled").read_text(encoding="utf-8").strip()
            except OSError:
                en = ""
            if en == "enabled":
                if internal:
                    enabled_internal = True
                else:
                    enabled_external = True
        if enabled_external:
            return "tv"
        if enabled_internal:
            return "handheld"
        if connected_external:
            return "tv"
        if connected_internal:
            return "handheld"

    return "handheld"


def game_snapshot(profile, *, memory_max_bytes=None, vram_budget_bytes=0,
                  form_factor="tv", mode="default"):
    """Build the immutable /run/couchmix/hardware.json contract for a launched game.

    Exposes only stable v1 capability fields — never raw benchmark scores,
    renderer/CPU model strings, hardware fingerprints, or memory.unified.
    """
    prof = profile if isinstance(profile, dict) else {}
    details = prof.get("details") if isinstance(prof.get("details"), dict) else {}

    raw_gpu = prof.get("gpu_tier")
    raw_cpu = prof.get("cpu_tier")
    gpu_tier = raw_gpu if type(raw_gpu) is int and raw_gpu >= 1 else 1
    cpu_tier = raw_cpu if type(raw_cpu) is int and raw_cpu >= 1 else 1

    raw_total = prof.get("memory_total_mb")
    total_mb = raw_total if type(raw_total) is int and raw_total >= 0 else None
    if type(memory_max_bytes) is int and memory_max_bytes >= 0:
        game_max_mb = memory_max_bytes >> 20
    else:
        raw_max = prof.get("memory_max_mb")
        game_max_mb = raw_max if type(raw_max) is int and raw_max >= 0 else 0
    if type(vram_budget_bytes) is int and vram_budget_bytes > 0:
        vram_budget_mb = vram_budget_bytes >> 20
    else:
        vram_budget_mb = None

    arch = prof.get("arch")
    if not isinstance(arch, str) or not arch:
        arch = load_profile()["arch"]
    cores = details.get("cpu_cores")
    if type(cores) is not int or cores < 1:
        cores = os.cpu_count() or 1

    preferred = prof.get("preferred_graphics")
    if preferred not in ("gles", "vulkan"):
        preferred = "gles"
    raw_apis = prof.get("graphics") if isinstance(prof.get("graphics"), dict) else {}
    apis = {
        k: v for k, v in sorted(raw_apis.items())
        if isinstance(k, str) and re.fullmatch(r"[a-z][a-z0-9_]*", k)
        and isinstance(v, str) and re.fullmatch(r"[0-9]+\.[0-9]+", v)
    }
    max_tex = details.get("max_texture_size")
    max_texture_size = max_tex if type(max_tex) is int and max_tex > 0 else None

    return {
        "version": HARDWARE_SNAPSHOT_VERSION,
        "gpu_tier": gpu_tier,
        "cpu_tier": cpu_tier,
        "memory": {
            "total_mb": total_mb,
            "game_max_mb": game_max_mb,
            "vram_budget_mb": vram_budget_mb,
        },
        "cpu": {
            "arch": arch,
            "cores": cores,
        },
        "graphics": {
            "preferred": preferred,
            "apis": apis,
            "max_texture_size": max_texture_size,
        },
        "form_factor": "handheld" if form_factor == "handheld" else "tv",
        "mode": "performance" if mode == "performance" else "default",
    }


def is_slow_session(summary):
    """Classify one wlproxy frame-interval summary as genuinely slow or stuttering.

    Designed so locked 30 fps games, 60 fps games on 120 Hz panels, steady
    30/60 transitions, short runs, and dirty-repaint card games are never flagged.
    """
    if not isinstance(summary, dict):
        return False
    active_frames = summary.get("active_frames")
    idle_intervals = summary.get("idle_intervals")
    active_ms = summary.get("active_ms")
    dt = summary.get("dt_buckets")
    jitter = summary.get("jitter_buckets")
    if (type(active_frames) is not int or active_frames < SLOW_MIN_ACTIVE_FRAMES
            or type(idle_intervals) is not int or idle_intervals < 0
            or isinstance(active_ms, bool) or not isinstance(active_ms, (int, float))
            or active_ms < SLOW_MIN_ACTIVE_MS
            or not isinstance(dt, list) or len(dt) < 9
            or not isinstance(jitter, list) or len(jitter) < 8):
        return False
    if any(type(v) is not int or v < 0 for v in (*dt[:9], *jitter[:8])):
        return False

    # Dirty-repaint / turn-based games submit bursts separated by >200 ms idle gaps.
    if idle_intervals / active_frames >= SLOW_MAX_IDLE_RATIO:
        return False
    avg_fps = active_frames / (active_ms / 1000.0)
    if avg_fps < SLOW_MIN_AVG_FPS:
        return False

    # Signature A: sustained sub-30 fps (>= 36 ms) or sub-20 fps (>= 50 ms) frames
    # paired with real frame-to-frame timing variance (>= 4 ms consecutive delta >= 15%).
    # Requiring timing variance prevents false positives on intentionally locked
    # 20/24/25/30 fps games, 50 Hz PAL half-rate games, steady 12 fps sprite games,
    # and 60 fps gameplay with steady 15 fps menus.
    total_jitter = sum(jitter[:8])
    if total_jitter <= 0:
        return False
    med_jitter_frac = sum(jitter[2:8]) / total_jitter
    sub30_frac = (dt[6] + dt[7] + dt[8]) / active_frames
    sub20_frac = (dt[7] + dt[8]) / active_frames
    if med_jitter_frac >= 0.15 and (sub30_frac >= 0.35 or sub20_frac >= 0.25):
        return True

    # Signature B: frame-by-frame pacing judder (>= 8 ms consecutive delta >= 15%)
    # paired with frequent missed-60 frames (>= 18 ms >= 25%).
    high_jitter_frac = sum(jitter[4:8]) / total_jitter
    missed_60_frac = sum(dt[3:9]) / active_frames
    if high_jitter_frac >= 0.15 and missed_60_frac >= 0.25:
        return True
    return False


def suggest_performance_mode(history, *, current_release_id=None):
    """Whether the latest qualifying non-performance run for this release was slow."""
    if not history:
        return False
    for row in history:
        if not isinstance(row, dict) or row.get("performance_mode"):
            continue
        if current_release_id is not None and str(row.get("release_id") or "") != str(current_release_id):
            continue
        summary = row.get("summary")
        if not isinstance(summary, dict):
            continue
        af = summary.get("active_frames")
        ams = summary.get("active_ms")
        if (type(af) is int and af >= SLOW_MIN_ACTIVE_FRAMES
                and not isinstance(ams, bool) and isinstance(ams, (int, float))
                and ams >= SLOW_MIN_ACTIVE_MS):
            return is_slow_session(summary)
    return False


def probe(allow_software=False, memory_max_mb=None, *, home=None, cache_path=None,
          sys_root="/sys", dev_root="/dev", cpuinfo="/proc/cpuinfo",
          meminfo="/proc/meminfo", device=None):
    from runner import graphics_probe

    total = memtotal_bytes(meminfo)
    total_mb = total >> 20 if total is not None else None
    if memory_max_mb is None:
        memory_max_mb = auto_memory_max(total) >> 20
    errors = {}
    devices = graphics_probe.detect(allow_software, errors=errors)
    graphics = {api: item.version for api, item in devices.items()}
    gl = devices.get("gles") or devices.get("gl")
    vk = devices.get("vulkan")
    hardware_vk = vk.name if vk and not vk.software else ""
    dev_profile = device if device is not None else load_profile()
    arch = dev_profile["arch"]
    software_gpu = any(item.software for item in devices.values())

    fp_inputs = fingerprint_inputs(
        arch=arch,
        memory_total_mb=total_mb,
        software_gpu=software_gpu,
        cpuinfo=cpuinfo,
        sys_root=sys_root,
        dev_root=dev_root,
        device=dev_profile,
    )
    fp = compute_fingerprint(fp_inputs)

    bench_needed = False
    bench_throttled = False
    bench_degraded = False
    bench_fallback = False
    gles_ok = version_key(graphics.get("gles", "0.0")) >= version_key("3.0")
    if software_gpu or not gles_ok:
        gpu_tier = 1
        cpu_tier = 1
    else:
        dest = Path(cache_path) if cache_path is not None else bench_cache_path(home)
        cached = load_bench_cache(dest, fp)
        if cached is not None:
            gpu_tier = cached["gpu_tier"]
            cpu_tier = cached["cpu_tier"]
            bench_throttled = bool(cached.get("throttled"))
            bench_degraded = bool(cached.get("degraded"))
            bench_fallback = bool(cached.get("fallback"))
        else:
            gpu_tier = None
            cpu_tier = None
            bench_needed = True

    details = {
        "gl_renderer": gl.name if gl else None,
        "max_texture_size": gl.max_texture if gl else None,
        "vulkan_device": vk.name if vk else None,
        "cpu_model": fp_inputs["cpu"].get("model") or None,
        "cpu_cores": fp_inputs.get("online_cpus"),
    }
    if "vulkan" in errors:
        details["vulkan_error"] = errors["vulkan"]
    return {
        "arch": arch,
        "memory_total_mb": total_mb,
        "memory_max_mb": memory_max_mb,
        "graphics": graphics,
        "preferred_graphics": "vulkan" if hardware_vk and "v3d" not in hardware_vk.lower() else "gles",
        "gpu_tier": gpu_tier,
        "cpu_tier": cpu_tier,
        "bench_needed": bench_needed,
        "bench_throttled": bench_throttled,
        "bench_degraded": bench_degraded,
        "bench_fallback": bench_fallback,
        "bench_fingerprint": fp,
        "software_gpu": software_gpu,
        "details": details,
    }


if __name__ == "__main__":
    from runner import jail

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-software", action="store_true")
    parser.add_argument("--memory-max-mb", type=int)
    parser.add_argument("--home", help="Couchmix data directory containing meta/hardware-bench.json")
    parser.add_argument("--bench", action="store_true", help="run couchmix-hw-bench and update cached tiers")
    parser.add_argument("--accept-degraded", action="store_true",
                        help="save cache even if stability or throttle guard tripped")
    parser.add_argument("--quick", action="store_true", help="pass --quick to couchmix-hw-bench")
    args = parser.parse_args()
    allow_sw = args.allow_software or software_gpu_allowed()
    # Match the game jail's MSM VM_BIND workaround so the short-lived probe
    # tests the same Vulkan submit path jailed games use.
    jail.install_msm_novmbind_seccomp()
    if args.bench:
        result = benchmark(
            allow_software=allow_sw,
            home=args.home,
            accept_degraded=args.accept_degraded,
            quick=args.quick,
        )
        print(json.dumps(result))
        raise SystemExit(0 if result.get("ok") else 1)
    print(json.dumps(probe(allow_sw, args.memory_max_mb, home=args.home)))
