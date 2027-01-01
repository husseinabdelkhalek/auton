from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import subprocess
import time
from typing import Any

import win32clipboard
import win32con

from .uia import get_browser_url
from .win32_engine import Win32Engine

user32 = ctypes.windll.user32

SW_MAXIMIZE = 3
SW_MINIMIZE = 6
SW_RESTORE = 9
WM_CLOSE = 0x0010
SPI_GETWORKAREA = 0x0030
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
CREATE_NO_WINDOW = 0x08000000

_CF_EXCLUDE_MONITOR = user32.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")
_CF_CAN_INCLUDE_HISTORY = user32.RegisterClipboardFormatW("CanIncludeInClipboardHistory")
_CF_CAN_UPLOAD_CLOUD = user32.RegisterClipboardFormatW("CanUploadToCloudClipboard")
_ZERO_DWORD = (0).to_bytes(4, "little")

_DANGEROUS_PATTERNS = (
    "format-volume",
    "format c:",
    "diskpart",
    "bcdedit",
    "rd /s /q c:\\",
    "rmdir /s /q c:\\",
    "remove-item -recurse -force c:\\",
    "rm -rf /",
    "stop-computer",
    "restart-computer",
    "shutdown /s",
    "shutdown /r",
)


def clipboard_get() -> str:
    """Read Unicode text from the Windows clipboard with brief lock-retry backoff."""
    for _ in range(5):
        try:
            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                    data = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                    return str(data or "")
                return ""
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            time.sleep(0.015)
    raise RuntimeError("Could not open Windows clipboard for reading.")


def clipboard_set(text: str, exclude_from_history: bool = False) -> None:
    """
    Write Unicode text (supports Arabic & English) to the Windows clipboard.
    When exclude_from_history=True, marks content so Windows 11 Win+V History & Cloud Clipboard ignore it.
    """
    payload = str(text)
    for _ in range(5):
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, payload)
                if exclude_from_history:
                    for fmt in (_CF_EXCLUDE_MONITOR, _CF_CAN_INCLUDE_HISTORY, _CF_CAN_UPLOAD_CLOUD):
                        if fmt:
                            try:
                                win32clipboard.SetClipboardData(fmt, _ZERO_DWORD)
                            except Exception:
                                pass
                return
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            time.sleep(0.015)
    raise RuntimeError("Could not open Windows clipboard for writing.")


def paste_text_fast(
    engine: Win32Engine,
    text: str,
    press_enter: bool = False,
    preserve_clipboard: bool = True,
) -> dict[str, Any]:
    """Instant Unicode text entry via clipboard + Ctrl+V without polluting Win+V clipboard history."""
    backup: str | None = None
    if preserve_clipboard:
        try:
            backup = clipboard_get()
        except Exception:
            backup = None

    clipboard_set(text, exclude_from_history=True)
    time.sleep(0.03)
    engine.hotkey(["ctrl", "v"])
    if press_enter:
        time.sleep(0.04)
        engine.hotkey(["enter"])

    if preserve_clipboard and backup is not None:
        time.sleep(0.15)
        try:
            clipboard_set(backup, exclude_from_history=True)
        except Exception:
            pass

    return {
        "ok": True,
        "chars_pasted": len(text),
        "press_enter": press_enter,
        "method": "clipboard_paste",
    }


def _get_work_area() -> tuple[int, int, int, int]:
    rect = wt.RECT()
    if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    w = int(user32.GetSystemMetrics(0))
    h = int(user32.GetSystemMetrics(1))
    return 0, 0, w, h


def window_action(
    engine: Win32Engine,
    action: str,
    hwnd: int = 0,
    title: str = "",
    x: int = 0,
    y: int = 0,
    width: int = 0,
    height: int = 0,
) -> dict[str, Any]:
    """Direct Win32 window state & layout command (no mouse dragging needed)."""
    act = action.strip().lower()
    if act == "get_active_url":
        target = int(hwnd) if hwnd else int(user32.GetForegroundWindow() or 0)
        if title and not hwnd:
            win = engine.focus_window(title=title)
            target = win.hwnd
        return get_browser_url(target)

    target_hwnd = int(hwnd) if hwnd else 0
    if not target_hwnd and title:
        win = engine.focus_window(title=title)
        target_hwnd = win.hwnd
    if not target_hwnd:
        target_hwnd = int(user32.GetForegroundWindow() or 0)
    if not target_hwnd or not user32.IsWindow(target_hwnd):
        return {"ok": False, "error": "Target window not found."}

    if act == "maximize":
        user32.ShowWindow(target_hwnd, SW_MAXIMIZE)
        return {"ok": True, "action": act, "hwnd": target_hwnd}
    if act == "minimize":
        user32.ShowWindow(target_hwnd, SW_MINIMIZE)
        return {"ok": True, "action": act, "hwnd": target_hwnd}
    if act == "restore":
        user32.ShowWindow(target_hwnd, SW_RESTORE)
        return {"ok": True, "action": act, "hwnd": target_hwnd}
    if act == "close":
        user32.PostMessageW(target_hwnd, WM_CLOSE, 0, 0)
        return {"ok": True, "action": act, "hwnd": target_hwnd}
    if act in ("snap_left", "snap_right"):
        wl, wt_y, wr, wb = _get_work_area()
        half_w = max(320, (wr - wl) // 2)
        h = max(240, wb - wt_y)
        nx = wl if act == "snap_left" else (wl + half_w)
        user32.ShowWindow(target_hwnd, SW_RESTORE)
        user32.SetWindowPos(target_hwnd, 0, nx, wt_y, half_w, h, SWP_NOZORDER | SWP_NOACTIVATE)
        return {"ok": True, "action": act, "hwnd": target_hwnd, "rect": [nx, wt_y, nx + half_w, wt_y + h]}
    if act == "move_resize":
        if width <= 0 or height <= 0:
            return {"ok": False, "error": "width and height must be > 0 for move_resize."}
        user32.ShowWindow(target_hwnd, SW_RESTORE)
        user32.SetWindowPos(target_hwnd, 0, int(x), int(y), int(width), int(height), SWP_NOZORDER | SWP_NOACTIVATE)
        return {"ok": True, "action": act, "hwnd": target_hwnd, "rect": [x, y, x + width, y + height]}

    return {"ok": False, "error": f"Unknown window_action: {action}"}


def run_shell_command(
    command: str,
    shell: str = "powershell",
    cwd: str | None = None,
    timeout_s: float = 25.0,
) -> dict[str, Any]:
    """Run a background PowerShell/CMD command with zero console window flashing."""
    cmd_text = str(command).strip()
    if not cmd_text:
        return {"ok": False, "error": "Command cannot be empty."}

    low = cmd_text.lower()
    for bad in _DANGEROUS_PATTERNS:
        if bad in low:
            return {"ok": False, "error": f"Blocked potentially destructive command pattern: '{bad}'."}

    timeout_s = max(1.0, min(60.0, float(timeout_s)))
    sh = shell.strip().lower()
    if sh == "cmd":
        args = ["cmd.exe", "/c", cmd_text]
    else:
        ps_script = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; " + cmd_text
        args = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            ps_script,
        ]

    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            args,
            cwd=cwd or None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            creationflags=CREATE_NO_WINDOW,
        )
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "elapsed_ms": elapsed_ms,
            "stdout": (proc.stdout or "")[:12000],
            "stderr": (proc.stderr or "")[:4000],
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "error": f"Command timed out after {timeout_s:.1f}s.",
            "stdout": str(exc.stdout or "")[:4000],
            "stderr": str(exc.stderr or "")[:2000],
        }
