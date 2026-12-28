#!/usr/bin/env python3
"""Checks a built image's filesystems, mounted read-only (image/check-rootfs.sh
mounts them in Docker and runs this there). Standard library only.

  check_rootfs.py --root R --boot B [--card C] --repo REPO [--records DIR] [--git-files FILE]

C is the removable-media FAT partition containing couchmix-boot.txt.

Each check reports its result. A failed check exits with status 1.
"""

import argparse
import csv
import glob
import json
import os
import re
import runpy
import stat
import struct
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apt_policy import MESA, USERSPACE, debian_candidate, vendor_pins, vendor_policy
from board_matrix import profiles as load_boards
from bsp import mirror_url


USER = "couchmix"
UID = GID = 1000
HOME = f"/home/{USER}"
# couchmix-lsto's security.capability: VFS_CAP_REVISION_2, effective,
# permitted cap_net_raw (console/setup/steps/devices.sh).
LSTO_CAP = struct.pack("<5I", 0x02000001, 1 << 13, 0, 0, 0)
SEEDS = ("user-data", "meta-data", "network-config", "firstrun.sh", "userconf", "userconf.txt",
         "ssh", "ssh.txt", "wpa_supplicant.conf", "custom.toml",
         "armbian_first_run.txt", "armbian_first_run.txt.template")
USER_UNITS = ("couchmix.target", "couchmix-supervisor.service", "couchmix-input.service",
              "couchmix-bt.service", "couchmix-launcher.service", "couchmix-system.service",
              "couchmix-reporter.service", "couchmix-reboot@.service")
UDEV_RULES = ("60-couchmix-uinput.rules", "61-couchmix-pad-touchpad.rules", "62-couchmix-pad-leds.rules",
              "63-couchmix-switch-hidraw.rules", "64-couchmix-aic8800-usb.rules", "66-couchmix-bt-avrcp.rules",
              "71-couchmix-pads.rules", "72-couchmix-hidraw.rules")
# The narrow root helpers (system/devmode, system/root): (installed, source
# in the repo, mode). Root's own copies, outside the user's code.
HELPERS = [
    ("/usr/local/libexec/couchmix-devmode", "system/couchmix_system/devhelper.py", 0o755),
    ("/etc/systemd/system/couchmix-devmode@.service", "system/devmode/couchmix-devmode@.service", 0o644),
    ("/etc/systemd/system/couchmix-devmode-boot.service", "system/devmode/couchmix-devmode-boot.service", 0o644),
    ("/usr/local/libexec/couchmix-wifi-country", "system/root/couchmix-wifi-country", 0o755),
    ("/etc/systemd/system/couchmix-wifi-country@.service", "system/root/couchmix-wifi-country@.service", 0o644),
]
POLKIT_RULES = {
    "50-couchmix-network.rules": None,
    "50-couchmix-devmode.rules": "system/devmode/50-couchmix-devmode.rules.in",
    "50-couchmix-wifi-country.rules": "system/root/50-couchmix-wifi-country.rules.in",
    "50-couchmix-timedate.rules": None,
}
# What developer mode's helper takes from the card's boot partition at boot
# (system/couchmix_system/devhelper.py), each a trigger for its boot unit.
CARD_FILES = ("couchmix-dev.pub", "couchmix-system-dev", "couchmix-dev.secret", "couchmix-wifi.json")
CARD_DIRS = ("/boot/firmware", "/boot/couchmix-card")
results = []


def check(name, ok, detail=""):
    status = "PASS" if ok else "FAIL"
    results.append(status)
    print(f"{status:4} {name}" + (f": {detail}" if detail else ""), flush=True)


class Image:
    def __init__(self, root, boot, card=None):
        self.root = root
        self.boot = boot
        self.card = card or boot

    def code(self, name):
        return f"/opt/couchmix/{name}"

    def native(self, name):
        return f"/opt/couchmix/lib/{name}"


    def p(self, path):
        return os.path.join(self.root, path.lstrip("/"))

    def exists(self, path):
        return os.path.lexists(self.p(path))

    def read(self, path, default=None):
        try:
            with open(self.p(path), errors="replace") as f:
                return f.read()
        except OSError:
            if default is None:
                raise
            return default

    def link(self, path):
        try:
            return os.readlink(self.p(path))
        except OSError:
            return None

    def wanted(self, unit):
        """Every *.wants and *.requires symlink to unit in /etc/systemd/system."""
        return [os.path.relpath(f, self.p("/etc/systemd/system"))
                for f in glob.glob(self.p("/etc/systemd/system/*.wants/" + unit))
                + glob.glob(self.p("/etc/systemd/system/*.requires/" + unit))]

    def run(self, *argv):
        """A command inside the image (chroot, read-only)."""
        return subprocess.run(["chroot", self.root, *argv], capture_output=True, text=True)


def shell_array(text, name, seen=()):
    if name in seen:
        raise SystemExit(f"recursive array {name} in console/setup/steps/packages.sh")
    # A comment may hold a ")": it doesn't end the array.
    m = re.search(rf"^{name}=\(((?:#[^\n]*|[^)#])*)\)", text, re.M)
    if not m:
        raise SystemExit(f"no {name} in console/setup/steps/packages.sh")
    words = []
    for line in m.group(1).splitlines():
        for word in line.split("#", 1)[0].split():
            ref = re.fullmatch(r'"\$\{(\w+)\[@\]\}"', word)
            if ref:
                words += shell_array(text, ref.group(1), seen + (name,))
            else:
                words.append(word)
    return words


def dpkg_status(img):
    """{package: version} of what's installed in the image."""
    out, pkg, ver, ok = {}, None, None, False
    for line in img.read("/var/lib/dpkg/status").splitlines() + [""]:
        if not line:
            if pkg and ok:
                out[pkg] = ver
            pkg, ver, ok = None, None, False
        elif line.startswith("Package: "):
            pkg = line.split(": ", 1)[1]
        elif line.startswith("Version: "):
            ver = line.split(": ", 1)[1]
        elif line.startswith("Status: "):
            ok = line.endswith(" installed")
    return out


def check_user(img):
    passwd = {l.split(":")[0]: l.split(":") for l in img.read("/etc/passwd").splitlines() if l}
    shadow = {l.split(":")[0]: l.split(":") for l in img.read("/etc/shadow").splitlines() if l}
    groups = [l.split(":") for l in img.read("/etc/group").splitlines() if l]
    u = passwd.get(USER)
    check("the console's user", u is not None and u[2] == str(UID) and u[5] == HOME and u[6] == "/bin/bash",
          ":".join(u) if u else "missing")
    check("no placeholder user pi", "pi" not in passwd)
    pw = shadow.get(USER, ["", ""])[1]
    check("no password (locked)", pw.startswith("!") or pw.startswith("*"), f"shadow field {pw[:2]!r}...")
    rpw = shadow.get("root", ["", ""])[1]
    check("root has no password (locked)", rpw.startswith("!") or rpw.startswith("*"), f"shadow field {rpw[:2]!r}...")
    member = sorted(g[0] for g in groups if USER in g[3].split(","))
    check("not in group sudo", "sudo" not in member, ", ".join(member))
    check("not in group adm", "adm" not in member)
    for g in ("input", "video", "render", "audio", "netdev"):
        check(f"in group {g}", g in member)
    sudoers = [("/etc/sudoers", img.read("/etc/sudoers"))]
    for f in sorted(glob.glob(img.p("/etc/sudoers.d/*"))):
        with open(f) as fh:
            sudoers.append(("/etc/sudoers.d/" + os.path.basename(f), fh.read()))
    rules = []
    for path, text in sudoers:
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith("#") or s.startswith("Defaults") or s.startswith("@include") \
                    or s.startswith("#include"):
                continue
            rules.append(f"{path}: {s}")
    who = re.compile(rf"(^|[\s,:]){USER}\b|%{USER}\b|^ALL\s")
    mine = [r for r in rules if who.search(r.split(": ", 1)[1])]
    check("no sudoers rule for the user", not mine, "; ".join(mine) or f"rules: {'; '.join(rules)}")
    check("no authorized SSH keys", not img.exists(f"{HOME}/.ssh/authorized_keys"))
    check("hostname couchmix", img.read("/etc/hostname").strip() == "couchmix", img.read("/etc/hostname").strip())


def image_board(img):
    release = img.read("/etc/couchmix-release", "")
    m = re.search(r"^BOARD=(\S+)$", release, re.M)
    if not m:
        raise SystemExit("FAIL /etc/couchmix-release names no BOARD")
    return m.group(1)


def image_family(img):
    release = img.read("/etc/couchmix-release", "")
    m = re.search(r"^BOARD_FAMILY=(\S+)$", release, re.M)
    if not m:
        raise SystemExit("FAIL /etc/couchmix-release names no BOARD_FAMILY")
    return m.group(1)


def check_units(img):
    check("default target multi-user", (img.link("/etc/systemd/system/default.target") or "").endswith(
        "multi-user.target"), img.link("/etc/systemd/system/default.target") or "none")
    check("getty@tty1 enabled", bool(img.wanted("getty@tty1.service")), ", ".join(img.wanted("getty@tty1.service")))
    auto = img.read("/etc/systemd/system/getty@tty1.service.d/autologin.conf", "")
    check("autologin as the user on tty1", f"--autologin {USER} " in auto, auto.strip().replace("\n", " | "))
    hush = re.findall(r"^HUSHLOGIN_FILE[ \t]+(\S+)", img.read("/etc/login.defs", ""), re.M)
    check("silent login for the console user in the OS slot",
          hush == ["/etc/hushlogins"] and img.read("/etc/hushlogins", "").splitlines() == [USER])
    bad_dropins = []
    tty1_exec = None
    merged_dropins = {}
    for d in ("/usr/lib/systemd/system/getty@.service.d", "/usr/lib/systemd/system/getty@tty1.service.d",
              "/etc/systemd/system/getty@.service.d", "/etc/systemd/system/getty@tty1.service.d"):
        for f in sorted(glob.glob(img.p(d + "/*.conf"))):
            merged_dropins[os.path.basename(f)] = d + "/" + os.path.basename(f)
    for name in sorted(merged_dropins):
        rel = merged_dropins[name]
        txt = img.read(rel, "")
        if "--autologin root" in txt:
            bad_dropins.append(rel)
        for line in txt.splitlines():
            if line.startswith("ExecStart=") and line != "ExecStart=":
                tty1_exec = f"{rel}: {line}"
    for f in sorted(glob.glob(img.p("/etc/systemd/system/serial-getty@.service.d/*.conf"))):
        rel = "/etc/systemd/system/serial-getty@.service.d/" + os.path.basename(f)
        if "--autologin root" in img.read(rel, ""):
            bad_dropins.append(rel)
    check("no root autologin drop-ins", not bad_dropins, ", ".join(bad_dropins))
    check("effective tty1 ExecStart silently autologins as the user",
          tty1_exec is not None and f"--autologin {USER} " in tty1_exec
          and {"--skip-login", "--noissue", "--nonewline"} <= set(tty1_exec.split()), tty1_exec or "none")
    fb = img.wanted("couchmix-firstboot.service")
    check("couchmix-firstboot enabled", fb == ["multi-user.target.wants/couchmix-firstboot.service"], ", ".join(fb))
    unit = img.read("/etc/systemd/system/couchmix-firstboot.service", "")
    check("couchmix-firstboot runs for the user", f"/usr/local/libexec/couchmix-firstboot {USER}\n" in unit)
    fbs = img.p("/usr/local/libexec/couchmix-firstboot")
    check("couchmix-firstboot root's", os.path.exists(fbs) and os.stat(fbs).st_uid == 0
          and stat.S_IMODE(os.stat(fbs).st_mode) == 0o755)
    for u in ("ssh.service", "sshd.service", "ssh.socket"):
        check(f"{u} not enabled", not img.wanted(u), ", ".join(img.wanted(u)))
    for unit in ("sshswitch.service", "userconfig.service", "armbian-firstrun.service"):
        check(f"{unit} absent from Debian image", not img.exists("/usr/lib/systemd/system/" + unit)
              and not img.wanted(unit))
    check("cloud-init off", img.exists("/etc/cloud/cloud-init.disabled")
          or (not img.exists("/etc/cloud") and not img.wanted("cloud-init.service")))
    preset = img.read("/etc/systemd/system-preset/00-couchmix.preset", "")
    check("the first boot enables nothing by preset", "disable *" in preset.splitlines(),
          "no 00-couchmix.preset" if not preset else "")
    for u in ("NetworkManager.service", "bluetooth.service", "avahi-daemon.service"):
        check(f"{u} enabled", bool(img.wanted(u)))
    check_devmode_boot(img)
    for u in ("couchmix-devmode@.service", "couchmix-wifi-country@.service"):
        check(f"{u} not enabled (started through polkit only)", not img.wanted(u.replace("@", "@*")))


def check_devmode_boot(img):
    """The image ships developer mode off and clean (check_session):
    couchmix-devmode-boot turns it on at the console's first boot, when
    there's no state yet, after the SSH host keys are made."""
    dm = img.wanted("couchmix-devmode-boot.service")
    check("couchmix-devmode-boot enabled (developer mode on at the first boot, or a key on the boot partition)",
          dm == ["multi-user.target.wants/couchmix-devmode-boot.service"], ", ".join(dm))
    unit = img.read("/etc/systemd/system/couchmix-devmode-boot.service", "")
    conds = sorted(ln for ln in unit.splitlines() if ln.startswith("ConditionPathExists="))
    want = sorted([f"ConditionPathExists=|{d}/{f}" for f in CARD_FILES for d in CARD_DIRS]
                  + ["ConditionPathExists=|!/var/lib/couchmix-devmode/state.json"])
    check("couchmix-devmode-boot runs with no developer mode state (on by default) or a file on the card",
          conds == want, " | ".join(conds))
    after = next((ln.split("=", 1)[1].split() for ln in unit.splitlines() if ln.startswith("After=")), [])
    check("couchmix-devmode-boot after the SSH host keys are made",
          {"regenerate_ssh_host_keys.service", "couchmix-firstboot.service"} <= set(after), " ".join(after))
    before = [w for ln in unit.splitlines() if ln.startswith("Before=") for w in ln.split("=", 1)[1].split()]
    check("couchmix-devmode-boot before NetworkManager (the card's Wi-Fi network) and ssh",
          {"NetworkManager.service", "ssh.service"} <= set(before), " ".join(before))


def check_boot_marker(img):
    """couchmix-boot.txt on the boot partition (the card's, img.card): what
    the dev kit's prepare-card finds a Couchmix card by. Its first line,
    exactly; no card file of developer mode's left there by the build."""
    try:
        with open(os.path.join(img.card, "couchmix-boot.txt"), encoding="utf-8") as f:
            first = f.readline()
    except OSError as e:
        first = f"({e.strerror})"
    check("couchmix-boot.txt on the boot partition, its first line the marker", first == "couchmix-boot 1\n",
          repr(first))
    left = [f for f in CARD_FILES if os.path.lexists(os.path.join(img.card, f))]
    check("no card files of developer mode's on the boot partition", not left, ", ".join(left))


def check_card_mount(img):
    lines = [ln.split() for ln in img.read("/etc/fstab", "").splitlines()
             if ln.strip() and not ln.lstrip().startswith("#")]
    mine = [f for f in lines if len(f) >= 4 and f[1] == "/boot/couchmix-card"]
    opts = mine[0][3].split(",") if len(mine) == 1 else []
    check("persistent DATA mount", any(f[:3] == ["PARTLABEL=DATA", "/data", "ext4"] for f in lines))
    check("fstab: the card's partition at /boot/couchmix-card",
          len(mine) == 1 and mine[0][0] == "PARTLABEL=COUCHMIX" and mine[0][2] == "vfat" and "umask=0077" in opts,
          " | ".join(" ".join(f) for f in mine) or "none")
    check("/boot/couchmix-card there to mount it on", os.path.isdir(img.p("/boot/couchmix-card")))


def check_devmode_off(img):
    """Shipped off and clean: the console turns developer mode on at its
    first boot (couchmix-devmode-boot, for want of a state), never the
    image. A state here would keep it off on every console made from it."""
    check("developer mode off: no setup.sh mark", not img.exists("/etc/couchmix/devmode-setup-sh"))
    check("developer mode off: no state (on at the first boot)", not img.exists("/var/lib/couchmix-devmode/state.json"))
    check("developer mode off: no sudo rule, no sshd drop-in", not img.exists("/etc/sudoers.d/couchmix-dev")
          and not img.exists("/etc/ssh/sshd_config.d/00-couchmix-dev.conf"))


def check_session(img, repo):
    units = "/opt/couchmix/units"
    for u in USER_UNITS:
        check(f"user unit {u}", img.exists(f"{units}/{u}"))
        check(f"system-installed user unit {u}", img.link(f"/usr/lib/systemd/user/{u}") == f"{units}/{u}")
    with open(os.path.join(repo, "launcher/systemd/couchmix-launcher.service")) as f:
        check("the Qt launcher's unit", img.read(f"{units}/couchmix-launcher.service", "") == f.read().replace("%h/couchmix-launcher", img.code("launcher")))
    with open(os.path.join(repo, "console/setup/systemd/couchmix-supervisor.service")) as f:
        check("the library supervisor's unit", img.read(f"{units}/couchmix-supervisor.service", "") ==
              f.read().replace("%h/couchmix-console", img.code("console")))
    for f in ("rc.xml", "autostart", "environment"):
        with open(os.path.join(repo, "console/setup/labwc", f)) as fh:
            check(f"labwc {f}", img.read(f"/etc/xdg/labwc/{f}", "") == fh.read())
    cursors = "/usr/share/icons/couchmix-blank/cursors"
    check("labwc uses the transparent cursor theme",
          "XCURSOR_THEME=couchmix-blank" in img.read("/etc/xdg/labwc/environment", "").splitlines()
          and all(img.link(f"{cursors}/{name}") == "blank" for name in ("default", "left_ptr", "grab", "wait")))
    check_root_files(img, repo, [(f"{cursors}/blank", None, 0o644)])
    check("labwc on the autologin tty", "couchmix-labwc" in img.read("/etc/profile.d/couchmix-session.sh", ""))
    with open(os.path.join(repo, "console/setup/boot/getty-tty1.conf")) as f:
        check("getty@tty1 drop-in", img.read("/etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf", "")
              == f.read())
    ours = img.read("/etc/systemd/system/systemd-user-sessions.service", "")
    check("systemd-user-sessions without network.target", ours.startswith("# Made by the Couchmix image builder")
          and "network.target" not in ours.split("\n", 1)[-1])
    check("no reboot-dry-run file: a crash-looping launcher reboots the console",
          not img.exists(f"{HOME}/.config/couchmix/reboot-dry-run"))
    with open(os.path.join(repo, "console/setup/systemd/couchmix-reboot@.service")) as f:
        reboot = f.read()
    check("couchmix-reboot@ as in the repo: systemctl reboot unless the dry-run file is there",
          img.read(f"{units}/couchmix-reboot@.service", "") == reboot and "systemctl reboot" in reboot
          and "reboot-dry-run" in reboot)
    for u in ("couchmix-launcher.service", "couchmix-supervisor.service"):
        text = img.read(f"{units}/{u}", "")
        check(f"{u}: local core files disabled", "LimitCORE=0" in text.splitlines())
        check(f"{u}: the reboot when restarting stops working", "OnFailure=couchmix-reboot@%n.service" in text
              and "RestartMode=direct" in text and "StartLimitBurst=" in text)
    marker = img.p(f"{HOME}/couchmix/first-setup")
    check("first-time setup marker", os.path.exists(marker) and os.stat(marker).st_uid == UID)
    # The time zone: the base OS's until it's
    # looked up, once the console is online, while this marker is there.
    marker = img.p(f"{HOME}/couchmix/time-zone-auto")
    check("the time zone's never-chosen marker, the user's", os.path.isfile(marker)
          and os.stat(marker).st_uid == UID)
    zone = img.link("/etc/localtime") or ""
    check("factory time zone", "/zoneinfo/" in zone, zone)


def check_itch(img, repo):
    home = Path(img.p(f"{HOME}/couchmix"))
    vault = home / ".itch-credentials"
    check("empty owner-only itch credential directory",
          not vault.is_symlink() and vault.is_dir() and not any(vault.iterdir()) and
          stat.S_IMODE(vault.stat().st_mode) == 0o700 and vault.stat().st_uid == UID and vault.stat().st_gid == GID)
    check("no account database or paired profiles in factory state",
          not os.path.lexists(home / "meta/library.sqlite3"))
    config = "console/supervisor/itch_config.py"
    check("itch device authorization settings match the image source",
          img.read(f"/opt/couchmix/{config}", "") == Path(repo, config).read_text())
    check("itch account and purchase dialog installed", img.exists(f"{img.code('launcher')}/qml/ItchDialog.qml"))
    r = img.run("python3", "-I", "-B", "-c",
                f"import sys; sys.path[:0] = ['{img.code('console')}', '{img.code('launcher')}']; "
                "import hashlib, secrets, base64, zipfile, re; "
                "from library import itch_catalog, itch_directory, itch_player, itch_store, itch_package; "
                "from supervisor import itch_service, itch_config, itch_credentials; "
                "from couchmix_launcher import itch_ui; "
                "assert itch_config.REDIRECT_URI == 'urn:itchio:poll'; "
                "assert itch_config.SCOPES == 'profile:me profile:owned game:view:uploads'; "
                "assert isinstance(itch_config.CLIENT_ID, str) and re.fullmatch('[!-~]{0,256}', itch_config.CLIENT_ID); "
                "assert type(itch_config.BUY_INSTALL) is bool; "
                "assert not itch_config.BUY_INSTALL or itch_config.CLIENT_ID")
    check("itch discovery, pairing and installer load without network or extra runtimes",
          r.returncode == 0, r.stderr.strip()[-300:])


def check_code(img):
    r = img.run("python3", "-I", "-B", "-c",
                f"import sys; sys.path.insert(0, '{img.code('console')}'); "
                "from reporter import config, service; "
                "assert config.REPORT_URL == 'https://couchmix.gg/report/'; "
                "assert config.WEB_DSN == ''; "
                "assert config.CONSOLE_DSN == '' or config.parse_dsn(config.CONSOLE_DSN)")
    check("reporter and public destinations", r.returncode == 0, r.stderr.strip()[-300:])
    revs = {}
    for d in ("couchmix-console", "couchmix-launcher", "couchmix-system"):
        revs[d] = img.read(f"{img.code(d.removeprefix('couchmix-'))}/REVISION", "").strip()
    check("code revisions", len(set(revs.values())) == 1 and "" not in revs.values(),
          ", ".join(f"{k} {v}" for k, v in revs.items()))
    release = img.read("/etc/couchmix-release", "")
    check("/etc/couchmix-release", f"REVISION={revs['couchmix-console']}\n" in release,
          release.replace("\n", " | ").strip())
    not_users, caches = [], []
    for top in (HOME,):
        for dirpath, dirnames, filenames in os.walk(img.p(top)):
            for n in dirnames + filenames:
                full = os.path.join(dirpath, n)
                if os.lstat(full).st_uid != UID:
                    not_users.append(os.path.relpath(full, img.root))
                if n in ("__pycache__", ".cache"):
                    caches.append(os.path.relpath(full, img.root))
    check("everything in the home is the user's", not not_users, ", ".join(not_users[:10]))
    check("no caches in the home", not caches, ", ".join(caches[:10]))
    for source in ("dev", "github", "itch"):
        directory = img.p(f"{HOME}/couchmix/{source}")
        check(f"empty {source} game directory", not os.path.islink(directory) and os.path.isdir(directory)
              and not os.listdir(directory))
    check("development diagnostics excluded", not img.exists(f"{img.code('console')}/carts"))
    r = img.run("python3", "-B", "-c",
                "import sqlite3, ssl, tarfile, zipfile, zlib; "
                "assert ssl.create_default_context().get_ca_certs(); "
                "sqlite3.connect(':memory:').execute('SELECT 1')")
    check("GitHub release HTTPS, SQLite cache and unpacking libraries", r.returncode == 0, r.stderr.strip())
    check("Git absent from the console image", not img.exists("/usr/bin/git"))
    r = img.run("python3", "-B", f"{img.code('console')}/supervisor/couchmix_supervisor.py", "--help")
    check("the installed supervisor imports and accepts --home",
          r.returncode == 0 and "--home" in r.stdout, r.stderr.strip())
    r = img.run("/usr/bin/env", "-i", "/usr/bin/python3", "-I", "-B", "-c",
                f"import os, runpy; os.chdir('{HOME}'); runpy.run_path('couchmix-console/supervisor/dev_agent.py')")
    check("the game development SSH command loads from the console user's home", r.returncode == 0, r.stderr.strip())
    for helper in ("couchmix-shim.so", "couchmix-wlproxy", "couchmix-audio-fader", "couchmix-hw-bench",
                   "libVkLayer_couchmix_vram.so"):
        path = img.native(helper)
        check(f"{helper} installed", os.path.isfile(img.p(path)) and os.stat(img.p(path)).st_uid == 0)
        r = img.run("ldd", path)
        check(f"{helper} has its libraries", r.returncode == 0 and "not found" not in r.stdout, r.stderr.strip())
    layer_path = img.native("VkLayer_couchmix_vram.json")
    check("Vulkan implicit layer manifest installed", img.exists(layer_path))
    multiarch = {"amd64": "x86_64-linux-gnu", "arm64": "aarch64-linux-gnu"}[
        json.loads(img.read("/etc/couchmix/device.json"))["arch"]]
    for lib in ("libSDL2-2.0.so.0", "libSDL3.so.0", "libEGL.so.1", "libGLESv2.so.2", "libvulkan.so.1",
                "libopenal.so.1", "libSDL2_mixer-2.0.so.0", "libSDL2_image-2.0.so.0", "libSDL2_ttf-2.0.so.0"):
        check(f"the couchmix-1 runtime's {lib}", bool(glob.glob(img.p(f"/usr/lib/{multiarch}/{lib}"))))
    r = img.run("sh", "-c", "command -v bwrap && python3 -c 'import seccomp'")
    check("the jail's bwrap and python3-seccomp", r.returncode == 0, r.stderr.strip()[-200:])
    check("addr2line, for local games' crash backtraces", os.path.exists(img.p("/usr/bin/addr2line")))
    lsto = img.p("/usr/local/libexec/couchmix-lsto")
    try:
        st = os.stat(lsto)
        cap = os.getxattr(lsto, "security.capability")
        check("couchmix-lsto root:<user's group> 0750", st.st_uid == 0 and st.st_gid == UID
              and stat.S_IMODE(st.st_mode) == 0o750, f"{st.st_uid}:{st.st_gid} {oct(stat.S_IMODE(st.st_mode))}")
        check("couchmix-lsto has cap_net_raw, and only it", cap == LSTO_CAP, cap.hex())
    except OSError as e:
        check("couchmix-lsto", False, str(e))
    r = img.run("python3", "-c", "from PySide6 import QtCore, QtQuick, QtNetwork; import evdev, dbus_fast; "
                "print('PySide6 on Qt', QtCore.qVersion())")
    check("the launcher's and services' Python modules import", r.returncode == 0,
          (r.stdout.strip().splitlines() or [""])[-1] + r.stderr.strip()[-300:])
    r = img.run("python3", "-c", f"import sys; sys.path.insert(0, '{img.code('system')}'); "
                "import couchmix_system.service, couchmix_system.devmode, couchmix_system.wificountry, "
                "couchmix_system.mdns")
    check("couchmix-system imports, developer mode's and the Wi-Fi country's parts too", r.returncode == 0,
          r.stderr.strip()[-300:])


def check_quiet_boot(name, args, family):
    required = {"quiet", "loglevel=3", "logo.nologo", "vt.global_cursor_default=0", "fbcon=nodefer",
                "systemd.show_status=auto", "rd.udev.log_level=3", "udev.log_level=3"}
    # Armbian builds its own serial console argument outside extraargs.
    consoles = {"rk3588": [], "debian-amd64": ["console=ttyS0,115200n8", "console=tty3"]}
    check(f"{name} keeps tty1 clear for labwc",
          required <= set(args) and [w for w in args if w.startswith("console=")] == consoles.get(family, ["console=tty3"]),
          " ".join(args))


def check_system(img, repo, family):
    for r in UDEV_RULES:
        if r == "64-couchmix-aic8800-usb.rules" and image_board(img) != "rock5c":
            continue
        check(f"udev {r}", img.exists(f"/etc/udev/rules.d/{r}"))
    check_root_files(img, repo, [
        (f"/etc/udev/rules.d/{rule}", f"console/setup/udev/{rule}", 0o644)
        for rule in ("63-couchmix-switch-hidraw.rules", "66-couchmix-bt-avrcp.rules",
                     "71-couchmix-pads.rules", "72-couchmix-hidraw.rules")
    ])
    disabled = "/etc/wireplumber/wireplumber.conf.d/51-couchmix-bt-disabled.conf"
    if json.loads(img.read("/etc/couchmix/device.json"))["audio"]["bluetooth"]:
        check("Bluetooth playback enabled", not img.exists(disabled))
    else:
        check_root_files(img, repo, [(disabled, "console/setup/wireplumber/51-couchmix-bt-disabled.conf", 0o644)])
    for audio_path, audio_src, label in (
        ("/etc/wireplumber/wireplumber.conf.d/50-couchmix-bt-audio.conf",
         "console/setup/wireplumber/50-couchmix-bt-audio.conf", "Bluetooth A2DP playback only"),
        ("/etc/wireplumber/wireplumber.conf.d/50-couchmix-no-capture.conf",
         "console/setup/wireplumber/50-couchmix-no-capture.conf",
         "WirePlumber capture disabled (50-couchmix-no-capture.conf, root's 0644)"),
        ("/etc/pipewire/pipewire.conf.d/50-couchmix-game-bus.conf",
         "console/setup/pipewire/50-couchmix-game-bus.conf", "dedicated game playback bus"),
        ("/etc/pipewire/pipewire-pulse.conf.d/50-couchmix-no-record.conf",
         "console/setup/pipewire/50-couchmix-no-record.conf",
         "pipewire-pulse record streams and module loading blocked (50-couchmix-no-record.conf, root's 0644)"),
    ):
        try:
            st = os.stat(img.p(audio_path))
            with open(os.path.join(repo, audio_src), "rb") as f:
                audio_same = f.read() == open(img.p(audio_path), "rb").read()
            check(label, st.st_uid == 0 and st.st_gid == 0 and stat.S_IMODE(st.st_mode) == 0o644 and audio_same,
                  f"{st.st_uid}:{st.st_gid} {oct(stat.S_IMODE(st.st_mode))}{'' if audio_same else ', differs'}")
        except OSError as e:
            check(label, False, str(e))
    gid = {l.split(":")[0]: int(l.split(":")[2]) for l in img.read("/etc/group").splitlines() if l}
    rules = dict(POLKIT_RULES)
    if family == "debian-amd64":
        rules["50-couchmix-install.rules"] = "system/root/50-couchmix-install.rules.in"
    rules["50-couchmix-updates.rules"] = "system/updater/50-couchmix-updates.rules"
    for name, src in rules.items():
        rule = f"/etc/polkit-1/rules.d/{name}"
        try:
            st = os.stat(img.p(rule))
            text = img.read(rule)
            same = src is None or text == open(os.path.join(repo, src)).read().replace("@USER@", USER)
            check(f"polkit {name} root:polkitd 0640, for the user", st.st_uid == 0 and st.st_gid == gid.get("polkitd")
                  and stat.S_IMODE(st.st_mode) == 0o640 and f'subject.user == "{USER}"' in text and same)
        except OSError as e:
            check(f"polkit {name}", False, str(e))
    for path, src, mode in HELPERS:
        try:
            st = os.stat(img.p(path))
            with open(os.path.join(repo, src), "rb") as f:
                same = f.read() == open(img.p(path), "rb").read()
            check(f"{path} root's {oct(mode)}, as in {src}", st.st_uid == 0 and st.st_gid == 0
                  and stat.S_IMODE(st.st_mode) == mode and same,
                  f"{st.st_uid}:{st.st_gid} {oct(stat.S_IMODE(st.st_mode))}{'' if same else ', differs'}")
        except OSError as e:
            check(path, False, str(e))
    rule = img.read("/etc/polkit-1/rules.d/50-couchmix-timedate.rules", "")
    actions = sorted(set(re.findall(r'"(org\.freedesktop\.[\w.-]+)"', rule)))
    check("polkit 50-couchmix-timedate.rules: the time zone only",
          actions == ["org.freedesktop.timedate1.set-timezone"] and "polkit.Result.YES" in rule, ", ".join(actions))
    conf = img.read("/etc/couchmix/devmode.conf", "")
    check("developer mode's user", f"\nuser={USER}\n" in "\n" + conf, conf.strip().replace("\n", " | "))
    check_devmode_off(img)
    rfkill = {os.path.basename(f): open(f).read().strip() for f in glob.glob(img.p("/var/lib/systemd/rfkill/*"))}
    wlan = {k: v for k, v in rfkill.items() if k.endswith(":wlan")}
    check("Wi-Fi not unblocked by a saved state (the country's helper does it)", all(v != "0" for v in wlan.values()),
          ", ".join(f"{k}={v}" for k, v in wlan.items()))
    bt_blocked = {k: v for k, v in rfkill.items() if k.endswith(":bluetooth") and v != "0"}
    check("Bluetooth not blocked by a saved rfkill state", not bt_blocked, repr(bt_blocked))
    check("Wi-Fi power saving off", "wifi.powersave = 2" in img.read(
        "/etc/NetworkManager/conf.d/50-couchmix-wifi-powersave.conf", ""))
    check("watchdog", "RuntimeWatchdogSec=15s" in img.read("/etc/systemd/system.conf.d/couchmix-watchdog.conf", ""))
    conns = os.listdir(img.p("/etc/NetworkManager/system-connections"))
    check("no NetworkManager connections", not conns, ", ".join(conns))
    # NetworkManager here keeps what it joins as netplan files (90-NM-*).
    netplan = sorted(glob.glob(img.p("/etc/netplan/*")))
    nets = [os.path.basename(f) for f in netplan if "NM-" in os.path.basename(f)
            or re.search(r"\b(wifis|access-points|password|auth)\b", open(f, errors="replace").read())]
    check("no netplan networks (NetworkManager's 90-NM-*)", not nets,
          ", ".join(nets) or f"/etc/netplan: {', '.join(os.path.basename(f) for f in netplan) or 'empty'}")
    bt = os.listdir(img.p("/var/lib/bluetooth")) if os.path.isdir(img.p("/var/lib/bluetooth")) else []
    check("no Bluetooth adapters or pairings", not bt, ", ".join(bt))
    check("no NetworkManager secret key", not img.exists("/var/lib/NetworkManager/secret_key"))
    wpa = [f for f in glob.glob(img.p("/etc/wpa_supplicant/*.conf")) if "network={" in open(f).read()]
    check("no wpa_supplicant networks", not wpa, ", ".join(wpa))
    state = img.read("/var/lib/NetworkManager/NetworkManager.state", "")
    check("Wi-Fi radio on (world regulatory domain)", "WirelessEnabled=true" in state, state.strip().replace("\n", " | "))
    if family == "rpi":
        cmdline = open(os.path.join(img.boot, "cmdline.txt")).read().split()
        check_quiet_boot("cmdline.txt", cmdline, family)
        for want in ("cgroup_enable=memory", "video=HDMI-A-1:1920x1080@60", "root=PARTLABEL=ROOT_A"):
            check(f"cmdline.txt {want}", want in cmdline)
        check("Pi initially mounts ext4 read-only for root fsck", "ro" in cmdline and "rw" not in cmdline
              and "rootfstype=ext4" in cmdline)
        check("cmdline.txt: no Wi-Fi country, no systemd.run", not any(
            w.startswith("cfg80211.ieee80211_regdom=") or w.startswith("systemd.run") for w in cmdline),
            " ".join(cmdline))
    elif family == "rk3588":
        armbian_path = os.path.join(img.boot, "armbianEnv.txt")
        if os.path.exists(armbian_path):
            kv = dict(l.split("=", 1) for l in open(armbian_path).read().splitlines()
                      if "=" in l and not l.lstrip().startswith("#"))
            extra = kv.get("extraargs", "").split()
            overlays = kv.get("overlays", "").split()
            user_overlays = kv.get("user_overlays", "").split()
            check_quiet_boot("armbianEnv.txt extraargs", extra, family)
            for want in ("cgroup_enable=memory", "video=HDMI-A-1:1920x1080@60"):
                check(f"armbianEnv.txt extraargs {want}", want in extra, kv.get("extraargs", ""))
            check("armbianEnv.txt: panthor-gpu overlay enabled",
                  "panthor-gpu" in overlays and kv.get("overlay_prefix") == "rockchip-rk3588",
                  f"overlay_prefix={kv.get('overlay_prefix')} overlays={kv.get('overlays')}")
            board = image_board(img)
            dtb = {"rock5c": "rk3588s-rock-5c", "opi5b": "rk3588s-orangepi-5b"}[board]
            check("board device tree selected and installed", kv.get("fdtfile") == f"rockchip/{dtb}.dtb"
                  and img.run("test", "-s", f"/boot/dtb/rockchip/{dtb}.dtb").returncode == 0)
            for overlay in ("couchmix-watchdog", "couchmix-no-hdmi-cec"):
                check(f"{overlay} overlay enabled and installed", overlay in user_overlays
                      and Path(img.boot, "overlay-user", overlay + ".dtbo").is_file())
            check("armbianEnv.txt: quiet serial console", kv.get("verbosity") == "1" and kv.get("console") == "serial"
                  and kv.get("serialcon") == "ttyFIQ0" and kv.get("bootlogo") == "false",
                  f"verbosity={kv.get('verbosity')} console={kv.get('console')} "
                  f"serialcon={kv.get('serialcon')} bootlogo={kv.get('bootlogo')}")
            check("armbianEnv.txt: no Wi-Fi country",
                  not any(w.startswith("cfg80211.ieee80211_regdom=") for w in extra), kv.get("extraargs", ""))
        else:
            check("RK3588 boot configuration (armbianEnv.txt)", False, f"none in {img.boot}")
    else:
        slot = img.read("/boot/couchmix-slot.cfg", "")
        check_quiet_boot("GRUB slot", slot.partition("\n")[0].split(), family)
        if family == "debian-amd64":
            live = Path(img.card, "EFI/BOOT/grub.cfg").read_text()
            check_quiet_boot("GRUB live USB", next((line.split() for line in live.splitlines()
                                                   if line.startswith("linux ")), []), family)
    seeds = [s for s in SEEDS if os.path.lexists(os.path.join(img.boot, s))]
    check("no Imager or cloud-init seed files on the boot partition", not seeds, ", ".join(seeds))
    check_card_mount(img)
    check_boot_marker(img)
    # Per-device state, which the first boot makes.
    check("machine-id uninitialized (first boot)", img.read("/etc/machine-id", "") == "uninitialized\n",
          repr(img.read("/etc/machine-id", "")))
    check("no baked-in D-Bus machine-id", not img.exists("/var/lib/dbus/machine-id")
          or img.link("/var/lib/dbus/machine-id") == "/etc/machine-id")
    keys = glob.glob(img.p("/etc/ssh/ssh_host_*"))
    check("no SSH host keys", not keys, ", ".join(os.path.basename(k) for k in keys))
    for f in ("/var/lib/systemd/random-seed", "/var/lib/systemd/credential.secret"):
        check(f"no {f}", not img.exists(f))
    check("no linger yet (first boot's)", not glob.glob(img.p("/var/lib/systemd/linger/*")))
    # Caches and the build's leftovers.
    lists = [f for f in os.listdir(img.p("/var/lib/apt/lists")) if f not in ("lock", "partial", "auxfiles")]
    check("no apt lists", not lists, ", ".join(lists[:5]))
    debs = glob.glob(img.p("/var/cache/apt/archives/*.deb")) + glob.glob(img.p("/var/cache/apt/*.bin"))
    check("no apt caches", not debs, ", ".join(os.path.basename(d) for d in debs[:5]))
    for f in ("/root/.cache", "/var/lib/couchmix-image", "/usr/sbin/policy-rc.d"):
        check(f"no {f}", not img.exists(f))
    check("NetworkManager manages DNS", img.link("/etc/resolv.conf") == "/run/NetworkManager/resolv.conf")
    logs = [os.path.relpath(os.path.join(d, f), img.root) for d, _, fs in os.walk(img.p("/var/log")) for f in fs
            if os.lstat(os.path.join(d, f)).st_size > 0 and not os.path.islink(os.path.join(d, f))]
    check("the build's logs empty", not logs, ", ".join(logs[:5]))
    tmp = os.listdir(img.p("/tmp")) + os.listdir(img.p("/var/tmp"))
    check("/tmp and /var/tmp empty", not tmp, ", ".join(tmp))


def modules_load_entries(text):
    return {
        line.strip() for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith(("#", ";"))
    }


def check_packages(img, repo, family):
    steps = Path(repo, "console/setup/steps/packages.sh").read_text()
    console = shell_array(steps, "PKGS_CONSOLE")
    build = shell_array(steps, "PKGS_BUILD")
    with open(os.path.join(repo, "launcher/packages.txt")) as f:
        launcher = [l.strip() for l in f if l.strip() and not l.startswith("#")]
    have = dpkg_status(img)
    missing = [p for p in console + launcher if p not in have]
    check("the console's packages", not missing, ", ".join(missing) or f"{len(console) + len(launcher)} there")
    for p in build:
        check(f"no {p}", p not in have)
    check("no kernel build tools", "dkms" not in have and not any(p.startswith("linux-headers-") for p in have))
    check("openssh-server installed (developer mode starts it)", "openssh-server" in have)
    for p in ("sudo", "iw", "avahi-daemon", "polkitd", "tzdata", "wireless-regdb"):
        check(f"{p} installed", p in have)
    if family == "rpi":
        check("no vendor onboarding or remote desktop", not ({"rpi-connect", "rpi-connect-lite", "raspberrypi-sys-mods"} & have.keys()))
    elif family == "rk3588":
        mali_fw = (img.exists("/lib/firmware/arm/mali/arch10.8/mali_csffw.bin")
                   or img.exists("/usr/lib/firmware/arm/mali/arch10.8/mali_csffw.bin"))
        check("Mali-G610 CSF firmware (mali_csffw.bin) installed for panthor", mali_fw)
        aic_wifi = bool(glob.glob(img.p("/lib/modules/*/updates/dkms/aic8800_fdrv_usb.ko"))
                        or glob.glob(img.p("/usr/lib/modules/*/updates/dkms/aic8800_fdrv_usb.ko")))
        aic_bt = bool(glob.glob(img.p("/lib/modules/*/updates/dkms/aic_btusb_usb.ko"))
                      or glob.glob(img.p("/usr/lib/modules/*/updates/dkms/aic_btusb_usb.ko")))
        if "BOARD=opi5b" in img.read("/etc/couchmix-release", "").splitlines():
            check("no ROCK 5C USB radio modules on Orange Pi", not aic_wifi and not aic_bt)
            for file in ("fw_bcm43752a2_pcie_ag.bin", "clm_bcm43752a2_pcie_ag.blob",
                         "nvram_ap6275p.txt", "BCM4362A2.hcd"):
                check(f"AP6275P {file}", img.run("test", "-s", "/usr/lib/firmware/ap6275p/" + file).returncode == 0)
            check("AP6275P NVRAM uppercase alias", img.link("/usr/lib/firmware/ap6275p/nvram_AP6275P.txt")
                  == "nvram_ap6275p.txt")
            check("BlueZ firmware alias", img.link("/usr/lib/firmware/brcm/BCM4362A2.hcd")
                  == "../ap6275p/BCM4362A2.hcd")
            check("Bluetooth attaches on UART9", bool(img.wanted("couchmix-ap6275p-bluetooth.service"))
                  and "/dev/ttyS9 bcm43xx" in img.read("/usr/lib/systemd/system/couchmix-ap6275p-bluetooth.service", ""))
            check("AP6275P kernel drivers loaded",
                  modules_load_entries(img.read("/etc/modules-load.d/couchmix-ap6275p.conf", ""))
                  == {"bcmdhd", "hci_uart"})
            for module in ("bcmdhd", "hci_uart"):
                abis = list(Path(img.p("/usr/lib/modules")).iterdir())
                check(f"{module} resolves for installed kernel", len(abis) == 1
                      and img.run("modprobe", "--set-version", abis[0].name, "--show-depends", module).returncode == 0)
        else:
            check("AIC8800D80 Wi-Fi and Bluetooth kernel modules installed", aic_wifi and aic_bt,
                  f"wifi={aic_wifi} bt={aic_bt}")
            check("AIC8800 USB firmware and loader",
                      any(Path(img.p("/usr/lib/firmware/aic8800_fw/USB")).rglob("*.bin"))
                      and bool(glob.glob(img.p("/usr/lib/modules/*/updates/dkms/aic_load_fw_usb.ko"))))
        libmali = [p for p in have if p.startswith("libmali")]
        check("no proprietary Rockchip libmali blob (upstream Mesa panfrost/panvk used)", not libmali,
              ", ".join(libmali))
        check_root_files(img, repo, [
            ("/usr/local/libexec/couchmix-rk3588-tune", "image/families/rk3588/couchmix-rk3588-tune", 0o755),
            ("/etc/systemd/system/couchmix-rk3588-tune.service",
             "image/families/rk3588/rootfs/etc/systemd/system/couchmix-rk3588-tune.service", 0o644),
            ("/etc/udev/rules.d/60-couchmix-rk3588-tuning.rules",
             "image/families/rk3588/rootfs/etc/udev/rules.d/60-couchmix-rk3588-tuning.rules", 0o644),
            ("/etc/sysctl.d/99-couchmix-rk3588-perf.conf",
             "image/families/rk3588/rootfs/etc/sysctl.d/99-couchmix-rk3588-perf.conf", 0o644),
        ])
        check("RK3588 tuning service enabled", bool(img.wanted("couchmix-rk3588-tune.service")))
        nice_lim = img.read("/etc/security/limits.d/30-couchmix-nice.conf", "")
        check("RK3588 nice limits configured without RT privileges",
              "couchmix - nice -12" in nice_lim and "rtprio" not in nice_lim
              and "DefaultLimitNICE=0" in img.read("/etc/systemd/user.conf.d/10-couchmix-default-nice.conf", ""))
    elif family == "sky1":
        check("G720 CSF firmware installed for Panthor",
              img.run("test", "-s", "/usr/lib/firmware/arm/mali/arch12.8/mali_csffw.bin").returncode == 0)
        check("ALSA configuration installed", "alsa-ucm-conf" in have)
        check_sky1_radios(img, have)
        check_root_files(img, repo, [
            (f"/usr/share/alsa/ucm2/conf.d/cix_sky1/{name}", f"image/boards/opi6/ucm2/{name}", 0o644)
            for name in ("cix_sky1.conf", "HiFi.conf")
        ])
        check_root_files(img, repo, [
            ("/etc/wireplumber/wireplumber.conf.d/60-couchmix-opi6-hdmi.conf",
             "image/boards/opi6/60-couchmix-opi6-hdmi.conf", 0o644),
            ("/etc/sysctl.d/60-couchmix-opi6-perf.conf",
             "image/boards/opi6/60-couchmix-opi6-perf.conf", 0o644),
            ("/etc/udev/rules.d/65-couchmix-opi6-storage.rules",
             "image/boards/opi6/65-couchmix-opi6-storage.rules", 0o644),
            ("/etc/systemd/system/user@.service.d/50-couchmix-rt.conf",
             "image/boards/opi6/50-couchmix-rt.conf", 0o644),
            ("/etc/systemd/user.conf.d/50-couchmix-user-limits.conf",
             "image/boards/opi6/50-couchmix-user-limits.conf", 0o644),
            ("/etc/systemd/user/pipewire.service.d/50-couchmix-rt.conf",
             "image/boards/opi6/50-couchmix-rt.conf", 0o644),
            ("/etc/systemd/user/pipewire-pulse.service.d/50-couchmix-rt.conf",
             "image/boards/opi6/50-couchmix-rt.conf", 0o644),
            ("/usr/local/libexec/couchmix-opi6-tune",
             "image/boards/opi6/couchmix-opi6-tune.sh", 0o755),
            ("/etc/systemd/system/couchmix-opi6-tune.service",
             "image/boards/opi6/couchmix-opi6-tune.service", 0o644),
            ("/etc/modprobe.d/couchmix-opi6.conf",
             "image/boards/opi6/couchmix-opi6.conf", 0o644),
            ("/etc/initramfs-tools/hooks/couchmix-opi6",
             "image/boards/opi6/couchmix-opi6-initramfs-hook", 0o755),
            ("/etc/profile.d/couchmix-opi6-display.sh",
             "image/boards/opi6/couchmix-opi6-display.sh", 0o644),
            ("/usr/local/libexec/couchmix-opi6-stage",
             "image/boards/opi6/couchmix-opi6-stage.sh", 0o755),
            ("/etc/systemd/system/couchmix-opi6-stage.service",
             "image/boards/opi6/couchmix-opi6-stage.service", 0o644),
        ])
        check("Orange Pi 6 staged bring-up service enabled",
              img.link("/etc/systemd/system/multi-user.target.wants/couchmix-opi6-stage.service")
              == "../couchmix-opi6-stage.service")
        check("Orange Pi 6 performance tuning service enabled",
              img.link("/etc/systemd/system/multi-user.target.wants/couchmix-opi6-tune.service")
              == "../couchmix-opi6-tune.service")
        check("Mesa Panfrost and PanVK installed",
              img.exists("/usr/lib/aarch64-linux-gnu/dri/panthor_dri.so")
              and img.exists("/usr/lib/aarch64-linux-gnu/libvulkan_panfrost.so"))
        check_sky1_kernel(img)
    elif family == "sm8550":
        for fw in ("qcom/a740_sqe.fw", "qcom/gmu_gen70200.bin", "qcom/vpu/vpu30_p4.mbn",
                   "qcom/sm8550/AYN-Odin2-tplg.bin", "ath12k/WCN7850/hw2.0/amss.bin",
                   "ath12k/WCN7850/hw2.0/board-2.bin", "qca/hmtbtfw20.tlv"):
            check(f"SM8550 redistributable firmware {fw}",
                  img.run("test", "-s", "/usr/lib/firmware/" + fw).returncode == 0)
        check("Odin 2 Portal device firmware symlink points to /data",
              img.link("/usr/lib/firmware/qcom/sm8550/ayn") == "/data/system/firmware/qcom/sm8550/ayn")
        oem_leaks = [
            name for name in ("adsp.mbn", "adsp_dtb.mbn", "cdsp.mbn", "cdsp_dtb.mbn",
                              "a740_zap.mbn", "aw883xx_acf.bin")
            if list(Path(img.p("/usr/lib/firmware")).rglob(name))
        ]
        check("no unlicensed device-signed OEM firmware shipped in rootfs", not oem_leaks, ", ".join(oem_leaks))
        check_root_files(img, repo, [
            ("/usr/local/libexec/couchmix-odin2portal-firmware",
             "image/boards/odin2portal/extract-firmware.py", 0o755),
            ("/usr/local/libexec/couchmix-odin2portal-tune",
             "image/boards/odin2portal/tune-odin2portal.py", 0o755),
        ])
        check("Odin 2 Portal tuning service enabled", bool(img.wanted("couchmix-odin2portal-tune.service")))
        check("qcom_q6v5_pas deferred until device firmware extraction",
              "blacklist qcom_q6v5_pas" in img.read("/etc/modprobe.d/couchmix-odin2portal-firmware.conf", "")
              and bool(img.wanted("couchmix-odin2portal-firmware.service")))
        check("AYN Odin2 ALSA UCM installed",
              img.exists("/usr/share/alsa/ucm2/AYN/Odin2/AYN-Odin2.conf")
              and img.exists("/usr/share/alsa/ucm2/conf.d/sm8550/AYN-Odin2.conf"))
        mods = modules_load_entries(img.read("/etc/modules-load.d/couchmix-sm8550.conf", ""))
        check("SM8550 modules-load includes nvmem-reboot-mode and defers qcom_q6v5_pas",
              {"nvmem-reboot-mode", "pwm-fan"} <= mods and "qcom_q6v5_pas" not in mods)
        abis = list(Path(img.p("/usr/lib/modules")).iterdir())
        for module in ("nvmem-reboot-mode", "qcom_q6v5_pas", "qcom_battmgr", "panel-visionox-vtdr6130-o2p"):
            check(f"{module} resolves for installed kernel", len(abis) == 1
                  and img.run("modprobe", "--set-version", abis[0].name, "--show-depends", module).returncode == 0)
    elif family == "sm8750":
        for fw in ("qcom/gen80000_aqe.fw", "qcom/gen80000_gmu.bin", "qcom/gen80000_sqe.fw",
                   "qcom/vpu/vpu35_p4.mbn", "qcom/sm8750/SM8750-AYN-tplg.bin"):
            check(f"SM8750 redistributable firmware {fw}",
                  img.run("test", "-s", "/usr/lib/firmware/" + fw).returncode == 0)
        check("Odin 3 device firmware symlinks point to /data",
              img.link("/usr/lib/firmware/qcom/sm8750/ayn") == "/data/system/firmware/qcom/sm8750/ayn"
              and img.link("/usr/lib/firmware/qcom/sm8750/gen80000_zap.mbn")
              == "/data/system/firmware/qcom/sm8750/ayn/odin3/gen80000_zap.mbn"
              and img.link("/usr/lib/firmware/ath12k/WCN7860") == "/data/system/firmware/ath12k/WCN7860"
              and img.link("/usr/lib/firmware/qca") == "/data/system/firmware/qca")
        oem_leaks = [
            name for name in ("adsp.mbn", "adsp_dtb.mbn", "cdsp.mbn", "cdsp_dtb.mbn", "soccp.mbn",
                              "gen80000_zap.mbn", "aw883xx_acf.bin", "amss.bin", "board-2.bin",
                              "gngbtfw20.mbn")
            if any(not p.is_symlink() for p in Path(img.p("/usr/lib/firmware")).rglob(name))
        ]
        check("no unlicensed device-signed OEM firmware shipped in rootfs", not oem_leaks, ", ".join(oem_leaks))
        check_root_files(img, repo, [
            ("/usr/local/libexec/couchmix-odin3-firmware",
             "image/boards/odin3/extract-firmware.py", 0o755),
            ("/usr/local/libexec/couchmix-odin3-tune",
             "image/boards/odin3/tune-odin3.py", 0o755),
        ])
        check("Odin 3 tuning service enabled", bool(img.wanted("couchmix-odin3-tune.service")))
        modconf = img.read("/etc/modprobe.d/couchmix-odin3-firmware.conf", "")
        check("SM8750 DSP and WCN7860 radio modules deferred until device firmware extraction",
              all(f"blacklist {m}" in modconf for m in ("qcom_q6v5_pas", "ath12k_wifi7", "hci_uart"))
              and bool(img.wanted("couchmix-odin3-firmware.service")))
        check("AYN SM8750 ALSA UCM installed",
              img.exists("/usr/share/alsa/ucm2/AYN/SM8750/SM8750-AYN.conf")
              and img.exists("/usr/share/alsa/ucm2/AYN/SM8750/HiFi.conf")
              and img.exists("/usr/share/alsa/ucm2/codecs/wcd939x/HeadphoneABEnableSeq.conf")
              and img.exists("/usr/share/alsa/ucm2/conf.d/sm8750/SM8750-AYN.conf")
              and img.exists("/usr/share/alsa/ucm2/conf.d/sm8750/ayn-AYNOdin3-.conf"))
        mods = modules_load_entries(img.read("/etc/modules-load.d/couchmix-sm8750.conf", ""))
        check("SM8750 modules-load includes nvmem-reboot-mode and defers firmware-dependent drivers",
              {"nvmem-reboot-mode", "pwm-fan"} <= mods
              and not ({"qcom_q6v5_pas", "ath12k_wifi7", "hci_uart"} & mods))
        abis = list(Path(img.p("/usr/lib/modules")).iterdir())
        for module in ("nvmem-reboot-mode", "pwm-fan", "qcom_q6v5_pas", "qcom_battmgr",
                       "ath12k_wifi7", "hci_uart", "qcom-iris", "snd-soc-sc8280xp", "zram"):
            check(f"{module} resolves for installed kernel", len(abis) == 1
                  and img.run("modprobe", "--set-version", abis[0].name, "--show-depends", module).returncode == 0)


def check_sky1_radios(img, have):
    # Check representative PCIe and USB firmware in the finished root. On
    # combo cards, Bluetooth uses its own USB transport and firmware files.
    firmware = {
        "firmware-iwlwifi": ("iwlwifi-ty-a0-gf-a0-89.ucode", "iwlwifi-ty-a0-gf-a0.pnvm",
                             "intel/ibt-0041-0041.sfi", "intel/ibt-0041-0041.ddc"),
        "firmware-realtek": ("rtw89/rtw8852b_fw-2.bin", "rtl_bt/rtl8852bu_fw.bin", "rtl_bt/rtl8761bu_fw.bin"),
        "firmware-mediatek": ("mediatek/WIFI_RAM_CODE_MT7961_1.bin", "mediatek/WIFI_MT7961_patch_mcu_1_2_hdr.bin",
                              "mediatek/BT_RAM_CODE_MT7961_1_2_hdr.bin", "mediatek/WIFI_RAM_CODE_MT7922_1.bin",
                              "mediatek/WIFI_MT7922_patch_mcu_1_1_hdr.bin", "mediatek/BT_RAM_CODE_MT7922_1_1_hdr.bin"),
        "firmware-atheros": ("ath10k/QCA6174/hw3.0/board-2.bin", "ath10k/QCA6174/hw3.0/firmware-6.bin",
                            "htc_9271.fw", "qca/rampatch_usb_00000302.bin", "qca/nvm_usb_00000302.bin"),
        "firmware-brcm80211": ("brcm/brcmfmac4356-pcie.bin", "brcm/brcmfmac43143.bin"),
        "firmware-misc-nonfree": ("brcm/BCM-0a5c-6410.hcd",),
    }
    for package, files in firmware.items():
        check(f"{package} and license installed", package in have
              and img.run("test", "-s", f"/usr/share/doc/{package}/copyright").returncode == 0)
        for name in files:
            check(f"wireless firmware {name}", img.run("test", "-s", "/usr/lib/firmware/" + name).returncode == 0)


def check_sky1_device_ids(img, abi):
    # A module can be installed without matching a particular device. Test
    # the same PCI and USB aliases udev would use for representative adapters.
    def resolves(alias, driver):
        result = img.run("modprobe", "--set-version", abi, "--resolve-alias", alias)
        check(f"Sky1 {alias} matches {driver}",
              result.returncode == 0 and driver in result.stdout.split(), result.stderr.strip())

    for vendor, device, driver in (
        ("8086", "2725", "iwlwifi"),       # AX210
        ("10EC", "B852", "rtw89_8852be"),
        ("14C3", "7961", "mt7921e"),
        ("14C3", "0616", "mt7921e"),     # MT7922
        ("168C", "003E", "ath10k_pci"),
        ("14E4", "43EC", "brcmfmac"),
    ):
        resolves(f"pci:v0000{vendor}d0000{device}sv00000000sd00000000bc02sc80i00", driver)
    for vendor, product, interface, driver in (
        ("05E3", "0761", "ic08isc06ip50", "usb_storage"),  # Onboard microSD reader
        ("8087", "0032", "icE0isc01ip01", "btusb"),        # AX210 Bluetooth
        ("0BDA", "B852", "icFFiscFFipFF", "rtw89_8852bu"),
        ("0E8D", "7961", "icFFiscFFipFF", "mt7921u"),
        ("0CF3", "9271", "icFFiscFFipFF", "ath9k_htc"),
        ("0A5C", "BD1E", "icFFiscFFipFF", "brcmfmac"),
    ):
        resolves(f"usb:v{vendor}p{product}d0000dc00dsc00dp00{interface}in00", driver)


def check_sky1_kernel(img):
    abis = list(Path(img.p("/usr/lib/modules")).iterdir())
    check("one Sky1 kernel installed", len(abis) == 1)
    if len(abis) != 1:
        return
    abi = abis[0].name
    check_sky1_device_ids(img, abi)
    config = img.read(f"/boot/config-{abi}", "").splitlines()
    required = {"CONFIG_EFI_STUB=y", "CONFIG_ACPI=y", "CONFIG_USB_XHCI_HCD=y",
                "CONFIG_USB_CDNSP_SKY1=y", "CONFIG_PHY_CIX_USBDP=y", "CONFIG_EXT4_FS=y"}
    check("Sky1 UEFI, ACPI and root device support built in", required.issubset(config),
          ", ".join(sorted(required.difference(config))))
    for option in ("CFG80211_REQUIRE_SIGNED_REGDB", "CFG80211_USE_KERNEL_REGDB_KEYS",
                   "BRCMFMAC_PCIE", "BRCMFMAC_USB", "BT_HCIBTUSB_BCM", "BT_HCIBTUSB_MTK", "BT_HCIBTUSB_RTL"):
        check(f"Sky1 kernel enables {option}", f"CONFIG_{option}=y" in config)
    for name in ("regulatory.db", "regulatory.db.p7s"):
        path = f"/usr/lib/firmware/{name}"
        check(f"Sky1 uses upstream {name}", img.run("test", "-s", path).returncode == 0
              and img.run("test", path, "-ef", path + "-upstream").returncode == 0)
    for module in ("panthor", "snd-soc-sky1-sound-card", "snd-soc-hdmi-codec", "snd-soc-cdns-i2s-mc",
                   "arm-dma350", "r8169", "sbsa_gwdt", "iwlwifi", "iwlmvm", "rtw89_8852be", "rtw89_8852bu",
                   "mt7921e", "mt7921u", "ath10k_pci", "ath9k_htc", "brcmfmac", "brcmfmac-wcc", "brcmfmac-cyw",
                   "btusb", "btintel", "btrtl", "btmtk", "btqca", "btbcm",
                   "uhid", "hid-generic", "hid-playstation", "hid-sony", "hid-nintendo", "hid-microsoft", "xpad"):
        check(f"{module} resolves for installed kernel",
              img.run("modprobe", "--set-version", abi, "--show-depends", module).returncode == 0)
    initrd = f"/boot/initrd.img-{abi}"
    listing = subprocess.run(["lsinitramfs", img.p(initrd)], capture_output=True, text=True)
    modules = {Path(path).name.partition(".ko")[0].replace("-", "_")
               for path in listing.stdout.splitlines() if ".ko" in path}
    early = {"sd_mod", "usb_storage", "uas", "nvme", "linlon_dp", "trilin_dpsub", "panthor"}
    check("USB card reader, NVMe and CIX display drivers in initramfs",
          listing.returncode == 0 and early <= modules, listing.stderr.strip() or ", ".join(sorted(early - modules)))
    check("G720 firmware available for early GPU initialization",
          "firmware/arm/mali/arch12.8/mali_csffw.bin" in listing.stdout)
    slot = img.read("/boot/couchmix-slot.cfg", "")
    check("slot A boots the Sky1 kernel via firmware ACPI",
          img.run("test", "-s", f"/boot/vmlinuz-{abi}").returncode == 0
          and slot.startswith(f"linux /boot/vmlinuz-{abi} ") and f"initrd {initrd}" in slot
          and {"acpi=force", "clk_ignore_unused", "pd_ignore_unused", "cma=256M",
               "module_blacklist=cix_virtual", "sky1_stage_hosts",
               "root=PARTUUID=$couchmix_root_uuid", "couchmix.slot=A"}.issubset(slot.split())
          and "devicetree" not in slot and "efi=noruntime" not in slot)


def check_game_network(img):
    script = Path(__file__).resolve().parents[1] / "check-network-modules.py"
    result = subprocess.run([sys.executable, str(script), img.root], capture_output=True, text=True)
    check("game networking kernel modules", result.returncode == 0, result.stderr.strip())


def check_vendor_inputs(img, repo, board, records):
    meta = load_boards(repo)[board]
    vendor, hostname, locked, pins = vendor_pins(Path(repo), board)
    packages = pins.keys()
    have = dpkg_status(img)
    check(f"{vendor} package versions", all(have.get(pkg) == version for pkg, version in pins.items()))
    source = prefs = ""
    if hostname:
        key = f"/usr/share/keyrings/couchmix-{vendor}.gpg"
        check_root_files(img, repo, [(key, f"image/keys/{vendor}.gpg", 0o644)])
        source = img.read(f"/etc/apt/sources.list.d/{vendor}.list", "")
        check(f"{vendor} repository authenticated", f"[signed-by={key}] https://{hostname}" in source)
        prefs = img.read(f"/etc/apt/preferences.d/60-couchmix-{vendor}", "")
        expected = {f"Package: {pkg}\nPin: version {pins[pkg]}\nPin-Priority: 990"
                    for pkg in packages}
        expected.add(f"Package: *\nPin: origin {hostname}\nPin-Priority: -1")
        check(f"{vendor} repository default-deny and exact exceptions", set(prefs.strip().split("\n\n")) == expected)
    else:
        extra_lists = sorted(p.name for p in Path(img.p("/etc/apt/sources.list.d")).glob("*.list"))
        check("no third-party APT repository configured", not extra_lists, ", ".join(extra_lists))
    if records:
        record = Path(records, "bsp.tsv")
        rows = []
        if record.is_file():
            with record.open() as stream:
                rows = list(csv.DictReader(stream, delimiter="\t"))
        mirror = meta.get("BSP_MIRROR", "")
        if meta.get("RELEASE", "1") == "1":
            check("release BSP mirror configured", bool(mirror))
        check("BSP input hashes and provenance", len(rows) == len(locked) and all(
            all(row.get(k) == v for k, v in lock.items())
            and (row.get("mirror"), row.get("obtained_from")) in (
                (("", "cache"), ("", lock["upstream"]))
                + (((mirror_url(lock, mirror),) * 2,) if mirror else ()))
            for row, lock in zip(rows, locked)))
        policy = Path(records, "apt-policy.txt")
        if hostname:
            check("APT exercised the vendor index and locked candidates", policy.is_file()
                  and vendor_policy(policy.read_text(), hostname, pins))
            pref_file = Path(records, "apt-preferences.txt")
            sources = Path(records, "apt-sources.list")
            check("vendor APT configuration recorded", bool(source and prefs)
                  and pref_file.is_file() and prefs in pref_file.read_text()
                  and sources.is_file() and source in sources.read_text())
        else:
            text = policy.read_text() if policy.is_file() else ""
            check("locked self-built BSP versions recorded in APT policy",
                  policy.is_file() and all(f"  Installed: {ver}\n" in text for ver in pins.values()))


def check_pi_bluetooth(img):
    node = "/soc@107c000000/serial@7d50c000/bluetooth"
    dtbs = sorted(Path(img.boot).glob("bcm2712*.dtb"))
    check("Pi Bluetooth board device trees present", bool(dtbs))
    for dtb in dtbs:
        def prop(path, name, default=""):
            return subprocess.check_output(["fdtget", "-d", default, dtb, path, name], text=True).strip()
        check(f"{dtb.name} enables the Broadcom serdev controller",
              "brcm,bcm43438-bt" in prop(node, "compatible").split()
              and all(prop(path, "status", "okay") in ("ok", "okay") for path in (node, node.rsplit("/", 1)[0])))
    abis = list(Path(img.p("/usr/lib/modules")).iterdir())
    check("Pi kernel resolves the controller's device-tree modalias", len(abis) == 1
          and img.run("modprobe", "--set-version", abis[0].name, "--resolve-alias",
                      "of:NbluetoothT(null)Cbrcm,bcm43438-bt").stdout.strip() == "hci_uart")


def check_unified(img, repo, board, records):
    have = dpkg_status(img)
    missing = [p for p in have if not Path(img.p(f"/usr/share/doc/{p}/copyright")).is_file()]
    check("installed package copyrights", not missing, ", ".join(missing[:10]))
    check("Debian Mesa baseline", re.match(r"(?:[0-9]+:)?26\.1\.", have.get("libgl1-mesa-dri", "")))
    check("Debian labwc baseline", have.get("labwc", "").split("-")[0] == "0.8.3")
    branding = img.read("/etc/os-release", "") + img.read("/etc/motd", "")
    check("console identity", img.read("/etc/hostname", "").strip() == "couchmix"
          and not re.search(r"armbian|raspberry pi os|raspbian", branding, re.I))
    check("build records present", bool(records))
    if records:
        sources = Path(records, "apt-sources.list")
        check("APT source record", sources.is_file() and "trixie" in sources.read_text())
        packages = Path(records, "packages.tsv")
        rows = [line.split("\t") for line in packages.read_text().splitlines()] if packages.exists() else []
        recorded = {row[0].split(":")[0]: row[1] for row in rows if len(row) >= 2}
        check("package version record", all(recorded.get(pkg) == ver for pkg, ver in have.items()))
        apt_policy = Path(records, "apt-policy.txt")
        policy = apt_policy.read_text() if apt_policy.is_file() else ""
        for pkg in USERSPACE:
            check(f"{pkg} candidate from Debian", debian_candidate(policy, pkg, have.get(pkg), pkg in MESA))
    if board != "x86_64":
        check_vendor_inputs(img, repo, board, records)
    if board == "pi5":
        check_root_files(img, repo, [
            ("/etc/udev/rules.d/70-couchmix-vcio.rules", "image/boards/pi5/70-couchmix-vcio.rules", 0o644),
            ("/usr/share/doc/couchmix-bsp/sources", "image/boards/pi5/sources", 0o644),
            ("/usr/share/doc/pi-bluetooth/copyright", None, 0o644),
            ("/usr/bin/bthelper", None, 0o755),
            ("/usr/lib/systemd/system/bthelper@.service", "image/boards/pi5/bthelper@.service", 0o644),
            ("/usr/lib/udev/rules.d/90-pi-bluetooth.rules", "image/boards/pi5/90-pi-bluetooth.rules", 0o644),
        ])
        check_pi_bluetooth(img)
        boot = Path(img.boot)
        for name in ("LICENCE.broadcom", "kernel_2712.img", "initramfs_2712", "bcm2712-rpi-5-b.dtb",
                     "overlays/vc4-kms-v3d-pi5.dtbo"):
            check(f"Pi boot payload {name}", (boot / name).is_file() and (boot / name).stat().st_size > 0)
        config = (boot / "config.txt").read_text().splitlines()
        check("Pi KMS and initramfs enabled", {"dtoverlay=vc4-kms-v3d", "auto_initramfs=1"} <= set(config))
        mounts = [row.split() for row in img.read("/etc/fstab").splitlines() if row.strip()]
        check("active firmware readable by the console user and writable only by root",
              any(row[:3] == ["PARTLABEL=BOOT_A", "/boot/firmware", "vfat"]
                  and {"fmask=0133", "dmask=0022"} <= set(row[3].split(",")) for row in mounts if len(row) >= 4))
    if board != "x86_64":
        marker = Path(img.card, "couchmix-boot.txt")
        check("recovery media identifies the board", marker.is_file()
              and marker.read_text().splitlines()[:2] == ["couchmix-boot 1", f"board={board}"])
    if board in ("odin2portal", "odin3", "opi6"):
        sources = ("families/sm8550" if board == "odin2portal"
                   else "families/sm8750" if board == "odin3"
                   else f"boards/{board}")
        check_root_files(img, repo, [
            ("/usr/local/lib/couchmix-updater/grub.cfg.in", "image/families/arm64-uefi/grub.cfg.in", 0o644),
            ("/usr/local/lib/couchmix-updater/BOOTAA64.EFI", None, 0o644),
            ("/usr/share/doc/couchmix-bsp/sources", f"image/{sources}/sources", 0o644),
        ])
    if board == "odin2portal":
        check_root_files(img, repo, [
            ("/usr/local/libexec/couchmix-odin2portal-tune", "image/boards/odin2portal/tune-odin2portal.py", 0o755),
        ])
        slot = img.read("/boot/couchmix-slot.cfg", "")
        check("slot A boots SM8550 kernel with PARTUUID, efi=noruntime, ZAP overlay and Portal DTB",
              "root=PARTUUID=$couchmix_root_uuid" in slot and "couchmix.slot=A" in slot
              and "efi=noruntime" in slot and "qcs8550-ayn-odin2portal.dtb" in slot
              and '"$cmx_state/odin2portal-zap.cpio"' in slot)
        check("Odin2 Portal device tree installed",
              img.run("test", "-s", "/boot/dtb/qcom/qcs8550-ayn-odin2portal.dtb").returncode == 0)
        check("Odin2 gamepad udev and SDL mapping installed",
              img.exists("/etc/udev/rules.d/65-couchmix-odin2-gamepad.rules")
              and "AYN Odin2 Gamepad" in img.read("/etc/environment.d/99-couchmix-odin2-gamepad.conf", ""))
        check("Odin2 Portal stick LED udev rule installed",
              img.exists("/etc/udev/rules.d/65-couchmix-odin2portal-leds.rules"))
        check("Odin2 Portal configures s2idle for SM8550 DDR self-refresh sleep",
              "MemorySleepMode=s2idle" in img.read("/etc/systemd/sleep.conf.d/50-couchmix-odin2portal.conf", ""))
        check("Odin2 Portal audio RT limits are isolated to PipeWire daemons",
              "LimitRTPRIO=95" in img.read("/etc/systemd/system/user@.service.d/50-couchmix-odin2portal-rt.conf", "")
              and "DefaultLimitRTPRIO=0" in img.read("/etc/systemd/user.conf.d/50-couchmix-odin2portal-rt-default.conf", "")
              and "DefaultLimitNICE=0" in img.read("/etc/systemd/user.conf.d/50-couchmix-odin2portal-rt-default.conf", "")
              and all("LimitRTPRIO=95" in img.read(f"/etc/systemd/user/{u}.service.d/50-couchmix-odin2portal-rt.conf", "")
                      and "LimitMEMLOCK=infinity" not in img.read(f"/etc/systemd/user/{u}.service.d/50-couchmix-odin2portal-rt.conf", "")
                      for u in ("pipewire", "pipewire-pulse", "wireplumber")))
        check("Odin2 Portal performance tuning service and audio drop-ins installed",
              bool(img.wanted("couchmix-odin2portal-tune.service"))
              and img.exists("/etc/udev/rules.d/65-couchmix-odin2portal-sound-irqs.rules")
              and "default.clock.quantum       = 120" in img.read(
                  "/etc/pipewire/pipewire.conf.d/60-couchmix-odin2portal-audio.conf", "")
              and "pulse.min.quantum = 120/48000" in img.read(
                  "/etc/pipewire/pipewire-pulse.conf.d/60-couchmix-odin2portal-pulse.conf", "")
              and "api.alsa.period-num            = 3" in img.read(
                  "/etc/wireplumber/wireplumber.conf.d/60-couchmix-odin2portal-alsa.conf", ""))
    if board == "odin3":
        check_root_files(img, repo, [
            ("/usr/local/libexec/couchmix-odin3-tune", "image/boards/odin3/tune-odin3.py", 0o755),
        ])
        slot = img.read("/boot/couchmix-slot.cfg", "")
        check("slot A boots SM8750 kernel with PARTUUID, efi=noruntime, ZAP overlay and Odin 3 DTB",
              "root=PARTUUID=$couchmix_root_uuid" in slot and "couchmix.slot=A" in slot
              and "efi=noruntime" in slot and "cq8725s-ayn-odin3.dtb" in slot
              and '"$cmx_state/odin3-zap.cpio"' in slot)
        check("Odin 3 device tree installed",
              img.run("test", "-s", "/boot/dtb/qcom/cq8725s-ayn-odin3.dtb").returncode == 0)
        check("Odin 3 gamepad udev and SDL mapping installed",
              img.exists("/etc/udev/rules.d/65-couchmix-odin3-gamepad.rules")
              and "AYN Odin3 Gamepad" in img.read("/etc/environment.d/99-couchmix-odin3-gamepad.conf", ""))
        check("Odin 3 stick LED udev rule installed",
              img.exists("/etc/udev/rules.d/65-couchmix-odin3-leds.rules"))
        mesa_env = img.read("/etc/environment.d/50-couchmix-odin3-mesa.conf", "")
        check("Odin 3 configures Adreno 830 Mesa and web ANGLE workarounds",
              "FD_MESA_DEBUG=sysmem" in mesa_env and "COUCHMIX_WEB_ANGLE=vulkan" in mesa_env)
        check("Odin 3 configures s2idle sleep mode",
              "MemorySleepMode=s2idle" in img.read("/etc/systemd/sleep.conf.d/50-couchmix-odin3.conf", ""))
        check("Odin 3 audio RT limits are isolated to PipeWire daemons",
              "LimitRTPRIO=95" in img.read("/etc/systemd/system/user@.service.d/50-couchmix-odin3-rt.conf", "")
              and "DefaultLimitRTPRIO=0" in img.read("/etc/systemd/user.conf.d/50-couchmix-odin3-rt-default.conf", "")
              and "DefaultLimitNICE=0" in img.read("/etc/systemd/user.conf.d/50-couchmix-odin3-rt-default.conf", "")
              and all("LimitRTPRIO=95" in img.read(f"/etc/systemd/user/{u}.service.d/50-couchmix-odin3-rt.conf", "")
                      and "LimitMEMLOCK=infinity" not in img.read(f"/etc/systemd/user/{u}.service.d/50-couchmix-odin3-rt.conf", "")
                      for u in ("pipewire", "pipewire-pulse", "wireplumber")))
        check("Odin 3 performance tuning service and audio drop-ins installed",
              bool(img.wanted("couchmix-odin3-tune.service"))
              and img.exists("/etc/udev/rules.d/65-couchmix-odin3-sound-irqs.rules")
              and "default.clock.quantum       = 120" in img.read(
                  "/etc/pipewire/pipewire.conf.d/60-couchmix-odin3-audio.conf", "")
              and "pulse.min.quantum = 120/48000" in img.read(
                  "/etc/pipewire/pipewire-pulse.conf.d/60-couchmix-odin3-pulse.conf", "")
              and "api.alsa.period-num            = 3" in img.read(
                  "/etc/wireplumber/wireplumber.conf.d/60-couchmix-odin3-alsa.conf", ""))
    if board == "x86_64":
        check_root_files(img, repo, [
            ("/usr/local/libexec/couchmix-install-disk", "system/couchmix_system/installer.py", 0o755),
            ("/usr/share/polkit-1/actions/io.couchmix.install.policy", "system/root/io.couchmix.install.policy", 0o644),
            ("/usr/local/lib/couchmix-updater/grub.cfg.in", "image/boards/x86_64/grub.cfg.in", 0o644),
            ("/usr/local/libexec/couchmix-x86-tune", "image/boards/x86_64/couchmix-x86-tune.sh", 0o755),
            ("/etc/sysctl.d/60-couchmix-x86-perf.conf",
             "image/boards/x86_64/rootfs/etc/sysctl.d/60-couchmix-x86-perf.conf", 0o644),
            ("/etc/systemd/system/couchmix-x86-tune.service",
             "image/boards/x86_64/rootfs/etc/systemd/system/couchmix-x86-tune.service", 0o644),
            ("/etc/udev/rules.d/65-couchmix-x86-pm-qos.rules",
             "image/boards/x86_64/rootfs/etc/udev/rules.d/65-couchmix-x86-pm-qos.rules", 0o644),
        ])
        check("x86_64 performance tuning service enabled", bool(img.wanted("couchmix-x86-tune.service")))
        slot = img.read("/boot/couchmix-slot.cfg", "")
        check("slot A boots its signed kernel with the selected GPT identity",
              "root=PARTUUID=$couchmix_root_uuid" in slot and "couchmix.slot=A" in slot)
        rc = subprocess.run([sys.executable, str(Path(repo, "image/check-hardware-policy.py")), img.root])
        check("x86 kernel, microcode, firmware and package policy", rc.returncode == 0)


def platform_files(board):
    lib = "/usr/local/lib/couchmix-platform"
    profile = f"image/boards/{board}/device.json"
    return [
        ("/etc/couchmix/device.json", profile, 0o644),
        ("/usr/local/bin/couchmix-hw-check", "console/setup/couchmix-hw-check", 0o755),
        (lib + "/bootargs.py", "system/couchmix_system/bootargs.py", 0o644),
        (lib + "/device.py", "system/couchmix_system/device.py", 0o644),
        (f"{lib}/profiles/{board}.json", profile, 0o644),
    ]


def check_root_files(img, repo, files):
    for dest, src, mode in files:
        path = Path(img.p(dest))
        try:
            st = path.lstat()
            ok = stat.S_ISREG(st.st_mode) and st.st_uid == st.st_gid == 0 and stat.S_IMODE(st.st_mode) == mode
            if ok:
                ok = path.read_bytes() == Path(repo, src).read_bytes() if src else st.st_size > 0
            check(f"{dest} root-owned, mode {mode:o}, expected content", ok)
        except OSError as exc:
            check(dest, False, str(exc))


def check_ab(img, repo, board):
    systemd = "/etc/systemd/system"
    lib = "/usr/local/lib/couchmix-updater"
    files = [
        ("/usr/local/libexec/couchmix-updater-root", "system/updater/couchmix-updater-root", 0o755),
        ("/etc/systemd/system-generators/systemd-fstab-generator", "image/ab/systemd-fstab-generator", 0o755),
        ("/usr/local/lib/couchmix-platform/bootdisk.py", "system/couchmix_system/bootdisk.py", 0o644),
        ("/usr/local/libexec/couchmix-data", "image/ab/data.py", 0o755),
        ("/usr/local/libexec/couchmix-dev-override", "image/ab/dev-override", 0o755),
        ("/usr/local/libexec/couchmix-deploy-inputs", "image/ab/deploy-inputs.py", 0o755),
        ("/usr/local/share/couchmix/image-inputs.json", None, 0o644),
        ("/usr/local/libexec/couchmix-firstboot", "image/firstboot/couchmix-firstboot", 0o755),
        (lib + "/board_slot.py", f"image/boards/{board}/slot.py", 0o644),
        *platform_files(board),
        (systemd + "/emergency.service.d/50-couchmix.conf", "system/updater/couchmix-update-emergency.conf", 0o644),
        (systemd + "/couchmix-boot-reveal.service", "system/updater/couchmix-boot-reveal.service", 0o644),
        ("/etc/systemd/logind.conf.d/50-couchmix-no-autovt.conf", "system/updater/couchmix-boot-logind.conf", 0o644),
        ("/etc/initramfs-tools/scripts/local-block/couchmix-root-wait", "image/initramfs/local-block/couchmix-root-wait", 0o755),
        ("/etc/initramfs-tools/scripts/init-bottom/couchmix-root-wait", "image/initramfs/init-bottom/couchmix-root-wait", 0o755),
        ("/etc/couchmix/update-keys/update-signers", None, 0o644),
    ]
    if board != "x86_64":
        files.append((systemd + "/couchmix-grow-data.service", "image/ab/couchmix-grow-data.service", 0o644))
        data = [row.split() for row in img.read("/etc/fstab", "").splitlines()
                if row.startswith("PARTLABEL=DATA ")]
        check("DATA grows before dependent mounts", len(data) == 1 and len(data[0]) == 6
              and "x-systemd.requires=couchmix-grow-data.service" in data[0][3].split(",")
              and data[0][5] == "0")
    for source, names in (("system/updater", ["apply", "earlyboot", "service"]),
                          ("console/updater", ["artifacts", "slots", "healthcheck"])):
        files.extend((f"{lib}/{name}.py", f"{source}/{name}.py", 0o644) for name in names)
    for unit in ("confirm", "deadline", "install", "rollback"):
        name = f"couchmix-update-{unit}.service"
        files.append((f"{systemd}/{name}", f"system/updater/{name}", 0o644))
        check(f"{name} enablement", bool(img.wanted(name)) == (unit in ("confirm", "deadline")))
    check("couchmix-boot-reveal.service not enabled (started on failure or through polkit)",
          not img.wanted("couchmix-boot-reveal.service"))
    for name in ("couchmix-data.service", "couchmix-profile.service", "couchmix-profile.path", "couchmix-wifi-restore.service"):
        files.append((f"{systemd}/{name}", f"image/ab/{name}", 0o644))
    check_root_files(img, repo, files)
    # The files alone do not protect the installation if a service or trust
    # directory is replaceable by the console user.
    protected = {Path(img.p(str(parent))) for path, _, _ in files for parent in Path(path).parents}
    app = Path(img.p("/opt/couchmix"))
    inputs = runpy.run_path(str(Path(repo, "image/ab/deploy-inputs.py")))["snapshot"]
    expected = inputs(app, "console")
    check("deploy baseline matches the shipped OS inputs", bool(expected) and
          img.read("/usr/local/share/couchmix/image-inputs.json", "").strip() == json.dumps(expected, sort_keys=True))
    protected.update((app, app.parent))
    protected.update(app.rglob("*"))
    insecure = []
    for path in protected:
        if not os.path.lexists(path):
            insecure.append(str(path.relative_to(img.root)))
            continue
        st = path.lstat()
        if st.st_uid != 0 or st.st_gid != 0 or (not path.is_symlink() and st.st_mode & 0o022):
            insecure.append(str(path.relative_to(img.root)))
    check("root-only update and installed code ownership", not insecure, ", ".join(sorted(insecure)[:8]))
    release = dict(line.split("=", 1) for line in img.read("/etc/couchmix-release").splitlines() if "=" in line)
    check("factory slot A metadata", release.get("SLOT") == "A"
          and re.fullmatch(r"[0-9a-f]{40}", release.get("REVISION", "")) is not None
          and re.fullmatch(r"\d+\.\d+\.\d+(?:-(?:beta|rc|dev|0\.dev)\.\d+)?", release.get("VERSION", "")) is not None)
    binds = [line.split() for line in img.read("/etc/fstab").splitlines() if line.startswith("/data/")]
    expected = {HOME, "/etc/NetworkManager/system-connections", "/etc/netplan", "/var/lib/NetworkManager",
                "/var/lib/bluetooth", "/var/lib/couchmix-devmode", "/etc/couchmix/devmode.conf",
                "/var/lib/systemd/rfkill", "/var/lib/systemd/linger", "/var/lib/systemd/timesync", "/var/log/journal"}
    check("persistent bind mounts depend on DATA initialization",
          expected == {fields[1] for fields in binds if len(fields) >= 4
                       and {"bind", "x-systemd.requires=couchmix-data.service"} <= set(fields[3].split(","))})
    check("zstd available for OTA", img.run("zstd", "--version").returncode == 0)


def packaged(path):
    """Match the application source exclusions in mmdebstrap.sh."""
    tree, _, relative = path.partition("/")
    *dirs, name = relative.split("/")
    if tree not in ("console", "launcher", "system") or not name:
        return False
    if "tests" in dirs or "__pycache__" in dirs:
        return False
    if tree in ("console", "system") and "sim" in dirs:
        return False
    if tree in ("console", "launcher") and "results" in dirs:
        return False
    if tree == "system" and dirs and dirs[0] == "pi":
        return False
    if tree == "console":
        if dirs and dirs[0] in ("bench", "carts", "web-runtime"):
            return False
        if name.startswith("test_") and name.endswith(".py"):
            return False
        return path not in ("console/bt/Dockerfile.test", "console/bt/run-tests.sh", "console/runner/couchmix-shim.so",
                            "console/runner/couchmix-wlproxy", "console/runner/couchmix-audio-fader",
                            "console/runner/couchmix-hw-bench", "console/runner/libVkLayer_couchmix_vram.so")
    return True


def check_git_files(img, git_files):
    """Check the payload on every build and compare with Git when available."""
    trees = {"console": "couchmix-console", "launcher": "couchmix-launcher", "system": "couchmix-system"}
    have = set()
    for src, dest in trees.items():
        top = img.p(img.code(src))
        for d, _, fs in os.walk(top):
            for f in fs:
                rel = os.path.relpath(os.path.join(d, f), top)
                if rel != "REVISION":
                    have.add(f"{src}/{rel}")
    excluded = sorted(path for path in have if not packaged(path))
    check("development files excluded from the installed code", not excluded, ", ".join(excluded[:8]))
    if not git_files:
        return
    with open(git_files) as files:
        want = {path for path in files.read().splitlines() if packaged(path)}
    extra, missing = sorted(have - want), sorted(want - have)
    check("Couchmix's code is git's files at its revision", not extra and not missing,
          f"{len(have)} files" if not extra and not missing else
          f"not git's: {' '.join(extra[:8])}; missing: {' '.join(missing[:8])}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root")
    ap.add_argument("--boot")
    ap.add_argument("--card", help="the card's own partition (rk3588), if not --boot")
    ap.add_argument("--repo")
    ap.add_argument("--records")
    ap.add_argument("--git-files")
    a = ap.parse_args()
    if not (a.root and a.boot and a.repo):
        ap.error("--root, --boot and --repo")
    img = Image(a.root, a.boot, a.card)
    boards = load_boards(a.repo)
    board = image_board(img)
    family = image_family(img)
    if board not in boards or family != boards[board]["BOARD_FAMILY"]:
        raise SystemExit(f"FAIL unsupported board and family in /etc/couchmix-release: {board} ({family})")
    print(f"-- board: {board} ({family})")
    print("-- user"); check_user(img)
    print("-- units"); check_units(img)
    print("-- session"); check_session(img, a.repo)
    print("-- itch.io"); check_itch(img, a.repo)
    print("-- code"); check_code(img); check_git_files(img, a.git_files)
    print("-- system"); check_system(img, a.repo, family)
    print("-- packages"); check_packages(img, a.repo, family)
    check("A/B disk layout", "LAYOUT=ab" in img.read("/etc/couchmix-release").splitlines())
    check_ab(img, a.repo, board)
    check_game_network(img)
    check_unified(img, a.repo, board, a.records)
    fails = results.count("FAIL")
    print(f"\n{len(results)} checks: {results.count('PASS')} passed, {fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
