"""Local administration for a laptop with full SSH access. No socket command."""
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess


def clear(home):
    # Never create a replacement database if the data partition is missing.
    path = (home / "meta" / "library.sqlite3").resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("DELETE FROM parent_pin")
        db.execute("DELETE FROM approvals")


def main():
    unit = "couchmix-supervisor.service"
    subprocess.run(["systemctl", "--user", "stop", unit], check=True)
    try:
        clear(Path.home() / "couchmix")
    finally:
        subprocess.run(["systemctl", "--user", "start", unit], check=True)
    print("Restrictions are off. Set a new PIN in Settings → Restrictions to enable them.")


if __name__ == "__main__":
    main()
