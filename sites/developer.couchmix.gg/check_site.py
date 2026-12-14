"""Check the static site after npm run build, without a web server."""

from datetime import datetime
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.parse import unquote, urljoin, urlsplit
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree

DIST = Path(__file__).resolve().parent / "dist"
ORIGIN = "https://developer.couchmix.gg"
DIRECTORY_ONLY = {"/markdown/"}


class Page(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.ids = set()
        self.links = set()
        self.a_links = set()
        self.commands = set()
        self.canonical = None
        self.alternates = {}
        self.copy_paths = set()
        self.json_ld = None
        self.in_json_ld = False
        self.pagefind = False
        self.in_body = False
        self.body_stylesheets = set()
        self.feed(path.read_text(encoding="utf-8"))
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and attrs.get("type") == "application/ld+json":
            self.in_json_ld = True
        if tag == "main":
            self.pagefind = "data-pagefind-body" in attrs
        if tag == "button" and "data-copy" in attrs:
            self.copy_paths.add(attrs["data-copy"])
        if tag == "link" and attrs.get("rel") == "alternate":
            self.alternates[attrs["type"]] = attrs["href"]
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
        if tag == "a" and "href" in attrs:
            self.a_links.add(attrs["href"])

    def handle_data(self, text):
        if self.in_json_ld:
            assert self.json_ld is None, "Expected one JSON-LD graph per page"
            self.json_ld = json.loads(text)

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_json_ld = False


def check_resources(pages, indexed):
    index = (DIST / "llms.txt").read_text()
    manual = (DIST / "llms-full.txt").read_text()
    assert index.startswith("# Couchmix Developers\n\n> ")
    assert len(manual.encode()) <= 256 * 1024, "Revisit the single-request manual budget"
    assert not re.search(r"^(?:import |:::|<Install|title: |description: )", manual, re.M), "Unexpanded MDX or frontmatter"
    skill = (DIST / "skill.md").read_text()
    assert skill == (DIST.parent / "skills/couchmix/SKILL.md").read_text()
    for schema in ("couchmix", "couchmix-dev"):
        path = f"/schemas/{schema}.schema.json"
        assert ORIGIN + path in index
        content = (DIST / path[1:]).read_bytes()
        pinned = f"/schemas/v1/{schema}.schema.json"
        assert json.loads(content)["$id"] == ORIGIN + pinned
        assert (DIST / pinned[1:]).read_bytes() == content

    robots = RobotFileParser()
    robots.parse((DIST / "robots.txt").read_text().splitlines())
    assert robots.site_maps() == [ORIGIN + "/sitemap-index.xml"]
    for bot in ("OAI-SearchBot", "PerplexityBot", "Claude-SearchBot", "Googlebot"):
        assert robots.can_fetch(bot, ORIGIN + "/llms.txt"), bot

    for path, page in pages.items():
        url = ORIGIN + path
        mirror = path.rstrip("/") + ".md" if path != "/" else "/index.md"
        assert page.alternates.get("text/markdown") == ORIGIN + mirror, path
        assert page.alternates.get("text/plain") == ORIGIN + "/llms.txt", path
        assert page.json_ld and page.json_ld["@context"] == "https://schema.org", path
        nodes = {node["@id"]: node for node in page.json_ld["@graph"]}
        node = nodes[url + "#page"]
        assert node["url"] == url and node["dateModified"] == indexed[url], path
        assert node["about"]["@id"] == "https://couchmix.gg/#software", path
        software = nodes["https://couchmix.gg/#software"]
        assert software.get("applicationCategory") == "GameApplication", path
        assert software.get("offers", {}).get("price") == "0", path
        assert node["publisher"]["@id"] == "https://couchmix.gg/#organization", path
        assert nodes[node["breadcrumb"]["@id"]]["itemListElement"][-1]["item"] == url, path
        modified = datetime.fromisoformat(node["dateModified"].replace("Z", "+00:00"))
        if "datePublished" in node:
            assert datetime.fromisoformat(node["datePublished"].replace("Z", "+00:00")) <= modified, path
        if path.startswith("/docs/"):
            assert "TechArticle" in node["@type"], path
            assert page.pagefind == (path not in DIRECTORY_ONLY), path

        markdown = (DIST / mirror[1:]).read_text()
        assert markdown.startswith(f"# {node['name']}\n") and f"[Source]({url})" in markdown, path
        if path != "/markdown/":
            assert ORIGIN + mirror in index and manual.count(markdown) == 1, path
            assert mirror in pages["/markdown/"].copy_paths, path
            assert node["description"] in markdown and indexed[url][:10] in markdown, path
        if path in {"/", "/docs/", "/docs/start/install/"}:
            for command in ("curl -fsSL https://couchmix.gg/install.sh | sh", "-OutFile install.ps1\n.\\install.ps1"):
                assert command in markdown, path
    # Reuse the normal link and fragment checker for the portable documents.
    for link in re.findall(r"\]\(([^)\s]+)\)", index + manual + skill):
        assert urlsplit(link).scheme == "https", f"Non-portable link: {link}"
        pages["/markdown/"].links.add(link)


def check():
    assert (DIST / "CNAME").read_text().strip() == urlsplit(ORIGIN).hostname, "Incorrect Pages domain"
    pages = {"/" + path.relative_to(DIST).as_posix().removesuffix("index.html"): Page(path)
             for path in DIST.rglob("index.html")}
    sitemap = ElementTree.parse(DIST / "sitemap-0.xml")
    indexed = {node.findtext("{*}loc"): node.findtext("{*}lastmod") for node in sitemap.iterfind("{*}url")}
    assert set(indexed) == {ORIGIN + path for path in pages}, "Sitemap and site pages differ"
    check_resources(pages, indexed)
    home = pages["/"]
    assert not home.body_stylesheets, f"Stylesheets interrupt landing page rendering: {home.body_stylesheets}"
    assert "/docs/" in pages and "/docs/" in home.a_links
    assert "/markdown/" in home.a_links and "/markdown/" in pages["/docs/"].a_links
    assert "/llms.txt" in home.a_links
    assert "https://couchmix.gg/privacy/" in home.links, "Missing Privacy link on landing page"
    assert "https://couchmix.gg/privacy/" in pages["/docs/"].links, "Missing Privacy link in docs footer"
    # Verify every sitemap page is reachable from "/" via HTML <a> links (no orphan pages).
    reachable = {"/"}
    queue = ["/"]
    while queue:
        cur = queue.pop()
        for link in pages[cur].a_links:
            url = urlsplit(urljoin(ORIGIN + cur, link))
            if url.netloc == "developer.couchmix.gg" and url.path in pages and url.path not in reachable:
                reachable.add(url.path)
                queue.append(url.path)
    assert reachable == set(pages), f"Unreachable orphan pages: {sorted(set(pages) - reachable)}"
    assert "curl -fsSL https://couchmix.gg/install.sh | sh" in home.commands, "Missing install command"
    assert {"prompt", "copy-prompt"} <= home.ids, "Missing copyable AI prompt"
    assert (DIST / "pagefind/pagefind-entry.json").is_file(), "Search index missing"

    errors = []
    svg_ids = {}
    for path, page in pages.items():
        if page.canonical != ORIGIN + path:
            errors.append(f"{path} has canonical URL {page.canonical}")
        if path not in DIRECTORY_ONLY and path not in pages["/docs/"].links:
            errors.append(f"{path} is missing from the docs navigation")
        if path != "/markdown/" and path not in pages["/markdown/"].links:
            errors.append(f"{path} is missing from the Markdown directory")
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
    print(f"Checked {len(pages)} pages, Markdown, JSON-LD, links, section IDs, sitemap and search index.")


if __name__ == "__main__":
    check()
