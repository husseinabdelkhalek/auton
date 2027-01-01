param(
    [Parameter(Mandatory = $true)]
    [string]$Version,

    [string]$Notes = "تحسينات في الأداء وإصلاحات عامة",
    [string]$Channel = "stable",
    [switch]$Mandatory,
    [switch]$SkipBuild,
    [switch]$SkipGitHub
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Version = $Version.Trim().TrimStart("v", "V")
if ($Version -notmatch '^\d+\.\d+\.\d+') {
    throw "Version must be semver (e.g. 0.3.1), got: $Version"
}

# Load .env.release
$EnvFile = Join-Path $Root ".env.release"
$EnvMap = @{}
if (Test-Path $EnvFile) {
    Get-Content $EnvFile | ForEach-Object {
        $line = $_.Trim()
        if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
            $idx = $line.IndexOf("=")
            $k = $line.Substring(0, $idx).Trim()
            $v = $line.Substring($idx + 1).Trim()
            $EnvMap[$k] = $v
        }
    }
}

$ServerUrl = if ($EnvMap["UPDATE_SERVER_URL"]) { $EnvMap["UPDATE_SERVER_URL"].TrimEnd("/") } else { "https://antigravity-pilot-updates.hussianabdk577.workers.dev" }
$AdminKey = $EnvMap["UPDATE_ADMIN_KEY"]
$GitHubRepo = $EnvMap["GITHUB_REPO"]

if (-not $AdminKey) {
    throw "UPDATE_ADMIN_KEY not found in .env.release"
}

Write-Host "[1/5] Syncing version v$Version across project files..."
# desktop_controller/__init__.py
$InitPy = Join-Path $Root "desktop_controller\__init__.py"
(Get-Content $InitPy -Raw) -replace '__version__\s*=\s*"[^"]+"', "__version__ = `"$Version`"" | Set-Content $InitPy -Encoding UTF8 -NoNewline

# pyproject.toml
$PyProj = Join-Path $Root "pyproject.toml"
(Get-Content $PyProj -Raw) -replace '(?m)^version\s*=\s*"[^"]+"', "version = `"$Version`"" | Set-Content $PyProj -Encoding UTF8 -NoNewline

# packaging/build_release.ps1
$BuildPs1 = Join-Path $Root "packaging\build_release.ps1"
(Get-Content $BuildPs1 -Raw) -replace '\$Version\s*=\s*"[^"]+"', "`$Version = `"$Version`"" | Set-Content $BuildPs1 -Encoding UTF8 -NoNewline

# packaging/AntigravityPilot.iss
$IssFile = Join-Path $Root "packaging\AntigravityPilot.iss"
(Get-Content $IssFile -Raw) -replace '#define MyAppVersion "[^"]+"', "#define MyAppVersion `"$Version`"" | Set-Content $IssFile -Encoding UTF8 -NoNewline

if (-not $SkipBuild) {
    Write-Host "[2/5] Building Windows packages..."
    & powershell -NoProfile -ExecutionPolicy Bypass -File $BuildPs1
    if ($LASTEXITCODE -ne 0) { throw "Build failed!" }
} else {
    Write-Host "[2/5] Skipping build (-SkipBuild)."
}

$DistDir = Join-Path $Root "dist"
$PortableZip = Join-Path $DistDir "Auton-v$Version-Windows-Portable.zip"
$SetupExe = Join-Path $DistDir "Auton-Setup-$Version.exe"

if (-not (Test-Path $PortableZip) -and -not (Test-Path $SetupExe)) {
    throw "No release artifacts found in $DistDir for v$Version"
}

Write-Host "[3/5] Computing SHA-256 checksums..."
$PortableSha = if (Test-Path $PortableZip) { (Get-FileHash -Path $PortableZip -Algorithm SHA256).Hash.ToLower() } else { "" }
$SetupSha = if (Test-Path $SetupExe) { (Get-FileHash -Path $SetupExe -Algorithm SHA256).Hash.ToLower() } else { "" }

if ($PortableSha) { Write-Host "  Portable ZIP SHA-256: $PortableSha" }
if ($SetupSha)    { Write-Host "  Setup EXE SHA-256:    $SetupSha" }

$Tag = "v$Version"
$PortableUrl = ""
$SetupUrl = ""

if (-not $SkipGitHub) {
    if (-not $GitHubRepo) { throw "GITHUB_REPO not set in .env.release" }
    Write-Host "[4/5] Uploading assets to GitHub Release $Tag ($GitHubRepo)..."
    $Assets = @()
    if (Test-Path $PortableZip) { $Assets += $PortableZip }
    if (Test-Path $SetupExe)    { $Assets += $SetupExe }

    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & gh release view $Tag --repo $GitHubRepo *> $null
    $exists = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = $prevPref

    if ($exists) {
        & gh release upload $Tag @Assets --repo $GitHubRepo --clobber
    } else {
        & gh release create $Tag @Assets --repo $GitHubRepo --title "Auton $Tag" --notes $Notes
    }
    if ($LASTEXITCODE -ne 0) { throw "GitHub Release upload failed!" }

    if (Test-Path $PortableZip) {
        $PortableUrl = "https://github.com/$GitHubRepo/releases/download/$Tag/$(Split-Path -Leaf $PortableZip)"
    }
    if (Test-Path $SetupExe) {
        $SetupUrl = "https://github.com/$GitHubRepo/releases/download/$Tag/$(Split-Path -Leaf $SetupExe)"
    }
} else {
    Write-Host "[4/5] Skipping GitHub upload (-SkipGitHub)."
    if ($GitHubRepo) {
        if (Test-Path $PortableZip) { $PortableUrl = "https://github.com/$GitHubRepo/releases/download/$Tag/$(Split-Path -Leaf $PortableZip)" }
        if (Test-Path $SetupExe)    { $SetupUrl = "https://github.com/$GitHubRepo/releases/download/$Tag/$(Split-Path -Leaf $SetupExe)" }
    }
}

Write-Host "[5/5] Registering release v$Version on Cloudflare Update Server..."
$Body = @{
    version         = $Version
    channel         = $Channel
    release_notes   = $Notes
    portable_url    = $PortableUrl
    portable_sha256 = $PortableSha
    setup_url       = $SetupUrl
    setup_sha256    = $SetupSha
    mandatory       = [bool]$Mandatory
} | ConvertTo-Json -Depth 4

$Resp = Invoke-RestMethod `
    -Uri "$ServerUrl/api/admin/releases" `
    -Method Post `
    -Headers @{ Authorization = "Bearer $AdminKey"; "Content-Type" = "application/json; charset=utf-8" } `
    -Body ([System.Text.Encoding]::UTF8.GetBytes($Body))

Write-Host ""
Write-Host "==========================================================" -ForegroundColor Green
Write-Host " Published Auton v$Version successfully!" -ForegroundColor Green
Write-Host " Dashboard: $ServerUrl" -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Green
