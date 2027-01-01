from __future__ import annotations

import ctypes
import json
import sys
from typing import Any

from .privacy import is_sensitive_control_label

COINIT_MULTITHREADED = 0x0


def _run_stdio_loop() -> None:
    """
    Isolated UIA COM worker process communicating via UTF-8 JSON lines over stdin/stdout.
    Runs with COINIT_MULTITHREADED so Electron/WebView2 COM hangs can never deadlock
    the main PyQt6 GUI or HTTP bridge process, and avoids Windows multiprocessing.spawn
    __main__ re-import issues.
    """
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    # Tell comtypes (imported by uiautomation) to initialize COM as MTA (COINIT_MULTITHREADED)
    sys.coinit_flags = COINIT_MULTITHREADED  # type: ignore[attr-defined]

    from . import uia

    uia.ensure_per_monitor_dpi_aware()

    # Signal readiness so the parent knows COM & imports are warmed up
    sys.stdout.write(json.dumps({"ready": True}) + "\n")
    sys.stdout.flush()

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as exc:
            sys.stdout.write(json.dumps({"id": 0, "res": {"ok": False, "error": f"Bad JSON: {exc}"}}) + "\n")
            sys.stdout.flush()
            continue

        if req.get("op") == "__shutdown__":
            break

        req_id = req.get("id", 0)
        op = str(req.get("op") or "")
        kwargs = req.get("kwargs") or {}

        try:
            if op == "inspect_ui":
                res = uia._inspect_ui_direct(**kwargs)
            elif op == "uia_action":
                res = uia._uia_action_direct(**kwargs)
            elif op == "get_browser_url":
                res = uia._get_browser_url_direct(**kwargs)
            elif op == "get_password_rects":
                res = uia._get_password_rects_direct(**kwargs)
            else:
                res = {"ok": False, "error": f"Unknown UIA op: {op}"}
        except Exception as exc:
            res = {"ok": False, "error": f"UIA worker exception: {exc}"}

        try:
            sys.stdout.write(json.dumps({"id": req_id, "res": res}, ensure_ascii=False, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        except Exception:
            break

    try:
        ctypes.windll.ole32.CoUninitialize()
    except Exception:
        pass


def is_ctrl_password(ctrl: Any, name: str, auto_id: str) -> bool:
    try:
        if bool(ctrl.IsPassword):
            return True
    except Exception:
        pass
    return is_sensitive_control_label(name, auto_id)


if __name__ == "__main__":
    _run_stdio_loop()
