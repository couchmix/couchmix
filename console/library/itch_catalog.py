"""Public itch.io listings shared by submit, catalog CI and the console."""

import json

from runner import manifest, oars
from . import catalog, itch

URL = "https://raw.githubusercontent.com/couchmix/catalog/published/itch-v1.json"
REQUIRED = {"game_id", "project", "slug", "description", "players"}
OPTIONAL = {"hardware", "content_rating", "internet", "multi_profile"}


def approval_filename(game_id):
    itch.game_id(game_id)
    return f"{game_id}.json"


def _text(value, limit, *, multiline=False):
    if (not isinstance(value, str) or len(value) > limit or
            any(not c.isprintable() and not (multiline and c in "\n\t") for c in value)):
        raise ValueError("Expected bounded plain text in itch listing.")
    return value


def validate_approval(row):
    if not isinstance(row, dict) or not REQUIRED <= row.keys() <= REQUIRED | OPTIONAL:
        raise ValueError("Unexpected or missing itch approval fields.")
    itch.game_id(row["game_id"])
    if row["project"] != itch.project(row["project"]):
        raise ValueError("Use lowercase creator/project.")
    slug = row["slug"]
    if not isinstance(slug, str) or not manifest.SLUG.fullmatch(slug) or slug != slug.lower():
        raise ValueError("Invalid itch manifest slug.")
    _text(row["description"], 2000, multiline=True)
    if type(row["players"]) is not int or not 1 <= row["players"] <= 8:
        raise ValueError("Expected 1–8 players.")
    catalog.check_multi_profile(row)
    if "internet" in row and type(row["internet"]) is not bool:
        raise ValueError("Expected a boolean internet declaration.")
    if "hardware" in row:
        try:
            if manifest.parse_hardware(row["hardware"]) != row["hardware"]:
                raise ValueError("Unknown hardware fields.")
        except manifest.Refused as exc:
            raise ValueError(exc.detail) from exc
    oars.validate(slug, row)
    if len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode()) > manifest.MANIFEST_MAX:
        raise ValueError("Approval exceeds 64 KiB.")
    return row


def approval(game_id, project, slug, entry):
    """Copy only public declarations from a validated private game manifest."""
    return validate_approval({
        "game_id": game_id, "project": itch.project(project), "slug": slug,
        "description": entry.get("description", "").strip()[:2000],
        "players": entry.get("players", 1),
        **{key: entry[key] for key in OPTIONAL if key in entry},
    })


def validate_channels(channels):
    if not isinstance(channels, dict) or channels.keys() - itch.CHANNELS.keys():
        raise ValueError("Unexpected itch channel.")
    for label in channels.values():
        itch.version(label)
    if not any(itch.CHANNELS[name][1] == "full" for name in channels):
        raise ValueError("Expected a published full Couchmix channel with a version.")
    return channels


def listing(row):
    """Discard unknown snapshot extensions before exposing data to consumers."""
    if not isinstance(row, dict):
        raise ValueError("Invalid itch catalog entry.")
    filtered = {key: row[key] for key in REQUIRED | OPTIONAL if key in row}
    if "hardware" in filtered:
        try:
            filtered["hardware"] = manifest.parse_hardware(filtered["hardware"])
        except manifest.Refused as exc:
            raise ValueError(exc.detail) from exc
    game = validate_approval(filtered)
    title = _text(row.get("title"), 256)
    if not title.strip():
        raise ValueError("Invalid itch game title.")
    game.update(title=title, channels=validate_channels(row.get("channels")))
    if "cover_url" in row:
        game["cover_url"] = itch.cover_url(row["cover_url"])
    return game


def read_snapshot(raw, now):
    if isinstance(raw, str):
        raw = raw.encode("utf8")
    if not isinstance(raw, bytes) or len(raw) > catalog.MAX_BYTES:
        raise ValueError("Expected up to 2 MiB of itch catalog data.")
    root = catalog.load_json(raw.decode("utf8"))
    if not isinstance(root, dict) or type(root.get("version")) is not int or root["version"] != 1:
        raise ValueError("Unsupported itch catalog version.")
    stamp = root.get("generated_at")
    if not catalog.numeric_id(stamp) or stamp > now:
        raise ValueError("Invalid itch catalog generation time.")
    if not isinstance(root.get("itch"), list):
        raise ValueError("Missing itch listings.")
    games = {}
    projects = set()
    for item in root["itch"]:
        game = listing(item)
        gid = itch.game_id(game["game_id"])
        if gid in games or game["project"] in projects:
            raise ValueError("Duplicate itch game or project.")
        projects.add(game["project"])
        games[gid] = game
    return stamp, games
