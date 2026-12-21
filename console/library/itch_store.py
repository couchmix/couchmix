"""Public discovery and durable publication for itch games. Never persist an entitlement."""

from collections import OrderedDict
from contextlib import suppress
from dataclasses import replace
import errno
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time

from runner import hardware as runner_hardware

from . import itch, itch_directory, itch_package
from .github import ReleaseError
from .registry import SLUG, parts


def changed():
    return ReleaseError("catalog_mismatch", "This listing changed. Search for the itch:creator/game address again.")


def validate_identity(gid, value):
    if (not isinstance(value, dict) or value.keys() not in ({"game_id", "project"},
            {"game_id", "project", "slug", "generation"}) or itch.game_id(value.get("game_id")) != gid
            or itch.project(value.get("project")) != value["project"]):
        raise ValueError("Invalid itch.io project identity.")
    if "generation" in value and (type(value["generation"]) is not int or value["generation"] < 0
            or not isinstance(value["slug"], str) or not SLUG.fullmatch(value["slug"])):
        raise ValueError("Invalid itch.io listing.")


def compare(release, build):
    """Return the action needed to replace this release. Never order unrelated channels."""
    if not release:
        return "install"
    if release["edition"] != build.edition:
        if build.edition != "full":
            raise ReleaseError("edition", "The full game is already installed.")
        return "upgrade"
    if all(release[k] == value for k, value in build.identity().items()):
        return "current"
    if (release["channel"] != build.channel or release["upload_id"] != build.upload_id
            or build.sequence <= release["sequence"]):
        return "confirm"
    return "update"


class ItchLibrary:
    @staticmethod
    def schema(db):
        db.execute("""CREATE TABLE IF NOT EXISTS itch_projects (
            game TEXT PRIMARY KEY, project TEXT NOT NULL, slug TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS itch_checks (
            game TEXT PRIMARY KEY REFERENCES games(id) ON DELETE CASCADE,
            checked_at REAL NOT NULL, channel TEXT NOT NULL, version TEXT, retry_at REAL)""")
        if "retry_at" not in {column[1] for column in db.execute("PRAGMA table_info(itch_checks)")}:
            db.execute("ALTER TABLE itch_checks ADD COLUMN retry_at REAL")

    @staticmethod
    def validate_install(store, row, number, path):
        bound = store.db.execute("SELECT project,slug FROM itch_projects WHERE game=?", (row["id"],)).fetchone()
        if (not bound or itch.project(bound["project"]) != bound["project"]
                or not isinstance(bound["slug"], str) or not SLUG.fullmatch(bound["slug"])
                or bound["slug"] != bound["slug"].lower()
                or path.parent != store.itch_root / number or path.parent.is_symlink()
                or not re.fullmatch(r"release-[a-f0-9]{24}", path.name)
                or not isinstance(row["itch_release"], str) or row["repo_id"] is not None or row["owner_id"] is not None):
            raise ValueError("Invalid itch.io installation.")
        itch_package.validate_release(row["id"], row["tag"], row["asset_id"], itch.load_json(row["itch_release"]))
        return bound["slug"]

    def __init__(self, store):
        self.store = store
        self.source = itch.Source()
        self.directory = itch_directory.ItchDirectory(store.client)
        self.cache = OrderedDict()
        self.cache_lock = threading.Lock()

    def project(self, gid):
        row = self.store.db.execute("SELECT * FROM itch_projects WHERE game=?", (gid,)).fetchone()
        return dict(row) if row else None

    def expected(self, gid, value, *, checkout=False, advance=False):
        """Revalidate the original lookup route. Never downgrade a catalog page to direct."""
        if value is None:
            bound = self.project(gid)
            if not bound:
                raise changed()
            return dict(project=bound["project"], slug=bound["slug"], game_id=int(parts(gid)[1]))
        validate_identity(gid, value)
        if "generation" in value:
            row = self.directory.approved(gid, value, checkout=checkout, advance=advance)
            if row:
                return row
            if checkout and self.directory.approved(gid, value, advance=advance):
                raise ReleaseError("catalog_expired", "Refresh Discover and synchronize the clock before buying.")
            if not advance and self.directory.approved(gid, value.copy(), advance=True):
                # A stale page or new intent must reload. Do not retire an
                # unchanged listing or silently replay the requested action.
                raise ReleaseError("catalog_refresh", "The catalog was refreshed. Try again.")
            raise changed()
        return value

    def _remember(self, row):
        with self.cache_lock:
            self.cache[row["project"]] = time.monotonic(), row
            self.cache.move_to_end(row["project"])
            while len(self.cache) > 64:
                self.cache.popitem(last=False)

    def resolve(self, address, *, refresh=False, editions=("full", "demo")):
        project = itch.project(address)
        with self.cache_lock:
            stamp, cached = self.cache.get(project, (0, None))
        if not refresh and cached and time.monotonic() - stamp < 60 and set(editions) <= cached["checked"]:
            return cached
        row = self.source.resolve(project)
        channels = {}
        for edition in editions:
            for target in (self.store.client.arch, "web"):
                channel = itch.channel(target, edition)
                label = self.source.latest(row["game_id"], channel)
                if label:
                    channels[channel] = label
        row.update(channels=channels, checked=set(editions))
        self._remember(row)
        return row

    def live(self, gid, expected, *, refresh=True, checkout=False, advance=False, editions=("full", "demo")):
        # Worker lookups revalidate privately. Only the supervisor advances
        # the operation's own identity, under its lock.
        if advance and expected:
            expected = expected.copy()
        original = self.expected(gid, expected, checkout=checkout, advance=advance)
        try:
            row = self.resolve(original["project"], refresh=refresh, editions=editions)
        except itch.Missing:
            row = None
        if not row or itch.game_id(row["game_id"]) != gid:
            if expected and "generation" in expected:
                self.directory.retire(gid, expected["generation"])
            raise changed()
        self.expected(gid, expected, checkout=checkout, advance=advance)
        bound = self.project(gid)
        if (bound and bound["project"].split("/")[0] != original["project"].split("/")[0]
                and not (expected and "generation" in expected)):
            raise ReleaseError("creator_changed", "The creator changed. Use a reviewed Discover listing to update.")
        if bound and original.get("slug", bound["slug"]) != bound["slug"]:
            raise ReleaseError("slug_changed", "The creator must restore the original game slug to preserve saves.")
        return {**original, **row}

    def direct_tile(self, address):
        row = self.resolve(address, refresh=True)
        gid = itch.game_id(row["game_id"])
        tile = itch_directory.tile(row)
        tile.update(direct=True, catalog_identity={"game_id": row["game_id"], "project": row["project"]})
        if not row["channels"]:
            raise ReleaseError("unsupported_arch", "No compatible Couchmix build is published for this console.")
        # A lookup is read-only. Commit a verified address with the next install.
        return tile

    def cover(self, gid, ref):
        with self.cache_lock:
            rows = [row for _, row in self.cache.values() if itch.game_id(row["game_id"]) == gid]
        for row in rows:
            if row.get("cover_url") and itch_directory.tile(row).get("cover_ref") == ref:
                return self.directory.cover(gid, row["cover_url"], ref)
        return self.directory.cover_for(gid, ref)

    def search(self, query, cursor=None):
        if not isinstance(query, str) or len(query) > 269:
            raise ValueError("Invalid search.")
        query = query.strip()
        gh = self.store.client.directory
        gg, ig = gh.state.generation, self.directory.state.generation
        loading = False
        if query.lower().startswith("itch:"):
            games = [self.direct_tile(query[5:])]
        elif re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:\S", query):
            raise ValueError("Search by title, owner/repo or itch:creator/game.")
        elif "/" in query:
            games = self.store.client.search_page(query)[1]
        else:
            # Both first fetches run independently. Keep any available results
            # visible and let the final catalog_changed settle a cold search.
            ig, games = self.directory.search_page(query)
            gg = gh.state.generation
            if gg or gh.pending:
                gg, github = self.store.client.search_page(query)
                games += github
            loading = (not gg and gh.initial_load) or (not ig and self.directory.initial_load)
            if not loading and not (gg or ig or gh.pending or self.directory.pending):
                raise ReleaseError("catalog_unavailable", "Catalog unavailable. Try again or enter a game address.")
        installed = {row["id"]: row for row in self.store.games()}
        for i, tile in enumerate(games):
            if tile["id"] in installed:
                games[i] = {**installed[tile["id"]], **{k: tile[k] for k in ("catalog_identity", "direct")
                                                        if k in tile}}
        page, following, restart = itch_directory.merge_page(query, gg, ig, games, cursor)
        return dict(games=page, generations={"github": gg, "itch": ig}, cursor=following,
                    restarted=restart, loading=loading)

    def next_check(self, interval):
        now = time.time()
        row = self.store.db.execute("""SELECT id FROM games LEFT JOIN itch_checks ON game=id
                WHERE source='itch' AND (checked_at IS NULL OR checked_at<? OR checked_at>? OR retry_at<=?)
                ORDER BY checked_at, id LIMIT 1""", (now-interval, now, now)).fetchone()
        return row[0] if row else None

    def observed(self, game, row, checked_at, *, retry_at=None):
        channel = game["itch_release"]["channel"]
        version = row["channels"].get(channel) if row else None
        with self.store.db:
            self.store.db.execute("""INSERT INTO itch_checks (game, checked_at, channel, version, retry_at)
                SELECT id, ?, ?, ?, ? FROM games WHERE id=? AND asset_id=?
                ON CONFLICT(game) DO UPDATE SET checked_at=excluded.checked_at, channel=excluded.channel,
                version=CASE WHEN excluded.retry_at IS NOT NULL AND itch_checks.channel=excluded.channel
                             THEN itch_checks.version ELSE excluded.version END,
                retry_at=excluded.retry_at WHERE itch_checks.checked_at < excluded.checked_at
                OR itch_checks.checked_at > ?""",
                (checked_at, channel, version, retry_at, game["id"], game["asset_id"], time.time()))

    def install(self, player, link, build, expected, *, previous, check, publish, progress=None, hardware_profile=None):
        """The caller supplies an operation check and a final locked publication context."""
        from .store import fsync_dir

        store = self.store
        gid = itch.game_id(build.game_id)
        if expected:
            expected = expected.copy()
        parent = store.itch_root / str(build.game_id)
        try:
            with store.transfer, store._publication(gid):
                check()
                installed = store.db.execute("SELECT asset_id,itch_release FROM games WHERE id=?", (gid,)).fetchone()
                if (installed["asset_id"] if installed else None) != previous:
                    raise changed()
                if installed and compare(itch.load_json(installed["itch_release"]), build) == "current":
                    return store.summary(store.game(gid), detail=True)
                parent.mkdir(exist_ok=True)
                store._cleanup(gid)
                bound = self.project(gid)
                slug = self.expected(gid, expected, advance=True).get("slug")
                if bound:
                    if slug and slug != bound["slug"]:
                        raise changed()
                    slug = bound["slug"]
                with tempfile.TemporaryDirectory(prefix=".stage-", dir=parent) as tmp:
                    archive, root = Path(tmp) / "outer.zip", Path(tmp) / "tree"
                    root.mkdir()
                    player.download(link, build, archive, progress, check)
                    if progress:
                        progress("verifying", archive.stat().st_size, archive.stat().st_size)
                    record, slug = itch_package.unpack(archive, root, build, slug, check)
                    archive.unlink()
                    if hardware_profile is not None and record.hardware:
                        compat = runner_hardware.evaluate(record.hardware, hardware_profile)
                        if compat["status"] == "incompatible":
                            raise ReleaseError(compat["reason"] or "hardware_graphics",
                                               compat["detail"] or "This game cannot run on this console.")
                    if build.target == "web":
                        check()
                        # check raises on cancellation, even between stalled retries.
                        store.ensure_web_runtime(progress, interrupted=check)
                    row = self.live(gid, expected, advance=True, editions=(build.edition,))
                    if row["channels"].get(build.channel) != build.version:
                        raise ReleaseError("itch_changed", "The published version changed. Check again later.")
                    check()
                    dest = parent / ("release-" + secrets.token_hex(12))
                    cover = str(dest / Path(record.cover).relative_to(root)) if record.cover else None
                    root.rename(dest)
                    try:
                        fsync_dir(parent)
                        fsync_dir(store.itch_root)
                        with publish(), store.db:
                            check()
                            if installed and record.default_internet and not store.internet(gid):
                                # A new manifest request cannot silently raise the old permission.
                                store.db.execute("INSERT OR IGNORE INTO game_settings(game,internet) VALUES (?,0)", (gid,))
                            store.db.execute("INSERT OR REPLACE INTO itch_projects VALUES (?,?,?)",
                                             (gid, row["project"], slug))
                            store._upsert(replace(record, install_dir=str(dest), cover=cover))
                    except BaseException:
                        store._cleanup(gid)
                        raise
                with suppress(OSError):
                    store._cleanup(gid)
                return store.summary(store.game(gid), detail=True)
        except OSError as exc:
            if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                raise ReleaseError("no_space", "Insufficient space for this release.") from None
            raise
