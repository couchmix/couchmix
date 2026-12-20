"""Keep process evidence bounded and independent of kill deadlines."""

import json
import os
import select
import shutil
import subprocess
import signal
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from test_library_supervisor import load_supervisor
from runner import diagnostics, jail, saves


def game():
    return types.SimpleNamespace(
        pid=100,
        game_pid=101,
        game_start_ticks=42,
        launch_id="launch-01",
        cart="game.cmx",
        game_id=None,
        profile="default",
        unit="game.scope",
        exited=threading.Event(),
        saves=None,
    )


def stat(start=42):
    return {
        "pid": 101,
        "parent": 100,
        "start_ticks": start,
        "state": "S",
        "name": "game",
        "cpu_ticks": 0,
    }


def threads(truncated=False):
    return {
        "main": {"state": "D", "wchan": "jbd2_log_wait_commit", "cpu_s": 0},
        "states": {"D": 1},
        "waits": {"jbd2_log_wait_commit": 1},
        "running": [],
        "each": ["game D jbd2_log_wait_commit"],
        "sampled_threads": 1,
        "truncated": truncated,
    }


@unittest.skipUnless(jail.seccomp and all(shutil.which(tool) for tool in ("cc", "addr2line", "bwrap")),
                     "needs a Linux compiler, binutils, bubblewrap and python3-seccomp")
class CrashTrace(unittest.TestCase):
    def test_live_stdout_and_symbolized_fault_keep_the_original_signal(self):
        flags = ["-mno-omit-leaf-frame-pointer"] if os.uname().machine == "aarch64" else []
        self.check_trace("cc", "env LD_PRELOAD=/app/shim.so", flags)

    def test_disabled_dev_trace_preserves_pipe_buffering(self):
        runner = Path(__file__).resolve().parents[1] / "runner"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shim = root / "shim.so"
            subprocess.run(["cc", "-shared", "-fPIC", str(runner / "shim.c"),
                            "-o", shim], check=True)
            probe = root / "buffering"
            program = "#include <stdio.h>\n#include <stdio_ext.h>\nint main(void) { puts(\"ready\"); return !!__flbf(stdout); }"
            subprocess.run(["cc", "-x", "c", "-", "-o", probe], input=program, text=True, check=True)
            env = dict(os.environ, LD_PRELOAD=str(shim), COUCHMIX_DEV_TRACE="0")
            result = subprocess.run([probe], env=env, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def check_trace(self, compiler, launcher, flags=()):
        if subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/", "/", "true"],
                          capture_output=True).returncode:
            self.skipTest("requires a working user namespace")
        runner = Path(__file__).resolve().parents[1] / "runner"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "game.c"
            source.write_text(
                "#include <stdio.h>\n#include <sys/resource.h>\n"
                "volatile int *invalid;\n"
                "__attribute__((noinline)) int draw(void) { volatile int delta = 0; return *invalid + delta; }\n"
                "int main(void) { struct rlimit core = {0, 0}; setrlimit(RLIMIT_CORE, &core);\n"
                '    puts("ready"); getchar(); fclose(stderr); return draw(); }\n'
            )
            subprocess.run([compiler, "-g", "-O1", "-fno-omit-frame-pointer", *flags, "-fPIE", "-pie",
                            str(source), "-o", str(root / "game")], check=True)
            shim = root / "shim.so"
            subprocess.run([compiler, "-O2", "-shared", "-fPIC", "-fvisibility=hidden", str(runner / "shim.c"),
                            "-o", str(shim)], check=True)
            # The manifest can launch a wrapper that execs the game's ELF.
            wrapper = root / "launch"
            wrapper.write_text(f"#!/bin/sh\nexec {launcher} /app/game\n")
            wrapper.chmod(0o755)
            command = ["bwrap", "--unshare-all", "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin",
                       "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64", "--ro-bind", directory, "/app",
                       "--proc", "/proc", "--setenv",
                       "COUCHMIX_DEV_TRACE", "1", "--", "/app/launch"]
            log = root / "run.log"
            with log.open("ab") as stream, subprocess.Popen(
                    command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stream) as process:
                try:
                    self.assertTrue(select.select([process.stdout], [], [], 2)[0], "stdout stayed buffered")
                    self.assertEqual(process.stdout.readline(), b"ready\n", log.read_bytes())
                    process.communicate(b"\n", timeout=3)
                finally:
                    process.kill()
            output = log.read_bytes()
            self.assertIn(process.returncode, (-signal.SIGSEGV, 128 + signal.SIGSEGV), output)
            cart = types.SimpleNamespace(log_path=log, tree=directory, man=types.SimpleNamespace(program="launch"))
            # A live laptop push can replace the path before a crash is decoded.
            cart.directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                cart.tree = str(root / "replaced")
                frames = diagnostics.symbolize_crash(cart, "bwrap")
            finally:
                os.close(cart.directory_fd)
            self.assertEqual([(frame.get("function"), frame.get("line")) for frame in frames[:2]],
                             [("draw", 4), ("main", 6)], (output, frames))
            self.assertEqual(frames[0]["file"], str(source))


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.game = game()
        self.sampler = diagnostics.ThreadSampler(
            {"launcher_source_sha256": "source"},
            sample=lambda _pid: threads(),
            stat=lambda _pid: stat(),
            clock=mock.Mock(side_effect=[10, 20]),
        )
        self.sampler.current = self.game

    def test_snapshot_binds_completed_pre_signal_sample_to_the_launch(self):
        self.sampler.capture(self.game)
        row = self.sampler.snapshot(self.game, 30)
        self.assertEqual(row["sample_status"], "ready")
        self.assertEqual(
            (row["observed_ns"], row["completed_ns"], row["signal_ns"]), (10, 20, 30)
        )
        self.assertEqual(row["process_start_ticks"], 42)
        self.assertEqual(row["sampled_pid"], self.game.game_pid)
        self.assertEqual(row["wrapper_pid"], self.game.pid)
        self.assertEqual(row["launch_id"], self.game.launch_id)
        self.assertEqual(row["unit"], self.game.unit)
        self.assertEqual(row["threads"]["main"]["state"], "D")

    def test_a_sample_from_before_the_trigger_is_only_cached(self):
        self.sampler.capture(self.game)
        row = self.sampler.snapshot(self.game, 30, trigger_ns=15)
        self.assertEqual(row["sample_status"], "cached")
        self.assertEqual(row["trigger_ns"], 15)

    def test_reused_pid_and_a_different_launch_never_get_ready_evidence(self):
        self.sampler.stat = mock.Mock(side_effect=[stat(), stat(43)])
        self.sampler.capture(self.game)
        self.assertEqual(
            self.sampler.snapshot(self.game, 30)["sample_status"], "unavailable"
        )
        self.assertEqual(self.sampler.failures, 1)
        self.sampler.stat = lambda _pid: stat()
        self.sampler.clock = mock.Mock(side_effect=[40, 50])
        self.sampler.capture(self.game)
        replacement = game()
        self.assertEqual(
            self.sampler.snapshot(replacement, 60)["sample_status"], "unavailable"
        )

    def test_stale_truncated_and_unverified_samples_cannot_be_ready(self):
        self.sampler.capture(self.game)
        self.assertEqual(
            self.sampler.snapshot(self.game, diagnostics.FRESH_NS + 21)[
                "sample_status"
            ],
            "stale",
        )
        self.sampler.sample = lambda _pid: threads(truncated=True)
        self.sampler.clock = mock.Mock(side_effect=[40, 50])
        self.sampler.capture(self.game)
        self.assertEqual(
            self.sampler.snapshot(self.game, 60)["sample_status"], "truncated"
        )
        self.game.game_start_ticks = None
        self.sampler.clock = mock.Mock(side_effect=[70, 80])
        self.sampler.capture(self.game)
        self.assertEqual(
            self.sampler.snapshot(self.game, 90)["sample_status"], "unverified_process"
        )

    def test_a_slow_completed_sample_is_still_stale(self):
        self.sampler.clock = mock.Mock(side_effect=[10, diagnostics.FRESH_NS + 20])
        self.sampler.capture(self.game)
        row = self.sampler.snapshot(self.game, diagnostics.FRESH_NS + 30)
        self.assertEqual(row["sample_status"], "stale")
        self.assertEqual(row["age_ns"], diagnostics.FRESH_NS + 20)

    def test_replaced_process_identity_invalidates_the_cached_sample(self):
        self.sampler.capture(self.game)
        self.game.game_start_ticks = 43
        self.assertEqual(
            self.sampler.snapshot(self.game, 30)["sample_status"], "process_changed"
        )

    def test_samples_in_progress_during_exit_are_discarded(self):
        def capture(_pid):
            self.game.exited.set()
            return threads()

        self.sampler.sample = capture
        self.sampler.capture(self.game)
        self.assertIsNone(self.sampler.latest)

    def test_failure_counts_do_not_leak_from_the_previous_launch(self):
        self.sampler.stat = lambda _pid: None
        self.sampler.capture(self.game)
        replacement = game()
        self.sampler.current = replacement
        row = self.sampler.snapshot(replacement, 30)
        self.assertEqual(row["sample_failures"], 0)
        self.assertIsNone(row["sampling_started_ns"])

    def test_save_progress_is_optional_and_observer_errors_are_explicit(self):
        self.game.saves = types.SimpleNamespace(
            sync_progress=mock.Mock(side_effect=RuntimeError("bad"))
        )
        self.sampler.capture(self.game)
        row = self.sampler.snapshot(self.game, 30)
        self.assertEqual(
            row["save_progress"], {"observer_failed": True, "error": "bad"}
        )
        self.assertEqual(row["sample_status"], "incomplete")

    def test_blocked_real_save_worker_remains_visible_in_cached_kill_evidence(self):
        with tempfile.TemporaryDirectory() as root:
            watch = saves.SaveWatch(root)
            (Path(root) / "slot.bin").write_bytes(b"state")
            watch.poll()
            self.assertEqual(watch.poll(), (True, None))
            self.game.saves = watch
            entered, release = threading.Event(), threading.Event()
            errors = []

            def blocked(_descriptor):
                entered.set()
                release.wait()
                return True

            def sync():
                try:
                    watch.sync()
                except Exception as error:
                    errors.append(error)

            with mock.patch.object(saves, "_fsync", side_effect=blocked):
                worker = threading.Thread(target=sync, daemon=True)
                worker.start()
                try:
                    self.assertTrue(entered.wait(1.0))
                    self.sampler.capture(self.game)
                    row = self.sampler.snapshot(self.game, 30)
                    self.assertEqual(row["sample_status"], "ready")
                    current = row["save_progress"]["current"]
                    self.assertEqual((current["phase"], current["event"]), ("file_sync", "start"))
                    self.assertEqual(current["path"], "slot.bin")
                    self.assertGreater(current["thread_id"], 0)
                finally:
                    release.set()
                    worker.join(1.0)
            self.assertFalse(worker.is_alive())
            self.assertEqual(errors, [])


class ProcBoundsTests(unittest.TestCase):
    def write_stat(self, path, pid, start=42):
        fields = ["S"] + ["0"] * 19
        fields[1], fields[11], fields[12], fields[19] = "100", "2", "3", str(start)
        path.write_text(f"{pid} (worker) " + " ".join(fields))

    def test_thread_sampling_bounds_work_and_reports_omitted_threads(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for pid in range(101, 105):
                task = root / "101/task" / str(pid)
                task.mkdir(parents=True)
                self.write_stat(task / "stat", pid)
                (task / "wchan").write_text("futex_wait")
            row = diagnostics.threads_of(101, limit=2, proc=root)
            self.assertTrue(row["truncated"])
            self.assertEqual(row["sampled_threads"], 2)
            self.assertEqual(len(row["each"]), 2)
            self.assertEqual(row["main"]["state"], "S")
            self.assertIsNone(diagnostics.threads_of(999, proc=root))

    def test_source_identity_binds_named_deployed_helpers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in (
                "runner/diagnostics.py",
                "runner/shim.c",
                "supervisor/couchmix_supervisor.py",
                "runner/couchmix-shim.so",
            ):
                path = root / name
                path.parent.mkdir(exist_ok=True)
                path.write_text("original")
            shim = str(root / "runner/couchmix-shim.so")
            identities = [diagnostics.launcher_identity(root, shim)]
            for name in ("runner/diagnostics.py", "runner/shim.c", "runner/couchmix-shim.so"):
                (root / name).write_text(f"changed {name}")
                identities.append(diagnostics.launcher_identity(root, shim))
            digests = {row["launcher_source_sha256"] for row in identities}
            self.assertEqual(len(digests), 4, "A source or shim change kept the identity")
            self.assertEqual(identities[0]["launcher_shim_path"], shim)
            self.assertEqual(
                identities[0]["launcher_source_files"],
                ["runner/diagnostics.py", "runner/shim.c", "supervisor/couchmix_supervisor.py"],
            )
            missing = diagnostics.launcher_identity(root, None)
            self.assertIsNone(missing["launcher_shim_sha256"])
            self.assertEqual(missing["launcher_shim_error"], "no preload shim found")
            self.assertNotIn(missing["launcher_source_sha256"], digests)

    def test_gpu_render_status_catches_gpuless_rock5c_lite_and_missing_firmware(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dri = root / "dri"
            dri.mkdir()
            (dri / "card0").write_text("")
            no_release = str(root / "no-release")
            no_dt = str(root / "no-dt")

            # Display card0 without renderD* (e.g. ROCK 5C Lite RK3582 or missing panthor firmware).
            lite = diagnostics.gpu_render_status(
                str(dri), environ={}, release=no_release, dt_compatible=no_dt
            )
            self.assertIs(lite["gpu_render_ok"], False)
            self.assertEqual(lite["dri_cards"], ["card0"])
            self.assertEqual(lite["dri_render_nodes"], [])
            self.assertIn("renderD*", lite["gpu_render_error"])
            self.assertIn("ROCK 5C Lite", lite["gpu_render_error"])

            # Known console boards with /dev/dri completely absent.
            for compat in (
                b"radxa,rock-5c\0rockchip,rk3588s\0",
                b"raspberrypi,5-model-b\0brcm,bcm2712\0",
            ):
                dt = root / "compatible"
                dt.write_bytes(compat)
                missing_dri = diagnostics.gpu_render_status(
                    str(root / "missing-dri"), environ={}, release=no_release, dt_compatible=str(dt)
                )
                self.assertIs(missing_dri["gpu_render_ok"], False, compat)
                self.assertIn("renderD*", missing_dri["gpu_render_error"])

            # Software/headless sim suppresses hardware renderD* errors even when card0 is bound in.
            sim = diagnostics.gpu_render_status(
                str(dri),
                environ={"LIBGL_ALWAYS_SOFTWARE": "1"},
                release=no_release,
                dt_compatible=str(dt),
            )
            self.assertIsNone(sim["gpu_render_ok"])
            self.assertIsNone(sim["gpu_render_error"])

            # Healthy split-DRM console (rockchip card0 + panthor card1 + renderD128).
            (dri / "card1").write_text("")
            (dri / "renderD128").write_text("")
            healthy = diagnostics.gpu_render_status(
                str(dri), environ={}, release=no_release, dt_compatible=str(dt)
            )
            self.assertIs(healthy["gpu_render_ok"], True)
            self.assertIsNone(healthy["gpu_render_error"])
            self.assertEqual(healthy["dri_render_nodes"], ["renderD128"])


class KillDeadlineTests(unittest.TestCase):
    def setUp(self):
        self.module = load_supervisor()
        self.sup = self.module.Supervisor.__new__(self.module.Supervisor)
        self.game = self.module.Game(
            "game.cmx", "unused.log", stem="run-01"
        )
        self.game.proc, self.game.pid, self.game.game_pid = object(), 100, 101
        self.game.game_start_ticks = 42
        self.sup.game = self.game
        self.sup.to_game = mock.Mock()
        self.sup.events = mock.Mock()
        self.sup.broadcast = mock.Mock()

    def test_pid_discovery_and_status_bind_the_exact_game_process(self):
        self.sup.thread_sampler = diagnostics.ThreadSampler(
            {"launcher_source_sha256": "source"}
        )
        self.game.jail = types.SimpleNamespace(
            game_pid=lambda **_kw: 101, child_pid=100
        )
        self.sup.lock = threading.RLock()
        self.sup.write_pidfile = mock.Mock()
        self.sup.state, self.sup.slots, self.sup.later_slots = "running", {}, None
        self.sup.library = types.SimpleNamespace(store=types.SimpleNamespace(active="default"))
        self.sup.updates = mock.Mock(status=lambda: {"eligible": False})
        self.sup.failures = {}
        self.sup.hardware_profile = {"gpu_tier": 2, "cpu_tier": 1, "graphics": {"gles": "3.1"}}
        with mock.patch.object(self.module, "process_stat", return_value=stat()):
            self.sup.find_game(self.game)
        event = self.sup.events.write.call_args.kwargs
        self.assertEqual(
            (event["game_pid"], event["wrapper_pid"], event["process_start_ticks"]),
            (101, 100, 42),
        )
        self.assertEqual(event["launch_id"], self.game.launch_id)
        self.assertEqual(self.sup.broadcast.call_args.args[0]["event"], "game_pid")
        self.assertEqual(
            self.sup.broadcast.call_args.args[0]["process_start_ticks"], 42
        )
        row = self.sup.handle(None, {"cmd": "status"})
        self.assertEqual(row["failures"], {})
        self.assertEqual(row["hardware"], self.sup.hardware_profile)
        self.assertEqual(
            (row["pid"], row["game_pid"], row["process_start_ticks"]), (100, 101, 42)
        )
        self.assertEqual(row["launch_id"], self.game.launch_id)
        self.assertEqual(row["launcher_source_sha256"], "source")

    def test_signal_precedes_diagnostic_output(self):
        def logged(kind, **record):
            self.sup.to_game.assert_called_once_with(self.game, signal.SIGKILL)
            self.assertEqual(kind, "kill")
            self.assertEqual(record["reason"], "quit_timeout")

        self.sup.events.write.side_effect = logged
        self.sup.broadcast.side_effect = (
            lambda _row: self.sup.to_game.assert_called_once_with(
                self.game, signal.SIGKILL
            )
        )
        self.sup.kill_game("quit_timeout", "deadline")

    def test_a_sigterm_first_kill_samples_after_its_trigger(self):
        sampler = diagnostics.ThreadSampler(
            {}, sample=lambda _pid: threads(), stat=lambda _pid: stat()
        )
        sampler.current = self.game
        sampler.latest = (self.game, {"observed_ns": 1})  # from before the trigger
        self.sup.thread_sampler = sampler
        self.sup.close_window = mock.Mock(return_value=False)
        self.sup.continued = mock.Mock()
        self.sup.to_game.side_effect = lambda *_args: self.assertIsNotNone(
            sampler.latest[1].get("threads")
        )
        self.sup.kill_game("tasks_max", "refused", signal.SIGTERM)
        self.sup.to_game.assert_called_once_with(self.game, signal.SIGTERM)
        row = self.sup.events.write.call_args.kwargs["diagnostics"]
        self.assertEqual(row["sample_status"], "ready")
        self.assertLessEqual(row["trigger_ns"], row["observed_ns"])
        self.assertLessEqual(row["completed_ns"], row["signal_ns"])

    def test_snapshot_failure_cannot_prevent_the_deadline_signal(self):
        self.sup.thread_sampler = types.SimpleNamespace(
            snapshot=mock.Mock(side_effect=RuntimeError("broken snapshot"))
        )
        self.sup.kill_game("quit_timeout", "deadline")
        self.sup.to_game.assert_called_once_with(self.game, signal.SIGKILL)
        row = self.sup.events.write.call_args.kwargs["diagnostics"]
        self.assertEqual(row["sample_status"], "observer_failed")
        self.assertEqual(row["sampler_error"], "broken snapshot")
        self.assertEqual(row["launch_id"], self.game.launch_id)

    def test_a_blocked_sampler_cannot_delay_kill_or_sample_a_new_process(self):
        entered, release, killed = (
            threading.Event(),
            threading.Event(),
            threading.Event(),
        )

        def blocked(_pid):
            entered.set()
            release.wait(2)
            return stat()

        sampler = diagnostics.ThreadSampler(
            {}, stat=blocked, sample=lambda _pid: threads()
        )
        sampler.current = self.game
        self.sup.thread_sampler = sampler
        worker = threading.Thread(target=sampler.capture, args=(self.game,))
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            self.sup.to_game.side_effect = lambda *_args: killed.set()
            killer = threading.Thread(
                target=self.sup.kill_game, args=("quit_timeout", "deadline")
            )
            killer.start()
            self.assertTrue(killed.wait(1), "Kill waited for a proc read")
            killer.join(1)
            self.assertFalse(killer.is_alive())
            row = self.sup.events.write.call_args.kwargs["diagnostics"]
            self.assertEqual(row["sample_status"], "unavailable")
            json.dumps(row)
        finally:
            release.set()
            worker.join(2)


if __name__ == "__main__":
    unittest.main()
