"""Unconnected browsing, independent payment trust and bounded merged replies."""

import base64
from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library import catalog, github, itch_catalog, itch_directory

NOW = 1797033600
ID = "itch:123456"
COVER = "https://img.itch.zone/a/cover.png"
GAME = {"game_id": 123456, "project": "alice/star-hop", "slug": "star-hop",
        "description": "A two-player planetary platformer.", "players": 2,
        "title": "Star Hop", "channels": {"couchmix-web": "v1.0.0"}, "cover_url": COVER}
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR42mNk"
                       "+A8AAQUBAScY42YAAAAASUVORK5CYII=")


def document(stamp=NOW, games=(GAME,)):
    return json.dumps({"version": 1, "generated_at": stamp, "itch": games}).encode()


def github_doc(stamp=NOW):
    row = {"repo": "alice/arcade", "repo_id": 1, "owner_id": 2, "ref": "b" * 40,
           "funding": {"platform": "CUSTOM", "url": "https://alice.example"},
           "games": {"star-hop": {**catalog.metadata("star-hop", {"title": "STAR HOP"}), "support": True}}}
    return json.dumps({"version": 1, "generated_at": stamp, "repos": [row]}).encode()


class Offline(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.clock = self.enterContext(patch("time.time", return_value=NOW + 2))
        self.routes = {itch_catalog.URL: document(), catalog.URL: github_doc(), COVER: PNG}
        self.network = Mock(side_effect=self.fetch)
        self.client = github.GitHub(self.root, self.network)
        self.gh = self.client.directory
        self.gh.clock.marker = self.root / "synced"
        self.gh.clock.marker.touch()
        self.directory = itch_directory.ItchDirectory(self.client, opener=self.network)
        self.directory.changed = Mock()

    def fetch(self, request, timeout):
        self.assertIsNone(request.get_header("Authorization"))
        data = self.routes[request.full_url]
        if isinstance(data, Exception):
            raise data
        return io.BytesIO(data)

    def test_corrupt_cache_is_a_cold_start_until_refresh(self):
        self.directory.refresh()
        with closing(sqlite3.connect(self.directory.database)) as db, db:
            db.execute("UPDATE catalog SET body=?", (b"broken",))
        cold = itch_directory.ItchDirectory(self.client)
        self.assertTrue(cold.initial_load)
        cold.refresh_background()
        self.assertFalse(cold.initial_load)
        self.assertEqual(cold.state.generation, NOW)
        self.assertFalse(itch_directory.ItchDirectory(self.client).initial_load)

    def test_provider_offline_does_not_delay_other_provider(self):
        waiting = threading.Event()
        resume = threading.Event()

        def blocked(request, timeout):
            if request.full_url == itch_catalog.URL:
                waiting.set()
                resume.wait(timeout=3)
                raise TimeoutError
            return self.fetch(request, timeout)

        self.network.side_effect = blocked
        result = []

        def slow():
            try:
                self.directory.refresh()
            except github.ReleaseError as exc:
                result.append(exc.kind)

        thread = threading.Thread(target=slow)
        thread.start()
        try:
            self.assertTrue(waiting.wait(1))
            self.gh.refresh()
            self.assertEqual(self.directory.search_page(""), (0, []))
            self.assertEqual(self.client.search("")[0]["source"], "github")
            self.assertTrue(thread.is_alive())
        finally:
            resume.set()
            thread.join()
        self.assertEqual(result, ["offline"])
        self.network.side_effect = self.fetch
        self.routes[catalog.URL] = TimeoutError()
        with self.assertRaises(github.ReleaseError):
            self.gh.refresh(force=True)
        self.directory.refresh(force=True)
        self.assertEqual(self.directory.search_page("")[0], NOW)
        self.directory.changed.assert_called_once_with(NOW)
        self.assertEqual(self.gh.state.generation, NOW)

    def test_cached_pair_search_and_provider_specific_withdrawal(self):
        self.gh.refresh()
        self.directory.refresh()
        self.network.reset_mock()
        self.assertEqual(self.directory.search_page("moon")[1], [])
        generation, games = self.directory.search_page("PLANET alice")
        self.assertEqual(games[0]["creator"], "alice")
        self.assertNotIn("price", games[0])
        self.assertIsNone(self.gh.support(ID, None, None)[1])
        self.network.assert_not_called()
        expected = games[0]["catalog_identity"]
        self.assertEqual(self.directory.approved(ID, expected, checkout=True), GAME)
        for override in ({"game_id": True}, {"project": "other/star-hop"}, {"slug": "moved"},
                         {"generation": NOW - 1}, {"purchase": True}):
            self.assertIsNone(self.directory.approved(ID, {**expected, **override}, checkout=True))
        old = self.gh.state
        self.directory.retire(ID, generation - 1)
        self.assertEqual(self.directory.search_page("")[1], games)
        self.directory.retire(ID, generation)
        self.assertIsNone(self.directory.approved(ID, expected))
        self.directory.refresh(force=True)
        self.assertIsNone(itch_directory.ItchDirectory(self.client).state.entry(ID))
        self.assertEqual(self.directory.search_page("")[1], [])
        self.routes[itch_catalog.URL] = document(NOW + 1, [dict(GAME, project="new/star-hop")])
        self.directory.refresh(force=True)
        self.assertIsNone(self.directory.approved(ID, expected))
        self.assertEqual(self.directory.state.entry(ID)["project"], "new/star-hop")
        self.routes[itch_catalog.URL] = document(NOW + 2, [])
        self.directory.refresh(force=True)
        self.assertEqual(self.directory.search_page(""), (NOW + 2, []))
        self.assertIs(self.gh.state, old)

    def test_missing_corrupt_regressed_and_conflicting_documents_preserve_cache(self):
        self.directory.refresh()
        initial = self.directory.state
        for value in [TimeoutError(), HTTPError(itch_catalog.URL, 404, "", {}, None), b"???",
                      document(NOW + 3), document(NOW - 1), document(NOW, []), b" " * (catalog.MAX_BYTES + 1)]:
            self.routes[itch_catalog.URL] = value
            with self.assertRaises(ValueError):
                self.directory.refresh(force=True)
            self.assertIs(self.directory.state, initial)
        self.clock.return_value = 1
        client = github.GitHub(self.root, self.network)
        client.directory.clock.marker = self.root / "unsynced"
        cached = itch_directory.ItchDirectory(client)
        self.assertEqual(cached.search_page("")[1][0]["id"], ID)
        self.assertEqual(cached.freshness(), (NOW, False))
        client.directory.clock.marker.touch()
        self.clock.return_value = NOW + 10
        self.assertEqual(cached.freshness(), (NOW, True))

    def test_only_the_same_listing_can_advance_an_active_checkout(self):
        self.directory.refresh()
        expected = itch_directory.identity(GAME, NOW)
        self.routes[itch_catalog.URL] = document(NOW + 1)
        self.directory.refresh(force=True)
        self.assertIsNone(self.directory.approved(ID, expected, checkout=True))
        for change in (dict(project="new/star-hop"), dict(slug="other"), dict(generation=NOW + 2),
                       dict(generation=-1)):
            other = {**expected, **change}
            self.assertIsNone(self.directory.approved(ID, other, checkout=True, advance=True))
            self.assertEqual(other, {**expected, **change})
        self.assertEqual(self.directory.approved(ID, expected, checkout=True, advance=True), GAME)
        self.assertEqual(expected, itch_directory.identity(GAME, NOW + 1))
        self.assertEqual(self.directory.approved(ID, itch_directory.identity(GAME, 0), advance=True), GAME)
        self.clock.return_value = NOW + 1 + catalog.SUPPORT_TTL
        self.assertIsNone(self.directory.approved(ID, expected, checkout=True, advance=True))

    def test_freshness_uses_generation_and_isolated_approval(self):
        self.directory.refresh()
        expected = self.directory.search_page("")[1][0]["catalog_identity"]
        self.clock.return_value = NOW + catalog.SUPPORT_TTL - 1
        self.assertEqual(self.directory.approved(ID, expected, checkout=True), GAME)
        self.directory.refresh(force=True)
        self.clock.return_value += 1
        self.routes[catalog.URL] = github_doc(self.clock.return_value)
        self.gh.refresh()
        self.assertEqual(self.directory.approved(ID, expected), GAME)
        self.assertIsNone(self.directory.approved(ID, expected, checkout=True))
        self.assertTrue(self.gh.freshness()[1])
        self.assertIsNotNone(self.gh.support("github:alice/arcade/star-hop", {"repo_id": 1, "owner_id": 2}, None)[1])

    def test_bounded_images_lazy_and_scoped_to_revision(self):
        self.directory.refresh()
        game = self.directory.search_page("")[1][0]
        self.network.assert_called_once()
        ref = game["cover_ref"]
        self.assertNotIn("cover_url", game)
        self.assertTrue(itch_directory._valid_image(bytes.fromhex("ffd8ffffc00008080001000101ffd9")))
        self.assertIsNone(self.directory.cover_for(ID, "stale"))
        first = self.directory.cover_for(ID, ref)
        self.assertEqual(Path(first).read_bytes(), PNG)
        self.assertEqual(self.directory.cover_for(ID, ref), first)
        self.assertEqual(self.network.call_count, 2)
        self.assertNotEqual(self.directory.cover("itch:1", COVER, ref), first)
        self.assertNotEqual(self.directory.cover(ID, COVER, ref + "2"), first)
        for url in ("https://other.invalid", "http://img.itch.zone/x", "https://img.itch.zone/a?token=x"):
            with self.assertRaises(ValueError):
                self.directory.cover(ID, url, ref)
        for index, bad in enumerate((PNG[:24], PNG[:16] + b"\xff" * 8 + PNG[24:], PNG * 32000,
                                     b"<html>", b"\xff\xd8\xffjpeg", TimeoutError())):
            self.routes[COVER] = bad
            self.assertIsNone(self.directory.cover(ID, COVER, index))


class Merged(unittest.TestCase):
    def test_collisions_and_boundaries(self):
        games = [{"title": "Star Hop", "id": "itch:1"}, {"title": "STAR HOP", "id": "github:a/b/c"}]
        self.assertEqual(itch_directory.merge_page("", NOW, 0, games), (games[::-1], None, False))
        self.assertEqual(itch_directory.merge_page("", 0, 0, []), ([], None, False))
        with patch.object(itch_directory, "PAGE_BYTES", 60):
            first, cursor, reset = itch_directory.merge_page("query", 1, 2, games)
            self.assertEqual(first, [games[1]])
            self.assertFalse(reset)
            self.assertEqual(itch_directory.merge_page("query", 1, 2, games, cursor), ([games[0]], None, False))
            for query, gh, itch in (("other", 1, 2), ("query", 2, 2), ("query", 1, 3)):
                page, _, restarted = itch_directory.merge_page(query, gh, itch, games, cursor)
                self.assertEqual(page, first)
                self.assertTrue(restarted)
            with self.assertRaises(ValueError):
                itch_directory.merge_page("", 1, 2, games, "broken")

    def test_merged_wire_limit_including_escaped_multibyte_query(self):
        query = "🐸" * 269
        games = [dict(title="Game", id=f"itch:{number}", description="🐸" * 2000) for number in range(420)]
        first, cursor, _ = itch_directory.merge_page(query, NOW, NOW, games)
        self.assertIsNotNone(cursor)
        reply = {"query": query, "games": first, "cursor": cursor, "request_id": 42,
                 "catalog_generations": {"github": NOW, "itch": NOW}}
        self.assertLess(len(json.dumps(reply) + "\n"), 8 << 20)
        second, cursor, reset = itch_directory.merge_page(query, NOW, NOW, games, cursor)
        self.assertIsNone(cursor)
        self.assertFalse(reset)
        self.assertEqual(sorted(games, key=lambda game: game["id"]), first + second)
