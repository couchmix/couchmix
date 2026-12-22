#!/usr/bin/python3 -I
"""Extract device-signed AYN Odin 3 firmware from local UFS partitions.

On first boot, mounts the device's own read-only factory Android partitions
(`modem_a`/`modem_b`, `bluetooth_a`/`bluetooth_b`, and `vendor_a`/`vendor_b`
inside `super`), squashes split Qualcomm PIL segments (`.mdt` + `.b*`) into
`.mbn` images, copies the matching PD JSONs, SOCCP, speaker amplifier tuning,
GPU ZAP shader, and WCN7860 Wi-Fi 7 / Bluetooth firmware into
`/data/system/firmware`, synthesizes `ath12k/WCN7860/hw2.0/board-2.bin`,
stages `EFI/couchmix/odin3-zap.cpio` for early `adreno` bring-up, and then
loads `qcom_q6v5_pas`, `qcom_battmgr`, `ath12k_wifi7`, and `hci_uart`.
"""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time

DEFAULT_DEST = Path("/data/system/firmware")
DEFAULT_CARD = Path("/boot/couchmix-card")
DEFAULT_ZAP_OVERLAY = DEFAULT_CARD / "EFI/couchmix/odin3-zap.cpio"
DEFAULT_GRUB_CFG = DEFAULT_CARD / "EFI/BOOT/grub.cfg"
DEFAULT_CMDLINE = Path("/proc/cmdline")
DEFAULT_PARTLABEL_DIR = Path("/dev/disk/by-partlabel")
ERROR_STATUS_PATH = Path("/run/couchmix-firmware-error")
STAMP_NAME = ".odin3-extracted-v1"
ZAP_REL = "qcom/sm8750/ayn/odin3/gen80000_zap.mbn"
ZAP_OVERLAY_REL = "usr/lib/firmware/qcom/sm8750/gen80000_zap.mbn"

LP_GEOMETRY_MAGIC = 0x616C4467  # "gDla"
LP_HEADER_MAGIC = 0x414C5030    # "0PLA"
LP_TARGET_TYPE_LINEAR = 0
SECTOR_SIZE = 512
MAX_MBN_SIZE = 256 * 1024 * 1024

ATH12K_BOARD2_MAGIC = b"QCA-ATH12K-BOARD\x00mmm"
ATH12K_BD_IE_BOARD = 0
ATH12K_BD_IE_REGDB = 1
ATH12K_BD_SUB_NAME = 0
ATH12K_BD_SUB_DATA = 1
WCN7860_BOARD_NAMES = (
    b"bus=pci,vendor=17cb,device=110e,subsystem-vendor=17cb,subsystem-device=110e,qmi-chip-id=2,qmi-board-id=255",
    b"bus=pci,qmi-chip-id=0,qmi-board-id=255",
)

PIL_MODEM_OUTPUTS = (
    ("image/adsp.mdt", "qcom/sm8750/ayn/odin3/adsp.mbn"),
    ("image/adsp_dtb.mdt", "qcom/sm8750/ayn/odin3/adsp_dtb.mbn"),
    ("image/cdsp.mdt", "qcom/sm8750/ayn/odin3/cdsp.mbn"),
    ("image/cdsp_dtb.mdt", "qcom/sm8750/ayn/odin3/cdsp_dtb.mbn"),
)
COPY_MODEM_OUTPUTS = (
    ("image/soccp.mbn", "qcom/sm8750/ayn/odin3/soccp.mbn"),
    ("image/adspr.jsn", "qcom/sm8750/ayn/odin3/adspr.jsn"),
    ("image/adsps.jsn", "qcom/sm8750/ayn/odin3/adsps.jsn"),
    ("image/adspua.jsn", "qcom/sm8750/ayn/odin3/adspua.jsn"),
    ("image/adspuo.jsn", "qcom/sm8750/ayn/odin3/adspuo.jsn"),
    ("image/battmgr.jsn", "qcom/sm8750/ayn/odin3/battmgr.jsn"),
    ("image/cdspr.jsn", "qcom/sm8750/ayn/odin3/cdspr.jsn"),
    ("image/peach/amss20.bin", "ath12k/WCN7860/hw2.0/amss.bin"),
    ("image/peach/aux_ucode20.elf", "ath12k/WCN7860/hw2.0/aux_ucode.bin"),
    ("image/peach/phy_ucode20.elf", "ath12k/WCN7860/hw2.0/m3.bin"),
    ("image/peach/bdwlan.elf", "ath12k/WCN7860/hw2.0/bdwlan.elf"),
    ("image/peach/regdb.bin", "ath12k/WCN7860/hw2.0/regdb.bin"),
    ("image/peach/qdss_trace_config_v2.cfg", "ath12k/WCN7860/hw2.0/qdss.cfg"),
)
BLUETOOTH_OUTPUTS = (
    ("image/gngbtfw20.mbn", "qca/gngbtfw20.mbn"),
    ("image/gngbtnv20.bin", "qca/gngbtnv20.bin"),
)
VENDOR_OUTPUTS = (
    ("firmware/gen80000_zap.mbn", ZAP_REL),
    ("firmware/aw883xx_acf.bin", "qcom/sm8750/ayn/odin3/aw883xx_acf.bin"),
)
BOARD2_REL = "ath12k/WCN7860/hw2.0/board-2.bin"
REQUIRED_FILES = tuple(
    [dst for _, dst in PIL_MODEM_OUTPUTS]
    + [dst for _, dst in COPY_MODEM_OUTPUTS]
    + [BOARD2_REL]
    + [dst for _, dst in BLUETOOTH_OUTPUTS]
    + [dst for _, dst in VENDOR_OUTPUTS]
)


def _atomic_write_bytes(dest, data, mode=0o644, *, fsync_dir=False):
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=dest.parent, prefix="." + dest.name + "-")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as out:
            if mode is not None:
                os.fchmod(out.fileno(), mode)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, dest)
        if fsync_dir:
            dir_fd = os.open(dest.parent, os.O_DIRECTORY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
    finally:
        tmp.unlink(missing_ok=True)


def _atomic_copy_file(src, dest, mode=0o644):
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=dest.parent, prefix="." + dest.name + "-")
    tmp = Path(name)
    digest = hashlib.sha256()
    try:
        with src.open("rb") as inp, os.fdopen(fd, "wb") as out:
            os.fchmod(out.fileno(), mode)
            for chunk in iter(lambda: inp.read(1 << 20), b""):
                digest.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return digest.hexdigest()


def _parse_elf_phdrs(mdt):
    if len(mdt) < 64 or mdt[:4] != b"\x7fELF":
        raise ValueError("not an ELF PIL header (.mdt)")
    ei_class, ei_data = mdt[4], mdt[5]
    if ei_data != 1:
        raise ValueError(f"unsupported ELF endianness: {ei_data}")
    if ei_class == 1:
        e_phoff, = struct.unpack_from("<I", mdt, 28)
        e_phentsize, e_phnum = struct.unpack_from("<HH", mdt, 42)
        if e_phentsize < 32 or e_phnum == 0 or e_phoff + e_phentsize * e_phnum > len(mdt):
            raise ValueError("invalid ELF32 program header table")
        segs = []
        for i in range(e_phnum):
            _ptype, p_offset, _vaddr, _paddr, p_filesz, _memsz, _flags, _align = struct.unpack_from(
                "<8I", mdt, e_phoff + i * e_phentsize
            )
            segs.append((i, p_offset, p_filesz))
    elif ei_class == 2:
        e_phoff, = struct.unpack_from("<Q", mdt, 32)
        e_phentsize, e_phnum = struct.unpack_from("<HH", mdt, 54)
        if e_phentsize < 56 or e_phnum == 0 or e_phoff + e_phentsize * e_phnum > len(mdt):
            raise ValueError("invalid ELF64 program header table")
        segs = []
        for i in range(e_phnum):
            _ptype, _flags, p_offset, _vaddr, _paddr, p_filesz, _memsz, _align = struct.unpack_from(
                "<IIQQQQQQ", mdt, e_phoff + i * e_phentsize
            )
            segs.append((i, p_offset, p_filesz))
    else:
        raise ValueError(f"unsupported ELF class: {ei_class}")
    return e_phoff + e_phentsize * e_phnum, segs


def pil_squash(mdt_path, dest_path):
    """Combine a split Qualcomm PIL `.mdt` + `.bXX` image into a single `.mbn` file."""
    mdt_path = Path(mdt_path)
    dest_path = Path(dest_path)
    mdt = mdt_path.read_bytes()
    hdr_end, segs = _parse_elf_phdrs(mdt)

    total_size = max((off + fsz for _, off, fsz in segs if fsz > 0), default=0)
    if total_size == 0 or total_size > MAX_MBN_SIZE:
        raise ValueError(f"invalid squashed MBN size {total_size} for {mdt_path.name}")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=dest_path.parent, prefix="." + dest_path.name + "-")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w+b") as out:
            os.fchmod(out.fileno(), 0o644)
            out.truncate(total_size)
            wrote_header = False
            for idx, p_offset, p_filesz in segs:
                if p_filesz == 0:
                    continue
                seg_path = mdt_path.with_suffix(f".b{idx:02d}")
                if seg_path.is_file():
                    seg_data = seg_path.read_bytes()
                    if len(seg_data) != p_filesz:
                        raise ValueError(
                            f"{seg_path.name} size {len(seg_data)} does not match p_filesz {p_filesz}"
                        )
                elif idx == 0 and p_offset == 0 and len(mdt) >= p_filesz:
                    seg_data = mdt[:p_filesz]
                else:
                    raise FileNotFoundError(f"missing PIL segment {seg_path.name} for {mdt_path.name}")
                out.seek(p_offset)
                out.write(seg_data)
                if idx == 0 and p_offset == 0:
                    wrote_header = True
            if not wrote_header:
                b00 = mdt_path.with_suffix(".b00")
                hdr = b00.read_bytes() if b00.is_file() else mdt[:hdr_end]
                out.seek(0)
                out.write(hdr)
            out.flush()
            os.fsync(out.fileno())
            out.seek(0)
            digest = hashlib.file_digest(out, "sha256").hexdigest()
        os.replace(tmp, dest_path)
    finally:
        tmp.unlink(missing_ok=True)
    return digest


def _pack_ath12k_ie(ie_id, payload):
    pad = (-len(payload)) % 4
    return struct.pack("<II", ie_id, len(payload)) + payload + (b"m" * pad)


def build_ath12k_board2(bdwlan_bytes, regdb_bytes):
    """Assemble ath12k WCN7860 hw2.0 board-2.bin container from device bdwlan.elf + regdb.bin."""
    if not bdwlan_bytes or not regdb_bytes:
        raise ValueError("empty WCN7860 bdwlan.elf or regdb.bin")
    names = b"".join(_pack_ath12k_ie(ATH12K_BD_SUB_NAME, name) for name in WCN7860_BOARD_NAMES)
    board_ie = _pack_ath12k_ie(
        ATH12K_BD_IE_BOARD,
        names + _pack_ath12k_ie(ATH12K_BD_SUB_DATA, bdwlan_bytes),
    )
    regdb_ie = _pack_ath12k_ie(
        ATH12K_BD_IE_REGDB,
        names + _pack_ath12k_ie(ATH12K_BD_SUB_DATA, regdb_bytes),
    )
    return ATH12K_BOARD2_MAGIC + board_ie + regdb_ie


def _read_lp_geometry(fh):
    for offset in (0x1000, 0x2000):
        fh.seek(offset)
        raw = fh.read(52)
        if len(raw) < 52:
            continue
        magic, struct_size, checksum, max_size, slot_count, block_size = struct.unpack("<II32sIII", raw)
        if magic != LP_GEOMETRY_MAGIC or struct_size < 52 or struct_size > 4096:
            continue
        fh.seek(offset)
        full = bytearray(fh.read(struct_size))
        if len(full) != struct_size:
            continue
        full[8:40] = b"\x00" * 32
        if hashlib.sha256(full).digest() != checksum:
            continue
        if max_size < 256 or slot_count < 1 or slot_count > 16:
            continue
        return max_size, slot_count, block_size
    raise ValueError("valid Android LP metadata geometry not found in super partition")


def _read_lp_slot(fh, offset):
    fh.seek(offset)
    prefix = fh.read(128)
    if len(prefix) < 128:
        return None
    magic, major, minor, header_size, header_checksum, tables_size, tables_checksum = struct.unpack_from(
        "<IHHI32sI32s", prefix, 0
    )
    if magic != LP_HEADER_MAGIC or major != 10 or header_size < 128 or header_size > 4096:
        return None
    fh.seek(offset)
    hdr = bytearray(fh.read(header_size))
    if len(hdr) != header_size:
        return None
    hdr[12:44] = b"\x00" * 32
    if hashlib.sha256(hdr).digest() != header_checksum:
        return None
    if tables_size > 16 * 1024 * 1024:
        return None
    fh.seek(offset + header_size)
    tables = fh.read(tables_size)
    if len(tables) != tables_size or hashlib.sha256(tables).digest() != tables_checksum:
        return None

    part_off, part_num, part_sz = struct.unpack_from("<3I", prefix, 80)
    ext_off, ext_num, ext_sz = struct.unpack_from("<3I", prefix, 92)
    if part_sz < 52 or ext_sz < 24:
        return None
    if part_off + part_num * part_sz > tables_size or ext_off + ext_num * ext_sz > tables_size:
        return None

    extents = []
    for i in range(ext_num):
        num_sectors, target_type, target_data, target_source = struct.unpack_from(
            "<QIQI", tables, ext_off + i * ext_sz
        )
        extents.append((num_sectors, target_type, target_data, target_source))

    partitions = {}
    for i in range(part_num):
        raw_name, _attrs, first_ext, num_ext, _group = struct.unpack_from(
            "<36s4I", tables, part_off + i * part_sz
        )
        name = raw_name.split(b"\x00", 1)[0].decode("ascii", "replace")
        if first_ext + num_ext > len(extents):
            continue
        part_exts = extents[first_ext:first_ext + num_ext]
        if part_exts:
            partitions[name] = part_exts
    return partitions


def parse_super_partitions(super_path):
    """Parse Android LP metadata from `super` and return {name: [(offset_bytes, size_bytes), ...]}."""
    with Path(super_path).open("rb") as fh:
        max_size, slot_count, _block_size = _read_lp_geometry(fh)
        primary_base = 0x3000
        backup_base = primary_base + slot_count * max_size
        found = {}
        for slot in range(slot_count):
            parsed = _read_lp_slot(fh, primary_base + slot * max_size)
            if parsed is None:
                parsed = _read_lp_slot(fh, backup_base + slot * max_size)
            if not parsed:
                continue
            for name, raw_exts in parsed.items():
                if name in found:
                    continue
                linear = []
                valid = True
                for num_sectors, target_type, target_data, target_source in raw_exts:
                    if target_type != LP_TARGET_TYPE_LINEAR or target_source != 0 or num_sectors == 0:
                        valid = False
                        break
                    linear.append((target_data * SECTOR_SIZE, num_sectors * SECTOR_SIZE))
                if valid and linear:
                    found[name] = linear
    if not found:
        raise ValueError(f"no readable Android LP partitions found in {super_path}")
    return found


def _detect_vendor_fs(super_path, first_offset):
    with Path(super_path).open("rb") as fh:
        fh.seek(first_offset + 1024)
        sb = fh.read(64)
    if len(sb) >= 58 and struct.unpack_from("<H", sb, 56)[0] == 0xEF53:
        return "ext4", ["noload"]
    if len(sb) >= 4 and struct.unpack_from("<I", sb, 0)[0] == 0xE0F5E1E2:
        return "erofs", []
    return None, []


@contextmanager
def _mount_readonly(dev, *, fstype=None, extra_opts=(), run=subprocess.run):
    mnt = Path(tempfile.mkdtemp(prefix="couchmix-fw-mnt-"))
    opts = ["ro", "noexec", "nosuid", "nodev", *extra_opts]
    cmd = ["mount"]
    if fstype:
        cmd.extend(["-t", fstype])
    cmd.extend(["-o", ",".join(opts), str(dev), str(mnt)])
    mounted = False
    try:
        run(cmd, check=True)
        mounted = True
        yield mnt
    finally:
        if mounted:
            run(["umount", str(mnt)], check=False)
        try:
            mnt.rmdir()
        except OSError:
            pass


@contextmanager
def _mount_super_partition(super_path, extents, *, run=subprocess.run):
    fstype, extra = _detect_vendor_fs(super_path, extents[0][0])
    if len(extents) == 1:
        offset, size = extents[0]
        opts = ["loop", f"offset={offset}", f"sizelimit={size}", *extra]
        with _mount_readonly(super_path, fstype=fstype, extra_opts=opts, run=run) as mnt:
            yield mnt
        return

    dmsetup = shutil.which("dmsetup")
    if not dmsetup:
        raise RuntimeError(
            f"multi-extent Android vendor partition ({len(extents)} extents) requires dmsetup"
        )
    dm_name = f"couchmix-vendor-{os.getpid()}"
    table_lines = []
    logical_sector = 0
    for offset, size in extents:
        sectors = size // SECTOR_SIZE
        phys_sector = offset // SECTOR_SIZE
        table_lines.append(f"{logical_sector} {sectors} linear {super_path} {phys_sector}")
        logical_sector += sectors
    table = "\n".join(table_lines) + "\n"
    created = False
    try:
        run([dmsetup, "create", "--readonly", dm_name], input=table.encode("ascii"), check=True)
        created = True
        with _mount_readonly(f"/dev/mapper/{dm_name}", fstype=fstype, extra_opts=extra, run=run) as mnt:
            yield mnt
    finally:
        if created:
            run([dmsetup, "remove", dm_name], check=False)


def is_extracted(dest_dir):
    dest_dir = Path(dest_dir)
    stamp = dest_dir / STAMP_NAME
    if not stamp.is_file() or stamp.is_symlink():
        return False
    for rel in REQUIRED_FILES:
        path = dest_dir / rel
        if not path.is_file() or path.is_symlink() or path.stat().st_size == 0:
            return False
    return True


def _wait_for_any(partlabel_dir, names, timeout=5.0):
    deadline = time.monotonic() + timeout
    while True:
        for name in names:
            cand = partlabel_dir / name
            if cand.exists():
                return cand
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.2)


def extract_from_mounts(modem_root, bt_root, vendor_root, dest_dir):
    """Extract all required Odin 3 firmware files from mounted modem, bluetooth, and vendor trees."""
    modem_root = Path(modem_root)
    bt_root = Path(bt_root)
    vendor_root = Path(vendor_root)
    dest_dir = Path(dest_dir)
    manifest = {}

    for src_rel, dst_rel in PIL_MODEM_OUTPUTS:
        src = modem_root / src_rel
        if not src.is_file():
            raise FileNotFoundError(f"missing {src_rel} in modem partition")
        manifest[dst_rel] = pil_squash(src, dest_dir / dst_rel)

    for src_rel, dst_rel in COPY_MODEM_OUTPUTS:
        src = modem_root / src_rel
        if src.is_file():
            manifest[dst_rel] = _atomic_copy_file(src, dest_dir / dst_rel)
        elif src_rel.endswith(".mbn") and (modem_root / (src_rel[:-4] + ".mdt")).is_file():
            manifest[dst_rel] = pil_squash(modem_root / (src_rel[:-4] + ".mdt"), dest_dir / dst_rel)
        else:
            raise FileNotFoundError(f"missing {src_rel} in modem partition")

    bdwlan_bytes = (dest_dir / "ath12k/WCN7860/hw2.0/bdwlan.elf").read_bytes()
    regdb_bytes = (dest_dir / "ath12k/WCN7860/hw2.0/regdb.bin").read_bytes()
    board2_bytes = build_ath12k_board2(bdwlan_bytes, regdb_bytes)
    _atomic_write_bytes(dest_dir / BOARD2_REL, board2_bytes, mode=0o644)
    manifest[BOARD2_REL] = hashlib.sha256(board2_bytes).hexdigest()

    for src_rel, dst_rel in BLUETOOTH_OUTPUTS:
        src = bt_root / src_rel
        if not src.is_file():
            raise FileNotFoundError(f"missing {src_rel} in bluetooth partition")
        manifest[dst_rel] = _atomic_copy_file(src, dest_dir / dst_rel)
    bt_img = bt_root / "image"
    if bt_img.is_dir():
        for extra in sorted(bt_img.glob("gngbtnv20.b*")):
            if not extra.is_file() or extra.name == "gngbtnv20.bin":
                continue
            dst_rel = f"qca/{extra.name}"
            manifest[dst_rel] = _atomic_copy_file(extra, dest_dir / dst_rel)

    for src_rel, dst_rel in VENDOR_OUTPUTS:
        src = vendor_root / src_rel
        if src.is_file():
            manifest[dst_rel] = _atomic_copy_file(src, dest_dir / dst_rel)
        elif src_rel.endswith(".mbn") and (vendor_root / (src_rel[:-4] + ".mdt")).is_file():
            manifest[dst_rel] = pil_squash(vendor_root / (src_rel[:-4] + ".mdt"), dest_dir / dst_rel)
        else:
            raise FileNotFoundError(f"missing {src_rel} in vendor partition")

    _atomic_write_bytes(
        dest_dir / STAMP_NAME,
        (json.dumps({"version": 1, "files": manifest}, indent=2, sort_keys=True) + "\n").encode("ascii"),
        mode=0o644,
    )
    return manifest


def extract_firmware(dest_dir=DEFAULT_DEST, partlabel_dir=DEFAULT_PARTLABEL_DIR, *, run=subprocess.run, force=False):
    dest_dir = Path(dest_dir)
    partlabel_dir = Path(partlabel_dir)
    if not force and is_extracted(dest_dir):
        return False

    if dest_dir == DEFAULT_DEST:
        res = run(["mountpoint", "-q", "--", "/data"], check=False)
        if res.returncode != 0:
            raise RuntimeError("/data is not mounted; refusing to extract firmware into rootfs")

    if not any((partlabel_dir / n).exists() for n in ("modem_a", "modem_b")):
        _wait_for_any(partlabel_dir, ("modem_a", "modem_b"))
    if not any((partlabel_dir / n).exists() for n in ("bluetooth_a", "bluetooth_b")):
        _wait_for_any(partlabel_dir, ("bluetooth_a", "bluetooth_b"))
    super_dev = _wait_for_any(partlabel_dir, ("super",))
    if super_dev is None:
        raise FileNotFoundError(f"super partition not found under {partlabel_dir}")

    super_parts = parse_super_partitions(super_dev)
    vendor_candidates = [name for name in ("vendor_a", "vendor_b") if name in super_parts]
    if not vendor_candidates:
        raise FileNotFoundError(f"neither vendor_a nor vendor_b found in {super_dev}")

    last_err = None
    for modem_name in ("modem_a", "modem_b"):
        modem_dev = partlabel_dir / modem_name
        if not modem_dev.exists():
            continue
        for bt_name in ("bluetooth_a", "bluetooth_b"):
            bt_dev = partlabel_dir / bt_name
            if not bt_dev.exists():
                continue
            for vendor_name in vendor_candidates:
                try:
                    with _mount_readonly(modem_dev, fstype="vfat", run=run) as modem_mnt, \
                         _mount_readonly(bt_dev, fstype="vfat", run=run) as bt_mnt, \
                         _mount_super_partition(super_dev, super_parts[vendor_name], run=run) as vendor_mnt:
                        extract_from_mounts(modem_mnt, bt_mnt, vendor_mnt, dest_dir)
                    return True
                except (FileNotFoundError, ValueError, subprocess.CalledProcessError) as exc:
                    last_err = exc
    raise RuntimeError(f"could not extract Odin 3 firmware from UFS partitions: {last_err}")


def _cpio_newc_entry(name, mode, data=b"", *, ino=1, nlink=1):
    name_bytes = name.encode("ascii") + b"\x00"
    hdr = (
        f"070701{ino:08x}{mode:08x}{0:08x}{0:08x}{nlink:08x}{0:08x}"
        f"{len(data):08x}{0:08x}{0:08x}{0:08x}{0:08x}{len(name_bytes):08x}{0:08x}"
    ).encode("ascii")
    out = bytearray(hdr)
    out += name_bytes
    out += b"\x00" * ((-len(out)) % 4)
    out += data
    out += b"\x00" * ((-len(out)) % 4)
    return bytes(out)


def build_zap_overlay_cpio(zap_bytes):
    """Pack device-extracted gen80000_zap.mbn into a deterministic SVR4 newc initrd overlay."""
    if not zap_bytes or len(zap_bytes) > MAX_MBN_SIZE:
        raise ValueError(f"invalid gen80000_zap.mbn size: {len(zap_bytes)}")
    out = bytearray()
    parts = ZAP_OVERLAY_REL.split("/")
    ino = 1
    for depth in range(1, len(parts)):
        out += _cpio_newc_entry("/".join(parts[:depth]), 0o040755, ino=ino, nlink=2)
        ino += 1
    out += _cpio_newc_entry(ZAP_OVERLAY_REL, 0o100644, zap_bytes, ino=ino, nlink=1)
    out += _cpio_newc_entry("TRAILER!!!", 0, ino=0, nlink=1)
    out += b"\x00" * ((-len(out)) % 512)
    return bytes(out)


def sync_zap_overlay(dest_dir=None, overlay_path=None, *, run=subprocess.run):
    """Install or update the ESP initrd overlay so built-in msm/adreno loads gen80000_zap.mbn at boot."""
    dest_dir = Path(DEFAULT_DEST if dest_dir is None else dest_dir)
    overlay_path = Path(DEFAULT_ZAP_OVERLAY if overlay_path is None else overlay_path)
    zap_src = dest_dir / ZAP_REL
    if not zap_src.is_file() or zap_src.is_symlink():
        raise FileNotFoundError(f"missing extracted ZAP firmware: {zap_src}")
    payload = build_zap_overlay_cpio(zap_src.read_bytes())

    if overlay_path == DEFAULT_ZAP_OVERLAY:
        res = run(["mountpoint", "-q", "--", str(DEFAULT_CARD)], check=False)
        if res.returncode != 0:
            raise RuntimeError(f"{DEFAULT_CARD} is not mounted; cannot install GPU ZAP initrd overlay")

    if overlay_path.is_file() and not overlay_path.is_symlink():
        try:
            if overlay_path.read_bytes() == payload:
                return False
        except OSError:
            pass
    # ESP is VFAT (umask=0077), which rejects POSIX fchmod().
    _atomic_write_bytes(overlay_path, payload, mode=None, fsync_dir=True)
    return True


def should_reboot_for_zap_overlay(
    overlay_updated,
    *,
    cmdline_path=None,
    grub_cfg_path=None,
):
    """Reboot once after installing a new ZAP overlay so built-in adreno initializes cleanly.

    Never reboots an unconfirmed A/B OTA trial (which would roll back) or a
    legacy GRUB menu that does not export `cmx_state` to `couchmix-slot.cfg`.
    """
    if not overlay_updated:
        return False
    cmdline_path = DEFAULT_CMDLINE if cmdline_path is None else cmdline_path
    grub_cfg_path = DEFAULT_GRUB_CFG if grub_cfg_path is None else grub_cfg_path
    try:
        tokens = Path(cmdline_path).read_text(encoding="ascii", errors="replace").split()
        grub_cfg = Path(grub_cfg_path).read_text(encoding="ascii", errors="replace")
    except OSError:
        return False
    if "couchmix.trial=1" in tokens:
        return False
    return "export cmx_state" in grub_cfg


def reboot_for_zap_overlay(*, run=subprocess.run):
    try:
        run(["systemctl", "--no-block", "reboot"], check=True)
    except subprocess.CalledProcessError as exc:
        if exc.returncode != -signal.SIGTERM:
            raise


def load_board_modules(*, run=subprocess.run):
    for mod in ("qcom_q6v5_pas", "qcom_battmgr", "ath12k_wifi7", "hci_uart"):
        run(["modprobe", mod], check=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path, default=DEFAULT_DEST)
    parser.add_argument("--partlabel-dir", type=Path, default=DEFAULT_PARTLABEL_DIR)
    parser.add_argument("--zap-overlay", type=Path, default=None,
                        help="path to write the ESP initrd overlay cpio for gen80000_zap.mbn")
    parser.add_argument("--extract-only", action="store_true",
                        help="extract firmware without loading kernel modules or rebooting")
    parser.add_argument("--no-reboot", action="store_true",
                        help="do not reboot after installing a new ZAP initrd overlay")
    parser.add_argument("--force", action="store_true",
                        help="re-extract even if the stamp and files are already present")
    args = parser.parse_args(argv)
    try:
        extracted = extract_firmware(args.dest, args.partlabel_dir, force=args.force)
        if extracted:
            print(f"Extracted Odin 3 device firmware into {args.dest}", flush=True)
        overlay_updated = False
        if not args.extract_only or args.zap_overlay is not None:
            overlay_path = args.zap_overlay if args.zap_overlay is not None else DEFAULT_ZAP_OVERLAY
            overlay_updated = sync_zap_overlay(args.dest, overlay_path)
            if overlay_updated:
                print(f"Installed Odin 3 GPU ZAP initrd overlay at {overlay_path}", flush=True)
        if args.dest == DEFAULT_DEST:
            ERROR_STATUS_PATH.unlink(missing_ok=True)
        if not args.extract_only:
            if (not args.no_reboot and args.dest == DEFAULT_DEST
                    and should_reboot_for_zap_overlay(overlay_updated)):
                print("Rebooting once so Adreno 830 loads gen80000_zap.mbn during early boot", flush=True)
                reboot_for_zap_overlay()
                return 0
            load_board_modules()
    except Exception as exc:
        msg = f"couchmix-odin3-firmware: {exc}"
        print(msg, file=sys.stderr)
        if args.dest == DEFAULT_DEST:
            try:
                _atomic_write_bytes(ERROR_STATUS_PATH, (msg + "\n").encode("utf-8"), mode=0o644)
            except OSError:
                pass
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
