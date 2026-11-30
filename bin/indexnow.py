#!/usr/bin/env python3
"""Notify IndexNow of changed sitemap URLs only, after the public build marker matches."""
import json
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote, urlsplit

ORIGIN = "https://moncloud.ru"
KEY = "f2c48e9a731d4b65a08e9d3c76b1f402"
NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def urls(root):
    return {e.text for e in ET.parse(root / "sitemap.xml").findall(".//s:loc", NS)
            if e.text and e.text.startswith(ORIGIN + "/")}


def content(root, url):
    path = root / unquote(urlsplit(url).path).lstrip("/")
    if path.is_dir():
        path /= "index.html"
    if not path.is_file():
        return None
    value = path.read_bytes()
    # Ignore the date in the generated global footer.
    return re.sub(rb"(\xd0\x9f\xd0\xbe\xd1\x81\xd0\xbb\xd0\xb5\xd0\xb4\xd0\xbd\xd0\xb5\xd0\xb5 \xd0\xbe\xd0\xb1\xd0\xbd\xd0\xbe\xd0\xb2\xd0\xbb\xd0\xb5\xd0\xbd\xd0\xb8\xd0\xb5:\s*)\d{4}\.\d{2}\.\d{2}", rb"\1", value)


def prepare(previous, current, output):
    old, new = urls(previous), urls(current)
    changed = (old ^ new) | {url for url in old & new if content(previous, url) != content(current, url)}
    # Demo HTML files were never in the sitemap; notify about their deletion too.
    for path in ("assets/html/relativity.html", "assets/jupyter/blog.ipynb.html", "assets/plotly/demo.html"):
        if (previous / path).is_file() and not (current / path).is_file():
            changed.add(ORIGIN + "/" + path)
    if any(content(previous, ORIGIN + "/" + icon) != content(current, ORIGIN + "/" + icon)
           for icon in ("favicon.png", "favicon.svg")):
        changed.add(ORIGIN + "/")
    # Submit once when enabling IndexNow even if the HTML happens to be identical.
    if not (previous / (KEY + ".txt")).is_file():
        changed.add(ORIGIN + "/")
    output.write_text(json.dumps(sorted(changed)), encoding="utf-8")
    print(f"IndexNow: {len(changed)} changed URLs")


def get(url):
    request = urllib.request.Request(url, headers={"User-Agent": "moncloud-deploy/1.0", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.read().decode("utf-8").strip()


def notify(source, sha):
    changed = json.loads(source.read_text(encoding="utf-8"))
    if not changed:
        print("IndexNow: nothing changed")
        return
    for _ in range(30):
        try:
            if get(ORIGIN + "/moncloud-build.txt?sha=" + sha) == sha and get(ORIGIN + "/" + KEY + ".txt") == KEY:
                break
        except (OSError, UnicodeError) as exc:
            print(f"Waiting for public deployment: {exc}")
        time.sleep(10)
    else:
        raise RuntimeError("Public build/key not confirmed; no URLs submitted")
    for start in range(0, len(changed), 10000):
        payload = json.dumps({"host": "moncloud.ru", "key": KEY,
                              "keyLocation": ORIGIN + "/" + KEY + ".txt",
                              "urlList": changed[start:start + 10000]}).encode()
        request = urllib.request.Request("https://api.indexnow.org/indexnow", data=payload,
                                         headers={"Content-Type": "application/json; charset=utf-8",
                                                  "User-Agent": "moncloud-deploy/1.0"})
        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status not in (200, 202):
                raise RuntimeError(f"IndexNow HTTP {response.status}")
            print(f"IndexNow HTTP {response.status}: submitted {len(changed[start:start + 10000])} URLs")


if __name__ == "__main__":
    if sys.argv[1] == "prepare":
        prepare(*(Path(x) for x in sys.argv[2:]))
    elif sys.argv[1] == "notify":
        notify(Path(sys.argv[2]), sys.argv[3])
    else:
        raise SystemExit("Use prepare or notify")
