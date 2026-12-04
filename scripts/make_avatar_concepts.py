#!/usr/bin/env python3
"""
Profile-picture concepts for Era of AI, rendered with PIL at 4x and downsampled.

Each concept is built for the circle crop every platform applies and for the size
people actually see it at (~110 px in the feed), so shapes are bold, centred and
high-contrast. Output: storage/brand_kit/concepts/<name>.png (1080x1080) plus
preview.png, which shows every concept as a circle at feed, profile and full size.

    .venv/bin/python scripts/make_avatar_concepts.py
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "storage" / "brand_kit" / "concepts"
LOGO = ROOT / "storage" / "era_of_ai_logo.jpg"
S = 1080          # output size
K = 4             # supersampling factor
W = S * K

INK = (10, 12, 22)
TEAL = (45, 226, 200)
VIOLET = (139, 92, 246)
PINK = (236, 72, 153)
WHITE = (246, 247, 251)

AVENIR = "/System/Library/Fonts/Avenir Next.ttc"


def font(px: int, weight: str = "Heavy") -> ImageFont.FreeTypeFont:
    idx = {"Bold": 0, "Demi": 2, "Medium": 5, "Regular": 7, "Heavy": 8}[weight]
    return ImageFont.truetype(AVENIR, px, index=idx)


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def linear_gradient(size, stops, angle_deg=135):
    """RGB gradient across `size` along `angle_deg` through the given colour stops."""
    w, h = size
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    a = math.radians(angle_deg)
    t = (x * math.cos(a) + y * math.sin(a))
    t = (t - t.min()) / (t.max() - t.min() + 1e-6)
    return _stops(t, stops)


def conic_gradient(size, stops, rotate_deg=-90):
    w, h = size
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    ang = (np.degrees(np.arctan2(y - h / 2, x - w / 2)) - rotate_deg) % 360 / 360.0
    return _stops(ang, stops)


def _stops(t, stops):
    out = np.zeros(t.shape + (3,), np.float32)
    n = len(stops) - 1
    for i in range(n):
        lo, hi = i / n, (i + 1) / n
        m = (t >= lo) & (t <= hi)
        local = ((t - lo) / (hi - lo))[m][:, None]
        c0, c1 = np.array(stops[i], np.float32), np.array(stops[i + 1], np.float32)
        out[m] = c0 + (c1 - c0) * local
    return Image.fromarray(out.clip(0, 255).astype(np.uint8), "RGB")


def radial_glow(size, center, radius, color, strength=0.55):
    """A soft additive glow, returned as an RGBA layer."""
    w, h = size
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    d = np.sqrt((x - center[0]) ** 2 + (y - center[1]) ** 2) / radius
    a = np.clip(1 - d, 0, 1) ** 2.2 * strength
    layer = np.zeros((h, w, 4), np.uint8)
    layer[..., :3] = color
    layer[..., 3] = (a * 255).astype(np.uint8)
    return Image.fromarray(layer, "RGBA")


def text_center(draw, cx, cy, text, f, fill):
    l, t, r, b = draw.textbbox((0, 0), text, font=f)
    draw.text((cx - (r - l) / 2 - l, cy - (b - t) / 2 - t), text, font=f, fill=fill)


def mask_from(draw_fn) -> Image.Image:
    m = Image.new("L", (W, W), 0)
    draw_fn(ImageDraw.Draw(m))
    return m


def finish(img: Image.Image) -> Image.Image:
    return img.convert("RGB").resize((S, S), Image.LANCZOS)


# --------------------------------------------------------------------------- A
def concept_signal() -> Image.Image:
    """'AI' wordmark whose I is a broadcast mast: news going out, in two shapes."""
    bg = linear_gradient((W, W), [(14, 18, 34), INK], 90).convert("RGBA")
    bg.alpha_composite(radial_glow((W, W), (W * 0.62, W * 0.38), W * 0.55, VIOLET, 0.35))
    c = W / 2
    f = font(int(W * 0.40))
    # Letter A, white
    d = ImageDraw.Draw(bg)
    a_box = d.textbbox((0, 0), "A", font=f)
    a_w = a_box[2] - a_box[0]
    gap = W * 0.035
    bar_w = W * 0.085
    total = a_w + gap + bar_w
    x0 = c - total / 2
    base_y = W * 0.70
    text_center(d, x0 + a_w / 2, W * 0.52, "A", f, WHITE)
    # The mast: a gradient bar topped with a signal dot and two broadcast arcs
    bx0, bx1 = x0 + a_w + gap, x0 + a_w + gap + bar_w
    top = W * 0.40
    grad = linear_gradient((W, W), [TEAL, VIOLET], 90)
    m = mask_from(lambda md: md.rounded_rectangle((bx0, top, bx1, base_y), radius=bar_w * 0.25, fill=255))
    bg.paste(grad, (0, 0), m)
    dot_c = ((bx0 + bx1) / 2, top - W * 0.075)
    r = bar_w * 0.62
    bg.alpha_composite(radial_glow((W, W), dot_c, W * 0.16, TEAL, 0.9))
    ImageDraw.Draw(bg).ellipse((dot_c[0] - r, dot_c[1] - r, dot_c[0] + r, dot_c[1] + r), fill=TEAL)
    for i, rad in enumerate((W * 0.10, W * 0.16)):
        arc = mask_from(lambda md, rad=rad: md.arc((dot_c[0] - rad, dot_c[1] - rad, dot_c[0] + rad, dot_c[1] + rad),
                                                   start=-60, end=-15, fill=255, width=int(W * 0.022)))
        bg.paste(lerp(TEAL, VIOLET, 0.4 + 0.4 * i), (0, 0), arc)
    return finish(bg)


# --------------------------------------------------------------------------- B
def concept_ring() -> Image.Image:
    """A thick spectrum ring (the 'era') around a heavy 'Ai': reads as a live badge."""
    bg = Image.new("RGBA", (W, W), INK + (255,))
    bg.alpha_composite(radial_glow((W, W), (W / 2, W / 2), W * 0.5, VIOLET, 0.25))
    c = W / 2
    ring = conic_gradient((W, W), [TEAL, VIOLET, PINK, TEAL], rotate_deg=-90)
    outer, inner = W * 0.40, W * 0.32
    m = mask_from(lambda md: (md.ellipse((c - outer, c - outer, c + outer, c + outer), fill=255),
                              md.ellipse((c - inner, c - inner, c + inner, c + inner), fill=0)))
    glow = m.filter(ImageFilter.GaussianBlur(W * 0.03))
    halo = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    halo.paste(ring, (0, 0), glow.point(lambda v: int(v * 0.6)))
    bg.alpha_composite(halo)
    bg.paste(ring, (0, 0), m)
    text_center(ImageDraw.Draw(bg), c, c * 1.01, "Ai", font(int(W * 0.30)), WHITE)
    return finish(bg)


# --------------------------------------------------------------------------- C
def concept_spark() -> Image.Image:
    """Gradient disc with a bold 'E' whose middle bar launches an AI spark: Era, moving forward."""
    bg = linear_gradient((W, W), [(24, 30, 72), VIOLET, TEAL], 135).convert("RGBA")
    bg.alpha_composite(radial_glow((W, W), (W * 0.3, W * 0.25), W * 0.6, WHITE, 0.12))
    d = ImageDraw.Draw(bg)
    x0, x1 = W * 0.30, W * 0.62
    t = W * 0.085
    ys = (W * 0.29, W * 0.50 - t / 2, W * 0.71 - t)
    d.rounded_rectangle((x0, ys[0], x0 + t, ys[2] + t), radius=t * 0.3, fill=WHITE)            # spine
    d.rounded_rectangle((x0, ys[0], x1, ys[0] + t), radius=t * 0.3, fill=WHITE)                # top
    d.rounded_rectangle((x0, ys[2], x1, ys[2] + t), radius=t * 0.3, fill=WHITE)                # bottom
    d.rounded_rectangle((x0, ys[1], x1 - W * 0.06, ys[1] + t), radius=t * 0.3, fill=WHITE)     # middle
    # 4-point AI sparkle at the end of the middle bar
    sc = (x1 + W * 0.07, W * 0.50)
    big, small = W * 0.11, W * 0.028
    pts = []
    for k in range(8):
        ang = math.pi / 4 * k - math.pi / 2
        rad = big if k % 2 == 0 else small
        pts.append((sc[0] + rad * math.cos(ang), sc[1] + rad * math.sin(ang)))
    bg.alpha_composite(radial_glow((W, W), sc, W * 0.18, WHITE, 0.55))
    ImageDraw.Draw(bg).polygon(pts, fill=WHITE)
    return finish(bg)


# --------------------------------------------------------------------------- D
def concept_orbit() -> Image.Image:
    """The existing glowing logo, framed by a fine spectrum ring: continuity with the old brand."""
    bg = Image.new("RGBA", (W, W), (3, 6, 16, 255))
    c = W / 2
    if LOGO.exists():
        logo = Image.open(LOGO).convert("RGB")
        side = int(W * 0.66)
        logo = logo.resize((side, side), Image.LANCZOS)
        lm = mask_from(lambda md: md.ellipse((c - side / 2, c - side / 2, c + side / 2, c + side / 2), fill=255))
        lm = lm.filter(ImageFilter.GaussianBlur(W * 0.01))
        canvas = Image.new("RGB", (W, W), (3, 6, 16))
        canvas.paste(logo, (int(c - side / 2), int(c - side / 2)))
        bg.paste(canvas, (0, 0), lm)
    ring = conic_gradient((W, W), [TEAL, VIOLET, PINK, TEAL])
    outer, inner = W * 0.43, W * 0.405
    m = mask_from(lambda md: (md.ellipse((c - outer, c - outer, c + outer, c + outer), fill=255),
                              md.ellipse((c - inner, c - inner, c + inner, c + inner), fill=0)))
    bg.paste(ring, (0, 0), m)
    return finish(bg)


CONCEPTS = {
    "A_signal": ("A · Signal", concept_signal),
    "B_ring": ("B · Spectrum ring", concept_ring),
    "C_spark": ("C · Spark E", concept_spark),
    "D_orbit": ("D · Orbit (current logo)", concept_orbit),
}


def circle(img: Image.Image, size: int) -> Image.Image:
    small = img.resize((size, size), Image.LANCZOS).convert("RGBA")
    m = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(m).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    small.putalpha(m.resize((size, size), Image.LANCZOS))
    return small


def preview(images) -> Image.Image:
    """Each concept as Instagram shows it: feed (56 px), profile (150 px), large (320 px)."""
    col, pad = 380, 30
    sheet = Image.new("RGB", (col * len(images) + pad, 700), (250, 250, 250))
    d = ImageDraw.Draw(sheet)
    for i, (label, img) in enumerate(images):
        x = pad + i * col
        d.text((x, 20), label, font=font(30, "Demi"), fill=(20, 20, 20))
        sheet.paste(c := circle(img, 320), (x, 70), c)
        sheet.paste(c := circle(img, 150), (x, 420), c)
        sheet.paste(c := circle(img, 56), (x + 180, 470), c)
        d.text((x, 590), "profile 150 px  ·  feed 56 px", font=font(20, "Medium"), fill=(110, 110, 110))
    return sheet


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rendered = []
    for key, (label, fn) in CONCEPTS.items():
        img = fn()
        img.save(OUT / f"{key}.png")
        rendered.append((label, img))
        print(OUT / f"{key}.png")
    preview(rendered).save(OUT / "preview.png")
    print(OUT / "preview.png")


if __name__ == "__main__":
    main()
