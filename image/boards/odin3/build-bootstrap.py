#!/usr/bin/env python3
"""Build the parameterized UEFI RAM repartition bootstrapper for AYN Odin 3 (SM8750).

On SM8750, Qualcomm ABL's legacy `fastboot boot` path fails when applying
Android DTBO/Gunyah overlays onto mainline DTBs. Instead, OpenABL v1.3 natively
boots Boot Loader Specification Type #1 entries (`/loader/entries/*.conf`) from
any 4096-byte-sector FAT32 partition on UFS.

This tool builds an Android sparse (`0xED26FF3A`) 4096-byte-sector FAT32 image
containing `/loader/loader.conf`, a fixed 1024-byte `/loader/entries/bootstrap.conf`
entry (patched in place by `couchmix flash` with `couchmix.android_gib`,
`couchmix.root_a_uuid`, and `couchmix.root_b_uuid`), `/vmlinuz`, `/initrd.img`,
and `/odin3.dtb`.

On boot, /init verifies the Odin 3 UFS LUN 0 (`p1..p16`) layout fingerprint,
deletes only `userdata`/`COUCHMIX`/`ROOT_A`/`ROOT_B`/`DATA`, expands the GPT
to 128 entries, creates the Couchmix A/B layout, clears stale superblocks on
recreated `userdata` and `DATA`, writes `bootonce-bootloader` to `misc`
(`/dev/sda11`), and reboots straight back into OpenABL Fastboot.
"""
import argparse
import gzip
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

SECTOR = 4096
TOTAL_SECTORS = 67584  # 264 MiB -> 67,416 clusters (> 65,525 minimum for FAT32)
RESERVED = 32
NUM_FATS = 2
FAT_SECTORS = 68  # 68 * 4096 / 4 = 69,632 entries >= TOTAL_SECTORS
DATA_START = RESERVED + NUM_FATS * FAT_SECTORS

BOOT_ENTRY_SIZE = 1024
DEFAULT_CMDLINE = (
    "clk_ignore_unused pd_ignore_unused video=efifb:off irqaffinity=0-1 "
    "nosoftlockup arm64.nopauth efi=noruntime console=tty0 fbcon=rotate:1 rdinit=/init"
)

SPARSE_MAGIC = 0xED26FF3A
SPARSE_FILE_HDR_SZ = 28
SPARSE_CHUNK_HDR_SZ = 12
CHUNK_TYPE_RAW = 0xCAC1
CHUNK_TYPE_FILL = 0xCAC2
MAX_CHUNK_BLOCKS = 16384  # 64 MiB per chunk

INIT_SCRIPT = r"""#!/bin/busybox sh
set -eu
/bin/busybox --install -s /bin
export PATH=/bin:/sbin:/usr/bin:/usr/sbin

mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev || true

fail() {
    echo "COUCHMIX-BOOTSTRAP ERROR: $*" >&2
    sync
    # Always try to bounce back to Fastboot even on failure so USB stays reachable.
    enter_fastboot || true
    sleep 2
    reboot -f
}

enter_fastboot() {
    for cell in /sys/bus/nvmem/devices/*/cells/reboot-reason@48,1; do
        if [ -e "$cell" ]; then
            nvmem="${cell%/cells/*}/nvmem"
            if [ -w "$nvmem" ]; then
                printf '\004' | dd of="$nvmem" bs=1 seek=72 count=1 conv=notrunc 2>/dev/null || true
                sync
                return 0
            fi
        fi
    done
    if [ -n "${MISC_DEV:-}" ] && [ -b "$MISC_DEV" ]; then
        printf 'bootonce-bootloader\0\0\0\0\0\0\0\0\0\0\0\0\0' | dd of="$MISC_DEV" bs=32 count=1 conv=notrunc 2>/dev/null || true
        sync
        return 0
    fi
    return 1
}

ANDROID_GIB=24
ROOT_A_UUID="0f5c4100-4f44-494e-3250-524f4f544100"
ROOT_B_UUID="0f5c4100-4f44-494e-3250-524f4f544200"

for tok in $(cat /proc/cmdline); do
    case "$tok" in
        couchmix.android_gib=*) ANDROID_GIB="${tok#*=}" ;;
        couchmix.root_a_uuid=*) ROOT_A_UUID="${tok#*=}" ;;
        couchmix.root_b_uuid=*) ROOT_B_UUID="${tok#*=}" ;;
    esac
done

case "$ANDROID_GIB" in
    ''|*[!0-9]*) fail "invalid couchmix.android_gib=$ANDROID_GIB" ;;
esac
if [ "$ANDROID_GIB" -ne 0 ] && { [ "$ANDROID_GIB" -lt 8 ] || [ "$ANDROID_GIB" -gt 96 ]; }; then
    fail "couchmix.android_gib=$ANDROID_GIB out of range (0 or 8..96)"
fi

i=0
while [ ! -b /dev/sda ] && [ "$i" -lt 150 ]; do
    sleep 0.1
    i=$((i + 1))
done
[ -b /dev/sda ] || fail "/dev/sda did not appear"

find_part_by_name() {
    target="$1"
    for p in /sys/block/sda/sda*; do
        [ -f "$p/uevent" ] || continue
        pname=$(sed -n 's/^PARTNAME=//p' "$p/uevent")
        if [ "$pname" = "$target" ]; then
            cat "$p/partition"
            return 0
        fi
    done
    return 1
}

MISC_NUM=$(find_part_by_name misc || true)
[ -n "$MISC_NUM" ] || fail "misc partition not found on /dev/sda"
MISC_DEV="/dev/sda${MISC_NUM}"

# Verify UFS LUN 0 geometry and AYN Odin 3 stock p1..p16 layout fingerprint
# before modifying any GPT entries (protects non-Odin3 devices sharing OpenABL).
LOGICAL_BS=$(cat /sys/block/sda/queue/logical_block_size 2>/dev/null || echo 0)
[ "$LOGICAL_BS" = "4096" ] || fail "expected 4096-byte UFS logical sectors on /dev/sda (got $LOGICAL_BS)"
SDA_SECTORS=$(cat /sys/block/sda/size 2>/dev/null || echo 0)
[ "$SDA_SECTORS" -ge 134217728 ] || fail "/dev/sda smaller than 64 GiB ($SDA_SECTORS sectors)"
for spec in 1:nvdata1 5:persist 11:misc 12:metadata 13:vbmeta_system_a 14:vbmeta_system_b 15:super 16:rawdump; do
    exp_num="${spec%%:*}"
    exp_name="${spec#*:}"
    got_num=$(find_part_by_name "$exp_name" || true)
    [ "$got_num" = "$exp_num" ] || fail "partition layout mismatch: expected $exp_name at /dev/sda$exp_num (found '${got_num:-none}')"
done

echo "COUCHMIX-BOOTSTRAP: repartitioning /dev/sda (android_gib=${ANDROID_GIB})"

# Expand GPT entry table to 128 slots and relocate backup header to end of LUN 0.
sgdisk -S 128 /dev/sda || fail "sgdisk -S 128 failed"
sgdisk -e /dev/sda || fail "sgdisk -e failed"

# Delete ONLY Couchmix partitions and userdata; p1..p16 are never touched.
for name in DATA ROOT_B ROOT_A COUCHMIX userdata; do
    num=$(find_part_by_name "$name" || true)
    if [ -n "$num" ]; then
        if [ "$num" -le 16 ]; then
            fail "refusing to delete protected partition $num ($name)"
        fi
        sgdisk -d "$num" /dev/sda || fail "sgdisk -d $num ($name) failed"
    fi
done

NEXT=17
if [ "$ANDROID_GIB" -gt 0 ]; then
    sgdisk -n "${NEXT}:0:+${ANDROID_GIB}G" -t "${NEXT}:8300" -c "${NEXT}:userdata" /dev/sda \
        || fail "failed to create userdata"
    USERDATA_NUM="$NEXT"
    NEXT=$((NEXT + 1))
else
    USERDATA_NUM=""
fi

ESP_NUM="$NEXT"; NEXT=$((NEXT + 1))
ROOT_A_NUM="$NEXT"; NEXT=$((NEXT + 1))
ROOT_B_NUM="$NEXT"; NEXT=$((NEXT + 1))
DATA_NUM="$NEXT"

sgdisk \
    -n "${ESP_NUM}:0:+128M"  -t "${ESP_NUM}:EF00"    -c "${ESP_NUM}:COUCHMIX" \
    -n "${ROOT_A_NUM}:0:+4G" -t "${ROOT_A_NUM}:8300" -c "${ROOT_A_NUM}:ROOT_A" -u "${ROOT_A_NUM}:${ROOT_A_UUID}" \
    -n "${ROOT_B_NUM}:0:+4G" -t "${ROOT_B_NUM}:8300" -c "${ROOT_B_NUM}:ROOT_B" -u "${ROOT_B_NUM}:${ROOT_B_UUID}" \
    -n "${DATA_NUM}:0:0"     -t "${DATA_NUM}:8300"   -c "${DATA_NUM}:DATA" \
    /dev/sda || fail "failed to create Couchmix A/B partitions"

sgdisk -v /dev/sda || fail "GPT verification failed"
partprobe /dev/sda 2>/dev/null || blockdev --rereadpt /dev/sda 2>/dev/null || true
sleep 1

# Clear superblocks on recreated userdata and DATA so neither Android nor
# OpenABL sees a stale FAT32 bootstrap filesystem from the transient flash.
for part_num in "$USERDATA_NUM" "$ESP_NUM" "$DATA_NUM"; do
    if [ -n "$part_num" ] && [ -b "/dev/sda${part_num}" ]; then
        dd if=/dev/zero of="/dev/sda${part_num}" bs=1M count=1 conv=fsync 2>/dev/null || true
    fi
done

# Set SM8750 PMIC SDAM reboot-reason (mode-bootloader = 2 -> 0x04 at offset 0x48)
# so OpenABL v1.3 re-enters Fastboot automatically on reboot.
enter_fastboot || fail "failed to arm bootloader reboot mode"
echo "COUCHMIX-BOOTSTRAP: done, rebooting into Fastboot"
reboot -f
"""


def _readelf():
    return shutil.which("aarch64-linux-gnu-readelf") or shutil.which("readelf") or "readelf"


def _copy_elf_with_libs(binary, rootfs, sysroot):
    dest = rootfs / "sbin" / Path(binary).name
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(binary, dest)
    dest.chmod(0o755)
    readelf = _readelf()
    out = subprocess.check_output([readelf, "-d", str(binary)], text=True)
    needed = [
        line.split("[", 1)[1].split("]", 1)[0]
        for line in out.splitlines()
        if "(NEEDED)" in line and "[" in line
    ]
    seen = set()
    queue = list(needed)
    lib_dirs = [
        sysroot / "lib/aarch64-linux-gnu",
        sysroot / "usr/lib/aarch64-linux-gnu",
        sysroot / "lib",
        sysroot / "usr/lib",
    ]
    while queue:
        lib = queue.pop(0)
        if lib in seen:
            continue
        seen.add(lib)
        found = next((d / lib for d in lib_dirs if (d / lib).exists()), None)
        if not found:
            raise FileNotFoundError(f"could not locate shared library {lib} under {sysroot}")
        real = found.resolve()
        target = rootfs / "lib/aarch64-linux-gnu" / lib
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(real, target)
        sub = subprocess.check_output([readelf, "-d", str(real)], text=True)
        for line in sub.splitlines():
            if "(NEEDED)" in line and "[" in line:
                dep = line.split("[", 1)[1].split("]", 1)[0]
                if dep not in seen:
                    queue.append(dep)
    ld = next(
        (
            p for p in (
                sysroot / "lib/ld-linux-aarch64.so.1",
                sysroot / "lib/aarch64-linux-gnu/ld-linux-aarch64.so.1",
                sysroot / "usr/lib/ld-linux-aarch64.so.1",
                sysroot / "usr/lib/aarch64-linux-gnu/ld-linux-aarch64.so.1",
            )
            if p.exists()
        ),
        None,
    )
    if needed and not ld:
        raise FileNotFoundError(f"could not locate ld-linux-aarch64.so.1 under {sysroot}")
    if ld:
        ld_dst = rootfs / "lib/ld-linux-aarch64.so.1"
        ld_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ld.resolve(), ld_dst)
        ld_dst.chmod(0o755)


def _pad4(data):
    rem = len(data) % 4
    return data if rem == 0 else data + b"\x00" * (4 - rem)


def _pack_newc_cpio(rootfs):
    """Build a deterministic SVR4 newc cpio archive without relying on host `cpio`."""
    out = bytearray()
    ino = 1

    def emit(name, mode, data=b"", nlink=1):
        nonlocal ino
        nb = name.encode("utf-8") + b"\x00"
        hdr = (
            f"070701{ino:08X}{mode:08X}{0:08X}{0:08X}{nlink:08X}{0:08X}"
            f"{len(data):08X}{0:08X}{0:08X}{0:08X}{0:08X}{len(nb):08X}{0:08X}"
        ).encode("ascii")
        out.extend(_pad4(hdr + nb))
        if data:
            out.extend(_pad4(data))
        ino += 1

    for path in sorted(rootfs.rglob("*"), key=lambda p: p.relative_to(rootfs).as_posix()):
        rel = path.relative_to(rootfs).as_posix()
        st = path.lstat()
        if path.is_symlink():
            target = os.readlink(path).encode("utf-8")
            emit(rel, 0o120777, target, nlink=1)
        elif path.is_dir():
            emit(rel, 0o040755, b"", nlink=2)
        else:
            emit(rel, 0o100000 | (st.st_mode & 0o777), path.read_bytes(), nlink=1)

    emit("TRAILER!!!", 0, b"", nlink=1)
    return bytes(out)


def _sfn_checksum(sfn11):
    total = 0
    for b in sfn11:
        total = (((total & 1) << 7) + (total >> 1) + b) & 0xFF
    return total


def _make_sfn(name):
    base, ext = name.rsplit(".", 1) if "." in name else (name, "")
    up_base = "".join(c for c in base.upper() if c.isalnum() or c in "_-")
    up_ext = "".join(c for c in ext.upper() if c.isalnum() or c in "_-")
    need_lfn = (
        len(base) > 8 or len(ext) > 3 or name != name.upper()
        or up_base != base.upper() or up_ext != ext.upper()
    )
    if len(up_base) > 8 or len(up_ext) > 3:
        sbase = (up_base[:6] + "~1").ljust(8)
        sext = up_ext[:3].ljust(3)
    else:
        sbase = up_base.ljust(8)
        sext = up_ext.ljust(3)
    return (sbase + sext).encode("ascii"), need_lfn


def _lfn_entries(name, sfn11):
    chk = _sfn_checksum(sfn11)
    u16 = [ord(c) for c in name] + [0]
    while len(u16) % 13:
        u16.append(0xFFFF)
    chunks = [u16[i:i + 13] for i in range(0, len(u16), 13)]
    out = bytearray()
    for rev_idx in range(len(chunks), 0, -1):
        ch = chunks[rev_idx - 1]
        seq = rev_idx | (0x40 if rev_idx == len(chunks) else 0)
        entry = bytearray(32)
        entry[0] = seq
        entry[11] = 0x0F
        entry[13] = chk
        struct.pack_into("<5H", entry, 1, *ch[0:5])
        struct.pack_into("<6H", entry, 14, *ch[5:11])
        struct.pack_into("<2H", entry, 28, *ch[11:13])
        out.extend(entry)
    return bytes(out)


def _dir_entry(name, attr, first_cluster, size):
    sfn, need_lfn = _make_sfn(name)
    prefix = _lfn_entries(name, sfn) if need_lfn else b""
    ent = bytearray(32)
    ent[0:11] = sfn
    ent[11] = attr
    for date_field in (16, 18, 24):
        struct.pack_into("<H", ent, date_field, 0x21)  # 1980-01-01
    struct.pack_into("<H", ent, 20, (first_cluster >> 16) & 0xFFFF)
    struct.pack_into("<H", ent, 26, first_cluster & 0xFFFF)
    struct.pack_into("<I", ent, 28, size)
    return prefix + bytes(ent)


def _dot_entry(name11, cluster):
    ent = bytearray(32)
    ent[0:11] = name11
    ent[11] = 0x10
    struct.pack_into("<H", ent, 20, (cluster >> 16) & 0xFFFF)
    struct.pack_into("<H", ent, 26, cluster & 0xFFFF)
    return bytes(ent)


def format_bls_entry(cmdline=DEFAULT_CMDLINE):
    """Build a fixed-size 1024-byte BLS Type #1 entry patchable in place."""
    body = (
        "title Couchmix Odin 3 Bootstrap\n"
        "linux /vmlinuz\n"
        "initrd /initrd.img\n"
        "devicetree /odin3.dtb\n"
        f"options {cmdline.strip()}"
    ).encode("ascii")
    if len(body) >= BOOT_ENTRY_SIZE:
        raise ValueError(f"BLS bootstrap entry exceeds {BOOT_ENTRY_SIZE - 1} bytes")
    return body + b" " * (BOOT_ENTRY_SIZE - 1 - len(body)) + b"\n"


def _pack_uefi_fat32_blocks(kernel_gz, initrd_gz, dtb_bytes, cmdline=DEFAULT_CMDLINE):
    """Build a 4096-byte-sector FAT32 UEFI BLS image as {sector_idx: 4096B block}."""
    fat = [0] * (FAT_SECTORS * SECTOR // 4)
    fat[0] = 0x0FFFFFF8
    fat[1] = 0x0FFFFFFF
    next_cluster = 2
    clusters = {}

    def alloc_blob(data):
        nonlocal next_cluster
        n = max(1, (len(data) + SECTOR - 1) // SECTOR)
        first = next_cluster
        for i in range(n):
            c = next_cluster
            next_cluster += 1
            fat[c] = (c + 1) if i + 1 < n else 0x0FFFFFFF
            chunk = data[i * SECTOR:(i + 1) * SECTOR]
            clusters[c] = chunk.ljust(SECTOR, b"\x00")
        return first

    root_c = alloc_blob(b"")
    loader_c = alloc_blob(b"")
    entries_c = alloc_blob(b"")

    loader_conf = b"default bootstrap.conf\ntimeout 0\n"
    boot_conf = format_bls_entry(cmdline)
    c_loader_conf = alloc_blob(loader_conf)
    c_boot_conf = alloc_blob(boot_conf)
    c_vmlinuz = alloc_blob(kernel_gz)
    c_initrd = alloc_blob(initrd_gz)
    c_dtb = alloc_blob(dtb_bytes)

    if DATA_START + (next_cluster - 2) > TOTAL_SECTORS:
        raise ValueError("bootstrap payload exceeds 264 MiB FAT32 volume capacity")

    vol_label = bytearray(32)
    vol_label[0:11] = b"CMXBOOT    "
    vol_label[11] = 0x08

    root_dir = (
        bytes(vol_label)
        + _dir_entry("loader", 0x10, loader_c, 0)
        + _dir_entry("vmlinuz", 0x20, c_vmlinuz, len(kernel_gz))
        + _dir_entry("initrd.img", 0x20, c_initrd, len(initrd_gz))
        + _dir_entry("odin3.dtb", 0x20, c_dtb, len(dtb_bytes))
    )
    loader_dir = (
        _dot_entry(b".          ", loader_c)
        + _dot_entry(b"..         ", 0)
        + _dir_entry("entries", 0x10, entries_c, 0)
        + _dir_entry("loader.conf", 0x20, c_loader_conf, len(loader_conf))
    )
    entries_dir = (
        _dot_entry(b".          ", entries_c)
        + _dot_entry(b"..         ", loader_c)
        + _dir_entry("bootstrap.conf", 0x20, c_boot_conf, len(boot_conf))
    )
    assert len(root_dir) <= SECTOR and len(loader_dir) <= SECTOR and len(entries_dir) <= SECTOR
    clusters[root_c] = root_dir.ljust(SECTOR, b"\x00")
    clusters[loader_c] = loader_dir.ljust(SECTOR, b"\x00")
    clusters[entries_c] = entries_dir.ljust(SECTOR, b"\x00")

    bpb = bytearray(SECTOR)
    bpb[0:3] = b"\xEB\x58\x90"
    bpb[3:11] = b"MSDOS5.0"
    struct.pack_into("<H", bpb, 11, SECTOR)
    bpb[13] = 1
    struct.pack_into("<H", bpb, 14, RESERVED)
    bpb[16] = NUM_FATS
    bpb[21] = 0xF8
    struct.pack_into("<H", bpb, 24, 63)
    struct.pack_into("<H", bpb, 26, 255)
    struct.pack_into("<I", bpb, 32, TOTAL_SECTORS)
    struct.pack_into("<I", bpb, 36, FAT_SECTORS)
    struct.pack_into("<I", bpb, 44, root_c)
    struct.pack_into("<H", bpb, 48, 1)
    struct.pack_into("<H", bpb, 50, 6)
    bpb[64] = 0x80
    bpb[66] = 0x29
    struct.pack_into("<I", bpb, 67, 0x4F444933)
    bpb[71:82] = b"CMXBOOT    "
    bpb[82:90] = b"FAT32   "
    bpb[510:512] = b"\x55\xAA"

    fsinfo = bytearray(SECTOR)
    struct.pack_into("<I", fsinfo, 0, 0x41615252)
    struct.pack_into("<I", fsinfo, 484, 0x61417272)
    struct.pack_into("<I", fsinfo, 488, (TOTAL_SECTORS - DATA_START) - (next_cluster - 2))
    struct.pack_into("<I", fsinfo, 492, next_cluster)
    struct.pack_into("<I", fsinfo, 508, 0xAA550000)

    fat_bytes = struct.pack(f"<{len(fat)}I", *fat)
    blocks = {
        0: bytes(bpb),
        1: bytes(fsinfo),
        6: bytes(bpb),
        7: bytes(fsinfo),
    }
    for fi in range(NUM_FATS):
        base = RESERVED + fi * FAT_SECTORS
        for s in range(FAT_SECTORS):
            blk = fat_bytes[s * SECTOR:(s + 1) * SECTOR]
            if any(blk):
                blocks[base + s] = blk
    for c, data in clusters.items():
        if any(data):
            blocks[DATA_START + (c - 2)] = data
    return blocks


def _encode_sparse_blocks(blocks, total_blocks=TOTAL_SECTORS, block_size=SECTOR):
    """Encode {block_idx: 4096B data} into a deterministic Android v1.0 sparse image."""
    chunks = []
    idx = 0
    while idx < total_blocks:
        if idx in blocks:
            raw = bytearray()
            count = 0
            while idx < total_blocks and idx in blocks and count < MAX_CHUNK_BLOCKS:
                raw.extend(blocks[idx])
                idx += 1
                count += 1
            hdr = struct.pack("<HHII", CHUNK_TYPE_RAW, 0, count, SPARSE_CHUNK_HDR_SZ + len(raw))
            chunks.append(hdr + bytes(raw))
        else:
            count = 0
            while idx < total_blocks and idx not in blocks and count < MAX_CHUNK_BLOCKS:
                idx += 1
                count += 1
            hdr = struct.pack("<HHII", CHUNK_TYPE_FILL, 0, count, SPARSE_CHUNK_HDR_SZ + 4)
            chunks.append(hdr + b"\x00\x00\x00\x00")
    file_hdr = struct.pack(
        "<IHHHHIIII",
        SPARSE_MAGIC, 1, 0, SPARSE_FILE_HDR_SZ, SPARSE_CHUNK_HDR_SZ,
        block_size, total_blocks, len(chunks), 0,
    )
    return file_hdr + b"".join(chunks)


def build(kernel, dtb, busybox, sgdisk, sysroot, output):
    with tempfile.TemporaryDirectory(prefix="odin3-bootstrap-") as tmp:
        rootfs = Path(tmp) / "initrd"
        for d in ("bin", "sbin", "proc", "sys", "dev", "lib", "lib/aarch64-linux-gnu"):
            (rootfs / d).mkdir(parents=True, exist_ok=True)
        bb_dst = rootfs / "bin/busybox"
        shutil.copy2(busybox, bb_dst)
        bb_dst.chmod(0o755)
        if sysroot:
            _copy_elf_with_libs(sgdisk, rootfs, Path(sysroot))
        else:
            sg_dst = rootfs / "sbin/sgdisk"
            shutil.copy2(sgdisk, sg_dst)
            sg_dst.chmod(0o755)
        init_path = rootfs / "init"
        init_path.write_text(INIT_SCRIPT, encoding="utf-8")
        init_path.chmod(0o755)
        initrd_gz = gzip.compress(_pack_newc_cpio(rootfs), compresslevel=9, mtime=0)

    kernel_raw = Path(kernel).read_bytes()
    kernel_gz = kernel_raw if kernel_raw[:2] == b"\x1f\x8b" else gzip.compress(kernel_raw, compresslevel=9, mtime=0)
    dtb_bytes = Path(dtb).read_bytes()
    blocks = _pack_uefi_fat32_blocks(kernel_gz, initrd_gz, dtb_bytes)
    sparse_img = _encode_sparse_blocks(blocks)
    Path(output).write_bytes(sparse_img)
    print(f"Wrote {output} ({len(sparse_img):,} bytes, sha256={hashlib.sha256(sparse_img).hexdigest()})")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kernel", required=True, help="ARM64 Image or Image.gz (EFI stub)")
    p.add_argument("--dtb", required=True, help="cq8725s-ayn-odin3.dtb")
    p.add_argument("--busybox", required=True, help="static arm64 busybox binary")
    p.add_argument("--sgdisk", required=True, help="arm64 sgdisk binary")
    p.add_argument("--sysroot", help="arm64 sysroot containing shared libraries for sgdisk (omit if static)")
    p.add_argument("-o", "--output", required=True, help="output sparse UEFI FAT32 bootstrap image path")
    args = p.parse_args()
    build(args.kernel, args.dtb, args.busybox, args.sgdisk, args.sysroot, args.output)


if __name__ == "__main__":
    main()
