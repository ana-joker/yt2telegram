# refresh_cookies.ps1 — SELF-HEALING COOKIE REFRESH (zero-kill)
# Run this WEEKLY or whenever Instagram/YouTube starts failing.
# It extracts FRESH cookies from LIVE Edge (no restart) and pushes to GitHub.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File refresh_cookies.ps1
#   powershell -ExecutionPolicy Bypass -File refresh_cookies.ps1 -Push
#
# Add to Windows Task Scheduler (weekly):
#   Task Scheduler > Create Task > Trigger: Weekly Sunday 10am > Action: powershell -File C:\Users\ahmed\yt2telegram\refresh_cookies.ps1 -Push

param(
  [switch]$Push,           # actually push to GH secret (default: dry-run)
  [switch]$Force,           # skip age check
  [int]$MaxAgeDays = 5      # refresh if secret older than this
)

$ErrorActionPreference = "Stop"
$Gemini = "C:\Users\ahmed\.gemini"
$Repo = "ana-joker/yt2telegram"

Write-Host "=== ALBEDO COOKIE REFRESH ($Repo) ===" -ForegroundColor Cyan
Write-Host "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"

# 1. Check GH secret age
try {
  $secretInfo = gh secret list --repo $Repo 2>&1 | Select-String "YT_COOKIES"
  Write-Host "Current YT_COOKIES: $secretInfo" -ForegroundColor DarkGray
  if ($secretInfo -match "2026-08-13") { Write-Host "[WARN] Secret is STALE (2026-08-13) — needs refresh!" -ForegroundColor Yellow }
} catch { Write-Host "Could not check GH secret age" -ForegroundColor Yellow }

# 2. Extract LIVE cookies via Playwright storageState (zero-kill)
# We need to call via gh? Actually we use the pre-written live_state.json if fresh, else trigger extraction.
$statePath = "$Gemini\live_state.json"
$needsExtract = $true
if (Test-Path $statePath) {
  $age = (Get-Date) - (Get-Item $statePath).LastWriteTime
  Write-Host "live_state.json age: $($age.TotalHours.ToString('F1')) hours" -ForegroundColor DarkGray
  if ($age.TotalHours -lt 2 -and !$Force) { $needsExtract = $false; Write-Host "Live state fresh (<2h), reusing" -ForegroundColor Green }
}
if ($needsExtract) {
  Write-Host "Extracting LIVE Edge cookies (storageState)... requires Edge running + Playwright MCP" -ForegroundColor Yellow
  Write-Host "Run this from opencode terminal:" -ForegroundColor White
  Write-Host "  python C:\Users\ahmed\.config\opencode\skills\cookies-export\scripts\edge_live_mcp.py --snippet" -ForegroundColor DarkGray
  Write-Host "Then via playwright-edge_browser_run_code_unsafe run storageState snippet" -ForegroundColor DarkGray
  Write-Host "For now attempting to reuse last live_state.json if exists..." -ForegroundColor Yellow
  if (-not (Test-Path $statePath)) { Write-Host "[FAIL] No live_state.json found. Extract first!" -ForegroundColor Red; exit 1 }
}

# 3. Convert state -> netscape files
Write-Host "`nConverting live_state.json -> vault files..." -ForegroundColor Cyan
python "C:\Users\ahmed\.config\opencode\skills\cookies-export\scripts\edge_live_mcp.py" --state $statePath 2>&1 | Write-Host

# 4. Rebuild combined
$combined = "$Gemini\combined_cookies_fresh_live.txt"
"# Netscape HTTP Cookie File" | Set-Content $combined -Encoding ascii
"# Generated LIVE $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') — auto-refresh" | Add-Content $combined -Encoding ascii
"" | Add-Content $combined -Encoding ascii
foreach ($file in @(
  "$Gemini\youtube_cookies_netscape.txt",
  "$Gemini\instagram_netscape.txt",
  "$Gemini\facebook_netscape.txt",
  "$Gemini\reddit_cookies_netscape.txt"
)) {
  if (Test-Path $file) {
    Get-Content $file -Encoding ascii | Where-Object { $_ -match "`t" -and $_ -notmatch "^#" } | Add-Content $combined -Encoding ascii
    Write-Host "  + $(Split-Path $file -Leaf): $((Get-Content $file | Where-Object { $_ -match "`t" } | Measure-Object -Line).Lines) cookies" -ForegroundColor DarkGray
  } else { Write-Host "  [WARN] Missing $file" -ForegroundColor Yellow }
}
$lines = (Get-Content $combined | Measure-Object -Line).Lines
Write-Host "Combined: $lines lines -> $combined" -ForegroundColor Green

# Health check
$hasIG = Select-String -Path $combined -Pattern "sessionid" -Quiet
$hasYT = Select-String -Path $combined -Pattern "LOGIN_INFO" -Quiet
$hasFB = Select-String -Path $combined -Pattern "c_user" -Quiet
if (!$hasIG) { Write-Host "[FAIL] Instagram sessionid MISSING — Instagram will fail!" -ForegroundColor Red }
else { Write-Host "[OK] Instagram sessionid present" -ForegroundColor Green }
if (!$hasYT) { Write-Host "[WARN] YouTube LOGIN_INFO missing — YouTube may fail on runner" -ForegroundColor Yellow }
else { Write-Host "[OK] YouTube LOGIN_INFO present" -ForegroundColor Green }
if (!$hasFB) { Write-Host "[WARN] Facebook c_user missing" -ForegroundColor Yellow }
else { Write-Host "[OK] Facebook c_user present" -ForegroundColor Green }
if (!$hasIG -or !$hasYT) { Write-Host "Aborting push due to missing critical cookies" -ForegroundColor Red; exit 1 }

# 5. Base64 + push
$raw = Get-Content $combined -Raw -Encoding ascii
$bytes = [System.Text.Encoding]::ASCII.GetBytes($raw)
$b64 = [Convert]::ToBase64String($bytes)
$b64 | Set-Content "$Gemini\combined_b64.txt" -NoNewline -Encoding ascii
Write-Host "Base64: $($b64.Length) chars" -ForegroundColor DarkGray

if ($Push) {
  Write-Host "`nPushing to GH secret YT_COOKIES..." -ForegroundColor Cyan
  $b64 | gh secret set YT_COOKIES --repo $Repo 2>&1 | Write-Host
  if ($LASTEXITCODE -eq 0) {
    Write-Host "[OK] YT_COOKIES updated!" -ForegroundColor Green
    gh secret list --repo $Repo 2>&1 | Write-Host
    Copy-Item $combined "$Gemini\combined_cookies.txt" -Force
    Write-Host "Backup updated: $Gemini\combined_cookies.txt" -ForegroundColor DarkGray
    # Notify via TG (optional)
    # curl -s -F "chat_id=809632408" -F "text=[OK] Cookies auto-refreshed $(Get-Date -Format 'yyyy-MM-dd HH:mm')" "https://api.telegram.org/bot$env:TG_BOT_TOKEN/sendMessage" | Out-Null
  } else { Write-Host "[FAIL] GH push failed!" -ForegroundColor Red; exit 1 }
} else {
  Write-Host "`nDry-run done. Add -Push to actually update GH secret." -ForegroundColor Yellow
  Write-Host "  powershell -File refresh_cookies.ps1 -Push" -ForegroundColor White
}
Write-Host "`nDone." -ForegroundColor Cyan
