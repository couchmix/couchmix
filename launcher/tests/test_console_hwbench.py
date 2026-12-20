"""Tests for first-boot, pre-Home, and Settings hardware performance check UI."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from couchmix_launcher.console import Console  # noqa: E402


class FakeSocket:
    def __init__(self, up=True):
        self.up = up
        self.sent = []

    def send(self, **msg):
        if not self.up:
            return False
        self.sent.append(msg)
        return True


class FakeClock:
    def __init__(self, t=100.0):
        self.t = t

    def __call__(self):
        return self.t


class HardwareBenchLauncherTests(unittest.TestCase):
    def make_console(self):
        self.sup = FakeSocket()
        self.inp = FakeSocket()
        self.bt = FakeSocket()
        self.system = FakeSocket()
        self.clock = FakeClock()
        self.logs = []
        c = Console(
            self.sup, self.inp, self.bt,
            lambda event, **fields: self.logs.append((event, fields)),
            lambda delay, fn: None,
            clock=self.clock,
            system=self.system,
        )
        c.on_profiles({"reply_to": "profiles", "ok": True, "active": "p1",
                       "profiles": [{"id": "p1", "name": "Player 1", "avatar": "fox"}]})
        return c

    def _connect_system_ready(self, c, *, setup_wanted=False):
        c.on_system({
            "event": "system",
            "setup": {"wanted": setup_wanted},
            "device": {
                "model": "Orange Pi 6",
                "input": {"builtin_pad": True},
                "display": {"internal_panel": False},
            },
            "display": {"outputs": [{"name": "HDMI-A-1", "connected": True, "rule": "1080p60",
                                     "mode": {"id": "1080p60"}, "auto": {"id": "1080p60"}}]},
            "network": {"connectivity": "full", "ethernet": {"connected": True}},
            "devmode": {"on": False},
        })

    def test_first_boot_runs_bench_step_and_lands_on_home_with_tiers(self):
        c = self.make_console()
        self._connect_system_ready(c, setup_wanted=True)
        c.on_sup({
            "reply_to": "status", "ok": True, "state": "idle",
            "hardware": {"arch": "arm64", "graphics": {"gles": "3.1"},
                         "gpu_tier": None, "cpu_tier": None, "bench_needed": True, "software_gpu": False},
        })
        # Built-in pad, clean TV, online -> profile is step 1 of 2, bench is step 2 of 2.
        self.assertEqual(c.screen, "profile")
        self.assertEqual(c.setup_active_steps(), ("profile", "bench"))
        self.assertEqual(c.step_text(), "Step 1 of 2")

        # Profile saved -> advances to static hwbench step.
        c.setup_profile_saved()
        self.assertEqual(c.screen, "hwbench")
        self.assertEqual(c.step_text(), "Step 2 of 2")
        self.assertEqual(self.sup.sent[-1], {"cmd": "run_hardware_bench"})
        view = c.hwbench_view()
        self.assertEqual(view["state"], "running")
        self.assertEqual(view["buttons"], [])

        # Input ignored while running so nothing disturbs measurement.
        c.press("back", "pad")
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "hwbench")

        # Clean benchmark completion auto-finishes setup and lands on Home with non-null tiers.
        done_hw = {"arch": "arm64", "graphics": {"gles": "3.1"},
                   "gpu_tier": 3, "cpu_tier": 2, "bench_needed": False, "software_gpu": False}
        c.on_sup({"event": "hardware_changed", "hardware": done_hw})
        c.on_sup({"event": "hardware_bench", "state": "done", "hardware": done_hw, "gpu_tier": 3, "cpu_tier": 2})
        self.assertEqual(c.screen, "home")
        self.assertIsNone(c.setup)
        self.assertEqual((c.hardware["gpu_tier"], c.hardware["cpu_tier"]), (3, 2))
        self.assertIn({"cmd": "setup", "done": True}, self.system.sent)

    def test_simulator_skips_bench_step_automatically(self):
        c = self.make_console()
        self._connect_system_ready(c, setup_wanted=True)
        c.on_sup({
            "reply_to": "status", "ok": True, "state": "idle",
            "hardware": {"arch": "amd64", "graphics": {"gles": "3.2"},
                         "gpu_tier": 1, "cpu_tier": 1, "bench_needed": False, "software_gpu": True},
        })
        self.assertEqual(c.setup_active_steps(), ("profile",))
        c.setup_profile_saved()
        self.assertEqual(c.screen, "home")
        self.assertIsNone(c.setup)
        self.assertNotIn({"cmd": "run_hardware_bench"}, self.sup.sent)

    def test_pre_home_recheck_on_fingerprint_mismatch_and_throttle_warning(self):
        c = self.make_console()
        self._connect_system_ready(c, setup_wanted=False)
        c.on_sup({
            "reply_to": "status", "ok": True, "state": "idle",
            "hardware": {"arch": "arm64", "graphics": {"gles": "3.1"},
                         "gpu_tier": None, "cpu_tier": None, "bench_needed": True, "software_gpu": False},
        })
        self.assertEqual(c.screen, "hwbench")
        self.assertEqual(self.sup.sent[-1], {"cmd": "run_hardware_bench"})

        # Throttled run shows warning with Try again / Continue anyway.
        c.on_sup({
            "event": "hardware_bench", "state": "warning",
            "gpu_tier": 2, "cpu_tier": 1, "throttled": True,
            "throttle_reasons": ["under-voltage"],
            "detail": "Console was throttled during the test (under-voltage). Check power supply or cooling.",
        })
        view = c.hwbench_view()
        self.assertEqual(view["state"], "warning")
        self.assertEqual(view["buttons"], ["Try again", "Continue anyway"])
        self.assertEqual(view["focus"], 0)
        self.assertIn("under-voltage", view["line"])

        # Confirm on button 0 retries.
        c.press("confirm", "pad")
        self.assertEqual(self.sup.sent[-1], {"cmd": "run_hardware_bench"})
        self.assertEqual(c.hwbench_view()["state"], "running")

        # Warning again -> select "Continue anyway" -> accepts degraded result and enters Home.
        c.on_sup({
            "event": "hardware_bench", "state": "warning",
            "gpu_tier": 2, "cpu_tier": 1, "throttled": True,
            "detail": "Console was throttled.",
        })
        c.press("right", "pad")
        c.press("confirm", "pad")
        self.assertEqual(self.sup.sent[-1], {"cmd": "accept_hardware_bench"})
        saved_hw = {"arch": "arm64", "graphics": {"gles": "3.1"},
                    "gpu_tier": 2, "cpu_tier": 1, "bench_needed": False,
                    "bench_throttled": True, "software_gpu": False}
        c.on_sup({"reply_to": "accept_hardware_bench", "ok": True, "hardware": saved_hw})
        self.assertEqual(c.screen, "home")
        self.assertEqual(c.hardware_performance_label(), "GPU tier 2 · CPU tier 1 (throttled)")

    def test_settings_about_rerun_and_back_preserves_previous_cache(self):
        c = self.make_console()
        self._connect_system_ready(c, setup_wanted=False)
        c.on_sup({
            "reply_to": "status", "ok": True, "state": "idle",
            "hardware": {"arch": "amd64", "graphics": {"gles": "3.2", "vulkan": "1.3"},
                         "gpu_tier": 4, "cpu_tier": 3, "bench_needed": False, "software_gpu": False},
        })
        self.assertEqual(c.screen, "home")
        groups = c.about_groups()
        facts = {r["label"]: r["detail"] for r in groups[0]["rows"]}
        self.assertEqual(facts["Performance"], "GPU tier 4 · CPU tier 3")
        action_labels = [r["label"] for r in groups[1]["rows"]]
        self.assertEqual(action_labels[:2], ["Developer mode", "Re-run performance test"])

        # Trigger Settings -> About -> Re-run performance test.
        c.open_hwbench("settings")
        self.assertEqual(c.screen, "hwbench")
        self.assertEqual(self.sup.sent[-1], {"cmd": "run_hardware_bench"})

        # Clean result in Settings shows Done button with updated tiers.
        updated_hw = {"arch": "amd64", "graphics": {"gles": "3.2", "vulkan": "1.3"},
                      "gpu_tier": 4, "cpu_tier": 3, "bench_needed": False, "software_gpu": False}
        c.on_sup({"event": "hardware_bench", "state": "done", "hardware": updated_hw, "gpu_tier": 4, "cpu_tier": 3})
        view = c.hwbench_view()
        self.assertEqual(view["state"], "done")
        self.assertEqual(view["buttons"], ["Done"])
        self.assertIn("GPU tier 4 · CPU tier 3", view["line"])
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "settings")

    def test_status_before_system_waits_for_setup_state(self):
        c = self.make_console()
        # Supervisor arrives before couchmix-system's first state event.
        c.on_sup({
            "reply_to": "status", "ok": True, "state": "idle",
            "hardware": {"arch": "arm64", "graphics": {"gles": "3.1"},
                         "gpu_tier": None, "cpu_tier": None, "bench_needed": True, "software_gpu": False},
        })
        self.assertEqual(c.screen, "home")
        self.assertNotIn({"cmd": "run_hardware_bench"}, self.sup.sent)

        # Once system arrives with setup wanted=True, first-boot setup runs (not standalone recheck).
        self._connect_system_ready(c, setup_wanted=True)
        self.assertEqual(c.screen, "profile")
        self.assertEqual(c.setup_active_steps(), ("profile", "bench"))

    def test_returning_to_home_from_whos_triggers_recheck_immediately(self):
        c = self.make_console()
        c.on_profiles({"reply_to": "profiles", "ok": True, "active": "p1", "profiles": [
            {"id": "p1", "name": "Player 1", "avatar": "fox"},
            {"id": "p2", "name": "Player 2", "avatar": "owl"},
        ]})
        self._connect_system_ready(c, setup_wanted=False)
        c.whos = {"idx": 0, "why": "boot"}
        c.set_screen("whos")
        c.on_sup({
            "reply_to": "status", "ok": True, "state": "idle",
            "hardware": {"arch": "arm64", "graphics": {"gles": "3.1"},
                         "gpu_tier": None, "cpu_tier": None, "bench_needed": True, "software_gpu": False},
        })
        # Still on Who's playing; doesn't interrupt profile selection.
        self.assertEqual(c.screen, "whos")
        # Closing Who's playing onto Home immediately triggers the pre-Home bench check.
        c.whos = None
        c.set_screen("home")
        self.assertEqual(c.screen, "hwbench")
        self.assertEqual(self.sup.sent[-1], {"cmd": "run_hardware_bench"})

    def test_no_pad_waits_for_running_bench_and_done_never_clobbers_pairing(self):
        c = self.make_console()
        self._connect_system_ready(c, setup_wanted=False)
        c.on_sup({
            "reply_to": "status", "ok": True, "state": "idle",
            "hardware": {"arch": "arm64", "graphics": {"gles": "3.1"},
                         "gpu_tier": None, "cpu_tier": None, "bench_needed": True, "software_gpu": False},
        })
        self.assertEqual(c.screen, "hwbench")
        # Simulate no controller past grace period while benchmark is running.
        c.pads_seen = True
        c.pads = []
        c.no_pad_armed = True
        c.no_pad_at = self.clock() - 1.0
        c.check_no_pad()
        self.assertEqual(c.screen, "hwbench", "no-pad check must not interrupt running bench")

        # If pairing screen was explicitly opened mid-bench, done must not yank user away.
        c.set_screen("pairing")
        done_hw = {"arch": "arm64", "graphics": {"gles": "3.1"},
                   "gpu_tier": 3, "cpu_tier": 2, "bench_needed": False, "software_gpu": False}
        c.on_sup({"event": "hardware_bench", "state": "done", "hardware": done_hw, "gpu_tier": 3, "cpu_tier": 2})
        self.assertEqual(c.screen, "pairing")
        self.assertIsNone(c.hwbench)
        self.assertEqual((c.hardware["gpu_tier"], c.hardware["cpu_tier"]), (3, 2))


if __name__ == "__main__":
    unittest.main()
