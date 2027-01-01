from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import html
import os
import re
import time
from pathlib import Path
from typing import Any, Callable

from PyQt6.QtCore import QEasingCurve, QPoint, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QKeySequence, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .commands import clipboard_get
from .config import SCREENSHOT_DIR, ConfigManager
from .i18n import get_lang, t
from .icons_svg import svg_icon, svg_pixmap
from .steering import SteeringBroker
from .win_acrylic import enable_acrylic, make_tool_window, set_acrylic_drag_mode

_URL_RE = re.compile(r"(https?://[^\s<>'\"\)\]]+)")
_HUD_TINT_ABGR = 0x961D1A19  # ~59% opacity neutral smoked glass

_user32 = ctypes.windll.user32
_HWND_TOPMOST = ctypes.c_void_p(-1)
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010
_MONITOR_DEFAULTTONEAREST = 2
_DESKTOP_CLASSES = frozenset({"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "DV2ControlHost"})


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", wt.RECT),
        ("rcWork", wt.RECT),
        ("dwFlags", wt.DWORD),
    ]


def _query_taskbar_free_gaps(dpr: float) -> tuple[tuple[int, int] | None, tuple[int, int] | None]:
    """Return ((left_gap_start, left_gap_end), (right_gap_start, right_gap_end)) in logical pixels.

    Uses Win32 child window rects of Shell_TrayWnd (Start, MSTaskListWClass, TrayNotifyWnd)
    so the Auton capsule automatically shifts and shrinks as taskbar icons grow.
    """
    try:
        tray = _user32.FindWindowW("Shell_TrayWnd", None)
        if not tray:
            return None, None
        tr = wt.RECT()
        if not _user32.GetWindowRect(tray, ctypes.byref(tr)):
            return None, None

        scale = dpr if dpr > 0 else 1.0
        tray_l = int(round(tr.left / scale))
        tray_r = int(round(tr.right / scale))

        start_hwnd = _user32.FindWindowExW(tray, None, "Start", None)
        notify_hwnd = _user32.FindWindowExW(tray, None, "TrayNotifyWnd", None)
        rebar_hwnd = _user32.FindWindowExW(tray, None, "ReBarWindow32", None)
        tasklist_hwnd = None
        if rebar_hwnd:
            sw_hwnd = _user32.FindWindowExW(rebar_hwnd, None, "MSTaskSwWClass", None)
            if sw_hwnd:
                tasklist_hwnd = _user32.FindWindowExW(sw_hwnd, None, "MSTaskListWClass", None)

        icons_right = None
        if tasklist_hwnd:
            r = wt.RECT()
            if _user32.GetWindowRect(tasklist_hwnd, ctypes.byref(r)) and r.right > r.left:
                icons_right = int(round(r.right / scale))
        elif rebar_hwnd:
            r = wt.RECT()
            if _user32.GetWindowRect(rebar_hwnd, ctypes.byref(r)) and r.right > r.left:
                icons_right = int(round(r.right / scale))

        notify_left = None
        if notify_hwnd:
            r = wt.RECT()
            if _user32.GetWindowRect(notify_hwnd, ctypes.byref(r)) and r.right > r.left:
                notify_left = int(round(r.left / scale))

        start_left = None
        if start_hwnd:
            r = wt.RECT()
            if _user32.GetWindowRect(start_hwnd, ctypes.byref(r)) and r.right > r.left:
                start_left = int(round(r.left / scale))

        left_gap = (tray_l + 8, start_left - 12) if start_left is not None and start_left - 12 > tray_l + 8 else None
        right_end = (notify_left - 12) if notify_left is not None else (tray_r - 220)
        right_gap = (icons_right + 12, right_end) if icons_right is not None else None
        return left_gap, right_gap
    except Exception:
        return None, None


def _is_foreground_fullscreen() -> bool:
    """Return True if another app currently covers the entire monitor (e.g. YouTube/game/F11 fullscreen)."""
    try:
        fg = int(_user32.GetForegroundWindow() or 0)
        if not fg or _user32.IsIconic(fg):
            return False

        # Ignore our own process windows
        pid = wt.DWORD(0)
        _user32.GetWindowThreadProcessId(wt.HWND(fg), ctypes.byref(pid))
        if int(pid.value) == os.getpid():
            return False

        # Ignore Windows desktop / taskbar shell classes
        cbuf = ctypes.create_unicode_buffer(64)
        _user32.GetClassNameW(wt.HWND(fg), cbuf, 64)
        if cbuf.value in _DESKTOP_CLASSES:
            return False

        rect = wt.RECT()
        if not _user32.GetWindowRect(wt.HWND(fg), ctypes.byref(rect)):
            return False

        hmon = _user32.MonitorFromWindow(wt.HWND(fg), _MONITOR_DEFAULTTONEAREST)
        if not hmon:
            return False
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if not _user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return False

        m = mi.rcMonitor
        # Normal maximized windows stop at rcWork (above the taskbar); fullscreen covers full rcMonitor
        return (
            rect.left <= m.left + 2
            and rect.top <= m.top + 2
            and rect.right >= m.right - 2
            and rect.bottom >= m.bottom - 2
        )
    except Exception:
        return False


class StatusDot(QWidget):
    """Anti-aliased 7px status dot with gentle breathing pulse when working."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(12, 12)
        self._color = QColor("#32D74B")
        self._working = False
        self._phase = 0.0
        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(45)
        self._pulse_timer.timeout.connect(self._tick)

    def set_status(self, color_hex: str, working: bool = False) -> None:
        self._color = QColor(color_hex)
        self._working = working
        if working and not self._pulse_timer.isActive():
            self._pulse_timer.start()
        elif not working and self._pulse_timer.isActive():
            self._pulse_timer.stop()
            self._phase = 0.0
        self.update()

    def _tick(self) -> None:
        self._phase = (self._phase + 0.12) % 6.283
        self.update()

    def paintEvent(self, _event) -> None:
        import math

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        alpha = 240
        if self._working:
            alpha = int(135 + 115 * (0.5 + 0.5 * math.sin(self._phase)))
        col = QColor(self._color.red(), self._color.green(), self._color.blue(), alpha)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawEllipse(QRectF(2.5, 2.5, 7.0, 7.0))
        p.end()


class LiveWaveform(QWidget):
    """Minimal 6-bar frosted-glass live audio RMS waveform (0% CPU when hidden)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(34, 18)
        self._bars = [0.18] * 6
        self._speaking = False

    def push_level(self, level: float, speaking: bool = False) -> None:
        lvl = max(0.08, min(1.0, float(level)))
        self._speaking = speaking
        self._bars = self._bars[1:] + [lvl]
        if self.isVisible():
            self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        col = QColor(245, 180, 70, 230) if self._speaking else QColor(245, 245, 247, 225)
        p.setBrush(col)
        bw = 3.0
        gap = 2.6
        total_w = len(self._bars) * bw + (len(self._bars) - 1) * gap
        sx = (self.width() - total_w) / 2.0
        for i, v in enumerate(self._bars):
            bh = max(3.5, v * (self.height() - 3.0))
            by = (self.height() - bh) / 2.0
            p.drawRoundedRect(QRectF(sx + i * (bw + gap), by, bw, bh), 1.5, 1.5)
        p.end()


def _linkify_html(text: str) -> str:
    escaped = html.escape(text).replace("\n", "<br/>")
    return _URL_RE.sub(
        r'<a href="\1" style="color:#E5E5EA; text-decoration:underline;">\1</a>',
        escaped,
    )


_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"})


class _SmartInputEdit(QLineEdit):
    """QLineEdit that intercepts Ctrl+V when the clipboard holds an image or image file."""

    def __init__(self, on_image_paste: Callable[[], bool], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._on_image_paste = on_image_paste

    def keyPressEvent(self, event) -> None:
        if event.matches(QKeySequence.StandardKey.Paste):
            if self._on_image_paste():
                event.accept()
                return
        super().keyPressEvent(event)


class PilotHUD(QWidget):
    """
    Top-right floating Antigravity Pilot Frosted Glass Capsule & Popover:
    - Collapsed: sleek 268x42 capsule docked top-right
    - Expanded: clean Spotlight-style glass popover with message stream,
      clickable ask-user options, and instant Arabic/English command bar
    """

    COMPACT_W = 310
    COMPACT_H = 38
    EXPANDED_W = 388
    EXPANDED_H = 456

    _refresh_sig = pyqtSignal()
    _question_sig = pyqtSignal()
    _voice_level_sig = pyqtSignal(float, bool)
    _voice_state_sig = pyqtSignal(bool)

    def __init__(
        self,
        config: ConfigManager,
        steering: SteeringBroker,
        on_submit_text: Callable[[str], None],
        on_toggle_pause: Callable[[], None],
        on_open_settings: Callable[[], None],
        is_ai_configured_fn: Callable[[], bool],
        is_agy_connected_fn: Callable[[], bool] | None = None,
        on_toggle_voice: Callable[[], bool] | None = None,
        on_save_workflow: Callable[[], None] | None = None,
        trace_count_fn: Callable[[], int] | None = None,
        on_wake_hint: Callable[[], None] | None = None,
        runtime_info_fn: Callable[[], tuple[str, str, str]] | None = None,
        top_habits_fn: Callable[[], list[dict[str, Any]]] | None = None,
        list_ai_backends_fn: Callable[[], list[dict[str, Any]]] | None = None,
        on_select_ai_backend: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(None)
        self.config = config
        self.steering = steering
        self.on_submit_text = on_submit_text
        self.on_toggle_pause = on_toggle_pause
        self.on_open_settings = on_open_settings
        self.is_ai_configured_fn = is_ai_configured_fn
        self.is_agy_connected_fn = is_agy_connected_fn
        self.on_toggle_voice = on_toggle_voice
        self.on_save_workflow = on_save_workflow
        self.trace_count_fn = trace_count_fn
        self.on_wake_hint = on_wake_hint
        self.runtime_info_fn = runtime_info_fn
        self.top_habits_fn = top_habits_fn
        self.list_ai_backends_fn = list_ai_backends_fn
        self.on_select_ai_backend = on_select_ai_backend
        self._voice_active = False

        self._expanded = False
        self._menu_open = False
        self._compact_w = self.COMPACT_W
        self._mini_mode = False
        self._float_above_taskbar = False
        self._hidden = not bool(self.config.get("hud", "enabled", default=True))
        self._hidden_for_fullscreen = False
        self._last_rendered_id = -1
        self._last_state = "idle"
        self._last_question_id = -1
        self._asking_border = False
        self._done_border = False
        self._guide_border = False
        self._last_chip_ctx = ""
        self._pending_images: list[str] = []
        self._acrylic_ready = False
        self._drag_offset: QPoint | None = None
        self._press_global: QPoint | None = None
        self._moved_during_press = False

        screen = QApplication.primaryScreen()
        avail = screen.availableGeometry()
        full = screen.geometry()
        self._position_mode = str(self.config.get("hud", "position", default="taskbar")).strip().lower()
        if self._position_mode not in ("taskbar", "top_right"):
            self._position_mode = "taskbar"
        self._right_x = avail.right() - 16
        self._top_y = avail.top() + 14
        saved_tx = int(self.config.get("hud", "taskbar_x", default=-1))
        # Default taskbar spot: right next to centered taskbar icons, safely left of system tray
        default_tx = max(full.left() + 16, min(full.right() - self.COMPACT_W - 320, int(full.left() + full.width() * 0.655)))
        self._taskbar_x = saved_tx if saved_tx >= 0 else default_tx

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._build_ui()

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(155)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim_rect)

        self._topmost_timer = QTimer(self)
        self._topmost_timer.setInterval(450)
        self._topmost_timer.timeout.connect(self._reassert_topmost_if_taskbar)
        self._topmost_timer.start()

        self._refresh_sig.connect(self.refresh, Qt.ConnectionType.QueuedConnection)
        self._question_sig.connect(self._on_question_main, Qt.ConnectionType.QueuedConnection)
        self._voice_level_sig.connect(self._on_voice_level_main, Qt.ConnectionType.QueuedConnection)
        self._voice_state_sig.connect(self._on_voice_state_main, Qt.ConnectionType.QueuedConnection)

        self.setFixedSize(self.COMPACT_W, self.COMPACT_H)
        self.move(self._target_rect(False).topLeft())
        self.refresh()
        if not self._hidden:
            self.show()

    def _reassert_topmost_if_taskbar(self) -> None:
        if self._hidden or self._menu_open:
            return

        if _is_foreground_fullscreen():
            if not self._hidden_for_fullscreen:
                self._hidden_for_fullscreen = True
                if self.isVisible():
                    self.hide()
            return

        if self._hidden_for_fullscreen:
            self._hidden_for_fullscreen = False
            self.show()

        if self._position_mode == "taskbar" and self.isVisible():
            if not self._expanded and self._drag_offset is None:
                self._adapt_taskbar_fit()
            try:
                _user32.SetWindowPos(
                    wt.HWND(int(self.winId())),
                    _HWND_TOPMOST,
                    0, 0, 0, 0,
                    _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE,
                )
            except Exception:
                pass

    def _adapt_taskbar_fit(self) -> None:
        """Dynamically shift and shrink the collapsed taskbar capsule so it never covers taskbar icons."""
        if self._expanded or self._position_mode != "taskbar":
            return
        screen = QApplication.primaryScreen()
        if not screen:
            return
        dpr = float(screen.devicePixelRatio() or 1.0)
        left_gap, right_gap = _query_taskbar_free_gaps(dpr)
        if not right_gap and not left_gap:
            return

        # Pick the gap the user is currently docked on (left of Start vs right of icons)
        gap = right_gap
        if left_gap and self._taskbar_x < left_gap[1]:
            gap = left_gap
        if not gap:
            return

        gap_l, gap_r = gap
        avail_w = max(0, gap_r - gap_l)

        if avail_w < 104:
            # Taskbar is completely full — float cleanly right above the taskbar corner
            new_float = True
            new_mini = False
            new_w = self.COMPACT_W
        elif avail_w < 178:
            # Tight gap — switch to ultra-compact mini pill (dot + AI switcher + mic + expand)
            new_float = False
            new_mini = True
            new_w = max(104, min(142, avail_w))
        else:
            # Comfortable gap — smoothly shrink between 178px and 310px as icons grow
            new_float = False
            new_mini = False
            new_w = min(self.COMPACT_W, avail_w)

        if new_mini != self._mini_mode:
            self._mini_mode = new_mini
            self.c_input.setVisible(not new_mini)

        self._compact_w = new_w
        self._float_above_taskbar = new_float

        cur = self.geometry()
        # Only reposition if we actually overlap the taskbar icons/tray or need to resize/unfloat
        overlaps = (not new_float) and (cur.left() < gap_l or cur.right() > gap_r)
        if overlaps or cur.width() != new_w or new_float != (cur.top() < screen.availableGeometry().bottom()):
            target = self._target_rect(False, gap=gap)
            if cur != target:
                self.setFixedSize(target.size())
                self.move(target.topLeft())

    def set_position_mode(self, mode: str) -> None:
        m = mode.strip().lower()
        if m not in ("taskbar", "top_right"):
            return
        self._position_mode = m
        self.config.set(m, "hud", "position")
        # Update chevron direction icon for expand/collapse
        self.c_expand_btn.setIcon(svg_icon("chevron_up" if m == "taskbar" else "chevron_down", 14, "#EBEBF5"))
        self.e_collapse_btn.setIcon(svg_icon("chevron_down" if m == "taskbar" else "chevron_up", 14, "#EBEBF5"))
        r = self._target_rect(self._expanded)
        self.setFixedSize(r.size())
        self.move(r.topLeft())
        self._reassert_topmost_if_taskbar()

    def _target_rect(self, expanded: bool, gap: tuple[int, int] | None = None) -> QRect:
        w = self.EXPANDED_W if expanded else self._compact_w
        h = self.EXPANDED_H if expanded else self.COMPACT_H
        screen = QApplication.primaryScreen()
        avail = screen.availableGeometry()
        full = screen.geometry()

        if self._position_mode == "taskbar":
            taskbar_h = max(40, full.bottom() - avail.bottom())
            if not expanded:
                if self._float_above_taskbar:
                    nx = avail.right() - w - 12
                    ny = avail.bottom() - h - 8
                    return QRect(nx, ny, w, h)
                if gap is not None:
                    gap_l, gap_r = gap
                    nx = max(gap_l, min(gap_r - w, self._taskbar_x))
                else:
                    nx = max(full.left() + 8, min(full.right() - w - 8, self._taskbar_x))
                ny = avail.bottom() + max(2, (taskbar_h - h) // 2)
                return QRect(nx, ny, w, h)
            # Expanded popover floats cleanly right above the taskbar aligned with the capsule
            anchor_x = self.x() if self.isVisible() else self._taskbar_x
            nx = max(avail.left() + 10, min(avail.right() - w - 10, anchor_x - (w - self._compact_w) // 2))
            ny = max(avail.top() + 10, avail.bottom() - h - 10)
            return QRect(nx, ny, w, h)

        nx = max(avail.left() + 8, min(avail.right() - w - 8, self._right_x - w))
        ny = max(avail.top() + 8, min(avail.bottom() - h - 8, self._top_y))
        return QRect(nx, ny, w, h)

    def _on_anim_rect(self, rect_val: QRect) -> None:
        self.setFixedSize(rect_val.size())
        self.move(rect_val.topLeft())

    def _ghost_btn(self, icon_name: str, size: int = 14, tooltip: str = "") -> QPushButton:
        btn = QPushButton(self)
        btn.setIcon(svg_icon(icon_name, size=size, color="#EBEBF5"))
        btn.setIconSize(QSize(size, size))
        btn.setFixedSize(26, 26)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if tooltip:
            btn.setToolTip(tooltip)
        btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 7px; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 0.11); }"
            "QPushButton:pressed { background: rgba(255, 255, 255, 0.18); }"
        )
        return btn

    def _build_ui(self) -> None:
        root_lay = QVBoxLayout(self)
        root_lay.setContentsMargins(0, 0, 0, 0)
        root_lay.setSpacing(0)

        # ---- Page 0: Compact Frosted Capsule (with inline prompt input right on taskbar!) ----
        self.compact_page = QWidget(self)
        c_lay = QHBoxLayout(self.compact_page)
        c_lay.setContentsMargins(6, 4, 6, 4)
        c_lay.setSpacing(5)

        self.c_grip = QLabel("⋮⋮", self.compact_page)
        self.c_grip.setFixedWidth(14)
        self.c_grip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.c_grip.setCursor(Qt.CursorShape.SizeAllCursor)
        self.c_grip.setToolTip("اسحب لنقل الكبسولة لأي مكان")
        self.c_grip.setStyleSheet("color: rgba(235, 235, 245, 0.35); font-size: 12px; background: transparent;")
        c_lay.addWidget(self.c_grip)

        self.c_dot = StatusDot(self.compact_page)
        c_lay.addWidget(self.c_dot)

        self.c_ai_btn = QPushButton("AI", self.compact_page)
        self.c_ai_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.c_ai_btn.setToolTip("اضغط لتبديل المساعد النشط (AI)")
        self.c_ai_btn.clicked.connect(lambda: self._show_ai_switcher_menu(self.c_ai_btn))
        self.c_ai_btn.setStyleSheet(
            "QPushButton { color: rgba(235, 235, 245, 0.85); background: rgba(255, 255, 255, 0.08);"
            "border: 1px solid rgba(255, 255, 255, 0.12); border-radius: 6px;"
            "padding: 1px 6px; font-size: 9.5px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 0.17); }"
        )
        c_lay.addWidget(self.c_ai_btn)

        self.c_input = _SmartInputEdit(self._try_paste_image_from_clipboard, self.compact_page)
        self.c_input.setPlaceholderText(t("hud_placeholder_img", get_lang(self.config)))
        self.c_input.setStyleSheet(
            "QLineEdit { background: transparent; border: none; color: #F5F5F7; font-size: 11.5px; padding: 1px 2px; }"
        )
        self.c_input.returnPressed.connect(self._submit_compact_input)
        c_lay.addWidget(self.c_input, 1)

        self.c_status_lbl = QLabel("", self.compact_page)
        self.c_status_lbl.setStyleSheet(
            "color: rgba(235, 235, 245, 0.78); font-size: 10.5px; font-weight: 600; background: transparent;"
        )
        self.c_status_lbl.hide()
        c_lay.addWidget(self.c_status_lbl)

        self.c_wave = LiveWaveform(self.compact_page)
        self.c_wave.hide()
        c_lay.addWidget(self.c_wave)

        self.c_mic_btn = self._ghost_btn("mic", 12, "الصوت الحي (Gemini Live)")
        self.c_mic_btn.clicked.connect(self._handle_toggle_voice)
        c_lay.addWidget(self.c_mic_btn)

        self.c_pause_btn = self._ghost_btn("pause", 12, "إيقاف مؤقت / استئناف (Esc×2)")
        self.c_pause_btn.clicked.connect(self.on_toggle_pause)
        c_lay.addWidget(self.c_pause_btn)

        exp_icon = "chevron_up" if self._position_mode == "taskbar" else "chevron_down"
        self.c_expand_btn = self._ghost_btn(exp_icon, 13, "فتح النافذة الكاملة (Ctrl+Alt+Space)")
        self.c_expand_btn.clicked.connect(lambda: self.expand(focus_input=True))
        c_lay.addWidget(self.c_expand_btn)

        self.c_close_btn = self._ghost_btn("close", 12, "إخفاء الكبسولة (Ctrl+Alt+Space للإظهار)")
        self.c_close_btn.clicked.connect(self.dismiss_capsule)
        c_lay.addWidget(self.c_close_btn)

        root_lay.addWidget(self.compact_page)

        # ---- Page 1: Expanded Frosted Popover ----
        self.expanded_page = QWidget(self)
        e_lay = QVBoxLayout(self.expanded_page)
        e_lay.setContentsMargins(12, 10, 12, 12)
        e_lay.setSpacing(8)

        # Header
        hdr = QHBoxLayout()
        hdr.setContentsMargins(2, 0, 0, 0)
        hdr.setSpacing(7)

        self.e_dot = StatusDot(self.expanded_page)
        hdr.addWidget(self.e_dot)

        logo_lbl = QLabel(self.expanded_page)
        logo_lbl.setPixmap(svg_pixmap("pilot", size=14, color="#F5F5F7"))
        hdr.addWidget(logo_lbl)

        title_lbl = QLabel("Auton", self.expanded_page)
        title_lbl.setStyleSheet("color: #F5F5F7; font-size: 12.5px; font-weight: 600; background: transparent;")
        hdr.addWidget(title_lbl)

        self.e_badge = QPushButton("MCP ▾", self.expanded_page)
        self.e_badge.setCursor(Qt.CursorShape.PointingHandCursor)
        self.e_badge.setToolTip("اضغط لتبديل المساعد النشط (AI)")
        self.e_badge.clicked.connect(lambda: self._show_ai_switcher_menu(self.e_badge))
        self.e_badge.setStyleSheet(
            "QPushButton { color: rgba(235, 235, 245, 0.85); background: rgba(255, 255, 255, 0.08);"
            "border: 1px solid rgba(255, 255, 255, 0.12); border-radius: 7px;"
            "padding: 1px 8px; font-size: 10px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 0.17); }"
        )
        hdr.addWidget(self.e_badge)

        self.e_mode_btn = QPushButton("تلقائي", self.expanded_page)
        self.e_mode_btn.setIcon(svg_icon("pilot", 12, "#EBEBF5"))
        self.e_mode_btn.setIconSize(QSize(12, 12))
        self.e_mode_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.e_mode_btn.setToolTip("تبديل بين Autopilot و Guide Me (Alt+G)")
        self.e_mode_btn.clicked.connect(lambda: self.steering.toggle_interaction_mode())
        self.e_mode_btn.setStyleSheet(
            "QPushButton { color: rgba(235, 235, 245, 0.84); background: rgba(255, 255, 255, 0.07);"
            "border: 1px solid rgba(255, 255, 255, 0.11); border-radius: 7px;"
            "padding: 2px 8px; font-size: 10px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 0.14); }"
        )
        hdr.addWidget(self.e_mode_btn)
        hdr.addStretch(1)

        self.e_pause_btn = self._ghost_btn("pause", 13, "إيقاف مؤقت / استئناف")
        self.e_pause_btn.clicked.connect(self.on_toggle_pause)
        hdr.addWidget(self.e_pause_btn)

        self.e_settings_btn = self._ghost_btn("settings", 14, "الإعدادات")
        self.e_settings_btn.clicked.connect(self.on_open_settings)
        hdr.addWidget(self.e_settings_btn)

        col_icon = "chevron_down" if self._position_mode == "taskbar" else "chevron_up"
        self.e_collapse_btn = self._ghost_btn(col_icon, 14, "طي الكبسولة")
        self.e_collapse_btn.clicked.connect(self.collapse)
        hdr.addWidget(self.e_collapse_btn)

        self.e_close_btn = self._ghost_btn("close", 13, "إخفاء الكبسولة تماماً (Ctrl+Alt+Space للإظهار)")
        self.e_close_btn.clicked.connect(self.dismiss_capsule)
        hdr.addWidget(self.e_close_btn)

        e_lay.addLayout(hdr)

        # Status strip
        self.banner_frame = QFrame(self.expanded_page)
        self.banner_frame.setStyleSheet(
            "QFrame { background: rgba(255, 255, 255, 0.045); border: 1px solid rgba(255, 255, 255, 0.07);"
            "border-radius: 9px; }"
        )
        b_lay = QHBoxLayout(self.banner_frame)
        b_lay.setContentsMargins(10, 6, 8, 6)
        b_lay.setSpacing(6)

        b_txt_col = QVBoxLayout()
        b_txt_col.setContentsMargins(0, 0, 0, 0)
        b_txt_col.setSpacing(1)
        self.banner_lbl = QLabel("جاهز للأوامر", self.banner_frame)
        self.banner_lbl.setWordWrap(True)
        self.banner_lbl.setStyleSheet("color: rgba(235, 235, 245, 0.84); font-size: 11px; border: none; background: transparent;")
        b_txt_col.addWidget(self.banner_lbl)

        self.runtime_lbl = QLabel("", self.banner_frame)
        self.runtime_lbl.setStyleSheet("color: rgba(235, 235, 245, 0.52); font-size: 10px; border: none; background: transparent;")
        b_txt_col.addWidget(self.runtime_lbl)

        b_lay.addLayout(b_txt_col, 1)

        self.e_wave = LiveWaveform(self.banner_frame)
        self.e_wave.hide()
        b_lay.addWidget(self.e_wave)

        self.save_wf_btn = QPushButton("حفظ Workflow", self.banner_frame)
        self.save_wf_btn.setIcon(svg_icon("bookmark", 11, "#F5F5F7"))
        self.save_wf_btn.setIconSize(QSize(11, 11))
        self.save_wf_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_wf_btn.setToolTip("حفظ آخر خطوات كمهارة سريعة بـ 0 توكنز")
        self.save_wf_btn.setStyleSheet(
            "QPushButton { color: #F5F5F7; background: rgba(255, 255, 255, 0.10);"
            "border: 1px solid rgba(255, 255, 255, 0.15); border-radius: 7px;"
            "padding: 2px 7px; font-size: 10px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 0.19); }"
        )
        self.save_wf_btn.clicked.connect(lambda: self.on_save_workflow() if self.on_save_workflow else None)
        self.save_wf_btn.hide()
        b_lay.addWidget(self.save_wf_btn)
        e_lay.addWidget(self.banner_frame)

        # Message & Activity Stream
        self.scroll = QScrollArea(self.expanded_page)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollBar:vertical { width: 4px; background: transparent; margin: 2px 0; }"
            "QScrollBar::handle:vertical { background: rgba(255, 255, 255, 0.18); border-radius: 2px; min-height: 24px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
        )

        self.feed_container = QWidget()
        self.feed_container.setStyleSheet("background: transparent;")
        self.feed_lay = QVBoxLayout(self.feed_container)
        self.feed_lay.setContentsMargins(2, 4, 4, 4)
        self.feed_lay.setSpacing(6)
        self.feed_lay.addStretch(1)

        self.scroll.setWidget(self.feed_container)
        e_lay.addWidget(self.scroll, 1)

        # Ask-User Prompt Card (shown only when a question is active)
        self.ask_card = QFrame(self.expanded_page)
        self.ask_card.setStyleSheet(
            "QFrame { background: rgba(255, 214, 10, 0.08); border: 1px solid rgba(255, 214, 10, 0.28);"
            "border-radius: 11px; }"
        )
        a_lay = QVBoxLayout(self.ask_card)
        a_lay.setContentsMargins(10, 8, 10, 9)
        a_lay.setSpacing(6)

        self.ask_title = QLabel("سؤال يحتاج اختيارك", self.ask_card)
        self.ask_title.setStyleSheet("color: #FFD60A; font-size: 10.5px; font-weight: 600; border: none; background: transparent;")
        a_lay.addWidget(self.ask_title)

        self.ask_body = QLabel("", self.ask_card)
        self.ask_body.setWordWrap(True)
        self.ask_body.setStyleSheet("color: #F5F5F7; font-size: 12px; font-weight: 500; border: none; background: transparent;")
        a_lay.addWidget(self.ask_body)

        self.ask_opts_wrap = QWidget(self.ask_card)
        self.ask_opts_wrap.setStyleSheet("background: transparent; border: none;")
        self.ask_opts_lay = QHBoxLayout(self.ask_opts_wrap)
        self.ask_opts_lay.setContentsMargins(0, 2, 0, 0)
        self.ask_opts_lay.setSpacing(6)
        a_lay.addWidget(self.ask_opts_wrap)
        self.ask_card.hide()
        e_lay.addWidget(self.ask_card)

        # Contextual Quick Chips (2-3 smart suggestions adapted to active app)
        self.chips_wrap = QWidget(self.expanded_page)
        self.chips_wrap.setStyleSheet("background: transparent;")
        self.chips_lay = QHBoxLayout(self.chips_wrap)
        self.chips_lay.setContentsMargins(0, 0, 0, 0)
        self.chips_lay.setSpacing(6)
        e_lay.addWidget(self.chips_wrap)
        self._refresh_quick_chips()

        # Attached Clipboard Image Preview Bar (hidden unless an image is pasted)
        self.attach_bar = QFrame(self.expanded_page)
        self.attach_bar.setStyleSheet(
            "QFrame { background: rgba(255, 255, 255, 0.07); border: 1px solid rgba(255, 255, 255, 0.14);"
            "border-radius: 10px; }"
        )
        ab_lay = QHBoxLayout(self.attach_bar)
        ab_lay.setContentsMargins(8, 5, 6, 5)
        ab_lay.setSpacing(8)

        self.attach_thumb = QLabel(self.attach_bar)
        self.attach_thumb.setFixedSize(36, 36)
        self.attach_thumb.setScaledContents(True)
        self.attach_thumb.setStyleSheet("border: 1px solid rgba(255, 255, 255, 0.18); border-radius: 6px; background: rgba(0,0,0,0.3);")
        ab_lay.addWidget(self.attach_thumb)

        self.attach_lbl = QLabel("", self.attach_bar)
        self.attach_lbl.setStyleSheet("color: #F5F5F7; font-size: 11px; font-weight: 500; border: none; background: transparent;")
        ab_lay.addWidget(self.attach_lbl, 1)

        self.attach_clear_btn = self._ghost_btn("close", 12, "إزالة الصورة المرفقة")
        self.attach_clear_btn.clicked.connect(self._clear_attachments)
        ab_lay.addWidget(self.attach_clear_btn)

        self.attach_bar.hide()
        e_lay.addWidget(self.attach_bar)

        # Recessed Spotlight Input Bar
        self.input_wrap = QFrame(self.expanded_page)
        self.input_wrap.setStyleSheet(
            "QFrame { background: rgba(0, 0, 0, 0.28); border: 1px solid rgba(255, 255, 255, 0.13);"
            "border-radius: 12px; }"
        )
        i_lay = QHBoxLayout(self.input_wrap)
        i_lay.setContentsMargins(10, 5, 6, 5)
        i_lay.setSpacing(6)

        self.input_edit = _SmartInputEdit(self._try_paste_image_from_clipboard, self.input_wrap)
        self.input_edit.setPlaceholderText("اكتب توجيهاً أو الصق صورة (Ctrl+V)...")
        self.input_edit.setStyleSheet(
            "QLineEdit { background: transparent; border: none; color: #F5F5F7; font-size: 12px; padding: 3px 0; }"
        )
        self.input_edit.returnPressed.connect(self._submit_current_input)
        i_lay.addWidget(self.input_edit, 1)

        self.paste_btn = self._ghost_btn("clipboard", 13, "لصق من الحافظة")
        self.paste_btn.clicked.connect(self._paste_from_clipboard)
        i_lay.addWidget(self.paste_btn)

        self.e_mic_btn = self._ghost_btn("mic", 13, "الصوت الحي (Gemini Live)")
        self.e_mic_btn.clicked.connect(self._handle_toggle_voice)
        i_lay.addWidget(self.e_mic_btn)

        self.send_btn = QPushButton(self.input_wrap)
        self.send_btn.setIcon(svg_icon("arrow_up", size=14, color="#141416"))
        self.send_btn.setIconSize(QSize(14, 14))
        self.send_btn.setFixedSize(28, 28)
        self.send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_btn.clicked.connect(self._submit_current_input)
        self.send_btn.setStyleSheet(
            "QPushButton { background: rgba(255, 255, 255, 0.88); border: none; border-radius: 9px; }"
            "QPushButton:hover { background: #FFFFFF; }"
            "QPushButton:pressed { background: rgba(255, 255, 255, 0.72); }"
        )
        i_lay.addWidget(self.send_btn)

        e_lay.addWidget(self.input_wrap)
        self.expanded_page.hide()
        root_lay.addWidget(self.expanded_page)

    # ---- Frosted Glass Painting ----
    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = 8.0

        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        grad = QLinearGradient(0.0, 0.0, 0.0, rect.height())
        grad.setColorAt(0.0, QColor(255, 255, 255, 14))
        grad.setColorAt(1.0, QColor(255, 255, 255, 3))
        p.fillPath(path, grad)

        if self._asking_border:
            border_col = QColor(255, 214, 10, 82)
        elif self._done_border:
            border_col = QColor(50, 215, 75, 88)
        elif self._guide_border:
            border_col = QColor(245, 180, 70, 105)
        else:
            border_col = QColor(255, 255, 255, 38)
        p.setPen(QPen(border_col, 1.0))
        p.drawPath(path)
        p.end()

    # ---- Dragging & Click-to-Expand ----
    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._expanded or event.position().y() <= 52:
                self._press_global = event.globalPosition().toPoint()
                self._drag_offset = self._press_global - self.pos()
                self._moved_during_press = False
                set_acrylic_drag_mode(int(self.winId()), True, tint_abgr=_HUD_TINT_ABGR)
                # Use native OS drag only when expanded (Windows clamps startSystemMove above the taskbar)
                if self._expanded:
                    wh = self.windowHandle()
                    if wh is not None and wh.startSystemMove():
                        self._moved_during_press = True
                        QTimer.singleShot(60, self._finish_system_drag)
                        event.accept()
                        return
        super().mousePressEvent(event)

    def _finish_system_drag(self) -> None:
        """Restore frosted acrylic and save new position after native OS drag ends."""
        set_acrylic_drag_mode(int(self.winId()), False, tint_abgr=_HUD_TINT_ABGR)
        self._drag_offset = None
        self._press_global = None
        screen = QApplication.primaryScreen()
        if not screen:
            return
        avail = screen.availableGeometry()
        if not self._expanded:
            if self.y() >= avail.bottom() - 24:
                self._position_mode = "taskbar"
                self._float_above_taskbar = False
                self._taskbar_x = self.x()
                self.config.set("taskbar", "hud", "position")
                self.config.set(int(self._taskbar_x), "hud", "taskbar_x")
            else:
                self._position_mode = "top_right"
                self._right_x = self.x() + self.width()
                self._top_y = self.y()
                self.config.set("top_right", "hud", "position")
        else:
            self._right_x = self.x() + self.width()
            self._top_y = self.y()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._acrylic_ready:
            hwnd = int(self.winId())
            enable_acrylic(hwnd, tint_abgr=_HUD_TINT_ABGR, round_small=False)
            make_tool_window(hwnd)
            self._acrylic_ready = True

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            gp = event.globalPosition().toPoint()
            if self._press_global is not None and (gp - self._press_global).manhattanLength() > 5:
                self._moved_during_press = True
            screen = QApplication.primaryScreen()
            avail = screen.availableGeometry()
            full = screen.geometry()
            if not self._expanded:
                nx = max(full.left() + 6, min(full.right() - self.width() - 6, gp.x() - self._drag_offset.x()))
                ny = max(avail.top() + 6, min(full.bottom() - self.height() - 2, gp.y() - self._drag_offset.y()))
                # Snap gently into the taskbar vertical center when near the taskbar
                taskbar_h = max(40, full.bottom() - avail.bottom())
                if ny >= avail.bottom() - 18:
                    ny = avail.bottom() + max(2, (taskbar_h - self.height()) // 2)
                    self._position_mode = "taskbar"
                    self._float_above_taskbar = False
                    self._taskbar_x = nx
                else:
                    self._position_mode = "top_right"
                    self._right_x = nx + self.width()
                    self._top_y = ny
                self.move(nx, ny)
            else:
                nx = max(avail.left() + 6, min(avail.right() - self.width() - 6, gp.x() - self._drag_offset.x()))
                ny = max(avail.top() + 6, min(avail.bottom() - self.height() - 6, gp.y() - self._drag_offset.y()))
                self.move(nx, ny)
                self._right_x = nx + self.width()
                self._top_y = ny
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag_offset is not None:
            set_acrylic_drag_mode(int(self.winId()), False, tint_abgr=_HUD_TINT_ABGR)
            was_click = not self._moved_during_press
            if not self._expanded and self._moved_during_press:
                self.config.set(self._position_mode, "hud", "position")
                if self._position_mode == "taskbar":
                    self.config.set(int(self._taskbar_x), "hud", "taskbar_x")
            self._drag_offset = None
            self._press_global = None
            if was_click and not self._expanded:
                if self.on_wake_hint:
                    self.on_wake_hint()
                self.raise_()
                self.activateWindow()
                self.c_input.setFocus()
        super().mouseReleaseEvent(event)

    def _handle_toggle_voice(self) -> None:
        if self.on_toggle_voice:
            self.on_toggle_voice()

    def set_voice_level(self, level: float, speaking: bool = False) -> None:
        self._voice_level_sig.emit(float(level), bool(speaking))

    def set_voice_active(self, active: bool) -> None:
        self._voice_state_sig.emit(bool(active))

    def _on_voice_level_main(self, level: float, speaking: bool) -> None:
        if self._voice_active:
            self.c_wave.push_level(level, speaking)
            self.e_wave.push_level(level, speaking)

    def _on_voice_state_main(self, active: bool) -> None:
        self._voice_active = active
        self.c_wave.setVisible(active)
        self.e_wave.setVisible(active)
        col = "#32D74B" if active else "#EBEBF5"
        self.c_mic_btn.setIcon(svg_icon("mic", 12, col))
        self.e_mic_btn.setIcon(svg_icon("mic", 13, col))

    def _try_paste_image_from_clipboard(self) -> bool:
        cb = QApplication.clipboard()
        if cb is None:
            return False
        md = cb.mimeData()
        if md is None:
            return False

        saved_paths: list[str] = []
        preview_img: QImage | None = None

        if md.hasImage():
            img = cb.image()
            if not img.isNull():
                SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
                out_path = SCREENSHOT_DIR / f"pasted_{int(time.time() * 1000)}.png"
                if img.save(str(out_path), "PNG"):
                    saved_paths.append(str(out_path))
                    preview_img = img
        elif md.hasUrls():
            for u in md.urls():
                if u.isLocalFile():
                    p = Path(u.toLocalFile())
                    if p.is_file() and p.suffix.lower() in _IMAGE_EXTS:
                        saved_paths.append(str(p))
                        if preview_img is None:
                            qimg = QImage(str(p))
                            if not qimg.isNull():
                                preview_img = qimg
                        if len(saved_paths) >= 4:
                            break

        if not saved_paths:
            return False

        for sp in saved_paths:
            if sp not in self._pending_images and len(self._pending_images) < 4:
                self._pending_images.append(sp)

        if preview_img is not None and not preview_img.isNull():
            pix = QPixmap.fromImage(preview_img).scaled(
                36, 36, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation
            )
            self.attach_thumb.setPixmap(pix)

        count = len(self._pending_images)
        if count == 1 and preview_img is not None and not preview_img.isNull():
            self.attach_lbl.setText(f"صورة مرفقة ({preview_img.width()}x{preview_img.height()})")
        else:
            self.attach_lbl.setText(f"تم إرفاق {count} صور — اكتب سؤالك أو اضغط Enter")

        self.attach_bar.show()
        if not self._expanded:
            self.expand(focus_input=True)
        else:
            self.input_edit.setFocus()
        return True

    def _clear_attachments(self) -> None:
        self._pending_images.clear()
        self.attach_thumb.clear()
        self.attach_bar.hide()

    def _submit_compact_input(self) -> None:
        text = self.c_input.text().strip()
        imgs = list(self._pending_images)
        if not text and not imgs:
            return
        self.c_input.clear()
        self._clear_attachments()
        self.on_submit_text(text, imgs)

    # ---- Actions ----
    def _paste_from_clipboard(self) -> None:
        if self._try_paste_image_from_clipboard():
            return
        try:
            clip = clipboard_get()
        except Exception:
            clip = ""
        if clip:
            self.input_edit.insert(clip)
            self.input_edit.setFocus()

    def _submit_current_input(self) -> None:
        text = self.input_edit.text().strip()
        imgs = list(self._pending_images)
        if not text and not imgs:
            return
        self.input_edit.clear()
        self._clear_attachments()
        self.on_submit_text(text, imgs)

    def expand(self, focus_input: bool = False) -> None:
        self._hidden = False
        self._expanded = True
        self.compact_page.hide()
        self.expanded_page.show()
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16777215, 16777215)
        start_rect = self.geometry()
        end_rect = self._target_rect(True)
        if not self.isVisible():
            self.setFixedSize(end_rect.size())
            self.move(end_rect.topLeft())
            self.show()
        else:
            self._anim.stop()
            self._anim.setStartValue(start_rect)
            self._anim.setEndValue(end_rect)
            self._anim.start()
        if focus_input:
            if self.on_wake_hint:
                self.on_wake_hint()
            self.raise_()
            self.activateWindow()
            QTimer.singleShot(40, self.input_edit.setFocus)
        self.update()

    def collapse(self) -> None:
        self._expanded = False
        self.expanded_page.hide()
        self.compact_page.show()
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16777215, 16777215)
        start_rect = self.geometry()
        end_rect = self._target_rect(False)
        self._anim.stop()
        self._anim.setStartValue(start_rect)
        self._anim.setEndValue(end_rect)
        self._anim.start()
        self.update()

    def dismiss_capsule(self) -> None:
        """Completely hide the floating capsule when not in use (summon anytime via Ctrl+Alt+Space or Tray)."""
        self._hidden = True
        self._expanded = False
        self.expanded_page.hide()
        self.compact_page.show()
        self.hide()

    def toggle(self) -> None:
        if self._hidden or not self.isVisible():
            self.expand(focus_input=True)
        elif self._expanded:
            self.collapse()
        else:
            self.expand(focus_input=True)

    def set_enabled(self, enabled: bool) -> None:
        self._hidden = not enabled
        if enabled:
            r = self._target_rect(self._expanded)
            self.setFixedSize(r.size())
            self.move(r.topLeft())
            self.show()
        else:
            self.hide()

    def request_refresh(self) -> None:
        self._refresh_sig.emit()

    def on_question_arrived(self, _q_data: dict[str, Any]) -> None:
        self._question_sig.emit()

    def _on_question_main(self) -> None:
        if not self.config.get("hud", "enabled", default=True):
            return
        self.expand(focus_input=True)
        self.refresh()

    def _append_entry_widget(self, item: dict[str, Any]) -> None:
        role = item.get("role", "agent")
        text = str(item.get("text", "")).strip()
        ts = str(item.get("ts", ""))

        if role == "action":
            lbl = QLabel(f"{ts}  {text}", self.feed_container)
            lbl.setWordWrap(True)
            lbl.setStyleSheet("color: rgba(235, 235, 245, 0.45); font-size: 10.5px; padding: 1px 4px; background: transparent;")
            self.feed_lay.insertWidget(self.feed_lay.count() - 1, lbl)
            return

        if role == "warn":
            lbl = QLabel(f"{ts}  {text}", self.feed_container)
            lbl.setWordWrap(True)
            lbl.setStyleSheet("color: #FFD60A; font-size: 11px; padding: 2px 4px; background: transparent;")
            self.feed_lay.insertWidget(self.feed_lay.count() - 1, lbl)
            return

        row_wrap = QWidget(self.feed_container)
        row_wrap.setStyleSheet("background: transparent; border: none;")
        row_lay = QHBoxLayout(row_wrap)
        row_lay.setContentsMargins(0, 1, 0, 1)
        row_lay.setSpacing(0)

        lang = get_lang(self.config)
        card = QFrame(row_wrap)
        if role == "user":
            you_lbl = t("sender_you", lang)
            sender_lbl_txt = f"{you_lbl}  ·  {ts}" if ts else you_lbl
            sender_col = "#64D2FF"
            card.setStyleSheet(
                "QFrame { background: rgba(10, 132, 255, 0.22); border: 1px solid rgba(10, 132, 255, 0.45);"
                "border-radius: 12px; border-bottom-right-radius: 4px; }"
            )
        elif role == "answer":
            ans_lbl = t("sender_answer", lang)
            sender_lbl_txt = f"{ans_lbl}  ·  {ts}" if ts else ans_lbl
            sender_col = "#30D158"
            card.setStyleSheet(
                "QFrame { background: rgba(48, 209, 88, 0.14); border: 1px solid rgba(48, 209, 88, 0.34);"
                "border-radius: 12px; border-bottom-right-radius: 4px; }"
            )
        elif role == "question":
            q_lbl = t("sender_question", lang)
            sender_lbl_txt = f"{q_lbl}  ·  {ts}" if ts else q_lbl
            sender_col = "#FFD60A"
            card.setStyleSheet(
                "QFrame { background: rgba(255, 214, 10, 0.10); border: 1px solid rgba(255, 214, 10, 0.28);"
                "border-radius: 12px; border-bottom-left-radius: 4px; }"
            )
        else:
            ai_lbl = t("sender_ai", lang)
            sender_lbl_txt = f"{ai_lbl}  ·  {ts}" if ts else ai_lbl
            sender_col = "#30D158"
            card.setStyleSheet(
                "QFrame { background: rgba(255, 255, 255, 0.065); border: 1px solid rgba(255, 255, 255, 0.13);"
                "border-radius: 12px; border-bottom-left-radius: 4px; }"
            )

        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 6, 10, 7)
        lay.setSpacing(3)

        hdr = QLabel(sender_lbl_txt, card)
        hdr.setStyleSheet(
            f"color: {sender_col}; font-size: 9.5px; font-weight: 600; border: none; background: transparent;"
        )
        hdr.setAlignment(
            Qt.AlignmentFlag.AlignRight if role in ("user", "answer") else Qt.AlignmentFlag.AlignLeft
        )
        lay.addWidget(hdr)

        body = QLabel(_linkify_html(text), card)
        body.setWordWrap(True)
        body.setTextFormat(Qt.TextFormat.RichText)
        body.setOpenExternalLinks(True)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        body.setStyleSheet("color: #F5F5F7; font-size: 11.5px; border: none; background: transparent;")
        lay.addWidget(body)

        if role in ("user", "answer"):
            row_lay.addSpacing(34)
            row_lay.addWidget(card, 1)
        else:
            row_lay.addWidget(card, 1)
            row_lay.addSpacing(34)

        self.feed_lay.insertWidget(self.feed_lay.count() - 1, row_wrap)

    def _scroll_bottom(self) -> None:
        sb = self.scroll.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _detect_fg_context(self) -> tuple[str, list[tuple[str, str]]]:
        try:
            fg = int(_user32.GetForegroundWindow() or 0)
            n = _user32.GetWindowTextLengthW(wt.HWND(fg)) if fg else 0
            title = ""
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                _user32.GetWindowTextW(wt.HWND(fg), buf, n + 1)
                title = buf.value.lower()
        except Exception:
            title = ""

        if "youtube" in title:
            return "youtube", [
                ("لخّص الفيديو", "لخّص الفيديو المفتوح واقرأ أهم النقاط"),
                ("قارن مراجعات", "دورلي على أفضل مراجعة لنفس الموضوع على يوتيوب"),
                ("أرشِدني هنا", "ساعدني خطوة بخطوة في الصفحة الحالية"),
            ]
        if any(k in title for k in ("brave", "chrome", "edge", "firefox")):
            return "browser", [
                ("لخّص الصفحة", "اقرأ الصفحة المفتوحة ولخّصلي المهم"),
                ("اكتشف APIs", "اكتشف الـ APIs الخاصة بالموقع المفتوح"),
                ("أرشِدني هنا", "أرشدني خطوة بخطوة في الصفحة المفتوحة"),
            ]
        if any(k in title for k in ("visual studio code", "cursor", "powershell", "terminal", "cmd")):
            return "code", [
                ("افحص الخطأ", "اقرأ الخطأ الظاهر على الشاشة واقترح الحل"),
                ("افحص النافذة", "افحص عناصر النافذة الحالية"),
                ("أرشِدني", "وجّهني خطوة بخطوة بالـ Guide Mode"),
            ]
        return "default", [
            ("افحص الشاشة", "افحص النافذة المفتوحة دلوقتي"),
            ("أرشِدني", "ساعدني خطوة بخطوة في النافذة الحالية"),
            ("بحث يوتيوب", "دورلي على أفضل شرح على يوتيوب"),
        ]

    def _refresh_quick_chips(self) -> None:
        ctx, base_chips = self._detect_fg_context()
        habits = self.top_habits_fn() if self.top_habits_fn else []
        habit_sig = "|".join(f"{h.get('label')}:{h.get('count')}" for h in habits[:2])
        sig = f"{ctx}::{habit_sig}"
        if sig == self._last_chip_ctx:
            return
        self._last_chip_ctx = sig
        chips: list[tuple[str, str]] = []
        for h in habits[:2]:
            lbl = str(h.get("label") or "").strip()
            pr = str(h.get("canonical_prompt") or "").strip()
            if lbl and pr:
                chips.append((lbl[:18], pr))
        for item in base_chips:
            if len(chips) >= 3:
                break
            chips.append(item)
        while self.chips_lay.count():
            it = self.chips_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for label, prompt in chips:
            btn = QPushButton(label, self.chips_wrap)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                "QPushButton { color: rgba(235, 235, 245, 0.80); background: rgba(255, 255, 255, 0.06);"
                "border: 1px solid rgba(255, 255, 255, 0.10); border-radius: 9px;"
                "padding: 3px 9px; font-size: 10.5px; font-weight: 500; }"
                "QPushButton:hover { background: rgba(255, 255, 255, 0.14); color: #FFFFFF; }"
            )
            btn.clicked.connect(lambda _c=False, pr=prompt: self.on_submit_text(pr))
            self.chips_lay.addWidget(btn)
        self.chips_lay.addStretch(1)

    def refresh(self) -> None:
        snap = self.steering.snapshot()
        st = snap["status"]
        state = st.get("state", "idle")
        step = st.get("step", "جاهز للأوامر")
        goal = st.get("goal", "")
        paused = bool(snap["paused"])
        imode = str(snap.get("interaction_mode", "autopilot"))
        pq = snap["pending_question"]

        if self.config.mode == "off":
            dot_col, working = "#FF453A", False
            compact_txt = "Pilot  ·  متوقف"
        elif state == "asking" or pq is not None:
            dot_col, working = "#FFD60A", False
            compact_txt = "سؤال بانتظار ردك"
        elif paused or state == "paused":
            dot_col, working = "#FFD60A", False
            compact_txt = "متوقف مؤقتاً"
        elif state == "working":
            dot_col, working = "#FFFFFF", True
            compact_txt = f"شغال · {step[:18]}" + ("…" if len(step) > 18 else "")
        elif state == "done":
            dot_col, working = "#32D74B", False
            compact_txt = "خلصت ✓"
        else:
            dot_col, working = "#32D74B", False
            compact_txt = t("hud_ready", get_lang(self.config))

        lang = get_lang(self.config)
        self.c_dot.set_status(dot_col, working=working)
        self.e_dot.set_status(dot_col, working=working)
        if state in ("working", "done", "asking", "paused") or self.config.mode == "off":
            self.c_status_lbl.setText(compact_txt)
            self.c_status_lbl.show()
            self.c_input.setPlaceholderText(t("hud_placeholder_steer", lang) if state == "working" else t("hud_placeholder", lang))
        else:
            self.c_status_lbl.hide()
            self.c_input.setPlaceholderText(t("hud_placeholder", lang))

        pause_icon = "play" if paused else "pause"
        self.c_pause_btn.setIcon(svg_icon(pause_icon, 13, "#FFD60A" if paused else "#EBEBF5"))
        self.e_pause_btn.setIcon(svg_icon(pause_icon, 13, "#FFD60A" if paused else "#EBEBF5"))

        if self.runtime_info_fn:
            badge_txt, app_name, model_name = self.runtime_info_fn()
            self.e_badge.setText(f"{badge_txt} ▾")
            self.c_ai_btn.setText(badge_txt)
            self.c_ai_btn.setToolTip(f"المساعد النشط: {app_name} — اضغط للتبديل")
            self.runtime_lbl.setText(f"{app_name}  ·  {model_name}" if model_name else app_name)
        elif self.is_agy_connected_fn and self.is_agy_connected_fn():
            self.e_badge.setText("AGY ▾")
            self.c_ai_btn.setText("AGY")
            self.runtime_lbl.setText("Antigravity CLI")
        elif self.is_ai_configured_fn():
            self.e_badge.setText("AI ▾")
            self.c_ai_btn.setText("AI")
            self.runtime_lbl.setText("Standalone AI")
        else:
            self.e_badge.setText("MCP ▾")
            self.c_ai_btn.setText("MCP")
            self.runtime_lbl.setText("MCP Server")

        if state == "working":
            banner_txt = f"جاري العمل  ·  {step}" if not goal else f"شغال: {goal[:34]}{'…' if len(goal) > 34 else ''}  ·  {step}"
        elif state == "done":
            banner_txt = "تم الانتهاء ✓"
        else:
            banner_txt = step if not goal else f"{goal[:48]}{'…' if len(goal) > 48 else ''}  ·  {step}"
        self.banner_lbl.setText(banner_txt)

        self._asking_border = pq is not None
        self._done_border = state == "done" and pq is None
        self._guide_border = imode == "guide" and pq is None and state != "done"

        if imode == "guide":
            self.e_mode_btn.setText(t("hud_mode_guide", lang))
            self.e_mode_btn.setIcon(svg_icon("compass", 12, "#F5B446"))
            self.e_mode_btn.setStyleSheet(
                "QPushButton { color: #F5B446; background: rgba(245, 180, 70, 0.13);"
                "border: 1px solid rgba(245, 180, 70, 0.34); border-radius: 7px;"
                "padding: 2px 8px; font-size: 10px; font-weight: 600; }"
                "QPushButton:hover { background: rgba(245, 180, 70, 0.22); }"
            )
        else:
            self.e_mode_btn.setText(t("hud_mode_auto", lang))
            self.e_mode_btn.setIcon(svg_icon("pilot", 12, "#EBEBF5"))
            self.e_mode_btn.setStyleSheet(
                "QPushButton { color: rgba(235, 235, 245, 0.84); background: rgba(255, 255, 255, 0.07);"
                "border: 1px solid rgba(255, 255, 255, 0.11); border-radius: 7px;"
                "padding: 2px 8px; font-size: 10px; font-weight: 600; }"
                "QPushButton:hover { background: rgba(255, 255, 255, 0.14); }"
            )
        if self._expanded and state == "idle":
            self._refresh_quick_chips()
        can_save_wf = bool(self.trace_count_fn and self.trace_count_fn() >= 2 and state in ("idle", "done"))
        self.save_wf_btn.setVisible(can_save_wf)
        self.update()

        # Auto-expand gently when agent starts working (without stealing focus!)
        if (
            not self._hidden
            and not self._expanded
            and self._last_state == "idle"
            and state == "working"
            and bool(self.config.get("hud", "auto_expand_on_activity", default=True))
        ):
            self.expand(focus_input=False)
        self._last_state = state

        # Render Ask-User prompt card if active
        q_id = pq["id"] if pq else -1
        if q_id != self._last_question_id:
            self._last_question_id = q_id
            while self.ask_opts_lay.count():
                it = self.ask_opts_lay.takeAt(0)
                if it.widget():
                    it.widget().deleteLater()
            if pq is not None:
                self.ask_body.setText(pq["question"])
                opts = pq.get("options") or []
                self.ask_opts_wrap.setVisible(bool(opts))
                for opt in opts:
                    btn = QPushButton(opt, self.ask_opts_wrap)
                    btn.setCursor(Qt.CursorShape.PointingHandCursor)
                    btn.setStyleSheet(
                        "QPushButton { background: rgba(255, 255, 255, 0.14); color: #F5F5F7;"
                        "border: 1px solid rgba(255, 255, 255, 0.22); border-radius: 8px;"
                        "padding: 4px 10px; font-size: 11px; font-weight: 600; }"
                        "QPushButton:hover { background: rgba(255, 255, 255, 0.24); }"
                    )
                    btn.clicked.connect(lambda _checked=False, o=opt: self.steering.submit_answer(o))
                    self.ask_opts_lay.addWidget(btn)
                self.ask_opts_lay.addStretch(1)
                self.ask_card.show()
            else:
                self.ask_card.hide()

        # Render new timeline entries cleanly
        timeline = snap["timeline"]
        if not timeline and self._last_rendered_id != -1:
            while self.feed_lay.count() > 1:
                it = self.feed_lay.takeAt(0)
                if it.widget():
                    it.widget().deleteLater()
            self._last_rendered_id = -1
        elif timeline and timeline[-1]["id"] != self._last_rendered_id:
            added = False
            for item in timeline:
                if item["id"] > self._last_rendered_id:
                    self._append_entry_widget(item)
                    self._last_rendered_id = item["id"]
                    added = True
            # Prune old widgets to keep memory tiny
            while self.feed_lay.count() > 65:
                it = self.feed_lay.takeAt(0)
                if it.widget():
                    it.widget().deleteLater()
            if added:
                QTimer.singleShot(15, self._scroll_bottom)

    def _show_ai_switcher_menu(self, anchor_btn: QPushButton) -> None:
        if not self.list_ai_backends_fn or not self.on_select_ai_backend:
            self.on_open_settings()
            return
        backends = self.list_ai_backends_fn()
        menu = QMenu(self)
        menu.setWindowFlags(menu.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        menu.setStyleSheet(
            "QMenu { background: #1d1d21; color: #F5F5F7; border: 1px solid rgba(255, 255, 255, 0.16);"
            "border-radius: 10px; padding: 5px; font-size: 11.5px; }"
            "QMenu::item { padding: 6px 16px; border-radius: 6px; }"
            "QMenu::item:selected { background: rgba(255, 255, 255, 0.14); }"
            "QMenu::separator { height: 1px; background: rgba(255, 255, 255, 0.10); margin: 4px 8px; }"
        )
        for item in backends:
            bid = str(item.get("id") or "")
            label = str(item.get("label") or bid)
            active = bool(item.get("active", False))
            available = bool(item.get("available", True))
            prefix = "✓  " if active else "    "
            act = menu.addAction(f"{prefix}{label}")
            act.setEnabled(available)
            act.triggered.connect(lambda _c=False, b=bid: self.on_select_ai_backend(b))

        menu.addSeparator()
        act_cfg = menu.addAction("إعدادات المساعدين والربط...")
        act_cfg.triggered.connect(self.on_open_settings)

        pos = anchor_btn.mapToGlobal(QPoint(0, anchor_btn.height() + 4))
        self._menu_open = True
        try:
            self.raise_()
            self.activateWindow()
            menu.exec(pos)
        finally:
            self._menu_open = False
