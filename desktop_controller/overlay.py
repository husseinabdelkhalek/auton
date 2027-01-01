from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading
import time
from typing import Any, Callable

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPainterPath, QPen, QPolygonF
from PyQt6.QtWidgets import QWidget

from .uia import get_window_bounds
from .win_acrylic import make_overlay_click_through

_user32 = ctypes.windll.user32
_GA_ROOT = 2
_VK_LBUTTON = 0x01
_EVENT_SYSTEM_FOREGROUND = 0x0003
_EVENT_SYSTEM_MOVESIZEEND = 0x000B
_EVENT_OBJECT_LOCATIONCHANGE = 0x800B
_WINEVENT_OUTOFCONTEXT = 0x0000
_WINEVENT_SKIPOWNPROCESS = 0x0002

_WINEVENTPROC = ctypes.WINFUNCTYPE(
    None,
    wt.HANDLE,
    wt.DWORD,
    wt.HWND,
    wt.LONG,
    wt.LONG,
    wt.DWORD,
    wt.DWORD,
)

# Explicit 64-bit Win32 signatures to prevent HANDLE truncation on x64 Windows
_user32.SetWinEventHook.argtypes = [wt.DWORD, wt.DWORD, wt.HMODULE, _WINEVENTPROC, wt.DWORD, wt.DWORD, wt.DWORD]
_user32.SetWinEventHook.restype = wt.HANDLE
_user32.UnhookWinEvent.argtypes = [wt.HANDLE]
_user32.UnhookWinEvent.restype = wt.BOOL
_user32.WindowFromPoint.argtypes = [wt.POINT]
_user32.WindowFromPoint.restype = wt.HWND
_user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
_user32.GetAncestor.restype = wt.HWND
_user32.IsWindow.argtypes = [wt.HWND]
_user32.IsWindow.restype = wt.BOOL
_user32.IsIconic.argtypes = [wt.HWND]
_user32.IsIconic.restype = wt.BOOL
_user32.GetWindowTextLengthW.argtypes = [wt.HWND]
_user32.GetWindowTextLengthW.restype = ctypes.c_int
_user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short


def _phys_to_logical(px: int, py: int, pw: int, ph: int) -> tuple[int, int, int, int]:
    """Convert Win32 physical screen pixels to Qt logical coordinates across multi-monitor DPI."""
    screens = QGuiApplication.screens()
    for sc in screens:
        dpr = float(sc.devicePixelRatio() or 1.0)
        geo = sc.geometry()
        s_left = int(round(geo.left() * dpr))
        s_top = int(round(geo.top() * dpr))
        s_right = s_left + int(round(geo.width() * dpr))
        s_bottom = s_top + int(round(geo.height() * dpr))
        if s_left <= px < s_right and s_top <= py < s_bottom:
            lx = geo.left() + int(round((px - s_left) / dpr))
            ly = geo.top() + int(round((py - s_top) / dpr))
            lw = int(round(pw / dpr)) if pw > 0 else 0
            lh = int(round(ph / dpr)) if ph > 0 else 0
            return lx, ly, lw, lh

    primary = QGuiApplication.primaryScreen()
    dpr = float(primary.devicePixelRatio() or 1.0) if primary else 1.0
    return (
        int(round(px / dpr)),
        int(round(py / dpr)),
        int(round(pw / dpr)) if pw > 0 else 0,
        int(round(ph / dpr)) if ph > 0 else 0,
    )


def _root_hwnd(hwnd: int) -> int:
    if not hwnd:
        return 0
    try:
        r = int(_user32.GetAncestor(wt.HWND(hwnd), _GA_ROOT) or 0)
        return r or hwnd
    except Exception:
        return hwnd


def _window_title(hwnd: int) -> str:
    try:
        n = _user32.GetWindowTextLengthW(wt.HWND(hwnd))
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        _user32.GetWindowTextW(wt.HWND(hwnd), buf, n + 1)
        return buf.value.strip()
    except Exception:
        return ""


def _is_rect_occluded(target_hwnd: int, left: int, top: int, right: int, bottom: int, self_hwnd: int) -> bool:
    """5-point Z-order test using WindowFromPoint + GetAncestor(GA_ROOT)."""
    root_target = _root_hwnd(target_hwnd)
    if not root_target:
        return False
    cx = (left + right) // 2
    cy = (top + bottom) // 2
    dx = max(2, min(8, (right - left) // 4))
    dy = max(2, min(8, (bottom - top) // 4))
    pts = [
        (cx, cy),
        (left + dx, top + dy),
        (right - dx, top + dy),
        (left + dx, bottom - dy),
        (right - dx, bottom - dy),
    ]
    visible_hits = 0
    for px, py in pts:
        try:
            pt = wt.POINT(int(px), int(py))
            h = int(_user32.WindowFromPoint(pt) or 0)
            if not h:
                continue
            r = _root_hwnd(h)
            if r == root_target or h == self_hwnd:
                visible_hits += 1
        except Exception:
            continue
    return visible_hits < 3

_OVERLAY_FLAGS = (
    Qt.WindowType.FramelessWindowHint
    | Qt.WindowType.WindowStaysOnTopHint
    | Qt.WindowType.Tool
    | Qt.WindowType.WindowTransparentForInput
    | Qt.WindowType.WindowDoesNotAcceptFocus
)


class CursorOverlay(QWidget):
    """
    Ultra-lightweight PyQt6 click-through visual cursor indicator.
    - Thread-safe atomic target slot + coalesced signal wake-up.
    - Smooth anti-aliased pearl-white ring, frosted Pilot badge, and click ripple.
    - Auto-hides after 1.8s of inactivity -> 0% idle CPU.
    """

    WIN_W = 166
    WIN_H = 74
    TIP_X = 30
    TIP_Y = 32
    IDLE_HIDE_S = 1.8

    _wake_signal = pyqtSignal()

    def __init__(self, parent: QWidget | None, enabled_fn: Callable[[], bool]) -> None:
        super().__init__(None)
        self.enabled_fn = enabled_fn
        self._lock = threading.Lock()
        self._target_pos: tuple[int, int] | None = None
        self._last_event_ts: float = 0.0
        self._pending_click: tuple[int, int, str] | None = None
        self._force_hide = False

        self._last_drawn_pos: tuple[int, int] | None = None
        self._ripple_progress: float = -1.0  # 0.0 -> 1.0 when clicking
        self._ripple_color = QColor(245, 245, 247)

        self.setWindowFlags(_OVERLAY_FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedSize(self.WIN_W, self.WIN_H)
        self.move(-800, -800)

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._pump)
        self._wake_signal.connect(self._ensure_pumping, Qt.ConnectionType.QueuedConnection)

        self._hwnd_styled = False

    def _ensure_click_through(self) -> None:
        if not self._hwnd_styled:
            make_overlay_click_through(int(self.winId()))
            self._hwnd_styled = True

    def notify_move(self, x: int, y: int) -> None:
        if not self.enabled_fn():
            return
        with self._lock:
            self._target_pos = (int(x), int(y))
            self._last_event_ts = time.perf_counter()
            self._force_hide = False
        self._wake_signal.emit()

    def notify_click(self, x: int, y: int, button: str = "left") -> None:
        if not self.enabled_fn():
            return
        with self._lock:
            self._target_pos = (int(x), int(y))
            self._pending_click = (int(x), int(y), button)
            self._last_event_ts = time.perf_counter()
            self._force_hide = False
        self._wake_signal.emit()

    def hide_now(self) -> None:
        with self._lock:
            self._force_hide = True
            self._pending_click = None
        self._wake_signal.emit()

    def _ensure_pumping(self) -> None:
        if not self._timer.isActive():
            self._timer.start()
        self._pump()

    def _pump(self) -> None:
        now = time.perf_counter()
        with self._lock:
            force_hide = self._force_hide
            target = self._target_pos
            last_ts = self._last_event_ts
            click = self._pending_click
            self._pending_click = None
            if force_hide:
                self._force_hide = False
                self._target_pos = None

        if force_hide or not self.enabled_fn():
            self._ripple_progress = -1.0
            self._last_drawn_pos = None
            self.hide()
            self._timer.stop()
            return

        if click is not None:
            cx, cy, button = click
            self._ripple_color = QColor(255, 214, 10) if button == "right" else QColor(255, 255, 255)
            self._ripple_progress = 0.0
            target = (cx, cy)

        if target is not None and (not self.isVisible() or target != self._last_drawn_pos):
            self.move(target[0] - self.TIP_X, target[1] - self.TIP_Y)
            if not self.isVisible():
                self.show()
                self._ensure_click_through()
            self._last_drawn_pos = target

        if self._ripple_progress >= 0.0:
            self._ripple_progress += 0.14
            if self._ripple_progress > 1.0:
                self._ripple_progress = -1.0
            self.update()

        if self.isVisible() and (now - last_ts) >= self.IDLE_HIDE_S and self._ripple_progress < 0.0:
            with self._lock:
                if (now - self._last_event_ts) >= self.IDLE_HIDE_S:
                    self._target_pos = None
                    self._last_drawn_pos = None
                    self.hide()
                    self._timer.stop()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        tx, ty = float(self.TIP_X), float(self.TIP_Y)

        # 1. Click ripple animation
        if 0.0 <= self._ripple_progress <= 1.0:
            r = 12.0 + self._ripple_progress * 18.0
            alpha = int(210 * (1.0 - self._ripple_progress))
            col = QColor(self._ripple_color.red(), self._ripple_color.green(), self._ripple_color.blue(), alpha)
            p.setPen(QPen(col, 2.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(tx, ty), r, r)

        # 2. Subtle dark contrast ring + crisp pearl-white halo around tip
        p.setPen(QPen(QColor(0, 0, 0, 95), 4.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(tx, ty), 12.5, 12.5)

        p.setPen(QPen(QColor(245, 245, 247, 230), 2.0))
        p.drawEllipse(QPointF(tx, ty), 12.5, 12.5)

        # 3. Sleek pearl-white cursor pointer
        ptr = QPolygonF([
            QPointF(tx, ty),
            QPointF(tx, ty + 19),
            QPointF(tx + 5.5, ty + 13.5),
            QPointF(tx + 9.5, ty + 21),
            QPointF(tx + 12.5, ty + 19.5),
            QPointF(tx + 8.5, ty + 12),
            QPointF(tx + 15.5, ty + 11.5),
        ])
        p.setPen(QPen(QColor(18, 18, 22, 200), 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(QColor(248, 248, 250, 245))
        p.drawPolygon(ptr)

        # 4. Minimal frosted glass pill badge ("Pilot")
        pill_rect = QRectF(54.0, 20.0, 82.0, 26.0)
        path = QPainterPath()
        path.addRoundedRect(pill_rect, 13.0, 13.0)
        p.fillPath(path, QColor(24, 24, 28, 215))
        p.setPen(QPen(QColor(255, 255, 255, 58), 1.0))
        p.drawPath(path)

        # Tiny green/white indicator dot + crisp Pilot text
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(245, 245, 247, 230))
        p.drawEllipse(QPointF(67.0, 33.0), 3.0, 3.0)

        font = QFont("Segoe UI Variable Text", 9, QFont.Weight.DemiBold)
        p.setFont(font)
        p.setPen(QColor(245, 245, 247, 245))
        p.drawText(QRectF(75.0, 20.0, 54.0, 26.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, "Pilot")
        p.end()


class ScreenAnnotationOverlay(QWidget):
    """
    Frosted-glass click-through on-screen target highlighter & Sticky Guide Mode overlay.
    - Multi-monitor DPI aware (physical Win32 coords -> Qt logical coords).
    - Sticky Guide Mode: tracks target window via SetWinEventHook, hides automatically
      on Z-order occlusion, and auto-advances when the user clicks the highlighted target.
    - 0% idle CPU when hidden.
    """

    _show_sig = pyqtSignal(dict)
    _hide_sig = pyqtSignal()
    _sync_sig = pyqtSignal()

    def __init__(
        self,
        parent: QWidget | None,
        enabled_fn: Callable[[], bool],
        on_guide_event: Callable[[str, str], None] | None = None,
    ) -> None:
        super().__init__(None)
        self.enabled_fn = enabled_fn
        self.on_guide_event = on_guide_event
        self._is_point = True
        self._box_rect = QRectF(40, 40, 56, 56)
        self._label = ""
        self._accent = QColor(245, 245, 247)
        self._label_above = True
        self._hwnd_styled = False

        # Sticky Guide Mode state
        self._sticky = False
        self._auto_advance = False
        self._target_hwnd = 0
        self._target_title = ""
        self._rel_x = 0
        self._rel_y = 0
        self._phys_box = (0, 0, 0, 0)  # (left, top, right, bottom)
        self._occluded = False
        self._lbtn_was_down = False
        self._guide_queue: list[dict[str, Any]] = []
        self._win_hooks: list[int] = []
        self._hook_cb_ref: Any = None

        self.setWindowFlags(_OVERLAY_FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.move(-900, -900)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._hide_on_main)

        self._sticky_timer = QTimer(self)
        self._sticky_timer.setInterval(40)
        self._sticky_timer.timeout.connect(self._sync_sticky)

        self._show_sig.connect(self._render_on_main, Qt.ConnectionType.QueuedConnection)
        self._hide_sig.connect(self._hide_on_main, Qt.ConnectionType.QueuedConnection)
        self._sync_sig.connect(self._sync_sticky, Qt.ConnectionType.QueuedConnection)

    def _ensure_click_through(self) -> None:
        if not self._hwnd_styled:
            make_overlay_click_through(int(self.winId()))
            self._hwnd_styled = True

    def _install_win_hooks(self) -> None:
        if self._win_hooks:
            return
        try:
            def _cb(_hook, event, hwnd, _id_obj, _id_child, _tid, _ms):
                if not self._sticky:
                    return
                if event in (_EVENT_SYSTEM_FOREGROUND, _EVENT_SYSTEM_MOVESIZEEND) or (
                    event == _EVENT_OBJECT_LOCATIONCHANGE and int(hwnd or 0) == self._target_hwnd
                ):
                    self._sync_sig.emit()

            self._hook_cb_ref = _WINEVENTPROC(_cb)
            flags = _WINEVENT_OUTOFCONTEXT | _WINEVENT_SKIPOWNPROCESS
            for ev_min, ev_max in (
                (_EVENT_SYSTEM_FOREGROUND, _EVENT_SYSTEM_FOREGROUND),
                (_EVENT_SYSTEM_MOVESIZEEND, _EVENT_SYSTEM_MOVESIZEEND),
                (_EVENT_OBJECT_LOCATIONCHANGE, _EVENT_OBJECT_LOCATIONCHANGE),
            ):
                h = _user32.SetWinEventHook(ev_min, ev_max, 0, self._hook_cb_ref, 0, 0, flags)
                if h:
                    self._win_hooks.append(int(h))
        except Exception:
            pass

    def _remove_win_hooks(self) -> None:
        for h in self._win_hooks:
            try:
                _user32.UnhookWinEvent(wt.HANDLE(h))
            except Exception:
                pass
        self._win_hooks.clear()
        self._hook_cb_ref = None

    def hide_now(self) -> None:
        self._hide_sig.emit()

    def _hide_on_main(self) -> None:
        self._hide_timer.stop()
        self._sticky_timer.stop()
        self._remove_win_hooks()
        self._sticky = False
        self._auto_advance = False
        self._occluded = False
        self._lbtn_was_down = False
        self._guide_queue.clear()
        self.hide()

    def show_annotation(
        self,
        x: int,
        y: int,
        width: int = 0,
        height: int = 0,
        label: str = "",
        color: str = "#F5F5F7",
        duration_ms: int = 2200,
        hwnd: int = 0,
        sticky: bool = False,
        auto_advance: bool = False,
        guide_steps: list[dict[str, Any]] | None = None,
    ) -> None:
        if not self.enabled_fn():
            return
        clean_col = "#F5B446" if sticky and (not color or color.lower() in ("#f5f5f7", "#22d3ee")) else (
            "#F5F5F7" if not color or color.lower() == "#22d3ee" else str(color)
        )
        self._show_sig.emit({
            "x": int(x),
            "y": int(y),
            "width": int(width),
            "height": int(height),
            "label": str(label)[:64],
            "color": clean_col,
            "duration_ms": max(400, min(60000, int(duration_ms))),
            "hwnd": int(hwnd),
            "sticky": bool(sticky),
            "auto_advance": bool(auto_advance or sticky),
            "guide_steps": list(guide_steps) if guide_steps else [],
        })

    def _place_from_physical(self, px: int, py: int, pw: int, ph: int) -> None:
        self._is_point = pw <= 0 or ph <= 0
        if self._is_point:
            self._phys_box = (px - 28, py - 28, px + 28, py + 28)
            lx, ly, _, _ = _phys_to_logical(px, py, 0, 0)
            box_w, box_h = 56, 56
            box_x, box_y = lx - 28, ly - 28
        else:
            self._phys_box = (px, py, px + pw, py + ph)
            lx, ly, lw, lh = _phys_to_logical(px, py, pw, ph)
            box_w = max(28, min(1400, lw))
            box_h = max(24, min(900, lh))
            box_x, box_y = lx, ly

        pad_x = 56
        pad_top = 46
        pad_bot = 44
        win_w = max(240, box_w + pad_x * 2)
        win_h = box_h + pad_top + pad_bot
        win_x = box_x - pad_x
        win_y = box_y - pad_top

        self._box_rect = QRectF(float(pad_x), float(pad_top), float(box_w), float(box_h))
        self._label_above = box_y >= 46
        self.setFixedSize(win_w, win_h)
        self.move(win_x, win_y)

    def _render_on_main(self, payload: dict[str, Any]) -> None:
        self._hide_timer.stop()
        self._sticky_timer.stop()

        steps = payload.get("guide_steps") or []
        if steps:
            first = steps[0]
            self._guide_queue = list(steps[1:])
            px = int(first.get("x", payload["x"]))
            py = int(first.get("y", payload["y"]))
            pw = int(first.get("width", payload["width"]))
            ph = int(first.get("height", payload["height"]))
            label = str(first.get("label", payload["label"]))[:64]
            sticky = True
            auto_advance = True
            color_str = str(first.get("color", "#F5B446"))
            duration_ms = int(first.get("duration_ms", 30000))
        else:
            self._guide_queue = []
            px = payload["x"]
            py = payload["y"]
            pw = payload["width"]
            ph = payload["height"]
            label = payload["label"]
            sticky = payload["sticky"]
            auto_advance = payload["auto_advance"]
            color_str = payload["color"]
            duration_ms = payload["duration_ms"]

        self._label = label
        qc = QColor(color_str)
        self._accent = qc if qc.isValid() else QColor(245, 245, 247)
        self._place_from_physical(px, py, pw, ph)

        self._sticky = sticky
        self._auto_advance = auto_advance
        self._occluded = False
        self._lbtn_was_down = False
        self._target_hwnd = int(payload.get("hwnd") or 0)
        if self._sticky and not self._target_hwnd:
            self._target_hwnd = int(_user32.GetForegroundWindow() or 0)

        if self._sticky and self._target_hwnd:
            self._target_title = _window_title(self._target_hwnd) or "التطبيق"
            wb, _ = get_window_bounds(self._target_hwnd)
            if wb:
                self._rel_x = px - wb[0]
                self._rel_y = py - wb[1]
            self._install_win_hooks()
            self._sticky_timer.start()
        else:
            self._remove_win_hooks()

        self.show()
        self._ensure_click_through()
        self.update()
        self._hide_timer.start(duration_ms)

    def _sync_sticky(self) -> None:
        if not self._sticky or not self._target_hwnd:
            return
        if not _user32.IsWindow(wt.HWND(self._target_hwnd)) or _user32.IsIconic(wt.HWND(self._target_hwnd)):
            if not self._occluded:
                self._occluded = True
                self.hide()
                if self.on_guide_event:
                    short_name = self._target_title[:28]
                    self.on_guide_event("occluded", f"ارجع لنافذة {short_name} للمتابعة")
            return

        wb, _ = get_window_bounds(self._target_hwnd)
        if wb:
            pw = 0 if self._is_point else (self._phys_box[2] - self._phys_box[0])
            ph = 0 if self._is_point else (self._phys_box[3] - self._phys_box[1])
            nx = wb[0] + self._rel_x
            ny = wb[1] + self._rel_y
            cur_x = (self._phys_box[0] + 28) if self._is_point else self._phys_box[0]
            cur_y = (self._phys_box[1] + 28) if self._is_point else self._phys_box[1]
            if abs(nx - cur_x) > 1 or abs(ny - cur_y) > 1:
                self._place_from_physical(nx, ny, pw, ph)
                self.update()

        l, t, r, b = self._phys_box
        occluded = _is_rect_occluded(self._target_hwnd, l, t, r, b, int(self.winId()))
        if occluded:
            if not self._occluded:
                self._occluded = True
                self.hide()
                if self.on_guide_event:
                    short_name = self._target_title[:28]
                    self.on_guide_event("occluded", f"ارجع لنافذة {short_name} للمتابعة")
            return

        if self._occluded:
            self._occluded = False
            self.show()
            self._ensure_click_through()
            self.update()
            if self.on_guide_event:
                self.on_guide_event("resumed", self._label or "متابعة الإرشاد")

        # Auto-Advance on user left-click inside highlighted box
        if self._auto_advance:
            down = bool(_user32.GetAsyncKeyState(_VK_LBUTTON) & 0x8000)
            if self._lbtn_was_down and not down:
                pt = wt.POINT()
                if _user32.GetCursorPos(ctypes.byref(pt)):
                    if l <= pt.x <= r and t <= pt.y <= b:
                        done_lbl = self._label
                        if self.on_guide_event:
                            self.on_guide_event("step_done", f"تم: {done_lbl}" if done_lbl else "تمت الخطوة ✓")
                        if self._guide_queue:
                            nxt = self._guide_queue.pop(0)
                            self._render_on_main({
                                "x": int(nxt.get("x", 0)),
                                "y": int(nxt.get("y", 0)),
                                "width": int(nxt.get("width", 0)),
                                "height": int(nxt.get("height", 0)),
                                "label": str(nxt.get("label", ""))[:64],
                                "color": str(nxt.get("color", "#F5B446")),
                                "duration_ms": int(nxt.get("duration_ms", 30000)),
                                "hwnd": self._target_hwnd,
                                "sticky": True,
                                "auto_advance": True,
                                "guide_steps": [],
                            })
                        else:
                            self._hide_on_main()
                        return
            self._lbtn_was_down = down

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = self._box_rect

        if self._is_point:
            c = r.center()
            p.setPen(QPen(QColor(0, 0, 0, 110), 4.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(c, 22.0, 22.0)

            p.setPen(QPen(QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 230), 2.0))
            p.drawEllipse(c, 22.0, 22.0)
            p.setPen(QPen(QColor(255, 255, 255, 160), 1.4))
            p.drawEllipse(c, 13.0, 13.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self._accent)
            p.drawEllipse(c, 3.5, 3.5)
        else:
            path = QPainterPath()
            path.addRoundedRect(r, 10.0, 10.0)
            p.fillPath(path, QColor(255, 255, 255, 18))

            # Dark outer hairline for contrast on bright backgrounds
            p.setPen(QPen(QColor(0, 0, 0, 110), 3.6))
            p.drawPath(path)

            p.setPen(QPen(QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 220), 1.8))
            p.drawPath(path)

        if self._label:
            font = QFont()
            font.setFamilies(["Segoe UI Variable Text", "Dubai", "Segoe UI"])
            font.setPointSize(9)
            font.setWeight(QFont.Weight.DemiBold)
            p.setFont(font)

            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(self._label)
            pill_w = min(float(self.width() - 16), max(96.0, tw + 28.0))
            px = max(8.0, min(float(self.width()) - pill_w - 8.0, r.center().x() - pill_w / 2.0))
            py = 8.0 if self._label_above else (r.bottom() + 10.0)
            pill = QRectF(px, py, pill_w, 28.0)

            ppath = QPainterPath()
            ppath.addRoundedRect(pill, 14.0, 14.0)
            p.fillPath(ppath, QColor(22, 22, 26, 228))
            p.setPen(QPen(QColor(255, 255, 255, 56), 1.0))
            p.drawPath(ppath)

            p.setPen(QColor(245, 245, 247, 245))
            p.drawText(pill, Qt.AlignmentFlag.AlignCenter, self._label)

        p.end()
