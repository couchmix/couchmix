"""Drive the real CLI, SSH guest and Unix socket against a temporary console."""
from contextlib import closing, redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from idle_timer import IdleTimer
from test_tool import TOOL, cmdev


class Peer(socketserver.StreamRequestHandler):
    def handle(self):
        console = self.server
        for line in self.rfile:
            msg = json.loads(line)
            cmd = msg["cmd"]
            console.commands.append(cmd)
            reply = {"reply_to": cmd, "ok": True}
            if cmd == "web_runtime":
                if console.runtime is None:
                    reply.update(ok=False, error="unknown command")
                else:
                    reply.update(console.runtime)
            elif cmd == "install_web_runtime":
                path = console.database.parent / msg["stage"] / "bundle"
                console.uploads.append((path, path.read_bytes(), path.stat().st_mode & 0o777))
                if console.reject_runtime:
                    reply.update(ok=False, error="runtime refused")
                else:
                    console.runtime["installed"] = True
                    reply.update(installed=True)
            elif cmd == "dev_register":
                if console.lose_registration == "before commit":
                    return
                if console.reject:
                    reply.update(ok=False, error="invalid game")
                else:
                    with closing(sqlite3.connect(console.database)) as db, db:
                        db.execute("INSERT OR REPLACE INTO games VALUES (?,?)",
                                   ("dev:" + msg["slug"], msg["generation"]))
                    console.record = msg
                    if console.lose_registration == "after commit":
                        return
            elif cmd == "status":
                reply.update(game=console.game, state="running" if console.game else "idle")
                if not getattr(console, "legacy", False):
                    reply["multi_profile_sessions"] = True
            elif cmd == "clear_shared_save":
                console.cleared_shared = msg["id"]
            elif cmd == "launch":
                console.game = msg["id"]
                console.players = msg.get("dev_players")
                self.wfile.write((json.dumps({"event": "state", "state": "running", "game": console.game}) + "\n").encode())
            elif cmd == "quit":
                console.game = None
                self.wfile.write(b'{"event":"state","state":"idle"}\n')
            self.wfile.write((json.dumps(reply) + "\n").encode())


@unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux atomic directory exchange")
class DirectoryDeployment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.game = self.root / "star-haul"
        self.game.mkdir()
        (self.game / "game").write_text("#!/bin/sh\nexit 0\n")
        (self.game / "game").chmod(0o755)
        (self.game / "couchmix.json").write_text('{"games":{"star-haul":{"exec":["game"]}}}')
        socket = self.root / "supervisor.sock"
        from socketserver import ThreadingUnixStreamServer
        server = self.server = ThreadingUnixStreamServer(str(socket), Peer)
        server.daemon_threads = True
        server.lose_registration = None
        server.database = self.root / "couchmix/meta/library.sqlite3"
        server.database.parent.mkdir(parents=True)
        with closing(sqlite3.connect(server.database)) as db, db:
            db.execute("CREATE TABLE games(id TEXT PRIMARY KEY, asset_id TEXT)")

        server.record, server.reject, server.game = {}, False, None
        server.runtime, server.reject_runtime = None, False
        server.commands, server.uploads = [], []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        class LocalSSH:
            def python(_, script, *args):
                return ["env", "HOME=" + tmp.name, "COUCHMIX_SOCKET=" + str(socket), sys.executable, "-c", script, *args]
        self.agent = cmdev.Agent(LocalSSH())
        self.addCleanup(self.agent.close)
        self.target = self.root / "couchmix/dev/star-haul"
        self.project = cmdev.Project(self.game)

    def sync(self, pinned=False):
        return cmdev.sync_game(self.agent, self.project, pinned)

    def web_project(self):
        from kit import web_runtime

        (self.game / "game").unlink()
        (self.game / "index.html").write_text("<title>Star Haul</title>")
        (self.game / "couchmix.json").write_text(json.dumps({"games": {
            "star-haul": {"entry": "index.html"}, "other": {"exec": ["bin/game"]},
        }}))
        self.project.arch = self.agent.hello["arch"]
        payload = b"\x00runtime\nbytes\xff"
        self.server.runtime = {
            "release": "web-runtime-v72", "installed": False,
            "asset": f"couchmix-web-runtime-{self.project.arch}.tar.zst",
            "sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload),
        }
        self.enterContext(mock.patch.object(web_runtime, "cache_root", return_value=self.root / "laptop-cache"))
        fetch = self.enterContext(mock.patch.object(web_runtime, "_release_stream", return_value=io.BytesIO(payload)))
        return payload, fetch

    def test_web_sync_uses_the_console_pin_and_reuses_the_laptop_cache_offline(self):
        payload, fetch = self.web_project()
        self.assertEqual(self.sync(), 2)
        fetch.assert_called_once_with("https://github.com/couchmix/couchmix/releases/download/"
                                      "web-runtime-v72/" + self.server.runtime["asset"])
        self.assertEqual(self.server.commands, ["status", "web_runtime", "install_web_runtime", "dev_register"])
        path, data, mode = self.server.uploads[0]
        self.assertRegex(path.parent.name, r"^web-push-[a-z0-9_]{8}$")
        self.assertEqual((data, mode), (payload, 0o600))
        self.assertFalse(path.parent.exists())
        self.assertEqual({p.name for p in self.target.iterdir()}, {"index.html", "couchmix.json"})
        self.assertEqual(json.loads((self.target / "couchmix.json").read_text()),
                         {"games": {"star-haul": {"entry": "index.html"}}})

        # A second offline console can request the same bundle, even on push.
        self.server.runtime["installed"] = False
        fetch.side_effect = AssertionError("laptop is offline")
        self.assertEqual(self.sync(True), 0)
        self.assertTrue(self.server.record["pinned"])
        self.assertEqual([data for _, data, _ in self.server.uploads], [payload, payload])
        self.assertFalse(list(self.server.database.parent.glob("web-push-*")))

    def test_web_sync_skips_the_runtime_when_installed(self):
        self.web_project()
        self.server.runtime["installed"] = True
        with mock.patch("kit.web_runtime.bundle", side_effect=AssertionError("unnecessary download")):
            self.assertEqual(self.sync(), 2)
        self.assertEqual(self.server.commands, ["status", "web_runtime", "dev_register"])
        self.assertFalse(self.server.uploads)

    def test_refused_runtime_preserves_previous_game_and_cleans_staging(self):
        self.sync()
        self.assertNotIn("web_runtime", self.server.commands)
        old = self.target.stat().st_ino
        _, fetch = self.web_project()
        self.server.reject_runtime = True
        with self.assertRaisesRegex(cmdev.Fail, "runtime refused"):
            self.sync()
        self.assertEqual(self.target.stat().st_ino, old)
        self.assertTrue((self.target / "game").exists())
        self.assertFalse(list(self.server.database.parent.glob("web-push-*")))
        self.assertEqual(self.server.commands.count("dev_register"), 1)
        self.server.reject_runtime = False
        self.assertEqual(self.sync(), 2)
        fetch.assert_called_once()

    def test_web_sync_on_old_console_requires_update_before_any_upload(self):
        _, fetch = self.web_project()
        self.server.runtime = None
        with self.assertRaisesRegex(cmdev.Fail, "Couchmix update"):
            self.sync()
        fetch.assert_not_called()
        self.assertFalse(self.target.exists())

    def test_guest_rejects_a_changed_runtime_before_supervisor_install(self):
        with self.assertRaisesRegex(cmdev.Fail, "changed during sync"):
            self.agent.op("put_runtime", data=b"tampered", sha256="0" * 64)
        self.agent.close()
        self.assertFalse(list(self.server.database.parent.glob("web-push-*")))
        self.assertNotIn("install_web_runtime", self.server.commands)

    def test_runtime_upload_and_system_update_exclude_each_other_until_finish(self):
        import fcntl
        meta = self.server.database.parent
        upload = dict(data=b"bundle", sha256=hashlib.sha256(b"bundle").hexdigest())
        with (meta / "update-install.lock").open("a+b") as update:
            self.agent.op("put_runtime", **upload)
            with self.assertRaises(BlockingIOError):
                fcntl.flock(update, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.agent.op("finish")
            fcntl.flock(update, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(cmdev.Fail, "installing a system update"):
                self.agent.op("put_runtime", **upload)
        self.assertFalse(list(meta.glob("web-push-*")))

    def test_runtime_upload_reaps_killed_agent_but_preserves_active_uploads(self):
        meta = self.server.database.parent
        upload = dict(data=b"bundle", sha256=hashlib.sha256(b"bundle").hexdigest())
        unrelated = meta / "web-push-unrelated"
        unrelated.mkdir()
        link = meta / "web-push-abcdefgh"
        link.symlink_to(unrelated)
        active = meta / self.agent.op("put_runtime", **upload)["stage"]
        with closing(cmdev.Agent(self.agent.target)) as other:
            orphan = meta / other.op("put_runtime", **upload)["stage"]
            other.p.kill()
        self.assertTrue((orphan / "bundle").exists())
        with closing(cmdev.Agent(self.agent.target)) as next_agent:
            next_agent.op("put_runtime", **upload)
            self.assertFalse(orphan.exists())
            self.assertEqual((active / "bundle").read_bytes(), upload["data"])
            self.assertTrue(link.is_symlink())
            self.assertTrue(unrelated.is_dir())
        self.agent.op("finish")
        self.assertFalse(active.exists())

    def test_remote_arch_reaches_the_build_before_upload(self):
        class SystemPeer(socketserver.StreamRequestHandler):
            def handle(self):
                msg = json.loads(self.rfile.readline())
                if msg == {"cmd": "info"}:
                    self.wfile.write(b'{"reply_to":"info","ok":true,"device":{"arch":"arm64"}}\n')

        path = self.root / "couchmix-system.sock"
        server = socketserver.ThreadingUnixStreamServer(str(path), SystemPeer)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        (self.game / "build.py").write_text("import os\nfrom pathlib import Path\n"
                                          "Path('built-for').write_text(os.environ['COUCHMIX_ARCH'])\n")
        (self.game / "couchmix-dev.json").write_text('{"build":"python3 build.py"}')
        project = cmdev.Project(self.game)
        with mock.patch.dict(os.environ, {"COUCHMIX_ARCH": "amd64"}):
            cmdev.cmd_push(SimpleNamespace(launch=False), self.agent.target, project)
        self.assertEqual((self.target / "built-for").read_text(), "arm64")

    def test_an_unattended_playtest_holds_off_the_idle_timer(self):
        timer = IdleTimer(self.root)
        self.addCleanup(timer.close)
        self.sync()
        cmdev.play(self.agent, self.project)
        timer.wait("hold playtest")
        self.agent.sup("quit")
        timer.wait("hold playtest", "release playtest")
        cmdev.play(self.agent, self.project)
        timer.wait("hold playtest", "release playtest", "hold playtest")
        self.agent.close()  # couchmix run without --wait, or sshd gave up on the laptop
        timer.wait("hold playtest", "release playtest", "hold playtest", "release playtest")

    def test_only_a_running_playtest_of_this_session_holds_off_the_idle_timer(self):
        guest = {"__name__": "guest"}
        exec(cmdev.AGENT, guest)
        guest["system_sock_path"] = lambda: str(self.root / "couchmix-system.sock")
        timer = IdleTimer(self.root)
        awake = guest["Awake"]()
        self.addCleanup(awake.playing.clear)

        def seen(state, game="dev:star-haul", event="state"):
            awake.seen({"event": event, "state": state, "game": game})
            return awake.playing.is_set()

        self.assertFalse(seen("running"), "started by somebody at the TV")
        awake.launching("dev:Star-Haul")
        self.assertFalse(seen("launching"))
        self.assertFalse(seen("running", "dev:other"))
        self.assertTrue(seen("running"))
        timer.wait("hold playtest")
        timer.close()  # couchmix-system restarts
        timer = IdleTimer(self.root)
        self.addCleanup(timer.close)
        timer.wait("hold playtest")
        self.assertFalse(seen("paused"), "its player pressed Home")
        timer.wait("hold playtest", "release playtest")
        self.assertTrue(seen("running"))
        self.assertFalse(seen(None, event="terminated"), "all that a restricted session is told")

    def test_one_shot_commands_reconnect_if_build_loses_ssh(self):
        for command in (cmdev.cmd_run, cmdev.cmd_push):
            agent = mock.Mock(hello={"arch": "amd64"})
            project = mock.Mock()
            calls = mock.Mock()
            calls.attach_mock(project.build, "build")
            calls.attach_mock(agent.ensure, "ensure")
            with mock.patch.object(cmdev, "Agent", return_value=agent), \
                    mock.patch.object(cmdev, "sync_game", calls.sync), mock.patch.object(cmdev, "play"), \
                    mock.patch.object(cmdev, "say"):
                command(SimpleNamespace(watch=False, verbose=False, reset_save=False, reset_shared_save=False, players=None, launch=False), "paired", project)
            self.assertEqual([call[0] for call in calls.mock_calls], ["build", "ensure", "sync"])

    def test_dev_checks_explicit_prebuilt_executable_after_connecting(self):
        from test_pack import elf
        import terminal_ui

        (self.game / "game").unlink()
        for name, machine in (("console-arm", 183), ("console-pc", 62)):
            program = self.game / name
            program.write_bytes(elf(machine=machine))
            program.chmod(0o755)
        (self.game / "couchmix.json").write_text('{"games":{"star-haul":{"exec":["console-pc"]}}}')
        agent = mock.Mock(hello={"arch": "amd64"})
        agent.mark.side_effect = cmdev.DevQuit
        with mock.patch.object(cmdev, "Project", return_value=self.project), \
                mock.patch.object(cmdev, "dev_target", return_value=mock.Mock()), \
                mock.patch.object(cmdev, "Agent", return_value=agent), \
                mock.patch.object(terminal_ui, "LiveLog"), mock.patch.object(terminal_ui, "Terminal"):
            cmdev.cmd_dev(SimpleNamespace(game=None))
        agent.mark.assert_called_once()
        self.assertEqual(cmdev.resolve_game(self.project).program, "console-pc")

    def test_sync_filters_the_root_manifest_and_uses_its_slug(self):
        subprocess.run(["git", "init", "-q", self.root], check=True)
        key = "my.game_1"
        document = {"games": {
            key: {"path": "star-haul", "exec": ["game"], "title": "First"},
            "sibling": {"path": "other", "exec": ["game"]},
        }}
        manifest = self.root / "couchmix.json"
        manifest.write_text(json.dumps(document))
        self.project = cmdev.Project(self.game)
        self.assertEqual(self.project.game, f"dev:{key}")
        self.assertEqual(self.sync(), 2)
        self.assertEqual(self.server.record["slug"], key)
        target = self.target.parent / key / "couchmix.json"
        self.assertEqual(json.loads(target.read_text()), {"games": {key: {"exec": ["game"], "title": "First"}}})
        self.assertEqual(json.loads(manifest.read_text()), document)
        document["games"][key]["title"] = "Refreshed"
        manifest.write_text(json.dumps(document))
        self.assertEqual(self.sync(), 1)
        self.assertEqual(self.server.record["title"], "Refreshed")
        manifest.unlink()
        with self.assertRaisesRegex(cmdev.Fail, "couchmix.json"):
            self.sync()
        self.assertTrue(target.exists())

    def test_player_selection_and_shared_reset(self):
        self.sync()
        cmdev.play(self.agent, self.project, players=cmdev.player_spec("1:Chris,3:Guest"), reset_shared=True)
        self.assertEqual(self.server.players, [{"slot": 0, "profile": "Chris"}, {"slot": 2, "profile": None}])
        self.assertEqual(self.server.commands[-3:], ["status", "clear_shared_save", "launch"])
        self.assertEqual(self.server.cleared_shared, "dev:star-haul")
        self.server.legacy = True
        with self.assertRaisesRegex(cmdev.Fail, "Update the console.*--players"):
            cmdev.play(self.agent, self.project, players=cmdev.player_spec("1:Chris"), reset_shared=True)
        with self.assertRaisesRegex(cmdev.Fail, "Update the console.*--reset-shared-save"):
            cmdev.play(self.agent, self.project, reset_shared=True)
        self.assertEqual(self.server.commands[-3:], ["launch", "status", "status"])
        for bad in ("", "1", "2:", "1:A,1:B", "5:C", "a:B"):
            with self.assertRaises(cmdev.argparse.ArgumentTypeError):
                cmdev.player_spec(bad)

    def test_sync_and_relaunch_preserve_files_and_apply_removals(self):
        (self.game / "obsolete").write_text("gone")
        self.assertEqual(self.sync(), 3)
        inode = (self.target / "game").stat().st_ino
        self.assertEqual(self.server.record["title"], "Star Haul")
        self.assertFalse(self.server.record["pinned"])
        cmdev.play(self.agent, self.project)
        (self.game / "obsolete").unlink()
        (self.game / "cover.jpg").write_bytes(b"new cover")
        (self.game / "couchmix-dev.json").write_text('{"name":"Test display title"}')
        self.project = cmdev.Project(self.game)
        self.assertEqual(self.sync(True), 1)
        self.assertEqual(self.server.record["title"], "Test display title")
        self.assertTrue(self.server.record["pinned"])
        self.assertEqual({p.name for p in self.target.iterdir()}, {"cover.jpg", "game", "couchmix.json"})
        self.assertEqual((self.target / "game").stat().st_ino, inode)
        self.assertEqual(self.sync(True), 0)
        cmdev.play(self.agent, self.project)
        self.assertEqual(self.server.game, "dev:star-haul")

    def test_refusal_and_partial_upload_keep_the_last_accepted_game(self):
        self.sync()
        previous = (self.target / "game").read_bytes()
        (self.game / "game").write_text("#!/bin/sh\necho changed\n")
        self.server.reject = True
        with self.assertRaisesRegex(cmdev.Fail, "invalid game"):
            self.sync()
        self.assertEqual((self.target / "game").read_bytes(), previous)
        self.agent.op("begin", slug="star-haul", files={"game": ["a"*64, 0o755]})
        with self.assertRaises(cmdev.Fail):
            self.agent.op("put", path="game", data=b"wrong digest")
        self.agent.close()
        self.assertEqual((self.target / "game").read_bytes(), previous)
        self.assertFalse(list(self.target.parent.glob(".star-haul.stage-*")))

    def test_lost_registration_ack_reconciles_against_the_committed_generation(self):
        self.sync()
        original = self.target.stat()
        (self.game / "marker").write_text("v2")
        self.server.lose_registration = "before commit"
        with self.assertRaisesRegex(cmdev.Fail, "previous installation restored"):
            self.sync()
        self.assertEqual(self.target.stat().st_ino, original.st_ino)
        self.assertFalse((self.target / "marker").exists())

        self.server.lose_registration = "after commit"
        self.sync()
        new = self.target.stat()
        self.assertEqual(self.server.record["generation"], f"dev:{new.st_dev}:{new.st_ino}")
        self.assertEqual((self.target / "marker").read_text(), "v2")
        self.assertFalse(list(self.target.parent.glob(".star-haul.stage-*")))

    def test_delta_reuses_files_through_linked_home_and_skips_links_in_game(self):
        real = self.root / "storage"
        (self.root / "couchmix").rename(real)
        (self.root / "couchmix").symlink_to(real, target_is_directory=True)
        (self.game / "asset").write_bytes(b"asset")
        self.sync()
        original = (self.target / "game").stat()
        outside = self.root / "external"
        outside.write_bytes(b"asset")
        (self.target / "asset").unlink()
        (self.target / "asset").symlink_to(outside)
        self.assertEqual(self.sync(), 1)
        self.assertEqual((self.target / "game").stat().st_ino, original.st_ino)
        self.assertFalse((self.target / "asset").is_symlink())
        self.assertNotEqual((self.target / "asset").stat().st_ino, outside.stat().st_ino)

    def test_files_and_directory_entries_are_durable_before_registration(self):
        from supervisor import guest_agent as guest
        root = self.root / "couchmix/dev"
        data = b"payload"
        digest = hashlib.sha256(data).hexdigest()
        footer = json.dumps({"sha256": digest, "keep": True}).encode() + b"\n"
        actual_sync = os.fsync
        syncs = []
        def capture(fd):
            syncs.append(Path(os.readlink(f"/proc/self/fd/{fd}")))
            actual_sync(fd)
        with mock.patch.object(guest, "CM", self.root / "couchmix"), mock.patch.object(
                guest, "sock_path", return_value=self.server.server_address), mock.patch.object(os, "fsync", capture):
            session = guest.Sync()
            try:
                session.begin("star-haul", {"assets/file": (digest, 0o644)})
                stage = session.stage
                session.put({"path": "assets/file", "size": len(data)}, io.BytesIO(data + footer))
                session.publish("Star Haul", False)
                self.assertEqual(syncs, [stage / "assets/file", stage / "assets", stage, root])
                session.close()
                self.server.reject = True
                session.begin("star-haul", {"assets/file": (digest, 0o644)})
                with self.assertRaisesRegex(ValueError, "invalid game"):
                    session.publish("Star Haul", False)
                # Last two flushes make the exchanged destination, then its rollback durable.
                self.assertEqual(syncs[-2:], [root, root])
            finally:
                session.close()

    def test_original_upload_error_survives_disconnecting_cleanup(self):
        def op(operation, **_):
            if operation == "begin":
                return {"missing": ["game"]}
            if operation == "put":
                raise cmdev.Fail("disk full")
            raise cmdev.Fail("connection closed")
        agent = mock.Mock(closed=False)
        agent.sup.return_value = {"ok": True}
        agent.op.side_effect = op
        with self.assertRaisesRegex(cmdev.Fail, "disk full"):
            cmdev.sync_game(agent, self.project, False)

    def test_concurrent_push_cannot_replace_unfinished_snapshot(self):
        self.agent.op("begin", slug="star-haul", files={})
        with closing(cmdev.Agent(self.agent.target)) as other:
            with self.assertRaisesRegex(cmdev.Fail, "Another deployment"):
                other.op("begin", slug="star-haul", files={})

        self.agent.op("finish")
        self.assertEqual(self.sync(), 2)

    def test_dotted_sibling_keeps_its_active_stage(self):
        self.agent.op("begin", slug="star-haul.stage-sibling", files={})
        active, = self.target.parent.glob(".star-haul.stage-sibling.stage-*")
        with closing(cmdev.Agent(self.agent.target)) as other:
            other.op("begin", slug="star-haul", files={})
            self.assertTrue(active.is_dir())
            other.op("finish")
        self.agent.op("finish")

    def test_in_use_directory_survives_swaps_until_its_game_exits(self):
        import fcntl
        self.sync()
        old_payload = (self.target / "game").read_bytes()
        fd = os.open(self.target, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            for change in ("second version", "third version"):
                (self.game / "game").write_text("#!/bin/sh\necho " + change + "\n")
                self.sync()
                kept, = self.target.parent.glob(".star-haul.stage-*")
                self.assertEqual((kept / "game").read_bytes(), old_payload)
        finally:
            os.close(fd)
        self.sync()
        self.assertFalse(list(self.target.parent.glob(".star-haul.stage-*")))

    def test_link_outside_project_refused_before_upload(self):
        (self.game / "bad-link").symlink_to(self.root)
        with self.assertRaisesRegex(cmdev.Fail, "escapes"):
            self.sync()
        self.assertFalse(self.target.exists())

    def test_new_project_inside_ignored_parent_keeps_its_own_file_rules(self):
        subprocess.run(["git", "init", "-q", self.root], check=True)
        (self.root / ".gitignore").write_text("star-haul/\n")
        (self.root / "couchmix.json").write_text('{"games":{"star-haul":{"path":"star-haul","exec":["game"]}}}')
        self.project = cmdev.Project(self.game)
        (self.game / ".gitignore").write_text(".venv/\n*.bak\n")
        (self.game / ".venv").mkdir()
        (self.game / ".venv/python").symlink_to(sys.executable)
        (self.game / "scratch.bak").touch()
        self.sync()
        self.assertEqual({p.name for p in self.target.iterdir()}, {".gitignore", "game", "couchmix.json"})

    def test_native_scripts_without_unix_modes_become_executable_on_the_console(self):
        source = self.game / "game"
        source.write_text("#!/bin/sh\nexit 0\n")
        source.chmod(0o644)
        self.sync()
        self.assertEqual((self.target / "game").stat().st_mode & 0o777, 0o755)
        self.assertEqual(source.stat().st_mode & 0o777, 0o644)


@unittest.skipUnless(sys.platform.startswith("linux"), "the SSH guest runs on the console")
class ResourceStats(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.guest = {"__name__": "guest"}
        exec(cmdev.AGENT, self.guest)

    def test_scope_cpu_is_cumulative_process_time(self):
        proc, cg = self.root / "proc", self.root / "cg"
        (proc / "42").mkdir(parents=True)
        (proc / "42/cgroup").write_text("0::/couchmix-game-1.scope\n")
        scope = cg / "couchmix-game-1.scope"
        scope.mkdir(parents=True)
        (scope / "cpu.stat").write_text("usage_usec 1200000\n")
        self.assertEqual(self.guest["scope_cpu"](42, proc, str(cg)), 1.2)

    def test_gpu_stats_include_gibibytes_and_count_duplicate_fds_once(self):
        directory = self.root / "42/fdinfo"
        directory.mkdir(parents=True)
        for name, driver in (("3", " panthor"), ("4", "\tpanthor ")):
            (directory / name).write_text(
                f"drm-driver:{driver}\ndrm-client-id: 7\npanthor-resident-memory: 2 GiB\n")
        (directory / "5").write_text("drm-driver: panthor\ndrm-client-id: 8\ndrm-resident-system: 64 MiB\n")
        self.assertEqual(self.guest["game_gpu_memory"](42, self.root), (2 << 30) + (64 << 20))

    def test_memory_from_the_scope_or_the_resident_set(self):
        game_memory = self.guest["game_memory"]
        proc, cg = os.path.join(str(self.root), "proc"), os.path.join(str(self.root), "cg")
        scope = "/user.slice/user-1000.slice/user@1000.service/app.slice/couchmix-game-77-3.scope"
        os.makedirs(os.path.join(proc, "42"))
        os.makedirs(cg + scope)
        for name, v in (("memory.current", "52428800\n"), ("memory.peak", "62914560\n"), ("memory.max", "1073741824\n")):
            with open(cg + scope + "/" + name, "w") as f:
                f.write(v)
        with open(os.path.join(proc, "42", "cgroup"), "w") as f:
            f.write("0::" + scope + "\n")
        with open(os.path.join(proc, "42", "status"), "w") as f:
            f.write("Name:\tgame\nVmHWM:\t  300000 kB\nVmRSS:\t  200000 kB\n")
        self.assertEqual(game_memory(42, proc, cg), {"source": "scope", "current": 52428800, "peak": 62914560,
                                                     "max": 1073741824})
        with open(os.path.join(proc, "42", "cgroup"), "w") as f:
            f.write("0::/\n")  # no scope: the sim's --no-scope
        self.assertEqual(game_memory(42, proc, cg), {"source": "rss", "current": 200000 * 1024,
                                                     "peak": 300000 * 1024})
        # 42 is the jail (bwrap), and the game is under it: theirs together.
        for pid, ppid, rss in ((42, 1, 2000), (50, 42, 1000), (77, 50, 120000), (90, 1, 5)):
            os.makedirs(os.path.join(proc, str(pid)), exist_ok=True)
            with open(os.path.join(proc, str(pid), "stat"), "w") as f:
                f.write(f"{pid} (a (b) c) S {ppid} 1 1 0\n")
            with open(os.path.join(proc, str(pid), "status"), "w") as f:
                f.write(f"Name:\tx\nVmHWM:\t  {rss * 2} kB\nVmRSS:\t  {rss} kB\n")
        self.assertEqual(game_memory(42, proc, cg), {"source": "rss", "current": 123000 * 1024,
                                                     "peak": 246000 * 1024})
        self.assertIsNone(game_memory(43, proc, cg))


class Templates(unittest.TestCase):
    def test_watch_and_launch_report_symbolized_crash_frames_once(self):
        project = mock.Mock(game="dev:pilot", title="Pilot")
        event = {"event": "terminated", "reason": "crashed", "game": project.game, "backtrace": [
            {"file": "src/game.c", "line": 17, "function": "draw"},
            {"address": "0xbad"}, {"file": "no line"}, None]}
        agent = mock.Mock()
        agent.sup.return_value = {"ok": True, "state": "idle"}
        agent.wait.return_value = event
        agent.news.return_value = ([event], 1)
        with redirect_stderr(io.StringIO()) as stderr, redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(cmdev.Fail, "crashed"):
                cmdev.play(agent, project)
            cmdev.report(agent, project, 0)
            self.assertEqual(stderr.getvalue().splitlines(), ["  src/game.c:17 in draw", "  0xbad"])
        with redirect_stderr(io.StringIO()) as stderr, redirect_stdout(io.StringIO()):
            cmdev.report(agent, project, 0)
            self.assertIn("src/game.c:17 in draw", stderr.getvalue())

    def test_asset_preparation_extends_the_first_window_wait(self):
        project = mock.Mock(game="dev:pilot", title="Pilot")
        agent = mock.Mock()
        agent.sup.side_effect = [
            {"ok": True, "state": "idle"}, {"ok": True},
            {"ok": True, "state": "launching", "game": project.game, "preparing": True},
            {"ok": True, "state": "running", "game": project.game},
        ]
        def wait_for_timeout(_predicate, _mark, timeout):
            time.sleep(timeout)
        agent.wait.side_effect = wait_for_timeout
        with mock.patch.object(cmdev, "LAUNCH_WAIT", 0.01):
            cmdev.play(agent, project)
        self.assertEqual(agent.wait.call_count, 2)

    def test_scaffold_and_check_native_game_from_checkout_and_release_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "couchmix.pyz"
            subprocess.run([sys.executable, Path(TOOL).with_name("build-zipapp.py"), "-o", app], check=True)
            for cli in (Path(TOOL), app):
                project = root / (cli.name + "-game")
                subprocess.run([sys.executable, cli, "new", str(project)], check=True, capture_output=True)
                report = json.loads(subprocess.check_output([sys.executable, cli, "-C", str(project),
                                                            "check", "--json"]))
                self.assertEqual((report["runtime"], report["path"]), ("native", "bin/game"))
                self.assertTrue((project / "couchmix.json").is_file())
                self.assertTrue((project / "cover.png").is_file())
                self.assertTrue((project / ".github/workflows/release.yml").is_file())
