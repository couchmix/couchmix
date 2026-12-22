"""Unit tests for the website catalog, offer refresher, and static build."""

from datetime import date
import html as html_lib
import json
import os
import re
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

WEBSITE_DEV = Path(__file__).resolve().parent
if str(WEBSITE_DEV) not in sys.path:
    sys.path.insert(0, str(WEBSITE_DEV))

import build
import refresh_offers


class ReportPageTests(unittest.TestCase):
    key = "0123456789abcdef0123456789abcdef"
    origin = "https://o123.ingest.us.sentry.io"
    dsn = f"https://{key}@o123.ingest.us.sentry.io/456"

    def test_browser_has_only_the_web_endpoint_and_no_external_assets(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build, "DIST", Path(tmp) / "dist"), \
                mock.patch.dict(os.environ, {"COUCHMIX_SENTRY_WEB_DSN": self.dsn}):
            build.build(site_url="https://couchmix.gg/")
            page = build.DIST / "report"
            self.assertEqual({p.name for p in page.iterdir()}, {"report.js", "report.css", "config.js", "index.html"})
            self.assertEqual((page / "config.js").read_text(),
                             f'export const ENVELOPE_URL = "{self.origin}/api/456/envelope/'
                             f'?sentry_key={self.key}&sentry_version=7";\n')
            html = (page / "index.html").read_text()
            head = html[:html.index("<script")]
            self.assertIn("default-src 'none'; script-src 'self'; style-src 'self'; img-src blob:; "
                          f"connect-src {self.origin}; base-uri 'none'; form-action 'none'", head)
            self.assertIn('content="no-referrer"', head)
            self.assertIn('content="noindex,nofollow"', head)
            self.assertNotIn("capture=", html)
            self.assertNotIn("https://", html.replace(self.origin, ""))
            self.assertRegex(html, r'href="\.\./privacy/"[^>]*>Privacy</a>')
            sitemap = (build.DIST / "sitemap.xml").read_text()
            self.assertNotIn("/report/", sitemap)

            os.environ["COUCHMIX_SENTRY_WEB_DSN"] = ""
            self.assertFalse(build.build(check=True, site_url="https://couchmix.gg/"))
            build.build(site_url="https://couchmix.gg/")
            self.assertIn("connect-src 'none'", (page / "index.html").read_text())
            self.assertEqual((page / "config.js").read_text(), 'export const ENVELOPE_URL = "";\n')

    def test_web_dsn_rejects_secrets_and_malformed_csp_sources(self):
        for value in (self.dsn.replace("@", ":secret@"), self.dsn.replace("https:", "http:"),
                      self.dsn + "#fragment", self.dsn.replace("sentry.io", "sentry.io; script-src *")):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"COUCHMIX_SENTRY_WEB_DSN": value}):
                with self.assertRaises(ValueError):
                    build.report_client()


class PrivacyPageTests(unittest.TestCase):
    def test_footer_and_privacy_statement(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build, "DIST", Path(tmp) / "dist"):
            build.build(site_url="https://couchmix.gg/")
            home = (build.DIST / "index.html").read_text()
            footer = home.split("<footer", 1)[1].split("</footer>", 1)[0]
            self.assertIn('href="privacy/">Privacy</a>', footer)
            self.assertIn("© 2026 Weldloop LLC", footer.split("</nav>", 1)[1])
            self.assertIn("https://couchmix.gg/privacy/", (build.DIST / "sitemap.xml").read_text())
            privacy = (build.DIST / "privacy/index.html").read_text()
            self.assertIn("<title>Privacy — Couchmix</title>", privacy)
            statement = privacy.split("<main", 1)[1].split("</main>", 1)[0]
            for disclosure in ("play history", "GeoJS", "sign in directly on itch.io", "GitHub Pages", "dev kit",
                               "analytics", "Sentry", "30 days", "up to 90 days", "trial", "deletion", "GPS",
                               "IP address", "PINs", "optional crash tracing", "software library name", "Weldloop LLC"):
                self.assertIn(disclosure, statement)


class OfferExtractionTests(unittest.TestCase):
    def test_iter_retailer_entries_supports_string_dict_and_list(self):
        entries = refresh_offers.iter_retailer_entries({
            "Plain Store": "https://example.com/category",
            "Single Store": {"url": "https://example.com/p?variant=123", "variant": "4 GB"},
            "Multi Store": [
                {"url": "https://example.com/p?variant=1", "variant": "2 GB", "variant_id": "1"},
                {"url": "https://example.com/p?variant=2", "variant": "8 GB", "variant_id": "2"},
            ],
        })
        self.assertEqual(len(entries), 4)
        self.assertFalse(entries[0]["tracked"])
        self.assertEqual(entries[0]["variant"], "")
        self.assertTrue(entries[1]["tracked"])
        self.assertEqual(entries[1]["variant_id"], "123")
        self.assertEqual([(e["retailer"], e["variant"], e["variant_id"]) for e in entries[2:]], [
            ("Multi Store", "2 GB", "1"),
            ("Multi Store", "8 GB", "2"),
        ])

    def test_json_ld_matches_exact_variant_id(self):
        html = """
        <script type="application/ld+json">
        {
          "@type": "Product",
          "name": "Raspberry Pi 5",
          "offers": [
            {"@type": "Offer", "price": 74.4, "priceCurrency": "GBP", "availability": "http://schema.org/OutOfStock", "url": "https://shop.example/p?variant=222"},
            {"@type": "Offer", "price": 105.6, "priceCurrency": "GBP", "availability": "http://schema.org/InStock", "url": "https://shop.example/p?variant=444"}
          ]
        }
        </script>
        """
        offer = refresh_offers.extract_offer_from_html(html, variant_id="444", variant="4 GB")
        self.assertEqual(offer, {
            "price": 105.6,
            "currency": "GBP",
            "availability": "in_stock",
            "source": "json-ld",
        })
        self.assertIsNone(refresh_offers.extract_offer_from_html(html, variant_id="999", variant="16 GB"))

    def test_json_ld_aggregate_offer_and_opengraph_fallback(self):
        agg_html = """
        <script type="application/ld+json">
        {"@type": "Product", "offers": {"@type": "AggregateOffer", "lowPrice": 12.99, "highPrice": 15.99, "priceCurrency": "GBP", "availability": "https://schema.org/InStock"}}
        </script>
        """
        self.assertEqual(
            refresh_offers.extract_offer_from_html(agg_html),
            {"price": 12.99, "currency": "GBP", "availability": "in_stock", "source": "json-ld"},
        )

        og_html = """
        <meta property="og:price:amount" content="110.00">
        <meta property="og:price:currency" content="USD">
        """
        self.assertEqual(
            refresh_offers.extract_offer_from_html(og_html),
            {"price": 110.0, "currency": "USD", "availability": "unknown", "source": "opengraph"},
        )
        # Multi-variant requests must not fall back to unspecific OpenGraph price.
        self.assertIsNone(refresh_offers.extract_offer_from_html(og_html, variant_id="12345"))

    def test_shopify_variant_extraction(self):
        js_data = {
            "variants": [
                {"id": 101, "title": "2GB", "price": 10895, "available": True},
                {"id": 202, "title": "8GB", "price": 24995, "available": False},
            ]
        }
        self.assertEqual(
            refresh_offers.extract_offer_from_shopify(js_data, variant_id="101", currency="USD"),
            {"price": 108.95, "currency": "USD", "availability": "in_stock", "source": "shopify"},
        )
        self.assertEqual(
            refresh_offers.extract_offer_from_shopify(js_data, variant_id="202", currency="USD"),
            {"price": 249.95, "currency": "USD", "availability": "out_of_stock", "source": "shopify"},
        )

    def test_amazon_price_uses_the_matching_new_item_and_observation_time(self):
        entry, = refresh_offers.iter_retailer_entries({
            "Amazon US": {"url": "https://www.amazon.com/dp/B0HKJL7VG9", "variant": "16 GB / 500 GB"},
        })
        data = {"asin": "B0HKJL7VG9", "pn": 51900, "pu": 29900, "u": "2026-12-14 17:01:25"}
        pacer = mock.Mock()
        pacer.get_html.return_value = json.dumps(data)
        self.assertEqual(refresh_offers.fetch_offer(entry, pacer), {
            "price": 519.0, "currency": "USD", "availability": "unknown",
            "source": "starry-hope", "checked_at": "2026-12-14T17:01:25Z",
        })
        pacer.get_html.assert_called_once_with("https://www.starryhope.com/api/prices/B0HKJL7VG9", timeout=15)
        for invalid in ({"asin": "B0HKJ8VK39"}, {"pn": None}, {"pn": 0}, {"u": None}):
            with self.subTest(invalid=invalid):
                pacer.get_html.return_value = json.dumps(data | invalid)
                self.assertIsNone(refresh_offers.fetch_offer(entry, pacer))

    def test_exchange_rate_refresh_covers_shop_currencies_and_keeps_last_complete_snapshot(self):
        quotes = [
            {"base": "USD", "quote": code, "date": "2026-12-11", "rate": rate + 0.1}
            for code, rate in refresh_offers.DEFAULT_FX_RATES.items() if code != "USD"
        ]
        with mock.patch.object(refresh_offers, "_http_get", return_value=json.dumps(quotes)):
            snapshot = refresh_offers.fetch_fx_rates(None)
        self.assertEqual(snapshot["date"], "2026-12-11")
        self.assertEqual(snapshot["rates"], {"USD": 1.0, **{q["quote"]: q["rate"] for q in quotes}})
        partial = [q for q in quotes if q["quote"] != "VND"]
        with mock.patch.object(refresh_offers, "_http_get", return_value=json.dumps(partial)):
            self.assertEqual(refresh_offers.fetch_fx_rates(snapshot), snapshot)

    def test_refresh_preserves_previous_offer_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            offers_file = Path(tmp) / "offers.json"
            prev_key = refresh_offers.offer_key("device", "raspberry-pi-5", "Adafruit", "4 GB")
            offers_file.write_text(json.dumps({
                "schema_version": 1,
                "updated_at": "2026-12-10T07:17:00Z",
                "fx_usd": {"date": "2026-12-10", "rates": {"USD": 1.0, "GBP": 0.77}},
                "offers": {
                    prev_key: {
                        "item_type": "device",
                        "item_slug": "raspberry-pi-5",
                        "retailer": "Adafruit",
                        "variant": "4 GB",
                        "url": "https://www.adafruit.com/product/5812",
                        "price": 130.0,
                        "currency": "USD",
                        "price_usd": 130.0,
                        "availability": "in_stock",
                        "source": "json-ld",
                        "checked_at": "2026-12-10T07:17:00Z",
                    }
                },
            }), encoding="utf-8")

            with (
                mock.patch.object(refresh_offers, "OFFERS", offers_file),
                mock.patch.object(refresh_offers, "fetch_fx_rates", return_value={"date": "2026-12-11", "rates": {"USD": 1.0, "GBP": 0.77}}),
                mock.patch.object(refresh_offers, "fetch_offer", side_effect=OSError("simulated timeout")),
            ):
                refreshed, kept, failed = refresh_offers.refresh(only="raspberry-pi-5", delay=0)

            self.assertEqual(refreshed, 0)
            self.assertEqual(kept, 1)
            self.assertGreater(failed, 0)
            saved = json.loads(offers_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["offers"][prev_key]["price"], 130.0)
            self.assertEqual(saved["offers"][prev_key]["checked_at"], "2026-12-10T07:17:00Z")


class BuildIntegrationTests(unittest.TestCase):
    def test_discord_links_go_through_the_public_invite_page(self):
        pages = build.render_pages(site_url="https://couchmix.gg/")
        for path, root in (("index.html", ""), ("devices/guides/index.html", "../../")):
            self.assertEqual(pages[build.DIST / path].count(f'href="{root}discord/"'), 2)
        invite = pages[build.DIST / "discord/index.html"]
        self.assertIn(f'<meta http-equiv="refresh" content="0;url={build.DISCORD_INVITE_URL}">', invite)
        self.assertIn(f'<a href="{build.DISCORD_INVITE_URL}">Open Discord</a>', invite)
        self.assertIn("animation: reveal 0s 2s backwards;", invite)
        self.assertIn('<svg ', invite)
        self.assertNotIn(' src=', invite)
        self.assertNotIn('rel="stylesheet"', invite)
        self.assertNotIn("<script", invite)
        self.assertNotIn("/discord/", pages[build.DIST / "sitemap.xml"])

    def test_footer_navigation(self):
        pages = build.render_pages(site_url="https://couchmix.gg/")
        github = "https://github.com/couchmix/couchmix"
        for path, root in (("index.html", ""), ("devices/guides/index.html", "../../")):
            html = pages[build.DIST / path]
            self.assertIn('href="https://developer.couchmix.gg/">Developers</a>', html.split("</header>", 1)[0])
            footer = html.split("<footer", 1)[1].split("</footer>", 1)[0]
            brand, nav = footer.split("<nav", 1)
            self.assertEqual(re.findall(r'href="([^"]+)"[^>]*aria-label="Couchmix on ([^"]+)"', brand), [
                (root + "discord/", "Discord"),
                (github, "GitHub"),
            ])
            self.assertEqual(re.findall(r"<h2>(.*?)</h2>", nav), ["Devices", "Project"])
            devices, project = nav.split("<h2>Project</h2>")
            links = r'<a href="([^"]+)"[^>]*>([^<]+)</a>'
            self.assertEqual(re.findall(links, devices), [
                (root + "devices/shop/", "Shop devices"),
                (root + "devices/guides/", "Setup guides"),
                (root + "compare/", "Compare consoles"),
                (root + "first-time-setup/#pair-controller", "Pair a controller"),
            ])
            self.assertEqual(re.findall(links, project), [
                ("https://developer.couchmix.gg/", "Developers"),
                (root + "faq/", "FAQ"),
                (root + "privacy/", "Privacy"),
                (root + "terms/", "Terms"),
                (github + "/blob/main/LICENSE", "License"),
            ])
            self.assertNotIn("github.com/topics/couchmix-game", html)

    def test_terms_and_installation_warnings(self):
        pages = build.render_pages()
        self.assertIn("https://couchmix.gg/terms/", pages[build.DIST / "sitemap.xml"])
        terms = pages[build.DIST / "terms/index.md"]
        for disclosure in ("Weldloop LLC", "dev kit", "websites", "without warranty", "safe for your hardware",
                           "data loss", "warranty coverage", "independent retailers", "Third-party games",
                           "MIT License", "trademarks of Weldloop LLC", "merchantability",
                           "fitness for a particular purpose", "rights you cannot waive"):
            self.assertIn(disclosure, terms)

        for device in build.load_devices():
            if "guide" not in device:
                continue
            with self.subTest(slug=device["slug"]):
                guide = pages[build.DIST / "devices" / device["slug"] / "index.html"]
                before_steps = guide.split('<section id="setup"', 1)[1].split("<h3", 1)[0]
                self.assertIn("without warranty", before_steps)
                self.assertIn("hardware safety", before_steps)
                self.assertIn("at your own risk", before_steps)
                self.assertIn('href="../../terms/"', before_steps)

    def test_legacy_developer_redirect(self):
        pages = build.render_pages(site_url="https://couchmix.gg/")
        docs = "https://developer.couchmix.gg/docs/"
        legacy = pages[build.DIST / "developers/index.html"]
        self.assertIn(f'rel="canonical" href="{docs}"', legacy)
        self.assertIn(f'location.replace("{docs}" + location.search + location.hash)', legacy)
        self.assertNotIn("developers/", pages[build.DIST / "sitemap.xml"])

    def test_effective_price_prefers_available_primary_variant(self):
        resolved = [
            {"variant": "2 GB", "offer": {"price_usd": 69.0, "availability": "out_of_stock"}},
            {"variant": "2 GB", "offer": {"price_usd": 108.95, "availability": "in_stock"}},
            {"variant": "8 GB", "offer": {"price_usd": 249.95, "availability": "in_stock"}},
        ]
        self.assertEqual(build.compute_effective_price_usd(resolved, 100, primary_variant="2 GB"), 109)
        # Falls back to cheapest matching offer when all are out of stock.
        all_oos = [
            {"variant": "2 GB", "offer": {"price_usd": 69.0, "availability": "out_of_stock"}},
            {"variant": "2 GB", "offer": {"price_usd": 99.99, "availability": "out_of_stock"}},
        ]
        self.assertEqual(build.compute_effective_price_usd(all_oos, 100, primary_variant="2 GB"), 69)
        # Falls back to catalog price_usd when no offers exist.
        self.assertEqual(build.compute_effective_price_usd([{"variant": "", "offer": None}], 299), 299)

    def test_prepare_chart_uses_designated_reference_offer_and_fallback(self):
        sample = [{
            "slug": "wo-we-h7",
            "name": "wo-we H7",
            "specs": {
                "processor": "4c Zen+ @ 4.0 GHz",
                "gpu": {"value": 1.28, "label": "1.28 TF"},
                "cpu": {"value": 3300, "label": "3.3k GB6"},
                "ram": {"value": 32, "label": "8–32 GB", "base": 8},
                "bw": {"value": 47, "label": "25–47 GB/s*", "base": 25},
                "price": {"value": 220, "label": "~$220"},
            },
            "comparison": {
                "group": "couchmix",
                "reference_offer": {"retailer": "wo-we", "variant": "8 GB / 256 GB"},
            },
        }]
        offers = {
            refresh_offers.offer_key("device", "wo-we-h7", "wo-we", "8 GB / 256 GB"): {
                "price_usd": 239.99,
            }
        }
        chart = build.prepare_chart([json.loads(json.dumps(sample[0]))], offers)
        self.assertEqual(chart[0]["comparison"]["price"], {"value": 240, "label": "~$240"})
        self.assertEqual(chart[0]["comparison"]["attributes"]["data-price"], 240)

        fallback_chart = build.prepare_chart([json.loads(json.dumps(sample[0]))], {})
        self.assertEqual(fallback_chart[0]["comparison"]["price"], {"value": 220, "label": "~$220"})

    def test_catalog_unified_specs(self):
        devices = build.load_devices()
        for device in devices:
            self.assertIn("specs", device)
            self.assertTrue(device["specs"], f"{device['slug']} is missing [specs]")

    def test_setup_difficulty_shows_all_methods_only_in_the_guide(self):
        pages = build.render_pages()
        directory = pages[build.DIST / "devices/guides/index.html"]
        shop = pages[build.DIST / "devices/shop/index.html"]
        self.assertIn('<th scope="col">Setup difficulty</th>', directory)

        def text(html):
            return " ".join(re.sub(r"<[^>]+>", " ", html).split())

        for device in build.load_devices():
            if "guide" not in device:
                continue
            slug = device["slug"]
            with self.subTest(slug=slug):
                ratings = device["guide"]["difficulty"]
                guide = pages[build.DIST / f"devices/{slug}/index.html"]
                facts = guide.split('<dl class="manual-facts">')[1].split("</dl>")[0]
                self.assertIn("Setup difficulty", facts)
                listings = [directory.split(f'href="../../devices/{slug}/"')[1].split("</tr>")[0]]
                if "shop" in device:
                    listings.append(shop.split(f'data-models="{slug}"')[1].split("</article>")[0])
                for index, rating in enumerate(ratings):
                    label = rating["level"]
                    self.assertIn(label, ("Beginner", "Intermediate", "Advanced"))
                    if len(ratings) > 1 or "method" in rating:
                        label += f' ({rating["method"]})'
                    self.assertIn(label, text(facts))
                    for listing in listings:
                        self.assertEqual(label in text(listing), index == 0, label)

    def test_build_separates_public_files_and_preview_concepts(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build, "DIST", Path(tmp) / "dist"):
            build.build(preview=True)
            study = build.DIST / "concepts/themes/index.html"
            self.assertTrue(study.is_file())

            build.build()
            self.assertFalse((build.DIST / "concepts").exists())
            self.assertTrue((build.DIST / "devices/x86-64/index.html").is_file())
            for name in ("install.sh", "install.ps1", "assets/couchmix.svg", "hardware/guide.js"):
                self.assertEqual((build.DIST / name).read_bytes(), (build.PUBLIC / name).read_bytes())
            for name in ("build.py", "templates", "offers.json", "link"):
                self.assertFalse((build.DIST / name).exists())
            self.assertTrue(build.build(check=True))

    def test_check_leaves_stale_output_untouched_until_rebuild(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build, "DIST", Path(tmp) / "dist"):
            build.build()
            extra = build.DIST / "retired.html"
            extra.write_text("old page")
            css = build.DIST / "style.css"
            css.write_text("old CSS")
            self.assertFalse(build.build(check=True))
            self.assertTrue(extra.exists())
            self.assertEqual(css.read_text(), "old CSS")
            build.build()
            self.assertFalse(extra.exists())
            self.assertEqual(css.read_bytes(), (build.PUBLIC / "style.css").read_bytes())

    def test_x86_pc_has_a_setup_guide_without_a_shop_listing_or_comparison(self):
        pages = build.render_pages(site_url="https://couchmix.gg/")
        home = pages[build.DIST / "index.html"]
        guide = pages[build.DIST / "devices/x86-64/index.html"]
        shop = pages[build.DIST / "devices/shop/index.html"]
        for page, root in (("index.html", ""), ("devices/index.html", "../"),
                           ("devices/guides/index.html", "../../")):
            self.assertIn(f'href="{root}devices/x86-64/">x86-64 PC</a>', pages[build.DIST / page])
        self.assertIn("https://couchmix.gg/devices/x86-64/", pages[build.DIST / "sitemap.xml"])
        self.assertNotIn('data-device="x86-64"', home)
        self.assertNotIn('data-models="x86-64"', shop)
        self.assertNotIn("?device=x86-64", guide)

        self.assertIn('data-copy="couchmix flash --board x86_64 --no-prepare"', guide)
        self.assertIn('couchmix-launcher-x86_64-*.img.xz', guide)
        self.assertIn('href="../../first-time-setup/#pair-controller"', guide)
        self.assertIn('href="../../first-time-setup/#tv-and-network"', guide)

    def test_mini_pcs_share_one_x86_guide(self):
        pages = build.render_pages()
        home = pages[build.DIST / "index.html"]
        guide = pages[build.DIST / "devices/x86-64/index.html"]
        self.assertIn('id="repair"', guide)
        tested = guide.split('<section id="tested"')[1]
        for slug, name in (("wo-we-h7", "wo-we H7"), ("minisforum-um780l-slim", "MINISFORUM UM780L Slim")):
            self.assertIn(f'href="../../devices/{slug}/">{name}</a>', tested)
            self.assertIn(f'href="devices/{slug}/">{name}</a>', home)
            details = pages[build.DIST / f"devices/{slug}/index.html"]
            self.assertIn(f"devices/{slug}/", pages[build.DIST / "sitemap.xml"])
            self.assertIn(f'href="../../devices/shop/?device={slug}"', details)
            self.assertIn('href="../../devices/x86-64/"', details)
            after_try_steps = details.split('<section id="try">')[1].split("</ol>")[1].split('class="manual-next"')[0]
            self.assertIn('href="../../terms/"', after_try_steps)
            self.assertNotIn('href="../../terms/"', details.split('<section id="try">')[1].split("<ol>")[0])
            self.assertNotIn("couchmix flash", details)
            self.assertNotIn(build.DIST / f"hardware/{slug}/index.html", pages)
            directory = pages[build.DIST / "devices/guides/index.html"]
            self.assertNotIn(f"devices/{slug}/", directory)

    def test_mini_pcs_have_their_own_shop_listings_and_tracked_offers(self):
        shop = build.render_pages()[build.DIST / "devices/shop/index.html"]
        tracked = {entry["item_slug"] for entry in refresh_offers.collect_tracked_entries()}
        for slug in ("wo-we-h7", "minisforum-um780l-slim"):
            with self.subTest(slug=slug):
                card = shop.split(f'data-models="{slug}"')[1].split("</article>")[0]
                self.assertIn('href="../../devices/x86-64/"', card)
                self.assertIn("Intermediate", card)
                self.assertIn(f"assets/{slug}.webp", card)
                self.assertIn(f"assets/{slug}-cutout.webp", shop)
                self.assertIn(slug, tracked)

    def test_um780l_slim_links_both_storage_options_at_us_retailers(self):
        shop = build.render_pages()[build.DIST / "devices/shop/index.html"]
        stores = shop.split('id="retailers-minisforum-um780l-slim"')[1].split("</ul>")[0]
        for domain, product_id, variant in (
            ("amazon.com", "B0HKJL7VG9", "16 GB / 500 GB"),
            ("amazon.com", "B0HKJ8VK39", "16 GB / 1 TB"),
            ("newegg.com", "2SW-002G-00151", "16 GB / 500 GB"),
            ("newegg.com", "2SW-002G-00152", "16 GB / 1 TB"),
        ):
            with self.subTest(product_id=product_id):
                row, = [li for li in stores.split("</li>") if f'/{product_id}"' in li]
                self.assertIn(f'href="https://www.{domain}/', row)
                self.assertIn('data-countries="US"', row)
                self.assertIn(variant, row)

    def test_odin_portal_routes_to_its_guide_and_handheld_setup(self):
        pages = build.render_pages()
        slug = "ayn-odin-2-portal"
        path = f"devices/{slug}/"
        home = pages[build.DIST / "index.html"]
        shop = pages[build.DIST / "devices/shop/index.html"]
        guide = pages[build.DIST / path / "index.html"]

        self.assertIn(f'href="{path}">AYN Odin 2 Portal</a>', home)
        self.assertNotIn('href="devices/ayn-odin-2/"', home)
        self.assertIn(f'data-models="{slug}"', shop)
        self.assertIn(f'href="../../{path}"', shop)
        self.assertIn(f'href="../../devices/shop/?device={slug}"', guide)
        self.assertEqual(guide.count('id="first-game"'), 1)
        self.assertIn('href="../../first-time-setup/#network"', guide)
        self.assertIn('id="network"', pages[build.DIST / "first-time-setup/index.html"])
        before_flash = guide.split('<h3 id="enter-fastboot">')[1].split('<h3 id="write-storage">')[0]
        self.assertIn("may no longer boot", before_flash)
        self.assertIn("warranty may not cover", before_flash)

    def test_odin_3_routes_to_its_guide_and_handheld_setup(self):
        pages = build.render_pages(site_url="https://couchmix.gg/")
        slug = "ayn-odin-3"
        path = f"devices/{slug}/"
        home = pages[build.DIST / "index.html"]
        shop = pages[build.DIST / "devices/shop/index.html"]
        guide = pages[build.DIST / path / "index.html"]

        self.assertIn(f'href="{path}">AYN Odin 3</a>', home)
        self.assertIn(f"https://couchmix.gg/{path}", pages[build.DIST / "sitemap.xml"])
        self.assertIn(f'data-models="{slug}"', shop)
        self.assertIn(f'href="../../{path}"', shop)
        self.assertIn(f'assets/{slug}-cutout.webp', shop)
        self.assertIn(f'href="../../devices/shop/?device={slug}"', guide)
        self.assertEqual(guide.count('id="first-game"'), 1)
        self.assertIn('href="../../first-time-setup/#network"', guide)
        before_flash = guide.split('<h3 id="enter-fastboot">')[1].split('<h3 id="write-storage">')[0]
        self.assertIn("bootloader", before_flash.lower())

    def test_orange_pi_6_guide_links_to_the_shop_and_wireless_installation(self):
        pages = build.render_pages(site_url="https://couchmix.gg/")
        slug = "orange-pi-6"
        path = f"devices/{slug}/"
        guide = pages[build.DIST / path / "index.html"]
        shop = pages[build.DIST / "devices/shop/index.html"]

        for page, root in (("index.html", ""), ("devices/index.html", "../"),
                           ("devices/guides/index.html", "../../")):
            self.assertIn(f'href="{root}{path}">Orange Pi 6</a>', pages[build.DIST / page])
        self.assertIn(f"https://couchmix.gg/{path}", pages[build.DIST / "sitemap.xml"])
        card = shop.split(f'data-models="{slug}"', 1)[1].split("</article>", 1)[0]
        self.assertIn(f'href="../../{path}"', card)
        self.assertIn("Advanced", card)
        self.assertIn(f'assets/{slug}-cutout.webp', shop)
        shop_url = f"../../devices/shop/?device={slug}"
        self.assertIn(f'href="{shop_url}">Shop this device', guide)
        self.assertIn(f'href="{shop_url}&amp;items=accessories#catalog"', guide)
        for part in ("a2-microsd", "intel-ax210", "opi6-100w-psu", "opi6-heatsink"):
            self.assertRegex(shop, rf'<article id="{part}" [^>]*data-models="[^"]*\b{slug}\b')
        assembly = guide.split('id="assemble"', 1)[1].split('id="write-card"', 1)[0]
        self.assertIn('href="https://www.youtube.com/watch?v=p4FyuwnyVnM&amp;t=84s"', assembly)
        self.assertIn('data-copy="couchmix flash --board opi6 --no-prepare"', guide)
        self.assertIn('data-copy="couchmix flash --repair --board opi6"', guide)
        self.assertIn("couchmix-launcher-opi6-*.img.xz", guide)
        self.assertIn("Settings → Network", guide)
        self.assertIn("Settings → Controllers", guide)
        self.assertIn("Pair a controller", guide)
        self.assertIn("OPI6BiosV0.8", guide)
        self.assertIn("Immortalis-G720 MC10", guide)


class SeoTests(unittest.TestCase):
    SITE_URL = "https://couchmix.gg/"

    @staticmethod
    def _extract_json_ld(html):
        match = re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
        assert match is not None, "Missing JSON-LD script block"
        return json.loads(match.group(1))

    @staticmethod
    def _graph_by_type(payload):
        by_type = {}

        def visit(node):
            if isinstance(node, dict):
                types = node.get("@type", [])
                for name in types if isinstance(types, list) else [types]:
                    by_type.setdefault(name, []).append(node)
                for child in node.values():
                    visit(child)
            elif isinstance(node, list):
                for child in node:
                    visit(child)

        visit(payload["@graph"])
        return by_type

    def test_default_site_url_and_all_indexable_pages_head_metadata(self):
        self.assertEqual(build.DEFAULT_SITE_URL, self.SITE_URL)
        pages = build.render_pages(site_url=self.SITE_URL)
        sitemap_root = ET.fromstring(pages[build.DIST / "sitemap.xml"])
        ns = {
            "sm": "http://www.sitemaps.org/schemas/sitemap/0.9",
            "image": "http://www.google.com/schemas/sitemap-image/1.1",
        }
        locs = [el.text for el in sitemap_root.findall("sm:url/sm:loc", ns)]
        self.assertEqual(len(locs), 18)
        modified = {item.findtext("sm:loc", namespaces=ns): item.findtext("sm:lastmod", namespaces=ns)
                    for item in sitemap_root.findall("sm:url", ns)}

        seen_titles = set()
        seen_descriptions = set()
        for url in locs:
            rel = url.removeprefix(self.SITE_URL)
            html_path = build.DIST / (rel + "index.html")
            html = pages[html_path]
            with self.subTest(url=url):
                self.assertTrue(html.startswith("<!doctype html>"))
                head = html.split("</head>", 1)[0]
                title = html_lib.unescape(re.search(r"<title>(.*?)</title>", head).group(1))
                desc = html_lib.unescape(re.search(r'<meta name="description" content="(.*?)">', head).group(1))
                self.assertLessEqual(len(title), 60, title)
                self.assertGreaterEqual(len(desc), 120, desc)
                self.assertLessEqual(len(desc), 160, desc)
                self.assertNotIn(title, seen_titles)
                self.assertNotIn(desc, seen_descriptions)
                seen_titles.add(title)
                seen_descriptions.add(desc)

                for required in (
                    f'<link rel="canonical" href="{url}">',
                    '<meta name="robots" content="index, follow, max-image-preview:large, max-snippet:-1, max-video-preview:-1">',
                    '<meta name="author" content="Weldloop LLC">',
                    '<meta name="application-name" content="Couchmix">',
                    'rel="manifest"',
                    'type="text/plain"',
                    'llms.txt',
                    '<meta property="og:site_name" content="Couchmix">',
                    '<meta property="og:locale" content="en_US">',
                    f'<meta property="og:url" content="{url}">',
                    '<meta property="og:image:type" content="image/png">',
                    '<meta name="twitter:card" content="summary_large_image">',
                    '<meta name="twitter:image:alt" content="Couchmix — A modern, open console for players and builders.">',
                ):
                    self.assertIn(required, head)

                payload = self._extract_json_ld(head)
                self.assertEqual(payload["@context"], "https://schema.org")
                by_type = self._graph_by_type(payload)
                for kind in ("WebPage", "CollectionPage", "HowTo", "TechArticle", "FAQPage"):
                    for node in by_type.get(kind, []):
                        self.assertEqual(node["dateModified"], modified[url])
                        changed = date.fromisoformat(modified[url])
                        if "datePublished" in node:
                            self.assertLessEqual(date.fromisoformat(node["datePublished"]), changed)
                for kind in ("Dataset", "SoftwareApplication"):
                    for node in by_type.get(kind, []):
                        self.assertEqual(node["dateModified"], modified[url])
                for product in by_type.get("Product", []):
                    self.assertIn("offers", product, url)
                self.assertIn("Organization", by_type)
                self.assertIn("WebSite", by_type)
                self.assertTrue("WebPage" in by_type or "CollectionPage" in by_type)
                org = by_type["Organization"][0]
                self.assertEqual(org["legalName"], "Weldloop LLC")
                self.assertEqual(org["logo"]["url"], f"{self.SITE_URL}assets/apple-touch-icon.png")
                self.assertCountEqual(org["sameAs"], [
                    "https://github.com/couchmix/couchmix",
                    build.DEVELOPER_URL,
                    build.DISCORD_INVITE_URL,
                ])
                if url != self.SITE_URL:
                    self.assertIn("BreadcrumbList", by_type)
                    crumbs = by_type["BreadcrumbList"][0]["itemListElement"]
                    self.assertEqual(crumbs[0]["item"], self.SITE_URL)
                    self.assertEqual(crumbs[-1]["item"], url)

    def test_homepage_software_application_schema(self):
        pages = build.render_pages(site_url=self.SITE_URL)
        payload = self._extract_json_ld(pages[build.DIST / "index.html"])
        by_type = self._graph_by_type(payload)
        software = by_type["SoftwareApplication"][0]
        self.assertIs(software, by_type["SoftwareSourceCode"][0])
        self.assertEqual(software["codeRepository"], "https://github.com/couchmix/couchmix")
        self.assertEqual(software["name"], "Couchmix")
        self.assertTrue(software["isAccessibleForFree"])
        self.assertEqual(software["offers"]["price"], "0")
        self.assertEqual(software["offers"]["priceCurrency"], "USD")
        self.assertIn("Debian Linux", software["operatingSystem"])
        self.assertEqual(software["license"], "https://github.com/couchmix/couchmix/blob/main/LICENSE")
        self.assertGreaterEqual(len(software["featureList"]), 6)
        self.assertEqual(by_type["ItemList"][0]["numberOfItems"], 7)

    def test_guide_pages_emit_tech_article_howto_and_faq_schema(self):
        pages = build.render_pages(site_url=self.SITE_URL)
        for device in build.load_devices():
            if "guide" not in device:
                continue
            slug = device["slug"]
            html = pages[build.DIST / f"devices/{slug}/index.html"]
            with self.subTest(slug=slug):
                self.assertIn(f'Set up your <br>{device["full_name"]}', html)
                self.assertIn('<meta property="article:section" content="Setup Guides">', html)
                payload = self._extract_json_ld(html)
                by_type = self._graph_by_type(payload)
                self.assertIn("TechArticle", by_type)
                howto = by_type["HowTo"][0]
                self.assertRegex(howto["totalTime"], r"^PT\d+M$")
                self.assertGreaterEqual(len(howto["supply"]), 4)
                tools = [t["name"] for t in howto["tool"]]
                self.assertIn("Couchmix CLI", tools)
                self.assertGreaterEqual(len(howto["step"]), 3)
                for step in howto["step"]:
                    self.assertIn("#", step["url"])
                    anchor = step["url"].split("#", 1)[1]
                    self.assertIn(f'id="{anchor}"', html)
                    self.assertNotIn("https:// couchmix", step["text"])
                    self.assertNotIn("install.ps1.\\", step["text"])
                faq = by_type["FAQPage"][0]
                self.assertGreaterEqual(len(faq["mainEntity"]), 3)
                if slug == "x86-64":
                    self.assertNotIn("estimatedCost", howto)
                    questions = [q["name"] for q in faq["mainEntity"]]
                    self.assertIn("How do I check my PC in Windows?", questions)
                else:
                    self.assertEqual(howto["estimatedCost"]["currency"], "USD")

    def test_shop_keeps_retailer_prices_in_the_page_and_feed_only(self):
        quotes = build.load_offers()
        key = refresh_offers.offer_key("device", "raspberry-pi-5", "Adafruit", "4 GB")
        quotes["offers"][key] = {"price": 123.45, "currency": "USD", "price_usd": 123.45}
        with mock.patch.object(build, "load_offers", return_value=quotes):
            pages = build.render_pages(site_url=self.SITE_URL)
        shop_html = pages[build.DIST / "devices/shop/index.html"]
        self.assertIn('data-listed-price="$123.45"', shop_html)
        feed = json.loads(pages[build.DIST / "data/offers.json"])
        self.assertTrue(any(row["retailer"] == "Adafruit" and row["price"] == 123.45
                            for row in feed["offers"]))
        by_type = self._graph_by_type(self._extract_json_ld(shop_html))
        for kind in ("Product", "Offer", "AggregateOffer"):
            self.assertNotIn(kind, by_type.keys())

    def test_shop_device_catalog_and_descriptive_alt_text(self):
        pages = build.render_pages(site_url=self.SITE_URL)
        shop_html = pages[build.DIST / "devices/shop/index.html"]
        payload = self._extract_json_ld(shop_html)
        by_type = self._graph_by_type(payload)
        devices = [d for d in build.load_devices() if "shop" in d]
        catalog = next(n for n in by_type["ItemList"] if n["@id"].endswith("#device-catalog"))
        self.assertEqual(by_type["CollectionPage"][0]["mainEntity"]["@id"], catalog["@id"])
        self.assertEqual(catalog["numberOfItems"], len(devices))
        for device, entry in zip(devices, catalog["itemListElement"], strict=True):
            item = entry["item"]
            slug = device["slug"]
            self.assertEqual(item["@type"], "Thing")
            self.assertNotIn("offers", item)
            self.assertEqual(item["name"], device["shop"].get("title", device["full_name"]))
            self.assertEqual(item["image"], f"{self.SITE_URL}assets/{device['shop']['photo']['file']}")
            self.assertIn(device["arch"], item["description"])
            route = f"shop/?device={slug}" if "guide" in device else f"{slug}/"
            self.assertEqual(item["url"], f"{self.SITE_URL}devices/{route}")

        product_imgs = re.findall(r'<div class="shop-photo">\s*<img\s+([^>]+)>', shop_html)
        self.assertEqual(len(product_imgs), len(devices))
        for attrs in product_imgs:
            alt = re.search(r'alt="([^"]*)"', attrs)
            self.assertIsNotNone(alt)
            self.assertTrue(alt.group(1).strip(), f"Empty shop photo alt: {attrs}")

    def test_first_time_setup_schema_and_controller_alts(self):
        pages = build.render_pages(site_url=self.SITE_URL)
        html = pages[build.DIST / "first-time-setup/index.html"]
        payload = self._extract_json_ld(html)
        by_type = self._graph_by_type(payload)
        howto = by_type["HowTo"][0]
        question, = by_type["FAQPage"][0]["mainEntity"]
        self.assertEqual(question["name"], "Starting a PC from USB?")
        self.assertIn("leaves the internal drive untouched", question["acceptedAnswer"]["text"])
        self.assertEqual(len(howto["step"]), 4)
        self.assertEqual(len(howto["step"][0]["image"]), 3)
        for controller in ("Nintendo Switch Pro Controller", "Xbox Wireless Controller", "PlayStation DualSense"):
            self.assertRegex(html, rf'alt="[^"]*{re.escape(controller)}[^"]*"')

    def test_mirrors_cover_the_sitemap_and_preserve_commands_and_test_results(self):
        base = "https://example.org/preview/"
        pages = build.render_pages(site_url=base)
        index = pages[build.DIST / "llms.txt"]
        full = pages[build.DIST / "llms-full.txt"]
        self.assertLess(len(full.encode()), 192 * 1024)
        sitemap = ET.fromstring(pages[build.DIST / "sitemap.xml"])
        urls = [el.findtext("{*}loc") for el in sitemap]
        for url in urls:
            with self.subTest(url=url):
                path = build.DIST / url.removeprefix(base)
                mirror = pages[path / "index.md"]
                self.assertIn(f'rel="alternate" type="text/markdown" href="{url}index.md"', pages[path / "index.html"])
                self.assertIn(f"({url}index.md)", index)
                self.assertIn(f"[Source]({url})", mirror)
                self.assertEqual(full.count(mirror), 1)
                self.assertNotRegex(mirror, r"<(?:script|svg|button|nav)\b")
                for link in re.findall(r"\]\(([^\s)]+)\)", mirror):
                    self.assertEqual(urlsplit(link).scheme, "https", link)
                    if link.startswith(base):
                        route = urlsplit(link.removeprefix(base)).path
                        if route.endswith("/") or not route:
                            target = pages[build.DIST / route / "index.html"]
                            if anchor := urlsplit(link).fragment:
                                self.assertIn(f'id="{anchor}"', target, link)
        self.assertEqual(sum(path.suffix == ".md" for path in pages), len(urls))
        # Every indexable page must be reachable from "/" via HTML <a> links (no orphan islands).
        from urllib.parse import urljoin
        reachable = {base}
        queue = [base]
        while queue:
            current = queue.pop()
            rel = current.removeprefix(base)
            html = pages[build.DIST / rel / "index.html"]
            for href in re.findall(r'<a\b[^>]*\bhref="([^"]+)"', html):
                target = urljoin(current, href).split("#", 1)[0].split("?", 1)[0]
                if target in urls and target not in reachable:
                    reachable.add(target)
                    queue.append(target)
        self.assertEqual(reachable, set(urls), f"Unreachable orphan pages: {sorted(set(urls) - reachable)}")
        self.assertNotIn("/report/", index + full)
        pi = pages[build.DIST / "devices/raspberry-pi-5/index.md"]
        for expected in ("## Tested hardware", "16 KiB kernel pages", "Vulkan 1.3", "## Troubleshooting",
                         "Raspberry Pi Imager", "curl -fsSL https://couchmix.gg/install.sh | sh",
                         "install.ps1\n.\\install.ps1", "couchmix flash --repair --board pi5"):
            self.assertIn(expected, pi)
        self.assertIn("| Single-board computer |", pages[build.DIST / "devices/guides/index.md"])
        self.assertIn("| Handheld |", pages[build.DIST / "devices/guides/index.md"])
        home_md = pages[build.DIST / "index.md"]
        for expected in ("A modern, open console for players and builders.",
                         "Bring your own device or find one that fits your budget.",
                         f"[Find your device]({base}devices/)"):
            self.assertIn(expected, home_md)
        plain = build.PageContent(
            '<html><head><title>T</title><meta name="description" content="D"></head>'
            '<body><main><pre>bare</pre><pre><code>untyped</code></pre></main></body></html>',
            "https://example.org/",
        ).markdown()
        self.assertIn("bare", plain)
        self.assertIn("untyped", plain)

    def test_faq_matches_disclosures_and_feeds_match_the_catalog(self):
        pages = build.render_pages()
        faq = pages[build.DIST / "faq/index.html"]
        questions = self._graph_by_type(self._extract_json_ld(faq))["FAQPage"][0]["mainEntity"]
        self.assertEqual([q["name"] for q in questions],
                         [html_lib.unescape(q) for q in re.findall("<summary>(.*?)</summary>", faq)])
        self.assertGreaterEqual(len(questions), 10)
        for route, name in (("", "devices"), ("devices/shop/", "offers")):
            nodes = self._graph_by_type(self._extract_json_ld(pages[build.DIST / route / "index.html"]))
            self.assertEqual(nodes["Dataset"][0]["distribution"]["contentUrl"], f"{self.SITE_URL}data/{name}.json")
        devices, offers = [json.loads(pages[build.DIST / "data" / f"{name}.json"]) for name in ("devices", "offers")]
        targets = {item["slug"]: item for item in devices["devices"]}
        self.assertEqual(set(targets), {d["slug"] for d in build.load_devices() if "guide_slug" in d})
        self.assertTrue(all("guide_url" not in item for item in devices["comparison_only"]))
        self.assertIn("16 KiB", targets["raspberry-pi-5"]["tested"]["SoC & CPU"])
        self.assertEqual(targets["wo-we-h7"]["guide_url"], self.SITE_URL + "devices/x86-64/")
        self.assertEqual(offers["checked_at"], build.load_offers()["updated_at"])
        for feed in (devices, offers):
            self.assertRegex(feed["updated_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertGreaterEqual(devices["updated_at"], offers["updated_at"])
        self.assertTrue(offers["offers"])
        self.assertTrue(all(r["device"] in targets and r["markets"] for r in offers["offers"]))
        acc_list = next(n for n in nodes["ItemList"] if n["@id"].endswith("#accessories-catalog"))
        self.assertEqual(acc_list["numberOfItems"], len(devices["accessories"]))
        for accessory, entry in zip(devices["accessories"], acc_list["itemListElement"]):
            item = entry["item"]
            self.assertEqual(item["@type"], "Thing")
            self.assertEqual(item["name"], accessory["name"])
            for slug in accessory["devices"]:
                self.assertIn(targets[slug]["name"], item["description"])
        for slug in ("wo-we-h7", "minisforum-um780l-slim"):
            dev_nodes = self._graph_by_type(self._extract_json_ld(pages[build.DIST / f"devices/{slug}/index.html"]))
            self.assertIn("TechArticle", dev_nodes)
            self.assertNotIn("Product", dev_nodes)

    def test_an_unavailable_quote_does_not_turn_an_estimate_into_an_offer(self):
        empty = build.load_offers()
        empty.update(offers={}, updated_at=None)
        with mock.patch.object(build, "load_offers", return_value=empty):
            pages = build.render_pages()
        html = pages[build.DIST / "devices/shop/index.html"]
        self.assertNotIn('id="price-note"', html)
        self.assertIn("doesn’t sell or warrant", html)
        self.assertIn('href="../../terms/#third-party"', html)
        shop = self._graph_by_type(self._extract_json_ld(html))
        self.assertNotIn("Product", shop)
        catalog = next(n for n in shop["ItemList"] if n["@id"].endswith("#device-catalog"))
        for entry in catalog["itemListElement"]:
            self.assertEqual(entry["item"]["@type"], "Thing")
            self.assertNotIn("offers", entry["item"])
        feed = json.loads(pages[build.DIST / "data/offers.json"])
        self.assertTrue(all(item["price"] is None for item in feed["offers"]))

    def test_image_sitemap_llms_txt_and_web_manifest(self):
        pages = build.render_pages(site_url=self.SITE_URL)
        sitemap = pages[build.DIST / "sitemap.xml"]
        root = ET.fromstring(sitemap)
        ns = {
            "sm": "http://www.sitemaps.org/schemas/sitemap/0.9",
            "image": "http://www.google.com/schemas/sitemap-image/1.1",
        }
        image_locs = [el.text for el in root.findall("sm:url/image:image/image:loc", ns)]
        self.assertGreaterEqual(len(image_locs), 15)
        for img_url in image_locs:
            self.assertTrue(img_url.startswith(self.SITE_URL))
            rel = img_url.removeprefix(self.SITE_URL)
            self.assertTrue((build.PUBLIC / rel).is_file(), f"Missing sitemap image: {rel}")

        for excluded in ("/discord/", "/report/", "/developers/", "/hardware/"):
            self.assertNotIn(excluded, sitemap)

        robots = pages[build.DIST / "robots.txt"]
        self.assertIn(f"Sitemap: {self.SITE_URL}sitemap.xml", robots)
        rules = RobotFileParser()
        rules.parse(robots.splitlines())
        for bot in ("Googlebot", "bingbot"):
            self.assertTrue(rules.can_fetch(bot, self.SITE_URL + "report/"))
        for bot in ("GenericBot", "OAI-SearchBot", "ChatGPT-User", "ClaudeBot", "PerplexityBot"):
            self.assertTrue(rules.can_fetch(bot, self.SITE_URL + "llms-full.txt"))
            self.assertFalse(rules.can_fetch(bot, self.SITE_URL + "report/"))

        llms = pages[build.DIST / "llms.txt"]
        self.assertTrue(llms.startswith("# Couchmix\n"))
        for expected in (
            f"{self.SITE_URL}devices/raspberry-pi-5/",
            f"{self.SITE_URL}devices/rock-5c/",
            f"{self.SITE_URL}devices/orange-pi-5b/",
            f"{self.SITE_URL}devices/orange-pi-6/",
            f"{self.SITE_URL}devices/x86-64/",
            f"{self.SITE_URL}devices/ayn-odin-2-portal/",
            f"{self.SITE_URL}devices/ayn-odin-3/",
            f"{self.SITE_URL}devices/shop/",
            f"{self.SITE_URL}first-time-setup/",
            "https://developer.couchmix.gg/docs/",
            "Godot",
        ):
            self.assertIn(expected, llms)

        manifest = json.loads((build.PUBLIC / "site.webmanifest").read_text(encoding="utf-8"))
        self.assertEqual(manifest["name"], "Couchmix")
        for icon in manifest["icons"]:
            self.assertTrue((build.PUBLIC / icon["src"]).is_file(), f"Missing manifest icon: {icon['src']}")


if __name__ == "__main__":
    unittest.main()
