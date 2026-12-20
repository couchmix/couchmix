"""RoomGlass controller flow for installing public native releases."""

import unittest

from test_library_screens import Base, qt


@unittest.skipIf(qt is None, "requires PySide6")
class GitHubGame(Base, unittest.TestCase):
    def test_preview_install_and_updates(self):
        c = self.start(seed="design")
        gid = "github:studio/asteroids/asteroids"
        c.start_search(repo=True)
        self.backend.wrap(c.type_text)("Studio/Asteroids", True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: any(g["id"] == gid for g in c.search_results)))
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.page == gid and c.page_rec.get("latest_tag")))
        self.draw()
        self.assertFalse(self.item("repoQr").isVisible())
        self.open_details()
        self.assertTrue(self.item("repoQr").isVisible())
        self.assertEqual(self.item("pageSubtitle").property("text"), "studio/asteroids")
        self.assertEqual(c.page_actions(), [("Install", "download")])
        self.tap("b")
        self.tap_to("Install")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.page_rec.get("state") == "installed", timeout=10))
        self.open_details()
        self.tap_to("Check for update")
        self.tap("a")
        self.assertTrue(self.pump(lambda: ("Update", "update") in c.page_actions()))
        self.tap_to("Update")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.page_rec.get("tag") == "1.1", timeout=10))
        self.tap("b", 2)
        self.assertEqual(c.screen, "search")


@unittest.skipIf(qt is None, "requires PySide6")
class NativeLibrary(Base, unittest.TestCase):
    def test_registered_folder_appears_in_local_dev_and_plays_from_library(self):
        from game_fixture import Supervisor, fake_runner, stage_game

        proxy = "http://127.0.0.1:1"
        sup = Supervisor(self.tmp, runner=fake_runner(self.tmp), env={
            "https_proxy": proxy, "HTTPS_PROXY": proxy, "no_proxy": "", "NO_PROXY": "",
        })
        self.addCleanup(sup.cleanup)
        client = sup.start()
        self.sock = sup.sock
        c = self.launcher()
        self.assertTrue(self.pump(lambda: c.has_library and c.empty_library()))
        stage_game(sup.dirs["dev"], "orbit")
        result = client.call("dev_register", slug="orbit", title="Orbit")
        self.assertTrue(result["ok"], result)
        self.assertTrue(self.pump(lambda: c.known("dev:orbit")))
        rows = c.home_view()["browse"]["rows"]
        self.assertEqual(rows[-1]["title"], "Local Dev")
        self.assertEqual(rows[-1]["cards"][0]["name"], "Orbit")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.state == "running"), sup.output())
        client.call("home")
        self.assertTrue(self.pump(lambda: c.state == "paused"))
        self.assertEqual(c.paused_key(), ("game", "dev:orbit"))
        client.call("quit")
        self.assertTrue(self.pump(lambda: c.state == "idle"))

    def test_shared_release_shows_one_tile_per_game_and_installs_the_selected_build(self):
        import io
        import json
        import threading
        from pathlib import Path
        import time
        from library import catalog
        from supervisor import couchmix_supervisor
        from game_fixture import Client, release_archive
        from runner.architecture import host_arch

        repo = "studio/arcade"
        gid = "github:" + repo + "/hop"
        api_repo = "https://api.github.com/repos/" + repo
        raw = "https://raw.githubusercontent.com/" + repo
        games = {"hop": {"title": "Hop", "exec": ["bin/game"], "path": "games/hop"},
                 "orbit": {"title": "Orbit", "exec": ["bin/game"], "path": "games/orbit"}}
        other = "arm64" if host_arch() == "amd64" else "amd64"
        asset_name = f"hop-linux-{host_arch()}.tar.gz"
        foreign_name = f"orbit-linux-{other}.tar.gz"
        base = f"https://github.com/{repo}/releases/download/v1/"
        payload = release_archive("hop", games["hop"])
        snapshot = {
            "version": 1, "generated_at": int(time.time()) - 60,
            "repos": [{"repo": repo, "repo_id": 123, "owner_id": 45, "ref": "a" * 40,
                       "funding": {"platform": "KO_FI", "url": "https://ko-fi.com/alice"},
                       "games": {"hop": {"title": "Hop", "description": "Jump", "players": 2,
                                         "path": "games/hop", "support": True}}}],
        }
        responses = {
            catalog.URL: snapshot,
            api_repo: {"full_name": repo, "id": 123, "owner": {"id": 45},
                       "name": "arcade", "default_branch": "main"},
            raw + "/main/couchmix.json": {"games": games},
            raw + "/v1/couchmix.json": {"games": games},
            api_repo + "/releases?per_page=100": [{
                "tag_name": "v1",
                "assets": [{"id": "hop", "name": asset_name,
                            "browser_download_url": base + asset_name, "size": len(payload)},
                           {"id": "orbit", "name": foreign_name,
                            "browser_download_url": base + foreign_name, "size": 12}],
            }],
            base + asset_name: payload,
        }

        requested = []

        def fake_open(request, timeout):
            url = request.full_url
            requested.append(url)
            if url not in responses:
                from urllib.error import HTTPError
                raise HTTPError(url, 404, "Not Found", {}, io.BytesIO())
            data = responses[url]
            stream = io.BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode())
            stream.headers = {}
            return stream

        root = Path(self.tmp)
        args = couchmix_supervisor.arg_parser().parse_args([
            "--home", self.tmp, "--socket", str(root / "real.sock"), "--runtime-dir", self.tmp,
            "--no-scope", "--focus", "none", "--drm", "", "--hardware-profile", '{"graphics":{}}',
        ])
        sup = couchmix_supervisor.Supervisor(args)
        sup.library.store.client.open = fake_open
        directory = sup.library.store.client.directory
        directory.clock.marker = root / "synced"
        directory.clock.marker.touch()
        self.addCleanup(sup.events.close)
        self.addCleanup(sup.library.close)

        def serve():
            try:
                sup.serve()
            finally:
                sup.library.store.close()

        thread = threading.Thread(target=serve)
        thread.start()

        def stop():
            import os
            sup.stopping = True
            sup.wake_serve()
            thread.join(5)
            os.close(sup.wake_r)
            os.close(sup.wake_w)

        self.addCleanup(stop)
        client = Client(args.socket)
        self.addCleanup(client.close)
        self.assertTrue(client.call("status")["ok"])
        self.sock = args.socket

        c = self.launcher()
        self.assertTrue(self.pump(lambda: c.has_library))
        self.assertTrue(self.pump(lambda: c.discover), requested)
        self.assertEqual([row["id"] for row in c.discover], [gid])
        self.assertNotIn(api_repo, requested)
        self.assertFalse(any("/search/repositories" in url for url in requested))
        self.tap("down")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.page == gid and c.page_rec.get("latest_tag") == "v1"))
        self.assertEqual(c.page_identity, {"repo_id": 123, "owner_id": 45})

        def check_dialog(host, url):
            from couchmix_launcher import qr
            self.assertTrue(self.item("supportQr").isVisible())
            self.assertFalse(self.item("repoQr").isVisible())
            self.assertEqual(self.item("supportHost").property("text"), host)
            self.assertEqual(self.backend.views["dialog"]["qr"], qr.encode(url))
            self.assert_qr(url)

        actions = [("Install", "download"), ("Details", "details"),
                   ("Support developer", "support"), ("Content information", "content")]
        self.assertEqual(c.page_actions(), actions)
        self.tap("down")
        self.tap("a")
        check_dialog("ko-fi.com", "https://ko-fi.com/alice")
        self.both("support-qr")
        self.tap("b")
        self.tap("b")
        c.start_search(repo=True)
        self.backend.wrap(c.type_text)(repo, True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: len(c.search_results) == 2))
        self.assertEqual([g["id"] for g in c.search_results], [gid, "github:" + repo + "/orbit"])
        self.tap("right")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.page_rec.get("release_status") == "unsupported_arch"))
        self.draw()
        label = "ARM64" if other == "arm64" else "x86_64"
        self.assertEqual(self.item("pageState").property("text"), f"Available for {label} consoles only.")
        self.assertNotIn(("Install", "download"), c.page_actions())
        self.assertIsNone(c.page_support)
        self.tap("b")
        self.tap("left")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.page == gid and c.page_rec.get("latest_tag") == "v1"))
        self.draw()
        self.open_details()
        self.assertEqual(self.item("pageSubtitle").property("text"), "studio/arcade/hop")
        self.assertTrue(self.item("repoQr").isVisible())
        self.tap("b")
        self.tap_to("Install")
        self.assertEqual(c.page_actions(), actions)
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.page_rec.get("state") == "installed" and c.known(gid), timeout=10))
        self.assertEqual([g["id"] for g in c.games], [gid])
        self.assertTrue(self.pump(lambda: c.page_support))
        self.tap_to("Support developer")
        self.tap("a")
        self.assertTrue(c.support_open)

        # A new destination requires another press, even on the same page.
        row = snapshot["repos"][0]
        custom = "https://support.alice.example/arcade?from=couchmix#tip"
        row["funding"] = {"platform": "CUSTOM", "url": custom}
        snapshot["generated_at"] += 1
        directory.refresh(force=True)
        self.assertTrue(self.pump(lambda: c.page_support and c.page_support["url"] == custom))
        self.assertFalse(c.support_open)
        self.tap_to("Support developer")
        self.tap("a")
        self.assertTrue(c.support_open)
        check_dialog("support.alice.example", custom)
        self.both("support-custom")
        del row["games"]["hop"]["support"]
        snapshot["generated_at"] += 1
        directory.refresh(force=True)
        self.assertTrue(self.pump(lambda: not c.support_open and c.page_support is None))
        self.assertEqual(c.page_actions()[c.page_index()][0], "Play")
        self.assertNotIn(custom, requested)
        self.assertNotIn("https://ko-fi.com/alice", requested)
