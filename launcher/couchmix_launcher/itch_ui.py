"""Launcher account and purchase dialogs. Only the supervisor authorizes an install."""

import math
import re
import secrets
from urllib.parse import unquote

from . import qr
from . import library_ui as lib
from . import profiles as prof

PROJECT = re.compile(r"([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)/([a-z0-9_-]{1,128})")
PAIRING = re.compile(r"https://itch\.io/user/oauth/device\?code=([A-Za-z0-9._~%-]+)")
DEVICE_URL_LIMIT = 458  # Maximum byte payload of qr.encode. PAIRING admits only ASCII.
ACCOUNT = re.compile(r"[A-Za-z0-9_-]{1,128}")
PRICE = re.compile(r"(?:[$€£¥]|[A-Z]{3} )[0-9]{1,8}(?:[.,][0-9]{2})?")
ERRORS = {
    "offline": "Connect this console to the internet, then try again.",
    "rate_limit": "itch.io is limiting requests. Wait a little before trying again.",
    "declined": "Account connection declined. Your previous connection is unchanged.",
    "expired": "This session expired. Start again for a new code.",
    "itch_auth": "Reconnect this profile to itch.io to continue.",
    "itch_scope": "Connect again and allow access to your games.",
    "missing_key": "Claim the game from your receipt, then check again.",
    "account_mismatch": "Use the account that owns this game. You can switch in Settings.",
    "catalog_expired": "Reconnect to the internet to refresh this listing before checkout.",
    "catalog_refresh": "The catalog was refreshed. Try again.",
    "itch_disabled": "itch.io installs are unavailable on this console.",
    "guest": "Switch to a profile to use itch.io.",
    "itch_unavailable": "Couldn't connect to itch.io right now. Try again later.",
    "wrong_account": "Use the account that owns the game. You can switch in Settings.",
    "pending": "Waiting for itch.io to confirm access. Check again without paying twice.",
    "denied": "This account cannot download the selected file. Check access on itch.io.",
    "missing_upload": "This build is missing from itch.io. Check with the creator.",
    "processing": "This build is still processing. Try again in a few minutes.",
    "unsupported_arch": "This game has no Couchmix build for this console.",
    "itch_changed": "The itch.io project or build changed. Look it up again.",
    "catalog_mismatch": "This listing changed. Look up the project again in Search.",
    "creator_changed": "The creator changed. Use a reviewed Discover listing to update.",
    "slug_changed": "The game ID in the package changed. Ask the creator to restore it to keep your saves.",
    "itch_response": "Could not verify itch.io's response. Try again later.",
    "storage": "The console could not save the download. Check storage and try again.",
    "bad_archive": "This build is not a valid Couchmix package. Contact its creator.",
    "no_space": "Free up space on this console and try again.",
    "running": "Close the game before installing.",
    "system_update": "Wait for the system update to finish, then try again.",
    "parent_required": "Ask a parent to unlock the console.",
    "busy": "Another operation is in progress. Wait for it to finish.",
    "server": "itch.io is unavailable. Try again later.",
}
OFFLINE = "Lost touch with the console. Try again in a moment."


def account(value):
    return value if isinstance(value, str) and ACCOUNT.fullmatch(value) else ""


def destination(project):
    match = PROJECT.fullmatch(project) if isinstance(project, str) else None
    return f"https://{match[1]}.itch.io/{match[2]}" if match else ""


def device_verification_url(url):
    match = PAIRING.fullmatch(url) if isinstance(url, str) and len(url) <= DEVICE_URL_LIMIT else None
    return bool(match and re.fullmatch(r"[A-Za-z0-9._~-]+", unquote(match[1])))


def error_message(msg):
    error = msg.get("error")
    if isinstance(error, dict):
        error = error.get("kind")
    return ERRORS.get(error, "Couldn't complete the itch.io request. Try again.") if isinstance(error, str) else OFFLINE


class ItchScreens:
    def init_itch(self):
        self.itch_enabled = self.itch_pilot = False
        self.itch_generation = 0
        self.itch_account = self.itch_flow = self.itch_transfer = None
        self.itch_notice = ""
        self.itch_sequence = 0
        self.itch_disconnecting = False

    def itch_capabilities(self, msg):
        enabled = msg.get("itch_enabled") is True
        pilot = enabled and msg.get("itch_pilot") is True
        if not enabled or self.itch_pilot and not pilot:
            self.clear_itch()
        self.itch_enabled = enabled
        self.itch_pilot = pilot

    def itch_settings(self):
        R, G = self.setting_row, self.setting_group
        profile = (self.current() or {}).get("name", "This profile")
        profile = "itch.io · " + profile
        if self.profile == prof.GUEST:
            return [G(profile, [R("info", "Switch to a profile to connect an itch.io account.")])]
        state = self.itch_account
        if not state:
            return [G(profile, [R("action", "Check account", "", ("itch_account",))])]
        rows = []
        username = state["username"]
        if username:
            label = "Connected" if state["connected"] else "Reconnect to download"
            rows.append(R("info", label, "@" + username))
        if state["enabled"]:
            label = "Switch account" if state["connected"] else "Reconnect" if username else "Connect itch.io"
            rows.append(R("action", label, "", ("itch_connect",),
                          hint="" if username else "Approve access on your phone to download games."))
        else:
            rows.append(R("info", "Account linking is unavailable on this console."))
        if username:
            rows.append(R("action", "Disconnect from this profile", "", ("itch_disconnect",),
                          hint="Installed games stay playable. Remove Couchmix in itch.io settings to revoke all access."))
        return [G(profile, rows)]

    def ask_itch_account(self, *, disconnect=False):
        if (self.restricted or self.lock_pending or not self.itch_enabled or self.itch_disconnecting
                or self.profile == prof.GUEST):
            return
        self.itch_sequence += 1
        command = "itch_disconnect" if disconnect else "itch_account"
        if not self.sup.send(cmd=command, request_id=self.itch_sequence):
            self.say(OFFLINE)
        else:
            self.itch_disconnecting = disconnect

    def itch_account_reply(self, msg):
        if (self.restricted or self.lock_pending or msg.get("profile") != self.profile
                or type(msg.get("request_id")) is not int or msg["request_id"] != self.itch_sequence):
            return
        self.itch_disconnecting = False
        if not msg.get("ok"):
            self.say(error_message(msg))
        elif msg.get("reply_to") == "itch_disconnect":
            self.clear_itch()
            self.say("Disconnected itch.io from this profile.")
            self.ask_itch_account()
        else:
            self.itch_account = {"username": account(msg.get("username")),
                                 "connected": msg.get("connected") is True, "enabled": msg.get("enabled") is True}
            if not self.itch_account["connected"] or self.itch_notice != "✓ Connected as @" + self.itch_account["username"]:
                self.itch_notice = ""

    def clear_itch(self, *, keep_download=False):
        self.cancel_itch()
        if self.itch_transfer and not keep_download:
            self.sup.send(cmd="itch_cancel", operation=self.itch_transfer)
            self.itch_transfer = None
        self.itch_account = None
        self.itch_disconnecting = False
        self.itch_sequence += 1
        self.itch_notice = ""

    def refresh_itch(self):
        """The supervisor discards page requests and account attempts on suspend."""
        if self.restricted or self.lock_pending or not self.itch_enabled or self.itch_flow:
            return
        if self.screen == "settings" and self.section() == "accounts":
            self.ask_itch_account()
        elif self.screen == "game" and self.page and self.page.startswith("itch:"):
            self.send_game_cmd("game", self.page)

    def cancel_itch(self, *, retry=False):
        flow, self.itch_flow = self.itch_flow, None
        if self.dlg and self.dlg[0] == "itch":
            self.dlg = None
        if flow and flow["state"] != "disconnect":
            self.sup.send(cmd="itch_cancel", operation=flow["operation"])
            if retry and flow["id"] and self.page == flow["id"]:
                self.send_game_cmd("game", self.page)

    def start_itch(self, action):
        if (self.itch_flow or self.restricted or self.lock_pending or not self.itch_enabled
                or (not self.itch_pilot and action != "disconnect")
                or self.sleep != "awake" or not self.at_screens()):
            return
        game = self.screen == "game"
        if game:
            if not (self.page or "").startswith("itch:") or ("itch_" + action) not in [cmd for _, cmd in self.page_actions()]:
                return
            if action == "reload":
                # Retry a failed page lookup without requesting checkout or a file.
                if self.send_game_cmd("game", self.page):
                    self.page_rec["itch_actions"] = []
                else:
                    self.say(OFFLINE)
                return
        elif self.screen != "settings" or self.section() != "accounts" or action not in ("connect", "disconnect"):
            return
        operation = secrets.token_hex(16)
        self.itch_flow = {"state": "waiting", "operation": operation, "profile": self.profile,
                          "id": self.page if game else None, "request_id": self.page_request if game else None,
                          "action": action}
        if action == "disconnect":
            self.itch_flow.update(state="disconnect", title="Disconnect itch.io?",
                                  body="Other profiles stay connected. Installed games stay playable.",
                                  button="Disconnect")
            return
        args = {}
        if game:
            args.update(id=self.page, request_id=self.page_request)
            if self.page_identity:
                args["catalog_identity"] = self.page_identity
        if not self.sup.send(cmd="itch_start", action=action, operation=operation, **args):
            self.itch_flow = None
            self.say(OFFLINE)

    def answer_itch(self, yes):
        flow = self.itch_flow
        if not flow:
            return
        if not yes:
            return self.cancel_itch(retry=True)
        state = flow["state"]
        if state == "disconnect":
            self.itch_flow = None
            self.ask_itch_account(disconnect=True)
            return
        if state not in ("replace", "confirm_update", "checkout", "recovery"):
            return
        command = "itch_confirm" if state in ("replace", "confirm_update") else "itch_recheck"
        self.itch_wait()
        if not self.sup.send(cmd=command, operation=flow["operation"]):
            self.itch_flow = None
            self.say(OFFLINE)

    def itch_wait(self):
        self.dlg = None
        flow = self.itch_flow
        self.itch_flow = {k: flow[k] for k in ("operation", "profile", "id", "request_id", "action")}
        self.itch_flow["state"] = "waiting"

    def itch_deadline(self, flow):
        """Wall time catches suspend. Elapsed time caps a backwards clock adjustment."""
        if self.itch_flow is not flow:
            return
        now = self.wall_clock()
        remaining = min(flow["expires"] - now, flow["deadline"] - self.clock())
        if remaining <= 0 or now < flow["last"]:
            self.cancel_itch(retry=True)
            self.say(ERRORS["expired"])
            return
        flow["last"] = now
        flow["remaining"] = math.ceil(remaining)
        self.timer(max(0.001, min(1, remaining)), lambda: self.itch_deadline(flow))

    def on_itch(self, msg):
        if msg.get("reply_to") in ("itch_account", "itch_disconnect"):
            return self.itch_account_reply(msg)
        operation = msg.get("operation")
        state = msg.get("state")
        if msg.get("reply_to"):
            if msg.get("ok"):
                return
            state = "error"
        flow = self.itch_flow
        if (state == "error" and msg.get("error") == "itch_auth" and operation
                and (operation == self.itch_transfer or flow and operation == flow["operation"])):
            self.itch_notice = ""
            self.itch_account = None
        if operation and operation == self.itch_transfer and state in ("done", "error"):
            self.itch_transfer = None
            return
        if not flow or flow["operation"] != operation or flow["state"] == "disconnect":
            return
        gid = flow["id"]
        if (self.lock_pending or self.restricted or self.profile != flow["profile"] or self.sleep != "awake"
                or not self.at_screens() or (gid and (gid != self.page or self.page_request != flow["request_id"]))):
            return self.cancel_itch()
        if state in ("error", "done", "installing"):
            self.itch_flow = self.dlg = None
            if state == "installing":
                self.itch_transfer = operation
            elif state == "error":
                if msg.get("error") == "catalog_mismatch" and gid:
                    self.retire_listing(gid)
                else:
                    self.say(error_message(msg))
                    if gid:
                        # The worker can see the new snapshot before catalog_changed.
                        # Reload the same identity without retrying a purchase.
                        generation = msg.get("itch_generation")
                        if (msg.get("error") in ("catalog_expired", "catalog_refresh")
                                and type(generation) is int and self.page_identity
                                and "generation" in self.page_identity and generation > self.page_identity["generation"]):
                            self.page_identity = {**self.page_identity, "generation": generation}
                        self.send_game_cmd("game", gid)
            elif gid:
                self.send_game_cmd("game", gid)
            if not gid and self.screen == "settings" and self.section() == "accounts":
                self.ask_itch_account()
            return
        self.itch_wait()
        flow = self.itch_flow
        username = account(msg.get("username"))
        if state == "connected" and username:
            self.itch_notice = "✓ Connected as @" + username
            self.timer(4.5, lambda: self.clear_itch_notice(operation))
            self.itch_notice_op = operation
            if msg.get("continuing") is not True or flow["action"] == "connect":
                self.itch_flow = None
                if gid:
                    self.send_game_cmd("game", gid)
                else:
                    self.ask_itch_account()
            return
        if state == "replace" and username and (previous := account(msg.get("previous"))):
            flow.update(state=state, title="Switch itch.io accounts?", button="Switch account",
                        body=f"Replace @{previous} with @{username} on this profile? Installed games will stay here.")
            return
        if state == "confirm_update" and gid:
            flow.update(state=state, title="Replace the installed build?", button="Replace build",
                        body=self.safe_text(msg.get("detail") or "The channel or build has changed.", 300))
            return
        url = msg.get("url")
        expires = msg.get("expires_at")
        if state == "pairing":
            code = msg.get("comparison")
            if (not device_verification_url(url) or not isinstance(code, str)
                    or not re.fullmatch(r"[A-Za-z0-9-]{4,32}", code)):
                self.cancel_itch()
                self.say(ERRORS["itch_response"])
                return
            free = msg.get("free")
            installing = flow["action"] == "install"
            title = "Connect your free itch.io account" if free or installing else "Connect itch.io"
            body = "Scan with your phone, check that this code matches on itch.io, and approve access."
            if free in ("demo", "game"):
                body = f"This {free} is free. You only need to connect once on this profile. " + body
            elif installing:
                # A missing minimum price alone cannot establish that a file is free.
                body = "Connect once on this profile so itch.io can check download access. " + body
            flow.update(title=title, comparison=code, host="itch.io", body=body,
                        help="Your phone doesn't need to be on the same network. Cancel if the code doesn't match.")
        elif (state in ("checkout", "recovery") and gid and username and url
              and url == destination(self.page_rec.get("project"))):
            title = self.safe_text(msg.get("title") or lib.display_name(self.page_rec), 256)
            creator = self.page_rec["project"].split("/")[0]
            if state == "checkout" and flow["action"] == "buy":
                price = msg.get("price")
                price = price + " · " if isinstance(price, str) and PRICE.fullmatch(price) else ""
                flow.update(title=title, body=f"Sign in as @{username} on itch.io before paying",
                            button="I already bought it", help=price + "itch.io confirms the final amount. "
                            "Couchmix will install automatically when access is confirmed.")
            elif state == "recovery":
                flow.update(title="Check your access", button="Check again",
                            body=f"Sign in as @{username}, or claim the game from your receipt. Check again without paying twice.",
                            help="To change accounts, cancel and go to Settings → Accounts.")
                expires = expires or self.wall_clock() + 300
            else:
                return self.cancel_itch()
            flow.update(host=f"{creator}.itch.io", creator=creator)
        else:
            self.cancel_itch()
            self.say(ERRORS["itch_changed"])
            return
        if type(expires) not in (int, float) or not 0 < expires <= 2**63:
            return self.cancel_itch()
        now = self.wall_clock()
        flow.update(state=state, qr=qr.encode(url), expires=expires, last=now,
                    deadline=self.clock() + min(300, expires - now))
        self.itch_deadline(flow)

    def clear_itch_notice(self, operation):
        if self.itch_notice_op == operation:
            self.itch_notice = ""

    def itch_dialog(self):
        flow = self.itch_flow
        remaining = flow.get("remaining", 0)
        return {"kind": "itch", "state": flow["state"], "title": flow.get("title", "Checking itch.io…"),
                "profile": (self.current() or {}).get("name", "This profile"),
                "creator": flow.get("creator", ""), "host": flow.get("host", ""),
                "body": flow.get("body", ""), "help": flow.get("help", ""),
                "comparison": flow.get("comparison", ""), "qr": flow.get("qr", {}),
                "countdown": f"{remaining // 60}:{remaining % 60:02d}" if remaining else "",
                "yes": flow.get("button", ""), "no": "Cancel", "focus": self.dialog_focus()}

    def on_itch_detail(self, msg):
        if (self.restricted or self.lock_pending or self.screen != "game" or self.page != msg.get("id")
                or type(msg.get("request_id")) is not int or msg["request_id"] != self.page_request
                or not self.page or not self.page.startswith("itch:")):
            return
        game = msg.get("game")
        if msg.get("error") == "catalog_mismatch":
            self.retire_listing(self.page)
        elif isinstance(game, dict) and game.get("id") == self.page:
            self.page_rec = game
        elif msg.get("error"):
            if msg["error"] == "itch_auth":
                self.itch_notice = ""
                self.say(ERRORS["itch_auth"])
            self.page_rec.update(itch_actions=["reload"], itch_note=error_message(msg))
