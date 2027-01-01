from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from typing import TYPE_CHECKING, Any

from .config import ConfigManager
from .privacy import scrub_data
from .steering import SteeringBroker

if TYPE_CHECKING:
    from .bridge import DesktopBridge

SYSTEM_PROMPT = (
    "You are Antigravity Pilot — an ultra-fast, deeply thorough autonomous Windows desktop & research agent.\n"
    "CORE RULES:\n"
    "1) COMMAND-FIRST CONTROL: Never click blindly with the mouse when a direct command/API works faster:\n"
    "   - Open/discover apps via `find_app` + `launch_app` + `remember_app`.\n"
    "   - Control windows via `window_action` (`maximize`, `snap_left`, `snap_right`, `get_active_url`).\n"
    "   - Control native/Electron widgets via `uia_action` (`invoke`, `set_value`, `toggle`, `select`, `get_value`).\n"
    "   - Enter text instantaneously via `clipboard_action(action='paste')`.\n"
    "   - Run PowerShell commands silently via `run_shell_command`.\n"
    "   - Drive Chrome/Edge DOM directly via `browser_dom_action` (`open`, `get_content`, `click`, `fill`, `get_network_apis`).\n"
    "2) ANTI-SHALLOW-COMPLETION (MANDATORY):\n"
    "   - For YouTube review/tutorial tasks: NEVER stop at a search results page! Call `youtube_deep_research` to inspect "
    "multiple candidate videos in parallel (video transcript/captions, audience top comments, view/like ratio, chapters, "
    "sponsor disclosures, and keyword timestamps). Read the transcript previews and comments carefully, verify which video "
    "best fits the user's exact request, open the winning video for the user if helpful, and explain WHY using real evidence.\n"
    "   - For website/API discovery tasks: NEVER stop on a homepage! Call `discover_site_api` (and `browser_dom_action` if it is a JS SPA) "
    "to find OpenAPI/Swagger specs, docs pages, endpoints, auth headers, and JS bundle routes.\n"
    "3) ZERO BRUTE-FORCE MULTI-ACCOUNT & TAB SPAM (CRITICAL):\n"
    "   - NEVER open multiple tabs or try u/0, u/1, u/2... across all emails to guess which account has a project (e.g. Google Search Console, Gmail, Analytics, Vercel, GitHub)!\n"
    "   - ALWAYS call `find_account` FIRST. If unknown, ask ONCE via `hud_ask_user` ('أي إيميل/حساب عليه المشروع ده؟'), then save it permanently with `remember_account`.\n"
    "   - Reuse the active browser tab (`navigate`) instead of opening extra tabs.\n"
    "4) LIVE COLLABORATION: Obey any `[LIVE USER STEERING]` message injected mid-task immediately. Call `hud_ask_user` if a user preference "
    "is genuinely ambiguous. Use `annotate_screen` when highlighting something visually for the user.\n"
    "5) CONCISE CAPSULE REPLIES: Keep your final reply short, direct, and easy to scan in a small floating window "
    "(2–4 crisp lines in Egyptian Arabic if asked in Arabic, including the verified link if relevant)."
)

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "youtube_deep_research",
        "description": "Search YouTube AND deeply inspect top videos in parallel: extracts video transcripts, top audience comments, views/likes, chapters, and sponsor flags.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "YouTube search query"},
                "max_videos": {"type": "integer", "description": "Number of candidate videos to inspect (1-8, default 4)"},
                "must_cover": {"type": "array", "items": {"type": "string"}, "description": "Optional keywords to locate exact timestamps for"},
                "max_comments": {"type": "integer", "description": "Top comments per video (default 15)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "youtube_inspect_video",
        "description": "Inspect one specific YouTube video URL/ID deeply: full transcript, top comments, chapters, and timestamp matches.",
        "parameters": {
            "type": "object",
            "properties": {
                "url_or_id": {"type": "string"},
                "transcript_query": {"type": "string", "description": "Optional keyword to jump to in transcript"},
                "max_comments": {"type": "integer"},
            },
            "required": ["url_or_id"],
        },
    },
    {
        "name": "discover_site_api",
        "description": "Deeply inspect a website to discover OpenAPI/Swagger specs, developer docs, API subdomains, and frontend JS bundle endpoints.",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "goal": {"type": "string"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "web_fetch_smart",
        "description": "Fetch any web page or JSON endpoint cleanly without a browser; extracts readable content, code blocks, and API/docs links.",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "browser_dom_action",
        "description": "Control Chrome/Edge directly via CDP DOM commands: open, navigate, get_content, click, fill, get_network_apis, eval_js, list_tabs.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "list_tabs|open|navigate|get_content|click|fill|get_network_apis|eval_js"},
                "url": {"type": "string"},
                "selector": {"type": "string"},
                "text": {"type": "string"},
                "js": {"type": "string"},
                "press_enter": {"type": "boolean"},
                "browser": {"type": "string", "description": "chrome or edge"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "find_app",
        "description": "Search AppMemory for installed Windows apps, executable paths, URI schemes, shortcuts, and learned usage notes.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "remember_app",
        "description": "Save a learned app workflow note, shortcut, or CLI example into persistent AppMemory.",
        "parameters": {
            "type": "object",
            "properties": {
                "app": {"type": "string"},
                "notes": {"type": "string"},
                "cli_example": {"type": "string"},
            },
            "required": ["app"],
        },
    },
    {
        "name": "find_account",
        "description": "Look up saved project -> service -> email/account/URL mappings BEFORE opening multi-account services (Search Console, Gmail, Vercel, etc.).",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "service": {"type": "string"},
            },
        },
    },
    {
        "name": "remember_account",
        "description": "Persist which email/account/URL owns a project on a service (non-secret routing only) so you never guess or open multiple tabs again.",
        "parameters": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "service": {"type": "string"},
                "account": {"type": "string"},
                "url": {"type": "string"},
                "notes": {"type": "string"},
            },
            "required": ["project", "service", "account"],
        },
    },
    {
        "name": "remember_user_fact",
        "description": "Save a durable learned fact about the user's work, study, favorite apps, channels, or workflow preferences.",
        "parameters": {
            "type": "object",
            "properties": {
                "fact": {"type": "string"},
                "category": {"type": "string"},
                "key": {"type": "string"},
            },
            "required": ["fact"],
        },
    },
    {
        "name": "get_user_memory",
        "description": "Retrieve learned facts, preferences, and recurring habits about the user.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
        },
    },
    {
        "name": "launch_app",
        "description": "Launch a Windows application or URL/URI (e.g. 'chrome', 'notepad', 'ms-settings:wifi', or full path) with optional CLI args.",
        "parameters": {
            "type": "object",
            "properties": {
                "app": {"type": "string"},
                "args": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["app"],
        },
    },
    {
        "name": "list_windows",
        "description": "List all visible desktop windows with hwnd, title, process, and dimensions.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "focus_window",
        "description": "Bring an open window to foreground by title or hwnd.",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "hwnd": {"type": "integer"},
            },
        },
    },
    {
        "name": "window_action",
        "description": "Execute direct window command: maximize, minimize, restore, close, snap_left, snap_right, get_active_url.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string"},
                "title": {"type": "string"},
                "hwnd": {"type": "integer"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "inspect_ui",
        "description": "Inspect interactive UI Automation elements of the foreground or target window with exact coordinates.",
        "parameters": {
            "type": "object",
            "properties": {
                "hwnd": {"type": "integer"},
                "query": {"type": "string"},
            },
        },
    },
    {
        "name": "uia_action",
        "description": "Run a direct UI Automation command (invoke, click, set_value, get_value, toggle, select, focus) by element name/id.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string"},
                "name": {"type": "string"},
                "automation_id": {"type": "string"},
                "control_type": {"type": "string"},
                "text": {"type": "string"},
                "press_enter": {"type": "boolean"},
                "hwnd": {"type": "integer"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "clipboard_action",
        "description": "Read, write, or instantly paste Unicode text via clipboard (get | set | paste).",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "get|set|paste"},
                "text": {"type": "string"},
                "press_enter": {"type": "boolean"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "run_shell_command",
        "description": "Run a hidden PowerShell or CMD command cleanly without flashing a terminal window.",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "shell": {"type": "string", "description": "powershell or cmd"},
            },
            "required": ["command"],
        },
    },
    {
        "name": "capture_screen",
        "description": "Capture the desktop screen (or window_only=True) to visually inspect UI when commands/UIA are insufficient.",
        "parameters": {
            "type": "object",
            "properties": {
                "window_only": {"type": "boolean"},
                "zone": {"type": "string"},
            },
        },
    },
    {
        "name": "click",
        "description": "Click at (x, y). Prefer uia_action or browser_dom_action first.",
        "parameters": {
            "type": "object",
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
                "button": {"type": "string"},
                "clicks": {"type": "integer"},
                "coord_space": {"type": "string", "description": "image or screen"},
            },
        },
    },
    {
        "name": "hotkey",
        "description": "Press a keyboard shortcut like ['ctrl', 'l'] or ['enter'].",
        "parameters": {
            "type": "object",
            "properties": {"keys": {"type": "array", "items": {"type": "string"}}},
            "required": ["keys"],
        },
    },
    {
        "name": "annotate_screen",
        "description": "Highlight an area or point on the user's screen with a glowing label.",
        "parameters": {
            "type": "object",
            "properties": {
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "width": {"type": "integer"},
                "height": {"type": "integer"},
                "label": {"type": "string"},
                "coord_space": {"type": "string"},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "hud_ask_user",
        "description": "Ask the user a question inside the Top-Right Pilot Capsule with optional clickable choices and wait for their reply.",
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string"},
                "options": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["question"],
        },
    },
    {
        "name": "wait",
        "description": "Wait briefly in seconds (0.1 to 10).",
        "parameters": {
            "type": "object",
            "properties": {"seconds": {"type": "number"}},
        },
    },
]


class StandaloneAgentRunner:
    """Optional built-in LLM execution engine so tasks can run directly from the Top-Right Pilot Capsule."""

    def __init__(
        self,
        config: ConfigManager,
        steering: SteeringBroker,
        bridge: DesktopBridge,
    ) -> None:
        self.config = config
        self.steering = steering
        self.bridge = bridge
        self._lock = threading.Lock()
        self._running = False
        self._cancel_event = threading.Event()

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def _resolve_auth(self) -> tuple[str, str, str, str]:
        provider = str(self.config.get("agent", "provider", default="gemini")).strip().lower()
        model = str(self.config.get("agent", "model", default="gemini-2.5-flash")).strip()
        api_key = str(self.config.get("agent", "api_key", default="")).strip()
        base_url = str(self.config.get("agent", "base_url", default="")).strip()

        if provider == "local":
            if not base_url:
                base_url = "http://127.0.0.1:11434/v1"
            if not model or model.startswith("gemini"):
                model = "qwen2.5:7b"
            return provider, model, (api_key or "local"), base_url

        if not api_key:
            env_map = {
                "gemini": "GEMINI_API_KEY",
                "openai": "OPENAI_API_KEY",
                "openrouter": "OPENROUTER_API_KEY",
            }
            api_key = os.environ.get(env_map.get(provider, "GEMINI_API_KEY"), "").strip()

        if not model:
            model = {
                "gemini": "gemini-2.5-flash",
                "openai": "gpt-4o-mini",
                "openrouter": "google/gemini-2.5-flash",
            }.get(provider, "gemini-2.5-flash")

        return provider, model, api_key, base_url

    def is_configured(self) -> bool:
        provider, model, key, base_url = self._resolve_auth()
        if provider == "local":
            return bool(base_url and model)
        return bool(key)

    def stop(self) -> None:
        self._cancel_event.set()

    def start_task(self, goal: str) -> bool:
        clean = goal.strip()
        if not clean:
            return False
        with self._lock:
            if self._running:
                self.steering.push_user_message(clean)
                return True
            self._running = True
            self._cancel_event.clear()

        self.steering.add_timeline("user", clean)
        self.steering.set_status("working", step="جاري التفكير والتخطيط...", goal=clean, source="standalone")
        threading.Thread(target=self._run_worker, args=(clean,), name="PilotStandaloneAI", daemon=True).start()
        return True

    def _wait_if_paused(self) -> bool:
        while self.steering.is_paused() or self.bridge.engine.is_paused():
            if self._cancel_event.is_set() or self.bridge.engine._stop_event.is_set():
                return False
            time.sleep(0.25)
        return not (self._cancel_event.is_set() or self.bridge.engine._stop_event.is_set())

    def _execute_tool(self, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        self.steering.set_status("working", step=f"تنفيذ {name}...", source="standalone")
        res = self.bridge.handle_action(name, {**args, "_internal_agent": True})
        img_b64: str | None = None
        if name == "capture_screen" and res.get("ok") and res.get("image_base64"):
            img_b64 = str(res["image_base64"])
            compact = {"ok": True, "metadata": res.get("metadata", {})}
            return compact, img_b64
        # Keep response compact & scrubbed for external LLM context
        if self.config.get("privacy", "enabled", default=True) and self.config.get("privacy", "scrub_text", default=True):
            res = scrub_data(res)
        text_dump = json.dumps(res, ensure_ascii=False, separators=(",", ":"))
        if len(text_dump) > 18000:
            res = {"ok": res.get("ok", True), "truncated": True, "summary": text_dump[:18000]}
        return res, img_b64

    def _run_worker(self, goal: str) -> None:
        provider, model, api_key, base_url = self._resolve_auth()
        max_steps = max(4, min(40, int(self.config.get("agent", "max_steps", default=24))))

        try:
            if provider != "local" and not api_key:
                self.steering.add_timeline("warn", "مفيش API Key متسجل. افتح ⚙ وأضف Key أو اختار وضع (أوفلاين) لـ Ollama / LM Studio.")
                return

            if provider == "gemini":
                final_text = self._loop_gemini(goal, model, api_key, base_url, max_steps)
            else:
                final_text = self._loop_openai_compat(goal, provider, model, api_key, base_url, max_steps)

            if final_text:
                self.steering.add_timeline("agent", final_text)
            if hasattr(self.bridge, "user_memory"):
                try:
                    self.bridge.user_memory.record_task(goal)
                except Exception:
                    pass
        except Exception as exc:
            self.steering.add_timeline("warn", f"تعذر إكمال المهمة: {exc}")
        finally:
            with self._lock:
                self._running = False
            if not self.steering.is_paused():
                self.steering.set_status("done", step="خلصت ✓", goal="", source="")
                self.bridge._schedule_idle_reset(delay_s=7.0)

    def _post_json(self, url: str, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json; charset=utf-8", **headers},
        )
        try:
            with urllib.request.urlopen(req, timeout=60.0) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc

    def _loop_gemini(self, goal: str, model: str, api_key: str, base_url: str, max_steps: int) -> str:
        root_url = (base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        fast_model = str(self.config.get("agent", "fast_model", default="gemini-2.5-flash")).strip() or model

        mem_ctx = ""
        if hasattr(self.bridge, "user_memory"):
            try:
                skills_list = self.bridge.skills.list_skills() if hasattr(self.bridge, "skills") else []
                mem_ctx = self.bridge.user_memory.build_context_block(goal, skills_summary=skills_list)
            except Exception:
                mem_ctx = ""
        effective_system = (mem_ctx + SYSTEM_PROMPT) if mem_ctx else SYSTEM_PROMPT

        contents: list[dict[str, Any]] = [{"role": "user", "parts": [{"text": goal}]}]
        tools = [{"functionDeclarations": TOOL_SPECS}]
        had_error = False

        for step_idx in range(max_steps):
            if not self._wait_if_paused():
                return "تم إيقاف المهمة."

            extra_msgs = self.steering.drain_user_messages()
            if extra_msgs:
                joined = "\n".join(f"- {m}" for m in extra_msgs)
                contents.append(
                    {"role": "user", "parts": [{"text": f"[LIVE USER STEERING FROM HUD — OBEY IMMEDIATELY]:\n{joined}"}]}
                )

            # Prune older screenshots (keep only latest to cut standalone vision tokens by 70%+)
            img_indices = [
                (ci, pi)
                for ci, c in enumerate(contents)
                for pi, part in enumerate(c.get("parts") or [])
                if "inlineData" in part
            ]
            for ci, pi in img_indices[:-1]:
                contents[ci]["parts"][pi] = {"text": "[older screenshot pruned to save quota]"}

            # Dual-Model Routing: Planner model on step 0 or error recovery; Fast model on routine follow-up steps
            step_model = model if (step_idx == 0 or had_error) else fast_model
            endpoint = f"{root_url}/models/{step_model}:generateContent?key={api_key}"

            self.steering.set_status("working", step=f"تفكير AI (خطوة {step_idx + 1})...", source="standalone")
            data = self._post_json(
                endpoint,
                {
                    "systemInstruction": {"parts": [{"text": effective_system}]},
                    "contents": contents,
                    "tools": tools,
                    "generationConfig": {"temperature": 0.2},
                },
                headers={},
            )

            cands = data.get("candidates") or []
            if not cands:
                return "لم يرجع الموديل أي استجابة."
            model_content = cands[0].get("content") or {"role": "model", "parts": []}
            contents.append(model_content)

            parts = model_content.get("parts") or []
            fn_calls = [p["functionCall"] for p in parts if "functionCall" in p]
            if not fn_calls:
                texts = [str(p.get("text") or "") for p in parts if "text" in p]
                return "\n".join(t for t in texts if t).strip()

            response_parts: list[dict[str, Any]] = []
            had_error = False
            for fc in fn_calls:
                if not self._wait_if_paused():
                    return "تم إيقاف المهمة."
                fname = str(fc.get("name") or "")
                fargs = fc.get("args") or {}
                res, img_b64 = self._execute_tool(fname, fargs)
                if not res.get("ok", True):
                    had_error = True
                response_parts.append({"functionResponse": {"name": fname, "response": {"result": res}}})
                if img_b64:
                    response_parts.append({"inlineData": {"mimeType": "image/jpeg", "data": img_b64}})

            contents.append({"role": "user", "parts": response_parts})

        return "وصلت للحد الأقصى للخطوات. يمكنك استكمال التوجيه من النافذة."

    def _loop_openai_compat(
        self,
        goal: str,
        provider: str,
        model: str,
        api_key: str,
        base_url: str,
        max_steps: int,
    ) -> str:
        default_base = (
            "http://127.0.0.1:11434/v1"
            if provider == "local"
            else ("https://openrouter.ai/api/v1" if provider == "openrouter" else "https://api.openai.com/v1")
        )
        endpoint = f"{(base_url or default_base).rstrip('/')}/chat/completions"
        headers: dict[str, str] = {}
        if api_key and not (provider == "local" and api_key == "local"):
            headers["Authorization"] = f"Bearer {api_key}"
        fast_model = str(self.config.get("agent", "fast_model", default="")).strip()
        if provider in ("openai", "local") and (not fast_model or fast_model.startswith("gemini")):
            fast_model = model
        elif provider == "openrouter" and fast_model and "/" not in fast_model:
            fast_model = f"google/{fast_model}"
        fast_model = fast_model or model

        mem_ctx = ""
        if hasattr(self.bridge, "user_memory"):
            try:
                skills_list = self.bridge.skills.list_skills() if hasattr(self.bridge, "skills") else []
                mem_ctx = self.bridge.user_memory.build_context_block(goal, skills_summary=skills_list)
            except Exception:
                mem_ctx = ""
        effective_system = (mem_ctx + SYSTEM_PROMPT) if mem_ctx else SYSTEM_PROMPT

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": effective_system},
            {"role": "user", "content": goal},
        ]
        tools = [{"type": "function", "function": spec} for spec in TOOL_SPECS]
        had_error = False

        for step_idx in range(max_steps):
            if not self._wait_if_paused():
                return "تم إيقاف المهمة."

            extra_msgs = self.steering.drain_user_messages()
            if extra_msgs:
                joined = "\n".join(f"- {m}" for m in extra_msgs)
                messages.append({"role": "user", "content": f"[LIVE USER STEERING FROM HUD]:\n{joined}"})

            # Prune older vision image messages (keep only latest screenshot)
            img_msg_idxs = [
                i for i, m in enumerate(messages)
                if isinstance(m.get("content"), list)
                and any(isinstance(p, dict) and p.get("type") == "image_url" for p in m["content"])
            ]
            for i in img_msg_idxs[:-1]:
                messages[i] = {"role": "user", "content": "[older screenshot pruned to save quota]"}

            # Dual-Model Routing: planner model on step 0 or after errors, fast model on routine steps
            active_model = model if (step_idx == 0 or had_error) else fast_model
            had_error = False

            self.steering.set_status("working", step=f"تفكير AI (خطوة {step_idx + 1})...", source="standalone")
            data = self._post_json(
                endpoint,
                {"model": active_model, "messages": messages, "tools": tools, "temperature": 0.2},
                headers=headers,
            )

            choices = data.get("choices") or []
            if not choices:
                return "لم يرجع الموديل أي استجابة."
            msg = choices[0].get("message") or {}
            messages.append(msg)

            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                return str(msg.get("content") or "").strip()

            pending_imgs: list[str] = []
            for tc in tool_calls:
                if not self._wait_if_paused():
                    return "تم إيقاف المهمة."
                fn = tc.get("function") or {}
                fname = str(fn.get("name") or "")
                try:
                    fargs = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    fargs = {}
                res, img_b64 = self._execute_tool(fname, fargs)
                if not res.get("ok", True):
                    had_error = True
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.get("id", ""),
                        "content": json.dumps(res, ensure_ascii=False),
                    }
                )
                if img_b64:
                    pending_imgs.append(img_b64)

            if pending_imgs:
                content_parts: list[dict[str, Any]] = [{"type": "text", "text": "Current screenshot:"}]
                for b64 in pending_imgs:
                    content_parts.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
                messages.append({"role": "user", "content": content_parts})

        return "وصلت للحد الأقصى للخطوات. يمكنك استكمال التوجيه من النافذة."


def probe_local_llm_servers() -> dict[str, Any]:
    """Probe common offline local LLM servers (Ollama, LM Studio, llama.cpp, Jan) on localhost."""
    candidates = [
        ("Ollama", "http://127.0.0.1:11434/v1"),
        ("LM Studio", "http://127.0.0.1:1234/v1"),
        ("llama.cpp / LocalAI", "http://127.0.0.1:8080/v1"),
        ("Jan", "http://127.0.0.1:1337/v1"),
    ]
    for name, base_url in candidates:
        try:
            req = urllib.request.Request(f"{base_url}/models", method="GET")
            with urllib.request.urlopen(req, timeout=1.2) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            models: list[str] = []
            for item in data.get("data") or []:
                mid = str(item.get("id") or "").strip()
                if mid:
                    models.append(mid)
            return {"ok": True, "server": name, "base_url": base_url, "models": models}
        except Exception:
            continue
    return {"ok": False, "error": "لم يتم العثور على سيرفر أوفلاين شغال (شغّل Ollama أو LM Studio أولاً)."}
