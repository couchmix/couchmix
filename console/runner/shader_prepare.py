"""Stamp, driver fingerprint, and progress parsing for install-time shader builds.

The prepared stamp lives at caches/_shared/<source>/<game>/prepared.json, outside
the game-writable subdirectories (mesa/, shaders/, web/) that bwrap bind-mounts,
so a sandboxed game cannot forge or corrupt its own prepared state.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

STAMP_VERSION = 1
STAMP_NAME = "prepared.json"
STAMP_MAX = 16 * 1024
MAX_PROGRESS_TOTAL = 10_000_000
VALID_STATUSES = frozenset(("ready", "deferred", "failed", "skipped"))
PROGRESS_RE = re.compile(r"^\s*COUCHMIX_PROGRESS\s+([0-9]+)/([0-9]+)\s*$")
_DRIVER_DIRS = (
    "usr/lib/aarch64-linux-gnu",
    "usr/lib/x86_64-linux-gnu",
    "usr/lib",
)
_DRIVER_GLOBS = (
    "libgallium-*.so",
    "libEGL_mesa.so*",
    "libvulkan_*.so",
    "dri/*_dri.so",
)


def mesa_fingerprint(root=Path("/")):
    """Stable short digest of the installed OS/Mesa graphics stack."""
    base = Path(root)
    digest = hashlib.sha256()
    release = base / "etc/couchmix-release"
    try:
        st = release.stat()
        if stat.S_ISREG(st.st_mode) and st.st_size <= 16384:
            digest.update(b"release:")
            digest.update(release.read_bytes())
            digest.update(b"\n")
    except OSError:
        pass
    seen = {}
    for rel in _DRIVER_DIRS:
        folder = base / rel
        if not folder.is_dir():
            continue
        for pattern in _DRIVER_GLOBS:
            for candidate in folder.glob(pattern):
                try:
                    real = candidate.resolve(strict=True)
                    st = real.stat()
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                key = str(real)
                seen[key] = (st.st_size, st.st_mtime_ns)
    for key in sorted(seen):
        size, mtime = seen[key]
        digest.update(f"{key}:{size}:{mtime}\n".encode("utf-8", "surrogateescape"))
    return digest.hexdigest()[:16]


def stamp_path(shared_cache_dir):
    return Path(shared_cache_dir) / STAMP_NAME


def read_stamp(shared_cache_dir):
    """Read caches/_shared/<game>/prepared.json without following symlinks."""
    path = stamp_path(shared_cache_dir)
    try:
        st = path.lstat()
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_size > STAMP_MAX:
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            stream = os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise
        with stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return None
            data = json.loads(stream.read(STAMP_MAX + 1).decode("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != STAMP_VERSION:
        return None
    if data.get("status") not in VALID_STATUSES:
        return None
    return data


def write_stamp(shared_cache_dir, *, asset_id, mesa_id, web_runtime_id, status,
                duration_s=None, reason=None):
    """Atomically publish prepared.json under caches/_shared/<game>/."""
    if status not in VALID_STATUSES:
        raise ValueError(f"Invalid prepare stamp status: {status!r}")
    root = Path(shared_cache_dir)
    if not os.path.lexists(root):
        root.mkdir(parents=True, exist_ok=True)
    if not stat.S_ISDIR(root.lstat().st_mode):
        raise ValueError("Shared cache path must be a directory.")
    dest = stamp_path(root)
    if os.path.lexists(dest) and stat.S_ISLNK(dest.lstat().st_mode):
        raise ValueError("Prepare stamp path must not be a symlink.")
    payload = {
        "version": STAMP_VERSION,
        "asset_id": asset_id,
        "mesa_id": mesa_id,
        "web_runtime_id": web_runtime_id,
        "status": status,
        "updated_at": round(time.time(), 3),
        "duration_s": None if duration_s is None else round(float(duration_s), 3),
        "reason": reason,
    }
    fd, tmp = tempfile.mkstemp(dir=root, prefix=".prepared-", suffix=".tmp")
    try:
        try:
            stream = os.fdopen(fd, "w", encoding="utf-8")
        except BaseException:
            os.close(fd)
            raise
        with stream:
            json.dump(payload, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return payload


def stamp_matches(stamp, *, asset_id, mesa_id, web_runtime_id):
    return (isinstance(stamp, dict)
            and stamp.get("version") == STAMP_VERSION
            and stamp.get("asset_id") == asset_id
            and stamp.get("mesa_id") == mesa_id
            and stamp.get("web_runtime_id") == web_runtime_id)


def should_prepare(stamp, *, asset_id, mesa_id, web_runtime_id, trigger):
    """Decide whether to run prepare_shaders for install, launch, or dev."""
    if trigger == "dev":
        return True
    matched = stamp_matches(stamp, asset_id=asset_id, mesa_id=mesa_id, web_runtime_id=web_runtime_id)
    if trigger == "install":
        return not (matched and stamp.get("status") == "ready")
    if trigger == "launch":
        return not (matched and stamp.get("status") in ("ready", "failed", "skipped"))
    raise ValueError(f"Unknown prepare trigger: {trigger!r}")


def parse_progress(line):
    """Parse 'COUCHMIX_PROGRESS done/total' into (done, total), or None."""
    if not isinstance(line, str):
        return None
    m = PROGRESS_RE.match(line)
    if not m:
        return None
    done, total = int(m.group(1)), int(m.group(2))
    if total < 1 or total > MAX_PROGRESS_TOTAL:
        return None
    return min(done, total), total
