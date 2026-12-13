"""Profile bindings in SQLite. Only the supervisor needs to open token files."""

from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
import os
import re
import secrets
import stat

from supervisor.itch_config import SCOPES


@dataclass(frozen=True)
class Link:
    revision: str
    account_id: int
    username: str
    client_id: str
    scopes: str
    connected: bool
    token: str | None = field(default=None, repr=False)


def _check_private(fd, mode):
    info = os.fstat(fd)
    directory = mode == 0o700
    if (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != mode or
            not (stat.S_ISDIR(info.st_mode) if directory else
                 stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
        raise PermissionError("Unsafe itch.io credential storage.")


def _valid_token(token):
    return isinstance(token, str) and re.fullmatch(r"[!-~]{1,8192}", token) is not None


def _reference(name):
    return isinstance(name, str) and re.fullmatch("[a-f0-9]{64}", name)


class Credentials:
    """One local reference per link, even if itch issued identical tokens.

    A SQLite write lock serializes staging, revision checks and orphan
    collection, including across restarts. The old file stays live until
    commit. Cleanup failures never roll back a successful change.
    """

    def __init__(self, store):
        self.store = store
        self.path = store.root / ".itch-credentials"
        store.db.execute("""CREATE TABLE IF NOT EXISTS itch_links (
            profile TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
            revision TEXT NOT NULL, account_id INTEGER NOT NULL, username TEXT NOT NULL,
            client_id TEXT NOT NULL, scopes TEXT NOT NULL, credential TEXT UNIQUE)""")
        self.cleanup()

    @contextmanager
    def _vault(self):
        fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _check_private(fd, 0o700)
            yield fd
        finally:
            os.close(fd)

    def _stage(self, name, token):
        try:
            self.path.mkdir(mode=0o700)
        except FileExistsError:
            pass
        else:
            parent = os.open(self.store.root, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
        with self._vault() as vault:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            fd = os.open(name, flags, 0o600, dir_fd=vault)
            try:
                with os.fdopen(fd, "wb") as f:
                    _check_private(fd, 0o600)
                    f.write(token.encode("ascii"))
                    f.flush()
                    os.fsync(fd)
                os.fsync(vault)
            except BaseException:
                with suppress(OSError):
                    os.unlink(name, dir_fd=vault)
                raise

    def _read(self, name):
        if _reference(name):
            with suppress(OSError, UnicodeError), self._vault() as vault:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=vault)
                with os.fdopen(fd, "rb") as f:
                    _check_private(fd, 0o600)
                    token = f.read(8193).decode("ascii")
                    if _valid_token(token):
                        return token
        return None

    def _discard(self, name):
        if _reference(name):
            with suppress(OSError), self._vault() as vault:
                os.unlink(name, dir_fd=vault)
                os.fsync(vault)

    def cleanup(self):
        """After a crash or profile deletion, never reattach a stray file."""
        db = self.store.db
        with db, suppress(OSError), self._vault() as vault:
            db.execute("BEGIN IMMEDIATE")
            live = {row[0] for row in db.execute("SELECT credential FROM itch_links")}
            for name in os.listdir(vault):
                if _reference(name) and name not in live:
                    with suppress(OSError):
                        os.unlink(name, dir_fd=vault)
            os.fsync(vault)

    def _row(self, profile):
        return self.store.db.execute("SELECT * FROM itch_links WHERE profile=?", (profile,)).fetchone()

    def get(self, profile, *, metadata_only=False):
        row = self._row(profile)
        if row is None:
            return None
        token = None if metadata_only else self._read(row["credential"])
        return Link(row["revision"], row["account_id"], row["username"], row["client_id"], row["scopes"],
                    bool(row["credential"] if metadata_only else token), token)

    def save(self, profile, *, expected, account_id, username, client_id, scopes, token, replace=False):
        if (type(account_id) is not int or not 0 < account_id < 2**63 or
                not isinstance(username, str) or not re.fullmatch("[a-zA-Z0-9_-]{1,128}", username) or
                not isinstance(client_id, str) or not re.fullmatch("[!-~]{1,256}", client_id) or
                not isinstance(scopes, str) or not re.fullmatch("[ -~]{1,2048}", scopes) or
                not set(SCOPES.split()) <= set(scopes.split()) or not _valid_token(token)):
            raise ValueError("Invalid itch.io credentials.")
        revision, reference = secrets.token_hex(16), secrets.token_hex(32)
        db = self.store.db
        staged = False
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                old = self._row(profile)
                if expected != (old["revision"] if old else None):
                    raise ValueError("This profile's itch.io account changed.")
                if old and old["account_id"] != account_id and replace is not True:
                    raise ValueError("Confirm the account change on the TV.")
                self._stage(reference, token)
                staged = True
                db.execute("INSERT OR REPLACE INTO itch_links VALUES (?,?,?,?,?,?,?)",
                           (profile, revision, account_id, username, client_id, scopes, reference))
        except BaseException:
            if staged:
                self._discard(reference)
            raise
        if old:
            self._discard(old["credential"])
        return Link(revision, account_id, username, client_id, scopes, True, token)

    def invalidate(self, profile, revision):
        """A verified 401 can clear only the credential used for that request."""
        db = self.store.db
        with db:
            db.execute("BEGIN IMMEDIATE")
            old = self._row(profile)
            if not old or old["revision"] != revision or not old["credential"]:
                return False
            db.execute("UPDATE itch_links SET credential=NULL, revision=? WHERE profile=?",
                       (secrets.token_hex(16), profile))
        self._discard(old["credential"])
        return True

    def disconnect(self, profile):
        db = self.store.db
        with db:
            db.execute("BEGIN IMMEDIATE")
            old = self._row(profile)
            if old is None:
                return False
            db.execute("DELETE FROM itch_links WHERE profile=?", (profile,))
        self._discard(old["credential"])
        return True
