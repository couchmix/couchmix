#!/usr/bin/python3 -I
"""Debian signed UEFI A/B selector for installed x86_64 consoles."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
from uuid import UUID

CARD = Path("/boot/couchmix-card")
CMDLINE = Path("/proc/cmdline")
STATE_DIR = Path("EFI/couchmix")
GRUB_HEADER = b"# GRUB Environment Block\n"
# New GRUB and MokManager must be in place before shim can apply newer SBAT policy.
SIGNED = (
    ("grub-efi-amd64-signed", "usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed", "grubx64.efi"),
    ("shim-helpers-amd64-signed", "usr/lib/shim/mmx64.efi.signed", "mmx64.efi"),
    ("shim-signed", "usr/lib/shim/shimx64.efi.signed", "shimx64.efi"),
)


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


def read_efi_versions(path):
    """Fail closed if version history cannot establish the no-downgrade floor."""
    try:
        records = json.loads(path.read_bytes())
        for package, _, _ in SIGNED:
            current = records[package]
            for record in [current] + ([current["previous"]] if "previous" in current else []):
                if (not re.fullmatch(r"(?:[0-9]+:)?[0-9][A-Za-z0-9.+:~-]*", record["version"])
                        or not re.fullmatch(r"[0-9a-f]{64}", record["sha256"])
                        or subprocess.run(["dpkg", "--validate-version", record["version"]],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode):
                    raise ValueError("invalid EFI version or digest")
        return records
    except FileNotFoundError:
        return None
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"Invalid EFI version history in {path}; restore this file from backup and retry") from error


def refresh_efi(card, root):
    """Install signed binaries monotonically, including on repair or rollback."""
    manifest = card / STATE_DIR / "efi-versions.json"
    versions = read_efi_versions(manifest)
    pending = {}
    complete = {}
    sources = {}
    for package, source, name in SIGNED:
        result = subprocess.run(["dpkg-query", f"--admindir={root}/var/lib/dpkg", "-W",
                                 "-f=${db:Status-Abbrev} ${Version}", package],
                                check=True, capture_output=True, text=True)
        if not result.stdout.startswith("ii "):
            raise ValueError(f"{package} is not installed")
        version = result.stdout.split()[-1]
        binary = (root / source).read_bytes()
        # A torn/corrupt source must never replace both boot paths. The dpkg
        # metadata and signed PE files come from the same verified slot image.
        checksums = subprocess.check_output(["dpkg-query", f"--admindir={root}/var/lib/dpkg", "--control-show",
                                             package, "md5sums"], text=True)
        expected = f"{hashlib.md5(binary, usedforsecurity=False).hexdigest()}  {source}"
        if not binary.startswith(b"MZ") or expected not in checksums.splitlines():
            raise ValueError(f"{source} differs from the signed Debian package")
        dests = [card / "EFI/BOOT" / ("BOOTX64.EFI" if name == "shimx64.efi" else name), card / "EFI/debian" / name]
        digest = hashlib.sha256(binary).hexdigest()
        if versions is None and any(dest.is_file() and dest.read_bytes() != binary for dest in dests):
            raise ValueError(f"Missing EFI version history in {manifest}; restore it or use media matching "
                             "the installed signed EFI binaries")
        previous = versions.get(package) if versions is not None else None
        known = None
        if previous:
            # Mid-update the manifest describes both generations. If power
            # failed before any new bytes reached FAT, an older repair USB can
            # still restore the last generation actually present on the ESP.
            installed = [dest.read_bytes() for dest in dests if dest.is_file()]
            by_hash = {hashlib.sha256(data).hexdigest(): data for data in installed}
            for record in (previous, previous.get("previous")):
                if record and record["sha256"] in by_hash:
                    known = {"version": record["version"], "sha256": record["sha256"]}
                    break
            floor = known or previous
            older = subprocess.run(["dpkg", "--compare-versions", version, "lt", floor["version"]])
            if older.returncode not in (0, 1):
                raise ValueError(f"invalid stored EFI version for {package}")
            if older.returncode == 0:
                if known is None:
                    raise ValueError(f"repair requires {package} {floor['version']} or newer")
                binary = by_hash[known["sha256"]]
                digest, version = known["sha256"], known["version"]
        sources[package] = (binary, dests)
        complete[package] = {"version": version, "sha256": digest}
        pending[package] = complete[package]
        if known and known != complete[package]:
            pending[package] = {**complete[package], "previous": known}

    # Persist both identities before replacing a file. At every interruption
    # the newest intact signed copy can reconstruct both paths on the next run.
    if pending != versions:
        durable_write(manifest, (json.dumps(pending, sort_keys=True) + "\n").encode())
    for index in (0, 1):
        for binary, dests in sources.values():
            dest = dests[index]
            if not dest.is_file() or dest.read_bytes() != binary:
                durable_write(dest, binary)
    if complete != pending:
        durable_write(manifest, (json.dumps(complete, sort_keys=True) + "\n").encode())


def init_card(card, root_a, root_b, root):
    root_a, root_b = str(UUID(root_a)), str(UUID(root_b))
    if root_a == root_b:
        raise ValueError("ROOT_A and ROOT_B require distinct GPT partition identifiers")
    refresh_efi(card, root)
    state = card / STATE_DIR
    write_env(state / "slots.cfg", root_a_uuid=root_a, root_b_uuid=root_b)
    write_env(state / "backup.env", backup_record="CMXA")
    write_env(state / "grubenv", committed_slot="A", trial_slot="")
    refresh_menu(card)


def refresh_menu(card):
    config = Path(__file__).with_name("grub.cfg.in").read_bytes()
    for folder in ("BOOT", "debian"):
        path = card / "EFI" / folder / "grub.cfg"
        if not path.exists() or path.read_bytes() != config:
            durable_write(path, config)


def configure_boot(boot, slot):
    kernels = sorted(boot.glob("vmlinuz-*"))
    if len(kernels) != 1:
        raise ValueError("slot must contain exactly one versioned Debian kernel")
    kernel = kernels[0].name
    version = kernel.removeprefix("vmlinuz-")
    if not re.fullmatch(r"[A-Za-z0-9.+~_-]+", version) or not (boot / f"initrd.img-{version}").is_file():
        raise ValueError("slot has no matching kernel/initrd")
    boot_args = (boot / "couchmix-args").read_text().strip()
    if not boot_args or "\n" in boot_args:
        raise ValueError("slot has invalid couchmix-args")
    durable_write(boot / "couchmix-slot.cfg",
                  (f"linux /boot/{kernel} root=PARTUUID=$couchmix_root_uuid ro rootwait {boot_args} "
                   f"cgroup_enable=memory panic=10 oops=panic systemd.crash_action=reboot "
                   f"couchmix.slot={slot} $couchmix_trial_arg\n"
                   f'if [ "$?" = 0 ]; then\n  if initrd /boot/initrd.img-{version}; then boot; fi\nfi\n'
                   'if [ -n "$couchmix_trial_arg" ]; then reboot; fi\nhalt\n').encode())
    (boot / "couchmix-slot.cfg").chmod(0o644)


def mounted(path):
    dev = path.stat().st_dev
    return (Path("/sys/dev/block") / f"{os.major(dev)}:{os.minor(dev)}").resolve(strict=True)


def partition_uuid(part):
    number = (part / "dev").read_text().strip()
    output = subprocess.check_output(["blkid", "-p", "-s", "PART_ENTRY_UUID", "-o", "value",
                                      f"/dev/block/{number}"], text=True)
    return str(UUID(output.strip()))


def boot_status():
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
    if siblings.get(1) != (esp, "COUCHMIX"):
        raise ValueError("running ESP does not match the installed GPT layout")
    running = None
    for number, slot in ((2, "A"), (3, "B")):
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
    refresh = cmds.add_parser("refresh-efi")
    refresh.add_argument("card", type=Path)
    refresh.add_argument("root", type=Path)
    boot = cmds.add_parser("configure-boot")
    boot.add_argument("boot", type=Path)
    boot.add_argument("slot", choices=("A", "B"))
    for action in ("status", "trial", "confirm"):
        cmds.add_parser(action)
    args = parser.parse_args()
    try:
        if args.action == "init-card":
            init_card(args.card, args.root_a, args.root_b, args.root)
        elif args.action == "refresh-efi":
            refresh_efi(args.card, args.root)
        elif args.action == "configure-boot":
            configure_boot(args.boot, args.slot)
        else:
            run(args.action)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
