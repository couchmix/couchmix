"""Structured data (JSON-LD), image sitemap, and llms.txt generators for couchmix.gg."""

from html.parser import HTMLParser
import json
import re
from xml.sax.saxutils import escape as xml_escape

GITHUB_URL = "https://github.com/couchmix/couchmix"
LICENSE_URL = f"{GITHUB_URL}/blob/main/LICENSE"
RELEASES_URL = f"{GITHUB_URL}/releases/latest"

SCHEMA_AVAILABILITY = {
    "in_stock": "https://schema.org/InStock",
    "limited": "https://schema.org/LimitedAvailability",
    "backorder": "https://schema.org/BackOrder",
    "out_of_stock": "https://schema.org/OutOfStock",
}

KNOWN_FLASHING_TOOLS = (
    "Couchmix CLI",
    "Raspberry Pi Imager",
    "balenaEtcher",
    "Rufus",
    "fastboot",
)

NATIVE_ENGINES = (
    "Godot", "Unity", "Unreal", "GameMaker", "PICO-8",
    "Ren’Py", "LÖVE", "MonoGame", "Defold", "Bevy",
)
WEB_ENGINES = (
    "Phaser", "Three.js", "PixiJS", "GDevelop", "Babylon.js", "PlayCanvas",
)


def _clean_text(parts):
    text = " ".join("".join(parts).split())
    text = re.sub(r"\s+([.,;:!?)])(?=\s|$)", r"\1", text)
    text = re.sub(r"([(])\s+", r"\1", text)
    return text.strip()


def _strip_step_number(heading):
    return re.sub(r"^\d+\.\s*", "", heading).strip()


def parse_iso_duration(text):
    """Convert a human duration like '15–20 minutes' into ISO 8601 ('PT20M')."""
    if not text:
        return None
    numbers = [int(n) for n in re.findall(r"\d+", text)]
    if not numbers:
        return None
    minutes = max(numbers)
    if re.search(r"\bhour", text, re.IGNORECASE):
        return f"PT{minutes}H"
    return f"PT{minutes}M"


def parse_cost_range(text):
    """Convert a USD range like '$95–$130' into a Schema.org MonetaryAmount."""
    if not text or "$" not in text:
        return None
    numbers = [int(n) for n in re.findall(r"\$(\d+)", text)]
    if not numbers:
        return None
    if len(numbers) == 1:
        return {"@type": "MonetaryAmount", "currency": "USD", "value": numbers[0]}
    return {
        "@type": "MonetaryAmount",
        "currency": "USD",
        "minValue": min(numbers),
        "maxValue": max(numbers),
    }


def serialize_json_ld(graph):
    """Serialize a Schema.org @graph safely for embedding in a <script> tag."""
    payload = {"@context": "https://schema.org", "@graph": graph}
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


def _canonical_asset_url(site_url, asset_path):
    clean = asset_path.split("?", 1)[0].split("#", 1)[0]
    while clean.startswith("../"):
        clean = clean[3:]
    clean = clean.lstrip("/")
    return site_url + clean


class PageContentExtractor(HTMLParser):
    """Extract visible title, description, supplies, steps, and FAQs from rendered HTML."""

    def __init__(self, site_url):
        super().__init__()
        self.site_url = site_url
        self.title = ""
        self.description = ""
        self.supplies = []
        self.setup_steps = []
        self.setup_text = []
        self.faqs = []

        self._in_head = False
        self._in_title = False
        self._section_stack = []
        self._skip_depth = 0

        # Supply extraction (<dl class="manual-parts"> -> .part-name)
        self._in_parts_dl = False
        self._in_part_name = False
        self._part_name_buf = []

        # Step extraction (guides: <h3> inside #setup; first-time-setup: <section><h2> inside .manual-body)
        self._in_manual_body = False
        self._manual_body_depth = 0
        self._current_step = None
        self._in_step_heading = False
        self._step_heading_buf = []

        # FAQ extraction (<details><summary>...</summary>...</details>)
        self._details_depth = 0
        self._active_faq = None
        self._in_faq_summary = False
        self._in_figcaption = False

    def _current_section(self):
        return self._section_stack[-1][0] if self._section_stack else None

    def _is_skipped_tag(self, tag, attrs_dict):
        classes = set(attrs_dict.get("class", "").split())
        if tag in ("button", "svg", "script", "style", "noscript"):
            return True
        if "sr-only" in classes or "code-block__head" in classes or "manual-tabs" in classes:
            return True
        if tag == "a" and "manual-next" in classes:
            return True
        return False

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        classes = set(d.get("class", "").split())

        if tag == "head":
            self._in_head = True
        elif tag == "title" and self._in_head:
            self._in_title = True
        elif tag == "meta" and self._in_head and d.get("name") == "description":
            self.description = d.get("content", "")

        if tag == "div" and "manual-body" in classes and not self._in_manual_body:
            self._in_manual_body = True
            self._manual_body_depth = 1
        elif self._in_manual_body:
            if tag not in ("img", "br", "hr", "input", "meta", "link", "source"):
                self._manual_body_depth += 1

        if tag == "section":
            sec_id = d.get("id", "")
            self._section_stack.append([sec_id, 1])
            # On first-time-setup, each top-level section in .manual-body is a numbered step.
            if self._in_manual_body and sec_id and sec_id not in ("accessories", "setup", "troubleshooting", "tested"):
                self._current_step = {"id": sec_id, "name": "", "parts": [], "images": [], "mode": "section"}
        elif self._section_stack:
            if tag not in ("img", "br", "hr", "input", "meta", "link", "source"):
                self._section_stack[-1][1] += 1

        if self._skip_depth > 0:
            if tag not in ("img", "br", "hr", "input", "meta", "link", "source"):
                self._skip_depth += 1
            return

        if self._is_skipped_tag(tag, d):
            if tag not in ("img", "br", "hr", "input", "meta", "link", "source"):
                self._skip_depth = 1
            return

        sec = self._current_section()

        if sec == "accessories":
            if tag == "dl" and "manual-parts" in classes:
                self._in_parts_dl = True
            elif self._in_parts_dl and tag == "span" and "part-name" in classes:
                self._in_part_name = True
                self._part_name_buf = []

        if sec == "setup":
            if tag == "h3":
                if self._current_step and self._current_step["mode"] == "h3":
                    self._flush_step()
                self._current_step = {"id": d.get("id", ""), "name": "", "parts": [], "images": [], "mode": "h3"}
                self._in_step_heading = True
                self._step_heading_buf = []
                return

        if self._current_step and self._current_step["mode"] == "section":
            if tag == "h2" and not self._current_step["name"]:
                self._in_step_heading = True
                self._step_heading_buf = []
                return
            if tag == "img" and d.get("src"):
                self._current_step["images"].append({
                    "url": _canonical_asset_url(self.site_url, d["src"]),
                    "width": int(d["width"]) if d.get("width", "").isdigit() else None,
                    "height": int(d["height"]) if d.get("height", "").isdigit() else None,
                    "caption": d.get("alt", ""),
                })

        if tag == "figcaption":
            self._in_figcaption = True

        if tag == "details" and sec in ("troubleshooting", "accessories"):
            self._details_depth += 1
            if self._details_depth == 1:
                self._active_faq = {"section": sec, "question": [], "answer": []}
        elif self._active_faq is not None and self._details_depth == 1 and tag == "summary":
            self._in_faq_summary = True
        elif tag in ("p", "li", "figcaption", "pre", "dt", "dd", "h4", "div", "summary", "br"):
            # Separate adjacent block elements cleanly without splitting inline tokens.
            if self._current_step is not None and not self._in_step_heading:
                self._current_step["parts"].append(" ")
            if self._active_faq is not None and not self._in_faq_summary:
                self._active_faq["answer"].append(" ")

    def handle_endtag(self, tag):
        if tag == "head":
            self._in_head = False
        elif tag == "title":
            self._in_title = False

        if self._skip_depth > 0:
            self._skip_depth -= 1
        else:
            if self._in_part_name and tag == "span":
                name = _clean_text(self._part_name_buf)
                if name:
                    self.supplies.append(name)
                self._in_part_name = False
            if self._in_parts_dl and tag == "dl":
                self._in_parts_dl = False

            if self._in_step_heading and tag in ("h2", "h3"):
                self._current_step["name"] = _strip_step_number(_clean_text(self._step_heading_buf))
                self._in_step_heading = False

            if tag == "strong" and self._in_figcaption and self._current_step is not None:
                self._current_step["parts"].append(" ")
            elif tag == "figcaption":
                self._in_figcaption = False
            elif tag in ("p", "li", "pre", "h4", "summary", "div", "dt", "dd"):
                if self._current_step is not None and not self._in_step_heading:
                    self._current_step["parts"].append(" ")
                if self._active_faq is not None and not self._in_faq_summary:
                    self._active_faq["answer"].append(" ")

            if self._active_faq is not None:
                if tag == "summary" and self._in_faq_summary:
                    self._in_faq_summary = False
                elif tag == "details":
                    self._details_depth -= 1
                    if self._details_depth == 0:
                        q = _clean_text(self._active_faq["question"])
                        a = _clean_text(self._active_faq["answer"])
                        if q and a and (self._active_faq["section"] == "troubleshooting" or q.endswith("?")):
                            self.faqs.append((q, a))
                        self._active_faq = None

        if self._section_stack:
            self._section_stack[-1][1] -= 1
            if self._section_stack[-1][1] == 0:
                sec_id, _ = self._section_stack.pop()
                if self._current_step and (
                    (self._current_step["mode"] == "h3" and sec_id == "setup")
                    or (self._current_step["mode"] == "section" and self._current_step["id"] == sec_id)
                ):
                    self._flush_step()

        if self._in_manual_body:
            self._manual_body_depth -= 1
            if self._manual_body_depth == 0:
                self._in_manual_body = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        if self._skip_depth > 0:
            return
        if self._in_part_name:
            self._part_name_buf.append(data)
        if self._current_section() == "setup":
            self.setup_text.append(data)
        if self._in_step_heading:
            self._step_heading_buf.append(data)
        elif self._current_step is not None:
            self._current_step["parts"].append(data)
        if self._active_faq is not None:
            if self._in_faq_summary:
                self._active_faq["question"].append(data)
            else:
                self._active_faq["answer"].append(data)

    def _flush_step(self):
        step = self._current_step
        self._current_step = None
        if not step or not step["name"]:
            return
        text = _clean_text(step["parts"])
        if text:
            self.setup_steps.append({
                "id": step["id"],
                "name": step["name"],
                "text": text,
                "images": step["images"],
            })


def _organization_node(site_url, developer_url, discord_invite_url):
    return {
        "@type": "Organization",
        "@id": f"{site_url}#organization",
        "name": "Couchmix",
        "legalName": "Weldloop LLC",
        "url": site_url,
        "logo": {
            "@type": "ImageObject",
            "@id": f"{site_url}#logo",
            "url": f"{site_url}assets/apple-touch-icon.png",
            "contentUrl": f"{site_url}assets/apple-touch-icon.png",
            "width": 180,
            "height": 180,
            "caption": "Couchmix",
        },
        "sameAs": [
            GITHUB_URL,
            developer_url,
            discord_invite_url,
        ],
    }


def _website_node(site_url):
    return {
        "@type": "WebSite",
        "@id": f"{site_url}#website",
        "url": site_url,
        "name": "Couchmix",
        "alternateName": "couchmix.gg",
        "description": "A modern, open-source Linux game console for players and builders.",
        "inLanguage": "en",
        "publisher": {"@id": f"{site_url}#organization"},
    }


def _breadcrumb_node(canonical_url, crumbs):
    return {
        "@type": "BreadcrumbList",
        "@id": f"{canonical_url}#breadcrumb",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": idx,
                "name": name,
                "item": url,
            }
            for idx, (name, url) in enumerate(crumbs, start=1)
        ],
    }


def _image_object(site_url, filename, width=None, height=None, caption=None):
    node = {
        "@type": "ImageObject",
        "url": f"{site_url}assets/{filename}",
        "contentUrl": f"{site_url}assets/{filename}",
    }
    if width:
        node["width"] = width
    if height:
        node["height"] = height
    if caption:
        node["caption"] = caption
    return node


def _build_product_node(site_url, shop_canonical_url, slug, device):
    shop = device["shop"]
    specs = device.get("specs", {})
    photo = shop["photo"]
    product_url = f"{shop_canonical_url}?device={slug}"

    desc_parts = [f"{device['type']} ({device['arch']}) for {device['tier']}."]
    if shop.get("configuration"):
        desc_parts.append(f"Tested configuration: {shop['configuration']}.")
    if specs.get("processor"):
        desc_parts.append(f"CPU: {specs['processor']}.")
    if isinstance(specs.get("gpu"), dict) and specs["gpu"].get("label"):
        desc_parts.append(f"GPU: {specs['gpu']['label']}.")

    properties = [
        {"@type": "PropertyValue", "name": "Best for", "value": device["tier"]},
        {"@type": "PropertyValue", "name": "Architecture", "value": device["arch"]},
        {"@type": "PropertyValue", "name": "Setup difficulty", "value": shop["difficulty"]["level"]},
    ]
    if specs.get("processor"):
        properties.append({"@type": "PropertyValue", "name": "CPU", "value": specs["processor"]})
    if isinstance(specs.get("gpu"), dict) and specs["gpu"].get("label"):
        properties.append({"@type": "PropertyValue", "name": "GPU", "value": specs["gpu"]["label"]})
    if isinstance(specs.get("ram"), dict) and specs["ram"].get("label"):
        properties.append({"@type": "PropertyValue", "name": "Memory", "value": specs["ram"]["label"]})
    if isinstance(specs.get("bw"), dict) and specs["bw"].get("label"):
        properties.append({"@type": "PropertyValue", "name": "Bandwidth", "value": specs["bw"]["label"]})
    if shop.get("configuration"):
        properties.append({"@type": "PropertyValue", "name": "Tested configuration", "value": shop["configuration"]})

    resolved = shop.get("resolved_retailers", [])
    offer_objs = []
    usd_prices = []
    for item in resolved:
        raw = item.get("offer")
        if not raw or raw.get("price") is None or not raw.get("currency"):
            continue
        offer = {
            "@type": "Offer",
            "url": item["url"],
            "price": round(float(raw["price"]), 2),
            "priceCurrency": raw["currency"],
            "itemCondition": "https://schema.org/NewCondition",
            "seller": {"@type": "Organization", "name": item["retailer"]},
        }
        if item.get("variant") and item["variant"] != "Standard":
            offer["name"] = item["variant"]
        avail = SCHEMA_AVAILABILITY.get(raw.get("availability"))
        if avail:
            offer["availability"] = avail
        offer_objs.append(offer)
        if raw.get("price_usd") is not None:
            usd_prices.append(round(float(raw["price_usd"]), 2))

    if len(offer_objs) > 1 and usd_prices:
        offers = {
            "@type": "AggregateOffer",
            "priceCurrency": "USD",
            "lowPrice": min(usd_prices),
            "highPrice": max(usd_prices),
            "offerCount": len(offer_objs),
            "offers": offer_objs,
        }
    elif len(offer_objs) == 1:
        offers = offer_objs[0]
    else:
        first_url = resolved[0]["url"] if resolved else product_url
        offers = {
            "@type": "Offer",
            "url": first_url,
            "price": shop["effective_price_usd"],
            "priceCurrency": "USD",
            "itemCondition": "https://schema.org/NewCondition",
        }

    product = {
        "@type": "Product",
        "@id": f"{shop_canonical_url}#product-{slug}",
        "name": shop.get("title", device["full_name"]),
        "url": product_url,
        "image": f"{site_url}assets/{photo['file']}",
        "description": " ".join(desc_parts),
        "category": device["type"],
        "additionalProperty": properties,
        "offers": offers,
    }
    if device.get("brand"):
        product["brand"] = {"@type": "Brand", "name": device["brand"]}
    return product


def build_structured_data(
    *,
    page,
    html,
    site_url,
    canonical_url,
    developer_url,
    discord_invite_url,
    guides=None,
    listings=None,
    device=None,
):
    """Build a complete Schema.org JSON-LD string tailored to each marketing page."""
    extracted = PageContentExtractor(site_url)
    extracted.feed(html)
    title = _clean_text([extracted.title])
    description = extracted.description.strip()

    org = _organization_node(site_url, developer_url, discord_invite_url)
    website = _website_node(site_url)
    og_image = _image_object(
        site_url,
        "og-card.png",
        width=1200,
        height=630,
        caption="Couchmix — A modern, open console for players and builders.",
    )
    graph = [org, website]

    if page == "home":
        software = {
            "@type": "SoftwareApplication",
            "@id": f"{site_url}#software",
            "name": "Couchmix",
            "alternateName": "Couchmix Launcher",
            "applicationCategory": "GameApplication",
            "operatingSystem": "Debian Linux (x86-64, ARM64)",
            "processorRequirements": "x86-64 (AMD or Intel), ARM64 (Raspberry Pi 5, RK3588S, RK3588S2, Snapdragon 8 Gen 2)",
            "description": description,
            "url": site_url,
            "downloadUrl": RELEASES_URL,
            "installUrl": f"{site_url}devices/guides/",
            "softwareHelp": f"{developer_url}docs/",
            "license": LICENSE_URL,
            "isAccessibleForFree": True,
            "offers": {
                "@type": "Offer",
                "price": "0",
                "priceCurrency": "USD",
                "availability": "https://schema.org/InStock",
                "url": f"{site_url}devices/guides/",
            },
            "image": f"{site_url}assets/og-card.png",
            "screenshot": f"{site_url}assets/og-card.png",
            "featureList": [
                "Set up in minutes on Raspberry Pi 5, Radxa ROCK 5C, Orange Pi 5B, AYN Odin 2 Portal, or x86-64 PC",
                "Play with Nintendo Switch Pro, Xbox Wireless, PlayStation DualSense, and DualShock 4 controllers",
                f"Native game engine support: {', '.join(NATIVE_ENGINES)}",
                f"Web game engine support: {', '.join(WEB_ENGINES)}",
                "Playtest wirelessly from your computer to your console with couchmix dev",
                "Discover and install games from GitHub and itch.io",
                "Direct creator support via TV QR code",
                "Free and open source (MIT license), built on Debian Linux for x86-64 and ARM64",
            ],
            "author": {"@id": f"{site_url}#organization"},
            "publisher": {"@id": f"{site_url}#organization"},
        }
        webpage = {
            "@type": "WebPage",
            "@id": f"{canonical_url}#webpage",
            "url": canonical_url,
            "name": title,
            "description": description,
            "inLanguage": "en",
            "isPartOf": {"@id": f"{site_url}#website"},
            "about": {"@id": f"{site_url}#software"},
            "primaryImageOfPage": og_image,
        }
        graph.extend([webpage, software])
        if guides:
            graph.append({
                "@type": "ItemList",
                "@id": f"{canonical_url}#supported-devices",
                "name": "Supported Couchmix Setup Guides",
                "numberOfItems": len(guides),
                "itemListElement": [
                    {
                        "@type": "ListItem",
                        "position": idx,
                        "name": g["full_name"],
                        "url": f"{site_url}devices/{g['slug']}/",
                    }
                    for idx, g in enumerate(guides, start=1)
                ],
            })

    elif page == "devices":
        crumbs = [("Home", site_url), ("Devices", canonical_url)]
        graph.append(_breadcrumb_node(canonical_url, crumbs))
        items = [
            ("Shop tested devices", f"{site_url}devices/shop/"),
            ("All device setup guides", f"{site_url}devices/guides/"),
        ]
        for g in guides or []:
            items.append((f"{g['full_name']} setup guide", f"{site_url}devices/{g['slug']}/"))
        item_list = {
            "@type": "ItemList",
            "@id": f"{canonical_url}#device-options",
            "name": "Couchmix Device Options and Setup Guides",
            "numberOfItems": len(items),
            "itemListElement": [
                {"@type": "ListItem", "position": idx, "name": name, "url": url}
                for idx, (name, url) in enumerate(items, start=1)
            ],
        }
        graph.append({
            "@type": "CollectionPage",
            "@id": f"{canonical_url}#webpage",
            "url": canonical_url,
            "name": title,
            "description": description,
            "inLanguage": "en",
            "isPartOf": {"@id": f"{site_url}#website"},
            "breadcrumb": {"@id": f"{canonical_url}#breadcrumb"},
            "mainEntity": {"@id": f"{canonical_url}#device-options"},
            "primaryImageOfPage": _image_object(site_url, "hardware-clay.webp", width=1000, height=667),
        })
        graph.append(item_list)

    elif page == "directory":
        crumbs = [
            ("Home", site_url),
            ("Devices", f"{site_url}devices/"),
            ("Setup Guides", canonical_url),
        ]
        graph.append(_breadcrumb_node(canonical_url, crumbs))
        item_list = {
            "@type": "ItemList",
            "@id": f"{canonical_url}#guides-list",
            "name": "Couchmix Device Setup Guides",
            "numberOfItems": len(guides or []),
            "itemListElement": [
                {
                    "@type": "ListItem",
                    "position": idx,
                    "name": f"{g['full_name']} Setup Guide",
                    "url": f"{site_url}devices/{g['slug']}/",
                    "description": g["guide"]["description"],
                    "image": f"{site_url}assets/{g['guide']['photo']['file']}",
                }
                for idx, g in enumerate(guides or [], start=1)
            ],
        }
        graph.append({
            "@type": "CollectionPage",
            "@id": f"{canonical_url}#webpage",
            "url": canonical_url,
            "name": title,
            "description": description,
            "inLanguage": "en",
            "isPartOf": {"@id": f"{site_url}#website"},
            "breadcrumb": {"@id": f"{canonical_url}#breadcrumb"},
            "mainEntity": {"@id": f"{canonical_url}#guides-list"},
            "primaryImageOfPage": _image_object(site_url, "hardware-clay.webp", width=1000, height=667),
        })
        graph.append(item_list)

    elif page == "shop":
        crumbs = [
            ("Home", site_url),
            ("Devices", f"{site_url}devices/"),
            ("Shop", canonical_url),
        ]
        graph.append(_breadcrumb_node(canonical_url, crumbs))
        product_items = []
        for idx, (slug, dev) in enumerate((listings or {}).items(), start=1):
            product_items.append({
                "@type": "ListItem",
                "position": idx,
                "item": _build_product_node(site_url, canonical_url, slug, dev),
            })
        catalog = {
            "@type": "ItemList",
            "@id": f"{canonical_url}#device-catalog",
            "name": "Tested Couchmix Devices",
            "numberOfItems": len(product_items),
            "itemListElement": product_items,
        }
        graph.append({
            "@type": "CollectionPage",
            "@id": f"{canonical_url}#webpage",
            "url": canonical_url,
            "name": title,
            "description": description,
            "inLanguage": "en",
            "isPartOf": {"@id": f"{site_url}#website"},
            "breadcrumb": {"@id": f"{canonical_url}#breadcrumb"},
            "mainEntity": {"@id": f"{canonical_url}#device-catalog"},
            "primaryImageOfPage": _image_object(site_url, "shop-device-box.webp", width=960, height=640),
        })
        graph.append(catalog)

    elif page == "guide" and device is not None:
        guide = device["guide"]
        photo = guide["photo"]
        photo_obj = _image_object(
            site_url,
            photo["file"],
            width=photo.get("width"),
            height=photo.get("height"),
            caption=photo.get("alt"),
        )
        crumbs = [
            ("Home", site_url),
            ("Devices", f"{site_url}devices/"),
            ("Setup Guides", f"{site_url}devices/guides/"),
            (device["full_name"], canonical_url),
        ]
        graph.append(_breadcrumb_node(canonical_url, crumbs))
        graph.append({
            "@type": "WebPage",
            "@id": f"{canonical_url}#webpage",
            "url": canonical_url,
            "name": title,
            "description": description,
            "inLanguage": "en",
            "isPartOf": {"@id": f"{site_url}#website"},
            "breadcrumb": {"@id": f"{canonical_url}#breadcrumb"},
            "primaryImageOfPage": photo_obj,
            "mainEntity": {"@id": f"{canonical_url}#howto"},
        })
        graph.append({
            "@type": "TechArticle",
            "@id": f"{canonical_url}#article",
            "headline": f"Set up Couchmix on {device['full_name']}",
            "description": description,
            "image": photo_obj,
            "inLanguage": "en",
            "proficiencyLevel": guide["difficulty"][0]["level"],
            "author": {"@id": f"{site_url}#organization"},
            "publisher": {"@id": f"{site_url}#organization"},
            "mainEntityOfPage": {"@id": f"{canonical_url}#webpage"},
            "about": [
                {"@id": f"{site_url}#software"},
                {"@type": "Thing", "name": device["full_name"]},
            ],
        })

        howto = {
            "@type": "HowTo",
            "@id": f"{canonical_url}#howto",
            "name": f"How to set up Couchmix on {device['full_name']}",
            "description": guide["intro"],
            "image": photo_obj,
            "inLanguage": "en",
        }
        duration = parse_iso_duration(guide.get("setup_time"))
        if duration:
            howto["totalTime"] = duration
        est_cost = parse_cost_range(guide.get("setup_cost"))
        if est_cost:
            howto["estimatedCost"] = est_cost
        if extracted.supplies:
            howto["supply"] = [{"@type": "HowToSupply", "name": s} for s in extracted.supplies]
        setup_blob = "".join(extracted.setup_text)
        tools = [
            tool for tool in KNOWN_FLASHING_TOOLS
            if re.search(rf"\b{re.escape(tool)}\b", setup_blob, re.IGNORECASE)
            or (tool == "Couchmix CLI" and "couchmix flash" in setup_blob)
        ]
        if tools:
            howto["tool"] = [{"@type": "HowToTool", "name": tool} for tool in tools]
        if extracted.setup_steps:
            howto["step"] = [
                {
                    "@type": "HowToStep",
                    "position": idx,
                    "name": step["name"],
                    "text": step["text"],
                    **({"url": f"{canonical_url}#{step['id']}"} if step["id"] else {}),
                }
                for idx, step in enumerate(extracted.setup_steps, start=1)
            ]
        graph.append(howto)

        if extracted.faqs:
            graph.append({
                "@type": "FAQPage",
                "@id": f"{canonical_url}#faq",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": question,
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": answer,
                        },
                    }
                    for question, answer in extracted.faqs
                ],
            })

    elif page == "first-setup":
        crumbs = [
            ("Home", site_url),
            ("First-Time Setup", canonical_url),
        ]
        primary_img = _image_object(
            site_url,
            "pairing-switch-pro.webp",
            width=900,
            height=600,
            caption="Nintendo Switch Pro Controller pairing: the Sync button is circled beside the USB-C port.",
        )
        graph.append(_breadcrumb_node(canonical_url, crumbs))
        graph.append({
            "@type": "WebPage",
            "@id": f"{canonical_url}#webpage",
            "url": canonical_url,
            "name": title,
            "description": description,
            "inLanguage": "en",
            "isPartOf": {"@id": f"{site_url}#website"},
            "breadcrumb": {"@id": f"{canonical_url}#breadcrumb"},
            "primaryImageOfPage": primary_img,
            "mainEntity": {"@id": f"{canonical_url}#howto"},
        })
        graph.append({
            "@type": "TechArticle",
            "@id": f"{canonical_url}#article",
            "headline": "Couchmix First-Time Setup",
            "description": description,
            "image": primary_img,
            "inLanguage": "en",
            "proficiencyLevel": "Beginner",
            "author": {"@id": f"{site_url}#organization"},
            "publisher": {"@id": f"{site_url}#organization"},
            "mainEntityOfPage": {"@id": f"{canonical_url}#webpage"},
            "about": {"@id": f"{site_url}#software"},
        })
        howto = {
            "@type": "HowTo",
            "@id": f"{canonical_url}#howto",
            "name": "Couchmix First-Time Setup: Pair a Controller and Install Your First Game",
            "description": description,
            "image": primary_img,
            "inLanguage": "en",
        }
        if extracted.setup_steps:
            steps = []
            for idx, step in enumerate(extracted.setup_steps, start=1):
                node = {
                    "@type": "HowToStep",
                    "position": idx,
                    "name": step["name"],
                    "text": step["text"],
                }
                if step["id"]:
                    node["url"] = f"{canonical_url}#{step['id']}"
                if step["images"]:
                    node["image"] = [
                        {
                            "@type": "ImageObject",
                            "url": img["url"],
                            "contentUrl": img["url"],
                            **({"width": img["width"]} if img["width"] else {}),
                            **({"height": img["height"]} if img["height"] else {}),
                            **({"caption": img["caption"]} if img["caption"] else {}),
                        }
                        for img in step["images"]
                    ]
                steps.append(node)
            howto["step"] = steps
        graph.append(howto)

    elif page == "privacy":
        crumbs = [("Home", site_url), ("Privacy", canonical_url)]
        graph.append(_breadcrumb_node(canonical_url, crumbs))
        graph.append({
            "@type": "WebPage",
            "@id": f"{canonical_url}#webpage",
            "url": canonical_url,
            "name": title,
            "description": description,
            "inLanguage": "en",
            "isPartOf": {"@id": f"{site_url}#website"},
            "about": {"@id": f"{site_url}#organization"},
            "breadcrumb": {"@id": f"{canonical_url}#breadcrumb"},
            "primaryImageOfPage": og_image,
        })

    else:
        graph.append({
            "@type": "WebPage",
            "@id": f"{canonical_url}#webpage",
            "url": canonical_url,
            "name": title,
            "description": description,
            "inLanguage": "en",
            "isPartOf": {"@id": f"{site_url}#website"},
        })

    return serialize_json_ld(graph)


def render_sitemap(entries, site_url):
    """Render sitemap.xml with Google Image Sitemap entries."""
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"',
        '        xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">',
    ]
    for url, images in entries:
        if not images:
            lines.append(f"  <url><loc>{xml_escape(url)}</loc></url>")
            continue
        lines.append("  <url>")
        lines.append(f"    <loc>{xml_escape(url)}</loc>")
        for image in dict.fromkeys(images):
            image_url = site_url + image.lstrip("/")
            lines.append(f"    <image:image><image:loc>{xml_escape(image_url)}</image:loc></image:image>")
        lines.append("  </url>")
    lines.append("</urlset>")
    return "\n".join(lines) + "\n"


def render_llms_txt(*, site_url, developer_url, guides, listings, chart, accessories):
    """Generate a concise, structured llms.txt index following llmstxt.org."""
    lines = [
        "# Couchmix",
        "",
        "> Couchmix is a free, open-source (MIT-licensed) Linux game console built on Debian 13 for x86-64 and ARM64 hardware. Bring your own Raspberry Pi 5, Radxa ROCK 5C, Orange Pi 5B, AYN Odin 2 Portal, mini PC, or desktop PC; play indie games from GitHub and itch.io with Switch Pro, Xbox Wireless, or PlayStation controllers; and playtest your own games directly on the console.",
        "",
        "## Core Pages",
        "",
        f"- [Home]({site_url}): Overview, supported engines, controller support, hardware performance comparison, and open-source stack.",
        f"- [Devices]({site_url}devices/): Choose between shopping for tested Couchmix hardware or setting up a device you already own.",
        f"- [Device Setup Guides]({site_url}devices/guides/): Directory of step-by-step installation guides with difficulty ratings, setup times, and estimated costs.",
        f"- [Shop Devices & Accessories]({site_url}devices/shop/): Live retailer prices, stock status, country filters, hardware specs, and compatible accessories.",
        f"- [First-Time Setup]({site_url}first-time-setup/): Pair Switch Pro, Xbox Wireless, DualSense, or DualShock 4 controllers, configure TV display and Wi-Fi, create player profiles, and install your first game.",
        f"- [Privacy]({site_url}privacy/): Local-first profiles and saves, zero website tracking cookies or analytics, and problem report disclosure (operated by Weldloop LLC).",
        "",
        "## Supported Hardware & Setup Guides",
        "",
    ]

    for device in guides:
        slug = device["slug"]
        guide = device["guide"]
        diff = ", ".join(
            f"{r['level']} ({r['method']})" if "method" in r else r["level"]
            for r in guide["difficulty"]
        )
        shop_note = ""
        if slug in listings:
            shop_note = f" Live shop estimate: ~${listings[slug]['shop']['effective_price_usd']} USD."
        lines.append(
            f"- [{device['full_name']} Setup Guide]({site_url}devices/{slug}/): "
            f"{device['type']} ({device['arch']}), best for {device['tier']}. "
            f"Setup time: {guide['setup_time']}. Difficulty: {diff}. "
            f"Estimated total cost: {guide['setup_cost']}.{shop_note} {guide['description']}"
        )

    lines.extend([
        "",
        "## Tested Shop Devices",
        "",
    ])
    for slug, device in listings.items():
        shop = device["shop"]
        specs = device.get("specs", {})
        name = shop.get("title", device["full_name"])
        config = shop.get("configuration", "")
        cpu = specs.get("processor", "")
        gpu = specs.get("gpu", {}).get("label", "") if isinstance(specs.get("gpu"), dict) else ""
        details = "; ".join(part for part in (config, f"CPU: {cpu}" if cpu else "", f"GPU: {gpu}" if gpu else "") if part)
        lines.append(
            f"- [{name}]({site_url}devices/shop/?device={slug}): "
            f"~${shop['effective_price_usd']} USD estimate. {details}. "
            f"Uses the [{device['guide_slug']} setup guide]({site_url}devices/{device['guide_slug']}/)."
        )

    lines.extend([
        "",
        "## Hardware Performance Comparison",
        "",
    ])
    for device in chart:
        specs = device["specs"]
        comp = device["comparison"]
        group = "Couchmix (BYOH)" if comp["group"] == "couchmix" else "Reference Console"
        lines.append(
            f"- {device['name']} ({group}, {device['type']}, {device['arch']}, {device['tier']}): "
            f"GPU {specs['gpu']['label']}, CPU {specs['cpu']['label']} ({specs['processor']}), "
            f"RAM {specs['ram']['label']}, Bandwidth {specs['bw']['label']}, Price {comp['price']['label']}."
        )

    lines.extend([
        "",
        "## Game Engines, Controllers & Ecosystem",
        "",
        f"- Native engines: {', '.join(NATIVE_ENGINES)}.",
        f"- Web engines: {', '.join(WEB_ENGINES)}.",
        "- Supported controllers: Nintendo Switch Pro Controller, Xbox Wireless Controller, PlayStation DualSense, PlayStation DualShock 4, and USB gamepads (plus built-in controls on AYN Odin 2 Portal).",
        "- Distribution & creator support: Install games from GitHub repositories and itch.io libraries; support creators directly by scanning a QR code on the TV.",
        f"- Compatible accessories listed in shop: {len(accessories)} items across power supplies, A2 microSD cards, Radxa eMMC modules, cooling, HDMI/USB-C cables, docks, and controllers.",
        "",
        "## Developers & Community",
        "",
        f"- [Developer Documentation]({developer_url}docs/): Quickstart, engine guides (Godot, SDL3, Defold, Rust, .NET, Web), playtesting (`couchmix dev`), and publishing.",
        f"- [Dev Kit & CLI Reference]({developer_url}docs/reference/cli/): Install `couchmix` CLI on macOS, Linux, or Windows to flash devices and playtest.",
        f"- [Publish a Game]({developer_url}docs/publish/release/): Package and release games for GitHub and itch.io discovery.",
        f"- [Source Code on GitHub]({GITHUB_URL}): MIT-licensed launcher, supervisor, runner, and board images.",
        f"- [MIT License]({LICENSE_URL})",
        f"- [Discord Community]({site_url}discord/)",
        "",
    ])
    return "\n".join(lines)
