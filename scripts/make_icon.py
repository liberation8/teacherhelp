"""Generate the TeacherHelper application icon (assets/icon.png + assets/icon.ico).

Design: rounded blackboard-green to deep-navy tile, chalk-drawn speech bubble
holding a glowing lightbulb and rays. Rendered at 1024px and downsampled.
Requires Pillow (development dependency).
"""
from __future__ import annotations

import math
import random
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

CANVAS = 1024
OUT_PNG = 256
ICO_SIZES = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)]

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"

TOP = (22, 84, 66)      # blackboard green
BOTTOM = (9, 27, 48)    # deep navy
CHALK = (246, 248, 243)
WARM_CHALK = (254, 243, 199)
BULB_TOP = (254, 240, 138)
BULB_BOTTOM = (250, 204, 21)
METAL = (226, 232, 240)
METAL_DARK = (148, 163, 184)
CARBON = (22, 32, 46)


def vgradient(size: int, top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    grad = Image.new("RGB", (1, size))
    px = grad.load()
    for y in range(size):
        t = y / (size - 1)
        px[0, y] = tuple(round(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
    return grad.resize((size, size), Image.Resampling.BILINEAR).convert("RGBA")


def rounded_mask(size: int, margin: int, radius: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (margin, margin, size - margin, size - margin), radius=radius, fill=255
    )
    return mask


def chalk_texture(size: int, seed: int = 7) -> Image.Image:
    """Soft grainy alpha multiplier in [0.72, 1.0] used to roughen chalk strokes."""
    rng = random.Random(seed)
    grain = Image.new("L", (size // 8, size // 8), 200)
    px = grain.load()
    for y in range(grain.height):
        for x in range(grain.width):
            px[x, y] = 190 + rng.randint(-48, 48)
    grain = grain.filter(ImageFilter.GaussianBlur(0.7)).resize((size, size), Image.Resampling.BICUBIC)
    return grain


def bulb_glass(size: int, cx: int, cy: int, r: int) -> Image.Image:
    glass = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    grad = vgradient(size, BULB_TOP, BULB_BOTTOM)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)
    glass.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(glass)
    # Soft top-left highlight.
    d.ellipse((cx - 74, cy - 78, cx - 4, cy - 8), fill=(255, 255, 255, 95))
    # Warm chalk ring.
    d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=CHALK + (235,), width=30)
    return glass


def draw_icon() -> Image.Image:
    s = CANVAS
    tile = vgradient(s, TOP, BOTTOM)

    # Subtle chalk dust specks on the board.
    rng = random.Random(42)
    dust = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    dd = ImageDraw.Draw(dust)
    for _ in range(520):
        x, y = rng.randrange(s), rng.randrange(s)
        rr = rng.choice([2, 2, 3, 4, 5])
        dd.ellipse((x - rr, y - rr, x + rr, y + rr), fill=(255, 255, 255, rng.randrange(4, 12)))
    tile.alpha_composite(dust)

    mask = rounded_mask(s, 36, 210)
    canvas = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    canvas.paste(tile, (0, 0), mask)

    # Subtle inner rim.
    rim = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(rim).rounded_rectangle((72, 72, s - 72, s - 72), radius=180, outline=(255, 255, 255, 26), width=6)
    canvas.alpha_composite(Image.composite(rim, Image.new("RGBA", (s, s), (0, 0, 0, 0)), mask))

    # ---- Speech bubble (union of rounded box + tail) ----
    bubble_mask = Image.new("L", (s, s), 0)
    bd = ImageDraw.Draw(bubble_mask)
    bd.rounded_rectangle((176, 144, 848, 700), radius=158, fill=255)
    bd.polygon([(292, 676), (232, 842), (462, 684)], fill=255)

    fill_layer = Image.new("RGBA", (s, s), (222, 245, 230, 26))
    fill_layer.putalpha(ImageChops.multiply(bubble_mask, Image.new("L", (s, s), 26)))
    canvas.alpha_composite(fill_layer)

    # Outline = dilated mask minus eroded mask, roughened by chalk grain.
    k = 37
    outer = bubble_mask.filter(ImageFilter.MaxFilter(k))
    inner = bubble_mask.filter(ImageFilter.MinFilter(k))
    ring = ImageChops.subtract(outer, inner).filter(ImageFilter.GaussianBlur(1.2))
    grain = chalk_texture(s)
    ring = ImageChops.multiply(ring, grain)
    ring = ring.point(lambda v: min(255, int(v * 1.15)))
    chalk_layer = Image.new("RGBA", (s, s), CHALK + (255,))
    chalk_layer.putalpha(ring)
    canvas.alpha_composite(chalk_layer)

    # ---- Glow behind the bulb ----
    glow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((505 - 210, 380 - 210, 505 + 210, 380 + 210), fill=(253, 224, 71, 130))
    glow = glow.filter(ImageFilter.GaussianBlur(64))
    canvas.alpha_composite(glow)

    # ---- Rays (warm chalk) ----
    rays = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    rd = ImageDraw.Draw(rays)
    rc_x, rc_y = 505, 380
    for off in (-78, -52, -26, 0, 26, 52, 78):
        ang = math.radians(-90 + off)
        r0, r1 = 156, 206
        x0, y0 = rc_x + r0 * math.cos(ang), rc_y + r0 * math.sin(ang)
        x1, y1 = rc_x + r1 * math.cos(ang), rc_y + r1 * math.sin(ang)
        rd.line((x0, y0, x1, y1), fill=WARM_CHALK + (240,), width=20)
        for (px, py) in ((x0, y0), (x1, y1)):
            rd.ellipse((px - 10, py - 10, px + 10, py + 10), fill=WARM_CHALK + (240,))
    rays.putalpha(ImageChops.multiply(rays.getchannel("A"), grain))
    canvas.alpha_composite(rays)

    # ---- Bulb base (screw cap) ----
    cx, cy, r = 505, 392, 112
    base = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(base)
    bdraw.rounded_rectangle((446, 486, 564, 604), radius=28, fill=METAL + (255,))
    for gy in (520, 548, 576):
        bdraw.line((456, gy, 554, gy), fill=CARBON + (215,), width=13)
    bdraw.rounded_rectangle((486, 598, 524, 642), radius=14, fill=METAL_DARK + (255,))
    bdraw.rounded_rectangle((446, 486, 564, 604), radius=28, outline=CHALK + (215,), width=14)
    bdraw.rounded_rectangle((486, 598, 524, 642), radius=14, outline=CHALK + (170,), width=10)

    # ---- Glass bulb + filament ----
    glass = bulb_glass(s, cx, cy, r)
    canvas.alpha_composite(glass)
    canvas.alpha_composite(base)

    fil = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    fd = ImageDraw.Draw(fil)
    pts = [(452, 436), (478, 394), (505, 432), (532, 394), (558, 436)]
    fd.line(pts, fill=(255, 253, 245, 240), width=17, joint="curve")
    for (px, py) in pts:
        fd.ellipse((px - 9, py - 9, px + 9, py + 9), fill=(255, 253, 245, 240))
    # Small chalk text lines under the bulb inside the bubble.
    fd.line((432, 664, 578, 664), fill=CHALK + (170,), width=12)
    fd.line((466, 686, 544, 686), fill=CHALK + (130,), width=10)
    fil.putalpha(ImageChops.multiply(fil.getchannel("A"), grain))
    canvas.alpha_composite(fil)

    return canvas.resize((OUT_PNG, OUT_PNG), Image.Resampling.LANCZOS)


def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    icon = draw_icon()
    png_path = ASSETS / "icon.png"
    ico_path = ASSETS / "icon.ico"
    icon.save(png_path, format="PNG", optimize=True)
    icon.save(ico_path, format="ICO", sizes=ICO_SIZES)
    print(f"Wrote {png_path} ({png_path.stat().st_size} bytes)")
    print(f"Wrote {ico_path} ({ico_path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
