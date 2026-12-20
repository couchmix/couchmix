#!/usr/bin/env python3
"""Supervisor resource cleanup, runtime limits, and ordinary command validation."""

import json
import os
from pathlib import Path
import shutil
import signal
import socket
import stat
import struct
import subprocess
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from game_fixture import stage_game
from runner import manifest
from supervisor import couchmix_supervisor as sup_mod


class SupervisorHardeningTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory(prefix="sup-runtime-")
        self.addCleanup(root.cleanup)
        self.tmp = root.name
        self.results = os.path.join(self.tmp, "results")
        self.saves = os.path.join(self.tmp, "saves")
        self.run_dir = os.path.join(self.tmp, "run")
        os.mkdir(self.run_dir)
        self.args = sup_mod.arg_parser().parse_args([
            "--home", self.tmp, "--no-scope", "--focus", "none", "--drm", "",
            "--runtime-dir", self.run_dir, "--socket", os.path.join(self.run_dir, "couchmix.sock"),
        ])
        self.sup = sup_mod.Supervisor(self.args, audio_fader=mock.Mock())
        self.addCleanup(self.sup.events.close)
        self.addCleanup(self.sup.library.close)
        self.addCleanup(os.close, self.sup.wake_r)
        self.addCleanup(os.close, self.sup.wake_w)

    def test_transient_stop_game_scope_timeout_recovers_via_watchdog_backoff(self):
        self.sup.args.scope = True
        g = self.sup.new_game(
            "dev:probe", "dev:probe", "default", "probe",
            os.path.join(self.saves, "default", "dev", "probe"),
            os.path.join(self.tmp, "caches", "default", "dev", "probe"),
        )
        g.proc = types.SimpleNamespace(pid=5001, returncode=0, poll=lambda: 0)
        g.pid = 5001
        g.unit = "couchmix-game-5001-1"
        g.exited.set()
        self.sup.game = g
        self.sup.state = "running"

        attempts = []

        def flaky_stop(game):
            attempts.append(len(attempts) + 1)
            if len(attempts) == 1:
                with self.sup.lock:
                    game.scope_cleanup_error = "Transient timeout stopping scope"
                return False
            with self.sup.lock:
                game.scope_cleanup_error = None
            return True

        with mock.patch.object(self.sup, "stop_game_scope", side_effect=flaky_stop):
            self.sup.finish_game_scope(g, 0)
            # First attempt failed: still running, scheduled for retry.
            self.assertFalse(g.reaped)
            self.assertIs(self.sup.game, g)
            self.assertEqual(self.sup.state, "running")
            self.assertEqual(g.scope_retry_delay, 1.0)

            # Before retry_at, watchdog_tick does not spawn a retry.
            self.sup.watchdog_tick(now=g.scope_retry_at - 0.1)
            self.assertEqual(len(attempts), 1)

            # At/after retry_at, watchdog_tick retries and completes game_ended() exactly once.
            self.sup.watchdog_tick(now=g.scope_retry_at + 0.01)
            deadline = time.monotonic() + 3.0
            while self.sup.game is g and time.monotonic() < deadline:
                time.sleep(0.02)

        self.assertEqual(len(attempts), 2)
        self.assertTrue(g.reaped)
        self.assertIsNone(self.sup.game)
        self.assertEqual(self.sup.state, "idle")

    def _write_fake_proc_stat(self, proc_root, pid, ppid, start_ticks):
        pdir = os.path.join(proc_root, str(pid))
        os.makedirs(pdir, exist_ok=True)
        fields = ["0"] * 22
        fields[0] = "R"
        fields[1] = str(ppid)
        fields[19] = str(start_ticks)
        with open(os.path.join(pdir, "stat"), "w") as f:
            f.write(f"{pid} (proc) " + " ".join(fields) + "\n")

    def test_reap_stale_skips_reused_pids_and_cleans_jail_pid_after_game_exit(self):
        proc_root = os.path.join(self.tmp, "proc")
        os.makedirs(proc_root, exist_ok=True)
        self.sup.proc_root = proc_root

        # Case 1: All three PIDs were reused by unrelated processes (different start_ticks).
        self._write_fake_proc_stat(proc_root, 1111, 1, 999)
        self._write_fake_proc_stat(proc_root, 2222, 1, 999)
        self._write_fake_proc_stat(proc_root, 3333, 1, 999)
        with open(self.sup.pidfile(), "w") as f:
            f.write("1111 - 2222 3333 100 200 300\n")

        with mock.patch("os.kill") as kill_mock, mock.patch("os.killpg") as killpg_mock:
            self.sup.reap_stale()
        kill_mock.assert_not_called()
        killpg_mock.assert_not_called()
        self.assertFalse(os.path.exists(self.sup.pidfile()))

        # Case 2: Matching start_ticks; game_pid exits immediately after SIGTERM (raising
        # ProcessLookupError on to_game(0)), and jail_pid + wrapper pid MUST still get SIGKILL!
        self._write_fake_proc_stat(proc_root, 4100, 1, 100)
        self._write_fake_proc_stat(proc_root, 4200, 4300, 200)
        self._write_fake_proc_stat(proc_root, 4300, 4100, 300)
        with open(self.sup.pidfile(), "w") as f:
            f.write("4100 - 4200 4300 100 200 300\n")

        signals_sent = []

        def fake_kill(pid, sig):
            if sig == 0 and pid == 4200 and (4200, signal.SIGTERM) in signals_sent:
                raise ProcessLookupError
            if sig != 0:
                signals_sent.append((pid, sig))

        with mock.patch("os.kill", side_effect=fake_kill), \
                mock.patch("os.killpg"), \
                mock.patch("time.sleep"):
            self.sup.reap_stale()

        self.assertIn((4200, signal.SIGTERM), signals_sent)
        self.assertIn((4300, signal.SIGKILL), signals_sent)
        self.assertIn((4100, signal.SIGKILL), signals_sent)
        self.assertFalse(os.path.exists(self.sup.pidfile()))

    def test_low_space_on_rapid_exit_records_disk_full_and_preserves_all_saves(self):
        save_dir = os.path.join(self.saves, "default", "dev", "rapid")
        os.makedirs(save_dir, exist_ok=True)
        good_save = os.path.join(save_dir, "slot1.dat")
        with open(good_save, "wb") as f:
            f.write(b"valid-progress")
        g = self.sup.new_game("dev:rapid", "dev:rapid", "default", "rapid", save_dir, None)
        g.saves = sup_mod.SaveWatch(save_dir)
        burst = Path(save_dir, "burst.bin")
        burst.write_bytes(b"x" * 10240)
        g.proc = types.SimpleNamespace(pid=999999, returncode=0, poll=lambda: 0)
        g.pid = 999999
        g.exited.set()
        self.sup.game = g
        with mock.patch("os.statvfs", return_value=mock.Mock(f_bavail=0, f_frsize=4096)):
            self.sup.watch_saves(g)
        self.assertEqual(g.kill_reason, "disk_full")
        self.assertTrue(burst.exists())
        self.assertEqual(Path(good_save).read_bytes(), b"valid-progress")

    def test_unreadable_save_is_repaired_and_cache_cleanup_skips_symlinks(self):
        from runner import saves as runner_saves
        save_dir = os.path.join(self.tmp, "save-locked")
        hidden = os.path.join(save_dir, "hidden")
        os.makedirs(hidden, exist_ok=True)
        outside = os.path.join(self.tmp, "outside-secret")
        os.makedirs(outside, exist_ok=True)
        Path(outside, "keep.txt").write_bytes(b"keep")
        os.chmod(outside, 0o000)

        try:
            Path(hidden, "blob.bin").write_bytes(b"X" * 8192)
            os.symlink(outside, os.path.join(save_dir, "escape"))
            os.chmod(hidden, 0o000)

            g = self.sup.new_game(
                "dev:hide", "dev:hide", "default", "hide", save_dir, None,
            )
            g.saves = sup_mod.SaveWatch(save_dir)
            g.proc = types.SimpleNamespace(pid=999998, returncode=0, poll=lambda: 0)
            g.pid = 999998
            g.exited.set()
            self.sup.game = g

            self.sup.watch_saves(g)
            self.assertIsNone(g.kill_reason)
            self.assertEqual(Path(hidden, "blob.bin").read_bytes(), b"X" * 8192)
            self.assertTrue(os.path.islink(os.path.join(save_dir, "escape")))
            self.assertEqual(stat.S_IMODE(os.stat(outside).st_mode), 0o000)
            os.chmod(outside, 0o700)
            self.assertEqual(Path(outside, "keep.txt").read_bytes(), b"keep")
        finally:
            runner_saves.chmod_dirs_nofollow(save_dir)
            if os.path.lexists(outside):
                os.chmod(outside, 0o700)

        # store.clear_cache also deletes caches containing chmod 000 directories cleanly.
        cache_path = self.sup.library.store.cache_dir("dev:locked-cache")
        nested = os.path.join(cache_path, "sub")
        os.makedirs(nested, exist_ok=True)
        Path(nested, "shader.bin").write_bytes(b"shader")
        os.chmod(nested, 0o000)
        try:
            self.sup.library.clear_cache(cache_path)
            self.assertFalse(os.path.lexists(cache_path))
        finally:
            runner_saves.chmod_dirs_nofollow(cache_path)

    def test_failed_spawn_releases_the_jail_and_separates_dev_and_store_traces(self):
        tree = stage_game(Path(self.tmp, "dev"), "probe")
        for gid, backtraces, override, expected in (
            ("dev:probe", False, [], None),
            ("dev:probe", True, [], "COUCHMIX_DEV_TRACE"),
            ("dev:probe", False, ["COUCHMIX_DEV_TRACE=1"], "COUCHMIX_DEV_TRACE"),
            ("dev:probe", False, ["COUCHMIX_CRASH_TRACE=1"], None),
            ("github:owner/probe/probe", True, ["COUCHMIX_DEV_TRACE=1"], None),
            ("itch:123", True, ["COUCHMIX_DEV_TRACE=1", "COUCHMIX_CRASH_TRACE=1"], "COUCHMIX_CRASH_TRACE"),
        ):
            with self.subTest(gid=gid, backtraces=backtraces, override=override):
                self.sup.args.dev_backtraces = backtraces
                self.sup.args.game_env = override
                game = self.sup.new_game(
                    gid, gid, "default", "probe", str(self.sup.library.store.save_dir(gid)),
                    str(self.sup.library.store.cache_dir(gid)), manifest.load_tree(tree), str(tree),
                )
                jail = mock.Mock(mesa_cache_dir=None, web_cache_dir=None, xdg_cache_dir=None, cache_dirs=())
                jail.build.return_value = (["bwrap"], ())
                with (mock.patch.object(sup_mod.cartjail, "Jail", return_value=jail) as create_jail,
                      mock.patch.object(subprocess, "Popen", side_effect=ValueError("spawn failed")) as spawn):
                    with self.assertRaisesRegex(ValueError, "spawn failed"):
                        self.sup.spawn_game(game)
                env = create_jail.call_args.kwargs["extra_env"]
                for key in ("COUCHMIX_DEV_TRACE", "COUCHMIX_CRASH_TRACE"):
                    self.assertEqual(env.get(key), "1" if expected == key else None)
                self.assertEqual(game.dev_trace, expected == "COUCHMIX_DEV_TRACE")
                self.assertEqual(game.crash_trace, expected == "COUCHMIX_CRASH_TRACE")
                self.assertEqual(spawn.call_args.kwargs["stdin"], subprocess.DEVNULL)
                self.assertIsNone(game.jail)
                jail.close.assert_called_once_with()
                jail.release.assert_called_once_with()

    def test_set_pads_and_pad_lost_validation(self):
        # set_pads validation
        for bad_pads in (
            5,
            None,
            ["pad-a"],
            {"-1": "pad-a"},
            {"abc": "pad-a"},
            {True: "pad-a"},
            {"0": ""},
            {"0": 123},
            {"0": {"key": ""}},
            {"0": {"key": 99}},
            {"0": "pad-a", "00": "pad-b"},
        ):
            with self.subTest(bad_pads=bad_pads):
                r = self.sup.handle(None, {"cmd": "set_pads", "pads": bad_pads})
                self.assertFalse(r["ok"])
                self.assertEqual(r["error"], "bad_pads")

        self.assertTrue(self.sup.handle(None, {"cmd": "set_pads", "pads": {0: "pad-0", "1": "pad-1"}})["ok"])
        self.assertEqual(self.sup.slots, {
            "0": {"key": "pad-0", "connected": True},
            "1": {"key": "pad-1", "connected": True},
        })

        # pad_lost guards
        for bad_msg in (
            {"cmd": "pad_lost"},
            {"cmd": "pad_lost", "key": ""},
            {"cmd": "pad_lost", "key": 123},
            {"cmd": "pad_lost", "slot": -1},
            {"cmd": "pad_lost", "slot": True},
        ):
            r = self.sup.handle(None, bad_msg)
            self.assertFalse(r["ok"])
            self.assertEqual(r["error"], "bad_pad")

        self.assertEqual(self.sup.handle(None, {"cmd": "pad_lost", "key": "pad-0"})["ok"], True)

    def test_sigterm_handler_does_not_raise_systemexit_and_runtime_dir_prefers_run_user(self):
        old_handler = signal.getsignal(signal.SIGTERM)
        try:
            handler = sup_mod.install_sigterm_handler(self.sup)
            # Calling handler directly (including multiple times, e.g. during finally:) never raises!
            handler(signal.SIGTERM, None)
            handler(signal.SIGTERM, None)
            self.assertTrue(self.sup.stopping)
            self.assertEqual(os.read(self.sup.wake_r, 16), b"xx")
        finally:
            signal.signal(signal.SIGTERM, old_handler)

        uid = os.getuid()
        fake_st = os.stat_result((stat.S_IFDIR | 0o700, 1, 1, 1, uid, 0, 0, 0, 0, 0))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("XDG_RUNTIME_DIR", None)
            with mock.patch("os.lstat", return_value=fake_st) as lstat_mock:
                self.assertEqual(sup_mod.default_runtime_dir(), f"/run/user/{uid}")
                lstat_mock.assert_called_once_with(f"/run/user/{uid}")
            with mock.patch("os.lstat", side_effect=FileNotFoundError):
                self.assertEqual(sup_mod.default_runtime_dir(), "/tmp")

    def test_dropped_client_stops_dispatching_buffered_commands(self):
        self.args.hardware_profile = {}
        self.sup.hardware_profile["graphics"] = "gles"
        seen = []

        def ready(msg):
            if msg == "READY=1":
                peer.connect(self.args.socket)
                peer.sendall(b'{"cmd":"first"}\n{"cmd":"second"}\n')

        def handle(client, msg):
            seen.append(msg["cmd"])
            self.sup.drop_client(client)
            self.sup.stopping = True

        with (socket.socket(socket.AF_UNIX) as peer,
              mock.patch.object(sup_mod, "sd_notify", side_effect=ready),
              mock.patch.object(self.sup, "watchdog"),
              mock.patch.object(self.sup, "handle", side_effect=handle)):
            self.sup.serve()
        self.assertEqual(seen, ["first"])

    def test_focus_and_stale_scope_operations_are_bounded(self):
        self.sup.args.focus = "wlrctl"
        self.sup.args.scope = True

        def run(cmd, *, timeout, **kwargs):
            self.assertLess(timeout, 20)
            if cmd[:3] == ["systemctl", "--user", "list-units"]:
                return subprocess.CompletedProcess(cmd, 0, "couchmix-game-1.scope loaded active running\n")
            raise subprocess.TimeoutExpired(cmd, timeout)

        with mock.patch.object(sup_mod.subprocess, "run", side_effect=run):
            self.assertFalse(self.sup.focus("couchmix-game"))
            self.sup.reap_stale()
        self.assertTrue(any(e["kind"] == "reap_stale_failed" for e in self._read_events()))

    def test_serve_binds_socket_mode_0600_and_exits_cleanly_on_stopping(self):
        sock_dir = tempfile.mkdtemp(prefix="sup-sock-", dir="/tmp")
        try:
            self.sup.args.socket = os.path.join(sock_dir, "couchmix.sock")
            ready = threading.Event()
            seen_mode = []

            def on_notify(msg):
                if msg == "READY=1":
                    seen_mode.append(stat.S_IMODE(os.lstat(self.sup.args.socket).st_mode))
                    self.sup.stopping = True
                    self.sup.wake_serve()
                    ready.set()

            with mock.patch.object(sup_mod, "sd_notify", side_effect=on_notify):
                def serve():
                    try:
                        self.sup.serve()
                    finally:
                        self.sup.library.store.close()

                t = threading.Thread(target=serve, daemon=True)
                t.start()
                self.assertTrue(ready.wait(5.0))
                t.join(5.0)
                self.assertFalse(t.is_alive())
            self.assertEqual(seen_mode, [0o600])
        finally:
            shutil.rmtree(sock_dir, ignore_errors=True)

    def _read_events(self):
        self.sup.events.flush()
        path = os.path.join(self.results, "events.jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line) for line in f if line.strip()]

    def _setup_cgroup_game(self, unit="couchmix-game-1-1", pid=4242):
        cg_root = os.path.join(self.tmp, "cgroup")
        cg_dir = os.path.join(cg_root, f"{unit}.scope")
        sup_cg_dir = os.path.join(cg_root, "couchmix-supervisor.service")
        os.makedirs(cg_dir, exist_ok=True)
        os.makedirs(sup_cg_dir, exist_ok=True)
        Path(cg_dir, "cgroup.freeze").write_text("0")
        Path(sup_cg_dir, "cgroup.freeze").write_text("0")

        log_path = os.path.join(self.results, "runs", "001-test.log")
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        g = self.sup.new_game(
            "dev:test", "dev:test", "default", "test",
            os.path.join(self.saves, "default", "game-1"),
            os.path.join(self.tmp, "caches", "game-1"),
        )
        g.log_path = log_path
        g.proc = mock.Mock(pid=pid, returncode=0)
        g.pid = pid
        g.game_pid = pid + 1
        g.unit = unit
        g.started = 90.0
        g.mapped_at = 91.0
        g.front_since = 91.0
        self.sup.game = g
        self.sup.state = "running"

        def fake_cgroup_of(p):
            if p == pid:
                return cg_dir
            if p == os.getpid():
                return sup_cg_dir
            return None

        return g, cg_dir, sup_cg_dir, fake_cgroup_of

    def test_cgroup_freeze_unresponsive_game_mutes_rumble_and_thaws_on_resume_and_kill(self):
        g, cg_dir, _, fake_cgroup_of = self._setup_cgroup_game()
        now = [100.0]
        events_order = []

        def fake_to_game(_g, sig):
            events_order.append(("to_game", sig, Path(cg_dir, "cgroup.freeze").read_text(), g.cgroup_frozen))

        def fake_close_window(_g):
            events_order.append(("close_window", Path(cg_dir, "cgroup.freeze").read_text(), g.cgroup_frozen))
            return False

        with (mock.patch.object(sup_mod.time, "monotonic", side_effect=lambda: now[0]),
              mock.patch.object(self.sup, "cgroup_of", side_effect=fake_cgroup_of),
              mock.patch.object(self.sup, "to_game", side_effect=fake_to_game),
              mock.patch.object(self.sup, "close_window", side_effect=fake_close_window),
              mock.patch.object(self.sup, "mute_rumble", return_value=2) as mute_mock,
              mock.patch.object(self.sup, "focus"),
              mock.patch.object(self.sup, "front")):
            self.assertTrue(self.sup.home()["ok"])
            now[0] = 100.35
            self.sup.watchdog_tick(now=now[0])

            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "1")
            self.assertTrue(g.cgroup_frozen)
            self.assertFalse(g.sigstop_fallback)
            self.assertTrue(g.rumble_muted)
            mute_mock.assert_called_once_with(True)
            fb = [e for e in self._read_events() if e["kind"] == "pause"]
            self.assertEqual(len(fb), 1)
            self.assertEqual((fb[0]["mode"], fb[0]["pads"]), ("cgroup_freeze", 2))

            now[0] = 104.35
            mute_mock.reset_mock()
            self.assertTrue(self.sup.resume()["ok"])
            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "0")
            self.assertFalse(g.cgroup_frozen)
            self.assertFalse(g.rumble_muted)
            mute_mock.assert_called_once_with(False)

            # Freeze again, then quit() -> kill_game(SIGTERM) must thaw BEFORE close_window and to_game.
            now[0] = 110.0
            self.assertTrue(self.sup.home()["ok"])
            now[0] = 110.35
            self.sup.watchdog_tick(now=now[0])
            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "1")

            events_order.clear()
            mute_mock.reset_mock()
            with mock.patch.object(sup_mod, "later"):
                self.assertTrue(self.sup.quit()["ok"])
            self.assertEqual(events_order, [
                ("close_window", "0", False),
                ("to_game", signal.SIGTERM, "0", False),
            ])
            # game_ended() unmutes rumble since game.rumble_muted was still True.
            self.sup.game_ended(g, 0)
            mute_mock.assert_called_once_with(False)
            self.assertFalse(g.rumble_muted)

        # Direct kill_game(SIGKILL) while cgroup_frozen also thaws BEFORE to_game(SIGKILL).
        g2, cg_dir2, _, fake_cgroup_of2 = self._setup_cgroup_game(unit="couchmix-game-1-2", pid=4343)
        kill_order = []
        with (mock.patch.object(sup_mod.time, "monotonic", side_effect=lambda: now[0]),
              mock.patch.object(self.sup, "cgroup_of", side_effect=fake_cgroup_of2),
              mock.patch.object(self.sup, "to_game", side_effect=lambda _g, s: kill_order.append(
                  (s, Path(cg_dir2, "cgroup.freeze").read_text(), g2.cgroup_frozen))),
              mock.patch.object(self.sup, "mute_rumble", return_value=1) as mute_mock2,
              mock.patch.object(self.sup, "focus"),
              mock.patch.object(self.sup, "front")):
            now[0] = 120.0
            self.assertTrue(self.sup.home()["ok"])
            now[0] = 120.35
            self.sup.watchdog_tick(now=now[0])
            self.assertEqual(Path(cg_dir2, "cgroup.freeze").read_text(), "1")
            kill_order.clear()
            with self.sup.lock:
                self.sup.kill_game("oom", "oom", signal.SIGKILL)
            self.assertEqual(kill_order, [(signal.SIGKILL, "0", False)])
            self.sup.game_ended(g2, -signal.SIGKILL)
            mute_mock2.assert_called_with(False)

    def test_cgroup_freeze_safety_guards_and_stop_game_scope_thaw(self):
        g, cg_dir, sup_cg_dir, fake_cgroup_of = self._setup_cgroup_game()
        with mock.patch.object(self.sup, "cgroup_of", side_effect=fake_cgroup_of):
            # 1) Never freeze when game.unit is None (even if game.cgroup points at a cgroup with cgroup.freeze).
            g.unit = None
            g.cgroup = cg_dir
            self.assertFalse(self.sup._freeze_game_cgroup(g))
            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "0")

            # 2) Never freeze supervisor's own cgroup even if game.unit matches its basename!
            g.unit = "couchmix-supervisor.service"
            g.cgroup = sup_cg_dir
            self.assertFalse(self.sup._freeze_game_cgroup(g))
            self.assertEqual(Path(sup_cg_dir, "cgroup.freeze").read_text(), "0")

            # 3) Never freeze if basename does not match unit or unit.scope.
            g.unit = "couchmix-game-9-9"
            g.cgroup = cg_dir
            self.assertFalse(self.sup._freeze_game_cgroup(g))
            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "0")

            # 4) stop_game_scope thaws frozen cgroup before systemctl --user stop, off self.lock.
            g.unit = "couchmix-game-1-1"
            g.cgroup = cg_dir
            Path(cg_dir, "cgroup.freeze").write_text("1")
            g.cgroup_frozen = True
            seen = []

            def fake_subproc(cmd, **kw):
                seen.append((cmd, Path(cg_dir, "cgroup.freeze").read_text(), g.cgroup_frozen))
                if "Result" in cmd:
                    return types.SimpleNamespace(returncode=0, stdout="success\n", stderr="")
                if "LoadState" in cmd:
                    return types.SimpleNamespace(returncode=0, stdout="LoadState=loaded\nActiveState=inactive\nTasksCurrent=0\n", stderr="")
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")

            with mock.patch.object(sup_mod.subprocess, "run", side_effect=fake_subproc):
                self.assertTrue(self.sup.stop_game_scope(g))
            self.assertTrue(seen)
            for cmd, freeze_val, flag in seen:
                self.assertEqual(freeze_val, "0", cmd)
                self.assertFalse(flag, cmd)

            # 5) _thaw_game_cgroup clears cgroup_frozen even when cgroup directory already vanished (OSError).
            shutil.rmtree(cg_dir)
            g.cgroup_frozen = True
            self.assertFalse(self.sup._thaw_game_cgroup(g))
            self.assertFalse(g.cgroup_frozen)

    def test_watchdog_truncates_oversized_run_log(self):
        log_path = os.path.join(self.results, "runs", "001-chatty.log")
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        self.sup.run_log_max = 128 * 1024
        with open(log_path, "wb") as f:
            f.write(b"HEADER:" + b"X" * (256 * 1024))

        g = self.sup.new_game(
            "dev:chatty", "dev:chatty", "default", "chatty",
            os.path.join(self.saves, "default", "dev", "chatty"),
            os.path.join(self.tmp, "caches", "default", "dev", "chatty"),
        )
        g.log_path = log_path
        g.proc = types.SimpleNamespace(pid=5555, returncode=None, poll=lambda: None)
        g.pid = 5555
        g.started = 100.0
        g.mapped_at = 100.5
        self.sup.game = g
        self.sup.state = "running"

        self.sup.watchdog_tick(now=102.0)

        new_size = os.path.getsize(log_path)
        self.assertLess(new_size, 128 * 1024)
        self.assertGreaterEqual(new_size, sup_mod.RUN_LOG_HEAD)
        content = Path(log_path).read_bytes()
        self.assertTrue(content.startswith(b"HEADER:"))
        self.assertIn(b"couchmix-supervisor: log cut back", content)
        cuts = [e for e in self._read_events() if e["kind"] == "run_log_cut"]
        self.assertEqual(len(cuts), 1)
        self.assertEqual(cuts[0]["log"], log_path)

    def test_reap_stale_thaws_frozen_scope_before_stop(self):
        cg_root = os.path.join(self.tmp, "cgroup")
        scope_rel = "/user.slice/couchmix-game-1-1.scope"
        cg_dir = os.path.join(cg_root, "user.slice", "couchmix-game-1-1.scope")
        sup_cg = os.path.join(cg_root, "user.slice", "couchmix-supervisor.service")
        os.makedirs(cg_dir, exist_ok=True)
        os.makedirs(sup_cg, exist_ok=True)
        Path(cg_dir, "cgroup.freeze").write_text("1")

        seen = []

        def fake_run(cmd, **kw):
            if cmd[:3] == ["systemctl", "--user", "list-units"]:
                return types.SimpleNamespace(returncode=0, stdout="couchmix-game-1-1.scope loaded active running\n", stderr="")
            if cmd[:3] == ["systemctl", "--user", "show"]:
                return types.SimpleNamespace(returncode=0, stdout=scope_rel + "\n", stderr="")
            if cmd[:3] == ["systemctl", "--user", "stop"]:
                seen.append((cmd, Path(cg_dir, "cgroup.freeze").read_text()))
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        self.sup.args.scope = True
        orig_thaw = self.sup._thaw_cgroup_path

        def mapped_thaw(cg, unit):
            if cg.startswith("/sys/fs/cgroup/"):
                cg = cg_root + "/" + cg[len("/sys/fs/cgroup/"):]
            return orig_thaw(cg, unit)

        with (mock.patch.object(sup_mod.subprocess, "run", side_effect=fake_run),
              mock.patch.object(self.sup, "cgroup_of", return_value=sup_cg),
              mock.patch.object(self.sup, "_thaw_cgroup_path", side_effect=mapped_thaw)):
            self.sup.reap_stale()
        self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "0")
        self.assertEqual(seen, [(["systemctl", "--user", "stop", "couchmix-game-1-1.scope"], "0")])

    def test_wait_game_recovers_on_proc_wait_error_events_error_and_game_ended_after_reaped(self):
        for scenario in ("proc_wait", "events_write_and_game_ended_after_reaped"):
            with self.subTest(scenario=scenario):
                g = self.sup.new_game(
                    "dev:broken", "dev:broken", "default", "broken",
                    os.path.join(self.saves, "default", "dev", "broken"),
                    os.path.join(self.tmp, "caches", "default", "dev", "broken"),
                )
                g.proc = mock.Mock()
                g.pid = 991234
                g.jail = mock.Mock()
                self.sup.game = g
                self.sup.state = "running"

                if scenario == "proc_wait":
                    g.proc.wait.side_effect = RuntimeError("wait-boom")
                    self.sup.wait_game(g)
                    self.assertTrue(g.exited.is_set())
                    self.assertTrue(g.reaped)
                    self.assertIsNone(self.sup.game)
                    self.assertEqual(self.sup.state, "idle")
                    terms = [e for e in self._read_events() if e["kind"] == "terminated"]
                    self.assertEqual(terms[-1]["detail"], "unknown exit status")
                else:
                    g.proc.wait.return_value = 1

                    def broken_game_ended(game_obj, rc):
                        game_obj.reaped = True
                        raise RuntimeError("boom-inside-game-ended")

                    with (mock.patch.object(self.sup.events, "write", side_effect=RuntimeError("disk-full")),
                          mock.patch.object(self.sup, "game_ended", side_effect=broken_game_ended)):
                        self.sup.wait_game(g)
                    self.assertTrue(g.exited.is_set())
                    self.assertIsNone(self.sup.game)
                    self.assertEqual(self.sup.state, "idle")

    def test_cpu_dma_latency_holds_fd_only_while_game_is_active(self):
        # Exercise CpuDmaLatency against a regular file (checking write payload,
        # O_CLOEXEC, idempotency, release, and graceful no-op when unreadable).
        node = os.path.join(self.tmp, "cpu_dma_latency")
        open(node, "wb").close()
        qos = sup_mod.CpuDmaLatency(path=node, target_us=10)
        self.addCleanup(qos.release)
        self.assertFalse(qos.active)

        qos.set_active(True)
        self.assertTrue(qos.active)
        fd = qos._fd
        self.assertFalse(os.get_inheritable(fd))
        self.assertEqual(Path(node).read_bytes(), struct.pack("i", 10))

        # Second activate is a no-op keeping the same fd.
        qos.set_active(True)
        self.assertEqual(qos._fd, fd)

        qos.set_active(False)
        self.assertFalse(qos.active)
        with self.assertRaises(OSError):
            os.fstat(fd)  # fd really closed

        # Missing or root-only node logs one event via Supervisor and does not spam repeats.
        missing_path = os.path.join(self.tmp, "missing")
        self.sup.cpu_dma_latency = sup_mod.CpuDmaLatency(
            path=missing_path, on_error=self.sup._log_cpu_dma_latency_error
        )
        self.sup.set_state("launching")
        self.sup.set_state("paused")
        self.sup.set_state("running")
        self.sup.set_state("idle")
        self.assertFalse(self.sup.cpu_dma_latency.active)
        unavail = [e for e in self._read_events() if e["kind"] == "cpu_dma_latency_unavailable"]
        self.assertEqual(len(unavail), 1)
        self.assertEqual(unavail[0]["path"], missing_path)
        self.assertIsInstance(unavail[0]["errno"], int)

        # If the node becomes available later and fails again, logging re-arms.
        open(missing_path, "wb").close()
        self.sup.set_state("running")
        self.assertTrue(self.sup.cpu_dma_latency.active)
        self.sup.set_state("idle")
        os.unlink(missing_path)
        self.sup.set_state("running")
        self.sup.set_state("idle")
        unavail = [e for e in self._read_events() if e["kind"] == "cpu_dma_latency_unavailable"]
        self.assertEqual(len(unavail), 2)

        # Supervisor state transitions hold PM QoS only while launching/running,
        # and release it immediately on pause, idle, or game process exit.
        self.sup.cpu_dma_latency = qos
        self.sup.set_state("launching")
        self.assertTrue(qos.active)
        self.sup.set_state("running")
        self.assertTrue(qos.active)
        self.sup.set_state("paused")
        self.assertFalse(qos.active)
        self.sup.set_state("running")
        self.assertTrue(qos.active)

        g = self.sup.new_game(
            "dev:qos", "dev:qos", "default", "qos",
            os.path.join(self.saves, "default", "dev", "qos"),
            os.path.join(self.tmp, "caches", "default", "dev", "qos"),
        )
        g.proc = mock.Mock()
        g.proc.wait.return_value = 0
        g.pid = 991235
        g.jail = mock.Mock()
        self.sup.game = g
        self.sup.wait_game(g)
        self.assertFalse(qos.active)
        self.assertEqual(self.sup.state, "idle")


if __name__ == "__main__":
    unittest.main()
