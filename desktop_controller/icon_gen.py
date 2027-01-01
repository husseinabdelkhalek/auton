from __future__ import annotations

import math
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

from .config import BASE_DIR

ASSETS_DIR = BASE_DIR / "assets"
ICON_ICO = ASSETS_DIR / "icon.ico"
ICON_PNG = ASSETS_DIR / "icon.png"
HEADER_PNG = ASSETS_DIR / "icon_32.png"


def _draw_rounded_rect(
    draw: ImageDraw.ImageDraw,
    box: tuple[float, float, float, float],
    radius: float,
    fill=None,
    outline=None,
    width: int = 1,
) -> None:
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def generate_icons(force: bool = False) -> tuple[Path, Path, Path]:
    """Generate crisp supersampled macOS-style smoked-glass squircle icons for Antigravity Pilot."""
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    if not force and ICON_ICO.exists() and ICON_PNG.exists() and HEADER_PNG.exists():
        return ICON_ICO, ICON_PNG, HEADER_PNG

    S = 1024
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # 1. Neutral smoked-glass charcoal gradient squircle (#232429 top-left -> #111215 bottom-right)
    bg = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    bg_px = bg.load()
    cx, cy = S * 0.36, S * 0.28
    max_d = S * 0.92
    for y in range(S):
        dy = (y - cy) / max_d
        dy2 = dy * dy
        for x in range(S):
            dx = (x - cx) / max_d
            t = min(1.0, math.sqrt(dx * dx + dy2))
            r = int(38 * (1 - t) + 17 * t)
            g = int(39 * (1 - t) + 18 * t)
            b = int(44 * (1 - t) + 21 * t)
            bg_px[x, y] = (r, g, b, 255)

    mask = Image.new("L", (S, S), 0)
    mdraw = ImageDraw.Draw(mask)
    pad = 52
    rad = 225
    _draw_rounded_rect(mdraw, (pad, pad, S - pad, S - pad), radius=rad, fill=255)
    img.paste(bg, (0, 0), mask)

    # 2. Subtle frosted top highlight sheen inside squircle
    sheen = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(sheen)
    sdraw.ellipse((140, -120, 884, 420), fill=(255, 255, 255, 24))
    sheen = sheen.filter(ImageFilter.GaussianBlur(radius=55))
    sheen_clipped = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sheen_clipped.paste(sheen, (0, 0), mask)
    img = Image.alpha_composite(img, sheen_clipped)

    # 3. Crisp frosted silver-white specular border rim
    rim = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    rdraw = ImageDraw.Draw(rim)
    _draw_rounded_rect(
        rdraw,
        (pad + 6, pad + 6, S - pad - 6, S - pad - 6),
        radius=rad - 6,
        outline=(255, 255, 255, 72),
        width=12,
    )
    img = Image.alpha_composite(img, rim)

    # 4. Soft ambient pearl-white halo behind Pilot wing/navigation glyph
    ambient = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    adraw = ImageDraw.Draw(ambient)
    adraw.ellipse((280, 260, 744, 724), fill=(245, 245, 247, 42))
    ambient = ambient.filter(ImageFilter.GaussianBlur(radius=64))
    img = Image.alpha_composite(img, ambient)

    # 5. Minimalist geometric Pilot navigation arrow / paper-wing glyph
    # Clean balanced diagonal flight vector pointing top-right
    wing = [
        (736, 288),  # nose tip (top-right)
        (256, 488),  # left trailing wing
        (468, 556),  # inner fuselage notch
        (536, 768),  # bottom trailing wing
    ]
    wing_shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(wing_shadow).polygon(
        [(x, y + 18) for (x, y) in wing],
        fill=(0, 0, 0, 95),
    )
    wing_shadow = wing_shadow.filter(ImageFilter.GaussianBlur(radius=20))
    img = Image.alpha_composite(img, wing_shadow)

    # Fill wing with soft pearl-white to brushed silver gradient
    w_mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(w_mask).polygon(wing, fill=255)
    w_grad = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    wg_px = w_grad.load()
    for y in range(280, 780):
        t = (y - 280) / 500.0
        v = int(248 * (1 - t) + 206 * t)
        b = int(250 * (1 - t) + 214 * t)
        for x in range(250, 750):
            wg_px[x, y] = (v, v, b, 255)
    w_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    w_layer.paste(w_grad, (0, 0), w_mask)
    img = Image.alpha_composite(img, w_layer)

    # Subtle crease line from nose tip to inner notch for 3D depth
    crease = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    cdraw = ImageDraw.Draw(crease)
    cdraw.line([(736, 288), (468, 556)], fill=(140, 145, 155, 110), width=10)
    img = Image.alpha_composite(img, crease)

    # Save PNGs + multi-resolution Windows ICO
    img.resize((256, 256), Image.Resampling.LANCZOS).save(ICON_PNG, format="PNG")
    img.resize((36, 36), Image.Resampling.LANCZOS).save(HEADER_PNG, format="PNG")
    img.save(
        ICON_ICO,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)],
    )
    return ICON_ICO, ICON_PNG, HEADER_PNG


if __name__ == "__main__":
    paths = generate_icons(force=True)
    print("Generated Pilot icons:", paths)
