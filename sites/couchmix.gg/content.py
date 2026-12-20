"""Build plain-text views from the same HTML and catalog used by visitors."""

from collections import defaultdict
from datetime import datetime, timezone
from itertools import takewhile
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from markdownify import MarkdownConverter

ROOT = Path(__file__).resolve().parent


def _git(*args):
    try:
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True,
                                       stderr=subprocess.DEVNULL).splitlines()
    except (FileNotFoundError, subprocess.CalledProcessError):
        return []


def stable_version():
    tags = _git("tag", "--merged", "HEAD", "--sort=-version:refname", "--list", "v*")
    return next((tag for tag in tags if re.fullmatch(r"v\d+\.\d+\.\d+", tag)), None)


class History:
    """Use content changes, never the build clock, as freshness signals."""

    def __init__(self):
        self.changes = defaultdict(list)
        self.shallow = _git("rev-parse", "--is-shallow-repository") == ["true"]
        history = _git("log", "--relative", "--no-renames", "--format=@%ct", "--name-only", "--",
                       "templates", "devices.toml", "shop.toml")
        for line in history:
            if line.startswith("@"):
                date = self._timestamp(int(line[1:]))
            elif line:
                self.changes[line].append(date)

    @staticmethod
    def _timestamp(seconds):
        return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def latest(self, name):
        if dates := self.changes.get(name):
            return max(dates)
        # Untracked pages and source archives have no git history.
        return self._timestamp((ROOT / name).stat().st_mtime)

    def dates(self, page, template, offers_updated):
        path = "templates/" + template
        dates = [self.latest(path)]
        if page in ("home", "devices", "directory", "shop", "guide", "device"):
            dates.append(self.latest("devices.toml"))
        if page == "guide":
            dates.append(self.latest("templates/guide.html.j2"))
        if page == "shop":
            dates.append(self.latest("shop.toml"))
        if page in ("home", "shop") and offers_updated:
            dates.append(offers_updated)
        result = {"dateModified": max(dates)[:10]}
        if not self.shallow and self.changes.get(path):
            result["datePublished"] = min(self.changes[path])[:10]
        return result


def _text(tag):
    # Highlighted commands are split into many adjacent spans.
    return " ".join(tag.get_text().split())


def _code_language(pre):
    code = pre.find("code")
    if not code:
        return ""
    for cls in code.get("class") or ():
        if cls.startswith("language-"):
            return cls.removeprefix("language-")
    return ""


class PageContent:
    def __init__(self, html, url):
        self.url = url
        self.doc = doc = BeautifulSoup(html, "html.parser")
        self.title = _text(doc.title)
        self.description = doc.find("meta", attrs={"name": "description"})["content"]
        self.main = main = doc.main
        hero = doc.select_one(".hero-stage section.hero")
        if hero and hero.find_parent("main") is None:
            if hero_h1 := hero.find("h1"):
                hero_h1.name = "h2"
            main.insert(0, hero.extract())
        for button in main.select(".device-type-button"):
            button.replace_with(button.img["alt"])
        for panel in main.select('[role="tabpanel"][aria-labelledby]'):
            label = doc.find(id=panel["aria-labelledby"])
            if label:
                heading = doc.new_tag("h4")
                heading.string = _text(label)
                panel.insert_before(heading)
        for tag in main.select("script, style, svg, noscript, .manual-contents, .manual-tabs, "
                               ".code-block__head, .byoh-controls, .byoh-legend, #hw-chart, "
                               ".playtest-editor, form, #shop-empty, button, [aria-hidden=true]:not(.sr-only)"):
            tag.decompose()
        for tag in main.select(".part-name, figcaption strong, .setup-difficulty, .shop-store-price"):
            tag.insert_after(" ")
        for link in main.select("a[href]"):
            link["href"] = urljoin(url, link["href"])
        self.supplies = [_text(tag) for tag in main.select(".manual-parts .part-name")]
        setup = main.select_one("section#setup")
        self.setup_text = _text(setup) if setup else ""
        self.setup_steps = list(self._steps())
        self.faqs = []
        for item in main.select("#troubleshooting details, #accessories details, details.manual-disclosure"):
            question = _text(item.summary)
            answer = " ".join(_text(tag) for tag in item.summary.find_next_siblings())
            if answer and (question.endswith("?") or item.find_parent(id="troubleshooting")):
                self.faqs.append((question, answer))
        self.tested = {_text(row.th): _text(row.td) for row in main.select("#tested .tested-table tr")}

    def _steps(self):
        for heading in self.main.select("section#setup > h3, main#setup .manual-body > section > h2"):
            parts = takewhile(lambda t: t.name != heading.name, heading.find_next_siblings())
            text = " ".join(_text(t) for t in parts if "manual-next" not in t.get("class", []))
            images = []
            if heading.name == "h2":
                for img in heading.parent.select("img[src]"):
                    images.append({"url": urljoin(self.url, img["src"].split("?")[0]),
                                   "width": int(img["width"]), "height": int(img["height"]),
                                   "caption": img.get("alt", "")})
            yield {"id": heading.get("id", heading.parent.get("id")),
                   "name": re.sub(r"^\d+\.\s*", "", _text(heading)),
                   "text": " ".join(text.split()), "images": images}

    def markdown(self):
        """Convert the content only. Keep alternate install methods and closed disclosures."""
        main = self.main
        for tag in main.select("img"):
            if tag.get("alt") and tag.find_parent("figure"):
                tag["src"] = urljoin(self.url, tag["src"].split("?")[0])
            elif tag.find_parent(id="support-creators"):
                tag.find_parent(id="support-creators").append(tag["alt"])
                tag.decompose()
            else:
                tag.decompose()
        for table in main.select(".tested-table, .shop-specs table"):
            header = self.doc.new_tag("thead")
            row = self.doc.new_tag("tr")
            for label in ("Property", "Value"):
                cell = self.doc.new_tag("th")
                cell.string = label
                row.append(cell)
            header.append(row)
            table.tbody.insert_before(header)
        for tag in main.select("summary"):
            if not tag.find("h2"):
                tag.name = "h4" if tag.find_parent(id="setup") else "h3"
        for tag in main.select("h1, .shop-flags, .shop-part .sr-only, .shop-actions .sr-only"):
            tag.decompose()
        for tag in main.select("br"):
            # Markdown table rows must fit on one line. Keep their entries distinct.
            tag.replace_with(" · " if tag.find_parent("td") else " ")
        for tag in main.select(".shop-stores li"):
            tag.a.string = " ".join(tag.a.stripped_strings)
            tag.a.insert_after(" (" + ", ".join(tag["data-countries"].split()) + ")")
        for tag in main.select("a:has(h2)"):
            # Card links wrap a whole heading. Keep the link inside the Markdown heading.
            heading = tag.h2.extract()
            link = self.doc.new_tag("a", href=tag["href"])
            link.string = _text(heading)
            heading.clear()
            heading.append(link)
            tag.replace_with(heading)
        for tag in main.select(".engine-group"):
            tag.p.insert_before(tag["aria-label"] + " ")
        for tag in main.select(".manual-facts, .manual-parts"):
            for item in tag.find_all("div", recursive=False):
                item.dt.name = "strong"
                item.strong.insert_after(" ")
                item.name = "li"
                for value in item.find_all("dd"):
                    value.insert_after(" ")
                    value.unwrap()
            tag.name = "ul"
        converter = MarkdownConverter(heading_style="ATX", bullets="-", escape_underscores=False,
                                      code_language_callback=_code_language)
        body = re.sub(r"\n{3,}", "\n\n", converter.convert_soup(main).strip())
        return f"# {self.title}\n\n> {self.description}\n\n[Source]({self.url})\n\n{body}\n"


def render_feeds(site_url, devices, shop, offers, tested, updated_at):
    """Keep estimates separate from observed prices, and reference consoles from install targets."""
    hardware, retailers = [], []
    for device in devices:
        slug = device["slug"]
        item = {key: device[key] for key in ("slug", "name", "full_name", "type", "arch", "tier", "specs")}
        for key in ("gpu_tier", "cpu_tier"):
            if key in device:
                item[key] = device[key]
        if "comparison" in device:
            item["specs"] = dict(item["specs"], price=device["comparison"]["price"])
        if "guide_slug" in device:
            item["url"] = f"{site_url}devices/{slug}/"
            item["guide_url"] = f"{site_url}devices/{device['guide_slug']}/"
            if "guide" in device:
                item["setup"] = {key: device["guide"][key] for key in ("board", "setup_time", "setup_cost", "difficulty")}
            if tested.get(slug):
                item["tested"] = tested[slug]
        if "shop" in device:
            listing = device["shop"]
            item["configuration"] = listing.get("configuration")
            item["estimate_usd"] = listing["effective_price_usd"]
            for store in listing["resolved_retailers"]:
                price = store["offer"] or {}
                retailers.append({
                    "device": slug, "retailer": store["retailer"], "url": store["url"],
                    "variant": store["variant"], "markets": shop["stores"][store["retailer"]],
                    **{key: price.get(key) for key in ("price", "currency", "price_usd", "availability", "checked_at", "source")},
                })
        hardware.append(item)
    for name, data in (
        ("devices", {"devices": [d for d in hardware if "guide_url" in d],
                     "comparison_only": [d for d in hardware if "guide_url" not in d],
                     "accessories": shop["accessories"]}),
        ("offers", {"checked_at": offers.get("updated_at"), "fx_usd": offers["fx_usd"], "offers": retailers}),
    ):
        yield f"data/{name}.json", json.dumps({"schema_version": 1, "updated_at": updated_at[name], **data},
                                            indent=2, ensure_ascii=False) + "\n"
