"""Controller-driven console update rows, notices and dialogs."""
import datetime

from .report_ui import REPORT_DETAIL

BUSY = {"installing": "Installing update", "rebooting": "Rebooting to update…",
        "verifying": "Finishing update…"}


class Updates:
    def update_blocking(self):
        return self.system_update.get("state") in BUSY

    def update_target(self, action):
        update = self.system_update
        if not update.get("eligible") or self.update_blocking():
            return None
        if action == "update_apply" and update.get("state") != "ready":
            return None
        target = update.get("available" if action == "update_apply" else "rollback_target") or {}
        return target.get("version")

    def update_message(self, msg):
        update = msg.get("update")
        if not isinstance(update, dict):
            if msg.get("ok") is False and msg.get("reply_to") != "update_status":
                reason = msg.get("error")
                self.say({"install_in_progress": "Wait for game downloads or deployments to finish.",
                          "rate_limited": "Wait a moment before checking again."}.get(reason, "Console update is unavailable."))
            return
        self.system_update = update
        if self.confirm and self.confirm["cmd"] in ("update_apply", "update_rollback"):
            if self.confirm["id"] != self.update_target(self.confirm["cmd"]):
                self.confirm = None
        if self.update_blocking():
            self.check_sleep()
        self.update_notices()

    def update_notices(self):
        if not self.state_known or not self.at_screens():
            return
        update = self.system_update
        version = (update.get("available") or {}).get("version")
        if update.get("state") == "ready" and version and version != self.update_notified:
            self.update_notified = version
            self.keep_place()
            self.say(f"Couchmix v{version} is ready to install in Settings.")
        rollback = update.get("rollback")
        if rollback and not rollback.get("seen") and self.rollback_notified != rollback.get("failed_version"):
            self.rollback_notified = rollback.get("failed_version")
            self.keep_place()
            self.say(self.rollback_text(rollback))

    @staticmethod
    def rollback_text(record):
        return f"Update to v{record['failed_version']} failed. Restored v{record['rolled_back_to']}."

    def update_groups(self):
        groups = self.console_update_groups()
        groups[0]["label"] = "Console"
        if not self.restricted and self.has_library:
            row = self.setting_row("picker", "Pre-releases",
                                   "Included" if self.default_channel == "prerelease" else "Stable only",
                                   act=("channel_default",), hint="Override in Game info → Details.")
            groups.append(self.setting_group("Games", [row]))
        return groups

    def console_update_groups(self):
        r, g = self.setting_row, self.setting_group
        update = self.system_update
        if not update.get("eligible"):
            note = {"live_usb": "Install Couchmix on this PC to get updates.",
                    "unprovisioned": "Updates require a release image with signing keys.",
                    "dev_console": "Updates are managed externally.",
                    "dev_override": "Running deployed code pauses updates. Turn off developer system access to resume.",
                    "invalid_layout": "Update partitions are unavailable."}.get(update.get("reason"),
                                                                              "Waiting for the console…")
            return [g(note=note, tone="bad" if update.get("reason") == "invalid_layout" else "muted")]
        version = update.get("current_version")
        state = update["state"]
        available = update.get("available") or {}
        note = update.get("error") or ""
        if state == "ready":
            row = r("action", f"Update to v{available.get('version')} & Reboot", act=("update_apply",))
            note = note or available.get("notes") or ""
        elif state in ("downloading", "checking"):
            row = r("bar" if state == "downloading" else "info",
                    "Downloading update…" if state == "downloading" else "Checking for updates…",
                    level=update.get("progress", 0))
        else:
            row = r("action", "Check for updates", f"Installed · v{version}", act=("update_check",))
            if not note and update.get("last_checked"):
                checked = datetime.datetime.fromtimestamp(float(update["last_checked"])).astimezone()
                note = f"Last checked {checked:%b %d, %H:%M}."
                if state == "up_to_date":
                    note = "Up to date. " + note
        rows = [row]
        if state in ("downloading", "checking"):
            rows.append(r("action", "Cancel", act=("update_cancel",)))
        rows.append(r("picker", "Update channel", "Beta" if update.get("channel") == "beta" else "Stable",
                      act=("update_channel",)))
        groups = [g(rows=rows, note=note, tone="bad" if update.get("error") else "muted")]
        previous = update.get("rollback_target")
        if previous:
            groups.append(g(rows=[r("action", f"Roll back to v{previous['version']}", act=("update_rollback",))]))
        rollback = update.get("rollback")
        if rollback and not rollback.get("seen"):
            actions = [r("action", "Dismiss notice", act=("update_ack_rollback",))]
            if self.rollback_report():
                actions.append(r("action", "Send report", f"{self.glyph('Y')} · {REPORT_DETAIL}", ("report_rollback",)))
            groups.append(g(rows=actions, note=self.rollback_text(rollback), tone="bad"))
        return groups

    def update_dialog(self, cmd):
        rollback = cmd == "update_rollback"
        target = self.system_update.get("rollback_target" if rollback else "available") or {}
        title = f"{'Roll back' if rollback else 'Update'} to v{target.get('version')}?"
        body = "Your console will reboot."
        if self.game:
            body = f"{self.name_of(self.game)} will close and save before the console reboots."
        return {"kind": "confirm", "title": title, "body": body,
                "yes": "Roll back & Reboot" if rollback else "Close game & Update" if self.game else "Update & Reboot",
                "no": "Cancel"}
