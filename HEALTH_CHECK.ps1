# HEALTH_CHECK.ps1 — One-command pipeline health check
# Usage: powershell -File HEALTH_CHECK.ps1

param([switch]$Verbose)

$Repo = "ana-joker/yt2telegram"
Write-Host "=== YT2TELEGRAM HEALTH CHECK $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') ===" -ForegroundColor Cyan

# 1. GH auth
Write-Host "`n[1] GH CLI auth" -ForegroundColor White
gh auth status 2>&1 | Write-Host

# 2. Secrets age
Write-Host "`n[2] GH Secrets" -ForegroundColor White
gh secret list --repo $Repo 2>&1 | Write-Host
$yt = gh secret list --repo $Repo 2>&1 | Select-String "YT_COOKIES"
if ($yt -match "2026-08-1[0-9]") { Write-Host "[WARN] YT_COOKIES stale (>1 week old) — run refresh_cookies.ps1 -Push" -ForegroundColor Yellow }
elseif ($yt -match (Get-Date -Format "yyyy-MM-dd")) { Write-Host "[OK] YT_COOKIES fresh (today)" -ForegroundColor Green }
else { Write-Host "[INFO] YT_COOKIES age check: $yt" -ForegroundColor DarkGray }

# 3. Recent runs
Write-Host "`n[3] Last 10 runs" -ForegroundColor White
gh run list --repo $Repo --limit 10 2>&1 | Write-Host
$fails = gh run list --repo $Repo --limit 20 --status failure 2>&1
if ($fails) { Write-Host "`nRecent failures:" -ForegroundColor Yellow; $fails | Write-Host }

# 4. Local workflow syntax check
Write-Host "`n[4] Local workflow YAML check" -ForegroundColor White
if (Test-Path "C:\Users\ahmed\yt2telegram\.github\workflows\ytdl.yml") {
  $lines = (Get-Content "C:\Users\ahmed\yt2telegram\.github\workflows\ytdl.yml" | Measure-Object -Line).Lines
  Write-Host "ytdl.yml exists: $lines lines" -ForegroundColor Green
  if (Select-String -Path "C:\Users\ahmed\yt2telegram\.github\workflows\ytdl.yml" -Pattern "Notify Failure" -Quiet) { Write-Host "[OK] Failure notify present" -ForegroundColor Green }
  else { Write-Host "[FAIL] Failure notify MISSING" -ForegroundColor Red }
  if (Select-String -Path "C:\Users\ahmed\yt2telegram\.github\workflows\ytdl.yml" -Pattern "timeout 180" -Quiet) { Write-Host "[OK] Timeout guards present" -ForegroundColor Green }
} else { Write-Host "[FAIL] ytdl.yml missing!" -ForegroundColor Red }

# 5. Trigger.sh health
Write-Host "`n[5] trigger.sh" -ForegroundColor White
if (Test-Path "C:\Users\ahmed\yt2telegram\trigger.sh") {
  $t = Get-Content "C:\Users\ahmed\yt2telegram\trigger.sh" -Raw
  if ($t -match "Triggering download") { Write-Host "[OK] trigger.sh healthy" -ForegroundColor Green } else { Write-Host "[WARN] trigger.sh encoding issue" -ForegroundColor Yellow }
}

# 6. Local cookies vault
Write-Host "`n[6] Local cookie vault" -ForegroundColor White
Get-ChildItem "C:\Users\ahmed\.gemini" -Filter "*netscape*" | Sort-Object LastWriteTime -Descending | Select-Object Name, @{N="Age";E={"{0:N1}h" -f ((Get-Date)-$_.LastWriteTime).TotalHours}}, Length | Format-Table -AutoSize | Out-String | Write-Host
$combined = "C:\Users\ahmed\.gemini\combined_cookies.txt"
if (Test-Path $combined) {
  if (Select-String -Path $combined -Pattern "sessionid" -Quiet) { Write-Host "[OK] Instagram sessionid in vault" -ForegroundColor Green } else { Write-Host "[FAIL] Instagram sessionid missing!" -ForegroundColor Red }
  if (Select-String -Path $combined -Pattern "LOGIN_INFO" -Quiet) { Write-Host "[OK] YouTube LOGIN_INFO in vault" -ForegroundColor Green } else { Write-Host "[WARN] YouTube LOGIN_INFO missing" -ForegroundColor Yellow }
}

# 7. GAS poller
Write-Host "`n[7] GAS poller" -ForegroundColor White
if (Test-Path "C:\Users\ahmed\gas-projects\tg-poller\Code.gs") { Write-Host "[OK] GAS poller present" -ForegroundColor Green; Get-Content "C:\Users\ahmed\gas-projects\tg-poller\Code.gs" | Select-String "pollBot|setup|doGet" | Write-Host }
else { Write-Host "[FAIL] GAS poller missing" -ForegroundColor Red }

# 8. Edge running
Write-Host "`n[8] Edge process" -ForegroundColor White
$p = Get-Process msedge -ErrorAction SilentlyContinue | Measure-Object | Select-Object -ExpandProperty Count
if ($p -gt 0) { Write-Host "[OK] Edge running ($p processes) — cookies extractable via live method" -ForegroundColor Green }
else { Write-Host "[WARN] Edge not running — live cookie extract unavailable" -ForegroundColor Yellow }

Write-Host "`n=== HEALTH CHECK DONE ===" -ForegroundColor Cyan
Write-Host "If any [FAIL]/[WARN]: run refresh_cookies.ps1 -Push or check GitHub Actions logs" -ForegroundColor White
