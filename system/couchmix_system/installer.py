#!/usr/bin/python3 -I
"""Live USB discovery, controller service and root-owned disk installer."""
from collections import deque
from contextlib import ExitStack, contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import uuid

HELPER = "/usr/local/libexec/couchmix-install-disk"
SLOT = "/usr/local/lib/couchmix-updater/board_slot.py"
RELEASE = Path("/etc/couchmix-release")
LOCK = Path("/run/couchmix-install.lock")
MARKER = Path("/var/lib/couchmix/installed-to-disk")
PAYLOAD = Path("/usr/share/couchmix/installer/rootfs.img.zst")
CARD = Path("/boot/couchmix-card")
PRESEED = Path("/var/lib/couchmix-installer/preseed")
PRESEEDS = ("couchmix-wifi.json", "couchmix-dev.pub", "couchmix-dev.secret", "couchmix-system-dev")
LIVE_BLUETOOTH = Path("/var/lib/bluetooth")
LIVE_NM_CONNECTIONS = Path("/etc/NetworkManager/system-connections")
LIVE_WIFI_COUNTRY = Path("/data/system/wifi-country")
STATE_FILE_MAX = 65536
ESP_SIZE = 512 << 20
SLOT_SIZE = 4 << 30
MIN_SIZE = (2 << 20) + ESP_SIZE + 2 * SLOT_SIZE + (256 << 20)
ESP_TYPE = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
LINUX_TYPE = "0fc63daf-8483-4772-8e79-3d69d8477de4"
LABELS = ("COUCHMIX", "ROOT_A", "ROOT_B", "DATA")


def live_release():
    return (not MARKER.exists() and RELEASE.is_file()
            and "LAYOUT=live_usb" in RELEASE.read_text().splitlines())


def nodes(disk):
    yield disk
    for child in disk.get("children", []):
        yield from nodes(child)


def ab_partitions(disk):
    parts = sorted(disk.get("children", []), key=lambda p: int(p.get("partn") or 0))
    if (disk.get("pttype") != "gpt" or len(parts) != 4
            or [p.get("partlabel") for p in parts] != list(LABELS)
            or [p.get("partn") for p in parts] != [1, 2, 3, 4]
            or [p.get("parttype") for p in parts] != [ESP_TYPE] + [LINUX_TYPE] * 3
            or [int(p["size"]) for p in parts[:3]] != [ESP_SIZE, SLOT_SIZE, SLOT_SIZE]):
        return []
    # Kernel partition starts (lsblk START) are in units of 512 bytes, even
    # on a 4Kn disk. Overlapping GPT entries could otherwise send slot writes
    # into DATA despite the labels, partition numbers and sizes all matching.
    end = 512
    for p in parts:
        if p.get("start") is None or int(p["start"]) * 512 < end:
            return []
        end = int(p["start"]) * 512 + int(p["size"])
    try:
        ids = {uuid.UUID(p.get("partuuid") or "") for p in parts}
    except ValueError:
        return []
    return parts if end <= int(disk["size"]) and len(ids) == 4 else []


def repair_layout(disk):
    parts = ab_partitions(disk)
    return bool(parts and parts[3].get("fstype") == "ext4")


def booted_usb(devices):
    roots = [d for d in devices if any("/" in (n.get("mountpoints") or ()) for n in nodes(d))]
    if len(roots) != 1:
        return False
    root = roots[0]
    if root.get("type") != "disk" or root.get("tran") != "usb" or root.get("pttype") != "gpt":
        return False
    parts = root.get("children") or []
    return (len(parts) == 2
            and any(p.get("partlabel") == "COUCHMIX_LIVE" and "/" in (p.get("mountpoints") or ()) for p in parts)
            and any(p.get("partlabel") == "COUCHMIX_USB" and str(CARD) in (p.get("mountpoints") or ()) for p in parts))


def eligible_disks(devices):
    if not booted_usb(devices):
        return []
    out = []
    for disk in devices:
        if (disk.get("type") != "disk" or disk.get("tran") not in ("ata", "sata", "nvme")
                or disk.get("rm") or int(disk["size"]) < MIN_SIZE
                or not str(disk.get("diskseq") or "").isdecimal()
                or any(n.get("ro") or any(n.get("mountpoints") or ())
                       or n.get("type") not in ("disk", "part") for n in nodes(disk))):
            continue
        identity = f"{disk['maj:min']}:{disk['diskseq']}:{disk.get('wwn') or disk.get('serial') or ''}"
        out.append({"path": disk["path"], "model": (disk.get("model") or "Internal disk").strip(),
                    "size": int(disk["size"]), "id": identity, "repair": repair_layout(disk)})
    return out


def device_tree():
    columns = ("PATH,TYPE,TRAN,RM,RO,SIZE,MODEL,MOUNTPOINTS,MAJ:MIN,WWN,SERIAL,"
               "PTTYPE,PARTN,PARTTYPE,PARTLABEL,PARTUUID,FSTYPE,START")
    out = subprocess.check_output(["lsblk", "-bJT", "-o", columns], text=True, timeout=8)
    devices = json.loads(out)["blockdevices"]
    for disk in devices:
        seq = Path("/sys/dev/block") / disk["maj:min"] / "diskseq"
        try:
            disk["diskseq"] = seq.read_text().strip()
        except FileNotFoundError:
            pass
    return devices


def disks():
    return eligible_disks(device_tree()) if live_release() else []


def selected(target, identity):
    devices = device_tree() if live_release() else []
    if not any(d["path"] == target and d["id"] == identity for d in eligible_disks(devices)):
        raise ValueError("The selected disk changed, is in use, or this is not a live USB boot.")
    return next(d for d in devices if d["path"] == target)


def run(*args, **kwargs):
    return subprocess.run(args, check=True, stdout=sys.stderr, **kwargs)


def report(progress, message):
    print(json.dumps({"progress": progress, "message": message}), flush=True)


@contextmanager
def pin_device(node):
    # Use the opened device for every destructive command. A recycled /dev
    # name after disconnection must never redirect an in-flight installation.
    fd = os.open(node["path"], os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if not stat.S_ISBLK(st.st_mode) or f"{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}" != node["maj:min"]:
            raise ValueError("The selected device changed.")
        # Linux BLKGETDISKSEQ returns the parent disk's generation for partitions too.
        generation = int.from_bytes(fcntl.ioctl(fd, 0x80081280, bytes(8)), sys.byteorder)
        if str(generation) != str(node["diskseq"]):
            raise ValueError("The selected device was disconnected.")
        yield f"/proc/{os.getpid()}/fd/{fd}"
    finally:
        os.close(fd)


@contextmanager
def mounted(device, path, fs):
    path.mkdir(exist_ok=True, parents=True)
    options = "nosuid,nodev,noexec,umask=0077" if fs == "vfat" else "defaults"
    run("mount", "-t", fs, "-o", options, device, path)
    try:
        yield path
    finally:
        run("umount", path)


@contextmanager
def mounted_esp(device, target, repair, fstype):
    with ExitStack() as mounts:
        esp = None
        if repair and fstype == "vfat":
            # Attempt recovery first to retain preseeds and the no-downgrade
            # history for EFI binaries. Only a failed mount triggers a reformat.
            subprocess.run(["fsck.vfat", "-a", device], stdout=sys.stderr)
            try:
                esp = mounts.enter_context(mounted(device, target, "vfat"))
            except subprocess.CalledProcessError as exc:
                if exc.cmd[0] != "mount":
                    raise
        if esp is None:
            run("mkfs.vfat", "-F32", "-n", "COUCHMIX", device)
            esp = mounts.enter_context(mounted(device, target, "vfat"))
        yield esp


def partition(device):
    table = ("label: gpt\n"
             "size=512MiB,type=U,name=COUCHMIX\n"
             "size=4GiB,type=L,name=ROOT_A\n"
             "size=4GiB,type=L,name=ROOT_B\n"
             "type=L,name=DATA\n")
    run("sfdisk", "--lock=yes", "--wipe", "always", "--wipe-partitions", "always", device,
        input=table, text=True)
    run("udevadm", "settle")


def cache_preseeds():
    # Developer-mode first boot consumes prepared Wi-Fi and pairing files.
    # Keep a root-only copy on the live USB so preseeds survive Try-from-USB
    # reboots before installing to internal storage.
    if not live_release():
        return
    if not any((CARD / name).exists() for name in PRESEEDS):
        return
    PRESEED.mkdir(parents=True, mode=0o700, exist_ok=True)
    PRESEED.chmod(0o700)
    for name in PRESEEDS:
        src = CARD / name
        if not src.is_file() or src.stat().st_size > 65536:
            # A newly prepared USB may explicitly omit system access or SSH keys.
            (PRESEED / name).unlink(missing_ok=True)
        else:
            with tempfile.NamedTemporaryFile(dir=PRESEED, delete=False) as dst:
                try:
                    with src.open("rb") as f:
                        shutil.copyfileobj(f, dst)
                    dst.flush()
                    os.fsync(dst.fileno())
                    os.replace(dst.name, PRESEED / name)
                finally:
                    Path(dst.name).unlink(missing_ok=True)


def _copy_private_file(src, dst, mode):
    if src.is_symlink() or not src.is_file():
        return
    st = src.stat()
    if st.st_size > STATE_FILE_MAX:
        return
    dst.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dst.parent, delete=False) as out:
        try:
            os.fchmod(out.fileno(), mode)
            with src.open("rb") as f:
                shutil.copyfileobj(f, out)
            out.flush()
            os.fsync(out.fileno())
            os.replace(out.name, dst)
        finally:
            Path(out.name).unlink(missing_ok=True)


def _copy_private_tree(src, dst, *, dir_mode=0o700, file_mode=0o600, max_depth=4):
    if src.is_symlink() or not src.is_dir() or max_depth < 0:
        return
    dst.mkdir(parents=True, mode=dir_mode, exist_ok=True)
    dst.chmod(dir_mode)
    for entry in sorted(src.iterdir()):
        if entry.is_symlink():
            continue
        target = dst / entry.name
        if entry.is_dir():
            _copy_private_tree(entry, target, dir_mode=dir_mode, file_mode=file_mode, max_depth=max_depth - 1)
        elif entry.is_file():
            _copy_private_file(entry, target, file_mode)


def copy_live_state(data_root):
    """Carry over controller pairings, saved Wi-Fi networks, and Wi-Fi country
    configured during the live USB session into a freshly initialized DATA."""
    system = data_root / "system"
    if LIVE_BLUETOOTH.is_dir() and not LIVE_BLUETOOTH.is_symlink():
        _copy_private_tree(LIVE_BLUETOOTH, system / "bluetooth", dir_mode=0o700, file_mode=0o600)
    if LIVE_NM_CONNECTIONS.is_dir() and not LIVE_NM_CONNECTIONS.is_symlink():
        nm_dst = system / "nm/system-connections"
        nm_dst.mkdir(parents=True, mode=0o700, exist_ok=True)
        nm_dst.chmod(0o700)
        for entry in sorted(LIVE_NM_CONNECTIONS.iterdir()):
            if entry.name.endswith(".nmconnection"):
                _copy_private_file(entry, nm_dst / entry.name, 0o600)
    if LIVE_WIFI_COUNTRY.is_file() and not LIVE_WIFI_COUNTRY.is_symlink():
        try:
            country = LIVE_WIFI_COUNTRY.read_text(encoding="ascii").strip()
        except (OSError, UnicodeDecodeError):
            country = ""
        if re.fullmatch(r"[A-Z]{2}", country):
            target = system / "wifi-country"
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
                try:
                    os.fchmod(out.fileno(), 0o644)
                    out.write((country + "\n").encode("ascii"))
                    out.flush()
                    os.fsync(out.fileno())
                    os.replace(out.name, target)
                finally:
                    Path(out.name).unlink(missing_ok=True)


def copy_preseeds(esp):
    for name in PRESEEDS:
        for source in (CARD, PRESEED):
            src = source / name
            if src.is_file() and src.stat().st_size <= 65536:
                shutil.copyfile(src, esp / name)
                break


def mark_repaired(root, esp):
    fields = dict(line.split("=", 1) for line in (root / "etc/couchmix-release").read_text().splitlines() if "=" in line)
    version = fields.get("VERSION", "")
    if fields.get("SLOT") != "A" or not re.fullmatch(r"[A-Za-z0-9.+-]{1,120}", version):
        raise ValueError("The restored root has no valid Slot A release identity.")
    with tempfile.NamedTemporaryFile(dir=esp, delete=False) as tmp:
        try:
            tmp.write((version + "\n").encode("ascii"))
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, esp / "couchmix-repaired")
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def write_slot(device):
    with open(device, "r+b", buffering=0) as output:
        subprocess.run(["zstd", "-dc", "--", PAYLOAD], stdout=output, check=True)
        if output.tell() != SLOT_SIZE:
            raise ValueError("The installer payload did not fill the expected 4 GiB root partition.")
        os.fsync(output.fileno())
    run("tune2fs", "-U", "random", "-L", "ROOT_A", device)


def boot_entry(disk, esp_uuid):
    # Reuse only the entry for this ESP and shim. Multiple installed disks
    # may legitimately have boot entries with the same display name.
    output = subprocess.check_output(["efibootmgr", "-v"], text=True)
    matches = [line for line in output.splitlines()
               if re.match(r"^Boot[0-9a-fA-F]{4}\*?\s+Couchmix\s", line)
               and f"hd(1,gpt,{esp_uuid.lower()}," in line.lower()
               and r"\efi\debian\shimx64.efi" in line.lower()]
    if not matches:
        run("efibootmgr", "--create", "--disk", disk, "--part", "1", "--label", "Couchmix",
            "--loader", r"\EFI\debian\shimx64.efi")
        return
    number = matches[0][4:8]
    order = re.search(r"(?m)^BootOrder:\s*([0-9a-fA-F,]+)", output)
    old = order[1].split(",") if order else []
    run("efibootmgr", "--bootnum", number, "--active")
    if not old or old[0] != number:
        run("efibootmgr", "--bootorder", ",".join([number] + [n for n in old if n != number]))


def install(target, identity, repair=False):
    with LOCK.open("a") as lock, tempfile.TemporaryDirectory(dir=LOCK.parent) as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        disk = selected(target, identity)
        if repair and not repair_layout(disk):
            raise ValueError("Repair requires an existing Couchmix A/B disk with an ext4 DATA partition.")
        # Validate the complete compressed stream before changing any target bytes.
        run("zstd", "--test", "--quiet", "--", PAYLOAD)
        with ExitStack() as held:
            device = held.enter_context(pin_device(disk))
            selected(target, identity)
            if not repair:
                report(4, "Partitioning " + target)
                partition(device)
            disk = selected(target, identity)
            parts = ab_partitions(disk)
            if not parts or (repair and not repair_layout(disk)):
                raise ValueError("The selected disk does not have the required partition layout.")
            # In repair mode this process never even opens the DATA partition.
            devices = [held.enter_context(pin_device({**p, "diskseq": disk["diskseq"]}))
                       for p in (parts[:3] if repair else parts)]
            report(15, "Writing the operating system")
            write_slot(devices[1])
            if not repair:
                run("mkfs.ext4", "-q", "-F", "-m0", "-L", "DATA", devices[3])
            with mounted(devices[1], Path(tmp) / "root", "ext4") as root:
                marker = root / MARKER.relative_to("/")
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch()
                if not repair:
                    report(60, "Preparing game and settings storage")
                    with mounted(devices[3], root / "data", "ext4"):
                        # The pristine image already ran couchmix-data configure.
                        # ssh-keygen needs /dev/null and kernel randomness in the chroot.
                        run("mount", "--bind", "/dev", root / "dev")
                        try:
                            run("chroot", root, "/usr/local/libexec/couchmix-data", "init")
                        finally:
                            run("umount", root / "dev")
                        copy_live_state(root / "data")
                run("sync", "-f", root)
                with mounted_esp(devices[0], Path(tmp) / "esp", repair, parts[0].get("fstype")) as esp:
                    report(75, "Updating signed UEFI boot files")
                    uuids = [str(uuid.UUID(p["partuuid"])) for p in parts]
                    run("/usr/bin/python3", "-I", SLOT, "init-card", esp, uuids[1], uuids[2], "--root", root)
                    shutil.copyfile(CARD / "couchmix-boot.txt", esp / "couchmix-boot.txt")
                    if repair:
                        # The next installed boot reconciles its own DATA journal.
                        mark_repaired(root, esp)
                    else:
                        copy_preseeds(esp)
                    run("sync", "-f", esp)
            boot_note = ""
            try:
                boot_entry(device, uuids[0])
            except (OSError, subprocess.CalledProcessError) as exc:
                # The ESP carries the signed \EFI\BOOT\BOOTX64.EFI fallback, so
                # restricted firmware that rejects NVRAM writes still boots.
                print(f"Firmware boot entry unavailable, using the signed fallback loader: {exc}", file=sys.stderr)
                boot_note = " If prompted, select the internal drive in the UEFI boot menu."
            # B may be the only bootable committed root until A, the signed
            # boot files and the new selector have all reached stable storage.
            report(90, "Clearing the standby OS slot")
            run("dd", "if=/dev/zero", "of=" + devices[2], "bs=16M", "count=256", "conv=fsync", "status=none")
        report(100, "Shut down your console, unplug the USB drive, then turn it back on." + boot_note)


class Installer:
    def __init__(self, changed):
        self.changed = changed
        self.lock = threading.Lock()
        self.status = dict(available=False, disks=[], phase="ready", message="", progress=0)
        self.refresh()

    def refresh(self):
        with self.lock:
            if self.status["phase"] in ("installing", "done"):
                return
            try:
                tree = device_tree() if live_release() else []
                drives = eligible_disks(tree)
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                self.status.update(available=False, disks=[], message=str(exc))
            else:
                self.status.update(available=booted_usb(tree), disks=drives)

    def wire(self):
        with self.lock:
            return self.status.copy()

    def start(self, msg):
        with self.lock:
            if self.status["phase"] in ("installing", "done"):
                return {"ok": False, "error": "Installation is already in progress or complete."}
            disk = next((d for d in self.status["disks"] if d["path"] == msg.get("target")), None)
            if not disk or msg.get("confirm") is not True or msg.get("id") != disk["id"]:
                return {"ok": False, "error": "Select and confirm an available disk."}
            repair = msg.get("repair", False)
            if not isinstance(repair, bool) or repair and not disk.get("repair"):
                return {"ok": False, "error": "Repair requires a Couchmix A/B drive."}
            self.status.update(phase="installing", message="Starting installer", progress=0)
        threading.Thread(target=self._worker, args=(disk, repair), daemon=True).start()
        return {"ok": True, "installer": self.wire()}

    def _worker(self, disk, repair):
        args = ["--repair"] if repair else []
        detail = deque(maxlen=3)
        failure = ""
        try:
            with subprocess.Popen(["pkexec", "--disable-internal-agent", HELPER, *args, disk["path"], disk["id"]],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace") as proc:
                for line in iter(lambda: proc.stdout.readline(2048), ""):
                    try:
                        event = json.loads(line)
                    except ValueError:
                        event = None
                    if isinstance(event, dict) and "error" in event:
                        failure = str(event["error"])[:350]
                    elif isinstance(event, dict) and "message" in event and isinstance(event.get("progress"), int):
                        with self.lock:
                            self.status.update(message=str(event["message"])[:350], progress=event["progress"])
                        self.changed()
                    elif line.strip():
                        detail.append(" ".join(line.split())[-200:])
                code = proc.wait()
                if code:
                    reason = failure or ("Installation authorization failed." if code in (126, 127)
                                         else f"The disk installer failed (exit {code}).")
                    if detail:
                        reason += " " + " ".join(detail)[-250:]
                    raise RuntimeError(reason)
            with self.lock:
                self.status.update(phase="done")
        except (OSError, ValueError, RuntimeError) as exc:
            with self.lock:
                self.status.update(phase="error", message=str(exc)[:640])
        self.changed()


if __name__ == "__main__":
    args = sys.argv[1:]
    try:
        if args == ["--list"]:
            print(json.dumps(disks()))
        elif args == ["--live"]:
            sys.exit(0 if disks() else 1)
        elif args == ["--cache-preseed"] and os.geteuid() == 0:
            cache_preseeds()
        else:
            repair = args[:1] == ["--repair"]
            if repair:
                args = args[1:]
            if len(args) != 2 or os.geteuid() != 0:
                sys.exit("Usage: couchmix-install-disk [--repair] DEVICE ID (as root)")
            install(*args, repair=repair)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc)[:350]}), flush=True)
        sys.exit(1)
