from __future__ import annotations

import ctypes
import ctypes.wintypes as wt

user32 = ctypes.windll.user32
dwmapi = ctypes.windll.dwmapi

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWA_COLOR_NONE = 0xFFFFFFFE

DWMWCP_DONOTROUND = 1
DWMWCP_ROUND = 2
DWMWCP_ROUNDSMALL = 3

WCA_ACCENT_POLICY = 19
ACCENT_DISABLED = 0
ACCENT_ENABLE_GRADIENT = 1
ACCENT_ENABLE_TRANSPARENTGRADIENT = 2
ACCENT_ENABLE_BLURBEHIND = 3
ACCENT_ENABLE_ACRYLICBLURBEHIND = 4

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020


class ACCENT_POLICY(ctypes.Structure):
    _fields_ = [
        ("AccentState", ctypes.c_int),
        ("AccentFlags", ctypes.c_int),
        ("GradientColor", ctypes.c_uint32),  # AABBGGRR
        ("AnimationId", ctypes.c_int),
    ]


class WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
    _fields_ = [
        ("Attribute", ctypes.c_int),
        ("Data", ctypes.POINTER(ACCENT_POLICY)),
        ("SizeOfData", ctypes.c_size_t),
    ]


def _set_accent(hwnd: int, state: int, flags: int, tint_abgr: int) -> bool:
    if not hwnd:
        return False
    try:
        set_wca = user32.SetWindowCompositionAttribute
    except AttributeError:
        return False

    policy = ACCENT_POLICY(
        AccentState=state,
        AccentFlags=flags,
        GradientColor=ctypes.c_uint32(tint_abgr).value,
        AnimationId=0,
    )
    data = WINDOWCOMPOSITIONATTRIBDATA(
        Attribute=WCA_ACCENT_POLICY,
        Data=ctypes.pointer(policy),
        SizeOfData=ctypes.sizeof(policy),
    )
    try:
        return bool(set_wca(wt.HWND(hwnd), ctypes.byref(data)))
    except Exception:
        return False


def enable_acrylic(hwnd: int, tint_abgr: int = 0xA81D1A19, round_small: bool = False) -> None:
    """Apply real Windows 11 Frosted Acrylic glass blur + rounded corners on a frameless translucent window."""
    if not hwnd:
        return
    try:
        dark = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(wt.HWND(hwnd), DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(dark), ctypes.sizeof(dark))
        corner = ctypes.c_int(DWMWCP_ROUNDSMALL if round_small else DWMWCP_ROUND)
        dwmapi.DwmSetWindowAttribute(wt.HWND(hwnd), DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(corner), ctypes.sizeof(corner))
        none_border = ctypes.c_uint32(DWMWA_COLOR_NONE)
        dwmapi.DwmSetWindowAttribute(wt.HWND(hwnd), DWMWA_BORDER_COLOR, ctypes.byref(none_border), ctypes.sizeof(none_border))
    except Exception:
        pass
    _set_accent(hwnd, ACCENT_ENABLE_ACRYLICBLURBEHIND, 2, tint_abgr)


def set_acrylic_drag_mode(hwnd: int, dragging: bool, tint_abgr: int = 0xA81D1A19) -> None:
    """Temporarily switch Acrylic -> flat TransparentGradient during drag for 144Hz zero-lag motion on Win11."""
    if not hwnd:
        return
    if dragging:
        _set_accent(hwnd, ACCENT_ENABLE_TRANSPARENTGRADIENT, 2, 0xCC1D1A19)
    else:
        _set_accent(hwnd, ACCENT_ENABLE_ACRYLICBLURBEHIND, 2, tint_abgr)


def make_tool_window(hwnd: int) -> None:
    """Hide floating window from Alt+Tab / taskbar while keeping it clickable and focusable."""
    if not hwnd:
        return
    try:
        style = user32.GetWindowLongW(wt.HWND(hwnd), GWL_EXSTYLE)
        user32.SetWindowLongW(wt.HWND(hwnd), GWL_EXSTYLE, style | WS_EX_TOOLWINDOW)
        user32.SetWindowPos(wt.HWND(hwnd), 0, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)
    except Exception:
        pass


def make_overlay_click_through(hwnd: int) -> None:
    """Ensure transparent click-through overlay widgets never steal focus and have no Win11 shadow box."""
    if not hwnd:
        return
    try:
        no_round = ctypes.c_int(DWMWCP_DONOTROUND)
        dwmapi.DwmSetWindowAttribute(wt.HWND(hwnd), DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(no_round), ctypes.sizeof(no_round))
    except Exception:
        pass
    try:
        style = user32.GetWindowLongW(wt.HWND(hwnd), GWL_EXSTYLE)
        user32.SetWindowLongW(
            wt.HWND(hwnd),
            GWL_EXSTYLE,
            style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
        )
    except Exception:
        pass
