"""Offline creator journey, including a private monorepo and real staged tarballs."""
import base64
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from test_pack import REPO, EM_X86_64, archives, cmdev, elf, manifest, run, write
from test_publish import git
from cli_common import Fail
from kit import itch_butler, itch_target, itch_workflow, new, publish, scaffold
from library import itch

SLUG = "star-hop"
ADDRESS = "itch:alice/star-hop"
INFO = {"game_id": 123456, "project": "alice/star-hop", "title": "Star Hop"}
NATIVE = ("--arch", "arm64", "--arch", "amd64")
FULL = ("--full-dir", "dist/{arch}/full")
DEMO = ("--demo-dir", "dist/{arch}/demo")
SCRIPT = """\
import json
import os
from pathlib import Path
arch = os.environ["COUCHMIX_ARCH"]
edition = os.environ["COUCHMIX_EDITION"]
assert os.environ["COUCHMIX_BUILD_PROFILE"] == "release" and "BUTLER_API_KEY" not in os.environ
root = Path("dist") / arch / edition
root.mkdir(parents=True, exist_ok=True)
if arch == "web":
    (root / "index.html").write_text("<p>" + edition + "</p>")
    (root / "play.js").write_text("() => {}")
else:
    (root / "bin").mkdir(exist_ok=True)
    (root / "bin/play").write_bytes(Path(arch).read_bytes() + edition.encode())
"""


class Creator(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        self.home = Path(tmp.name).resolve()
        self.repo = self.home / "private-source"
        self.root = self.repo / "games/paid"
        self.server = self.home / "fake/server.json"
        self.config = self.root / "couchmix-dev.json"
        self.workflow = self.repo / ".github/workflows/release-star-hop.yml"
        self.games = {SLUG: {"path": "games/paid", "exec": ["bin/play"], "description": "Fly!", "players": 3,
                             "internet": True, "content_rating": {"oars-1.1": {}}},
                      "sibling": {"path": "games/paid", "entry": "index.html"},
                      "other": {"path": "games/paid/other", "entry": "index.html"}}
        self.write_manifest()
        self.settings = {"build": "python3 build.py", "watch": ["src/*"], "console": "living-room"}
        write(self.config, json.dumps(self.settings))
        write(self.root / "build.py", SCRIPT)
        write(self.root / "src/main.c", b"private")
        write(self.root / "other/index.html", b"sibling")
        write(self.root / "arm64", elf(align=16384))
        write(self.root / "amd64", elf(EM_X86_64, align=4096))
        write(self.server, '{"id":123456}')
        self.bin = self.home / "bin"
        write(self.bin / "butler", Path(__file__).with_name("fake_butler.py").read_bytes(), 0o755)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GH_", "GITHUB_"))}
        env.update(PATH=str(self.bin) + os.pathsep + os.environ["PATH"], HOME=str(self.home),
                   XDG_CONFIG_HOME=str(self.home / "config"), GIT_CONFIG_NOSYSTEM="1",
                   BUTLER_API_KEY="creator-credential", FAKE_BUTLER=str(self.server.parent),
                   FAKE_SUBMIT=str(self.home / "submit.json"))
        env_patch = mock.patch.dict(os.environ, env, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        lookup = mock.patch.object(itch, "Source")
        self.source = lookup.start().return_value
        self.source.resolve.return_value = INFO
        self.source.channels.return_value = {"couchmix-linux-arm64": "v1.0"}
        self.addCleanup(lookup.stop)

    def write_manifest(self):
        write(self.repo / "couchmix.json", json.dumps({"games": self.games}))

    def state(self, **updates):
        state = json.loads(self.server.read_bytes())
        if updates:
            state.update(updates)
            write(self.server, json.dumps(state))
        return state

    def cli(self, *args, ok=True):
        code, out, err = run(*args, "--game", SLUG, "--json", cwd=self.root)
        self.assertEqual(code, 0 if ok else 1, (out, err))
        self.assertNotIn("creator-credential", out + err)
        self.assertNotIn("never-print", out + err)
        return json.loads(out)

    def setup_target(self, *additional, mode="local", ok=True):
        return self.cli("publish-target", ADDRESS, "--yes", "--mode", mode, *FULL, *additional, ok=ok)

    def web(self, *additional, mode="local"):
        self.games[SLUG] = {"path": "games/paid", "entry": "index.html"}
        self.write_manifest()
        return self.setup_target(*additional, mode=mode)

    def test_local_config_keeps_legacy_behavior_but_publishing_rejects_ambiguous_json(self):
        write(self.config, '{"name":"earlier","name":"later"}')
        self.assertEqual(cmdev.Project(self.root, SLUG).title, "later")
        write(self.config, '{"publish":{"star-hop":{}},"publish":{}}')
        for command in (("publish-target",), ("release", "v1.0.0", "--dry-run")):
            report = self.cli(*command, ok=False)
            self.assertIn("couchmix-dev.json", report["error"])
            self.assertIn("Duplicate JSON field", report["error"])
        self.assertIn("couchmix-dev.json", self.cli("submit", "--dry-run", ok=False)["error"])
        with mock.patch.dict(os.environ, GITHUB_EVENT_NAME="push", GITHUB_REF_NAME="star-hop/v1",
                             GITHUB_REF_TYPE="tag", GITHUB_REF_PROTECTED="true", INPUT_GAME=SLUG):
            for command in (("github-action",),
                            ("itch-ci", "package", "--stage", str(self.home / "stage"), "--game", SLUG,
                             "--target", INFO["project"], "--game-id", str(INFO["game_id"]),
                             "--targets", "web", "--arch", "web")):
                code, out, err = run(*command, cwd=self.repo)
                self.assertEqual(code, 1)
                self.assertIn("couchmix-dev.json", out + err)
                self.assertIn("Duplicate JSON field", out + err)
        for invalid in ("NaN", "Infinity"):
            write(self.config, '{"value":' + invalid + '}')
            with self.assertRaisesRegex(Fail, "couchmix-dev.json.*Invalid JSON number"):
                cmdev.Project.for_publish(self.root, SLUG)
        write(self.config, '{')
        with self.assertRaisesRegex(Fail, "couchmix-dev.json"):
            cmdev.Project(self.root, SLUG)

    def test_setup_preserves_shared_settings_and_reports_every_change(self):
        self.settings["publish"] = {"sibling": {"preserve": True}}
        original = json.dumps(self.settings)
        write(self.config, original)
        plan = self.setup_target(*NATIVE, *DEMO, "--dry-run")
        self.assertEqual(self.config.read_text(), original)
        self.assertEqual(len(plan["channels"]), 4)
        self.assertIn("+    \"star-hop\"", plan["diff"]["games/paid/couchmix-dev.json"])
        self.assertEqual(self.setup_target(*NATIVE, *DEMO)["publish"], plan["publish"])
        self.assertEqual(self.setup_target(*NATIVE, *DEMO)["diff"], {})
        self.assertEqual(self.cli("publish-target")["publish"]["game_id"], 123456)
        self.cli("publish-target", "--remove", "--yes")
        self.assertEqual(json.loads(self.config.read_bytes()), self.settings)
        self.assertIsNone(self.cli("publish-target")["publish"])
        self.assertFalse(self.workflow.exists())
        self.config.unlink()
        self.setup_target(*NATIVE)
        self.assertEqual(set(json.loads(self.config.read_bytes())), {"publish"})

    def test_safe_setup_and_drafts(self):
        original = self.config.read_bytes()
        for folder in (".", "../out", "/tmp/out", "C:\\private", "other/files", "{slug}/full",
                       "dist/{arch}/full/./files", "dist/$(date)", "dist"):
            self.setup_target(*NATIVE, "--full-dir", folder, ok=False)
        self.setup_target(*NATIVE, "--demo-dir", "dist/{arch}/full/sub", ok=False)
        self.setup_target(*NATIVE, "--game-id", "123", ok=False)
        self.assertEqual(self.config.read_bytes(), original)
        self.source.resolve.side_effect = itch.Missing()
        self.setup_target(*NATIVE, ok=False)
        with mock.patch.dict(os.environ, {"BUTLER_API_KEY": ""}):
            self.setup_target(*NATIVE, "--game-id", "123456")
        self.source.resolve.side_effect = None
        self.source.resolve.return_value = dict(INFO, game_id=2222)
        self.assertIn("changed", self.setup_target(*NATIVE, ok=False)["error"])
        self.assertIn("changed", self.cli("release", "v1", ok=False)["error"])
        self.assertNotIn("pushes", self.state())

    def test_utf8_settings_and_exclusive_writer_without_hardlinks(self):
        write(self.config, json.dumps(dict(self.settings, name="Hélice 🌀")))
        self.setup_target(*NATIVE)
        self.assertIn("Hélice 🌀".encode(), self.config.read_bytes())
        self.assertNotIn(b"\r", self.config.read_bytes())
        path = self.home / "release.yml"
        with mock.patch.object(os, "link", side_effect=OSError(errno.EPERM, "unsupported")):
            self.assertTrue(scaffold.write(path, "generated", force=False))
            self.assertFalse(scaffold.write(path, "changed", force=False))
        self.assertEqual(path.read_bytes(), b"generated")

    @unittest.skipIf(os.name == "nt", "fake Butler is a POSIX executable")
    def test_demo_retry_with_no_full_build_and_runtime_models(self):
        self.web(*DEMO)
        (self.root / "dist/web/full").mkdir(parents=True)
        export = self.root / "dist/web/demo"
        write(export / "index.html", "Demo")
        write(export / "stage.map", "level")
        write(export / "player.obj", "v 1 2 3")
        alias = self.home / "alias"
        alias.symlink_to(self.root)
        command = ("release", "v1", "--edition", "demo", "--no-build", "--dir",
                   str(alias / "dist/web/full/../demo"))
        for name in ("main.js.map", "game.css.map", "bin.obj"):
            write(export / name, b"\0")
            self.cli(*command, ok=False)
            (export / name).unlink()
        result = self.cli(*command)
        self.assertIn("player.obj", result["inventory"][0]["files"])
        self.assertEqual(result["channels"], ["couchmix-web-demo"])

    def test_invalid_settings_never_fall_back_to_git(self):
        for setting in (None, [], {SLUG: None}, {SLUG: {"target": "itch:"}}, {"STAR-HOP": {}}):
            write(self.config, json.dumps({"publish": setting}))
            with mock.patch.object(publish, "Release", side_effect=AssertionError):
                self.cli("release", "v1", ok=False)
        write(self.config, '{"publish": {}, "publish": {}}')
        self.cli("release", "v1", ok=False)

    def test_release_flags_and_dry_run(self):
        self.setup_target(*NATIVE, *DEMO)
        for flags in (("other/v1",), ("v1-beta",), ("v1", "--repo", "foo/bar"), ("v1", "--allow-dirty"),
                      ("v1", "--no-generate-notes"), ("v1", "--prerelease"), ("v1", "--notes", ""),
                      ("v1", "--dir", "dist/arm64/full"), ("v1", "--arch", "web")):
            self.cli("release", *flags, ok=False)
        with mock.patch.dict(os.environ, {"PATH": "", "BUTLER_API_KEY": ""}):
            preview = self.cli("release", "star-hop/v1.0", "--dry-run")
        self.assertEqual((len(preview["channels"]), preview["version"]), (4, "v1.0"))
        self.assertEqual(len(preview["prerequisites"]), 2)
        self.assertFalse((self.root / "dist").exists())
        self.assertEqual(self.state(), {"id": 123456})

    def test_export_exclusions_even_if_ignored_and_abi_validation(self):
        self.setup_target("--arch", "arm64")
        folder = self.root / "dist/arm64/full"
        command = ("release", "v1", "--no-build")
        write(folder / "bin/play", elf(align=4096))
        self.cli(*command, ok=False)
        write(folder / "bin/play", elf(EM_X86_64))
        self.cli(*command, ok=False)
        write(folder / "bin/play", elf())
        for name in ("src/ignored.c", "couchmix.json", "couchmix-dev.json", ".env", ".git/config",
                     "keys/token.pem", "__pycache__/compiled.pyc"):
            path = write(folder / name)
            self.cli(*command, ok=False)
            path.unlink()
            if path.parent != folder:
                path.parent.rmdir()
        self.cli(*command, "--dir", ".", ok=False)
        self.cli(*command, "--dir", "other", ok=False)
        if os.name != "nt":
            (folder / "link").symlink_to(folder / "bin/play")
            self.cli(*command, ok=False)
            (folder / "link").unlink()
            os.link(self.root / "src/main.c", folder / "hidden")
            self.cli(*command, ok=False)
        self.assertNotIn("pushes", self.state())

    def test_identical_edition_and_missing_web_runtime(self):
        self.web(*DEMO)
        for edition in ("demo", "full"):
            write(self.root / "dist/web" / edition / "index.html", "<p>Same</p>")
        command = ("release", "v1", "--no-build")
        self.assertIn("identical", self.cli(*command, ok=False)["error"])
        self.assertIn("identical", self.cli(*command, "--edition", "demo", ok=False)["error"])
        (self.root / "dist/web/full/index.html").unlink()
        self.cli(*command, ok=False)
        self.assertNotIn("pushes", self.state())

    @unittest.skipIf(os.name == "nt", "fake Butler is a POSIX executable")
    def test_private_native_then_web_installables_no_git(self):
        (self.bin / "python3").symlink_to(sys.executable)
        with mock.patch.dict(os.environ, {"PATH": str(self.bin)}):
            self.setup_target(*NATIVE, *DEMO)
            first = self.cli("release", "star-hop/v1.0")
            self.assertIn("https://itch.io/game/edit/123456", first["summary"])
            self.assertTrue(all(row["hidden"] for row in first["uploads"]))
            retry = self.cli("release", "v1.0")
            self.assertTrue(all(row["unchanged"] for row in retry["uploads"]))
            second = self.cli("release", "v1.1")
            self.assertNotIn("New hidden", second["summary"])
            self.assertEqual(len(self.state()["pushes"]), 8)
            self.web(*DEMO)
            self.cli("release", "v1.1")
        for channel, (arch, edition) in itch.CHANNELS.items():
            folder = self.server.parent / channel
            data = itch.validate_descriptor(json.loads((folder / itch.DESCRIPTOR).read_bytes()))
            self.assertEqual(data["version"], "v1.1")
            unpacked = self.home / "installed" / channel
            unpacked.mkdir(parents=True)
            archives.unpack(folder / data["archive"], unpacked, data["archive"])
            tree = manifest.load_tree(unpacked, arch=arch)
            self.assertEqual(tree.arch, arch)
            games = json.loads((unpacked / "couchmix.json").read_bytes())["games"]
            self.assertEqual(set(games), {SLUG})
            self.assertNotIn("path", games[SLUG])
            self.assertFalse((unpacked / "src").exists())
            self.assertFalse((unpacked / "other").exists())
            self.assertIn(edition.encode(), (unpacked / ("index.html" if arch == "web" else "bin/play")).read_bytes())

    @unittest.skipIf(os.name == "nt", "fake Butler is a POSIX executable")
    def test_partial_retry_new_demo_and_lost_receipt(self):
        self.setup_target(*NATIVE, *DEMO)
        self.state(fail="couchmix-linux-arm64-demo")
        report = self.cli("release", "v1", ok=False)
        self.assertEqual([row["status"] for row in report["uploads"]],
                         ["completed", "failed", "unattempted", "unattempted"])
        self.assertIn("New hidden", report["summary"])
        self.state(fail=None, lost_receipt="couchmix-linux-amd64")
        fixed = self.cli("release", "v1")
        self.assertTrue(fixed["uploads"][0]["unchanged"])
        self.assertEqual(len(self.state()["pushes"]), 5)
        self.state(ambiguous=True)
        self.cli("release", "v2", ok=False)
        self.assertEqual(len(self.state()["pushes"]), 5)

    @unittest.skipIf(os.name == "nt", "fake Butler is a POSIX executable")
    def test_changed_bytes_same_version_refused_and_writers_excluded(self):
        self.web()
        self.cli("release", "v1")
        write(self.root / "dist/web/full/play.js", "changed")
        command = ("release", "v1", "--no-build", "--dir", "dist/web/full")
        self.assertIn("different bytes", self.cli(*command, ok=False)["error"])
        with itch_butler.writer(123456):
            self.assertIn("already publishing", self.cli(*command, ok=False)["error"])
        self.assertEqual(len(self.state()["pushes"]), 1)

    def test_starter_defaults_and_create_only(self):
        root = self.home / "star-hop"
        new.create(root)
        self.root = root
        preview = self.cli("publish-target", ADDRESS, "--dry-run")
        self.assertEqual(preview["publish"]["targets"], ["arm64", "amd64"])
        self.assertEqual(preview["publish"]["exports"], {"full": "dist/{arch}/full"})
        self.cli("publish-target", ADDRESS, "--yes")
        self.assertEqual(self.cli("publish-target", ADDRESS, "--yes")["diff"], {})
        env = dict(os.environ, COUCHMIX_EDITION="full", COUCHMIX_ARCH="arm64")
        subprocess.run([sys.executable, "build.py"], check=True, env=env, cwd=self.root)
        self.assertEqual((root / "dist/arm64/full/bin/game").read_bytes(), (root / "bin/game").read_bytes())
        self.assertFalse((root / "dist/arm64/full/src").exists())
        self.assertTrue(itch_workflow._separate((root / ".github/workflows/release.yml").read_text(), SLUG))
        workflow = root / ".github/workflows/release-star-hop.yml"
        self.assertIn("ubuntu-24.04-arm", workflow.read_text())
        workflow.write_text("creator workflow\n")
        before = (root / "couchmix-dev.json").read_bytes()
        preview = self.cli("publish-target", ADDRESS, "--dry-run", "--arch", "amd64", ok=False)
        self.assertIn("-creator workflow", next(iter(preview["diff"].values())))
        self.cli("publish-target", ADDRESS, "--yes", "--arch", "amd64", ok=False)
        self.assertEqual(workflow.read_text(), "creator workflow\n")
        self.assertEqual((root / "couchmix-dev.json").read_bytes(), before)
        self.cli("publish-target", "--remove", "--yes")
        self.assertTrue(workflow.exists())

    def test_tag_preflight_requires_committed_private_settings_and_isolated_trigger(self):
        git("init", "-q", "-b", "main", cwd=self.repo)
        git("remote", "add", "origin", "git@github.com:alice/private.git", cwd=self.repo)
        self.setup_target(*NATIVE, mode="actions")
        text = self.workflow.read_text()
        self.assertIn("tags: ['star-hop/v*']", text)
        self.assertIn("contents: read", text)
        self.assertNotIn("contents: write", text)
        self.assertNotIn("pull_request", text)
        self.assertIn("github.ref_protected", text)
        self.assertNotIn("release-action", text)
        self.assertIn("retention-days: 1", text)
        self.assertEqual(text.count("secrets.BUTLER_API_KEY"), 1)
        before_secret, after = text.split("BUTLER_API_KEY:")
        self.assertIn("needs: validate", before_secret)
        self.assertIn("sha256sum --check --strict", before_secret)
        self.assertNotIn("uses:", after)
        self.assertIn("itch-ci publish", after)
        self.assertTrue(self.cli("release", "v1", "--dry-run")["prerequisites"])

        def commit():
            git("add", ".", cwd=self.repo)
            git("-c", "user.name=Dev", "-c", "user.email=dev@example.com", "commit", "-qm", "test", cwd=self.repo)

        old = self.workflow.parent / "release.yml"
        write(old, scaffold.HEADER.format(prefix="star-hop/"))
        commit()
        self.assertIn("manually", self.cli("release", "v1", ok=False)["error"])
        write(old, "on: [push]\n")
        commit()
        self.assertIn("manually", self.cli("release", "v1", ok=False)["error"])
        write(old, scaffold.HEADER.format(prefix="sibling/"))
        commit()
        with mock.patch.object(publish.Release, "gh", return_value=mock.Mock(stdout='{"private": false}')):
            self.assertIn("private", self.cli("release", "v1", ok=False)["error"])
        self.assertEqual(git("tag", "-l", cwd=self.repo), "")
        self.assertFalse((self.root / "dist").exists())

    @unittest.skipIf(os.name == "nt", "fake Butler is a POSIX executable")
    def test_web_ci_preserves_two_edition_artifacts_and_summary(self):
        self.web(*DEMO, mode="actions")
        self.assertEqual(self.workflow.read_text().count("runner: ubuntu-24.04"), 1)
        self.assertNotIn("ubuntu-24.04-arm", self.workflow.read_text())
        stage = self.home / "stage"
        output = self.home / "output"
        summary = self.home / "summary"

        def job(step, *extra, ok=True):
            args = ("itch-ci", step, "--stage", str(stage), "--game", SLUG, "--target", INFO["project"],
                    "--game-id", str(INFO["game_id"]), "--targets", "web", "--demo", *extra)
            code, out, err = run(*args, cwd=self.repo if step == "package" else self.home)
            self.assertEqual(code, 0 if ok else 1, (out, err))
            return out + err

        job("package", "--arch", "web", ok=False)
        with mock.patch.dict(os.environ, GITHUB_EVENT_NAME="push", GITHUB_REF_NAME="star-hop/v1",
                             GITHUB_REF_TYPE="tag", GITHUB_REF_PROTECTED="true", GITHUB_ACTIONS="true",
                             GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(summary)):
            job("package", "--arch", "web")
            job("verify")
            job("publish", ok=False)
            os.environ["COUCHMIX_MATRIX_DIGEST"] = output.read_text().strip().split("=")[1]
            descriptor = stage / "web/full" / itch.DESCRIPTOR
            original = descriptor.read_bytes()
            descriptor.write_bytes(original + b" ")
            self.assertIn("digest", job("publish", ok=False))
            descriptor.write_bytes(original)
            bad = write(stage / "web/demo/unexpected", "secret")
            self.assertIn("Unexpected", job("verify", ok=False))
            bad.unlink()
            bad = stage / "web/demo/star-hop-web.tar.gz"
            saved = bad.read_bytes()
            bad.write_bytes(saved[:-1] + b"!")
            self.assertIn("digest", job("verify", ok=False))
            bad.write_bytes(saved)
            self.state(fail="couchmix-web-demo")
            job("publish", ok=False)
            self.assertIn("couchmix-web (full)", summary.read_text())
            self.assertNotIn("creator-credential", summary.read_text())
            self.state(fail=None)
            job("publish")
            self.assertIn("couchmix-web-demo (demo)", summary.read_text())

    def test_submissions_are_public_allowlists_and_batches_are_explicit(self):
        self.setup_target(*NATIVE)
        with mock.patch.object(shutil, "which", return_value=None):
            report = self.cli("submit", "--dry-run")
            self.assertTrue(report["manual"])
            self.assertEqual(report["path"], "itch/123456.json")
            self.assertEqual(report["entry"], {"game_id": 123456, "project": "alice/star-hop", "slug": SLUG,
                                               "description": "Fly!", "players": 3,
                                               "internet": True, "content_rating": {"oars-1.1": {}}})
            self.assertNotIn("private-source", json.dumps(report))
            self.assertNotIn("bin/play", json.dumps(report))
            self.cli("submit", "--support", SLUG, ok=False)
            self.assertIn("separately", self.cli("submit", "--game", "sibling", ok=False)["error"])
            self.source.channels.return_value = {"couchmix-linux-amd64-demo": "v1"}
            self.cli("submit", ok=False)
            self.source.channels.return_value = {"couchmix-web": "v1", "couchmix-linux-arm64": "v1"}
            cfg = json.loads(self.config.read_bytes())
            cfg["publish"]["sibling"] = {"game_id": 65, "target": "itch:bob/second", "mode": "local",
                                         "targets": ["web"], "exports": {"full": "another"}}
            write(self.config, json.dumps(cfg))
            self.source.resolve.side_effect = lambda slug: INFO if slug == INFO["project"] else {"game_id": 65}
            batch = self.cli("submit", "--game", "sibling", "--dry-run")
            self.assertEqual({row["path"] for row in batch["submissions"]}, {"itch/123456.json", "itch/65.json"})

    @unittest.skipIf(os.name == "nt", "fake gh is a POSIX executable")
    def test_real_submission_fork_retry_and_unchanged_listing(self):
        self.setup_target(*NATIVE)
        write(self.bin / "gh", Path(__file__).with_name("fake_submit_gh.py").read_bytes(), 0o755)
        file = write(Path(os.environ["FAKE_SUBMIT"]), json.dumps({"file": "itch/123456.json", "writes": []}))
        proposed = self.cli("submit", "--dry-run")
        self.assertEqual(json.loads(file.read_bytes())["writes"], [])
        for _ in range(2):
            result = self.cli("submit", "--yes")
            self.assertEqual(result["url"], "https://github.com/couchmix/catalog/pull/1")
        state = json.loads(file.read_bytes())
        self.assertEqual(state["writes"], ["fork", "branch", "commit", "PR"])
        self.assertEqual(json.loads(base64.b64decode(state["changed"])), proposed["entry"])
        self.assertIn("https://alice.itch.io/star-hop", state["pr_text"])
        self.assertNotIn("private", state["pr_text"])
        state.update(current=proposed["entry"])
        write(file, json.dumps(state))
        self.source.channels.return_value = {"couchmix-linux-arm64": "v2.0"}
        self.assertFalse(self.cli("submit", "--yes")["changed"])
        self.assertEqual(json.loads(file.read_bytes())["writes"], state["writes"])

    def test_packaged_kit_help_completion_and_dry_run(self):
        self.setup_target(*NATIVE)
        app = self.home / "couchmix.pyz"
        subprocess.run([sys.executable, Path(REPO) / "dev/build-zipapp.py", "-o", app, "--version", "7.8.9"],
                       check=True, cwd=self.home)

        def isolated(*args):
            result = subprocess.run([sys.executable, "-I", app, *args], cwd=self.repo, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout

        self.assertIn("--full-dir", isolated("publish-target", "--help"))
        self.assertIn("--edition", isolated("release", "--help"))
        self.assertIn("--game", isolated("submit", "--help"))
        for shell in ("bash", "zsh", "fish", "powershell"):
            text = isolated("completion", shell)
            self.assertIn("publish-target", text)
            self.assertIn("--demo-dir", text)
            self.assertIn("--edition", text)
            self.assertNotIn("itch-ci", text)
        report = json.loads(isolated("release", "--game", SLUG, "v1", "--dry-run", "--json"))
        self.assertEqual(report["provider"], "itch")
        check = 'import sys; sys.path.insert(0,sys.argv[1]); from kit.itch_workflow import _pin; print(_pin(None))'
        pin = subprocess.check_output([sys.executable, "-I", "-c", check, app], cwd=self.home, text=True)
        self.assertEqual(pin.strip(), "release v7.8.9 " + hashlib.sha256(app.read_bytes()).hexdigest())
