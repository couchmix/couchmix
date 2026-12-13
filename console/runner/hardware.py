"""Hardware profile and game requirements. Run this module in a subprocess to probe drivers."""

import argparse
import json
import os
import re

from runner.device_profile import load_profile
from runner.manifest import HARDWARE_TIERS

GRAPHICS_APIS = {"gles": "OpenGL ES", "gl": "OpenGL", "vulkan": "Vulkan"}
MEMORY_RESERVE = 512 << 20
MEMORY_MAX_FALLBACK = 3584 << 20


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


def evaluate(requirements, profile):
    """Evaluate a parsed game declaration. Unknown graphics after probe failure abstain."""
    result = {"status": "ok", "reason": None, "detail": None, "warnings": []}
    if profile is None:
        return result
    req = requirements or {}
    memory = profile.get("memory_max_mb")
    total = profile.get("memory_total_mb")
    if total is not None and total < 512:
        return {**result, "status": "refuse", "reason": "hardware_memory",
                "detail": f"Games need at least 512 MiB of system memory. This console has {total} MiB."}
    if memory == 0:
        return {**result, "status": "refuse", "reason": "hardware_memory",
                "detail": "This console has no memory available for games."}

    needed = req.get("graphics")
    graphics = profile.get("graphics")
    if needed and graphics is not None:
        if not any(api in GRAPHICS_APIS and api in graphics
                   and version_key(graphics[api]) >= version_key(version)
                   for api, version in needed.items()):
            available = (f"This console supports {_api_names(graphics, ', ')}." if graphics
                         else "This console has no supported graphics API.")
            return {**result, "status": "refuse", "reason": "hardware_graphics",
                    "detail": f"Needs {_api_names(needed, ' or ')}. {available}"}
    required_memory = req.get("memory_mb")
    if required_memory is not None and memory is not None and required_memory > memory:
        return {**result, "status": "refuse", "reason": "hardware_memory",
                "detail": f"Needs {required_memory:,} MiB of memory. This console has {memory:,} MiB for games."}

    tier = profile.get("tier", "standard")
    target = req.get("tier")
    if (target in HARDWARE_TIERS and tier in HARDWARE_TIERS
            and HARDWARE_TIERS.index(target) > HARDWARE_TIERS.index(tier)):
        result["warnings"].append("Made for faster consoles — may run slowly on this one.")
    if requirements is None and tier == "light":
        result["warnings"].append("Hardware requirements not specified — may run slowly on this console.")
    if result["warnings"]:
        result["status"] = "warn"
    return result


def cpu_parts(cpuinfo="/proc/cpuinfo"):
    try:
        with open(cpuinfo) as stream:
            return {int(part, 16) for part in re.findall(r"^CPU part\s*:\s*(0x[0-9a-fA-F]+)",
                                                         stream.read(), re.MULTILINE)}
    except OSError:
        return set()


def performance_tier(graphics, memory_max_mb, parts, cores, hardware_vk, arch="arm64"):
    if (version_key(graphics.get("gles", "0.0")) < version_key("3.0") or memory_max_mb < 1024
            or (parts and parts <= {0xd03, 0xd04, 0xd05})):  # A53, A35, A55
        return "light"
    # A76, A77, A78, X1, X2, X3, A720, X4. New or unidentified CPUs default to standard.
    big_cpu = cores >= 6 and bool(parts & {0xd0b, 0xd0d, 0xd41, 0xd44, 0xd48, 0xd4e, 0xd81, 0xd82})
    fast_gpu = any(name in hardware_vk.lower() for name in
                   ("mali-g610", "mali-g720", "immortalis-g720", "adreno", "rdna", "radeon", "intel", "nvidia"))
    if arch == "amd64":
        big_cpu = False
        fast_gpu = cores >= 4 and any(name in hardware_vk.lower() for name in
                                      ("radeon", "radv", "vega", "rdna", "intel", "anv", "iris", "xe"))
    if (hardware_vk and version_key(graphics.get("vulkan", "0.0")) >= version_key("1.2")
            and memory_max_mb >= 2048 and (big_cpu or fast_gpu)):
        return "high"
    return "standard"


def probe(allow_software=False, memory_max_mb=None):
    from runner import graphics_probe

    total = memtotal_bytes()
    if memory_max_mb is None:
        memory_max_mb = auto_memory_max(total) >> 20
    errors = {}
    devices = graphics_probe.detect(allow_software, errors=errors)
    graphics = {api: item.version for api, item in devices.items()}
    gl = devices.get("gles") or devices.get("gl")
    vk = devices.get("vulkan")
    hardware_vk = vk.name if vk and not vk.software else ""
    arch = load_profile()["arch"]
    parts = cpu_parts() if arch == "arm64" else set()
    details = {"gl_renderer": gl.name if gl else None, "max_texture_size": gl.max_texture if gl else None,
               "vulkan_device": vk.name if vk else None}
    if "vulkan" in errors:
        details["vulkan_error"] = errors["vulkan"]
    return {
        "arch": arch,
        "memory_total_mb": total >> 20 if total is not None else None,
        "memory_max_mb": memory_max_mb,
        "graphics": graphics,
        "preferred_graphics": "vulkan" if hardware_vk and "v3d" not in hardware_vk.lower() else "gles",
        "tier": performance_tier(graphics, memory_max_mb, parts, os.cpu_count() or 1, hardware_vk, arch),
        "software_gpu": any(device.software for device in devices.values()),
        "details": details,
    }


if __name__ == "__main__":
    from runner import jail

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-software", action="store_true")
    parser.add_argument("--memory-max-mb", type=int)
    args = parser.parse_args()
    # Match the game jail's MSM VM_BIND workaround so the short-lived probe
    # tests the same Vulkan submit path jailed games use.
    jail.install_msm_novmbind_seccomp()
    print(json.dumps(probe(args.allow_software or software_gpu_allowed(), args.memory_max_mb)))
