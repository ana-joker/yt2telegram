# refresh_cookies.ps1 — SELF-HEALING COOKIE REFRESH (zero-kill, LIVE-VALIDATED)
# Run this WEEKLY or whenever Instagram/YouTube starts failing.
# Extracts FRESH cookies from LIVE Edge (no restart) and pushes to GitHub.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File refresh_cookies.ps1
#   powershell -ExecutionPolicy Bypass -File refresh_cookies.ps1 -Push
#   powershell -ExecutionPolicy Bypass -File refresh_cookies.ps1 -Push -Force -SkipValidate
#
# ============================================================================
# 2026-11-15 REWRITE — three bugs in the previous version caused a
# self-perpetuating failure loop ("Download FAILED ... run refresh_cookies.ps1"):
#
#   BUG 1 (fatal): `Where-Object { $_ -match "`t" -and $_ -notmatch "^#" }`
#     stripped EVERY `#HttpOnly_` line. On Instagram/Facebook/YouTube the auth
#     cookies (sessionid, c_user, SID, LOGIN_INFO, __Secure-3PSID) are ALL
#     HttpOnly, so the exporter produced a well-formed file containing ZERO
#     auth cookies.
#
#   BUG 2 (fatal): it copied the export over combined_cookies.txt without
#     normalising the Netscape domain flag. `.youtube.com<TAB>FALSE` violates
#     cookiejar's assert domain_specified == initial_dot, so every LOCAL tool
#     died with CookieLoadError while the runner (which repairs flags) looked
#     fine. Silent split-brain between local and cloud.
#
#   BUG 3 (fatal): the only health check was "does the string `sessionid`
#     appear in the file". A cookie file can contain a perfectly formatted,
#     perfectly expired sessionid and sail straight through. It was pushed,
#     and every request then carried a dead session => Instagram answered with
#     a login wall / empty body => "Failed to parse JSON ... Expecting value".
#     A DEAD COOKIE IS WORSE THAN NO COOKIE.
#
# This version: builds from the storageState JSON, preserves HttpOnly, always
# writes a correct domain flag, live-validates with yt-dlp (the exact tool the
# runner uses), and if a platform's session is dead it DROPS that platform's
# cookies instead of shipping poison.
# ============================================================================

param(
  [switch]$Push,          # actually push to GH secret (default: dry-run)
  [switch]$Force,         # skip freshness check / proceed on inconclusive probe
  [switch]$SkipValidate,  # dangerously skip the live yt-dlp probe
  [int]$MaxAgeDays = 5,
  [string]$State,         # override storageState path
  [string]$OutDir         # override output directory (safe sandbox testing)
)

$ErrorActionPreference = "Stop"
$Gemini = "C:\Users\ahmed\.gemini"
$Repo = "ana-joker/yt2telegram"
if (-not $State)  { $State  = "$Gemini\refresh_state.json" }
if (-not $OutDir) { $OutDir = $Gemini }
$stPath = $State
$OUT_COMBINED = Join-Path $OutDir "combined_cookies.txt"
$OUT_B64 = Join-Path $OutDir "combined_b64.txt"

# Stable public probe vectors (one per platform we authenticate)
$IG_PROBE = "https://www.instagram.com/reel/Dewm7FeRErn/"
$IG_DOMAIN = "instagram.com"

$KEEP_DOMAINS = @("youtube.com", "instagram.com", "facebook.com", "reddit.com",
                  "tiktok.com", "x.com", "twitter.com")

function Write-Head($t) { Write-Host "`n=== $t ===" -ForegroundColor Cyan }

function Get-DomainKey([string]$dom) {
  $bare = $dom.TrimStart('.')
  return ($KEEP_DOMAINS | Where-Object { $bare -eq $_ -or $bare.EndsWith("." + $_) } | Select-Object -First 1)
}

# Build a correct Netscape file. $excludeDomains = cookie domains to omit.
function Build-Netscape($cookies, $excludeDomains, [string]$outPath) {
  $lines = New-Object System.Collections.Generic.List[string]
  $lines.Add("# Netscape HTTP Cookie File")
  $lines.Add("# Generated LIVE $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') from storageState")

  $perDomain = @{}
  $skipped = 0

  foreach ($c in $cookies) {
    $dom = [string]$c.domain
    if (-not $dom) { $skipped++; continue }
    $key = Get-DomainKey $dom
    if (-not $key) { $skipped++; continue }
    if ($excludeDomains -contains $key) { $skipped++; continue }

    # HttpOnly cookies MUST keep the #HttpOnly_ prefix — this is what the old
    # version destroyed, and it is where every auth cookie lives.
    $prefix = if ($c.httpOnly) { "#HttpOnly_" } else { "" }

    # Netscape invariant: domain_specified == initial_dot
    # A leading dot requires TRUE; anything else requires FALSE.
    $flag = if ($dom.StartsWith('.')) { "TRUE" } else { "FALSE" }
    $sec  = if ($c.secure) { "TRUE" } else { "FALSE" }
    $exp  = 2147483647
    if ($c.expires) {
      try { $e = [double]$c.expires; if ($e -gt 0) { $exp = [int64][math]::Round($e) } } catch { }
    }
    $path = if ($c.path) { [string]$c.path } else { "/" }

    $lines.Add("$prefix$dom`t$flag`t$path`t$sec`t$exp`t$($c.name)`t$($c.value)")

    if (-not $perDomain.ContainsKey($key)) { $perDomain[$key] = 0 }
    $perDomain[$key]++
  }

  # LF endings, no BOM — a BOM breaks the "# Netscape" first-line check.
  [System.IO.File]::WriteAllText($outPath, (($lines -join "`n") + "`n"),
    (New-Object System.Text.UTF8Encoding($false)))

  return [pscustomobject]@{ PerDomain = $perDomain; Skipped = $skipped; Lines = $lines.Count }
}

function Test-CookieFormat([string]$p) {
  # Native stderr must not trip $ErrorActionPreference='Stop' (PS 5.1 turns
  # native stderr into ErrorRecord and throws). Scope it locally.
  $ErrorActionPreference = 'Continue'
  $py = @'
import http.cookiejar as cj, sys
p = sys.argv[1]
j = cj.MozillaCookieJar(p)
j.load(ignore_discard=True, ignore_expires=True)
ck = list(j)
ho = sum(1 for l in open(p, errors="ignore") if l.startswith("#HttpOnly_"))
print(f"loadable={len(ck)} httponly_lines={ho}")
names = {c.name for c in ck}
for want in ("sessionid", "c_user", "LOGIN_INFO"):
    print(f"  {want}: {'YES' if want in names else 'no'}")
assert len(ck) > 0, "cookiejar loaded ZERO cookies"
assert ho > 0, "ZERO #HttpOnly_ lines - auth cookies were stripped again"
'@
  $tmp = "$env:TEMP\ck_selftest.py"
  [System.IO.File]::WriteAllText($tmp, $py, (New-Object System.Text.UTF8Encoding($false)))
  $out = & python $tmp $p 2>&1
  $out | ForEach-Object { Write-Host "  $_" -ForegroundColor DarkGray }
  return ($LASTEXITCODE -eq 0)
}

function Test-Ytdlp([string[]]$extraArgs, [string]$url) {
  $ErrorActionPreference = 'Continue'   # native stderr must not abort the script
  $base = @("-m", "yt_dlp", "--no-warnings", "--simulate", "--print", "%(id)s") + $extraArgs + @($url)
  $out = & python @base 2>&1
  $joined = ($out -join " ")
  return [pscustomobject]@{ Ok = ($LASTEXITCODE -eq 0 -and $joined -match "\w{5,}"); Out = $joined }
}

Write-Host "=== ALBEDO COOKIE REFRESH (live-validated) ===" -ForegroundColor Cyan
Write-Host "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"

# ---------------------------------------------------------------- 1. secret age
try {
  $secretLine = gh secret list --repo $Repo 2>&1 | Select-String "YT_COOKIES"
  Write-Host "Current YT_COOKIES: $secretLine" -ForegroundColor DarkGray
} catch { Write-Host "Could not read GH secret age" -ForegroundColor Yellow }

# ------------------------------------------------------- 2. locate a live state
Write-Head "1. LIVE browser state"
if (-not (Test-Path $stPath)) {
  Write-Host "[FAIL] No storageState found: $stPath" -ForegroundColor Red
  Write-Host "Extract it first from an opencode session (Edge must be logged in):" -ForegroundColor Yellow
  Write-Host "  tools['playwright-edge'].browser_run_code_unsafe({" -ForegroundColor DarkGray
  Write-Host "    code: `"async (page) => { await page.context().storageState({ path: '$stPath' }); return 'ok'; }`"" -ForegroundColor DarkGray
  Write-Host "  })" -ForegroundColor DarkGray
  exit 1
}
$age = (Get-Date) - (Get-Item $stPath).LastWriteTime
Write-Host "storageState age: $($age.TotalHours.ToString('F1')) hours" -ForegroundColor DarkGray
if ($age.TotalDays -gt $MaxAgeDays -and -not $Force) {
  Write-Host "[FAIL] State is $($age.TotalDays.ToString('F1')) days old (> $MaxAgeDays). Re-extract, or pass -Force." -ForegroundColor Red
  exit 1
}

$stateObj = Get-Content $stPath -Raw | ConvertFrom-Json
if (-not $stateObj.cookies) { Write-Host "[FAIL] state JSON has no cookies[]" -ForegroundColor Red; exit 1 }
Write-Host "  $($stateObj.cookies.Count) cookies in state" -ForegroundColor DarkGray

# ------------------------------------------- 3. build (all domains)
Write-Head "2. Build Netscape (HttpOnly preserved, flags correct)"
$build = Build-Netscape $stateObj.cookies @() $OUT_COMBINED
foreach ($k in ($build.PerDomain.Keys | Sort-Object)) {
  Write-Host ("  {0,-14} {1,4} cookies" -f $k, $build.PerDomain[$k]) -ForegroundColor DarkGray
}
Write-Host "  (ignored $($build.Skipped) unrelated cookies)" -ForegroundColor DarkGray

# ---------------------------------------------------------- 4. format self-test
Write-Head "3. Format self-test (python cookiejar — what local tools use)"
$fmtOk = Test-CookieFormat $OUT_COMBINED
if (-not $fmtOk) {
  Write-Host "[FAIL] Netscape self-test failed - NOT pushing" -ForegroundColor Red
  exit 1
}
Write-Host "  [OK] format valid" -ForegroundColor Green

# --------------------------------------------------- 5. LIVE auth validation
Write-Head "4. Live auth probe (yt-dlp with vs without cookies)"
$exclude = @()

if ($SkipValidate) {
  Write-Host "[SKIP] -SkipValidate passed - shipping UNVERIFIED cookies" -ForegroundColor Yellow
} else {
  $withCk = Test-Ytdlp @("--cookies", $OUT_COMBINED) $IG_PROBE
  $anon   = Test-Ytdlp @() $IG_PROBE

  Write-Host "  Instagram, with cookies : $(if($withCk.Ok){'PASS'}else{'FAIL'})" -ForegroundColor $(if($withCk.Ok){'Green'}else{'Red'})
  Write-Host "  Instagram, anonymous    : $(if($anon.Ok){'PASS'}else{'FAIL'})" -ForegroundColor $(if($anon.Ok){'Green'}else{'Red'})

  if ($withCk.Ok) {
    Write-Host "  [OK] Instagram session is ALIVE - keeping IG cookies" -ForegroundColor Green
  } elseif ($anon.Ok) {
    # The exact production failure mode: dead session > login wall, anon fine.
    Write-Host "  [DEAD] Instagram cookies are POISON (anon works, authenticated does not)." -ForegroundColor Red
    Write-Host "         Edge is NOT logged in to Instagram (no valid sessionid)." -ForegroundColor Yellow
    Write-Host "         => DROPPING instagram.com from the bundle so requests stay anonymous." -ForegroundColor Yellow
    Write-Host "         To restore IG auth: sign in at instagram.com in Edge, re-extract, rerun." -ForegroundColor Yellow
    $exclude += $IG_DOMAIN

    $build = Build-Netscape $stateObj.cookies $exclude $OUT_COMBINED
    Write-Host "  rebuilt without IG: $($build.Lines) lines, kept: $((($build.PerDomain.Keys | Sort-Object) -join ', '))" -ForegroundColor DarkGray
    if (-not (Test-CookieFormat $OUT_COMBINED)) {
      Write-Host "[FAIL] rebuilt bundle failed self-test - NOT pushing" -ForegroundColor Red
      exit 1
    }
    # Sanity: anonymous must still work with the bundle (dead cookies gone)
    $recheck = Test-Ytdlp @("--cookies", $OUT_COMBINED) $IG_PROBE
    Write-Host "  Instagram, cleaned bundle: $(if($recheck.Ok){'PASS'}else{'FAIL'})" -ForegroundColor $(if($recheck.Ok){'Green'}else{'Red'})
    if (-not $recheck.Ok) {
      Write-Host "[WARN] cleaned bundle still fails - likely 429 rate limiting, not cookies." -ForegroundColor Yellow
      if (-not $Force) { Write-Host "       Re-run later, or pass -Force." -ForegroundColor Yellow; exit 1 }
    }
  } else {
    Write-Host "  [WARN] both paths failed - Instagram is rate-limiting (429) or access-restricted." -ForegroundColor Yellow
    Write-Host "         Cannot distinguish dead cookies from a 429." -ForegroundColor Yellow
    if (-not $Force) { Write-Host "         Re-run later, or pass -Force." -ForegroundColor Yellow; exit 1 }
    Write-Host "  [FORCE] proceeding" -ForegroundColor Yellow
  }

  # --- YouTube advisory (documented 'LOGGED_IN' probe from the skill) --------
  # Not a drop-trigger: the workflow has a no-cookie android/ios PATH 2 for
  # YouTube, so dead YT cookies degrade rather than break. Still worth knowing.
  if ($build.PerDomain.ContainsKey("youtube.com")) {
    try {
      $ErrorActionPreference = 'Continue'
      $ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
      $tmpHtml = "$env:TEMP\yt_login_probe.html"
      & curl.exe -s -m 45 -b $OUT_COMBINED -A $ua "https://www.youtube.com/" -o $tmpHtml 2>&1 | Out-Null
      $loggedIn = $false
      if (Test-Path $tmpHtml) {
        $loggedIn = (Select-String -Path $tmpHtml -Pattern '"LOGGED_IN":true' -Quiet)
      }
      if ($loggedIn) {
        Write-Host "  YouTube LOGGED_IN   : TRUE  [OK] session alive" -ForegroundColor Green
      } else {
        Write-Host "  YouTube LOGGED_IN   : FALSE [WARN] YT session dead - runner falls back to no-cookie android/ios PATH 2" -ForegroundColor Yellow
        Write-Host "         Sign in to youtube.com in Edge and re-extract to restore authenticated downloads." -ForegroundColor Yellow
      }
      Remove-Item $tmpHtml -Force -ErrorAction SilentlyContinue
    } catch {
      Write-Host "  YouTube probe skipped ($($_.Exception.Message))" -ForegroundColor DarkGray
    }
  }
}

# ------------------------------------------------------------ 6. base64 + push
Write-Head "5. Base64 + push"
$b64 = [Convert]::ToBase64String([System.IO.File]::ReadAllBytes($OUT_COMBINED))
[System.IO.File]::WriteAllText($OUT_B64, $b64, (New-Object System.Text.ASCIIEncoding))
Write-Host "Base64: $($b64.Length) chars | combined: $((Get-Item $OUT_COMBINED).Length) bytes" -ForegroundColor DarkGray
if ($exclude.Count -gt 0) {
  Write-Host "Excluded platforms: $($exclude -join ', ')" -ForegroundColor Yellow
}

if ($Push) {
  # cmd redirect keeps the multi-KB string newline-free (PowerShell pipes mangle it)
  cmd /c "gh secret set YT_COOKIES --repo $Repo < `"$OUT_B64`"" 2>&1 | Write-Host
  if ($LASTEXITCODE -eq 0) {
    Write-Host "[OK] YT_COOKIES updated!" -ForegroundColor Green
    gh secret list --repo $Repo 2>&1 | Write-Host
    Copy-Item $OUT_COMBINED "$Gemini\combined_cookies.prev.txt" -Force -ErrorAction SilentlyContinue
    Write-Host "Backup: $Gemini\combined_cookies.prev.txt" -ForegroundColor DarkGray
  } else {
    Write-Host "[FAIL] GH push failed!" -ForegroundColor Red
    exit 1
  }
} else {
  Write-Host "`nDry-run done. Add -Push to actually update GH secret." -ForegroundColor Yellow
  Write-Host "  powershell -File refresh_cookies.ps1 -Push" -ForegroundColor White
}

Write-Host "`nDone." -ForegroundColor Cyan
