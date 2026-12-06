"""
Instagram account assets for Era of AI (@eraof_ai20). Builds files only; posts nothing.

* "Start here" carousel: 5 slides at 1080x1350 in the carousel "cards" style
  (who we are, what you get, how we source, follow + newsletter, CTA), with an
  alt text per slide, written to storage/brand_kit/start_here/.
* Highlight covers: 1080x1920 for Launches / Explainers / Tools, logo-free
  "A · Signal" look (ink background, teal/violet/pink), artwork kept inside the
  centre circle Instagram crops to. Written to storage/brand_kit/highlights/.

    python manage.py ig-assets
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from src.alt_text import alt_texts, slide_text
from src.carousel_generator import CTA_NOTE, _DeckRenderer, get_font
from src.style_rotator import get_style_theme

ROOT_DIR = Path(__file__).resolve().parent.parent
BRAND_KIT_DIR = ROOT_DIR / "storage" / "brand_kit"
START_HERE_DIR = BRAND_KIT_DIR / "start_here"
HIGHLIGHTS_DIR = BRAND_KIT_DIR / "highlights"

IG_HANDLE = "@eraof_ai20"
INK = (10, 12, 22)
TEAL = (45, 226, 200)
VIOLET = (139, 92, 246)
PINK = (236, 72, 153)
WHITE = (246, 247, 251)

SLIDE_SIZE = (1080, 1350)
COVER_SIZE = (1080, 1920)
# Instagram shows a highlight cover as a circle cut from the centre of the frame.
# All artwork stays inside this radius around the centre (with room to spare).
SAFE_RADIUS = 380

# --------------------------------------------------------------------------- copy
# Only claims the account can stand behind: the bio, the pinned message and the
# formats the pipeline actually produces. No numbers.
START_HERE_SLIDES: List[Dict[str, Any]] = [
    {"kind": "cover", "kicker": "START HERE",
     "text": "Era of AI: what AI labs ship, explained for builders"},
    {"kind": "info", "kicker": "WHAT YOU GET",
     "text": "Reels on what shipped. Carousels on how it works. A daily brief in Stories.",
     "extra_label": "THREE KINDS OF POSTS", "extra": "Launches · How it works · Tools you can use"},
    {"kind": "info", "kicker": "HOW WE SOURCE",
     "text": "Official sources only: lab blogs, docs, papers and release notes.",
     "extra_label": "EVERY POST", "extra": "Links its source. Made with AI tools; the facts come from the source."},
    {"kind": "info", "kicker": "STAY IN THE LOOP",
     "text": "Follow for AI updates you can use, every day.",
     "extra_label": "WEEKLY EMAIL", "extra": "The week's AI updates in one email. Link in bio."},
    {"kind": "cta", "variant": "send", "text": "Send this to someone who builds with AI"},
]

HIGHLIGHTS: Dict[str, Dict[str, Any]] = {
    "launches": {"title": "Launches", "pillar": "launches", "colors": (TEAL, VIOLET)},
    "explainers": {"title": "Explainers", "pillar": "how_it_works", "colors": (VIOLET, PINK)},
    "tools": {"title": "Tools", "pillar": "tools", "colors": (PINK, TEAL)},
}

AVENIR = "/System/Library/Fonts/Avenir Next.ttc"


def _avenir(px: int, weight: str = "Heavy") -> ImageFont.FreeTypeFont:
    idx = {"Bold": 0, "Demi": 2, "Medium": 5, "Regular": 7, "Heavy": 8}[weight]
    try:
        return ImageFont.truetype(AVENIR, px, index=idx)
    except OSError:
        return get_font(px, bold=weight in ("Bold", "Demi", "Heavy"))


# ----------------------------------------------------------------- drawing helpers
def _stops(t: np.ndarray, stops) -> Image.Image:
    out = np.zeros(t.shape + (3,), np.float32)
    n = len(stops) - 1
    for i in range(n):
        lo, hi = i / n, (i + 1) / n
        m = (t >= lo) & (t <= hi)
        local = ((t - lo) / (hi - lo))[m][:, None]
        c0, c1 = np.array(stops[i], np.float32), np.array(stops[i + 1], np.float32)
        out[m] = c0 + (c1 - c0) * local
    return Image.fromarray(out.clip(0, 255).astype(np.uint8), "RGB")


def linear_gradient(size: Tuple[int, int], stops, angle_deg: float = 135) -> Image.Image:
    w, h = size
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    a = math.radians(angle_deg)
    t = x * math.cos(a) + y * math.sin(a)
    t = (t - t.min()) / (t.max() - t.min() + 1e-6)
    return _stops(t, stops)


def radial_glow(size: Tuple[int, int], center, radius: float, color, strength: float = 0.55) -> Image.Image:
    w, h = size
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    d = np.sqrt((x - center[0]) ** 2 + (y - center[1]) ** 2) / radius
    a = np.clip(1 - d, 0, 1) ** 2.2 * strength
    layer = np.zeros((h, w, 4), np.uint8)
    layer[..., :3] = color
    layer[..., 3] = (a * 255).astype(np.uint8)
    return Image.fromarray(layer, "RGBA")


def _mask(size: Tuple[int, int], draw_fn) -> Image.Image:
    m = Image.new("L", size, 0)
    draw_fn(ImageDraw.Draw(m))
    return m


def _paint(img: Image.Image, mask: Image.Image, colors: Tuple[tuple, tuple], angle: float = 90) -> None:
    """Fill `mask` with a gradient spanning the mask's own bounding box (full colour range on the shape)."""
    box = mask.getbbox()
    if not box:
        return
    w, h = box[2] - box[0], box[3] - box[1]
    img.paste(linear_gradient((w, h), list(colors), angle), box[:2], mask.crop(box))


def _thick_polyline(md: ImageDraw.ImageDraw, pts, width: int) -> None:
    md.line(pts, fill=255, width=width, joint="curve")
    r = width / 2
    for x, y in (pts[0], pts[-1]):
        md.ellipse((x - r, y - r, x + r, y + r), fill=255)


def signal_avatar(size: int = 1080, k: int = 2) -> Image.Image:
    """The logo-free 'A · Signal' mark (white A + broadcast mast), as used for the profile picture."""
    W = size * k
    bg = linear_gradient((W, W), [(14, 18, 34), INK], 90).convert("RGBA")
    bg.alpha_composite(radial_glow((W, W), (W * 0.62, W * 0.38), W * 0.55, VIOLET, 0.35))
    c = W / 2
    f = _avenir(int(W * 0.40))
    d = ImageDraw.Draw(bg)
    a_box = d.textbbox((0, 0), "A", font=f)
    a_w = a_box[2] - a_box[0]
    gap, bar_w = W * 0.035, W * 0.085
    x0 = c - (a_w + gap + bar_w) / 2
    l, t, r, b = d.textbbox((0, 0), "A", font=f)
    d.text((x0 + a_w / 2 - (r - l) / 2 - l, W * 0.52 - (b - t) / 2 - t), "A", font=f, fill=WHITE)
    bx0, bx1, top, base_y = x0 + a_w + gap, x0 + a_w + gap + bar_w, W * 0.40, W * 0.70
    _paint(bg, _mask((W, W), lambda md: md.rounded_rectangle((bx0, top, bx1, base_y), radius=bar_w * 0.25,
                                                             fill=255)), (TEAL, VIOLET))
    dot = ((bx0 + bx1) / 2, top - W * 0.075)
    rr = bar_w * 0.62
    bg.alpha_composite(radial_glow((W, W), dot, W * 0.16, TEAL, 0.9))
    ImageDraw.Draw(bg).ellipse((dot[0] - rr, dot[1] - rr, dot[0] + rr, dot[1] + rr), fill=TEAL)
    for i, rad in enumerate((W * 0.10, W * 0.16)):
        arc = _mask((W, W), lambda md, rad=rad: md.arc((dot[0] - rad, dot[1] - rad, dot[0] + rad, dot[1] + rad),
                                                       start=-60, end=-15, fill=255, width=int(W * 0.022)))
        mix = 0.4 + 0.4 * i
        bg.paste(tuple(int(TEAL[j] + (VIOLET[j] - TEAL[j]) * mix) for j in range(3)), (0, 0), arc)
    return bg.convert("RGB").resize((size, size), Image.LANCZOS)


def circle_crop(img: Image.Image, size: int) -> Image.Image:
    small = img.resize((size, size), Image.LANCZOS).convert("RGBA")
    m = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(m).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    small.putalpha(m.resize((size, size), Image.LANCZOS))
    return small


# ------------------------------------------------------------- Start here carousel
def brand_theme() -> Dict[str, Any]:
    """The 'cards' carousel theme in the brand colours (ink, teal, violet)."""
    t = dict(get_style_theme("keynote"))
    t.update({
        "name": "brand", "badge_label": "OFFICIAL SOURCES ONLY",
        "bg_gradient_top": (22, 24, 48), "bg_gradient_bottom": INK,
        "grid_color": (30, 34, 62), "stage_tint_rgb": VIOLET, "stage_tint_alpha": 0.06,
        "card_fill": (18, 21, 40), "card_sub_fill": (24, 28, 52),
        "card_outline": (52, 58, 96), "card_shadow": (3, 4, 10),
        "accent_rgb": TEAL, "secondary_accent_rgb": VIOLET,
        "text_rgb": WHITE, "muted_text_rgb": (160, 168, 194),
        "title_on_bg_rgb": WHITE, "title_shadow_rgb": (4, 5, 12),
        "tag_bg_rgb": (22, 40, 52), "tag_text_rgb": TEAL,
    })
    return t


class _StartHereRenderer(_DeckRenderer):
    """The carousel 'cards' family with the IG handle, the new avatar and an 'info' slide kind."""

    def __init__(self, out_dir: Path, prefix: str = "start_here"):
        super().__init__({"title": "Start here", "source_url": ""}, brand_theme(), "cards", SLIDE_SIZE,
                         prefix, "Era of AI", None, "", None)
        self.out_dir = out_dir
        self.handle = IG_HANDLE
        self.cta_note = CTA_NOTE
        self.logo = circle_crop(signal_avatar(200, k=2), 50)

    def _save(self, img: Image.Image, n: int) -> None:
        path = self.out_dir / f"{self.prefix}_{n}.png"
        img.convert("RGB").save(path, "PNG")
        self.paths.append(str(path))

    def _src(self, s: Dict[str, Any]) -> str:
        return self.handle

    def _cards_info(self, s: Dict[str, Any]) -> None:
        img = self.base.copy()
        d = ImageDraw.Draw(img)
        self._cards_chrome(img, d, s)
        extra = (s["extra_label"], s["extra"]) if s.get("extra") else None
        self._cards_card_text(img, d, s, s["kicker"], s["text"], 60, 46, True, extra)
        self._save(img, s["index"])


def start_here_plan() -> List[Dict[str, Any]]:
    slides = [dict(s) for s in START_HERE_SLIDES]
    for i, s in enumerate(slides, start=1):
        s["index"], s["total"] = i, len(slides)
    return slides


def start_here_alt_texts(slides: Optional[List[Dict[str, Any]]] = None) -> List[str]:
    return alt_texts(slides or start_here_plan(), handle=IG_HANDLE, note=CTA_NOTE)


def build_start_here(out_dir: Path = START_HERE_DIR) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    slides = start_here_plan()
    renderer = _StartHereRenderer(out_dir)
    paths = renderer.render(slides)
    alts = start_here_alt_texts(slides)
    manifest = {
        "account": IG_HANDLE,
        "size": f"{SLIDE_SIZE[0]}x{SLIDE_SIZE[1]}",
        "slides": [{"file": Path(p).name, "alt_text": a, "slide_text": slide_text(s, IG_HANDLE, CTA_NOTE)}
                   for p, a, s in zip(paths, alts, slides)],
        "alt_texts": alts,
        "note": "Pin this post on the profile. Built locally; nothing was published.",
    }
    (out_dir / "start_here.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
    return {"slides": paths, "alt_texts": alts, "manifest": str(out_dir / "start_here.json")}


# ----------------------------------------------------------------- highlight covers
def _icon_launches(W: int, cx: float, cy: float, s: float, colors) -> Image.Image:
    """A rocket: something new going out."""
    def body_pts():
        tip, bottom, half = cy - s * 1.0, cy + s * 0.50, s * 0.40
        left, right = [], []
        for i in range(41):
            t = i / 40
            y = tip + (bottom - tip) * t
            w = half * math.sin(min(1.0, t / 0.6) * math.pi / 2) * (1 - 0.15 * max(0.0, (t - 0.6) / 0.4))
            left.append((cx - w, y))
            right.append((cx + w, y))
        return left + right[::-1]

    def draw(md):
        md.polygon(body_pts(), fill=255)
        for sx in (-1, 1):  # fins
            md.polygon([(cx + sx * s * 0.30, cy + s * 0.02), (cx + sx * s * 0.78, cy + s * 0.55),
                        (cx + sx * s * 0.74, cy + s * 0.78), (cx + sx * s * 0.30, cy + s * 0.50)], fill=255)
        wr = s * 0.15  # window
        md.ellipse((cx - wr, cy - s * 0.38 - wr, cx + wr, cy - s * 0.38 + wr), fill=0)
        md.polygon([(cx - s * 0.20, cy + s * 0.62), (cx + s * 0.20, cy + s * 0.62), (cx, cy + s * 1.02)],
                   fill=255)  # flame
    return _mask((W, int(W * 16 / 9)), draw)


def _icon_explainers(W: int, cx: float, cy: float, s: float, colors) -> Image.Image:
    """Three connected nodes: how the pieces fit together."""
    pts = [(cx, cy - s * 0.78), (cx - s * 0.80, cy + s * 0.58), (cx + s * 0.80, cy + s * 0.58)]
    def draw(md):
        for a, b in ((0, 1), (1, 2), (2, 0)):
            md.line([pts[a], pts[b]], fill=255, width=int(s * 0.13))
        for i, (x, y) in enumerate(pts):
            r = s * (0.36 if i == 0 else 0.30)
            md.ellipse((x - r, y - r, x + r, y + r), fill=255)
    return _mask((W, int(W * 16 / 9)), draw)


def _icon_tools(W: int, cx: float, cy: float, s: float, colors) -> Image.Image:
    """Code brackets with a slash: something you can open and use."""
    w = int(s * 0.17)
    def draw(md):
        _thick_polyline(md, [(cx - s * 0.42, cy - s * 0.62), (cx - s * 1.0, cy), (cx - s * 0.42, cy + s * 0.62)], w)
        _thick_polyline(md, [(cx + s * 0.42, cy - s * 0.62), (cx + s * 1.0, cy), (cx + s * 0.42, cy + s * 0.62)], w)
        _thick_polyline(md, [(cx + s * 0.20, cy - s * 0.78), (cx - s * 0.20, cy + s * 0.78)], w)
    return _mask((W, int(W * 16 / 9)), draw)


ICONS = {"launches": _icon_launches, "explainers": _icon_explainers, "tools": _icon_tools}


def highlight_cover(key: str, k: int = 2) -> Image.Image:
    spec = HIGHLIGHTS[key]
    c1, c2 = spec["colors"]
    W, H = COVER_SIZE[0] * k, COVER_SIZE[1] * k
    cx, cy = W / 2, H / 2
    img = linear_gradient((W, H), [(16, 19, 38), INK], 90).convert("RGBA")
    img.alpha_composite(radial_glow((W, H), (cx, cy), W * 0.62, c1, 0.30))
    img.alpha_composite(radial_glow((W, H), (cx + W * 0.16, cy - W * 0.14), W * 0.40, c2, 0.22))
    # thin guide ring at the edge of the safe circle
    ring_r = SAFE_RADIUS * k
    ring = _mask((W, H), lambda md: md.ellipse((cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r),
                                               outline=255, width=int(5 * k)))
    _paint(img, ring.point(lambda v: int(v * 0.55)), (c1, c2), 135)
    mask = ICONS[key](W, cx, cy, 215 * k, (c1, c2))
    img.alpha_composite(radial_glow((W, H), (cx, cy), W * 0.30, c1, 0.25))
    _paint(img, mask, (c1, c2), 60)
    return img.convert("RGB").resize(COVER_SIZE, Image.LANCZOS)


def highlights_preview(covers: Dict[str, Image.Image]) -> Image.Image:
    """Each cover as Instagram shows it (circle) plus the full 9:16 frame."""
    col, pad = 340, 30
    sheet = Image.new("RGB", (pad + col * len(covers), 760), (250, 250, 250))
    d = ImageDraw.Draw(sheet)
    for i, (key, img) in enumerate(covers.items()):
        x = pad + i * col
        top = (img.height - img.width) // 2
        square = img.crop((0, top, img.width, top + img.width))
        sheet.paste(c := circle_crop(square, 180), (x, 30), c)
        sheet.paste(c := circle_crop(square, 66), (x + 200, 140), c)
        d.text((x, 225), HIGHLIGHTS[key]["title"], font=_avenir(26, "Demi"), fill=(30, 30, 30))
        sheet.paste(img.resize((252, 448), Image.LANCZOS), (x, 280))
    return sheet


def build_highlights(out_dir: Path = HIGHLIGHTS_DIR) -> Dict[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    covers = {key: highlight_cover(key) for key in HIGHLIGHTS}
    written: Dict[str, str] = {}
    for key, img in covers.items():
        path = out_dir / f"highlight_{key}.png"
        img.save(path, "PNG")
        written[key] = str(path)
    highlights_preview(covers).save(out_dir / "preview.png")
    written["preview"] = str(out_dir / "preview.png")
    return written


def build_all(base_dir: Path = BRAND_KIT_DIR) -> Dict[str, Any]:
    return {"start_here": build_start_here(base_dir / "start_here"),
            "highlights": build_highlights(base_dir / "highlights")}
