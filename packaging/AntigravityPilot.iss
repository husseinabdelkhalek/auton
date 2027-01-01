; Antigravity Pilot — Windows Installer Script (Inno Setup 6)
; Build with: iscc packaging\AntigravityPilot.iss

#define MyAppName "Auton"
#define MyAppVersion "0.3.0"
#define MyAppPublisher "Auton"
#define MyAppExeName "Auton.exe"
#define MyMcpExeName "AutonMCP.exe"

; Optional: After publishing to Chrome Web Store, paste your 32-char Extension ID below
; to auto-prompt Chrome/Brave/Edge users to enable the extension on next launch!
#define ChromeWebStoreExtId ""

[Setup]
AppId={{7A9B4C2D-6E1F-4F8A-9B0C-3D2E1F4A5B6C}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Auton
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=Auton-Setup-{#MyAppVersion}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a Desktop shortcut"; GroupDescription: "Additional icons:"
Name: "startup"; Description: "Start Antigravity Pilot automatically with Windows"; GroupDescription: "Startup:"

[Files]
Source: "..\dist\Auton\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\extension\*"; DestDir: "{app}\extension"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
; Start minimized with Windows if user checked the startup task
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "AntigravityDesktopController"; ValueData: """{app}\{#MyAppExeName}"" --minimized"; Flags: uninsdeletevalue; Tasks: startup

#if ChromeWebStoreExtId != ""
; Auto-offer Chrome Web Store extension in Chrome, Brave & Edge (zero manual Load Unpacked!)
Root: HKCU; Subkey: "Software\Google\Chrome\Extensions\{#ChromeWebStoreExtId}"; ValueType: string; ValueName: "update_url"; ValueData: "https://clients2.google.com/service/update2/crx"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\BraveSoftware\Brave-Browser\Extensions\{#ChromeWebStoreExtId}"; ValueType: string; ValueName: "update_url"; ValueData: "https://clients2.google.com/service/update2/crx"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Microsoft\Edge\Extensions\{#ChromeWebStoreExtId}"; ValueType: string; ValueName: "update_url"; ValueData: "https://clients2.google.com/service/update2/crx"; Flags: uninsdeletekey
#endif

[Run]
; Auto-register AntigravityPilotMCP.exe in ~/.gemini/antigravity/mcp_config.json
Filename: "powershell.exe"; Parameters: "-NoProfile -WindowStyle Hidden -Command ""$p = Join-Path $env:USERPROFILE '.gemini\antigravity\mcp_config.json'; New-Item -ItemType Directory -Force -Path (Split-Path $p) | Out-Null; $d = if (Test-Path $p) { try { Get-Content $p -Raw | ConvertFrom-Json } catch { [pscustomobject]@{} } } else { [pscustomobject]@{} }; if (-not $d.mcpServers) { $d | Add-Member -NotePropertyName mcpServers -NotePropertyValue ([pscustomobject]@{}) -Force }; $srv = [pscustomobject]@{ command = '{app}\{#MyMcpExeName}'; args = @(); env = [pscustomobject]@{ PYTHONUTF8 = '1' } }; $d.mcpServers | Add-Member -NotePropertyName 'antigravity-desktop' -NotePropertyValue $srv -Force; $d | ConvertTo-Json -Depth 10 | Set-Content -Path $p -Encoding UTF8"""; Flags: runhidden waituntilterminated
; Launch Antigravity Pilot right after installation
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent
