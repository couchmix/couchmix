"""Exercise console OTA notices, dialogs, picker and overlays through the real QML backend."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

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
        self.la.open_settings("timezone")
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

    def test_settings_errors_progress_cancel_and_channel(self):
        self.assertIn("Check for updates", self.rows())
        self.tap("a", 2)
        self.send.assert_any_call(cmd="update_check")
        for state, label in (("checking", "Checking for updates…"), ("downloading", "Downloading update…")):
            self.status(state=state, progress=0.25)
            self.assertIn(label, self.rows())
            self.assertIn("Cancel", self.rows())
        self.tap("a")
        self.send.assert_any_call(cmd="update_cancel")
        self.status(state="up_to_date", last_checked=1735689600)
        self.assertIn("Last checked", self.notes())
        self.status(state="error", error="Out of staging space")
        self.assertIn("Out of staging space", self.notes())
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
            self.assertEqual(self.item("updateProgress").isVisible(), state == "installing")
            if state == "installing":
                self.assertEqual(self.item("updateProgress").property("value"), 0.5)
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
        self.assertEqual(self.rows()["System slot"]["detail"], "Slot A")

    def test_suspended_game_confirmation_and_install_busy_reply(self):
        self.sup_msg({"event": "state", "state": "paused", "game": "demo"})
        self.status(state="ready", available=self.candidate)
        self.la.open_settings("updates")
        self.tap("a", 2)
        dialog = self.backend.views["dialog"]
        self.assertIn("close and save", dialog["body"])
        self.assertEqual(dialog["yes"], "Close game & Update")
        self.tap("left")
        self.tap("a")
        self.send.assert_any_call(cmd="update_apply", version=self.candidate["version"])
        self.sup_msg({"reply_to": "update_apply", "ok": False, "error": "install_in_progress"})
        self.assertIn("Wait for game downloads or deployments to finish.", self.la.toasts_said)


if __name__ == "__main__":
    unittest.main()
