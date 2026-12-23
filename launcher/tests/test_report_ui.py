"""Pad controls and rendered report prompts, using a local reporter socket only."""

import json
from pathlib import Path
import socket
import tempfile
import unittest

from test_console import Base, Sock, game
from test_library_screens import Base as QtBase, qt

from couchmix_launcher import qr


GAME = "github:publisher/repo/game"
CRASH = dict(event="terminated", game=GAME, reason="crashed", launch_id="a" * 32,
             detail="/home/private Path", profile="hidden", backtrace=["private"])
STATUS = dict(reply_to="status", ok=True, enabled=True, boot_fault=None, rollback_sent=None)
FAULT = dict(id="1234-f10a", unit="couchmix-supervisor.service")
EVENT_ID = "73f9" * 8
URL = "https://couchmix.gg/report/#id=" + EVENT_ID
REPLY = dict(reply_to="report", ok=True, state="queued", offline=False, event_id=EVENT_ID, ref="CM-7K4P", qr_url=URL)
SENT = dict(event="delivery", event_id=EVENT_ID, state="sent")
ROLLBACK = dict(failed_version="1.2.3", rolled_back_to="1.2.2", seen=False)


class ReportControls(Base):
    def setUp(self):
        super().setUp()
        self.reporter = self.c.reporter = Sock()
        self.c.system = Sock()
        self.connect([game(GAME, "A game", approved=True, last_played=1)])
        self.c.on_report(STATUS)

    def reply(self, **fields):
        request = self.reporter.last("report")
        self.c.on_report(dict(REPLY, request_id=request["request_id"], **fields))

    def focus_game_detail(self, command):
        self.press("start")
        self.open_details()
        commands = [cmd for _, cmd in self.c.page_actions()]
        self.press(*(["down"] * commands.index(command)))
        self.assertEqual(commands[self.c.page_index()], command)

    def test_game_ends_before_idle_queued_then_delivered(self):
        c = self.c
        c.on_sup(dict(event="state", state="running", game=GAME))
        c.on_sup(CRASH)
        self.assertFalse(c.dialog_view())
        c.on_sup(dict(event="state", state="idle"))
        prompt = c.dialog_view()
        self.assertEqual(prompt["focus"], "dismiss")
        self.assertEqual(prompt["title"], "A game crashed.")
        self.assertNotIn("private", str(prompt))
        self.assertIn("couchmix.gg/privacy", prompt["detail"])
        self.assertEqual([item["label"] for item in prompt["buttons"]], ["Send report", "Play again", "Dismiss"])
        self.assertFalse(self.reporter.sent)
        self.press("y", "y")
        self.assertEqual(self.reporter.cmds(), ["report"])
        request = self.reporter.sent[0].copy()
        self.assertTrue(request.pop("request_id"))
        self.assertEqual(request, dict(cmd="report", trigger="game_failure", game=GAME, reason="crashed",
                                       launch_id=CRASH["launch_id"], restricted=False))
        self.reply(offline=True)
        self.assertEqual(c.dialog_view()["title"], "Saved to send when online · CM-7K4P")
        self.assertEqual(c.dialog_view()["qr"], qr.encode(URL))
        c.on_report(dict(SENT, event_id="0" * 32))
        self.assertEqual(c.dialog_view()["state"], "queued")
        c.on_report(SENT)
        self.assertEqual(c.dialog_view()["title"], "Report sent · CM-7K4P")
        self.press("confirm")
        self.assertFalse(c.dialog_view())
        self.assertNotIn(EVENT_ID, str(self.logged))

    def test_wait_for_ack_despite_double_confirm_back_or_directions(self):
        c = self.c
        c.on_sup(CRASH)
        self.press("left", "left", "confirm", "confirm", "back", "left", "right", "up", "down", "y")
        self.assertEqual(self.reporter.cmds(), ["report"])
        self.assertEqual(c.dialog_view()["state"], "sending")
        self.assertEqual(c.dialog_view()["buttons"], [])
        self.assertIsNone(c.dialog_view()["focus"])
        self.reply()
        self.assertEqual(c.dialog_view()["title"], "Sending report · CM-7K4P")
        self.assertEqual(c.dialog_view()["qr"], qr.encode(URL))
        c.on_report(dict(SENT, state="retry"))
        self.assertEqual(c.dialog_view()["title"], "Saved to retry later · CM-7K4P")
        self.assertEqual(c.dialog_view()["qr"], qr.encode(URL))
        c.on_report(SENT)
        self.assertEqual(c.dialog_view()["title"], "Report sent · CM-7K4P")
        self.press("back")
        self.assertFalse(c.dialog_view())

    def test_five_minute_cooldown_and_retry(self):
        c = self.c
        c.on_sup(CRASH)
        self.press("back")
        c.on_sup(CRASH)
        self.assertFalse(c.dialog_view())
        self.assertIn("A game crashed.", c.toasts_said[-1])
        c.on_sup(dict(CRASH, reason="oom"))
        self.assertEqual(c.dialog_view()["state"], "prompt")
        self.press("confirm")  # Dismiss is the safe default
        self.assertFalse(c.dialog_view())
        self.advance(300)
        c.on_sup(CRASH)
        self.press("left", "confirm")
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": GAME})
        self.assertFalse(c.dialog_view())
        self.assertFalse(self.reporter.sent)

    def test_rejection_preserves_failure_block_and_send_with_confirm(self):
        c = self.c
        c.launch_waiting = True
        c.on_sup(dict(event="rejected", game=GAME, reason="repeated_failures"))
        self.assertIn(GAME, c.blocked)
        self.assertFalse(c.launch_waiting)
        self.assertNotIn("Play again", str(c.dialog_view()))
        self.press("left", "confirm")
        self.assertEqual(self.reporter.last("report")["reason"], "repeated_failures")
        self.assertNotIn("reset_failures", self.sup.cmds())

    def test_exclusions_and_local_dev_console_errors(self):
        c = self.c
        for reason in ("quit", "exited", "cancelled", "disk_full", "no_space", "data_too_large", "hardware_memory",
                       "hardware_graphics", "runtime_unsupported", "web_runtime_offline", "other"):
            c.on_sup(dict(CRASH, reason=reason))
            self.assertFalse(c.dialog_view(), reason)
        c.on_sup(dict(CRASH, game="dev:test"))
        self.assertFalse(c.dialog_view())
        for reason in ("disk_error", "jail_failed"):
            c.on_sup(dict(CRASH, game="dev:test", reason=reason))
            self.assertEqual(c.dialog_view()["state"], "prompt")
            self.press("back")

    def test_manual_game_details_and_about_with_and_without_system(self):
        c = self.c
        self.focus_game_detail("report")
        self.assertIn("Sentry", c.page_view()["actionNote"])
        self.press("confirm")
        request = self.reporter.last("report")
        self.assertEqual((request["trigger"], request["game"]), ("manual", GAME))
        self.reply()
        self.press("back")
        for up in (True, False):
            c.system.up = up
            c.open_settings("about")
            self.assertIn("Sentry", str(c.about_groups()))
            self.press("confirm", "down", "down", "confirm")
            self.assertNotIn("game", self.reporter.last("report"))
            self.reply()
            self.assertTrue(c.dialog_view()["qr"])
            self.press("back")
        self.assertEqual(self.reporter.cmds(), ["report"] * 3)

    def test_restrictions_omit_manual_entries_and_all_external_links(self):
        c = self.c
        c.parent_policy({"enabled": True})
        c.open_game(GAME)
        self.open_details()
        self.assertNotIn("report", str(c.page_actions()))
        c.close_game()
        self.assertNotIn("report", str(c.about_groups()))
        c.setting_do(("report",))
        self.assertFalse(self.reporter.sent)
        c.on_sup(CRASH)
        self.assertNotIn("couchmix.gg", str(c.dialog_view()))
        self.press("y")
        self.assertTrue(self.reporter.last("report")["restricted"])
        self.reply()  # Even an unexpected URL from the reporter must stay hidden.
        c.on_report(SENT)
        self.assertNotIn("qr", c.dialog_view())
        self.assertNotIn("couchmix.gg", str(c.dialog_view()))
        self.assertIn("sent", c.dialog_view()["title"])
        c.parent_policy({"enabled": True, "unlocked": True})
        self.assertNotIn("qr", c.dialog_view())
        self.assertIn("Report a problem", str(c.about_groups()))

    def test_relock_or_profile_switch_while_reply_in_flight(self):
        c = self.c
        for change in (lambda: c.profile_changed("other"), lambda: c.parent_policy({"enabled": True})):
            c.send_report("manual")
            change()
            self.reply()
            self.assertFalse(c.dialog_view())

    def test_reporter_disconnected_or_disabled_preserves_existing_ui(self):
        c = self.c
        c.on_report(dict(STATUS, enabled=False))
        self.assertNotIn("report", str(c.about_groups()))
        c.open_game(GAME)
        self.open_details()
        self.assertNotIn("report", str(c.page_actions()))
        c.close_game()
        c.on_sup(CRASH)
        self.assertFalse(c.dialog_view())
        self.assertIn("crashed", c.toasts_said[-1])
        c.on_report(STATUS)
        c.on_sup(CRASH)
        self.press("y")
        c.report_down()
        self.reply()
        self.assertEqual(c.dialog_view()["state"], "unknown")
        self.assertNotIn("qr", c.dialog_view())
        self.press("back")
        c.on_report(STATUS)
        c.send_report("manual")
        self.advance(16)
        self.assertEqual(c.dialog_view()["state"], "unknown")

    def test_reconnect_does_not_move_details_focus_to_send(self):
        c = self.c
        c.report_down()
        self.focus_game_detail("remove")
        c.on_report(STATUS)
        self.press("confirm")
        self.assertEqual(c.dialog_view()["kind"], "confirm")
        self.assertEqual(c.confirm["cmd"], "remove")
        self.assertFalse(self.reporter.sent)

    def test_disconnect_does_not_change_report_to_close_game(self):
        c = self.c
        c.on_sup(dict(event="state", state="paused", game=GAME))
        self.press("start")
        self.open_details()
        self.assertEqual(c.page_actions(), [("Report a problem", "report")])
        self.assertIn("Sentry", c.page_view()["actionNote"])
        c.report_down()
        self.press("confirm")
        self.assertEqual(c.screen, "game")
        self.assertNotIn("quit", self.sup.cmds())

    def test_late_ack_and_untrusted_destination_do_not_open_a_code(self):
        c = self.c
        c.send_report("manual")
        request = self.reporter.last("report")
        self.advance(16)
        self.assertEqual(c.dialog_view()["focus"], "done")
        self.press("back")
        c.send_report("manual")
        c.on_report(dict(REPLY, request_id=request["request_id"]))
        self.assertEqual(c.dialog_view()["state"], "sending")
        self.reply(qr_url="https://elsewhere.example/#id=" + EVENT_ID)
        self.assertNotIn("qr", c.dialog_view())
        c.on_report(dict(SENT, state="failed"))
        self.assertEqual(c.dialog_view()["state"], "failed")

    def test_boot_offer_waits_for_home_then_dismisses_once(self):
        c = self.c
        c.on_report(dict(STATUS, boot_fault=FAULT))
        self.assertFalse(c.dialog_view())
        c.on_profiles(dict(profiles=[dict(id="a"), dict(id="b")], active="a"))
        self.assertEqual(c.screen, "whos")
        self.assertFalse(c.dialog_view())
        self.press("confirm")
        self.assertIn("service error", c.dialog_view()["title"])
        self.press("back")
        self.assertEqual(self.reporter.sent, [dict(cmd="dismiss_boot", fault_id=FAULT["id"])])
        self.assertFalse(c.dialog_view())

    def test_boot_fault_send_while_restricted(self):
        c = self.c
        c.on_profiles(dict(profiles=[dict(id="a")], active="a"))
        c.parent_policy({"enabled": True})
        c.on_report(dict(STATUS, boot_fault=FAULT))
        self.press("y")
        request = self.reporter.last("report")
        self.assertEqual((request["trigger"], request["fault_id"]), ("boot_fault", FAULT["id"]))
        self.assertTrue(request["restricted"])
        self.reply()
        self.assertNotIn("qr", c.dialog_view())
        self.press("confirm")
        self.assertFalse(c.dialog_view())

    def test_rollback_send_once_keeps_dismiss_separate(self):
        c = self.c
        c.open_settings("updates")
        c.update_message(dict(update=dict(eligible=True, state="idle", rollback=ROLLBACK)))
        self.assertIn(("report_rollback",), c.setting_acts())
        self.press("y")
        request = self.reporter.last("report")
        self.assertEqual((request["trigger"], request["failed_version"]), ("rollback", "1.2.3"))
        self.reply()
        self.press("back")
        self.assertNotIn(("report_rollback",), c.setting_acts())
        self.assertIn(("update_ack_rollback",), c.setting_acts())
        c.on_report(dict(STATUS, rollback_sent="1.2.3"))
        self.press("y")
        self.assertEqual(self.reporter.cmds(), ["report"])
        c.on_report(dict(event="report_status", enabled=True, rollback_sent=None))
        self.assertIn(("report_rollback",), c.setting_acts())
        c.update_message(dict(update=dict(eligible=True, state="idle", rollback=dict(ROLLBACK, seen=True))))
        self.assertNotIn(("report_rollback",), c.setting_acts())


@unittest.skipIf(qt is None, "needs PySide6")
class ReportViews(QtBase, unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = directory.name
        self.sock = str(Path(self.tmp, "no-supervisor.sock"))
        server = socket.socket(socket.AF_UNIX)
        self.addCleanup(server.close)
        server.bind(str(Path(self.tmp, "couchmix-reporter.sock")))
        server.listen(1)
        self.launcher()
        self.assertTrue(self.pump(lambda: self.la.reporter.up))
        self.conn, _ = server.accept()
        self.conn.settimeout(2)
        self.addCleanup(self.conn.close)
        self.requests = self.conn.makefile("rb")
        self.addCleanup(self.requests.close)
        self.assertEqual(json.loads(self.requests.readline())["cmd"], "status")
        self.reply(STATUS)
        self.assertTrue(self.pump(lambda: self.la.reporting))
        self.sup_msg({"reply_to": "status", "ok": True, "state": "idle"})
        self.sup_msg({"reply_to": "library", "ok": True, "games": [game(GAME, "A game", last_played=1)]})

    def reply(self, msg):
        self.conn.sendall(json.dumps(msg).encode() + b"\n")

    def test_game_prompt_and_follow_up_at_720p(self):
        self.view.resize(1280, 720)
        self.sup_msg(CRASH)
        self.on_screen("reportPanel", (1280, 720))
        self.shot("report-prompt")
        self.assertIn("Sentry", self.item("reportDetail").property("text"))
        self.tap("y")
        self.tap("a")
        self.tap("b")
        self.assertEqual(self.under("reportPanel", "reportButton"), [])
        request = json.loads(self.requests.readline())
        self.assertEqual(request["trigger"], "game_failure")
        self.reply(dict(REPLY, request_id=request["request_id"]))
        self.assertTrue(self.pump(lambda: self.item("reportQr").isVisible()))
        self.assertEqual(self.item("reportTitle").property("text"), "Sending report · CM-7K4P")
        self.on_screen("reportPanel", (1280, 720))
        self.assert_qr(URL)
        self.reply(SENT)
        self.assertTrue(self.pump(lambda: self.item("reportTitle").property("text").startswith("Report sent")))
        self.shot("report-sent")
        self.sup_msg(dict(event="parental", parental={"enabled": True}))
        self.assertFalse(self.item("reportQr").isVisible())
        self.assertNotIn("qr", self.backend.views["dialog"])

    def test_unbroken_game_title_wraps_inside_panel_at_720p(self):
        self.view.resize(1280, 720)
        name = "W" * 190
        self.sup_msg({"reply_to": "library", "ok": True, "games": [game(GAME, name, last_played=1)]})
        self.sup_msg(CRASH)
        self.on_screen("reportPanel", (1280, 720))
        title = self.item("reportTitle")
        self.assertEqual(title.property("text"), name + " crashed.")
        self.assertGreater(title.property("lineCount"), 1)
        self.assertLessEqual(title.property("contentWidth"), title.width() + 1)
        self.assertFalse(title.property("truncated"))
        self.shot("report-long-title")

    def test_manual_details_and_rollback_disclose_before_sending(self):
        self.tap("start")
        self.open_details()
        self.tap_to("Report a problem")
        self.draw()
        self.assertIn("Sentry", self.backend.views["page"]["actionNote"])
        self.assertTrue(self.item("pageActionNote").isVisible())
        self.on_screen("pageActionNote")
        self.shot("report-details")
        self.tap("b", 2)
        self.la.open_settings("updates")
        self.sup_msg(dict(event="system_update", update=dict(eligible=True, state="idle", rollback=ROLLBACK)))
        self.on_screen("setPane")
        self.assertIn("Sentry", str(self.backend.views["settings"]))
        self.tap("y")
        self.assertEqual(json.loads(self.requests.readline())["failed_version"], "1.2.3")
