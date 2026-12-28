#!/usr/bin/env python3
"""Settings in the launcher, headless (as test_launcher_ui): Settings,
the power menu, the display mode on trial, toasts that wait for a game to
leave the front, the library's place across a restart, and other screen
sizes. Against the fake library supervisor and the real couchmix-system
(system/), run in-process over a recorded TV with fake PipeWire and a
dry run for power.

Needs PySide6: in the launcher test image
(console/sim/Dockerfile.launcher), from the repo root,

  docker run --rm -v "$PWD":/repo:ro -w /repo/launcher couchmix-sim-launcher python3 -m unittest -v tests.test_settings_ui

With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "system"))
sys.path.insert(0, os.path.join(REPO, "system", "tests"))
from driver import Driver, CONSOLE, qt  # noqa: E402

sys.path.insert(0, os.path.join(CONSOLE, "tests"))

from unittest.mock import patch

from couchmix_system import device, service  # noqa: E402
from couchmix_system.service import Service  # noqa: E402
from fake_bt import FakeBt  # noqa: E402
from test_display import FakeRandr  # noqa: E402
from test_sound import HDMI0, HDMI1, FakeAudio  # noqa: E402

if qt:
    from couchmix_launcher import console
    from couchmix_launcher.console import read_place


class System:
    """couchmix-system in a thread: a recorded TV (or outs, a TV of the
    test's own), fake PipeWire, and power as a dry run whose logind says
    yes."""

    def __init__(self, tmp, sup_sock, tv="samsung-4k30", outs=None, **more):
        self.randr = FakeRandr(tv)
        if outs:
            self.randr.outs = outs
        self.audio = FakeAudio([HDMI0, HDMI1], default=HDMI1.name)
        args = types.SimpleNamespace(
            listen=os.path.join(tmp, "system.sock"), socket=sup_sock, results=tmp,
            settings=os.path.join(tmp, "settings.json"), wlr_randr="wlr-randr", wlopm="wlopm", drm=os.path.join(tmp, "no-drm"),
            kernel_cmdline=os.path.join(tmp, "no-cmdline"), power_dry_run=True, launcher_dir=os.path.join(REPO, "launcher"), console_dir=CONSOLE,
            runner_stamp=os.path.join(tmp, "no-stamp"), **more)
        self.svc = Service(args, randr=self.randr, audio=self.audio, run=self.run)
        self.svc.start()
        self.path = args.listen
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    @staticmethod
    def run(args, **kw):
        out = {"busctl": 's "yes"\n', "vcgencmd": "throttled=0x0\n",
               "labwc": "labwc 0.8.4 (+xwayland +nls +rsvg +libsfdo)\n"}.get(args[0])
        if out is None:
            raise FileNotFoundError(args[0])
        return subprocess.CompletedProcess(args, 0, out, "")

    def loop(self):
        while self.svc.running:
            self.svc.step(0.02)

    def close(self):
        self.svc.request_stop()
        self.thread.join()
        self.svc.close()

    def logged(self, kind):
        self.svc.log_f.flush()  # its thread writes the lines a moment after they're logged
        with open(os.path.join(self.svc.args.results, "system.jsonl")) as f:
            return [r for r in map(json.loads, f) if r["kind"] == kind]


@unittest.skipIf(qt is None, "needs PySide6")
class Headless(Driver, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="settings-")
        self.sock = os.path.join(self.tmp, "sup.sock")

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])

    def start_fake(self, play_seconds=0.6):
        import fake_library_supervisor as fls
        args = types.SimpleNamespace(socket=self.sock, seed="demo", play_seconds=play_seconds)
        self.fake = fls.Fake(args)
        self.fake.start()
        self.addCleanup(self.fake.close)
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)

    def ready(self, play_seconds=0.6, state=None, system=True, bt_socket=None, outs=None):
        self.start_fake(play_seconds)
        self.sys = None
        if system:
            self.sys = System(self.tmp, self.sock, outs=outs)
            self.addCleanup(self.sys.close)
        la = self.launcher(system_socket=self.sys.path if system else None, state=state, bt_socket=bt_socket)
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"
                                  and (not system or la.output() and la.sys_info), timeout=10))
        return la

    def open_settings(self):
        """From the top bar's gear, up from home's row."""
        la = self.la
        self.tap("up")
        self.tap("right", 5)
        self.assertEqual(la.bar, "gear")
        self.tap("a")
        self.assertEqual(la.screen, "settings")
        self.assertTrue(self.pump(lambda: la.storage and la.storage.get("total")))
        return la

    def to(self, section):
        """Settings' section, the focus on the sections."""
        la = self.la
        if la.pane:
            self.tap("b")
        step = [s for s, _ in la.sections()].index(section) - la.set_sel
        if step:
            self.tap("down" if step > 0 else "up", abs(step))
        self.assertEqual(la.section(), section)

    def on_screen(self, name):
        """The named item and its children fit on the screen."""
        self.draw()

        drawn = self.drawn(self.item(name))
        self.assertTrue(drawn, name)
        w, h = self.view.width(), self.view.height()
        for it, (left, top, right, bottom) in drawn:
            where = f"{name}: {it.objectName() or type(it).__name__} at {(left, top, right, bottom)}"
            self.assertTrue(left >= 0 and top >= 0 and right <= w and bottom <= h, where)

    def test_every_settings_screen(self):
        la = self.ready()
        self.tap("up")
        self.tap("right", 5)
        self.tap("a")
        self.shot("settings-tab")
        auto = la.settings_view()["groups"][0]["rows"][0]
        self.assertEqual((auto["label"], auto["detail"]), ("TV mode", "Automatic · 1920 × 1080 at 60 Hz"),
                         "couchmix-system put the 4K30 TV in 1080p60")
        self.shot("settings-display")
        self.on_screen("setPane")
        for section, _ in la.sections()[1:]:
            self.to(section)
            self.pump(timeout=0.1)
            self.shot("settings-" + section)
            self.on_screen("setPane")
            self.on_screen("setSections")
        self.to("about")
        # The facts start with how a computer finds the console:
        # couchmix-system's identity.
        facts = {r["label"]: r["detail"] for r in la.settings_view()["groups"][0]["rows"]}
        self.assertEqual(list(facts)[:3], ["Name", "Address", "Console ID"])
        self.tap("a")
        self.tap("down")
        self.tap("a")
        visible = {r["label"]: r["detail"] for r in la.settings_view()["groups"][0]["rows"]}
        self.assertIn("Launcher", visible)
        # Headless CI containers without a GPU emit a Hardware warning row at the
        # top of Technical details, pushing Throttled onto page 2; check all rows.
        facts = {r["label"]: r["detail"] for r in la.technical_rows()}
        self.assertEqual((facts["labwc"], facts["Throttled"]), ("0.8.4", "No"))

    def test_volume_and_mute_through_couchmix_system(self):
        la = self.ready()
        self.open_settings()
        self.to("sound")
        self.tap("a")  # among its settings, on the volume
        self.tap("right")
        self.tap("right")
        self.assertTrue(self.pump(lambda: la.sys["sound"]["volume"] == 90))
        self.assertEqual(self.sys.audio.levels[57], [90, False])
        self.tap("down")
        self.tap("a")  # Mute
        self.assertTrue(self.pump(lambda: la.sys["sound"]["muted"]))
        self.assertEqual(self.sys.audio.levels[57], [90, True])
        self.assertEqual(la.settings_view()["groups"][0]["rows"][0]["detail"], "Muted")
        self.shot("settings-sound-muted")
        self.tap("up")
        self.tap("left")
        self.assertTrue(self.pump(lambda: la.sys["sound"]["volume"] == 85 and not la.sys["sound"]["muted"]))

    def sound_with_bluetooth(self, board="odin2portal", saved=None):
        self.bt = FakeBt(os.path.join(self.tmp, "bt.sock"), step=0.4)
        self.addCleanup(self.bt.close)
        self.bt.audio.update(saved or {})
        with patch.object(service, "load_profile", return_value=device.profile_for(board)):
            la = self.ready(bt_socket=self.bt.path)
        self.assertTrue(self.pump(lambda: la.bt.up and self.bt.sent("list")))
        self.open_settings()
        self.to("sound")
        self.assertFalse(self.bt.sessions, "visiting Sound must not start discovery")
        return la

    def open_audio_scan(self):
        self.tap("a")
        self.tap("down", 2)  # Volume, Mute, then Pair
        self.assertEqual(self.la.pane_key, ("audiopair",))
        self.tap("a")
        self.assertEqual(self.la.screen, "audiopair")
        self.assertTrue(self.pump(lambda: self.bt.session and self.bt.session["mode"] == "audio_scan"))

    def test_bluetooth_audio_hidden_on_tv(self):
        self.sound_with_bluetooth("pi5", {"AA:BB:CC:DD:EE:01": {"name": "Speaker", "connected": True}})
        self.assertNotIn("Bluetooth audio", [g["label"] for g in self.la.settings_view()["groups"]])
        self.assertEqual(self.la.setting_acts(), [("volume",), ("mute",)])

    def test_bluetooth_audio_saved_devices_fit_and_scroll(self):
        saved = {f"AA:BB:CC:DD:EE:{i:02X}": {"name": f"Speaker {i}", "connected": i == 4, "battery": 75}
                 for i in range(5)}
        la = self.sound_with_bluetooth(saved=saved)
        self.view.resize(1280, 720)
        self.on_screen("setPane")
        first = la.settings_view()["groups"][-1]["rows"][0]
        self.assertEqual((first["label"], first["detail"]), ("Speaker 4", "Battery 75%"))
        self.tap("a")
        self.tap("down", 7)
        self.on_screen("setPane")
        group = la.settings_view()["groups"][-1]
        self.assertEqual(group["more"], "3–5 of 5")
        self.assertEqual([r["label"] for r in group["rows"] if r["focused"]], ["Speaker 3"])
        self.assertFalse(self.bt.sessions)

    def test_bluetooth_audio_back_dim_wake_and_home(self):
        la = self.sound_with_bluetooth()
        self.open_audio_scan()
        self.tap("b")
        self.assertTrue(self.pump(lambda: not self.bt.session and self.bt.sent("audio_scan_stop")))
        self.assertEqual((la.screen, la.section(), la.pane_key), ("settings", "sound", ("audiopair",)))
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.bt.session))
        self.backend.wrap(la.go_dark)("dim", 300)
        self.assertTrue(self.pump(lambda: not self.bt.session and self.backend.frozen_))
        self.tap("a")  # wakes, without selecting a device
        self.assertTrue(self.pump(lambda: self.bt.session and not self.backend.frozen_))
        self.tap("home")
        self.assertTrue(self.pump(lambda: not self.bt.session and la.screen == "home"))
        self.assertEqual(len(self.bt.sent("audio_scan_stop")), 3)
        self.assertFalse(self.bt.sent("pair_start"))

    def test_bluetooth_audio_manager_restart_and_controller_takeover(self):
        la = self.sound_with_bluetooth()
        self.open_audio_scan()
        self.bt.close()
        self.assertTrue(self.pump(lambda: not la.bt.up and self.backend.views["audiopair"]["note"] == console.NO_BT))
        bt = FakeBt(self.bt.path)
        self.addCleanup(bt.close)
        self.assertTrue(self.pump(lambda: bt.sent("audio_scan_start")))
        with patch.object(console, "NO_PAD_GRACE_S", 0.05):
            self.input({"event": "pads", "pads": []})
            self.assertTrue(self.pump(lambda: la.screen == "pairing" and bt.sent("pair_start")))
        commands = [m["cmd"] for m in bt.cmds if m["cmd"] in ("audio_scan_start", "audio_scan_stop", "pair_start")]
        self.assertEqual(commands, ["audio_scan_start", "audio_scan_stop", "pair_start"])
        self.assertEqual(bt.describe()["mode"], "pair")

    def test_bluetooth_audio_scan_select_retry_and_controller_isolation(self):
        la = self.sound_with_bluetooth()
        self.view.resize(1280, 720)
        self.open_audio_scan()
        bt = self.bt
        chosen = "AA:BB:CC:DD:EE:07"
        bt.advertise_audio("AA:BB:CC:DD:EE:08", "Too far", -95)
        for i in range(1, 7):
            bt.advertise_audio(f"AA:BB:CC:DD:EE:{i:02X}", f"Speaker {i}", -30 - i)
        bt.advertise_audio(chosen, "Couch Buds", -60, failure="pair_failed")
        self.assertTrue(self.pump(lambda: self.backend.views["audiopair"].get("total") == 7))
        self.tap("down", 6)
        self.on_screen("audioPairPage")
        view = self.backend.views["audiopair"]
        self.assertEqual(view["rows"][view["index"]]["address"], chosen)
        self.assertTrue(self.item("audioPairMore").property("text").endswith("of 7"))
        self.assertFalse(bt.sent("pair_device"))
        self.tap("a", 2)  # repeated activation must not start another pair
        self.assertTrue(self.pump(lambda: any(r["error"] for r in self.backend.views["audiopair"]["rows"])))
        self.assertEqual([m["address"] for m in bt.sent("pair_device")], [chosen])
        failed = self.backend.views["audiopair"]["rows"][-1]
        self.assertEqual(failed["name"], "Couch Buds")
        self.shot("audio-pair-retry")
        statuses = [item.property("text") for item, _ in self.drawn(self.item("audioPairRows"))
                    if item.objectName() == "audioPairRowStatus"]
        self.assertIn(failed["error"], statuses)
        bt.advertise_audio(chosen, "Couch Buds", -60)
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.screen == "settings" and la.bt_audio))
        self.assertEqual(la.section(), "sound")
        self.assertTrue(any("Connected to Couch Buds" in text for text in la.toasts_said))
        self.assertEqual(list(bt.audio), [chosen])
        self.assertIsNone(bt.session)
        self.to("controllers")
        self.assertEqual(la.bt_pads, [])
        self.assertNotIn("Couch Buds", [r["label"] for g in la.settings_view()["groups"] for r in g["rows"]])
        # A connected headset is neither a controller nor a remembered pad.
        with patch.object(console, "NO_PAD_GRACE_S", 0.05):
            self.input({"event": "pads", "pads": []})
            self.assertTrue(self.pump(lambda: la.screen == "pairing" and bt.sent("pair_start")))
        self.assertEqual(self.item("pairLine").property("text"), console.PAIR_LINE)

    def test_appearance_changes_theme_immediately_and_survives_restart(self):
        state = os.path.join(self.tmp, "launcher-state.json")
        la = self.ready(state=state, system=False)
        self.backend.setLocalHour(12)
        self.assertEqual(self.view.rootObject().property("ground").name(), "#f4f5f7")
        self.open_settings()
        self.tap("a")  # Screen off after, with no TV modes available
        self.tap("down")
        self.tap("a")
        self.tap("down", 2)  # Midnight
        self.tap("a")
        self.assertEqual(self.backend.views["theme"]["ground"], "#101527")
        self.pump(timeout=0.1)
        self.assertEqual(self.view.rootObject().property("ground").name(), "#101527")
        self.shot("settings-appearance-dark")
        self.assertTrue(self.pump(lambda: (read_place(state) or {}).get("background") == "dark", timeout=2))
        self.tap("b")
        self.tap("b")
        self.tap("b")
        self.assertEqual(la.screen, "home")
        self.shot("home-dark")
        self.close_launcher()
        la = self.launcher(state=state)
        self.assertEqual(self.view.rootObject().property("ground").name(), "#101527", "dark from the first frame")

    def test_background_previews_in_place_and_cancel_restores_the_page(self):
        la = self.ready(system=False)
        self.backend.setLocalHour(12)
        self.view.resize(1280, 720)
        self.input({"event": "pads", "pads": [dict(self.PAD, layout="playstation")]})
        self.open_settings()
        self.tap("a")
        self.tap("down", 2)
        self.tap("a")
        self.assertFalse(self.item("setPane").isVisible())
        self.on_screen("picker")
        picker = self.backend.views["picker"]
        self.assertEqual((picker["apply"], picker["cancel"]), ("×", "○"))
        self.tap("left", 2)
        self.assertEqual(self.item("wallpaperPercent").property("text"), "45%")
        wallpaper = self.item("wallpaper")
        previews = []
        for i, key in enumerate(("waves", "cover", "dots", "flat")):
            if i:
                self.tap("down")
            self.assertEqual(wallpaper.property("pattern"), key)
            self.assertEqual(wallpaper.property("active"), key != "flat")
            self.assertEqual(self.item("wallpaperStrength").isVisible(), key != "flat")
            preview = self.draw().copy(0, 0, 350, 720)
            self.assertNotIn(preview, previews, key)
            previews.append(preview)
        self.assertEqual(previews[-1].pixelColor(25, 660).name(), "#f4f5f7")
        self.tap("b")
        self.assertTrue(self.item("setPane").isVisible())
        self.assertEqual((wallpaper.property("pattern"), wallpaper.property("strength")), ("waves", 55))
        self.tap("a")
        self.tap("down", 2)
        self.tap("right")
        self.tap("a")
        self.tap("home")
        self.backend.setLocalHour(23)
        self.assertEqual((la.screen, wallpaper.property("pattern"), wallpaper.property("strength")), ("home", "dots", 60))
        self.assertFalse(self.item("wallpaperArt").property("day"))

    def test_restart_from_settings_is_a_dry_run_here(self):
        la = self.ready()
        self.open_settings()
        self.to("system")
        self.tap("a")
        self.tap("down", la.setting_acts().index(("power", "reboot")))
        self.tap("a")
        self.assertEqual(self.backend.views["dialog"]["title"], "Restart the console?")
        self.assertEqual(self.backend.views["dialog"]["focus"], "no", "on Cancel")
        self.shot("settings-restart-confirm")
        self.tap("left")
        self.assertEqual(self.backend.views["dialog"]["focus"], "yes")
        self.shot("settings-restart-confirm-yes")
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.logged("toast") and self.logged("toast")[-1]["text"].startswith(
            "Dry run, so no restart")))
        self.assertTrue([r for r in self.logged("power_press") if r["action"] == "reboot"])
        self.assertEqual(self.sys.logged("power_called")[-1]["state"], "dry_run")
        self.assertIsNone(la.powering)

    def test_the_restarting_screen(self):
        la = self.ready()
        self.backend.wrap(la.on_system)({"event": "system", "display": {}, "sound": {},
                                         "power": {"action": "reboot", "state": "quitting"}})
        self.assertTrue(self.item("powerGoing").isVisible())
        self.shot("power-restarting")
        self.tap("right")
        self.assertEqual(la.row_index(), 0, "nothing to choose while it goes")

    def test_power_menu_from_the_power_button(self):
        la = self.ready()
        self.input({"event": "press", "action": "home", "slot": 0, "key": "test-pad", "via": "button",
                    "sent": None})
        self.pump(timeout=2.5)
        self.input({"event": "release", "action": "home", "slot": 0, "key": "test-pad"})
        self.assertFalse(la.power_menu, "Home held is nothing now")
        self.backend.wrap(la.power_pressed)()
        self.assertTrue(self.item("powerMenu").isVisible())
        self.assertEqual(la.power_view()["focus"], 2, "on Cancel")
        self.shot("power-menu")
        self.tap("up")
        self.tap("a")
        self.assertEqual(self.backend.views["dialog"]["title"], "Shut down the console?")
        self.shot("power-shutdown-confirm")
        self.tap("b")
        self.assertEqual(self.backend.views["dialog"], {})

    def test_restart_over_a_paused_game_quits_it_first(self):
        """The power button during a game: it suspends the game (as Home
        does), the power menu comes up over home, and Restart has
        couchmix-system quit the game before it would call logind."""
        la = self.ready(play_seconds=30)
        # The fake's starfield-racer has said it's downloading (from 0.8 s in).
        self.assertTrue(self.pump(lambda: any(d.get("state") == "downloading" for d in la.downloads.values())))
        self.tap("a")  # Probe starts
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.backend.wrap(la.power_pressed)()
        self.assertTrue(self.pump(lambda: la.state == "paused" and la.look() == "content" and la.power_menu))
        self.assertEqual(la.screen, "home")
        self.shot("power-menu-over-game")
        self.tap("up", 2)
        self.tap("a")  # Restart
        self.assertEqual(self.backend.views["dialog"]["body"],
                         "The game is saved and closed first. Starfield Racer stops downloading. "
                         "It comes back on by itself.")
        self.shot("power-restart-confirm-over-game")
        self.tap("left")  # off Cancel
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "idle", timeout=8))
        self.assertTrue(self.pump(lambda: self.sys.logged("power_called")))
        self.assertEqual(self.sys.logged("power_go")[0]["why"], "game_quit")
        self.assertTrue(self.logged("save_seen"), "the game saved on its way out")
        self.assertTrue(self.pump(lambda: la.powering is None))

    def test_toasts_wait_for_the_game_to_leave_the_front(self):
        la = self.ready(play_seconds=1.5, system=False)
        self.tap("a")  # Probe starts
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.input({"event": "pads", "pads": [dict(self.PAD), dict(self.PAD, key="p2", slot=1, name="DualSense")]})
        self.pump(timeout=0.3)
        self.assertEqual(la.toasts_said[-1], "DualSense (player 2) connected.")
        self.assertEqual(self.backend.views.get("toast"), "", "not over the game")
        self.assertTrue(self.pump(lambda: la.state == "idle", timeout=5))
        self.assertTrue(self.pump(lambda: self.backend.views.get("toast") == "DualSense (player 2) connected."))
        self.shot("toast-after-game")

    def test_idle_game_hands_off_to_the_black_launcher_then_wakes_paused(self):
        from test_console import Sock

        la = self.ready(play_seconds=60)
        la.inp = Sock()  # the driver injects input without a service
        b = self.backend
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "running" and b.frozen_))
        game = la.game
        swaps = b.frames.count

        def idle(seconds):
            la.active_at = la.idle_since = la.clock() - seconds
            b.wrap(la.check_sleep)()

        idle(301)
        self.assertTrue(b.gameDimmed)
        self.assertEqual((b.sleep, b.frames.count), ("awake", swaps))
        idle(3601)
        self.assertTrue(self.pump(lambda: la.state == "paused" and b.frozen_ and la.dark_sent))
        self.assertFalse(b.gameDimmed)
        self.assertEqual(self.item("veil").opacity(), 1.0)
        self.assertEqual(la.inp.last("screen"), {"cmd": "screen", "asleep": True})
        self.tap("a")
        self.assertTrue(self.pump(lambda: not b.frozen_ and la.sleep == "awake"))
        self.assertEqual((la.state, la.screen, la.game), ("paused", "home", game))
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "running" and b.frozen_))
        self.assertFalse(b.gameDimmed)

    def test_low_storage(self):
        la = self.ready(system=False)
        self.sup_msg({"reply_to": "storage", "ok": True, "free": 700_000_000, "total": 30_000_000_000,
                      "reserve": 256 << 20, "games_bytes": 28_000_000_000, "saves_bytes": 40_000_000})
        self.assertTrue(self.pump(lambda: (self.backend.views.get("toast") or "").startswith("Storage is almost")))
        self.shot("home-low-storage")
        self.tap("up")
        self.tap("right", 5)
        self.tap("a")
        self.to("storage")
        # Settings asked the (fake) supervisor again, and it has room: low
        # again, with every row Storage can show, and Manage games under
        # them still on screen.
        self.pump(timeout=0.2)
        self.sup_msg({"reply_to": "storage", "ok": True, "free": 700_000_000, "total": 30_000_000_000,
                      "reserve": 256 << 20, "games_bytes": 28_000_000_000, "saves_bytes": 40_000_000,
                      "data_bytes": 900_000_000, "downloads_bytes": 300_000_000, "caches_bytes": 21_000_000})
        self.pump(timeout=0.1)
        self.shot("settings-storage-low")
        self.assertEqual(la.settings_view()["groups"][0]["note"],
                         "Low storage. Delete a game to free space.")
        self.assertEqual(len(la.settings_view()["groups"][0]["rows"]), 8)
        self.on_screen("setPane")
        self.check_note(warning=True)

    def test_without_couchmix_system(self):
        la = self.ready(system=False)
        la.open_settings()
        self.pump(timeout=0.1)
        self.shot("settings-no-system")
        self.tap("a")  # Display without a TV mode row
        self.assertEqual(la.pane_key, ("screen_off",))

    def test_the_place_survives_a_restart(self):
        state = os.path.join(self.tmp, "launcher-state.json")
        la = self.ready(state=state, system=False)
        self.tap("right", 3)
        index = la.row_index()
        self.assertEqual(self.shelf_index(), 3)
        self.assertTrue(self.pump(lambda: (read_place(state) or {}).get("index") == index, timeout=2))
        self.shot("place-before-restart")
        self.close_launcher()
        la = self.launcher(state=state)
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        self.assertEqual((la.row_index(), self.shelf_index()), (index, index))
        self.shot("place-after-restart")

    def test_other_screen_sizes(self):
        """The launcher scales to the mode: 720p, and a 4:3 PC mode where it
        scales by the width."""
        la = self.ready()
        for w, h in ((1280, 720), (1024, 768)):
            self.view.resize(w, h)
            la.set_screen("home")
            self.pump(timeout=0.2)
            self.shot(f"home-{w}x{h}")
            left, top, right, bottom = self.box(self.item("topBar"))
            self.assertTrue(left >= 0 and right <= w and bottom <= h, (w, h))
            la.open_settings()
            self.pump(timeout=0.2)
            self.shot(f"settings-{w}x{h}")
            self.on_screen("setPane")
            self.tap("b")
        self.view.resize(1920, 1080)

    def check_note(self, *, warning):
        drawn = self.drawn(self.item("setPane"))
        (note, bounds), = [(it, box) for it, box in drawn if it.objectName() == "setNote"]
        self.assertEqual(self.box(note), bounds)
        self.assertFalse(note.property("truncated"))
        self.assertEqual(note.property("color").name(), self.backend.views["theme"]["coral" if warning else "muted"].lower())
        label = next(it for it, _ in drawn if it.objectName() == "setRowLabel")
        self.assertAlmostEqual(bounds[0] + note.property("leftPadding"), self.box(label)[0], delta=1)
        return note

    def test_system_hints_keep_power_rows_together_as_focus_moves(self):
        la = self.ready()
        self.open_settings()
        la.sys["device"].update(internal_panel=True, can_suspend=True, can_firmware_setup=False)
        la.docked = True
        la.tz = dict(zone="America/Argentina/Catamarca", city="San Fernando del Valle de Catamarca",
                     country="Argentina", auto=False, how="looked_up")
        self.backend.wrap(la.select_section)("system")

        def check(expected):
            frame = self.draw()
            drawn = self.drawn(self.item("setPane"))
            hints = [it for it, _ in drawn if it.objectName() == "setRowHint"]
            self.assertEqual([it.property("text") for it in hints], [expected] if expected else [])
            rows = {it.property("text"): it.parentItem().parentItem()
                    for it, _ in drawn if it.objectName() == "setRowLabel"}
            power = [rows[key] for key in ("Auto shut down", "Sleep", "Restart", "Shut down")]
            for above, below in zip(power, power[1:]):
                self.assertTrue(above.property("joinedBelow") and below.property("joinedAbove"))
                self.assertAlmostEqual(above.height(), below.height())
                self.assertAlmostEqual(above.y() + above.height(), below.y())
            if hints:
                row = next(row for row in rows.values() if row.property("focused"))
                hint = self.box(hints[0])
                self.assertLessEqual(hint[3], self.box(row)[3])
                parts = {it.objectName(): box for it, box in self.drawn(row)}
                self.assertGreaterEqual(hint[1] - parts["setRowLabel"][3], 10 * row.property("u"))
                detail = parts["setRowDetail"]
                self.assertTrue(hint[2] < detail[0] or hint[1] > detail[3])
                # Compare visible letters, since centered font boxes can still
                # leave the hint crowded against the bottom of the highlight.
                _, top, _, bottom = map(round, parts["ringFill"])
                ink = row.property("labelColor").lightness()
                xs = range(round(hint[0]), round(min(hint[2], detail[0])))
                ys = [y for y in range(top, bottom) if any(
                    abs(frame.pixelColor(x, y).lightness() - ink) < 35 for x in xs)]
                self.assertTrue(ys)
                above, below = ys[0] - top, bottom - ys[-1] - 1
                self.assertGreaterEqual(min(above, below), 20 * row.property("u"))
                self.assertAlmostEqual(above, below, delta=2)
            # The highlight scales around the row's vertical center.
            return {key: round(sum(self.box(row)[1::2]) / 2) for key, row in rows.items()}

        centers = check("")
        self.tap("right")
        self.assertEqual(check("Detected from your internet connection."), centers)
        self.tap("down")
        docked_hint = "Auto sleep pauses when docked so wireless controllers can wake the TV."
        self.assertEqual(check(docked_hint), centers)
        self.tap("down")
        self.assertEqual(check(""), centers)
        self.tap("up")
        self.assertEqual(check(docked_hint), centers)
        # Change the display mode with the same hint still visible.
        self.view.resize(1280, 720)
        centers = check(docked_hint)
        self.tap("down")
        self.assertEqual(check(""), centers)

    def test_restrictions_note_fits_below_all_seven_actions(self):
        la = self.ready()
        la.controls = True
        self.backend.wrap(la.open_settings)("parent")
        for size, mode in (((1920, 1080), "light"), ((1280, 720), "dark")):
            self.look(mode)
            self.view.resize(*size)
            self.draw()
            self.assertEqual(len(la.setting_acts()), 7)
            note = self.check_note(warning=False)
            self.assertIn("offline", note.property("text"))
            self.assertEqual(note.property("lineCount"), 1, size)

    def test_system_scroll_keeps_the_focused_control_in_view(self):
        la = self.ready()
        self.view.resize(1280, 720)
        self.open_settings()
        self.to("system")
        # A docked handheld adds Sleep, a power notice and a firmware action.
        la.sys["device"].update(internal_panel=True, can_suspend=True, can_firmware_setup=True)
        self.assertTrue(la.is_docked())
        self.tap("right")
        moves = len(la.setting_acts()) - 1
        for direction in ("down", "up"):
            self.tap(direction, moves)
            if direction == "down":
                self.assertEqual(la.pane_key, ("development",))
            self.shot(f"settings-system-{direction}-720p")
            self.on_screen("setHints")
            label = next(row["label"] for g in la.settings_view()["groups"] for row in g["rows"] if row["focused"])
            boxes = [(self.box(it), bounds) for it, bounds in self.drawn(self.item("setPane"))
                     if it.objectName() == "setRowLabel" and it.property("text") == label]
            self.assertEqual(len(boxes), 1, label)
            full, visible = boxes[0]
            self.assertEqual(full, visible, label)

    def test_stick_lights_settings_and_picker_render_on_screen(self):
        """Settings > Controllers renders Stick lights swatches, slider, and picker
        cleanly on screen even with four connected controllers."""
        leds_dir = os.path.join(self.tmp, "leds")
        profile = device.profile_for("odin2portal")
        for name in profile["leds"]["stick_lights"]["devices"]:
            d = os.path.join(leds_dir, name)
            os.makedirs(d, exist_ok=True)
            for fname, text in (("brightness", "0\n"), ("max_brightness", "255\n"),
                                ("multi_index", "blue green red\n"), ("multi_intensity", "255 255 255\n")):
                with open(os.path.join(d, fname), "w", encoding="utf-8") as f:
                    f.write(text)

        self.start_fake()
        with patch.object(service, "load_profile", return_value=profile):
            self.sys = System(self.tmp, self.sock, leds=leds_dir)
        self.addCleanup(self.sys.close)
        la = self.launcher(system_socket=self.sys.path)
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"
                                  and la.sys.get("stick_lights") is not None, timeout=10))
        # Simulate 4 connected controllers to stress-test vertical fit in Controllers.
        la.pads = [{"key": f"pad{i}", "name": f"Controller {i + 1}", "slot": i} for i in range(4)]
        la.open_settings("controllers")
        self.pump(timeout=0.2)
        self.on_screen("setPane")

        # Enter Controllers -> move to Stick lights Color -> open picker.
        self.tap("a")
        for _ in range(10):
            if any(r["focused"] and r["label"] == "Color" for g in la.settings_view()["groups"] for r in g["rows"]):
                break
            self.tap("down")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.picker_view().get("title") == "Stick lights", timeout=2))
        self.on_screen("picker")
        picker_swatches = [it for it, _ in self.drawn(self.item("picker")) if it.objectName() == "pickerSwatch"]
        self.assertTrue(picker_swatches, "color rows draw swatches in the picker")

        # Pick Orange -> lights turn on in sysfs, swatch & Brightness bar render on screen.
        self.tap("down")
        self.tap("a")
        self.assertTrue(self.pump(lambda: (la.sys.get("stick_lights") or {}).get("enabled") is True, timeout=3))
        self.on_screen("setPane")
        row_swatches = [it for it, _ in self.drawn(self.item("setPane")) if it.objectName() == "setRowSwatch"]
        self.assertEqual(len(row_swatches), 1)
        with open(os.path.join(leds_dir, "rgb:l1", "multi_intensity"), encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "44 107 255")

        # Step brightness up -> updates sysfs and stays on screen.
        self.tap("down")
        self.tap("right")
        self.assertTrue(self.pump(lambda: (la.sys.get("stick_lights") or {}).get("brightness") == 55, timeout=3))
        self.on_screen("setPane")

    def test_settings_display_4k60_hint_follows_mode_focus(self):
        from couchmix_system.display import Mode, Output
        modes = [Mode(3840, 2160, 60000), Mode(1920, 1080, 60000), Mode(1280, 720, 60000)]
        la = self.ready(outs=[Output("HDMI-A-1", "LG", "OLED65C4", None, True, modes, modes[0], modes[0])])
        self.sup_msg({
            "event": "hardware_changed",
            "hardware": {
                "arch": "amd64", "memory_total_mb": 15872, "memory_max_mb": 15360,
                "graphics": {"gles": "3.2", "vulkan": "1.4"},
                "gpu_tier": 4, "cpu_tier": 3, "bench_needed": False, "software_gpu": False,
            },
        })
        self.open_settings()

        def check_hint(text=None):
            self.on_screen("setPane")
            items = [it for it, _ in self.drawn(self.item("setPane"))
                     if it.objectName() in ("setRowHint", "setNote")]
            self.assertEqual([it.objectName() for it in items], ["setRowHint"] if text else [])
            if text:
                hint, = items
                self.assertIn(text, hint.property("text"))
                self.assertFalse(hint.property("truncated"))
                self.assertEqual(hint.property("lineCount"), 1)

        check_hint()  # Focus starts on the Display section.
        self.tap("right")
        for theme in ("light", "dark"):
            self.look(theme)
            self.assertEqual(la.pane_key, ("modes",))
            check_hint("4K at 60 Hz")
            self.shot(f"settings-display-4k60-{theme}")
            self.tap("down")  # Screen off after
            check_hint("Games pause first, after 1 hour idle.")
            self.shot(f"settings-display-4k60-unfocused-{theme}")
            self.tap("up")
        self.view.resize(1280, 720)
        check_hint("4K at 60 Hz")
        self.tap("b")
        check_hint()


if __name__ == "__main__":
    unittest.main()
