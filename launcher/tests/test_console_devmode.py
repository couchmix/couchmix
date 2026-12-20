#!/usr/bin/env python3
"""Unit tests for developer mode in the launcher
(couchmix_launcher/devmode.py): About's Developer mode row and its Name,
Address and Console ID, the Developer mode screen in each state (off,
turning on, on, set up by setup.sh, not there at all), Turn off's
question, and a computer's pairing prompt over every screen (the
first-time setup's too): on Don't allow, no A in its first moment, Allow
and Don't allow (and B) answered with devmode_pair, gone when
couchmix-system no longer has it pending. System access's row, and the
toast for a computer paired from the card.
And what's drawn from couchmix-system's state is cleaned first: long or
control-character strings, wrong types. couchmix-system's side is faked:
its state, as devmode.py and service.py in system/ send it. Standard
library only:

  python3 -m unittest tests.test_console_devmode      (from launcher/)
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from couchmix_launcher import devmode  # noqa: E402
from couchmix_launcher.console import NO_SYSTEM, safe  # noqa: E402
from test_console_network import network  # noqa: E402
from test_console_profiles import ONE, profiles_msg  # noqa: E402
from test_console_settings import SystemBase, system_state  # noqa: E402

FP = "SHA256:47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU"
THEIRS = "SHA256:Zk9q1H4m2ZPOoPoOK0mQ0w4FvN3oX1o5WJ0w7sYc7a8"
ID = "21a43c32dcb2"
IDENTITY = {"id": ID, "name": "couchmix.local", "addresses": ["192.168.1.40", "fd00::40"]}


def dev(on=False, busy=None, locked=None, pair=None, available=True, keys=0, extras="none", error=None,
        ssh=None, system=None, system_how=None):
    if system is None:  # as couchmix-system says it: a dev console's user can sudo anyway
        system = bool(locked)
        system_how = system_how or (locked if system else None)
    return {"available": available, "on": on, "locked": locked, "busy": busy, "how": "default" if on else None,
            "ssh": ssh or ("active" if on else "inactive"), "keys": keys, "user": "couchmix", "host": "couchmix",
            "system": system, "system_how": system_how,
            "extras": extras, "extras_error": None, "error": error,
            "pair": pair if pair is not None else listening(on)}


def listening(on=True, pending=None, last=None, error=None):
    return {"listening": on and not error, "port": 7979, "error": error, "pending": pending, "last": last}


def ask(code="482913", fingerprint=FP, comment="me@mac", name="Chris's MacBook", peer="192.168.1.20", for_s=300):
    return {"code": code, "fingerprint": fingerprint, "comment": comment, "name": name, "peer": peer,
            "for_s": for_s}


class DevBase(SystemBase):
    def state(self, identity=IDENTITY, **d):
        self.c.on_system({**system_state(), "devmode": dev(**d), "identity": identity})

    def asking(self, identity=IDENTITY, **p):
        """Developer mode on, and a computer asking to pair."""
        self.c.on_system({**system_state(), "devmode": dev(on=True, pair=listening(pending=ask(**p))),
                          "identity": identity})

    def about(self, **d):
        c = self.settings()
        self.state(**d)
        self.to("about")
        return c

    def to_screen(self, **d):
        """Developer mode's screen, from About's row."""
        c = self.about(**d)
        self.press("confirm")
        self.assertEqual(self.focused(), "Developer mode")
        self.press("confirm")
        self.assertEqual(c.screen, "devmode")
        return c

    def view(self):
        return self.c.devmode_view()

    def dialog(self):
        return self.c.dialog_view()

    def sent(self, cmd):
        return [m for m in self.system.sent if m["cmd"] == cmd]

    def settle(self):
        self.clock.t += devmode.CONFIRM_SETTLE_S


class AboutRow(DevBase):
    def test_one_press_opens_it(self):
        c = self.about()
        self.assertEqual(self.rows(1), {"Developer mode": "Off", "Technical details": ""})
        self.press("confirm")  # in among About's rows, on Developer mode
        self.assertEqual((c.pane, self.focused()), (True, "Developer mode"))
        self.press("confirm")
        self.assertEqual(c.screen, "devmode")
        self.assertEqual(c.toast, None, "no hints, no count-down")
        self.assertEqual(self.system.sent[-1], {"cmd": "devmode"}, "asked how it is now")
        self.assertEqual(self.kinds("devmode_open")[-1]["on"], False)

    def test_the_facts_take_no_focus(self):
        c = self.about()
        self.press("confirm")
        self.press("down", "down", "down", "down")
        self.assertEqual(self.focused(), "Technical details", "the last actionable row")
        self.assertEqual(c.screen, "settings")

    def test_once_its_on_about_says_so(self):
        c = self.settings()
        self.state(on=True, keys=1, extras="installed")
        self.assertIn({"label": "About"}, c.settings_view()["sections"])
        self.to("about")
        self.assertEqual(self.rows()["Developer mode"], "On")
        self.press("confirm", "confirm")
        self.assertEqual(c.screen, "devmode")

    def test_off_about_says_nothing(self):
        c = self.about()
        self.assertIn({"label": "About"}, c.settings_view()["sections"])
        self.assertEqual(self.rows()["Developer mode"], "Off")


class Identity(DevBase):
    """About's Name, Address and Console ID: how a computer finds it."""

    def ident(self):
        g = self.c.settings_view()["groups"][0]
        return [(r["label"], r["detail"], r["tone"]) for r in g["rows"][:3]]

    def test_name_address_and_id(self):
        self.about(on=True)
        self.assertEqual(self.ident(), [("Name", "couchmix.local", ""), ("Address", "192.168.1.40", ""),
                                        ("Console ID", ID, "")])
        self.assertNotIn("Launcher", self.rows(), "build IDs are in Technical details")

    def test_not_connected(self):
        self.about(identity={"id": ID, "name": "couchmix.local", "addresses": []})
        self.assertEqual(self.ident()[1], ("Address", "Not connected", "muted"))

    def test_an_ipv6_only_console(self):
        self.about(identity={"id": ID, "name": "couchmix.local", "addresses": ["2001:db8::40"]})
        self.assertEqual(self.ident()[1], ("Address", "2001:db8::40", ""))

    def test_a_system_that_doesnt_say(self):
        self.about(identity=None)
        self.assertEqual(self.ident(), [("Name", "Not known", "muted"), ("Address", "Not known", "muted"),
                                        ("Console ID", "Not known", "muted")])

    def test_a_system_gone_forgets_it(self):
        c = self.about()
        self.system.up = False
        c.on_system_down()
        self.assertEqual(c.identity, {})
        self.assertEqual(c.settings_view()["groups"][0]["note"], NO_SYSTEM)

    def test_hostile_values_are_cleaned(self):
        for bad, want in (
                ({"id": "21A43C32DCB2", "name": "x" * 500, "addresses": ["999.1.1.1", "192.168.1.40\n", 7]},
                 [("Name", "x" * 64, ""), ("Address", "Not connected", "muted"),
                  ("Console ID", "Not known", "muted")]),
                ({"id": ID + "00", "name": "evil\x1b[2J‮.local\n", "addresses": "192.168.1.40"},
                 [("Name", "evil[2J.local", ""), ("Address", "Not connected", "muted"),
                  ("Console ID", "Not known", "muted")]),
                ({"id": 12, "name": ["couchmix"], "addresses": [None, {"a": 1}, "fe80::1", "fe80::1"]},
                 [("Name", "Not known", "muted"), ("Address", "fe80::1", ""), ("Console ID", "Not known", "muted")]),
                ("couchmix.local", [("Name", "Not known", "muted"), ("Address", "Not known", "muted"),
                                    ("Console ID", "Not known", "muted")])):
            self.c.to_home()
            self.about(identity=bad)
            self.assertEqual(self.ident(), want, bad)
        self.assertEqual(devmode.clean_identity({"addresses": ["10.0.0.%d" % i for i in range(20)]}, safe)
                         ["addresses"], ["10.0.0.%d" % i for i in range(devmode.ADDRESSES_MAX)])


class Screen(DevBase):
    def test_off(self):
        c = self.to_screen()
        v = self.view()
        self.assertEqual((v["title"], v["line"], v["buttons"], v["focus"], v["command"]),
                         ("Developer mode", devmode.OFF_LINE, ["Turn on", "Cancel"], 1, ""))
        self.assertIn("approved computers on this network", v["line"])
        self.assertIn("send and run games over SSH", v["line"])
        self.press("confirm")  # Cancel, where the presses that got here land
        self.assertEqual((c.screen, c.section(), c.pane), ("settings", "about", True))
        self.assertEqual(self.sent("devmode")[-1:], [{"cmd": "devmode"}], "nothing turned on")

    def test_b_leaves(self):
        c = self.to_screen()
        self.press("back")
        self.assertEqual((c.screen, c.section()), ("settings", "about"))

    def test_turn_on(self):
        self.to_screen()
        self.press("left", "confirm")
        self.assertEqual(self.sent("devmode")[-1], {"cmd": "devmode", "on": True})
        self.state(busy="on")
        v = self.view()
        self.assertEqual((v["status"], v["buttons"]), ("Turning on...", []))
        self.press("confirm")  # nothing to press
        self.state(on=True, keys=0)
        v = self.view()
        self.assertEqual((v["line"], v["command"]), (devmode.READY_LINE, "couchmix pair"))
        self.assertEqual(f"{v['line']} {v['command']}", "Ready. On a computer on this network, run: couchmix pair")
        self.assertEqual(v["rows"], [{"label": "SSH", "detail": "couchmix@couchmix.local", "tone": ""},
                                     {"label": "Keys", "detail": "None yet", "tone": "muted"},
                                     {"label": "System access", "detail": "Off: couchmix prepare-card --system",
                                      "tone": "muted"}])
        self.assertEqual(v["note"], "")
        self.assertEqual((v["buttons"], v["focus"]), (["Done", "Turn off"], 0))
        self.assertEqual(self.system.cmds().count("devmode_pair"), 0, "nothing asked of pairing")

    def test_on(self):
        c = self.to_screen(on=True, keys=2, extras="installed", system=True, system_how="card",
                           pair=listening(last={"result": "added", "fingerprint": FP, "comment": "me@mac",
                                                "added": True}))
        v = self.view()
        self.assertEqual([(r["label"], r["detail"]) for r in v["rows"]],
                         [("SSH", "couchmix@couchmix.local"), ("Keys", "2"),
                          ("Last pairing", "Allowed me@mac"), ("System access", "On, from the card")])
        self.assertEqual((v["note"], v["status"]), ("", ""))
        for words in ("code", "Add a key", "New code"):
            self.assertNotIn(words, str(v["buttons"]))
        self.press("confirm")  # Done
        self.assertEqual(c.screen, "settings")

    def test_ssh_names_avahis_name(self):
        self.to_screen(on=True, identity={"id": ID, "name": "couchmix-2.local", "addresses": []})
        self.assertEqual(self.view()["rows"][0]["detail"], "couchmix@couchmix-2.local")
        self.state(on=True, identity=None)
        self.assertEqual(self.view()["rows"][0]["detail"], "couchmix@couchmix.local")
        self.state(on=True, ssh="failed")
        self.assertEqual(self.view()["rows"][0], {"label": "SSH", "detail": "Not running", "tone": "coral"})

    def test_system_access(self):
        """Off on a console that's on by default, or turned on here; on, it
        says where from. Nothing here turns it on."""
        self.to_screen(on=True)
        self.assertEqual(self.view()["rows"][-1], {"label": "System access", "tone": "muted",
                                                   "detail": "Off: couchmix prepare-card --system"})
        self.assertEqual([label for label in self.view()["buttons"]], ["Done", "Turn off"])
        for how, words in (("card", "On, from the card"), ("later", "On"), (None, "On")):
            self.state(on=True, system=True, system_how=how, extras="installed")
            v = self.view()
            self.assertEqual(v["rows"][-1], {"label": "System access", "detail": words, "tone": ""}, how)
            self.assertEqual(v["note"], "", "nothing to say how to get")
        self.state(on=True, system=True, system_how="card", extras="failed")
        self.assertEqual(self.view()["rows"][-1], {"label": "System access", "tone": "coral",
                                                   "detail": "On, but not all of it installed"})
        self.state(on=True, system="yes")
        self.assertEqual(self.view()["rows"][-1]["detail"], devmode.SYSTEM_OFF, "only true is on")
        self.state(on=True, locked="sudo group")
        self.assertNotIn("System access", [r["label"] for r in self.view()["rows"]],
                         "a dev console's screen as it was: its user can sudo anyway")

    def test_no_full_control(self):
        """It's for making games: nothing says it gives a computer the
        whole console."""
        self.to_screen()
        self.assertNotIn("full control", self.view()["line"])
        self.assertNotIn("sudo", self.view()["line"])

    def test_how_the_last_pairing_went(self):
        self.to_screen(on=True)
        for last, words, tone in (
                ({"result": "added", "fingerprint": FP, "comment": "me@mac", "added": False},
                 "me@mac, already allowed", ""),
                ({"result": "declined", "fingerprint": FP, "comment": "me@mac", "added": False},
                 "Didn't allow me@mac", "muted"),
                ({"result": "declined", "fingerprint": FP, "comment": "", "added": False},
                 "Didn't allow A computer", "muted"),
                ({"result": "expired", "fingerprint": FP, "comment": "me@mac", "added": False},
                 "Nobody answered in time", "muted"),
                ({"result": "write_failed", "fingerprint": FP, "comment": "me@mac", "added": False},
                 "Couldn't add me@mac", "coral")):
            self.state(on=True, pair=listening(last=last))
            row = next(r for r in self.view()["rows"] if r["label"] == "Last pairing")
            self.assertEqual((row["detail"], row["tone"]), (words, tone))
        self.state(on=True, pair=listening(last={"result": "enrolled", "comment": "me@mac"}))
        self.assertNotIn("Last pairing", [r["label"] for r in self.view()["rows"]], "not a result it knows")

    def test_the_port_taken(self):
        self.to_screen(on=True, pair=listening(error="port_busy"))
        v = self.view()
        self.assertEqual(v["note"], devmode.ERRORS["port_busy"])

    def test_turn_off_asks_first_on_cancel(self):
        c = self.to_screen(on=True, keys=1, extras="installed", system=True, system_how="card")
        self.press("right", "confirm")
        d = c.dialog_view()
        self.assertEqual((d["title"], d["yes"], d["no"], d["focus"]),
                         ("Turn off developer mode?", "Turn off", "Cancel", "no"))
        self.assertIn("keys are taken away, and system access too", d["body"])
        self.state(on=True, keys=1)
        self.assertEqual(c.dialog_view()["body"], "SSH stops and its keys are taken away. "
                                                  "Computers pair again once it's back on.")
        self.state(on=True, keys=1, extras="installed", system=True, system_how="card")
        self.press("confirm")  # Cancel
        self.assertEqual([m for m in self.sent("devmode") if "on" in m], [])
        self.press("confirm")  # Turn off again
        self.press("left", "confirm")
        self.assertEqual(self.sent("devmode")[-1], {"cmd": "devmode", "on": False})
        self.state(busy="off")
        self.assertEqual(self.view()["status"], "Turning off...")
        self.state()
        self.assertEqual((c.screen, self.view()["buttons"]), ("devmode", ["Turn on", "Cancel"]))

    def test_set_up_by_setup_sh(self):
        c = self.to_screen(on=True, locked="setup.sh", keys=1)
        v = self.view()
        self.assertEqual(v["rows"][0], {"label": "Developer mode", "detail": "On, set up by setup.sh", "tone": ""})
        self.assertNotIn("System access", [r["label"] for r in v["rows"]], "as it was")
        self.assertEqual((v["buttons"], v["command"]), (["Done"], "couchmix pair"), "no Turn off")
        self.press("right", "confirm")
        self.assertEqual((c.screen, c.confirm), ("settings", None))
        self.assertEqual([m for m in self.sent("devmode") if m.get("on") is False], [])

    def test_not_on_this_console(self):
        c = self.to_screen(available=False)
        v = self.view()
        self.assertEqual((v["line"], v["buttons"]), (devmode.NOT_INSTALLED, ["Back"]))
        self.press("confirm")
        self.assertEqual(c.screen, "settings")

    def test_without_couchmix_system(self):
        c = self.to_screen()
        self.system.up = False
        c.on_system_down()
        self.assertEqual(self.view()["line"], NO_SYSTEM)

    def test_a_refusal_and_a_failure_are_said(self):
        self.to_screen()
        self.press("left", "confirm")
        self.c.on_system({"reply_to": "devmode", "ok": False, "error": "not_allowed"})
        v = self.view()
        self.assertEqual(v["note"], devmode.ERRORS["not_allowed"])
        self.press("confirm")  # again
        self.state(busy="on")
        self.state(error="failed")
        v = self.view()
        self.assertEqual((v["note"], v["buttons"]), (devmode.ERRORS["failed"], ["Turn on", "Cancel"]))

    def test_get_started_on_home_opens_it(self):
        c = self.connect(games=[])
        self.state()
        self.assertEqual(c.row_items()[2][0], ("devmode",))
        self.press("right", "right", "confirm")
        self.assertEqual(c.screen, "devmode")
        self.press("back")
        self.assertEqual(c.screen, "home")

    def test_nothing_drawn_over_a_game(self):
        c = self.to_screen(on=True)
        c.on_sup({"event": "state", "state": "running", "game": "dev:probe"})
        self.assertEqual(self.view(), {})


class PairingPrompt(DevBase):
    """A computer asking to pair: a dialog over whatever's up."""

    def test_over_whatever_is_up(self):
        c = self.settings()
        self.asking()
        d = self.dialog()
        self.assertEqual(c.screen, "settings", "the screen under it stays")
        self.assertEqual(d, {"kind": "devpair", "title": "Allow this computer?", "who": "Chris's MacBook",
                             "from": "me@mac, from 192.168.1.20", "code": "482 913",
                             "body": "Tell your computer this code. Choose Allow once it says the codes match.",
                             "yes": "Allow", "no": "Don't allow", "focus": "no"})
        self.assertEqual(c.settings_view()["groups"][0]["rows"][0]["focused"], False)
        # On home, the Developer mode screen, All games: the same.
        for there in ("home", "all"):
            c.set_screen(there)
            self.assertEqual(self.dialog()["kind"], "devpair", there)
        c.open_devmode()
        self.assertEqual((c.screen, self.dialog()["code"]), ("devmode", "482 913"))

    def test_who_it_is(self):
        self.connect()
        for p, who, where in ((dict(name="", comment="me@mac"), "me@mac", "From 192.168.1.20"),
                              (dict(name="", comment="", peer=""), "A computer", ""),
                              (dict(name="me@mac", comment="me@mac"), "me@mac", "From 192.168.1.20"),
                              (dict(name="Lab", comment="", peer="fd00::20"), "Lab", "From fd00::20")):
            self.asking(**p)
            d = self.dialog()
            self.assertEqual((d["who"], d["from"]), (who, where), p)

    def test_no_a_in_its_first_moment_then_allow(self):
        c = self.connect()
        self.asking()
        self.assertEqual(self.dialog()["focus"], "no")
        self.press("left")
        self.assertEqual(self.dialog()["focus"], "yes")
        self.press("confirm")  # too soon: an A meant for what was under it mustn't allow it
        self.assertEqual(self.sent("devmode_pair"), [])
        self.assertEqual(self.dialog()["kind"], "devpair", "still asking")
        self.assertEqual(self.kinds("devmode_pair_early")[-1]["accept"], True)
        self.settle()
        self.press("confirm")
        self.assertEqual(self.sent("devmode_pair"), [{"cmd": "devmode_pair", "accept": True}])
        self.assertEqual(self.dialog(), {}, "gone at once, as answered")
        self.assertEqual(c.screen, "home")
        self.asking()  # couchmix-system hasn't said yet: still hidden
        self.assertEqual(self.dialog(), {})
        self.state(on=True, keys=1)
        self.assertEqual(self.dialog(), {})

    def test_dont_allow(self):
        self.connect()
        self.asking(fingerprint=THEIRS)
        self.press("confirm")  # Don't allow, too soon as well
        self.assertEqual(self.sent("devmode_pair"), [])
        self.settle()
        self.press("confirm")
        self.assertEqual(self.sent("devmode_pair"), [{"cmd": "devmode_pair", "accept": False}])
        self.assertEqual(self.kinds("devmode_pair_answer")[-1],
                         {"kind": "devmode_pair_answer", "accept": False, "why": "confirm", "fingerprint": THEIRS})

    def test_b_is_dont_allow_at_once(self):
        c = self.connect()
        self.asking()
        self.press("left", "back")
        self.assertEqual(self.sent("devmode_pair"), [{"cmd": "devmode_pair", "accept": False}])
        self.assertEqual((self.dialog(), c.screen), ({}, "home"), "B went to the prompt, not the screen")

    def test_gone_when_no_longer_pending(self):
        """Answered somewhere else, or run out: couchmix-system stops
        saying it, and it goes."""
        c = self.settings()
        self.asking()
        self.assertEqual(self.dialog()["kind"], "devpair")
        self.state(on=True, pair=listening(last={"result": "expired", "fingerprint": FP, "comment": "me@mac",
                                                 "added": False}))
        self.assertEqual(self.dialog(), {})
        self.press("down")
        self.assertEqual(c.set_sel, 1, "presses are the screen's again")
        self.assertEqual(self.sent("devmode_pair"), [])

    def test_another_request_is_a_new_prompt(self):
        self.connect()
        self.asking()
        self.settle()
        self.press("back")
        self.asking(code="111222", fingerprint=THEIRS)
        d = self.dialog()
        self.assertEqual((d["code"], d["focus"]), ("111 222", "no"))
        self.press("left", "confirm")
        self.assertEqual(len(self.sent("devmode_pair")), 1, "its own first moment")

    def test_the_focus_and_settle_survive_a_new_state(self):
        """for_s counting down sends the state again: the same prompt."""
        self.connect()
        self.asking()
        self.press("left")
        self.clock.t += devmode.CONFIRM_SETTLE_S / 2
        self.asking(for_s=290)
        self.assertEqual(self.dialog()["focus"], "yes")
        self.clock.t += devmode.CONFIRM_SETTLE_S / 2 + 0.01
        self.press("confirm")
        self.assertEqual(self.sent("devmode_pair"), [{"cmd": "devmode_pair", "accept": True}])

    def test_not_over_a_game_but_once_it_suspends(self):
        c = self.connect()
        c.on_sup({"event": "state", "state": "running", "game": "dev:probe"})
        self.asking()
        self.assertEqual(self.dialog(), {}, "the game has the screen")
        self.settle()
        c.on_sup({"event": "state", "state": "paused", "game": "dev:probe"})
        self.assertEqual(self.dialog()["kind"], "devpair")
        self.press("left", "confirm")
        self.assertEqual(self.sent("devmode_pair"), [], "its first moment starts when it's seen")
        self.settle()
        self.press("confirm")
        self.assertEqual(self.sent("devmode_pair"), [{"cmd": "devmode_pair", "accept": True}])

    def test_it_wakes_the_screen(self):
        c = self.connect()
        self.state(on=True)
        c.sleep = "off"
        self.asking()
        self.assertEqual(c.sleep, "awake")
        self.assertEqual(self.kinds("screen_wake")[-1]["source"], "devmode_pair")

    def test_over_the_power_menu(self):
        c = self.connect()
        c.open_power_menu("power_button")
        self.asking()
        self.assertEqual(c.power_view(), {}, "the prompt's on screen instead")
        self.assertEqual(self.dialog()["kind"], "devpair")
        self.settle()
        self.press("left", "confirm")
        self.assertEqual(self.sent("devmode_pair"), [{"cmd": "devmode_pair", "accept": True}])
        self.assertEqual(c.power_view()["menu"], True, "back once it's answered")

    def test_couchmix_system_gone(self):
        c = self.connect()
        self.asking()
        self.system.up = False
        c.on_system_down()
        self.assertEqual(self.dialog(), {})

    def test_a_refusal_is_only_logged(self):
        c = self.to_screen(on=True, system=True, system_how="card")
        c.on_system({"reply_to": "devmode_pair", "ok": False, "error": "not_pending"})
        self.assertEqual(self.kinds("system_refused")[-1]["error"], "not_pending")
        self.assertEqual(self.view()["note"], "")

    def test_the_code_is_never_logged(self):
        self.connect()
        self.asking()
        self.settle()
        self.press("left", "confirm")
        self.assertNotIn("482913", repr(self.logged))
        self.assertEqual(self.kinds("devmode_pair_shown")[-1]["fingerprint"], FP)

    def test_hostile_requests_are_cleaned(self):
        c = self.connect()
        for bad in (dict(code="48291"), dict(code="4829130"), dict(code="١٢٣٤٥٦"), dict(code=482913),
                    dict(code="48 913"), dict(fingerprint=""), dict(fingerprint=None), dict(fingerprint=["x"])):
            self.asking(**bad)
            self.assertEqual(self.dialog(), {}, bad)
        for pending in ("482913", ["482913"], 7, True):
            c.on_system({**system_state(), "devmode": dev(on=True, pair=listening(pending=pending))})
            self.assertEqual(self.dialog(), {}, pending)
        for pair in ("on", None, [1]):
            c.on_system({**system_state(), "devmode": {**dev(on=True), "pair": pair}})
            self.assertEqual(self.dialog(), {}, pair)
        self.asking(name="M" * 300 + "\x00\x1b]0;x\x07", comment="‮evil\r\nme", peer="1.2.3.4\x00" + "9" * 100)
        d = self.dialog()
        self.assertEqual(d["who"], "M" * 40)
        self.assertEqual(d["from"], "evil  me, from 1.2.3.4" + "9" * 56)
        self.assertTrue(all(ch.isprintable() for v in d.values() for ch in v))

    def test_hostile_state_is_cleaned(self):
        c = self.connect()
        c.on_system({**system_state(), "devmode": {
            "available": "yes", "on": 1, "keys": True, "user": "u" * 100 + "\n", "host": ["x"],
            "extras": "rm -rf", "locked": {"x": 1}, "busy": "maybe", "error": "e" * 100,
            "system": 1, "system_how": "\x1b[2J" + "x" * 50,
            "pair": {"listening": "yes", "port": "7979", "error": 3, "pending": None,
                     "last": {"result": "added", "comment": "c" * 500, "fingerprint": 5, "added": "no",
                              "name": ["x"], "n": -1}}}})
        d = c.dev
        self.assertEqual((d["available"], d["on"], d["keys"], d["user"], d["host"], d["extras"], d["locked"],
                          d["busy"], d["error"], d["system"]),
                         (False, False, 0, "u" * 32, "couchmix", "none", None, None, "e" * 30, False))
        self.assertTrue(all(ch.isprintable() for ch in d["system_how"]) and len(d["system_how"]) <= 20)
        self.assertEqual(d["pair"], {"error": None, "pending": None,
                                     "last": {"result": "added", "comment": "c" * 100,
                                              "name": "", "added": True, "n": None}})
        self.assertEqual(devmode.clean_devmode("on", safe), {})
        self.assertEqual(devmode.clean_devmode({}, safe)["pair"], None)


class DuringSetup(DevBase):
    """The first-time setup: a computer can pair before it's done, and the
    prompt holds as it does over any screen."""

    def setup(self, online=False):
        c = self.connect()
        c.on_sup(profiles_msg(ONE))
        self.sys(online=online)
        self.assertEqual(c.screen, "pairing")
        self.assertTrue(c.setup)
        return c

    def sys(self, online=False, pending=None, **d):
        self.c.on_system({**system_state(), "network": network(in_use="Home" if online else None),
                          "setup": {"wanted": True},
                          "devmode": dev(on=True, pair=listening(pending=pending), **d), "identity": IDENTITY})

    def test_over_each_of_its_screens(self):
        c = self.setup()
        steps = []
        for step, code in (("pairing", "482913"), ("wifi", "111222"), ("wifipass", "123456"), ("profile", "654321")):
            if step == "wifi":
                c.setup_go("wifi")
            elif step == "wifipass":
                c.open_wifipass("Upstairs", "setup")
            elif step == "profile":
                c.setup_go("profile")
            screen = c.screen
            self.sys(pending=ask(code=code))  # a new request each time: its own code
            d = self.dialog()
            self.assertEqual((d["kind"], d["title"], d["focus"]), ("devpair", "Allow this computer?", "no"), step)
            self.press("left", "confirm")  # its first moment: not taken
            self.assertEqual(self.sent("devmode_pair")[len(steps):], [], step)
            self.settle()
            self.press("confirm")
            steps.append(step)
            self.assertEqual(self.sent("devmode_pair")[-1], {"cmd": "devmode_pair", "accept": True}, step)
            self.assertEqual((c.screen, self.dialog()), (screen, {}), "the setup's screen, as it was")
            self.sys()  # answered: couchmix-system no longer has it pending
        self.assertTrue(c.setup, "still setting up")
        self.assertEqual(c.wifi and c.wifi.get("kb") and c.wifi["kb"].text, "", "nothing typed by the presses")

    def test_b_is_dont_allow_and_the_step_stays(self):
        c = self.setup()
        self.sys(pending=ask())
        self.press("back")
        self.assertEqual(self.sent("devmode_pair"), [{"cmd": "devmode_pair", "accept": False}])
        self.assertEqual((c.screen, c.setup["step"]), ("pairing", "pairing"))

    def test_it_wakes_a_dim_screen(self):
        c = self.setup()
        c.sleep = "dim"
        self.sys(pending=ask())
        self.assertEqual(c.sleep, "awake")
        self.assertEqual(self.kinds("screen_wake")[-1]["source"], "devmode_pair")
        self.assertEqual(self.dialog()["kind"], "devpair")

    def test_picker_hides_under_devpair_and_home_does_not_close_screen(self):
        c = self.setup()
        self.sys()
        c.screen = "setuptv"
        c.open_picker("modes")
        self.assertTrue(c.picker_view())
        self.sys(pending=ask(code="222333"))
        self.assertEqual(self.dialog()["kind"], "devpair")
        self.assertEqual(c.picker_view(), {}, "picker hides while devpair modal is up")
        # Also outside setup: Home must not tear down Settings behind devpair.
        self.c.setup = None
        self.c.screen = "settings"
        self.c.go_home("test")
        self.assertEqual(self.c.screen, "settings")

    def test_failed_send_and_system_down_do_not_hide_devpair_forever(self):
        c = self.setup()
        self.sys(pending=ask(code="444555"))
        self.settle()
        orig_send = c.system.send
        c.system.send = lambda **kw: False
        try:
            self.press("confirm")
        finally:
            c.system.send = orig_send
        self.assertEqual(self.dialog()["kind"], "devpair", "failed send must not permanently dismiss prompt")
        c.devpair_answered = ("fp", "444555")
        c.on_system_down()
        self.assertIsNone(c.devpair_answered)
        self.assertIsNone(c.devpair_since)


class FromTheCard(DevBase):
    """couchmix prepare-card's pairing: nothing to answer, only a toast."""

    def card(self, n, name="Chris's MacBook"):
        return listening(last={"result": "card", "fingerprint": "", "comment": "", "name": name, "added": True,
                               "n": n})

    def test_a_toast_each_time(self):
        c = self.connect()
        self.state(on=True)
        self.state(on=True, pair=self.card(1))
        self.assertEqual(c.toasts_said[-1], "Chris's MacBook is paired, from the card.")
        self.assertEqual(self.dialog(), {}, "nothing to answer")
        self.state(on=True, pair=self.card(1))
        self.assertEqual(c.toasts_said.count("Chris's MacBook is paired, from the card."), 1, "the same one")
        self.state(on=True, pair=self.card(2, name=""))
        self.assertEqual(c.toasts_said[-1], "Your computer is paired, from the card.")
        self.assertEqual(self.kinds("devmode_card_paired")[-1]["name"], "")

    def test_not_the_one_there_already(self):
        """A launcher started after it: the state's first news isn't."""
        c = self.connect()
        self.state(on=True, pair=self.card(4))
        self.assertNotIn("from the card", " ".join(c.toasts_said))

    def test_during_the_setup(self):
        c = self.connect()
        c.on_sup(profiles_msg(ONE))
        base = {**system_state(), "network": network(in_use=None), "setup": {"wanted": True}}
        c.on_system({**base, "devmode": dev(on=True)})
        c.on_system({**base, "devmode": dev(on=True, pair=self.card(1, name="Lab"))})
        self.assertEqual((c.screen, c.toasts_said[-1]), ("pairing", "Lab is paired, from the card."))

    def test_the_last_pairing_row(self):
        self.to_screen(on=True, pair=self.card(1))
        row = next(r for r in self.view()["rows"] if r["label"] == "Last pairing")
        self.assertEqual((row["detail"], row["tone"]), ("Chris's MacBook, from the card", ""))


if __name__ == "__main__":
    unittest.main()
