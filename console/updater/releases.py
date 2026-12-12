"""Discover signed releases and resume their downloads from GitHub's canonical URL."""
import errno
import hashlib
import os
from pathlib import Path
import shutil
import re
import time
from urllib.parse import quote

from library.github import ReleaseError, compact_releases
from .artifacts import MAX_MANIFEST, PUBLIC_TAG, manifest_name, semver_key, verify_manifest

REPO = "couchmix/couchmix-launcher"
RESERVE = 1 << 30
RELEASE_PAGE = 100


def candidate(client, board, installed, channel, signers, failed=None, refresh=False, before_page=None):
    current = semver_key(installed)
    if current is None:
        raise ValueError("Unknown installed console version")
    # Repositories can contain many untagged weekly image releases. Enumerate
    # and sort public version tags before downloading any small signed manifests.
    tags = {}
    for page in range(1, 101):
        if before_page:
            before_page()
        rows = client.api(f"/repos/{REPO}/releases?per_page={RELEASE_PAGE}&page={page}", refresh=refresh,
                          limit=8 << 20, transform=compact_releases)
        if not isinstance(rows, list):
            raise ValueError("Invalid GitHub release list")
        for row in rows:
            tag = row.get("tag_name", "")
            if row.get("draft") or not isinstance(tag, str) or not PUBLIC_TAG.fullmatch(tag):
                continue
            if semver_key(tag) <= current or (channel == "stable" and "-" in tag):
                continue
            assets = {a.get("name") for a in row.get("assets", []) if isinstance(a, dict)}
            name = manifest_name(board, tag)
            if name in assets and name + ".sig" in assets:
                tags[tag] = assets
        if len(rows) < RELEASE_PAGE:
            break
    for tag in sorted(tags, key=semver_key, reverse=True):
        base = f"https://github.com/{REPO}/releases/download/{quote(tag)}/"
        name = manifest_name(board, tag)
        try:
            raw = client.fetch(base + name, limit=MAX_MANIFEST, refresh=refresh, optional=True)
            sig = client.fetch(base + name + ".sig", limit=4096, refresh=refresh, optional=True)
            if not raw or not sig:
                continue
            doc = verify_manifest(raw, sig, signers)
        except ReleaseError:
            raise  # Preserve the shared client's network and rate-limit backoff.
        except ValueError:
            continue
        minimum = doc.get("min_from_version")
        if (doc["board"] == board and doc["tag"] == tag and doc["asset"] in tags[tag]
                and semver_key(doc["version"]) > current and doc["version"] != failed
                and (not minimum or semver_key(minimum) <= current)):
            return doc, raw, sig, base + doc["asset"]
    return None


def download(client, url, directory, manifest, interrupted, progress, *, keep_free=None, retry_delay=0):
    """Resume by digest. Allow for the OTA installer's second copy or a runtime's unpacked tree."""
    if keep_free is None:
        keep_free = RESERVE + manifest["size"]
    path = Path(directory) / (manifest["sha256"] + ".part")
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("Invalid partial download file")
    for attempt in range(3):
        try:
            _transfer(client, url, path, manifest["size"], interrupted, progress, keep_free)
            break
        except ReleaseError as error:
            # A cancelled launch can time out without ever delivering a chunk.
            if interrupted and interrupted():
                raise InterruptedError("Download paused") from error
            # Re-open the canonical URL to replace an expired redirect or
            # resume an interrupted connection with a fresh Range request.
            expired = getattr(error.__cause__, "code", None) == 410
            if attempt == 2 or (error.kind not in ("offline", "forbidden") and not expired):
                raise
            if retry_delay:
                time.sleep(retry_delay * 2 ** attempt)
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != manifest["sha256"]:
        path.unlink()
        raise ValueError("Bundle checksum mismatch")
    return path


def _transfer(client, url, path, total, interrupted, progress, keep_free):
    done = path.stat().st_size if path.exists() else 0
    if done > total:
        path.unlink()
        done = 0
    def check_space():
        if shutil.disk_usage(path.parent).free < keep_free + total - done:
            raise OSError(errno.ENOSPC, "Not enough space to stage and verify the bundle")
        if interrupted and interrupted():
            raise InterruptedError("Download paused")
    check_space()
    if done < total:
        with client.request(url, range_start=done, timeout=30) as response:
            if response.status == 206:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                if not match or tuple(map(int, match.groups())) != (done, total - 1, total):
                    raise ValueError("Invalid download resume position")
            elif response.status == 200:
                done = 0
            else:
                raise ValueError("Unexpected release download response")
            with path.open("ab" if done else "wb") as out:
                while done < total:
                    check_space()
                    chunk = response.read(min(total - done, 1 << 20))
                    if not chunk:
                        raise ReleaseError("offline", "Incomplete bundle download")
                    out.write(chunk)
                    done += len(chunk)
                    progress(done / total)
                if response.read(1):
                    raise ValueError("Bundle download exceeded the expected size")
                out.flush()
                os.fsync(out.fileno())
