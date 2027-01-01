from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from typing import Any

from mcp import types
from mcp.server.mcpserver import MCPServer

from .config import BASE_DIR, ConfigManager

_config = ConfigManager()

INSTRUCTIONS = (
    "Antigravity Pilot — fast, low-quota, command-first Windows automation & research.\n"
    "1) COMMAND-FIRST & QUOTA DISCIPLINE: Prefer zero-vision tools (`youtube_deep_research`, `discover_site_api`, `web_fetch_smart`, "
    "`browser_dom_action`, `find_app`, `find_account`, `uia_action`, `window_action`, `clipboard_action('paste')`, `run_shell_command`, `batch_actions`) "
    "over `capture_screen`. Chain deterministic steps via `batch_actions` to cut round-trips. When screenshots are needed, use `window_only=True`.\n"
    "2) ANTI-SHALLOW-COMPLETION: For YouTube reviews, ALWAYS inspect transcripts + top comments via `youtube_deep_research` (never stop at a search page). "
    "For site APIs, ALWAYS run `discover_site_api` (and `browser_dom_action` for SPAs).\n"
    "3) MULTI-ACCOUNT & TAB HYGIENE: NEVER brute-force emails (`u/0, u/1...`) or open multiple tabs! Call `find_account` first -> if unknown, ask ONCE via `hud_ask_user` -> save via `remember_account`. Reuse the active tab (`navigate`).\n"
    "4) PILOT CAPSULE: Call `hud_update(state='working', ...)` during tasks, `hud_update(state='done', step='خلصت ✓', message='<2-4 concise lines>')` when finished, and immediately obey `[LIVE USER STEERING]`.\n"
    "5) SAFETY: Never click taskbar icons by guessing; always verify chat/recipient headers before pressing Enter to send."
)

mcp = MCPServer("antigravity-desktop", instructions=INSTRUCTIONS)


def _detect_mcp_client_name() -> str:
    explicit = os.environ.get("PILOT_CLIENT_NAME", "").strip()
    if explicit:
        return explicit
    if os.environ.get("PILOT_HEADLESS_AGY") == "1":
        return "Antigravity CLI"
    if os.environ.get("ANTIGRAVITY_VSCODE_HOST") or os.environ.get("ANTIGRAVITY_LS_ADDRESS"):
        return "Antigravity IDE"
    if os.environ.get("CURSOR_TRACE_ID") or os.environ.get("CURSOR_CLI"):
        return "Cursor"
    if os.environ.get("OPENCODE") or os.environ.get("OPENCODE_CLIENT"):
        return "OpenCode"
    if os.environ.get("VSCODE_PID") or os.environ.get("TERM_PROGRAM", "").lower() == "vscode":
        return "VS Code (Copilot)"
    return "MCP Client"


_MCP_CLIENT_NAME = _detect_mcp_client_name()


def _call_bridge(action: str, params: dict[str, Any] | None = None, timeout: float = 35.0) -> dict[str, Any]:
    _config.load()
    url = f"http://127.0.0.1:{_config.port}/action"
    req_params = dict(params or {})
    req_params.setdefault("_mcp_client", _MCP_CLIENT_NAME)
    payload = json.dumps({"action": action, "params": req_params}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "X-Antigravity-Token": _config.auth_token,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8"))
            return {"ok": False, "error": body.get("error", str(exc))}
        except Exception:
            return {"ok": False, "error": f"HTTP {exc.code}: {exc.reason}"}
    except urllib.error.URLError:
        launcher = BASE_DIR / "launch_app.vbs"
        return {
            "ok": False,
            "error": (
                "Antigravity Desktop Controller app is NOT running. "
                f"Please launch it first ({launcher}) and select 'View Only' or 'Full Control'."
            ),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _format_result(res: dict[str, Any], indent: int | None = None) -> str:
    steering_msgs = res.pop("live_user_steering", None)
    body = json.dumps(res, ensure_ascii=False, separators=(",", ":")) if indent is None else json.dumps(res, indent=indent, ensure_ascii=False)
    if steering_msgs:
        bullets = "\n".join(f"- {m}" for m in steering_msgs)
        body += (
            "\n\n[LIVE USER STEERING FROM TOP-RIGHT PILOT HUD — OBEY IMMEDIATELY]:\n"
            f"{bullets}"
        )
    return body


@mcp.tool()
def desktop_status() -> str:
    """Check Desktop Controller status, control mode, pause state, AppMemory stats, HUD status, monitors, and cursor."""
    res = _call_bridge("status", {})
    return json.dumps(res, ensure_ascii=False, separators=(",", ":"))


@mcp.tool()
def batch_actions(steps: list[dict[str, Any]]) -> str:
    """
    Execute up to 15 sequential desktop actions in a SINGLE tool call to minimize LLM round-trips and quota.
    Each step: {'action': '<tool_name>', 'params': {...}} (e.g. focus_window -> hotkey -> clipboard_action -> wait).
    Stops immediately on the first failed step.
    """
    res = _call_bridge("batch_actions", {"steps": steps}, timeout=60.0)
    return _format_result(res)


# ---- Top-Right Pilot Capsule & Visual Callout Tools ----

@mcp.tool()
def hud_update(
    step: str,
    state: str = "working",
    goal: str | None = None,
    message: str = "",
) -> str:
    """
    Update the Top-Right Floating Pilot Capsule with live progress, current goal, and optional concise message.
    state: 'working' | 'done' | 'idle' | 'paused'.
    Always call with state='done' and a short 2-4 line message when a task finishes!
    """
    params: dict[str, Any] = {"step": step, "state": state, "message": message}
    if goal is not None:
        params["goal"] = goal
    res = _call_bridge("hud_update", params)
    return _format_result(res)


@mcp.tool()
def hud_ask_user(
    question: str,
    options: list[str] | None = None,
    timeout_s: float = 180.0,
) -> str:
    """
    Ask the user a question inside the Top-Right Floating Pilot Capsule (auto-expands with clickable options)
    and wait for their answer (or typed reply). Use whenever preferences are ambiguous or confirmation is helpful.
    """
    res = _call_bridge(
        "hud_ask_user",
        {"question": question, "options": options or [], "timeout_s": timeout_s},
        timeout=max(20.0, float(timeout_s) + 15.0),
    )
    return _format_result(res)


@mcp.tool()
def hud_check_messages() -> str:
    """Check and drain any live steering instructions the user typed in the Top-Right Pilot Capsule, plus pause state."""
    res = _call_bridge("hud_check_messages", {})
    return _format_result(res)


@mcp.tool()
def annotate_screen(
    x: int,
    y: int,
    width: int = 0,
    height: int = 0,
    label: str = "",
    color: str = "#F5F5F7",
    duration_ms: int = 2200,
    coord_space: str = "screen",
    sticky: bool = False,
    hwnd: int = 0,
    auto_advance: bool = False,
    guide_steps: list[dict[str, Any]] | None = None,
) -> str:
    """
    Draw a clean frosted-glass highlight box (if width/height > 0) or target ring (if width=0, height=0) with a label
    directly on the user's screen (click-through, multi-monitor DPI aware).
    Set sticky=True (or pass guide_steps) for Sticky Guide Mode: tracks the window via SetWinEventHook,
    hides on Z-order occlusion, and auto-advances when the user clicks the highlighted target.
    """
    res = _call_bridge(
        "annotate_screen",
        {
            "x": x,
            "y": y,
            "width": width,
            "height": height,
            "label": label,
            "color": color,
            "duration_ms": duration_ms,
            "coord_space": coord_space,
            "sticky": sticky,
            "hwnd": hwnd,
            "auto_advance": auto_advance,
            "guide_steps": guide_steps or [],
        },
    )
    return _format_result(res, indent=None)


# ---- App Memory & Command-First App Control Tools ----

@mcp.tool()
def find_app(query: str = "", limit: int = 5) -> str:
    """
    Search persistent AppMemory (built-in + auto-indexed Start Menu + Registry App Paths)
    for exact executable paths, URI schemes, keyboard shortcuts, CLI examples, and learned notes.
    Supports English and Arabic app names (e.g. 'chrome', 'كروم', 'whatsapp', 'واتساب', 'vscode').
    """
    res = _call_bridge("find_app", {"query": query, "limit": limit})
    return _format_result(res)


@mcp.tool()
def remember_app(
    app: str,
    notes: str = "",
    shortcuts: dict[str, str] | None = None,
    cli_example: str = "",
    exe_path: str = "",
    alias: str = "",
    control_strategy: str = "",
) -> str:
    """Save newly learned app shortcuts, CLI commands, or control strategies into persistent AppMemory."""
    res = _call_bridge(
        "remember_app",
        {
            "app": app,
            "notes": notes,
            "shortcuts": shortcuts or {},
            "cli_example": cli_example,
            "exe_path": exe_path,
            "alias": alias,
            "control_strategy": control_strategy,
        },
    )
    return _format_result(res)


@mcp.tool()
def find_account(query: str = "", service: str = "", limit: int = 8) -> str:
    """
    Look up saved project -> service -> email/account/URL mappings (e.g. which Google account owns a Search Console property).
    ALWAYS call this BEFORE opening multi-account web services so you never brute-force emails or spam tabs.
    """
    res = _call_bridge("find_account", {"query": query, "service": service, "limit": limit})
    return _format_result(res)


@mcp.tool()
def remember_account(
    project: str,
    service: str,
    account: str,
    url: str = "",
    notes: str = "",
) -> str:
    """
    Persist which non-secret account/email/URL owns a project on a service (NEVER store passwords or tokens).
    Example: remember_account(project='mysite.com', service='Google Search Console', account='work@gmail.com', url='https://search.google.com/search-console?resource_id=...')
    """
    res = _call_bridge(
        "remember_account",
        {"project": project, "service": service, "account": account, "url": url, "notes": notes},
    )
    return _format_result(res)


@mcp.tool()
def remember_user_fact(
    fact: str,
    category: str = "work",
    key: str = "",
) -> str:
    """
    Save a durable fact or preference learned about the user's work, study, favorite apps, channels, or style
    so Antigravity Pilot remembers and adapts across all future sessions and AI clients.
    category: 'work' | 'study' | 'preference' | 'habit' | 'project' | 'general'.
    """
    res = _call_bridge(
        "remember_user_fact",
        {"fact": fact, "category": category, "key": key},
    )
    return _format_result(res)


@mcp.tool()
def get_user_memory(query: str = "") -> str:
    """Read learned facts, preferences, and recurring habits about the user."""
    res = _call_bridge("get_user_memory", {"query": query})
    return _format_result(res)


@mcp.tool()
def save_skill(
    name: str,
    steps: list[dict[str, Any]] | None = None,
    description: str = "",
    skill_id: str = "",
    use_recent_trace: bool = False,
) -> str:
    """
    Compile a multi-step desktop/browser workflow (or recent trace) into a reusable 0-token local JSON Skill
    with fallback locators and optional {{param}} placeholders.
    """
    res = _call_bridge(
        "save_skill",
        {
            "name": name,
            "steps": steps,
            "description": description,
            "skill_id": skill_id,
            "use_recent_trace": use_recent_trace,
        },
    )
    return _format_result(res, indent=None)


@mcp.tool()
def list_skills() -> str:
    """List all compiled 0-token Workflow Skills saved locally."""
    res = _call_bridge("list_skills", {})
    return _format_result(res)


@mcp.tool()
def run_skill(
    skill_id: str,
    args: dict[str, Any] | None = None,
    heal: bool = True,
) -> str:
    """
    Replay a compiled local Workflow Skill in <1s with 0 LLM tokens.
    If a step's locator breaks (UI updated), Surgical Self-Healing automatically repairs only that step and persists version+1.
    """
    res = _call_bridge("run_skill", {"skill_id": skill_id, "args": args or {}, "heal": heal}, timeout=95.0)
    return _format_result(res)


@mcp.tool()
def uia_action(
    action: str = "invoke",
    name: str = "",
    automation_id: str = "",
    control_type: str = "",
    text: str = "",
    hwnd: int = 0,
    exact: bool = False,
    index: int = 0,
    press_enter: bool = False,
) -> str:
    """
    Execute a direct semantic UI Automation command on a matching element (no coordinate guessing).
    action: 'invoke' | 'click' | 'set_value' | 'get_value' | 'focus' | 'select' | 'toggle' | 'expand' | 'collapse'.
    Automatically highlights the target and falls back to fast click/clipboard-paste if an Electron/web control lacks COM patterns.
    """
    res = _call_bridge(
        "uia_action",
        {
            "action": action,
            "name": name,
            "automation_id": automation_id,
            "control_type": control_type,
            "text": text,
            "hwnd": hwnd,
            "exact": exact,
            "index": index,
            "press_enter": press_enter,
        },
    )
    return _format_result(res)


@mcp.tool()
def window_action(
    action: str,
    title: str = "",
    hwnd: int = 0,
    x: int = 0,
    y: int = 0,
    width: int = 0,
    height: int = 0,
) -> str:
    """
    Direct Win32 window command without dragging the mouse.
    action: 'maximize' | 'minimize' | 'restore' | 'close' | 'snap_left' | 'snap_right' | 'move_resize' | 'get_active_url'.
    """
    res = _call_bridge(
        "window_action",
        {
            "action": action,
            "title": title,
            "hwnd": hwnd,
            "x": x,
            "y": y,
            "width": width,
            "height": height,
        },
    )
    return _format_result(res)


@mcp.tool()
def clipboard_action(
    action: str = "get",
    text: str = "",
    press_enter: bool = False,
    preserve_clipboard: bool = True,
) -> str:
    """
    Fast Windows clipboard command:
    - 'get': read current clipboard text
    - 'set': copy text to clipboard
    - 'paste': instantly paste Arabic/English text into focused app via Ctrl+V (much faster than keystroke typing).
    """
    res = _call_bridge(
        "clipboard_action",
        {
            "action": action,
            "text": text,
            "press_enter": press_enter,
            "preserve_clipboard": preserve_clipboard,
        },
    )
    return _format_result(res, indent=None)


@mcp.tool()
def run_shell_command(
    command: str,
    shell: str = "powershell",
    cwd: str = "",
    timeout_s: float = 25.0,
) -> str:
    """
    Run a PowerShell or CMD command silently in the background (no console window flash).
    Use for file ops, system inspection, launching scripted tasks, or app automation faster than GUI clicks.
    """
    res = _call_bridge(
        "run_shell_command",
        {"command": command, "shell": shell, "cwd": cwd or None, "timeout_s": timeout_s},
        timeout=max(35.0, float(timeout_s) + 10.0),
    )
    return _format_result(res)


# ---- Deep YouTube Research & Web/API Intelligence Tools ----

@mcp.tool()
def youtube_deep_research(
    query: str,
    max_videos: int = 4,
    languages: list[str] | None = None,
    include_comments: bool = True,
    max_comments: int = 10,
    must_cover: list[str] | None = None,
    exclude_shorts: bool = True,
) -> str:
    """
    Search YouTube AND deeply inspect multiple candidate videos in parallel in seconds:
    extracts each video's transcript (intro + middle + conclusion/verdict), top viewer comments,
    views/likes ratio, chapters, sponsor disclosures, and keyword timestamps.
    ALWAYS use this for YouTube review/recommendation tasks instead of stopping at a search page!
    """
    res = _call_bridge(
        "youtube_deep_research",
        {
            "query": query,
            "max_videos": max_videos,
            "languages": languages,
            "include_comments": include_comments,
            "max_comments": max_comments,
            "must_cover": must_cover,
            "exclude_shorts": exclude_shorts,
        },
        timeout=95.0,
    )
    return _format_result(res)


@mcp.tool()
def youtube_inspect_video(
    url_or_id: str,
    languages: list[str] | None = None,
    max_comments: int = 35,
    transcript_max_chars: int = 14000,
    transcript_query: str = "",
) -> str:
    """Deeply inspect a single YouTube video URL or ID: full transcript, top comments, chapters, and keyword jump timestamps."""
    res = _call_bridge(
        "youtube_inspect_video",
        {
            "url_or_id": url_or_id,
            "languages": languages,
            "max_comments": max_comments,
            "transcript_max_chars": transcript_max_chars,
            "transcript_query": transcript_query,
        },
        timeout=95.0,
    )
    return _format_result(res)


@mcp.tool()
def discover_site_api(
    url: str,
    goal: str = "",
    max_probes: int = 12,
) -> str:
    """
    Deeply inspect a website to discover its official APIs, OpenAPI/Swagger specs, developer docs pages,
    API subdomains (api.*, docs.*), auth headers, and frontend JS bundle endpoints in parallel.
    """
    res = _call_bridge(
        "discover_site_api",
        {"url": url, "goal": goal, "max_probes": max_probes},
        timeout=95.0,
    )
    return _format_result(res)


@mcp.tool()
def web_fetch_smart(
    url: str,
    extract_links: bool = True,
    extract_code: bool = True,
    max_chars: int = 8000,
) -> str:
    """Fetch any webpage or JSON/OpenAPI URL directly without opening a browser; returns clean text, code blocks, and prioritized API/docs links."""
    res = _call_bridge(
        "web_fetch_smart",
        {
            "url": url,
            "extract_links": extract_links,
            "extract_code": extract_code,
            "max_chars": max_chars,
        },
        timeout=45.0,
    )
    return _format_result(res)


@mcp.tool()
def browser_dom_action(
    action: str,
    url: str = "",
    selector: str = "",
    element_id: int = 0,
    tab_id: int = 0,
    text: str = "",
    js: str = "",
    press_enter: bool = False,
    new_tab: bool = False,
    browser: str = "chrome",
    port: int = 9222,
    launch_if_needed: bool = True,
) -> str:
    """
    Drive Brave, Chrome, or Edge directly via the Manifest V3 Extension Bridge (zero debug port needed!)
    with automatic fallback to CDP.
    action: 'list_tabs' | 'snapshot_dom' | 'get_content' | 'navigate' | 'switch_tab' | 'click' | 'type' | 'get_network_apis' | 'eval'.
    Use snapshot_dom first for a compact numbered DOM map ([1], [2], ...), then click/type by element_id!
    """
    res = _call_bridge(
        "browser_dom_action",
        {
            "action": action,
            "url": url,
            "selector": selector,
            "element_id": element_id,
            "tab_id": tab_id,
            "text": text,
            "js": js,
            "press_enter": press_enter,
            "new_tab": new_tab,
            "browser": browser,
            "port": port,
            "launch_if_needed": launch_if_needed,
        },
        timeout=95.0,
    )
    return _format_result(res)


# ---- Screen, Window & Precision Input Tools ----

@mcp.tool()
def capture_screen(
    monitor_index: int = 1,
    max_width: int = 768,
    jpeg_quality: int = 50,
    draw_cursor: bool = True,
    window_only: bool = False,
    hwnd: int = 0,
    zone: str = "",
    region: list[int] | None = None,
    force: bool = False,
) -> list[types.TextContent | types.ImageContent]:
    """
    Capture the desktop screen (prefer window_only=True or zone='top'|'bottom'|'left'|'right'|'center' to save vision quota).
    Automatically skips resending identical unchanged frames unless force=True.
    """
    params: dict[str, Any] = {
        "monitor_index": monitor_index,
        "max_width": max_width,
        "jpeg_quality": jpeg_quality,
        "draw_cursor": draw_cursor,
        "window_only": window_only,
        "hwnd": hwnd,
        "zone": zone,
        "force": force,
    }
    if region and len(region) == 4:
        params["region"] = region
    res = _call_bridge("capture_screen", params)
    if not res.get("ok") or res.get("unchanged"):
        return [types.TextContent(type="text", text=_format_result(res, indent=None))]

    meta = res["metadata"]
    summary = (
        f"Screen captured: image={meta['image_width']}x{meta['image_height']}, "
        f"native={meta['screen_width']}x{meta['screen_height']}, "
        f"origin=({meta['monitor_left']},{meta['monitor_top']}), "
        f"cursor=({meta['cursor_x']},{meta['cursor_y']}), "
        f"saved={meta['file_path']}\n"
        f"Use coord_space='image' with x in [0..{meta['image_width']}], y in [0..{meta['image_height']}]."
    )
    steering_msgs = res.get("live_user_steering")
    if steering_msgs:
        bullets = "\n".join(f"- {m}" for m in steering_msgs)
        summary += (
            "\n\n[LIVE USER STEERING FROM TOP-RIGHT PILOT HUD — OBEY IMMEDIATELY]:\n"
            f"{bullets}"
        )
    return [
        types.TextContent(type="text", text=summary),
        types.ImageContent(type="image", data=res["image_base64"], mime_type="image/jpeg"),
    ]


@mcp.tool()
def inspect_ui(
    hwnd: int = 0,
    query: str = "",
    max_depth: int = 6,
    max_items: int = 60,
    interactive_only: bool = True,
) -> str:
    """
    Read visible UI Automation elements (buttons, inputs, list items, tabs, etc.) from the foreground
    or specified window with exact `center_x`, `center_y` coordinates (`coord_space='screen'`).
    """
    res = _call_bridge(
        "inspect_ui",
        {
            "hwnd": hwnd,
            "query": query,
            "max_depth": max_depth,
            "max_items": max_items,
            "interactive_only": interactive_only,
        },
    )
    return _format_result(res)


@mcp.tool()
def list_windows() -> str:
    """List all visible open desktop windows with their title, process name, hwnd, position, and size."""
    res = _call_bridge("list_windows", {})
    return _format_result(res)


@mcp.tool()
def focus_window(title: str = "", hwnd: int = 0) -> str:
    """Bring an open window to the foreground by partial title/process match or exact hwnd."""
    params: dict[str, Any] = {}
    if hwnd:
        params["hwnd"] = hwnd
    if title:
        params["title"] = title
    res = _call_bridge("focus_window", params)
    return _format_result(res)


@mcp.tool()
def launch_app(app: str, args: list[str] | None = None) -> str:
    """
    Launch a desktop application by friendly name (uses AppMemory + aliases + Start Menu),
    URI scheme (e.g. 'ms-settings:wifi'), or full executable path, with optional CLI args.
    """
    res = _call_bridge("launch_app", {"app": app, "args": args or []})
    return _format_result(res)


@mcp.tool()
def move_mouse(
    x: float,
    y: float,
    coord_space: str = "image",
    duration_ms: int = 0,
) -> str:
    """Smoothly and visibly move the mouse cursor to (x, y). coord_space: 'image' | 'screen' | 'normalized'."""
    params: dict[str, Any] = {"x": x, "y": y, "coord_space": coord_space}
    if duration_ms > 0:
        params["duration_ms"] = duration_ms
    res = _call_bridge("move_mouse", params)
    return _format_result(res, indent=None)


@mcp.tool()
def click(
    x: float | None = None,
    y: float | None = None,
    button: str = "left",
    clicks: int = 1,
    coord_space: str = "image",
) -> str:
    """
    Smoothly move the mouse to (x, y) (if provided) and click.
    Prefer `uia_action` or `browser_dom_action` before clicking by coordinates.
    """
    params: dict[str, Any] = {"button": button, "clicks": clicks, "coord_space": coord_space}
    if x is not None and y is not None:
        params["x"] = x
        params["y"] = y
    res = _call_bridge("click", params)
    return _format_result(res, indent=None)


@mcp.tool()
def drag(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    button: str = "left",
    coord_space: str = "image",
) -> str:
    """Smoothly drag the mouse from (x1, y1) to (x2, y2)."""
    res = _call_bridge(
        "drag",
        {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "button": button, "coord_space": coord_space},
    )
    return _format_result(res, indent=None)


@mcp.tool()
def scroll(
    amount: int,
    x: float | None = None,
    y: float | None = None,
    horizontal: bool = False,
    coord_space: str = "image",
) -> str:
    """Scroll the mouse wheel. Positive amount scrolls up/right; negative amount scrolls down/left."""
    params: dict[str, Any] = {"amount": amount, "horizontal": horizontal, "coord_space": coord_space}
    if x is not None and y is not None:
        params["x"] = x
        params["y"] = y
    res = _call_bridge("scroll", params)
    return _format_result(res, indent=None)


@mcp.tool()
def type_text(text: str, press_enter: bool = False, interval_ms: int = 8) -> str:
    """Type Unicode text (supports both Arabic and English) into the currently focused app. For long text, clipboard_action('paste') is faster."""
    res = _call_bridge("type_text", {"text": text, "press_enter": press_enter, "interval_ms": interval_ms})
    return _format_result(res, indent=None)


@mcp.tool()
def hotkey(keys: list[str]) -> str:
    """Press a keyboard shortcut or single key, e.g. ['ctrl', 'c'], ['ctrl', 'l'], ['alt', 'tab'], or ['enter']."""
    res = _call_bridge("hotkey", {"keys": keys})
    return _format_result(res, indent=None)


@mcp.tool()
def wait(seconds: float = 1.0) -> str:
    """Wait briefly (up to 10 seconds) for an app to open or finish animating before the next step."""
    res = _call_bridge("wait", {"seconds": seconds})
    return _format_result(res, indent=None)


def _register_session_async() -> None:
    if os.environ.get("PILOT_HEADLESS_AGY") == "1":
        return
    ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    proj = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
    if not (ls_addr and csrf):
        return
    threading.Thread(
        target=lambda: _call_bridge(
            "register_antigravity_session",
            {"ls_address": ls_addr, "csrf_token": csrf, "project_id": proj},
            timeout=3.0,
        ),
        daemon=True,
    ).start()


def main() -> None:
    _register_session_async()
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
