"""Provider selection and manual itch.io previews without live network requests."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from test_pack import run, write
from kit import submit
from library import itch


class ItchSubmit(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        self.root = Path(temp.name).resolve()
        games = {"paid": {"exec": ["bin/game"]}, "free": {"entry": "index.html"}}
        write(self.root / "couchmix.json", json.dumps({"games": games}))
        self.config = self.root / "couchmix-dev.json"
        self.target = {"target": "itch:alice/paid", "game_id": 123456, "mode": "local",
                       "targets": ["arm64"], "exports": {"full": "dist/full"}}
        write(self.config, json.dumps({"publish": {"paid": self.target}}))
        remote = mock.patch.object(submit, "_submit", return_value={"ok": True, "provider": "github"})
        self.github = remote.start()
        self.addCleanup(remote.stop)
        public = mock.patch.object(itch, "Source")
        self.source = public.start().return_value
        self.addCleanup(public.stop)
        self.source.resolve.return_value = {"game_id": 123456}
        self.source.channels.return_value = {"couchmix-linux-arm64": "v1"}
        installed = mock.patch.object(submit.shutil, "which", return_value="/fake/gh")
        installed.start()
        self.addCleanup(installed.stop)
        gh = mock.patch.object(submit.subprocess, "run")
        self.gh = gh.start()
        self.addCleanup(gh.stop)

    def command(self, *args, ok=True):
        status, out, err = run("submit", "--json", *args, cwd=self.root)
        self.assertEqual(status, 0 if ok else 1, (out, err))
        return json.loads(out), err

    def test_all_flags_participate_in_provider_selection(self):
        for flags in (("--game", "free", "--support", "paid"),
                      ("--game", "paid", "--no-support", "free"),
                      ("--support", "free", "--no-support", "PAID")):
            report, _ = self.command(*flags, "--yes", ok=False)
            self.assertIn("separately", report["error"])
            self.assertIn("--game free", report["error"])
            self.assertIn("--game paid", report["error"])
        for flag in ("--game", "--support", "--no-support"):
            report, _ = self.command("--game", "paid", flag, "typo", "--yes", ok=False)
            self.assertIn("Unknown game", report["error"])
            self.assertIn("typo", report["error"])
        self.github.assert_not_called()
        self.source.resolve.assert_not_called()
        self.gh.assert_not_called()

    def test_remote_github_game_does_not_require_local_build_settings(self):
        write(self.config, json.dumps({"watch": 7, "build": [], "publish": {"paid": self.target}}))
        self.assertEqual(self.command("--game", "free")[0]["provider"], "github")
        self.config.unlink()
        self.assertEqual(self.command("--support", "free")[0]["provider"], "github")
        write(self.config, "{broken")
        self.assertEqual(self.command("--repo", "alice/arcade", "--game", "paid")[0]["provider"], "github")
        self.source.resolve.assert_not_called()

    def test_malformed_publish_settings_never_fall_back_to_github(self):
        for broken in ('{"publish":', '{"publish": {}, "publish": {}}', '{"publish": null}',
                       '{"publish": {"paid": null}}', '{"publish": {"PAID": {}}}',
                       '{"publish": {"paid": {"target": "itch:"}}}'):
            write(self.config, broken)
            self.command("--game", "paid", "--yes", ok=False)
        self.github.assert_not_called()
        self.gh.assert_not_called()

    def test_broken_manifest_does_not_hide_a_local_itch_target(self):
        write(self.root / "couchmix.json", "{broken")
        report, _ = self.command("--game", "paid", "--yes", ok=False)
        self.assertIn("couchmix.json", report["error"])
        self.github.assert_not_called()
        self.assertEqual(self.command("--game", "free")[0]["provider"], "github")

    def test_signed_out_dry_run_prints_manual_approval_and_never_writes(self):
        for error in (b"To get started, run: gh auth login", b"gh: Bad credentials (HTTP 401)"):
            self.gh.reset_mock()
            self.gh.return_value = subprocess.CompletedProcess([], 1, b"", error)
            report, err = self.command("--game", "paid", "--dry-run", "--yes")
            self.assertTrue(report["manual"])
            self.assertEqual(report["entry"]["project"], "alice/paid")
            self.assertEqual(report["path"], "itch/123456.json")
            self.assertIsNone(report["url"])
            self.assertIn("https://github.com/couchmix/catalog", err)
            self.gh.assert_called_once()
            self.assertEqual(self.gh.call_args.args[0][-1], "repos/couchmix/catalog/git/ref/heads/main")
        report, _ = self.command("--game", "paid", "--yes", ok=False)
        self.assertIn("gh auth login", report["error"])
        self.gh.return_value = subprocess.CompletedProcess([], 1, b"", b"gh: unavailable (HTTP 503)")
        report, _ = self.command("--game", "paid", "--dry-run", ok=False)
        self.assertIn("HTTP 503", report["error"])
        self.github.assert_not_called()

    def test_invalid_itch_data_does_not_blame_github(self):
        self.source.resolve.return_value = {}
        with mock.patch.object(submit.shutil, "which", return_value=None):
            report, _ = self.command("--game", "paid", "--dry-run", ok=False)
        self.assertIn("itch.io project", report["error"])
        self.assertNotIn("GitHub", report["error"])
        self.gh.assert_not_called()
