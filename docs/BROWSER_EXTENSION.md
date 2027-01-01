# Browser Control & Free Extension Guide (Brave / Chrome / Edge)

Antigravity Pilot gives you **two 100% free ways** to control your browser — **no paid Chrome Web Store account required**:

1. **Zero-Extension Mode (Built-In, Works Out of the Box)** — Uses native URL launch (`launch_app`) + Chrome DevTools Protocol (`browser_cdp.py`) + Windows UI Automation (`uia_action`) across **Brave, Chrome, and Edge** automatically.
2. **Free Manifest V3 Extension (`extension/`) — Optional Turbo Mode** — Connects directly to your **already-open tabs and logged-in sessions** via a local WebSocket (`ws://127.0.0.1:47892`) with zero debug port needed.

---

## Comparison: Without Extension vs. With Free Extension

| Feature | Without Extension (Default) | With Free Extension (`extension/`) |
| --- | --- | --- |
| Open URLs & YouTube videos in new tabs | Yes (`launch_app`) | Yes (`navigate` / `new_tab`) |
| Deep YouTube research (transcripts + comments) | Yes (`youtube_deep_research`) | Yes |
| Discover website APIs & fetch pages | Yes (`discover_site_api`, `web_fetch_smart`) | Yes |
| Control browser via CDP / UIA | Yes (uses isolated CDP profile) | Yes — **directly inside your real logged-in tabs!** |
| Fast numbered DOM map (`snapshot_dom` -> `[1], [2]...`) | Fallback via CDP | Instant (~30ms) on any active tab |
| Setup effort | **Zero setup** | **15 seconds (free, 1-time)** |

---

## How to Install the Free Extension (15 Seconds — Brave / Chrome / Edge)

You do **not** need the Chrome Web Store. The full Manifest V3 extension is already included in the [`extension/`](../extension/) folder of this repository (and inside the Portable ZIP).

### Quickest Way (From Inside Antigravity Pilot)
1. Open **Antigravity Pilot Settings** (click the tray icon or gear icon).
2. Go to the **المساعد (Assistant)** tab and click **"ربط المتصفح" (Connect Browser)**.
   - Pilot automatically opens the `extension/` folder in File Explorer and copies its path to your clipboard.
3. Open your browser's extensions page:
   - **Brave**: `brave://extensions`
   - **Chrome**: `chrome://extensions`
   - **Edge**: `edge://extensions`
4. Turn ON **Developer mode** (top-right toggle).
5. Click **Load unpacked** (top-left) → paste the copied path (or select the `extension` folder) → click **Select Folder**.
   - *(Tip: You can also just drag and drop the `extension` folder directly onto the `extensions` page!)*

### Verify Connection
- The extension **Antigravity Pilot Bridge** connects **automatically** to `ws://127.0.0.1:47892` — no token or manual config needed!
- A green **`ON`** badge appears on the extension icon.
- Clicking the extension icon shows **"متصل" (Connected)** on `127.0.0.1:47892`.

---

## Updating / Reloading the Extension
If you pull a newer version of the project:
1. Open `brave://extensions` (or `chrome://extensions` / `edge://extensions`).
2. Click the **Reload (`↻`)** icon on **Antigravity Pilot Bridge**.

---

## Security & Privacy Model
- **Localhost Only**: The WebSocket bridge binds strictly to `127.0.0.1:47892` — it is never reachable from your Wi-Fi/LAN or the internet.
- **Origin Enforcement**: `ext_bridge.py` rejects connections from normal web pages; only `chrome-extension://`, `edge-extension://`, and `moz-extension://` origins are accepted.
- **Optional Auth Token**: You can optionally paste your `auth_token` from `config.json` into the extension popup for an extra layer of verification.
- **No Telemetry / No External Servers**: 100% of browser commands stay strictly between your browser and your local Pilot process.

---

## Troubleshooting

| Symptom | Cause & Fix |
| --- | --- |
| Extension shows **"بانتظار Pilot"** | Make sure **Antigravity Pilot** (`AntigravityPilot.exe` or `run_ui.py`) is running in the system tray, then click the extension icon → Save/Reconnect. |
| `Cannot inject into restricted browser page` | Chrome/Brave block content scripts on internal pages like `chrome://`, `brave://`, and the Web Store. Navigate to a regular `https://` website first. |
| Commands time out after updating | Click **Reload (`↻`)** on **Antigravity Pilot Bridge** in `brave://extensions`. |
| Want zero extension completely? | Simply don't load the extension — Pilot automatically falls back to `launch_app` + `browser_cdp.py` + `uia_action`. |
