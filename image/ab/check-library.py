#!/usr/bin/python3
"""Exercise a pre-account home, offline install and local link across A -> B -> A."""
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import stat
import sys
from types import SimpleNamespace

# test-persistence.sh mounts this file at /check-library.py inside each slot.
# Host tests must use their checkout even if Couchmix is installed locally.
script = Path(__file__).resolve()
root = Path("/opt/couchmix") if script == Path("/check-library.py") else script.parents[2]
sys.path.insert(0, str(root / "console"))
from library import itch_package
from library.registry import directory_record
from library.store import MissingGame, Store
from supervisor.itch_config import SCOPES
from supervisor.itch_credentials import Credentials
from supervisor.parental import ParentalControls


def check_itch(store, creating):
    # Only the disposable test volume receives this synthetic game and link.
    # Keep credentials, references and QR data out of the inventory.
    gid = "itch:1234"
    links = Credentials(store)
    controls = ParentalControls(SimpleNamespace(library=SimpleNamespace(store=store)))
    save = store.save_dir(gid) / "level"
    if creating:
        release = dict(arch="web", channel="couchmix-web", edition="full", upload_id=1,
                       build_id=42, sequence=2, sha256="f" * 64, hardware=None)
        tree = store.itch_root / "1234" / ("release-" + "a" * 24)
        tree.mkdir(parents=True)
        (tree / "couchmix.json").write_text('{"games":{"cart":{"entry":"index.html","internet":true}}}')
        (tree / "index.html").write_text("<title>Slot check</title>")
        game = directory_record(gid, tree, expected_slug="cart", target="web", tag="v1.0.0",
                                asset_id=itch_package.fingerprint(gid, release))
        with store.db:
            store.db.execute("INSERT INTO itch_projects VALUES (?,?,?)", (gid, "test/cart", "cart"))
            store._upsert(replace(game, itch_release=release))
            store.db.execute("INSERT INTO approvals(game,tag,asset_id,internet) VALUES(?,?,?,1)",
                             (gid, game.tag, game.asset_id))
        save.parent.mkdir(parents=True)
        save.write_text("4")
        links.save(store.active, expected=None, account_id=5, username="fixture", client_id="offline",
                   scopes=SCOPES, token="synthetic-credential")
    try:
        record = store.game(gid)
    except MissingGame:
        sys.exit(f"{gid} installation missing after the slot switch")
    if creating:
        store.set_internet(gid, False)
        store.itch.observed(record, {"channels": {"couchmix-web": "v1.1.0"}}, 123)
    if record["itch_release"]["build_id"] != 42 or not save.is_file() or save.read_text() != "4":
        sys.exit("itch.io installation or save did not survive the slot switch")
    if controls.approval(record) is not True or store.internet(gid):
        sys.exit("itch.io approval or internet choice did not survive the slot switch")
    check = store.db.execute("SELECT checked_at,channel,version FROM itch_checks WHERE game=?", (gid,)).fetchone()
    if not check or tuple(check) != (123, "couchmix-web", "v1.1.0"):
        sys.exit("itch.io update check did not survive the slot switch")
    link = links.get(store.active)
    if (link is None or link.account_id != 5 or link.token != "synthetic-credential"
            or stat.S_IMODE(links.path.stat().st_mode) != 0o700
            or len(list(links.path.iterdir())) != 1):
        sys.exit("itch.io credential missing or unsafe")


home = Path.home() / "couchmix"
creating = sys.argv[1:] == ["seed"]
if creating:
    meta = home / "meta"
    meta.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(meta / "library.sqlite3")) as db, db:
        db.executescript("""
            CREATE TABLE profiles(id TEXT PRIMARY KEY, name TEXT NOT NULL, avatar INTEGER NOT NULL, created REAL NOT NULL);
            INSERT INTO profiles VALUES('legacy','Original player',0,0);
            CREATE TABLE current(slot INTEGER PRIMARY KEY CHECK(slot=1), profile TEXT NOT NULL);
            INSERT INTO current VALUES(1,'legacy');
        """)
        db.execute("""CREATE TABLE history(profile TEXT, game TEXT, last_played REAL, playtime_s REAL,
                      play_count INTEGER, save_cleared_at REAL, PRIMARY KEY(profile,game))""")
        db.execute("INSERT INTO history VALUES('legacy','test-cart',12,37,2,NULL)")

store = Store(home)
try:
    if creating:
        made = store.profile_command("add_profile", {"name": "Saved player", "avatar": 1}, False)
        if "id" not in made:
            sys.exit(f"could not create test profile: {made}")
    records = [row for row in store.profiles() if row["name"] == "Saved player"]
    history = tuple(store.db.execute("SELECT profile,game,playtime_s,play_count FROM history "
                                     "WHERE game='test-cart'").fetchone())
    if len(records) != 1 or history != ("legacy", "test-cart", 37, 2):
        sys.exit("profile or migrated game history did not survive the slot switch")
    check_itch(store, creating)
    print(json.dumps([records[0]["id"], history]))
finally:
    store.close()
