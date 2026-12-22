"""Flash and provision Couchmix images, keeping user state outside privileged writers."""
from contextlib import ExitStack, contextmanager, nullcontext
import hashlib
import lzma
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
import zlib

from cli_common import Fail, clean_text, say
from . import card, fat, flash_fastboot, flash_host, flash_image, flash_tools
from .artifacts import cache_root

CHUNK = 1024 * 1024
GIB = 1024 * 1024 * 1024
PROGRESS_PREFLIGHT = 256 * CHUNK
CONNECT_BOARD = {
    "pi5": "Pi 5: remove power, hold Power, and plug a USB-C data cable into the computer.",
    "rock5c": ("ROCK 5C: install the eMMC, remove microSD, short the MaskROM pins, connect the top blue "
               "USB-A OTG port to the computer and apply USB-C power. Release the short after detection."),
    "opi5b": "Orange Pi 5B: follow its MaskROM procedure, connect its USB OTG port to the computer and apply power.",
    "odin2portal": ("AYN Odin 2 Portal: power off, hold Volume Down + Power until Fastboot appears, and connect a "
                    "USB-C data cable (or pass --console ID to reboot a running Couchmix console hands-free)."),
    "odin3": ("AYN Odin 3: power off, hold Volume Down + Power until Fastboot appears, and connect a "
              "USB-C data cable (or pass --console ID to reboot a running Couchmix console hands-free)."),
}
CONNECT = (CONNECT_BOARD["pi5"] + "\n" + CONNECT_BOARD["rock5c"] + "\n"
           "Orange Pi 5B: follow its MaskROM procedure and select --board opi5b.\n"
           "AYN Odin 2 Portal / Odin 3: enter Fastboot (Volume Down + Power) and connect USB-C.")
EMMC = "Could not verify RK3588 eMMC. Check the onboard storage or use --device with a microSD reader."


def connect_hint(board):
    return CONNECT_BOARD.get(board, CONNECT)


def show_progress(message):
    if sys.stderr.isatty():
        sys.stderr.write(f"\r{message}")
        sys.stderr.flush()
    else:
        say(message, stream=sys.stderr)


def finish_progress(shown):
    if shown and sys.stderr.isatty():
        sys.stderr.write("\n")
        sys.stderr.flush()


def private_windows_stage(path):
    # Older supported Pythons ignore mode=0700 on Windows. Set an inheritable
    # owner-only ACL before putting credentials into a possibly shared TEMP.
    script = """
$ErrorActionPreference = 'Stop'
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$acl = [System.Security.AccessControl.DirectorySecurity]::new()
$acl.SetSecurityDescriptorSddlForm("D:P(A;OICI;FA;;;$sid)")
[System.IO.Directory]::SetAccessControl($env:COUCHMIX_FLASH_STAGE, $acl)
"""
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-Command", script],
                            env=dict(os.environ, COUCHMIX_FLASH_STAGE=str(path)))
    if result.returncode:
        raise Fail("Windows could not protect the temporary flash directory")


def _read_xz_vli(buf, pos):
    val = 0
    shift = 0
    while pos < len(buf) and shift < 63:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if (b & 0x80) == 0:
            return val, pos
        shift += 7
    raise ValueError("invalid xz vli")


def xz_uncompressed_size(path):
    """Read total uncompressed byte size from XZ stream footers, or None if invalid."""
    try:
        with Path(path).open("rb") as fh:
            pos = fh.seek(0, os.SEEK_END)
            if pos < 24 or pos % 4:
                return None
            total = 0
            while pos > 0:
                padded = 0
                while pos >= 4 and padded < 1024:
                    fh.seek(pos - 4)
                    if fh.read(4) == b"\x00\x00\x00\x00":
                        pos -= 4
                        padded += 1
                    else:
                        break
                if pos == 0:
                    break
                if pos < 24:
                    return None
                fh.seek(pos - 12)
                footer = fh.read(12)
                if footer[10:12] != b"YZ":
                    return None
                crc, back_words = struct.unpack("<II", footer[:8])
                if (zlib.crc32(footer[4:10]) & 0xFFFFFFFF) != crc:
                    return None
                index_size = (back_words + 1) * 4
                index_start = pos - 12 - index_size
                if index_start < 12 or index_size > 16 * CHUNK:
                    return None
                fh.seek(index_start)
                idx = fh.read(index_size)
                if len(idx) != index_size or idx[0] != 0:
                    return None
                if (zlib.crc32(idx[:-4]) & 0xFFFFFFFF) != struct.unpack("<I", idx[-4:])[0]:
                    return None
                count, cursor = _read_xz_vli(idx, 1)
                blocks_bytes = 0
                for _ in range(count):
                    unpadded, cursor = _read_xz_vli(idx, cursor)
                    uncompressed, cursor = _read_xz_vli(idx, cursor)
                    blocks_bytes += (unpadded + 3) & ~3
                    total += uncompressed
                if cursor > index_size - 4 or any(idx[cursor:-4]):
                    return None
                header_start = index_start - blocks_bytes - 12
                if header_start < 0:
                    return None
                fh.seek(header_start)
                if fh.read(6) != b"\xfd7zXZ\x00":
                    return None
                pos = header_start
            return total
    except (OSError, ValueError, struct.error):
        return None


def staging_bytes(path, *, raw_required, fastboot=False):
    """Estimate required free bytes in the temporary flash staging directory."""
    try:
        raw_size = xz_uncompressed_size(path) if path.suffix == ".xz" else path.stat().st_size
    except OSError:
        return 0
    if not raw_size:
        return 0
    headroom = 256 * CHUNK if raw_size >= 256 * CHUNK else 0
    if fastboot:
        sparse_budget = min(raw_size, 4 * GIB)
        return (raw_size if raw_required else 0) + sparse_budget + headroom
    if raw_required:
        return raw_size + (320 * CHUNK if raw_size >= 256 * CHUNK else 0)
    return headroom


@contextmanager
def flash_workspace(required=0):
    candidates = []
    if os.environ.get("TMPDIR"):
        candidates.append(Path(os.environ["TMPDIR"]))
    candidates.append(cache_root() / "flash")
    default_tmp = Path(tempfile.gettempdir())
    if default_tmp not in candidates:
        candidates.append(default_tmp)
    details = []
    for directory in candidates:
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            free = shutil.disk_usage(directory).free
            if free >= required:
                stage = tempfile.TemporaryDirectory(prefix="couchmix-flash-", dir=directory)
                break
            details.append(f"{directory} has {free / GIB:.2f} GiB")
        except OSError as exc:
            details.append(f"{directory}: {exc}")
    else:
        raise Fail(
            f"Flashing needs {required / GIB:.2f} GiB of free staging space. "
            f"Set TMPDIR to a drive with enough space. Checked {', '.join(details)}"
        )
    with stage as name:
        path = Path(name)
        if os.name == "nt":
            private_windows_stage(path)
        yield path


@contextmanager
def private_file(directory, name, *, scrub=True):
    """Native tools reopen paths. Scrub files containing provisioned data."""
    path = directory / name
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        yield path
    finally:
        try:
            if scrub:
                with path.open("r+b", buffering=0) as stream:
                    left = os.fstat(stream.fileno()).st_size
                    zeros = bytes(CHUNK)
                    while left:
                        n = stream.write(zeros[:min(len(zeros), left)])
                        if not n:
                            raise OSError("short write clearing temporary image")
                        left -= n
                    os.fsync(stream.fileno())
        finally:
            path.unlink(missing_ok=True)


def require_board(expected, actual):
    if expected and expected != actual:
        raise Fail(f"board mismatch: selected {expected}, found {actual}")


def confirm(target, yes, system, onboard=False):
    say(f"Erase and replace all data on {target}." + (" Enable passwordless sudo on the console." if system else ""))
    if onboard:
        say("Couchmix comes without warranty. Proceed at your own risk.")
    if not yes:
        if not sys.stdin.isatty():
            raise Fail("use --yes to confirm this operation in a script")
        try:
            answer = input("Erase this device? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            raise Fail("cancelled before writing")


def confirm_prompt(lines, prompt, yes):
    for line in lines:
        say(line)
    if not yes:
        if not sys.stdin.isatty():
            raise Fail("use --yes to confirm this operation in a script")
        try:
            answer = input(f"{prompt} [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            raise Fail("cancelled before writing")


def disk_label(disk):
    return f"{clean_text(disk.model)} ({disk.size:,} bytes, {clean_text(disk.path, 256)})"


def poll_recovery():
    try:
        return flash_host.recovery_devices()
    except flash_host.DiscoveryPending:
        # Do not select a board from a partial USB snapshot.
        return None


def choose_target(args, timeout=120, board=None):
    selected = board or args.board
    if selected in flash_image.FASTBOOT_BOARDS and args.device:
        raise Fail(f"{selected} flashes internal UFS over Fastboot USB; remove --device")
    if args.device:
        return None, flash_host.get_disk(args.device)
    disk_only = selected in flash_image.DISK_ONLY_BOARDS
    devices = [] if disk_only else poll_recovery()
    if devices == [] and selected not in flash_image.FASTBOOT_BOARDS and not args.yes and sys.stdin.isatty():
        disks = flash_host.list_disks()
        if disks:
            if disk_only:
                say("Choose a USB drive or card reader:")
            else:
                say("Choose a card reader / enclosure, or press Enter to wait for a board over USB:")
            for i, disk in enumerate(disks, 1):
                say(f"  {i}. {disk_label(disk)}")
            prompt = "Drive number: " if disk_only else "Drive number or Enter: "
            try:
                answer = input(prompt).strip()
            except EOFError:
                raise Fail("no target selected") from None
            if answer:
                if not answer.isascii() or not answer.isdecimal() or not 1 <= int(answer) <= len(disks):
                    raise Fail("invalid drive selection")
                return None, disks[int(answer) - 1]
    if disk_only:
        raise Fail("no removable USB drive found; plug in a USB drive or card reader, or pass --device PATH")
    if not devices:
        say(connect_hint(selected))
    deadline = time.monotonic() + timeout
    while not devices:
        if time.monotonic() >= deadline:
            if selected in flash_image.FASTBOOT_BOARDS:
                raise Fail(f"no {selected} device found in Fastboot mode; check the USB-C data cable, or pass --console ID")
            raise Fail("no recovery board found; check the USB data cable and power, or use --device PATH")
        time.sleep(0.5)
        devices = poll_recovery()
    if len(devices) != 1:
        raise Fail("connect one recovery board at a time")
    recovery, = devices
    if recovery.board == "rk3588":
        if args.board not in flash_image.RK_BOARDS:
            raise Fail("ROCK 5C and Orange Pi 5B share the same recovery USB ID. "
                       "Check the board and pass --board rock5c or --board opi5b.")
    elif recovery.board == "fastboot":
        if args.board and args.board not in flash_image.FASTBOOT_BOARDS:
            require_board(args.board, recovery.board)
    else:
        require_board(args.board, recovery.board)
    return recovery, None


def still_connected(recovery):
    devices = flash_host.recovery_devices()
    if len(devices) != 1 or (devices[0].board, devices[0].location) != (recovery.board, recovery.location):
        raise Fail("USB target changed; reconnect just the selected board and retry")
    return devices[0]


def native(tool, args, device, work, *, capture=True, timeout=120):
    command = [str(tool), *map(str, args)]
    if sys.platform.startswith("linux") and not device.writable:
        command = flash_host.sudo_argv(command)
    try:
        result = subprocess.run(command, cwd=work, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if capture else None,
                                stderr=subprocess.PIPE if capture else None, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Fail(f"{tool.name} timed out; check the board power and USB data cable") from None
    output = (result.stdout or b"").decode("utf-8", "replace")
    if result.returncode:
        detail = clean_text(((result.stderr or b"").decode("utf-8", "replace") or output)[-1024:], 1024)
        raise Fail(f"{tool.name} {args[0]} failed ({result.returncode}). {detail}".rstrip())
    return output


def rock_device(tool, recovery, work, *, ready=True):
    current = still_connected(recovery)
    listing = native(tool, ["ld"], current, work)
    entries = [line for line in listing.splitlines() if "DevNo=" in line]
    if (len(entries) != 1 or not re.search(r"Vid=0x2207,Pid=0x350b,LocationID=[0-9a-f]+\s+(Maskrom|Loader)\b",
                                           entries[0], re.IGNORECASE)):
        raise Fail("expected a single RK3588 recovery device")
    # rkdeveloptool derives the mode label from bcdUSB. The RK3588 USB plug
    # can still identify as Maskrom after downloading the loader into RAM.
    if ready:
        native(tool, ["td"], current, work, timeout=4)
    return current


def rock_storage(tools, recovery, work):
    exe = tools.executable
    current = rock_device(exe, recovery, work, ready=False)
    try:
        native(exe, ["td"], current, work, timeout=4)
    except Fail:
        # The raw BootROM cannot run storage commands. A retry after cancelling
        # at confirmation can already have a working loader on the same port.
        native(exe, ["db", tools.payload], still_connected(recovery), work)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            devices = poll_recovery()
            if devices:
                if len(devices) != 1 or (devices[0].board, devices[0].location) != (recovery.board, recovery.location):
                    raise Fail("USB target changed while the RK3588 loader was starting")
                if devices[0].needs_driver:
                    flash_tools.ensure_windows_driver(recovery)
                try:
                    current = rock_device(exe, recovery, work)
                    break
                except Fail:
                    pass  # Enumeration can complete before the storage protocol is ready.
            time.sleep(0.4)
        else:
            raise Fail("the RK3588 loader did not respond on its original USB port; check power and retry")
    try:
        native(exe, ["cs", "1"], current, work)
        info = native(exe, ["rfi"], current, work)
    except Fail as exc:
        raise Fail(f"{EMMC} ({exc})") from exc
    sectors = re.search(r"Flash Size:\s*(\d+)\s+Sectors\b", info, re.IGNORECASE)
    if not sectors or not int(sectors[1]):
        raise Fail(EMMC)
    return int(sectors[1]) * 512


def rock_write(tools, recovery, work, start_lba, path):
    current = rock_device(tools.executable, recovery, work)
    # cs reads back the selected medium. Repeat immediately before each write.
    native(tools.executable, ["cs", "1"], current, work)
    native(tools.executable, ["wl", str(start_lba), path], current, work, capture=False, timeout=3600)


def blocks(stream, size):
    while size:
        block = stream.read(min(size, CHUNK))
        if not block:
            raise Fail("image ended early")
        yield block
        size -= len(block)


def prepared_chunks(source, total, part, replacement, check_source):
    check_source()
    source.seek(0)
    if replacement is None:
        yield from blocks(source, total)
    else:
        yield from blocks(source, part.offset)
        with replacement.open("rb") as patched:
            yield from blocks(patched, part.size)
        source.seek(part.offset + part.size)
        yield from blocks(source, total - part.offset - part.size)
    check_source()
    if source.read(1):
        raise Fail("image grew while flashing")


def patch_slice(source, part, files, path):
    source.seek(part.offset)
    with path.open("r+b") as stream:
        for block in blocks(source, part.size):
            stream.write(block)
        fat.patch(stream, part, files, slice_only=True)
        os.fsync(stream.fileno())


def verify_rock_slice(tools, recovery, work, part, expected, readback):
    current = rock_device(tools.executable, recovery, work)
    native(tools.executable, ["rl", str(part.start_lba), str(part.size_lba), readback],
           current, work, capture=False, timeout=300)
    if flash_image.file_digest(expected) != flash_image.file_digest(readback):
        raise Fail("RK3588 card partition read-back differs; retry the flash before booting")


@contextmanager
def opened_image(path, raw_required, work, downloaded=False):
    """Preflight decompression and geometry before allowing the writer to start."""
    with ExitStack() as stack:
        original = stack.enter_context(path.open("rb"))
        initial = os.fstat(original.fileno())
        if not stat.S_ISREG(initial.st_mode):
            raise Fail("expected a regular image file")

        def check_source():
            current = os.fstat(original.fileno())
            if (initial.st_size, initial.st_mtime_ns, initial.st_ctime_ns) != (
                    current.st_size, current.st_mtime_ns, current.st_ctime_ns):
                raise Fail("image changed after it was selected; retry with a stable file")

        expected = path.parent.name if downloaded else None
        sidecar = path.with_name(path.name + ".sha256")
        if not downloaded and sidecar.exists():
            with sidecar.open("rb") as checksum_file:
                expected = flash_image.checksum(checksum_file.read(4097), path.name)
        if expected is not None:
            if hashlib.file_digest(original, "sha256").hexdigest() != expected:
                raise Fail(f"SHA-256 mismatch for {path.name}")
            original.seek(0)
        source = original
        if path.suffix == ".xz":
            source = stack.enter_context(lzma.LZMAFile(source))
        if raw_required:
            # rkdeveloptool opens a filename for each operation. A private staged
            # copy also fixes the identity of local .img inputs throughout the write.
            # A local image may already carry credentials. Official downloads
            # are stock and the personalized slice is staged separately.
            raw = stack.enter_context(private_file(work, "board.img", scrub=not downloaded))
            size = shown = 0
            with raw.open("wb") as dest:
                while chunk := source.read(CHUNK):
                    dest.write(chunk)
                    size += len(chunk)
                    if size - shown >= PROGRESS_PREFLIGHT:
                        show_progress(f"Decompressing {size // CHUNK} MiB …")
                        shown = size
            finish_progress(shown)
            source = stack.enter_context(raw.open("rb"))
        else:
            raw = None
            if path.suffix == ".xz":
                size = shown = 0
                while chunk := source.read(CHUNK):
                    size += len(chunk)
                    if size - shown >= PROGRESS_PREFLIGHT:
                        show_progress(f"Checking {size // CHUNK} MiB …")
                        shown = size
                finish_progress(shown)
            else:
                size = source.seek(0, os.SEEK_END)
        if size <= 0 or size % 512:
            raise Fail("board image length must be a positive multiple of 512 bytes")
        part = fat.locate(source, size)
        require_board(flash_image.file_board(path.name), part.board)
        check_source()
        yield source, size, part, raw, check_source


def _fastboot_flags(args):
    return {
        "console": getattr(args, "console", None),
        "keep_android": getattr(args, "keep_android", None),
        "keep_data": bool(getattr(args, "keep_data", False)),
        "repartition": bool(getattr(args, "repartition", False)),
        "bootstrap": getattr(args, "bootstrap", None),
        "install_openabl": bool(getattr(args, "install_openabl", False)),
        "panel": getattr(args, "panel", None),
    }


def _check_fastboot_flags(flags, *, is_fastboot, device=None):
    used = [name for name, val in (
        ("--console", flags["console"]),
        ("--keep-android", flags["keep_android"] is not None),
        ("--keep-data", flags["keep_data"]),
        ("--repartition", flags["repartition"]),
        ("--bootstrap", flags["bootstrap"]),
        ("--install-openabl", flags["install_openabl"]),
        ("--panel", flags["panel"]),
    ) if val]
    if not is_fastboot:
        if used:
            boards = ", ".join(flash_image.FASTBOOT_BOARDS)
            raise Fail(f"{used[0]} is only supported for Fastboot handheld boards ({boards})")
        return None
    if device:
        raise Fail("Fastboot handheld boards flash internal UFS over USB; remove --device")
    if flags["keep_data"] and flags["repartition"]:
        raise Fail("--keep-data cannot be combined with --repartition")
    parsed = flash_fastboot.parse_keep_android(flags["keep_android"])
    return flash_fastboot.DEFAULT_KEEP_ANDROID_GIB if parsed is None else parsed


def _run_fastboot(args, command, pair_key, *, board, image_board, path, wifi, prerelease,
                  flags, keep_android_gib, recovery=None, console=None):
    console_serial = None
    console_layout = None
    target = None
    tools = None
    if console is not None:
        console_board, console_serial, console_layout = flash_fastboot.read_console_layout(console)
        if console_board:
            require_board(board, console_board)
            require_board(image_board, console_board)
            board = board or console_board
        if board not in flash_image.FASTBOOT_BOARDS:
            raise Fail(f"{console} is running {board or 'an unsupported board'}, not a Fastboot handheld")
        tools = flash_tools.resolve(board)
    else:
        tools = flash_tools.resolve(board or flash_image.FASTBOOT_BOARDS[0])
        current = still_connected(recovery)
        flash_fastboot.warn_linux_udev(current)
        target = flash_fastboot.probe(tools.executable, current, Path(tempfile.gettempdir()), board=board or image_board)
        stored = flash_fastboot.load_layout(target.serial)
        inferred = target.board or (stored.get("board") if stored else None)
        board = board or image_board or inferred
        if not board:
            opts = " or ".join(f"--board {b}" for b in flash_image.FASTBOOT_BOARDS)
            raise Fail(f"cannot determine board for fastboot product {target.product!r}; pass {opts}")
        if target.board:
            require_board(board, target.board)
        recovery = current

    if path is None:
        path = flash_image.resolve(None, board, prerelease=prerelease)
    required = staging_bytes(path, raw_required=path.suffix == ".xz", fastboot=True)
    with flash_workspace(required) as work, ExitStack() as stack:
        say(f"Checking {clean_text(path.name, 255)} …")
        try:
            source, total, part, _raw, check_source = stack.enter_context(
                opened_image(path, path.suffix == ".xz", work, args.image is None)
            )
        except (EOFError, lzma.LZMAError) as error:
            raise Fail(f"could not decompress image: {error}") from error
        require_board(board, part.board)
        require_board(image_board, part.board)
        _, parts = fat.locate_all(source, total)

        needs_openabl = target is not None and not target.is_openabl
        needs_repartition = flags["repartition"] or (target is not None and not target.has_couchmix_layout)
        allowed_panels = flash_fastboot.PANELS_FOR_BOARD.get(board, ())
        if flags["panel"]:
            if not allowed_panels:
                raise Fail(f"{board} does not support --panel")
            if flags["panel"] not in allowed_panels:
                raise Fail(f"invalid --panel {flags['panel']!r} for {board}; choose from {', '.join(allowed_panels)}")
        if needs_openabl:
            if args.yes and not flags["install_openabl"]:
                raise Fail(
                    "stock ABL detected; back up abl_a/abl_b and keep your stock EDL recovery package ready, "
                    "then re-run interactively or pass --install-openabl alongside --yes"
                )
            flash_fastboot.check_abl_battery(target)
            flash_tools.resolve_openabl(board)
        if needs_repartition:
            if flags["keep_data"]:
                raise Fail("--keep-data requires an existing Couchmix UFS partition layout without --repartition")
            flash_fastboot.resolve_bootstrap(board, flags["bootstrap"])
        elif console is None and target is not None:
            # Fail before confirming or writing COUCHMIX ESP if this host has
            # no verified slot UUIDs for the device's existing GPT table.
            flash_fastboot.resolve_slot_layout(target)

        say(f"Image: {clean_text(path.name, 255)} ({part.board}, {total:,} bytes)")
        ident = (f"{board} ({target.product}, serial {target.serial})" if target
                 else f"{board} ({console}" + (f", serial {console_serial}" if console_serial else "") + ")")
        lines = []
        if (target is not None and target.board is None
                and flash_fastboot.load_layout(target.serial) is None):
            lines.append(
                f"WARNING: OpenABL reports generic product {target.product!r}; verify this USB device "
                f"(serial {target.serial}) really is a {board} before continuing."
            )
        if needs_openabl:
            lines.append(
                f"Install pinned OpenABL to abl_a and abl_b on {ident} "
                "(requires stock ABL backup and EDL recovery package in case of failure)."
            )
        if needs_repartition:
            android_desc = (f"Android userdata will be WIPED and recreated at {keep_android_gib} GiB (factory reset)"
                            if keep_android_gib else "Android userdata will be WIPED and removed (0 GiB)")
            lines.append(f"Repartition internal UFS LUN 0 on {ident}: {android_desc}.")
        if flags["keep_data"]:
            lines.append(f"Reflash ROOT_A and COUCHMIX on {ident} over Fastboot (keeping DATA).")
        else:
            lines.append(f"Erase and replace ROOT_A, DATA, and COUCHMIX on {ident} over Fastboot.")
        if flags["panel"]:
            lines.append(f"Select {flags['panel']} OLED panel device tree in EFI/couchmix/slots.cfg.")
        if args.system:
            lines.append("Enable passwordless sudo on the console.")
        if needs_openabl or needs_repartition:
            lines.append("WARNING: Flashing can leave your device unable to boot. "
                         "Couchmix comes without warranty. Proceed at your own risk.")
        confirm_prompt(lines, "Proceed with Fastboot flash?", args.yes)

        if console is not None:
            flash_fastboot.reboot_console_to_fastboot(console)
            recovery, target = flash_fastboot.wait_for_fastboot(
                tools.executable, work, board=board, serial=console_serial, timeout=90, settle_disappear=False,
            )
            if not target.is_openabl:
                raise Fail(f"expected OpenABL Fastboot after rebooting {console}, found {target.bootloader!r}")
            if not target.has_couchmix_layout and not needs_repartition:
                raise Fail(f"{target.serial} does not have the Couchmix UFS partition layout; re-run with --repartition")
            if console_layout:
                console_layout = flash_fastboot.save_layout(target.serial, console_layout, board=board,
                                                            panel=flags["panel"])

        if not target.is_openabl:
            recovery, target = flash_fastboot.ensure_openabl(tools.executable, target, recovery, work, board=board)
        new_layout = None
        if needs_repartition:
            recovery, target, new_layout = flash_fastboot.ensure_partitions(
                tools.executable, target, recovery, work, board=board,
                keep_android_gib=keep_android_gib, repartition=flags["repartition"],
                bootstrap_path=flags["bootstrap"],
            )
        layout = flash_fastboot.resolve_slot_layout(target, override_layout=new_layout or console_layout)
        chosen_panel = flags["panel"] or layout.get("panel")
        if flags["panel"] and flags["panel"] != layout.get("panel"):
            flash_fastboot.save_layout(target.serial, layout, board=board, panel=chosen_panel)
        check_source()
        # With --keep-data, existing pairing/Wi-Fi/sudo already live on DATA;
        # skip writing new provisioning files unless --wifi or --system was asked.
        skip_provision = args.no_prepare or (flags["keep_data"] and wifi is None and not args.system)
        provision = nullcontext((None, None)) if skip_provision else card.provision(
            part.board, *pair_key(), wifi, args.system)
        with provision as (_, files):
            flash_fastboot.flash_board(
                tools.executable, target, recovery, work,
                source=source, parts=parts, files=files, layout=layout,
                keep_data=flags["keep_data"], check_source=check_source,
                board=board, panel=chosen_panel,
            )
    say(f"Flash complete. {board} is rebooting into Couchmix.")
    if not args.no_prepare:
        say(f"Once it joins the network, run '{command} dev' from your game folder.")
    return 0


def run(args, command, pair_key, *, console_factory=None):
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        raise Fail(f"run {command} flash as the user who will pair the console; the writer requests its own elevation")
    if getattr(args, "repair", False):
        from . import repair
        return repair.run(args, console_factory=console_factory)
    if getattr(args, "version", None):
        raise Fail("--version requires --repair")
    if getattr(args, "repair_signers", None):
        raise Fail("--repair-signers requires --repair and a local --image")
    if args.no_prepare and (args.system or args.wifi is not None or args.wifi_hidden or args.wifi_psk_stdin):
        raise Fail("--no-prepare cannot be combined with Wi-Fi or system provisioning")
    prerelease = bool(getattr(args, "prerelease", False))
    if args.image and prerelease:
        raise Fail("--prerelease cannot be combined with --image")
    if not args.yes and not sys.stdin.isatty():
        raise Fail("use --yes to confirm this operation in a script")
    path = flash_image.resolve(args.image, args.board) if args.image else None
    image_board = flash_image.file_board(path.name) if path else None
    if image_board:
        require_board(args.board, image_board)
    flags = _fastboot_flags(args)
    selected_board = args.board or image_board
    any_fastboot_flag = any((
        flags["console"], flags["keep_android"] is not None,
        flags["keep_data"], flags["repartition"], flags["bootstrap"],
        flags["install_openabl"], flags["panel"],
    ))
    if selected_board and selected_board not in flash_image.FASTBOOT_BOARDS:
        _check_fastboot_flags(flags, is_fastboot=False, device=args.device)
    if selected_board in flash_image.FASTBOOT_BOARDS or any_fastboot_flag:
        keep_android_gib = _check_fastboot_flags(flags, is_fastboot=True, device=args.device)
        wifi = card.requested_wifi(args)
        if flags["console"]:
            if console_factory is None:
                raise Fail("--console reboot requires a console target")
            return _run_fastboot(
                args, command, pair_key, board=selected_board, image_board=image_board, path=path,
                wifi=wifi, prerelease=prerelease, flags=flags, keep_android_gib=keep_android_gib,
                console=console_factory(),
            )
        recovery, _ = choose_target(args, board=selected_board or flash_image.FASTBOOT_BOARDS[0])
        return _run_fastboot(
            args, command, pair_key, board=selected_board, image_board=image_board, path=path,
            wifi=wifi, prerelease=prerelease, flags=flags, keep_android_gib=keep_android_gib,
            recovery=recovery,
        )

    wifi = card.requested_wifi(args)
    recovery, disk = choose_target(args, board=selected_board)
    if recovery is not None and recovery.board == "fastboot":
        keep_android_gib = _check_fastboot_flags(flags, is_fastboot=True, device=args.device)
        return _run_fastboot(
            args, command, pair_key, board=selected_board, image_board=image_board, path=path,
            wifi=wifi, prerelease=prerelease, flags=flags, keep_android_gib=keep_android_gib,
            recovery=recovery,
        )
    board = args.board or (recovery.board if recovery else None)
    if not args.image and board is None:
        if not args.yes and sys.stdin.isatty():
            try:
                board = input(f"Board for this drive ({', '.join(flash_image.BOARDS)}): ").strip().lower()
            except EOFError:
                board = None
        if board not in flash_image.BOARDS:
            raise Fail("specify --board for an external drive, or supply --image PATH")
    if path is None:
        path = flash_image.resolve(None, board, prerelease=prerelease)
    rock = recovery is not None and recovery.board == "rk3588"
    say(f"Checking {clean_text(path.name, 255)} …")
    required = staging_bytes(path, raw_required=rock, fastboot=False)
    with flash_workspace(required) as work, ExitStack() as stack:
        try:
            source, total, part, raw, check_source = stack.enter_context(opened_image(path, rock, work, args.image is None))
        except (EOFError, lzma.LZMAError) as error:
            raise Fail(f"could not decompress image: {error}") from error
        require_board(board, part.board)
        require_board(image_board, part.board)
        if recovery:
            tools = flash_tools.resolve(board)
            current = still_connected(recovery)
            if sys.platform.startswith("linux") and not current.writable:
                vid, pid = ("0a5c", "2712") if recovery.board == "pi5" else ("2207", "350b")
                say("The USB tool will request sudo. Optional udev rule for future local logins:\n"
                    f'  SUBSYSTEM=="usb", ATTR{{idVendor}}=="{vid}", ATTR{{idProduct}}=="{pid}", TAG+="uaccess"')
            flash_tools.ensure_windows_driver(recovery)
            if rock:
                capacity = rock_storage(tools, recovery, work)
                label = f"{board} eMMC ({capacity:,} bytes, USB {clean_text(recovery.location)})"
            else:
                before = flash_host.list_disks()
                native(tools.executable, ["-d", tools.payload], still_connected(recovery), work, capture=False)
                disk = flash_host.wait_pi_disk(before, location=recovery.location)
        if disk:
            if disk.sector != 512:
                raise Fail("Couchmix board images require a disk with 512-byte logical sectors")
            capacity = disk.size
            label = disk_label(disk)
        if total > capacity:
            raise Fail(f"{total:,}-byte image exceeds target capacity of {capacity:,} bytes")
        say(f"Image: {clean_text(path.name, 255)} ({part.board}, {total:,} bytes)")
        confirm(label, args.yes, args.system, rock)
        check_source()
        provision = nullcontext((None, None)) if args.no_prepare else card.provision(
            part.board, *pair_key(), wifi, args.system)
        with ExitStack() as prepared, provision as (_, files):
            replacement = None
            if files:
                replacement = prepared.enter_context(private_file(work, "card.img"))
                patch_slice(source, part, files, replacement)
            check_source()
            if rock:
                rock_write(tools, recovery, work, 0, raw)
                if replacement:
                    rock_write(tools, recovery, work, part.start_lba, replacement)
                    readback = prepared.enter_context(private_file(work, "readback.img"))
                    verify_rock_slice(tools, recovery, work, part, replacement, readback)
            else:
                flash_host.write_disk(disk, prepared_chunks(source, total, part, replacement, check_source), total)
        if rock:
            try:
                native(tools.executable, ["rd"], rock_device(tools.executable, recovery, work), work, timeout=10)
            except (Fail, OSError) as exc:
                say(f"The image was written. Disconnect USB and power-cycle the {board}. "
                    f"Automatic reboot could not be confirmed ({exc}).", stream=sys.stderr)
    if rock:
        say("Flash complete. Disconnect the USB data cable and connect the console to the TV.")
    elif part.board == "opi6":
        say("Flash complete. After the drive ejects, install it in the Orange Pi 6 and power it on.")
    else:
        say("Flash complete. After the drive ejects, disconnect USB, connect the console to the TV, and power it on.")
    if not args.no_prepare:
        say(f"Once it joins the network, run '{command} dev' from your game folder.")
    return 0
