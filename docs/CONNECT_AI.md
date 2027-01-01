# Connecting Antigravity Pilot to AI Apps & Offline Local LLMs

Antigravity Pilot exposes a standard **MCP (Model Context Protocol)** server (`antigravity-desktop`) **and** includes a built-in capsule AI engine. This means you can use it with almost any AI tool — cloud, open-source, or 100% offline.

---

## 1. One-Click Auto-Connect (Recommended)

Open **Antigravity Pilot Settings → المساعد (Assistant)** and click **"توصيل الكل" (Connect All)**.

Pilot automatically detects and safely registers `antigravity-desktop` (without overwriting your existing servers) in:
- **Antigravity / `agy` CLI** (`~/.gemini/antigravity/mcp_config.json`)
- **VS Code — GitHub Copilot Agent Mode** (`%APPDATA%\Code\User\mcp.json`)
- **OpenCode** (`~/.config/opencode/opencode.json`)
- **Cursor** (`~/.cursor/mcp.json`)
- **Claude Desktop** (`%APPDATA%\Claude\claude_desktop_config.json`)
- **Windsurf** (`~/.codeium/windsurf/mcp_config.json`)
- **Cline (VS Code)** & **Roo Code (VS Code)**

You can also run the auto-connector from PowerShell:
```powershell
.\.venv\Scripts\python.exe .\packaging\register_mcp.py
```

---

## 2. Manual Configuration Snippets

> Replace `<MCP_COMMAND>` with `AntigravityPilotMCP.exe` (Portable/Installer build) or `.venv\Scripts\python.exe` with `args: ["F:\\Projects\\antigravity-desktop-control\\run_mcp.py"]` (from source). You can also click **"نسخ JSON"** inside Pilot Settings to copy the exact command for your machine.

### VS Code (GitHub Copilot Agent Mode)
File: `%APPDATA%\Code\User\mcp.json`
```json
{
  "servers": {
    "antigravity-desktop": {
      "type": "stdio",
      "command": "C:\\Users\\<YOU>\\AppData\\Local\\AntigravityPilot\\AntigravityPilotMCP.exe",
      "args": [],
      "env": { "PYTHONUTF8": "1" }
    }
  }
}
```
Restart VS Code, open **Copilot Chat**, switch to **Agent** mode, and Antigravity Pilot's tools will appear automatically.

### OpenCode
File: `~/.config/opencode/opencode.json`
```json
{
  "mcp": {
    "antigravity-desktop": {
      "type": "local",
      "command": ["C:\\Users\\<YOU>\\AppData\\Local\\AntigravityPilot\\AntigravityPilotMCP.exe"],
      "enabled": true,
      "environment": { "PYTHONUTF8": "1" }
    }
  }
}
```

### Cursor / Claude Desktop / Windsurf / Antigravity
```json
{
  "mcpServers": {
    "antigravity-desktop": {
      "command": "C:\\Users\\<YOU>\\AppData\\Local\\AntigravityPilot\\AntigravityPilotMCP.exe",
      "args": [],
      "env": { "PYTHONUTF8": "1" }
    }
  }
}
```

---

## 3. Running 100% Offline With Local LLMs (Ollama / LM Studio / llama.cpp)

You do **not** need an internet connection or any API key to use the floating Pilot Capsule:

1. Start your local LLM server with a tool-calling capable model (recommended: `qwen2.5:7b`, `qwen2.5:14b`, `llama3.1:8b`, or `mistral-nemo`):
   - **Ollama**: `ollama run qwen2.5:7b` (listens on `http://127.0.0.1:11434/v1`)
   - **LM Studio**: Load a model and start the Local Server (listens on `http://127.0.0.1:1234/v1`)
   - **llama.cpp / LocalAI**: `http://127.0.0.1:8080/v1`
   - **Jan**: `http://127.0.0.1:1337/v1`
2. Open **Antigravity Pilot Settings → المساعد (Assistant)**.
3. Select **`أوفلاين` (Offline)** in the provider bar and click **"فحص محلي" (Auto-Detect Local)**.
   - Pilot automatically detects your running Ollama / LM Studio server and fills in the Base URL and active model name.
4. Click **حفظ (Save)** — no API Key needed!

---

## 4. Running Directly on Antigravity (Even When Antigravity IDE Is Closed)
If you have **Antigravity CLI (`agy`)** installed and signed in (`agy login`), the Pilot Capsule automatically uses your Antigravity account in the background even when Antigravity IDE is closed:
- Uses `0 MB RAM` when idle (auto-sleeps after 15 minutes).
- Control quota tier in **Settings → المساعد → استهلاك الكوتة**:
  - **موفر (`flash`)**: `gemini-helium-medium` (fast & economical)
  - **ذكي (`auto`)**: `gemini-helium-high` (strong tool reasoning)
  - **أعمق (`pro`)**: Your account's default flagship model
