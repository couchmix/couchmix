"""Controller-level privacy, permissions, and release review."""
from test_console import Base, Sock, game

from couchmix_launcher.parental import DIGITS, KEYPAD


SAFE = game("github:studio/arcade/orbit", "Orbit", approved=True, child_internet=False,
            tag="v1", asset_id="orbit", default_internet=True,
            content_notes={"content": [], "interactive": ["Advertising — Moderate"], "status": ""})
HIDDEN = game("github:studio/arcade/towers", "Towers", approved=False, tag="v2",
              asset_id="towers", default_internet=True)
DEV = game("dev:experiment", "Experiment", source="dev")
SHARED = dict(DEV, shared_dev=True, child_internet=False, default_internet=True, internet=False)
LAPTOP = dict(access="development", code="852701", fingerprint="SHA256:abc", n=19, name="Test laptop")
LOCKED = {"enabled": True, "unlocked": False, "resume_locked": False, "retry_after": 0}
OPEN = dict(LOCKED, unlocked=True)


class Family(Base):
    def setUp(self):
        super().setUp()
        self.system = self.c.system = Sock()
        self.connect(games=[SAFE, HIDDEN, DEV])
        self.c.on_sup({"event": "profiles", "active": "sam",
                       "profiles": [{"id": "sam", "name": "Sam"}, {"id": "jo", "name": "Jo"}]})
        self.c.to_home()

    def locked(self):
        self.c.on_sup({"event": "parental", "parental": LOCKED})
        self.c.on_sup({"reply_to": "library", "ok": True, "games": [dict(SAFE)], "parental": LOCKED})
        return self.c

    def reply(self, cmd, ok=True, **values):
        self.c.on_sup(dict(reply_to=cmd, ok=ok, **values))

    def enter(self, value="0123"):
        for digit in value:
            if self.c.pin["keypad"]:
                row, col = divmod(self.c.pin["pos"], 3)
                to_row, to_col = divmod(KEYPAD.index(digit), 3)
                self.press(*(["down" if to_row > row else "up"] * abs(row - to_row)))
                self.press(*(["right" if to_col > col else "left"] * abs(col - to_col)))
                self.press("confirm")
            else:
                self.c.on_input({"event": "press", "action": DIGITS[int(digit)], "slot": 0})
        self.assertNotIn(value, str(self.c.parent_view()))
        self.press("start")

    def authenticate(self, scope, target=""):
        self.enter()
        self.assertEqual(self.sup.last("parental_verify"),
                         dict(cmd="parental_verify", action=scope, target=target, pin="0123"))
        self.reply("parental_verify", token="one-task")
        self.assertTrue(self.c.restricted)

    def test_setup_change_and_explicit_submit_for_all_lengths(self):
        c = self.c
        for keypad in (False, True):
            for length in range(4, 9):
                pin = "02789456"[:length]
                c.parent_action("setup")
                self.assertEqual(c.parent_view()["mask"], "○ " * 4)
                if keypad:
                    self.press("select")
                self.enter(pin)
                self.assertEqual(c.pin["step"], "confirm")
                self.enter(pin)
                self.assertEqual(self.sup.last("parental_setup")["pin"], pin)
                self.reply("parental_setup", token="setup")
                self.assertIn("Write down your PIN and store it safely.", c.parent_view()["note"])
                self.assertIn("already has full access can clear a forgotten PIN", c.parent_view()["note"])
                self.press("back")
                c.parent_action("change")
                if keypad:
                    self.press("select")
                self.enter(pin)
                self.enter(pin[::-1])
                self.enter(pin[::-1])
                self.assertEqual(self.sup.last("parental_change"),
                                 dict(cmd="parental_change", pin=pin, new_pin=pin[::-1]))
                self.reply("parental_change")
                self.assertFalse(c.parent_view())
        self.assertFalse(self.kinds("pad_button"))
        self.assertNotIn("0278", repr([self.logged, c.place()]))
        self.assertEqual(self.inp.last("quiet"), {"cmd": "quiet", "on": False})

    def test_no_discreet_highlight_mismatch_and_cooldown(self):
        c = self.c
        c.parent_action("setup")
        self.press("up", "start")
        self.assertIn("4 to 8", c.parent_view()["message"])
        self.assertTrue(c.parent_view()["warning"])
        self.press("right", "left", "down")
        first = c.parent_view()
        self.assertEqual(first["focus"], -1)
        self.assertNotIn("parental_setup", self.sup.cmds())
        self.press("start")
        self.enter("4444")
        self.assertIn("didn’t match", c.parent_view()["message"])
        self.press("down", "up", "left", "confirm")
        second = c.parent_view()
        self.assertEqual(first, second)
        self.press("select", "back")
        self.locked()
        c.parent_action("unlock")
        self.enter()
        self.reply("parental_unlock", False, error="cooldown", parental=dict(LOCKED, retry_after=1800))
        self.assertIn("30:00", c.parent_view()["message"])
        self.advance(61)
        self.assertIn("28:59", c.parent_view()["message"])
        self.press("down", "confirm", "confirm", "up", "start", "back")
        self.assertEqual(self.sup.cmds().count("parental_unlock"), 1)
        self.assertFalse(c.pin)
        self.press("confirm")
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": SAFE["id"]})

    def test_restricted_views_and_profile_switch_never_reveal_a_hidden_title(self):
        c = self.c
        c.discover = [HIDDEN]
        c.on_sup({"event": "parental", "parental": OPEN})
        c.on_sup({"event": "state", "state": "paused", "game": HIDDEN["id"]})
        c.choose_profile("jo", "avatar")
        self.assertEqual(c.dialog_view()["title"], "Close the paused game and switch to Jo?")
        self.press("back")
        c.open_game(HIDDEN["id"])
        c.say("Towers updated")
        c.next_toast()
        c.go_dark("dim", 20)
        self.assertTrue(c.header_view()["unlocked"])
        c.go_dark("off", 60)
        self.assertFalse(c.unlocked)
        self.assertFalse(c.page_view() or c.discover or c.toast or c.toasts_said)
        # The status response masking the paused game's ID has not arrived.
        self.assertEqual(c.paused_title(), "the paused game")
        self.reply("library", games=[HIDDEN], parental=OPEN)
        self.assertFalse(c.games)
        self.reply("parental_lock", parental=LOCKED)
        self.assertEqual(c.home_view()["browse"]["rows"][0]["status"], "Ask a parent to add games.")
        self.assertEqual(c.all_items(), [])
        c.wake("pad", "up")
        c.on_sup({"event": "state", "state": "paused", "game": "restricted",
                  "parental": dict(LOCKED, resume_locked=True)})
        c.choose_profile("jo", "avatar")
        self.assertNotIn("Towers", str(c.dialog_view()))
        self.press("back")
        self.assertFalse(c.unlocked)
        c.on_input({"event": "press", "action": "home", "sent": "resume", "slot": 0})
        self.assertFalse(c.resume_pending)
        self.locked()
        c.to_home()
        self.press("up", "right", "right")
        self.assertEqual(c.bar, "avatar")
        self.assertEqual([k for k, _ in c.pmenu_items()], ["profile", "profile"])
        self.assertFalse(c.profile_deletable())
        self.assertNotIn("Discover", str(c.home_view()))
        self.assertEqual(c.option_items(("game", SAFE["id"])), [("Game info", "info")])
        c.open_game(SAFE["id"])
        self.assertFalse(c.page_view()["qr"] or c.page_view()["subtitle"])
        self.assertEqual(c.page_view()["actions"], ["Play", "Details", "Content information"])
        c.game_action("content")
        self.assertIn("Advertising — Moderate", c.parent_view()["lines"])

    def test_relock_hides_support_and_discards_catalog_and_preview_replies(self):
        c = self.c
        c.on_sup(dict(event="parental", parental=OPEN))
        c.wall_clock = self.clock
        c.on_sup(dict(event="catalog_changed", catalog_generation=1))
        self.assertIn("", c.search_invalidated)
        c.open_game(SAFE["id"], catalog_identity={"repo_id": 1, "owner_id": 2})
        preview = dict(game=SAFE, request_id=c.page_request, catalog_generation=1,
                       support=dict(url="https://example.com/tip", host="example.com", expires_at=2000))
        self.reply("game", **preview)
        self.press("down", "confirm")
        self.assertEqual(c.dialog_view()["kind"], "support")
        self.locked()
        self.assertFalse(c.dialog_view() or c.page_support or c.page_identity or c.search_invalidated)
        self.reply("github_search", query="", games=[HIDDEN])
        self.assertFalse(c.discover)
        c.open_game(SAFE["id"])
        calls = self.sup.cmds()
        c.on_sup(dict(event="catalog_changed", catalog_generation=2))
        self.assertEqual(self.sup.cmds(), calls)
        self.reply("game", **dict(preview, game=dict(SAFE, name="Old title")))
        self.assertEqual(c.page_view()["name"], "Orbit")
        self.reply("game", **dict(preview, request_id=c.page_request))
        self.assertFalse(c.page_support or c.page_view()["qr"])
        self.assertEqual(c.page_view()["actions"], ["Play", "Details", "Content information"])

    def test_stale_denial_does_not_consume_the_next_page_request(self):
        c = self.locked()
        c.open_game(SAFE["id"])
        old = c.page_request
        c.to_home()
        c.open_game(SAFE["id"])
        self.reply("game", False, request_id=old, error="parent_required")
        self.assertEqual(c.page, SAFE["id"])
        self.reply("game", False, request_id=c.page_request, error="parent_required")
        self.assertIsNone(c.page)
        self.assertNotIn(SAFE["id"], [g["id"] for g in c.games])

    def test_approved_title_fresh_launch_after_permission_change(self):
        c = self.locked()
        c.on_sup({"event": "state", "state": "paused", "game": SAFE["id"],
                  "parental": dict(LOCKED, resume_locked=True)})
        c.choose_profile("jo", "avatar")
        self.assertEqual(c.dialog_view()["title"], "Close Orbit and switch to Jo?")
        self.press("back", "confirm")
        self.assertEqual(c.confirm["cmd"], "switch")
        self.press("confirm")
        self.assertEqual(self.sup.cmds()[-1], "quit")
        c.on_sup({"event": "state", "state": "idle", "parental": LOCKED})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": SAFE["id"]})

    def test_bulk_stages_only_selected_releases_and_preserves_internet_on_cancel(self):
        c = self.locked()
        c.parent_action("approve")
        self.authenticate("manage")
        no_net = dict(SAFE, approved=False, default_internet=False)
        extra = dict(HIDDEN, id="github:studio/arcade/mars", title="Mars", asset_id="mars")
        self.reply("parental_games", games=[SAFE, HIDDEN, no_net, extra, DEV])
        self.assertEqual(len(c.parent_view()["rows"]), 3)
        self.assertIn("Content information unavailable", c.parent_view()["lines"])
        self.press("confirm", "x", "down", "confirm", "x", "down", "x", "start")
        self.assertIn("2 selected", c.parent_view()["title"])
        self.press("back", "back")
        self.assertNotIn("parental_approve", self.sup.cmds())
        self.assertEqual(self.sup.last("parental_end")["token"], "one-task")
        c.parent_action("approve")
        self.authenticate("manage")
        self.reply("parental_games", games=[HIDDEN, no_net, extra])
        self.press("confirm", "x", "down", "x", "confirm", "start", "confirm")
        self.assertEqual(self.sup.last("parental_approve")["games"], [
            dict(id=HIDDEN["id"], tag="v2", asset_id="towers", approved=True, internet=True),
            dict(id=SAFE["id"], tag="v1", asset_id="orbit", approved=True, internet=False)])
        self.reply("parental_approve", skipped=[SAFE["id"]])
        self.assertEqual(c.parent_view()["title"], "Skipped releases")
        self.assertEqual(len(c.parent_view()["rows"]), 1)
        self.press("back")
        c.parent_action("shared")
        self.authenticate("manage")
        self.reply("parental_games", games=[SAFE, HIDDEN])
        self.press("x", "back")
        self.assertFalse(c.review["online"])
        self.press("confirm", "confirm")
        self.assertFalse(self.sup.last("parental_approve")["games"][0]["approved"])

    def test_renewal_uses_installed_release_and_shows_prior_notes(self):
        c = self.c
        c.on_sup({"event": "parental", "parental": OPEN})
        c.on_sup({"event": "download", "id": SAFE["id"], "state": "installed",
                  "renew_approval": True, "previous_notes": SAFE["content_notes"]})
        self.reply("library", games=[dict(SAFE, approved=False, asset_id="new", content_notes=None)])
        view = c.parent_view()
        self.assertEqual(view["title"], "Renew approval")
        self.assertIn("Previously reported", view["lines"])
        self.assertIn("Advertising — Moderate", view["lines"])
        self.press("confirm")
        item = self.sup.last("parental_approve")["games"][0]
        self.assertEqual((item["asset_id"], item["internet"]), ("new", False))

    def test_keys_refresh_after_revocation_and_authorization_is_specific(self):
        c = self.locked()
        c.parent_action("keys")
        self.authenticate("keys")
        keys = [{"name": "Laptop", "fingerprint": "sha256:abc"}, {"comment": "Card", "fingerprint": "sha256:def"}]
        c.on_system({"reply_to": "devmode_keys", "ok": True, "keys": keys})
        self.assertEqual(c.parent_view()["rows"][1]["detail"], "sha256:def")
        self.press("down", "confirm", "confirm")
        self.assertEqual(self.system.last("devmode_revoke"),
                         dict(cmd="devmode_revoke", token="one-task", fingerprint="sha256:def"))
        c.on_system({"reply_to": "devmode_revoke", "ok": False, "error": "session_close_failed"})
        self.assertEqual(self.system.cmds().count("devmode_keys"), 2)
        c.on_system({"reply_to": "devmode_keys", "ok": True, "keys": keys[:1]})
        self.assertIn("active sessions", c.parent_view()["message"])
        self.assertEqual(len(c.parent_view()["rows"]), 1)
        c.keys_changed({"keys_revision": 42})
        self.assertTrue(c.review["busy"])
        self.press("home")
        c.on_system({"reply_to": "devmode_keys", "ok": True, "keys": keys})
        self.assertFalse(c.parent_view())

    def test_permissions_for_settings_beta_and_stable_updates(self):
        c = self.locked()
        c.choose_tz("Europe/Paris")
        self.authenticate("time_zone", "Europe/Paris")
        self.assertEqual(self.system.last("time_zone"), dict(cmd="time_zone", set="Europe/Paris", token="one-task"))
        c.ask_power("firmware_setup")
        self.press("left", "confirm")
        self.authenticate("power", "firmware_setup")
        self.assertEqual(self.system.last("power"), dict(cmd="power", action="firmware_setup", token="one-task"))
        c.powering = None
        c.system_update = dict(state="ready", eligible=True, channel="beta",
                               available=dict(version="2", channel="stable"), rollback_target=dict(version="1"))
        c.answer_confirm(dict(cmd="update_apply", id="2"), True)
        self.assertEqual(self.sup.last("update_apply"), dict(cmd="update_apply", version="2"))
        c.system_update["available"]["channel"] = "beta"
        c.answer_confirm(dict(cmd="update_apply", id="2"), True)
        self.authenticate("update_apply", "2")
        self.assertEqual(self.sup.last("update_apply")["token"], "one-task")
        c.answer_confirm(dict(cmd="update_rollback", id="1"), True)
        self.authenticate("update_rollback", "1")
        self.assertEqual(self.sup.last("update_rollback")["token"], "one-task")
        self.assertNotIn("one-task", repr(self.logged))

    def test_incoming_pairing_scopes_the_key_and_cancelled_requests_cannot_return(self):
        c = self.locked()
        pending = {"code": "123456", "fingerprint": "sha256:a"}
        c.on_dev_state({"pair": {"pending": pending}})
        c.dialog_focus()
        self.advance(1)
        self.press("left", "confirm")
        self.authenticate("devmode_pair", "sha256:a")
        self.assertEqual(self.system.last("devmode_pair"),
                         dict(cmd="devmode_pair", accept=True, fingerprint="sha256:a", token="one-task"))
        c.parent_action("once")
        self.authenticate("play_once")
        self.press("home")
        self.reply("parental_games", games=[HIDDEN])
        self.assertFalse(c.parent_view())
        c.parent_action("unlock")
        self.enter()
        self.press("home")
        self.assertEqual(self.sup.cmds()[-1], "parental_lock")
        self.reply("parental_unlock", parental=OPEN)
        self.assertFalse(c.unlocked)
        self.reply("parental_lock", parental=LOCKED)
        c.parent_action("unlock")
        self.enter()
        self.reply("parental_unlock", parental=OPEN)
        self.assertTrue(c.unlocked)
        self.assertFalse(c.pin)

    def test_full_pairing_requires_fresh_pin_during_temporary_unlock(self):
        c = self.c
        c.on_sup(dict(event="parental", parental=OPEN))
        c.on_dev_state({"pair": {"pending": dict(LAPTOP, access="full")}})
        self.assertEqual(c.dialog_view()["focus"], "no")
        self.advance(1)
        self.press("left", "confirm")
        self.assertNotIn("devmode_pair", self.system.cmds())
        self.enter()
        self.assertEqual(self.sup.last("parental_verify")["target"], LAPTOP["fingerprint"])
        self.reply("parental_verify", token="full-once")
        self.assertEqual(self.system.last("devmode_pair"), dict(cmd="devmode_pair", accept=True,
                         access="full", fingerprint=LAPTOP["fingerprint"], n=19, token="full-once"))

    def test_development_pairing_warns_then_requires_pin_even_during_temporary_unlock(self):
        c = self.locked()
        for policy in (LOCKED, OPEN):
            c.on_sup(dict(event="parental", parental=policy))
            c.on_dev_state({"pair": {"pending": LAPTOP}})
            warning = c.dialog_view()
            self.assertEqual(warning["title"], "Approve this laptop for game development")
            self.assertEqual((warning["code"], warning["who"], warning["fingerprint"], warning["focus"]),
                             ("852 701", "Test laptop", "SHA256:abc", "no"))
            for phrase in ("Anyone using this laptop", "downloaded from other people", "game sandbox",
                           "shared internet rules", "shared playtest logs and performance data"):
                self.assertIn(phrase, warning["body"])
            self.assertFalse(c.pin)
            self.advance(1)
            self.press("left", "confirm")
            self.assertFalse(c.dialog_view())
            self.enter()
            self.assertEqual(self.sup.last("parental_verify"),
                             dict(cmd="parental_verify", action="devmode_pair", target="development:SHA256:abc:19",
                                  pin="0123"))
            self.reply("parental_verify", token="for-this-request")
            self.assertEqual(self.system.last("devmode_pair"), dict(cmd="devmode_pair", accept=True,
                             access="development", fingerprint="SHA256:abc", n=19, token="for-this-request"))
            self.assertEqual(c.unlocked, policy["unlocked"])
            c.on_dev_state({"pair": {}})
        self.assertNotIn(LAPTOP["code"], repr(self.logged))
        self.assertNotIn("for-this-request", repr(self.logged))

    def test_development_decline_expiry_and_replacement_do_not_authorize(self):
        c = self.locked()
        for changes in ({"n": None}, {"n": True}, {"n": -1}, {"access": "other"}):
            c.on_dev_state({"pair": {"pending": dict(LAPTOP, **changes)}})
            self.assertFalse(c.dialog_view())
        c.on_dev_state({"pair": {"pending": LAPTOP}})
        c.dialog_focus()
        self.advance(1)
        self.press("left", "confirm")
        self.enter()
        c.on_dev_state({"pair": {"pending": dict(LAPTOP, n=20)}})
        self.assertFalse(c.pin)
        self.assertEqual(c.dialog_view()["focus"], "no")
        self.reply("parental_verify", token="expired")
        self.assertEqual(self.sup.last("parental_end")["token"], "expired")
        self.assertNotIn("devmode_pair", self.system.cmds())
        self.press("back")
        self.assertEqual(self.system.last("devmode_pair"), dict(cmd="devmode_pair", accept=False,
                         access="development", fingerprint="SHA256:abc", n=20))
        self.assertFalse(c.pin)

    def test_laptop_list_is_separate_and_refreshes_without_losing_the_review(self):
        c = self.locked()
        c.open_settings("system")
        self.press("confirm", "down", "down", "down", "confirm", "confirm")
        self.authenticate("keys")
        self.assertEqual(self.system.last("development_keys"), dict(cmd="development_keys", token="one-task"))
        c.on_system(dict(reply_to="development_keys", ok=True, keys=[LAPTOP], keys_revision=7))
        self.assertEqual(c.parent_view()["title"], "Game development laptops")
        self.assertEqual(c.parent_view()["rows"], [dict(name="Test laptop", detail="SHA256:abc")])
        self.press("confirm", "back")
        self.assertNotIn("development_revoke", self.system.cmds())
        self.press("confirm", "confirm")
        self.assertEqual(self.system.last("development_revoke"),
                         dict(cmd="development_revoke", token="one-task", fingerprint=LAPTOP["fingerprint"]))
        c.on_sup(dict(event="parental", parental=LOCKED))
        c.keys_changed({"keys_revision": 8})
        c.on_system(dict(reply_to="development_revoke", ok=True, keys=[], keys_revision=8))
        self.assertTrue(c.review["busy"])
        self.assertFalse(c.parent_view()["warning"])
        c.on_system(dict(reply_to="development_keys", ok=True, keys=[], keys_revision=8))
        self.assertIn("No laptops", c.parent_view()["message"])
        self.assertFalse(c.parent_view()["warning"])
        self.assertFalse(set(self.system.cmds()) & {"devmode_keys", "devmode_revoke"})
        self.press("back")
        self.assertEqual(self.sup.last("parental_end")["token"], "one-task")

    def test_development_works_with_controls_off_including_sleep_and_revocation(self):
        c = self.c
        c.on_dev_state({"pair": {"pending": LAPTOP}})
        c.dialog_focus()
        self.advance(1)
        self.press("left", "confirm")
        self.assertEqual(self.system.last("devmode_pair"), dict(cmd="devmode_pair", accept=True,
                         access="development", fingerprint="SHA256:abc", n=19))
        c.open_settings("system")
        self.press("confirm", "down", "down", "down", "confirm", "confirm")
        c.on_system(dict(reply_to="development_keys", ok=True, keys=[LAPTOP]))
        self.press("confirm", "confirm")
        self.assertIsNone(self.system.last("development_revoke")["token"])
        c.on_system(dict(reply_to="development_revoke", ok=True, keys=[]))
        self.press("back", "down", "confirm")
        self.assertIsNone(self.sup.last("parental_projects")["token"])
        self.assertNotIn("parental_verify", self.sup.cmds())
        self.reply("parental_projects", games=[])
        self.assertIn("No shared Local Dev projects", c.parent_view()["message"])
        self.assertFalse(c.parent_view()["warning"])
        self.reply("library", games=[SHARED], parental=dict(enabled=False, development=True))
        c.do_suspend()
        self.assertEqual(self.sup.last("parental_lock")["reason"], "sleep")
        self.assertFalse(c.review or c.games)

    def test_shared_project_internet_follows_id_independently_of_manifest_and_release(self):
        c = self.locked()
        c.parent_action("projects")
        self.authenticate("manage")
        self.assertEqual(self.sup.last("parental_projects"), dict(cmd="parental_projects", token="one-task"))
        games = [dict(SHARED, default_internet=False), dict(SAFE, id="github:studio/arcade/experiment")]
        self.reply("parental_projects", games=games)
        self.assertEqual(len(c.parent_view()["rows"]), 1)
        self.assertIn("Internet off", c.parent_view()["rows"][0]["detail"])
        self.press("confirm")
        self.assertIn("Allow internet", c.parent_view()["title"])
        self.press("back")
        self.assertNotIn("parental_project_internet", self.sup.cmds())
        self.assertFalse(c.review["online"])
        self.press("confirm", "confirm")
        self.assertEqual(self.sup.last("parental_project_internet"),
                         dict(cmd="parental_project_internet", token="one-task", id=DEV["id"], internet=True))
        self.reply("parental_project_internet", False)
        self.assertTrue(c.parent_view()["warning"])
        self.assertFalse(c.review["online"])
        self.press("confirm", "confirm")
        self.reply("parental_project_internet")
        self.assertEqual(self.sup.cmds().count("parental_projects"), 2)
        self.reply("parental_projects", games=[dict(SHARED, child_internet=True)])
        self.assertIn("Internet on", c.parent_view()["rows"][0]["detail"])
        self.press("confirm", "confirm")
        self.assertFalse(self.sup.last("parental_project_internet")["internet"])
        self.assertNotIn("parental_approve", self.sup.cmds())

    def test_game_info_can_manage_shared_internet_only_when_controls_are_off(self):
        c = self.c
        self.reply("library", games=[dict(SHARED)], parental=dict(enabled=False))
        c.open_game(SHARED["id"])
        self.open_details()
        self.assertIn(("Allow internet", "set_internet"), c.page_actions())
        self.press("confirm")
        self.assertEqual(self.sup.last("set_internet"), dict(cmd="set_internet", id=SHARED["id"], enabled=True))
        self.reply("set_internet", id=SHARED["id"], internet=True)
        self.assertIn(("Block internet", "set_internet"), c.page_actions())
        self.reply("library", games=[dict(SHARED)], parental=OPEN)
        self.assertNotIn("set_internet", dict(c.page_actions()).values())

    def test_shared_project_survives_play_once_then_disappears_on_revocation_or_profile_change(self):
        c = self.locked()
        for end in ("revoke", "profile", "sleep"):
            with self.subTest(end=end):
                self.reply("library", games=[SAFE, SHARED, HIDDEN], parental=dict(LOCKED, development=True))
                c.on_sup(dict(event="state", state="paused", game=HIDDEN["id"]))
                c.on_sup(dict(event="state", state="idle"))
                self.assertEqual({k[1] for k, _ in c.all_items()}, {SAFE["id"], DEV["id"]})
                self.assertEqual([s for s, _ in c.collections()], ["Library", "Local Dev"])
                self.press("down", "start")
                self.assertEqual(c.page_view()["subtitle"], "Local Dev")
                self.assertEqual(c.page_view()["actions"], ["Play", "Details"])
                self.open_details()
                self.assertFalse(c.page_actions())
                self.assertIn(dict(label="Internet", value="Blocked"), c.page_view()["facts"])
                if end == "revoke":
                    c.on_sup(dict(event="parental", parental=LOCKED))
                elif end == "profile":
                    c.on_sup(dict(event="profiles", active="jo", profiles=c.profiles))
                else:
                    c.do_suspend()
                self.assertFalse(c.page or c.page_rec or c.known(DEV["id"]))
                self.assertNotIn("Local Dev", str(c.home_view()))

    def test_profile_change_does_not_name_a_playtest_that_will_disappear(self):
        c = self.locked()
        self.reply("library", games=[SHARED], parental=dict(LOCKED, development=True))
        c.on_sup(dict(event="state", state="paused", game=SHARED["id"]))
        c.choose_profile("jo", "avatar")
        self.assertEqual(c.dialog_view()["title"], "Close the paused game and switch to Jo?")
        self.assertNotIn("Experiment", str(c.dialog_view()))

    def test_setup_reviews_existing_development_laptops_before_approving_games(self):
        c = self.locked()
        c.on_dev_state({"development_keys": 1})
        c.open_review("keys", token="setup", setup=True)
        c.on_system(dict(reply_to="devmode_keys", ok=True, keys=[], keys_revision=1))
        self.assertIn("Review development laptops", c.parent_view()["help"])
        self.press("start")
        self.assertEqual(self.system.last("development_keys"), dict(cmd="development_keys", token="setup"))
        c.on_system(dict(reply_to="development_keys", ok=True, keys=[LAPTOP], keys_revision=1))
        self.assertEqual(c.parent_view()["rows"][0]["name"], LAPTOP["name"])
        self.press("confirm", "confirm")
        c.on_system(dict(reply_to="development_revoke", ok=True, keys=[], keys_revision=2))
        self.press("start")
        self.assertEqual(self.sup.last("parental_games"), dict(cmd="parental_games", token="setup"))

    def test_shared_project_cannot_use_normal_internet_toggle_while_unlocked(self):
        c = self.c
        self.reply("library", games=[SHARED], parental=dict(OPEN, development=True))
        c.open_game(DEV["id"])
        self.open_details()
        self.assertNotIn("Allow internet", c.page_view()["actions"])
        self.press("back", "left", "confirm")
        self.assertEqual(c.launch_cmd, dict(cmd="launch", game=DEV["id"]))
        c.on_sup(dict(event="parental", parental=OPEN))
        self.assertFalse(c.launch_cmd or c.page or c.page_rec)

    def test_restoring_saved_focus_at_startup_keeps_a_live_session(self):
        c = self.locked()
        c.place_saved = c.place()  # Last saved by Sam, now playing as Jo.
        c.profile = None
        self.reply("library", games=[SHARED], parental=dict(LOCKED, development=True))
        self.reply("profiles", active="jo", profiles=c.profiles)
        self.assertEqual(c.profile, "jo")
        self.assertTrue(c.development and c.known(DEV["id"]))

    def test_pad_home_returns_to_library_instead_of_resuming_a_locked_game(self):
        c = self.locked()
        c.on_sup({"event": "state", "state": "paused", "game": "restricted",
                  "parental": dict(LOCKED, resume_locked=True)})
        c.open_game(SAFE["id"])
        home = dict(event="press", action="home", sent="resume", slot=0)
        c.on_input(home)
        self.assertEqual(c.screen, "home")
        self.assertFalse(c.resume_pending)
        self.assertIn("Lift restrictions", c.toasts_said[-1])
        c.on_sup({"event": "parental", "parental": dict(LOCKED, enabled=False, resume_locked=True)})
        c.on_input(home)
        self.assertIn("start it again", c.toasts_said[-1])
        self.assertNotIn("resume", self.sup.cmds())

    def test_profile_grid_only_shows_reachable_actions(self):
        c = self.locked()
        c.open_pmenu()
        self.assertEqual([r["kind"] for r in c.pmenu_view()["rows"]], ["profile", "profile"])
        self.assertEqual(len(c.pmenu_items()), len(c.pmenu_view()["rows"]))

    def test_cached_info_closes_on_expiry_denial_or_relock_during_launch(self):
        c = self.locked()
        for reason in ("exit", "library", "denied", "relock"):
            with self.subTest(reason=reason):
                self.reply("library", games=[SAFE, HIDDEN])
                c.on_sup(dict(event="state", state="paused", game=HIDDEN["id"]))
                c.open_game(HIDDEN["id"])
                self.assertTrue(c.page_rec)
                if reason == "exit":
                    c.on_sup(dict(event="state", state="idle"))
                elif reason == "library":
                    self.reply("library", games=[SAFE])
                elif reason == "denied":
                    self.reply("game", False, id=HIDDEN["id"], error="parent_required")
                else:
                    c.on_sup(dict(event="parental", parental=OPEN))
                    c.on_sup(dict(event="state", state="launching", game=HIDDEN["id"]))
                    c.on_sup(dict(event="parental", parental=LOCKED, reason="screen_off"))
                    c.on_sup(dict(event="state", state="idle"))
                self.assertEqual(c.screen, "home")
                self.assertIsNone(c.page_rec)
                self.assertIsNone(c.page)
                self.assertFalse(c.page_view())

    def test_failed_decision_restores_list_or_previous_permission(self):
        c = self.locked()
        c.parent_action("approve")
        self.authenticate("manage")
        self.reply("parental_games", games=[HIDDEN, dict(SAFE, approved=False)])
        self.assertNotIn("Review", c.parent_view()["help"])
        self.press("confirm", "start", "confirm")
        self.assertEqual(len(c.review["rows"]), 1)
        self.reply("parental_approve", False)
        self.assertEqual(len(c.review["rows"]), 2)
        self.assertNotIn("all", c.review)
        self.press("back")
        c.parent_action("shared")
        self.authenticate("manage")
        self.reply("parental_games", games=[SAFE])
        self.press("x", "confirm")
        self.reply("parental_approve", False)
        self.assertFalse(c.review["online"])
        self.assertFalse(c.review["confirming"])

    def test_setup_does_not_miss_key_changes_while_loading_or_submitting_games(self):
        c = self.locked()
        c.open_review("keys", token="setup", setup=True)
        def reply_keys(revision):
            c.on_system(dict(reply_to="devmode_keys", ok=True, keys=[], keys_revision=revision))
        reply_keys(4)
        self.press("start")
        c.keys_changed({"keys_revision": 4})
        self.assertEqual(c.review["mode"], "approve")
        c.keys_changed({"keys_revision": 5})
        self.reply("parental_games", games=[HIDDEN])
        self.assertEqual(c.review["mode"], "keys")
        reply_keys(5)
        self.press("start")
        self.reply("parental_games", games=[HIDDEN])
        self.press("confirm", "start", "confirm")
        c.keys_changed({"keys_revision": 6})
        self.reply("parental_approve", skipped=[])
        self.assertEqual(c.review["mode"], "keys")
        self.assertEqual(self.system.cmds().count("devmode_keys"), 3)

    def test_stale_update_and_expired_pairings_return_their_grants(self):
        c = self.locked()
        c.system_update = dict(state="ready", eligible=True, available=dict(version="2", channel="beta"))
        c.answer_confirm(dict(cmd="update_apply", id="2"), True)
        c.system_update["available"]["version"] = "3"
        self.authenticate("update_apply", "2")
        self.assertNotIn("update_apply", self.sup.cmds())
        self.assertEqual(self.sup.last("parental_end")["token"], "one-task")
        c.on_dev_state({"pair": {"pending": {"code": "123456", "fingerprint": "sha256:a"}}})
        c.dialog_focus()
        self.advance(1)
        self.press("left", "confirm")
        self.enter()
        c.on_dev_state({"pair": {}})
        self.assertFalse(c.pin)
        self.reply("parental_verify", token="late-pairing")
        self.assertEqual(self.sup.last("parental_end")["token"], "late-pairing")
        self.assertNotIn("devmode_pair", self.system.cmds())
        self.assertEqual(self.sup.cmds().count("parental_end"), 2)
