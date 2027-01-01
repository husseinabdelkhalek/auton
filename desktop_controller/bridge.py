from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from .app_memory import AppMemory
from .browser_cdp import browser_dom_action
from .commands import clipboard_get, clipboard_set, paste_text_fast, run_shell_command, window_action
from .config import ConfigManager
from .ext_bridge import ExtensionBridgeServer
from .overlay import ScreenAnnotationOverlay
from .privacy import classify_risk, scrub_data
from .screen import capture_screen, get_monitors, grab_thumb_bytes, thumb_mad_diff
from .skills_engine import SkillsEngine
from .steering import SteeringBroker
from .user_memory import UserMemory
from .uia import (
    ensure_per_monitor_dpi_aware,
    get_password_rects,
    get_window_bounds,
    inspect_ui,
    invalidate_ui_cache,
    uia_action,
)
from .web_intel import discover_site_api, web_fetch_smart
from .win32_engine import ActionAbortedError, UserTakeoverError, Win32Engine, get_cursor_pos, get_virtual_screen_bounds
from .youtube_research import youtube_deep_research, youtube_inspect_video

ensure_per_monitor_dpi_aware()

_UI_MUTATING_ACTIONS = frozenset({
    "focus_window",
    "launch_app",
    "uia_action",
    "window_action",
    "clipboard_action",
    "click",
    "drag",
    "scroll",
    "type_text",
    "hotkey",
})

_PASSIVE_ACTIONS = frozenset({
    "status",
    "show_ui",
    "quit_app",
    "hud_check_messages",
    "register_antigravity_session",
})

_SCRUBBED_ACTIONS = frozenset({
    "inspect_ui",
    "uia_action",
    "clipboard_action",
    "run_shell_command",
    "web_fetch_smart",
    "browser_dom_action",
    "discover_site_api",
})

_PILOT_CONVERSATION_PREFIX = (
    "[تم إرسال هذا الطلب مباشرة من كبسولة Antigravity Pilot]\n"
    "التزم بالتالي:\n"
    "1) ابدأ فوراً باستدعاء hud_update(state='working', goal='...', step='...') وحدّث الخطوات أثناء الشغل.\n"
    "2) استخدم أدوات antigravity-desktop الذكية (youtube_deep_research, discover_site_api, find_app, find_account, uia_action, browser_dom_action, run_shell_command).\n"
    "3) قاعدة الحسابات المتعددة (صارمة): ممنوع تماماً تجربة كل الإيميلات واحد واحد (u/0, u/1...) أو فتح تابات كتير للتخمين! "
    "راجع find_account الأول؛ لو الحساب مش محفوظ ومش واضح، اسأل المستخدم مرة واحدة عبر hud_ask_user ('أي إيميل/حساب عليه المشروع ده؟') وبعدها احفظه فوراً بـ remember_account عشان ما تسألش تاني.\n"
    "4) عند الانتهاء، استدعِ حتماً hud_update(state='done', step='خلصت ✓', message='<رد مختصر ومباشر بالعربي في 2 إلى 4 سطور فقط مع الرابط إن وجد>')\n\n"
    "طلب المستخدم:\n"
)


class DesktopBridge:
    """Localhost-only HTTP bridge between the MCP server, Top-Right HUD, and Windows Desktop."""

    def __init__(
        self,
        config: ConfigManager,
        engine: Win32Engine,
        steering: SteeringBroker | None = None,
        app_memory: AppMemory | None = None,
        annotator: ScreenAnnotationOverlay | None = None,
        on_log: Callable[[str, str], None] | None = None,
        on_confirm: Callable[[str, str], bool] | None = None,
        on_activity: Callable[[str], None] | None = None,
        on_show_ui: Callable[[], None] | None = None,
        on_quit: Callable[[], None] | None = None,
    ) -> None:
        self.config = config
        self.engine = engine
        self.steering = steering or SteeringBroker()
        self.app_memory = app_memory or AppMemory()
        self.annotator = annotator
        self.on_log = on_log
        self.on_confirm = on_confirm
        self.on_activity = on_activity
        self.on_show_ui = on_show_ui
        self.on_quit = on_quit

        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        ext_port = int(self.config.get("ext_port", default=47892))
        self.ext_bridge = ExtensionBridgeServer(port=ext_port, auth_token=self.config.auth_token)
        self.skills = SkillsEngine(self.config)
        self.user_memory = UserMemory()
        self._last_capture: dict[str, Any] | None = None
        self._last_frame_sig: tuple[str, tuple[int, int, int, int] | None] | None = None
        self._lock = threading.Lock()
        self._last_action_ts: float = 0.0
        self._idle_timer: threading.Timer | None = None
        self._agy_ls_address: str = ""
        self._agy_csrf_token: str = ""
        self._agy_project_id: str = ""
        self._active_conv_id: str = ""
        self._active_conv_running: bool = False
        self._cli_turn_running: bool = False
        self._last_mcp_client: str = ""
        self._last_mcp_client_ts: float = 0.0
        self._stats: dict[str, int] = {
            "captures": 0,
            "uia_calls": 0,
            "uia_cache_hits": 0,
            "actions": 0,
            "commands": 0,
            "research_calls": 0,
        }

    def set_cli_turn_running(self, active: bool) -> None:
        self._cli_turn_running = bool(active)
        self._last_action_ts = time.monotonic() if active else 0.0

    def touch_activity(self) -> None:
        self._last_action_ts = time.monotonic()

    def is_external_mcp_working(self) -> bool:
        if self._active_conv_running:
            return True
        if self._cli_turn_running:
            return False
        snap = self.steering.snapshot()
        return snap["status"].get("state") == "working" and (time.monotonic() - self._last_action_ts) <= 20.0

    def is_recently_active(self, within_s: float = 45.0) -> bool:
        return self._cli_turn_running or self._active_conv_running or ((time.monotonic() - self._last_action_ts) <= within_s)

    def is_antigravity_connected(self) -> bool:
        with self._lock:
            return bool(self._agy_ls_address and self._agy_csrf_token)

    def register_antigravity_session(self, ls_address: str, csrf_token: str, project_id: str = "") -> bool:
        addr = str(ls_address or "").strip()
        tok = str(csrf_token or "").strip()
        if not addr or not tok:
            return False
        with self._lock:
            self._agy_ls_address = addr
            self._agy_csrf_token = tok
            if project_id:
                self._agy_project_id = str(project_id).strip()
        self._log("info", "Connected to Antigravity ConversationService (direct capsule launch ready)")
        return True

    def _pick_agy_model(self, prompt_text: str) -> str:
        pref = str(self.config.get("agent", "agy_model", default="auto")).strip().lower()
        if pref in ("flash", "flash_lite", "pro"):
            return pref
        # Smart auto routing: use fast/low-quota 'flash' by default; escalate to 'pro' only for deep coding/architecture
        low = prompt_text.lower()
        heavy_markers = (
            "refactor", "architect", "debug", "fix bug", "build app", "code review",
            "ابني تطبيق", "عدل الكود", "صلح الكود", "معمارية", "مقارنة شاملة",
        )
        if len(prompt_text) > 260 or any(m in low for m in heavy_markers):
            return "pro"
        return "flash"

    def start_antigravity_task(self, prompt_text: str) -> dict[str, Any]:
        clean = prompt_text.strip()
        if not clean:
            return {"ok": False, "error": "Empty prompt"}
        with self._lock:
            addr = self._agy_ls_address
            tok = self._agy_csrf_token
            proj = self._agy_project_id
        if not addr or not tok:
            return {"ok": False, "error": "Antigravity session not connected."}

        chosen_model = self._pick_agy_model(clean)
        self.steering.add_timeline("user", clean)
        self.steering.set_status("working", step="جاري البدء...", goal=clean[:55], source="antigravity")
        self._active_conv_running = True
        self._last_action_ts = time.monotonic()

        def _launch() -> None:
            try:
                body: dict[str, Any] = {
                    "title": f"Pilot: {clean[:42]}",
                    "tags": ["antigravity-pilot"],
                    "model": chosen_model,
                    "prompt": [{"text": _PILOT_CONVERSATION_PREFIX + clean}],
                }
                if proj:
                    body["projectId"] = proj
                req = urllib.request.Request(
                    f"http://{addr}/product.v1.ConversationService/CreateConversation",
                    data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                    method="POST",
                    headers={
                        "Content-Type": "application/json; charset=utf-8",
                        "Connect-Protocol-Version": "1",
                        "x-antigravity-csrf-token": tok,
                    },
                )
                with urllib.request.urlopen(req, timeout=15.0) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                conv = data.get("conversation") or {}
                conv_id = str(conv.get("id") or "")
                with self._lock:
                    self._active_conv_id = conv_id
                self._log("action", f"Started Antigravity conversation from capsule: {clean[:45]}")
                if conv_id:
                    self._watch_antigravity_conversation(conv_id, addr, tok)
                else:
                    self._active_conv_running = False
            except urllib.error.URLError as exc:
                with self._lock:
                    self._agy_ls_address = ""
                    self._agy_csrf_token = ""
                self._active_conv_running = False
                self._log("error", f"Failed to start Antigravity task (IDE disconnected): {exc}")
                self.steering.add_timeline("warn", f"تعذر الاتصال بـ Antigravity: {exc}")
                self.steering.set_status("idle", step="جاهز للأوامر", goal="", source="")
            except Exception as exc:
                self._active_conv_running = False
                self._log("error", f"Failed to start Antigravity task: {exc}")
                self.steering.add_timeline("warn", f"تعذر الاتصال بـ Antigravity: {exc}")
                self.steering.set_status("idle", step="جاهز للأوامر", goal="", source="")

        threading.Thread(target=_launch, name="PilotAgyLauncher", daemon=True).start()
        return {"ok": True}

    def _watch_antigravity_conversation(self, conv_id: str, addr: str, tok: str) -> None:
        deadline = time.monotonic() + 600.0
        saw_running = False
        while time.monotonic() < deadline:
            time.sleep(1.5)
            try:
                req = urllib.request.Request(
                    f"http://{addr}/product.v1.ConversationService/GetConversation",
                    data=json.dumps({"conversationId": conv_id}).encode("utf-8"),
                    method="POST",
                    headers={
                        "Content-Type": "application/json; charset=utf-8",
                        "Connect-Protocol-Version": "1",
                        "x-antigravity-csrf-token": tok,
                    },
                )
                with urllib.request.urlopen(req, timeout=8.0) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                state = str(((data.get("conversation") or data).get("state") or {}).get("runState") or "")
                if state == "RUN_STATE_RUNNING":
                    saw_running = True
                    self._last_action_ts = time.monotonic()
                elif saw_running or state in ("RUN_STATE_IDLE", "RUN_STATE_CANCELLING"):
                    break
            except Exception:
                break

        self._active_conv_running = False
        snap = self.steering.snapshot()
        cur_state = snap["status"].get("state", "idle")
        if cur_state not in ("done", "paused", "off"):
            self.steering.set_status("done", step="خلصت ✓", goal="", source="")
            self._schedule_idle_reset(delay_s=7.0)

    def _schedule_idle_reset(self, delay_s: float = 12.0) -> None:
        with self._lock:
            if self._idle_timer is not None:
                self._idle_timer.cancel()
            t = threading.Timer(delay_s, self._reset_idle_if_quiet, args=(delay_s,))
            t.daemon = True
            t.start()
            self._idle_timer = t

    def _reset_idle_if_quiet(self, expected_delay: float = 12.0) -> None:
        if self._active_conv_running or self._cli_turn_running:
            return
        if (time.monotonic() - self._last_action_ts) < max(2.0, expected_delay - 0.5):
            return
        if self.steering.is_paused() or self.steering.has_pending_question():
            return
        snap = self.steering.snapshot()
        if snap["status"].get("source") in ("standalone", "agy_cli"):
            return
        self.steering.set_status("idle", step="جاهز للأوامر", goal="", source="")

    @staticmethod
    def _get_foreground_info() -> dict[str, Any]:
        hwnd = int(ctypes.windll.user32.GetForegroundWindow() or 0)
        title = ""
        if hwnd:
            length = int(ctypes.windll.user32.GetWindowTextLengthW(hwnd) or 0)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value
        return {"hwnd": hwnd, "title": title}

    @staticmethod
    def _apply_zone(rect: tuple[int, int, int, int], zone: str) -> tuple[int, int, int, int]:
        x, y, w, h = rect
        z = zone.strip().lower()
        if z == "top":
            return (x, y, w, max(1, int(round(h * 0.30))))
        if z == "bottom":
            nh = max(1, int(round(h * 0.35)))
            return (x, y + h - nh, w, nh)
        if z == "left":
            return (x, y, max(1, int(round(w * 0.35))), h)
        if z == "right":
            nw = max(1, int(round(w * 0.35)))
            return (x + w - nw, y, nw, h)
        if z == "center":
            nw = max(1, int(round(w * 0.50)))
            nh = max(1, int(round(h * 0.50)))
            return (x + (w - nw) // 2, y + (h - nh) // 2, nw, nh)
        return rect

    def _log(self, level: str, msg: str) -> None:
        if self.on_log:
            try:
                self.on_log(level, msg)
            except Exception:
                pass

    def _set_activity(self, text: str) -> None:
        if self.on_activity:
            try:
                self.on_activity(text)
            except Exception:
                pass

    def _mirror_hud(self, step: str) -> None:
        if not self.steering.is_paused() and not self.steering.has_pending_question():
            self.steering.set_status("working", step=step, source="mcp")

    def _map_coords(self, x: float | int, y: float | int, coord_space: str) -> tuple[int, int]:
        space = (coord_space or "image").lower()
        if space == "image" and self._last_capture:
            cap = self._last_capture
            sx = cap["monitor_left"] + int(round(float(x) * cap["scale_x"]))
            sy = cap["monitor_top"] + int(round(float(y) * cap["scale_y"]))
            return sx, sy
        if space == "normalized":
            if self._last_capture:
                cap = self._last_capture
                sx = cap["monitor_left"] + int(round((float(x) / 1000.0) * cap["screen_width"]))
                sy = cap["monitor_top"] + int(round((float(y) / 1000.0) * cap["screen_height"]))
                return sx, sy
            bounds = get_virtual_screen_bounds()
            return (
                int(round((float(x) / 1000.0) * bounds["primary_width"])),
                int(round((float(y) / 1000.0) * bounds["primary_height"])),
            )
        return int(round(float(x))), int(round(float(y)))

    def _verify_expected_state(
        self,
        expected: dict[str, Any],
        pre_thumb: bytes | None,
        region_tuple: tuple[int, int, int, int] | None,
    ) -> tuple[bool, dict[str, Any]]:
        """Local zero-token verification of expected post-step state inside batch_actions."""
        timeout_ms = max(150, min(5000, int(expected.get("timeout_ms", 1200))))
        deadline = time.monotonic() + (timeout_ms / 1000.0)
        title_need = str(expected.get("title_contains", "")).strip().lower()
        uia_spec = expected.get("uia_exists")
        want_diff = bool(expected.get("screen_changed", False) or expected.get("region_changed"))
        diff_thresh = float(expected.get("diff_threshold", 0.015))

        last_info: dict[str, Any] = {}
        while True:
            self.engine._check_abort()
            checks_ok = True

            if title_need:
                fg = self._get_foreground_info()
                last_info["foreground_title"] = fg.get("title", "")
                if title_need not in fg.get("title", "").lower():
                    checks_ok = False

            if checks_ok and isinstance(uia_spec, dict):
                q = str(uia_spec.get("name") or uia_spec.get("query") or uia_spec.get("automation_id") or "")
                ui_res = inspect_ui(query=q, max_items=8, timeout_s=0.45)
                matched = ui_res.get("ok") and int(ui_res.get("count", 0)) > 0
                if matched and uia_spec.get("control_type"):
                    ct = str(uia_spec["control_type"]).strip().lower()
                    matched = any(str(el.get("type", "")).lower() == ct for el in ui_res.get("elements", []))
                last_info["uia_found"] = bool(matched)
                if not matched:
                    checks_ok = False

            if checks_ok and want_diff and pre_thumb is not None:
                cur_thumb = grab_thumb_bytes(region=region_tuple)
                mad = thumb_mad_diff(pre_thumb, cur_thumb)
                last_info["pixel_diff"] = round(mad, 4)
                if mad < diff_thresh:
                    checks_ok = False

            if checks_ok:
                return True, last_info
            if time.monotonic() >= deadline:
                return False, last_info
            time.sleep(0.07)

    def get_active_mcp_client(self, within_s: float = 90.0) -> str:
        if not self._last_mcp_client:
            return ""
        if self._cli_turn_running:
            return ""
        if (time.monotonic() - self._last_mcp_client_ts) <= within_s:
            return self._last_mcp_client
        return ""

    def handle_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        is_internal = bool(params.get("_internal_agent", False))
        mcp_client = str(params.get("_mcp_client") or "").strip()
        if mcp_client and mcp_client != "Antigravity CLI" and action not in _PASSIVE_ACTIONS:
            self._last_mcp_client = mcp_client
            self._last_mcp_client_ts = time.monotonic()
        if action not in _PASSIVE_ACTIONS and not is_internal:
            self._last_action_ts = time.monotonic()

        try:
            # Optional Risk Tier 2 confirmation via Pilot Capsule
            if (
                not is_internal
                and self.config.get("privacy", "enabled", default=True)
                and self.config.get("privacy", "confirm_tier2", default=False)
            ):
                tier, risk_desc = classify_risk(action, params)
                if tier >= 2:
                    ans = self.steering.ask_user(
                        f"تأكيد إجراء حساس (Tier 2): {risk_desc}",
                        options=["السماح", "إلغاء"],
                        timeout_s=60.0,
                    )
                    if not ans.get("ok") or str(ans.get("answer", "")).strip() not in ("السماح", "allow", "yes", "نعم"):
                        return {"ok": False, "error": f"Blocked Tier 2 action by user: {risk_desc}"}

            result = self._dispatch(action, params)
            if (
                action in _SCRUBBED_ACTIONS
                and self.config.get("privacy", "enabled", default=True)
                and self.config.get("privacy", "scrub_text", default=True)
            ):
                result = scrub_data(result)
            if not bool(params.get("_skip_trace", False)):
                self.skills.record_action(action, params, result)
        except UserTakeoverError as exc:
            self._log("warn", f"⏸ {exc}")
            self._set_activity("Paused (Human Takeover)")
            result = {"ok": False, "paused": True, "error": str(exc)}
        except ActionAbortedError as exc:
            self._log("warn", f"⛔ {exc}")
            self._set_activity("Stopped (F12)")
            result = {"ok": False, "error": str(exc)}
        except Exception as exc:
            self._log("error", f"❌ {action} failed: {exc}")
            self._set_activity("Idle")
            result = {"ok": False, "error": str(exc)}

        if action not in _PASSIVE_ACTIONS and not is_internal:
            self._schedule_idle_reset()
            msgs = self.steering.drain_user_messages()
            if msgs:
                result["live_user_steering"] = msgs

        return result

    def _dispatch(self, action: str, p: dict[str, Any]) -> dict[str, Any]:
        is_internal = bool(p.get("_internal_agent", False))
        if action in _UI_MUTATING_ACTIONS:
            invalidate_ui_cache()
            self._stats["actions"] += 1

        if action == "show_ui":
            if self.on_show_ui:
                self.on_show_ui()
            return {"ok": True}

        if action == "quit_app":
            if self.on_quit:
                threading.Timer(0.1, self.on_quit).start()
            return {"ok": True}

        if action == "register_antigravity_session":
            ok = self.register_antigravity_session(
                ls_address=str(p.get("ls_address", "")),
                csrf_token=str(p.get("csrf_token", "")),
                project_id=str(p.get("project_id", "")),
            )
            return {"ok": ok, "antigravity_connected": self.is_antigravity_connected()}

        if action == "status":
            cx, cy = get_cursor_pos()
            return {
                "ok": True,
                "mode": self.config.mode,
                "paused": self.engine.is_paused(),
                "antigravity_connected": self.is_antigravity_connected(),
                "extension": self.ext_bridge.status(),
                "skills": {
                    "count": len(self.skills.list_skills()),
                    "recent_trace_count": self.skills.recent_trace_count(),
                },
                "permissions": self.config.get("permissions"),
                "mouse": self.config.get("mouse"),
                "hud": self.steering.snapshot(),
                "app_memory": self.app_memory.summary_stats(),
                "user_memory": self.user_memory.summary_stats(),
                "app_allowlist": self.config.get("app_allowlist", default=[]),
                "cursor": {"x": cx, "y": cy},
                "foreground": self._get_foreground_info(),
                "stats": dict(self._stats),
                "monitors": get_monitors(),
                "last_capture": self._last_capture,
            }

        # ---- HUD & Steering Actions ----
        if action == "hud_update":
            state = str(p.get("state", "working")).strip().lower()
            step = str(p.get("step", "")).strip()
            goal = p.get("goal")
            message = str(p.get("message", "")).strip()
            if state not in ("idle", "working", "done", "paused", "asking"):
                state = "working"
            default_step = "خلصت ✓" if state == "done" else ("جاهز للأوامر" if state == "idle" else "جاري التنفيذ...")
            self.steering.set_status(
                state=state,
                step=step or default_step,
                goal="" if state in ("idle", "done") else (str(goal) if goal is not None else None),
                source="" if state in ("idle", "done") else "mcp",
            )
            if message:
                self.steering.add_timeline("agent", message)
            if state in ("done", "idle"):
                self._active_conv_running = False
                if not self._cli_turn_running:
                    self._last_action_ts = 0.0
            if state == "done":
                self._schedule_idle_reset(delay_s=7.0)
            return {"ok": True, "status": self.steering.snapshot()["status"]}

        if action == "hud_ask_user":
            question = str(p.get("question", "")).strip()
            options = [str(x) for x in (p.get("options") or [])]
            timeout_s = float(p.get("timeout_s", 180.0))
            self._set_activity("Waiting for user answer in HUD...")
            res = self.steering.ask_user(question=question, options=options, timeout_s=timeout_s)
            self._set_activity("Idle")
            return res

        if action == "hud_check_messages":
            return {
                "ok": True,
                "messages": self.steering.drain_user_messages(),
                "paused": self.steering.is_paused(),
                "status": self.steering.snapshot()["status"],
            }

        if action == "annotate_screen":
            if self.annotator is None:
                return {"ok": False, "error": "Screen annotation overlay is unavailable."}
            if not self.config.get("hud", "show_annotations", default=True):
                return {"ok": True, "skipped": "show_annotations is disabled"}
            space = str(p.get("coord_space", "screen"))
            sx, sy = self._map_coords(p.get("x", 0), p.get("y", 0), space)
            w = int(p.get("width", 0))
            h = int(p.get("height", 0))
            if space.lower() == "image" and self._last_capture and w > 0 and h > 0:
                w = int(round(w * self._last_capture["scale_x"]))
                h = int(round(h * self._last_capture["scale_y"]))
            label = str(p.get("label", ""))
            sticky = bool(p.get("sticky", False)) or bool(p.get("guide_steps")) or (self.steering.get_interaction_mode() == "guide")
            color = str(p.get("color", "#F5B446" if sticky else "#F5F5F7"))
            duration_ms = int(p.get("duration_ms", 25000 if sticky else 2200))
            hwnd = int(p.get("hwnd", 0))
            auto_advance = bool(p.get("auto_advance", sticky))
            guide_steps = p.get("guide_steps") if isinstance(p.get("guide_steps"), list) else None
            self.annotator.show_annotation(
                sx, sy, w, h,
                label=label,
                color=color,
                duration_ms=duration_ms,
                hwnd=hwnd,
                sticky=sticky,
                auto_advance=auto_advance,
                guide_steps=guide_steps,
            )
            self._log("action", f"Highlighted ({sx},{sy}) {label!r} sticky={sticky}")
            return {"ok": True, "x": sx, "y": sy, "width": w, "height": h, "label": label, "sticky": sticky}

        # ---- App Memory Actions ----
        if action == "find_app":
            query = str(p.get("query", ""))
            limit = int(p.get("limit", 5))
            return self.app_memory.find_app(query=query, limit=limit)

        if action == "remember_app":
            res = self.app_memory.remember_app(
                app=str(p.get("app", "")),
                notes=str(p.get("notes", "")),
                shortcuts=p.get("shortcuts") if isinstance(p.get("shortcuts"), dict) else None,
                cli_example=str(p.get("cli_example", "")),
                exe_path=str(p.get("exe_path", "")),
                alias=str(p.get("alias", "")),
                control_strategy=str(p.get("control_strategy", "")),
            )
            if res.get("ok"):
                self._log("info", f"Saved app memory: {p.get('app')}")
            return res

        if action == "find_account":
            return self.app_memory.find_account(
                query=str(p.get("query", "")),
                service=str(p.get("service", "")),
                limit=int(p.get("limit", 8)),
            )

        if action == "remember_account":
            res = self.app_memory.remember_account(
                project=str(p.get("project", "")),
                service=str(p.get("service", "")),
                account=str(p.get("account", "")),
                url=str(p.get("url", "")),
                notes=str(p.get("notes", "")),
            )
            if res.get("ok"):
                self._log("info", f"Saved account mapping: {p.get('service')} / {p.get('project')} -> {p.get('account')}")
            return res

        if action == "remember_user_fact":
            res = self.user_memory.remember_fact(
                fact=str(p.get("fact", "")),
                category=str(p.get("category", "general")),
                key=str(p.get("key", "")),
            )
            if res.get("ok"):
                self._log("info", f"Learned user fact [{res.get('category')}]: {str(res.get('fact', ''))[:60]}")
            return res

        if action == "get_user_memory":
            return self.user_memory.query_memory(query=str(p.get("query", "")))

        # ---- Skill Compilation & Surgical Self-Healing (0-Token Replay) ----
        if action == "save_skill":
            res = self.skills.save_skill(
                name=str(p.get("name", "")),
                steps=p.get("steps") if isinstance(p.get("steps"), list) else None,
                description=str(p.get("description", "")),
                skill_id=str(p.get("skill_id", "")),
                use_recent_trace=bool(p.get("use_recent_trace", False)),
                max_trace_steps=int(p.get("max_trace_steps", 12)),
            )
            if res.get("ok"):
                self._log("info", f"Compiled 0-token skill '{res.get('id')}' v{res.get('version')} ({res.get('step_count')} steps)")
            return res

        if action == "list_skills":
            items = self.skills.list_skills()
            return {"ok": True, "count": len(items), "skills": items, "recent_trace_count": self.skills.recent_trace_count()}

        if action == "run_skill":
            skill_id = str(p.get("skill_id", "")).strip()
            self._set_activity(f"Running 0-token skill: {skill_id}...")
            if not is_internal:
                self._mirror_hud(f"تشغيل Workflow: {skill_id}")
            res = self.skills.run_skill(
                skill_id=skill_id,
                args=p.get("args") if isinstance(p.get("args"), dict) else {},
                execute_fn=self.handle_action,
                verify_fn=self._verify_expected_state,
                grab_thumb_fn=grab_thumb_bytes,
                heal=bool(p.get("heal", True)),
            )
            self._log("action", f"Skill '{skill_id}' -> ok={res.get('ok')} healed={res.get('healed_any')}")
            self._set_activity("Idle")
            return res

        # ---- Deep Research & Browser CDP Actions ----
        if action == "youtube_deep_research":
            ok, reason = self.config.can_view_screen()
            if not ok:
                return {"ok": False, "error": reason}
            self._stats["research_calls"] += 1
            query = str(p.get("query", ""))
            self._set_activity(f"Deep YouTube research: {query[:28]}...")
            if not is_internal:
                self._mirror_hud(f"تحليل يوتيوب: {query[:32]}")
            res = youtube_deep_research(
                query=query,
                max_videos=int(p.get("max_videos", 5)),
                languages=p.get("languages"),
                include_comments=bool(p.get("include_comments", True)),
                max_comments=int(p.get("max_comments", 20)),
                must_cover=p.get("must_cover"),
                exclude_shorts=bool(p.get("exclude_shorts", True)),
                on_progress=(lambda msg: self._mirror_hud(msg)) if not is_internal else None,
            )
            self._log("action", f"🎬 YouTube research '{query}' -> {res.get('successful_count', 0)} videos analyzed")
            self._set_activity("Idle")
            return res

        if action == "youtube_inspect_video":
            ok, reason = self.config.can_view_screen()
            if not ok:
                return {"ok": False, "error": reason}
            self._stats["research_calls"] += 1
            url_or_id = str(p.get("url_or_id", ""))
            self._set_activity("Inspecting YouTube video...")
            if not is_internal:
                self._mirror_hud("قراءة نص الفيديو والتعليقات...")
            res = youtube_inspect_video(
                url_or_id=url_or_id,
                languages=p.get("languages"),
                max_comments=int(p.get("max_comments", 35)),
                transcript_max_chars=int(p.get("transcript_max_chars", 14000)),
                transcript_query=str(p.get("transcript_query", "")),
            )
            self._log("action", f"🎬 Inspected YouTube video: {res.get('title', url_or_id)[:45]}")
            self._set_activity("Idle")
            return res

        if action == "discover_site_api":
            ok, reason = self.config.can_view_screen()
            if not ok:
                return {"ok": False, "error": reason}
            self._stats["research_calls"] += 1
            url = str(p.get("url", ""))
            self._set_activity(f"Discovering APIs: {url[:32]}...")
            if not is_internal:
                self._mirror_hud(f"اكتشاف APIs: {url[:30]}")
            res = discover_site_api(
                url=url,
                goal=str(p.get("goal", "")),
                max_probes=int(p.get("max_probes", 12)),
                on_progress=(lambda msg: self._mirror_hud(msg)) if not is_internal else None,
            )
            self._log("action", f"🌐 API discovery on {url}: {len(res.get('openapi_specs', []))} specs, {len(res.get('js_discovered_paths', []))} JS routes")
            self._set_activity("Idle")
            return res

        if action == "web_fetch_smart":
            ok, reason = self.config.can_view_screen()
            if not ok:
                return {"ok": False, "error": reason}
            self._stats["research_calls"] += 1
            url = str(p.get("url", ""))
            res = web_fetch_smart(
                url=url,
                extract_links=bool(p.get("extract_links", True)),
                extract_code=bool(p.get("extract_code", True)),
                max_chars=int(p.get("max_chars", 15000)),
            )
            self._log("action", f"🌐 Smart fetch {url} ({res.get('status', '?')})")
            return res

        if action == "browser_dom_action":
            act = str(p.get("action", "")).strip().lower()
            if act in ("list_tabs", "get_content", "snapshot_dom", "get_network_apis"):
                ok, reason = self.config.can_view_screen()
            else:
                ok, reason = self.config.can_use_mouse()
            if not ok:
                return {"ok": False, "error": reason}
            self._stats["commands"] += 1

            # Priority 1: Live Manifest V3 Browser Extension (works directly on open Brave/Chrome/Edge tabs!)
            if self.ext_bridge.is_connected() and not bool(p.get("force_cdp", False)):
                self._set_activity(f"Browser Ext: {act}...")
                if not is_internal:
                    self._mirror_hud(f"متصفح مباشر: {act}")
                res = self.ext_bridge.call(act, p, timeout_s=float(p.get("timeout_s", 8.0)))
                self._log("action", f"Extension {act}: ok={res.get('ok')}")
                self._set_activity("Idle")
                return res

            # Priority 2: Fallback to CDP if extension is not connected
            cdp_act = "get_content" if act == "snapshot_dom" else act
            self._set_activity(f"Browser CDP: {cdp_act}...")
            if not is_internal:
                self._mirror_hud(f"أمر متصفح: {cdp_act}")
            res = browser_dom_action(
                action=cdp_act,
                url=str(p.get("url", "")),
                selector=str(p.get("selector", "")),
                text=str(p.get("text", "")),
                js=str(p.get("js", "")),
                press_enter=bool(p.get("press_enter", False)),
                browser=str(p.get("browser", "chrome")),
                port=int(p.get("port", 9222)),
                launch_if_needed=bool(p.get("launch_if_needed", True)),
            )
            self._log("action", f"CDP {cdp_act}: ok={res.get('ok')}")
            self._set_activity("Idle")
            return res

        # ---- Fast Command & UIA Actions ----
        if action == "uia_action":
            act = str(p.get("action", "invoke")).strip().lower()
            if act == "get_value":
                ok, reason = self.config.can_view_screen()
            elif act == "set_value":
                ok, reason = self.config.can_use_keyboard()
            else:
                ok, reason = self.config.can_use_mouse()
            if not ok:
                return {"ok": False, "error": reason}

            self._stats["commands"] += 1
            self._set_activity(f"UIA {act}...")
            res = uia_action(
                action=act,
                hwnd=int(p.get("hwnd", 0)),
                name=str(p.get("name", "")),
                automation_id=str(p.get("automation_id", "")),
                control_type=str(p.get("control_type", "")),
                text=str(p.get("text", "")),
                exact=bool(p.get("exact", False)),
                index=int(p.get("index", 0)),
                press_enter=bool(p.get("press_enter", False)),
                timeout_s=float(p.get("timeout_s", 3.0)),
            )
            if res.get("ok") and isinstance(res.get("matched"), dict):
                m = res["matched"]
                if self.annotator is not None and self.config.get("hud", "show_annotations", default=True):
                    r = m.get("rect")
                    if r and len(r) == 4:
                        self.annotator.show_annotation(
                            r[0], r[1], r[2] - r[0], r[3] - r[1],
                            label=m.get("name") or act,
                            duration_ms=1400,
                        )
                if res.get("method") == "fallback_needed":
                    cx, cy = int(m["center_x"]), int(m["center_y"])
                    dur = int(self.config.get("mouse", "move_duration_ms", default=140))
                    smooth = bool(self.config.get("mouse", "smooth_movement", default=True))
                    if act == "set_value":
                        self.engine.click(cx, cy, smooth=smooth, duration_ms=dur)
                        paste_res = paste_text_fast(
                            self.engine,
                            str(p.get("text", "")),
                            press_enter=bool(p.get("press_enter", False)),
                        )
                        res["method"] = "fallback_click_and_paste"
                        res["paste"] = paste_res
                    elif act != "get_value":
                        self.engine.click(cx, cy, smooth=smooth, duration_ms=dur)
                        res["method"] = "fallback_click"
                elif res.get("needs_enter"):
                    self.engine.hotkey(["enter"])

            self._log("action", f"🧩 UIA {act} '{p.get('name') or p.get('automation_id')}' ({res.get('method', res.get('error', ''))})")
            self._set_activity("Idle")
            return res

        if action == "window_action":
            act = str(p.get("action", "")).strip().lower()
            if act == "get_active_url":
                ok, reason = self.config.can_view_screen()
            else:
                ok, reason = self.config.can_use_mouse()
            if not ok:
                return {"ok": False, "error": reason}
            self._stats["commands"] += 1
            res = window_action(
                engine=self.engine,
                action=act,
                hwnd=int(p.get("hwnd", 0)),
                title=str(p.get("title", "")),
                x=int(p.get("x", 0)),
                y=int(p.get("y", 0)),
                width=int(p.get("width", 0)),
                height=int(p.get("height", 0)),
            )
            self._log("action", f"🪟 Window {act}: ok={res.get('ok')}")
            return res

        if action == "clipboard_action":
            act = str(p.get("action", "get")).strip().lower()
            if act == "get":
                ok, reason = self.config.can_view_screen()
                if not ok:
                    return {"ok": False, "error": reason}
                return {"ok": True, "text": clipboard_get()}
            ok, reason = self.config.can_use_keyboard()
            if not ok:
                return {"ok": False, "error": reason}
            self._stats["commands"] += 1
            text = str(p.get("text", ""))
            if act == "set":
                clipboard_set(text)
                self._log("action", f"📋 Clipboard set ({len(text)} chars)")
                return {"ok": True, "chars": len(text)}
            if act == "paste":
                res = paste_text_fast(
                    self.engine,
                    text=text,
                    press_enter=bool(p.get("press_enter", False)),
                    preserve_clipboard=bool(p.get("preserve_clipboard", True)),
                )
                self._log("action", f"📋 Fast pasted {len(text)} chars")
                return res
            return {"ok": False, "error": f"Unknown clipboard_action: {act}"}

        if action == "run_shell_command":
            ok, reason = self.config.can_run_commands()
            if not ok:
                return {"ok": False, "error": reason}
            self._stats["commands"] += 1
            cmd = str(p.get("command", ""))
            self._set_activity("Running command...")
            if not is_internal:
                self._mirror_hud(f"أمر نظام: {cmd[:28]}")
            res = run_shell_command(
                command=cmd,
                shell=str(p.get("shell", "powershell")),
                cwd=p.get("cwd"),
                timeout_s=float(p.get("timeout_s", 25.0)),
            )
            self._log("action", f"💻 Shell cmd exit={res.get('exit_code')} ({res.get('elapsed_ms', 0)}ms)")
            self._set_activity("Idle")
            return res

        # ---- Batch Action Executor (with Local Verify — 0 LLM tokens between verified steps!) ----
        if action == "batch_actions":
            steps = p.get("steps") or []
            if not isinstance(steps, list) or not steps:
                return {"ok": False, "error": "steps must be a non-empty list of {action, params, expected_state?}."}
            results: list[dict[str, Any]] = []
            for idx, st in enumerate(steps[:15]):
                if not isinstance(st, dict) or not st.get("action"):
                    results.append({"step": idx, "ok": False, "error": "Invalid step format"})
                    break
                sub_act = str(st["action"])
                if sub_act in ("batch_actions", "quit_app", "capture_screen"):
                    results.append({"step": idx, "action": sub_act, "ok": False, "error": f"{sub_act} not allowed in batch"})
                    break

                expected = st.get("expected_state") if isinstance(st.get("expected_state"), dict) else None
                pre_thumb: bytes | None = None
                ver_region: tuple[int, int, int, int] | None = None
                if expected and (expected.get("screen_changed") or expected.get("region_changed")):
                    rc = expected.get("region_changed")
                    if isinstance(rc, list) and len(rc) == 4:
                        ver_region = (int(rc[0]), int(rc[1]), int(rc[2]), int(rc[3]))
                    try:
                        pre_thumb = grab_thumb_bytes(region=ver_region)
                    except Exception:
                        pre_thumb = None

                sub_res = self._dispatch(sub_act, {**(st.get("params") or {}), "_internal_agent": True})
                step_out: dict[str, Any] = {
                    "step": idx,
                    "action": sub_act,
                    "ok": sub_res.get("ok", False),
                    **{k: v for k, v in sub_res.items() if k in ("error", "window", "url", "value", "method")},
                }
                if not sub_res.get("ok"):
                    results.append(step_out)
                    return {"ok": False, "completed": idx, "results": results}

                if expected:
                    v_ok, v_info = self._verify_expected_state(expected, pre_thumb, ver_region)
                    step_out["verified"] = v_ok
                    if v_info:
                        step_out["verify_info"] = v_info
                    if not v_ok:
                        step_out["ok"] = False
                        results.append(step_out)
                        return {"ok": False, "verify_failed": True, "completed": idx, "results": results}

                results.append(step_out)
            return {"ok": True, "completed": len(results), "results": results}

        # ---- Classic Screen, Window & Input Actions ----
        if action == "capture_screen":
            ok, reason = self.config.can_view_screen()
            if not ok:
                self._log("warn", f"Blocked capture_screen: {reason}")
                return {"ok": False, "error": reason}

            self._set_activity("Capturing screen...")
            mon_idx = int(p.get("monitor_index", self.config.get("screen", "monitor_index", default=1)))
            max_w = int(p.get("max_width", self.config.get("screen", "max_width", default=768)))
            quality = int(p.get("jpeg_quality", self.config.get("screen", "jpeg_quality", default=50)))
            draw_cursor = bool(p.get("draw_cursor", True))
            force = bool(p.get("force", False))
            region = p.get("region")
            zone = str(p.get("zone", "")).strip()
            region_tuple = tuple(region) if region and len(region) == 4 else None
            target_hwnd = int(p.get("hwnd", 0)) or int(ctypes.windll.user32.GetForegroundWindow() or 0)
            if region_tuple is None and (bool(p.get("window_only", False)) or bool(zone)):
                win_bounds, win_state = get_window_bounds(target_hwnd)
                if win_bounds is not None:
                    bounds = get_virtual_screen_bounds()
                    vx, vy = bounds["left"], bounds["top"]
                    vr, vb = vx + bounds["width"], vy + bounds["height"]
                    left, top = max(vx, win_bounds[0]), max(vy, win_bounds[1])
                    right, bottom = min(vr, win_bounds[2]), min(vb, win_bounds[3])
                    if right > left and bottom > top:
                        region_tuple = (left, top, right - left, bottom - top)
                        if zone:
                            region_tuple = self._apply_zone(region_tuple, zone)
                elif win_state == "minimized":
                    self._log("warn", f"window_only skipped: hwnd={target_hwnd} is minimized")

            mask_rects: list[tuple[int, int, int, int]] | None = None
            if (
                self.config.get("privacy", "enabled", default=True)
                and self.config.get("privacy", "mask_passwords_in_screenshots", default=True)
            ):
                try:
                    mask_rects = get_password_rects(target_hwnd, timeout_s=0.35)
                except Exception:
                    mask_rects = None

            res = capture_screen(
                monitor_index=mon_idx,
                region=region_tuple,
                max_width=max_w,
                jpeg_quality=quality,
                draw_cursor=draw_cursor,
                save_file=True,
                mask_rects=mask_rects,
            )
            self._stats["captures"] += 1
            cur_sig = (res.frame_hash, region_tuple)
            unchanged = (not force) and (self._last_frame_sig == cur_sig)
            with self._lock:
                self._last_capture = res.metadata()
                self._last_frame_sig = cur_sig

            if unchanged:
                self._log("info", "Skipped unchanged screenshot (0 image tokens)")
                self._set_activity("Idle")
                return {
                    "ok": True,
                    "unchanged": True,
                    "metadata": res.metadata(),
                    "note": "Screen is identical to the previous capture; pass force=True to resend image.",
                }

            self._log("info", f"Captured screen ({res.image_width}x{res.image_height} -> {res.screen_width}x{res.screen_height})")
            self._set_activity("Idle")
            return {
                "ok": True,
                "image_base64": res.base64_jpeg,
                "mime_type": "image/jpeg",
                "metadata": res.metadata(),
            }

        if action == "list_windows":
            ok, reason = self.config.can_view_screen()
            if not ok:
                self._log("warn", f"Blocked list_windows: {reason}")
                return {"ok": False, "error": reason}
            wins = [w.to_dict() for w in self.engine.list_windows()]
            self.app_memory.record_observed_windows(wins)
            self._log("info", f"🪟 Listed {len(wins)} open windows")
            return {"ok": True, "windows": wins}

        if action == "inspect_ui":
            ok, reason = self.config.can_view_screen()
            if not ok:
                self._log("warn", f"Blocked inspect_ui: {reason}")
                return {"ok": False, "error": reason}
            self._set_activity("Inspecting UI elements...")
            res = inspect_ui(
                hwnd=int(p.get("hwnd", 0)),
                query=str(p.get("query", "")),
                max_depth=int(p.get("max_depth", 6)),
                max_items=int(p.get("max_items", 60)),
                interactive_only=bool(p.get("interactive_only", True)),
                timeout_s=float(p.get("timeout_s", 2.5)),
            )
            if res.get("ok"):
                self._stats["uia_calls"] += 1
                if res.get("cached"):
                    self._stats["uia_cache_hits"] += 1
                self._log("info", f"🧩 UIA inspected {res.get('count', 0)} elements in '{res.get('window_title', '')}'")
            else:
                self._log("warn", f"UIA inspect failed: {res.get('error')}")
            self._set_activity("Idle")
            return res

        if action == "focus_window":
            ok, reason = self.config.can_use_mouse()
            if not ok:
                self._log("warn", f"Blocked focus_window: {reason}")
                return {"ok": False, "error": reason}
            self._set_activity("Focusing window...")
            win = self.engine.focus_window(title=p.get("title"), hwnd=p.get("hwnd"))
            self._log("action", f"🎯 Focused window: {win.title} ({win.process})")
            self._set_activity("Idle")
            return {"ok": True, "window": win.to_dict()}

        if action == "launch_app":
            target = str(p.get("app", "")).strip()
            ok, reason = self.config.can_launch_app(target)
            if not ok:
                self._log("warn", f"Blocked launch_app({target}): {reason}")
                return {"ok": False, "error": reason}
            if self.config.get("permissions", "require_confirm_launch", default=False) and self.on_confirm:
                approved = self.on_confirm(
                    "Confirm Launch App",
                    f"Antigravity wants to open:\n\n{target}\n\nAllow?",
                )
                if not approved:
                    self._log("warn", f"🚫 User denied launching: {target}")
                    return {"ok": False, "error": f"User denied launching '{target}'."}
            self._set_activity(f"Opening {target}...")
            if not is_internal:
                self._mirror_hud(f"فتح: {target[:28]}")
            res = self.engine.launch_app(target, args=p.get("args"))
            self._log("action", f"🚀 Launched app: {target} ({res['launched']})")
            self._set_activity("Idle")
            return {"ok": True, **res}

        if action == "move_mouse":
            ok, reason = self.config.can_use_mouse()
            if not ok:
                return {"ok": False, "error": reason}
            sx, sy = self._map_coords(p["x"], p["y"], p.get("coord_space", "image"))
            smooth = bool(p.get("smooth", self.config.get("mouse", "smooth_movement", default=True)))
            dur = int(p.get("duration_ms", self.config.get("mouse", "move_duration_ms", default=140)))
            self._set_activity(f"Moving mouse to ({sx}, {sy})")
            fx, fy = self.engine.move_mouse(sx, sy, smooth=smooth, duration_ms=dur)
            self._log("action", f"🖱 Moved mouse -> ({fx}, {fy})")
            self._set_activity("Idle")
            return {"ok": True, "x": fx, "y": fy}

        if action == "click":
            ok, reason = self.config.can_use_mouse()
            if not ok:
                return {"ok": False, "error": reason}
            x_val, y_val = p.get("x"), p.get("y")
            if x_val is not None and y_val is not None:
                sx, sy = self._map_coords(x_val, y_val, p.get("coord_space", "image"))
            else:
                sx, sy = None, None
            button = str(p.get("button", "left"))
            clicks = int(p.get("clicks", 1))
            smooth = bool(p.get("smooth", self.config.get("mouse", "smooth_movement", default=True)))
            dur = int(p.get("duration_ms", self.config.get("mouse", "move_duration_ms", default=140)))
            self._set_activity(f"Clicking ({sx}, {sy}) [{button}]")
            fx, fy = self.engine.click(sx, sy, button=button, clicks=clicks, smooth=smooth, duration_ms=dur)
            self._log("action", f"🖱 Click ({fx}, {fy}) [{button} x{clicks}]")
            self._set_activity("Idle")
            return {"ok": True, "x": fx, "y": fy, "button": button, "clicks": clicks, "foreground": self._get_foreground_info()}

        if action == "drag":
            ok, reason = self.config.can_use_mouse()
            if not ok:
                return {"ok": False, "error": reason}
            space = p.get("coord_space", "image")
            x1, y1 = self._map_coords(p["x1"], p["y1"], space)
            x2, y2 = self._map_coords(p["x2"], p["y2"], space)
            button = str(p.get("button", "left"))
            dur = int(p.get("duration_ms", self.config.get("mouse", "move_duration_ms", default=140)))
            self._set_activity(f"Dragging ({x1},{y1}) -> ({x2},{y2})")
            fx, fy = self.engine.drag(x1, y1, x2, y2, button=button, duration_ms=max(160, dur))
            self._log("action", f"🖱 Drag ({x1},{y1}) -> ({fx},{fy}) [{button}]")
            self._set_activity("Idle")
            return {"ok": True, "from": [x1, y1], "to": [fx, fy]}

        if action == "scroll":
            ok, reason = self.config.can_use_mouse()
            if not ok:
                return {"ok": False, "error": reason}
            x_val, y_val = p.get("x"), p.get("y")
            if x_val is not None and y_val is not None:
                sx, sy = self._map_coords(x_val, y_val, p.get("coord_space", "image"))
            else:
                sx, sy = None, None
            amount = int(p.get("amount", -3))
            horiz = bool(p.get("horizontal", False))
            dur = int(self.config.get("mouse", "move_duration_ms", default=140))
            self._set_activity(f"Scrolling ({amount})")
            fx, fy = self.engine.scroll(amount, x=sx, y=sy, horizontal=horiz, duration_ms=dur)
            self._log("action", f"🖱 Scroll {amount} at ({fx}, {fy})")
            self._set_activity("Idle")
            return {"ok": True, "x": fx, "y": fy, "amount": amount}

        if action == "type_text":
            ok, reason = self.config.can_use_keyboard()
            if not ok:
                return {"ok": False, "error": reason}
            text = str(p.get("text", ""))
            interval_ms = int(p.get("interval_ms", 8))
            press_enter = bool(p.get("press_enter", False))
            preview = text if len(text) <= 40 else text[:37] + "..."
            self._set_activity("Typing text...")
            n = self.engine.type_text(text, interval_ms=interval_ms, press_enter=press_enter)
            self._log("action", f"⌨ Typed {n} chars: {preview!r}" + (" + Enter" if press_enter else ""))
            self._set_activity("Idle")
            return {"ok": True, "chars_typed": n, "press_enter": press_enter, "foreground": self._get_foreground_info()}

        if action == "hotkey":
            ok, reason = self.config.can_use_keyboard()
            if not ok:
                return {"ok": False, "error": reason}
            keys = [str(k) for k in p.get("keys", [])]
            combo = "+".join(keys)
            if self.config.get("permissions", "require_confirm_hotkeys", default=False) and self.on_confirm:
                approved = self.on_confirm(
                    "Confirm Hotkey",
                    f"Antigravity wants to press hotkey:\n\n{combo}\n\nAllow?",
                )
                if not approved:
                    self._log("warn", f"🚫 User denied hotkey: {combo}")
                    return {"ok": False, "error": f"User denied hotkey '{combo}'."}
            self._set_activity(f"Pressing {combo}")
            norm = self.engine.hotkey(keys)
            self._log("action", f"⌨ Hotkey: {'+'.join(norm)}")
            self._set_activity("Idle")
            return {"ok": True, "keys": norm, "foreground": self._get_foreground_info()}

        if action == "wait":
            secs = max(0.05, min(10.0, float(p.get("seconds", 1.0))))
            self._set_activity(f"Waiting {secs:.1f}s...")
            end = time.perf_counter() + secs
            while time.perf_counter() < end:
                self.engine._check_abort()
                time.sleep(0.05)
            self._set_activity("Idle")
            return {"ok": True, "waited_seconds": secs}

        return {"ok": False, "error": f"Unknown action: {action}"}

    def start(self) -> int:
        bridge = self
        port = self.config.port

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _check_auth(self) -> bool:
                token = self.headers.get("X-Antigravity-Token", "")
                if token != bridge.config.auth_token:
                    self._send_json(401, {"ok": False, "error": "Unauthorized token"})
                    return False
                return True

            def do_GET(self) -> None:
                if self.path == "/health":
                    if not self._check_auth():
                        return
                    self._send_json(200, bridge.handle_action("status", {}))
                    return
                self._send_json(404, {"ok": False, "error": "Not found"})

            def do_POST(self) -> None:
                if self.path != "/action":
                    self._send_json(404, {"ok": False, "error": "Not found"})
                    return
                if not self._check_auth():
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(length) if length > 0 else b"{}"
                    data = json.loads(raw.decode("utf-8"))
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": f"Invalid JSON: {exc}"})
                    return

                action = str(data.get("action", ""))
                params = data.get("params") or {}
                result = bridge.handle_action(action, params)
                self._send_json(200, result)

        self._server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, name="DesktopBridgeHTTP", daemon=True)
        self._thread.start()
        try:
            self.ext_bridge.start()
        except Exception as exc:
            self._log("warn", f"Extension WS bridge failed on port {self.ext_bridge.port}: {exc}")
        return port

    def stop(self) -> None:
        with self._lock:
            if self._idle_timer is not None:
                self._idle_timer.cancel()
                self._idle_timer = None
        try:
            self.ext_bridge.stop()
        except Exception:
            pass
        if self._server:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
