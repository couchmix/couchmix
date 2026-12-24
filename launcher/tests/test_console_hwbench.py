"""Tests for first-boot, pre-Home, and Settings hardware performance check UI."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from couchmix_launcher.console import KEEP_AFTER_S, Console  # noqa: E402
from couchmix_launcher.hwbench import HWBENCH_RETRY_SETTLE_S, HWBENCH_SETTLE_S  # noqa: E402
from couchmix_launcher.navigation import LauncherMenus  # noqa: E402
from couchmix_launcher.netsetup import FOUR_K_TRY_TIMEOUT_S, SETTLE_S, setup_resolution  # noqa: E402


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
        self.timers = []

        def schedule(delay, fn):
            self.timers.append((self.clock() + delay, fn))

        c = Console(
            self.sup, self.inp, self.bt,
            lambda event, **fields: self.logs.append((event, fields)),
            schedule,
            clock=self.clock,
            system=self.system,
        )
        c.on_profiles({"reply_to": "profiles", "ok": True, "active": "p1",
                       "profiles": [{"id": "p1", "name": "Player 1", "avatar": "fox"}]})
        return c

    def advance(self, seconds):
        self.clock.t += seconds
        while True:
            due = [item for item in self.timers if item[0] <= self.clock.t]
            if not due:
                break
            self.timers = [item for item in self.timers if item[0] > self.clock.t]
            for _, fn in due:
                fn()

    def _connect_system_ready(self, c, *, setup_wanted=False, modes=None, output_name="HDMI-A-1",
                              mode=None, override=None, trial=None):
        m1080 = {"id": "1920x1080@60000", "width": 1920, "height": 1080, "hz": 60.0}
        out_modes = list(modes) if modes is not None else [m1080]
        cur = mode if mode is not None else m1080
        c.on_system({
            "event": "system",
            "setup": {"wanted": setup_wanted},
            "device": {
                "model": "Orange Pi 6",
                "input": {"builtin_pad": True},
                "display": {"internal_panel": output_name.startswith(("DSI-", "eDP-", "LVDS-"))},
            },
            "display": {
                "outputs": [{"name": output_name, "connected": True, "rule": "1080p60",
                             "mode": cur, "auto": m1080, "override": override, "modes": out_modes}],
                "trial": trial,
            },
            "network": {"connectivity": "full", "ethernet": {"connected": True}},
            "devmode": {"on": False},
        })

    def test_first_boot_runs_bench_step_and_lands_on_home_with_tiers(self):
        c = self.make_console()
        self._connect_system_ready(c, setup_wanted=True)
        c.on_sup({
            "reply_to": "status", "ok": True, "state": "idle",
            "hardware": {
                "arch": "arm64",
                "memory_total_mb": 7716,
                "memory_max_mb": 7204,
                "graphics": {"gles": "3.1", "vulkan": "1.4"},
                "gpu_tier": None, "cpu_tier": None, "bench_needed": True, "software_gpu": False,
                "details": {
                    "gl_renderer": "Mali-G720 MC10 (Panfrost)",
                    "vulkan_device": "Mali-G720 MC10",
                    "cpu_model": "CIX P1 CD8180",
                    "cpu_cores": 12,
                },
            },
        })
        # Built-in pad, clean TV, online -> profile is step 1 of 2, bench is step 2 of 2.
        self.assertEqual(c.screen, "profile")
        self.assertEqual(c.setup_active_steps(), ("profile", "bench"))
        self.assertEqual(c.step_text(), "Step 1 of 2")

        # Active controller-connected toast from pairing must clear on entering hwbench.
        c.toast = "8BitDo Ultimate (player 1) connected."

        # Profile saved -> advances to static hwbench step and waits settle window before measuring.
        c.setup_profile_saved()
        self.assertEqual(c.screen, "hwbench")
        self.assertIsNone(c.toast)
        self.assertEqual(c.step_text(), "Step 2 of 2")
        self.assertNotIn({"cmd": "run_hardware_bench"}, self.sup.sent)

        # Once Fader settle completes, run_hardware_bench is sent.
        self.advance(HWBENCH_SETTLE_S + 0.01)
        self.assertEqual(self.sup.sent[-1], {"cmd": "run_hardware_bench"})

        view = c.hwbench_view()
        self.assertEqual(view["state"], "running")
        self.assertEqual(view["buttons"], [])
        self.assertEqual(len(view["cards"]), 3)
        self.assertEqual(view["cards"][0], {"kind": "gpu", "label": "Graphics",
                                            "value": "Mali-G720 MC10", "detail": "Vulkan 1.4 · GLES 3.1"})
        self.assertEqual(view["cards"][1], {"kind": "cpu", "label": "Processor",
                                            "value": "CIX P1 CD8180", "detail": "12 cores · ARM64"})
        self.assertEqual(view["cards"][2], {"kind": "memory", "label": "Memory",
                                            "value": "8 GB RAM", "detail": "7.0 GB for games"})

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
        self.advance(1.0)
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
        self.advance(HWBENCH_SETTLE_S + 0.01)
        self.assertEqual(self.sup.sent[-1], {"cmd": "run_hardware_bench"})

        # Throttled run shows warning with Try again / Continue anyway and measured tier summary.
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
        self.assertEqual(view["tierSummary"], "GPU tier 2 · CPU tier 1")
        self.assertEqual(view["cards"], [])

        # Confirm on button 0 retries after brief settle.
        self.sup.sent.clear()
        c.press("confirm", "pad")
        self.assertEqual(c.hwbench_view()["state"], "running")
        self.advance(HWBENCH_RETRY_SETTLE_S + 0.01)
        self.assertEqual(self.sup.sent[-1], {"cmd": "run_hardware_bench"})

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

    def test_settings_about_rerun_returns_straight_to_settings_on_done(self):
        c = self.make_console()
        self._connect_system_ready(c, setup_wanted=False)
        c.on_sup({
            "reply_to": "status", "ok": True, "state": "idle",
            "hardware": {
                "arch": "amd64",
                "memory_total_mb": 31800,
                "memory_max_mb": 31288,
                "graphics": {"gles": "3.2", "vulkan": "1.4"},
                "gpu_tier": 4, "cpu_tier": 3, "bench_needed": False, "software_gpu": False,
                "details": {
                    "gl_renderer": "AMD Radeon 780M Graphics (radeonsi, phoenix, ACO, DRM 3.61)",
                    "cpu_model": "AMD Ryzen 7 7840HS w/ Radeon 780M Graphics",
                    "cpu_cores": 16,
                },
            },
        })
        self.assertEqual(c.screen, "home")
        groups = c.about_groups()
        facts = {r["label"]: r["detail"] for r in groups[0]["rows"]}
        self.assertEqual(facts["Performance"], "GPU tier 4 · CPU tier 3")
        action_labels = [r["label"] for r in groups[1]["rows"]]
        self.assertEqual(action_labels[:3], ["Developer mode", "Technical details", "Re-run performance test"])

        # Trigger Settings -> About -> Re-run performance test.
        c.open_hwbench("settings")
        self.assertEqual(c.screen, "hwbench")
        view = c.hwbench_view()
        self.assertEqual(view["cards"][0]["value"], "AMD Radeon 780M")
        self.assertEqual(view["cards"][1]["value"], "AMD Ryzen 7 7840HS")
        self.assertEqual(view["cards"][1]["detail"], "16 cores · x86-64")
        self.assertEqual(view["cards"][2]["value"], "32 GB RAM")

        self.advance(HWBENCH_SETTLE_S + 0.01)
        self.assertEqual(self.sup.sent[-1], {"cmd": "run_hardware_bench"})

        # Clean completion returns straight to Settings (no intermediate "complete" screen).
        updated_hw = {"arch": "amd64", "graphics": {"gles": "3.2", "vulkan": "1.4"},
                      "gpu_tier": 4, "cpu_tier": 3, "bench_needed": False, "software_gpu": False}
        c.on_sup({"event": "hardware_bench", "state": "done", "hardware": updated_hw, "gpu_tier": 4, "cpu_tier": 3})
        self.assertEqual(c.screen, "settings")
        self.assertIsNone(c.hwbench)
        self.assertIn("Performance updated: GPU tier 4 · CPU tier 3.", c.toasts_said)

    def test_status_before_system_waits_for_setup_state(self):
        c = self.make_console()
        # Supervisor arrives before couchmix-system's first state event.
        c.on_sup({
            "reply_to": "status", "ok": True, "state": "idle",
            "hardware": {"arch": "arm64", "graphics": {"gles": "3.1"},
                         "gpu_tier": None, "cpu_tier": None, "bench_needed": True, "software_gpu": False},
        })
        self.assertEqual(c.screen, "home")
        self.advance(1.0)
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
        self.advance(HWBENCH_SETTLE_S + 0.01)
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

    def test_pre_download_incompatible_disables_install_and_shows_cant_run_badge(self):
        c = LauncherMenus(
            FakeSocket(), FakeSocket(), FakeSocket(),
            lambda event, **fields: None,
            lambda delay, fn: None,
            clock=FakeClock(),
            system=FakeSocket(),
        )
        rec_mem = {
            "id": "github:alice/heavy/ramhog",
            "source": "github",
            "title": "RAM Hog",
            "state": "not_installed",
            "installable": True,
            "hardware_compat": {
                "status": "incompatible",
                "reason": "hardware_memory",
                "detail": "Needs 16,384 MiB of memory; this console provides 3,584 MiB for games.",
                "warnings": [],
            },
        }
        tile = c.tile(("game", rec_mem["id"]), rec_mem)
        self.assertEqual(tile["badge"], "Can't run")
        self.assertEqual(tile["tone"], "coral")

        c.page = rec_mem["id"]
        c.page_rec = rec_mem
        c.set_screen("game")
        page = c.page_view()
        status = c.page_status_view()
        self.assertEqual(status["tone"], "bad")
        self.assertIn("more memory", status["status"])
        self.assertNotIn("Install", page["actions"])
        c.page_details = True
        self.assertIn("16,384 MiB", c.page_status_view()["detail"])
        c.page_details = False

        # Itch pre-download incompatible disables Install demo / Install full / Buy.
        itch_rec = {
            "id": "itch:555",
            "source": "itch",
            "project": "bob/heavy3d",
            "title": "Heavy 3D",
            "state": "not_installed",
            "itch_actions": ["demo", "install", "buy", "connect"],
            "hardware_compat": {
                "status": "incompatible",
                "reason": "hardware_graphics",
                "detail": "Needs Vulkan 1.4; this console has GLES 3.1.",
                "warnings": [],
            },
        }
        c.itch_pilot = True
        c.page = itch_rec["id"]
        c.page_rec = itch_rec
        itch_page = c.page_view()
        for blocked in ("Install demo", "Install full game", "Buy & install on itch.io"):
            self.assertNotIn(blocked, itch_page["actions"])

        # Installed incompatible game keeps state="installed", hides Play, and preserves Update/Clear save/Uninstall.
        inst_incompat = {
            "id": "github:alice/heavy/ramhog",
            "source": "github",
            "title": "RAM Hog",
            "state": "installed",
            "update": {"state": "available", "version": "v2.0.0"},
            "has_save": True,
            "hardware_compat": {
                "status": "incompatible",
                "reason": "hardware_graphics",
                "detail": "Needs Vulkan 1.4. This console supports GLES 3.1.",
                "warnings": [],
            },
        }
        inst_tile = c.tile(("game", inst_incompat["id"]), inst_incompat)
        self.assertEqual(inst_tile["badge"], "Can't run")
        self.assertEqual(inst_tile["tone"], "coral")
        c.page = inst_incompat["id"]
        c.page_rec = inst_incompat
        inst_page = c.page_view()
        inst_status = c.page_status_view()
        self.assertEqual(inst_status["tone"], "bad")
        self.assertIn("graphics hardware", inst_status["status"])
        self.assertIn("An update is available.", inst_status["status"])
        self.assertNotIn("Play", inst_page["actions"])
        self.assertIn("Update", inst_page["actions"])
        self.assertIn("Uninstall", inst_page["actions"])
        c.page_details = True
        self.assertIn("Update available (v2.0.0).", c.page_status_view()["detail"])
        inst_details = c.page_view()
        self.assertIn("Update", inst_details["actions"])
        self.assertIn("Clear save data", inst_details["actions"])
        self.assertIn("Uninstall", inst_details["actions"])
        c.page_details = False

        # Fallback-skipped hardware profile reports "Not measured" in Settings -> About.
        c.on_hardware_profile({"arch": "arm64", "graphics": {"gles": "3.1"},
                               "gpu_tier": None, "cpu_tier": None,
                               "bench_needed": False, "bench_fallback": True})
        self.assertEqual(c.hardware_performance_label(), "Not measured")

        # HardwareBench.qml gates the error panel on bench.bad so an empty view
        # during the 180 ms exit fade-out never flashes a red box.
        qml = (Path(__file__).resolve().parents[1] / "qml/HardwareBench.qml").read_text()
        self.assertIn('objectName: "hwbenchErrorRow"\n            visible: bench.bad', qml)

    def test_performance_mode_toggle_and_slow_session_nudge_on_game_page(self):
        c = self.make_console()
        rec = {
            "id": "github:alice/heavy3d/racer",
            "source": "github",
            "title": "Heavy Racer",
            "state": "installed",
            "internet": False,
            "performance_mode": False,
            "suggest_performance_mode": True,
            "hardware_compat": {"status": "compatible", "reason": None, "detail": None, "warnings": []},
        }
        c.games = [rec]
        c.page = rec["id"]
        c.page_rec = rec
        c.set_screen("game")
        page = c.page_view()
        self.assertIn("This game ran slowly last time. Try Performance mode.", page["hardwareNote"])
        self.assertEqual(page["hardwareTone"], "dim")
        self.assertIn({"label": "Performance mode", "value": "Off"}, page["facts"])
        self.assertEqual(page["actions"], ["Play", "Details", "Uninstall"])

        # Performance mode toggle lives in Details alongside Internet and storage controls.
        c.page_details = True
        details_page = c.page_view()
        self.assertIn("Turn on Performance mode", details_page["actions"])

        # Restricted parental profiles cannot toggle Performance mode, so hide nudge, fact, and button.
        c.controls = True
        c.unlocked = False
        self.assertTrue(c.restricted)
        restricted_page = c.page_view()
        self.assertEqual(restricted_page["hardwareNote"], "")
        self.assertNotIn("Performance mode", {f["label"] for f in restricted_page["facts"]})
        self.assertNotIn("Turn on Performance mode", restricted_page["actions"])
        c.controls = False

        # Press the Performance mode action -> sends set_performance_mode enabled=True.
        c.page_sel = "set_performance_mode"
        c.press_game("confirm")
        self.assertEqual(self.sup.sent[-1], {"cmd": "set_performance_mode", "id": rec["id"], "enabled": True})

        # Reply turns it on and clears the nudge.
        c.on_sup({"reply_to": "set_performance_mode", "ok": True, "id": rec["id"], "performance_mode": True})
        page_on = c.page_view()
        self.assertEqual(page_on["hardwareNote"], "")
        self.assertIn({"label": "Performance mode", "value": "On"}, page_on["facts"])
        self.assertIn("Turn off Performance mode", page_on["actions"])

    def test_game_page_below_min_below_best_and_unknown_requirements(self):
        c = self.make_console()
        below_min = {
            "id": "github:alice/sim/city",
            "source": "github",
            "title": "City Sim",
            "state": "not_installed",
            "installable": True,
            "hardware_compat": {
                "status": "below_min",
                "reason": None,
                "detail": None,
                "warnings": ["Needs a faster processor — may run slowly on this console."],
            },
        }
        c.page = below_min["id"]
        c.page_rec = below_min
        c.set_screen("game")
        view = c.page_view()
        self.assertIn("Install", view["actions"])
        self.assertIn("faster processor", view["hardwareNote"])
        self.assertEqual(view["hardwareTone"], "bad")
        self.assertNotIn("Requirements", {f["label"] for f in view["facts"]})

        below_best = {
            **below_min,
            "state": "installed",
            "hardware_compat": {
                "status": "below_best",
                "reason": None,
                "detail": None,
                "warnings": ["Runs with reduced settings on this console; best with a faster graphics chip."],
            },
        }
        c.page_rec = below_best
        view = c.page_view()
        self.assertIn("Play", view["actions"])
        self.assertIn("reduced settings", view["hardwareNote"])
        self.assertEqual(view["hardwareTone"], "dim")

        unknown = {
            **below_min,
            "hardware_compat": {"status": "unknown", "reason": None, "detail": None, "warnings": []},
        }
        c.page_rec = unknown
        view = c.page_view()
        facts = {f["label"]: f["value"] for f in view["facts"]}
        self.assertEqual(facts["Requirements"], "Not specified")
        self.assertEqual(view["hardwareNote"], "")

    def test_hardware_changed_refreshes_discover_and_active_search(self):
        sup = FakeSocket()
        c = LauncherMenus(
            sup, FakeSocket(), FakeSocket(),
            lambda event, **fields: None,
            lambda delay, fn: None,
            clock=FakeClock(),
            system=FakeSocket(),
        )
        c.has_library = True
        c.itch_enabled = True
        c.search_query = "arcade"
        c.set_screen("search")
        sup.sent.clear()
        c.on_sup({"event": "hardware_changed", "hardware": {"gpu_tier": 3, "cpu_tier": 2, "bench_needed": False}})
        cmds = [(m["cmd"], m.get("query")) for m in sup.sent]
        self.assertIn(("library", None), cmds)
        self.assertIn(("github_search", ""), cmds)
        self.assertIn(("github_search", "arcade"), cmds)

    def test_offer_4k60_qualification_thresholds_and_guards(self):
        m4k60 = {"id": "3840x2160@60000", "width": 3840, "height": 2160, "hz": 60.0}
        m4k5994 = {"id": "3840x2160@59940", "width": 3840, "height": 2160, "hz": 59.94}
        m4k30 = {"id": "3840x2160@30000", "width": 3840, "height": 2160, "hz": 30.0}
        m4k120 = {"id": "3840x2160@120000", "width": 3840, "height": 2160, "hz": 120.0}
        m1080 = {"id": "1920x1080@60000", "width": 1920, "height": 1080, "hz": 60.0}
        ok_hw = {"arch": "amd64", "memory_total_mb": 7716, "gpu_tier": 4, "cpu_tier": 3,
                 "bench_needed": False, "bench_fallback": False, "software_gpu": False}

        # Qualifies on nominal 8 GB + GPU tier 4 + 4K60 TV (prefers 60 Hz over 59.94 Hz).
        c = self.make_console()
        self._connect_system_ready(c, modes=[m4k5994, m4k60, m4k30, m1080])
        c.on_hardware_profile(ok_hw)
        self.assertEqual(c.offer_4k60_mode()["id"], "3840x2160@60000")

        # 59.94 Hz alone also qualifies.
        self._connect_system_ready(c, modes=[m4k5994, m1080])
        self.assertEqual(c.offer_4k60_mode()["id"], "3840x2160@59940")

        # Non-qualifying hardware combinations.
        for bad_hw in (
            {**ok_hw, "gpu_tier": 3},
            {**ok_hw, "gpu_tier": None},
            {**ok_hw, "memory_total_mb": 6144},
            {**ok_hw, "memory_total_mb": 4096},
            {**ok_hw, "software_gpu": True},
            {**ok_hw, "bench_needed": True},
            {**ok_hw, "bench_fallback": True},
        ):
            c.on_hardware_profile(bad_hw)
            self.assertIsNone(c.offer_4k60_mode(), bad_hw)
        c.on_hardware_profile(ok_hw)

        # Non-qualifying display states: 4K30/4K120 only, internal panel, override set, already 4K, system down.
        self._connect_system_ready(c, modes=[m4k30, m4k120, m1080])
        self.assertIsNone(c.offer_4k60_mode())
        self._connect_system_ready(c, modes=[m4k60, m1080], output_name="eDP-1")
        self.assertIsNone(c.offer_4k60_mode())
        self._connect_system_ready(c, modes=[m4k60, m1080], override=m1080)
        self.assertIsNone(c.offer_4k60_mode())
        self._connect_system_ready(c, modes=[m4k60, m1080], mode=m4k60)
        self.assertIsNone(c.offer_4k60_mode())
        self._connect_system_ready(c, modes=[m4k60, m1080])
        self.system.up = False
        self.assertIsNone(c.offer_4k60_mode())

    def test_post_bench_4k60_prompt_try_trial_keep_and_finish_setup(self):
        m4k60 = {"id": "3840x2160@60000", "width": 3840, "height": 2160, "hz": 60.0}
        m1080 = {"id": "1920x1080@60000", "width": 1920, "height": 1080, "hz": 60.0}
        c = self.make_console()
        self._connect_system_ready(c, setup_wanted=True, modes=[m4k60, m1080])
        c.on_sup({
            "reply_to": "status", "ok": True, "state": "idle",
            "hardware": {
                "arch": "amd64", "memory_total_mb": 15872, "memory_max_mb": 15360,
                "graphics": {"gles": "3.2", "vulkan": "1.4"},
                "gpu_tier": None, "cpu_tier": None, "bench_needed": True, "software_gpu": False,
            },
        })
        self.assertEqual((c.screen, c.step_text()), ("profile", "Step 1 of 2"))
        c.setup_profile_saved()
        self.assertEqual((c.screen, c.step_text()), ("hwbench", "Step 2 of 2"))
        self.advance(HWBENCH_SETTLE_S + 0.01)

        done_hw = {"arch": "amd64", "memory_total_mb": 15872, "graphics": {"gles": "3.2", "vulkan": "1.4"},
                   "gpu_tier": 4, "cpu_tier": 3, "bench_needed": False, "software_gpu": False}
        c.on_sup({"event": "hardware_changed", "hardware": done_hw})
        c.on_sup({"event": "hardware_bench", "state": "done", "hardware": done_hw, "gpu_tier": 4, "cpu_tier": 3})

        # Advances to unnumbered setup4k instead of Home (never growing the step total).
        self.assertEqual((c.screen, c.step_text()), ("setup4k", ""))
        self.assertTrue(c.header_view().get("setup"))
        self.assertNotIn("step", c.header_view())
        self.assertEqual(setup_resolution({"width": 2560, "height": 1440}), "1440p")
        v = c.setuptv_view()
        self.assertEqual(v, c.setup4k_view())
        self.assertEqual(v["title"], "Use 4K?")
        self.assertIn("look sharper", v["line"])
        self.assertNotIn("Hz", v["line"])
        self.assertEqual(v["buttons"], ["Try 4K", "Not now"])
        self.assertEqual(v["focus"], 0)

        # Early A and Back do not leave setup4k or re-run bench.
        c.press("confirm", "pad")
        c.press("back", "pad")
        self.assertEqual(c.screen, "setup4k")
        self.assertFalse(any(m.get("cmd") == "set_mode" for m in self.system.sent))

        # Try 4K sends the exact mode once, ignoring duplicate presses while in flight.
        self.advance(SETTLE_S + 0.05)
        c.press("confirm", "pad")
        c.press("confirm", "pad")
        set_modes = [m for m in self.system.sent if m.get("cmd") == "set_mode"]
        self.assertEqual(set_modes, [{"cmd": "set_mode", "mode": "3840x2160@60000", "output": "HDMI-A-1"}])

        # Unrelated pre-trial system snapshot does not prematurely revert or exit.
        self._connect_system_ready(c, setup_wanted=True, modes=[m4k60, m1080])
        self.assertEqual((c.screen, c.setup_sel), ("setup4k", 0))

        # Trial starts -> Keep dialog appears over steady setup4k view.
        self._connect_system_ready(c, setup_wanted=True, modes=[m4k60, m1080], mode=m4k60,
                                   trial={"mode": m4k60, "seconds": 15})
        trial = c.dialog_view()
        self.assertEqual((trial["kind"], trial["title"]), ("keep", "Keep 4K?"))
        self.assertEqual(trial["body"], "The picture will switch back in 15 seconds unless you choose Keep.")
        self.assertEqual(c.setup4k_view(), v)

        # Confirm Keep after KEEP_AFTER_S -> keep_mode sent; confirmed override finishes setup on Home.
        self.advance(KEEP_AFTER_S + 0.05)
        c.press("confirm", "pad")
        self.assertEqual(self.system.sent[-1], {"cmd": "keep_mode"})
        self._connect_system_ready(c, setup_wanted=True, modes=[m4k60, m1080], mode=m4k60, override=m4k60)
        self.assertEqual(c.screen, "home")
        self.assertIsNone(c.setup)
        self.assertIn({"cmd": "setup", "done": True}, self.system.sent)

    def test_post_bench_4k60_revert_refusal_stay_and_5994hz(self):
        m4k5994 = {"id": "3840x2160@59940", "width": 3840, "height": 2160, "hz": 59.94}
        m1080 = {"id": "1920x1080@60000", "width": 1920, "height": 1080, "hz": 60.0}
        c = self.make_console()
        self._connect_system_ready(c, setup_wanted=True, modes=[m4k5994, m1080])
        # Pre-cached Tier 4 console skips bench and still shows setup4k after profile.
        c.on_sup({
            "reply_to": "status", "ok": True, "state": "idle",
            "hardware": {
                "arch": "amd64", "memory_total_mb": 8192,
                "graphics": {"gles": "3.2"}, "gpu_tier": 4, "cpu_tier": 3,
                "bench_needed": False, "software_gpu": False,
            },
        })
        self.assertEqual((c.screen, c.step_text()), ("profile", "Step 1 of 1"))
        c.setup_profile_saved()
        self.assertEqual((c.screen, c.step_text()), ("setup4k", ""))
        self.assertEqual(c.setup4k_view()["title"], "Use 4K?")
        self.assertEqual(c.setup4k_view()["buttons"], ["Try 4K", "Not now"])

        # Refused set_mode clears in-flight state and moves focus to Not now.
        self.advance(SETTLE_S + 0.05)
        c.press("confirm", "pad")
        self.assertEqual(self.system.sent[-1]["mode"], "3840x2160@59940")
        c.on_system({"reply_to": "set_mode", "ok": False, "error": "The display didn't take that mode."})
        self.assertEqual((c.screen, c.setup_sel), ("setup4k", 1))
        self.assertIn("didn't take", c.toasts_said[-1])

        # Retry, enter trial, then revert -> stays on setup4k with focus on Not now.
        c.press("left", "pad")
        c.press("confirm", "pad")
        self._connect_system_ready(c, setup_wanted=True, modes=[m4k5994, m1080], mode=m4k5994,
                                   trial={"mode": m4k5994, "seconds": 15})
        self.assertEqual(c.dialog_view()["title"], "Keep 4K?")
        self.advance(14)
        self.assertIn("in 1 second unless", c.dialog_view()["body"])
        c.press("back", "pad")
        self.assertEqual(self.system.sent[-1], {"cmd": "revert_mode"})
        self._connect_system_ready(c, setup_wanted=True, modes=[m4k5994, m1080], mode=m1080)
        self.assertEqual((c.screen, c.setup_sel), ("setup4k", 1))

        # Not now finishes setup without requesting another display change.
        before = len(self.system.sent)
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "home")
        self.assertIsNone(c.setup)
        self.assertFalse(any(m["cmd"] == "set_mode" for m in self.system.sent[before:]))

    def test_setup4k_finishes_if_4k_tv_unplugged_while_open(self):
        m4k60 = {"id": "3840x2160@60000", "width": 3840, "height": 2160, "hz": 60.0}
        m1080 = {"id": "1920x1080@60000", "width": 1920, "height": 1080, "hz": 60.0}
        c = self.make_console()
        self._connect_system_ready(c, setup_wanted=True, modes=[m4k60, m1080])
        c.on_sup({
            "reply_to": "status", "ok": True, "state": "idle",
            "hardware": {"arch": "amd64", "memory_total_mb": 8192, "graphics": {"gles": "3.2"},
                         "gpu_tier": 4, "cpu_tier": 3, "bench_needed": False, "software_gpu": False},
        })
        c.setup_profile_saved()
        self.assertEqual(c.screen, "setup4k")
        # Swapped to a 1080p-only TV -> setup4k finishes cleanly.
        self._connect_system_ready(c, setup_wanted=True, modes=[m1080])
        self.assertEqual(c.screen, "home")
        self.assertIsNone(c.setup)

    def test_setup4k_try_timeout_unlocks_input_and_focuses_not_now(self):
        m4k60 = {"id": "3840x2160@60000", "width": 3840, "height": 2160, "hz": 60.0}
        m1080 = {"id": "1920x1080@60000", "width": 1920, "height": 1080, "hz": 60.0}
        c = self.make_console()
        self._connect_system_ready(c, setup_wanted=True, modes=[m4k60, m1080])
        c.on_sup({
            "reply_to": "status", "ok": True, "state": "idle",
            "hardware": {"arch": "amd64", "memory_total_mb": 16384, "graphics": {"gles": "3.2"},
                         "gpu_tier": 4, "cpu_tier": 3, "bench_needed": False, "software_gpu": False},
        })
        c.setup_profile_saved()
        self.advance(SETTLE_S + 0.05)
        c.press("confirm", "pad")
        self.assertEqual(self.system.sent[-1]["cmd"], "set_mode")
        # Input stays locked while set_mode is in flight before timeout.
        c.press("right", "pad")
        self.assertEqual(c.setup_sel, 0)
        # If couchmix-system never starts a trial, timeout unlocks and focuses Not now.
        self.advance(FOUR_K_TRY_TIMEOUT_S + 0.05)
        self.assertEqual((c.screen, c.setup_sel), ("setup4k", 1))
        self.assertIn("didn't switch to 4K", c.toasts_said[-1])
        # Player can now press confirm on Not now and finish setup cleanly.
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "home")
        self.assertIsNone(c.setup)


if __name__ == "__main__":
    unittest.main()
