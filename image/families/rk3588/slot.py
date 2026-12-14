#!/usr/bin/python3 -I
"""Build and operate the RK3588 vendor U-Boot A/B selector."""

import argparse
import json
import os
import re
import signal
import subprocess
import tempfile
from pathlib import Path
from uuid import UUID


CARD = Path("/boot/couchmix-card")
RECORDS = {"A": b"CMXA", "B": b"CMXB", "clear": b"CMX-"}


def init_card(card, root_a, root_b):
    uuids = [str(UUID(value)) for value in (root_a, root_b)]
    if uuids[0] == uuids[1]:
        raise ValueError("ROOT_A and ROOT_B must have unique partition identifiers")
    for name in ("boot.scr", "boot.scr.uimg", "default.env", "backup.env", "try.env"):
        if (card / name).exists():
            raise ValueError(f"refusing to replace {card / name}")
    source = Path(__file__).resolve().with_name("boot.cmd").read_text()
    with tempfile.TemporaryDirectory() as tmp:
        rendered = Path(tmp) / "boot.cmd"
        rendered.write_text(source.replace("@ROOT_A@", uuids[0]).replace("@ROOT_B@", uuids[1]))
        subprocess.run(["mkimage", "-A", "arm", "-T", "script", "-C", "none", "-n",
                        "Couchmix RK3588 A/B", "-d", rendered, card / "boot.scr"], check=True)
    for name, value in (("default.env", "A"), ("backup.env", "A"), ("try.env", "clear")):
        (card / name).write_bytes(RECORDS[value])


def configure_boot(boot, slot):
    path = boot / "armbianEnv.txt"
    contents = path.read_text()
    if re.search(r"^extraboardargs=", contents, re.MULTILINE):
        raise ValueError("armbianEnv.txt overrides the selector's extraboardargs")
    updated, count = re.subn(r"^rootdev=.*$", f"rootdev=PARTLABEL=ROOT_{slot}", contents,
                            flags=re.MULTILINE)
    if count != 1:
        raise ValueError("expected exactly one rootdev entry in armbianEnv.txt")

    def panic_args(match):
        words = [w for w in match[1].split() if not w.startswith(("panic=", "oops=", "systemd.crash_action=", "systemd.crash_reboot="))]
        return "extraargs=" + " ".join([*words, "panic=10", "oops=panic", "systemd.crash_action=reboot"])

    updated, count = re.subn(r"^extraargs=(.*)$", panic_args, updated, flags=re.MULTILINE)
    if count > 1:
        raise ValueError("duplicate extraargs in armbianEnv.txt")
    if count == 0:
        updated = updated.rstrip() + "\nextraargs=panic=10 oops=panic systemd.crash_action=reboot\n"
    # The pinned vendor kernel has CONFIG_DW_WATCHDOG=y, but the board DTB
    # disables the hardware block. Armbian loads these overlays from /boot.
    overlay = "couchmix-watchdog"
    matches = re.findall(r"^user_overlays=(.*)$", updated, re.MULTILINE)
    if len(matches) > 1:
        raise ValueError("duplicate user_overlays in armbianEnv.txt")
    if matches:
        overlays = matches[0].split()
        if overlay not in overlays:
            updated = re.sub(r"^user_overlays=.*$", "user_overlays=" + " ".join([*overlays, overlay]),
                             updated, count=1, flags=re.MULTILINE)
    else:
        updated = updated.rstrip() + f"\nuser_overlays={overlay}\n"
    directory = boot / "overlay-user"
    directory.mkdir(exist_ok=True)
    subprocess.run(["dtc", "-@", "-I", "dts", "-O", "dtb", "-o", directory / f"{overlay}.dtbo",
                    Path(__file__).resolve().with_name("watchdog.dts")], check=True)
    # The vendor second stage preserves each board's DT, overlays, console and
    # memory setup. Before it constructs bootargs, bind Linux to the very same
    # GPT partition the FAT selector used to load the kernel and initramfs.
    vendor = boot / "boot.cmd"
    if not vendor.is_file():
        vendor = boot.parent / "usr/share/armbian/boot.cmd"
    # Older cards keep their original FAT selector across updates. Route
    # the vendor script's load and overlay messages to serial here too.
    source = "setenv stdout serial\nsetenv stderr serial\n" + vendor.read_text()
    anchor = 'setenv bootargs "root=${rootdev} '
    if source.count(anchor) != 1:
        raise ValueError("unrecognized vendor boot.cmd: expected exactly one root argument")
    verify = ('if test -z "${cmx_target}" || test "${rootdev}" != "PARTLABEL=ROOT_${cmx_slot}"; then\n'
              '    echo Couchmix slot identity mismatch; reset\nfi\n'
              'setenv rootdev "PARTUUID=${cmx_target}"\n')
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "slot.cmd"
        script.write_text(source.replace(anchor, verify + anchor))
        subprocess.run(["mkimage", "-A", "arm", "-T", "script", "-C", "none", "-n",
                        "Couchmix RK3588 slot", "-d", script, boot / "boot.scr"], check=True)
    path.write_text(updated)


def read_record(card, name):
    try:
        with (card / name).open("rb") as record:
            value = record.read(5)
    except FileNotFoundError:
        return None
    return next((slot for slot, data in RECORDS.items() if data == value), None)


def write_record(card, name, slot):
    fd, name_tmp = tempfile.mkstemp(dir=card)
    path = Path(name_tmp)
    try:
        with os.fdopen(fd, "wb") as record:
            record.write(RECORDS[slot])
            record.flush()
            os.fsync(record.fileno())
        os.replace(path, card / name)
        directory = os.open(card, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        path.unlink(missing_ok=True)


def mounted_partition(path):
    dev = path.stat().st_dev
    sysfs = (Path("/sys/dev/block") / f"{os.major(dev)}:{os.minor(dev)}").resolve(strict=True)
    properties = dict(line.split("=", 1) for line in (sysfs / "uevent").read_text().splitlines())
    return sysfs, properties.get("PARTNAME")


def selector_argument(args, name, allowed):
    """Old and current selectors use different names for the same verified field."""
    values = []
    for key in (f"couchmix.{name}=", f"couchmix.spike_{name}="):
        matches = [arg[len(key):] for arg in args if arg.startswith(key)]
        if len(matches) > 1:
            raise ValueError(f"duplicate kernel argument {key[:-1]}")
        values.extend(matches)
    if not values or values[0] not in allowed or len(set(values)) != 1:
        raise ValueError(f"missing, invalid or conflicting kernel {name} argument")
    return values[0]


def boot_status():
    active, label = mounted_partition(Path("/"))
    card, card_label = mounted_partition(CARD)
    if (label not in ("ROOT_A", "ROOT_B") or card_label != "COUCHMIX" or active.parent != card.parent
            or (card / "partition").read_text().strip() != "1"
            or (active / "partition").read_text().strip() != {"ROOT_A": "2", "ROOT_B": "3"}[label]):
        raise ValueError("running root and COUCHMIX must be GPT partitions on the same disk")
    running = label[-1]
    args = Path("/proc/cmdline").read_text().split()
    dev = (active / "dev").read_text().strip()
    partuuid = str(UUID(subprocess.check_output(["blkid", "-p", "-s", "PART_ENTRY_UUID", "-o", "value",
                                                 f"/dev/block/{dev}"], text=True).strip()))
    selected = selector_argument(args, "slot", ("A", "B"))
    consumed = selector_argument(args, "trial", ("0", "1"))
    if (selected != running
            or [a for a in args if a.startswith("root=")] != [f"root=PARTUUID={partuuid}"]):
        raise ValueError("the kernel did not boot from the selected slot")
    default = read_record(CARD, "default.env")
    if default not in ("A", "B"):
        default = read_record(CARD, "backup.env")
    if default not in ("A", "B"):
        raise ValueError("cannot read either committed slot record")
    trial = running != default
    if trial and consumed != "1":
        raise ValueError("a non-default root booted without consuming a trial")
    return {"running": running, "default": default, "trial": trial,
            "pending": read_record(CARD, "try.env")}


def heal_committed(default):
    stored = read_record(CARD, "default.env")
    backup = read_record(CARD, "backup.env")
    if stored != default:
        if stored in ("A", "B") or backup != default:
            raise ValueError("no consistent committed slot record")
        # Keep the only valid backup intact until a second durable copy exists.
        write_record(CARD, "default.env", default)
    if backup != default:
        write_record(CARD, "backup.env", default)


def prepare_update():
    state = boot_status()
    if state["trial"] or state["pending"] in ("A", "B"):
        raise ValueError("a trial is already armed or running")
    heal_committed(state["default"])


def run(action):
    state = boot_status()
    if action == "status":
        print(json.dumps(state))
    elif action == "trial":
        if state["trial"] or state["pending"] in ("A", "B"):
            raise ValueError("a trial is already armed or running")
        # Recover a torn/missing pending record by publishing a new request
        # only when the operator actually asks for another trial.
        heal_committed(state["default"])
        write_record(CARD, "try.env", "B" if state["default"] == "A" else "A")
        try:
            subprocess.run(["/usr/bin/systemctl", "--no-block", "reboot"], check=True)
        except subprocess.CalledProcessError as error:
            # Shutdown can signal this helper after systemd already accepted
            # the job. Leave the durable, accepted request for U-Boot.
            if error.returncode == -signal.SIGTERM:
                return
            write_record(CARD, "try.env", "clear")
            raise
        except OSError:
            write_record(CARD, "try.env", "clear")
            raise
    elif action == "confirm":
        if not state["trial"] or state["pending"] != "clear":
            raise ValueError("only a consumed, running trial can be confirmed")
        heal_committed(state["default"])
        write_record(CARD, "default.env", state["running"])
        write_record(CARD, "backup.env", state["running"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("init-card", help="assemble selector files in an extracted card directory")
    init.add_argument("card", type=Path)
    init.add_argument("root_a", help="GPT unique partition identifier of ROOT_A")
    init.add_argument("root_b", help="GPT unique partition identifier of ROOT_B")
    boot = commands.add_parser("configure-boot", help="configure the extracted /boot of one root")
    boot.add_argument("boot", type=Path)
    boot.add_argument("slot", choices=("A", "B"))
    commands.add_parser("status")
    commands.add_parser("trial", help="reboot into the other slot once")
    commands.add_parser("confirm", help="make the running trial slot the default")
    args = parser.parse_args()
    try:
        if args.action == "init-card":
            init_card(args.card, args.root_a, args.root_b)
        elif args.action == "configure-boot":
            configure_boot(args.boot, args.slot)
        else:
            run(args.action)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
