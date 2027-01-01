from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from .config import BASE_DIR, ConfigManager
from .steering import SteeringBroker

if TYPE_CHECKING:
    from .bridge import DesktopBridge

_IDLE_TIMEOUT_S = 900.0  # 15 minutes idle auto-shutdown

_FIRST_TURN_PREFIX = (
    "[تم إرسال هذا الطلب مباشرة من كبسولة Antigravity Pilot للتحكم الحقيقي في شاشة وجهاز المستخدم]\n"
    "التزم بالتالي بدقة:\n"
    "1) ابدأ فوراً باستدعاء hud_update(state='working', goal='...', step='...') من antigravity-desktop وحدّث الخطوات أثناء الشغل.\n"
    "2) للتحكم الحقيقي في شاشة المستخدم ومتصفحه وتطبيقاته، استخدم دائماً أدوات MCP الخاصة بـ `antigravity-desktop`:\n"
    "   - لفتح أي رابط أو فيديو يوتيوب في تاب جديد بمتصفح المستخدم الحقيقي فوراً: استخدم `launch_app(app='https://...')` أو `browser_dom_action`.\n"
    "   - للتحكم في الشاشة والنوافذ والضغط والكتابة: استخدم `list_windows`, `focus_window`, `window_action`, `inspect_ui`, `uia_action`, `capture_screen`, `click`, `type_text`, `hotkey`, `clipboard_action`, `run_shell_command`.\n"
    "   - لبحث ومراجعات يوتيوب: استخدم `youtube_deep_research` ثم افتح الفيديو الفائز فعلياً بـ `launch_app(app='<video_url>')`.\n"
    "   - ممنوع استخدام `browser_subagent` لفتح صفحات للمستخدم (لأنه مخفي عن شاشته) وممنوع تماماً تقول 'تم الفتح' أو 'تم التنفيذ' إلا بعد ما الأداة ترجع `ok: true` فعلاً.\n"
    "3) قاعدة الحسابات المتعددة: راجع `find_account` الأول؛ لو الحساب غير معروف اسأل المستخدم مرة واحدة عبر `hud_ask_user` ثم احفظه بـ `remember_account`.\n"
    "4) التعلّم المستمر والذكاء: لو لاحظت معلومة دائمة عن طبيعة شغل أو دراسة أو تفضيلات المستخدم (تخصصه، متصفحه، قنواته المفضلة، أسلوب شغله) احفظها تلقائياً بـ `remember_user_fact`. ولو لاحظت إن التاسك متكرر ونجح، استخدم `run_skill` لو محفوظ أو احفظه كـ Workflow سريع بـ `save_skill`.\n"
    "5) عند الانتهاء، استدعِ `hud_update(state='done', step='خلصت ✓', message='<رد مختصر وواضح بالعربي في 2 إلى 4 سطور مع الرابط إن وجد>')`.\n\n"
    "طلب المستخدم:\n"
)

_FOLLOWUP_TURN_PREFIX = (
    "[أمر متابعة من كبسولة Antigravity Pilot — نفّذ فعلياً على شاشة المستخدم باستخدام أدوات `antigravity-desktop` "
    "(مثل `launch_app`, `uia_action`, `click`, `capture_screen`, `browser_dom_action`) ولا تدّعي التنفيذ بدون `ok: true`، "
    "وحدّث الكبسولة بـ `hud_update` وردّ باختصار]:\n"
)

_TOOL_STEP_LABELS: dict[str, str] = {
    "youtube_deep_research": "تحليل فيديوهات يوتيوب...",
    "youtube_inspect_video": "فحص الفيديو والتعليقات...",
    "discover_site_api": "اكتشاف APIs الموقع...",
    "web_fetch_smart": "قراءة محتوى الصفحة...",
    "browser_dom_action": "التحكم في المتصفح...",
    "launch_app": "تشغيل التطبيق...",
    "find_app": "البحث في ذاكرة التطبيقات...",
    "find_account": "التحقق من الحساب المحفوظ...",
    "uia_action": "التعامل مع عناصر النافذة...",
    "inspect_ui": "قراءة عناصر النافذة...",
    "window_action": "تنظيم النوافذ...",
    "focus_window": "تنظيم النوافذ...",
    "list_windows": "فحص النوافذ المفتوحة...",
    "run_shell_command": "تنفيذ أمر في الخلفية...",
    "clipboard_action": "كتابة ولصق سريع...",
    "capture_screen": "فحص الشاشة...",
    "click": "النقر على الهدف...",
    "type_text": "كتابة النص...",
    "hotkey": "تنفيذ اختصار لوحة المفاتيح...",
    "batch_actions": "تنفيذ سلسلة خطوات...",
    "run_skill": "تشغيل Workflow محفوظ...",
    "search_web": "بحث على الويب...",
    "read_url_content": "قراءة رابط ويب...",
}


def find_agy_binary() -> Path | None:
    """Locate the official Antigravity CLI (`agy.exe`) binary on Windows."""
    candidates: list[Path] = []
    for name in ("agy", "agy.exe"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))

    candidates.append(Path.home() / ".gemini" / "bin" / "agy.exe")

    user_prof = os.environ.get("USERPROFILE", "").strip()
    if user_prof:
        candidates.append(Path(user_prof) / ".gemini" / "bin" / "agy.exe")

    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        candidates.append(Path(local_app) / "Programs" / "Antigravity" / "agy.exe")

    for cand in candidates:
        try:
            if cand.is_file():
                return cand.resolve()
        except OSError:
            continue
    return None


def _ensure_settings_file() -> Path:
    """Create/update session-scoped CLI permissions JSON without BOM or touching user settings."""
    path = Path(tempfile.gettempdir()) / "antigravity_pilot_cli_settings.json"
    payload = json.dumps(
        {
            "permissions": {
                "allow": [
                    "mcp(antigravity-desktop/*)",
                    "read_file(*)",
                    "read_url(*)",
                    "execute_url(*)",
                ]
            }
        },
        ensure_ascii=False,
        indent=2,
    )
    try:
        if path.exists() and path.read_text(encoding="utf-8") == payload:
            return path
    except OSError:
        pass
    path.write_text(payload, encoding="utf-8")
    return path


def _kill_proc_tree(pid: int) -> None:
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5.0,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except Exception:
        pass


class AgyCliRunner:
    """Warm persistent headless `agy.exe` runner so Pilot runs on Antigravity even when IDE is closed."""

    def __init__(
        self,
        config: ConfigManager,
        steering: SteeringBroker,
        bridge: DesktopBridge,
        on_log: Callable[[str, str], None] | None = None,
    ) -> None:
        self.config = config
        self.steering = steering
        self.bridge = bridge
        self.on_log = on_log

        self._run_lock = threading.Lock()
        self._proc_lock = threading.RLock()
        self._running = False
        self._warming = False
        self._cancel_event = threading.Event()

        self._proc: subprocess.Popen[str] | None = None
        self._event_queue: queue.Queue[dict[str, Any]] | None = None
        self._stderr_lines: deque[str] = deque(maxlen=30)
        self._turn_count = 0
        self._active_model: str = ""
        self._idle_timer: threading.Timer | None = None

    def _log(self, level: str, msg: str) -> None:
        if self.on_log:
            try:
                self.on_log(level, msg)
            except Exception:
                pass

    def is_available(self) -> bool:
        return find_agy_binary() is not None

    @property
    def is_running(self) -> bool:
        with self._run_lock:
            return self._running

    def _resolve_cli_model(self, force_default: bool = False) -> str:
        if force_default:
            return ""
        pref = str(self.config.get("agent", "agy_model", default="auto")).strip().lower()
        return {
            "flash": "gemini-helium-medium",
            "auto": "gemini-helium-high",
            "pro": "",
        }.get(pref, "gemini-helium-high")

    def get_active_model_label(self) -> str:
        if self._active_model:
            return self._active_model
        return self._resolve_cli_model() or "Account Default"

    def _cancel_idle_timer(self) -> None:
        with self._proc_lock:
            if self._idle_timer is not None:
                self._idle_timer.cancel()
                self._idle_timer = None

    def _arm_idle_timer(self) -> None:
        with self._proc_lock:
            if self._idle_timer is not None:
                self._idle_timer.cancel()
            t = threading.Timer(_IDLE_TIMEOUT_S, self._on_idle_timeout)
            t.daemon = True
            t.start()
            self._idle_timer = t

    def _on_idle_timeout(self) -> None:
        if self.is_running:
            return
        self._log("info", "Closing idle headless Antigravity CLI session (15m idle)")
        self._close_proc_graceful()

    def _close_proc_graceful(self) -> None:
        with self._proc_lock:
            proc = self._proc
            self._proc = None
            self._event_queue = None
            self._turn_count = 0
        if proc is None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=3.0)
        except Exception:
            if proc.poll() is None:
                _kill_proc_tree(proc.pid)

    def _stderr_drainer(self, proc: subprocess.Popen[str], buf: deque[str]) -> None:
        try:
            if proc.stderr is None:
                return
            for line in proc.stderr:
                clean = line.strip()
                if clean:
                    buf.append(clean)
        except Exception:
            pass

    def _stdout_reader(self, proc: subprocess.Popen[str], ev_q: queue.Queue[dict[str, Any]]) -> None:
        try:
            if proc.stdout is None:
                return
            for line in proc.stdout:
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                    if isinstance(obj, dict):
                        ev_q.put(obj)
                except Exception:
                    pass
        except Exception:
            pass
        finally:
            ev_q.put({"event": "_eof"})

    def _ensure_proc(
        self,
        force_default_model: bool = False,
    ) -> tuple[subprocess.Popen[str], queue.Queue[dict[str, Any]], deque[str], bool]:
        with self._proc_lock:
            if self._proc is not None and self._proc.poll() is None and self._event_queue is not None:
                return self._proc, self._event_queue, self._stderr_lines, (self._turn_count == 0)

            exe = find_agy_binary()
            if exe is None:
                raise RuntimeError("لم يتم العثور على agy.exe على الجهاز.")

            settings_path = _ensure_settings_file()
            model_slug = self._resolve_cli_model(force_default=force_default_model)

            cmd = [
                str(exe),
                "--input-format",
                "stream-json",
                "--output-format",
                "stream-json",
                "--settings",
                str(settings_path),
            ]
            if self.config.mode == "full_control":
                cmd.append("--dangerously-skip-permissions")
            if model_slug:
                cmd.extend(["--model", model_slug])

            strip_keys = {
                "ANTIGRAVITY_AGENT",
                "ANTIGRAVITY_CONVERSATION_ID",
                "ANTIGRAVITY_CREDENTIAL_SCOPE",
                "ANTIGRAVITY_CSRF_TOKEN",
                "ANTIGRAVITY_LS_ADDRESS",
                "ANTIGRAVITY_PROJECT_ID",
                "ANTIGRAVITY_ROOT_CONVERSATION_ID",
                "ANTIGRAVITY_SOURCE_METADATA",
                "ANTIGRAVITY_TRAJECTORY_ID",
                "ANTIGRAVITY_VSCODE_HOST",
            }
            env = {
                **{k: v for k, v in os.environ.items() if k not in strip_keys},
                "PYTHONUTF8": "1",
                "PILOT_HEADLESS_AGY": "1",
            }
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(BASE_DIR),
                env=env,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )

            ev_q: queue.Queue[dict[str, Any]] = queue.Queue()
            stderr_buf: deque[str] = deque(maxlen=30)

            threading.Thread(
                target=self._stderr_drainer,
                args=(proc, stderr_buf),
                name="PilotAgyStderr",
                daemon=True,
            ).start()
            threading.Thread(
                target=self._stdout_reader,
                args=(proc, ev_q),
                name="PilotAgyStdout",
                daemon=True,
            ).start()

            self._proc = proc
            self._event_queue = ev_q
            self._stderr_lines = stderr_buf
            self._turn_count = 0
            self._log("info", f"Warm headless Antigravity CLI ready (model={model_slug or 'default'})")
            return proc, ev_q, stderr_buf, True

    def ensure_warm_async(self) -> None:
        if not self.is_available() or self.config.mode == "off":
            return
        with self._proc_lock:
            if (self._proc is not None and self._proc.poll() is None) or self._warming:
                return
            self._warming = True

        def _warm() -> None:
            try:
                if self.config.mode != "off":
                    self._ensure_proc()
                    if not self.is_running:
                        self._arm_idle_timer()
            except Exception as exc:
                self._log("warn", f"Pre-warm Antigravity CLI failed: {exc}")
            finally:
                with self._proc_lock:
                    self._warming = False

        threading.Thread(target=_warm, name="PilotAgyPrewarm", daemon=True).start()

    def on_model_pref_changed(self) -> None:
        self._active_model = ""
        if self.is_running:
            return
        threading.Thread(target=self._close_proc_graceful, name="PilotAgyModelReset", daemon=True).start()

    def start_task(self, goal: str, images: list[str] | None = None) -> bool:
        clean = goal.strip()
        imgs = [str(p).strip() for p in (images or []) if str(p).strip()]
        if not clean and not imgs:
            return False
        if not clean:
            clean = "افحص الصورة المرفقة وساعدني فيها."

        if imgs:
            img_lines = "\n".join(
                f"[صورة مرفقة من المستخدم — افتحها وافحصها فوراً بأداة read_file]: {p}"
                for p in imgs
            )
            prompt_payload = f"{clean}\n\n{img_lines}"
            timeline_text = f"{clean}\n[مرفق {len(imgs)} صورة]"
        else:
            prompt_payload = clean
            timeline_text = clean

        with self._run_lock:
            if self._running:
                self.steering.push_user_message(prompt_payload)
                return True
            self._running = True
            self._cancel_event.clear()

        self.steering.drain_user_messages()
        self.steering.add_timeline("user", timeline_text)
        self.bridge.set_cli_turn_running(True)
        self.steering.set_status("working", step="جاري التفكير عبر Antigravity...", goal=clean[:55], source="agy_cli")
        threading.Thread(target=self._run_turn_loop, args=(prompt_payload,), name="PilotAgyCli", daemon=True).start()
        return True

    def _run_turn_loop(self, initial_goal: str) -> None:
        self._cancel_idle_timer()
        current_prompt = initial_goal
        try:
            while current_prompt and not self._cancel_event.is_set():
                ok_followup = self._execute_single_turn(current_prompt)
                if not ok_followup or self._cancel_event.is_set():
                    break
                extra = self.steering.drain_user_messages()
                if extra:
                    current_prompt = "\n".join(extra)
                    self.steering.set_status("working", step="متابعة التوجيه الجديد...", source="agy_cli")
                else:
                    break
        except Exception as exc:
            self._log("error", f"Antigravity CLI runner failed: {exc}")
            self.steering.add_timeline("warn", f"تعذر إكمال المهمة عبر Antigravity: {exc}")
        finally:
            self.bridge.set_cli_turn_running(False)
            with self._run_lock:
                self._running = False
            with self._proc_lock:
                proc_alive = self._proc is not None and self._proc.poll() is None
            if not self._cancel_event.is_set() and proc_alive:
                self._arm_idle_timer()
            if (
                not self._cancel_event.is_set()
                and self.config.mode != "off"
                and not self.steering.is_paused()
                and not self.steering.has_pending_question()
            ):
                self.steering.set_status("done", step="خلصت ✓", goal="", source="")
                self.bridge._schedule_idle_reset(delay_s=7.0)

    def _execute_single_turn(self, user_text: str) -> bool:
        retried_default_model = False
        force_default_model = False

        while not self._cancel_event.is_set():
            proc, ev_q, stderr_lines, is_first_turn = self._ensure_proc(force_default_model=force_default_model)
            if proc.stdin is None:
                self._close_proc_graceful()
                return False

            # Drain any leftover events before submitting a new turn
            while True:
                try:
                    ev_q.get_nowait()
                except queue.Empty:
                    break

            prefix = _FIRST_TURN_PREFIX if is_first_turn else _FOLLOWUP_TURN_PREFIX
            mem_block = ""
            if is_first_turn and hasattr(self.bridge, "user_memory"):
                try:
                    skills_list = self.bridge.skills.list_skills() if hasattr(self.bridge, "skills") else []
                    mem_block = self.bridge.user_memory.build_context_block(user_text, skills_summary=skills_list)
                except Exception:
                    mem_block = ""
            full_prompt = mem_block + prefix + user_text

            snap = self.steering.snapshot()
            pre_agent_id = max(
                (int(item["id"]) for item in snap["timeline"] if item.get("role") == "agent"),
                default=0,
            )

            try:
                payload = json.dumps({"event": "user", "message": {"content": full_prompt}}, ensure_ascii=False) + "\n"
                proc.stdin.write(payload)
                proc.stdin.flush()
                with self._proc_lock:
                    self._turn_count += 1
            except OSError as exc:
                self._close_proc_graceful()
                if not retried_default_model:
                    retried_default_model = True
                    continue
                self.steering.add_timeline("warn", f"تعذر الإرسال إلى Antigravity CLI: {exc}")
                return False

            retry_turn = False
            accumulated_text: list[str] = []
            used_tools: list[str] = []
            last_event_ts = time.monotonic()
            while not self._cancel_event.is_set():
                try:
                    ev = ev_q.get(timeout=0.3)
                    last_event_ts = time.monotonic()
                except queue.Empty:
                    if proc.poll() is not None and ev_q.empty():
                        ev = {"event": "_eof"}
                    elif (time.monotonic() - last_event_ts) > 150.0:
                        self._log("error", "agy CLI turn timed out after 150s without events")
                        self._close_proc_graceful()
                        self.steering.add_timeline("warn", "انتهى وقت انتظار الرد من Antigravity. جرّب إرسال الأمر مرة أخرى.")
                        return False
                    else:
                        continue

                ev_type = ev.get("event")
                if ev_type == "init":
                    init_info = ev.get("init") or {}
                    m = str(init_info.get("model") or "").strip()
                    if m:
                        self._active_model = m
                elif ev_type == "step_update":
                    self.bridge.touch_activity()
                    su = ev.get("step_update") or {}
                    if su.get("step_type") == "agent_response" and su.get("text_delta"):
                        accumulated_text.append(str(su.get("text_delta")))
                    if su.get("step_type") == "tool" and su.get("state") == "ACTIVE":
                        raw_tool = str(su.get("tool_name") or "")
                        tinfo = su.get("tool_info") or {}
                        params = tinfo.get("parameters") or {}
                        if raw_tool == "call_mcp_tool" and isinstance(params, dict) and params.get("ToolName"):
                            effective_tool = str(params["ToolName"])
                        else:
                            effective_tool = raw_tool

                        if effective_tool != "hud_update":
                            if effective_tool and effective_tool not in used_tools:
                                used_tools.append(effective_tool)
                            arabic_step = _TOOL_STEP_LABELS.get(
                                effective_tool,
                                f"تنفيذ {effective_tool}..." if effective_tool else "جاري التنفيذ...",
                            )
                            if not self.steering.is_paused() and not self.steering.has_pending_question():
                                self.steering.set_status("working", step=arabic_step, source="agy_cli")

                elif ev_type == "result":
                    res = ev.get("result") or {}
                    status = str(res.get("status") or "").upper()
                    response = str(res.get("response") or "").strip() or "".join(accumulated_text).strip()
                    err = str(res.get("error") or "").strip()

                    if status == "ERROR":
                        low_err = err.lower()
                        if "model" in low_err and not retried_default_model:
                            retried_default_model = True
                            force_default_model = True
                            self._log("warn", f"Model rejected by agy CLI ({err[:120]}), retrying with default model")
                            self._close_proc_graceful()
                            retry_turn = True
                            break

                        if any(k in low_err for k in ("auth", "login", "sign in", "credential", "unauthenticated")):
                            self.steering.add_timeline(
                                "warn",
                                "انتهت جلسة Antigravity CLI. شغّل agy login مرة واحدة لتجديد الدخول.",
                            )
                        else:
                            self.steering.add_timeline(
                                "warn",
                                f"تعذر إكمال المهمة عبر Antigravity: {err or 'خطأ غير معروف'}",
                            )
                        self._log("error", f"agy CLI result error: {err}")
                        return False

                    if status == "SUCCESS":
                        if hasattr(self.bridge, "user_memory"):
                            try:
                                self.bridge.user_memory.record_task(user_text, tools_used=used_tools)
                            except Exception:
                                pass
                        post_snap = self.steering.snapshot()
                        has_agent_reply = any(
                            item.get("role") == "agent" and int(item.get("id", 0)) > pre_agent_id
                            for item in post_snap["timeline"]
                        )
                        if not has_agent_reply:
                            self.steering.add_timeline("agent", response or "تم التنفيذ ✓")
                        return True

                    if err:
                        self.steering.add_timeline("warn", f"انتهت المهمة بحالة {status}: {err}")
                    return False

                elif ev_type == "_eof":
                    self._close_proc_graceful()
                    if self._cancel_event.is_set():
                        return False
                    err_tail = " | ".join(list(stderr_lines)[-3:]).strip()
                    low_tail = err_tail.lower()
                    if any(k in low_tail for k in ("auth", "login", "sign in", "credential")):
                        self.steering.add_timeline(
                            "warn",
                            "انتهت جلسة Antigravity CLI. شغّل agy login مرة واحدة لتجديد الدخول.",
                        )
                    else:
                        detail = f": {err_tail[:180]}" if err_tail else ""
                        self.steering.add_timeline("warn", f"توقفت جلسة Antigravity فجأة{detail}")
                    return False

            if not retry_turn:
                return False

        return False

    def stop(self, kill_process: bool = True) -> None:
        self._cancel_event.set()
        self._cancel_idle_timer()
        if kill_process:
            with self._proc_lock:
                proc = self._proc
                self._proc = None
                self._event_queue = None
                self._turn_count = 0
            if proc is not None and proc.poll() is None:
                _kill_proc_tree(proc.pid)
