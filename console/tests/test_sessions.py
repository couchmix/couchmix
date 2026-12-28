"""Live session contract at the supervisor socket and inside a real jail."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time
import unittest

from game_fixture import set_fake_mode
from test_library_supervisor import Base
from runner import jail


class SessionBase(Base):
    def sup_env(self):
        return {"XDG_RUNTIME_DIR": self.root, "WAYLAND_DISPLAY": ""}

    def ok(self, cmd, **kw):
        reply = self.c.call(cmd, **kw)
        self.assertTrue(reply["ok"], reply)
        return reply


class Sessions(SessionBase):
    def setUp(self):
        super().setUp()
        self.game_id = self.install(manifest={"players": 4, "multi_profile": True})
        self.ok("set_pads", pads={"0": "pad-A", "2": "pad-C"})

    def start(self, **kw):
        mark = self.c.mark()
        self.ok("launch", id=self.game_id, **kw)
        self.assertIsNotNone(self.c.wait_event("state", mark, state="running"))
        end = time.monotonic() + 3
        while not self.starts() and time.monotonic() < end:
            time.sleep(.01)
        self.binds = self.starts()[-1]["binds"]
        self.path = Path(self.binds["/run/couchmix/session"], "session.json")
        return json.loads(self.path.read_bytes())

    def stop(self):
        mark = self.c.mark()
        self.ok("quit")
        self.ended(mark)
        self.assertFalse(self.path.parent.exists())

    def test_default_assignments_and_guest_hotplug(self):
        snap = self.start()
        self.assertEqual([(p["slot"], p["id"]) for p in snap["players"]], [(0, "default"), (2, None)])
        before = self.path.stat().st_ino
        mark = self.c.mark()
        self.ok("pad_join_pending", key="pad-B")
        self.assertIsNotNone(self.c.wait_event("accept_pad", mark, key="pad-B", slot=1))
        self.assertNotEqual(before, self.path.stat().st_ino)
        snap = json.loads(self.path.read_bytes())
        self.assertEqual((snap["generation"], snap["players"][1]["kind"]), (2, "guest"))
        self.assertEqual([p["slot"] for p in self.ok("status")["session_players"]], [0, 1, 2])
        self.assertEqual(self.ok("status")["state"], "running")
        self.assertFalse(self.c.events("state", mark, state="paused"))
        self.stop()

    def test_everyone_is_a_guest_while_guest_is_active(self):
        leo = self.ok("add_profile", name="Leo")["id"]
        self.ok("set_profile", id=None)
        for players in ({}, dict(players=[dict(slot=0, key="pad-A", profile=None)], spare_keys=[])):
            with self.subTest(**players):
                snap = self.start(**players)
                self.assertEqual({p["id"] for p in snap["players"]}, {None})
                self.assertIsNone(snap["primary_profile"])
                self.assertNotIn("/save", self.binds)
                self.assertIn("/saves/" + leo, self.binds)  # someone may still join as themselves
                self.assertIsNone(self.ok("status")["profile"])
                self.stop()
        for pid in ("default", leo):
            self.ok("set_profile", id=pid)
            self.assertEqual(self.game(self.game_id)["play_count"], 0)

    def test_validate_before_launch(self):
        for players, code in [
            ([dict(slot=0, key="swapped", profile=None)], "pads_changed"),
            ([dict(slot=1, key=None, profile=None)], "pads_changed"),
            ([dict(slot=0, profile="default"), dict(slot=1, profile="default")], "bad_request"),
            ([dict(slot=0, profile=None), dict(slot=0, profile=None)], "bad_request"),
            ([dict(slot=True, profile=None)], "bad_request"), ([dict(slot=4, profile=None)], "bad_request"),
            ([dict(slot=1, profile="missing")], "bad_request"), ([], "bad_request"),
        ]:
            with self.subTest(players=players):
                self.assertEqual(self.c.call("launch", id=self.game_id, players=players)["error"], code)
                self.assertEqual(self.ok("status")["state"], "idle")
        self.assertEqual(self.starts(), [])

    def test_new_controller_numbers_count_for_a_launch_sent_after_them(self):
        """Also when a busy supervisor reads the launch along with an earlier
        command, before it has looked for the numbers."""
        pads, busy = self.sup.client(), self.sup.client()
        pads.call("status", makes_pads=True)
        pid, mark = self.sup.proc.pid, self.c.mark()
        os.kill(pid, signal.SIGSTOP)
        try:
            os.waitid(os.P_PID, pid, os.WSTOPPED)
            # Both are waiting when it goes on, and the first keeps it busy.
            busy.sock.sendall(b"x\n" * 30000)
            self.c.sock.sendall(b'{"cmd": "library"}\n')
        finally:
            os.kill(pid, signal.SIGCONT)
        self.assertIsNotNone(busy.wait(lambda m: m.get("error") == "bad json"))
        for client, msg in ((pads, dict(cmd="set_pads", pads={"0": "pad-C"})),
                            (self.c, dict(cmd="launch", id=self.game_id,
                                          players=[dict(slot=0, key="pad-C", profile="default")]))):
            client.sock.sendall(json.dumps(msg).encode() + b"\n")
        self.assertIsNotNone(self.c.wait_event("state", mark, state="launching"))
        pads.call("pads_ready", pads=[])
        self.assertIsNotNone(self.c.wait_event("state", mark, state="running"))
        self.assertEqual(self.ok("status")["session_players"], [dict(slot=0, key="pad-C", profile="default")])
        self.ok("quit")
        self.ended(mark)

    def test_only_spares_visible_at_confirmation_skip_the_join_prompt(self):
        self.ok("add_profile", name="Leo")
        # The picker showed A and C. B woke before the launch request arrived.
        self.ok("set_pads", pads={"0": "pad-A", "1": "pad-B", "2": "pad-C"})
        self.start(players=[dict(slot=0, key="pad-A", profile="default")], spare_keys=["pad-C"])
        self.assertEqual(self.ok("status")["waiting_keys"], ["pad-C"])
        self.ok("pad_join_pending", key="pad-C")
        self.assertEqual(self.ok("status")["state"], "running")
        self.ok("pad_join_pending", key="pad-B")
        self.assertEqual(self.ok("status")["pending_pad"]["key"], "pad-B")
        self.stop()

    def test_a_pad_that_wakes_as_the_only_one_starts_a_game_gets_the_join_prompt(self):
        self.ok("add_profile", name="Leo")
        self.ok("set_pads", pads={"0": "pad-A", "1": "pad-B"})
        self.start(players=[dict(slot=0, key="pad-A", profile="default")], spare_keys=[])
        self.assertEqual(self.ok("status")["waiting_keys"], [])
        self.ok("pad_join_pending", key="pad-B")
        self.assertEqual(self.ok("status")["pending_pad"]["key"], "pad-B")
        self.stop()

    def test_keyboard_launch_cannot_take_a_pad_that_woke_after_confirmation(self):
        players = [dict(slot=0, profile="default")]
        for spares in ("pad-C", [None], [""] * 5):
            result = self.c.call("launch", id=self.game_id, players=players, spare_keys=spares)
            self.assertEqual(result["error"], "bad_request")
        result = self.c.call("launch", id=self.game_id, players=players, spare_keys=[])
        self.assertEqual(result["error"], "pads_changed")
        self.ok("set_pads", pads={})
        self.start(players=players, spare_keys=[])
        self.assertEqual(self.ok("status")["assigned_slots"], {"0": None})
        self.stop()

    def test_resume_waits_for_auto_join_without_a_picker(self):
        self.start()
        self.assertEqual(self.c.call("assign_player", key="early", profile=None)["error"], "bad_request")
        self.ok("home")
        pads = self.sup.client()
        token = pads.call("status", makes_pads=True)["pad_session"]
        self.assertFalse(pads.call("pad_join_pending", key="wrong", pad_session="stale")["ok"])
        self.assertTrue(pads.call("pad_join_pending", key="ready", pad_session=token)["ok"])
        self.ok("resume")
        status = self.ok("status")
        self.assertEqual(status["state"], "paused")
        self.assertTrue(status["waiting_for_pads"])
        self.assertIsNone(status["pause_reason"])
        self.assertIsNone(status["pending_pad"])
        self.assertTrue(pads.call("pad_accepted", key="ready", slot=1, pad_session=token)["ok"])
        self.assertEqual(self.ok("status")["state"], "running")
        self.stop()

    def test_controller_loss_only_for_a_player_then_resume_handles_newcomers(self):
        self.ok("add_profile", name="Leo")
        self.start(players=[dict(slot=0, key="pad-A", profile="default")])
        self.assertFalse(self.ok("pad_lost", slot=2, key="pad-C", why="removed")["paused"])
        self.assertTrue(self.ok("pad_lost", slot=0, key="pad-A", why="removed")["paused"])
        self.ok("pad_join_pending", key="pad-B")
        status = self.ok("status")
        self.assertEqual(status["pause_reason"], "pad_lost")
        self.assertEqual(status["lost_pad"]["slot"], 0)
        self.assertIsNone(status["pending_pad"])
        self.ok("resume")
        status = self.ok("status")
        self.assertEqual((status["state"], status["pause_reason"]), ("paused", "player_join"))
        self.assertNotIn("lost_pad", status)
        self.assertEqual(status["pending_pad"]["key"], "pad-B")
        self.ok("dismiss_pad_join", key="pad-B")
        self.assertEqual(self.ok("status")["state"], "running")
        self.stop()

    def test_guest_arrivals_before_and_after_spawn_keep_their_order(self):
        set_fake_mode(self.root, "slow_start")
        pads = self.sup.client()
        pads.call("status", makes_pads=True)
        mark = self.c.mark()
        self.c.sock.sendall(b'{"cmd":"launch","game":"dev:game"}\n')
        self.assertIsNotNone(self.c.wait_event("state", mark, state="launching"))
        self.assertTrue(pads.call("pad_join_pending", key="first")["ok"])
        pads.call("pads_ready", pads=[])
        deadline = time.monotonic() + 3
        while not self.starts() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(self.starts())
        self.assertEqual(pads.call("status")["state"], "launching")
        self.assertTrue(pads.call("pad_join_pending", key="second")["ok"])
        self.assertIsNotNone(self.c.wait_event("accept_pad", mark, key="second", slot=3))
        self.assertEqual([(p["key"], p["slot"]) for p in self.c.events("accept_pad", mark)],
                         [("first", 1), ("second", 3)])
        self.assertFalse(self.c.events("state", mark, state="paused"))
        self.ok("quit")

    def test_join_and_history(self):
        leo = self.ok("add_profile", name="Leo", avatar=1)["id"]
        sam = self.ok("add_profile", name="Sam")["id"]
        snap = self.start(players=[dict(slot=2, profile=None, key="pad-C"), dict(slot=0, profile=leo, key="pad-A")])
        self.assertEqual(self.binds["/save"], self.binds["/saves/" + leo])
        self.assertIn("/saves/" + sam, self.binds)
        self.assertEqual(snap["primary_profile"], leo)
        self.assertEqual(snap["players"][0]["avatar"], "cat")
        self.assertEqual([p["slot"] for p in snap["players"]], [0, 1])
        self.assertEqual([p["name"] for p in snap["players"]], ["Leo", "Guest"])
        self.assertEqual(self.ok("profiles")["pad_profiles"]["pad-A"], leo)
        self.assertEqual(self.ok("status")["profile"], "default")
        time.sleep(.15)
        self.ok("pad_join_pending", key="pad-B")
        status = self.ok("status")
        self.assertEqual((status["state"], status["pause_reason"]), ("paused", "player_join"))
        self.assertEqual(self.c.call("delete_profile", id=sam)["error"], "game")
        self.assertEqual(self.c.call("clear_shared_save", id=self.game_id)["error"], "running")
        late = self.ok("add_profile", name="Pat")["id"]
        for pid in (late, leo):
            self.assertFalse(self.c.call("assign_player", key="pad-B", profile=pid)["ok"])
        mark = self.c.mark()
        self.ok("assign_player", key="pad-B", profile="default")
        self.assertEqual(self.c.wait_event("accept_pad", mark)["slot"], 2)
        self.assertEqual(self.ok("status")["state"], "running")
        data = json.loads(self.path.read_bytes())
        self.assertEqual(data["players"][2]["id"], "default")
        self.assertEqual((data["generation"], data["primary_profile"]), (2, leo))
        self.stop()
        active = self.game(self.game_id)
        self.assertEqual(active["play_count"], 1)
        self.ok("set_profile", id=leo)
        joining = self.game(self.game_id)
        self.assertEqual(joining["play_count"], 1)
        self.assertGreater(joining["playtime_s"] - active["playtime_s"], .1)
        self.ok("set_profile", id=sam)
        self.assertEqual(self.game(self.game_id)["play_count"], 0)
        self.assertNotIn("Leo", json.dumps(self.sup.events()))

    def test_queued_at_launch_and_while_paused(self):
        self.ok("add_profile", name="Leo")
        pads = self.sup.client()
        pads.call("status", makes_pads=True)
        mark = self.c.mark()
        self.c.sock.sendall(b'{"cmd":"launch","game":"dev:game"}\n')
        self.assertIsNotNone(self.c.wait_event("state", mark, state="launching"))
        pads.call("pad_join_pending", key="first")
        pads.call("pads_ready", pads=[])
        self.assertIsNotNone(self.c.wait_event("state", mark, state="paused", pause_reason="player_join"))
        self.ok("pad_join_pending", key="second")
        self.ok("pad_join_pending", key="second")
        self.ok("dismiss_pad_join", key="first")
        self.assertEqual(self.ok("status")["pending_pad"]["key"], "second")
        self.ok("home")
        self.ok("pad_join_pending", key="third")
        self.assertIsNone(self.ok("status")["pause_reason"])
        self.ok("resume")
        status = self.ok("status")
        self.assertEqual([p["key"] for p in status["pending_pads"]], ["second", "third"])
        self.ok("pad_join_cancelled", key="second")
        self.assertEqual(self.ok("status")["pending_pad"]["key"], "third")
        self.ok("dismiss_pad_join", key="third")
        self.ok("pad_join_cancelled", key="first")
        self.ok("pad_join_pending", key="first")
        self.assertEqual(self.ok("status")["state"], "running")
        self.ok("home")
        self.ok("assign_player", key="first", profile=None)
        self.ok("pad_accepted", key="first", slot=1)
        self.assertEqual(self.ok("status")["state"], "paused")
        self.ok("resume")
        self.assertEqual(self.ok("status")["assigned_slots"]["1"], "first")
        self.ok("quit")

    def test_sparse_picker_launch_compacts_from_slot_0_after_strict_validation(self):
        leo = self.ok("add_profile", name="Leo")["id"]
        self.ok("set_pads", pads={"0": "pad-A", "1": "pad-B", "2": "pad-C"})
        # Wrong slot for pad-B still fails strict validation before compaction.
        self.assertEqual(
            self.c.call("launch", id=self.game_id, players=[dict(slot=0, key="pad-B", profile=leo)],
                        spare_keys=["pad-A"])["error"],
            "pads_changed",
        )
        # Valid solo player on slot 1 compacts to slot 0 (/dev/input/event0).
        snap = self.start(players=[dict(slot=1, key="pad-B", profile=leo)], spare_keys=["pad-A", "pad-C"])
        self.assertEqual([(p["slot"], p["device"], p["id"]) for p in snap["players"]],
                         [(0, "/dev/input/event0", leo)])
        self.assertEqual(self.ok("status")["assigned_slots"], {"0": "pad-B"})
        self.stop()

    def test_lead_key_promotes_launching_pad_for_single_profile_and_regular_games(self):
        # 1-profile multi_profile game launched with lead_key on slot 2 -> promoted to slot 0 as active profile.
        snap = self.start(lead_key="pad-C")
        self.assertEqual([(p["slot"], p["id"]) for p in snap["players"]], [(0, "default"), (1, None)])
        self.assertEqual(self.ok("status")["assigned_slots"], {"0": "pad-C", "1": "pad-A"})
        self.stop()

        # Regular (non-multi_profile) game launched with lead_key -> rotates slots and broadcasts them on launching.
        regular = self.install(slug="solo", manifest={"players": 2, "multi_profile": False})
        self.ok("set_pads", pads={"0": "pad-A", "1": "pad-B"})
        mark = self.c.mark()
        self.ok("launch", id=regular, lead_key="pad-B")
        launching = self.c.wait_event("state", mark, state="launching")
        self.assertIsNotNone(launching)
        self.assertEqual(launching["slots"], {"0": {"key": "pad-B", "connected": True},
                                              "1": {"key": "pad-A", "connected": True}})
        self.assertIsNotNone(self.c.wait_event("state", mark, state="running"))
        self.ok("quit")
        self.ended(mark)

    def test_resume_takeover_rebinds_slot_0_in_multi_profile_and_regular_games(self):
        # 1-profile multi-profile: spare pad-B joins as Guest in slot 1; resuming with pad-B
        # swaps it into slot 0 (with default profile) and moves absent pad-A to Guest slot 1.
        pads = self.sup.client()
        pads.call("status", makes_pads=True)
        self.ok("set_pads", pads={"0": "pad-A", "1": "pad-B"})
        mark = self.c.mark()
        self.c.sock.sendall(json.dumps({"cmd": "launch", "id": self.game_id}).encode() + b"\n")
        self.assertIsNotNone(self.c.wait_event("state", mark, state="launching"))
        pads.call("pads_ready", pads=[])
        self.assertIsNotNone(self.c.wait_event("state", mark, state="running"))
        self.assertEqual(self.ok("status")["session_players"], [
            dict(slot=0, key="pad-A", profile="default"),
            dict(slot=1, key="pad-B", profile=None),
        ])
        self.ok("home")
        rmark = self.c.mark()
        resumer = self.sup.client()
        m1 = resumer.mark()
        resumer.sock.sendall(json.dumps({"cmd": "resume", "lead_key": "pad-B"}).encode() + b"\n")
        ev = pads.wait_event("resume_takeover", key="pad-B")
        self.assertIsNotNone(ev)
        self.assertEqual(ev.get("guest_slots"), [1])
        self.assertTrue(pads.call("takeover_done", token=ev["token"], swapped=True, slot=0,
                                  key="pad-B", old_key="pad-A", old_slot=1, recreated=False)["ok"])
        self.assertTrue(resumer.wait(lambda m: m.get("reply_to") == "resume", since=m1)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", rmark, state="running"))
        self.assertEqual(self.ok("status")["session_players"], [
            dict(slot=0, key="pad-B", profile="default"),
            dict(slot=1, key="pad-A", profile=None),
        ])
        self.ok("quit")
        self.ended(rmark)

        # Multi-profile (2 profiles): paused, pad-B arrives as pending, resuming with lead_key=pad-B
        # takes over slot 0 without popping the player_join overlay.
        self.ok("add_profile", name="Leo")
        self.ok("set_pads", pads={"0": "pad-A"})
        mark = self.c.mark()
        self.c.sock.sendall(json.dumps({"cmd": "launch", "id": self.game_id,
                                        "players": [dict(slot=0, key="pad-A", profile="default")],
                                        "spare_keys": ["pad-C"]}).encode() + b"\n")
        self.assertIsNotNone(self.c.wait_event("state", mark, state="launching"))
        pads.call("pads_ready", pads=[])
        self.assertIsNotNone(self.c.wait_event("state", mark, state="running"))
        self.ok("home")
        self.ok("pad_join_pending", key="pad-B")
        self.assertEqual(len(self.ok("status")["pending_pads"]), 1)
        rmark = self.c.mark()
        pmark = pads.mark()
        m2 = resumer.mark()
        resumer.sock.sendall(json.dumps({"cmd": "resume", "lead_key": "pad-B"}).encode() + b"\n")
        ev = pads.wait_event("resume_takeover", pmark, key="pad-B")
        self.assertIsNotNone(ev)
        self.assertEqual(ev.get("guest_slots"), [])
        self.assertTrue(pads.call("takeover_done", token=ev["token"], swapped=True, slot=0,
                                  key="pad-B", old_key="pad-A", recreated=False)["ok"])
        self.assertTrue(resumer.wait(lambda m: m.get("reply_to") == "resume", since=m2)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", rmark, state="running"))
        st = self.ok("status")
        self.assertEqual(st["assigned_slots"], {"0": "pad-B"})
        self.assertEqual(st["pending_pads"], [])
        self.ok("quit")
        self.ended(rmark)

        # Regular game: resume waits for takeover_done before thawing, and an aborted takeover
        # sends an error reply to the deferred resume caller instead of dropping it.
        regular = self.install(slug="solo2", manifest={"players": 2, "multi_profile": False})
        self.ok("set_pads", pads={"0": "pad-A", "1": "pad-B"})
        mark = self.c.mark()
        self.c.sock.sendall(json.dumps({"cmd": "launch", "id": regular}).encode() + b"\n")
        self.assertIsNotNone(self.c.wait_event("state", mark, state="launching"))
        pads.call("pads_ready", pads=[])
        self.assertIsNotNone(self.c.wait_event("state", mark, state="running"))
        self.ok("home")
        rmark = self.c.mark()
        pmark = pads.mark()
        m3 = resumer.mark()
        resumer.sock.sendall(json.dumps({"cmd": "resume", "lead_key": "pad-B"}).encode() + b"\n")
        ev = pads.wait_event("resume_takeover", pmark, key="pad-B")
        self.assertIsNotNone(ev)
        self.assertEqual(self.ok("status")["state"], "paused")
        self.assertTrue(pads.call("takeover_done", token=ev["token"], swapped=True, slot=0,
                                  key="pad-B", old_key="pad-A", recreated=False)["ok"])
        self.assertTrue(resumer.wait(lambda m: m.get("reply_to") == "resume", since=m3)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", rmark, state="running"))
        # Quitting during a pending takeover sends an error reply on the deferred resume.
        self.ok("home")
        rmark = self.c.mark()
        pmark = pads.mark()
        m4 = resumer.mark()
        resumer.sock.sendall(json.dumps({"cmd": "resume", "lead_key": "pad-B"}).encode() + b"\n")
        self.assertIsNotNone(pads.wait_event("resume_takeover", pmark, key="pad-B"))
        self.ok("quit")
        reply = resumer.wait(lambda m: m.get("reply_to") == "resume", since=m4)
        self.assertFalse(reply["ok"])
        self.ended(rmark)

    def test_rejected_launch_does_not_mutate_slots(self):
        self.ok("set_pads", pads={"0": "pad-A", "1": "pad-B"})
        reply = self.c.call("launch", id="dev:does-not-exist", lead_key="pad-B")
        self.assertFalse(reply["ok"])
        self.assertEqual(self.ok("status")["slots"],
                         {"0": {"key": "pad-A", "connected": True}, "1": {"key": "pad-B", "connected": True}})

    def test_set_docked_and_slot_handover_across_multi_profile_and_regular_games(self):
        # set_docked persists across status calls and validates boolean type.
        self.assertFalse(self.ok("status")["docked"])
        self.assertFalse(self.c.call("set_docked", docked="yes")["ok"])
        self.ok("set_docked", docked=True)
        self.assertTrue(self.ok("status")["docked"])
        self.ok("set_docked", docked=False)
        self.assertFalse(self.ok("status")["docked"])

        # Multi-profile (2 profiles): live dock handover replaces Odin with BT1 keeping P1's profile,
        # and undock handover puts BT1 into silent unassigned spares (no join overlay, no pad_lost).
        pads = self.sup.client()
        pads.call("status", makes_pads=True)
        self.ok("add_profile", name="Leo")
        self.ok("set_pads", pads={"0": "odin"})
        mark = self.c.mark()
        self.c.sock.sendall(json.dumps({"cmd": "launch", "id": self.game_id,
                                        "players": [dict(slot=0, key="odin", profile="default")],
                                        "spare_keys": []}).encode() + b"\n")
        self.assertIsNotNone(self.c.wait_event("state", mark, state="launching"))
        pads.call("pads_ready", pads=[])
        self.assertIsNotNone(self.c.wait_event("state", mark, state="running"))
        pad_session = self.ok("status")["pad_session"]

        # Dock handover: Odin -> BT1, Odin suppressed (not added to unassigned).
        self.assertTrue(pads.call("slot_handover", slot=0, key="bt-1", old_key="odin",
                                  reason="dock_handover", old_suppressed=True,
                                  pad_session=pad_session, recreated=False)["ok"])
        st = self.ok("status")
        self.assertEqual(st["session_players"], [dict(slot=0, key="bt-1", profile="default")])
        self.assertEqual(st["unassigned_pads"], [])
        self.assertEqual(st["pending_pads"], [])

        # Undock press handover: BT1 -> Odin, BT1 kept silently in unassigned_pads.
        self.assertTrue(pads.call("slot_handover", slot=0, key="odin", old_key="bt-1",
                                  reason="undock_press", old_suppressed=False,
                                  old_name="Pro Controller", old_layout="nintendo",
                                  pad_session=pad_session, recreated=False)["ok"])
        st = self.ok("status")
        self.assertEqual(st["session_players"], [dict(slot=0, key="odin", profile="default")])
        self.assertEqual(st["pending_pads"], [])
        self.assertEqual([p["key"] for p in st["unassigned_pads"]], ["bt-1"])
        # Losing the displaced BT1 does not pause the game.
        self.assertFalse(pads.call("pad_lost", key="bt-1", why="removed")["paused"])
        self.assertEqual(self.ok("status")["state"], "running")

        # Paused resume_takeover with old_connected=True keeps displaced pad silently unassigned.
        self.ok("home")
        rmark = self.c.mark()
        pmark = pads.mark()
        resumer = self.sup.client()
        m1 = resumer.mark()
        resumer.sock.sendall(json.dumps({"cmd": "resume", "lead_key": "bt-1"}).encode() + b"\n")
        ev = pads.wait_event("resume_takeover", pmark, key="bt-1")
        self.assertIsNotNone(ev)
        self.assertTrue(pads.call("takeover_done", token=ev["token"], swapped=True, slot=0,
                                  key="bt-1", old_key="odin", old_connected=True,
                                  old_name="AYN Odin3 Gamepad", old_layout="nintendo",
                                  recreated=False)["ok"])
        self.assertTrue(resumer.wait(lambda m: m.get("reply_to") == "resume", since=m1)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", rmark, state="running"))
        st = self.ok("status")
        self.assertEqual(st["session_players"], [dict(slot=0, key="bt-1", profile="default")])
        self.assertEqual([p["key"] for p in st["unassigned_pads"]], ["odin"])
        self.ok("quit")
        self.ended(rmark)

        # Regular (non-multi-profile) game: slot_handover updates supervisor slots and clears lost_pad.
        regular = self.install(slug="handover-reg", manifest={"players": 2, "multi_profile": False})
        self.ok("set_pads", pads={"0": "odin"})
        mark = self.c.mark()
        self.c.sock.sendall(json.dumps({"cmd": "launch", "id": regular}).encode() + b"\n")
        self.assertIsNotNone(self.c.wait_event("state", mark, state="launching"))
        pads.call("pads_ready", pads=[])
        self.assertIsNotNone(self.c.wait_event("state", mark, state="running"))
        self.assertTrue(pads.call("slot_handover", slot=0, key="bt-1", old_key="odin",
                                  reason="dock_handover", old_suppressed=True, recreated=False)["ok"])
        self.assertEqual(self.ok("status")["slots"], {"0": {"key": "bt-1", "connected": True}})
        # Losing the replaced Odin key does not pause the regular game.
        self.assertFalse(pads.call("pad_lost", key="odin", why="removed")["paused"])
        self.assertEqual(self.ok("status")["state"], "running")
        self.ok("quit")
        self.ended(mark)


class Sandbox(SessionBase):
    runner = "bwrap"

    def setUp(self):
        if not (jail.seccomp and shutil.which("bwrap") and subprocess.run(
                ["bwrap", "--unshare-user", "--unshare-pid", "--unshare-net", "--ro-bind", "/", "/",
                 "--proc", "/proc", "--dev", "/dev", "true"], capture_output=True).returncode == 0):
            self.skipTest("needs bwrap and seccomp")
        super().setUp()

    def test_new_generation_precedes_pad_publication_and_thaw(self):
        leo = self.ok("add_profile", name="Leo")["id"]
        sam = self.ok("add_profile", name="Sam")["id"]
        self.ok("set_pads", pads={"0": "primary", "1": "spare"})
        gid = self.install(manifest={"multi_profile": True, "players": 3}, program=b"""#!/bin/sh
set -eu
echo first > /save/owner
cat "$COUCHMIX_SESSION_FILE" > /shared/first
while ! grep -Eq '"generation": *2' "$COUCHMIX_SESSION_FILE"; do sleep .01; done
cat "$COUCHMIX_SESSION_FILE" > /shared/second
""")
        shared = Path(self.sup.save_path(gid, "_shared"))
        self.assertEqual(self.c.call("launch", id=gid, players=[
            dict(slot=0, profile=leo, key="old")])["error"], "pads_changed")
        mark = self.c.mark()
        self.ok("launch", id=gid, players=[dict(slot=0, profile=leo, key="primary")])
        self.assertIsNotNone(self.c.wait_event("state", mark, state="running"))
        deadline = time.monotonic() + 4
        while not (shared / "first").exists() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(Path(self.sup.save_path(gid, leo), "owner").exists())
        self.assertFalse(Path(self.sup.save_path(gid, "default"), "owner").exists())
        pads = self.sup.client()
        self.assertEqual(pads.call("status", makes_pads=True)["assigned_slots"], {"0": "primary"})
        self.assertTrue(pads.call("pad_join_pending", key="joining")["ok"])
        self.assertEqual(self.ok("status")["pause_reason"], "player_join")
        self.ok("assign_player", key="joining", profile="default")
        accepted = pads.wait_event("accept_pad", key="joining")
        self.assertEqual(accepted["slot"], 1)
        session, = Path(self.root).glob("couchmix-session-*/session.json")
        updated = json.loads(session.read_bytes())
        self.assertEqual((updated["generation"], updated["primary_profile"]), (2, leo))
        self.assertEqual([p["id"] for p in updated["players"]], [leo, "default"])
        self.assertNotIn(sam, session.read_text())
        self.assertEqual(self.ok("status")["state"], "paused")
        self.assertFalse((shared / "second").exists())
        self.assertTrue(pads.call("pad_accepted", slot=1, key="joining", pad_session=accepted["pad_session"])["ok"])
        self.assertEqual(self.ended(mark)["rc"], 0)
        self.assertEqual(json.loads((shared / "first").read_bytes())["generation"], 1)
        self.assertEqual(json.loads((shared / "second").read_bytes()), updated)
        self.assertFalse(session.exists())

    def test_shared_and_secondary_save_events(self):
        leo = self.ok("add_profile", name="Leo")["id"]
        gid = self.install(manifest={"multi_profile": True, "players": 2}, program=b"""#!/bin/sh
set -eu
test -r "$COUCHMIX_SESSION_FILE"
if test -e /shared/first; then
    echo prefs > /saves/""" + leo.encode() + b"""/prefs
else
    cat "$COUCHMIX_SESSION_FILE" > "$COUCHMIX_SHARED_SAVE_DIR/first"
fi
""")
        players = [dict(slot=0, profile="default"), dict(slot=1, profile=leo)]
        for profiles, shared in [([], True), ([leo], False)]:
            mark = self.c.mark()
            self.ok("launch", id=gid, players=players)
            self.assertEqual(self.ended(mark)["rc"], 0)
            event, = self.c.events("saved", mark)
            self.assertEqual((event["profiles"], event["shared"]), (profiles, shared))
        self.assertFalse(self.game(gid)["has_save"])
        self.assertTrue(self.game(gid)["has_shared_save"])
        self.ok("clear_shared_save", id=gid)
        self.assertFalse(self.game(gid)["has_shared_save"])
        self.assertTrue(Path(self.sup.save_path(gid, leo), "prefs").exists())

    def test_guest_tmpfs_and_live_snapshot(self):
        self.ok("add_profile", name="Leo")
        gid = self.install(manifest={"multi_profile": True, "players": 2}, program=b"""#!/bin/sh
set -eu
test ! -e /save/webdata
mkdir /save/webdata
cat "$COUCHMIX_SESSION_FILE" > /shared/initial
while ! grep -Eq '"generation": *2' "$COUCHMIX_SESSION_FILE"; do sleep .02; done
cat "$COUCHMIX_SESSION_FILE" > /shared/updated
""")
        initial = Path(self.sup.save_path(gid, "_shared"), "initial")
        mark = self.c.mark()
        self.ok("launch", id=gid, players=[dict(slot=0, profile=None)])
        deadline = time.monotonic() + 4
        while not initial.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertTrue(initial.exists(), self.sup.output())
        self.ok("pad_join_pending", key="pad-B")
        self.ok("assign_player", key="pad-B", profile=None)
        self.assertEqual(self.ended(mark)["rc"], 0)
        updated = json.loads(initial.with_name("updated").read_bytes())
        self.assertEqual((updated["generation"], updated["primary_profile"]), (2, None))
        self.assertEqual(self.game(gid)["play_count"], 0)
        self.assertFalse(self.game(gid)["has_save"])
