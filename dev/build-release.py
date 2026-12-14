#!/usr/bin/env python3
"""Build the versioned development kit or publish a verified, complete kit from CI."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.request
import zipfile
from kit_source import DEFAULT_REPOSITORY as REPO, INSTALLERS, installer_bytes, repository_name

DEV = Path(__file__).resolve().parent
SIGNERS = DEV.parent / "image/update-keys/update-signers"
STARTER = {f"kit/starter/{name}" for name in ("couchmix.json", "bin/game", "cover.png",
                                               ".github/workflows/release.yml", "build.py", "src/main.c")}


def _load_image_publish():
    spec = importlib.util.spec_from_file_location("couchmix_image_publish", DEV.parent / "image/publish.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def version(tag):
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?", tag):
        raise ValueError("a versioned release tag is required (for example v0.1.0)")
    return tag[1:]


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def package_records(image):
    stem = image.name.removesuffix(".img.xz")
    records = image.with_name(stem + ".records")
    names = ["base.txt", "packages.tsv", "apt-sources.list", "apt-policy.txt"]
    if not image.name.startswith("couchmix-launcher-x86_64-"):
        names.extend(["bsp.tsv", "bsp-sources.txt", "apt-preferences.txt"])
    archive = image.with_name(stem + ".records.zip")
    if records.is_symlink() or not records.is_dir():
        raise ValueError(f"Missing build records for {image.name}")
    with zipfile.ZipFile(archive, "w") as out:
        for name in names:
            path = records / name
            if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
                raise ValueError(f"Missing build record {name} for {image.name}")
            # Fixed timestamps keep a retry against the same downloaded artifacts idempotent.
            out.writestr(zipfile.ZipInfo(name), path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    return archive


def build(tag, dist, repository=REPO):
    ver = version(tag)
    repository = repository_name(repository)
    dist.mkdir(parents=True, exist_ok=True)
    subprocess.run([sys.executable, DEV / "build-zipapp.py", "--version", ver, "--repository", repository,
                    "-o", dist / "couchmix.pyz"], check=True)
    subprocess.run([sys.executable, DEV / "render-installers.py", "--tag", tag, "--dist-dir", dist,
                    "--repository", repository], check=True)


def publish(tag, dist, repository=REPO, *, images_dir=None, sha=None, ota=False):
    from distribution import _gh, _release, _verified_assets
    repository = repository_name(repository)
    if _gh("api", f"repos/{repository}", "--jq", ".visibility") != "public":
        raise ValueError(f"{repository} must be public for anonymous installer downloads")
    kit_names = {*INSTALLERS, "couchmix.pyz"}
    if set(path.name for path in dist.iterdir()) != kit_names:
        raise ValueError("release artifact set is incomplete or contains unexpected files")
    kit_hashes = {name: sha256(dist / name) for name in sorted(kit_names)}
    with zipfile.ZipFile(dist / "couchmix.pyz") as app:
        if ("kit/version.txt" not in app.namelist()
                or app.read("kit/version.txt").decode("utf-8").strip() != version(tag)):
            raise ValueError(f"CLI version does not match release tag {tag}")
        if ("kit/repository.txt" not in app.namelist()
                or app.read("kit/repository.txt").decode("utf-8").strip() != repository):
            raise ValueError(f"CLI repository does not match {repository}")
        if not STARTER <= set(app.namelist()):
            raise ValueError("CLI is missing couchmix new's starter project")
        if ota and ("kit/update-signers" not in app.namelist() or app.read("kit/update-signers") != SIGNERS.read_bytes()):
            raise ValueError("The repair kit and OS must trust the same release keys")
    for name in INSTALLERS:
        if (dist / name).read_bytes() != installer_bytes(name, tag, kit_hashes["couchmix.pyz"], repository):
            raise ValueError(f"{name} does not install the verified CLI")
    files = {name: dist / name for name in kit_names}
    hashes = dict(kit_hashes)
    identity = hashlib.sha256(json.dumps(kit_hashes, sort_keys=True).encode()).hexdigest()
    kit_notes = f"Couchmix development kit {tag}\n\nKit SHA-256: {identity}"
    notes = (kit_notes + "\n\n## Getting started\n\n"
             "- [Install the dev kit](https://developer.couchmix.gg/docs/start/install/) on macOS, Linux or Windows.\n"
             f"- Run `couchmix --version` to check for `{version(tag)}`. "
             "[Create and playtest a game](https://developer.couchmix.gg/docs/start/first-game/).")
    if images_dir is not None:
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError("a 40-character commit SHA is required when publishing board images")
        image_publish = _load_image_publish()
        image_paths, image_digests = image_publish.candidates(images_dir, image_publish.PUBLIC_BOARDS, sha)
        if files.keys() & image_paths.keys():
            raise ValueError("board image artifact collides with development kit assets")
        for name, path in image_paths.items():
            files[name] = Path(path)
            hashes[name] = image_digests[name].removeprefix("sha256:")
        image_lines = []
        for name in sorted(image_paths):
            if name.endswith(".img.xz"):
                record = package_records(files[name])
                files[record.name] = record
                hashes[record.name] = sha256(record)
                image_lines.extend((f"{name}  {image_digests[name]}", f"{record.name}  sha256:{hashes[record.name]}"))
        notes += ("\n- [Choose a console image](https://couchmix.gg/devices/guides/) for your board or x86-64 PC.\n\n"
                  f"## Console images\n\n[Source revision](https://github.com/{REPO}/commit/{sha})\n\n"
                  + image_publish.THIRD_PARTY_NOTICE + "\n\nEach image's .records.zip lists the installed "
                  "packages, versions and APT sources. ARM archives also identify the board inputs and their upstream sources.")
        notes += "\n\n### Verified images and build records (SHA-256)\n\n```text\n" + "\n".join(image_lines) + "\n```"
    if ota:
        sys.path.insert(0, str(DEV.parent / "console"))
        from updater.artifacts import manifest_name, production_keys, verify_bundle, verify_manifest
        if repository != REPO or images_dir is None:
            raise ValueError("Signed OTA publication requires the official release repository and all board images")
        production_keys(SIGNERS)
        notes += "\n\n### Signed updates\n"
        for board in image_publish.PUBLIC_BOARDS:
            manifests = list(images_dir.rglob(manifest_name(board, tag)))
            if len(manifests) != 1:
                raise ValueError(f"Expected one signed {board} manifest")
            path = manifests[0]
            sig = Path(str(path) + ".sig")
            doc = verify_manifest(path.read_bytes(), sig.read_bytes(), SIGNERS)
            if (doc["board"], doc["tag"], doc["revision"]) != (board, tag, sha):
                raise ValueError("OTA manifest does not identify this board, tag and commit")
            bundle = path.parent / doc["asset"]
            verify_bundle(bundle, doc)
            for asset in (path, sig, bundle):
                files[asset.name] = asset
                hashes[asset.name] = doc["sha256"] if asset == bundle else sha256(asset)
            notes += f"\n- {board} OTA SHA-256: {doc['sha256']}"
    names = set(files)
    # The source repository already has the triggering git tag. A dedicated
    # artifacts repository gets its release tag on its own default branch.
    verify_tag = ["--verify-tag"] if repository.lower() == REPO.lower() else []
    release = _release(repository, tag)

    def verified(record, recover=False):
        if not record or record["tagName"] != tag or record["body"].strip() != notes:
            raise ValueError(f"{tag} is absent or belongs to a different release")
        return _verified_assets(repository, record, {name: "sha256:" + digest for name, digest in hashes.items()},
                                recover=recover)

    if release and release["isDraft"] and images_dir is not None and release["tagName"] == tag:
        existing_body = release["body"].strip()
        if existing_body != notes and (existing_body == kit_notes or existing_body.startswith(kit_notes + "\n\n")):
            # A full workflow re-run rebuilds non-reproducible board images for the same
            # verified kit and tag. Replace only that stale draft; never touch the git tag.
            _gh("release", "delete", tag, "-R", repository, "--yes")
            release = None
    if release and (release["tagName"] != tag or release["body"].strip() != notes):
        raise ValueError(f"{tag} belongs to a different release")
    if release and not release["isDraft"] and verified(release) != names:
        raise ValueError("published release is incomplete")
    if release is None or release["isDraft"]:
        if release is None:
            flags = ["--prerelease"] if "-" in tag else []
            _gh("release", "create", tag, "-R", repository, *verify_tag, "--draft", "--title", tag, "--notes", notes, *flags)
            release = _release(repository, tag)
        missing = names - verified(release, recover=True)
        if missing and not release["isDraft"]:
            raise ValueError("published release is incomplete")
        if release["isDraft"]:
            if missing:
                _gh("release", "upload", tag, "-R", repository, *(str(files[name]) for name in sorted(missing)))
            if verified(_release(repository, tag)) != names:
                raise ValueError("not all release assets have verified SHA-256 digests")
            _gh("release", "edit", tag, "-R", repository, *verify_tag, "--draft=false")
    verify_downloads(repository, tag, hashes)


def verify_downloads(repository, tag, hashes):
    """Check the public installer URLs, including on a retry of a completed release."""
    for name, expected in hashes.items():
        url = f"https://github.com/{repository}/releases/download/{tag}/{name}"
        with urllib.request.urlopen(url, timeout=120) as response:
            digest = hashlib.sha256()
            for chunk in iter(lambda: response.read(1 << 20), b""):
                digest.update(chunk)
        if digest.hexdigest() != expected:
            raise ValueError(f"anonymous download differs from the tested asset: {url}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--ota", action="store_true", help="require signed OTA artifacts for all boards")
    parser.add_argument("--publish", action="store_true", help="verify and publish an already-tested CI candidate")
    parser.add_argument("--dist-dir", type=Path, default=Path("dist"))
    parser.add_argument("--images-dir", type=Path, default=None, help="verified board image artifacts directory to include in the release")
    parser.add_argument("--sha", default=None, help="commit SHA that produced the board images (required with --images-dir)")
    parser.add_argument("--repository", default=os.environ.get("COUCHMIX_RELEASE_REPOSITORY") or REPO, help="public GitHub OWNER/REPO for the versioned release assets")
    args = parser.parse_args()
    try:
        if args.publish:
            publish(args.tag, args.dist_dir, args.repository, images_dir=args.images_dir, sha=args.sha, ota=args.ota)
        else:
            build(args.tag, args.dist_dir, args.repository)
    except (ValueError, OSError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        sys.exit(f"development kit release: {error}")
