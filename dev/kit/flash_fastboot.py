"""Fastboot USB transport for Qualcomm SM8550/SM8750 handhelds (AYN Odin 2 Portal, Odin 3).

Flashes provisioned COUCHMIX ESP and pure-Python Android sparse ROOT/DATA images
directly to internal UFS LUN 0 partitions over OpenABL Fastboot without needing
microSD media, `mtools`, or `img2simg` on the host.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from uuid import UUID

from cli_common import Fail, clean_text, say
from . import fat, flash_host, flash_tools, sparse
from .artifacts import cache_root

MIB = 1024 * 1024
GIB = 1024 * 1024 * 1024
ROOT_SLOT_SIZE = 4 * GIB
MIN_ESP_SIZE = 128 * MIB
MIN_DATA_SIZE = 128 * MIB
DEFAULT_KEEP_ANDROID_GIB = 24
MIN_ANDROID_GIB = 8
MAX_ANDROID_GIB = 96

# Stock AYN ABL reports `product: Odin2Portal` (SM8550) or `product: sun`
# (SM8750 Odin 3); OpenABL v1.3 reports `product: OpenABL` (some builds report
# Qualcomm's `kalama`).
PRODUCTS_FOR_BOARD = {
    "odin2portal": ("Odin2Portal", "OpenABL", "kalama"),
    "odin3": ("sun", "OpenABL"),
}
UNIQUE_BOARD_FOR_PRODUCT = {
    "Odin2Portal": "odin2portal",
    "sun": "odin3",
}
PANELS_FOR_BOARD = {
    "odin2portal": ("vtdr6130", "icna3512"),
}
BOOTSTRAP_SHA256 = {}  # Pinned SHA-256 digests once bootstrap images are published.
MIN_ABL_BATTERY_MV = 3700
REQUIRED_PARTITIONS = ("COUCHMIX", "ROOT_A", "ROOT_B", "DATA")

# Deterministic partition UUIDs written by the Couchmix RAM repartition
# bootstrapper so any host can re-flash COUCHMIX/slots.cfg without an extra boot.
DEFAULT_ROOT_A_UUID = "0f5c4100-4f44-494e-3250-524f4f544100"
DEFAULT_ROOT_B_UUID = "0f5c4100-4f44-494e-3250-524f4f544200"


@dataclass(frozen=True)
class FastbootTarget:
    serial: str
    product: str
    unlocked: bool
    bootloader: str
    max_download_size: int
    partitions: dict  # partition name -> size in bytes
    battery_soc_ok: bool | None = None
    battery_mv: int | None = None
    battery_voltage_raw: str | None = None

    @property
    def board(self):
        return UNIQUE_BOARD_FOR_PRODUCT.get(self.product)

    @property
    def is_openabl(self):
        bl = self.bootloader.strip()
        # OpenABL reports product="OpenABL" and PRODUCT_VERSION (e.g. "1.3") as
        # version-bootloader, whereas stock AYN ABL uses a model/date string.
        return (self.product.strip().lower() == "openabl"
                or "openabl" in bl.lower()
                or bool(re.fullmatch(r"\d+\.\d+(?:\.\d+)?", bl)))

    @property
    def has_couchmix_layout(self):
        return (
            all(name in self.partitions for name in REQUIRED_PARTITIONS)
            and self.partitions["COUCHMIX"] >= MIN_ESP_SIZE
            and self.partitions["ROOT_A"] == ROOT_SLOT_SIZE
            and self.partitions["ROOT_B"] == ROOT_SLOT_SIZE
            and self.partitions["DATA"] >= MIN_DATA_SIZE
        )


def parse_keep_android(value):
    """Parse --keep-android values like '24G', '24GiB', '0', or 'none' into GiB."""
    if value is None:
        return None
    raw = str(value).strip().lower()
    if raw in ("0", "0g", "0gib", "none", "no", "false"):
        return 0
    m = re.fullmatch(r"(\d+)\s*(?:g|gb|gib)?", raw)
    if not m:
        raise Fail(f"invalid --keep-android size {value!r}; use e.g. 24G or 0")
    gib = int(m[1])
    if not (MIN_ANDROID_GIB <= gib <= MAX_ANDROID_GIB):
        raise Fail(f"--keep-android must be 0 or between {MIN_ANDROID_GIB}G and {MAX_ANDROID_GIB}G")
    return gib


def layout_store_path():
    return cache_root() / "fastboot-layouts.json"


def _validate_layout(entry):
    if not isinstance(entry, dict):
        return None
    try:
        root_a_part = int(entry["root_a_part"])
        root_b_part = int(entry["root_b_part"])
        root_a_uuid = str(UUID(str(entry["root_a_uuid"])))
        root_b_uuid = str(UUID(str(entry["root_b_uuid"])))
    except (KeyError, TypeError, ValueError):
        return None
    if root_a_part < 2 or root_b_part != root_a_part + 1 or root_a_uuid == root_b_uuid:
        return None
    out = {
        "root_a_part": root_a_part,
        "root_b_part": root_b_part,
        "root_a_uuid": root_a_uuid,
        "root_b_uuid": root_b_uuid,
    }
    if entry.get("board"):
        out["board"] = str(entry["board"])
    if entry.get("panel"):
        panel = str(entry["panel"]).strip().lower()
        if not re.fullmatch(r"[a-z0-9_-]+", panel):
            return None
        out["panel"] = panel
    return out


def load_layout(serial):
    path = layout_store_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return None
    return _validate_layout((data.get("devices") or {}).get(serial)) if isinstance(data, dict) else None


def save_layout(serial, layout, *, board=None, panel=None):
    merged = dict(layout) if isinstance(layout, dict) else {}
    if board:
        merged["board"] = board
    if panel:
        merged["panel"] = panel
    checked = _validate_layout(merged)
    if not checked or not serial:
        raise Fail("cannot store invalid fastboot slot layout")
    path = layout_store_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (FileNotFoundError, ValueError, OSError):
        data = {}
    devices = dict(data.get("devices") or {})
    # Repartitioning changes the GPT, not the physical panel. A live reading
    # or an explicit --panel takes precedence over the per-device cache.
    previous = _validate_layout(devices.get(serial))
    if previous and not checked.get("panel") and previous.get("panel") in PANELS_FOR_BOARD.get(board, ()):
        checked["panel"] = previous["panel"]
    devices[serial] = checked
    payload = json.dumps({"devices": devices}, indent=2, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".fastboot-layouts-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return checked


def default_layout(target):
    root_a_part = 19 if "userdata" in target.partitions else 18
    return {
        "root_a_part": root_a_part,
        "root_b_part": root_a_part + 1,
        "root_a_uuid": DEFAULT_ROOT_A_UUID,
        "root_b_uuid": DEFAULT_ROOT_B_UUID,
    }


def resolve_slot_layout(target, *, override_layout=None, allow_defaults=False):
    if override_layout:
        checked = _validate_layout(override_layout)
        if not checked:
            raise Fail("invalid slot layout override")
        return checked
    stored = load_layout(target.serial)
    if stored:
        if target.partitions:
            expected_root_a = 19 if "userdata" in target.partitions else 18
            if stored["root_a_part"] != expected_root_a or stored["root_b_part"] != expected_root_a + 1:
                raise Fail(
                    f"cached UFS layout for serial {target.serial} expects ROOT_A at partition "
                    f"{stored['root_a_part']}, but live Fastboot layout expects {expected_root_a}; "
                    "pass --console ID to read live GPT UUIDs or --repartition to recreate the layout"
                )
        return stored
    if allow_defaults:
        return default_layout(target)
    raise Fail(
        f"no cached UFS slot UUIDs for serial {target.serial}; pass --console ID to read the "
        "device's existing GPT partition UUIDs over SSH, or pass --repartition to recreate the "
        "Couchmix UFS layout with known UUIDs"
    )


def run_fastboot(exe, args, device, work, *, capture=True, timeout=600):
    """Run a fastboot command, escalating with sudo on Linux only when USB is not writable."""
    command = [str(exe), *map(str, args)]
    if sys.platform.startswith("linux") and device is not None and not device.writable:
        command = flash_host.sudo_argv(command)
    try:
        result = subprocess.run(
            command,
            cwd=work,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.PIPE if capture else None,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise Fail(f"fastboot {args[0] if args else ''} timed out; check the USB cable and device state") from None
    out = (result.stdout or b"").decode("utf-8", "replace")
    err = (result.stderr or b"").decode("utf-8", "replace")
    combined = (out + "\n" + err).strip()
    if result.returncode:
        detail = clean_text(combined[-1024:], 1024)
        raise Fail(f"fastboot {' '.join(map(str, args[:2]))} failed ({result.returncode}). {detail}".rstrip())
    return combined


def parse_devices(output):
    found = []
    for line in output.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[1].lower() == "fastboot":
            found.append(parts[0])
    return found


def _parse_int(value, *, default_hex=False):
    text = value.strip().lower()
    if text.startswith("0x"):
        return int(text, 16)
    if default_hex and re.fullmatch(r"[0-9a-f]+", text):
        return int(text, 16)
    if re.fullmatch(r"[0-9]+", text):
        return int(text, 10)
    if re.fullmatch(r"[0-9a-f]+", text):
        return int(text, 16)
    return int(text)


def _parse_battery_mv(value):
    text = str(value).strip()
    if not text:
        return None
    m = re.fullmatch(r"(0x[0-9a-f]+|\d+(?:\.\d+)?)\s*(uv|mv|v)?", text, re.IGNORECASE)
    if not m:
        return None
    raw_num, unit = m.group(1), (m.group(2) or "").lower()
    if raw_num.lower().startswith("0x"):
        num = float(int(raw_num, 16))
    else:
        num = float(raw_num)
    if unit == "uv":
        return int(num // 1000)
    if unit == "mv":
        return int(round(num))
    if unit == "v":
        return int(round(num * 1000))
    # Some bootloaders report microvolts (~4300000) instead of millivolts (~4300).
    iv = int(round(num))
    return iv // 1000 if iv > 20000 else iv


def _userdata_matches(target, keep_android_gib):
    userdata = target.partitions.get("userdata")
    if keep_android_gib == 0:
        return userdata is None
    if userdata is None:
        return False
    # GPT alignment (1 MiB / 4 KiB sectors) can round slightly.
    return abs(userdata - keep_android_gib * GIB) <= 16 * MIB


def parse_getvar_all(output):
    """Parse `fastboot getvar all` lines into a dict of variables and partition sizes."""
    vars_map = {}
    partitions = {}
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("(bootloader)"):
            line = line[len("(bootloader)"):].strip()
        m = re.match(r"^([^:]+):\s*(.*)$", line)
        if not m:
            continue
        key, val = m[1].strip(), m[2].strip()
        if key == "partition-size":
            pm = re.match(r"^([^:]+):\s*(.*)$", val)
            if pm:
                try:
                    partitions[pm[1].strip()] = _parse_int(pm[2], default_hex=True)
                except ValueError:
                    pass
        elif key.startswith("partition-size:"):
            pname = key.split(":", 1)[1].strip()
            try:
                partitions[pname] = _parse_int(val, default_hex=True)
            except ValueError:
                pass
        else:
            vars_map[key] = val
    return vars_map, partitions


def warn_linux_udev(device):
    if sys.platform.startswith("linux") and device is not None and not device.writable:
        say("The USB tool will request sudo. Optional udev rule for future local logins:\n"
            '  SUBSYSTEM=="usb", ATTR{idVendor}=="18d1", ATTR{idProduct}=="d00d", TAG+="uaccess"')


def probe(exe, device, work, *, board=None, serial=None):
    """Probe the attached Fastboot device and verify product + unlock state."""
    dev_out = run_fastboot(exe, ["devices"], device, work, timeout=15)
    serials = parse_devices(dev_out)
    if not serials:
        raise Fail("no device responded to `fastboot devices`; check the USB cable and udev permissions")
    if serial:
        if serial not in serials:
            raise Fail(f"expected fastboot serial {serial}, found {', '.join(serials)}")
    elif len(serials) != 1:
        raise Fail(f"connect one fastboot device at a time (found {', '.join(serials)})")
    else:
        serial = serials[0]

    raw = run_fastboot(exe, ["-s", serial, "getvar", "all"], device, work, timeout=30)
    vars_map, partitions = parse_getvar_all(raw)
    product = vars_map.get("product", "")
    allowed_products = PRODUCTS_FOR_BOARD.get(board) if board else None
    if allowed_products and product not in allowed_products:
        raise Fail(f"fastboot board mismatch: expected product in {allowed_products}, found {product!r}")
    if not board:
        stored = load_layout(serial)
        inferred = UNIQUE_BOARD_FOR_PRODUCT.get(product) or (stored.get("board") if stored else None)
        if not inferred:
            matching = [b for b, prods in PRODUCTS_FOR_BOARD.items() if product in prods]
            if matching:
                opts = " or ".join(f"--board {b}" for b in matching)
                raise Fail(f"fastboot product {product!r} is shared; pass {opts}")
            raise Fail(f"unsupported fastboot device product {product!r}")
    unlocked = vars_map.get("unlocked", "").lower() == "yes"
    if not unlocked:
        raise Fail(f"{product or board} bootloader is locked; unlock the bootloader before flashing Couchmix")
    bootloader = vars_map.get("version-bootloader", "")
    try:
        max_dl = _parse_int(vars_map.get("max-download-size", "0x30000000"))
    except ValueError:
        max_dl = 0x30000000
    soc_raw = vars_map.get("battery-soc-ok", "").strip().lower()
    battery_soc_ok = True if soc_raw == "yes" else False if soc_raw == "no" else None
    battery_mv = None
    battery_voltage_raw = vars_map.get("battery-voltage", "").strip() or None
    if battery_voltage_raw is not None:
        battery_mv = _parse_battery_mv(battery_voltage_raw)
    return FastbootTarget(serial, product, unlocked, bootloader, max_dl, partitions,
                          battery_soc_ok=battery_soc_ok, battery_mv=battery_mv,
                          battery_voltage_raw=battery_voltage_raw)


_PERMANENT_PROBE_ERRORS = (
    "board mismatch",
    "bootloader is locked",
    "unsupported fastboot",
    "fastboot product",
    "expected fastboot serial",
)


def wait_for_fastboot(exe, work, *, board=None, serial=None, timeout=90, settle_disappear=True):
    """Wait for a Fastboot device to (re-)enumerate and return `(recovery, target)`."""
    deadline = time.monotonic() + timeout
    warned = False
    last_error = None
    if settle_disappear:
        # Briefly allow the previous session to drop off USB before polling.
        drop_until = min(deadline, time.monotonic() + 8)
        while time.monotonic() < drop_until:
            try:
                found = [d for d in flash_host.recovery_devices() if d.board == "fastboot"]
            except flash_host.DiscoveryPending:
                found = []
            if not found:
                break
            time.sleep(0.3)

    while time.monotonic() < deadline:
        try:
            devices = [d for d in flash_host.recovery_devices() if d.board == "fastboot"]
        except flash_host.DiscoveryPending:
            devices = []
        if len(devices) == 1:
            if not warned and not devices[0].writable:
                warn_linux_udev(devices[0])
                warned = True
            try:
                target = probe(exe, devices[0], work, board=board, serial=serial)
                return devices[0], target
            except Fail as exc:
                msg = str(exc)
                if any(token in msg for token in _PERMANENT_PROBE_ERRORS):
                    raise
                last_error = msg  # USB enumerated slightly before fastboot protocol answered.
        time.sleep(0.5)
    detail = f" ({last_error})" if last_error else ""
    raise Fail(f"timed out after {timeout}s waiting for {board or 'device'} to return in Fastboot mode{detail}")


def patch_bootimg_cmdline(src, dst, extra_args):
    """Append kernel cmdline args to an Android v0/v1/v2 boot image in pure Python."""
    raw = bytearray(Path(src).read_bytes())
    if len(raw) < 1024 or raw[:8] != b"ANDROID!":
        raise Fail(f"{src} is not a valid Android boot image")
    existing = raw[64:576].split(b"\x00", 1)[0].decode("ascii")
    combined = (existing + " " + extra_args).strip() if existing else extra_args.strip()
    encoded = combined.encode("ascii")
    if len(encoded) >= 512:
        raise Fail("Android boot image cmdline exceeds 511 bytes")
    raw[64:576] = encoded.ljust(512, b"\x00")
    Path(dst).write_bytes(raw)


def _bootstrap_kind(path):
    with Path(path).open("rb") as fh:
        head = fh.read(8)
    if head == b"ANDROID!":
        return "android"
    if len(head) >= 4 and struct.unpack("<I", head[:4])[0] == sparse.SPARSE_MAGIC:
        return "uefi-sparse"
    raise Fail(f"{path} is not a valid Android boot or sparse UEFI bootstrap image")


def _fat32_entries(buf):
    slots = []
    for pos in range(0, len(buf), 32):
        entry = buf[pos:pos + 32]
        if entry[0] == 0:
            break
        if entry[0] == 0xE5:
            slots.clear()
            continue
        if entry[11] == 0x0F:
            slots.append(entry)
            continue
        alias = bytes(entry[:11])
        base = alias[:8].rstrip(b" ").decode("cp437")
        ext = alias[8:].rstrip(b" ").decode("cp437")
        name = fat._long_name(slots, alias) if slots else (base + ("." + ext if ext else ""))
        cluster = struct.unpack_from("<H", entry, 26)[0] | (struct.unpack_from("<H", entry, 20)[0] << 16)
        size = struct.unpack_from("<I", entry, 28)[0]
        yield name, entry[11], cluster, size
        slots.clear()


def _inspect_uefi_sparse_bootstrap(path):
    """Validate a sparse 4096B-sector FAT32 UEFI BLS bootstrapper and locate bootstrap.conf."""
    path = Path(path)
    with path.open("rb") as fh:
        hdr = fh.read(sparse.FILE_HDR_SZ)
        if len(hdr) != sparse.FILE_HDR_SZ:
            raise Fail(f"{path} has a truncated sparse header")
        magic, major, _minor, file_hdr_sz, chunk_hdr_sz, blk_sz, total_blks, total_chunks, _ = struct.unpack(
            "<IHHHHIIII", hdr
        )
        if magic != sparse.SPARSE_MAGIC or major != 1 or blk_sz != 4096 or total_blks <= 0:
            raise Fail(f"{path} is not a valid 4096-byte-block Android sparse UEFI bootstrap image")
        if file_hdr_sz > sparse.FILE_HDR_SZ:
            fh.seek(file_hdr_sz - sparse.FILE_HDR_SZ, os.SEEK_CUR)

        raw_blocks = {}
        cur_blk = 0
        for _ in range(total_chunks):
            ch = fh.read(sparse.CHUNK_HDR_SZ)
            if len(ch) != sparse.CHUNK_HDR_SZ:
                raise Fail(f"{path} has a truncated sparse chunk header")
            ctype, _, chunk_blks, total_sz = struct.unpack("<HHII", ch)
            if chunk_hdr_sz > sparse.CHUNK_HDR_SZ:
                fh.seek(chunk_hdr_sz - sparse.CHUNK_HDR_SZ, os.SEEK_CUR)
            payload_sz = total_sz - chunk_hdr_sz
            payload_off = fh.tell()
            if ctype == sparse.CHUNK_TYPE_RAW:
                if payload_sz != chunk_blks * blk_sz:
                    raise Fail(f"{path} has a mismatched sparse RAW chunk size")
                for i in range(chunk_blks):
                    raw_blocks[cur_blk + i] = payload_off + i * blk_sz
                cur_blk += chunk_blks
            elif ctype in (sparse.CHUNK_TYPE_FILL, sparse.CHUNK_TYPE_DONT_CARE):
                cur_blk += chunk_blks
            elif ctype != sparse.CHUNK_TYPE_CRC32:
                raise Fail(f"{path} has unsupported sparse chunk type {ctype:#x}")
            fh.seek(payload_off + payload_sz)
        if cur_blk != total_blks:
            raise Fail(f"{path} sparse block count mismatch ({cur_blk} != {total_blks})")

        def read_blk(idx):
            off = raw_blocks.get(idx)
            if off is None:
                return bytes(blk_sz)
            fh.seek(off)
            data = fh.read(blk_sz)
            if len(data) != blk_sz:
                raise Fail(f"{path} truncated while reading block {idx}")
            return data

        bpb = read_blk(0)
        bps = struct.unpack_from("<H", bpb, 11)[0]
        spc, reserved, copies, entries = struct.unpack_from("<BHBH", bpb, 13)
        fat16 = struct.unpack_from("<H", bpb, 22)[0]
        fat_sectors = struct.unpack_from("<I", bpb, 36)[0]
        root_cluster = struct.unpack_from("<I", bpb, 44)[0]
        if (bpb[510:512] != b"\x55\xAA" or bps != 4096 or spc != 1 or fat16 != 0
                or entries != 0 or copies != 2 or reserved <= 0 or fat_sectors <= 0
                or bpb[82:90] != b"FAT32   " or root_cluster < 2):
            raise Fail(f"{path} does not contain a valid 4096-byte-sector FAT32 UEFI volume")
        data_start = reserved + copies * fat_sectors

        cur_cluster = root_cluster
        for idx, segment in enumerate(("loader", "entries", "bootstrap.conf")):
            buf = read_blk(data_start + (cur_cluster - 2))
            matches = [e for e in _fat32_entries(buf) if e[0].casefold() == segment and not (e[1] & 0x08)]
            if len(matches) != 1:
                raise Fail(f"{path} is missing /loader/entries/bootstrap.conf (at {segment})")
            _name, attr, cluster, size = matches[0]
            if idx < 2:
                if not (attr & 0x10) or cluster < 2:
                    raise Fail(f"{path} expected directory at {segment}")
                cur_cluster = cluster
            else:
                if (attr & 0x10) or not (0 < size <= blk_sz) or cluster < 2:
                    raise Fail(f"{path} has invalid /loader/entries/bootstrap.conf entry")
                blk_idx = data_start + (cluster - 2)
                if blk_idx not in raw_blocks:
                    raise Fail(f"{path} bootstrap.conf cluster is not stored in a sparse RAW chunk")
                entry_off = raw_blocks[blk_idx]
                entry_bytes = read_blk(blk_idx)[:size]
                return total_blks * blk_sz, entry_off, size, entry_bytes
    raise AssertionError("unreachable")


def patch_uefi_bootstrap_cmdline(src, dst, extra_args):
    """Append kernel cmdline args to `/loader/entries/bootstrap.conf` inside a sparse UEFI FAT32 image."""
    uncompressed_size, entry_off, entry_size, entry_bytes = _inspect_uefi_sparse_bootstrap(src)
    try:
        text = entry_bytes.decode("ascii")
    except UnicodeDecodeError:
        raise Fail(f"{src} bootstrap.conf is not valid ASCII") from None
    lines = text.splitlines()
    opt_indices = [i for i, line in enumerate(lines) if line.startswith("options ")]
    if len(opt_indices) != 1:
        raise Fail(f"{src} bootstrap.conf must contain exactly one options line")
    opt_idx = opt_indices[0]
    existing = lines[opt_idx][len("options "):].strip()
    combined = (existing + " " + extra_args.strip()).strip() if existing else extra_args.strip()
    lines[opt_idx] = "options " + combined
    body = "\n".join(lines).encode("ascii")
    if len(body) >= entry_size:
        raise Fail(f"UEFI bootstrap.conf exceeds fixed {entry_size - 1}-byte slot")
    patched_entry = body + b" " * (entry_size - 1 - len(body)) + b"\n"
    shutil.copyfile(src, dst)
    with Path(dst).open("r+b") as out:
        out.seek(entry_off)
        out.write(patched_entry)
        out.flush()
        os.fsync(out.fileno())
    return uncompressed_size


def read_console_layout(console):
    """Read board, serial, panel, and live UFS slot UUIDs over SSH without requiring sudo."""
    script = r'''
import json, pathlib, re, sys
cmdline = pathlib.Path("/proc/cmdline").read_text()
m = re.search(r"androidboot\.serialno=([^\s]+)", cmdline)
serial = m.group(1) if m else ""
board = ""
dev_json = pathlib.Path("/etc/couchmix/device.json")
if dev_json.is_file():
    try:
        board = str(json.loads(dev_json.read_text()).get("board") or "")
    except Exception:
        board = ""
panel = ""
for comp in pathlib.Path("/proc/device-tree").glob("soc@0/display-subsystem@*/dsi@*/panel@*/compatible"):
    try:
        text = comp.read_bytes().decode("ascii", "ignore").lower()
    except OSError:
        continue
    if "vtdr6130" in text:
        panel = "vtdr6130"
        break
    if "icna3512" in text:
        panel = "icna3512"
        break
uuid_by_dev = {}
partuuid_dir = pathlib.Path("/dev/disk/by-partuuid")
if partuuid_dir.is_dir():
    for entry in partuuid_dir.iterdir():
        try:
            uuid_by_dev[entry.resolve()] = entry.name
        except OSError:
            pass
found = {}
for name in ("ROOT_A", "ROOT_B"):
    link = pathlib.Path("/dev/disk/by-partlabel") / name
    if not link.exists():
        continue
    dev = link.resolve()
    part_file = pathlib.Path("/sys/class/block") / dev.name / "partition"
    if not part_file.is_file():
        continue
    num = int(part_file.read_text().strip())
    uuid = uuid_by_dev.get(dev, "")
    if uuid:
        found[name] = (num, uuid)
if "ROOT_A" not in found or "ROOT_B" not in found:
    sys.exit("missing ROOT_A/ROOT_B UFS partitions")
print(json.dumps({
    "board": board,
    "serial": serial,
    "panel": panel,
    "root_a_part": found["ROOT_A"][0],
    "root_b_part": found["ROOT_B"][0],
    "root_a_uuid": found["ROOT_A"][1],
    "root_b_uuid": found["ROOT_B"][1],
}))
'''
    console.reach()
    say(f"Reading live UFS slot layout from {console} …")
    res = subprocess.run(console.python(script), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
    if res.returncode:
        raise Fail(f"could not read UFS layout from {console}: {clean_text(res.stderr or res.stdout, 300)}")
    info = json.loads(res.stdout)
    board = info.get("board") or None
    serial = info.get("serial") or None
    panel = info.get("panel") or None
    layout = _validate_layout(info)
    if not layout:
        raise Fail(f"invalid UFS slot layout reported by {console}")
    if serial:
        save_layout(serial, layout, board=board, panel=panel)
    return board, serial, layout


def reboot_console_to_fastboot(console):
    """Reboot a running SM8550/SM8750 Couchmix console hands-free into OpenABL Fastboot."""
    say(f"Rebooting {console} hands-free into OpenABL Fastboot …")
    reboot_cmd = (
        "if sudo -n true 2>/dev/null; then "
        "if [ ! -e /sys/bus/nvmem/devices/spmi_sdam1/cells/reboot-reason@48,1 ]; then "
        "sudo -n sh -c 'printf \"bootonce-bootloader\\0\\0\\0\\0\\0\\0\\0\\0\\0\\0\\0\\0\\0\" "
        "| dd of=/dev/disk/by-partlabel/misc bs=32 count=1 conv=notrunc 2>/dev/null || true; sync'; "
        "fi; "
        "sudo -n systemctl reboot --reboot-argument=bootloader; "
        "else "
        "systemctl --no-ask-password reboot --reboot-argument=bootloader; "
        "fi"
    )
    res = subprocess.run(
        console.ssh() + ["--", console.host, reboot_cmd],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
    )
    # SSH commonly exits 255 when sshd drops mid-reboot; any other non-zero exit
    # (e.g. polkit/sudo authorization refusal) means reboot was not triggered.
    if res.returncode not in (0, 255):
        detail = clean_text((res.stderr or res.stdout).strip(), 300)
        raise Fail(
            f"could not reboot {console} into Fastboot ({detail or f'exit {res.returncode}'}). "
            "Enable --system (Developer Mode) on the console, or hold Volume Down + Power to enter Fastboot manually."
        )


def probe_console_and_reboot(console):
    """Read live UFS slot UUIDs over SSH and reboot the Odin hands-free into OpenABL Fastboot."""
    _, serial, layout = read_console_layout(console)
    reboot_console_to_fastboot(console)
    return serial, layout


def check_abl_battery(target):
    """Refuse to flash bootloader partitions when battery state is unsafe."""
    if target.battery_soc_ok is False:
        raise Fail("device reports battery-soc-ok=no; charge the handheld before flashing OpenABL")
    if target.battery_mv is None and target.battery_voltage_raw:
        raise Fail(
            f"unrecognized bootloader battery-voltage {target.battery_voltage_raw!r}; "
            "charge the handheld before flashing OpenABL"
        )
    if target.battery_mv is not None and target.battery_mv < MIN_ABL_BATTERY_MV:
        raise Fail(
            f"battery voltage is too low ({target.battery_mv} mV < {MIN_ABL_BATTERY_MV} mV); "
            "charge the handheld before flashing OpenABL"
        )
    if target.battery_soc_ok is None and target.battery_mv is None:
        say("WARNING: bootloader did not report battery state; ensure the handheld is charged before flashing OpenABL.",
            stream=sys.stderr)


def ensure_openabl(exe, target, device, work, *, board):
    """Flash pinned OpenABL v1.3 to abl_a and abl_b if the device still runs stock ABL."""
    if target.is_openabl:
        return device, target
    check_abl_battery(target)
    abl = flash_tools.resolve_openabl(board)
    say(f"Installing verified OpenABL ({abl.name}) to abl_a and abl_b …")
    run_fastboot(exe, ["-s", target.serial, "flash", "abl_a", abl], device, work, capture=False, timeout=180)
    run_fastboot(exe, ["-s", target.serial, "flash", "abl_b", abl], device, work, capture=False, timeout=180)
    say("Rebooting into OpenABL Fastboot …")
    run_fastboot(exe, ["-s", target.serial, "reboot", "bootloader"], device, work, timeout=30)
    device, target = wait_for_fastboot(exe, work, board=board, serial=target.serial, timeout=60)
    if not target.is_openabl:
        raise Fail(f"expected OpenABL after reboot, found bootloader {target.bootloader!r}")
    return device, target


def _verify_bootstrap_file(path, *, expected_sha=None, require_digest=False):
    from . import flash_image

    kind = _bootstrap_kind(path)
    if kind == "uefi-sparse":
        _inspect_uefi_sparse_bootstrap(path)
    sidecar = path.with_name(path.name + ".sha256")
    digest = expected_sha
    if digest is None and sidecar.is_file():
        digest = flash_image.checksum(sidecar.read_bytes()[:4097], path.name)
    if require_digest and digest is None:
        raise Fail(
            f"unverified cached bootstrap image {path}: missing {sidecar.name} checksum "
            "(pass --bootstrap PATH explicitly to use an unpinned local build)"
        )
    if digest is not None and flash_image.file_digest(path) != digest:
        raise Fail(f"SHA-256 mismatch for bootstrap image {path.name}")
    return path


def resolve_bootstrap(board, explicit_path=None):
    pinned = BOOTSTRAP_SHA256.get(board) or flash_tools.SHA256.get(f"{board}-bootstrap.img")
    if explicit_path:
        path = Path(explicit_path).expanduser().resolve()
        if not path.is_file():
            raise Fail(f"bootstrap image not found: {path}")
        return _verify_bootstrap_file(path, expected_sha=None, require_digest=False)
    override = os.environ.get("COUCHMIX_FLASH_TOOLS_DIR")
    if override:
        candidate = Path(override).expanduser().resolve() / f"{board}-bootstrap.img"
        if candidate.is_file():
            return _verify_bootstrap_file(candidate, expected_sha=pinned, require_digest=True)
    downloaded = flash_tools.resolve_bootstrap(board)
    if downloaded is not None:
        return _verify_bootstrap_file(downloaded, expected_sha=pinned, require_digest=True)
    cached = cache_root() / "flash-tools" / f"{board}-bootstrap.img"
    if cached.is_file():
        return _verify_bootstrap_file(cached, expected_sha=pinned, require_digest=True)
    raise Fail(
        f"internal UFS partitions (COUCHMIX/ROOT_A/ROOT_B/DATA) do not exist yet on {board}, "
        f"and no verified RAM repartition bootstrap image was found. Build one with "
        f"image/boards/{board}/build-bootstrap.py and pass --bootstrap PATH."
    )


def ensure_partitions(exe, target, device, work, *, board, keep_android_gib, repartition=False, bootstrap_path=None):
    """Run the RAM repartition bootstrapper when UFS LUN 0 lacks the Couchmix A/B layout."""
    if target.has_couchmix_layout and not repartition:
        return device, target, None
    bootstrap = resolve_bootstrap(board, bootstrap_path)
    patched = work / "bootstrap-patched.img"
    extra = (
        f"couchmix.android_gib={keep_android_gib} "
        f"couchmix.root_a_uuid={DEFAULT_ROOT_A_UUID} "
        f"couchmix.root_b_uuid={DEFAULT_ROOT_B_UUID}"
    )
    if _bootstrap_kind(bootstrap) == "uefi-sparse":
        uncompressed_size = patch_uefi_bootstrap_cmdline(bootstrap, patched, extra)
        stage_part = next(
            (name for name in ("userdata", "DATA") if target.partitions.get(name, 0) >= uncompressed_size),
            None,
        )
        if not stage_part:
            raise Fail(
                f"no userdata or DATA partition (>= {uncompressed_size // MIB} MiB) available on "
                f"{target.serial} to stage the UEFI RAM repartition bootstrapper"
            )
        say(f"Staging UEFI RAM repartition bootstrapper on {stage_part} (Android userdata: {keep_android_gib} GiB) …")
        run_fastboot(exe, ["-s", target.serial, "flash", stage_part, patched], device, work, capture=False, timeout=180)
        run_fastboot(exe, ["-s", target.serial, "reboot"], device, work, timeout=30)
    else:
        patch_bootimg_cmdline(bootstrap, patched, extra)
        say(f"Booting RAM repartition bootstrapper (Android userdata: {keep_android_gib} GiB) …")
        run_fastboot(exe, ["-s", target.serial, "boot", patched], device, work, capture=False, timeout=60)
    say("Waiting for device to repartition UFS LUN 0 and auto-return to OpenABL Fastboot …")
    device, target = wait_for_fastboot(exe, work, board=board, serial=target.serial, timeout=90)
    if not target.has_couchmix_layout:
        raise Fail(f"repartitioning did not produce the expected Couchmix UFS partitions on {target.serial}")
    if not _userdata_matches(target, keep_android_gib):
        got = target.partitions.get("userdata")
        got_desc = "absent" if got is None else f"{got / GIB:.2f} GiB"
        want_desc = "absent (0 GiB)" if keep_android_gib == 0 else f"{keep_android_gib} GiB"
        raise Fail(
            f"repartitioning did not produce the requested Android userdata layout on {target.serial} "
            f"(expected {want_desc}, found {got_desc}); aborting before flashing"
        )
    layout = save_layout(target.serial, default_layout(target), board=board)
    return device, target, layout


def _progress_printer(label):
    last = [0]

    def cb(done, total):
        if done == total or done - last[0] >= 256 * MIB:
            last[0] = done
            pct = int(done * 100 // total)
            msg = f"Encoding {label}: {done // MIB} / {total // MIB} MiB ({pct}%) …"
            if sys.stderr.isatty():
                sys.stderr.write(f"\r{msg}")
                if done == total:
                    sys.stderr.write("\n")
                sys.stderr.flush()
            else:
                say(msg, stream=sys.stderr)

    return cb


def flash_board(exe, target, device, work, *, source, parts, files, layout, keep_data=False, check_source=None, board=None, panel=None):
    """Provision COUCHMIX ESP and flash ROOT_A, DATA (unless keep_data), then COUCHMIX over Fastboot."""
    from . import flash

    for name in ("COUCHMIX", "ROOT_A", "DATA"):
        if name not in parts:
            raise Fail(f"factory image is missing required partition {name}")
    esp_part = parts["COUCHMIX"]
    root_part = parts["ROOT_A"]
    data_part = parts["DATA"]

    if esp_part.size > target.partitions["COUCHMIX"]:
        raise Fail("COUCHMIX ESP image exceeds device partition size")
    if root_part.size != target.partitions["ROOT_A"]:
        raise Fail(f"ROOT_A size mismatch ({root_part.size} != {target.partitions['ROOT_A']})")
    if not keep_data and data_part.size > target.partitions["DATA"]:
        raise Fail("DATA image exceeds device partition size")

    slot_vars = {
        "root_a_uuid": layout["root_a_uuid"],
        "root_b_uuid": layout["root_b_uuid"],
        "root_a_part": str(layout["root_a_part"]),
        "root_b_part": str(layout["root_b_part"]),
    }
    chosen_panel = panel or layout.get("panel")
    if chosen_panel:
        slot_vars["panel"] = chosen_panel
    slots_block = fat.grub_env_block(**slot_vars)

    with flash.private_file(work, "esp.fat", scrub=bool(files)) as esp_path:
        if check_source:
            check_source()
        source.seek(esp_part.offset)
        with esp_path.open("r+b") as out:
            for block in flash.blocks(source, esp_part.size):
                out.write(block)
            if files:
                fat.patch(out, esp_part, files, slice_only=True)
            fat.patch_subfile(out, esp_part, ("EFI", "couchmix", "slots.cfg"), slots_block, slice_only=True)
            fat.reset_boot_selector(out, esp_part)
            os.fsync(out.fileno())

        rootfs_simg = work / "rootfs.simg"
        if check_source:
            check_source()
        sz, chunks = sparse.encode(
            source, root_part.offset, root_part.size, rootfs_simg,
            progress=_progress_printer("ROOT_A"),
        )
        say(f"Prepared ROOT_A sparse image ({sz // MIB} MiB, {chunks} chunks).")

        data_simg = None
        if not keep_data:
            data_simg = work / "data.simg"
            if check_source:
                check_source()
            dsz, dchunks = sparse.encode(source, data_part.offset, data_part.size, data_simg)
            say(f"Prepared DATA sparse image ({max(1, dsz // 1024)} KiB, {dchunks} chunks).")

        if check_source:
            check_source()

        # Flash ROOT_A (and DATA) before COUCHMIX ESP so an interrupted transfer
        # never leaves the boot selector pointing at a half-written slot.
        say(f"Flashing ROOT_A to {target.serial} …")
        run_fastboot(exe, ["-s", target.serial, "flash", "ROOT_A", rootfs_simg],
                     device, work, capture=False, timeout=900)
        if data_simg is not None:
            say(f"Flashing DATA to {target.serial} …")
            run_fastboot(exe, ["-s", target.serial, "flash", "DATA", data_simg],
                         device, work, capture=False, timeout=300)
        say(f"Flashing COUCHMIX ESP to {target.serial} …")
        run_fastboot(exe, ["-s", target.serial, "flash", "COUCHMIX", esp_path],
                     device, work, capture=False, timeout=180)

    label = board or target.board or target.product
    say(f"Rebooting {label} into Couchmix …")
    run_fastboot(exe, ["-s", target.serial, "reboot"], device, work, timeout=30)


def repair_slots(exe, target, device, work, *, images, board=None):
    """Flash both marked roots. The first boot resets the selector on the existing ESP."""
    if not target.has_couchmix_layout:
        raise Fail(f"{target.serial} does not have the Couchmix A/B UFS partition layout; run a full flash instead")
    for label in ("ROOT_B", "ROOT_A"):
        img = images[label]
        if img.stat().st_size != target.partitions[label]:
            raise Fail(f"signed {label} image size does not match device partition size")
    for label in ("ROOT_B", "ROOT_A"):
        img = images[label]
        simg = work / f"{label.lower()}.simg"
        with img.open("rb") as src:
            sz, chunks = sparse.encode(src, 0, img.stat().st_size, simg, progress=_progress_printer(label))
        say(f"Flashing repaired {label} ({sz // MIB} MiB, {chunks} chunks) to {target.serial} …")
        run_fastboot(exe, ["-s", target.serial, "flash", label, simg],
                     device, work, capture=False, timeout=900)
        simg.unlink(missing_ok=True)
    name = board or target.board or target.product
    say(f"Rebooting repaired {name} into Couchmix …")
    run_fastboot(exe, ["-s", target.serial, "reboot"], device, work, timeout=30)
