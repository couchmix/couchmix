#!/usr/bin/env python3
"""Unit tests for profiles in console.py. The avatar, the
profile menu, Add and Edit profile with the keyboard and avatar picker,
Delete, Who's playing at boot and after the screen was off, a switch with a
game suspended, home's place per profile, and Guest. Standard library
only:

  python3 -m unittest tests.test_console_profiles      (from launcher/)
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from couchmix_launcher import osk, profiles as prof  # noqa: E402
from couchmix_launcher.navigation import LauncherMenus  # noqa: E402
from test_console import TO_AVATAR, Base, Sock, game  # noqa: E402
from test_console_living import screen  # noqa: E402

ONE = [{"id": "default", "name": "Player 1", "avatar": 0}]
TWO = ONE + [{"id": "p1", "name": "Sam", "avatar": 19}]


def profiles_msg(ps, active="default", reply=True):
    m = {"profiles": [dict(p) for p in ps], "active": active, "max": 8}
    return {"reply_to": "profiles", "ok": True, **m} if reply else {"event": "profiles", **m}


class ProfileBase(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp(prefix="profiles-")
        self.boot = os.path.join(self.tmp, "run", "couchmix-whos-playing")
        self.system = Sock()
        self.timers, self.logged = [], []
        self.c = self.console()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def console(self, place=None):
        return LauncherMenus(self.sup, self.inp, self.bt, self.log, self.timer, clock=self.clock,
                             system=self.system, place_path=place, boot_path=self.boot)

    def join(self, ps=ONE, active="default", **kw):
        c = self.connect(**kw)
        c.on_sup(profiles_msg(ps, active))
        return c

    def switch_to(self, ps, active):
        """The supervisor's answer to set_profile: its event, then the reply."""
        self.c.on_sup(profiles_msg(ps, active, reply=False))
        self.c.on_sup({"reply_to": "set_profile", "ok": True, "active": active, "changed": True})

    def pad(self, action, repeat=False):
        self.c.on_input({"event": "press", "action": action, "slot": 0, "key": "p0", "repeat": repeat})

    def idle(self, seconds, step=5.0):
        end = self.clock() + seconds
        while self.clock() < end:
            self.advance(min(step, end - self.clock()))


class OneProfile(ProfileBase):
    """One profile alone: nothing asks who's playing, the avatar is the
    profile's and A on it opens the menu."""

    def test_asks_for_the_profiles_and_shows_the_avatar(self):
        c = self.connect()
        self.assertIn("profiles", self.sup.cmds())
        self.assertEqual(c.header_view(), {"initial": "C", "pads": 1}, "the monogram until the supervisor says")
        c.on_sup(profiles_msg(ONE))
        self.assertEqual(c.header_view(), {"art": "Fox", "pads": 1})

    def test_nothing_asks_at_boot(self):
        c = self.join()
        self.assertEqual((c.screen, c.whos, c.dialog_view()), ("home", None, {}))
        self.assertTrue(os.path.exists(self.boot), "this boot has been looked at")

    def test_nothing_asks_after_the_screen_was_off(self):
        c = self.join()
        c.on_system(screen())
        self.idle(901)
        self.assertEqual(c.sleep, "off")
        self.pad("confirm")
        self.assertEqual((c.sleep, c.screen, c.launch_cmd), ("awake", "home", None))

    def test_the_avatar_opens_the_menu(self):
        c = self.join()
        self.press(*TO_AVATAR)
        self.press("confirm")
        v = c.pmenu_view()
        self.assertEqual([(r["kind"], r["label"], r["check"]) for r in v["rows"]],
                         [("profile", "Player 1", True), ("guest", "Guest", False), ("add", "Add profile", False)])
        self.assertEqual(v["focus"], 0)
        self.press("confirm", "confirm")  # Select the player already active
        self.assertEqual((c.pmenu, c.screen, self.sup.last("set_profile")), (None, "home", None))
        self.press(*TO_AVATAR, "confirm", "back")
        self.assertEqual((c.browsing_tabs, c.bar), (True, "avatar"))
        self.press("back")
        self.assertIsNone(c.pmenu)


class WhosPlaying(ProfileBase):
    def test_at_boot_with_two_the_last_one_focused(self):
        c = self.join(TWO, active="p1")
        self.assertEqual(c.screen, "whos")
        v = c.whos_view()
        self.assertEqual((v["title"], v["focus"]), ("Who's playing?", 1))
        self.assertEqual([(p["name"], p["art"]) for p in v["profiles"]],
                         [("Player 1", "Fox"), ("Sam", "Robot"), ("Guest", "")])
        self.press("back", "up", "down", "start")
        self.assertEqual(c.screen, "whos", "someone has to say")
        self.press("confirm")  # one A carries on
        self.assertEqual((c.screen, c.whos, self.sup.last("set_profile")), ("home", None, None))

    def test_once_a_boot(self):
        self.join(TWO)
        self.assertEqual(self.c.screen, "whos")
        self.c = c = self.console()  # the launcher restarts
        self.join(TWO)
        self.assertEqual(c.screen, "home")
        os.remove(self.boot)  # a reboot empties the runtime directory
        self.c = c = self.console()
        self.join(TWO)
        self.assertEqual(c.screen, "whos")

    def test_choosing_another_switches(self):
        c = self.join(TWO)
        self.press("right", "confirm")
        self.assertEqual(self.sup.last("set_profile"), {"cmd": "set_profile", "id": "p1"})
        self.assertEqual(c.screen, "whos", "until the supervisor says")
        self.switch_to(TWO, "p1")
        self.assertEqual((c.screen, c.profile, c.header_view()["art"]), ("home", "p1", "Robot"))
        self.assertEqual(self.kinds("profile")[-1], {"kind": "profile", "id": "p1", "from": "default", "ours": True})

    def test_after_the_screen_was_off(self):
        c = self.join(TWO)
        self.press("confirm")
        c.on_system(screen())
        self.press("right")
        self.idle(121)
        self.assertEqual(c.sleep, "dim")
        self.pad("right")
        self.assertEqual((c.sleep, c.screen), ("awake", "home"), "not from dim")
        self.idle(301)
        self.assertEqual(c.sleep, "off")
        self.pad("confirm")
        self.assertEqual((c.sleep, c.screen, c.whos_view()["focus"]), ("awake", "whos", 0))
        self.assertEqual(self.kinds("whos_open")[-1]["why"], "wake")
        self.assertEqual(self.sup.last("set_profile"), None, "the waking press does nothing else")
        self.pad("confirm")
        self.assertEqual(c.screen, "home")

    def test_over_a_suspended_game_another_asks_first(self):
        c = self.join(TWO, state="running")
        c.on_sup({"reply_to": "status", "ok": True, "state": "running", "game": "a1"})
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        c.on_system(screen())
        self.idle(901)
        self.pad("confirm")  # wakes it, and does nothing else
        self.assertEqual(c.screen, "whos")
        self.press("right", "confirm")
        d = c.dialog_view()
        self.assertEqual((d["title"], d["yes"], d["no"], d["focus"]),
                         ("Close Alpha and switch to Sam?", "Close and switch", "Cancel", "yes"))
        self.assertEqual(d["body"], "Alpha is saved and closed first. Its save stays with Player 1.")
        self.press("right", "confirm")  # Cancel
        self.assertEqual((c.screen, c.confirm, self.sup.last("quit")), ("whos", None, None))
        self.press("confirm")
        self.press("confirm")  # Close and switch
        self.assertEqual(self.sup.last("quit")["cmd"], "quit")
        self.assertIsNone(self.sup.last("set_profile"), "not while the game is there")
        self.assertEqual(c.tile(*c.row_items()[0])["badge"], "Closing...")
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual(self.sup.last("set_profile"), {"cmd": "set_profile", "id": "p1"})
        self.switch_to(TWO, "p1")
        self.assertEqual((c.screen, c.profile), ("home", "p1"))

    def test_the_same_one_over_a_suspended_game_is_home_with_it(self):
        c = self.join(TWO, state="running")
        c.on_sup({"reply_to": "status", "ok": True, "state": "running", "game": "a1"})
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        c.open_whos("wake")
        self.press("confirm")
        self.assertEqual((c.screen, c.row_items()[c.row_index()][0]), ("home", ("game", "a1")))

    def test_the_pairing_screen_first_then_who(self):
        c = self.connect()
        c.on_input({"event": "pads", "pads": []})
        c.on_sup(profiles_msg(TWO))
        self.assertEqual(c.screen, "whos")
        self.advance(3.1)
        self.assertEqual(c.screen, "pairing", "no controller")
        self.press("back")
        self.assertEqual(c.screen, "whos", "still to say who's playing")
        self.assertEqual(self.kinds("whos_open")[-1]["why"], "boot")

    def test_back_over_the_pairing_screen_its_log_names_the_focus(self):
        c = self.connect()
        c.on_input({"event": "pads", "pads": []})
        c.on_sup(profiles_msg(TWO))
        self.press("right")  # off the one playing
        self.advance(3.1)
        self.assertEqual(c.screen, "pairing")
        self.press("back")
        self.assertEqual((c.screen, c.whos_view()["focus"], c.profile), ("whos", 1, "default"))
        self.assertEqual(self.kinds("whos_open")[-1]["focus"], "p1", "the avatar focused, not the one playing")

    def test_home_leaves_it_as_the_one_playing(self):
        c = self.join(TWO)
        c.press("home", "keyboard")
        self.assertEqual((c.screen, c.profile), ("home", "default"))


class Menu(ProfileBase):
    def test_choose_another(self):
        c = self.join(TWO)
        self.press("confirm")  # Who's playing: Player 1
        self.press("right", *TO_AVATAR, "confirm", "right", "right", "confirm")
        self.assertEqual(self.sup.last("set_profile"), {"cmd": "set_profile", "id": "p1"})
        self.switch_to(TWO, "p1")
        self.assertEqual((c.screen, c.bar, c.row_index()), ("home", None, 0), "home, from the start of the row")

    def test_another_with_a_game_suspended_asks_first(self):
        c = self.join(TWO, state="running")
        self.press("confirm")
        c.on_sup({"reply_to": "status", "ok": True, "state": "running", "game": "a1"})
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.press(*TO_AVATAR, "confirm", "right", "right", "confirm")
        self.assertEqual(c.dialog_view()["title"], "Close Alpha and switch to Sam?")
        c.on_input({"event": "pads", "state": "paused", "pads": [{"key": "p0", "slot": 0}]})
        self.press("confirm")
        self.assertEqual(c.switch, ("profile", "p1"))
        c.on_sup({"reply_to": "quit", "ok": False, "error": "no game"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual(self.sup.last("set_profile")["id"], "p1")

    def test_a_refusal_says_why(self):
        c = self.join(TWO)
        self.press("confirm", *TO_AVATAR, "confirm", "right", "right", "confirm")
        self.assertEqual(self.sup.last("set_profile")["id"], "p1")
        c.on_sup({"reply_to": "set_profile", "ok": False, "error": "game", "detail": "close the game first"})
        self.assertEqual((c.profile, c.profile_sent), ("default", None))
        self.assertEqual(c.toasts_said[-1], "Close The game first.")

    def test_no_add_at_eight(self):
        """Guest isn't one of them."""
        ps = [{"id": f"p{i}", "name": f"P{i}", "avatar": i} for i in range(8)]
        c = self.join(ps, active="p0")
        c.whos = None
        c.set_screen("home")
        self.press(*TO_AVATAR, "confirm")
        for n, add in ((8, []), (7, ["add"])):
            c.on_sup(profiles_msg(ps[:n], active="p0", reply=False))
            self.assertEqual([r["kind"] for r in c.pmenu_view()["rows"]], ["profile"] * n + ["guest"] + add)
            self.assertEqual(len(c.pmenu_items()), len(c.pmenu_view()["rows"]))

    def test_second_row_actions_follow_the_player(self):
        people = [{"id": f"p{i}", "name": f"Player {i}", "avatar": i} for i in range(7)]
        c = self.join(people, active="p0")
        self.press("confirm", *TO_AVATAR, "confirm", "right", "right", "right", "down")
        self.assertEqual(c.pmenu_view()["focus"], 6)
        c.on_sup(profiles_msg(people[:-1], active="p0", reply=False))
        self.assertEqual(c.pmenu_items()[c.pmenu_view()["focus"]], ("profile", prof.GUEST))
        self.press("up")
        self.assertEqual(c.pmenu_view()["focus"], 2)
        self.press("confirm")
        self.assertEqual(self.sup.last("set_profile")["id"], "p2")

    def test_closes_when_a_game_takes_the_screen(self):
        c = self.join()
        self.press(*TO_AVATAR, "confirm")
        c.on_sup({"event": "state", "state": "launching", "game": "dev:x"})
        self.assertIsNone(c.pmenu)


class Guest(ProfileBase):
    """Guest is a choice wherever a player is chosen, and keeps nothing.
    The supervisor calls it None."""

    def suspend(self, **session):
        self.c.on_sup({"reply_to": "status", "ok": True, "state": "running", "game": "a1"})
        self.c.on_sup({"event": "state", "state": "paused", "game": "a1", **session})

    def lock(self, game="restricted", **session):
        locked = {"enabled": True, "unlocked": False, "resume_locked": True, "retry_after": 0}
        self.c.on_sup({"event": "parental", "parental": locked})
        self.c.on_sup({"event": "state", "state": "paused", "game": game, "parental": locked, **session})

    def test_chosen_in_the_menu_and_left_again(self):
        c = self.join()
        self.press(*TO_AVATAR, "confirm", "right", "right", "confirm")
        self.assertEqual(self.sup.last("set_profile"), {"cmd": "set_profile", "id": None})
        self.switch_to(ONE, None)
        self.assertEqual((c.screen, c.profile, c.profile_sent), ("home", prof.GUEST, None))
        self.assertEqual(c.header_view(), {"art": "", "guest": True, "pads": 1})
        self.assertEqual(c.toasts_said, ["Playing as Guest. Your progress won't be saved."])
        self.press(*TO_AVATAR, "confirm")
        v = c.pmenu_view()
        self.assertEqual((v["player"], v["guest"], v["deletable"], v["focus"]), ("Guest", True, False, 1))
        self.assertEqual([r["label"] for r in v["rows"] if r["check"]], ["Guest"])
        self.press("up")  # past Edit profile: there's nothing to edit
        self.assertEqual((c.browsing_tabs, c.bar), (True, "avatar"))
        self.press("confirm", "right", "left", "confirm")
        self.assertEqual(self.sup.last("set_profile"), {"cmd": "set_profile", "id": "default"})
        self.switch_to(ONE, "default")
        self.assertEqual((c.screen, c.header_view()), ("home", {"art": "Fox", "pads": 1}))
        self.assertEqual(len(c.toasts_said), 1)

    def test_its_message_goes_once_a_profile_plays(self):
        c = self.join()
        for ahead in (None, "Pad connected."):
            with self.subTest(ahead=ahead):
                if ahead:
                    c.say(ahead)
                self.switch_to(ONE, None)
                self.assertIn("as Guest", " ".join([c.next_toast(), *c.toast_queue]))
                self.switch_to(ONE, "default")
                self.assertEqual((c.toast, c.toast_queue), (ahead, []))

    def test_after_the_screen_was_off_a_lone_owner_is_asked(self):
        """They'd play on without their saves."""
        c = self.join()
        self.switch_to(ONE, None)
        c.on_system(screen())
        for actions, chosen in ((["confirm"], None), (["left", "confirm"], "default")):
            self.idle(901)
            self.pad("confirm")
            self.assertEqual((c.screen, [p["name"] for p in c.whos_view()["profiles"]], c.whos_view()["focus"]),
                             ("whos", ["Player 1", "Guest"], 1))
            self.press(*actions)
            self.assertEqual((self.sup.last("set_profile") or {}).get("id"), chosen)
        self.switch_to(ONE, "default")
        self.assertEqual((c.screen, c.whos), ("home", None))

    def test_the_picker_closes_when_the_guest_leaves_elsewhere(self):
        c = self.join()
        self.switch_to(ONE, None)
        c.open_whos("wake")
        c.on_sup(profiles_msg(TWO, None, reply=False))
        self.assertEqual((c.screen, c.whos_view()["focus"]), ("whos", 1))
        c.on_sup(profiles_msg(ONE, "default", reply=False))
        self.assertEqual((c.screen, c.whos), ("home", None))

    def test_home_starts_over_and_each_profile_keeps_its_place(self):
        path = os.path.join(self.tmp, "launcher-state.json")
        self.c = c = self.console(place=path)
        self.join(TWO)
        self.press("confirm", "right", "right")
        self.switch_to(TWO, None)
        self.assertEqual(c.row_index(), 0)
        self.press("right")
        self.advance(1)
        self.c = c = self.console(place=path)  # the launcher restarts under the same Guest
        self.join(TWO, active=None)
        self.assertEqual((c.screen, c.profile, c.row_index(), c.toasts_said), ("home", prof.GUEST, 1, []))
        self.switch_to(TWO, "default")
        self.assertEqual(c.row_items()[c.row_index()][0], ("game", "b2"))
        self.assertEqual(c.places, {}, "the next Guest starts over too")

    def test_closing_a_game_says_what_a_guest_loses(self):
        guest, sam = {"slot": 0, "profile": None}, {"slot": 1, "profile": "p1"}
        session = {"gate_new_pads": True, "mounted_profiles": ["default", "p1"]}
        none, some, every = (("is saved and closed", " Each player keeps their own save.", "yes"),
                             ("is saved and closed", " Guest progress isn't saved.", "yes"),
                             ("is closed", " Guest progress isn't saved.", "no"))
        for active, players, (closed, after, focus) in (
                (None, [], every), (None, [guest], every), ("default", [guest], every),
                (None, [guest, sam], some), ("default", [sam], none)):
            with self.subTest(active=active, players=players):
                self.c = self.console()
                c = self.join(TWO, active=active)
                c.to_home()
                self.suspend(**(dict(session, session_players=players) if players else {}))
                self.press("x")
                d = c.dialog_view()
                self.assertEqual((d["body"], d["focus"]),
                                 (f"Alpha {closed}." + (after if "Guest" in after else ""), focus))
                self.press("back")
                c.choose_profile(prof.GUEST if active else "default", "menu")
                d = c.dialog_view()
                self.assertEqual((d["body"], d["focus"]), (f"Alpha {closed} first.{after}", focus))
                self.press("back")
                c.open_review("once", token="grant", game=game("github:me/x/x", "X", tag="v1", asset_id=7))
                self.assertIn(f"The paused game {closed} first." + (after if "Guest" in after else ""),
                              c.parent_view()["note"])
                self.lock()  # who's playing is hidden now, not what they lose
                c.choose_profile(prof.GUEST if active else "default", "menu")
                d = c.dialog_view()
                self.assertEqual((d["body"], d["focus"]), (f"The paused game {closed} first.{after}", focus))
                self.press("back")
                c.power_ask = "reboot"
                self.assertIn(f"The game {closed} first.", c.dialog_view()["body"])
                self.press("back")
                c.on_system({"event": "system", "power": {"action": "reboot", "state": "quitting", "detail": None}})
                self.assertEqual(c.power_view()["detail"], "Closing the game first." if closed == "is closed"
                                 else "Saving and closing the game first.")

    def test_a_game_locked_while_guests_play_it(self):
        """The lock hides them, but not what they lose."""
        c = self.join(TWO)
        c.to_home()
        c.on_sup({"event": "state", "state": "running", "game": "a1", "gate_new_pads": True,
                  "mounted_profiles": ["default"], "session_players": [{"slot": 0, "profile": None}]})
        for closed, after in (("closed", " Guest progress isn't saved."),
                              ("saved and closed", " Its save stays with Player 1.")):
            self.lock()
            c.choose_profile("p1", "menu")
            self.assertEqual(c.dialog_view()["body"], f"The paused game is {closed} first.{after}")
            self.press("back")
            c.on_sup({"event": "state", "state": "idle"})  # and then another game

    def test_a_launcher_that_restarts_over_a_locked_game(self):
        """The lock doesn't hide an approved game, so we're told who plays it."""
        for active, player, words in (("default", None, "closed first. Guest progress isn't saved."),
                                      (None, "p1", "saved and closed first.")):
            with self.subTest(active=active):
                self.c = self.console()
                c = self.join(TWO, active)
                self.lock("a1", gate_new_pads=True, mounted_profiles=["p1"],
                          session_players=[{"slot": 0, "profile": player}])
                self.assertEqual((c.closes_words("Alpha"), c.session_state), ("Alpha is " + words, {}))

    def test_another_game_after_a_reconnect(self):
        c = self.join(TWO)
        c.to_home()
        self.suspend(gate_new_pads=True, mounted_profiles=[], session_players=[{"slot": 0, "profile": None}])
        self.assertEqual(c.closes_words("Alpha"), "Alpha is closed first. Guest progress isn't saved.")
        c.on_sup_down()
        c.on_sup_up()
        c.on_sup({"reply_to": "status", "ok": True, "state": "paused", "game": "b2"})
        self.assertEqual(c.closes_words("Beta"), "Beta is saved and closed first.")

    def test_cancel_goes_back_to_the_suspended_game(self):
        for action, screen, tab, resumed in (("confirm", "home", None, True), ("up", "home", "home", False),
                                             ("down", "shelves", None, False)):
            with self.subTest(action=action):
                self.sup.sent.clear()
                self.c = self.console()
                c = self.join()
                c.to_home()
                self.suspend()
                self.press(*TO_AVATAR, "confirm", "right", "right", "confirm")
                self.assertEqual(c.dialog_view()["title"], "Close Alpha and switch to Guest?")
                self.press("back")
                self.assertEqual(c.home_view()["browse"]["hint"]["label"], "Resume Alpha")
                self.press(action)
                self.assertEqual((c.screen, c.header_view().get("tabFocus"), bool(self.sup.last("resume"))),
                                 (screen, tab, resumed))

    def test_starting_another_game_closes_the_guests(self):
        c = self.join(active=None)
        self.press("confirm")
        self.suspend()
        c.on_sup({"reply_to": "library", "ok": True,
                  "games": [game("a1", "Alpha", last_played=2), game("e5", "Echo", last_played=1)]})
        self.press("right", "confirm")
        d = c.dialog_view()
        self.assertEqual((d["title"], d["body"]), ("Close Alpha and start Echo?",
                                                   "Alpha is closed first. Guest progress isn't saved."))

    def test_game_info_says_nothing_is_kept(self):
        c = self.join()
        for rec, fact in ((game("dev:x", "X", source="dev"), "Not kept for Guest"),
                          (game("a1", "Alpha", state="not_installed"), None)):
            for pid in (None, "default"):
                with self.subTest(game=rec["id"], profile=pid):
                    self.switch_to(ONE, pid)
                    c.on_sup({"reply_to": "library", "ok": True, "games": [rec]})
                    c.open_game(rec["id"])
                    facts = {f["label"]: f["value"] for f in c.page_view()["facts"]}
                    self.assertEqual(facts.get("Save data"), None if pid else fact)
                    c.to_home()

    def test_the_setup_still_names_the_first_profile(self):
        c = self.join(active=None)
        self.press("confirm")
        c.setup = {"step": "profile", "tv_skipped": None, "wifi_skipped": None}
        c.setup_show()
        self.assertEqual((c.pform.pid, c.pform.kb.text, c.pform.avatar), ("default", "Player 1", 0))
        self.press("start")
        c.on_sup({"reply_to": "edit_profile", "ok": True, "id": "default"})
        self.assertEqual(self.sup.last("set_profile"), {"cmd": "set_profile", "id": "default"})


class Form(ProfileBase):
    def open_add(self, ps=ONE):
        c = self.join(ps)
        if c.screen == "whos":
            self.press("confirm")
        self.press(*TO_AVATAR, "confirm")
        self.press("right")
        items = c.pmenu_items()
        for _ in range([k for k, _ in items].index("add")):
            self.press("right")
        self.press("confirm")
        self.assertEqual(c.screen, "profile")
        return c

    def type_name(self, name):
        """On the pad: the keys osk.NAMES has, by moving to each."""
        f = self.c.pform
        for ch in name:
            want = " " if ch == " " else ch.lower()
            target = next(k for row in osk.NAMES for k in row
                          if (k.action == osk.SPACE and want == " ") or (not k.action and k.label == want))
            if ch.isalpha() and ch.isupper() != f.kb.shift:
                self.press("y")
            for _ in range(10):
                if f.area == "keys" and f.kb.focused() is target:
                    break
                r = next(i for i, row in enumerate(osk.NAMES) if target in row)
                if f.area != "keys":
                    self.press("down")
                elif f.kb.row < r:
                    self.press("down")
                elif f.kb.row > r:
                    self.press("up")
                else:
                    self.press("right" if f.kb.focused().col < target.col else "left")
            self.press("confirm")

    def test_add_types_a_name_and_switches(self):
        c = self.open_add()
        v = c.pform_view()
        self.assertEqual((v["title"], v["text"], v["area"]), ("Add profile", "", "keys"))
        self.assertEqual(v["shiftMode"], osk.SHIFT_ONCE, "a name starts with a capital")
        self.type_name("Sam")
        self.assertEqual(c.pform.kb.text, "Sam", "a capital, then small letters")
        while c.pform.area not in ("field", "avatar"):
            self.press("up")
        if c.pform.area == "field":
            self.press("right")
        self.assertEqual(c.pform.area, "avatar")
        self.press("start")
        self.assertEqual(self.sup.last("add_profile"), {"cmd": "add_profile", "name": "Sam",
                                                       "avatar": c.pform.avatar})
        self.assertEqual(c.pform_view()["note"], "Adding...")
        self.press("x")
        self.assertEqual(c.pform.kb.text, "Sam", "nothing while it's on its way")
        c.on_sup(profiles_msg(TWO, reply=False))
        c.on_sup({"reply_to": "add_profile", "ok": True, "id": "p1"})
        self.assertEqual(self.sup.last("set_profile"), {"cmd": "set_profile", "id": "p1"})
        self.switch_to(TWO, "p1")
        self.assertEqual((c.screen, c.profile, c.whos), ("home", "p1", None), "no Who's playing for the new one")

    def test_focus_goes_round_field_avatar_and_keys(self):
        c = self.open_add()
        f = c.pform
        self.press("up")
        self.assertEqual((f.area, c.pform_view()["row"]), ("field", -1))
        self.press("up")
        self.assertEqual((f.area, f.kb.row), ("keys", len(osk.NAMES) - 1), "round to the bottom row")
        self.assertEqual(f.kb.focused().label, "!")
        self.press("down")
        self.assertEqual(f.area, "field")
        self.press("right")
        self.assertEqual(f.area, "avatar", "Choose avatar sits beside the field in the right rail")
        self.press("right")
        self.assertEqual(f.area, "avatar", "nothing past Choose avatar")
        self.press("down")
        self.assertEqual((f.area, f.kb.row, f.kb.focused().action), ("keys", 0, osk.DELETE))
        self.press("up")
        self.assertEqual(f.area, "avatar", "up from the right rail returns to Choose avatar")
        self.press("up")
        self.assertEqual((f.area, f.kb.focused().action), ("keys", osk.DONE))
        self.press("down")
        self.assertEqual(f.area, "avatar", "down from Done wraps to Choose avatar")
        self.press("left")
        self.assertEqual(f.area, "field")
        self.press("down")
        self.assertEqual((f.area, f.kb.row, f.kb.focused().label), ("keys", 0, "0"))

    def test_an_empty_name_or_one_taken(self):
        c = self.open_add(TWO)
        self.press("start")
        self.assertEqual((c.pform_view()["note"], self.sup.last("add_profile")), ("Type a name first.", None))
        c.type_text("  sam ")  # a real keyboard
        self.assertEqual((c.pform.area, c.pform_view()["note"]), ("field", ""))
        self.press("confirm")
        self.assertEqual(c.pform_view()["note"], "Another profile has that name.")
        self.assertIsNone(self.sup.last("add_profile"))
        c.type_text("my")
        self.press("confirm")
        self.assertEqual(self.sup.last("add_profile")["name"], "sam my")
        c.on_sup({"reply_to": "add_profile", "ok": False, "error": "too_many"})
        self.assertEqual((c.screen, c.pform_view()["note"]), ("profile", "There can be 8 profiles at most."))

    def test_name_with_space_and_punctuation(self):
        c = self.open_add()
        self.type_name("Jo Ann-2")
        self.assertEqual(c.pform.kb.text, "Jo Ann-2")

    def test_sixteen_characters_at_most(self):
        c = self.open_add()
        c.type_text("Abcdefghijklmnopqrstu")
        self.assertEqual(c.pform.kb.text, "Abcdefghijklmnop")

    def test_b_goes_back_to_the_avatar(self):
        c = self.open_add()
        self.type_name("Al")
        self.press("back")
        self.assertEqual((c.screen, c.bar, c.pform, self.sup.last("add_profile")), ("home", "avatar", None, None))

    def test_edit_saves_the_name_and_avatar(self):
        c = self.join()
        self.press(*TO_AVATAR, "confirm", "up", "right", "confirm")
        self.assertFalse(c.pmenu_view()["deletable"])
        self.assertEqual(c.pmenu_view()["before"], "Player 1")
        self.press(*(["x"] * 8))
        c.type_text("Chris")
        self.assertEqual(c.pmenu_view()["keyRow"], osk.FIELD)
        self.press("confirm")
        self.assertEqual(self.sup.last("edit_profile"),
                         {"cmd": "edit_profile", "id": "default", "name": "Chris", "avatar": 0})
        c.on_sup(profiles_msg([{"id": "default", "name": "Chris", "avatar": 0}], reply=False))
        c.on_sup({"reply_to": "edit_profile", "ok": True})
        self.press("down", "confirm", "right", "confirm")
        self.assertEqual(self.sup.last("edit_profile"),
                         {"cmd": "edit_profile", "id": "default", "name": "Chris", "avatar": 1})
        c.on_sup({"reply_to": "edit_profile", "ok": False, "error": "busy"})
        self.assertEqual(c.pmenu_view()["editor"], "avatar")
        self.assertTrue(c.pmenu_view()["note"])
        self.press("confirm")
        c.on_sup({"reply_to": "edit_profile", "ok": True})
        self.assertEqual(c.pmenu_view()["editor"], "")


class Delete(ProfileBase):
    def edit(self, ps=TWO, active="p1"):
        c = self.join(ps, active=active)
        if c.screen == "whos":
            self.press("confirm")
        self.press(*TO_AVATAR, "confirm")
        self.press("up", "right")
        return c

    def to_delete(self):
        self.press("down", "down")
        self.assertEqual(self.c.pmenu_view()["editRow"], 2)

    def test_asks_starting_on_cancel_then_deletes(self):
        c = self.edit()
        self.assertTrue(c.pmenu_view()["deletable"])
        self.to_delete()
        self.press("confirm")
        d = c.dialog_view()
        self.assertEqual((d["title"], d["yes"], d["no"], d["focus"]),
                         ("Delete Sam and Sam's saves?", "Delete", "Cancel", "no"))
        self.press("confirm")  # Cancel
        self.assertEqual((c.screen, c.confirm, self.sup.last("delete_profile")), ("home", None, None))
        self.press("confirm", "left", "confirm")
        self.assertEqual(self.sup.last("delete_profile"), {"cmd": "delete_profile", "id": "p1"})
        c.on_sup(profiles_msg(ONE, reply=False))
        c.on_sup({"reply_to": "delete_profile", "ok": True, "active": "default", "saves_removed": True})
        self.assertEqual((c.screen, c.profile, c.pform), ("home", "default", None), "one left: home")
        self.assertEqual(c.toasts_said[-1], "Deleted Sam.")
        self.press("confirm")
        self.assertEqual((c.pmenu, c.launch_cmd["game"]), (None, "a1"), "and its buttons are Home's")

    def test_with_two_left_who_is_playing_now(self):
        three = TWO + [{"id": "p2", "name": "Kim", "avatar": 9}]
        c = self.edit(three, active="p2")
        self.to_delete()
        self.press("confirm", "left", "confirm")
        c.on_sup(profiles_msg(TWO, reply=False))
        c.on_sup({"reply_to": "delete_profile", "ok": True, "active": "default", "saves_removed": True})
        self.assertEqual((c.screen, c.whos_view()["focus"]), ("whos", 0))

    def test_not_while_its_game_is_suspended(self):
        c = self.join(TWO, state="running")
        self.press("confirm")
        c.on_sup({"reply_to": "status", "ok": True, "state": "running", "game": "a1"})
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.press(*TO_AVATAR, "confirm", "up", "right")
        self.assertFalse(c.pmenu_view()["deletable"])

    def test_a_refusal_is_said(self):
        c = self.edit()
        self.to_delete()
        self.press("confirm", "left", "confirm")
        c.on_sup({"reply_to": "delete_profile", "ok": False, "error": "last_profile"})
        self.assertEqual(c.toasts_said[-1], "The last profile can't be deleted.")
        self.assertEqual(c.screen, "home")


class Place(ProfileBase):
    def test_each_profile_has_its_place(self):
        path = os.path.join(self.tmp, "launcher-state.json")
        self.c = c = self.console(place=path)
        self.join(TWO)
        self.press("confirm")  # Who's playing: Player 1
        self.press("right", "right")
        self.assertEqual(c.row_items()[c.row_index()][0], ("game", "b2"))
        self.press(*TO_AVATAR, "confirm", "right", "right", "confirm")
        self.switch_to(TWO, "p1")
        self.assertEqual(c.row_index(), 0, "Sam's own place: the start")
        self.press("right")
        self.press(*TO_AVATAR, "confirm", "right", "left", "confirm")
        self.switch_to(TWO, "default")
        self.assertEqual(c.row_items()[c.row_index()][0], ("game", "b2"), "Player 1's, back")
        self.advance(1)
        with open(path) as f:
            kept = json.load(f)
        self.assertEqual((kept["profile"], kept["focus"]), ("default", ["game", "b2"]))
        self.assertEqual(kept["places"], {"p1": {"focus": ["game", "c3"], "index": 1}})
        # A restart, with Sam chosen meanwhile from elsewhere (the bench).
        self.c = c = self.console(place=path)
        self.join(TWO, active="p1")
        self.assertEqual(c.row_items()[c.row_index()][0], ("game", "c3"))
        self.press("confirm") if c.screen == "whos" else None

    def test_a_place_with_no_profile_is_the_active_ones(self):
        path = os.path.join(self.tmp, "launcher-state.json")
        with open(path, "w") as f:
            json.dump({"focus": ["game", "c3"], "index": 1}, f)
        self.c = c = self.console(place=path)
        self.join()
        self.assertEqual((c.row_items()[c.row_index()][0], c.background), (("game", "c3"), "auto"))

    def test_a_deleted_profiles_place_goes(self):
        c = self.join(TWO)
        self.press("confirm")
        c.places["p1"] = {"focus": ("game", "c3"), "index": 1}
        c.on_sup(profiles_msg(ONE, reply=False))
        self.assertEqual(c.places, {})


class NameKeyboard(unittest.TestCase):
    def test_capitals_start_each_word(self):
        kb = osk.Keyboard("", names=True)
        self.assertTrue(kb.shift)
        kb.insert("A")
        self.assertFalse(kb.shift)
        kb.insert("l")
        kb.insert(" ")
        self.assertTrue(kb.shift)
        kb.toggle_shift()
        kb.insert("b")
        self.assertEqual(kb.text, "Al b")
        kb.backspace()
        self.assertTrue(kb.shift, "back after a space")

    def test_shift_follows_a_real_keyboard_and_the_caret(self):
        kb = osk.Keyboard("", names=True)
        kb.type_text("Sam ")
        self.assertTrue(kb.shift, "a word typed on a real keyboard, then the pad's next key")
        kb.type_text("L")
        self.assertFalse(kb.shift)
        kb.caret_home()
        self.assertTrue(kb.shift)
        kb.caret(2)
        self.assertFalse(kb.shift)
        kb.caret_end()
        kb.focus_field()
        kb.move(-1, 0)
        self.assertTrue(kb.shift, "after the space")
        url = osk.Keyboard()
        url.type_text("x y")
        url.caret_home()
        self.assertFalse(url.shift, "the URL keyboard has no capitals of its own")

    def test_the_layout_spans_twelve_and_has_a_space(self):
        for row in osk.NAMES:
            self.assertEqual(sum(k.span for k in row), osk.COLS)
        self.assertIn(osk.SPACE, {k.action for row in osk.NAMES for k in row})

    def test_typed_and_pasted_names_keep_their_spaces(self):
        kb = osk.Keyboard("", names=True)
        kb.type_text("Mary\tAnn\n")
        self.assertEqual((kb.text, kb.value()), ("Mary Ann ", "Mary Ann"))

    def test_search_keyboard_starts_empty(self):
        kb = osk.Keyboard()
        self.assertEqual((kb.text, kb.shift, kb.max_len), ("", False, osk.MAX_LEN))


if __name__ == "__main__":
    unittest.main()
