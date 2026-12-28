"""The runner's Python side: the manifest, the ELF reader, the jail's
command line and environment, and (where bwrap and a user namespace work,
as in the sim image with --privileged) the walls game in a real jail, and
under the sim's labwc a window made as GLFW makes one (Toplevel), and what
a game is told of a 4K output (Density, which needs wlr-randr).

  python3 -m unittest discover -s console/runner/tests       (the Mac: the walls test skips)
  docker run --rm --privileged -v "$PWD":/repo -w /repo/console couchmix-sim \\
    sh -c 'make -s -C runner all walls toplevel density && export CONSOLE=$PWD \\
           && . sim/start-labwc.sh && python3 -m unittest discover -s runner/tests -v'
"""

import errno
import json
import os
import re
import select
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

CONSOLE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, CONSOLE)
from runner.tests import harness as run
from runner import jail, manifest, saves, wayland  # noqa: E402

WALLS = os.path.join(CONSOLE, "runner", "tests", "walls")
TOPLEVEL = os.path.join(CONSOLE, "runner", "tests", "toplevel", "bin", "toplevel")
DENSITY = os.path.join(CONSOLE, "runner", "tests", "density", "bin", "density")


class Saves(unittest.TestCase):
    """SaveWatch.sync: what changed since the last sync fsynced, file then
    directories, opened with no symlink followed (the game owns the tree),
    and nothing but files and directories."""

    def setUp(self):
        self.top = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.top)
        self.save = os.path.join(self.top, "profile", "game")
        os.makedirs(self.save)
        self.synced = []
        real = os.fsync

        def fsync(fd):
            self.synced.append(os.path.relpath(os.readlink(f"/proc/self/fd/{fd}"), self.top))
            real(fd)
        os.fsync = fsync
        self.addCleanup(setattr, os, "fsync", real)

    def write(self, rel, data=b"x"):
        p = os.path.join(self.save, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)

    def settle(self, w):
        w.poll()
        saved, over = w.poll()
        self.assertEqual((saved, over), (True, None))

    def test_multi_save_reports_targets_and_keeps_syncing_after_failure(self):
        shared = Path(self.top) / "_shared"
        shared.mkdir()
        other = Path(self.top) / "other"
        other.mkdir()
        w = saves.MultiSaveWatch({"p1": self.save, "alias": self.save + "/", "p2": other},
                                 shared, sync_root=self.top)
        (shared / "lap").write_bytes(b"12")
        self.settle(w)
        self.assertEqual((w.changed_profiles, w.changed_shared, w.total), ([], True, 2))
        self.assertEqual(w.sync()[0], 1)
        (other / "score").touch()
        self.settle(w)
        self.assertEqual((w.changed_profiles, w.changed_shared), (["p2"], False))
        self.write("prefs", b"321")
        (shared / "lap").write_bytes(b"9")
        self.assertEqual(w.poll(final=True), (True, None))
        self.assertEqual((w.changed_profiles, w.changed_shared, w.total), (["p1"], True, 4))
        with mock.patch.object(w.watches["p1"], "sync", side_effect=OSError(errno.EIO, "failed")):
            with self.assertRaisesRegex(OSError, "failed"):
                w.sync()
        self.assertEqual(w.sync()[0], 1, "only the failed target needs to be retried")
        self.assertEqual(w.sync_progress()["current"]["event"], "end")

    def test_any_save_growth_enforces_the_disk_reserve(self):
        shared = Path(self.top) / "_shared"
        shared.mkdir()
        for root in (shared, Path(self.save)):
            w = saves.MultiSaveWatch({"p1": self.save}, shared)
            (root / "lap").write_bytes(b"1")
            with mock.patch.object(saves, "_free_bytes", return_value=saves.DISK_RESERVE - 1):
                self.assertIn("grew", w.poll(final=True)[1])

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "reads fds' paths from /proc")
    def test_changed_files_then_their_directories(self):
        self.write("old.bin")
        w = saves.SaveWatch(self.save)
        self.write("slot1/deep/progress.json")
        self.settle(w)
        self.assertEqual(w.sync(), (1, 4))
        self.assertEqual(self.synced, ["profile/game/slot1/deep/progress.json", "profile/game/slot1/deep",
                                       "profile/game/slot1", "profile/game", "profile"])
        self.assertEqual(w.sync(), (0, 0), "nothing new")
        del self.synced[:]
        os.remove(os.path.join(self.save, "old.bin"))
        self.write("slot1/deep/progress.json", b"more")
        self.settle(w)
        self.assertEqual(w.sync(), (1, 3), "the profile's directory only the first time")
        self.assertEqual(self.synced, ["profile/game/slot1/deep/progress.json", "profile/game/slot1/deep",
                                       "profile/game/slot1", "profile/game"])

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "reads fds' paths from /proc")
    def test_no_symlink_is_followed_and_a_fifo_is_let_be(self):
        w = saves.SaveWatch(self.save)
        self.write("d/save.bin")
        outside = os.path.join(self.top, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "save.bin"), "wb") as f:
            f.write(b"x")
        os.mkfifo(os.path.join(self.save, "pipe"))
        self.settle(w)
        # Between the scan and the sync, the game swaps its directory for
        # a symlink out of its saves.
        shutil.rmtree(os.path.join(self.save, "d"))
        os.symlink(outside, os.path.join(self.save, "d"))
        files, _ = w.sync()
        self.assertEqual(files, 0)
        self.assertFalse([p for p in self.synced if p.startswith("outside")], self.synced)
        self.assertNotIn("profile/game/pipe", self.synced)

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "reads fds' paths from /proc")
    def test_the_cards_failure_is_raised_once_the_rest_is_synced(self):
        w = saves.SaveWatch(self.save)
        self.write("a.bin")
        self.write("b.bin")
        self.settle(w)
        recorded = os.fsync

        def failing(fd):
            if os.readlink(f"/proc/self/fd/{fd}").endswith("a.bin"):
                raise OSError(errno.EIO, "Input/output error")
            recorded(fd)
        os.fsync = failing
        with self.assertRaises(OSError) as cm:
            w.sync()
        self.assertEqual(cm.exception.errno, errno.EIO)
        self.assertEqual(self.synced, ["profile/game/b.bin", "profile/game", "profile"], "the rest synced")
        os.fsync = recorded
        self.assertEqual(w.sync(), (2, 1), "both files again, and their directory")
        self.assertEqual(w.sync(), (0, 0))

    def test_scan_guard_and_cache_entry_limit(self):
        """Empty directories have no size, but each takes the card's space:
        without a count a game could make them without end."""
        for n in range(3):
            os.makedirs(os.path.join(self.save, f"d{n}"))
        self.assertEqual(saves.scan(self.save, max_files=3), (0, 0, ()), "files only, under the cap")
        w = saves.SaveWatch(self.save)
        os.makedirs(os.path.join(self.save, "d3"))
        self.assertEqual(saves.scan(self.save, max_files=3), (0, 4, None), "past it")
        self.assertEqual(w.poll(), (False, None))
        self.assertEqual(saves.cache_over(self.save, 1 << 20, max_files=3),
                         "its shader cache is over 3 files and directories")
        self.assertIsNone(saves.cache_over(self.save, 1 << 20, max_files=4))

    def test_free_space_floor_checks_only_save_growth(self):
        self.write("slot", b"initial")
        watch = saves.SaveWatch(self.save)
        with mock.patch("os.statvfs", return_value=mock.Mock(f_bavail=0, f_frsize=4096)) as space:
            self.assertEqual(watch.poll(), (False, None))
            space.assert_not_called()
            self.write("slot", b"larger now")
            self.assertEqual(watch.poll()[1], "its saves grew with less than 256.0 MiB free")

    def test_oversized_tree_uses_bounded_fingerprint_and_flushes_on_exit(self):
        self.write("slot1")
        self.write("slot2")
        with mock.patch.object(saves, "SAVE_SCAN_GUARD", 1):
            watch = saves.SaveWatch(self.save)
            self.assertIsInstance(watch.reported, saves.TreeDigest)
            self.write("slot2", b"updated")
            with mock.patch.object(saves, "_measure", side_effect=AssertionError("repeated full scan")):
                self.assertEqual(watch.poll(), (False, None))
            self.assertEqual(watch.poll(final=True), (True, None))
            if sys.platform.startswith("linux"):
                self.assertEqual(watch.sync(), (0, 1))
                self.assertEqual(watch.sync(), (0, 0))

    def test_large_save_walks_once_under_disk_pressure_and_sees_allocated_growth(self):
        path = os.path.join(self.save, "sparse")
        with open(path, "wb") as stream:
            stream.truncate(1 << 20)
        self.write("slot")
        space = mock.Mock(f_bavail=1000, f_frsize=4096)
        with (mock.patch.object(saves, "SAVE_SCAN_GUARD", 1),
              mock.patch("os.statvfs", return_value=space),
              mock.patch.object(time, "monotonic", return_value=100.0) as clock):
            watch = saves.SaveWatch(self.save)
            with mock.patch.object(saves, "_measure", wraps=saves._measure) as measure:
                clock.return_value += saves.PRESSURE_SCAN_INTERVAL + 1
                self.assertEqual(watch.poll(), (False, None))
                measure.assert_not_called()

                with open(path, "r+b") as stream:
                    stream.write(b"x" * 4096)
                space.f_bavail -= 1
                self.assertIn("grew", watch.poll()[1])
                measure.assert_called_once_with(self.save, float("inf"), fingerprint=False, digest=True)

                measure.reset_mock()
                clock.return_value += saves.PRESSURE_SCAN_INTERVAL + 1
                self.assertEqual(watch.poll(), (False, None))
                measure.assert_not_called()
                clock.return_value += saves.LARGE_SAVE_SCAN_INTERVAL
                self.assertTrue(watch.poll()[0])
                self.assertEqual(measure.call_count, 1, "the periodic scan must skip file records")
                self.write("slot", b"replaced")
                self.assertTrue(watch.poll(final=True)[0], "pause and exit bypass the scan interval")

    def test_live_cache_scan_stops_once_the_entry_count_proves_growth(self):
        self.write("level1")
        initial = saves.cache_usage(self.save)
        for level in range(2, 8):
            self.write(f"level{level}")
        usage = saves.cache_usage(self.save, initial.entries)
        self.assertEqual(usage.entries, initial.entries + 1)
        with mock.patch.object(saves, "below_reserve", return_value=True):
            self.assertIn("shader cache grew", saves.growth_over_reserve(self.save, usage, initial, "shader cache"))

    def test_cache_usage_and_reserve_cover_multiple_roots_together(self):
        mesa = Path(self.top, "_shared", "game", "mesa")
        mesa.mkdir(parents=True)
        (mesa / "program").write_bytes(b"s" * 65536)
        self.write("xdg/file", b"")
        roots = (mesa, Path(self.save, "xdg"))
        initial = saves.cache_usage(roots)
        self.assertEqual((initial.entries, initial.bytes), (2, 65536))
        self.assertIsNone(saves.cache_over(mesa, 100 << 10, max_files=2))
        self.write("xdg/file", b"x" * 128000)
        self.assertIn("more than", saves.cache_over(Path(self.save, "xdg"), 100 << 10, label="XDG cache"))
        self.write("xdg/another")
        self.write("xdg/last")
        self.assertIn("over 2 files", saves.cache_over(Path(self.save, "xdg"), 1 << 20, max_files=2, label="XDG cache"))
        usage = saves.cache_usage(roots, initial.entries)
        self.assertEqual(usage.entries, initial.entries + 1)
        with mock.patch.object(saves, "below_reserve", return_value=True):
            self.assertIn("grew", saves.growth_over_reserve(self.save, usage, initial, "shader cache"))

    def test_downloaded_data_entry_limit_and_low_space_only_after_growth(self):
        self.write("levels", b"")
        self.write("dlc/receipt", b"paid")
        initial = saves.data_usage(self.save)
        self.assertEqual((initial.bytes, initial.entries, initial.has_data), (4, 3, True))
        with mock.patch("os.statvfs", return_value=mock.Mock(f_bavail=0, f_frsize=4096)) as space:
            self.assertIsNone(saves.data_over(self.save, initial, initial))
            space.assert_not_called()
            self.write("dlc/receipt", b"paid-more")
            self.assertIn("grew", saves.data_over(self.save, saves.data_usage(self.save), initial))
        with mock.patch.object(saves, "DATA_FILES_CAP", 1):
            usage = saves.data_usage(self.save)
            self.assertIn("files and directories", saves.data_over(self.save, usage, initial))
        large = saves.DataUsage(bytes=20 << 30, entries=3, allocated=20 << 30, unreadable=False)
        with mock.patch.object(saves, "_free_bytes", return_value=saves.DISK_RESERVE):
            self.assertIsNone(saves.data_over(self.save, large, initial))
        os.chmod(os.path.join(self.save, "dlc"), 0o300)
        self.addCleanup(os.chmod, os.path.join(self.save, "dlc"), 0o700)
        usage = saves.data_usage(self.save)
        self.assertTrue(usage.has_data)
        self.assertIn("unreadable", saves.data_over(self.save, usage, initial))
        self.assertEqual(self.synced, [])

    def test_unreadable_directories_caught_by_quota_checks(self):
        for mode in (0o000, 0o400, 0o200):
            with self.subTest(mode=oct(mode)):
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                save_dir = os.path.join(tmp.name, "save")
                hidden = os.path.join(save_dir, "hidden")
                os.makedirs(hidden)
                with open(os.path.join(hidden, "secret.bin"), "wb") as f:
                    f.write(b"x" * 1024)
                w = saves.SaveWatch(save_dir)
                os.chmod(hidden, mode)
                self.addCleanup(os.chmod, hidden, 0o700)
                self.assertEqual(saves.scan(save_dir, max_files=10), (0, 11, None))
                self.assertEqual(saves._scan(save_dir, max_files=10), (0, 1, None, True))
                self.assertEqual(saves.cache_over(save_dir, 1 << 20, max_files=10),
                                 "its shader cache contains an unreadable directory or file")
                self.assertIsNone(w.poll()[1])
                self.assertEqual(stat.S_IMODE(os.stat(hidden).st_mode) & 0o700, 0o700)

        root_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(root_tmp.cleanup)
        save_root = os.path.join(root_tmp.name, "save")
        os.makedirs(save_root)
        w = saves.SaveWatch(save_root)
        os.chmod(save_root, 0o000)
        self.addCleanup(os.chmod, save_root, 0o700)
        self.assertEqual(saves.scan(save_root, max_files=10), (0, 11, None))
        self.assertEqual(saves._scan(save_root, max_files=10), (0, 0, None, True))
        self.assertEqual(saves.cache_over(save_root, 1 << 20, max_files=10),
                         "its shader cache contains an unreadable directory or file")
        self.assertIsNone(w.poll()[1])

    def test_chmod_dirs_nofollow_restores_nested_and_skips_symlinks(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        outside = os.path.join(tmp.name, "outside")
        os.makedirs(outside)
        os.chmod(outside, 0o000)
        self.addCleanup(os.chmod, outside, 0o700)

        root = os.path.join(tmp.name, "save")
        a = os.path.join(root, "a")
        b = os.path.join(a, "b")
        c = os.path.join(b, "c")
        os.makedirs(c)
        with open(os.path.join(c, "file.bin"), "wb") as f:
            f.write(b"ok")
        os.symlink(outside, os.path.join(root, "link_out"))
        os.symlink(outside, os.path.join(a, "link_nested"))

        self.addCleanup(saves.chmod_dirs_nofollow, root)
        os.chmod(c, 0o000)
        os.chmod(b, 0o200)
        os.chmod(a, 0o400)
        os.chmod(root, 0o000)

        saves.chmod_dirs_nofollow(root)

        for d in (root, a, b, c):
            self.assertEqual(stat.S_IMODE(os.stat(d).st_mode) & 0o700, 0o700, d)
        self.assertEqual(os.listdir(c), ["file.bin"])
        self.assertEqual(stat.S_IMODE(os.stat(outside).st_mode), 0o000)

    def test_symlink_root_and_trailing_slash_rejected(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        outside = os.path.join(tmp.name, "outside")
        os.makedirs(outside)
        os.chmod(outside, 0o000)
        self.addCleanup(os.chmod, outside, 0o700)

        link = os.path.join(tmp.name, "save_link")
        os.symlink(outside, link)
        for target in (link, link + os.sep):
            with self.subTest(target=target):
                saves.chmod_dirs_nofollow(target)
                self.assertEqual(stat.S_IMODE(os.stat(outside).st_mode), 0o000)
                self.assertEqual(saves._scan(target, max_files=10), (0, 0, None, True))
                self.assertEqual(saves.scan(target, max_files=10), (0, 11, None))

    def test_wide_sibling_tree_under_tight_rlimit_nofile(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = os.path.join(tmp.name, "wide")
        os.makedirs(root)
        self.addCleanup(saves.chmod_dirs_nofollow, root)
        for i in range(150):
            d = os.path.join(root, f"d{i:03d}")
            os.makedirs(d)
            os.chmod(d, 0o000)

        code = (
            "import os, resource, stat, sys\n"
            "from runner import saves\n"
            "root = sys.argv[1]\n"
            "soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)\n"
            "resource.setrlimit(resource.RLIMIT_NOFILE, (min(100, hard), hard))\n"
            "before_fds = len(os.listdir('/proc/self/fd'))\n"
            "saves.chmod_dirs_nofollow(root)\n"
            "after_chmod_fds = len(os.listdir('/proc/self/fd'))\n"
            "assert after_chmod_fds <= before_fds + 1, (before_fds, after_chmod_fds)\n"
            "for i in range(150):\n"
            "    mode = stat.S_IMODE(os.stat(os.path.join(root, f'd{i:03d}')).st_mode)\n"
            "    assert (mode & 0o700) == 0o700, (i, oct(mode))\n"
            "total, files, fp, unreadable = saves._scan(root, max_files=1000)\n"
            "assert not unreadable and files == 0 and fp == (), (total, files, fp, unreadable)\n"
            "after_scan_fds = len(os.listdir('/proc/self/fd'))\n"
            "assert after_scan_fds <= before_fds + 1, (before_fds, after_scan_fds)\n"
        )
        env = os.environ.copy()
        env["PYTHONPATH"] = CONSOLE
        r = subprocess.run([sys.executable, "-c", code, root], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)

    def test_0500_dir_restored_and_preexisting_unreadable_savewatch_safe(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = os.path.join(tmp.name, "save")
        ro_dir = os.path.join(root, "ro")
        os.makedirs(ro_dir)
        secret = os.path.join(ro_dir, "data.bin")
        with open(secret, "wb") as f:
            f.write(b"abc")
        self.addCleanup(saves.chmod_dirs_nofollow, root)
        os.chmod(ro_dir, 0o500)
        saves.chmod_dirs_nofollow(root)
        self.assertEqual(stat.S_IMODE(os.stat(ro_dir).st_mode) & 0o700, 0o700)
        os.unlink(secret)

        locked = os.path.join(root, "locked")
        os.makedirs(locked)
        os.chmod(locked, 0o000)
        w = saves.SaveWatch(root)
        self.assertIsNotNone(w.reported)
        self.assertEqual(w.poll(), (False, None))
        self.assertEqual(stat.S_IMODE(os.stat(locked).st_mode), 0o700)
        self.assertEqual(w.sync(), (0, 0))


class SaveProgress(unittest.TestCase):
    def setUp(self):
        self.top = tempfile.TemporaryDirectory()
        self.addCleanup(self.top.cleanup)
        self.save = os.path.join(self.top.name, "save")
        os.mkdir(self.save)

    def write(self, name="slot.bin", data=b"one"):
        path = os.path.join(self.save, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as stream:
            stream.write(data)
        return path

    def settled(self, watch):
        watch.poll()
        self.assertEqual(watch.poll(), (True, None))

    def test_first_write_syncs_the_namespaced_save_directories(self):
        root = self.save
        self.save = os.path.join(root, "profile", "github", "studio", "game")
        os.makedirs(self.save)
        watch = saves.SaveWatch(self.save, sync_root=root)
        self.write()
        self.settled(watch)
        with mock.patch.object(saves, "fsync_dir", wraps=saves.fsync_dir) as sync:
            watch.sync()
            self.assertEqual([os.path.relpath(call.args[0], root) for call in sync.call_args_list],
                             ["profile/github/studio", "profile/github", "profile", "."])

    def test_atomic_replacement_with_same_size_and_mtime_is_synced(self):
        path = self.write()
        prior = os.stat(path)
        watch = saves.SaveWatch(self.save)
        replacement = os.path.join(self.top.name, "replacement")
        with open(replacement, "wb") as stream:
            stream.write(b"two")
        os.utime(replacement, ns=(prior.st_atime_ns, prior.st_mtime_ns))
        os.replace(replacement, path)
        self.settled(watch)
        with mock.patch.object(saves, "_fsync", return_value=True):
            self.assertEqual(watch.sync()[0], 1)
        self.assertEqual(watch.sync_progress()["current"]["event"], "end")

    def test_in_progress_sync_remains_observable_without_waiting(self):
        watch = saves.SaveWatch(self.save)
        self.write()
        self.settled(watch)
        entered, release = threading.Event(), threading.Event()
        errors, records = [], []

        def blocked(_fd):
            if not entered.is_set():
                entered.set()
                release.wait()
            return True

        def sync():
            try:
                watch.sync(observer=records.append)
            except Exception as error:
                errors.append(error)

        with mock.patch.object(saves, "_fsync", side_effect=blocked):
            thread = threading.Thread(target=sync, daemon=True)
            thread.start()
            try:
                self.assertTrue(entered.wait(1.0))
                progress = watch.sync_progress()
                current = progress["current"]
                self.assertEqual((current["phase"], current["event"]), ("file_sync", "start"))
                self.assertEqual(current["path"], "slot.bin")
                self.assertGreater(current["thread_id"], 0)
                self.assertEqual(watch.poll(), (False, None))
            finally:
                release.set()
                thread.join(1.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(watch.sync_progress()["current"]["event"], "end")
        start = next(record for record in records if record["phase"] == "file_sync")
        end = next(record for record in records
                   if record["phase"] == "file_sync" and record["event"] == "end")
        self.assertEqual(start["operation_id"], end["operation_id"])
        self.assertGreaterEqual(end["monotonic_ns"], start["monotonic_ns"])

    def test_error_preserves_unsynced_snapshot_and_retry_identity(self):
        watch = saves.SaveWatch(self.save)
        self.write()
        self.settled(watch)
        prior = watch.synced
        with mock.patch.object(saves, "_fsync", side_effect=[OSError(errno.EIO, "fault"), True, True]):
            with self.assertRaises(OSError):
                watch.sync()
        self.assertEqual(watch.synced, prior)
        failed = watch.sync_progress()["current"]
        self.assertEqual((failed["event"], failed["errno"]), ("error", errno.EIO))
        with mock.patch.object(saves, "_fsync", return_value=True):
            self.assertEqual(watch.sync()[0], 1)
        current = watch.sync_progress()["current"]
        self.assertGreater(current["sync_id"], failed["sync_id"])
        self.assertEqual(current["event"], "end")

    def test_diagnostic_bounds_and_observer_failure_preserve_sync(self):
        watch = saves.SaveWatch(self.save)
        directory = "a" * 200 + "/" + "b" * 100
        for index in range(80):
            self.write(f"{directory}/item{index:03}")
        self.settled(watch)
        observer = mock.Mock(side_effect=RuntimeError("lost diagnostics"))
        with mock.patch.object(saves, "_fsync", return_value=True):
            self.assertEqual(watch.sync(observer=observer)[0], 80)
        progress = watch.sync_progress()
        self.assertLessEqual(observer.call_count, saves.SYNC_EVENT_LIMIT)
        self.assertLessEqual(len(progress["recent"]), saves.SYNC_HISTORY_LIMIT)
        self.assertGreater(progress["history_dropped"], 0)
        self.assertGreater(progress["event_dropped"], 0)
        self.assertEqual(progress["observer_failed"], observer.call_count)
        self.assertTrue(any(record["path_truncated"] for record in progress["recent"]))
        self.assertTrue(all(len(record["path"]) <= saves.SYNC_PATH_LIMIT for record in progress["recent"]))
        self.assertEqual(progress["current"]["event"], "end")

    def test_missing_save_root_is_a_visible_sync_failure(self):
        watch = saves.SaveWatch(self.save)
        self.write()
        self.settled(watch)
        os.rename(self.save, self.save + "-removed")
        with self.assertRaises(OSError) as error:
            watch.sync()
        self.assertEqual(error.exception.errno, errno.ENOENT)
        self.assertEqual(watch.sync_progress()["current"]["errno"], errno.ENOENT)


class Command(unittest.TestCase):
    def jail(self, **kw):
        m = manifest.Manifest({"exec": ["bin/game", "--level", "1"], "env": {"GAME_X": "y"},
                               "save": {"max_bytes": 4096}})
        env = {"WAYLAND_DISPLAY": "wayland-9", "XDG_RUNTIME_DIR": "/nonexistent", "SDL_AUDIODRIVER": "dummy",
               "LIBGL_ALWAYS_SOFTWARE": "1", "LD_PRELOAD": "/evil.so", "HOME": "/home/x", "SECRET": "s"}
        return jail.Jail("/games/x", "/saves/x", m, environ=env,
                         dri=["/dev/dri/card1", "/dev/dri/renderD128"], shim="/opt/shim.so", **kw)

    def test_proxy_policy_uses_native_scale_only_when_requested(self):
        self.assertIn("--hide-scale", self.jail().proxy_flags())
        m = manifest.Manifest({"exec": ["bin/game"], "native_scale": True})
        self.assertNotIn("--hide-scale", jail.Jail("/games/x", "/saves/x", m).proxy_flags())
        # Performance-mode height capping always implies --hide-scale so HiDPI games don't overscale.
        capped_flags = jail.Jail("/games/x", "/saves/x", m, cap_height=720).proxy_flags()
        self.assertIn("--hide-scale", capped_flags)
        self.assertIn("--cap-height", capped_flags)

    def test_env(self):
        e = self.jail(fullscreen=True).env()
        self.assertEqual(e["HOME"], "/save")
        self.assertNotIn("LD_PRELOAD", e)
        self.assertEqual(e["LD_LIBRARY_PATH"], "/app/lib")
        self.assertNotIn("COUCHMIX_SAVE_MAX", e)
        self.assertEqual((e["SDL_AUDIODRIVER"], e["LIBGL_ALWAYS_SOFTWARE"], e["GAME_X"]), ("dummy", "1", "y"))
        self.assertNotIn("SECRET", e)
        self.assertNotIn("WAYLAND_DISPLAY", e)  # its socket doesn't exist here
        self.assertNotIn("COUCHMIX_HIDE_SHADER_CACHE", e)
        self.assertNotIn("MESA_SHADER_CACHE_DIR", e)  # no cache given: Mesa's is in /tmp, with XDG_CACHE_HOME
        self.assertEqual(e["XDG_CACHE_HOME"], "/tmp/.cache")

    def test_shader_cache(self):
        j = self.jail(cache_dir="/caches/x")
        e = j.env()
        self.assertEqual((e["MESA_SHADER_CACHE_DIR"], e["MESA_SHADER_CACHE_MAX_SIZE"]), ("/var/cache/mesa", "112M"))
        self.assertEqual(e["XDG_CACHE_HOME"], "/var/cache/xdg")
        s = " ".join(j.argv(10, 11, 12, 13))
        self.assertIn("--bind /caches/x/mesa /var/cache/mesa", s)
        self.assertIn("--bind /caches/x/xdg /var/cache/xdg", s)
        no_cache = " ".join(self.jail().argv(10, 11, 12, 13))
        self.assertNotIn("/var/cache/mesa", no_cache)
        self.assertNotIn("/var/cache/xdg", no_cache)

    def test_separate_cache_roots_bind_mesa_shaders_and_xdg(self):
        with tempfile.TemporaryDirectory() as d:
            shared, private = Path(d, "_shared"), Path(d, "player")
            j = self.jail(cache_dir=private, shared_cache_dir=shared)
            j.prepare_cache_dirs()
            mesa, shaders, xdg = shared / "mesa", shared / "shaders", private / "xdg"
            self.assertEqual(set(shared.iterdir()), {mesa, shaders})
            self.assertEqual(list(private.iterdir()), [xdg])
            (mesa / "program").write_bytes(b"shader")
            (shaders / "pipeline.cache").write_bytes(b"vk")
            (xdg / "app.cache").write_bytes(b"xdg")
            j.prepare_cache_dirs()
            self.assertEqual((mesa / "program").read_bytes(), b"shader")
            self.assertEqual((shaders / "pipeline.cache").read_bytes(), b"vk")
            self.assertEqual((xdg / "app.cache").read_bytes(), b"xdg")
            e = j.env()
            self.assertEqual(e["COUCHMIX_SHADER_CACHE_DIR"], "/var/cache/shaders")
            cmd = " ".join(j.argv(10, 11, 12, 13))
            self.assertIn(f"--bind {mesa} /var/cache/mesa", cmd)
            self.assertIn(f"--bind {shaders} /var/cache/shaders", cmd)
            self.assertIn(f"--bind {xdg} /var/cache/xdg", cmd)

    def test_shared_cache_without_profile_cache_mounts_mesa_and_shaders(self):
        with tempfile.TemporaryDirectory() as d:
            shared = Path(d, "_shared")
            j = self.jail(shared_cache_dir=shared)
            j.prepare_cache_dirs()
            mesa, shaders = shared / "mesa", shared / "shaders"
            self.assertEqual(j.mesa_cache_dir, str(mesa))
            self.assertEqual(j.shader_cache_dir, str(shaders))
            self.assertIsNone(j.xdg_cache_dir)
            self.assertEqual(j.cache_dirs, (str(mesa), str(shaders)))
            self.assertEqual(set(shared.iterdir()), {mesa, shaders})
            e = j.env()
            self.assertEqual((e["MESA_SHADER_CACHE_DIR"], e["MESA_SHADER_CACHE_MAX_SIZE"]), ("/var/cache/mesa", "112M"))
            self.assertEqual(e["COUCHMIX_SHADER_CACHE_DIR"], "/var/cache/shaders")
            self.assertEqual(e["XDG_CACHE_HOME"], "/tmp/.cache")
            cmd = " ".join(j.argv(10, 11, 12, 13))
            self.assertIn(f"--bind {mesa} /var/cache/mesa", cmd)
            self.assertIn(f"--bind {shaders} /var/cache/shaders", cmd)
            self.assertNotIn("/var/cache/xdg", cmd)

    def test_prepare_cache_dirs_rejects_symlinks_and_files(self):
        with tempfile.TemporaryDirectory() as d:
            outside = Path(d, "outside")
            outside.mkdir()
            shared = Path(d, "_shared")
            shared.mkdir()
            (shared / "mesa").symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "must be a directory"):
                self.jail(shared_cache_dir=shared).prepare_cache_dirs()
            (shared / "mesa").unlink()
            (shared / "mesa").write_text("file")
            with self.assertRaisesRegex(ValueError, "must be a directory"):
                self.jail(shared_cache_dir=shared).prepare_cache_dirs()

    def test_web_game_binds_shared_chromium_gpu_caches_outside_saves(self):
        with tempfile.TemporaryDirectory() as d:
            game = Path(d, "game")
            game.mkdir()
            (game / "index.html").write_text("<canvas></canvas>")
            (game / "couchmix.json").write_text(json.dumps({"games": {"w": {"entry": "index.html"}}}))
            web = manifest.load_tree(game)
            save = Path(d, "save")
            save.mkdir()
            shared = Path(d, "_shared")
            private = Path(d, "player")
            j = jail.Jail(game, save, web, cache_dir=private, shared_cache_dir=shared,
                          web_runtime="/runtimes/web/pin", dri=[])
            j.prepare_cache_dirs()
            self.assertEqual(j.web_cache_dir, str(shared / "web"))
            self.assertEqual(j.cache_dirs, (str(shared / "mesa"), str(shared / "web"), str(private / "xdg")))
            argv_list = j.argv(10, 11, 12, 13)
            argv = " ".join(argv_list)
            save_pos = argv.index(f"--bind {save} /save")
            ro_pos = argv.index("--remount-ro /")
            for name in jail.WEB_GPU_CACHE_DIRS:
                self.assertTrue((shared / "web" / name).is_dir())
                bind = f"--bind {shared / 'web' / name} /save/webdata/{name}"
                self.assertIn(bind, argv)
                self.assertGreater(argv.index(bind), save_pos)
                self.assertLess(argv.index(bind), ro_pos)

            # All-Guest multi-profile web launch (--tmpfs /save, no cache_dir) still binds shared web GPU caches.
            mp_game = Path(d, "mp-game")
            mp_game.mkdir()
            (mp_game / "index.html").write_text("<canvas></canvas>")
            (mp_game / "couchmix.json").write_text(json.dumps({
                "games": {"mp": {"entry": "index.html", "multi_profile": True, "players": 2}}
            }))
            mp_web = manifest.load_tree(mp_game)
            shared_save = Path(d, "shared-save")
            shared_save.mkdir()
            p1_save = Path(d, "p1-save")
            p1_save.mkdir()
            guest_session = {
                "version": 1, "generation": 1, "primary_profile": None,
                "players": [{"slot": 0, "kind": "guest", "id": None, "name": "Guest", "avatar": None, "avatar_index": None}],
            }
            guest = jail.Jail(mp_game, None, mp_web, shared_cache_dir=shared,
                              web_runtime="/runtimes/web/pin", shared_save_dir=shared_save,
                              player_saves={"p1": p1_save}, session=guest_session, dri=[])
            guest.session_dir = str(Path(d, "session"))
            self.assertEqual(guest.cache_dirs, (str(shared / "mesa"), str(shared / "web")))
            guest_argv = " ".join(guest.argv(10, 11, 12, 13))
            tmpfs_pos = guest_argv.index("--tmpfs /save")
            gpu_bind = f"--bind {shared / 'web' / 'GPUCache'} /save/webdata/GPUCache"
            self.assertIn(gpu_bind, guest_argv)
            self.assertGreater(guest_argv.index(gpu_bind), tmpfs_pos)
            self.assertLess(guest_argv.index(gpu_bind), guest_argv.index("--remount-ro /"))
            self.assertNotIn("/var/cache/xdg", guest_argv)

            # Symlink or regular file at save/webdata or mount target is refused before bwrap runs.
            outside = Path(d, "outside")
            outside.mkdir()
            (save / "webdata").symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "web save path"):
                j.prepare_cache_dirs()
            (save / "webdata").unlink()
            (save / "webdata").write_text("not a dir")
            with self.assertRaisesRegex(ValueError, "web save path"):
                j.prepare_cache_dirs()
            (save / "webdata").unlink()
            (save / "webdata").mkdir()
            (save / "webdata" / "GPUCache").symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "web shader cache mount path"):
                j.prepare_cache_dirs()
            (save / "webdata" / "GPUCache").unlink()
            (save / "webdata" / "GPUCache").write_text("not a dir")
            with self.assertRaisesRegex(ValueError, "web shader cache mount path"):
                j.prepare_cache_dirs()
            (save / "webdata" / "GPUCache").unlink()
            shutil.rmtree(shared / "web" / "GPUCache")
            (shared / "web" / "GPUCache").symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "web shader cache path"):
                j.prepare_cache_dirs()

            # Native games never get web GPU cache mounts.
            native = self.jail(cache_dir=private, shared_cache_dir=shared)
            self.assertIsNone(native.web_cache_dir)
            self.assertNotIn("/save/webdata/", " ".join(native.argv(10, 11, 12, 13)))

    def test_vram_budget_passthrough_and_supervisor_override(self):
        m = manifest.Manifest({"exec": ["bin/game"]})
        unset_jail = jail.Jail("/games/x", "/saves/x", m, environ={}, dri=[], shim="/opt/shim.so")
        self.assertNotIn("COUCHMIX_VRAM_BUDGET", unset_jail.env())

        forwarded_jail = jail.Jail(
            "/games/x", "/saves/x", m,
            environ={"COUCHMIX_VRAM_BUDGET": "1073741824", "UNRELATED": "x"},
            dri=[], shim="/opt/shim.so",
        )
        self.assertEqual(forwarded_jail.env()["COUCHMIX_VRAM_BUDGET"], "1073741824")
        self.assertNotIn("UNRELATED", forwarded_jail.env())
        self.assertIn("--setenv COUCHMIX_VRAM_BUDGET 1073741824", " ".join(forwarded_jail.argv(10, 11, 12, 13)))

        overridden_jail = jail.Jail(
            "/games/x", "/saves/x", m,
            environ={"COUCHMIX_VRAM_BUDGET": "1073741824"},
            extra_env={"COUCHMIX_VRAM_BUDGET": "1415577600"},
            dri=[], shim="/opt/shim.so",
        )
        self.assertEqual(overridden_jail.env()["COUCHMIX_VRAM_BUDGET"], "1415577600")

    def test_driver_environment_follows_device_profile(self):
        settings = {"V3D_DEBUG": "perf", "PAN_MESA_DEBUG": "sync", "PANFROST_DEBUG": "1",
                    "RADV_DEBUG": "info", "ANV_DEBUG": "sync", "UNRELATED": "no"}
        for board, expected in (("pi5", {"V3D_DEBUG"}), ("rock5c", {"PAN_MESA_DEBUG", "PANFROST_DEBUG"}),
                                ("x86_64", {"RADV_DEBUG", "ANV_DEBUG"})):
            with self.subTest(board=board), mock.patch.object(
                    jail.device_profile, "load_profile", return_value=jail.device_profile.profile_for(board)):
                j = jail.Jail("/games/x", "/saves/x", manifest.Manifest({"exec": ["bin/game"]}),
                              environ=settings, dri=["/dev/dri/card0", "/dev/dri/renderD128"])
                self.assertEqual(j.env().keys() & settings.keys(), expected)
                self.assertIn("--ro-bind-try /etc/vulkan /etc/vulkan", " ".join(j.argv(10, 11, 12, 13)))

    def test_argv(self):
        j = self.jail()
        a = j.argv(10, 11, 12, 13)
        self.assertEqual(a[0], "bwrap")
        for flag in ("--unshare-user", "--unshare-pid", "--unshare-net", "--unshare-ipc", "--disable-userns",
                     "--die-with-parent", "--clearenv"):
            self.assertIn(flag, a)
        s = " ".join(a)
        self.assertIn("--ro-bind /games/x /app", s)
        self.assertIn("--bind /saves/x /save", s)
        self.assertIn("--dev-bind /dev/dri/renderD128 /dev/dri/renderD128", s)
        self.assertIn("--dev-bind /dev/dri/card1 /dev/dri/card1", s)
        self.assertNotIn(jail.JAIL_SHIM, s)
        self.assertIn(f"--size {jail.TMP_BYTES} --tmpfs /tmp", s)
        self.assertIn(f"--dev /dev --perms 1777 --size {jail.SHM_BYTES} --tmpfs /dev/shm", s)
        self.assertIn(f"--size {jail.RUN_BYTES} --tmpfs /run", s)
        self.assertIn(f"--ro-bind-try /nonexistent/pulse/native /run/user/{os.getuid()}/pulse/native", s)
        self.assertNotIn("pipewire-0", s)
        self.assertNotIn("/etc/pipewire", s)
        self.assertIn("--seccomp 10 --info-fd 13", s)
        self.assertIn("--file 11 /etc/passwd --file 12 /etc/group", s)
        self.assertEqual(a[a.index("--") + 1:], ["/app/bin/game", "--level", "1"])
        self.assertNotIn("/home", s)
        # The game's environment is only what --setenv gives it.
        setenv = {a[i + 1]: a[i + 2] for i, x in enumerate(a) if x == "--setenv"}
        self.assertEqual(setenv, j.env())

    def test_web_runtime_is_private_to_web_games(self):
        with tempfile.TemporaryDirectory() as game:
            with open(os.path.join(game, "index.html"), "w") as f:
                f.write("<canvas></canvas>")
            with open(os.path.join(game, "couchmix.json"), "w") as f:
                json.dump({"games": {"test-web": {"entry": "index.html"}}}, f)
            web = manifest.load_tree(game)
            with self.assertRaisesRegex(RuntimeError, "web runtime"):
                jail.Jail(game, "/saves/x", web)
            for network in (True, False):
                j = jail.Jail(game, "/saves/x", web, network=network, web_runtime="/runtimes/web/pin",
                              shim="/opt/shim.so", extra_env={"COUCHMIX_DEV_TRACE": "1"})
                argv = j.argv(10, 11, 12, 13)
                self.assertIn("--ro-bind /runtimes/web/pin /runtime", " ".join(argv))
                self.assertIn("--unshare-net", argv)
                self.assertEqual(argv[argv.index("--") + 1:], ["/runtime/couchmix-web", "/app/index.html"])
                self.assertEqual(j.env()["LD_LIBRARY_PATH"], "/runtime/lib")
                self.assertNotIn("LD_PRELOAD", j.env())
                self.assertNotIn("COUCHMIX_DEV_TRACE", j.env())
                self.assertNotIn(jail.JAIL_SHIM, argv)
            native = jail.Jail(game, "/saves/x", manifest.Manifest({"exec": ["bin/game"]}),
                               web_runtime="/runtimes/web/pin")
            self.assertNotIn("/runtime", native.argv(10, 11, 12, 13))
            self.assertEqual(native.env()["LD_LIBRARY_PATH"], "/app/lib")

    def test_web_angle_vulkan_env_and_libvulkan_mount(self):
        with tempfile.TemporaryDirectory() as d:
            game = Path(d, "game")
            rt = Path(d, "runtime")
            game.mkdir()
            (game / "index.html").write_text("<canvas></canvas>")
            (game / "couchmix.json").write_text(json.dumps({"games": {"w": {"entry": "index.html"}}}))
            rt.mkdir()
            (rt / "electron").write_bytes(b"")
            (rt / "couchmix-web").write_text("#!/bin/sh\n")
            fake_vk = Path(d, "libvulkan.so.1.4.309")
            fake_vk.write_bytes(b"vk-loader")
            web = manifest.load_tree(game)
            native = manifest.Manifest({"exec": ["bin/game"]})

            with mock.patch.object(jail, "find_libvulkan", return_value=str(fake_vk)):
                # Default (unset) keeps single --ro-bind and omits COUCHMIX_WEB_ANGLE.
                j_default = jail.Jail(game, "/saves/x", web, web_runtime=rt, environ={}, dri=[])
                self.assertNotIn("COUCHMIX_WEB_ANGLE", j_default.env())
                self.assertIn(f"--ro-bind {rt} /runtime", " ".join(j_default.argv(10, 11, 12, 13)))

                # Invalid values are ignored.
                j_bad = jail.Jail(game, "/saves/x", web, web_runtime=rt,
                                  environ={"COUCHMIX_WEB_ANGLE": "bogus"}, dri=[])
                self.assertNotIn("COUCHMIX_WEB_ANGLE", j_bad.env())

                # Native games never inherit COUCHMIX_WEB_ANGLE.
                j_native = jail.Jail(game, "/saves/x", native,
                                     environ={"COUCHMIX_WEB_ANGLE": "vulkan"}, dri=[])
                self.assertNotIn("COUCHMIX_WEB_ANGLE", j_native.env())

                # Vulkan web backend forwards COUCHMIX_WEB_ANGLE=vulkan and mounts host libvulkan.so.1.
                j_vk = jail.Jail(game, "/saves/x", web, web_runtime=rt,
                                 environ={"COUCHMIX_WEB_ANGLE": "vulkan"}, dri=[])
                self.assertEqual(j_vk.env()["COUCHMIX_WEB_ANGLE"], "vulkan")
                argv = " ".join(j_vk.argv(10, 11, 12, 13))
                self.assertIn("--dir /runtime", argv)
                self.assertIn(f"--ro-bind {rt / 'couchmix-web'} /runtime/couchmix-web", argv)
                self.assertIn(f"--ro-bind {rt / 'electron'} /runtime/electron", argv)
                self.assertIn(f"--ro-bind {fake_vk} /runtime/libvulkan.so.1", argv)

            # Without a host Vulkan loader (and none in runtime), fall back cleanly to default.
            with mock.patch.object(jail, "find_libvulkan", return_value=None):
                j_novk = jail.Jail(game, "/saves/x", web, web_runtime=rt,
                                   environ={"COUCHMIX_WEB_ANGLE": "vulkan"}, dri=[])
                self.assertNotIn("COUCHMIX_WEB_ANGLE", j_novk.env())
                self.assertIn(f"--ro-bind {rt} /runtime", " ".join(j_novk.argv(10, 11, 12, 13)))

    def test_tracer_is_loaded_only_for_a_requested_dev_trace(self):
        with tempfile.NamedTemporaryFile(suffix=".so") as custom:
            manifest_ = manifest.Manifest({"exec": ["play"]})
            env = {"COUCHMIX_SHIM": custom.name}
            with mock.patch.object(jail, "SHIM_PLACES", ()):
                plain = jail.Jail("/game", "/save", manifest_, environ=env, extra_env={"LD_PRELOAD": "/old.so"}, dri=[])
                self.assertIsNone(plain.shim)
                self.assertNotIn("LD_PRELOAD", plain.env())
                self.assertNotIn(jail.JAIL_SHIM, plain.argv(10, 11, 12, 13))
                traced = jail.Jail("/game", "/save", manifest_, environ=env, extra_env={"COUCHMIX_DEV_TRACE": "1"}, dri=[])
                self.assertEqual(traced.shim, custom.name)
                self.assertEqual(traced.env()["LD_PRELOAD"], jail.JAIL_SHIM)
                self.assertIn(f"--ro-bind {custom.name} {jail.JAIL_SHIM}", " ".join(traced.argv(10, 11, 12, 13)))
                missing = jail.Jail("/game", "/save", manifest_, environ={}, extra_env={"COUCHMIX_DEV_TRACE": "1"}, dri=[])
                with self.assertRaisesRegex(RuntimeError, "couchmix-shim.so"):
                    missing.build()

                manifest_.static_elf = True
                static = jail.Jail("/game", "/save", manifest_, environ=env,
                                   extra_env={"COUCHMIX_DEV_TRACE": "1"}, dri=[])
                self.assertIsNone(static.shim)
                self.assertNotIn("LD_PRELOAD", static.env())
                self.assertNotIn("COUCHMIX_DEV_TRACE", static.env())
                self.assertNotIn(jail.JAIL_SHIM, static.argv(10, 11, 12, 13))

    def test_exit_reason(self):
        self.assertEqual(jail.exit_reason(0), (None, 0))
        self.assertEqual(jail.exit_reason(3), (None, 3))
        self.assertEqual(jail.exit_reason(139), (11, None))
        self.assertEqual(jail.exit_reason(-9), (9, None))

    def test_network_preference_and_shared_downloads(self):
        self.assertFalse(self.jail().network)
        self.assertTrue(self.jail(network=True).network)
        online = manifest.Manifest({"exec": ["play"], "internet": True})
        self.assertTrue(jail.Jail("/games/x", None, online).network)
        self.assertFalse(jail.Jail("/games/x", None, online, network=False).network)
        offline = self.jail(network=False, data_dir="/games-data/x")
        self.assertIn("--bind /games-data/x /data", " ".join(offline.argv(10, 11, 12, 13)))
        self.assertEqual(offline.env()["COUCHMIX_DATA_DIR"], "/data")
        self.assertNotIn("COUCHMIX_DATA_MAX", offline.env())

    def test_private_network_namespace(self):
        args = self.jail().argv(10, 11, 12, 13)
        self.assertIn("--unshare-net", args)
        self.assertIn("--disable-userns", args)

    def test_bwraps_info_from_two_threads(self):
        """bwrap's info fd read by two threads at once (the supervisor's
        find_game and anything else that asks game_pid): each gets the pid,
        though bwrap's JSON comes in pieces, and the fd is closed once."""
        import threading
        import time
        j = self.jail()
        j.info_r, w = os.pipe()
        got = []
        readers = [threading.Thread(target=lambda: got.append(j.read_info(5.0))) for _ in range(2)]
        for t in readers:
            t.start()
        os.write(w, b'{\n    "child-pid": 4')
        time.sleep(0.2)
        os.write(w, b'242\n}\n')
        for t in readers:
            t.join(10)
        self.assertEqual(got, [4242, 4242])
        self.assertIsNone(j.info_r)
        self.assertEqual(j.read_info(0.1), 4242)
        os.close(w)

    def test_bwraps_info_slow_then_said(self):
        """A read that times out before bwrap says keeps what it had and the
        fd: a later one gets the pid. One whose bwrap closed the fd without
        a word gets None, and the fd is closed."""
        j = self.jail()
        j.info_r, w = os.pipe()
        os.write(w, b'{"child-pid": ')
        self.assertIsNone(j.read_info(0.1))
        self.assertIsNotNone(j.info_r)
        os.write(w, b'77}')
        self.assertEqual(j.read_info(1.0), 77)
        os.close(w)
        j = self.jail()
        j.info_r, w = os.pipe()
        os.close(w)
        self.assertIsNone(j.read_info(1.0))
        self.assertIsNone(j.info_r)
        j.release()

    def test_the_runner_ends_as_the_game_did(self):
        """A game killed by SIGKILL (the OOM killer) or SIGTERM kills the
        runner with the same signal; an exit code comes back as it was.
        Not SIGSEGV: the Mac files a crash report for every one."""
        for rc, want in ((-9, -9), (137, -9), (143, -15), (-15, -15), (3, 3), (0, 0)):
            r = subprocess.run([sys.executable, "-c", f"import sys; from runner.tests import harness; sys.exit(harness.exit_like({rc}))"],
                               cwd=CONSOLE, capture_output=True, text=True)
            self.assertEqual(r.returncode, want, (rc, r.stderr))


def _bwrap_runs():
    """Whether bwrap can make the jail's namespaces here (and seccomp is
    there to build its filter): enough for a shell script as the game."""
    if not shutil.which("bwrap") or jail.seccomp is None:
        return False
    r = subprocess.run(["bwrap", "--unshare-user", "--unshare-pid", "--unshare-net", "--ro-bind", "/", "/",
                        "--proc", "/proc", "--dev", "/dev", "true"], capture_output=True)
    return r.returncode == 0


class DirectoryHarness(unittest.TestCase):
    @unittest.skipUnless(_bwrap_runs(), "needs bwrap with user namespaces and seccomp")
    def test_live_session_mounts_including_all_guests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game, avatars = root / "game", root / "avatars"
            game.mkdir()
            avatars.mkdir()
            (avatars / "fox.png").write_bytes(b"fox")
            script = game / "play"
            script.write_text("""#!/usr/bin/python3
import json, os
from pathlib import Path
session = Path(os.environ["COUCHMIX_SESSION_FILE"])
avatar = Path("/run/couchmix/avatars/fox.png")
assert avatar.read_bytes() == b"fox"
for path in (session, avatar):
    try:
        path.write_text("invalid")
    except OSError:
        pass
    else:
        raise AssertionError("writable asset")
with session.open() as initial:
    print("ready", flush=True)
    input()
    assert json.load(initial)["generation"] == 1
data = json.loads(session.read_text())
assert data["generation"] == 2
assert os.environ["HOME"] == os.environ["COUCHMIX_SAVE_DIR"] == "/save"
assert os.environ["COUCHMIX_SHARED_SAVE_DIR"] == "/shared"
Path("/save/webdata").mkdir(exist_ok=True)
Path("/save/webdata/prefs").write_text("lap")
assert Path("/saves/leo/webdata/prefs").exists() == (data["primary_profile"] == "leo")
assert not Path("/saves/other/webdata").exists()
Path("/saves/other/score").touch()
Path("/shared/results").touch()
""")
            script.chmod(0o755)
            entry = {"exec": ["play"], "players": 2, "multi_profile": True}
            (game / "couchmix.json").write_text(json.dumps({"games": {"race": entry}}))
            player_saves = {"leo": root / "leo", "other": root / "other"}
            shared = root / "_shared"
            for primary in (None, "leo"):
                with self.subTest(primary=primary):
                    session = {"primary_profile": primary, "generation": 1}
                    j = jail.Jail(game, player_saves.get(primary), manifest.load_tree(game),
                                  environ={"XDG_RUNTIME_DIR": tmp}, dri=[], avatars_dir=avatars,
                                  session=session, player_saves=player_saves, shared_save_dir=shared)
                    try:
                        argv, fds = j.build()
                        session_dir = Path(j.session_dir)
                        self.assertEqual(stat.S_IMODE(session_dir.stat().st_mode), 0o700)
                        with subprocess.Popen(argv, pass_fds=fds, text=True, stdin=subprocess.PIPE,
                                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                            j.close()
                            try:
                                self.assertTrue(select.select([proc.stdout], [], [], 10)[0])
                                ready = proc.stdout.readline()
                                j.write_session({**session, "generation": 2})
                                _, error = proc.communicate("go\n", timeout=10)
                                self.assertEqual(proc.returncode, 0, error)
                                self.assertEqual(ready.strip(), "ready")
                            finally:
                                if proc.poll() is None:
                                    proc.kill()
                    finally:
                        j.release()
                    self.assertFalse(session_dir.exists())
                    self.assertTrue((shared / "results").exists())
                    self.assertTrue((player_saves["other"] / "score").exists())
                    self.assertEqual((player_saves["leo"] / "webdata/prefs").exists(), bool(primary))

    @unittest.skipUnless(_bwrap_runs(), "needs bwrap with user namespaces and seccomp")
    def test_a_guests_saves_last_until_the_game_ends(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp, "game")
            game.mkdir()
            script = game / "play"
            script.write_text("""#!/usr/bin/python3
import os, pwd
from pathlib import Path
home = Path.home()
assert str(home) == os.environ["COUCHMIX_SAVE_DIR"] == pwd.getpwuid(os.getuid()).pw_dir == "/save"
assert not any(home.iterdir()), "left by the last Guest"
(home / "progress").write_text("level 2")
size = os.statvfs(home)
assert size.f_blocks * size.f_frsize == 64 << 20
""")
            script.chmod(0o755)
            (game / "couchmix.json").write_text(json.dumps({"games": {"solo": {"exec": ["play"]}}}))
            for _ in range(2):
                j = jail.Jail(game, None, manifest.load_tree(game), environ={"XDG_RUNTIME_DIR": tmp}, dri=[])
                try:
                    argv, fds = j.build()
                    ran = subprocess.run(argv, pass_fds=fds, text=True, capture_output=True, timeout=10)
                    self.assertEqual(ran.returncode, 0, ran.stderr)
                finally:
                    j.close()
                    j.release()

    @unittest.skipUnless(_bwrap_runs(), "needs bwrap with user namespaces and seccomp")
    def test_hardware_snapshot_mounted_read_only_in_sandbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "game"
            save = root / "save"
            game.mkdir()
            save.mkdir()
            script = game / "play"
            script.write_text("""#!/usr/bin/python3
import json, os, stat
from pathlib import Path

hw_path = Path(os.environ["COUCHMIX_HARDWARE_FILE"])
assert str(hw_path) == "/run/couchmix/hardware.json", str(hw_path)
assert stat.S_IMODE(hw_path.stat().st_mode) == 0o444
data = json.loads(hw_path.read_text(encoding="utf-8"))
assert data["version"] == 1
assert data["gpu_tier"] == 3 and data["cpu_tier"] == 2
assert data["memory"] == {"total_mb": 8192, "game_max_mb": 7680, "vram_budget_mb": 3840}
assert "unified" not in data["memory"]
assert data["form_factor"] == "handheld"
assert data["mode"] == "default"
assert os.environ["COUCHMIX_GPU_TIER"] == "3"
assert os.environ["COUCHMIX_CPU_TIER"] == "2"
assert os.environ["COUCHMIX_HARDWARE_MODE"] == "default"

for action in (lambda: hw_path.write_text("tamper"), lambda: hw_path.unlink()):
    try:
        action()
    except OSError:
        pass
    else:
        raise AssertionError("hardware.json must be read-only and immutable")
""")
            script.chmod(0o755)
            (game / "couchmix.json").write_text(json.dumps({"games": {"probe": {"exec": ["play"]}}}))
            snap = {
                "version": 1,
                "gpu_tier": 3,
                "cpu_tier": 2,
                "memory": {"total_mb": 8192, "game_max_mb": 7680, "vram_budget_mb": 3840},
                "cpu": {"arch": "arm64", "cores": 8},
                "graphics": {"preferred": "vulkan", "apis": {"gles": "3.2", "vulkan": "1.4"}, "max_texture_size": 16384},
                "form_factor": "handheld",
                "mode": "default",
            }
            j = jail.Jail(
                game,
                root / "save",
                manifest.load_tree(game),
                environ={"XDG_RUNTIME_DIR": tmp},
                extra_env={
                    "COUCHMIX_HARDWARE_FILE": "/tmp/forged.json",
                    "COUCHMIX_GPU_TIER": "3",
                    "COUCHMIX_CPU_TIER": "2",
                    "COUCHMIX_HARDWARE_MODE": "default",
                },
                dri=[],
                hardware_snapshot=snap,
            )
            try:
                argv, fds = j.build()
                result = subprocess.run(argv, pass_fds=fds, text=True, capture_output=True, timeout=10)
                j.close()
                self.assertEqual(result.returncode, 0, result.stderr)
            finally:
                j.release()

    @unittest.skipUnless(_bwrap_runs(), "needs bwrap with user namespaces and seccomp")
    def test_launch_script_in_the_game_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = os.path.join(tmp, "play")
            with open(script, "w") as stream:
                stream.write('#!/bin/sh\nset -e\ntest -z "${LD_PRELOAD+x}"\n[ ! -e /run/couchmix/couchmix-shim.so ]\nprintf "%s %s\\n" "$PWD" "$1"\n'
                             'echo played > "$COUCHMIX_SAVE_DIR/slot"\n'
                             'echo downloaded > "$COUCHMIX_DATA_DIR/asset"\nexit 3\n')
            os.chmod(script, 0o755)
            with open(os.path.join(tmp, "couchmix.json"), "w") as stream:
                json.dump({"games": {"play": {"exec": ["play", "two words"]}}}, stream)
            with tempfile.TemporaryDirectory() as save:
                result = subprocess.run([sys.executable, "-m", "runner.tests.harness", tmp, "--save-dir", save],
                                        cwd=CONSOLE, env={"PATH": os.defpath},
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertEqual(result.stdout.strip(), "/app two words")
                with open(os.path.join(save, "slot")) as slot:
                    self.assertEqual(slot.read().strip(), "played")

    @unittest.skipUnless(_bwrap_runs(), "needs bwrap with user namespaces and seccomp")
    def test_live_bwrap_mounts_web_libvulkan_read_only(self):
        with tempfile.TemporaryDirectory() as d:
            game = Path(d, "game")
            rt = Path(d, "runtime")
            save = Path(d, "save")
            for p in (game, rt, save):
                p.mkdir()
            (game / "index.html").write_text("<canvas></canvas>")
            (game / "couchmix.json").write_text(json.dumps({"games": {"w": {"entry": "index.html"}}}))
            fake_vk = Path(d, "libvulkan.so.1")
            fake_vk.write_text("vulkan-loader-sentinel")
            launcher = rt / "couchmix-web"
            launcher.write_text("""#!/bin/sh
set -eu
echo "ANGLE=${COUCHMIX_WEB_ANGLE:-}"
echo "VK=$(cat /runtime/libvulkan.so.1)"
if touch /runtime/write-test 2>/dev/null; then
  echo "WRITABLE=yes"
else
  echo "WRITABLE=no"
fi
""")
            launcher.chmod(0o755)
            web = manifest.load_tree(game)
            with mock.patch.object(jail, "find_libvulkan", return_value=str(fake_vk)):
                j = jail.Jail(game, save, web, web_runtime=rt,
                              environ={"COUCHMIX_WEB_ANGLE": "vulkan"}, dri=[])
                try:
                    argv, fds = j.build()
                    res = subprocess.run(argv, pass_fds=fds, capture_output=True, text=True, timeout=10)
                    j.close()
                finally:
                    j.release()
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("ANGLE=vulkan", res.stdout)
            self.assertIn("VK=vulkan-loader-sentinel", res.stdout)
            self.assertIn("WRITABLE=no", res.stdout)

    def test_bad_tree_is_reported_before_building_the_jail(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(jail.Jail, "build") as build:
            with mock.patch("sys.stderr") as err:
                self.assertEqual(run.main([tmp, "--print"]), 64)
            self.assertIn("couchmix.json", str(err.write.call_args_list))
            build.assert_not_called()


@unittest.skipUnless(os.environ.get("WAYLAND_DISPLAY") and os.environ.get("XDG_RUNTIME_DIR"),
                     "needs a compositor (the sim's labwc: . sim/start-labwc.sh)")
class SecurityContext(unittest.TestCase):
    def test_the_game_gets_no_privileged_protocols(self):
        """labwc keeps screen capture, a virtual keyboard and pointer, layer
        shell and the like from a client on a security context's socket."""
        from runner import wayland
        display = os.path.join(os.environ["XDG_RUNTIME_DIR"], os.environ["WAYLAND_DISPLAY"])
        m = manifest.Manifest({"exec": ["bin/game"]})
        j = jail.Jail("/tmp", "/tmp", m, shim="/opt/shim.so")
        argv, _ = j.build()
        try:
            self.assertNotEqual(j.wayland_socket(), display)
            self.assertIn(f"--ro-bind {j.wayland_socket()} /run/user/{os.getuid()}/wayland-0", " ".join(argv))
            plain = wayland.globals_of(wayland._Conn(display))
            game = wayland.globals_of(wayland._Conn(j.wayland_socket()))
        finally:
            j.release()
        for privileged in ("zwlr_screencopy_manager_v1", "zwp_virtual_keyboard_manager_v1", "zwlr_layer_shell_v1",
                           "zwlr_virtual_pointer_manager_v1", "zwlr_foreign_toplevel_manager_v1",
                           "zwlr_output_manager_v1", "zwlr_data_control_manager_v1"):
            self.assertIn(privileged, plain)
            self.assertNotIn(privileged, game)
        for needed in ("wl_compositor", "xdg_wm_base", "wl_seat", "wl_output"):
            self.assertIn(needed, game)
        self.assertFalse(os.path.exists(j.wayland.path if j.wayland else "/nonexistent"))


def jail_works():
    if (os.uname().machine not in ("aarch64", "arm64") or not shutil.which("bwrap") or jail.seccomp is None
            or not os.path.isfile(os.path.join(WALLS, "bin", "walls"))):
        return False
    r = subprocess.run(["bwrap", "--unshare-user", "--ro-bind", "/", "/", "true"], capture_output=True)
    return r.returncode == 0


@unittest.skipUnless(jail_works(), "needs bwrap, user namespaces, python3-seccomp and the walls game "
                                   "(make -C console/runner walls), as in the sim image with --privileged")
class Walls(unittest.TestCase):
    def test_walls(self):
        with tempfile.TemporaryDirectory() as save:
            cmd = [sys.executable, "-m", "runner.tests.harness", WALLS, "--save-dir", save]
            env = dict(os.environ)
            if env.get("WAYLAND_DISPLAY"):
                cmd.append("--require-map")
                env["SDL_VIDEODRIVER"] = "wayland"
            else:
                env["SDL_VIDEODRIVER"] = "offscreen"
            r = subprocess.run(cmd, cwd=CONSOLE, env=env, capture_output=True, text=True, timeout=60)
        lines = [line.split(" ", 3) for line in r.stdout.splitlines() if line.startswith("walls: ")]
        opened = [" ".join(x[1:]) for x in lines if len(x) > 2 and x[2] == "OPEN" and x[1] != "input"]
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(opened, [], "walls that let it through")
        self.assertIn("walls: done", r.stdout)


@unittest.skipUnless(jail_works() and os.path.isfile(DENSITY) and os.environ.get("WAYLAND_DISPLAY"),
                     "needs the jail (as Walls does) and the sim's labwc (. sim/start-labwc.sh)")
class ShaderCache(unittest.TestCase):
    """Mesa's shader cache, kept between runs in the cache directory the
    jail is given (its /var/cache/mesa): the SDL GLES renderer's shaders compiled the
    first time and found there the second (Mesa says so at exit with
    MESA_SHADER_CACHE_SHOW_STATS, which the jail passes on), and nothing
    of it in the saves."""

    def run_once(self, game, cache, save):
        env = dict(os.environ, SDL_RENDER_DRIVER="opengles2", MESA_SHADER_CACHE_SHOW_STATS="true")
        p = subprocess.Popen([sys.executable, "-m", "runner.tests.harness", game, "--save-dir", save, "--cache-dir", cache],
                             cwd=CONSOLE, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            out, end = "", time.monotonic() + 20
            while "density: window" not in out and time.monotonic() < end:  # its tenth frame
                if select.select([p.stdout], [], [], 0.5)[0]:
                    line = p.stdout.readline()
                    if not line:
                        break
                    out += line
            p.terminate()
            out += p.communicate(timeout=20)[0]
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()
        stats = [line for line in out.splitlines() if line.startswith("disk shader cache:")]
        self.assertTrue(stats, out)
        hits, misses = (int(x.split("=")[1]) for x in stats[-1].split(":", 1)[1].split(","))
        return hits, misses

    def test_compiled_once_found_after(self):
        top = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, top)
        game, cache, save = os.path.join(top, "game"), os.path.join(top, "cache"), os.path.join(top, "save")
        os.makedirs(game)
        shutil.copy(DENSITY, os.path.join(game, "density"))
        with open(os.path.join(game, "couchmix.json"), "w") as f:
            json.dump({"games": {"density": {"exec": ["density"]}}}, f)
        os.makedirs(save)
        hits, misses = self.run_once(game, cache, save)
        self.assertEqual(hits, 0)
        self.assertGreater(misses, 0)
        self.assertTrue(os.listdir(cache), "Mesa's cache, in the directory given")
        again = self.run_once(game, cache, save)
        self.assertEqual(again, (misses, 0), "every shader found the second time")
        self.assertEqual(os.listdir(save), [])


class VirtualPointer:
    """A pointer for the sim's labwc, which has none of its own (headless):
    a zwlr_virtual_pointer_v1, plugged in until close()."""

    def __init__(self):
        d = os.environ["WAYLAND_DISPLAY"]
        self.conn = wayland._Conn(d if d.startswith("/") else os.path.join(os.environ["XDG_RUNTIME_DIR"], d))
        name, _ = wayland.globals_of(self.conn)["zwlr_virtual_pointer_manager_v1"]
        iface = "zwlr_virtual_pointer_manager_v1"
        self.conn.send(wayland._message(2, 0, struct.pack("<I", name) + wayland._string(iface) + struct.pack("<II", 1, 4)))
        self.conn.send(wayland._message(4, 0, struct.pack("<II", 0, 5)))  # create_virtual_pointer(no seat, 5)

    def move(self, x, y):
        """To x, y of 1920x1080, whatever the output's size."""
        t = int(time.monotonic() * 1000) & 0xFFFFFFFF
        self.conn.send(wayland._message(5, 1, struct.pack("<IIIII", t, x, y, 1920, 1080)) + wayland._message(5, 4))

    def close(self):
        self.conn.close()


def red_pixels():
    """Pure red pixels on the screen (grim, as PPM)."""
    ppm = subprocess.run(["grim", "-t", "ppm", "-"], capture_output=True, check=True).stdout
    m = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", ppm)  # one whitespace byte, then the pixels
    w, h, px = int(m.group(1)), int(m.group(2)), ppm[m.end():]
    return sum(1 for i in range(0, w * h * 3, 3) if px[i] == 255 and px[i + 1] == 0 and px[i + 2] == 0)


@unittest.skipUnless(jail_works() and os.path.isfile(TOPLEVEL) and shutil.which("wlrctl")
                     and os.environ.get("WAYLAND_DISPLAY"),
                     "needs the jail (as Walls does), the toplevel game (make -C console/runner toplevel), wlrctl "
                     "and the sim's labwc (. sim/start-labwc.sh)")
class Toplevel(unittest.TestCase):
    """The proxy assigns the console app ID, reports the window as mapped, and
    hides the game's cursor for clients loading Wayland through RTLD_LOCAL."""

    def run_game(self, *args):
        game, save = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, game)
        self.addCleanup(shutil.rmtree, save)
        os.makedirs(os.path.join(game, "bin"))
        shutil.copy(TOPLEVEL, os.path.join(game, "bin", "toplevel"))
        with open(os.path.join(game, "couchmix.json"), "w") as f:
            json.dump({"games": {"toplevel": {"title": "Toplevel", "exec": ["bin/toplevel", *args]}}}, f)
        p = subprocess.Popen([sys.executable, "-m", "runner.tests.harness", game, "--save-dir", save, "--require-map"], cwd=CONSOLE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            mapped, end = "", time.monotonic() + 20
            while not mapped.startswith("toplevel: mapped") and time.monotonic() < end:
                if select.select([p.stdout], [], [], 0.5)[0]:
                    mapped = p.stdout.readline()
                    if not mapped:
                        break
            listed = subprocess.run(["wlrctl", "toplevel", "list"], capture_output=True, text=True).stdout
            close = subprocess.run(["wlrctl", "toplevel", "close", "app_id:couchmix-game"], capture_output=True)
            if close.returncode != 0:
                p.terminate()  # no window of that app id to close
            out, err = p.communicate(timeout=10)
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()
        self.assertTrue(mapped.startswith("toplevel: mapped"), (mapped, err))
        return listed.splitlines(), close.returncode, p.returncode, out

    def test_a_window_with_no_app_id_gets_the_consoles(self):
        listed, close_rc, rc, out = self.run_game()
        self.assertIn("couchmix-game: Toplevel", listed)
        self.assertEqual((close_rc, rc), (0, 0), out)
        self.assertIn("toplevel: closed", out)

    def test_a_window_with_its_own_app_id_gets_the_consoles(self):
        listed, close_rc, rc, out = self.run_game("its-own")
        self.assertIn("couchmix-game: Toplevel", listed)
        self.assertNotIn("its-own: Toplevel", listed)
        self.assertEqual((close_rc, rc), (0, 0), out)

    def cursor_shown(self, jailed):
        """The game fullscreen with --cursor, in the jail or not; the
        pointer moved over it; once it has set its cursor (a 16x16 red
        square), the red on the screen."""
        if jailed:
            game, save = tempfile.mkdtemp(), tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, game)
            self.addCleanup(shutil.rmtree, save)
            os.makedirs(os.path.join(game, "bin"))
            shutil.copy(TOPLEVEL, os.path.join(game, "bin", "toplevel"))
            with open(os.path.join(game, "couchmix.json"), "w") as f:
                json.dump({"games": {"toplevel": {"title": "Toplevel", "exec": ["bin/toplevel", "--cursor"]}}}, f)
            cmd = [sys.executable, "-m", "runner.tests.harness", game, "--save-dir", save]
        else:
            cmd = [TOPLEVEL, "--cursor"]
        # Plugged in and moved first: a seat that has never had a pointer
        # refuses get_pointer, and labwc draws no cursor until it moves.
        pointer = VirtualPointer()
        pointer.move(900, 500)
        # Unbuffered: a line select() has seen arrive is read whole, and the
        # next isn't left in a buffer select() can't see.
        p = subprocess.Popen(cmd, cwd=CONSOLE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        seen = []
        said = lambda what: any(x.startswith(what) for x in seen)  # noqa: E731
        try:
            end = time.monotonic() + 20
            while time.monotonic() < end and not (said("toplevel: mapped") and said("toplevel: cursor set")):
                if said("toplevel: mapped"):
                    pointer.move(960, 540)  # over the window it mapped: it has the pointer
                if select.select([p.stdout], [], [], 0.5)[0]:
                    line = p.stdout.readline()
                    if not line:
                        break
                    seen.append(line.decode())
            self.assertTrue(said("toplevel: cursor set"), seen)
            pointer.move(950, 530)
            time.sleep(0.5)
            return red_pixels()
        finally:
            pointer.close()
            p.terminate()
            try:
                p.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.communicate()

    @unittest.skipUnless(shutil.which("grim"), "needs grim")
    def test_no_cursor_over_its_window(self):
        self.assertEqual(self.cursor_shown(jailed=False), 16 * 16, "out of the jail, its cursor shows")
        self.assertEqual(self.cursor_shown(jailed=True), 0, "in it, none")


def output_now():
    """The sim's output: (name, "WxH", scale), from wlr-randr."""
    (h,) = [h for h in json.loads(subprocess.run(["wlr-randr", "--json"], capture_output=True, check=True,
                                                 text=True).stdout) if h["enabled"]]
    m = next(m for m in h["modes"] if m["current"])
    return h["name"], f"{m['width']}x{m['height']}", h["scale"]


@unittest.skipUnless(jail_works() and os.path.isfile(TOPLEVEL) and os.path.isfile(DENSITY)
                     and shutil.which("wlr-randr") and os.environ.get("WAYLAND_DISPLAY"),
                     "needs the jail (as Walls does), the toplevel and density games (make -C console/runner "
                     "toplevel density), wlr-randr and the sim's labwc (. sim/start-labwc.sh)")
class Density(unittest.TestCase):
    """A 4K output, which couchmix-system puts at scale 2, is a 1920x1080
    screen to a game in the jail: a window made as GLFW makes one is told
    of an output of 1920x1080 at scale 1 and maps at 1920x1080, and so is
    one that takes the output's events through a dispatcher, as winit
    does (wayland-rs's system backend); an SDL2 game that asks for a
    high-density window draws 1920x1080 pixels. Out of the jail the first
    two are told of 3840x2160 at scale 2. A game that says native_scale is
    told the output as it is, and the SDL2 game draws 3840x2160. At 1080p
    and 720p, scale 1, every game is told the output as it is, as
    before."""

    @classmethod
    def setUpClass(cls):
        cls.name, cls.was_size, cls.was_scale = output_now()

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["wlr-randr", "--output", cls.name, "--custom-mode", f"{cls.was_size}@60Hz",
                        "--scale", f"{cls.was_scale:g}"], check=True)

    def output(self, size, scale):
        subprocess.run(["wlr-randr", "--output", self.name, "--custom-mode", f"{size}@60Hz", "--scale", str(scale)],
                       check=True)
        self.assertEqual(output_now()[1:], (size, scale))

    def run_game(self, program, until, *args, native=False, jailed=True):
        """The program's lines until one starting with until, run in the
        jail as a game (fullscreen, as the supervisor runs games) or not;
        then it's told to quit."""
        if jailed:
            game, save = tempfile.mkdtemp(), tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, game)
            self.addCleanup(shutil.rmtree, save)
            os.makedirs(os.path.join(game, "bin"))
            shutil.copy(program, os.path.join(game, "bin", "game"))
            m = {"title": "Density", "exec": ["bin/game", *args]}
            if native:
                m["native_scale"] = True
            with open(os.path.join(game, "couchmix.json"), "w") as f:
                json.dump({"games": {"density": m}}, f)
            cmd = [sys.executable, "-m", "runner.tests.harness", game, "--save-dir", save, "--fullscreen"]
        else:
            cmd = [program, *args]
        p = subprocess.Popen(cmd, cwd=CONSOLE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        lines = []
        try:
            end = time.monotonic() + 20
            while time.monotonic() < end and not any(x.startswith(until) for x in lines):
                if select.select([p.stdout], [], [], 0.5)[0]:
                    line = p.stdout.readline()
                    if not line:
                        break
                    lines.append(line.strip())
            p.terminate()
            p.communicate(timeout=10)
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()
        return lines

    def told(self, *, native=False, jailed=True, dispatcher=False):
        """(the output the toplevel game is told of, the size it maps at),
        its events taken by a listener or a dispatcher."""
        how = "--fullscreen-dispatcher" if dispatcher else "--fullscreen"
        lines = self.run_game(TOPLEVEL, "toplevel: mapped", how, native=native, jailed=jailed)
        out = [x.removeprefix("toplevel: output ") for x in lines if x.startswith("toplevel: output")]
        mapped = [x.removeprefix("toplevel: mapped ") for x in lines if x.startswith("toplevel: mapped")]
        self.assertTrue(out and mapped, lines)
        return out[0], mapped[0]

    def drawn(self, *, native=False):
        """What the SDL2 game with a high-density window says."""
        lines = self.run_game(DENSITY, "density:", native=native)
        said = [x.removeprefix("density: ") for x in lines if x.startswith("density:")]
        self.assertTrue(said, lines)
        return said[0]

    def test_4k_is_a_1080p_screen(self):
        self.output("3840x2160", 2)
        self.assertEqual(self.told(jailed=False), ("3840x2160 scale 2", "1920x1080"), "out of the jail: the truth")
        self.assertEqual(self.told(jailed=False, dispatcher=True), ("3840x2160 scale 2", "1920x1080"))
        self.assertEqual(self.told(), ("1920x1080 scale 1", "1920x1080"))
        self.assertEqual(self.told(dispatcher=True), ("1920x1080 scale 1", "1920x1080"))
        self.assertEqual(self.drawn(), "window 1920x1080 pixels 1920x1080")

    def test_a_game_that_says_native_scale_is_told_the_truth(self):
        self.output("3840x2160", 2)
        self.assertEqual(self.told(native=True), ("3840x2160 scale 2", "1920x1080"))
        self.assertEqual(self.told(native=True, dispatcher=True), ("3840x2160 scale 2", "1920x1080"))
        self.assertEqual(self.drawn(native=True), "window 1920x1080 pixels 3840x2160")

    def test_1080p_and_720p_as_they_are(self):
        for size in ("1920x1080", "1280x720"):
            with self.subTest(size=size):
                self.output(size, 1)
                self.assertEqual(self.told(), (f"{size} scale 1", size))
                self.assertEqual(self.told(dispatcher=True), (f"{size} scale 1", size))
                self.assertEqual(self.drawn(), f"window {size} pixels {size}")


class PrepareShadersRunner(unittest.TestCase):
    def _write_script(self, path, body="#!/bin/sh\nexit 0\n"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        path.chmod(0o755)

    def test_manifest_validates_native_and_web_prepare_shaders(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d, "native")
            self._write_script(root / "bin/game")
            self._write_script(root / "bin/prep")
            (root / "couchmix.json").write_text(json.dumps({"games": {
                "hop": {"exec": ["bin/game"], "prepare_shaders": ["bin/prep", "--warmup"]},
            }}))
            man = manifest.load_tree(root)
            self.assertEqual(man.prepare_exec(), ["/app/bin/prep", "--warmup"])

            # Same binary with extra flag
            (root / "couchmix.json").write_text(json.dumps({"games": {
                "hop": {"exec": ["bin/game"], "prepare_shaders": ["bin/game", "--prepare-shaders"]},
            }}))
            man2 = manifest.load_tree(root)
            self.assertEqual(man2.prepare_exec(), ["/app/bin/game", "--prepare-shaders"])

            # Missing helper program rejected
            (root / "couchmix.json").write_text(json.dumps({"games": {
                "hop": {"exec": ["bin/game"], "prepare_shaders": ["bin/missing"]},
            }}))
            with self.assertRaises(manifest.Refused) as err:
                manifest.load_tree(root)
            self.assertEqual(err.exception.reason, "bad_exec")

            # Non-executable helper rejected
            (root / "bin/prep").chmod(0o644)
            (root / "couchmix.json").write_text(json.dumps({"games": {
                "hop": {"exec": ["bin/game"], "prepare_shaders": ["bin/prep"]},
            }}))
            with self.assertRaises(manifest.Refused) as err:
                manifest.load_tree(root)
            self.assertEqual(err.exception.reason, "bad_exec")

            # Invalid shapes / path traversal rejected
            for bad in (None, [], "bin/game", ["../escape"], ["bin/game", "a\0b"]):
                with self.assertRaises(manifest.Refused):
                    manifest.Manifest({"exec": ["bin/game"], "prepare_shaders": bad})

            # Web game: separate prepare.html and shared index.html
            web = Path(d, "web")
            web.mkdir()
            (web / "index.html").write_text("<canvas></canvas>")
            (web / "prepare.html").write_text("<canvas></canvas>")
            (web / "couchmix.json").write_text(json.dumps({"games": {
                "w": {"entry": "index.html", "prepare_shaders": "prepare.html"},
            }}))
            wman = manifest.load_tree(web)
            self.assertEqual(wman.prepare_exec(), ["/runtime/couchmix-web", "--prepare", "/app/prepare.html"])

            (web / "couchmix.json").write_text(json.dumps({"games": {
                "w": {"entry": "index.html", "prepare_shaders": "missing.html"},
            }}))
            with self.assertRaises(manifest.Refused) as err:
                manifest.load_tree(web)
            self.assertEqual(err.exception.reason, "bad_exec")

            for bad in (None, ["prepare.html"], "prepare.js", "../prepare.html"):
                with self.assertRaises(manifest.Refused):
                    manifest.Manifest({"entry": "index.html", "prepare_shaders": bad})

            with self.assertRaises(manifest.Refused):
                manifest.Manifest({"entry": "index.html", "players": 2, "multi_profile": True,
                                   "prepare_shaders": "__couchmix/p.html"})

    def test_prepare_jail_isolation_native_web_and_multi_profile(self):
        with tempfile.TemporaryDirectory() as d:
            shared = Path(d, "_shared")
            # Native multi-profile online game: prepare drops saves, data, sessions,
            # network, pads, audio, and tracers while keeping GPU caches & env.
            native = Path(d, "native")
            self._write_script(native / "bin/game")
            (native / "couchmix.json").write_text(json.dumps({"games": {
                "mp": {
                    "exec": ["bin/game"],
                    "prepare_shaders": ["bin/game", "--prepare-shaders"],
                    "players": 2,
                    "multi_profile": True,
                    "internet": True,
                },
            }}))
            man = manifest.load_tree(native)
            j = jail.Jail(native, None, man, shared_cache_dir=shared, fullscreen=True, dri=[],
                          extra_env={"COUCHMIX_GPU_TIER": "3", "COUCHMIX_CPU_TIER": "2",
                                     "COUCHMIX_DEV_TRACE": "1",
                                     "COUCHMIX_PREPARE_SHADERS": "0"},
                          prepare=True, cap_height=720)
            self.assertFalse(j.network)
            self.assertIsNone(j.shim)
            self.assertEqual(j.proxy_flags(), ["--app-id", "couchmix-prepare", "--hide-cursor",
                                               "--hide-scale", "--fullscreen", "--prepare"])
            env = j.env()
            self.assertEqual(env["COUCHMIX_PREPARE_SHADERS"], "1")
            self.assertEqual(env["COUCHMIX_SHADER_CACHE_DIR"], "/var/cache/shaders")
            self.assertEqual(env["MESA_SHADER_CACHE_DIR"], "/var/cache/mesa")
            self.assertEqual(env["XDG_CACHE_HOME"], "/tmp/.cache")
            self.assertEqual(env["HOME"], "/save")
            self.assertEqual(env["SDL_APP_ID"], "couchmix-prepare")
            self.assertEqual(env["COUCHMIX_GPU_TIER"], "3")
            self.assertEqual(env["COUCHMIX_CPU_TIER"], "2")
            self.assertNotIn("COUCHMIX_SESSION_FILE", env)
            self.assertNotIn("COUCHMIX_SHARED_SAVE_DIR", env)
            self.assertNotIn("COUCHMIX_DATA_DIR", env)
            self.assertNotIn("LD_PRELOAD", env)
            argv = " ".join(j.argv(10, 11, 12, 13))
            self.assertIn(f"--size {jail.GUEST_SAVE_BYTES} --tmpfs /save", argv)
            self.assertIn(f"--bind {shared / 'mesa'} /var/cache/mesa", argv)
            self.assertIn(f"--bind {shared / 'shaders'} /var/cache/shaders", argv)
            self.assertIn("--dir /dev/input", argv)
            self.assertNotIn("pulse/native", argv)
            self.assertNotIn("/shared", argv)
            self.assertNotIn("/saves/", argv)
            self.assertNotIn("/data", argv)
            self.assertTrue(argv.endswith("-- /app/bin/game --prepare-shaders"))

            # Rejects missing prepare_shaders or forbidden mounts
            plain = manifest.Manifest({"exec": ["bin/game"]})
            with self.assertRaises(ValueError):
                jail.Jail(native, None, plain, shared_cache_dir=shared, prepare=True)
            with self.assertRaises(ValueError):
                jail.Jail(native, "/tmp/save", man, shared_cache_dir=shared, prepare=True)
            with self.assertRaises(ValueError):
                jail.Jail(native, None, man, cache_dir="/tmp/xdg", shared_cache_dir=shared, prepare=True)

            # Web game prepare binds shared web GPU caches over tmpfs /save/webdata/*
            web = Path(d, "web")
            web.mkdir()
            (web / "index.html").write_text("<canvas></canvas>")
            (web / "prepare.html").write_text("<canvas></canvas>")
            (web / "couchmix.json").write_text(json.dumps({"games": {
                "w": {"entry": "index.html", "prepare_shaders": "prepare.html"},
            }}))
            wman = manifest.load_tree(web)
            wj = jail.Jail(web, None, wman, shared_cache_dir=Path(d, "_shared_web"),
                           web_runtime="/runtimes/web/v2", dri=[], prepare=True)
            self.assertIsNone(wj.shader_cache_dir)
            self.assertEqual(wj.web_cache_dir, str(Path(d, "_shared_web", "web")))
            wargv = " ".join(wj.argv(10, 11, 12, 13))
            self.assertIn(f"--size {jail.GUEST_SAVE_BYTES} --tmpfs /save", wargv)
            for name in jail.WEB_GPU_CACHE_DIRS:
                self.assertIn(f"--bind {Path(d, '_shared_web', 'web', name)} /save/webdata/{name}", wargv)
            self.assertTrue(wargv.endswith("-- /runtime/couchmix-web --prepare /app/prepare.html"))

    @unittest.skipUnless(_bwrap_runs(), "needs bwrap with user namespaces and seccomp")
    def test_live_prepare_jail_persists_caches_and_discards_save(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d, "game")
            shared = Path(d, "_shared")
            self._write_script(root / "bin/prep", """#!/bin/sh
set -e
test "$COUCHMIX_PREPARE_SHADERS" = "1"
test "$COUCHMIX_SHADER_CACHE_DIR" = "/var/cache/shaders"
test "$MESA_SHADER_CACHE_DIR" = "/var/cache/mesa"
echo "pipeline-v1" > "$COUCHMIX_SHADER_CACHE_DIR/vk.bin"
echo "mesa-v1" > "$MESA_SHADER_CACHE_DIR/m.bin"
echo "ephemeral" > /save/temp.txt
echo "COUCHMIX_PROGRESS 1/2"
echo "COUCHMIX_PROGRESS 2/2"
""")
            self._write_script(root / "bin/game", "#!/bin/sh\nexit 0\n")
            (root / "couchmix.json").write_text(json.dumps({"games": {
                "g": {"exec": ["bin/game"], "prepare_shaders": ["bin/prep"]},
            }}))
            man = manifest.load_tree(root)
            j = jail.Jail(root, None, man, shared_cache_dir=shared, dri=[], prepare=True)
            try:
                argv, fds = j.build()
                res = subprocess.run(argv, pass_fds=fds, capture_output=True, text=True, timeout=10)
            finally:
                j.release()
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual((shared / "shaders/vk.bin").read_text().strip(), "pipeline-v1")
            self.assertEqual((shared / "mesa/m.bin").read_text().strip(), "mesa-v1")
            self.assertIn("COUCHMIX_PROGRESS 2/2", res.stdout)

    def test_stamp_fingerprint_and_progress_parser(self):
        from runner import shader_prepare as sp
        with tempfile.TemporaryDirectory() as d:
            fake_root = Path(d, "rootfs")
            (fake_root / "etc").mkdir(parents=True)
            (fake_root / "usr/lib/aarch64-linux-gnu").mkdir(parents=True)
            rel = fake_root / "etc/couchmix-release"
            lib = fake_root / "usr/lib/aarch64-linux-gnu/libEGL_mesa.so.0"
            rel.write_text("VERSION=1.0\nREVISION=abc\n")
            lib.write_bytes(b"mesa1")
            fp1 = sp.mesa_fingerprint(fake_root)
            self.assertEqual(fp1, sp.mesa_fingerprint(fake_root))
            lib.write_bytes(b"mesa2-updated")
            fp2 = sp.mesa_fingerprint(fake_root)
            self.assertNotEqual(fp1, fp2)

            cache = Path(d, "cache")
            self.assertIsNone(sp.read_stamp(cache))
            sp.write_stamp(cache, asset_id="a1", mesa_id=fp1, web_runtime_id=None, status="ready", duration_s=1.25)
            stamp = sp.read_stamp(cache)
            self.assertEqual(stamp["status"], "ready")
            self.assertFalse(sp.should_prepare(stamp, asset_id="a1", mesa_id=fp1, web_runtime_id=None, trigger="install"))
            self.assertFalse(sp.should_prepare(stamp, asset_id="a1", mesa_id=fp1, web_runtime_id=None, trigger="launch"))
            self.assertTrue(sp.should_prepare(stamp, asset_id="a1", mesa_id=fp1, web_runtime_id=None, trigger="dev"))
            # Mesa or asset or web runtime change invalidates stamp
            self.assertTrue(sp.should_prepare(stamp, asset_id="a1", mesa_id=fp2, web_runtime_id=None, trigger="launch"))
            self.assertTrue(sp.should_prepare(stamp, asset_id="a2", mesa_id=fp1, web_runtime_id=None, trigger="install"))
            self.assertTrue(sp.should_prepare(stamp, asset_id="a1", mesa_id=fp1, web_runtime_id="v2", trigger="launch"))

            # Failed/skipped do not retry on launch, deferred does
            for st, launch_retry in (("failed", False), ("skipped", False), ("deferred", True)):
                sp.write_stamp(cache, asset_id="a1", mesa_id=fp1, web_runtime_id=None, status=st, reason=st)
                s = sp.read_stamp(cache)
                self.assertEqual(sp.should_prepare(s, asset_id="a1", mesa_id=fp1, web_runtime_id=None, trigger="launch"),
                                 launch_retry, st)
                self.assertTrue(sp.should_prepare(s, asset_id="a1", mesa_id=fp1, web_runtime_id=None, trigger="install"))

            # Symlinked stamp rejected on read and write
            outside = Path(d, "outside.json")
            outside.write_text(json.dumps({"version": 1, "status": "ready"}))
            sp.stamp_path(cache).unlink()
            sp.stamp_path(cache).symlink_to(outside)
            self.assertIsNone(sp.read_stamp(cache))
            with self.assertRaises(ValueError):
                sp.write_stamp(cache, asset_id="a1", mesa_id=fp1, web_runtime_id=None, status="ready")

            # Progress parser
            self.assertEqual(sp.parse_progress("COUCHMIX_PROGRESS 3/10\n"), (3, 10))
            self.assertEqual(sp.parse_progress("  COUCHMIX_PROGRESS 15/10  "), (10, 10))
            self.assertIsNone(sp.parse_progress("COUCHMIX_PROGRESS 1/0"))
            self.assertIsNone(sp.parse_progress("COUCHMIX_PROGRESS -1/5"))
            self.assertIsNone(sp.parse_progress("noise COUCHMIX_PROGRESS 1/5"))


if __name__ == "__main__":
    unittest.main()
