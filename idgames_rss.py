#!/usr/bin/env python3
"""Build an RSS feed of the /idgames /newstuff directory.

Each WAD becomes one item: the title comes from the "Title" line of its readme,
the body is the complete readme. Python standard library only.

    idgames_rss.py -o /var/www/html/idgames.xml
"""
import argparse
import gzip
import html
import http.client
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from email.utils import formatdate, parsedate_to_datetime

MIRROR = "https://ftp.fu-berlin.de/pc/games/idgames/"
NEWSTUFF = MIRROR + "newstuff/"
PAGES = "https://www.doomworld.com/idgames/"
UA = "idgames-rss/1.0"
PAUSE = 0.5                 # seconds before each request, to avoid bursts
TIMEOUT = 30
ATOM = "http://www.w3.org/2005/Atom"

ROW = re.compile(r'<a href="([^"/?]+)"[^>]*>.*?</a>.*?(\d{4}-\d\d-\d\d \d\d:\d\d)')
TITLE = re.compile(r"^[ \t]*title[ \t]*:[ \t]*(.*)$", re.I | re.M)
# Characters that are not allowed in XML 1.0
BAD_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def fetch(path, method="GET"):
    """Request a file of the mirror and return its content and headers."""
    time.sleep(PAUSE)
    req = urllib.request.Request(MIRROR + urllib.parse.quote(path), method=method,
                                 headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read(), r.headers


def decode(raw):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", "replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return BAD_XML.sub("", text).strip("\n")


def listing():
    """Return {name: {"zip": [file name, time], "txt": [...]}} for the WADs in /newstuff."""
    page = fetch("newstuff/")[0].decode("utf-8", "replace")
    if "Index of" not in page:
        raise ValueError("unexpected reply instead of the directory listing")
    files = {}
    for link, when in ROW.findall(page):
        filename = html.unescape(urllib.parse.unquote(link))
        name, ext = os.path.splitext(filename)
        if ext.lower() in (".zip", ".txt"):
            files.setdefault(name, {})[ext.lower()[1:]] = [filename, when]
    return {n: f for n, f in files.items() if "zip" in f}


def permalinks():
    """Return {zip name: Doomworld page}, worked out from the archive's own file index.

    Doomworld mirrors the archive's paths. Its API is not used because it seems to
    refuse requests from many servers.
    """
    pages = {}
    index = gzip.decompress(fetch("fullsort.gz")[0]).decode("latin-1")
    for line in index.splitlines():     # "2026/12/26  1881738  levels/doom2/.../x.zip", newest first
        path = line.split(None, 2)[-1] if line[:4].isdigit() else ""
        folder, _, name = path.rpartition("/")
        if name.lower().endswith(".zip") and folder.split("/")[0] not in ("", "newstuff", "incoming"):
            pages.setdefault(name.lower(), PAGES + urllib.parse.quote(path[:-4]))
    return pages


def load_item(name, seen):
    readme = decode(fetch("newstuff/" + seen["txt"][0])[0]) if "txt" in seen else ""
    modified = fetch("newstuff/" + seen["zip"][0], "HEAD")[1]["Last-Modified"]
    m = TITLE.search(readme)
    return {
        "name": name,
        "seen": seen,
        "time": int(parsedate_to_datetime(modified).timestamp()),
        "title": (m and " ".join(m[1].split())) or f"{name}.zip",
        "readme": readme or "(no readme)",
        "zip": NEWSTUFF + urllib.parse.quote(seen["zip"][0]),
        "page": None,       # filled in by update()
    }


ERRORS = (OSError, EOFError, ValueError, TypeError, zlib.error, http.client.HTTPException)


def update(cache):
    """Bring the cache up to date and return the number of WADs in /newstuff."""
    files = listing()
    for name, seen in files.items():
        if name in cache and cache[name]["seen"] == seen:
            continue
        try:
            cache[name] = load_item(name, seen)
        except ERRORS as e:
            print(f"{name}: skipped, retrying next run: {e!r}", file=sys.stderr)

    missing = [it for it in cache.values() if not it["page"]]
    if missing:
        try:
            pages = permalinks()
            for it in missing:
                it["page"] = pages.get(f"{it['name']}.zip".lower())
        except ERRORS as e:
            print(f"no Doomworld links, retrying next run: {e!r}", file=sys.stderr)
    return len(files)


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


def write(path, data, mode=None):
    tmp = f"{path}.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    if mode is not None:
        os.chmod(tmp, mode)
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
        count = update(cache)
    except ERRORS as e:
        sys.exit(f"cannot read {NEWSTUFF}: {e!r}")      # the existing feed stays as it is

    items = sorted(cache.values(), key=lambda i: (-i["time"], i["name"]))[:args.max_items]
    os.makedirs(os.path.dirname(os.path.abspath(args.cache)), exist_ok=True)
    write(args.cache, json.dumps({i["name"]: i for i in items}).encode())
    write(args.output, build(items, args.self_url), 0o644)    # readable by the web server
    print(f"{len(items)} items, {count} in /newstuff -> {args.output}")


if __name__ == "__main__":
    main()
