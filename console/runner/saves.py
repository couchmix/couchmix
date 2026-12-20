"""Measure writable game directories and make settled player saves durable."""

from dataclasses import dataclass
import ctypes
import errno
import hashlib
import os
import stat
import threading
import time

DATA_FILES_CAP = 100_000
CACHE_FILES_CAP = 5_000
SAVE_SCAN_GUARD = 100_000
DISK_RESERVE = 256 << 20
LARGE_SAVE_SCAN_INTERVAL = 30
PRESSURE_SCAN_INTERVAL = 4

SYNC_HISTORY_LIMIT = 16
SYNC_EVENT_LIMIT = 128
SYNC_PATH_LIMIT = 256


class SyncProgress:
    """Bounded observations, readable while the save worker waits in fsync."""

    def __init__(self):
        self.sync_id = 0
        self.operation_id = 0
        self.current = {}
        self.history = ()
        self.history_dropped = 0
        self.event_dropped = 0
        self.observer_failed = 0
        self.emitted = 0
        self.observer = None
        self.published = {"current": {}, "recent": (), "history_dropped": 0,
                          "event_dropped": 0, "observer_failed": 0}

    def begin(self, observer):
        self.sync_id += 1
        self.operation_id = 0
        self.history = ()
        self.history_dropped = self.event_dropped = self.observer_failed = self.emitted = 0
        self.observer = observer
        self.record("batch", "start", ".", boundary=True)

    def record(self, phase, event, path, *, boundary=False, **fields):
        if event == "start" and phase != "batch":
            self.operation_id += 1
        record = {"sync_id": self.sync_id,
                  "operation_id": 0 if phase == "batch" else self.operation_id,
                  "phase": phase, "event": event, "monotonic_ns": time.monotonic_ns(),
                  "thread_id": threading.get_native_id(), "path": path[:SYNC_PATH_LIMIT],
                  "path_truncated": len(path) > SYNC_PATH_LIMIT,
                  "path_sha256": hashlib.sha256(os.fsencode(path)).hexdigest(), **fields}
        self.current = record
        if len(self.history) == SYNC_HISTORY_LIMIT:
            self.history_dropped += 1
        self.history = (*self.history[-(SYNC_HISTORY_LIMIT - 1):], record)
        self.publish()
        if self.observer is None:
            return
        if not boundary and self.emitted >= SYNC_EVENT_LIMIT - 1:
            self.event_dropped += 1
            self.publish()
            return
        self.emitted += 1
        try:
            self.observer({**record, "event_dropped": self.event_dropped,
                           "observer_failed": self.observer_failed})
        except Exception:  # diagnostic failure cannot change save durability
            self.observer_failed += 1
            self.publish()

    def publish(self):
        self.published = {"current": self.current, "recent": self.history,
                          "history_dropped": self.history_dropped, "event_dropped": self.event_dropped,
                          "observer_failed": self.observer_failed}

    def snapshot(self):
        published = self.published
        return {**published, "current": dict(published["current"]),
                "recent": [dict(record) for record in published["recent"]]}


def _normalize_root(path):
    root = os.fsdecode(path)
    if len(root) > 1:
        root = root.rstrip(os.sep) or os.sep
    return root


def _open_rel_dir(root_fd, rel_parts, flags):
    """Open rel_parts relative to root_fd one component at a time with flags,
    closing intermediate descriptors immediately."""
    fd = os.dup(root_fd)
    try:
        for part in rel_parts:
            nfd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = nfd
        return fd
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


@dataclass(frozen=True)
class DataUsage:
    bytes: int
    entries: int
    allocated: int
    unreadable: bool

    @property
    def has_data(self):
        return bool(self.entries or self.unreadable)


@dataclass(frozen=True)
class TreeDigest:
    """A fixed-size fingerprint when keeping individual file records is too costly."""
    digest: bytes


def _measure(path, max_entries, *, fingerprint, digest=False):
    """Measure without following symlinks or holding a descriptor per directory.
    Only saves need the sorted fingerprint of individual files."""
    total = entries = allocated = 0
    fp = []
    tree_hash = hashlib.blake2b() if digest else None
    euid = os.geteuid()
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    root = _normalize_root(path)

    def result(unreadable=False):
        ok = not unreadable and entries <= max_entries
        usage = DataUsage(total, entries, allocated, unreadable)
        if tree_hash is not None and ok:
            return usage, TreeDigest(tree_hash.digest())
        return usage, tuple(sorted(fp)) if fingerprint and ok else None

    try:
        root_fd = os.open(root, dir_flags)
    except OSError as e:
        return result(unreadable=e.errno != errno.ENOENT)
    stack = [()]
    try:
        while stack:
            parts = stack.pop()
            try:
                dfd = _open_rel_dir(root_fd, parts, dir_flags)
            except OSError as e:
                if parts and e.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                    continue  # removed or replaced during the scan
                raise
            try:
                st = os.fstat(dfd)
                if st.st_uid == euid and (st.st_mode & 0o500) != 0o500:
                    return result(unreadable=True)
                with os.scandir(dfd) as children:
                    for child in children:
                        try:
                            st = child.stat(follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        entries += 1
                        allocated += st.st_blocks * 512
                        if tree_hash is not None:
                            relative = os.fsencode(os.path.join(*parts, child.name))
                            tree_hash.update(relative + b"\0")
                            tree_hash.update(f"{st.st_dev}/{st.st_ino}/{st.st_size}/{st.st_ctime_ns}\0".encode())
                        if stat.S_ISDIR(st.st_mode):
                            if st.st_uid == euid and (st.st_mode & 0o500) != 0o500:
                                return result(unreadable=True)
                            stack.append((*parts, child.name))
                        else:
                            total += st.st_size
                            if fingerprint:
                                fp.append((os.path.join(root, *parts, child.name), st.st_size,
                                           st.st_mtime_ns, st.st_ctime_ns, st.st_dev, st.st_ino))
                        if entries > max_entries:
                            return result()
            finally:
                os.close(dfd)
    except OSError:
        return result(unreadable=True)
    finally:
        os.close(root_fd)
    return result()


def _scan(path, max_files=SAVE_SCAN_GUARD):
    usage, fp = _measure(path, max_files, fingerprint=True)
    files = len(fp) if fp is not None else usage.entries
    return usage.bytes, files, fp, usage.unreadable


def data_usage(path):
    """A bounded count for downloaded data. Includes empty directories and links."""
    return _measure(path, DATA_FILES_CAP, fingerprint=False)[0]


def data_over(path, usage, initial_usage):
    """Explain unreadable downloads, excess entries, or growth into the reserve."""
    if usage.unreadable:
        return "its downloaded data contains an unreadable directory or file"
    if usage.entries > DATA_FILES_CAP:
        return f"its downloaded data is over {DATA_FILES_CAP} files and directories"
    try:
        return growth_over_reserve(path, usage, initial_usage, "downloaded data")
    except OSError:
        return "the console could not check free space for its downloaded data"


def _free_bytes(path):
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


def available_space(path):
    """Bytes available to games, negative if the volume is below the reserve."""
    return _free_bytes(path) - DISK_RESERVE


def below_reserve(path):
    return available_space(path) < 0


def growth_over_reserve(path, usage, initial, label):
    if (usage.bytes > initial.bytes or usage.allocated > initial.allocated or usage.entries > initial.entries):
        if below_reserve(path):
            return f"its {label} grew with less than {size(DISK_RESERVE)} free"
    return None


def _read_tree(path, max_entries, *, fingerprint, digest=False):
    usage, fp = _measure(path, max_entries, fingerprint=fingerprint, digest=digest)
    if usage.unreadable:
        chmod_dirs_nofollow(path)
        usage, fp = _measure(path, max_entries, fingerprint=fingerprint, digest=digest)
    return usage, fp


def cache_usage(paths, max_entries=float("inf"), *, repair=True):
    """Count the private and shared cache roots against one entry budget."""
    measure = _read_tree if repair else _measure
    if isinstance(paths, (str, bytes, os.PathLike)):
        paths = (paths,)
    total = entries = allocated = 0
    unreadable = False
    for path in paths:
        usage, _ = measure(path, max_entries - entries, fingerprint=False)
        total += usage.bytes
        entries += usage.entries
        allocated += usage.allocated
        unreadable |= usage.unreadable
        # An entry count above the launch baseline already proves growth.
        if entries > max_entries:
            break
    return DataUsage(total, entries, allocated, unreadable)


def scan(path, max_files=SAVE_SCAN_GUARD):
    """(total bytes, files, fingerprint) of the tree under path. Symlinks
    count as files and aren't followed. Directories count toward max_files
    too: each takes the card's space and has no size here, and a game could
    make empty ones without end. Once files and directories together are
    past it the scan stops, with that count as files and no fingerprint."""
    total, files, fp, unreadable = _scan(path, max_files)
    if unreadable:
        return total, max_files + 1, None
    return total, files, fp


def _chmod_dir_fd(fd, mode, fallback=None, dir_fd=None):
    """chmod the directory referenced by fd without ever following symlinks."""
    try:
        os.fchmod(fd, mode)
        return
    except OSError:
        pass
    try:
        os.chmod(f"/proc/self/fd/{fd}", mode)
        return
    except OSError as e:
        if e.errno not in (errno.ENOENT, errno.ENOTDIR):
            return
    if fallback is not None and os.chmod in os.supports_follow_symlinks:
        try:
            if dir_fd is None:
                os.chmod(fallback, mode, follow_symlinks=False)
            else:
                os.chmod(fallback, mode, dir_fd=dir_fd, follow_symlinks=False)
        except OSError:
            pass


def chmod_dirs_nofollow(root):
    """Restore owner rwx (0o700) on root and any owned subdirectories under it
    without ever following symlinks, using O(1) open file descriptors."""
    root = _normalize_root(root)
    o_path = getattr(os, "O_PATH", 0)
    euid = os.geteuid()
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        root_fd = os.open(root, dir_flags)
    except OSError as e:
        if not o_path or e.errno not in (errno.EACCES, errno.EPERM):
            return
        try:
            pfd = os.open(root, o_path | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            return
        try:
            st = os.fstat(pfd)
            if not stat.S_ISDIR(st.st_mode):
                return
            if st.st_uid == euid and (stat.S_IMODE(st.st_mode) & 0o700) != 0o700:
                _chmod_dir_fd(pfd, stat.S_IMODE(st.st_mode) | 0o700, root)
        except OSError:
            return
        finally:
            try:
                os.close(pfd)
            except OSError:
                pass
        try:
            root_fd = os.open(root, dir_flags)
        except OSError:
            return
    else:
        try:
            st = os.fstat(root_fd)
            if not stat.S_ISDIR(st.st_mode):
                os.close(root_fd)
                return
            if st.st_uid == euid and (stat.S_IMODE(st.st_mode) & 0o700) != 0o700:
                _chmod_dir_fd(root_fd, stat.S_IMODE(st.st_mode) | 0o700, root)
        except OSError:
            try:
                os.close(root_fd)
            except OSError:
                pass
            return

    try:
        stack = [()]
        while stack:
            rel_parts = stack.pop()
            try:
                dfd = _open_rel_dir(root_fd, rel_parts, dir_flags)
            except OSError:
                continue
            try:
                try:
                    names = os.listdir(dfd)
                except OSError:
                    continue
                for name in names:
                    try:
                        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
                    except OSError:
                        continue
                    if not stat.S_ISDIR(st.st_mode):
                        continue
                    try:
                        cfd = os.open(name, dir_flags, dir_fd=dfd)
                    except OSError as e:
                        if not o_path or e.errno not in (errno.EACCES, errno.EPERM):
                            continue
                        try:
                            pfd = os.open(name, o_path | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                                          dir_fd=dfd)
                        except OSError:
                            continue
                        try:
                            cst = os.fstat(pfd)
                            if (stat.S_ISDIR(cst.st_mode) and cst.st_uid == euid
                                    and (stat.S_IMODE(cst.st_mode) & 0o700) != 0o700):
                                _chmod_dir_fd(pfd, stat.S_IMODE(cst.st_mode) | 0o700, name, dir_fd=dfd)
                        except OSError:
                            continue
                        finally:
                            try:
                                os.close(pfd)
                            except OSError:
                                pass
                    else:
                        try:
                            cst = os.fstat(cfd)
                            if (stat.S_ISDIR(cst.st_mode) and cst.st_uid == euid
                                    and (stat.S_IMODE(cst.st_mode) & 0o700) != 0o700):
                                _chmod_dir_fd(cfd, stat.S_IMODE(cst.st_mode) | 0o700, name, dir_fd=dfd)
                        except OSError:
                            continue
                        finally:
                            try:
                                os.close(cfd)
                            except OSError:
                                pass
                    stack.append((*rel_parts, name))
            finally:
                try:
                    os.close(dfd)
                except OSError:
                    pass
    finally:
        try:
            os.close(root_fd)
        except OSError:
            pass


def size(n):
    return f"{n / (1 << 20):.1f} MiB" if n >= 1 << 20 else f"{n / 1024:.1f} KiB"


def fsync_under(root_fd, rel, directory=False):
    """fsync rel, a path under the directory root_fd, opened a component
    at a time with no symlink followed: the game owns the tree and can
    swap a directory for a symlink between the scan and the open. Only a
    regular file or a directory is synced (a FIFO opens at once with
    O_NONBLOCK, and is let be). True if it was; False if it's gone or isn't
    one any more. The fsync's own failure (the card's: EIO, ENOSPC) raises."""
    parts = [p for p in rel.split(os.sep) if p and p != "."]
    if not parts and not directory:
        return False
    fd = os.dup(root_fd)
    try:
        try:
            for i, part in enumerate(parts):
                last = i == len(parts) - 1
                flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
                if not last or directory:
                    flags |= os.O_DIRECTORY
                nfd = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = nfd
            st = os.fstat(fd)
        except OSError:
            return False  # changed since the scan: the game's doing, nothing to sync
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
            return False
        return _fsync(fd)
    finally:
        os.close(fd)


def _fsync(fd):
    try:
        os.fsync(fd)
        return True
    except OSError as e:
        if e.errno in (errno.EINVAL, errno.EROFS):
            return False  # a filesystem with nothing to sync
        raise


def fsync_dir(path):
    """fsync a directory the console made (not the game's to swap). False
    if it can't be opened; the fsync's failure raises."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        return _fsync(fd)
    finally:
        os.close(fd)


def cache_over(paths, max_bytes, max_files=CACHE_FILES_CAP, *, label="shader cache"):
    """A sentence if a game cache holds more than max_bytes or max_files
    entries, else None. The supervisor evicts oversized caches after exit."""
    usage = cache_usage(paths, max_files, repair=False)
    if usage.unreadable:
        return f"its {label} contains an unreadable directory or file"
    if usage.entries > max_files:
        return f"its {label} is over {max_files} files and directories"
    used = max(usage.bytes, usage.allocated)
    if used > max_bytes:
        return f"its {label} takes {size(used)}, more than the {size(max_bytes)} it may have"
    return None


class SaveWatch:
    def __init__(self, path, *, sync_root=None):
        self.path = path
        parent = os.path.dirname(os.path.abspath(path))
        self.parents = [parent]
        if sync_root is not None:
            root = os.path.abspath(sync_root)
            if os.path.commonpath([parent, root]) != root:
                raise ValueError("Save directory is outside its storage root.")
            while parent != root:
                parent = os.path.dirname(parent)
                self.parents.append(parent)
        self.last_large_scan = None
        self.last_scan_free = 0
        self.initial, self.reported = self.measure()
        self.last = self.synced = self.reported
        self.parent_synced = False
        self.total = self.initial.bytes
        self.progress = SyncProgress()

    def measure(self):
        large = self.last_large_scan is not None
        if large:
            usage, fp = _read_tree(self.path, float("inf"), fingerprint=False, digest=True)
        if not large or usage.entries <= SAVE_SCAN_GUARD:
            # Small trees use individual file records again after shrinking.
            usage, fp = _read_tree(self.path, SAVE_SCAN_GUARD, fingerprint=True)
            if usage.entries > SAVE_SCAN_GUARD:
                usage, fp = _read_tree(self.path, float("inf"), fingerprint=False, digest=True)
        if usage.entries > SAVE_SCAN_GUARD:
            self.last_scan_free = _free_bytes(self.path)
            self.last_large_scan = time.monotonic()
        else:
            self.last_large_scan = None
        return usage, fp

    def poll(self, *, final=False):
        if self.last_large_scan is not None and not final:
            elapsed = time.monotonic() - self.last_large_scan
            if elapsed < PRESSURE_SCAN_INTERVAL:
                return False, None
            if elapsed < LARGE_SAVE_SCAN_INTERVAL:
                # Check a falling volume early, without walking an unchanged
                # large tree on every tick merely because free space is low.
                free = _free_bytes(self.path)
                if free >= DISK_RESERVE or free >= self.last_scan_free:
                    return False, None
        usage, fp = self.measure()
        self.total = usage.bytes
        if usage.unreadable:
            raise OSError(errno.EACCES, "could not read the game's saves", self.path)
        over = growth_over_reserve(self.path, usage, self.initial, "saves")
        saved = (final or fp == self.last) and fp != self.reported
        if saved:
            self.reported = fp
        self.last = fp
        return saved, over

    def sync_progress(self):
        """Return a bounded snapshot without waiting for the save worker."""
        return self.progress.snapshot()

    def sync(self, observer=None):
        """The last reported save made durable: each file new or changed
        since the last sync fsynced, then each directory a file was added
        to, changed or removed from, and the ones over it up to the save
        directory, deepest first (a new subdirectory's name is in its
        parent), and the first time the parent directories containing the
        game's ID, owner, source and profile. -> (files, directories) synced. A failed
        fsync doesn't stop the others, and is raised once they're done;
        what it covered is synced again next time. An optional nonblocking
        observer receives bounded phase events. Diagnostic failures do not
        change the save result; sync_progress reports them."""
        now = self.reported  # poll()'s, on another thread: one read of a tuple
        if now is None or now == self.synced:
            return 0, 0
        self.progress.begin(observer)
        if isinstance(now, TreeDigest) or isinstance(self.synced, TreeDigest):
            # syncfs covers both file contents and the directory hierarchy on the
            # save volume. Use it only when a per-file change list is unavailable.
            fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                if ctypes.CDLL(None, use_errno=True).syncfs(fd) != 0:
                    err = ctypes.get_errno()
                    raise OSError(err, os.strerror(err))
            except OSError as exc:
                self.progress.record("batch", "error", ".", boundary=True, errno=exc.errno)
                raise
            finally:
                os.close(fd)
            self.synced = now
            self.parent_synced = True
            self.progress.record("batch", "end", ".", boundary=True, filesystem=True)
            return 0, 1
        before = {entry[0]: entry[1:] for entry in self.synced or ()}
        after = {entry[0]: entry[1:] for entry in now}
        changed = sorted(p for p, v in after.items() if before.get(p) != v)
        removed = [p for p in before if p not in after]
        dirs = set()
        for p in changed + removed:
            d = os.path.relpath(os.path.dirname(p), self.path)
            while d not in dirs:
                dirs.add(d)
                if d == ".":
                    break
                d = os.path.dirname(d) or "."
        files = synced_dirs = 0
        failed = []

        def sync_one(phase, path, fn, *a, **kw):
            started = time.monotonic_ns()
            self.progress.record(phase, "start", path)
            try:
                result = fn(*a, **kw)
            except OSError as e:
                failed.append(e)
                self.progress.record(phase, "error", path, errno=e.errno,
                                     duration_ns=time.monotonic_ns() - started)
                return False
            self.progress.record(phase, "end", path, synchronized=bool(result),
                                 duration_ns=time.monotonic_ns() - started)
            return result
        try:
            root_fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError as e:
            self.progress.record("batch", "error", ".", boundary=True, errno=e.errno)
            raise
        try:
            for p in changed:
                relative = os.path.relpath(p, self.path)
                files += sync_one("file_sync", relative, fsync_under, root_fd, relative)
            depth = lambda d: 0 if d == "." else d.count(os.sep) + 1  # noqa: E731
            for d in sorted(dirs, key=lambda d: (-depth(d), d)):
                synced_dirs += sync_one("directory_sync", d, fsync_under, root_fd, d, directory=True)
        finally:
            os.close(root_fd)
        if not self.parent_synced:
            results = [sync_one("profile_sync", os.path.relpath(parent, self.path), fsync_dir, parent)
                       for parent in self.parents]
            self.parent_synced = all(results)
            synced_dirs += sum(results)
        if failed:
            self.progress.record("batch", "error", ".", boundary=True, errno=failed[0].errno)
            raise failed[0]  # self.synced stays: the next sync does these again
        self.synced = now
        self.progress.record("batch", "end", ".", boundary=True, files=files, directories=synced_dirs)
        return files, synced_dirs


class MultiSaveWatch:
    """One watch per host directory, including the primary save exactly once."""

    def __init__(self, player_saves, shared_save_dir, *, sync_root=None):
        self.watches = {}
        self.progress = SyncProgress()
        self.changed_profiles = []
        self.changed_shared = False
        seen = set()
        # None labels shared saves. "shared" itself is a valid legacy profile ID.
        for pid, path in [*player_saves.items(), (None, shared_save_dir)]:
            path = os.path.abspath(path)
            if path not in seen:
                seen.add(path)
                watch = SaveWatch(path, sync_root=sync_root)
                # One serial sync worker and one sequence of diagnostic batch IDs.
                watch.progress = self.progress
                self.watches[pid] = watch

    @property
    def total(self):
        return sum(w.total for w in self.watches.values())

    def poll(self, *, final=False):
        self.changed_profiles = []
        self.changed_shared = False
        over = failure = None
        for pid, watch in self.watches.items():
            try:
                saved, detail = watch.poll(final=final)
            except OSError as exc:
                failure = failure or exc
                continue
            over = over or detail
            if saved:
                if pid is None:
                    self.changed_shared = True
                else:
                    self.changed_profiles.append(pid)
        changed = self.changed_shared or bool(self.changed_profiles)
        # A bad directory must never suppress another one's save or disk limit.
        if failure and not (changed or over):
            raise failure
        return changed, over

    def sync_progress(self):
        return self.progress.snapshot()

    def sync(self, observer=None):
        files = directories = 0
        failure = None
        for watch in self.watches.values():
            try:
                count, dirs = watch.sync(observer=observer)
                files += count
                directories += dirs
            except OSError as exc:
                failure = failure or exc
        if failure:
            raise failure
        return files, directories
