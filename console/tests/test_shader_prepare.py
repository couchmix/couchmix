#!/usr/bin/env python3
"""End-to-end supervisor tests for opt-in install-time and fallback shader preparation."""

import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
from urllib.error import HTTPError

from game_fixture import Client, stage_game
from library import catalog, web_runtime
from runner import jail as cartjail, shader_prepare as proto
from supervisor import couchmix_supervisor, dev_credentials


def _bwrap_runs():
    if not shutil.which("bwrap") or cartjail.seccomp is None:
        return False
    r = subprocess.run(["bwrap", "--unshare-user", "--unshare-pid", "--unshare-net", "--ro-bind", "/", "/",
                        "--proc", "/proc", "--dev", "/dev", "true"], capture_output=True)
    return r.returncode == 0


def custom_release_archive(slug, entry, files):
    """Build a .tar.gz release archive with custom executable/data files."""
    bundle = io.BytesIO()
    with tarfile.open(fileobj=bundle, mode="w:gz") as archive:
        entries = list(files) + [("couchmix.json", json.dumps({"games": {slug: entry}}).encode(), 0o644)]
        for path, data, mode in entries:
            payload = data.encode() if isinstance(data, str) else data
            info = tarfile.TarInfo(path)
            info.mode, info.size = mode, len(payload)
            archive.addfile(info, io.BytesIO(payload))
    return bundle.getvalue()


@unittest.skipUnless(_bwrap_runs(), "needs real bwrap with user namespaces and seccomp")
class ShaderPrepareSupervisorTests(unittest.TestCase):
    repo = "studio/arcade"
    gid = "github:" + repo + "/moon-race"
    api_repo = "https://api.github.com/repos/" + repo

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="sup-prepare-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        args = couchmix_supervisor.arg_parser().parse_args([
            "--home", tmp.name,
            "--socket", str(self.root / "game.sock"),
            "--runtime-dir", tmp.name,
            "--no-scope",
            "--focus", "none",
            "--drm", "",
            "--oom-score-adj", "0",
            "--prepare-timeout", "5.0",
            "--hardware-profile", '{"graphics":{"gles":"3.1","vulkan":"1.3"},"gpu_tier":3,"cpu_tier":2}',
        ])
        self.sup = couchmix_supervisor.Supervisor(args)
        self.responses = {
            self.api_repo: {"full_name": self.repo, "name": "arcade", "default_branch": "main",
                            "id": 123, "owner": {"id": 45}},
        }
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

    def stop_server(self, server):
        self.sup.stopping = True
        self.sup.wake_serve()
        server.join(5)
        self.assertFalse(server.is_alive())
        os.close(self.sup.wake_r)
        os.close(self.sup.wake_w)

    def open_fixture(self, request, timeout):
        url = request.full_url
        if url not in self.responses:
            raise HTTPError(url, 404, "Not Found", {}, io.BytesIO())
        data = self.responses[url]
        response = io.BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode())
        response.headers = {}
        return response

    def publish_release(self, tag, entry, files, *, slug="moon-race", keep=False, platform=None):
        platform = platform or ("web" if "entry" in entry else f"linux-{self.sup.library.store.client.arch}")
        games = {slug: {**entry, "path": f"games/{slug}"}}
        self.responses[catalog.URL] = {
            "version": 1,
            "generated_at": int(time.time()) - 60,
            "repos": [{
                "repo": self.repo, "repo_id": 123, "owner_id": 45, "ref": "b" * 40,
                "games": {slug: catalog.metadata(slug, games[slug])},
            }],
        }
        name = f"{slug}-{platform}.tar.gz"
        url = f"https://github.com/{self.repo}/releases/download/{tag}/{name}"
        self.responses[url] = custom_release_archive(slug, entry, files)
        asset = {"id": f"{tag}:{slug}", "name": name, "browser_download_url": url,
                 "size": len(self.responses[url])}
        listed = self.responses.get(self.api_repo + "/releases?per_page=100", []) if keep else []
        self.responses[self.api_repo + "/releases?per_page=100"] = [
            {"tag_name": tag, "prerelease": False, "assets": [asset]}, *listed,
        ]
        raw = f"https://raw.githubusercontent.com/{self.repo}"
        for ref in ("main", tag):
            self.responses[f"{raw}/{ref}/couchmix.json"] = {"games": games}
        return f"github:{self.repo}/{slug}"

    def install_and_wait(self, gid, cmd="download"):
        mark = self.c.mark()
        reply = self.c.call(cmd, id=gid)
        self.assertTrue(reply["ok"], reply)
        end = self.c.wait(
            lambda ev: ev.get("event") == "download" and ev.get("id") == gid
            and ev.get("state") in ("installed", "failed"),
            since=mark,
            timeout=15.0,
        )
        self.assertIsNotNone(end)
        self.assertEqual(end["state"], "installed", end)
        return mark, end

    def shared_cache(self, gid):
        return self.sup.library.store.shared_cache_dir(gid)

    def test_github_install_runs_prepare_before_installed_and_persists_caches(self):
        prep_script = """#!/bin/sh
set -e
test "$COUCHMIX_PREPARE_SHADERS" = "1"
echo "COUCHMIX_PROGRESS 1/3"
echo "vk-pipeline-v1" > "$COUCHMIX_SHADER_CACHE_DIR/vk.bin"
echo "mesa-cache-v1" > "$MESA_SHADER_CACHE_DIR/m.bin"
echo "ephemeral" > /save/should_vanish.txt
echo "COUCHMIX_PROGRESS 3/3"
echo "prepared" >> "$COUCHMIX_SHADER_CACHE_DIR/runs.log"
"""
        game_script = """#!/bin/sh
set -e
cat "$COUCHMIX_SHADER_CACHE_DIR/vk.bin" > "$COUCHMIX_SAVE_DIR/saw_vk.txt"
test ! -e "$COUCHMIX_SAVE_DIR/should_vanish.txt"
"""
        gid = self.publish_release(
            "v1.0.0",
            {"title": "Moon Race", "exec": ["bin/game"], "prepare_shaders": ["bin/prep"]},
            [("bin/game", game_script, 0o755), ("bin/prep", prep_script, 0o755)],
        )
        mark, _ = self.install_and_wait(gid)

        dl_events = self.c.events("download", mark, id=gid)
        states = [e["state"] for e in dl_events]
        self.assertIn("preparing_shaders", states)
        self.assertLess(states.index("preparing_shaders"), states.index("installed"))
        prog = [(e.get("got"), e.get("total")) for e in dl_events if e["state"] == "preparing_shaders"]
        self.assertIn((3, 3), prog)

        cache = self.shared_cache(gid)
        stamp = proto.read_stamp(cache)
        self.assertEqual(stamp["status"], "ready")
        self.assertEqual((cache / "shaders/vk.bin").read_text().strip(), "vk-pipeline-v1")
        self.assertEqual((cache / "mesa/m.bin").read_text().strip(), "mesa-cache-v1")

        # Launch uses the shared shader cache and does NOT re-run prepare.
        lmark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        term = self.c.wait_event("terminated", lmark, timeout=10)
        self.assertEqual(term["reason"], "exited", term)
        self.assertIsNotNone(self.c.wait_event("state", lmark, timeout=5, state="idle"))
        self.assertEqual(self.c.events("prepare_shaders", lmark), [])
        self.assertEqual((cache / "shaders/runs.log").read_text().splitlines(), ["prepared"])
        save_dir = self.sup.library.store.save_dir(gid)
        self.assertEqual((save_dir / "saw_vk.txt").read_text().strip(), "vk-pipeline-v1")

    def test_install_while_another_game_runs_defers_then_launch_and_mesa_upgrade_prepare(self):
        # Launch a long-running blocker game first.
        stage_game(self.root / "dev", "blocker", {"exec": ["bin/game"]}, b"#!/bin/sh\nsleep 30\n")
        blocker = self.c.call("dev_register", slug="blocker", title="Blocker", pinned=True)["id"]
        bmark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=blocker)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", bmark, timeout=10, state="running"))

        prep_script = """#!/bin/sh
set -e
echo "COUCHMIX_PROGRESS 1/2"
echo "compiled" >> "$COUCHMIX_SHADER_CACHE_DIR/runs.log"
echo "COUCHMIX_PROGRESS 2/2"
"""
        gid = self.publish_release(
            "v1.0.0",
            {"title": "Moon Race", "exec": ["bin/game"], "prepare_shaders": ["bin/prep"]},
            [("bin/game", "#!/bin/sh\nexit 0\n", 0o755), ("bin/prep", prep_script, 0o755)],
        )
        self.install_and_wait(gid)
        cache = self.shared_cache(gid)
        stamp = proto.read_stamp(cache)
        self.assertEqual(stamp["status"], "deferred")
        self.assertEqual(stamp["reason"], "game_running")
        self.assertFalse((cache / "shaders/runs.log").exists())

        # Quit blocker, then launch Moon Race -> fallback launch prepare runs!
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", bmark, timeout=10, state="idle"))

        lmark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        term = self.c.wait_event("terminated", lmark, timeout=10)
        self.assertEqual(term["reason"], "exited", term)
        self.assertIsNotNone(self.c.wait_event("state", lmark, timeout=5, state="idle"))
        prep_events = self.c.events("prepare_shaders", lmark, game=gid)
        self.assertTrue(any(e["state"] == "preparing_shaders" for e in prep_events), prep_events)
        self.assertEqual(prep_events[-1]["state"], "ready")
        self.assertEqual(proto.read_stamp(cache)["status"], "ready")
        self.assertEqual(len((cache / "shaders/runs.log").read_text().splitlines()), 1)

        # Simulate OS Mesa upgrade -> next launch re-prepares automatically!
        self.sup.mesa_fingerprint = "mesa-upgraded-v2"
        mmark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertEqual(self.c.wait_event("terminated", mmark, timeout=10)["reason"], "exited")
        self.assertIsNotNone(self.c.wait_event("state", mmark, timeout=5, state="idle"))
        self.assertEqual(proto.read_stamp(cache)["mesa_id"], "mesa-upgraded-v2")
        self.assertEqual(len((cache / "shaders/runs.log").read_text().splitlines()), 2)

    def test_skip_prepare_during_install_and_launch_and_quit_defers(self):
        slow_prep = """#!/bin/sh
echo "COUCHMIX_PROGRESS 1/10"
echo "started" >> "$COUCHMIX_SHADER_CACHE_DIR/runs.log"
sleep 30
"""
        gid = self.publish_release(
            "v1.0.0",
            {"title": "Slow Prep", "exec": ["bin/game"], "prepare_shaders": ["bin/prep"]},
            [("bin/game", "#!/bin/sh\nexit 0\n", 0o755), ("bin/prep", slow_prep, 0o755)],
        )
        mark = self.c.mark()
        self.assertTrue(self.c.call("download", id=gid)["ok"])
        ev = self.c.wait(lambda e: e.get("event") == "download" and e.get("id") == gid
                         and e.get("state") == "preparing_shaders"
                         and e.get("got") == 1 and e.get("total") == 10, since=mark, timeout=3.0)
        self.assertIsNotNone(ev)
        self.assertEqual(self.c.call("status")["preparing_shaders"], gid)
        skip = self.c.call("skip_prepare", id=gid)
        self.assertTrue(skip["ok"] and skip["skipped"], skip)
        done = self.c.wait(lambda e: e.get("event") == "download" and e.get("id") == gid
                           and e.get("state") == "installed", since=mark, timeout=10)
        self.assertIsNotNone(done)
        cache = self.shared_cache(gid)
        self.assertEqual(proto.read_stamp(cache)["status"], "skipped")

        # Launch does NOT retry a skipped stamp for the same version.
        lmark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertEqual(self.c.wait_event("terminated", lmark, timeout=10)["reason"], "exited")
        self.assertIsNotNone(self.c.wait_event("state", lmark, timeout=5, state="idle"))
        self.assertEqual(self.c.events("prepare_shaders", lmark), [])

        # Force deferred state -> quit during launch-time prepare cancels launch AND defers stamp.
        rec = self.sup.library.store.game(gid)
        proto.write_stamp(cache, asset_id=rec["asset_id"], mesa_id=self.sup.mesa_fingerprint,
                          web_runtime_id=None, status="deferred", reason="test")
        qmark = self.c.mark()
        result_box = []
        t = threading.Thread(target=lambda: result_box.append(self.c.call("launch", game=gid)))
        t.start()
        self.assertIsNotNone(self.c.wait(
            lambda e: e.get("event") == "prepare_shaders" and e.get("state") == "preparing_shaders"
            and e.get("got") == 1 and e.get("total") == 10,
            since=qmark, timeout=3.0,
        ))
        # Use a second client connection for concurrent quit while launch waits on reply.
        c2 = Client(str(self.root / "game.sock"))
        self.addCleanup(c2.close)
        self.assertTrue(c2.call("quit")["ok"])
        t.join(10)
        self.assertEqual(result_box[0]["ended"], "cancelled")
        self.assertEqual(proto.read_stamp(cache)["status"], "deferred")
        self.assertEqual(proto.read_stamp(cache)["reason"], "cancelled")

        # Now launch again and call skip_prepare -> launch proceeds into game and marks skipped!
        smark = self.c.mark()
        result_box2 = []
        t2 = threading.Thread(target=lambda: result_box2.append(self.c.call("launch", game=gid)))
        t2.start()
        self.assertIsNotNone(self.c.wait(
            lambda e: e.get("event") == "prepare_shaders" and e.get("state") == "preparing_shaders",
            since=smark, timeout=10,
        ))
        self.assertTrue(c2.call("skip_prepare", id=gid)["skipped"])
        t2.join(10)
        self.assertTrue(result_box2[0]["ok"], result_box2[0])
        self.assertNotIn("ended", result_box2[0])
        self.assertEqual(self.c.wait_event("terminated", smark, timeout=10)["reason"], "exited")
        self.assertIsNotNone(self.c.wait_event("state", smark, timeout=5, state="idle"))
        self.assertEqual(proto.read_stamp(cache)["status"], "skipped")

    def test_launch_preempts_other_game_install_prepare(self):
        stage_game(self.root / "dev", "quick", {"exec": ["bin/game"]}, b"#!/bin/sh\nexit 0\n")
        quick = self.c.call("dev_register", slug="quick", title="Quick", pinned=True)["id"]
        gid = self.publish_release(
            "v1.0.0",
            {"title": "Slow Prep", "exec": ["bin/game"], "prepare_shaders": ["bin/prep"]},
            [("bin/game", "#!/bin/sh\nexit 0\n", 0o755),
             ("bin/prep", "#!/bin/sh\necho 'COUCHMIX_PROGRESS 1/5'\nsleep 30\n", 0o755)],
        )
        mark = self.c.mark()
        self.assertTrue(self.c.call("download", id=gid)["ok"])
        self.assertIsNotNone(self.c.wait(
            lambda e: e.get("event") == "download" and e.get("id") == gid and e.get("state") == "preparing_shaders",
            since=mark, timeout=10,
        ))
        # Launching another game preempts the install-time prepare cleanly.
        lmark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=quick)["ok"])
        self.assertEqual(self.c.wait_event("terminated", lmark, timeout=10)["reason"], "exited")
        self.assertIsNotNone(self.c.wait_event("state", lmark, timeout=5, state="idle"))
        done = self.c.wait(lambda e: e.get("event") == "download" and e.get("id") == gid
                           and e.get("state") == "installed", since=mark, timeout=10)
        self.assertIsNotNone(done)
        stamp = proto.read_stamp(self.shared_cache(gid))
        self.assertEqual(stamp["status"], "deferred")
        self.assertEqual(stamp["reason"], "preempted")

    def test_failed_and_timed_out_prepare_are_non_fatal_and_do_not_retry_until_update(self):
        gid = self.publish_release(
            "v1.0.0",
            {"title": "Broken Prep", "exec": ["bin/game"], "prepare_shaders": ["bin/prep"]},
            [("bin/game", "#!/bin/sh\nexit 0\n", 0o755),
             ("bin/prep", "#!/bin/sh\necho 'boom' >&2\nexit 7\n", 0o755)],
        )
        self.install_and_wait(gid)
        cache = self.shared_cache(gid)
        stamp = proto.read_stamp(cache)
        self.assertEqual(stamp["status"], "failed")
        self.assertEqual(stamp["reason"], "exit_7")

        # Launch does not loop-retry the failed prepare.
        lmark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertEqual(self.c.wait_event("terminated", lmark, timeout=10)["reason"], "exited")
        self.assertIsNotNone(self.c.wait_event("state", lmark, timeout=5, state="idle"))
        self.assertEqual(self.c.events("prepare_shaders", lmark), [])

        # Timeout test on update (v2.0.0)
        self.sup.args.prepare_timeout = 0.6
        self.publish_release(
            "v2.0.0",
            {"title": "Broken Prep", "exec": ["bin/game"], "prepare_shaders": ["bin/prep"]},
            [("bin/game", "#!/bin/sh\nexit 0\n", 0o755),
             ("bin/prep", "#!/bin/sh\nsleep 30\n", 0o755)],
            keep=True,
        )
        with mock.patch("library.github.time", wraps=time) as clock:
            clock.time.return_value = time.time() + 3600
            self.install_and_wait(gid, cmd="update")
        stamp2 = proto.read_stamp(cache)
        self.assertEqual(stamp2["status"], "failed", stamp2)
        self.assertEqual(stamp2["reason"], "timeout", stamp2)

    def test_dev_launch_skips_auto_prepare_and_rpc_and_development_prepare_work(self):
        tree = stage_game(self.root / "dev", "devprep",
                          {"exec": ["bin/game"], "prepare_shaders": ["bin/prep"]},
                          b"#!/bin/sh\nexit 0\n")
        prep = tree / "bin/prep"
        prep.write_text("#!/bin/sh\necho 'COUCHMIX_PROGRESS 1/1'\necho 'dev-ok' > \"$COUCHMIX_SHADER_CACHE_DIR/ok\"\necho 'stats-line'\n")
        prep.chmod(0o755)
        gid = self.c.call("dev_register", slug="devprep", title="Dev Prep", pinned=True)["id"]

        # Normal dev launch does not auto-run prepare.
        lmark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertEqual(self.c.wait_event("terminated", lmark, timeout=10)["reason"], "exited")
        self.assertIsNotNone(self.c.wait_event("state", lmark, timeout=5, state="idle"))
        self.assertIsNone(proto.read_stamp(self.shared_cache(gid)))

        # Direct prepare_shaders RPC runs prepare and returns log & status.
        res = self.c.call("prepare_shaders", id=gid, show_stats=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["status"], "ready")
        self.assertTrue(res["ran"])
        self.assertIn("stats-line", res["log"])
        self.assertEqual((self.shared_cache(gid) / "shaders/ok").read_text().strip(), "dev-ok")

        # Restricted development op="prepare" works for authorized credentials.
        with mock.patch.object(self.sup.development, "authorized", return_value=True):
            c_dev = Client(str(self.root / "game.sock"))
            self.addCleanup(c_dev.close)
            self.assertTrue(c_dev.call("development", op="attach", credential="cred-1")["ok"])
            dres = c_dev.call("development", op="prepare", id=gid, show_stats=True)
            self.assertTrue(dres["ok"], dres)
            self.assertEqual(dres["status"], "ready")
            self.assertIn("stats-line", dres["log"])

    def test_web_game_without_prepare_bridge_skips_without_stamp(self):
        gid = self.publish_release(
            "v1.0.0",
            {"title": "Web Shaders", "entry": "index.html", "prepare_shaders": "prepare.html"},
            [("index.html", "<canvas></canvas>", 0o644),
             ("prepare.html", "<canvas></canvas>", 0o644)],
        )
        # Stub web_runtime install/lookup to a runtime missing prepare.cjs.
        fake_rt = self.root / "runtimes/web-runtime-legacy-aaaaaaaaaaaa"
        (fake_rt / "resources/app").mkdir(parents=True)
        with mock.patch.object(self.sup.library.store, "ensure_web_runtime", return_value=fake_rt), \
                mock.patch.object(self.sup.library.store, "web_runtime", return_value=fake_rt):
            self.assertFalse(web_runtime.supports_prepare(fake_rt))
            self.install_and_wait(gid)
        self.assertIsNone(proto.read_stamp(self.shared_cache(gid)))

    def test_itch_install_runs_prepare_shaders_before_installed_and_done(self):
        itch = self.sup.library.itch
        gid = "itch:4242"
        install_dir = self.root / "games/itch/4242/release-1"
        (install_dir / "bin").mkdir(parents=True)
        (install_dir / "bin/game").write_text("#!/bin/sh\nexit 0\n")
        (install_dir / "bin/game").chmod(0o755)
        (install_dir / "bin/prep").write_text(
            "#!/bin/sh\necho 'COUCHMIX_PROGRESS 1/2'\n"
            "echo 'itch-ok' > \"$COUCHMIX_SHADER_CACHE_DIR/itch.bin\"\n"
            "echo 'COUCHMIX_PROGRESS 2/2'\n"
        )
        (install_dir / "bin/prep").chmod(0o755)
        (install_dir / "couchmix.json").write_text(json.dumps({"games": {
            "itch-game": {"title": "Itch Game", "exec": ["bin/game"], "prepare_shaders": ["bin/prep"]},
        }}))

        def fake_games_install(player, link, build, expected, **kw):
            from library.registry import directory_record
            rec = directory_record(gid, install_dir, title="Itch Game", tag="1.0",
                                   asset_id="itch-build-1", expected_slug="itch-game")
            with self.sup.library.store.db:
                self.sup.library.store._upsert(rec)
            return {"id": gid, "title": "Itch Game"}

        sent = []
        conn = self.sup.clients[0]
        op = types.SimpleNamespace(
            conn=conn, gid=gid, name="a" * 16, action="install", expected=None, previous=None,
            profile=self.sup.library.store.active, epoch=itch.epoch, revision=None,
            downloading=False, signal=threading.Event(),
        )
        itch.active = op
        with mock.patch.object(itch.games, "install", side_effect=fake_games_install), \
                mock.patch.object(self.sup, "reply", side_effect=lambda c, msg, **k: sent.append(msg)), \
                mock.patch.object(itch, "_valid", return_value=True), \
                mock.patch.object(itch, "_check", return_value=None):
            itch._install(op, None, None, {})

        states = [m.get("state") for m in sent if m.get("event") == "download"]
        self.assertIn("preparing_shaders", states)
        self.assertLess(states.index("preparing_shaders"), states.index("installed"))
        self.assertTrue(any(m.get("event") == "itch" and m.get("state") == "done" for m in sent))
        cache = self.shared_cache(gid)
        self.assertEqual(proto.read_stamp(cache)["status"], "ready")
        self.assertEqual((cache / "shaders/itch.bin").read_text().strip(), "itch-ok")

    def test_launch_prepare_enospc_and_exceptions_never_abort_launch(self):
        gid = self.publish_release(
            "v1.0.0",
            {"title": "Resilient", "exec": ["bin/game"], "prepare_shaders": ["bin/prep"]},
            [("bin/game", "#!/bin/sh\nexit 0\n", 0o755),
             ("bin/prep", "#!/bin/sh\nexit 0\n", 0o755)],
        )
        self.install_and_wait(gid)
        cache = self.shared_cache(gid)
        rec = self.sup.library.store.game(gid)

        # Case 1: ENOSPC on stamp write during launch-time prepare still launches the game.
        proto.write_stamp(cache, asset_id=rec["asset_id"], mesa_id=self.sup.mesa_fingerprint,
                          web_runtime_id=None, status="deferred", reason="test")
        lmark = self.c.mark()
        with mock.patch("runner.shader_prepare.write_stamp", side_effect=OSError(28, "No space left on device")):
            reply = self.c.call("launch", game=gid)
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(self.c.wait_event("terminated", lmark, timeout=10)["reason"], "exited")
        self.assertIsNotNone(self.c.wait_event("state", lmark, timeout=5, state="idle"))

        # Case 2: Unexpected exception inside prepare_shaders still launches the game.
        lmark2 = self.c.mark()
        with mock.patch.object(self.sup, "prepare_shaders", side_effect=RuntimeError("boom")):
            reply2 = self.c.call("launch", game=gid)
        self.assertTrue(reply2["ok"], reply2)
        self.assertEqual(self.c.wait_event("terminated", lmark2, timeout=10)["reason"], "exited")
        self.assertIsNotNone(self.c.wait_event("state", lmark2, timeout=5, state="idle"))

    def test_unbounded_newline_free_stdout_stays_capped_and_parses_progress(self):
        flood_prep = """#!/usr/bin/python3
import sys
# Write 4 MiB with zero newlines, then a progress line and tail marker.
chunk = b"A" * 65536
for _ in range(64):
    sys.stdout.buffer.write(chunk)
sys.stdout.buffer.write(b"\\nCOUCHMIX_PROGRESS 2/2\\nTAIL_STATS_OK\\n")
sys.stdout.buffer.flush()
"""
        gid = self.publish_release(
            "v1.0.0",
            {"title": "Flood Prep", "exec": ["bin/game"], "prepare_shaders": ["bin/prep"]},
            [("bin/game", "#!/bin/sh\nexit 0\n", 0o755),
             ("bin/prep", flood_prep, 0o755)],
        )
        mark, _ = self.install_and_wait(gid)
        prog = [(e.get("got"), e.get("total"))
                for e in self.c.events("download", mark, id=gid) if e["state"] == "preparing_shaders"]
        self.assertIn((2, 2), prog)

        res = self.c.call("prepare_shaders", id=gid, force=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["status"], "ready")
        self.assertLessEqual(len(res["log"].encode("utf-8")), 64 * 1024 + 128)
        self.assertIn("earlier output truncated", res["log"])
        self.assertIn("TAIL_STATS_OK", res["log"])

        # force=False skips when stamp is already ready.
        res2 = self.c.call("prepare_shaders", id=gid, force=False)
        self.assertTrue(res2["ok"], res2)
        self.assertFalse(res2["ran"])
        self.assertEqual(res2["status"], "ready")

    def test_dev_agent_prepare_hop_end_to_end(self):
        import sys
        from game_fixture import CONSOLE
        tree = stage_game(self.root / "dev", "agentprep",
                          {"exec": ["bin/game"], "prepare_shaders": ["bin/prep"]},
                          b"#!/bin/sh\nexit 0\n")
        prep = tree / "bin/prep"
        prep.write_text("#!/bin/sh\necho 'agent-stats-line'\n")
        prep.chmod(0o755)
        gid = self.c.call("dev_register", slug="agentprep", title="Agent Prep", pinned=True)["id"]

        env = {**os.environ, "COUCHMIX_SOCKET": str(self.root / "game.sock"), "HOME": str(self.root)}
        req = json.dumps({"id": 7, "op": "prepare", "game": gid, "show_stats": True}) + "\n"
        with mock.patch.object(self.sup.development, "authorized", return_value=True):
            proc = subprocess.run(
                [sys.executable, "-I", str(Path(CONSOLE) / "supervisor/dev_agent.py"), "cred-agent"],
                input=req, capture_output=True, text=True, env=env, timeout=15,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        frames = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(frames), 1, frames)
        self.assertEqual(frames[0]["r"], 7)
        self.assertTrue(frames[0]["ok"], frames[0])
        self.assertEqual(frames[0]["status"], "ready")
        self.assertIn("agent-stats-line", frames[0]["log"])

    def test_restricted_parental_denies_prepare_and_skip(self):
        gid = self.publish_release(
            "v1.0.0",
            {"title": "Adult Game", "exec": ["bin/game"], "prepare_shaders": ["bin/prep"]},
            [("bin/game", "#!/bin/sh\nexit 0\n", 0o755),
             ("bin/prep", "#!/bin/sh\nexit 0\n", 0o755)],
        )
        self.install_and_wait(gid)
        with mock.patch.object(self.sup.parental, "visible", return_value=False):
            r1 = self.c.call("prepare_shaders", id=gid)
            self.assertFalse(r1["ok"])
            self.assertEqual(r1["error"], "parent_required")
            r2 = self.c.call("skip_prepare", id=gid)
            self.assertFalse(r2["ok"])
            self.assertEqual(r2["error"], "parent_required")

    def test_disk_full_cache_too_large_and_play_eviction_invalidates_stamp(self):
        gid = self.publish_release(
            "v1.0.0",
            {"title": "Cap Test", "exec": ["bin/game"], "prepare_shaders": ["bin/prep"]},
            [("bin/game", "#!/bin/sh\nexit 0\n", 0o755),
             ("bin/prep", "#!/bin/sh\necho 'x' > \"$COUCHMIX_SHADER_CACHE_DIR/blob\"\n", 0o755)],
        )
        # Disk full pre-check defers cleanly without running prepare.
        with mock.patch("supervisor.shader_prepare.below_reserve", return_value=True):
            self.install_and_wait(gid)
        cache = self.shared_cache(gid)
        self.assertEqual(proto.read_stamp(cache)["status"], "deferred")
        self.assertEqual(proto.read_stamp(cache)["reason"], "disk_full")
        self.assertFalse((cache / "shaders/blob").exists())

        # Oversized cache written during prepare gets evicted and marks failed/cache_too_large.
        with mock.patch("supervisor.shader_prepare.cache_over", return_value="engine shader cache over 128 MiB"):
            res = self.c.call("prepare_shaders", id=gid, force=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["reason"], "cache_too_large")
        self.assertFalse((cache / "shaders/blob").exists())

        # Normal prepare succeeds -> play exit evicting shared cache invalidates prepared.json.
        res2 = self.c.call("prepare_shaders", id=gid, force=True)
        self.assertEqual(res2["status"], "ready")
        self.assertIsNotNone(proto.read_stamp(cache))

        def evict_shaders(path, cap, label="shader cache"):
            return "engine shader cache over limit" if str(path).endswith("/shaders") else None

        lmark = self.c.mark()
        with mock.patch.object(couchmix_supervisor, "cache_over", side_effect=evict_shaders):
            self.assertTrue(self.c.call("launch", game=gid)["ok"])
            self.assertEqual(self.c.wait_event("terminated", lmark, timeout=10)["reason"], "exited")
            self.assertIsNotNone(self.c.wait_event("state", lmark, timeout=5, state="idle"))
        self.assertIsNone(proto.read_stamp(cache))

    def test_itch_cancelled_before_prepare_registers_defers_without_spawning(self):
        gid = self.publish_release(
            "v1.0.0",
            {"title": "PreCancel", "exec": ["bin/game"], "prepare_shaders": ["bin/prep"]},
            [("bin/game", "#!/bin/sh\nexit 0\n", 0o755),
             ("bin/prep", "#!/bin/sh\necho 'ran' > \"$COUCHMIX_SHADER_CACHE_DIR/ran\"\n", 0o755)],
        )
        self.install_and_wait(gid)
        cache = self.shared_cache(gid)
        (cache / "shaders/ran").unlink()
        res = self.sup.prepare_shaders(gid, trigger="install", force=True, cancelled=lambda: True)
        self.assertEqual(res["status"], "deferred")
        self.assertEqual(res["reason"], "cancelled")
        self.assertFalse(res["ran"])
        self.assertFalse((cache / "shaders/ran").exists())

    def test_web_game_runs_prepare_and_persists_web_cache(self):
        gid = self.publish_release(
            "v1.0.0",
            {"title": "Web Shaders", "entry": "index.html", "prepare_shaders": "prepare.html"},
            [("index.html", "<canvas></canvas>", 0o644),
             ("prepare.html", "<canvas></canvas>", 0o644)],
        )
        fake_rt = self.root / "runtimes/web-runtime-v1-bbbbbbbbbbbb"
        (fake_rt / "resources/app").mkdir(parents=True)
        (fake_rt / "resources/app/prepare.cjs").write_text("// stub\n")
        wrapper = fake_rt / "couchmix-web"
        wrapper.write_text(
            "#!/bin/sh\nset -e\n"
            "test \"$1\" = \"--prepare\"\n"
            "test \"$2\" = \"/app/prepare.html\"\n"
            "echo 'COUCHMIX_PROGRESS 1/1'\n"
            "echo 'gpu-blob' > /save/webdata/GPUCache/index\n"
        )
        wrapper.chmod(0o755)
        with mock.patch.object(self.sup.library.store, "ensure_web_runtime", return_value=fake_rt), \
                mock.patch.object(self.sup.library.store, "web_runtime", return_value=fake_rt):
            self.assertTrue(web_runtime.supports_prepare(fake_rt))
            mark, _ = self.install_and_wait(gid)
        cache = self.shared_cache(gid)
        stamp = proto.read_stamp(cache)
        self.assertEqual(stamp["status"], "ready")
        self.assertEqual(stamp["web_runtime_id"], fake_rt.name)
        self.assertEqual((cache / "web/GPUCache/index").read_text().strip(), "gpu-blob")
        self.assertTrue(any(e["state"] == "preparing_shaders"
                            for e in self.c.events("download", mark, id=gid)))

    def test_prepare_exposes_hardware_snapshot_and_refuses_incompatible_game(self):
        gid = self.publish_release(
            "v1.0.0",
            {"title": "HW Prep", "exec": ["bin/game"], "prepare_shaders": ["bin/prep"]},
            [("bin/game", "#!/bin/sh\nexit 0\n", 0o755),
             ("bin/prep",
              "#!/bin/sh\nset -e\n"
              "test -z \"${COUCHMIX_HARDWARE_TIER:-}\"\n"
              "test \"$COUCHMIX_GPU_TIER\" = \"3\"\n"
              "test \"$COUCHMIX_CPU_TIER\" = \"2\"\n"
              "test \"$COUCHMIX_HARDWARE_FILE\" = \"/run/couchmix/hardware.json\"\n"
              "cat \"$COUCHMIX_HARDWARE_FILE\" > \"$COUCHMIX_SHADER_CACHE_DIR/hw.json\"\n"
              "echo 'COUCHMIX_PROGRESS 1/1'\n",
              0o755)],
        )
        self.install_and_wait(gid)
        hw = json.loads((self.shared_cache(gid) / "shaders/hw.json").read_text())
        self.assertEqual(hw["gpu_tier"], 3)
        self.assertEqual(hw["cpu_tier"], 2)
        self.assertEqual(hw["mode"], "default")

        # Hard-incompatible game (needs Vulkan 1.4 on a Vulkan 1.3 console) is refused.
        incompat_dir = self.sup.library.store.dev / "too-new"
        (incompat_dir / "bin").mkdir(parents=True)
        for name in ("game", "prep"):
            p = incompat_dir / "bin" / name
            p.write_text("#!/bin/sh\nexit 0\n")
            p.chmod(0o755)
        (incompat_dir / "couchmix.json").write_text(json.dumps({
            "games": {
                "too-new": {
                    "title": "Too New",
                    "exec": ["bin/game"],
                    "prepare_shaders": ["bin/prep"],
                    "hardware": {"graphics": {"vulkan": "1.4"}},
                },
            },
        }))
        self.sup.library.store.register("too-new")
        res = self.sup.prepare_shaders("dev:too-new", trigger="dev", force=True)
        self.assertEqual(res["status"], "incompatible")
        self.assertEqual(res["reason"], "hardware_graphics")
        self.assertFalse(res["ran"])

        # Benchmark and shader preparation are mutually exclusive.
        self.sup.bench_running = True
        try:
            deferred = self.sup.prepare_shaders(gid, trigger="install", force=True)
            self.assertEqual(deferred["status"], "deferred")
            self.assertEqual(deferred["reason"], "benchmark")
            self.assertFalse(deferred["ran"])
            busy = self.c.call("prepare_shaders", id=gid)
            self.assertFalse(busy["ok"])
            self.assertEqual(busy["error"], "busy")
        finally:
            self.sup.bench_running = False

        self.sup.preparing = object()
        try:
            bench_busy = self.c.call("run_hardware_bench")
            self.assertFalse(bench_busy["ok"])
            self.assertEqual(bench_busy["error"], "busy")
        finally:
            self.sup.preparing = None


if __name__ == "__main__":
    unittest.main()
