"""Validate public itch.io approvals or generate the anonymous itch-v1 snapshot."""

import argparse
from http.client import HTTPException
import json
from pathlib import Path
import time

from library import catalog, itch, itch_catalog
from runner import manifest
from publish import report


def approvals(directory):
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Missing or unsafe itch approvals directory")
    rows = {}
    projects = set()
    for path in sorted(directory.iterdir()):
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o111:
            raise ValueError("Only regular non-executable files are allowed in itch/")
        if path.name == ".gitkeep" and path.stat().st_size == 0:
            continue
        if path.stat().st_size > manifest.MANIFEST_MAX:
            raise ValueError("Approval exceeds 64 KiB")
        row = itch_catalog.validate_approval(catalog.load_json(path.read_text(encoding="utf8")))
        number = row["game_id"]
        if (path.name != itch_catalog.approval_filename(number) or number in rows
                or row["project"] in projects):
            raise ValueError(f"Incorrect filename or duplicate approval for {number}")
        projects.add(row["project"])
        rows[number] = row
    return rows


def inspect(source, row):
    public = source.resolve(row["project"])
    if (not itch.numeric_id(public["game_id"]) or public["game_id"] != row["game_id"]
            or public["project"] != row["project"]):
        raise itch.Missing("Project address or numeric game ID has changed")
    channels = source.channels(row["game_id"])
    if not any(itch.CHANNELS.get(name, (None, None))[1] == "full" for name in channels):
        raise itch.Missing("No published full Couchmix channel with a version")
    result = {**row, "title": public["title"], "channels": channels}
    if "cover_url" in public:
        result["cover_url"] = public["cover_url"]
    return itch_catalog.listing(result)


def review_changes(source, rows, base):
    for number in sorted(rows.keys() | base.keys()):
        row, before = rows.get(number), base.get(number)
        if row == before:
            continue
        report("Change", game_id=number, before=before, after=row)
        if row is not None:
            game = inspect(source, row)
            report("Verify creator control, attribution, commercial rights and any port or fork",
                   game_id=number, project=itch.project_url(row["project"]), title=game["title"],
                   channels=game["channels"], cover=game.get("cover_url"))


def build(source, rows, *, clock=time.time):
    games = []
    uncertain = 0
    for number, row in sorted(rows.items()):
        try:
            games.append(inspect(source, row))
        except itch.Missing as exc:
            report("Excluded", game_id=number, reason=str(exc))
        except itch.Limited:
            raise ValueError("itch.io rate limited publication. Keeping the previous publication.") from None
        except (ValueError, OSError, HTTPException) as exc:
            # Never carry a previously checked row forward under a new timestamp.
            report("Could not verify", game_id=number, reason=str(exc))
            uncertain += 1
    if uncertain and uncertain >= len(games):
        raise ValueError("Cannot verify itch.io metadata. Keeping the previous publication.")
    now = int(clock())
    document = {"version": 1, "generated_at": now, "itch": games}
    raw = (json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode()
    itch_catalog.read_snapshot(raw, now)
    report("Generated", approved=len(rows), published=len(games))
    return raw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Directory of reviewed itch.io approvals")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--review-against", type=Path, help="Compare with base itch/ and check changes live")
    mode.add_argument("--output", type=Path, help="Generate a snapshot here instead of validating offline")
    args = parser.parse_args()
    rows = approvals(args.directory)
    if args.review_against:
        review_changes(itch.Source(), rows, approvals(args.review_against))
    elif args.output:
        args.output.write_bytes(build(itch.Source(), rows))
    else:
        report("Valid approvals", projects=len(rows))


if __name__ == "__main__":
    main()
