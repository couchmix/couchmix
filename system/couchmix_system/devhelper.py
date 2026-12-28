#!/usr/bin/python3 -I
"""couchmix-devmode: developer mode's root helper.

Every console runs the same image, which ships with no SSH and a console
user who can't sudo. Developer mode turns one into a dev console and back,
and it's on by default: a console turns it on at its first boot (boot,
below), and stays as its user leaves it after that. This is the
part of it that needs root, and nothing else does: couchmix-system (the
console's user) starts it through polkit, whose rule (devmode/install.sh
writes it) lets that user start couchmix-devmode@on.service and
couchmix-devmode@off.service and no other unit. It takes no input from the
user: the verb is in the unit's name, the user's name in a root-owned file.

It comes in two tiers:

  developer mode   for making games: SSH for keys only and the console's
                   user only (couchmix-system adds the pairing listener).
                   The console's user stays a user: no sudo.
  system access    for working on Couchmix itself: developer mode, and
                   passwordless sudo for that user (/etc/sudoers.d/couchmix-dev,
                   checked with visudo -cf before installation) and the
                   extras: the reboot fallback's dry run
                   (~/.config/couchmix/reboot-dry-run) and journal access
                   (systemd-journal), which the bench needs. The dev kit
                   needs neither: its logs are the game's run logs, its
                   stats couchmix-system's. It goes on only at boot, from
                   an empty couchmix-system-dev on the card's boot
                   partition: nothing couchmix-system can start through
                   polkit installs sudo.

  on      developer mode: sshd's drop-in (checked with sshd -t), SSH
          enabled and started. Where system access is on already, it
          stays as it is; where it isn't, there's no sudo rule. Record
          each new change before applying it so off can undo an
          interrupted on.
  off     the user's authorized_keys (and authorized_keys2), the card's
          pairing secret, the sudo rule, SSH (stopped, disabled, its
          sessions ended) and the extras, all gone: system access goes
          with developer mode, and on again from the TV is developer mode
          alone.
  boot    at boot, from couchmix-devmode-boot.service, for the files on
          the card's boot partition (/boot/firmware on Raspberry Pi OS;
          on the ROCK 5C the image's own FAT partition, COUCHMIX, at
          /boot/couchmix-card), each taken once:
            couchmix-wifi.json   {"ssid", "psk", "hidden"}: a Wi-Fi
                                 network, a NetworkManager connection
                                 (a keyfile: the password on no command
                                 line), whatever developer mode is. The
                                 file is overwritten and removed.
            couchmix-dev.pub     its first public key goes into the user's
                                 authorized_keys and developer mode goes
                                 on (renamed .used; .bad with no key).
                                 For a console that can't reach its screen.
            couchmix-system-dev  developer mode on with system access
                                 (renamed .used).
            couchmix-dev.secret  64 hex digits: the card's pairing secret,
                                 the console's user's while developer
                                 mode is on (~/.config/couchmix/dev-card-secret,
                                 0600, for couchmix-system's card pairing),
                                 and the card's copy overwritten and
                                 removed (renamed .bad when it isn't one).
          Without a key or couchmix-system-dev, on a console that has no
          state yet (developer mode never turned on or off: the image's
          first boot), developer mode goes on by default, without system
          access. Off writes the state, so after it boot never turns
          developer mode on by itself again; an on that failed wrote none,
          and is tried again next boot.
  status  the state, as JSON.

A legacy console set up from a computer by the old setup.sh script is
marked (/etc/couchmix/devmode-setup-sh), and so is one whose user is in
the sudo group (Raspberry Pi Imager's first user is): developer mode is on
there for good, with system access. on and boot change nothing on it but
a key and the card's secret (no default, no state), and off refuses.
Nothing here may cost the dev Pi its SSH or its sudo.

The state is /var/lib/couchmix-devmode/state.json, readable by everyone:
couchmix-system shows it. on, off and boot hold a lock while they work.
Its "system" says whether the card enabled system access. In that case,
"system_how" is "card". The card's secret goes when developer mode goes off, and
couchmix-system removes it once a computer has paired with it, or once
it's 30 days old by the network's clock (dev-card-secret.since, its own,
which off removes too).

couchmix-system imports this file for the key checks (parse_key, add_key),
so it uses the standard library only. Installed as root's own copy
(/usr/local/libexec/couchmix-devmode), it imports nothing from the user's
directories (python3 -I).
"""

import base64
import contextlib
import errno
import grp
import hashlib
import io
import json
import os
import pwd
import re
import secrets
import signal
import stat
import subprocess
import sys
import time
import uuid

# Public keys: what sshd takes for a key line, less the hardware-backed and
# certificate kinds. RSA under 2048 bits is refused, as OpenSSH does.
KEY_TYPES = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521", "ssh-rsa")
ECDSA_POINT = {"nistp256": 65, "nistp384": 97, "nistp521": 133}
RSA_BITS = (2048, 16384)
KEY_LINE_MAX = 16384
COMMENT_MAX = 100
# This exact line format is also checked by console/supervisor/dev_credentials.py.
# sshd starts the forced command in the user's home. Only the random id goes
# into that command. Display names and comments follow the public key.
DEV_COMMAND = b'restrict,command="/usr/bin/env -i /usr/bin/python3 -I couchmix-console/supervisor/dev_agent.py '
DEV_OPTIONS = re.compile(re.escape(DEV_COMMAND) + rb'[0-9a-f]{64}" ssh-ed25519 ')
BOOT_KEY_MAX = 65536  # the boot partition's key file, read at most this much
USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")

# The bench reads the journal (system access's extras). Raspberry Pi OS
# keeps it in memory, one file for everyone, which root, adm and this group
# may read; the image's user is in neither.
EXTRA_GROUPS = ("systemd-journal",)
MADE = "# Made by couchmix-devmode (developer mode)."

# The card's files, on its boot partition (Paths.boot_dirs), each taken
# once at boot.
CARD_KEY = "couchmix-dev.pub"
CARD_SECRET = "couchmix-dev.secret"
CARD_WIFI = "couchmix-wifi.json"
CARD_SYSTEM = "couchmix-system-dev"
CARD_FILE_MAX = 4096  # the secret and the Wi-Fi file, read at most this much
SECRET_RE = re.compile(r"[0-9a-f]{64}")
# The card's secret, in the console's user's home: couchmix-system's to
# read for card pairing (and to remove once a computer has paired with it).
SECRET_FILE = os.path.join(".config", "couchmix", "dev-card-secret")
SSID_MAX = 32  # bytes

SSH_UNIT = "ssh.service"


class Refused(Exception):
    """Something this won't do, said as it is (exit 3)."""


class Failed(Exception):
    """Something that didn't work (exit 1)."""


class KeyInUse(OSError):
    """A full console key and a development key must be distinct."""


# ── public keys ──

class Key:
    def __init__(self, kind, blob, comment=""):
        self.kind, self.blob, self.comment = kind, blob, comment

    def line(self):
        """The line written: made from what was parsed, never the input."""
        b64 = base64.b64encode(self.blob).decode()
        return f"{self.kind} {b64}" + (f" {self.comment}" if self.comment else "")

    def fingerprint(self):
        return fingerprint(self.blob)


def fingerprint(blob):
    """As ssh-keygen -l says it: SHA256:<base64 of the blob's SHA-256>."""
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


def _strings(blob):
    """The SSH wire format's length-prefixed strings in blob, or ValueError."""
    out, i = [], 0
    while i < len(blob):
        if i + 4 > len(blob):
            raise ValueError("the key is cut short")
        n = int.from_bytes(blob[i:i + 4], "big")
        if n > len(blob) - i - 4:
            raise ValueError("the key is cut short")
        out.append(blob[i + 4:i + 4 + n])
        i += 4 + n
    return out


def parse_key(line):
    """A public key line ("ssh-ed25519 AAAA... comment", as in a .pub file)
    as a Key, or ValueError saying why not. Only a key: no options before
    it, no certificates, no hardware keys, nothing after its comment."""
    if not isinstance(line, str):
        raise ValueError("not a key")
    line = line.strip()
    if not line:
        raise ValueError("no key")
    if len(line) > KEY_LINE_MAX:
        raise ValueError("too long for a key")
    if any(ord(ch) < 0x20 and ch != "\t" or ord(ch) == 0x7f for ch in line):
        raise ValueError("control characters")
    parts = line.split(None, 2)
    kind = parts[0]
    if kind not in KEY_TYPES:
        raise ValueError(f"not an ed25519, ECDSA or RSA public key ({kind[:40]!r})")
    if len(parts) < 2:
        raise ValueError("no key after its type")
    b64 = parts[1]
    if not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", b64) or len(b64) % 4:
        raise ValueError("the key isn't base64")
    blob = base64.b64decode(b64, validate=True)
    fields = _strings(blob)
    if not fields or fields[0] != kind.encode():
        raise ValueError("the key's type doesn't match its line")
    if kind == "ssh-ed25519":
        if len(fields) != 2 or len(fields[1]) != 32:
            raise ValueError("not an ed25519 key")
    elif kind.startswith("ecdsa-sha2-"):
        curve = kind[len("ecdsa-sha2-"):]
        if len(fields) != 3 or fields[1] != curve.encode() or len(fields[2]) != ECDSA_POINT[curve] \
                or fields[2][:1] != b"\x04":
            raise ValueError("not an ECDSA key")
    else:
        if len(fields) != 3:
            raise ValueError("not an RSA key")
        e, n = int.from_bytes(fields[1], "big"), int.from_bytes(fields[2], "big")
        if e < 3 or e % 2 == 0 or fields[1][:1] >= b"\x80" or fields[2][:1] >= b"\x80":
            raise ValueError("not an RSA key")
        if not RSA_BITS[0] <= n.bit_length() <= RSA_BITS[1]:
            raise ValueError(f"an RSA key of {n.bit_length()} bits: 2048 at least")
    comment = parts[2] if len(parts) > 2 else ""
    comment = "".join(ch for ch in comment if 0x20 <= ord(ch) < 0x7f).strip()[:COMMENT_MAX].strip()
    return Key(kind, blob, comment)


def key_lines(text):
    """The lines of an authorized_keys file that are keys sshd would read,
    as Keys; lines with options and anything else are skipped."""
    out = []
    for raw in text.splitlines():
        if raw.strip() and not raw.lstrip().startswith("#"):
            try:
                out.append(parse_key(raw))
            except ValueError:
                pass
    return out


def count_keys(path, *, development=False):
    """How many lines in an authorized_keys file could be keys (any line
    that isn't blank or a comment, options and all), or 0."""
    try:
        return sum(1 for ln in _read_keys(path).split(b"\n")
                   if ln.strip() and not ln.lstrip().startswith(b"#") and _development(ln) == development)
    except OSError:
        return 0


def _read_keys(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return b""
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, f"{path} is not a regular file")
        return f.read()


def _write_keys(path, data):
    tmp = os.path.join(os.path.dirname(path), f".authorized_keys.couchmix-{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def _development(line):
    return DEV_OPTIONS.match(line.lstrip()) is not None


def add_key(path, key, *, development=False, name=""):
    """Never give two roles to the same public key. OpenSSH could select
    the more powerful grant simply by matching its line first."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    old = _read_keys(path)
    present = False
    for line in old.split(b"\n"):
        have = _installed_key(line)
        if have and have.blob == key.blob:
            if _development(line) != development:
                raise KeyInUse("Use a separate key for game development.")
            present = True
    if present:
        return False
    line = key.line().encode()
    if development:
        if key.kind != "ssh-ed25519" or name and not name.isprintable():
            raise ValueError("invalid development key or computer name")
        # The parsed key and comment never contain tabs. Keep the laptop
        # name in the same atomic record so it survives a restart.
        line = DEV_COMMAND + secrets.token_hex(32).encode() + b'" ' + line
        if name:
            line += b"\t" + name.encode()
    sep = b"\n" if old and not old.endswith(b"\n") else b""
    _write_keys(path, old + sep + line + b"\n")
    return True


def _installed_key(line):
    """Identify an existing OpenSSH credential by its public blob. Review
    also covers keys with options and hardware keys installed outside the
    pairing flow. Only parse_key accepts keys for new pairings."""
    line = line.lstrip()
    if not line or line.startswith(b"#"):
        return None
    if not line.startswith((b"ssh-", b"ecdsa-", b"sk-")):
        # One options field can contain quoted spaces and escaped quotes.
        options = re.match(rb'^(?:[^"\s]|"(?:[^"\\]|\\.)*")+\s+', line)
        if not options:
            return None
        line = line[options.end():]
    parts = line.split(None, 2)
    if len(parts) < 2:
        return None
    kind, encoded = parts[:2]
    try:
        blob = base64.b64decode(encoded, validate=True)
    except ValueError:
        return None
    if not blob.startswith(len(kind).to_bytes(4, "big") + kind):
        return None
    comment = parts[2] if len(parts) > 2 else b""
    comment = bytes(c for c in comment if 0x20 <= c < 0x7f).decode().strip()[:COMMENT_MAX]
    return Key(kind.decode("ascii", "replace"), blob, comment)


def installed_keys(path, *, development=False, names=None):
    """One entry per credential, even if it occurs on several lines."""
    keys = {}
    for line in _read_keys(path).split(b"\n"):
        if _development(line) != development:
            continue
        if development:
            line, _, name = line.lstrip().partition(b"\t")
        key = _installed_key(line)
        if key:
            keys.setdefault(key.fingerprint(), key.comment)
            if development and names is not None:
                names.setdefault(key.fingerprint(), name.decode("utf-8", "replace"))
    return keys


def revoke_key(path, target, *, development=False):
    """Remove every occurrence of one grant and preserve all other bytes."""
    old = _read_keys(path)
    keep = []
    for line in io.BytesIO(old):
        key = _installed_key(line)
        if not key or key.fingerprint() != target or _development(line) != development:
            keep.append(line)
    new = b"".join(keep)
    if new == old:
        return False
    _write_keys(path, new)
    return True


# ── the files it writes ──

def sudoers_text(user):
    return (f"{MADE}\n# The console's user may run anything as root, without a password, while\n"
            f"# developer mode is on. Turning it off takes this file away.\n"
            f"{user} ALL=(ALL:ALL) NOPASSWD: ALL\n")


def sshd_text(user):
    # Debian's sshd_config includes sshd_config.d/*.conf before its own
    # lines, and sshd takes a setting's first value: the name sorts first,
    # so nothing else (an Imager or cloud-init drop-in) turns passwords on.
    # One key file, the one pairing writes, off removes and the TV counts:
    # OpenSSH's default also reads authorized_keys2.
    return (f"{MADE}\n# Keys only, and only the console's user. Turning developer mode off takes\n"
            f"# this file away and stops SSH.\n"
            "PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin no\n"
            f"PubkeyAuthentication yes\nAuthenticationMethods publickey\nAllowUsers {user}\n"
            # A laptop that sleeps or leaves doesn't say so, and its playtest
            # keeps the screen on. End its session after a quarter of an
            # hour, not the kernel's two hours. A shorter nap is fine.
            "ClientAliveInterval 60\nClientAliveCountMax 15\n"
            "PermitUserEnvironment no\nAuthorizedKeysFile .ssh/authorized_keys\n")


class Paths:
    """Where everything is, under root (a test's temporary directory)."""

    def __init__(self, root="/"):
        j = lambda *p: os.path.join(root, *p)  # noqa: E731
        self.root = root
        self.conf = j("etc", "couchmix", "devmode.conf")
        self.marker = j("etc", "couchmix", "devmode-setup-sh")
        self.override = j("usr", "local", "libexec", "couchmix-dev-override")
        self.state = j("var", "lib", "couchmix-devmode", "state.json")
        self.lock = j("run", "couchmix-devmode.lock")
        self.sudoers = j("etc", "sudoers.d", "couchmix-dev")
        self.sshd_conf = j("etc", "ssh", "sshd_config.d", "00-couchmix-dev.conf")
        # The card's boot partition: /boot/firmware on Raspberry Pi OS. On
        # Armbian (the ROCK 5C) /boot is ext4, which a computer can't
        # write: the image adds a FAT partition, COUCHMIX, mounted at
        # /boot/couchmix-card (image/card-part.sh).
        self.boot_dirs = (j("boot", "firmware"), j("boot", "couchmix-card"))
        self.nm_connections = j("etc", "NetworkManager", "system-connections")
        # sshd -t wants its privilege separation directory, which ssh.service
        # makes only as it starts: on a console where SSH never ran, it's not there.
        self.privsep = j("run", "sshd")


    def boot_file(self, name):
        """The card's file called name, in the first boot directory that
        has it, or None."""
        for d in self.boot_dirs:
            p = os.path.join(d, name)
            if os.path.lexists(p):
                return p
        return None


def write_root_file(path, text, mode):
    """Written beside path as a dot file (sudo leaves those in sudoers.d
    alone) and renamed over it."""
    d, name = os.path.split(path)
    os.makedirs(d, mode=0o755, exist_ok=True)
    tmp = os.path.join(d, f".{name}.tmp")
    with contextlib.suppress(FileNotFoundError):
        os.remove(tmp)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, mode)
    return tmp


def read_json(path):
    try:
        with open(path) as f:
            v = json.load(f)
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def console_user(paths):
    """The console's user, from the root-owned devmode.conf (user=NAME)."""
    try:
        with open(paths.conf) as f:
            for line in f:
                k, _, v = line.strip().partition("=")
                if k.strip() == "user" and USER_RE.match(v.strip()):
                    return v.strip()
    except OSError:
        pass
    return None


def locked_why(user, paths, groups=None):
    """Why developer mode stays on here, or None: setup.sh marked the
    console, or its user can sudo anyway (in the sudo group)."""
    if os.path.lexists(paths.marker):
        return "setup.sh"
    try:
        members = groups if groups is not None else grp.getgrnam("sudo").gr_mem
    except KeyError:
        members = []
    if user and user in members:
        return "sudo group"
    return None


def system_access(s, why=None):
    """System access comes from a locked console or the card's boot flag."""
    if why:
        return True, why
    if s.get("on") and s.get("system"):
        return True, s.get("system_how")
    return False, None


# ── the card's files ──

def read_card_file(path, limit=CARD_FILE_MAX):
    """Up to limit bytes of a regular file on the card, and whether there
    was more. Never follows symlinks or blocks on a FIFO."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, f"{path} is not a regular file")
        with os.fdopen(fd, "rb") as f:
            fd = -1
            data = f.read(limit + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    return data[:limit], len(data) > limit


def wipe(path):
    """A file on the card overwritten with zeros where it lies, flushed to
    the card, and removed: what was in it isn't left in its clusters."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        fd = -1
    if fd >= 0:
        try:
            st = os.fstat(fd)
            if stat.S_ISREG(st.st_mode):
                left = st.st_size
                zeros = bytes(65536)
                while left > 0:
                    written = os.write(fd, zeros[:min(left, len(zeros))])
                    if written <= 0:
                        break
                    left -= written
                os.fsync(fd)
        finally:
            os.close(fd)
    os.remove(path)
    with contextlib.suppress(OSError):
        dfd = os.open(os.path.dirname(path) or ".", os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)


def parse_secret(data):
    """The card's secret file's one line, 64 lowercase hex digits (32
    random bytes), as a str, or ValueError."""
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        raise ValueError("not ASCII")
    line = text[:-1] if text.endswith("\n") else text
    line = line[:-1] if line.endswith("\r") else line
    if not SECRET_RE.fullmatch(line):
        raise ValueError("not one line of 64 lowercase hex digits")
    return line


def parse_wifi(data):
    """couchmix-wifi.json, {"ssid": str, "psk": str | null, "hidden": bool},
    checked strictly: the name 1 to 32 bytes of UTF-8 with no control
    characters, the password null (an open network), 8 to 63 printable
    ASCII characters or 64 hex digits, hidden optional (false). A dict of
    the three, or ValueError saying why (never with the password in it)."""
    try:
        v = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("not JSON")
    if not isinstance(v, dict):
        raise ValueError("not a JSON object")
    extra = sorted(set(v) - {"ssid", "psk", "hidden"})
    if extra:
        raise ValueError(f"unknown keys: {', '.join(k[:20] for k in extra)[:100]}")
    if "ssid" not in v or "psk" not in v:
        raise ValueError("ssid and psk are needed (psk null for an open network)")
    ssid, psk, hidden = v["ssid"], v["psk"], v.get("hidden", False)
    if not isinstance(ssid, str) or not 1 <= len(ssid.encode("utf-8", "surrogatepass")) <= SSID_MAX:
        raise ValueError("ssid: 1 to 32 bytes")
    if any(ord(ch) < 0x20 or 0x7f <= ord(ch) < 0xa0 or 0xd800 <= ord(ch) < 0xe000 for ch in ssid):
        raise ValueError("ssid: control characters")
    if psk is not None:
        if not isinstance(psk, str):
            raise ValueError("psk: a string, or null")
        if len(psk) == 64:
            if not all(c in "0123456789abcdefABCDEF" for c in psk):
                raise ValueError("psk: 64 characters, but not hex digits")
        elif not (8 <= len(psk) <= 63 and all(" " <= c <= "~" for c in psk)):
            raise ValueError("psk: 8 to 63 printable ASCII characters, or 64 hex digits")
    if not isinstance(hidden, bool):
        raise ValueError("hidden: true or false")
    return {"ssid": ssid, "psk": psk, "hidden": hidden}


def kf_escape(text):
    """A string as a GKeyFile value (NetworkManager's keyfiles): backslash,
    spaces, tabs and line ends escaped."""
    return (text.replace("\\", "\\\\").replace(" ", "\\s").replace("\t", "\\t")
            .replace("\n", "\\n").replace("\r", "\\r"))


def wifi_keyfile(net, conn_uuid):
    """A NetworkManager keyfile for net (parse_wifi's): the name as a list
    of byte values, as NetworkManager writes one that isn't plain, so no
    byte of it is read as anything else."""
    ssid = net["ssid"].encode("utf-8")
    lines = [f"{MADE[:-1]}, from the card's {CARD_WIFI}.",
             "[connection]", f"id={kf_escape(net['ssid'])}", f"uuid={conn_uuid}", "type=wifi",
             "autoconnect=true", "",
             "[wifi]", "mode=infrastructure", "ssid=" + "".join(f"{b};" for b in ssid)]
    if net["hidden"]:
        lines.append("hidden=true")
    if net["psk"] is not None:
        lines += ["", "[wifi-security]", "key-mgmt=wpa-psk", f"psk={kf_escape(net['psk'])}"]
    lines += ["", "[ipv4]", "method=auto", "", "[ipv6]", "addr-gen-mode=default", "method=auto"]
    return "\n".join(lines) + "\n"


class Helper:
    """The verbs. run is subprocess.run's stand-in, as_user(fn) runs fn as
    the console's user (a forked child that has dropped root), and
    groups the sudo group's members (None: the system's): all three for
    tests."""

    def __init__(self, paths=None, run=subprocess.run, user=None, as_user=None, groups=None, out=print,
                 clock=time.time):
        self.paths = paths or Paths()
        self.run = run
        self.user = user or console_user(self.paths)
        self.as_user = as_user or self.drop_to_user
        self.groups = groups
        self.out = out
        self.clock = clock

    # ── small things ──
    def say(self, msg):
        self.out(f"couchmix-devmode: {msg}")

    def sh(self, *args, check=True, timeout=120):
        r = self.run(list(args), capture_output=True, text=True, timeout=timeout)
        if check and r.returncode != 0:
            err = (r.stderr or r.stdout or "").strip().splitlines()
            raise Failed(f"{' '.join(args[:3])} failed: {err[-1] if err else r.returncode}")
        return r

    def home(self):
        return pwd.getpwnam(self.user).pw_dir

    def keys_path(self):
        return os.path.join(self.home(), ".ssh", "authorized_keys")

    def group_members(self, name):
        """A group's members, or None if there's no such group."""
        try:
            return list(grp.getgrnam(name).gr_mem)
        except KeyError:
            return None

    def drop_to_user(self, fn):
        """fn() in a child that is the console's user, never root: what's
        in the user's home is the user's to point anywhere, so it's
        written as them. Its exception comes back as Failed."""
        pw = pwd.getpwnam(self.user)
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:  # pragma: no cover (the child)
            os.close(r)
            code, msg = 0, b""
            try:
                os.initgroups(pw.pw_name, pw.pw_gid)
                os.setgid(pw.pw_gid)
                os.setuid(pw.pw_uid)
                os.environ.update(HOME=pw.pw_dir, USER=pw.pw_name, LOGNAME=pw.pw_name)
                os.chdir(pw.pw_dir)
                res = fn()
                msg = json.dumps({"ok": True, "result": res}).encode()
            except BaseException as e:  # noqa: BLE001
                code, msg = 1, json.dumps({"ok": False, "error": str(e)[:300]}).encode()
            os.write(w, msg)
            os._exit(code)
        os.close(w)
        with os.fdopen(r, "rb") as f:
            got = f.read()
        os.waitpid(pid, 0)
        try:
            res = json.loads(got)
        except ValueError:
            raise Failed("the step run as the console's user ended without a word")
        if not res.get("ok"):
            raise Failed(res.get("error") or "the step run as the console's user failed")
        return res.get("result")

    def state(self):
        s = read_json(self.paths.state)
        s.setdefault("on", False)
        if not isinstance(s.get("extras"), dict):
            s["extras"] = {"state": "none"}
        return s

    def save(self, s):
        os.makedirs(os.path.dirname(self.paths.state), mode=0o755, exist_ok=True)
        tmp = write_root_file(self.paths.state, json.dumps(s, indent=1, sort_keys=True) + "\n", 0o644)
        os.replace(tmp, self.paths.state)

    @contextlib.contextmanager
    def locked(self):
        import fcntl
        os.makedirs(os.path.dirname(self.paths.lock), exist_ok=True)
        fd = os.open(self.paths.lock, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def check_user(self):
        if not self.user:
            raise Failed(f"no console user in {self.paths.conf}")
        try:
            pwd.getpwnam(self.user)
        except KeyError:
            raise Failed(f"no user {self.user!r}")

    def why_locked(self):
        return locked_why(self.user, self.paths, self.groups)

    # ── the verbs ──
    def status(self):
        s = self.state()
        why = self.why_locked()
        system, system_how = system_access(s, why)
        return {**s, "on": bool(s.get("on")) or bool(why), "locked": why, "user": self.user,
                "system": system, "system_how": system_how,
                "sudoers": os.path.exists(self.paths.sudoers), "sshd_conf": os.path.exists(self.paths.sshd_conf)}

    def on(self, how="ui", block=True, system=False):
        """how: "ui" (the TV), "boot" (the card) or "default" (boot, on a
        console that has never had it on or off). The default goes on
        only while there's still no state, looked at under the lock (an
        off from the TV meanwhile wins).

        system: system access too (sudo and the extras), which only boot
        asks for, for the card's couchmix-system-dev. Without it, system
        access that's on stays as it is, untouched, and where it's off
        there's no sudo rule: nothing the TV starts writes one."""
        self.check_user()
        with self.locked():
            return self._on(how=how, block=block, system=system)

    def _on(self, how="ui", block=True, system=False):
        self.check_user()
        why = self.why_locked()
        if why:
            # The dev Pi: SSH and sudo are setup.sh's, and stay as they are.
            self.say(f"developer mode is on here already ({why}): nothing to change")
            return "locked"
        s = self.state()
        keep = bool(s.get("on") and s.get("system") and not s.get("turning_off"))
        slot_boot = how == "boot" and os.path.isfile(self.paths.override)
        try:
            self.ssh_on(block)
            if system or (slot_boot and keep):
                self.sudo_on()
            elif not keep:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(self.paths.sudoers)
        except BaseException:
            if not s.get("on"):
                # Half on is worse than off: nothing shows it, and
                # nothing would turn it off.
                with contextlib.suppress(FileNotFoundError):
                    os.remove(self.paths.sudoers)
                self.ssh_off()
            raise
        if not s.get("on"):
            s.update(on=True, how=how, since=int(self.clock()))
        if system:
            s.update(system=True, system_how="card")
        elif not keep:
            s.update(system=False, system_how=None)
        s["turning_off"] = False
        s["error"] = None
        if s["system"] and (slot_boot or s["extras"].get("state") != "installed"):
            self.install_extras(s)
        self.save(s)
        self.say(f"on ({how}): SSH for {self.user}'s keys"
                 + (", sudo without a password" if s["system"] else ", no sudo"))
        return "on"

    def sudo_on(self):
        """The rule, checked by visudo before it takes the place of anything."""
        tmp = write_root_file(self.paths.sudoers, sudoers_text(self.user), 0o440)
        try:
            self.sh("visudo", "-cf", tmp)
            os.replace(tmp, self.paths.sudoers)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.remove(tmp)

    def ssh_on(self, block=True):
        """block=False at boot: a start waited for from a unit in the boot
        transaction could wait on the boot itself."""
        self.sh("ssh-keygen", "-A")  # host keys, if the image's first boot made none
        had = None
        with contextlib.suppress(OSError):
            with open(self.paths.sshd_conf) as f:
                had = f.read()
        tmp = write_root_file(self.paths.sshd_conf, sshd_text(self.user), 0o644)
        os.replace(tmp, self.paths.sshd_conf)
        os.makedirs(self.paths.privsep, mode=0o755, exist_ok=True)
        r = self.sh("sshd", "-t", check=False)
        if r.returncode != 0:
            # Back as it was: a config sshd won't take would stop SSH.
            if had is None:
                os.remove(self.paths.sshd_conf)
            else:
                os.replace(write_root_file(self.paths.sshd_conf, had, 0o644), self.paths.sshd_conf)
            err = (r.stderr or "").strip().splitlines()
            raise Failed(f"sshd won't take its configuration: {err[-1] if err else r.returncode}")
        self.sh("systemctl", "enable", SSH_UNIT)
        self.sh("systemctl", "reload-or-restart", *([] if block else ["--no-block"]), SSH_UNIT)

    def off(self):
        self.check_user()
        why = self.why_locked()
        if why:
            raise Refused(f"developer mode stays on here ({why}): this console is for development. "
                          f"Take {self.paths.marker} away by hand first to turn it off.")
        with self.locked():
            if self.why_locked():  # marked meanwhile
                raise Refused("developer mode stays on here")
            self._finish_off_locked(self.state())
        self.say("off: no SSH, no keys, no card secret, no sudo, no extras")
        return "off"

    def _finish_off_locked(self, s):
        """Keep a power loss during disable from restoring the old keys on a new slot."""
        key_err = None
        s["turning_off"] = True
        self.save(s)
        with contextlib.suppress(FileNotFoundError):
            os.remove(self.paths.sudoers)
        self.ssh_off()
        if self.paths.root == "/" and os.path.exists("/usr/local/libexec/couchmix-dev-override"):
            self.sh("/usr/local/libexec/couchmix-dev-override", "disable")
        try:
            self.as_user(self.remove_keys_fn())
        except (Failed, OSError) as e:
            key_err = self.remove_keys_fallback(e)
        self.remove_secret()
        self.extras_off(s)
        s.update(on=False, how=None, since=None, error=key_err, turning_off=False, system=False,
                 system_how=None)
        self.save(s)
        return key_err

    def remove_keys_fn(self):
        path = self.keys_path()

        def remove():
            for p in (path, path + "2"):  # authorized_keys2 too, which sshd reads unless told not to
                with contextlib.suppress(FileNotFoundError):
                    os.remove(p)
        return remove

    def remove_keys_fallback(self, orig_err):
        """Root fallback when unprivileged key removal fails (e.g. broken ~/.ssh
        permissions): unlink via O_NOFOLLOW directory fds without following
        symlinks, returning None on success or a recorded error string."""
        home_fd = ssh_fd = None
        try:
            home_fd = os.open(self.home(), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                ssh_fd = os.open(".ssh", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=home_fd)
            except FileNotFoundError:
                return None
            st = os.fstat(ssh_fd)
            if (st.st_mode & 0o700) != 0o700:
                with contextlib.suppress(OSError):
                    os.fchmod(ssh_fd, 0o700)
            for name in ("authorized_keys", "authorized_keys2"):
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(name, dir_fd=ssh_fd)
            return None
        except OSError as e:
            return f"couldn't remove authorized_keys ({orig_err}; {e})"[:300]
        finally:
            for fd in (ssh_fd, home_fd):
                if fd is not None:
                    with contextlib.suppress(OSError):
                        os.close(fd)

    def ssh_off(self):
        self.sh("systemctl", "disable", "--now", SSH_UNIT, check=False)
        self.sh("systemctl", "disable", "--now", "ssh.socket", check=False)
        # Sessions that were open: the listener's gone, these go too.
        self.sh("pkill", "-x", "sshd-session", check=False)
        self.sh("pkill", "-x", "sshd", check=False)
        with contextlib.suppress(FileNotFoundError):
            os.remove(self.paths.sshd_conf)

    def install_extras(self, s):
        """Record ownership before each change while holding the helper lock."""
        x = s["extras"]
        errors = []
        # The reboot fallback's dry run: it's what lets the bench kill
        # services.
        dry = self.dry_run_path()
        try:
            if not self.as_user(lambda: os.path.lexists(dry)):
                x["dry_run"] = True
                self.save(s)
                self.as_user(self.dry_run_fn())
        except Failed as e:
            errors.append(f"reboot dry run: {e}")
        for g in EXTRA_GROUPS:
            members = self.group_members(g)
            if members is not None and self.user not in members:
                x["groups"] = sorted(set(x.get("groups", [])) | {g})
                self.save(s)
                r = self.sh("gpasswd", "-a", self.user, g, check=False)
                if r.returncode:
                    errors.append(f"group {g}: {(r.stderr or '').strip()[-200:]}")
        x.setdefault("dry_run", False)
        x.update(state="failed" if errors else "installed", error="; ".join(errors)[:500] or None)

    def dry_run_path(self):
        """While it's there, couchmix-reboot@ logs a reboot instead."""
        return os.path.join(self.home(), ".config", "couchmix", "reboot-dry-run")

    def dry_run_fn(self):
        path = self.dry_run_path()

        def dry_run():
            if os.path.lexists(path):
                return False
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "x"):
                pass
            return True
        return dry_run

    def extras_off(self, s):
        x = s.get("extras") or {}
        for g in x.get("groups") or []:
            if g in EXTRA_GROUPS:
                self.sh("gpasswd", "-d", self.user, g, check=False)
        if x.get("dry_run"):
            dry = self.dry_run_path()

            def undo():
                with contextlib.suppress(FileNotFoundError):
                    os.remove(dry)
            with contextlib.suppress(Failed, OSError):
                self.as_user(undo)
        s["extras"] = {"state": "none"}

    def boot(self):
        """The card's files, each once (the module's docstring): its Wi-Fi
        network, then its key in and developer mode on (with system
        access for couchmix-system-dev), and its secret, the user's while
        developer mode is on. With no key and no couchmix-system-dev:
        developer mode on by default, if it never was on or off. What
        failed is said, after the rest is done."""
        with self.locked():
            errors = []
            wifi = self.paths.boot_file(CARD_WIFI)
            if wifi:
                try:
                    self.take_wifi(wifi)
                except (Failed, OSError, subprocess.TimeoutExpired) as e:
                    errors.append(f"{CARD_WIFI}: {e}")
            self.check_user()
            key_path = self.paths.boot_file(CARD_KEY)
            system_path = self.paths.boot_file(CARD_SYSTEM)
            key = None
            if key_path:
                try:
                    raw_key, _ = read_card_file(key_path, BOOT_KEY_MAX)
                except OSError as e:
                    errors.append(f"{CARD_KEY}: {e}")
                else:
                    keys = key_lines(raw_key.decode("utf-8", "replace"))
                    if keys:
                        key = keys[0]
                    else:
                        with contextlib.suppress(OSError):
                            os.replace(key_path, key_path + ".bad")
                        errors.append(f"no public key in {key_path}: renamed {CARD_KEY}.bad")
            result, failure = None, None
            try:
                if key:
                    line, keys_path = key.line(), self.keys_path()
                    added = self.as_user(lambda: add_key(keys_path, parse_key(line)))
                    self.say(f"{'added' if added else 'already had'} {key.fingerprint()} from {key_path}")
                if key or system_path:
                    if system_path:
                        self.say(f"system access asked for by {system_path}")
                    result = self._on(how="boot", block=False, system=bool(system_path))
                else:
                    # A bad provisioning file must not skip slot reconciliation.
                    result = self._default_on()
            except (Failed, OSError, subprocess.TimeoutExpired) as e:
                failure = e
            finally:
                # Taken once, whatever came of it: never again at every boot.
                if key:
                    try:
                        os.replace(key_path, key_path + ".used")
                    except OSError as e:
                        errors.append(f"{CARD_KEY}: {e}")
                if system_path:
                    try:
                        os.replace(system_path, system_path + ".used")
                    except OSError as e:
                        errors.append(f"{CARD_SYSTEM}: {e}")
            secret = self.paths.boot_file(CARD_SECRET)
            if secret:
                try:
                    self.take_secret(secret)
                except (Failed, OSError) as e:
                    errors.append(f"{CARD_SECRET}: {e}")
            if failure is not None:
                if errors:
                    self.say("and: " + "; ".join(errors))
                raise failure
            if errors:
                raise Failed("; ".join(errors))
            return result

    # ── the card's Wi-Fi network ──
    def take_wifi(self, path):
        """couchmix-wifi.json as a NetworkManager connection: a keyfile,
        root's and 0600 as NetworkManager wants it (it reads it as it
        starts, and couchmix-devmode-boot comes before it; one that's up
        already is told to load it). The card's file is overwritten and
        removed either way: a password isn't left on it. One that isn't
        right leaves a .bad note beside it saying why, without it."""
        try:
            data, more = read_card_file(path)
            if more:
                raise ValueError("too long")
            net = parse_wifi(data)
        except ValueError as e:
            wipe(path)
            with contextlib.suppress(OSError):
                with open(path + ".bad", "w") as f:
                    f.write(f"couchmix-devmode: {CARD_WIFI} wasn't taken: {e}. It was removed.\n")
            raise Failed(f"not taken: {e}")
        ssid = net["ssid"].encode("utf-8")
        name = f"couchmix-card-{hashlib.sha256(ssid).hexdigest()[:12]}.nmconnection"
        dest = os.path.join(self.paths.nm_connections, name)
        try:
            os.makedirs(self.paths.nm_connections, mode=0o700, exist_ok=True)
            tmp = write_root_file(dest, wifi_keyfile(net, uuid.uuid4()), 0o600)
            try:
                os.replace(tmp, dest)
            except BaseException:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(tmp)
                raise
        finally:
            wipe(path)
        self.say(f"Wi-Fi from the card: {net['ssid']!r}{' (hidden)' if net['hidden'] else ''}"
                 f"{'' if net['psk'] is not None else ', open'}, in {dest}")
        if self.sh("systemctl", "is-active", "--quiet", "NetworkManager.service", check=False).returncode == 0:
            self.sh("nmcli", "connection", "load", dest, check=False, timeout=30)
        return dest

    # ── the card's pairing secret ──
    def secret_path(self):
        return os.path.join(self.home(), SECRET_FILE)

    def take_secret(self, path):
        """couchmix-dev.secret, the console's user's while developer mode is
        on (written as the user, 0600, nothing followed), and the card's
        copy overwritten and removed. One that isn't a secret is wiped and
        leaves a .bad note saying why; with developer mode off it's removed,
        not taken."""
        try:
            data, more = read_card_file(path, 256)
            if more:
                raise ValueError("too long")
            secret = parse_secret(data)
        except ValueError as e:
            wipe(path)
            with contextlib.suppress(OSError):
                with open(path + ".bad", "w") as f:
                    f.write(f"couchmix-devmode: {CARD_SECRET} wasn't taken: {e}. It was removed.\n")
            raise Failed(f"not a card secret ({e}): wrote {CARD_SECRET}.bad")
        try:
            if not self.status()["on"]:
                self.say(f"developer mode is off: {path} removed, not taken")
                return False
            dest = self.secret_path()

            def put():
                d = os.path.dirname(dest)
                os.makedirs(d, mode=0o700, exist_ok=True)
                tmp = os.path.join(d, f".dev-card-secret.{os.getpid()}")
                with contextlib.suppress(FileNotFoundError):
                    os.remove(tmp)
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                try:
                    with os.fdopen(fd, "w") as f:
                        f.write(secret + "\n")
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp, dest)
                except BaseException:
                    with contextlib.suppress(OSError):
                        os.remove(tmp)
                    raise
                return True
            self.as_user(put)
            self.say(f"the card's pairing secret is {self.user}'s now")
            return True
        finally:
            wipe(path)

    def remove_secret(self):
        """The user's card secret, and couchmix-system's note of when it was
        first seen (.since), gone: as the user, as it was written."""
        dest = self.secret_path()

        def remove():
            for p in (dest, dest + ".since"):
                with contextlib.suppress(FileNotFoundError):
                    os.remove(p)
        with contextlib.suppress(Failed, OSError):
            self.as_user(remove)

    def _default_on(self):
        if os.path.lexists(self.paths.state):
            if os.path.isfile(self.paths.override):
                # The state lives on DATA. Reconcile the newly booted slot's SSH
                # enablement, sudoers, journal group and signed-in keys.
                state = self.state()
                if state.get("turning_off"):
                    self._finish_off_locked(state)
                    return "off"
                if state.get("on"):
                    system = state.get("system") is True
                    return self._on(how="boot", block=False, system=system)
                with contextlib.suppress(FileNotFoundError):
                    os.remove(self.paths.sudoers)
                self.ssh_off()
                for group in EXTRA_GROUPS:
                    if self.user in (self.group_members(group) or ()):
                        self.sh("gpasswd", "-d", self.user, group)
            return "left as it is"
        if self.why_locked():
            return "locked"
        return self._on(how="default", block=False)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in ("on", "off", "boot", "status"):
        print("usage: couchmix-devmode on|off|boot|status", file=sys.stderr)
        return 2
    verb = argv[0]
    h = Helper()
    if verb == "status":
        print(json.dumps(h.status(), indent=1, sort_keys=True))
        return 0
    if os.geteuid() != 0:
        print("couchmix-devmode: only root runs this (couchmix-system starts it through systemd)", file=sys.stderr)
        return 2
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        getattr(h, verb)()
    except Refused as e:
        h.say(f"refused: {e}")
        return 3
    except (Failed, OSError, subprocess.TimeoutExpired) as e:
        h.say(f"{verb} failed: {e}")
        if verb == "on":
            with contextlib.suppress(Exception), h.locked():
                s = h.state()
                s["error"] = str(e)[:300]
                h.save(s)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
