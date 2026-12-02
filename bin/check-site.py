#!/usr/bin/env python3
"""Validate the actual publication artifact; fail SEO errors and new broken local links."""
import argparse
import json
import re
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

ORIGIN = "https://moncloud.ru"
NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}


class Page(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.meta = defaultdict(list)
        self.canonical = []
        self.icons = []
        self.titles = []
        self.jsonld = []
        self.links = []
        self.nav_links = []
        self.capture = None
        self.buf = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and "nav-link" in (a.get("class") or "").split():
            self.nav_links.append(a.get("href"))
        if tag == "meta":
            self.meta[a.get("name") or a.get("property")].append(a.get("content", ""))
        if tag == "link":
            rel = (a.get("rel") or "").split()
            if "canonical" in rel:
                self.canonical.append(a.get("href"))
            if "icon" in rel:
                self.icons.append(a.get("href"))
        if tag == "title" or (tag == "script" and a.get("type") == "application/ld+json"):
            self.capture, self.buf = tag, []
        for attr in ("href", "src", "poster"):
            if a.get(attr):
                self.links.append(a[attr])

    def handle_data(self, data):
        if self.capture:
            self.buf.append(data)

    def handle_endtag(self, tag):
        if tag == self.capture:
            value = "".join(self.buf).strip()
            if tag == "title":
                self.titles.append(value)
            else:
                self.jsonld.append(json.loads(value))
            self.capture = None


def site_file(root, url):
    path = unquote(urlsplit(url).path).lstrip("/")
    candidate = root / path
    if candidate.is_dir() or not path:
        candidate = candidate / "index.html"
    return candidate


def public_url(relative):
    if relative == "index.html":
        return ORIGIN + "/"
    if relative.endswith("/index.html"):
        return ORIGIN + "/" + relative[:-len("index.html")]
    return ORIGIN + "/" + relative


def local_missing(root):
    issues = set()
    for f in root.rglob("*.html"):
        relative = f.relative_to(root).as_posix()
        if relative.startswith((".git/", "assets/")):
            continue
        page = Page(f.read_text(encoding="utf-8"))
        for link in page.links:
            if link.startswith("#"):
                continue
            url = urlsplit(urljoin(public_url(relative), link))
            if url.scheme not in ("http", "https") or url.hostname != "moncloud.ru":
                continue
            if not site_file(root, url.path).is_file():
                issues.add((relative, unquote(url.path)))
    return issues


def sitemap(root):
    return {x.text for x in ET.parse(root / "sitemap.xml").findall(".//s:loc", NS)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("site", type=Path)
    parser.add_argument("--previous", type=Path)
    args = parser.parse_args()
    root = args.site
    data = json.loads(subprocess.check_output([
        "ruby", "-ryaml", "-rjson", "-e",
        "puts JSON.generate(YAML.safe_load_file(ARGV[0]))", "_data/seo.yml"
    ]))
    errors = []
    def require(test, message):
        if not test:
            errors.append(message)

    # GitHub artifact paths must also be valid on Windows.
    for item in root.rglob("*"):
        if re.search(r'[:*?"<>|\\\r\n]', item.name):
            errors.append(f"Artifact-incompatible path: {item.relative_to(root)}")

    urls = sitemap(root)
    # Only the corporate sections, actual news and product pages belong in search.
    # Extend this policy deliberately when launching another public section.
    sections = set(data["sections"]) | {"/repositories/"}
    draft_products = {"/projects/mlm/", "/projects/uns/", "/projects/public_cloud/"}
    demo_assets = {"assets/html/relativity.html", "assets/jupyter/blog.ipynb.html",
                   "assets/jupyter/blog.ipynb", "assets/plotly/demo.html"}
    for path in ("blog", "_pages/dropdown", "projects/7_project", "projects/8_project", "projects/9_project", *sorted(demo_assets)):
        require(not (root / path).exists(), f"Demo content was published: {path}")
    for url in sorted(urls):
        path = urlsplit(url).path
        allowed = path in sections or bool(re.fullmatch(r"/(?:news|projects)/[A-Za-z0-9_.-]+/", path))
        require(allowed, f"Unexpected sitemap URL: {url}")
        require(path not in draft_products, f"Unfinished product in sitemap: {url}")
        target = site_file(root, url)
        if target.is_file() and target.suffix == ".html":
            page = Page(target.read_text(encoding="utf-8"))
            require(not any("noindex" in value.lower() for value in page.meta["robots"]), f"Noindex URL in sitemap: {url}")
    for path in sorted(draft_products):
        target = site_file(root, path)
        require(target.is_file(), f"Unfinished product page must remain accessible: {path}")
        if target.is_file():
            page = Page(target.read_text(encoding="utf-8"))
            require(any("noindex" in value.lower() for value in page.meta["robots"]), f"Unfinished product is indexable: {path}")
    # The data-driven dropdown must remain visible without generating a page.
    home_html = (root / "index.html").read_text(encoding="utf-8")
    expected_nav = ["/", "/news/", "/products/", "https://demo.moncloud.ru/demo/",
                    "/contacts/", "#", "https://docs.moncloud.ru"]
    require(Page(home_html).nav_links[:len(expected_nav)] == expected_nav,
            "Primary navbar links are missing, duplicated or out of order")
    require("Интересное" in home_html and all(f'href="{path}"' in home_html for path in ("/education/", "/articles/", "/repositories/", "/patents/")), "Corporate dropdown navigation is missing")
    for path in ("/projects/6_project/", "/projects/moncloud/", "/projects/wormhole/"):
        require(ORIGIN + path in urls, f"Real product missing from sitemap: {path}")

    titles, descriptions = set(), set()
    for path, section in data["sections"].items():
        url = ORIGIN + path
        f = site_file(root, url)
        if not f.is_file():
            errors.append(f"Missing SEO section: {path}")
            continue
        page_html = f.read_text(encoding="utf-8")
        page = Page(page_html)
        footer = re.search(r"<footer\b[^>]*>(.*?)</footer>", page_html, re.S | re.I)
        require(bool(footer and re.search(r"Последнее обновление:\s*\d{4}\.\d{2}\.\d{2}\.", footer.group(1))), f"{path}: original footer update date is missing or reformatted")
        require(not footer or not re.search(r"\b[0-9a-f]{40}\b|moncloud-build\.txt", footer.group(1), re.I), f"{path}: technical build identifier leaked into footer")
        expected_title = data["site"]["title"] if path == "/" else section["title"] + " | moncloud"
        require(page.titles == [expected_title], f"{path}: unexpected or duplicate title")
        require(page.meta["description"] == [section["description"]], f"{path}: unexpected or duplicate description")
        require(expected_title not in titles, f"{path}: duplicate title across sections")
        require(section["description"] not in descriptions, f"{path}: duplicate description across sections")
        titles.add(expected_title)
        descriptions.add(section["description"])
        require(page.canonical == [url], f"{path}: invalid canonical")
        require(not any("noindex" in v.lower() for v in page.meta["robots"]), f"{path}: unexpectedly noindex")
        require(url in urls, f"{path}: missing from sitemap")
        require(page.meta["og:title"] == page.titles, f"{path}: inconsistent Open Graph title")
        require(page.meta["og:description"] == page.meta["description"], f"{path}: inconsistent Open Graph description")
        require(page.meta["og:url"] == [url], f"{path}: inconsistent Open Graph URL")
        for image in page.meta["og:image"]:
            require(urlsplit(image).hostname == "moncloud.ru" and site_file(root, image).is_file(), f"{path}: missing Open Graph image {image}")
        require(len(page.meta["og:image"]) == 1, f"{path}: missing/duplicate Open Graph image")
        require("/favicon.svg" in page.icons and "/favicon.png" in page.icons, f"{path}: favicon links missing")
        require(bool(page.jsonld), f"{path}: missing JSON-LD")

    html = (root / "index.html").read_text(encoding="utf-8")
    block = re.search(r"<!--\s*noindex\s*-->(.*?)<!--\s*/noindex\s*-->", html, re.S | re.I)
    phrase = "Сложно или невозможно обновить"
    require(bool(block and phrase in block.group(1) and re.search(r"<div\b[^>]*\bdata-nosnippet\b[^>]*>\s*<table\b.*?</table>\s*</div>", block.group(1), re.S | re.I)), "Comparison table is not protected by both snippet directives")
    require(html.count(phrase) == 1, "Comparison text is duplicated or missing")
    home = Page(html)
    nodes = [node for obj in home.jsonld for node in obj.get("@graph", [obj])]
    require({"Organization", "WebSite", "SoftwareApplication"} <= {n.get("@type") for n in nodes}, "Homepage corporate schema is incomplete")
    png = (root / "favicon.png").read_bytes()
    require(png[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", png[16:24]) == (144, 144), "PNG favicon is not 144x144")
    svg = ET.parse(root / "favicon.svg").getroot()
    viewbox = svg.get("viewBox", "").split()
    require(len(viewbox) == 4 and float(viewbox[2]) == float(viewbox[3]), "SVG favicon is not square")
    robots = (root / "robots.txt").read_text(encoding="utf-8")
    require("Sitemap: https://moncloud.ru/sitemap.xml" in robots, "robots.txt sitemap URL is incorrect")
    require(not re.search(r"(?im)^\s*Disallow:\s*/\s*$", robots), "robots.txt blocks the entire site")
    require(ORIGIN + "/404.html" not in urls, "404 is listed in sitemap")
    require(any("noindex" in x for x in Page((root / "404.html").read_text(encoding="utf-8")).meta["robots"]), "404 is indexable")
    require((root / "CNAME").read_text().strip() == "moncloud.ru", "CNAME is missing or incorrect")
    for url in sorted(urls):
        require(url.startswith(ORIGIN + "/") and site_file(root, url).is_file(), f"Invalid sitemap entry: {url}")
    missing = local_missing(root)
    baseline = local_missing(args.previous) if args.previous else set()
    for source, target in sorted(missing & baseline):
        print(f"::warning::Existing broken local link: {source} -> {target}")
    for source, target in sorted(missing - baseline):
        errors.append(f"New broken local link: {source} -> {target}")
    for error in errors:
        print(f"::error::{error}")
    print(f"SEO sections: {len(data['sections'])}; sitemap URLs: {len(urls)}; existing broken links: {len(missing & baseline)}; errors: {len(errors)}")
    return bool(errors)


if __name__ == "__main__":
    sys.exit(main())
