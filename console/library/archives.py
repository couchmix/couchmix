"""Extract a bounded game release into a private, newly created staging directory."""

import errno
import gzip
import os
import tarfile
from pathlib import PurePosixPath

from runner.saves import available_space

MAX_FILES = 32_768


def relative(name):
    path = PurePosixPath(name)
    if (
        path.is_absolute()
        or ".." in path.parts
        or "\\" in name
        or "\0" in name
        or len(name) > 4096
        or len(path.parts) > 64
        or any(len(p) > 255 for p in path.parts)
    ):
        raise ValueError("Invalid archive entry path.")
    return path


class Extraction:
    def __init__(self, root):
        self.root = root
        self.seen = set()
        self.paths = set()
        self.links = {}
        self.count = 0

    def require_space(self, size):
        if size > available_space(self.root):
            raise OSError(errno.ENOSPC, "Insufficient space to unpack this game.")

    def add(self, name, kind, size, executable, stream=None, target=None):
        self.count += 1
        if self.count > MAX_FILES or size < 0:
            raise ValueError("Too many or invalid archive entries.")
        rel = relative(name)
        if not rel.parts and kind == "dir":
            return
        if not rel.parts or rel in self.seen:
            raise ValueError("Duplicate or empty archive entry.")
        self.seen.add(rel)
        self.paths.update(rel.parents)
        self.paths.add(rel)
        if len(self.paths) - 1 > MAX_FILES:
            raise ValueError("Too many archive entries and implicit directories.")
        self.require_space(size)
        path = self.root / rel
        # Link entries are deferred, so no writer ever opens a path through one.
        path.parent.mkdir(parents=True, exist_ok=True)
        if kind == "dir":
            path.mkdir(exist_ok=True)
        elif kind in ("symlink", "hardlink"):
            if kind == "hardlink":
                # POSIX tar link targets are relative to the archive root.
                target = os.path.relpath(self.root / relative(target), path.parent)
            if (
                not target
                or len(target) > 4096
                or PurePosixPath(target).is_absolute()
                or "\\" in target
                or "\0" in target
            ):
                raise ValueError("Invalid archive symlink.")
            self.links[path] = target
        elif kind == "file":
            with path.open("xb") as out:
                left = size
                while left:
                    chunk = stream.read(min(left, 1 << 20))
                    if not chunk:
                        raise ValueError("Incomplete archive entry.")
                    self.require_space(left)
                    out.write(chunk)
                    left -= len(chunk)
                if stream.read(1):
                    raise ValueError("Archive entry size mismatch.")
                os.fchmod(out.fileno(), 0o755 if executable else 0o644)
                out.flush()
                os.fsync(out.fileno())
        else:
            raise ValueError("Unsupported archive entry type.")

    def finish(self):
        for path, target in self.links.items():
            self.require_space(0)
            path.symlink_to(target)
        # A versioned shared library often has a SONAME symlink. Resolve the whole
        # chain before materializing aliases so the published tree has only regular
        # files and directories, as required by the runner and SSH sync protocol.
        targets = {link: link.resolve(strict=True) for link in self.links}
        for link, target in targets.items():
            if not target.is_relative_to(self.root.resolve()) or not target.is_file():
                raise ValueError("Archive symlink must point to a file inside the game directory.")
            link.unlink()
            os.link(target, link)
        for folder, _, _ in os.walk(self.root, topdown=False):
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        self.require_space(0)


class TarEntry(tarfile.TarInfo):
    def _proc_member(self, tar):
        if self.type in (
            tarfile.GNUTYPE_LONGNAME,
            tarfile.GNUTYPE_LONGLINK,
            tarfile.XHDTYPE,
            tarfile.XGLTYPE,
            tarfile.SOLARIS_XHDTYPE,
        ):
            # tarfile reads supplemental headers in memory, before yielding an entry.
            total = getattr(tar, "metadata_bytes", 0) + self.size + 512
            if not 0 <= self.size <= 64 << 10 or total > 8 << 20:
                raise ValueError("Oversized tar entry metadata.")
            tar.metadata_bytes = total
        if self.type == tarfile.GNUTYPE_SPARSE:
            raise ValueError("Sparse files are unsupported.")
        return super()._proc_member(tar)

    def _proc_gnusparse_10(self, *args):
        # Reject the GNU 1.0 sparse map before tarfile consumes it from the data stream.
        raise ValueError("Sparse files are unsupported.")


def unpack(source, root, filename, *, allow_links=True, max_bytes=None):
    extraction = Extraction(root)
    if not filename.endswith(".tar.gz"):
        raise ValueError("Expected a .tar.gz release archive.")
    # gzip.GzipFile bounds individual inflate calls (unlike tarfile's r|gz stream).
    payload_bytes = 0
    with (
        gzip.open(source, "rb") as stream,
        tarfile.open(fileobj=stream, mode="r|", tarinfo=TarEntry) as archive,
    ):
        for item in archive:
            if item.sparse is not None:
                raise ValueError("Sparse files are unsupported.")
            regular = item.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
            if regular:
                payload_bytes += item.size
                if max_bytes is not None and payload_bytes > max_bytes:
                    raise ValueError("Oversized unpacked release.")
            # archive.offset is the padded end of this member. Bound headers and
            # padding separately so files can use space freed during extraction.
            if archive.offset - payload_bytes > MAX_FILES * 1536:
                raise ValueError("Oversized tar headers or padding.")
            if item.isdir():
                extraction.add(item.name, "dir", 0, False)
            elif item.issym() or item.islnk():
                if not allow_links:
                    raise ValueError("Web releases cannot contain links.")
                kind = "symlink" if item.issym() else "hardlink"
                extraction.add(item.name, kind, 0, False, target=item.linkname)
            elif regular:
                extraction.add(item.name, "file", item.size, item.mode & 0o111, archive.extractfile(item))
            else:
                raise ValueError("Unsupported tar entry type.")
    extraction.finish()
