from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

# Enable Per-Monitor DPI awareness v2 so coordinates match physical screen pixels accurately.
def enable_dpi_awareness() -> None:
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


enable_dpi_awareness()

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

# Constants
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x01000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

WHEEL_DELTA = 120
SW_RESTORE = 9
SW_SHOW = 5
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
VK_ESCAPE = 0x1B
VK_F12 = 0x7B

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wt.DWORD),
        ("wParamL", wt.WORD),
        ("wParamH", wt.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_union",)
    _fields_ = [
        ("type", wt.DWORD),
        ("_union", _INPUT_UNION),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", wt.LONG), ("y", wt.LONG)]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wt.LONG),
        ("top", wt.LONG),
        ("right", wt.LONG),
        ("bottom", wt.LONG),
    ]


VK_MAP: dict[str, int] = {
    "backspace": 0x08, "bs": 0x08,
    "tab": 0x09,
    "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "lshift": 0xA0, "rshift": 0xA1,
    "ctrl": 0x11, "control": 0x11, "lctrl": 0xA2, "rctrl": 0xA3,
    "alt": 0x12, "menu": 0x12, "lalt": 0xA4, "ralt": 0xA5,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, " ": 0x20,
    "pageup": 0x21, "pgup": 0x21,
    "pagedown": 0x22, "pgdn": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "printscreen": 0x2C, "prtsc": 0x2C,
    "insert": 0x2D, "ins": 0x2D,
    "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "lwin": 0x5B, "windows": 0x5B, "super": 0x5B, "rwin": 0x5C,
    "apps": 0x5D,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73,
    "f5": 0x74, "f6": 0x75, "f7": 0x76, "f8": 0x77,
    "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    "numlock": 0x90,
    "scrolllock": 0x91,
    "volume_mute": 0xAD, "mute": 0xAD,
    "volume_down": 0xAE, "volume_up": 0xAF,
    "media_next": 0xB0, "media_prev": 0xB1, "media_stop": 0xB2, "media_play_pause": 0xB3,
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK_MAP[_c] = ord(_c.upper())
for _d in "0123456789":
    VK_MAP[_d] = ord(_d)

EXTENDED_VKS = {
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
    0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0xA3, 0xA5,
}

# Friendly aliases for common Windows apps
APP_ALIASES: dict[str, list[str]] = {
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "calc": ["calc.exe"],
    "paint": ["mspaint.exe"],
    "mspaint": ["mspaint.exe"],
    "explorer": ["explorer.exe"],
    "files": ["explorer.exe"],
    "cmd": ["cmd.exe"],
    "powershell": ["powershell.exe"],
    "terminal": ["wt.exe", "powershell.exe"],
    "settings": ["ms-settings:"],
    "chrome": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "chrome.exe",
    ],
    "edge": [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        "msedge.exe",
    ],
    "msedge": [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        "msedge.exe",
    ],
    "firefox": [
        r"C:\Program Files\Mozilla Firefox\firefox.exe",
        "firefox.exe",
    ],
    "vscode": [
        str(Path.home() / r"AppData\Local\Programs\Microsoft VS Code\Code.exe"),
        r"C:\Program Files\Microsoft VS Code\Code.exe",
        "code.cmd",
    ],
    "code": [
        str(Path.home() / r"AppData\Local\Programs\Microsoft VS Code\Code.exe"),
        r"C:\Program Files\Microsoft VS Code\Code.exe",
        "code.cmd",
    ],
    "snipping": ["SnippingTool.exe"],
    "taskmgr": ["taskmgr.exe"],
}


class ActionAbortedError(RuntimeError):
    """Raised when an action is stopped via F12 Kill Switch or user cancel."""


class UserTakeoverError(ActionAbortedError):
    """Raised when automation pauses due to Escx2, HUD Pause, or physical user mouse takeover."""


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    process: str
    x: int
    y: int
    width: int
    height: int
    is_minimized: bool
    is_foreground: bool

    def to_dict(self) -> dict:
        return {
            "hwnd": self.hwnd,
            "title": self.title,
            "process": self.process,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "is_minimized": self.is_minimized,
            "is_foreground": self.is_foreground,
        }


def _send_input(*inputs: INPUT) -> int:
    arr = (INPUT * len(inputs))(*inputs)
    return int(user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)))


def get_cursor_pos() -> tuple[int, int]:
    pt = POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def get_virtual_screen_bounds() -> dict[str, int]:
    # SM_XVIRTUALSCREEN=76, SM_YVIRTUALSCREEN=77, SM_CXVIRTUALSCREEN=78, SM_CYVIRTUALSCREEN=79
    return {
        "left": int(user32.GetSystemMetrics(76)),
        "top": int(user32.GetSystemMetrics(77)),
        "width": int(user32.GetSystemMetrics(78)),
        "height": int(user32.GetSystemMetrics(79)),
        "primary_width": int(user32.GetSystemMetrics(0)),
        "primary_height": int(user32.GetSystemMetrics(1)),
    }


def is_f12_pressed() -> bool:
    return bool(user32.GetAsyncKeyState(VK_F12) & 0x8000)


def is_esc_pressed() -> bool:
    return bool(user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000)


class Win32Engine:
    """Lightweight native Windows automation engine with smooth visible mouse movement."""

    def __init__(
        self,
        on_mouse_move: Callable[[int, int], None] | None = None,
        on_mouse_click: Callable[[int, int, str], None] | None = None,
        on_emergency_stop: Callable[[], None] | None = None,
        on_user_takeover: Callable[[str], None] | None = None,
        yield_on_user_move_fn: Callable[[], bool] | None = None,
        app_memory: object | None = None,
    ) -> None:
        self._stop_event = threading.Event()
        self._paused_event = threading.Event()
        self._action_lock = threading.Lock()
        self.on_mouse_move = on_mouse_move
        self.on_mouse_click = on_mouse_click
        self.on_emergency_stop = on_emergency_stop
        self.on_user_takeover = on_user_takeover
        self.yield_on_user_move_fn = yield_on_user_move_fn
        self.app_memory = app_memory

    def trigger_stop(self, notify: bool = True) -> None:
        self._stop_event.set()
        if notify and self.on_emergency_stop:
            try:
                self.on_emergency_stop()
            except Exception:
                pass

    def clear_stop(self) -> None:
        self._stop_event.clear()

    def set_paused(self, paused: bool) -> None:
        if paused:
            self._paused_event.set()
        else:
            self._paused_event.clear()

    def is_paused(self) -> bool:
        return self._paused_event.is_set()

    def _check_abort(self) -> None:
        if self._stop_event.is_set() or is_f12_pressed():
            already_stopped = self._stop_event.is_set()
            self.trigger_stop(notify=not already_stopped)
            raise ActionAbortedError("Action aborted by Emergency Stop (F12).")
        if self._paused_event.is_set():
            raise UserTakeoverError(
                "Automation is PAUSED (Esc×2, user takeover, or HUD Pause). Waiting for user resume."
            )

    def move_mouse(
        self,
        x: int,
        y: int,
        smooth: bool = True,
        duration_ms: int = 380,
    ) -> tuple[int, int]:
        with self._action_lock:
            self.clear_stop()
            return self._move_mouse_unlocked(x, y, smooth=smooth, duration_ms=duration_ms)

    def _move_mouse_unlocked(
        self,
        x: int,
        y: int,
        smooth: bool = True,
        duration_ms: int = 380,
    ) -> tuple[int, int]:
        tx, ty = int(round(x)), int(round(y))
        sx, sy = get_cursor_pos()
        dist = math.hypot(tx - sx, ty - sy)

        if not smooth or duration_ms <= 0 or dist < 3:
            self._check_abort()
            user32.SetCursorPos(tx, ty)
            if self.on_mouse_move:
                self.on_mouse_move(tx, ty)
            return tx, ty

        # Scale duration slightly by distance so short moves feel snappy and long moves feel smooth
        scaled_ms = max(120, min(duration_ms, int(duration_ms * min(1.0, (dist / 450.0) ** 0.5 + 0.35))))
        duration_s = scaled_ms / 1000.0

        # Subtle natural curve via quadratic Bezier control point
        mx, my = (sx + tx) / 2.0, (sy + ty) / 2.0
        perp_x, perp_y = -(ty - sy), (tx - sx)
        plen = math.hypot(perp_x, perp_y) or 1.0
        arc = min(28.0, dist * 0.08)
        cx = mx + (perp_x / plen) * arc
        cy = my + (perp_y / plen) * arc

        t0 = time.perf_counter()
        step_sleep = 0.012  # ~83 FPS smooth cursor glide, very low CPU
        expected_x, expected_y = sx, sy
        has_moved = False

        while True:
            self._check_abort()
            if has_moved and (self.yield_on_user_move_fn is None or self.yield_on_user_move_fn()):
                ax, ay = get_cursor_pos()
                if math.hypot(ax - expected_x, ay - expected_y) > 70:
                    self.set_paused(True)
                    if self.on_user_takeover:
                        try:
                            self.on_user_takeover("Mouse moved manually by user")
                        except Exception:
                            pass
                    raise UserTakeoverError("Paused: user physically moved the mouse (human takeover).")

            elapsed = time.perf_counter() - t0
            t = min(1.0, elapsed / duration_s)
            # Smoothstep cubic ease-in-out
            e = t * t * (3.0 - 2.0 * t)
            inv = 1.0 - e
            px = int(round(inv * inv * sx + 2 * inv * e * cx + e * e * tx))
            py = int(round(inv * inv * sy + 2 * inv * e * cy + e * e * ty))

            user32.SetCursorPos(px, py)
            expected_x, expected_y = px, py
            has_moved = True
            if self.on_mouse_move:
                self.on_mouse_move(px, py)

            if t >= 1.0:
                break
            time.sleep(step_sleep)

        user32.SetCursorPos(tx, ty)
        if self.on_mouse_move:
            self.on_mouse_move(tx, ty)
        return tx, ty

    def _mouse_button_flags(self, button: str) -> tuple[int, int]:
        b = button.lower()
        if b == "right":
            return MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
        if b == "middle":
            return MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
        return MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP

    def click(
        self,
        x: int | None = None,
        y: int | None = None,
        button: str = "left",
        clicks: int = 1,
        smooth: bool = True,
        duration_ms: int = 380,
    ) -> tuple[int, int]:
        with self._action_lock:
            self.clear_stop()
            if x is not None and y is not None:
                fx, fy = self._move_mouse_unlocked(x, y, smooth=smooth, duration_ms=duration_ms)
            else:
                fx, fy = get_cursor_pos()

            down_flag, up_flag = self._mouse_button_flags(button)
            for i in range(max(1, clicks)):
                self._check_abort()
                if self.on_mouse_click:
                    self.on_mouse_click(fx, fy, button)
                inp_down = INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dwFlags=down_flag))
                inp_up = INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dwFlags=up_flag))
                _send_input(inp_down)
                time.sleep(0.025)
                _send_input(inp_up)
                if i + 1 < clicks:
                    time.sleep(0.07)
            return fx, fy

    def drag(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        button: str = "left",
        smooth: bool = True,
        duration_ms: int = 450,
    ) -> tuple[int, int]:
        with self._action_lock:
            self.clear_stop()
            self._move_mouse_unlocked(x1, y1, smooth=smooth, duration_ms=min(duration_ms, 300))
            down_flag, up_flag = self._mouse_button_flags(button)
            if self.on_mouse_click:
                self.on_mouse_click(x1, y1, button)
            _send_input(INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dwFlags=down_flag)))
            time.sleep(0.05)
            try:
                fx, fy = self._move_mouse_unlocked(x2, y2, smooth=True, duration_ms=max(200, duration_ms))
            finally:
                _send_input(INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dwFlags=up_flag)))
            return fx, fy

    def scroll(
        self,
        amount: int,
        x: int | None = None,
        y: int | None = None,
        horizontal: bool = False,
        smooth: bool = True,
        duration_ms: int = 300,
    ) -> tuple[int, int]:
        with self._action_lock:
            self.clear_stop()
            if x is not None and y is not None:
                fx, fy = self._move_mouse_unlocked(x, y, smooth=smooth, duration_ms=duration_ms)
            else:
                fx, fy = get_cursor_pos()

            flag = MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL
            steps = abs(int(amount))
            direction = 1 if amount >= 0 else -1
            for _ in range(steps):
                self._check_abort()
                delta = ctypes.c_uint32(direction * WHEEL_DELTA).value
                _send_input(INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(mouseData=delta, dwFlags=flag)))
                time.sleep(0.02)
            return fx, fy

    def _send_vk(self, vk: int, key_up: bool = False) -> None:
        flags = 0
        if vk in EXTENDED_VKS:
            flags |= KEYEVENTF_EXTENDEDKEY
        if key_up:
            flags |= KEYEVENTF_KEYUP
        scan = user32.MapVirtualKeyW(vk, 0)
        _send_input(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags)))

    def _send_unicode_char(self, ch: str) -> None:
        # Handle UTF-16 surrogate pairs (e.g. emojis) as well as Arabic/Latin characters
        encoded = ch.encode("utf-16-le")
        for i in range(0, len(encoded), 2):
            code_unit = int.from_bytes(encoded[i : i + 2], "little")
            down = INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=code_unit, dwFlags=KEYEVENTF_UNICODE))
            up = INPUT(
                type=INPUT_KEYBOARD,
                ki=KEYBDINPUT(wVk=0, wScan=code_unit, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP),
            )
            _send_input(down, up)

    def type_text(self, text: str, interval_ms: int = 12, press_enter: bool = False) -> int:
        with self._action_lock:
            self.clear_stop()
            count = 0
            delay = max(0.0, interval_ms / 1000.0)
            for ch in text:
                self._check_abort()
                if ch == "\n":
                    self._send_vk(VK_MAP["enter"], False)
                    self._send_vk(VK_MAP["enter"], True)
                elif ch == "\t":
                    self._send_vk(VK_MAP["tab"], False)
                    self._send_vk(VK_MAP["tab"], True)
                elif ch == "\r":
                    continue
                else:
                    self._send_unicode_char(ch)
                count += 1
                if delay > 0:
                    time.sleep(delay)
            if press_enter:
                self._check_abort()
                time.sleep(0.03)
                self._send_vk(VK_MAP["enter"], False)
                self._send_vk(VK_MAP["enter"], True)
            return count

    def hotkey(self, keys: list[str]) -> list[str]:
        if not keys:
            raise ValueError("No keys provided.")
        vks: list[int] = []
        norm_keys: list[str] = []
        for k in keys:
            lk = k.strip().lower()
            if lk not in VK_MAP:
                raise ValueError(f"Unknown key: '{k}'")
            vks.append(VK_MAP[lk])
            norm_keys.append(lk)

        with self._action_lock:
            self.clear_stop()
            self._check_abort()
            pressed: list[int] = []
            try:
                for vk in vks:
                    self._send_vk(vk, False)
                    pressed.append(vk)
                    time.sleep(0.025)
                time.sleep(0.03)
            finally:
                for vk in reversed(pressed):
                    self._send_vk(vk, True)
                    time.sleep(0.015)
            return norm_keys

    def list_windows(self, include_untitled: bool = False) -> list[WindowInfo]:
        fg_hwnd = int(user32.GetForegroundWindow())
        results: list[WindowInfo] = []

        WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def _enum_cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length == 0 and not include_untitled:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if not title and not include_untitled:
                return True

            rect = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            w = rect.right - rect.left
            h = rect.bottom - rect.top
            if w <= 0 or h <= 0:
                return True

            pid = wt.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            proc_name = ""
            hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
            if hproc:
                try:
                    pbuf = ctypes.create_unicode_buffer(512)
                    psize = wt.DWORD(512)
                    if kernel32.QueryFullProcessImageNameW(hproc, 0, pbuf, ctypes.byref(psize)):
                        proc_name = Path(pbuf.value).name
                finally:
                    kernel32.CloseHandle(hproc)

            results.append(
                WindowInfo(
                    hwnd=int(hwnd),
                    title=title,
                    process=proc_name,
                    x=int(rect.left),
                    y=int(rect.top),
                    width=int(w),
                    height=int(h),
                    is_minimized=bool(user32.IsIconic(hwnd)),
                    is_foreground=(int(hwnd) == fg_hwnd),
                )
            )
            return True

        cb = WNDENUMPROC(_enum_cb)
        user32.EnumWindows(cb, 0)
        return results

    def focus_window(self, title: str | None = None, hwnd: int | None = None) -> WindowInfo:
        windows = self.list_windows()
        target_win: WindowInfo | None = None

        if hwnd is not None:
            for w in windows:
                if w.hwnd == int(hwnd):
                    target_win = w
                    break
        elif title:
            needle = title.strip().lower()
            # Prefer exact/substring match on title, then process name
            for w in windows:
                if needle in w.title.lower():
                    target_win = w
                    break
            if target_win is None:
                for w in windows:
                    if needle in w.process.lower():
                        target_win = w
                        break

        if target_win is None:
            raise ValueError(f"Window not found (title={title!r}, hwnd={hwnd!r}).")

        if user32.IsIconic(target_win.hwnd):
            user32.ShowWindow(target_win.hwnd, SW_RESTORE)
        else:
            user32.ShowWindow(target_win.hwnd, SW_SHOW)

        # Windows foreground lock workaround: briefly tap Alt key before SetForegroundWindow
        fg = user32.GetForegroundWindow()
        if fg != target_win.hwnd:
            self._send_vk(0x12, False)
            self._send_vk(0x12, True)
            user32.SetForegroundWindow(target_win.hwnd)
            user32.BringWindowToTop(target_win.hwnd)

        time.sleep(0.08)
        return target_win

    def launch_app(self, target: str, args: list[str] | None = None) -> dict[str, str]:
        raw = target.strip()
        if not raw:
            raise ValueError("App target cannot be empty.")

        low = raw.lower()
        resolved: str | None = None

        # 1. Check AppMemory knowledge base first
        if resolved is None and self.app_memory is not None:
            try:
                resolved = self.app_memory.resolve_launch_target(raw)
            except Exception:
                resolved = None

        # 2. Check built-in friendly aliases
        if resolved is None and low in APP_ALIASES:
            for candidate in APP_ALIASES[low]:
                if candidate.endswith(":"):
                    resolved = candidate
                    break
                if Path(candidate).exists():
                    resolved = candidate
                    break
                found = shutil.which(candidate)
                if found:
                    resolved = found
                    break

        # 3. Direct path or URI scheme
        if resolved is None:
            if "://" in raw or raw.startswith("ms-"):
                resolved = raw
            elif Path(raw).exists():
                resolved = raw
            else:
                found = shutil.which(raw) or shutil.which(raw + ".exe")
                if found:
                    resolved = found

        # 4. Search Start Menu shortcuts (.lnk)
        if resolved is None:
            start_dirs = [
                Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs",
                Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
            ]
            for sdir in start_dirs:
                if not sdir.exists():
                    continue
                for lnk in sdir.rglob("*.lnk"):
                    if low in lnk.stem.lower():
                        resolved = str(lnk)
                        break
                if resolved:
                    break

        if resolved is None:
            # Final attempt: let Windows shell resolve registered App Paths (e.g. winword, excel, spotify)
            try:
                os.startfile(raw)
                if self.app_memory is not None:
                    self.app_memory.increment_launch_count(raw)
                return {"launched": raw, "method": "os.startfile"}
            except Exception as exc:
                raise FileNotFoundError(f"Could not find or launch app '{raw}': {exc}") from exc

        if resolved.endswith(".lnk") or "://" in resolved or resolved.startswith("ms-"):
            os.startfile(resolved)
            if self.app_memory is not None:
                self.app_memory.increment_launch_count(raw)
            return {"launched": resolved, "method": "os.startfile"}

        cmd = [resolved] + (args or [])
        subprocess.Popen(cmd, close_fds=True)
        if self.app_memory is not None:
            self.app_memory.increment_launch_count(raw)
        return {"launched": resolved, "method": "subprocess"}
