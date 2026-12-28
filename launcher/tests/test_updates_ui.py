"""Exercise console OTA notices, dialogs, picker and overlays through the real QML backend."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(__file__))
from driver import Driver, qt


@unittest.skipIf(qt is None, "needs PySide6")
class UpdatesUI(Driver, unittest.TestCase):
    base = {"eligible": True, "state": "idle", "active_slot": "A", "current_version": "1.2.0", "channel": "stable"}
    candidate = {"version": "1.3.0", "notes": "Restores HDMI audio."}

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = directory.name
        self.sock = str(Path(self.tmp, "no-supervisor.sock"))
        self.launcher(state=str(Path(self.tmp, "launcher-state.json")))
        self.send = Mock(return_value=True)
        self.la.sup.send = self.send
        self.sup_msg({"reply_to": "status", "ok": True, "state": "idle", "update": self.base})
        self.la.open_settings("system")
        self.tap("down")
        self.assertEqual(self.la.section(), "updates")
        self.send.assert_any_call(cmd="update_status")

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])

    def status(self, **changes):
        self.sup_msg({"event": "system_update", "update": {**self.base, **changes}})
        self.backend.refresh()

    def rows(self):
        return {row["label"]: row for group in self.backend.views["settings"]["groups"] for row in group["rows"]}

    def notes(self):
        return " ".join(group["note"] for group in self.backend.views["settings"]["groups"])

    def test_pre_release_hint_only_appears_when_its_row_has_focus(self):
        self.la.has_library = True
        self.status(state="error", error="Out of staging space")

        def check(shown):
            self.draw()
            drawn = self.drawn(self.item("setPane"))
            self.assertIn("Out of staging space", [it.property("text") for it, _ in drawn if it.objectName() == "setNote"])
            rows = [it.parentItem().parentItem() for it, _ in drawn if it.objectName() == "setRowLabel"]
            self.assertEqual(len({row.height() for row in rows}), 1)
            hints = [it for it, _ in drawn if it.objectName() == "setRowHint"]
            self.assertEqual([it.property("text") for it in hints], ["Override in Game info → Details."] if shown else [])
            if shown:
                label = next(it for it, _ in drawn if it.objectName() == "setRowLabel" and it.property("text") == "Pre-releases")
                self.assertAlmostEqual(self.box(hints[0])[0], self.box(label)[0], delta=1)
                self.assertGreater(self.box(hints[0])[1], self.box(label)[3])

        check(False)  # sidebar
        self.tap("right")
        check(False)  # Check for updates
        self.tap("down", 2)
        check(True)
        self.tap("a")
        check(False)  # picker
        self.tap("b")
        check(True)
        self.tap("up")
        check(False)  # Update channel

    def test_pre_release_highlight_fits_below_long_update_notices(self):
        self.la.has_library = True
        self.status(state="error", error="Out of staging space. " * 16,
                    rollback_target={"version": "1.1.0", "slot": "B"},
                    rollback={"failed_version": "1.3.1", "rolled_back_to": "1.2.0", "seen": False})
        self.tap("right")
        self.tap("down", len(self.la.setting_acts()) - 1)
        self.assertEqual(self.la.pane_key, ("channel_default",))
        self.draw()
        (fill, visible), = [(it, box) for it, box in self.drawn(self.item("setPane")) if it.objectName() == "ringFill"]
        self.assertEqual(self.box(fill), visible)

    def test_settings_errors_progress_cancel_and_channel(self):
        self.assertIn("Check for updates", self.rows())
        self.tap("a", 2)
        self.send.assert_any_call(cmd="update_check")
        self.status(state="checking")
        self.assertEqual(self.rows()["Cancel"]["detail"], "Checking for updates…")
        self.assertEqual(self.la.pane_key, ("update_cancel",))
        self.status(state="downloading", progress=0.25)
        self.assertEqual(list(self.rows()), ["Cancel download", "Update channel"])
        self.assertTrue(self.rows()["Cancel download"]["focused"])
        self.assertEqual(self.rows()["Cancel download"]["detail"], "25%")
        self.tap("a")
        self.send.assert_any_call(cmd="update_cancel")
        self.status(state="up_to_date", last_checked=1735689600)
        self.assertIn("Last checked", self.notes())
        self.status(state="error", error="Out of staging space")
        self.assertIn("Out of staging space", self.notes())
        self.assertEqual(self.backend.views["settings"]["groups"][0]["tone"], "bad")
        self.tap("down")
        self.tap("a")
        picker = self.backend.views["picker"]
        self.assertEqual(picker["title"], "Console update channel")
        self.assertEqual([row["label"] for row in picker["rows"]], ["Stable", "Beta"])
        self.tap("down")
        self.tap("a")
        self.send.assert_any_call(cmd="update_set_channel", channel="beta")
        self.status(channel="beta")
        self.assertEqual(self.rows()["Update channel"]["detail"], "Beta")
        self.status(eligible=False, reason="dev_override")
        self.assertFalse(self.rows())
        self.assertIn("deployed code", self.notes())
        self.assertEqual(self.backend.views["settings"]["groups"][0]["tone"], "muted")

    def test_download_bar_stays_inside_cancel_as_focus_moves(self):
        self.la.has_library = True
        self.view.resize(800, 480)
        self.status(state="downloading")
        self.assertEqual(self.rows()["Cancel download"]["detail"], "0%")

        def check(mode, progress):
            self.look(mode)
            self.status(state="downloading", progress=progress)
            self.shot(f"update-download-{mode}")
            (track,) = [it for it, _ in self.drawn(self.item("setPane")) if it.objectName() == "setRowTrack"]
            button = track.parentItem().parentItem()
            parts = {it.objectName(): it for it, _ in self.drawn(button)}
            label, detail = parts["setRowLabel"], parts["setRowDetail"]
            self.assertEqual(label.property("text"), "Cancel download")
            self.assertEqual(detail.property("text"), f"{progress:.0%}")
            self.assertLess(self.box(label)[2], self.box(track)[0])
            self.assertLess(self.box(track)[2], self.box(detail)[0])
            self.assertAlmostEqual(parts["setRowLevel"].width(), track.width() * progress)
            self.assertLess(self.box(track)[3], self.box(button)[3])

        self.tap("right")
        check("light", 0.57)
        self.tap("down")
        check("dark", 1)
        self.assertEqual(self.la.pane_key, ("update_channel",))
        self.status(state="ready", available=self.candidate)
        self.draw()
        self.assertFalse(any(it.objectName() == "setRowTrack" for it, _ in self.drawn(self.item("setPane"))))

    def test_confirmation_and_hidden_controls_during_install_and_trial(self):
        self.status(state="ready", available=self.candidate)
        self.assertIn(self.candidate["notes"], self.notes())
        self.status(state="ready", available=self.candidate, error="Game is still saving.")
        self.assertIn("Game is still saving.", self.notes())
        self.tap("a", 2)
        dialog = self.backend.views["dialog"]
        self.assertEqual((dialog["title"], dialog["focus"]), ("Update to v1.3.0?", "no"))
        self.assertTrue(self.item("dialogBox").isVisible())
        self.tap("a")  # Cancel is the initial focus.
        self.assertFalse(self.la.confirm)
        self.tap("a")
        self.tap("left")
        self.tap("a")
        self.send.assert_any_call(cmd="update_apply", version="1.3.0")
        self.tap("a")  # A second press before install status arrives can reopen the question.
        self.status(state="ready", available={**self.candidate, "version": "1.3.1"})
        self.assertFalse(self.la.confirm)
        for state, title in (("installing", "Installing update"), ("rebooting", "Rebooting to update…"),
                             ("verifying", "Finishing update…")):
            self.status(state=state, progress=0.5)
            self.assertEqual(self.backend.views["powerScreen"]["title"], title)
            self.assertTrue(self.item("powerGoing").isVisible())
            ring = self.item("updateProgress")
            self.assertTrue(ring.isVisible())
            self.assertEqual(ring.property("progress"), 0.5 if state == "installing" else -1)
            self.assertEqual("50%" in self.backend.views["powerScreen"]["detail"], state == "installing")
            self.assertEqual("progress" in self.backend.anims, state != "installing")
            self.assertFalse(self.la.confirm)
            self.send.reset_mock()
            self.tap("a")
            self.tap("b")
            self.tap("home")
            self.assertEqual(self.la.section(), "updates")
            self.assertEqual(self.la.screen, "settings")
            self.assertFalse(self.la.confirm)
            self.assertFalse(self.la.idle_applies())
            self.send.assert_not_called()
        self.status()
        self.assertFalse(self.item("powerGoing").isVisible())
        self.assertNotIn("progress", self.backend.anims)

    def test_finishing_update_keeps_wallpaper_and_holds_notices(self):
        self.status(state="verifying")
        self.backend.wrap(self.la.say)("Controller connected.")
        self.assertFalse(self.backend.toast_timer.isActive())
        self.assertFalse(self.item("toast").isVisible())
        self.assertFalse(self.item("topBar").isVisible())
        self.assertFalse(self.item("setPane").isVisible())
        self.assertTrue(self.item("wallpaperArt").isVisible())
        self.assertEqual(self.item("powerGoing").property("color").alpha(), 0)
        self.assertIn("final checks", self.backend.views["powerScreen"]["detail"])
        ring = self.item("updateProgress")
        angle = ring.rotation()
        self.assertTrue(self.pump(lambda: ring.rotation() != angle))
        for mode, brand, size in (("light", "emerald", (1280, 720)), ("dark", "lilac", (800, 480))):
            self.view.resize(*size)
            self.look(mode)
            self.shot(f"update-verifying-{mode}")
            mark = self.item("updateMark")
            self.assertTrue(mark.isVisible())
            self.assertEqual(mark.property("source").fileName(), f"couchmix-{brand}.png")
            for item, (left, top, right, bottom) in self.drawn(self.item("powerGoing")):
                self.assertTrue(0 <= left < right <= size[0] and 0 <= top < bottom <= size[1], item)
        self.status()
        self.assertTrue(self.item("setPane").isVisible())
        self.assertTrue(self.pump(lambda: self.item("toast").isVisible()))
        self.assertEqual(self.item("toastText").property("text"), "Controller connected.")

    def test_verification_replaces_pairing_immediately(self):
        self.la.open_pairing("no_controller")
        self.draw()
        self.assertTrue(self.item("pairPage").isVisible())
        self.status(state="verifying")
        self.assertFalse(self.item("pairPage").isVisible())
        self.assertTrue(self.item("updateMark").isVisible())
        self.status()
        self.assertTrue(self.pump(lambda: self.item("pairPage").isVisible()))

    def test_verification_ring_pauses_during_the_performance_test(self):
        self.tap("home")
        self.sup_msg({"reply_to": "status", "ok": True, "state": "idle",
                      "hardware": {"bench_needed": True}, "update": {**self.base, "state": "verifying"}})
        self.assertEqual(self.la.screen, "hwbench")
        self.assertTrue(self.item("updateMark").isVisible())
        self.assertNotIn("progress", self.backend.anims)
        self.sup_msg({"event": "hardware_bench", "state": "done", "hardware": {"bench_needed": False}})
        self.assertIn("progress", self.backend.anims)

    def test_notices_rollback_and_about(self):
        self.sup_msg({"event": "state", "state": "running", "game": "demo"})
        self.status(state="ready", available=self.candidate)
        notice = "Couchmix v1.3.0 is ready to install in Settings."
        self.assertNotIn(notice, self.la.toasts_said)
        self.sup_msg({"event": "state", "state": "idle"})
        self.status(state="ready", available=self.candidate)
        self.assertEqual(self.la.toasts_said.count(notice), 1)
        self.la.open_settings("updates")
        rollback = {"failed_version": "1.3.1", "rolled_back_to": "1.2.0", "seen": False}
        previous = {"version": "1.1.0", "slot": "B"}
        self.status(rollback=rollback, rollback_target=previous)
        banner = self.la.rollback_text(rollback)
        self.assertIn(banner, self.notes())
        self.assertIn(banner, self.la.toasts_said)
        self.la.save_place()
        self.la.rollback_notified = None
        self.la.restore_place()
        self.status(rollback=rollback, rollback_target=previous)
        self.assertEqual(self.la.toasts_said.count(banner), 1)
        self.tap("a")
        self.tap("down", 2)
        self.tap("a")
        self.assertEqual(self.backend.views["dialog"]["title"], "Roll back to v1.1.0?")
        self.tap("left")
        self.tap("a")
        self.send.assert_any_call(cmd="update_rollback", version="1.1.0")
        self.tap("down")
        self.tap("a")
        self.send.assert_any_call(cmd="update_ack_rollback")
        self.status(rollback={**rollback, "seen": True})
        self.assertNotIn(banner, self.notes())
        self.la.system.up = True
        self.la.open_settings("about")
        self.backend.refresh()
        self.assertEqual(self.rows()["Version"]["detail"], "v1.2.0")
        self.assertNotIn("System slot", self.rows())
        self.tap("a")
        self.tap("down")
        self.tap("a")
        self.assertEqual(self.rows()["System slot"]["detail"], "Slot A")

    def test_suspended_game_confirmation_and_install_busy_reply(self):
        self.sup_msg({"event": "state", "state": "paused", "game": "demo"})
        self.status(state="ready", available=self.candidate)
        self.la.open_settings("updates")
        self.tap("a", 2)
        dialog = self.backend.views["dialog"]
        self.assertIn("is saved and closed before the console reboots.", dialog["body"])
        self.assertEqual(dialog["yes"], "Close game & Update")
        with patch.object(self.la, "profile", "@guest"):
            self.backend.refresh()
            self.assertIn("is closed before the console reboots. Guest progress isn't saved.",
                          self.backend.views["dialog"]["body"])
        self.tap("left")
        self.tap("a")
        self.send.assert_any_call(cmd="update_apply", version=self.candidate["version"])
        self.sup_msg({"reply_to": "update_apply", "ok": False, "error": "install_in_progress"})
        self.assertIn("Wait for game downloads or deployments to finish.", self.la.toasts_said)


if __name__ == "__main__":
    unittest.main()
