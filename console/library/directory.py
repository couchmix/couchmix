"""Durable catalog snapshots. A network refresh never holds the reader lock."""
from contextlib import closing
from dataclasses import dataclass, replace
import logging
from pathlib import Path
import sqlite3
import threading
import time

from . import catalog
from .registry import canonical_id, github_id, github_target


@dataclass(frozen=True)
class Snapshot:
    generation: int
    repos: dict
    retired: frozenset = frozenset()

    def entry(self, gid):
        if canonical_id(gid) in self.retired:
            return None
        repo, slug = github_target(gid)
        row = self.repos.get(repo)
        return row if row and slug in row["games"] else None


def identity(row):
    return {key: row[key] for key in ("repo_id", "owner_id")}


class Clock:
    """Require synchronization this boot and a new signal after a backwards jump."""
    def __init__(self, marker="/run/systemd/timesync/synchronized"):
        self.marker = Path(marker)
        self.last_time = self.last_elapsed = self.last_sync = self.invalidated = None
        self.lock = threading.Lock()

    def sample(self, *, startup_floor=None):
        with self.lock:
            now, elapsed = time.time(), time.monotonic()
            try:
                signal = self.marker.stat().st_mtime_ns
            except OSError:
                signal = None
            if startup_floor is not None and now < startup_floor:
                self.invalidated = signal
            elif self.last_time is not None and (
                    now < self.last_time or now - self.last_time < (elapsed - self.last_elapsed) * 0.999 - 0.5):
                # Allow normal clock slew. Monotonic time pauses during suspend.
                self.invalidated = self.last_sync
            self.last_time, self.last_elapsed, self.last_sync = now, elapsed, signal
            return now, signal is not None and signal != self.invalidated


class CachedDirectory:
    """Each provider has its own database, locks, retry schedule and watermark."""

    def __init__(self, client, database, document, snapshot, *, clock=None):
        self.client = client
        self.database = database
        self.document = document
        self.snapshot = snapshot
        self.lock = threading.Lock()
        self.fetch_lock = threading.Lock()
        self.state = self.snapshot(0, {})
        self.fetched_at = None
        self.initial_load = True
        self.pending = False
        self.last_trust = False
        self.retry_at = 0
        self.clock = clock or Clock()
        self.changed = None
        with closing(sqlite3.connect(self.database, timeout=12)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS catalog (
                    slot INTEGER PRIMARY KEY CHECK(slot=1), fetched REAL NOT NULL, body BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS retired (game TEXT PRIMARY KEY);
            """)
            cached = db.execute("SELECT fetched,body FROM catalog").fetchone()
            if cached:
                try:
                    # A board without an RTC may reboot before its last download.
                    # Preserve browsing, then use fresh clock samples for support.
                    stamp, rows = self.document.read_snapshot(cached[1], cached[0])
                except ValueError:
                    return
                self.fetched_at = cached[0]
                self.clock.sample(startup_floor=self.fetched_at)
                self.state = self.snapshot(stamp, rows, frozenset(r[0] for r in db.execute("SELECT game FROM retired")))
                self.initial_load = False

    def refresh_background(self):
        """Finish cold searches even if the first fetch fails or awaits time sync."""
        try:
            self.refresh()
        finally:
            if self.initial_load:
                self.initial_load = False
                if not self.state.generation:
                    self.notify()

    def notify(self):
        if self.changed:
            self.changed(self.state.generation)

    def _retire_locked(self, missing):
        missing -= self.state.retired
        if not missing:
            return
        try:
            with closing(sqlite3.connect(self.database, timeout=12)) as db, db:
                db.executemany("INSERT OR IGNORE INTO retired VALUES (?)", [(gid,) for gid in missing])
        except sqlite3.Error:
            # The in-memory removal still applies and direct lookup remains usable.
            logging.exception("Cannot persist catalog withdrawal for %s", self.document.URL)
        self.state = replace(self.state, retired=self.state.retired | missing)
        return True

    def refresh(self, *, force=False):
        """One bounded download. Cold readers can wait, warm readers use self.state."""
        with self.fetch_lock:
            now, trusted = self.clock.sample()
            if trusted and not self.last_trust:
                self.retry_at = 0
            self.last_trust = trusted
            # BOOTTIME advances across suspend, so a long sleep consumes backoff.
            elapsed = time.clock_gettime(time.CLOCK_BOOTTIME) if hasattr(time, "CLOCK_BOOTTIME") else time.monotonic()
            if not force:
                if elapsed < self.retry_at:
                    return
                if self.fetched_at is not None:
                    age = now - self.fetched_at
                    if 0 <= age < 3600 or (age < 0 and not trusted):
                        return
            self.retry_at = elapsed + 60
            with self.client.request(self.document.URL) as response:
                raw = response.read(catalog.MAX_BYTES + 1)
            now, trusted = self.clock.sample()
            stamp, rows = self.document.read_snapshot(raw, now if trusted else 2**63 - 1)
            if stamp > now:
                # A pre-sync cold boot can browse. Never advance the durable
                # watermark or grant support until the timestamp can be checked.
                if not self.state.generation:
                    with self.lock:
                        self.state = self.snapshot(0, rows, self.state.retired)
                        self.pending = True
                return
            with self.lock, closing(sqlite3.connect(self.database, timeout=12)) as db, db:
                if stamp < self.state.generation:
                    raise ValueError("Outdated catalog generation.")
                changed = stamp > self.state.generation
                if changed:
                    db.execute("DELETE FROM retired")
                else:
                    old = db.execute("SELECT body FROM catalog").fetchone()
                    if not old or raw != old[0]:
                        raise ValueError("Conflicting catalog generation.")
                db.execute("INSERT OR REPLACE INTO catalog VALUES (1,?,?)", (now, raw))
                db.commit()
                if changed:
                    self.state = self.snapshot(stamp, rows)
                    self.pending = False
                self.fetched_at = now
                self.retry_at = 0
        if changed:
            self.notify()

    def freshness(self):
        generation = self.state.generation
        now, trusted = self.clock.sample()
        return generation, trusted and 0 < generation <= now < generation + catalog.SUPPORT_TTL


class Directory(CachedDirectory):
    def __init__(self, client):
        super().__init__(client, client.database, catalog, Snapshot)

    def retire_missing(self, repo, remaining=()):
        """A confirmed ownership or membership change overrides offline evidence."""
        with self.lock:
            row = self.state.repos.get(repo)
            if not row:
                return
            missing = {github_id(repo, slug) for slug in row["games"] if slug not in remaining}
            if not self._retire_locked(missing):
                return
        self.notify()

    def support(self, gid, observed, installed):
        """Only the page reply receives this short-lived sidecar."""
        state = self.state
        now, trusted = self.clock.sample()
        expires = state.generation + catalog.SUPPORT_TTL
        if not (gid.startswith("github:") and 0 < state.generation <= now < expires and trusted):
            return state.generation, None
        row = state.entry(gid)
        if not row or not row["funding"] or not row["games"][github_target(gid)[1]].get("support"):
            return state.generation, None
        expected = identity(row)
        if installed is not None and installed != expected:
            return state.generation, None
        if observed != expected and (observed is not None or installed is None):
            return state.generation, None
        url = row["funding"]["url"]
        return state.generation, {"url": url, "host": catalog.funding_host(url), "expires_at": expires}
