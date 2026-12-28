"""One SSH session for supervisor messages and transactional file-level delta sync."""
from contextlib import closing, contextmanager, ExitStack
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import sqlite3
import stat
import sys
import tempfile
import threading
import time

CM = Path.home() / "couchmix"
RESERVE_BYTES = 256 << 20
lock = threading.Lock()


def emit(msg):
    line = json.dumps(msg) + "\n"
    with lock:
        sys.stdout.write(line)
        sys.stdout.flush()


def sock_path():
    rt = os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid()
    return os.environ.get("COUCHMIX_SOCKET") or os.path.join(rt, "couchmix.sock")


def system_sock_path():
    return os.path.join(os.path.dirname(sock_path()), "couchmix-system.sock")


class Awake:
    """Keeps a game this session launched from being dimmed, paused and slept
    for want of input: a playtest can run with nobody at a controller.
    couchmix-system ends this when the connection does, so with the session."""

    def __init__(self):
        self.game = None
        self.playing = threading.Event()

    def launching(self, game):
        if self.game is None:
            threading.Thread(target=self.hold, daemon=True).start()
        self.game = str(game).lower()

    def seen(self, msg):
        """A message from the supervisor. A restricted session isn't told of idle."""
        if msg.get("event") in ("state", "terminated"):
            if msg.get("state") == "running" and str(msg.get("game")).lower() == self.game:
                self.playing.set()
            else:
                self.playing.clear()

    def hold(self):
        while True:
            self.playing.wait()
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.settimeout(1)
                    s.connect(system_sock_path())
                    s.sendall(b'{"cmd":"inhibit_idle","reason":"playtest"}\n')
                    while self.playing.is_set():
                        try:
                            if not s.recv(1 << 16):  # its events, which it drops us for not reading
                                break
                        except TimeoutError:
                            pass
            except OSError:
                pass
            time.sleep(1)  # it's restarting, or the game ended


class Sup:
    def __init__(self):
        self.s = None
        self.awake = Awake()

    def send(self, msg):
        if msg.get("cmd") == "launch":
            self.awake.launching(msg.get("id"))
        if self.s is None:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(sock_path())
            self.s = s
            threading.Thread(target=self.read, args=(s,), daemon=True).start()
        s = self.s
        try:
            s.sendall((json.dumps(msg) + "\n").encode())
        except OSError:
            if self.s is s:
                self.s = None
            try:
                s.close()
            except OSError:
                pass
            raise

    def read(self, s):
        try:
            with s.makefile("rb") as f:
                for line in f:
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    self.awake.seen(msg)
                    emit({"sup": msg})
        except OSError:
            pass
        finally:
            self.awake.playing.clear()
            if self.s is s:
                self.s = None
            try:
                s.close()
            except OSError:
                pass
            emit({"sup": {"event": "disconnected"}})


def family(pid, proc="/proc"):
    """pid and every process under it: the jail's and the game's."""
    kids = {}
    for name in os.listdir(proc):
        if not name.isdigit():
            continue
        try:
            with open("%s/%s/stat" % (proc, name)) as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        kids.setdefault(ppid, []).append(int(name))
    out, todo = [], [pid]
    while todo:
        p = todo.pop()
        if p in out:  # a pid reused while /proc was read
            continue
        out.append(p)
        todo.extend(kids.get(p, ()))
    return out


def game_memory(pid, proc="/proc", cgroot="/sys/fs/cgroup"):
    """The game's memory. In a scope of its own (the Pi), the scope's
    memory.current, which is what MemoryMax holds it to; without one (a
    supervisor run with --no-scope), the resident set of pid (the jail) and
    the processes under it (the game)."""
    if not pid:
        return None
    rel = ""
    try:
        with open("%s/%d/cgroup" % (proc, pid)) as f:
            rel = next((l[3:].strip() for l in f if l.startswith("0::")), "")
    except OSError:
        return None
    if "/couchmix-game-" in rel:
        def num(name):
            try:
                with open(os.path.join(cgroot + rel, name)) as f:
                    v = f.read().split()[0]
                return None if v == "max" else int(v)
            except (OSError, ValueError, IndexError):
                return None
        cur = num("memory.current")
        if cur is not None:
            return {"source": "scope", "current": cur, "peak": num("memory.peak"), "max": num("memory.max")}
    total, seen = {"VmRSS": 0, "VmHWM": 0}, False
    for p in family(pid, proc):
        try:
            with open("%s/%d/status" % (proc, p)) as f:
                st = dict(l.split(":", 1) for l in f if ":" in l)
            for k in total:
                total[k] += int(st[k].split()[0]) * 1024 if k in st else 0
            seen = True
        except (OSError, ValueError):
            continue
    return {"source": "rss", "current": total["VmRSS"], "peak": total["VmHWM"]} if seen else None


def console_arch(path=None, timeout=2.0):
    """Read the console's target architecture during the SSH handshake."""
    if path is None:
        path = system_sock_path()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(path)
            client.sendall(b'{"cmd":"info"}\n')
            with client.makefile("rb") as stream:
                for line in stream:
                    reply = json.loads(line)
                    if reply.get("reply_to") == "info":
                        arch = (reply.get("device") or {}).get("arch")
                        if arch in ("arm64", "amd64"):
                            return arch
                        break
    except (OSError, ValueError, AttributeError):
        pass
    # Older console services predate device.json. This code runs on the console.
    machine = os.uname().machine.lower()
    if machine in ("x86_64", "amd64"):
        return "amd64"
    if machine in ("aarch64", "arm64"):
        return "arm64"
    raise ValueError(f"Unsupported console architecture {machine}")


def screen_now(path=None, timeout=1.0):
    """The first output's mode and scale, as couchmix-system says them on
    connect: {"mode": "3840x2160", "scale": 2.0}, or None without it."""
    if path is None:
        path = system_sock_path()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(path)
            for line in s.makefile("rb"):
                msg = json.loads(line)
                if msg.get("event") != "system":
                    continue
                o = ((msg.get("display") or {}).get("outputs") or [None])[0]
                if not o or not o.get("mode"):
                    return None
                return {"mode": "%dx%d" % (o["mode"]["width"], o["mode"]["height"]),
                        "scale": float(o.get("scale") or 1.0)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def scope_cpu(pid, proc="/proc", cgroot="/sys/fs/cgroup"):
    try:
        rel = next(line[3:].strip() for line in Path(proc, str(pid), "cgroup").read_text().splitlines()
                   if line.startswith("0::"))
        if "/couchmix-game-" in rel:
            values = dict(line.split() for line in Path(cgroot + rel, "cpu.stat").read_text().splitlines())
            return int(values["usage_usec"]) / 1e6
    except (OSError, StopIteration, ValueError, KeyError):
        pass
    return None


def game_gpu_memory(pid, proc="/proc"):
    """Sum resident bytes by DRM client and region, counting duplicated fds once."""
    clients = {}
    for child in family(pid, proc):
        for fd in Path(proc, str(child), "fdinfo").glob("*"):
            try:
                fields = dict(line.split(":", 1) for line in fd.read_text().splitlines() if ":" in line)
                identity = (fields.get("drm-driver", "").strip(), fields["drm-client-id"].strip())
                if identity in clients:
                    continue
                total = 0
                for key, value in fields.items():
                    if key.startswith("drm-resident-") or key == "panthor-resident-memory":
                        count, *unit = value.split()
                        total += int(count) * {"B": 1, "KiB": 1024, "MiB": 1 << 20, "GiB": 1 << 30}[unit[0] if unit else "B"]
                clients[identity] = total
            except (OSError, KeyError, ValueError):
                continue
    return sum(clients.values()) if clients else None


def op_stats(m):
    pid = m.get("pid")
    return {"ok": True, "memory": game_memory(pid), "screen": screen_now(),
            "cpu_seconds": scope_cpu(pid) if pid else None,
            "gpu_bytes": game_gpu_memory(pid) if pid else None}


def exchange(a, b):
    """Linux renameat2 atomically exchanges two non-empty directory trees."""
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    if rename(-100, os.fsencode(a), -100, os.fsencode(b), 2) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def reuse_file(root, relative, target, digest, mode):
    """Walk the installed tree by fd; a linked home is fine, a link within the payload isn't."""
    with ExitStack() as stack:
        try:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            directory = os.open(root, flags)
            stack.callback(os.close, directory)
            for part in relative.parts[:-1]:
                directory = os.open(part, flags, dir_fd=directory)
                stack.callback(os.close, directory)
            fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except OSError:
            # A missing or non-regular previous entry is simply uploaded anew.
            return False
        stack.callback(os.close, fd)
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or stat.S_IMODE(before.st_mode) != mode:
            return False
        with os.fdopen(fd, "rb", closefd=False) as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                return False
        os.link(relative.name, target, src_dir_fd=directory, follow_symlinks=False)
        if not os.path.samestat(before, target.lstat()):
            # A local file replacement raced the link.
            target.unlink()
            return False
        return True


def lock_directory(directory, *, wait=False):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        os.close(fd)
        raise


def discard_unused(directory):
    """Skip directories held by a running game or another runtime upload."""
    try:
        fd = lock_directory(directory)
    except BlockingIOError:
        return
    try:
        shutil.rmtree(directory)
    finally:
        os.close(fd)


@contextmanager
def runtime_meta():
    # Serialize sweep and creation with supervisor reconciliation until the
    # stage has its own lock. Never hold this lock while streaming the bundle.
    meta = CM / "meta"
    fd = lock_directory(meta, wait=True)
    try:
        yield meta
    finally:
        os.close(fd)


class Sync:
    def __init__(self):
        self.stage = None
        self.lock = None
        self.update_lock = None
        self.runtime_fd = None
        self.keep_stage = False
        self.accepted = False
        self.missing = {}

    def lock_updates(self):
        self.update_lock = (CM / "meta/update-install.lock").open("a+b")
        try:
            fcntl.flock(self.update_lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            self.close()
            raise ValueError("The console is installing a system update.") from None

    def begin(self, slug, files, *, supervisor_locked=False):
        if self.stage or self.lock or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}", slug):
            raise ValueError("Invalid game slug or unfinished sync.")
        root = CM / "dev"
        root.mkdir(parents=True, exist_ok=True)
        if not supervisor_locked:
            locks = CM / "meta/dev-locks"
            locks.mkdir(parents=True, exist_ok=True)
            self.lock_updates()
            self.lock = (locks / (slug + ".lock")).open("a+b")
            try:
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.close()
                raise ValueError("Another deployment is updating this game.") from None
        self.dest = root / slug
        # Only the current lock holder can create or retire a stage for this slug.
        prefix = f".{slug}.stage-"
        for stale in root.glob(prefix + "*"):
            if "." not in stale.name[len(prefix):]:
                discard_unused(stale)
        self.stage = Path(tempfile.mkdtemp(prefix=prefix, dir=root))
        if self.dest.is_symlink():
            raise ValueError("Installed directory is a symlink.")
        for name, spec in files.items():
            relative = PurePosixPath(name)
            if (not relative.parts or name != relative.as_posix() or relative.is_absolute()
                    or ".." in relative.parts or "\\" in name):
                raise ValueError("Invalid relative filename.")
            digest, mode = spec
            if mode not in (0o644, 0o755) or not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise ValueError("Invalid file digest or mode.")
            target = self.stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if reuse_file(self.dest, relative, target, digest, mode):
                continue
            self.missing[name] = (digest, mode)
        return {"missing": list(self.missing)}

    def put_runtime(self, msg, stream):
        """Stage one framed upload. Only the supervisor can accept the OS pin."""
        digest = msg["sha256"]
        if (self.stage or self.lock or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or type(msg["size"]) is not int or not 0 < msg["size"] <= 512 << 20):
            raise ValueError("Invalid runtime transfer.")
        self.lock_updates()
        with runtime_meta() as meta:
            for stale in meta.glob("web-push-*"):
                if (re.fullmatch(r"web-push-[a-z0-9_]{8}", stale.name)
                        and not stale.is_symlink() and stale.is_dir()):
                    discard_unused(stale)
            stage = Path(tempfile.mkdtemp(prefix="web-push-", dir=meta))
            self.runtime_fd = lock_directory(stage)
            self.stage = stage
        self.missing["bundle"] = (digest, 0o600)
        self.put({**msg, "path": "bundle"}, stream)
        return {"stage": self.stage.name}

    def put(self, msg, stream):
        name, size = msg["path"], msg["size"]
        if self.stage is None or name not in self.missing or type(size) is not int or size < 0:
            raise ValueError("Unexpected upload.")
        digest, mode = self.missing[name]
        if size + RESERVE_BYTES > shutil.disk_usage(self.stage).free:
            raise ValueError("Insufficient space for this game.")
        target = self.stage / name
        hasher = hashlib.sha256()
        with target.open("xb") as f:
            remaining = size
            since_check = 0
            while remaining:
                chunk = stream.read(min(remaining, 1 << 20))
                if not chunk:
                    raise EOFError("Incomplete upload.")
                remaining -= len(chunk)
                f.write(chunk)
                hasher.update(chunk)
                since_check += len(chunk)
                if since_check >= 4 << 20:
                    if remaining + RESERVE_BYTES > shutil.disk_usage(self.stage).free:
                        raise ValueError("Insufficient space during sync.")
                    since_check = 0
            footer = json.loads(stream.readline(1024))
            if not footer["keep"] or hasher.hexdigest() != digest or digest != footer["sha256"]:
                raise ValueError("Project changed during sync. Retry the deployment.")
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
        del self.missing[name]

    def publish(self, title, pinned):
        if self.accepted:
            return
        if not self.lock or not self.stage or self.missing or self.keep_stage:
            raise ValueError("Incomplete deployment.")
        # Commit the directory entries for both newly uploaded and hardlinked files.
        for _, _, _, fd in os.fwalk(self.stage, topdown=False):
            os.fsync(fd)
        identity = self.stage.stat()
        generation = f"dev:{identity.st_dev}:{identity.st_ino}"
        request = {"cmd": "dev_register", "slug": self.dest.name, "title": title,
                   "pinned": pinned, "generation": generation}
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(30)
            client.connect(sock_path())
            self.replacing = self.dest.exists()
            if self.replacing:
                exchange(self.stage, self.dest)
            else:
                self.stage.rename(self.dest)
            self.keep_stage = True  # preserve the previous tree until the outcome is known
            try:
                fsync_directory(self.dest.parent)
            except OSError:
                self.rollback()
                raise
            try:
                client.sendall((json.dumps(request) + "\n").encode())
                with client.makefile("rb") as replies:
                    for line in replies:
                        reply = json.loads(line)
                        if isinstance(reply, dict) and reply.get("reply_to") == "dev_register":
                            break
                    else:
                        raise OSError("The supervisor disconnected during game registration.")
            except (OSError, ValueError) as error:
                if self.reconcile(generation):
                    self.accepted = True
                    return
                raise OSError(f"Registration interrupted; previous installation restored: {error}") from error
            if not reply.get("ok"):
                self.rollback()
                raise ValueError(reply.get("detail") or reply.get("error")
                                 or reply.get("reason") or "Failed to register the game.")
            self.keep_stage = False
            self.accepted = True

    def reconcile(self, generation):
        """Resolve a lost ACK against the durable record while excluding a late registration."""
        database = (CM / "meta" / "library.sqlite3").resolve().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(database, uri=True, timeout=30)) as db, db:
            # Store.register holds this same writer lock while validating directory identity
            # and recording the generation. A delayed request sees the restored inode.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT asset_id FROM games WHERE id=?", ("dev:" + self.dest.name,)).fetchone()
            if row and row[0] == generation:
                self.keep_stage = False
                return True
            self.rollback()
            return False

    def rollback(self):
        if self.replacing:
            exchange(self.stage, self.dest)
        else:
            self.dest.rename(self.stage)
        fsync_directory(self.dest.parent)
        self.keep_stage = False

    def close(self):
        try:
            if self.runtime_fd is not None:
                with runtime_meta():
                    if self.stage.exists():
                        shutil.rmtree(self.stage)
            elif self.stage and not self.keep_stage and self.stage.exists():
                discard_unused(self.stage)
        finally:
            if self.runtime_fd is not None:
                os.close(self.runtime_fd)
                self.runtime_fd = None
            if self.lock:
                self.lock.close()
            if self.update_lock:
                self.update_lock.close()
                self.update_lock = None
            self.stage = self.lock = None
            self.keep_stage = False
            self.accepted = False
            self.missing.clear()


def main():
    sup, sync = Sup(), Sync()
    stream = sys.stdin.buffer
    try:
        for line in stream:
            msg = json.loads(line)
            op = msg["op"]
            try:
                result = {}
                if op == "hello":
                    result["arch"] = console_arch()
                elif op == "sup":
                    sup.send(msg["msg"])
                elif op == "stats":
                    result = op_stats(msg)
                elif op == "begin":
                    result = sync.begin(msg["slug"], msg["files"])
                elif op == "put_runtime":
                    result = sync.put_runtime(msg, stream)
                elif op == "put":
                    sync.put(msg, stream)
                elif op == "publish":
                    sync.publish(msg["title"], msg["pinned"])
                elif op == "finish":
                    sync.close()
                else:
                    raise ValueError("Unknown operation.")
                emit({"r": msg["id"], "ok": True, **result})
            except (EOFError, OSError, ValueError, KeyError, sqlite3.Error) as error:
                emit({"r": msg["id"], "ok": False, "error": str(error)})
                if op in ("put", "put_runtime"):
                    break  # input may be mid-frame
    finally:
        sync.close()


if __name__ == "__main__":
    main()
