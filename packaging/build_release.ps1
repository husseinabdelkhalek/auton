$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Py = Join-Path $Root ".venv\Scripts\python.exe"
$DistDir = Join-Path $Root "dist"
$Version = "0.3.0"
$ExtVersion = "2.5.0"

New-Item -ItemType Directory -Force -Path $DistDir | Out-Null

Write-Host "[1/4] Packaging Chrome Web Store extension ZIP..."
$ExtZip = Join-Path $DistDir "Auton-Extension-v$ExtVersion.zip"
if (Test-Path $ExtZip) { Remove-Item $ExtZip -Force }
Compress-Archive -Path (Join-Path $Root "extension\*") -DestinationPath $ExtZip -CompressionLevel Optimal
Write-Host "  -> $ExtZip"

Write-Host "[2/4] Checking PyInstaller..."
$PyInstallerExe = Join-Path $Root ".venv\Scripts\pyinstaller.exe"
if (-not (Test-Path $PyInstallerExe)) {
    Write-Host "  Installing PyInstaller into .venv..."
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        & uv pip install --python "$Py" pyinstaller
    } else {
        & $Py -m pip install --quiet pyinstaller
    }
    $pipCode = $LASTEXITCODE
    $ErrorActionPreference = $prevPref
    if ($pipCode -ne 0) { throw "Failed to install PyInstaller (exit $pipCode)" }
}

Write-Host "[3/4] Building Auton.exe and AutonMCP.exe..."
$IconPath = Join-Path $Root "assets\icon.ico"
$OutAppDir = Join-Path $DistDir "Auton"
if (Test-Path $OutAppDir) { Remove-Item $OutAppDir -Recurse -Force }

$prevPref = $ErrorActionPreference
$ErrorActionPreference = "Continue"
& $Py -m PyInstaller --noconfirm --clean --onedir --windowed `
    --name "Auton" `
    --icon "$IconPath" `
    --add-data "assets;assets" `
    --add-data "extension;extension" `
    --collect-submodules "desktop_controller" `
    run_ui.py
$uiCode = $LASTEXITCODE
if ($uiCode -ne 0) { throw "PyInstaller UI build failed (exit $uiCode)" }

& $Py -m PyInstaller --noconfirm --clean --onefile --console `
    --name "AutonMCP" `
    --distpath "$OutAppDir" `
    --collect-submodules "mcp.server" `
    --collect-submodules "mcp.shared" `
    --exclude-module "mcp.cli" `
    run_mcp.py
$mcpCode = $LASTEXITCODE
$ErrorActionPreference = $prevPref
if ($mcpCode -ne 0) { throw "PyInstaller MCP build failed (exit $mcpCode)" }

# Copy extension folder alongside EXE for easy access
Copy-Item -Path (Join-Path $Root "extension") -Destination (Join-Path $OutAppDir "extension") -Recurse -Force

Write-Host "[4/4] Creating distributable packages..."
$PortableZip = Join-Path $DistDir "Auton-v$Version-Windows-Portable.zip"
if (Test-Path $PortableZip) { Remove-Item $PortableZip -Force }
Compress-Archive -Path "$OutAppDir\*" -DestinationPath $PortableZip -CompressionLevel Optimal
Write-Host "  -> Portable ZIP: $PortableZip"

$Iscc = @(
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if ($Iscc) {
    Write-Host "  Found Inno Setup: $Iscc — compiling Setup.exe..."
    & $Iscc (Join-Path $Root "packaging\AntigravityPilot.iss")
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup compilation failed" }
    Write-Host "  -> Installer EXE ready in $DistDir"
} else {
    Write-Host "  Note: Inno Setup 6 not installed yet. Install it to compile packaging\AntigravityPilot.iss into Setup.exe."
}

Write-Host "DONE!"
