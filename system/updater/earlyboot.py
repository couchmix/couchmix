"""Trial safety net and unclean-boot console reveal independent of DATA and user services."""
import fcntl
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import tempfile
import time

TRIAL_FLAG = Path("/run/couchmix-update-trial")
CONFIRMED = Path("/run/couchmix-update-confirmed")
VT_ACTIVATE = 0x5606
REVEAL_VT = 3
TTY0 = Path("/dev/tty0")
REVEAL_TTY = Path("/dev/tty3")
CONSOLE_ACTIVE = Path("/sys/class/tty/console/active")
RELEASE = Path("/etc/couchmix-release")
USER = "couchmix"
_ANSI_RE = re.compile(
    r"(?:\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\^_])|\x9b[0-?]*[ -/]*[@-~])"
)


def early_trial(flag=Path("/proc/device-tree/chosen/bootloader/tryboot"), cmdline=Path("/proc/cmdline")):
    # Does not use /data, shared FAT, mount units or the user manager.
    try:
        if flag.read_bytes() == b"\0\0\0\1":
            return True
    except FileNotFoundError:
        pass
    try:
        return bool({"couchmix.trial=1", "couchmix.spike_trial=1"}.intersection(
            cmdline.read_text().split()))
    except OSError:
        return False


def keep_journal():
    # Fixed root-owned destination; /data/updater is root-owned, only staging
    # within it is writable by couchmix. The deadline must survive I/O failure.
    if Path("/data").is_mount():
        try:
            directory = Path("/data/updater")
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as f:
                temp = Path(f.name)
                try:
                    subprocess.run(["journalctl", "-b", "-n", "3000", "-o", "short-monotonic", "--no-pager"],
                                   stdout=f, stderr=subprocess.DEVNULL, check=True, timeout=3)
                except BaseException:
                    temp.unlink(missing_ok=True)
                    raise
            os.replace(temp, directory / "failed-boot.journal")
        except (OSError, subprocess.SubprocessError):
            pass


def _run(cmd, *, timeout=3):
    try:
        result = subprocess.run(
            cmd, capture_output=True, encoding="utf-8", errors="replace", check=False, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ""
    return result.stdout if result.returncode == 0 else ""


def _sanitize_lines(text, *, max_lines, max_width=120, tail=True):
    lines = []
    for raw in text.splitlines():
        cleaned = _ANSI_RE.sub("", raw).replace("\t", "  ")
        cleaned = "".join(ch for ch in cleaned if ch.isprintable()).rstrip()
        if not cleaned or cleaned == "-- No entries --":
            continue
        if len(cleaned) > max_width:
            cleaned = cleaned[: max_width - 3] + "..."
        lines.append(cleaned)
    return lines[-max_lines:] if tail else lines[:max_lines]


def _release_summary(release=None):
    path = RELEASE if release is None else release
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
        fields = dict(line.split("=", 1) for line in raw.splitlines()
                      if "=" in line and not line.startswith("#"))
    except OSError:
        return []
    parts = []
    for key, label in (("BOARD", "Board"), ("VERSION", "Version"), ("SLOT", "Slot"), ("LAYOUT", "Layout")):
        val = "".join(ch for ch in fields.get(key, "").strip() if ch.isprintable())
        if val:
            parts.append(f"{label}: {val}")
    return parts


def _addresses():
    out = _run(["ip", "-o", "-4", "addr", "show", "scope", "global"], timeout=2)
    addrs = re.findall(r"\binet\s+([0-9.]+)/", out)
    return ", ".join(addrs) if addrs else "none"


def _user_account(user=USER):
    try:
        return pwd.getpwnam(user)
    except KeyError:
        return None


def _failed_user_units(account):
    if account is None:
        return ""
    runtime = Path(f"/run/user/{account.pw_uid}")
    bus = runtime / "bus"
    if not bus.is_socket():
        return ""
    return _run(
        ["runuser", "-u", account.pw_name, "--", "env", "-i", "PATH=/usr/bin:/bin",
         f"XDG_RUNTIME_DIR={runtime}", f"DBUS_SESSION_BUS_ADDRESS=unix:path={bus}",
         "systemctl", "--user", "--failed", "--no-legend", "--no-pager", "--plain"],
        timeout=3,
    )


def _labwc_tail(account):
    if account is None:
        return ""
    # Read as the console user so root never follows a user-controlled path.
    log_path = str(Path(account.pw_dir) / "couchmix/results/labwc.log")
    return _run(
        ["runuser", "-u", account.pw_name, "--", "env", "-i", "PATH=/usr/bin:/bin",
         "tail", "-n", "8", "--", log_path],
        timeout=2,
    )


def _safe(fn, *args, default=""):
    try:
        return fn(*args)
    except Exception:
        return default


def diagnostic_report(reason=None, *, include_session=True, release=None):
    title = f"Couchmix did not boot cleanly ({reason})" if reason else "Couchmix did not boot cleanly"
    meta = _safe(_release_summary, release, default=[])
    meta.append(f"IP: {_safe(_addresses, default='none')}")
    sections = [
        "=" * 64,
        title,
        "  ".join(meta),
    ]
    sys_failed = _sanitize_lines(
        _safe(_run, ["systemctl", "--failed", "--no-legend", "--no-pager", "--plain"]),
        max_lines=5, tail=False,
    )
    if sys_failed:
        sections.extend(["", "Failed system units:", *(f"  {line}" for line in sys_failed)])

    if include_session:
        account = _safe(_user_account, default=None)
        user_failed = _sanitize_lines(_safe(_failed_user_units, account), max_lines=5, tail=False)
        if user_failed:
            sections.extend(["", "Failed user units:", *(f"  {line}" for line in user_failed)])
        labwc_lines = _sanitize_lines(_safe(_labwc_tail, account), max_lines=6, tail=True)
        if labwc_lines:
            sections.extend(["", "Display log (labwc.log):", *(f"  {line}" for line in labwc_lines)])

    journal_lines = _sanitize_lines(
        _safe(_run, ["journalctl", "-b", "-p", "err..emerg", "-n", "10", "--no-pager", "-o", "short-monotonic"]),
        max_lines=10, tail=True,
    )
    if journal_lines:
        sections.extend(["", "Recent errors (journalctl -b -p err..emerg):", *(f"  {line}" for line in journal_lines)])

    hint = "Inspect logs: journalctl -xb" if not include_session else "Inspect over SSH: journalctl -b"
    sections.extend(["", hint, "=" * 64, ""])
    return "\n".join(sections)


def activate_vt(vt=REVEAL_VT, tty0=None):
    try:
        fd = os.open(TTY0 if tty0 is None else tty0, os.O_RDWR | os.O_NOCTTY)
    except OSError:
        return False
    try:
        fcntl.ioctl(fd, VT_ACTIVATE, vt)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def _write_tty(path, text):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_NOCTTY)
    except OSError:
        return False
    try:
        view = memoryview(text.encode("utf-8", errors="replace"))
        while view:
            written = os.write(fd, view)
            if written <= 0:
                return False
            view = view[written:]
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def _console_uses_tty(tty_name, active=None):
    try:
        return tty_name in (CONSOLE_ACTIVE if active is None else active).read_text().split()
    except OSError:
        return False


def _unconfirmed_trial():
    return early_trial() and not CONFIRMED.exists()


def reveal(reason=None, *, show_cursor=False, mirror_stderr=False, include_session=True):
    # Rollback is the recovery path for unconfirmed OTA trials; never interfere with healthcheck.
    if _unconfirmed_trial():
        return False
    report = diagnostic_report(reason, include_session=include_session)
    prefix = "\033[?25h\n" if show_cursor else "\n"
    _write_tty(REVEAL_TTY, prefix + report)
    activate_vt(REVEAL_VT)
    if mirror_stderr and not _console_uses_tty(REVEAL_TTY.name):
        try:
            if sys.stderr.isatty():
                sys.stderr.write("\n" + report)
                sys.stderr.flush()
        except OSError:
            pass
    return True


def deadline():
    if _unconfirmed_trial():
        TRIAL_FLAG.touch()
        uptime = float(Path("/proc/uptime").read_text().split()[0])
        time.sleep(max(0, 180 - uptime))
        if TRIAL_FLAG.exists() and not CONFIRMED.exists():
            keep_journal()
            subprocess.run(["systemctl", "reboot", "--force"], check=True)


def emergency():
    if _unconfirmed_trial():
        keep_journal()
        os.execv("/usr/bin/systemctl", ["systemctl", "reboot", "--force"])
        return
    try:
        reveal("emergency mode", show_cursor=True, mirror_stderr=True, include_session=False)
    except Exception:
        pass
    os.execv("/usr/lib/systemd/systemd-sulogin-shell", ["systemd-sulogin-shell", "emergency"])
