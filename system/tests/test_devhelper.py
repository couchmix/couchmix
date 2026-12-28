#!/usr/bin/env python3
"""Developer mode's root helper (couchmix_system/devhelper.py), as far
as it goes without root: which public keys it takes, the key
added to authorized_keys and nothing lost, the sudo rule visudo checks, and
on, off, extras and boot over a pretend root filesystem with every command
recorded (boot's default on, at a console's first boot, and never again once
it has a state), a console setup.sh set up (or whose user can sudo) left as
it is. The two tiers: developer mode with no sudo, system access only from
the card's couchmix-system-dev, a console from before them kept as it was
until off. The card's other files: its pairing secret and its Wi-Fi
network, each taken once and wiped from the card.
The real thing, root and all, is system/sim/devmode/run.py's, in Docker.

Standard library only (ssh-keygen and visudo where there are some):

  python3 -m unittest tests.test_devhelper      (from system/)
"""

import base64
import contextlib
import json
import os
import pwd
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from couchmix_system import devhelper  # noqa: E402
from couchmix_system.devhelper import Failed, Helper, Paths, Refused, parse_key  # noqa: E402

SSH_KEYGEN = shutil.which("ssh-keygen")
VISUDO = shutil.which("visudo") or ("/usr/sbin/visudo" if os.path.exists("/usr/sbin/visudo") else None)


def wire(*fields):
    return b"".join(len(f).to_bytes(4, "big") + f for f in fields)


def line(*fields, kind=None, comment="me@mac"):
    kind = kind or fields[0].decode()
    return f"{kind} {base64.b64encode(wire(*fields)).decode()} {comment}".strip()


ED = line(b"ssh-ed25519", bytes(range(32)))
ECDSA = line(b"ecdsa-sha2-nistp256", b"nistp256", b"\x04" + bytes(64))
RSA = line(b"ssh-rsa", b"\x01\x00\x01", b"\x00" + b"\xc3" * 256)  # 2048 bits


def keygen(tmp, kind, bits=None):
    path = os.path.join(tmp, f"id_{kind}{bits or ''}")
    subprocess.run([SSH_KEYGEN, "-q", "-t", kind, *(["-b", str(bits)] if bits else []), "-N", "", "-C",
                    f"{kind}@test", "-f", path], check=True)
    with open(path + ".pub") as f:
        return f.read().strip(), path


class Keys(unittest.TestCase):
    def test_ed25519_ecdsa_and_rsa(self):
        for text, kind in ((ED, "ssh-ed25519"), (ECDSA, "ecdsa-sha2-nistp256"), (RSA, "ssh-rsa")):
            k = parse_key(text)
            self.assertEqual((k.kind, k.comment), (kind, "me@mac"))
            self.assertEqual(k.line(), text, "written as it was, when it was clean")

    @unittest.skipIf(SSH_KEYGEN is None, "no ssh-keygen")
    def test_real_keys_and_their_fingerprints(self):
        tmp = tempfile.mkdtemp(prefix="couchmix-keys-")
        self.addCleanup(shutil.rmtree, tmp)
        for kind, bits in (("ed25519", None), ("ecdsa", 256), ("ecdsa", 384), ("ecdsa", 521), ("rsa", 3072)):
            text, path = keygen(tmp, kind, bits)
            k = parse_key(text + "\n")
            self.assertEqual(k.line(), text)
            fp = subprocess.run([SSH_KEYGEN, "-lf", path + ".pub"], capture_output=True, text=True).stdout.split()[1]
            self.assertEqual(k.fingerprint(), fp, kind)

    def test_what_isnt_a_plain_public_key(self):
        bad = {
            "": "no key",
            "   ": "no key",
            'command="rm -rf /" ' + ED: "not an ed25519",  # options before it
            "from=\"10.0.0.1\" " + ED: "not an ed25519",
            ED.replace("ssh-ed25519", "ssh-dss"): "not an ed25519",
            line(b"sk-ssh-ed25519@openssh.com", bytes(32), b"ssh:"): "not an ed25519",  # a hardware key
            line(b"ssh-ed25519-cert-v01@openssh.com", bytes(32)): "not an ed25519",  # a certificate
            "ssh-ed25519": "no key after",
            "ssh-ed25519 !!!!": "base64",
            "ssh-ed25519 QUJD": "cut short",  # "ABC"
            line(b"ssh-rsa", bytes(range(32)), kind="ssh-ed25519"): "doesn't match",
            line(b"ssh-ed25519", bytes(31)): "not an ed25519 key",
            line(b"ssh-ed25519", bytes(32), b"more"): "not an ed25519 key",
            line(b"ecdsa-sha2-nistp256", b"nistp384", b"\x04" + bytes(64)): "not an ECDSA",
            line(b"ecdsa-sha2-nistp256", b"nistp256", b"\x02" + bytes(32)): "not an ECDSA",
            line(b"ssh-rsa", b"\x01\x00\x01", b"\x00" + b"\xc3" * 128): "1024 bits",
            line(b"ssh-rsa", b"\x01\x00\x00", b"\x00" + b"\xc3" * 256): "not an RSA",  # even e
            ED + "\nssh-ed25519 AAAA": "control characters",
            ED.replace(" me@mac", " me\x1b[2J@mac"): "control characters",
            "ssh-ed25519 " + "A" * 20000: "too long",
        }
        for text, why in bad.items():
            with self.assertRaises(ValueError, msg=repr(text[:60])) as e:
                parse_key(text)
            self.assertIn(why, str(e.exception), repr(text[:60]))

    def test_the_comment_is_cleaned(self):
        k = parse_key(ED.replace("me@mac", "me@mac   and a café ☕ " + "x" * 200))
        self.assertTrue(k.comment.startswith("me@mac   and a caf"), k.comment)
        self.assertLessEqual(len(k.comment), devhelper.COMMENT_MAX)
        self.assertTrue(all(0x20 <= ord(c) < 0x7f for c in k.comment))
        self.assertEqual(parse_key(ED.rsplit(" ", 1)[0]).comment, "")
        self.assertEqual(parse_key("\t" + ED + "  \r\n").line(), ED)


class AuthorizedKeys(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="couchmix-home-")
        self.addCleanup(shutil.rmtree, self.home)
        self.path = os.path.join(self.home, ".ssh", "authorized_keys")

    def read(self):
        with open(self.path, "rb") as f:
            return f.read()

    def test_a_new_file_and_its_directory(self):
        self.assertTrue(devhelper.add_key(self.path, parse_key(ED)))
        self.assertEqual(self.read(), ED.encode() + b"\n")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.path)).st_mode), 0o700)
        self.assertEqual(devhelper.count_keys(self.path), 1)

    def test_whats_there_is_kept_byte_for_byte(self):
        os.makedirs(os.path.dirname(self.path), mode=0o700)
        old = b'# mine\nfrom="10.0.0.0/8" ' + RSA.encode() + b"\n\nssh-ed25519 AAAAbroken old"  # no newline at the end
        with open(self.path, "wb") as f:
            f.write(old)
        self.assertTrue(devhelper.add_key(self.path, parse_key(ECDSA)))
        self.assertEqual(self.read(), old + b"\n" + ECDSA.encode() + b"\n")
        self.assertEqual(devhelper.count_keys(self.path), 3, "the option line and the broken one count too")
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.path))], ["authorized_keys"], "no leftovers")

    def test_a_key_thats_there_already_isnt_added_again(self):
        devhelper.add_key(self.path, parse_key(ED))
        self.assertFalse(devhelper.add_key(self.path, parse_key(ED.replace("me@mac", "another comment"))))
        self.assertEqual(self.read(), ED.encode() + b"\n")

    def test_review_and_revoke_include_options_and_remove_duplicate_credentials_only(self):
        os.makedirs(os.path.dirname(self.path), mode=0o700)
        other = b'# my keys\r\nssh-ed25519 AAAAbroken \xff\n\n' + RSA.encode() + b"\n"
        with open(self.path, "wb") as f:
            f.write(ED.encode() + b"\n" + other + b'command="echo \\"test key\\"",restrict ' + ED.encode())
        fp = parse_key(ED).fingerprint()
        self.assertEqual(devhelper.installed_keys(self.path), {fp: "me@mac", parse_key(RSA).fingerprint(): "me@mac"})
        self.assertTrue(devhelper.revoke_key(self.path, fp))
        self.assertEqual(self.read(), other)
        self.assertFalse(devhelper.revoke_key(self.path, fp))
        self.assertEqual(self.read(), other)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_review_never_follows_a_link_or_opens_a_pipe_for_reading(self):
        os.makedirs(os.path.dirname(self.path), mode=0o700)
        self.assertEqual(devhelper.installed_keys(self.path), {})
        os.symlink(self.path + ".target", self.path)
        with self.assertRaises(OSError):
            devhelper.revoke_key(self.path, parse_key(ED).fingerprint())
        os.remove(self.path)
        os.mkfifo(self.path)
        with self.assertRaises(OSError):
            devhelper.installed_keys(self.path)


@unittest.skipIf(VISUDO is None, "no visudo")
class Sudoers(unittest.TestCase):
    def test_visudo_takes_the_rule(self):
        tmp = tempfile.mkdtemp(prefix="couchmix-sudo-")
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "couchmix-dev")
        with open(path, "w") as f:
            f.write(devhelper.sudoers_text("couchmix"))
        os.chmod(path, 0o440)
        r = subprocess.run([VISUDO, "-cf", path], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("couchmix ALL=(ALL:ALL) NOPASSWD: ALL\n", devhelper.sudoers_text("couchmix"))


class Run:
    """subprocess.run's stand-in: records every command and answers from
    replies ({first words: (rc, out, err)})."""

    def __init__(self):
        self.calls = []
        self.replies = {}
        self.hooks = {}  # {first words: fn(args)}: run before the command is answered

    def __call__(self, args, **kw):
        self.calls.append(list(args))
        for n in (3, 2, 1):
            if tuple(args[:n]) in self.hooks:
                self.hooks[tuple(args[:n])](args)
        for n in (3, 2, 1):
            if tuple(args[:n]) in self.replies:
                rc, out, err = self.replies[tuple(args[:n])]
                return subprocess.CompletedProcess(args, rc, out, err)
        return subprocess.CompletedProcess(args, 0, "", "")

    def ran(self, *prefix):
        return [c for c in self.calls if c[:len(prefix)] == list(prefix)]


class HelperBase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="couchmix-root-")
        self.addCleanup(shutil.rmtree, self.root)
        self.paths = Paths(self.root)
        self.boot_key = os.path.join(self.paths.boot_dirs[0], devhelper.CARD_KEY)
        self.me = pwd.getpwuid(os.getuid()).pw_name
        self.home = os.path.join(self.root, "home")
        os.makedirs(self.home)
        self.run = Run()
        self.said = []
        self.groups = []  # the sudo group's members
        self.journal = []  # systemd-journal's

    def helper(self):
        h = Helper(self.paths, run=self.run, user=self.me, as_user=lambda fn: fn(), groups=self.groups,
                   out=self.said.append, clock=lambda: 1_790_000_000)
        h.home = lambda: self.home
        h.group_members = lambda name: self.journal if name == "systemd-journal" else None
        return h

    def keys(self):
        return os.path.join(self.home, ".ssh", "authorized_keys")

    def exists(self, path):
        return os.path.exists(path)

    def state(self):
        with open(self.paths.state) as f:
            return json.load(f)

    def mark(self):
        os.makedirs(os.path.dirname(self.paths.marker), exist_ok=True)
        with open(self.paths.marker, "w") as f:
            f.write("# setup.sh\n")


class On(HelperBase):
    def test_on_installs_extras_after_reading_null_extras(self):
        helper = self.helper()
        helper.save({"on": True, "system": True, "system_how": "card", "extras": None})
        self.assertEqual(helper.status()["extras"], {"state": "none"})
        helper.on()
        self.assertEqual(self.state()["extras"]["state"], "installed")

    def test_on_is_ssh_alone_no_sudo_no_extras(self):
        """Developer mode, for making games: the console's user stays a user."""
        self.assertEqual(self.helper().on(), "on")
        self.assertTrue(self.exists(self.paths.sshd_conf))
        self.assertFalse(self.exists(self.paths.sudoers))
        self.assertEqual(self.run.ran("visudo"), [])
        self.assertEqual(self.run.ran("gpasswd"), [])
        self.assertFalse(self.exists(os.path.join(self.home, ".config", "couchmix", "reboot-dry-run")))
        s = self.state()
        self.assertEqual((s["on"], s["how"], s["system"], s["system_how"], s["extras"]),
                         (True, "ui", False, None, {"state": "none"}))
        st = self.helper().status()
        self.assertEqual((st["system"], st["system_how"], st["sudoers"]), (False, None, False))

    def test_on_with_system_access_writes_ssh_and_sudo_and_installs_the_extras(self):
        self.assertEqual(self.helper().on(system=True), "on")
        with open(self.paths.sshd_conf) as f:
            conf = f.read()
        for want in ("PasswordAuthentication no", "KbdInteractiveAuthentication no", "PermitRootLogin no",
                     f"AllowUsers {self.me}", "AuthenticationMethods publickey",
                     "ClientAliveInterval 60", "ClientAliveCountMax 15"):  # a laptop that's gone
            self.assertIn(want + "\n", conf)
        self.assertIn("AuthorizedKeysFile .ssh/authorized_keys\n", conf, "not authorized_keys2 too, as by default")
        self.assertTrue(os.path.basename(self.paths.sshd_conf).startswith("00-"), "first, so its values win")
        with open(self.paths.sudoers) as f:
            self.assertIn(f"{self.me} ALL=(ALL:ALL) NOPASSWD: ALL\n", f.read())
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.sudoers).st_mode), 0o440)
        visudo = self.run.ran("visudo")
        self.assertEqual(len(visudo), 1)
        self.assertTrue(os.path.basename(visudo[0][2]).startswith("."), "checked as a dot file sudo skips")
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.paths.sudoers))], ["couchmix-dev"])
        self.assertEqual(self.run.ran("systemctl"),
                         [["systemctl", "enable", "ssh.service"], ["systemctl", "reload-or-restart", "ssh.service"]])
        self.assertLess(self.run.calls.index(["sshd", "-t"]),
                        self.run.calls.index(["systemctl", "enable", "ssh.service"]))
        s = self.state()
        self.assertEqual((s["on"], s["how"], s["since"], s["extras"]["state"], s["system"], s["system_how"]),
                         (True, "ui", 1_790_000_000, "installed", True, "card"))
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.state).st_mode), 0o644, "couchmix-system reads it")
        self.assertEqual(devhelper.system_access(s), (True, "card"))

    def test_on_from_the_tv_keeps_system_access_as_it_is_and_never_writes_sudo(self):
        self.helper().on(system=True)
        self.run.calls.clear()
        self.assertEqual(self.helper().on(), "on")
        self.assertEqual(self.run.ran("visudo"), [], "not written again")
        self.assertTrue(self.exists(self.paths.sudoers))
        self.assertEqual((self.state()["system"], self.state()["system_how"]), (True, "card"))
        # Taken away by hand meanwhile: the TV doesn't bring it back.
        os.remove(self.paths.sudoers)
        self.helper().on()
        self.assertFalse(self.exists(self.paths.sudoers))
        self.assertEqual(self.run.ran("visudo"), [])

    def test_a_stale_sudo_rule_goes_when_system_access_is_off(self):
        os.makedirs(os.path.dirname(self.paths.sudoers))
        self.helper().save({"on": True, "how": "ui", "system": False, "extras": {"state": "none"}})
        with open(self.paths.sudoers, "w") as f:
            f.write("couchmix ALL=(ALL:ALL) NOPASSWD: ALL\n")
        self.helper().on()
        self.assertFalse(self.exists(self.paths.sudoers))

    def test_main_on_is_developer_mode_alone(self):
        """couchmix-devmode@on, which polkit lets the console's user start:
        never system access."""
        from unittest import mock
        with mock.patch.object(os, "geteuid", return_value=0), \
                mock.patch.object(devhelper, "Helper") as mock_cls, \
                mock.patch.object(devhelper.signal, "signal"):
            self.assertEqual(devhelper.main(["on"]), 0)
        mock_cls.return_value.on.assert_called_once_with()

    def test_sshd_refusing_its_config_leaves_it_all_off(self):
        self.run.replies[("sshd", "-t")] = (255, "", "line 9: Bad configuration option: Nope")
        with self.assertRaises(Failed) as e:
            self.helper().on()
        self.assertIn("Bad configuration option", str(e.exception))
        self.assertFalse(self.exists(self.paths.sshd_conf))
        self.assertFalse(self.exists(self.paths.sudoers))
        self.assertEqual(self.run.ran("systemctl", "enable"), [])
        self.assertFalse(self.helper().status()["on"])

    def test_visudo_refusing_leaves_no_rule_and_no_ssh(self):
        self.run.replies[("visudo",)] = (1, "", "syntax error")
        with self.assertRaises(Failed):
            self.helper().on(system=True)
        self.assertFalse(self.exists(self.paths.sudoers))
        self.assertFalse(self.exists(self.paths.sshd_conf))
        self.assertIn(["systemctl", "disable", "--now", "ssh.service"], self.run.calls)
        self.assertEqual(os.listdir(os.path.dirname(self.paths.sudoers)), [], "nor the file it checked")

    def test_on_again_keeps_its_since_and_doesnt_install_twice(self):
        self.helper().on(system=True)
        s = self.state()
        s["extras"] = {"state": "installed", "dry_run": True, "groups": ["systemd-journal"]}
        self.helper().save(s)
        self.run.calls.clear()
        self.helper().on(how="boot")
        s = self.state()
        self.assertEqual((s["how"], s["since"], s["extras"]["state"]), ("ui", 1_790_000_000, "installed"))
        self.assertEqual(self.run.ran("gpasswd"), [])

    def test_a_setup_sh_console_is_left_as_it_is(self):
        self.mark()
        h = self.helper()
        self.assertEqual(h.on(), "locked")
        self.assertEqual(self.run.calls, [], "not a single command")
        self.assertFalse(self.exists(self.paths.sshd_conf) or self.exists(self.paths.sudoers))
        st = h.status()
        self.assertEqual((st["on"], st["locked"], st["system"], st["system_how"]), (True, "setup.sh", True, "setup.sh"))
        self.assertEqual(h.on(system=True), "locked")
        self.assertEqual(self.run.calls, [], "nor for system access")

    def test_so_is_one_whose_user_can_sudo(self):
        self.groups.append(self.me)
        self.assertEqual(self.helper().on(), "locked")
        self.assertEqual(self.run.calls, [])
        st = self.helper().status()
        self.assertEqual((st["locked"], st["system"], st["system_how"]), ("sudo group", True, "sudo group"))


class Extras(HelperBase):
    """System access's: developer mode alone has none (On)."""

    def test_only_whats_missing_and_its_written_down(self):
        self.helper().on(system=True)
        x = self.state()["extras"]
        self.assertEqual(x["groups"], ["systemd-journal"], "the bench reads the journal")
        self.assertIn(["gpasswd", "-a", self.me, "systemd-journal"], self.run.calls)
        self.assertTrue(x["dry_run"])
        self.assertTrue(self.exists(os.path.join(self.home, ".config", "couchmix", "reboot-dry-run")))
        self.assertIsNone(x["error"])

    def test_a_failure_is_said_and_the_rest_still_goes(self):
        open(os.path.join(self.home, ".config"), "w").close()  # no ~/.config/couchmix to make
        h = self.helper()

        def as_user(fn):  # as drop_to_user says the child's exception
            try:
                return fn()
            except OSError as e:
                raise Failed(str(e))
        h.as_user = as_user
        h.on(system=True)
        self.assertEqual(self.state()["extras"]["state"], "failed")
        x = self.state()["extras"]
        self.assertIn("reboot dry run", x["error"])
        self.assertEqual(x["groups"], ["systemd-journal"])
        self.assertIn(["gpasswd", "-a", self.me, "systemd-journal"], self.run.calls)

    def test_a_dry_run_already_there_stays(self):
        dry = os.path.join(self.home, ".config", "couchmix", "reboot-dry-run")
        os.makedirs(os.path.dirname(dry))
        open(dry, "w").close()
        self.helper().on(system=True)
        self.assertFalse(self.state()["extras"]["dry_run"])
        self.helper().off()
        self.assertTrue(self.exists(dry), "not developer mode's to take away")

    def test_a_journal_reader_already_isnt_added_or_taken_out(self):
        self.journal.append(self.me)
        self.helper().on(system=True)
        self.assertNotIn("groups", self.state()["extras"])
        self.helper().off()
        self.assertEqual(self.run.ran("gpasswd"), [])

    def test_whats_written_down_comes_before_its_made(self):
        """Stopped at any point (for example by a power cut),
        what was made is in the state already: the dry run and the
        group."""
        seen = {}

        def at(what):
            def look(args):
                if what not in seen:
                    seen[what] = json.loads(json.dumps(self.state()["extras"]))
            return look
        self.run.hooks[("gpasswd", "-a")] = at("group")
        self.helper().on(system=True)
        self.assertTrue(seen["group"]["dry_run"])
        self.assertEqual(seen["group"]["groups"], ["systemd-journal"])

class Off(HelperBase):
    def on_with_everything(self):
        self.helper().on(system=True)
        devhelper.add_key(self.keys(), parse_key(ED))
        self.run.calls.clear()

    def test_off_takes_it_all_away(self):
        self.on_with_everything()
        h = self.helper()
        self.assertEqual(h.off(), "off")
        for p in (self.keys(), self.paths.sudoers, self.paths.sshd_conf,
                  os.path.join(self.home, ".config", "couchmix", "reboot-dry-run")):
            self.assertFalse(self.exists(p), p)
        self.assertIn(["systemctl", "disable", "--now", "ssh.service"], self.run.calls)
        self.assertIn(["pkill", "-x", "sshd-session"], self.run.calls)
        self.assertIn(["gpasswd", "-d", self.me, "systemd-journal"], self.run.calls)
        s = self.state()
        self.assertEqual((s["on"], s["extras"], s["system"], s["system_how"]), (False, {"state": "none"}, False, None))
        self.assertEqual(devhelper.system_access(s), (False, None))

    def test_extras_stopped_part_way_are_taken_away_too(self):
        """Off during the extras (or a power cut) takes away what they
        had made so far."""

        def killed(args):  # power lost, as the group is joined
            raise SystemExit("SIGTERM")
        self.run.hooks[("gpasswd", "-a")] = killed
        with self.assertRaises(SystemExit):
            self.helper().on(system=True)
        self.run.calls.clear()
        self.helper().off()
        self.assertFalse(self.exists(os.path.join(self.home, ".config", "couchmix", "reboot-dry-run")))
        self.assertIn(["gpasswd", "-d", self.me, "systemd-journal"], self.run.calls)
        # And a later on starts afresh: the group is joined, and written down, again.
        self.run.hooks.clear()
        self.helper().on(system=True)
        self.assertEqual(self.state()["extras"]["groups"], ["systemd-journal"])

    def test_authorized_keys2_goes_too(self):
        """sshd reads it unless told not to; the drop-in tells it, and off
        takes it away anyway, so no key outlives off for the next on."""
        self.on_with_everything()
        with open(self.keys() + "2", "w") as f:
            f.write(RSA + "\n")
        self.helper().off()
        self.assertFalse(self.exists(self.keys() + "2"))

    def test_off_revokes_sudo_and_ssh_before_removing_keys(self):
        self.on_with_everything()
        events = []
        h = self.helper()
        orig_ssh_off = h.ssh_off
        orig_remove_keys_fn = h.remove_keys_fn

        def tracked_ssh_off():
            self.assertFalse(self.exists(self.paths.sudoers), "sudoers unlinked before ssh_off")
            events.append("ssh_off")
            orig_ssh_off()

        def tracked_remove_keys_fn():
            fn = orig_remove_keys_fn()

            def run():
                self.assertFalse(self.exists(self.paths.sudoers), "sudoers unlinked before key removal")
                self.assertIn("ssh_off", events, "ssh_off ran before key removal")
                events.append("remove_keys")
                return fn()

            return run

        h.ssh_off = tracked_ssh_off
        h.remove_keys_fn = tracked_remove_keys_fn
        self.assertEqual(h.off(), "off")
        self.assertEqual(events, ["ssh_off", "remove_keys"])

    def test_off_finishes_cleanup_when_authorized_keys_permissions_are_broken(self):
        # 1) Read-only ~/.ssh causes unprivileged remove to fail; root fallback cleans keys & finishes off.
        self.on_with_everything()
        ssh_dir = os.path.dirname(self.keys())
        os.chmod(ssh_dir, 0o500)
        self.addCleanup(lambda: os.path.isdir(ssh_dir) and not os.path.islink(ssh_dir) and os.chmod(ssh_dir, 0o700))
        h = self.helper()
        self.assertEqual(h.off(), "off")
        self.assertFalse(self.exists(self.paths.sudoers))
        self.assertFalse(self.exists(self.paths.sshd_conf))
        self.assertFalse(self.exists(self.keys()))
        self.assertEqual((self.state()["on"], self.state()["turning_off"], self.state()["error"]),
                         (False, False, None))
        # 2) Even if ~/.ssh was replaced with a symlink (O_NOFOLLOW refuses traversal), off never follows the
        # symlink, still runs extras_off, and resets state.json to on=False with the error recorded.
        self.on_with_everything()
        victim_dir = os.path.join(self.root, "outside")
        os.makedirs(victim_dir)
        victim_key = os.path.join(victim_dir, "authorized_keys")
        with open(victim_key, "w") as f:
            f.write("keep me\n")
        shutil.rmtree(ssh_dir)
        os.symlink(victim_dir, ssh_dir)
        h2 = self.helper()
        h2.remove_keys_fn = lambda: (lambda: (_ for _ in ()).throw(PermissionError("permission denied")))
        self.assertEqual(h2.off(), "off")
        self.assertTrue(os.path.exists(victim_key), "symlink target was not touched")
        self.assertFalse(self.exists(self.paths.sudoers))
        self.assertFalse(self.exists(self.paths.sshd_conf))
        st = self.state()
        self.assertEqual((st["on"], st["turning_off"], st["extras"]), (False, False, {"state": "none"}))
        self.assertIn("couldn't remove authorized_keys", st["error"])

    def test_main_ignores_sighup_for_root_verbs(self):
        import signal as sig_mod
        from unittest import mock
        calls = []
        old_handler = sig_mod.getsignal(sig_mod.SIGHUP)
        self.addCleanup(sig_mod.signal, sig_mod.SIGHUP, old_handler)
        with mock.patch.object(os, "geteuid", return_value=0), \
             mock.patch.object(devhelper, "Helper") as mock_cls:
            mock_cls.return_value.off.side_effect = lambda: calls.append(sig_mod.getsignal(sig_mod.SIGHUP))
            self.assertEqual(devhelper.main(["off"]), 0)
        self.assertEqual(calls, [sig_mod.SIG_IGN])

    def test_a_setup_sh_console_refuses_and_nothing_happens(self):
        self.on_with_everything()
        self.mark()
        with self.assertRaises(Refused) as e:
            self.helper().off()
        self.assertIn("stays on", str(e.exception))
        self.assertEqual(self.run.calls, [])
        for p in (self.keys(), self.paths.sudoers, self.paths.sshd_conf):
            self.assertTrue(self.exists(p), p)

    def test_and_one_whose_user_can_sudo(self):
        self.groups.append(self.me)
        devhelper.add_key(self.keys(), parse_key(ED))
        with self.assertRaises(Refused):
            self.helper().off()
        self.assertEqual(self.run.calls, [])
        self.assertTrue(self.exists(self.keys()))

    def test_main_takes_its_verbs_only(self):
        import io
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(devhelper.main(["sideways"]), 2)
        self.assertIn("usage", err.getvalue())


class Boot(HelperBase):
    def put(self, text):
        os.makedirs(os.path.dirname(self.boot_key), exist_ok=True)
        with open(self.boot_key, "w") as f:
            f.write(text)

    def test_the_key_goes_in_and_developer_mode_goes_on(self):
        self.put("# my Mac\n\n" + ECDSA + "\n" + ED + "\n")
        self.assertEqual(self.helper().boot(), "on")
        with open(self.keys()) as f:
            self.assertEqual(f.read(), ECDSA + "\n", "the first key only")
        self.assertFalse(self.exists(self.boot_key))
        self.assertTrue(self.exists(self.boot_key + ".used"))
        self.assertEqual((self.state()["how"], self.state()["system"]), ("boot", False))
        self.assertFalse(self.exists(self.paths.sudoers), "a key is developer mode, not system access")
        self.assertIn(["systemctl", "reload-or-restart", "--no-block", "ssh.service"], self.run.calls,
                      "not waited for, from inside the boot")

    def test_a_file_with_no_key(self):
        self.put('command="x" ' + ED + "\nnot a key\n")
        with self.assertRaises(Failed):
            self.helper().boot()
        self.assertTrue(self.exists(self.boot_key + ".bad"))
        self.assertFalse(self.exists(self.keys()))
        self.assertFalse(self.exists(self.paths.sudoers))
        self.assertEqual(self.state()["how"], "default")

    def test_bad_key_still_reconciles_a_new_slot(self):
        os.makedirs(os.path.dirname(self.paths.override))
        open(self.paths.override, "w").close()
        self.helper().on(system=True)
        os.unlink(self.paths.sudoers)
        self.put("not a key\n")
        with self.assertRaisesRegex(Failed, "no public key"):
            self.helper().boot()
        self.assertTrue(self.exists(self.paths.sudoers))
        self.assertFalse(self.exists(self.keys()))

    def test_on_a_setup_sh_console_only_the_key(self):
        self.mark()
        self.put(ED + "\n")
        self.assertEqual(self.helper().boot(), "locked")
        self.assertTrue(self.exists(self.keys()))
        self.assertFalse(self.exists(self.paths.sudoers) or self.exists(self.paths.sshd_conf))
        self.assertEqual(self.run.calls, [])
        self.assertTrue(self.exists(self.boot_key + ".used"))

    def test_on_failing_still_renames_it(self):
        self.put(ED + "\n")
        self.run.replies[("sshd", "-t")] = (255, "", "bad")
        with self.assertRaises(Failed):
            self.helper().boot()
        self.assertTrue(self.exists(self.boot_key + ".used"), "never again at every boot")

    def test_boot_key_on_the_rock5c_images_card_partition(self):
        """The ROCK 5C image's own FAT partition (image/card-part.sh),
        mounted at /boot/couchmix-card: Armbian's /boot is ext4, which a
        computer can't write."""
        self.assertEqual(Paths("/").boot_dirs, ("/boot/firmware", "/boot/couchmix-card"))
        card = os.path.join(self.root, "boot", "couchmix-card", "couchmix-dev.pub")
        os.makedirs(os.path.dirname(card), exist_ok=True)
        with open(card, "w") as f:
            f.write(ED + "\n")
        self.assertEqual(self.helper().boot(), "on")
        with open(self.keys()) as f:
            self.assertEqual(f.read(), ED + "\n")
        self.assertTrue(self.exists(card + ".used"))
        self.assertFalse(self.exists(card))
        self.assertEqual(self.state()["how"], "boot")

    def test_a_file_in_boot_itself_is_not_the_cards(self):
        """Only the two card directories: /boot itself, ext4 on Armbian,
        isn't one."""
        alt = os.path.join(self.root, "boot", "couchmix-dev.pub")
        os.makedirs(os.path.dirname(alt), exist_ok=True)
        with open(alt, "w") as f:
            f.write(ED + "\n")
        self.assertIsNone(self.paths.boot_file(devhelper.CARD_KEY))

    def test_boot_unit_accepts_both_key_paths_without_requiring_firmware_mount(self):
        unit = os.path.join(os.path.dirname(HERE), "devmode", "couchmix-devmode-boot.service")
        with open(unit) as f:
            text = f.read()
        for name in ("couchmix-dev.pub", "couchmix-system-dev", "couchmix-dev.secret", "couchmix-wifi.json"):
            for d in ("/boot/firmware", "/boot/couchmix-card"):
                self.assertIn(f"ConditionPathExists=|{d}/{name}\n", text)
            self.assertNotIn(f"ConditionPathExists=|/boot/{name}\n", text)
        self.assertIn("Before=NetworkManager.service ssh.service\n", text,
                      "it reads the card's Wi-Fi network and sets up SSH before either starts")
        self.assertIn("After=local-fs.target", text)
        self.assertNotIn("RequiresMountsFor=/boot/firmware", text)
        self.assertNotIn("RequiresMountsFor=/boot/couchmix-card", text,
                         "the ROCK 5C's fstab line orders the mount before this, nofail")

    def test_boot_unit_also_runs_with_no_state_after_the_host_keys(self):
        unit = os.path.join(os.path.dirname(HERE), "devmode", "couchmix-devmode-boot.service")
        with open(unit) as f:
            text = f.read()
        self.assertIn("ConditionPathExists=|!/var/lib/couchmix-devmode/state.json\n", text,
                      "a trigger like the keys': any one of the three runs it")
        self.assertEqual(Paths("/").state, "/var/lib/couchmix-devmode/state.json")
        after = [ln for ln in text.splitlines() if ln.startswith("After=")]
        self.assertEqual(len(after), 1)
        for u in ("regenerate_ssh_host_keys.service", "couchmix-firstboot.service"):
            self.assertIn(u, after[0].split("=", 1)[1].split(), "sshd's host keys made first")


class DefaultOn(HelperBase):
    """No key on the boot partition: developer mode on by default, once."""

    def test_no_key_and_no_state_turns_it_on_without_the_extras(self):
        self.assertEqual(self.helper().boot(), "on")
        s = self.state()
        self.assertEqual((s["on"], s["how"], s["since"], s["extras"], s["system"]),
                         (True, "default", 1_790_000_000, {"state": "none"}, False))
        self.assertTrue(self.exists(self.paths.sshd_conf))
        self.assertFalse(self.exists(self.paths.sudoers), "developer mode alone: no sudo")
        self.assertIn(["ssh-keygen", "-A"], self.run.calls)
        self.assertEqual(self.run.ran("systemctl"),
                         [["systemctl", "enable", "ssh.service"],
                          ["systemctl", "reload-or-restart", "--no-block", "ssh.service"]],
                         "SSH starts without blocking boot")
        self.assertFalse(self.exists(self.keys()), "no key: the computer pairs for one")
        self.assertTrue(self.helper().status()["on"])

    def test_a_state_on_or_off_is_left_as_it_is(self):
        for on in (True, False):
            with self.subTest(on=on):
                self.run.calls.clear()
                s = {"on": on, "how": "ui" if on else None, "extras": {"state": "none"}}
                self.helper().save(s)
                self.assertEqual(self.helper().boot(), "left as it is")
                self.assertEqual(self.run.calls, [])
                self.assertEqual(self.state(), s)

    def test_off_once_and_it_never_comes_back_by_itself(self):
        self.helper().boot()
        self.assertEqual(self.helper().off(), "off")
        self.assertFalse(self.state()["on"], "off writes the state")
        self.run.calls.clear()
        self.assertEqual(self.helper().boot(), "left as it is")
        self.assertEqual(self.run.calls, [])
        self.assertFalse(self.exists(self.paths.sshd_conf) or self.exists(self.paths.sudoers))
        self.assertFalse(self.helper().status()["on"])

    def test_on_from_the_tv_after_that_is_developer_mode_alone(self):
        self.helper().boot()
        self.helper().off()
        self.run.calls.clear()
        self.assertEqual(self.helper().on(), "on")
        s = self.state()
        self.assertEqual((s["how"], s["extras"]["state"], s["system"]), ("ui", "none", False))
        self.assertFalse(self.exists(self.paths.sudoers))

    def test_a_failed_default_writes_no_state_and_is_tried_next_boot(self):
        self.run.replies[("sshd", "-t")] = (255, "", "bad")
        with self.assertRaises(Failed):
            self.helper().boot()
        self.assertFalse(self.exists(self.paths.state))
        self.assertFalse(self.exists(self.paths.sshd_conf) or self.exists(self.paths.sudoers))
        del self.run.replies[("sshd", "-t")]
        self.assertEqual(self.helper().boot(), "on")

    def test_a_key_still_turns_it_on_as_before(self):
        """Off, then the recovery key: on, how "boot", developer mode alone."""
        self.helper().save({"on": False, "extras": {"state": "none"}})
        os.makedirs(os.path.dirname(self.boot_key), exist_ok=True)
        with open(self.boot_key, "w") as f:
            f.write(ED + "\n")
        self.assertEqual(self.helper().boot(), "on")
        s = self.state()
        self.assertEqual((s["on"], s["how"], s["extras"]["state"], s["system"]), (True, "boot", "none", False))
        self.assertTrue(self.exists(self.keys()))
        self.assertTrue(self.exists(self.boot_key + ".used"))

    def test_a_setup_sh_console_gets_nothing(self):
        self.mark()
        self.assertEqual(self.helper().boot(), "locked")
        self.assertEqual(self.run.calls, [], "not a single command")
        self.assertFalse(self.exists(self.paths.state), "no state: it reads as on, for good, as before")
        self.assertFalse(self.exists(self.paths.sshd_conf) or self.exists(self.paths.sudoers))

    def test_nor_does_one_whose_user_can_sudo(self):
        self.groups.append(self.me)
        self.assertEqual(self.helper().boot(), "locked")
        self.assertEqual(self.run.calls, [])
        self.assertFalse(self.exists(self.paths.state))


class CardBase(HelperBase):
    def card(self, name, data=b"", where=("boot", "firmware")):
        """A file on the card's boot partition, and a second name for it
        (a hard link, outside the boot directory) that sees what's written
        over it after it's removed."""
        d = os.path.join(self.root, *where)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, name)
        with open(path, "wb") as f:
            f.write(data)
        peek = os.path.join(self.root, f"peek-{name}")
        os.link(path, peek)
        return path, peek

    def zeroed(self, peek, n):
        with open(peek, "rb") as f:
            return f.read() == bytes(n)

    def boot_files(self, where=("boot", "firmware")):
        d = os.path.join(self.root, *where)
        return sorted(os.listdir(d)) if os.path.isdir(d) else []


class SystemAccess(CardBase):
    """couchmix-system-dev on the card: the only way to system access."""

    def test_the_card_turns_on_developer_mode_with_sudo_and_the_extras(self):
        path, _ = self.card("couchmix-system-dev")
        self.assertEqual(self.helper().boot(), "on")
        s = self.state()
        self.assertEqual((s["on"], s["how"], s["system"], s["system_how"], s["extras"]["state"]),
                         (True, "boot", True, "card", "installed"))
        with open(self.paths.sudoers) as f:
            self.assertIn(f"{self.me} ALL=(ALL:ALL) NOPASSWD: ALL\n", f.read())
        self.assertEqual(len(self.run.ran("visudo")), 1)
        self.assertEqual(self.boot_files(), ["couchmix-system-dev.used"])
        st = self.helper().status()
        self.assertEqual((st["system"], st["system_how"]), (True, "card"))

    def test_on_the_rock5c_card_partition_too(self):
        self.card("couchmix-system-dev", where=("boot", "couchmix-card"))
        self.assertEqual(self.helper().boot(), "on")
        self.assertTrue(self.state()["system"])
        self.assertEqual(self.boot_files(("boot", "couchmix-card")), ["couchmix-system-dev.used"])

    def test_with_a_key(self):
        self.card("couchmix-dev.pub", (ED + "\n").encode())
        self.card("couchmix-system-dev")
        self.assertEqual(self.helper().boot(), "on")
        self.assertEqual(self.boot_files(), ["couchmix-dev.pub.used", "couchmix-system-dev.used"])
        self.assertTrue(self.exists(self.keys()) and self.exists(self.paths.sudoers))

    def test_key_on_a_new_slot_restores_existing_system_access(self):
        os.makedirs(os.path.dirname(self.paths.override))
        open(self.paths.override, "w").close()
        self.helper().on(system=True)
        os.unlink(self.paths.sudoers)
        self.run.calls.clear()
        self.card("couchmix-dev.pub", (ED + "\n").encode())
        self.helper().boot()
        self.assertTrue(self.exists(self.paths.sudoers))
        self.assertIn(["gpasswd", "-a", self.me, "systemd-journal"], self.run.calls)

    def test_added_to_developer_mode_thats_on_already(self):
        self.helper().boot()  # the default
        self.card("couchmix-system-dev")
        self.helper().boot()
        s = self.state()
        self.assertEqual((s["how"], s["system"], s["system_how"]), ("default", True, "card"))
        self.assertTrue(self.exists(self.paths.sudoers))

    def test_off_takes_it_away_and_on_from_the_tv_doesnt_bring_it_back(self):
        self.card("couchmix-system-dev")
        self.helper().boot()
        self.helper().off()
        self.assertFalse(self.exists(self.paths.sudoers))
        self.assertEqual((self.state()["system"], self.state()["system_how"]), (False, None))
        self.run.calls.clear()
        self.helper().on()
        self.assertFalse(self.exists(self.paths.sudoers))
        self.assertEqual(self.run.ran("visudo"), [])
        self.assertEqual(self.state()["extras"], {"state": "none"})

    def test_a_bad_key_beside_it_still_gives_system_access(self):
        self.card("couchmix-dev.pub", b"not a key\n")
        self.card("couchmix-system-dev")
        with self.assertRaises(Failed) as e:
            self.helper().boot()
        self.assertIn("no public key", str(e.exception))
        self.assertTrue(self.state()["system"])
        self.assertEqual(self.boot_files(), ["couchmix-dev.pub.bad", "couchmix-system-dev.used"])

    def test_on_failing_still_renames_it(self):
        self.card("couchmix-system-dev")
        self.run.replies[("sshd", "-t")] = (255, "", "bad")
        with self.assertRaises(Failed):
            self.helper().boot()
        self.assertEqual(self.boot_files(), ["couchmix-system-dev.used"], "never again at every boot")
        self.assertFalse(self.exists(self.paths.sudoers))

    def test_a_setup_sh_console_is_left_as_it_is(self):
        self.mark()
        self.card("couchmix-system-dev")
        self.assertEqual(self.helper().boot(), "locked")
        self.assertEqual(self.run.calls, [])
        self.assertEqual(self.boot_files(), ["couchmix-system-dev.used"])
        self.assertFalse(self.exists(self.paths.state))


SECRET = "0123456789abcdef" * 4


class CardSecret(CardBase):
    """couchmix-dev.secret: the user's while developer mode is on, the
    card's copy wiped."""

    def dest(self):
        return os.path.join(self.home, ".config", "couchmix", "dev-card-secret")

    def test_taken_with_the_key_and_wiped_from_the_card(self):
        self.card("couchmix-dev.pub", (ED + "\n").encode())
        _, peek = self.card("couchmix-dev.secret", (SECRET + "\n").encode())
        self.assertEqual(self.helper().boot(), "on")
        with open(self.dest()) as f:
            self.assertEqual(f.read(), SECRET + "\n")
        self.assertEqual(stat.S_IMODE(os.stat(self.dest()).st_mode), 0o600)
        self.assertEqual(os.listdir(os.path.dirname(self.dest())), ["dev-card-secret"], "no leftovers")
        self.assertEqual(self.boot_files(), ["couchmix-dev.pub.used"], "the card's copy gone")
        self.assertTrue(self.zeroed(peek, 65), "and overwritten first")
        self.assertFalse(any(SECRET in " ".join(c) for c in self.run.calls))
        self.assertFalse(any(SECRET in m for m in self.said), "never said")

    def test_taken_at_the_first_boot_with_crlf(self):
        self.card("couchmix-dev.secret", (SECRET + "\r\n").encode())
        self.assertEqual(self.helper().boot(), "on")
        with open(self.dest()) as f:
            self.assertEqual(f.read(), SECRET + "\n")

    def test_not_taken_while_developer_mode_is_off(self):
        self.helper().save({"on": False, "extras": {"state": "none"}})
        _, peek = self.card("couchmix-dev.secret", SECRET.encode())
        self.assertEqual(self.helper().boot(), "left as it is")
        self.assertFalse(self.exists(self.dest()))
        self.assertEqual(self.boot_files(), [], "removed from the card all the same")
        self.assertTrue(self.zeroed(peek, 64))

    def test_on_a_setup_sh_console_its_taken(self):
        self.mark()
        self.card("couchmix-dev.secret", SECRET.encode())
        self.assertEqual(self.helper().boot(), "locked")
        self.assertTrue(self.exists(self.dest()))
        self.assertEqual(self.run.calls, [])

    def test_what_isnt_a_secret_is_renamed_bad_and_the_rest_goes_on(self):
        for bad in (SECRET.upper(), SECRET[:-1], SECRET + "0", SECRET + "\n" + SECRET, "", "\xff" * 64,
                    " " + SECRET):
            with self.subTest(bad=bad[:10]):
                for f in self.boot_files():
                    os.remove(os.path.join(self.root, "boot", "firmware", f))
                with contextlib.suppress(FileNotFoundError):
                    os.remove(os.path.join(self.root, "peek-couchmix-dev.secret"))
                with contextlib.suppress(FileNotFoundError):
                    os.remove(self.paths.state)
                self.card("couchmix-dev.secret", bad.encode("latin-1"))
                with self.assertRaises(Failed) as e:
                    self.helper().boot()
                self.assertIn("couchmix-dev.secret", str(e.exception))
                self.assertEqual(self.boot_files(), ["couchmix-dev.secret.bad"])
                with open(os.path.join(self.root, "boot", "firmware", "couchmix-dev.secret.bad")) as f:
                    note = f.read()
                self.assertNotIn(SECRET, note)
                self.assertNotIn(SECRET.upper(), note)
                self.assertFalse(self.exists(self.dest()))
                self.assertTrue(self.state()["on"], "the default went on all the same")

    def test_bad_pub_symlink_still_wipes_secret(self):
        os.makedirs(os.path.join(self.root, "boot", "firmware"), exist_ok=True)
        os.symlink("/etc/passwd", os.path.join(self.root, "boot", "firmware", "couchmix-dev.pub"))
        _, peek = self.card("couchmix-dev.secret", SECRET.encode())
        with self.assertRaises(Failed) as e:
            self.helper().boot()
        self.assertIn("couchmix-dev.pub", str(e.exception))
        self.assertFalse(os.path.exists(os.path.join(self.root, "boot", "firmware", "couchmix-dev.secret")))
        self.assertTrue(self.zeroed(peek, 64))

    def test_written_as_the_user_without_following_a_link(self):
        victim = os.path.join(self.root, "victim")
        with open(victim, "w") as f:
            f.write("keep me\n")
        os.makedirs(os.path.dirname(self.dest()))
        os.symlink(victim, self.dest())
        ran_as_user = []
        h = self.helper()
        h.as_user = lambda fn: (ran_as_user.append(fn), fn())[1]
        self.card("couchmix-dev.secret", SECRET.encode())
        h.boot()
        self.assertTrue(ran_as_user)
        with open(victim) as f:
            self.assertEqual(f.read(), "keep me\n")
        self.assertFalse(os.path.islink(self.dest()))
        with open(self.dest()) as f:
            self.assertEqual(f.read(), SECRET + "\n")

    def test_a_failure_to_write_it_still_wipes_the_card(self):
        open(os.path.join(self.home, ".config"), "w").close()  # no ~/.config/couchmix to make
        self.card("couchmix-dev.secret", SECRET.encode())
        with self.assertRaises(Failed):
            h = self.helper()

            def as_user(fn):
                try:
                    return fn()
                except OSError as e:
                    raise Failed(str(e))
            h.as_user = as_user
            h.boot()
        self.assertEqual(self.boot_files(), [])

    def test_off_takes_it_away(self):
        self.card("couchmix-dev.secret", SECRET.encode())
        self.helper().boot()
        self.assertTrue(self.exists(self.dest()))
        with open(self.dest() + ".since", "w") as f:  # couchmix-system's
            f.write('{"id": "x", "since": 1}\n')
        self.helper().off()
        self.assertFalse(self.exists(self.dest()))
        self.assertFalse(self.exists(self.dest() + ".since"))

    def test_the_name_couchmix_system_reads(self):
        self.assertEqual(devhelper.SECRET_FILE, os.path.join(".config", "couchmix", "dev-card-secret"))


WIFI = {"ssid": "Home net", "psk": "correct horse", "hidden": False}


def gkeyfile(text):
    """A GKeyFile's groups, its string values unescaped as GLib does."""
    out, group = {}, None
    for raw in text.splitlines():
        if not raw or raw.startswith("#"):
            continue
        if raw.startswith("["):
            group = out.setdefault(raw.strip("[]"), {})
            continue
        k, _, v = raw.partition("=")
        val, i = [], 0
        while i < len(v):
            if v[i] == "\\" and i + 1 < len(v):
                val.append({"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}[v[i + 1]])
                i += 2
            else:
                val.append(v[i])
                i += 1
        group[k] = "".join(val)
    return out


class CardWifi(CardBase):
    """couchmix-wifi.json: a NetworkManager keyfile, the card's copy wiped."""

    def put(self, net, where=("boot", "firmware")):
        data = json.dumps(net).encode() if not isinstance(net, bytes) else net
        return self.card("couchmix-wifi.json", data, where)

    def conns(self):
        d = self.paths.nm_connections
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def keyfile(self):
        (name,) = self.conns()
        path = os.path.join(self.paths.nm_connections, name)
        with open(path) as f:
            return path, gkeyfile(f.read())

    def test_a_wpa_network(self):
        _, peek = self.put(WIFI)
        n = os.path.getsize(peek)
        self.assertEqual(self.helper().boot(), "on")
        path, kf = self.keyfile()
        self.assertRegex(os.path.basename(path), r"^couchmix-card-[0-9a-f]{12}\.nmconnection$")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600, "NetworkManager reads no other")
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.nm_connections).st_mode), 0o700)
        self.assertEqual(kf["connection"]["id"], "Home net")
        self.assertEqual(kf["connection"]["type"], "wifi")
        self.assertEqual(bytes(int(b) for b in kf["wifi"]["ssid"].rstrip(";").split(";")), b"Home net")
        self.assertNotIn("hidden", kf["wifi"])
        self.assertEqual((kf["wifi-security"]["key-mgmt"], kf["wifi-security"]["psk"]), ("wpa-psk", "correct horse"))
        self.assertEqual(self.boot_files(), [], "the card's copy gone")
        self.assertTrue(self.zeroed(peek, n), "overwritten first")
        for c in self.run.calls:
            self.assertNotIn("correct horse", " ".join(c), "never on a command line")
        self.assertFalse(any("correct horse" in m for m in self.said), "never said")
        self.assertIn(["nmcli", "connection", "load", path], self.run.calls, "a NetworkManager that's up loads it")

    def test_before_networkmanager_starts_its_left_for_it(self):
        self.run.replies[("systemctl", "is-active")] = (3, "", "")
        self.put(WIFI)
        self.helper().boot()
        self.assertEqual(self.run.ran("nmcli"), [])
        self.assertEqual(len(self.conns()), 1)

    def test_open_hidden_and_awkward(self):
        for net, check in (
                ({"ssid": "Café ☕", "psk": None}, lambda kf: "wifi-security" not in kf),
                ({"ssid": "x", "psk": None, "hidden": True}, lambda kf: kf["wifi"]["hidden"] == "true"),
                ({"ssid": " a;b\\c ", "psk": " back\\slash ; #x "}, lambda kf: kf["wifi-security"]["psk"]
                 == " back\\slash ; #x " and kf["connection"]["id"] == " a;b\\c "),
                ({"ssid": "12;34", "psk": "A" * 64}, lambda kf: kf["wifi-security"]["psk"] == "A" * 64),
                ({"ssid": "é" * 16, "psk": "~" * 63}, lambda kf: True)):
            with self.subTest(net=net):
                for c in self.conns():
                    os.remove(os.path.join(self.paths.nm_connections, c))
                with contextlib.suppress(FileNotFoundError):
                    os.remove(os.path.join(self.root, "peek-couchmix-wifi.json"))
                self.put(net)
                self.helper().boot()
                _, kf = self.keyfile()
                self.assertEqual(bytes(int(b) for b in kf["wifi"]["ssid"].rstrip(";").split(";")),
                                 net["ssid"].encode())
                self.assertTrue(check(kf), kf)

    def test_on_the_rock5c_card_partition_too_and_whatever_developer_mode_is(self):
        self.helper().save({"on": False, "extras": {"state": "none"}})
        self.put(WIFI, where=("boot", "couchmix-card"))
        self.assertEqual(self.helper().boot(), "left as it is")
        self.assertEqual(len(self.conns()), 1)
        self.assertEqual(self.boot_files(("boot", "couchmix-card")), [])

    def test_the_same_network_again_replaces_it(self):
        self.put(WIFI)
        self.helper().boot()
        os.remove(os.path.join(self.root, "peek-couchmix-wifi.json"))
        self.put({**WIFI, "psk": "another password"})
        self.helper().boot()
        _, kf = self.keyfile()
        self.assertEqual(kf["wifi-security"]["psk"], "another password")

    def test_what_isnt_right_is_wiped_with_a_note_and_the_rest_goes_on(self):
        bad = {
            b"not json": "not JSON",
            b"[]": "not a JSON object",
            json.dumps({"ssid": "x"}).encode(): "ssid and psk",
            json.dumps({**WIFI, "extra": 1}).encode(): "unknown keys",
            json.dumps({**WIFI, "ssid": ""}).encode(): "ssid",
            json.dumps({**WIFI, "ssid": "a" * 33}).encode(): "ssid",
            json.dumps({**WIFI, "ssid": "é" * 16 + "a"}).encode(): "ssid",
            json.dumps({**WIFI, "ssid": "a\nb"}).encode(): "control",
            json.dumps({**WIFI, "ssid": 5}).encode(): "ssid",
            json.dumps({**WIFI, "psk": "short12"}).encode(): "psk",
            json.dumps({**WIFI, "psk": "a" * 64 + "a"}).encode(): "psk",
            json.dumps({**WIFI, "psk": "g" * 64}).encode(): "hex",
            json.dumps({**WIFI, "psk": "pässwörd1"}).encode(): "psk",
            json.dumps({**WIFI, "psk": "tab\there1"}).encode(): "psk",
            json.dumps({**WIFI, "psk": 12345678}).encode(): "psk",
            json.dumps({**WIFI, "hidden": "yes"}).encode(): "hidden",
            b"{" + b" " * 5000 + b"}": "too long",
        }
        for data, why in bad.items():
            with self.subTest(why=why, data=data[:40]):
                for f in self.boot_files():
                    os.remove(os.path.join(self.root, "boot", "firmware", f))
                with contextlib.suppress(FileNotFoundError):
                    os.remove(os.path.join(self.root, "peek-couchmix-wifi.json"))
                with contextlib.suppress(FileNotFoundError):
                    os.remove(self.paths.state)
                _, peek = self.put(data)
                with self.assertRaises(Failed) as e:
                    self.helper().boot()
                self.assertIn(why, str(e.exception))
                self.assertEqual(self.conns(), [])
                self.assertEqual(self.boot_files(), ["couchmix-wifi.json.bad"])
                self.assertTrue(self.zeroed(peek, len(data)))
                with open(os.path.join(self.root, "boot", "firmware", "couchmix-wifi.json.bad")) as f:
                    note = f.read()
                self.assertIn(why, note)
                for pw in ("short12", "pässwörd1", "tab\there1", "correct horse"):
                    self.assertNotIn(pw, note + str(e.exception))
                self.assertTrue(self.state()["on"], "developer mode's default all the same")


class Install(unittest.TestCase):
    """install.sh as far as it goes without root: it refuses what isn't a
    user name before anything else."""

    def test_a_user_name_only(self):
        script = os.path.join(os.path.dirname(HERE), "devmode", "install.sh")
        for bad in ("root;rm", "Bob", "../x", ""):
            r = subprocess.run(["sh", script, bad], capture_output=True, text=True)
            self.assertEqual(r.returncode, 2, bad)

    def test_the_polkit_rule_allows_two_units_and_one_verb(self):
        with open(os.path.join(os.path.dirname(HERE), "devmode", "50-couchmix-devmode.rules.in")) as f:
            rule = f.read()
        self.assertIn('subject.user == "@USER@"', rule)
        self.assertIn('action.lookup("verb") == "start"', rule)
        self.assertEqual(sorted(set(__import__("re").findall(r'"(couchmix-devmode@\w+\.service)"', rule))),
                         ["couchmix-devmode@off.service", "couchmix-devmode@on.service"])


if __name__ == "__main__":
    unittest.main()
