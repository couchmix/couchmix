"""The same monorepo passes through PR checks, generation and the shipped reader."""
import contextlib
import copy
from http.client import IncompleteRead
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "console"))
sys.path.insert(0, str(ROOT / "dev/catalog"))
import check_freshness
import publish
from library import catalog
from runner import manifest

NOW = 1797033600
REPO = "alice/arcade"
APPROVAL = {"repo": REPO, "repo_id": 918273645, "owner_id": 123456,
            "games": {"pong": {"support": True}, "snake": {}}}
MANIFEST = {"games": {
    "pong": {"title": "Pong", "description": "Two players", "players": 2,
             "path": "games/pong", "exec": ["bin/play"]},
    "snake": {"title": "Snake", "description": "A shared maze", "players": 1,
              "path": "games/maze", "entry": "index.html", "support": True},
    "racer": {"path": "games/racer", "exec": ["bin/race"]},
}}
LINK = {"platform": "KO_FI", "url": "https://ko-fi.com/alice"}
CUSTOM = {"platform": "CUSTOM", "url": "https://support.alice.example/arcade?from=couchmix#tip"}
OWNER = {"databaseId": 123456}
NODE = {"nameWithOwner": "Alice/Arcade", "fullDatabaseId": "918273645", "visibility": "PUBLIC",
        "isArchived": False, "isFork": False, "defaultBranchRef": {"target": {"oid": "a" * 40}},
        "owner": OWNER, "fundingLinks": [LINK]}


def release(tag, name):
    return {"tag_name": tag, "assets": [{"name": name, "size": 100,
            "browser_download_url": f"https://github.com/{REPO}/releases/download/{tag}/{name}"}]}


class Publisher(unittest.TestCase):
    def setUp(self):
        self.source = publish.Source()
        self.source.open = Mock(side_effect=AssertionError("Unexpected network request"))
        self.source.query = Mock(return_value={"repository": copy.deepcopy(NODE)})
        self.node = self.source.query.return_value["repository"]
        self.source.games = Mock(return_value=manifest.games(json.dumps(MANIFEST).encode()))
        self.source.releases = Mock(return_value=[release("v1", "pong-linux-arm64.tar.gz"),
                                                 release("snake/v2", "snake-web.tar.gz")])
        self.source.has_cover = Mock(return_value=False)
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def build(self):
        return publish.build(self.source, {REPO: APPROVAL}, clock=lambda: NOW)

    def test_publish_and_change_destination(self):
        self.source.games.return_value["pong"]["multi_profile"] = True
        publish.review_changes(self.source, {REPO: APPROVAL}, {})
        for link in (LINK, CUSTOM):
            self.node["fundingLinks"] = [link]
            stamp, repos = catalog.read_snapshot(self.build(), NOW)
            self.assertEqual(stamp, NOW)
            row = repos[REPO]
            self.assertEqual(row["funding"], link)
            self.assertEqual(row["repo_id"], APPROVAL["repo_id"])
            self.assertEqual(set(row["games"]), {"pong", "snake"})
            self.assertTrue(row["games"]["pong"]["support"])
            self.assertIs(row["games"]["pong"]["multi_profile"], True)
            self.assertNotIn("multi_profile", row["games"]["snake"])
            self.assertNotIn("exec", row["games"]["pong"])
            self.assertNotIn("support", row["games"]["snake"])
            self.assertEqual(row["games"]["snake"]["path"], "games/maze")
            self.source.games.assert_called_with(REPO, "a" * 40)
        self.assertEqual(self.source.releases.call_count, 1)
        self.source.open.assert_not_called()

    def test_explicit_github_beneficiaries_use_only_repository_metadata(self):
        self.assertNotIn("Sponsorable", catalog.CATALOG_QUERY)
        self.assertNotIn("sponsorsListing", catalog.CATALOG_QUERY)
        for path, login in (("alice", "alice"), ("Bob-Studio", "Bob-Studio"), ("sponsors/bob/", "bob")):
            self.source.query.reset_mock()
            self.node["fundingLinks"] = [{"platform": "GITHUB", "url": "https://github.com/" + path}]
            row = catalog.read_snapshot(self.build(), NOW)[1][REPO]
            self.assertEqual(row["funding"], {"platform": "GITHUB", "url": "https://github.com/sponsors/" + login})
            self.assertNotIn("support", row["games"]["snake"])
            self.source.query.assert_called_once_with(catalog.CATALOG_QUERY, owner="alice", repo="arcade")
        self.source.open.assert_not_called()

    def test_withdraw_offline_and_check_only_additions(self):
        base = {REPO: APPROVAL}
        publish.review_changes(self.source, {}, base)
        publish.review_changes(self.source, {REPO: {**APPROVAL, "games": {"pong": {}}}}, base)
        self.source.query.assert_not_called()
        self.source.releases.return_value.pop()
        with self.assertRaisesRegex(ValueError, "snake"):
            publish.review_changes(self.source, base, {})
        del self.source.games.return_value["snake"]
        self.assertEqual(list(catalog.read_snapshot(self.build(), NOW)[1][REPO]["games"]), ["pong"])

    def test_transfers_replacements_and_private_repos(self):
        for delta in ({"visibility": "PRIVATE"}, {"isArchived": True}, {"nameWithOwner": "bob/arcade"},
                      {"owner": dict(OWNER, databaseId=42)}, {"fullDatabaseId": 1}):
            self.source.query.return_value = {"repository": {**NODE, **delta}}
            with self.assertRaises(ValueError):
                publish.inspect(self.source, APPROVAL, review=True)
            self.assertEqual(catalog.read_snapshot(self.build(), NOW)[1], {})

    def test_partial_graphql_response(self):
        source = publish.Source()
        source.read = Mock(return_value=json.dumps({"data": {"repository": NODE}, "errors": [{}]}))
        with self.assertRaises(ValueError):
            source.repository(REPO)
        self.node["fundingLinks"] = None
        self.assertIsNone(catalog.read_snapshot(self.build(), NOW)[1][REPO]["funding"])
        self.node["defaultBranchRef"] = None
        with self.assertRaisesRegex(ValueError, "default branch"):
            publish.inspect(self.source, APPROVAL, review=True)
        self.source.query.side_effect = IncompleteRead(b"")
        self.assertEqual(catalog.read_snapshot(self.build(), NOW)[1], {})

    def test_numeric_rest_fallback(self):
        self.node.pop("fullDatabaseId")
        rest = {"private": False, "full_name": REPO, "id": 918273645, "owner": {"id": 123456}}
        self.source.read = Mock(return_value=json.dumps(rest))
        self.assertIn(REPO, catalog.read_snapshot(self.build(), NOW)[1])
        for delta in ({"id": True}, {"owner": {"id": 0}}, {"private": None}, {"full_name": "new/arcade"}):
            self.source.read.return_value = json.dumps({**rest, **delta})
            with self.assertRaises(ValueError):
                self.source.repository(REPO)

    def test_compatibility(self):
        snapshot = json.loads(self.build())
        expected = catalog.read_snapshot(self.build(), NOW)
        row = snapshot["repos"][0]
        for level in (snapshot, row, row["games"]["pong"], row["funding"]):
            level["extra"] = [1, {"unsafe": True}]
        self.assertEqual(catalog.read_snapshot(json.dumps(snapshot), NOW), expected)
        row["funding"]["url"] = "http://invalid.example"
        self.assertIsNone(catalog.read_snapshot(json.dumps(snapshot), NOW)[1][REPO]["funding"])
        for change in ({"version": 2}, {"version": True}, {"generated_at": NOW + 1}, {"repos": [row, row]}):
            with self.assertRaises(ValueError):
                catalog.read_snapshot(json.dumps({**snapshot, **change}), NOW)
        row["games"]["pong"]["path"] = "../unsafe"
        with self.assertRaises(ValueError):
            catalog.read_snapshot(json.dumps(snapshot), NOW)
        with self.assertRaisesRegex(ValueError, "2 MiB"):
            catalog.read_snapshot(json.dumps({"extra": "🎮" * 600000}, ensure_ascii=False), NOW)

    def test_public_freshness(self):
        raw = publish.build(self.source, {}, clock=lambda: NOW)
        self.assertIn("604799s", check_freshness.check(raw, NOW + 604799))
        for when in (NOW - 1, NOW + 604800):
            with self.assertRaises(ValueError):
                check_freshness.check(raw, when)
        for data in (b"{", b'{"version":2}', b'{"version":1,"version":1,"repos":[],"generated_at":1}'):
            with self.assertRaises(ValueError):
                check_freshness.check(data, NOW)
        with patch.object(check_freshness, "build_opener") as opener, patch("time.time", return_value=NOW):
            get = opener.return_value.open
            get.return_value = io.BytesIO(raw)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(check_freshness.main(), 0)
            self.assertEqual(get.call_args.args[0].full_url, catalog.URL)
            for data in (b"{", b"x" * (catalog.MAX_BYTES + 1)):
                get.return_value = io.BytesIO(data)
                self.assertEqual(check_freshness.main(), 1)
            for error in (TimeoutError(), IncompleteRead(b"")):
                get.side_effect = error
                self.assertEqual(check_freshness.main(), 1)


class Contract(unittest.TestCase):
    def test_offline_approvals(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = directory / catalog.approval_filename(REPO)
        path.write_text(json.dumps(APPROVAL))
        self.assertEqual(publish.approvals(directory), {REPO: APPROVAL})
        for bad in (dict(URL="anything"), dict(games={"PONG": {}}), dict(games={"pong": {"support": 1}}),
                    dict(games={"pong": {"url": "https://foo.example"}}), dict(repo_id=True), dict(owner_id=0)):
            with self.assertRaises(ValueError):
                catalog.validate_approval({**APPROVAL, **bad})
        other = directory / "bob--arcade.json"
        other.write_text(json.dumps(dict(APPROVAL, repo="bob/arcade")))
        with self.assertRaises(ValueError):
            publish.approvals(directory)
        other.unlink()
        other.symlink_to(path)
        with self.assertRaises(ValueError):
            publish.approvals(directory)

    def test_no_implicit_owner_fallback(self):
        owner = dict(OWNER, login="alice", hasSponsorsListing=True,
                     sponsorsListing={"url": "https://github.com/sponsors/alice", "isPublic": True})
        self.assertIsNone(catalog.funding_for({"owner": owner}))
        for links in (None, {}, [], [None], [{"platform": "CUSTOM", "url": "http://bad.example"}]):
            self.assertIsNone(catalog.funding_for(dict(NODE, owner=owner, fundingLinks=links)))

    def test_only_normalize_github_beneficiaries(self):
        github = {"platform": "GITHUB", "url": "https://github.com/bob"}
        for dest in ("github.com.evil.example/alice", "github.com@evil.example/alice", "example.org/alice",
                     "github.com/sponsors", "github.com/sponsors/", "github.com/sponsors/Sponsors",
                     "github.com/a/blob", "github.com/sponsors/bob/project", "github.com/bob?x=y",
                     "github.com/bob#x", "github.com/-bob", "github.com/b--ob", "github.com/bob-",
                     "github.com/" + "a" * 40, "github.com/K"):
            invalid = dict(github, url="https://" + dest)
            with self.subTest(dest=dest):
                self.assertIsNone(catalog.funding_for({"fundingLinks": [invalid]}))
                self.assertEqual(catalog.funding_for({"fundingLinks": [invalid, github]})["url"],
                                 "https://github.com/sponsors/bob")
        custom = dict(CUSTOM, url="https://github.com/bob")
        unknown = dict(CUSTOM, platform="FUTURE")
        for link in (custom, unknown):
            self.assertEqual(catalog.funding_for({"fundingLinks": [github, link]}), link)
        for links in ([github, CUSTOM, LINK], [LINK, CUSTOM, github]):
            self.assertEqual(catalog.funding_for({"fundingLinks": links}), LINK)

    def test_funding_urls(self):
        self.assertEqual(catalog.funding_host(CUSTOM["url"]), "support.alice.example")
        self.assertEqual(catalog.funding_host("https://ko-fi.com.example.org:8080/p%2Fa?q=1#tip"),
                         "ko-fi.com.example.org:8080")
        self.assertEqual(catalog.funding_host("https://[::1]/"), "[::1]")
        exact = "https://a.example/".ljust(458, "x")
        self.assertEqual(catalog.funding_host(exact), "a.example")
        self.assertEqual(catalog.funding_host(exact[:-2] + "é"), "a.example")
        for bad in (exact + "x", exact[:-1] + "é", "https://", "/foo", "http://a.org", "https://a.org:99999",
                    "https://a.org:0", "https://[::1]:0", "https://127.0.0.1./", "https://faß.example/",
                    "https://a.org@b.org", "https://a.org\\@b.org", "https://foo bar", "https://a.org\n",
                    "https://a.org/%xy", "https://a.org%2fb.org", "https://[::1]example.org"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                catalog.funding_host(bad)

    def test_hardware_declaration_roundtrips_and_validates(self):
        hw = {"memory_mb": 1024, "graphics": {"gles": "3.1", "vulkan": "1.2"},
              "gpu_tier": {"min": 2, "best": 3}, "cpu_tier": {"min": 1}}
        meta = catalog.metadata("pong", {"title": "Pong", "description": "Classic", "players": 2, "hardware": hw})
        self.assertEqual(meta["hardware"], hw)
        raw = json.dumps({
            "version": 1, "generated_at": NOW,
            "repos": [{"repo": REPO, "repo_id": 42, "owner_id": 7, "ref": "a" * 40,
                       "games": {"pong": meta}}],
        }).encode()
        _, repos = catalog.read_snapshot(raw, NOW)
        self.assertEqual(repos[REPO]["games"]["pong"]["hardware"], hw)

        # Legacy hardware.tier and unknown future keys are stripped on read
        # instead of dropping the game or breaking older consoles.
        meta_ext = catalog.metadata(
            "pong",
            {"title": "Pong", "description": "Classic", "players": 2,
             "hardware": {"tier": "standard", "memory_mb": 512, "future_field": {"x": 1}}},
        )
        self.assertEqual(meta_ext["hardware"], {"memory_mb": 512})
        raw_ext = json.dumps({
            "version": 1, "generated_at": NOW,
            "repos": [{"repo": REPO, "repo_id": 42, "owner_id": 7, "ref": "a" * 40,
                       "games": {"pong": {**meta_ext, "hardware": {**hw, "future_v2": 99}}}}],
        }).encode()
        _, repos_ext = catalog.read_snapshot(raw_ext, NOW)
        self.assertEqual(repos_ext[REPO]["games"]["pong"]["hardware"], hw)

        for bad_hw in ({"memory_mb": 0}, {"gpu_tier": {"min": 3, "best": 2}}, {"graphics": {"gl": "x"}}):
            with self.subTest(bad_hw=bad_hw), self.assertRaises(ValueError):
                catalog.metadata("pong", {"title": "Pong", "description": "", "players": 1, "hardware": bad_hw})
