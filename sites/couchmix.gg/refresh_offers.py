"""Refresh tracked retailer prices and stock into sites/couchmix.gg/offers.json."""

import argparse
import html as html_lib
import json
import math
import re
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

SOURCE = Path(__file__).resolve().parent
CATALOG = SOURCE / "devices.toml"
OFFERS = SOURCE / "offers.json"

USER_AGENT = "Mozilla/5.0 (compatible; CouchmixCatalogBot/1.0; +https://github.com/couchmix/couchmix)"
DEFAULT_FX_RATES = {
    "CAD": 1.43,
    "CNY": 6.68,
    "EUR": 0.92,
    "GBP": 0.77,
    "HKD": 7.83,
    "USD": 1.0,
    "VND": 26030.0,
}
FX_URL = "https://api.frankfurter.dev/v2/rates?base=USD&quotes=" + ",".join(
    code for code in DEFAULT_FX_RATES if code != "USD"
)

JSON_LD_RE = re.compile(
    r'<script\b[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.S | re.I,
)
META_TAG_RE = re.compile(r"<meta\b[^>]*>", re.I)
ATTR_RE = re.compile(r'([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')')


def offer_key(item_type, item_slug, retailer, variant=""):
    return f"{item_type}:{item_slug}|{retailer}|{variant}"


def iter_retailer_entries(retailers):
    """Normalize a TOML retailers table into ordered entry dicts."""
    entries = []
    for store, spec in retailers.items():
        if isinstance(spec, str):
            entries.append({
                "retailer": store,
                "url": spec,
                "variant": "",
                "variant_id": None,
                "tracked": False,
            })
        elif isinstance(spec, dict):
            entries.append(_normalize_offer_entry(store, spec))
        elif isinstance(spec, list):
            for item in spec:
                if not isinstance(item, dict):
                    raise ValueError(f"Expected offer table for {store!r}, got {type(item).__name__}")
                entries.append(_normalize_offer_entry(store, item))
        else:
            raise ValueError(f"Unsupported retailer entry for {store!r}: {type(spec).__name__}")
    return entries


def _normalize_offer_entry(store, entry):
    url = entry["url"].strip()
    variant = entry.get("variant", "").strip()
    variant_id = entry.get("variant_id")
    if variant_id is not None:
        variant_id = str(variant_id).strip()
    elif "variant=" in url:
        qs = parse_qs(urlparse(url).query)
        if qs.get("variant"):
            variant_id = qs["variant"][0].strip()
    tracked = bool(entry.get("track", True))
    return {
        "retailer": store,
        "url": url,
        "variant": variant,
        "variant_id": variant_id,
        "tracked": tracked,
    }


def load_offers(path=OFFERS):
    if not path.exists():
        return {"schema_version": 1, "updated_at": None, "fx_usd": {"date": None, "rates": dict(DEFAULT_FX_RATES)}, "offers": {}}
    with path.open("r", encoding="utf-8") as source:
        data = json.load(source)
    data.setdefault("offers", {})
    data.setdefault("fx_usd", {"date": None, "rates": dict(DEFAULT_FX_RATES)})
    return data


def normalize_availability(raw):
    if raw is None:
        return "unknown"
    if isinstance(raw, bool):
        return "in_stock" if raw else "out_of_stock"
    text = str(raw).strip().lower()
    if not text:
        return "unknown"
    token = text.rsplit("/", 1)[-1].replace("_", "").replace("-", "").replace(" ", "")
    if token in ("instock", "onlineonly", "instoreonly", "available"):
        return "in_stock"
    if token in ("limitedavailability", "limited"):
        return "limited"
    if token in ("preorder", "presale", "backorder"):
        return "backorder"
    if token in ("outofstock", "soldout", "discontinued", "unavailable"):
        return "out_of_stock"
    return "unknown"


def _parse_float(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    cleaned = re.sub(r"[^\d.,]", "", str(value).strip())
    if not cleaned:
        return None
    if "," in cleaned and "." not in cleaned and len(cleaned.rsplit(",", 1)[1]) <= 2:
        cleaned = cleaned.replace(",", ".")
    else:
        cleaned = cleaned.replace(",", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


def _norm_token(text):
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def _is_product_type(node):
    t = node.get("@type")
    types = t if isinstance(t, list) else [t]
    return any(x in ("Product", "ProductGroup", "IndividualProduct") for x in types)


def _iter_json_ld_nodes(obj):
    if isinstance(obj, list):
        for item in obj:
            yield from _iter_json_ld_nodes(item)
    elif isinstance(obj, dict):
        yield obj
        if "@graph" in obj:
            yield from _iter_json_ld_nodes(obj["@graph"])
        if "hasVariant" in obj:
            yield from _iter_json_ld_nodes(obj["hasVariant"])


def _extract_offer_fields(offer, parent_name="", parent_sku=""):
    if not isinstance(offer, dict):
        return None
    price = _parse_float(offer.get("price"))
    if price is None:
        price = _parse_float(offer.get("lowPrice"))
    if price is None and isinstance(offer.get("priceSpecification"), dict):
        price = _parse_float(offer["priceSpecification"].get("price"))
    currency = offer.get("priceCurrency")
    if not currency and isinstance(offer.get("priceSpecification"), dict):
        currency = offer["priceSpecification"].get("priceCurrency")
    if price is None or price <= 0 or not currency:
        return None
    return {
        "price": round(price, 2),
        "currency": str(currency).strip().upper(),
        "availability": normalize_availability(offer.get("availability")),
        "url": str(offer.get("url") or ""),
        "sku": str(offer.get("sku") or parent_sku or ""),
        "name": str(offer.get("name") or parent_name or ""),
    }


def _collect_json_ld_offers(html_text):
    collected = []
    for raw in JSON_LD_RE.findall(html_text):
        raw = raw.strip()
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue
        for node in _iter_json_ld_nodes(payload):
            if not _is_product_type(node):
                continue
            offers = node.get("offers")
            if isinstance(offers, dict):
                offers = [offers]
            if not isinstance(offers, list):
                continue
            parent_name = str(node.get("name") or "")
            parent_sku = str(node.get("sku") or "")
            for offer in offers:
                if isinstance(offer, dict) and isinstance(offer.get("offers"), list):
                    for nested in offer["offers"]:
                        parsed = _extract_offer_fields(nested, parent_name, parent_sku)
                        if parsed:
                            collected.append(parsed)
                else:
                    parsed = _extract_offer_fields(offer, parent_name, parent_sku)
                    if parsed:
                        collected.append(parsed)
    return collected


def extract_meta_tags(html_text):
    meta = {}
    for tag in META_TAG_RE.findall(html_text):
        attrs = {k.lower(): html_lib.unescape(v1 or v2) for k, v1, v2 in ATTR_RE.findall(tag)}
        key = (attrs.get("property") or attrs.get("name") or "").strip().lower()
        val = attrs.get("content")
        if key and val is not None and key not in meta:
            meta[key] = val.strip()
    return meta


def extract_currency_from_html(html_text):
    meta = extract_meta_tags(html_text)
    for key in ("product:price:currency", "og:price:currency"):
        if meta.get(key) and re.fullmatch(r"[A-Z]{3}", meta[key].upper()):
            return meta[key].upper()
    match = re.search(r'"priceCurrency"\s*:\s*"([A-Z]{3})"', html_text)
    if match:
        return match.group(1)
    match = re.search(r'Shopify\.currency\s*=\s*\{[^}]*"active"\s*:\s*"([A-Z]{3})"', html_text)
    if match:
        return match.group(1)
    return None


def extract_offer_from_html(html_text, variant_id=None, variant=None):
    """Extract a price/currency/availability offer from JSON-LD or OpenGraph meta tags."""
    offers = _collect_json_ld_offers(html_text)
    if offers:
        if variant_id:
            for item in offers:
                if f"variant={variant_id}" in item["url"] or item["sku"] == variant_id:
                    return {
                        "price": item["price"],
                        "currency": item["currency"],
                        "availability": item["availability"],
                        "source": "json-ld",
                    }
            # Multi-variant product where JSON-LD did not expose the exact requested variant ID:
            # return None so caller can query Shopify .js for the exact variant.
            if len(offers) > 1:
                return None
        elif len(offers) > 1 and variant:
            target = _norm_token(variant)
            for item in offers:
                if target and (target in _norm_token(item["name"]) or target in _norm_token(item["url"])):
                    return {
                        "price": item["price"],
                        "currency": item["currency"],
                        "availability": item["availability"],
                        "source": "json-ld",
                    }
        if len(offers) == 1 and not variant_id:
            item = offers[0]
            return {
                "price": item["price"],
                "currency": item["currency"],
                "availability": item["availability"],
                "source": "json-ld",
            }
        # Single offer on a product page whose URL carries a single default Shopify variant_id
        if len(offers) == 1 and variant_id and (not offers[0]["url"] or f"variant={variant_id}" in offers[0]["url"]):
            item = offers[0]
            return {
                "price": item["price"],
                "currency": item["currency"],
                "availability": item["availability"],
                "source": "json-ld",
            }

    if not variant_id:
        meta = extract_meta_tags(html_text)
        raw_price = meta.get("product:price:amount") or meta.get("og:price:amount")
        raw_curr = meta.get("product:price:currency") or meta.get("og:price:currency")
        price = _parse_float(raw_price)
        if price is not None and price > 0 and raw_curr:
            avail = meta.get("product:availability") or meta.get("og:availability")
            return {
                "price": round(price, 2),
                "currency": raw_curr.strip().upper(),
                "availability": normalize_availability(avail),
                "source": "opengraph",
            }
    return None


def extract_offer_from_shopify(js_data, variant_id=None, variant=None, currency=None):
    """Extract a specific variant offer from Shopify /products/<handle>.js JSON."""
    variants = js_data.get("variants")
    if not isinstance(variants, list) or not variants or not currency:
        return None
    chosen = None
    if variant_id:
        for item in variants:
            if str(item.get("id")) == str(variant_id):
                chosen = item
                break
    elif variant:
        target = _norm_token(variant)
        for item in variants:
            if _norm_token(item.get("title")) == target:
                chosen = item
                break
        if chosen is None:
            for item in variants:
                if target and target in _norm_token(item.get("title")):
                    chosen = item
                    break
    elif len(variants) == 1:
        chosen = variants[0]

    if chosen is None:
        return None
    raw_cents = chosen.get("price")
    if not isinstance(raw_cents, (int, float)) or raw_cents <= 0:
        return None
    return {
        "price": round(raw_cents / 100.0, 2),
        "currency": currency.strip().upper(),
        "availability": normalize_availability(chosen.get("available")),
        "source": "shopify",
    }


def convert_to_usd(price, currency, rates):
    code = currency.strip().upper()
    if code == "USD":
        return round(price, 2)
    rate = rates.get(code)
    if not rate or rate <= 0:
        return None
    return round(price / rate, 2)


def _http_get(url, timeout=15):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(750_000).decode("utf-8", "replace")


def fetch_fx_rates(previous_fx, timeout=10):
    try:
        quotes = json.loads(_http_get(FX_URL, timeout=timeout))
        rates = {"USD": 1.0}
        dates = []
        for quote in quotes:
            rate = float(quote["rate"])
            if quote["base"] == "USD" and math.isfinite(rate) and rate > 0:
                rates[quote["quote"]] = rate
                dates.append(quote["date"])
        if not DEFAULT_FX_RATES.keys() <= rates.keys():
            raise ValueError("Incomplete USD exchange rates")
        return {"date": min(dates), "rates": dict(sorted(rates.items()))}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"FX refresh failed ({exc}); keeping previous rates", file=sys.stderr, flush=True)
    fallback = dict(DEFAULT_FX_RATES)
    if isinstance(previous_fx, dict) and isinstance(previous_fx.get("rates"), dict):
        fallback.update(previous_fx["rates"])
    return {
        "date": previous_fx.get("date") if isinstance(previous_fx, dict) else None,
        "rates": dict(sorted(fallback.items())),
    }


def _shopify_js_url(url):
    parsed = urlparse(url)
    if "/products/" not in parsed.path:
        return None
    if parsed.netloc in ("www.nintendo.com", "www.sandisk.com", "www.logitech.com"):
        return None
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path.rstrip('/')}.js"


class _HostPacer:
    def __init__(self, delay=0.4):
        self.delay = delay
        self._last = {}
        self._html_cache = {}
        self._shopify_cache = {}

    def _pace(self, url):
        host = urlparse(url).netloc.lower()
        now = time.monotonic()
        wait = self.delay - (now - self._last.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)
        self._last[host] = time.monotonic()

    def get_html(self, url, timeout=15):
        base_url = url.split("#", 1)[0]
        if base_url not in self._html_cache:
            self._pace(base_url)
            self._html_cache[base_url] = _http_get(base_url, timeout=timeout)
        return self._html_cache[base_url]

    def get_shopify(self, url, timeout=15):
        js_url = _shopify_js_url(url)
        if not js_url:
            return None
        if js_url not in self._shopify_cache:
            self._pace(js_url)
            body = _http_get(js_url, timeout=timeout)
            self._shopify_cache[js_url] = json.loads(body) if body.lstrip().startswith("{") else None
        return self._shopify_cache[js_url]


def fetch_amazon_us_offer(asin, pacer, timeout):
    """Starry Hope reports the new-item price in US cents and its UTC observation time."""
    data = json.loads(pacer.get_html(f"https://www.starryhope.com/api/prices/{asin}", timeout=timeout))
    if not isinstance(data, dict) or data.get("asin") != asin:
        return None
    cents = data.get("pn")
    if type(cents) is not int or cents <= 0 or not isinstance(data.get("u"), str):
        return None
    checked = datetime.strptime(data["u"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    return {
        "price": cents / 100,
        "currency": "USD",
        "availability": "unknown",
        "source": "starry-hope",
        "checked_at": checked.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def fetch_offer(entry, pacer, timeout=15):
    """Fetch a single tracked retailer entry using structured data only."""
    url = entry["url"]
    variant_id = entry["variant_id"]
    variant = entry["variant"]

    amazon = re.fullmatch(r"https://www\.amazon\.com/dp/([A-Z0-9]{10})/?", url)
    if amazon:
        return fetch_amazon_us_offer(amazon.group(1), pacer, timeout)

    html_text = pacer.get_html(url, timeout=timeout)
    parsed = extract_offer_from_html(html_text, variant_id=variant_id, variant=variant)
    if parsed is not None:
        return parsed

    js_url = _shopify_js_url(url)
    if js_url:
        currency = extract_currency_from_html(html_text)
        js_data = pacer.get_shopify(url, timeout=timeout)
        if js_data:
            parsed = extract_offer_from_shopify(
                js_data, variant_id=variant_id, variant=variant, currency=currency
            )
            if parsed is not None:
                return parsed
    return None


def collect_tracked_entries():
    with CATALOG.open("rb") as source:
        devices = tomllib.load(source)

    tracked = []
    for slug, device in devices.items():
        if "shop" not in device:
            continue
        for entry in iter_retailer_entries(device["shop"].get("retailers", {})):
            if entry["tracked"]:
                tracked.append({"item_type": "device", "item_slug": slug, **entry})

    return tracked


def write_offers_atomic(payload, path=OFFERS):
    serialized = json.dumps(payload, indent=2, sort_keys=False, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as temp:
        temp.write(serialized)
    staged = Path(temp.name)
    staged.chmod(0o644)
    staged.replace(path)


def refresh(dry_run=False, only=None, timeout=15, delay=0.4):
    previous = load_offers(OFFERS)
    prev_offers = previous.get("offers", {})
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    tracked = collect_tracked_entries()
    valid_keys = {
        offer_key(e["item_type"], e["item_slug"], e["retailer"], e["variant"])
        for e in tracked
    }
    fx = fetch_fx_rates(previous.get("fx_usd"), timeout=timeout)
    rates = fx["rates"]
    pacer = _HostPacer(delay=delay)

    updated_offers = {}
    refreshed_count = 0
    kept_count = 0
    failed_count = 0

    for entry in tracked:
        key = offer_key(entry["item_type"], entry["item_slug"], entry["retailer"], entry["variant"])
        if only and entry["item_slug"] != only:
            if key in prev_offers:
                updated_offers[key] = prev_offers[key]
            continue

        try:
            result = fetch_offer(entry, pacer, timeout=timeout)
        except (OSError, ValueError, urllib.error.URLError) as exc:
            result = None
            reason = str(exc)
        else:
            reason = "no matching structured offer found"

        if result is not None:
            price_usd = convert_to_usd(result["price"], result["currency"], rates)
            updated_offers[key] = {
                "item_type": entry["item_type"],
                "item_slug": entry["item_slug"],
                "retailer": entry["retailer"],
                "variant": entry["variant"],
                "url": entry["url"],
                "price": result["price"],
                "currency": result["currency"],
                "price_usd": price_usd,
                "availability": result["availability"],
                "source": result["source"],
                "checked_at": result.get("checked_at", now_iso),
            }
            refreshed_count += 1
            print(
                f"OK   {key}: {result['price']} {result['currency']} "
                f"(~${price_usd} USD) [{result['availability']}] via {result['source']}",
                flush=True,
            )
        elif key in prev_offers:
            # Preserve the previous successful offer with its original checked_at timestamp.
            preserved = dict(prev_offers[key])
            preserved["url"] = entry["url"]
            if preserved.get("price") is not None and preserved.get("currency"):
                recomputed = convert_to_usd(preserved["price"], preserved["currency"], rates)
                if recomputed is not None:
                    preserved["price_usd"] = recomputed
            updated_offers[key] = preserved
            kept_count += 1
            print(f"KEEP {key}: {reason} (kept {preserved.get('checked_at')})", file=sys.stderr, flush=True)
        else:
            failed_count += 1
            print(f"MISS {key}: {reason}", file=sys.stderr, flush=True)

    # Keep only keys still present in the catalog, sorted for clean git diffs.
    ordered_offers = {k: updated_offers[k] for k in sorted(updated_offers) if k in valid_keys}
    payload = {
        "schema_version": 1,
        "updated_at": now_iso if refreshed_count > 0 else previous.get("updated_at"),
        "fx_usd": fx,
        "offers": ordered_offers,
    }

    print(
        f"Summary: {refreshed_count} refreshed, {kept_count} kept previous, {failed_count} unavailable",
        flush=True,
    )
    if not dry_run:
        write_offers_atomic(payload, OFFERS)
    return refreshed_count, kept_count, failed_count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="fetch and report without writing offers.json")
    parser.add_argument("--only", help="refresh only a single device slug")
    parser.add_argument("--timeout", type=int, default=15, help="HTTP timeout in seconds")
    parser.add_argument("--delay", type=float, default=0.4, help="minimum delay between requests per host")
    parser.add_argument("--strict", action="store_true", help="exit non-zero if any tracked offer fails")
    args = parser.parse_args()
    refreshed, kept, failed = refresh(
        dry_run=args.dry_run, only=args.only, timeout=args.timeout, delay=args.delay
    )
    if args.strict and (kept or failed):
        return 1
    if refreshed == 0 and kept == 0 and failed > 0:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
