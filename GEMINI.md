# Antigravity Pilot — Workspace Guidelines

- This workspace implements `desktop_controller`, a Windows desktop automation MCP server, PyQt6 Frosted Acrylic Top-Right Pilot Capsule (`hud.py`) and tabbed Settings window (`ui.py`), AppMemory knowledge base, and deep YouTube/API intelligence engine.
- **UI Architecture**: Use PyQt6 + Windows 11 DWM Frosted Acrylic (`win_acrylic.py`) + vector SVG icons (`icons_svg.py`). Never introduce Tkinter, neon colors, or emojis into UI elements.
- **Threading invariants**: Never mutate `QWidget`s off the main Qt thread; emit `pyqtSignal`s (`QueuedConnection`) from HTTP/worker threads. Keep COM usage inside `UIAutomationInitializerInThread()` or `pythoncom.CoInitialize()` / `CoUninitialize()`.
- **No console window flash**: All background subprocesses (`yt-dlp`, `powershell`, Chromium CDP launch) must use `creationflags=subprocess.CREATE_NO_WINDOW`.
- **Click-through vs interactive windows**: `CursorOverlay` and `ScreenAnnotationOverlay` must remain click-through (`WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE` with `DWMWCP_DONOTROUND`). `PilotHUD` must remain interactive/focusable so Arabic & English typing works in its `QLineEdit`.
- **Hotkeys**: `Ctrl+Alt+Space` toggles the Top-Right Pilot Capsule, `Esc` twice pauses/resumes active automation (Human Takeover), and `F12` is the hard Emergency Stop.
