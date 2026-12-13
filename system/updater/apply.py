"""Verify, write and specialize an OTA slot within a private mount namespace."""
import contextlib
import hashlib
import os
import re
from pathlib import Path
import stat
import subprocess
import tarfile
import tempfile

import bootargs
import bootdisk
from artifacts import semver_key, verify_manifest
from slots import patch_stream

STAGE = Path("/data/updater/staging")
KEYS = Path("/etc/couchmix/update-keys/update-signers")
CONTROL = Path("/data/system/updater")
MIB = 1024 * 1024


def release_fields(path):
    return dict(line.split("=", 1) for line in path.read_text().splitlines()
                if "=" in line and not line.startswith("#"))


def open_staged(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError(f"staged {name} must be a regular file")
    return os.fdopen(fd, "rb")


@contextlib.contextmanager
def verified_bundle(installed):
    # The two parent directories are created by the image and root-owned. Pin
    # the staging directory as well as each regular input, and reject symlinks.
    directory = os.open(STAGE, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with open_staged(directory, "manifest.json") as raw, open_staged(directory, "manifest.json.sig") as sig:
            manifest = verify_manifest(raw.read(32769), sig.read(32769), KEYS)
        current = semver_key(installed["VERSION"])
        minimum = semver_key(manifest.get("min_from_version"))
        if (installed["BOARD"] != manifest["board"] or current is None
                or semver_key(manifest["version"]) <= current or minimum and current < minimum):
            raise ValueError("release is incompatible with the board or installed version")
        with open_staged(directory, "bundle.tar.zst") as source, tempfile.TemporaryFile(dir=CONTROL) as private:
            if os.fstat(source.fileno()).st_size != manifest["size"]:
                raise ValueError("wrong staged bundle size")
            digest = hashlib.sha256()
            remaining = manifest["size"]
            while remaining:
                data = source.read(min(MIB, remaining))
                if not data:
                    raise ValueError("truncated staged bundle")
                digest.update(data)
                private.write(data)
                remaining -= len(data)
            if source.read(1) or digest.hexdigest() != manifest["sha256"]:
                raise ValueError("staged bundle checksum mismatch")
            # Only this process can modify these exact verified bytes. Even an
            # open writable fd in the user's process cannot change this inode.
            private.seek(0)
            yield manifest, private
    finally:
        os.close(directory)


def inactive_devices(profile, slot):
    if slot not in ("A", "B"):
        raise ValueError("unknown inactive slot")
    root = bootdisk.mounted_partition("/")
    parts = bootdisk.partitions(root)
    devices = []
    for component in profile["boot"]["slots"]:
        part = bootdisk.partition(parts, f"{component}_{slot}")
        if part == root:
            raise ValueError(f"{part.name} is the active root partition")
        devices.append((bootdisk.device_node(part), int((part / "size").read_text()) * 512))
    return devices


def write_archive(archive, targets, slot, progress):
    # Do not extract paths from the tar onto a filesystem. Each verified
    # regular member has one permissible destination and a bounded size.
    expected = []
    for name, (target, size) in zip(("rootfs", "boot"), targets):
        expected.extend([(name + ".img", target, size, False), (name + "-b.delta", target, size, True)])
    total = sum(size for _, size in targets)
    copied = 0
    image_size = 0
    for name, output, capacity, delta in expected:
        member = archive.next()
        if not member or not member.isreg() or member.name != name:
            raise ValueError(f"expected regular slot member {name}")
        if not delta:
            image_size = member.size
            if not (0 < image_size <= capacity) or image_size % 512:
                raise ValueError(f"{name} does not fit the fixed slot capacity")
        if delta and member.size > 2 * image_size:
            raise ValueError(f"oversize {name}")
        with archive.extractfile(member) as data:
            if delta:
                if slot == "B":
                    patch_stream(output, data, image_size)
            else:
                output.seek(0)
                while chunk := data.read(MIB):
                    if output.write(chunk) != len(chunk):
                        raise OSError(f"short slot write while installing {name}")
                    copied += len(chunk)
                    progress(copied / total)
    if archive.next() is not None:
        raise ValueError("unexpected trailing slot member")


def write_devices(bundle, devices, slot, progress):
    with contextlib.ExitStack() as handles:
        targets = []
        for path, size in devices:
            # Linux rejects an exclusive open on a mounted/in-use partition.
            target = handles.enter_context(os.fdopen(os.open(path, os.O_RDWR | os.O_EXCL), "r+b"))
            targets.append((target, size))
        with subprocess.Popen(["zstd", "-dq", "--stdout"], stdin=bundle, stdout=subprocess.PIPE) as decoder:
            try:
                with tarfile.open(mode="r|", fileobj=decoder.stdout) as archive:
                    write_archive(archive, targets, slot, progress)
                # Consume tar padding; zstd's checksum is reported at EOF.
                while decoder.stdout.read(MIB):
                    pass
                if decoder.wait():
                    raise ValueError("invalid compressed slot bundle")
            finally:
                decoder.stdout.close()
                if decoder.poll() is None:
                    decoder.kill()
        for target, _ in targets:
            target.flush()
            os.fsync(target.fileno())


@contextlib.contextmanager
def mount(path, folder, kind):
    subprocess.run(["mount", "-t", kind, "-o", "nodev,nosuid,noexec", path, folder], check=True)
    try:
        yield Path(folder)
    finally:
        subprocess.run(["umount", folder], check=True)


def validate_slot(root, boot, profile, slot, manifest, country):
    release = release_fields(root / "etc/couchmix-release")
    expected = {"BOARD": profile["board"], "SLOT": slot, "LAYOUT": "ab",
                "VERSION": manifest["version"], "REVISION": manifest["revision"]}
    if any(release.get(k) != v for k, v in expected.items()):
        raise ValueError("written slot identity differs from the signed release")
    mounts = [line.split() for line in (root / "etc/fstab").read_text().splitlines()
              if line.strip() and not line.lstrip().startswith("#")]
    for point, label in ([("/", "ROOT_" + slot), ("/data", "DATA"), (profile["boot"]["card_mount"], "COUCHMIX")]
                         + ([("/boot/firmware", "BOOT_" + slot)] if "BOOT" in profile["boot"]["slots"] else [])):
        if [fields[0] for fields in mounts if len(fields) >= 2 and fields[1] == point] != ["PARTLABEL=" + label]:
            raise ValueError(f"written slot has the wrong {point} mount")
    backend = profile["boot"]["karg_backend"]
    config = boot / bootargs.CONFIG_FILES[backend]
    text = config.read_text()
    target = "PARTLABEL=ROOT_" + slot
    if backend == "grub":
        target = "PARTUUID=$couchmix_root_uuid"
        kernel = [line.split() for line in text.splitlines() if re.match(r"^\s*linux(?:efi)?\s", line)]
        if len(kernel) != 1 or [arg for arg in kernel[0] if arg.startswith("couchmix.slot=")] != ["couchmix.slot=" + slot]:
            raise ValueError("written slot boots the wrong root or slot")
    if bootargs.root_targets(backend, text) != [target]:
        raise ValueError("written slot boots the wrong root")
    if country:
        config.write_text(bootargs.set_country(backend, text, country))
    if profile["install"]["method"] == "fastboot":
        # A normal OTA or rollback must never trigger Fastboot repair.
        (root / "etc/couchmix/fastboot-pending").unlink(missing_ok=True)


def check_written(devices, profile, slot, manifest):
    country_path = Path("/data/system/wifi-country")
    country = country_path.read_text().strip() if country_path.exists() else None
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as mounts:
        root = mounts.enter_context(mount(devices[0][0], tmp, "ext4"))
        if "BOOT" in profile["boot"]["slots"]:
            bootdir = mounts.enter_context(tempfile.TemporaryDirectory())
            boot = mounts.enter_context(mount(devices[1][0], bootdir, "vfat"))
        else:
            boot = root / "boot"
        validate_slot(root, boot, profile, slot, manifest, country)
