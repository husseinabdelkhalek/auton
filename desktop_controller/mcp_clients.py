from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from .config import APP_INSTALL_DIR, BASE_DIR


def resolve_mcp_command() -> tuple[str, list[str]]:
    """Return (command, args) for launching Antigravity Pilot's MCP stdio server."""
    if getattr(sys, "frozen", False):
        mcp_exe = APP_INSTALL_DIR / "AutonMCP.exe"
        if not mcp_exe.exists():
            mcp_exe = APP_INSTALL_DIR / "AntigravityPilotMCP.exe"
        return str(mcp_exe), []
    py = BASE_DIR / ".venv" / "Scripts" / "python.exe"
    cmd = str(py) if py.exists() else sys.executable
    return cmd, [str(BASE_DIR / "run_mcp.py")]


def _appdata() -> Path:
    val = os.environ.get("APPDATA", "").strip()
    return Path(val) if val else (Path.home() / "AppData" / "Roaming")


def _client_specs() -> list[dict[str, Any]]:
    home = Path.home()
    appdata = _appdata()
    return [
        {
            "id": "antigravity",
            "name": "Antigravity / agy CLI",
            "config_path": home / ".gemini" / "antigravity" / "mcp_config.json",
            "detect_dir": home / ".gemini",
            "format": "mcpServers",
        },
        {
            "id": "vscode_copilot",
            "name": "VS Code (GitHub Copilot)",
            "config_path": appdata / "Code" / "User" / "mcp.json",
            "detect_dir": appdata / "Code" / "User",
            "format": "vscode_servers",
        },
        {
            "id": "opencode",
            "name": "OpenCode",
            "config_path": home / ".config" / "opencode" / "opencode.json",
            "detect_dir": home / ".config" / "opencode",
            "format": "opencode",
        },
        {
            "id": "cursor",
            "name": "Cursor",
            "config_path": home / ".cursor" / "mcp.json",
            "detect_dir": home / ".cursor",
            "format": "mcpServers",
        },
        {
            "id": "claude_desktop",
            "name": "Claude Desktop",
            "config_path": appdata / "Claude" / "claude_desktop_config.json",
            "detect_dir": appdata / "Claude",
            "format": "mcpServers",
        },
        {
            "id": "windsurf",
            "name": "Windsurf",
            "config_path": home / ".codeium" / "windsurf" / "mcp_config.json",
            "detect_dir": home / ".codeium" / "windsurf",
            "format": "mcpServers",
        },
        {
            "id": "cline",
            "name": "Cline (VS Code)",
            "config_path": appdata / "Code" / "User" / "globalStorage" / "saoudrizwan.claude-dev" / "settings" / "cline_mcp_settings.json",
            "detect_dir": appdata / "Code" / "User" / "globalStorage" / "saoudrizwan.claude-dev",
            "format": "mcpServers",
        },
        {
            "id": "roo_code",
            "name": "Roo Code (VS Code)",
            "config_path": appdata / "Code" / "User" / "globalStorage" / "rooveterinaryinc.roo-cline" / "settings" / "mcp_settings.json",
            "detect_dir": appdata / "Code" / "User" / "globalStorage" / "rooveterinaryinc.roo-cline",
            "format": "mcpServers",
        },
    ]


def _read_json_safe(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _is_connected(spec: dict[str, Any]) -> bool:
    data = _read_json_safe(spec["config_path"])
    fmt = spec["format"]
    if fmt == "vscode_servers":
        return "antigravity-desktop" in (data.get("servers") or {})
    if fmt == "opencode":
        return "antigravity-desktop" in (data.get("mcp") or {})
    return "antigravity-desktop" in (data.get("mcpServers") or {})


def list_ai_clients() -> list[dict[str, Any]]:
    """List supported AI / open-source MCP clients, their install detection status, and connection state."""
    out: list[dict[str, Any]] = []
    for spec in _client_specs():
        detected = spec["detect_dir"].exists() or spec["config_path"].exists()
        out.append(
            {
                "id": spec["id"],
                "name": spec["name"],
                "detected": detected,
                "connected": _is_connected(spec),
                "config_path": str(spec["config_path"]),
            }
        )
    return out


def connect_client(client_id: str) -> dict[str, Any]:
    """Register `antigravity-desktop` MCP server in the specified AI client's official config file."""
    specs = {s["id"]: s for s in _client_specs()}
    spec = specs.get(client_id)
    if spec is None:
        return {"ok": False, "error": f"Unknown client: {client_id}"}

    cmd, args = resolve_mcp_command()
    cfg_path: Path = spec["config_path"]
    data = _read_json_safe(cfg_path)
    fmt = spec["format"]

    if fmt == "vscode_servers":
        if not isinstance(data.get("servers"), dict):
            data["servers"] = {}
        data["servers"]["antigravity-desktop"] = {
            "type": "stdio",
            "command": cmd,
            "args": args,
            "env": {"PYTHONUTF8": "1", "PILOT_CLIENT_NAME": spec["name"]},
        }
    elif fmt == "opencode":
        if not isinstance(data.get("mcp"), dict):
            data["mcp"] = {}
        data["mcp"]["antigravity-desktop"] = {
            "type": "local",
            "command": [cmd, *args],
            "enabled": True,
            "environment": {"PYTHONUTF8": "1", "PILOT_CLIENT_NAME": spec["name"]},
        }
    else:
        if not isinstance(data.get("mcpServers"), dict):
            data["mcpServers"] = {}
        data["mcpServers"]["antigravity-desktop"] = {
            "command": cmd,
            "args": args,
            "env": {"PYTHONUTF8": "1", "PILOT_CLIENT_NAME": spec["name"]},
        }

    _write_json_atomic(cfg_path, data)
    return {"ok": True, "id": client_id, "name": spec["name"], "config_path": str(cfg_path)}


def connect_all_detected_clients(include_opencode_and_vscode: bool = True) -> dict[str, Any]:
    """Auto-register Antigravity Pilot MCP in every detected AI / open-source client on this PC."""
    connected: list[str] = []
    errors: list[str] = []
    for spec in _client_specs():
        detected = spec["detect_dir"].exists() or spec["config_path"].exists()
        if not detected:
            if include_opencode_and_vscode and spec["id"] in ("vscode_copilot", "opencode"):
                # Only create OpenCode/VS Code config if parent app exists or user explicitly requested
                if spec["id"] == "vscode_copilot" and not (_appdata() / "Code").exists():
                    continue
                if spec["id"] == "opencode" and not (Path.home() / ".config" / "opencode").exists():
                    continue
            else:
                continue
        try:
            res = connect_client(spec["id"])
            if res.get("ok"):
                connected.append(spec["name"])
            else:
                errors.append(f"{spec['name']}: {res.get('error')}")
        except Exception as exc:
            errors.append(f"{spec['name']}: {exc}")
    return {"ok": len(errors) == 0, "connected": connected, "count": len(connected), "errors": errors}


def get_universal_mcp_snippet() -> str:
    """Return a clean JSON MCP config snippet for pasting into any custom AI client."""
    cmd, args = resolve_mcp_command()
    return json.dumps(
        {
            "mcpServers": {
                "antigravity-desktop": {
                    "command": cmd,
                    "args": args,
                    "env": {"PYTHONUTF8": "1"},
                }
            }
        },
        indent=2,
        ensure_ascii=False,
    )
