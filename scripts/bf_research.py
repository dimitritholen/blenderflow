#!/usr/bin/env python3
"""blenderflow research client: real photos as an anchor for realistic subjects. Standard library only.

Run it with Blender's own Python, as a separate process, like bf_openrouter.py:

    "<blender python>" bf_research.py commons --query "Odocoileus virginianus buck standing side" --out-dir <run_dir>/research
    "<blender python>" bf_research.py fetch --url <direct image url> --out-dir <run_dir>/research [--source-page <url>]
    "<blender python>" bf_research.py list --out-dir <run_dir>/research

Every download is recorded in <out-dir>/manifest.json with its source page, author and
licence (Wikimedia Commons files carry a known free licence; images fetched from other
sites are recorded with licence "unknown"). Photos are a private modeling reference: they
stay in the run directory and are never exported or shipped with the asset.
Every command prints one JSON object.
"""

import argparse
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

COMMONS = os.environ.get("BLENDERFLOW_COMMONS_API", "https://commons.wikimedia.org/w/api.php")  # override for tests
UA = "blenderflow-research/0.6 (https://github.com/dimitritholen/blenderflow; modeling reference)"
MAX_BYTES = 15 * 1024 * 1024
IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


def out(obj, code=0):
    sys.stdout.write(json.dumps(obj, indent=2) + "\n")
    sys.stdout.flush()
    sys.exit(code)


def fail(msg, code=1, **extra):
    out({"ok": False, "error": msg, **extra}, code)


def _p(path):
    return path.replace("\\", "/")


def _ctx():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _get(url, timeout=30, limit=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    ctx = _ctx() if url.startswith("https") else None
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        data = r.read((limit or MAX_BYTES) + 1)
        return r.status, ctype, data


def _strip_html(s):
    return re.sub(r"<[^>]+>", "", s or "").strip()


def _manifest_path(d):
    return os.path.join(d, "manifest.json")


def _load_manifest(d):
    try:
        with open(_manifest_path(d), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {"images": []}


def _save_manifest(d, m):
    with open(_manifest_path(d), "w", encoding="utf-8") as fh:
        json.dump(m, fh, indent=2)


def _next_name(d, ext):
    n = len([f for f in os.listdir(d) if f.startswith("photo_")]) + 1
    return os.path.join(d, f"photo_{n:02d}{ext}")


def cmd_commons(args):
    os.makedirs(args.out_dir, exist_ok=True)
    q = {"action": "query", "format": "json", "generator": "search", "gsrnamespace": "6",
         "gsrsearch": f"{args.query} filetype:bitmap", "gsrlimit": str(min(50, args.limit * 3)),
         "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": str(args.width)}
    try:
        status, ctype, data = _get(COMMONS + "?" + urllib.parse.urlencode(q))
        payload = json.loads(data.decode())
    except (urllib.error.URLError, ValueError, TimeoutError) as e:
        fail(f"Commons search failed: {e}")
    pages = sorted((payload.get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
    man = _load_manifest(args.out_dir)
    have = {i.get("source_page") for i in man["images"]}
    saved, skipped = [], []
    for pg in pages:
        if len(saved) >= args.limit:
            break
        info = (pg.get("imageinfo") or [{}])[0]
        mime = info.get("mime", "")
        title = pg.get("title", "")
        page = info.get("descriptionurl") or f"https://commons.wikimedia.org/wiki/{urllib.parse.quote(title)}"
        if mime not in IMAGE_TYPES:
            skipped.append({"title": title, "reason": f"type {mime}"})
            continue
        if min(info.get("width", 0), info.get("height", 0)) < args.min_side:
            skipped.append({"title": title, "reason": "too small"})
            continue
        if page in have:
            continue
        meta = info.get("extmetadata") or {}
        lic = _strip_html((meta.get("LicenseShortName") or {}).get("value")) or "see source page"
        url = info.get("thumburl") or info.get("url")
        try:
            st, ct, data = _get(url, timeout=60)
        except (urllib.error.URLError, TimeoutError) as e:
            skipped.append({"title": title, "reason": f"download failed: {e}"})
            continue
        if len(data) > MAX_BYTES or ct not in IMAGE_TYPES:
            skipped.append({"title": title, "reason": f"bad download ({ct}, {len(data)} bytes)"})
            continue
        path = _next_name(args.out_dir, IMAGE_TYPES[ct])
        with open(path, "wb") as fh:
            fh.write(data)
        rec = {"file": _p(path), "title": title, "source_page": page, "license": lic,
               "author": _strip_html((meta.get("Artist") or {}).get("value"))[:200],
               "description": _strip_html((meta.get("ImageDescription") or {}).get("value"))[:300],
               "original_size": [info.get("width"), info.get("height")], "query": args.query,
               "origin": "wikimedia_commons", "time": time.strftime("%Y-%m-%dT%H:%M:%S")}
        man["images"].append(rec)
        saved.append(rec)
        time.sleep(0.2)  # be polite to the API
    _save_manifest(args.out_dir, man)
    out({"ok": True, "query": args.query, "saved": [{k: r[k] for k in ("file", "title", "license")} for r in saved],
         "skipped": len(skipped), "manifest": _p(_manifest_path(args.out_dir)),
         "next": "make a numbered sheet with bfm.photo_sheet and pick the clearest views"})


def cmd_fetch(args):
    os.makedirs(args.out_dir, exist_ok=True)
    if not args.url.startswith(("https://", "http://")):
        fail("url must start with https:// or http://")
    try:
        st, ct, data = _get(args.url, timeout=60)
    except (urllib.error.URLError, TimeoutError) as e:
        fail(f"download failed: {e}")
    if ct not in IMAGE_TYPES:
        fail(f"not an image ({ct}): pass a direct image URL, not a web page")
    if len(data) > MAX_BYTES:
        fail("image larger than 15 MB")
    path = _next_name(args.out_dir, IMAGE_TYPES[ct])
    with open(path, "wb") as fh:
        fh.write(data)
    man = _load_manifest(args.out_dir)
    rec = {"file": _p(path), "title": os.path.basename(urllib.parse.urlparse(args.url).path),
           "source_page": args.source_page or args.url, "license": "unknown", "author": "",
           "origin": "web", "time": time.strftime("%Y-%m-%dT%H:%M:%S")}
    man["images"].append(rec)
    _save_manifest(args.out_dir, man)
    out({"ok": True, "saved": rec})


def cmd_list(args):
    man = _load_manifest(args.out_dir)
    out({"ok": True, "images": man["images"], "count": len(man["images"])})


def main(argv=None):
    ap = argparse.ArgumentParser(prog="bf_research")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("commons")
    s.add_argument("--query", required=True, help="species or object name plus view words, e.g. 'Cervus elaphus stag side view'")
    s.add_argument("--out-dir", required=True)
    s.add_argument("--limit", type=int, default=8)
    s.add_argument("--width", type=int, default=1280, help="download width in px (Commons scales on the server)")
    s.add_argument("--min-side", type=int, default=600)
    s.set_defaults(fn=cmd_commons)
    s = sub.add_parser("fetch")
    s.add_argument("--url", required=True, help="a direct image URL (jpg, png, webp)")
    s.add_argument("--out-dir", required=True)
    s.add_argument("--source-page", help="the page the image came from, for the record")
    s.set_defaults(fn=cmd_fetch)
    s = sub.add_parser("list")
    s.add_argument("--out-dir", required=True)
    s.set_defaults(fn=cmd_list)
    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
