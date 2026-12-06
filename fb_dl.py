#!/usr/bin/env python3
"""
fb_dl.py - Facebook video fallback extractor using Playwright.

Used when yt-dlp fails on Facebook group permalinks, share links, or reels.
Drives headless Chromium, intercepts fbcdn.net video DASH/progressive responses,
strips byte-range params, and downloads the highest-bitrate video stream.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
RANGE_RE = re.compile(r"[&?]bytestart=\d+&byteend=\d+")


def load_netscape(path: str) -> list[dict]:
    cookies: list[dict] = []
    with open(path, encoding="utf-8", errors="ignore") as f:
        for line in f:
            s = line.strip()
            if not s:
                continue
            http_only = s.startswith("#HttpOnly_")
            if s.startswith("#") and not http_only:
                continue
            if http_only:
                s = s[len("#HttpOnly_"):]
            parts = s.split("\t")
            if len(parts) < 7:
                continue
            domain, _flag, cpath, secure, expires, name, value = parts[:7]
            try:
                exp = int(expires)
            except ValueError:
                exp = -1
            cookies.append({
                "name": name,
                "value": value,
                "domain": domain,
                "path": cpath or "/",
                "secure": secure.upper() == "TRUE",
                "httpOnly": http_only,
                "expires": exp if exp > 0 else -1,
            })
    return cookies


def strip_range(url: str) -> str:
    return RANGE_RE.sub("", url)


def download(url: str, dest: str) -> int:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept": "*/*", "Referer": "https://www.facebook.com/",
    })
    with urllib.request.urlopen(req, timeout=180) as r, open(dest, "wb") as f:
        f.write(r.read())
    return os.path.getsize(dest)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--cookies", help="Netscape cookies.txt")
    ap.add_argument("--out", default="downloads")
    ap.add_argument("--timeout", type=int, default=35)
    args = ap.parse_args()

    cookies: list[dict] = []
    if args.cookies and os.path.exists(args.cookies):
        cookies = [c for c in load_netscape(args.cookies) if "facebook" in c["domain"]]

    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        print(f"[fb_dl] FATAL: playwright not installed ({e})", flush=True)
        return 3

    def try_fetch(use_cookies: list[dict]) -> list[dict]:
        found: list[dict] = []
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            )
            ctx = browser.new_context(user_agent=UA, viewport={"width": 1280, "height": 900}, locale="en-US")
            if use_cookies:
                ctx.add_cookies(use_cookies)
            page = ctx.new_page()

            def on_response(resp):
                try:
                    u = resp.url
                    ct = resp.headers.get("content-type") or ""
                    if ct.startswith("video/") and ("fbcdn.net" in u or "fbsbx.com" in u):
                        base = strip_range(u)
                        cl = int(resp.headers.get("content-length") or 0)
                        found.append({"url": base, "size": cl})
                except Exception:
                    pass

            page.on("response", on_response)
            print(f"[fb_dl] navigating: {args.url} (cookies={len(use_cookies)})", flush=True)
            page.goto(args.url, wait_until="domcontentloaded", timeout=args.timeout * 1000)

            waited = 0
            while waited < args.timeout and not found:
                page.wait_for_timeout(1000)
                waited += 1
                if waited == 5:
                    # Try clicking play or unmute if video element exists
                    try:
                        page.evaluate("() => { const v = document.querySelector('video'); if (v) v.play().catch(()=>{}); }")
                    except Exception:
                        pass

            page.close()
            ctx.close()
            browser.close()
        return found

    attempts = [cookies, []] if cookies else [[]]
    streams: list[dict] = []
    try:
        for ck in attempts:
            streams = try_fetch(ck)
            if streams:
                break
    except Exception as e:
        print(f"[fb_dl] FATAL: browser error: {type(e).__name__}: {e}", flush=True)
        return 3

    if not streams:
        print("[fb_dl] NO MEDIA found", flush=True)
        return 2

    os.makedirs(args.out, exist_ok=True)
    # Deduplicate by base URL and try largest first
    seen = {}
    for s in streams:
        u = s["url"]
        if u not in seen or s["size"] > seen[u]:
            seen[u] = s["size"]
    candidates = sorted(seen.items(), key=lambda kv: kv[1], reverse=True)

    for idx, (u, _) in enumerate(candidates[:3], 1):
        dest = os.path.join(args.out, f"fb_{idx}.mp4")
        try:
            size = download(u, dest)
            head = open(dest, "rb").read(16)
            if size >= 20000 and b"ftyp" in head:
                print(f"[fb_dl] OK fb_{idx}.mp4 ({size/1048576:.2f} MB)", flush=True)
                return 0
            os.remove(dest)
        except Exception as e:
            print(f"[fb_dl] download failed: {e}", flush=True)

    return 2


if __name__ == "__main__":
    sys.exit(main())
