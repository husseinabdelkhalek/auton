from __future__ import annotations

import re
from typing import Any

from PIL import Image, ImageDraw, ImageFilter

# High-precision secret patterns (avoids false positives on normal Arabic/English text)
_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # JWT tokens (header.payload.signature)
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "[REDACTED:JWT]"),
    # OpenAI / Anthropic / Stripe / ElevenLabs style sk- keys
    (re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{16,}\b"), "[REDACTED:API_KEY]"),
    # GitHub personal/fine-grained/OAuth tokens
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "[REDACTED:GH_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{24,}\b"), "[REDACTED:GH_TOKEN]"),
    # Google API keys
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"), "[REDACTED:GOOGLE_KEY]"),
    # AWS Access Key IDs
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED:AWS_KEY]"),
    # Bearer tokens in headers
    (re.compile(r"(?i)(Authorization\s*:\s*Bearer\s+)([A-Za-z0-9._-]{20,})"), r"\1[REDACTED:TOKEN]"),
]

_CARD_CANDIDATE_RE = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")

_PASSWORD_LABEL_HINTS = (
    "password",
    "passcode",
    "pin code",
    "cvv",
    "cvc",
    "كلمة المرور",
    "كلمة السر",
    "الرقم السري",
)


def _luhn_valid(digits: str) -> bool:
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    # Reject trivial sequences like 0000000000000
    if len(set(digits)) <= 2:
        return False
    total = 0
    rev = digits[::-1]
    for idx, ch in enumerate(rev):
        d = int(ch)
        if idx % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return (total % 10) == 0


def _redact_card_match(m: re.Match[str]) -> str:
    raw = m.group(0)
    digits = re.sub(r"\D", "", raw)
    if _luhn_valid(digits):
        return f"[REDACTED:CARD_*{digits[-4:]}]"
    return raw


def scrub_text(text: str) -> str:
    """Redact API keys, JWTs, Bearer tokens, and Luhn-valid payment card numbers locally."""
    if not text or len(text) < 13:
        return text
    out = text
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    out = _CARD_CANDIDATE_RE.sub(_redact_card_match, out)
    return out


def scrub_data(obj: Any) -> Any:
    """Recursively scrub strings inside dicts/lists without touching binary base64 images."""
    if isinstance(obj, str):
        return scrub_text(obj)
    if isinstance(obj, list):
        return [scrub_data(v) for v in obj]
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            if k == "image_base64":
                cleaned[k] = v
            else:
                cleaned[k] = scrub_data(v)
        return cleaned
    return obj


def is_sensitive_control_label(name: str, auto_id: str = "") -> bool:
    combo = f"{name} {auto_id}".lower()
    return any(h in combo for h in _PASSWORD_LABEL_HINTS)


def mask_sensitive_regions(
    img: Image.Image,
    screen_rects: list[tuple[int, int, int, int]],
    monitor_left: int,
    monitor_top: int,
    scale_x: float,
    scale_y: float,
) -> int:
    """
    Visually blur & redact password/sensitive field rectangles on a Pillow screenshot
    in <5ms before JPEG encoding. Returns the number of masked regions.
    """
    if not screen_rects:
        return 0

    w, h = img.size
    masked = 0
    draw = ImageDraw.Draw(img)

    for left, top, right, bottom in screen_rects:
        x1 = int(max(0, min(w - 1, round((left - monitor_left) / scale_x) - 3)))
        y1 = int(max(0, min(h - 1, round((top - monitor_top) / scale_y) - 3)))
        x2 = int(max(0, min(w, round((right - monitor_left) / scale_x) + 3)))
        y2 = int(max(0, min(h, round((bottom - monitor_top) / scale_y) + 3)))
        if (x2 - x1) < 6 or (y2 - y1) < 6:
            continue

        crop = img.crop((x1, y1, x2, y2)).filter(ImageFilter.GaussianBlur(radius=9))
        img.paste(crop, (x1, y1))
        # Subtle dark frosted redaction tint so masked fields are clearly marked
        draw.rectangle((x1, y1, x2, y2), fill=(24, 24, 28), outline=(90, 90, 100), width=1)
        masked += 1

    return masked


# Risk Tiers (0 = Read/Research, 1 = Reversible UI Action, 2 = Sensitive/Irreversible)
_TIER0_ACTIONS = frozenset({
    "status",
    "list_windows",
    "inspect_ui",
    "find_app",
    "find_account",
    "capture_screen",
    "youtube_deep_research",
    "youtube_inspect_video",
    "discover_site_api",
    "web_fetch_smart",
    "hud_update",
    "hud_check_messages",
    "annotate_screen",
    "wait",
})

_TIER2_SHELL_HINTS = (
    "remove-item",
    "del ",
    "erase ",
    "rmdir",
    "stop-process",
    "taskkill",
    "reg delete",
    "net user",
    "set-executionpolicy",
)


def classify_risk(action: str, params: dict[str, Any]) -> tuple[int, str]:
    """Classify an action into Risk Tier 0 (read), Tier 1 (reversible), or Tier 2 (sensitive)."""
    act = action.strip().lower()
    if act in _TIER0_ACTIONS:
        return 0, "read_only"
    if act == "clipboard_action" and str(params.get("action", "get")).lower() == "get":
        return 0, "clipboard_read"
    if act == "window_action" and str(params.get("action", "")).lower() == "get_active_url":
        return 0, "url_read"
    if act == "browser_dom_action" and str(params.get("action", "")).lower() in ("list_tabs", "get_content", "get_network_apis"):
        return 0, "browser_read"

    if act == "run_shell_command":
        cmd_low = str(params.get("command", "")).lower()
        if any(h in cmd_low for h in _TIER2_SHELL_HINTS):
            return 2, f"Sensitive shell command: {cmd_low[:60]}"
        return 1, "shell_command"

    if act == "window_action" and str(params.get("action", "")).lower() == "close":
        return 2, f"Close window ({params.get('title') or params.get('hwnd') or 'active'})"

    return 1, "standard_action"
