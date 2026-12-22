"""Static capabilities of the installed OS slot, shared by consumers and image tools."""
import copy
import json
import os
from pathlib import Path
import platform
import re
import stat


PROFILES = Path(__file__).resolve().parent / "profiles"


def profile_for(board: str) -> dict:
    """Read the shipped defaults for an explicitly selected image target."""
    if not re.fullmatch(r"[a-z0-9_]+", board):
        raise ValueError(f"invalid Couchmix board: {board!r}")
    try:
        return json.loads((PROFILES / (board + ".json")).read_text())
    except FileNotFoundError as exc:
        raise ValueError(f"unknown Couchmix board: {board}") from exc


def trusted_text(path: Path) -> str:
    """Read a bounded, regular root-owned file from a root-owned configuration directory."""
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, encoding="utf-8") as stream:
            parent, info = os.fstat(directory), os.fstat(fd)
            if any(s.st_uid != 0 or s.st_gid != 0 or s.st_mode & 0o022 for s in (parent, info)):
                raise ValueError(f"invalid configuration ownership or permissions: {path}")
            if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
                raise ValueError(f"invalid configuration file: {path}")
            return stream.read(65537)
    finally:
        os.close(directory)


def _validate_leds(leds):
    if not isinstance(leds, dict):
        raise ValueError("invalid leds in Couchmix device profile")
    sl = leds.get("stick_lights")
    if sl is None:
        return
    if not isinstance(sl, dict):
        raise ValueError("invalid device capability leds.stick_lights")
    backend = sl.get("backend")
    if not isinstance(backend, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", backend):
        raise ValueError("invalid device capability leds.stick_lights.backend")
    devices = sl.get("devices")
    if devices is not None:
        if (not isinstance(devices, list) or not devices
                or not all(isinstance(d, str) and d and "/" not in d and d not in (".", "..") and ".." not in d
                           for d in devices)):
            raise ValueError("invalid device capability leds.stick_lights.devices")
    channels = sl.get("channels")
    if channels is not None:
        if (not isinstance(channels, dict) or not channels
                or not set(channels).issubset({"red", "green", "blue"})
                or not all(
                    isinstance(names, list) and names
                    and all(isinstance(d, str) and d and "/" not in d and d not in (".", "..") and ".." not in d
                            for d in names)
                    for names in channels.values()
                )):
            raise ValueError("invalid device capability leds.stick_lights.channels")


OPTIONAL_BOOT_FIELDS = ("grow_data", "shared_disk", "esp_sector_size", "dtb", "initrd_overlay", "panels", "kargs")


def _validate(doc):
    if not isinstance(doc, dict) or type(doc.get("schema")) is not int or doc["schema"] != 1 or not isinstance(doc.get("board"), str):
        raise ValueError("invalid Couchmix device profile")
    # The board selects a built-in schema-1 contract. Reject incomplete or
    # contradictory hardware data before a privileged consumer selects a disk.
    template = profile_for(doc["board"])
    for key in ("arch", "elf"):
        if doc.get(key) != template[key]:
            raise ValueError(f"incompatible {key} in Couchmix device profile")
    doc = dict(doc)
    for key in ("family", "boot", "install", "form_factor", "power", "audio", "display", "input", "gpu"):
        if not isinstance(doc.get(key), type(template[key])):
            raise ValueError(f"invalid {key} in Couchmix device profile")
        if isinstance(template[key], dict):
            section = dict(doc[key])
            if key == "audio":
                # Older schema-1 installations predate the per-board A2DP flag.
                section.setdefault("bluetooth", template[key]["bluetooth"])
            for field, expected in template[key].items():
                if key == "boot" and field in OPTIONAL_BOOT_FIELDS and field not in section:
                    section[field] = copy.deepcopy(expected)
                    continue
                value = section.get(field)
                if type(value) is not type(expected):
                    raise ValueError(f"invalid device capability {key}.{field}")
                if isinstance(value, list) and not all(isinstance(item, str) and item for item in value):
                    raise ValueError(f"invalid device capability {key}.{field}")
            doc[key] = section
    boot = doc["boot"]
    if (boot["slots"] not in (["ROOT"], ["ROOT", "BOOT"])
            or boot["karg_backend"] not in ("pi-cmdline", "armbian-env", "grub", "systemd-boot")
            or boot["backend"] not in ("pi-tryboot", "rk-uboot", "uefi-grub", "systemd-boot")
            or boot["card_mount"] != "/boot/couchmix-card"):
        raise ValueError("unsupported Couchmix boot configuration")
    if "esp_sector_size" in boot and (type(boot["esp_sector_size"]) is not int or boot["esp_sector_size"] not in (512, 4096)):
        raise ValueError("invalid device capability boot.esp_sector_size")
    if "dtb" in boot and (not isinstance(boot["dtb"], str) or not boot["dtb"]
                          or boot["dtb"].startswith("/") or ".." in Path(boot["dtb"]).parts):
        raise ValueError("invalid device capability boot.dtb")
    if "initrd_overlay" in boot and (not isinstance(boot["initrd_overlay"], str)
                                     or not re.fullmatch(r"[A-Za-z0-9._-]+", boot["initrd_overlay"])
                                     or boot["initrd_overlay"] in (".", "..")):
        raise ValueError("invalid device capability boot.initrd_overlay")
    if "panels" in boot and (not isinstance(boot["panels"], list) or not boot["panels"]
                             or not all(isinstance(p, str) and re.fullmatch(r"[a-z0-9_-]+", p) for p in boot["panels"])):
        raise ValueError("invalid device capability boot.panels")
    if "kargs" in boot and (not isinstance(boot["kargs"], str) or not boot["kargs"].strip()):
        raise ValueError("invalid device capability boot.kargs")
    if "leds" in doc:
        _validate_leds(doc["leds"])
    elif "leds" in template:
        doc["leds"] = copy.deepcopy(template["leds"])
    return doc


def load_profile(*, root=Path("/")) -> dict:
    """Read the installed profile. Older consoles identify themselves by release or DT."""
    root = Path(root)
    try:
        return _validate(json.loads(trusted_text(root / "etc/couchmix/device.json")))
    except FileNotFoundError:
        pass
    try:
        release = trusted_text(root / "etc/couchmix-release")
    except FileNotFoundError:
        release = ""
    for line in release.splitlines():
        if line.startswith("BOARD="):
            return profile_for(line.removeprefix("BOARD="))
    try:
        compatible = (root / "proc/device-tree/compatible").read_bytes().split(b"\0")
    except FileNotFoundError:
        compatible = []
    for vendor, board in ((b"radxa,rock-5c", "rock5c"), (b"xunlong,orangepi-5b", "opi5b"),
                          (b"brcm,bcm2712", "pi5"), (b"ayn,odin2portal", "odin2portal"),
                          (b"ayn,odin3", "odin3")):
        if vendor in compatible:
            return profile_for(board)
    if b"rockchip,rk3588s-orangepi-5" in compatible:
        model = root / "proc/device-tree/model"
        if model.is_file() and model.read_bytes().rstrip(b"\0") == b"Orange Pi 5B":
            return profile_for("opi5b")
        raise ValueError("unsupported Orange Pi model")
    # Simulators run without a device tree. The arm64 game baseline is the Pi.
    machine = platform.machine().lower()
    if machine in ("aarch64", "arm64"):
        return profile_for("pi5")
    if machine in ("x86_64", "amd64"):
        return profile_for("x86_64")
    raise ValueError(f"unsupported Couchmix architecture: {machine}")
