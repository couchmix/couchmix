"""Persistent directory-game installs, local profiles, play history and storage."""

import errno
import fcntl
import hashlib
import json
import os
import secrets
import sqlite3
import tarfile
import tempfile
import threading
import time
import zlib
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path

from runner import hardware as runner_hardware, manifest, oars
from runner.saves import DISK_RESERVE

from . import archives, web_runtime
from .avatars import AVATAR_SLUGS
from .directory import identity
from .game_data import GameData, remove_tree
from .github import CACHE_TTL, CHANNELS, GitHub, ReleaseError, newer
from .itch_store import ItchLibrary
from .registry import SLUG, canonical_id, directory_record, github_target, parts, tree_size

HISTORY_SCHEMA = """CREATE TABLE IF NOT EXISTS history (
    profile TEXT REFERENCES profiles ON DELETE CASCADE, game TEXT NOT NULL,
    account TEXT NOT NULL DEFAULT '', last_played REAL, playtime_s REAL DEFAULT 0,
    play_count INTEGER DEFAULT 0, save_cleared_at REAL, PRIMARY KEY(profile,game,account)
)"""


class MissingGame(ValueError):
    """The public game ID is valid and has no installed record."""


def boot_id():
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return None


def fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Store:
    def __init__(self, home):
        self.root = Path(home).resolve()
        self.dev = self.root / "dev"
        self.meta = self.root / "meta"
        self.saves = self.root / "saves"
        self.caches = self.root / "caches"
        self.runtimes = self.root / "runtimes"
        self.github = self.root / "github"
        self.itch_root = self.root / "itch"
        self.locks = self.meta / "dev-locks"
        self.downloads = GameData(self.root / "data")
        self.boot = boot_id() or ""
        self.local = threading.local()
        self.stage_cleanup = threading.RLock()
        self.transfer = threading.Lock()  # serialize game installs
        for path in (self.dev, self.meta, self.saves, self.caches, self.github, self.locks, self.meta / "github-locks",
                     self.itch_root, self.meta / "itch-locks"):
            if path.is_symlink():
                raise ValueError("Unsafe game library directory.")
            path.mkdir(parents=True, exist_ok=True)
        with (self.meta / "library-init.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS games (
                    id TEXT PRIMARY KEY, source TEXT NOT NULL, title TEXT NOT NULL, install_dir TEXT NOT NULL,
                    cover TEXT, pinned INTEGER NOT NULL, size INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS profiles (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, avatar INTEGER NOT NULL, created REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS current (slot INTEGER PRIMARY KEY CHECK(slot=1), profile TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS game_settings (game TEXT PRIMARY KEY, internet INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS game_performance_mode (game TEXT PRIMARY KEY, enabled INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS development_projects (game TEXT PRIMARY KEY, internet INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS library_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS game_channels (game TEXT PRIMARY KEY, channel TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS game_updates (
                    game TEXT PRIMARY KEY REFERENCES games(id) ON DELETE CASCADE,
                    checked_at REAL NOT NULL, channel TEXT NOT NULL, tag TEXT, asset_id TEXT
                );
                CREATE TABLE IF NOT EXISTS game_performance (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    game TEXT NOT NULL,
                    release_id TEXT NOT NULL DEFAULT '',
                    performance_mode INTEGER NOT NULL DEFAULT 0,
                    recorded_at REAL NOT NULL,
                    refresh_hz REAL,
                    active_frames INTEGER NOT NULL,
                    idle_intervals INTEGER NOT NULL,
                    total_commits INTEGER NOT NULL,
                    active_ms REAL NOT NULL,
                    summary TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_game_performance_lookup
                    ON game_performance(game, release_id, performance_mode, recorded_at DESC);
            """)
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                history = {r[1] for r in self.db.execute("PRAGMA table_info(history)")}
                if history and "account" not in history:
                    # Earlier directory consoles tracked each game's history by profile only.
                    self.db.execute("ALTER TABLE history RENAME TO history_legacy")
                self.db.execute(HISTORY_SCHEMA)
                if history and "account" not in history:
                    fields = "profile,game,last_played,playtime_s,play_count,save_cleared_at"
                    self.db.execute(f"INSERT INTO history({fields}) SELECT {fields} FROM history_legacy")
                    self.db.execute("DROP TABLE history_legacy")
                columns = {r[1] for r in self.db.execute("PRAGMA table_info(games)")}
                for field, decl in (
                    ("tag", "TEXT"),
                    ("description", "TEXT NOT NULL DEFAULT ''"),
                    ("asset_id", "TEXT"),
                    ("repo_id", "INTEGER"),
                    ("owner_id", "INTEGER"),
                    ("players", "INTEGER"),
                    ("multi_profile", "INTEGER NOT NULL DEFAULT 0"),
                    ("default_internet", "INTEGER NOT NULL DEFAULT 0"),
                    ("prerelease", "INTEGER NOT NULL DEFAULT 0"),
                    ("content_rating", "TEXT"),
                    ("itch_release", "TEXT"),
                    ("hardware", "TEXT"),
                ):
                    if field not in columns:
                        self.db.execute(f"ALTER TABLE games ADD COLUMN {field} {decl}")
                if not self.profiles():
                    self._init_profiles()
                # Leave out-of-format GitHub records on disk without exposing them
                # as games, polling them or trying to repair their directories.
                ItchLibrary.schema(self.db)
                self.db.execute("DROP VIEW IF EXISTS release_checks")
                self.db.execute("DROP VIEW IF EXISTS installed_games")
                self.db.execute("""CREATE VIEW installed_games AS
                    SELECT * FROM games WHERE source IN ('dev','itch')
                       OR (source='github' AND id GLOB 'github:*/*/*')""")
                self.db.execute("""CREATE VIEW release_checks AS
                    SELECT g.id AS game, g.channel, u.checked_at,
                        u.tag IS NOT NULL AND u.asset_id IS NOT NULL AND
                        (u.tag IS NOT g.tag OR u.asset_id IS NOT g.asset_id) AS update_needed
                    FROM (
                        SELECT g.id, g.tag, g.asset_id, COALESCE(
                            CASE WHEN c.channel IN ('stable', 'prerelease') THEN c.channel END,
                            (SELECT value FROM library_settings
                             WHERE key='default_channel' AND value IN ('stable', 'prerelease')),
                            'stable') AS channel
                        FROM installed_games g LEFT JOIN game_channels c ON c.game=g.id
                        WHERE g.source='github'
                    ) g LEFT JOIN game_updates u ON u.game=g.id AND u.channel=g.channel""")
            self.reconcile(backfill_ratings="content_rating" not in columns,
                           backfill_sessions="multi_profile" not in columns,
                           backfill_hardware="hardware" not in columns)
        self.client = GitHub(self.meta)
        self.itch = ItchLibrary(self)

    @property
    def db(self):
        if not hasattr(self.local, "db"):
            self.local.db = sqlite3.connect(self.meta / "library.sqlite3", timeout=12)
            self.local.db.row_factory = sqlite3.Row
            self.local.db.execute("PRAGMA foreign_keys=ON")
        return self.local.db

    def close(self):
        if hasattr(self.local, "db"):
            self.local.db.close()
            del self.local.db

    def _init_profiles(self):
        try:
            data = json.loads((self.root / "profiles.json").read_text())
        except (OSError, ValueError):
            data = {}
        rows = []
        if isinstance(data, dict):
            for row in data.get("profiles", []):
                if (
                    isinstance(row, dict)
                    and isinstance(row.get("id"), str)
                    and SLUG.fullmatch(row["id"])
                    and isinstance(row.get("name"), str)
                    and row["name"]
                    and row["id"] not in [r[0] for r in rows]
                ):
                    rows.append(
                        (row["id"], row["name"], row.get("avatar") or 0, row.get("created") or time.time())
                    )
        rows = rows or [("default", "Player 1", 0, time.time())]
        active = data.get("active") if isinstance(data, dict) else None
        if active not in [r[0] for r in rows]:
            active = rows[0][0]
        self.db.executemany("INSERT INTO profiles VALUES (?,?,?,?)", rows)
        self.db.execute("INSERT OR REPLACE INTO current VALUES (1,?)", (active,))

    @property
    def active(self):
        """The profile playing, or None for Guest. Guest lasts until someone
        picks a profile or the console restarts. The current table keeps the
        last real profile, so nobody comes back to a console that isn't saving."""
        return self.db.execute(
            """SELECT CASE WHEN EXISTS(SELECT 1 FROM library_settings WHERE key='guest' AND value=?)
               THEN NULL ELSE profile END FROM current""", (self.boot,)).fetchone()[0]

    def profiles(self):
        rows = [dict(row) for row in self.db.execute("SELECT * FROM profiles ORDER BY created, id")]
        for row in rows:
            if not SLUG.fullmatch(row["id"]):
                raise ValueError("Invalid profile ID in library.")
            # Match the launcher's fallback for a legacy or removed avatar.
            if type(row["avatar"]) is not int or not 0 <= row["avatar"] < len(AVATAR_SLUGS):
                row["avatar"] = 0
        return rows

    def pad_profiles(self):
        row = self.db.execute("SELECT value FROM library_settings WHERE key='pad_profiles'").fetchone()
        return json.loads(row[0]) if row else {}

    def set_pad_profiles(self, mapping):
        """Keep the 64 most recent controller preferences. None forgets a choice."""
        known = {p["id"] for p in self.profiles()}
        if (not isinstance(mapping, dict) or len(mapping) > 64 or
                any(not isinstance(key, str) or not 1 <= len(key) <= 256 or not key.isprintable()
                    or (pid is not None and (not isinstance(pid, str) or pid not in known))
                    for key, pid in mapping.items())):
            raise ValueError("Invalid controller profile preferences.")
        with self.db:
            preferences = self.pad_profiles()
            for key, pid in mapping.items():
                preferences.pop(key, None)
                if pid is not None:
                    preferences[key] = pid
            preferences = dict(list(preferences.items())[-64:])
            self.db.execute("INSERT OR REPLACE INTO library_settings VALUES ('pad_profiles', ?)",
                            (json.dumps(preferences),))
        return {"pad_profiles": preferences}

    def profile_command(self, cmd, msg, running, *, locked_profiles=()):
        rows = self.profiles()
        if cmd == "profiles":
            return {"profiles": rows, "active": self.active, "max": 8, "pad_profiles": self.pad_profiles()}
        if cmd == "set_pad_profiles":
            return self.set_pad_profiles(msg.get("pad_profiles"))
        pid = msg.get("id")
        row = next((r for r in rows if r["id"] == pid), None)
        guest = cmd == "set_profile" and "id" in msg and pid is None
        if cmd != "add_profile" and not row and not guest:
            return {"ok": False, "error": "no_such_profile"}
        if cmd in ("add_profile", "edit_profile"):
            name = msg.get("name", (row or {}).get("name"))
            if not isinstance(name, str) or not (1 <= len(name.strip()) <= 16) or not name.strip().isprintable():
                return {"ok": False, "error": "bad_name"}
            name = name.strip()
            if name.casefold() == "guest" and name != (row or {}).get("name"):
                return {"ok": False, "error": "bad_name"}
            if any(r["name"].casefold() == name.casefold() and r != row for r in rows):
                return {"ok": False, "error": "name_taken"}
            avatar = msg.get("avatar", (row or {}).get("avatar", len(rows) % len(AVATAR_SLUGS)))
            if type(avatar) is not int or not 0 <= avatar < len(AVATAR_SLUGS):
                return {"ok": False, "error": "bad_avatar"}
            if cmd == "add_profile":
                if len(rows) >= 8:
                    return {"ok": False, "error": "too_many"}
                pid = "p" + secrets.token_hex(8)
                with self.db:
                    self.db.execute("INSERT INTO profiles VALUES (?,?,?,?)", (pid, name, avatar, time.time()))
            else:
                with self.db:
                    self.db.execute("UPDATE profiles SET name=?, avatar=? WHERE id=?", (name, avatar, pid))
            return {"id": pid}
        if cmd == "set_profile":
            if running and pid != self.active:
                return {"ok": False, "error": "game"}
            changed = pid != self.active
            with self.db:
                if guest:
                    self.db.execute("INSERT OR REPLACE INTO library_settings VALUES ('guest', ?)", (self.boot,))
                else:
                    self.db.execute("DELETE FROM library_settings WHERE key='guest'")
                    self.db.execute("UPDATE current SET profile=?", (pid,))
            return {"active": pid, "changed": changed}
        if cmd == "delete_profile":
            if pid in locked_profiles or (running and pid == self.active):
                return {"ok": False, "error": "game"}
            if len(rows) == 1:
                return {"ok": False, "error": "last_profile"}
            path = self.saves / pid
            with self.db:
                self.db.execute("DELETE FROM profiles WHERE id=?", (pid,))
                self.db.execute("UPDATE current SET profile=? WHERE profile=?", (self.profiles()[0]["id"], pid))
                prefs = self.pad_profiles()
                if pid in prefs.values():
                    prefs = {key: value for key, value in prefs.items() if value != pid}
                    self.db.execute("UPDATE library_settings SET value=? WHERE key='pad_profiles'",
                                    (json.dumps(prefs),))
            removed = path.exists()
            if removed:
                remove_tree(path)
            self.downloads.retire(self.caches / pid)
            return {"active": self.active, "saves_removed": removed}
        raise ValueError("Unknown profile command.")

    def _upsert(self, record):
        fields = asdict(record)
        if record.content_rating is not None:
            fields["content_rating"] = json.dumps(record.content_rating)
        if record.itch_release is not None:
            fields["itch_release"] = json.dumps(record.itch_release)
        if record.hardware is not None:
            fields["hardware"] = json.dumps(record.hardware)
        keys = ",".join(fields)
        values = ",".join("?" for _ in fields)
        # Replacing an installation also drops its release check via ON DELETE CASCADE.
        self.db.execute(f"INSERT OR REPLACE INTO games({keys}) VALUES ({values})", tuple(fields.values()))

    def _lock_path(self, gid):
        source, slug = parts(gid)
        if source == "dev":
            return self.locks / (slug + ".lock")
        if source == "itch":
            return self.meta / "itch-locks" / (slug + ".lock")
        name = slug.replace("/", ":")
        if len(name) + len(".lock") > 255:  # The longest valid ID exceeds NAME_MAX.
            name = hashlib.sha256(slug.encode()).hexdigest()
        return self.meta / "github-locks" / (name + ".lock")

    def _lock_publication(self, handle, mode):
        # Only the supervisor's own short cleanup rename may delay a user operation.
        # A launch or a deployment in a separate SSH process still reports busy immediately.
        with self.stage_cleanup:
            fcntl.flock(handle, mode | fcntl.LOCK_NB)

    @contextmanager
    def _publication(self, gid):
        with self._lock_path(gid).open("a") as handle:
            try:
                self._lock_publication(handle, fcntl.LOCK_EX)
            except BlockingIOError as exc:
                raise ValueError("This game is being launched or updated. Try again shortly.") from exc
            yield

    def hold_launch(self, gid):
        handle = self._lock_path(gid).open("a")
        try:
            self._lock_publication(handle, fcntl.LOCK_SH)
            path = self.game(gid)["install_dir"]
            directory = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
            try:
                fcntl.flock(directory, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BaseException:
                os.close(directory)
                raise
        except BaseException:
            handle.close()
            raise
        return handle, directory

    @staticmethod
    def _retire(path, *, detach=False):
        # A running process may still have this tree bound as its /app.
        fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            if detach:
                retired = path.with_name(".removed-" + secrets.token_hex(12))
                path.rename(retired)
                return retired
            remove_tree(path)
        finally:
            os.close(fd)

    def _dev_stages(self, slug):
        # A different game may be named e.g. demo.stage-two.
        prefix = "." + slug + ".stage-"
        return [path for path in self.dev.glob(prefix + "*") if "." not in path.name[len(prefix):]]

    def _clear_dev_stages(self, slug):
        for path in self._dev_stages(slug):
            if path.is_dir() and not path.is_symlink():
                self._retire(path)

    def collect_dev_stages(self, gid):
        _, slug = parts(gid)
        candidates = self._dev_stages(slug)
        if not candidates:
            return
        retired = []
        try:
            with self.stage_cleanup, self._publication(gid):
                for path in candidates:
                    if path.is_dir() and not path.is_symlink():
                        detached = self._retire(path, detach=True)
                        if detached:
                            retired.append(detached)
        except ValueError:
            # The SSH publisher owns its stage until it has finished or rolled back.
            return
        finally:
            for path in retired:
                # Once renamed, nobody can publish this tree. Delete it off the user path.
                self._retire(path)

    def _cleanup(self, gid):
        source, target = parts(gid)
        parent = (self.itch_root if source == "itch" else self.github) / target
        if parent.is_symlink():
            raise ValueError("Unsafe release directory.")
        rec = self.db.execute("SELECT install_dir FROM games WHERE id=?", (gid,)).fetchone()
        keep = Path(rec[0]) if rec else None
        if parent.is_dir():
            for path in parent.iterdir():
                if (
                    path != keep
                    and path.name.startswith((".stage-", "release-"))
                    and path.is_dir()
                    and not path.is_symlink()
                ):
                    try:
                        self._retire(path)
                    except FileNotFoundError:
                        pass

    def reconcile(self, *, backfill_ratings=False, backfill_sessions=False, backfill_hardware=False):
        # Keep previous saves even when a retired source or architecture cannot run here.
        with self.db:
            self.db.execute("DELETE FROM games WHERE source NOT IN ('github','dev','itch')")
            for row in self.db.execute("SELECT * FROM installed_games").fetchall():
                try:
                    source, slug = parts(row["id"])
                    path = Path(row["install_dir"])
                    expected_slug = slug.rsplit("/", 1)[-1]
                    if source == "itch":
                        expected_slug = ItchLibrary.validate_install(self, row, slug, path)
                    if (
                        source != row["source"]
                        or not path.is_dir()
                        or path.is_symlink()
                        or (source == "dev" and path != self.dev / slug)
                        or (
                            source == "github"
                            and (path.parent != self.github / slug or not path.name.startswith("release-"))
                        )
                    ):
                        raise ValueError("Invalid install directory.")
                except (OSError, ValueError):
                    self.db.execute("DELETE FROM games WHERE id=?", (row["id"],))
                    continue
                if source != "dev" and (backfill_sessions or backfill_ratings or backfill_hardware):
                    try:
                        installed = manifest.installed_manifest(path)
                    except manifest.Refused:
                        continue
                    if installed.slug != expected_slug:
                        continue
                    if backfill_sessions and installed.multi_profile:
                        self.db.execute("UPDATE games SET multi_profile=1 WHERE id=?", (row["id"],))
                    if backfill_ratings and installed.content_rating is not None:
                        self.db.execute("UPDATE games SET content_rating=? WHERE id=?",
                                        (json.dumps(installed.content_rating), row["id"]))
                    if backfill_hardware and installed.hardware is not None:
                        self.db.execute("UPDATE games SET hardware=? WHERE id=?",
                                        (json.dumps(installed.hardware), row["id"]))
            self.db.execute("DELETE FROM game_updates WHERE game NOT IN (SELECT id FROM games WHERE source='github')")
            self.db.execute("DELETE FROM game_performance WHERE game NOT IN (SELECT id FROM games)")
            self.db.execute("DELETE FROM game_performance_mode WHERE game NOT IN (SELECT id FROM games)")
        # The SSH guest may have exited after publishing the folder, before registration.
        # Reading its published directory under the same lock also refreshes old metadata.
        for path in self.dev.iterdir():
            # A completed live reload can leave the old tree pinned until the game exits.
            slug, stage, _ = path.name.removeprefix(".").rpartition(".stage-")
            if path.name.startswith(".") and stage and SLUG.fullmatch(slug):
                try:
                    with self._publication("dev:" + slug):
                        if path.is_dir() and not path.is_symlink():
                            self._retire(path)
                except (ValueError, FileNotFoundError):
                    pass  # Another publication owns this staging directory.
                continue
            if path.name.startswith(".removed-") and path.is_dir() and not path.is_symlink():
                self._retire(path)
                continue
            if not path.is_dir() or path.is_symlink() or not SLUG.fullmatch(path.name):
                continue
            gid = "dev:" + path.name
            try:
                with self._publication(gid):
                    old = self.db.execute("SELECT title,pinned FROM games WHERE id=?", (gid,)).fetchone()
                    try:
                        self.register(path.name, old["title"] if old else None, bool(old and old["pinned"]))
                    except ValueError:
                        with self.db:
                            self.db.execute("DELETE FROM games WHERE id=?", (gid,))
            except (ValueError, FileNotFoundError):
                continue
        # Recover orphaned generations, including a first install interrupted before commit.
        installed = {row[0] for row in self.db.execute("SELECT install_dir FROM games WHERE source='github'")}
        for path in self.github.glob("*/*/*"):
            if str(path) in installed or path.is_symlink() or not path.is_dir():
                continue
            try:
                gid = canonical_id("github:" + path.relative_to(self.github).as_posix())
                with self._publication(gid):
                    self._cleanup(gid)
            except (ValueError, FileNotFoundError):
                continue
        for path in self.itch_root.iterdir():
            if path.is_symlink() or not path.is_dir():
                continue
            try:
                gid = canonical_id("itch:" + path.name)
                with self._publication(gid):
                    self._cleanup(gid)
            except (ValueError, FileNotFoundError):
                continue
        games = (row[0] for row in self.db.execute("SELECT id FROM installed_games"))
        profile_caches = (self.caches / p["id"] for p in self.profiles())
        self.downloads.reconcile(games, saves=self.saves, caches=self.caches, profile_caches=profile_caches)
        web_runtime.collect_uploads(self.meta)
        web_runtime.collect(self.runtimes / "web")

    def register(self, slug, title=None, pinned=False, generation=None, *, development_check=None, prepared=None):
        if not isinstance(slug, str) or not SLUG.fullmatch(slug) or slug != slug.lower() or type(pinned) is not bool:
            raise ValueError("Invalid developer game registration.")
        if title is not None and (not isinstance(title, str) or not 0 < len(title) <= 256):
            raise ValueError("Invalid developer game title.")
        gid = "dev:" + slug
        path = self.dev / slug
        with self.db:
            # Serialize against SSH publication rollback before observing the inode. A
            # delayed registration can never bless the wrong version after a lost reply.
            self.db.execute("BEGIN IMMEDIATE")
            st = path.lstat()
            current = f"dev:{st.st_dev}:{st.st_ino}"
            if generation is not None and generation != current:
                raise ValueError("The staged game directory is no longer current.")
            if prepared is None:
                record = directory_record(gid, path, title, pinned, asset_id=current)
            else:
                # A restricted upload is inventoried on its worker before the
                # exchange. Only relocate metadata for that exact inode.
                if prepared.id != gid or prepared.asset_id != current:
                    raise ValueError("The staged game directory is no longer current.")
                cover = Path(prepared.cover).relative_to(prepared.install_dir) if prepared.cover else None
                record = replace(prepared, install_dir=str(path), cover=str(path / cover) if cover else None)
            for base in [self.downloads.root, *(self.saves / p["id"] for p in self.profiles())]:
                old, dest = base / ("dev-" + slug), base / "dev" / slug
                if old.is_dir() and not old.is_symlink() and not os.path.lexists(dest):
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    old.rename(dest)
                    fsync_dir(dest.parent)
                    fsync_dir(base)
            self._upsert(record)
            if development_check is not None:
                # The shared setting survives a replacement, unlike a GitHub
                # release approval. Recheck access at the commit boundary.
                self.db.execute("INSERT OR IGNORE INTO development_projects VALUES (?,0)", (gid,))
                if not development_check():
                    raise ValueError("Game development access expired.")
        return gid

    @staticmethod
    def _game_fields(row):
        game = dict(row)
        game["multi_profile"] = bool(game.get("multi_profile"))
        rating = game.get("content_rating")
        if isinstance(rating, str):  # A SQLite row, rather than an already decoded summary.
            rating = json.loads(rating)
        game.update(content_rating=rating, content_notes=oars.notes(rating))
        hw = game.get("hardware")
        if isinstance(hw, str):
            hw = json.loads(hw)
        game["hardware"] = hw
        release = game.pop("itch_release", None)
        if game.get("source") == "itch" and release:
            game["itch_release"] = json.loads(release) if isinstance(release, str) else release
        return game

    def game(self, gid):
        source, slug = parts(gid)
        row = self.db.execute("SELECT * FROM games WHERE id=?", (source + ":" + slug,)).fetchone()
        if row is None:
            raise MissingGame("Game is not installed.")
        return {**self._game_fields(row), "state": "installed"}

    def games(self):
        rows = self.db.execute(
            """SELECT g.*, h.last_played, h.playtime_s, h.play_count, u.update_needed,
                      COALESCE(s.internet, g.default_internet) AS internet,
                      COALESCE(p.enabled, 0) AS performance_mode
            FROM installed_games g LEFT JOIN history h ON h.game=g.id AND h.profile=? AND h.account=''
            LEFT JOIN release_checks u ON u.game=g.id
            LEFT JOIN game_settings s ON s.game=g.id
            LEFT JOIN game_performance_mode p ON p.game=g.id
            ORDER BY COALESCE(h.last_played,0) DESC, g.title COLLATE NOCASE""",
            (self.active,),
        )
        return [self._tile(r) for r in rows]

    def _tile(self, row):
        game = self._game_fields(row)
        if "internet" in game:
            game["internet"] = bool(game["internet"])
        if "performance_mode" in game:
            game["performance_mode"] = bool(game["performance_mode"])
        game.pop("repo_id", None)
        game.pop("owner_id", None)
        if game["source"] == "itch":
            release = game.pop("itch_release")
            project = self.itch.project(game["id"])["project"]
            hw = game.get("hardware") if game.get("hardware") is not None else release.get("hardware")
            game.update(project=project, creator=project.split("/")[0], edition=release["edition"],
                        target=release["arch"], hardware=hw)
        game.update(
            name=game["title"],
            cover_file=game["cover"],
            state="installed",
            kind="game",
            fully_installed=True,
            update_needed=bool(game.get("update_needed")),
            repo=github_target(game["id"])[0] if game["source"] == "github" else None,
            playtime_s=game.get("playtime_s") or 0,
            play_count=game.get("play_count") or 0,
            last_played=game.get("last_played"),
            pinned=bool(game["pinned"]),
            prerelease=bool(game.get("prerelease")),
        )
        return game

    def summary(self, row, detail=False):
        gid = canonical_id(row["id"])
        history = self.db.execute(
            "SELECT * FROM history WHERE game=? AND profile=? AND account=''", (gid, self.active)
        ).fetchone()
        game = self._tile({**dict(row), **dict(history or {})})
        if game["source"] == "github":
            check = self.db.execute("SELECT update_needed FROM release_checks WHERE game=?", (gid,)).fetchone()
            game["update_needed"] = bool(check and check[0])
        game["profile"] = self.active
        if detail:
            usage = self.downloads.usage(self.data_dir(gid), priority=True)
            save = self.save_dir(gid)
            saved = tree_size(save) if save else 0
            has_save = bool(saved or save and any(files for _, _, files in os.walk(save)))
            shared = self.shared_save_dir(gid)
            shared_size = tree_size(shared)
            game.update(
                internet=self.internet(gid),
                performance_mode=self.performance_mode(gid),
                data_bytes=usage.bytes if usage else None,
                has_data=usage.has_data if usage else None,
                save_path=str(save) if save else None,
                has_save=has_save,
                has_shared_save=bool(shared_size or any(files for _, _, files in os.walk(shared))),
                shared_save_bytes=shared_size,
                save={"bytes": saved, "state": "saved" if has_save else "none"},
            )
            if game["source"] == "github":
                # Known offline: the channel this game follows and the installed kind.
                game.update(self.channel_info(gid))
        return game

    def search(self, query=""):
        return self.search_page(query)[1]

    def search_page(self, query):
        generation, results = self.client.search_page(query)
        installed = {r["id"]: r for r in self.games()}
        for i, tile in enumerate(results):
            local = installed.get(tile["id"])
            if local:
                if "catalog_identity" in tile:
                    local["catalog_identity"] = tile["catalog_identity"]
                results[i] = local
        if len(json.dumps(results)) > (8 << 20) - 4096:
            raise ReleaseError("catalog_unavailable", "Too many results. Try a more specific search.")
        return generation, results

    def support(self, gid, observed):
        gid = canonical_id(gid)
        installed = self.db.execute("SELECT repo_id, owner_id FROM games WHERE id=?", (gid,)).fetchone()
        return self.client.directory.support(gid, observed, identity(installed) if installed else None)

    def tile_cover(self, gid, ref="HEAD"):
        if parts(gid)[0] != "github":
            return self.game(gid)["cover"]
        return self.client.tile_cover(gid, ref)

    # ── release channels: a console-wide default and each GitHub game's own choice ──
    def default_channel(self):
        row = self.db.execute("SELECT value FROM library_settings WHERE key='default_channel'").fetchone()
        return row[0] if row and row[0] in CHANNELS else "stable"

    def set_default_channel(self, channel):
        if channel not in CHANNELS:
            raise ValueError("The release channel must be stable or prerelease.")
        with self.db:
            self.db.execute(
                "INSERT INTO library_settings(key,value) VALUES ('default_channel',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (channel,),
            )
        return {"default_channel": channel}

    @staticmethod
    def _github_id(gid):
        source, target = parts(gid)
        if source != "github":
            raise ValueError("Only GitHub games have release channels.")
        return f"github:{target}"

    def channel_override(self, gid):
        row = self.db.execute("SELECT channel FROM game_channels WHERE game=?", (self._github_id(gid),)).fetchone()
        return row[0] if row and row[0] in CHANNELS else None

    def effective_channel(self, gid):
        return self.channel_override(gid) or self.default_channel()

    def channel_info(self, gid):
        override, default = self.channel_override(gid), self.default_channel()
        return {"channel": override or default, "channel_override": override, "default_channel": default}

    def set_channel(self, gid, channel):
        """Follow a channel for one game, installed or not; None follows the default again."""
        gid = self._github_id(gid)
        if channel is not None and channel not in CHANNELS:
            raise ValueError("The release channel must be stable, prerelease or the console default.")
        with self.db:
            if channel is None:
                self.db.execute("DELETE FROM game_channels WHERE game=?", (gid,))
            else:
                self.db.execute(
                    "INSERT INTO game_channels(game,channel) VALUES (?,?) "
                    "ON CONFLICT(game) DO UPDATE SET channel=excluded.channel",
                    (gid, channel),
                )
        return {"id": gid, **self.channel_info(gid)}

    def _last_poll_at(self, now):
        return self.db.execute("""
            SELECT MAX(at) FROM (
                SELECT checked_at AS at FROM game_updates
                UNION ALL
                SELECT CAST(value AS REAL) FROM library_settings WHERE key='last_poll_attempt'
            ) WHERE at<=?""", (now,)).fetchone()[0]

    def poll_wait(self, now=None, *, spacing=600):
        """Seconds remaining before the next background poll slot opens."""
        now = time.time() if now is None else now
        last = self._last_poll_at(now)
        return max(0.0, spacing - (now - last)) if last is not None else 0.0

    def claim_console_poll(self, spacing, now=None):
        """Coordinate a background OS API request with the existing game poller."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            now = time.time() if now is None else now
            wait = self.poll_wait(now, spacing=spacing)
            if not wait:
                self.db.execute("INSERT OR REPLACE INTO library_settings VALUES ('last_poll_attempt',?)", (str(now),))
            return wait

    def next_due(self, now=None, *, interval=8 * 3600, spacing=600, claim=None):
        """Group due games by the oldest check. Only reserve a slot if the group is still next."""
        with self.db:
            if claim is not None:
                self.db.execute("BEGIN IMMEDIATE")
            now = time.time() if now is None else now
            last = self._last_poll_at(now)
            if last is not None and now - last < spacing:
                return None
            rows = self.db.execute("""
                SELECT game,channel FROM release_checks
                WHERE checked_at IS NULL OR checked_at>? OR checked_at<=?
                ORDER BY CASE WHEN checked_at<=? THEN checked_at END, game""",
                (now, now - interval, now),
            ).fetchall()
            if not rows:
                return None
            repo, _ = github_target(rows[0]["game"])
            candidate = repo, tuple((r["game"], r["channel"]) for r in rows if github_target(r["game"])[0] == repo)
            if claim is not None:
                if repo != claim[0] or not set(claim[1]).issubset(candidate[1]):
                    return None
                # Keep the budget across failures, uninstalls and supervisor restarts.
                self.db.execute("INSERT OR REPLACE INTO library_settings VALUES ('last_poll_attempt',?)", (str(now),))
        return candidate

    def record_check(self, gid, channel, chosen, *, now=None):
        """Record the selected release (including a yanked release's replacement)."""
        now = time.time() if now is None else now
        tag = chosen["tag"] if chosen else None
        asset_id = self.client.fingerprint(chosen["asset"]) if chosen else None
        return bool(self._record_release(gid, channel, tag, asset_id, checked_at=now))

    def _record_release(self, gid, channel, tag, asset_id, *, checked_at):
        """Return the change in badge visibility, or None if the observation was superseded."""
        gid = canonical_id(gid)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            before = self.db.execute("SELECT * FROM release_checks WHERE game=?", (gid,)).fetchone()
            if before is None or before["channel"] != channel:
                return None  # Removed or switched channels during the request.
            previous = before["checked_at"]
            if previous is not None and checked_at < previous <= time.time():
                return None  # A more recent observation arrived while the request was in flight.
            self.db.execute(
                "INSERT OR REPLACE INTO game_updates(game,checked_at,channel,tag,asset_id) VALUES (?,?,?,?,?)",
                (gid, checked_at, channel, tag, asset_id),
            )
            after = self.db.execute("SELECT update_needed FROM release_checks WHERE game=?", (gid,)).fetchone()
        return before["update_needed"] != after["update_needed"]

    def preview(self, gid, refresh=False, *, expected=None):
        if parts(gid)[0] != "github":
            return self.summary(self.game(gid), detail=True)
        channel = self.channel_info(gid)
        remote = {**self.client.preview(gid, channel=channel["channel"], refresh=refresh, expected=expected), **channel}
        observed = remote.pop("_observed")
        return {**self._merge_preview(remote, channel), "_observed": observed}

    def _merge_preview(self, remote, channel):
        checked_at = remote.pop("release_checked_at")
        try:
            local = self.game(remote["id"])
        except MissingGame:
            return remote
        if time.time() - checked_at >= CACHE_TTL:
            # Offline previews can still browse the cached version list.
            return {**self.summary(local, detail=True), "releases": remote["releases"],
                    "has_prereleases": remote["has_prereleases"]}
        latest = remote["latest_tag"]
        flipped = self._record_release(local["id"], channel["channel"], latest, remote["asset_id"],
                                       checked_at=checked_at)
        if flipped is None:
            return self.summary(self.game(local["id"]), detail=True)
        update_needed = bool(
            remote["installable"] and (latest != local["tag"] or remote["asset_id"] != local["asset_id"])
        )
        return {
            **self.summary(local, detail=True),
            **{
                key: remote[key]
                for key in (
                    "installable",
                    "release_status",
                    "available_arches",
                    "latest_tag",
                    "latest_prerelease",
                    "latest_prerelease_tag",
                    "has_prereleases",
                    "releases",
                    "download_total",
                )
            },
            **channel,
            "update_needed": update_needed,
            # Following Stable again from a newer pre-release installs an older version.
            "downgrade": bool(update_needed and newer(local["tag"], latest)),
        }

    def web_runtime(self):
        return web_runtime.installed(self.runtimes / "web")

    def ensure_web_runtime(self, progress=None, *, archive=None, interrupted=None):
        # The runtime has its own cross-process lock and reserve checks. A
        # launch should not wait for an unrelated game download to finish.
        return web_runtime.ensure(self.runtimes / "web", self.client, progress, archive=archive, interrupted=interrupted)

    def install(self, gid, progress=None, *, tag=None, expected=None, hardware_profile=None):
        try:
            return self._install(gid, progress, tag, expected, hardware_profile=hardware_profile)
        except OSError as exc:
            if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                raise ReleaseError("no_space", "Insufficient space for this release.") from exc
            raise

    def _install(self, gid, progress, wanted=None, expected=None, *, hardware_profile=None):
        gid = self._github_id(gid)
        parent = self.github / parts(gid)[1]
        parent.mkdir(parents=True, exist_ok=True)
        with self.transfer, self._publication(gid):
            channel = self.effective_channel(gid)
            ref, entry, observed = self.client.default_game(gid, refresh=True, expected=expected, installing=True)
            found = self.client.releases(gid, channel=channel, tag=wanted, refresh=True)
            chosen = found["selected"]
            if not chosen:
                if found["unsupported_arch"]:
                    arches = found["available_arches"]
                    raise ReleaseError("unsupported_arch", "Available Linux builds: " + ", ".join(arches) + ".",
                                       available_arches=arches)
                if wanted is not None:
                    raise ReleaseError(
                        "not_found", f"GitHub Release {wanted} has no compatible Couchmix .tar.gz asset."
                    )
                if channel == "stable" and found["has_prereleases"]:
                    raise ReleaseError(
                        "no_release",
                        "Only a pre-release is available. Switch this game to pre-releases to install it.",
                    )
                raise ReleaseError(
                    "not_found", "No compatible Couchmix .tar.gz asset in the latest GitHub Release."
                )
            tag, asset, prerelease = chosen["tag"], chosen["asset"], chosen["prerelease"]
            if hardware_profile is not None:
                repo, slug = github_target(gid)
                hw_entry = None
                if not tag or tag == ref:
                    hw_entry = entry
                else:
                    try:
                        tagged = self.client._catalog(repo, tag, refresh=True)
                    except (OSError, ValueError):
                        tagged = {}
                    if slug in tagged:
                        hw_entry = tagged[slug]
                if hw_entry and hw_entry.get("hardware"):
                    compat = runner_hardware.evaluate(hw_entry.get("hardware"), hardware_profile)
                    if compat["status"] == "incompatible":
                        raise ReleaseError(compat["reason"] or "hardware_graphics",
                                           compat["detail"] or "This game cannot run on this console.")
            target = chosen["target"]
            # Choosing a pre-release by hand opts this game in, so the page
            # doesn't offer to go straight back to the stable release.
            opt_in = wanted is not None and prerelease and channel == "stable"
            self._cleanup(gid)
            fingerprint = self.client.fingerprint(asset)
            prior = self.db.execute("SELECT * FROM games WHERE id=?", (gid,)).fetchone()
            if prior and prior["asset_id"] == fingerprint and prior["tag"] == tag:
                if target == "web":
                    self.ensure_web_runtime(progress)
                with self.db:
                    self.db.execute("UPDATE games SET prerelease=?,repo_id=?,owner_id=? WHERE id=?",
                                    (prerelease, observed.get("repo_id"), observed.get("owner_id"), gid))
                    self.db.execute("DELETE FROM game_updates WHERE game=?", (gid,))
                    if opt_in:
                        self._opt_in(gid)
                return self.summary(self.game(gid), detail=True)
            with tempfile.TemporaryDirectory(prefix=".stage-", dir=parent) as temp:
                stage = Path(temp)
                archive = stage / "download"
                unpacked = stage / "tree"
                unpacked.mkdir()
                self.client.download(asset, archive, progress)
                if progress:
                    progress("verifying", asset["size"], asset["size"])
                try:
                    archives.unpack(archive, unpacked, asset["name"], allow_links=target != "web")
                    record = directory_record(gid, unpacked, tag=tag, asset_id=fingerprint,
                                              prerelease=prerelease, target=target)
                except (
                    EOFError,
                    OSError,
                    RuntimeError,
                    ValueError,
                    zlib.error,
                    tarfile.TarError,
                ) as exc:
                    if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
                        raise
                    raise ReleaseError("bad_archive", f"Could not install release: {exc}") from exc
                if hardware_profile is not None and record.hardware:
                    compat = runner_hardware.evaluate(record.hardware, hardware_profile)
                    if compat["status"] == "incompatible":
                        raise ReleaseError(compat["reason"] or "hardware_graphics",
                                           compat["detail"] or "This game cannot run on this console.")
                if target == "web":
                    archive.unlink()
                    self.ensure_web_runtime(progress)
                dest = parent / ("release-" + secrets.token_hex(12))
                cover = str(dest / Path(record.cover).relative_to(unpacked)) if record.cover else None
                unpacked.rename(dest)
                fsync_dir(parent)
                fsync_dir(parent.parent)
                fsync_dir(parent.parent.parent)
                fsync_dir(self.github)
                # The committed directory pointer switches atomically, including during a power loss.
                with self.db:
                    self._upsert(replace(record, install_dir=str(dest), cover=cover, **observed))
                    if opt_in:
                        self._opt_in(gid)
            self._cleanup(gid)
            return self.summary(self.game(gid), detail=True)

    def _opt_in(self, gid):
        self.db.execute(
            "INSERT INTO game_channels(game,channel) VALUES (?, 'prerelease') "
            "ON CONFLICT(game) DO UPDATE SET channel=excluded.channel",
            (gid,),
        )

    def save_dir(self, gid, profile=None):
        """The active profile's saves for this game, or another's. None for Guest."""
        pid = self.active if profile is None else profile
        if pid is None:
            return None
        if not SLUG.fullmatch(pid):
            raise ValueError("Invalid profile ID.")
        return self.saves.joinpath(pid, *parts(gid))

    def shared_save_dir(self, gid):
        return self.saves.joinpath("_shared", *parts(gid))

    def cache_dir(self, gid, profile=None):
        pid = self.active if profile is None else profile
        if not SLUG.fullmatch(pid):
            raise ValueError("Invalid profile ID.")
        return self.caches.joinpath(pid, *parts(gid))

    def shared_cache_dir(self, gid):
        return self.caches.joinpath("_shared", *parts(gid))

    def data_dir(self, gid):
        return self.downloads.root.joinpath(*parts(gid))

    def internet(self, gid):
        gid = canonical_id(gid)
        row = self.db.execute("SELECT internet FROM game_settings WHERE game=?", (gid,)).fetchone()
        return bool(row[0]) if row else bool(self.game(gid)["default_internet"])

    def set_internet(self, gid, enabled):
        gid = self.game(gid)["id"]
        if type(enabled) is not bool:
            raise ValueError("enabled must be true or false.")
        with self.db:
            self.db.execute(
                "INSERT INTO game_settings(game,internet) VALUES (?,?) ON CONFLICT(game) DO UPDATE SET internet=excluded.internet",
                (gid, enabled),
            )
        return {"id": gid, "internet": enabled}

    def performance_mode(self, gid):
        gid = canonical_id(gid)
        row = self.db.execute("SELECT enabled FROM game_performance_mode WHERE game=?", (gid,)).fetchone()
        return bool(row[0]) if row else False

    def set_performance_mode(self, gid, enabled):
        gid = self.game(gid)["id"]
        if type(enabled) is not bool:
            raise ValueError("enabled must be true or false.")
        with self.db:
            self.db.execute(
                """INSERT INTO game_performance_mode(game,enabled) VALUES (?,?)
                   ON CONFLICT(game) DO UPDATE SET enabled=excluded.enabled""",
                (gid, 1 if enabled else 0),
            )
        return {"id": gid, "performance_mode": enabled}

    def suggest_performance_mode(self, gid, *, release_id=None):
        gid = canonical_id(gid)
        if self.performance_mode(gid):
            return False
        history = self.performance_history(gid, performance_mode=False, limit=5)
        return runner_hardware.suggest_performance_mode(history, current_release_id=release_id)

    def record_performance(self, gid, summary, *, release_id="", performance_mode=False,
                           recorded_at=None, keep=20):
        """Persist a compact per-run frame-interval histogram summary in SQLite."""
        gid = canonical_id(gid)
        if not isinstance(summary, dict):
            raise ValueError("Invalid frame performance summary.")
        total_commits = summary.get("total_commits")
        active_frames = summary.get("active_frames")
        idle_intervals = summary.get("idle_intervals")
        active_ms = summary.get("active_ms")
        refresh_hz = summary.get("refresh_hz")
        if (any(type(v) is not int or v < 0 for v in (total_commits, active_frames, idle_intervals))
                or isinstance(active_ms, bool) or not isinstance(active_ms, (int, float)) or active_ms < 0):
            raise ValueError("Invalid frame performance counters.")
        if refresh_hz is not None and (isinstance(refresh_hz, bool) or not isinstance(refresh_hz, (int, float)) or refresh_hz < 0):
            refresh_hz = None
        rel = str(release_id or "")[:256]
        mode = 1 if performance_mode else 0
        when = time.time() if recorded_at is None else float(recorded_at)
        encoded = json.dumps(summary, separators=(",", ":"), sort_keys=True)
        with self.db:
            self.db.execute(
                """INSERT INTO game_performance
                   (game, release_id, performance_mode, recorded_at, refresh_hz,
                    active_frames, idle_intervals, total_commits, active_ms, summary)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (gid, rel, mode, when, float(refresh_hz) if refresh_hz is not None else None,
                 active_frames, idle_intervals, total_commits, float(active_ms), encoded),
            )
            if keep and keep > 0:
                self.db.execute(
                    """DELETE FROM game_performance
                       WHERE game=? AND performance_mode=?
                         AND id NOT IN (
                             SELECT id FROM game_performance
                             WHERE game=? AND performance_mode=?
                             ORDER BY recorded_at DESC, id DESC LIMIT ?
                         )""",
                    (gid, mode, gid, mode, int(keep)),
                )

    def performance_history(self, gid, *, release_id=None, performance_mode=None, limit=20):
        """Read recorded per-run frame-interval summaries, newest first."""
        gid = canonical_id(gid)
        clauses = ["game=?"]
        params = [gid]
        if release_id is not None:
            clauses.append("release_id=?")
            params.append(str(release_id))
        if performance_mode is not None:
            clauses.append("performance_mode=?")
            params.append(1 if performance_mode else 0)
        params.append(max(1, int(limit)))
        rows = self.db.execute(
            f"""SELECT game, release_id, performance_mode, recorded_at, refresh_hz,
                       active_frames, idle_intervals, total_commits, active_ms, summary
                FROM game_performance WHERE {' AND '.join(clauses)}
                ORDER BY recorded_at DESC, id DESC LIMIT ?""",
            tuple(params),
        ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["performance_mode"] = bool(item["performance_mode"])
            item["summary"] = json.loads(item["summary"])
            out.append(item)
        return out

    def played(self, gid, seconds=0, started=False, profile=None, *, profiles=None):
        gid = canonical_id(gid)
        # An explicit empty list is an all-Guest session and earns no history.
        participants = (profile or self.active,) if profiles is None else dict.fromkeys(profiles)
        now = time.time()
        with self.db:
            self.db.executemany(
                """INSERT INTO history(profile,game,account,last_played,playtime_s,play_count)
                VALUES (?,?,'',?,?,?) ON CONFLICT(profile,game,account) DO UPDATE SET
                last_played=CASE WHEN excluded.play_count>0 THEN excluded.last_played ELSE last_played END,
                playtime_s=playtime_s+excluded.playtime_s, play_count=play_count+excluded.play_count""",
                [(pid, gid, now, max(0, seconds), int(started)) for pid in participants if pid is not None],
            )

    def clear_save(self, gid):
        gid = self.game(gid)["id"]
        path = self.save_dir(gid)
        cleared = bool(path) and any(files for _, _, files in os.walk(path)) and self.downloads.retire(path)
        if cleared:
            fsync_dir(path.parent)
            with self.db:
                self.db.execute(
                    "INSERT INTO history(profile,game,account,save_cleared_at) VALUES (?,?,'',?) ON CONFLICT(profile,game,account) DO UPDATE SET save_cleared_at=excluded.save_cleared_at",
                    (self.active, gid, time.time()),
                )
        return {"had_save": cleared, "moved_to": None}

    def clear_shared_save(self, gid):
        gid = self.game(gid)["id"]
        path = self.shared_save_dir(gid)
        cleared = any(files for _, _, files in os.walk(path)) and self.downloads.retire(path)
        if cleared:
            fsync_dir(path.parent)
        return {"id": gid, "had_shared_save": cleared}

    def clear_data(self, gid):
        gid = self.game(gid)["id"]
        return {"id": gid, "had_data": self.downloads.retire(self.data_dir(gid))}

    def remove(self, gid):
        source, slug = parts(gid)
        gid = source + ":" + slug
        with self._publication(gid):
            record = self.game(gid)
            path = Path(record["install_dir"])
            # Hide dev folders before dropping their row. Boot recovery must never
            # mistake an interrupted uninstall for a just-published game.
            if source == "dev" and path.is_dir():
                retired = self.dev / (".removed-" + secrets.token_hex(12))
                path.rename(retired)
                fsync_dir(self.dev)
                path = retired
            with self.db:
                self.db.execute("DELETE FROM games WHERE id=?", (gid,))
                self.db.execute("DELETE FROM game_settings WHERE game=?", (gid,))
                self.db.execute("DELETE FROM game_performance_mode WHERE game=?", (gid,))
                self.db.execute("DELETE FROM development_projects WHERE game=?", (gid,))
                self.db.execute("DELETE FROM game_channels WHERE game=?", (gid,))
                self.db.execute("DELETE FROM game_performance WHERE game=?", (gid,))
            if source in ("github", "itch"):
                self._cleanup(gid)
            else:
                if path.is_dir():
                    self._retire(path)
                self._clear_dev_stages(slug)
            self.downloads.retire(self.data_dir(gid))
            self.downloads.retire(self.shared_cache_dir(gid))
            save_kept = any(files for _, _, files in os.walk(self.shared_save_dir(gid)))
            for p in self.profiles():
                if any(files for _, _, files in os.walk(self.save_dir(gid, p["id"]))):
                    save_kept = True
                self.downloads.retire(self.cache_dir(gid, p["id"]))
        return {"id": gid, "save_kept": save_kept}

    def storage(self):
        fs = os.statvfs(self.root)
        size, count = self.db.execute("SELECT COALESCE(SUM(size),0),COUNT(*) FROM installed_games").fetchone()
        usage = [self.downloads.usage(self.data_dir(r["id"])) for r in self.db.execute("SELECT id FROM installed_games")]
        return {
            "free": fs.f_bavail * fs.f_frsize,
            "total": (fs.f_blocks - fs.f_bfree + fs.f_bavail) * fs.f_frsize,
            "reserve": DISK_RESERVE,
            "games_bytes": size,
            "runtimes_bytes": tree_size(self.runtimes),
            "games": count,
            "saves_bytes": tree_size(self.saves),
            "data_bytes": sum(u.bytes for u in usage) if None not in usage else None,
            "caches_bytes": tree_size(self.caches),
        }
