from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import uiautomation as auto

from .privacy import is_sensitive_control_label

user32 = ctypes.windll.user32
try:
    dwmapi = ctypes.windll.dwmapi
except Exception:
    dwmapi = None

DWMWA_EXTENDED_FRAME_BOUNDS = 9
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)


def ensure_per_monitor_dpi_aware() -> None:
    """Ensure process coordinates match physical pixels across multi-monitor DPI scaling."""
    try:
        user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def get_window_bounds(hwnd: int) -> tuple[tuple[int, int, int, int] | None, str]:
    """
    Return ((left, top, right, bottom), state) using DWM extended frame bounds
    with GetWindowRect fallback. Returns (None, 'minimized') if window is iconic.
    """
    if not hwnd or not user32.IsWindow(hwnd):
        return None, "invalid"
    if user32.IsIconic(hwnd):
        return None, "minimized"

    rect = ctypes.wintypes.RECT()
    if dwmapi is not None:
        hr = dwmapi.DwmGetWindowAttribute(
            ctypes.wintypes.HWND(hwnd),
            ctypes.wintypes.DWORD(DWMWA_EXTENDED_FRAME_BOUNDS),
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        if hr == 0 and rect.right > rect.left and rect.bottom > rect.top:
            return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)), "ok"

    if user32.GetWindowRect(hwnd, ctypes.byref(rect)) and rect.right > rect.left and rect.bottom > rect.top:
        return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)), "ok"

    return None, "unavailable"


INTERACTIVE_TYPES = frozenset({
    "Button",
    "Edit",
    "ListItem",
    "MenuItem",
    "TabItem",
    "Hyperlink",
    "CheckBox",
    "RadioButton",
    "ComboBox",
    "TreeItem",
    "SplitButton",
    "MenuBar",
    "DataItem",
})

_CACHE_TTL_S = 0.35
_cache_lock = threading.Lock()
_cache_entry: tuple[tuple[Any, ...], float, dict[str, Any]] | None = None


def invalidate_ui_cache() -> None:
    """Clear the short-lived UIA cache after any state-changing input action."""
    global _cache_entry
    with _cache_lock:
        _cache_entry = None


def _short_type(control_type_name: str) -> str:
    if control_type_name.endswith("Control"):
        return control_type_name[:-7]
    return control_type_name


def _is_password_ctrl(ctrl: auto.Control, name: str, auto_id: str) -> bool:
    try:
        if bool(ctrl.IsPassword):
            return True
    except Exception:
        pass
    return is_sensitive_control_label(name, auto_id)


def _inspect_ui_direct(
    hwnd: int = 0,
    query: str = "",
    max_depth: int = 6,
    max_items: int = 40,
    interactive_only: bool = True,
    timeout_s: float = 0.8,
) -> dict[str, Any]:
    """Direct COM UIA tree walk (runs inside isolated UIA worker process)."""
    target_hwnd = int(hwnd) if hwnd else int(user32.GetForegroundWindow() or 0)
    if not target_hwnd:
        return {"ok": False, "error": "No foreground window found."}

    max_depth = max(1, min(12, int(max_depth)))
    max_items = max(1, min(200, int(max_items)))
    timeout_s = max(0.25, min(6.0, float(timeout_s)))
    q_lower = query.strip().lower()

    with auto.UIAutomationInitializerInThread():
        root = auto.ControlFromHandle(target_hwnd)
        if root is None:
            return {"ok": False, "error": f"Could not attach UIA to hwnd={target_hwnd}."}

        win_name = ""
        try:
            win_name = root.Name or ""
        except Exception:
            pass

        elements: list[dict[str, Any]] = []
        deadline = time.monotonic() + timeout_s
        truncated_reason = "none"
        hit_max_depth = False

        queue_nodes: list[tuple[auto.Control, int]] = [(root, 0)]
        while queue_nodes:
            if time.monotonic() > deadline:
                truncated_reason = "timeout"
                break
            if len(elements) >= max_items:
                truncated_reason = "max_items"
                break

            ctrl, depth = queue_nodes.pop(0)
            if depth > 0:
                try:
                    if ctrl.IsOffscreen:
                        continue
                    rect = ctrl.BoundingRectangle
                    w = int(rect.right - rect.left)
                    h = int(rect.bottom - rect.top)
                    if w <= 1 or h <= 1:
                        continue

                    ctype = _short_type(ctrl.ControlTypeName or "")
                    name = (ctrl.Name or "").strip()
                    auto_id = (ctrl.AutomationId or "").strip()

                    is_match_type = (not interactive_only) or (ctype in INTERACTIVE_TYPES)
                    has_label = bool(name or auto_id)
                    matches_query = (not q_lower) or (q_lower in name.lower()) or (q_lower in auto_id.lower())

                    if is_match_type and has_label and matches_query:
                        item: dict[str, Any] = {
                            "type": ctype,
                            "name": name[:120],
                            "center_x": int((rect.left + rect.right) // 2),
                            "center_y": int((rect.top + rect.bottom) // 2),
                            "rect": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
                        }
                        if auto_id:
                            item["id"] = auto_id[:80]
                        if ctype in ("Edit", "ComboBox"):
                            if _is_password_ctrl(ctrl, name, auto_id):
                                item["is_password"] = True
                                item["value"] = "[REDACTED:PASSWORD]"
                            else:
                                try:
                                    vp = ctrl.GetValuePattern()
                                    if vp is not None:
                                        val = (vp.Value or "").strip()
                                        if val:
                                            item["value"] = val[:120]
                                except Exception:
                                    pass
                        try:
                            if not ctrl.IsEnabled:
                                item["enabled"] = False
                        except Exception:
                            pass
                        elements.append(item)
                except Exception:
                    continue

            if depth < max_depth:
                try:
                    child = ctrl.GetFirstChildControl()
                    while child is not None:
                        if time.monotonic() > deadline:
                            truncated_reason = "timeout"
                            break
                        queue_nodes.append((child, depth + 1))
                        child = child.GetNextSiblingControl()
                except Exception:
                    pass
            else:
                try:
                    if ctrl.GetFirstChildControl() is not None:
                        hit_max_depth = True
                except Exception:
                    pass

        if truncated_reason == "none" and hit_max_depth:
            truncated_reason = "max_depth"

        return {
            "ok": True,
            "hwnd": target_hwnd,
            "window_title": win_name,
            "count": len(elements),
            "truncated": truncated_reason != "none",
            "elements": elements,
        }


def _ctrl_meta(ctrl: auto.Control) -> dict[str, Any]:
    rect = ctrl.BoundingRectangle
    ctype = _short_type(ctrl.ControlTypeName or "")
    name = (ctrl.Name or "").strip()
    auto_id = (ctrl.AutomationId or "").strip()
    return {
        "type": ctype,
        "name": name[:120],
        "id": auto_id[:80],
        "center_x": int((rect.left + rect.right) // 2),
        "center_y": int((rect.top + rect.bottom) // 2),
        "rect": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
    }


def _uia_action_direct(
    action: str = "invoke",
    hwnd: int = 0,
    name: str = "",
    automation_id: str = "",
    control_type: str = "",
    text: str = "",
    exact: bool = False,
    index: int = 0,
    press_enter: bool = False,
    timeout_s: float = 2.0,
) -> dict[str, Any]:
    """
    Execute a semantic UI Automation command directly on a matching element
    without guessing screen coordinates when COM patterns are supported.
    Falls back with `method='fallback_needed'` + exact coordinates for custom/Electron widgets.
    """
    act = action.strip().lower()
    valid_actions = {"invoke", "click", "set_value", "get_value", "focus", "select", "toggle", "expand", "collapse"}
    if act not in valid_actions:
        return {"ok": False, "error": f"Unsupported uia_action '{action}'. Valid: {sorted(valid_actions)}"}

    target_hwnd = int(hwnd) if hwnd else int(user32.GetForegroundWindow() or 0)
    if not target_hwnd:
        return {"ok": False, "error": "No foreground window found."}

    q_name = name.strip().lower()
    q_id = automation_id.strip().lower()
    q_type = control_type.strip().lower()
    if q_type.endswith("control"):
        q_type = q_type[:-7]
    if not (q_name or q_id or q_type):
        return {"ok": False, "error": "Provide at least one of name, automation_id, or control_type."}

    timeout_s = max(0.5, min(8.0, float(timeout_s)))

    with auto.UIAutomationInitializerInThread():
        root = auto.ControlFromHandle(target_hwnd)
        if root is None:
            return {"ok": False, "error": f"Could not attach UIA to hwnd={target_hwnd}."}

        deadline = time.monotonic() + timeout_s
        candidates: list[tuple[int, auto.Control, dict[str, Any]]] = []
        queue: list[tuple[auto.Control, int]] = [(root, 0)]

        while queue and time.monotonic() < deadline:
            ctrl, depth = queue.pop(0)
            if depth > 0:
                try:
                    if ctrl.IsOffscreen:
                        continue
                    rect = ctrl.BoundingRectangle
                    if (rect.right - rect.left) <= 1 or (rect.bottom - rect.top) <= 1:
                        continue

                    ctype = _short_type(ctrl.ControlTypeName or "")
                    ctype_low = ctype.lower()
                    c_name = (ctrl.Name or "").strip()
                    c_id = (ctrl.AutomationId or "").strip()
                    c_name_low = c_name.lower()
                    c_id_low = c_id.lower()

                    if q_type and ctype_low != q_type:
                        pass
                    else:
                        score = 0
                        ok_match = True
                        if q_id:
                            if c_id_low == q_id:
                                score += 4
                            elif not exact and q_id in c_id_low:
                                score += 2
                            else:
                                ok_match = False
                        if ok_match and q_name:
                            if c_name_low == q_name:
                                score += 4
                            elif not exact and q_name in c_name_low:
                                score += 2
                            else:
                                ok_match = False
                        if ok_match and not q_id and not q_name and q_type:
                            score += 1

                        if ok_match and score > 0:
                            try:
                                if not ctrl.IsEnabled:
                                    score -= 1
                            except Exception:
                                pass
                            candidates.append((score, ctrl, _ctrl_meta(ctrl)))
                except Exception:
                    continue

            if depth < 9:
                try:
                    child = ctrl.GetFirstChildControl()
                    while child is not None:
                        if time.monotonic() >= deadline:
                            break
                        queue.append((child, depth + 1))
                        child = child.GetNextSiblingControl()
                except Exception:
                    pass

        if not candidates:
            return {
                "ok": False,
                "error": f"No UI element matched (name={name!r}, automation_id={automation_id!r}, control_type={control_type!r}).",
            }

        candidates.sort(key=lambda item: item[0], reverse=True)
        idx = max(0, min(len(candidates) - 1, int(index)))
        _, chosen, meta = candidates[idx]
        invalidate_ui_cache()

        if act == "focus":
            try:
                chosen.SetFocus()
                return {"ok": True, "action": act, "method": "UIA.SetFocus", "matched": meta}
            except Exception:
                return {
                    "ok": True,
                    "action": act,
                    "method": "fallback_needed",
                    "matched": meta,
                    "press_enter": False,
                }

        if act == "get_value":
            if _is_password_ctrl(chosen, meta.get("name", ""), meta.get("id", "")):
                return {
                    "ok": True,
                    "action": act,
                    "method": "PrivacyShield",
                    "is_password": True,
                    "value": "[REDACTED:PASSWORD]",
                    "matched": meta,
                }
            val = ""
            method = "UIA.Name"
            try:
                vp = chosen.GetValuePattern()
                if vp is not None:
                    val = str(vp.Value or "")
                    method = "UIA.ValuePattern"
            except Exception:
                val = meta.get("name", "")
            if not val:
                val = meta.get("name", "")
            return {"ok": True, "action": act, "method": method, "value": val, "matched": meta}

        if act == "set_value":
            try:
                chosen.SetFocus()
            except Exception:
                pass
            try:
                vp = chosen.GetValuePattern()
                if vp is not None and not getattr(vp, "IsReadOnly", False):
                    vp.SetValue(str(text))
                    return {
                        "ok": True,
                        "action": act,
                        "method": "UIA.ValuePattern",
                        "matched": meta,
                        "needs_enter": bool(press_enter),
                    }
            except Exception:
                pass
            return {
                "ok": True,
                "action": act,
                "method": "fallback_needed",
                "matched": meta,
                "text": str(text),
                "press_enter": bool(press_enter),
            }

        if act in ("invoke", "click"):
            for pat_name, getter, caller in (
                ("UIA.InvokePattern", lambda c: c.GetInvokePattern(), lambda p: p.Invoke()),
                ("UIA.LegacyIAccessible", lambda c: c.GetLegacyIAccessiblePattern(), lambda p: p.DoDefaultAction()),
                ("UIA.SelectionItemPattern", lambda c: c.GetSelectionItemPattern(), lambda p: p.Select()),
            ):
                try:
                    pat = getter(chosen)
                    if pat is not None:
                        caller(pat)
                        return {"ok": True, "action": act, "method": pat_name, "matched": meta}
                except Exception:
                    continue
            return {"ok": True, "action": act, "method": "fallback_needed", "matched": meta}

        if act == "select":
            try:
                sp = chosen.GetSelectionItemPattern()
                if sp is not None:
                    sp.Select()
                    return {"ok": True, "action": act, "method": "UIA.SelectionItemPattern", "matched": meta}
            except Exception:
                pass
            return {"ok": True, "action": act, "method": "fallback_needed", "matched": meta}

        if act == "toggle":
            try:
                tp = chosen.GetTogglePattern()
                if tp is not None:
                    tp.Toggle()
                    state_val = str(getattr(tp, "ToggleState", ""))
                    return {"ok": True, "action": act, "method": "UIA.TogglePattern", "toggle_state": state_val, "matched": meta}
            except Exception:
                pass
            return {"ok": True, "action": act, "method": "fallback_needed", "matched": meta}

        if act in ("expand", "collapse"):
            try:
                ep = chosen.GetExpandCollapsePattern()
                if ep is not None:
                    if act == "expand":
                        ep.Expand()
                    else:
                        ep.Collapse()
                    return {"ok": True, "action": act, "method": "UIA.ExpandCollapsePattern", "matched": meta}
            except Exception:
                pass
            return {"ok": True, "action": act, "method": "fallback_needed", "matched": meta}

    return {"ok": False, "error": "Unexpected UIA state."}


def _get_browser_url_direct(hwnd: int = 0) -> dict[str, Any]:
    """Read the current browser address bar URL directly via UIA without clicking."""
    target_hwnd = int(hwnd) if hwnd else int(user32.GetForegroundWindow() or 0)
    if not target_hwnd:
        return {"ok": False, "error": "No foreground window found."}

    with auto.UIAutomationInitializerInThread():
        root = auto.ControlFromHandle(target_hwnd)
        if root is None:
            return {"ok": False, "error": f"Could not attach UIA to hwnd={target_hwnd}."}

        win_title = ""
        try:
            win_title = root.Name or ""
        except Exception:
            pass

        deadline = time.monotonic() + 2.0
        queue: list[tuple[auto.Control, int]] = [(root, 0)]
        while queue and time.monotonic() < deadline:
            ctrl, depth = queue.pop(0)
            if depth > 0:
                try:
                    ctype = _short_type(ctrl.ControlTypeName or "")
                    if ctype == "Edit":
                        aid = (ctrl.AutomationId or "").strip().lower()
                        nm = (ctrl.Name or "").strip().lower()
                        if aid in ("addresseditbox", "urlbar-input", "omnibox") or any(
                            k in nm for k in ("address", "search or enter", "عنوان", "ابحث", "url")
                        ):
                            vp = ctrl.GetValuePattern()
                            raw_val = str(vp.Value or "").strip() if vp is not None else ""
                            if raw_val:
                                url = raw_val
                                if "://" not in url and "." in url and " " not in url:
                                    url = "https://" + url
                                return {
                                    "ok": True,
                                    "hwnd": target_hwnd,
                                    "window_title": win_title,
                                    "url": url,
                                    "raw_value": raw_val,
                                }
                except Exception:
                    pass

            if depth < 8:
                try:
                    child = ctrl.GetFirstChildControl()
                    while child is not None:
                        if time.monotonic() >= deadline:
                            break
                        queue.append((child, depth + 1))
                        child = child.GetNextSiblingControl()
                except Exception:
                    pass

        return {
            "ok": False,
            "hwnd": target_hwnd,
            "window_title": win_title,
            "error": "Could not locate browser address bar via UIA.",
        }


def _get_password_rects_direct(hwnd: int = 0, timeout_s: float = 0.45) -> dict[str, Any]:
    """Return physical screen rectangles of visible password inputs in the target window for visual masking."""
    target_hwnd = int(hwnd) if hwnd else int(user32.GetForegroundWindow() or 0)
    if not target_hwnd:
        return {"ok": True, "rects": []}

    rects: list[list[int]] = []
    with auto.UIAutomationInitializerInThread():
        root = auto.ControlFromHandle(target_hwnd)
        if root is None:
            return {"ok": True, "rects": []}
        deadline = time.monotonic() + max(0.15, min(1.5, float(timeout_s)))
        q_nodes: list[tuple[auto.Control, int]] = [(root, 0)]
        while q_nodes and time.monotonic() < deadline and len(rects) < 12:
            ctrl, depth = q_nodes.pop(0)
            if depth > 0:
                try:
                    if ctrl.IsOffscreen:
                        continue
                    ctype = _short_type(ctrl.ControlTypeName or "")
                    if ctype in ("Edit", "Document"):
                        name = (ctrl.Name or "").strip()
                        aid = (ctrl.AutomationId or "").strip()
                        if _is_password_ctrl(ctrl, name, aid):
                            r = ctrl.BoundingRectangle
                            if (r.right - r.left) > 4 and (r.bottom - r.top) > 4:
                                rects.append([int(r.left), int(r.top), int(r.right), int(r.bottom)])
                except Exception:
                    continue
            if depth < 8:
                try:
                    child = ctrl.GetFirstChildControl()
                    while child is not None:
                        if time.monotonic() >= deadline:
                            break
                        q_nodes.append((child, depth + 1))
                        child = child.GetNextSiblingControl()
                except Exception:
                    pass
    return {"ok": True, "rects": rects}


class _UIAWorkerClient:
    """Manages an isolated subprocess UIA worker (CREATE_NO_WINDOW) with hard timeout + auto-restart on COM hang."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._resp_q: queue.Queue[dict[str, Any]] = queue.Queue()
        self._reader_thread: threading.Thread | None = None
        self._seq = 0

    @staticmethod
    def _resolve_python() -> str:
        exe = Path(sys.executable)
        if exe.name.lower() == "pythonw.exe":
            py_console = exe.with_name("python.exe")
            if py_console.exists():
                return str(py_console)
        return str(exe)

    def _reader_loop(self, proc: subprocess.Popen[str], out_q: queue.Queue[dict[str, Any]]) -> None:
        stdout = proc.stdout
        if stdout is None:
            return
        try:
            for line in stdout:
                s = line.strip()
                if not s:
                    continue
                try:
                    out_q.put(json.loads(s))
                except Exception:
                    continue
        except Exception:
            pass

    def _start_unlocked(self) -> None:
        pkg_root = str(Path(__file__).resolve().parent.parent)
        env = os.environ.copy()
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{pkg_root}{os.pathsep}{existing_pp}" if existing_pp else pkg_root
        env["PYTHONUTF8"] = "1"

        self._resp_q = queue.Queue()
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        self._proc = subprocess.Popen(
            [self._resolve_python(), "-m", "desktop_controller.uia_worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            cwd=pkg_root,
            env=env,
            creationflags=creation_flags,
        )
        self._reader_thread = threading.Thread(
            target=self._reader_loop,
            args=(self._proc, self._resp_q),
            name="PilotUIAWorkerReader",
            daemon=True,
        )
        self._reader_thread.start()

        # Wait briefly for worker ready handshake (import + COM init)
        try:
            msg = self._resp_q.get(timeout=4.0)
            if not msg.get("ready"):
                # Put back if it was an unexpected response
                self._resp_q.put(msg)
        except queue.Empty:
            pass

    def _kill_unlocked(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.poll() is None:
                    self._proc.terminate()
                    try:
                        self._proc.wait(timeout=0.35)
                    except subprocess.TimeoutExpired:
                        self._proc.kill()
            except Exception:
                pass
            for stream in (self._proc.stdin, self._proc.stdout):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
        self._proc = None
        self._reader_thread = None

    def call(self, op: str, kwargs: dict[str, Any], hard_timeout_s: float = 1.2) -> dict[str, Any]:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._kill_unlocked()
                self._start_unlocked()

            self._seq += 1
            req_id = self._seq
            try:
                assert self._proc is not None and self._proc.stdin is not None
                payload = json.dumps({"id": req_id, "op": op, "kwargs": kwargs}, ensure_ascii=False, separators=(",", ":"))
                self._proc.stdin.write(payload + "\n")
                self._proc.stdin.flush()

                deadline = time.monotonic() + max(0.35, float(hard_timeout_s))
                while True:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise queue.Empty()
                    msg = self._resp_q.get(timeout=rem)
                    if msg.get("id") == req_id:
                        return msg.get("res") or {"ok": False, "error": "Empty UIA worker response"}
            except queue.Empty:
                # Worker hung in COM (e.g. Electron/WebView2 deadlock) -> terminate & respawn cleanly
                self._kill_unlocked()
                return {
                    "ok": False,
                    "timeout": True,
                    "error": f"UIA worker timed out after {hard_timeout_s:.2f}s (isolated worker recycled cleanly).",
                }
            except Exception as exc:
                self._kill_unlocked()
                return {"ok": False, "error": f"UIA worker error: {exc}"}

    def shutdown(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None and self._proc.stdin is not None:
                try:
                    self._proc.stdin.write('{"op":"__shutdown__"}\n')
                    self._proc.stdin.flush()
                    self._proc.wait(timeout=0.4)
                except Exception:
                    pass
            self._kill_unlocked()


_worker_client = _UIAWorkerClient()


def shutdown_uia_worker() -> None:
    """Cleanly stop the isolated UIA worker process on application exit."""
    _worker_client.shutdown()


def inspect_ui(
    hwnd: int = 0,
    query: str = "",
    max_depth: int = 6,
    max_items: int = 40,
    interactive_only: bool = True,
    timeout_s: float = 0.85,
) -> dict[str, Any]:
    """Isolated, cached UIA inspection with strict timeout so Electron/WebView2 can never freeze Pilot."""
    global _cache_entry
    target_hwnd = int(hwnd) if hwnd else int(user32.GetForegroundWindow() or 0)
    if not target_hwnd:
        return {"ok": False, "error": "No foreground window found."}

    q_lower = query.strip().lower()
    cache_key = (target_hwnd, q_lower, int(max_depth), int(max_items), bool(interactive_only))
    now = time.monotonic()
    with _cache_lock:
        if _cache_entry is not None:
            k, ts, cached = _cache_entry
            if k == cache_key and (now - ts) <= _CACHE_TTL_S:
                return {**cached, "cached": True}

    hard_to = max(0.8, min(4.0, float(timeout_s) + 0.55))
    result = _worker_client.call(
        "inspect_ui",
        {
            "hwnd": target_hwnd,
            "query": query,
            "max_depth": max_depth,
            "max_items": max_items,
            "interactive_only": interactive_only,
            "timeout_s": timeout_s,
        },
        hard_timeout_s=hard_to,
    )
    if result.get("ok"):
        with _cache_lock:
            _cache_entry = (cache_key, time.monotonic(), result)
    return result


def uia_action(
    action: str = "invoke",
    hwnd: int = 0,
    name: str = "",
    automation_id: str = "",
    control_type: str = "",
    text: str = "",
    exact: bool = False,
    index: int = 0,
    press_enter: bool = False,
    timeout_s: float = 2.0,
) -> dict[str, Any]:
    """Isolated UIA semantic command with hard timeout and automatic password redaction."""
    target_hwnd = int(hwnd) if hwnd else int(user32.GetForegroundWindow() or 0)
    invalidate_ui_cache()
    hard_to = max(1.2, min(4.5, float(timeout_s) + 0.65))
    return _worker_client.call(
        "uia_action",
        {
            "action": action,
            "hwnd": target_hwnd,
            "name": name,
            "automation_id": automation_id,
            "control_type": control_type,
            "text": text,
            "exact": exact,
            "index": index,
            "press_enter": press_enter,
            "timeout_s": timeout_s,
        },
        hard_timeout_s=hard_to,
    )


def get_browser_url(hwnd: int = 0) -> dict[str, Any]:
    """Read browser URL via isolated UIA worker."""
    target_hwnd = int(hwnd) if hwnd else int(user32.GetForegroundWindow() or 0)
    return _worker_client.call("get_browser_url", {"hwnd": target_hwnd}, hard_timeout_s=1.8)


def get_password_rects(hwnd: int = 0, timeout_s: float = 0.45) -> list[tuple[int, int, int, int]]:
    """Fast bounded scan for visible password input rects in the target window (for visual screenshot blur)."""
    target_hwnd = int(hwnd) if hwnd else int(user32.GetForegroundWindow() or 0)
    res = _worker_client.call("get_password_rects", {"hwnd": target_hwnd, "timeout_s": timeout_s}, hard_timeout_s=0.85)
    if not res.get("ok"):
        return []
    return [tuple(r) for r in res.get("rects", []) if len(r) == 4]
