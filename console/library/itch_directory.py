"""Offline itch.io discovery and the merged, bounded search reply."""

from dataclasses import dataclass
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import tempfile
import threading
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from runner import oars
from . import itch, itch_catalog
from .registry import parts
from .directory import CachedDirectory

# The wire encoder uses json.dumps defaults. Leave space for the full escaped
# query, generations, cursor, request ID and framing even on a full page.
PAGE_BYTES = (8 << 20) - 4096
COVER_BYTES = 2 << 20


@dataclass(frozen=True)
class Snapshot:
    generation: int
    games: dict
    retired: frozenset = frozenset()

    def entry(self, gid):
        return None if gid in self.retired else self.games.get(gid)


def identity(row, generation):
    return {"game_id": row["game_id"], "project": row["project"], "slug": row["slug"],
            "generation": generation}


def _cover_ref(url, generation):
    return hashlib.sha256(f"{generation}:{url}".encode()).hexdigest()


def tile(row, generation=None):
    """Use only public fields. Never install an entitlement or permission here."""
    project, title = row["project"], row["title"]
    rating = oars.declaration(row)
    result = dict(
        id=itch.game_id(row["game_id"]), source="itch", project=project, creator=project.split("/")[0],
        name=title, title=title, description=row.get("description", ""), players=row.get("players"),
        cover=None, cover_file=None, state="not_installed", tag=None, latest_tag=None,
        update_needed=False, content_rating=rating, content_notes=oars.notes(rating),
    )
    for field in ("slug", "channels", "hardware", "internet", "multi_profile"):
        if field in row:
            result[field] = row[field]
    if row.get("cover_url"):
        url = itch.cover_url(row["cover_url"])
        result["cover_ref"] = _cover_ref(url, generation)
    if generation is not None:
        result["catalog_identity"] = identity(row, generation)
    return result


def _key(game):
    return game["title"].casefold(), game["id"]


def merge_page(query, github_generation, itch_generation, games, cursor=None):
    """A stale cursor restarts at page one. Call after substituting installed rows."""
    if not isinstance(query, str) or len(query) > 269:
        raise ValueError("Invalid search query.")
    ordered = sorted(games, key=_key)

    def token(offset):
        boundary = [query, github_generation, itch_generation, _key(ordered[offset - 1])]
        digest = hashlib.sha256(json.dumps(boundary).encode()).hexdigest()
        return f"{offset}-{digest}"

    start = 0
    if cursor is not None:
        if not isinstance(cursor, str) or not re.fullmatch(r"[1-9][0-9]{0,7}-[0-9a-f]{64}", cursor):
            raise ValueError("Invalid search cursor.")
        offset = int(cursor.split("-")[0])
        if offset < len(ordered) and cursor == token(offset):
            start = offset
    restarted = cursor is not None and start == 0
    used = 2
    for index in range(start, len(ordered)):
        used += len(json.dumps(ordered[index])) + 2
        if used > PAGE_BYTES:
            if index == start:
                raise ValueError("Search result exceeds the reply limit.")
            return ordered[start:index], token(index), restarted
    return ordered[start:], None, restarted


class ItchDirectory(CachedDirectory):
    def __init__(self, client, *, opener=None):
        super().__init__(client, client.database.with_name("itch-cache.sqlite3"), itch_catalog, Snapshot,
                         clock=client.directory.clock)
        self.open = opener or build_opener(itch.NoRedirect()).open
        self.covers = self.database.with_name("itch-covers")
        self.covers.mkdir(exist_ok=True)
        self.cover_lock = threading.Lock()

    def retire(self, gid, generation=None):
        """Do not let a late lookup withdraw a newly approved address."""
        with self.lock:
            if generation is not None and generation != self.state.generation:
                return
            if self.state.entry(gid) is None or not self._retire_locked({gid}):
                return
        self.notify()

    def approved(self, gid, expected, *, checkout=False, advance=False):
        if (not isinstance(expected, dict) or not itch.numeric_id(expected.get("game_id"))
                or type(expected.get("generation")) is not int):
            return None
        with self.lock:
            row = self.state.entry(gid)
            # Only an operation admitted against an exact snapshot can advance.
            # A worker can see a new snapshot before its notification arrives.
            previous, current = expected["generation"], self.state.generation
            if previous != current and not (advance and 0 <= previous < current):
                return None
            if not row or expected != identity(row, previous):
                return None
            if checkout and not self.freshness()[1]:
                return None
            if advance:
                expected["generation"] = current
            return row

    def search_page(self, query):
        if not isinstance(query, str) or len(query) > 269:
            raise ValueError("Invalid search query.")
        state = self.state
        tokens = query.casefold().split()
        games = []
        for gid, row in state.games.items():
            text = " ".join((row["project"], row["slug"], row["title"], row["description"])).casefold()
            if gid not in state.retired and all(token in text for token in tokens):
                games.append(tile(row, state.generation))
        return state.generation, sorted(games, key=_key)

    def cover_for(self, gid, ref):
        state = self.state
        row = state.entry(gid)
        url = row.get("cover_url") if row else None
        if url and ref == _cover_ref(url, state.generation):
            return self.cover(gid, url, ref)
        return None

    def cover(self, gid, url, revision):
        """Fetch only bounded, non-redirected public artwork, outside the snapshot lock."""
        if parts(gid)[0] != "itch":
            raise ValueError("Invalid itch.io cover ID.")
        url = itch.cover_url(url)
        digest = hashlib.sha256(json.dumps([gid, url, revision]).encode()).hexdigest()
        with self.cover_lock:
            path = self.covers / digest
            if path.is_file():
                return str(path) if path.stat().st_size else None
            request = Request(url, headers={"User-Agent": "Couchmix-Console", "Accept": "image/png,image/jpeg"})
            try:
                with self.open(request, timeout=10) as response:
                    data = response.read(COVER_BYTES + 1)
            except HTTPError as exc:
                exc.close()
                if exc.code != 404:
                    return None
                data = b""
            except (OSError, HTTPException):
                return None
            if len(data) > COVER_BYTES or not _valid_image(data):
                data = b""
            with tempfile.NamedTemporaryFile(dir=self.covers, delete=False) as tmp:
                try:
                    tmp.write(data)
                    tmp.flush()
                    os.replace(tmp.name, path)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
            size = 0
            files = sorted(self.covers.iterdir(), key=lambda p: p.stat().st_mtime_ns, reverse=True)
            for index, item in enumerate(files):
                size += item.stat().st_size
                if index >= 256 or size > 64 << 20:
                    item.unlink(missing_ok=True)
            return str(path) if data else None


def _valid_image(data):
    """Bound the decoded dimensions before passing a local PNG or JPEG to Qt."""
    if (data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR") and len(data) >= 57
            and data.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82")):
        width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        return 0 < width <= 4096 and 0 < height <= 4096 and b"IDAT" in data
    if not data.startswith(b"\xff\xd8\xff") or not data.endswith(b"\xff\xd9"):
        return False
    pos = 2
    while pos + 4 < len(data) and data[pos] == 0xff:
        marker = data[pos + 1]
        if marker == 0xff:
            pos += 1
            continue
        size = int.from_bytes(data[pos + 2:pos + 4], "big")
        if size < 2 or pos + 2 + size > len(data) or marker == 0xda:
            return False
        if marker in (0xc0, 0xc1, 0xc2) and size >= 8:
            height = int.from_bytes(data[pos + 5:pos + 7], "big")
            width = int.from_bytes(data[pos + 7:pos + 9], "big")
            return 0 < width <= 4096 and 0 < height <= 4096
        pos += 2 + size
    return False
