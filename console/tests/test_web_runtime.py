"""Exercise the pinned bootstrap through both GitHub and Local Dev."""
import hashlib
import io
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_github import CATALOG, GID, META, RELEASES, REPO, Network, Response, asset, tar_game
from library import github, web_runtime
from library.github import ReleaseError
from library.store import Store
from runner import architecture, web_runtime_pins as pins

WEB_MANIFEST = {"games": {"game": {"entry": "site/index.html"}}}


def bundle(extra=None):
    tar = io.BytesIO()
    with tarfile.open(fileobj=tar, mode="w") as archive:
        for name in sorted(web_runtime.REQUIRED):
            entry = tarfile.TarInfo(name)
            entry.size = 1
            archive.addfile(entry, io.BytesIO(b"x"))
        if extra:
            archive.addfile(extra)
    return subprocess.check_output(["zstd", "-cq"], input=tar.getvalue())


class WebRuntime(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Store(self.root)
        self.addCleanup(self.store.close)
        self.directory = self.root / "runtimes/web"
        self.network = Network()
        self.store.client.open = self.network.open
        self.network.routes[github.API + "/repos/" + REPO] = META
        self.network.routes[CATALOG] = WEB_MANIFEST
        self.archive = self.root / "runtime.tar.zst"
        self.pin = dict(pins.ASSETS[architecture.host_arch()], unpacked_size=len(web_runtime.REQUIRED))
        self.set_bundle(bundle())
        replace = patch.dict(pins.ASSETS, {architecture.host_arch(): self.pin})
        replace.start()
        self.addCleanup(replace.stop)
        self.url = f"https://github.com/{pins.REPO}/releases/download/{pins.RELEASE}/{self.pin['asset']}"
        self.network.routes[self.url] = self.archive.read_bytes()
        self.web_game()

    def web_game(self, data=None, name="game-web.tar.gz"):
        data = data or tar_game(b"Hello", "site/index.html", WEB_MANIFEST)
        game = asset(data, name)
        self.network.routes[RELEASES] = [{"tag_name": "v1", "assets": [game]}]
        self.network.routes[game["browser_download_url"]] = data

    def set_bundle(self, data):
        self.archive.write_bytes(data)
        self.pin.update(size=len(data), sha256=hashlib.sha256(data).hexdigest())

    def test_multi_profile_launch_requires_the_session_bridge(self):
        from supervisor.library_service import LibraryService
        from runner.manifest import Refused
        service = LibraryService.__new__(LibraryService)
        service.store = SimpleNamespace(web_runtime=lambda: self.root)
        self.assertEqual(service.prepare_web_game(SimpleNamespace(session=None)), self.root)
        game = SimpleNamespace(session=object())
        with self.assertRaises(Refused) as refused:
            service.prepare_web_game(game)
        self.assertEqual(refused.exception.reason, "web_runtime_outdated")
        for file in web_runtime.SESSION_FILES:
            target = self.root / file
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch()
        self.assertEqual(service.prepare_web_game(game), self.root)
        target.unlink()
        target.symlink_to(self.archive)
        with self.assertRaises(Refused):
            service.prepare_web_game(game)
        service.store.web_runtime = lambda: None
        service.store.ensure_web_runtime = Mock()
        with patch.object(web_runtime, "REQUIRED", web_runtime.REQUIRED - web_runtime.SESSION_FILES):
            with self.assertRaises(Refused) as outdated:
                service.prepare_web_game(game)
            self.assertEqual(outdated.exception.reason, "web_runtime_outdated")
            service.store.ensure_web_runtime.assert_not_called()
        self.assertTrue(web_runtime.SESSION_FILES <= web_runtime.REQUIRED)
        self.assertTrue(web_runtime.PREPARE_FILES <= web_runtime.REQUIRED)
        self.assertTrue(web_runtime.supports_sessions(None))
        self.assertTrue(web_runtime.supports_prepare(None))
        # HARDWARE_FILES stays optional on v1 and is required for non-v1 runtimes.
        self.assertIn("resources/app/hardware.cjs", web_runtime.HARDWARE_FILES)
        if pins.RELEASE == "web-runtime-v1":
            self.assertFalse(web_runtime.HARDWARE_FILES <= web_runtime.REQUIRED)
        else:
            self.assertTrue(web_runtime.HARDWARE_FILES <= web_runtime.REQUIRED)

    def test_bootstrap_once_and_repair_missing_file_on_reinstall(self):
        events = []
        game = self.store.install(GID, lambda *args: events.append(args))
        self.assertEqual(game["id"], GID)
        self.assertEqual((Path(game["install_dir"]) / "site/index.html").read_bytes(), b"Hello")
        dest = self.directory / f"{pins.RELEASE}-{self.pin['sha256'][:12]}"
        self.assertEqual(self.store.web_runtime(), dest)
        self.assertIn(("web_runtime", 0, self.pin["size"]), events)
        self.assertIn(("web_runtime", self.pin["size"], self.pin["size"]), events)
        for path in web_runtime.REQUIRED:
            self.assertEqual(os.access(dest / path, os.X_OK), path in web_runtime.PROGRAMS)
        self.assertGreaterEqual(self.store.storage()["runtimes_bytes"], self.pin["unpacked_size"])
        self.store.install(GID)
        self.assertEqual(self.network.calls.count(self.url), 1)
        (dest / "electron").unlink()
        self.assertIsNone(self.store.web_runtime())
        self.store.install(GID)
        self.assertEqual(self.network.calls.count(self.url), 2)
        self.assertTrue((dest / "electron").exists())

    def test_install_rejects_mislabeled_games_before_bootstrapping(self):
        self.web_game(tar_game())
        with self.assertRaisesRegex(ReleaseError, "web game requires"):
            self.store.install(GID)
        self.assertNotIn(self.url, self.network.calls)

    def test_web_archive_requires_a_single_explicit_matching_manifest_entry(self):
        invalid = (
            None,
            {"games": {"game": {}}},
            {"games": {"sibling": {"entry": "index.html"}}},
            {"games": {"game": {"entry": "index.html"}, "sibling": {"entry": "index.html"}}},
        )
        for attempt, manifest in enumerate(invalid, 1):
            with self.subTest(manifest=manifest):
                self.web_game(tar_game(b"Hello", "index.html", manifest))
                with patch("library.github.time.time", return_value=attempt * (github.CACHE_TTL + 1)), \
                        self.assertRaises(ReleaseError) as failure:
                    self.store.install(GID)
                self.assertEqual(failure.exception.kind, "bad_archive")
        self.assertNotIn(self.url, self.network.calls)

    def test_game_archive_cannot_disguise_a_link_as_the_entry(self):
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as archive:
            archive.addfile(tarfile.TarInfo("game.html"))
            entry = tarfile.TarInfo("index.html")
            entry.type, entry.linkname = tarfile.SYMTYPE, "game.html"
            archive.addfile(entry)
        self.web_game(data.getvalue(), "game-html5.tar.gz")
        with self.assertRaisesRegex(ReleaseError, "cannot contain links"):
            self.store.install(GID)
        self.assertNotIn(self.url, self.network.calls)

    def test_resumes_partial_runtime_by_sha256(self):
        data = self.archive.read_bytes()
        self.directory.mkdir(parents=True)
        part = self.directory / (self.pin["sha256"] + ".part")
        part.write_bytes(data[:12])

        def resume(request, timeout):
            self.assertEqual(request.full_url, self.url)
            self.assertEqual(request.get_header("Range"), "bytes=12-")
            response = Response(data[12:])
            response.status = 206
            response.headers = {"Content-Range": f"bytes 12-{len(data) - 1}/{len(data)}"}
            return response

        self.store.client.open = resume
        destination = self.store.ensure_web_runtime()
        self.assertEqual(self.store.web_runtime(), destination)
        self.assertFalse(part.exists())

    def test_cleanup_precedes_space_check_without_losing_resumable_partial(self):
        with patch.object(pins, "RELEASE", "web-runtime-v0"):
            old = self.store.ensure_web_runtime(archive=self.archive)
        stage = self.directory / ".stage-orphan"
        stage.mkdir()
        stale = self.directory / ("0" * 64 + ".part")
        stale.touch()
        current = self.directory / (self.pin["sha256"] + ".part")
        current.write_bytes(self.archive.read_bytes())

        def disk_usage(path):
            if old.exists() or stale.exists() or stage.exists():
                return SimpleNamespace(free=0)
            return SimpleNamespace(free=web_runtime.saves.DISK_RESERVE + self.pin["unpacked_size"])

        with patch.object(web_runtime, "_confirmed", return_value=True), \
                patch("updater.releases.shutil.disk_usage", side_effect=disk_usage):
            self.store.ensure_web_runtime()
        self.assertIsNotNone(self.store.web_runtime())
        self.assertEqual(self.network.calls, [])

    def test_offline_bootstrap_does_not_publish_game(self):
        self.network.routes[self.url] = ConnectionError("offline")
        with patch("updater.releases.time") as clock, self.assertRaises(ReleaseError) as failure:
            self.store.install(GID)
        self.assertEqual(failure.exception.kind, "web_runtime_offline")
        self.assertEqual(self.network.calls.count(self.url), 3)
        self.assertEqual([c.args for c in clock.sleep.call_args_list], [(0.5,), (1.0,)])
        self.assertEqual(self.store.games(), [])
        self.assertIsNone(self.store.web_runtime())

    def test_digest_mismatch_never_publishes(self):
        self.pin["sha256"] = "0" * 64
        for source in (None, self.archive):
            with self.subTest(source=source), self.assertRaisesRegex(ReleaseError, "checksum") as failure:
                self.store.ensure_web_runtime(archive=source)
            self.assertEqual(failure.exception.kind, "web_runtime_failed")
            self.assertIsNone(self.store.web_runtime())
            self.assertEqual(list(self.directory.iterdir()), [])

    def test_preserves_disk_reserve_for_both_paths(self):
        for source in (None, self.archive):
            with patch("runner.saves._free_bytes", return_value=0), \
                    patch("updater.releases.shutil.disk_usage") as space, self.assertRaises(ReleaseError) as failure:
                space.return_value.free = web_runtime.saves.DISK_RESERVE + self.pin["size"]
                self.store.ensure_web_runtime(archive=source)
            self.assertEqual(failure.exception.kind, "no_space")
        self.assertEqual(self.network.calls, [])

    def test_cancelled_download_can_resume_under_the_same_digest(self):
        def cancel(state, done, total):
            if done:
                raise ReleaseError("cancelled", "Cancelled")

        with self.assertRaises(ReleaseError) as failure:
            self.store.ensure_web_runtime(cancel)
        self.assertEqual(failure.exception.kind, "cancelled")
        self.assertIsNone(self.store.web_runtime())
        # The second request already has a complete partial, so it must
        # check cancellation again before doing any unpacking.
        with patch.object(web_runtime, "_extract") as extract, self.assertRaises(ReleaseError) as failure:
            self.store.ensure_web_runtime(cancel)
        self.assertEqual(failure.exception.kind, "cancelled")
        extract.assert_not_called()
        self.assertIsNotNone(self.store.ensure_web_runtime())
        self.assertEqual(self.network.calls.count(self.url), 1)

    def test_launch_can_cancel_while_another_runtime_installer_holds_the_lock(self):
        self.directory.mkdir(parents=True)
        reports = []

        def cancel(state, done, total):
            reports.append((state, done, total))
            if len(reports) == 2:
                raise ReleaseError("cancelled", "Cancelled")

        with ThreadPoolExecutor(1) as pool, web_runtime._lock(self.directory, wait=False):
            launch = pool.submit(self.store.ensure_web_runtime, cancel)
            with self.assertRaises(ReleaseError) as failure:
                launch.result(timeout=3)
            self.assertEqual(failure.exception.kind, "cancelled")
        self.assertEqual(self.network.calls, [])

    def test_game_transfer_does_not_block_a_runtime_launch(self):
        with ThreadPoolExecutor(1) as pool, self.store.transfer:
            destination = pool.submit(self.store.ensure_web_runtime).result(timeout=3)
        self.assertEqual(destination, self.store.web_runtime())

    def test_local_push_and_concurrent_launch_share_a_single_runtime(self):
        other = Store(self.root)
        self.addCleanup(other.close)
        other.client.open = self.network.open
        with ThreadPoolExecutor(2) as pool:
            push = pool.submit(self.store.ensure_web_runtime, archive=self.archive)
            launch = pool.submit(other.ensure_web_runtime)
            first, second = push.result(), launch.result()
        self.assertEqual(first, second)
        self.assertEqual(self.store.web_runtime(), first)
        self.assertTrue(self.archive.exists())
        self.assertLessEqual(self.network.calls.count(self.url), 1)

    def test_local_dev_never_needs_a_network_and_rejects_linked_uploads(self):
        link = self.root / "linked"
        link.symlink_to(self.archive)
        with self.assertRaises(ReleaseError):
            self.store.ensure_web_runtime(archive=link)
        self.store.ensure_web_runtime(archive=self.archive)
        self.assertIsNotNone(self.store.web_runtime())
        self.assertFalse(self.network.calls)

    def test_local_push_and_recovery_clear_redundant_current_download(self):
        self.directory.mkdir(parents=True)
        part = self.directory / (self.pin["sha256"] + ".part")
        part.write_bytes(self.archive.read_bytes()[:12])
        self.store.ensure_web_runtime(archive=self.archive)
        self.assertFalse(part.exists())
        # Simulate power loss after rename and before unlinking the archive.
        part.write_bytes(self.archive.read_bytes())
        self.store.reconcile()
        self.assertFalse(part.exists())
        self.assertIsNotNone(self.store.web_runtime())
        self.assertTrue(self.archive.exists())

    def test_even_pinned_archives_reject_links_traversal_and_wrong_sizes(self):
        link = tarfile.TarInfo("alias")
        link.type, link.linkname = tarfile.SYMTYPE, "electron"
        for extra in (link, tarfile.TarInfo("../escape"), None):
            self.set_bundle(bundle(extra))
            if not extra:
                self.pin["unpacked_size"] -= 1
            with self.subTest(extra=extra), self.assertRaises(ReleaseError):
                self.store.ensure_web_runtime(archive=self.archive)
            self.assertFalse((self.directory / "escape").exists())
            self.assertEqual(list(self.directory.iterdir()), [])

    def test_only_matching_confirmed_slot_can_retire_a_previous_runtime(self):
        with patch.object(pins, "RELEASE", "web-runtime-v0"):
            old = self.store.ensure_web_runtime(archive=self.archive)
        (self.root / "etc").mkdir()
        (self.root / "etc/couchmix-release").write_text("LAYOUT=ab\nSLOT=B\nVERSION=1.0\nREVISION=abcd\n")
        journal = self.root / "data/system/updater/state.json"
        journal.parent.mkdir(parents=True)
        trial = self.root / "run/couchmix-update-trial"
        trial.parent.mkdir()
        with patch.object(web_runtime, "_confirmed", partial(web_runtime._confirmed, self.root)):
            active = self.store.ensure_web_runtime(archive=self.archive)
            for state, slot in (("pending_boot", "B"), ("verifying", "B"), ("idle", "A"), ("idle", "B")):
                journal.write_text(json.dumps(dict(state=state, target_slot=slot, target_version="1.0",
                                                   target_revision="abcd")))
                if state == "idle" and slot == "B":
                    trial.touch()
                self.store.reconcile()
                self.assertTrue(old.exists())
            trial.unlink()
            self.store.reconcile()
            self.assertFalse(old.exists())
            self.assertEqual(self.store.web_runtime(), active)
