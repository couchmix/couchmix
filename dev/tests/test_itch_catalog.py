"""Offline checks from a local manifest through anonymous public publication."""

import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "console"))
sys.path.insert(0, str(ROOT / "dev/catalog"))
import publish_itch
from library import catalog, itch, itch_catalog

NOW = 1797033600
ROW = {"game_id": 123456, "project": "alice/star-hop", "slug": "star-hop",
       "description": "A two-player planetary platformer.", "players": 2}
HINTS = {"couchmix-web": "v1.1.0", "couchmix-linux-arm64-demo": "v1.0.0"}
COVER = "https://img.itch.zone/a/cover.png"
PUBLIC = {"title": "Star Hop", "game_id": 123456, "project": "alice/star-hop", "cover_url": COVER}
GAME = {**ROW, **PUBLIC, "channels": HINTS}


def snapshot(*items, **overrides):
    return json.dumps({"version": 1, "generated_at": NOW, "itch": items, **overrides})


class Contract(unittest.TestCase):
    def test_only_public_fields_leave_the_checkout(self):
        entry = dict(ROW, path="private", exec=["app"], env={"secret": "private"}, support=True,
                     download_key="private", title="private", internet=False, hardware={"memory_mb": 512},
                     content_rating={"oars-1.1": {}}, multi_profile=True)
        expected = dict(ROW, hardware={"memory_mb": 512}, internet=False, content_rating={"oars-1.1": {}},
                        multi_profile=True)
        self.assertEqual(itch_catalog.approval(123456, "Alice/Star-Hop", "star-hop", entry), expected)
        self.assertEqual(itch_catalog.approval(123456, "alice/star-hop", "star-hop", ROW), ROW)
        self.assertEqual(itch_catalog.approval_filename(123456), "123456.json")
        self.assertEqual(itch_catalog.approval(1, "a/b", "other", {})["players"], 1)

    def test_strict_approval(self):
        for row in [None, [], {}, *[{k: v for k, v in ROW.items() if k != key} for key in ROW],
                    *[dict(ROW, **{key: value}) for key, value in [
                        ("game_id", 2**63), ("game_id", True), ("project", "ALICE/star-hop"),
                        ("project", "alice/../star-hop"), ("slug", "."), ("slug", "Star"),
                        ("players", True), ("players", 0), ("players", 9), ("description", "a" * 2001),
                        ("description", "name\u202etest"), ("description", 5), ("support", True),
                        ("checkout", "https://example.org"), ("internet", 0), ("multi_profile", 0), ("title", "x"),
                        ("content_rating", {}), ("content_rating", {"oars-1.1": {"custom": "mild"}}),
                        ("hardware", {"memory_mb": True}), ("hardware", {"unknown": 0}),
                        ("hardware", {"graphics": {"gl": "x"}})]]]:
            with self.subTest(row=row), self.assertRaises(ValueError):
                itch_catalog.validate_approval(row)

    def test_reader_drops_additions_without_conflating_absent_data(self):
        game = dict(GAME, content_rating={"oars-1.1": {}}, internet=False, hardware={"memory_mb": 512})
        raw = snapshot(dict(game, price="$4.99", future=2, funding={},
                            hardware={"memory_mb": 512, "tier": "standard", "future_hw": 1}), future=1)
        self.assertEqual(itch_catalog.read_snapshot(raw, NOW), (NOW, {"itch:123456": game}))
        self.assertEqual(itch_catalog.read_snapshot(snapshot(), NOW), (NOW, {}))
        self.assertNotIn("content_rating", itch_catalog.listing(GAME))

    def test_strict_snapshot(self):
        for raw in [b"{}", b"[]", snapshot(version=True), snapshot(itch=None), snapshot(generated_at=NOW + 1),
                    snapshot(generated_at=True), snapshot(None), snapshot(GAME, GAME),
                    snapshot(GAME, dict(GAME, game_id=44)), snapshot(GAME, dict(GAME, project="new/project")),
                    snapshot(GAME).replace('"title":', '"title":"duplicate","title":'),
                    json.dumps({"version": 1, "generated_at": NOW, "itch": [], "extra": "🐸" * 550_000},
                               ensure_ascii=False),
                    *[snapshot(dict(GAME, **overrides)) for overrides in [
                        {"title": ""}, {"title": "\n"}, {"cover_url": "https://example.com/x.png"},
                        {"channels": {"couchmix-web-demo": "v1"}}, {"channels": {"foo": "v1"}},
                        {"channels": {"couchmix-web": "v1-foo"}}, {"channels": []}]]]:
            with self.assertRaises(ValueError):
                itch_catalog.read_snapshot(raw, NOW)
        with self.assertRaises(ValueError):
            catalog.read_snapshot(snapshot(GAME), NOW)
        with self.assertRaises(ValueError):
            itch_catalog.read_snapshot(json.dumps({"version": 1, "generated_at": NOW, "repos": []}), NOW)


class Publication(unittest.TestCase):
    def setUp(self):
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = Mock(spec=itch.Source)
        self.source.resolve.return_value = dict(PUBLIC, price="$4.99", token="private")
        self.source.channels.return_value = HINTS
        self.rows = {123456: ROW}

    def test_file_validation(self):
        (self.directory / ".gitkeep").touch()
        path = self.directory / "123456.json"
        path.write_text(json.dumps(ROW))
        self.assertEqual(publish_itch.approvals(self.directory), self.rows)
        path.chmod(0o755)
        with self.assertRaises(ValueError):
            publish_itch.approvals(self.directory)
        path.chmod(0o644)
        second = self.directory / "4.json"
        for content in [json.dumps(ROW), json.dumps(dict(ROW, game_id=4)), '{"a":1,"a":2}', " " * 65537]:
            second.write_text(content)
            with self.assertRaises(ValueError):
                publish_itch.approvals(self.directory)
        second.unlink()
        second.symlink_to(path)
        with self.assertRaises(ValueError):
            publish_itch.approvals(self.directory)
        second.unlink()
        second.mkdir()
        with self.assertRaises(ValueError):
            publish_itch.approvals(self.directory)

    def test_review_only_additions_and_changes(self):
        publish_itch.review_changes(self.source, self.rows, self.rows)
        publish_itch.review_changes(self.source, {}, self.rows)
        self.assertFalse(self.source.mock_calls)
        publish_itch.review_changes(self.source, self.rows, {})
        self.source.resolve.assert_called_once_with(ROW["project"])
        self.source.channels.assert_called_once_with(123456)
        self.source.resolve.return_value = dict(PUBLIC, game_id=42)
        with self.assertRaisesRegex(ValueError, "changed"):
            publish_itch.review_changes(self.source, self.rows, {123456: dict(ROW, players=1)})
        self.assertEqual(json.loads(publish_itch.build(self.source, self.rows))["itch"], [])
        self.source.resolve.side_effect = itch.Missing
        self.assertEqual(json.loads(publish_itch.build(self.source, self.rows))["itch"], [])

    def test_provider_failure_and_intentional_empty(self):
        self.assertEqual(json.loads(publish_itch.build(self.source, {}))["itch"], [])
        self.assertFalse(self.source.mock_calls)
        self.source.channels.return_value = {"couchmix-web-demo": "v1"}
        self.assertEqual(json.loads(publish_itch.build(self.source, self.rows))["itch"], [])
        for exc in (TimeoutError, ValueError("Malformed response")):
            self.source.channels.side_effect = exc
            with self.assertRaisesRegex(ValueError, "Keeping"):
                publish_itch.build(self.source, self.rows)

    def test_individual_failures_and_sorting(self):
        rows = {**self.rows, 7: dict(ROW, game_id=7, project="a/b"), 8: dict(ROW, game_id=8, project="a/c")}
        for error in (itch.Limited(), TimeoutError()):
            self.source.resolve.side_effect = [dict(PUBLIC, game_id=7, project="a/b"), error, error]
            with self.assertRaisesRegex(ValueError, "Keeping"):
                publish_itch.build(self.source, rows)
        self.source.resolve.side_effect = [dict(PUBLIC, game_id=7, project="a/b"), TimeoutError, PUBLIC]
        doc = json.loads(publish_itch.build(self.source, rows))
        self.assertEqual([game["game_id"] for game in doc["itch"]], [7, 123456])

    @patch.dict(os.environ, GH_TOKEN="private")
    def test_end_to_end_uses_only_public_metadata_without_credentials(self):
        source = itch.Source()

        def respond(request, timeout):
            self.assertIsNone(request.get_header("Authorization"))
            self.assertEqual(request.get_method(), "GET")
            url = request.full_url
            if url == "https://alice.itch.io/star-hop/data.json":
                data = {"title": "Star Hop", "id": 123456, "price": "$4.99",
                        "links": {"self": "https://alice.itch.io/star-hop"}, "cover_image": COVER}
            else:
                self.assertIn(url, {f"https://api.itch.io/wharf/latest?game_id=123456&channel_name={name}"
                                    for name in itch.CHANNELS})
                data = {"latest": HINTS.get(url.split("=")[-1])}
            return io.BytesIO(json.dumps(data).encode())

        source.open = Mock(side_effect=respond)
        raw = publish_itch.build(source, self.rows, clock=lambda: NOW)
        self.assertEqual(itch_catalog.read_snapshot(raw, NOW), (NOW, {"itch:123456": GAME}))
        self.assertEqual(json.loads(raw)["itch"], [GAME])
        self.assertEqual(source.open.call_count, 7)
