"""SSH targeting, pins and project configuration tests."""
import argparse
import contextlib
import importlib.machinery
import importlib.util
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from unittest import mock

import scratch

REPO = str(Path(__file__).resolve().parents[2])

TOOL = os.path.join(REPO, "dev", "couchmix-dev")


def load_tool():
    loader = importlib.machinery.SourceFileLoader("couchmix_dev", TOOL)
    spec = importlib.util.spec_from_loader("couchmix_dev", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


cmdev = load_tool()



def png_bytes(width=2, height=2):
    """A small valid RGB PNG for cover and screenshot fixtures."""
    import zlib
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff)
    raw = b"".join(b"\x00" + b"\x4f\xe3\xcf" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b""))


class Here:
    """A target that is this Mac, with HOME somewhere else: the agent's
    ~/couchmix is a temp dir."""
    name = "here"

    def __init__(self, home):
        self.home = home

    def __str__(self):
        return "here"

    def python(self, script, *args):
        return ["env", f"HOME={self.home}", "COUCHMIX_SOCKET=" + os.path.join(self.home, "no.sock"),
                sys.executable, "-c", script, *args]


class Ssh(unittest.TestCase):
    def test_a_tilde_in_couchmix_dev_ssh(self):
        with mock.patch.dict(os.environ, {"COUCHMIX_DEV_SSH": "-F '~/.ssh/couchmix config'"}):
            ssh = cmdev.Console("pi").ssh()
        self.assertEqual(ssh[-2:], ["-F", os.path.expanduser("~/.ssh/couchmix config")])

    def test_python_passes_double_dash_before_host(self):
        cmd = cmdev.Console("couchmix@couchmix.local").python("print(1)", "arg1")
        idx = cmd.index("--")
        self.assertEqual(cmd[idx + 1], "couchmix@couchmix.local")

    def test_console_rejects_option_injection_and_bad_hosts(self):
        for good in ("pi", "fakepi", "couchmix@couchmix.local", "pi@192.168.1.42", "couch_1@rock-5c.lan",
                     "[fe80::1%en0]", "couchmix@[2001:db8::1]"):
            self.assertEqual(cmdev.Console(good).host, good)
        for bad in ("", "-oProxyCommand=id", "--help", "user@-oProxyCommand=id", "-user@host",
                    "user@host -oProxyCommand=id", "user@host\tid", "user@host\nid", "user@host\x00",
                    "@host", "user@", "a@b@c", "host..bad", ".bad", "pi@[127.0.0.1]"):
            with self.subTest(bad=bad), self.assertRaises(cmdev.Fail):
                cmdev.Console(bad)
        tmp = tempfile.mkdtemp(prefix="cmdev-init-bad-")
        self.addCleanup(shutil.rmtree, tmp, True)



ID_A, ID_B = "aaaaaaaaaaaa", "bbbbbbbbbbbb"
PIN = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


class Consoles(unittest.TestCase):
    """Which console a command goes to, and how: paired consoles by id
    over pinned ssh, the others as the user's own ssh reaches them; use,
    forget, and init --agents."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="couchmix-dev-consoles-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": os.path.join(self.tmp, "config")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("COUCHMIX_CONSOLE", None)
        os.environ.pop("COUCHMIX_DEV_SSH", None)
        self.state = os.path.join(self.tmp, "config", "couchmix-dev")
        self.key = os.path.join(self.tmp, "id_ed25519")

    def remember(self, cid, name, addrs, default=False):
        store = cmdev.load_consoles()
        store["consoles"][cid] = {"name": name, "user": "couchmix", "addrs": addrs, "port": 7979,
                                  "key": self.key, "paired_at": 1}
        if default:
            store["default"] = cid
        cmdev.save_consoles(store)
        cmdev.pin(cid, PIN)

    def target(self, cfg=None, console=None):
        return cmdev.make_target(argparse.Namespace(console=console), cfg or {})

    def test_resolution(self):
        # Nothing paired, and nobody at the keyboard: no TV to use, and no
        # couchmix@couchmix.local over plain ssh.
        with mock.patch.object(cmdev.sys, "stdin", io.StringIO()):
            with self.assertRaisesRegex(cmdev.Fail, "No Couchmix TV is paired"):
                self.target()
        self.remember(ID_A, "Couchmix aaaa", ["192.168.1.10"], default=True)
        self.remember(ID_B, "Den", ["192.168.1.11"])
        t = self.target()
        self.assertEqual((type(t), t.id, t.host), (cmdev.PinnedConsole, ID_A, "couchmix@192.168.1.10"))
        # --console > COUCHMIX_CONSOLE > the project's > the default.
        self.assertEqual(self.target({"console": ID_B}).id, ID_B)
        with mock.patch.dict(os.environ, {"COUCHMIX_CONSOLE": "me@pi.local"}):
            t = self.target({"console": ID_B})
            self.assertEqual((type(t), t.host), (cmdev.Console, "me@pi.local"))
            self.assertEqual(self.target({"console": ID_B}, console="den").id, ID_B, "by name, any case")
            self.assertEqual(self.target({"console": ID_B}, console=ID_A).id, ID_A)
        with self.assertRaises(cmdev.Fail) as e:
            self.target(console="cccccccccccc")
        self.assertIn("isn't paired", str(e.exception))
        with self.assertRaises(cmdev.Fail):
            self.target(console="Couchmix cccc")  # not a name it knows, and not a host

    def test_the_ssh_for_a_paired_console(self):
        self.remember(ID_A, "Couchmix aaaa", ["fe80::1", "192.168.1.10", "2001:db8::a"], default=True)
        t = self.target()
        with mock.patch.dict(os.environ, {"COUCHMIX_DEV_SSH": "-v"}), \
                mock.patch.object(cmdev.sys, "stdin", io.StringIO()):
            cmd = t.python("print(1)")
        known = os.path.join(self.state, "known_hosts")
        self.assertEqual(cmd[:cmd.index("--")], [
            "ssh", "-T", "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3",
            "-F", "none", "-o", f"HostKeyAlias=couchmix-{ID_A}", "-o", f"UserKnownHostsFile={known}",
            "-o", "GlobalKnownHostsFile=none", "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no",
            "-o", "HostKeyAlgorithms=ssh-ed25519", "-o", "IdentitiesOnly=yes", "-i", self.key,
            "-o", "ForwardAgent=no", "-o", "ForwardX11=no", "-o", "ClearAllForwardings=yes", "-o", "PasswordAuthentication=no",
            "-o", "KbdInteractiveAuthentication=no", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes", "-v"])
        self.assertEqual(cmd[cmd.index("--") + 1], "couchmix@192.168.1.10", "an IP literal, IPv4 first")
        self.assertFalse(any("accept-new" in a or a.endswith("=no") and "Strict" in a for a in cmd))
        with open(known) as f:
            self.assertEqual(f.read(), f"couchmix-{ID_A} {PIN}\n")
        tty = io.StringIO()
        tty.isatty = lambda: True
        with mock.patch.object(cmdev.sys, "stdin", tty):
            self.assertNotIn("BatchMode=yes", t.ssh())

    def test_local_network_hint_survives_rediscovery(self):
        self.remember(ID_A, "TV", ["192.168.1.10"], default=True)
        with mock.patch.object(cmdev.sys, "platform", "darwin"), \
                mock.patch.object(cmdev.socket, "create_connection", side_effect=OSError(cmdev.errno.EHOSTUNREACH, "unreachable")), \
                mock.patch.object(cmdev, "discover", return_value=([], [], cmdev.new_report())), \
                mock.patch.object(cmdev, "say"), self.assertRaisesRegex(cmdev.Fail, "Privacy_LocalNetwork"):
            self.target().reach()

    def test_no_pin_no_ssh(self):
        self.remember(ID_A, "Couchmix aaaa", ["192.168.1.10"], default=True)
        cmdev.unpin(ID_A)
        with self.assertRaises(cmdev.Fail) as e:
            self.target()
        self.assertIn("pair --console", str(e.exception))

    def test_found_again_where_it_moved(self):
        """Its address doesn't answer at all: it's looked for by its id,
        tried at the new address, and remembered there."""
        self.remember(ID_A, "Couchmix aaaa", ["192.168.1.10"], default=True)
        t = self.target()
        seen = {"id": ID_A, "addrs": ["192.168.1.99"], "state": "dev", "next": "ready", "conflict": False}
        with mock.patch.object(cmdev, "port_open", lambda a, *k, **kw: a == "192.168.1.99"), \
                mock.patch.object(cmdev, "discover", return_value=([seen], ["multicast"], None)) as d, \
                mock.patch.object(cmdev, "say"):
            t.reach()
            t.reach()  # once: it answered just now
        self.assertEqual(d.call_count, 1)
        self.assertEqual(d.call_args.kwargs["want"], ID_A)
        self.assertEqual(t.host, "couchmix@192.168.1.99")
        self.assertEqual(cmdev.load_consoles()["consoles"][ID_A]["addrs"], ["192.168.1.99", "192.168.1.10"])

    def test_not_found_again(self):
        self.remember(ID_A, "Couchmix aaaa", ["192.168.1.10"], default=True)
        for seen, said in (([], "didn't answer on this network"),
                           ([{"id": ID_A, "addrs": ["192.168.1.10"], "state": "off",
                              "next": "turn_on_developer_mode", "conflict": False}], "Developer mode > Turn on"),
                           ([{"id": ID_A, "addrs": ["192.168.1.66"], "state": "dev", "next": "ready",
                              "conflict": False}], "didn't answer on this network")):
            with self.subTest(said=said), mock.patch.object(cmdev, "port_open", return_value=False), \
                    mock.patch.object(cmdev, "discover", return_value=(seen, [], None)), \
                    mock.patch.object(cmdev, "say"), self.assertRaises(cmdev.Fail) as e:
                self.target().reach()
            self.assertIn(said, str(e.exception))
        self.assertEqual(cmdev.load_consoles()["consoles"][ID_A]["addrs"], ["192.168.1.10"])

    def test_a_plain_console_isnt_looked_for(self):
        with mock.patch.object(cmdev, "port_open", side_effect=AssertionError("no probe")):
            self.target(console="me@pi.local").reach()

    def run_tool(self, *args, cwd):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cmdev.main(["-C", cwd, *args])
            except SystemExit as e:
                rc = e.code
        return rc or 0, out.getvalue() + err.getvalue()

    def test_use_and_forget(self):
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        self.remember(ID_A, "Couchmix aaaa", ["192.168.1.10"], default=True)
        self.remember(ID_B, "Den", ["192.168.1.11"])
        proj = os.path.join(self.tmp, "game")
        os.makedirs(proj)
        with open(os.path.join(proj, "couchmix-dev.json"), "w") as f:
            json.dump({"name": "g"}, f)
        rc, said = self.run_tool("use", "den", cwd=proj)
        self.assertEqual(rc, 0, said)
        self.assertEqual(cmdev.load_consoles()["default"], ID_B)
        self.assertEqual(scratch.config(proj), {"name": "g", "console": ID_B})
        rc, said = self.run_tool("use", "cccccccccccc", cwd=self.tmp)
        self.assertEqual(rc, 1)
        rc, said = self.run_tool("forget", ID_B, cwd=self.tmp)
        self.assertEqual(rc, 0, said)
        store = cmdev.load_consoles()
        self.assertEqual((store["default"], sorted(store["consoles"])), (None, [ID_A]))
        self.assertEqual(sorted(cmdev.read_pins()), [ID_A])
        rc, said = self.run_tool("forget", ID_B, cwd=self.tmp)
        self.assertEqual(rc, 1)

    def test_init_agents(self):
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        d = os.path.join(self.tmp, "game")
        os.makedirs(d)
        agents = os.path.join(d, "AGENTS.md")
        with open(agents, "w") as f:
            f.write("# My game\n\nUse tabs.\n")
        rc, said = self.run_tool("init", "--agents", cwd=d)
        self.assertEqual(rc, 0, said)
        self.assertTrue(os.path.isfile(os.path.join(d, "couchmix-dev.json")))
        with open(agents) as f:
            first = f.read()
        self.assertTrue(first.startswith("# My game\n\nUse tabs.\n\n" + cmdev.AGENTS_BEGIN + "\n"), first)
        self.assertTrue(first.endswith(cmdev.AGENTS_END + "\n"))
        for words in ("couchmix check", "couchmix dev", "couchmix input", "couchmix push"):
            self.assertIn(words, first)
        for path in ("llms.txt", "skill.md", "docs/reference/manifest.md",
                     "schemas/couchmix.schema.json", "schemas/couchmix-dev.schema.json"):
            self.assertIn("https://developer.couchmix.gg/" + path, first)
        # Again: the same file, project file or not.
        rc, said = self.run_tool("init", "--agents", cwd=d)
        self.assertEqual(rc, 0, said)
        self.assertIn("already up to date", said)
        with open(agents) as f:
            self.assertEqual(f.read(), first)
        # An old block is replaced, what's around it kept.
        with open(agents, "w") as f:
            f.write(f"top\n\n{cmdev.AGENTS_BEGIN}\nold words\n{cmdev.AGENTS_END}\n\nbottom\n")
        self.run_tool("init", "--agents", cwd=d)
        with open(agents) as f:
            text = f.read()
        self.assertNotIn("old words", text)
        self.assertTrue(text.startswith("top\n\n" + cmdev.AGENTS_BEGIN))
        self.assertTrue(text.endswith(cmdev.AGENTS_END + "\n\nbottom\n"))
        self.assertEqual(text.count(cmdev.AGENTS_BEGIN), 1)
        # Made if missing.
        os.unlink(agents)
        self.run_tool("init", "--agents", cwd=d)
        with open(agents) as f:
            self.assertEqual(f.read(), cmdev.agents_block())

    def test_init_takes_an_id_for_the_console(self):
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        rc, said = self.run_tool("init", "--console", ID_A, cwd=self.tmp)
        self.assertEqual(rc, 0, said)
        self.assertEqual(scratch.config(self.tmp)["console"], ID_A)


if __name__ == "__main__":
    unittest.main()
