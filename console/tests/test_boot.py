#!/usr/bin/env python3
"""Image boot configuration and Debian getty's retry behavior."""
import os
import shutil
import subprocess
import tempfile
import time
import unittest

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STEP = os.path.join(CONSOLE, "setup", "steps", "boot.sh")
DROPIN = os.path.join(CONSOLE, "setup", "boot", "getty-tty1.conf")

# Trixie's /usr/lib/systemd/system/systemd-user-sessions.service, its
# ExecStart moved into the fake root.
VENDOR = """#  SPDX-License-Identifier: LGPL-2.1-or-later

[Unit]
Description=Permit User Sessions
Documentation=man:systemd-user-sessions.service(8)
After=remote-fs.target nss-user-lookup.target network.target home.mount

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart={root}/lib/systemd-user-sessions start
ExecStop={root}/lib/systemd-user-sessions stop
"""


@unittest.skipUnless(bool(shutil.which("bash")), "needs bash")
class ImageBoot(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="couchmix-boot-")
        self.addCleanup(shutil.rmtree, self.root, True)
        for d in ("etc/cloud", "etc/systemd/system", "usr/lib/systemd/system", "lib"):
            os.makedirs(os.path.join(self.root, d))
        self.exe = self.path("lib/systemd-user-sessions")
        self.write("lib/systemd-user-sessions", "#!/bin/sh\n")
        os.chmod(self.exe, 0o755)
        self.write("usr/lib/systemd/system/systemd-user-sessions.service", VENDOR.format(root=self.root))
        self.ours = self.path("etc/systemd/system/systemd-user-sessions.service")
        self.dropin = self.path("etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf")

    def path(self, rel):
        return os.path.join(self.root, rel)

    def write(self, rel, text):
        os.makedirs(os.path.dirname(self.path(rel)), exist_ok=True)
        with open(self.path(rel), "w") as f:
            f.write(text)

    def read(self, rel):
        with open(self.path(rel)) as f:
            return f.read()

    def run_section(self):
        with open(STEP) as f:
            body = f.read()
        for path in ("/usr/lib/systemd/system/", "/etc/"):
            body = body.replace(path, self.root + path)
        script = """
set -eu
say() { :; }
# Provide GNU install -D on macOS.
install() {
  if [ "$1" = -D ]; then mkdir -p "$(dirname "${!#}")"; shift; fi
  command install "$@"
}
""" + body + "\nstep_session_boot"
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                           timeout=30, env={**os.environ, "CONSOLE": CONSOLE})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def test_first_run_then_nothing(self):
        out = self.run_section()
        self.assertTrue(os.path.exists(self.path("etc/cloud/cloud-init.disabled")))
        with open(DROPIN) as f:
            self.assertEqual(self.read("etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf"), f.read())
        ours = self.read("etc/systemd/system/systemd-user-sessions.service")
        self.assertTrue(ours.startswith("# Made by the Couchmix image builder"), ours)
        self.assertIn("After=remote-fs.target nss-user-lookup.target home.mount\n", ours)
        self.assertNotIn("network.target", ours.split("\n", 1)[1])
        self.assertEqual(ours.split("\n", 1)[1].replace(" home.mount", " network.target home.mount"),
                         VENDOR.format(root=self.root))
        self.assertNotIn("WARNING", out)
        # Again: nothing to do, nothing to reboot for.
        before = {p: os.stat(p).st_mtime_ns for p in (self.ours, self.dropin)}
        out = self.run_section()
        self.assertNotIn("WARNING", out)
        self.assertEqual({p: os.stat(p).st_mtime_ns for p in before}, before)

    def test_a_changed_unit_is_followed(self):
        self.run_section()
        self.write("usr/lib/systemd/system/systemd-user-sessions.service",
                   VENDOR.format(root=self.root).replace("Type=oneshot\n", "Type=oneshot\nTimeoutSec=90\n"))
        out = self.run_section()
        self.assertIn("TimeoutSec=90\n", self.read("etc/systemd/system/systemd-user-sessions.service"))

    def test_one_that_cant_start_goes_back_to_the_packaged_unit(self):
        # Were the copy to name a program that isn't there, the unit would
        # fail, and /run/nologin would refuse every login, ssh's too.
        self.run_section()
        os.remove(self.exe)
        out = self.run_section()
        self.assertIn("the packaged unit is back", out)
        self.assertFalse(os.path.exists(self.ours))
        # Nor is one made when the packaged unit isn't there at all.
        os.remove(self.path("usr/lib/systemd/system/systemd-user-sessions.service"))
        out = self.run_section()
        self.assertFalse(os.path.exists(self.ours))

    def test_someone_elses_copy_is_left_alone(self):
        self.write("etc/systemd/system/systemd-user-sessions.service", "[Unit]\nDescription=mine\n")
        os.remove(self.exe)
        out = self.run_section()
        self.assertIn("left alone", out)
        self.assertEqual(self.read("etc/systemd/system/systemd-user-sessions.service"),
                         "[Unit]\nDescription=mine\n")

SCOPES = os.environ.get("COUCHMIX_TEST_SCOPE") == "1"

# getty@'s restart settings on the Pi (Debian's unit, systemd's defaults),
# around a "labwc" that exits at once until the display's device is there.
STAND_IN = """[Unit]
Description=Stand-in for getty@ (test_boot.py)
StartLimitIntervalSec=10
StartLimitBurst=5

[Service]
Type=idle
ExecStart=/bin/sh -c 'test -e %h/couchmix-vc4-%i || exit 1; exec sleep 300'
Restart=always
RestartSec=0
"""


@unittest.skipUnless(SCOPES, "needs a systemd user manager (tests/run-scope-tests.sh)")
class GettyRetries(unittest.TestCase):
    """labwc started before vc4 exits at once, and getty starts the autologin
    again: with getty's own settings, five starts in a fraction of a second
    and it gives up for good. The drop-in keeps it trying."""

    def setUp(self):
        self.home = os.path.expanduser("~")
        self.units = os.path.join(self.home, ".config", "systemd", "user")
        os.makedirs(self.units, exist_ok=True)
        self.template = os.path.join(self.units, "couchmix-test-getty@.service")
        with open(self.template, "w") as f:
            f.write(STAND_IN)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for inst in ("after",):
            unit = f"couchmix-test-getty@{inst}.service"
            subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True)
            subprocess.run(["systemctl", "--user", "reset-failed", unit], capture_output=True)
            shutil.rmtree(os.path.join(self.units, unit + ".d"), True)
            try:
                os.remove(os.path.join(self.home, f"couchmix-vc4-{inst}"))
            except FileNotFoundError:
                pass
        os.remove(self.template)
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)

    def dropin(self, inst, text):
        d = os.path.join(self.units, f"couchmix-test-getty@{inst}.service.d")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "couchmix-boot.conf"), "w") as f:
            f.write(text)

    def show(self, inst):
        out = subprocess.run(["systemctl", "--user", "show", f"couchmix-test-getty@{inst}.service", "-p", "ActiveState",
                              "-p", "SubState", "-p", "Result", "-p", "NRestarts", "-p", "Type"],
                             capture_output=True, text=True).stdout
        return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)

    def start_and_wait_for_vc4(self, inst, late_s):
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "--user", "start", "--no-block", f"couchmix-test-getty@{inst}.service"], check=True)
        time.sleep(late_s)
        open(os.path.join(self.home, f"couchmix-vc4-{inst}"), "w").close()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            s = self.show(inst)
            if s.get("SubState") == "running" or s.get("ActiveState") == "failed":
                break
            time.sleep(0.1)
        return self.show(inst)


    def test_the_drop_in_keeps_it_trying(self):
        with open(DROPIN) as f:
            self.dropin("after", f.read())
        s = self.start_and_wait_for_vc4("after", 2.5)
        self.assertEqual((s["ActiveState"], s["SubState"]), ("active", "running"), s)
        self.assertGreaterEqual(int(s["NRestarts"]), 2, s)
        self.assertEqual(s["Type"], "simple")


if __name__ == "__main__":
    unittest.main()
