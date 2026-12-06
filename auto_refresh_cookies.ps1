# auto_refresh_cookies.ps1 — Headless/CDP automatic cookie refresh for yt2telegram
# Safe & ban-free: reads your own local Edge session (no extra login requests),
# live-validates with yt-dlp, and pushes YT_COOKIES to GitHub Secrets.
param([switch]$Force)

$ErrorActionPreference = "Stop"
$RepoDir = "C:\Users\ahmed\yt2telegram"
$StatePath = "C:\Users\ahmed\.gemini\refresh_state.json"
$EdgeUserData = "$env:LOCALAPPDATA\Microsoft\Edge\User Data"

$pyScript = @'
import json, os, sys
from playwright.sync_api import sync_playwright

state_path = sys.argv[1]
user_data = sys.argv[2]

with sync_playwright() as p:
    # Try attaching to an already-running Edge CDP if available, else launch persistent context
    ctx = None
    browser = None
    for port in (9222, 9223):
        try:
            browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=2000)
            if browser.contexts:
                ctx = browser.contexts[0]
                break
        except Exception:
            browser = None
    if ctx is not None:
        ctx.storage_state(path=state_path)
        print("[auto_refresh] Extracted storageState via live CDP")
    else:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=user_data,
            channel="msedge",
            headless=True,
            args=["--profile-directory=Default", "--no-first-run"],
        )
        ctx.storage_state(path=state_path)
        ctx.close()
        print("[auto_refresh] Extracted storageState via headless Edge profile")
'@

$tmpPy = "$env:TEMP\auto_dump_edge_state.py"
[System.IO.File]::WriteAllText($tmpPy, $pyScript, (New-Object System.Text.UTF8Encoding($false)))

& python $tmpPy $StatePath $EdgeUserData
if ($LASTEXITCODE -ne 0) {
  Write-Host "[WARN] Edge profile may be locked without CDP; falling back to existing state if fresh." -ForegroundColor Yellow
}

$argsList = @("-ExecutionPolicy", "Bypass", "-File", "$RepoDir\refresh_cookies.ps1", "-Push")
if ($Force) { $argsList += "-Force" }
& powershell @argsList
