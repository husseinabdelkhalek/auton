from __future__ import annotations

import base64
import hashlib
import io
import time
from dataclasses import dataclass
from pathlib import Path

import mss
from PIL import Image, ImageDraw

from .config import SCREENSHOT_DIR
from .privacy import mask_sensitive_regions
from .win32_engine import get_cursor_pos


@dataclass
class CaptureResult:
    jpeg_bytes: bytes
    base64_jpeg: str
    file_path: str
    monitor_left: int
    monitor_top: int
    screen_width: int
    screen_height: int
    image_width: int
    image_height: int
    cursor_x: int
    cursor_y: int
    scale_x: float
    scale_y: float
    frame_hash: str = ""
    masked_regions: int = 0

    def metadata(self) -> dict:
        return {
            "file_path": self.file_path,
            "monitor_left": self.monitor_left,
            "monitor_top": self.monitor_top,
            "screen_width": self.screen_width,
            "screen_height": self.screen_height,
            "image_width": self.image_width,
            "image_height": self.image_height,
            "cursor_x": self.cursor_x,
            "cursor_y": self.cursor_y,
            "scale_x": round(self.scale_x, 4),
            "scale_y": round(self.scale_y, 4),
        }


def get_monitors() -> list[dict]:
    with mss.mss() as sct:
        return [
            {
                "index": idx,
                "left": int(m["left"]),
                "top": int(m["top"]),
                "width": int(m["width"]),
                "height": int(m["height"]),
            }
            for idx, m in enumerate(sct.monitors)
        ]


def grab_thumb_bytes(region: tuple[int, int, int, int] | None = None, monitor_index: int = 1) -> bytes:
    """Ultra-fast (<12ms) 64x36 grayscale frame thumbnail for local pixel-diff verification."""
    with mss.mss() as sct:
        if region is not None:
            rx, ry, rw, rh = region
            box = {"left": int(rx), "top": int(ry), "width": max(1, int(rw)), "height": max(1, int(rh))}
        else:
            monitors = sct.monitors
            idx = monitor_index if 0 <= monitor_index < len(monitors) else 1
            box = monitors[idx]
        raw = sct.grab(box)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    return img.convert("L").resize((64, 36), Image.Resampling.BILINEAR).tobytes()


def thumb_mad_diff(prev_bytes: bytes, curr_bytes: bytes) -> float:
    """Compute Mean Absolute Difference (0.0..1.0) between two 64x36 grayscale thumbnails in <1ms."""
    if not prev_bytes or not curr_bytes or len(prev_bytes) != len(curr_bytes):
        return 1.0
    total = sum(abs(a - b) for a, b in zip(prev_bytes, curr_bytes))
    return total / (255.0 * len(prev_bytes))


def capture_screen(
    monitor_index: int = 1,
    region: tuple[int, int, int, int] | None = None,
    max_width: int = 1280,
    jpeg_quality: int = 75,
    draw_cursor: bool = True,
    save_file: bool = True,
    mask_rects: list[tuple[int, int, int, int]] | None = None,
) -> CaptureResult:
    """Fast GDI screen capture via mss + lightweight Pillow JPEG compression."""
    with mss.mss() as sct:
        if region is not None:
            rx, ry, rw, rh = region
            grab_box = {"left": int(rx), "top": int(ry), "width": max(1, int(rw)), "height": max(1, int(rh))}
        else:
            monitors = sct.monitors
            idx = monitor_index if 0 <= monitor_index < len(monitors) else 1
            grab_box = monitors[idx]

        raw = sct.grab(grab_box)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

    src_w, src_h = img.size
    mon_left = int(grab_box["left"])
    mon_top = int(grab_box["top"])
    cx, cy = get_cursor_pos()

    # Resize to keep payload fast and lightweight while preserving exact coordinate mapping
    if max_width > 0 and src_w > max_width:
        ratio = max_width / float(src_w)
        new_w = max_width
        new_h = max(1, int(round(src_h * ratio)))
        img = img.resize((new_w, new_h), Image.Resampling.BILINEAR)
    else:
        new_w, new_h = src_w, src_h

    scale_x = src_w / float(new_w)
    scale_y = src_h / float(new_h)

    # Privacy Shield: visually blur & redact password fields in <5ms before JPEG encoding
    masked_count = 0
    if mask_rects:
        masked_count = mask_sensitive_regions(img, mask_rects, mon_left, mon_top, scale_x, scale_y)

    # Optionally draw a subtle crisp crosshair ring at the current cursor position so AI sees where the mouse is
    if draw_cursor:
        rel_x = (cx - mon_left) / scale_x
        rel_y = (cy - mon_top) / scale_y
        if 0 <= rel_x < new_w and 0 <= rel_y < new_h:
            draw = ImageDraw.Draw(img)
            r = 8
            draw.ellipse((rel_x - r, rel_y - r, rel_x + r, rel_y + r), outline=(0, 229, 255), width=2)
            draw.ellipse((rel_x - 2, rel_y - 2, rel_x + 2, rel_y + 2), fill=(0, 229, 255))

    # Fast 64x36 grayscale signature for zero-token identical-frame deduplication
    thumb = img.convert("L").resize((64, 36), Image.Resampling.BILINEAR)
    frame_hash = hashlib.md5(thumb.tobytes()).hexdigest()

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=max(30, min(95, jpeg_quality)), optimize=False)
    jpeg_bytes = buf.getvalue()

    saved_path = ""
    if save_file:
        SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
        out_path = SCREENSHOT_DIR / "latest_screen.jpg"
        tmp_path = SCREENSHOT_DIR / f"tmp_{int(time.time() * 1000)}.jpg"
        tmp_path.write_bytes(jpeg_bytes)
        try:
            tmp_path.replace(out_path)
            saved_path = str(out_path)
        except Exception:
            saved_path = str(tmp_path)

    return CaptureResult(
        jpeg_bytes=jpeg_bytes,
        base64_jpeg=base64.b64encode(jpeg_bytes).decode("ascii"),
        file_path=saved_path,
        monitor_left=mon_left,
        monitor_top=mon_top,
        screen_width=src_w,
        screen_height=src_h,
        image_width=new_w,
        image_height=new_h,
        cursor_x=cx,
        cursor_y=cy,
        scale_x=scale_x,
        scale_y=scale_y,
        frame_hash=frame_hash,
        masked_regions=masked_count,
    )
