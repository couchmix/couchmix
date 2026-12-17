"""Exercise the reporter without an internet connection or player data."""
import asyncio
from contextlib import suppress
import gzip
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from reporter import bundle, config, sentry
from reporter.boot_check import Faults
from reporter.service import Reporter


DSN = "https://" + "a" * 32 + "@o123.ingest.us.sentry.io/456"
ID = "0123456789abcdef" * 2
REBOOT = "2026-12-13T13:07:00+00:00 rebooting: couchmix-launcher.service failed repeatedly boot=" + ID + "\n"
GAME = "github:team/song/song"


def unpack(data):
    stream = io.BytesIO(gzip.decompress(data))
    header = json.loads(stream.readline())
    kind = json.loads(stream.readline())
    assert kind["type"] == "event"
    event = json.loads(stream.readline())
    assert event["event_id"] == header["event_id"]
    attachments = {}
    while line := stream.readline():
        item = json.loads(line)
        assert item["type"] == "attachment"
        attachments[item["filename"]] = stream.read(item["length"])
        assert stream.read(1) == b"\n"
    return event, attachments


class Encoding(unittest.TestCase):
    def test_config(self):
        self.assertEqual((config.CONSOLE_DSN, config.WEB_DSN), ("", ""))
        self.assertEqual(config.parse_dsn(DSN), ("o123.ingest.us.sentry.io", "456", "a" * 32))
        for bad in ("", "invalid", DSN[1:], DSN + "?query", DSN + "/next", DSN.replace("@", ":secret@"),
                    DSN.replace("https", "http"), DSN.replace("sentry.io", "sentry.io.example")):
            with self.assertRaises(ValueError):
                config.parse_dsn(bad)

    def test_budget_grouping_and_reference(self):
        rows = [{"t": i / 100, "service": "input", "kind": "pad_removed"} for i in range(10000)]
        context = {"os": {"channel": "beta", "version": "1.2.0", "slot": "B"}, "hardware": {"board": "pi5"}}
        for incident, expected in (
                ({"trigger": "manual"}, ["manual-report", ID]),
                ({"trigger": "game_failure", "game_id": GAME, "reason": "crashed", "rc": 139},
                 ["game-failure", GAME, "crashed", "139"]),
                ({"trigger": "boot_fault", "unit": "couchmix-launcher.service"},
                 ["boot-fault", "couchmix-launcher.service", "pi5"]),
                ({"trigger": "rollback", "failed_version": "2.0.0"}, ["update-rollback", "2.0.0", "pi5"])):
            event, files = unpack(sentry.envelope(ID, time.time(), [{"cpu_pct": 30}], context, rows, incident, True))
            self.assertEqual(event["fingerprint"], expected)
            self.assertEqual(event["environment"], "beta")
            self.assertEqual(event["tags"]["report_ref"], "CM-AERU")
            self.assertEqual(len(event["breadcrumbs"]["values"]), 100)
            self.assertLessEqual(sum(map(len, files.values())), 200000)
            self.assertEqual(json.loads(files["failure.json"]), incident)
            self.assertEqual(json.loads(files["metrics.json"]), [{"cpu_pct": 30}])
            lines = [json.loads(line) for line in files["timeline.jsonl"].splitlines()]
            self.assertEqual(lines, rows[-len(lines):])

    def test_game_aborts_use_the_caller_instead_of_the_libc_raise_site(self):
        failure = {"trigger": "game_failure", "game_id": GAME, "reason": "crashed", "signal": "SIGABRT",
                   "rc": 134, "fault_lib": "libc.so.6", "fault_offset": "0x000000000000aaaa"}
        for offsets in ([], ["0x000000000000bbbb"], ["0x000000000000cccc"]):
            incident = dict(failure, crash_offsets=offsets)
            event, files = unpack(sentry.envelope(ID, 1000, [], {"os": {}, "hardware": {}}, [], incident, False))
            self.assertEqual(event["fingerprint"][-1], offsets[0] if offsets else "134")
            self.assertNotIn("fault_lib", event["tags"])
            self.assertEqual(json.loads(files["failure.json"]), incident)

    def test_breadcrumb_times_preserve_silence_before_an_incident(self):
        rows = [{"t": 120, "service": "input", "kind": "pad_removed"}]
        context = {"os": {}, "hardware": {}}
        for trigger, expected in (("manual", 920), ("boot_fault", 1000)):
            event, _ = unpack(sentry.envelope(ID, 1000, [], context, rows, {"trigger": trigger},
                                              False, incident_time=200))
            self.assertEqual(event["breadcrumbs"]["values"][0]["timestamp"], expected)

    def test_unsynchronized_events_have_no_absolute_time_or_null_group(self):
        rows = [{"t": 12, "service": "input", "kind": "pad_removed"}]
        for trigger in ("boot_fault", "rollback", "game_failure"):
            event, _ = unpack(sentry.envelope(ID, None, [], {"os": {}, "hardware": {}}, rows,
                                              {"trigger": trigger}, True))
            self.assertNotIn("timestamp", event)
            crumb = event["breadcrumbs"]["values"][0]
            self.assertNotIn("timestamp", crumb)
            self.assertEqual(crumb["data"]["t"], 12)
            self.assertIn("unknown", event["fingerprint"])
            self.assertTrue(all(isinstance(part, str) for part in event["fingerprint"]))

    @patch("reporter.sentry.HTTPSConnection")
    def test_transport(self, connect):
        client = connect.return_value
        response = client.getresponse.return_value
        for status, reply, expected in ((200, b"portal", "retry"), (403, b"", "failed"), (429, b"", "retry"),
                                        (503, b"", "retry"), (302, b"", "retry"), (200, b"{}", "retry"),
                                        (200, json.dumps({"id": ID}).encode(), "sent")):
            response.status, response.read.return_value = status, reply
            self.assertEqual(sentry.post(DSN, ID, b"test"), expected)
        method, url, data, headers = client.request.call_args.args
        self.assertEqual((method, url, data), ("POST", "/api/456/envelope/", b"test"))
        self.assertEqual(headers["Content-Encoding"], "gzip")
        self.assertIn("sentry_key=" + "a" * 32, headers["X-Sentry-Auth"])
        client.request.side_effect = TimeoutError
        self.assertEqual(sentry.post(DSN, ID, b"test"), "retry")


class FaultDetection(unittest.TestCase):
    def test_only_positive_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = Path(tmp)
            (results / "unclean").touch()
            (results / "events.jsonl").write_text('{"kind":"kill","reason":"oom"}\n')
            self.assertIsNone(Faults(results).boot)
            log = results / "reboot.log"
            for line in ("not rebooting:", "would reboot:", "user rebooting:", "rebooting"):
                log.write_text(REBOOT.replace("rebooting:", line))
                self.assertIsNone(Faults(results).boot)
            log.write_text(REBOOT[:-1])
            self.assertIsNone(Faults(results).boot)
            log.write_text(REBOOT)
            faults = Faults(results)
            self.assertEqual(faults.boot["previous_boot_id"], ID)
            self.assertNotIn("previous_boot_id", faults.status()["boot_fault"])
            faults.acknowledge("boot", faults.boot["id"])
            self.assertIsNone(Faults(results).boot)
            log.write_text(REBOOT + REBOOT)
            self.assertIsNotNone(Faults(results).boot)
            log.write_text(REBOOT.replace("launcher", "supervisor").split(" boot=")[0] + "\n")
            self.assertEqual(Faults(results).boot["unit"], "couchmix-supervisor.service")


class AsyncCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.results = self.root / "results"
        self.results.mkdir()
        self.queue = self.results / "reporter/queue"
        self.sent = []

    def task(self, target):
        worker = asyncio.create_task(target)

        async def stop():
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
        self.addAsyncCleanup(stop)


class OutboxTests(AsyncCase):
    async def test_renewal_caps_and_expiry(self):
        up = 2
        outbox = sentry.Outbox(self.queue, DSN, lambda *entry: self.sent.append(entry),
                               runtime=self.root, uptime=lambda: up)
        for i in range(12):
            await outbox.save(f"{i:032x}", b"x")
        self.assertEqual(len(list(self.queue.iterdir())), 10)
        for path in self.queue.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        up += sentry.TTL
        self.assertEqual(await outbox._attempt(), "empty")
        self.assertEqual(len(self.sent), 12)
        for i in range(4):
            await outbox.save(f"{i:032x}", b"x" * 900000)
        self.assertEqual(len(list(self.queue.iterdir())), 3)

    async def test_network_recovery_after_restart(self):
        await sentry.Outbox(self.queue, DSN, self.fail, runtime=self.root).save(ID, b"queued")
        attempted, delivered = asyncio.Event(), asyncio.Event()
        loop = asyncio.get_running_loop()

        def send(dsn, event, data):
            self.assertEqual((event, data), (ID, b"queued"))
            if not attempted.is_set():
                loop.call_soon_threadsafe(attempted.set)
                return "retry"
            return "sent"

        box = sentry.Outbox(self.queue, DSN, lambda event, state: delivered.set() if state == "sent" else None,
                            runtime=self.root, send=send)
        self.task(box.run())
        await asyncio.wait_for(attempted.wait(), 2)
        box.reconnect()
        await asyncio.wait_for(delivered.wait(), 2)
        self.assertEqual(list(self.queue.iterdir()), [])

    async def test_offline_boot_time_step_and_reporter_restart(self):
        now, up, synced = time.time(), 12, False
        def make():
            return sentry.Outbox(self.queue, DSN, lambda *args: self.sent.append(args), runtime=self.root,
                                 clock=lambda: now, uptime=lambda: up, synced=lambda: synced,
                                 send=lambda *args: "sent")
        await make().save(ID, b"queued")
        now, up, synced = now + 40 * 86400, 29, True
        box = make()
        paths, _ = await box._pending()
        self.assertEqual(len(paths), 1)
        self.assertAlmostEqual(paths[0].stat().st_mtime, now - 17, places=4)
        self.assertEqual(await box._attempt(), "sent")
        self.assertEqual(self.sent, [(ID, "sent")])

    async def test_backwards_jump_protects_newest_in_full_queue(self):
        now, up = time.time(), 50
        box = sentry.Outbox(self.queue, DSN, lambda *args: self.sent.append(args), runtime=self.root,
                            clock=lambda: now, uptime=lambda: up, synced=lambda: True)
        for i in range(sentry.MAX_FILES):
            await box.save(f"{i:032x}", b"queued")
            up += 1
        now -= 10 * 86400
        await box.save(ID, b"newest")
        self.assertEqual((self.queue / (ID + ".env.gz")).read_bytes(), b"newest")
        self.assertEqual(self.sent, [("0" * 32, "failed")])

    async def test_previous_boot_waits_for_trusted_expiry_before_upload(self):
        synced = False
        self.queue.mkdir(parents=True)
        path = self.queue / (ID + ".env.gz")
        path.write_bytes(b"expired")
        old = time.time() - sentry.TTL - 1
        os.utime(path, (old, old))
        box = sentry.Outbox(self.queue, DSN, lambda *args: self.sent.append(args), runtime=self.root,
                            uptime=lambda: 75, synced=lambda: synced, send=self.fail)
        self.assertEqual(await box._attempt(), "retry")
        self.assertTrue(path.exists())
        synced = True
        self.assertEqual(await box._attempt(), "empty")
        self.assertEqual(self.sent, [(ID, "failed")])

    async def test_in_flight_report_is_not_evicted_during_concurrent_save(self):
        up = 10
        started, release = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()

        def send(dsn, event_id, payload):
            loop.call_soon_threadsafe(started.set)
            release.wait(2)
            return "sent"

        box = sentry.Outbox(self.queue, DSN, lambda *args: self.sent.append(args),
                            runtime=self.root, uptime=lambda: up, send=send)
        for i in range(sentry.MAX_FILES):
            await box.save(f"{i:032x}", b"queued")
            up += 1
        attempt = asyncio.create_task(box._attempt())
        await asyncio.wait_for(started.wait(), 2)
        await box.save(ID, b"newest")
        release.set()
        self.assertEqual(await attempt, "sent")
        # 0x0000...0 was in-flight and delivered; 0x0000...1 (oldest idle) was evicted instead.
        self.assertIn((f"{0:032x}", "sent"), self.sent)
        self.assertNotIn((f"{0:032x}", "failed"), self.sent)
        self.assertIn((f"{1:032x}", "failed"), self.sent)


class ServiceTests(AsyncCase):
    async def connect(self, dsn=DSN, send=None):
        def sender(*args):
            self.sent.append(args)
            return "sent"

        self.service = Reporter(self.results, self.root, dsn, send=send or sender)
        self.task(self.service.run())
        async with asyncio.timeout(3):
            while not self.service.socket.exists():
                await asyncio.sleep(.01)
        self.reader, self.writer = await asyncio.open_unix_connection(self.service.socket)
        self.addCleanup(self.writer.close)
        self.assertEqual(self.service.socket.stat().st_mode & 0o777, 0o600)

    async def call(self, cmd, **fields):
        self.writer.write(sentry.encode({"cmd": cmd, **fields}) + b"\n")
        return await self.read()

    async def read(self):
        return json.loads(await asyncio.wait_for(self.reader.readline(), 3))

    async def test_no_dsn_no_collection_or_delivery(self):
        await self.connect("")
        self.assertFalse((await self.call("status"))["enabled"])
        self.assertFalse((await self.call("report", trigger="manual", restricted=False))["ok"])
        self.assertFalse(self.queue.exists())
        self.assertFalse(self.sent)

    async def test_game_and_manual_over_real_sockets(self):
        async def supervisor(reader, writer):
            self.assertEqual(json.loads(await reader.readline()), {"cmd": "status"})
            writer.write(sentry.encode({"reply_to": "status", "ok": True, "parental": {"enabled": False},
                                        "session_players": [{"slot": 1, "profile": "private_text"}],
                                        "pending_pads": [{"key": "private_text", "name": "private_text"}],
                                        "update": {"board": "pi5", "current_version": "2.0.0"}}) + b"\n")
            writer.write(sentry.encode({"event": "profiles", "profiles": [
                {"id": "p2", "name": "private_text", "avatar": 2}]}) + b"\n")
            writer.write(sentry.encode({"event": "terminated", "game": GAME, "reason": "oom", "rc": 137,
                                        "t": time.monotonic(), "memory_peak": 123, "detail": "private_text",
                                        "game_runtime": "web", "launch_id": "000001-github-team-song-song-34",
                                        "profile": "private_text"}) + b"\n")
            await reader.read()
            writer.close()

        async def system(reader, writer):
            self.assertEqual(json.loads(await reader.readline()), {"cmd": "info"})
            writer.write(b'{"event":"system","network":{"connectivity":"none","ssid":"private_text"}}\n')
            writer.write(b'{"reply_to":"info","ok":true,"versions":{"kernel":"6.10.2"}}\n')
            await reader.read()
            writer.close()

        for server, name in ((supervisor, "couchmix.sock"), (system, "couchmix-system.sock")):
            await self.enterAsyncContext(await asyncio.start_unix_server(server, self.root / name))
        await self.connect()
        async with asyncio.timeout(3):
            while not self.service.failures or "versions" not in self.service.info:
                await asyncio.sleep(.01)
        self.assertFalse(self.sent)
        self.assertFalse(self.queue.exists())
        r = await self.call("report", trigger="game_failure", game=GAME, reason="oom", request_id="request",
                            restricted=False, launch_id="000001-github-team-song-song-34")
        self.assertEqual(r["state"], "queued")
        self.assertTrue(r["offline"])
        self.assertEqual(r["request_id"], "request")
        self.assertEqual(r["qr_url"], config.REPORT_URL + "#id=" + r["event_id"])
        self.assertEqual((await self.read())["state"], "sent")
        payload = self.sent[0][2]
        self.assertNotIn(b"private_text", gzip.decompress(payload))
        event, files = unpack(payload)
        self.assertEqual(event["tags"]["report_ref"], r["ref"])
        self.assertEqual(json.loads(files["failure.json"])["memory_peak"], 123)
        self.assertEqual(event["tags"]["game_runtime"], "web")
        manual = await self.call("report", trigger="manual", restricted=False)
        self.assertEqual((await self.read())["state"], "sent")
        self.assertNotEqual(manual["event_id"], r["event_id"])
        self.assertNotIn(b"private_text", gzip.decompress(self.sent[-1][2]))
        event, _ = unpack(self.sent[-1][2])
        self.assertEqual(event["tags"]["kernel"], "6.10.2")

    async def test_first_online_and_reconnect_wake_sender(self):
        await self.connect()
        with patch.object(self.service.outbox, "reconnect") as wake:
            full = {"event": "system", "network": {"connectivity": "full"}}
            self.service.on_system(full)
            self.service.on_system(full)
            wake.assert_called_once()
            self.service.on_system({"event": "system", "network": {"connectivity": "none"}})
            self.service.on_system(full)
            self.assertEqual(wake.call_count, 2)
            reply = await self.call("report", trigger="game_failure", game=GAME, reason="crashed")
            self.assertFalse(reply["offline"])
            self.assertEqual((await self.read())["state"], "sent")

    async def test_restricted_and_rollback(self):
        (self.results / "reboot.log").write_text(REBOOT)
        await self.connect()
        self.assertFalse((await self.call("report", trigger="manual", restricted=False))["ok"])
        fault = (await self.call("status"))["boot_fault"]
        r = await self.call("report", trigger="boot_fault", fault_id=fault["id"], restricted=False)
        self.assertTrue(r["ok"])
        self.assertIsNone(r["qr_url"])
        self.assertEqual({(await self.read())["event"] for _ in range(2)}, {"delivery", "report_status"})
        self.assertIsNone(Faults(self.results).boot)
        self.assertFalse((await self.call("report", trigger="boot_fault", fault_id=fault["id"]))["ok"])
        rollback = {"failed_version": "1.2.3", "attempt": "unique", "seen": False}
        self.service.on_supervisor({"event": "system_update", "update": {"rollback": rollback}})
        self.assertIsNone((await self.read())["rollback_sent"])
        r = await self.call("report", trigger="rollback", failed_version="1.2.3")
        self.assertTrue(r["ok"])
        self.assertIsNone(r["qr_url"])
        self.assertEqual({(await self.read())["event"] for _ in range(2)}, {"delivery", "report_status"})
        faults = Faults(self.results)
        faults.update({"rollback": rollback})
        self.assertEqual(faults.status()["rollback_sent"], "1.2.3")
        faults.update({"rollback": dict(rollback, attempt="next")})
        self.assertIsNone(faults.status()["rollback_sent"])

    async def test_rollback_selects_only_the_supervisors_trial_and_never_uploads_join_keys(self):
        proc = self.root / "proc"
        boot = proc / "sys/kernel/random/boot_id"
        boot.parent.mkdir(parents=True)
        boot.write_text("b" * 32)
        self.enterContext(patch.object(bundle, "PROC", proc))
        attempt = "009acf49-3587-48fe-8097-f371cc8d36a7"
        other = "5b6673c4-e45b-45ff-a557-b02c33c7a3fa"
        records = [dict(kind="supervisor_start", t=5, boot_id="a" * 32, trial_attempt=other),
                   dict(kind="pause", t=30), dict(kind="supervisor_start", t=6, boot_id=ID, trial_attempt=attempt),
                   dict(kind="launch", t=8), dict(kind="kill", t=132, sig="SIGKILL")]
        (self.results / "events.jsonl").write_bytes(b"".join(sentry.encode(r) + b"\n" for r in records))
        await self.connect()
        self.assertTrue((await self.call("status"))["enabled"])
        rollback = dict(failed_version="1.2.3", attempt=attempt, seen=False, reason="/home/private")
        self.service.on_supervisor({"event": "system_update", "update": {"rollback": rollback}})
        await self.read()
        r = await self.call("report", trigger="rollback", failed_version="1.2.3",
                            trial_attempt=other, previous_boot_id="a" * 32)
        self.assertTrue(r["ok"])
        self.assertEqual({(await self.read())["event"] for _ in range(2)}, {"delivery", "report_status"})
        payload = self.sent[0][-1]
        event, files = unpack(payload)
        self.assertEqual(json.loads(files["timeline.jsonl"])["kind"], "kill")
        self.assertEqual([b["message"] for b in event["breadcrumbs"]["values"]], ["kill"])
        self.assertEqual(json.loads(files["metrics.json"]), [])
        for private in (ID, attempt, other, "/home/private", "trial_attempt", "boot_id"):
            self.assertNotIn(private.encode(), gzip.decompress(payload))

    async def test_dismissal_does_not_send(self):
        (self.results / "reboot.log").write_text(REBOOT)
        await self.connect()
        fault = (await self.call("status"))["boot_fault"]
        self.assertTrue((await self.call("dismiss_boot", fault_id=fault["id"]))["ok"])
        self.assertIsNone((await self.read())["boot_fault"])
        self.assertIsNone(Faults(self.results).boot)
        self.assertFalse(self.sent)

    async def test_store_offsets_and_fault_library_are_rechecked_before_grouping(self):
        await self.connect()
        pc, offset = "0x000000000000ab12", "0x0000000000001234"
        for game, runtime, lib, key in (
                (GAME, "native", "libvulkan_panfrost.so", "libvulkan_panfrost.so+" + offset),
                ("itch:23", "native", "private.so", pc),
                ("dev:private", "native", "libvulkan_panfrost.so", "139"),
                (GAME, "web", "libvulkan_panfrost.so", "139")):
            self.service.on_supervisor({"event": "terminated", "reason": "crashed", "game": game,
                                        "game_runtime": runtime, "rc": 139, "crash_offsets": [pc],
                                        "fault_lib": lib, "fault_offset": offset,
                                        "backtrace": [{"file": "/home/private/name"}]})
            r = await self.call("report", trigger="game_failure", game=game, reason="crashed", restricted=True)
            self.assertTrue(r["ok"])
            self.assertEqual((await self.read())["state"], "sent")
            event, files = unpack(self.sent[-1][-1])
            self.assertNotIn(b"private", gzip.decompress(self.sent[-1][-1]))
            self.assertEqual(event["fingerprint"][-1], key)
            self.assertEqual("fault_lib" in event["tags"], key.endswith(offset))
            self.assertEqual("crash_offsets" in json.loads(files["failure.json"]), key != "139")

    async def test_malformed_peer_fields_do_not_crash_handlers(self):
        await self.connect()
        self.service.on_system({"event": "system", "network": "offline"})
        self.assertFalse(self.service.online)
        self.service.on_supervisor({"event": "system_update", "update": ["bad"]})
        self.assertEqual(self.service.update, {})
        self.assertTrue((await self.call("status"))["ok"])
