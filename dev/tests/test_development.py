"""Exercise the restricted kit against a framed agent in a local subprocess."""
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_find import ID, State, cd


# A private pipe in place of SSH. Record each request, including upload
# frames, to check what a restricted command actually sent to the console.
AGENT = r"""
import hashlib, json, sys

trace = open(sys.argv[1], "a")
mode = sys.argv[2]
stream = sys.stdin.buffer
game = "dev:example" if mode == "busy" else None
published = 0
cursor = 0
for line in stream:
    request = json.loads(line)
    print(line.decode().strip(), file=trace, flush=True)
    op = request["op"]
    reply = {"r": request["id"], "ok": True}
    if op == "hello":
        reply.update(arch="arm64", access="full" if mode == "wrong" else "development")
    elif op == "sup":
        cmd = request["msg"]["cmd"]
        if cmd == "launch":
            game = request["msg"]["id"]
        elif cmd == "quit":
            game = None
        state = {"game": game, "state": "running" if game else "idle"}
        if cmd in ("launch", "quit"):
            print(json.dumps({"sup": {"event": "state", **state}}))
        print(json.dumps({"sup": {"reply_to": cmd, "ok": True, **state}}))
    elif op == "begin":
        reply["missing"] = ["../private"] if mode == "escape" else list(request["files"])
    elif op == "put":
        data = stream.read(request["size"])
        assert json.loads(stream.readline()) == {"sha256": hashlib.sha256(data).hexdigest(), "keep": True}
    elif op == "publish":
        published += 1
        if published == 3:
            break  # simulated revocation in mid-sync
    elif op == "logs":
        reply["lines"] = ["\033[2Jhello\r\u202e!"] if not cursor else ["next"]
        cursor += 1
    elif op == "stats":
        reply.update(memory={"current": 2000000}, cpu_seconds=3, gpu_bytes=0, screen="private", pid=42)
    elif op == "prepare":
        reply.update(status="ready", duration_s=0.42, reason=None, ran=True,
                     log="disk shader cache: hits = 0, misses = 4\n")
    else:
        assert op == "finish"
    print(json.dumps(reply))
"""


class DevelopmentAccess(State):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, COUCHMIX_CONSOLE="", COUCHMIX_DEV_SSH="-i full -S shared"))
        self.remember()
        store = cd.load_consoles()
        self.entry = store["consoles"][ID]
        self.entry.update(access="development", key=cd.state_path(cd.DEVELOPMENT_KEY))
        cd.save_consoles(store)
        self.target = cd.console_for(ID, store)
        self.target.reach = Mock()
        self.trace = Path(self.tmp, "trace")
        self.game = Path(self.tmp, "example")
        self.game.mkdir()
        (self.game / "couchmix.json").write_text('{"games":{"example":{"entry":"index.html"}}}')
        (self.game / "index.html").write_text("<h1>Example</h1>")
        self.project = cd.Project(self.game)
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.err = self.enterContext(redirect_stderr(io.StringIO()))

    def transport(self, mode="ok"):
        self.target.python = Mock(side_effect=AssertionError("attempted full SSH"))
        self.target.development_command = Mock(return_value=[sys.executable, "-u", "-c", AGENT, str(self.trace), mode])

    def requests(self):
        return [json.loads(line) for line in self.trace.read_text().splitlines()]

    def test_only_the_pinned_key_and_installed_command(self):
        cmd = self.target.development_command()
        self.assertEqual(cmd[-3:], ["--", self.target.host, "couchmix-dev-v1"])
        self.assertNotIn("shared", cmd)
        self.assertNotIn("full", cmd)
        self.assertIn("StrictHostKeyChecking=yes", cmd)
        self.assertIn("ClearAllForwardings=yes", cmd)
        self.assertIn("IdentityAgent=none", cmd)
        self.assertIn("BatchMode=yes", cmd)
        self.assertIn("IdentityFile=none", cmd)
        self.assertEqual(cmd[cmd.index("-i") + 1], self.entry["key"])
        for access in ("full", "broken", None):
            with self.assertRaises(cd.Fail):
                cd.PinnedConsole(ID, dict(self.entry, access=access))
        args = SimpleNamespace(console=None)
        with patch.object(cd, "try_new_cards", side_effect=AssertionError("paired a card")):
            self.assertTrue(cd.development(cd.make_target(args, {})))
            with self.assertRaises(cd.Fail):
                cd.dev_target(args, SimpleNamespace(cfg={"console": "me@console.local"}))

    def test_forgetting_the_default_never_promotes_a_project_or_card_to_full_access(self):
        full = "bcdef0123456"
        self.remember(cid=full, name="Studio")
        cd.cmd_forget(SimpleNamespace(which=full))
        args = SimpleNamespace(console=None)
        self.assertIsNone(cd.load_consoles()["default"])
        with patch("kit.card.pending", side_effect=AssertionError("tried a prepared card")):
            for cfg in ({"console": "me@host"}, {"console": full}):
                with self.assertRaisesRegex(cd.Fail, "game development"):
                    cd.make_target(args, cfg)
                with self.assertRaisesRegex(cd.Fail, "game development"):
                    cd.dev_target(args, SimpleNamespace(cfg=cfg))
            self.assertTrue(cd.development(cd.make_target(args, {})))
            self.assertTrue(cd.development(cd.dev_target(args, SimpleNamespace(cfg={}))))

    def test_disallowed_commands_stop_before_connecting_or_writing_files(self):
        frame = self.game / "screenshot.png"
        args = SimpleNamespace(reset_save=True, output=frame, json=False)
        for operation in (self.target.ssh, lambda: self.target.python("noop"),
                          lambda: cd.cmd_input(args, self.target, None),
                          lambda: cd.cmd_screenshot(args, self.target, None),
                          lambda: cd.cmd_run(args, self.target, self.project)):
            with self.assertRaisesRegex(cd.Fail, "full console access"):
                operation()
        self.target.reach.assert_not_called()
        self.assertFalse(frame.exists())

    def test_invalid_handshake_never_retries_with_full_access(self):
        self.transport("wrong")
        with self.assertRaisesRegex(cd.Fail, "unavailable"):
            cd.Agent(self.target)
        self.target.development_command.assert_called_once()
        self.assertEqual([r["op"] for r in self.requests()], ["hello"])

    def test_restricted_web_push_has_no_runtime_upload(self):
        self.transport()
        cd.cmd_push(SimpleNamespace(launch=True), self.target, self.project)
        req = self.requests()
        self.assertEqual([r["op"] for r in req],
                         ["hello", "sup", "begin", "put", "put", "publish", "finish", "sup", "sup"])
        self.assertEqual({r["path"] for r in req if r["op"] == "put"}, {"index.html", "couchmix.json"})
        self.assertTrue(req[5]["pinned"])
        self.assertEqual(req[-1]["msg"], {"cmd": "launch", "id": "dev:example"})

    def test_console_cannot_request_a_file_outside_the_snapshot(self):
        self.transport("escape")
        with self.assertRaisesRegex(cd.Fail, "outside this sync"):
            cd.cmd_push(SimpleNamespace(launch=False), self.target, self.project)
        self.assertEqual([r["op"] for r in self.requests()], ["hello", "sup", "begin", "finish"])

    def test_diagnostics_share_a_cursor_and_exclude_display_and_pid(self):
        self.transport()
        with patch.object(cd, "time", wraps=cd.time) as clock:
            clock.sleep.side_effect = [None, KeyboardInterrupt()]
            cd.cmd_logs(SimpleNamespace(lines=2, no_follow=False), self.target, None)
        cd.cmd_stats(SimpleNamespace(once=True, json=True), self.target, None)
        first, second, stats = self.out.getvalue().splitlines()
        self.assertEqual((first, second), ("hello!", "next"))
        self.assertEqual(set(json.loads(stats)), {"game", "state", "uptime_s", "cpu_seconds", "gpu_bytes", "memory"})
        self.assertEqual([r["lines"] for r in self.requests() if r["op"] == "logs"], [2, 500])
        self.assertEqual(set(self.requests()[-1]), {"id", "op"})

    def test_cannot_interrupt_another_watch_of_the_same_slug(self):
        self.transport("busy")
        with closing(cd.Agent(self.target)) as agent:
            with self.assertRaisesRegex(cd.Fail, "only its own playtest"):
                cd.play(agent, self.project)
            for command in ("web_runtime", "clear_save", "parental"):
                with self.assertRaisesRegex(cd.Fail, "full console access"):
                    agent.sup(command)
            with self.assertRaisesRegex(cd.Fail, "full console access"):
                agent.op("put_runtime")
            with self.assertRaisesRegex(cd.Fail, "Local Dev"):
                agent.op("stats", pid=42)
            with self.assertRaisesRegex(cd.Fail, "Local Dev"):
                agent.sup("launch", id="github:studio/games/example")
            with self.assertRaisesRegex(cd.Fail, "Local Dev"):
                agent.op("prepare", game="github:studio/games/example")
        self.assertEqual([r["msg"]["cmd"] for r in self.requests() if "msg" in r], ["status"])

    def test_prepare_shaders_command_restricted_and_full_console(self):
        (self.game / "prepare.html").write_text("<canvas></canvas>")
        (self.game / "couchmix.json").write_text(json.dumps({"games": {
            "example": {"entry": "index.html", "prepare_shaders": "prepare.html"},
        }}))
        self.project = cd.Project(self.game)
        self.transport()
        args = SimpleNamespace(no_build=True, no_stats=False, json=True, verbose=False)
        rc = cd.cmd_prepare_shaders(args, self.target, self.project)
        self.assertEqual(rc, 0)
        report = json.loads(self.out.getvalue().splitlines()[-1])
        self.assertEqual(report["ok"], True)
        self.assertEqual(report["status"], "ready")
        self.assertIn("disk shader cache", report["log"])
        prep_req = [r for r in self.requests() if r["op"] == "prepare"]
        self.assertEqual(len(prep_req), 1)
        self.assertEqual(prep_req[0]["game"], "dev:example")
        self.assertTrue(prep_req[0]["show_stats"])

        # Full-console path uses agent.sup("prepare_shaders", ...).
        fake_agent = SimpleNamespace(
            hello={"arch": "arm64"},
            target=SimpleNamespace(access="full"),
            ensure=Mock(),
            sup=Mock(return_value={"ok": True, "status": "ready", "duration_s": 1.2,
                                   "reason": None, "ran": True, "log": "ok\n"}),
            close=Mock(),
        )
        with patch.object(cd, "Agent", return_value=fake_agent), \
                patch.object(cd, "sync_game", return_value=1), \
                patch.object(cd, "development", return_value=False):
            rc_full = cd.cmd_prepare_shaders(SimpleNamespace(no_build=True, no_stats=True, json=False, verbose=False),
                                             fake_agent.target, self.project)
        self.assertEqual(rc_full, 0)
        fake_agent.sup.assert_called_once_with("prepare_shaders", id="dev:example",
                                               show_stats=False, force=True, timeout=180)

    def test_watch_restarts_its_game_then_stops_on_revocation(self):
        self.transport()
        with (patch("terminal_ui.LiveLog", side_effect=AssertionError("remote log script")),
              patch("terminal_ui.Terminal") as terminal, patch.object(cd, "project_watcher"),
              patch("watcher.BuildWatch") as watch):
            tty = terminal.return_value.__enter__.return_value
            keys = iter(["s", "p", ""])
            tty.key.side_effect = lambda: next(keys, "")
            tty.style.side_effect = lambda text, kind: text
            watch.return_value.pending.side_effect = [(True, {})] * 3
            with self.assertRaisesRegex(cd.Fail, "session ended"):
                cd.dev_session(SimpleNamespace(verbose=True), self.project, self.target, set())
        self.target.development_command.assert_called_once()
        self.assertIn("full console access", self.err.getvalue())
        self.assertIn("hello!", self.out.getvalue())
        req = self.requests()
        self.assertIn("stats", [r["op"] for r in req])
        commands = [r["msg"]["cmd"] for r in req if "msg" in r]
        self.assertEqual([c for c in commands if c != "status"], ["launch", "quit", "launch"])
        self.assertFalse((self.game / "build").exists())
