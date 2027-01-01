<div align="center">

# Auton — Universal Windows AI Desktop Controller & MCP Server

**A frosted-glass Windows desktop automation hub, multi-AI switcher, and universal MCP server.**

Switch between any connected AI assistant in one click, control native Windows apps and real browser tabs, run deep YouTube and API research, and dispatch background tasks from a floating taskbar capsule — without opening each AI app.

**[English](README.md)** · **[العربية](README.ar.md)**

![Platform: Windows 10/11](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6?style=flat-square&logo=windows)
![Version](https://img.shields.io/badge/Version-0.3.0-2EA44F?style=flat-square)
![Protocol: MCP](https://img.shields.io/badge/Protocol-MCP-6E40C9?style=flat-square)
![Local LLMs](https://img.shields.io/badge/Offline%20LLMs-Ollama%20%7C%20LM%20Studio-555555?style=flat-square)
![UI: PyQt6 + DWM Acrylic](https://img.shields.io/badge/UI-PyQt6%20%2B%20DWM%20Acrylic-3776AB?style=flat-square)

</div>

---

## Table of Contents

- [Why Auton?](#why-auton)
- [Architecture](#architecture)
- [Core Features](#core-features)
- [Supported AI Assistants & Offline Models](#supported-ai-assistants--offline-models)
- [Quick Start](#quick-start)
- [Browser Extension Setup (Free, Local-Only)](#browser-extension-setup-free-local-only)
- [Project Structure](#project-structure)
- [Building & Publishing Releases](#building--publishing-releases)
- [Safety, Privacy & Keyboard Shortcuts](#safety-privacy--keyboard-shortcuts)
- [Documentation](#documentation)

---

## Why Auton?

Most desktop automation tools are slow, rely heavily on brittle screenshot clicking, and lock you into a single AI provider. **Auton** is built around three principles:

1. **Command-First Speed**: Uses native Windows UI Automation, Win32 window APIs, Unicode clipboard pasting, silent PowerShell commands, and direct browser DOM control before falling back to vision screenshots.
2. **Universal AI Flexibility**: Connects to virtually every modern AI CLI, IDE, MCP client, direct API, and offline local LLM — and lets you switch between them in one click straight from the floating capsule.
3. **Human-in-the-Loop Safety**: Instant mouse-move / `Esc × 2` pause (Human Takeover), `F12` Hard Emergency Stop, click-through screen annotations, and localhost-only browser communication.

---

## Architecture

```mermaid
flowchart TD
    User["User (Text, Voice, or Pasted Screenshot)"] --> HUD["Floating Acrylic Capsule (hud.py)"]
    HUD --> Switcher["Multi-AI Dispatcher (cli_runners.py / agent_brain.py)"]
    Switcher --> MCP["Universal MCP Server (mcp_server.py)"]

    subgraph AI["AI Backends"]
        direction LR
        CLIs["OpenCode / Claude Code / Codex / Gemini CLI / Antigravity"]
        Local["Ollama / LM Studio / llama.cpp / Jan"]
        APIs["Gemini / OpenAI / OpenRouter APIs"]
    end

    Switcher <--> AI
    MCP <--> Engine

    subgraph Engine["Command-First Automation Engine"]
        direction LR
        UIA["UI Automation (uia.py)"]
        Win32["Win32 Engine (win32_engine.py)"]
        Browser["Extension Bridge (ext_bridge.py) & CDP"]
        Shell["Silent PowerShell (commands.py)"]
        Screen["Screen Capture (screen.py)"]
    end

    Engine --> OS["Windows 10/11 Apps & Real Browser Tabs"]
```

---

## Core Features

### 1. 1-Click Multi-AI Switcher
- Click the AI badge directly on the floating capsule to switch instantly between **OpenCode**, **Antigravity CLI**, **Claude Code**, **Codex**, **Gemini CLI**, **Ollama / LM Studio**, or **Direct APIs**.
- Send tasks headlessly in the background and watch live step-by-step progress inside the capsule without switching windows or opening each AI app.
- Built-in automatic fallback handles unavailable CLI models gracefully.

### 2. Frosted-Glass Floating Capsule (`Ctrl + Alt + Space`)
- Native **Windows 11 DWM Acrylic** frosted-glass surface (`win_acrylic.py`) with crisp vector SVG icons (`icons_svg.py`).
- Smoothly draggable anywhere along the taskbar (left, right, or floating above it).
- **Direct Clipboard Image Paste (`Ctrl + V`)**: Paste screenshots (`Win + Shift + S`), copied images, or image files directly into the capsule with an instant thumbnail preview.
- **Live Mid-Task Steering**: Send follow-up instructions while a task is actively running without cancelling or restarting.
- **Interactive Question Cards**: When the AI needs confirmation or a choice, clickable option cards appear inside the capsule.
- Full **English & Arabic (RTL)** interface support via `i18n.py`.

### 3. Universal 1-Click MCP Connector
- Open **Settings → Assistant → Connect All** to automatically register Auton's MCP server in:
  - **VS Code (Copilot)**
  - **OpenCode**
  - **Antigravity**
  - **Cursor**
  - **Claude Desktop**
  - **Windsurf**
  - **Cline**
  - **Roo Code**

### 4. Free Local Browser Extension Bridge (`extension/`)
- Drive **Chrome**, **Brave**, and **Edge** tabs directly via the Manifest V3 Extension Bridge (`ext_bridge.py`) — zero debug port required, with automatic **CDP** fallback (`browser_cdp.py`).
- Read compact DOM snapshots, click/type by element ID, navigate URLs, switch tabs, and inspect discovered network APIs.
- 100% free, zero Chrome Web Store needed, and strictly **localhost-only** (`127.0.0.1:47892`).

### 5. Deep Research & Persistent Memory
- **YouTube Deep Research (`youtube_research.py`)**: Searches, compares, inspects transcripts/metadata, and opens the best video directly in the user's real browser.
- **Web API Discovery (`web_intel.py`)**: Discovers structured site APIs for faster, cleaner automation than DOM scraping.
- **AppMemory (`app_memory.py`)**: Remembers installed apps, aliases, and launch commands.
- **UserMemory (`user_memory.py`)**: Remembers non-secret account mappings (e.g., which profile owns a repo or service), permanent user facts, and recurring habits.
- **Reusable Skills Engine (`skills_engine.py`)**: Saves successful multi-step workflows so repeated tasks run fast and reliably.

### 6. Smooth Background Auto-Updater
- Automatically checks the update server (`update_server/` — Cloudflare Worker + D1) for new releases.
- Verifies **SHA-256** checksums, downloads updates in the background, and installs in one click (or silently on exit) without overwriting your settings or memory.

### 7. 100% Offline Local LLM Support
- One-click auto-detection (**Settings → Assistant → Scan Local**) for **Ollama**, **LM Studio**, **llama.cpp / LocalAI**, and **Jan**.
- Runs completely offline with zero internet connection and zero API keys required.

---

## Supported AI Assistants & Offline Models

| Category | Supported Tools / Providers |
| --- | --- |
| **CLI Agents** | OpenCode, Antigravity CLI, Claude Code, Codex, Gemini CLI |
| **IDE & MCP Clients** | VS Code (Copilot), Cursor, Claude Desktop, Windsurf, Cline, Roo Code |
| **Direct Cloud APIs** | Google Gemini API, OpenAI API, OpenRouter |
| **100% Offline Local LLMs** | Ollama, LM Studio, llama.cpp / LocalAI, Jan |

---

## Quick Start

### Option A — Windows Portable / Installer (No Python Required)

1. Download **`Auton-v0.3.0-Windows-Portable.zip`** (or **`Auton-Setup-0.3.0.exe`**) from [**GitHub Releases**](https://github.com/husseinabdelkhalek/auton/releases).
2. Extract and run **`Auton.exe`**.
3. Press **`Ctrl + Alt + Space`** to show or toggle the floating capsule.
4. Open **Settings → Assistant** and click **Connect All** to link your installed AI apps.
5. Click **Extension Guide** inside **Settings → Assistant** if you want direct browser tab control.

### Option B — Run From Source (Developers)

```powershell
git clone https://github.com/husseinabdelkhalek/auton.git
cd auton
uv venv .venv --python 3.11
uv pip install --python .venv\Scripts\python.exe -e .
.\launch_app.vbs
```

To run the MCP server standalone:

```powershell
.venv\Scripts\python.exe run_mcp.py
```

---

## Browser Extension Setup (Free, Local-Only)

You can open the built-in interactive installer inside the app (**Settings → Assistant → Extension Guide**), or install it manually in 30 seconds:

1. Open your browser's extensions page:
   - **Chrome**: `chrome://extensions`
   - **Brave**: `brave://extensions`
   - **Edge**: `edge://extensions`
2. Enable **Developer mode** in the top corner.
3. Click **Load unpacked** and select the **`extension/`** folder inside the Auton directory (or drag and drop the folder onto the page).
4. The **Auton Browser Bridge** extension appears with a green **`ON`** badge and automatically connects to `127.0.0.1:47892`.

---

## Project Structure

```text
auton/
├── desktop_controller/        # Core Python package
│   ├── hud.py                 # Frosted-glass floating capsule (PyQt6)
│   ├── ui.py                  # Tabbed Settings & Diagnostics window
│   ├── win_acrylic.py         # Windows 11 DWM Acrylic blur helpers
│   ├── icons_svg.py           # Vector SVG icon system
│   ├── i18n.py                # Bilingual localization (English & Arabic)
│   ├── mcp_server.py          # Universal MCP server & tool definitions
│   ├── mcp_clients.py         # 1-click auto-connector for AI/IDE clients
│   ├── cli_runners.py         # Headless dispatcher for AI CLI agents
│   ├── agy_cli_runner.py      # Antigravity CLI runner
│   ├── agent_brain.py         # Local LLM & Direct API agent loop
│   ├── uia.py / uia_worker.py # Native Windows UI Automation (COM-isolated)
│   ├── win32_engine.py        # Win32 window & input engine
│   ├── commands.py            # Silent PowerShell command runner
│   ├── ext_bridge.py          # Manifest V3 browser extension bridge
│   ├── browser_cdp.py         # Chrome DevTools Protocol fallback
│   ├── screen.py              # Smart zone/diff-aware screen capture
│   ├── overlay.py             # Click-through cursor & annotation overlays
│   ├── privacy.py             # Privacy & redaction helpers
│   ├── steering.py            # Live mid-task steering queue
│   ├── app_memory.py          # Learned app paths & aliases
│   ├── user_memory.py         # Non-secret account maps, facts & habits
│   ├── skills_engine.py       # Reusable multi-step workflow engine
│   ├── youtube_research.py    # Deep YouTube search & video inspection
│   ├── web_intel.py           # Website API discovery helpers
│   ├── voice_live.py          # Live voice input support
│   └── updater.py             # Background SHA-256 auto-updater
├── extension/                 # Free Manifest V3 browser extension
├── update_server/             # Cloudflare Worker update server
├── packaging/                 # Build, installer (Inno Setup) & publish scripts
├── docs/                      # Detailed guides (ARABIC_GUIDE, BROWSER_EXTENSION, CONNECT_AI)
├── run_ui.py                  # Desktop UI entry point
└── run_mcp.py                 # Standalone MCP server entry point
```

---

## Building & Publishing Releases

```powershell
# Build local Portable ZIP + Setup EXE installer
powershell -NoProfile -ExecutionPolicy Bypass -File .\packaging\build_release.ps1

# Build, upload to GitHub Releases, and push a live update in one command
.\packaging\publish_release.ps1 -Version "0.3.1" -Notes "Performance improvements and fixes"
```

---

## Safety, Privacy & Keyboard Shortcuts

- **Zero credential storage**: Account memory stores only non-secret mappings (service, project, account name/email, URL) — never passwords or tokens.
- **Local-only browser bridge**: The extension communicates exclusively over `127.0.0.1:47892`.
- **Click-through overlays**: Visual indicators never block your mouse or steal focus.
- **Instant Human Takeover**: Moving your mouse or pressing `Esc × 2` immediately pauses automation.

| Shortcut | Action |
| --- | --- |
| **`Ctrl + Alt + Space`** | Show / expand / collapse the floating Auton capsule |
| **`Ctrl + V`** (inside capsule) | Paste text, screenshots (`Win + Shift + S`), or copied images |
| **`Alt + G`** | Toggle Autopilot vs. Sticky Guide Mode |
| **`Esc × 2`** | Pause / resume active automation (Human Takeover) |
| **`F12`** | Hard Emergency Stop (locks control to `OFF`) |

---

## Documentation

| Guide | Description |
| --- | --- |
| **[Arabic README (العربية)](README.ar.md)** | Full Arabic project overview, features, architecture, and setup |
| **[Detailed Arabic Guide](docs/ARABIC_GUIDE.md)** | Step-by-step Arabic walkthrough for setup, AI switching, and browser extension |
| **[Browser Extension Guide](docs/BROWSER_EXTENSION.md)** | Free local extension setup for Chrome, Brave, and Edge |
| **[Connecting AI Apps & Offline LLMs](docs/CONNECT_AI.md)** | Configuration guide for OpenCode, VS Code Copilot, Cursor, Claude, Antigravity, Ollama, and LM Studio |
