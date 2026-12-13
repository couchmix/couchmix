"""Run the three deployment entry points against a disposable console."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = {"console": "console/setup/deploy.sh", "launcher": "launcher/deploy.sh", "system": "system/deploy.sh"}


class ImageInputsTest(unittest.TestCase):
    def test_reports_installed_inputs_changed_since_image_build(self):
        helper = runpy.run_path(str(REPO / "image/ab/deploy-inputs.py"))
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp)
            labwc = "console/setup/labwc/rc.xml"
            rule = "system/devmode/50-couchmix-devmode.rules.in"
            udev = "console/setup/udev/new.rules"
            runner = "console/setup/steps/runner.sh"
            service = "system/systemd/couchmix-system.service"
            for name in (labwc, rule, runner, service):
                (app / name).parent.mkdir(parents=True, exist_ok=True)
                (app / name).write_text("factory")
            baseline = app / "baseline.json"
            baseline.write_text(json.dumps(helper["snapshot"](app, "console")))
            self.assertEqual(helper["changed"](app, baseline, "console"), [])
            (app / labwc).unlink()
            (app / udev).parent.mkdir()
            (app / udev).write_text("added")
            for name in (rule, runner, service):
                (app / name).write_text("updated")
            self.assertEqual(helper["changed"](app, baseline, "console"), sorted((labwc, udev, rule)))
            self.assertEqual(helper["changed"](app, baseline, "system"), [rule])
            self.assertEqual(helper["changed"](app, baseline, "launcher"), [])


class DeployTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.checkout = self.root / "checkout"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for script in (*SCRIPTS.values(), "console/setup/deploy-component.sh"):
            target = self.checkout / script
            target.parent.mkdir(exist_ok=True, parents=True)
            shutil.copy(REPO / script, target)
        self.log = self.root / "calls"
        self.log.touch()
        self.release = self.root / "release"
        self.app = self.root / "override"
        self.helper = self.root / "dev-override"
        for name in SCRIPTS:
            (self.app / name).mkdir(parents=True)
        self.tool(self.checkout / "console/setup/claim.sh", 'echo "claim $*" >> "$LOG"')
        self.tool(self.helper, 'echo "helper $*" >> "$LOG"; test "$1" != enable || test "$ACCESS" = yes')
        self.tool(self.bin / "sudo", 'test "$1" = -n || exit 1; shift; echo "sudo $*" >> "$LOG"; exec "$@"')
        self.tool(self.bin / "id", 'test "$1" = -un || exit 1; echo "${SSH_USER:-couchmix}"')
        self.tool(self.bin / "git", 'printf "%s\\n" "$REV"')
        self.tool(self.bin / "rsync", 'echo "rsync $*" >> "$LOG"; exit "${SYNC_RC:-0}"')
        self.tool(self.bin / "ssh", '''#!/usr/bin/env python3
import os, sys
assert sys.argv[1:3] == ["--", "couchmix@host"], sys.argv
cmd = sys.argv[3].replace("/etc/couchmix-release", os.environ["RELEASE"])
cmd = cmd.replace("/usr/local/libexec/couchmix-dev-override", os.environ["HELPER"])
cmd = cmd.replace("/data/dev-override", os.environ["APP"])
os.execl("/bin/sh", "sh", "-c", cmd)
''')
        self.env = dict(os.environ, RELEASE=str(self.release), HELPER=str(self.helper),
                        APP=str(self.app), LOG=str(self.log), ACCESS="yes",
                        REV="tag'$(echo invalid)", PATH=f"{self.bin}:{os.environ['PATH']}")

    def tool(self, file, body):
        file.write_text(("" if body.startswith("#!") else "#!/bin/sh\n") + body + "\n")
        file.chmod(0o755)

    def deploy(self, component, *args, **env):
        return subprocess.run([self.checkout / SCRIPTS[component], *args],
                              text=True, capture_output=True, env={**self.env, **env})

    def test_all_component_deploys_on_every_ab_profile(self):
        for board in ("pi5", "rock5c", "opi5b", "x86_64"):
            self.release.write_text(f"BOARD={board}\nLAYOUT=ab\n")
            for component in SCRIPTS:
                with self.subTest(board=board, component=component):
                    self.log.write_text("")
                    res = self.deploy(component, "--who", "dev", "--no-wait", "couchmix@host")
                    self.assertEqual(res.returncode, 0, res.stderr)
                    calls = self.log.read_text().splitlines()
                    self.assertEqual(calls[:3], ["claim couchmix@host wait dev --no-wait",
                                                f"sudo {self.helper} enable", "helper enable"])
                    names = list(SCRIPTS) if component == "console" else [component]
                    self.assertEqual(len(calls), 4 + len(names))
                    for line, name in zip(calls[3:], names):
                        self.assertTrue(line.endswith(f" -- {name}/ couchmix@host:/data/dev-override/{name}/"), line)
                        self.assertEqual((self.app / name / "REVISION").read_text().strip(), self.env["REV"])
                    self.assertEqual(calls[-1], f"helper refresh {component}")

    def test_unsupported_target_or_missing_grant_stops_before_writing(self):
        for layout, access in (("legacy", "yes"), ("live_usb", "yes"), ("ab", "no")):
            self.log.write_text("")
            self.release.write_text(f"LAYOUT={layout}\n")
            res = self.deploy("launcher", "couchmix@host", ACCESS=access)
            self.assertNotEqual(res.returncode, 0)
            self.assertNotIn("rsync", self.log.read_text())
            self.assertFalse((self.app / "launcher/REVISION").exists())

    def test_rsync_failure_skips_refresh(self):
        self.release.write_text("LAYOUT=ab\n")
        self.assertNotEqual(self.deploy("console", "couchmix@host", SYNC_RC="23").returncode, 0)
        self.assertNotIn("refresh", self.log.read_text())

    def test_wrong_ssh_user_stops_before_enabling_the_override(self):
        self.release.write_text("LAYOUT=ab\n")
        self.assertNotEqual(self.deploy("console", "couchmix@host", SSH_USER="root").returncode, 0)
        self.assertNotIn("sudo", self.log.read_text())
        self.assertNotIn("rsync", self.log.read_text())

    def test_host_after_option_terminator(self):
        self.release.write_text("LAYOUT=ab\n")
        self.assertEqual(self.deploy("launcher", "--", "couchmix@host").returncode, 0)
        self.assertEqual(self.deploy("launcher", "--", "-oProxyCommand=bad").returncode, 2)

    def test_invalid_hosts_and_retired_install_flags_are_rejected_locally(self):
        for component in SCRIPTS:
            for args in (["-oProxyCommand=bad"], ["a@host;echo"], ["couchmix@host", "--image"]):
                self.assertEqual(self.deploy(component, *args).returncode, 2, args)
        self.assertEqual(self.log.read_text(), "")


if __name__ == "__main__":
    unittest.main()
