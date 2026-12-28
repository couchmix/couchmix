"""Exercise the purchase and approval boundaries through the actual supervisor socket."""

import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from game_fixture import Client, stage_game
from library import catalog, itch, itch_catalog, itch_directory
from library.github import ReleaseError
from library.itch_player import Player, guarded
from library.store import Store, fsync_dir
from supervisor import couchmix_supervisor, itch_config, itch_service
from test_itch_directory import document, github_doc
from test_itch_player import AUTH_CODE, CODE, GID, ID, LINK, PAIR, PROJECT, PUBLIC, Provider, package, upload

PIN = "01374568"
DIRECT = dict(game_id=ID, project=PROJECT)


class Journey(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(itch_config, "CLIENT_ID", "test-public"))
        self.enterContext(patch.object(itch_config, "BUY_INSTALL", True))
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        args = couchmix_supervisor.arg_parser().parse_args([
            "--home", str(self.home), "--socket", str(self.home / "game.sock"), "--runtime-dir", str(self.home),
            "--no-scope", "--focus", "none", "--drm", "", "--hardware-profile", '{"graphics":{}}'])
        self.sup = couchmix_supervisor.Supervisor(args)
        self.store = self.sup.library.store
        self.addCleanup(self.sup.events.close)
        self.addCleanup(self.sup.library.close)
        self.service = self.sup.library.itch
        self.fake = Provider()
        self.service.player = Player(self.fake.request)
        self.service.device_poll_scale = 0.005
        self.service.poll_intervals = (0.04,)
        self.store.client.open = self.fake.public.open
        self.store.itch.source.open = self.fake.public.open
        def serve():
            try:
                self.sup.serve()
            finally:
                self.store.close()
        worker = threading.Thread(target=serve)
        worker.start()
        def stop():
            self.sup.stopping = True
            self.sup.wake_serve()
            worker.join(5)
            os.close(self.sup.wake_r)
            os.close(self.sup.wake_w)
        self.addCleanup(stop)
        self.c = Client(args.socket)
        self.other = Client(args.socket)
        self.addCleanup(self.other.close)
        self.addCleanup(self.c.close)
        self.assertTrue(self.ok("library")["itch_enabled"])
        self.seq = 0
        self.page = {}

    def ok(self, cmd, **kwargs):
        result = self.c.call(cmd, timeout=3, **kwargs)
        self.assertTrue(result["ok"], result)
        return result

    def detail(self, expected=DIRECT):
        self.seq += 1
        self.page = dict(id=GID, request_id=self.seq)
        if expected:
            self.page.update(catalog_identity=expected)
        mark = self.c.mark()
        self.ok("game", **self.page)
        event = self.c.wait_event("itch_detail", since=mark, request_id=self.seq, timeout=3)
        self.assertTrue(event and event["ok"], event)
        return event["game"]

    def start(self, action, *, standalone=False):
        self.seq += 1
        self.name = f"{self.seq:016x}"
        self.mark = self.c.mark()
        self.ok("itch_start", action=action, operation=self.name, **({} if standalone else self.page))

    def state(self, state):
        msg = self.c.wait_event("itch", since=self.mark, state=state, operation=self.name, timeout=3)
        self.assertTrue(msg, self.c.msgs[self.mark:])
        return msg

    def connect(self):
        self.start("connect", standalone=True)
        pairing = self.state("pairing")
        self.assertEqual((pairing["comparison"], pairing["url"]), (CODE, PAIR))
        self.assertFalse(self.state("connected")["continuing"])
        self.assertEqual(self.ok("itch_account")["username"], self.fake.username)
        self.assertFalse(self.c.events("itch", since=self.mark, state="replace"))

    def approve(self):
        game = self.ok("parental_games")["games"][0]
        approval = dict(id=GID, tag=game["tag"], asset_id=game["asset_id"], approved=True, internet=False)
        self.assertEqual(self.ok("parental_approve", games=[approval])["skipped"], [])
        return approval

    def run_story(self, parental):
        if parental:
            self.ok("parental_setup", pin=PIN)
            self.assertEqual(self.c.call("itch_account")["error"], "parent_required")
            self.ok("parental_unlock", pin=PIN)
        search = self.ok("github_search", query="itch:" + PROJECT, providers=True)
        self.assertEqual(search["games"][0]["catalog_identity"], DIRECT)
        self.assertIn("demo", self.detail()["itch_actions"])
        self.start("demo")
        self.assertTrue(self.state("connected")["continuing"])
        self.state("done")
        self.assertFalse(self.c.events("itch", state="checkout"))
        self.assertEqual(self.store.games()[0]["edition"], "demo")
        save = self.store.save_dir(GID)
        save.mkdir(parents=True)
        (save / "progress").write_text("level 7")
        self.store.played(GID, started=True)
        if parental:
            old = self.approve()
            self.ok("parental_lock")
            self.assertEqual(len(self.ok("library")["games"]), 1)
            self.assertNotIn("project", self.ok("game", id=GID)["game"])
            self.assertFalse(self.c.call("itch_start", operation="a"*16, action="buy", **self.page)["ok"])
            self.ok("parental_unlock", pin=PIN)
        self.assertIn("buy", self.detail(None)["itch_actions"])
        self.start("buy")
        self.assertEqual(self.state("checkout")["url"], PUBLIC["links"]["self"])
        self.fake.has_key = True
        self.state("recovery")
        self.assertEqual([path for _, path, *_ in self.fake.calls].count("/paid"), 1)
        self.fake.authorized = True
        self.fake.archives[81] = package(entry={"internet": True})
        self.ok("itch_recheck", operation=self.name)
        self.state("done")
        self.assertEqual([path for _, path, *_ in self.fake.calls].count("/paid"), 2)
        self.assertEqual((save / "progress").read_text(), "level 7")
        self.assertEqual(self.store.game(GID)["tag"], "v1.0.0")
        self.assertFalse(self.store.internet(GID))
        if parental:
            self.assertTrue(self.ok("parental_approve", games=[old])["skipped"])
            self.assertFalse(self.ok("parental_games")["games"][0]["approved"])
            self.approve()
        self.assertFalse(self.c.events("itch", state="replace"))
        pairing, = self.c.events("itch", state="pairing")
        self.assertEqual(pairing["url"], PAIR)
        self.assertEqual(json.dumps(self.c.msgs).count(PAIR), 1)
        self.sup.events.flush()
        log = (self.home / "results/events.jsonl").read_text()
        for body in (json.dumps(self.c.msgs), json.dumps(self.other.msgs), log):
            for private in (LINK.token, "ephemeral", "signature=secret", self.fake.verifier,
                            self.fake.device["device_code"], AUTH_CODE):
                self.assertNotIn(private, body)
        self.assertNotIn(PAIR, json.dumps(self.other.msgs))
        self.assertNotIn(PAIR, log)
        self.assertFalse(self.other.events("itch"))
        self.assertFalse(self.other.events("itch_detail"))
        self.ok("itch_disconnect")
        for _ in range(2):
            store = Store(self.home)
            try:
                self.assertEqual(store.games()[0]["edition"], "full")
                self.assertEqual(store.games()[0]["play_count"], 1)
                self.assertEqual(store.storage()["games"], 1)
                self.assertFalse(store.db.execute("SELECT * FROM release_checks").fetchall())
                self.assertEqual(store.db.execute("SELECT COUNT(*) FROM approvals").fetchone()[0], int(parental))
                lock, fd = store.hold_launch(GID)
                os.close(fd)
                lock.close()
            finally:
                store.close()
        self.assertTrue(self.ok("remove", id=GID)["save_kept"])
        self.assertEqual(self.store.itch.project(GID)["slug"], "star-hop")
        self.assertEqual((save / "progress").read_text(), "level 7")

    def test_purchase(self):
        self.run_story(False)

    def test_parental_purchase(self):
        self.run_story(True)

    def test_reinstall_requires_fresh_access_and_approval_but_keeps_progress(self):
        self.ok("parental_setup", pin=PIN)
        self.ok("parental_unlock", pin=PIN)
        self.fake.authorized = True
        self.detail()
        self.start("install")
        self.state("done")
        self.approve()
        save = self.store.save_dir(GID) / "slot"
        data = self.store.data_dir(GID) / "levels"
        cache = self.store.cache_dir(GID) / "thumbnail"
        for file in (save, data, cache):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("stage 3")
        self.assertTrue(self.ok("clear_data", id=GID)["had_data"])
        self.assertFalse(data.exists())
        self.assertTrue(self.ok("remove", id=GID)["save_kept"])
        self.assertFalse(cache.exists())
        self.assertFalse(self.store.db.execute("SELECT * FROM approvals").fetchall())
        self.fake.calls.clear()
        self.fake.has_key, self.fake.authorized = True, False
        self.assertNotIn("buy", self.detail()["itch_actions"])
        self.start("install")
        self.assertEqual(self.state("error")["error"], "pending")
        self.assertFalse(any(path == "/paid" for _, path, *_ in self.fake.calls))
        self.assertFalse(self.store.games())
        self.fake.authorized = True
        self.assertIn("install", self.detail()["itch_actions"])
        self.start("install")
        self.state("done")
        self.assertFalse(self.ok("parental_games")["games"][0]["approved"])
        self.assertEqual(save.read_text(), "stage 3")
        self.assertTrue(self.ok("clear_save", id=GID)["had_save"])
        self.assertFalse(save.exists())

    def test_link_alone_rename_replace_and_cancel(self):
        self.connect()
        first_verifier = self.fake.verifier
        self.fake.username = "renamed"
        self.connect()
        self.assertNotEqual(self.fake.verifier, first_verifier)
        self.fake.account += 1
        self.start("connect", standalone=True)
        self.state("replace")
        self.assertFalse(self.other.call("itch_confirm", operation=self.name)["ok"])
        self.ok("itch_cancel", operation=self.name)
        self.assertEqual(self.service.credentials.get(self.store.active).account_id, 71)
        self.start("connect", standalone=True)
        self.state("replace")
        self.ok("itch_confirm", operation=self.name)
        self.state("connected")
        self.assertEqual(self.service.credentials.get(self.store.active).account_id, 72)
        self.assertFalse(self.c.events("download") or self.c.events("itch", state="checkout"))

    def test_replace_confirmation_has_its_own_deadline_after_approval(self):
        self.connect()
        previous = self.service.credentials.get(self.store.active)
        self.fake.account += 1
        self.fake.device["expires_in"] = 30
        self.service.device_poll_scale = 0
        with patch("supervisor.itch_service.elapsed", return_value=100) as clock:
            def approve_near_expiry():
                clock.return_value += 29
                return "approved"

            self.fake.polls = [approve_near_expiry, approve_near_expiry]
            self.start("connect", standalone=True)
            self.state("replace")
            clock.return_value += 300
            self.assertEqual(self.state("error")["error"], "expired")
            self.assertEqual(self.service.credentials.get(self.store.active), previous)

            self.start("connect", standalone=True)
            self.state("replace")
            clock.return_value += 299
            self.ok("itch_confirm", operation=self.name)
            self.state("connected")
            self.assertEqual(self.service.credentials.get(self.store.active).account_id, self.fake.account)

    def test_poll_retries_transient_errors_without_restarting_the_login(self):
        for error in (TimeoutError(), 503, ReleaseError("busy", "Try later.")):
            with self.subTest(error=error):
                self.fake.calls.clear()
                self.fake.polls = ["pending", error, "pending", "approved"]
                self.connect()
                self.assertEqual([path for _, path, *_ in self.fake.calls],
                                 ["/oauth/device"] + ["/oauth/device/poll"] * 4 + ["/oauth/token", "/profile"])
                self.assertEqual(len(self.c.events("itch", since=self.mark, state="pairing")), 1)

    def test_rate_limit_respects_retry_after_and_keeps_the_slower_interval(self):
        # Advance both clocks on each interruptible wait. The second poll
        # also spends three seconds waiting for the server to respond.
        self.service.device_poll_scale = 1
        self.fake.retry_after = "17"
        times = []
        signal = threading.Event()
        with patch("supervisor.itch_service.elapsed", return_value=100) as clock:
            self.service.player.clock = clock

            def wait(seconds):
                clock.return_value += seconds
                return signal.is_set()

            def poll(result, duration=0):
                def respond():
                    times.append(clock())
                    clock.return_value += duration
                    return result
                return respond

            self.fake.polls = [poll(429), poll("pending", 3), poll(429), poll("approved")]
            operation = itch_service.Operation
            with patch.object(itch_service, "Operation", side_effect=lambda *a: operation(*a, signal=signal)), \
                    patch.object(signal, "wait", wait):
                self.connect()
        self.assertEqual(times, [105, 122, 135, 155])

    def test_device_start_fails_before_showing_a_qr(self):
        for result, error in ((TimeoutError(), "offline"), (503, "server"), (404, "itch_unavailable"),
                              (400, "itch_response"), (429, "rate_limit")):
            with self.subTest(result=result):
                self.fake.calls.clear()
                self.fake.start_status = result
                self.start("connect", standalone=True)
                self.assertEqual(self.state("error")["error"], error)
                self.assertFalse(self.c.events("itch", since=self.mark, state="pairing"))
                self.assertEqual([path for _, path, *_ in self.fake.calls], ["/oauth/device"])

    def test_terminal_poll_outcomes_preserve_the_previous_account(self):
        self.connect()
        previous = self.service.credentials.get(self.store.active)
        for result, error in (("denied", "declined"), ("expired", "expired"), (404, "itch_unavailable"),
                              (400, "itch_response"), ("unexpected", "itch_response")):
            with self.subTest(result=result):
                self.fake.calls.clear()
                self.fake.polls = [result]
                self.start("connect", standalone=True)
                self.state("pairing")
                self.assertEqual(self.state("error")["error"], error)
                self.assertEqual([path for _, path, *_ in self.fake.calls], ["/oauth/device", "/oauth/device/poll"])
                self.assertEqual(self.service.credentials.get(self.store.active), previous)

    def test_failed_exchange_or_new_token_validation_keeps_the_previous_account(self):
        self.connect()
        previous = self.service.credentials.get(self.store.active)
        for token, profile, error in ((400, 200, "itch_response"), (403, 200, "itch_unavailable"),
                                      (404, 200, "itch_unavailable"), (200, 401, "itch_scope"),
                                      (200, 403, "itch_scope"), (200, 404, "itch_unavailable")):
            with self.subTest(token=token, profile=profile):
                self.fake.token_status, self.fake.profile_status = token, profile
                self.start("connect", standalone=True)
                self.assertEqual(self.state("error")["error"], error)
                self.assertEqual(self.service.credentials.get(self.store.active), previous)

    def test_pairing_deadline_rejects_an_approval_that_arrives_too_late(self):
        for lifetime in (30, 3600):
            with self.subTest(lifetime=lifetime), patch("supervisor.itch_service.elapsed", return_value=100) as clock:
                self.fake.device["expires_in"] = lifetime
                self.service.device_poll_scale = 0

                def late_approval():
                    clock.return_value += min(300, lifetime)
                    return "approved"

                self.fake.polls = [late_approval]
                self.start("connect", standalone=True)
                self.assertAlmostEqual(self.state("pairing")["expires_at"], time.time() + min(300, lifetime), delta=2)
                self.assertEqual(self.state("error")["error"], "expired")
                self.assertFalse(self.fake.polls)
        self.assertFalse(any(path == "/oauth/token" for _, path, *_ in self.fake.calls))
        self.assertFalse(self.ok("itch_account")["connected"])

    def test_cancel_sleep_and_relock_wake_the_poll_wait(self):
        self.service.device_poll_scale = 1
        for reason in ("cancel", "screen_off", "sleep", "lock"):
            with self.subTest(reason=reason):
                if reason == "lock":
                    self.ok("parental_setup", pin=PIN)
                    self.ok("parental_unlock", pin=PIN)
                self.start("connect", standalone=True)
                self.state("pairing")
                op = self.service.active
                if reason == "cancel":
                    self.ok("itch_cancel", operation=self.name)
                elif reason == "lock":
                    self.ok("parental_lock")
                else:
                    self.ok("parental_lock", reason=reason)
                self.assertTrue(op.signal.is_set())
                self.assertIsNone(self.service.active)
        self.service.library.pool.shutdown(wait=True)
        self.assertTrue(all(path == "/oauth/device" for _, path, *_ in self.fake.calls))
        self.assertIsNone(self.service.credentials.get(self.store.active))

    def test_cancel_sleep_and_late_access(self):
        self.detail()
        self.start("buy")
        self.state("checkout")
        self.ok("parental_lock", reason="sleep")
        self.fake.authorized = self.fake.has_key = True
        self.assertFalse(self.c.call("itch_recheck", operation=self.name)["ok"])
        self.assertIn("install", self.detail()["itch_actions"])
        self.assertEqual(self.store.games(), [])
        self.assertFalse(self.c.call("itch_start", action="buy", operation="a"*16,
                                     url="https://bad.example", **self.page)["ok"])

    def test_profile_switch_invalidates_pairing_even_when_phone_finishes_late(self):
        polling = threading.Event()
        finish = threading.Event()

        def delayed_approval():
            polling.set()
            return "approved" if finish.wait(5) else "expired"

        self.fake.polls = [delayed_approval]
        bob = self.store.active
        jo = self.ok("add_profile", name="Jo")["id"]
        try:
            self.start("connect", standalone=True)
            self.state("pairing")
            self.assertTrue(polling.wait(3))
            self.ok("set_profile", id=jo)
        finally:
            finish.set()
        self.service.library.pool.shutdown(wait=True)
        self.assertEqual([path for _, path, *_ in self.fake.calls], ["/oauth/device", "/oauth/device/poll"])
        self.assertIsNone(self.service.credentials.get(bob))
        self.assertIsNone(self.service.credentials.get(jo))

    def test_shared_console_distinct_saves_links_and_offline_disconnect(self):
        self.fake.authorized = True
        self.detail()
        self.start("buy")
        self.state("done")
        bob = self.store.active
        link = self.service.credentials.get(bob)
        save = self.store.save_dir(GID)
        save.mkdir(parents=True)
        (save / "slot").write_text("Bob")
        jo = self.ok("add_profile", name="Jo")["id"]
        self.ok("set_profile", id=jo)
        self.assertFalse(self.ok("itch_account")["connected"])
        self.assertFalse(self.store.save_dir(GID).exists())
        self.assertEqual(self.ok("library")["games"][0]["id"], GID)
        self.fake.calls.clear()
        self.assertEqual(self.ok("check_update", id=GID)["game"]["itch_actions"], ["connect"])
        self.assertFalse(self.fake.calls, "A second profile cannot use the first profile's credential")
        self.connect()
        self.assertEqual(self.service.credentials.get(jo).token, link.token)
        self.fake.calls.clear()
        self.ok("itch_disconnect")
        self.assertFalse(self.fake.calls)
        self.ok("set_profile", id=bob)
        self.assertEqual(self.service.credentials.get(bob), link)
        self.assertEqual((self.store.save_dir(GID) / "slot").read_text(), "Bob")

    def test_a_guest_is_sent_to_a_profile(self):
        self.connect()
        self.ok("set_profile", id=None)
        self.assertFalse(self.ok("itch_account")["connected"])
        self.fake.calls.clear()
        game = self.detail()
        self.assertEqual((game["itch_actions"], game["itch_note"]),
                         ([], "Switch to a profile to install this game from itch.io."))
        for action in ("buy", "install", "connect"):
            reply = self.c.call("itch_start", operation="a" * 32, action=action, **self.page)
            self.assertEqual((reply["ok"], reply["error"]), (False, "guest"), reply)
        self.assertFalse(self.fake.calls)

    def test_unrestricted_adult_only_and_relock_before_publication(self):
        self.ok("parental_setup", pin=PIN)
        self.ok("parental_unlock", pin=PIN)
        self.assertFalse(self.other.call("itch_account")["ok"])
        self.fake.authorized = True
        self.detail()
        reached = threading.Event()
        finish = threading.Event()
        resumed = threading.Event()

        def before_commit(path):
            fsync_dir(path)
            if path == self.store.itch_root:
                reached.set()
                if finish.wait(5):
                    resumed.set()

        with patch("library.store.fsync_dir", before_commit):
            try:
                self.start("buy")
                self.assertTrue(reached.wait(3))
                self.assertEqual(len(list(self.store.itch_root.glob("*/release-*"))), 1)
                self.assertFalse(self.store.games())
                self.assertFalse(self.other.call("library")["downloads"])
                self.ok("parental_lock")
            finally:
                finish.set()
            self.service.library.pool.shutdown(wait=True)
        self.assertTrue(resumed.is_set())
        self.assertEqual(self.store.games(), [])
        self.assertFalse(self.sup.library.installing)
        self.assertFalse(list(self.store.itch_root.glob("*/*")))

    def test_authorized_transfer_survives_launch_and_resume_of_another_game(self):
        stage_game(self.store.dev, "other")
        self.store.register("other")
        self.fake.authorized = True
        self.detail()
        original = self.service.player.download

        def during_transfer(*args):
            # Run the real launch and resume transitions without spawning a game.
            self.assertEqual(self.sup.launch(GID)["error"], "downloading")
            with patch.object(self.sup, "start_when_ready"):
                self.assertIsNone(self.sup.launch("dev:other"))
            try:
                self.assertIsNotNone(self.service.active)
                with self.sup.lock:
                    self.sup.game.paused = True
                    self.sup.set_state("paused")
                self.assertTrue(self.sup.resume()["ok"])
                self.assertIsNotNone(self.service.active)
                return original(*args)
            finally:
                with self.sup.lock:
                    self.sup.release_install(self.sup.game)
                    self.sup.game = None
                    self.sup.set_state("idle")

        with patch.object(self.service.player, "download", during_transfer):
            self.start("install")
            self.state("done")
        self.assertEqual(self.store.game(GID)["itch_release"]["edition"], "full")

    def test_game_launch_still_cancels_checkout(self):
        stage_game(self.store.dev, "other")
        self.store.register("other")
        self.detail()
        self.start("buy")
        self.state("checkout")
        with patch.object(self.sup, "start_when_ready"):
            self.assertIsNone(self.sup.launch("dev:other"))
        try:
            self.assertIsNone(self.service.active)
            self.assertFalse(self.c.call("itch_recheck", operation=self.name)["ok"])
        finally:
            with self.sup.lock:
                self.sup.release_install(self.sup.game)
                self.sup.game = None
                self.sup.set_state("idle")

    def test_disconnect_elsewhere_ends_both_transfer_and_operation(self):
        self.fake.authorized = True
        self.detail()
        finish = threading.Event()
        original = self.service.player.download

        def paused(*args):
            finish.wait(5)
            return original(*args)

        with patch.object(self.service.player, "download", paused):
            try:
                self.start("install")
                self.state("installing")
                self.ok("parental_lock", reason="screen_off")
                self.assertEqual(self.ok("library")["downloads"][GID]["state"], "downloading")
                self.assertTrue(self.other.call("itch_disconnect")["ok"])
                self.assertEqual(self.state("error")["error"], "itch_auth")
                failed = self.c.wait_event("download", since=self.mark, id=GID, state="failed", timeout=2)
                self.assertTrue(failed, self.c.msgs[self.mark:])
                self.assertEqual(failed["error"]["kind"], "itch_auth")
            finally:
                finish.set()
            self.service.library.pool.shutdown(wait=True)
        self.assertFalse(self.sup.library.installing)
        self.assertFalse(self.store.games())
        self.assertFalse(any(path == "/paid" for _, path, *_ in self.fake.calls))

    def test_remove_demo_elsewhere_closes_checkout(self):
        self.detail()
        self.start("demo")
        self.state("done")
        self.detail(None)
        self.start("buy")
        self.state("checkout")
        self.assertTrue(self.other.call("remove", id=GID)["ok"])
        self.assertEqual(self.state("error")["error"], "itch_changed")
        self.assertFalse(self.c.call("itch_recheck", operation=self.name)["ok"])
        self.assertFalse(self.store.games())

    def test_no_client_never_asks_for_a_credential(self):
        with patch.object(itch_config, "CLIENT_ID", ""):
            self.assertFalse(self.ok("library")["itch_pilot"])
            self.assertEqual(self.detail()["itch_actions"], [])
            self.assertEqual(self.c.call("itch_start", action="buy", operation="f"*16,
                                        **self.page)["error"], "itch_disabled")
            self.assertFalse(self.fake.calls)

    def test_checkout_gate_is_independent_of_link_and_install(self):
        with patch.object(itch_config, "BUY_INSTALL", False):
            self.assertTrue(self.ok("library")["itch_pilot"])
            self.assertEqual(self.detail()["itch_actions"], ["demo", "connect"])
            self.assertEqual(self.c.call("itch_start", action="buy", operation="f"*16,
                                        **self.page)["error"], "itch_disabled")
            self.connect()
            self.fake.authorized = True
            self.assertIn("install", self.detail()["itch_actions"])
            self.start("install")
            self.state("done")
            self.assertFalse(self.c.events("itch", state="checkout"))

    def test_recheck_without_a_key_refreshes_the_page_without_recovery(self):
        self.detail()
        self.start("demo")
        self.state("done")
        channel = itch.channel(self.store.client.arch)
        full = f"{itch.API}/wharf/latest?game_id={ID}&channel_name={channel}"
        for version, buy in (("v1.0.0", True), ("v1.0.0", False), (None, True)):
            with self.subTest(version=version, buy=buy), patch.object(itch_config, "BUY_INSTALL", buy):
                self.fake.public.routes[full] = {"latest": version}
                self.ok("check_update", id=GID)
                actions = self.detail(None)["itch_actions"]
                self.assertIn("buy" if version and buy else "recheck", actions)
                self.start("recheck")
                self.state("done")
                self.assertFalse(self.c.events("itch", since=self.mark, state="recovery"))
                self.assertFalse(self.c.events("itch", since=self.mark, state="checkout"))
                self.assertFalse(self.c.events("download", since=self.mark))

    def test_no_price_still_requires_the_exact_authorized_upload(self):
        data = PUBLIC.copy()
        del data["price"]
        self.fake.public.routes[PUBLIC["links"]["self"] + "/data.json"] = data
        self.assertIn("install", self.detail()["itch_actions"])
        self.start("install")
        self.assertEqual(self.state("error")["error"], "denied")
        self.assertFalse(self.c.events("itch", state="checkout"))
        self.assertEqual(self.store.games(), [])
        self.fake.authorized = True
        self.assertIn("install", self.detail()["itch_actions"])
        self.start("install")
        self.state("done")

    def test_wrong_account_cannot_resume_buy_or_use_a_valid_key(self):
        self.connect()
        self.assertIn("buy", self.detail()["itch_actions"])
        self.fake.calls.clear()
        self.fake.account, self.fake.username = 72, "jo"
        self.fake.has_key = self.fake.authorized = True
        self.start("buy")
        self.assertEqual(self.state("error")["error"], "account_mismatch")
        self.assertEqual([path for _, path, *_ in self.fake.calls], ["/profile"])
        self.assertFalse(self.c.events("itch", since=self.mark, state="checkout"))
        self.assertEqual(self.ok("itch_account")["username"], "bob")
        self.assertFalse(self.store.games())

    def test_revoked_link_reports_reconnect_before_invalidating_the_page(self):
        self.connect()
        mark = self.c.mark()
        with patch.object(self.service.player, "profile", side_effect=ReleaseError("itch_auth", "Reconnect.")):
            self.ok("game", id=GID, request_id=12, catalog_identity=DIRECT)
            error = self.c.wait_event("itch_detail", since=mark, request_id=12, timeout=2)
        self.assertEqual(error["error"], "itch_auth")
        changed = self.c.wait_event("library_changed", since=mark, timeout=2)
        messages = self.c.msgs[mark:]
        self.assertLess(messages.index(error), messages.index(changed))
        self.assertFalse(self.ok("itch_account")["connected"])

    def test_expired_checkout_late_authorization_only_offers_install(self):
        self.connect()
        self.detail()
        with patch("supervisor.itch_service.elapsed", return_value=100) as clock:
            self.start("buy")
            self.state("checkout")
            self.fake.has_key = True
            self.ok("itch_recheck", operation=self.name)
            self.state("recovery")
            with self.sup.lock:
                op = self.service.active
                clock.return_value = 401
                # An authorization guard can observe expiry from inside the
                # HTTP adapter before the polling loop checks its deadline.
                with guarded(lambda: self.service._check(op)), self.assertRaises(ReleaseError) as error:
                    self.service.player.keys(LINK, ID)
                self.assertEqual(error.exception.kind, "expired")
            self.assertEqual(self.state("error")["error"], "expired")
        self.fake.authorized = True
        self.assertFalse(self.c.call("itch_recheck", operation=self.name)["ok"])
        actions = self.detail()["itch_actions"]
        self.assertIn("install", actions)
        self.assertNotIn("buy", actions)
        self.assertFalse(self.store.games())
        self.assertFalse(any(path == "/paid" for _, path, *_ in self.fake.calls))

    def test_duplicate_request_requires_same_intent_and_route(self):
        self.detail()
        self.start("buy")
        self.state("checkout")
        self.ok("itch_start", action="buy", operation=self.name, **self.page)
        self.assertEqual(self.c.call("itch_start", action="demo", operation=self.name,
                                     **self.page)["error"], "busy")
        for changes in ({"request_id": self.seq + 1}, {"catalog_identity": dict(DIRECT, project="alice/other")}):
            self.assertEqual(self.c.call("itch_start", action="buy", operation=self.name,
                                         **{**self.page, **changes})["error"], "busy")
        self.assertEqual(self.other.call("itch_start", action="buy", operation=self.name,
                                         **self.page)["error"], "busy")
        self.ok("itch_cancel", operation=self.name)

    def test_approval_and_actions_survive_checking_a_demo(self):
        self.ok("parental_setup", pin=PIN)
        self.ok("parental_unlock", pin=PIN)
        self.detail()
        self.start("demo")
        self.state("done")
        self.approve()
        self.assertTrue(self.detail(None)["approved"])
        tile = self.ok("check_update", id=GID)["game"]
        self.assertIn("buy", tile["itch_actions"])
        self.assertTrue(tile["approved"])
        self.assertFalse(tile["child_internet"])

    def test_owned_direct_install_and_equal_version_update(self):
        self.fake.authorized = True
        self.detail()
        self.start("buy")
        self.state("done")
        self.assertFalse(self.c.events("itch", state="checkout"))
        self.fake.full = upload(seq=2)
        self.assertTrue(self.ok("check_update", id=GID)["game"]["update_needed"])
        self.assertIn("update", self.detail(None)["itch_actions"])
        self.start("update")
        self.state("done")
        self.assertEqual(self.store.game(GID)["itch_release"]["sequence"], 2)

    def test_rollback_preserves_approved_demo_and_blocks_drift(self):
        self.ok("parental_setup", pin=PIN)
        self.ok("parental_unlock", pin=PIN)
        self.detail()
        self.start("demo")
        self.state("done")
        self.approve()
        self.fake.authorized = True
        self.detail()
        upsert = self.store._upsert
        in_transaction = []

        def interrupted(record):
            upsert(record)
            # Interruption after the outgoing approval cascades, before commit.
            in_transaction.append(self.store.db.execute("SELECT COUNT(*) FROM approvals").fetchone()[0])
            raise OSError("simulated interruption")

        with patch.object(self.store, "_upsert", interrupted):
            self.start("install")
            self.state("error")
        self.assertEqual(in_transaction, [0])
        self.assertTrue(self.ok("parental_games")["games"][0]["approved"])
        self.assertEqual(self.store.games()[0]["edition"], "demo")
        self.fake.archives[81] = package(slug="wrong")
        self.start("install")
        self.assertEqual(self.state("error")["error"], "bad_archive")
        self.assertEqual(len(list(self.store.itch_root.glob("*/*"))), 1)
        self.assertTrue(self.ok("parental_games")["games"][0]["approved"])

    def test_creator_transfer_does_not_rebind_a_saved_game_on_search(self):
        self.fake.authorized = True
        self.detail()
        self.start("install")
        self.state("done")
        address = "another/star-hop"
        url = itch.project_url(address)
        self.fake.public.routes[url + "/data.json"] = dict(PUBLIC, links={"self": url})
        listing, = self.ok("github_search", query="itch:" + address, providers=True)["games"]
        self.assertEqual(listing["catalog_identity"]["project"], address)
        self.assertEqual(self.store.itch.project(GID)["project"], PROJECT)
        mark = self.c.mark()
        self.ok("game", id=GID, request_id=17, catalog_identity=listing["catalog_identity"])
        detail = self.c.wait_event("itch_detail", since=mark, request_id=17, timeout=2)
        self.assertEqual(detail["error"], "creator_changed")
        self.assertEqual(self.store.itch.project(GID)["project"], PROJECT)

    def test_unchanged_listing_and_lost_clock_do_not_kill_an_authorized_transfer(self):
        directory = self.store.itch.directory
        directory.clock.marker = self.home / "marker"
        directory.clock.marker.touch()
        stamp = int(time.time()) - 30
        row = dict(DIRECT, title="Star Hop", slug="star-hop", channels={itch.channel(self.store.client.arch): "v1.0.0"})
        directory.state = itch_directory.Snapshot(stamp, {GID: row})
        self.assertTrue(directory.freshness()[1])
        self.detail(itch_directory.identity(row, stamp))
        original = self.service.player.download

        def during_transfer(*args):
            directory.clock.marker.unlink()
            self.assertFalse(directory.freshness()[1])
            directory.state = itch_directory.Snapshot(stamp + 1, {GID: row})
            directory.notify()
            return original(*args)

        resolve = self.store.itch.resolve

        def republish_during_final_lookup(*args, **kwargs):
            result = resolve(*args, **kwargs)
            if directory.state.generation == stamp + 1:
                # Publish just before the second identity check in live().
                directory.state = itch_directory.Snapshot(stamp + 2, {GID: row})
            return result

        with patch.object(self.service.player, "download", during_transfer), \
                patch.object(self.store.itch, "resolve", republish_during_final_lookup):
            self.start("buy")
            self.state("checkout")
            self.fake.authorized = self.fake.has_key = True
            self.state("done")
        self.assertEqual(directory.state.generation, stamp + 2)
        self.assertEqual(self.store.games()[0]["edition"], "full")

    def test_retry_migration_keeps_existing_update_hint(self):
        self.detail()
        self.start("demo")
        self.state("done")
        game = self.store.game(GID)
        channel = game["itch_release"]["channel"]
        now = time.time()
        self.store.itch.observed(game, {"channels": {channel: "v1.1.0"}}, now)
        db = self.store.db
        with db:
            db.execute("ALTER TABLE itch_checks DROP COLUMN retry_at")
            self.store.itch.schema(db)
            self.store.itch.schema(db)
        hint = db.execute("SELECT checked_at, channel, version, retry_at FROM itch_checks WHERE game=?", (GID,))
        self.assertEqual(tuple(hint.fetchone()), (now, channel, "v1.1.0", None))
        self.assertIsNone(self.store.itch.next_check(3600))

    def test_failed_update_poll_advances_a_future_timestamp(self):
        self.detail()
        self.start("demo")
        self.state("done")
        game = self.store.game(GID)
        self.store.itch.observed(game, {"channels": {}}, time.time() + 3600)
        self.assertEqual(self.store.itch.next_check(3600), GID)
        now = time.time()
        with patch("time.time", return_value=now) as clock:
            with patch.object(self.store.itch, "live", side_effect=OSError), self.assertRaises(OSError):
                self.service.poll_once()
            self.assertIsNone(self.store.itch.next_check(3600))
            clock.return_value += self.sup.library.poll_spacing
            self.assertEqual(self.store.itch.next_check(3600), GID)
            self.service.poll_once()
            clock.return_value += self.sup.library.poll_spacing
            self.assertIsNone(self.store.itch.next_check(3600))

    def test_authenticated_poll_outage_keeps_version_and_retries_next_round(self):
        self.detail()
        self.start("demo")
        self.state("done")
        game = self.store.game(GID)
        channel = game["itch_release"]["channel"]
        self.store.itch.observed(game, {"channels": {channel: "v1.0.0"}}, time.time() - 86400)
        with patch("time.time", return_value=time.time()) as clock:
            with patch.object(self.service.player, "access", side_effect=ReleaseError("server", "Temporary")):
                self.service.poll_once()
            self.assertIsNone(self.store.itch.next_check(3600))
            self.assertEqual(self.store.db.execute("SELECT version FROM itch_checks").fetchone()[0], "v1.0.0")
            clock.return_value += self.sup.library.poll_spacing
            start = clock.return_value

            def busy(*args):
                clock.return_value += 2
                raise ReleaseError("busy", "Try later.")

            with patch.object(self.service.player, "access", busy):
                self.service.poll_once()
            clock.return_value = start + self.sup.library.poll_spacing
            self.assertEqual(self.store.itch.next_check(3600), GID)
            self.fake.demo = upload("demo", seq=2)
            self.service.poll_once()
            self.assertTrue(self.service.updates[GID][-1])
            clock.return_value += self.sup.library.poll_spacing
            self.assertIsNone(self.store.itch.next_check(3600))

    def test_denied_authenticated_poll_retains_public_version(self):
        self.detail()
        self.start("demo")
        self.state("done")
        with patch.object(self.service.player, "access", side_effect=ReleaseError("denied", "Not available.")):
            self.service.poll_once()
        hint = self.store.db.execute("SELECT version, retry_at FROM itch_checks WHERE game=?", (GID,)).fetchone()
        self.assertEqual(tuple(hint), ("v1.0.0", None))

    def test_non_usd_price_and_partial_processing(self):
        self.fake.public.routes[PUBLIC["links"]["self"] + "/data.json"] = dict(PUBLIC, price="€4,99")
        self.assertEqual(self.detail()["price"], "€4,99")
        self.connect()
        self.fake.full["build"]["state"] = "processing"
        actions = self.detail()["itch_actions"]
        self.assertIn("demo", actions)
        self.assertNotIn("buy", actions)

    def test_checkout_survives_republication_but_not_withdrawal(self):
        directory = self.store.itch.directory
        directory.clock.marker = self.home / "marker"
        directory.clock.marker.touch()
        stamp = int(time.time()) - 10
        row = dict(DIRECT, title="Star Hop", slug="star-hop", channels={itch.channel(self.store.client.arch): "v1.0.0"})
        directory.state = itch_directory.Snapshot(stamp, {GID: row})
        self.detail(itch_directory.identity(row, stamp))
        self.start("buy")
        self.state("checkout")
        deadline = self.service.active.deadline
        directory.state = itch_directory.Snapshot(stamp + 1, {GID: row})
        # A poll can observe the new snapshot before the notification.
        self.service._check(self.service.active)
        directory.notify()
        self.assertEqual(self.service.active.expected, itch_directory.identity(row, stamp + 1))
        self.assertEqual(self.service.active.deadline, deadline)
        self.ok("itch_recheck", operation=self.name)
        self.state("recovery")
        directory.state = itch_directory.Snapshot(stamp + 2, {})
        directory.notify()
        self.assertEqual(self.state("error")["error"], "catalog_mismatch")
        self.assertIsNone(self.service.active)
        self.assertFalse(self.c.events("download"))

    def test_pairing_survives_unchanged_refresh_but_rejects_a_new_slug_or_withdrawal(self):
        directory = self.store.itch.directory
        stamp = int(time.time()) - 10
        row = dict(DIRECT, title="Star Hop", slug="star-hop", channels={itch.channel(self.store.client.arch): "v1.0.0"})
        self.fake.finish = threading.Event()
        for listings in ({GID: dict(row, slug="different")}, {}):
            with self.subTest(listings=listings):
                directory.state = itch_directory.Snapshot(stamp, {GID: row})
                self.detail(itch_directory.identity(row, stamp))
                self.start("buy")
                self.state("pairing")
                op = self.service.active
                directory.state = itch_directory.Snapshot(stamp + 1, {GID: row})
                self.service._check(op)
                directory.notify()
                self.assertIs(self.service.active, op)
                directory.state = itch_directory.Snapshot(stamp + 2, listings)
                directory.notify()
                self.assertEqual(self.state("error")["error"], "catalog_mismatch")
                self.assertTrue(op.signal.is_set())
                stamp += 3
        self.fake.finish.set()
        self.service.library.pool.shutdown(wait=True)
        self.assertFalse(any(path == "/oauth/token" for _, path, *_ in self.fake.calls))
        self.assertFalse(self.ok("itch_account")["connected"])

    def test_stale_page_and_intent_require_a_reload_before_starting(self):
        directory = self.store.itch.directory
        stamp = int(time.time()) - 10
        row = dict(DIRECT, title="Star Hop", slug="star-hop", channels={itch.channel(self.store.client.arch): "v1.0.0"})
        directory.state = itch_directory.Snapshot(stamp, {GID: row})
        self.detail(itch_directory.identity(row, stamp))
        directory.state = itch_directory.Snapshot(stamp + 1, {GID: row})
        for cmd, extra in (("itch_start", dict(operation="a" * 16, action="buy")), ("game", {})):
            reply = self.c.call(cmd, **self.page, **extra)
            self.assertEqual((reply["error"], reply["itch_generation"]), ("catalog_refresh", stamp + 1))
        self.assertIsNone(self.service.active)
        self.assertIsNotNone(directory.state.entry(GID))

    def test_checkout_worker_reports_new_generation_before_notice_on_clock_loss(self):
        directory = self.store.itch.directory
        directory.clock.marker = self.home / "marker"
        directory.clock.marker.touch()
        stamp = int(time.time()) - 10
        row = dict(DIRECT, title="Star Hop", slug="star-hop", channels={itch.channel(self.store.client.arch): "v1.0.0"})
        directory.state = itch_directory.Snapshot(stamp, {GID: row})
        self.detail(itch_directory.identity(row, stamp))
        self.start("buy")
        self.state("checkout")
        with self.sup.lock:
            directory.clock.marker.unlink()
            directory.state = itch_directory.Snapshot(stamp + 1, {GID: row})
        error = self.state("error")
        self.assertEqual((error["error"], error["itch_generation"]), ("catalog_expired", stamp + 1))
        directory.notify()
        self.assertNotIn("buy", self.detail(itch_directory.identity(row, stamp + 1))["itch_actions"])

    def test_pre_sync_partial_search_completes_after_other_provider_fails(self):
        self.store.client.directory.clock.marker = self.home / "not-synced"
        self.fake.public.routes[itch_catalog.URL] = document(int(time.time()) + 3600)
        self.store.itch.directory.refresh_background()
        self.assertTrue(self.store.itch.directory.pending)
        self.assertTrue(self.store.itch.search("star")["loading"])
        with self.assertRaises(ReleaseError):
            self.store.client.directory.refresh_background()
        result = self.store.itch.search("star")
        self.assertFalse(result["loading"])
        self.assertEqual([g["source"] for g in result["games"]], ["itch"])

    def test_cold_search_keeps_loading_until_both_providers_answer(self):
        stamp = int(time.time()) - 30
        self.fake.public.routes.update({catalog.URL: github_doc(stamp), itch_catalog.URL: document(stamp)})
        ready = {url: threading.Event() for url in (catalog.URL, itch_catalog.URL)}

        def fetch(request, timeout):
            if not ready[request.full_url].wait(5):
                raise TimeoutError
            return self.fake.public.open(request, timeout)

        self.store.client.open = fetch
        try:
            first = self.ok("github_search", query="star", providers=True)
            self.assertTrue(first["loading"])
            self.assertFalse(first["games"])
            ready[itch_catalog.URL].set()
            self.assertTrue(self.c.wait_event("catalog_changed", provider="itch", timeout=2))
            partial = self.ok("github_search", query="star", providers=True)
            self.assertTrue(partial["loading"])
            self.assertEqual([g["source"] for g in partial["games"]], ["itch"])
            ready[catalog.URL].set()
            self.assertTrue(self.c.wait(lambda m: m.get("event") == "catalog_changed"
                                        and m.get("provider", "github") == "github", timeout=2))
            complete = self.ok("github_search", query="star", providers=True)
            self.assertFalse(complete["loading"])
            self.assertEqual([g["source"] for g in complete["games"]], ["github", "itch"])
        finally:
            for event in ready.values():
                event.set()

    def test_cold_search_announces_unavailability_only_after_both_fail(self):
        self.c.call("github_search", query="star", providers=True)
        self.assertTrue(self.c.wait_event("catalog_changed", provider="itch", timeout=2))
        self.assertTrue(self.c.wait(lambda m: m.get("event") == "catalog_changed"
                                    and m.get("provider", "github") == "github", timeout=2))
        self.assertEqual(self.c.call("github_search", query="star", providers=True)["error"], "catalog_unavailable")

    def test_catalog_expiry_and_recycled_address(self):
        directory = self.store.itch.directory
        directory.clock.marker = self.home / "marker"
        directory.clock.marker.touch()
        stamp = int(time.time())
        row = dict(DIRECT, title="Star Hop", slug="star-hop", channels={itch.channel(self.store.client.arch): "v1.0.0"})
        directory.state = itch_directory.Snapshot(stamp, {GID: row})
        expected = itch_directory.identity(row, stamp)
        self.detail(expected)
        self.start("buy")
        self.state("checkout")
        directory.clock.marker.unlink()
        directory.notify()
        self.assertEqual(self.state("error")["error"], "catalog_expired")
        self.assertIsNone(self.service.active)
        self.assertNotIn("buy", self.detail(expected)["itch_actions"])
        self.fake.public.routes[PUBLIC["links"]["self"] + "/data.json"] = dict(PUBLIC, id=ID+1)
        self.start("buy")
        self.c.wait_event("catalog_changed", since=self.mark, provider="itch", timeout=2)
        self.assertIsNone(directory.state.entry(GID))
        self.assertEqual(self.store.games(), [])


if __name__ == "__main__":
    unittest.main()
