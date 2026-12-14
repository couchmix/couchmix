"""Publish the image workflow's verified board artifacts as one prerelease."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from board_matrix import profiles
from distribution import _gh, _sha, _verified_assets
from kit.flash_image import BOARDS

# Release-enabled boards (RELEASE=1 in image/boards/<board>/board.conf).
PUBLIC_BOARDS = tuple(profiles(Path(__file__).resolve().parents[1], release=True))
THIRD_PARTY_NOTICE = ("Third-party software and firmware retain their upstream licenses. See "
                      "/usr/share/doc/<package>/copyright on the console for notices. To request corresponding "
                      "source for GPL-covered software in this release, open a repository issue with the tag and package name.")
IMAGE_NOTICE = ("These images are provided as is, without warranty. "
                "See the [Couchmix terms](https://couchmix.gg/terms/).\n\n"
                f"Couchmix code is licensed under the MIT License. {THIRD_PARTY_NOTICE}")
KEEP_PRERELEASES = 3
PRERELEASE_TAG = re.compile(r"images-([0-9]+)-([0-9]+)")


def candidates(root, boards, sha):
    """Each selected board supplies precisely one verified image/checksum pair."""
    if set(boards) - set(PUBLIC_BOARDS):
        raise ValueError("board firmware has not been cleared for public distribution")
    expected = {f"couchmix-image-{board}" for board in boards}
    if {p.name for p in root.iterdir()} != expected:
        raise ValueError("unexpected or missing board artifacts")
    paths, hashes = {}, {}
    for board in boards:
        directory = root / f"couchmix-image-{board}"
        images = list(directory.glob("*.img.xz"))
        if len(images) != 1:
            raise ValueError(f"expected one compressed image for {board}")
        image = images[0]
        sidecar = directory / (image.name + ".sha256")
        if (set(directory.glob("*.img.xz.sha256")) != {sidecar} or image.is_symlink() or sidecar.is_symlink()
                or not image.is_file() or not sidecar.is_file() or not image.stat().st_size):
            raise ValueError(f"incomplete or unexpected image and checksum files for {board}")
        name = re.fullmatch(rf"couchmix-launcher-{board}-[0-9]{{8}}-([a-zA-Z0-9][a-zA-Z0-9._-]*)\.img\.xz", image.name)
        if not name:
            raise ValueError(f"unexpected image filename for {board}")
        # build.sh uses git describe --always. Resolve both tagged and untagged
        # descriptions against the full checkout for this successful run.
        revision = name[1]
        built = subprocess.check_output(["git", "rev-parse", "--verify", "--end-of-options",
                                         revision + "^{commit}"], text=True).strip()
        if built != sha:
            raise ValueError(f"image revision differs from the verified workflow commit for {board}")
        digest = _sha(image)
        # image/pack.sh uses sha256sum, including the precise filename.
        if sidecar.stat().st_size > 4096 or sidecar.read_bytes() != f"{digest}  {image.name}\n".encode("ascii"):
            raise ValueError(f"SHA-256 mismatch for {image.name}")
        for p, hashed in ((image, digest), (sidecar, _sha(sidecar))):
            paths[p.name], hashes[p.name] = str(p), "sha256:" + hashed
    return paths, hashes


def _has_board(release, board):
    pattern = re.compile(rf"couchmix-launcher-{re.escape(board)}-[a-zA-Z0-9._-]+\.img\.xz")
    names = {a.get("name") for a in release.get("assets") or () if isinstance(a, dict)}
    matches = [name for name in names if isinstance(name, str) and pattern.fullmatch(name)]
    return len(matches) == 1 and (matches[0] + ".sha256") in names


def prune(repo, *, keep=KEEP_PRERELEASES, keep_tag=None):
    """Delete older published images-* prereleases (and their tags), keeping the newest `keep`
    and at least the newest prerelease covering each board."""
    if keep < 1:
        raise ValueError("keep must be at least 1")
    raw = _gh("api", "--paginate", "--slurp", f"repos/{repo}/releases?per_page=100")
    pages = json.loads(raw) if raw else []
    releases = [item for page in pages for item in (page if isinstance(page, list) else [page])]
    matching = []
    for release in releases:
        if not isinstance(release, dict) or release.get("draft") or not release.get("prerelease"):
            continue
        tag = release.get("tag_name")
        match = PRERELEASE_TAG.fullmatch(tag) if isinstance(tag, str) else None
        if not match:
            continue
        matching.append((release.get("published_at") or release.get("created_at") or "",
                         int(match[1]), int(match[2]), tag, release))
    matching.sort(reverse=True)
    keep_tags = {keep_tag} if keep_tag else set()
    for _, _, _, tag, _ in matching:
        if len(keep_tags) >= keep:
            break
        keep_tags.add(tag)
    kept_releases = [rel for _, _, _, tag, rel in matching if tag in keep_tags]
    for board in BOARDS:
        if any(_has_board(rel, board) for rel in kept_releases):
            continue
        for _, _, _, tag, rel in matching:
            if _has_board(rel, board):
                keep_tags.add(tag)
                kept_releases.append(rel)
                break
    deleted = []
    for _, _, _, tag, _ in matching:
        if tag in keep_tags:
            continue
        _gh("release", "delete", tag, "-R", repo, "--yes", "--cleanup-tag")
        deleted.append(tag)
    return deleted


def publish(root, boards, repo, sha, tag, *, keep=None):
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or not PRERELEASE_TAG.fullmatch(tag):
        raise ValueError("invalid workflow commit or image release tag")
    paths, hashes = candidates(root, boards, sha)
    notes = (f"Couchmix board images verified at commit {sha} by the root filesystem and first-boot checks.\n\n"
             f"{IMAGE_NOTICE}\n\n"
             + "\n".join(f"{name}  {hashes[name]}" for name in sorted(paths) if name.endswith(".img.xz")))

    def release():
        raw = _gh("release", "view", tag, "-R", repo, "--json",
                  "tagName,targetCommitish,body,isDraft,isPrerelease,assets", missing_ok=True)
        if raw is None:
            return None
        record = json.loads(raw)
        if (record["tagName"] != tag or record["targetCommitish"] != sha or record["body"].strip() != notes
                or not record["isPrerelease"]):
            raise ValueError(f"{tag} belongs to a different build")
        return record

    def check_tag():
        # --target cannot move a pre-existing tag. A tag for a different
        # commit must never receive images from this run.
        raw = _gh("api", f"repos/{repo}/git/ref/tags/{tag}", missing_ok=True)
        if raw is not None and json.loads(raw)["object"]["sha"] != sha:
            raise ValueError(f"{tag} already points to a different commit")

    check_tag()
    record = release()
    if record is None:
        _gh("release", "create", tag, "-R", repo, "--target", sha, "--draft", "--prerelease", "--latest=false",
            "--title", f"Couchmix board images ({tag})", "--notes", notes)
        record = release()
    if record is None:
        raise ValueError("expected the newly created draft")
    missing = paths.keys() - _verified_assets(repo, record, hashes, recover=record["isDraft"])
    if missing:
        if not record["isDraft"]:
            raise ValueError(f"published {tag} is incomplete")
        _gh("release", "upload", tag, "-R", repo, *(paths[name] for name in sorted(missing)))
    check_tag()
    current = release()
    if current is None or _verified_assets(repo, current, hashes) != paths.keys():
        raise ValueError("uploaded release assets differ from verified board artifacts")
    if current["isDraft"]:
        _gh("release", "edit", tag, "-R", repo, "--draft=false", "--prerelease", "--latest=false")
    if keep is not None:
        prune(repo, keep=keep, keep_tag=tag)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifacts", type=Path)
    parser.add_argument("--board", choices=(*PUBLIC_BOARDS, "all"), required=True)
    parser.add_argument("--keep", type=int, default=KEEP_PRERELEASES,
                        help="number of recent images-* prereleases to retain (0 disables pruning)")
    args = parser.parse_args()
    try:
        if args.keep < 0:
            raise ValueError("--keep must be non-negative")
        publish(args.artifacts, PUBLIC_BOARDS if args.board == "all" else [args.board], os.environ["GITHUB_REPOSITORY"],
                os.environ["GITHUB_SHA"], f"images-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}",
                keep=args.keep or None)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"image release: {error}")
