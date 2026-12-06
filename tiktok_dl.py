#!/usr/bin/env python3
"""
tiktok_dl.py - TikTok fallback downloader via TikWM API.

Used when yt-dlp fails on GitHub Actions runners due to TikTok datacenter IP blocks.
Supports HD video, audio-only (MP3), and photo slideshows.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def fetch_json(api_url: str) -> dict:
    req = urllib.request.Request(api_url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def download_file(url: str, dest: str) -> int:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=180) as r, open(dest, "wb") as f:
        f.write(r.read())
    return os.path.getsize(dest)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--mode", default="video", choices=["video", "audio"])
    ap.add_argument("--out", default="downloads")
    args = ap.parse_args()

    api = f"https://www.tikwm.com/api/?url={urllib.parse.quote(args.url, safe='')}&hd=1"
    try:
        res = fetch_json(api)
    except Exception as e:
        print(f"[tiktok_dl] API request failed: {e}", flush=True)
        return 1

    if res.get("code") != 0 or not res.get("data"):
        print(f"[tiktok_dl] API error: code={res.get('code')} msg={res.get('msg')}", flush=True)
        return 2

    data = res["data"]
    os.makedirs(args.out, exist_ok=True)
    vid_id = str(data.get("id") or "tiktok")

    if args.mode == "audio":
        audio_url = data.get("music") or (data.get("music_info") or {}).get("play")
        if audio_url:
            dest = os.path.join(args.out, f"{vid_id}.mp3")
            sz = download_file(audio_url, dest)
            if sz > 5000:
                print(f"[tiktok_dl] OK {vid_id}.mp3 ({sz/1048576:.2f} MB)", flush=True)
                return 0
            os.remove(dest)

    # Photo slideshow support
    images = data.get("images") or []
    if images and not data.get("play"):
        saved = 0
        for i, img_url in enumerate(images[:10], 1):
            dest = os.path.join(args.out, f"{vid_id}_{i:02d}.jpg")
            try:
                sz = download_file(img_url, dest)
                if sz > 2000:
                    saved += 1
                else:
                    os.remove(dest)
            except Exception as e:
                print(f"[tiktok_dl] image {i} failed: {e}", flush=True)
        if saved:
            print(f"[tiktok_dl] OK {saved} image(s)", flush=True)
            return 0

    video_url = data.get("hdplay") or data.get("play") or data.get("wmplay")
    if not video_url:
        print("[tiktok_dl] No video URL in API response", flush=True)
        return 2

    dest = os.path.join(args.out, f"{vid_id}.mp4")
    sz = download_file(video_url, dest)
    if sz < 10000:
        os.remove(dest)
        print(f"[tiktok_dl] Downloaded file too small ({sz} bytes)", flush=True)
        return 2

    print(f"[tiktok_dl] OK {vid_id}.mp4 ({sz/1048576:.2f} MB)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
