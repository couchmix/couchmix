"""Console-wide parental controls. Only the supervisor grants access.

Keep a PIN entirely inside this controller. Qt sees its length and the
static button legend. Keep review copies of installed releases separate
from the public library and bind every decision to the displayed release.
"""
import math

from . import library_ui as lib

DIGITS = ("rb", "up", "right", "down", "left", "confirm", "back", "x", "y", "lb")
KEYPAD = "123456789‹0✓"
ROWS, LINES = 6, 10
UNAVAILABLE = "Content information unavailable"
OFFLINE = "Everyone can use downloaded data, even offline."
NO_CONSOLE = "Lost contact with the console. Try again in a moment."
KEY_MODES = {"keys": "devmode", "laptops": "development"}
KEY_COMMANDS = tuple(f"{prefix}_{op}" for prefix in KEY_MODES.values() for op in ("keys", "revoke"))
DEVELOPMENT_ACTIONS = {"laptops": "Game development laptops", "projects": "Local Dev internet access"}


def content_lines(game):
    notes = game.get("content_notes") or {"status": UNAVAILABLE}
    result = [notes["status"]] if notes.get("status") else []
    for key, label in (("content", "Content"), ("interactive", "Interactive features")):
        if notes.get(key):
            result += [label, *notes[key]]
    return result


def release(game):
    return {k: game.get(k) for k in ("id", "tag", "asset_id")}


class Parental:
    def init_parental(self):
        self.controls = self.unlocked = self.resume_locked = self.development = False
        self.retry_until = 0
        self.pin = self.review = None
        self.parent_seq = 0
        self.lock_pending = 0
        self.parent_pending = {}
        self.renew = {}
        self.keys_revision = None

    @property
    def restricted(self):
        return self.controls and not self.unlocked

    def parental_groups(self):
        R, G = self.setting_row, self.setting_group
        if not self.controls:
            actions = [("setup", "Turn on restrictions")]
            note = ("One PIN controls game access for everyone. Anyone can use any profile and its saves. "
                    "Only a computer with full access can clear a forgotten PIN.")
        else:
            actions = ([("lock", "Restore restrictions")] if self.unlocked else
                       [("unlock", "Temporarily lift restrictions"), ("once", "Play once")])
            actions += [("approve", "Approve games"), ("shared", "Approved games and internet access"),
                        ("keys", "Computers with full access"),
                        ("change", "Change PIN"), ("disable", "Turn off restrictions")]
            note = "The PIN and rules apply to all players. " + OFFLINE
        return [G("For everyone", rows=[R("action", label, act=("parent", op)) for op, label in actions],
                  note=note, window=7)]

    def development_group(self):
        return self.setting_group(rows=[
            self.setting_row("action", label, act=("parent", op)) for op, label in DEVELOPMENT_ACTIONS.items()
        ])

    def parent_action(self, op):
        if op == "lock":
            self.lock_parental("manual")
        elif op in ("setup", "change", "unlock", "disable"):
            self.ask_pin(op)
        else:
            scope = "keys" if op in KEY_MODES else "play_once" if op == "once" else "manage"
            title = {"once": "Play once", "approve": "Approve games", "shared": "Approved games",
                     "keys": "Computers with full access", **DEVELOPMENT_ACTIONS}[op]
            self.authorize(scope, "", title, lambda **grant: self.open_review(op, **grant))

    def authorize(self, action, target, title, proceed):
        """Resume just this action. Never turn a task PIN into an adult session."""
        if self.restricted:
            self.ask_pin("verify", action=action, target=target, title=title, proceed=proceed)
        else:
            proceed()

    def expired_authorization(self, grant, message):
        if grant.get("token"):
            self.sup.send(cmd="parental_end", token=grant["token"])
        self.say(message)

    def ask_pin(self, op, **fields):
        self.parent_seq += 1
        self.pin = dict(op=op, step="new" if op == "setup" else "current", digits="", keypad=False,
                        pos=0, error="", busy=False, **fields)
        self.inp.send(cmd="quiet", on=True)
        self.pin_tick(self.parent_seq)

    def pin_tick(self, seq):
        if self.pin and seq == self.parent_seq and self.retry_until > self.clock():
            self.timer(1, lambda: self.pin_tick(seq))

    def close_parent(self):
        self.parent_seq += 1
        if self.pin:
            if self.pin["op"] == "unlock" and self.pin["busy"]:
                # Cancel an in-flight unlock, including when Home or power
                # interrupts verification before the response arrives.
                self.request_lock("manual")
            self.pin = None
            self.inp.send(cmd="quiet", on=self.screen == "wifipass")
        if self.review:
            token = self.review.get("token")
            self.review = None
            if token:
                self.sup.send(cmd="parental_end", token=token)

    def press_parent(self, action):
        if self.pin:
            self.press_pin(action)
        elif self.review:
            self.press_review(action)

    def press_pin(self, action):
        p = self.pin
        if p["busy"]:
            return
        if action == "select":
            p.update(keypad=not p["keypad"], pos=0)
            return
        if p["keypad"] and action == "back":
            return self.close_parent()
        if self.retry_until > self.clock():
            if action == "back":
                self.close_parent()
            return
        digit = None
        if p["keypad"]:
            row, col = divmod(p["pos"], 3)
            if action in ("up", "down"):
                row = min(3, max(0, row + (1 if action == "down" else -1)))
            elif action in ("left", "right"):
                col = min(2, max(0, col + (1 if action == "right" else -1)))
            elif action == "confirm":
                key = KEYPAD[p["pos"]]
                if key in "‹✓":
                    action = "x" if key == "‹" else "start"
                else:
                    digit = key
            if action == "x":
                p.update(digits=p["digits"][:-1], error="")
            p["pos"] = row * 3 + col
        elif action in DIGITS:
            digit = str(DIGITS.index(action))
        if digit is not None:
            if len(p["digits"]) < 8:
                p.update(digits=p["digits"] + digit, error="")
            else:
                p["error"] = "Use at most 8 digits."
        if action == "start":
            self.submit_pin()

    def submit_pin(self):
        p = self.pin
        value, op = p["digits"], p["op"]
        if len(value) < 4:
            p["error"] = "Use 4 to 8 digits."
            return
        p.update(digits="", pos=0, error="")
        if op == "change" and p["step"] == "current":
            p.update(current=value, step="new")
            return
        if p["step"] == "new":
            p.update(new=value, step="confirm")
            return
        if p["step"] == "confirm" and p.pop("new") != value:
            p.update(step="new", error="Those PINs didn’t match. Try again.")
            return
        fields = {"pin": value}
        if op == "change":
            fields.update(pin=p.pop("current"), new_pin=value)
        if op == "verify":
            fields.update(action=p["action"], target=p["target"])
        p["busy"] = self.parent_send(self.sup, "parental_" + op, **fields)
        if not p["busy"]:
            p.update(step="new" if op == "setup" else "current", error=NO_CONSOLE)

    def pin_view(self):
        p = self.pin
        title = {"setup": "Set the parent PIN", "disable": "Turn off restrictions",
                 "unlock": "Temporarily lift restrictions", "change": "Change PIN"}.get(p["op"], p.get("title"))
        hint = {"current": "Enter the current parent PIN", "new": "Choose a PIN of 4 to 8 digits",
                "confirm": "Enter the new PIN again"}[p["step"]]
        start, select = self.control_names()
        labels = ["↑", "→", "↓", "←"] + [self.glyph(key) for key in ("A", "B", "X", "Y", "LB", "RB")]
        seconds = max(0, math.ceil(self.retry_until - self.clock()))
        error = p["error"]
        if seconds:
            error = f"Too many attempts. Try again in {seconds // 60}:{seconds % 60:02}."
            help_line = f"{self.glyph('B')}  Back"
        elif p["keypad"]:
            help_line = (f"{self.glyph('A')}  Select      {self.glyph('X')}  Delete      {self.glyph('B')}  Cancel"
                         f"      {select}  Discreet      {start}  Submit")
        else:
            help_line = f"{select}  Keypad, delete or cancel        {start}  Submit"
        count = len(p["digits"])
        return {"pin": True, "title": title, "note": hint, "mask": "● " * count + "○ " * (4 - count),
                "keypad": p["keypad"], "buttons": list(KEYPAD) if p["keypad"] else labels,
                "focus": p["pos"] if p["keypad"] else -1, "help": help_line,
                "message": "Checking…" if p["busy"] else error, "warning": bool(error) and not p["busy"]}

    def control_names(self):
        return {"nintendo": ("+", "−"), "playstation": ("Options", "Share"),
                "xbox": ("Menu", "View")}.get(self.pad_layout(), ("Start", "Select"))

    def parent_send(self, sock, cmd, **kw):
        # Delayed replies to cancelled prompts must never open their successors.
        if not sock.send(cmd=cmd, **kw):
            return False
        self.parent_pending.setdefault(cmd, []).append(self.parent_seq)
        return True

    def parent_reply(self, msg):
        rt = msg["reply_to"]
        queue = self.parent_pending.get(rt)
        if not queue or queue.pop(0) != self.parent_seq:
            if msg.get("token"):
                self.sup.send(cmd="parental_end", token=msg["token"])
            return
        if self.pin:
            p = self.pin
            p["busy"] = False
            if not msg.get("ok"):
                error = {"wrong_pin": "Incorrect PIN. Try again.", "cooldown": "Too many attempts."}
                p.update(busy=False, step="new" if p["op"] == "setup" else "current",
                         error=error.get(msg.get("error"), "Couldn’t verify the PIN. Try again."))
                self.pin_tick(self.parent_seq)
                return
            self.close_parent()
            if rt == "parental_setup":
                self.open_review("keys", token=msg["token"], setup=True)
            elif rt == "parental_verify":
                p["proceed"](token=msg["token"])
            elif rt == "parental_change":
                self.say("Parent PIN changed.")
            elif rt == "parental_disable":
                self.say("Restrictions are off.")
            elif rt == "parental_unlock":
                self.to_home()
        elif self.review:
            self.review_reply(rt, msg)

    def parent_policy(self, policy, reason=None):
        if not isinstance(policy, dict):
            return
        old = self.restricted
        old_controls = self.controls
        was_developing = self.development
        self.controls = policy.get("enabled") is True
        if reason in ("screen_off", "sleep"):
            self.clear_itch(keep_download=reason == "screen_off" and not self.controls)
        self.unlocked = self.controls and policy.get("unlocked") is True
        self.development = policy.get("development") is True
        if was_developing and not self.development:
            self.end_development()
        self.resume_locked = policy.get("resume_locked") is True
        self.retry_until = self.clock() + (policy.get("retry_after") or 0)
        if self.resume_locked:
            self.resume_pending = False
            if self.lost_pad is not None:
                self.close_pairing("home")  # cover the game as soon as its permission changes
        if self.restricted and (not old or reason):
            self.clear_private()
        elif reason == "disable" and not (self.pin and self.pin["op"] == "disable"):
            self.close_parent()
            self.refresh_library()
            self.refresh_discovery()
        elif self.restricted != old or self.controls != old_controls:
            self.refresh_library()
            self.refresh_discovery()
        elif self.development != was_developing:
            self.refresh_library()

    def end_development(self):
        """Withdraw shared tiles and their cached actions before the next library reply."""
        self.development = False
        projects = {g["id"] for g in self.games if g.get("shared_dev")}
        if self.page and (self.page_rec or {}).get("shared_dev"):
            projects.add(self.page)
        self.games = [g for g in self.games if g["id"] not in projects]
        if self.switch and self.switch[0] == "game" and self.switch[1] in projects:
            self.switch = None
        if (self.launch_cmd or {}).get("game") in projects:
            self.launch_failed()
        if self.confirm and (self.confirm.get("id") in projects or self.game in projects):
            self.confirm = None
        launch = self.session_grid.command if self.session_grid else None
        if self.game in projects:
            self.session_state = {}
        if (self.page in projects or (launch or {}).get("game") in projects
                or self.session_grid and self.game in projects):
            self.to_home()
        self.drop_stale_options()

    def clear_private(self):
        """Immediately remove private content, including cached views behind a modal."""
        self.games = []
        self.session_state = {}
        self.downloads.clear()
        self.pending.clear()
        self.renew.clear()
        self.toast = None
        self.toast_queue.clear()
        self.pad_toasts.clear()
        self.toasts_said.clear()
        self.quiet.clear()
        self.clear_discovery()
        self.clear_support()
        self.clear_report()
        self.clear_itch()
        self.page_request += 1  # discard any adult preview still on its way
        self.place_pending = self.all_key = self.row_key = None
        self.switch = None
        self.launch_failed()
        if self.state == "paused":
            self.resume_locked = True
            self.resume_pending = False
        # The supervisor announces new rules before replying to setup/change.
        submitting = self.pin and self.pin["op"] in ("setup", "change") and self.pin["busy"]
        if not submitting:
            self.close_parent()
            # A game page can remain behind the starting overlay until a
            # cancelled launch returns to idle. Erase it before that happens.
            self.confirm = self.opts = self.picker = None
            self.page = self.page_rec = None
            if (self.screen == "game" or self.lost_pad is not None
                    or not self.setup and self.screen not in ("install", "pairing", "whos")):
                self.to_home()
        if self.sup.up:
            self.refresh_library()
            self.sup.send(cmd="status")

    def clear_discovery(self):
        """LauncherMenus owns the Search and Discover caches."""

    def refresh_discovery(self):
        """LauncherMenus requests the Discover shelf."""

    def request_lock(self, reason):
        if self.sup.send(cmd="parental_lock", reason=reason):
            self.lock_pending += 1

    def lock_parental(self, reason):
        end_session = reason == "sleep" and self.development
        if not self.controls and not self.pin and not end_session:
            if self.review:
                self.close_parent()
            return
        self.request_lock(reason)
        self.close_parent()
        if end_session:
            self.end_development()
        self.unlocked = False
        if self.controls:
            self.clear_private()

    def paused_title(self, switching=False):
        rec = self.game_rec(self.game) or {}
        # A player change ends both Play once and the development session.
        if self.controls and (not rec or self.game == "restricted" or switching and not rec.get("approved")):
            return "the paused game"
        return self.title_of({"game": self.game})

    def open_review(self, mode, token=None, setup=False, game=None, previous=None):
        self.parent_seq += 1
        self.review = dict(mode=mode, token=token, setup=setup, index=0, page=0, rows=[], selected=set(),
                           online=set(), busy=False, confirming=False, error="", previous=previous)
        if mode in KEY_MODES:
            self.ask_keys()
        elif game:
            self.fill_games([game])
        else:
            self.ask_games()

    def ask_keys(self):
        r = self.review
        r["busy"] = self.parent_send(self.system, KEY_MODES[r["mode"]] + "_keys", token=r["token"])
        if not r["busy"]:
            r["error"] = "Couldn’t check access. Close this list and try again."

    def keys_changed(self, state):
        revision = (state or {}).get("keys_revision") if isinstance(state, dict) else None
        r = self.review
        if revision != self.keys_revision and r:
            if r["mode"] in KEY_MODES:
                if r["busy"]:
                    r["refresh"] = True
                else:
                    self.ask_keys()
            elif r["setup"] and r["mode"] == "approve":
                # Keep the authorization alive until the pending game reply.
                if r["busy"]:
                    r["review_keys"] = True
                else:
                    self.open_review("keys", token=r["token"], setup=True)
        self.keys_revision = revision

    def ask_games(self):
        r = self.review
        if r["mode"] == "projects" and r["rows"]:
            r["focus_project"] = r["rows"][r["index"]]["id"]
        r.update(mode="approve" if r["setup"] else r["mode"], rows=[], index=0, page=0, error="")
        cmd = "parental_projects" if r["mode"] == "projects" else "parental_games"
        r["busy"] = self.parent_send(self.sup, cmd, token=r["token"])
        if not r["busy"]:
            r["error"] = NO_CONSOLE

    def fill_games(self, games):
        r = self.review
        shared = r["mode"] == "shared"
        if r["mode"] == "projects":
            rows = [g for g in games if g.get("id", "").startswith("dev:")]
        else:
            rows = [g for g in games if r["mode"] == "info" or
                    (g.get("id", "").startswith(("github:", "itch:")) and bool(g.get("approved")) == shared)]
        r.update(rows=rows, index=0, page=0)
        if project := r.pop("focus_project", None):
            r["index"] = next((i for i, g in enumerate(rows) if g["id"] == project), 0)
        if shared or r["mode"] == "projects":
            r["online"] = {g["id"] for g in rows if g.get("child_internet")}

    def cancel_decision(self):
        r = self.review
        if r["mode"] == "shared" and r.pop("decision", None) == "internet":
            r["online"].symmetric_difference_update([r["rows"][r["index"]]["id"]])
        if "all" in r:
            r.update(rows=r.pop("all"), index=0)
        r.update(confirming=False, page=0, error="")

    def review_reply(self, rt, msg):
        r = self.review
        r.update(busy=False, confirming=False)
        if rt in KEY_COMMANDS and "keys_revision" in msg:
            self.keys_revision = msg["keys_revision"]
        if r.pop("review_keys", False):
            if rt == "parental_approve" and msg.get("ok"):
                self.refresh_library()
                if msg.get("skipped"):
                    self.say(f"Skipped {len(msg['skipped'])} changed or removed releases.")
            self.open_review("keys", token=r["token"], setup=True)
            if not msg.get("ok"):
                self.review["error"] = "Game review failed. Check the computers and try again."
            return
        if not msg.get("ok"):
            if rt in ("parental_approve", "parental_project_internet"):
                self.cancel_decision()
            reason = {"session_close_failed": "Access changed, but active sessions may still be open.",
                      "key_not_found": "That computer no longer has access.",
                      "parent_required": "Access expired. Go back and try again."}
            r["error"] = self.safe_text(reason.get(msg.get("error")) or msg.get("detail")
                                        or "Couldn’t complete the request. Try again.", 120)
            if rt in ("devmode_revoke", "development_revoke"):
                self.ask_keys()
            return
        if rt in ("parental_games", "parental_projects"):
            self.fill_games(msg["games"])
        elif rt in KEY_COMMANDS:
            r.update(rows=msg["keys"], index=0)
            if r.pop("refresh", False):
                self.ask_keys()
        elif rt == "parental_project_internet":
            self.refresh_library()
            self.ask_games()
        elif rt == "parental_approve":
            skipped = msg.get("skipped", [])
            self.refresh_library()
            if skipped:
                r.update(mode="skipped", index=0, page=0,
                         rows=[g for g in r["rows"] if g["id"] in skipped])
            else:
                self.close_parent()
                self.say("Updated the rules for everyone.")

    def once_start(self, game):
        r = self.review
        cmd = dict(cmd="parental_play_once", token=r.pop("token"), **release(game))
        self.close_parent()
        self.to_home()
        if self.state == "paused":
            self.switch = ("once", (cmd, game))
            if not self.sup.send(cmd="quit", t=self.clock()):
                self.switch = None
                self.sup.send(cmd="parental_end", token=cmd["token"])
                self.say(NO_CONSOLE)
        else:
            self.choose_players(cmd, game)

    def press_review(self, action):
        r = self.review
        mode, rows = r["mode"], r["rows"]
        if action == "back":
            if r["confirming"] and not r["busy"]:
                return self.cancel_decision()
            return self.close_parent()
        if mode in ("info", "skipped") and action == "confirm":
            return self.close_parent()
        if r["busy"]:
            return
        if mode in KEY_MODES and r["setup"] and action == "start" and not r["confirming"]:
            if mode == "keys" and self.dev.get("development_keys"):
                return self.open_review("laptops", token=r["token"], setup=True)
            return self.ask_games()
        if not rows:
            return
        i = r["index"]
        if action in ("up", "down") and (not r["confirming"] or mode == "approve"):
            r.update(index=min(len(rows) - 1, max(0, i + (1 if action == "down" else -1))), page=0)
            return
        game = rows[i]
        if action in ("lb", "rb") and mode not in KEY_MODES:
            pages = self.note_pages(game)
            r["page"] = max(0, min(len(pages) - 1, r["page"] + (1 if action == "rb" else -1)))
            return
        if mode in ("info", "skipped"):
            return
        if mode in KEY_MODES:
            if action == "confirm":
                if not r["confirming"]:
                    r.update(confirming=True, error="")
                else:
                    r["busy"] = self.parent_send(self.system, KEY_MODES[mode] + "_revoke", token=r["token"],
                                                 fingerprint=game["fingerprint"])
                    if not r["busy"]:
                        r["error"] = "Couldn’t revoke access. Check the connection and try again."
            return
        gid = game["id"]
        if mode == "projects":
            if not r["confirming"] and action in ("confirm", "x"):
                r.update(confirming=True, error="")
            elif r["confirming"] and action == "confirm":
                r["busy"] = self.parent_send(self.sup, "parental_project_internet", token=r["token"],
                                             id=gid, internet=gid not in r["online"])
                if not r["busy"]:
                    self.cancel_decision()
                    r["error"] = NO_CONSOLE
            return
        if not r["confirming"]:
            if action in ("confirm", "x") and not all(release(game).values()):
                r["error"] = "Reinstall this game to review its release."
                return
            if action == "x" and mode != "once" and game.get("default_internet"):
                r["online"].symmetric_difference_update([gid])
                if mode == "shared":
                    r.update(confirming=True, decision="internet")
                return
            if mode == "approve":
                if action == "confirm":
                    r["selected"].symmetric_difference_update([gid])
                elif action == "start" and r["selected"]:
                    r.update(confirming=True, all=rows, index=0, page=0,
                             rows=[g for g in rows if g["id"] in r["selected"]])
                return
            if mode == "shared" and action == "confirm":
                r.update(confirming=True, decision="revoke")
                return
            if mode == "once" and action == "confirm":
                r.update(confirming=True)
                return
        if action != "confirm":
            return
        if mode == "once":
            return self.once_start(game)
        approved = r.get("decision") != "revoke"
        changes = [dict(**release(g), approved=approved, internet=approved and g["id"] in r["online"])
                   for g in (rows if mode == "approve" else [game])]
        r["busy"] = self.parent_send(self.sup, "parental_approve", token=r["token"], games=changes)
        if not r["busy"]:
            r["error"] = NO_CONSOLE

    def note_pages(self, game):
        lines = content_lines(game)
        previous = self.review.get("previous")
        if previous:
            old = content_lines(previous)
            if lines == old:
                lines.append("No change to the reported information.")
            else:
                lines += ["Previously reported", *old]
        return [lines[i:i + LINES] for i in range(0, len(lines), LINES)] or [[]]

    def parent_view(self):
        if self.pin:
            return self.pin_view()
        r = self.review
        if not r:
            return {}
        mode, rows, i = r["mode"], r["rows"], r["index"]
        confirming = r["confirming"]
        first = max(0, min(len(rows) - ROWS, i - ROWS // 2))
        title = {"info": "Developer-reported content", "approve": "Approve games", "once": "Play once",
                 "shared": "Approved games", "allow": "Allow for everyone", "renew": "Renew approval",
                 "keys": "Computers with full access", "skipped": "Skipped releases", **DEVELOPMENT_ACTIONS}[mode]
        start = self.control_names()[0]
        a, b, x = self.glyph("A"), self.glyph("B"), self.glyph("X")
        message = "Working…" if r["busy"] else r["error"]
        items = []
        hints = []
        lines = []
        note = OFFLINE
        heading = "Developer-reported"
        if mode in KEY_MODES:
            if mode == "laptops":
                note = ("Run couchmix pair --development to add a laptop. Anyone using it can build games "
                        "for all players and view shared playtest logs and performance data.")
                heading = "Game development"
                lines = ["Revoking this key stops its playtests.", "Projects and saves stay on the console.",
                         "Revoke full console access separately."]
            else:
                note = ("Write down your PIN and store it safely. " if r["setup"] else "") + (
                    "Anyone with full access can change console data. Only a computer that already has "
                    "full access can clear a forgotten PIN.")
                heading = "Full console access"
                lines = ["Revoking access may disconnect other computers.", "They can reconnect with their own keys."]
            for key in rows[first:first + ROWS]:
                items.append(dict(name=self.safe_text(key.get("name") or key.get("comment") or "Computer", 80),
                                  detail=key["fingerprint"]))
            if rows:
                hints.append(f"{a}  {'Confirm revocation' if confirming else 'Revoke access'}")
                if confirming:
                    title = "Revoke access?"
            elif not message:
                message = ("No laptops approved for game development." if mode == "laptops"
                           else "No computers have full access.")
            if r["setup"] and not confirming:
                next_step = ("Review development laptops" if mode == "keys" and self.dev.get("development_keys")
                             else "Continue to game approval")
                hints.append(f"{start}  {next_step}")
        else:
            if mode == "skipped":
                note = "These games changed or were removed. Review their new releases before approving them."
            if mode == "projects":
                note = ("Projects start offline. Access applies to all players and future builds, "
                        "even when restrictions are lifted. " + OFFLINE)
            if not rows and not message:
                message = {"shared": "No games approved yet.", "projects": "No shared Local Dev projects yet."}.get(
                    mode, "No installed games need approval.")
            for g in rows[first:first + ROWS]:
                gid = g["id"]
                online = gid in r["online"] if mode != "info" else (
                    g.get("child_internet") if self.restricted else g.get("internet"))
                permission = "Internet on" if online else "Internet off"
                flag = "✓  " if gid in r["selected"] else ""
                tag = self.safe_text(g.get("tag") or g.get("release_tag") or "No version", 50)
                if gid.startswith("itch:"):
                    edition = {"demo": "Demo", "full": "Full game"}.get(g.get("edition"))
                    tag = " · ".join(filter(None, ("itch.io", edition, g.get("target"), tag)))
                if mode == "projects":
                    tag = self.safe_text(gid, 100)
                items.append(dict(name=flag + self.safe_text(lib.display_name(g), 120),
                                  detail=f"{permission}   ·   {tag}" if mode != "info" or g.get("state") == "installed" else tag))
            if rows:
                g = rows[i]
                pages = self.note_pages(g)
                lines = pages[r["page"]]
                if len(pages) > 1:
                    heading += f"    {r['page'] + 1}/{len(pages)}"
                    hints.append(f"{self.glyph('LB')}/{self.glyph('RB')}  More")
                if mode == "approve":
                    title = f"{'Review' if confirming else 'Approve games'}   ·   {len(r['selected'])} selected"
                    if not confirming:
                        hints.append(f"{a}  Select")
                        if r["selected"]:
                            hints.append(f"{start}  Review")
                if mode in ("allow", "renew") or mode == "approve" and confirming:
                    hints.append(f"{a}  Allow for everyone")
                if mode == "once":
                    player = self.profile_name(self.profile)
                    intro = ("Choose players for one offline session. " if g.get("multi_profile") and len(self.profiles) >= 2
                             else f"Play offline as {player} for one session. ")
                    note = intro + (
                        "The paused game will close first." if self.state == "paused" else OFFLINE)
                    hints.append(f"{a}  {'Play once' if confirming else 'Review'}")
                if mode == "shared":
                    if confirming:
                        hints.append(f"{a}  Confirm")
                        title = "Revoke approval?" if r["decision"] == "revoke" else "Change internet access?"
                    else:
                        hints.append(f"{a}  Revoke")
                if mode == "projects":
                    if confirming:
                        change = "Block" if g["id"] in r["online"] else "Allow"
                        title = f"{change} internet for this project?"
                    hints.append(f"{a}  {'Confirm' if confirming else 'Change internet access'}")
                elif g.get("default_internet") and mode not in ("once", "info", "skipped") and not confirming:
                    hints.append(f"{x}  Internet access")
                def online_after_confirmation(game):
                    if mode == "info":
                        return game.get("child_internet") if self.restricted else game.get("internet")
                    if mode == "projects" and confirming:
                        return game["id"] not in r["online"]
                    return game["id"] in r["online"]

                if any(game.get("multi_profile") and online_after_confirmation(game)
                       for game in (rows if confirming and mode == "approve" else [g])):
                    note = "Online multiplayer games can see the profile names players choose. " + note
        done = mode in KEY_MODES or mode == "projects"
        hints.append(f"{b}  Back" if confirming or mode == "info" else f"{b}  Done" if done else f"{b}  Cancel")
        return dict(title=title, note=note, rows=items, focus=i - first, heading=heading,
                    lines=lines if rows else [], help="       ".join(hints), message=message,
                    warning=bool(r["error"]) and not r["busy"], count=len(rows), position=i + 1)
