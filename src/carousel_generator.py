"""
Carousel, Story and daily Story-brief renderers for Era of AI.

Follows reports/AI news social format playbook.md:
- Carousels: 1080x1350 (4:5, the widest ratio the IG Graph API accepts; env CAROUSEL_SIZE
  may select 1080x1440) with every text element inside the centred 3:4 grid crop
  (x 34..1046). Length by `deck_type` (breaking 4 / explainer 8 / roundup 10), never padded;
  cover, standalone slide 2, one grounded idea per slide with "03/08" numbering and a
  source line, optional grounded stat slide, one CTA. Three layout families
  (cards / editorial / data) themed via `src.style_rotator.STYLE_THEMES`.
- `generate_story_slides`: per-story 3-frame vertical deck (1080x1920).
- `generate_daily_story_brief`: daily 3-7 frame brief, strongest story first.
ZERO fabricated poll percentages; no real people; numbers only from the grounded brief.
"""

import os
import sys
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.persona_manager import detect_persona
from src.style_rotator import STYLE_THEMES, get_style_theme

STAGING_DIR = ROOT_DIR / "storage" / "staging"
STAGING_DIR.mkdir(parents=True, exist_ok=True)

ASSETS_DIR = ROOT_DIR / "storage" / "assets"

# Strict IG / TikTok 9:16 Story safe-zone vertical bounds on 1080x1920 canvas
STORY_SAFE_Y_MIN = 260
STORY_SAFE_Y_MAX = 1580


def get_font(size: int, bold: bool = False):
    """Load standard system font with macOS/Windows/Linux fallback."""
    font_names = [
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "segoeuib.ttf" if bold else "segoeui.ttf",
        "arialbd.ttf" if bold else "arial.ttf",
        "calibrib.ttf" if bold else "calibri.ttf",
        # Linux server: Liberation Sans has Arial's metrics, so layouts match the Mac (apt: fonts-liberation).
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for fn in font_names:
        try:
            return ImageFont.truetype(fn, size)
        except Exception:
            continue
    return ImageFont.load_default()


def get_circular_logo(size: int = 54) -> Optional[Image.Image]:
    """Load and circular-crop the unified Era of AI brand logo."""
    logo_path = ROOT_DIR / "storage" / "logos" / "option_1_quantum_core.jpg"
    if not logo_path.exists():
        logo_path = ROOT_DIR / "storage" / "era_of_ai_logo.jpg"
    if logo_path.exists():
        try:
            im = Image.open(logo_path).convert("RGBA")
            im = im.resize((size, size), Image.Resampling.LANCZOS)
            mask = Image.new("L", (size, size), 0)
            mask_draw = ImageDraw.Draw(mask)
            mask_draw.ellipse((0, 0, size, size), fill=255)
            output = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            output.paste(im, (0, 0), mask=mask)
            return output
        except Exception:
            return None
    return None


def _is_dark_rgb(rgb: Tuple[int, int, int]) -> bool:
    return (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) < 128.0


def draw_card_with_shadow(
    draw: ImageDraw.ImageDraw,
    bbox: tuple,
    radius: int = 24,
    fill: tuple = (255, 255, 255),
    outline: tuple = (226, 232, 240),
    width: int = 2,
    shadow: tuple = (30, 20, 60),
):
    """Draw a crisp themed glass/editorial card with soft drop-shadow."""
    if len(bbox) == 2 and isinstance(bbox[0], (tuple, list)):
        x0, y0 = bbox[0]
        x1, y1 = bbox[1]
    else:
        x0, y0, x1, y1 = bbox
    draw.rounded_rectangle([(x0 + 4, y0 + 6), (x1 + 4, y1 + 6)], radius=radius, fill=shadow)
    draw.rounded_rectangle([(x0, y0), (x1, y1)], radius=radius, fill=fill, outline=outline, width=width)


def draw_light_background(draw: ImageDraw.ImageDraw, width: int, height: int):
    """Draw luminous light-mode tech background with blueprint grid."""
    for y in range(0, height, 4):
        ratio = y / height
        r = int(246 * (1 - ratio) + 232 * ratio)
        g = int(249 * (1 - ratio) + 238 * ratio)
        b = int(255 * (1 - ratio) + 250 * ratio)
        draw.rectangle([(0, y), (width, y + 4)], fill=(r, g, b))

    for gx in range(0, width, 60):
        draw.line([(gx, 0), (gx, height)], fill=(226, 234, 246), width=1)
    for gy in range(0, height, 60):
        draw.line([(0, gy), (width, gy)], fill=(226, 234, 246), width=1)


def build_styled_background(
    width: int,
    height: int,
    theme: Dict[str, Any],
    ai_backdrop: Optional[Image.Image] = None,
) -> Image.Image:
    """
    Build a high-contrast background styled strictly from `STYLE_THEMES[style]`,
    blending an optional photorealistic backdrop while preserving readability.
    """
    top_rgb = np.array(theme["bg_gradient_top"], dtype=np.float32)
    bot_rgb = np.array(theme["bg_gradient_bottom"], dtype=np.float32)
    ratios = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None, None]
    grad = top_rgb * (1.0 - ratios) + bot_rgb * ratios
    grad_arr = np.broadcast_to(grad, (height, width, 3)).astype(np.uint8).copy()
    img = Image.fromarray(grad_arr, mode="RGB")

    if ai_backdrop is not None:
        bg_resized = ai_backdrop.convert("RGB")
        if bg_resized.size != (width, height):
            bg_resized = bg_resized.resize((width, height), Image.Resampling.LANCZOS)
        # Keep minimalist clean & light while letting dark themes glow through
        blend_alpha = 0.14 if not _is_dark_rgb(theme["bg_gradient_top"]) else 0.35
        img = Image.blend(img, bg_resized, alpha=blend_alpha)

    d = ImageDraw.Draw(img)
    grid_clr = theme["grid_color"]
    step = 60 if theme["name"] != "minimalist" else 90
    for gx in range(0, width, step):
        d.line([(gx, 0), (gx, height)], fill=grid_clr, width=1)
    for gy in range(0, height, step):
        d.line([(0, gy), (width, gy)], fill=grid_clr, width=1)

    if theme["hud_accent_style"] == "neon_grid":
        # Subtle cybernetic corner frame guides (strictly peripheral, zero overlap with content)
        acc = theme["accent_rgb"]
        sec = theme["secondary_accent_rgb"]
        d.line([(20, 20), (110, 20)], fill=acc, width=3)
        d.line([(20, 20), (20, 110)], fill=acc, width=3)
        d.line([(width - 110, height - 20), (width - 20, height - 20)], fill=sec, width=3)
        d.line([(width - 20, height - 110), (width - 20, height - 20)], fill=sec, width=3)
    elif theme["hud_accent_style"] == "broadcast_ticker":
        # Broadcast desk top & bottom accent rule
        d.rectangle([(0, 0), (width, 10)], fill=theme["accent_rgb"])
        d.rectangle([(0, height - 10), (width, height)], fill=theme["secondary_accent_rgb"])

    return img


def load_square_wallpaper(width: int = 1080, height: int = 1080) -> Image.Image:
    """Load the Apple-style fluid silk wave wallpaper, or generate radiant light fallback."""
    for p in [
        ASSETS_DIR / "wallpaper_1x1_1080.jpg",
        ASSETS_DIR / "brand_wallpaper.jpg",
        STAGING_DIR / "brand_wallpaper.jpg",
    ]:
        if p.exists():
            try:
                im = Image.open(p).convert("RGB")
                if im.size != (width, height):
                    im = im.resize((width, height), Image.Resampling.LANCZOS)
                return im
            except Exception:
                pass

    img = Image.new("RGB", (width, height))
    d = ImageDraw.Draw(img)
    draw_light_background(d, width, height)
    return img


def load_vertical_wallpaper(width: int = 1080, height: int = 1920) -> Image.Image:
    """Load the Apple-style fluid silk wave wallpaper for 9:16 vertical stories."""
    for p in [
        ASSETS_DIR / "wallpaper_9x16_1080.jpg",
        ASSETS_DIR / "brand_wallpaper_vertical.jpg",
        ASSETS_DIR / "brand_wallpaper.jpg",
        STAGING_DIR / "brand_wallpaper.jpg",
    ]:
        if p.exists():
            try:
                im = Image.open(p).convert("RGB")
                if im.size != (width, height):
                    im = im.resize((width, height), Image.Resampling.LANCZOS)
                return im
            except Exception:
                pass

    img = Image.new("RGB", (width, height))
    d = ImageDraw.Draw(img)
    draw_light_background(d, width, height)
    return img


def draw_title(
    d: ImageDraw.ImageDraw,
    text: str,
    y: int = 220,
    font_size: int = 44,
    theme: Optional[Dict[str, Any]] = None,
):
    """Draw high-contrast poster section title with soft drop-shadow."""
    f = get_font(font_size, bold=True)
    fg = theme["title_on_bg_rgb"] if theme else (255, 255, 255)
    sh = theme["title_shadow_rgb"] if theme else (15, 23, 42)
    d.text((62, y + 2), text, fill=sh, font=f)
    d.text((60, y), text, fill=fg, font=f)


def wrap_text(text: str, font: ImageFont.ImageFont, max_width: int, draw: ImageDraw.ImageDraw) -> List[str]:
    """Wrap text to fit within specified pixel width."""
    words = text.split()
    lines = []
    current_line = []

    for word in words:
        current_line.append(word)
        test_line = " ".join(current_line)
        bbox = draw.textbbox((0, 0), test_line, font=font)
        w = bbox[2] - bbox[0]
        if w > max_width and len(current_line) > 1:
            current_line.pop()
            lines.append(" ".join(current_line))
            current_line = [word]
    if current_line:
        lines.append(" ".join(current_line))
    return lines


def _grounded_points(directive: Dict[str, Any]) -> Dict[str, str]:
    """
    Slide text comes ONLY from the grounded brief (scriptwriter output, itself
    sourced from the article). Nothing on a slide is hard-coded or invented.
    """
    import re as _re
    body = (directive.get("body_narration") or "").strip()
    sentences = [x.strip() for x in _re.split(r"(?<=[.!?])\s+", body) if len(x.strip()) > 20]
    mech = (directive.get("technical_mechanism") or "").strip() or (sentences[0] if sentences else "")
    impl = (directive.get("engineering_implication") or "").strip() or (sentences[1] if len(sentences) > 1 else "")
    proof = (directive.get("proof_text") or "").strip()
    return {
        "mechanism": mech or "Full technical details are in the official announcement.",
        "implication": impl or "See the official announcement for availability and access.",
        "proof": proof or "No benchmark numbers were published in the announcement.",
    }


def _poll_options(cta: str) -> Tuple[str, str]:
    import re as _re
    m = _re.search(r"\[A\]\s*([^\[]+?)\s*\[B\]\s*(.+)$", cta or "")
    if m:
        return m.group(1).strip()[:40], m.group(2).strip()[:40]
    return "Game changer", "Not convinced yet"


def _source_label(url: str) -> str:
    from urllib.parse import urlparse as _up
    host = (_up(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def limit_words(text: str, max_words: int = 25) -> str:
    """
    Keep at most `max_words` words, cutting at a sentence boundary. If the first
    sentence alone is too long, cut at the last clause boundary (or word) inside
    the limit and add an ellipsis. Never cuts mid-word.
    """
    import re as _re
    text = " ".join((text or "").split())
    if not text:
        return ""
    if len(text.split()) <= max_words:
        return text
    sentences = [x for x in _re.split(r"(?<=[.!?])\s+", text) if x]
    kept: List[str] = []
    count = 0
    for sent in sentences:
        n = len(sent.split())
        if count + n > max_words:
            break
        kept.append(sent)
        count += n
    if kept:
        return " ".join(kept)
    words = sentences[0].split()[:max_words]
    clipped = " ".join(words)
    cut = max(clipped.rfind(", "), clipped.rfind("; "), clipped.rfind(" - "))
    if cut > len(clipped) * 0.5:
        clipped = clipped[:cut]
    return clipped.rstrip(" ,;:-") + "\u2026"


def fit_wrapped(
    d: ImageDraw.ImageDraw,
    text: str,
    max_width: int,
    max_lines: int,
    start_size: int,
    min_size: int,
    bold: bool = False,
) -> Tuple[Any, List[str], int]:
    """Largest font size in [min_size, start_size] whose wrap fits in `max_lines`."""
    size = start_size
    while True:
        fnt = get_font(size, bold=bold)
        lines = wrap_text(text, fnt, max_width, d)
        if len(lines) <= max_lines or size <= min_size:
            break
        size -= 2
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1].rstrip(" ,;:-.")
        lines[-1] = last + "\u2026"
    return fnt, lines, size


def _line_height(size: int) -> int:
    return int(round(size * 1.28))


def _body_sentences_beyond(body: str, already: str) -> str:
    """Body sentences that do not mostly repeat what the previous slide showed."""
    import re as _re
    words = lambda x: set(_re.findall(r"[a-z0-9]+", (x or "").lower()))
    seen = words(already)
    rest = []
    for sent in _re.split(r"(?<=[.!?])\s+", (body or "").strip()):
        w = words(sent)
        if w and len(w & seen) / float(len(w)) < 0.6:
            rest.append(sent)
    return " ".join(rest)


def hero_box(img: Image.Image, x0: int, y0: int, x1: int, min_h: int, max_h: int) -> Tuple[int, int, int, int]:
    """Card box for the hero image: follows the image aspect within [min_h, max_h]."""
    w, h = img.size
    natural = int((x1 - x0) * h / float(max(1, w)))
    return x0, y0, x1, y0 + max(min_h, min(max_h, natural))


def _source_hero(directive: Dict[str, Any]) -> Tuple[Optional[Image.Image], str]:
    """Official announcement hero image + credit (None under pytest / when unavailable)."""
    try:
        from src.source_visuals import load_source_visual
        return load_source_visual(directive)
    except Exception:
        return None, ""


def _hero_background(hero: Image.Image, size: Tuple[int, int], theme: Dict[str, Any]) -> Image.Image:
    """Blurred, darkened (or lightened, for light themes) full-bleed backdrop from the hero image."""
    from src.source_visuals import blurred_backdrop
    if _is_dark_rgb(theme["bg_gradient_top"]):
        bg = blurred_backdrop(hero, size, darken=0.40, tint=theme["bg_gradient_top"], tint_alpha=0.45)
    else:
        bg = blurred_backdrop(hero, size, darken=1.0, tint=theme["bg_gradient_top"], tint_alpha=0.72)
    return bg


def _draw_credit(d: ImageDraw.ImageDraw, text: str, right: int, bottom: int, size: int = 20) -> None:
    """Small 'Image: <lab>' credit pill anchored at (right, bottom)."""
    if not text:
        return
    f = get_font(size, bold=True)
    bb = d.textbbox((0, 0), text, font=f)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    x0, y0 = right - tw - 28, bottom - th - 18
    d.rounded_rectangle([(x0, y0), (right, bottom)], radius=10, fill=(10, 14, 24))
    d.text((x0 + 14, y0 + 9 - bb[1]), text, fill=(235, 240, 248), font=f)


def _stat_colors(theme: Dict[str, Any], dark_card: bool) -> Dict[str, tuple]:
    return {
        "value_rgb": theme["accent_rgb"] if dark_card else theme["text_rgb"],
        "label_rgb": theme["muted_text_rgb"],
        "track_rgb": theme["card_sub_fill"] if theme["card_sub_fill"] != theme["card_fill"] else theme["card_outline"],
        "bar_rgb": theme["accent_rgb"],
        "bar_alt_rgb": theme["secondary_accent_rgb"],
    }


# ---------------------------------------------------------------------------
# Carousel format spec (reports/AI news social format playbook.md)
# ---------------------------------------------------------------------------
# Instagram's Graph API accepts 4:5 .. 1.91:1 only, so 4:5 is the publishable
# default; 3:4 is available for manual use. Every text element stays inside the
# centred 3:4 profile-grid crop (x 34..1046) with ~60 px inner margins.
CAROUSEL_SIZES: Dict[str, Tuple[int, int]] = {"1080x1350": (1080, 1350), "1080x1440": (1080, 1440)}
DEFAULT_CAROUSEL_SIZE = "1080x1350"
GRID_SAFE_X0, GRID_SAFE_X1 = 34, 1046
CONTENT_X0, CONTENT_X1 = GRID_SAFE_X0 + 60, GRID_SAFE_X1 - 60  # 94..986

DECK_SLIDE_TARGETS: Dict[str, int] = {"breaking": 4, "explainer": 8, "roundup": 10}
LEGACY_SLIDE_TARGET = 7  # no deck_type: same length as the old fixed deck (fewer when content is thin)
MIN_DECK_SLIDES = 3
LAYOUT_FAMILIES: Tuple[str, ...] = ("cards", "editorial", "data")
CTA_VARIANTS: Dict[str, str] = {
    "send": "Send this to a dev who needs it",
    "save": "Save this for later",
}
BRAND_HANDLE = (os.getenv("BRAND_HANDLE", "@Eraof_Ai").strip() or "@Eraof_Ai")
CTA_NOTE = "Facts from official sources. AI-generated visuals."


def carousel_size() -> Tuple[int, int]:
    """Carousel canvas from env `CAROUSEL_SIZE` ("1080x1350" default, "1080x1440" for manual use)."""
    raw = (os.getenv("CAROUSEL_SIZE") or DEFAULT_CAROUSEL_SIZE).strip().lower().replace(" ", "")
    return CAROUSEL_SIZES.get(raw, CAROUSEL_SIZES[DEFAULT_CAROUSEL_SIZE])


def _stable_index(seed: str, n: int, salt: str) -> int:
    import hashlib
    digest = hashlib.md5(f"{salt}:{seed}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % max(1, n)


def resolve_layout_family(directive: Dict[str, Any]) -> str:
    fam = str(directive.get("layout_family") or "").strip().lower()
    if fam in LAYOUT_FAMILIES:
        return fam
    return LAYOUT_FAMILIES[_stable_index(directive.get("title") or "", len(LAYOUT_FAMILIES), "layout")]


def resolve_cta_variant(directive: Dict[str, Any]) -> str:
    v = str(directive.get("cta_variant") or "").strip().lower()
    if v in CTA_VARIANTS:
        return v
    return ("send", "save")[_stable_index(directive.get("title") or "", 2, "cta")]


def _word_set(text: str) -> set:
    import re as _re
    return set(_re.findall(r"[a-z0-9]+", (text or "").lower()))


def _mostly_repeats(text: str, shown: List[str], thr: float = 0.6) -> bool:
    w = _word_set(text)
    if not w:
        return True
    for s in shown:
        sw = _word_set(s)
        if sw and len(w & sw) / float(len(w)) >= thr:
            return True
    return False


def _sentence_chunks(text: str, max_words: int = 40) -> List[str]:
    """Group whole sentences into chunks of <= max_words (one idea per slide)."""
    import re as _re
    out: List[str] = []
    cur: List[str] = []
    n = 0
    for sent in [s.strip() for s in _re.split(r"(?<=[.!?])\s+", (text or "").strip()) if s.strip()]:
        k = len(sent.split())
        if k > max_words:
            if cur:
                out.append(" ".join(cur))
                cur, n = [], 0
            out.append(limit_words(sent, max_words))
            continue
        if n + k > max_words and cur:
            out.append(" ".join(cur))
            cur, n = [], 0
        cur.append(sent)
        n += k
    if cur:
        out.append(" ".join(cur))
    return out


def _cover_headline(title: str, hook: str) -> Tuple[str, str]:
    """6-10 word cover line; returns (headline, which) with which in {"title", "hook"}."""
    tw, hw = len(title.split()), len(hook.split())
    if title and tw <= 10:
        return title, "title"
    if hook and hw <= 10:
        return hook, "hook"
    return limit_words(title or hook, 10), "title"


def plan_carousel(directive: Dict[str, Any]) -> Dict[str, Any]:
    """
    Decide the slide list from grounded content only. Never pads: a thin brief
    yields fewer slides (minimum 3: cover, standalone hook, CTA).
    """
    title = " ".join(str(directive.get("title") or "").split()) or "New AI release"
    hook = " ".join(str(directive.get("hook_narration") or "").split())
    send = " ".join(str(directive.get("send_line") or "").split())
    mech = " ".join(str(directive.get("technical_mechanism") or "").split())
    impl = " ".join(str(directive.get("engineering_implication") or "").split())
    proof = " ".join(str(directive.get("proof_text") or "").split())
    body = " ".join(str(directive.get("body_narration") or "").split())
    deck_type = str(directive.get("deck_type") or "").strip().lower()
    target = DECK_SLIDE_TARGETS.get(deck_type, LEGACY_SLIDE_TARGET)

    cover, cover_src = _cover_headline(title, hook)
    if cover_src == "title":
        s2_hook = limit_words(hook or title, 25)
    else:
        s2_hook = limit_words(title, 25)
    used_impl = False
    s2_send = limit_words(send, 30) if send else ""
    if not s2_send and impl and not _mostly_repeats(impl, [s2_hook]):
        s2_send, used_impl = limit_words(impl, 30), True

    shown = [cover, s2_hook, s2_send]
    cands: List[Tuple[str, str]] = []
    key_points = directive.get("key_points")
    if isinstance(key_points, (list, tuple)) and any(str(p or "").strip() for p in key_points):
        for p in key_points:
            src_url = ""
            if isinstance(p, dict):
                src_url = str(p.get("source_url") or p.get("lab") or "")
                p = p.get("text") or ""
            p = " ".join(str(p or "").split())
            if p:
                cands.append(("KEY POINT", limit_words(p, 40), src_url))
    else:
        if mech:
            cands.append(("WHAT'S NEW", limit_words(mech, 40), ""))
        for ch in _sentence_chunks(_body_sentences_beyond(body, " ".join([mech, hook]))):
            cands.append(("HOW IT WORKS", ch, ""))
        if impl and not used_impl:
            cands.append(("WHY IT MATTERS", limit_words(impl, 40), ""))
    points: List[Dict[str, Any]] = []
    for kicker, text, src_url in cands:
        if len(text.split()) < 5 or _mostly_repeats(text, shown):
            continue
        shown.append(text)
        pt = {"kind": "point", "kicker": kicker, "text": text}
        if src_url:
            pt["source"] = _source_label(src_url) if "://" in src_url else src_url
        points.append(pt)

    from src.stat_cards import extract_metrics
    metrics = extract_metrics(proof)
    stat: Optional[Dict[str, Any]] = None
    if metrics:
        stat = {"kind": "stat", "kicker": "BY THE NUMBERS", "metrics": metrics}
    elif proof and len(proof.split()) >= 5 and not _mostly_repeats(proof, shown):
        stat = {"kind": "point", "kicker": "BY THE NUMBERS", "text": limit_words(proof, 40)}

    budget = max(0, target - 3)
    if stat is not None and budget > 0:
        rest = points[: budget - 1]
        body_slides = rest[:1] + [stat] + rest[1:]
    else:
        body_slides = points[:budget]

    variant = resolve_cta_variant(directive)
    slides: List[Dict[str, Any]] = [{"kind": "cover", "text": cover}]
    if deck_type == "roundup":
        slides[0]["kicker"] = "AI ROUNDUP"
    slides.append({"kind": "hook", "kicker": "THE SHORT VERSION", "text": s2_hook, "send": s2_send})
    slides.extend(body_slides)
    slides.append({"kind": "cta", "variant": variant, "text": CTA_VARIANTS[variant]})
    total = len(slides)
    for i, s in enumerate(slides, start=1):
        s["index"], s["total"] = i, total
    return {
        "slides": slides,
        "family": resolve_layout_family(directive),
        "cta_variant": variant,
        "deck_type": deck_type or "default",
        "metrics": metrics,
    }


def slide_counter(index: int, total: int) -> str:
    """'03/08' numbering used on every slide after the cover."""
    return f"{index:02d}/{total:02d}"


def _mono_font(size: int, bold: bool = False):
    for fn, idx in (("/System/Library/Fonts/Menlo.ttc", 1 if bold else 0),
                    ("/System/Library/Fonts/Supplemental/Courier New Bold.ttf" if bold
                     else "/System/Library/Fonts/Supplemental/Courier New.ttf", 0),
                    ("/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf" if bold
                     else "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf", 0),
                    ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf" if bold
                     else "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 0)):
        try:
            return ImageFont.truetype(fn, size, index=idx)
        except Exception:
            continue
    return get_font(size, bold=bold)


def _lum(rgb: Tuple[int, int, int]) -> float:
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


def _ink_on(bg: Tuple[int, int, int]) -> Tuple[int, int, int]:
    return (255, 255, 255) if _lum(bg) < 140 else (14, 18, 28)


def _mix(a: Tuple[int, int, int], b: Tuple[int, int, int], t: float) -> Tuple[int, int, int]:
    return tuple(int(round(a[i] * (1 - t) + b[i] * t)) for i in range(3))  # type: ignore[return-value]


def _deep_accent(accent: Tuple[int, int, int]) -> Tuple[int, int, int]:
    """Accent strong enough to carry white text."""
    out = accent
    while _lum(out) > 105:
        out = _mix(out, (0, 0, 0), 0.18)
    return out


class _DeckRenderer:
    """Draws planned slides in one of three layout families."""

    def __init__(self, directive: Dict[str, Any], theme: Dict[str, Any], family: str,
                 size: Tuple[int, int], output_prefix: str, lab: str,
                 hero: Optional[Image.Image], hero_credit: str, ai_backdrop: Optional[Image.Image]):
        self.d0 = directive
        self.theme = theme
        self.family = family
        self.W, self.H = size
        self.prefix = output_prefix
        self.lab = lab
        self.hero = hero
        self.hero_credit = hero_credit
        self.X0, self.X1 = CONTENT_X0, CONTENT_X1
        self.CW = self.X1 - self.X0
        src = _source_label(directive.get("source_url") or "")
        self.roundup = str(directive.get("deck_type") or "").strip().lower() == "roundup"
        self.source_line = "Sources: official lab announcements" if self.roundup else f"Source: {src or lab}"
        self.accent = theme["accent_rgb"]
        self.sec = theme["secondary_accent_rgb"]
        self.dark_bg = _is_dark_rgb(theme["bg_gradient_top"])
        self.paths: List[str] = []
        self.logo = get_circular_logo(size=50)
        self.handle = BRAND_HANDLE
        self.cta_note = CTA_NOTE
        if family == "cards":
            self.base = build_styled_background(self.W, self.H, theme, ai_backdrop=ai_backdrop)
        elif family == "editorial":
            self.paper = _mix(theme["bg_gradient_bottom"], (0, 0, 0), 0.25) if self.dark_bg else (250, 249, 245)
            self.alt = _deep_accent(self.accent)
        else:  # data
            if self.dark_bg:
                self.bg = _mix(theme["bg_gradient_bottom"], (0, 0, 0), 0.3)
                self.ink, self.muted = (236, 240, 246), (150, 162, 180)
                self.rule = _mix(self.accent, self.bg, 0.78)
            else:
                self.bg = (255, 255, 255)
                self.ink, self.muted = (15, 23, 42), (90, 104, 126)
                self.rule = (214, 222, 234)

    # ---- shared helpers ---------------------------------------------------
    def _save(self, img: Image.Image, n: int) -> None:
        path = STAGING_DIR / f"{self.prefix}_slide{n}.png"
        img.convert("RGB").save(path, "PNG")
        self.paths.append(str(path))

    def _lines(self, d, text: str, max_lines: int, start: int, minimum: int, bold: bool = False,
               width: Optional[int] = None, mono: bool = False):
        w = width or self.CW
        if not mono:
            return fit_wrapped(d, text, w, max_lines, start, minimum, bold=bold)
        size = start
        while True:
            fnt = _mono_font(size, bold)
            lines = wrap_text(text, fnt, w, d)
            if len(lines) <= max_lines or size <= minimum:
                break
            size -= 2
        return fnt, lines[:max_lines], size

    def _block(self, d, x: int, y: int, fnt, lines: List[str], size: int, fill, lh_mult: float = 1.22,
               shadow=None) -> int:
        lh = int(round(size * lh_mult))
        for ln in lines:
            if shadow is not None:
                d.text((x + 2, y + 3), ln, fill=shadow, font=fnt)
            d.text((x, y), ln, fill=fill, font=fnt)
            y += lh
        return y

    @staticmethod
    def _text_w(d, text: str, fnt) -> int:
        bb = d.textbbox((0, 0), text, font=fnt)
        return bb[2] - bb[0]

    def _right_text(self, d, text: str, y: int, fnt, fill, right: Optional[int] = None) -> None:
        r = right if right is not None else self.X1
        bb = d.textbbox((0, 0), text, font=fnt)
        d.text((r - (bb[2] - bb[0]) - bb[0], y), text, fill=fill, font=fnt)

    def _cover_kicker(self, s: Dict[str, Any]) -> str:
        return s.get("kicker") or f"NEW FROM {self.lab.upper()}"

    def _src(self, s: Dict[str, Any]) -> str:
        return f"Source: {s['source']}" if s.get("source") else self.source_line

    def render(self, slides: List[Dict[str, Any]]) -> List[str]:
        fam = self.family
        for s in slides:
            getattr(self, f"_{fam}_{s['kind']}")(s)
        return self.paths

    # ---- CTA icon ---------------------------------------------------------
    def _cta_icon(self, d, cx: int, cy: int, variant: str, color, size: int = 130) -> None:
        r = size // 2
        if variant == "send":  # paper plane
            pts = [(cx - r, cy - r // 6), (cx + r, cy - r), (cx + r // 5, cy + r)]
            d.polygon(pts, fill=color)
            d.line([(cx + r, cy - r), (cx - r // 8, cy + r // 5)], fill=_ink_on(color), width=max(3, size // 26))
        else:  # bookmark
            w = int(r * 0.78)
            d.polygon([(cx - w, cy - r), (cx + w, cy - r), (cx + w, cy + r), (cx, cy + r // 3), (cx - w, cy + r)],
                      fill=color)

    # =====================================================================
    # Family 1: CARDS (themed gradient + grid, rounded cards)
    # =====================================================================
    def _cards_chrome(self, img: Image.Image, d, s: Dict[str, Any], swipe: str = "SWIPE >") -> None:
        t = self.theme
        d.rectangle([(0, 0), (self.W // 2, 8)], fill=self.accent)
        d.rectangle([(self.W // 2, 0), (self.W, 8)], fill=self.sec)
        draw_card_with_shadow(d, [(self.X0, 48), (self.X0 + 330, 118)], radius=16, fill=t["card_fill"],
                              outline=t["card_outline"], width=1, shadow=t["card_shadow"])
        if self.logo:
            img.paste(self.logo, (self.X0 + 12, 58), mask=self.logo)
        else:
            d.ellipse([(self.X0 + 12, 58), (self.X0 + 62, 108)], fill=self.accent)
        d.text((self.X0 + 76, 58), "ERA OF AI", fill=t["text_rgb"], font=get_font(26, bold=True))
        d.text((self.X0 + 76, 89), t["badge_label"], fill=self.accent if _is_dark_rgb(t["card_fill"]) else t["tag_text_rgb"],
               font=get_font(16, bold=True))
        if s["kind"] != "cover":
            f = get_font(26, bold=True)
            label = slide_counter(s["index"], s["total"])
            w = self._text_w(d, label, f)
            d.rounded_rectangle([(self.X1 - w - 44, 56), (self.X1, 110)], radius=16, fill=t["card_fill"],
                                outline=t["card_outline"], width=1)
            d.text((self.X1 - w - 22, 68), label, fill=t["text_rgb"], font=f)
        # footer
        fy0, fy1 = self.H - 96, self.H - 40
        d.rounded_rectangle([(self.X0, fy0), (self.X1, fy1)], radius=16, fill=t["card_fill"],
                            outline=t["card_outline"], width=1)
        ff = get_font(22, bold=True)
        left = self._src(s) if s["kind"] in ("point", "stat", "hook") else self.handle
        d.text((self.X0 + 24, fy0 + 16), left, fill=t["muted_text_rgb"] if s["kind"] != "cover" else t["text_rgb"], font=ff)
        if swipe:
            self._right_text(d, swipe, fy0 + 16, ff, self.accent if _is_dark_rgb(t["card_fill"]) else t["tag_text_rgb"],
                             right=self.X1 - 24)

    def _cards_kicker(self, d, x: int, y: int, text: str) -> int:
        t = self.theme
        f = get_font(24, bold=True)
        w = self._text_w(d, text, f)
        d.rounded_rectangle([(x, y), (x + w + 40, y + 48)], radius=14, fill=t["tag_bg_rgb"], outline=t["tag_text_rgb"], width=1)
        d.text((x + 20, y + 11), text, fill=t["tag_text_rgb"], font=f)
        return y + 48

    def _cards_cover(self, s):
        t = self.theme
        if self.hero is not None:
            from src.source_visuals import paste_card
            img = _hero_background(self.hero, (self.W, self.H), t)
        else:
            img = self.base.copy()
        d = ImageDraw.Draw(img)
        self._cards_chrome(img, d, s, swipe="SWIPE FOR THE DETAILS >")
        top, bottom = 150, self.H - 120
        y = self._cards_kicker(d, self.X0, top, self._cover_kicker(s)[:30]) + 26
        h_font, h_lines, h_size = self._lines(d, s["text"], 5, 118, 90, bold=True)
        h_h = int(round(h_size * 1.12)) * len(h_lines)
        if self.hero is not None:
            from src.source_visuals import paste_card
            max_img = (bottom - y) - h_h - 40
            if max_img >= 260:
                ib = paste_card(img, self.hero, hero_box(self.hero, self.X0, y, self.X1, 260, max_img),
                                radius=22, outline=self.accent, outline_w=3)
                d = ImageDraw.Draw(img)
                _draw_credit(d, self.hero_credit, ib[2] - 14, ib[3] - 14, size=20)
                y = ib[3] + 34
        else:
            y = y + max(0, ((bottom - y) - h_h) // 2) - 20
        self._block(d, self.X0, y, h_font, h_lines, h_size, t["title_on_bg_rgb"], lh_mult=1.12,
                    shadow=t["title_shadow_rgb"])
        self._save(img, s["index"])

    def _cards_card_text(self, img, d, s, kicker: str, text: str, start: int, minimum: int, bold: bool,
                         extra: Optional[Tuple[str, str]] = None):
        t = self.theme
        top, bottom = 150, self.H - 124
        inner_w = self.CW - 2 * 52
        k_end = top + 48
        avail = bottom - (k_end + 26)
        f1, l1, s1 = self._lines(d, text, 9, start, minimum, bold=bold, width=inner_w)
        h1 = int(round(s1 * 1.24)) * len(l1)
        h2 = 0
        if extra:
            f_lab = get_font(24, bold=True)
            f2, l2, s2 = self._lines(d, extra[1], 6, 44, 40, bold=True, width=inner_w)
            h2 = 40 + 34 + int(round(s2 * 1.24)) * len(l2)
        card_h = min(avail, h1 + h2 + 2 * 58)
        y0 = k_end + 26 + max(0, (avail - card_h) // 2)
        self._cards_kicker(d, self.X0, y0 - 74, kicker)
        draw_card_with_shadow(d, [(self.X0, y0), (self.X1, y0 + card_h)], radius=24, fill=t["card_fill"],
                              outline=t["card_outline"], width=2, shadow=t["card_shadow"])
        y = y0 + 58
        d.rounded_rectangle([(self.X0 + 22, y + 4), (self.X0 + 28, y + h1 - 12)], radius=3, fill=self.accent)
        y = self._block(d, self.X0 + 52, y, f1, l1, s1, t["text_rgb"], lh_mult=1.24)
        if extra:
            y += 20
            d.line([(self.X0 + 52, y), (self.X1 - 52, y)], fill=t["card_outline"], width=2)
            y += 20
            d.text((self.X0 + 52, y), extra[0], fill=self.accent if _is_dark_rgb(t["card_fill"]) else t["tag_text_rgb"],
                   font=f_lab)
            y += 34
            self._block(d, self.X0 + 52, y, f2, l2, s2, t["text_rgb"], lh_mult=1.24)

    def _cards_hook(self, s):
        img = self.base.copy()
        d = ImageDraw.Draw(img)
        self._cards_chrome(img, d, s)
        extra = ("WHAT IT MEANS FOR YOU", s["send"]) if s.get("send") else None
        self._cards_card_text(img, d, s, s["kicker"], s["text"], 58, 46, True, extra)
        self._save(img, s["index"])

    def _cards_point(self, s):
        img = self.base.copy()
        d = ImageDraw.Draw(img)
        self._cards_chrome(img, d, s)
        self._cards_card_text(img, d, s, s["kicker"], s["text"], 60, 42, False)
        self._save(img, s["index"])

    def _stat_block(self, d, box, metrics, value_rgb, label_rgb, track_rgb, big=190, row=96, label=40,
                    font_fn=None):
        from src.stat_cards import draw_stat_card
        draw_stat_card(d, box, metrics, font_fn=font_fn or (lambda sz, b: get_font(sz, bold=b)),
                       value_rgb=value_rgb, label_rgb=label_rgb, track_rgb=track_rgb,
                       bar_rgb=self.accent, bar_alt_rgb=self.sec, big_size=big, row_value_size=row, label_size=label)

    def _cards_stat(self, s):
        from src.stat_cards import stat_card_height
        t = self.theme
        img = self.base.copy()
        d = ImageDraw.Draw(img)
        self._cards_chrome(img, d, s)
        kw = dict(big_size=190, row_value_size=96, label_size=40)
        top, bottom = 150 + 48 + 26, self.H - 124
        card_h = min(bottom - top, stat_card_height(s["metrics"], **kw) + 2 * 64 + 60)
        y0 = top + max(0, ((bottom - top) - card_h) // 2)
        self._cards_kicker(d, self.X0, y0 - 74, s["kicker"])
        draw_card_with_shadow(d, [(self.X0, y0), (self.X1, y0 + card_h)], radius=24, fill=t["card_fill"],
                              outline=t["card_outline"], width=2, shadow=t["card_shadow"])
        clr = _stat_colors(t, _is_dark_rgb(t["card_fill"]))
        self._stat_block(d, (self.X0 + 60, y0 + 60, self.X1 - 60, y0 + card_h - 100), s["metrics"],
                         clr["value_rgb"], clr["label_rgb"], clr["track_rgb"])
        d.text((self.X0 + 60, y0 + card_h - 74), "As reported in the official announcement",
               fill=t["muted_text_rgb"], font=get_font(26))
        self._save(img, s["index"])

    def _cards_cta(self, s):
        t = self.theme
        img = self.base.copy()
        d = ImageDraw.Draw(img)
        self._cards_chrome(img, d, s, swipe="")
        f, lines, size = self._lines(d, s["text"], 3, 84, 64, bold=True, width=self.CW - 120)
        block = int(round(size * 1.15)) * len(lines)
        card_h = 170 + block + 60 + 150
        y0 = 150 + max(0, ((self.H - 124 - 150) - card_h) // 2)
        draw_card_with_shadow(d, [(self.X0, y0), (self.X1, y0 + card_h)], radius=28, fill=t["card_fill"],
                              outline=self.accent, width=3, shadow=t["card_shadow"])
        self._cta_icon(d, self.W // 2, y0 + 95, s["variant"], self.accent)
        y = y0 + 170
        for ln in lines:
            w = self._text_w(d, ln, f)
            d.text(((self.W - w) // 2, y), ln, fill=t["text_rgb"], font=f)
            y += int(round(size * 1.15))
        y += 40
        d.line([(self.X0 + 120, y), (self.X1 - 120, y)], fill=t["card_outline"], width=2)
        fh = get_font(52, bold=True)
        w = self._text_w(d, self.handle, fh)
        d.text(((self.W - w) // 2, y + 28), self.handle, fill=self.accent if _is_dark_rgb(t["card_fill"]) else t["tag_text_rgb"], font=fh)
        note = self.cta_note
        fn = get_font(22)
        w = self._text_w(d, note, fn)
        d.text(((self.W - w) // 2, y + 98), note, fill=t["muted_text_rgb"], font=fn)
        self._save(img, s["index"])

    # =====================================================================
    # Family 2: EDITORIAL (big type on flat colour / full-bleed hero, minimal chrome)
    # =====================================================================
    def _ed_colors(self, s) -> Tuple[Tuple[int, int, int], Tuple[int, int, int], Tuple[int, int, int]]:
        alt = s["kind"] in ("cover", "cta") or (s["kind"] in ("point", "stat") and s["index"] % 2 == 1)
        bg = self.alt if alt else self.paper
        ink = _ink_on(bg)
        hi = (255, 255, 255) if alt else (self.accent if _lum(self.accent) < 150 or _lum(bg) < 100 else self.alt)
        if not alt and _lum(bg) < 100:
            hi = self.accent
        return bg, ink, hi

    def _ed_chrome(self, d, s, ink, hi) -> None:
        f = get_font(22, bold=True)
        d.text((self.X0, 62), "ERA OF AI", fill=ink, font=f)
        d.text((self.X0 + self._text_w(d, "ERA OF AI", f) + 18, 62), self.theme["badge_label"], fill=hi, font=get_font(22))
        if s["kind"] != "cover":
            self._right_text(d, slide_counter(s["index"], s["total"]), 62, get_font(22, bold=True), ink)
        d.line([(self.X0, 104), (self.X1, 104)], fill=ink, width=2)
        fy = self.H - 92
        d.line([(self.X0, fy - 18), (self.X1, fy - 18)], fill=_mix(ink, (128, 128, 128), 0.4), width=1)
        fs = get_font(22)
        left = self._src(s) if s["kind"] not in ("cover", "cta") else self.handle
        d.text((self.X0, fy), left, fill=ink, font=fs)
        if s["kind"] != "cta":
            self._right_text(d, "SWIPE  →", fy, get_font(22, bold=True), hi)

    def _editorial_cover(self, s):
        bg, ink, hi = self._ed_colors(s)
        if self.hero is not None:
            from src.source_visuals import cover_fit
            # Full-width hero on the top half, fading into a solid dark field for the type.
            dark = (6, 8, 14)
            hero_h = int(self.H * 0.56)
            top = cover_fit(self.hero, (self.W, hero_h)).convert("RGB")
            img = Image.new("RGB", (self.W, self.H), dark)
            grad = np.linspace(0.0, 1.0, hero_h, dtype=np.float32)[:, None, None]
            alpha = np.clip((grad - 0.55) / 0.45, 0.0, 1.0)
            arr = np.asarray(top, dtype=np.float32) * (1 - alpha) + np.array(dark, dtype=np.float32) * alpha
            img.paste(Image.fromarray(arr.astype(np.uint8), "RGB"), (0, 0))
            ink, hi = (255, 255, 255), (255, 255, 255)
        else:
            img = Image.new("RGB", (self.W, self.H), bg)
        d = ImageDraw.Draw(img)
        self._ed_chrome(d, s, ink, hi)
        f, lines, size = self._lines(d, s["text"], 5, 124, 92, bold=True)
        lh = int(round(size * 1.06))
        y = (self.H - 160) - lh * len(lines)
        kf = get_font(26, bold=True)
        d.rectangle([(self.X0, y - 64), (self.X0 + 90, y - 56)], fill=self.accent if self.hero is not None else ink)
        d.text((self.X0, y - 44), self._cover_kicker(s)[:34], fill=ink, font=kf)
        self._block(d, self.X0, y + 4, f, lines, size, ink, lh_mult=1.06)
        if self.hero is not None and self.hero_credit:
            _draw_credit(d, self.hero_credit, self.X1, 176, size=20)
        self._save(img, s["index"])

    def _ed_text(self, s, text: str, start: int, minimum: int, sub: Optional[Tuple[str, str]] = None):
        bg, ink, hi = self._ed_colors(s)
        img = Image.new("RGB", (self.W, self.H), bg)
        d = ImageDraw.Draw(img)
        self._ed_chrome(d, s, ink, hi)
        top, bottom = 150, self.H - 140
        kf = get_font(26, bold=True)
        f1, l1, s1 = self._lines(d, text, 9, start, minimum, bold=True)
        h1 = int(round(s1 * 1.16)) * len(l1)
        h2 = 0
        if sub:
            f2, l2, s2 = self._lines(d, sub[1], 6, 46, 40, bold=False)
            h2 = 56 + 40 + int(round(s2 * 1.24)) * len(l2)
        total = 70 + h1 + h2
        y = top + max(0, ((bottom - top) - total) // 2)
        d.rectangle([(self.X0, y), (self.X0 + 90, y + 8)], fill=hi)
        d.text((self.X0, y + 24), s.get("kicker", ""), fill=hi, font=kf)
        y = self._block(d, self.X0, y + 70, f1, l1, s1, ink, lh_mult=1.16)
        if sub:
            y += 36
            d.text((self.X0, y), sub[0], fill=hi, font=kf)
            y += 44
            self._block(d, self.X0, y, f2, l2, s2, ink, lh_mult=1.24)
        return img

    def _editorial_hook(self, s):
        sub = ("WHAT IT MEANS FOR YOU", s["send"]) if s.get("send") else None
        self._save(self._ed_text(s, s["text"], 70, 50, sub), s["index"])

    def _editorial_point(self, s):
        self._save(self._ed_text(s, s["text"], 68, 46), s["index"])

    def _editorial_stat(self, s):
        bg, ink, hi = self._ed_colors(s)
        img = Image.new("RGB", (self.W, self.H), bg)
        d = ImageDraw.Draw(img)
        self._ed_chrome(d, s, ink, hi)
        kf = get_font(26, bold=True)
        d.rectangle([(self.X0, 170), (self.X0 + 90, 178)], fill=hi)
        d.text((self.X0, 194), s["kicker"], fill=hi, font=kf)
        track = _mix(bg, ink, 0.22)
        self._stat_block(d, (self.X0, 270, self.X1, self.H - 210), s["metrics"], ink, _mix(ink, bg, 0.2), track,
                         big=230, row=120, label=42)
        d.text((self.X0, self.H - 170), "As reported in the official announcement", fill=_mix(ink, bg, 0.3),
               font=get_font(24))
        self._save(img, s["index"])

    def _editorial_cta(self, s):
        bg, ink, hi = self._ed_colors(s)
        img = Image.new("RGB", (self.W, self.H), bg)
        d = ImageDraw.Draw(img)
        self._ed_chrome(d, s, ink, hi)
        f, lines, size = self._lines(d, s["text"], 4, 104, 80, bold=True)
        lh = int(round(size * 1.08))
        y = (self.H - lh * len(lines)) // 2 - 40
        self._cta_icon(d, self.X0 + 60, y - 120, s["variant"], ink, size=110)
        y = self._block(d, self.X0, y, f, lines, size, ink, lh_mult=1.08)
        d.text((self.X0, y + 40), self.handle, fill=ink, font=get_font(46, bold=True))
        d.text((self.X0, y + 106), self.cta_note, fill=_mix(ink, bg, 0.3),
               font=get_font(22))
        self._save(img, s["index"])

    # =====================================================================
    # Family 3: DATA (stat-forward, numbered rows / table look, mono labels)
    # =====================================================================
    def _data_base(self, band: bool = True) -> Image.Image:
        img = Image.new("RGB", (self.W, self.H), self.bg)
        d = ImageDraw.Draw(img)
        # theme-coloured spine + header band: the data family's signature structure
        d.rectangle([(0, 0), (14, self.H)], fill=self.accent)
        d.rectangle([(self.W - 14, 0), (self.W, self.H)], fill=self.sec)
        if band:
            d.rectangle([(15, 112), (self.W - 15, 250)], fill=_mix(self.bg, self.accent, 0.14))
        for gx in range(GRID_SAFE_X0, GRID_SAFE_X1 + 1, 46):
            d.line([(gx, 0), (gx, self.H)], fill=_mix(self.bg, self.rule, 0.35), width=1)
        return img

    def _data_chrome(self, d, s) -> None:
        fm = _mono_font(22, True)
        d.rectangle([(self.X0, 56), (self.X0 + 16, 72)], fill=self.accent)
        d.text((self.X0 + 28, 52), "ERA OF AI // " + self.theme["badge_label"], fill=self.ink, font=fm)
        d.line([(self.X0, 98), (self.X1, 98)], fill=self.rule, width=2)
        fy = self.H - 86
        d.line([(self.X0, fy - 20), (self.X1, fy - 20)], fill=self.rule, width=2)
        left = self._src(s) if s["kind"] not in ("cover", "cta") else self.handle
        d.text((self.X0, fy), left, fill=self.muted, font=_mono_font(22))
        if s["kind"] != "cta":
            self._right_text(d, "SWIPE >>", fy, fm, self.accent)

    def _data_index(self, d, s, y: int) -> int:
        """Big '03/08' index + kicker on one row; returns y below the row rule."""
        fi = _mono_font(76, True)
        label = slide_counter(s["index"], s["total"])
        d.text((self.X0, y), label, fill=self.accent, font=fi)
        w = self._text_w(d, label, fi)
        kf = _mono_font(26, True)
        self._right_text(d, s.get("kicker", ""), y + 30, kf, self.muted)
        _ = w
        y += 104
        d.line([(self.X0, y), (self.X1, y)], fill=self.accent, width=3)
        return y + 34

    def _data_rows(self, d, y: int, bottom: int, text: str, start: int, minimum: int, bold: bool = False) -> int:
        """One row per sentence/clause, '>' markers and table rules between rows."""
        import re as _re
        parts = [p.strip() for p in _re.split(r"(?<=[.!?;])\s+", text) if p.strip()] or [text]
        if len(parts) > 4:
            parts = parts[:3] + [" ".join(parts[3:])]
        indent = 52
        size = start
        while True:
            fnt = get_font(size, bold=bold)
            wrapped = [wrap_text(p, fnt, self.CW - indent, d) for p in parts]
            lh = int(round(size * 1.24))
            need = sum(lh * len(w) for w in wrapped) + (len(parts) - 1) * 44
            if need <= bottom - y or size <= minimum:
                break
            size -= 2
        lh = int(round(size * 1.24))
        y = y + max(0, ((bottom - y) - need) // 2)
        for i, lines in enumerate(wrapped):
            d.text((self.X0, y + 2), ">", fill=self.accent, font=_mono_font(size, True))
            for ln in lines:
                if y + lh > bottom + 8:
                    break
                d.text((self.X0 + indent, y), ln, fill=self.ink, font=fnt)
                y += lh
            if i < len(wrapped) - 1:
                y += 20
                d.line([(self.X0, y), (self.X1, y)], fill=self.rule, width=1)
                y += 24
        return y

    def _data_cover(self, s):
        from src.stat_cards import extract_metrics
        img = self._data_base(band=False)
        d = ImageDraw.Draw(img)
        self._data_chrome(d, s)
        y = 132
        if self.hero is not None:
            from src.source_visuals import paste_card
            ib = paste_card(img, self.hero, (self.X0, y, self.X1, y + 300), radius=8, outline=self.rule, outline_w=2)
            d = ImageDraw.Draw(img)
            _draw_credit(d, self.hero_credit, ib[2] - 12, ib[3] - 12, size=18)
            y = ib[3] + 30
        bottom = self.H - 126
        metrics = [] if self.roundup else extract_metrics(self.d0.get("proof_text") or "")
        fv = get_font(150, bold=True)
        strip_h = 60 + 190 if metrics else 0
        avail = bottom - y - 50 - strip_h
        f, lines, size = self._lines(d, s["text"], 5, 120, 90, bold=True)
        lh = int(round(size * 1.08))
        if lh * len(lines) > avail:
            f, lines, size = self._lines(d, s["text"], max(2, avail // int(90 * 1.08)), 96, 90, bold=True)
            lh = int(round(size * 1.08))
        group = 50 + lh * len(lines) + strip_h
        y = y + max(0, (bottom - y - group) // 2)
        d.text((self.X0, y), self._cover_kicker(s)[:34], fill=self.accent, font=_mono_font(26, True))
        y = self._block(d, self.X0, y + 50, f, lines, size, self.ink, lh_mult=1.08)
        if metrics:
            m = metrics[0]
            sy = y + 40
            d.line([(self.X0, sy), (self.X1, sy)], fill=self.accent, width=3)
            vb = d.textbbox((0, 0), m.value, font=fv)
            d.text((self.X0 - vb[0], sy + 40 - vb[1]), m.value, fill=self.accent, font=fv)
            vw, vh = vb[2] - vb[0], vb[3] - vb[1]
            if m.label:
                fl = get_font(38, bold=True)
                lab_lines = wrap_text(m.label, fl, self.CW - vw - 40, d)[:2]
                ly = sy + 40 + (vh - 48 * len(lab_lines)) // 2
                for ln in lab_lines:
                    d.text((self.X0 + vw + 40, ly), ln, fill=self.ink, font=fl)
                    ly += 48
        self._save(img, s["index"])

    def _data_hook(self, s):
        img = self._data_base()
        d = ImageDraw.Draw(img)
        self._data_chrome(d, s)
        y = self._data_index(d, s, 128)
        bottom = self.H - 130
        f1, l1, s1 = self._lines(d, s["text"], 6, 60, 46, bold=True)
        y = self._block(d, self.X0, y, f1, l1, s1, self.ink, lh_mult=1.18)
        if s.get("send"):
            y += 30
            d.line([(self.X0, y), (self.X1, y)], fill=self.rule, width=1)
            y += 28
            d.text((self.X0, y), "WHAT IT MEANS FOR YOU", fill=self.accent, font=_mono_font(26, True))
            y += 50
            f2, l2, s2 = self._lines(d, s["send"], max(1, (bottom - y) // 52), 46, 40, bold=False)
            self._block(d, self.X0, y, f2, l2, s2, self.ink, lh_mult=1.24)
        self._save(img, s["index"])

    def _data_point(self, s):
        img = self._data_base()
        d = ImageDraw.Draw(img)
        self._data_chrome(d, s)
        y = self._data_index(d, s, 128)
        self._data_rows(d, y, self.H - 140, s["text"], 60, 42)
        self._save(img, s["index"])

    def _data_stat(self, s):
        img = self._data_base()
        d = ImageDraw.Draw(img)
        self._data_chrome(d, s)
        y = self._data_index(d, s, 128)
        self._stat_block(d, (self.X0, y + 10, self.X1, self.H - 200), s["metrics"], self.accent, self.ink, self.rule,
                         big=220, row=116, label=42)
        d.text((self.X0, self.H - 170), "As reported in the official announcement", fill=self.muted,
               font=_mono_font(22))
        self._save(img, s["index"])

    def _data_cta(self, s):
        img = self._data_base()
        d = ImageDraw.Draw(img)
        self._data_chrome(d, s)
        y = self._data_index(d, s, 128)
        f, lines, size = self._lines(d, s["text"], 4, 96, 76, bold=True)
        lh = int(round(size * 1.1))
        block = lh * len(lines)
        y = y + max(0, ((self.H - 300) - y - block - 160) // 2)
        self._cta_icon(d, self.X0 + 55, y + 55, s["variant"], self.accent, size=110)
        y += 150
        y = self._block(d, self.X0, y, f, lines, size, self.ink, lh_mult=1.1)
        y += 26
        d.line([(self.X0, y), (self.X1, y)], fill=self.rule, width=1)
        d.text((self.X0, y + 28), self.handle, fill=self.accent, font=_mono_font(44, True))
        d.text((self.X0, y + 92), self.cta_note, fill=self.muted,
               font=_mono_font(20))
        self._save(img, s["index"])


def generate_carousel_deck(
    directive: Dict[str, Any],
    output_prefix: str = "poster_deck",
    style: Optional[str] = None,
) -> List[str]:
    """
    Render a variable-length Instagram carousel (default 1080x1350, 4:5) following the
    format spec: cover (6-10 word headline, >=90 px, swipe cue), a standalone slide 2
    (hook + "what it means for you"), one grounded idea per body slide with "03/08"
    numbering and a source line, an optional grounded stat slide, and one CTA.
    `deck_type` sets the length (breaking 4 / explainer 8 / roundup 10, never padded);
    `layout_family` picks cards / editorial / data. All text stays inside x 34..1046.
    """
    resolved_style = (style or directive.get("style") or "keynote").strip().lower()
    theme = get_style_theme(resolved_style)
    width, height = carousel_size()
    plan = plan_carousel(directive)

    headline = directive.get("title") or "AI update"
    ai_backdrop = None
    if plan["family"] == "cards" and "PYTEST_CURRENT_TEST" not in os.environ:
        try:
            from src.pollinations_client import generate_visual_for_story
            from src.source_visuals import cover_fit
            from PIL import ImageEnhance
            visual_path = generate_visual_for_story(headline, aspect_ratio="1:1")
            if visual_path and visual_path.exists():
                raw_ai = cover_fit(Image.open(visual_path).convert("RGB"), (width, height))
                ai_backdrop = ImageEnhance.Brightness(raw_ai).enhance(0.45)
        except Exception:
            pass

    persona = detect_persona(headline + " " + (directive.get("hook_narration") or "") + " "
                             + (directive.get("body_narration") or ""))  # lab theme only, never a person
    hero, hero_credit = _source_hero(directive)
    renderer = _DeckRenderer(directive, theme, plan["family"], (width, height), output_prefix,
                             persona["lab"], hero, hero_credit, ai_backdrop)
    paths = renderer.render(plan["slides"])
    # One alt text per slide, from that slide's own text, carried in the post payload.
    from src.alt_text import alt_texts
    directive["alt_texts"] = alt_texts(plan["slides"], handle=renderer.handle, note=renderer.cta_note)
    return paths


def generate_story_slides(
    directive: Dict[str, Any],
    output_prefix: str = "story_deck",
    style: Optional[str] = None,
) -> List[str]:
    """
    Generate high-retention 3-slide vertical Story deck (1080x1920, 9:16) for Instagram,
    Facebook, TikTok, and Telegram Stories.
    - Applies structured `STYLE_THEMES[style]` colors & accents with high contrast.
    - Enforces strict IG/TikTok Story safe zones: ALL text, cards, and interactive poll
      slots stay between `y=260` (`STORY_SAFE_Y_MIN`) and `y=1580` (`STORY_SAFE_Y_MAX`).
    - ZERO fabricated poll percentages: Slide 3 renders clean un-voted native-poll slots.
    """
    width, height = 1080, 1920
    resolved_style = (style or directive.get("style") or "keynote").strip().lower()
    theme = get_style_theme(resolved_style)
    dark_card = _is_dark_rgb(theme["card_fill"])
    dark_bg = _is_dark_rgb(theme["bg_gradient_top"])

    card_fill = theme["card_fill"]
    card_sub = theme["card_sub_fill"]
    card_outline = theme["card_outline"]
    card_shadow = theme["card_shadow"]
    accent = theme["accent_rgb"]
    sec_accent = theme["secondary_accent_rgb"]
    text_primary = theme["text_rgb"]
    text_muted = theme["muted_text_rgb"]
    tag_bg_default = theme["tag_bg_rgb"]
    tag_fg_default = theme["tag_text_rgb"]

    header_fg = theme["title_on_bg_rgb"]
    header_sub_fg = theme["hud_accent_rgb"] if dark_bg else accent

    sem_danger_fg = (248, 113, 113) if dark_card else (225, 29, 72)
    sem_danger_bg = card_sub if dark_card else (254, 242, 242)
    sem_ok_fg = (52, 211, 153) if dark_card else (21, 128, 61)
    sem_ok_bg = card_sub if dark_card else (240, 253, 244)

    title = directive.get("title", "AI Architecture Breakthrough")

    # Fetch 9:16 vertical photorealistic FLUX.1 generative AI visual (skipped during pytest)
    ai_story_backdrop = None
    if "PYTEST_CURRENT_TEST" not in os.environ:
        try:
            from src.pollinations_client import generate_visual_for_story
            from PIL import ImageEnhance
            visual_path = generate_visual_for_story(title, aspect_ratio="9:16")
            if visual_path and visual_path.exists():
                raw_s = Image.open(visual_path).convert("RGB").resize((width, height), Image.Resampling.LANCZOS)
                ai_story_backdrop = ImageEnhance.Brightness(raw_s).enhance(0.45)
        except Exception:
            pass

    base_wallpaper = build_styled_background(width, height, theme, ai_backdrop=ai_story_backdrop)
    slide_paths = []
    hook = directive.get("hook_narration") or ""
    body = directive.get("body_narration") or ""
    cta = directive.get("call_to_action") or "Will you try this? [A] Yes [B] Not yet"
    persona = detect_persona(title, f"{directive.get('source_url') or ''} {body}")  # lab theme only, never a person
    points = _grounded_points(directive)

    def draw_story_header(d: ImageDraw.ImageDraw, img: Image.Image, slide_idx: int, main_title: str, subtitle: str):
        """Header anchored strictly inside vertical safe zone (y >= 260)."""
        logo = get_circular_logo(size=54)
        if logo:
            img.paste(logo, (60, STORY_SAFE_Y_MIN), mask=logo)
            text_x = 128
        else:
            text_x = 60

        d.text((text_x, STORY_SAFE_Y_MIN + 2), main_title, fill=header_fg, font=get_font(26, bold=True))
        d.text((text_x, STORY_SAFE_Y_MIN + 34), f"{subtitle}  •  {theme['badge_label']}", fill=header_sub_fg, font=get_font(18, bold=True))

        # Slide counter pill (y=264..314)
        d.rounded_rectangle(
            [(width - 195, STORY_SAFE_Y_MIN + 4), (width - 60, STORY_SAFE_Y_MIN + 54)],
            radius=14,
            fill=card_fill,
            outline=card_outline,
            width=2,
        )
        d.text((width - 175, STORY_SAFE_Y_MIN + 16), f"STORY {slide_idx}/3", fill=accent, font=get_font(18, bold=True))
        if ai_story_backdrop is not None:
            # Disclosure: the backdrop is a photoreal AI image, and story frames are seen one at a time.
            d.text((text_x, STORY_SAFE_Y_MIN + 62), "AI-generated image", fill=header_sub_fg, font=get_font(16))

    def draw_story_tap_indicator(d: ImageDraw.ImageDraw, label: str):
        """Tap guidance pill anchored strictly inside vertical safe zone (y <= 1580)."""
        box_y0 = 1512
        box_y1 = 1568
        d.rounded_rectangle([(110, box_y0), (width - 110, box_y1)], radius=16, fill=card_fill, outline=accent, width=2)
        d.text((155, box_y0 + 16), label, fill=accent, font=get_font(20, bold=True))

    def card_label(d: ImageDraw.ImageDraw, x0: int, y0: int, label: str, label_fg, label_bg) -> None:
        f = get_font(22, bold=True)
        bb = d.textbbox((0, 0), label, font=f)
        d.rounded_rectangle([(x0 + 40, y0 + 32), (x0 + 40 + (bb[2] - bb[0]) + 44, y0 + 78)], radius=12,
                            fill=label_bg, outline=label_fg, width=1)
        d.text((x0 + 62, y0 + 44 - bb[1]), label, fill=label_fg, font=f)

    def card_text(d: ImageDraw.ImageDraw, box, label: str, label_fg, label_bg, text: str,
                  start: int, minimum: int, bold: bool = False, max_words: int = 25,
                  center: bool = True) -> None:
        """Card with a label pill and body text (<= max_words) vertically centred below it."""
        x0, y0, x1, y1 = box[0][0], box[0][1], box[1][0], box[1][1]
        draw_card_with_shadow(d, box, radius=26, fill=card_fill, outline=card_outline, width=2, shadow=card_shadow)
        card_label(d, x0, y0, label, label_fg, label_bg)
        text = limit_words(text, max_words)
        top, bottom = y0 + 108, y1 - 36
        max_lines = max(1, (bottom - top) // _line_height(minimum))
        fnt, lines, size = fit_wrapped(d, text, (x1 - x0) - 100, max_lines, start, minimum, bold=bold)
        lh = _line_height(size)
        block_h = lh * len(lines)
        y = top + (((bottom - top) - block_h) // 2 if center else 0)
        for line in lines:
            d.text((x0 + 50, y), line, fill=text_primary, font=fnt)
            y += lh

    def news_card(d: ImageDraw.ImageDraw, top: int, bottom: int, center_group: bool) -> None:
        """'Just announced' card: headline (bold) + short hook (<=22 words), content-fit."""
        x0, x1 = 60, width - 60
        f_t, t_lines, t_size = fit_wrapped(d, title, (x1 - x0) - 100, 4, 64 if center_group else 56, 46, bold=True)
        hook_txt = limit_words(hook, 22) if hook and hook.strip() != title.strip() else ""
        f_h, h_lines, h_size = fit_wrapped(d, hook_txt, (x1 - x0) - 100, 4, 42, 38) if hook_txt else (None, [], 0)
        blk = _line_height(t_size) * len(t_lines) + ((40 + _line_height(h_size) * len(h_lines)) if h_lines else 0)
        card_h = 108 + blk + 64
        if center_group:
            y0 = top + max(0, ((bottom - top) - card_h) // 2)
            y1 = y0 + card_h
        else:
            y0, y1 = top, bottom
        draw_card_with_shadow(d, [(x0, y0), (x1, y1)], radius=26, fill=card_fill, outline=card_outline, width=2,
                              shadow=card_shadow)
        card_label(d, x0, y0, "[!] JUST ANNOUNCED", sem_danger_fg, sem_danger_bg)
        inner_top, inner_bottom = y0 + 108, y1 - 40
        y = inner_top + max(0, ((inner_bottom - inner_top) - blk) // 2)
        for line in t_lines:
            d.text((x0 + 50, y), line, fill=text_primary, font=f_t)
            y += _line_height(t_size)
        if h_lines:
            y += 16
            d.rectangle([(x0 + 50, y), (x0 + 170, y + 5)], fill=accent)
            y += 24
            for line in h_lines:
                if y + _line_height(h_size) > inner_bottom + 10:
                    break
                d.text((x0 + 50, y), line, fill=text_muted, font=f_h)
                y += _line_height(h_size)

    lab = persona["lab"]
    hero, hero_credit = _source_hero(directive)

    # STORY SLIDE 1/3: the news (official announcement image when available)
    if hero is not None:
        from src.source_visuals import paste_card
        img1 = _hero_background(hero, (width, height), theme)
        d1 = ImageDraw.Draw(img1)
        draw_story_header(d1, img1, 1, "@Eraof_Ai // AI NEWS", f"NEW FROM {lab.upper()}")
        ib = paste_card(img1, hero, hero_box(hero, 60, 350, width - 60, 430, 600), radius=26, outline=accent, outline_w=3)
        d1 = ImageDraw.Draw(img1)
        _draw_credit(d1, hero_credit, ib[2] - 16, ib[3] - 16, size=22)
        news_card(d1, ib[3] + 34, 1480, center_group=False)
    else:
        img1 = base_wallpaper.copy()
        d1 = ImageDraw.Draw(img1)
        draw_story_header(d1, img1, 1, "@Eraof_Ai // AI NEWS", f"NEW FROM {lab.upper()}")
        news_card(d1, 360, 1480, center_group=True)
    draw_story_tap_indicator(d1, ">> TAP FOR HOW IT WORKS >>")
    path1 = STAGING_DIR / f"{output_prefix}_slide1.png"
    img1.save(path1, "PNG")
    slide_paths.append(str(path1))

    # STORY SLIDE 2/3: how it works + numbers (grounded)
    img2 = base_wallpaper.copy()
    d2 = ImageDraw.Draw(img2)
    draw_story_header(d2, img2, 2, "@Eraof_Ai // HOW IT WORKS", "FROM THE ANNOUNCEMENT")
    from src.stat_cards import extract_metrics, draw_stat_card, stat_card_height
    metrics = extract_metrics(directive.get("proof_text") or "")
    mech_txt = limit_words(points["mechanism"], 25)
    m_font, m_lines, m_size = fit_wrapped(d2, mech_txt, width - 220, 8, 42, 38)
    mech_h = 108 + _line_height(m_size) * len(m_lines) + 60
    stat_kw = dict(big_size=170, row_value_size=84, label_size=36)
    if metrics:
        num_h = 108 + stat_card_height(metrics, **stat_kw) + 60
    else:
        p_font, p_lines, p_size = fit_wrapped(d2, limit_words(points["proof"], 25), width - 220, 6, 42, 38)
        num_h = 108 + _line_height(p_size) * len(p_lines) + 60
    gap = 40
    region_top, region_bottom = 360, 1480
    scale_h = min(1.0, (region_bottom - region_top - gap) / float(mech_h + num_h))
    mech_h, num_h = int(mech_h * scale_h), int(num_h * scale_h)
    y = region_top + max(0, ((region_bottom - region_top) - (mech_h + gap + num_h)) // 2)
    mb = [(60, y), (width - 60, y + mech_h)]
    draw_card_with_shadow(d2, mb, radius=26, fill=card_fill, outline=card_outline, width=2, shadow=card_shadow)
    card_label(d2, 60, y, "[•] HOW IT WORKS", tag_fg_default, tag_bg_default)
    ty = y + 108
    for line in m_lines:
        if ty + _line_height(m_size) > y + mech_h - 20:
            break
        d2.text((110, ty), line, fill=text_primary, font=m_font)
        ty += _line_height(m_size)
    y2 = y + mech_h + gap
    nb = [(60, y2), (width - 60, y2 + num_h)]
    draw_card_with_shadow(d2, nb, radius=26, fill=card_fill, outline=card_outline, width=2, shadow=card_shadow)
    card_label(d2, 60, y2, "[+] BY THE NUMBERS", sem_ok_fg, sem_ok_bg)
    if metrics:
        draw_stat_card(
            d2, (110, y2 + 108, width - 110, y2 + num_h - 50), metrics,
            font_fn=lambda sz, b: get_font(sz, bold=b), **stat_kw, **_stat_colors(theme, dark_card),
        )
    else:
        ty = y2 + 108
        for line in p_lines:
            if ty + _line_height(p_size) > y2 + num_h - 20:
                break
            d2.text((110, ty), line, fill=text_primary, font=p_font)
            ty += _line_height(p_size)
    draw_story_tap_indicator(d2, ">> TAP TO VOTE >>")
    path2 = STAGING_DIR / f"{output_prefix}_slide2.png"
    img2.save(path2, "PNG")
    slide_paths.append(str(path2))

    # STORY SLIDE 3/3: question + clean un-voted poll slots (zero fabricated percentages)
    img3 = base_wallpaper.copy()
    d3 = ImageDraw.Draw(img3)
    draw_story_header(d3, img3, 3, "@Eraof_Ai // YOUR TAKE", "COMMUNITY POLL")
    question = cta.split("[A]")[0].strip() or "What do you think?"
    card_text(d3, [(60, 360), (width - 60, 760)], "[?] QUESTION", tag_fg_default, tag_bg_default,
              question, 50, 40, bold=True, max_words=30)
    opt_a, opt_b = _poll_options(cta)
    for i, opt in enumerate((opt_a, opt_b)):
        y0 = 800 + i * 130
        d3.rounded_rectangle([(95, y0), (width - 95, y0 + 104)], radius=16, fill=card_sub,
                             outline=accent if i == 0 else sec_accent, width=2)
        d3.text((125, y0 + 32), f"[{'AB'[i]}]  {opt}", fill=text_primary, font=get_font(34, bold=True))
    d3.text((95, 1080), "[*] Place the native poll sticker here", fill=text_muted, font=get_font(18))
    draw_card_with_shadow(d3, [(60, 1140), (width - 60, 1480)], radius=24, fill=card_fill, outline=card_outline, width=2, shadow=card_shadow)
    d3.text((95, 1180), "FOLLOW FOR DAILY AI NEWS", fill=accent, font=get_font(24, bold=True))
    d3.text((95, 1230), "@Eraof_Ai", fill=text_primary, font=get_font(52, bold=True))
    d3.text((95, 1320), "Facts from official lab announcements. AI-generated visuals.", fill=text_muted, font=get_font(26))
    draw_story_tap_indicator(d3, ">> REPLY WITH YOUR TAKE >>")
    path3 = STAGING_DIR / f"{output_prefix}_slide3.png"
    img3.save(path3, "PNG")
    slide_paths.append(str(path3))

    return slide_paths




# ---------------------------------------------------------------------------
# Daily Story brief (5-8 frames): strongest story first, no logo intro card
# ---------------------------------------------------------------------------
BRIEF_SAFE_X0, BRIEF_SAFE_X1 = 60, 1020
BRIEF_SAFE_Y0, BRIEF_SAFE_Y1 = 250, 1580
BRIEF_MAX_ITEMS = 4
BRIEF_SUMMARY_MAX_WORDS = 25


def story_summary(text: str) -> str:
    """Story-frame summary: <= 25 words, cut at a sentence (or clause/word) boundary."""
    return limit_words(text, BRIEF_SUMMARY_MAX_WORDS)


def _brief_poll(poll: Optional[Dict[str, Any]]) -> Optional[Tuple[str, str, str]]:
    if not poll:
        return None
    q = " ".join(str(poll.get("question") or "").split())
    opts = poll.get("options")
    if isinstance(opts, (list, tuple)) and len(opts) >= 2:
        a, b = str(opts[0]), str(opts[1])
    else:
        a, b = str(poll.get("a") or poll.get("A") or ""), str(poll.get("b") or poll.get("B") or "")
        if not (a and b):
            a, b = _poll_options(q)
            q = q.split("[A]")[0].strip()
    if not q:
        return None
    return q, " ".join(a.split())[:40], " ".join(b.split())[:40]


def _brief_item_hero(item: Dict[str, Any]) -> Tuple[Optional[Image.Image], str]:
    """Local hero file when given; otherwise the official-source image (lab domains only)."""
    for key in ("hero_path", "hero_url"):
        p = str(item.get(key) or "")
        if p and not p.startswith("http") and Path(p).exists():
            try:
                from src.source_visuals import visual_credit
                return Image.open(p).convert("RGB"), visual_credit(item.get("source_url") or "")
            except Exception:
                pass
    return _source_hero({"source_url": item.get("source_url") or ""})


def generate_daily_story_brief(
    items: List[Dict[str, Any]],
    poll: Optional[Dict[str, Any]],
    reel_teaser: Optional[Dict[str, Any]],
    cta: str,
    output_prefix: str = "story_brief",
    style: Optional[str] = None,
) -> List[str]:
    """
    Daily IG Story brief, 1080x1920, all text inside y 250..1580 and x 60..1020:
    F1 the strongest story straight away (no logo/intro card), F2..F4 one story each
    (summary <= 25 words), then an optional native-poll frame (no percentages), an
    optional "Today's Reel" teaser and a reply/DM prompt. 3-7 frames depending on inputs.
    """
    stories = [it for it in (items or []) if str((it or {}).get("title") or "").strip()][:BRIEF_MAX_ITEMS]
    poll_parts = _brief_poll(poll)
    teaser = reel_teaser if reel_teaser and str(reel_teaser.get("title") or "").strip() else None
    total = len(stories) + (1 if poll_parts else 0) + (1 if teaser else 0) + 1
    if not stories or total < 3:
        raise ValueError("daily story brief needs at least one story and 3 frames in total")

    W, H = 1080, 1920
    X0, X1 = BRIEF_SAFE_X0 + 10, BRIEF_SAFE_X1 - 10  # 70..1010
    CW = X1 - X0
    theme = get_style_theme((style or "keynote").strip().lower())
    dark_card = _is_dark_rgb(theme["card_fill"])
    accent = theme["accent_rgb"]
    card_fill, card_outline, card_shadow = theme["card_fill"], theme["card_outline"], theme["card_shadow"]
    text_rgb, muted = theme["text_rgb"], theme["muted_text_rgb"]
    on_bg = theme["title_on_bg_rgb"]
    tag_fg = accent if dark_card else theme["tag_text_rgb"]
    base = build_styled_background(W, H, theme)
    paths: List[str] = []

    def save(img: Image.Image) -> None:
        path = STAGING_DIR / f"{output_prefix}_frame{len(paths) + 1}.png"
        img.convert("RGB").save(path, "PNG")
        paths.append(str(path))

    def top_row(d: ImageDraw.ImageDraw, label: str, idx: int) -> None:
        f = get_font(28, bold=True)
        d.text((X0, BRIEF_SAFE_Y0 + 6), label, fill=on_bg, font=f)
        cnt = f"{idx}/{total}"
        fc = get_font(26, bold=True)
        bb = d.textbbox((0, 0), cnt, font=fc)
        w = bb[2] - bb[0]
        d.rounded_rectangle([(X1 - w - 36, BRIEF_SAFE_Y0), (X1, BRIEF_SAFE_Y0 + 50)], radius=14, fill=card_fill,
                            outline=card_outline, width=1)
        d.text((X1 - w - 18, BRIEF_SAFE_Y0 + 10), cnt, fill=text_rgb, font=fc)
        d.rectangle([(X0, BRIEF_SAFE_Y0 + 64), (X1, BRIEF_SAFE_Y0 + 68)], fill=accent)

    def pill(d: ImageDraw.ImageDraw, x: int, y: int, text: str) -> int:
        f = get_font(24, bold=True)
        bb = d.textbbox((0, 0), text, font=f)
        d.rounded_rectangle([(x, y), (x + bb[2] - bb[0] + 40, y + 48)], radius=12, fill=theme["tag_bg_rgb"],
                            outline=theme["tag_text_rgb"], width=1)
        d.text((x + 20, y + 11), text, fill=theme["tag_text_rgb"], font=f)
        return y + 48

    # ---- story frames ----------------------------------------------------
    for i, it in enumerate(stories):
        idx = len(paths) + 1
        title = " ".join(str(it.get("title") or "").split())
        summary = story_summary(str(it.get("summary") or ""))
        lab = " ".join(str(it.get("lab") or "").split()) or detect_persona(title, summary)["lab"]
        src = _source_label(it.get("source_url") or "") or lab
        hero, credit = _brief_item_hero(it)
        img = _hero_background(hero, (W, H), theme) if hero is not None else base.copy()
        d = ImageDraw.Draw(img)
        top_row(d, "TOP STORY TODAY" if i == 0 else "ALSO TODAY IN AI", idx)
        region_top, region_bottom = BRIEF_SAFE_Y0 + 100, BRIEF_SAFE_Y1 - 70
        # Card content sizes
        f_t, t_lines, t_size = fit_wrapped(d, title, CW - 100, 4, 84 if i == 0 else 72, 54, bold=True)
        t_h = int(round(t_size * 1.14)) * len(t_lines)
        s_h = 0
        if summary:
            f_s, s_lines, s_size = fit_wrapped(d, summary, CW - 100, 6, 44, 38)
            s_h = 36 + int(round(s_size * 1.28)) * len(s_lines)
        card_h = 48 + 30 + t_h + s_h + 2 * 50
        y = region_top
        if hero is not None:
            from src.source_visuals import paste_card
            max_img = (region_bottom - y) - card_h - 36
            if max_img >= 300:
                ib = paste_card(img, hero, hero_box(hero, X0, y, X1, 300, min(560, max_img)), radius=24,
                                outline=accent, outline_w=3)
                d = ImageDraw.Draw(img)
                _draw_credit(d, credit, ib[2] - 14, ib[3] - 14, size=22)
                y = ib[3] + 36
        else:
            y = region_top + max(0, ((region_bottom - region_top) - card_h) // 2)
        card_h = min(card_h, region_bottom - y)
        draw_card_with_shadow(d, [(X0, y), (X1, y + card_h)], radius=26, fill=card_fill, outline=card_outline,
                              width=2, shadow=card_shadow)
        yy = pill(d, X0 + 50, y + 50, lab.upper()[:28]) + 30
        for ln in t_lines:
            d.text((X0 + 50, yy), ln, fill=text_rgb, font=f_t)
            yy += int(round(t_size * 1.14))
        if summary:
            yy += 16
            d.rectangle([(X0 + 50, yy), (X0 + 170, yy + 5)], fill=accent)
            yy += 20
            for ln in s_lines:
                d.text((X0 + 50, yy), ln, fill=muted, font=f_s)
                yy += int(round(s_size * 1.28))
        d.text((X0, BRIEF_SAFE_Y1 - 44), f"Source: {src}", fill=on_bg, font=get_font(26, bold=True))
        tap = "TAP FOR MORE >"
        ft = get_font(26, bold=True)
        bb = d.textbbox((0, 0), tap, font=ft)
        d.text((X1 - (bb[2] - bb[0]), BRIEF_SAFE_Y1 - 44), tap, fill=accent if _is_dark_rgb(theme["bg_gradient_top"]) else tag_fg, font=ft)
        save(img)

    # ---- poll frame --------------------------------------------------------
    if poll_parts:
        q, a, b = poll_parts
        img = base.copy()
        d = ImageDraw.Draw(img)
        top_row(d, "QUICK POLL", len(paths) + 1)
        f_q, q_lines, q_size = fit_wrapped(d, limit_words(q, 25), CW - 100, 5, 66, 48, bold=True)
        q_h = int(round(q_size * 1.18)) * len(q_lines)
        card_h = 48 + 30 + q_h + 100
        opt_h, gap = 120, 30
        group = card_h + 50 + 2 * opt_h + gap + 70
        y = BRIEF_SAFE_Y0 + 100 + max(0, ((BRIEF_SAFE_Y1 - 70 - BRIEF_SAFE_Y0 - 100) - group) // 2)
        draw_card_with_shadow(d, [(X0, y), (X1, y + card_h)], radius=26, fill=card_fill, outline=accent, width=3,
                              shadow=card_shadow)
        yy = pill(d, X0 + 50, y + 50, "YOUR CALL") + 30
        for ln in q_lines:
            d.text((X0 + 50, yy), ln, fill=text_rgb, font=f_q)
            yy += int(round(q_size * 1.18))
        y_opt = y + card_h + 50
        for k, opt in enumerate((a, b)):
            oy = y_opt + k * (opt_h + gap)
            d.rounded_rectangle([(X0 + 30, oy), (X1 - 30, oy + opt_h)], radius=20,
                                fill=theme["card_sub_fill"] if dark_card else card_fill,
                                outline=accent if k == 0 else theme["secondary_accent_rgb"], width=3)
            fo, ol, _ = fit_wrapped(d, opt, CW - 160, 1, 44, 32, bold=True)
            d.text((X0 + 70, oy + (opt_h - 52) // 2), f"{'AB'[k]}   {ol[0] if ol else opt}", fill=text_rgb, font=fo)
        d.text((X0 + 30, y_opt + 2 * opt_h + gap + 26), "Vote with the poll, or reply A or B.", fill=on_bg,
               font=get_font(30))
        save(img)

    # ---- reel teaser frame -------------------------------------------------
    if teaser:
        img = base.copy()
        d = ImageDraw.Draw(img)
        top_row(d, "TODAY'S REEL", len(paths) + 1)
        t_title = " ".join(str(teaser.get("title") or "").split())
        t_hook = limit_words(str(teaser.get("hook") or ""), 18)
        f_t, t_lines, t_size = fit_wrapped(d, t_title, CW, 3, 66, 50, bold=True)
        y = BRIEF_SAFE_Y0 + 110
        for ln in t_lines:
            d.text((X0, y), ln, fill=on_bg, font=f_t)
            y += int(round(t_size * 1.14))
        if t_hook:
            f_h, h_lines, h_size = fit_wrapped(d, t_hook, CW, 3, 40, 34)
            y += 10
            for ln in h_lines:
                d.text((X0, y), ln, fill=on_bg, font=f_h)
                y += int(round(h_size * 1.26))
        y += 40
        # 9:16 preview slot (reel frame when given, else a play card) - the Reel sticker sits here
        slot_bottom = BRIEF_SAFE_Y1 - 90
        slot_h = max(360, slot_bottom - y)
        slot_w = int(slot_h * 9 / 16)
        sx0 = (W - slot_w) // 2
        thumb = None
        for key in ("thumbnail_path", "frame_path"):
            p = str(teaser.get(key) or "")
            if p and Path(p).exists():
                try:
                    thumb = Image.open(p).convert("RGB")
                except Exception:
                    thumb = None
        if thumb is not None:
            from src.source_visuals import paste_card
            paste_card(img, thumb, (sx0, y, sx0 + slot_w, y + slot_h), radius=28, outline=accent, outline_w=4)
            d = ImageDraw.Draw(img)
        else:
            draw_card_with_shadow(d, [(sx0, y), (sx0 + slot_w, y + slot_h)], radius=28, fill=card_fill,
                                  outline=accent, width=4, shadow=card_shadow)
        cx, cy, r = W // 2, y + slot_h // 2, 70
        d.ellipse([(cx - r, cy - r), (cx + r, cy + r)], fill=accent)
        d.polygon([(cx - 22, cy - 36), (cx - 22, cy + 36), (cx + 40, cy)], fill=_ink_on(accent))
        line = f"Watch it now on {BRAND_HANDLE}"
        fl = get_font(32, bold=True)
        bb = d.textbbox((0, 0), line, font=fl)
        d.text(((W - (bb[2] - bb[0])) // 2, BRIEF_SAFE_Y1 - 60), line, fill=on_bg, font=fl)
        save(img)

    # ---- reply / DM prompt frame ------------------------------------------
    img = base.copy()
    d = ImageDraw.Draw(img)
    top_row(d, "YOUR TURN", len(paths) + 1)
    prompt = " ".join(str(cta or "").split()) or "Which story should we break down next? Reply and tell us."
    f_p, p_lines, p_size = fit_wrapped(d, limit_words(prompt, 30), CW - 100, 6, 70, 50, bold=True)
    p_h = int(round(p_size * 1.16)) * len(p_lines)
    card_h = 70 + p_h + 70 + 110 + 60
    y = BRIEF_SAFE_Y0 + 100 + max(0, ((BRIEF_SAFE_Y1 - 200 - BRIEF_SAFE_Y0 - 100) - card_h) // 2)
    draw_card_with_shadow(d, [(X0, y), (X1, y + card_h)], radius=28, fill=card_fill, outline=accent, width=3,
                          shadow=card_shadow)
    yy = y + 70
    for ln in p_lines:
        d.text((X0 + 50, yy), ln, fill=text_rgb, font=f_p)
        yy += int(round(p_size * 1.16))
    yy += 50
    d.rounded_rectangle([(X0 + 50, yy), (X1 - 50, yy + 96)], radius=48, fill=theme["card_sub_fill"] if dark_card else (241, 245, 249),
                        outline=card_outline, width=2)
    d.text((X0 + 90, yy + 28), "Reply to this story or DM us", fill=muted, font=get_font(34))
    d.text((X0, BRIEF_SAFE_Y1 - 120), BRAND_HANDLE, fill=on_bg, font=get_font(48, bold=True))
    d.text((X0, BRIEF_SAFE_Y1 - 50), "Facts from official sources. AI-generated visuals.", fill=on_bg,
           font=get_font(24))
    save(img)
    return paths


if __name__ == "__main__":
    test_directive = {
        "title": "Gemini 2.5 Flash: Autonomous SWE-bench Leap",
        "hook_narration": "Gemini 2.5 Flash just shattered SWE-bench coding benchmarks with a verified +14.2% gain!",
        "body_narration": "DeepMind confirmed real-time multimodal reasoning and native coding automation inside Gemini 2.5. Benchmark data shows significant gains across complex multi-file repo edits and automated tests.",
        "call_to_action": "Will multimodal test-time compute make all single-pass code models obsolete?"
    }
    slides = generate_carousel_deck(test_directive, "test_deck")
    print(f"Generated {len(slides)} carousel slides successfully:")
    for s in slides:
        print(" -", s)
