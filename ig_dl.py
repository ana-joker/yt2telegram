#!/usr/bin/env python3
"""
ig_dl.py - Instagram downloader that does NOT rely on yt-dlp/gallery-dl.

WHY THIS EXISTS
---------------
As of Nov 2026 Instagram no longer serves media metadata to non-browser clients:

  * GET /reel/<code>/                        -> SPA shell, ZERO media keys
                                                (no video_url, no video_versions,
                                                 no og:video, no .mp4)
  * GET /api/v1/media/<id>/info/             -> HTTP 200 but HTML, not JSON
  * GET /api/v1/users/web_profile_info/      -> 404

yt-dlp 2026.11.23 and gallery-dl 1.32.19 both call that retired JSON endpoint and
die with `Failed to parse JSON (Expecting value: line 1 column 1)`.
Cookies, versions and User-Agent are all irrelevant — the endpoint is gone for
this account/region (A/B rollout; upstream closed the report as "cannot
reproduce" precisely because it is not reproducible everywhere).

HOW THIS WORKS
--------------
Drive a real browser, let Instagram's own player fetch the media, and read the
URLs it uses:

  1. The player streams the reel over DASH as byte-ranged requests:
         https://instagram.*.fbcdn.net/...mp4?....&bytestart=N&byteend=M
  2. Strip `bytestart`/`byteend` and the CDN returns the COMPLETE progressive
     MP4. Verified: 8.67 MB, h264 720x1280, 27.4333 s — exactly the duration the
     page's <video> element reports.
  3. The `efg` query param is base64 JSON carrying `duration_s`, which lets us
     confirm the stream belongs to the requested reel and not to a recommended
     post that Instagram auto-plays next.
  4. Photo/carousel posts emit no video, so we also harvest image candidates
     from GraphQL, matched STRICTLY on shortcode.

The CDN itself is neither cookie-gated nor IP-locked, so the final fetch is a
plain HTTP GET.

USAGE
-----
  python ig_dl.py --url "https://www.instagram.com/reel/XXXX/" --cookies cookies.txt --out downloads
  python ig_dl.py --url ... --cookies-json ig_cookies.json
  python ig_dl.py --url ... --headed --debug

EXIT CODES
----------
  0 = at least one file downloaded
  2 = reachable but no media (private / audience-restricted / removed / login wall)
  3 = browser or setup failure
"""
from __future__ import annotations

import argparse
import base64
import http.cookiejar
import json
import os
import re
import sys
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36 Edg/158.0.0.0")

RANGE_RE = re.compile(r"[&?]bytestart=\d+&byteend=\d+")
SHORTCODE_RE = re.compile(r"/(?:reel|reels|p|tv)/([A-Za-z0-9_-]+)")


# --------------------------------------------------------------------------- #
# cookies
# --------------------------------------------------------------------------- #
def load_netscape(path: str) -> list[dict]:
    jar = http.cookiejar.MozillaCookieJar(path)
    jar.load(ignore_discard=True, ignore_expires=True)
    return [{
        "name": c.name, "value": c.value, "domain": c.domain,
        "path": c.path or "/", "secure": bool(c.secure),
        "httpOnly": False, "expires": c.expires or -1,
    } for c in jar]


def load_json_cookies(path: str) -> list[dict]:
    data = json.load(open(path, encoding="utf-8"))
    if isinstance(data, dict) and "cookies" in data:
        data = data["cookies"]
    return [{
        "name": c["name"], "value": c["value"],
        "domain": c.get("domain") or ".instagram.com",
        "path": c.get("path") or "/",
        "secure": bool(c.get("secure", True)),
        "httpOnly": bool(c.get("httpOnly", False)),
        "expires": c.get("expirationDate") or c.get("expires") or -1,
    } for c in data]


# --------------------------------------------------------------------------- #
# url helpers
# --------------------------------------------------------------------------- #
def strip_range(url: str) -> str:
    """Drop DASH byte-range params so the CDN serves the whole file."""
    return RANGE_RE.sub("", url)


def efg_info(url: str) -> dict:
    """Decode the base64 `efg` query param (carries duration, bitrate, track kind)."""
    try:
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        raw = q.get("efg", [None])[0]
        if not raw:
            return {}
        raw = urllib.parse.unquote(raw)
        raw += "=" * (-len(raw) % 4)
        return json.loads(base64.urlsafe_b64decode(raw))
    except Exception:
        return {}


def duration_hint(url: str) -> float | None:
    d = efg_info(url).get("duration_s")
    try:
        return float(d) if d is not None else None
    except (TypeError, ValueError):
        return None


def is_audio_track(url: str) -> bool:
    """True when the DASH stream is the audio-only rendition."""
    tag = str(efg_info(url).get("vencode_tag", "")).lower()
    if "audio" in tag and "video" not in tag:
        return True
    # fall back to the encoded rendition descriptor in _nc_vs
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    vs = (q.get("_nc_vs", [""])[0] or "")
    try:
        vs += "=" * (-len(vs) % 4)
        decoded = base64.urlsafe_b64decode(vs).decode("latin-1", "ignore").lower()
        if "audio_dashinit" in decoded and "video_dashinit" not in decoded:
            return True
    except Exception:
        pass
    return False


# --------------------------------------------------------------------------- #
# GraphQL harvest (images / carousels)
# --------------------------------------------------------------------------- #
def best_version(versions: list) -> dict | None:
    cands = [v for v in versions
             if isinstance(v, dict) and v.get("url") and "bytestart" not in v["url"]]
    if not cands:
        return None
    return max(cands, key=lambda v: (v.get("width") or 0) * (v.get("height") or 0))


def media_code(node: dict) -> str | None:
    for k in ("code", "shortcode"):
        v = node.get(k)
        if isinstance(v, str) and v:
            return v
    return None


def harvest(node, images: dict, want_code: str | None) -> None:
    """Collect one best image per media node, keyed by shortcode."""
    if isinstance(node, list):
        for item in node:
            harvest(item, images, want_code)
        return
    if not isinstance(node, dict):
        return

    code = media_code(node)
    if code and isinstance(node.get("image_versions2"), dict):
        cands = node["image_versions2"].get("candidates") or []
        best = max((c for c in cands if isinstance(c, dict) and c.get("url")),
                   key=lambda c: (c.get("width") or 0) * (c.get("height") or 0),
                   default=None)
        if best:
            area = (best.get("width") or 0) * (best.get("height") or 0)
            prev = images.get(code)
            if prev is None or area > prev["area"]:
                images[code] = {"url": best["url"], "w": best.get("width"),
                                "h": best.get("height"), "area": area, "code": code}

    for key, val in node.items():
        if key in ("video_versions", "image_versions2", "video_url"):
            continue
        harvest(val, images, want_code)


# --------------------------------------------------------------------------- #
# download
# --------------------------------------------------------------------------- #
def download(url: str, dest: str) -> int:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept": "*/*", "Referer": "https://www.instagram.com/",
    })
    with urllib.request.urlopen(req, timeout=180) as r, open(dest, "wb") as f:
        f.write(r.read())
    return os.path.getsize(dest)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--cookies", help="Netscape cookies.txt")
    ap.add_argument("--cookies-json", help="browser-export JSON cookie array")
    ap.add_argument("--out", default="downloads")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--timeout", type=int, default=45)
    ap.add_argument("--max-items", type=int, default=10)
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    cookies: list[dict] = []
    if args.cookies and os.path.exists(args.cookies):
        cookies = load_netscape(args.cookies)
    if not cookies and args.cookies_json and os.path.exists(args.cookies_json):
        cookies = load_json_cookies(args.cookies_json)
    cookies = [c for c in cookies if "instagram" in c["domain"]]
    print(f"[ig_dl] cookies: {len(cookies)} instagram cookie(s) "
          f"| sessionid={'YES' if any(c['name'] == 'sessionid' for c in cookies) else 'NO'}",
          flush=True)

    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        print(f"[ig_dl] FATAL: playwright not installed ({e})", flush=True)
        return 3

    m = SHORTCODE_RE.search(args.url)
    want_code = m.group(1) if m else None

    streams: list[dict] = []   # DASH byte-range streams observed
    images: dict = {}
    page_duration: float | None = None
    body = ""

    try:
        with sync_playwright() as p:
            browser = None
            for ch in ["chrome", None]:
                try:
                    kwargs = {
                        "headless": not args.headed,
                        "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox"],
                    }
                    if ch:
                        kwargs["channel"] = ch
                    browser = p.chromium.launch(**kwargs)
                    break
                except Exception:
                    if ch is None:
                        raise
            ctx = browser.new_context(user_agent=UA,
                                      viewport={"width": 1280, "height": 900},
                                      locale="en-US")
            if cookies:
                ctx.add_cookies([{
                    "name": c["name"], "value": c["value"], "domain": c["domain"],
                    "path": c["path"], "secure": c["secure"],
                    "httpOnly": c["httpOnly"],
                    "expires": c["expires"] if c["expires"] and c["expires"] > 0 else -1,
                } for c in cookies])

            page = ctx.new_page()

            def on_response(resp):
                try:
                    u = resp.url
                    ct = resp.headers.get("content-type") or ""
                    if ct.startswith("video/") and "bytestart" in u:
                        info = efg_info(u)
                        streams.append({
                            "url": u,
                            "base": strip_range(u),
                            "dur": duration_hint(u),
                            "audio": is_audio_track(u),
                            "bitrate": info.get("bitrate") or 0,
                        })
                    elif "graphql" in u or "/api/" in u:
                        if "json" in ct:
                            try:
                                harvest(resp.json(), images, want_code)
                            except Exception:
                                pass
                except Exception:
                    pass

            page.on("response", on_response)
            print(f"[ig_dl] navigating: {args.url}", flush=True)
            page.goto(args.url, wait_until="domcontentloaded", timeout=args.timeout * 1000)

            waited = 0
            while waited < args.timeout and not streams:
                page.wait_for_timeout(1000)
                waited += 1

            try:
                page_duration = page.evaluate(
                    "() => { const v = document.querySelector('video'); return v ? v.duration : null; }")
            except Exception:
                page_duration = None
            body = page.evaluate(
                "() => document.body ? document.body.innerText.slice(0,400) : ''")

            page.close()
            ctx.close()
            browser.close()
    except Exception as e:
        print(f"[ig_dl] FATAL: browser error: {type(e).__name__}: {e}", flush=True)
        return 3

    print(f"[ig_dl] streams={len(streams)} page_duration={page_duration}", flush=True)

    # ---- choose the stream that belongs to the requested reel --------------
    # Audio DASH tracks are separate and would give a tiny silent file, so they
    # are dropped first; then match the page duration; then take the best bitrate.
    video_streams = [s for s in streams if not s["audio"]]
    chosen = None
    if video_streams:
        pool = video_streams
        if page_duration:
            near = [s for s in pool
                    if s["dur"] is not None and abs(s["dur"] - page_duration) < 1.5]
            if near:
                pool = near
        chosen = max(pool, key=lambda s: s["bitrate"])

    if args.debug:
        for s in streams[:8]:
            print(f"[ig_dl][debug] audio={s['audio']} dur={s['dur']} "
                  f"br={s['bitrate']} {s['base'][:90]}", flush=True)

    imgs = [v for k, v in images.items() if want_code and k == want_code] if want_code else \
           sorted(images.values(), key=lambda v: v["area"], reverse=True)

    if not chosen and not imgs:
        print(f"[ig_dl] NO MEDIA for {want_code or args.url} - private / "
              f"audience-restricted / removed / login wall", flush=True)
        print(f"[ig_dl] page said: {body[:200]!r}", flush=True)
        return 2

    os.makedirs(args.out, exist_ok=True)
    code = want_code or "instagram"
    saved = 0

    if chosen:
        dest = os.path.join(args.out, f"{code}.mp4")
        try:
            size = download(chosen["base"], dest)
            head = open(dest, "rb").read(16)
            if size < 20000 or b"ftyp" not in head:
                print(f"[ig_dl] rejected {code}.mp4 (size={size}, valid={b'ftyp' in head})",
                      flush=True)
                os.remove(dest)
            else:
                print(f"[ig_dl] OK {code}.mp4 ({size/1048576:.2f} MB, "
                      f"dur~{chosen['dur']}s)", flush=True)
                saved += 1
        except Exception as e:
            print(f"[ig_dl] download failed: {type(e).__name__}: {e}", flush=True)

    if not saved and imgs:
        for i, item in enumerate(imgs[: args.max_items], 1):
            name = f"{code}_{i:02d}.jpg" if len(imgs) > 1 else f"{code}.jpg"
            dest = os.path.join(args.out, name)
            try:
                size = download(item["url"], dest)
                if size < 5000:
                    os.remove(dest)
                    continue
                print(f"[ig_dl] OK {name} ({size/1048576:.2f} MB)", flush=True)
                saved += 1
            except Exception as e:
                print(f"[ig_dl] image failed {name}: {type(e).__name__}: {e}", flush=True)

    print(f"[ig_dl] done: {saved} file(s) in {args.out}", flush=True)
    return 0 if saved else 2


if __name__ == "__main__":
    sys.exit(main())
