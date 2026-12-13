"""One creator-to-player pipeline with the packaged CLI and no live accounts."""

from contextlib import closing, nullcontext
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from test_itch_player import GID, ID, LINK, PROJECT, PUBLIC, Provider, upload
from test_parental import PIN, release
from library import itch, itch_catalog, itch_player, itch_store
from library.github import ReleaseError
from library.registry import directory_record
from library.store import Store
from runner.architecture import PROFILES, host_arch
from game_fixture import Supervisor, fake_runner, fake_starts, stage_game
from runner.tests.test_manifest import elf
from supervisor.clear_parent_pin import clear
from supervisor.parental import ParentalControls, identity

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dev/catalog"))
import publish_itch
sys.path.pop(0)

EXPORT = """
import os, shutil
from pathlib import Path
assert "BUTLER_API_KEY" not in os.environ
assert os.environ["COUCHMIX_BUILD_PROFILE"] == "release"
arch, edition = os.environ["COUCHMIX_ARCH"], os.environ["COUCHMIX_EDITION"]
target = Path(arch) / edition
target.mkdir(parents=True, exist_ok=True)
entry = "index.html" if arch == "web" else "play"
shutil.copyfile(entry, target / entry)
(target / "level").write_text(edition + " " + Path("version").read_text())
"""
# Both publish-target and release use the real public project parser, but
# every HTTP request in the child process must use the synthetic page.
CLI = """
import json, os, runpy, shutil, sys
from urllib.parse import urlsplit, parse_qs
sys.argv.pop(0)
sys.path.insert(0, sys.argv[0])
from library import itch
def public(self, url):
    page = json.loads(os.environ["FAKE_PAGE"])
    if url.startswith(itch.API + "/wharf/latest?"):
        channel = parse_qs(urlsplit(url).query)["channel_name"][0]
        return {"latest": "v1.0.0" if channel in os.listdir() else None}
    assert url == page["links"]["self"] + "/data.json"
    return page
itch.Source.read = public
which = shutil.which
shutil.which = lambda name: None if name == "gh" else which(name)
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def github_sibling(store):
    sibling = release("racer")
    dest = store.github / "studio/arcade/racer/release-v1"
    dest.parent.mkdir(parents=True)
    stage_game(store.root, "racer").rename(dest)
    with store.db:
        store._upsert(directory_record(sibling["id"], dest, tag=sibling["tag"], asset_id=sibling["asset_id"]))
    return sibling


class MixedLibrary(unittest.TestCase):
    def test_pre_itch_views_upgrade_with_installed_games(self):
        with tempfile.TemporaryDirectory() as home:
            with closing(Store(home)) as store:
                gh = github_sibling(store)["id"]
                stage_game(store.dev, "zebra")
                store.register("zebra")
                store.played("dev:zebra", started=True)
                store._record_release(gh, "stable", "v2", "asset-v2", checked_at=10)
                # Restore the pre-itch view while leaving its dependent
                # release_checks view and the observed GitHub update in place.
                store.db.executescript("""
                    DROP TABLE itch_checks;
                    DROP TABLE itch_projects;
                    ALTER TABLE games DROP COLUMN itch_release;
                    DROP VIEW installed_games;
                    CREATE VIEW installed_games AS SELECT * FROM games WHERE source='dev'
                        OR (source='github' AND id GLOB 'github:*/*/*');
                """)
                self.assertEqual([g["id"] for g in store.games()], ["dev:zebra", gh])
                baseline = store.storage()["games_bytes"]

            with closing(Store(home)) as store:
                provider = Provider()
                provider.has_key = provider.authorized = True
                store.itch.source.open = provider.public.open
                player = itch_player.Player(provider.request)
                expected = store.itch.direct_tile(PROJECT)["catalog_identity"]
                build = player.access(LINK, ID, itch.channel(host_arch())).build
                store.itch.install(player, LINK, build, expected, previous=None, check=lambda: None, publish=nullcontext)
                size = baseline + store.game(GID)["size"]
                self.assertEqual(store.storage()["games_bytes"], size)

            with closing(Store(home)) as store:
                games = store.games()
                self.assertEqual([g["id"] for g in games], ["dev:zebra", gh, GID])
                self.assertEqual(games[0]["play_count"], 1)
                self.assertEqual([g["id"] for g in games if g["update_needed"]], [gh])
                self.assertEqual([row[0] for row in store.db.execute("SELECT game FROM release_checks")], [gh])
                usage = store.storage()
                self.assertEqual((usage["games"], usage["games_bytes"]), (3, size))


class RoundTrip(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.app = self.home / "kit.pyz"
        subprocess.run([sys.executable, ROOT / "dev/build-zipapp.py", "-o", self.app], check=True)
        self.butler = self.home / "butler"
        shutil.copyfile(ROOT / "dev/tests/fake_butler.py", self.butler)
        self.butler.chmod(0o755)

    def cli(self, *args):
        # Empty Git and GitHub environment. Never inherit Actions hooks.
        env = dict(PATH=str(self.home) + os.pathsep + os.environ["PATH"], HOME=str(self.home),
                   FAKE_BUTLER=str(self.creator), FAKE_PAGE=json.dumps(PUBLIC), BUTLER_API_KEY="creator-credential")
        result = subprocess.run([sys.executable, "-I", "-c", CLI, self.app, *args, "--game", "star-hop",
                                 "--yes", "--json"], cwd=self.creator, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def publish(self, version, sequence):
        editions = ("full", "demo") if sequence == 1 else ("full",)
        (self.game / "version").write_text(version)
        retry = () if sequence == 1 else ("--edition", "full")
        report = self.cli("release", "star-hop/" + version, *retry)
        self.assertEqual([row["hidden"] for row in report["uploads"]], [sequence == 1] * len(editions))
        for edition, receipt in zip(editions, report["uploads"]):
            # Supply the simulated storage wrapper around the two unmodified
            # files that the fake Butler actually received from the CLI.
            channel = itch.channel(self.arch, edition)
            self.assertEqual(receipt["channel"], channel)
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as wrapper:
                for path in (self.creator / channel).iterdir():
                    wrapper.write(path, path.name)
            row = upload(edition, self.arch, sequence)
            row["build"].update(id=receipt["build_id"], user_version=version)
            setattr(self.provider, edition, row)
            self.provider.archives[row["id"]] = out.getvalue()
            url = itch.API + f"/wharf/latest?game_id={ID}&channel_name={channel}"
            self.provider.public.routes[url] = {"latest": version}

    def test_private_source_to_paid_full_update_and_offline_restart(self):
        for arch in ("arm64", "amd64", "web"):
            with self.subTest(arch=arch):
                self.arch = arch
                self.creator = self.home / arch / "private"
                self.game = self.creator / "games/star"
                self.game.mkdir(parents=True)
                (self.creator / "server.json").write_text(json.dumps({"id": ID}))
                launch = {"entry": "index.html"} if arch == "web" else {"exec": ["play"]}
                games = {"star-hop": dict(launch, path="games/star", title="Star Hop", internet=True),
                         "another": {"path": "games/other", "exec": ["other"]}}
                (self.creator / "couchmix.json").write_text(json.dumps({"games": games}))
                (self.game / "private.c").write_text("Private implementation")
                (self.game / "build.py").write_text(EXPORT)
                (self.game / "couchmix-dev.json").write_text(json.dumps({"build": "python3 build.py"}))
                if arch == "web":
                    (self.game / "index.html").write_text("<p>Star Hop</p>")
                else:
                    abi = PROFILES[arch]
                    (self.game / "play").write_bytes(elf(abi.machine, interp=abi.interp, align=abi.page_size))
                self.cli("publish-target", "itch:" + PROJECT, "--mode", "local", "--arch", arch,
                         "--full-dir", "{arch}/full", "--demo-dir", "{arch}/demo")
                self.provider = Provider()
                self.provider.public.routes = {PUBLIC["links"]["self"] + "/data.json": PUBLIC}
                self.publish("v1.0.0", 1)
                report = self.cli("submit", "--dry-run")
                self.assertEqual(report["path"], "itch/123456.json")
                self.assertNotIn("games/star", json.dumps(report))
                approval = self.home / arch / "catalog" / report["path"]
                approval.parent.mkdir(parents=True)
                approval.write_text(json.dumps(report["entry"]))
                publisher = itch.Source()
                publisher.open = self.provider.public.open
                raw = publish_itch.build(publisher, publish_itch.approvals(approval.parent))
                self.provider.public.routes[itch_catalog.URL] = raw
                self.playthrough()

    def playthrough(self):
        home = self.home / self.arch / "console"
        player = itch_player.Player(self.provider.request)
        with closing(Store(home)) as store, patch.object(store, "ensure_web_runtime") as runtime:
            if self.arch != "web":
                store.client.arch = self.arch
            store.itch.source.open = self.provider.public.open
            ParentalControls(SimpleNamespace(library=SimpleNamespace(store=store)))
            store.client.open = self.provider.public.open
            store.itch.directory.refresh()
            result, = store.itch.search("Star Hop")["games"]
            expected = result["catalog_identity"]
            self.assertIn("generation", expected)
            self.assertEqual(store.itch.direct_tile(PROJECT)["id"], result["id"])
            full = itch.channel(self.arch)
            self.assertIsNone(player.access(LINK, ID, full).build)

            def install(build, previous=None):
                return store.itch.install(player, LINK, build, expected, previous=previous,
                                          check=lambda: None, publish=nullcontext)

            demo = install(player.access(LINK, ID, itch.channel(self.arch, "demo")).build)
            self.assertEqual(demo["edition"], "demo")
            save = store.save_dir(GID) / "slot"
            save.parent.mkdir(parents=True, exist_ok=True)
            save.write_bytes(b"level 3")
            with store.db:
                store.db.execute("INSERT INTO approvals VALUES (?,?,?,0)", identity(demo))
            self.provider.authorized = self.provider.has_key = True
            build = player.access(LINK, ID, full).build
            self.assertEqual(itch_store.compare(store.game(GID)["itch_release"], build), "upgrade")
            with patch.dict(self.provider.archives, {81: self.provider.archives[82]}):
                with self.assertRaises(ReleaseError):
                    install(build, demo["asset_id"])
            self.assertEqual(store.game(GID)["asset_id"], demo["asset_id"])
            self.assertEqual(store.db.execute("SELECT asset_id FROM approvals").fetchone()[0], demo["asset_id"])
            if self.arch == "web":
                def check():
                    if stalled.called:
                        raise InterruptedError("install cancelled")

                with patch.object(store, "ensure_web_runtime") as stalled:
                    stalled.side_effect = lambda progress, interrupted: interrupted()
                    with self.assertRaisesRegex(InterruptedError, "install cancelled"):
                        store.itch.install(player, LINK, build, expected, previous=demo["asset_id"],
                                           check=check, publish=nullcontext)
                self.assertEqual(store.game(GID)["asset_id"], demo["asset_id"])
            paid = install(build, demo["asset_id"])
            self.assertEqual((paid["edition"], paid["tag"]), ("full", demo["tag"]))
            self.assertNotEqual(paid["asset_id"], demo["asset_id"])
            self.assertIsNone(store.db.execute("SELECT * FROM approvals").fetchone())
            self.assertEqual(save.read_bytes(), b"level 3")
            self.publish("v1.1.0", 2)
            build = player.access(LINK, ID, full).build
            self.assertEqual(itch_store.compare(store.game(GID)["itch_release"], build), "update")
            updated = install(build, paid["asset_id"])
            self.assertEqual((updated["tag"], updated["target"]), ("v1.1.0", self.arch))
            self.assertEqual(runtime.call_count, 3 if self.arch == "web" else 0)

        with closing(Store(home)) as offline:
            record = offline.game(GID)
            tree = Path(record["install_dir"])
            self.assertEqual((tree / "level").read_text(), "full v1.1.0")
            self.assertFalse((tree / "private.c").exists())
            self.assertEqual(list(json.loads((tree / "couchmix.json").read_bytes())["games"]), ["star-hop"])
            self.assertEqual(len(offline.games()), 1)
            self.assertEqual(save.read_bytes(), b"level 3")
            if self.arch != host_arch():
                return
            # Exercise one family library with a sibling GitHub release.
            sibling = github_sibling(offline)
            offline.set_internet(GID, False)
        self.family(home, sibling, save)

    def family(self, home, sibling, save):
        # Restart with no link and launch on a different profile using the fake jail.
        sup = Supervisor(home, runner=fake_runner(home))
        self.addCleanup(sup.cleanup)
        client = sup.start()

        def ok(cmd, **args):
            result = client.call(cmd, **args)
            self.assertTrue(result["ok"], (cmd, result, sup.output()))
            return result

        def play(cmd="launch", **args):
            mark = client.mark()
            ok(cmd, **args)
            self.assertTrue(client.wait_event("state", mark, state="running"), sup.output())
            start = fake_starts(home)[-1]
            ok("quit")
            self.assertTrue(client.wait_event("state", mark, state="idle"), sup.output())
            return start

        jo = ok("add_profile", name="Jo")["id"]
        ok("set_profile", id=jo)
        self.assertFalse(ok("itch_account")["connected"])
        start = play(game=GID)
        self.assertEqual(start["binds"]["/save"], sup.save_path(GID, jo))
        self.assertNotIn("--block-fd", start["flags"])
        self.assertNotIn("test-bearer", repr(start))
        self.assertFalse((Path(start["binds"]["/save"]) / "slot").exists())
        self.assertEqual(save.read_bytes(), b"level 3")

        token = ok("parental_setup", pin=PIN)["token"]
        review = {g["id"]: g for g in ok("parental_games", token=token)["games"]}
        self.assertEqual(set(review), {GID, sibling["id"]})
        self.assertEqual(ok("library")["games"], [])
        game = {key: review[GID][key] for key in ("id", "tag", "asset_id")}
        once = ok("parental_verify", action="play_once", pin=PIN)["token"]
        # Only online games get a --block-fd network setup barrier.
        self.assertNotIn("--block-fd", play("parental_play_once", token=once, **game)["flags"])
        self.assertEqual(client.call("launch", id=GID)["error"], "parent_required")

        entries = [dict(game, approved=True, internet=True), dict(sibling, approved=True, internet=False)]
        manage = ok("parental_verify", action="manage", pin=PIN)["token"]
        self.assertEqual(ok("parental_approve", games=entries, token=manage)["skipped"], [])
        ok("parental_change", pin=PIN, new_pin="7654")
        self.assertEqual({g["id"]: g["child_internet"] for g in ok("library")["games"]},
                         {GID: True, sibling["id"]: False})
        self.assertTrue(ok("game", id=GID)["game"]["internet"])
        self.assertIn("--block-fd", play(game=GID)["flags"])

        ok("parental_disable", pin="7654")
        token = ok("parental_setup", pin=PIN)["token"]
        self.assertEqual(ok("library")["games"], [])
        self.assertEqual(ok("parental_approve", games=entries, token=token)["skipped"], [])
        sup.kill()
        clear(sup.root)
        with closing(Store(sup.root)) as store:
            self.assertFalse(store.db.execute("SELECT 1 FROM approvals").fetchone())
            self.assertFalse(store.internet(GID))  # The adult's separate setting survives both resets.
            self.assertEqual({g["id"] for g in store.games()}, set(review))
