"""On-console diagnostics for the TV session, graphics, networking and controllers."""

import argparse
import json
from pathlib import Path
import re
import subprocess

from . import hardware, info, sound
from .device import load_profile


def command(args, timeout=5):
    """Keep child output out of the JSON stream, including driver messages."""
    try:
        result = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    output = result.stdout if not result.returncode else result.stderr or result.stdout
    return result.returncode == 0, output.strip()


def firmware_package(blob):
    # Debian ships these USB Bluetooth patches separately from Broadcom Wi-Fi.
    if blob in ("brcm/BCM-0a5c-6410.hcd", "brcm/BCM-0bb4-0306.hcd"):
        return "firmware-misc-nonfree"
    if blob.startswith("brcm/") and blob.endswith(".hcd"):
        return "check the Bluetooth adapter vendor for this firmware"
    for prefix, package in (("arm/mali/", "misc-nonfree"), ("i915/", "intel-graphics"), ("xe/", "intel-graphics"),
                            ("amdgpu/", "amd-graphics"), ("intel/sof", "sof-signed"),
                            ("intel/ibt", "iwlwifi"), ("intel/iwlwifi/", "iwlwifi"), ("iwlwifi-", "iwlwifi"),
                            ("mediatek/", "mediatek"), ("rtl", "realtek"), ("rtw", "realtek"),
                            ("ath", "atheros"), ("htc_", "atheros"), ("qca/", "atheros"), ("qcom/", "qcom-soc"),
                            ("brcm/", "brcm80211")):
        if blob.startswith(prefix):
            return "firmware-" + package
    return "check the device driver's Debian firmware package"


def firmware_checks(run, add):
    ok, log = run(["journalctl", "-k", "-b", "--no-pager", "-o", "cat"])
    if not ok or not log or log.startswith("-- No entries --"):
        ok, log = run(["dmesg"])
    if not ok:
        add("WARN", "Kernel firmware log unavailable", "Read the current boot's kernel journal with system access.")
    else:
        missing = sorted(set(re.findall(r"Direct firmware load for (\S+) failed", log)))
        if missing:
            for blob in missing:
                add("WARN", "Missing firmware", f"{blob} ({firmware_package(blob)})")
        else:
            add("PASS", "Kernel log has no missing firmware requests")


def network_checks(sys_root, check, add):
    interfaces = []
    wifi = False
    for iface in sorted((sys_root / "class/net").glob("*")):
        wireless = (iface / "wireless").exists() or (iface / "phy80211").exists()
        if wireless or ((iface / "device").exists() and hardware.read(iface / "type") == "1"):
            wifi |= wireless
            driver = hardware.driver_name(iface / "device") or "unknown driver"
            interfaces.append(f"{iface.name} ({'Wi-Fi' if wireless else 'Ethernet'}, {driver})")
    check("Ethernet or Wi-Fi interface", bool(interfaces), ", ".join(interfaces) or "Check the network controller firmware.")
    for pci in sorted((sys_root / "bus/pci/devices").glob("*")):
        if hardware.read(pci / "class").startswith("0x0280") and not hardware.driver_name(pci):
            vendor = hardware.read(pci / "vendor").removeprefix("0x")
            device = hardware.read(pci / "device").removeprefix("0x")
            ids = f" ({vendor}:{device})" if vendor and device else ""
            add("WARN", "Unbound Wi-Fi controller", f"pci {pci.name}{ids} has no kernel driver.")
    if interfaces and not wifi:
        add("INFO", "No Wi-Fi interface (Ethernet present)")


def audio_sink_check(sys_root, check, run, policy="display_first"):
    label = "Audio sink" if policy == "handheld" else "TV audio sink"
    ok, dump = run(["pw-dump"])
    if not ok:
        check(label, False, dump)
        return
    try:
        sinks, _ = sound.Wpctl.parse_state(dump)
        if policy == "handheld":
            outputs = [s.description for s in sinks if s.handheld_audio]
            hint = "Check PipeWire, ALSA UCM2 and Qualcomm ADSP firmware."
        else:
            outputs = [s.description for s in sinks if s.display_audio]
            audio_classes = ("0x0401", "0x0403", "0x0480")
            intel_audio = any(hardware.read(p / "vendor") == "0x8086" and hardware.read(p / "class").startswith(audio_classes)
                              for p in (sys_root / "bus/pci/devices").glob("*"))
            hint = "Connect and turn on the HDMI or DisplayPort TV."
            if intel_audio:
                hint += " On Intel, check firmware-sof-signed and alsa-ucm-conf."
        check(label, bool(outputs), ", ".join(outputs) or hint)
    except sound.AudioError as e:
        check(label, False, str(e))


def collect(*, console_dir=None, sys_root=Path("/sys"), dev_root=Path("/dev"),
            home=None, run=command):
    home = home or Path.home()
    image_console = Path("/opt/couchmix/console")
    probe = hardware.runner_probe(console_dir or (image_console if image_console.is_dir() else home / "couchmix-console"))
    profile = load_profile()
    hw = hardware.classify(profile, sys_root=sys_root, dev_root=dev_root)
    checks = []

    def add(level, label, detail=""):
        checks.append({"level": level, "check": label, "detail": detail})

    def check(label, yes, detail=""):
        add("PASS" if yes else "FAIL", label, detail)

    def check_command(label, *args):
        ok, out = run(list(args))
        check(label, ok, out[:2000])

    for warning in hw["warnings"]:
        add("FAIL", warning["summary"], warning["action"])
    if probe is None:
        add("WARN", "Runner graphics probe unavailable")
    else:
        check("Native hardware graphics", bool(probe["graphics"]) and not probe.get("software_gpu"),
              ", ".join(f"{api}: {version}" for api, version in probe["graphics"].items()))
        details = probe.get("details") or {}
        if details.get("vulkan_error"):
            check("Vulkan queue submit", False, details["vulkan_error"])
        elif "vulkan" in probe["graphics"]:
            check("Vulkan queue submit", True, details.get("vulkan_device") or "")
    firmware_checks(run, add)
    network_checks(sys_root, check, add)
    if any((sys_root / "class/bluetooth").glob("hci[0-9]*")):
        check_command("Bluetooth adapter", "bluetoothctl", "show")
        ok, paired = run(["bluetoothctl", "devices", "Paired"])
        add("INFO" if ok else "WARN", "Paired Bluetooth devices", paired or "None")
    else:
        add("INFO", "No Bluetooth adapter", "Use a USB pad or connect a Bluetooth adapter for wireless pads.")
    check_command("Input service", "systemctl", "--user", "is-active", "couchmix-input")
    check_command("PipeWire outputs", "wpctl", "status")
    audio_sink_check(sys_root, check, run, policy=profile["audio"]["policy"])
    return {"model": info.model_name(), "hardware": hw, "probe": probe, "checks": checks}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="couchmix-hw-check", description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit one JSON report")
    args = parser.parse_args(argv)
    report = collect()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        hw = report["hardware"]
        print(report["model"] or "Unknown console")
        for g in hw["gpus"]:
            ids = f" {g['vendor']}:{g['device']}" if g["vendor"] and g["device"] else ""
            print(f"GPU {g['pci'] or 'platform'}{ids} {g['driver'] or 'unbound'}"
                  f" | Render {', '.join(g['render_nodes']) or 'none'} | Connected {', '.join(g['connected']) or 'none'}")
        profile = report["probe"] or {}
        details = profile.get("details") or {}
        for api, version in profile.get("graphics", {}).items():
            key = "vulkan_device" if api == "vulkan" else "gl_renderer"
            print(api.upper(), version, details.get(key) or "")
        if details.get("vulkan_error"):
            print("VULKAN FAILED", details["vulkan_error"])
        for row in report["checks"]:
            print(f"{row['level']:<5} {row['check']}", row["detail"])
    return int(any(row["level"] == "FAIL" for row in report["checks"]))


if __name__ == "__main__":
    raise SystemExit(main())
