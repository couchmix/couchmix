"""Phase 5 tests: couchmix check strict hardware validation, dev overrides, and playtest summaries."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from test_tool import TOOL, cmdev
from kit import pack
from runner import manifest


class HardwareDevToolingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _make_web_project(self, hardware):
        proj = self.root / "game"
        proj.mkdir(exist_ok=True)
        (proj / "index.html").write_text("<h1>Hi</h1>")
        entry = {"title": "Hi", "entry": "index.html"}
        if hardware is not None:
            entry["hardware"] = hardware
        (proj / "couchmix.json").write_text(json.dumps({"games": {"hi": entry}}))
        return proj

    def test_couchmix_check_validates_tiers_and_rejects_deprecated_tier(self):
        # Valid gpu_tier / cpu_tier passes couchmix check.
        ok_proj = self._make_web_project({
            "memory_mb": 256,
            "gpu_tier": {"min": 1, "best": 3},
            "cpu_tier": {"min": 2},
        })
        res = subprocess.run([sys.executable, TOOL, "-C", str(ok_proj), "check", "--json"],
                             capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertTrue(json.loads(res.stdout)["ok"])

        # Deprecated hardware.tier fails with a clear migration message.
        old_proj = self._make_web_project({"tier": "standard", "memory_mb": 256})
        bad = subprocess.run([sys.executable, TOOL, "-C", str(old_proj), "check", "--json"],
                             capture_output=True, text=True)
        self.assertEqual(bad.returncode, 1)
        payload = json.loads(bad.stdout)
        self.assertFalse(payload["ok"])
        self.assertIn("hardware.tier", payload["error"])
        self.assertIn("gpu_tier", payload["error"])

        # pack.validate() also rejects deprecated hardware.tier.
        files = {
            "index.html": old_proj / "index.html",
            "couchmix.json": (old_proj / "couchmix.json").read_bytes(),
        }
        with self.assertRaisesRegex(cmdev.Fail, "hardware.tier"):
            pack.validate(files, "Hi", arch="web")

        # Invalid tier bounds and misspelled hardware keys fail too.
        for bad_hw in ({"gpu_tier": {"min": 3, "best": 2}}, {"gpu_teir": {"min": 2}}):
            with self.subTest(bad_hw=bad_hw):
                bad_proj = self._make_web_project(bad_hw)
                bad2 = subprocess.run([sys.executable, TOOL, "-C", str(bad_proj), "check", "--json"],
                                      capture_output=True, text=True)
                self.assertEqual(bad2.returncode, 1)
                self.assertFalse(json.loads(bad2.stdout)["ok"])

    def test_tier_and_memory_max_cli_parsers(self):
        self.assertEqual(cmdev.tier_spec("1"), 1)
        self.assertEqual(cmdev.tier_spec("10"), 10)
        for bad in ("0", "11", "-1", "high", "1.5"):
            with self.assertRaises(cmdev.argparse.ArgumentTypeError):
                cmdev.tier_spec(bad)

        self.assertEqual(cmdev.memory_max_spec("1024M"), 1024 << 20)
        self.assertEqual(cmdev.memory_max_spec("1G"), 1 << 30)
        self.assertEqual(cmdev.memory_max_spec("512MiB"), 512 << 20)
        self.assertEqual(cmdev.memory_max_spec("1.5G"), int(1.5 * (1 << 30)))
        self.assertEqual(cmdev.memory_max_spec(str(256 << 20)), 256 << 20)
        for bad in ("0", "512K", "2T", "nope", "-1024M"):
            with self.assertRaises(cmdev.argparse.ArgumentTypeError):
                cmdev.memory_max_spec(bad)

    def test_playtest_summary_rounding_snippet_validation_and_guards(self):
        # 25% headroom rounded up to next 64 MiB, clamped to console game limit when known.
        self.assertEqual(cmdev.suggest_memory_mb(30 << 20), 64)
        self.assertEqual(cmdev.suggest_memory_mb(180 << 20), 256)
        self.assertEqual(cmdev.suggest_memory_mb(256 << 20), 320)
        self.assertEqual(cmdev.suggest_memory_mb(420 << 20), 576)
        self.assertEqual(cmdev.suggest_memory_mb(3200 << 20, max_mb=3584), 3584)

        event = {
            "event": "terminated",
            "game": "dev:hi",
            "reason": "exited",
            "ran_s": 42.3,
            "playtest_summary": {
                "ran_s": 42.3,
                "peak_memory_bytes": 214 << 20,
                "cgroup_peak_bytes": 164 << 20,
                "gpu_peak_bytes": 50 << 20,
                "console_memory_max_mb": 3584,
                "graphics_api": "vulkan",
                "graphics_version": "1.4",
                "console_gpu_tier": 3,
                "console_cpu_tier": 2,
            },
        }
        text = cmdev.format_playtest_summary(event)
        self.assertIsNotNone(text)
        self.assertIn("214 MiB (cgroup 164 MiB + GPU 50 MiB) -> suggested memory_mb: 320", text)
        self.assertIn("Graphics API: vulkan (detected; console supports 1.4)", text)
        self.assertIn('add "graphics": {"vulkan": "<min-version>"}', text)
        self.assertIn("Paired console tiers: GPU tier 3, CPU tier 2", text)
        self.assertIn("slowest console you have actually tested", text)

        # Suggested snippet includes memory_mb only — never locks graphics to console max
        # or auto-populates gpu_tier/cpu_tier — and passes couchmix check.
        snippet = cmdev.suggested_hardware_snippet(event["playtest_summary"])
        self.assertEqual(snippet, {"memory_mb": 320})
        self.assertNotIn("graphics", snippet)
        self.assertNotIn("gpu_tier", snippet)
        self.assertNotIn("cpu_tier", snippet)
        manifest.validate_hardware_authoring({"hardware": snippet}, slug="hi")
        proj = self._make_web_project(snippet)
        chk = subprocess.run([sys.executable, TOOL, "-C", str(proj), "check", "--json"],
                             capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
        self.assertTrue(json.loads(chk.stdout)["ok"])

        # Near-limit peaks clamp suggested memory_mb to the console's game limit with a warning.
        near_limit = {
            **event["playtest_summary"],
            "peak_memory_bytes": 3300 << 20,
            "cgroup_peak_bytes": 3300 << 20,
            "gpu_peak_bytes": None,
            "console_memory_max_mb": 3584,
        }
        self.assertEqual(cmdev.suggested_hardware_snippet(near_limit), {"memory_mb": 3584})
        near_text = cmdev.format_playtest_summary({"reason": "exited", "playtest_summary": near_limit})
        self.assertIn("clamped to this console's 3584 MiB game limit", near_text)

        # Active --memory-max override omits memory_mb from the paste-ready snippet.
        capped = {**event["playtest_summary"], "overrides": {"memory_max": 1024 << 20}}
        self.assertEqual(cmdev.suggested_hardware_snippet(capped), {})
        capped_text = cmdev.format_playtest_summary({"reason": "exited", "playtest_summary": capped})
        self.assertIn("memory_mb omitted while --memory-max override is active", capped_text)

        # Web games omit native hardware.graphics from suggested snippet.
        web_summary = {
            "ran_s": 25.0,
            "peak_memory_bytes": 120 << 20,
            "console_memory_max_mb": 7680,
            "graphics_api": "web",
            "graphics_version": None,
            "console_gpu_tier": 4,
            "console_cpu_tier": 3,
        }
        self.assertEqual(cmdev.suggested_hardware_snippet(web_summary), {"memory_mb": 192})
        web_text = cmdev.format_playtest_summary({"reason": "quit", "playtest_summary": web_summary})
        self.assertIn("WebGL2", web_text)
        self.assertIn("GPU tier 4, CPU tier 3", web_text)

        # Short runs (<10 s) and non-clean exits suppress the summary.
        self.assertIsNone(cmdev.format_playtest_summary({
            "reason": "exited",
            "playtest_summary": {**event["playtest_summary"], "ran_s": 9.9},
        }))
        for bad_reason in ("crashed", "oom", "tasks_max", "cancelled", "quit_timeout"):
            self.assertIsNone(cmdev.format_playtest_summary({**event, "reason": bad_reason}))

        # CLI-initiated hot reloads suppress the summary in report(), while natural exits print it.
        fake_agent = SimpleNamespace(
            sup_msgs=[
                {"event": "terminated", "game": "dev:hi", "reason": "quit",
                 "playtest_summary": event["playtest_summary"]},
                {"event": "terminated", "game": "dev:hi", "reason": "exited",
                 "playtest_summary": event["playtest_summary"]},
            ],
            suppress_summary_until=1,
            reported_termination=None,
        )
        fake_agent.news = lambda since: (fake_agent.sup_msgs[since:], len(fake_agent.sup_msgs))
        rep_buf = io.StringIO()
        with redirect_stdout(rep_buf):
            cmdev.report(fake_agent, SimpleNamespace(game="dev:hi", title="Hi"), 0)
        self.assertEqual(rep_buf.getvalue().count("Playtest summary"), 1)

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires Unix domain sockets")
    def test_cmd_run_with_overrides_and_wait_prints_summary(self):
        game_dir = self.root / "racer"
        game_dir.mkdir()
        (game_dir / "game").write_text("#!/bin/sh\nexit 0\n")
        (game_dir / "game").chmod(0o755)
        (game_dir / "couchmix.json").write_text(json.dumps({"games": {"racer": {"exec": ["game"]}}}))

        sock_path = self.root / "sup.sock"
        captured = {}

        class Peer(socketserver.StreamRequestHandler):
            def handle(self):
                srv = self.server
                for line in self.rfile:
                    msg = json.loads(line)
                    cmd = msg["cmd"]
                    reply = {"reply_to": cmd, "ok": True}
                    if cmd == "status":
                        reply.update(game=srv.game, state="running" if srv.game else "idle",
                                     multi_profile_sessions=True,
                                     dev_hardware_overrides=srv.supports_overrides)
                    elif cmd == "dev_register":
                        pass
                    elif cmd == "launch":
                        srv.game = msg["id"]
                        captured["launch"] = msg
                        self.wfile.write((json.dumps({"event": "state", "state": "running", "game": srv.game}) + "\n").encode())
                        self.wfile.write((json.dumps(reply) + "\n").encode())
                        self.wfile.flush()
                        if srv.send_exit:
                            self.wfile.write((json.dumps({
                                "event": "terminated",
                                "game": srv.game,
                                "reason": srv.exit_reason,
                                "ran_s": 18.5,
                                "playtest_summary": {
                                    "ran_s": 18.5,
                                    "peak_memory_bytes": 150 << 20,
                                    "cgroup_peak_bytes": 150 << 20,
                                    "gpu_peak_bytes": None,
                                    "console_memory_max_mb": 3584,
                                    "graphics_api": "gles",
                                    "graphics_version": "3.1",
                                    "console_gpu_tier": 4,
                                    "console_cpu_tier": 3,
                                    "overrides": msg.get("dev_hardware"),
                                },
                            }) + "\n").encode())
                            self.wfile.flush()
                        continue
                    self.wfile.write((json.dumps(reply) + "\n").encode())

        server = socketserver.ThreadingUnixStreamServer(str(sock_path), Peer)
        server.daemon_threads = True
        server.game = None
        server.supports_overrides = True
        server.send_exit = True
        server.exit_reason = "exited"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        class LocalSSH:
            def python(_, script, *args):
                return ["env", "HOME=" + str(self.root), "COUCHMIX_SOCKET=" + str(sock_path),
                        sys.executable, "-c", script, *args]

        project = cmdev.Project(game_dir)
        buf = io.StringIO()
        args = SimpleNamespace(
            watch=False, wait=True, verbose=False, reset_save=False, reset_shared_save=False,
            players=None, gpu_tier=1, cpu_tier=1, memory_max=1024 << 20,
        )
        with redirect_stdout(buf), redirect_stderr(io.StringIO()):
            cmdev.cmd_run(args, LocalSSH(), project)

        self.assertEqual(captured["launch"]["dev_hardware"],
                         {"gpu_tier": 1, "cpu_tier": 1, "memory_max": 1024 << 20})
        out = buf.getvalue()
        self.assertIn("Overrides: gpu_tier=1, cpu_tier=1, memory_max=1024 MiB", out)
        self.assertIn("Playtest summary (18s):", out)
        self.assertIn("memory_mb omitted while --memory-max override is active", out)
        self.assertIn("Graphics API: gles (detected; console supports 3.1)", out)
        self.assertIn("Paired console tiers: GPU tier 4, CPU tier 3", out)

        # Abnormal exit under --wait fails non-zero (raises Fail).
        server.game = None
        server.exit_reason = "crashed"
        with self.assertRaisesRegex(cmdev.Fail, "ended: crashed"):
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                cmdev.cmd_run(args, LocalSSH(), project)

        # Older console without dev_hardware_overrides fails cleanly.
        server.game = None
        server.supports_overrides = False
        server.send_exit = False
        with self.assertRaisesRegex(cmdev.Fail, "Update the console.*--gpu-tier"):
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                cmdev.cmd_run(args, LocalSSH(), project)


if __name__ == "__main__":
    unittest.main()
