"""Install only the Electron bundle pinned in the running Couchmix slot."""
import errno
import fcntl
import hashlib
import io
import json
import logging
import os
import re
import stat
import subprocess
import tarfile
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from runner import architecture, saves, web_runtime_pins as pins
from updater import releases

from . import archives
from .game_data import remove_tree
from .github import ReleaseError

PROGRAMS = {"couchmix-web", "electron", "chrome_crashpad_handler", "resources/app/pads"}
SESSION_FILES = {"resources/app/session.cjs", "resources/app/storage.cjs"}
PREPARE_FILES = {"resources/app/prepare.cjs"}
HARDWARE_FILES = {"resources/app/hardware.cjs"}
REQUIRED = (PROGRAMS
            | {"libffmpeg.so", "resources/app/package.json", "resources/app/main.cjs",
               "resources/app/server.cjs", "resources/app/pads.cjs", "resources/app/preload.cjs"}
            | SESSION_FILES | PREPARE_FILES)
# Older consoles must still be able to install their pinned runtime for legacy games.
if pins.RELEASE != "web-runtime-v1":
    REQUIRED |= HARDWARE_FILES
MARKER = ".sha256"
UPLOAD = re.compile(r"web-push-[a-z0-9_]{8}")


def _pin():
    return pins.ASSETS[architecture.host_arch()]


def _destination(directory):
    return directory / f"{pins.RELEASE}-{_pin()['sha256'][:12]}"


def _partial(directory):
    return directory / (_pin()["sha256"] + ".part")


def _check_files(path):
    for folder in (path, path / "resources", path / "resources/app"):
        if not stat.S_ISDIR(folder.lstat().st_mode):
            raise ValueError("Invalid runtime directory.")
    for name in REQUIRED:
        file = path / name
        if not stat.S_ISREG(file.lstat().st_mode) or (name in PROGRAMS and not os.access(file, os.X_OK)):
            raise ValueError(f"Invalid web runtime file {name}.")


def supports_sessions(installed):
    """A verified installation, or the bundle we would download on first use."""
    if installed is None:
        return SESSION_FILES <= REQUIRED
    try:
        return all(stat.S_ISREG((Path(installed) / name).lstat().st_mode) for name in SESSION_FILES)
    except OSError:
        return False


def supports_prepare(installed):
    """Whether a verified web runtime (or the pinned download) supports --prepare."""
    if installed is None:
        return PREPARE_FILES <= REQUIRED
    try:
        return all(stat.S_ISREG((Path(installed) / name).lstat().st_mode) for name in PREPARE_FILES)
    except OSError:
        return False


def installed(directory):
    """A quick launch check. Only a verified, fsynced tree gets published."""
    path = _destination(directory)
    try:
        _check_files(path)
        marker = path / MARKER
        if not stat.S_ISREG(marker.lstat().st_mode) or marker.stat().st_size != 64:
            return None
        if marker.read_bytes() != _pin()["sha256"].encode():
            return None
    except (OSError, ValueError):
        return None
    return path


def _confirmed(system=Path("/")):
    # Only a positive match to the root updater's committed journal permits GC.
    # Unknown state (including a dev machine) leaves previous pins intact.
    try:
        if (system / "run/couchmix-update-trial").exists() or (system / "run/couchmix-dev-override").exists():
            return False
        lines = (system / "etc/couchmix-release").read_text().splitlines()
        current = dict(line.split("=", 1) for line in lines if "=" in line)
        state = json.loads((system / "data/system/updater/state.json").read_bytes())
        return (current.get("LAYOUT") == "ab" and current.get("SLOT") in ("A", "B")
                and isinstance(state, dict) and state.get("state") == "idle"
                and state.get("target_slot") == current["SLOT"]
                and state.get("target_version") == current["VERSION"]
                and state.get("target_revision") == current["REVISION"])
    except (OSError, ValueError, KeyError):
        return False


@contextmanager
def _lock(directory, *, wait, progress=None):
    # A Local Dev upload and a supervisor download can be separate processes.
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        flags = fcntl.LOCK_EX | (0 if wait and not progress else fcntl.LOCK_NB)
        while True:
            try:
                fcntl.flock(fd, flags)
                break
            except BlockingIOError:
                if not wait:
                    raise
                # A queued launch can be cancelled while another download runs.
                progress("web_runtime", 0, _pin()["size"])
                time.sleep(0.25)
        yield
    finally:
        os.close(fd)


def _collect_locked(directory):
    """Reclaim space before reserving it for the new pin, even on a first launch."""
    active = _destination(directory)
    partial = _partial(directory)
    retire = _confirmed()
    for path in directory.iterdir():
        if path.is_symlink() or path == active:
            continue
        if path.name.startswith(".stage-") and path.is_dir():
            remove_tree(path)
        elif (retire and re.fullmatch(r"web-runtime-v[0-9]+-[0-9a-f]{12}", path.name)
              and (path / MARKER).is_file()):
            remove_tree(path)
        elif path == partial:
            # A crash after publication can leave the verified archive behind.
            if path.is_file() and installed(directory):
                path.unlink()
        elif retire and re.fullmatch(r"[0-9a-f]{64}\.part", path.name) and path.is_file():
            path.unlink()


def collect(directory):
    """Recover abandoned stages and retire superseded pins outside a trial."""
    try:
        with _lock(directory, wait=False):
            _collect_locked(directory)
    except (BlockingIOError, FileNotFoundError):
        pass
    except OSError as error:
        logging.warning("Could not clean up old web runtimes: %s", error)


def collect_uploads(meta):
    """The guest locks meta while creating its stage, then the stage until finish."""
    try:
        with _lock(meta, wait=False):
            for path in meta.glob("web-push-*"):
                if not UPLOAD.fullmatch(path.name) or path.is_symlink() or not path.is_dir():
                    continue
                try:
                    with _lock(path, wait=False):
                        remove_tree(path)
                except (BlockingIOError, FileNotFoundError):
                    continue
    except BlockingIOError:
        pass  # The guest already runs this cleanup while holding the parent lock.
    except OSError as error:
        logging.warning("Could not clean up web runtime uploads: %s", error)


def _extract(source, stage, pin):
    remaining = pin["unpacked_size"]
    tree = archives.Extraction(stage)
    tree.require_space(remaining)
    with subprocess.Popen(["zstd", "-dq", "--stdout"], stdin=source, stdout=subprocess.PIPE) as decoder:
        try:
            with tarfile.open(mode="r|", fileobj=decoder.stdout, tarinfo=archives.TarEntry) as archive:
                for entry in archive:
                    if entry.type not in (tarfile.REGTYPE, tarfile.AREGTYPE) or entry.sparse is not None:
                        raise ValueError("Only regular files are allowed in a runtime bundle.")
                    remaining -= entry.size
                    if remaining < 0:
                        raise ValueError("Runtime exceeds the pinned unpacked size.")
                    tree.add(entry.name, "file", entry.size, entry.name in PROGRAMS, archive.extractfile(entry))
            while decoder.stdout.read(1 << 20):
                pass  # Consume tar padding and check the zstd checksum at EOF.
            if decoder.wait() or remaining:
                raise ValueError("Incomplete runtime bundle.")
        finally:
            decoder.stdout.close()
            if decoder.poll() is None:
                decoder.kill()
    _check_files(stage)
    digest = pin["sha256"].encode()
    tree.add(MARKER, "file", len(digest), False, io.BytesIO(digest))
    tree.finish()


def _install(directory, client, progress, archive, interrupted):
    pin = _pin()

    def report(fraction):
        if progress:
            progress("web_runtime", round(fraction * pin["size"]), pin["size"])

    report(0)
    if archive is None:
        url = f"https://github.com/{pins.REPO}/releases/download/{pins.RELEASE}/{pin['asset']}"
        # A digest-specific partial survives a lost connection or cancelled launch.
        try:
            source = releases.download(client, url, directory, pin, interrupted, report,
                                       keep_free=saves.DISK_RESERVE + pin["unpacked_size"], retry_delay=0.5)
        except InterruptedError as error:
            raise ReleaseError("cancelled", "Launch cancelled.") from error
    else:
        source = Path(archive)
    destination = _destination(directory)
    with tempfile.TemporaryDirectory(dir=directory, prefix=".stage-") as temp:
        stage = Path(temp)
        with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != pin["size"]:
                raise ValueError("Invalid web runtime file or size.")
            if archive is not None and hashlib.file_digest(stream, "sha256").hexdigest() != pin["sha256"]:
                raise ValueError("Web runtime checksum mismatch.")
            # A complete partial produces no transfer callbacks. Check for
            # cancellation before starting the more expensive extraction.
            report(1)
            stream.seek(0)
            _extract(stream, stage, pin)
            if os.fstat(stream.fileno()).st_ctime_ns != info.st_ctime_ns:
                raise ValueError("The runtime bundle changed during installation.")
        if destination.is_symlink() or destination.is_file():
            destination.unlink()
        elif destination.exists():
            remove_tree(destination)  # A damaged copy of this exact pin.
        os.replace(stage, destination)
        for path in (directory, directory.parent, directory.parent.parent):
            saves.fsync_dir(path)
    # A Local Dev push can complete a previously interrupted console download.
    _partial(directory).unlink(missing_ok=True)
    return destination


def ensure(directory, client, progress=None, *, archive=None, interrupted=None):
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with _lock(directory, wait=True, progress=progress):
            _collect_locked(directory)
            return installed(directory) or _install(directory, client, progress, archive, interrupted)
    except ReleaseError as error:
        if error.kind == "cancelled":
            raise
        if error.kind == "offline":
            raise ReleaseError("web_runtime_offline", "Connect to the internet to download the web runtime.") from error
        raise ReleaseError("web_runtime_failed", f"Could not download the web runtime. {error}") from error
    except (OSError, ValueError, EOFError, tarfile.TarError) as error:
        if isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT):
            raise ReleaseError("no_space", "Insufficient space for the web runtime.") from error
        raise ReleaseError("web_runtime_failed", f"Could not install the web runtime. {error}") from error
