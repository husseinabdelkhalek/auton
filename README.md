# Auton — Universal Windows AI Desktop Controller & MCP Server

A sleek, frosted-glass Windows desktop automation hub and universal **MCP (Model Context Protocol)** server. Control native Windows apps, browsers, YouTube deep research, and web APIs from a floating taskbar capsule — and **switch between any connected AI in 1 click without opening its app**.

Works seamlessly with **OpenCode**, **Claude Code**, **Codex**, **Gemini CLI**, **Antigravity**, **VS Code Copilot**, **Cursor**, **Claude Desktop**, **Windsurf**, **Gemini / OpenAI / OpenRouter APIs**, and **100% Offline Local LLMs (Ollama / LM Studio / llama.cpp)**.

> **الدليل الكامل بالعربية:** اقرأ [docs/ARABIC_GUIDE.md](docs/ARABIC_GUIDE.md)

---

## Core Features

- **1-Click Multi-AI Switcher (No Need to Open AI Apps)**:
  - Click the AI badge right on the floating taskbar capsule to switch instantly between **OpenCode**, **Antigravity CLI**, **Claude Code**, **Codex**, **Gemini CLI**, **Offline Local LLMs (Ollama / LM Studio)**, or **Direct APIs**.
  - Dispatch tasks headlessly in the background with live progress right inside the capsule.
- **Frosted-Glass Floating Capsule (`Ctrl + Alt + Space`)**:
  - Windows 11 DWM Acrylic blur capsule docked cleanly in your taskbar or top-right corner.
  - **Direct Clipboard Image Paste (`Ctrl+V`)**: Paste screenshots (`Win+Shift+S`), copied images, or image files directly into the capsule with instant thumbnail preview.
  - **Live Mid-Task Steering** & **Interactive Question Cards**.
- **Universal 1-Click MCP Connector**:
  - Open **Settings → Assistant → توصيل الكل (Connect All)** to auto-connect **VS Code (Copilot)**, **OpenCode**, **Antigravity**, **Cursor**, **Claude Desktop**, **Windsurf**, **Cline**, and **Roo Code**.
- **Free Local Browser Extension (`extension/`)**:
  - Built-in step-by-step installer guide inside Settings (**شرح وتثبيت الإضافة**) — 100% free, zero Chrome Web Store needed, localhost-only (`127.0.0.1:47892`).
- **Smooth Background Auto-Updater**:
  - Checks for updates automatically, verifies SHA-256 checksums, downloads in the background, and updates in 1 click (or silently on exit) without touching your settings.
- **100% Offline Local LLM Support**:
  - One-click auto-detection (`فحص محلي`) for **Ollama**, **LM Studio**, **llama.cpp / LocalAI**, and **Jan** — zero internet and zero API keys required.
- **Command-First Speed & Safety**:
  - Prefers native Windows UI Automation (`uia_action`), Win32 window control, Unicode clipboard paste, silent PowerShell, and direct browser DOM actions before falling back to screenshots.
  - **`Esc × 2`** or moving your mouse pauses automation immediately (Human Takeover).
  - **`F12`**: Hard Emergency Stop.

---

## Quick Start

### Option A — Windows Portable / Installer (No Python Required)
1. Download **`Auton-v0.3.0-Windows-Portable.zip`** (or **`Auton-Setup-0.3.0.exe`**) from [**GitHub Releases**](https://github.com/husseinabdelkhalek/auton/releases).
2. Extract and run **`Auton.exe`**.
3. Open **Settings → Assistant** and click **"توصيل الكل"** to connect your installed AI apps, and click **"شرح وتثبيت الإضافة"** if you want direct browser tab control.

### Option B — Run From Source (Developers)
```powershell
git clone https://github.com/husseinabdelkhalek/auton.git
cd auton
uv venv .venv --python 3.11
uv pip install --python .venv\Scripts\python.exe -e .
.\launch_app.vbs
```

### Build & Publish a New Release
```powershell
# Build local ZIP + Setup EXE
powershell -NoProfile -ExecutionPolicy Bypass -File .\packaging\build_release.ps1

# Or build, upload to GitHub Releases, and push live update to all users in 1 command:
.\packaging\publish_release.ps1 -Version "0.3.1" -Notes "Performance improvements and fixes"
```

---

## Documentation Guides

| Guide | What It Covers |
| --- | --- |
| **[الدليل الشامل بالعربية (Arabic Guide)](docs/ARABIC_GUIDE.md)** | شرح مبسّط خطوة بخطوة للتشغيل، التبديل بين برامج الـ AI، وتثبيت إضافة المتصفح |
| **[Browser Extension Guide](docs/BROWSER_EXTENSION.md)** | Free local browser extension setup in Chrome / Brave / Edge (no store required) |
| **[Connecting AI Apps & Offline LLMs](docs/CONNECT_AI.md)** | Setup for OpenCode, VS Code Copilot, Cursor, Claude, Antigravity, Ollama & LM Studio |

---

## Keyboard Shortcuts

| Shortcut | Action |
| --- | --- |
| **`Ctrl + Alt + Space`** | Show / Expand / Collapse the floating Auton capsule |
| **`Ctrl + V`** (inside capsule) | Paste text OR paste screenshots / copied images directly |
| **`Alt + G`** | Toggle Autopilot vs. Sticky Guide Mode |
| **`Esc × 2`** | Pause / Resume active automation (Human Takeover) |
| **`F12`** | Hard Emergency Stop (locks control to `OFF`) |
