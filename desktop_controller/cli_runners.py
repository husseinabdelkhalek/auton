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

    def _run_worker(self, spec: CliToolSpec, exe: str, prompt: str) -> None:
        args = spec.build_args(exe, prompt)
        collected: list[str] = []
        try:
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
            for raw_line in proc.stdout:
                line = _ANSI_RE.sub("", raw_line).strip()
                if not line:
                    continue
                collected.append(line)
                if len(collected) <= 4 or len(collected) % 3 == 0:
                    self.steering.set_status("working", step=f"{spec.label} · {line[:55]}")

            rc = proc.wait()
            final_text = "\n".join(collected[-25:]).strip()
            if rc == 0:
                if final_text:
                    self.steering.add_timeline("agent", final_text[:1500])
                else:
                    self.steering.add_timeline("agent", f"تم التنفيذ بنجاح عبر {spec.label}.")
                self.steering.set_status("done", f"انتهى ({spec.label})")
            else:
                err_preview = final_text[-400:] if final_text else f"exit code {rc}"
                self.steering.add_timeline("warn", f"تعذر إكمال المهمة عبر {spec.label}: {err_preview}")
                self.steering.set_status("idle", "جاهز")
        except Exception as exc:
            self.steering.add_timeline("warn", f"خطأ أثناء تشغيل {spec.label}: {exc}")
            self.steering.set_status("idle", "جاهز")
        finally:
            with self._lock:
                self._proc = None
                self._running = False
                self._active_spec = None
