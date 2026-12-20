"""Classify console hardware from sysfs and optional evidence from the runner.

PCI and DRM nodes identify the driver and port attached to each TV. Only the
explicit on-console check loads graphics drivers, in a runner subprocess.
"""

import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys


SUPPORTED = {"0x1002": {"amdgpu"}, "0x8086": {"i915", "xe"}}
EFI_OS_INDICATIONS_SUPPORTED = (
    "firmware/efi/efivars/OsIndicationsSupported-8be4df61-93ca-11d2-aa0d-00e098032b8c"
)
EFI_OS_INDICATIONS_BOOT_TO_FW_UI = 1


def can_firmware_setup(sys_root="/sys"):
    """True when UEFI firmware advertises OsIndications reboot-to-setup support."""
    try:
        data = (Path(sys_root) / EFI_OS_INDICATIONS_SUPPORTED).read_bytes()
    except OSError:
        return False
    return len(data) >= 12 and bool(int.from_bytes(data[4:12], "little") & EFI_OS_INDICATIONS_BOOT_TO_FW_UI)


def runner_probe(console_dir, run=subprocess.run, *, home=None):
    try:
        if not console_dir or not (Path(console_dir) / "runner/hardware.py").is_file():
            return None
        directory = Path(console_dir).resolve(strict=True)
        cmd = [sys.executable, "-P", "-m", "runner.hardware"]
        if home:
            cmd.extend(["--home", str(home)])
        result = run(cmd,
                     env={**os.environ, "PYTHONPATH": str(directory)},
                     capture_output=True, text=True, errors="replace", timeout=8)
        if result.returncode or not result.stdout:
            return None
        probe = json.loads(result.stdout)
        return probe if isinstance(probe, dict) and isinstance(probe.get("graphics"), dict) else None
    except (OSError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError):
        return None


def runner_bench(console_dir, run=subprocess.run, *, home=None, accept_degraded=False):
    try:
        if not console_dir or not (Path(console_dir) / "runner/hardware.py").is_file():
            return {"ok": False, "error": "runner hardware module unavailable"}
        directory = Path(console_dir).resolve(strict=True)
        cmd = [sys.executable, "-P", "-m", "runner.hardware", "--bench"]
        if home:
            cmd.extend(["--home", str(home)])
        if accept_degraded:
            cmd.append("--accept-degraded")
        env = {**os.environ, "PYTHONPATH": str(directory)}
        if run is subprocess.run:
            proc = subprocess.Popen(
                cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, errors="replace", start_new_session=True,
            )
            try:
                stdout, stderr = proc.communicate(timeout=45)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    proc.kill()
                try:
                    proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
                return {"ok": False, "error": "benchmark timed out after 45s"}
            result = subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
        else:
            result = run(cmd, env=env, capture_output=True, text=True, errors="replace", timeout=45)
        if not result.stdout:
            return {"ok": False, "error": (result.stderr or f"exit status {result.returncode}").strip()}
        data = json.loads(result.stdout)
        return data if isinstance(data, dict) else {"ok": False, "error": "invalid benchmark output"}
    except (OSError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": str(exc)}


def read(path):
    try:
        return path.read_text(errors="replace").strip()
    except OSError:
        return ""


def driver_name(device):
    try:
        return (device / "driver").readlink().name
    except OSError:
        return None


def _paths(directory, pattern):
    try:
        return sorted(directory.glob(pattern))
    except OSError:
        return []


def _device_path(link):
    try:
        return link.resolve(strict=True)
    except (OSError, RuntimeError):  # disappeared, inaccessible, or a symlink loop
        return None


def _graphics(sys_root, dev_root):
    drm = sys_root / "class/drm"
    devices = {}
    for pci in _paths(sys_root / "bus/pci/devices", "*"):
        if not read(pci / "class").startswith("0x03"):
            continue
        device = _device_path(pci)
        if device:
            devices[device] = {"pci": pci.name, "vendor": read(pci / "vendor"),
                               "device": read(pci / "device"), "driver": driver_name(pci),
                               "cards": [], "render_nodes": [], "connected": []}
    # A platform framebuffer can drive the display even if an unbound PCI GPU
    # is present. Virtio DRM nodes can belong to a child of the PCI function.
    for node in _paths(drm, "*"):
        if not re.fullmatch(r"(?:card|renderD)\d+", node.name):
            continue
        device = _device_path(node / "device")
        if device is None:
            continue
        gpu = next((devices[p] for p in (device, *device.parents) if p in devices), None)
        if gpu is None:
            gpu = devices.setdefault(device, {"pci": None, "vendor": None, "device": None,
                                              "driver": driver_name(device), "cards": [],
                                              "render_nodes": [], "connected": []})
        if node.name.startswith("renderD"):
            if os.path.exists(dev_root / "dri" / node.name):
                gpu["render_nodes"].append(node.name)
        else:
            gpu["cards"].append(node.name)
            gpu["connected"].extend(p.parent.name for p in _paths(drm, node.name + "-*/status")
                                    if read(p) == "connected")
    return list(devices.values())


def classify(profile, *, sys_root="/sys", dev_root="/dev", run_root="/run"):
    """Inventory attached GPUs and explain unusable TV ports. On SoCs the scanout
    controller (vc4, Rockchip VOP) is usually separate from the render device."""
    sys_root, dev_root = Path(sys_root), Path(dev_root)
    gpus = _graphics(sys_root, dev_root)
    attached = [g for g in gpus if g["connected"]]
    supported = [g for g in gpus if g["render_nodes"] and
                 (g["driver"] in SUPPORTED.get(g["vendor"], ()) or
                  (not g["pci"] and g["driver"] in ("v3d", "panthor", "panfrost", "msm", "msm_dpu")))]
    pci = [g for g in gpus if g["pci"]]
    warnings = []
    if any(g["vendor"] == "0x10de" for g in attached) or (pci and all(g["vendor"] == "0x10de" for g in pci)):
        warnings.append({"code": "nvidia_unsupported", "summary": "NVIDIA graphics are unsupported.",
                         "action": "Connect the TV to the integrated AMD or Intel graphics port."})
    elif any(g["driver"] == "radeon" for g in (attached or pci)):
        warnings.append({"code": "legacy_amd_radeon", "summary": "This GPU uses the legacy radeon driver.",
                         "action": "Use a GPU supported by amdgpu or Intel graphics."})
    elif not supported or any(g["pci"] and g not in supported for g in attached):
        warnings.append({"code": "no_hardware_gpu", "summary": "No supported renderer for this display.",
                         "action": "Check the GPU driver, render device and firmware."})
    efi = sys_root / "firmware/efi"
    if profile["boot"]["backend"] == "uefi-grub" and (not efi.is_dir() or read(efi / "fw_platform_size") == "32"):
        warnings.append({"code": "not_uefi", "summary": "64-bit UEFI boot is required.",
                         "action": "Start the boot drive in UEFI mode."})
    if profile["family"] == "sky1" and not (sys_root / "firmware/acpi/tables/DSDT").is_file():
        warnings.append({"code": "no_acpi", "summary": "Sky1 ACPI tables are missing.",
                         "action": "In UEFI setup, set System Table Selection to ACPI and reboot."})
    fw_err = read(Path(run_root) / "couchmix-firmware-error")
    if fw_err:
        warnings.append({"code": "device_firmware_missing",
                         "summary": "Device firmware extraction failed on boot.",
                         "action": fw_err[:200]})
    return {"gpus": gpus, "warnings": warnings}


def snapshot(profile, model, has_throttle_sensor, *, sys_root="/sys", dev_root="/dev", run_root="/run"):
    graphics = classify(profile, sys_root=sys_root, dev_root=dev_root, run_root=run_root)
    return {key: profile[key] for key in ("board", "family", "arch", "form_factor", "audio", "display")} | {
        "model": model, "install_method": profile["install"]["method"],
        "input": {"builtin_pad": profile["input"]["builtin_pad"]},
        "power": {**profile["power"],
                  "power_button_names": profile["input"]["power_button_names"],
                  "can_firmware_setup": can_firmware_setup(sys_root)},
        "diagnostics": {"has_throttle_sensor": has_throttle_sensor},
        "gpus": graphics["gpus"], "hardware_warnings": graphics["warnings"],
    }
