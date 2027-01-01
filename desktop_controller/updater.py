"""Auto-updater & anonymous usage heartbeat client for Antigravity Pilot."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QObject, pyqtSignal

from . import __version__
from .config import APP_INSTALL_DIR, BASE_DIR, ConfigManager

DEFAULT_UPDATE_SERVER = "https://antigravity-pilot-updates.hussianabdk577.workers.dev"
HEARTBEAT_INTERVAL_SEC = 600  # 10 minutes
CHECK_INTERVAL_SEC = 4 * 3600  # 4 hours
UPDATES_CACHE_DIR = BASE_DIR / "updates"


def detect_install_type() -> str:
    """Detect whether the app is running as Inno Setup install, Portable EXE, or Python source."""
    if not getattr(sys, "frozen", False):
        return "source"
    if (APP_INSTALL_DIR / "unins000.exe").exists():
        return "setup"
    return "portable"


def get_os_version_label() -> str:
    try:
        return f"Windows {platform.release()} ({platform.version()})"[:80]
    except Exception:
        return "Windows"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(256 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 12.0,
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "User-Agent": f"AntigravityPilot/{__version__}",
        "Accept": "application/json",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw else {}


class UpdateManager(QObject):
    """Background auto-updater and anonymous active-user heartbeat manager.

    All UI notifications are emitted via Qt signals (thread-safe QueuedConnection).
    """

    status_changed = pyqtSignal(str, str)  # (state, arabic_message)
    update_available = pyqtSignal(dict)  # release metadata
    download_progress = pyqtSignal(int, int)  # (downloaded_bytes, total_bytes)
    update_ready = pyqtSignal(dict)  # {"release": ..., "file_path": ...}

    def __init__(self, config: ConfigManager, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self.install_type = detect_install_type()
        self.os_version = get_os_version_label()

        self._stop_evt = threading.Event()
        self._lock = threading.RLock()
        self._downloading = False
        self._latest_release: dict[str, Any] | None = None
        self._ready_file: Path | None = None
        self._ready_release: dict[str, Any] | None = None
        self._state = "idle"
        self._bg_thread: threading.Thread | None = None

    @property
    def server_url(self) -> str:
        raw = str(self.config.get("updates", "server_url", default=DEFAULT_UPDATE_SERVER) or "").strip()
        return (raw or DEFAULT_UPDATE_SERVER).rstrip("/")

    @property
    def install_id(self) -> str:
        return str(self.config.get("updates", "install_id", default="") or "").strip()

    @property
    def channel(self) -> str:
        return str(self.config.get("updates", "channel", default="stable") or "stable").strip()

    @property
    def latest_release(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._latest_release) if self._latest_release else None

    @property
    def ready_release(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._ready_release) if self._ready_release else None

    def has_ready_update(self) -> bool:
        with self._lock:
            return self._ready_file is not None and self._ready_file.exists() and self._ready_release is not None

    def start(self) -> None:
        """Start the background heartbeat and periodic update-check loop."""
        if self._bg_thread is not None and self._bg_thread.is_alive():
            return
        self._stop_evt.clear()
        self._bg_thread = threading.Thread(
            target=self._background_loop,
            name="AntigravityPilotUpdater",
            daemon=True,
        )
        self._bg_thread.start()

    def stop(self) -> None:
        self._stop_evt.set()

    def _set_state(self, state: str, message: str) -> None:
        with self._lock:
            self._state = state
        self.status_changed.emit(state, message)

    def _background_loop(self) -> None:
        # Short startup delay so UI opens instantaneously
        if self._stop_evt.wait(3.0):
            return

        last_heartbeat = 0.0
        last_check = 0.0

        while not self._stop_evt.is_set():
            now = time.monotonic()

            # 1. Anonymous heartbeat
            if (
                bool(self.config.get("updates", "telemetry_enabled", default=True))
                and now - last_heartbeat >= HEARTBEAT_INTERVAL_SEC
            ):
                self._send_heartbeat_sync()
                last_heartbeat = time.monotonic()

            # 2. Periodic update check
            if (
                bool(self.config.get("updates", "auto_check", default=True))
                and now - last_check >= CHECK_INTERVAL_SEC
            ):
                self._check_update_sync(user_initiated=False)
                last_check = time.monotonic()

            if self._stop_evt.wait(30.0):
                break

    def _send_heartbeat_sync(self) -> None:
        if not self.install_id:
            return
        try:
            _http_json(
                f"{self.server_url}/api/heartbeat",
                method="POST",
                payload={
                    "install_id": self.install_id,
                    "app_version": __version__,
                    "os_version": self.os_version,
                    "install_type": self.install_type,
                },
                timeout=8.0,
            )
        except Exception:
            pass

    def _report_update_event(self, to_version: str, status: str) -> None:
        if not bool(self.config.get("updates", "telemetry_enabled", default=True)):
            return
        if not self.install_id:
            return
        try:
            _http_json(
                f"{self.server_url}/api/update-event",
                method="POST",
                payload={
                    "install_id": self.install_id,
                    "from_version": __version__,
                    "to_version": to_version,
                    "status": status,
                },
                timeout=6.0,
            )
        except Exception:
            pass

    def check_now(self) -> None:
        """Manually trigger an update check from UI."""
        threading.Thread(
            target=self._check_update_sync,
            args=(True,),
            name="AntigravityPilotUpdateCheck",
            daemon=True,
        ).start()

    def _check_update_sync(self, user_initiated: bool = False) -> None:
        if user_initiated:
            self._set_state("checking", "جاري التحقق من التحديثات...")

        params = {
            "version": __version__,
            "channel": self.channel,
            "install_type": self.install_type,
            "os_version": self.os_version,
        }
        if bool(self.config.get("updates", "telemetry_enabled", default=True)) and self.install_id:
            params["install_id"] = self.install_id

        query = urllib.parse.urlencode(params)
        url = f"{self.server_url}/api/check-update?{query}"

        try:
            data = _http_json(url, method="GET", timeout=12.0)
        except Exception as exc:
            if user_initiated:
                self._set_state("error", f"تعذر الاتصال بسيرفر التحديثات: {exc}")
            return

        if not data.get("update_available"):
            if user_initiated:
                self._set_state("up_to_date", f"أنت على أحدث إصدار (v{__version__})")
            return

        latest_ver = str(data.get("latest_version") or "")
        skipped = str(self.config.get("updates", "skipped_version", default="") or "")
        if not user_initiated and not data.get("mandatory") and skipped == latest_ver:
            return

        with self._lock:
            self._latest_release = data

        self._set_state("available", f"يتوفر تحديث جديد v{latest_ver}")
        self.update_available.emit(data)

        # Auto-download silently in background if enabled (and running as packaged Windows app)
        auto_dl = bool(self.config.get("updates", "auto_download", default=True))
        if auto_dl and self.install_type in ("setup", "portable"):
            self._download_update_sync(data)

    def download_now(self) -> None:
        """Start downloading the latest available update in a background thread."""
        rel = self.latest_release
        if not rel:
            self.check_now()
            return
        threading.Thread(
            target=self._download_update_sync,
            args=(rel,),
            name="AntigravityPilotUpdateDownload",
            daemon=True,
        ).start()

    def _download_update_sync(self, release: dict[str, Any]) -> None:
        with self._lock:
            if self._downloading:
                return
            self._downloading = True

        try:
            version = str(release.get("latest_version") or "latest")
            download_url = str(release.get("download_url") or "").strip()
            expected_sha = str(release.get("sha256") or "").strip().lower()
            pkg_type = str(release.get("package_type") or "portable")

            if not download_url:
                self._set_state("error", "رابط تحميل التحديث غير متاح")
                return

            ver_dir = UPDATES_CACHE_DIR / f"v{version}"
            ver_dir.mkdir(parents=True, exist_ok=True)
            ext = ".exe" if pkg_type == "setup" or download_url.lower().endswith(".exe") else ".zip"
            target_file = ver_dir / f"AntigravityPilot-v{version}{ext}"
            part_file = ver_dir / f"AntigravityPilot-v{version}{ext}.part"

            # Reuse already-downloaded & verified file if present
            if target_file.exists():
                if not expected_sha or _sha256_file(target_file) == expected_sha:
                    with self._lock:
                        self._ready_file = target_file
                        self._ready_release = release
                    self._set_state("ready", f"التحديث v{version} جاهز للتثبيت الآن")
                    self.update_ready.emit({"release": release, "file_path": str(target_file)})
                    return
                else:
                    target_file.unlink(missing_ok=True)

            self._set_state("downloading", f"جاري تحميل التحديث v{version}...")
            self._report_update_event(version, "started")

            req = urllib.request.Request(
                download_url,
                headers={"User-Agent": f"AntigravityPilot/{__version__}"},
            )
            with urllib.request.urlopen(req, timeout=60.0) as resp:
                total_hdr = resp.headers.get("Content-Length")
                total_bytes = int(total_hdr) if total_hdr and total_hdr.isdigit() else 0
                downloaded = 0
                last_emit = 0.0
                with part_file.open("wb") as out:
                    while not self._stop_evt.is_set():
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                        downloaded += len(chunk)
                        now = time.monotonic()
                        if now - last_emit >= 0.15 or (total_bytes and downloaded >= total_bytes):
                            self.download_progress.emit(downloaded, total_bytes)
                            last_emit = now

            if self._stop_evt.is_set():
                part_file.unlink(missing_ok=True)
                return

            if expected_sha:
                actual_sha = _sha256_file(part_file)
                if actual_sha != expected_sha:
                    part_file.unlink(missing_ok=True)
                    self._report_update_event(version, "failed")
                    self._set_state("error", "فشل التحقق من سلامة ملف التحديث (SHA-256)")
                    return

            part_file.replace(target_file)

            # Pre-extract portable ZIP now so the swap on restart takes < 1 second
            if pkg_type == "portable" and target_file.suffix.lower() == ".zip":
                staging = ver_dir / "staging"
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
                staging.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(target_file, "r") as zf:
                    zf.extractall(staging)

            with self._lock:
                self._ready_file = target_file
                self._ready_release = release

            self._report_update_event(version, "downloaded")
            self._set_state("ready", f"التحديث v{version} جاهز — اضغط للتثبيت وإعادة التشغيل")
            self.update_ready.emit({"release": release, "file_path": str(target_file)})
        except Exception as exc:
            self._set_state("error", f"فشل تحميل التحديث: {exc}")
        finally:
            with self._lock:
                self._downloading = False

    def apply_update(self, *, relaunch: bool = True) -> tuple[bool, str]:
        """Apply the downloaded update cleanly without touching user config/memory.

        Returns (started, message). Caller should quit the app immediately if started=True.
        """
        with self._lock:
            file_path = self._ready_file
            release = self._ready_release

        if file_path is None or not file_path.exists() or release is None:
            return False, "لا يوجد تحديث محمّل جاهز للتثبيت"

        if self.install_type == "source":
            return False, "التطبيق يعمل من الكود المصدري (Source) — حدّثه عبر git pull"

        version = str(release.get("latest_version") or "")
        pkg_type = str(release.get("package_type") or self.install_type)
        self._set_state("installing", f"جاري تثبيت التحديث v{version}...")
        self._report_update_event(version, "completed")

        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)

        if pkg_type == "setup" or file_path.suffix.lower() == ".exe":
            args = [
                str(file_path),
                "/VERYSILENT",
                "/SUPPRESSMSGBOXES",
                "/NORESTART",
                "/CLOSEAPPLICATIONS",
                f"/DIR={str(APP_INSTALL_DIR)}",
            ]
            if relaunch:
                args.append("/RESTARTAPPLICATIONS")
            subprocess.Popen(args, creationflags=creation_flags, close_fds=True)
            return True, f"تم بدء تثبيت v{version}"

        # Portable ZIP swap via hidden PowerShell helper
        ver_dir = file_path.parent
        staging = ver_dir / "staging"
        if not staging.exists():
            staging.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(file_path, "r") as zf:
                zf.extractall(staging)

        # Handle case where ZIP contains a single top-level directory
        entries = list(staging.iterdir())
        src_root = staging
        if len(entries) == 1 and entries[0].is_dir() and (
            (entries[0] / "Auton.exe").exists() or (entries[0] / "AntigravityPilot.exe").exists()
        ):
            src_root = entries[0]

        script_path = UPDATES_CACHE_DIR / "apply_update.ps1"
        pid = os.getpid()
        exe_path = APP_INSTALL_DIR / ("Auton.exe" if (src_root / "Auton.exe").exists() else "AntigravityPilot.exe")
        relaunch_line = (
            f'if (Test-Path "{exe_path}") {{ Start-Process -FilePath "{exe_path}" }}'
            if relaunch
            else ""
        )

        ps_script = f"""$ErrorActionPreference = 'SilentlyContinue'
$TargetPid = {pid}
$Src = "{str(src_root)}"
$Dst = "{str(APP_INSTALL_DIR)}"

# Wait up to 10 seconds for current process to exit cleanly
for ($i = 0; $i -lt 40; $i++) {{
    if (-not (Get-Process -Id $TargetPid -ErrorAction SilentlyContinue)) {{ break }}
    Start-Sleep -Milliseconds 250
}}
Stop-Process -Id $TargetPid -Force -ErrorAction SilentlyContinue

# Close any AutonMCP.exe / AntigravityPilotMCP.exe running from this install dir so it can be replaced
foreach ($mcpName in @("AutonMCP", "AntigravityPilotMCP")) {{
    Get-Process -Name $mcpName -ErrorAction SilentlyContinue | ForEach-Object {{
        try {{
            if ($_.Path -and $_.Path.StartsWith($Dst, [System.StringComparison]::OrdinalIgnoreCase)) {{
                Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
            }}
        }} catch {{}}
    }}
}}
Start-Sleep -Milliseconds 350

# Copy updated files without overwriting user config/memory if portable in same dir
$Preserve = @("config.json", "app_memory.json", "user_memory.json")
Get-ChildItem -Path $Src -Force | ForEach-Object {{
    if ($Preserve -contains $_.Name) {{ return }}
    $destItem = Join-Path $Dst $_.Name
    if ($_.PSIsContainer) {{
        Copy-Item -Path $_.FullName -Destination $Dst -Recurse -Force
    }} else {{
        Copy-Item -Path $_.FullName -Destination $destItem -Force
    }}
}}

{relaunch_line}
Remove-Item -Path "{str(staging)}" -Recurse -Force -ErrorAction SilentlyContinue
"""
        script_path.write_text(ps_script, encoding="utf-8")

        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-File",
                str(script_path),
            ],
            creationflags=creation_flags,
            close_fds=True,
        )
        return True, f"جاري تطبيق التحديث v{version} وإعادة التشغيل..."
