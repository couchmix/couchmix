"""Directory installs, crash recovery and per-profile save/data ownership."""

import fcntl
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library import catalog, github, registry
from runner.architecture import host_arch
from library.store import MissingGame, Store, fsync_dir, remove_tree
from test_github import CATALOG, ENTRY, GID, MANIFEST, META, RELEASES, REPO, Network, asset, snapshot, tar_files, tar_game


class DirectoryGames(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.store = Store(self.home)
        self.addCleanup(self.store.close)
        self.network = Network()
        self.store.client.open = self.network.open
        self.network.routes[github.API + "/repos/" + REPO] = META
        self.network.routes[CATALOG] = MANIFEST

    def test_reconcile_only_reclaims_abandoned_runtime_uploads(self):
        stage = self.store.meta / "web-push-1234abcd"
        stage.mkdir()
        upload = stage / "bundle"
        upload.write_bytes(b"partial")
        other = self.store.meta / "web-push-keep"
        other.mkdir()
        link = self.store.meta / "web-push-abcdefgh"
        link.symlink_to(other)
        for directory in (self.store.meta, stage):
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                self.store.reconcile()
                self.assertTrue(upload.exists())
            finally:
                os.close(fd)
        self.store.reconcile()
        self.assertFalse(stage.exists())
        self.assertTrue(link.is_symlink())
        self.assertTrue(other.is_dir())

    def release(self, tag, data=None):
        return self.publish((tag, False, data))[0]

    def publish(self, *releases, repo=REPO):
        """GitHub's release list, newest first: (tag, prerelease, archive or None)."""
        self.network.routes[github.API + "/repos/" + repo] = {**META, "full_name": repo}
        self.network.routes[CATALOG.replace(REPO, repo, 1)] = MANIFEST
        listed, artifacts = [], []
        for tag, prerelease, data in releases:
            data = tar_game() if data is None else data
            artifact = asset(data, tag=tag)
            artifact["browser_download_url"] = artifact["browser_download_url"].replace(REPO, repo, 1)
            listed.append({"tag_name": tag, "prerelease": prerelease, "assets": [artifact]})
            self.network.routes[artifact["browser_download_url"]] = data
            artifacts.append(artifact)
        self.network.routes[RELEASES.replace(REPO, repo, 1)] = listed
        with closing(sqlite3.connect(self.store.client.database)) as db, db:
            db.execute("DELETE FROM responses")
        return artifacts

    def test_installed_support_requires_both_recorded_ids_and_never_backfills(self):
        self.release("v1")
        self.store.install(GID)
        self.network.routes[catalog.URL] = snapshot()
        expected = self.store.search()[0]["catalog_identity"]
        directory = self.store.client.directory
        directory.clock.marker = self.home / "synced"
        directory.clock.marker.touch()
        self.assertEqual(expected, {"repo_id": 123, "owner_id": 45})
        self.assertEqual(self.store.support(GID, None)[1]["host"], "alice.example")
        for pair in ((123, 67), (999, 45), (None, 45), (123, None), (None, None)):
            with self.store.db:
                self.store.db.execute("UPDATE games SET repo_id=?, owner_id=?", pair)
            self.assertIsNone(self.store.support(GID, expected)[1])
            self.assertIsNone(self.store.support("github:Sample/Game/GAME", expected)[1])
        self.store.preview(GID, refresh=True)
        directory.refresh(force=True)
        self.assertIsNone(self.store.support(GID, expected)[1])
        self.assertIsNone(self.store.game(GID)["repo_id"])

        self.store.close()
        # Recreate the pre-catalog schema, with an exact matching tag and fingerprint.
        with closing(sqlite3.connect(self.home / "meta/library.sqlite3")) as db, db:
            db.execute("ALTER TABLE games DROP COLUMN repo_id")
            db.execute("ALTER TABLE games DROP COLUMN owner_id")
        reopened = Store(self.home)
        self.addCleanup(reopened.close)
        reopened.client.open = self.network.open
        reopened.client.directory.clock.marker = directory.clock.marker
        self.assertEqual(reopened.game(GID)["tag"], "v1")
        self.assertIsNone(reopened.support(GID, expected)[1])
        reopened.install(GID, expected=expected)  # Reinstall, same asset.
        self.assertIsNotNone(reopened.support(GID, None)[1])
        with reopened.db:
            reopened.db.execute("UPDATE games SET repo_id=NULL, owner_id=NULL")
        self.release("v2")
        reopened.install(GID)
        self.assertEqual(reopened.game(GID)["tag"], "v2")
        self.assertIsNotNone(reopened.support(GID, None)[1])
        self.assertNotIn("support", reopened.games()[0])

    def test_transfer_retires_stale_listing_without_changing_installed_game(self):
        self.release("v1")
        self.network.routes[catalog.URL] = snapshot()
        expected = self.store.search()[0]["catalog_identity"]
        self.store.install(GID, expected=expected)
        self.assertEqual(self.store.search()[0]["catalog_identity"], expected)
        self.release("v2")
        self.network.routes[github.API + "/repos/" + REPO]["owner"] = {"id": 67}
        with self.assertRaises(github.ReleaseError) as error:
            self.store.install(GID, expected=expected)
        self.assertEqual(error.exception.kind, "catalog_mismatch")
        self.assertEqual(self.store.game(GID)["owner_id"], 45)
        self.assertEqual(self.store.game(GID)["tag"], "v1")
        self.assertEqual(self.store.search(), [])
        self.assertEqual(self.store.search(REPO)[0]["id"], GID)
        reopened = Store(self.home)
        self.addCleanup(reopened.close)
        reopened.client.directory.clock.marker = self.home / "synced"
        reopened.client.directory.clock.marker.touch()
        self.assertEqual(reopened.search(), [])
        self.assertIsNone(reopened.support(GID, None)[1])
        self.assertEqual(reopened.game(GID)["tag"], "v1")

    def test_install_update_and_remove_preserve_save_and_internet_settings(self):
        self.release("v1")
        self.network.routes[catalog.URL] = snapshot()
        self.assertTrue(self.store.search())
        game = self.store.install(GID)
        self.assertEqual((game["repo"], game["tag"], game["state"]), (REPO, "v1", "installed"))
        self.assertEqual(game["title"], "game")
        save = self.store.save_dir(GID)
        save.mkdir(parents=True)
        (save / "score").write_bytes(b"7")
        data = self.store.data_dir(GID)
        data.mkdir(parents=True)
        (data / "map").touch()
        self.store.set_internet(GID, True)
        self.store.played(GID, started=True)
        directory = self.store.client.directory
        self.network.routes[catalog.URL] = {**snapshot(stamp=directory.state.generation + 1), "repos": []}
        directory.refresh(force=True)
        self.assertEqual(self.store.search(), [])
        self.assertEqual(self.store.search(REPO)[0]["state"], "installed")
        self.release("v2", tar_game(b"#!/bin/sh\nexit 1\n"))
        self.assertTrue(self.store.preview(GID)["update_needed"])

        def worker():
            try:
                return self.store.install(GID)
            finally:
                self.store.close()

        with ThreadPoolExecutor(1) as pool:
            other = pool.submit(worker).result()
        self.assertEqual(other["tag"], "v2")
        self.assertEqual(other["play_count"], 1)
        self.assertTrue(other["internet"])
        self.assertTrue((data / "map").is_file())
        self.assertEqual((save / "score").read_bytes(), b"7")
        self.assertFalse(Path(game["install_dir"]).exists())
        self.store.remove(GID)
        self.assertEqual(self.store.games(), [])
        self.assertEqual((save / "score").read_bytes(), b"7")

    def test_failed_update_keeps_old_generation_and_registered_metadata(self):
        self.release("v1")
        old = self.store.install(GID)
        self.release("v2", tar_game(name="../invalid"))
        with self.assertRaises(ValueError):
            self.store.install(GID)
        self.assertEqual(self.store.game(GID)["tag"], "v1")
        self.assertTrue(Path(old["install_dir"]).is_dir())
        self.assertEqual(list((self.home / "github" / REPO / "game").glob(".stage-*")), [])

    def test_multi_profile_metadata_comes_from_the_install_and_migrates_offline(self):
        entry = {**ENTRY, "players": 4, "multi_profile": True, "internet": True}
        self.release("v1", tar_game(manifest={"games": {"game": entry}}))
        self.assertTrue(self.store.install(GID)["multi_profile"])
        self.assertTrue(self.store.preview(GID)["multi_profile"])
        self.assertIs(self.store.games()[0]["internet"], True)
        self.store.set_internet(GID, False)
        self.assertIs(self.store.games()[0]["internet"], False)
        with self.store.db:
            self.store.db.execute("ALTER TABLE games DROP COLUMN multi_profile")
        self.store.close()
        with closing(Store(self.home)) as reopened:
            self.assertIs(reopened.games()[0]["multi_profile"], True)
        self.release("v2")
        self.assertIs(self.store.install(GID)["multi_profile"], False)

    def test_session_history_profile_lock_and_controller_defaults(self):
        first = self.store.active
        second = self.store.profile_command("add_profile", {"name": "Leo"}, None)["id"]
        third = self.store.profile_command("add_profile", {"name": "Sam"}, None)["id"]
        self.store.played(GID, started=True, profiles=[])
        self.store.played(GID, seconds=3, profiles=[None])
        self.store.played(GID, started=True, profiles=[second, third])
        self.store.played(GID, seconds=6, profiles=[second, third, second])
        # A failed transaction must not leave one player with extra credit.
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.played(GID, seconds=10, profiles=[second, "unknown"])
        history = self.store.db.execute("SELECT profile, play_count, playtime_s, last_played FROM history").fetchall()
        self.assertEqual({tuple(row[:3]) for row in history}, {(second, 1, 6), (third, 1, 6)})
        self.assertEqual(history[0][3], history[1][3])
        self.assertEqual(self.store.active, first)
        self.store.set_pad_profiles({"left": first})
        self.store.profile_command("set_pad_profiles", {"pad_profiles": {"right": second}}, None)
        self.store.close()
        self.assertEqual(self.store.profile_command("profiles", {}, None)["pad_profiles"],
                         {"left": first, "right": second})
        with self.assertRaises(ValueError):
            self.store.set_pad_profiles({"right": "_shared"})
        with self.assertRaises(ValueError):
            self.store.save_dir(GID, "_shared")
        with self.assertRaises(ValueError):
            self.store.cache_dir(GID, "_shared")
        self.assertEqual(self.store.profile_command("delete_profile", {"id": second}, GID,
                                                   locked_profiles={first, second})["error"], "game")
        self.store.profile_command("delete_profile", {"id": second}, None)
        self.assertEqual(self.store.pad_profiles(), {"left": first})

    def test_only_the_guest_is_called_guest(self):
        def name(text, pid=None):
            cmd = "edit_profile" if pid else "add_profile"
            return self.store.profile_command(cmd, {"id": pid, "name": text, "avatar": 3}, None)
        self.assertEqual(name(" guest ")["error"], "bad_name")
        pid = name("Sam")["id"]
        self.assertEqual(name("GUEST", pid)["error"], "bad_name")
        with self.store.db:  # from before the name was the built-in Guest's
            self.store.db.execute("UPDATE profiles SET name='Guest' WHERE id=?", (pid,))
        self.assertEqual(name("Guest", pid), {"id": pid}, "it can still change its avatar")

    def test_guest_ends_with_a_choice_or_a_reboot(self):
        """A reboot brings back the last profile, so nobody plays on unsaved without knowing."""
        def choose(pid):
            return self.store.profile_command("set_profile", {"id": pid}, None)

        def after(boot):
            with patch("library.store.boot_id", return_value=boot), closing(Store(self.home)) as store:
                return store.active
        self.assertEqual(len(self.store.boot), 36, "the kernel's")
        with patch("library.store.boot_id", return_value="this boot"):
            self.store.close()
            self.store = Store(self.home)
        first = self.store.active
        sam = self.store.profile_command("add_profile", {"name": "Sam"}, None)["id"]
        choose(sam)
        self.assertEqual(choose(None), {"active": None, "changed": True})
        self.assertEqual(choose(None), {"active": None, "changed": False})
        self.assertEqual((after("this boot"), after("the next")), (None, sam))
        self.assertIsNone(self.store.save_dir(GID))
        self.assertEqual(self.store.save_dir(GID, sam), self.home / "saves" / sam / "github" / REPO / GID.split("/")[-1])
        self.assertEqual(self.store.profile_command("delete_profile", {"id": sam}, None)["active"], None)
        self.assertEqual((after("this boot"), after("the next")), (None, first))
        self.assertEqual(choose(first), {"active": first, "changed": True})
        self.assertEqual(after("this boot"), first)

    def test_reconcile_discards_only_legacy_profile_mesa_caches(self):
        sam = self.store.profile_command("add_profile", {"name": "Sam"}, None)["id"]
        gids = ("dev:game", GID, "itch:1234")
        for gid in gids:
            for profile in ("default", sam):
                private = self.store.cache_dir(gid, profile)
                (private / "mesa").mkdir(parents=True)
                (private / "mesa/old").write_bytes(b"private")
                (private / "xdg").mkdir()
                (private / "xdg/mesa").write_bytes(b"x")
            shared = self.store.shared_cache_dir(gid) / "mesa"
            shared.mkdir(parents=True)
            (shared / "program").write_bytes(b"shader")
        outside = self.home / "unrelated"
        (outside / "mesa").mkdir(parents=True)
        self.store.cache_dir("dev:alias").symlink_to(outside, target_is_directory=True)
        self.store.reconcile()
        worker = self.store.downloads.worker
        if worker:
            worker.join(5)
        self.assertTrue((outside / "mesa").is_dir())
        for gid in gids:
            for profile in ("default", sam):
                private = self.store.cache_dir(gid, profile)
                self.assertFalse((private / "mesa").exists())
                self.assertEqual((private / "xdg/mesa").read_bytes(), b"x")
            self.assertEqual((self.store.shared_cache_dir(gid) / "mesa/program").read_bytes(), b"shader")
        self.assertEqual(self.store.storage()["caches_bytes"], len(gids) * (2 + len(b"shader")))

    def test_retiring_caches_cancels_legacy_jobs_and_reconcile_cleans_cache_trash(self):
        sam = self.store.profile_command("add_profile", {"name": "Sam"}, None)["id"]
        legacy = self.store.cache_dir("dev:game", sam) / "mesa"
        legacy.mkdir(parents=True)
        (legacy / "old").write_bytes(b"private")
        profile_root = self.store.caches / sam
        with self.store.downloads.lock:
            self.store.downloads.jobs[legacy] = None
        self.assertTrue(self.store.downloads.retire(profile_root))
        self.assertFalse(profile_root.exists())
        with self.store.downloads.lock:
            self.assertNotIn(legacy, self.store.downloads.jobs)
        if self.store.downloads.worker:
            self.store.downloads.worker.join(5)
        # Crash-interrupted retired caches are swept on the next boot reconcile.
        orphans = (
            self.store.caches / ".trash-profile",
            self.store.caches / "_shared/dev/.trash-game",
            self.store.caches / "default/github/sample/repo/.trash-game",
            self.store.caches / "default/itch/.trash-game",
        )
        for path in orphans:
            path.mkdir(parents=True)
            (path / "stale").write_bytes(b"x")
        self.store.reconcile()
        if self.store.downloads.worker:
            self.store.downloads.worker.join(5)
        for path in orphans:
            self.assertFalse(path.exists())
        # The background worker ignores entries removed before it reaches them.
        vanished = self.store.caches / ".trash-already-gone"
        with self.store.downloads.lock:
            self.store.downloads.jobs[vanished] = None
            self.store.downloads._start_worker()
        if self.store.downloads.worker:
            self.store.downloads.worker.join(5)
        with self.store.downloads.lock:
            self.assertNotIn(vanished, self.store.downloads.jobs)

    def test_shared_saves_are_independent_of_active_saves_and_downloads(self):
        self.release("v1")
        self.store.install(GID)
        shared = self.store.shared_save_dir(GID)
        self.assertEqual(shared, self.store.saves / "_shared" / "github" / REPO / "game")
        save = self.store.save_dir(GID)
        data = self.store.data_dir(GID)
        for path in (shared, save, data):
            path.mkdir(parents=True)
        def detail():
            return self.store.summary(self.store.game(GID), detail=True)

        self.assertFalse(detail()["has_save"])
        self.assertFalse(detail()["has_shared_save"])
        (shared / "scores").write_bytes(b"10")
        self.assertFalse(detail()["has_save"])
        self.assertTrue(detail()["has_shared_save"])
        self.assertEqual(detail()["shared_save_bytes"], 2)
        (save / "prefs").touch()
        (data / "pack").touch()
        self.assertTrue(self.store.clear_shared_save(GID)["had_shared_save"])
        self.assertFalse(detail()["has_shared_save"])
        self.assertTrue(detail()["has_save"])
        self.assertTrue((data / "pack").exists())
        shared.mkdir()
        (shared / "scores").touch()
        self.assertTrue(self.store.clear_save(GID)["had_save"])
        self.assertTrue(detail()["has_shared_save"])
        self.assertTrue(self.store.remove(GID)["save_kept"])
        worker = self.store.downloads.worker
        if worker:
            worker.join(5)
        self.assertFalse(data.exists())
        self.assertTrue((shared / "scores").exists())

    def test_catalog_rating_gives_way_to_installed_rating_and_follows_updates(self):
        def catalog(rating):
            return {"games": {"game": {**ENTRY, "content_rating": rating}}}

        advertised = {"oars-1.1": {}}
        installed = {"oars-1.1": {"money-advertising": "moderate", "future": "mild"}}
        self.release("v1", tar_game(manifest=catalog(installed)))
        self.network.routes[CATALOG] = catalog(advertised)
        listing = self.store.preview(GID)
        self.assertEqual(listing["content_rating"], advertised)
        self.assertEqual(listing["content_notes"]["status"], "No applicable content reported")
        current = self.store.install(GID)
        for game in (current, self.store.preview(GID), self.store.game(GID), self.store.games()[0]):
            self.assertEqual(game["content_rating"], installed)
            self.assertEqual(game["content_notes"]["interactive"], ["Advertising — Moderate"])
            self.assertEqual(game["content_notes"]["status"], "Incomplete content information")

        self.release("v2")
        self.assertIsNone(self.store.install(GID)["content_rating"])
        self.assertEqual(self.store.games()[0]["content_notes"]["status"], "Content information unavailable")

    def test_old_install_rating_migrates_from_local_manifest_without_network(self):
        rating = {"oars-1.1": {"social-chat": "unknown"}}
        self.release("v1", tar_game(manifest={"games": {"game": {**ENTRY, "content_rating": rating}}}))
        self.store.install(GID)
        with self.store.db:
            self.store.db.execute("ALTER TABLE games DROP COLUMN content_rating")
        self.store.close()
        with closing(Store(self.home)) as migrated:
            self.assertEqual(migrated.game(GID)["content_rating"], rating)

    def test_dev_sync_updates_ratings(self):
        path = self.store.dev / "demo"
        path.mkdir()
        (path / "index.html").touch()
        for value in ("mild", "intense"):
            rating = {"oars-1.1": {"money-advertising": value}}
            entry = {"entry": "index.html", "content_rating": rating}
            (path / "couchmix.json").write_text(json.dumps({"games": {"demo": entry}}))
            self.store.register("demo")
            self.assertEqual(self.store.game("dev:demo")["content_rating"], rating)

    def test_wrong_digest_keeps_library_empty(self):
        artifact = self.release("v1")
        artifact["digest"] = "sha256:" + 64 * "a"
        with self.assertRaisesRegex(ValueError, "digest"):
            self.store.install(GID)
        self.assertEqual(self.store.games(), [])

    def test_release_update_waits_for_launch_and_retains_old_running_tree(self):
        self.release("v1")
        old = self.store.install(GID)
        self.release("v2")
        publication, directory = self.store.hold_launch(GID)
        try:
            with self.assertRaisesRegex(ValueError, "launched or updated"):
                self.store.install(GID)
            publication.close()
            self.assertEqual(self.store.install(GID)["tag"], "v2")
            self.assertTrue(Path(old["install_dir"]).exists())
        finally:
            publication.close()
            os.close(directory)
        self.store.reconcile()
        self.assertFalse(Path(old["install_dir"]).exists())

    def test_migrates_profile_and_recovers_a_dev_publication_after_restart(self):
        self.store.close()
        other = self.home / "old"
        other.mkdir()
        (other / "profiles.json").write_text(
            json.dumps({"active": "jan", "profiles": [{"id": "jan", "name": "Jan", "avatar": 4},
                                                       {"id": "pat", "name": "Pat", "avatar": -1},
                                                       {"id": "_shared", "name": "Invalid"}]})
        )
        saves = other / "saves/jan/dev-demo"
        saves.mkdir(parents=True)
        (saves / "level").touch()
        downloads = other / "data/dev-demo"
        downloads.mkdir(parents=True)
        (downloads / "level-pack").write_bytes(b"levels")
        old_game = other / "library/ab541cd4065a3db9/data"
        old_game.mkdir(parents=True)
        (old_game / "unmapped").touch()
        game = other / "dev/demo"
        game.mkdir(parents=True)
        (game / "couchmix.json").write_text(json.dumps({"games": {"demo": {"exec": ["play"]}}}))
        program = game / "play"
        program.write_text("#!/bin/sh\nexit 0\n")
        program.chmod(0o755)
        store = Store(other)
        self.addCleanup(store.close)
        self.assertEqual(store.active, "jan")
        self.assertEqual({p["id"]: p["avatar"] for p in store.profiles()}, {"jan": 4, "pat": 0})
        self.assertEqual(store.games()[0]["id"], "dev:demo")
        self.assertTrue((store.save_dir("dev:demo") / "level").exists())
        self.assertTrue(store.clear_save("dev:demo")["had_save"])
        self.assertEqual((store.data_dir("dev:demo") / "level-pack").read_bytes(), b"levels")
        self.assertTrue((old_game / "unmapped").exists())

    def test_reclaims_staged_dev_trees_after_reload_and_uninstall(self):
        game = self.store.dev / "demo"
        game.mkdir()
        (game / "couchmix.json").write_text(json.dumps({"games": {"demo": {"exec": ["play"]}}}))
        program = game / "play"
        program.write_text("#!/bin/sh\nexit 0\n")
        program.chmod(0o755)
        self.store.register("demo")
        staged = self.store.dev / ".demo.stage-test"
        staged.mkdir()
        with self.store._publication("dev:demo"):
            self.store.reconcile()
            self.assertTrue(staged.exists())
        self.store.reconcile()
        self.assertFalse(staged.exists())
        staged.mkdir()
        self.store.remove("dev:demo")
        self.assertFalse(staged.exists())

    def test_quit_without_replaced_build_never_takes_the_publication_lock(self):
        with patch.object(self.store, "_publication") as lock:
            self.store.collect_dev_stages("dev:counter")
            lock.assert_not_called()

    def test_slow_stale_tree_deletion_does_not_block_immediate_uninstall(self):
        path = self.store.dev / "counter"
        path.mkdir()
        (path / "couchmix.json").write_text(json.dumps({"games": {"counter": {"exec": ["play"]}}}))
        (path / "play").write_text("#!/bin/sh\nexit 0\n")
        (path / "play").chmod(0o755)
        gid = self.store.register("counter")
        staged = self.store.dev / ".counter.stage-old"
        staged.mkdir()
        (staged / "slow-delete").touch()
        deleting = threading.Event()
        resume = threading.Event()

        def slow_remove(tree):
            if (tree / "slow-delete").exists():
                deleting.set()
                self.assertTrue(resume.wait(5))
            remove_tree(tree)

        with patch("library.store.remove_tree", side_effect=slow_remove), ThreadPoolExecutor(1) as pool:
            cleanup = pool.submit(self.store.collect_dev_stages, gid)
            try:
                self.assertTrue(deleting.wait(5))
                self.assertEqual(self.store.remove(gid)["id"], gid)
            finally:
                resume.set()
            cleanup.result(5)
        self.assertEqual(list(self.store.dev.iterdir()), [])

    def test_collector_preserves_a_publisher_stage_and_a_running_build(self):
        gid = "dev:counter"
        staged = self.store.dev / ".counter.stage-pending"
        staged.mkdir()
        with self.store._publication(gid):
            self.store.collect_dev_stages(gid)
            self.assertTrue(staged.exists())
        fd = os.open(staged, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            self.store.collect_dev_stages(gid)
            self.assertTrue(staged.exists())
        finally:
            os.close(fd)
        self.store.collect_dev_stages(gid)
        self.assertFalse(staged.exists())

    def test_clear_save_reclaims_space_and_recovers_an_interrupted_delete(self):
        self.release("v1")
        self.store.install(GID)
        save = self.store.save_dir(GID)
        save.mkdir(parents=True)
        (save / "level").write_bytes(b"old progress")
        # Stop after the atomic move, then start a fresh store as on reboot.
        with patch.object(self.store.downloads, "_start_worker"):
            self.assertTrue(self.store.clear_save(GID)["had_save"])
        self.assertFalse(save.exists())
        self.assertEqual(len(list(save.parent.glob(".trash-*"))), 1)
        save.mkdir()
        (save / "level").write_bytes(b"new")
        sibling = save.with_name(save.name + ".cleared-123")
        sibling.mkdir()
        (sibling / "level").write_bytes(b"keep")
        itch_trash = self.store.save_dir("itch:1234").with_name(".trash-interrupted")
        data_trash = self.store.data_dir("itch:1234").with_name(".trash-interrupted")
        for trash in (itch_trash, data_trash):
            trash.mkdir(parents=True)
            (trash / "level").write_bytes(b"retired")
        with closing(Store(self.home)) as reopened:
            worker = reopened.downloads.worker
            if worker:
                worker.join(5)
            self.assertEqual(list(save.parent.glob(".trash-*")), [])
            self.assertFalse(itch_trash.exists())
            self.assertFalse(data_trash.exists())
            self.assertEqual(reopened.storage()["saves_bytes"], 7)
            self.assertEqual((save / "level").read_bytes(), b"new")
            self.assertEqual((sibling / "level").read_bytes(), b"keep")

    def test_mixed_case_uses_one_history_setting_and_install_key(self):
        self.release("v1")
        mixed = "github:SamPle/Game/GaMe"
        progress = []
        game = self.store.install(mixed, lambda *args: progress.append(args))
        self.assertEqual(game["id"], GID)
        self.assertEqual([p[0] for p in progress], ["downloading", "downloading", "verifying"])
        self.assertEqual(progress[0][1], 0)
        self.assertEqual(progress[-1][1:], (len(tar_game()), len(tar_game())))
        self.store.played(mixed, 9, started=True)
        self.store.set_internet(mixed, True)
        self.assertTrue(self.store.internet(GID))
        self.assertEqual(self.store.games()[0]["playtime_s"], 9)
        path = self.store.save_dir(mixed)
        path.mkdir(parents=True)
        (path / "saved").touch()
        with patch("library.store.fsync_dir", wraps=fsync_dir) as synced:
            self.assertTrue(self.store.clear_save(mixed)["had_save"])
            synced.assert_called_with(path.parent)
        path.mkdir()
        (path / "saved").touch()
        self.assertTrue(self.store.remove(mixed)["save_kept"])
        with self.assertRaises(MissingGame):
            self.store.game(GID)
        self.assertTrue((path / "saved").exists())

    def test_bad_deflate_and_storage_shortage_have_distinct_error_kinds(self):
        self.release("v1")
        with patch("library.archives.unpack", side_effect=zlib.error("invalid deflate stream")):
            with self.assertRaises(github.ReleaseError) as failure:
                self.store.install(GID)
        self.assertEqual(failure.exception.kind, "bad_archive")
        with patch("runner.saves._free_bytes", return_value=0):
            with self.assertRaises(github.ReleaseError) as failure:
                self.store.install(GID)
        self.assertEqual(failure.exception.kind, "no_space")
        self.assertEqual(self.store.games(), [])

    def test_stale_dev_registration_cannot_change_the_observed_generation(self):
        path = self.store.dev / "client"
        path.mkdir()
        (path / "couchmix.json").write_text(json.dumps({"games": {"client": {"exec": ["run"]}}}))
        program = path / "run"
        program.write_text("#!/bin/sh\nexit 0\n")
        program.chmod(0o755)
        inode = path.stat()
        gen = f"dev:{inode.st_dev}:{inode.st_ino}"
        self.store.register("client", "Client", True, gen)
        with self.assertRaisesRegex(ValueError, "no longer current"):
            self.store.register("client", "Old", False, "dev:0:0")
        self.store.reconcile()
        row = self.store.game("dev:client")
        self.assertEqual((row["asset_id"], row["title"], row["pinned"]), (gen, "Client", True))

    def test_channels_are_kept_per_console_and_per_game_before_install(self):
        self.assertEqual(self.store.default_channel(), "stable")
        self.assertEqual(self.store.channel_info(GID),
                         {"channel": "stable", "channel_override": None, "default_channel": "stable"})
        self.assertEqual(self.store.set_default_channel("prerelease"), {"default_channel": "prerelease"})
        self.assertEqual(self.store.effective_channel(GID), "prerelease")
        result = self.store.set_channel("github:SamPle/Game/GaMe", "stable")
        self.assertEqual(result, {"id": GID, "channel": "stable", "channel_override": "stable",
                                  "default_channel": "prerelease"})
        self.assertEqual(self.store.channel_override(GID), "stable")
        self.publish(("v0.2.0-beta.1", True, None), ("v0.1.0", False, None))
        preview = self.store.preview(GID)
        self.assertEqual((preview["state"], preview["channel"], preview["latest_tag"], preview["latest_prerelease_tag"]),
                         ("not_installed", "stable", "v0.1.0", "v0.2.0-beta.1"))
        self.assertEqual(self.store.set_channel(GID, None)["channel"], "prerelease")
        self.assertIsNone(self.store.channel_override(GID))
        with closing(sqlite3.connect(self.store.client.database)) as db, db:
            db.execute("DELETE FROM responses")
        self.assertEqual(self.store.preview(GID)["latest_tag"], "v0.2.0-beta.1")
        for bad in (lambda: self.store.set_default_channel("beta"), lambda: self.store.set_channel(GID, "nightly"),
                    lambda: self.store.set_channel("dev:local", "stable")):
            with self.assertRaises(ValueError):
                bad()
        reopened = Store(self.home)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.default_channel(), "prerelease")

    def test_yanked_release_survives_restart_and_tracks_the_effective_channel(self):
        self.release("v2.0.0")
        self.store.install(GID)
        replacement = self.release("v1.0.0")
        page = self.store.preview(GID)
        self.assertEqual((page["latest_tag"], page["downgrade"], page["update_needed"]), ("v1.0.0", True, True))
        self.assertNotIn("release_checked_at", page)
        reopened = Store(self.home)
        self.addCleanup(reopened.close)
        self.assertTrue(reopened.games()[0]["update_needed"])
        offline = reopened.summary(reopened.game(GID), detail=True)
        self.assertTrue(offline["update_needed"])
        self.assertNotIn("update", offline)
        self.assertIsNone(reopened.next_due())
        reopened.set_default_channel("prerelease")
        self.assertFalse(reopened.games()[0]["update_needed"])
        self.assertEqual(reopened.next_due(spacing=0), (REPO, ((GID, "prerelease"),)))
        reopened.set_channel(GID, "stable")
        self.assertTrue(reopened.games()[0]["update_needed"])
        self.assertTrue(reopened.record_check(GID, "stable", None))
        self.assertFalse(reopened.record_check(GID, "prerelease", {"tag": "v1.0.0", "asset": replacement}))
        self.assertIsNone(reopened.next_due(spacing=0))  # The late result didn't replace the stable check.

    def test_replaced_asset_changes_badge_and_successful_install_invalidates_the_check(self):
        self.release("v1")
        self.store.install(GID)
        rebuilt = self.release("v1", tar_game(b"#!/bin/sh\nexit 1\n"))
        chosen = {"tag": "v1", "asset": rebuilt}
        self.assertTrue(self.store.record_check(GID, "stable", chosen))
        self.assertFalse(self.store.record_check(GID, "stable", chosen))
        self.assertFalse(self.store.install(GID)["update_needed"])
        self.assertEqual(self.store.next_due(), (REPO, ((GID, "stable"),)))
        self.store.record_check(GID, "stable", chosen)
        self.assertIsNone(self.store.next_due(spacing=0))
        self.store.install(GID, tag="v1")  # Already-installed early return.
        self.assertEqual(self.store.next_due(), (REPO, ((GID, "stable"),)))
        self.store.record_check(GID, "stable", chosen)
        self.store.remove(GID)
        self.assertFalse(self.store.record_check(GID, "stable", chosen))
        self.assertEqual(list(self.store.db.execute("SELECT game FROM game_updates")), [])

    def test_poll_spacing_and_stalest_first_survive_a_clock_jump(self):
        other_repo = "sample/other"
        other = "github:" + other_repo + "/game"
        for repo in (other_repo, REPO):
            self.publish(("v1", False, None), repo=repo)
            self.store.install("github:" + repo + "/game")
        self.assertEqual(self.store.next_due(100), (REPO, ((GID, "stable"),)))
        self.store.record_check(GID, "stable", None, now=100)
        self.assertIsNone(self.store.next_due(699))
        self.assertEqual(self.store.next_due(700), (other_repo, ((other, "stable"),)))
        self.store.record_check(other, "stable", None, now=700)
        self.assertIsNone(self.store.next_due(100 + 8 * 3600 - 1))
        self.assertEqual(self.store.next_due(700 + 8 * 3600), (REPO, ((GID, "stable"),)))
        self.store.record_check(GID, "stable", None, now=100000)
        with patch("time.time", return_value=1300):
            self.assertEqual(self.store.next_due(), (REPO, ((GID, "stable"),)))
            self.store.record_check(GID, "stable", None)
            self.assertIsNone(self.store.next_due(spacing=0))

    def test_stale_offline_preview_and_late_poll_cannot_delay_or_undo_fresher_checks(self):
        with patch("time.time", return_value=1000):
            self.release("v1")
            self.store.install(GID)
            self.assertFalse(self.store.preview(GID)["update_needed"])
        with patch("time.time", return_value=31000):
            self.network.routes[RELEASES] = ConnectionResetError()
            self.store.preview(GID)
            self.assertEqual(self.store.next_due(), (REPO, ((GID, "stable"),)))
            self.assertTrue(self.store.record_check(GID, "stable", {"tag": "v2", "asset": asset(b"new")}))
            page = self.store.preview(GID)  # Same offline fallback still points to v1.
            self.assertTrue(page["update_needed"])
            self.assertNotIn("latest_tag", page)
            self.assertFalse(self.store.record_check(GID, "stable", None, now=30999))
            self.assertTrue(self.store.games()[0]["update_needed"])

    def test_switching_versions_keeps_one_install_and_the_shared_save(self):
        self.publish(("v0.2.0-beta.1", True, None), ("v0.1.0", False, None))
        stable = self.store.install(GID)
        self.assertEqual((stable["tag"], stable["prerelease"], stable["channel"]), ("v0.1.0", False, "stable"))
        save = self.store.save_dir(GID)
        save.mkdir(parents=True)
        (save / "slot").write_bytes(b"level 3")
        page = self.store.preview(GID)
        self.assertEqual((page["update_needed"], page["latest_prerelease_tag"], page["has_prereleases"]),
                         (False, "v0.2.0-beta.1", True))
        self.assertEqual([r["tag"] for r in page["releases"]], ["v0.2.0-beta.1", "v0.1.0"])
        # Picking the beta by hand opts this game in to pre-releases.
        beta = self.store.install(GID, tag="v0.2.0-beta.1")
        self.assertEqual((beta["tag"], beta["prerelease"], beta["channel_override"]),
                         ("v0.2.0-beta.1", True, "prerelease"))
        self.assertFalse(Path(stable["install_dir"]).exists())
        self.assertEqual(len(list((self.home / "github" / REPO / "game").iterdir())), 1)
        page = self.store.preview(GID)
        self.assertEqual((page["update_needed"], page["latest_prerelease"], page["latest_prerelease_tag"]),
                         (False, True, None))
        # Back on Stable, the stable release is an older version.
        self.store.set_channel(GID, "stable")
        page = self.store.preview(GID)
        self.assertEqual((page["latest_tag"], page["update_needed"], page["downgrade"], page["prerelease"]),
                         ("v0.1.0", True, True, True))
        rolled = self.store.install(GID, tag="v0.1.0")
        self.assertEqual((rolled["tag"], rolled["prerelease"], rolled["channel"]), ("v0.1.0", False, "stable"))
        self.assertEqual((save / "slot").read_bytes(), b"level 3")
        self.assertEqual(rolled["save_path"], str(save))
        # The same build again is a no-op.
        self.assertEqual(self.store.install(GID, tag="v0.1.0")["install_dir"], rolled["install_dir"])
        with self.assertRaises(github.ReleaseError) as missing:
            self.store.install(GID, tag="v9.9.9")
        self.assertEqual(missing.exception.kind, "not_found")
        self.store.remove(GID)
        self.assertIsNone(self.store.channel_override(GID))
        self.assertEqual((save / "slot").read_bytes(), b"level 3")

    def test_stable_channel_explains_a_prerelease_only_repository(self):
        self.publish(("v0.1.0-alpha.1", True, None))
        with self.assertRaises(github.ReleaseError) as only:
            self.store.install(GID)
        self.assertEqual(only.exception.kind, "no_release")
        self.assertIn("pre-release", str(only.exception))
        self.store.set_channel(GID, "prerelease")
        game = self.store.install(GID)
        self.assertEqual((game["tag"], game["prerelease"]), ("v0.1.0-alpha.1", True))

    def test_prerelease_flag_survives_offline_and_older_libraries(self):
        self.publish(("v0.2.0-beta.1", True, None))
        self.store.set_channel(GID, "prerelease")
        self.store.install(GID)
        self.network.routes.clear()  # GitHub is unreachable now
        offline = self.store.summary(self.store.game(GID), detail=True)
        self.assertEqual((offline["prerelease"], offline["channel"], offline["channel_override"],
                          offline["default_channel"]), (True, "prerelease", "prerelease", "stable"))
        self.assertIs(self.store.games()[0]["prerelease"], True)
        # A library from before channels: no prerelease column or channel tables.
        self.store.close()
        with closing(sqlite3.connect(self.home / "meta/library.sqlite3")) as db, db:
            db.execute("ALTER TABLE games DROP COLUMN prerelease")
            db.execute("DROP TABLE game_channels")
            db.execute("DROP TABLE library_settings")
        reopened = Store(self.home)
        self.addCleanup(reopened.close)
        old = reopened.summary(reopened.game(GID), detail=True)
        self.assertEqual((old["tag"], old["prerelease"], old["channel"]), ("v0.2.0-beta.1", False, "stable"))

    def test_no_release_does_not_install_source_code(self):
        with self.assertRaisesRegex(ValueError, "latest GitHub Release"):
            self.store.install(GID)
        self.assertEqual(self.store.games(), [])
        self.assertEqual(self.network.calls, [github.API + "/repos/" + REPO, CATALOG, RELEASES])

    def test_only_three_part_github_ids_and_canonical_slug_keys(self):
        with self.assertRaisesRegex(ValueError, "github:owner/repo/slug"):
            self.store.install("github:sample/game")
        for gid in ("github:sample/game/..", "github:sample/game/pong/oops",
                    "github:sample/../game", "github:sample/game/.hidden", "github:sample/game/"):
            with self.subTest(gid=gid), self.assertRaises(ValueError):
                self.store.install(gid)
        self.assertEqual(self.network.calls, [])
        self.assertEqual(registry.github_target("github:SAMPLE/Game/PLAY"), (REPO, "play"))
        self.assertEqual(registry.github_id(REPO, "PLAY"), "github:sample/game/play")
        self.assertEqual(self.store._lock_path(GID).name, "sample:game:game.lock")
        with self.store._publication(registry.github_id("a" * 39 + "/" + "b" * 100, "c" * 128)):
            pass  # Still representable as a lock file on Linux.

    def test_restart_ignores_old_install_without_purging_its_files_or_row(self):
        old = self.home / "github" / REPO / "release-0123456789abcdef01234567"
        asset = old / "release-assets"
        asset.mkdir(parents=True)
        with self.store.db:
            self.store.db.execute(
                "INSERT INTO games(id, source, title, install_dir, pinned, size) VALUES (?, 'github', 'Old', ?, 1, 0)",
                ("github:" + REPO, str(old)),
            )
        self.store.reconcile()
        self.assertTrue(asset.is_dir())
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM games").fetchone()[0], 1)
        self.assertEqual(self.store.games(), [])
        self.assertEqual(self.store.storage()["games"], 0)
        self.assertIsNone(self.store.next_due())

    def test_install_requires_catalog_even_when_the_archive_is_valid(self):
        for root in [404, ENTRY, {"games": {"sibling": ENTRY}}, {"games": {"game": {}}},
                     json.dumps(MANIFEST).encode() + b" " * (64 << 10)]:
            with self.subTest(root=root):
                artifact = self.release("v1")
                self.network.routes[CATALOG] = root
                with self.assertRaises(github.ReleaseError) as exc:
                    self.store.install(GID)
                self.assertEqual(exc.exception.kind, "not_found")
                self.assertNotIn(artifact["browser_download_url"], self.network.calls)

    def test_archive_must_identify_exactly_the_requested_game_at_its_root(self):
        self.release("v1")
        current = self.store.install(GID)
        wrapped = tar_files({"sub/couchmix.json": json.dumps(MANIFEST).encode(), "sub/bin/game": b"#!/bin/sh\n"})
        for bad in (tar_game(manifest=None), tar_game(manifest=ENTRY), tar_game(manifest={"games": {"game": {}}}),
                    tar_game(manifest={"games": {"other": ENTRY}}),
                    tar_game(manifest={"games": {"game": ENTRY, "other": ENTRY}}), wrapped):
            self.release("v2", bad)
            with self.assertRaises(github.ReleaseError) as failure:
                self.store.install(GID)
            self.assertEqual(failure.exception.kind, "bad_archive")
            self.assertEqual(self.store.game(GID)["install_dir"], current["install_dir"])
            self.assertEqual(len(list(Path(current["install_dir"]).parent.iterdir())), 1)

    def test_web_and_native_siblings_bootstrap_only_the_web_game(self):
        web = {"entry": "play.html"}
        self.network.routes[CATALOG] = {"games": {"game": ENTRY, "game-2": web}}
        native_data = tar_game()
        web_data = tar_game(b"Hello", "play.html", {"games": {"game-2": web}})
        native = asset(native_data)
        browser = asset(web_data, "game-2-html5.tar.gz")
        self.network.routes[RELEASES] = [{"tag_name": "v1", "assets": [browser, native]}]
        self.network.routes[native["browser_download_url"]] = native_data
        self.network.routes[browser["browser_download_url"]] = web_data
        with patch.object(self.store, "ensure_web_runtime") as ensure:
            first = self.store.install(GID)
            ensure.assert_not_called()
            second = self.store.install(GID + "-2")
            ensure.assert_called_once()
        self.assertTrue((Path(first["install_dir"]) / "bin/game").exists())
        self.assertEqual((Path(second["install_dir"]) / "play.html").read_bytes(), b"Hello")

    def test_native_release_cannot_substitute_a_web_entry(self):
        web = {"games": {"game": {"entry": "play.html"}}}
        self.release("v1", tar_game(b"Hello", "play.html", web))
        with self.assertRaisesRegex(github.ReleaseError, "release target"):
            self.store.install(GID)

    def test_siblings_share_the_release_but_own_their_files_and_preferences(self):
        sibling = GID + "-2"
        self.network.routes[CATALOG] = {"games": {"game": ENTRY, "game-2": ENTRY}}
        artifacts = []
        for slug in ("game-2", "game"):
            data = tar_game(manifest={"games": {slug: {**ENTRY, "title": slug, "path": "games/" + slug}}})
            artifact = asset(data, f"{slug}-linux-{host_arch()}.tar.gz")
            artifacts.append(artifact)
            self.network.routes[artifact["browser_download_url"]] = data
        self.network.routes[RELEASES] = [{"tag_name": "v1", "assets": artifacts}]
        game = self.store.install(GID)
        other = self.store.install(sibling)
        self.assertEqual(self.network.calls.count(RELEASES), 1)
        self.assertEqual(Path(game["install_dir"]).parent, self.home / "github" / REPO / "game")
        self.assertEqual(Path(other["install_dir"]).parent, self.home / "github" / REPO / "game-2")
        folders = (self.store.save_dir, self.store.cache_dir, self.store.shared_cache_dir, self.store.data_dir)
        for folder in folders:
            for gid in (GID, sibling):
                path = folder(gid)
                self.assertEqual(path.parts[-4:], ("github", "sample", "game", gid.rsplit("/", 1)[1]))
                path.mkdir(parents=True)
                (path / "owned").write_text(gid)
        self.store.set_channel(GID, "prerelease")
        self.store.set_internet(GID, True)
        self.store.played(GID, started=True)
        self.assertEqual(self.store.effective_channel(sibling), "stable")
        self.assertFalse(self.store.internet(sibling))
        with self.store._publication(GID):
            self.store.reconcile()
            self.assertTrue(Path(other["install_dir"]).exists())
            self.store.clear_save(sibling)
        self.assertEqual((self.store.save_dir(GID) / "owned").read_text(), GID)
        self.store.remove(sibling)
        self.store.reconcile()
        self.assertEqual(self.store.games()[0]["play_count"], 1)
        self.assertTrue(Path(game["install_dir"]).is_dir())
        self.assertFalse(self.store.shared_cache_dir(sibling).exists())
        for folder in folders:
            self.assertEqual((folder(GID) / "owned").read_text(), GID)

    def test_registration_requires_matching_key_and_cleanup_respects_sibling_stages(self):
        tree = self.store.dev / "game"
        (tree / "bin").mkdir(parents=True)
        (tree / "bin/game").write_bytes(b"#!/bin/sh\n")
        (tree / "bin/game").chmod(0o755)
        with self.assertRaises(ValueError):
            self.store.register("game")
        (tree / "couchmix.json").write_text(json.dumps({"games": {"other": ENTRY}}))
        with self.assertRaises(ValueError):
            self.store.register("game")
        (tree / "couchmix.json").write_text(json.dumps(MANIFEST))
        self.store.register("game")
        sibling = self.store.dev / ".game.stage-two.stage-abcdefgh"
        sibling.mkdir()
        self.store.collect_dev_stages("dev:game")
        self.store.remove("dev:game")
        self.assertTrue(sibling.exists())
