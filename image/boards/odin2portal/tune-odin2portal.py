#!/usr/bin/python3 -I
"""Apply verified runtime GPU and IRQ tuning for the AYN Odin 2 Portal (SM8550).

Idempotent boot-time helper run after device firmware and Qualcomm DSPs start:
  - Tunes Adreno 740 GPU devfreq (10 ms polling, upthreshold 25,
    downdifferential 10, 250 ms GMU autosuspend) to cut 120 Hz variable-load
    frame misses while still scaling down to 220 MHz and suspending at idle.
  - Spreads high-frequency IRQs (Adreno gpu-irq, builtin gamepad UART, ADSP
    audio IPCC / SoundWire / speaker-amp I2C) off CPU 0 onto dedicated cores.

Logs every applied target and exits non-zero with diagnostics on stderr if any
required sysfs, debugfs, or IRQ affinity write fails.
"""

import argparse
from pathlib import Path
import sys

# Map /proc/interrupts handler token -> target CPU index on SM8550:
#   CPU 0: little A510 (thermal / pwm-fan / misc housekeeping)
#   CPU 2: little A510 (builtin gamepad UART + ADSP audio IPCC/SoundWire/amp I2C)
#   CPU 5: big A715    (Adreno 740 GPU completion IRQ, isolated from Wi-Fi ce2 on CPU 6)
IRQ_AFFINITY = {
    "gpu-irq": "5",
    "qcom_geni_serial_uart2": "2",
    "ipcc_0": "2",
    "soundwire": "2",
    "988000.i2c": "2",
}

# SoundWire masters probe asynchronously after qcom_q6v5_pas boots ADSP; a udev
# rule re-runs --irqs-only once controlC0 attaches, so absence during early boot
# is non-fatal.
LATE_PROBE_IRQS = frozenset({"soundwire"})


def _write(path: Path, value: str, errors: list[str]) -> bool:
    if not path.exists():
        errors.append(f"{path}: missing")
        return False
    try:
        path.write_text(value, encoding="ascii")
        return True
    except OSError as exc:
        errors.append(f"{path}: {exc}")
        return False


def _find_gpu_devfreq_debugfs(sys_root: Path) -> Path | None:
    """Locate the msm/adreno DRI devfreq debugfs directory without hardcoding dri/0."""
    for candidate in sorted((sys_root / "kernel/debug/dri").glob("*/devfreq")):
        if (candidate / "upthreshold").exists():
            return candidate
    return None


def tune_gpu(sys_root: Path = Path("/sys")) -> tuple[dict[str, bool], list[str]]:
    """Tune Adreno 740 devfreq polling/thresholds and GMU autosuspend."""
    errors: list[str] = []
    df = sys_root / "class/devfreq/3d00000.gpu"
    pm = sys_root / "devices/platform/soc@0/3d00000.gpu/power"
    dbg = _find_gpu_devfreq_debugfs(sys_root)

    status = {
        "polling_interval": _write(df / "polling_interval", "10\n", errors),
        "autosuspend_delay_ms": _write(pm / "autosuspend_delay_ms", "250\n", errors),
    }
    if dbg is None:
        errors.append(f"{sys_root / 'kernel/debug/dri'}: no */devfreq/upthreshold found")
        status["upthreshold"] = False
        status["downdifferential"] = False
    else:
        status["upthreshold"] = _write(dbg / "upthreshold", "25\n", errors)
        status["downdifferential"] = _write(dbg / "downdifferential", "10\n", errors)
    return status, errors


def parse_irq_map(interrupts_text: str) -> dict[str, list[str]]:
    """Map handler names from /proc/interrupts to lists of numeric Linux IRQ IDs."""
    by_name: dict[str, list[str]] = {}
    lines = interrupts_text.splitlines()
    if not lines:
        return by_name
    ncpus = len(lines[0].split())
    if ncpus <= 0:
        return by_name
    for line in lines[1:]:
        if ":" not in line:
            continue
        irq_str, rest = line.split(":", 1)
        irq_str = irq_str.strip()
        if not irq_str.isdigit():
            continue
        fields = rest.split()
        if len(fields) <= ncpus:
            continue
        desc = " ".join(fields[ncpus:])
        tokens = {t.strip(",") for t in desc.split()}
        for name in IRQ_AFFINITY:
            if name in tokens or desc.endswith(name):
                by_name.setdefault(name, []).append(irq_str)
    return by_name


def tune_irqs(proc_root: Path = Path("/proc"), *, require_late: bool = False) -> tuple[dict[str, str], list[str]]:
    """Pin hot SM8550 IRQs off CPU 0 onto dedicated cores."""
    errors: list[str] = []
    interrupts_path = proc_root / "interrupts"
    try:
        text = interrupts_path.read_text(encoding="ascii", errors="replace")
    except OSError as exc:
        return {}, [f"{interrupts_path}: {exc}"]

    irq_map = parse_irq_map(text)
    applied: dict[str, str] = {}
    for name, target_cpu in IRQ_AFFINITY.items():
        irqs = irq_map.get(name, ())
        if not irqs:
            if require_late or name not in LATE_PROBE_IRQS:
                errors.append(f"IRQ handler '{name}' not found in {interrupts_path}")
            continue
        for irq in irqs:
            if _write(proc_root / "irq" / irq / "smp_affinity_list", target_cpu + "\n", errors):
                applied[f"{name}:{irq}"] = target_cpu
    return applied, errors


def main(argv=None, *, sys_root: Path = Path("/sys"), proc_root: Path = Path("/proc")) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--irqs-only", action="store_true", help="only re-apply IRQ affinity pinning")
    args = parser.parse_args(argv)

    errors: list[str] = []
    if not args.irqs_only:
        gpu_ok, gpu_errs = tune_gpu(sys_root)
        errors.extend(gpu_errs)
        ok_keys = [k for k, v in gpu_ok.items() if v]
        if ok_keys:
            print(f"couchmix-odin2portal-tune: gpu applied ({', '.join(ok_keys)})")

    irqs, irq_errs = tune_irqs(proc_root, require_late=args.irqs_only)
    errors.extend(irq_errs)
    if irqs:
        summary = ", ".join(f"{k}->cpu{v}" for k, v in irqs.items())
        print(f"couchmix-odin2portal-tune: irqs pinned ({summary})")

    for err in errors:
        print(f"couchmix-odin2portal-tune: error: {err}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
