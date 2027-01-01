"""Universal headless CLI AI runner for Auton.

Allows dispatching tasks from the floating Auton capsule directly to any
installed external AI CLI (OpenCode, Claude Code, Codex, Gemini CLI) in the
background without opening their desktop/IDE apps.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from typing import Callable

from .config import ConfigManager
from .steering import SteeringBroker

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


@dataclass(frozen=True)
class CliToolSpec:
    backend_id: str
    badge: str
    label: str
    executables: tuple[str, ...]
    build_args: Callable[[str, str], list[str]]


def _resolve_exe(names: tuple[str, ...]) -> str | None:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    # Also check common Windows npm global bin path
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        npm_dir = os.path.join(appdata, "npm")
        for name in names:
            for ext in ("", ".cmd", ".exe"):
                cand = os.path.join(npm_dir, name + ext)
                if os.path.isfile(cand):
                    return cand
    return None


CLI_SPECS: tuple[CliToolSpec, ...] = (
    CliToolSpec(
        backend_id="opencode",
        badge="OC",
        label="OpenCode (CLI)",
        executables=("opencode.cmd", "opencode.exe", "opencode"),
        build_args=lambda exe, prompt: [exe, "run", "--auto", prompt],
    ),
    CliToolSpec(
        backend_id="claude_cli",
        badge="CLD",
        label="Claude Code (CLI)",
        executables=("claude.cmd", "claude.exe", "claude"),
        build_args=lambda exe, prompt: [exe, "-p", prompt, "--output-format", "text"],
    ),
    CliToolSpec(
        backend_id="codex_cli",
        badge="CDX",
        label="Codex (CLI)",
        executables=("codex.cmd", "codex.exe", "codex"),
        build_args=lambda exe, prompt: [exe, "exec", prompt],
    ),
    CliToolSpec(
        backend_id="gemini_cli",
        badge="GEM",
        label="Gemini (CLI)",
        executables=("gemini.cmd", "gemini.exe", "gemini"),
        build_args=lambda exe, prompt: [exe, "-p", prompt],
    ),
)

CLI_SPECS_BY_ID: dict[str, CliToolSpec] = {s.backend_id: s for s in CLI_SPECS}


def detect_installed_cli_backends() -> list[dict[str, str]]:
    """Return list of installed external CLI AI backends on this machine."""
    found: list[dict[str, str]] = []
    for spec in CLI_SPECS:
        exe = _resolve_exe(spec.executables)
        if exe:
            found.append(
                {
                    "id": spec.backend_id,
                    "badge": spec.badge,
                    "label": spec.label,
                    "exe": exe,
                }
            )
    return found


class ExternalCliRunner:
    """Runs prompts headlessly via OpenCode / Claude / Codex / Gemini CLI."""

    def __init__(
        self,
        config: ConfigManager,
        steering: SteeringBroker,
        on_log: Callable[[str, str], None] | None = None,
    ) -> None:
        self.config = config
        self.steering = steering
        self._on_log = on_log
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[str] | None = None
        self._running = False
        self._active_spec: CliToolSpec | None = None
        self._opencode_free_models_cache: list[str] | None = None
        self._opencode_preferred_free: str = ""

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def is_backend_available(self, backend_id: str) -> bool:
        spec = CLI_SPECS_BY_ID.get(backend_id)
        if not spec:
            return False
        return _resolve_exe(spec.executables) is not None

    def get_backend_info(self, backend_id: str) -> tuple[str, str] | None:
        spec = CLI_SPECS_BY_ID.get(backend_id)
        if not spec:
            return None
        return (spec.badge, spec.label)

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            self._running = False
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def start_task(self, backend_id: str, text: str, images: list[str] | None = None) -> bool:
        spec = CLI_SPECS_BY_ID.get(backend_id)
        if not spec:
            return False
        exe = _resolve_exe(spec.executables)
        if not exe:
            self.steering.add_timeline("warn", f"تعذر العثور على {spec.label} على جهازك.")
            return False

        self.stop()

        prompt = (text or "").strip() or "افحص الصورة المرفقة."
        imgs = [str(p).strip() for p in (images or []) if str(p).strip()]
        if imgs:
            img_lines = "\n".join(f"[Attached image file]: {p}" for p in imgs)
            prompt = f"{prompt}\n\n{img_lines}"

        with self._lock:
            self._running = True
            self._active_spec = spec

        self.steering.set_status("working", step=f"جاري التنفيذ عبر {spec.label}...", goal=prompt[:80], source=spec.backend_id)
        self.steering.add_timeline("user", (text or "[صورة مرفقة]")[:240])
        if self._on_log:
            self._on_log("action", f"Headless {spec.label} started: {prompt[:60]}")

        t = threading.Thread(
            target=self._run_worker,
            args=(spec, exe, prompt),
            name=f"AutonCLI-{spec.backend_id}",
            daemon=True,
        )
        t.start()
        return True

    def _get_opencode_free_models(self, exe: str) -> list[str]:
        if self._opencode_free_models_cache is not None:
            return list(self._opencode_free_models_cache)
        models: list[str] = []
        try:
            res = subprocess.run(
                [exe, "models"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=12.0,
                creationflags=CREATE_NO_WINDOW,
            )
            for raw in (res.stdout or "").splitlines():
                m = _ANSI_RE.sub("", raw).strip()
                if not m or " " in m or "/" not in m:
                    continue
                low = m.lower()
                if low.endswith("-free") or low.endswith(":free") or low == "opencode/big-pickle":
                    models.append(m)
        except Exception:
            pass

        # Prioritize fast, capable free models first
        priority_keywords = ("deepseek", "mimo", "nemotron", "big-pickle", "crux", "hy4")

        def _rank(name: str) -> tuple[int, str]:
            low = name.lower()
            for idx, kw in enumerate(priority_keywords):
                if kw in low:
                    return (idx, low)
            return (99, low)

        models = sorted(dict.fromkeys(models), key=_rank)
        self._opencode_free_models_cache = models
        return list(models)

    def _run_once(self, spec: CliToolSpec, args: list[str], model_label: str = "") -> tuple[int, str]:
        collected: list[str] = []
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["NO_COLOR"] = "1"

        proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=CREATE_NO_WINDOW,
        )
        with self._lock:
            self._proc = proc

        assert proc.stdout is not None
        tag = f"{spec.label} ({model_label})" if model_label else spec.label
        for raw_line in proc.stdout:
            line = _ANSI_RE.sub("", raw_line).strip()
            if not line:
                continue
            collected.append(line)
            if len(collected) <= 4 or len(collected) % 3 == 0:
                self.steering.set_status("working", step=f"{tag} · {line[:50]}")

        rc = proc.wait()
        return rc, "\n".join(collected[-25:]).strip()

    @staticmethod
    def _looks_like_quota_or_model_error(rc: int, text: str) -> bool:
        low = text.lower()
        error_markers = (
            "tokens exhausted",
            "rate limit",
            "quota",
            "insufficient",
            "credit",
            "429",
            "402",
            "unauthorized",
            "model not found",
            "error:",
        )
        return rc != 0 or any(m in low for m in error_markers)

    def _run_worker(self, spec: CliToolSpec, exe: str, prompt: str) -> None:
        try:
            # For OpenCode, if we already switched to a working free model earlier, use it directly
            if spec.backend_id == "opencode" and self._opencode_preferred_free:
                m_used = self._opencode_preferred_free
                args = [exe, "run", "--auto", "-m", m_used, prompt]
                rc, final_text = self._run_once(spec, args, model_label=m_used.split("/")[-1])
            else:
                args = spec.build_args(exe, prompt)
                rc, final_text = self._run_once(spec, args)

            # Automatic fallback to OpenCode free models if default model is exhausted / errored
            if spec.backend_id == "opencode" and self._looks_like_quota_or_model_error(rc, final_text):
                free_models = self._get_opencode_free_models(exe)
                for fm in free_models[:4]:
                    if fm == self._opencode_preferred_free:
                        continue
                    short_name = fm.split("/")[-1]
                    self.steering.set_status(
                        "working",
                        step=f"الموديل الأساسي ممتلئ · جاري التبديل تلقائياً لـ {short_name}...",
                    )
                    rc, final_text = self._run_once(
                        spec,
                        [exe, "run", "--auto", "-m", fm, prompt],
                        model_label=short_name,
                    )
                    if not self._looks_like_quota_or_model_error(rc, final_text) and final_text:
                        self._opencode_preferred_free = fm
                        break

            if rc == 0 and final_text and not self._looks_like_quota_or_model_error(rc, final_text):
                self.steering.add_timeline("agent", final_text[:1500])
                self.steering.set_status("done", step=f"انتهى ({spec.label})")
            elif rc == 0 and not final_text:
                self.steering.add_timeline("agent", f"تم التنفيذ بنجاح عبر {spec.label}.")
                self.steering.set_status("done", step=f"انتهى ({spec.label})")
            else:
                err_preview = final_text[-400:] if final_text else f"exit code {rc}"
                self.steering.add_timeline("warn", f"تعذر إكمال المهمة عبر {spec.label}: {err_preview}")
                self.steering.set_status("idle", step="جاهز")
        except Exception as exc:
            self.steering.add_timeline("warn", f"خطأ أثناء تشغيل {spec.label}: {exc}")
            self.steering.set_status("idle", step="جاهز")
        finally:
            with self._lock:
                self._proc = None
                self._running = False
                self._active_spec = None
