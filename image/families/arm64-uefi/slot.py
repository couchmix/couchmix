#!/usr/bin/python3 -I
"""ARM64 UEFI GRUB A/B selector for ACPI and device tree consoles."""
import argparse
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
from uuid import UUID

CARD = Path("/boot/couchmix-card")
CMDLINE = Path("/proc/cmdline")
PENDING = Path("/etc/couchmix/fastboot-pending")
PLATFORM = "/usr/local/lib/couchmix-platform"
STATE_DIR = Path("EFI/couchmix")
GRUB_HEADER = b"# GRUB Environment Block\n"
EFI_SOURCE = Path("usr/local/lib/couchmix-updater/BOOTAA64.EFI")


def durable_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temp).unlink(missing_ok=True)


def write_env(path, **values):
    data = GRUB_HEADER + "".join(f"{key}={val}\n" for key, val in values.items()).encode("ascii")
    if len(data) > 1024:
        raise ValueError("GRUB environment block too large")
    durable_write(path, data.ljust(1024, b"#"))


def read_env(path):
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return {}
    if len(data) != 1024 or not data.startswith(GRUB_HEADER):
        return {}
    try:
        return dict(line.split("=", 1) for line in data[len(GRUB_HEADER):].rstrip(b"#").decode("ascii").splitlines())
    except ValueError:
        return {}


def refresh_efi(card, root):
    """Install the slot's ARM64 GRUB EFI binary atomically onto the ESP."""
    source = root / EFI_SOURCE
    binary = source.read_bytes()
    if not binary.startswith(b"MZ"):
        raise ValueError(f"{source} is not a valid PE/COFF EFI binary")
    dest = card / "EFI/BOOT/BOOTAA64.EFI"
    if not dest.is_file() or dest.read_bytes() != binary:
        durable_write(dest, binary)


def refresh_menu(card):
    config = Path(__file__).resolve().with_name("grub.cfg.in").read_bytes()
    for rel in ("EFI/BOOT/grub.cfg", "EFI/debian/grub.cfg"):
        dest = card / rel
        if not dest.is_file() or dest.read_bytes() != config:
            durable_write(dest, config)


def init_card(card, root_a, root_b, root, *, root_a_part=2, root_b_part=3, panel=None):
    root_a, root_b = str(UUID(root_a)), str(UUID(root_b))
    if root_a == root_b:
        raise ValueError("ROOT_A and ROOT_B require distinct GPT partition identifiers")
    if root_a_part < 2 or root_b_part != root_a_part + 1:
        raise ValueError("ROOT_A and ROOT_B must be consecutive GPT partition numbers after COUCHMIX")
    refresh_efi(card, root)
    state = card / STATE_DIR
    slot_vars = {
        "root_a_uuid": root_a,
        "root_b_uuid": root_b,
        "root_a_part": str(root_a_part),
        "root_b_part": str(root_b_part),
    }
    if panel:
        if not re.fullmatch(r"[a-z0-9_-]+", panel):
            raise ValueError(f"invalid panel identifier {panel!r}")
        slot_vars["panel"] = panel
    write_env(state / "slots.cfg", **slot_vars)
    write_env(state / "backup.env", backup_record="CMXA")
    write_env(state / "grubenv", committed_slot="A", trial_slot="")
    refresh_menu(card)


def _boot_config(profile_path):
    """Read the profile of a slot being built: it is as new as this tool."""
    try:
        doc = json.loads(Path(profile_path).read_text())
    except FileNotFoundError as exc:
        raise ValueError(f"missing device profile: {profile_path}") from exc
    boot = doc.get("boot")
    if not isinstance(boot, dict):
        raise ValueError(f"invalid boot section in {profile_path}")
    return boot


def _running_boot_config():
    """Read the running console's profile, which may be older than this tool.

    The platform loader gives a field that the installed profile predates
    its board default, as it does for every other consumer.
    """
    if PLATFORM not in sys.path:
        sys.path.insert(0, PLATFORM)
    from device import load_profile
    return load_profile()["boot"]


def set_panel(card, panel):
    """Persist an alternate OLED panel DTB suffix (or clear for default) in slots.cfg."""
    state = card / STATE_DIR
    current = read_env(state / "slots.cfg")
    if not current.get("root_a_uuid") or not current.get("root_b_uuid"):
        raise ValueError("slots.cfg is missing ROOT_A/ROOT_B UUIDs")
    if panel == "default":
        current.pop("panel", None)
    else:
        allowed = set(_running_boot_config().get("panels") or ())
        if not allowed:
            raise ValueError("this board does not define alternate panels")
        if panel not in allowed:
            raise ValueError(f"unknown panel {panel!r}; expected default or one of {', '.join(sorted(allowed))}")
        current["panel"] = panel
    write_env(state / "slots.cfg", **current)


def dtb_handoff(boot, version, dtb):
    """Select the board's (optionally panel-suffixed) device tree before booting."""
    if (boot / f"dtb-{version}" / dtb).is_file():
        dtb_rel = f"dtb-{version}/{dtb}"
    elif (boot / "dtb" / dtb).is_file():
        dtb_rel = f"dtb/{dtb}"
    else:
        raise ValueError(f"slot is missing device tree {dtb}")
    dtb_stem = dtb_rel[:-4] if dtb_rel.endswith(".dtb") else dtb_rel
    return (
        f"    set cmx_dtb=/boot/{dtb_rel}\n"
        f'    if [ -n "$couchmix_panel" -a -f "/boot/{dtb_stem}-$couchmix_panel.dtb" ]; then\n'
        f'      set cmx_dtb="/boot/{dtb_stem}-$couchmix_panel.dtb"\n'
        "    fi\n"
        '    if devicetree "$cmx_dtb"; then boot; fi\n'
    )


def configure_boot(boot, slot):
    kernels = sorted(boot.glob("vmlinuz-*"))
    if len(kernels) != 1:
        raise ValueError("slot must contain exactly one versioned kernel")
    kernel = kernels[0].name
    version = kernel.removeprefix("vmlinuz-")
    if not re.fullmatch(r"[A-Za-z0-9.+~_-]+", version) or not (boot / f"initrd.img-{version}").is_file():
        raise ValueError("slot has no matching kernel/initrd")
    boot_args = (boot / "couchmix-args").read_text().strip()
    if not boot_args or "\n" in boot_args:
        raise ValueError("slot has invalid couchmix-args")
    boot_cfg = _boot_config(boot.parent / "etc/couchmix/device.json")
    kargs = boot_cfg.get("kargs")
    if not isinstance(kargs, str) or not kargs.strip():
        raise ValueError("device profile is missing boot.kargs")
    dtb_file = boot.parent / "etc/couchmix/sm8550-dtb"
    dtb = dtb_file.read_text().strip() if dtb_file.is_file() else boot_cfg.get("dtb")
    if dtb:
        handoff = dtb_handoff(boot, version, dtb)
    else:
        # Let Linux use the ACPI tables supplied by the board's UEFI firmware.
        handoff = "    boot\n"
    overlay = boot_cfg.get("initrd_overlay")
    if overlay is not None:
        if not isinstance(overlay, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", overlay) or overlay in (".", ".."):
            raise ValueError(f"invalid boot.initrd_overlay {overlay!r}")
        initrd_block = (
            "  set cmx_initrd_ok=0\n"
            f'  if [ -n "$cmx_state" -a -f "$cmx_state/{overlay}" ]; then\n'
            f'    if initrd /boot/initrd.img-{version} "$cmx_state/{overlay}"; then\n'
            "      set cmx_initrd_ok=1\n"
            "    fi\n"
            "  fi\n"
            '  if [ "$cmx_initrd_ok" = 0 ]; then\n'
            f"    if initrd /boot/initrd.img-{version}; then\n"
            "      set cmx_initrd_ok=1\n"
            "    fi\n"
            "  fi\n"
            '  if [ "$cmx_initrd_ok" = 1 ]; then\n'
            f"{handoff}"
            "  fi\n"
        )
    else:
        initrd_block = (
            f"  if initrd /boot/initrd.img-{version}; then\n"
            f"{handoff}"
            "  fi\n"
        )
    durable_write(
        boot / "couchmix-slot.cfg",
        (
            f"linux /boot/{kernel} root=PARTUUID=$couchmix_root_uuid ro rootwait {boot_args} "
            f"{kargs} panic=10 oops=panic systemd.crash_action=reboot couchmix.slot={slot} $couchmix_trial_arg\n"
            'if [ "$?" = 0 ]; then\n'
            f"{initrd_block}"
            "fi\n"
            'if [ -n "$couchmix_trial_arg" ]; then reboot; fi\n'
            "halt\n"
        ).encode(),
    )
    (boot / "couchmix-slot.cfg").chmod(0o644)


def mounted(path):
    dev = path.stat().st_dev
    return (Path("/sys/dev/block") / f"{os.major(dev)}:{os.minor(dev)}").resolve(strict=True)


def partition_uuid(part):
    number = (part / "dev").read_text().strip()
    output = subprocess.check_output(["blkid", "-p", "-s", "PART_ENTRY_UUID", "-o", "value",
                                      f"/dev/block/{number}"], text=True)
    return str(UUID(output.strip()))


def running_slots():
    active, esp = mounted(Path("/")), mounted(CARD)
    if active.parent != esp.parent or not (esp / "partition").is_file():
        raise ValueError("running root and ESP are not partitions on the same disk")
    slots = read_env(CARD / STATE_DIR / "slots.cfg")
    siblings = {}
    for part in active.parent.iterdir():
        if (part / "partition").is_file():
            number = int((part / "partition").read_text())
            properties = dict(line.split("=", 1) for line in (part / "uevent").read_text().splitlines())
            siblings[number] = (part, properties.get("PARTNAME"))
    esp_num = int((esp / "partition").read_text())
    if siblings.get(esp_num) != (esp, "COUCHMIX"):
        raise ValueError("running ESP does not match the installed GPT layout")
    try:
        a_num = int(slots.get("root_a_part") or (esp_num + 1))
        b_num = int(slots.get("root_b_part") or (esp_num + 2))
    except ValueError as exc:
        raise ValueError("invalid slot partition numbers in ESP configuration") from exc
    if a_num != esp_num + 1 or b_num != esp_num + 2:
        raise ValueError("slot partition numbers disagree with ESP position")
    running = None
    for number, slot in ((a_num, "A"), (b_num, "B")):
        if number not in siblings:
            raise ValueError(f"missing ROOT_{slot}")
        part, label = siblings[number]
        if label != f"ROOT_{slot}" or partition_uuid(part) != slots.get(f"root_{slot.lower()}_uuid"):
            raise ValueError(f"ROOT_{slot} differs from ESP configuration")
        if part == active:
            running = slot
    args = CMDLINE.read_text().split()
    if (running is None or [a for a in args if a.startswith("couchmix.slot=")] != [f"couchmix.slot={running}"]
            or [a for a in args if a.startswith("root=")] != [f"root=PARTUUID={partition_uuid(active)}"]):
        raise ValueError("kernel root and slot disagree with mounted storage")
    return running, args, siblings[b_num if running == "A" else a_num][0]


def finish_repair(current):
    """Recover the selector even when neither GRUB record is readable.

    OpenABL flashes roots without reading the provisioned ESP. A factory
    install only writes A, and even an older OTA installer only writes one
    slot. Require matching, unused build markers on *both* verified roots.
    """
    if not PENDING.exists():
        return False
    running, args, other = running_slots()
    if running != current["SLOT"]:
        raise ValueError("mounted root does not match bootloader selection")
    token = PENDING.read_bytes()
    number = (other / "dev").read_text().strip()
    # Read only. An empty factory B or a previously booted root has no token.
    result = subprocess.run(["debugfs", "-R", f"cat {PENDING}", f"/dev/block/{number}"],
                            capture_output=True, timeout=10, check=True)
    repaired = bool(token and result.stdout == token)
    if repaired:
        state = CARD / STATE_DIR
        durable_write(CARD / "couchmix-repaired", (current["VERSION"] + "\n").encode("ascii"))
        write_env(state / "backup.env", backup_record="CMXA")
        write_env(state / "grubenv", committed_slot="A", trial_slot="")
    # Consume only after the shared marker and both selectors are durable.
    # Repeating the writes after a power cut before this point is safe.
    PENDING.unlink()
    directory = os.open(PENDING.parent, os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return repaired and (running != "A" or "couchmix.trial=1" in args)


def boot_status():
    running, args, _ = running_slots()
    state = CARD / STATE_DIR
    env = read_env(state / "grubenv")
    default = env.get("committed_slot")
    if default not in ("A", "B"):
        marker = read_env(state / "backup.env").get("backup_record")
        if marker not in ("CMXA", "CMXB"):
            raise ValueError("both committed slot records are invalid")
        default = marker[-1]
        env = {}
    trial = running != default
    if trial and "couchmix.trial=1" not in args:
        raise ValueError("nondefault root booted without consuming a trial")
    return {"running": running, "default": default, "trial": trial, "pending": env.get("trial_slot") or "clear"}


def heal_committed(default):
    """Keep a durable record of the default before overwriting its other copy."""
    state = CARD / STATE_DIR
    primary = read_env(state / "grubenv").get("committed_slot")
    backup = read_env(state / "backup.env").get("backup_record")
    marker = "CMX" + default
    if primary != default:
        if primary in ("A", "B") or backup != marker:
            raise ValueError("cannot establish the committed slot from either EFI record")
        write_env(state / "grubenv", committed_slot=default, trial_slot="")
    if backup != marker:
        write_env(state / "backup.env", backup_record=marker)


def prepare_update():
    """Repair redundant pointers before the other slot's bytes can be replaced."""
    info = boot_status()
    if info["trial"] or info["pending"] != "clear":
        raise ValueError("trial already armed or running")
    heal_committed(info["default"])


def run(action):
    info = boot_status()
    state = CARD / STATE_DIR
    if action == "status":
        print(json.dumps(info))
    elif action == "trial":
        if info["trial"] or info["pending"] != "clear":
            raise ValueError("trial already armed or running")
        heal_committed(info["default"])
        target = "B" if info["default"] == "A" else "A"
        write_env(state / "grubenv", committed_slot=info["default"], trial_slot=target)
        try:
            subprocess.run(["systemctl", "--no-block", "reboot"], check=True)
        except (OSError, subprocess.CalledProcessError) as error:
            if isinstance(error, subprocess.CalledProcessError) and error.returncode == -signal.SIGTERM:
                return
            write_env(state / "grubenv", committed_slot=info["default"], trial_slot="")
            raise
    elif action == "confirm":
        if not info["trial"] or info["pending"] != "clear":
            raise ValueError("only a consumed, running trial can be confirmed")
        heal_committed(info["default"])
        refresh_efi(CARD, Path("/"))
        refresh_menu(CARD)
        write_env(state / "grubenv", committed_slot=info["running"], trial_slot="")
        write_env(state / "backup.env", backup_record="CMX" + info["running"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="action", required=True)
    init = cmds.add_parser("init-card")
    init.add_argument("card", type=Path)
    init.add_argument("root_a")
    init.add_argument("root_b")
    init.add_argument("--root", type=Path, required=True)
    init.add_argument("--root-a-part", type=int, default=2)
    init.add_argument("--root-b-part", type=int, default=3)
    refresh = cmds.add_parser("refresh-efi")
    refresh.add_argument("card", type=Path)
    refresh.add_argument("root", type=Path)
    boot = cmds.add_parser("configure-boot")
    boot.add_argument("boot", type=Path)
    boot.add_argument("slot", choices=("A", "B"))
    for action in ("status", "trial", "confirm"):
        cmds.add_parser(action)
    panel_cmd = cmds.add_parser("set-panel")
    panel_cmd.add_argument("panel", help="panel variant (e.g. vtdr6130, icna3512, or default)")
    panel_cmd.add_argument("--card", type=Path, default=CARD)
    args = parser.parse_args()
    try:
        if args.action == "init-card":
            init_card(args.card, args.root_a, args.root_b, args.root,
                      root_a_part=args.root_a_part, root_b_part=args.root_b_part)
        elif args.action == "refresh-efi":
            refresh_efi(args.card, args.root)
        elif args.action == "configure-boot":
            configure_boot(args.boot, args.slot)
        elif args.action == "set-panel":
            set_panel(args.card, args.panel)
        else:
            run(args.action)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
