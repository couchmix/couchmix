"""On-console diagnostics for the TV session, graphics, networking and controllers."""

import argparse
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time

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


def supervisor_socket_path():
    rt = os.getenv("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return os.getenv("COUCHMIX_SOCKET", os.path.join(rt, "couchmix.sock"))


def supervisor_rebench(*, sock_path=None, accept_degraded=False, timeout=50.0):
    """Run the benchmark through the live supervisor when reachable so launches
    are blocked and the supervisor updates its profile immediately.
    Returns None if the supervisor socket is not reachable."""
    path = sock_path or supervisor_socket_path()
    if not path or not os.path.exists(path):
        return None
    try:
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        conn.settimeout(5.0)
        conn.connect(path)
    except OSError:
        return None
    buf = b""
    deadline = time.monotonic() + timeout
    try:
        req = {"cmd": "run_hardware_bench"}
        if accept_degraded:
            req["accept_degraded"] = True
        conn.sendall((json.dumps(req) + "\n").encode("utf-8"))
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return {"ok": False, "error": "timed out waiting for supervisor benchmark"}
            conn.settimeout(min(left, 5.0))
            try:
                chunk = conn.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                return {"ok": False, "error": "supervisor closed connection during benchmark"}
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if not line.strip():
                    continue
                try:
                    msg = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if msg.get("reply_to") == "run_hardware_bench" and not msg.get("ok"):
                    return {"ok": False, "error": msg.get("detail") or msg.get("error") or "supervisor refused benchmark"}
                if msg.get("event") == "hardware_bench":
                    state = msg.get("state")
                    if state == "done":
                        return {
                            "ok": True,
                            "saved": not bool(msg.get("save_error")),
                            "save_error": msg.get("save_error"),
                            "gpu_tier": msg.get("gpu_tier"),
                            "cpu_tier": msg.get("cpu_tier"),
                            "throttled": bool(msg.get("throttled")),
                            "throttle_reasons": list(msg.get("throttle_reasons") or []),
                            "unstable_reasons": list(msg.get("unstable_reasons") or []),
                            "degraded": bool(msg.get("throttled") or msg.get("unstable_reasons")),
                        }
                    if state == "warning":
                        return {
                            "ok": True,
                            "saved": False,
                            "gpu_tier": msg.get("gpu_tier"),
                            "cpu_tier": msg.get("cpu_tier"),
                            "throttled": bool(msg.get("throttled")),
                            "throttle_reasons": list(msg.get("throttle_reasons") or []),
                            "unstable_reasons": list(msg.get("unstable_reasons") or []),
                            "degraded": True,
                        }
                    if state == "error":
                        return {"ok": False, "error": msg.get("detail") or "benchmark failed"}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        conn.close()


def collect(*, console_dir=None, sys_root=Path("/sys"), dev_root=Path("/dev"),
            home=None, run=command, rebench=False, accept_degraded=False,
            supervisor_bench=supervisor_rebench):
    home = home or Path.home()
    image_console = Path("/opt/couchmix/console")
    resolved_console = console_dir or (image_console if image_console.is_dir() else home / "couchmix-console")
    couchmix_home = home / "couchmix"
    bench = None
    if rebench:
        bench = supervisor_bench(accept_degraded=accept_degraded) if supervisor_bench else None
        if bench is None:
            bench = hardware.runner_bench(resolved_console, home=couchmix_home, accept_degraded=accept_degraded)
    probe = hardware.runner_probe(resolved_console, home=couchmix_home)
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
    if bench is not None:
        if not bench.get("ok"):
            add("FAIL", "Performance benchmark", bench.get("error") or "benchmark failed")
        elif bench.get("save_error"):
            add("WARN", "Performance benchmark cache write failed",
                f"GPU tier {bench['gpu_tier']}, CPU tier {bench['cpu_tier']} ({bench['save_error']})")
        elif bench.get("degraded"):
            reasons = list(bench.get("throttle_reasons") or []) + list(bench.get("unstable_reasons") or [])
            saved_note = "saved" if bench.get("saved") else "not saved (pass --accept-degraded to save)"
            add("WARN", "Performance benchmark degraded",
                f"GPU tier {bench['gpu_tier']}, CPU tier {bench['cpu_tier']} ({'; '.join(reasons)}; {saved_note})")
        else:
            add("PASS", "Performance benchmark",
                f"GPU tier {bench['gpu_tier']}, CPU tier {bench['cpu_tier']}")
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
        if probe.get("bench_needed"):
            add("INFO", "Performance tiers", "Not cached yet (run couchmix-hw-check --rebench)")
        elif probe.get("bench_fallback") and (probe.get("gpu_tier") is None or probe.get("cpu_tier") is None):
            add("INFO", "Performance tiers", "Skipped (run couchmix-hw-check --rebench to measure)")
        elif probe.get("gpu_tier") is not None and probe.get("cpu_tier") is not None:
            note = f"GPU tier {probe['gpu_tier']}, CPU tier {probe['cpu_tier']}"
            if probe.get("bench_throttled"):
                note += " (measured while throttled)"
            add("PASS", "Performance tiers", note)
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
    report = {"model": info.model_name(), "hardware": hw, "probe": probe, "checks": checks}
    if bench is not None:
        report["bench"] = bench
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(prog="couchmix-hw-check", description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit one JSON report")
    parser.add_argument("--rebench", action="store_true",
                        help="re-run couchmix-hw-bench and refresh cached performance tiers")
    parser.add_argument("--accept-degraded", action="store_true",
                        help="save benchmark cache even if throttled or unstable (with --rebench)")
    args = parser.parse_args(argv)
    report = collect(rebench=args.rebench, accept_degraded=args.accept_degraded)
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
