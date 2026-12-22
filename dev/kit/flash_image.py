"""Resolve a board image and verify its compressed bytes before opening any target."""
import hashlib
import importlib.resources
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import quote

from cli_common import Fail, say
from .artifacts import _release_stream, cache_root

CHUNK = 1 << 20
RK_BOARDS = ("rock5c", "opi5b")
FASTBOOT_BOARDS = ("odin2portal", "odin3")
DISK_ONLY_BOARDS = ("x86_64", "opi6")
BOARDS = ("pi5", *RK_BOARDS, *DISK_ONLY_BOARDS, *FASTBOOT_BOARDS)
# ARM64 UEFI handhelds and Orange Pi 6 share an ESP format despite using different writers.
ARM64_GRUB_BOARDS = ("odin2portal", "odin3", "opi6")
RELEASES_PER_PAGE = 100
MAX_RELEASE_PAGES = 10
PROGRESS_BYTES = 64 * CHUNK


def cache_dir():
    return cache_root() / "images"


def file_board(name):
    return next((board for board in BOARDS if name.startswith(f"couchmix-launcher-{board}-")), None)


def checksum(data, name):
    match = re.fullmatch(rb"([0-9a-fA-F]{64})(?:[ \t]+\*?([^\r\n]+))?\r?\n?", data)
    if not match or (match[2] is not None and match[2] != os.fsencode(name)):
        raise Fail(f"invalid SHA-256 checksum for {name}")
    return match[1].decode("ascii").lower()


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def repository():
    resource = importlib.resources.files("kit").joinpath("repository.txt")
    repo = resource.read_text(encoding="ascii").strip() if resource.is_file() else "couchmix/couchmix"
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo) or repo.split("/")[1] in (".", ".."):
        raise Fail("invalid image release repository")
    return repo


def latest_release(repo, board, *, prerelease=False):
    pattern = re.compile(rf"couchmix-launcher-{re.escape(board)}-[a-zA-Z0-9._-]+\.img\.xz")
    saw_prerelease = False
    for page in range(1, MAX_RELEASE_PAGES + 1):
        url = f"https://api.github.com/repos/{repo}/releases?per_page={RELEASES_PER_PAGE}&page={page}"
        with _release_stream(url) as stream:
            data = stream.read()
        # curl reports transport/HTTP failures on leaving the stream context.
        # Parse only after a successful transfer so callers get its diagnostic.
        releases = json.loads(data)
        if not isinstance(releases, list):
            raise Fail("invalid image release list from GitHub")
        for release in releases:
            if release.get("draft"):
                continue
            assets = {a["name"]: a for a in release.get("assets", [])}
            names = [name for name in assets if pattern.fullmatch(name)]
            if not names:
                continue
            if release.get("prerelease") and not prerelease:
                saw_prerelease = True
                continue
            if len(names) != 1 or names[0] + ".sha256" not in assets:
                raise Fail(f"ambiguous or incomplete {board} image release; supply --image PATH")
            name = names[0]
            return release["tag_name"], name, assets[name].get("digest")
        if len(releases) < RELEASES_PER_PAGE:
            if saw_prerelease and not prerelease:
                raise Fail(f"no stable {board} image release has been published; pass --prerelease or supply --image PATH")
            raise Fail(f"no {board} image release has been published; supply --image PATH")
    raise Fail(f"no {board} image among the latest {RELEASES_PER_PAGE * MAX_RELEASE_PAGES} releases; supply --image PATH")


def resolve(path, board, *, prerelease=False):
    if path:
        image = Path(path).expanduser().resolve()
        if not image.is_file() or not image.name.endswith((".img", ".img.xz")):
            raise Fail("--image requires a regular .img or .img.xz file")
        return image
    repo = repository()
    tag, name, digest = latest_release(repo, board, prerelease=prerelease)
    base = f"https://github.com/{repo}/releases/download/{quote(tag, safe='')}/{name}"
    with _release_stream(base + ".sha256") as stream:
        data = stream.read(4097)
    if len(data) > 4096:
        raise Fail(f"release checksum for {name} is too large")
    expected = checksum(data, name)
    if digest is not None and digest != "sha256:" + expected:
        raise Fail(f"release and sidecar SHA-256 disagree for {name}")
    folder = cache_dir() / expected
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    image = folder / name
    if image.is_file() and file_digest(image) == expected:
        return image
    say(f"Downloading {name} from {repo} …")
    with tempfile.TemporaryDirectory(dir=folder) as work:
        staged = Path(work) / name
        sha = hashlib.sha256()
        received = shown = 0
        with _release_stream(base) as source, staged.open("xb") as dest:
            for chunk in iter(lambda: source.read(CHUNK), b""):
                sha.update(chunk)
                dest.write(chunk)
                received += len(chunk)
                if received - shown >= PROGRESS_BYTES:
                    say(f"Downloaded {received // CHUNK} MiB of {name}", stream=sys.stderr)
                    shown = received
        if sha.hexdigest() != expected:
            raise Fail(f"SHA-256 mismatch for {name}")
        os.replace(staged, image)
    return image
