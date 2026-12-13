"""Locate the card partition in a Couchmix image and provision its FAT root.

Offsets in the partition tables use the image builder's 512-byte sectors.
The FAT reader uses the volume's own sector and cluster geometry. Only the
four card files in the root directory may be changed.
"""

import struct
import re
import uuid
import zlib
from dataclasses import dataclass, replace

from cli_common import Fail
from kit import card
from .flash_image import ARM64_GRUB_BOARDS, RK_BOARDS

SECTOR = 512
ESP = uuid.UUID("c12a7328-f81f-11d2-ba4b-00a0c93ec93b").bytes_le
BASIC_DATA = uuid.UUID("ebd0a0a2-b9e5-4433-87c0-68b6b72699c7").bytes_le
LINUX_FS = uuid.UUID("0fc63daf-8483-4772-8e79-3d69d8477de4").bytes_le
CARD_FILES = (card.PUB, card.WIFI, card.SYSTEM, card.SECRET)
MAX_ROOT_BYTES = 65536 * 32  # maximum FAT directory size
MAX_FILE_BYTES = 64 * 1024  # only provisioning files and the marker are read


def _require(condition, message):
    if not condition:
        raise Fail(f"Invalid Couchmix image: {message}")


def _read(stream, offset, length):
    stream.seek(offset)
    data = stream.read(length)
    _require(len(data) == length, "truncated image")
    return data


def _u16(data, offset):
    return struct.unpack_from("<H", data, offset)[0]


def _u32(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


@dataclass(frozen=True)
class Partition:
    board: str
    start_lba: int
    size_lba: int
    ab_layout: bool = False

    @property
    def offset(self):
        return self.start_lba * SECTOR

    @property
    def size(self):
        return self.size_lba * SECTOR


def _gpt(image, sectors, *, for_repair=False):
    header = bytearray(_read(image, SECTOR, SECTOR))
    _require(header[:8] == b"EFI PART", "missing GPT header")
    size, checksum = struct.unpack_from("<II", header, 12)
    _require(92 <= size <= SECTOR, "bad GPT header size")
    struct.pack_into("<I", header, 16, 0)
    _require(zlib.crc32(header[:size]) == checksum, "GPT header checksum mismatch")
    current, backup, first, last = struct.unpack_from("<4Q", header, 24)
    lba, count, stride, crc = struct.unpack_from("<QIII", header, 72)
    length = count * stride
    _require(current == 1 and 1 < lba and 128 <= stride <= 4096 and stride % 128 == 0
             and 0 < length <= 4 * 1024 * 1024
             and lba + (length + SECTOR - 1) // SECTOR <= first <= last < backup < sectors,
             "bad GPT dimensions")
    table = _read(image, lba * SECTOR, length)
    _require(zlib.crc32(table) == crc, "GPT partition array checksum mismatch")
    if for_repair:
        mirror = bytearray(_read(image, backup * SECTOR, SECTOR))
        mirror_crc = _u32(mirror, 16)
        struct.pack_into("<I", mirror, 16, 0)
        mirror_table, = struct.unpack_from("<Q", mirror, 72)
        _require(mirror[:24] == header[:24] and mirror[40:72] == header[40:72]
                 and mirror[80:size] == header[80:size] and zlib.crc32(mirror[:size]) == mirror_crc
                 and struct.unpack_from("<QQ", mirror, 24) == (backup, current)
                 and last < mirror_table and mirror_table + (length + SECTOR - 1) // SECTOR <= backup
                 and _read(image, mirror_table * SECTOR, length) == table,
                 "backup GPT does not match the primary")
    ranges, matches, layout, partitions, identifiers = [], [], {}, {}, set()
    for pos in range(0, length, stride):
        kind = table[pos:pos + 16]
        if kind == bytes(16):
            continue
        if for_repair:
            identifier = table[pos + 16:pos + 32]
            _require(identifier != bytes(16) and identifier not in identifiers, "duplicate or missing partition UUID")
            identifiers.add(identifier)
        start, end = struct.unpack_from("<QQ", table, pos + 32)
        _require(first <= start <= end <= last, "GPT partition outside usable space")
        ranges.append((start, end))
        try:
            name = table[pos + 56:pos + 128].decode("utf-16le").rstrip("\0")
        except UnicodeDecodeError:
            raise Fail("Invalid Couchmix image: invalid GPT partition name") from None
        layout[1 + pos // stride] = (name, kind)
        partitions[name] = (start, end - start + 1)
        if (name, kind) in (("COUCHMIX", BASIC_DATA), ("COUCHMIX", ESP)):
            matches.append((start, end - start + 1))

    if ("COUCHMIX_USB", ESP) in layout.values():
        _require(layout == {1: ("COUCHMIX_USB", ESP), 2: ("COUCHMIX_LIVE", LINUX_FS)},
                 "unexpected live USB partition layout")
        start, size = partitions["COUCHMIX_USB"]
        return ranges, [Partition("x86_64", start, size)], partitions

    # Released ROCK cards have one FAT card partition and an Armbian root.
    # With A/B, Pi has extra BOOT slots and ARM64 GRUB boards use an ESP.
    board, ab = "rock5c", False
    if any(name in {"ROOT_A", "ROOT_B", "BOOT_A", "BOOT_B", "DATA"} for name, _ in layout.values()):
        pi = any(name in {"BOOT_A", "BOOT_B"} for name, _ in layout.values())
        uefi_esp = layout.get(1) == ("COUCHMIX", ESP)
        labels = ["COUCHMIX"] + (["BOOT_A", "BOOT_B"] if pi else []) + ["ROOT_A", "ROOT_B", "DATA"]
        expected = {
            i: (name, ESP if (uefi_esp and name == "COUCHMIX")
                else BASIC_DATA if name in {"COUCHMIX", "BOOT_A", "BOOT_B"} else LINUX_FS)
            for i, name in enumerate(labels, 1)
        }
        _require(layout == expected, "unexpected A/B partition layout")
        board, ab = ("pi5" if pi else "arm64-grub" if uefi_esp else "rk3588"), True
    else:
        matches = [(start, length) for start, length in matches
                   if ("COUCHMIX", BASIC_DATA) in layout.values()]
    return ranges, [Partition(board, start, length, ab) for start, length in matches], partitions


def locate_all(image, image_size=None):
    """Return (marked card partition, {label: Partition}) for a Couchmix image."""
    if image_size is None:
        image_size = image.seek(0, 2)
    sectors = image_size // SECTOR
    mbr = _read(image, 0, SECTOR)
    _require(mbr[510:] == b"\x55\xaa", "missing partition table")
    entries = [mbr[p:p + 16] for p in range(446, 510, 16) if mbr[p + 4]]
    parts = {}
    if any(entry[4] == 0xee for entry in entries):
        _require(len(entries) == 1, "hybrid MBR is unsupported")
        ranges, matches, parts = _gpt(image, sectors)
    else:
        ranges, matches = [], []
        for entry in entries:
            start, size = struct.unpack_from("<II", entry, 8)
            _require(0 < start and 0 < size and start + size <= sectors, "MBR partition outside image")
            ranges.append((start, start + size - 1))
            if entry[4] in (0x0b, 0x0c):
                matches.append(Partition("pi5", start, size))
    ranges.sort()
    _require(all(left[1] < right[0] for left, right in zip(ranges, ranges[1:])), "overlapping partitions")
    _require(len(matches) == 1, "expected exactly one Couchmix card partition")
    card_part = marked_partition(image, matches[0])
    named = {label: Partition(card_part.board, start, length, card_part.ab_layout)
             for label, (start, length) in parts.items()}
    return card_part, named


def locate(image, image_size=None):
    """Return the marked provisioning partition on released and A/B images."""
    return locate_all(image, image_size)[0]


def marked_partition(image, part, *, repair=False):
    lines = _Volume(image, part.offset, part, repair=repair).check_marker()
    board_ids = [line[6:] for line in lines if line.startswith(b"board=")]
    if part.board == "rk3588":
        # The first A/B release predated Orange Pi support and had no board field.
        if not board_ids:
            return replace(part, board="rock5c")
        _require(len(board_ids) == 1 and board_ids[0] in [b.encode() for b in RK_BOARDS],
                 "invalid RK3588 board marker")
        return replace(part, board=board_ids[0].decode("ascii"))
    if part.board == "arm64-grub":
        _require(len(board_ids) == 1 and board_ids[0] in [b.encode() for b in ARM64_GRUB_BOARDS],
                 "invalid ARM64 GRUB board marker")
        return replace(part, board=board_ids[0].decode("ascii"))
    _require(not board_ids or board_ids == [part.board.encode()], "board marker disagrees with partition layout")
    return part


def repair_layout(image, capacity, board):
    """Resolve repair extents only on recognized A/B media with matching GPT copies."""
    mbr = _read(image, 0, SECTOR)
    kinds = [mbr[i + 4] for i in range(446, 510, 16) if mbr[i + 4]]
    _require(mbr[510:] == b"\x55\xaa" and kinds == [0xee], "expected a protective MBR (a full flash is required for single-root media)")
    ranges, cards, parts = _gpt(image, capacity // SECTOR, for_repair=True)
    _require(len(cards) == 1 and cards[0].ab_layout, "a full flash is required for single-root media")
    extents = sorted(ranges)
    _require(all(a[1] < b[0] for a, b in zip(extents, extents[1:]))
             and extents[0][0] == parts["COUCHMIX"][0] and extents[-1][0] == parts["DATA"][0]
             and extents[0][0] >= (32768 if board in RK_BOARDS else 2048)
             and cards[0].size <= 128 * 1024**2, "invalid or overlapping repair extents")
    _require(marked_partition(image, cards[0], repair=True).board == board, "repair board mismatch")
    return {label: Partition(board, start, length, True) for label, (start, length) in parts.items()}


def _short_checksum(alias):
    total = 0
    for value in alias:
        total = (((total & 1) << 7) + (total >> 1) + value) & 0xff
    return total


def _long_entries(name, alias):
    # All four names are ASCII. VFAT stores up to thirteen UTF-16 code units
    # in each slot, highest sequence number first, followed by the short entry.
    data = name.encode("utf-16le")
    if len(data) % 26:
        data = (data + b"\0\0").ljust((len(data) + 25) // 26 * 26, b"\xff")
    entries = []
    for pos in range(0, len(data), 26):
        chunk = data[pos:pos + 26]
        slot = bytearray(32)
        slot[0] = pos // 26 + 1
        slot[1:11], slot[14:26], slot[28:32] = chunk[:10], chunk[10:22], chunk[22:]
        slot[11], slot[13] = 0x0f, _short_checksum(alias)
        entries.append(slot)
    entries[-1][0] |= 0x40
    return b"".join(reversed(entries))


def _long_name(slots, alias):
    if not slots:
        return None
    checksum = _short_checksum(alias)
    fragments = []
    for index, entry in enumerate(reversed(slots), 1):
        seq = index | (0x40 if index == len(slots) else 0)
        _require(entry[0] == seq and entry[12] == 0 and entry[13] == checksum and entry[26:28] == b"\0\0",
                 "damaged VFAT filename entries")
        fragments.append(entry[1:11] + entry[14:26] + entry[28:32])
    try:
        name = b"".join(fragments).decode("utf-16le")
    except UnicodeDecodeError:
        raise Fail("Invalid Couchmix image: damaged UTF-16 filename") from None
    return name.split("\0", 1)[0]


@dataclass(frozen=True)
class _Entry:
    name: str
    alias: bytes
    start: int  # byte offsets in the root directory buffer
    stop: int
    attributes: int
    cluster: int
    size: int


class _Volume:
    def __init__(self, stream, offset, part, *, repair=False):
        self.stream = stream
        self.offset = offset
        self.size = part.size
        boot = self.read(0, SECTOR)
        self.bps = _u16(boot, 11)
        spc, reserved, copies, entries, total16 = struct.unpack_from("<BHBHH", boot, 13)
        total = total16 or _u32(boot, 32)
        fat16 = _u16(boot, 22)
        fat_sectors = fat16 or _u32(boot, 36)
        _require(boot[510:] == b"\x55\xaa" and self.bps in (512, 1024, 2048, 4096)
                 and spc in (1, 2, 4, 8, 16, 32, 64, 128) and reserved > 0 and copies == 2
                 and total * self.bps <= part.size, "bad FAT geometry")
        root_sectors = (entries * 32 + self.bps - 1) // self.bps
        data_sector = reserved + copies * fat_sectors + root_sectors
        clusters = (total - data_sector) // spc
        self.width = 2 if fat16 else 4
        self.mask = (1 << (16 if fat16 else 28)) - 1
        self.last_cluster = clusters + 1
        self.cluster_size = self.bps * spc
        self.fat_offset = reserved * self.bps
        self.root_offset = (reserved + copies * fat_sectors) * self.bps
        self.data_offset = data_sector * self.bps
        fat_size = fat_sectors * self.bps
        _require((self.last_cluster + 1) * self.width <= fat_size <= 32 * 1024 * 1024, "bad FAT size")
        self.info_offsets = []
        self.root_clusters = []
        if fat16:
            _require((part.ab_layout or part.board == "rock5c") and boot[43:54].rstrip(b" ") == b"COUCHMIX"
                     and entries > 0 and 4085 <= clusters < 65525, "expected FAT16 labelled COUCHMIX")
        else:
            _require((part.board in ("pi5", "x86_64") or part.ab_layout) and entries == 0 and 65525 <= clusters < 0x0ffffff0
                     and not (_u16(boot, 40) & 0x80) and _u16(boot, 42) == 0, "expected mirrored FAT32")
            if part.board == "x86_64":
                _require(boot[71:82].rstrip(b" ") == b"CMX_USB", "expected Couchmix USB FAT32 volume")
            if part.ab_layout:
                _require(boot[71:82].rstrip(b" ") == b"COUCHMIX", "expected FAT32 labelled COUCHMIX")
            info, backup = struct.unpack_from("<HH", boot, 48)
            if 0 < info < reserved:
                self.info_offsets.append(info * self.bps)
                if 0 < backup < reserved and info + backup < reserved:
                    self.info_offsets.append((info + backup) * self.bps)
        self.fat = bytearray(self.read(self.fat_offset, fat_size))
        mirror = self.read(self.fat_offset + fat_size, fat_size)
        disputed = set()
        self.reconciled = self.fat != mirror
        if self.reconciled:
            _require(repair, "FAT copies disagree")
            disputed = self.reconcile_single_clusters(mirror)
        if fat16:
            self.root = bytearray(self.read(self.root_offset, entries * 32))
        else:
            self.root_clusters = self.chain(_u32(boot, 44), MAX_ROOT_BYTES // self.cluster_size)
            _require(self.root_clusters, "missing FAT32 root directory")
            self.root = bytearray().join(self.read(self.cluster_offset(c), self.cluster_size) for c in self.root_clusters)
        if repair:
            # Renaming a one-cluster selector can leave an allocation in only
            # one FAT. The directory decides whether the cluster is still live.
            used = self.referenced_clusters()
            for cluster in disputed - used:
                self.set_link(cluster, 0)
        self.scan_from = 2
        self.freed = set()
        self.allocated = set()
        self.contents = {}

    def reconcile_single_clusters(self, mirror):
        """Permit one-cluster allocations/releases torn between the two tables.

        Conflicting links could change which bytes belong to another file. No
        root directory entry can resolve that ambiguity, so fail before writing.
        """
        width = self.width
        disputed = set()
        for pos in range(0, len(mirror), width):
            old, other = self.fat[pos:pos + width], mirror[pos:pos + width]
            if old == other:
                continue
            index = pos // width
            a, b = int.from_bytes(old, "little"), int.from_bytes(other, "little")
            clean_flags = 3 << (14 if width == 2 else 26)
            if index == 1 and (a ^ b) & ~clean_flags == 0:
                self.set_link(1, (a & b) & self.mask)
                continue
            _require(2 <= index <= self.last_cluster and a & ~self.mask == b & ~self.mask
                     and all(v == 0 or v >= self.mask - 7 for v in (a & self.mask, b & self.mask)),
                     "FAT copies disagree on a cluster chain; cannot safely repair this card")
            self.set_link(index, self.mask)
            disputed.add(index)
        return disputed

    def referenced_clusters(self):
        """Account for every live chain before allocating or replacing a file."""
        used = set(self.root_clusters)
        directories = [self.root]
        while directories:
            directory = directories.pop()
            for pos in range(0, len(directory), 32):
                entry = directory[pos:pos + 32]
                if entry[0] == 0:
                    break
                if entry[0] == 0xe5 or entry[11] & 0x08 or entry[:11] in (b".          ", b"..         "):
                    continue
                first = _u16(entry, 26)
                if self.width == 4:
                    first |= _u16(entry, 20) << 16
                is_directory = entry[11] & 0x10
                count = (_u32(entry, 28) + self.cluster_size - 1) // self.cluster_size
                chain = self.chain(first, MAX_ROOT_BYTES // self.cluster_size if is_directory else count)
                _require((bool(chain) if is_directory else len(chain) == count) and used.isdisjoint(chain),
                         "cross-linked or incomplete file on the card partition")
                used.update(chain)
                if is_directory:
                    directories.append(b"".join(self.read(self.cluster_offset(c), self.cluster_size) for c in chain))
        return used

    def read(self, pos, length):
        _require(0 <= pos and pos + length <= self.size, "read exceeds FAT partition")
        return _read(self.stream, self.offset + pos, length)

    def write(self, pos, data):
        _require(0 <= pos and pos + len(data) <= self.size, "write exceeds FAT partition")
        self.stream.seek(self.offset + pos)
        if self.stream.write(data) != len(data):
            raise Fail("Short write to the card partition")

    def cluster_offset(self, cluster):
        _require(2 <= cluster <= self.last_cluster, "bad FAT cluster number")
        return self.data_offset + (cluster - 2) * self.cluster_size

    def link(self, cluster):
        return int.from_bytes(self.fat[cluster * self.width:(cluster + 1) * self.width], "little") & self.mask

    def set_link(self, cluster, value):
        pos = cluster * self.width
        old = int.from_bytes(self.fat[pos:pos + self.width], "little")
        self.fat[pos:pos + self.width] = ((old & ~self.mask) | value).to_bytes(self.width, "little")

    def chain(self, cluster, limit):
        chain, seen = [], set()
        if cluster == 0:
            return chain
        while True:
            _require(2 <= cluster <= self.last_cluster and cluster not in seen and len(chain) < limit,
                     "invalid or oversized FAT cluster chain")
            chain.append(cluster)
            seen.add(cluster)
            cluster = self.link(cluster)
            if cluster >= self.mask - 7:
                return chain

    def file_chain(self, entry):
        _require(not (entry.attributes & 0x18) and entry.size <= MAX_FILE_BYTES, "expected a small regular card file")
        count = (entry.size + self.cluster_size - 1) // self.cluster_size
        chain = self.chain(entry.cluster, count)
        _require(len(chain) == count, "file size and cluster chain disagree")
        return chain

    def read_file(self, entry):
        return b"".join(self.read(self.cluster_offset(c), self.cluster_size) for c in self.file_chain(entry))[:entry.size]

    def _entries_in(self, buf):
        slots = []
        for pos in range(0, len(buf), 32):
            entry = buf[pos:pos + 32]
            if entry[0] == 0:
                break
            if entry[0] == 0xe5:
                slots.clear()
            elif entry[11] == 0x0f:
                slots.append(entry)
                _require(len(slots) <= 20, "too many VFAT name slots")
            else:
                alias = bytes(entry[:11])
                base = alias[:8].rstrip(b" ").decode("cp437")
                ext = alias[8:].rstrip(b" ").decode("cp437")
                name = _long_name(slots, alias) or (base + ("." + ext if ext else ""))
                cluster = _u16(entry, 26)
                if self.width == 4:
                    cluster |= _u16(entry, 20) << 16
                yield _Entry(name, alias, pos - 32 * len(slots), pos + 32, entry[11], cluster, _u32(entry, 28))
                slots.clear()

    def directory(self):
        yield from self._entries_in(self.root)

    def find_path(self, parts):
        """Locate an existing regular file by path segments (e.g. ('EFI', 'couchmix', 'slots.cfg'))."""
        _require(bool(parts), "empty FAT path")
        buf = self.root
        for idx, segment in enumerate(parts):
            want = segment.casefold()
            matches = [e for e in self._entries_in(buf) if e.name.casefold() == want and not (e.attributes & 0x08)]
            _require(len(matches) == 1, f"missing or duplicate FAT path component {segment}")
            entry = matches[0]
            if idx == len(parts) - 1:
                _require(not (entry.attributes & 0x10), f"expected regular file at {'/'.join(parts)}")
                return entry
            _require(bool(entry.attributes & 0x10), f"expected directory at {segment}")
            chain = self.chain(entry.cluster, MAX_ROOT_BYTES // self.cluster_size)
            _require(bool(chain), f"empty directory cluster chain for {segment}")
            buf = b"".join(self.read(self.cluster_offset(c), self.cluster_size) for c in chain)
        raise AssertionError("unreachable")

    def check_marker(self):
        markers = [entry for entry in self.directory() if entry.name.casefold() == card.MARKER]
        lines = self.read_file(markers[0]).splitlines() if len(markers) == 1 else []
        _require(lines[:1] == [card.MARKER_LINE], f"missing or incorrect {card.MARKER}")
        return lines

    def allocate(self):
        while self.scan_from <= self.last_cluster:
            cluster = self.scan_from
            self.scan_from += 1
            if self.link(cluster) == 0:
                self.set_link(cluster, self.mask)
                self.allocated.add(cluster)
                return cluster
        raise Fail("There is not enough free space in the card partition")

    def reserve_slots(self, length):
        run = 0
        ended = False
        for pos in range(0, len(self.root), 32):
            ended |= self.root[pos] == 0
            run = run + 32 if ended or self.root[pos] == 0xe5 else 0
            if run == length:
                if ended and pos + 32 < len(self.root):
                    self.root[pos + 32] = 0
                return pos + 32 - length
        start = len(self.root) - run
        _require(self.width == 4, "FAT16 root directory is full")
        while len(self.root) - start < length:
            _require(len(self.root) + self.cluster_size <= MAX_ROOT_BYTES, "FAT32 root directory is full")
            new = self.allocate()
            self.set_link(self.root_clusters[-1], new)
            self.root_clusters.append(new)
            self.root.extend(bytes(self.cluster_size))
        return start

    def remove(self, entry):
        for c in self.file_chain(entry):
            self.set_link(c, 0)
            self.freed.add(c)
        for pos in range(entry.start, entry.stop, 32):
            self.root[pos] = 0xe5

    def add(self, name, data):
        aliases = {entry.alias for entry in self.directory()}
        stem, _, ext = name.upper().partition(".")
        direct = stem.ljust(8).encode() + ext.ljust(3).encode()
        if re.fullmatch(r"[A-Z0-9_]{1,8}(?:\.[A-Z0-9_]{1,3})?", name.upper()) and direct not in aliases:
            alias = direct
            long = b""
        else:
            for number in range(1, 1000000):
                suffix = f"~{number}"
                alias = (stem[:8 - len(suffix)] + suffix).ljust(8).encode() + ext[:3].ljust(3).encode()
                if alias not in aliases:
                    break
            else:
                raise Fail("Could not allocate a short filename in the card partition")
            long = _long_entries(name, alias)
        pos = self.reserve_slots(len(long) + 32)
        chain = []
        for cursor in range(0, len(data), self.cluster_size):
            c = self.allocate()
            if chain:
                self.set_link(chain[-1], c)
            chain.append(c)
            self.contents[c] = data[cursor:cursor + self.cluster_size].ljust(self.cluster_size, b"\0")
        first = chain[0] if chain else 0
        short = bytearray(32)
        short[:11], short[11] = alias, 0x20
        for date_field in (16, 18, 24):
            struct.pack_into("<H", short, date_field, 0x21)  # 1980-01-01
        struct.pack_into("<H", short, 20, first >> 16)
        struct.pack_into("<HI", short, 26, first & 0xffff, len(data))
        self.root[pos:pos + len(long) + 32] = long + short

    def save(self):
        for c in self.freed - self.allocated:
            self.write(self.cluster_offset(c), bytes(self.cluster_size))
        for c, contents in self.contents.items():
            self.write(self.cluster_offset(c), contents)
        self.write(self.fat_offset, self.fat)
        self.write(self.fat_offset + len(self.fat), self.fat)
        if self.width == 2:
            self.write(self.root_offset, self.root)
        else:
            for i, c in enumerate(self.root_clusters):
                start = i * self.cluster_size
                self.write(self.cluster_offset(c), self.root[start:start + self.cluster_size])
            for pos in self.info_offsets:
                info = bytearray(self.read(pos, self.bps))
                if info[:4] == b"RRaA" and info[484:488] == b"rrAa" and info[508:512] == b"\0\0\x55\xaa":
                    free = _u32(info, 488)
                    if self.reconciled:
                        struct.pack_into("<I", info, 488, 0xffffffff)
                    elif free != 0xffffffff:
                        free += len(self.freed) - len(self.allocated)
                        struct.pack_into("<I", info, 488, free if 0 <= free < self.last_cluster else 0xffffffff)
                    struct.pack_into("<I", info, 492, 0xffffffff)  # unknown next-free hint
                    self.write(pos, info)
        self.stream.flush()


def patch(stream, partition, files, *, slice_only=False):
    """Replace the provisioning set on a full image or its extracted FAT slice.

    Validate the marker, build metadata and allocate all files before writing.
    Reopen the volume and verify the written long names and contents. The
    caller owns the stream and handles durability/eject and temporary secrets.
    """
    _require(files.keys() <= set(CARD_FILES), "unexpected card filename")
    _require(all(isinstance(v, bytes) and len(v) <= MAX_FILE_BYTES for v in files.values()), "invalid card payload size")
    offset = 0 if slice_only else partition.offset
    volume = _Volume(stream, offset, partition)
    volume.check_marker()
    for entry in list(volume.directory()):
        if entry.name.casefold() in CARD_FILES:
            volume.remove(entry)
    for name, data in files.items():
        volume.add(name, data)
    volume.save()
    checked = _Volume(stream, offset, partition)
    checked.check_marker()
    actual = {entry.name: checked.read_file(entry) for entry in checked.directory() if entry.name.casefold() in CARD_FILES}
    _require(files == actual, "card file read-back failed")


def patch_subfile(stream, partition, path_parts, data, *, slice_only=False):
    """Overwrite an existing fixed-size control file inside a FAT subdirectory in place."""
    _require(isinstance(data, bytes) and 0 < len(data) <= MAX_FILE_BYTES, "invalid subfile payload size")
    offset = 0 if slice_only else partition.offset
    volume = _Volume(stream, offset, partition)
    volume.check_marker()
    entry = volume.find_path(path_parts)
    _require(entry.size == len(data), f"subfile {'/'.join(path_parts)} size mismatch ({entry.size} != {len(data)})")
    chain = volume.file_chain(entry)
    for idx, cluster in enumerate(chain):
        chunk = data[idx * volume.cluster_size:(idx + 1) * volume.cluster_size]
        volume.write(volume.cluster_offset(cluster), chunk.ljust(volume.cluster_size, b"\0"))
    stream.flush()
    checked = _Volume(stream, offset, partition)
    checked.check_marker()
    _require(checked.read_file(checked.find_path(path_parts)) == data,
             f"subfile read-back failed for {'/'.join(path_parts)}")


def grub_env_block(**values):
    """Encode a 1024-byte GRUB environment block for the ARM64 boot selector."""
    data = b"# GRUB Environment Block\n" + "".join(f"{k}={v}\n" for k, v in values.items()).encode("ascii")
    if len(data) > 1024:
        raise Fail("GRUB environment block exceeds 1024 bytes")
    return data.ljust(1024, b"#")


def reset_boot_selector(stream, partition):
    """Restore the default to A on a private copy of the shared FAT partition."""
    if partition.board == "pi5":
        values = {"autoboot.txt": b"[all]\ntryboot_a_b=1\nboot_partition=2\n[tryboot]\nboot_partition=3\n"}
        _replace_controls(stream, partition, values)
    elif partition.board in ARM64_GRUB_BOARDS:
        patch_subfile(stream, partition, ("EFI", "couchmix", "backup.env"),
                      grub_env_block(backup_record="CMXA"), slice_only=True)
        patch_subfile(stream, partition, ("EFI", "couchmix", "grubenv"),
                      grub_env_block(committed_slot="A", trial_slot=""), slice_only=True)
    else:
        values = {"default.env": b"CMXA", "backup.env": b"CMXA", "try.env": b"CMX-"}
        _replace_controls(stream, partition, values)


def mark_repaired(stream, partition, version):
    _replace_controls(stream, partition, {"couchmix-repaired": (version + "\n").encode("ascii")}, repair=True)


def _replace_controls(stream, partition, values, *, repair=False):
    volume = _Volume(stream, 0, partition, repair=repair)
    volume.check_marker()
    entries = list(volume.directory())
    for name, value in values.items():
        matches = [entry for entry in entries if entry.name.casefold() == name]
        _require(len(matches) <= 1, f"duplicate {name} selector")
        if matches:
            entry, = matches
            if volume.read_file(entry) == value:
                continue
            if entry.size == len(value):
                # All v1 selectors fit one cluster. Keep the FAT and directory
                # entry intact when repairing an ordinary slot flip.
                volume.write(volume.cluster_offset(entry.cluster), value)
                continue
            volume.remove(entry)
        volume.add(name, value)
    volume.save()
    checked = _Volume(stream, 0, partition)
    checked.check_marker()
    found = {entry.name.casefold(): checked.read_file(entry) for entry in checked.directory()
             if entry.name.casefold() in values}
    _require(found == values, "could not reset the boot selector")
