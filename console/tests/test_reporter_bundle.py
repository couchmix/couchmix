"""Read-only, synthetic telemetry fixtures. No live console, game or network required."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from reporter import bundle, recorder


class Files(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.proc, self.sys = self.root / "proc", self.root / "sys"
        self.results = self.root / "results"
        self.results.mkdir()

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)


class Samples(Files):
    def setUp(self):
        super().setUp()
        self.now = 1
        self.write("proc/meminfo", "MemTotal:     256 kB\nMemAvailable:  64 kB\n")
        self.write("proc/stat", "cpu 0 0 0 0 0 0 0 0 0 0\n")
        self.write("proc/uptime", "25.0 80.0\n")
        self.write("proc/pressure/io", "some avg10=0.27 avg60=0.31 total=1000\nfull avg10=0.03 avg60=0.09 total=17\n")
        self.write("sys/class/thermal/thermal_zone0/temp", "42000")
        self.write("sys/class/thermal/cooling_device0/type", "cpufreq")
        self.write("sys/class/thermal/cooling_device0/cur_state", "1")
        self.rec = recorder.Recorder(proc=self.proc, sys=self.sys, clock=lambda: self.now)
        self.rec.pi = False

    def test_in_memory_sampling_and_expiry(self):
        self.rec.sample()
        self.assertNotIn("cpu_pct", self.rec.snapshot()[0])
        self.write("proc/stat", "cpu 10 1 4 75 5 1 2 2 10 0\ncpu0 0 0 0 0\n")
        self.now = 2
        self.rec.sample()
        self.assertEqual(self.rec.snapshot()[-1], {
            "t": 2, "cpu_pct": 20, "temperature_c": 42, "thermal_capped": True, "uptime_s": 25.0,
            "psi_io_some_avg10": 0.27, "psi_io_full_avg10": 0.03,
            "ram_total": 256 << 10, "ram_available": 64 << 10, "ram_used": 192 << 10,
        })
        for self.now in range(3, 125):
            self.rec.sample()
        samples = self.rec.snapshot()
        self.assertEqual([s["t"] for s in samples], list(range(5, 125)))
        self.assertFalse(list(self.results.iterdir()))
        self.now += 120
        self.assertEqual(self.rec.snapshot(), [])
        self.assertEqual(len(samples), 120)  # snapshot remains frozen

    def test_missing_and_unreadable_sensors_and_firmware_flags(self):
        self.write("proc/stat", "")
        self.write("proc/meminfo", "MemAvailable: -1 kB")
        self.write("sys/class/thermal/thermal_zone0/temp", "offline")
        (self.proc / "uptime").unlink()
        self.rec.pi = True
        with patch.object(recorder.subprocess, "run") as run:
            run.return_value.stdout = b"throttled=0x50001\n"
            run.return_value.returncode = 0
            self.rec.sample()
            row = self.rec.snapshot()[0]
            self.assertEqual(row["throttle"], {"now": ["under-voltage"], "since_boot": ["under-voltage", "throttled"]})
            self.assertTrue({"cpu_pct", "ram_available", "temperature_c", "uptime_s"}.isdisjoint(row))
            self.now += 1
            self.rec.sample()
            self.assertEqual(run.call_count, 1)  # cached between 5 s polls
            self.assertEqual(self.rec.snapshot()[-1]["throttle"], row["throttle"])
            run.side_effect = OSError
            self.now += recorder.PI_THROTTLE_INTERVAL
            self.rec.sample()
            self.assertEqual(run.call_count, 2)
            self.assertNotIn("throttle", self.rec.snapshot()[-1])


class Bundle(Files):
    attempt = "009acf49-3587-48fe-8097-f371cc8d36a7"
    game = "github:games/tile/test"
    launch = "000102-github-games-tile-test-584687924"
    earlier = "a" * 32
    current = "b" * 32

    def setUp(self):
        super().setUp()
        self.write("proc/sys/kernel/random/boot_id", self.current)
        for path, value in (("SYS", self.sys), ("PROC", self.proc)):
            context = patch.object(bundle, path, value)
            context.start()
            self.addCleanup(context.stop)

    def logs(self, name, *rows):
        self.write("results/" + name, "".join(json.dumps(row) + "\n" for row in rows))

    def build(self, system=None, info=None, update=None, metrics=None, **incident):
        incident.setdefault("trigger", "manual")
        incident.setdefault("t", 200.0)
        return bundle.build(self.results, metrics or [], system or {}, info or {}, update or {}, incident)

    def test_context_and_failure_are_projections(self):
        self.write("proc/cpuinfo", "CPU part\t: 0xd0b\nSerial: DO-NOT-SEND\n")
        self.write("proc/meminfo", "MemTotal: 1024 kB\nMemAvailable: 640 kB\n")
        self.write("proc/net/wireless", "wlan0: 0000  70.  -39.  -256\n")
        self.write("sys/class/watchdog/watchdog0/bootstatus", "32")
        system = {
            "network": {"wifi": {"connected": True, "device": "wlan0", "ssid": "Café", "signal": 77,
                                 "bssid": "aa:bb:cc:dd:ee:ff"}, "addresses": ["10.0.0.1", "fe80::1"],
                        "connectivity": "limited", "job": {"error": "no_internet", "ssid": "Café"}},
            "device": {"board": "pi5", "arch": "arm64", "model": "DO-NOT-SEND",
                       "gpus": [{"driver": "v3d", "device": "0x0091", "cards": ["DO-NOT-SEND"]}],
                       "hardware_warnings": [{"code": "no_hardware_gpu", "summary": "DO-NOT-SEND"}]},
            "display": {"outputs": [{"name": "HDMI-A-1", "display": "DO-NOT-SEND",
                                     "mode": {"width": 1280, "height": 720, "hz": 60, "name": "DO-NOT-SEND"}}],
                        "screen": {"power": "off"}},
            "sound": {"muted": True, "volume": 68, "output": "HDMI / DO-NOT-SEND"},
            "identity": {"id": "DO-NOT-SEND", "name": "private.local"},
            "devmode": {"keys": [{"label": "DO-NOT-SEND"}]},
        }
        info = {"versions": {"os": "Debian GNU/Linux 13 (trixie)", "runner": "1234fedcba",
                             "kernel": "6.12.48+rpt-rpi-2712", "labwc": "0.8.6", "launcher": "DO-NOT-SEND"},
                "hardware": {"memory_max_mb": 3072, "graphics": {"vulkan": "1.3", "gles": "3.2"}},
                "slots": {"0": {"connected": True, "key": "DO-NOT-SEND"}}}
        update = {"current_version": "0.4.1-beta.4", "active_slot": "A", "channel": "beta", "error": "DO-NOT-SEND"}
        metrics = [{"throttle": {"now": ["under-voltage", "DO-NOT-SEND"], "since_boot": ["throttled"]}}]
        context, timeline, failure = self.build(
            system, info, update, metrics, trigger="game_failure", game=self.game, reason="crashed",
            launch_id=self.launch, rc=139, ran_s=2.9, memory_peak=2048, tasks_peak=8, tasks_refused=0,
            consecutive_failures=2, game_runtime="native", game_version="test/v1.2.0", game_channel="stable",
            detail="from /home/Alice/DO-NOT-SEND", profile="Alice", contact="DO-NOT-SEND",
            backtrace=[{"function": "DO-NOT-SEND"}],
        )
        self.assertEqual(failure, {"trigger": "game_failure", "game_id": self.game, "reason": "crashed",
                                   "launch_id": self.launch, "rc": 139, "signal": "SIGSEGV", "ran_s": 2.9,
                                   "memory_peak": 2048, "tasks_peak": 8, "tasks_refused": 0,
                                   "consecutive_failures": 2, "game_runtime": "native", "game_version": "v1.2.0",
                                   "game_channel": "stable"})
        self.assertEqual(context["network"], {"kind": "wifi", "connectivity": "limited", "signal_pct": 77,
                                              "error": "no_internet", "signal_dbm": -39})
        self.assertEqual(context["hardware"]["gpus"], [{"driver": "v3d", "device": "0x0091"}])
        self.assertEqual(context["hardware"]["watchdog_bootstatus"], [32])
        self.assertEqual(context["hardware"]["cpu_parts"], ["0xd0b"])
        self.assertTrue(context["hardware"]["throttled"])
        self.assertEqual(context["hardware"]["warnings"], ["no_hardware_gpu"])
        self.assertEqual(context["display"]["outputs"], [{"connector": "HDMI-A", "width": 1280, "height": 720, "hz": 60}])
        self.assertEqual(context["os"]["kernel"], "6.12.48+rpt-rpi-2712")
        self.assertEqual(context["os"]["slot"], "A")
        self.assertEqual(context["sound"], {"kind": "hdmi", "volume": 68, "muted": True})
        self.assertEqual(context["controllers"]["count"], 1)
        self.assertEqual(timeline, [])
        payload = json.dumps([context, failure], ensure_ascii=False)
        for secret in ("Café", "DO-NOT-SEND", "Alice", "aa:bb", "10.0.0.1", "fe80::", "private.local"):
            self.assertNotIn(secret, payload)

    def test_bluetooth_audio_keeps_device_names_and_addresses_private(self):
        name, address = "Jane's AirPods", "11:22:33:44:55:66"
        device = dict(name=name, address=address, device_kind="audio")
        self.logs("launcher.jsonl", dict(kind="screen", screen="audiopair", t=100, **device))
        events = ("found", "pairing", "connected", "failed", "forgotten", "session_done",
                  "audio_profile_failed", "audio_state_failed", "boot_audio_failed")
        self.logs("bt-events.jsonl", *(dict(kind="event", event=kind, t=101 + n, **device,
                                           detail=name, error=address, found=[device])
                                       for n, kind in enumerate(events)))
        report = self.build(system={"sound": {"output_kind": "bluetooth", "output": name,
                                               "sink": "bluez_output." + address}})
        context, timeline, _ = report
        self.assertEqual(context["sound"], {"kind": "bluetooth"})
        self.assertEqual(timeline[0]["screen"], "audiopair")
        self.assertEqual([row["kind"] for row in timeline[1:]], list(events))
        for secret in (name, address):
            self.assertNotIn(secret, json.dumps(report))
            self.assertEqual(bundle._sound({"output_kind": secret, "output": "HDMI"}), {"kind": "hdmi"})
        self.assertEqual(bundle._sound({"output_kind": "bluetooth", "output": "USB speaker"}),
                         {"kind": "bluetooth"})

    def test_timeline_joins_five_sources_skips_private_events_and_malformed_input(self):
        private = "11:22:33:44:55:66"
        self.logs("events.jsonl.1", {"kind": "launch", "t": 79}, {"kind": "launched", "t": 92, "cart": private})
        self.logs("events.jsonl", {"kind": "cmd", "cmd": "parental_unlock", "pin": "8291", "t": 95},
                  {"kind": "kill", "t": 163, "profile": "Alice", "diagnostics": {"sample_status": "cached",
                      "threads": {"states": {"R": 2, "Alice": 2}, "running": ["DO-NOT-SEND"]}}},
                  {"kind": "terminated", "t": 200, "reason": "crashed", "detail": "DO-NOT-SEND"},
                  {"kind": "state", "t": 201, "state": "idle"})
        self.logs("input.jsonl", {"kind": "pad_added", "t": 88, "key": private, "name": "Alice", "type": 7,
                                  "vendor": "054c", "product": "0ce6", "layout": "playstation"},
                  {"kind": "press", "t": 111, "action": "left"}, {"kind": "pad_silent", "t": 137, "key": private})
        self.logs("bt-events.jsonl", {"kind": "rssi", "t": 95, "rssi": -70, "address": private},
                  {"kind": "event", "event": "disconnected", "t": 136, "address": private, "name": "Alice"})
        self.logs("system.jsonl", {"kind": "network", "t": 99, "wifi": "DO-NOT-SEND", "connectivity": "full"},
                  {"kind": "cmd", "ssid": "DO-NOT-SEND", "t": 91})
        self.logs("launcher.jsonl", {"kind": "screen", "t": 96, "screen": "home"},
                  {"kind": "profile_submit", "t": 100, "name": "Alice"},
                  {"kind": "itch", "t": 101, "token": "DO-NOT-SEND"},
                  {"kind": "frames", "t": 156, "p95_ms": 32.4, "ui_dropped": 2, "anims": [private]})
        with (self.results / "launcher.jsonl").open("ab") as stream:
            stream.write(b'bad\n{"kind":"frames","t": NaN}\n{"kind":"frames","t":156}')
        context, timeline, failure = self.build()
        self.assertEqual([r["t"] for r in timeline], [88, 92, 95, 96, 99, 136, 137, 156, 163, 200])
        self.assertEqual({r["service"] for r in timeline}, set(bundle.SOURCES))
        self.assertEqual(timeline[-2]["thread_counts"], {"R": 2})
        self.assertEqual(context["controllers"]["devices"], [{"model": "ps5", "transport": "bluetooth",
            "vendor": "054c", "product": "0ce6", "layout": "playstation"}])
        body = json.dumps([context, timeline, failure], allow_nan=False)
        for secret in (private, "Alice", "DO-NOT-SEND", "8291", "left"):
            self.assertNotIn(secret, body)

    def test_boot_ids_are_local_boundaries_even_with_overlapping_timestamps(self):
        self.logs("events.jsonl", {"kind": "supervisor_start", "boot_id": self.earlier, "t": 1},
                  {"kind": "launch", "t": 130}, {"kind": "supervisor_start", "t": 145, "boot_id": self.earlier},
                  {"kind": "kill", "t": 155}, {"kind": "supervisor_start", "t": 100, "boot_id": self.current},
                  {"kind": "state", "state": "running", "t": 133})
        self.logs("input.jsonl", {"kind": "input_starting", "boot_id": self.current, "t": 127},
                  {"kind": "pad_added", "key": "usb-123", "t": 138})
        current, timeline, _ = self.build()
        self.assertEqual([r["t"] for r in timeline], [100, 133, 138])
        self.assertEqual(current["controllers"]["devices"], [{"transport": "usb"}])
        context, timeline, failure = self.build(trigger="boot_fault", previous_boot_id=self.earlier,
                                                unit="couchmix-supervisor.service")
        self.assertEqual([r["t"] for r in timeline], [130, 145, 155])
        self.assertEqual(failure, {"trigger": "boot_fault", "unit": "couchmix-supervisor.service"})
        self.assertNotIn(self.earlier, json.dumps([context, timeline, failure]))
        self.assertNotIn("network", context)
        self.assertEqual(self.build(trigger="boot_fault")[1], [])
        self.assertEqual(self.build(trigger="rollback", failed_version="1.2.0")[1:], (
            [], {"trigger": "rollback", "failed_version": "1.2.0"}))

    def test_rollback_finds_trial_in_actual_supervisor_startup_log(self):
        from supervisor import couchmix_supervisor as supervisor
        from updater.service import UpdateService

        revision = "c" * 40
        self.write("etc/couchmix-release", f"LAYOUT=ab\nSLOT=B\nVERSION=1.2.0\nREVISION={revision}\n")
        self.write("data/system/updater/state.json", json.dumps(dict(
            state="pending_boot", target_slot="B", target_version="1.2.0",
            target_revision=revision, attempt=self.attempt)))
        args = supervisor.arg_parser().parse_args([
            "--home", str(self.root), "--runtime-dir", str(self.root), "--socket", str(self.root / "sup.sock"),
            "--no-scope", "--focus", "none", "--drm", "", "--hardware-profile", '{"graphics":{}}',
        ])
        with patch.dict(os.environ, COUCHMIX_BOOT_ID=self.earlier), \
                patch.object(supervisor, "UpdateService", lambda sup: UpdateService(sup, system=self.root)):
            sup = supervisor.Supervisor(args)
        self.addCleanup(sup.events.close)
        self.addCleanup(sup.library.close)
        self.addCleanup(sup.updates.close)
        self.addCleanup(os.close, sup.wake_r)
        self.addCleanup(os.close, sup.wake_w)
        sup.stopping = True  # Run the real startup path without entering the socket loop.
        with patch.object(sup, "watchdog"), patch.object(supervisor, "sd_notify"):
            sup.serve()
        sup.events.flush()
        _, timeline, _ = self.build(trigger="rollback", trial_attempt=self.attempt)
        self.assertIn("supervisor_start", [row["kind"] for row in timeline])
        self.assertNotIn(self.attempt, json.dumps(timeline))
        self.assertNotIn(self.earlier, json.dumps(timeline))

    def test_rollback_requires_an_unambiguous_previous_trial(self):
        trial = dict(kind="supervisor_start", t=5, boot_id=self.earlier, trial_attempt=self.attempt)
        current = dict(trial, boot_id=self.current)
        args = dict(trigger="rollback", trial_attempt=self.attempt, failed_version="1.2.0")
        for rows in ([current], [trial, current], [trial, dict(trial, boot_id="c" * 32)],
                     [dict(trial, boot_id="")], [dict(trial, trial_attempt="other")]):
            with self.subTest(rows=rows):
                self.logs("events.jsonl", *rows, {"kind": "kill", "t": 10})
                self.assertEqual(self.build(**args)[1], [])
        self.logs("events.jsonl.1", trial, dict(kind="state", state="running", t=14))
        self.logs("events.jsonl", dict(trial, t=15), dict(kind="kill", t=16),
                  dict(kind="supervisor_start", boot_id=self.current, t=12), dict(kind="resume", t=17))
        self.logs("launcher.jsonl", dict(kind="launcher_start", boot_id=self.earlier, t=13),
                  dict(kind="screen", screen="home", t=14))
        self.assertEqual([r["kind"] for r in self.build(**args)[1]],
                         ["supervisor_start", "launcher_start", "state", "screen", "supervisor_start", "kill"])
        self.write("proc/sys/kernel/random/boot_id", "")
        self.assertEqual(self.build(**args)[1], [])

    def test_multi_stream_display_and_long_boot_logs(self):
        context, _, _ = self.build(system={"display": {"outputs": [{"name": "DP-1-2"}]}})
        self.assertEqual(context["display"]["outputs"], [{"connector": "DP"}])
        from supervisor.couchmix_supervisor import EventLog
        with patch.dict(os.environ, COUCHMIX_BOOT_ID=self.earlier):
            log = EventLog(str(self.results / "events.jsonl"), 800000)
            try:
                log.boot_fields["trial_attempt"] = self.attempt
                log.write("supervisor_start", boot_id=self.earlier)
                for _ in range(90):
                    log.write("cmd", detail="x" * 10000)
                log.write("kill", sig="SIGKILL")
            finally:
                log.close()
        _, timeline, _ = self.build(trigger="boot_fault", previous_boot_id=self.earlier)
        self.assertEqual([r["kind"] for r in timeline], ["kill"])
        self.assertNotIn(self.earlier, json.dumps(timeline))
        self.assertEqual(self.build(trigger="rollback", trial_attempt=self.attempt)[1], timeline)

    def test_dont_follow_symlinks_or_read_pipes(self):
        self.write("other", '{"t": 190, "kind": "launch"}\n')
        (self.results / "events.jsonl").symlink_to(self.root / "other")
        os.mkfifo(self.results / "launcher.jsonl")
        self.assertEqual(self.build()[1], [])

    def test_missing_broadcast_matches_only_the_exact_launch(self):
        self.logs("events.jsonl", {"t": 110, "kind": "launch"},
                  {"t": 122, "kind": "terminated", "game": self.game, "reason": "crashed",
                   "launch_id": self.launch, "rc": 139, "tasks_peak": 7, "detail": "private"},
                  {"t": 181, "kind": "terminated", "game": self.game, "reason": "crashed",
                   "launch_id": self.launch + "0", "rc": 1})
        # Even when the player submits >2 minutes later, the window ends at the failure.
        _, timeline, failure = self.build(trigger="game_failure", game=self.game, reason="crashed",
                                          launch_id=self.launch, t=500.0)
        self.assertEqual(failure["rc"], 139)
        self.assertEqual(failure["tasks_peak"], 7)
        self.assertNotIn("detail", failure)
        self.assertEqual([row["kind"] for row in timeline], ["launch", "terminated"])
        _, _, failure = self.build(trigger="game_failure", game=self.game, reason="crashed")
        self.assertNotIn("rc", failure)

    def test_failure_fields_cannot_carry_unchecked_text(self):
        for game in ("dev:alice", "github:user/repo/192.168.1.2", "github:owner/repo/host.local", "", {}):
            _, _, failure = self.build(trigger="game_failure", game=game, reason="jail_failed",
                                       launch_id="alice", detail="private", game_version="secret")
            self.assertEqual(failure, {"trigger": "game_failure", "reason": "jail_failed"})
        _, _, failure = self.build(trigger="game_failure", game="itch:54", reason="tasks_max", rc=-9,
                                   game_version="v1.0.0-secret", game_channel="couchmix-linux-amd64-demo",
                                   launch_id="000111-itch-54-DO-NOT-SEND", game_runtime="web")
        self.assertEqual(failure, {"trigger": "game_failure", "reason": "tasks_max", "game_id": "itch:54",
                                   "game_channel": "couchmix-linux-amd64-demo", "game_runtime": "web",
                                   "rc": -9, "signal": "SIGKILL"})
