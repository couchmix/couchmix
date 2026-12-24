#!/usr/bin/env python3
"""Unit tests for Wi-Fi and the first-time setup in the launcher's logic
(netsetup.py, mixed into console.py): Settings > Network, the password keyboard, joining and
forgetting, and the first-time setup. couchmix-system's network state is
built as its network.py sends it. Standard library only:

  python3 -m unittest tests.test_console_network      (from launcher/)
"""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from keyboard_driver import plan_password

from couchmix_launcher import osk  # noqa: E402
from couchmix_launcher.navigation import LauncherMenus  # noqa: E402
from couchmix_launcher.netsetup import PASSWORD_PEEK_S, SETTLE_S, join_words, signal_bars  # noqa: E402
from test_console import TO_GEAR, Base, Sock  # noqa: E402
from test_console_profiles import ONE, TWO, profiles_msg  # noqa: E402
from test_console_settings import system_state  # noqa: E402

HOME, UP, CAFE, GARAGE, NEIGH = "Couchmix Home", "Upstairs", "Cafe Guest", "Garage", "Neighbours 5G"


def nets(in_use=HOME, saved=(HOME,)):
    rows = [(HOME, 78, "psk"), (UP, 61, "psk"), (NEIGH, 44, "psk"), (CAFE, 30, "open"), (GARAGE, 15, "unsupported")]
    return [{"ssid": s, "signal": sig, "security": "" if k == "open" else "WPA2", "secure": k != "open", "kind": k,
             "in_use": s == in_use, "saved": s in saved} for s, sig, k in rows]


def network(in_use=HOME, connectivity="full", saved=(HOME,), ethernet=None, job=None, scanned=True, **kw):
    return {"available": True, "error": None, "ethernet": ethernet,
            "wifi": {"device": "wlan0", "state": "connected" if in_use else "disconnected",
                     "connected": bool(in_use), "ssid": in_use, "uuid": "u-" + (in_use or ""),
                     "signal": 78 if in_use else None, "security": "WPA2" if in_use else None},
            "connectivity": connectivity if in_use or ethernet else "none",
            "networks": nets(in_use, saved), "saved": list(saved), "scanning": False, "scanned": scanned,
            "job": job, **kw}


class NetBase(Base):
    def settle(self):
        """A moment on the Wi-Fi step: no A is taken just as it opens, or
        as what it shows changes (netsetup.SETTLE_S). The step is drawn
        first, as the backend draws it after every change."""
        self.c.setupwifi_view()
        self.advance(SETTLE_S)

    def setUp(self):
        super().setUp()
        self.system = Sock()
        self.c = LauncherMenus(self.sup, self.inp, self.bt, self.log, self.timer, clock=self.clock,
                               system=self.system)

    def sys(self, net=None, setup=False, country=None, tv="samsung-4k30", display=None):
        msg = system_state(tv=tv)
        if display is not None:
            msg["display"] = display
        msg["network"] = network() if net is None else net
        msg["setup"] = {"wanted": setup}
        if country is not None:
            msg["wifi_country"] = country
        self.c.on_system(msg)

    def to_network(self, net=None):
        c = self.connect()
        self.sys(net)
        self.press(*TO_GEAR, "confirm")
        for _ in range(3):
            self.press("down")
        self.assertEqual((c.screen, c.section()), ("settings", "network"))
        return c

    def groups(self):
        return {g["label"]: g for g in self.c.settings_view()["groups"]}

    def on_row(self, label):
        for _ in range(8):
            self.press("up")
        for _ in range(12):
            if next((r["label"] for g in self.c.settings_view()["groups"] for r in g["rows"] if r["focused"]),
                    None) == label:
                return
            self.press("down")
        self.fail(f"no row {label}")

    def job(self, n, state="done", **kw):
        j = {"n": n, "kind": "join", "ssid": kw.pop("ssid", UP), "state": state, "result": None, "error": None,
             "back_to": None}
        j.update(kw)
        return j

    def pad(self, *actions):
        """Presses as a pad's arrive, through couchmix-input (on_input), so
        the launcher logs them as it does on the console."""
        for a in actions:
            self.c.on_input({"event": "press", "action": a, "slot": 0, "key": "p0", "repeat": False})

    def secret_free(self, *secrets):
        """Not in the log, nor to be rebuilt from it: the pad's presses on
        the password keyboard, replayed on one of its own, mustn't spell it."""
        text = json.dumps(self.logged)
        for x in secrets:
            self.assertNotIn(x, text)
        kb, on = None, False
        for r in self.logged:
            if r["kind"] == "wifipass_open":
                kb, on = osk.Keyboard("", password=True), True
            elif r["kind"] in ("wifipass_close", "screen") and on:
                on = False
                for x in secrets:
                    self.assertNotEqual(kb.value(), x, "rebuilt from the log")
            elif on and r["kind"] == "pad_button" and r.get("action"):
                a = r["action"]
                if a in osk.MOVES:
                    kb.move(*osk.MOVES[a])
                elif a == "confirm":
                    kb.press()
                elif a == "x":
                    kb.backspace()
                elif a == "y":
                    kb.toggle_shift()
            elif on and r["kind"] == "focus_moved" and r.get("screen") == "wifipass":
                self.fail("the keyboard's focus is logged")


class Words(unittest.TestCase):
    def test_bars(self):
        self.assertEqual([signal_bars(s) for s in (None, 0, 10, 25, 49, 50, 74, 75, 100)], [0, 0, 1, 2, 2, 3, 3, 4, 4])

    def test_the_sentences(self):
        def w(**j):
            return join_words({"ssid": "Upstairs", "back_to": "Home", "state": "done", **j})[:2]
        self.assertEqual(w(state="connecting"), ("Joining Upstairs", "Connecting..."))
        self.assertEqual(w(state="checking"), ("Joining Upstairs", "Checking the internet..."))
        self.assertEqual(w(result="joined"), ("Connected to Upstairs", ""))
        self.assertEqual(w(result="joined", error="no_internet"), ("Connected to Upstairs", "It has no internet, though."))
        self.assertEqual(w(result="fell_back", error="wrong_password"),
                         ("Couldn't join Upstairs", "That password didn't work. Back on Home."))
        self.assertEqual(w(result="fell_back", error="timed_out"),
                         ("Couldn't join Upstairs", "Upstairs didn't respond in time. Back on Home."))
        self.assertEqual(w(result="fell_back", error="out_of_range"),
                         ("Couldn't join Upstairs", "Upstairs is out of range. Back on Home."))
        self.assertEqual(w(result="fell_back", error="no_internet"),
                         ("Couldn't join Upstairs", "Upstairs has no internet. Back on Home."))
        self.assertEqual(w(result="failed", error="wrong_password"), ("Couldn't join Upstairs", "That password didn't work."))
        self.assertEqual(w(result="fell_back", error="wrong_password", instead=True),
                         ("Couldn't join Upstairs", "That password didn't work. On Home now."))
        # The way back's only end that isn't being back: its connection gone.
        self.assertEqual(w(result="fallback_failed", error="out_of_range"),
                         ("Couldn't join Upstairs", "Upstairs is out of range. Home isn't saved any more, so the "
                                                    "console is offline."))

    def test_the_way_back(self):
        """The title mustn't say "Joining Azule-guest" over "Going back to
        Azule...", nor after 45 s that Azule hasn't come back while
        NetworkManager is still at it. The title says the join failed at
        once, and the line never says the way back failed: it's still
        trying, then what to do."""
        def w(**j):
            return join_words({"ssid": "Upstairs", "back_to": "Home", "state": "falling_back",
                               "error": "wrong_password", "following": True, **j}, b="B")[:2]
        self.assertEqual(w(), ("Couldn't join Upstairs", "That password didn't work. Going back to Home..."))
        self.assertEqual(w(slow=True), ("Couldn't join Upstairs",
                                        "That password didn't work. Still trying to get back on Home..."))
        self.assertEqual(w(slow=True, long=True, in_range=True),
                         ("Couldn't join Upstairs", "Still trying to get back on Home. If it isn't back in a few "
                                                    "minutes, try restarting the router. To use another network, "
                                                    "press B and choose it."))
        self.assertEqual(w(slow=True, long=True, in_range=False)[1],
                         "Home isn't in range. The console joins it by itself when it is. To use another network, "
                         "press B and choose it.")
        # A join of the network NetworkManager is bringing up already.
        self.assertEqual(join_words({"ssid": "Home", "state": "connecting", "following": True, "slow": True})[:2],
                         ("Joining Home", "Still trying to join Home..."))
        # Away from the join screen (a toast) there's no B to press.
        self.assertTrue(join_words({"ssid": "Upstairs", "back_to": "Home", "state": "falling_back", "long": True,
                                    "in_range": True})[1].endswith("try restarting the router."))

    def test_the_network_in_use_with_a_wrong_password(self):
        """Enter password on the network in use, mistyped: the way back is
        to the same network, with its saved password, which "Couldn't join
        Home ... Going back to Home..." wouldn't say."""
        def w(**j):
            return join_words({"ssid": "Home", "back_to": "Home", "state": "falling_back",
                               "error": "wrong_password", "following": True, **j})[:2]
        self.assertEqual(w(), ("Couldn't join Home", "That password didn't work. Going back to the saved password..."))
        self.assertEqual(w(slow=True)[1],
                         "That password didn't work. Still trying to get back on Home with the saved password...")
        self.assertEqual(w(state="done", result="fell_back")[1],
                         "That password didn't work. Back on Home with the saved password.")

    def test_a_restart_after_it_failed(self):
        """couchmix-system restarting mid-way back: the join had failed
        already, so the title doesn't go back to "Joining"."""
        self.assertEqual(join_words({"ssid": "Upstairs", "state": "done", "result": "failed", "error": "lost",
                                     "failed": "wrong_password"})[:2],
                         ("Couldn't join Upstairs", "That password didn't work. Settings > Network shows the network "
                                                    "the console is on."))


class NetworkSection(NetBase):
    def test_the_network_in_use_then_whats_nearby(self):
        self.to_network()
        g = self.groups()
        self.assertEqual(list(g), ["Wi-Fi", "Nearby networks"])
        cur = g["Wi-Fi"]["rows"][0]
        self.assertEqual((cur["kind"], cur["label"], cur["detail"], cur["signal"], cur["lock"]),
                         ("net", HOME, "Connected", 4, True))
        near = g["Nearby networks"]["rows"]
        self.assertEqual([(r["label"], r["detail"], r["signal"], r["lock"]) for r in near],
                         [(UP, "", 3, True), (NEIGH, "", 2, True), (CAFE, "", 2, False), (GARAGE, "", 1, True)])
        self.assertEqual(self.system.last("wifi_scan"), {"cmd": "wifi_scan"}, "a scan as it comes into view")

    def test_ethernet_above_wifi_and_whats_wrong(self):
        self.to_network(network(ethernet={"connected": True}, connectivity="limited"))
        g = self.groups()
        self.assertEqual(list(g), ["Ethernet", "Wi-Fi", "Nearby networks"])
        self.assertEqual((g["Ethernet"]["rows"][0]["label"], g["Ethernet"]["rows"][0]["detail"]), ("Ethernet", "Connected"))
        self.assertEqual(g["Wi-Fi"]["rows"][0]["detail"], "No internet")
        self.assertEqual(g["Nearby networks"]["more"], "1–3 of 4", "three in view under Ethernet")

    def test_nothing_yet_and_no_network_manager(self):
        self.to_network(network(in_use=None, scanned=False, networks=[]))
        g = self.groups()
        self.assertEqual(g["Wi-Fi"]["rows"][0]["label"], "Not connected")
        self.assertEqual(g["Nearby networks"]["note"], "Looking for networks...")
        self.sys({"available": False, "error": "nmcli isn't installed"})
        self.assertIn("NetworkManager isn't answering", self.c.settings_view()["groups"][0]["note"])

    def test_scans_while_its_up(self):
        c = self.to_network()
        n = self.system.cmds().count("wifi_scan")
        self.advance(20.1)
        self.assertEqual(self.system.cmds().count("wifi_scan"), n + 1)
        self.press("up")  # Controllers
        self.advance(20.1)
        self.advance(20.1)
        self.assertEqual(self.system.cmds().count("wifi_scan"), n + 1, "not once it's left")
        self.assertEqual(c.section(), "controllers")

    def test_joining_a_secured_network_with_its_password(self):
        c = self.to_network()
        self.press("confirm")  # in among the rows: the network in use
        self.press("down")  # Upstairs
        self.press("confirm")
        self.assertEqual(c.screen, "wifipass")
        v = c.wifipass_view()
        self.assertEqual((v["title"], v["hidden"], v["show"], v["text"]), (UP, True, "Show", ""))
        for a in plan_password("up the stairs")[:-1]:
            self.press(a)
        v = c.wifipass_view()
        self.assertEqual(v["text"], "•" * (len("up the stairs") - 1) + "s", "last char briefly peeked")
        self.advance(PASSWORD_PEEK_S)
        v = c.wifipass_view()
        self.assertEqual(v["text"], "•" * len("up the stairs"), "hidden after peek timeout")
        c.wifi["kb"].hidden = False
        self.assertEqual(c.wifipass_view()["text"], "up the stairs")
        self.press("start")
        self.assertEqual(c.screen, "wifijoin")
        self.assertEqual(self.system.last("wifi_join"), {"cmd": "wifi_join", "ssid": UP, "password": "up the stairs"})
        self.secret_free("up the stairs")
        self.assertEqual(c.wifijoin_view()["title"], "Joining Upstairs")
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 4})
        self.sys(network(job=self.job(4, state="checking")))
        self.assertEqual(c.wifijoin_view()["line"], "Checking the internet...")
        self.sys(network(in_use=UP, saved=(HOME, UP), job=self.job(4, result="joined")))
        v = c.wifijoin_view()
        self.assertEqual((v["title"], v["line"], v["tone"], v["button"]), ("Connected to Upstairs", "", "ok", "Done"))
        self.press("confirm")
        self.assertEqual((c.screen, c.section(), c.wifi), ("settings", "network", None))

    def test_a_wrong_password_goes_back_and_try_again_keeps_it(self):
        c = self.to_network()
        self.press("confirm", "down", "confirm")
        c.type_text("not it at all")
        self.assertEqual(c.wifi["kb"].text, "not it at all")
        self.press("start")
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 5})
        self.sys(network(in_use=None, job=self.job(5, state="falling_back", error="wrong_password", back_to=HOME,
                                                   following=True)))
        v = c.wifijoin_view()
        self.assertEqual((v["title"], v["line"], v["done"]),
                         ("Couldn't join Upstairs", "That password didn't work. Going back to Couchmix Home...", False))
        self.sys(network(job=self.job(5, result="fell_back", error="wrong_password", back_to=HOME)))
        v = c.wifijoin_view()
        self.assertEqual((v["title"], v["line"], v["button"]),
                         ("Couldn't join Upstairs", "That password didn't work. Back on Couchmix Home.", "Try again"))
        self.press("confirm")
        self.assertEqual((c.screen, c.wifi["kb"].text), ("wifipass", "not it at all"), "what was typed, kept")
        self.press("back")
        self.assertEqual((c.screen, c.wifi), ("settings", None))
        self.secret_free("not it at all")

    def test_association_timeout_offers_immediate_retry_without_retyping(self):
        c = self.to_network()
        self.press("confirm", "down", "confirm")
        c.type_text("up the stairs")
        self.press("start")
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 6})
        self.sys(network(job=self.job(6, result="fell_back", error="timed_out", back_to=HOME)))
        v = c.wifijoin_view()
        self.assertEqual((v["title"], v["line"], v["button"]),
                         ("Couldn't join Upstairs", "Upstairs didn't respond in time. Back on Couchmix Home.",
                          "Try again"))
        # Confirm retries immediately with the same password instead of bouncing
        # through the keyboard or saying the password was wrong.
        self.press("confirm")
        self.assertEqual(c.screen, "wifijoin")
        self.assertEqual(self.system.last("wifi_join"), {"cmd": "wifi_join", "ssid": UP, "password": "up the stairs"})
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 7})
        self.sys(network(in_use=UP, saved=(HOME, UP), job=self.job(7, result="joined")))
        self.assertEqual(c.wifijoin_view()["title"], "Connected to Upstairs")
        self.secret_free("up the stairs")

    def test_second_consecutive_timeout_reopens_keyboard_and_mentions_password(self):
        c = self.to_network()
        self.press("confirm", "down", "confirm")
        c.type_text("maybe wrong")
        self.press("start")
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 10})
        self.sys(network(job=self.job(10, result="fell_back", error="timed_out", back_to=HOME)))
        # First timeout: retries immediately without reopening the keyboard.
        self.press("confirm")
        self.assertEqual(c.screen, "wifijoin")
        self.assertEqual(self.system.last("wifi_join"), {"cmd": "wifi_join", "ssid": UP, "password": "maybe wrong"})
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 11})
        self.sys(network(in_use=None, job=self.job(11, state="falling_back", error="timed_out", back_to=HOME,
                                                   following=True)))
        self.assertEqual(c.wifijoin_view()["line"],
                         "Upstairs still didn't respond in time. Check the password. Going back to Couchmix Home...")
        self.sys(network(job=self.job(11, result="fell_back", error="timed_out", back_to=HOME)))
        v = c.wifijoin_view()
        self.assertEqual((v["title"], v["line"], v["button"]),
                         ("Couldn't join Upstairs",
                          "Upstairs still didn't respond in time. Check the password. Back on Couchmix Home.",
                          "Try again"))
        # Confirm now reopens the keyboard with the typed password intact.
        self.press("confirm")
        self.assertEqual((c.screen, c.wifi["kb"].text), ("wifipass", "maybe wrong"))
        # Re-submitting resets the timeout counter so a first timeout on the new try retries directly again.
        self.press("start")
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 12})
        self.sys(network(job=self.job(12, result="fell_back", error="timed_out", back_to=HOME)))
        self.assertEqual(c.wifijoin_view()["line"], "Upstairs didn't respond in time. Back on Couchmix Home.")
        self.secret_free("maybe wrong")

    def test_second_consecutive_timeout_on_saved_and_open_networks(self):
        # Saved secured network: second timeout prompts "Enter password" and opens empty keyboard.
        c = self.to_network(network(saved=(HOME, NEIGH)))
        self.press("confirm", "down", "down", "confirm", "confirm")  # Neighbours 5G: Join
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 20})
        self.sys(network(saved=(HOME, NEIGH), job=self.job(20, ssid=NEIGH, result="fell_back",
                                                           error="timed_out", back_to=HOME)))
        self.assertEqual(c.wifijoin_view()["button"], "Try again")
        self.press("confirm")
        self.assertEqual(c.screen, "wifijoin")
        self.assertEqual(self.system.last("wifi_join"), {"cmd": "wifi_join", "ssid": NEIGH})
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 21})
        self.sys(network(saved=(HOME, NEIGH), job=self.job(21, ssid=NEIGH, result="fell_back",
                                                           error="timed_out", back_to=HOME)))
        v = c.wifijoin_view()
        self.assertEqual((v["line"], v["button"]),
                         ("Neighbours 5G still didn't respond in time. Check the password. Back on Couchmix Home.",
                          "Enter password"))
        self.press("confirm")
        self.assertEqual((c.screen, c.wifipass_view()["title"], c.wifipass_view()["text"]), ("wifipass", NEIGH, ""))

        # Open network: never mentions checking a password and keeps retrying directly.
        self.press("back")
        self.on_row(CAFE)
        self.press("confirm")
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 22})
        self.sys(network(job=self.job(22, ssid=CAFE, result="fell_back", error="timed_out", back_to=HOME)))
        self.press("confirm")
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 23})
        self.sys(network(job=self.job(23, ssid=CAFE, result="fell_back", error="timed_out", back_to=HOME)))
        v = c.wifijoin_view()
        self.assertEqual((v["line"], v["button"]),
                         ("Cafe Guest didn't respond in time. Back on Couchmix Home.", "Try again"))
        self.press("confirm")
        self.assertEqual(c.screen, "wifijoin")

    def test_too_short(self):
        c = self.to_network()
        self.press("confirm", "down", "confirm")
        c.type_text("short")
        self.press("start")
        self.assertEqual((c.screen, c.wifipass_view()["note"]), ("wifipass", "A Wi-Fi password has at least 8 characters."))
        self.assertIsNone(self.system.last("wifi_join"))

    def test_password_peek_timeout_and_stale_timers(self):
        c = self.to_network()
        self.press("confirm", "down", "confirm")
        # OSK single char peeks '1' (focused at row 0, col 0) and survives grid moves / Shift.
        self.pad("confirm")
        self.assertEqual(c.wifipass_view()["text"], "1")
        self.pad("down", "y")  # move to 'q' and turn one-shot Shift on -> 'Q'
        self.advance(PASSWORD_PEEK_S * 0.5)
        self.assertEqual(c.wifipass_view()["text"], "1", "still peeked before timeout")
        # Typing a second char masks '1', peeks 'Q', auto-releases Shift, and invalidates '1's earlier timer.
        self.pad("confirm")
        self.assertEqual((c.wifipass_view()["text"], c.wifipass_view()["shiftMode"]), ("•Q", osk.SHIFT_OFF))
        self.advance(PASSWORD_PEEK_S * 0.6)
        self.assertEqual(c.wifipass_view()["text"], "•Q", "stale timer from first char must not mask second")
        self.advance(PASSWORD_PEEK_S * 0.5)
        self.assertEqual(c.wifipass_view()["text"], "••", "second char masked once its own timer fires")
        # Real USB keyboard single-char typing also peeks and auto-masks.
        c.type_text("Z")
        self.assertEqual(c.wifipass_view()["text"], "••Z")
        self.advance(PASSWORD_PEEK_S)
        self.assertEqual(c.wifipass_view()["text"], "•••")
        self.secret_free("1QZ")

    def test_password_peek_cleared_on_paste_edits_caret_show_hide_and_lifecycle(self):
        c = self.to_network()
        self.press("confirm", "down", "confirm")
        # Single char peeked -> single-char paste masks it and never reveals.
        c.type_text("a")
        self.assertEqual(c.wifipass_view()["text"], "a")
        c.type_text("b", paste=True)
        self.assertEqual(c.wifipass_view()["text"], "••")
        # Single char peeked -> multi-char burst masks it and never reveals.
        c.type_text("c")
        self.assertEqual(c.wifipass_view()["text"], "••c")
        c.type_text("de")
        self.assertEqual(c.wifipass_view()["text"], "•••••")
        # Backspace masks peek without revealing previous char.
        c.type_text("f")
        self.assertEqual(c.wifipass_view()["text"], "•••••f")
        self.pad("x")
        self.assertEqual(c.wifipass_view()["text"], "•••••")
        # Caret movement (LB / Home / End) masks peek and invalidates pending timer.
        c.type_text("g")
        self.assertEqual(c.wifipass_view()["text"], "•••••g")
        self.pad("lb")
        self.assertEqual(c.wifipass_view()["text"], "••••••")
        c.type_text("h")
        self.assertEqual(c.wifipass_view()["text"], "•••••h•")
        c.caret_home_end(False)
        self.assertEqual(c.wifipass_view()["text"], "•••••••")
        c.type_text("i")
        self.assertEqual(c.wifipass_view()["text"], "i•••••••")
        c.caret_home_end(True)
        self.assertEqual(c.wifipass_view()["text"], "••••••••")
        # Forward delete masks peek.
        self.pad("lb")
        c.type_text("j")
        self.assertEqual(c.wifipass_view()["text"], "•••••••j•")
        self.pad("delete")
        self.assertEqual(c.wifipass_view()["text"], "••••••••")
        # Show -> Hide via field eye toggle clears peek.
        c.type_text("k")
        self.assertEqual(c.wifipass_view()["text"], "••••••••k")
        kb = c.wifi["kb"]
        kb.focus_field()
        kb.move(1, 0)
        self.pad("confirm")  # Show
        self.assertEqual(c.wifipass_view()["hidden"], False)
        self.assertEqual(c.wifipass_view()["text"], kb.text)
        self.pad("confirm")  # Hide
        self.assertEqual(c.wifipass_view()["hidden"], True)
        self.assertEqual(c.wifipass_view()["text"], "•" * len(kb.text))
        # Submit on a too-short password immediately masks any peeked char.
        kb.clear()
        c.type_text("1")
        self.assertEqual(c.wifipass_view()["text"], "1")
        self.pad("start")
        self.assertEqual((c.screen, c.wifipass_view()["text"]), ("wifipass", "•"))
        # Submit -> wrong password -> Try again (keep=w["kb"]) never shows a peeked char.
        c.type_text("2345678")
        c.type_text("9")
        self.assertEqual(c.wifipass_view()["text"], "••••••••9")
        self.pad("start")
        self.assertEqual(c.screen, "wifijoin")
        self.assertIsNone(c.wifi["kb"].peek)
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 9})
        self.sys(network(job=self.job(9, result="fell_back", error="wrong_password", back_to=HOME)))
        self.press("confirm")  # Try again
        self.assertEqual((c.screen, c.wifipass_view()["text"]), ("wifipass", "•" * 9))
        # Cancel masks peek and invalidates timers; leaving via Home does too.
        c.type_text("0")
        self.assertEqual(c.wifipass_view()["text"], "•••••••••0")
        old_kb = c.wifi["kb"]
        self.press("back")
        self.assertIsNone(old_kb.peek)
        # Reopen, peek, leave via Home: peek cleared immediately.
        self.press("confirm")  # still on Upstairs
        c.type_text("q")
        self.assertEqual(c.wifipass_view()["text"], "q")
        old_kb = c.wifi["kb"]
        self.press("home")
        self.assertEqual(c.screen, "home")
        self.assertIsNone(old_kb.peek)
        self.secret_free("1234567890", "abcdefghijk")

    def test_an_open_network_joins_straight_away_and_a_saved_one_offers_join_and_forget(self):
        c = self.to_network(network(saved=(HOME, NEIGH)))
        self.press("confirm", "down", "down")  # Neighbours 5G, saved
        self.press("confirm")
        v = c.picker_view()
        self.assertEqual((v["title"], [r["label"] for r in v["rows"]]), (NEIGH, ["Join", "Enter password", "Forget"]))
        self.press("confirm")
        self.assertEqual(self.system.last("wifi_join"), {"cmd": "wifi_join", "ssid": NEIGH})
        self.assertEqual(c.screen, "wifijoin")
        self.press("back")  # leaves; the join goes on
        self.assertEqual(c.screen, "settings")
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 6})
        self.sys(network(in_use=NEIGH, saved=(HOME, NEIGH), job=self.job(6, ssid=NEIGH, result="joined")))
        self.assertIn("Connected to Neighbours 5G.", c.toasts_said)
        self.on_row(CAFE)
        self.press("confirm")  # Cafe Guest, open
        self.assertEqual(self.system.last("wifi_join"), {"cmd": "wifi_join", "ssid": CAFE})

    def test_one_it_cant_join(self):
        c = self.to_network()
        self.press("confirm", "down", "down", "down", "down", "confirm")
        self.assertEqual(c.screen, "settings")
        self.assertIn("The console can't join Garage: its security isn't one it supports.", c.toasts_said)

    def test_forgetting_the_network_in_use_asks_twice(self):
        c = self.to_network(network(saved=(HOME, UP)))
        self.press("confirm", "confirm")
        v = c.picker_view()
        self.assertEqual((v["title"], [r["label"] for r in v["rows"]]), (HOME, ["Enter password", "Forget"]))
        self.press("down", "confirm")
        d = c.dialog_view()
        self.assertEqual((d["title"], d["focus"]), ("Forget Couchmix Home?", "no"), "on Cancel")
        self.press("left", "confirm")
        d = c.dialog_view()
        self.assertEqual((d["title"], d["focus"]), ("Forget the network in use?", "no"), "and again")
        self.assertIn("goes offline", d["body"])
        self.press("confirm")  # Cancel
        self.assertIsNone(self.system.last("wifi_forget"))
        self.press("confirm", "down", "confirm", "left", "confirm", "left", "confirm")
        self.assertEqual(self.system.last("wifi_forget"), {"cmd": "wifi_forget", "ssid": HOME})
        c.on_system({"reply_to": "wifi_forget", "ok": True, "n": 7})
        self.sys(network(in_use=None, saved=(UP,), job={"n": 7, "kind": "forget", "ssid": HOME, "state": "done",
                                                        "result": "forgotten", "error": None, "back_to": None}))
        self.assertIn("Forgot Couchmix Home.", c.toasts_said)

    def test_forgetting_another_asks_once(self):
        c = self.to_network(network(saved=(HOME, UP)))
        self.press("confirm", "down", "confirm")  # Upstairs, saved: Join, Enter password, Forget
        self.press("down", "down", "confirm")
        self.assertEqual(c.dialog_view()["title"], "Forget Upstairs?")
        self.press("left", "confirm")
        self.assertEqual(self.system.last("wifi_forget"), {"cmd": "wifi_forget", "ssid": UP})

    def test_the_network_in_use_with_its_password_typed_again(self):
        """Enter password on the network in use: joined as a new one would
        be, so a wrong one goes back to the connection that works."""
        c = self.to_network()
        self.press("confirm", "confirm", "confirm")  # the network in use: Enter password
        self.assertEqual((c.screen, c.wifipass_view()["title"]), ("wifipass", HOME))
        c.type_text("living room")
        self.press("start")
        self.assertEqual(self.system.last("wifi_join"), {"cmd": "wifi_join", "ssid": HOME, "password": "living room"})

    def test_busy(self):
        c = self.to_network()
        self.press("confirm", "down", "down", "down", "confirm")  # Cafe Guest
        c.on_system({"reply_to": "wifi_join", "ok": False, "error": "busy"})
        v = c.wifijoin_view()
        self.assertEqual((v["title"], v["done"]), ("Couldn't join Cafe Guest", True))


class Review(NetBase):
    """Joins followed apart from their screen, the password kept out of the
    log, a few sentences and the dark."""

    def test_net_job_disconnect_clears_when_unnumbered_or_off_join_screen(self):
        c = self.connect()
        c.on_system({"event": "network", "network": {
            "wifi": {"available": True, "connected": False, "ssid": None,
                     "networks": [{"ssid": "Cafe", "signal": 80, "secure": False, "saved": False}]},
            "ethernet": {"connected": False},
            "connectivity": "none",
            "job": None,
        }})
        # Start an open join: net_job has n=None before couchmix-system replies.
        c.start_join("Cafe", None, "settings")
        self.assertTrue(c.net_busy())
        self.assertEqual(c.screen, "wifijoin")
        # Back out of wifijoin while n is still None, then couchmix-system disconnects!
        c.press("back", "pad0")
        self.assertEqual(c.screen, "settings")
        self.assertTrue(c.net_busy())
        c.on_system_down()
        self.assertFalse(c.net_busy())
        self.assertIsNone(c.net_job)

        # Also test forget job disconnecting before reply arrives.
        c.on_system({"event": "network", "network": {
            "wifi": {"available": True, "connected": False, "ssid": None,
                     "networks": [{"ssid": "OldNet", "signal": 70, "secure": True, "saved": True}]},
            "ethernet": {"connected": False},
            "connectivity": "none",
            "job": None,
        }})
        c.ask_forget_net("OldNet")
        c.forget_net_answered(c.confirm)
        self.assertTrue(c.net_busy())
        c.on_system_down()
        self.assertFalse(c.net_busy())

    def test_the_password_cant_be_rebuilt_from_the_log(self):
        """Typed on the pad, every press logged (pad_button with its action,
        focus_moved with the key) spelled the password. Now only counted,
        and couchmix-input is told to log them unnamed too."""
        c = self.to_network()
        self.pad("confirm", "down")  # Upstairs
        self.pad("confirm")
        self.assertEqual((c.screen, self.inp.last("quiet")), ("wifipass", {"cmd": "quiet", "on": True}))
        n = len(self.kinds("pad_button"))
        secret = "Tr0ub4dor&3!xyz"
        plan = plan_password(secret)
        self.pad(*plan[:-1])
        self.assertEqual(c.wifi["kb"].value(), secret)
        self.pad("start")
        self.assertEqual(c.screen, "wifijoin")
        self.assertEqual(self.inp.last("quiet"), {"cmd": "quiet", "on": False})
        self.assertEqual(len(self.kinds("pad_button")), n, "none while the keyboard was up")
        self.assertEqual(self.kinds("wifipass_close")[-1]["presses"], len(plan))
        self.secret_free(secret)

    def test_a_restart_mid_join_says_so(self):
        """couchmix-system restarted mid-join: its state has no job. Not
        Connecting... for ever."""
        c = self.to_network()
        self.press("confirm", "down", "down", "down", "confirm")  # Cafe Guest, open
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 3})
        self.sys(network(job=self.job(3, ssid=CAFE, state="connecting")))
        c.on_system_down()
        self.sys(network(in_use=CAFE, saved=(HOME, CAFE)))
        v = c.wifijoin_view()
        self.assertEqual((v["done"], v["button"], v["title"]), (True, "Done", "Joining Cafe Guest"))
        self.assertIn("lost track", v["line"])
        self.press("confirm")
        self.assertEqual((c.screen, c.net_job), ("settings", None))

    def test_a_join_left_by_home_still_says_how_it_went(self):
        c = self.to_network()
        self.press("confirm", "down", "down", "down", "confirm")  # Cafe Guest
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 4})
        c.press("home", "keyboard")
        self.assertEqual(c.screen, "home")
        self.sys(network(job=self.job(4, ssid=CAFE, result="fell_back", error="portal", back_to=HOME)))
        self.assertIn("Couldn't join Cafe Guest. Cafe Guest wants you to sign in on a web page, which the console "
                      "can't do. Back on Couchmix Home.", c.toasts_said)
        self.assertIsNone(c.net_job)

    def test_one_join_at_a_time_and_busy_says_so(self):
        c = self.to_network()
        self.press("confirm", "down", "down", "down", "confirm")  # Cafe Guest
        self.press("back")  # left while it joins
        n = self.system.cmds().count("wifi_join")
        self.on_row(UP)
        self.press("confirm")
        self.assertEqual((c.screen, self.system.cmds().count("wifi_join")), ("settings", n))
        self.assertIn("Still joining Cafe Guest.", c.toasts_said)
        c.on_system({"reply_to": "wifi_join", "ok": False, "error": "busy"})  # another client's
        self.assertIn("Couldn't join Cafe Guest. The console is busy with another network. Try again in a "
                      "moment.", c.toasts_said)

    def test_busy_on_the_join_screen_says_why(self):
        c = self.to_network()
        self.press("confirm", "down", "down", "down", "confirm")
        c.on_system({"reply_to": "wifi_join", "ok": False, "error": "busy"})
        self.assertEqual(c.wifijoin_view()["line"], "The console is busy with another network. Try again in a "
                                                    "moment.")

    def test_a_saved_networks_password_that_no_longer_works(self):
        """Join on a saved network whose router's password changed: A is
        Enter password, the keyboard, not only Done."""
        c = self.to_network(network(saved=(HOME, NEIGH)))
        self.press("confirm", "down", "down", "confirm", "confirm")  # Neighbours 5G: Join
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 5})
        self.sys(network(saved=(HOME, NEIGH), job=self.job(5, ssid=NEIGH, result="fell_back",
                                                            error="wrong_password", back_to=HOME)))
        v = c.wifijoin_view()
        self.assertEqual(v["button"], "Enter password")
        self.press("confirm")
        self.assertEqual((c.screen, c.wifipass_view()["title"], c.wifipass_view()["text"]), ("wifipass", NEIGH, ""))

    def test_forgetting_an_open_network(self):
        c = self.to_network(network(saved=(HOME, CAFE)))
        self.press("confirm")
        self.on_row(CAFE)
        self.press("confirm")
        self.assertEqual([r["label"] for r in c.picker_view()["rows"]], ["Join", "Forget"])
        self.press("down", "confirm")
        d = c.dialog_view()
        self.assertEqual((d["title"], d["body"]), ("Forget Cafe Guest?", "The console won't join it by itself any "
                                                                         "more."))

    def test_no_scans_in_the_dark(self):
        """Nobody's looking with the screen off: no rescan every 20 s for as
        long as it's off, and one as it wakes."""
        c = self.to_network()
        self.advance(60)
        n = self.system.cmds().count("wifi_scan")
        for _ in range(12 * 6):
            self.advance(5 * 60 / 12)
        self.assertEqual(c.sleep, "off")
        self.assertLessEqual(self.system.cmds().count("wifi_scan"), n + 15, "until it dimmed only")
        m = self.system.cmds().count("wifi_scan")
        for _ in range(12 * 6):
            self.advance(5)
        self.assertEqual(self.system.cmds().count("wifi_scan"), m, "none while it's off")
        c.on_input({"event": "press", "action": "down", "slot": 0, "key": "p0", "repeat": False})
        self.assertEqual(c.sleep, "awake")
        self.assertEqual(self.system.cmds().count("wifi_scan"), m + 1)


class WayBack(NetBase):
    """A wrong password on Azule-guest, then Azule's access point refuses
    the console for 108 s. The join screen mustn't say "Joining
    Azule-guest" over "Going back to Azule...", nor that Azule hasn't come
    back while NetworkManager is still at it: couchmix-system follows the
    way back for as long as it takes."""

    def wrong(self):
        c = self.to_network()
        self.press("confirm", "down", "confirm")  # Upstairs
        c.type_text("not it at all")
        self.press("start")
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 5})
        return c

    def back(self, **kw):
        self.sys(network(in_use=None, job=self.job(5, state="falling_back", error="wrong_password", back_to=HOME,
                                                   following=True, **kw)))

    def test_the_title_says_it_failed_while_it_goes_back(self):
        c = self.wrong()
        self.back()
        v = c.wifijoin_view()
        self.assertEqual((v["title"], v["line"], v["done"], v["tone"]),
                         ("Couldn't join Upstairs", "That password didn't work. Going back to Couchmix Home...",
                          False, "busy"))
        self.back(slow=True)
        self.assertEqual(c.wifijoin_view()["line"],
                         "That password didn't work. Still trying to get back on Couchmix Home...")
        self.press("back")
        self.assertEqual(c.screen, "settings")
        cur = self.groups()["Wi-Fi"]["rows"][0]
        self.assertEqual((cur["label"], cur["detail"]), (HOME, "Connecting..."), "the old network, on its way")
        self.sys(network(job=self.job(5, result="fell_back", error="wrong_password", back_to=HOME, slow=True)))
        self.assertEqual(c.toasts_said[-1], "Back on Couchmix Home.", "why was seen on the screen")
        self.assertIsNone(c.net_job)

    def test_left_before_it_failed_the_toast_says_it_all(self):
        c = self.wrong()
        self.press("back")  # while it connects
        self.back()
        self.sys(network(job=self.job(5, result="fell_back", error="wrong_password", back_to=HOME)))
        self.assertEqual(c.toasts_said[-1], "Couldn't join Upstairs. That password didn't work. Back on Couchmix "
                                            "Home.")

    def test_a_long_way_back_says_what_to_do_and_never_that_it_failed(self):
        c = self.wrong()
        self.back(slow=True, long=True, in_range=True)
        line = c.wifijoin_view()["line"]
        self.assertIn("try restarting the router", line)
        self.assertIn("press B", line)
        self.assertNotIn("didn't come back", line)
        self.press("back")
        n = len(c.toasts_said)
        self.back(slow=True, long=True, in_range=False)
        self.assertEqual(c.toasts_said[n:], ["Couchmix Home isn't in range. The console joins it by itself when it "
                                             "is."], "said once, away from the screen, with no B to press")
        self.back(slow=True, long=True, in_range=False)
        self.assertEqual(len(c.toasts_said), n + 1)

    def test_another_join_isnt_held_up_by_it(self):
        """The user goes on to join Azule by hand. The way back is only
        following NetworkManager: a join takes over."""
        c = self.wrong()
        self.press("back")
        self.back(slow=True)
        n = self.system.cmds().count("wifi_join")
        self.on_row(HOME)
        self.press("confirm")  # saved: Join, Enter password, Forget
        self.press("confirm")
        self.assertEqual(self.system.cmds().count("wifi_join"), n + 1)
        self.assertEqual(self.system.last("wifi_join"), {"cmd": "wifi_join", "ssid": HOME})
        self.assertNotIn("Still joining Upstairs.", c.toasts_said)
        self.assertEqual((c.screen, c.net_job["ssid"]), ("wifijoin", HOME))
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 6})
        self.sys(network(in_use=None, job=self.job(6, ssid=HOME, state="connecting", following=True, slow=True)))
        self.assertEqual(c.wifijoin_view()["line"], "Still trying to join Couchmix Home...")
        self.sys(network(job=self.job(6, ssid=HOME, result="joined")))
        self.assertEqual(c.wifijoin_view()["title"], "Connected to Couchmix Home")


    # ── what's said about the way back, away from the join screen and
    # on it ──
    def test_the_advice_on_screen_isnt_toasted_again(self):
        c = self.wrong()
        self.back()
        self.back(slow=True, long=True, in_range=True)
        self.assertIn("try restarting the router", c.wifijoin_view()["line"])
        self.press("back")
        n = len(c.toasts_said)
        self.back(slow=True, long=True, in_range=True)
        self.assertEqual(c.toasts_said[n:], [], "read on the screen a moment ago")

    def test_held_toasts_go_once_its_back(self):
        """A toast waits while the screen's off or a game's in front. The
        advice for a long way back, waiting, is out of date once it's back."""
        c = self.wrong()
        self.back()
        self.press("back")
        c.sleep = "off"
        self.back(slow=True, long=True, in_range=True)
        self.assertIn("try restarting the router", c.toast_queue[-1])
        self.sys(network(job=self.job(5, result="fell_back", error="wrong_password", back_to=HOME, slow=True,
                                      long=True, in_range=True)))
        self.assertEqual([t for t in c.toast_queue if "Couchmix Home" in t], ["Back on Couchmix Home."])

    def test_left_early_a_slow_way_back_says_the_join_failed(self):
        """B while it connected: a quick way back says it all at its end,
        but a slow one (it has no end in time) says the join failed at 20 s,
        and the end is then only "Back on X"; held unseen, it's taken back
        and the end says it all."""
        c = self.wrong()
        self.press("back")
        self.back()
        n = len(c.toasts_said)
        self.back(slow=True)
        self.assertEqual(c.toasts_said[n:], ["Couldn't join Upstairs. That password didn't work. Still trying to "
                                             "get back on Couchmix Home..."])
        self.back(slow=True, long=True, in_range=True)
        self.assertEqual(c.toasts_said[-1], "Still trying to get back on Couchmix Home. If it isn't back in a few "
                                            "minutes, try restarting the router.")
        c.next_toast()
        c.next_toast()  # both seen
        self.sys(network(job=self.job(5, result="fell_back", error="wrong_password", back_to=HOME)))
        self.assertEqual(c.toasts_said[-1], "Back on Couchmix Home.")
        # Held, unseen: the end says it all.
        c = self.c = LauncherMenus(self.sup, self.inp, self.bt, self.log, self.timer, clock=self.clock,
                                   system=self.system)
        c = self.wrong()
        self.press("back")
        c.sleep = "off"
        self.back(slow=True)
        self.sys(network(job=self.job(5, result="fell_back", error="wrong_password", back_to=HOME)))
        self.assertEqual(c.toast_queue, ["Couldn't join Upstairs. That password didn't work. Back on Couchmix Home."])

    def test_the_pads_own_b(self):
        c = self.wrong()
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "DualSense", "layout": "playstation"}]})
        self.back(slow=True, long=True, in_range=True)
        self.assertTrue(c.wifijoin_view()["line"].endswith("To use another network, press ○ and choose it."))

    def test_a_result_in_the_dark_is_said_if_waking_closes_the_screen(self):
        """The way back can outlast the screen's timer. With two profiles,
        waking from off opens Who's playing, which closed the join screen
        and its result, never seen."""
        from test_console_profiles import TWO
        for profiles, said in ((TWO, True), (ONE, False)):
            self.c = c = LauncherMenus(self.sup, self.inp, self.bt, self.log, self.timer, clock=self.clock,
                                       system=self.system)
            self.connect()
            self.sys()
            c.on_sup(profiles_msg(profiles))
            if c.screen == "whos":
                self.press("confirm")
            self.press(*TO_GEAR, "confirm", "down", "down", "down")
            self.press("confirm", "down", "confirm")  # Upstairs
            c.type_text("not it at all")
            self.press("start")
            c.on_system({"reply_to": "wifi_join", "ok": True, "n": 5})
            self.back()
            self.assertEqual(c.screen, "wifijoin")
            c.go_dark("off", 900)
            n = len(c.toasts_said)
            self.sys(network(job=self.job(5, result="fell_back", error="wrong_password", back_to=HOME)))
            self.assertEqual(c.toasts_said[n:], [], "on the join screen, in the dark")
            self.pad("confirm")
            if said:
                self.assertEqual(c.screen, "whos")
                self.assertEqual(c.toasts_said[n:], ["Back on Couchmix Home."])
            else:
                self.assertEqual((c.screen, c.toasts_said[n:]), ("wifijoin", []), "seen there")
                self.press("back")
                self.assertEqual(c.toasts_said[n:], [])

    def test_a_forget_of_another_network_shows_the_way_back_going_on(self):
        c = self.wrong()
        self.back()
        self.press("back")
        self.sys(network(in_use=None, saved=(HOME, NEIGH), back=HOME,
                         job=self.job(5, state="falling_back", error="wrong_password", back_to=HOME, following=True)))
        self.on_row(NEIGH)
        self.press("confirm")
        self.assertEqual([r["label"] for r in c.picker_view()["rows"]], ["Join", "Enter password", "Forget"])
        self.press("down", "down", "confirm")
        self.press("left", "confirm")  # Forget
        self.assertEqual(self.system.last("wifi_forget"), {"cmd": "wifi_forget", "ssid": NEIGH})
        c.on_system({"reply_to": "wifi_forget", "ok": True, "n": 6})
        self.sys(network(in_use=None, saved=(HOME,), back=HOME, job=self.job(6, kind="forget", ssid=NEIGH,
                                                                             result="forgotten")))
        self.assertEqual(c.toasts_said[-1], "Forgot Neighbours 5G.")
        cur = self.groups()["Wi-Fi"]["rows"][0]
        self.assertEqual((cur["label"], cur["detail"]), (HOME, "Connecting..."), "still on its way back")

    def test_a_restart_of_couchmix_system_mid_way_back(self):
        c = self.wrong()
        self.back()
        self.assertEqual(c.wifijoin_view()["title"], "Couldn't join Upstairs")
        c.on_system_down()
        self.sys(network(in_use=None, job=None, back=HOME))
        v = c.wifijoin_view()
        self.assertEqual((v["title"], v["line"], v["done"]),
                         ("Couldn't join Upstairs", "That password didn't work. Settings > Network shows the network "
                                                    "the console is on.", True))


class Setup(NetBase):
    """The first-time setup: the pairing screen, conditional TV check,
    conditional Wi-Fi, and Who's playing, with dynamic Step N of M, ending
    on home."""

    def start(self, net=None, profiles=ONE, state="idle", tv="samsung-4k30", display=None):
        c = self.connect(state=state)
        c.on_sup(profiles_msg(profiles))
        self.sys(net if net is not None else network(in_use=None), setup=True, tv=tv, display=display)
        return c

    def test_from_nothing_to_home(self):
        c = self.start()
        self.assertEqual((c.screen, c.header_view()["step"]), ("pairing", "Step 1 of 3"))
        v = c.pairing_view()
        self.assertEqual(v["done"], "Next")
        self.press("back")
        c.press("home", "keyboard")
        self.assertEqual(c.screen, "pairing", "B and Home do nothing here")
        self.press("confirm")
        # Clean 1080p60 TV skips TV check -> offline goes to Wi-Fi.
        self.assertEqual((c.screen, c.step_text()), ("setupwifi", "Step 2 of 3"))
        self.settle()
        self.assertEqual(self.system.last("wifi_scan"), {"cmd": "wifi_scan"})
        v = c.setupwifi_view()
        self.assertEqual([r["label"] for r in v["rows"]], [HOME, UP, NEIGH, CAFE, "Set up Wi-Fi later"],
                         "later always in view, last")
        self.assertEqual(v["more"], "1–4 of 5 networks")
        self.press("down", "confirm")  # Upstairs
        self.assertEqual((c.screen, c.header_view()["step"]), ("wifipass", "Step 2 of 3"))
        c.type_text("up the stairs")
        self.press("start")
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 1})
        self.sys(network(in_use=UP, saved=(UP,), job=self.job(1, result="joined")), setup=True)
        self.assertEqual(c.wifijoin_view()["button"], "Next")
        self.press("confirm")
        # Who's playing: final step, renames first profile and finishes on Home.
        self.assertEqual((c.screen, c.step_text()), ("profile", "Step 3 of 3"))
        v = c.pform_view()
        self.assertEqual((v["title"], v["text"]), ("Who's playing?", "Player 1"))
        self.assertNotIn("done", v)
        c.pform.kb.text, c.pform.kb.cursor = "", 0
        c.type_text("Sam")
        self.press("start")
        self.assertEqual(self.sup.last("edit_profile"), {"cmd": "edit_profile", "id": "default", "name": "Sam",
                                                         "avatar": c.current()["avatar"]})
        c.on_sup({"reply_to": "edit_profile", "ok": True})
        self.assertEqual((c.screen, c.setup), ("home", None))
        self.assertEqual(self.system.last("setup"), {"cmd": "setup", "done": True})
        self.assertNotIn("step", c.header_view())
        self.assertEqual([r["step"] for r in self.kinds("setup_step")], ["wifi", "profile"])
        done = self.kinds("setup_done")[-1]
        self.assertEqual((done["tv_skipped"], done["wifi_skipped"]), (True, False))

    def test_online_already_skips_wifi_and_back_skips_it_too(self):
        c = self.start(network())
        self.assertEqual((c.screen, c.step_text()), ("pairing", "Step 1 of 2"))
        self.press("confirm")
        self.assertEqual((c.screen, c.step_text()), ("profile", "Step 2 of 2"))
        self.press("back")
        self.assertEqual((c.screen, c.step_text()), ("pairing", "Step 1 of 2"))

    def test_set_up_wifi_later(self):
        """Up from the first network goes round to it, always in view at
        the bottom; and B from Who's playing comes back to the list, which
        was shown, not skipped."""
        c = self.start()
        self.press("confirm")
        self.settle()
        self.press("up")
        later = c.setupwifi_view()["rows"][-1]
        self.assertEqual((later["label"], later["focused"]), ("Set up Wi-Fi later", True))
        self.press("confirm")
        self.assertEqual((c.screen, c.step_text()), ("profile", "Step 3 of 3"))
        self.press("back")
        self.assertEqual((c.screen, c.step_text()), ("setupwifi", "Step 2 of 3"))
        self.assertIsNone(c.pform)

    def test_a_second_a_on_next_isnt_taken(self):
        """A pressed twice on step 1's Next: the second lands on step 2 as
        it opens, and isn't taken (it would join, or choose a country)."""
        c = self.start()
        self.press("confirm", "confirm")
        self.assertEqual((c.screen, c.step_text()), ("setupwifi", "Step 2 of 3"))
        self.assertEqual(self.kinds("setup_wifi_press_early")[-1]["row"], HOME)
        self.settle()
        self.press("confirm")
        self.assertEqual(c.screen, "wifijoin", "now it is: Home, saved")

    def test_tv_check_shown_right_after_pairing_for_non_1080p60(self):
        """A 720p TV (rule 'largest') shows TV check right after pairing with
        Step N of 4, guards early A presses, advances to Wi-Fi on Keep, and
        supports full Back navigation across all 4 steps."""
        c = self.start(tv="sharp-720p")
        self.assertEqual((c.screen, c.step_text()), ("pairing", "Step 1 of 4"))
        # Double-tapping A on Step 1's Next must not accidentally confirm Keep.
        self.press("confirm", "confirm")
        self.assertEqual((c.screen, c.step_text()), ("setuptv", "Step 2 of 4"))
        self.assertEqual(self.kinds("setup_tv_press_early")[-1]["button"], "Keep")
        v = c.setuptv_view()
        self.assertEqual((v["title"], v["line"], v["buttons"], v["focus"], c.header_view()["step"]),
                         ("Does this look right?", "Couchmix chose 720p for your TV.",
                          ["Keep", "Choose another"], 0, "Step 2 of 4"))
        self.assertNotIn("zone", v)
        self.settle()
        self.press("right", "confirm")
        self.assertEqual(c.picker_view()["title"], "TV mode", "the mode picker, over it")
        self.press("back")
        self.press("left", "confirm")  # Keep -> Wi-Fi
        self.assertEqual((c.screen, c.step_text()), ("setupwifi", "Step 3 of 4"))
        self.settle()
        self.press("up", "confirm")  # Set up Wi-Fi later -> Who's playing
        self.assertEqual((c.screen, c.step_text()), ("profile", "Step 4 of 4"))
        # Back walks cleanly through every shown step: profile -> wifi -> tv -> pairing.
        self.press("back")
        self.assertEqual((c.screen, c.step_text()), ("setupwifi", "Step 3 of 4"))
        self.press("back")
        self.assertEqual((c.screen, c.step_text()), ("setuptv", "Step 2 of 4"))
        self.press("back")
        self.assertEqual((c.screen, c.step_text()), ("pairing", "Step 1 of 4"))
        # Forward through all 4 steps and finish on Who's playing.
        self.press("confirm")
        self.settle()
        self.press("confirm")  # Keep
        self.settle()
        self.press("up", "confirm")  # later
        self.press("start")
        c.on_sup({"reply_to": "edit_profile", "ok": True})
        self.assertEqual((c.screen, c.setup), ("home", None))
        done = self.kinds("setup_done")[-1]
        self.assertEqual((done["tv_skipped"], done["wifi_skipped"]), (False, False))

    def test_tv_check_with_ethernet_is_3_steps_and_back_skips_wifi(self):
        c = self.start(network(), tv="sharp-720p")
        self.assertEqual((c.screen, c.step_text()), ("pairing", "Step 1 of 3"))
        self.press("confirm")
        self.assertEqual((c.screen, c.step_text()), ("setuptv", "Step 2 of 3"))
        self.settle()
        self.press("confirm")  # Keep -> skips Wi-Fi straight to Who's playing
        self.assertEqual((c.screen, c.step_text()), ("profile", "Step 3 of 3"))
        self.press("back")
        self.assertEqual((c.screen, c.step_text()), ("setuptv", "Step 2 of 3"))
        self.press("back")
        self.assertEqual((c.screen, c.step_text()), ("pairing", "Step 1 of 3"))

    def test_tv_check_skipped_on_1080p5994(self):
        c = self.start(tv="vizio-1080p5994")
        self.assertEqual((c.screen, c.step_text()), ("pairing", "Step 1 of 3"))
        self.press("confirm")
        self.assertEqual((c.screen, c.step_text()), ("setupwifi", "Step 2 of 3"))

    def test_setup_never_falls_back_to_a_technical_mode_label(self):
        display = system_state()["display"]
        mode = {"id": "custom", "label": "Custom at 60 Hz"}
        display["outputs"][0]["mode"] = mode
        c = self.start(display=display)
        self.press("confirm")
        self.assertEqual(c.setuptv_view()["line"], "Make sure you can see the whole picture and read the text.")
        display["trial"] = {"mode": mode, "seconds": 15}
        self.sys(setup=True, display=display)
        self.assertEqual(c.dialog_view()["title"], "Keep this picture?")
        self.assertNotIn("Hz", c.dialog_view()["body"])

    def test_tv_check_shown_for_preferred_failed_modeset_missing_output_and_system_down(self):
        # 1. Preferred fallback rule.
        d = system_state()["display"]
        d["outputs"][0]["rule"] = "preferred"
        c = self.start(display=d)
        self.assertEqual(c.step_text(), "Step 1 of 4")
        self.press("confirm")
        self.assertEqual((c.screen, c.step_text()), ("setuptv", "Step 2 of 4"))
        # 2. Failed modeset: rule is 1080p60, auto is 1080p60, but active mode stuck at 4K@30.
        self.setUp()
        d = system_state()["display"]
        stuck = next(m for m in d["outputs"][0]["modes"] if m["id"].startswith("3840x2160@"))
        d["outputs"][0]["mode"] = stuck
        c = self.start(display=d)
        self.assertEqual(c.step_text(), "Step 1 of 4")
        self.press("confirm")
        self.assertEqual((c.screen, c.step_text()), ("setuptv", "Step 2 of 4"))
        self.assertEqual(c.setuptv_view()["line"], "The TV is showing 4K.")
        # 3. Missing output.
        self.setUp()
        d = system_state()["display"]
        d["outputs"] = []
        c = self.start(display=d)
        self.assertEqual(c.step_text(), "Step 1 of 4")
        self.press("confirm")
        self.assertEqual((c.screen, c.step_text()), ("setuptv", "Step 2 of 4"))
        # 4. couchmix-system down after setup started.
        self.setUp()
        c = self.start()
        self.assertEqual(c.step_text(), "Step 1 of 3")
        self.system.up = False
        self.assertEqual(c.step_text(), "Step 1 of 4")
        self.press("confirm")
        self.assertEqual((c.screen, c.step_text()), ("setuptv", "Step 2 of 4"))

    def test_later_is_one_press_away_however_many_networks(self):
        many = [{"ssid": f"Flat {i}", "signal": 90 - i, "security": "WPA2", "secure": True, "kind": "psk",
                 "in_use": False, "saved": False} for i in range(40)]
        c = self.start(network(in_use=None, networks=many))
        self.press("confirm")
        v = c.setupwifi_view()
        self.assertEqual((len(v["rows"]), v["rows"][-1]["label"], v["more"]), (5, "Set up Wi-Fi later",
                                                                               "1–4 of 40 networks"))
        for _ in range(10):
            self.press("down")
        v = c.setupwifi_view()
        self.assertEqual([r["label"] for r in v["rows"]], ["Flat 7", "Flat 8", "Flat 9", "Flat 10",
                                                           "Set up Wi-Fi later"])
        self.press("up")
        self.press("up")
        self.assertEqual(next(r["label"] for r in c.setupwifi_view()["rows"] if r["focused"]), "Flat 8")

    def test_a_rescan_keeps_the_focus_on_its_network(self):
        """The list is strongest first and rescanned every 20 s: the focus
        follows its network, so A never lands on one nobody chose (Cafe
        Guest, open, would be joined at once)."""
        c = self.start()
        self.press("confirm")
        self.settle()
        self.press("down", "down")
        self.assertEqual(next(r["label"] for r in c.setupwifi_view()["rows"] if r["focused"]), NEIGH)
        moved = network(in_use=None)
        cafe = next(x for x in moved["networks"] if x["ssid"] == CAFE)
        cafe["signal"] = 50
        moved["networks"].sort(key=lambda x: -x["signal"])
        self.sys(moved, setup=True)
        self.assertEqual(next(r["label"] for r in c.setupwifi_view()["rows"] if r["focused"]), NEIGH)
        self.press("confirm")
        self.assertEqual((c.screen, c.wifipass_view()["title"]), ("wifipass", NEIGH))
        self.assertIsNone(self.system.last("wifi_join"))
        # Later stays later when a network comes in above it.
        self.press("back")
        self.press("up")
        self.assertTrue(c.setupwifi_view()["rows"][-1]["focused"])
        more = network(in_use=None)
        more["networks"].append({"ssid": "xfinitywifi", "signal": 10, "security": "", "secure": False,
                                 "kind": "open", "in_use": False, "saved": False})
        self.sys(more, setup=True)
        self.assertTrue(c.setupwifi_view()["rows"][-1]["focused"])
        # A network that's gone: the focus stays where it was.
        self.press("up", "up")
        gone = network(in_use=None)
        gone["networks"] = gone["networks"][:2]
        self.sys(gone, setup=True)
        self.assertEqual(sum(r["focused"] for r in c.setupwifi_view()["rows"]), 1)

    def test_back_to_wifi_online_already_stays_there(self):
        """Joined at step 2, Next, then B: the list, to choose another, and
        the next network state doesn't throw it forward."""
        c = self.start()
        self.press("confirm")
        self.settle()
        self.press("down", "confirm")
        c.type_text("up the stairs")
        self.press("start")
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 1})
        self.sys(network(in_use=UP, saved=(UP,), job=self.job(1, result="joined")), setup=True)
        self.press("confirm")  # Next
        self.assertEqual(c.screen, "profile")
        self.press("back")
        self.assertEqual(c.screen, "setupwifi")
        self.sys(network(in_use=UP, saved=(UP,), scanning=True), setup=True)
        self.sys(network(in_use=UP, saved=(UP,)), setup=True)
        self.assertEqual((c.screen, c.step_text()), ("setupwifi", "Step 2 of 3"))

    def test_the_markers_removal_is_asked_again(self):
        """couchmix-system down when setup ends: its removal is asked again
        once a state still says wanted, so the next start doesn't run the
        setup again."""
        c = self.start(network())
        self.press("confirm", "start")
        self.system.up = False
        c.on_sup({"reply_to": "edit_profile", "ok": True})
        self.assertEqual((c.screen, c.setup, self.system.last("setup")), ("home", None, None))
        self.system.up = True
        self.sys(network(), setup=True)  # back, the marker still there
        self.assertEqual(self.system.last("setup"), {"cmd": "setup", "done": True})
        self.assertEqual((c.screen, c.setup), ("home", None), "not started again meanwhile")
        n = self.system.cmds().count("setup")
        c.on_system({"reply_to": "setup", "ok": False, "error": "command_crashed"})
        self.sys(network(), setup=True)
        self.assertEqual(self.system.cmds().count("setup"), n, "not at every state")
        self.advance(5.1)
        self.sys(network(), setup=True)
        self.assertEqual(self.system.cmds().count("setup"), n + 1, "again, a few seconds on")
        c.on_system({"reply_to": "setup", "ok": True, "wanted": False})
        self.sys(network(), setup=False)
        self.advance(5.1)
        self.sys(network(), setup=False)
        self.assertEqual(self.system.cmds().count("setup"), n + 1)

    def test_whos_playing_waits_for_the_profiles(self):
        """Started before the supervisor's profiles are in: Who's playing
        mustn't add a profile (which went home, out of the setup), it waits
        and renames the first one once they're in."""
        c = self.connect()
        self.sys(network(), setup=True)
        self.assertEqual(c.screen, "pairing")
        self.press("confirm")
        self.assertEqual((c.screen, c.pform.pid, c.step_text()), ("profile", None, "Step 2 of 2"))
        c.type_text("Sam")
        self.press("start")
        self.assertIsNone(self.sup.last("add_profile"))
        self.assertEqual(c.pform_view()["note"], "Waiting for the console's profiles...")
        c.on_sup(profiles_msg(ONE))
        self.assertEqual((c.pform.pid, c.pform.kb.text), ("default", "Sam"))
        self.press("start")
        self.assertEqual(self.sup.last("edit_profile"), {"cmd": "edit_profile", "id": "default", "name": "Sam",
                                                         "avatar": c.current()["avatar"]})
        c.on_sup({"reply_to": "edit_profile", "ok": True})
        self.assertEqual((c.screen, c.setup), ("home", None))

    def test_a_failed_join_goes_back_to_the_list(self):
        c = self.start()
        self.press("confirm")
        self.settle()
        self.press("down", "down", "down", "confirm")  # Cafe Guest: open
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 2})
        self.sys(network(in_use=None, job=self.job(2, ssid=CAFE, result="failed", error="portal")), setup=True)
        self.press("confirm")
        self.assertEqual((c.screen, c.step_text()), ("setupwifi", "Step 2 of 3"))

    def test_online_meanwhile_moves_on(self):
        c = self.start()
        self.press("confirm")
        self.assertEqual(c.screen, "setupwifi")
        self.sys(network(ethernet={"connected": True}, in_use=None), setup=True)
        self.assertEqual((c.screen, c.step_text()), ("profile", "Step 2 of 2"))

    def test_on_the_cards_wifi_already(self):
        """The card's couchmix-wifi.json joined a network at boot: online by
        the Wi-Fi step, it's skipped; connected but not online yet (next
        test), the list says Connected, and the step goes on once it is."""
        c = self.start(network(in_use=UP, connectivity="full", saved=(UP,)))
        self.press("confirm")
        self.assertEqual((c.screen, c.step_text()), ("profile", "Step 2 of 2"))

    def test_on_the_cards_wifi_not_online_yet(self):
        c = self.start(network(in_use=UP, connectivity="limited", saved=(UP,)))
        self.press("confirm")
        self.assertEqual(c.screen, "setupwifi")
        rows = {r["label"]: r["detail"] for r in c.setupwifi_view()["rows"]}
        self.assertEqual((rows[UP], rows[HOME]), ("Connected", ""))
        self.sys(network(in_use=UP, connectivity="full", saved=(UP,)), setup=True)
        self.assertEqual((c.screen, c.step_text()), ("profile", "Step 2 of 2"))

    def test_not_for_the_users_console(self):
        c = self.connect()
        c.on_sup(profiles_msg(ONE))
        self.sys(network(), setup=False)
        self.assertEqual((c.screen, c.setup), ("home", None))

    def test_not_over_a_game(self):
        c = self.start(state="paused")
        self.assertIsNone(c.setup)
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual((c.screen, c.setup["step"]), ("pairing", "pairing"))

    def test_no_pad_the_pairing_screen_up_already(self):
        """A new console has no pad: the pairing screen is up by itself
        before the setup starts, and becomes its first step (A is Next, not
        Done back to home)."""
        c = self.connect()
        c.on_sup(profiles_msg(ONE))
        c.on_bt_up()
        c.on_input({"event": "pads", "pads": []})
        self.advance(3.1)
        self.assertEqual(c.screen, "pairing")
        self.assertEqual(self.kinds("pair_open")[-1]["why"], "no_controller")
        self.sys(network(in_use=None), setup=True)
        self.assertEqual((c.screen, c.pairing_view()["done"]), ("pairing", "Next"))
        c.press("confirm", "keyboard")
        self.assertEqual(c.screen, "setupwifi")

    def test_a_state_from_before_the_marker_went_doesnt_start_it_again(self):
        c = self.start(network())
        self.press("confirm")  # online: on to Who's playing
        self.press("start")
        c.on_sup({"reply_to": "edit_profile", "ok": True})
        self.assertEqual((c.screen, c.setup), ("home", None))
        self.sys(network(), setup=True)  # sent before couchmix-system took the marker away
        self.assertEqual((c.screen, c.setup), ("home", None))
        self.sys(network(), setup=False)
        self.sys(network(), setup=True)  # the hidden command, again
        self.assertEqual(c.screen, "pairing")

    def test_a_join_over_before_its_reply_still_says_so(self):
        c = self.to_network()
        self.press("confirm", "down", "down", "down", "confirm")  # Cafe Guest, open
        self.press("back")  # leaves the join screen
        self.sys(network(in_use=CAFE, job=self.job(9, ssid=CAFE, result="joined")))
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 9})
        self.assertIn("Connected to Cafe Guest.", c.toasts_said)

    def test_no_whos_playing_over_it(self):
        c = self.start(profiles=TWO)
        self.assertEqual(c.screen, "pairing")
        c.open_whos("wake")
        self.assertIsNone(c.whos)


def country(state, code=None, how=None, error=None):
    """couchmix-system's wifi_country, as wificountry.py sends it."""
    names = {"US": "United States", "CA": "Canada", "DE": "Germany", "FR": "France"}
    return {"state": state, "country": code, "name": names.get(code), "how": how, "announced": {}, "aps": None,
            "error": error}


# As couchmix-system lists them: the United States, then by name.
COUNTRIES = [["US", "United States"], ["AX", "Åland Islands"], ["AL", "Albania"], ["AR", "Argentina"],
             ["AU", "Australia"], ["BE", "Belgium"], ["BR", "Brazil"], ["CA", "Canada"], ["CL", "Chile"],
             ["FR", "France"], ["DE", "Germany"], ["GB", "United Kingdom"], ["UY", "Uruguay"]]


class Country(NetBase):
    """The Wi-Fi country in the setup's Wi-Fi step: "Finding
    Wi-Fi..." while couchmix-system listens for it, the networks once it's
    set, and the countries to choose from when no network says it."""

    def start(self, state="finding"):
        c = self.connect()
        c.on_sup(profiles_msg(ONE))
        self.sys(network(in_use=None), setup=True, country=country(state))
        self.press("confirm")  # step 1's Next
        self.assertEqual((c.screen, c.step_text()), ("setupwifi", "Step 2 of 3"))
        self.settle()
        return c

    def countries(self):
        """couchmix-system's list of them comes in: the step shows them."""
        self.c.on_system({"reply_to": "wifi_country", "ok": True, "countries": COUNTRIES})
        self.settle()

    def state(self, st, code=None, how=None, error=None, **net):
        self.sys(network(in_use=None, **net), setup=True, country=country(st, code, how, error))

    def labels(self):
        return [r["label"] for r in self.c.setupwifi_view()["rows"]]

    def focused(self):
        return next(r["label"] for r in self.c.setupwifi_view()["rows"] if r["focused"])

    def test_announced(self):
        """Finding, then the access points' country is set: the networks."""
        c = self.start("finding")
        v = c.setupwifi_view()
        self.assertEqual((v["title"], v["status"], v["tone"]),
                         ("Connect to Wi-Fi", "Finding Wi-Fi...", "busy"))
        self.assertEqual(self.labels(), ["Set up Wi-Fi later"], "later, in view all along")
        self.state("setting")
        self.assertEqual(c.setupwifi_view()["status"], "Finding Wi-Fi...")
        self.state("set", "US", "announced")
        v = c.setupwifi_view()
        self.assertEqual(v["status"], "")
        self.assertEqual(self.labels(), [HOME, UP, NEIGH, CAFE, "Set up Wi-Fi later"])
        self.assertEqual(self.focused(), HOME, "the focus starts afresh on the networks")
        self.assertIsNone(self.system.last("wifi_country"), "no list asked for")
        self.assertEqual([(r["state"], r["country"]) for r in self.kinds("wifi_country")],
                         [("finding", None), ("setting", None), ("set", "US")])

    def test_none_announced_the_household_picks(self):
        c = self.start("pick")
        self.assertEqual(self.system.last("wifi_country"), {"cmd": "wifi_country"}, "the list, asked for")
        self.assertEqual(c.setupwifi_view()["status"], "Finding Wi-Fi...", "until it comes")
        c.on_system({"reply_to": "wifi_country", "ok": True, "wifi_country": country("pick"),
                     "countries": COUNTRIES})
        v = c.setupwifi_view()
        self.assertEqual((v["title"], v["status"], v["more"]),
                         ("Choose your country", "", "1–4 of 13 countries"))
        self.assertEqual(v["line"], "Wi-Fi uses the channels your country allows, and no network nearby says "
                                    "which it is.")
        self.assertEqual(self.labels(), ["United States", "Åland Islands", "Albania", "Argentina",
                                         "Set up Wi-Fi later"])
        self.assertTrue(all(r["plain"] and not r["lock"] and r["signal"] == -1 for r in v["rows"]))
        self.assertEqual(self.focused(), "Set up Wi-Fi later",
                         "as it was while finding: a press meant for it lands there")
        self.settle()
        self.press("down")
        self.assertEqual(self.focused(), "United States", "round to the first")
        # A letter at a time: the United States is one of its own, Åland is an A.
        self.press("rb")
        self.assertEqual(self.focused(), "Åland Islands")
        self.press("rb")
        self.assertEqual(self.focused(), "Belgium")
        self.press("down", "lb")
        self.assertEqual(self.focused(), "Belgium", "LB from within a letter: its first")
        self.press("lb")
        self.assertEqual(self.focused(), "Åland Islands")
        self.press("rb", "rb", "rb", "rb", "rb", "rb")
        self.assertEqual(self.focused(), "United Kingdom")
        self.press("rb")
        self.assertEqual(self.focused(), "United Kingdom", "UY is a U too: the last letter")
        self.press("up")
        self.assertEqual(self.focused(), "Germany")
        self.assertEqual(c.setupwifi_view()["more"], "9–12 of 13 countries")
        self.assertEqual(self.labels(), ["Chile", "France", "Germany", "United Kingdom", "Set up Wi-Fi later"])
        self.press("confirm")
        self.assertEqual(self.system.last("wifi_country"), {"cmd": "wifi_country", "set": "DE"})
        self.assertEqual(c.setupwifi_view()["status"], "Finding Wi-Fi...", "until it's set")
        self.assertEqual(self.kinds("country_pick")[-1]["country"], "DE")
        self.state("setting")
        self.state("set", "DE", "picked")
        self.assertEqual((c.setupwifi_view()["title"], self.focused()), ("Connect to Wi-Fi", HOME))

    def test_later_from_the_countries(self):
        c = self.start("pick")
        self.countries()
        self.assertEqual(self.focused(), "Set up Wi-Fi later")
        self.press("confirm")
        self.assertEqual((c.screen, c.step_text()), ("profile", "Step 3 of 3"))
        self.assertIsNone(self.system.last("wifi_country").get("set"), "no country set")
        self.press("back")
        self.assertEqual((c.screen, c.setupwifi_view()["title"]), ("setupwifi", "Choose your country"),
                         "back to the countries")

    def test_an_a_meant_for_later_as_the_countries_come(self):
        """Finding Wi-Fi...: Set up Wi-Fi later is the only row. The
        countries replace it just as A is pressed: not taken, and the focus
        is still on later."""
        c = self.start("finding")
        self.state("pick")
        c.on_system({"reply_to": "wifi_country", "ok": True, "countries": COUNTRIES})
        self.press("confirm")
        self.assertIsNone(self.system.last("wifi_country").get("set"), "no country chosen")
        self.assertEqual((c.screen, c.setupwifi_view()["title"], self.focused()),
                         ("setupwifi", "Choose your country", "Set up Wi-Fi later"))

    def test_a_pick_can_be_chosen_again(self):
        """Picked in this setup: the networks, with the Wi-Fi country above
        Set up Wi-Fi later, to choose it again; B goes back to the networks."""
        c = self.start("pick")
        self.countries()
        self.press("down", "confirm")  # the United States
        self.state("setting")
        self.state("set", "US", "picked")
        self.assertEqual(c.setupwifi_view()["title"], "Connect to Wi-Fi")
        self.assertEqual(self.labels(), [HOME, UP, NEIGH, "Wi-Fi country", "Set up Wi-Fi later"])
        row = c.setupwifi_view()["rows"][-2]
        self.assertEqual((row["detail"], row["plain"]), ("United States", True))
        self.settle()
        self.press("up", "up", "confirm")
        self.assertEqual((c.setupwifi_view()["title"], self.focused()), ("Choose your country", "United States"),
                         "on the one chosen")
        self.press("back")
        self.assertEqual((c.screen, c.setupwifi_view()["title"], self.focused()),
                         ("setupwifi", "Connect to Wi-Fi", "Wi-Fi country"))
        self.settle()
        self.press("confirm")
        self.settle()
        self.press("rb", "rb", "rb", "rb", "rb", "rb")  # Canada... by letters
        while self.focused() != "Germany":
            self.press("down")
        self.press("confirm")
        self.assertEqual(self.system.last("wifi_country"), {"cmd": "wifi_country", "set": "DE"})
        self.assertEqual(c.setupwifi_view()["status"], "Finding Wi-Fi...", "until couchmix-system has it")
        self.state("set", "US", "picked")  # the state from before it
        self.assertEqual(c.setupwifi_view()["status"], "Finding Wi-Fi...")
        self.state("setting")
        self.state("set", "DE", "picked")
        v = c.setupwifi_view()
        self.assertEqual((v["title"], v["rows"][-2]["detail"]), ("Connect to Wi-Fi", "Germany"))

    def test_an_announced_country_isnt_offered_again(self):
        self.start("finding")
        self.state("set", "CA", "announced")
        self.assertNotIn("Wi-Fi country", self.labels())

    def test_finding_gives_way_after_a_minute(self):
        """couchmix-system still at it (or stuck): the networks, whatever
        they are, rather than "Finding Wi-Fi..." for ever."""
        c = self.start("finding")
        self.advance(59)
        self.assertEqual(c.setupwifi_view()["status"], "Finding Wi-Fi...")
        self.advance(1.1)
        self.assertEqual(c.setupwifi_view()["title"], "Connect to Wi-Fi")
        self.assertEqual(self.labels()[0], HOME)

    def test_a_country_that_couldnt_be_set(self):
        """The helper failed (not installed, say): said, and the networks."""
        c = self.start("pick")
        self.countries()
        self.press("down", "confirm")  # the United States
        c.on_system({"reply_to": "wifi_country", "ok": True})
        self.state("setting")
        self.state("failed", error="no_helper")
        self.assertIn("The console couldn't set its Wi-Fi country.", c.toasts_said)
        self.assertEqual(c.setupwifi_view()["title"], "Connect to Wi-Fi")
        self.assertIsNone(c.country_picked)
        # No networks (Wi-Fi blocked still): said there, not "Looking...".
        self.sys(dict(network(in_use=None), networks=[]), setup=True, country=country("failed", error="no_helper"))
        v = c.setupwifi_view()
        self.assertEqual((v["status"], v["tone"], self.labels()), ("The console couldn't set its Wi-Fi country.",
                                                                   "bad", ["Set up Wi-Fi later"]))

    def test_a_pick_refused(self):
        c = self.start("pick")
        self.countries()
        self.press("down", "confirm")
        self.assertEqual(c.setupwifi_view()["status"], "Finding Wi-Fi...")
        c.on_system({"reply_to": "wifi_country", "ok": False, "error": "busy"})
        self.assertIn("The console couldn't set its Wi-Fi country.", c.toasts_said)
        self.assertEqual(c.setupwifi_view()["title"], "Choose your country", "it can be chosen again")
        # Set meanwhile, by an access point heard at the last moment: no word.
        self.settle()
        self.press("confirm")
        n = len(c.toasts_said)
        c.on_system({"reply_to": "wifi_country", "ok": False, "error": "set_already"})
        self.state("set", "CA", "announced")
        self.assertEqual((len(c.toasts_said), c.setupwifi_view()["title"]), (n, "Connect to Wi-Fi"))

    def test_heard_while_choosing(self):
        """Choosing, and a scan hears a country: the networks."""
        c = self.start("pick")
        self.countries()
        self.press("down", "down")
        self.state("set", "FR", "announced")
        self.assertEqual((c.setupwifi_view()["title"], self.focused()), ("Connect to Wi-Fi", HOME))

    def test_the_list_is_asked_for_again(self):
        c = self.start("pick")
        n = self.system.cmds().count("wifi_country")
        self.advance(5.1)
        self.assertEqual(self.system.cmds().count("wifi_country"), n + 1)
        c.on_system({"reply_to": "wifi_country", "ok": True, "countries": COUNTRIES})
        self.advance(5.1)
        self.assertEqual(self.system.cmds().count("wifi_country"), n + 1)
        self.assertEqual(c.setupwifi_view()["title"], "Choose your country")

    def test_nothing_to_wait_for(self):
        """A country set already (a console from a computer), no Wi-Fi to
        set one for (unknown), or a state that doesn't say: the networks
        at once."""
        for st in (country("set", "US"), country("unknown"), None):
            self.setUp()
            c = self.connect()
            c.on_sup(profiles_msg(ONE))
            self.sys(network(in_use=None), setup=True, country=st)
            self.press("confirm")
            self.assertEqual((c.setupwifi_view()["title"], self.labels()[0]), ("Connect to Wi-Fi", HOME), st)
            self.assertIsNone(self.system.last("wifi_country"))

    def test_not_in_settings(self):
        c = self.to_network()
        self.sys(network(), country=country("pick"))
        text = str(c.settings_view())
        self.assertNotIn("ountry", text)
        self.assertIsNone(self.system.last("wifi_country"), "the list is the setup's alone")

    def test_no_wifi_adapter_reported_clearly(self):
        c = self.connect()
        c.on_sup(profiles_msg(ONE))
        no_wifi = {"available": True, "error": None, "ethernet": None, "wifi": None,
                   "connectivity": "none", "networks": [], "saved": [], "scanning": False, "scanned": True,
                   "job": None}
        self.sys(no_wifi, setup=True, country=country("unknown"))
        self.press("confirm")
        view = c.setupwifi_view()
        self.assertEqual((view["title"], view["tone"]), ("Connect to Wi-Fi", "bad"))
        self.assertIn("No Wi-Fi adapter", view["status"])


if __name__ == "__main__":
    unittest.main()
