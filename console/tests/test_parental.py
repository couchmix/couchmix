"""Exercise parental controls through the public supervisor socket."""
import json
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from game_fixture import Supervisor, fake_runner, fake_starts, set_fake_mode, stage_game
from library.registry import directory_record
from library.store import Store
from supervisor.clear_parent_pin import clear
from supervisor import parental
from supervisor.parental import WINDOW, valid_pin


PIN = "01374568"


def release(slug):
    return dict(id="github:studio/arcade/" + slug, tag="v1", asset_id="asset-" + slug)


class AttemptClock(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        self.sup = SimpleNamespace(library=SimpleNamespace(store=SimpleNamespace(db=db)),
                                   game=None, development=SimpleNamespace(active={}))
        self.clock = self.enterContext(patch.object(parental, "time"))
        self.clock.time.return_value = 1_800_000_000
        self.elapsed = self.enterContext(patch.object(parental, "boot_seconds", return_value=3600))
        self.boot = self.enterContext(patch.object(parental, "boot_id", return_value="boot-1"))
        self.enterContext(patch.object(parental, "digest", side_effect=lambda pin, salt: pin.encode()))
        self.policy = parental.ParentalControls(self.sup)
        self.policy.set_pin(PIN)

    def test_clock_steps_and_service_restart_keep_elapsed_time(self):
        for _ in range(5):
            self.assertEqual(self.policy.verify("9999"), "wrong_pin")
        self.clock.time.return_value += 86400
        self.elapsed.return_value += 20
        self.policy = parental.ParentalControls(self.sup)
        self.assertIsNone(self.policy.verify(PIN))
        self.assertEqual(self.policy.verify("9999"), "cooldown")
        for step in (-86400, 172800):
            self.clock.time.return_value += step
            self.elapsed.return_value += 30
            self.policy = parental.ParentalControls(self.sup)
            self.assertEqual(self.policy.verify(PIN), "cooldown")
        self.assertEqual(self.policy.state()["retry_after"], WINDOW - 60)
        self.elapsed.return_value += WINDOW - 60
        self.assertIsNone(self.policy.verify(PIN))

    def test_reboot_uses_wall_time_but_caps_future_deadlines_and_failures(self):
        for _ in range(6):
            self.policy.verify("9999")
        self.boot.return_value = "boot-2"
        self.elapsed.return_value = 10
        self.clock.time.return_value += 300
        self.assertEqual(parental.ParentalControls(self.sup).state()["retry_after"], WINDOW - 300)
        self.boot.return_value = "boot-3"
        self.clock.time.return_value -= 86400
        self.assertEqual(parental.ParentalControls(self.sup).state()["retry_after"], WINDOW)
        self.elapsed.return_value += WINDOW
        self.assertEqual(parental.ParentalControls(self.sup).verify("9999"), "wrong_pin")

    def test_unsynced_boot_does_not_shorten_cooldown_on_the_next_boot(self):
        for _ in range(6):
            self.policy.verify("9999")
        wall = self.clock.time.return_value
        self.boot.return_value = "before-sync"
        self.elapsed.return_value = 10
        self.clock.time.return_value = wall - 3600
        self.assertEqual(parental.ParentalControls(self.sup).state()["retry_after"], WINDOW)
        self.clock.time.return_value = wall + 15
        self.elapsed.return_value += 5
        self.assertEqual(parental.ParentalControls(self.sup).state()["retry_after"], WINDOW - 5)
        self.boot.return_value = "after-sync"
        self.clock.time.return_value = wall + 25
        self.elapsed.return_value = 4
        policy = parental.ParentalControls(self.sup)
        self.assertEqual(policy.verify(PIN), "cooldown")
        self.assertEqual(policy.state()["retry_after"], WINDOW - 25)
        self.elapsed.return_value += WINDOW - 25
        self.assertIsNone(policy.verify(PIN))
        self.boot.return_value = "offline-again"
        self.clock.time.return_value = wall - 3600
        self.assertIsNone(parental.ParentalControls(self.sup).verify(PIN))

    def test_guess_on_unsynced_boot_keeps_previous_failures(self):
        for _ in range(4):
            self.policy.verify("9999")
        self.boot.return_value = "before-sync"
        self.clock.time.return_value -= 3600
        self.assertEqual(parental.ParentalControls(self.sup).verify("9999"), "wrong_pin")
        self.boot.return_value = "after-sync"
        self.clock.time.return_value += 3625
        self.assertEqual(parental.ParentalControls(self.sup).verify("9999"), "cooldown")


class Family(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="family-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.game = release("racer")
        self.hidden = release("hidden")
        store = Store(self.home)
        for slug in ("racer", "hidden", "other"):
            info = release(slug)
            tree = stage_game(self.home, slug, {"internet": slug != "other", "title": slug.title()})
            dest = store.github / "studio" / "arcade" / slug / "release-v1"
            dest.parent.mkdir(parents=True)
            tree.rename(dest)
            with store.db:
                store._upsert(directory_record(info["id"], dest, tag=info["tag"], asset_id=info["asset_id"]))
        store.close()
        self.db = sqlite3.connect(self.home / "meta" / "library.sqlite3")
        self.addCleanup(self.db.close)
        self.sup = Supervisor(tmp.name, runner=fake_runner(tmp.name), extra=("--hardware-profile", '{"graphics":{}}'))
        self.addCleanup(self.sup.cleanup)
        self.c = self.sup.start()

    def ok(self, cmd, **args):
        result = self.c.call(cmd, **args)
        self.assertTrue(result["ok"], (cmd, result, self.sup.output()))
        return result

    def denied(self, cmd, **args):
        self.assertEqual(self.c.call(cmd, **args).get("error"), "parent_required", cmd)

    def enable(self):
        return self.ok("parental_setup", pin=PIN)["token"]

    def authorize(self, action="manage", **args):
        return self.ok("parental_verify", pin=PIN, action=action, **args)["token"]

    def approve(self, token, approved=True, internet=False):
        entries = [dict(**self.game, approved=approved, internet=internet)]
        self.assertEqual(self.ok("parental_approve", token=token, games=entries)["skipped"], [])

    def ids(self):
        return [g["id"] for g in self.ok("library")["games"]]

    def start(self, cmd="launch", **kw):
        mark = self.c.mark()
        self.ok(cmd, **kw)
        self.assertIsNotNone(self.c.wait_event("state", mark, state="running"), self.sup.output())
        # Both modes unshare the host network. Only online games get a
        # --block-fd barrier for setup of their private network transport.
        run = fake_starts(self.sup.root)[-1]
        self.assertIn("--unshare-net", run["flags"])
        return run

    def quit(self):
        mark = self.c.mark()
        self.ok("quit")
        self.assertIsNotNone(self.c.wait_event("state", mark, state="idle"), self.sup.output())

    def restart(self):
        self.sup.kill()
        self.c = self.sup.start()

    def test_off_by_default_and_locked_commands(self):
        self.assertFalse(self.ok("status")["parental"]["enabled"])
        stage_game(self.home / "dev", "local")
        self.ok("dev_register", slug="local")
        self.assertEqual(len(self.ids()), 4)
        token = self.enable()
        self.assertEqual(self.ids(), [])
        denial = self.c.call("game", id=self.hidden["id"], request_id=37)
        self.assertEqual(denial["error"], "parent_required")
        self.assertEqual(denial["request_id"], 37)
        self.assertNotIn("game", denial)
        for cmd in ("remove", "download", "update", "set_internet", "clear_data", "clear_save",
                    "set_channel", "set_default_channel", "game", "github_cover", "github_search",
                    "check_update", "dev_register", "reset_failures", "add_profile", "delete_profile"):
            self.denied(cmd, id=self.hidden["id"], slug="local", authorized=True, token=token)
        self.denied("launch", game="dev:local")
        self.denied("parental_setup", pin="1234")
        self.denied("parental_games", token=True)
        self.denied("parental_games", token="forged")
        other = self.sup.client()
        self.assertFalse(other.call("parental_games", token=token)["ok"])
        self.assertEqual(len(self.ok("parental_games", token=token)["games"]), 3)
        self.ok("parental_end", token=token)
        self.denied("parental_games", token=token)
        self.assertFalse(self.c.call("parental_clear")["ok"])
        self.ok("parental_unlock", pin=PIN)
        self.assertIn("dev:local", self.ids())
        set_fake_mode(self.sup.root, "no_save")
        self.start(id="dev:local")
        self.assertIsNotNone(other.wait_event("game_pid", cart="dev:local"), self.sup.output())
        mark = other.mark()
        self.c.close()
        self.assertIsNotNone(other.wait_event("state", mark, state="paused", game="restricted"))
        self.c = other
        self.denied("resume")
        self.quit()
        self.assertNotIn("dev:local", json.dumps(other.msgs[mark:]))

    def test_hidden_session_keeps_input_gated_without_disclosing_players(self):
        stage_game(self.home / "dev", "local", {"multi_profile": True, "players": 3})
        self.ok("dev_register", slug="local")
        self.ok("add_profile", name="Leo")
        self.ok("set_pads", pads={"0": "first", "1": "spare"})
        set_fake_mode(self.sup.root, "no_save")
        self.start(id="dev:local", players=[dict(slot=0, key="first", profile="default")])
        self.ok("pad_join_pending", key="waiting")
        self.assertEqual(self.ok("status")["pending_pad"]["key"], "waiting")
        self.enable()
        self.denied("clear_shared_save", id="dev:local")
        hidden = self.ok("status")
        self.assertNotIn("assigned_slots", hidden)
        routing = self.ok("status", makes_pads=True)
        for reply in (hidden, routing):
            self.assertEqual(reply["game"], "restricted")
            for field in ("session_players", "mounted_profiles", "pending_pad", "pending_pads", "unassigned_pads"):
                self.assertNotIn(field, reply)
        self.assertTrue(routing["gate_new_pads"])
        self.assertEqual(routing["assigned_slots"], {"0": "first"})
        self.assertIsNone(routing["launch_id"])
        self.assertNotIn("dev-local", json.dumps(routing))
        self.assertEqual(routing["waiting_keys"], ["spare", "waiting"])
        self.ok("pad_join_cancelled", key="waiting", pad_session=routing["pad_session"])
        self.ok("parental_unlock", pin=PIN)
        self.assertIsNone(self.ok("status")["pause_reason"])
        self.assertFalse(self.ok("status")["pending_pads"])
        self.quit()

    def test_locked_game_defers_automatic_and_synthetic_pads_until_resume(self):
        stage_game(self.home / "dev", "local", {"multi_profile": True, "players": 3})
        self.ok("dev_register", slug="local")
        set_fake_mode(self.sup.root, "no_save")
        self.start(id="dev:local")
        self.ok("home")
        self.enable()
        mark = self.c.mark()
        self.ok("pad_join_pending", key="dev-pad-1")
        self.ok("pad_join_pending", key="second")
        self.ok("pad_join_pending", key="third")
        self.assertFalse(self.c.events("accept_pad", mark))
        self.ok("parental_unlock", pin=PIN)
        self.assertEqual(self.ok("status")["assigned_slots"], {"0": None})
        self.ok("resume")
        self.assertEqual(self.ok("status")["assigned_slots"], {"0": "dev-pad-1", "1": "second", "2": "third"})
        self.assertEqual([m["key"] for m in self.c.events("accept_pad", mark)], ["dev-pad-1", "second", "third"])
        self.quit()

    def test_task_approvals_are_scoped_consumed_and_cleared(self):
        self.enable()
        token = self.authorize("time_zone", target="Europe/Rome")
        system = self.sup.client()
        def zone(name):
            return system.call("parental_authorize_system", token=token, action="time_zone", target=name)["ok"]
        self.assertFalse(zone("Asia/Tokyo"))
        self.denied("parental_games", token=token)
        self.assertTrue(zone("Europe/Rome"))
        self.assertFalse(zone("Europe/Rome"))
        prior = self.authorize()
        token = self.authorize("keys")
        self.ok("parental_end", token=prior)
        self.denied("parental_games", token=token)
        self.assertTrue(system.call("parental_authorize_system", action="devmode_keys", token=token)["ok"])
        self.ok("parental_lock", reason="screen_off")
        self.denied("parental_authorize_system", action="devmode_keys", token=token)
        self.assertFalse(self.ok("status")["parental"]["unlocked"])

    def test_shared_bulk_exact_releases_and_profiles(self):
        jo = self.ok("add_profile", name="Jo")["id"]
        self.ok("set_internet", id=self.game["id"], enabled=False)
        token = self.enable()
        entries = [dict(**g, approved=True, internet=g == self.game) for g in
                   (self.hidden, self.game, release("other"), release("removed"))]
        with self.db:
            self.db.execute("UPDATE games SET asset_id='replacement' WHERE id=?", (self.hidden["id"],))
        skipped = self.ok("parental_approve", token=token, games=entries)["skipped"]
        self.assertEqual(skipped, [self.hidden["id"], release("removed")["id"]])
        self.assertCountEqual(self.ids(), [self.game["id"], release("other")["id"]])
        self.assertTrue(self.ok("game", id=self.game["id"])["game"]["internet"])
        self.ok("parental_unlock", pin=PIN)
        self.ok("set_profile", id=jo)
        self.assertFalse(self.ok("status")["parental"]["unlocked"])
        self.denied("parental_games", token=token)
        self.assertCountEqual(self.ids(), [self.game["id"], release("other")["id"]])
        run = self.start(id=self.game["id"])
        self.assertIn(jo, run["binds"]["/save"])
        self.assertIn("--block-fd", run["flags"])
        self.quit()
        self.restart()
        self.assertIn(self.game["id"], self.ids())
        self.approve(self.authorize(), approved=False)
        self.denied("launch", id=self.game["id"])
        self.assertEqual(self.ids(), [release("other")["id"]])
        self.ok("parental_unlock", pin=PIN)
        self.assertNotIn("--block-fd", self.start(id=self.game["id"])["flags"])
        self.quit()

    def test_setup_while_paused_and_relock_without_switching(self):
        set_fake_mode(self.sup.root, "no_save")
        gid = self.game["id"]
        self.assertIn("--block-fd", self.start(id=gid)["flags"])
        # PID discovery runs separately from the running state. Drain this
        # unrestricted launch event before checking everything sent at setup.
        self.assertIsNotNone(self.c.wait_event("game_pid", cart=gid), self.sup.output())
        self.ok("home")
        mark = self.c.mark()
        token = self.enable()
        self.assertTrue(self.ok("status")["parental"]["resume_locked"])
        self.assertNotIn(gid, json.dumps(self.c.msgs[mark:]))
        self.approve(token)
        self.denied("resume")
        self.ok("parental_unlock", pin=PIN)
        self.ok("resume")
        self.ok("home")
        for reason in ("screen_off", "manual", "sleep"):
            self.ok("parental_lock", reason=reason)
            self.denied("resume")
            self.assertEqual(self.ok("status")["profile"], "default")
            self.ok("parental_unlock", pin=PIN)
        self.ok("parental_lock")
        self.quit()
        self.assertNotIn("--block-fd", self.start(id=gid)["flags"])
        self.ok("home")
        self.approve(self.authorize(), internet=True)
        self.denied("resume")
        self.quit()

    def test_play_once_is_one_offline_run(self):
        self.enable()
        token = self.authorize("play_once")
        self.denied("parental_approve", token=token, games=[])
        self.denied("parental_play_once", token=token, **dict(self.game, asset_id="stale"))
        self.denied("parental_play_once", token=token, **self.game)
        for ending in ("sleep", "exit", "replacement"):
            token = self.authorize("play_once")
            start = self.start("parental_play_once", token=token, **self.game)
            self.assertNotIn("--block-fd", start["flags"])
            self.assertEqual(self.ids(), [self.game["id"]])
            self.ok("home")
            self.ok("parental_lock", reason="screen_off")
            self.ok("resume")
            self.ok("home")
            if ending == "sleep":
                ack = self.ok("parental_lock", reason="sleep", sleep_request=3)
                self.assertEqual(ack["sleep_request"], 3)
                self.assertFalse(ack["wait_for_idle"])
            if ending == "replacement":
                with self.db:
                    self.db.execute("UPDATE games SET asset_id='replacement' WHERE id=?", (self.game["id"],))
            if ending != "exit":
                self.denied("resume")
                self.assertEqual(self.ids(), [])
            self.quit()
            self.assertEqual(self.ids(), [])
            self.denied("launch", id=self.game["id"])

    def test_play_once_cannot_follow_an_avatar_or_survive_reboot(self):
        jo = self.ok("add_profile", name="Jo")["id"]
        self.enable()
        for other in (jo, None):  # None: Guest
            token = self.authorize("play_once")
            self.ok("set_profile", id=other)
            self.ok("set_profile", id="default")
            self.denied("parental_play_once", token=token, **self.game)

        token = self.authorize("play_once")
        self.start("parental_play_once", token=token, **self.game)
        self.ok("home")
        self.assertEqual(self.c.call("set_profile", id=jo)["error"], "game")
        self.quit()
        self.ok("set_profile", id=jo)
        self.assertEqual(self.ids(), [])
        self.denied("launch", id=self.game["id"])
        self.ok("set_profile", id="default")
        self.assertEqual(self.ids(), [])
        token = self.authorize("play_once")
        self.start("parental_play_once", token=token, **self.game)
        self.ok("home")
        self.restart()
        self.assertEqual(self.ids(), [])
        self.denied("parental_play_once", token=token, **self.game)
        self.denied("launch", id=self.game["id"])

    def test_faulty_package_exhausts_play_once_without_a_stale_tile(self):
        self.enable()
        token = self.authorize("play_once")
        path = self.home / "github/studio/arcade/racer/release-v1/couchmix.json"
        saved = path.read_bytes()
        path.write_text("{}")
        result = self.c.call("parental_play_once", token=token, **self.game)
        self.assertFalse(result["ok"])
        self.assertEqual(self.ok("status")["state"], "idle")
        self.assertEqual(self.ids(), [])
        path.write_bytes(saved)
        self.denied("parental_play_once", token=token, **self.game)
        self.denied("launch", id=self.game["id"])

    def test_cooldown_persists_and_never_stops_approved_play(self):
        self.approve(self.enable())
        for i in range(5):
            r = self.c.call(("parental_unlock", "parental_change", "parental_disable")[i % 3], pin="9999")
            self.assertEqual(r["error"], "wrong_pin")
        self.restart()
        r = self.c.call("parental_verify", action="manage", pin="0000")
        self.assertEqual(r["error"], "cooldown")
        self.assertGreaterEqual(r["parental"]["retry_after"], WINDOW - 1)
        deadline = self.db.execute("SELECT until FROM parent_pin").fetchone()[0]
        self.restart()
        self.assertEqual(self.c.call("parental_unlock", pin=PIN)["error"], "cooldown")
        self.assertEqual(deadline, self.db.execute("SELECT until FROM parent_pin").fetchone()[0])
        self.start(id=self.game["id"])
        self.quit()
        with self.db:
            old = time.time() - WINDOW - 10
            failures = [old] + [time.time() - 5] * 4
            self.db.execute("UPDATE parent_pin SET failures=?,until=?", (json.dumps(failures), old))
        self.restart()
        self.assertEqual(self.c.call("parental_unlock", pin="0000")["error"], "wrong_pin")
        self.ok("parental_unlock", pin=PIN)
        self.restart()
        self.assertFalse(self.ok("status")["parental"]["unlocked"])

    def test_pin_validation_change_disable_and_offline_clear(self):
        for bad in ("123", "012345678", "１２３４", "12 4", [], None, 1234):
            self.assertFalse(valid_pin(bad))
            self.assertEqual(self.c.call("parental_setup", pin=bad)["error"], "invalid_pin")
        current = PIN
        self.enable()
        for n in range(4, 9):
            pin = PIN[:n]
            self.ok("parental_change", pin=current, new_pin=pin)
            current = pin
        self.assertNotIn(PIN, json.dumps(self.c.msgs))
        self.assertNotIn(PIN, self.sup.output())
        events = self.sup.events()
        self.assertTrue(events)
        self.assertNotIn(PIN, json.dumps(events))
        self.assertNotIn(PIN, str(self.db.execute("SELECT * FROM parent_pin").fetchone()))
        self.ok("parental_disable", pin=current)
        self.approve(self.enable())
        self.sup.kill()
        clear(self.home)
        self.c = self.sup.start()
        self.assertFalse(self.ok("status")["parental"]["enabled"])
        self.assertEqual(len(self.ids()), 3)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM approvals").fetchone()[0], 0)
        self.assertEqual(self.ok("status")["profile"], "default")
