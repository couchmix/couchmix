"""Structured data (JSON-LD), image sitemap, and llms.txt generators for couchmix.gg."""

import json
import re
from xml.sax.saxutils import escape as xml_escape

GITHUB_URL = "https://github.com/couchmix/couchmix"
REDDIT_URL = "https://www.reddit.com/r/couchmix"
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
            REDDIT_URL,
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


def _device_description(device):
    shop = device.get("shop", {})
    specs = device.get("specs", {})
    desc_parts = [f"{device['type']} ({device['arch']}) for {device['tier']}."]
    if shop.get("configuration"):
        desc_parts.append(f"Tested configuration: {shop['configuration']}.")
    if specs.get("processor"):
        desc_parts.append(f"CPU: {specs['processor']}.")
    if isinstance(specs.get("gpu"), dict) and specs["gpu"].get("label"):
        desc_parts.append(f"GPU: {specs['gpu']['label']}.")
    if isinstance(specs.get("ram"), dict) and specs["ram"].get("label"):
        desc_parts.append(f"Memory: {specs['ram']['label']}.")
    if isinstance(specs.get("bw"), dict) and specs["bw"].get("label"):
        desc_parts.append(f"Bandwidth: {specs['bw']['label']}.")
    return " ".join(desc_parts)


def _build_shop_item_node(site_url, shop_canonical_url, slug, device):
    shop = device["shop"]
    specs = device.get("specs", {})
    photo = shop["photo"]
    product_url = (f"{shop_canonical_url}?device={slug}" if "guide" in device
                   else f"{site_url}devices/{slug}/")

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

    if not offer_objs:
        # Without a verified retailer offer, emit Thing rather than an invalid bare Product.
        return {
            "@type": "Thing",
            "@id": f"{shop_canonical_url}#device-{slug}",
            "name": shop.get("title", device["full_name"]),
            "url": product_url,
            "image": f"{site_url}assets/{photo['file']}",
            "description": _device_description(device),
        }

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

    if len(offer_objs) > 1 and usd_prices:
        offers = {
            "@type": "AggregateOffer",
            "priceCurrency": "USD",
            "lowPrice": min(usd_prices),
            "highPrice": max(usd_prices),
            "offerCount": len(offer_objs),
            "offers": offer_objs,
        }
    else:
        offers = offer_objs[0]

    product = {
        "@type": "Product",
        "@id": f"{shop_canonical_url}#product-{slug}",
        "name": shop.get("title", device["full_name"]),
        "url": product_url,
        "image": f"{site_url}assets/{photo['file']}",
        "description": _device_description(device),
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
    extracted,
    dates,
    version=None,
    accessories=(),
    site_url,
    canonical_url,
    developer_url,
    discord_invite_url,
    guides=None,
    listings=None,
    device=None,
):
    """Build a complete Schema.org JSON-LD string tailored to each marketing page."""
    title = extracted.title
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
            "@type": ["SoftwareApplication", "SoftwareSourceCode"],
            "codeRepository": GITHUB_URL,
            "releaseNotes": f"{GITHUB_URL}/releases",
            **({"softwareVersion": version} if version else {}),
            "programmingLanguage": ["Python", "C", "QML"],
            "keywords": ["Linux game console", "indie games", "ARM64", "x86-64", "game development"],
            "@id": f"{site_url}#software",
            "name": "Couchmix",
            "alternateName": "Couchmix Launcher",
            "applicationCategory": "GameApplication",
            "operatingSystem": "Debian Linux (x86-64, ARM64)",
            "processorRequirements": "x86-64 (AMD or Intel), ARM64 (Raspberry Pi 5, RK3588S, RK3588S2, CIX P1, Snapdragon 8 Gen 2)",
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
                "Set up in minutes on Raspberry Pi 5, Radxa ROCK 5C, Orange Pi 5B, Orange Pi 6, AYN Odin 2 Portal, or x86-64 PC",
                "Play with Nintendo Switch Pro, Xbox Wireless, PlayStation DualSense, and DualShock 4 controllers",
                f"Native game engine support: {', '.join(NATIVE_ENGINES)}",
                f"Web game engine support: {', '.join(WEB_ENGINES)}",
                "Playtest wirelessly from your computer to your console with couchmix dev",
                "Install compatible games from GitHub and, where enabled, the itch.io preview",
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
                "item": _build_shop_item_node(site_url, canonical_url, slug, dev),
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
        if accessories:
            accessory_items = []
            for idx, part in enumerate(accessories, start=1):
                compat = ", ".join(listings[s]["name"] for s in part["devices"] if s in (listings or {}))
                desc_bits = [part["note"]] if part.get("note") else []
                if compat:
                    desc_bits.append(f"Compatible with {compat}.")
                accessory_items.append({
                    "@type": "ListItem",
                    "position": idx,
                    "item": {
                        "@type": "Thing",
                        "@id": f"{canonical_url}#{part['slug']}",
                        "name": part["name"],
                        "url": f"{canonical_url}#{part['slug']}",
                        **({"description": " ".join(desc_bits)} if desc_bits else {}),
                    },
                })
            graph.append({
                "@type": "ItemList",
                "@id": f"{canonical_url}#accessories-catalog",
                "name": "Compatible Couchmix Accessories",
                "numberOfItems": len(accessory_items),
                "itemListElement": accessory_items,
            })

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
        setup_blob = extracted.setup_text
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

    else:
        crumbs = [("Home", site_url)]
        if page == "device":
            crumbs.append(("Devices", f"{site_url}devices/"))
            name = device["full_name"]
        else:
            name = {"privacy": "Privacy", "terms": "Terms", "faq": "Couchmix FAQ", "compare": "Compare consoles"}[page]
        crumbs.append((name, canonical_url))
        graph.append(_breadcrumb_node(canonical_url, crumbs))
        webpage = {
            "@type": "WebPage",
            "@id": f"{canonical_url}#webpage",
            "url": canonical_url,
            "name": title,
            "description": description,
            "inLanguage": "en",
            "isPartOf": {"@id": f"{site_url}#website"},
            "about": {"@id": site_url + ("#organization" if page in ("privacy", "terms") else "#software")},
            "breadcrumb": {"@id": f"{canonical_url}#breadcrumb"},
            "primaryImageOfPage": og_image,
        }
        if page == "device":
            photo = device["shop"]["photo"]
            photo_obj = _image_object(
                site_url,
                photo["file"],
                width=photo.get("width"),
                height=photo.get("height"),
                caption=photo.get("alt"),
            )
            device_node = {
                "@type": "Thing",
                "@id": f"{canonical_url}#device",
                "name": device["shop"].get("title", device["full_name"]),
                "url": canonical_url,
                "image": f"{site_url}assets/{photo['file']}",
                "description": _device_description(device),
            }
            graph.append(device_node)
            graph.append({
                "@type": "TechArticle",
                "@id": f"{canonical_url}#article",
                "headline": f"Couchmix on the {device['name']}",
                "description": description,
                "image": photo_obj,
                "inLanguage": "en",
                "proficiencyLevel": device["shop"]["difficulty"]["level"],
                "author": {"@id": f"{site_url}#organization"},
                "publisher": {"@id": f"{site_url}#organization"},
                "mainEntityOfPage": {"@id": f"{canonical_url}#webpage"},
                "about": [
                    {"@id": f"{site_url}#software"},
                    {"@id": device_node["@id"]},
                ],
            })
            webpage["mainEntity"] = {"@id": f"{canonical_url}#article"}
            webpage["primaryImageOfPage"] = photo_obj
        graph.append(webpage)

    if extracted.faqs:
        questions = [{
            "@type": "Question",
            "name": question,
            "acceptedAnswer": {"@type": "Answer", "text": answer},
        } for question, answer in extracted.faqs]
        if page == "faq":
            webpage.update({"@type": ["WebPage", "FAQPage"], "mainEntity": questions})
        else:
            graph.append({"@type": "FAQPage", "@id": f"{canonical_url}#faq",
                          "isPartOf": {"@id": f"{canonical_url}#webpage"}, "mainEntity": questions})

    if page in ("home", "shop"):
        if page == "home":
            feed, name = "devices", "Couchmix hardware comparison and tested configurations"
            summary = ("Hardware specifications, setup requirements, estimated prices and tested "
                       "configurations. Reference devices are listed separately from setup targets.")
        else:
            feed, name = "offers", "Couchmix device retailer listings"
            summary = ("Retailer links, markets, variants, listed prices, availability and check dates "
                       "when available. USD conversions are estimates.")
        graph.append({
            "@type": "Dataset",
            "@id": f"{canonical_url}#dataset",
            "name": name,
            "description": summary,
            "url": canonical_url + ("#hardware" if page == "home" else "#catalog"),
            "license": LICENSE_URL,
            "creator": {"@id": f"{site_url}#organization"},
            "distribution": {"@type": "DataDownload", "encodingFormat": "application/json",
                             "contentUrl": f"{site_url}data/{feed}.json"},
        })

    for node in graph:
        if node["@id"].endswith(("#webpage", "#howto", "#article", "#faq")):
            node.update(dates)
        elif node["@id"].endswith(("#dataset", "#software")):
            node["dateModified"] = dates["dateModified"]
    return serialize_json_ld(graph)


def render_sitemap(entries, site_url):
    """Render sitemap.xml with Google Image Sitemap entries."""
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"',
        '        xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">',
    ]
    for url, images, modified in entries:
        lines.append("  <url>")
        lines.append(f"    <loc>{xml_escape(url)}</loc>")
        lines.append(f"    <lastmod>{modified}</lastmod>")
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
        "> Couchmix is a free, MIT-licensed Linux game console built on Debian 13 for x86-64 and ARM64 hardware. "
        "Play compatible games from GitHub and, where enabled, itch.io. Use the same console to playtest games you build.",
        "",
        "## Start here",
        "",
        f"- [Complete site in Markdown]({site_url}llms-full.txt)",
        f"- [Frequently asked questions]({site_url}faq/index.md): Cost, accounts, game sources, parental controls, offline play and creator tips.",
        f"- [Compare console systems]({site_url}compare/index.md): Couchmix, SteamOS, Bazzite, Batocera, RetroPie and Lakka.",
        f"- [Devices and tested configurations]({site_url}data/devices.json): Specifications, setup guides, hardware tests and compatible accessories.",
        f"- [Retailer offers]({site_url}data/offers.json): Variants, markets, stock, currency and dates. Check each listing before purchase.",
        "",
        "## Core Pages",
        "",
        f"- [Home]({site_url}index.md): Overview, supported engines, controller support, hardware performance comparison, and open-source stack.",
        f"- [Devices]({site_url}devices/index.md): Choose between shopping for tested Couchmix hardware or setting up a device you already own.",
        f"- [Device Setup Guides]({site_url}devices/guides/index.md): Directory of step-by-step installation guides with difficulty ratings, setup times, and estimated costs.",
        f"- [Shop Devices & Accessories]({site_url}devices/shop/index.md): Last checked retailer prices, stock status, country filters, hardware specs, and compatible accessories.",
        f"- [First-Time Setup]({site_url}first-time-setup/index.md): Pair Switch Pro, Xbox Wireless, DualSense, or DualShock 4 controllers, configure TV display and Wi-Fi, create player profiles, and install your first game.",
        f"- [Privacy]({site_url}privacy/index.md): Local-first profiles and saves, zero website tracking cookies or analytics, and problem report disclosure (operated by Weldloop LLC).",
        f"- [Terms]({site_url}terms/index.md): No warranty, hardware and data risks, third-party products and software licenses.",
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
        lines.append(
            f"- [{device['full_name']} Setup Guide]({site_url}devices/{slug}/index.md): "
            f"{device['type']} ({device['arch']}). {device['tier']}. "
            f"Setup time: {guide['setup_time']}. Difficulty: {diff}. "
            f"Guide estimate: {guide['setup_cost']}. Includes tested hardware and troubleshooting."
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
            f"- [{name}]({site_url}devices/{slug}/index.md): "
            f"~${shop['effective_price_usd']} USD estimate. {details}. "
            f"Uses the [{device['guide_slug']} setup guide]({site_url}devices/{device['guide_slug']}/index.md)."
        )

    lines.extend([
        "",
        "## Hardware Performance Comparison",
        "",
    ])
    for device in chart:
        specs = device["specs"]
        comp = device["comparison"]
        group = "Setup available" if "guide_slug" in device else "Comparison only"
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
        "- Install compatible games from GitHub or the itch.io preview. Support creators by scanning a QR code on the TV.",
        f"- Compatible accessories listed in shop: {len(accessories)} items across power supplies, A2 microSD cards, Radxa eMMC modules, cooling, HDMI/USB-C cables, docks, and controllers.",
        "",
        "## Developers & Community",
        "",
        f"- [Developer Documentation]({developer_url}llms.txt): Quickstart, engine guides (Godot, SDL3, Defold, Rust, .NET, Web), playtesting (`couchmix dev`), and publishing.",
        f"- [Engine exports]({developer_url}docs/build/engines.md): Native and web targets, renderer and runtime requirements.",
        f"- [Developer troubleshooting]({developer_url}docs/develop/troubleshooting.md): Diagnose missing files, graphics issues and USB errors.",
        f"- [Dev Kit & CLI Reference]({developer_url}docs/reference/cli.md): Install `couchmix` CLI on macOS, Linux, or Windows to flash devices and playtest.",
        f"- [Publish a Game]({developer_url}docs/publish/release.md): Package and release games for GitHub and itch.io discovery.",
        f"- [Source Code on GitHub]({GITHUB_URL}): MIT-licensed launcher, supervisor, runner, and board images.",
        f"- [MIT License]({LICENSE_URL})",
        f"- [Discord Community]({site_url}discord/)",
        "",
    ])
    return "\n".join(lines)
