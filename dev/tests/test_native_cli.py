"""Native project, pairing and terminal behavior that can be checked offline."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext, redirect_stdout
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from test_tool import TOOL, load_tool

DEV = Path(TOOL).parent
sys.path.insert(0, str(DEV))
import terminal_ui


class NativeCLI(unittest.TestCase):
    def test_footer_reserves_rows_and_keeps_complete_fields_in_split_pane(self):
        terminal = terminal_ui.Terminal()
        terminal.tty, terminal.color, terminal.rows = True, False, 0
        with patch.dict(os.environ, TERM="xterm"), redirect_stdout(io.StringIO()) as out, \
                patch.object(shutil, "get_terminal_size", return_value=os.terminal_size((34, 24))):
            terminal.hud("running  60.0 fps  p99 17.3 ms  312 MB", "q quit  r rebuild  p screenshot  h Home  c check")
            self.assertTrue(out.getvalue().startswith("\n\n\n\033[1;22r"))
            self.assertIn("running  60.0 fps  p99 17.3 ms\033", out.getvalue())
            self.assertIn("q quit  r rebuild  p screenshot\0338", out.getvalue())

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cli = load_tool()



    def test_installed_zipapp_initializes_outside_checkout(self):
        app = self.root / "couchmix.pyz"
        subprocess.run([sys.executable, DEV / "build-zipapp.py", "-o", app], check=True)
        version = subprocess.check_output([sys.executable, "-I", app, "--version"], cwd=self.root, text=True)
        self.assertEqual(version.strip(), "couchmix development")
        project = self.root / "sample game"
        project.mkdir()
        (project / "bin").mkdir()
        (project / "bin/game").write_text("#!/bin/sh\nexit 0\n")
        (project / "bin/game").chmod(0o755)
        command = [sys.executable, "-I", app, "init", "--agents"]
        subprocess.run(command, cwd=project, check=True, capture_output=True)
        self.assertEqual(json.loads((project / "couchmix-dev.json").read_text()),
                         {"$schema": "https://developer.couchmix.gg/schemas/couchmix-dev.schema.json"})
        report = subprocess.check_output([sys.executable, "-I", app, "check", "--json"], cwd=project)
        self.assertEqual(json.loads(report)["path"], "bin/game")
        self.assertIn("couchmix dev", (project / "AGENTS.md").read_text())

        (project / "CLAUDE.md").write_text("Project-specific guidance\n")
        subprocess.run([sys.executable, "-I", app, "init", "--agents"], cwd=project,
                       check=True, capture_output=True)
        self.assertEqual((project / "CLAUDE.md").read_text(), "Project-specific guidance\n")

    def test_upgrade_verifies_and_atomically_replaces_the_installed_archive(self):
        from kit import upgrade
        repo = "example/kit"
        installed = self.root / "couchmix.pyz"

        def archive(version):
            output = io.BytesIO()
            with zipfile.ZipFile(output, "w") as app:
                app.writestr("kit/version.txt", version)
                app.writestr("kit/repository.txt", repo)
            return output.getvalue()

        original = archive("1.0.0")
        updated = archive("1.1.0")
        installed.write_bytes(original)
        release = {"tag_name": "v1.1.0", "assets": [
            {"name": "couchmix.pyz", "digest": "sha256:" + hashlib.sha256(updated).hexdigest()}]}
        api = f"https://api.github.com/repos/{repo}/releases/latest"
        url = f"https://github.com/{repo}/releases/download/v1.1.0/couchmix.pyz"
        responses = {api: json.dumps(release).encode(), url: b"interrupted download"}
        with patch.object(upgrade, "_release_stream", side_effect=lambda address: io.BytesIO(responses[address])) as fetch:
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                upgrade.upgrade(installed)
            self.assertEqual(installed.read_bytes(), original)
            responses[url] = updated
            self.assertIn("1.0.0 to 1.1.0", upgrade.upgrade(installed))
            self.assertEqual(installed.read_bytes(), updated)
            fetch.reset_mock()
            self.assertIn("up to date", upgrade.upgrade(installed))
            fetch.assert_called_once_with(api)
            newer_candidate = archive("1.2.0-rc.1")
            installed.write_bytes(newer_candidate)
            self.assertIn("up to date", upgrade.upgrade(installed))
            self.assertEqual(installed.read_bytes(), newer_candidate)
            for broken in (b"[]", b'{"tag_name": null}', b'{"tag_name": "v2.0.0", "assets": null}'):
                responses[api] = broken
                with self.assertRaises(ValueError):
                    upgrade.upgrade(installed)

    @unittest.skipUnless(os.name == "posix", "Unix release installer")
    def test_upgrade_managed_install_uses_verified_platform_installer(self):
        from kit import upgrade
        data = self.root / "data"
        installed = data / "couchmix" / "couchmix.pyz"
        installed.parent.mkdir(parents=True)
        with zipfile.ZipFile(installed, "w") as archive:
            archive.writestr("kit/version.txt", "1.0.0")
            archive.writestr("kit/repository.txt", "example/kit")
        script = b'#!/bin/sh\nprintf installed > "$XDG_DATA_HOME/wrapper"\n'
        release = {"tag_name": "v1.1.0", "assets": [
            {"name": "install.sh", "digest": "sha256:" + hashlib.sha256(script).hexdigest()}]}
        with patch.dict(os.environ, XDG_DATA_HOME=str(data), COUCHMIX_ARTIFACT_DIR="/stale/dir"), patch.object(
                upgrade, "_release_stream", side_effect=[io.BytesIO(json.dumps(release).encode()), io.BytesIO(script)]):
            self.assertIn("1.0.0 to 1.1.0", upgrade.upgrade(installed))
        self.assertEqual((data / "wrapper").read_text(), "installed")

    def test_upgrade_surfaces_stream_error_instead_of_json_decode_error(self):
        from contextlib import contextmanager
        from kit import upgrade
        installed = self.root / "couchmix.pyz"
        with zipfile.ZipFile(installed, "w") as archive:
            archive.writestr("kit/version.txt", "1.0.0")
            archive.writestr("kit/repository.txt", "example/kit")

        @contextmanager
        def failing_curl(_url):
            yield io.BytesIO(b"")
            raise OSError("HTTPS download failed (curl) with exit code 22")

        with patch.object(upgrade, "_release_stream", side_effect=failing_curl):
            with self.assertRaisesRegex(OSError, "exit code 22"):
                upgrade.upgrade(installed)

    def test_artifacts_rejects_http_and_http_redirects(self):
        from kit import artifacts
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            with artifacts._release_stream("http://example.com/release"):
                pass
        handler = artifacts._HttpsOnlyRedirectHandler()
        req = artifacts.urllib.request.Request("https://example.com/a")
        with self.assertRaisesRegex(artifacts.urllib.error.URLError, "non-HTTPS"):
            handler.redirect_request(req, None, 302, "Found", {}, "http://example.com/b")


    def test_completion_reads_paired_ids_and_unique_names(self):
        config = self.root / "couchmix-dev"
        config.mkdir()
        store = config / "consoles.json"
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root)):
            def candidates():
                with redirect_stdout(io.StringIO()) as output:
                    self.cli.main(["completion", "--consoles"])
                return dict(line.split("\t", 1) for line in output.getvalue().splitlines())

            self.assertEqual(candidates(), {})
            store.write_text("{")
            self.assertEqual(candidates(), {})
            store.write_text(json.dumps({"default": "aaaaaaaaaaaa", "consoles": {
                "aaaaaaaaaaaa": {"name": "Living Room"}, "bbbbbbbbbbbb": {"name": "Den"},
                "cccccccccccc": {"name": "DEN"}, "dddddddddddd": {"name": "bad\nname"},
                "not-an-id": {"name": "Invalid"},
            }}))
            items = candidates()
            self.assertEqual(set(items), {"aaaaaaaaaaaa", "bbbbbbbbbbbb", "cccccccccccc",
                                          "dddddddddddd", "Living Room"})
            self.assertEqual(items["Living Room"], "aaaaaaaaaaaa (default)")

    def test_zipapp_generates_completions_from_visible_parser_actions(self):
        app = self.root / "couchmix.pyz"
        subprocess.run([sys.executable, DEV / "build-zipapp.py", "-o", app], check=True)
        for shell in ("bash", "zsh", "fish", "powershell"):
            with self.subTest(shell=shell):
                script = subprocess.check_output([sys.executable, "-I", app, "completion", shell],
                                                 cwd=self.root, text=True)
                for word in ("couchmix", "upgrade", "update", "uninstall", "prepare-card", "check", "push"):
                    self.assertIn(word, script)
                for hidden in ("--seconds", "--static"):
                    self.assertNotIn(hidden, script)

    def test_grouped_help_and_first_dev_hint(self):
        with redirect_stdout(io.StringIO()) as output, self.assertRaises(SystemExit):
            self.cli.main(["--help"])
        help_text = output.getvalue()
        for heading in ("Develop", "Playtest & inspect on the TV", "Pair a TV & deploy"):
            self.assertIn(heading, help_text)
        self.assertIn("upgrade", help_text)
        self.assertIn("(alias: update)", help_text)
        self.assertNotIn("Other commands", help_text)
        self.assertIn("uninstall", help_text)
        self.assertIn("  new ", help_text)
        self.assertNotIn("  build ", help_text)
        outside = subprocess.run([sys.executable, TOOL, "dev"], cwd=self.root, capture_output=True, text=True)
        self.assertNotEqual(outside.returncode, 0)
        self.assertIn("couchmix init", outside.stderr)

    def test_update_alias_runs_upgrade(self):
        with patch.object(self.cli, "cmd_upgrade", return_value=0) as run_upgrade:
            self.assertEqual(self.cli.main(["update"]), 0)
        run_upgrade.assert_called_once()
        self.assertEqual(run_upgrade.call_args.args[0].command, "update")

        with redirect_stdout(io.StringIO()) as help_out, self.assertRaises(SystemExit) as exited:
            self.cli.main(["update", "--help"])
        self.assertEqual(exited.exception.code, 0)
        self.assertIn("usage:", help_out.getvalue())

        checkout = subprocess.run([sys.executable, TOOL, "update"], cwd=self.root, capture_output=True, text=True)
        self.assertNotEqual(checkout.returncode, 0)
        self.assertIn("Upgrade a release kit with couchmix upgrade", checkout.stderr)

    def test_pairing_and_discovery_show_the_installed_command(self):
        from test_pair import CLIENT_KEY, FakeConsole, ID
        app = self.root / "couchmix.pyz"
        subprocess.run([sys.executable, DEV / "build-zipapp.py", "-o", app], check=True)
        pub = self.root / "example.pub"
        pub.write_text(CLIENT_KEY)
        console = FakeConsole()
        self.addCleanup(console.close)
        label = "Living room couchmix-dev pair"
        for tool, name in ((app, "couchmix"), (TOOL, "couchmix-dev")):
            with self.subTest(name):
                config = self.root / name
                def cli(*args):
                    return subprocess.run(
                        [sys.executable, "-I", tool, *args], cwd=self.root,
                        capture_output=True, text=True, timeout=10,
                        env={**os.environ, "XDG_CONFIG_HOME": str(config)},
                    )
                failure = cli("use", label)
                self.assertEqual(failure.returncode, 1)
                self.assertEqual(failure.stderr.strip(),
                                 f"{name}: no paired console {label!r}: {name} find, then {name} pair")
                missing = json.loads(cli("pair", "--finish", "--json").stdout)
                self.assertEqual(missing, {"status": "failed", "error": f"no pairing is waiting: run {name} pair first"})
                reply = cli("pair", "--json", "--key", str(pub), "--console", "127.0.0.1",
                            "--port", str(console.port))
                self.assertEqual(reply.returncode, 0, reply.stderr)
                self.assertIn(f"run {name} pair --code <code>", json.loads(reply.stdout)["instruction"])
                self.assertTrue((config / "couchmix-dev/pairing.json").is_file())
                matched = cli("pair", "--code", console.code, "--no-wait", "--json")
                self.assertIn(f"{name} pair --finish", json.loads(matched.stdout)["instruction"])
                paired = cli("pair", "--finish")
                self.assertEqual(paired.returncode, 0, paired.stderr)
                self.assertIn(f"{name} push --launch", paired.stdout)
                hint = runpy.run_path(str(tool))["find_hint"]
                found = {"name": label, "id": ID, "next": "pair", "default": False}
                self.assertEqual(hint([found], {}, [], {}), f"{label}: pair with it: {name} pair --console {ID}")

    def test_a_console_named_by_host_needs_no_pairing(self):
        cli = self.cli
        with patch.object(cli, "load_consoles", return_value={"default": None, "consoles": {}}), \
                patch.object(cli, "discover", side_effect=AssertionError("looked for a TV")):
            from argparse import Namespace
            self.assertIsInstance(cli.make_target(Namespace(console="devbox"), {}), cli.Console)

    @unittest.skipUnless(shutil.which("ssh-keygen"), "requires OpenSSH")
    def test_first_pair_creates_its_own_key_and_recovers_missing_public_file(self):
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root)):
            line, pub, private = self.cli.pair_key(None)
            self.assertTrue(line.startswith("ssh-ed25519 "))
            self.assertEqual(Path(private), self.root / "couchmix-dev/id_ed25519")
            original = Path(private).read_bytes()
            Path(pub).unlink()
            self.assertEqual(line, self.cli.pair_key(None)[0])
            self.assertEqual(original, Path(private).read_bytes())

    def test_windows_acl_replaces_all_explicit_and_inherited_rules(self):
        path = self.root / "key with a quote ' and spaces"
        with patch.object(subprocess, "run") as run:
            self.cli.secure_windows_key(str(path))
        command, = run.call_args.args
        self.assertEqual(command[:-1], ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"])
        self.assertIn('.SetSecurityDescriptorSddlForm("D:P(A;;FR;;;$sid)"', command[-1])
        self.assertIn("AccessControlSections]::Access", command[-1])
        self.assertNotIn(str(path), command[-1])
        self.assertEqual(run.call_args.kwargs["env"]["COUCHMIX_MANAGED_KEY"], str(path))
        self.assertTrue(run.call_args.kwargs["check"])

    @unittest.skipUnless(shutil.which("ssh-keygen"), "requires OpenSSH")
    def test_repair_secures_existing_managed_key_and_skips_custom_key(self):
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root)):
            line, pub, private = self.cli.pair_key(None)
            custom = self.root / "custom.pub"
            custom.write_text(line)
            original = Path(private).read_bytes()
            with patch.object(sys, "platform", "win32"), \
                    patch.object(self.cli, "windows_key_lock", return_value=nullcontext()), \
                    patch.object(self.cli, "secure_windows_key") as secure:
                for case in ("existing", "no public key", "stale public key"):
                    if case == "no public key":
                        Path(pub).unlink()
                    elif case == "stale public key":
                        Path(pub).write_text("stale public key")
                    self.assertEqual(self.cli.pair_key(None)[0], line)
                    secure.assert_called_once_with(private)
                    secure.reset_mock()
                self.assertEqual(self.cli.pair_key(str(custom))[0], line)
                secure.assert_not_called()
            self.assertEqual(Path(private).read_bytes(), original)

    @unittest.skipUnless(shutil.which("ssh-keygen"), "requires OpenSSH")
    def test_concurrent_first_pairs_use_same_key(self):
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root)):
            with ThreadPoolExecutor(max_workers=6) as pool:
                keys = list(pool.map(self.cli.pair_key, [None] * 6))
            self.assertEqual(len(set(keys)), 1)
            line, _, private = keys[0]
            derived = subprocess.check_output(["ssh-keygen", "-y", "-f", private], text=True)
            self.assertEqual(line.split()[:2], derived.split()[:2])

    def test_windows_nics_keep_direct_ethernet(self):
        result = subprocess.CompletedProcess(["powershell"], 0, "127.0.0.1\n169.254.19.2\n192.168.1.9\n")
        with patch.object(sys, "platform", "win32"), patch.object(subprocess, "run", return_value=result) as run:
            self.assertEqual(self.cli.local_ipv4s(), ["169.254.19.2", "192.168.1.9"])
        self.assertIn("Get-NetIPAddress", run.call_args.args[0][-1])

    def test_macos_direct_pair_shows_privacy_pane_when_network_access_fails(self):
        args = argparse.Namespace(key=None, name=None, console="192.168.1.18", port=7979)
        target = {"id": None, "name": args.console, "addrs": [args.console], "port": args.port}
        with patch.object(sys, "platform", "darwin"), patch.object(self.cli, "load_consoles"), \
                patch.object(self.cli, "pair_key", return_value=("key", "pub", "private")), \
                patch.object(self.cli, "pick_console", return_value=target), \
                patch.object(self.cli, "pair_exchange", side_effect=OSError(errno.EHOSTUNREACH, "No route")):
            with self.assertRaisesRegex(self.cli.Fail, "Privacy_LocalNetwork"):
                self.cli.pair_begin(args)



    @unittest.skipIf(os.name == "nt", "POSIX terminal byte sequences")
    def test_terminal_ignores_split_function_and_cursor_keys(self):
        term = terminal_ui.Terminal()
        term.tty, term.escape = True, ""
        read, write = os.pipe()
        self.addCleanup(os.close, write)
        with os.fdopen(read, "rb") as stream, patch.object(sys, "stdin", stream):
            for byte in b"\x1bOS\x1b[C\x1bOR\x1bOP\x1b[1;5C\x1b[[C":
                os.write(write, bytes([byte]))
                self.assertEqual(term.key(), "")
            with patch.object(terminal_ui.time, "monotonic", return_value=10.0):
                os.write(write, b"\x1b")
                self.assertEqual(term.key(), "")
            with patch.object(terminal_ui.time, "monotonic", return_value=11.0):
                os.write(write, b"r")
                self.assertEqual(term.key(), "r")

    @unittest.skipIf(os.name == "nt", "uses a POSIX pseudo-terminal")
    def test_terminal_styles_respect_color_preferences_and_redirection(self):
        import pty
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        with os.fdopen(slave, "w") as tty, open(os.devnull, "w") as pipe, patch.object(sys, "stdin", tty):
            for output, term, no_color, styled in (
                    (tty, "xterm", "", True), (tty, "xterm", "1", False),
                    (tty, "dumb", "", False), (pipe, "xterm", "", False)):
                with self.subTest(term=term, no_color=no_color, tty=output.isatty()), \
                        patch.object(sys, "stdout", output), patch.dict(os.environ, TERM=term, NO_COLOR=no_color), \
                        terminal_ui.Terminal() as terminal:
                    for kind, code in (("error", 31), ("timing", 32), ("log", 2)):
                        expected = f"\033[{code}mmessage\033[0m" if styled else "message"
                        self.assertEqual(terminal.style("message", kind), expected)

    def test_idle_watcher_reuses_git_result_and_invalidates_on_ignore_edit(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        rules = self.root / ".gitignore"
        rules.write_text("cache\n")
        filt = terminal_ui.WatchFilter(self.root)
        snapshot = {"cache": 1, "src": 1}
        with patch.object(terminal_ui, "visible_files", wraps=terminal_ui.visible_files) as filter_files:
            self.assertEqual(filt.apply(snapshot), {"src": 1})
            self.assertEqual(filt.apply(dict(snapshot, src=2)), {"src": 2})
            filter_files.assert_called_once()
            rules.write_text("src\n")
            self.assertEqual(filt.apply(snapshot), {"cache": 1})

    def test_static_check_builds_project_and_reports_failure(self):
        (self.root / "couchmix.json").write_text('{"games":{"mygame":{"exec":["game"]}}}')
        (self.root / "couchmix-dev.json").write_text(json.dumps({
            "build": "python3 build.py"}))
        (self.root / "build.py").write_text('raise SystemExit("intentional build failure")')
        cmd = subprocess.run([sys.executable, TOOL, "-C", self.root, "check", "--static", "--json"],
                             capture_output=True)
        self.assertNotEqual(cmd.returncode, 0)
        self.assertIn("intentional build failure", json.loads(cmd.stdout)["error"])

    def test_windows_terminal_hotkey(self):
        term = terminal_ui.Terminal()
        term.tty = True
        keyboard = Mock()
        keyboard.getwch.return_value = "R"
        with patch.object(os, "name", "nt"), patch.dict(sys.modules, msvcrt=keyboard):
            self.assertEqual(term.key(), "r")
            keyboard.getwch.return_value = "\x03"
            with self.assertRaises(KeyboardInterrupt):
                term.key()

    def test_clean_mac_uses_ignore_rules_without_running_apple_git(self):
        import project_files
        (self.root / ".gitignore").write_text("*.o\n")
        project_files.mac_developer_tools_available.cache_clear()
        self.addCleanup(project_files.mac_developer_tools_available.cache_clear)
        with patch.object(sys, "platform", "darwin"), patch.object(os, "get_exec_path", return_value=["/usr/bin"]), \
                patch.object(shutil, "which", return_value="/usr/bin/git"), \
                patch.object(subprocess, "run", return_value=Mock(returncode=1)) as run:
            filt = terminal_ui.WatchFilter(self.root)
            self.assertEqual(filt.apply({"main.c": 1, "main.o": 1}), {"main.c": 1})
            self.assertEqual([c.args[0] for c in run.call_args_list], [["/usr/bin/xcode-select", "-p"]])

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    def test_scaffold_under_a_dotfiles_repository_uses_project_ignores(self):
        subprocess.run(["git", "init", "-q", self.root], check=True)
        (self.root / ".gitignore").write_text("*\n")
        project = self.root / "game"
        project.mkdir()
        (project / ".gitignore").write_text("*.tmp\n")
        with patch.object(Path, "home", return_value=self.root):
            self.assertEqual(terminal_ui.WatchFilter(project).apply({"assets/tile.png": 1, "tile.tmp": 2}),
                             {"assets/tile.png": 1})

    def test_watch_ignores_build_and_nested_patterns(self):
        (self.root / "src").mkdir()
        (self.root / ".gitignore").write_text("/build/\n*.o\n")
        (self.root / "src/.gitignore").write_text("generated.c\n")
        paths = dict.fromkeys(["build/bin/game", "src/a.o", "src/generated.c", "src/main.c"])
        self.assertEqual(list(terminal_ui.visible_files(self.root, paths)), ["src/main.c"])

    def test_watch_patterns_without_git_respect_directory_boundaries(self):
        (self.root / ".gitignore").write_text(
            "/generated/*.c\ncache/\n!cache/keep\nsrc/**/draft.*\n"
            "assets/*\n!assets/cover.png\n" + r"\#scratch" + "\n")
        paths = dict.fromkeys(["generated/main.c", "generated/menu/main.c", "cache/keep",
                               "src/draft.c", "src/menu/draft.h", "src/main.c",
                               "assets/demo.png", "assets/cover.png", "#scratch"])
        with patch.object(terminal_ui.shutil, "which", return_value=None):
            visible = terminal_ui.visible_files(self.root, paths)
        self.assertEqual(set(visible), {"generated/menu/main.c", "src/main.c", "assets/cover.png"})

    def test_watch_quoted_globs_and_trailing_spaces_without_git(self):
        (self.root / ".gitignore").write_text(
            "cache\\ build/\nliteral\\?.txt\nliteral\\*.txt\ndigit[12].dat\n"
            "tile\\[v1].png\ntrimmed.txt   \nkept-space.txt\\  \n")
        paths = dict.fromkeys(["cache build/a", "literal?.txt", "literal*.txt",
                               "literalA.txt", "tile[v1].png", "tile1.png", "trimmed.txt", "digit2.dat",
                               "kept-space.txt ", "kept-space.txt"])
        with patch.object(terminal_ui.shutil, "which", return_value=None):
            watched = terminal_ui.visible_files(self.root, paths)
        self.assertEqual(set(watched), {"literalA.txt", "tile1.png", "kept-space.txt"})

    @unittest.skipUnless(shutil.which("git"), "needs Git to identify tracked files")
    def test_watch_treats_git_pathspec_syntax_as_a_filename(self):
        subprocess.run(["git", "init", "-q", self.root], check=True)
        (self.root / ".gitignore").write_text("*.o\n")
        (self.root / "keep.o").touch()
        subprocess.run(["git", "-C", self.root, "add", "-f", "keep.o"], check=True)
        paths = dict.fromkeys([":(glob)draft", "keep.o", "ignore.o"])
        self.assertEqual(set(terminal_ui.visible_files(self.root, paths)), {":(glob)draft", "keep.o"})

    def test_uninstall_rejects_checkout_portable_copy_and_non_tty_without_yes(self):
        checkout = subprocess.run([sys.executable, TOOL, "uninstall", "--yes"], cwd=self.root,
                                  capture_output=True, text=True)
        self.assertNotEqual(checkout.returncode, 0)
        self.assertIn("Remove this checkout manually", checkout.stderr)

        portable = self.root / "portable/couchmix.pyz"
        portable.parent.mkdir()
        subprocess.run([sys.executable, DEV / "build-zipapp.py", "-o", portable], check=True)
        env = dict(os.environ, HOME=str(self.root / "home"), XDG_DATA_HOME="", XDG_CONFIG_HOME="",
                   XDG_STATE_HOME="")
        (self.root / "home").mkdir()
        res = subprocess.run([sys.executable, "-I", portable, "uninstall", "--yes"], cwd=self.root,
                             env=env, capture_output=True, text=True)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("portable copy", res.stderr)
        self.assertTrue(portable.is_file())

        managed = self.root / "home/.local/share/couchmix/couchmix.pyz"
        managed.parent.mkdir(parents=True)
        shutil.copy2(portable, managed)
        non_tty = subprocess.run([sys.executable, "-I", managed, "uninstall"], cwd=self.root,
                                 env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertNotEqual(non_tty.returncode, 0)
        self.assertIn("Pass --yes to confirm", non_tty.stderr)
        self.assertTrue(managed.is_file())

        # Non-TTY refusal must fail before invoking plan_uninstall.
        from kit import uninstall as kit_uninstall
        fake_non_tty = Mock(isatty=Mock(return_value=False))
        with patch.object(self.cli, "ARCHIVE", str(managed)), patch.object(sys, "stdin", fake_non_tty), \
                patch.object(kit_uninstall, "plan_uninstall", side_effect=AssertionError("should not inspect")):
            with self.assertRaisesRegex(self.cli.Fail, "Pass --yes to confirm"):
                self.cli.cmd_uninstall(argparse.Namespace(yes=False))

    @unittest.skipUnless(os.name == "posix", "POSIX uninstall paths and symlinks")
    def test_uninstall_interactive_cancel_and_full_posix_cleanup(self):
        from kit import uninstall as kit_uninstall
        home = self.root / "home"
        install_dir = home / ".local/share/couchmix"
        app = install_dir / "couchmix.pyz"
        install_dir.mkdir(parents=True)
        with zipfile.ZipFile(app, "w") as archive:
            archive.writestr("kit/version.txt", "1.0.0")
        wrapper = home / ".local/bin/couchmix"
        wrapper.parent.mkdir(parents=True)
        wrapper.write_text(f"#!/bin/sh\nCOUCHMIX_APP='{app}'\nexec python3 -I \"$COUCHMIX_APP\" \"$@\"\n")
        wrapper.chmod(0o755)

        readonly_dir = install_dir / "runtime/readonly"
        readonly_dir.mkdir(parents=True)
        readonly_file = readonly_dir / "runtime.bin"
        readonly_file.write_text("/* locked */")
        readonly_file.chmod(0o444)
        readonly_dir.chmod(0o555)
        self.addCleanup(lambda: readonly_dir.exists() and readonly_dir.chmod(0o755))

        # Mode-000 unreadable nested directory must also be removed cleanly (no os.open TypeError on 3.12+).
        unreadable_dir = install_dir / "runtime/unreadable"
        unreadable_nested = unreadable_dir / "nested"
        unreadable_nested.mkdir(parents=True)
        (unreadable_nested / "locked.o").write_text("obj")
        unreadable_nested.chmod(0o000)
        unreadable_dir.chmod(0o000)
        def restore_unreadable():
            if unreadable_dir.exists():
                unreadable_dir.chmod(0o755)
            if unreadable_nested.exists():
                unreadable_nested.chmod(0o755)
        self.addCleanup(restore_unreadable)

        config_dir = home / ".config/couchmix-dev"
        config_dir.mkdir(parents=True)
        (config_dir / "consoles.json").write_text("{}\n")
        state_dir = home / ".local/state/couchmix/build-locks"
        state_dir.mkdir(parents=True)
        (state_dir / "lock").touch()

        fish_file = home / ".config/fish/conf.d/couchmix-path.fish"
        fish_file.parent.mkdir(parents=True)
        fish_file.write_text('contains -- "$HOME/.local/bin" $PATH; or set -gx PATH "$HOME/.local/bin" $PATH\n')

        # Non-UTF-8 bytes in .bashrc and a symlinked .zshrc must both survive intact.
        bashrc = home / ".bashrc"
        bashrc_before = b"# keep \xff comment\nexport FOO=1\n"
        bashrc.write_bytes(bashrc_before + b"\n" + kit_uninstall.PROFILE_PATH_LINE.encode("ascii") + b"\n")
        bashrc.chmod(0o640)

        dotfiles = self.root / "dotfiles"
        dotfiles.mkdir()
        real_zshrc = dotfiles / "zshrc"
        zshrc_before = b"# dotfiles zshrc\n"
        real_zshrc.write_bytes(zshrc_before + b"\n" + kit_uninstall.PROFILE_PATH_LINE.encode("ascii") + b"\n")
        zshrc_link = home / ".zshrc"
        zshrc_link.symlink_to(real_zshrc)

        env = {
            "HOME": str(home), "XDG_DATA_HOME": "", "XDG_CONFIG_HOME": "",
            "XDG_STATE_HOME": "", "ZDOTDIR": "",
        }
        fake_tty = Mock(isatty=Mock(return_value=True))
        with patch.dict(os.environ, env), patch.object(self.cli, "ARCHIVE", str(app)), \
                patch.object(sys, "platform", "linux"), patch.object(sys, "stdin", fake_tty), \
                patch("builtins.input", return_value="n"), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(self.cli.cmd_uninstall(argparse.Namespace(yes=False)), 0)
            self.assertIn("Uninstall cancelled.", out.getvalue())
            self.assertIn(str(wrapper), out.getvalue())
            self.assertIn(str(config_dir), out.getvalue())
            self.assertTrue(app.is_file())
            self.assertTrue(wrapper.is_file())
            self.assertTrue(config_dir.is_dir())

        with patch.dict(os.environ, env), patch.object(self.cli, "ARCHIVE", str(app)), \
                patch.object(sys, "platform", "linux"), patch.object(sys, "stdin", fake_tty), \
                patch("builtins.input", return_value="yes"), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(self.cli.cmd_uninstall(argparse.Namespace(yes=False)), 0)
            self.assertIn("Uninstalled Couchmix.", out.getvalue())
            self.assertIn("PATH changes to take effect", out.getvalue())

        self.assertFalse(wrapper.exists())
        self.assertFalse(install_dir.exists())
        self.assertFalse(config_dir.exists())
        self.assertFalse((home / ".local/state/couchmix").exists())
        self.assertFalse(fish_file.exists())
        self.assertEqual(bashrc.read_bytes(), bashrc_before)
        self.assertEqual(bashrc.stat().st_mode & 0o777, 0o640)
        self.assertTrue(zshrc_link.is_symlink())
        self.assertEqual(real_zshrc.read_bytes(), zshrc_before)

    @unittest.skipUnless(os.name == "posix", "POSIX safety checks")
    def test_uninstall_preserves_foreign_wrapper(self):
        from kit import uninstall as kit_uninstall
        home = self.root / "home"
        app = home / ".local/share/couchmix/couchmix.pyz"
        app.parent.mkdir(parents=True)
        with zipfile.ZipFile(app, "w") as archive:
            archive.writestr("kit/version.txt", "1.0.0")
        foreign = home / ".local/bin/couchmix"
        foreign.parent.mkdir(parents=True)
        foreign.write_text("#!/bin/sh\necho not couchmix\n")
        with patch.dict(os.environ, HOME=str(home), XDG_DATA_HOME="", XDG_CONFIG_HOME="",
                        XDG_STATE_HOME=""):
            plan = kit_uninstall.plan_uninstall(app)
            self.assertIsNone(plan.wrapper)
            kit_uninstall.execute_uninstall(plan)
        self.assertTrue(foreign.is_file())
        self.assertTrue(home.is_dir())
        self.assertFalse(app.parent.exists())

    def test_uninstall_windows_path_and_deferred_self_delete(self):
        from kit import uninstall as kit_uninstall
        localappdata = self.root / "AppData/Local"
        install_dir = localappdata / "couchmix"
        app = install_dir / "couchmix.pyz"
        install_dir.mkdir(parents=True)
        with zipfile.ZipFile(app, "w") as archive:
            archive.writestr("kit/version.txt", "1.0.0")
        (install_dir / "build-locks").mkdir()
        (install_dir / "build-locks/lock").touch()
        config_dir = self.root / "home/.config/couchmix-dev"
        config_dir.mkdir(parents=True)
        (config_dir / "consoles.json").write_text("{}\n")
        powershell = self.root / "Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
        powershell.parent.mkdir(parents=True)
        powershell.touch()

        reg_state = {"Path": (f"{install_dir};%USERPROFILE%\\bin", 2)}

        class FakeKey:
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False

        fake_winreg = Mock()
        fake_winreg.HKEY_CURRENT_USER = "HKCU"
        fake_winreg.KEY_READ = 1
        fake_winreg.KEY_SET_VALUE = 2
        fake_winreg.OpenKey.return_value = FakeKey()
        fake_winreg.QueryValueEx.side_effect = lambda _k, name: reg_state[name]
        fake_winreg.SetValueEx.side_effect = lambda _k, name, _r, kind, val: reg_state.__setitem__(name, (val, kind))

        fake_user32 = Mock()
        fake_windll = Mock(user32=fake_user32)
        env = {
            "HOME": str(self.root / "home"),
            "LOCALAPPDATA": str(localappdata),
            "XDG_CONFIG_HOME": "",
            "XDG_STATE_HOME": "",
            "SystemRoot": str(self.root / "Windows"),
        }
        with patch.dict(os.environ, env), patch.object(sys, "platform", "win32"), \
                patch.dict(sys.modules, winreg=fake_winreg), \
                patch.object(kit_uninstall.ctypes, "windll", fake_windll, create=True), \
                patch.object(subprocess, "Popen") as popen:
            plan = kit_uninstall.plan_uninstall(app)
            self.assertTrue(plan.windows_path)
            self.assertIn(str(install_dir), kit_uninstall.format_plan(plan))
            result = kit_uninstall.execute_uninstall(plan)

        self.assertTrue(result.removed_path)
        self.assertEqual(reg_state["Path"], ("%USERPROFILE%\\bin", 2))
        fake_user32.SendMessageTimeoutW.assert_called_once()
        self.assertFalse((install_dir / "build-locks").exists())
        self.assertFalse(config_dir.exists())
        # install_dir itself is handed to the detached PowerShell helper, never interpolated into the script.
        popen.assert_called_once()
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[0], str(powershell))
        self.assertIn("-WindowStyle", cmd)
        self.assertNotIn(str(install_dir), cmd[-1])
        self.assertEqual(popen.call_args.kwargs["env"]["COUCHMIX_UNINSTALL_DIR"], str(install_dir))
        self.assertEqual(popen.call_args.kwargs["cwd"], str(localappdata))

    @unittest.skipUnless(os.name == "posix", "POSIX profile permissions and symlinks")
    def test_uninstall_warns_on_unwritable_profile_and_handles_symlinked_wrapper_and_failed_delete(self):
        from kit import uninstall as kit_uninstall
        home = self.root / "home"
        install_dir = home / ".local/share/couchmix"
        app = install_dir / "couchmix.pyz"
        install_dir.mkdir(parents=True)
        with zipfile.ZipFile(app, "w") as archive:
            archive.writestr("kit/version.txt", "1.0.0")

        # Symlinked wrapper (e.g. managed by a dotfile manager) must be recognized.
        dotfiles = self.root / "dotfiles"
        dotfiles.mkdir()
        real_wrapper = dotfiles / "couchmix"
        real_wrapper.write_text(f"#!/bin/sh\nCOUCHMIX_APP='{app}'\nexec python3 -I \"$COUCHMIX_APP\" \"$@\"\n")
        wrapper_link = home / ".local/bin/couchmix"
        wrapper_link.parent.mkdir(parents=True)
        wrapper_link.symlink_to(real_wrapper)

        bashrc = home / ".bashrc"
        bashrc.write_bytes(b"# bash\n\n" + kit_uninstall.PROFILE_PATH_LINE.encode("ascii") + b"\n")
        zshrc = home / ".zshrc"
        zshrc.write_bytes(b"# zsh\n\n" + kit_uninstall.PROFILE_PATH_LINE.encode("ascii") + b"\n")

        env = {"HOME": str(home), "XDG_DATA_HOME": "", "XDG_CONFIG_HOME": "",
               "XDG_STATE_HOME": "", "ZDOTDIR": ""}
        with patch.dict(os.environ, env), patch.object(sys, "platform", "linux"):
            plan = kit_uninstall.plan_uninstall(app)
            self.assertEqual(plan.wrapper, wrapper_link)

            # If removing install_dir fails, wrapper must stay intact and both paths must be named.
            real_rmtree = kit_uninstall._rmtree
            def fail_install_dir(path):
                if kit_uninstall._same_path(path, install_dir):
                    raise PermissionError("busy")
                return real_rmtree(path)
            with patch.object(kit_uninstall, "_rmtree", side_effect=fail_install_dir):
                with self.assertRaises(RuntimeError) as err:
                    kit_uninstall.execute_uninstall(plan)
            self.assertIn(str(install_dir), str(err.exception))
            self.assertIn(str(wrapper_link), str(err.exception))
            self.assertTrue(wrapper_link.is_symlink())

            # Unwritable .bashrc warns and continues; .zshrc is updated, install_dir and symlinked wrapper go away.
            bashrc.write_bytes(b"# bash\n\n" + kit_uninstall.PROFILE_PATH_LINE.encode("ascii") + b"\n")
            zshrc.write_bytes(b"# zsh\n\n" + kit_uninstall.PROFILE_PATH_LINE.encode("ascii") + b"\n")
            plan = kit_uninstall.plan_uninstall(app)
            orig_remove_line = kit_uninstall._remove_profile_line
            def fail_bashrc(path):
                if kit_uninstall._same_path(path, bashrc):
                    raise PermissionError("read-only bind mount")
                return orig_remove_line(path)
            with patch.object(kit_uninstall, "_remove_profile_line", side_effect=fail_bashrc):
                result = kit_uninstall.execute_uninstall(plan)

        self.assertTrue(result.removed_path)
        self.assertTrue(any(str(bashrc) in w and "read-only bind mount" in w for w in result.warnings), result.warnings)
        self.assertEqual(zshrc.read_bytes(), b"# zsh\n")
        self.assertFalse(install_dir.exists())
        self.assertFalse(wrapper_link.exists() or wrapper_link.is_symlink())
        self.assertTrue(real_wrapper.is_file())
