"""Check the static site after npm run build, without a web server."""

from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit
from xml.etree import ElementTree

DIST = Path(__file__).resolve().parent / "dist"
ORIGIN = "https://developer.couchmix.gg"


class Page(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.ids = set()
        self.links = set()
        self.commands = set()
        self.canonical = None
        self.in_body = False
        self.body_stylesheets = set()
        self.feed(path.read_text(encoding="utf-8"))
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "body":
            self.in_body = True
        if self.in_body and tag == "link" and attrs.get("rel") == "stylesheet":
            self.body_stylesheets.add(attrs["href"])
        if "id" in attrs:
            self.ids.add(attrs["id"])
        if attrs.get("rel") == "canonical":
            self.canonical = attrs.get("href")
        if tag == "button" and "data-code" in attrs:
            self.commands.add(attrs["data-code"])
        if attrs.get("property") == "og:image" or attrs.get("name") == "twitter:image":
            self.links.add(attrs["content"])
        for key in ("href", "src"):
            if key in attrs:
                self.links.add(attrs[key])


def check():
    assert (DIST / "CNAME").read_text().strip() == urlsplit(ORIGIN).hostname, "Incorrect Pages domain"
    pages = {"/" + path.relative_to(DIST).as_posix().removesuffix("index.html"): Page(path)
             for path in DIST.rglob("index.html")}
    sitemap = ElementTree.parse(DIST / "sitemap-0.xml")
    indexed = {node.text for node in sitemap.iterfind(".//{*}loc")}
    assert indexed == {ORIGIN + path for path in pages}, "Sitemap and site pages differ"
    home = pages["/"]
    assert not home.body_stylesheets, f"Stylesheets interrupt landing page rendering: {home.body_stylesheets}"
    assert "/docs/" in pages and "/docs/" in home.links
    assert "https://couchmix.gg/privacy/" in home.links, "Missing Privacy link on landing page"
    assert "https://couchmix.gg/privacy/" in pages["/docs/"].links, "Missing Privacy link in docs footer"
    assert "curl -fsSL https://couchmix.gg/install.sh | sh" in home.commands, "Missing install command"
    assert {"prompt", "copy-prompt"} <= home.ids, "Missing copyable AI prompt"
    assert (DIST / "pagefind/pagefind-entry.json").is_file(), "Search index missing"

    errors = []
    svg_ids = {}
    for path, page in pages.items():
        if page.canonical != ORIGIN + path:
            errors.append(f"{path} has canonical URL {page.canonical}")
        if path not in pages["/docs/"].links:
            errors.append(f"{path} is missing from the docs navigation")
        for link in sorted(page.links):
            url = urlsplit(urljoin(ORIGIN + path, link))
            if url.netloc != "developer.couchmix.gg":
                continue
            target = unquote(url.path)
            if target in pages:
                if url.fragment and unquote(url.fragment) not in pages[target].ids:
                    errors.append(f"{path} links to missing section {link}")
            elif not (DIST / target.lstrip("/")).is_file():
                errors.append(f"{path} links to missing file {link}")
            elif target.endswith(".svg") and url.fragment:
                if target not in svg_ids:
                    svg = ElementTree.parse(DIST / target.lstrip("/"))
                    svg_ids[target] = {node.get("id") for node in svg.iter()}
                if unquote(url.fragment) not in svg_ids[target]:
                    errors.append(f"{path} references missing SVG element {link}")
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"Checked {len(pages)} pages, links, section IDs, sitemap and search index.")


if __name__ == "__main__":
    check()
