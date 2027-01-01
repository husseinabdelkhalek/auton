from __future__ import annotations

import copy
import json
import os
import secrets
import sys
import threading
import uuid
from pathlib import Path
from typing import Any

if getattr(sys, "frozen", False):
    APP_INSTALL_DIR = Path(sys.executable).resolve().parent
    _local_app = os.environ.get("LOCALAPPDATA", "").strip()
    BASE_DIR = (Path(_local_app) / "AntigravityPilot") if _local_app else APP_INSTALL_DIR
    BASE_DIR.mkdir(parents=True, exist_ok=True)
else:
    APP_INSTALL_DIR = Path(__file__).resolve().parent.parent
    BASE_DIR = APP_INSTALL_DIR

EXTENSION_DIR = APP_INSTALL_DIR / "extension"
CONFIG_PATH = BASE_DIR / "config.json"
SCREENSHOT_DIR = BASE_DIR / "captures"

DEFAULT_CONFIG: dict[str, Any] = {
    "port": 47891,
    "ext_port": 47892,
    "auth_token": "",
    "mode": "full_control",  # "off" | "view_only" | "full_control"
    "permissions": {
        "allow_screen": True,
        "allow_mouse": True,
        "allow_keyboard": True,
        "allow_launch_apps": True,
        "allow_commands": True,
        "require_confirm_launch": False,
        "require_confirm_hotkeys": False,
    },
    "mouse": {
        "smooth_movement": True,
        "move_duration_ms": 140,
        "show_overlay": True,
        "yield_on_user_move": True,
    },
    "screen": {
        "max_width": 768,
        "jpeg_quality": 50,
        "monitor_index": 1,
    },
    "hud": {
        "enabled": True,
        "auto_expand_on_activity": True,
        "show_annotations": True,
        "hotkey": "ctrl+alt+space",
        "position": "taskbar",  # "taskbar" | "top_right"
        "taskbar_x": -1,
    },
    "agent": {
        "active_backend": "auto",  # "auto" | "agy" | "opencode" | "claude_cli" | "codex_cli" | "gemini_cli" | "local" | "api"
        "provider": "gemini",
        "model": "gemini-2.5-flash",
        "fast_model": "gemini-2.5-flash",
        "agy_model": "auto",  # "flash" | "auto" | "pro"
        "api_key": "",
        "base_url": "",
        "max_steps": 24,
    },
    "privacy": {
        "enabled": True,
        "scrub_text": True,
        "mask_passwords_in_screenshots": True,
        "confirm_tier2": False,
    },
    "voice": {
        "model": "gemini-2.5-flash-native-audio-preview-12-2025",
        "mode": "headphones",  # "headphones" | "speaker"
    },
    "app_allowlist": [],
    "ui": {
        "always_on_top": False,
        "compact_mode": False,
        "language": "ar",  # "ar" | "en"
    },
    "updates": {
        "server_url": "https://antigravity-pilot-updates.hussianabdk577.workers.dev",
        "channel": "stable",
        "auto_check": True,
        "auto_download": True,
        "auto_apply_on_exit": True,
        "telemetry_enabled": True,
        "install_id": "",
        "skipped_version": "",
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = v
    return result


class ConfigManager:
    """Thread-safe persisted settings manager."""

    def __init__(self, path: Path = CONFIG_PATH) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._data: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        self.load()

    def load(self) -> dict[str, Any]:
        with self._lock:
            changed = False
            if self.path.exists():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    self._data = _deep_merge(DEFAULT_CONFIG, raw)
                except Exception:
                    self._data = copy.deepcopy(DEFAULT_CONFIG)
                    changed = True
            else:
                changed = True

            if not self._data.get("auth_token"):
                self._data["auth_token"] = secrets.token_hex(24)
                changed = True

            upd = self._data.get("updates")
            if isinstance(upd, dict) and not upd.get("install_id"):
                upd["install_id"] = str(uuid.uuid4())
                changed = True

            if changed:
                self.save()
            return copy.deepcopy(self._data)

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(self._data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            tmp.replace(self.path)

    def get_all(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    def get(self, *keys: str, default: Any = None) -> Any:
        with self._lock:
            cur: Any = self._data
            for k in keys:
                if isinstance(cur, dict) and k in cur:
                    cur = cur[k]
                else:
                    return default
            return copy.deepcopy(cur)

    def set(self, value: Any, *keys: str) -> None:
        with self._lock:
            cur = self._data
            for k in keys[:-1]:
                if k not in cur or not isinstance(cur[k], dict):
                    cur[k] = {}
                cur = cur[k]
            cur[keys[-1]] = value
            self.save()

    @property
    def port(self) -> int:
        return int(self.get("port", default=47891))

    @property
    def auth_token(self) -> str:
        return str(self.get("auth_token", default=""))

    @property
    def mode(self) -> str:
        return str(self.get("mode", default="off"))

    def set_mode(self, mode: str) -> None:
        if mode not in ("off", "view_only", "full_control"):
            raise ValueError(f"Invalid mode: {mode}")
        self.set(mode, "mode")

    def can_view_screen(self) -> tuple[bool, str]:
        mode = self.mode
        if mode == "off":
            return False, "Control is currently OFF. Enable 'View Only' or 'Full Control' in the Desktop Controller app."
        if not self.get("permissions", "allow_screen", default=True):
            return False, "Screen viewing permission is disabled in the Desktop Controller app."
        return True, ""

    def can_use_mouse(self) -> tuple[bool, str]:
        if self.mode != "full_control":
            return False, f"Mouse control blocked (current mode: '{self.mode}'). Switch to 'Full Control' in the Desktop Controller app."
        if not self.get("permissions", "allow_mouse", default=True):
            return False, "Mouse permission is disabled in the Desktop Controller app."
        return True, ""

    def can_use_keyboard(self) -> tuple[bool, str]:
        if self.mode != "full_control":
            return False, f"Keyboard control blocked (current mode: '{self.mode}'). Switch to 'Full Control' in the Desktop Controller app."
        if not self.get("permissions", "allow_keyboard", default=True):
            return False, "Keyboard permission is disabled in the Desktop Controller app."
        return True, ""

    def can_launch_app(self, target: str) -> tuple[bool, str]:
        if self.mode != "full_control":
            return False, f"App launching blocked (current mode: '{self.mode}'). Switch to 'Full Control' in the Desktop Controller app."
        if not self.get("permissions", "allow_launch_apps", default=True):
            return False, "App launch permission is disabled in the Desktop Controller app."
        allowlist = [a.strip().lower() for a in self.get("app_allowlist", default=[]) if a.strip()]
        if allowlist:
            low = target.strip().lower()
            name = Path(low).stem
            if not any(entry in low or entry == name for entry in allowlist):
                return False, f"App '{target}' is not in the allowed apps list ({', '.join(allowlist)})."
        return True, ""

    def can_run_commands(self) -> tuple[bool, str]:
        if self.mode != "full_control":
            return False, f"Command execution blocked (current mode: '{self.mode}'). Switch to 'Full Control' in the Desktop Controller app."
        if not self.get("permissions", "allow_commands", default=True):
            return False, "Command execution permission is disabled in the Desktop Controller app."
        return True, ""
