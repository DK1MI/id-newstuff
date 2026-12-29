#!/usr/bin/env python3
"""Build an RSS feed of the /idgames /newstuff directory.

Each WAD becomes one item: the title comes from the "Title" line of its readme,
the body is the complete readme. Python standard library only.

    idgames_rss.py -o /var/www/html/idgames.xml
"""
import argparse
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from email.utils import formatdate, parsedate_to_datetime

NEWSTUFF = "https://www.gamers.org/pub/idgames/newstuff/"
API = "https://www.doomworld.com/idgames/api/api.php"
PAGES = "https://www.doomworld.com/idgames/"
UA = "idgames-rss/1.0"
WORKERS = 4                 # stay gentle on a volunteer-run server
MAX_README = 1024 * 1024
ATOM = "http://www.w3.org/2005/Atom"

ROW = re.compile(r'<a href="([^"/?]+)\.(txt|zip)">.*?</a>\s+(\d{4}-\d\d-\d\d \d\d:\d\d)', re.I)
TITLE = re.compile(r"^[ \t]*title[ \t]*:[ \t]*(.*)$", re.I | re.M)
# Characters that are not allowed in XML 1.0
BAD_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def fetch(url, method="GET", limit=-1):
    req = urllib.request.Request(url, method=method, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read(limit), r.headers


def decode(raw):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", "replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return BAD_XML.sub("", text).strip("\n")


def listing():
    """Return {name: {"zip": time, "txt": time}}, times as shown by the server."""
    page = fetch(NEWSTUFF)[0].decode("latin-1")
    if "Index of" not in page:
        raise RuntimeError("unexpected reply instead of the directory listing")
    files = {}
    for name, ext, when in ROW.findall(page):
        files.setdefault(html.unescape(urllib.parse.unquote(name)), {})[ext.lower()] = when
    return {n: f for n, f in files.items() if "zip" in f}


def permalink(name):
    """The file's Doomworld page, or None if it is not there (yet)."""
    query = urllib.parse.urlencode(
        {"action": "search", "type": "filename", "query": name, "out": "json"})
    try:
        found = json.loads(fetch(f"{API}?{query}")[0]).get("content", {}).get("file") or []
        if isinstance(found, dict):     # a single hit is not wrapped in a list
            found = [found]
        hits = [f for f in found if f["filename"].lower() == f"{name}.zip".lower()
                and f["url"].startswith(PAGES)]
        return max(hits, key=lambda f: f["id"])["url"] if hits else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        print(f"{name}: no Doomworld link: {e}", file=sys.stderr)
        return None


def load_item(name, seen):
    base = NEWSTUFF + urllib.parse.quote(name)
    modified = fetch(base + ".zip", "HEAD")[1]["Last-Modified"]
    readme = decode(fetch(base + ".txt", limit=MAX_README)[0]) if "txt" in seen else ""
    m = TITLE.search(readme)
    return {
        "name": name,
        "seen": seen,
        "time": int(parsedate_to_datetime(modified).timestamp()),
        "title": (m and " ".join(m[1].split())) or f"{name}.zip",
        "readme": readme or "(no readme)",
        "zip": base + ".zip",
        "page": permalink(name),
    }


def refresh(name, seen, old):
    """Return the item for one file, downloading only what is new."""
    try:
        if not old or old["seen"] != seen:
            return load_item(name, seen)
        if not old["page"]:
            return {**old, "page": permalink(name)}
    except (OSError, ValueError, TypeError) as e:
        print(f"{name}: skipped, retrying next run: {e}", file=sys.stderr)
    return old


def build(items, self_url):
    ET.register_namespace("atom", ATOM)
    rss = ET.Element("rss", version="2.0")
    ch = ET.SubElement(rss, "channel")

    def add(parent, tag, text, **attrs):
        ET.SubElement(parent, tag, attrs).text = text

    add(ch, "title", "/idgames newstuff")
    add(ch, "link", NEWSTUFF)
    add(ch, "description", "New Doom files in the /idgames archive, with their readmes")
    if self_url:
        ET.SubElement(ch, f"{{{ATOM}}}link", href=self_url, rel="self", type="application/rss+xml")
    for it in items:
        e = ET.SubElement(ch, "item")
        add(e, "title", it["title"])
        add(e, "link", it["page"] or it["zip"])
        # Name + upload time: a re-uploaded WAD shows up as new, a corrected readme doesn't
        add(e, "guid", f"idgames:{it['name']}:{it['time']}", isPermaLink="false")
        add(e, "pubDate", formatdate(it["time"], usegmt=True))
        add(e, "description", f"<pre>{html.escape(it['readme'])}</pre>")
    ET.indent(rss)
    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)


def write(path, data):
    tmp = f"{path}.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("-o", "--output", default="idgames.xml", help="feed file (default: %(default)s)")
    ap.add_argument("-c", "--cache", default=os.path.expanduser("~/.cache/idgames-rss.json"),
                    help="cache file (default: %(default)s)")
    ap.add_argument("-n", "--max-items", type=int, default=100,
                    help="items to keep, including ones that left /newstuff (default: %(default)s)")
    ap.add_argument("--self-url", help="public address of the feed, if it has one")
    args = ap.parse_args()

    try:
        with open(args.cache, encoding="utf-8") as f:
            cache = json.load(f)
    except FileNotFoundError:
        cache = {}

    try:
        files = listing()
    except (OSError, RuntimeError) as e:
        sys.exit(f"cannot read {NEWSTUFF}: {e}")    # the existing feed stays as it is

    with ThreadPoolExecutor(WORKERS) as pool:
        fresh = pool.map(lambda n: (n, refresh(n, files[n], cache.get(n))), files)
        cache.update((n, it) for n, it in fresh if it)

    items = sorted(cache.values(), key=lambda i: (-i["time"], i["name"]))[:args.max_items]
    os.makedirs(os.path.dirname(os.path.abspath(args.cache)), exist_ok=True)
    write(args.cache, json.dumps({i["name"]: i for i in items}).encode())
    write(args.output, build(items, args.self_url))
    print(f"{len(items)} items, {len(files)} in /newstuff -> {args.output}")


if __name__ == "__main__":
    main()
