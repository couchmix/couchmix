"""Phase 2 tests: pre-download hardware_compat, store persistence, and frame histograms."""

import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tarfile
import tempfile
import threading
import time
import unittest

CONSOLE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CONSOLE_DIR))

from library import catalog, github, itch_catalog, itch_package  # noqa: E402
from library.github import ReleaseError  # noqa: E402
from library.store import Store  # noqa: E402
from supervisor import couchmix_supervisor as sup_mod  # noqa: E402
from supervisor.library_service import LibraryService  # noqa: E402


def _write_game_dir(root, slug, *, hardware=None, exec_cmd=("bin/game",)):
    root.mkdir(parents=True, exist_ok=True)
    bin_dir = root / "bin"
    bin_dir.mkdir(exist_ok=True)
    exe = bin_dir / "game"
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    entry = {"title": slug.title(), "description": f"{slug} desc", "players": 1, "exec": list(exec_cmd)}
    if hardware is not None:
        entry["hardware"] = hardware
    (root / "couchmix.json").write_text(json.dumps({"games": {slug: entry}}))


class FakeSupervisor:
    def __init__(self, profile):
        self.hardware_profile = dict(profile)
        self.lock = threading.RLock()
        self.failures = {}
        self.clients = []
        self.broadcasts = []
        self.replies = []
        self.parental = None
        self.args = type("Args", (), {"scope": False})()
        self.events = type("Events", (), {"write": lambda *a, **kw: None})()

    def broadcast(self, msg, droppable=False):
        self.broadcasts.append(msg)

    def reply(self, conn, msg, droppable=False):
        self.replies.append((conn, msg))

    def running_game_id(self):
        return None

    def save_failures(self, gid):
        pass


class Phase2StoreAndServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.profile = {
            "arch": "arm64",
            "memory_total_mb": 4096,
            "memory_max_mb": 3584,
            "graphics": {"gles": "3.1", "vulkan": "1.2"},
            "preferred_graphics": "vulkan",
            "gpu_tier": 2,
            "cpu_tier": 1,
            "bench_needed": False,
            "software_gpu": False,
        }

    def test_store_persists_hardware_and_backfills_legacy_rows(self):
        home = self.tmp / "home"
        store = Store(home)
        try:
            hw = {"memory_mb": 1024, "graphics": {"gles": "3.1"}, "gpu_tier": {"min": 2, "best": 3}}
            _write_game_dir(store.dev / "starhop", "starhop", hardware=hw)
            gid = store.register("starhop")
            rec = store.game(gid)
            self.assertEqual(rec["hardware"], hw)
            tiles = {g["id"]: g for g in store.games()}
            self.assertEqual(tiles[gid]["hardware"], hw)

            # Simulate a pre-Phase-2 GitHub install whose DB row had NULL hardware
            # before migration added the column.
            gh_dir = store.github / "alice/arcade/legacy" / ("release-" + "a" * 24)
            gh_hw = {"memory_mb": 2048, "gpu_tier": {"min": 3}}
            _write_game_dir(gh_dir, "legacy", hardware=gh_hw)
            with store.db:
                store.db.execute(
                    """INSERT INTO games(id,source,title,install_dir,cover,pinned,size,description,players,
                       multi_profile,default_internet,prerelease,hardware)
                       VALUES ('github:alice/arcade/legacy','github','Legacy',?,NULL,1,100,'',1,0,0,0,NULL)""",
                    (str(gh_dir),),
                )
            store.reconcile(backfill_hardware=True)
            self.assertEqual(store.game("github:alice/arcade/legacy")["hardware"], gh_hw)
        finally:
            store.close()

    def test_store_game_performance_records_bounds_and_cleans_on_remove(self):
        home = self.tmp / "home"
        store = Store(home)
        try:
            _write_game_dir(store.dev / "pacer", "pacer")
            gid = store.register("pacer")
            for i in range(5):
                summary = {
                    "v": 1, "refresh_hz": 60.0, "total_commits": 100 + i,
                    "active_frames": 98 + i, "idle_intervals": 1, "active_ms": 1650.0 + i,
                    "dt_buckets": [0, 0, 95 + i, 2, 1, 0, 0, 0, 0, 1],
                    "jitter_buckets": [90, 5, 2, 0, 0, 0, 0, 0],
                }
                store.record_performance(gid, summary, release_id="v1", performance_mode=False,
                                         recorded_at=1000.0 + i, keep=3)
            hist = store.performance_history(gid, release_id="v1", performance_mode=False)
            self.assertEqual(len(hist), 3)
            self.assertEqual([h["total_commits"] for h in hist], [104, 103, 102])
            self.assertEqual(hist[0]["refresh_hz"], 60.0)
            self.assertFalse(hist[0]["performance_mode"])

            # Recording across multiple releases still caps rows per (game, performance_mode).
            for idx, rel in enumerate(("v2", "v3"), start=1):
                store.record_performance(gid, {
                    "v": 1, "refresh_hz": 60.0, "total_commits": 200 + idx,
                    "active_frames": 198 + idx, "idle_intervals": 0, "active_ms": 3300.0,
                    "dt_buckets": [0, 0, 198 + idx, 0, 0, 0, 0, 0, 0, 0],
                    "jitter_buckets": [197, 0, 0, 0, 0, 0, 0, 0],
                }, release_id=rel, performance_mode=False, recorded_at=1500.0 + idx, keep=3)
            all_normal = store.performance_history(gid, performance_mode=False)
            self.assertEqual(len(all_normal), 3)
            self.assertEqual([h["release_id"] for h in all_normal], ["v3", "v2", "v1"])

            # Separate performance_mode bucket stays independent.
            store.record_performance(gid, {
                "v": 1, "refresh_hz": 60.0, "total_commits": 50,
                "active_frames": 49, "idle_intervals": 0, "active_ms": 820.0,
                "dt_buckets": [0, 0, 49, 0, 0, 0, 0, 0, 0, 0],
                "jitter_buckets": [48, 0, 0, 0, 0, 0, 0, 0],
            }, release_id="v1", performance_mode=True, recorded_at=2000.0, keep=3)
            self.assertEqual(len(store.performance_history(gid, performance_mode=True)), 1)
            self.assertEqual(len(store.performance_history(gid, performance_mode=False)), 3)

            # Reconcile cleans up orphan game_performance rows for removed/invalid games.
            store.record_performance("dev:ghost", {
                "v": 1, "refresh_hz": 60.0, "total_commits": 10,
                "active_frames": 9, "idle_intervals": 0, "active_ms": 150.0,
                "dt_buckets": [0, 0, 9, 0, 0, 0, 0, 0, 0, 0],
                "jitter_buckets": [8, 0, 0, 0, 0, 0, 0, 0],
            }, release_id="v1", performance_mode=False, recorded_at=2100.0, keep=3)
            store.reconcile()
            self.assertEqual(store.performance_history("dev:ghost"), [])

            # Uninstall cleans up performance history.
            store.remove(gid)
            self.assertEqual(store.performance_history(gid), [])
        finally:
            store.close()

    def test_library_service_attaches_compat_and_marks_incompatible_installed_unplayable(self):
        home = self.tmp / "home"
        sup = FakeSupervisor(self.profile)
        svc = LibraryService(sup, home, poll_startup_delay=3600)
        try:
            _write_game_dir(svc.store.dev / "heavy", "heavy", hardware={"memory_mb": 8192})
            _write_game_dir(svc.store.dev / "warn-gpu", "warn-gpu", hardware={"gpu_tier": {"min": 3}})
            _write_game_dir(svc.store.dev / "scale-cpu", "scale-cpu", hardware={"cpu_tier": {"min": 1, "best": 3}})
            _write_game_dir(svc.store.dev / "undeclared", "undeclared")
            for slug in ("heavy", "warn-gpu", "scale-cpu", "undeclared"):
                svc.store.register(slug)

            reply = svc.command("library", {"cmd": "library"}, None)
            self.assertTrue(reply["ok"])
            by_id = {g["id"]: g for g in reply["games"]}

            self.assertEqual(by_id["dev:heavy"]["hardware_compat"]["status"], "incompatible")
            self.assertEqual(by_id["dev:heavy"]["hardware_compat"]["reason"], "hardware_memory")
            # Installed incompatible games keep state="installed" so Update / Clear save remain accessible.
            self.assertEqual(by_id["dev:heavy"]["state"], "installed")
            self.assertNotIn("unplayable", by_id["dev:heavy"])

            self.assertEqual(by_id["dev:warn-gpu"]["hardware_compat"]["status"], "below_min")
            self.assertIn("graphics chip", by_id["dev:warn-gpu"]["hardware_compat"]["warnings"][0])
            self.assertEqual(by_id["dev:warn-gpu"]["state"], "installed")

            self.assertEqual(by_id["dev:scale-cpu"]["hardware_compat"]["status"], "below_best")
            self.assertIn("processor", by_id["dev:scale-cpu"]["hardware_compat"]["warnings"][0])

            self.assertEqual(by_id["dev:undeclared"]["hardware_compat"]["status"], "unknown")
        finally:
            svc.close()

    def test_github_and_itch_catalog_search_attach_pre_download_hardware_compat(self):
        home = self.tmp / "home"
        sup = FakeSupervisor(self.profile)
        svc = LibraryService(sup, home, poll_startup_delay=3600)
        try:
            now = int(time.time())
            gh_snap = json.dumps({
                "version": 1, "generated_at": now - 10,
                "repos": [{
                    "repo": "alice/arcade", "repo_id": 10, "owner_id": 2, "ref": "b" * 40,
                    "games": {
                        "needs-vk14": catalog.metadata("needs-vk14", {
                            "title": "Needs Vulkan 1.4", "description": "Heavy 3D", "players": 1,
                            "hardware": {"graphics": {"vulkan": "1.4"}},
                        }),
                        "slow-cpu": catalog.metadata("slow-cpu", {
                            "title": "Slow CPU Sim", "description": "Sim", "players": 1,
                            "hardware": {"cpu_tier": {"min": 2}},
                        }),
                        "mystery": catalog.metadata("mystery", {
                            "title": "Mystery", "description": "No reqs", "players": 1,
                        }),
                    },
                }],
            }).encode()
            _, gh_repos = catalog.read_snapshot(gh_snap, now)
            gh_dir = svc.store.client.directory
            gh_dir.state = gh_dir.snapshot(now - 10, gh_repos)
            gh_dir.initial_load = False

            itch_snap = json.dumps({
                "version": 1, "generated_at": now - 10,
                "itch": [{
                    "game_id": 555, "project": "bob/ramhog", "slug": "ramhog",
                    "title": "RAM Hog", "description": "Needs lots of RAM", "players": 1,
                    "channels": {"couchmix-linux-arm64": "v1.0.0"},
                    "hardware": {"memory_mb": 16384},
                }],
            }).encode()
            _, itch_games = itch_catalog.read_snapshot(itch_snap, now)
            itch_dir = svc.store.itch.directory
            itch_dir.state = itch_dir.snapshot(now - 10, itch_games)
            itch_dir.initial_load = False

            # Run merged providers search through LibraryService worker.
            conn = object()
            sem = threading.BoundedSemaphore(1)
            sem.acquire()
            svc.worker("github_search", {"cmd": "github_search", "query": "", "providers": True}, conn, sem)
            _, reply = sup.replies[-1]
            self.assertTrue(reply["ok"])
            by_id = {g["id"]: g for g in reply["games"]}
            self.assertEqual(by_id["github:alice/arcade/needs-vk14"]["hardware_compat"]["status"], "incompatible")
            self.assertEqual(by_id["github:alice/arcade/needs-vk14"]["hardware_compat"]["reason"], "hardware_graphics")
            self.assertEqual(by_id["github:alice/arcade/needs-vk14"]["state"], "not_installed")
            self.assertEqual(by_id["github:alice/arcade/slow-cpu"]["hardware_compat"]["status"], "below_min")
            self.assertIn("processor", by_id["github:alice/arcade/slow-cpu"]["hardware_compat"]["warnings"][0])
            self.assertEqual(by_id["github:alice/arcade/mystery"]["hardware_compat"]["status"], "unknown")
            self.assertEqual(by_id["itch:555"]["hardware_compat"]["status"], "incompatible")
            self.assertEqual(by_id["itch:555"]["hardware_compat"]["reason"], "hardware_memory")
        finally:
            svc.close()

    def test_store_install_refuses_incompatible_github_release_before_download(self):
        home = self.tmp / "home"
        store = Store(home)
        try:
            gid = "github:alice/heavy/biggame"
            download_called = False

            def fake_default_game(g, **_kw):
                return "main", {"title": "Big Game", "hardware": {"memory_mb": 16384}}, {"repo_id": 1, "owner_id": 2}

            def fake_releases(g, **_kw):
                return {
                    "selected": {"tag": "v1.0.0", "prerelease": False, "target": "arm64",
                                 "asset": {"id": 9, "name": "biggame-linux-arm64.tar.gz", "size": 100}},
                    "unsupported_arch": False, "available_arches": [], "has_prereleases": False,
                }

            def fake_download(*_a, **_kw):
                nonlocal download_called
                download_called = True

            store.client.default_game = fake_default_game
            store.client.releases = fake_releases
            # 1. Tagged release manifest declares incompatible hardware -> refused pre-download.
            store.client._catalog = lambda *a, **kw: {"biggame": {"hardware": {"memory_mb": 16384}}}
            store.client.download = fake_download

            with self.assertRaises(ReleaseError) as ctx:
                store.install(gid, hardware_profile=self.profile)
            self.assertEqual(ctx.exception.kind, "hardware_memory")
            self.assertFalse(download_called, "incompatible tagged release must be refused before downloading")

            # 2. If tagged manifest is unreadable, do NOT fall back to default_branch's
            # hardware block (an older release may have lower requirements); proceed to download.
            def stop_at_download(*_a, **_kw):
                nonlocal download_called
                download_called = True
                raise ReleaseError("sentinel_reached_download", "reached download")

            store.client._catalog = lambda *a, **kw: {}
            store.client.download = stop_at_download
            with self.assertRaises(ReleaseError) as ctx2:
                store.install(gid, hardware_profile=self.profile)
            self.assertEqual(ctx2.exception.kind, "sentinel_reached_download")
            self.assertTrue(download_called, "unreadable tagged manifest must not refuse using default branch")
        finally:
            store.close()

    def test_itch_installed_release_accepts_legacy_tier_and_unknown_hardware_keys(self):
        gid = "itch:777"
        rel = {
            "edition": "full",
            "arch": "arm64",
            "channel": "couchmix-linux-arm64",
            "upload_id": 10,
            "build_id": 20,
            "sequence": 1,
            "sha256": "a" * 64,
            "hardware": {"tier": "standard", "memory_mb": 512, "future_key": 2},
        }
        asset = itch_package.fingerprint(gid, rel)
        # Must not raise so store.reconcile() never deletes existing itch installs.
        itch_package.validate_release(gid, "v1.0.0", asset, rel)

    def test_performance_mode_setting_and_slow_session_suggestion(self):
        home = self.tmp / "home"
        sup = FakeSupervisor(self.profile)
        svc = LibraryService(sup, home, poll_startup_delay=3600)
        try:
            _write_game_dir(svc.store.dev / "stutter3d", "stutter3d", hardware={"gpu_tier": {"min": 2}})
            gid = svc.store.register("stutter3d")
            rec = svc.store.game(gid)
            rel_id = str(rec.get("asset_id") or "")

            def fetch_game():
                sem = threading.BoundedSemaphore(1)
                sem.acquire()
                svc.worker("game", {"cmd": "game", "id": gid}, object(), sem)
                _, r = sup.replies[-1]
                return r

            # Default performance_mode is False and no suggestion before any slow run.
            self.assertFalse(svc.store.performance_mode(gid))
            page0 = fetch_game()
            self.assertTrue(page0["ok"])
            self.assertFalse(page0["game"]["performance_mode"])
            self.assertFalse(page0["game"]["suggest_performance_mode"])

            # Record a genuinely stuttering 30 s session -> surfaces suggest_performance_mode.
            svc.record_performance(gid, {
                "v": 1, "refresh_hz": 60.0, "total_commits": 661, "active_frames": 660,
                "idle_intervals": 0, "active_ms": 30000.0,
                "dt_buckets": [0, 0, 0, 0, 0, 120, 480, 60, 0, 0],
                "jitter_buckets": [300, 150, 120, 80, 9, 0, 0, 0],
            }, release_id=rel_id, performance_mode=False)
            page1 = fetch_game()
            self.assertTrue(page1["game"]["suggest_performance_mode"])

            # Toggling set_performance_mode does NOT pin game_settings.internet:
            # updating default_internet on the manifest still takes effect until set_internet is called.
            toggled = svc.command("set_performance_mode", {"cmd": "set_performance_mode", "id": gid, "enabled": True}, None)
            self.assertTrue(toggled["ok"] and toggled["performance_mode"])
            self.assertTrue(svc.store.performance_mode(gid))
            row_gs = svc.store.db.execute("SELECT 1 FROM game_settings WHERE game=?", (gid,)).fetchone()
            self.assertIsNone(row_gs, "toggling performance_mode must not insert into game_settings")
            with svc.store.db:
                svc.store.db.execute("UPDATE games SET default_internet=1 WHERE id=?", (gid,))
            self.assertTrue(svc.store.internet(gid))

            # Performance mode persists across explicit set_internet and clears slow suggestion.
            svc.command("set_internet", {"cmd": "set_internet", "id": gid, "enabled": False}, None)
            self.assertTrue(svc.store.performance_mode(gid))
            page2 = fetch_game()
            self.assertTrue(page2["game"]["performance_mode"])
            self.assertFalse(page2["game"]["suggest_performance_mode"])

            # Removing the game cleans up game_performance_mode too.
            svc.store.remove(gid)
            self.assertFalse(svc.store.performance_mode(gid))
        finally:
            svc.close()

    def test_proxy_activity_only_for_the_current_running_game(self):
        sup = object.__new__(sup_mod.Supervisor)
        sup.lock = threading.RLock()
        sup.state = "running"
        sup.game = object()
        events = []
        sup.broadcast = lambda msg, **kw: events.append(msg)
        sup.read_proxy_notify(object(), io.BytesIO(b"A\n"))
        sup.read_proxy_notify(sup.game, io.BytesIO(b"A\n"))
        sup.state = "paused"
        sup.read_proxy_notify(sup.game, io.BytesIO(b"A\n"))
        self.assertEqual(events, [{"event": "game_activity"}])

    def test_supervisor_read_proxy_notify_captures_map_and_frame_summary(self):
        mapped = []
        sup = object.__new__(sup_mod.Supervisor)
        sup.window_mapped = lambda g: mapped.append(g)
        game = sup_mod.Game("dev:probe", "/tmp/probe.log", game_id="dev:probe")
        summary = {
            "v": 1, "refresh_hz": 60.0, "total_commits": 42, "active_frames": 41,
            "idle_intervals": 0, "active_ms": 683.4,
            "dt_buckets": [0, 0, 41, 0, 0, 0, 0, 0, 0, 0],
            "jitter_buckets": [40, 0, 0, 0, 0, 0, 0, 0],
        }
        payload = b"M\nP " + json.dumps(summary).encode("utf-8") + b"\n"
        sup.read_proxy_notify(game, io.BytesIO(payload))
        self.assertEqual(mapped, [game])
        self.assertEqual(game.frame_summary, summary)


if __name__ == "__main__":
    unittest.main()
