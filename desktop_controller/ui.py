from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
import threading
import time
import urllib.request
from datetime import datetime
from typing import Any, Callable

from PyQt6.QtCore import (
    QEasingCurve,
    QPoint,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import QAction, QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .agent_brain import StandaloneAgentRunner, probe_local_llm_servers
from .agy_cli_runner import AgyCliRunner
from .app_memory import AppMemory
from .bridge import DesktopBridge
from .cli_runners import ExternalCliRunner, detect_installed_cli_backends
from .config import EXTENSION_DIR, ConfigManager
from .hud import PilotHUD, StatusDot
from .i18n import get_lang, is_rtl, t
from .icon_gen import generate_icons
from .icons_svg import svg_icon, svg_pixmap
from .mcp_clients import connect_all_detected_clients, get_universal_mcp_snippet, list_ai_clients
from .overlay import CursorOverlay, ScreenAnnotationOverlay
from .startup import is_startup_enabled, set_startup_enabled
from .steering import SteeringBroker
from .uia import shutdown_uia_worker
from .updater import UpdateManager
from .voice_live import VoiceLiveSession
from .win_acrylic import enable_acrylic, set_acrylic_drag_mode
from .win32_engine import Win32Engine, get_cursor_pos, is_esc_pressed, is_f12_pressed

_SETTINGS_TINT_ABGR = 0xAA1D1A19  # ~66% neutral smoked glass

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
VK_SPACE = 0x20
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

_INPUT_STYLE = (
    "QLineEdit { background: rgba(0, 0, 0, 0.28); border: 1px solid rgba(255, 255, 255, 0.12);"
    "border-radius: 9px; color: #F5F5F7; padding: 6px 10px; font-size: 11.5px; }"
    "QLineEdit:focus { border: 1px solid rgba(255, 255, 255, 0.34); }"
)
_GHOST_BTN_STYLE = (
    "QPushButton { background: rgba(255, 255, 255, 0.08); color: #F5F5F7;"
    "border: 1px solid rgba(255, 255, 255, 0.12); border-radius: 9px;"
    "padding: 5px 12px; font-size: 11.5px; font-weight: 600; }"
    "QPushButton:hover { background: rgba(255, 255, 255, 0.15); }"
    "QPushButton:pressed { background: rgba(255, 255, 255, 0.22); }"
)
_PEARL_BTN_STYLE = (
    "QPushButton { background: rgba(255, 255, 255, 0.88); color: #141416;"
    "border: none; border-radius: 9px; padding: 6px 14px; font-size: 11.5px; font-weight: 600; }"
    "QPushButton:hover { background: #FFFFFF; }"
    "QPushButton:pressed { background: rgba(255, 255, 255, 0.72); }"
)


def _set_app_user_model_id() -> None:
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Antigravity.Pilot.Desktop.2")
    except Exception:
        pass


class GlassSwitch(QWidget):
    """Smooth animated macOS/iOS style toggle switch in frosted pearl white."""

    toggled = pyqtSignal(bool)

    def __init__(self, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._checked = bool(checked)
        self._pos = 1.0 if self._checked else 0.0
        self.setFixedSize(38, 22)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(130)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, val: bool, emit: bool = False) -> None:
        val = bool(val)
        if val == self._checked:
            return
        self._checked = val
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if val else 0.0)
        self._anim.start()
        if emit:
            self.toggled.emit(val)

    def _on_anim(self, v: float) -> None:
        self._pos = float(v)
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setChecked(not self._checked, emit=True)
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        t = self._pos

        # Track color interpolates smoothly from dark frosted slate -> pearl white
        tr = int(42 * (1 - t) + 236 * t)
        tg = int(42 * (1 - t) + 236 * t)
        tb = int(48 * (1 - t) + 240 * t)
        ta = int(170 * (1 - t) + 235 * t)

        track_rect = QRectF(0.5, 0.5, 37.0, 21.0)
        path = QPainterPath()
        path.addRoundedRect(track_rect, 10.5, 10.5)
        p.fillPath(path, QColor(tr, tg, tb, ta))
        p.setPen(QPen(QColor(255, 255, 255, int(34 * (1 - t) + 60 * t)), 1.0))
        p.drawPath(path)

        # Thumb
        kx = 11.0 + t * 16.0
        thumb_col = QColor(20, 20, 24, 245) if t > 0.5 else QColor(245, 245, 247, 240)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(thumb_col)
        p.drawEllipse(QRectF(kx - 7.5, 3.5, 15.0, 15.0))
        p.end()


class _SegmentItem(QFrame):
    """Clickable segment pill with a real QHBoxLayout so icon and text never overlap."""

    clicked = pyqtSignal()

    def __init__(self, label: str, icon_name: str | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(30)
        self._icon_name = icon_name
        self._active = False
        self._hovered = False

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 10, 4)
        lay.setSpacing(6)
        lay.addStretch(1)

        self.icon_lbl: QLabel | None = None
        if icon_name:
            self.icon_lbl = QLabel(self)
            self.icon_lbl.setFixedSize(14, 14)
            self.icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.icon_lbl.setStyleSheet("background: transparent; border: none;")
            lay.addWidget(self.icon_lbl)

        self.text_lbl = QLabel(label, self)
        self.text_lbl.setStyleSheet("background: transparent; border: none;")
        lay.addWidget(self.text_lbl)
        lay.addStretch(1)
        self._apply_style()

    def set_active(self, active: bool) -> None:
        self._active = active
        self._apply_style()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self._apply_style()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self._apply_style()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def _apply_style(self) -> None:
        if self.icon_lbl is not None and self._icon_name:
            self.icon_lbl.setPixmap(svg_pixmap(self._icon_name, 13, "#F5F5F7" if self._active else "#A1A1AA"))
        if self._active:
            self.setStyleSheet(
                "_SegmentItem { background: rgba(255, 255, 255, 0.16);"
                "border: 1px solid rgba(255, 255, 255, 0.14); border-radius: 7px; }"
            )
            self.text_lbl.setStyleSheet("color: #F5F5F7; font-size: 11.5px; font-weight: 600; background: transparent; border: none;")
        else:
            bg = "rgba(255, 255, 255, 0.05)" if self._hovered else "transparent"
            self.setStyleSheet(
                f"_SegmentItem {{ background: {bg}; border: 1px solid transparent; border-radius: 7px; }}"
            )
            self.text_lbl.setStyleSheet("color: rgba(235, 235, 245, 0.62); font-size: 11.5px; font-weight: 500; background: transparent; border: none;")


class SegmentedControl(QFrame):
    """Minimal macOS-style frosted segmented pill selector with clean non-overlapping SVG icon + text."""

    changed = pyqtSignal(str)

    def __init__(
        self,
        items: list[tuple[str, str, str | None]],
        initial: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setFixedHeight(36)
        self.setStyleSheet(
            "SegmentedControl { background: rgba(0, 0, 0, 0.24); border: 1px solid rgba(255, 255, 255, 0.09);"
            "border-radius: 10px; }"
        )
        self._items: dict[str, _SegmentItem] = {}
        self._current = initial or (items[0][0] if items else "")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(3)

        for key, label, icon_name in items:
            seg = _SegmentItem(label, icon_name, self)
            seg.clicked.connect(lambda k=key: self.set_current(k, emit=True))
            lay.addWidget(seg, 1)
            self._items[key] = seg

        self._refresh_styles()

    def set_current(self, key: str, emit: bool = False) -> None:
        if key not in self._items:
            return
        changed = key != self._current
        self._current = key
        self._refresh_styles()
        if emit and changed:
            self.changed.emit(key)

    def current(self) -> str:
        return self._current

    def _refresh_styles(self) -> None:
        for key, seg in self._items.items():
            seg.set_active(key == self._current)


class GlassGroup(QFrame):
    """Inset frosted group container with subtle 1px row dividers (macOS System Settings style)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet(
            "GlassGroup { background: rgba(255, 255, 255, 0.05); border: 1px solid rgba(255, 255, 255, 0.085);"
            "border-radius: 12px; }"
        )
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(0)
        self._row_count = 0

    def add_row(self, widget: QWidget, padx: int = 14, pady: int = 9) -> None:
        if self._row_count > 0:
            div = QFrame(self)
            div.setFixedHeight(1)
            div.setStyleSheet("background: rgba(255, 255, 255, 0.065); border: none;")
            self._lay.addWidget(div)
        row_wrap = QWidget(self)
        row_wrap.setStyleSheet("background: transparent; border: none;")
        rl = QHBoxLayout(row_wrap)
        rl.setContentsMargins(padx, pady, padx, pady)
        rl.setSpacing(8)
        rl.addWidget(widget, 1)
        self._lay.addWidget(row_wrap)
        self._row_count += 1


class PilotSettingsWindow(QWidget):
    """Main Antigravity Pilot Frosted Glass Control & Settings Window."""

    _log_sig = pyqtSignal(str, str)
    _activity_sig = pyqtSignal(str)
    _show_sig = pyqtSignal()
    _quit_sig = pyqtSignal()
    _stop_sig = pyqtSignal()
    _takeover_sig = pyqtSignal(str)
    _hotkey_toggle_sig = pyqtSignal()
    _mem_updated_sig = pyqtSignal(dict)
    _confirm_sig = pyqtSignal(str, str, object, object)
    _voice_text_sig = pyqtSignal(str)

    def __init__(self, start_minimized: bool = False) -> None:
        super().__init__(None)
        _set_app_user_model_id()
        icon_ico, icon_png, _ = generate_icons(force=False)
        self._icon_ico_path = icon_ico
        self._icon_png_path = icon_png

        self.config = ConfigManager()
        self._lang = get_lang(self.config)
        self._closing = False
        self._applying_update = False
        self._f12_was_down = False
        self._esc_was_down = False
        self._last_esc_ts = 0.0
        self._pinned = bool(self.config.get("ui", "always_on_top", default=False))
        self._startup_on = is_startup_enabled()
        self._hotkey_tid = 0
        self._acrylic_ready = False
        self._drag_offset: QPoint | None = None
        self._cached_apps: list[dict[str, Any]] = []

        self.setWindowTitle("Auton")
        self.setWindowIcon(QIcon(str(icon_ico)))
        self.setFixedSize(600, 675)
        self._apply_window_flags()
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        # Core components
        self.app_memory = AppMemory()
        self.app_memory.refresh_index_async()
        self.steering = SteeringBroker()

        self.overlay = CursorOverlay(
            None,
            enabled_fn=lambda: bool(self.config.get("mouse", "show_overlay", default=True)),
        )
        self.annotator = ScreenAnnotationOverlay(
            None,
            enabled_fn=lambda: bool(self.config.get("hud", "show_annotations", default=True)),
            on_guide_event=self._on_guide_event,
        )

        self.engine = Win32Engine(
            on_mouse_move=self.overlay.notify_move,
            on_mouse_click=self.overlay.notify_click,
            on_emergency_stop=lambda: self._stop_sig.emit(),
            on_user_takeover=lambda reason: self._takeover_sig.emit(reason),
            yield_on_user_move_fn=lambda: bool(self.config.get("mouse", "yield_on_user_move", default=True)),
            app_memory=self.app_memory,
        )

        self.bridge = DesktopBridge(
            config=self.config,
            engine=self.engine,
            steering=self.steering,
            app_memory=self.app_memory,
            annotator=self.annotator,
            on_log=lambda lvl, msg: self._log_sig.emit(lvl, msg),
            on_confirm=self._confirm_threadsafe,
            on_activity=lambda txt: self._activity_sig.emit(txt),
            on_show_ui=lambda: self._show_sig.emit(),
            on_quit=lambda: self._quit_sig.emit(),
        )

        # Auto-register Antigravity local ConversationService if launched from Antigravity environment
        env_ls = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        env_csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        env_proj = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
        if env_ls and env_csrf:
            self.bridge.register_antigravity_session(env_ls, env_csrf, env_proj)

        self.standalone_agent = StandaloneAgentRunner(
            config=self.config,
            steering=self.steering,
            bridge=self.bridge,
        )

        self.agy_runner = AgyCliRunner(
            config=self.config,
            steering=self.steering,
            bridge=self.bridge,
            on_log=lambda lvl, msg: self._log_sig.emit(lvl, msg),
        )

        self.cli_runner = ExternalCliRunner(
            config=self.config,
            steering=self.steering,
            on_log=lambda lvl, msg: self._log_sig.emit(lvl, msg),
        )

        self.voice_live = VoiceLiveSession(
            config=self.config,
            steering=self.steering,
            execute_tool_fn=self.bridge.handle_action,
            on_transcript=lambda txt: self._voice_text_sig.emit(txt),
        )

        self.hud = PilotHUD(
            config=self.config,
            steering=self.steering,
            on_submit_text=self._on_hud_submit,
            on_toggle_pause=self._toggle_pause,
            on_open_settings=self._show_from_tray,
            is_ai_configured_fn=self.standalone_agent.is_configured,
            is_agy_connected_fn=lambda: self.agy_runner.is_available() or self.bridge.is_antigravity_connected(),
            on_toggle_voice=self.voice_live.toggle,
            on_save_workflow=self._save_recent_workflow,
            trace_count_fn=self.bridge.skills.recent_trace_count,
            on_wake_hint=self.agy_runner.ensure_warm_async,
            runtime_info_fn=self._get_active_runtime_info,
            top_habits_fn=lambda: self.bridge.user_memory.get_top_habits(limit=2, min_count=2),
            list_ai_backends_fn=self._list_available_ai_backends,
            on_select_ai_backend=self._select_ai_backend,
        )
        self.voice_live.on_level = self.hud.set_voice_level
        self.voice_live.on_state = self.hud.set_voice_active
        self.steering.on_state_change = self.hud.request_refresh
        self.steering.on_question = self.hud.on_question_arrived

        self.updater = UpdateManager(self.config, parent=self)

        self._connect_signals()
        self._build_ui()
        self._setup_tray()
        self.updater.start()

        try:
            port = self.bridge.start()
            stats = self.app_memory.summary_stats()
            self._append_log("info", f"Bridge listening on 127.0.0.1:{port} • AppMemory: {stats['total_apps']} apps")
            self._set_status_pill(f"متصل · 127.0.0.1:{port}", "#32D74B")
        except OSError as exc:
            self._append_log("error", f"Could not bind port {self.config.port}: {exc}")
            self._set_status_pill(f"المنفذ {self.config.port} مشغول", "#FF453A")

        self._start_global_hotkey()

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(55)
        self._poll_timer.timeout.connect(self._poll_hotkeys)
        self._poll_timer.start()

        if not start_minimized:
            self.show()

    def _apply_window_flags(self) -> None:
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window
        if self._pinned:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._acrylic_ready:
            enable_acrylic(int(self.winId()), tint_abgr=_SETTINGS_TINT_ABGR, round_small=False)
            self._acrylic_ready = True

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 8.0, 8.0)

        grad = QLinearGradient(0.0, 0.0, 0.0, rect.height())
        grad.setColorAt(0.0, QColor(255, 255, 255, 13))
        grad.setColorAt(1.0, QColor(255, 255, 255, 3))
        p.fillPath(path, grad)

        p.setPen(QPen(QColor(255, 255, 255, 36), 1.0))
        p.drawPath(path)
        p.end()

    def _connect_signals(self) -> None:
        self._log_sig.connect(self._append_log, Qt.ConnectionType.QueuedConnection)
        self._activity_sig.connect(self._update_activity, Qt.ConnectionType.QueuedConnection)
        self._show_sig.connect(self._show_from_tray, Qt.ConnectionType.QueuedConnection)
        self._quit_sig.connect(self._quit_app, Qt.ConnectionType.QueuedConnection)
        self._stop_sig.connect(self._emergency_stop, Qt.ConnectionType.QueuedConnection)
        self._takeover_sig.connect(self._on_user_takeover_main, Qt.ConnectionType.QueuedConnection)
        self._hotkey_toggle_sig.connect(self.hud.toggle, Qt.ConnectionType.QueuedConnection)
        self._mem_updated_sig.connect(self._on_mem_refreshed, Qt.ConnectionType.QueuedConnection)
        self._confirm_sig.connect(self._show_confirm_dialog_main, Qt.ConnectionType.QueuedConnection)
        self._voice_text_sig.connect(self._on_voice_transcript, Qt.ConnectionType.QueuedConnection)
        self.updater.status_changed.connect(self._on_update_status, Qt.ConnectionType.QueuedConnection)
        self.updater.update_available.connect(self._on_update_available, Qt.ConnectionType.QueuedConnection)
        self.updater.download_progress.connect(self._on_update_progress, Qt.ConnectionType.QueuedConnection)
        self.updater.update_ready.connect(self._on_update_ready, Qt.ConnectionType.QueuedConnection)

    def _chrome_btn(self, icon_name: str, tooltip: str, is_close: bool = False) -> QPushButton:
        btn = QPushButton(self)
        btn.setIcon(svg_icon(icon_name, 14, "#EBEBF5"))
        btn.setIconSize(QSize(14, 14))
        btn.setFixedSize(28, 28)
        btn.setToolTip(tooltip)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        hover_bg = "rgba(255, 69, 58, 0.25)" if is_close else "rgba(255, 255, 255, 0.11)"
        btn.setStyleSheet(
            f"QPushButton {{ background: transparent; border: none; border-radius: 7px; }}"
            f"QPushButton:hover {{ background: {hover_bg}; }}"
            f"QPushButton:pressed {{ background: rgba(255, 255, 255, 0.18); }}"
        )
        return btn

    def _build_ui(self) -> None:
        root_lay = QVBoxLayout(self)
        root_lay.setContentsMargins(18, 14, 18, 16)
        root_lay.setSpacing(12)

        # ---- 1. Minimal Frosted Header Bar ----
        hdr = QHBoxLayout()
        hdr.setSpacing(9)

        logo = QLabel(self)
        logo.setPixmap(svg_pixmap("pilot", size=17, color="#F5F5F7"))
        hdr.addWidget(logo)

        title = QLabel("Auton", self)
        title.setStyleSheet("color: #F5F5F7; font-size: 14px; font-weight: 600; background: transparent;")
        hdr.addWidget(title)

        self.status_pill = QFrame(self)
        self.status_pill.setStyleSheet(
            "QFrame { background: rgba(255, 255, 255, 0.06); border: 1px solid rgba(255, 255, 255, 0.09);"
            "border-radius: 10px; }"
        )
        sp_lay = QHBoxLayout(self.status_pill)
        sp_lay.setContentsMargins(8, 3, 9, 3)
        sp_lay.setSpacing(5)
        self.status_dot = StatusDot(self.status_pill)
        sp_lay.addWidget(self.status_dot)
        self.status_lbl = QLabel("جاهز", self.status_pill)
        self.status_lbl.setStyleSheet("color: rgba(235, 235, 245, 0.72); font-size: 10.5px; border: none; background: transparent;")
        sp_lay.addWidget(self.status_lbl)
        hdr.addWidget(self.status_pill)

        hdr.addStretch(1)

        self.lang_btn = QPushButton("EN" if self._lang == "ar" else "عربي", self)
        self.lang_btn.setFixedHeight(26)
        self.lang_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lang_btn.setToolTip("Switch Language / تغيير اللغة (العربية / English)")
        self.lang_btn.clicked.connect(self._toggle_language)
        self.lang_btn.setStyleSheet(
            "QPushButton { color: rgba(235, 235, 245, 0.85); background: rgba(255, 255, 255, 0.08);"
            "border: 1px solid rgba(255, 255, 255, 0.12); border-radius: 7px;"
            "padding: 1px 9px; font-size: 10.5px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 0.16); }"
        )
        hdr.addWidget(self.lang_btn)

        self.pin_btn = self._chrome_btn("pin", "تثبيت النافذة بالأعلى" if self._lang == "ar" else "Always on top")
        self.pin_btn.clicked.connect(self._toggle_pin)
        self._refresh_pin_btn()
        hdr.addWidget(self.pin_btn)

        self.min_btn = self._chrome_btn("minus", "تصغير")
        self.min_btn.clicked.connect(self.showMinimized)
        hdr.addWidget(self.min_btn)

        self.close_btn = self._chrome_btn("close", "إخفاء في شريط المهام", is_close=True)
        self.close_btn.clicked.connect(self._hide_to_tray)
        hdr.addWidget(self.close_btn)

        root_lay.addLayout(hdr)

        # ---- 1b. Sleek Update Notification Banner (hidden until update available/ready) ----
        self.update_banner = QFrame(self)
        self.update_banner.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.update_banner.setStyleSheet(
            "QFrame { background: rgba(48, 209, 88, 0.12); border: 1px solid rgba(48, 209, 88, 0.30);"
            "border-radius: 10px; }"
        )
        ub_lay = QHBoxLayout(self.update_banner)
        ub_lay.setContentsMargins(12, 7, 12, 7)
        ub_lay.setSpacing(10)
        ub_icon = QLabel(self.update_banner)
        ub_icon.setPixmap(svg_pixmap("download", size=14, color="#30D158"))
        ub_icon.setStyleSheet("background: transparent; border: none;")
        ub_lay.addWidget(ub_icon)
        self.update_banner_lbl = QLabel("", self.update_banner)
        self.update_banner_lbl.setStyleSheet(
            "color: #F5F5F7; font-size: 11.5px; font-weight: 500; background: transparent; border: none;"
        )
        ub_lay.addWidget(self.update_banner_lbl, 1)
        self.update_banner_btn = QPushButton("تحديث الآن", self.update_banner)
        self.update_banner_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_banner_btn.clicked.connect(self._on_update_action_clicked)
        self.update_banner_btn.setStyleSheet(
            "QPushButton { background: rgba(48, 209, 88, 0.25); color: #F5F5F7;"
            "border: 1px solid rgba(48, 209, 88, 0.55); border-radius: 8px;"
            "padding: 4px 12px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(48, 209, 88, 0.38); }"
        )
        ub_lay.addWidget(self.update_banner_btn)
        self.update_banner.hide()
        root_lay.addWidget(self.update_banner)

        # ---- 2. Segmented Tab Bar ----
        self.tab_seg = SegmentedControl(
            [
                ("control", t("tab_control", self._lang), "sliders"),
                ("assistant", t("tab_assistant", self._lang), "sparkles"),
                ("apps", t("tab_apps", self._lang), "grid"),
                ("activity", t("tab_activity", self._lang), "activity"),
            ],
            initial="control",
            parent=self,
        )
        self.tab_seg.setLayoutDirection(
            Qt.LayoutDirection.RightToLeft if is_rtl(self._lang) else Qt.LayoutDirection.LeftToRight
        )
        self.tab_seg.changed.connect(self._on_tab_changed)
        root_lay.addWidget(self.tab_seg)

        # ---- 3. Tab Pages ----
        self.pages = QStackedWidget(self)
        self.pages.addWidget(self._build_control_tab())
        self.pages.addWidget(self._build_assistant_tab())
        self.pages.addWidget(self._build_apps_tab())
        self.pages.addWidget(self._build_activity_tab())
        root_lay.addWidget(self.pages, 1)

    def _switch_row(self, label_text: str, initial: bool, on_change: Callable[[bool], None], sub_text: str = "") -> QWidget:
        w = QWidget()
        w.setLayoutDirection(Qt.LayoutDirection.RightToLeft if is_rtl(self._lang) else Qt.LayoutDirection.LeftToRight)
        w.setStyleSheet("background: transparent; border: none;")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        txt_col = QVBoxLayout()
        txt_col.setContentsMargins(0, 0, 0, 0)
        txt_col.setSpacing(1)
        lbl = QLabel(label_text, w)
        lbl.setStyleSheet("color: #F5F5F7; font-size: 12px; font-weight: 500; background: transparent;")
        txt_col.addWidget(lbl)
        if sub_text:
            sub = QLabel(sub_text, w)
            sub.setStyleSheet("color: rgba(235, 235, 245, 0.48); font-size: 10px; background: transparent;")
            txt_col.addWidget(sub)
        lay.addLayout(txt_col, 1)

        sw = GlassSwitch(initial, w)
        sw.toggled.connect(on_change)
        lay.addWidget(sw)
        return w

    def _build_control_tab(self) -> QWidget:
        page = QWidget()
        page.setLayoutDirection(Qt.LayoutDirection.RightToLeft if is_rtl(self._lang) else Qt.LayoutDirection.LeftToRight)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(12)

        # Control mode segmented bar
        self.mode_seg = SegmentedControl(
            [
                ("full_control", t("mode_full", self._lang), None),
                ("view_only", t("mode_view", self._lang), None),
                ("off", t("mode_off", self._lang), None),
            ],
            initial=self.config.mode,
            parent=page,
        )
        self.mode_seg.changed.connect(self._set_mode)
        lay.addWidget(self.mode_seg)

        # Permissions inset group
        perm_group = GlassGroup(page)
        perm_specs = [
            ("allow_screen", t("perm_screen", self._lang), t("perm_screen_sub", self._lang)),
            ("allow_mouse", t("perm_mouse", self._lang), t("perm_mouse_sub", self._lang)),
            ("allow_keyboard", t("perm_keyboard", self._lang), t("perm_keyboard_sub", self._lang)),
            ("allow_launch_apps", t("perm_launch", self._lang), t("perm_launch_sub", self._lang)),
            ("allow_commands", t("perm_commands", self._lang), t("perm_commands_sub", self._lang)),
        ]
        for key, title, sub in perm_specs:
            perm_group.add_row(
                self._switch_row(
                    title,
                    bool(self.config.get("permissions", key, default=True)),
                    lambda v, k=key: self._on_perm_change(k, v),
                    sub_text=sub,
                ),
                pady=8,
            )
        lay.addWidget(perm_group)

        # Updates & Telemetry compact card
        upd_group = GlassGroup(page)

        upd_top = QWidget()
        upd_top.setLayoutDirection(Qt.LayoutDirection.RightToLeft if is_rtl(self._lang) else Qt.LayoutDirection.LeftToRight)
        upd_top.setStyleSheet("background: transparent; border: none;")
        ut_lay = QHBoxLayout(upd_top)
        ut_lay.setContentsMargins(0, 0, 0, 0)
        ut_lay.setSpacing(10)

        ut_col = QVBoxLayout()
        ut_col.setContentsMargins(0, 0, 0, 0)
        ut_col.setSpacing(2)
        self.upd_title_lbl = QLabel(t("upd_title", self._lang, ver=__version__), upd_top)
        self.upd_title_lbl.setStyleSheet("color: #F5F5F7; font-size: 12px; font-weight: 600; background: transparent;")
        ut_col.addWidget(self.upd_title_lbl)
        self.upd_status_lbl = QLabel(t("upd_auto_on", self._lang), upd_top)
        self.upd_status_lbl.setStyleSheet("color: rgba(235, 235, 245, 0.55); font-size: 10px; background: transparent;")
        ut_col.addWidget(self.upd_status_lbl)
        ut_lay.addLayout(ut_col, 1)

        self.upd_action_btn = QPushButton(t("upd_check_btn", self._lang), upd_top)
        self.upd_action_btn.setIcon(svg_icon("refresh", 13, "#F5F5F7"))
        self.upd_action_btn.setIconSize(QSize(13, 13))
        self.upd_action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.upd_action_btn.clicked.connect(self._on_update_action_clicked)
        self.upd_action_btn.setStyleSheet(
            "QPushButton { background: rgba(255, 255, 255, 0.08); color: #F5F5F7;"
            "border: 1px solid rgba(255, 255, 255, 0.14); border-radius: 8px;"
            "padding: 5px 11px; font-size: 11px; font-weight: 500; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 0.15); }"
        )
        ut_lay.addWidget(self.upd_action_btn)

        upd_top_wrap = QWidget()
        upd_top_wrap.setStyleSheet("background: transparent; border: none;")
        utw_lay = QVBoxLayout(upd_top_wrap)
        utw_lay.setContentsMargins(0, 0, 0, 0)
        utw_lay.setSpacing(6)
        utw_lay.addWidget(upd_top)

        self.upd_progress = QProgressBar(upd_top_wrap)
        self.upd_progress.setFixedHeight(5)
        self.upd_progress.setTextVisible(False)
        self.upd_progress.setRange(0, 100)
        self.upd_progress.setValue(0)
        self.upd_progress.setStyleSheet(
            "QProgressBar { background: rgba(255, 255, 255, 0.08); border: none; border-radius: 2px; }"
            "QProgressBar::chunk { background: #30D158; border-radius: 2px; }"
        )
        self.upd_progress.hide()
        utw_lay.addWidget(self.upd_progress)

        upd_group.add_row(upd_top_wrap, pady=8)
        upd_group.add_row(
            self._switch_row(
                t("upd_auto_bg", self._lang),
                bool(self.config.get("updates", "auto_download", default=True)),
                self._on_auto_update_toggled,
                sub_text=t("upd_auto_bg_sub", self._lang),
            ),
            pady=7,
        )
        upd_group.add_row(
            self._switch_row(
                t("upd_telemetry", self._lang),
                bool(self.config.get("updates", "telemetry_enabled", default=True)),
                self._on_telemetry_toggled,
                sub_text=t("upd_telemetry_sub", self._lang),
            ),
            pady=7,
        )
        lay.addWidget(upd_group)

        lay.addStretch(1)

        # Bottom utility row: Startup switch + dignified Emergency Stop
        bot = QHBoxLayout()
        bot.setSpacing(10)

        startup_card = QFrame(page)
        startup_card.setStyleSheet(
            "QFrame { background: rgba(255, 255, 255, 0.05); border: 1px solid rgba(255, 255, 255, 0.08);"
            "border-radius: 10px; }"
        )
        st_lay = QHBoxLayout(startup_card)
        st_lay.setContentsMargins(12, 6, 12, 6)
        st_lay.setSpacing(10)
        st_lbl = QLabel(t("startup_label", self._lang), startup_card)
        st_lbl.setStyleSheet("color: rgba(235, 235, 245, 0.85); font-size: 11.5px; border: none; background: transparent;")
        st_lay.addWidget(st_lbl)
        self.startup_sw = GlassSwitch(self._startup_on, startup_card)
        self.startup_sw.toggled.connect(self._on_startup_toggled)
        st_lay.addWidget(self.startup_sw)
        bot.addWidget(startup_card, 1)

        stop_btn = QPushButton(t("emergency_stop", self._lang), page)
        stop_btn.setIcon(svg_icon("shield_off", 14, "#FF6961"))
        stop_btn.setIconSize(QSize(14, 14))
        stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        stop_btn.clicked.connect(self._emergency_stop)
        stop_btn.setStyleSheet(
            "QPushButton { background: rgba(255, 69, 58, 0.12); color: #FF6961;"
            "border: 1px solid rgba(255, 69, 58, 0.30); border-radius: 10px;"
            "padding: 8px 14px; font-size: 11.5px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(255, 69, 58, 0.22); }"
        )
        bot.addWidget(stop_btn)

        lay.addLayout(bot)
        return page

    def _build_assistant_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollBar:vertical { width: 4px; background: transparent; margin: 2px 0; }"
            "QScrollBar::handle:vertical { background: rgba(255, 255, 255, 0.18); border-radius: 2px; min-height: 24px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
        )

        page = QWidget()
        page.setStyleSheet("background: transparent;")
        page.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 4, 6)
        lay.setSpacing(12)

        # Group 1: Capsule & Behavior
        hud_group = GlassGroup(page)

        row1 = QWidget()
        row1.setStyleSheet("background: transparent; border: none;")
        r1_lay = QHBoxLayout(row1)
        r1_lay.setContentsMargins(0, 0, 0, 0)
        r1_lay.setSpacing(8)
        r1_lbl = QLabel("الكبسولة (Ctrl+Alt+Space)", row1)
        r1_lbl.setStyleSheet("color: #F5F5F7; font-size: 12px; font-weight: 500; background: transparent;")
        r1_lay.addWidget(r1_lbl, 1)
        toggle_hud_btn = QPushButton("إظهار / طي", row1)
        toggle_hud_btn.setFixedHeight(30)
        toggle_hud_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        toggle_hud_btn.setStyleSheet(_GHOST_BTN_STYLE)
        toggle_hud_btn.clicked.connect(self.hud.toggle)
        r1_lay.addWidget(toggle_hud_btn)
        hud_sw = GlassSwitch(bool(self.config.get("hud", "enabled", default=True)), row1)
        hud_sw.toggled.connect(self._on_hud_enable_change)
        r1_lay.addWidget(hud_sw)
        hud_group.add_row(row1, pady=9)

        pos_w = QWidget()
        pos_w.setStyleSheet("background: transparent; border: none;")
        pl = QHBoxLayout(pos_w)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(8)
        pl_lbl = QLabel("مكان الكبسولة", pos_w)
        pl_lbl.setStyleSheet("color: #F5F5F7; font-size: 12px; font-weight: 500; background: transparent;")
        pl.addWidget(pl_lbl, 1)
        cur_pos = str(self.config.get("hud", "position", default="taskbar")).lower()
        self.pos_seg = SegmentedControl(
            [("taskbar", "شريط المهام", None), ("top_right", "أعلى اليمين", None)],
            initial=cur_pos,
            parent=pos_w,
        )
        self.pos_seg.setFixedWidth(226)
        self.pos_seg.changed.connect(self.hud.set_position_mode)
        pl.addWidget(self.pos_seg)
        hud_group.add_row(pos_w, pady=8)

        quota_w = QWidget()
        quota_w.setStyleSheet("background: transparent; border: none;")
        ql = QHBoxLayout(quota_w)
        ql.setContentsMargins(0, 0, 0, 0)
        ql.setSpacing(8)
        ql_lbl = QLabel("استهلاك الكوتة (Antigravity)", quota_w)
        ql_lbl.setStyleSheet("color: #F5F5F7; font-size: 12px; font-weight: 500; background: transparent;")
        ql.addWidget(ql_lbl, 1)
        cur_q = str(self.config.get("agent", "agy_model", default="auto")).lower()
        if cur_q not in ("flash", "auto", "pro"):
            cur_q = "auto"
        self.quota_seg = SegmentedControl(
            [("flash", "موفر", None), ("auto", "ذكي", None), ("pro", "أعمق", None)],
            initial=cur_q,
            parent=quota_w,
        )
        self.quota_seg.setFixedWidth(226)
        self.quota_seg.changed.connect(self._on_quota_mode_changed)
        ql.addWidget(self.quota_seg)
        hud_group.add_row(quota_w, pady=8)

        hud_group.add_row(
            self._switch_row(
                "تمديد تلقائي عند بدء المهام",
                bool(self.config.get("hud", "auto_expand_on_activity", default=True)),
                lambda v: self.config.set(v, "hud", "auto_expand_on_activity"),
            ),
            pady=9,
        )
        hud_group.add_row(
            self._switch_row(
                "تحديد العناصر بصرياً على الشاشة",
                bool(self.config.get("hud", "show_annotations", default=True)),
                lambda v: self.config.set(v, "hud", "show_annotations"),
            ),
            pady=9,
        )
        hud_group.add_row(
            self._switch_row(
                "إيقاف مؤقت عند تحريك الماوس (Esc×2)",
                bool(self.config.get("mouse", "yield_on_user_move", default=True)),
                lambda v: self.config.set(v, "mouse", "yield_on_user_move"),
            ),
            pady=9,
        )

        # Mouse speed slider row
        spd_w = QWidget()
        spd_w.setStyleSheet("background: transparent; border: none;")
        sl = QHBoxLayout(spd_w)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(10)
        sl_lbl = QLabel("سرعة حركة الماوس", spd_w)
        sl_lbl.setStyleSheet("color: #F5F5F7; font-size: 12px; font-weight: 500; background: transparent;")
        sl.addWidget(sl_lbl)

        cur_ms = int(self.config.get("mouse", "move_duration_ms", default=140))
        self.speed_val_lbl = QLabel(f"{cur_ms} ms", spd_w)
        self.speed_val_lbl.setStyleSheet("color: rgba(235, 235, 245, 0.65); font-size: 11px; background: transparent;")
        sl.addWidget(self.speed_val_lbl)

        self.speed_slider = QSlider(Qt.Orientation.Horizontal, spd_w)
        self.speed_slider.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.speed_slider.setRange(60, 600)
        self.speed_slider.setValue(max(60, min(600, cur_ms)))
        self.speed_slider.valueChanged.connect(self._on_speed_change)
        self.speed_slider.setStyleSheet(
            "QSlider::groove:horizontal { height: 4px; background: rgba(255, 255, 255, 0.14); border-radius: 2px; }"
            "QSlider::sub-page:horizontal { background: rgba(255, 255, 255, 0.72); border-radius: 2px; }"
            "QSlider::handle:horizontal { background: #F5F5F7; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }"
        )
        sl.addWidget(self.speed_slider, 1)

        test_btn = QPushButton("تجربة", spd_w)
        test_btn.setFixedHeight(30)
        test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        test_btn.setStyleSheet(_GHOST_BTN_STYLE)
        test_btn.clicked.connect(self._test_mouse_glide)
        sl.addWidget(test_btn)

        hud_group.add_row(spd_w, pady=9)

        # Browser Extension Bridge one-click setup row
        ext_w = QWidget()
        ext_w.setStyleSheet("background: transparent; border: none;")
        ex_lay = QHBoxLayout(ext_w)
        ex_lay.setContentsMargins(0, 0, 0, 0)
        ex_lay.setSpacing(8)
        ext_connected = self.bridge.ext_bridge.is_connected()
        self.ext_status_lbl = QLabel(
            "إضافة المتصفح (متصلة)" if ext_connected else "إضافة المتصفح (اختيارية للتحكم السريع)",
            ext_w,
        )
        self.ext_status_lbl.setStyleSheet("color: #F5F5F7; font-size: 12px; font-weight: 500; background: transparent;")
        ex_lay.addWidget(self.ext_status_lbl, 1)
        ext_btn = QPushButton("شرح وتثبيت الإضافة", ext_w)
        ext_btn.setFixedHeight(30)
        ext_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ext_btn.setStyleSheet(_GHOST_BTN_STYLE)
        ext_btn.clicked.connect(self._open_extension_setup)
        ex_lay.addWidget(ext_btn)
        hud_group.add_row(ext_w, pady=9)

        lay.addWidget(hud_group)

        # Group 2: Optional Standalone AI Brain
        ai_group = GlassGroup(page)
        ai_hdr = QWidget()
        ai_hdr.setStyleSheet("background: transparent; border: none;")
        ah_lay = QHBoxLayout(ai_hdr)
        ah_lay.setContentsMargins(0, 0, 0, 0)
        ah_lbl = QLabel("الذكاء المستقل (اختياري للتشغيل من الكبسولة مباشرة)", ai_hdr)
        ah_lbl.setStyleSheet("color: rgba(235, 235, 245, 0.72); font-size: 11px; font-weight: 600; background: transparent;")
        ah_lay.addWidget(ah_lbl)
        ai_group.add_row(ai_hdr, pady=7)

        prov_w = QWidget()
        prov_w.setStyleSheet("background: transparent; border: none;")
        pw_lay = QHBoxLayout(prov_w)
        pw_lay.setContentsMargins(0, 0, 0, 0)
        pw_lay.setSpacing(8)

        cur_prov = str(self.config.get("agent", "provider", default="gemini")).lower()
        self.prov_seg = SegmentedControl(
            [
                ("gemini", "Gemini", None),
                ("openai", "OpenAI", None),
                ("openrouter", "OpenRouter", None),
                ("local", "أوفلاين", None),
            ],
            initial=cur_prov,
            parent=prov_w,
        )
        self.prov_seg.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.prov_seg.changed.connect(self._on_provider_changed)
        pw_lay.addWidget(self.prov_seg, 1)

        self.model_edit = QLineEdit(prov_w)
        self.model_edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.model_edit.setPlaceholderText("Model")
        self.model_edit.setText(str(self.config.get("agent", "model", default="gemini-2.5-flash")))
        self.model_edit.setStyleSheet(_INPUT_STYLE)
        self.model_edit.setFixedWidth(150)
        pw_lay.addWidget(self.model_edit)
        ai_group.add_row(prov_w, pady=7)

        # Base URL row for Offline Local LLMs (Ollama / LM Studio / llama.cpp) or custom endpoints
        url_w = QWidget()
        url_w.setStyleSheet("background: transparent; border: none;")
        ul_lay = QHBoxLayout(url_w)
        ul_lay.setContentsMargins(0, 0, 0, 0)
        ul_lay.setSpacing(8)

        self.baseurl_edit = QLineEdit(url_w)
        self.baseurl_edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.baseurl_edit.setPlaceholderText("Base URL (مثال: http://127.0.0.1:11434/v1 لـ Ollama)")
        self.baseurl_edit.setText(str(self.config.get("agent", "base_url", default="")))
        self.baseurl_edit.setStyleSheet(_INPUT_STYLE)
        ul_lay.addWidget(self.baseurl_edit, 1)

        probe_btn = QPushButton("فحص محلي", url_w)
        probe_btn.setFixedHeight(30)
        probe_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        probe_btn.setToolTip("اكتشاف Ollama أو LM Studio تلقائياً بدون إنترنت")
        probe_btn.setStyleSheet(_GHOST_BTN_STYLE)
        probe_btn.clicked.connect(self._probe_local_llm)
        ul_lay.addWidget(probe_btn)
        ai_group.add_row(url_w, pady=7)

        key_w = QWidget()
        key_w.setStyleSheet("background: transparent; border: none;")
        kw_lay = QHBoxLayout(key_w)
        kw_lay.setContentsMargins(0, 0, 0, 0)
        kw_lay.setSpacing(8)

        self.apikey_edit = QLineEdit(key_w)
        self.apikey_edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.apikey_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.apikey_edit.setPlaceholderText("API Key (اختياري)")
        self.apikey_edit.setText(str(self.config.get("agent", "api_key", default="")))
        self.apikey_edit.setStyleSheet(_INPUT_STYLE)
        kw_lay.addWidget(self.apikey_edit, 1)

        self._key_visible = False
        self.eye_btn = QPushButton(key_w)
        self.eye_btn.setIcon(svg_icon("eye", 14, "#EBEBF5"))
        self.eye_btn.setFixedSize(32, 30)
        self.eye_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.eye_btn.setStyleSheet(_GHOST_BTN_STYLE)
        self.eye_btn.clicked.connect(self._toggle_key_visibility)
        kw_lay.addWidget(self.eye_btn)

        save_ai_btn = QPushButton("حفظ", key_w)
        save_ai_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_ai_btn.setStyleSheet(_PEARL_BTN_STYLE)
        save_ai_btn.clicked.connect(self._save_ai_settings)
        kw_lay.addWidget(save_ai_btn)

        ai_group.add_row(key_w, pady=9)
        lay.addWidget(ai_group)

        # Group 3: Universal MCP Auto-Connector (VS Code Copilot, OpenCode, Cursor, Claude, Windsurf...)
        mcp_group = GlassGroup(page)
        mcp_row = QWidget()
        mcp_row.setStyleSheet("background: transparent; border: none;")
        mr_lay = QHBoxLayout(mcp_row)
        mr_lay.setContentsMargins(0, 0, 0, 0)
        mr_lay.setSpacing(8)

        clients = list_ai_clients()
        conn_cnt = sum(1 for c in clients if c["connected"])
        det_cnt = sum(1 for c in clients if c["detected"])
        self.mcp_clients_lbl = QLabel(
            f"برامج الـ AI (VS Code / OpenCode / Cursor...): {conn_cnt}/{max(1, det_cnt)} متصل",
            mcp_row,
        )
        self.mcp_clients_lbl.setStyleSheet("color: #F5F5F7; font-size: 11.5px; font-weight: 500; background: transparent;")
        mr_lay.addWidget(self.mcp_clients_lbl, 1)

        copy_mcp_btn = QPushButton("نسخ JSON", mcp_row)
        copy_mcp_btn.setFixedHeight(30)
        copy_mcp_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        copy_mcp_btn.setStyleSheet(_GHOST_BTN_STYLE)
        copy_mcp_btn.clicked.connect(self._copy_mcp_json)
        mr_lay.addWidget(copy_mcp_btn)

        connect_all_btn = QPushButton("توصيل الكل", mcp_row)
        connect_all_btn.setFixedHeight(30)
        connect_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        connect_all_btn.setStyleSheet(_PEARL_BTN_STYLE)
        connect_all_btn.clicked.connect(self._connect_all_ai_clients)
        mr_lay.addWidget(connect_all_btn)

        mcp_group.add_row(mcp_row, pady=9)

        # Active AI Switcher row (switch which AI receives tasks from the floating capsule)
        sw_row = QWidget()
        sw_row.setStyleSheet("background: transparent; border: none;")
        sw_lay = QHBoxLayout(sw_row)
        sw_lay.setContentsMargins(0, 0, 0, 0)
        sw_lay.setSpacing(8)
        self.active_ai_lbl = QLabel("المساعد النشط من الكبسولة: تلقائي", sw_row)
        self.active_ai_lbl.setStyleSheet("color: rgba(235, 235, 245, 0.82); font-size: 11.5px; background: transparent;")
        sw_lay.addWidget(self.active_ai_lbl, 1)
        sw_btn = QPushButton("تغيير المساعد (AI) ▾", sw_row)
        sw_btn.setFixedHeight(30)
        sw_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        sw_btn.setStyleSheet(_GHOST_BTN_STYLE)
        sw_btn.clicked.connect(lambda: self.hud._show_ai_switcher_menu(sw_btn))
        sw_lay.addWidget(sw_btn)
        mcp_group.add_row(sw_row, pady=8)
        self._refresh_active_ai_label()

        lay.addWidget(mcp_group)
        lay.addStretch(1)
        scroll.setWidget(page)
        return scroll

    def _build_apps_tab(self) -> QWidget:
        page = QWidget()
        page.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)
        stats = self.app_memory.summary_stats()
        self.mem_summary_lbl = QLabel(f"ذاكرة التطبيقات: {stats['total_apps']} تطبيق متفهرس", page)
        self.mem_summary_lbl.setStyleSheet("color: rgba(235, 235, 245, 0.78); font-size: 12px; font-weight: 600;")
        top.addWidget(self.mem_summary_lbl, 1)

        refresh_btn = QPushButton("  تحديث الفهرس", page)
        refresh_btn.setIcon(svg_icon("refresh", 13, "#F5F5F7"))
        refresh_btn.setIconSize(QSize(13, 13))
        refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        refresh_btn.setStyleSheet(_GHOST_BTN_STYLE)
        refresh_btn.clicked.connect(self._reindex_apps)
        top.addWidget(refresh_btn)
        lay.addLayout(top)

        self.app_search_edit = QLineEdit(page)
        self.app_search_edit.setPlaceholderText("ابحث في التطبيقات المحفوظة (مثال: كروم، vscode، واتساب)...")
        self.app_search_edit.setStyleSheet(_INPUT_STYLE)
        self.app_search_edit.textChanged.connect(self._filter_apps_list)
        lay.addWidget(self.app_search_edit)

        self.apps_list = QListWidget(page)
        self.apps_list.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.apps_list.setStyleSheet(
            "QListWidget { background: rgba(0, 0, 0, 0.24); border: 1px solid rgba(255, 255, 255, 0.09);"
            "border-radius: 11px; padding: 6px; color: #F5F5F7; font-size: 11.5px; outline: none; }"
            "QListWidget::item { padding: 6px 8px; border-radius: 7px; }"
            "QListWidget::item:selected { background: rgba(255, 255, 255, 0.14); color: #FFFFFF; }"
            "QListWidget::item:hover { background: rgba(255, 255, 255, 0.07); }"
            "QScrollBar:vertical { width: 4px; background: transparent; }"
            "QScrollBar::handle:vertical { background: rgba(255, 255, 255, 0.18); border-radius: 2px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
        )
        lay.addWidget(self.apps_list, 1)
        self._filter_apps_list("")

        # Allowlist filter row
        allow_row = QHBoxLayout()
        allow_row.setSpacing(8)
        self.allow_edit = QLineEdit(page)
        self.allow_edit.setPlaceholderText("تقييد البرامج المسموحة (فارغ = مسموح بالكل، افصل بفاصلة)")
        self.allow_edit.setText(", ".join(self.config.get("app_allowlist", default=[])))
        self.allow_edit.setStyleSheet(_INPUT_STYLE)
        allow_row.addWidget(self.allow_edit, 1)

        allow_btn = QPushButton("حفظ", page)
        allow_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        allow_btn.setStyleSheet(_GHOST_BTN_STYLE)
        allow_btn.clicked.connect(self._save_allowlist)
        allow_row.addWidget(allow_btn)
        lay.addLayout(allow_row)

        return page

    def _build_activity_tab(self) -> QWidget:
        page = QWidget()
        page.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(10)

        top = QHBoxLayout()
        lbl = QLabel("سجل الحركات والأوامر المباشرة", page)
        lbl.setStyleSheet("color: rgba(235, 235, 245, 0.78); font-size: 12px; font-weight: 600;")
        top.addWidget(lbl, 1)

        clr_btn = QPushButton("مسح السجل", page)
        clr_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clr_btn.setStyleSheet(_GHOST_BTN_STYLE)
        clr_btn.clicked.connect(self._clear_log)
        top.addWidget(clr_btn)
        lay.addLayout(top)

        self.log_view = QPlainTextEdit(page)
        self.log_view.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(220)
        self.log_view.setStyleSheet(
            "QPlainTextEdit { background: rgba(0, 0, 0, 0.28); border: 1px solid rgba(255, 255, 255, 0.09);"
            "border-radius: 11px; padding: 10px; color: rgba(235, 235, 245, 0.78);"
            "font-family: 'Cascadia Mono', 'Consolas', 'Segoe UI Variable Text'; font-size: 11px; }"
            "QScrollBar:vertical { width: 4px; background: transparent; }"
            "QScrollBar::handle:vertical { background: rgba(255, 255, 255, 0.18); border-radius: 2px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
        )
        lay.addWidget(self.log_view, 1)
        return page

    # ---- Dragging ----
    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 52:
            self._drag_offset = event.globalPosition().toPoint() - self.pos()
            set_acrylic_drag_mode(int(self.winId()), True, tint_abgr=_SETTINGS_TINT_ABGR)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            gp = event.globalPosition().toPoint()
            self.move(gp - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag_offset is not None:
            self._drag_offset = None
            set_acrylic_drag_mode(int(self.winId()), False, tint_abgr=_SETTINGS_TINT_ABGR)
        super().mouseReleaseEvent(event)

    def closeEvent(self, event) -> None:
        if not self._closing and self._tray is not None:
            event.ignore()
            self._hide_to_tray()
        else:
            super().closeEvent(event)

    # ---- Event Handlers & Logic ----
    def _on_tab_changed(self, key: str) -> None:
        idx_map = {"control": 0, "assistant": 1, "apps": 2, "activity": 3}
        self.pages.setCurrentIndex(idx_map.get(key, 0))
        if key == "apps":
            self._filter_apps_list(self.app_search_edit.text())

    def _set_status_pill(self, text: str, dot_col: str, working: bool = False) -> None:
        self.status_lbl.setText(text)
        self.status_dot.set_status(dot_col, working=working)

    def _append_log(self, level: str, msg: str) -> None:
        # Strip noisy leading emoji characters if emitted by older helpers
        clean = str(msg).strip()
        ts = datetime.now().strftime("%H:%M:%S")
        prefix = {"warn": "[!]", "error": "[ERR]", "action": "[ACT]"}.get(level, "[INF]")
        self.log_view.appendPlainText(f"{ts}  {prefix}  {clean}")

    def _clear_log(self) -> None:
        self.log_view.clear()

    def _update_activity(self, text: str) -> None:
        port = self.config.port
        if "Stopped" in text:
            self._set_status_pill("إيقاف طوارئ (F12)", "#FF453A")
        elif "Paused" in text:
            self._set_status_pill("متوقف مؤقتاً", "#FFD60A")
        elif text != "Idle":
            self._set_status_pill(text[:28], "#FFFFFF", working=True)
        else:
            col = "#32D74B" if self.config.mode == "full_control" else ("#FFD60A" if self.config.mode == "view_only" else "#FF453A")
            self._set_status_pill(f"متصل · 127.0.0.1:{port}", col)

    def _set_mode(self, mode: str) -> None:
        self.config.set_mode(mode)
        self.mode_seg.set_current(mode, emit=False)
        if mode != "off":
            self.engine.clear_stop()
            self.engine.set_paused(False)
            self.steering.set_paused(False, "جاهز للأوامر")
            self.agy_runner.on_model_pref_changed()
        else:
            self.engine.trigger_stop(notify=False)
            self.agy_runner.stop(kill_process=True)
            self.standalone_agent.stop()
            self.steering.cancel_pending_question("Control switched to OFF")
            self.overlay.hide_now()
            self.annotator.hide_now()

        self._refresh_tray_checks()
        self.hud.request_refresh()
        col = "#32D74B" if mode == "full_control" else ("#FFD60A" if mode == "view_only" else "#FF453A")
        self._set_status_pill(f"متصل · 127.0.0.1:{self.config.port}", col)
        self._append_log("info", f"Mode switched -> {mode.upper()}")

    def _emergency_stop(self) -> None:
        if self.config.mode == "off" and self.engine._stop_event.is_set():
            return
        self.config.set_mode("off")
        self.mode_seg.set_current("off", emit=False)
        self.engine.trigger_stop(notify=False)
        self.agy_runner.stop(kill_process=True)
        self.cli_runner.stop()
        self.standalone_agent.stop()
        self.steering.cancel_pending_question("Emergency Stop (F12)")
        self.overlay.hide_now()
        self.annotator.hide_now()
        self._refresh_tray_checks()
        self.hud.request_refresh()
        self._set_status_pill("إيقاف طوارئ (F12)", "#FF453A")
        self._append_log("warn", "EMERGENCY STOP (F12) — Control locked to OFF.")

    def _on_perm_change(self, key: str, val: bool) -> None:
        self.config.set(val, "permissions", key)
        self._append_log("info", f"Permission {key} -> {'ON' if val else 'OFF'}")

    def _on_startup_toggled(self, val: bool) -> None:
        try:
            self._startup_on = set_startup_enabled(val)
            self._append_log("info", f"Run at Windows startup -> {'ON' if self._startup_on else 'OFF'}")
        except Exception as exc:
            self._append_log("error", f"Startup toggle failed: {exc}")

    def _on_hud_enable_change(self, val: bool) -> None:
        self.config.set(val, "hud", "enabled")
        self.hud.set_enabled(val)

    def _on_speed_change(self, ms: int) -> None:
        self.speed_val_lbl.setText(f"{ms} ms")
        self.config.set(ms, "mouse", "move_duration_ms")

    def _test_mouse_glide(self) -> None:
        def _worker() -> None:
            try:
                sx, sy = get_cursor_pos()
                dur = int(self.config.get("mouse", "move_duration_ms", default=140))
                self.engine.move_mouse(sx + 160, sy - 60, smooth=True, duration_ms=dur)
                self.overlay.notify_click(sx + 160, sy - 60, "left")
                self.annotator.show_annotation(sx + 160, sy - 60, label="Pilot Target", duration_ms=1400)
                time.sleep(0.22)
                self.engine.move_mouse(sx, sy, smooth=True, duration_ms=dur)
                self._log_sig.emit("action", "Tested smooth Pilot glide & target highlight")
            except Exception as exc:
                self._log_sig.emit("error", f"Mouse test failed: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_provider_changed(self, prov: str) -> None:
        self.config.set(prov, "agent", "provider")
        default_models = {
            "gemini": "gemini-2.5-flash",
            "openai": "gpt-4o-mini",
            "openrouter": "google/gemini-2.5-flash",
            "local": "qwen2.5:7b",
        }
        m = default_models.get(prov, "gemini-2.5-flash")
        self.model_edit.setText(m)
        self.config.set(m, "agent", "model")
        if prov == "local" and not self.baseurl_edit.text().strip():
            self.baseurl_edit.setText("http://127.0.0.1:11434/v1")
            self.config.set("http://127.0.0.1:11434/v1", "agent", "base_url")
        self.hud.request_refresh()

    def _probe_local_llm(self) -> None:
        res = probe_local_llm_servers()
        if res.get("ok"):
            self.prov_seg.set_current("local", emit=False)
            self.config.set("local", "agent", "provider")
            base_url = str(res["base_url"])
            self.baseurl_edit.setText(base_url)
            self.config.set(base_url, "agent", "base_url")
            models = res.get("models") or []
            if models:
                self.model_edit.setText(models[0])
                self.config.set(models[0], "agent", "model")
            self.hud.request_refresh()
            self._append_log("info", f"Detected local LLM: {res['server']} ({base_url}), models={models[:4]}")
        else:
            self._append_log("warn", str(res.get("error", "No local LLM server found")))

    def _connect_all_ai_clients(self) -> None:
        res = connect_all_detected_clients()
        clients = list_ai_clients()
        conn_cnt = sum(1 for c in clients if c["connected"])
        det_cnt = sum(1 for c in clients if c["detected"])
        self.mcp_clients_lbl.setText(
            f"برامج الـ AI (VS Code / OpenCode / Cursor...): {conn_cnt}/{max(1, det_cnt)} متصل"
        )
        names = ", ".join(res.get("connected") or [])
        self._append_log("info", f"Connected MCP to {res.get('count', 0)} AI apps: {names or 'none detected'}")

    def _copy_mcp_json(self) -> None:
        from .commands import clipboard_set

        clipboard_set(get_universal_mcp_snippet())
        self._append_log("info", "Copied universal MCP JSON config to clipboard")

    def _toggle_key_visibility(self) -> None:
        self._key_visible = not self._key_visible
        self.apikey_edit.setEchoMode(QLineEdit.EchoMode.Normal if self._key_visible else QLineEdit.EchoMode.Password)
        self.eye_btn.setIcon(svg_icon("eye_off" if self._key_visible else "eye", 14, "#EBEBF5"))

    def _save_ai_settings(self) -> None:
        model = self.model_edit.text().strip() or "gemini-2.5-flash"
        key = self.apikey_edit.text().strip()
        base_url = self.baseurl_edit.text().strip()
        self.config.set(model, "agent", "model")
        self.config.set(key, "agent", "api_key")
        self.config.set(base_url, "agent", "base_url")
        self.hud.request_refresh()
        self._append_log("info", f"AI settings saved (provider={self.config.get('agent', 'provider')}, model={model})")

    def _reindex_apps(self) -> None:
        def _worker() -> None:
            stats = self.app_memory.refresh_index_sync()
            if not self._closing:
                self._mem_updated_sig.emit(stats)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_mem_refreshed(self, stats: dict) -> None:
        self.mem_summary_lbl.setText(f"ذاكرة التطبيقات: {stats['total_apps']} تطبيق متفهرس")
        self._filter_apps_list(self.app_search_edit.text())
        self._append_log("info", f"AppMemory re-indexed: {stats['total_apps']} apps")

    def _filter_apps_list(self, query: str) -> None:
        res = self.app_memory.find_app(query.strip(), limit=40)
        matches = res.get("matches", [])
        self.apps_list.clear()
        for app in matches:
            name = str(app.get("name") or app.get("key") or "")
            exe = str(app.get("exe_path") or app.get("lnk_path") or "")
            text = f"{name}    —    {exe}" if exe else name
            self.apps_list.addItem(QListWidgetItem(text))

    def _save_allowlist(self) -> None:
        raw = self.allow_edit.text().strip()
        items = [x.strip() for x in raw.split(",") if x.strip()]
        self.config.set(items, "app_allowlist")
        self._append_log("info", f"Allowlist updated ({len(items)} items)" if items else "Allowlist cleared (all apps permitted)")

    def _refresh_pin_btn(self) -> None:
        self.pin_btn.setIcon(svg_icon("pin", 14, "#FFFFFF" if self._pinned else "#A1A1AA"))
        bg = "rgba(255, 255, 255, 0.16)" if self._pinned else "transparent"
        self.pin_btn.setStyleSheet(
            f"QPushButton {{ background: {bg}; border: none; border-radius: 7px; }}"
            f"QPushButton:hover {{ background: rgba(255, 255, 255, 0.14); }}"
        )

    def _toggle_language(self) -> None:
        import subprocess

        new_lang = "en" if self._lang == "ar" else "ar"
        self.config.set(new_lang, "ui", "language")
        # Relaunch cleanly so every tab, tray item, and RTL/LTR direction updates immediately
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        if getattr(sys, "frozen", False):
            cmd = [sys.executable]
        else:
            cmd = [sys.executable, str(os.path.abspath(sys.argv[0]))]
        subprocess.Popen(cmd, creationflags=creation_flags, close_fds=True)
        QTimer.singleShot(150, self._quit_app)

    def _toggle_pin(self) -> None:
        self._pinned = not self._pinned
        self.config.set(self._pinned, "ui", "always_on_top")
        self._refresh_pin_btn()
        was_vis = self.isVisible()
        self._apply_window_flags()
        if was_vis:
            self._acrylic_ready = False
            self.show()

    def _list_available_ai_backends(self) -> list[dict[str, Any]]:
        selected = str(self.config.get("agent", "active_backend", default="auto") or "auto").strip().lower()
        items: list[dict[str, Any]] = [
            {
                "id": "auto",
                "badge": "AUTO",
                "label": "تلقائي (أفضل مساعد متاح)",
                "available": True,
                "active": selected == "auto",
            }
        ]
        if self.agy_runner.is_available() or self.bridge.is_antigravity_connected():
            items.append(
                {
                    "id": "agy",
                    "badge": "AGY",
                    "label": "Antigravity (في الخلفية)",
                    "available": True,
                    "active": selected == "agy",
                }
            )
        for cli in detect_installed_cli_backends():
            items.append(
                {
                    "id": cli["id"],
                    "badge": cli["badge"],
                    "label": f"{cli['label']} (في الخلفية)",
                    "available": True,
                    "active": selected == cli["id"],
                }
            )
        prov = str(self.config.get("agent", "provider", default="gemini")).strip().lower()
        if prov == "local" and self.standalone_agent.is_configured():
            items.append(
                {
                    "id": "local",
                    "badge": "LOC",
                    "label": "أوفلاين محلي (Ollama / LM Studio)",
                    "available": True,
                    "active": selected == "local",
                }
            )
        elif self.standalone_agent.is_configured():
            items.append(
                {
                    "id": "api",
                    "badge": "API",
                    "label": f"API مباشر ({prov.upper()})",
                    "available": True,
                    "active": selected == "api",
                }
            )
        return items

    def _select_ai_backend(self, backend_id: str) -> None:
        bid = str(backend_id or "auto").strip().lower()
        self.config.set(bid, "agent", "active_backend")
        self._refresh_active_ai_label()
        self.hud.request_refresh()
        badge, app_name, _ = self._get_active_runtime_info()
        self._append_log("info", f"Switched active AI backend to: {app_name} ({badge})")

    def _refresh_active_ai_label(self) -> None:
        if not hasattr(self, "active_ai_lbl"):
            return
        _badge, app_name, model_name = self._get_active_runtime_info()
        sel = str(self.config.get("agent", "active_backend", default="auto") or "auto").strip().lower()
        prefix = "تلقائي ← " if sel == "auto" else ""
        tail = f" · {model_name}" if model_name else ""
        self.active_ai_lbl.setText(f"المساعد النشط من الكبسولة: {prefix}{app_name}{tail}")

    def _get_active_runtime_info(self) -> tuple[str, str, str]:
        """Return (short_badge, active_app_name, active_model_name) for the capsule runtime indicator."""
        ext_client = self.bridge.get_active_mcp_client(within_s=90.0)
        if ext_client:
            return ("MCP", ext_client, "MCP")

        selected = str(self.config.get("agent", "active_backend", default="auto") or "auto").strip().lower()
        prov = str(self.config.get("agent", "provider", default="gemini")).strip().lower()
        model = str(self.config.get("agent", "model", default="")).strip()

        if selected != "auto":
            if selected == "agy" and (self.agy_runner.is_available() or self.bridge.is_antigravity_connected()):
                return ("AGY", "Antigravity CLI", self.agy_runner.get_active_model_label())
            cli_info = self.cli_runner.get_backend_info(selected)
            if cli_info and self.cli_runner.is_backend_available(selected):
                return (cli_info[0], cli_info[1], "Headless")
            if selected == "local" and self.standalone_agent.is_configured():
                base = str(self.config.get("agent", "base_url", default="")).strip()
                app_name = "Ollama" if ":11434" in base else ("LM Studio" if ":1234" in base else "Offline LLM")
                return ("LOC", app_name, model or "local")
            if selected == "api" and self.standalone_agent.is_configured():
                app_map = {"gemini": "Gemini API", "openai": "OpenAI API", "openrouter": "OpenRouter"}
                return ("API", app_map.get(prov, prov.upper()), model or "default")

        if prov == "local" and self.standalone_agent.is_configured():
            base = str(self.config.get("agent", "base_url", default="")).strip()
            app_name = "Ollama" if ":11434" in base else ("LM Studio" if ":1234" in base else "Offline LLM")
            return ("LOC", app_name, model or "local")

        if self.agy_runner.is_available():
            return ("AGY", "Antigravity CLI", self.agy_runner.get_active_model_label())

        installed_clis = detect_installed_cli_backends()
        if installed_clis:
            first = installed_clis[0]
            return (first["badge"], first["label"], "Headless")

        if self.bridge.is_antigravity_connected():
            tier = str(self.config.get("agent", "agy_model", default="auto")).strip()
            return ("AGY", "Antigravity IDE", tier)

        if self.standalone_agent.is_configured():
            app_map = {"gemini": "Gemini API", "openai": "OpenAI API", "openrouter": "OpenRouter"}
            return ("API", app_map.get(prov, prov.upper()), model or "default")

        return ("MCP", "MCP Server", "Waiting for AI client")

    def _on_quota_mode_changed(self, v: str) -> None:
        self.config.set(v, "agent", "agy_model")
        self.agy_runner.on_model_pref_changed()
        self.hud.request_refresh()

    def _open_extension_setup(self) -> None:
        import subprocess
        from .commands import clipboard_set

        ext_dir = EXTENSION_DIR
        ext_connected = self.bridge.ext_bridge.is_connected()

        dlg = QDialog(self)
        dlg.setWindowTitle("تثبيت إضافة المتصفح — Auton")
        dlg.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        dlg.setMinimumWidth(500)
        dlg.setStyleSheet(
            "QDialog { background: #191a1f; color: #F5F5F7; }"
            "QLabel { color: #F5F5F7; background: transparent; }"
        )
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)

        status_txt = "الحالة الآن: الإضافة متصلة وتعمل بنجاح ✓" if ext_connected else "الحالة الآن: غير متصلة بعد — اتبع الـ 4 خطوات السهلة دي:"
        status_col = "#30D158" if ext_connected else "#FFD60A"
        st_lbl = QLabel(status_txt, dlg)
        st_lbl.setStyleSheet(f"color: {status_col}; font-size: 12.5px; font-weight: 600;")
        lay.addWidget(st_lbl)

        steps_card = QFrame(dlg)
        steps_card.setStyleSheet(
            "QFrame { background: rgba(255, 255, 255, 0.05); border: 1px solid rgba(255, 255, 255, 0.10);"
            "border-radius: 12px; }"
        )
        sc_lay = QVBoxLayout(steps_card)
        sc_lay.setContentsMargins(14, 12, 14, 12)
        sc_lay.setSpacing(8)

        steps = [
            "1. افتح صفحة الإضافات في متصفحك (Chrome أو Brave أو Edge) — تقدر تنسخ الرابط من الأزرار تحت وتلصقه في شريط العنوان.",
            "2. فعّل خيار «وضع المطوّر / Developer mode» من الزاوية العلوية في صفحة الإضافات.",
            "3. اضغط «فتح مجلد الإضافة» تحت، وبعدين في المتصفح اضغط «تحميل إضافة غير مضغوطة / Load unpacked» واختار مجلد extension (أو اسحب المجلد وارميه مباشرة جوه الصفحة).",
            "4. هتظهر الإضافة باسم Auton Browser Bridge وعليها علامة ON الخضراء وتتصل تلقائياً بدون أي إعدادات إضافية!",
        ]
        for s in steps:
            lbl = QLabel(s, steps_card)
            lbl.setWordWrap(True)
            lbl.setStyleSheet("color: rgba(245, 245, 247, 0.90); font-size: 11.5px; line-height: 1.5; border: none;")
            sc_lay.addWidget(lbl)
        lay.addWidget(steps_card)

        # Quick copy browser URLs
        br_row = QHBoxLayout()
        br_row.setSpacing(8)
        msg_lbl = QLabel("", dlg)
        msg_lbl.setStyleSheet("color: #30D158; font-size: 11px;")

        def _copy_url(u: str, name: str) -> None:
            try:
                clipboard_set(u)
                msg_lbl.setText(f"تم نسخ رابط {name}: {u} — الصقه في شريط عنوان المتصفح")
            except Exception:
                pass

        for bname, burl in [
            ("نسخ رابط Chrome", "chrome://extensions"),
            ("نسخ رابط Brave", "brave://extensions"),
            ("نسخ رابط Edge", "edge://extensions"),
        ]:
            b = QPushButton(bname, dlg)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(_GHOST_BTN_STYLE)
            b.clicked.connect(lambda _c=False, u=burl, n=bname: _copy_url(u, n))
            br_row.addWidget(b)
        lay.addLayout(br_row)

        # Extension folder path display
        path_edit = QLineEdit(str(ext_dir), dlg)
        path_edit.setReadOnly(True)
        path_edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        path_edit.setStyleSheet(_INPUT_STYLE)
        lay.addWidget(path_edit)

        lay.addWidget(msg_lbl)

        # Action buttons
        act_row = QHBoxLayout()
        act_row.setSpacing(8)

        open_btn = QPushButton("فتح مجلد الإضافة (extension)", dlg)
        open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_btn.setStyleSheet(_PEARL_BTN_STYLE)

        def _open_folder() -> None:
            if ext_dir.exists():
                try:
                    clipboard_set(str(ext_dir))
                except Exception:
                    pass
                try:
                    subprocess.Popen(["explorer.exe", str(ext_dir)], creationflags=subprocess.CREATE_NO_WINDOW)
                    msg_lbl.setText("تم فتح مجلد الإضافة ونسخ مساره في الحافظة ✓")
                except Exception:
                    pass

        open_btn.clicked.connect(_open_folder)
        act_row.addWidget(open_btn)

        copy_path_btn = QPushButton("نسخ المسار", dlg)
        copy_path_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        copy_path_btn.setStyleSheet(_GHOST_BTN_STYLE)
        copy_path_btn.clicked.connect(lambda: _copy_url(str(ext_dir), "المجلد"))
        act_row.addWidget(copy_path_btn)

        act_row.addStretch(1)

        close_btn = QPushButton("إغلاق", dlg)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(_GHOST_BTN_STYLE)
        close_btn.clicked.connect(dlg.accept)
        act_row.addWidget(close_btn)

        lay.addLayout(act_row)
        dlg.exec()

    def _on_voice_transcript(self, text: str) -> None:
        clean = str(text or "").strip()
        if not clean:
            return
        self.hud.expand(focus_input=False)
        self._on_hud_submit(clean)

    def _on_hud_submit(self, text: str, images: list[str] | None = None) -> None:
        try:
            self._on_hud_submit_inner(text, images)
        except Exception as exc:
            self._append_log("error", f"HUD submit error: {exc}")
            self.steering.add_timeline("warn", f"حدث خطأ أثناء إرسال الأمر: {exc}")
            self.steering.set_status("idle", step="جاهز للأوامر")

    def _on_hud_submit_inner(self, text: str, images: list[str] | None = None) -> None:
        imgs = [str(p).strip() for p in (images or []) if str(p).strip()]
        if self.config.mode == "off":
            self.steering.add_timeline("warn", "وضع التحكم متوقف حالياً. فعّل (تحكم كامل) أو (مشاهدة فقط) أولاً.")
            self.hud.expand(focus_input=False)
            return

        if self.steering.has_pending_question():
            self.steering.submit_answer(text or "[صورة مرفقة]")
            self._append_log("info", f"HUD Answer: {text}")
            return

        if (
            self.agy_runner.is_running
            or self.cli_runner.is_running
            or self.standalone_agent.is_running
            or self.bridge.is_external_mcp_working()
        ):
            msg = text.strip() or "افحص الصورة المرفقة."
            if imgs:
                img_lines = "\n".join(
                    f"[صورة مرفقة من المستخدم — افتحها بأداة read_file]: {p}"
                    for p in imgs
                )
                msg = f"{msg}\n{img_lines}"
            self.steering.push_user_message(msg)
            self._append_log("info", f"Live steering queued: {text[:50]}")
            return

        selected = str(self.config.get("agent", "active_backend", default="auto") or "auto").strip().lower()

        # Respect explicit user-selected AI backend first
        if selected != "auto":
            if selected == "agy":
                if self.agy_runner.is_available():
                    self.agy_runner.start_task(text, images=imgs)
                    return
                if self.bridge.is_antigravity_connected():
                    payload = text
                    if imgs:
                        payload = (text or "افحص الصورة المرفقة.") + "\n" + "\n".join(f"[صورة مرفقة]: {p}" for p in imgs)
                    self.bridge.start_antigravity_task(payload)
                    return
            elif self.cli_runner.is_backend_available(selected):
                self.cli_runner.start_task(selected, text, images=imgs)
                return
            elif selected in ("local", "api") and self.standalone_agent.is_configured():
                self.standalone_agent.start_task(text or "افحص الصورة المرفقة.")
                return

        if (
            str(self.config.get("agent", "provider", default="")).strip().lower() == "local"
            and self.standalone_agent.is_configured()
        ):
            self.standalone_agent.start_task(text or "افحص الصورة المرفقة.")
            self._append_log("action", f"Offline Local LLM started: {(text or '[image]')[:50]}")
            return

        if self.agy_runner.is_available():
            self.agy_runner.start_task(text, images=imgs)
            self._append_log("action", f"Antigravity headless task started: {(text or '[image]')[:50]}")
            return

        installed_clis = detect_installed_cli_backends()
        if installed_clis:
            first_cli = installed_clis[0]["id"]
            self.cli_runner.start_task(first_cli, text, images=imgs)
            return

        if self.bridge.is_antigravity_connected():
            payload = text
            if imgs:
                payload = (text or "افحص الصورة المرفقة.") + "\n" + "\n".join(f"[صورة مرفقة]: {p}" for p in imgs)
            self.bridge.start_antigravity_task(payload)
            self._append_log("action", f"Antigravity task started from capsule: {(text or '[image]')[:50]}")
            return

        if self.standalone_agent.is_configured():
            self.standalone_agent.start_task(text or "افحص الصورة المرفقة.")
            self._append_log("action", f"Standalone AI started: {(text or '[image]')[:50]}")
            return

        self.steering.push_user_message(text)
        self.steering.add_timeline(
            "agent",
            "تم حفظ رسالتك. للتشغيل المباشر من الكبسولة اختار مساعد (OpenCode / Antigravity / Claude / Ollama أو API Key) من تبويب المساعد.",
        )
        self._append_log("info", f"Steering queued: {text}")

    def _toggle_pause(self) -> None:
        now_paused = not self.steering.is_paused()
        self.engine.set_paused(now_paused)
        self.steering.set_paused(now_paused, "متوقف مؤقتاً" if now_paused else "تم الاستئناف")
        self._append_log("warn" if now_paused else "info", "Automation PAUSED" if now_paused else "Automation RESUMED")

    def _on_user_takeover_main(self, reason: str) -> None:
        self.steering.set_paused(True, f"تحكم يدوي — {reason}")
        self.steering.add_timeline("warn", "تم الإيقاف مؤقتاً لأنك حركت الماوس. اضغط استئناف عند الرغبة.")
        self.hud.expand(focus_input=False)
        self._set_status_pill("متوقف مؤقتاً", "#FFD60A")

    def _confirm_threadsafe(self, title: str, message: str) -> bool:
        ev = threading.Event()
        box = {"approved": False}
        self._confirm_sig.emit(title, message, box, ev)
        ev.wait(timeout=22.0)
        return bool(box["approved"])

    def _show_confirm_dialog_main(self, title: str, message: str, box: dict, ev: threading.Event) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        dlg.setStyleSheet("QDialog { background: #1c1c20; color: #F5F5F7; }")
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(14)
        lbl = QLabel(message, dlg)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color: #F5F5F7; font-size: 12px;")
        lay.addWidget(lbl)

        btns = QHBoxLayout()
        deny = QPushButton("رفض", dlg)
        deny.setStyleSheet(_GHOST_BTN_STYLE)
        deny.clicked.connect(dlg.reject)
        allow = QPushButton("سماح", dlg)
        allow.setStyleSheet(_PEARL_BTN_STYLE)
        allow.clicked.connect(dlg.accept)
        btns.addWidget(deny)
        btns.addWidget(allow)
        lay.addLayout(btns)

        QTimer.singleShot(20000, dlg.reject)
        box["approved"] = dlg.exec() == QDialog.DialogCode.Accepted
        ev.set()

    # ---- Hotkeys & System Tray ----
    def _start_global_hotkey(self) -> None:
        def _hotkey_loop() -> None:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            self._hotkey_tid = int(kernel32.GetCurrentThreadId())
            reg_space = bool(user32.RegisterHotKey(None, 1, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_SPACE))
            reg_guide = bool(user32.RegisterHotKey(None, 2, MOD_ALT | MOD_NOREPEAT, 0x47))  # Alt+G
            if not reg_space and not reg_guide:
                return
            msg = wt.MSG()
            try:
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    if msg.message == WM_HOTKEY and not self._closing:
                        if msg.wParam == 1:
                            self._hotkey_toggle_sig.emit()
                        elif msg.wParam == 2:
                            self.steering.toggle_interaction_mode()
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
            finally:
                if reg_space:
                    user32.UnregisterHotKey(None, 1)
                if reg_guide:
                    user32.UnregisterHotKey(None, 2)

        threading.Thread(target=_hotkey_loop, name="PilotHotkey", daemon=True).start()

    def _save_recent_workflow(self) -> None:
        ts = time.strftime("%H%M%S")
        res = self.bridge.skills.save_skill(name=f"workflow_{ts}", use_recent_trace=True)
        if res.get("ok"):
            self.steering.add_timeline(
                "agent",
                f"تم حفظ Workflow ({res['id']}) بـ {res['step_count']} خطوات للتشغيل الفوري بدون توكنز.",
            )
            self.bridge.skills.clear_trace()
        else:
            self.steering.add_timeline("warn", str(res.get("error", "لا توجد خطوات كافية للحفظ.")))

    def _on_guide_event(self, kind: str, message: str) -> None:
        if kind == "occluded":
            self.steering.set_status("paused", step=message, source="guide")
        elif kind == "resumed":
            self.steering.set_status("working", step=message, source="guide")
        elif kind == "step_done":
            self.steering.add_timeline("agent", message)
            self.steering.set_status("done", step=message, source="guide")
            self.bridge._schedule_idle_reset(delay_s=4.5)

    def _poll_hotkeys(self) -> None:
        if self._closing:
            return
        now = time.monotonic()

        f12_down = is_f12_pressed()
        if f12_down and not self._f12_was_down:
            if self.config.mode != "off":
                self._emergency_stop()
        self._f12_was_down = f12_down

        esc_down = is_esc_pressed()
        if esc_down and not self._esc_was_down:
            if (now - self._last_esc_ts) <= 0.45:
                self._last_esc_ts = 0.0
                if (
                    self.bridge.is_recently_active(within_s=45.0)
                    or self.agy_runner.is_running
                    or self.standalone_agent.is_running
                    or self.engine.is_paused()
                ):
                    self._toggle_pause()
                    self.hud.expand(focus_input=False)
            else:
                self._last_esc_ts = now
        self._esc_was_down = esc_down

    def _setup_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self._tray = None
            return
        self._tray = QSystemTrayIcon(QIcon(str(self._icon_ico_path)), self)
        self._tray.setToolTip("Auton")

        menu = QMenu()
        menu.setStyleSheet(
            "QMenu { background: #1d1d21; color: #F5F5F7; border: 1px solid rgba(255, 255, 255, 0.14);"
            "border-radius: 10px; padding: 5px; font-size: 12px; }"
            "QMenu::item { padding: 6px 18px; border-radius: 6px; }"
            "QMenu::item:selected { background: rgba(255, 255, 255, 0.14); }"
            "QMenu::separator { height: 1px; background: rgba(255, 255, 255, 0.10); margin: 4px 8px; }"
        )

        act_open = menu.addAction(t("tray_open", self._lang))
        act_open.triggered.connect(self._show_from_tray)

        act_hud = menu.addAction(t("tray_hud", self._lang))
        act_hud.triggered.connect(self.hud.toggle)

        act_pause = menu.addAction(t("tray_pause", self._lang))
        act_pause.triggered.connect(self._toggle_pause)

        menu.addSeparator()

        self._tray_mode_actions: dict[str, QAction] = {}
        for mkey, mlabel in [
            ("full_control", t("mode_full", self._lang)),
            ("view_only", t("mode_view", self._lang)),
            ("off", t("mode_off", self._lang)),
        ]:
            a = menu.addAction(mlabel)
            a.setCheckable(True)
            a.triggered.connect(lambda _c=False, m=mkey: self._set_mode(m))
            self._tray_mode_actions[mkey] = a
        self._refresh_tray_checks()

        menu.addSeparator()
        act_check_upd = menu.addAction(t("tray_updates", self._lang))
        act_check_upd.triggered.connect(self._check_updates_from_tray)

        act_stop = menu.addAction(t("tray_stop", self._lang))
        act_stop.triggered.connect(self._emergency_stop)

        act_quit = menu.addAction(t("tray_quit", self._lang))
        act_quit.triggered.connect(self._quit_app)

        self._tray.setContextMenu(menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.messageClicked.connect(self._show_from_tray)
        self._tray.show()

    def _refresh_tray_checks(self) -> None:
        cur = self.config.mode
        for k, act in getattr(self, "_tray_mode_actions", {}).items():
            act.setChecked(k == cur)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self._show_from_tray()

    def _check_updates_from_tray(self) -> None:
        self._show_from_tray()
        self.tab_seg.set_value("control")
        self.updater.check_now()

    def _on_auto_update_toggled(self, enabled: bool) -> None:
        self.config.set(bool(enabled), "updates", "auto_check")
        self.config.set(bool(enabled), "updates", "auto_download")
        self.config.set(bool(enabled), "updates", "auto_apply_on_exit")

    def _on_telemetry_toggled(self, enabled: bool) -> None:
        self.config.set(bool(enabled), "updates", "telemetry_enabled")

    def _on_update_status(self, state: str, message: str) -> None:
        self.upd_status_lbl.setText(message)
        if state == "checking":
            self.upd_action_btn.setEnabled(False)
            self.upd_action_btn.setText("  جاري الفحص...")
        elif state == "downloading":
            self.upd_action_btn.setEnabled(False)
            self.upd_action_btn.setText("  جاري التحميل...")
            self.upd_progress.show()
            self.update_banner_lbl.setText(message)
            self.update_banner_btn.setEnabled(False)
            self.update_banner_btn.setText("جاري التحميل...")
            self.update_banner.show()
        elif state == "ready":
            self.upd_progress.setValue(100)
            self.upd_progress.hide()
            self.upd_action_btn.setEnabled(True)
            self.upd_action_btn.setIcon(svg_icon("download", 13, "#30D158"))
            self.upd_action_btn.setText("  تحديث الآن")
            self.upd_action_btn.setStyleSheet(
                "QPushButton { background: rgba(48, 209, 88, 0.22); color: #F5F5F7;"
                "border: 1px solid rgba(48, 209, 88, 0.55); border-radius: 8px;"
                "padding: 5px 11px; font-size: 11px; font-weight: 600; }"
                "QPushButton:hover { background: rgba(48, 209, 88, 0.34); }"
            )
            self.update_banner_lbl.setText(message)
            self.update_banner_btn.setEnabled(True)
            self.update_banner_btn.setText("تثبيت وإعادة تشغيل")
            self.update_banner.show()
        elif state == "available":
            self.upd_action_btn.setEnabled(True)
            self.upd_action_btn.setIcon(svg_icon("download", 13, "#F5F5F7"))
            self.upd_action_btn.setText("  تحميل التحديث")
            self.update_banner_lbl.setText(message)
            self.update_banner_btn.setEnabled(True)
            self.update_banner_btn.setText("تحميل الآن")
            self.update_banner.show()
        else:
            self.upd_progress.hide()
            self.upd_action_btn.setEnabled(True)
            self.upd_action_btn.setIcon(svg_icon("refresh", 13, "#F5F5F7"))
            self.upd_action_btn.setText("  فحص التحديثات")

    def _on_update_available(self, release: dict[str, Any]) -> None:
        ver = str(release.get("latest_version") or "")
        self._append_log("info", f"Update available: v{ver}")

    def _on_update_progress(self, downloaded: int, total: int) -> None:
        if total > 0:
            pct = max(0, min(100, int(downloaded * 100 / total)))
            self.upd_progress.setRange(0, 100)
            self.upd_progress.setValue(pct)
            mb_done = downloaded / (1024 * 1024)
            mb_tot = total / (1024 * 1024)
            txt = f"جاري تحميل التحديث... {pct}% ({mb_done:.1f} / {mb_tot:.1f} MB)"
            self.upd_status_lbl.setText(txt)
            self.update_banner_lbl.setText(txt)
        else:
            self.upd_progress.setRange(0, 0)

    def _on_update_ready(self, info: dict[str, Any]) -> None:
        rel = info.get("release") or {}
        ver = str(rel.get("latest_version") or "")
        notes = str(rel.get("release_notes") or "").strip()
        self._append_log("info", f"Update v{ver} downloaded and verified — ready to install")
        if self._tray is not None and not self.isVisible():
            body = f"الإصدار الجديد v{ver} جاهز للتثبيت بضغطة واحدة."
            if notes:
                first_line = notes.splitlines()[0][:90]
                body += f"\n{first_line}"
            self._tray.showMessage(
                "تحديث جديد لـ Auton",
                body,
                QSystemTrayIcon.MessageIcon.Information,
                6000,
            )

    def _on_update_action_clicked(self) -> None:
        if self.updater.has_ready_update():
            self._applying_update = True
            started, msg = self.updater.apply_update(relaunch=True)
            self.upd_status_lbl.setText(msg)
            if started:
                QTimer.singleShot(150, self._quit_app)
            else:
                self._applying_update = False
        elif self.updater.latest_release is not None:
            self.updater.download_now()
        else:
            self.updater.check_now()

    def _hide_to_tray(self) -> None:
        if self._tray is not None:
            self.hide()
            self._append_log("info", "Minimized to System Tray (Pilot capsule & bridge stay active)")
        else:
            self._quit_app()

    def _show_from_tray(self) -> None:
        self._acrylic_ready = False
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if bool(self.config.get("hud", "enabled", default=True)) and (self.hud._hidden or not self.hud.isVisible()):
            self.hud.set_enabled(True)

    def _quit_app(self) -> None:
        self._closing = True
        self._poll_timer.stop()
        if (
            not self._applying_update
            and self.updater.has_ready_update()
            and bool(self.config.get("updates", "auto_apply_on_exit", default=True))
        ):
            self._applying_update = True
            self.updater.apply_update(relaunch=False)
        self.updater.stop()
        self.engine.trigger_stop(notify=False)
        self.agy_runner.stop(kill_process=True)
        self.cli_runner.stop()
        self.standalone_agent.stop()
        self.voice_live.stop()
        self.steering.cancel_pending_question("Application exiting")
        self.bridge.stop()
        shutdown_uia_worker()
        if self._hotkey_tid:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._hotkey_tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._tray is not None:
            self._tray.hide()
        self.overlay.close()
        self.annotator.close()
        self.hud.close()
        self.close()
        QApplication.quit()


def _notify_existing_instance(show_ui: bool) -> bool:
    cfg = ConfigManager()
    action = "show_ui" if show_ui else "status"
    url = f"http://127.0.0.1:{cfg.port}/action"
    payload = json.dumps({"action": action, "params": {}}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Antigravity-Token": cfg.auth_token,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=1.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def main() -> None:
    start_minimized = "--minimized" in sys.argv or "-m" in sys.argv
    if _notify_existing_instance(show_ui=not start_minimized):
        return

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    font = QFont()
    font.setFamilies(["Segoe UI Variable Text", "Dubai", "Segoe UI"])
    font.setPointSize(10)
    app.setFont(font)

    win = PilotSettingsWindow(start_minimized=start_minimized)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
