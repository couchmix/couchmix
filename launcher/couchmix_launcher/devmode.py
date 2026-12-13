"""Developer mode, as part of the Console (console.py mixes this in).
Without Qt, so a press's effect is testable
(tests/test_console_devmode.py).

Developer mode is on by default (a console turns it on at its first
boot): SSH, as the console's user, for computers on this network that
the person at the TV allows, for making games. It doesn't make that user
root: system access (sudo, for working on Couchmix itself) goes on only
at boot, from a couchmix-system-dev file on the card's boot partition
(couchmix prepare-card --system writes one), and nothing here turns it
on. couchmix-system does it (its devmode.py, and a root helper it starts
through polkit); the launcher only draws and asks.

A computer pairs with couchmix pair. There's no code to start: the
computer asks over the network, and the TV puts up a prompt over
whatever screen is up (couchmix-system's devmode.pair.pending): "Allow
this computer?", the computer's name and where it asked from, and a
6-digit code, big. The person tells the computer the code; couchmix
checks it against its own (a relay in between can't make the two
match), and then says to choose Allow. Only Allow, chosen here, adds the
computer's key: the focus starts on Don't allow, an A in the moment it
appears isn't taken (CONFIRM_SETTLE_S: a press meant for the screen under
it mustn't allow it), and B is Don't allow. It goes when couchmix-system
says it's no longer pending (answered here, or it ran out). It comes
over the first-time setup's screens too: a computer can pair before the
household has finished it.

With --development, the laptop asks for sandboxed playtests on every
profile. Display the key and warning before asking for the parent PIN.
Both the PIN grant and the answer identify this particular request.

A computer can also pair from the card (couchmix prepare-card put its
key and a secret there, and couchmix dev proves the secret to the
console): nothing to answer, only a toast, "<name> is paired, from the
card." (couchmix-system's pair.last, result "card", a new n).

The way to the Developer mode screen is About's first row in Settings
(saying On or Off), or Home's Get started with nothing in the library
yet. The screen (devmode) says whether it's on, and:

- off: what it does, Turn on and Cancel (focus on Cancel: the press that
  got here mustn't carry on into it).
- on: "Ready", the command to run on a computer (couchmix pair), and
  rows for SSH, the keys, how the last pairing went and System access
  (On, from the card, or Off, with couchmix prepare-card --system).
  Done closes the screen. Turn off asks first, with Cancel focused.
- on a legacy console set up by the old setup.sh script (marked by
  /etc/couchmix/devmode-setup-sh, or one whose user can sudo anyway):
  "On, set up by setup.sh", and no Turn off.

About also says how a computer finds the console (couchmix-system's
identity): its name on the network, its address, and its console ID.
"""

import ipaddress
import re

CONFIRM_SETTLE_S = 0.6  # A on a pairing prompt that's just come up isn't taken before this
TITLE = "Developer mode"
OFF_LINE = ("Developer mode turns on SSH for computers on this network that you allow, so they can send games "
            "here and run them on the TV. It's for making games.")
READY_LINE = "Ready. On a computer on this network, run:"
READY_COMMAND = "couchmix pair"
PAIR_TITLE = "Allow this computer?"
PAIR_LINE = "Tell your computer this code. Choose Allow once it says the codes match."
DEVELOPMENT_WARNING = (
    "Anyone using this laptop can run code as a game on this console, including projects downloaded from "
    "other people. Couchmix can’t verify who wrote the code. Each build runs in the game sandbox with the "
    "shared internet rules. This laptop can see shared playtest logs and performance data.")
NOT_INSTALLED = "This console doesn't have developer mode."
ERRORS = {"failed": "That didn't work. Try again in a moment.",
          "timeout": "That took too long. Try again in a moment.",
          "not_installed": NOT_INSTALLED,
          "not_allowed": "The console's system doesn't allow it here.",
          "locked": "Developer mode stays on for this console.",
          "busy": "Still working on the last change. Try again in a moment.",
          "port_busy": "Something else is using the port it listens on, so computers can't pair."}
EXTRAS = ("none", "installed", "failed")
# Off: how to get it, in the row (the screen has no room for a line more
# under four rows). The card's empty couchmix-system-dev is what that
# command writes.
SYSTEM_OFF = "Off: couchmix prepare-card --system"
LAST = ("added", "declined", "expired", "write_failed", "key_in_use", "card")
ADDRESSES_MAX = 8  # identity's addresses kept: About shows the first


def count(v):
    """v if it's a non-negative int (not a bool), else None."""
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def clean_pair(p, s):
    """devmode.pair: the error, the prompt that's up and how the last
    one went. A prompt without a 6-digit code and a fingerprint isn't
    one: nothing is drawn for it."""
    if not isinstance(p, dict):
        return None
    pending = p.get("pending") if isinstance(p.get("pending"), dict) else None
    if pending:
        code = pending.get("code")
        fp = s(pending.get("fingerprint"), 80)
        access, n = pending.get("access", "full"), count(pending.get("n"))
        if (isinstance(code, str) and re.fullmatch(r"[0-9]{6}", code) and fp
                and access in ("full", "development") and (access == "full" or n)):
            pending = {"code": code, "fingerprint": fp, "comment": s(pending.get("comment"), 100) or "",
                       "access": access, "n": n,
                       "name": s(pending.get("name"), 40) or "", "peer": s(pending.get("peer"), 64) or ""}
        else:
            pending = None
    last = p.get("last") if isinstance(p.get("last"), dict) else None
    if last:
        last = {"result": last["result"],
                "comment": s(last.get("comment"), 100) or "", "name": s(last.get("name"), 40) or "",
                "added": last.get("added") is not False, "n": count(last.get("n"))} \
            if last.get("result") in LAST else None
    return {"error": s(p.get("error"), 30), "pending": pending, "last": last}


def clean_devmode(d, safe):
    """couchmix-system's devmode state, every field the views read checked."""
    if not isinstance(d, dict):
        return {}

    def s(v, limit=80):
        v = safe(v, limit).strip() if isinstance(v, str) else ""
        return v or None

    return {"available": d.get("available") is True, "on": d.get("on") is True,
            "locked": s(d.get("locked"), 20), "busy": d.get("busy") if d.get("busy") in ("on", "off") else None,
            "ssh": s(d.get("ssh"), 20),
            "keys": count(d.get("keys")) or 0,
            "development_keys": count(d.get("development_keys")) or 0,
            "user": s(d.get("user"), 32) or "couchmix", "host": s(d.get("host"), 64) or "couchmix",
            "system": d.get("system") is True, "system_how": s(d.get("system_how"), 20),
            "extras": d.get("extras") if d.get("extras") in EXTRAS else "none",
            "error": s(d.get("error"), 30), "pair": clean_pair(d.get("pair"), s)}


def clean_identity(d, safe):
    """couchmix-system's identity: the console ID (12 hex digits), its
    name on the network (avahi's, say couchmix.local) and its addresses,
    IPv4 first. Anything else is dropped rather than drawn."""
    if not isinstance(d, dict):
        return {}
    cid = d.get("id")
    name = safe(d.get("name"), 64).strip() if isinstance(d.get("name"), str) else ""
    addrs = []
    for a in d.get("addresses") if isinstance(d.get("addresses"), list) else []:
        try:
            ip = ipaddress.ip_address(a) if isinstance(a, str) and len(a) <= 45 else None
        except ValueError:
            ip = None
        if ip is not None and str(ip) not in addrs:
            addrs.append(str(ip))
        if len(addrs) == ADDRESSES_MAX:
            break
    return {"id": cid if isinstance(cid, str) and re.fullmatch(r"[0-9a-f]{12}", cid) else None,
            "name": name or None, "addresses": addrs}


def spaced(code):
    """123456 as the screen shows it: 123 456."""
    return f"{code[:3]} {code[3:]}"


class DevModeScreen:
    """Mixed into Console: the Developer mode screen, Turn off's question,
    the pairing prompt over every screen, and About's identity rows."""

    def init_devmode(self):
        self.dev = {}  # couchmix-system's devmode, cleaned
        self.identity = {}  # ... and its identity
        # The screen, while it's up: {"key": the focused button, "state":
        # the state it was focused in, "error": what our last ask was
        # refused for}.
        self.devscreen = None
        # The pairing prompt answered here, hidden until couchmix-system
        # agrees (its devpair_key), and when the prompt on screen came up.
        self.devpair_answered = None
        self.devpair_since = None

    # ── couchmix-system's news ──
    def on_dev_state(self, d):
        was = self.dev
        before = self.devpair_key()
        self.dev = clean_devmode(d, self.safe_text)
        now = self.devpair_key()
        if before and now != before and (self.pin or {}).get("pair_request") == before:
            self.close_parent()
            self.say("The pairing request expired. Try again from the laptop.")
        if now is None:
            self.devpair_answered = None
        elif now != before:
            p = self.dev["pair"]["pending"]
            self.log("devmode_pair_shown", fingerprint=p["fingerprint"], peer=p["peer"])  # never the code
            # A computer's waiting on the person at the TV: a dark screen
            # would hide the question until it ran out.
            self.woken_by("devmode_pair", None, False)
        if self.devscreen is not None and was.get("busy") and not self.dev.get("busy") and self.dev.get("error"):
            self.log("devmode_failed", error=self.dev["error"])
        self.card_paired(was)

    def card_paired(self, was):
        """A computer paired from the card: a new pair.last of "card" (by
        its n), said in a toast. Not the one already there when the state
        first came in (a launcher restart)."""
        last = (self.dev.get("pair") or {}).get("last") or {}
        before = (was.get("pair") or {}).get("last") or {}
        if not was or last.get("result") != "card" or (before.get("result"), before.get("n")) == ("card", last["n"]):
            return
        self.log("devmode_card_paired", name=last["name"])
        self.say(f"{last['name'] or 'Your computer'} is paired, from the card.")

    def on_identity(self, d):
        self.identity = clean_identity(d, self.safe_text)

    def on_dev_reply(self, rt, msg):
        if msg.get("ok"):
            return
        err = msg.get("error")
        self.log("system_refused", cmd=rt, error=err)
        if rt == "devmode" and self.devscreen is not None:
            self.devscreen["error"] = err if err in ERRORS else "failed"
        if rt == "devmode_pair" and err == "parent_required":
            self.devpair_answered = self.dlg = None
            self.say("Pairing needs parent approval. Try again.")

    # ── the pairing prompt, over every screen ──
    def devpair_key(self):
        """Include the access type and request number even if a laptop repeats its key."""
        p = (self.dev.get("pair") or {}).get("pending")
        return (p["fingerprint"], p["code"], p["peer"], p["access"], p["n"]) if p else None

    def devpair_shown(self):
        """The pending request while the prompt is to be on screen, else
        None: over the screens (not over a game in front; it comes when
        they do), and not once it's been answered here."""
        key = self.devpair_key()
        if self.pin or self.review or key is None or key == self.devpair_answered or self.look() != "content":
            return None
        return self.dev["pair"]["pending"]

    def devpair_words(self):
        p = self.dev["pair"]["pending"]
        who = p["name"] or p["comment"] or "A computer"
        if p["access"] == "development":
            return {"kind": "devpair", "title": "Approve this laptop for game development", "who": who,
                    "fingerprint": p["fingerprint"], "code": spaced(p["code"]),
                    "instruction": "Enter this code on the laptop. Approve only if the codes match.",
                    "body": DEVELOPMENT_WARNING,
                    "yes": "Approve", "no": "Don’t allow"}
        # Its key's comment too, when it isn't already the name.
        sub = p["comment"] if p["name"] and p["comment"] != p["name"] else ""
        if p["peer"]:
            sub += f", from {p['peer']}" if sub else f"From {p['peer']}"
        body = PAIR_LINE
        if p["n"] is not None:
            body += " This grants full console access, including the ability to clear the parent PIN."
        return {"kind": "devpair", "title": PAIR_TITLE, "who": who, "from": sub,
                "code": spaced(p["code"]), "body": body, "yes": "Allow", "no": "Don't allow"}

    def answer_devpair(self, key, yes, why):
        """Allow or Don't allow (B is Don't allow). No A is taken in its
        first moment: a press meant for what was under it mustn't allow
        it."""
        if why == "confirm" and self.clock() - (self.devpair_since or 0) < CONFIRM_SETTLE_S:
            self.log("devmode_pair_early", accept=yes)
            return
        fp, _, _, access, n = key
        self.log("devmode_pair_answer", accept=yes, why=why, fingerprint=fp)

        def answer(**grant):
            if key != self.devpair_key():
                self.expired_authorization(grant, "The pairing request expired. Try again from the computer.")
                return
            if n is not None:
                grant.update(fingerprint=fp, access=access, n=n)
            elif yes and self.controls:
                grant["fingerprint"] = fp
            if self.system.send(cmd="devmode_pair", accept=yes, **grant):
                self.devpair_answered = key
            else:
                self.expired_authorization(grant, self.NO_SYSTEM)

        if yes and self.controls:
            # Approving a laptop always needs a fresh PIN, even during a temporary unlock.
            self.dlg = None  # Cancelled PIN entry returns to Don't allow.
            target = f"development:{fp}:{n}" if access == "development" else fp
            title = "Approve game development" if access == "development" else "Grant full console access"
            self.ask_pin("verify", action="devmode_pair", target=target, pair_request=key,
                         title=title, proceed=answer)
        else:
            answer()

    # ── the screen ──
    def open_devmode(self, back_to="settings"):
        """Developer mode's screen, from Settings > About or, with nothing
        in the library yet, from Home's Get started (back_to "home")."""
        self.devmode_from = back_to
        self.devscreen = {"key": None, "error": None}
        self.picker = None
        self.set_screen("devmode")
        self.system.send(cmd="devmode")  # as it is now
        self.log("devmode_open", on=self.dev.get("on"), locked=self.dev.get("locked"))

    def devmode_left(self):
        self.devscreen = None

    def close_devmode(self):
        self.log("devmode_close")
        if getattr(self, "devmode_from", "settings") == "home":
            self.to_home()
        else:
            self.set_screen("settings")  # About, as it was

    def devmode_state(self):
        """What the screen shows: "nosystem", "unavailable", "busy", "on"
        or "off"."""
        d = self.dev
        if not self.system.up or not d:
            return "nosystem"
        if not d.get("available"):
            return "unavailable"
        if d.get("busy"):
            return "busy"
        return "on" if d.get("on") else "off"

    def devmode_buttons(self):
        """[(id, label)] and the id focused when the screen comes to them."""
        st = self.devmode_state()
        if st in ("nosystem", "unavailable"):
            return [("back", "Back")], "back"
        if st == "busy":
            return [], None
        if st == "off":
            return [("on", "Turn on"), ("back", "Cancel")], "back"
        if self.dev.get("locked"):
            return [("back", "Done")], "back"
        return [("back", "Done"), ("off", "Turn off")], "back"

    def devmode_focus(self):
        buttons, first = self.devmode_buttons()
        ids = [b for b, _ in buttons]
        ds = self.devscreen
        if ds["key"] not in ids or ds.get("state") != self.devmode_state():
            ds["key"], ds["state"] = first, self.devmode_state()
        return ids.index(ds["key"]) if ds["key"] in ids else 0

    def press_devmode(self, action):
        ds = self.devscreen
        if ds is None or action == "back":
            return self.close_devmode()
        buttons, _ = self.devmode_buttons()
        i = self.devmode_focus()
        if action in ("left", "right") and buttons:
            j = max(0, min(len(buttons) - 1, i + (1 if action == "right" else -1)))
            if j != i:
                ds["key"] = buttons[j][0]
                self.log("focus_moved", screen="devmode", **{"from": buttons[i][0], "to": buttons[j][0]})
            return
        if action != "confirm" or not buttons:
            return
        what = buttons[i][0]
        self.log("devmode_press", button=what, state=self.devmode_state())
        ds["error"] = None
        if what == "back":
            self.close_devmode()
        elif what == "on":
            self.authorize("devmode", "on", "Turn on developer mode",
                           lambda **grant: self.send_system("devmode", on=True, **grant))
        elif what == "off":
            self.confirm = {"cmd": "devmode_off", "id": "devmode", "name": TITLE}
            self.log("confirm_open", cmd="devmode_off")

    def devmode_off_answered(self):
        self.confirm = None
        self.log("devmode_off_press")
        self.authorize("devmode", "off", "Turn off developer mode",
                       lambda **grant: self.send_system("devmode", on=False, **grant))

    def devmode_off_words(self):
        gone = "SSH stops and its keys are taken away, and system access too." if self.dev.get("system") \
            else "SSH stops and its keys are taken away."
        return {"kind": "confirm", "title": "Turn off developer mode?",
                "body": f"{gone} Computers pair again once it's back on.",
                "yes": "Turn off", "no": "Cancel"}

    def devmode_view(self):
        if self.screen != "devmode" or self.devscreen is None or not self.at_screens():
            return {}
        d, st = self.dev, self.devmode_state()
        buttons, _ = self.devmode_buttons()
        v = {"title": TITLE, "line": "", "command": "", "status": "", "rows": [],
             "note": "", "buttons": [label for _, label in buttons],
             "focus": self.devmode_focus() if buttons else -1}
        pair = d.get("pair") or {}
        err = self.devscreen.get("error") or (d.get("error") if st in ("off", "on") else None) \
            or (pair.get("error") if st == "on" else None)
        if st == "nosystem":
            v["line"] = self.NO_SYSTEM
        elif st == "unavailable":
            v["line"] = NOT_INSTALLED
        elif st == "busy":
            v["line"] = OFF_LINE if d["busy"] == "on" else ""
            v["status"] = "Turning on..." if d["busy"] == "on" else "Turning off..."
        elif st == "off":
            v["line"] = OFF_LINE
        else:
            v["line"], v["command"] = READY_LINE, READY_COMMAND
            v["rows"] = self.dev_rows()
        if err and st in ("off", "on"):
            v["note"] = ERRORS.get(err, ERRORS["failed"])
        return v

    def dev_ssh_host(self):
        """Where SSH reaches the console: avahi's name for it, else its
        host name on .local."""
        return self.identity.get("name") or f"{self.dev['host']}.local"

    def dev_rows(self):
        d = self.dev
        up = d.get("ssh") in ("active", None)
        rows = []
        if d.get("locked"):
            rows.append({"label": "Developer mode", "detail": "On, set up by setup.sh", "tone": ""})
        ssh = f"{d['user']}@{self.dev_ssh_host()}"
        keys = str(d["keys"]) if d["keys"] else "None yet"
        if d["development_keys"]:
            keys = f"{d['keys']} full access   ·   {d['development_keys']} game development"
        rows += [{"label": "SSH", "detail": ssh if up else "Not running",
                  "tone": "" if up else "coral"},
                 {"label": "Keys", "detail": keys,
                  "tone": "" if d["keys"] or d["development_keys"] else "muted"}]
        last = (d.get("pair") or {}).get("last")
        if last:
            who = last["comment"] or "A computer"
            rows.append({"label": "Last pairing",
                         "tone": {"added": "", "card": "", "write_failed": "coral"}.get(last["result"], "muted"),
                         "detail": {"added": f"Allowed {who}" if last["added"] else f"{who}, already allowed",
                                    "declined": f"Didn't allow {who}",
                                    "expired": "Nobody answered in time",
                                    "write_failed": f"Couldn't add {who}",
                                    "key_in_use": "Already paired for another purpose. Use a separate key.",
                                    "card": f"{last['name'] or 'A computer'}, from the card"}[last["result"]]})
        if not d.get("locked"):
            # Sudo, for working on Couchmix itself: from the card at boot,
            # never from here. Its extras (the bench's) come with it. A dev
            # console's user can sudo anyway, and its screen says setup.sh.
            if not d.get("system"):
                rows.append({"label": "System access", "detail": SYSTEM_OFF, "tone": "muted"})
            elif d.get("extras") == "failed":
                rows.append({"label": "System access", "detail": "On, but not all of it installed",
                             "tone": "coral"})
            else:
                detail = "On, from the card" if d["system_how"] == "card" else "On"
                rows.append({"label": "System access", "detail": detail, "tone": ""})
        return rows

    def identity_rows(self):
        """About's Name, Address and Console ID: (label, detail, known)."""
        i = self.identity
        addrs = i.get("addresses") or []
        return [("Name", i.get("name") or "Not known", bool(i.get("name"))),
                ("Address", addrs[0] if addrs else "Not connected" if i else "Not known", bool(addrs)),
                ("Console ID", i.get("id") or "Not known", bool(i.get("id")))]
