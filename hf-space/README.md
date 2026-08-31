---
title: YT2Telegram Bridge - DEPRECATED
emoji: ⚠️
colorFrom: gray
colorTo: red
sdk: gradio
sdk_version: 5.0.0
app_file: app.py
pinned: false
---

# ⚠️ DEPRECATED - Use GitHub Actions Pipeline

This HF Space is **legacy** and no longer maintained. The active pipeline is:
**GitHub Actions**: https://github.com/ana-joker/yt2telegram

Use:
- \./trigger.sh "URL"\ from PC
- Send URL to @CLI2ALBEDO_BOT on Telegram (auto-routes)
- \gh workflow run "Video Downloader"\

All downloads run on GitHub runners, not HF.

Zero-local-usage YouTube downloader. Paste a YouTube link, it gets downloaded
via yt-dlp and uploaded to Telegram. All cloud, no device usage.
