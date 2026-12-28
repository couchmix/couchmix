"""One-action diagnostic reports. Only the reporter can queue or upload one."""

import re
import uuid

from . import qr


ACTIONABLE = frozenset((
    "crashed", "oom", "tasks_max", "quit_timeout", "jail_failed", "web_runtime_failed",
    "disk_error", "repeated_failures", "missing_library", "bad_elf", "bad_exec", "bad_tree", "malformed",
))
REPEAT_S = 5 * 60
REPORT_DETAIL = "Sends diagnostics via Sentry"
FOLLOW_UP = "https://couchmix.gg/report/#id="


class Reports:
    def init_reports(self, reporter):
        self.reporter = reporter
        self.reporting = False
        # The reporter may connect before the supervisor says who's playing.
        self.report_policy_known = False
        self.report = self.boot_offer = self.rollback_sent = None
        self.report_times = {}

    @property
    def manual_reports(self):
        return self.reporting and self.report_policy_known and not self.restricted

    def report_down(self):
        self.reporting = False
        self.boot_offer = None
        if self.report and self.report["state"] == "prompt":
            self.say(self.report["title"])
            self.clear_report()
        elif self.report and self.report["state"] == "sending":
            self.report = {"state": "unknown"}

    def on_report(self, msg):
        if msg.get("reply_to") == "status" or msg.get("event") == "report_status":
            if msg.get("enabled") is not True or msg.get("ok") is False:
                return self.report_down()
            self.reporting = True
            self.rollback_sent = msg.get("rollback_sent")
            fault = msg.get("boot_fault")
            fault_id = fault.get("id") if isinstance(fault, dict) else None
            if not isinstance(fault_id, str) or not fault_id:
                self.boot_offer = None
            elif not self.boot_offer or self.boot_offer["fault_id"] != fault_id:
                self.boot_offer = {"state": "prompt", "trigger": "boot_fault", "fault_id": fault_id,
                                   "title": "Couchmix restarted after a service error."}
            return

        current = self.report
        if not current:
            return
        if msg.get("event") == "delivery":
            if (current["state"] in ("queued", "retry") and current["event_id"] == msg.get("event_id")
                    and msg.get("state") in ("retry", "sent", "failed")):
                current["state"] = msg["state"]
                if current["state"] == "failed":
                    current.pop("qr", None)
            return
        if (current["state"] != "sending" or msg.get("reply_to") != "report"
                or current["request_id"] != msg.get("request_id")):
            return
        event_id, ref, state = msg.get("event_id"), msg.get("ref"), msg.get("state")
        if msg.get("ok") is not True:
            self.report = {"state": "failed"}
            return
        if (not isinstance(event_id, str) or not re.fullmatch(r"[0-9a-f]{32}", event_id)
                or not isinstance(ref, str) or not re.fullmatch(r"CM-[A-Z0-9]{4}", ref)
                or state not in ("sent", "queued")):
            self.report = {"state": "unknown"}
            return
        if current["trigger"] == "rollback":
            self.rollback_sent = current["failed_version"]
        elif current["trigger"] == "boot_fault":
            self.boot_offer = None
        self.report = {"state": state, "event_id": event_id, "ref": ref, "offline": msg.get("offline") is True}
        if not current["restricted"] and self.manual_reports and msg.get("qr_url") == FOLLOW_UP + event_id:
            self.report["qr"] = qr.encode(FOLLOW_UP + event_id)
            self.check_sleep()

    def clear_report(self):
        self.report = None
        if self.dlg and self.dlg[0] == "report":
            self.dlg = None

    def report_failure(self, msg, title):
        game, reason = msg.get("game"), msg.get("reason")
        if (not self.reporting or self.report or not isinstance(game, str) or not game
                or not isinstance(reason, str) or reason not in ACTIONABLE
                or game.startswith("dev:") and reason not in ("jail_failed", "disk_error")):
            return False
        now = self.clock()
        self.report_times = {k: t for k, t in self.report_times.items() if now - t < REPEAT_S}
        if (game, reason) in self.report_times:
            return False
        self.report_times[game, reason] = now
        self.report = {"state": "prompt", "trigger": "game_failure", "game": game,
                       "reason": reason, "title": self.safe_text(title, 200)}
        if isinstance(msg.get("launch_id"), str):
            self.report["launch_id"] = msg["launch_id"]
        return True

    def rollback_report(self):
        rollback = self.system_update.get("rollback") or {}
        version = rollback.get("failed_version")
        if (self.reporting and self.system_update.get("eligible") and not rollback.get("seen")
                and version and version != self.rollback_sent):
            return version
        return None

    def current_report(self):
        """Wait for Home, including setup and Who's playing, before the boot prompt."""
        if (not self.at_screens() or self.switch or self.pin or self.review or self.power_menu or self.powering
                or self.update_blocking() or self.setup or self.screen in ("whos", "install", "pairing")):
            return None
        if self.report:
            return self.report
        if (self.boot_offer and self.boot_checked and self.report_policy_known and self.screen == "home"
                and self.state == "idle" and self.look() == "content" and self.sleep == "awake"
                and not (self.setup_wanted or self.pmenu or self.browsing_tabs)):
            return self.boot_offer
        return None

    def send_report(self, trigger, **fields):
        if not self.reporting or (trigger == "manual" and not self.manual_reports):
            return
        request = {"trigger": trigger, "request_id": uuid.uuid4().hex, "restricted": not self.manual_reports, **fields}
        if not self.reporter.send(cmd="report", **request):
            self.report = {"state": "failed"}
            return
        self.report = {"state": "sending", **request}
        self.timer(15, lambda: self.report_timeout(request["request_id"]))

    def report_timeout(self, request_id):
        if self.report and self.report.get("request_id") == request_id:
            self.report = {"state": "unknown"}

    def report_buttons(self, report):
        if report["state"] == "sending":
            return []  # Keep the dialog until the reporter acknowledges or times out.
        if report["state"] != "prompt":
            return [("done", "Done")]
        buttons = [("send", "Send report")]
        game = report.get("game")
        # Use current library access, never bypass a block or a one-play approval.
        rec = self.game_rec(game) if game else None
        if (rec and rec.get("state") == "installed" and game not in self.blocked and self.state == "idle"
                and (not self.restricted or rec.get("approved") or rec.get("shared_dev"))):
            buttons.append(("again", "Play again"))
        return [*buttons, ("dismiss", "Dismiss")]

    def press_report(self, report, action):
        buttons = [key for key, label in self.report_buttons(report)]
        if action in ("left", "right"):
            i = buttons.index(self.dlg_focus) if self.dlg_focus in buttons else len(buttons) - 1
            self.dlg_focus = buttons[max(0, min(len(buttons) - 1, i + (1 if action == "right" else -1)))]
            return
        if action == "y" and "send" in buttons:
            choice = "send"
        elif action == "back":
            choice = "dismiss"
        elif action == "confirm":
            choice = self.dlg_focus
        else:
            return
        if choice == "send":
            self.send_report(report["trigger"], **{k: report[k] for k in ("game", "reason", "launch_id", "fault_id")
                                                   if k in report})
        else:
            if report is self.boot_offer:
                self.reporter.send(cmd="dismiss_boot", fault_id=report["fault_id"])
                self.boot_offer = None
            self.clear_report()
            if choice == "again" and "again" in buttons:
                self.choose(("game", report["game"]))

    def report_dialog(self, report):
        state = report["state"]
        info = {"kind": "report", "state": state, "buttons": [
            {"key": k, "label": label, "shortcut": self.glyph("Y") if k == "send" else ""}
            for k, label in self.report_buttons(report)]}
        if state == "prompt":
            info["title"] = report["title"]
            info["body"] = ("Send diagnostics from the previous session?" if report is self.boot_offer
                            else "Send diagnostics to help us investigate?")
            info["detail"] = ("Couchmix uses Sentry to receive system and game diagnostics. "
                              "Reports exclude passwords, Wi-Fi names and saves.")
            if self.manual_reports:
                info["detail"] += " Details at couchmix.gg/privacy."
        elif state in ("sent", "queued", "retry"):
            title = {"sent": "Report sent", "retry": "Saved to retry later",
                     "queued": "Saved to send when online" if report["offline"] else "Sending report"}[state]
            info["title"] = f"{title} · {report['ref']}"
            if self.manual_reports and report.get("qr"):
                info["qr"] = report["qr"]
                info["body"] = "Scan with your phone to describe what happened or add a photo (optional)."
                info["detail"] = "couchmix.gg/report"
            else:
                info["body"] = "Thanks for helping improve Couchmix."
        elif state == "sending":
            info["title"] = "Preparing report…"
        elif state == "unknown":
            info["title"] = "Couldn’t confirm whether your report was saved."
        else:
            info["title"] = "Couldn’t send your report."
            info["body"] = "Please try again later."
        return info
