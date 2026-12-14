"""Image artifacts must match the verified build before a draft becomes visible."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import publish


class PublishTests(unittest.TestCase):
    sha = "01" * 20
    tag = "images-123-1"

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp)
        self.expected = {}
        for board in publish.PUBLIC_BOARDS:
            folder = self.root / ("couchmix-image-" + board)
            folder.mkdir()
            image = folder / f"couchmix-launcher-{board}-20261208-v0.2.0-100-g{self.sha[:12]}.img.xz"
            image.write_bytes(("verified " + board).encode())
            digest = hashlib.sha256(image.read_bytes()).hexdigest()
            checksum = folder / (image.name + ".sha256")
            checksum.write_bytes(f"{digest}  {image.name}\n".encode())
            self.expected[image.name] = "sha256:" + digest
            self.expected[checksum.name] = "sha256:" + hashlib.sha256(checksum.read_bytes()).hexdigest()
        self.git = self.enterContext(mock.patch.object(publish.subprocess, "check_output", return_value=self.sha + "\n"))
        self.gh = self.enterContext(mock.patch.object(publish, "_gh", side_effect=self.gh_call))
        self.record = None
        self.uploaded = {}
        self.corrupt = False
        self.tag_sha = None
        self.mutations = []

    def gh_call(self, *args, missing_ok=False):
        if args[0] == "api":
            return None if self.tag_sha is None else json.dumps({"object": {"sha": self.tag_sha}})
        command = args[1]
        if command == "view":
            return None if self.record is None else json.dumps(dict(self.record, assets=list(self.uploaded.values())))
        self.mutations.append(command)
        if command == "create":
            self.assertIn("--draft", args)
            self.assertIn("--prerelease", args)
            self.assertIn("--latest=false", args)
            self.record = {"tagName": args[2], "targetCommitish": args[args.index("--target") + 1],
                           "body": args[args.index("--notes") + 1], "isDraft": True, "isPrerelease": True}
        elif command == "upload":
            self.assertTrue(self.record["isDraft"])
            for filename in args[5:]:
                path = Path(filename)
                actual = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
                self.uploaded[path.name] = {"name": path.name, "state": "uploaded",
                                            "digest": "sha256:bad" if self.corrupt else actual}
        else:
            self.assertEqual(command, "edit")
            self.assertEqual({k: v["digest"] for k, v in self.uploaded.items()}, self.expected)
            self.assertIn("--draft=false", args)
            self.assertIn("--latest=false", args)
            self.record["isDraft"] = False
            self.tag_sha = self.sha

    def publish(self):
        publish.publish(self.root, publish.PUBLIC_BOARDS, "owner/repo", self.sha, self.tag)

    def test_upload_verify_then_publish_and_retry(self):
        self.publish()
        self.assertEqual(self.mutations, ["create", "upload", "edit"])
        self.publish()
        self.assertEqual(self.mutations, ["create", "upload", "edit"])

    def test_release_notes_include_warranty_and_license_notices(self):
        self.publish()
        notes = self.record["body"]
        self.assertIn("as is, without warranty", notes)
        self.assertIn("https://couchmix.gg/terms/", notes)
        self.assertIn("Couchmix code is licensed under the MIT License", notes)
        self.assertIn(publish.THIRD_PARTY_NOTICE, notes)

    def test_corrupted_upload_never_published(self):
        self.corrupt = True
        with self.assertRaisesRegex(ValueError, "differs"):
            self.publish()
        self.assertEqual(self.mutations, ["create", "upload"])
        self.assertTrue(self.record["isDraft"])
        # A draft from an unrelated build must not be touched on retry.
        self.record["targetCommitish"] = "02" * 20
        with self.assertRaisesRegex(ValueError, "different build"):
            self.publish()
        self.assertEqual(self.mutations, ["create", "upload"])

    def test_restricted_firmware_stays_out_of_public_images(self):
        self.assertIn("opi5b", publish.PUBLIC_BOARDS)
        with mock.patch.object(publish, "PUBLIC_BOARDS", tuple(b for b in publish.PUBLIC_BOARDS if b != "opi5b")):
            with self.assertRaisesRegex(ValueError, "distribution"):
                publish.publish(self.root, ("opi5b",), "owner/repo", self.sha, self.tag)
        self.gh.assert_not_called()

    def test_missing_board_refused(self):
        with self.assertRaisesRegex(ValueError, "board artifacts"):
            publish.candidates(self.root, ["pi5"], self.sha)
        self.gh.assert_not_called()

    def test_bad_sidecar_or_revision_refused_before_creating_draft(self):
        path = next(self.root.glob("*/*.sha256"))
        path.write_text("0" * 64 + "\n")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.publish()
        self.git.return_value = "00" * 20
        with self.assertRaisesRegex(ValueError, "revision differs"):
            self.publish()
        self.gh.assert_not_called()

    def test_conflicting_tag_refused_before_creating_draft(self):
        self.tag_sha = "02" * 20
        with self.assertRaisesRegex(ValueError, "different commit"):
            self.publish()
        self.assertEqual(self.mutations, [])


class PruneTests(unittest.TestCase):
    @staticmethod
    def _release(tag, published_at, *, prerelease=True, draft=False, boards=publish.PUBLIC_BOARDS):
        assets = []
        for board in boards:
            name = f"couchmix-launcher-{board}-20261208-abc123.img.xz"
            assets.extend([{"name": name}, {"name": name + ".sha256"}])
        return {"tag_name": tag, "published_at": published_at, "prerelease": prerelease,
                "draft": draft, "assets": assets}

    def test_prune_keeps_newest_images_prereleases_and_ignores_other_releases(self):
        releases = [
            self._release("v0.1.0", "2026-12-01T00:00:00Z", prerelease=False),
            self._release("v0.2.0-beta.1", "2026-12-02T00:00:00Z", prerelease=True),
            self._release("flash-tools-v1", "2026-12-01T00:00:00Z", prerelease=True, boards=()),
            self._release("images-10-1", "2026-12-01T00:00:00Z", draft=True),
            self._release("images-100-1", "2026-12-01T00:00:00Z"),
            self._release("images-200-1", "2026-12-02T00:00:00Z"),
            self._release("images-300-1", "2026-12-03T00:00:00Z"),
            self._release("images-400-1", "2026-12-04T00:00:00Z"),
            self._release("images-500-1", "2026-12-05T00:00:00Z"),
        ]
        deleted = []

        def fake_gh(*args, missing_ok=False):
            if args[:3] == ("api", "--paginate", "--slurp"):
                return json.dumps([releases[:4], releases[4:]])
            self.assertEqual(args[:2], ("release", "delete"))
            self.assertEqual(args[3:], ("-R", "owner/repo", "--yes", "--cleanup-tag"))
            deleted.append(args[2])
            return ""

        with mock.patch.object(publish, "_gh", side_effect=fake_gh):
            got = publish.prune("owner/repo", keep=3, keep_tag="images-500-1")
        self.assertEqual(got, ["images-200-1", "images-100-1"])
        self.assertEqual(deleted, ["images-200-1", "images-100-1"])

    def test_prune_preserves_last_release_covering_missing_board(self):
        releases = [
            self._release("images-400-1", "2026-12-04T00:00:00Z", boards=("pi5",)),
            self._release("images-300-1", "2026-12-03T00:00:00Z", boards=("pi5",)),
            self._release("images-200-1", "2026-12-02T00:00:00Z", boards=("pi5", "rock5c")),
            self._release("images-100-1", "2026-12-01T00:00:00Z", boards=("pi5", "rock5c")),
        ]
        deleted = []

        def fake_gh(*args, missing_ok=False):
            if args[0] == "api":
                return json.dumps([releases])
            deleted.append(args[2])
            return ""

        with mock.patch.object(publish, "_gh", side_effect=fake_gh):
            got = publish.prune("owner/repo", keep=2, keep_tag="images-400-1")
        # images-200-1 is kept to preserve rock5c coverage; only images-100-1 is pruned.
        self.assertEqual(got, ["images-100-1"])
        self.assertEqual(deleted, ["images-100-1"])

    def test_publish_with_keep_prunes_only_after_successful_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sha = "ab" * 20
            for board in publish.PUBLIC_BOARDS:
                folder = root / ("couchmix-image-" + board)
                folder.mkdir()
                image = folder / f"couchmix-launcher-{board}-20261208-{sha[:12]}.img.xz"
                image.write_bytes(board.encode())
                digest = hashlib.sha256(image.read_bytes()).hexdigest()
                (folder / (image.name + ".sha256")).write_bytes(f"{digest}  {image.name}\n".encode())
            record = None
            uploaded = {}
            events = []

            def fake_gh(*args, missing_ok=False):
                nonlocal record
                if args[0] == "api" and args[1] == "--paginate":
                    events.append("prune-list")
                    return json.dumps([[
                        self._release("images-999-1", "2026-12-08T00:00:00Z"),
                        self._release("images-888-1", "2026-12-07T00:00:00Z"),
                    ]])
                if args[0] == "api":
                    return None
                cmd = args[1]
                events.append(cmd)
                if cmd == "view":
                    return None if record is None else json.dumps(dict(record, assets=list(uploaded.values())))
                if cmd == "create":
                    record = {"tagName": args[2], "targetCommitish": args[args.index("--target") + 1],
                              "body": args[args.index("--notes") + 1], "isDraft": True, "isPrerelease": True}
                elif cmd == "upload":
                    for filename in args[5:]:
                        p = Path(filename)
                        uploaded[p.name] = {"name": p.name, "state": "uploaded",
                                            "digest": "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest()}
                elif cmd == "edit":
                    record["isDraft"] = False
                elif cmd == "delete":
                    pass
                return ""

            with mock.patch.object(publish.subprocess, "check_output", return_value=sha + "\n"), \
                 mock.patch.object(publish, "_gh", side_effect=fake_gh):
                publish.publish(root, publish.PUBLIC_BOARDS, "owner/repo", sha, "images-999-1", keep=1)
            self.assertLess(events.index("edit"), events.index("prune-list"))
            self.assertEqual(events[-1], "delete")
