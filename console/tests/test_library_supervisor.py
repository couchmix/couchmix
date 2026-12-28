#!/usr/bin/env python3
"""The supervisor's Unix socket, directory-game lifecycle, and runtime limits."""

import io
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
from urllib.error import HTTPError


from game_fixture import (CONSOLE, MiB, Client, Supervisor, counter_program, fake_pids, fake_runner,
                          fake_starts, fake_wlrctl, fake_wlrctl_calls, jail_works, read_counter, release_archive,
                          set_fake_mode, stage_game)
from supervisor import couchmix_supervisor
from library import catalog


def load_supervisor():
    return couchmix_supervisor


def alive(pid):
    return proc_state(pid) not in (None, "Z", "X")


def proc_state(pid):
    """A process's state letter from /proc (T when it's stopped), or None."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return None


def parent_of(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return int(f.read().rsplit(")", 1)[1].split()[1])
    except (OSError, IndexError, ValueError):
        return None


class Base(unittest.TestCase):
    runner = None  # the fake bwrap unless a class says otherwise
    extra = ()  # more supervisor arguments
    scope = False  # games in systemd user scopes (needs a user manager)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="sup-")
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        runner = self.runner or fake_runner(self.root)
        self.sup = Supervisor(self.root, runner=runner, extra=self.extra, scope=self.scope, env=self.sup_env())
        self.addCleanup(self.sup.cleanup)
        self.c = self.sup.start()

    def sup_env(self):
        return {}

    def install(self, slug="game", manifest=None, program=None):
        stage_game(self.sup.dirs["dev"], slug, manifest, program)
        registered = self.c.call("dev_register", slug=slug, title=slug.title(), pinned=True)
        self.assertTrue(registered["ok"], registered)
        self.assertEqual(registered["id"], "dev:" + slug)
        return registered["id"]

    def game(self, gid):
        r = self.c.call("game", id=gid)
        self.assertTrue(r["ok"], r)
        return r["game"]

    def failures(self, gid):
        return self.c.call("status")["failures"].get(gid, 0)

    def save_file(self, gid, profile="default"):
        """A file in the game's save directory, as a game would write it."""
        return os.path.join(self.sup.save_path(gid, profile), "save.bin")

    def read(self, path):
        with open(path, "rb") as f:
            return f.read()

    def starts(self):
        """Each invocation of the fake bwrap, in order."""
        return fake_starts(self.root)

    def launch_and_quit(self, gid, run_for=1.0, **kw):
        m = self.c.mark()
        r = self.c.call("launch", game=gid, **kw)
        self.assertTrue(r.get("ok"), r)
        st = self.c.wait_event("state", m, timeout=20, state="running")
        self.assertIsNotNone(st, self.sup.output())
        time.sleep(run_for)
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.c.wait_event("terminated", m, timeout=15)
        self.assertIsNotNone(term, self.sup.output())
        self.assertIsNotNone(self.c.wait_event("state", m, timeout=5, state="idle"))
        return term

    def ended(self, m, timeout=15):
        """The terminated event after m, with the state back at idle."""
        term = self.c.wait_event("terminated", m, timeout)
        self.assertIsNotNone(term, self.sup.output())
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        return term


class DevDirectories(Base):
    def test_register_list_lookup_and_restart(self):
        manifest = {"title": "Moon Race", "description": "Two laps", "players": 2, "exec": ["bin/game"]}
        gid = self.install("moon-race", manifest)
        detail = self.game(gid)
        self.assertEqual((detail["id"], detail["source"], detail["title"], detail["players"]),
                         (gid, "dev", "Moon Race", 2))
        self.assertEqual(detail["description"], "Two laps")
        self.assertEqual([g["id"] for g in self.c.call("library")["games"]], [gid])
        self.assertEqual(self.install("moon-race", manifest), gid)
        self.sup.kill(signal.SIGTERM)
        self.c = self.sup.start()
        self.assertEqual([g["id"] for g in self.c.call("library")["games"]], [gid])
        self.assertEqual(self.game(gid)["title"], "Moon Race")

    def test_dev_register_requires_one_matching_manifest_entry_with_exec(self):
        tree = stage_game(self.sup.dirs["dev"], "race")
        manifest = tree / "couchmix.json"
        game = {"exec": ["bin/game"]}
        for invalid in (None, game, {"games": {"race": {}}}, {"games": {"other": game}},
                        {"games": {"race": game, "other": game}}):
            with self.subTest(invalid=invalid):
                if invalid is None:
                    manifest.unlink()
                else:
                    manifest.write_text(json.dumps(invalid))
                reply = self.c.call("dev_register", slug="race")
                self.assertFalse(reply["ok"], reply)
                self.assertEqual(self.c.call("library")["games"], [])

    def test_missing_folder_does_not_register(self):
        reply = self.c.call("dev_register", slug="missing", title="Missing", pinned=True)
        self.assertFalse(reply["ok"], reply)
        self.assertFalse(self.c.call("game", id="dev:missing")["ok"])
        self.assertEqual(self.c.call("library")["games"], [])

    def test_an_unknown_command_leaves_the_connection_usable(self):
        self.assertFalse(self.c.call("unknown_command")["ok"])
        self.assertEqual(self.c.call("status")["state"], "idle")


class GitHubReleases(unittest.TestCase):
    """Drive discovery and publication over the console socket with a local transport."""
    repo = "studio/arcade"
    gid = "github:" + repo + "/moon-race"
    api_repo = "https://api.github.com/repos/" + repo

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="sup-github-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        args = couchmix_supervisor.arg_parser().parse_args([
            "--home", tmp.name, "--socket", str(self.root / "game.sock"), "--runtime-dir", tmp.name,
            "--no-scope", "--focus", "none", "--drm", "", "--hardware-profile", '{"graphics":{}}',
        ])
        self.sup = couchmix_supervisor.Supervisor(args)
        self.responses = {self.api_repo: {"full_name": self.repo, "name": "arcade", "default_branch": "main",
                                          "id": 123, "owner": {"id": 45}}}
        self.requests = []
        self.sup.library.store.client.open = self.open_fixture
        self.addCleanup(self.sup.events.close)
        self.addCleanup(self.sup.library.close)

        def serve():
            try:
                self.sup.serve()
            finally:
                self.sup.library.store.close()

        server = threading.Thread(target=serve)
        server.start()
        self.addCleanup(self.stop_server, server)
        self.c = Client(args.socket)
        self.addCleanup(self.c.close)
        self.assertTrue(self.c.call("status")["ok"])

    def test_pin_and_staged_runtime_install(self):
        from runner import web_runtime_pins as pins
        store = self.sup.library.store
        reply = self.c.call("web_runtime")
        self.assertEqual(reply["release"], pins.RELEASE)
        self.assertEqual(reply["sha256"], pins.ASSETS[store.client.arch]["sha256"])
        self.assertFalse(reply["installed"])
        with mock.patch.object(store, "ensure_web_runtime") as install:
            for invalid in ("..", "/tmp", "web-push-dir/file", [], None):
                self.assertFalse(self.c.call("install_web_runtime", stage=invalid)["ok"])
            stage = "web-push-e4w9_u12"
            self.assertTrue(self.c.call("install_web_runtime", stage=stage)["installed"])
            install.assert_called_once_with(archive=store.meta / stage / "bundle")

    def register_web_game(self):
        game = self.sup.library.store.dev / "test-web"
        game.mkdir()
        (game / "index.html").write_text("<title>game</title>")
        (game / "couchmix.json").write_text(json.dumps({"games": {game.name: {"entry": "index.html"}}}))
        return self.c.call("dev_register", slug=game.name, title="Example", pinned=True)["id"]

    def test_cancelled_web_launch_does_not_retry_a_stalled_download(self):
        gid = self.register_web_game()

        def stalled(request, timeout):
            self.c.call("quit")
            raise TimeoutError()

        with mock.patch.object(self.sup.library.store.client, "open", side_effect=stalled) as request, \
                mock.patch("updater.releases.time") as clock:
            self.assertEqual(self.c.call("launch", game=gid)["ended"], "cancelled")
            request.assert_called_once()
            clock.sleep.assert_not_called()
        self.assertEqual(self.c.call("status")["state"], "idle")

    def test_web_launch_missing_new_slot_pin_can_retry(self):
        from library.github import ReleaseError
        store = self.sup.library.store
        gid = self.register_web_game()

        def disconnected(progress, interrupted):
            self.assertFalse(interrupted())
            progress("web_runtime", 5, 10)
            raise ReleaseError("web_runtime_offline", "Offline")

        with mock.patch.object(store, "ensure_web_runtime", side_effect=disconnected):
            for _ in range(2):
                mark = self.c.mark()
                reply = self.c.call("launch", game=gid)
                self.assertEqual(reply["reason"], "web_runtime_offline")
                self.assertTrue(self.c.events("web_runtime", mark, game=gid, got=5))
                self.assertEqual(self.c.call("status")["state"], "idle")

    def stop_server(self, server):
        self.sup.stopping = True
        self.sup.wake_serve()
        server.join(5)
        self.assertFalse(server.is_alive())
        os.close(self.sup.wake_r)
        os.close(self.sup.wake_w)

    def open_fixture(self, request, timeout):
        url = request.full_url
        self.requests.append(url)
        self.assertIsNone(request.get_header("Authorization"))
        if url not in self.responses:
            raise HTTPError(url, 404, "Not Found", {}, io.BytesIO())
        data = self.responses[url]
        response = io.BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode())
        response.headers = {}
        return response

    def release(self, tag, platform=None, prerelease=False, keep=False, *, sibling=False):
        """Publish tag as GitHub's newest release; keep lists the earlier ones under it."""
        platform = platform or f"linux-{self.sup.library.store.client.arch}"
        games = {"moon-race": {"title": "Moon Race", "description": f"Build {tag}", "players": 2,
                               "exec": ["bin/game"], "path": "games/race"}}
        if sibling:
            games["moon-race-2"] = {"title": "Moon Race 2", "exec": ["bin/game"], "path": "games/race-2"}
        self.responses[catalog.URL] = {
            "version": 1, "generated_at": int(time.time()) - 60,
            "repos": [{"repo": self.repo, "repo_id": 123, "owner_id": 45, "ref": "b" * 40,
                       "funding": {"platform": "CUSTOM", "url": "https://studio.example/support"},
                       "games": {"moon-race": {**catalog.metadata("moon-race", games["moon-race"]), "support": True}}}]}
        assets = []
        for slug, entry in games.items():
            name = f"{slug}-{platform}.tar.gz"
            url = f"https://github.com/{self.repo}/releases/download/{tag}/{name}"
            self.responses[url] = release_archive(slug, entry)
            assets.append({"id": f"{tag}:{slug}", "name": name, "browser_download_url": url,
                           "size": len(self.responses[url])})
        listed = self.responses.get(self.api_repo + "/releases?per_page=100", []) if keep else []
        self.responses[self.api_repo + "/releases?per_page=100"] = [
            {"tag_name": tag, "prerelease": prerelease, "assets": assets}, *listed]
        raw = f"https://raw.githubusercontent.com/{self.repo}"
        for ref in ("main", tag):
            self.responses[f"{raw}/{ref}/couchmix.json"] = {"games": games}
        self.responses[f"{raw}/{tag}/games/race/cover.png"] = b"\x89PNG\r\n\x1a\n" + bytes(24)
        return assets[0]["browser_download_url"]

    def install_release(self, cmd, expected, *, gid=None, **kw):
        gid = gid or self.gid
        mark = self.c.mark()
        reply = self.c.call(cmd, id=gid, **kw)
        self.assertTrue(reply["ok"], reply)
        end = self.c.wait(lambda event: event.get("event") == "download" and event.get("id") == gid
                          and event.get("state") in ("installed", "failed"), since=mark)
        self.assertIsNotNone(end)
        self.assertEqual(end["state"], expected, end)

    def poll_at(self, when, service=None):
        service = service or self.sup.library
        with mock.patch("time.time", return_value=when):
            service.poll_once()

    def test_one_poll_checks_siblings_on_their_own_channels(self):
        sibling = self.gid + "-2"
        self.release("v1.0.0", sibling=True)
        self.install_release("download", "installed")
        self.install_release("download", "installed", gid=sibling)
        self.assertTrue(self.c.call("set_channel", id=sibling, channel="prerelease")["ok"])
        self.release("v2.0.0-beta.1", prerelease=True, keep=True, sibling=True)
        self.requests.clear()
        self.poll_at(time.time() + 60)
        self.assertEqual(self.requests, [self.api_repo + "/releases?per_page=100"])
        rows = {g["id"]: g for g in self.c.call("library")["games"]}
        self.assertFalse(rows[self.gid]["update_needed"])
        self.assertTrue(rows[sibling]["update_needed"])
        checks = self.sup.library.store.db.execute("SELECT game,channel,tag FROM game_updates")
        self.assertEqual({gid: (channel, tag) for gid, channel, tag in checks},
                         {self.gid: ("stable", "v1.0.0"), sibling: ("prerelease", "v2.0.0-beta.1")})
        self.install_release("update", "installed", gid=sibling)
        before = self.c.call("game", id=self.gid)["game"]
        after = self.c.call("game", id=sibling)["game"]
        self.assertEqual((before["tag"], after["tag"]), ("v1.0.0", "v2.0.0-beta.1"))
        self.assertNotEqual(before["save_path"], after["save_path"])
        self.assertTrue(self.c.call("remove", id=sibling)["ok"])
        self.assertTrue(Path(before["install_dir"], "bin/game").is_file())

    def test_store_trace_is_opt_in_and_does_not_symbolize(self):
        tag = "moon-race/v1.0.0"
        self.release(tag)
        self.install_release("download", "installed", tag=tag)
        self.sup.args.bwrap = fake_runner(self.root)
        set_fake_mode(self.root, "store_trace")
        shim = self.root / "shim.so"
        shim.touch()
        with mock.patch.dict(os.environ, COUCHMIX_SHIM=str(shim)), \
                mock.patch.object(couchmix_supervisor, "symbolize_crash") as symbols:
            for enabled in (False, True):
                self.sup.args.crash_traces = enabled
                mark = self.c.mark()
                self.c.call("launch", game=self.gid)
                term = self.c.wait_event("terminated", since=mark)
                self.assertEqual(term["reason"], "crashed")
                self.assertEqual(term["game_version"], tag)
                self.assertEqual(term["game_channel"], "stable")
                env = fake_starts(self.root)[-1]["env"]
                self.assertEqual("LD_PRELOAD" in env, enabled)
                self.assertNotIn("COUCHMIX_DEV_TRACE", env)
                if enabled:
                    self.assertEqual(term["crash_offsets"], ["0x0000000000001234"])
                    self.assertEqual(term["fault_lib"], "libvulkan_panfrost.so")
                    self.assertEqual(term["fault_offset"], "0x0000000000004321")
                else:
                    self.assertNotIn("fault_lib", term)
                    self.assertNotIn("crash_offsets", term)
            symbols.assert_not_called()

    def test_dedicated_release_keeps_the_exact_tag(self):
        tag = "moon-race/v1.0.0"
        self.release(tag)
        self.install_release("download", "installed", tag=tag)
        detail = self.c.call("game", id=self.gid)["game"]
        self.assertEqual((detail["tag"], detail["prerelease"]), (tag, False))

    def test_background_poll_updates_library_only_on_change(self):
        self.release("v1")
        self.install_release("download", "installed")
        self.release("v2")
        # The downloaded release list is still in the 15-minute interactive cache.
        first = time.time() + 60
        self.requests.clear()
        service = self.sup.library
        with mock.patch.dict(service.installing, {self.gid: {}}):
            self.poll_at(first)
        self.assertEqual(self.requests, [])
        with mock.patch.object(service, "changed", wraps=service.changed) as changed:
            mark = self.c.mark()
            with mock.patch.object(self.sup, "state", "running"), mock.patch.object(self.sup, "game", mock.Mock()):
                self.poll_at(first)
            self.assertEqual(self.requests, [self.api_repo + "/releases?per_page=100"])
            changed.assert_called_once_with()
            self.assertIsNotNone(self.c.wait_event("library_changed", mark, 2))
            row, = self.c.call("library")["games"]
            self.assertTrue(row["update_needed"])
            self.assertEqual(row["tag"], "v1")
            self.assertEqual(self.c.events("update_check", mark), [])
            self.poll_at(first + service.poll_interval - 1)
            self.assertEqual(len(self.requests), 1)
            self.poll_at(first + service.poll_interval)
            self.assertEqual(len(self.requests), 2)
            changed.assert_called_once_with()
            # On the next check the installed version is once again the channel's choice.
            self.release("v1")
            self.poll_at(first + 2 * service.poll_interval)
            self.assertEqual(changed.call_count, 2)
            self.assertFalse(self.c.call("library")["games"][0]["update_needed"])

    def test_background_poll_errors_preserve_or_advance_last_check(self):
        self.release("v1")
        self.install_release("download", "installed")
        self.release("v2")
        first = time.time() + 60
        service = self.sup.library
        self.poll_at(first)

        def last_check():
            return service.store.db.execute("SELECT checked_at,tag FROM game_updates WHERE game=?",
                                            (self.gid,)).fetchone()

        when = first + service.poll_interval
        client = service.store.client
        with mock.patch.object(service, "changed", wraps=service.changed) as changed:
            for error in (ConnectionResetError(), HTTPError(self.api_repo, 429, "", {}, io.BytesIO())):
                with mock.patch.object(client, "open", side_effect=error):
                    self.poll_at(when)
                self.assertEqual(tuple(last_check()), (first, "v2"))
                changed.assert_not_called()
                when += service.poll_spacing
            for code in (403, 404):
                with mock.patch.object(client, "open", side_effect=HTTPError(self.api_repo, code, "", {}, io.BytesIO())):
                    self.poll_at(when)
                self.assertEqual(tuple(last_check()), (when, None))
                changed.assert_called_once_with()
                when += service.poll_interval
            self.responses[self.api_repo + "/releases?per_page=100"] = b"invalid json"
            self.poll_at(when)
            self.assertEqual(tuple(last_check()), (when, None))
            changed.assert_called_once_with()

    def test_failed_poll_is_paced_across_restart(self):
        self.release("v1")
        self.install_release("download", "installed")
        first = time.time() + 60
        service = self.sup.library
        client = service.store.client
        with mock.patch("time.time", return_value=first - 30) as clock, mock.patch.object(client, "network_lock") as lock, \
             mock.patch.object(client, "open", side_effect=ConnectionResetError()) as offline:
            # A foreground request holds the shared client for 30 seconds after selection.
            def acquired():
                clock.return_value = first

            lock.__enter__.side_effect = acquired
            service.poll_once()
            offline.assert_called_once()
        service.close()
        self.assertFalse(service.poll_thread.is_alive())
        restarted = couchmix_supervisor.LibraryService(self.sup, self.root)
        self.addCleanup(restarted.close)
        restarted.store.client.open = self.open_fixture
        self.requests.clear()
        self.poll_at(first + 599, restarted)
        self.assertEqual(self.requests, [])
        self.poll_at(first + 600, restarted)
        self.assertEqual(self.requests, [self.api_repo + "/releases?per_page=100"])

    def test_offline_and_superseded_previews_report_only_current_update_state(self):
        self.release("v1")
        self.install_release("download", "installed")
        store = self.sup.library.store
        delayed = store.client.preview(self.gid)
        with mock.patch("library.store.time", wraps=time) as clock, mock.patch("library.github.time", clock):
            clock.time.return_value = time.time() + 3600
            with mock.patch.object(store.client, "open", side_effect=ConnectionResetError()):
                offline = self.c.call("game", id=self.gid)["game"]
            self.assertNotIn("update", offline)
            self.assertFalse(offline["update_needed"])
            self.assertEqual([r["tag"] for r in offline["releases"]], ["v1"])

        # An older preview finishes loading its artwork after a newer release check.
        self.release("v2")
        latest = self.responses[self.api_repo + "/releases?per_page=100"][0]["assets"][0]
        self.assertTrue(store.record_check(self.gid, "stable", {"tag": "v2", "asset": latest}))
        mark = self.c.mark()
        with mock.patch.object(store.client, "preview", return_value=delayed):
            current = self.c.call("check_update", id=self.gid)["game"]
        self.assertTrue(current["update_needed"])
        self.assertNotIn("update", current)
        self.assertEqual(self.c.events("update_check", mark), [])

    def test_stable_fallback_uses_next_poll_slot(self):
        self.release("v1")
        self.install_release("download", "installed")
        self.release("v2")
        releases = self.api_repo + "/releases?per_page=100"
        latest = self.api_repo + "/releases/latest"
        self.responses[latest], = self.responses[releases]
        self.responses[releases] = [{"tag_name": f"v3-beta.{n}", "prerelease": True} for n in range(100)]
        self.requests.clear()
        service = self.sup.library
        # A subsecond reservation must round-trip through the TEXT settings column.
        first = int(time.time()) + 60.1234567
        with mock.patch("library.store.time", wraps=time) as clock, mock.patch("library.github.time", clock):
            clock.time.return_value = first

            def wait(seconds):
                self.assertEqual(seconds, 600)
                self.assertEqual(self.requests, [releases])
                clock.time.return_value += seconds
                return False

            with mock.patch.object(service.poll_stop, "wait", side_effect=wait) as waited:
                service.poll_once()
            waited.assert_called_once_with(600)
        self.assertEqual(self.requests, [releases, latest])
        self.assertTrue(self.c.call("library")["games"][0]["update_needed"])
        self.assertIsNone(service.store.next_due(now=first + 1199, interval=0))

    def test_stable_fallback_waits_out_wall_clock_slew(self):
        self.release("v1")
        self.install_release("download", "installed")
        self.release("v2")
        releases = self.api_repo + "/releases?per_page=100"
        latest = self.api_repo + "/releases/latest"
        self.responses[latest], = self.responses[releases]
        self.responses[releases] = [{"tag_name": f"v3-beta.{n}", "prerelease": True} for n in range(100)]
        self.requests.clear()
        service = self.sup.library
        first = int(time.time()) + 60.0
        waits = []
        with mock.patch("library.store.time", wraps=time) as clock, mock.patch("library.github.time", clock):
            clock.time.return_value = first

            def wait(seconds):
                waits.append(seconds)
                # Simulate NTP slewing the wall clock slightly behind monotonic time on the first wait.
                clock.time.return_value += seconds - (0.25 if len(waits) == 1 else 0.0)
                return False

            with mock.patch.object(service.poll_stop, "wait", side_effect=wait):
                service.poll_once()
        self.assertEqual(waits, [600, 0.25])
        self.assertEqual(self.requests, [releases, latest])
        self.assertTrue(self.c.call("library")["games"][0]["update_needed"])

    def test_close_wakes_poller_waiting_for_stable_fallback(self):
        self.release("v1")
        self.install_release("download", "installed")
        waiting = threading.Event()
        requested = threading.Event()

        def fallback(repo, *, stable, refresh, before_next_request, claim_request):
            waiting.set()
            before_next_request()
            requested.set()

        with mock.patch("library.github.GitHub.release_page", side_effect=fallback):
            service = couchmix_supervisor.LibraryService(self.sup, self.root, poll_startup_delay=0)
            try:
                self.assertTrue(waiting.wait(2))
            finally:
                service.close()
            self.assertFalse(service.poll_thread.is_alive())
            self.assertFalse(requested.is_set())

    def test_support_is_page_scoped_and_revocation_reaches_the_socket(self):
        self.release("v1", sibling=True)
        directory = self.sup.library.store.client.directory
        directory.clock.marker = self.root / "synced"
        directory.clock.marker.touch()
        listing = self.c.call("github_search", query="")
        self.assertEqual(len(listing["games"]), 1)
        self.assertNotIn("support", listing["games"][0])
        self.assertNotIn("studio.example", str(listing))
        self.assertEqual(len(self.c.call("github_search", query=self.repo)["games"]), 2)
        self.assertFalse(any("/search/repositories" in url for url in self.requests))
        identity = listing["games"][0]["catalog_identity"]
        game = self.c.call("game", id=self.gid, request_id=81, catalog_identity=identity)
        self.assertEqual(game["request_id"], 81)
        self.assertEqual(game["support"]["host"], "studio.example")
        self.assertEqual(game["catalog_generation"], listing["catalog_generation"])
        self.assertNotIn("support", game["game"])
        self.assertIsNone(self.c.call("game", id=self.gid + "-2")["support"])
        self.install_release("download", "installed", catalog_identity=identity)
        self.assertNotIn("studio.example", str(self.c.call("library")))
        mark = self.c.mark()
        root = self.responses[catalog.URL]
        root["generated_at"] += 1
        del root["repos"][0]["games"]["moon-race"]["support"]
        directory.refresh(force=True)
        self.assertTrue(self.c.wait(lambda e: e.get("event") == "catalog_changed"
                                    and e["catalog_generation"] == root["generated_at"], since=mark))
        self.assertIsNone(self.c.call("game", id=self.gid)["support"])
        self.assertEqual(self.c.call("game", id=self.gid)["game"]["state"], "installed")
        self.assertFalse(any("studio.example" in url for url in self.requests))

    def test_stale_listing_download_does_not_poison_a_direct_retry(self):
        self.release("v1")
        identity = self.c.call("github_search", query="")["games"][0]["catalog_identity"]
        self.responses[self.api_repo]["id"] += 1
        self.install_release("download", "failed", catalog_identity=identity)
        self.assertNotIn(self.gid, self.c.call("library")["downloads"])
        self.assertTrue(self.c.call("github_search", query=self.repo)["games"])
        self.assertNotIn("download", self.c.call("game", id=self.gid)["game"])
        self.install_release("download", "installed")

    def test_catalog_loop_notifies_once_on_expiry_without_a_new_publication(self):
        service = self.sup.library
        self.release("v1")
        directory = service.store.client.directory
        directory.clock.marker = self.root / "synced"
        directory.clock.marker.touch()
        directory.refresh()
        stamp = directory.state.generation
        # Use a separate stop signal rather than driving the running service's threads.
        worker = mock.Mock(store=service.store, catalog_active=True)
        worker.poll_stop.is_set.side_effect = [False, False, True]
        with mock.patch.object(directory, "refresh"), mock.patch.object(directory, "notify") as notify, \
                mock.patch.object(directory.clock, "sample", side_effect=[
                    (stamp + age, True) for age in (604799, 604800, 604801)]):
            type(service)._catalog_loop(worker)
        notify.assert_called_once_with()

    def test_search_install_update_and_remove(self):
        first_asset = self.release("v1")
        for query in ("", "race", self.repo, self.repo + "/moon-race"):
            result = self.c.call("github_search", query=query)
            self.assertTrue(result["ok"], result)
            self.assertEqual([tile["id"] for tile in result["games"]], [self.gid])
        before = self.c.call("game", id=self.gid)["game"]
        self.assertEqual((before["state"], before["title"], before["latest_tag"], before["players"]),
                         ("not_installed", "Moon Race", "v1", 2))
        self.assertTrue(Path(before["cover_file"]).is_file())
        art = self.c.call("github_cover", id=self.gid, ref="v1")
        self.assertTrue(art["ok"], art)
        self.assertTrue(Path(art["cover_file"]).is_file())
        mark = self.c.mark()
        self.install_release("download", "installed")
        progress = self.c.events("download", mark)
        self.assertTrue(any(e.get("got", 0) == e.get("total") and e.get("got", 0) > 0 for e in progress))
        self.assertIn("verifying", [e["state"] for e in progress])
        first = self.c.call("game", id=self.gid)["game"]
        self.assertEqual((first["source"], first["tag"], first["description"]), ("github", "v1", "Build v1"))
        self.assertTrue(os.access(Path(first["install_dir"], "bin/game"), os.X_OK))
        self.assertEqual(self.requests.count(first_asset), 1)
        save = Path(first["save_path"], "slot")
        save.parent.mkdir(parents=True, exist_ok=True)
        save.write_bytes(b"progress")
        self.assertTrue(self.c.call("set_internet", id=self.gid, enabled=True)["ok"])

        second_asset = self.release("v2")
        # The console coalesces repeated checks for the latest release.
        # Advance GitHub's cache clock to when the player next opens the page.
        with mock.patch("library.github.time", wraps=time) as clock:
            clock.time.return_value = time.time() + 3600
            check = self.c.call("check_update", id=self.gid)["game"]
            self.assertEqual((check["tag"], check["latest_tag"], check["update_needed"]), ("v1", "v2", True))
            self.install_release("update", "installed")
            latest = self.c.call("game", id=self.gid)["game"]
        self.assertEqual(self.requests.count(second_asset), 1)
        self.assertEqual((latest["tag"], latest["description"], latest["internet"]), ("v2", "Build v2", True))
        self.assertEqual(latest["save_path"], first["save_path"])
        self.assertEqual(save.read_bytes(), b"progress")
        self.assertEqual([row["id"] for row in self.c.call("library")["games"]], [self.gid])
        self.assertTrue(self.c.call("remove", id=self.gid)["ok"])
        self.assertEqual(self.c.call("library")["games"], [])
        self.assertEqual(save.read_bytes(), b"progress")

    def test_pending_discovery_reply_cannot_expose_games_after_relock(self):
        self.c.call("parental_setup", pin="0123")
        self.c.call("parental_unlock", pin="0123")
        started, finish = threading.Event(), threading.Event()

        def search(query):
            started.set()
            self.assertTrue(finish.wait(5))
            return 1, [{"id": self.gid, "name": "Moon Race"}]

        with mock.patch.object(self.sup.library.store, "search_page", search):
            mark = self.c.mark()
            self.c.sock.sendall(b'{"cmd":"github_search","query":"Moon"}\n')
            try:
                self.assertTrue(started.wait(5))
                self.assertTrue(self.c.call("parental_lock", reason="screen_off")["ok"])
            finally:
                finish.set()
            reply = self.c.wait(lambda m: m.get("reply_to") == "github_search", mark)
        self.assertEqual(reply, {"ok": False, "error": "parent_required", "reply_to": "github_search"})
        self.assertNotIn("Moon", json.dumps(self.c.msgs[mark:]))

    def test_relock_with_support_request_in_flight_keeps_approved_page_local(self):
        self.release("v1")
        self.install_release("download", "installed")
        token = self.c.call("parental_setup", pin="0123")["token"]
        game = self.c.call("parental_games", token=token)["games"][0]
        self.assertTrue(self.c.call("parental_approve", token=token,
                                    games=[dict(game, approved=True, internet=False)])["ok"])
        self.c.call("parental_unlock", pin="0123")
        started, finish = threading.Event(), threading.Event()

        def support(gid, observed):
            started.set()
            self.assertTrue(finish.wait(5))
            return 1, {"host": "studio.example"}

        with mock.patch.object(self.sup.library.store, "support", support):
            mark = self.c.mark()
            request = {"cmd": "game", "id": self.gid, "request_id": 81}
            self.c.sock.sendall((json.dumps(request) + "\n").encode())
            try:
                self.assertTrue(started.wait(5))
                self.assertTrue(self.c.call("parental_lock", reason="screen_off")["ok"])
                page = self.c.call("game", id=self.gid, request_id=82)
                self.assertEqual(page["request_id"], 82)
                self.assertTrue(page["game"]["approved"])
                self.assertNotIn("support", page)
            finally:
                finish.set()
            old = self.c.wait(lambda m: m.get("request_id") == 81, mark)
        self.assertEqual(old, {"ok": False, "error": "parent_required", "reply_to": "game", "request_id": 81})
        self.assertNotIn("studio.example", json.dumps(self.c.msgs[mark:]))

    def test_parent_approval_survives_checks_and_failed_updates_only(self):
        self.release("v1")
        self.install_release("download", "installed")
        self.c.call("parental_setup", pin="1234")
        self.c.call("parental_unlock", pin="1234")

        def approve():
            game = self.c.call("parental_games")["games"][0]
            self.assertFalse(game["approved"])
            reply = self.c.call("parental_approve", games=[dict(game, approved=True, internet=False)])
            self.assertEqual(reply["skipped"], [])
        approve()
        url = self.release("v1")
        self.responses[self.api_repo + "/releases?per_page=100"][0]["assets"][0]["id"] = "new asset"
        archive = self.responses[url]
        with mock.patch("library.github.time", wraps=time) as clock:
            clock.time.return_value = time.time() + 3600
            self.assertTrue(self.c.call("check_update", id=self.gid)["game"]["update_needed"])
            self.responses[url] = b"corrupt"
            self.install_release("update", "failed")
            self.assertTrue(self.c.call("parental_games")["games"][0]["approved"])
            self.responses[url] = archive
            mark = self.c.mark()
            self.install_release("update", "installed")
            end = self.c.events("download", mark, state="installed")[0]
            self.assertTrue(end["renew_approval"])
            self.assertIn("previous_notes", end)
            approve()
            self.assertTrue(self.c.call("remove", id=self.gid)["ok"])
            self.install_release("download", "installed")
            self.c.call("parental_lock")
            self.assertEqual(self.c.call("library")["games"], [])

    def test_release_channels_and_version_switching(self):
        self.release("v1.0.0")
        self.release("v2.0.0-beta.1", prerelease=True, keep=True)
        self.assertEqual(self.c.call("library")["default_channel"], "stable")
        page = self.c.call("game", id=self.gid)["game"]
        self.assertEqual((page["channel"], page["channel_override"], page["latest_tag"], page["latest_prerelease"],
                          page["latest_prerelease_tag"], page["has_prereleases"]),
                         ("stable", None, "v1.0.0", False, "v2.0.0-beta.1", True))
        self.assertEqual([(r["tag"], r["prerelease"]) for r in page["releases"]],
                         [("v2.0.0-beta.1", True), ("v1.0.0", False)])
        # A preference, set before the game is installed.
        mark = self.c.mark()
        reply = self.c.call("set_channel", id="github:Studio/Arcade/Moon-Race", channel="prerelease")
        self.assertEqual({k: reply.get(k) for k in ("ok", "id", "channel", "channel_override", "default_channel")},
                         {"ok": True, "id": self.gid, "channel": "prerelease", "channel_override": "prerelease",
                          "default_channel": "stable"})
        self.assertIsNotNone(self.c.wait_event("library_changed", mark, 5))
        page = self.c.call("game", id=self.gid)["game"]
        self.assertEqual((page["latest_tag"], page["latest_prerelease"], page["latest_prerelease_tag"]),
                         ("v2.0.0-beta.1", True, None))
        self.assertEqual(self.c.call("set_channel", id=self.gid, channel=None)["channel"], "stable")
        for bad in ({"channel": "beta"}, {}, {"channel": 1}):
            refused = self.c.call("set_channel", id=self.gid, **bad)
            self.assertEqual(refused["error"], "bad_request", refused)
        self.assertEqual(self.c.call("set_channel", id="dev:local", channel="stable")["error"], "bad_request")
        self.assertEqual(self.c.call("set_default_channel", channel="nightly")["error"], "bad_request")
        self.assertEqual(self.c.call("set_default_channel", channel="prerelease")["default_channel"], "prerelease")
        self.assertEqual(self.c.call("library")["default_channel"], "prerelease")
        for tag in ("", "../v1", "v1 0", "a\\b", "v1/../x", 7, "x" * 258, "v1\n"):
            refused = self.c.call("download", id=self.gid, tag=tag)
            self.assertEqual(refused["error"], "bad_request", (tag, refused))
        self.assertNotIn(self.gid, self.c.call("library")["downloads"])

        # Roll back to the stable release by hand: the default channel still says pre-releases.
        self.install_release("download", "installed", tag="v1.0.0")
        page = self.c.call("check_update", id=self.gid)["game"]
        self.assertEqual((page["tag"], page["prerelease"], page["channel"]), ("v1.0.0", False, "prerelease"))
        self.assertEqual(page["update"], {"state": "available", "version": "v2.0.0-beta.1", "prerelease": True,
                                          "downgrade": False})
        save = Path(page["save_path"], "slot")
        save.parent.mkdir(parents=True, exist_ok=True)
        save.write_bytes(b"progress")
        self.install_release("update", "installed")
        page = self.c.call("game", id=self.gid)["game"]
        self.assertEqual((page["tag"], page["prerelease"], page["update"]["state"]), ("v2.0.0-beta.1", True, "up_to_date"))
        # Following Stable again offers the older stable build, as a downgrade.
        self.assertTrue(self.c.call("set_channel", id=self.gid, channel="stable")["ok"])
        page = self.c.call("check_update", id=self.gid)["game"]
        self.assertEqual(page["update"], {"state": "available", "version": "v1.0.0", "prerelease": False,
                                          "downgrade": True})
        self.install_release("update", "installed", tag="v1.0.0")
        page = self.c.call("game", id=self.gid)["game"]
        self.assertEqual((page["tag"], page["prerelease"], page["update"]["state"]), ("v1.0.0", False, "up_to_date"))
        self.assertEqual(save.read_bytes(), b"progress")
        # Offline, the page still knows the installed kind and the channel.
        def unreachable(request, timeout):
            raise ConnectionResetError("no network")

        client = self.sup.library.store.client
        client.open = unreachable
        with sqlite3.connect(client.database) as db:
            db.execute("DELETE FROM responses")
        db.close()
        offline = self.c.call("game", id=self.gid)["game"]
        self.assertNotIn("update", offline)  # the installed record, without GitHub's answer
        self.assertEqual((offline["tag"], offline["prerelease"], offline["channel"], offline["channel_override"]),
                         ("v1.0.0", False, "stable", "stable"))

    def test_can_cancel_while_validating_the_installed_directory(self):
        self.release("v1")
        self.install_release("download", "installed")
        self.cancel_during_validation({"cmd": "launch", "game": self.gid})

    def test_cancelling_play_once_is_a_clean_exit_and_hides_the_game(self):
        self.release("v1")
        self.install_release("download", "installed")
        rec = self.c.call("library")["games"][0]
        self.c.call("parental_setup", pin="0123")
        token = self.c.call("parental_verify", action="play_once", pin="0123")["token"]
        self.cancel_during_validation({"cmd": "parental_play_once", "id": self.gid,
                                       "tag": rec["tag"], "asset_id": rec["asset_id"], "token": token})
        self.assertEqual(self.c.call("library")["games"], [])
        self.assertEqual(self.c.call("launch", game=self.gid)["error"], "parent_required")

    def cancel_during_validation(self, request):
        started = threading.Event()
        resume = threading.Event()
        load = couchmix_supervisor.cartmanifest.load_tree

        def wait_for_sd_card(*args, **kwargs):
            started.set()
            resume.wait(5)
            return load(*args, **kwargs)

        with mock.patch.object(couchmix_supervisor.cartmanifest, "load_tree", wait_for_sd_card):
            mark = self.c.mark()
            self.c.sock.sendall((json.dumps(request) + "\n").encode())
            try:
                self.assertTrue(started.wait(2))
                self.assertEqual(self.c.call("status", timeout=2)["state"], "launching")
                self.assertTrue(self.c.call("quit", timeout=2)["ok"])
            finally:
                resume.set()
            self.assertIsNotNone(self.c.wait_event("state", mark, 5, state="idle"))

        reply = self.c.wait(lambda m: m.get("reply_to") == request["cmd"], mark)
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(reply["ended"], "cancelled")

    def test_foreign_release_explains_required_arch_and_never_downloads(self):
        other = "amd64" if self.sup.library.store.client.arch == "arm64" else "arm64"
        wrong_asset = self.release("v1", f"linux-{other}")
        detail = self.c.call("game", id=self.gid)["game"]
        self.assertFalse(detail["installable"])
        self.assertEqual(detail["release_status"], "unsupported_arch")
        self.assertEqual(detail["available_arches"], [other])
        self.install_release("download", "failed")
        self.assertNotIn(wrong_asset, self.requests)
        snapshot = self.c.call("library")
        self.assertEqual(snapshot["games"], [])
        self.assertEqual(snapshot["downloads"][self.gid]["error"]["kind"], "unsupported_arch")
        self.assertEqual(snapshot["downloads"][self.gid]["error"]["available_arches"], [other])
        self.assertEqual(self.c.call("game", id=self.gid)["game"]["download"]["state"], "failed")

    def test_publication_in_progress_and_mixed_case_failure_reset(self):
        self.release("v1")
        self.install_release("download", "installed")
        store = self.sup.library.store
        with store._publication(self.gid):
            self.assertEqual(self.c.call("launch", game=self.gid)["reason"], "busy")
        with self.sup.lock:
            self.sup.failures[self.gid] = 2
        self.assertTrue(self.c.call("reset_failures", id="github:Studio/Arcade/Moon-Race")["ok"])
        self.assertNotIn(self.gid, self.c.call("status")["failures"])


class HardwareLaunch(Base):
    extra = ("--hardware-profile", '{"graphics":{"gles":"3.0"},"memory_max_mb":512,"gpu_tier":1,"cpu_tier":1}')

    def test_dev_launch_checks_the_live_profile(self):
        profile = self.c.call("status")["hardware"]
        self.assertEqual(profile["memory_max_mb"], 512)
        self.assertEqual(profile["graphics"], {"gles": "3.0"})
        for requirement, reason in (({"graphics": {"gles": "3.1"}}, "hardware_graphics"),
                                    ({"memory_mb": 513}, "hardware_memory")):
            with self.subTest(reason=reason):
                gid = self.install(reason, {"hardware": requirement, "exec": ["bin/game"]})
                result = self.c.call("launch", game=gid)
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["reason"], reason)


class LowMemoryConsole(Base):
    extra = ("--hardware-profile", '{"graphics":{},"memory_total_mb":511}')

    def test_refuses_even_a_game_without_a_declaration(self):
        gid = self.install("legacy")
        refusal = self.c.call("launch", game=gid)
        self.assertFalse(refusal["ok"], refusal)
        self.assertEqual(refusal["reason"], "hardware_memory")
        self.assertIn("511 MiB", refusal["detail"])


class Rumble(unittest.TestCase):
    def test_only_gain_devices_open_and_their_fds_close_on_hot_unplug(self):
        gain, ff = 96, 21  # FF_GAIN, EV_FF
        with tempfile.TemporaryDirectory() as root:
            def bitmap(name, value):
                path = Path(root, name, "device", "capabilities", "ff")
                path.parent.mkdir(parents=True)
                path.write_text(value)

            word_bits = struct.calcsize("L") * 8
            word, offset = divmod(gain, word_bits)
            bitmap("event0", "0")
            bitmap("event1", " ".join([f"{1 << offset:x}"] + ["0"] * word))
            bitmap("event2", "1 0")  # supports effects without gain
            bitmap("event3", "unreadable")
            pad, unplugged, no_sysfs = mock.Mock(), mock.Mock(), mock.Mock()
            pad.capabilities.return_value = no_sysfs.capabilities.return_value = {ff: [gain]}
            unplugged.capabilities.side_effect = OSError("disconnected")
            evdev = types.SimpleNamespace(
                ecodes=types.SimpleNamespace(FF_GAIN=gain, EV_FF=ff),
                list_devices=lambda: [f"/dev/input/event{i}" for i in range(5)],
                InputDevice=mock.Mock(side_effect=[pad, unplugged, no_sysfs]),
            )
            with mock.patch.dict(sys.modules, evdev=evdev):
                self.assertEqual(load_supervisor().Supervisor.mute_rumble(True, sys_input=root), 2)
            self.assertEqual(evdev.InputDevice.call_args_list,
                             [mock.call(f"/dev/input/event{i}") for i in (1, 3, 4)])
            for device in (pad, no_sysfs):
                device.write.assert_called_once_with(ff, gain, 0)
            for device in (pad, unplugged, no_sysfs):
                device.close.assert_called_once_with()


class PauseUnit(unittest.TestCase):
    """Home, Resume and Close for a game running without a systemd scope."""

    def setUp(self):
        self.mod = load_supervisor()
        self.sup = self.mod.Supervisor.__new__(self.mod.Supervisor)
        self.sup.lock = threading.RLock()
        self.sup.args = types.SimpleNamespace(
            launched_after=10.0,
            quit_grace=3.0,
            save_sync_wait=5.0,
            playtime_step=60.0,
            focus="none",
            home="/tmp",
        )
        self.sup.state = "running"
        self.sup.failures = {}
        self.sup.later_slots = None
        self.sup.slots = {}
        self.sup.raise_hold = False
        self.now = 100.0
        self.events = []

        def write_event(kind, **kw):
            rec = {"kind": kind, "t": self.now, **kw}
            self.events.append(rec)
            return rec

        self.sup.events = types.SimpleNamespace(write=write_event)
        self.sup.library = types.SimpleNamespace(
            active="default",
            add_playtime=mock.Mock(),
            playtime=mock.Mock(return_value=0.0),
            record_run=mock.Mock(),
            unmark_played=mock.Mock(),
        )
        for name in ("focus", "set_state", "broadcast", "write_pidfile", "save_failures",
                     "close_network", "read_oom_kills", "read_mem_peak", "read_tasks"):
            setattr(self.sup, name, mock.Mock())
        self.sup.set_state.side_effect = lambda s: setattr(self.sup, "state", s)
        self.sup.game_cgroup = mock.Mock(return_value="/sys/fs/cgroup/fake")
        self.signals = []
        self.sup.to_game = mock.Mock(side_effect=lambda g, sig: self.signals.append(sig))
        self.sup.mute_rumble = mock.Mock(return_value=2)
        self.sup.audio_fader = mock.Mock(spec=self.mod.GameAudioFader)

        self.game = self.mod.Game("dev:test", "unused.log", game_id="g1", profile="default")
        self.game.proc = mock.Mock(returncode=0)
        self.game.pid = 4242
        self.game.game_pid = 4243
        self.game.started = 90.0
        self.game.mapped_at = 91.0
        self.game.front_since = 91.0
        self.sup.game = self.game

    def test_home_reaches_the_launcher_socket_before_focus_and_fade(self):
        # Exercise the same nonblocking write that wakes RoomGlass.
        del self.sup.set_state, self.sup.broadcast
        sender, launcher = socket.socketpair()
        with sender, launcher:
            sender.setblocking(False)
            launcher.setblocking(False)
            self.sup.clients = [self.mod.Client(sender)]

            def focusing(_app):
                event = json.loads(launcher.recv(4096))
                self.assertEqual((event["event"], event["state"]), ("state", "paused"))
                self.assertFalse(self.game.sigstop_fallback)

            self.sup.focus.side_effect = focusing
            self.assertTrue(self.sup.home()["ok"])
            self.assertTrue(self.game.sigstop_fallback)

    def test_unscoped_pause_resume_and_quit_order(self):
        calls = mock.Mock()
        for name in ("focus", "mute_rumble", "to_game", "audio_fader"):
            calls.attach_mock(getattr(self.sup, name), name)
        self.assertTrue(self.sup.home()["ok"])
        self.assertEqual(calls.mock_calls, [
            mock.call.focus("couchmix-launcher"), mock.call.mute_rumble(True),
            mock.call.audio_fader.fade_out(), mock.call.to_game(self.game, signal.SIGSTOP),
        ])
        calls.reset_mock()
        self.assertTrue(self.sup.resume()["ok"])
        self.assertEqual(calls.mock_calls, [
            mock.call.focus("couchmix-game"), mock.call.to_game(self.game, signal.SIGCONT),
            mock.call.mute_rumble(False), mock.call.audio_fader.fade_in(),
        ])
        self.assertTrue(self.sup.home()["ok"])
        calls.reset_mock()
        with mock.patch.object(self.mod, "later"):
            self.assertTrue(self.sup.quit()["ok"])
        self.assertEqual(calls.mock_calls, [
            mock.call.audio_fader.silence(), mock.call.to_game(self.game, signal.SIGCONT),
            mock.call.to_game(self.game, signal.SIGTERM),
        ])

    def test_running_quit_fades_before_delivery(self):
        actions = mock.Mock()
        actions.attach_mock(self.sup.audio_fader, "audio")
        actions.attach_mock(self.sup.to_game, "signal")
        with mock.patch.object(self.mod, "later"):
            self.assertTrue(self.sup.quit()["ok"])
        self.assertEqual(actions.mock_calls, [
            mock.call.audio.fade_out(), mock.call.signal(self.game, signal.SIGTERM),
        ])


class ClassifyExit(unittest.TestCase):
    """Why a game ended: the loader's line for a library
    the console lacks, bwrap's own for a jail it couldn't build, both only
    before the first frame, else the signal (bwrap exits 128 + n) or the
    exit code."""

    def setUp(self):
        self.mod = load_supervisor()
        self.d = tempfile.mkdtemp(prefix="cmx-exit-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.sup = types.SimpleNamespace(mem_max=1 << 30, unit_result=lambda unit: "")

    def classify(self, rc, log="", mapped_at=None, oom_kills=0):
        path = os.path.join(self.d, "run.log")
        with open(path, "w") as f:
            f.write(log)
        game = types.SimpleNamespace(log_path=path, oom_kills=oom_kills, unit=None, mapped_at=mapped_at)
        return self.mod.Supervisor.classify_exit(self.sup, game, rc)

    def test_the_cases(self):
        loader = ("/app/bin/game: error while loading shared libraries: libfoo.so.1: cannot open shared object "
                  "file: No such file or directory\n")
        jail = "bwrap: Creating new namespace failed: Operation not permitted\n"
        self.assertEqual(self.classify(0), ("exited", None))
        self.assertEqual(self.classify(3), ("crashed", "exit code 3"))
        self.assertEqual(self.classify(139), ("crashed", "signal SIGSEGV"))
        self.assertEqual(self.classify(128 + 6), ("crashed", "signal SIGABRT"))
        self.assertEqual(self.classify(-9), ("crashed", "signal SIGKILL"))  # bwrap itself killed
        self.assertEqual(self.classify(255), ("crashed", "exit code 255"))
        self.assertEqual(self.classify(127, "some start-up chatter\n" + loader),
                         ("missing_library", "the console doesn't have libfoo.so.1, which the game needs"))
        self.assertEqual(self.classify(1, jail),
                         ("jail_failed", "the jail couldn't be set up: Creating new namespace failed: "
                                         "Operation not permitted"))
        # After a first frame they're the game's own lines: a crash.
        self.assertEqual(self.classify(127, loader + jail, mapped_at=1.0), ("crashed", "exit code 127"))
        self.assertEqual(self.classify(139, oom_kills=1), ("oom", "killed by the kernel OOM killer"))
        # A run log that's gone is no reason.
        os.remove(os.path.join(self.d, "run.log"))
        game = types.SimpleNamespace(log_path=os.path.join(self.d, "run.log"), oom_kills=0, unit=None,
                                     mapped_at=None)
        self.assertEqual(self.mod.Supervisor.classify_exit(self.sup, game, 139), ("crashed", "signal SIGSEGV"))


class CatchesSigterm(unittest.TestCase):
    """Whether a game handles SIGTERM, from its /proc status (close_window
    asks it to close its window if not)."""

    def test_the_cases(self):
        sup = load_supervisor()
        code = ("import signal, sys, time\n"
                "if sys.argv[1] == 'caught': signal.signal(signal.SIGTERM, lambda *_: None)\n"
                "if sys.argv[1] == 'ignored': signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "print('ready', flush=True)\ntime.sleep(30)\n")
        for how, want in (("default", False), ("caught", True), ("ignored", False)):
            p = subprocess.Popen([sys.executable, "-c", code, how], stdout=subprocess.PIPE, text=True)
            try:
                p.stdout.readline()
                self.assertEqual(sup.catches_sigterm(p.pid), want, how)
            finally:
                p.kill()
                p.wait()
                p.stdout.close()
        self.assertIsNone(sup.catches_sigterm(p.pid), "gone")


class SaveWorkerObservations(unittest.TestCase):
    def test_cache_failure_keeps_save_notification_and_cache_checks_remain_bounded(self):
        mod = load_supervisor()
        game = mock.Mock(cart="dev:game", game_id="dev:game", cache_path="/cache", profile="default", session=None)
        game.cache_dirs = ("/shared-cache/mesa", "/cache/xdg")
        game.exited = threading.Event()
        game.save_scan.is_set.return_value = False
        game.proc.poll.return_value = None
        game.saves.total = 7
        game.initial_cache = types.SimpleNamespace(entries=3, bytes=10, allocated=512)
        changed_cache = types.SimpleNamespace(entries=3, bytes=10, allocated=1024)
        sup = mock.Mock(lock=threading.RLock())
        tick = 0
        scanned = []

        def advance(_delay):
            nonlocal tick
            tick += 1
            if tick == mod.PRESSURE_SCAN_INTERVAL + 2:
                game.exited.set()

        def scan_cache(paths, entries):
            self.assertEqual((paths, entries), (game.cache_dirs, game.initial_cache.entries))
            scanned.append(tick)
            if len(scanned) == 1:
                sup.broadcast.assert_called_once_with({"event": "saved", "cart": game.cart, "game": game.game_id,
                                                       "profiles": ["default"], "shared": False})
                game.sync_wanted.set.assert_called_once_with()
                raise OSError("cache unavailable")
            return changed_cache

        game.save_scan.wait.side_effect = advance
        game.saves.poll.side_effect = lambda final: (tick == 1, None)
        with (mock.patch.object(mod.time, "monotonic", side_effect=lambda: tick),
              mock.patch("os.statvfs", return_value=types.SimpleNamespace(f_bavail=0, f_frsize=4096)),
              mock.patch.object(mod, "cache_usage", side_effect=scan_cache),
              mock.patch.object(mod, "cache_over", return_value=None)):
            mod.Supervisor._watch_saves(sup, game)
        self.assertEqual(scanned, [1, 1 + mod.PRESSURE_SCAN_INTERVAL, tick])
        sup.events.write.assert_any_call("cache_scan_failed", cart=game.cart, game=game.game_id,
                                         error="cache unavailable")
        sup.enforce_quota.assert_any_call(game, "disk_full", "its shader cache grew with less than 256.0 MiB free", False)

    def test_sync_phases_are_launch_scoped_and_do_not_take_the_control_lock(self):
        mod = load_supervisor()
        with tempfile.TemporaryDirectory() as root:
            watch = mod.SaveWatch(root)
            with open(os.path.join(root, "slot.bin"), "wb") as stream:
                stream.write(b"state")
            watch.poll()
            self.assertEqual(watch.poll(), (True, None))
            game = types.SimpleNamespace(cart="dev:game", game_id="dev:game", game_pid=1234,
                                         unit="couchmix-game-7", stem="007", saves=watch)
            supervisor = types.SimpleNamespace(events=mock.Mock(), lock=threading.RLock())
            with supervisor.lock, mock.patch("runner.saves._fsync", return_value=True):
                worker = threading.Thread(target=mod.Supervisor.sync_saves,
                                          args=(supervisor, game), daemon=True)
                worker.start()
                worker.join(1.0)
                self.assertFalse(worker.is_alive(), "save synchronization took the control lock")
            calls = supervisor.events.write.call_args_list
            phases = [call.kwargs for call in calls if call.args[0] == "save_sync_phase"]
            self.assertTrue(phases)
            self.assertTrue(all(record["pid"] == 1234 and record["unit"] == game.unit
                                and record["run"] == "007" for record in phases))
            self.assertEqual(phases[0]["event"], "start")
            self.assertEqual(phases[-1]["event"], "end")
            summary = next(call.kwargs for call in calls if call.args[0] == "save_synced")
            self.assertEqual(summary["progress"]["current"]["phase"], "batch")
            self.assertEqual(summary["progress"]["current"]["event"], "end")


class ScopeCleanup(unittest.TestCase):
    """An exited wrapper must not leave an active scope behind the idle launcher."""

    def setUp(self):
        self.mod = load_supervisor()
        self.sup = self.mod.Supervisor.__new__(self.mod.Supervisor)
        self.sup.lock = threading.RLock()
        self.sup.args = types.SimpleNamespace(quit_grace=1.0, save_sync_wait=5.0)
        self.sup.state = "launching"
        for name in ("close_network", "read_oom_kills", "read_mem_peak", "read_tasks",
                     "add_playtime", "write_pidfile", "broadcast", "game_ended"):
            setattr(self.sup, name, mock.Mock())
        self.sup.behind = lambda game: False
        self.sup.events = mock.Mock()
        self.sup.mem_max = 1 << 30
        self.game = self.mod.Game("dev:input", "unused.log")
        self.game.proc = mock.Mock()
        self.game.proc.wait.return_value = self.game.proc.returncode = -signal.SIGKILL
        self.game.pid = 1 << 30
        self.game.unit = "couchmix-game-12-3"
        self.game.jail = mock.Mock()
        self.game.kill_reason = "cancelled"
        self.sup.game = self.game
        self.active = "active"
        self.result = "success"
        self.commands = []

    def systemctl(self, command, **arguments):
        self.commands.append(command)
        self.assertGreater(arguments["timeout"], 0)
        if "Result" in command:
            output = self.result
        elif "stop" in command or "reset-failed" in command:
            self.active = "inactive"
            self.result = "success"
            output = ""
        else:
            output = f"LoadState=loaded\nActiveState={self.active}\nTasksCurrent=0\n"
        return types.SimpleNamespace(returncode=0, stdout=output, stderr="")

    def wait_game(self):
        with mock.patch.object(self.mod.subprocess, "run", side_effect=self.systemctl):
            self.sup.wait_game(self.game)

    def test_empty_active_scope_stops_before_termination(self):
        def ended(game, rc):
            self.assertIs(game, self.game)
            self.assertEqual(self.active, "inactive")
            self.assertEqual(rc, -signal.SIGKILL)

        self.sup.game_ended.side_effect = ended
        self.wait_game()
        self.sup.game_ended.assert_called_once()
        self.assertIn(["systemctl", "--user", "stop", self.game.unit + ".scope"], self.commands)
        self.assertIsNone(self.game.scope_cleanup_error)

    def test_active_or_unreadable_scope_retains_ownership_and_nonidle_state(self):
        for failure in ("active", "timeout", "unreadable", "failed-with-tasks"):
            with self.subTest(failure=failure):
                self.commands.clear()
                self.sup.game_ended.reset_mock()
                self.game.scope_cleanup_error = None

                def failed(command, **arguments):
                    reply = self.systemctl(command, **arguments)
                    if "stop" in command:
                        self.active = "active"
                        if failure == "timeout":
                            raise subprocess.TimeoutExpired(command, arguments["timeout"])
                    if "LoadState" in command:
                        if failure == "unreadable":
                            reply.returncode, reply.stdout = 1, ""
                        elif failure == "failed-with-tasks":
                            reply.stdout = "LoadState=loaded\nActiveState=failed\nTasksCurrent=1\n"
                    return reply

                with mock.patch.object(self.mod.subprocess, "run", side_effect=failed):
                    self.sup.wait_game(self.game)
                self.sup.game_ended.assert_not_called()
                self.assertIs(self.sup.game, self.game)
                self.assertEqual(self.sup.state, "launching")
                self.assertIsNotNone(self.game.scope_cleanup_error)
                self.assertEqual(self.sup.events.write.call_args.args, ("scope_cleanup_failed",))

    def test_collected_scope_needs_no_failure_reset(self):
        def collected(command, **arguments):
            reply = self.systemctl(command, **arguments)
            if "LoadState" in command:
                reply.stdout = "LoadState=not-found\nActiveState=inactive\n"
            elif "stop" in command:
                reply.returncode = 1
            return reply

        with mock.patch.object(self.mod.subprocess, "run", side_effect=collected):
            self.sup.wait_game(self.game)
        self.sup.game_ended.assert_called_once()
        self.assertFalse(any("reset-failed" in command for command in self.commands))

    def test_failed_empty_scope_is_inactive_before_termination(self):
        def failed_empty(command, **arguments):
            reply = self.systemctl(command, **arguments)
            if "stop" in command:
                self.active = "failed"
            return reply

        def ended(game, rc):
            self.assertEqual(self.active, "inactive")

        self.sup.game_ended.side_effect = ended
        with mock.patch.object(self.mod.subprocess, "run", side_effect=failed_empty):
            self.sup.wait_game(self.game)
        self.sup.game_ended.assert_called_once()

    def test_scope_stop_does_not_hold_the_supervisor_lock(self):
        entered, finish = threading.Event(), threading.Event()

        def held(command, **arguments):
            if "stop" in command:
                entered.set()
                if not finish.wait(3):
                    raise RuntimeError("test did not release scope stop")
            return self.systemctl(command, **arguments)

        with mock.patch.object(self.mod.subprocess, "run", side_effect=held):
            worker = threading.Thread(target=self.sup.wait_game, args=(self.game,))
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.sup.game_ended.assert_not_called()
                self.assertTrue(self.sup.lock.acquire(timeout=0.2))
                self.sup.lock.release()
            finally:
                finish.set()
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.sup.game_ended.assert_called_once()

    def test_cleanup_targets_the_old_scope_after_a_same_cart_replacement(self):
        replacement = self.mod.Game("dev:input", "unused.log")
        replacement.unit = "couchmix-game-12-4"
        self.sup.game = replacement
        with mock.patch.object(self.mod.subprocess, "run", side_effect=self.systemctl):
            self.assertTrue(self.sup.stop_game_scope(self.game))
        self.assertIs(self.sup.game, replacement)
        self.assertTrue(all(replacement.unit + ".scope" not in command for command in self.commands))

    def test_quit_retries_cleanup_without_repeating_process_or_save_teardown(self):
        self.result = "oom-kill"

        def timeout(command, **arguments):
            if "stop" in command:
                raise subprocess.TimeoutExpired(command, arguments["timeout"])
            return self.systemctl(command, **arguments)

        with mock.patch.object(self.mod.subprocess, "run", side_effect=timeout):
            self.sup.wait_game(self.game)
        self.assertIsNotNone(self.game.scope_cleanup_error)
        self.assertEqual(self.game.scope_result, "oom-kill")
        with mock.patch.object(self.mod.subprocess, "run", side_effect=self.systemctl):
            reply = self.sup.quit()
            self.game.waiter.join(3)
        self.assertTrue(reply["ok"])
        self.assertGreater(reply["within_s"], 0)
        self.assertFalse(self.game.waiter.is_alive())
        self.sup.game_ended.assert_called_once_with(self.game, -signal.SIGKILL)
        self.game.proc.wait.assert_called_once()
        self.game.jail.release.assert_called_once()
        self.assertEqual(self.game.scope_result, "oom-kill")
        self.assertEqual(self.game.kill_reason, "cancelled")
        self.assertIsNone(self.game.scope_cleanup_error)

    def test_scope_reply_budget_does_not_move_the_process_kill_deadline(self):
        self.game.started, self.game.term_at = 90.0, 100.0
        with mock.patch.object(self.mod.time, "monotonic", return_value=100.0):
            self.assertEqual(self.sup.quit_by(self.game), 101.0)
            self.assertEqual(self.sup.quit_within(self.game), 12.0)
            self.assertEqual(self.sup.quit_by(self.game), 101.0)
        self.assertEqual(self.game.kill_reason, "cancelled")

    def test_stopping_the_scope_preserves_its_oom_result(self):
        self.result = "oom-kill"
        self.game.kill_reason = None
        self.wait_game()
        self.assertEqual(self.game.scope_result, "oom-kill")
        self.assertEqual(self.sup.classify_exit(self.game, -signal.SIGKILL),
                         ("oom", "killed at MemoryMax=1024 MiB"))


class OomCount(unittest.TestCase):
    """Without a scope (--no-scope: the container harness) a game shares
    the supervisor's cgroup, whose OOM count has every earlier game's kills
    in it. The bench's hello_gl, failing to load right after its memhog was
    killed, was said to have run out of memory itself."""

    def test_counted_from_the_launch(self):
        sup = load_supervisor()
        d = tempfile.mkdtemp(prefix="cmx-oom-")
        self.addCleanup(shutil.rmtree, d, True)

        def kills(n):
            with open(os.path.join(d, "memory.events"), "w") as f:
                f.write(f"low 0\nhigh 0\nmax 3\noom 2\noom_kill {n}\noom_group_kill 0\n")
        kills(1)  # an earlier game's
        game = types.SimpleNamespace(cgroup=d, oom_kills=0, oom_base=sup.oom_kills_in(d))
        sup.Supervisor.read_oom_kills(None, game)
        self.assertEqual(game.oom_kills, 0)
        kills(2)  # this one's
        sup.Supervisor.read_oom_kills(None, game)
        self.assertEqual(game.oom_kills, 1)
        self.assertEqual(sup.oom_kills_in(os.path.join(d, "gone")), 0)
        self.assertEqual(sup.oom_kills_in(None), 0)


class GameCgroup(unittest.TestCase):
    """A game's cgroup is looked up from bwrap's pid, and systemd-run is in
    the supervisor's cgroup until it has moved into the scope. On the Pi,
    most games' memory peaks were the supervisor's own."""

    def test_only_the_scope_will_do(self):
        sup = load_supervisor()
        ours = "/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice/couchmix-supervisor.service"
        scope = "/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice/couchmix-game-12-3.scope"
        at = {"path": ours}
        fake = types.SimpleNamespace(cgroup_of=lambda pid: at["path"])
        game = types.SimpleNamespace(pid=42, unit="couchmix-game-12-3")
        self.assertIsNone(sup.Supervisor.game_cgroup(fake, game))
        at["path"] = None  # gone, or not readable
        self.assertIsNone(sup.Supervisor.game_cgroup(fake, game))
        at["path"] = scope
        self.assertEqual(sup.Supervisor.game_cgroup(fake, game), scope)
        # No scope (--no-scope): the game shares our cgroup, which is right.
        game = types.SimpleNamespace(pid=42, unit=None)
        at["path"] = ours
        self.assertEqual(sup.Supervisor.game_cgroup(fake, game), ours)


class TasksCount(unittest.TestCase):
    """What the supervisor reads for TasksMax, on a fake
    cgroup tree: refusals from pids.events' max, the peak from pids.peak,
    and where a refusal is still counted once the scope is gone."""

    def setUp(self):
        self.sup = load_supervisor()
        self.d = tempfile.mkdtemp(prefix="cmx-tasks-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.parent = os.path.join(self.d, "app.slice")
        self.ours = os.path.join(self.parent, "couchmix-supervisor.service")
        self.scope = os.path.join(self.parent, "couchmix-game-12-3.scope")
        for p in (self.ours, self.scope):
            os.makedirs(p)

    def put(self, cgroup, refused=None, peak=None, local=False):
        if refused is not None:
            with open(os.path.join(cgroup, "pids.events"), "w") as f:
                f.write(f"max {refused}\n")
        if peak is not None:
            with open(os.path.join(cgroup, "pids.peak"), "w") as f:
                f.write(f"{peak}\n")
        if local:
            with open(os.path.join(cgroup, "pids.events.local"), "w") as f:
                f.write("max 0\n")

    def game(self, **kw):
        g = dict(pid=os.getpid(), game_pid=None, unit="couchmix-game-12-3", cgroup=self.scope, tasks_refused=0,
                 tasks_where=None, tasks_base=0, tasks_peak=None, tasks_rebased=False, tasks_limit=None)
        g.update(kw)
        return types.SimpleNamespace(**g)

    def test_the_count(self):
        self.assertEqual(self.sup.tasks_refused_in(self.scope), 0)  # no file
        self.put(self.scope, refused=3)
        self.assertEqual(self.sup.tasks_refused_in(self.scope), 3)
        with open(os.path.join(self.scope, "pids.events"), "w") as f:
            f.write("max x\n")
        self.assertEqual(self.sup.tasks_refused_in(self.scope), 0)
        self.assertEqual(self.sup.tasks_refused_in(None), 0)

    def test_tasks_max_override_must_be_positive(self):
        parser = self.sup.arg_parser()
        self.assertEqual(parser.parse_args(["--tasks-max", "1"]).tasks_max, 1)
        for value in ("0", "-1"):
            with self.subTest(value=value), mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                with self.assertRaises(SystemExit):
                    parser.parse_args(["--tasks-max", value])
                self.assertIn("argument --tasks-max: expected a positive integer", err.getvalue())

    def test_the_scopes_refusals_and_peak(self):
        g = self.game()
        Path(self.scope, "pids.max").write_text("1024\n")
        self.put(self.scope, refused=0, peak=11)
        self.sup.Supervisor.read_tasks(None, g)
        self.assertEqual((g.tasks_refused, g.tasks_peak), (0, 11))
        self.put(self.scope, refused=2, peak=64)
        self.sup.Supervisor.read_tasks(None, g)
        self.assertEqual((g.tasks_refused, g.tasks_peak), (2, 64))
        shutil.rmtree(self.scope)  # gone with the game: what was read stays
        g.pid = None  # and so is its process: our own threads aren't its peak
        self.sup.Supervisor.read_tasks(None, g)
        self.assertEqual((g.tasks_refused, g.tasks_peak), (2, 64))
        self.assertEqual(self.sup.Supervisor.tasks_detail(None, g), "a new thread was refused at TasksMax=1024")

    def test_without_a_scope_counted_from_the_launch(self):
        self.put(self.ours, refused=5)  # an earlier game's, in our cgroup
        g = self.game(unit=None, cgroup=self.ours, tasks_where=self.ours, tasks_base=5)
        self.sup.Supervisor.read_tasks(None, g)
        self.assertEqual(g.tasks_refused, 0)
        # Our cgroup's peak would be ours: the game's threads instead.
        if os.path.exists("/proc/self/status"):
            self.assertGreaterEqual(g.tasks_peak, 1)
        self.put(self.ours, refused=6)
        self.sup.Supervisor.read_tasks(None, g)
        self.assertEqual(g.tasks_refused, 1)

    def test_a_game_gone_before_its_scope_was_read(self):
        # Our parent's count takes in its children's (pids.events.local):
        # from the launch, its new refusals are this game's.
        if not os.path.exists("/proc/self/mounts"):
            self.skipTest("no /proc/self/mounts")
        self.put(self.parent, refused=4, local=True)
        where = self.sup.Supervisor.tasks_fallback(None, "couchmix-game-12-3", self.ours)
        self.assertEqual(where, self.parent)
        g = self.game(cgroup=None, tasks_where=where, tasks_base=self.sup.tasks_refused_in(where))
        self.put(self.parent, refused=5)
        self.sup.Supervisor.read_tasks(None, g, ended=True)
        self.assertEqual(g.tasks_refused, 1)

    def test_the_fallback_follows_the_scope(self):
        if not os.path.exists("/proc/self/mounts"):
            self.skipTest("no /proc/self/mounts")
        S = self.sup.Supervisor
        self.assertEqual(S.tasks_fallback(None, None, self.ours), self.ours)  # no scope: ours
        self.assertIsNone(S.tasks_fallback(None, "u", None))
        # A parent whose count is its own (an older kernel) can't say.
        self.assertIsNone(S.tasks_fallback(None, "couchmix-game-12-3", self.ours))
        # The scope found under another parent (a supervisor that isn't a
        # unit beside its scopes): counted there, less what that parent had
        # counted before, but the scope's own refusals so far.
        other = os.path.join(self.d, "user.slice", "app.slice")
        scope = os.path.join(other, "couchmix-game-12-3.scope")
        os.makedirs(scope)
        self.put(other, refused=7, local=True)
        self.put(scope, refused=1, peak=12)
        g = self.game(cgroup=scope, tasks_where=None)
        S.read_tasks(None, g)
        self.assertEqual((g.tasks_where, g.tasks_base, g.tasks_refused), (other, 6, 1))
        self.put(other, refused=9)  # two more, and the scope gone before they were read
        shutil.rmtree(scope)
        S.read_tasks(None, g, ended=True)
        self.assertEqual(g.tasks_refused, 3)
        # Under a parent that counts only its own: no fallback.
        os.remove(os.path.join(other, "pids.events.local"))
        os.makedirs(scope)
        g = self.game(cgroup=scope, tasks_where=self.parent)
        S.read_tasks(None, g)
        self.assertIsNone(g.tasks_where)

    def test_the_reason(self):
        fake = types.SimpleNamespace(args=types.SimpleNamespace(tasks_max=None))
        fake.tasks_detail = lambda game: self.sup.Supervisor.tasks_detail(fake, game)
        g = self.game(tasks_refused=1)
        self.assertEqual(fake.tasks_detail(g), "a new thread was refused by the cgroup task limit")
        # An explicit override is known even if the scope disappeared before sampling.
        fake.args.tasks_max = 64
        why = self.sup.Supervisor.tasks_reason
        self.assertEqual(why(fake, g, "crashed", "signal SIGABRT"),
                         ("tasks_max", "a new thread was refused at TasksMax=64; then crashed (signal SIGABRT)",
                          "crashed"))
        self.assertEqual(why(fake, g, "crashed", "exit code 1")[0], "tasks_max")
        self.assertEqual(why(fake, g, "exited", None)[1], "a new thread was refused at TasksMax=64; then exited")
        for kept in ("oom", "quit", "cancelled", "missing_library"):
            self.assertEqual(why(fake, g, kept, "d"), (kept, "d", None))
        g.tasks_refused = 0
        self.assertEqual(why(fake, g, "crashed", "signal SIGABRT"), ("crashed", "signal SIGABRT", None))


SCOPES = os.environ.get("COUCHMIX_TEST_SCOPE") == "1"


@unittest.skipUnless(SCOPES, "needs a systemd user manager for scopes (tests/run-scope-tests.sh)")
class MemoryMax(Base):
    """The real CLI memory settings and the 15% task limit reach the game's kernel scope.

    Only the installed settings are checked: the systemd sim's parent cgroup
    can have a lower limit, so these small fake games do not prove an OOM
    boundary or allocate the budget.
    """
    scope = True

    def assert_memory_limits(self, expected):
        gid = self.install()
        mark = self.c.mark()
        reply = self.c.call("launch", game=gid)
        self.assertTrue(reply.get("ok"), reply)
        self.assertTrue(reply.get("unit"), reply)
        self.assertIsNotNone(self.c.wait_event("state", mark, 20, state="running"), self.sup.output())
        unit = reply["unit"] + ".scope"
        launch = [e for e in self.sup.events() if e["kind"] == "launch"][-1]
        self.assertEqual(launch["unit"], reply["unit"])
        self.assertEqual([a for a in launch["cmd"] if a.startswith("MemoryMax=")],
                         [f"MemoryMax={expected}"])
        self.assertEqual([a for a in launch["cmd"] if a.startswith("MemorySwapMax=")],
                         ["MemorySwapMax=0"])
        self.assertEqual([a for a in launch["cmd"] if a.startswith("TasksMax=")], ["TasksMax=15%"])
        group = subprocess.run(["systemctl", "--user", "show", unit, "--property=ControlGroup", "--value"],
                               check=True, capture_output=True, text=True, timeout=5).stdout.strip()
        self.assertTrue(group.startswith("/") and group.endswith("/" + unit), group)
        cgroup = os.path.join("/sys/fs/cgroup", group.lstrip("/"))
        with open(os.path.join(cgroup, "memory.max")) as f:
            self.assertEqual(f.read().strip(), str(expected))
        with open(os.path.join(cgroup, "memory.swap.max")) as f:
            self.assertEqual(f.read().strip(), "0")
        self.assertGreater(int(Path(cgroup, "pids.max").read_text()), 0)
        # Give the supervisor two watchdog ticks to sample the live scope.
        time.sleep(0.15)
        self.assertTrue(self.c.call("quit")["ok"])
        end = self.ended(mark)
        self.assertEqual(end["reason"], "quit")
        self.assertEqual(end["launch_id"], reply["launch_id"])
        self.assertGreater(end["memory_peak"], 0)
        record = [e for e in self.sup.events() if e["kind"] == "terminated"][-1]
        self.assertEqual(end["memory_peak"], record["memory_peak"])

    def test_default_is_three_and_a_half_gib(self):
        self.assert_memory_limits(load_supervisor().resolve_memory_max("auto"))

    def test_explicit_one_gib_overrides_the_default(self):
        self.sup.kill()
        self.sup.cmd.extend(["--memory-max", "1G"])
        self.c = self.sup.start()
        self.assert_memory_limits(1073741824)


class MemoryMaxScaling(unittest.TestCase):
    """Dynamic MemoryMax scaling across 2 GB - 32 GB RAM console variants."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load_supervisor()

    def meminfo(self, kb):
        d = tempfile.mkdtemp(prefix="meminfo-")
        self.addCleanup(shutil.rmtree, d, True)
        p = os.path.join(d, "meminfo")
        with open(p, "w") as f:
            f.write(f"MemTotal:       {kb} kB\nMemFree:        262144 kB\n")
        return p

    def test_auto_scales_for_2gb_4gb_8gb_16gb_and_32gb_boards(self):
        resolve = self.mod.resolve_memory_max
        for mib in (512, 1024, 1945, 1967, 2048, 3788, 4096, 8192, 16384, 32768):
            with self.subTest(mib=mib):
                self.assertEqual(resolve("auto", self.meminfo(mib * 1024)), (mib - 512) << 20)
        self.assertEqual(resolve("auto", "/nonexistent/meminfo"), 3758096384)

    def test_explicit_memory_max_overrides_auto(self):
        resolve = self.mod.resolve_memory_max
        two_gb = self.meminfo(1945 * 1024)
        self.assertEqual(resolve("1G", two_gb), 1 << 30)
        self.assertEqual(resolve("768M", two_gb), 768 << 20)
        self.assertEqual(resolve("3.5G", two_gb), 3758096384)
        self.assertEqual(resolve("536870912", two_gb), 536870912)


@unittest.skipUnless(SCOPES, "needs a systemd user manager for scopes (tests/run-scope-tests.sh)")
class TasksMax(Base):
    """A game's scope at its TasksMax: the fake game starts
    threads until the kernel refuses one, then aborts, hangs or plays on.
    Each ends promptly as tasks_max, never as a hang or a plain crash. Real
    scopes, so only in the systemd sim (run-scope-tests.sh). The scope
    holds the fake bwrap and its jail's first process too: the game has two
    tasks fewer than the scope."""
    scope = True
    extra = ("--tasks-max", "12", "--quit-grace", "1.5")

    def ended(self, mode, gid=None):
        gid = gid or self.install()
        set_fake_mode(self.root, mode)
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertTrue(r.get("ok"), r)
        self.assertTrue(r.get("unit"), r)  # in a scope
        term = self.c.wait_event("terminated", m, 20)
        self.assertIsNotNone(term, self.sup.output())
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        evs = self.sup.events()
        launch = [e for e in evs if e["kind"] == "launch"][-1]
        tterm = [e for e in evs if e["kind"] == "terminated"][-1]
        kills = [e for e in evs if e["kind"] == "kill" and e["t"] >= launch["t"]]
        return gid, term, tterm, kills, launch

    def assert_tasks_max(self, gid, term, tterm, kills):
        self.assertEqual(term["reason"], "tasks_max", (term, kills, self.sup.output()))
        self.assertTrue(term["detail"].startswith("a new thread was refused at TasksMax=12"), term)
        self.assertGreaterEqual(tterm["tasks_refused"], 1, tterm)
        self.assertNotIn("hang", [k["reason"] for k in kills])
        g = self.game(gid)
        self.assertEqual((g["state"], self.failures(gid)), ("installed", 1))

    def test_under_the_limit_nothing_happens(self):
        gid = self.install()
        term = self.launch_and_quit(gid, run_for=0.5)
        self.assertEqual(term["reason"], "quit")
        tterm = [e for e in self.sup.events() if e["kind"] == "terminated"][-1]
        self.assertEqual(tterm["tasks_refused"], 0)
        self.assertGreaterEqual(tterm["tasks_peak"], 3)  # bwrap, the jail's first process, the game
        self.assertLessEqual(tterm["tasks_peak"], 12)

    def test_one_that_plays_on_is_ended_with_the_reason(self):
        gid, term, tterm, kills, launch = self.ended("threads_play")
        self.assert_tasks_max(gid, term, tterm, kills)
        self.assertEqual(term["detail"], "a new thread was refused at TasksMax=12")
        self.assertEqual(tterm["tasks_peak"], 12)
        # SIGTERM, so it saved and went, as Quit does; with what the game's
        # threads were doing.
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("tasks_max", "SIGTERM")])
        self.assertEqual(len(kills[0]["diagnostics"]["threads"]["each"]), 12 - 2, kills[0])
        self.assertEqual(kills[0]["diagnostics"]["sample_status"], "ready", kills[0])
        first = [e for e in self.sup.events() if e["kind"] == "window_mapped"][-1]
        self.assertLess(kills[0]["t"] - first["t"], 2.0)  # frame 30, then within a tick
        self.assertEqual(tterm["rc"], 0)

    def test_one_that_hangs_after_is_killed_with_the_reason(self):
        gid, term, tterm, kills, launch = self.ended("threads_hang")
        self.assert_tasks_max(gid, term, tterm, kills)
        # It ignores SIGTERM in its loop: SIGKILL at --quit-grace, the
        # reason attached to the signal that emptied the scope.
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("tasks_max", "SIGTERM"),
                                                                    ("tasks_max", "SIGKILL")])
        self.assertIn("still running 1.5s after SIGTERM", term["detail"])
        self.assertAlmostEqual(kills[1]["t"] - kills[0]["t"], 1.5, delta=0.3)

    def test_one_that_aborts_at_once(self):
        gid, term, tterm, kills, launch = self.ended("threads_abort")
        self.assert_tasks_max(gid, term, tterm, kills)

    def test_refused_before_its_window_maps(self):
        # Gone within milliseconds of the refusal, often before the
        # watchdog has read the scope: the scope's parent still counts it.
        gid, term, tterm, kills, launch = self.ended("threads_at_start")
        self.assert_tasks_max(gid, term, tterm, kills)
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "window_mapped" and e["t"] > launch["t"]], [])

    def test_a_quit_meanwhile_keeps_the_reason(self):
        gid = self.install()
        set_fake_mode(self.root, "threads_hang")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if [e for e in self.sup.events() if e["kind"] == "kill"]:
                break
            time.sleep(0.02)
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.c.wait_event("terminated", m, 10)
        self.assertEqual(term["reason"], "tasks_max", term)
        kills = [e for e in self.sup.events() if e["kind"] == "kill"]
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("tasks_max", "SIGTERM"),
                                                                    ("tasks_max", "SIGKILL")])


@unittest.skipUnless(SCOPES and jail_works(), "needs a user manager for scopes, and the real jail")
class TasksMaxJail(Base):
    """The supervisor reports a kernel task refusal while starting a real game."""
    runner = "bwrap"
    scope = True
    limit = "4"

    def setUp(self):
        self.extra = ("--tasks-max", self.limit, "--quit-grace", "1.5")
        super().setUp()
    def test_ended_as_tasks_max(self):
        gid = self.install("counter", program=counter_program())
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        term = self.c.wait_event("terminated", m, 20)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "tasks_max", term)
        self.assertTrue(term["detail"].startswith(f"a new thread was refused at TasksMax={self.limit}"), term)
        evs = self.sup.events()
        launch = [e for e in evs if e["kind"] == "launch"][-1]
        kills = [e for e in evs if e["kind"] == "kill"]
        tterm = [e for e in evs if e["kind"] == "terminated"][-1]
        self.assertEqual({k["reason"] for k in kills}, {"tasks_max"}, kills)
        self.assertLess(kills[0]["t"] - launch["t"], 2.0)
        self.assertLess(tterm["t"] - kills[0]["t"], 1.5 + 0.5)
        self.assertEqual(tterm["tasks_peak"], int(self.limit))
        self.assertEqual(self.failures(gid), 1)


class GameStorage(Base):
    def test_profiles_keep_their_own_saves_and_share_game_data(self):
        gid = self.install()
        self.assertEqual(self.launch_and_quit(gid, run_for=0.3)["reason"], "quit")
        first = self.starts()[-1]["binds"]
        original = Path(first["/save"], "save.bin")
        original.write_bytes(b"player one")
        data = Path(first["/data"], "levels")
        data.write_bytes(b"bonus")
        sam = self.c.call("add_profile", name="Sam")["id"]
        self.assertTrue(self.c.call("set_profile", id=sam)["ok"])
        self.assertFalse(self.game(gid)["has_save"])
        self.assertEqual(self.game(gid)["play_count"], 0)
        self.assertEqual(self.launch_and_quit(gid, run_for=0.3)["reason"], "quit")
        second = self.starts()[-1]["binds"]
        self.assertEqual(second["/save"], self.sup.save_path(gid, sam))
        self.assertNotEqual(first["/save"], second["/save"])
        self.assertEqual(first["/data"], second["/data"])
        self.assertEqual(data.read_bytes(), b"bonus")
        self.assertEqual(original.read_bytes(), b"player one")
        clear = self.c.call("clear_save", id=gid)
        self.assertTrue(clear["ok"] and clear["had_save"], clear)
        self.assertIsNone(clear["moved_to"])
        self.assertFalse(Path(second["/save"]).exists())
        self.assertFalse(self.game(gid)["has_save"])
        self.assertTrue(self.c.call("set_profile", id="default")["ok"])
        self.assertEqual(original.read_bytes(), b"player one")
        self.assertEqual(self.game(gid)["play_count"], 1)
        self.assertTrue(self.c.call("remove", id=gid)["ok"])
        self.assertFalse(Path(first["/app"]).exists())
        self.assertEqual(self.install(), gid)
        self.assertEqual(original.read_bytes(), b"player one")
        self.assertTrue(self.game(gid)["has_save"])

    def test_profiles_share_mesa_but_keep_their_own_xdg_caches_and_saves(self):
        gid = self.install("small", {"save": {"max_bytes": 64 * 1024}})
        # Background cleanup may not have reached this profile yet. Its
        # obsolete cache must neither be mounted nor count against the limit.
        legacy = Path(self.root, "caches/default/dev/small/mesa")
        legacy.mkdir(parents=True)
        with (legacy / "old").open("wb") as f:
            f.truncate(257 << 20)
        set_fake_mode(self.root, "cache")
        self.assertEqual(self.launch_and_quit(gid, run_for=0.4)["reason"], "quit")
        mounts = self.starts()[-1]["binds"]
        self.assertFalse(Path(mounts["/var/cache/mesa"], "old").exists())
        database = Path(mounts["/var/cache/mesa"], "mesa_shader_cache_db/part0/mesa_cache.db")
        self.assertEqual(database.stat().st_size, 128 * 1024)
        private = Path(mounts["/var/cache/xdg"], "app.cache")
        self.assertEqual(private.stat().st_size, 64 * 1024)
        self.assertEqual(self.game(gid)["save"]["bytes"], len(b"fakesave"))

        sam = self.c.call("add_profile", name="Sam")["id"]
        self.assertTrue(self.c.call("set_profile", id=sam)["ok"])
        set_fake_mode(self.root, "run")
        self.assertEqual(self.launch_and_quit(gid, run_for=0.3)["reason"], "quit")
        second = self.starts()[-1]["binds"]
        self.assertEqual(second["/var/cache/mesa"], mounts["/var/cache/mesa"])
        self.assertEqual(database.stat().st_size, 128 * 1024)
        self.assertNotEqual(second["/var/cache/xdg"], mounts["/var/cache/xdg"])
        self.assertEqual(os.listdir(second["/var/cache/xdg"]), [])
        self.assertTrue(self.c.call("delete_profile", id="default")["ok"])
        self.assertFalse(private.exists())
        self.assertTrue(database.is_file())
        self.assertTrue(self.c.call("remove", id=gid)["ok"])
        self.assertFalse(database.exists())
        self.assertFalse(Path(second["/var/cache/xdg"]).exists())

    def test_a_guest_keeps_nothing_and_touches_nobodys_saves(self):
        gid = self.install()
        set_fake_mode(self.root, "cache")
        self.assertEqual(self.launch_and_quit(gid, run_for=0.4)["reason"], "quit")
        owner = self.starts()[-1]["binds"]
        before = self.game(gid)
        self.assertEqual(self.c.call("set_profile")["error"], "no_such_profile", "Guest has to be asked for")
        mark = self.c.mark()
        self.assertEqual(self.c.call("set_profile", id=None)["active"], None)
        self.assertIsNone(self.c.wait_event("profiles", mark)["active"])
        self.assertIs(self.c.call("status")["guest"], True)

        rec = self.game(gid)
        self.assertEqual((rec["has_save"], rec["save_path"], rec["last_played"], rec["play_count"]),
                         (False, None, None, 0))
        self.assertFalse(self.c.call("clear_save", id=gid)["had_save"])
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", mark, 10, state="running"))
        self.assertEqual(self.c.call("set_profile", id="default")["error"], "game")
        guest = self.starts()[-1]
        self.assertFalse({"/save", "/var/cache/xdg"} & guest["binds"].keys())
        self.assertEqual((guest["env"]["HOME"], guest["env"]["XDG_CACHE_HOME"]), ("/save", "/tmp/.cache"))
        self.assertEqual(guest["binds"]["/var/cache/mesa"], owner["/var/cache/mesa"])
        # The game's shared caches still have their limit.
        with open(Path(owner["/var/cache/mesa"], "over.bin"), "wb") as f:
            f.truncate(129 << 20)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(mark)["reason"], "quit")
        self.assertFalse(Path(owner["/var/cache/mesa"]).exists())
        self.assertFalse(self.c.events("saved", mark))
        self.assertEqual(self.game(gid)["play_count"], 0)

        self.sup.kill(signal.SIGTERM)
        self.c = self.sup.start()
        self.assertIsNone(self.c.call("profiles")["active"], "still the same Guest")
        self.assertTrue(self.c.call("set_profile", id="default")["ok"])
        after = self.game(gid)
        self.assertTrue(after["has_save"])
        self.assertEqual([after[k] for k in ("last_played", "playtime_s", "play_count")],
                         [before[k] for k in ("last_played", "playtime_s", "play_count")])

    def test_oversized_shader_cache_is_evicted_after_quit(self):
        gid = self.install()
        # Oversized Mesa evicts Mesa without wiping a healthy XDG cache.
        set_fake_mode(self.root, "cache")
        self.assertEqual(self.launch_and_quit(gid, run_for=0.4)["reason"], "quit")
        mounts = self.starts()[-1]["binds"]
        xdg_file = Path(mounts["/var/cache/xdg"], "app.cache")
        mesa_file = Path(mounts["/var/cache/mesa"], "mesa_shader_cache_db/part0/mesa_cache.db")
        self.assertTrue(xdg_file.is_file())
        self.assertTrue(mesa_file.is_file())

        set_fake_mode(self.root, "big_cache")
        self.assertEqual(self.launch_and_quit(gid, run_for=1.1)["reason"], "quit")
        self.assertFalse(Path(mounts["/var/cache/mesa"]).exists())
        self.assertTrue(xdg_file.is_file())
        self.assertTrue(self.game(gid)["has_save"])

        # Oversized XDG evicts XDG without wiping a healthy shared Mesa cache.
        set_fake_mode(self.root, "cache")
        self.assertEqual(self.launch_and_quit(gid, run_for=0.4)["reason"], "quit")
        self.assertTrue(mesa_file.is_file())
        set_fake_mode(self.root, "big_xdg_cache")
        self.assertEqual(self.launch_and_quit(gid, run_for=1.1)["reason"], "quit")
        self.assertTrue(mesa_file.is_file())
        self.assertFalse(Path(mounts["/var/cache/xdg"]).exists())
        self.assertTrue(self.game(gid)["has_save"])

        # Per-directory budgets (128 MiB each): 112 MiB Mesa + 129 MiB XDG evicts
        # only XDG; 200 MiB junk in Mesa + 60 MiB XDG evicts only Mesa (self-heals).
        with open(Path(mounts["/var/cache/mesa"], "shared.bin"), "wb") as f:
            f.truncate(112 << 20)
        Path(mounts["/var/cache/xdg"]).mkdir(parents=True, exist_ok=True)
        with open(Path(mounts["/var/cache/xdg"], "private.bin"), "wb") as f:
            f.truncate(129 << 20)
        set_fake_mode(self.root, "run")
        self.assertEqual(self.launch_and_quit(gid, run_for=0.2)["reason"], "quit")
        self.assertTrue(mesa_file.is_file())
        self.assertFalse(Path(mounts["/var/cache/xdg"]).exists())

        with open(Path(mounts["/var/cache/mesa"], "junk.bin"), "wb") as f:
            f.truncate(200 << 20)
        Path(mounts["/var/cache/xdg"]).mkdir(parents=True, exist_ok=True)
        with open(Path(mounts["/var/cache/xdg"], "healthy.bin"), "wb") as f:
            f.truncate(60 << 20)
        self.assertEqual(self.launch_and_quit(gid, run_for=0.2)["reason"], "quit")
        self.assertFalse(Path(mounts["/var/cache/mesa"]).exists())
        self.assertTrue(Path(mounts["/var/cache/xdg"], "healthy.bin").is_file())

        # When both exceed 128 MiB, both are evicted independently.
        Path(mounts["/var/cache/mesa"]).mkdir(parents=True, exist_ok=True)
        with open(Path(mounts["/var/cache/mesa"], "over.bin"), "wb") as f:
            f.truncate(129 << 20)
        with open(Path(mounts["/var/cache/xdg"], "over.bin"), "wb") as f:
            f.truncate(129 << 20)
        self.assertEqual(self.launch_and_quit(gid, run_for=0.2)["reason"], "quit")
        self.assertFalse(Path(mounts["/var/cache/mesa"]).exists())
        self.assertFalse(Path(mounts["/var/cache/xdg"]).exists())

    def test_multi_profile_and_guest_cache_isolation(self):
        gid = self.install("party", manifest={"multi_profile": True, "players": 2})
        sam = self.c.call("add_profile", name="Sam")["id"]
        set_fake_mode(self.root, "cache")
        # Default profile is active in the launcher, but Sam is primary in slot 0.
        self.assertEqual(
            self.launch_and_quit(gid, run_for=0.4, players=[{"slot": 0, "profile": sam}])["reason"], "quit"
        )
        sam_start = self.starts()[-1]
        self.assertEqual(sam_start["binds"]["/var/cache/xdg"], str(Path(self.root, "caches", sam, "dev/party/xdg")))
        self.assertEqual(sam_start["binds"]["/var/cache/mesa"], str(Path(self.root, "caches/_shared/dev/party/mesa")))
        self.assertFalse(Path(self.root, "caches/default/dev/party/xdg").exists())

        # An all-Guest session reuses shared Mesa shaders and keeps XDG in /tmp.
        self.assertEqual(
            self.launch_and_quit(gid, run_for=0.4, players=[{"slot": 0, "profile": None}])["reason"], "quit"
        )
        guest_start = self.starts()[-1]
        self.assertEqual(guest_start["binds"]["/var/cache/mesa"], sam_start["binds"]["/var/cache/mesa"])
        self.assertNotIn("/var/cache/xdg", guest_start["binds"])
        self.assertEqual(guest_start["env"]["XDG_CACHE_HOME"], "/tmp/.cache")
        self.assertFalse(Path(self.root, "caches/default/dev/party/xdg").exists())

    def test_web_game_shares_gpu_shader_cache_and_evicts_it_independently(self):
        from library import web_runtime
        from runner import architecture, web_runtime_pins as pins

        pin = pins.ASSETS[architecture.host_arch()]
        runtime = Path(self.root, "runtimes/web", f"{pins.RELEASE}-{pin['sha256'][:12]}")
        for rel in web_runtime.REQUIRED:
            target = runtime / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"#!/bin/sh\nexit 0\n" if rel in web_runtime.PROGRAMS else b"x")
            if rel in web_runtime.PROGRAMS:
                target.chmod(0o755)
        (runtime / web_runtime.MARKER).write_bytes(pin["sha256"].encode())
        tree = Path(self.root, "dev/webgame")
        tree.mkdir(parents=True)
        (tree / "index.html").write_text("<canvas></canvas>")
        (tree / "couchmix.json").write_text(json.dumps({"games": {"webgame": {"entry": "index.html"}}}))
        gid = self.c.call("dev_register", slug="webgame", title="Web Game")["id"]

        set_fake_mode(self.root, "cache")
        self.assertEqual(self.launch_and_quit(gid, run_for=0.4)["reason"], "quit")
        first = self.starts()[-1]["binds"]
        web_gpu = Path(first["/save/webdata/GPUCache"])
        self.assertEqual(web_gpu, Path(self.root, "caches/_shared/dev/webgame/web/GPUCache"))
        (web_gpu / "index").write_bytes(b"shader-cache")

        # A second profile shares the same web GPU shader cache dir.
        sam = self.c.call("add_profile", name="Sam")["id"]
        self.assertTrue(self.c.call("set_profile", id=sam)["ok"])
        set_fake_mode(self.root, "run")
        self.assertEqual(self.launch_and_quit(gid, run_for=0.3)["reason"], "quit")
        second = self.starts()[-1]["binds"]
        self.assertEqual(second["/save/webdata/GPUCache"], first["/save/webdata/GPUCache"])
        self.assertEqual((web_gpu / "index").read_bytes(), b"shader-cache")

        # So does a Guest, whose own web data goes with the game.
        self.assertTrue(self.c.call("set_profile", id=None)["ok"])
        self.assertEqual(self.launch_and_quit(gid, run_for=0.3)["reason"], "quit")
        guest = self.starts()[-1]["binds"]
        self.assertNotIn("/save", guest)
        self.assertEqual(guest["/save/webdata/GPUCache"], first["/save/webdata/GPUCache"])
        self.assertTrue(self.c.call("set_profile", id=sam)["ok"])

        # Oversized web shader cache evicts web/ without touching mesa/ or xdg/.
        mesa_file = Path(first["/var/cache/mesa"], "mesa_shader_cache_db/part0/mesa_cache.db")
        self.assertTrue(mesa_file.is_file())
        with open(web_gpu / "huge.bin", "wb") as f:
            f.truncate(129 << 20)
        self.assertEqual(self.launch_and_quit(gid, run_for=0.2)["reason"], "quit")
        self.assertFalse(web_gpu.parent.exists())
        self.assertTrue(mesa_file.is_file())

        # Deleting a profile preserves the shared web cache; removing the game retires it.
        self.assertEqual(self.launch_and_quit(gid, run_for=0.2)["reason"], "quit")
        self.assertTrue(web_gpu.is_dir())
        self.assertTrue(self.c.call("delete_profile", id="default")["ok"])
        self.assertTrue(web_gpu.is_dir())
        self.assertTrue(self.c.call("remove", id=gid)["ok"])
        self.assertFalse(web_gpu.parent.exists())

    def test_large_download_survives_relaunch_and_unreadable_data_can_be_cleared(self):
        gid = self.install(manifest={"internet": True})
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", mark, 10, state="running"))
        start = self.starts()[-1]
        self.assertEqual(start["env"]["COUCHMIX_DATA_DIR"], "/data")
        self.assertNotIn("/data", start["ro"])
        self.assertIn("--block-fd", start["flags"])
        data = start["binds"]["/data"]
        self.assertEqual(data, os.path.join(self.root, "data", "dev", "game"))
        self.assertTrue(self.c.call("home")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", mark, 10, state="paused"))
        self.assertEqual(self.c.call("set_internet", id=gid, enabled=False)["error"], "running")
        self.assertEqual(self.c.call("clear_data", id=gid)["error"], "running")
        self.assertTrue(self.c.call("resume")["ok"])
        # Check growth and the next launch with a large pack on a small test volume.
        with open(os.path.join(data, "large.pack"), "wb") as f:
            f.truncate(20 << 30)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(mark)["reason"], "quit")
        self.assertEqual(self.game(gid)["data_bytes"], 20 << 30)
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", mark, 10, state="running"))
        os.mkdir(os.path.join(data, "unreadable"), 0o000)
        self.assertEqual(self.ended(mark)["reason"], "data_too_large")
        self.assertTrue(self.game(gid)["has_data"])
        self.assertEqual(self.c.call("launch", game=gid)["reason"], "data_too_large")
        self.assertTrue(self.c.call("clear_data", id=gid)["ok"])
        self.assertTrue(self.c.call("set_internet", id=gid, enabled=False)["ok"])
        self.assertEqual(self.launch_and_quit(gid, 0.1)["reason"], "quit")
        offline = self.starts()[-1]
        self.assertIn("--unshare-net", offline["flags"])
        self.assertNotIn("--block-fd", offline["flags"])
        self.assertEqual(os.listdir(offline["binds"]["/data"]), [])



class Launch(Base):
    """Game launch, window mapping, save watching and exit through fake bwrap."""

    def test_launch_by_id_runs_the_tree_in_its_jail(self):
        gid = self.install()
        m = self.c.mark()
        term = self.launch_and_quit(gid, run_for=0.8)
        self.assertEqual((term["reason"], term["game"]), ("quit", gid))
        [a] = self.starts()
        self.assertEqual((a["binds"]["/app"], a["binds"]["/save"]), (os.path.join(self.sup.dirs["dev"], "game"), self.sup.save_path(gid)))
        self.assertIn("/app", a["ro"])
        self.assertNotIn("/save", a["ro"])
        self.assertEqual(a["cmd"], ["/app/bin/game"])
        for flag in ("--unshare-user", "--unshare-pid", "--unshare-net", "--clearenv"):
            self.assertIn(flag, a["flags"])
        self.assertNotIn("--die-with-parent", a["flags"])  # it outlives a supervisor's crash
        env = a["env"]
        self.assertEqual((env["HOME"], env["COUCHMIX_SAVE_DIR"]), ("/save", "/save"))
        self.assertNotIn("COUCHMIX_SAVE_MAX", env)
        self.assertNotIn("COUCHMIX_HEARTBEAT_FD", env)
        self.assertNotIn("COUCHMIX_CONTROL_FD", env)
        self.assertEqual(env["SDL_AUDIODRIVER"], "dummy")  # --game-env
        # The compositor observed a mapped window, so the launcher can clear its tile.
        loaded = self.c.events("loaded", m, game=gid)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["game"], gid)
        # The fake saved at frame 5 (a temp file renamed over save.bin): the
        # watcher's one saved event, once it had settled.
        self.assertEqual(self.read(self.save_file(gid)), b"fakesave")
        saved = self.c.events("saved", m, game=gid)
        self.assertEqual([e["game"] for e in saved], [gid])
        logged = [e for e in self.sup.events() if e["kind"] == "saved"]
        self.assertEqual([e["bytes"] for e in logged], [len(b"fakesave")])
        g = self.game(gid)
        self.assertEqual(g["save"]["state"], "saved")
        self.assertTrue(g["last_played"])
        self.assertEqual(g["play_count"], 1)
        launch = [e for e in self.sup.events() if e["kind"] == "launch"][-1]
        self.assertEqual(launch["save"], self.sup.save_path(gid))

    def test_a_save_as_it_quits_is_said_too(self):
        """Most games save as they quit (SDL's quit, from the SIGTERM), and
        that save is said too: a saved event once the game has gone, before
        the next launch."""
        gid = self.install()
        set_fake_mode(self.root, "save_on_quit")
        m = self.c.mark()
        self.assertEqual(self.launch_and_quit(gid, run_for=0.5)["reason"], "quit")
        self.assertEqual(self.read(self.save_file(gid)), b"quitsave")
        self.assertIsNotNone(self.c.wait_event("saved", m, 3, game=gid), self.sup.output())
        self.assertEqual([e["bytes"] for e in self.sup.events() if e["kind"] == "saved"], [len(b"quitsave")])
        # And not again: the next game starts from that save, unchanged.
        set_fake_mode(self.root, "no_save")
        m = self.c.mark()
        self.launch_and_quit(gid, run_for=0.3)
        time.sleep(0.6)
        self.assertEqual(self.c.events("saved", m), [])

    def test_the_pidfile_and_the_game_pid(self):
        """bwrap's pid, its unit, the game's pid and the jail's first
        process, as reap_stale reads them; gone with the game."""
        gid = self.install()
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        [pids] = fake_pids(self.root)
        self.assertEqual(self.sup.pidfile(), {"bwrap": r["pid"], "unit": None, "game": pids["game"],
                                              "jail": pids["jail"]})
        self.assertEqual(self.c.call("status")["pid"], r["pid"])
        ev = [e for e in self.sup.events() if e["kind"] == "game_pid"][-1]
        self.assertEqual((ev["pid"], ev["jail_pid"]), (pids["game"], pids["jail"]))
        self.c.call("quit")
        self.ended(m)
        self.assertIsNone(self.sup.pidfile())

    def test_a_kill_takes_the_whole_jail(self):
        gid = self.install()
        set_fake_mode(self.root, "stall_deaf")
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("jail") and time.monotonic() < deadline:
            time.sleep(0.05)
        [pids] = fake_pids(self.root)
        # B on the starting screen: deaf to SIGTERM, it gets SIGKILL at
        # --quit-grace.
        self.assertTrue(self.c.call("quit")["cancelled"])
        self.assertEqual(self.ended(m)["reason"], "cancelled")
        self.assertEqual([k["sig"] for k in self.sup.events() if k["kind"] == "kill"], ["SIGTERM", "SIGKILL"])
        deadline = time.monotonic() + 3
        while any(alive(p) for p in (r["pid"], pids["jail"], pids["game"])) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([p for p in (r["pid"], pids["jail"], pids["game"]) if alive(p)], [])

    def test_bwrap_killed_alone_takes_its_jail_with_it(self):
        """bwrap gone by itself (killed, as the OOM killer might) leaves its
        jail's first process and the game running, without a supervisor
        that knows them: they go with it."""
        gid = self.install()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        left = self.sup.pidfile()
        os.kill(left["bwrap"], signal.SIGKILL)
        self.assertEqual(self.ended(m)["detail"], "signal SIGKILL")
        deadline = time.monotonic() + 3
        while any(alive(p) for p in (left["jail"], left["game"])) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([p for p in (left["jail"], left["game"]) if alive(p)], [])

    def test_recently_played_first(self):
        a = self.install()
        b = self.install("other")
        self.launch_and_quit(a, run_for=0.2)
        self.assertEqual([g["id"] for g in self.c.call("library")["games"]], [a, b])
        self.launch_and_quit(b, run_for=0.2)
        self.assertEqual([g["id"] for g in self.c.call("library")["games"]], [b, a])

    def test_a_jail_that_couldnt_be_built(self):
        """bwrap's own failure, before any game: jail_failed, from its line
        in the run log. The console's trouble, not the cart's: it isn't
        made unplayable, nor counted towards repeated failures, however
        many times it happens."""
        gid = self.install()
        set_fake_mode(self.root, "jail_failed")
        for _ in range(4):  # one more than --max-failures
            m = self.c.mark()
            self.assertTrue(self.c.call("launch", game=gid)["ok"])
            term = self.ended(m)
            self.assertEqual((term["reason"], term["detail"]),
                             ("jail_failed", "the jail couldn't be set up: Creating new namespace failed: "
                                             "Operation not permitted"))
        g = self.game(gid)
        self.assertEqual(g["state"], "installed")
        self.assertEqual(self.failures(gid), 0)
        self.assertEqual([e["consecutive_failures"] for e in self.sup.events() if e["kind"] == "terminated"],
                         [0] * 4)
        set_fake_mode(self.root, "run")
        self.assertEqual(self.launch_and_quit(gid, 0.2)["reason"], "quit")

    def test_the_loaders_line_after_window_map_is_a_crash(self):
        gid = self.install()
        set_fake_mode(self.root, "crash_after_log")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("crashed", "exit code 127"))
        self.assertEqual(self.game(gid)["state"], "installed")

    def test_a_crash_is_its_signal_and_counts(self):
        gid = self.install()
        set_fake_mode(self.root, "crash")
        for _ in range(3):
            m = self.c.mark()
            self.c.call("launch", game=gid)
            term = self.ended(m)
            self.assertEqual((term["reason"], term["detail"]), ("crashed", "signal SIGSEGV"))
            self.assertEqual(term["rc"], 128 + 11)
            self.assertEqual(term["game_runtime"], "native")
            self.assertIn("tasks_peak", term)
            self.assertIn("ran_s", term)
        self.assertEqual([e["rc"] for e in self.sup.events() if e["kind"] == "terminated"], [128 + 11] * 3)
        r = self.c.call("launch", game=gid)
        self.assertEqual(r["reason"], "repeated_failures")
        self.c.call("reset_failures", game=gid)
        set_fake_mode(self.root, "run")
        self.assertEqual(self.launch_and_quit(gid, 0.2)["reason"], "quit")

    def test_a_game_that_exits_on_its_own(self):
        gid = self.install()
        set_fake_mode(self.root, "exit_early")
        m = self.c.mark()
        launch = self.c.call("launch", game=gid)
        self.assertTrue(launch["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("exited", None))
        self.assertEqual(term["launch_id"], launch["launch_id"])
        self.assertIsNone(term["memory_peak"])  # This test runs without a game scope.
        self.assertEqual(self.failures(gid), 0)

    def test_large_save_survives_quit_despite_legacy_manifest(self):
        gid = self.install("small", {"save": {"max_bytes": 0}, "exec": ["bin/game"]})
        set_fake_mode(self.root, "big_save")
        self.assertEqual(self.launch_and_quit(gid, run_for=1.1)["reason"], "quit")
        self.assertEqual(Path(self.sup.save_path(gid), "huge.bin").stat().st_size, 257 << 20)

    def test_many_save_files_survive_quit(self):
        gid = self.install()
        set_fake_mode(self.root, "many_saves")
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        last = Path(self.sup.save_path(gid), "many", "10000")
        deadline = time.monotonic() + 20
        while not last.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(last.exists())
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(mark, timeout=20)["reason"], "quit")

    def test_cant_remove_or_clear_a_running_game(self):
        gid = self.install()
        m = self.c.mark()
        self.c.call("launch", game=gid)
        self.c.wait_event("state", m, 20, state="running")
        for cmd in ("remove", "clear_save"):
            r = self.c.call(cmd, id=gid)
            self.assertEqual((r["ok"], r["error"]), (False, "running"), cmd)
        self.c.call("quit")
        self.c.wait_event("state", m, 15, state="idle")
        self.assertTrue(self.c.call("remove", id=gid)["ok"])


class SaveSync(Base):
    """Saves made durable by the supervisor (SDL games and Defold's
    sys.save don't fsync them): a save
    that settles is fsynced file by file, then its directories, on a
    thread beside the save watcher's (sync_loop), never the game's, the
    loop's or the watcher's; one written as the game quits is synced before
    terminated says it's over, but no longer than --save-sync-wait, which
    here is past --quit-grace: a game
    that has gone is left alone while it waits. COUCHMIX_TEST_FSYNC_LOG
    says what was synced, and COUCHMIX_TEST_FSYNC_GATE holds every fsync,
    as a card behind a big writeback does."""
    extra = ("--save-sync-wait", "3", "--quit-grace", "1.0")

    def sup_env(self):
        self.gate = os.path.join(self.root, "fsync-gate")
        self.fsync_log = os.path.join(self.root, "fsync.jsonl")
        self.eio = os.path.join(self.root, "fsync-eio")
        return {"COUCHMIX_TEST_FSYNC_GATE": self.gate, "COUCHMIX_TEST_FSYNC_LOG": self.fsync_log,
                "COUCHMIX_TEST_FSYNC_EIO": self.eio}

    def tearDown(self):
        if os.path.exists(self.gate):
            os.remove(self.gate)
        super().tearDown()

    def synced(self):
        try:
            with open(self.fsync_log) as f:
                return [json.loads(line) for line in f]
        except FileNotFoundError:
            return []

    def wait_kind(self, kind, timeout=10, **match):
        deadline = time.monotonic() + timeout
        while True:
            found = [e for e in self.sup.events() if e["kind"] == kind
                     and all(e.get(k) == v for k, v in match.items())]
            if found or time.monotonic() > deadline:
                return found
            time.sleep(0.05)

    def kills(self):
        return [(e["reason"], e["sig"]) for e in self.sup.events() if e["kind"] == "kill"]

    def game_ticks(self):
        return int(Path(self.root, "fake-ticks").read_text())

    def test_a_settled_save_is_synced_file_then_directories(self):
        gid = self.install()
        save_dir = self.sup.save_path(gid)
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("saved", m, 20), self.sup.output())
        [ev] = self.wait_kind("save_synced", game=gid)
        # Every directory entry from this save up to the store root must survive a power cut.
        parents = [save_dir]
        while parents[-1] != self.root:
            parents.append(os.path.dirname(parents[-1]))
        self.assertEqual((ev["files"], ev["dirs"]), (1, len(parents)), ev)
        paths = [e["path"] for e in self.synced()]
        want = [os.path.join(save_dir, "save.bin"), *parents]
        self.assertEqual([p for p in paths if p in want], want, paths)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        # Nothing new as it quit: nothing more synced.
        self.assertEqual(len(self.wait_kind("save_synced", 0.5, game=gid)), 1)

    def test_a_save_written_as_it_quits_is_synced_before_terminated(self):
        set_fake_mode(self.root, "save_on_quit")
        gid = self.install()
        save = os.path.join(self.sup.save_path(gid), "save.bin")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.5)
        self.assertEqual(self.wait_kind("save_synced", 0.3, game=gid), [], "it saves only as it quits")
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        evs = self.sup.events()
        [synced] = [e for e in evs if e["kind"] == "save_synced"]
        [term] = [e for e in evs if e["kind"] == "terminated"]
        self.assertLess(synced["t"], term["t"])
        self.assertIn(save, [e["path"] for e in self.synced() if e["t"] <= term["t"]])
        self.assertEqual(self.read(save), b"quitsave")

    def test_a_stalled_sync_holds_neither_the_game_nor_the_console(self):
        set_fake_mode(self.root, "save_sync_probe")
        gid = self.install()
        open(self.gate, "w").close()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("saved", m, 20), self.sup.output())
        time.sleep(0.3)
        # The sync waits for the card; the game plays on, pauses and
        # resumes, and the commands are answered at once.
        before = self.game_ticks()
        took = []
        for cmd in ("status", "home", "status", "resume", "status"):
            t = time.monotonic()
            self.assertTrue(self.c.call(cmd, timeout=5)["ok"], cmd)
            took.append(time.monotonic() - t)
            time.sleep(0.4)
        time.sleep(0.5)
        self.assertGreater(self.game_ticks(), before + 30, "frames went on while the sync waited")
        self.assertLess(max(took), 0.5, took)
        self.assertEqual(self.wait_kind("save_synced", 0, game=gid), [])
        self.assertEqual([e["kind"] for e in self.sup.events() if e["kind"] in ("pause", "resume")],
                         ["pause", "resume"])
        # The quit: terminated waits for the sync, up to --save-sync-wait.
        # The game went at once; the wait outlasts --quit-grace, and it's
        # still a quit: no SIGKILL, no quit_timeout, nothing counted. The
        # quit's within_s has the wait in it (couchmix-system's power-off
        # waits that long for terminated).
        r = self.c.call("quit")
        self.assertAlmostEqual(r["within_s"], 4.0, delta=0.5)  # quit grace and save sync
        self.assertEqual(self.ended(m, timeout=15)["reason"], "quit")
        evs = self.sup.events()
        [term] = [e for e in evs if e["kind"] == "terminated"]
        self.assertEqual((term["reason"], term["consecutive_failures"]), ("quit", 0), term)
        self.assertEqual(self.kills(), [("quit", "SIGTERM")])
        [kill] = [e for e in evs if e["kind"] == "kill"]
        self.assertLessEqual(term["t"] - kill["t"], r["within_s"])
        [late] = [e for e in evs if e["kind"] == "save_sync_late"]
        self.assertAlmostEqual(late["waited"], 3, delta=0.3)
        os.remove(self.gate)
        [ev] = self.wait_kind("save_synced", 5, game=gid)
        self.assertEqual(ev["files"], 1)
        self.assertGreater(ev["s"], 3)

    def test_a_sync_the_card_fails_is_said_and_done_again(self):
        """An fsync that fails (EIO, a failing card) is save_sync_failed,
        not lost; what it covered is synced again at the next sync, here
        the last, as the game quits."""
        gid = self.install()
        with open(self.eio, "w") as f:
            f.write(self.sup.save_path(gid))
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        [failed] = self.wait_kind("save_sync_failed", 20, game=gid)
        self.assertIn("Input/output error", failed["error"])
        self.assertEqual(self.wait_kind("save_synced", 0, game=gid), [])
        os.remove(self.eio)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        [ev] = self.wait_kind("save_synced", 2, game=gid)
        self.assertEqual(ev["files"], 1)

    def test_a_game_that_quits_itself_while_its_sync_waits(self):
        """Its own Quit (exit_early, at frame 12, after its save at frame
        5) while that save's sync waits for the card: it's still the
        console's game until the sync is done or --save-sync-wait is up,
        but gone. Home
        doesn't pause it; a Close game changes nothing; no signal goes to
        its reaped pids. It exited, and it isn't a failure."""
        set_fake_mode(self.root, "exit_early")
        gid = self.install()
        open(self.gate, "w").close()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("saved", m, 20), self.sup.output())
        deadline = time.monotonic() + 10
        while not fake_pids(self.root) and time.monotonic() < deadline:
            time.sleep(0.02)
        [pids] = fake_pids(self.root)
        while time.monotonic() < deadline:
            try:
                os.kill(pids["jail"], 0)
            except ProcessLookupError:
                break  # the jail has gone: bwrap's exit is moments away
            time.sleep(0.02)
        time.sleep(1.5)  # inside --save-sync-wait
        self.assertEqual([e["kind"] for e in self.sup.events() if e["kind"] in ("kill", "terminated")], [])
        r = self.c.call("home")
        self.assertEqual((r["ok"], r.get("error")), (False, "the game has ended"), r)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(m, timeout=10)["reason"], "exited")
        [term] = [e for e in self.sup.events() if e["kind"] == "terminated"]
        self.assertEqual((term["reason"], term["rc"], term["consecutive_failures"]), ("exited", 0, 0), term)
        self.assertEqual(self.kills(), [])
        self.assertEqual([e["kind"] for e in self.sup.events() if e["kind"] in ("pause", "save_sync_late")],
                         ["save_sync_late"])
        self.assertEqual(self.failures(gid), 0)


    def test_large_save_while_an_earlier_sync_waits(self):
        set_fake_mode(self.root, "big_save_late")
        gid = self.install()
        open(self.gate, "w").close()
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("saved", mark, 20), self.sup.output())
        later = self.c.mark()
        self.assertIsNotNone(self.c.wait_event("saved", later, 20), self.sup.output())
        self.assertEqual(self.wait_kind("save_synced", 0, game=gid), [])
        os.remove(self.gate)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(mark)["reason"], "quit")
        self.assertEqual(Path(self.sup.save_path(gid), "huge.bin").stat().st_size, 257 << 20)


class Pause(Base):
    """Pause and resume the entire unscoped game process group."""

    def running(self):
        gid = self.install()
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.3)
        return m, r["pid"]

    def test_pause_stops_the_whole_game_process_group(self):
        set_fake_mode(self.root, "run")
        m, bwrap = self.running()
        [pids] = fake_pids(self.root)
        everyone = (bwrap, pids["jail"], pids["game"])
        self.assertTrue(self.c.call("home")["ok"])
        deadline = time.monotonic() + 3
        while not [e for e in self.sup.events() if e["kind"] == "pause"] and time.monotonic() < deadline:
            time.sleep(0.05)
        fb = [e for e in self.sup.events() if e["kind"] == "pause"]
        self.assertEqual(len(fb), 1, self.sup.events())
        self.assertEqual(fb[0]["mode"], "sigstop")
        if os.path.isdir("/proc"):
            self.assertEqual([proc_state(p) for p in everyone], ["T"] * 3)
        time.sleep(1.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "kill"], [])
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(0.5)
        if os.path.isdir("/proc"):
            self.assertNotIn("T", [proc_state(p) for p in everyone])
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")


class UnscopedPause(Base):
    """End-to-end verification of console-style Home + SIGSTOP fallback on a
    frozen game."""
    extra = ("--quit-grace", "0.8")

    def launch_mode(self, mode):
        set_fake_mode(self.root, mode)
        gid = self.install()
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        return m, gid, r["pid"]

    def test_frozen_running_game_is_not_killed_and_home_resume_quit_work_via_sigstop_fallback(self):
        # (a) Running game silent for >2s (spin stops presenting after 30 frames ~0.5s) is NOT killed.
        m, gid, bwrap = self.launch_mode("spin")
        time.sleep(2.8)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "kill"], [])

        # Home stops a spinning game and all processes in its jail.
        [pids] = fake_pids(self.root)
        everyone = (bwrap, pids["jail"], pids["game"])
        self.assertTrue(self.c.call("home")["ok"])
        deadline = time.monotonic() + 3
        while not [e for e in self.sup.events() if e["kind"] == "pause"] and time.monotonic() < deadline:
            time.sleep(0.05)
        fb = [e for e in self.sup.events() if e["kind"] == "pause"]
        self.assertEqual(len(fb), 1, self.sup.events())
        self.assertEqual(fb[0]["mode"], "sigstop")
        if os.path.isdir("/proc"):
            self.assertEqual([proc_state(p) for p in everyone], ["T"] * 3)

        # (c) resume() after sigstop_fallback sends SIGCONT and resumes execution.
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(0.2)
        self.assertEqual(self.c.call("status")["state"], "running")
        if os.path.isdir("/proc"):
            self.assertNotIn("T", [proc_state(p) for p in everyone])

        # (d) Home again -> sigstop_fallback -> quit() on frozen game escalates cleanly to quit_timeout (SIGKILL).
        self.assertTrue(self.c.call("home")["ok"])
        deadline = time.monotonic() + 3
        while len([e for e in self.sup.events() if e["kind"] == "pause"]) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "pause"]), 2)
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.ended(m)
        self.assertEqual(term["reason"], "quit_timeout", term)
        kills = [e for e in self.sup.events() if e["kind"] == "kill"]
        self.assertEqual([(k["reason"], k["sig"]) for k in kills],
                         [("quit", "SIGTERM"), ("quit_timeout", "SIGKILL")])

class CloseFirst(Base):
    """A quit for a game with no SIGTERM handler (GLFW has
    none, so Defold's engine dies of SIGTERM unsaved): its window is closed
    instead, through wlrctl (the kit's, which tells the fake game), then
    the Q goes, and it saves and goes as on any close. It has the whole
    --quit-grace (the console's 3 s here), and SIGKILL after is still a
    quit. A game that handles SIGTERM, as SDL's does, gets it as before,
    and so does one with no window yet, or whose close wlrctl can't send."""
    extra = ("--focus", "wlrctl", "--quit-grace", "3")

    def sup_env(self):
        return {"PATH": fake_wlrctl(self.root) + os.pathsep + os.environ.get("PATH", "")}

    def kills(self):
        return [e for e in self.sup.events() if e["kind"] == "kill"]

    def closes(self):
        return [e["ok"] for e in self.sup.events() if e["kind"] == "close"]

    def running(self, mode):
        gid = self.install()
        set_fake_mode(self.root, mode)
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.3)
        return gid, m

    def test_its_window_is_closed_and_it_saves(self):
        gid, m = self.running("glfw")
        t = time.monotonic()
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertEqual(self.read(self.save_file(gid)), b"closesave")
        kills = self.kills()
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("quit", "close")])
        self.assertLess(kills[0]["t"] - t, 0.5)
        self.assertEqual(self.closes(), [True])
        self.assertIn("toplevel close app_id:couchmix-game", fake_wlrctl_calls(self.root))
        time.sleep(1.0)
        self.assertEqual(len(self.kills()), 1)
        self.assertEqual(self.failures(gid), 0)

    def test_a_slow_save_has_the_whole_quit_grace(self):
        """2.4 s to save after its close: past what --close-grace was (2 s,
        then a SIGTERM that killed it mid-save), within --quit-grace."""
        gid, m = self.running("glfw_slow")
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("quit", None))
        self.assertEqual(self.read(self.save_file(gid)), b"closesave")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "close")])

    def test_one_that_takes_no_notice_is_killed_at_the_quit_grace_as_a_quit(self):
        gid, m = self.running("glfw_deaf")
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("quit", "did not close within 3.0s"))
        kills = self.kills()
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("quit", "close"), ("quit", "SIGKILL")])
        self.assertEqual(kills[1]["detail"], "did not close within 3.0s")
        self.assertIn("threads", kills[1]["diagnostics"])  # where it was, as for any kill of a game that's stuck
        self.assertGreater(kills[1]["t"] - kills[0]["t"], 2.9)
        self.assertLess(kills[1]["t"] - kills[0]["t"], 3.6)
        self.assertFalse(os.path.exists(self.save_file(gid)), "it took no notice")
        self.assertEqual(self.failures(gid), 0)

    def test_a_wlrctl_that_hangs_is_given_up_for_sigterm(self):
        """No answer from wlrctl in a second: the close didn't go, and the
        game gets SIGTERM, with the Q, as before."""
        gid, m = self.running("glfw")
        open(os.path.join(self.root, "fake-wlrctl-hang"), "w").close()
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(m)["reason"], "quit")
        closes = [e for e in self.sup.events() if e["kind"] == "close"]
        self.assertEqual([c["ok"] for c in closes], [False])
        self.assertTrue(1.0 <= closes[0]["took"] < 1.5, closes[0])
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "SIGTERM")])
        self.assertFalse(os.path.exists(self.save_file(gid)), "SIGTERM killed it")

    def test_a_game_that_handles_sigterm_gets_it_as_before(self):
        gid, m = self.running("save_on_quit")
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertEqual(self.read(self.save_file(gid)), b"quitsave")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "SIGTERM")])
        self.assertEqual(self.closes(), [])
        self.assertEqual([c for c in fake_wlrctl_calls(self.root) if "close" in c], [])

    def test_one_with_no_window_yet_gets_sigterm_at_once(self):
        """A cancel before the first frame: nothing to close (wlrctl finds
        no window), so SIGTERM, which kills it at once, as before."""
        gid = self.install()
        set_fake_mode(self.root, "stall")  # no SIGTERM handler and no mapped window
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
        time.sleep(0.5)
        t = time.monotonic()
        self.assertTrue(self.c.call("quit").get("cancelled"))
        self.assertEqual(self.ended(m)["reason"], "cancelled")
        self.assertLess(time.monotonic() - t, 0.7)
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("cancelled", "SIGTERM")])
        self.assertEqual(self.closes(), [False])

    def test_a_paused_one_lets_go_and_closes(self):
        gid, m = self.running("glfw")
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(0.5)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertEqual(self.read(self.save_file(gid)), b"closesave")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "close")])

    def test_a_second_quit_leaves_a_closing_game_to_save(self):
        """Close game, then another quit while the game, its window already
        down, still saves (the power button, the dev tool): wlrctl would
        find no window, and the SIGTERM after it kill the game mid-save.
        It's closing already; the second quit leaves it to."""
        gid, m = self.running("glfw_gone")
        self.assertTrue(self.c.call("quit")["ok"])
        time.sleep(0.5)  # closed, and its window gone
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("quit", None))
        self.assertEqual(self.read(self.save_file(gid)), b"closesave")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "close"), ("quit", "close")])
        self.assertEqual(self.closes(), [True])
        self.assertEqual(self.failures(gid), 0)


class WindowMapping(Base):
    def test_stalled_launch_waits_for_player_cancel(self):
        gid = self.install()
        set_fake_mode(self.root, "stall")
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNone(self.c.wait_event("loaded", mark, 1.5))
        self.assertEqual(self.c.call("status")["state"], "launching")
        self.assertTrue(self.c.call("quit").get("cancelled"))
        self.assertEqual(self.ended(mark)["reason"], "cancelled")
        self.assertEqual(self.failures(gid), 0)

    def test_late_map_during_cancel_does_not_raise_or_record_a_play(self):
        gid = self.install()
        set_fake_mode(self.root, "map_after_term")
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        deadline = time.monotonic() + 5
        while not Path(self.root, "fake-waiting-for-term").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(Path(self.root, "fake-waiting-for-term").exists())
        self.assertTrue(self.c.call("quit").get("cancelled"))
        self.assertEqual(self.ended(mark)["reason"], "cancelled")
        self.assertEqual(self.c.events("loaded", mark), [])
        self.assertEqual(self.game(gid)["play_count"], 0)

    def test_slow_map_clears_the_launcher_once(self):
        gid = self.install()
        set_fake_mode(self.root, "slow_start")
        mark = self.c.mark()
        self.assertEqual(self.launch_and_quit(gid, run_for=0.2)["reason"], "quit")
        self.assertEqual(len(self.c.events("loaded", mark, game=gid)), 1)
        mapped = [row for row in self.sup.events() if row["kind"] == "window_mapped"]
        self.assertEqual(len(mapped), 1)
        self.assertGreaterEqual(mapped[0]["launch_s"], 1)
        self.assertFalse(any(file.endswith(".frames") for file in os.listdir(
            os.path.join(self.sup.dirs["results"], "runs"))))


class QuitTimeout(Base):
    """A game that doesn't exit after Quit's SIGTERM is killed at
    --quit-grace, and the kill event says what each of its threads was
    waiting in."""
    extra = ("--quit-grace", "1")

    def test_stuck_exit_is_killed_with_its_threads(self):
        gid = self.install()
        set_fake_mode(self.root, "stuck_exit")
        term = self.launch_and_quit(gid, run_for=0.3)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "quit_timeout")
        kill = [e for e in self.sup.events() if e["kind"] == "kill"][-1]
        self.assertEqual((kill["reason"], kill["sig"]), ("quit_timeout", "SIGKILL"))
        # The fake game's main thread and its worker are both asleep.
        each = kill["diagnostics"]["threads"]["each"]
        self.assertEqual(len(each), 2, kill)
        for t in each:
            name, state, wchan = t.split(" ", 2)
            self.assertEqual(state, "S", each)
            self.assertTrue(name and wchan, each)
        self.assertEqual(kill["diagnostics"]["threads"]["main"]["state"], "S", kill)

    def test_a_paused_game_on_its_way_out_isnt_resumed(self):
        """Close game on the suspended game, then Home before it has gone
        (couchmix-input sends resume for any paused state): refused, so
        the closing game never comes back in front, and it goes from
        paused to idle."""
        gid = self.install()
        set_fake_mode(self.root, "stuck_exit")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.2)
        self.assertTrue(self.c.call("home")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="paused"))
        m = self.c.mark()
        self.assertTrue(self.c.call("quit")["ok"])
        r = self.c.call("resume")
        self.assertEqual((r["ok"], r["error"]), (False, "the game is closing (quit)"))
        self.assertEqual(self.c.call("status")["state"], "paused")
        term = self.c.wait_event("terminated", m, 15)
        self.assertEqual(term["reason"], "quit_timeout")
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        self.assertEqual([e["state"] for e in self.c.events("state", m)], ["idle"])

    def test_a_quit_that_exits_records_no_threads(self):
        gid = self.install()
        self.assertEqual(self.launch_and_quit(gid, run_for=0.3)["reason"], "quit")
        kill = [e for e in self.sup.events() if e["kind"] == "kill"][-1]
        self.assertEqual((kill["reason"], kill["sig"]), ("quit", "SIGTERM"))
        self.assertNotIn("diagnostics", kill)


class StopAfterQuit(Base):
    """Stopped right after a Quit, the supervisor goes at once. Quit's
    --quit-grace timer was a thread the interpreter joined at exit: on the
    Pi the supervisor's stop took 2.4 s of a restart with a game running."""
    extra = ("--quit-grace", "5")

    def stop_takes(self):
        t = time.monotonic()
        self.sup.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.sup.proc.wait(timeout=15), 0)
        return time.monotonic() - t

    def test_after_a_quit(self):
        gid = self.install()
        self.assertEqual(self.launch_and_quit(gid, run_for=0.3)["reason"], "quit")
        self.assertLess(self.stop_takes(), 2.0)


class HangThreads(Base):
    """A stuck game's quit_timeout kill record says whose hang it was. Planetoid
    stopped drawing in the soak with nothing logged; once the
    player closes a spinning game, the kill evidence shows its main thread
    spinning in the cart, every other thread asleep."""
    extra = ("--quit-grace", "1.0")

    def test_a_game_spinning_on_the_main_thread(self):
        gid = self.install()
        set_fake_mode(self.root, "spin")  # 30 frames, then a loop that never ends
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(2.6)  # >2s spinning silently: never auto-killed while running
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.c.wait_event("terminated", m, 15)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "quit_timeout")
        kill = [e for e in self.sup.events() if e["kind"] == "kill"][-1]
        main = kill["diagnostics"]["threads"]["main"]
        self.assertEqual((main["state"], main["wchan"]), ("R", "0"), kill)
        self.assertGreater(main["cpu_s"], 0.5, kill)  # a second of spinning, at least
        self.assertEqual(kill["diagnostics"]["threads"]["states"], {"R": 1}, kill)
        self.assertEqual(len(kill["diagnostics"]["threads"]["running"]), 1, kill)


class RaiseHold(Base):
    """hold_raise: the launcher's starting screen is over the game's window,
    which maps below it, so the game is raised only once the launcher says
    "cleared", or --raise-hold after the window maps."""
    extra = ("--raise-hold", "0.4")

    def held_launch(self, gid):
        set_fake_mode(self.root, "slow_start")  # its window maps after 1 s
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertTrue(self.c.call("hold_raise")["ok"])
        st = self.c.wait_event("state", m, 20, state="running")
        self.assertIsNotNone(st, self.sup.output())
        return st

    def raised(self):
        evs = self.sup.events()
        first = [e for e in evs if e["kind"] == "window_mapped"][-1]
        after = [e for e in evs if e["t"] >= first["t"]]
        return ([e for e in after if e["kind"] == "raise"],
                [e["app_id"] for e in after if e["kind"] == "focus"])

    def test_raised_when_the_launcher_says_cleared(self):
        gid = self.install()
        self.held_launch(gid)
        self.assertEqual(self.raised(), ([], []), "held below the launcher")
        self.assertTrue(self.c.call("cleared")["ok"])
        raises, focus = self.raised()
        self.assertEqual(([r["via"] for r in raises], focus), (["cleared"], ["couchmix-game"]))
        self.assertLess(raises[0]["waited"], 0.4)
        self.assertTrue(self.c.call("cleared")["ok"], "a second one is no harm")
        time.sleep(0.5)
        self.assertEqual(len(self.raised()[0]), 1)
        self.c.call("quit")

    def test_raised_anyway_if_the_launcher_never_clears(self):
        gid = self.install()
        self.held_launch(gid)
        time.sleep(0.7)
        raises, focus = self.raised()
        self.assertEqual(([r["via"] for r in raises], focus), (["timeout"], ["couchmix-game"]))
        self.assertGreaterEqual(raises[0]["waited"], 0.4)
        self.c.call("quit")

    def test_home_before_the_raise_leaves_the_launcher_up(self):
        gid = self.install()
        self.held_launch(gid)
        self.assertTrue(self.c.call("home")["ok"])
        self.assertTrue(self.c.call("cleared")["ok"])
        raises, focus = self.raised()
        self.assertEqual(([r["via"] for r in raises], focus), (["cleared"], ["couchmix-launcher"]))
        self.c.call("quit")

    def test_without_a_hold_the_game_is_raised_when_its_window_maps(self):
        gid = self.install()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"))
        time.sleep(0.1)
        self.assertEqual(self.raised(), ([], ["couchmix-game"]))
        self.c.call("quit")

    def test_only_while_launching(self):
        r = self.c.call("hold_raise")
        self.assertEqual((r["ok"], r["error"]), (False, "no game launching (state idle)"))
        self.assertTrue(self.c.call("cleared")["ok"])

    def test_refocus_leaves_a_held_game_below(self):
        """A launcher restarted while the game waits below it for "cleared":
        the raise is still to come, from the hold."""
        gid = self.install()
        self.held_launch(gid)
        r = self.c.call("refocus")
        self.assertEqual((r["ok"], r["focused"]), (True, False))
        self.assertEqual(self.raised(), ([], []))
        self.c.call("quit")


class Refocus(Base):
    """A launcher (re)started with a game in front: labwc focused its new
    window and raised it as it mapped, so it asks for "refocus". The game
    gets the focus back only while it's still in front, decided under the
    same lock as Home, so a Home that came first keeps the menu up."""

    def focused(self, since):
        return [e["app_id"] for e in self.sup.events() if e["kind"] == "focus" and e["t"] >= since]

    def running(self):
        gid = self.install()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.1)

    def test_the_game_gets_it_back(self):
        self.running()
        t = time.monotonic()
        r = self.c.call("refocus")
        self.assertEqual((r["ok"], r["focused"]), (True, True))
        self.assertEqual(self.focused(t), ["couchmix-game"])
        self.c.call("quit")

    def test_not_after_home(self):
        self.running()
        self.assertTrue(self.c.call("home")["ok"])
        t = time.monotonic()
        r = self.c.call("refocus")
        self.assertEqual((r["ok"], r["focused"]), (True, False))
        self.assertEqual(self.focused(t), [], "the menu stays up")
        self.c.call("quit")

    def test_nothing_without_a_game(self):
        r = self.c.call("refocus")
        self.assertEqual((r["ok"], r["focused"]), (True, False))


class Playtime(Base):
    """Each library game's time in front: while the state
    is running for it, not launching, paused or suspended. In its record,
    and right to the step (a minute; 1 s here) across a supervisor that's
    killed."""
    extra = ("--playtime-step", "1")

    def running_state_seconds(self, gid):
        """Upper bound on playtime. Running is announced before accounting
        starts, and idle is announced after the last save sync and cleanup."""
        total, since = 0.0, None
        for e in self.sup.events():
            if e["kind"] != "state":
                continue
            if since is not None:
                total += e["t"] - since
                since = None
            if e["state"] == "running" and e.get("game") == gid:
                since = e["t"]
        return total

    def playtime(self, gid):
        return self.game(gid)["playtime_s"]

    def observe_running(self, seconds):
        # The status reply is under the supervisor lock, after it has
        # finished the transition that announced the running state.
        self.assertEqual(self.c.call("status")["state"], "running")
        start = time.monotonic()
        time.sleep(seconds)
        return time.monotonic() - start

    def test_running_only(self):
        gid = self.install()
        self.assertEqual(self.playtime(gid), 0)
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        before_home = self.observe_running(1.3)
        self.assertTrue(self.c.call("home")["ok"])  # Home's reply is after the write
        first = self.playtime(gid)
        self.assertLessEqual(first, self.running_state_seconds(gid))
        self.assertGreaterEqual(first, before_home)
        time.sleep(1.0)  # paused: not counted
        self.assertEqual(self.playtime(gid), first)
        m = self.c.mark()
        self.assertTrue(self.c.call("resume")["ok"])
        after_resume = self.observe_running(1.2)
        self.c.call("quit")
        self.assertEqual(self.c.wait_event("terminated", m, 15)["reason"], "quit")
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        p = self.playtime(gid)
        self.assertGreaterEqual(p - first, after_resume)
        self.assertLessEqual(p, self.running_state_seconds(gid))
        self.assertTrue(self.c.call("sync")["ok"])
        self.assertEqual([g["playtime_s"] for g in self.c.call("library")["games"]], [p])

    def test_a_crash_counts_to_the_end(self):
        gid = self.install()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        before_crash = self.observe_running(1.2)
        os.kill(self.sup.pidfile()["game"], signal.SIGKILL)
        self.assertIsNotNone(self.c.wait_event("state", m, 15, state="idle"), self.sup.output())
        self.assertEqual(self.c.events("terminated", m)[0]["detail"], "signal SIGKILL")
        p = self.playtime(gid)
        self.assertLessEqual(p, self.running_state_seconds(gid))
        self.assertGreaterEqual(p, before_crash)


class LaterSlots(Base):
    """Change player order with a game suspended:
    couchmix-input sends set_pads with later, which the supervisor keeps
    for after this game, and says in status, so the next game gets it even
    if couchmix-input has restarted or is down by then."""

    def paused(self, gid):
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.assertTrue(self.c.call("home")["ok"])

    def ended(self):
        m = self.c.mark()
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 15, state="idle"), self.sup.output())

    def slots(self, *keys):
        return {str(i): {"key": k, "connected": True} for i, k in enumerate(keys)}

    def test_kept_for_after_the_game(self):
        gid = self.install()
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-a", "1": "pad-b"})["ok"])
        self.assertIsNone(self.c.call("status")["later_slots"])
        self.paused(gid)
        r = self.c.call("set_pads", pads={"0": "pad-b", "1": "pad-a"}, later=True)
        self.assertEqual((r["ok"], r.get("later")), (True, True))
        st = self.c.call("status")
        self.assertEqual((st["slots"], st["later_slots"]), (self.slots("pad-a", "pad-b"), self.slots("pad-b", "pad-a")))
        self.ended()
        st = self.c.call("status")
        self.assertEqual((st["slots"], st["later_slots"]), (self.slots("pad-b", "pad-a"), None))
        self.launch_and_quit(gid, run_for=0.2)
        st = self.c.call("status")
        self.assertEqual((st["slots"], st["later_slots"]), (self.slots("pad-b", "pad-a"), None))

    def test_while_launching_and_after_a_cancel(self):
        gid = self.install()
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-a", "1": "pad-b"})["ok"])
        set_fake_mode(self.root, "stall")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-b"}, later=True)["ok"])
        self.ended()
        self.assertEqual(self.c.call("status")["slots"], self.slots("pad-b"))

    def test_a_plain_set_pads_clears_it(self):
        gid = self.install()
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-a", "1": "pad-b"})["ok"])
        self.paused(gid)
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-b", "1": "pad-a"}, later=True)["ok"])
        r = self.c.call("set_pads", pads={"0": "pad-c"})
        self.assertEqual((r["ok"], r["error"]), (False, "the game owns the slots while it runs"))
        self.assertIsNone(self.c.call("status")["later_slots"])
        self.ended()
        self.assertEqual(self.c.call("status")["slots"], self.slots("pad-a", "pad-b"))

    def test_with_no_game_its_for_now(self):
        r = self.c.call("set_pads", pads={"0": "pad-b", "1": "pad-a"}, later=True)
        self.assertEqual((r["ok"], r.get("later")), (True, None))
        st = self.c.call("status")
        self.assertEqual((st["slots"], st["later_slots"]), (self.slots("pad-b", "pad-a"), None))


class PadsBeforeTheGame(Base):
    """A game's pads are couchmix-input's clones, made as the state goes to
    launching. Neverball opens a pad only right after
    SDL_Init: with bwrap started at once, its SDL looked before the first
    clone was there. With couchmix-input connected (makes_pads) and pads in
    the slots, bwrap starts once pads_ready has come and its nodes are
    there, or --pads-wait (3 s here) after the launch. A fake couchmix-input
    client says pads_ready here, by hand."""
    extra = ("--pads-wait", "3")

    def setUp(self):
        super().setUp()
        self.gid = self.install()
        self.pads_dir = os.path.join(self.root, "pads")
        os.makedirs(self.pads_dir)
        self.inp = self.input_client(["pad-a", "pad-b"])

    def input_client(self, keys):
        inp = self.sup.client()
        self.assertTrue(inp.call("status", makes_pads=True)["ok"])
        self.assertTrue(inp.call("set_pads", pads={str(i): k for i, k in enumerate(keys)})["ok"])
        return inp

    def node(self, name, make=True):
        path = os.path.join(self.pads_dir, name)
        if make:
            open(path, "w").close()
        return path

    def send_launch(self):
        """The launch, its reply not waited for. -> (mark, when it was sent)."""
        m = self.c.mark()
        t = time.monotonic()
        self.c.sock.sendall(b'{"cmd": "launch", "game": "%s"}\n' % self.gid.encode())
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
        return m, t

    def reply(self, m, timeout=0):
        return self.c.wait(lambda x: x.get("reply_to") == "launch", m, timeout)

    def test_the_launch_waits_for_pads_ready(self):
        m, t = self.send_launch()
        time.sleep(0.5)
        self.assertEqual(self.starts(), [], "bwrap waits for the pads")
        self.assertIsNone(self.reply(m), "the launch is answered once bwrap has started")
        self.assertEqual(self.c.call("status")["state"], "launching")
        nodes = [self.node("event7"), self.node("event9")]
        r = self.inp.call("pads_ready", pads=[{"slot": 0, "node": nodes[0]}, {"slot": 1, "node": nodes[1]}])
        self.assertEqual((r["ok"], r["waited"]), (True, True))
        r = self.reply(m, 5)
        self.assertTrue(r and r["ok"] and r["pid"], r)
        took = time.monotonic() - t
        self.assertLess(took, 2.0, "it went once the pads were there, not at --pads-wait")
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual([e["state"] for e in self.c.events("state", m)], ["launching", "running"])
        evs = self.sup.events()
        [pads] = [e for e in evs if e["kind"] == "pads"]
        self.assertEqual((pads["ready"], pads["nodes"], pads["missing"]), (True, nodes, []))
        self.assertGreater(pads["waited"], 0.4)
        launch = [e for e in evs if e["kind"] == "launch"][-1]
        self.assertGreater(launch["t"], pads["t"])
        self.assertEqual(launch["pid"], r["pid"])
        # Too late now: nothing.
        self.assertEqual(self.inp.call("pads_ready", pads=[])["waited"], False)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertEqual(self.game(self.gid)["play_count"], 1)

    def test_a_node_udev_hasnt_made_yet(self):
        """On the console udev makes each clone's node in /dev/couchmix-pads
        a moment after couchmix-input made the clone: bwrap waits for it
        too."""
        m, t = self.send_launch()
        node = self.node("event7", make=False)
        self.assertTrue(self.inp.call("pads_ready", pads=[{"slot": 0, "node": node}])["ok"])
        time.sleep(0.4)
        self.assertEqual(self.starts(), [])
        made = time.monotonic()
        open(node, "w").close()
        r = self.reply(m, 5)
        self.assertTrue(r and r["ok"], r)
        self.assertLess(time.monotonic() - made, 1.0)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.assertEqual(len(self.starts()), 1)
        self.c.call("quit")
        self.ended(m)

    def test_a_node_the_slots_last_clone_left(self):
        """A clone's node is named for its slot (event0 for slot 0), so the
        slot's last clone's can still be there, udev's remove for it not
        run yet: bwrap waits for the node of the device pads_ready names
        (/dev/null's here, through a symlink: the test can't mknod)."""
        m, t = self.send_launch()
        node = self.node("event0")  # the last clone's: not the device
        null = os.stat("/dev/null").st_rdev
        r = self.inp.call("pads_ready", pads=[{"slot": 0, "node": node, "dev": [os.major(null), os.minor(null)]}])
        self.assertTrue(r["ok"])
        time.sleep(0.4)
        self.assertEqual(self.starts(), [])
        os.remove(node)
        os.symlink("/dev/null", node)
        r = self.reply(m, 5)
        self.assertTrue(r and r["ok"], r)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        [pads] = [e for e in self.sup.events() if e["kind"] == "pads"]
        self.assertEqual((pads["nodes"], pads["missing"]), ([node], []))
        self.c.call("quit")
        self.ended(m)

    def test_without_pads_ready_it_goes_ahead_at_the_timeout(self):
        m, t = self.send_launch()
        r = self.reply(m, 10)
        took = time.monotonic() - t
        self.assertTrue(r and r["ok"] and r["pid"], r)
        self.assertGreater(took, 2.8)
        self.assertLess(took, 4.5)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        [pads] = [e for e in self.sup.events() if e["kind"] == "pads"]
        self.assertEqual((pads["ready"], pads["nodes"]), (False, []))
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")

    def test_no_wait_without_pads_in_the_slots(self):
        self.assertTrue(self.inp.call("set_pads", pads={})["ok"])
        m, t = self.send_launch()
        r = self.reply(m, 5)
        self.assertTrue(r and r["ok"], r)
        self.assertLess(time.monotonic() - t, 1.0)
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "pads"], [])
        self.c.call("quit")
        self.ended(m)

    def test_no_wait_without_couchmix_input(self):
        """Pads in the slots, but no client that makes them: the one that
        said makes_pads went (a restart of couchmix-input, or none on this
        console). The slots stay, and a launch doesn't wait."""
        self.inp.close()
        time.sleep(0.3)  # the supervisor has seen it go
        m, t = self.send_launch()
        r = self.reply(m, 5)
        self.assertTrue(r and r["ok"], r)
        self.assertLess(time.monotonic() - t, 1.0)
        self.assertEqual(len(self.c.call("status")["slots"]), 2)
        self.c.call("quit")
        self.ended(m)

    def test_a_cancel_while_it_waits(self):
        """B on the starting screen before the pads came: the launch ends,
        cancelled, with no bwrap ever started; neither a failure nor a
        play."""
        m, t = self.send_launch()
        r = self.c.call("quit")
        self.assertEqual((r["ok"], r.get("cancelled")), (True, True), r)
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("cancelled", "cancelled while starting"))
        r = self.reply(m, 5)
        self.assertEqual((r["ok"], r["pid"], r["ended"]), (True, None, "cancelled"))
        self.assertLess(time.monotonic() - t, 2.0, "not held to --pads-wait")
        self.assertEqual([e["state"] for e in self.c.events("state", m)], ["launching", "idle"])
        self.assertEqual(self.inp.call("pads_ready", pads=[])["waited"], False)
        time.sleep(0.3)
        self.assertEqual(self.starts(), [])
        g = self.game(self.gid)
        self.assertEqual((self.failures(self.gid), g["play_count"]), (0, 0))
        self.assertTrue(self.c.call("sync")["ok"])
        evs = self.sup.events()
        self.assertEqual([(e["reason"], e["sig"], e.get("started")) for e in evs if e["kind"] == "kill"],
                         [("cancelled", None, False)])
        self.assertEqual([e for e in evs if e["kind"] in ("launch", "pads")], [])
        # And the next launch is a launch like any other.
        m, t = self.send_launch()
        self.assertTrue(self.inp.call("pads_ready", pads=[])["ok"])
        self.assertTrue(self.reply(m, 5)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")

    def in_the_way(self, n):
        """A directory where launch n's run log goes: opening it fails, as
        nothing in start_game expects. -> its path."""
        path = os.path.join(self.sup.dirs["results"], "runs", f"{n:06d}-dev-game.log")
        os.makedirs(path)
        return path

    def test_a_launch_that_goes_wrong_after_the_wait(self):
        """Something start_game didn't expect is an internal_error, and the
        launch is gone with it: the reply says so, the state goes back to
        idle, and the next launch is a launch. Not a Game left with no
        process, launching for ever, and "a game is already running" to
        every launch after it."""
        path = self.in_the_way(1)
        m, t = self.send_launch()
        self.assertTrue(self.inp.call("pads_ready", pads=[])["ok"])
        r = self.reply(m, 5)
        self.assertEqual((r and r["ok"], r and r["error"]), (False, "internal_error"), r)
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        self.assertEqual(self.starts(), [])
        self.assertEqual([e["cmd"] for e in self.sup.events() if e["kind"] == "command_crashed"], ["launch"])
        os.rmdir(path)
        m, t = self.send_launch()
        self.assertTrue(self.inp.call("pads_ready", pads=[])["ok"])
        self.assertTrue(self.reply(m, 5)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")

    def test_a_launch_that_goes_wrong_at_once(self):
        """The same with no wait (no couchmix-input): the Game is made before
        bwrap starts, and goes again."""
        self.inp.close()
        time.sleep(0.3)  # the supervisor has seen it go
        path = self.in_the_way(1)
        r = self.c.call("launch", game=self.gid)
        self.assertEqual((r["ok"], r["error"]), (False, "internal_error"), r)
        st = self.c.call("status")
        self.assertEqual((st["state"], st["game"]), ("idle", None))
        os.rmdir(path)
        self.assertEqual(self.launch_and_quit(self.gid, run_for=0.2)["reason"], "quit")

    def test_hold_raise_and_a_slow_start_while_it_waits(self):
        """The launcher's hold_raise comes as the state goes to launching,
        before bwrap. Launch timing starts when bwrap starts."""
        set_fake_mode(self.root, "slow_start")  # a second before its first window maps
        m, t = self.send_launch()
        self.assertTrue(self.c.call("hold_raise")["ok"])
        time.sleep(2.0)  # under --pads-wait, and far more than the fake's start takes
        self.assertTrue(self.inp.call("pads_ready", pads=[])["ok"])
        self.assertTrue(self.reply(m, 5)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.assertTrue(self.c.call("cleared")["ok"])
        evs = self.sup.events()
        first = [e for e in evs if e["kind"] == "window_mapped"][-1]
        self.assertGreater(first["launch_s"], 0.9)
        self.assertLess(first["launch_s"], 2.6, "counted from bwrap's start, not the launch (3 s and more)")
        self.assertEqual([e["via"] for e in evs if e["kind"] == "raise"], ["cleared"])
        self.c.call("quit")
        self.ended(m)


class PadLost(Base):
    """A pad that drops mid-game pauses the game. Its slot
    is couchmix-input's, the game's numbering: a pad that
    came mid-game took the next free one, which the supervisor's slots, the
    library's, never had."""

    def test_a_pad_that_came_mid_game_and_went(self):
        gid = self.install()
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-a"})["ok"])
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        seen = time.monotonic()
        r = self.c.call("pad_lost", key="pad-b", why="silent", slot=1, t=seen)
        self.assertEqual((r["ok"], r["paused"]), (True, True), r)
        first, = self.c.events("state", m, state="paused")
        for view in (first, self.c.call("status")):
            self.assertEqual((view["state"], view["pause_reason"]), ("paused", "pad_lost"))
            self.assertEqual(view["lost_pad"], dict(key="pad-b", slot=1, why="silent", t_seen=seen))
        self.assertEqual([(e["key"], e["slot"], e["why"]) for e in self.c.events("pad_lost", m)],
                         [("pad-b", 1, "silent")])
        self.assertTrue(self.c.call("resume")["ok"])
        self.assertNotIn("lost_pad", self.c.call("status"))
        # Without a slot, the library's slots say:
        # a pad in none of them isn't playing, and one in them is.
        self.assertEqual(self.c.call("pad_lost", key="pad-z", why="removed")["paused"], False)
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertEqual(self.c.call("pad_lost", key="pad-a", why="removed")["paused"], True)
        self.assertEqual(self.c.call("status")["lost_pad"]["slot"], 0)
        self.assertTrue(self.c.call("home")["ok"])
        status = self.c.call("status")
        self.assertEqual(status["state"], "paused")
        self.assertIsNone(status.get("pause_reason"))
        self.assertNotIn("lost_pad", status)
        self.assertTrue(self.c.call("resume")["ok"])
        self.assertTrue(self.c.call("home", pause_reason="pad_lost")["ok"])
        self.assertEqual(self.c.call("status")["pause_reason"], "pad_lost")
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")


class Logs(Base):
    """Logs that survive restarts and stay bounded, with small limits."""
    extra = ("--log-max", "40K", "--runs-keep", "5", "--runs-max-bytes", "200K",
             "--run-log-max", "100K")

    def runs(self):
        """By run number, then name: 027-old.log before 000031-x.log."""
        names = os.listdir(os.path.join(self.sup.dirs["results"], "runs"))
        return sorted(names, key=lambda n: (int(n.split("-")[0]) if n.split("-")[0].isdigit() else 0, n))

    def test_run_numbers_carry_on_across_a_restart(self):
        gid = self.install()
        self.launch_and_quit(gid, run_for=0.2)
        self.sup.kill()
        self.c = self.sup.start()
        self.launch_and_quit(gid, run_for=0.2)
        logs = [n for n in self.runs() if n.endswith(".log")]
        self.assertEqual(logs, ["000001-dev-game.log", "000002-dev-game.log"])
        launches = [e for e in self.sup.events() if e["kind"] == "launch"]
        self.assertTrue(launches[-1]["log"].endswith("000002-dev-game.log"))

    def test_the_oldest_runs_go(self):
        d = os.path.join(self.sup.dirs["results"], "runs")
        os.makedirs(d, exist_ok=True)
        for n in range(1, 31):
            for ext in (".log", ".frames"):
                with open(os.path.join(d, f"{n:03d}-old{ext}"), "wb") as f:
                    f.write(b"x" * 100)
        with open(os.path.join(d, "notes.txt"), "w") as f:
            f.write("not a run")
        self.sup.kill()
        self.c = self.sup.start()  # picks the numbering up from 30
        gid = self.install()
        m = self.c.mark()
        self.launch_and_quit(gid, run_for=0.3)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and len([n for n in self.runs() if n.endswith(".log")]) > 5:
            time.sleep(0.05)
        logs = [n for n in self.runs() if n.endswith(".log")]
        self.assertEqual(logs, ["027-old.log", "028-old.log", "029-old.log", "030-old.log", "000031-dev-game.log"])
        self.assertIn("notes.txt", self.runs(), "only runs are pruned")
        pruned = [e for e in self.sup.events() if e["kind"] == "runs_pruned"]
        self.assertEqual((pruned[-1]["oldest"], pruned[-1]["newest"]), (1, 26))
        del m

    def test_and_no_more_than_runs_max_bytes(self):
        d = os.path.join(self.sup.dirs["results"], "runs")
        os.makedirs(d, exist_ok=True)
        for n in range(1, 4):
            with open(os.path.join(d, f"{n:06d}-big.log"), "wb") as f:
                f.write(b"x" * 90 * 1024)  # 90K each: two fit in 200K
        self.sup.kill()
        self.c = self.sup.start()
        gid = self.install()
        self.launch_and_quit(gid, run_for=0.3)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and "000001-big.log" in self.runs():
            time.sleep(0.05)
        self.assertEqual([n for n in self.runs() if "big" in n], ["000002-big.log", "000003-big.log"])

    def test_events_rotate(self):
        gid = self.install()
        for _ in range(1000):
            self.c.call("status")
        self.sup.sync_log()  # the log's thread has written them all
        res = self.sup.dirs["results"]
        self.assertTrue(os.path.exists(os.path.join(res, "events.jsonl.1")))
        self.assertLessEqual(os.path.getsize(os.path.join(res, "events.jsonl")), 40 * 1024)
        self.launch_and_quit(gid, run_for=0.2)

    def test_a_chatty_games_log_is_cut_back_to_its_start(self):
        gid = self.install()
        set_fake_mode(self.root, "chatty")  # 2 KB a frame, 120 KB a second
        self.launch_and_quit(gid, run_for=3.5)
        path = [e for e in self.sup.events() if e["kind"] == "launch"][-1]["log"]
        with open(path, "rb") as f:
            log = f.read()
        self.assertTrue(log.startswith(b"fake: a chatty game\n"), log[:80])
        self.assertIn(b"couchmix-supervisor: log cut back to its first", log)
        self.assertLess(len(log), 100 * 1024 + 130 * 1024 + 64 * 1024)
        self.assertTrue([e for e in self.sup.events() if e["kind"] == "run_log_cut"])
        self.assertEqual([e["reason"] for e in self.sup.events() if e["kind"] == "terminated"], ["quit"])

class Restart(Base):
    def test_consecutive_failures_survive_restart_until_a_new_push(self):
        gid = self.install()
        set_fake_mode(self.root, "crash")
        for count in range(1, 4):
            mark = self.c.mark()
            self.assertTrue(self.c.call("launch", game=gid)["ok"])
            self.assertEqual(self.ended(mark)["reason"], "crashed")
            self.assertEqual(self.failures(gid), count)
        self.sup.kill(signal.SIGTERM)
        self.c = self.sup.start()
        refusal = self.c.call("launch", game=gid)
        self.assertEqual((refusal["ok"], refusal["reason"]), (False, "repeated_failures"))
        self.assertEqual(self.install(program=b"#!/bin/sh\n# revised build\nexit 0\n"), gid)
        self.assertEqual(self.failures(gid), 0)
        set_fake_mode(self.root, "run")
        self.assertEqual(self.launch_and_quit(gid, run_for=0.2)["reason"], "quit")

    def test_a_game_left_running_is_stopped_at_the_next_start(self):
        """A supervisor that died with a game running: the game plays on
        and the next supervisor
        sends it SIGTERM (it saves, as on a quit), from the pidfile, then
        its jail SIGKILL."""
        gid = self.install()
        set_fake_mode(self.root, "save_on_quit")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        left = self.sup.pidfile()
        self.sup.kill()
        self.assertTrue(alive(left["game"]), "a game outlives its supervisor")
        self.assertFalse(os.path.exists(self.save_file(gid)))
        self.c = self.sup.start()
        self.assertEqual([p for p in (left["bwrap"], left["jail"], left["game"]) if alive(p)], [])
        self.assertTrue(os.path.exists(self.save_file(gid)), "a SIGTERM, which it saved on, not a SIGKILL")
        self.assertEqual(self.read(self.save_file(gid)), b"quitsave")
        reaped = [e for e in self.sup.events() if e["kind"] == "reap_stale"]
        self.assertEqual([(e["pid"], e["game_pid"]) for e in reaped], [(left["bwrap"], left["game"])])
        self.assertIsNone(self.sup.pidfile())
        self.assertEqual(self.c.call("status")["state"], "idle")

    def test_a_game_left_before_its_pid_was_known_is_stopped_too(self):
        """The supervisor died moments into a launch, before bwrap said its
        jail's pid: the pidfile has bwrap's alone. The game is in bwrap's
        process group, which the next supervisor stops; bwrap's pid alone
        would leave the jail running with nothing to stop it (without a
        scope: the container harness)."""
        gid = self.install()
        set_fake_mode(self.root, "slow_info")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
        deadline = time.monotonic() + 5
        while not fake_pids(self.root) and time.monotonic() < deadline:
            time.sleep(0.05)
        left = self.sup.pidfile()
        self.assertEqual((left["game"], left["jail"]), (0, 0))
        self.sup.kill()
        [pids] = fake_pids(self.root)
        self.assertTrue(alive(pids["game"]))
        self.c = self.sup.start()
        self.assertEqual([p for p in (left["bwrap"], pids["jail"], pids["game"]) if alive(p)], [])
        reaped = [e for e in self.sup.events() if e["kind"] == "reap_stale"]
        self.assertEqual([(e["pid"], e["game_pid"]) for e in reaped], [(left["bwrap"], 0)])

    def test_sigterm_is_a_clean_stop(self):
        gid = self.install()
        self.sup.kill(signal.SIGTERM)
        self.assertEqual(self.sup.proc.returncode, 0)
        self.c = self.sup.start()
        self.assertEqual(self.game(gid)["state"], "installed")


@unittest.skipUnless(jail_works(), "needs the real jail: bwrap with user namespaces, python3-seccomp, the shim, "
                                   "and cc with SDL2 (the sim, as run-library-tests.sh starts it)")
class RealJail(Base):
    """The real bwrap, the shim and counter: an SDL2 game that counts
    its frames in /save/counter, saving every 30 frames and on quit."""
    runner = "bwrap"

    def counter(self, gid, profile="default"):
        n = read_counter(self.sup.save_path(gid, profile))
        self.assertIsNotNone(n, "no save")
        return n

    def test_a_library_game_saves_under_saves(self):
        gid = self.install("counter", program=counter_program())
        m = self.c.mark()
        term = self.launch_and_quit(gid, run_for=2.5)
        self.assertEqual(term["reason"], "quit", self.sup.output())
        first = self.counter(gid)
        self.assertGreater(first, 10)
        # The launcher receives loaded and the watcher reports the counter save.
        self.assertEqual([e["game"] for e in self.c.events("loaded", m)], [gid])
        self.assertTrue(self.c.events("saved", m, game=gid))
        g = self.game(gid)
        self.assertEqual(g["save"]["state"], "saved")
        self.launch_and_quit(gid, run_for=0.8)
        second = self.counter(gid)
        self.assertGreater(second, first)
        log = [e for e in self.sup.events() if e["kind"] == "launch"][-1]["log"]
        with open(log) as f:
            self.assertIn(f"counter: from {first}\n", f.read())

    def test_its_save_on_quit_is_said(self):
        # Under 30 frames: counter's one save is the one on quit.
        gid = self.install("counter", program=counter_program())
        m = self.c.mark()
        self.assertEqual(self.launch_and_quit(gid, run_for=0.2)["reason"], "quit")
        n = self.counter(gid)
        self.assertLess(n, 30)
        self.assertIsNotNone(self.c.wait_event("saved", m, 3, game=gid), self.sup.output())
        self.assertEqual(len(self.c.events("saved", m, game=gid)), 1)

    def test_remove_and_add_again_keeps_playing_from_the_save(self):
        gid = self.install("counter", program=counter_program())
        self.launch_and_quit(gid, run_for=1.5)
        before = self.counter(gid)
        removed = self.c.call("remove", id=gid)
        self.assertTrue(removed["ok"], removed)
        self.assertTrue(removed["save_kept"], removed)
        self.assertEqual(self.counter(gid), before)
        self.assertEqual(self.install("counter", program=counter_program()), gid)
        self.launch_and_quit(gid, run_for=0.5)
        self.assertGreater(self.counter(gid), before)

    def test_the_jail_and_its_pids(self):
        gid = self.install("counter", program=counter_program())
        self.assertTrue(self.c.call("set_internet", id=gid, enabled=False)["ok"])
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        p = self.sup.pidfile()
        self.assertEqual(p["bwrap"], r["pid"])
        self.assertEqual((parent_of(p["jail"]), parent_of(p["game"])), (p["bwrap"], p["jail"]))
        with open(f"/proc/{p['game']}/cmdline", "rb") as f:
            self.assertEqual(f.read().split(b"\0")[0], b"/app/bin/game")
        # Its own network namespace, with nothing in it but loopback (and
        # the kernel's fallback tunnels a new namespace gets, down).
        self.assertNotEqual(os.readlink(f"/proc/{p['game']}/ns/net"), os.readlink("/proc/self/ns/net"))
        with open(f"/proc/{p['game']}/net/dev") as f:
            ifaces = {line.split(":")[0].strip() for line in f.readlines()[2:]}
        self.assertIn("lo", ifaces)
        fallback_tunnels = {"tunl0", "gre0", "gretap0", "erspan0", "ip_vti0", "ip6_vti0", "sit0", "ip6tnl0", "ip6gre0"}
        self.assertLessEqual(ifaces - {"lo"}, fallback_tunnels, ifaces)
        with open(f"/proc/{p['game']}/environ", "rb") as f:
            env = dict(kv.split(b"=", 1) for kv in f.read().split(b"\0") if b"=" in kv)
        self.assertEqual((env[b"HOME"], env[b"COUCHMIX_SAVE_DIR"]), (b"/save", b"/save"))
        self.assertNotIn(b"LD_PRELOAD", env)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        deadline = time.monotonic() + 3
        while any(alive(x) for x in (p["bwrap"], p["jail"], p["game"])) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([x for x in (p["bwrap"], p["jail"], p["game"]) if alive(x)], [])

    def test_a_game_left_running_saves_as_the_next_supervisor_stops_it(self):
        """The supervisor killed with a game running: the next supervisor's SIGTERM
        is SDL's quit, so the game saves as it goes."""
        gid = self.install("counter", program=counter_program())
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        left = self.sup.pidfile()
        log = [e for e in self.sup.events() if e["kind"] == "launch"][-1]["log"]
        self.sup.kill()
        time.sleep(1.0)
        self.assertTrue(alive(left["game"]), "the game plays on without its supervisor")
        self.c = self.sup.start()
        self.assertEqual([p for p in (left["bwrap"], left["jail"], left["game"]) if alive(p)], [])
        with open(log) as f:
            quit_at = [line.split()[-1] for line in f if line.startswith("counter: quit at ")]
        self.assertEqual(len(quit_at), 1, "it saved on SDL's quit")
        self.assertEqual(self.counter(gid), int(quit_at[0]))
        self.assertIsNone(self.sup.pidfile())

    def test_bwrap_killed_alone_takes_its_jail_with_it(self):
        gid = self.install("counter", program=counter_program())
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        left = self.sup.pidfile()
        os.kill(left["bwrap"], signal.SIGKILL)
        self.assertEqual(self.ended(m)["detail"], "signal SIGKILL")
        deadline = time.monotonic() + 3
        while any(alive(p) for p in (left["jail"], left["game"])) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([p for p in (left["jail"], left["game"]) if alive(p)], [])

    def test_unscoped_pause_stops_the_game(self):
        gid = self.install("counter", program=counter_program())
        m = self.c.mark()
        self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.5)
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(3.0)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        before = self.counter(gid)
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(1.0)
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "resume"]), 1)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertGreater(self.counter(gid), before, "it played on after the pause")



if __name__ == "__main__":
    unittest.main()
