"""Multiple controllers on the picker and the frozen game's join panel."""
from couchmix_launcher.console import NUMBERING_S
from couchmix_launcher.profiles import GUEST
from test_console import NOW, Base, game

GAME = game("dev:trial", "Time Trial", players=2, multi_profile=True, internet=True)
OTHER = game("dev:kart", "Kart", players=2, multi_profile=True, last_played=NOW)
PEOPLE = [dict(id="sam", name="Sam", avatar=0), dict(id="jo", name="Jo", avatar=1)]


class Players(Base):
    def ready(self, people=PEOPLE, rec=GAME, affinity=None):
        c = self.connect([rec])
        c.boot_checked = True
        c.on_profiles(dict(active="sam", profiles=people, pad_profiles=affinity or {}))
        return c

    def pads(self, *keys):
        self.c.on_input(dict(event="pads", pads=[dict(key=k, slot=i) for i, k in enumerate(keys)]))

    def tap(self, key, *actions):
        for action in actions:
            self.c.on_input(dict(event="press", key=key, action=action))

    def test_default_and_opt_out_launch_as_before(self):
        for people, rec in ((PEOPLE[:1], GAME), (PEOPLE, dict(GAME, multi_profile=False))):
            with self.subTest(people=len(people)):
                c = self.ready(people, rec)
                self.press("confirm")
                self.assertEqual(c.launch_cmd, dict(cmd="launch", game=GAME["id"]))
                self.assertIsNone(c.session_grid)
                c.launch_failed()

    def test_single_controller_uses_active_profile_over_remembered_profile(self):
        c = self.ready(people=PEOPLE[::-1], affinity={"p0": "jo"})
        self.tap("p0", "confirm")
        self.assertIsNone(c.session_grid)
        self.pads("p0", "late")
        c.send_launch()
        self.assertEqual(self.sup.last("launch"), dict(
            cmd="launch", game=GAME["id"], players=[dict(slot=0, profile="sam", key="p0")], spare_keys=[]))
        self.assertEqual(c.profile, "sam")
        self.assertNotIn("players", self.kinds("play")[-1])

    def numbers(self, state, slot):
        """couchmix-input's list: the one controller's number, and the state it's for."""
        self.c.on_input(dict(event="pads", state=state, pads=[dict(key="p0", slot=slot)]))

    def suspended(self, slot):
        c = self.ready()
        c.on_sup(dict(reply_to="library", ok=True, games=[dict(GAME), dict(OTHER)]))
        c.on_sup(dict(event="state", state="paused", game=GAME["id"]))
        self.numbers("paused", slot)
        return c

    def close_and_start(self, slot):
        c = self.suspended(slot)
        self.tap("p0", "right", "confirm", "confirm")
        self.assertEqual(c.switch, ("game", OTHER["id"]))
        return c

    def test_next_game_waits_for_the_controllers_new_number(self):
        """The game that ended had the controller as player 2, or hadn't
        numbered one that came while it was suspended. The supervisor would
        refuse the first, and give the second's place to the one it replaced."""
        idle = dict(event="state", state="idle")
        for slot in (1, None):
            for idle_first in (True, False):
                with self.subTest(slot=slot, idle_first=idle_first):
                    c = self.close_and_start(slot)
                    self.numbers("paused", slot)  # a battery reading, say, while the game closes
                    self.assertIsNone(c.launch_cmd)
                    if idle_first:
                        c.on_sup(idle)
                        self.numbers("paused", slot)  # sent just before
                    else:
                        self.numbers("idle", 0)
                    self.tap("p0", "confirm")
                    self.assertIsNone(c.launch_cmd)
                    if idle_first:
                        self.numbers("idle", 0)
                    else:
                        c.on_sup(idle)
                    self.assertEqual((c.launch_cmd["game"], c.launch_cmd["players"]),
                                     (OTHER["id"], [dict(slot=0, key="p0", profile="sam")]))
                    c.launch_failed()
                    self.advance(NUMBERING_S)
                    self.assertIsNone(c.launch_cmd, "once")

    def test_next_game_starts_when_the_other_ended_before_the_answer(self):
        """It ended by itself while the dialog asked whether to close it."""
        for listed_first in (True, False):
            with self.subTest(listed_first=listed_first):
                c = self.suspended(1)
                self.tap("p0", "right", "confirm")
                c.on_sup(dict(event="state", state="idle"))
                if listed_first:
                    self.numbers("idle", 0)
                self.tap("p0", "confirm")
                c.on_sup(dict(reply_to="quit", ok=False, error="no game"))
                if not listed_first:
                    self.assertIsNone(c.launch_cmd)
                    self.numbers("idle", 0)
                self.assertEqual((c.launch_cmd["game"], c.launch_cmd["players"]),
                                 (OTHER["id"], [dict(slot=0, key="p0", profile="sam")]))
                c.launch_failed()

    def test_next_game_starts_without_new_numbers_after_a_while(self):
        c = self.close_and_start(None)
        c.on_sup(dict(event="state", state="idle"))
        self.assertIsNone(c.launch_cmd)
        self.advance(NUMBERING_S)
        self.assertEqual(c.launch_cmd, dict(cmd="launch", game=OTHER["id"], lead_key="p0"))
        c.launch_failed()
        self.numbers("idle", 0)
        self.assertIsNone(c.launch_cmd, "once")

    def test_an_earlier_switch_does_not_end_the_wait_of_the_next(self):
        c = self.close_and_start(1)
        c.on_sup(dict(event="state", state="idle"))
        self.numbers("idle", 1)
        for state in ("launching", "running", "paused"):
            c.on_sup(dict(event="state", state=state, game=OTHER["id"]))
        self.numbers("paused", 0)
        c.choose(("game", GAME["id"]))
        self.tap("p0", "confirm")
        self.advance(NUMBERING_S - 0.01)
        c.on_sup(dict(event="state", state="idle"))
        self.advance(0.01)
        self.assertIsNone(c.launch_cmd, "the first switch's time is up")
        self.advance(NUMBERING_S - 0.01)
        self.assertEqual(c.launch_cmd["game"], GAME["id"])

    def test_a_game_started_from_elsewhere_ends_the_wait(self):
        c = self.close_and_start(1)
        c.on_sup(dict(event="state", state="idle"))
        c.on_sup(dict(event="state", state="launching", game=GAME["id"]))
        self.advance(NUMBERING_S)
        self.assertEqual((c.switch, c.launch_cmd), (None, None))

    def test_nothing_opens_over_the_wait_for_new_numbers(self):
        offer = dict(state="prompt", title="Couchmix restarted after a service error.")
        for due in (dict(hardware=dict(bench_needed=True)), dict(setup_wanted=True),
                    dict(boot_offer=offer, boot_checked=True, report_policy_known=True)):
            with self.subTest(due=due):
                self.setUp()
                c = self.close_and_start(1)
                for name, value in due.items():
                    setattr(c, name, value)
                c.on_sup(dict(event="state", state="idle"))
                self.assertEqual((c.screen, c.setup, c.current_report()), ("home", None, None))
                self.numbers("idle", 0)
                self.assertEqual((c.screen, c.launch_cmd["game"]), ("home", OTHER["id"]))
                c.launch_failed()
                self.assertEqual(c.current_report(), due.get("boot_offer"))

    def test_play_once_over_a_suspended_game_waits_for_the_new_number(self):
        c = self.suspended(1)
        c.open_review("once", token="grant", game=dict(OTHER, id="github:me/kart/kart", tag="v1", asset_id=7))
        self.press("confirm", "confirm")
        c.on_sup(dict(event="state", state="idle"))
        self.assertIsNone(c.launch_cmd)
        self.numbers("idle", 0)
        self.assertEqual((c.launch_cmd["token"], c.launch_cmd["players"]),
                         ("grant", [dict(slot=0, key="p0", profile="sam")]))

    def test_a_game_started_right_after_switching_profile_is_the_new_ones(self):
        c = self.ready()
        for chosen, profile in (("jo", "jo"), (GUEST, None)):
            c.send_profile(chosen)
            self.tap("p0", "confirm")
            self.assertEqual(c.launch_cmd["players"], [dict(slot=0, key="p0", profile=profile)])
            c.launch_failed()

    def test_single_controller_plays_as_guest_when_guest_is_active(self):
        c = self.ready(affinity={"p0": "jo"})
        c.on_profiles(dict(active=None, profiles=PEOPLE))
        self.tap("p0", "confirm")
        self.assertIsNone(c.session_grid)
        c.send_launch()
        self.assertEqual(self.sup.last("launch"), dict(
            cmd="launch", game=GAME["id"], players=[dict(slot=0, profile=None, key="p0")], spare_keys=[]))
        c.on_sup(dict(reply_to="launch", ok=False, error="bad_request"))
        c.open_review("once", token="grant", game=dict(GAME, id="github:me/trial/trial", tag="v1", asset_id=7))
        self.assertIn("Play offline as Guest", c.parent_view()["note"])

    def test_picker_offers_guest_first_when_guest_is_active(self):
        """To the controller that pressed Play, and to any that nobody has used."""
        c = self.ready(affinity={"p0": "jo", "p1": "sam"})
        c.on_profiles(dict(active=None, profiles=PEOPLE))
        self.pads("p0", "p1", "p2")
        self.tap("p1", "confirm")
        self.assertEqual(c.session_grid.cursors, {"p0": "jo", "p1": None, "p2": None})
        self.press("back")
        self.pads()
        self.press("confirm")  # a keyboard
        self.assertEqual(c.session_grid.cursors, {None: None})

    def test_a_controller_that_joins_a_guests_game_starts_on_guest(self):
        c = self.ready()
        c.on_profiles(dict(active=None, profiles=PEOPLE))
        c.on_sup(dict(event="state", state="paused", game=GAME["id"], gate_new_pads=True, max_players=2,
                      mounted_profiles=["sam", "jo"], session_players=[dict(slot=0, key="p0", profile=None)],
                      pause_reason="player_join", pending_pads=[dict(key="new")]))
        self.assertEqual(c.session_grid.cursors, {"new": None})

    def test_the_controller_that_asked_keeps_its_place_while_a_game_closes(self):
        """Another controller's press meanwhile changes nothing."""
        two = [dict(key="p0", slot=0), dict(key="p1", slot=1)]
        for people, active in ((PEOPLE[:1], "sam"), (PEOPLE, None)):
            with self.subTest(active=active):
                c = self.ready(people, affinity={"p0": "jo", "p1": "sam"})
                c.on_profiles(dict(active=active, profiles=people))
                c.on_sup(dict(reply_to="library", ok=True, games=[dict(GAME), dict(OTHER)]))
                c.on_sup(dict(event="state", state="paused", game=GAME["id"]))
                c.on_input(dict(event="pads", state="paused", pads=two))
                self.tap("p1", "right", "confirm", "left", "confirm")
                self.tap("p0", "down")
                c.on_sup(dict(event="state", state="idle"))
                c.on_input(dict(event="pads", state="idle", pads=two))
                if active:
                    self.assertEqual(c.launch_cmd, dict(cmd="launch", game=OTHER["id"], lead_key="p1"))
                    c.launch_failed()
                else:
                    self.assertEqual(c.session_grid.cursors, {"p0": "jo", "p1": None})

    def test_game_info_launch_with_one_controller_outside_slot_zero(self):
        c = self.ready()
        c.on_input(dict(event="pads", pads=[dict(key="p2", slot=2)]))
        self.tap("p2", "start", "confirm")
        self.assertIsNone(c.session_grid)
        self.assertEqual(c.launch_cmd["players"], [dict(slot=2, profile="sam", key="p2")])

    def test_keyboard_without_controllers_can_choose_guest(self):
        c = self.ready()
        self.pads()
        self.press("confirm")
        self.assertEqual(c.screen, "session_players")
        self.press("right", "right", "confirm")
        self.assertEqual(c.launch_cmd["players"], [dict(slot=0, profile=None)])
        self.assertEqual(c.launch_cmd["spare_keys"], [])

    def test_hotplug_and_spare_pad_do_not_block_lock_in(self):
        c = self.ready()
        self.pads("p0", "p1")
        self.press("confirm")
        self.assertIn("profile names", c.session_view()["disclosure"])
        self.assertIn("another controller", c.session_view()["hint"])
        self.pads("p0", "p1", "p2")
        self.assertEqual(c.session_view()["slots"], [0, 1, 2])
        self.tap("p0", "right", "confirm")
        self.assertFalse(c.launch_cmd)
        self.tap("p1", "confirm")
        self.assertIn("already chose", c.toasts_said[-1])
        self.tap("p2", "left", "left", "confirm")
        self.assertTrue(c.session_view()["ready"])
        self.tap("p1", "confirm")
        self.assertIn("Full", c.toasts_said[-1])
        self.tap("p0", "back", "right", "confirm", "confirm")
        self.assertEqual(c.launch_cmd["players"], [dict(key="p0", slot=0, profile=None),
                                                   dict(key="p2", slot=2, profile="sam")])
        self.pads("p0", "p1", "p2", "late")
        c.send_launch()
        self.assertEqual(self.sup.last("launch")["spare_keys"], ["p1"])
        self.assertNotIn("spare_keys", self.kinds("play")[-1])

    def test_solo_after_disconnect_or_failed_launch_can_move_and_cancel(self):
        c = self.ready()
        self.pads("p0", "p1")
        self.press("confirm", "confirm")
        self.assertTrue(c.session_grid.locked)
        self.pads("p0")
        self.press("right")
        self.assertEqual(c.session_grid.cursors["p0"], "jo")
        self.sup.up = False
        self.press("confirm", "left")
        self.assertEqual(c.session_grid.cursors["p0"], "sam")
        self.press("back")
        self.assertEqual(c.screen, "home")

    def test_project_internet_discloses_target_setting_and_library_uses_override(self):
        c = self.ready(rec=dict(GAME, internet=False, default_internet=True))
        self.pads("p0", "p1")
        self.press("confirm")
        self.assertFalse(c.session_view()["disclosure"])
        self.press("back")
        for current in (False, True):
            c.open_review("projects", token="grant", game=dict(GAME, child_internet=current))
            self.press("confirm")
            self.assertEqual("profile names" in c.parent_view()["note"], not current)
            self.press("back", "back")

    def test_home_picker_prioritizes_waiting_pad_and_lets_another_spare_take_over(self):
        c = self.ready()
        c.on_sup(dict(event="state", state="paused", game=GAME["id"], gate_new_pads=True, max_players=4,
                      mounted_profiles=["sam", "jo"], session_players=[
                          dict(slot=i, key=f"p{i}", profile="sam" if i == 0 else None) for i in range(3)],
                      pending_pads=[dict(key="new")], unassigned_pads=[dict(key="spare"), dict(key="new")]))
        c.open_players()
        self.assertEqual(c.session_grid.slots, {"new": 3})
        self.tap("spare", "right")
        self.assertEqual(c.session_grid.slots, {"spare": 3})
        self.tap("new", "confirm")
        self.assertIsNone(self.sup.last("assign_player"))
        self.tap("new", "confirm")
        self.assertEqual(self.sup.last("assign_player"), dict(cmd="assign_player", key="new", profile="jo"))

    def test_reconnect_hands_a_new_controller_to_the_player_picker(self):
        c = self.ready()
        c.on_sup(dict(event="state", state="running", game=GAME["id"]))
        state = dict(event="state", state="paused", game=GAME["id"], gate_new_pads=True, max_players=2,
                     mounted_profiles=["sam", "jo"], session_players=[dict(slot=0, key="p0", profile="sam")])
        lost = dict(state, pause_reason="pad_lost", lost_pad=dict(key="p0", slot=0, why="removed"))
        c.on_sup(lost)
        c.on_input(dict(event="pads", pads=[dict(key="new", slot=None)]))
        self.assertFalse(c.pairing_view()["ready"], "an unassigned spare can't play")
        c.on_sup(dict(lost, pending_pads=[dict(key="new")]))
        self.assertTrue(c.pairing_view()["ready"])
        self.tap("new", "confirm")
        self.assertTrue(c.resume_pending)
        c.on_sup(dict(state, pause_reason="player_join", pending_pads=[dict(key="new")]))
        self.assertEqual((c.look(), c.screen, c.resume_pending), ("overlay", "session_players", False))
        self.assertIsNone(c.lost_pad)
        self.assertIsNone(c.pair_session)
        self.assertEqual(c.session_grid.slots, {"new": 1})
        self.tap("new", "confirm")
        self.advance(1)
        self.assertEqual(self.sup.last("assign_player"), dict(cmd="assign_player", key="new", profile="jo"))

    def test_pairing_or_cancelled_pad_ack_cannot_leave_an_invisible_overlay(self):
        c = self.ready()
        state = dict(event="state", state="paused", game=GAME["id"], gate_new_pads=True, max_players=2,
                     mounted_profiles=["sam", "jo"], session_players=[dict(slot=0, key="p0", profile="sam")])
        c.on_sup(dict(state, pause_reason="player_join", pending_pads=[dict(key="new")]))
        self.assertEqual(c.look(), "overlay")
        c.open_pairing("no_controller")
        self.assertEqual(self.sup.last("home"), dict(cmd="home"))
        c.on_sup(state)
        c.close_pairing("home")
        c.resume_pending = True
        c.on_sup(dict(state, waiting_for_pads=True))
        self.assertEqual(c.look(), "clear")
        self.press("home")
        self.assertEqual(self.sup.last("home"), dict(cmd="home"))
        c.on_sup(state)
        self.assertFalse(c.resume_pending)
        self.assertEqual(c.look(), "content")
        c.resume_pending = True
        c.on_sup(dict(state, pause_reason="player_join", pending_pads=[]))
        c.on_sup(state)
        self.assertFalse(c.resume_pending)
        self.assertEqual(c.look(), "content")

    def test_guests_are_shareable_and_a_pad_that_changes_slots_must_confirm_again(self):
        c = self.ready()
        self.pads("a", "b")
        self.press("confirm")
        self.tap("a", "right", "right", "confirm")
        self.pads("b", "a", "c")
        self.tap("b", "start")
        self.assertFalse(c.launch_cmd)
        self.tap("a", "confirm")
        self.tap("b", "right", "confirm", "start")
        self.assertEqual(c.launch_cmd["players"], [dict(key="b", slot=0, profile=None),
                                                   dict(key="a", slot=1, profile=None)])

    def test_play_once_with_one_controller_names_and_uses_active_profile(self):
        c = self.ready()
        rec = dict(GAME, id="github:me/trial/trial", tag="v1", asset_id=7, default_internet=True)
        c.open_review("once", token="grant", game=rec)
        self.assertIn("Play offline as Sam", c.parent_view()["note"])
        self.press("confirm", "confirm")
        self.assertIsNone(c.session_grid)
        c.send_launch()
        cmd = self.sup.last("parental_play_once")
        self.assertEqual(cmd, dict(cmd="parental_play_once", token="grant", id=rec["id"], tag="v1",
                                   asset_id=7, players=[dict(slot=0, key="p0", profile="sam")], spare_keys=[]))
        self.assertNotIn("grant", repr(self.logged))
        c.on_sup(dict(reply_to="parental_play_once", ok=False, error="pads_changed"))
        self.assertEqual(self.sup.last("parental_end"), dict(cmd="parental_end"))

    def test_play_once_retries_on_pad_swap_and_revokes_on_cancel(self):
        c = self.ready()
        self.pads("p0", "p1")
        rec = dict(GAME, id="github:me/trial/trial", tag="v1", asset_id=7, default_internet=True)
        c.open_review("once", token="grant", game=rec)
        self.assertIn("Choose players", c.parent_view()["note"])
        self.press("confirm", "confirm")
        self.assertEqual(c.screen, "session_players")
        self.assertFalse(c.session_view()["disclosure"])
        self.press("confirm", "start")
        c.send_launch()
        self.assertEqual(self.sup.last("parental_play_once")["spare_keys"], ["p1"])
        c.on_sup(dict(reply_to="parental_play_once", ok=False, error="pads_changed"))
        self.assertIn("Controllers changed", c.toasts_said[-1])
        self.press("back")
        self.assertEqual(c.screen, "home")
        self.assertEqual(self.sup.last("parental_end"), dict(cmd="parental_end", token="grant"))

    def test_per_target_save_flags_confirmation_and_disclosures(self):
        c = self.ready()
        c.open_game(GAME["id"])
        self.assertIn("profile names", c.page_view()["disclosure"])
        c.on_sup(dict(event="saved", game=GAME["id"], profiles=["jo"], shared=False))
        self.assertFalse(c.page_rec.get("has_save") or c.page_rec.get("has_shared_save"))
        c.on_sup(dict(event="saved", game=GAME["id"], profiles=[], shared=True))
        self.assertFalse(c.page_rec.get("has_save"))
        self.open_details()
        self.assertIn(("Clear shared data", "clear_shared_save"), c.page_actions())
        c.on_sup(dict(event="saved", game=GAME["id"], profiles=["sam"], shared=False))
        c.game_action("clear_shared_save")
        self.assertEqual(c.dialog_view()["focus"], "no")
        self.press("left", "confirm")
        self.assertEqual(self.sup.last("clear_shared_save")["id"], GAME["id"])
        c.on_sup(dict(reply_to="clear_shared_save", ok=True))
        self.assertFalse(c.page_rec["has_shared_save"])
        self.assertTrue(c.page_rec["has_save"])
        c.on_sup(dict(event="saved", game=GAME["id"], profiles=[], shared=True))
        c.controls = True
        self.assertNotIn(("Clear shared data", "clear_shared_save"), c.page_actions())
        c.confirm = dict(cmd="delete_profile", id="jo", name="Jo")
        self.assertIn("leaderboards", c.dialog_view()["body"])
        c.confirm = None
        rec = dict(GAME, id="github:me/trial/trial", tag="v1", asset_id=7, default_internet=True)
        c.open_review("allow", game=rec)
        self.press("x")
        self.assertIn("profile names", c.parent_view()["note"])

    def test_resume_intercepted_by_fifo_and_home_cancels_pending_answer(self):
        c = self.ready()
        state = dict(event="state", state="paused", game=GAME["id"], gate_new_pads=True, max_players=4,
                     mounted_profiles=["sam", "jo"], session_players=[dict(slot=0, key="p0", profile="sam")],
                     pending_pads=[dict(key="a"), dict(key="b")], unassigned_pads=[dict(key="a"), dict(key="b")])
        c.on_sup(state)
        self.press("confirm")
        self.assertTrue(c.resume_pending)
        c.on_sup(dict(state, pause_reason="player_join"))
        self.assertEqual((c.look(), c.screen, c.resume_pending), ("overlay", "session_players", False))
        self.assertIn("1 more", c.session_view()["hint"])
        self.tap("b", "confirm")
        self.assertIsNone(self.sup.last("assign_player"))
        self.tap("a", "confirm")
        self.assertEqual(self.sup.last("assign_player"), dict(cmd="assign_player", key="a", profile="jo"))
        state.update(pending_pads=[dict(key="b")], unassigned_pads=[dict(key="b")])
        state["session_players"].append(dict(slot=1, key="a", profile="jo"))
        c.on_sup(dict(state, pause_reason="player_join"))
        self.assertEqual(c.session_grid.cursors, {"b": None})
        self.tap("b", "back")
        self.assertTrue(c.session_view()["fading"])
        self.press("home")
        self.assertIsNotNone(self.sup.last("home"))
        c.on_sup(state)
        self.advance(1)
        self.assertIsNone(self.sup.last("dismiss_pad_join"))
        self.assertEqual((c.look(), c.screen), ("content", "home"))

    def test_one_profile_multi_profile_launch_from_slot1_sends_lead_key(self):
        c = self.ready(people=PEOPLE[:1])
        self.pads("p0", "p1")
        self.tap("p1", "confirm")
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": GAME["id"], "lead_key": "p1"})
        c.launch_cmd = None
        # With 2+ profiles, multi_profile opens the picker instead of attaching lead_key.
        c2 = self.ready(people=PEOPLE)
        self.pads("p0", "p1")
        self.tap("p1", "confirm")
        self.assertEqual(c2.screen, "session_players")
        self.assertIsNone(c2.launch_cmd)
