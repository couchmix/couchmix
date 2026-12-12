"""Public itch.io contracts for the CLI, publisher and console. No player credentials."""

import re
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .catalog import load_json, numeric_id
from .registry import SLUG

API = "https://api.itch.io"
ARCHS = ("arm64", "amd64", "web")
CHANNELS = {
    "couchmix-" + ("web" if arch == "web" else "linux-" + arch) + suffix: (arch, edition)
    for arch in ARCHS for suffix, edition in (("", "full"), ("-demo", "demo"))
}
MAX_ASSET = (2 << 30) - 1
PROJECT = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?/[a-z0-9_-]{1,128}", re.ASCII | re.I)
DESCRIPTOR = "couchmix-release.json"


def project(value):
    if not isinstance(value, str) or not PROJECT.fullmatch(value):
        raise ValueError("Enter an itch.io project as itch:creator/game.")
    return value.lower()


def project_url(value):
    creator, name = project(value).split("/")
    return f"https://{creator}.itch.io/{name}"


def game_id(value):
    if not numeric_id(value):
        raise ValueError("Invalid itch.io game ID.")
    return f"itch:{value}"


def channel(arch, edition="full"):
    for name, target in CHANNELS.items():
        if target == (arch, edition):
            return name
    raise ValueError("Invalid itch.io release target or edition.")


def version(value):
    # The CLI strips the slug before pushing. Dashes denote prereleases.
    if (not isinstance(value, str) or not value.startswith("v") or not 2 <= len(value) <= 128
            or not value.isprintable() or any(c.isspace() or c in "-/~^:?*[\\" for c in value)
            or ".." in value or "@{" in value or value.endswith((".", ".lock"))):
        raise ValueError("Use a stable itch.io version such as v1.0.0.")
    return value


def archive_name(slug, arch):
    if not isinstance(slug, str) or not SLUG.fullmatch(slug) or slug != slug.lower() or arch not in ARCHS:
        raise ValueError("Invalid Couchmix archive name.")
    return f"{slug}-{'web' if arch == 'web' else 'linux-' + arch}.tar.gz"


def validate_descriptor(data):
    fields = {"format", "game_id", "slug", "edition", "arch", "version", "archive", "size", "sha256"}
    if (not isinstance(data, dict) or data.keys() != fields or type(data["format"]) is not int
            or data["format"] != 1 or not numeric_id(data["game_id"])
            or not numeric_id(data["size"]) or data["size"] > MAX_ASSET
            or not isinstance(data["sha256"], str) or not re.fullmatch("[0-9a-f]{64}", data["sha256"])
            or data["archive"] != archive_name(data["slug"], data["arch"])):
        raise ValueError("Invalid Couchmix release descriptor.")
    version(data["version"])
    channel(data["arch"], data["edition"])
    return data


def cover_url(value):
    if (isinstance(value, str) and len(value) <= 2048 and re.fullmatch(r"https://img\.itch\.zone/[!-~]+", value)
            and not any(c in value for c in "\\?#") and urlsplit(value).hostname == "img.itch.zone"):
        return value
    raise ValueError("Invalid itch.io cover URL.")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Missing(ValueError):
    """A public project or channel does not exist."""


class Limited(OSError):
    """Stop the batch rather than delist projects on a shared rate limit."""


class Source:
    """Read public project metadata and version hints. Never follow project redirects."""

    def __init__(self):
        self.open = build_opener(NoRedirect()).open

    def read(self, url):
        request = Request(url, headers={"User-Agent": "Couchmix", "Accept": "application/json"})
        try:
            with self.open(request, timeout=10) as response:
                data = response.read((256 << 10) + 1)
        except HTTPError as exc:
            exc.close()
            if exc.code in (404, 410):
                raise Missing("itch.io project or channel not found.") from None
            if exc.code in (301, 302, 303, 307, 308):
                raise Missing("The itch.io address changed. Check the project URL.") from None
            if exc.code == 429:
                raise Limited("itch.io asked us to wait.") from None
            raise OSError("itch.io is unavailable. Try again later.") from None
        except (OSError, HTTPException):
            raise OSError("Cannot reach itch.io. Check your connection.") from None
        if len(data) > 256 << 10:
            raise ValueError("Oversized itch.io response.")
        result = load_json(data.decode("utf-8"))
        if not isinstance(result, dict) or result.get("errors") or result.get("error"):
            raise ValueError("Unexpected itch.io response.")
        return result

    def resolve(self, address):
        name = project(address)
        url = project_url(name)
        data = self.read(url + "/data.json")
        title, links = data.get("title"), data.get("links")
        if isinstance(links, dict) and isinstance(links.get("self"), str) and links["self"] != url:
            raise Missing("The itch.io address changed.")
        if (not numeric_id(data.get("id")) or not isinstance(links, dict) or links.get("self") != url
                or not isinstance(title, str) or not title.strip() or not title.isprintable() or len(title) > 256):
            raise ValueError("Cannot verify this itch.io project's identity.")
        result = {"project": name, "game_id": data["id"], "title": title}
        if data.get("cover_image"):
            try:
                result["cover_url"] = cover_url(data["cover_image"])
            except ValueError:
                pass
        # A suggested donation is never a minimum price.
        price = data.get("price")
        if isinstance(price, str) and re.fullmatch(
                r"(?:[$€£¥]|[A-Z]{3} )[0-9]{1,8}(?:[.,][0-9]{2})?", price):
            result["price"] = price
        return result

    def latest(self, game_id, channel):
        if not numeric_id(game_id) or channel not in CHANNELS:
            raise ValueError("Invalid itch.io version request.")
        params = urlencode({"game_id": game_id, "channel_name": channel})
        try:
            data = self.read(f"{API}/wharf/latest?{params}")
        except Missing:
            return None
        if not data:
            return None
        if "latest" not in data:
            raise ValueError("Unexpected itch.io version response.")
        label = data["latest"]
        if label is None or label == "":
            return None
        if not isinstance(label, str):
            raise ValueError("Invalid itch.io version type.")
        try:
            return version(label)
        except ValueError:
            # Unversioned or prerelease channels don't hide a stable sibling.
            return None

    def channels(self, game_id, archs=ARCHS):
        return {name: label for name, (arch, _) in CHANNELS.items()
                if arch in archs and (label := self.latest(game_id, name)) is not None}
