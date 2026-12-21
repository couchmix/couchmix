"""Installed game identities and metadata shared by the delivery paths."""

import os
import re
from dataclasses import dataclass
from pathlib import Path

from runner import manifest

SLUG = manifest.SLUG
# A repository name may start with a dot (e.g. .github) but cannot be a path component.
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")


def repository(value):
    if not isinstance(value, str) or not REPO.fullmatch(value) or value.split("/")[1] in (".", ".."):
        raise ValueError("Enter a GitHub repository as owner/repo.")
    return value.lower()


def github_target(gid):
    """Split a GitHub game ID into a repository and the game's manifest key."""
    if isinstance(gid, str) and gid.startswith("github:"):
        repo, _, slug = gid[7:].rpartition("/")
        if repo.count("/") == 1 and SLUG.fullmatch(slug):
            return repository(repo), slug.lower()
    raise ValueError("Expected github:owner/repo/slug.")


def github_id(repo, slug):
    if not isinstance(slug, str) or not SLUG.fullmatch(slug):
        raise ValueError("Invalid game slug.")
    return f"github:{repository(repo)}/{slug.lower()}"


def parts(gid):
    """The source and its relative storage path, including the game slug."""
    if isinstance(gid, str):
        source, _, slug = gid.partition(":")
        if source == "github":
            repo, game = github_target(gid)
            return source, f"{repo}/{game}"
        if source == "dev" and SLUG.fullmatch(slug):
            return source, slug.lower()
        if source == "itch" and re.fullmatch("[1-9][0-9]{0,18}", slug) and int(slug) < 2**63:
            return source, slug
    raise ValueError("Invalid game ID.")


def canonical_id(gid):
    return ":".join(parts(gid))


def tree_size(root):
    seen = set()
    total = 0
    for folder, _, files in os.walk(root):
        for name in files:
            try:
                info = (Path(folder) / name).lstat()
                if info.st_nlink > 1:
                    inode = (info.st_dev, info.st_ino)
                    if inode in seen:
                        continue
                    seen.add(inode)
                total += info.st_size
            except FileNotFoundError:
                continue
    return total


@dataclass(frozen=True)
class Record:
    id: str
    source: str
    title: str
    install_dir: str
    cover: str | None
    pinned: bool
    size: int
    description: str
    players: int | None
    default_internet: bool
    tag: str | None
    asset_id: str | None
    prerelease: bool = False
    repo_id: int | None = None
    owner_id: int | None = None
    content_rating: dict | None = None
    itch_release: dict | None = None
    multi_profile: bool = False
    hardware: dict | None = None


def directory_record(gid, path, title=None, pinned=True, *, tag=None, asset_id=None, prerelease=False,
                     target=None, expected_slug=None):
    source, slug = parts(gid)
    if path.is_symlink() or not path.is_dir():
        raise ValueError("The game directory is missing.")
    expected = slug.rsplit("/", 1)[-1]
    if source == "itch":
        if (not isinstance(expected_slug, str) or not SLUG.fullmatch(expected_slug)
                or expected_slug != expected_slug.lower()):
            raise ValueError("Missing the release manifest slug.")
        expected = expected_slug
    try:
        game = manifest.load_tree(path, title=title or expected, arch=target)
    except manifest.Refused as exc:
        raise ValueError(str(exc)) from exc
    if game.slug != expected:
        raise ValueError(f"Expected game {expected!r} in couchmix.json, found {game.slug!r}.")
    if target is not None and target != game.arch:
        raise ValueError("The game does not match its release target.")
    cover = (path / game.cover) if game.cover else None
    return Record(
        gid,
        source,
        game.name,
        str(path),
        str(cover) if cover else None,
        pinned,
        tree_size(path),
        game.description,
        game.players,
        game.internet,
        tag,
        asset_id,
        bool(prerelease),
        content_rating=game.content_rating,
        multi_profile=game.multi_profile,
        hardware=game.hardware,
        itch_release={"hardware": game.hardware} if source == "itch" else None,
    )
