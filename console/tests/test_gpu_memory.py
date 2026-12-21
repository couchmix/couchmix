#!/usr/bin/env python3
"""Unit tests for MemoryMax scaling, VRAM budget clamping, and oom_score_adj."""

import os
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CONSOLE_DIR = os.path.dirname(TESTS_DIR)
for _d in (TESTS_DIR, CONSOLE_DIR):
    if _d not in sys.path:
        sys.path.insert(0, _d)

from supervisor import couchmix_supervisor as sup_mod  # noqa: E402


class MemoryReserveAndBudgetTests(unittest.TestCase):
    def _meminfo(self, root, mib):
        path = os.path.join(root, f"meminfo-{mib}")
        with open(path, "w") as f:
            f.write(f"MemTotal:       {mib * 1024} kB\nMemAvailable:   1048576 kB\n")
        return path

    def test_memory_reserve_and_auto_scaling(self):
        with tempfile.TemporaryDirectory(prefix="cmx-meminfo-") as d:
            for total in (256, 512, 1024, 1967, 2048, 3788, 4096, 8192, 16384):
                with self.subTest(total=total):
                    self.assertEqual(sup_mod.resolve_memory_max("auto", self._meminfo(d, total)),
                                     max(0, total - 512) << 20)
            self.assertEqual(sup_mod.resolve_memory_max("auto", "/nonexistent/meminfo"), 3584 << 20)
            # Explicit overrides bypass auto scaling.
            self.assertEqual(sup_mod.resolve_memory_max("1G", self._meminfo(d, 1967)), 1 << 30)

    def test_resolve_vram_budget(self):
        # Auto follows the enforced scope budget.
        self.assertEqual(sup_mod.resolve_vram_budget("auto", 1199 << 20), (1199 << 20) // 2)
        self.assertEqual(sup_mod.resolve_vram_budget("AUTO", 1200 << 20), 600 << 20)
        self.assertEqual(sup_mod.resolve_vram_budget("auto", 15872 << 20), 7936 << 20)
        # 0 or negative disables clamping
        self.assertEqual(sup_mod.resolve_vram_budget("0", 1199 << 20), 0)
        self.assertEqual(sup_mod.resolve_vram_budget(0, 1199 << 20), 0)
        self.assertEqual(sup_mod.resolve_vram_budget("-64", 1199 << 20), 0)
        self.assertEqual(sup_mod.resolve_vram_budget(-1, 1199 << 20), 0)
        # Explicit byte specs
        self.assertEqual(sup_mod.resolve_vram_budget("512M", 1199 << 20), 512 << 20)
        self.assertEqual(sup_mod.resolve_vram_budget("1G", 1199 << 20), 1 << 30)
        self.assertEqual(sup_mod.resolve_vram_budget("268435456", 1199 << 20), 268435456)

    def test_cli_flags_defaults_and_overrides(self):
        args = sup_mod.arg_parser().parse_args([])
        self.assertEqual(args.vram_budget, "auto")
        self.assertEqual(args.oom_score_adj, 300)

        custom = sup_mod.arg_parser().parse_args([
            "--vram-budget", "0",
            "--oom-score-adj", "0",
        ])
        self.assertEqual(custom.vram_budget, "0")
        self.assertEqual(custom.oom_score_adj, 0)


class OomScoreAdjTests(unittest.TestCase):
    def test_set_oom_score_adj_writes_proc_and_ignores_missing(self):
        with tempfile.TemporaryDirectory(prefix="cmx-proc-oom-") as proc_root:
            pid_dir = os.path.join(proc_root, "4242")
            os.makedirs(pid_dir)
            self.assertTrue(sup_mod.set_oom_score_adj(4242, 300, proc_root=proc_root))
            with open(os.path.join(pid_dir, "oom_score_adj")) as f:
                self.assertEqual(f.read(), "300\n")

            self.assertTrue(sup_mod.set_oom_score_adj(4242, 500, proc_root=proc_root))
            with open(os.path.join(pid_dir, "oom_score_adj")) as f:
                self.assertEqual(f.read(), "500\n")

            # Missing /proc or exited process returns False silently.
            self.assertFalse(sup_mod.set_oom_score_adj(999999, 300, proc_root="/nonexistent/proc/root"))
            self.assertFalse(sup_mod.set_oom_score_adj(None, 300, proc_root=proc_root))
            self.assertFalse(sup_mod.set_oom_score_adj(0, 300, proc_root=proc_root))


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="cmx-gpu-mem-")
        self.root = self.tmp.name
        self.proc_root = os.path.join(self.root, "proc")
        self.cgroup_dir = os.path.join(self.root, "cgroup")
        for sub in ("carts", "results", "library", "downloads", "saves", "runtime", "proc", "cgroup"):
            os.makedirs(os.path.join(self.root, sub), exist_ok=True)
        self.pipes = []
        self.sups = []

    def tearDown(self):
        for sup in self.sups:
            try:
                sup.library.close()
            except Exception:
                pass
            try:
                sup.events.close(timeout=2.0)
            except Exception:
                pass
            for fd in (getattr(sup, "wake_r", None), getattr(sup, "wake_w", None)):
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
        for fd in self.pipes:
            try:
                os.close(fd)
            except OSError:
                pass
        self.tmp.cleanup()

    def make_supervisor(self, extra_args=()):
        base = [
            "--socket", os.path.join(self.root, "runtime", "couchmix.sock"),
            "--runtime-dir", os.path.join(self.root, "runtime"),
            "--home", self.root,
            "--results", os.path.join(self.root, "results"),
            "--focus", "none",
            "--no-scope",
            "--drm", "",
            "--memory-max", "1024M",
        ]
        args = sup_mod.arg_parser().parse_args(base + list(extra_args))
        sup = sup_mod.Supervisor(args, audio_fader=mock.Mock())
        sup.proc_root = self.proc_root
        self.sups.append(sup)
        return sup

    def test_probe_failure_and_recovery(self):
        sup = self.make_supervisor()
        for failure in (subprocess.TimeoutExpired("probe", 5), subprocess.CalledProcessError(-11, "probe")):
            with mock.patch.object(sup_mod.subprocess, "run", side_effect=failure):
                self.assertIsNone(sup.probe_hardware())
                compat = sup_mod.hardware.evaluate({"graphics": {"gles": "3.0"}}, sup.hardware_profile)
                self.assertEqual(compat["status"], "compatible")
        recovered = dict(sup.hardware_profile, graphics={"gles": "3.1"})
        with mock.patch.object(sup.probe_stop, "wait", return_value=False), \
             mock.patch.object(sup, "probe_hardware", return_value=recovered), \
             mock.patch.object(sup, "broadcast") as broadcast:
            sup.retry_hardware_probe()
            broadcast.assert_called_once_with({"event": "hardware_changed", "hardware": recovered})
            self.assertEqual(sup.hardware_profile, recovered)

    def test_spawn_game_passes_vram_budget_respects_game_env_and_sets_oom_score_adj(self):
        # Create fake proc entries for wrapper pid 7100, jail reaper child_pid 7101, and game_pid 7102
        for pid in (7100, 7101, 7102):
            os.makedirs(os.path.join(self.proc_root, str(pid)), exist_ok=True)

        def run_spawn(extra_args):
            sup = self.make_supervisor(extra_args)
            captured_jail_kwargs = {}

            class FakeJail:
                proxy = None
                child_pid = 7101
                mesa_cache_dir = None
                shader_cache_dir = None
                web_cache_dir = None
                xdg_cache_dir = None
                cache_dirs = ()

                def __init__(self, *args, **kwargs):
                    captured_jail_kwargs.update(kwargs)

                def build(self):
                    return (["true"], ())

                def close(self):
                    pass

                def release(self):
                    pass

                def game_pid(self, timeout=10.0):
                    return 7102

            fake_proc = types.SimpleNamespace(pid=7100, poll=lambda: 0, wait=lambda *a, **k: 0, returncode=0)
            man = types.SimpleNamespace(exec=["/cart/bin"])
            g = sup.new_game(
                key="vkcart.cmx",
                gid=None,
                profile="default",
                label="vkcart",
                save_dir=os.path.join(self.root, "saves", "default", "dev-vkcart"),
                cache_dir=os.path.join(self.root, "saves", "cache"),
                man=man,
                tree=os.path.join(self.root, "carts"),
            )
            sup.game = g
            with mock.patch.object(sup_mod.cartjail, "Jail", FakeJail), \
                 mock.patch.object(sup_mod.subprocess, "Popen", return_value=fake_proc), \
                 mock.patch.object(sup_mod.threading, "Thread", return_value=mock.Mock()):
                res = sup.spawn_game(g)
                self.assertTrue(res["ok"])
                sup.find_game(g)
            return sup, captured_jail_kwargs

        # 1. Default --vram-budget auto with --memory-max 1024M -> 512 MiB, hardware_snapshot, and oom_score_adj=300
        _, jkw = run_spawn(["--hardware-profile",
                            '{"arch":"arm64","memory_total_mb":4096,"graphics":{"gles":"3.1"},"gpu_tier":4,"cpu_tier":3,"details":{"cpu_cores":8,"max_texture_size":16384}}'])
        extra_env = jkw["extra_env"]
        snap = jkw["hardware_snapshot"]
        self.assertEqual(extra_env["COUCHMIX_MEMORY_MAX"], str(1024 << 20))
        self.assertEqual(extra_env["COUCHMIX_GPU_TIER"], "4")
        self.assertEqual(extra_env["COUCHMIX_CPU_TIER"], "3")
        self.assertEqual(extra_env["COUCHMIX_HARDWARE_MODE"], "default")
        self.assertNotIn("COUCHMIX_HARDWARE_TIER", extra_env)
        self.assertEqual(extra_env["COUCHMIX_PREFERRED_GRAPHICS"], "gles")
        self.assertEqual(extra_env["COUCHMIX_VRAM_BUDGET"], str(512 << 20))
        self.assertEqual(snap, {
            "version": 1,
            "gpu_tier": 4,
            "cpu_tier": 3,
            "memory": {"total_mb": 4096, "game_max_mb": 1024, "vram_budget_mb": 512},
            "cpu": {"arch": "arm64", "cores": 8},
            "graphics": {"preferred": "gles", "apis": {"gles": "3.1"}, "max_texture_size": 16384},
            "form_factor": "tv",
            "mode": "default",
        })
        for pid in (7100, 7101, 7102):
            with open(os.path.join(self.proc_root, str(pid), "oom_score_adj")) as f:
                self.assertEqual(f.read(), "300\n")

        # 1b. Uncalibrated profile (None tiers) still exports tier 1 fallback env vars & snapshot.
        _, uncal_kw = run_spawn(["--hardware-profile",
                                 '{"graphics":{"gles":"3.1"},"gpu_tier":null,"cpu_tier":null,"bench_needed":true}'])
        uncal_env = uncal_kw["extra_env"]
        self.assertEqual(uncal_env["COUCHMIX_GPU_TIER"], "1")
        self.assertEqual(uncal_env["COUCHMIX_CPU_TIER"], "1")
        self.assertEqual((uncal_kw["hardware_snapshot"]["gpu_tier"], uncal_kw["hardware_snapshot"]["cpu_tier"]), (1, 1))

        # 1c. Docked vs undocked handheld resolves form_factor hermetically (no WAYLAND_DISPLAY)
        # and start_when_ready() resolves game.form_factor off self.lock.
        drm_dir = os.path.join(self.root, "drm-handheld")
        os.makedirs(os.path.join(drm_dir, "card0-DSI-1"))
        os.makedirs(os.path.join(drm_dir, "card0-DP-1"))
        with open(os.path.join(drm_dir, "card0-DSI-1", "status"), "w") as f:
            f.write("connected\n")
        with open(os.path.join(drm_dir, "card0-DSI-1", "enabled"), "w") as f:
            f.write("enabled\n")
        with open(os.path.join(drm_dir, "card0-DP-1", "status"), "w") as f:
            f.write("disconnected\n")
        with open(os.path.join(drm_dir, "card0-DP-1", "enabled"), "w") as f:
            f.write("disabled\n")
        handheld_profile = sup_mod.device_profile.profile_for("odin2portal")
        clean_env = {k: v for k, v in os.environ.items() if k != "WAYLAND_DISPLAY"}
        with mock.patch.dict(os.environ, clean_env, clear=True), \
             mock.patch.object(sup_mod.device_profile, "load_profile", return_value=handheld_profile):
            _, undocked_kw = run_spawn(["--drm", drm_dir])
            self.assertEqual(undocked_kw["hardware_snapshot"]["form_factor"], "handheld")
            with open(os.path.join(drm_dir, "card0-DP-1", "status"), "w") as f:
                f.write("connected\n")
            with open(os.path.join(drm_dir, "card0-DP-1", "enabled"), "w") as f:
                f.write("enabled\n")
            with open(os.path.join(drm_dir, "card0-DSI-1", "enabled"), "w") as f:
                f.write("disabled\n")
            _, docked_kw = run_spawn(["--drm", drm_dir])
            self.assertEqual(docked_kw["hardware_snapshot"]["form_factor"], "tv")

            # Verify start_when_ready resolves game.form_factor before calling start_game().
            sup_swr = self.make_supervisor(["--drm", drm_dir, "--hardware-profile",
                                            '{"graphics":{"gles":"3.1"},"gpu_tier":3,"cpu_tier":2}'])
            game_dir = os.path.join(self.root, "swr-game")
            os.makedirs(game_dir, exist_ok=True)
            exe = os.path.join(game_dir, "play")
            with open(exe, "w") as f:
                f.write("#!/bin/sh\nexit 0\n")
            os.chmod(exe, 0o755)
            with open(os.path.join(game_dir, "couchmix.json"), "w") as f:
                f.write('{"games":{"swr":{"exec":["play"]}}}')
            g_swr = sup_swr.new_game(key="dev:swr", gid="dev:swr", profile="default", label="swr",
                                     save_dir=os.path.join(self.root, "saves", "swr"),
                                     cache_dir=os.path.join(self.root, "saves", "cache"),
                                     tree=game_dir)
            g_swr.pads_due = 0.0
            g_swr.go.set()
            sup_swr.game = g_swr
            observed = {}
            def fake_start_game(game):
                observed["form_factor"] = game.form_factor
                return {"ok": True}
            with mock.patch.object(sup_swr, "start_game", side_effect=fake_start_game):
                sup_swr.start_when_ready(g_swr, None, "swr")
            self.assertEqual(observed["form_factor"], "tv")

        # 2. --game-env overrides stay consistent between extra_env and hardware.json
        override_sup, override_kw = run_spawn([
            "--game-env", "COUCHMIX_VRAM_BUDGET=134217728",
            "--game-env", "COUCHMIX_GPU_TIER=2",
            "--game-env", "COUCHMIX_CPU_TIER=1",
            "--game-env", "COUCHMIX_PREFERRED_GRAPHICS=vulkan",
            "--game-env", "COUCHMIX_MEMORY_MAX=536870912",
            "--game-env", "COUCHMIX_HARDWARE_MODE=performance",
        ])
        self.assertTrue(override_sup.game.effective_performance_mode)
        self.assertEqual(override_kw["extra_env"]["COUCHMIX_VRAM_BUDGET"], "134217728")
        self.assertEqual(override_kw["extra_env"]["COUCHMIX_GPU_TIER"], "2")
        self.assertEqual(override_kw["extra_env"]["COUCHMIX_CPU_TIER"], "1")
        self.assertEqual(override_kw["extra_env"]["COUCHMIX_PREFERRED_GRAPHICS"], "vulkan")
        self.assertEqual(override_kw["extra_env"]["COUCHMIX_MEMORY_MAX"], "536870912")
        self.assertEqual(override_kw["extra_env"]["COUCHMIX_HARDWARE_MODE"], "performance")
        self.assertEqual(override_kw["hardware_snapshot"]["gpu_tier"], 2)
        self.assertEqual(override_kw["hardware_snapshot"]["cpu_tier"], 1)
        self.assertEqual(override_kw["hardware_snapshot"]["graphics"]["preferred"], "vulkan")
        self.assertEqual(override_kw["hardware_snapshot"]["memory"]["game_max_mb"], 512)
        self.assertEqual(override_kw["hardware_snapshot"]["memory"]["vram_budget_mb"], 128)
        self.assertEqual(override_kw["hardware_snapshot"]["mode"], "performance")
        self.assertEqual(override_kw["cap_height"], 720)
        self.assertIsNone(jkw["cap_height"])

        # Non-integer COUCHMIX_VRAM_BUDGET falls back consistently in both env and snapshot.
        _, bad_vram_kw = run_spawn(["--game-env", "COUCHMIX_VRAM_BUDGET=notanint"])
        self.assertEqual(bad_vram_kw["extra_env"]["COUCHMIX_VRAM_BUDGET"], str(512 << 20))
        self.assertEqual(bad_vram_kw["hardware_snapshot"]["memory"]["vram_budget_mb"], 512)

        # 3. --vram-budget 0 and --oom-score-adj 0 omit COUCHMIX_VRAM_BUDGET (even if host env had it)
        for pid in (7100, 7101, 7102):
            os.remove(os.path.join(self.proc_root, str(pid), "oom_score_adj"))
        with mock.patch.dict(os.environ, {"COUCHMIX_VRAM_BUDGET": "999999999"}):
            _, off_kw = run_spawn(["--vram-budget", "0", "--oom-score-adj", "0"])
        self.assertNotIn("COUCHMIX_VRAM_BUDGET", off_kw["extra_env"])
        self.assertNotIn("COUCHMIX_VRAM_BUDGET", off_kw["environ"])
        self.assertIsNone(off_kw["hardware_snapshot"]["memory"]["vram_budget_mb"])
        for pid in (7100, 7101, 7102):
            self.assertFalse(os.path.exists(os.path.join(self.proc_root, str(pid), "oom_score_adj")))

    def test_amdgpu_resident_memory_per_device_and_client(self):
        for pid, fd, pci, client, values in (
                (7202, 3, "0000:02:00.0", 1, "drm-resident-vram: 60 MiB\ndrm-memory-vram: 60 MiB\ndrm-resident-gtt: 8 MiB\ndrm-shared-gtt: 1 MiB"),
                (7203, 4, "0000:02:00.0", 1, "drm-resident-vram: 60 MiB\ndrm-memory-gtt: 7 MiB"),
                (7203, 5, "0000:03:00.0", 1, "drm-memory-vram: 2048 KiB\ndrm-resident-gtt: 0 KiB\ndrm-memory-gtt: 99 MiB"),
                (7203, 6, "0000:02:00.0", 2, "drm-resident-vram: 12 bad-units")):
            directory = os.path.join(self.proc_root, str(pid), "fdinfo")
            os.makedirs(directory, exist_ok=True)
            with open(os.path.join(directory, str(fd)), "w") as f:
                f.write(f"drm-driver: amdgpu\ndrm-client-id: {client}\ndrm-pdev: {pci}\n{values}\n")
        with open(os.path.join(self.cgroup_dir, "cgroup.procs"), "w") as f:
            f.write("7202\n7203\n")
        mode = sup_mod.device_profile.profile_for("x86_64")["gpu"]["memory_accounting"]
        self.assertEqual(sup_mod.drm_driver_bytes(7202, mode, self.proc_root, self.cgroup_dir), 69 << 20)
        self.assertEqual(sup_mod.drm_driver_bytes(7202, "panthor-fdinfo", self.proc_root), 0)
        self.check_watchdog("x86_64", scope_mib=970, driver_mib=69)

    def test_panthor_driver_memory_outside_the_scope_counts_once(self):
        # Two dup()'d fds of one GPU context and a second context: 100 + 40 MiB.
        fdinfo = os.path.join(self.proc_root, "7202", "fdinfo")
        os.makedirs(fdinfo)
        for fd, client, size in (("10", 1, "100 MiB"), ("11", 1, "100 MiB"), ("12", 2, "40960 KiB"), ("3", None, None)):
            with open(os.path.join(fdinfo, fd), "w") as f:
                f.write("pos:\t0\nflags:\t02\n")
                if client:
                    f.write(f"drm-driver:\tpanthor\ndrm-client-id:\t{client}\n"
                            f"drm-resident-memory:\t400 MiB\npanthor-resident-memory:\t{size}\n")
        self.assertEqual(sup_mod.drm_driver_bytes(7202, "panthor-fdinfo", self.proc_root), 140 << 20)
        self.assertEqual(sup_mod.drm_driver_bytes(7203, "panthor-fdinfo", self.proc_root), 0)
        self.check_watchdog("rock5c", scope_mib=900, driver_mib=140)

    def test_msm_memory_stays_in_cgroup_without_double_counting(self):
        fdinfo = os.path.join(self.proc_root, "7202", "fdinfo")
        os.makedirs(fdinfo)
        with open(os.path.join(fdinfo, "10"), "w") as f:
            f.write("drm-driver:\tmsm\ndrm-client-id:\t5\ndrm-resident-memory:\t140 MiB\ndrm-shared-memory:\t20 MiB\n")
        mode = sup_mod.device_profile.profile_for("odin2portal")["gpu"]["memory_accounting"]
        self.assertEqual(mode, "cgroup")
        self.assertEqual(sup_mod.drm_driver_bytes(7202, mode, self.proc_root), 0)
        self.assertEqual(sup_mod.drm_driver_bytes(7202, "drm-fdinfo", self.proc_root), 0)
        sup = self.make_supervisor()
        sup.device = sup_mod.device_profile.profile_for("odin2portal")
        sup.killed = None
        sup.kill_game = lambda reason, detail: setattr(sup, "killed", (reason, detail))
        g = types.SimpleNamespace(unit="couchmix-game-1.scope", game_pid=7202, gpu_check_at=0.0, cgroup=self.cgroup_dir,
                                  preparing=False, proc=object(), exited=threading.Event(), network_starting=False,
                                  kill_by=None, kill_reason=None, front_since=None, tasks_refused=0, pending=False, oom_kills=0, oom_base=0)
        sup.game = g
        sup.read_oom_kills = sup.read_mem_peak = sup.read_tasks = lambda game: None
        with open(os.path.join(self.cgroup_dir, "memory.current"), "w") as f:
            f.write(f"{950 << 20}\n")
        with mock.patch.object(sup_mod, "drm_driver_bytes") as read_fdinfo:
            sup.watchdog_tick(now=10.0)
            read_fdinfo.assert_not_called()
        self.assertIsNone(sup.killed)

    def check_watchdog(self, board, scope_mib, driver_mib):
        sup = self.make_supervisor()
        sup.device = sup_mod.device_profile.profile_for(board)
        sup.kill_game = lambda reason, detail: setattr(sup, "killed", (reason, detail))
        g = types.SimpleNamespace(unit="couchmix-game-1.scope", game_pid=7202, gpu_check_at=0.0, cgroup=self.cgroup_dir,
                                  preparing=False, proc=object(), exited=threading.Event(), network_starting=False,
                                  kill_by=None, kill_reason=None, front_since=None, tasks_refused=0, pending=False, oom_kills=0, oom_base=0)
        sup.game = g
        sup.read_oom_kills = sup.read_mem_peak = sup.read_tasks = lambda game: None
        with open(os.path.join(self.cgroup_dir, "memory.current"), "w") as f:
            f.write(f"{scope_mib << 20}\n")
        with mock.patch.object(sup, "device", sup_mod.device_profile.profile_for("pi5")), \
             mock.patch.object(sup_mod, "drm_driver_bytes") as read_fdinfo:
            sup.watchdog_tick(now=9.0)
            read_fdinfo.assert_not_called()
        sup.watchdog_tick(now=10.0)
        self.assertEqual(sup.killed, ("oom", f"{scope_mib + driver_mib} MiB with {driver_mib} MiB of GPU "
                                            "driver memory outside the scope, over MemoryMax=1024 MiB"))

    def test_hardware_override_rejects_legacy_tier_and_accepts_gpu_cpu_tiers(self):
        with self.assertRaises(sup_mod.argparse.ArgumentTypeError):
            sup_mod.hardware_override('{"graphics":{"gles":"3.1"},"tier":"high"}')
        parsed = sup_mod.hardware_override('{"graphics":{"gles":"3.1"},"gpu_tier":3,"cpu_tier":2,"bench_needed":false}')
        self.assertEqual((parsed["gpu_tier"], parsed["cpu_tier"], parsed["bench_needed"]), (3, 2, False))

    def test_run_hardware_bench_clean_and_degraded_accept_flow(self):
        sup = self.make_supervisor(["--hardware-profile",
                                    '{"graphics":{"gles":"3.1"},"gpu_tier":null,"cpu_tier":null,"bench_needed":true}'])
        broadcasts = []
        sup.broadcast = lambda msg: broadcasts.append(msg)

        # 1. Clean run updates profile and broadcasts hardware_changed + done.
        clean_res = {
            "ok": True, "saved": True, "gpu_tier": 3, "cpu_tier": 2,
            "throttled": False, "degraded": False, "fingerprint": "abc123",
            "throttle_reasons": [], "unstable_reasons": [],
        }
        with mock.patch.object(sup, "run_hardware_bench_process", return_value=clean_res):
            sup.bench_running = True
            sup._run_hardware_bench_worker()
        self.assertFalse(sup.bench_running)
        self.assertEqual((sup.hardware_profile["gpu_tier"], sup.hardware_profile["cpu_tier"]), (3, 2))
        self.assertFalse(sup.hardware_profile["bench_needed"])
        events = [m["event"] for m in broadcasts]
        self.assertEqual(events, ["hardware_changed", "hardware_bench"])
        self.assertEqual(broadcasts[-1]["state"], "done")

        # 2. Degraded/throttled run emits warning and holds pending until accept_hardware_bench.
        broadcasts.clear()
        warn_res = {
            "ok": True, "saved": False, "bench_version": 1, "fingerprint": "abc123",
            "gpu_tier": 2, "cpu_tier": 1, "stable": True, "unstable_reasons": [],
            "throttled": True, "throttle_reasons": ["under-voltage"], "degraded": True,
        }
        with mock.patch.object(sup, "run_hardware_bench_process", return_value=warn_res):
            sup.bench_running = True
            sup._run_hardware_bench_worker()
        self.assertEqual(broadcasts[-1]["event"], "hardware_bench")
        self.assertEqual(broadcasts[-1]["state"], "warning")
        # Previous tiers unchanged until user explicitly accepts.
        self.assertEqual(sup.hardware_profile["gpu_tier"], 3)

        broadcasts.clear()
        accepted = sup.handle(None, {"cmd": "accept_hardware_bench"})
        self.assertTrue(accepted["ok"])
        self.assertEqual((sup.hardware_profile["gpu_tier"], sup.hardware_profile["cpu_tier"]), (2, 1))
        self.assertTrue(sup.hardware_profile["bench_throttled"])
        self.assertTrue(os.path.isfile(sup_mod.hardware.bench_cache_path(sup.args.home)))
        self.assertEqual([m["event"] for m in broadcasts], ["hardware_changed", "hardware_bench"])

        # 3. Refused while a game is running, and launch() refused while bench is running.
        sup.game = object()
        busy = sup.handle(None, {"cmd": "run_hardware_bench"})
        self.assertFalse(busy["ok"])
        self.assertEqual(busy["error"], "busy")
        sup.game = None

        sup.bench_running = True
        blocked = sup.launch("dev:demo")
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["error"], "busy")
        sup.bench_running = False

        # 4. Cache write failure still applies measured tiers and reports save_error.
        broadcasts.clear()
        save_err_res = {
            "ok": True, "saved": False, "save_error": "disk full",
            "gpu_tier": 4, "cpu_tier": 3, "throttled": False, "degraded": False,
            "fingerprint": "abc123", "throttle_reasons": [], "unstable_reasons": [],
        }
        with mock.patch.object(sup, "run_hardware_bench_process", return_value=save_err_res):
            sup.bench_running = True
            sup._run_hardware_bench_worker()
        self.assertEqual((sup.hardware_profile["gpu_tier"], sup.hardware_profile["cpu_tier"]), (4, 3))
        self.assertEqual(broadcasts[-1]["state"], "done")
        self.assertEqual(broadcasts[-1]["save_error"], "disk full")

        # 5. Skip fallback persists fallback cache record with unmeasured (None)
        # tiers so future boots don't nag and Phase 2 emits no false tier warnings.
        cache_file = sup_mod.hardware.bench_cache_path(sup.args.home)
        if os.path.exists(cache_file):
            os.remove(cache_file)
        sup.hardware_profile["gpu_tier"] = None
        sup.hardware_profile["cpu_tier"] = None
        sup.hardware_profile["bench_needed"] = True
        sup.hardware_profile["bench_fingerprint"] = "fp-fallback-1"
        skipped = sup.handle(None, {"cmd": "accept_hardware_bench", "fallback": True})
        self.assertTrue(skipped["ok"] and skipped["saved"])
        self.assertEqual((sup.hardware_profile["gpu_tier"], sup.hardware_profile["cpu_tier"]), (None, None))
        self.assertFalse(sup.hardware_profile["bench_needed"])
        self.assertTrue(sup.hardware_profile["bench_fallback"])
        self.assertEqual(
            sup_mod.hardware.evaluate({"gpu_tier": {"min": 3}}, sup.hardware_profile)["status"],
            "compatible",
        )
        loaded = sup_mod.hardware.load_bench_cache(cache_file, "fp-fallback-1")
        self.assertIsNotNone(loaded)
        self.assertTrue(loaded["fallback"])
        self.assertEqual((loaded["gpu_tier"], loaded["cpu_tier"]), (None, None))

    def test_dev_hardware_overrides_validation_spawn_and_playtest_summary(self):
        sup = self.make_supervisor([
            "--scope",
            "--memory-max", "2048M",
            "--hardware-profile",
            '{"arch":"arm64","memory_total_mb":4096,"graphics":{"gles":"3.1","vulkan":"1.2"},"gpu_tier":4,"cpu_tier":3}',
        ])
        self.assertTrue(sup.handle(None, {"cmd": "status"})["dev_hardware_overrides"])

        # Non-dev games cannot use dev_hardware overrides.
        refused_gh = sup.launch("github:alice/repo/game", dev_hardware={"gpu_tier": 1})
        self.assertFalse(refused_gh["ok"])
        self.assertEqual(refused_gh["error"], "bad_request")

        # Over-limit memory_max, bad tiers, and unknown keys are refused.
        for bad in (
            {"memory_max": 4096 << 20},
            {"memory_max": 512 << 10},
            {"gpu_tier": 0},
            {"cpu_tier": 11},
            {"tier": "high"},
            {},
        ):
            with self.subTest(bad=bad):
                res = sup.launch("dev:demo", dev_hardware=bad)
                self.assertFalse(res["ok"])
                self.assertEqual(res["error"], "bad_request")

        # Valid overrides apply to MemoryMax, COUCHMIX_VRAM_BUDGET, env, and hardware.json
        # without mutating sup.hardware_profile.
        captured_jail = {}
        captured_cmd = []

        class FakeJail:
            def __init__(self, *args, **kwargs):
                captured_jail.update(kwargs)
                self.proxy = None
                self.child_pid = 7101
                self.mesa_cache_dir = None
                self.shader_cache_dir = None
                self.web_cache_dir = None
                self.xdg_cache_dir = None
                self.cache_dirs = ()

            def build(self):
                return ["/bin/true"], []

            def close(self):
                pass

            def release(self):
                pass

        fake_proc = types.SimpleNamespace(pid=7100, poll=lambda: 0, wait=lambda *a, **k: 0, returncode=0)
        g = sup.new_game(
            key="dev:demo", gid="dev:demo", profile="default", label="dev-demo",
            save_dir=os.path.join(self.root, "saves", "default", "dev-demo"),
            cache_dir=os.path.join(self.root, "saves", "cache"),
            man=types.SimpleNamespace(exec=["/cart/bin"], arch="arm64", static_elf=False),
            tree=os.path.join(self.root, "carts"),
        )
        g.dev_hardware = {"gpu_tier": 1, "cpu_tier": 1, "memory_max": 1024 << 20}
        sup.game = g
        orig_profile = dict(sup.hardware_profile)

        def fake_popen(cmd, **kwargs):
            captured_cmd.extend(cmd)
            return fake_proc

        with mock.patch.object(sup_mod.cartjail, "Jail", FakeJail), \
             mock.patch.object(sup_mod.subprocess, "Popen", side_effect=fake_popen), \
             mock.patch.object(sup_mod.threading, "Thread", return_value=mock.Mock()):
            res = sup.spawn_game(g)
            self.assertTrue(res["ok"])

        # systemd-run scope gets the overridden 1024 MiB MemoryMax.
        self.assertIn(f"MemoryMax={1024 << 20}", captured_cmd)
        # Snapshot and env reflect the overrides, with VRAM budget scaled to 512 MiB.
        self.assertEqual(captured_jail["extra_env"]["COUCHMIX_GPU_TIER"], "1")
        self.assertEqual(captured_jail["extra_env"]["COUCHMIX_CPU_TIER"], "1")
        self.assertEqual(captured_jail["extra_env"]["COUCHMIX_MEMORY_MAX"], str(1024 << 20))
        self.assertEqual(captured_jail["extra_env"]["COUCHMIX_VRAM_BUDGET"], str(512 << 20))
        snap = captured_jail["hardware_snapshot"]
        self.assertEqual((snap["gpu_tier"], snap["cpu_tier"]), (1, 1))
        self.assertEqual(snap["memory"]["game_max_mb"], 1024)
        self.assertEqual(snap["memory"]["vram_budget_mb"], 512)
        # Console's persisted hardware_profile is never mutated.
        self.assertEqual(sup.hardware_profile, orig_profile)

        # detect_game_graphics prefers Vulkan ICD / layer > GLES > GL > None.
        maps_dir = os.path.join(self.proc_root, "7300")
        os.makedirs(maps_dir, exist_ok=True)
        maps_file = os.path.join(maps_dir, "maps")
        with open(maps_file, "w") as f:
            f.write("7f00-7f01 r-xp 000 00:00 1 /usr/lib/libGLESv2.so.2\n"
                    "7f02-7f03 r-xp 000 00:00 2 /usr/lib/libvulkan_panfrost.so\n")
        self.assertEqual(sup_mod.detect_game_graphics(7300, self.proc_root), "vulkan")
        with open(maps_file, "w") as f:
            f.write("7f00-7f01 r-xp 000 00:00 1 /usr/lib/libGL.so.1\n"
                    "7f02-7f03 r-xp 000 00:00 2 /usr/lib/libGLESv2.so.2\n")
        self.assertEqual(sup_mod.detect_game_graphics(7300, self.proc_root), "gles")
        with open(maps_file, "w") as f:
            f.write("7f00-7f01 r-xp 000 00:00 1 /usr/lib/libGL.so.1\n")
        self.assertEqual(sup_mod.detect_game_graphics(7300, self.proc_root), "gl")
        with open(maps_file, "w") as f:
            f.write("7f00-7f01 r-xp 000 00:00 1 /usr/lib/libOpenGL.so.0\n")
        self.assertEqual(sup_mod.detect_game_graphics(7300, self.proc_root), "gl")
        with open(maps_file, "w") as f:
            f.write("7f00-7f01 r-xp 000 00:00 1 /usr/lib/libc.so.6\n")
        self.assertIsNone(sup_mod.detect_game_graphics(7300, self.proc_root))

        # Unscoped dev runs must NOT OOM-kill using the supervisor's shared cgroup.
        unscoped = sup.new_game(key="dev:unscoped", gid="dev:unscoped", profile="default", label="unscoped",
                                save_dir=os.path.join(self.root, "saves", "default", "unscoped"),
                                cache_dir=os.path.join(self.root, "saves", "cache"),
                                tree=os.path.join(self.root, "carts"))
        unscoped.proc = fake_proc
        unscoped.unit = None
        unscoped.game_pid = 7202
        unscoped.cgroup = self.cgroup_dir
        unscoped.effective_mem_max = 100 << 20
        with open(os.path.join(self.cgroup_dir, "memory.current"), "w") as f:
            f.write(str(500 << 20))
        fdinfo = os.path.join(self.proc_root, "7202", "fdinfo")
        os.makedirs(fdinfo, exist_ok=True)
        with open(os.path.join(fdinfo, "10"), "w") as f:
            f.write("drm-driver:\tpanthor\ndrm-client-id:\t1\npanthor-resident-memory:\t50 MiB\n")
        sup.device = sup_mod.device_profile.profile_for("rock5c")
        sup.game = unscoped
        killed = []
        sup.kill_game = lambda reason, detail=None, sig=None: killed.append((reason, detail))
        sup.watchdog_tick(now=10.0)
        self.assertEqual(killed, [], "unscoped dev runs must never OOM-kill on shared supervisor cgroup")
        self.assertEqual(unscoped.gpu_mem_peak, 50 << 20)

        # --game-env COUCHMIX_MEMORY_MAX remains advertise-only (does not alter systemd-run MemoryMax).
        captured_cmd.clear()
        sup_env = self.make_supervisor(["--scope", "--memory-max", "2048M",
                                        "--game-env", f"COUCHMIX_MEMORY_MAX={512 << 20}"])
        g_env = sup_env.new_game(
            key="dev:envonly", gid="dev:envonly", profile="default", label="envonly",
            save_dir=os.path.join(self.root, "saves", "default", "envonly"),
            cache_dir=os.path.join(self.root, "saves", "cache"),
            man=types.SimpleNamespace(exec=["/cart/bin"], arch="arm64", static_elf=False),
            tree=os.path.join(self.root, "carts"),
        )
        sup_env.game = g_env
        with mock.patch.object(sup_mod.cartjail, "Jail", FakeJail), \
             mock.patch.object(sup_mod.subprocess, "Popen", side_effect=fake_popen), \
             mock.patch.object(sup_mod.threading, "Thread", return_value=mock.Mock()):
            self.assertTrue(sup_env.spawn_game(g_env)["ok"])
        self.assertIn(f"MemoryMax={2048 << 20}", captured_cmd)
        self.assertEqual(captured_jail["extra_env"]["COUCHMIX_MEMORY_MAX"], str(512 << 20))

        # game_ended emits playtest_summary with active foreground ran_s (excluding pause/load),
        # console_memory_max_mb, real console tiers, cgroup/GPU peak, and overrides.
        sup.game = g
        broadcasts = []
        sup.broadcast = broadcasts.append
        sup.back_to_idle = lambda: None
        sup.save_failures = lambda _k: None
        sup.release_install = lambda _g: None
        sup.library.close()
        sup.library = types.SimpleNamespace(collect_dev_stages=lambda _gid: None, add_playtime=lambda *a: None)
        g.mem_peak = 160 << 20
        g.gpu_mem_peak = 40 << 20
        g.detected_graphics = "vulkan"
        g.started = sup_mod.time.monotonic() - 120.0  # long load/pause wall time
        g.front_since = sup_mod.time.monotonic() - 25.0  # actual foreground play time
        g.scope_result = "success"
        sup.game_ended(g, 0)
        term = next(m for m in broadcasts if m.get("event") == "terminated")
        ps = term["playtest_summary"]
        self.assertGreaterEqual(ps["ran_s"], 24.0)
        self.assertLess(ps["ran_s"], 40.0)
        self.assertEqual(ps["peak_memory_bytes"], 200 << 20)
        self.assertEqual(ps["cgroup_peak_bytes"], 160 << 20)
        self.assertEqual(ps["gpu_peak_bytes"], 40 << 20)
        self.assertEqual(ps["console_memory_max_mb"], 2048)
        self.assertEqual((ps["graphics_api"], ps["graphics_version"]), ("vulkan", "1.2"))
        # Reports the real console tiers (4, 3), not the temporary overrides (1, 1).
        self.assertEqual((ps["console_gpu_tier"], ps["console_cpu_tier"]), (4, 3))
        self.assertEqual(ps["overrides"], {"gpu_tier": 1, "cpu_tier": 1, "memory_max": 1024 << 20})


if __name__ == "__main__":
    unittest.main()
