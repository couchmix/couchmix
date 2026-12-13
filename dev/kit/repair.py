"""Repair system slots from a verified OTA release while retaining the mounted card's DATA."""
from contextlib import contextmanager
import importlib.resources
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

from cli_common import Fail, say
from . import fat, flash_host, flash_image
from .artifacts import _release_stream, cache_root

# The installed zipapp includes the same verifier and delta codec as the console.
_source_console = Path(__file__).resolve().parents[2] / "console"
if Path(__file__).is_file() and (_source_console / "updater/artifacts.py").is_file():
    sys.path.insert(0, str(_source_console))
from updater import artifacts, slots

CHUNK = 1024 * 1024
MAX_SLOT = 5 * 1024**3


def stable_tag(board, repo):
    tags = set()
    for page in range(1, flash_image.MAX_RELEASE_PAGES + 1):
        url = f"https://api.github.com/repos/{repo}/releases?per_page=100&page={page}"
        with _release_stream(url) as response:
            releases = json.loads(response.read())
        if not isinstance(releases, list):
            raise Fail("Invalid GitHub release listing")
        for release in releases:
            tag = release.get("tag_name", "")
            if (release.get("draft") or release.get("prerelease") or not artifacts.PUBLIC_TAG.fullmatch(tag)
                    or "-" in tag):
                continue
            names = {asset.get("name") for asset in release.get("assets", [])}
            manifest = artifacts.manifest_name(board, tag)
            if {manifest, manifest + ".sig", f"couchmix-ota-{board}-{tag}.tar.zst"} <= names:
                tags.add(tag)
        if len(releases) < 100:
            break
    if not tags:
        raise Fail(f"No stable signed A/B repair release for {board} is available")
    return max(tags, key=artifacts.semver_key)


def _copy_limited(source, output, limit):
    total = 0
    for chunk in iter(lambda: source.read(CHUNK), b""):
        total += len(chunk)
        if total > limit:
            raise Fail("OTA content exceeds its expected size")
        output.write(chunk)
    return total


def local_identity(bundle):
    match = re.fullmatch(r"couchmix-ota-([a-z0-9_]+)-(v[^/]+)\.tar\.zst", Path(bundle).name)
    if not match or match[1] not in artifacts.BOARDS or not artifacts.PUBLIC_TAG.fullmatch(match[2]):
        raise Fail("Supply a local couchmix-ota-BOARD-vVERSION.tar.zst bundle with its adjacent signed manifest")
    return match.groups()


@contextmanager
def repair_assets(board, version, sizes, *, local=None, signers=None):
    if signers and not local:
        raise Fail("--repair-signers requires a local repair bundle supplied with --image")
    tag = "v" + version.removeprefix("v") if version is not None else None
    if local:
        local = Path(local)
        found_board, found_tag = local_identity(local)
        if board != found_board or (tag is not None and tag != found_tag):
            raise Fail("Local repair bundle does not match the requested board and release")
        tag = found_tag
        def fetch(name):
            return (local.parent / name).open("rb")
    else:
        repo = flash_image.repository()
        tag = tag or stable_tag(board, repo)
        def fetch(name):
            return _release_stream(f"https://github.com/{repo}/releases/download/{tag}/{name}")
    if not artifacts.PUBLIC_TAG.fullmatch(tag):
        raise Fail("Repair version must be a stable, beta, or rc release version")
    name = artifacts.manifest_name(board, tag)
    with fetch(name) as stream:
        raw = stream.read(artifacts.MAX_MANIFEST + 1)
    with fetch(name + ".sig") as stream:
        signature = stream.read(4097)
    if signers:
        resource = Path(signers).resolve(strict=True)
    else:
        resource = importlib.resources.files("kit").joinpath("update-signers")
        if not resource.is_file() and Path(__file__).is_file():
            resource = Path(__file__).resolve().parents[2] / "image/update-keys/update-signers"
    with importlib.resources.as_file(resource) as trusted:
        manifest = artifacts.verify_manifest(raw, signature, trusted)
    if manifest["tag"] != tag or manifest["board"] != board:
        raise Fail("Signed repair manifest does not match the requested board and release")
    decoder = repair_decoder()
    # The compressed file is removed before ROCK USB needs a temporary FAT
    # readback. Reserve whichever of those two files is larger.
    required = sum(sizes.values()) + max(manifest["size"], 128 * CHUNK if board in flash_image.RK_BOARDS else 0) + 16 * CHUNK
    with repair_workspace(required) as work:
        bundle = work / manifest["asset"]
        say(f"{'Reading' if local else 'Downloading'} the signed {board} repair release {tag} …")
        with fetch(manifest["asset"]) as stream, bundle.open("xb") as dest:
            _copy_limited(stream, dest, manifest["size"])
        artifacts.verify_bundle(bundle, manifest)
        images = unpack_slots(bundle, board, sizes, work, decoder)
        bundle.unlink()
        yield tag, images


@contextmanager
def repair_workspace(required):
    from . import flash
    candidates = [Path(os.environ["TMPDIR"])] if os.environ.get("TMPDIR") else []
    candidates.append(cache_root() / "repair")
    details = []
    for directory in candidates:
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            free = shutil.disk_usage(directory).free
            if free >= required:
                stage = tempfile.TemporaryDirectory(prefix="couchmix-repair-", dir=directory)
                break
            details.append(f"{directory} has {free / 1024**3:.2f} GiB")
        except OSError as exc:
            details.append(f"{directory}: {exc}")
    else:
        raise Fail(f"Repair needs {required / 1024**3:.2f} GiB of free staging space. "
                   f"Set TMPDIR to a drive with enough space. Checked {', '.join(details)}")
    with stage as name:
        path = Path(name)
        if os.name == "nt":
            flash.private_windows_stage(path)
        yield path


def _extract_tar(archive, board, sizes, work):
    entries = iter(archive)
    images = {}
    for group in (["rootfs", "boot"] if board == "pi5" else ["rootfs"]):
        label = "ROOT" if group == "rootfs" else "BOOT"
        size = sizes[label + "_A"]
        base, other = work / (group + ".img"), work / (group + "-b.img")
        entry = next(entries, None)
        if (entry is None or entry.name != base.name or not entry.isreg() or entry.size != size or
                not 0 < size <= MAX_SLOT or size % 512 or sizes[label + "_B"] != size):
            raise Fail(f"Signed {label} image does not match the selected A/B layout")
        with archive.extractfile(entry) as source, base.open("xb") as first, other.open("xb") as second:
            remaining = size
            while remaining:
                block = source.read(min(CHUNK, remaining))
                if not block:
                    raise Fail("Truncated signed OTA image")
                first.write(block)
                second.write(block)
                remaining -= len(block)
        entry = next(entries, None)
        if (entry is None or entry.name != group + "-b.delta" or not entry.isreg() or
                not 0 < entry.size <= size + 64 * CHUNK):
            raise Fail("Missing or invalid B slot delta in signed OTA archive")
        with archive.extractfile(entry) as delta, other.open("r+b") as target:
            slots.patch_stream(target, delta, size)
        images[label + "_A"], images[label + "_B"] = base, other
    if next(entries, None) is not None:
        raise Fail("Unexpected trailing file in signed OTA archive")
    return images


def repair_decoder():
    try:
        from compression import zstd
    except ImportError:
        pass
    else:
        return "python", None
    program = shutil.which("zstd")
    if program:
        return "zstd", program
    tar = shutil.which("bsdtar") or shutil.which("tar")
    if tar:
        # One zstd frame containing an empty tar (two zero-filled records).
        # Some OS tar binaries lack a zstd decoder. Probe before downloading.
        probe = bytes.fromhex("28b52ffd04584d00001000000100fb2b8005cdac85f0")
        result = subprocess.run([tar, "-cf", "-", "@-"], input=probe, capture_output=True, timeout=15)
        if not result.returncode and result.stdout.startswith(bytes(1024)):
            return "tar", tar
    raise Fail("Repair requires zstd. Install the zstd command on PATH or run the kit with a zstd-enabled Python 3.14 or newer.")


def unpack_slots(bundle, board, sizes, work, decoder):
    method, program = decoder
    if method == "python":
        with tarfile.open(bundle, "r|zst") as archive:
            return _extract_tar(archive, board, sizes, work)
    # bsdtar's @archive copies its entries to stdout as one uncompressed tar
    # stream. The same member and size checks apply on all platforms.
    command = ([program, "-qdc", "--", str(bundle)] if method == "zstd"
               else [program, "-cf", "-", "@" + str(bundle)])
    with subprocess.Popen(command, stdout=subprocess.PIPE) as proc:
        with proc.stdout as source:
            with tarfile.open(fileobj=source, mode="r|") as archive:
                images = _extract_tar(archive, board, sizes, work)
            while source.read(CHUNK):
                pass
        if proc.wait():
            raise Fail("Could not decompress signed zstd bundle")
    return images


def labels(board):
    if board not in artifacts.BOARDS:
        raise Fail("Unknown repair board")
    return ["ROOT_B", "ROOT_A"] + (["BOOT_B", "BOOT_A"] if board == "pi5" else [])


def checked_sizes(board, sizes, capacity):
    if (set(sizes) != set(labels(board)) or sum(sizes.values()) >= capacity or
            any(size <= 0 or size > MAX_SLOT or size % 512 or sizes[label[:-1] + "A"] != size
                for label, size in sizes.items())):
        raise Fail("Selected disk does not have matching A/B slot sizes")
    return sizes


def partition_inventory(disk):
    """Query the OS' read-only view when raw GPT access requires elevation."""
    if sys.platform.startswith("linux"):
        row, = json.loads(flash_host.command("lsblk", "--json", "--bytes", "--tree", "--output",
                                             "NAME,TYPE,PTTYPE,PARTLABEL,SIZE", "--", disk.path))["blockdevices"]
        return row.get("pttype"), [(p.get("partlabel"), int(p["size"])) for p in row.get("children", [])]
    if sys.platform == "darwin":
        info = flash_host._mac_plist("diskutil", "list", "-plist", disk.path)
        row, = info["AllDisksAndPartitions"]
        scheme = {"GUID_partition_scheme": "gpt", "FDisk_partition_scheme": "dos"}.get(row.get("Content"))
        return scheme, [(None, int(p["Size"])) for p in row.get("Partitions", [])]
    from . import flash_host_windows
    number = re.fullmatch(r"\\\\\.\\PhysicalDrive([0-9]+)", disk.path, re.IGNORECASE)
    if not number:
        raise Fail("Invalid Windows disk identifier")
    # Get-Disk can deny a standard account. WMI can still report partition
    # sizes before UAC; an unavailable inventory leaves the full check to UAC.
    records = flash_host_windows._powershell(f"$number={int(number[1])}; " + """
        $drive = Get-Disk -Number $number -ErrorAction SilentlyContinue
        if ($drive) {
            $sizes = @(Get-Partition -DiskNumber $number -ErrorAction SilentlyContinue |
                       Sort-Object PartitionNumber | ForEach-Object { [uint64]$_.Size })
            if ($sizes.Count -eq $drive.NumberOfPartitions) {
                [pscustomobject]@{scheme=[string]$drive.PartitionStyle; sizes=$sizes}
                return
            }
        }
        $hardware = Get-CimInstance Win32_DiskDrive -Filter "Index=$number"
        $parts = @(Get-CimAssociatedInstance -InputObject $hardware -Association Win32_DiskDriveToDiskPartition |
                   Sort-Object StartingOffset)
        if ($parts.Count -eq $hardware.Partitions) {
            [pscustomobject]@{scheme=''; sizes=@($parts | ForEach-Object { [uint64]$_.Size })}
        }""")
    if not records:
        return None, None
    row, = records
    return row["scheme"].lower(), [(None, int(n)) for n in row["sizes"]]


def preflight_disk(disk, board):
    flash_host._same_disk(disk)
    if disk.sector != 512:
        raise Fail("Couchmix repair requires 512-byte logical sectors")
    if sys.platform != "win32":
        # Windows unbuffered DASD handles need an aligned allocation; its OS
        # partition inventory works before UAC without opening a writable disk.
        try:
            source = open(disk.path, "rb", buffering=0)
        except PermissionError:
            pass
        else:
            with source:
                parts = fat.repair_layout(source, disk.size, board)
            return checked_sizes(board, {label: parts[label].size for label in labels(board)}, disk.size)
    scheme, rows = partition_inventory(disk)
    expected = ["COUCHMIX"] + (["BOOT_A", "BOOT_B"] if board == "pi5" else []) + ["ROOT_A", "ROOT_B", "DATA"]
    if scheme and scheme != "gpt":
        raise Fail("A full flash is required for non-GPT media")
    if rows is None:
        # Fixed factory geometry for the current format. The isolated writer
        # re-reads and verifies both GPT copies and labels on every platform.
        sizes = {label: (256 * CHUNK if label.startswith("BOOT") else 4096 * CHUNK) for label in labels(board)}
    else:
        if len(rows) != len(expected) or any(name and name != label for (name, _), label in zip(rows, expected)):
            raise Fail("Expected A/B partitions for the selected board; a full flash is required for legacy media")
        sizes = {label: size for label, (_, size) in zip(expected, rows) if label in labels(board)}
    return checked_sizes(board, sizes, disk.size)


def read_exact(stream, count):
    result = bytearray()
    while len(result) < count:
        data = stream.read(count - len(result))
        if not data:
            raise Fail("Unexpected end of repair data")
        result.extend(data)
    return bytes(result)


def sector_changes(offset, old, new):
    changes = []
    for start in range(0, len(old), CHUNK):
        if old[start:start + CHUNK] == new[start:start + CHUNK]:
            continue
        for pos in range(start, min(start + CHUNK, len(old)), fat.SECTOR):
            block = new[pos:pos + fat.SECTOR]
            if old[pos:pos + fat.SECTOR] != block:
                absolute = offset + pos
                if changes and changes[-1][0] + len(changes[-1][1]) == absolute:
                    changes[-1][1].extend(block)
                else:
                    changes.append((absolute, bytearray(block)))
    return changes


def repair_plan(drive, capacity, board, sizes, version):
    if not artifacts.PUBLIC_TAG.fullmatch("v" + version):
        raise Fail("Invalid repair version")
    parts = fat.repair_layout(drive, capacity, board)
    if set(sizes) != set(labels(board)) or any(parts[name].size != size for name, size in sizes.items()):
        raise Fail("Signed slot image sizes do not match this card's A/B layout; a full flash would be required")
    card = parts["COUCHMIX"]
    drive.seek(card.offset)
    old = read_exact(drive, card.size)
    copy = io.BytesIO(old)
    fat.mark_repaired(copy, card, version)
    marked = copy.getvalue()
    marker_changes = sector_changes(card.offset, old, marked)
    fat.reset_boot_selector(copy, card)
    selector_changes = sector_changes(card.offset, marked, copy.getbuffer())
    return parts, (marker_changes, selector_changes)


def flush(drive):
    drive.flush()
    if hasattr(drive, "fileno"):
        os.fsync(drive.fileno())


def repair_stream(drive, capacity, board, sizes, version, source):
    parts, stages = repair_plan(drive, capacity, board, sizes, version)
    for name in labels(board):
        drive.seek(parts[name].offset)
        left = parts[name].size
        while left:
            block = read_exact(source, min(left, CHUNK))
            flash_host._write_all(drive, block)
            left -= len(block)
    if source.read(1):
        raise Fail("Unexpected trailing repair data")
    flush(drive)
    for changes in stages:
        for offset, value in changes:
            drive.seek(offset)
            flash_host._write_all(drive, value)
        flush(drive)


@contextmanager
def rock_reader(tools, recovery, work, capacity):
    from . import flash
    # Each read-only phase selects its medium once. Before each write the
    # existing rock_write independently re-identifies the device and medium.
    current = flash.rock_device(tools.executable, recovery, work)
    flash.native(tools.executable, ["cs", "1"], current, work)
    with flash.private_file(work, "repair-read.img") as out:
        class Reader:
            data = b""
            cached = 0

            def seek(self, offset):
                self.pos = offset

            def read(self, length):
                if self.pos < 0 or length < 0 or self.pos + length > capacity:
                    raise Fail("Out-of-range RK3588 storage read")
                if not (self.cached <= self.pos and self.pos + length <= self.cached + len(self.data)):
                    # Standard GPT puts its header and primary array in the
                    # first 34 sectors. Read the backup and p1 exactly.
                    self.cached = self.pos // 512 * 512
                    end = (self.pos + length + 511) // 512 * 512
                    if self.pos == 0:
                        end = min(capacity, max(end, 34 * 512))
                    count = (end - self.cached) // 512
                    flash.native(tools.executable, ["rl", str(self.cached // 512), str(count), out], current, work)
                    self.data = out.read_bytes()
                    if len(self.data) != count * 512:
                        raise Fail("Short read from RK3588 storage")
                index = self.pos - self.cached
                self.pos += length
                return self.data[index:index + length]

        yield Reader()


def repair_rock(tools, recovery, work, capacity, board, version, images):
    from . import flash
    sizes = {name: p.stat().st_size for name, p in images.items()}
    with rock_reader(tools, recovery, work, capacity) as reader:
        parts, stages = repair_plan(reader, capacity, board, sizes, version)
    for name in labels(board):
        flash.rock_write(tools, recovery, work, parts[name].start_lba, images[name])
    with flash.private_file(work, "selector-sector.img") as path:
        for changes in stages:
            for offset, value in changes:
                path.write_bytes(value)
                flash.rock_write(tools, recovery, work, offset // 512, path)


def run(args, *, console_factory=None):
    from . import flash, flash_fastboot, flash_tools
    if args.prerelease or args.no_prepare or args.system or args.wifi is not None or args.wifi_hidden or args.wifi_psk_stdin:
        raise Fail("Repair preserves existing provisioning. Use --version to choose a published release or --image for a local OTA bundle.")
    if (getattr(args, "keep_android", None) is not None or getattr(args, "keep_data", False)
            or getattr(args, "repartition", False) or getattr(args, "bootstrap", None)
            or getattr(args, "install_openabl", False) or getattr(args, "panel", None)):
        raise Fail("Repair already preserves COUCHMIX and DATA; remove --keep-android, --keep-data, --repartition, --bootstrap, --install-openabl, and --panel.")
    signers = getattr(args, "repair_signers", None)
    if signers and not args.image:
        raise Fail("--repair-signers requires a local repair bundle supplied with --image")
    local_board = local_identity(args.image)[0] if args.image else None
    if local_board:
        flash.require_board(args.board, local_board)
    requested = args.board or local_board
    if requested == "x86_64":
        raise Fail("Boot the Couchmix live USB on the PC and select Repair Couchmix to keep games, saves and settings.")
    console_arg = getattr(args, "console", None)
    if console_arg and requested and requested not in flash_image.FASTBOOT_BOARDS:
        raise Fail(f"--console is only supported for Fastboot handheld boards ({', '.join(flash_image.FASTBOOT_BOARDS)})")
    if (requested in flash_image.FASTBOOT_BOARDS or console_arg) and args.device:
        raise Fail("Fastboot handheld boards repair internal UFS over USB; remove --device")
    if not shutil.which("ssh-keygen"):
        raise Fail("Repair requires OpenSSH ssh-keygen with -Y support on PATH")
    if not args.yes and not sys.stdin.isatty():
        raise Fail("Use --yes to confirm a repair in a script")

    if console_arg:
        if console_factory is None:
            raise Fail("--console reboot requires a console target")
        console = console_factory()
        console_board, console_serial, _ = flash_fastboot.read_console_layout(console)
        if console_board:
            flash.require_board(requested, console_board)
            board = requested or console_board
        else:
            board = requested
        if board not in flash_image.FASTBOOT_BOARDS:
            raise Fail(f"{console} is running {board or 'an unsupported board'}, not a Fastboot handheld")
        tools = flash_tools.resolve(board)
        sizes = {label: flash_fastboot.ROOT_SLOT_SIZE for label in labels(board)}
        target_name = f"{board} ({console}" + (f", serial {console_serial}" if console_serial else "") + ")"
        with repair_workspace(2 * 1024 * CHUNK) as work:
            try:
                with repair_assets(board, args.version, sizes, local=args.image, signers=signers) as (tag, images):
                    say(f"Repair both {board} system slots on {target_name} to {tag}. Games, saves and settings on DATA will be preserved.")
                    if not args.yes and input("Repair this device? [y/N] ").strip().lower() not in ("y", "yes"):
                        raise Fail("Cancelled before writing")
                    flash_fastboot.reboot_console_to_fastboot(console)
                    recovery, target = flash_fastboot.wait_for_fastboot(
                        tools.executable, work, board=board, serial=console_serial, timeout=90, settle_disappear=False,
                    )
                    flash_fastboot.repair_slots(tools.executable, target, recovery, work, images=images, board=board)
            except (ValueError, OSError, tarfile.TarError, subprocess.SubprocessError) as exc:
                raise Fail(f"Repair failed: {exc}") from exc
        say(f"Repair complete. {board} is rebooting into Couchmix.")
        return 0

    recovery, disk = flash.choose_target(args, board=requested)
    if recovery and recovery.board == "fastboot":
        with repair_workspace(2 * 1024 * CHUNK) as work:
            tools = flash_tools.resolve(requested or flash_image.FASTBOOT_BOARDS[0])
            current = flash.still_connected(recovery)
            flash_fastboot.warn_linux_udev(current)
            target = flash_fastboot.probe(tools.executable, current, work, board=requested)
            stored = flash_fastboot.load_layout(target.serial)
            board = requested or target.board or (stored.get("board") if stored else None)
            if board not in flash_image.FASTBOOT_BOARDS:
                raise Fail(f"Unsupported Fastboot repair board {board!r}")
            if not target.has_couchmix_layout:
                raise Fail(f"{target.serial} does not have the Couchmix A/B UFS partition layout; run a full flash instead")
            sizes = checked_sizes(
                board,
                {label: target.partitions[label] for label in labels(board)},
                sum(target.partitions.values()),
            )
            target_name = f"{board} ({target.product}, serial {target.serial})"
            try:
                with repair_assets(board, args.version, sizes, local=args.image, signers=signers) as (tag, images):
                    say(f"Repair both {board} system slots on {target_name} to {tag}. Games, saves and settings on DATA will be preserved.")
                    if not args.yes and input("Repair this device? [y/N] ").strip().lower() not in ("y", "yes"):
                        raise Fail("Cancelled before writing")
                    flash_fastboot.repair_slots(tools.executable, target, current, work, images=images, board=board)
            except (ValueError, OSError, tarfile.TarError, subprocess.SubprocessError) as exc:
                raise Fail(f"Repair failed: {exc}") from exc
        say(f"Repair complete. {board} is rebooting into Couchmix.")
        return 0

    board = args.board or (recovery.board if recovery else local_board)
    if board is None:
        raise Fail("Select the board for this card with --board pi5, --board rock5c, --board opi5b or --board opi6")
    # The transport workspace holds only loader readback, separate from
    # multi-gigabyte signed release staging.
    with repair_workspace(144 * CHUNK if recovery and board in flash_image.RK_BOARDS else CHUNK) as work:
        rock = recovery and recovery.board == "rk3588"
        if recovery:
            tools = flash_tools.resolve(board)
            flash_tools.ensure_windows_driver(recovery)
            if rock:
                capacity = flash.rock_storage(tools, recovery, work)
                with rock_reader(tools, recovery, work, capacity) as reader:
                    parts = fat.repair_layout(reader, capacity, board)
                sizes = checked_sizes(board, {label: parts[label].size for label in labels(board)}, capacity)
                target_name = f"{board} eMMC over USB {recovery.location}"
            else:
                before = flash_host.list_disks()
                flash.native(tools.executable, ["-d", tools.payload], flash.still_connected(recovery), work, capture=False)
                disk = flash_host.wait_pi_disk(before, location=recovery.location)
        if disk:
            sizes = preflight_disk(disk, board)
            target_name = flash.disk_label(disk)
        try:
            with repair_assets(board, args.version, sizes, local=args.image, signers=signers) as (tag, images):
                say(f"Repair both {board} system slots on {target_name} to {tag}. Games, saves and settings on DATA will be preserved.")
                if not args.yes and input("Repair this device? [y/N] ").strip().lower() not in ("y", "yes"):
                    raise Fail("Cancelled before writing")
                if rock:
                    repair_rock(tools, recovery, work, capacity, board, tag[1:], images)
                else:
                    flash_host.repair_disk(disk, board, tag[1:], images)
        except (ValueError, OSError, tarfile.TarError, subprocess.SubprocessError) as exc:
            raise Fail(f"Repair failed: {exc}") from exc
    say("Repair complete. Disconnect the USB cable or safely remove the card and power on the console.")
    return 0
