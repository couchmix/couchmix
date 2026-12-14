"""Exercise kit release gates and retries without accessing GitHub."""
import copy
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

DEV = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV))
import distribution

spec = importlib.util.spec_from_file_location("build_release", DEV / "build-release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)

TAG = "v1.2.3"


class Release(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dist = self.root / "dist"
        self.remote = None
        self.writes = []
        self.interrupt = False
        self.repo = release.REPO
        self.visibility = "public"
        self.asset_files = {}
        self.public_get = self.enter_patch(mock.patch.object(release.urllib.request, "urlopen",
                                             side_effect=self.anonymous_get))

    def anonymous_get(self, url, timeout):
        self.assertFalse(self.remote["isDraft"])
        base = f"https://github.com/{self.repo}/releases/download/{TAG}/"
        self.assertTrue(url.startswith(base))
        name = url[len(base):]
        path = self.asset_files.get(name, self.dist / name)
        return io.BytesIO(path.read_bytes())

    def enter_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def gh(self, operation, action, tag, *args):
        if operation == "api":
            if action == f"repos/{self.repo}":
                self.assertEqual((tag, args), ("--jq", (".visibility",)))
                return self.visibility
            self.assertEqual((action, tag, args), ("--method", "DELETE", (f"repos/{self.repo}/releases/assets/12",)))
            self.assertTrue(self.remote["isDraft"])
            self.remote["assets"] = [item for item in self.remote["assets"] if item.get("state") != "starter"]
            self.writes.append("remove-starter")
            return
        self.assertEqual((operation, tag, args[:2]), ("release", TAG, ("-R", self.repo)))
        self.writes.append(action)
        if action == "create":
            self.assertIn("--draft", args)
            self.assertEqual("--verify-tag" in args, self.repo == release.REPO)
            self.assertIsNone(self.remote)
            self.remote = {"tagName": tag, "isDraft": True, "body": args[args.index("--notes") + 1], "assets": []}
        elif action == "upload":
            self.assertTrue(self.remote["isDraft"])
            for path in map(Path, args[2:]):
                self.assertNotIn(path.name, {a["name"] for a in self.remote["assets"]})
                self.remote["assets"].append({"name": path.name, "digest": "sha256:" + release.sha256(path)})
                if self.interrupt:
                    self.interrupt = False
                    raise ValueError("upload interrupted")
        elif action == "edit":
            self.assertIn("--draft=false", args)
            self.assertEqual("--verify-tag" in args, self.repo == release.REPO)
            self.remote["isDraft"] = False
        elif action == "delete":
            self.assertIn("--yes", args)
            self.assertNotIn("--cleanup-tag", args)
            self.assertTrue(self.remote["isDraft"])
            self.remote = None
        else:
            self.fail(action)

    def test_release_reproducible_and_resumable(self):
        release.build(TAG, self.dist)
        copy_dir = self.root / "rebuild"
        release.build(TAG, copy_dir)
        self.assertEqual({p.name: release.sha256(p) for p in self.dist.iterdir()},
                         {p.name: release.sha256(p) for p in copy_dir.iterdir()})
        with zipfile.ZipFile(self.dist / "couchmix.pyz") as app:
            self.assertEqual(app.namelist(), sorted(app.namelist()))
            self.assertEqual({f.date_time for f in app.infolist()}, {(1980, 1, 1, 0, 0, 0)})
            self.assertLessEqual(release.STARTER, set(app.namelist()))
        self.enter_patch(mock.patch.object(distribution, "_release", side_effect=lambda *_: copy.deepcopy(self.remote)))
        self.enter_patch(mock.patch.object(distribution, "_gh", side_effect=self.gh))
        self.interrupt = True
        with self.assertRaisesRegex(ValueError, "interrupted"):
            release.publish(TAG, self.dist)
        self.assertTrue(self.remote["isDraft"])
        self.remote["assets"].append({"name": "install.sh", "state": "starter", "size": 0,
                                      "apiUrl": f"https://api.github.com/repos/{release.REPO}/releases/assets/12"})
        release.publish(TAG, copy_dir)
        self.assertFalse(self.remote["isDraft"])
        self.assertEqual(self.writes, ["create", "upload", "remove-starter", "upload", "edit"])
        release.publish(TAG, self.dist)
        self.assertEqual(len(self.writes), 5)
        self.remote["assets"][0]["digest"] = "sha256:" + "0" * 64
        with self.assertRaisesRegex(ValueError, "differs"):
            release.publish(TAG, self.dist)
        self.assertEqual(len(self.writes), 5)

    def test_dedicated_public_release_repository(self):
        self.repo = "Studio/public-kits"
        release.build(TAG, self.dist, self.repo)
        version = subprocess.check_output([sys.executable, "-I", self.dist / "couchmix.pyz", "--version"],
                                          cwd=self.root, text=True)
        self.assertEqual(version.strip(), "couchmix " + release.version(TAG))
        prefix = f"https://github.com/{self.repo}/releases/download/"
        with zipfile.ZipFile(self.dist / "couchmix.pyz") as app:
            self.assertEqual(app.read("kit/repository.txt").decode("ascii").strip(), self.repo)
        for name in ("install.sh", "install.ps1"):
            self.assertIn(prefix, (self.dist / name).read_text())

        def view(repo, tag):
            self.assertEqual((repo, tag), (self.repo, TAG))
            return copy.deepcopy(self.remote)
        self.enter_patch(mock.patch.object(distribution, "_release", side_effect=view))
        self.enter_patch(mock.patch.object(distribution, "_gh", side_effect=self.gh))
        self.visibility = "private"
        with self.assertRaisesRegex(ValueError, "must be public"):
            release.publish(TAG, self.dist, self.repo)
        self.assertEqual(self.writes, [])
        self.visibility = "public"
        release.publish(TAG, self.dist, self.repo)
        self.assertEqual(self.writes, ["create", "upload", "edit"])
        self.assertEqual(self.public_get.call_count, len(list(self.dist.iterdir())))
        self.public_get.side_effect = lambda *a, **kw: io.BytesIO(b"wrong public asset")
        with self.assertRaisesRegex(ValueError, "anonymous download differs"):
            release.publish(TAG, self.dist, self.repo)
        self.assertEqual(self.writes, ["create", "upload", "edit"])

    def test_retagged_or_rehomed_candidates_cannot_publish(self):
        self.enter_patch(mock.patch.object(distribution, "_gh", side_effect=self.gh))
        remote = self.enter_patch(mock.patch.object(distribution, "_release"))
        release.build(TAG, self.dist, "Studio/public-kits")
        with self.assertRaisesRegex(ValueError, "repository does not match"):
            release.publish(TAG, self.dist)
        release.build(TAG, self.dist)
        app = self.dist / "couchmix.pyz"
        with zipfile.ZipFile(app) as source:
            resources = {name: source.read(name) for name in source.namelist() if name != "kit/version.txt"}
        with zipfile.ZipFile(app, "w") as candidate:
            for name, contents in resources.items():
                candidate.writestr(name, contents)
            candidate.writestr("kit/version.txt", "1.2.2")
        with self.assertRaisesRegex(ValueError, "version does not match release tag"):
            release.publish(TAG, self.dist)
        remote.assert_not_called()

    def add_build_records(self, image):
        directory = image.with_name(image.name.removesuffix(".img.xz") + ".records")
        directory.mkdir()
        for name in ("base.txt", "packages.tsv", "apt-sources.list", "apt-policy.txt",
                     "bsp.tsv", "bsp-sources.txt", "apt-preferences.txt"):
            (directory / name).write_text(name + "\n")
        archive = directory.with_suffix(".records.zip")
        self.asset_files[archive.name] = archive

    def make_board_images(self):
        images_dir = self.root / "images"
        images_dir.mkdir()
        expected_images = []
        for board in release._load_image_publish().PUBLIC_BOARDS:
            folder = images_dir / f"couchmix-image-{board}"
            folder.mkdir()
            img = folder / f"couchmix-launcher-{board}-20261208-{TAG}.img.xz"
            img.write_bytes(f"verified {board} image".encode())
            self.add_build_records(img)
            digest = release.sha256(img)
            sidecar = folder / (img.name + ".sha256")
            sidecar.write_bytes(f"{digest}  {img.name}\n".encode())
            self.asset_files[img.name] = img
            self.asset_files[sidecar.name] = sidecar
            expected_images.append(img.name)
        return images_dir, expected_images

    def test_signed_release_checks_repair_keys_and_payload_before_publishing(self):
        sha = "cd" * 20
        release.build(TAG, self.dist)
        images_dir, _ = self.make_board_images()
        signers = self.root / "update-signers"
        for name in ("release", "recovery"):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", self.root / name], check=True)
            with signers.open("a") as allowed:
                allowed.write("release@couchmix " + (self.root / (name + ".pub")).read_text())
        self.enter_patch(mock.patch.object(release, "SIGNERS", signers))
        self.enter_patch(mock.patch.object(distribution, "_release", side_effect=lambda *_: copy.deepcopy(self.remote)))
        self.enter_patch(mock.patch.object(distribution, "_gh", side_effect=self.gh))
        def publish():
            with mock.patch.object(subprocess, "check_output", return_value=sha + "\n"):
                release.publish(TAG, self.dist, images_dir=images_dir, sha=sha, ota=True)

        with self.assertRaisesRegex(ValueError, "repair kit"):
            publish()
        cli = self.dist / "couchmix.pyz"
        with zipfile.ZipFile(cli) as original, zipfile.ZipFile(self.root / "new.pyz", "w") as updated:
            for name in original.namelist():
                updated.writestr(name, signers.read_bytes() if name == "kit/update-signers" else original.read(name))
        (self.root / "new.pyz").replace(cli)
        for name in release.INSTALLERS:
            (self.dist / name).write_bytes(release.installer_bytes(name, TAG, release.sha256(cli), self.repo))
        for board in release._load_image_publish().PUBLIC_BOARDS:
            folder = images_dir / ("couchmix-image-" + board)
            stem = f"couchmix-ota-{board}-{TAG}"
            bundle = folder / (stem + ".tar.zst")
            bundle.write_bytes(board.encode())
            manifest = folder / (stem + "-manifest.json")
            manifest.write_text(json.dumps(dict(schema=1, board=board, version=TAG[1:], tag=TAG, channel="stable",
                                                revision=sha, asset=bundle.name, size=bundle.stat().st_size,
                                                sha256=release.sha256(bundle))))
            subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-f", self.root / "release", "-n",
                            "couchmix-ota-v1", manifest], check=True)
            self.asset_files.update({p.name: p for p in folder.glob(stem + "*")})
        changed = self.asset_files[f"couchmix-ota-rock5c-{TAG}.tar.zst"]
        original = changed.read_bytes()
        changed.write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "bundle size"):
            publish()
        self.assertEqual(self.writes, [])
        changed.write_bytes(original)
        publish()
        self.assertEqual(self.writes, ["create", "upload", "edit"])
        self.assertEqual({a["name"] for a in self.remote["assets"]},
                         {"couchmix.pyz", "install.sh", "install.ps1", *self.asset_files})

    def test_release_publishes_cli_and_board_images_together(self):
        sha = "cd" * 20
        release.build(TAG, self.dist)
        images_dir, expected_images = self.make_board_images()

        self.enter_patch(mock.patch.object(distribution, "_release", side_effect=lambda *_: copy.deepcopy(self.remote)))
        self.enter_patch(mock.patch.object(distribution, "_gh", side_effect=self.gh))
        with mock.patch.object(subprocess, "check_output", return_value=sha + "\n"):
            release.publish(TAG, self.dist, images_dir=images_dir, sha=sha)
            # Retrying an already published release with identical assets is a no-op.
            release.publish(TAG, self.dist, images_dir=images_dir, sha=sha)

        self.assertEqual(self.writes, ["create", "upload", "edit"])
        uploaded_names = {a["name"] for a in self.remote["assets"]}
        self.assertEqual(uploaded_names, {"couchmix.pyz", "install.sh", "install.ps1", *self.asset_files})
        self.assertIn("https://developer.couchmix.gg/docs/start/install/", self.remote["body"])
        self.assertIn("https://couchmix.gg/devices/guides/", self.remote["body"])
        self.assertIn(f"https://github.com/{release.REPO}/commit/{sha}", self.remote["body"])
        self.assertIn(release._load_image_publish().IMAGE_NOTICE, self.remote["body"])
        for img_name in expected_images:
            self.assertIn(img_name, self.remote["body"])
            archive = self.asset_files[img_name.removesuffix(".img.xz") + ".records.zip"]
            with zipfile.ZipFile(archive) as contents:
                self.assertEqual(contents.read("packages.tsv"), b"packages.tsv\n")
                self.assertEqual("bsp-sources.txt" in contents.namelist(), "-x86_64-" not in img_name)


    def test_release_rejects_invalid_sha_or_incomplete_board_images(self):
        release.build(TAG, self.dist)
        images_dir = self.root / "images"
        images_dir.mkdir()
        self.enter_patch(mock.patch.object(distribution, "_gh", side_effect=self.gh))
        remote = self.enter_patch(mock.patch.object(distribution, "_release"))
        with self.assertRaisesRegex(ValueError, "40-character commit SHA"):
            release.publish(TAG, self.dist, images_dir=images_dir, sha="short")
        with self.assertRaisesRegex(ValueError, "board artifacts"):
            release.publish(TAG, self.dist, images_dir=images_dir, sha="ef" * 20)
        remote.assert_not_called()

    def test_release_replaces_stale_draft_when_board_images_are_rebuilt(self):
        sha = "cd" * 20
        release.build(TAG, self.dist)

        def write_images(marker):
            images_dir = self.root / f"images-{marker}"
            images_dir.mkdir()
            self.asset_files.clear()
            for board in release._load_image_publish().PUBLIC_BOARDS:
                folder = images_dir / f"couchmix-image-{board}"
                folder.mkdir()
                img = folder / f"couchmix-launcher-{board}-20261208-{TAG}.img.xz"
                img.write_bytes(f"{marker} {board} image".encode())
                self.add_build_records(img)
                digest = release.sha256(img)
                sidecar = folder / (img.name + ".sha256")
                sidecar.write_bytes(f"{digest}  {img.name}\n".encode())
                self.asset_files[img.name] = img
                self.asset_files[sidecar.name] = sidecar
            return images_dir

        first_images = write_images("first")
        self.enter_patch(mock.patch.object(distribution, "_release", side_effect=lambda *_: copy.deepcopy(self.remote)))
        self.enter_patch(mock.patch.object(distribution, "_gh", side_effect=self.gh))
        self.interrupt = True
        with mock.patch.object(subprocess, "check_output", return_value=sha + "\n"):
            with self.assertRaisesRegex(ValueError, "interrupted"):
                release.publish(TAG, self.dist, images_dir=first_images, sha=sha)
            self.assertTrue(self.remote["isDraft"])

            # A full workflow re-run rebuilds non-reproducible board images for the same kit+tag.
            rebuilt_images = write_images("rebuilt")
            release.publish(TAG, self.dist, images_dir=rebuilt_images, sha=sha)
            self.assertFalse(self.remote["isDraft"])
            self.assertEqual(self.writes, ["create", "upload", "delete", "create", "upload", "edit"])

            # Once published, rebuilt images must never overwrite the live release.
            third_images = write_images("third")
            with self.assertRaisesRegex(ValueError, "belongs to a different release"):
                release.publish(TAG, self.dist, images_dir=third_images, sha=sha)
