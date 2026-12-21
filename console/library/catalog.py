"""Shared, network-free catalog contract for the publisher, console and developer kit."""

import ipaddress
import json
import re
from urllib.parse import urlsplit

from runner import manifest
from .registry import github_id, repository

URL = "https://raw.githubusercontent.com/couchmix/catalog/published/catalog-v1.json"
MAX_BYTES = 2 << 20
SUPPORT_TTL = 7 * 86400
SHA = re.compile("[0-9a-f]{40}")
GITHUB_FUNDING = re.compile(
    r"https://github\.com/(?:sponsors/)?((?!.*--)[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?)/?",
    re.ASCII | re.IGNORECASE,
)
CATALOG_QUERY = """
query CatalogRepo($owner: String!, $repo: String!) {
  repository(owner: $owner, name: $repo) {
    nameWithOwner fullDatabaseId visibility isArchived isFork
    defaultBranchRef { name target { oid } }
    fundingLinks { platform url }
    owner {
      ... on User { databaseId }
      ... on Organization { databaseId }
    }
  }
}
"""


def _require(valid, reason):
    if not valid:
        raise ValueError(reason)


def _unique(pairs):
    values = dict(pairs)
    _require(len(values) == len(pairs), "Duplicate JSON field.")
    return values


def _invalid_number(value):
    raise ValueError("Invalid JSON number.")


def load_json(raw):
    try:
        return json.loads(raw, object_pairs_hook=_unique, parse_constant=_invalid_number)
    except RecursionError:
        raise ValueError("Nested JSON exceeds the depth limit.") from None


def numeric_id(value):
    return type(value) is int and 0 < value < 2**63


def repo_identity(node):
    number = node.get("fullDatabaseId")
    if isinstance(number, str) and re.fullmatch("[0-9]{1,19}", number):
        number = int(number)
    owner = node.get("owner")
    owner_id = owner.get("databaseId") if isinstance(owner, dict) else None
    _require(numeric_id(number) and numeric_id(owner_id), "GitHub did not return numeric IDs.")
    return {"repo_id": number, "owner_id": owner_id}


def approval_filename(repo):
    return repository(repo).replace("/", "--") + ".json"


def _validate_repo(row):
    _require(isinstance(row, dict), "Invalid repository entry.")
    repo = repository(row.get("repo"))
    _require(row["repo"] == repo, "Use a lowercase owner/repo.")
    _require(numeric_id(row.get("repo_id")) and numeric_id(row.get("owner_id")), "Invalid GitHub IDs.")
    games = row.get("games")
    _require(isinstance(games, dict) and 1 <= len(games) <= manifest.MAX_GAMES, "Expected 1–64 games.")
    for slug, game in games.items():
        github_id(repo, slug)
        _require(slug == slug.lower() and isinstance(game, dict), "Invalid catalog game.")
        _require("support" not in game or game["support"] is True, "Omit support or use true.")


def validate_approval(data):
    """Human-reviewed source is strict. No defaults, inherited flags or URLs."""
    _validate_repo(data)
    _require(data.keys() == {"repo", "repo_id", "owner_id", "games"}, "Unexpected approval fields.")
    for slug, game in data["games"].items():
        _require(game.keys() <= {"support"}, f"Unexpected approval fields for {slug}.")
    return data


def funding_host(url):
    """Return the full initial host for the TV. Never resolve or visit it."""
    _require(isinstance(url, str) and len(url.encode("utf8")) <= 458, "QR links must fit in 458 bytes.")
    _require(url.isprintable() and not any(c.isspace() or c == "\\" for c in url)
             and not re.search(r"%(?![a-fA-F0-9]{2})", url), "Malformed funding URL.")
    parts = urlsplit(url)
    host = parts.hostname
    _require(parts.scheme == "https" and host and parts.username is None and "%" not in parts.netloc,
             "Expected an HTTPS link without credentials.")
    # urlsplit accepts text after a closing bracket, and raw, unbracketed IPv6.
    port = parts.port
    _require(port is None or port > 0, "Invalid funding port.")
    authority = parts.netloc
    if ":" in host:
        ipaddress.IPv6Address(host)
        _require(re.fullmatch(r"\[[a-fA-F0-9:.]+\](?::[0-9]+)?", authority), "Invalid IPv6 authority.")
        host = f"[{host}]"
    else:
        # Phone browsers and Python's built-in IDNA codec can map the same
        # Unicode host to different domains. Require the explicit ASCII form.
        _require(re.fullmatch(r"[a-zA-Z0-9.-]+(?::[0-9]+)?", authority)
                 and len(host.removesuffix(".")) <= 253 and
                 all(re.fullmatch("[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                     for label in host.removesuffix(".").split(".")), "Invalid funding hostname.")
        if re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]*)", host.removesuffix(".").split(".")[-1]):
            ipaddress.IPv4Address(host)
    return host if port in (None, 443) else f"{host}:{port}"


def _valid_link(link):
    if not isinstance(link, dict):
        return None
    platform, url = link.get("platform"), link.get("url")
    if not isinstance(platform, str) or not platform.isprintable() or not 1 <= len(platform) <= 64:
        return None
    try:
        funding_host(url)
    except ValueError:
        return None
    return {"platform": platform, "url": url}


def github_sponsors_url(url):
    """Turn an explicit GitHub beneficiary into the page a player can use."""
    match = GITHUB_FUNDING.fullmatch(url)
    _require(match and match[1].lower() != "sponsors", "Expected a GitHub beneficiary.")
    return f"https://github.com/sponsors/{match[1]}"


def funding_for(node):
    """Choose only destinations GitHub reports for this repository."""
    links = node.get("fundingLinks")
    if not isinstance(links, list):
        return None
    order = ("POLAR", "KO_FI", "BUY_ME_A_COFFEE", "CUSTOM", "PATREON", "OPEN_COLLECTIVE", "LIBERAPAY", "GITHUB")
    candidates = []
    for entry in links:
        link = _valid_link(entry)
        if not link:
            continue
        platform, url = link["platform"], link["url"]
        if platform == "GITHUB":
            try:
                url = github_sponsors_url(url)
            except ValueError:
                continue
        rank = order.index(platform if platform in order else "CUSTOM")
        candidates.append((rank, url, platform))
    if not candidates:
        return None
    _, url, platform = min(candidates)
    return {"platform": platform, "url": url}


def metadata(slug, entry):
    """The complete allowlist of fields copied from a developer's manifest."""
    return _game({"title": entry.get("title", "").strip()[:256] or slug,
                  "description": entry.get("description", "").strip()[:2000],
                  "players": entry.get("players", 1), "path": entry.get("path", "."),
                  **({"multi_profile": entry["multi_profile"]} if "multi_profile" in entry else {}),
                  **({"hardware": entry["hardware"]} if "hardware" in entry else {})})


def check_multi_profile(entry):
    if "multi_profile" in entry:
        _require(type(entry["multi_profile"]) is bool, "Expected a boolean multi_profile declaration.")
        _require(not entry["multi_profile"] or entry["players"] >= 2, "multi_profile requires at least 2 players.")


def _game(entry):
    out = {}
    for key, limit in (("title", 256), ("description", 2000), ("path", 4096)):
        value = entry.get(key)
        _require(isinstance(value, str) and len(value) <= limit and "\0" not in value,
                 f"Invalid catalog {key}.")
        value.encode("utf8")
        out[key] = value
    _require(out["title"].strip(), "Invalid catalog title.")
    _require(out["path"] == "." or manifest.path_inside(out["path"]), "Invalid catalog path.")
    players = entry.get("players")
    _require(type(players) is int and 1 <= players <= 8, "Invalid player count.")
    out["players"] = players
    if "multi_profile" in entry:
        check_multi_profile(entry)
        out["multi_profile"] = entry["multi_profile"]
    if "hardware" in entry:
        try:
            parsed = manifest.parse_hardware(entry["hardware"])
        except manifest.Refused as exc:
            raise ValueError(exc.detail) from exc
        out["hardware"] = parsed
    if entry.get("support") is True:
        out["support"] = True
    return out


def read_snapshot(raw, now):
    """Read a v1 snapshot, dropping unknown optional fields and invalid funding."""
    if isinstance(raw, str):
        raw = raw.encode("utf8")
    _require(isinstance(raw, bytes) and len(raw) <= MAX_BYTES, "Expected up to 2 MiB of catalog data.")
    root = load_json(raw)
    _require(isinstance(root, dict) and type(root.get("version")) is int and root["version"] == 1,
             "Unsupported catalog version.")
    stamp = root.get("generated_at")
    _require(numeric_id(stamp) and stamp <= now, "Invalid catalog generation time.")
    _require(isinstance(root.get("repos"), list), "Invalid catalog repository list.")
    repos = {}
    ids = set()
    reply_size = 0
    for row in root["repos"]:
        _validate_repo(row)
        name = row["repo"]
        _require(name not in repos and row["repo_id"] not in ids, "Duplicate catalog repository.")
        ids.add(row["repo_id"])
        _require(isinstance(row.get("ref"), str) and SHA.fullmatch(row["ref"]), "Invalid catalog commit.")
        games = {slug: _game(entry) for slug, entry in row["games"].items()}
        # Reserve room for tile fields, repeated repository names and the socket envelope.
        reply_size += sum(640 + 2 * len(name) + len(slug) + len(json.dumps(game)) +
                          len(json.dumps(game["title"])) for slug, game in games.items())
        _require(reply_size < (8 << 20) - 4096, "Catalog exceeds the search reply limit.")
        repos[name] = {"repo_id": row["repo_id"], "owner_id": row["owner_id"], "ref": row["ref"],
                       "games": games, "funding": _valid_link(row.get("funding"))}
    return stamp, repos
