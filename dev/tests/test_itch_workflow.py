"""Release-kit URL pins, isolated builders, protected triggers and Butler boundaries."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_pack import REPO
from cli_common import Fail
from kit import itch_butler as butler, itch_workflow as workflow
from kit.itch_target import Target
from library import itch


class Workflow(unittest.TestCase):
    def test_official_release_uses_versioned_tag_and_verifies_exact_zipapp(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            app = folder / "couchmix.pyz"
            subprocess.run([sys.executable, Path(REPO) / "dev/build-release.py", "--tag", "v2.3.4",
                            "--dist-dir", folder], check=True, cwd=folder, capture_output=True)
            program = """
import sys
sys.path.insert(0, sys.argv[1])
from kit import itch_target, itch_workflow
web = itch_target.Target("alice/game", 42, "actions", ("web",), {"full": "dist"})
print(itch_workflow.generate("game", web))
"""
            text = subprocess.check_output([sys.executable, "-I", "-c", program, app], cwd=folder, text=True)
            self.assertEqual(text.count("/releases/download/v2.3.4/couchmix.pyz"), 3)
            self.assertEqual(text.count(hashlib.sha256(app.read_bytes()).hexdigest() + "  /tmp/couchmix.pyz"), 3)
            self.assertNotIn("container:", text)
            self.assertNotIn("sdk:v1", text)
            self.assertEqual(text.count("runner: ubuntu-24.04}"), 1)
            self.assertEqual(text.count("--proto '=https' --proto-redir '=https'"), 4)

    def test_source_builds_outside_the_game_without_private_checkout_credentials(self):
        native = Target("alice/game", 42, "actions", ("arm64", "amd64"), {"full": "dist/{arch}"})
        sha = "a" * 40
        text = workflow.generate("game", native, existing=workflow.HEADER + "source " + sha)
        self.assertEqual(text.count("actions/checkout@"), 1)
        self.assertIn("persist-credentials: false", text)
        self.assertIn("container: ghcr.io/couchmix/sdk:v1", text)
        self.assertEqual(text.count("mktemp -d /tmp/couchmix-cli."), 3)
        self.assertEqual(text.count(f"https://github.com/couchmix/couchmix-launcher.git '{sha}'"), 3)
        self.assertEqual(text.count(f"test \"$(git rev-parse FETCH_HEAD)\" = '{sha}'"), 3)
        self.assertNotIn("repository: couchmix/couchmix-launcher", text)
        self.assertNotIn(".publisher", text)
        self.assertIn("!github.ref_protected", text)
        self.assertIn("::error::", text)
        self.assertIn("exit 1", text)
        self.assertIn("Use --upload", self._dry_run(native))

    def _dry_run(self, target):
        args = SimpleNamespace(json=True, dry_run=True)
        project = SimpleNamespace(name="game", repo=Path.cwd())
        report = {"prerequisites": []}
        with patch.object(workflow, "_preflight"), patch("sys.stderr", io.StringIO()):
            workflow.tag(args, project, target, "game/v1", report)
        warning, = report["warnings"]
        self.assertIn("unprotected tag", warning)
        return warning


class Butler(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, {"HOME": tmp.name, "USERPROFILE": tmp.name}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_draft_verification_no_redirect_or_key_in_url(self):
        os.environ["BUTLER_API_KEY"] = " mock-credential\n"
        game = {"url": "https://alice.itch.io/game", "id": 42}
        with patch.object(butler, "build_opener") as opener:
            request = opener.return_value.open
            request.return_value = io.BytesIO(json.dumps({"game": game}).encode())
            butler.verify_draft("alice/game", 42)
            self.assertIsInstance(opener.call_args.args[0], itch.NoRedirect)
            req, = request.call_args.args
            self.assertEqual(req.full_url, "https://api.itch.io/games/42")
            self.assertEqual(req.get_header("Authorization"), "mock-credential")
            self.assertEqual(req.get_header("Accept"), "application/vnd.itch.v2")
            self.assertEqual(req.get_method(), "GET")
            self.assertGreater(request.call_args.kwargs["timeout"], 0)
            for value in (b"?", b"x" * 262145, b'{"game": null}', b'{"game": {}}',
                          json.dumps({"game": dict(game, id=999)}).encode(),
                          json.dumps({"game": dict(game, url="https://other.itch.io/game")}).encode()):
                request.return_value = io.BytesIO(value)
                with self.assertRaises(Fail):
                    butler.verify_draft("alice/game", 42)
            request.side_effect = OSError("mock-credential")
            with self.assertRaises(Fail) as raised:
                butler.verify_draft("alice/game", 42)
            self.assertNotIn("mock-credential", str(raised.exception))

    def test_credential_path_env_trimming_and_eof(self):
        xdg = self.home / "custom"
        path = xdg / "itch/butler_creds"
        os.environ.update(XDG_CONFIG_HOME=str(xdg), BUTLER_API_KEY=" \n")
        with patch.object(sys, "platform", "linux"), patch.object(subprocess, "run") as run:
            self.assertFalse(butler.credentials())
            with patch("builtins.input", side_effect=EOFError):
                butler.offer_login("butler")
            with patch("builtins.input", return_value="no"):
                butler.offer_login("butler")
            run.assert_not_called()
            with patch("builtins.input", return_value="yes"):
                butler.offer_login("butler")
            self.assertEqual(run.call_args.args[0], ["butler", "login"])
            self.assertEqual(run.call_args.kwargs["env"]["XDG_CONFIG_PATH"], str(path))
            self.assertNotIn("BUTLER_API_KEY", run.call_args.kwargs["env"])
            path.parent.mkdir(parents=True)
            path.write_text(" stored\n")
            self.assertEqual(butler.credentials(), "stored")
            os.environ["BUTLER_API_KEY"] = " provided\n"
            self.assertEqual(butler.credentials(), "provided")
            run.return_value = SimpleNamespace(returncode=0, stdout=b'{"type":"result","value":{}}')
            butler._run("butler", "status", "42")
            self.assertEqual(run.call_args.kwargs["env"]["BUTLER_API_KEY"], "provided")

    def test_numeric_status_echo_and_nullable_first_upload_fields(self):
        # Butler 15.32.0 echoes the numeric target as a string, even when
        # its first page of channels is empty.
        for empty in ([], None):
            with patch.object(butler, "_run", return_value={"target": "42", "channels": empty}) as query:
                self.assertEqual(butler._status("butler", 42), {})
                query.assert_called_once_with("butler", "status", "42")
        for bad in ({"target": "42"}, {"target": "42", "channels": {}},
                    {"target": "alice/game", "channels": []}, {"target": "43", "channels": []}):
            with patch.object(butler, "_run", return_value=bad), self.assertRaises(Fail):
                butler._status("butler", 42)
        head = {"id": 112, "state": "completed", "version": 3}
        for build in (None, head, dict(head, userVersion=None), dict(head, userVersion=""),
                      dict(head, state="failed")):
            row = dict(name="couchmix-web", head=build, pending=None, uploadId=81)
            with patch.object(butler, "_run", return_value={"target": "42", "channels": [row]}):
                self.assertEqual(butler._status("butler", 42), {"couchmix-web": row})
            self.assertFalse(butler._receipt("butler", "42:couchmix-web", "v1", self.home, row, {}))
        row["pending"] = dict(head, state="queued")
        with patch.object(butler, "_run", return_value={"target": "42", "channels": [row]}):
            current = butler._status("butler", 42)["couchmix-web"]
        report = {}
        with self.assertRaises(Fail):
            butler._receipt("butler", "42:couchmix-web", "v1", self.home, current, report)
        self.assertEqual(report, {"status": "pending", "build_id": 112})
