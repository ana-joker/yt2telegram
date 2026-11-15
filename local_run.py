#!/usr/bin/env python3
"""
local_run.py -- Local fallback runner for the video-uploader pipeline.

Purpose: deliver a video/audio file to Telegram WITHOUT GitHub Actions.
Built 2026-11-11 during the GitHub Actions 'major_outage' so the pipeline
never depends on a third party being up.

Mirrors .github/workflows/ytdl.yml exactly:
  1. download (cookie-capable YT clients first, then no-cookie android/ios)
  2. normalize to H.264 / yuv420p / faststart  (the black-screen fix)
  3. compress under the 50MB Bot API limit (pass1 CRF30/720p, pass2 CRF35/480p)
  4. upload via Bot API sendVideo / sendAudio / sendDocument

Usage:
  python local_run.py "URL" ["caption"] [max_videos] [mode] [chat_id]
    mode: video (default) | audio
"""
import os
import re
import sys
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import requests

HOME = Path(os.path.expanduser("~"))
COOKIES = HOME / ".gemini" / "combined_cookies.txt"

BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "8215831607:AAGxm_xwJvbNq897jEyO1DM1jTj96Wkepfo")
DEFAULT_CHAT = os.environ.get("TG_CHAT_ID", "809632408")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")

# H.264-first: never send AV1/VP9/HEVC raw (blank black screen on Telegram Android)
FORMAT = ("bestvideo[vcodec^=avc1][ext=mp4][height<=1080]+bestaudio[ext=m4a]/"
          "bestvideo[ext=mp4][height<=1080]+bestaudio[ext=m4a]/best[ext=mp4]/best")

YT_COOKIE_CLIENTS = ["web", "web_safari", "tv", "mweb", "web_creator", "web_embedded"]
YT_NOCOOKIE_CLIENTS = ["android", "ios"]

MAX_UPLOAD = 48 * 1024 * 1024  # stay under Telegram's 50MB hard limit


def log(msg):
    print(msg, flush=True)


def run(cmd, **kw):
    log("  $ " + " ".join(str(c) for c in cmd[:8]) + (" ..." if len(cmd) > 8 else ""))
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", **kw)


def cookies_ok():
    if not COOKIES.exists() or COOKIES.stat().st_size == 0:
        return False
    try:
        first = COOKIES.read_text(encoding="ascii", errors="ignore").split("\n", 1)[0]
        return "Netscape HTTP Cookie File" in first
    except Exception:
        return False


def yt_dlp(args, workdir):
    base = [sys.executable, "-m", "yt_dlp", "--no-warnings", "--ignore-errors",
            "--yes-playlist", "--restrict-filenames",
            "--remote-components", "ejs:github", "--js-runtimes", "node:node",
            "--merge-output-format", "mp4",
            "-o", str(Path(workdir) / "%(playlist_index)03d-%(title).80s.%(ext)s")]
    return run(base + args, cwd=workdir)


def download(url, workdir, max_videos, mode):
    items = [] if str(max_videos) == "0" else ["--playlist-end", str(max_videos)]
    is_yt = bool(re.search(r"youtube\.com|youtu\.be", url))

    audio_opts = (["-x", "--audio-format", "mp3", "--audio-quality", "0",
                   "--embed-thumbnail", "--add-metadata", "-f", "bestaudio/best"]
                  if mode == "audio" else ["-f", FORMAT])

    has_cookies = cookies_ok()
    if has_cookies:
        log("[cookies] OK -> %s" % COOKIES)
    else:
        log("[cookies] MISSING/invalid -> unauthenticated")

    if is_yt and has_cookies:
        log("[path 1] YouTube cookie-capable clients (cloud-IP bot-wall workaround)")
        for client in YT_COOKIE_CLIENTS:
            log("[client] %s (with cookies)" % client)
            r = yt_dlp(["--impersonate", "Chrome", "--user-agent", UA,
                        "--cookies", str(COOKIES),
                        "--extractor-args", "youtube:player_client=%s;skip=webpage" % client]
                       + audio_opts + items + [url], workdir)
            if any(Path(workdir).glob("*")):
                log("[ok] client '%s' succeeded" % client)
                return True
            tail = (r.stderr or "").strip().splitlines()[-3:]
            for t in tail:
                log("      %s" % t)
    if is_yt:
        log("[path 2] YouTube no-cookie clients (residential path)")
        for client in YT_NOCOOKIE_CLIENTS:
            log("[client] %s (no cookies)" % client)
            yt_dlp(["--impersonate", "Chrome", "--user-agent", UA,
                    "--extractor-args", "youtube:player_client=%s;skip=webpage" % client]
                   + audio_opts + items + [url], workdir)
            if any(Path(workdir).glob("*")):
                log("[ok] client '%s' succeeded" % client)
                return True

    log("[path 3] generic download" + (" + cookies" if has_cookies else ""))
    args = ["--impersonate", "Chrome", "--user-agent", UA]
    if has_cookies:
        args += ["--cookies", str(COOKIES)]
    r = yt_dlp(args + audio_opts + items + [url], workdir)
    if any(Path(workdir).glob("*")):
        return True
    tail = (r.stderr or "").strip().splitlines()[-5:]
    for t in tail:
        log("      %s" % t)
    return False


def probe(path):
    r = run(["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name,pix_fmt",
             "-of", "csv=p=0", str(path)])
    parts = [p.strip() for p in (r.stdout or "").strip().split(",") if p.strip()]
    return (parts + ["", ""])[:2]


def normalize(src, workdir):
    """Force 8-bit H.264/yuv420p -> the Telegram Android black-screen fix."""
    codec, pix = probe(src)
    out = Path(workdir) / (Path(src).stem + "_norm.mp4")
    if codec == "h264" and pix == "yuv420p":
        log("[normalize] already h264/yuv420p -> fast remux")
        run(["ffmpeg", "-y", "-i", str(src), "-c", "copy",
             "-movflags", "+faststart", str(out)])
    else:
        log("[normalize] %s/%s -> re-encode H.264/yuv420p" % (codec or "?", pix or "?"))
        run(["ffmpeg", "-y", "-i", str(src),
             "-c:v", "libx264", "-preset", "fast", "-crf", "23",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
             "-movflags", "+faststart",
             "-vf", scale_filter(src, 1080),
             str(out)])
    return out if out.exists() and out.stat().st_size > 0 else src


def scale_filter(src, cap):
    """Build a COMMA-FREE scale filter with the cap height computed up front.

    The previous inline form  scale='min(1280,iw)':min'(720,ih)':...  had
    mangled quoting: the filter graph resolved to 0x0 dimensions, libx264
    aborted with "Could not open encoder before EOF" and ffmpeg wrote a
    ZERO-BYTE file (=> Telegram: "file must be non-empty"). Computing the
    target height in Python removes all filter-graph quoting hazards and
    guarantees we never upscale (cap = min(cap, source_height)).
    """
    r = run(["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(src)])
    h = 0
    try:
        parts = (r.stdout or "").strip().split("x")
        if len(parts) >= 2:
            h = int(parts[1])
    except Exception:
        h = 0
    if cap % 2:
        cap -= 1
    if h and h < cap:
        cap = h - (h % 2) or 2
    return "scale=-2:%d" % max(cap, 2)


def compress(path, workdir):
    size = Path(path).stat().st_size
    if size <= MAX_UPLOAD:
        return path
    log("[compress] %.1f MB > 48MB" % (size / 1048576))

    def attempt(out, crf, cap, abr):
        vf = scale_filter(path, cap)
        log("[compress] vf=%s crf=%s abr=%s" % (vf, crf, abr))
        r = run(["ffmpeg", "-y", "-i", str(path), "-c:v", "libx264",
                 "-preset", "fast", "-crf", str(crf),
                 "-c:a", "aac", "-b:a", abr, "-movflags", "+faststart",
                 "-vf", vf, str(out)])
        ok = out.exists() and out.stat().st_size > 0
        if not ok:
            log("[compress] FAILED -> %s" % out.name)
            for t in (r.stderr or "").strip().splitlines()[-4:]:
                log("      %s" % t)
        return ok

    p1 = Path(workdir) / (Path(path).stem + "_c1.mp4")
    if attempt(p1, 30, 720, "128k") and p1.stat().st_size <= MAX_UPLOAD:
        log("[compress] pass1 ok -> %.1f MB" % (p1.stat().st_size / 1048576))
        return str(p1)
    log("[compress] pass1 still over limit -> pass2 480p")
    p2 = Path(workdir) / (Path(path).stem + "_c2.mp4")
    if attempt(p2, 35, 480, "96k"):
        log("[compress] pass2 -> %.1f MB" % (p2.stat().st_size / 1048576))
        return str(p2)
    return path


def upload(path, caption, chat_id, mode):
    path = Path(path)
    log("[upload] %s (%.1f MB)" % (path.name, path.stat().st_size / 1048576))
    field = "sendAudio" if mode == "audio" else "sendVideo"
    method_key = "audio" if mode == "audio" else "video"

    def send(m, payload, files):
        url = "https://api.telegram.org/bot%s/%s" % (BOT_TOKEN, m)
        return requests.post(url, data=payload, files=files, timeout=300)

    with open(path, "rb") as f:
        r = send(field, {"chat_id": chat_id, "caption": caption,
                         "supports_streaming": "true"},
                 {method_key: (path.name, f, "application/octet-stream")})
    ok = False
    try:
        ok = bool(r.json().get("ok"))
    except Exception:
        pass
    log("[upload] %s -> %s" % (field, "ok:true" if ok else "FAILED: " + r.text[:300]))

    if not ok:  # fall back to document (no 50MB transcode surprise)
        log("[upload] retry as document")
        with open(path, "rb") as f:
            r = send("sendDocument", {"chat_id": chat_id, "caption": caption},
                     {"document": (path.name, f, "application/octet-stream")})
        try:
            ok = bool(r.json().get("ok"))
        except Exception:
            ok = False
        log("[upload] sendDocument -> %s" % ("ok:true" if ok else r.text[:300]))
    return ok


def main():
    if len(sys.argv) < 2:
        log(__doc__)
        return 2
    url = sys.argv[1]
    caption = sys.argv[2] if len(sys.argv) > 2 else "From Albedo (local)"
    max_videos = sys.argv[3] if len(sys.argv) > 3 else "1"
    mode = (sys.argv[4] if len(sys.argv) > 4 else "video").lower()
    chat_id = sys.argv[5] if len(sys.argv) > 5 else DEFAULT_CHAT

    workdir = Path(tempfile.mkdtemp(prefix="yt2tg_"))
    log("workdir: %s" % workdir)
    log("url: %s | mode: %s | max: %s | chat: %s" % (url, mode, max_videos, chat_id))

    try:
        if not download(url, workdir, max_videos, mode):
            log("RESULT: FAILED (download)")
            return 1

        files = [p for p in sorted(workdir.glob("*")) if p.is_file()]
        if not files:
            log("RESULT: FAILED (no output file)")
            return 1
        src = files[0]
        log("[download] got %s (%.1f MB)" % (src.name, src.stat().st_size / 1048576))

        final = src
        if mode != "audio":
            final = normalize(src, workdir)
            final = compress(final, workdir)
        elif Path(final).stat().st_size > MAX_UPLOAD:
            final = compress(final, workdir)

        ok = upload(final, caption, chat_id, mode)
        log("RESULT: %s" % ("SUCCESS" if ok else "FAILED (upload)"))
        return 0 if ok else 1
    finally:
        if os.environ.get("KEEP_WORKDIR") != "1":
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
