"""Pad-only navigation, account isolation and rendered Qt frames against the supervisor."""

from contextlib import contextmanager
from pathlib import Path
import threading
import time
import unittest

from test_console import Base
from test_library_screens import Base as QtBase, qt
from couchmix_launcher import library_ui, qr


GID = "itch:123456"
GAME = {"id": GID, "project": "alice/star-hop", "creator": "alice", "source": "itch", "title": "Star Hop",
        "state": "not_installed", "itch_actions": ["demo", "buy", "connect"], "price": "$4.99"}
IDENTITY = {"project": "alice/star-hop", "game_id": 123456, "slug": "star-hop", "generation": 100}
PROJECT = "https://alice.itch.io/star-hop"
PAIR = "https://itch.io/user/oauth/device?code=test-qr-secret"
CODE = "KX7T-4MPB"


class ItchController(Base):
    def setUp(self):
        super().setUp()
        self.connect([])
        self.c.wall_clock = self.clock
        self.c.profile = "p1"
        self.c.profiles = [{"id": "p1", "name": "Bob"}]
        self.c.on_library({"ok": True, "games": [], "itch_enabled": True, "itch_pilot": True})
        self.c.on_sup(dict(reply_to="github_search", query="", ok=True, games=[]))

    def open_game(self, identity=IDENTITY):
        self.c.open_game(GID, catalog_identity=identity)
        self.c.on_sup(dict(reply_to="game", id=GID, request_id=self.c.page_request, ok=True,
                           game=dict(GAME, direct="generation" not in identity)))

    def buy(self):
        self.open_game()
        self.press("down", "confirm", "confirm")
        self.assertEqual(self.sup.cmds().count("itch_start"), 1)
        self.assertEqual(self.sup.last("itch_start")["action"], "buy")
        self.assertEqual(self.sup.last("itch_start")["catalog_identity"], IDENTITY)
        self.op = self.sup.last("itch_start")["operation"]

    def emit(self, state, **fields):
        self.c.on_sup(dict(event="itch", operation=self.op, state=state, **fields))

    def checkout(self):
        self.emit("checkout", url=PROJECT, username="bob", expires_at=self.clock() + 300, price="$4.99")

    def test_search_does_not_report_no_matches_while_a_provider_is_loading(self):
        self.c.screen = "search"
        self.c.search_query = "star"
        self.c.request_search("star")
        reply = dict(reply_to="github_search", query="star", ok=True)
        self.c.on_sup(dict(reply, loading=True, games=[]))
        self.assertEqual(self.c.home_view()["browse"]["status"], "Searching catalog…")
        self.c.on_sup(dict(event="catalog_changed", provider="itch", catalog_generation=100))
        self.c.on_sup(dict(reply, loading=True, games=[GAME]))
        self.assertEqual(self.c.home_view()["browse"]["count"], 1)
        self.assertIn("Searching catalog", self.c.home_view()["browse"]["title"])
        self.c.on_sup(dict(event="catalog_changed", catalog_generation=101))
        self.c.on_sup(dict(reply, loading=False, games=[GAME]))
        self.assertNotIn("Searching", self.c.home_view()["browse"]["title"])
        self.assertFalse(self.c.search_status)

    def test_empty_query_keeps_partial_results_and_loading_indicator(self):
        self.c.screen = "search"
        self.c.request_search("")
        self.assertEqual(self.c.home_view()["browse"]["status"], "Loading catalog…")
        self.c.on_sup(dict(reply_to="github_search", query="", ok=True, loading=True, games=[GAME]))
        view = self.c.home_view()["browse"]
        self.assertEqual(view["count"], 1)
        self.assertIn("Loading catalog…", view["title"])

    def test_browse_boundaries_and_title_collision(self):
        def reply(games, **extra):
            self.c.on_sup(dict(reply_to="github_search", query="", ok=True, games=games, **extra))
        gh = dict(source="github", id="github:alice/arcade/star-hop", title="Star Hop")
        reply([gh], generations={"github": 1200, "itch": 100}, cursor="one")
        self.assertTrue(self.sup.last("github_search")["providers"])
        self.assertEqual(self.sup.last("github_search")["cursor"], "one")
        reply([dict(GAME, catalog_identity=IDENTITY)], generations={"github": 1200, "itch": 100})
        self.assertEqual([g["id"] for g in self.c.discover], [gh["id"], GID])
        self.press("down", "right")
        self.assertIn("itch.io · alice", self.c.home_view()["browse"]["rows"][1]["listing"])
        self.press("confirm")
        self.assertEqual(self.sup.last("game")["catalog_identity"], IDENTITY)
        self.c.on_sup(dict(event="catalog_changed", provider="itch", catalog_generation=101))
        self.assertEqual(self.sup.last("game")["catalog_identity"]["generation"], 101)
        reply([gh], generations={"github": 1200, "itch": 101}, cursor="two")
        reply([GAME], generations={"github": 1200, "itch": 102}, restarted=True)
        self.assertEqual([g["id"] for g in self.c.discover], [GID])

    def test_buy_link_checkout_recovery_and_cancel(self):
        self.buy()
        self.emit("pairing", comparison=CODE, url=PAIR, expires_at=self.clock() + 300)
        self.assertEqual(self.c.dialog_view()["qr"], qr.encode(PAIR))
        self.emit("connected", continuing=True, username="bob")
        self.assertEqual(self.c.header_view()["itchNotice"], "✓ Connected as @bob")
        self.assertFalse(self.c.dialog_view()["qr"])
        self.checkout()
        self.assertEqual(self.c.dialog_view()["qr"], qr.encode(PROJECT))
        self.c.on_sup(dict(event="catalog_changed", provider="github", catalog_generation=2000))
        self.assertEqual(self.c.dialog_view()["state"], "checkout")
        self.advance(6)
        self.assertNotIn("itchNotice", self.c.header_view())
        self.assertIn("Sign in as @bob", self.c.dialog_view()["body"])
        self.press("confirm", "confirm")
        self.assertEqual(self.sup.cmds().count("itch_recheck"), 1)
        self.assertFalse(self.c.dialog_view()["qr"])
        self.emit("recovery", url=PROJECT, username="bob")
        self.assertIn("receipt", self.c.dialog_view()["body"])
        self.press("back")
        self.assertEqual(self.sup.last("itch_cancel")["operation"], self.op)
        self.assertEqual(self.c.page_actions()[self.c.page_index()][1], "itch_buy")
        self.checkout()
        self.assertFalse(self.c.dialog_view())
        self.assertNotIn(PAIR, repr(self.logged))
        self.assertNotIn("@bob", repr(self.logged))
        self.assertNotIn("download", self.sup.cmds())
        self.assertNotIn("update", self.sup.cmds())

    def test_pairing_accepts_maximum_qr_payload_and_caps_countdown(self):
        self.buy()
        url = (PAIR + "%41").ljust(458, "x")
        self.emit("pairing", comparison=CODE, url=url, expires_at=self.clock() + 3600)
        dialog = self.c.dialog_view()
        self.assertEqual(dialog["qr"], qr.encode(url))
        self.assertEqual(dialog["host"], "itch.io")
        self.assertEqual(dialog["countdown"], "5:00")
        self.assertNotIn(url, repr((self.c.itch_flow, dialog, self.logged)))

    def test_pairing_rejects_invalid_qr_urls_and_comparison_codes(self):
        self.open_game()
        urls = (PAIR.ljust(459, "x"), PAIR.replace("https:", "http:"), PAIR.replace("itch.io", "other.example"),
                PAIR.replace("itch.io", "user@itch.io"), PAIR.replace("itch.io", "itch.io:443"),
                PAIR.replace("device?", "other?"), PAIR.split("=")[0] + "=", PAIR + "&code=x",
                PAIR + "#", PAIR + "\n", PAIR + "%", PAIR + "%0A", PAIR + "%26", None)
        cases = [(url, CODE) for url in urls] + [(PAIR, code) for code in ("123", "X" * 33, "A/BC", "１２３４", 1234)]
        for url, code in cases:
            with self.subTest(url=url, code=code):
                self.c.game_action("itch_buy")
                self.op = self.c.itch_flow["operation"]
                self.emit("pairing", comparison=code, url=url, expires_at=self.clock() + 600)
                self.assertEqual(self.sup.last("itch_cancel")["operation"], self.op)
                self.assertIsNone(self.c.itch_flow)
                self.assertIn("Could not verify itch.io's response", self.c.toasts_said[-1])

    def test_declined_pairing_closes_the_qr_and_reassures_the_player(self):
        self.buy()
        self.emit("pairing", comparison=CODE, url=PAIR, expires_at=self.clock() + 600)
        self.emit("error", error="declined")
        self.assertFalse(self.c.dialog_view())
        self.assertEqual(self.c.toasts_said[-1], "Account connection declined. Your previous connection is unchanged.")

    def test_install_prompts_for_a_free_account_without_promising_access(self):
        self.open_game()
        self.c.page_rec["itch_actions"] = ["install"]
        self.c.game_action("itch_install")
        self.op = self.sup.last("itch_start")["operation"]
        self.emit("pairing", comparison=CODE, url=PAIR, expires_at=self.clock() + 300)
        dialog = self.c.dialog_view()
        self.assertEqual(dialog["title"], "Connect your free itch.io account")
        self.assertIn("check download access", dialog["body"])
        self.assertNotIn("This game is free", dialog["body"])

    def test_checkout_expires_and_rejects_wrong_origin(self):
        self.buy()
        self.emit("checkout", url=PROJECT, username="bob", expires_at=self.clock() + 600)
        self.assertEqual(self.c.dialog_view()["countdown"], "5:00")
        self.advance(300)
        self.assertFalse(self.c.dialog_view())
        self.assertEqual(self.sup.last("itch_cancel")["operation"], self.op)
        self.c.page_rec = dict(GAME)
        self.c.game_action("itch_buy")
        self.op = self.sup.last("itch_start")["operation"]
        self.emit("checkout", url=PROJECT + "?token=x", username="bob", expires_at=self.clock() + 300)
        self.assertFalse(self.c.dialog_view())
        self.assertNotIn("token=x", repr(self.logged))

    def test_phone_steps_stay_visible_past_idle_dim(self):
        self.buy()
        self.emit("pairing", comparison=CODE, url=PAIR, expires_at=self.clock() + 300)
        self.advance(121)
        self.assertEqual(self.c.sleep, "awake")
        self.assertEqual(self.c.dialog_view()["state"], "pairing")
        self.emit("connected", continuing=True, username="bob")
        self.checkout()
        self.advance(121)
        self.assertEqual(self.c.sleep, "awake")
        self.assertEqual(self.c.dialog_view()["state"], "checkout")
        self.assertNotIn("itch_cancel", self.sup.cmds())
        self.c.go_dark("off", 242)
        self.assertIsNone(self.c.itch_flow)
        self.assertEqual(self.sup.last("itch_cancel")["operation"], self.op)

    def test_transfer_survives_display_power_saving_until_suspend(self):
        self.buy()
        self.emit("installing")
        self.advance(121)
        self.assertEqual(self.c.sleep, "dim")
        self.advance(180)
        self.assertEqual(self.c.sleep, "off")
        self.c.on_sup(dict(event="parental", parental={"enabled": False}, reason="screen_off"))
        self.assertEqual(self.c.itch_transfer, self.op)
        self.assertNotIn("itch_cancel", self.sup.cmds())
        self.c.on_resume()
        self.assertIsNone(self.c.itch_transfer)
        self.assertEqual(self.sup.last("itch_cancel")["operation"], self.op)

    def test_screen_off_with_parental_controls_retires_transfer(self):
        self.c.controls = self.c.unlocked = True
        self.buy()
        self.emit("installing")
        self.c.go_dark("off", 300)
        self.assertIsNone(self.c.itch_transfer)
        self.assertEqual(self.sup.last("itch_cancel")["operation"], self.op)

    def test_failed_detail_retry_only_reloads_the_page(self):
        self.open_game()
        request = self.c.page_request
        self.c.on_sup(dict(event="itch_detail", id=GID, request_id=request, ok=False, error="offline"))
        self.assertEqual(self.c.page_actions()[0][0], "Check again")
        self.press("confirm")
        self.assertGreater(self.sup.last("game")["request_id"], request)
        self.assertEqual(self.sup.last("game")["catalog_identity"], IDENTITY)
        self.assertNotIn("itch_start", self.sup.cmds())
        self.assertFalse(self.c.dialog_view())

    def test_profile_change_relock_and_late_page_response(self):
        self.buy()
        page = self.c.page_request
        self.checkout()
        self.c.profile = "p2"
        self.c.profile_changed("p1")
        self.assertFalse(self.c.dialog_view())
        self.emit("connected", username="bob")
        self.assertFalse(self.c.itch_notice)
        self.open_game()
        self.c.on_sup(dict(event="itch_detail", id=GID, request_id=page, game=dict(GAME, price="$0.01")))
        self.assertEqual(self.c.page_rec["price"], "$4.99")
        self.c.game_action("itch_buy")
        self.op = self.sup.last("itch_start")["operation"]
        self.checkout()
        self.c.controls, self.c.unlocked = True, False
        self.c.clear_private()
        self.checkout()
        self.assertFalse(self.c.dialog_view())
        self.assertNotIn("accounts", dict(self.c.sections()))
        self.assertIsNone(self.c.page_rec)

    def test_catalog_refresh_keeps_the_same_pairing_and_checkout_until_invalidated(self):
        self.buy()
        request = self.c.page_request
        self.emit("pairing", comparison=CODE, url=PAIR, expires_at=self.clock() + 300)
        self.c.on_sup(dict(event="catalog_changed", provider="itch", catalog_generation=101))
        self.assertEqual(self.c.dialog_view()["qr"], qr.encode(PAIR))
        self.emit("connected", continuing=True, username="bob")
        self.checkout()
        self.advance(5)
        self.c.on_sup(dict(event="catalog_changed", provider="itch", catalog_generation=102))
        self.assertEqual(self.c.dialog_view()["qr"], qr.encode(PROJECT))
        self.assertEqual(self.c.page_request, request)
        self.assertNotIn("itch_cancel", self.sup.cmds())
        self.assertEqual(self.c.page_identity, dict(IDENTITY, generation=102))
        self.emit("error", error="catalog_expired")
        self.assertFalse(self.c.dialog_view())
        self.assertEqual(self.sup.last("game")["catalog_identity"], dict(IDENTITY, generation=102))

    def test_worker_expiry_before_catalog_notice_reloads_once_with_current_generation(self):
        self.buy()
        self.checkout()
        count = self.sup.cmds().count("game")
        self.emit("error", error="catalog_expired", itch_generation=101)
        self.assertFalse(self.c.dialog_view())
        self.assertEqual(self.sup.last("game")["catalog_identity"], dict(IDENTITY, generation=101))
        self.c.on_sup(dict(event="catalog_changed", provider="itch", catalog_generation=101))
        self.assertEqual(self.sup.cmds().count("game"), count + 1)
        self.assertEqual(self.c.page, GID)
        self.assertEqual(self.sup.cmds().count("itch_start"), 1)

    def test_stale_page_reloads_without_retiring_or_starting_an_action(self):
        self.open_game()
        stale = dict(event="itch_detail", id=GID, request_id=self.c.page_request, ok=False,
                     error="catalog_refresh", itch_generation=101)
        self.c.on_sup(stale)
        self.assertEqual(self.sup.last("game")["catalog_identity"], dict(IDENTITY, generation=101))
        request = self.c.page_request
        self.c.on_sup(stale)
        self.assertEqual(self.c.page_request, request)
        self.assertNotIn("itch_start", self.sup.cmds())

    def test_dismiss_sensitive_state(self):
        for reason in ("back", "home", "off", "external", "withdrawn", "resume", "sleep", "screen_off", "down"):
            with self.subTest(reason=reason):
                self.sup.sent.clear()
                self.c.state, self.c.sleep = "idle", "awake"
                self.c.itch_enabled = True
                self.c.to_home()
                self.buy()
                self.checkout()
                if reason == "off":
                    self.c.go_dark("off", 90)
                elif reason == "external":
                    self.c.set_state(dict(state="running", game="dev:other"), True)
                elif reason == "withdrawn":
                    self.emit("error", error="catalog_mismatch")
                elif reason == "resume":
                    self.c.on_resume()
                elif reason in ("sleep", "screen_off"):
                    self.c.on_sup(dict(event="parental", parental={"enabled": False}, reason=reason))
                elif reason == "down":
                    self.c.on_sup_down()
                else:
                    self.press(reason)
                self.assertIsNone(self.c.itch_flow)
                self.checkout()
                self.assertFalse(self.c.dialog_view())

    def test_account_replace_and_disconnect(self):
        c = self.c
        c.open_settings("accounts")
        request = self.sup.last("itch_account")
        reply = dict(reply_to="itch_account", ok=True, request_id=request["request_id"], enabled=True,
                     username="bob", connected=True)
        c.on_sup(dict(reply, profile="p2"))
        self.assertFalse(c.itch_account)
        c.on_sup(dict(reply, profile="p1"))
        group = c.settings_view()["groups"][0]
        self.assertEqual(group["rows"][-1]["label"], "Disconnect from this profile")
        self.assertFalse(group["note"])
        self.assertFalse(group["rows"][-2]["hint"])
        self.assertIn("Remove Couchmix in itch.io settings to revoke all access.", group["rows"][-1]["hint"])
        self.press("confirm", "confirm")
        self.op = self.sup.last("itch_start")["operation"]
        self.emit("replace", previous="bob", username="jo")
        self.assertEqual(c.dialog_focus(), "no")
        self.press("left", "confirm", "confirm")
        self.assertEqual(self.sup.cmds().count("itch_confirm"), 1)
        self.emit("connected", username="jo", continuing=False)
        self.assertEqual(c.itch_notice, "✓ Connected as @jo")
        self.assertFalse(c.dialog_view())
        self.assertNotIn("id", self.sup.last("itch_start"))
        self.press("down", "confirm")
        self.assertEqual(c.dialog_view()["state"], "disconnect")
        self.assertEqual(c.dialog_view()["body"], "Other profiles stay connected. Installed games stay playable.")
        self.press("left", "confirm")
        self.assertIn("itch_disconnect", self.sup.cmds())
        self.assertFalse(self.sup.last("download"))

    def test_a_guest_has_no_account(self):
        c = self.c
        c.on_profiles(dict(active=None, profiles=c.profiles))
        c.open_settings("accounts")
        self.assertNotIn("itch_account", self.sup.cmds())
        group = c.settings_view()["groups"][0]
        self.assertEqual((group["label"], [(r["kind"], r["label"]) for r in group["rows"]]),
                         ("itch.io · Guest", [("info", "Switch to a profile to connect an itch.io account.")]))
        c.on_profiles(dict(active="p1", profiles=c.profiles))  # chosen while Accounts is open
        self.assertIn("itch_account", self.sup.cmds())

    def test_wake_refresh_and_disabled_installs(self):
        self.buy()
        self.emit("pairing", comparison=CODE, url=PAIR, expires_at=self.clock() + 300)
        self.press("confirm")  # Cancel, the only focused control.
        self.assertEqual(self.sup.last("itch_cancel")["operation"], self.op)
        self.assertIsNone(self.c.itch_flow)
        request = self.c.page_request
        self.c.go_dark("off", 90)
        self.c.wake("pad", "confirm")
        self.assertGreater(self.c.page_request, request)
        self.c.on_library(dict(ok=True, games=[], itch_enabled=True, itch_pilot=False))
        self.c.page_rec = dict(GAME, state="installed", edition="demo")
        self.assertEqual(self.c.page_actions()[0], ("Play demo", "play"))
        self.assertFalse(any(cmd.startswith("itch_") or cmd == "check_update" for _, cmd in self.c.page_actions()))
        self.c.start_itch("buy")
        self.assertIsNone(self.c.itch_flow)

    def test_edition_actions_and_parental_controls(self):
        game = dict(GAME, state="installed", edition="demo", tag="v1", internet=True,
                    itch_actions=["install", "update"], has_prereleases=True)
        actions = library_ui.actions(game, support=True)
        self.assertEqual(actions[:3], [("Play demo", "play"), ("Update", "itch_update"),
                                       ("Install full game", "itch_install")])
        self.assertFalse({"version", "channel", "support", "download", "update"} & {cmd for _, cmd in actions})
        self.c.controls, self.c.unlocked = True, True
        self.c.games = [game]
        self.c.open_game(GID)
        self.assertIn(("Allow for everyone", "allow"), self.c.page_actions())
        self.c.close_game()
        self.c.review = {"mode": "approve"}
        self.c.fill_games(self.c.games)
        self.assertEqual(self.c.review["rows"], [game])
        self.c.review = None
        self.c.open_game(GID)
        self.c.page_rec = dict(game, edition="full", itch_actions=["demo", "buy"])
        self.assertEqual(self.c.page_actions()[0], ("Play", "play"))
        self.assertFalse(any(cmd.startswith("itch_") for _, cmd in self.c.page_actions()))


@unittest.skipIf(qt is None, "needs PySide6")
class ItchScreens(QtBase, unittest.TestCase):
    def live_console(self):
        import test_itch_supervisor as support

        fixture = support.Journey()
        self.fixture = fixture
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.sock = str(fixture.home / "game.sock")
        self.finish = threading.Event()
        self.provider = fixture.fake
        self.provider.finish = self.finish
        c = self.launcher()
        self.assertTrue(self.pump(lambda: c.itch_enabled and c.has_profiles))
        self.offered_codes = []
        receive = c.on_itch

        def observe(message):
            receive(message)
            if message.get("state") in ("pairing", "checkout"):
                self.offered_codes.append(message["state"])

        c.on_itch = observe
        return c

    def scan(self, url, size):
        self.view.resize(*size)
        self.on_screen("itchPanel", size)
        self.assertTrue(self.item("itchQr").isVisible())
        self.assertFalse(self.item("repoQr").isVisible())
        self.assertEqual(self.backend.views["dialog"]["qr"], qr.encode(url))
        if self.la.itch_flow["state"] == "pairing":
            self.assertNotIn(url, repr(self.backend.views))
        self.assert_qr(url)

    def details(self, *, pad_only=False):
        c = self.live_console()
        c.start_search(repo=True)
        self.tap("up", 2)
        self.tap("left", 2)
        self.tap("a")
        self.assertEqual(c.search_keys.text, "itch:")
        if pad_only:
            kb = c.search_keys
            for char in "alice/star-hop":
                target = next(key for row in kb.layout for key in row if key.label == char)
                self.tap("down" if target.row > kb.row else "up", abs(target.row - kb.row))
                row = kb.layout[target.row]
                delta = row.index(target) - row.index(kb.focused())
                self.tap("right" if delta > 0 else "left", abs(delta))
                self.tap("a")
            self.assertEqual(kb.text, "itch:alice/star-hop")
        else:
            self.backend.wrap(c.type_text)("alice/star-hop", True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: c.search_results), c.search_status)
        self.tap("a")
        self.assertTrue(self.pump(lambda: ("Buy & install on itch.io", "itch_buy") in c.page_actions()))
        self.assertIn("Unlisted", c.page_view()["subtitle"])
        return c

    def test_real_supervisor_direct_buy_and_install(self):
        c = self.details(pad_only=True)
        self.tap_to("Buy & install on itch.io")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.dialog_view().get("state") == "pairing"), c.toasts_said)
        self.scan(PAIR, (1920, 1080))
        self.assertEqual(self.item("itchComparison").property("text"), CODE)
        self.finish.set()
        self.assertTrue(self.pump(lambda: c.dialog_view().get("state") == "checkout"), c.toasts_said)
        self.assertEqual(self.item("itchConnected").property("text"), "✓ Connected as @bob")
        self.assertEqual(self.item("itchHost").property("text"), "@alice   ·   alice.itch.io")
        self.assertEqual(self.item("itchWarning").property("text"), "Sign in as @bob on itch.io before paying")
        self.scan(PROJECT, (1280, 720))
        self.provider.has_key = True
        self.assertTrue(self.pump(lambda: c.dialog_view().get("state") == "recovery"))
        self.assertIn("without paying twice", self.item("itchWarning").property("text"))
        self.provider.authorized = True
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.page_rec.get("edition") == "full", timeout=8), c.toasts_said)
        self.assertEqual(c.page_actions()[0], ("Play", "play"))
        self.assertEqual(c.page_index(), 0)
        self.assertIsNone(c.itch_flow)
        self.assertEqual(self.offered_codes, ["pairing", "checkout"])
        self.assertEqual(sum(path == "/paid" and "signature" in params
                             for _, path, params, _ in self.provider.calls), 1)
        self.assertNotIn(PAIR, repr(self.backend.views))
        for log in self.launcher_logs:
            log.flush()
        self.assertNotIn(PAIR, "\n".join(path.read_text() for path in Path(self.tmp).glob("*.jsonl")))

    def test_long_pairing_code_fits_on_one_line(self):
        c = self.live_console()
        long_code = "W" * 32
        url = PAIR.ljust(458, "X")
        self.provider.device.update(user_code=long_code, verification_uri_complete=url)
        self.backend.wrap(c.open_settings)("accounts")
        self.assertTrue(self.pump(lambda: c.itch_account))
        self.tap("a", 2)
        self.assertTrue(self.pump(lambda: c.dialog_view().get("state") == "pairing"))
        for size in ((1280, 720), (1920, 1080)):
            with self.subTest(size=size):
                self.scan(url, size)
                item = self.item("itchComparison")
                self.assertEqual(item.property("text"), long_code)
                self.assertFalse(item.property("truncated"))
                self.assertEqual(item.property("lineCount"), 1)
                self.assertLessEqual(item.property("contentWidth"), item.width())

    def test_unlinked_owner_buy_intent_needs_only_one_scan(self):
        c = self.details()
        self.provider.has_key = self.provider.authorized = True
        self.tap_to("Buy & install on itch.io")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.dialog_view().get("state") == "pairing"))
        self.look("dark")
        self.scan(PAIR, (1280, 720))
        self.finish.set()
        self.assertTrue(self.pump(lambda: c.page_rec.get("edition") == "full", timeout=8), c.toasts_said)
        self.assertEqual(self.offered_codes, ["pairing"])
        self.assertEqual(c.page_actions()[0], ("Play", "play"))

    def test_disconnect_from_another_socket_retires_the_checkout_code(self):
        c = self.details()
        self.tap_to("Buy & install on itch.io")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.dialog_view().get("state") == "pairing"))
        self.finish.set()
        self.assertTrue(self.pump(lambda: c.dialog_view().get("state") == "checkout"))
        self.fixture.ok("itch_disconnect")
        self.assertTrue(self.pump(lambda: not c.dialog_view(), timeout=2))
        self.assertFalse(self.item("itchQr").isVisible())
        self.assertFalse(self.item("itchConnected").isVisible())
        self.assertFalse(self.fixture.store.games())

    def test_revoked_access_closes_checkout_and_reconnect_does_not_resume_it(self):
        c = self.details()
        revoked = threading.Event()

        @contextmanager
        def request(method, url, headers, body):
            with self.provider.request(method, url, headers, body) as response:
                if revoked.is_set() and "/profile/owned-keys?" in url:
                    response.status = 401
                yield response

        self.fixture.service.player.request = request
        self.tap_to("Buy & install on itch.io")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.dialog_view().get("state") == "pairing"))
        self.finish.set()
        self.assertTrue(self.pump(lambda: c.dialog_view().get("state") == "checkout"))
        revoked.set()
        self.assertTrue(self.pump(lambda: not c.dialog_view() and
                                  ("Already own it? Connect account", "itch_connect") in c.page_actions()))
        self.assertFalse(self.fixture.ok("itch_account")["connected"])
        revoked.clear()
        self.provider.has_key = self.provider.authorized = True
        self.tap_to("Already own it? Connect account")
        self.tap("a")
        self.assertTrue(self.pump(lambda: ("Install full game", "itch_install") in c.page_actions()))
        self.assertEqual(self.offered_codes, ["pairing", "checkout", "pairing"])
        self.assertTrue(self.fixture.ok("itch_account")["connected"])
        self.assertFalse(self.fixture.store.games())

    def test_link_alone_waits_for_install_and_linked_owner_needs_no_scan(self):
        c = self.details()
        self.provider.has_key = self.provider.authorized = True
        self.tap_to("Already own it? Connect account")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.dialog_view().get("state") == "pairing"))
        self.finish.set()
        self.assertTrue(self.pump(lambda: ("Install full game", "itch_install") in c.page_actions()))
        self.assertEqual(self.offered_codes, ["pairing"])
        self.assertFalse(self.fixture.store.games())
        self.assertFalse(any(path == "/paid" for _, path, *_ in self.provider.calls))
        self.offered_codes.clear()
        self.tap_to("Install full game")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.page_rec.get("edition") == "full", timeout=8), c.toasts_said)
        self.assertEqual(self.offered_codes, [])
        self.assertEqual(c.page_actions()[0], ("Play", "play"))

    def test_settings_link_replace_and_disconnect(self):
        c = self.live_console()
        self.backend.wrap(c.open_settings)("accounts")
        self.assertTrue(self.pump(lambda: c.itch_account))
        self.tap("a")
        self.draw()
        connect, = [it for it in self.under("setPane", "setRowHint") if it.isVisible()]
        self.assertIn("Approve access on your phone", connect.property("text"))
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.dialog_view().get("state") == "pairing"), c.toasts_said)
        self.scan(PAIR, (1280, 720))
        self.finish.set()
        self.assertTrue(self.pump(lambda: (c.itch_account or {}).get("username") == "bob"))
        self.assertEqual(c.itch_notice, "✓ Connected as @bob")
        self.assertFalse(c.dialog_view())
        self.provider.account, self.provider.username = 72, "jo"
        for replace in (False, True):
            self.tap("a")
            self.assertTrue(self.pump(lambda: c.dialog_view().get("state") == "replace"))
            self.assertIn("Replace @bob with @jo", self.item("itchWarning").property("text"))
            self.assertEqual(self.fixture.ok("itch_account")["username"], "bob")
            if replace:
                self.tap("left")
            self.tap("a")
        self.assertTrue(self.pump(lambda: (c.itch_account or {}).get("username") == "jo"))
        self.draw()
        _, switch, disconnect = self.under("setPane", "setRow")
        self.assertEqual(switch.height(), disconnect.height())
        self.assertFalse(any(it.isVisible() for it in self.under("setPane", "setRowHint")))
        self.tap("down")
        self.draw()
        self.assertEqual(switch.height(), disconnect.height())
        hint, = [it for it in self.under("setPane", "setRowHint") if it.isVisible()]
        self.assertIn("Installed games stay playable", hint.property("text"))
        self.assertFalse(hint.property("truncated"))
        self.tap("a")
        self.assertEqual(c.dialog_view()["state"], "disconnect")
        self.tap("left")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.itch_account and not c.itch_account["connected"]))
        self.assertFalse(self.fixture.ok("itch_account")["username"])
        self.assertFalse(any(path == "/paid" for _, path, *_ in self.provider.calls))

    def test_settings_forgets_a_link_removed_by_another_socket(self):
        c = self.live_console()
        self.backend.wrap(c.open_settings)("accounts")
        self.assertTrue(self.pump(lambda: c.itch_account))
        self.tap("a", 2)
        self.finish.set()
        self.assertTrue(self.pump(lambda: (c.itch_account or {}).get("connected") and c.itch_notice))
        self.fixture.ok("itch_disconnect")
        self.assertTrue(self.pump(lambda: c.itch_account and not c.itch_account["username"], timeout=2))
        self.assertFalse(self.item("itchConnected").isVisible())
        self.assertNotIn("@bob", repr(c.itch_settings()))

    def test_connected_notice_avoids_navigation_and_disappears_on_profile_change(self):
        c = self.live_console()
        jo = self.fixture.ok("add_profile", name="Jo")["id"]
        self.provider.username = "W" * 64
        self.view.resize(1280, 720)
        self.backend.wrap(c.open_settings)("accounts")
        self.assertTrue(self.pump(lambda: c.itch_account))
        self.tap("a", 2)
        self.assertTrue(self.pump(lambda: c.dialog_view().get("state") == "pairing"))
        self.finish.set()
        self.assertTrue(self.pump(lambda: self.item("itchConnected").isVisible()))
        self.on_screen("itchNotice", (1280, 720))
        bar = self.item("topBar")
        notice = self.item("itchNotice")
        left, top, right, bottom = self.box(notice)
        self.assertFalse(self.item("pageTabs").isVisible())
        self.assertGreater(left, bar.property("logoRight"))
        self.assertLess(right, bar.property("clockLeft"))
        self.assertAlmostEqual((top + bottom) / 2, 80 * 720 / 1080, delta=1)
        self.assertFalse(self.item("itchConnected").property("truncated"))
        self.backend.wrap(c.focus_tab)("gear")
        self.assertTrue(self.item("pageTabs").isVisible())
        self.assertGreater(self.box(notice)[1], 540)
        self.fixture.ok("set_profile", id=jo)
        self.assertTrue(self.pump(lambda: c.profile == jo))
        self.assertFalse(notice.isVisible())

    def test_demo_then_full_no_second_link(self):
        c = self.details()
        self.tap_to("Install demo")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.dialog_view().get("state") == "pairing"))
        self.assertIn("This demo is free", self.item("itchWarning").property("text"))
        self.finish.set()
        self.assertTrue(self.pump(lambda: c.page_actions() and c.page_actions()[0][0] == "Play demo"
                                  and ("Buy & install on itch.io", "itch_buy") in c.page_actions()))
        self.assertFalse(c.dialog_view())
        save = self.fixture.store.save_dir(GID)
        save.mkdir(parents=True, exist_ok=True)
        (save / "slot").write_text("level 7")
        tag = c.page_rec["tag"]
        self.offered_codes.clear()
        self.tap_to("Buy & install on itch.io")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.dialog_view().get("state") == "checkout"), c.toasts_said)
        self.provider.has_key = self.provider.authorized = True
        self.assertTrue(self.pump(lambda: c.page_rec.get("edition") == "full", timeout=8), c.toasts_said)
        self.assertEqual(c.page_rec["tag"], tag)
        self.assertEqual(self.offered_codes, ["checkout"])
        self.assertEqual(c.page_actions()[0], ("Play", "play"))
        self.assertEqual(sum(path == "/oauth/token" for _, path, *_ in self.provider.calls), 1)
        self.assertEqual((save / "slot").read_text(), "level 7")

        # The game belongs to the shared library. The save, linked account
        # and any outstanding access checks belong to the outgoing profile.
        bob = c.profile
        jo = self.fixture.ok("add_profile", name="Jo")["id"]
        self.assertTrue(self.pump(lambda: any(p["id"] == jo for p in c.profiles)))
        self.backend.wrap(c.send_profile)(jo)
        self.assertTrue(self.pump(lambda: c.profile == jo and c.screen == "home"))
        self.assertFalse(self.item("itchConnected").isVisible())
        self.assertFalse(self.fixture.store.save_dir(GID).exists())
        self.provider.calls.clear()
        self.backend.wrap(c.open_game)(GID)
        self.assertTrue(self.pump(lambda: ("Connect itch.io account", "itch_connect") in c.page_actions()))
        self.assertEqual(c.page_actions()[0], ("Play", "play"))
        self.assertFalse(self.provider.calls)
        self.assertFalse(self.fixture.ok("itch_account")["connected"])
        self.backend.wrap(c.send_profile)(bob)
        self.assertTrue(self.pump(lambda: c.profile == bob))
        self.assertEqual(self.fixture.ok("itch_account")["username"], "bob")
        self.assertEqual((self.fixture.store.save_dir(GID) / "slot").read_text(), "level 7")

    def test_long_checkout_names_at_720p(self):
        c = self.details()
        self.tap_to("Buy & install on itch.io")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.dialog_view().get("state") == "pairing"))
        host, username, title = "w" * 63, "W" * 128, "W" * 256
        c.page_rec["project"] = host + "/star-hop"
        project = f"https://{host}.itch.io/star-hop"
        self.sup_msg(dict(event="itch", operation=c.itch_flow["operation"], state="connected",
                          username=username, continuing=True))
        self.sup_msg(dict(event="itch", operation=c.itch_flow["operation"], state="checkout",
                          url=project, username=username, title=title, expires_at=int(time.time()) + 300))
        self.scan(project, (1280, 720))
        self.assertTrue(self.item("itchNotice").isVisible())
        self.assertLess(self.box(self.item("itchNotice"))[3], self.box(self.item("itchPanel"))[1])
        for name, text in (("itchHost", f"{host}.itch.io"), ("itchWarning", username), ("itchTitle", title)):
            self.assertIn(text, self.item(name).property("text"))
            self.assertFalse(self.item(name).property("truncated"))
        self.tap("b")
        self.assertFalse(c.dialog_view())
        self.assertEqual(c.page_actions()[c.page_index()][1], "itch_buy")
