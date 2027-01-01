from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
import urllib.request
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .config import BASE_DIR, ConfigManager
from .privacy import scrub_data

SKILLS_DIR = BASE_DIR / "skills_store"
_PARAM_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")
_SLUG_RE = re.compile(r"[^a-zA-Z0-9_\u0600-\u06FF-]+")

_RECORDABLE_ACTIONS = frozenset({
    "launch_app",
    "focus_window",
    "window_action",
    "uia_action",
    "browser_dom_action",
    "clipboard_action",
    "hotkey",
    "run_shell_command",
    "click",
    "type_text",
})


def _slugify(name: str) -> str:
    s = _SLUG_RE.sub("_", name.strip().lower()).strip("_")
    return s[:48] or f"skill_{int(time.time())}"


def _substitute_params(obj: Any, args: dict[str, Any]) -> Any:
    if isinstance(obj, str):
        def _rep(m: re.Match[str]) -> str:
            key = m.group(1)
            return str(args[key]) if key in args else m.group(0)
        return _PARAM_RE.sub(_rep, obj)
    if isinstance(obj, list):
        return [_substitute_params(v, args) for v in obj]
    if isinstance(obj, dict):
        return {k: _substitute_params(v, args) for k, v in obj.items()}
    return obj


def _extract_param_names(obj: Any, out: set[str]) -> None:
    if isinstance(obj, str):
        for m in _PARAM_RE.finditer(obj):
            out.add(m.group(1))
    elif isinstance(obj, list):
        for v in obj:
            _extract_param_names(v, out)
    elif isinstance(obj, dict):
        for v in obj.values():
            _extract_param_names(v, out)


class SkillsEngine:
    """
    Zero-Token Skill Compilation & Surgical Self-Healing Engine.
    - Compiles successful multi-step workflows into parameterized local JSON skills.
    - Replays skills in <1s with 0 LLM tokens using ordered fallback locators + Local Verify.
    - On step failure, performs Surgical Self-Healing: queries the fast LLM with ONLY the failed
      step's intent + compact UI/DOM snapshot, verifies the new locator, persists version+1,
      and resumes from the next step without restarting the workflow.
    """

    def __init__(self, config: ConfigManager, skills_dir: Path | None = None) -> None:
        self.config = config
        self.skills_dir = skills_dir or SKILLS_DIR
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._recent_trace: deque[dict[str, Any]] = deque(maxlen=30)

    def record_action(self, action: str, params: dict[str, Any], result: dict[str, Any]) -> None:
        """Record a successful atomic action so it can be compiled into a 0-token Skill."""
        if action not in _RECORDABLE_ACTIONS or not result.get("ok"):
            return
        clean_p = {k: v for k, v in params.items() if not str(k).startswith("_")}
        step: dict[str, Any] = {
            "intent": self._infer_intent(action, clean_p),
            "action": action,
            "params": copy.deepcopy(clean_p),
            "locators": self._extract_locators(action, clean_p, result),
            "verify": {},
        }
        with self._lock:
            self._recent_trace.append(step)

    def recent_trace_count(self) -> int:
        with self._lock:
            return len(self._recent_trace)

    def clear_trace(self) -> None:
        with self._lock:
            self._recent_trace.clear()

    @staticmethod
    def _infer_intent(action: str, p: dict[str, Any]) -> str:
        if action == "uia_action":
            target = p.get("name") or p.get("automation_id") or p.get("control_type") or "element"
            return f"UIA {p.get('action', 'invoke')} on {target}"
        if action == "browser_dom_action":
            target = p.get("selector") or p.get("url") or p.get("text") or f"#{p.get('element_id', '')}"
            return f"Browser {p.get('action', '')} on {target}"
        if action == "launch_app":
            return f"Launch {p.get('app', '')}"
        if action == "focus_window":
            return f"Focus {p.get('title', p.get('hwnd', ''))}"
        if action == "hotkey":
            return f"Hotkey {'+'.join(p.get('keys') or [])}"
        return f"{action}"

    @staticmethod
    def _extract_locators(action: str, p: dict[str, Any], res: dict[str, Any]) -> list[dict[str, Any]]:
        locs: list[dict[str, Any]] = []
        if action == "uia_action":
            matched = res.get("matched") or {}
            aid = p.get("automation_id") or matched.get("id")
            name = p.get("name") or matched.get("name")
            ctype = p.get("control_type") or matched.get("type")
            if aid:
                locs.append({"type": "uia_id", "automation_id": str(aid), "control_type": str(ctype or "")})
            if name:
                locs.append({"type": "uia_name_type", "name": str(name), "control_type": str(ctype or "")})
        elif action == "browser_dom_action":
            if p.get("selector"):
                locs.append({"type": "dom_selector", "selector": str(p["selector"])})
            if p.get("text"):
                locs.append({"type": "dom_text", "text": str(p["text"])})
        return locs

    def _skill_path(self, skill_id: str) -> Path:
        return self.skills_dir / f"{_slugify(skill_id)}.json"

    def save_skill(
        self,
        name: str,
        steps: list[dict[str, Any]] | None = None,
        description: str = "",
        skill_id: str = "",
        use_recent_trace: bool = False,
        max_trace_steps: int = 12,
    ) -> dict[str, Any]:
        """Compile and save a parameterized JSON skill locally."""
        if use_recent_trace or not steps:
            with self._lock:
                steps = list(self._recent_trace)[-max(1, int(max_trace_steps)):]
        if not steps:
            return {"ok": False, "error": "No steps provided or recorded in recent trace."}

        sid = _slugify(skill_id or name)
        path = self._skill_path(sid)
        prev_ver = 0
        if path.exists():
            try:
                prev_ver = int(json.loads(path.read_text(encoding="utf-8")).get("version", 0))
            except Exception:
                pass

        param_set: set[str] = set()
        _extract_param_names(steps, param_set)
        now_iso = datetime.now().isoformat(timespec="seconds")

        doc = {
            "id": sid,
            "name": name.strip() or sid,
            "description": description.strip(),
            "version": prev_ver + 1,
            "params": sorted(param_set),
            "created_at": now_iso,
            "updated_at": now_iso,
            "runs": 0,
            "heals": 0,
            "steps": steps,
        }
        with self._lock:
            path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "id": sid, "version": doc["version"], "step_count": len(steps), "params": doc["params"], "path": str(path)}

    def list_skills(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        with self._lock:
            for f in sorted(self.skills_dir.glob("*.json")):
                try:
                    d = json.loads(f.read_text(encoding="utf-8"))
                    out.append({
                        "id": d.get("id", f.stem),
                        "name": d.get("name", f.stem),
                        "description": d.get("description", ""),
                        "version": d.get("version", 1),
                        "params": d.get("params", []),
                        "step_count": len(d.get("steps") or []),
                        "runs": d.get("runs", 0),
                        "heals": d.get("heals", 0),
                    })
                except Exception:
                    continue
        return out

    def load_skill(self, skill_id: str) -> dict[str, Any] | None:
        path = self._skill_path(skill_id)
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None

    def _persist_skill(self, doc: dict[str, Any]) -> None:
        doc["updated_at"] = datetime.now().isoformat(timespec="seconds")
        path = self._skill_path(str(doc["id"]))
        with self._lock:
            path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")

    def _apply_locator(self, action: str, base_params: dict[str, Any], loc: dict[str, Any]) -> dict[str, Any]:
        p = copy.deepcopy(base_params)
        ltype = str(loc.get("type", "")).lower()
        if action == "uia_action":
            p.pop("automation_id", None)
            p.pop("name", None)
            if ltype == "uia_id":
                p["automation_id"] = str(loc.get("automation_id") or loc.get("value") or "")
                if loc.get("control_type"):
                    p["control_type"] = str(loc["control_type"])
            elif ltype == "uia_name_type":
                p["name"] = str(loc.get("name") or loc.get("value") or "")
                if loc.get("control_type"):
                    p["control_type"] = str(loc["control_type"])
        elif action == "browser_dom_action":
            if ltype == "dom_selector":
                p["selector"] = str(loc.get("selector") or loc.get("value") or "")
                p.pop("element_id", None)
            elif ltype == "dom_text":
                p["text"] = str(loc.get("text") or loc.get("value") or "")
                p.pop("selector", None)
        return p

    def _surgical_heal_step(
        self,
        step: dict[str, Any],
        action: str,
        execute_fn: Callable[[str, dict[str, Any]], dict[str, Any]],
    ) -> dict[str, Any] | None:
        """
        Query the fast LLM with ONLY the failed step's intent + compact UI/DOM snapshot
        to synthesize a single replacement locator. Returns the new locator dict or None.
        """
        provider = str(self.config.get("agent", "provider", default="gemini")).strip().lower()
        api_key = str(self.config.get("agent", "api_key", default="")).strip()
        if not api_key:
            env_map = {"gemini": "GEMINI_API_KEY", "openai": "OPENAI_API_KEY", "openrouter": "OPENROUTER_API_KEY"}
            api_key = os.environ.get(env_map.get(provider, "GEMINI_API_KEY"), "").strip()
        if not api_key:
            return None

        # Gather compact context ONLY for this single step
        if action == "browser_dom_action":
            snap = execute_fn("browser_dom_action", {"action": "snapshot_dom", "max_items": 50})
            ctx = str(snap.get("compact_dom") or json.dumps(snap, ensure_ascii=False))[:4500]
            schema_hint = '{"type":"dom_selector","selector":"CSS_SELECTOR"} or {"type":"dom_text","text":"VISIBLE_TEXT"}'
        else:
            snap = execute_fn("inspect_ui", {"max_items": 35, "interactive_only": True})
            ctx = json.dumps(scrub_data(snap), ensure_ascii=False)[:4500]
            schema_hint = '{"type":"uia_id","automation_id":"ID","control_type":"Button"} or {"type":"uia_name_type","name":"NAME","control_type":"Button"}'

        prompt = (
            "You are performing Surgical Self-Healing for ONE failed desktop automation step.\n"
            f"Step intent: {step.get('intent', '')}\n"
            f"Action: {action}\n"
            f"Old locators that failed: {json.dumps(step.get('locators') or [], ensure_ascii=False)}\n"
            f"Current compact UI/DOM:\n{ctx}\n\n"
            f"Return ONLY a valid JSON object for the single best replacement locator matching: {schema_hint}"
        )

        fast_model = str(self.config.get("agent", "fast_model", default="gemini-2.5-flash")).strip() or "gemini-2.5-flash"
        base_url = str(self.config.get("agent", "base_url", default="")).strip()

        try:
            if provider == "gemini":
                root = (base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
                url = f"{root}/models/{fast_model}:generateContent?key={api_key}"
                payload = {
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
                }
                req = urllib.request.Request(
                    url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST"
                )
                with urllib.request.urlopen(req, timeout=20.0) as r:
                    data = json.loads(r.read().decode("utf-8", errors="replace"))
                txt = data["candidates"][0]["content"]["parts"][0]["text"]
            else:
                default_base = "https://openrouter.ai/api/v1" if provider == "openrouter" else "https://api.openai.com/v1"
                url = f"{(base_url or default_base).rstrip('/')}/chat/completions"
                use_model = fast_model if provider != "openai" or not fast_model.startswith("gemini") else "gpt-4o-mini"
                payload = {
                    "model": use_model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.0,
                    "response_format": {"type": "json_object"},
                }
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=20.0) as r:
                    data = json.loads(r.read().decode("utf-8", errors="replace"))
                txt = data["choices"][0]["message"]["content"]

            loc = json.loads(txt.strip())
            if isinstance(loc, dict) and loc.get("type"):
                return loc
        except Exception:
            return None
        return None

    def run_skill(
        self,
        skill_id: str,
        args: dict[str, Any] | None = None,
        execute_fn: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
        verify_fn: Callable[[dict[str, Any], bytes | None], tuple[bool, dict[str, Any]]] | None = None,
        grab_thumb_fn: Callable[[], bytes | None] | None = None,
        heal: bool = True,
        heal_fn: Callable[[dict[str, Any], str], dict[str, Any] | None] | None = None,
    ) -> dict[str, Any]:
        """Replay a compiled skill at 0 tokens, with automatic Surgical Self-Healing on step failure."""
        doc = self.load_skill(skill_id)
        if doc is None:
            return {"ok": False, "error": f"Skill '{skill_id}' not found."}
        if execute_fn is None:
            return {"ok": False, "error": "execute_fn is required to run a skill."}

        params_map = args or {}
        steps = doc.get("steps") or []
        results: list[dict[str, Any]] = []
        healed_any = False
        t_start = time.perf_counter()

        for idx, raw_step in enumerate(steps):
            step = _substitute_params(raw_step, params_map)
            action = str(step.get("action") or "")
            base_params = dict(step.get("params") or {})
            locators = list(step.get("locators") or [])
            verify_spec = step.get("verify") or {}

            before_thumb = grab_thumb_fn() if (verify_spec and grab_thumb_fn and (verify_spec.get("screen_changed") or verify_spec.get("region_changed"))) else None

            # Try ordered fallback locators (0 tokens!)
            step_res: dict[str, Any] = {"ok": False, "error": "No locator succeeded"}
            attempts: list[dict[str, Any]] = [self._apply_locator(action, base_params, loc) for loc in locators] if locators else [base_params]

            for attempt_params in attempts:
                step_res = execute_fn(action, {**attempt_params, "_internal_agent": True, "_skip_trace": True})
                if step_res.get("ok"):
                    break

            # Surgical Self-Healing if all locators failed for this step
            healed_this = False
            if not step_res.get("ok") and heal:
                new_loc = heal_fn(step, action) if heal_fn else self._surgical_heal_step(step, action, execute_fn)
                if new_loc:
                    healed_params = self._apply_locator(action, base_params, new_loc)
                    healed_res = execute_fn(action, {**healed_params, "_internal_agent": True, "_skip_trace": True})
                    if healed_res.get("ok"):
                        step_res = healed_res
                        healed_this = True
                        healed_any = True
                        # Persist healed locator to front of this step's locators & bump version!
                        orig_locs = list(doc["steps"][idx].get("locators") or [])
                        doc["steps"][idx]["locators"] = [new_loc] + orig_locs[:4]
                        doc["heals"] = int(doc.get("heals", 0)) + 1

            # Local Verify (0 tokens)
            verified = True
            if step_res.get("ok") and verify_spec and verify_fn:
                verified, _vinfo = verify_fn(verify_spec, before_thumb)
                if not verified:
                    step_res = {"ok": False, "verify_failed": True, "error": "Local verify failed after skill step."}

            results.append({"step": idx, "action": action, "ok": bool(step_res.get("ok")), "healed": healed_this, "verified": verified})
            if not step_res.get("ok"):
                return {
                    "ok": False,
                    "skill_id": doc["id"],
                    "failed_step": idx,
                    "completed": idx,
                    "healed_any": healed_any,
                    "results": results,
                    "error": step_res.get("error", "Skill step failed"),
                }

        doc["runs"] = int(doc.get("runs", 0)) + 1
        if healed_any:
            doc["version"] = int(doc.get("version", 1)) + 1
        self._persist_skill(doc)

        return {
            "ok": True,
            "skill_id": doc["id"],
            "version": doc["version"],
            "completed": len(steps),
            "tokens_used": 0 if not healed_any else "surgical_heal_only",
            "healed_any": healed_any,
            "elapsed_ms": int((time.perf_counter() - t_start) * 1000),
            "results": results,
        }
