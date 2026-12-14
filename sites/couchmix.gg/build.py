"""Render the Couchmix website, or serve it locally and rebuild on edits."""

import argparse
import hashlib
import json
import os
import re
import runpy
import sys
import tempfile
import tomllib
from datetime import datetime
from functools import cache, partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined, TemplateError
from markupsafe import Markup
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexer import inherit
from pygments.lexers.shell import BashLexer, PowerShellLexer
from pygments.token import Name

SOURCE = Path(__file__).resolve().parent
if str(SOURCE) not in sys.path:
    sys.path.insert(0, str(SOURCE))

from content import History, PageContent, render_feeds, stable_version
from refresh_offers import DEFAULT_FX_RATES, OFFERS, iter_retailer_entries, load_offers, offer_key
from seo import build_structured_data, render_llms_txt, render_sitemap

PUBLIC = SOURCE / "public"
REPORT_CONFIG = SOURCE.parents[1] / "console/reporter/config.py"
CONCEPTS = SOURCE / "concepts"
DIST = SOURCE / "dist"
TEMPLATES = SOURCE / "templates"
CATALOG = SOURCE / "devices.toml"
SHOP = SOURCE / "shop.toml"
SHOP_ROUTE = "devices/shop/"
TYPE_ICONS = {
    "Single-board computer": "single-board-computer.svg",
    "PC": "pc.svg",
    "Mini PC": "mini-pc.svg",
    "Handheld": "handheld.svg",
}
CURRENCY_SYMBOLS = {
    "CAD": "CA$",
    "CNY": "¥",
    "EUR": "€",
    "GBP": "£",
    "HKD": "HK$",
    "USD": "$",
}
AVAILABILITY_LABELS = {
    "in_stock": "In stock",
    "limited": "Limited",
    "backorder": "Backorder",
    "out_of_stock": "Out of stock",
}
DEFAULT_SITE_URL = "https://couchmix.gg/"
DEVELOPER_URL = "https://developer.couchmix.gg/"
DISCORD_INVITE_URL = "https://discord.gg/yQrHM7BPfd"


def normalize_site_url(site_url):
    cleaned = site_url.strip()
    if not cleaned:
        raise ValueError("Site URL must not be empty")
    return cleaned.rstrip("/") + "/"


def format_price(amount, currency):
    symbol = CURRENCY_SYMBOLS.get(currency, f"{currency} ")
    rounded = round(float(amount), 2)
    if rounded == int(rounded):
        return f"{symbol}{int(rounded)}"
    return f"{symbol}{rounded:.2f}"


def format_checked_date(iso_timestamp):
    if not iso_timestamp:
        return ""
    try:
        dt = datetime.fromisoformat(iso_timestamp.replace("Z", "+00:00"))
        return f"{dt.strftime('%b')} {dt.day}, {dt.year}"
    except ValueError:
        return ""


class CommandBashLexer(BashLexer):
    # BashLexer treats external commands and their switches as plain text.
    tokens = {"data": [
        (r"^[a-zA-Z_][\w.-]*(?=\s|$)", Name.Function),
        (r"(?<!\S)--?[a-zA-Z][\w-]*(?=[=\s]|$)", Name.Attribute),
        inherit,
    ]}


COMMAND_LEXERS = {"bash": CommandBashLexer(), "powershell": PowerShellLexer()}
COMMAND_FORMATTER = HtmlFormatter(nowrap=True)


def highlight_command(source, language):
    html = highlight(source, COMMAND_LEXERS[language], COMMAND_FORMATTER)
    return Markup(html.removesuffix("\n"))


def load_devices():
    with CATALOG.open("rb") as source:
        devices = tomllib.load(source)
    for slug, device in devices.items():
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
            raise ValueError(f"Invalid device slug: {slug!r}")
        device["slug"] = slug
        device.setdefault("full_name", device["name"])
        device.setdefault("specs", {})
        if "guide" in device:
            device["guide_slug"] = slug
        if "guide_slug" in device and "guide" not in devices.get(device["guide_slug"], {}):
            raise ValueError(f"Unknown setup guide for {slug}: {device['guide_slug']}")
        if "shop" in device:
            guide = devices[device["guide_slug"]]["guide"]
            device["shop"].setdefault("photo", guide["photo"])
            device["shop"]["difficulty"] = guide["difficulty"][0]
    return list(devices.values())


def resolve_retailer_offers(item_type, item_slug, retailers, offers_map):
    resolved = []
    for entry in iter_retailer_entries(retailers):
        offer = None
        if entry["tracked"]:
            raw = offers_map.get(offer_key(item_type, item_slug, entry["retailer"], entry["variant"]))
            if raw and raw.get("price") is not None and raw.get("currency"):
                availability = raw.get("availability", "unknown")
                offer = {
                    "price": raw["price"],
                    "currency": raw["currency"],
                    "price_label": format_price(raw["price"], raw["currency"]),
                    "price_usd": raw.get("price_usd"),
                    "availability": availability,
                    "availability_label": AVAILABILITY_LABELS.get(availability, ""),
                    "source": raw.get("source"),
                    "checked_at": raw.get("checked_at", ""),
                    "checked_label": format_checked_date(raw.get("checked_at")),
                }
        resolved.append({
            "retailer": entry["retailer"],
            "url": entry["url"],
            "variant": entry["variant"],
            "tracked": entry["tracked"],
            "offer": offer,
        })
    return resolved


def compute_effective_price_usd(resolved_offers, fallback_usd, primary_variant=None):
    priced = [
        item["offer"]
        for item in resolved_offers
        if item["offer"] and item["offer"].get("price_usd") is not None
    ]
    if primary_variant:
        matching = [
            item["offer"]
            for item in resolved_offers
            if item["variant"] == primary_variant
            and item["offer"]
            and item["offer"].get("price_usd") is not None
        ]
        if matching:
            priced = matching
    if not priced:
        return int(round(fallback_usd))
    available = [offer for offer in priced if offer.get("availability") != "out_of_stock"]
    pool = available or priced
    return max(1, int(round(min(offer["price_usd"] for offer in pool))))


def prepare_chart(devices, offers_map):
    """Prepare the initial GPU view and the inputs for client-side metric switching."""
    chart = sorted(devices, key=lambda d: d["specs"]["gpu"]["value"], reverse=True)
    maximum = max((d["specs"]["gpu"]["value"] for d in chart), default=1) or 1
    for device in chart:
        specs = device["specs"]
        comparison = device["comparison"]
        price_metric = dict(specs["price"])
        ref = comparison.get("reference_offer")
        if ref:
            key = offer_key("device", device["slug"], ref["retailer"], ref.get("variant", ""))
            live = offers_map.get(key)
            if live and live.get("price_usd"):
                usd = int(round(live["price_usd"]))
                price_metric = {"value": usd, "label": f"~${usd}"}
        comparison["price"] = price_metric

        metrics = {
            "gpu": specs["gpu"],
            "cpu": specs["cpu"],
            "ram": specs["ram"],
            "bw": specs["bw"],
            "price": price_metric,
        }
        attributes = {}
        for key, metric in metrics.items():
            attributes[f"data-{key}"] = metric["value"]
            if "base" in metric:
                attributes[f"data-{key}-base"] = metric["base"]
            attributes[f"data-{key}-label"] = metric["label"]
        comparison["attributes"] = attributes
        comparison["has_range"] = any(key.endswith("-base") for key in attributes)
        gpu = specs["gpu"]
        width = max(3.4 if "base" in gpu else 1.8, 100 * gpu["value"] / maximum)
        comparison["gpu_width"] = round(width, 1)
        comparison["base_width"] = (
            round(min(width - 1.4, max(1.8, 100 * gpu["base"] / maximum)), 1)
            if "base" in gpu else 0
        )
    return chart


def prepare_shop_devices(listings, offers_map):
    for slug, device in listings.items():
        shop_cfg = device["shop"]
        resolved = resolve_retailer_offers("device", slug, shop_cfg.get("retailers", {}), offers_map)
        shop_cfg["resolved_retailers"] = resolved
        shop_cfg["effective_price_usd"] = compute_effective_price_usd(
            resolved,
            shop_cfg["price_usd"],
            primary_variant=shop_cfg.get("primary_variant"),
        )


def render_pages(site_url=DEFAULT_SITE_URL):
    site_url = normalize_site_url(site_url)
    env = Environment(
        loader=FileSystemLoader(TEMPLATES),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )

    @cache
    def asset(path):
        digest = hashlib.sha256((PUBLIC / path).read_bytes()).hexdigest()[:8]
        return f"{path}?v={digest}"

    env.globals["asset"] = asset
    env.globals["developer_url"] = DEVELOPER_URL
    env.filters["highlight_command"] = highlight_command
    offers_data = load_offers(OFFERS)
    offers_map = offers_data.get("offers", {})
    offers_updated_label = format_checked_date(offers_data.get("updated_at"))

    devices = load_devices()
    guides = [d for d in devices if "guide" in d]
    chart = prepare_chart([d for d in devices if "comparison" in d], offers_map)
    specs = sorted(chart, key=lambda d: (
        d["comparison"]["group"] == "console", d["specs"]["gpu"]["value"]
    ))
    pages = {}
    sitemap_entries = []
    history = History()
    version = stable_version()
    tested = {}
    markdown = []

    def redirect(old_route, new_route):
        root = "../" * len(Path(old_route).parts)
        external = new_route.startswith("https://")
        pages[DIST / old_route / "index.html"] = env.get_template("redirect.html.j2").render(
            target=new_route if external else root + new_route,
            canonical_url=new_route if external else site_url + new_route,
        )

    def render(path, template, page, skip_id, skip_label, sitemap_images=(), **context):
        rel = Path(path)
        depth = len(rel.parts) - 1
        root = "../" * depth
        route = "" if depth == 0 else rel.parent.as_posix() + "/"
        canonical_url = site_url + route
        dates = history.dates(page, template, offers_data.get("updated_at"))
        sitemap_entries.append((canonical_url, sitemap_images, dates["dateModified"]))
        tmpl = env.get_template(template)
        render_ctx = dict(
            root=root, page=page,
            skip_id=skip_id, skip_label=skip_label,
            site_url=site_url, canonical_url=canonical_url,
            og_type="article" if page in ("guide", "first-setup") else "website",
            home_url=root if depth else "#",
            devices_url=root + "devices/",
            guides_url=root + "devices/guides/",
            shop_url=root + SHOP_ROUTE,
            brand_label="Couchmix home" if depth else "Couchmix",
            **context,
        )
        extracted = PageContent(tmpl.render(json_ld="", **render_ctx), canonical_url)
        json_ld = build_structured_data(
            page=page,
            extracted=extracted,
            dates=dates,
            version=version,
            accessories=context.get("accessories", ()),
            site_url=site_url,
            canonical_url=canonical_url,
            developer_url=DEVELOPER_URL,
            discord_invite_url=DISCORD_INVITE_URL,
            guides=context.get("guides"),
            listings=context.get("listings"),
            device=context.get("device"),
        )
        pages[DIST / path] = tmpl.render(json_ld=json_ld, **render_ctx)
        mirror = extracted.markdown()
        pages[DIST / route / "index.md"] = mirror
        markdown.append(mirror)
        if page == "guide":
            tested[context["device"]["slug"]] = extracted.tested
        if route.startswith("devices/") and page != "device":
            redirect("hardware/" + route.removeprefix("devices/"), route)

    render("index.html", "home.html.j2", "home", "features", "features",
           sitemap_images=(
               "assets/og-card.png",
               "assets/hero-console.svg",
               "assets/setup-accessories.svg",
               "assets/controllers.webp",
               "assets/creator-support.svg",
           ),
           guides=guides, chart_devices=chart, spec_devices=specs)
    render("devices/index.html", "devices.html.j2", "devices", "devices", "device options",
           sitemap_images=("assets/hardware-clay.webp", "assets/shop-device-box.webp"),
           guides=guides)
    render("devices/guides/index.html", "directory.html.j2", "directory", "guides", "device guides",
           sitemap_images=("assets/hardware-clay.webp",),
           guides=guides, type_icons=TYPE_ICONS)
    render("first-time-setup/index.html", "first-time-setup.html.j2", "first-setup", "setup", "first-time setup",
           sitemap_images=(
               "assets/pairing-switch-pro.webp",
               "assets/pairing-xbox-wireless.webp",
               "assets/pairing-dualsense.webp",
           ))
    render("privacy/index.html", "privacy.html.j2", "privacy", "privacy", "privacy statement")
    render("terms/index.html", "terms.html.j2", "terms", "terms", "terms")
    render("faq/index.html", "faq.html.j2", "faq", "faq", "frequently asked questions")
    render("compare/index.html", "compare.html.j2", "compare", "compare", "console comparison",
           sitemap_images=("assets/developer-laptop.webp",))
    redirect("developers/", DEVELOPER_URL + "docs/")
    # Inline the mark so the browser never waits for a logo download before redirecting.
    pages[DIST / "discord/index.html"] = env.get_template("discord.html.j2").render(
        invite_url=DISCORD_INVITE_URL,
        logo=Markup((PUBLIC / "assets/favicon.svg").read_text(encoding="utf-8")),
    )
    listings = {device["slug"]: device for device in devices if "shop" in device}
    with SHOP.open("rb") as source:
        shop = tomllib.load(source)
    prepare_shop_devices(listings, offers_map)
    render(SHOP_ROUTE + "index.html", "shop.html.j2", "shop", "shop", "devices",
           sitemap_images=(
               "assets/shop-device-box.webp",
               *(f"assets/{device['shop']['photo']['file']}" for device in listings.values()),
           ),
           listings=listings, type_icons=TYPE_ICONS, countries=shop["countries"], stores=shop["stores"],
           rates=DEFAULT_FX_RATES | offers_data["fx_usd"]["rates"],
           accessories=shop["accessories"], offers_updated_label=offers_updated_label)
    redirect("shop/", SHOP_ROUTE)
    for device in guides:
        slug = device["slug"]
        render(f"devices/{slug}/index.html", f"guides/{slug}.html.j2", "guide",
               "guide", "setup guide",
               sitemap_images=(f"assets/{device['guide']['photo']['file']}",),
               device=device)

    for slug, device in listings.items():
        if device["guide_slug"] == "x86-64" and "guide" not in device:
            render(f"devices/{slug}/index.html", "device.html.j2", "device", "device", "device details",
                   sitemap_images=(f"assets/{device['shop']['photo']['file']}",), device=device)

    guide_dates = [history.latest(f"templates/guides/{d['slug']}.html.j2") for d in guides]
    catalog_updated = max(history.latest("devices.toml"), history.latest("shop.toml"),
                          offers_data.get("updated_at") or "")
    updated = {"offers": catalog_updated, "devices": max([catalog_updated, *guide_dates])}
    for name, content in render_feeds(site_url, devices, shop, offers_data, tested, updated):
        pages[DIST / name] = content
    pages[DIST / "llms-full.txt"] = "\n---\n\n".join(markdown)
    pages[DIST / "sitemap.xml"] = render_sitemap(sitemap_entries, site_url)
    pages[DIST / "llms.txt"] = render_llms_txt(
        site_url=site_url,
        developer_url=DEVELOPER_URL,
        guides=guides,
        listings=listings,
        chart=chart,
        accessories=shop["accessories"],
    )
    pages[DIST / "robots.txt"] = (
        # Search crawlers must see the noindex directive on the problem report page.
        "User-agent: Googlebot\n"
        "User-agent: bingbot\n"
        "Allow: /\n\n"
        "User-agent: OAI-SearchBot\n"
        "User-agent: ChatGPT-User\n"
        "User-agent: GPTBot\n"
        "User-agent: PerplexityBot\n"
        "User-agent: Perplexity-User\n"
        "User-agent: Claude-SearchBot\n"
        "User-agent: Claude-User\n"
        "User-agent: ClaudeBot\n"
        "User-agent: Google-Extended\n"
        "User-agent: Applebot-Extended\n"
        "User-agent: *\n"
        "Disallow: /report/\n"
        "Allow: /\n\n"
        f"Sitemap: {site_url}sitemap.xml\n"
    )
    return pages


def static_files(preview):
    for path in PUBLIC.rglob("*"):
        if path.is_file():
            yield path, DIST / path.relative_to(PUBLIC)
    if preview:
        for path in CONCEPTS.rglob("*"):
            if path.is_file():
                yield path, DIST / path.relative_to(SOURCE)


def report_client():
    """Use one validated DSN for the browser endpoint and its CSP permission."""
    config = runpy.run_path(str(REPORT_CONFIG))
    dsn = os.environ.get("COUCHMIX_SENTRY_WEB_DSN", config["WEB_DSN"])
    endpoint, origin = "", "'none'"
    if dsn:
        host, project, key = config["parse_dsn"](dsn)
        origin = f"https://{host}"
        endpoint = f"{origin}/api/{project}/envelope/?sentry_key={key}&sentry_version=7"
    return f"export const ENVELOPE_URL = {json.dumps(endpoint)};\n", origin


def build(check=False, site_url=DEFAULT_SITE_URL, preview=False):
    # Read all inputs first so a failed render leaves the preview usable.
    files = {path: (text.encode(), 0o644) for path, text in render_pages(site_url).items()}
    report, origin = report_client()
    files[DIST / "report/config.js"] = (report.encode(), 0o644)
    for source, path in static_files(preview):
        if path in files:
            raise ValueError(f"Static file overlaps a generated page: {source}")
        content = source.read_bytes()
        if path == DIST / "report/index.html":
            content = content.replace(b"connect-src 'none'", f"connect-src {origin}".encode())
        files[path] = (content, 0o755 if source.stat().st_mode & 0o111 else 0o644)

    changed = []
    for path, (content, mode) in files.items():
        if path.is_file() and path.read_bytes() == content and (path.stat().st_mode & 0o111) == (mode & 0o111):
            continue
        changed.append(path)
        if not check:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
                temp.write(content)
            staged = Path(temp.name)
            staged.chmod(mode)
            staged.replace(path)

    # Visit children first so a production build also drops empty preview directories.
    for path in sorted(DIST.rglob("*"), reverse=True):
        if path.is_dir() and not path.is_symlink():
            if not check and not any(path.iterdir()):
                path.rmdir()
        elif path not in files:
            changed.append(path)
            if not check:
                path.unlink()
    if changed:
        details = ", ".join(str(p.relative_to(DIST)) for p in changed) if check else f"{len(changed)} files"
        print("Out of date:" if check else "Updated:", details, flush=True)
    return not (check and changed)


def inputs():
    paths = [CATALOG, SHOP, REPORT_CONFIG, *TEMPLATES.rglob("*.j2")]
    paths.extend(source for source, _ in static_files(preview=True))
    if OFFERS.exists():
        paths.append(OFFERS)
    return {path: path.stat().st_mtime_ns for path in paths}


class PreviewServer(ThreadingHTTPServer):
    def service_actions(self):
        try:
            current = inputs()
            if current != self.last_inputs:
                build(site_url=self.site_url, preview=True)
                self.last_inputs = current
                self.last_error = None
        except (OSError, KeyError, ValueError, TemplateError) as exc:
            if self.last_error != str(exc):
                print(f"Build failed: {exc}", file=sys.stderr, flush=True)
                self.last_error = str(exc)


class PreviewHandler(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="check dist for missing, stale, or extra files")
    mode.add_argument("--serve", action="store_true", help="watch, rebuild and serve the site")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", default=8080, type=int)
    parser.add_argument("--site-url", default=DEFAULT_SITE_URL,
                        help="canonical base URL for meta tags, sitemap.xml and robots.txt")
    args = parser.parse_args()
    snapshot = inputs() if args.serve else None
    if not build(args.check, site_url=args.site_url, preview=args.serve):
        return 1
    if args.serve:
        handler = partial(PreviewHandler, directory=DIST)
        with PreviewServer((args.bind, args.port), handler) as server:
            server.last_inputs = snapshot
            server.last_error = None
            server.site_url = args.site_url
            print(f"Previewing http://{args.bind}:{server.server_port}/", flush=True)
            server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
