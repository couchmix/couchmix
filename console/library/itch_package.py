"""Validate a Butler download, streaming its one inner archive into private staging."""

import errno
import hashlib
import json
import os
import re
import stat
import struct
import tarfile
import zipfile
import zlib
from copy import copy
from dataclasses import replace

from runner import manifest
from . import archives, itch
from .github import ReleaseError
from .itch_player import WRAPPER_LIMIT
from .registry import directory_record

MAX_EXPANDED = 8 << 30
MAX_DESCRIPTOR = 8192


def fingerprint(gid, release):
    identity = {k: release[k] for k in ("edition", "arch", "channel", "upload_id", "build_id", "sha256")}
    return hashlib.sha256(json.dumps([gid, identity], sort_keys=True).encode()).hexdigest()


def validate_release(gid, tag, asset, release):
    if (not isinstance(release, dict)
            or release.keys() != {"edition", "arch", "channel", "upload_id", "build_id",
                                   "sequence", "sha256", "hardware"}
            or not all(itch.numeric_id(release[k]) for k in ("upload_id", "build_id", "sequence"))
            or itch.channel(release["arch"], release["edition"]) != release["channel"]
            or not isinstance(release["sha256"], str) or not re.fullmatch("[a-f0-9]{64}", release["sha256"])
            or fingerprint(gid, release) != asset):
        raise ValueError("Invalid installed itch release.")
    itch.version(tag)
    if release["hardware"] is not None:
        try:
            if manifest.parse_hardware(release["hardware"]) != release["hardware"]:
                raise ValueError("Unsupported hardware fields.")
        except (manifest.Refused, TypeError) as exc:
            raise ValueError("Invalid hardware.") from exc


def _directory(stream):
    # A fake entry count alone cannot bound ZipFile's central-directory allocation.
    size = stream.seek(0, os.SEEK_END)
    if not 42 <= size <= WRAPPER_LIMIT:
        raise ValueError("Invalid wrapper size.")
    stream.seek(-42, os.SEEK_END)
    locator = stream.read(20)
    signature, disk, start, count, total, length, offset, comment = struct.unpack("<4s4H2IH", stream.read(22))
    if (locator.startswith(b"PK\x06\x07") or signature != b"PK\x05\x06"
            or disk or start or count != 2 or total != 2 or comment
            or length > 8192 or length + offset + 22 != size):
        raise ValueError("Expected a small two-file ZIP directory.")


def _member(info):
    if (stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG) or info.external_attr & 0x10
            or info.orig_filename != info.filename or not re.fullmatch("[a-z0-9._-]{1,160}", info.filename)
            or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            or info.flag_bits & ~0x80e or info.extract_version > 20
            or not 0 < info.file_size <= itch.MAX_ASSET):
        raise ValueError("Unsupported ZIP entry.")
    # ZipExtFile otherwise silently truncates inflated data at the declared size.
    checked = copy(info)
    checked.file_size += 1
    return checked


class Counted:
    def __init__(self, stream, size, check):
        self.stream, self.remaining, self.check = stream, size, check
        self.sha = hashlib.sha256()

    def read(self, n):
        self.check()
        chunk = self.stream.read(min(n, self.remaining + 1))
        self.remaining -= len(chunk)
        if self.remaining < 0 or not chunk and self.remaining:
            raise ValueError("Archive size mismatch.")
        self.sha.update(chunk)
        return chunk


def _extract(stream, root, build, slug, check):
    _directory(stream)
    with zipfile.ZipFile(stream) as wrapper:
        files = {item.filename: _member(item) for item in wrapper.infolist()}
        if len(files) != 2 or len(wrapper.infolist()) != 2 or itch.DESCRIPTOR not in files:
            raise ValueError("Expected exactly the descriptor and archive.")
        info = files[itch.DESCRIPTOR]
        if info.file_size - 1 > MAX_DESCRIPTOR:
            raise ValueError("Oversized descriptor.")
        with wrapper.open(info) as src:
            raw = src.read(MAX_DESCRIPTOR + 1)
        if len(raw) != info.file_size - 1:
            raise ValueError("Descriptor size mismatch.")
        data = itch.validate_descriptor(itch.load_json(raw.decode("utf8")))
        if (data["game_id"] != build.game_id or data["version"] != build.version
                or data["edition"] != build.edition or data["arch"] != build.target
                or slug is not None and data["slug"] != slug
                or data["archive"] not in files or files[data["archive"]].file_size != data["size"] + 1):
            raise ValueError("Unexpected package identity.")
        with wrapper.open(files[data["archive"]]) as src:
            counted = Counted(src, data["size"], check)
            archives.unpack(counted, root, data["archive"], allow_links=build.target != "web",
                            max_bytes=MAX_EXPANDED)
            while counted.read(1 << 18):
                pass
            if counted.sha.hexdigest() != data["sha256"]:
                raise ValueError("Wrong archive digest.")
        return data


def unpack(archive, root, build, slug, check):
    try:
        with archive.open("rb") as stream:
            data = _extract(stream, root, build, slug, check)
        gid = itch.game_id(build.game_id)
        record = directory_record(gid, root, expected_slug=data["slug"], tag=build.version, target=build.target)
        release = dict(record.itch_release, **build.identity(), sha256=data["sha256"])
        return replace(record, asset_id=fingerprint(gid, release), itch_release=release), data["slug"]
    except ReleaseError:
        raise
    except (OSError, EOFError, RuntimeError, ValueError, tarfile.TarError, zipfile.BadZipFile,
            zlib.error, KeyError, struct.error, OverflowError) as exc:
        if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise
        raise ReleaseError("bad_archive", "This itch.io package is damaged or doesn't match the game.") from None
