"""
7-Page Poster & Infographic Carousel Generation Engine for AI Tech Broadcaster
Generates high-retention 7-page poster decks (1080x1080) and 3-slide vertical Story decks
(1080x1920, 9:16) across rotating visual themes from `src.style_rotator.STYLE_THEMES`:
- keynote (Executive Keynote Stage)
- cyberpunk (Cybernetic Lab Neon Dark Terminal)
- minimalist (Swiss Editorial High-Contrast Light)
- news_desk (Breaking Broadcast Desk)
- ZERO audio waves; ZERO fabricated poll percentages; strict IG/TikTok Story safe zones (y=260..1580).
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


def generate_carousel_deck(
    directive: Dict[str, Any],
    output_prefix: str = "poster_deck",
    style: Optional[str] = None,
) -> List[str]:
    """
    Generate 7 high-impact, beautifully designed poster pages (1080x1080) themed via `STYLE_THEMES`.
    Zero voice waves; zero fabricated poll percentages; pure executive AI technical poster presentation.
    """
    width, height = 1080, 1080
    resolved_style = (style or directive.get("style") or "keynote").strip().lower()
    theme = get_style_theme(resolved_style)
    dark_card = _is_dark_rgb(theme["card_fill"])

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

    # High-contrast semantic colors adapted to dark vs light cards
    sem_danger_fg = (248, 113, 113) if dark_card else (185, 28, 28)
    sem_danger_bg = card_sub if dark_card else (254, 242, 242)
    sem_danger_out = (248, 113, 113) if dark_card else (252, 165, 165)

    sem_ok_fg = (52, 211, 153) if dark_card else (5, 150, 105)
    sem_ok_bg = card_sub if dark_card else (236, 253, 245)
    sem_ok_out = (52, 211, 153) if dark_card else (52, 211, 153)

    sem_info_fg = accent if dark_card else (2, 132, 199)
    sem_info_bg = card_sub if dark_card else (224, 242, 254)

    headline = directive.get("title") or "Frontier AI Breakthrough"
    hook = directive.get("hook_narration") or headline
    body = directive.get("body_narration") or ""
    cta = directive.get("call_to_action") or "What do you think? Drop your perspective below!"

    slide_paths = []
    logo_icon = get_circular_logo(size=52)

    # Fetch photorealistic FLUX.1 generative AI visual for this technical story (skipped during pytest)
    ai_backdrop = None
    if "PYTEST_CURRENT_TEST" not in os.environ:
        try:
            from src.pollinations_client import generate_visual_for_story
            from PIL import ImageEnhance
            visual_path = generate_visual_for_story(headline, aspect_ratio="1:1")
            if visual_path and visual_path.exists():
                raw_ai = Image.open(visual_path).convert("RGB").resize((width, height), Image.Resampling.LANCZOS)
                ai_backdrop = ImageEnhance.Brightness(raw_ai).enhance(0.45)
        except Exception:
            pass

    base_wallpaper = build_styled_background(width, height, theme, ai_backdrop=ai_backdrop)

    persona = detect_persona(headline + " " + hook + " " + body)  # lab theme only, never a person
    persona_accent = accent if dark_card else persona["accent_color"]
    points = _grounded_points(directive)
    source_url = directive.get("source_url") or ""

    def draw_common_header(d: ImageDraw.ImageDraw, img: Image.Image, page_num: int, tag_text: str, tag_clr: tuple, tag_bg: tuple):
        # Top dual-accent line
        d.rectangle([(0, 0), (width // 2, 8)], fill=accent)
        d.rectangle([(width // 2, 0), (width, 8)], fill=sec_accent)

        # Brand Card
        brand_card = [(60, 50), (360, 120)]
        draw_card_with_shadow(d, brand_card, radius=16, fill=card_fill, outline=card_outline, width=1, shadow=card_shadow)
        if logo_icon:
            img.paste(logo_icon, (75, 58), mask=logo_icon)
            bx = 140
        else:
            d.ellipse([(75, 60), (125, 110)], fill=accent)
            bx = 140
        d.text((bx, 62), "ERA OF AI", fill=text_primary, font=get_font(26, bold=True))
        d.text((bx, 92), theme["badge_label"], fill=accent, font=get_font(13, bold=True))

        # Lab source chip (which lab the news is about; no people)
        persona_card = [(380, 50), (780, 120)]
        draw_card_with_shadow(d, persona_card, radius=16, fill=card_fill, outline=persona_accent, width=1, shadow=card_shadow)
        d.text((400, 62), f"NEWS: {persona['lab'].upper()}"[:24], fill=text_primary, font=get_font(22, bold=True))
        d.text((400, 92), "AI NEWS DESK", fill=persona_accent, font=get_font(13, bold=True))

        # Page Counter Pill
        d.rounded_rectangle([(width - 240, 58), (width - 60, 112)], radius=16, fill=card_fill, outline=card_outline, width=1)
        d.text((width - 215, 72), f"POSTER 0{page_num} / 07", fill=text_primary, font=get_font(18, bold=True))

        # Category Pill
        d.rounded_rectangle([(60, 150), (450, 198)], radius=14, fill=tag_bg, outline=tag_clr, width=1)
        d.text((80, 162), tag_text, fill=tag_clr, font=get_font(18, bold=True))

    def draw_common_footer(d: ImageDraw.ImageDraw, swipe_hint: str):
        footer_y = height - 58
        pill_box = [(50, height - 76), (width - 50, height - 22)]
        d.rounded_rectangle(
            [(pill_box[0][0] + 3, pill_box[0][1] + 4), (pill_box[1][0] + 3, pill_box[1][1] + 4)],
            radius=16,
            fill=card_shadow,
        )
        d.rounded_rectangle(pill_box, radius=16, fill=card_fill, outline=card_outline, width=1)
        d.text((80, footer_y - 8), "@Eraof_Ai  •  t.me/Eraof_Ai", fill=text_primary, font=get_font(20, bold=True))
        d.text((width - 340, footer_y - 8), swipe_hint, fill=accent, font=get_font(20, bold=True))

    font_body = get_font(34, bold=False)
    font_big = get_font(46, bold=True)

    def text_slide(n: int, tag: str, tag_fg: tuple, tag_bg: tuple, title_text: str, text: str,
                   hint: str, big: bool = False) -> None:
        img = base_wallpaper.copy()
        d = ImageDraw.Draw(img)
        draw_common_header(d, img, n, tag, tag_fg, tag_bg)
        draw_title(d, title_text, theme=theme)
        draw_card_with_shadow(d, [(60, 280), (width - 60, height - 110)], radius=24, fill=card_fill,
                              outline=card_outline, width=2, shadow=card_shadow)
        fnt = font_big if big else font_body
        step = 58 if big else 48
        y = 320
        for line in wrap_text(text, fnt, width - 200, d)[:11 if not big else 9]:
            d.text((100, y), line, fill=text_primary, font=fnt)
            y += step
        draw_common_footer(d, hint)
        path = STAGING_DIR / f"{output_prefix}_slide{n}.png"
        img.save(path, "PNG")
        slide_paths.append(str(path))

    lab = persona["lab"]
    text_slide(1, f"// NEW FROM {lab.upper()}"[:26], tag_fg_default, tag_bg_default, headline, hook,
               "SWIPE FOR DETAILS >", big=True)
    text_slide(2, "// WHAT'S NEW", sem_info_fg, sem_info_bg, "What Was Announced", points["mechanism"], "SWIPE >")
    text_slide(3, "// HOW IT WORKS", tag_fg_default, tag_bg_default, "How It Works",
               body or points["mechanism"], "SWIPE >")
    text_slide(4, "// BY THE NUMBERS", sem_ok_fg, sem_ok_bg, "By The Numbers", points["proof"], "SWIPE >")
    text_slide(5, "// WHY IT MATTERS", sem_info_fg, sem_info_bg, "Why It Matters", points["implication"], "SWIPE >")
    src_label = _source_label(source_url)
    text_slide(6, "// THE SOURCE", tag_fg_default, tag_bg_default, "Read The Original",
               f"Official source: {lab}. " + (f"Full announcement at {src_label}." if src_label else "")
               + " Every fact in this post comes from that announcement.", "SWIPE >")

    # Slide 7: question + neutral, un-voted poll (no fabricated percentages)
    img7 = base_wallpaper.copy()
    d7 = ImageDraw.Draw(img7)
    draw_common_header(d7, img7, 7, "// YOUR TAKE", sem_danger_fg, sem_danger_bg)
    draw_card_with_shadow(d7, [(60, 220), (width - 60, 560)], radius=24, fill=card_fill, outline=accent, width=2, shadow=card_shadow)
    yc = 260
    question7 = cta.split("[A]")[0].strip() or "What do you think?"
    for line in wrap_text(question7, get_font(40, bold=True), 900, d7)[:5]:
        d7.text((95, yc), line, fill=text_primary, font=get_font(40, bold=True))
        yc += 54
    opt_a, opt_b = _poll_options(cta)
    for i, opt in enumerate((opt_a, opt_b)):
        y0 = 600 + i * 120
        d7.rounded_rectangle([(95, y0), (width - 95, y0 + 96)], radius=14, fill=card_sub,
                             outline=accent if i == 0 else card_outline, width=2)
        d7.text((125, y0 + 28), f"[{'AB'[i]}]  {opt}", fill=text_primary, font=get_font(32, bold=True))
    d7.text((95, 860), "Comment A or B. Follow @Eraof_Ai for daily AI news.", fill=text_muted, font=get_font(26))
    draw_common_footer(d7, "JOIN THE DISCUSSION >")
    path7 = STAGING_DIR / f"{output_prefix}_slide7.png"
    img7.save(path7, "PNG")
    slide_paths.append(str(path7))

    return slide_paths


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
    hook = directive.get("hook_narration", "")
    body = directive.get("body_narration", "")
    cta = directive.get("call_to_action") or "Will you try this? [A] Yes [B] Not yet"
    persona = detect_persona(title, body)  # lab theme only, never a person
    points = _grounded_points(directive)

    def draw_story_header(d: ImageDraw.ImageDraw, img: Image.Image, slide_idx: int, main_title: str, subtitle: str):
        """Header anchored strictly inside vertical safe zone (y >= 260)."""
        logo = get_circular_logo(size=54)
        if logo:
            img.paste(logo, (60, STORY_SAFE_Y_MIN), mask=logo)
            text_x = 128
        else:
            text_x = 60

        d.text((text_x, STORY_SAFE_Y_MIN + 4), main_title, fill=header_fg, font=get_font(22, bold=True))
        d.text((text_x, STORY_SAFE_Y_MIN + 32), f"{subtitle}  •  {theme['badge_label']}", fill=header_sub_fg, font=get_font(15, bold=True))

        # Slide counter pill (y=264..314)
        d.rounded_rectangle(
            [(width - 195, STORY_SAFE_Y_MIN + 4), (width - 60, STORY_SAFE_Y_MIN + 54)],
            radius=14,
            fill=card_fill,
            outline=card_outline,
            width=2,
        )
        d.text((width - 175, STORY_SAFE_Y_MIN + 16), f"STORY {slide_idx}/3", fill=accent, font=get_font(18, bold=True))

    def draw_story_tap_indicator(d: ImageDraw.ImageDraw, label: str):
        """Tap guidance pill anchored strictly inside vertical safe zone (y <= 1580)."""
        box_y0 = 1512
        box_y1 = 1568
        d.rounded_rectangle([(110, box_y0), (width - 110, box_y1)], radius=16, fill=card_fill, outline=accent, width=2)
        d.text((155, box_y0 + 16), label, fill=accent, font=get_font(20, bold=True))

    def card_text(d: ImageDraw.ImageDraw, box, label: str, label_fg, label_bg, text: str, font, step: int, max_lines: int):
        x0, y0, x1, y1 = box[0][0], box[0][1], box[1][0], box[1][1]
        draw_card_with_shadow(d, box, radius=26, fill=card_fill, outline=card_outline, width=2, shadow=card_shadow)
        d.rounded_rectangle([(x0 + 35, y0 + 28), (x0 + 435, y0 + 68)], radius=10, fill=label_bg, outline=label_fg, width=1)
        d.text((x0 + 55, y0 + 37), label, fill=label_fg, font=get_font(18, bold=True))
        y = y0 + 96
        for line in wrap_text(text, font, (x1 - x0) - 80, d)[:max_lines]:
            if y + step > y1 - 20:
                break
            d.text((x0 + 35, y), line, fill=text_primary, font=font)
            y += step

    lab = persona["lab"]

    # STORY SLIDE 1/3: the news
    img1 = base_wallpaper.copy()
    d1 = ImageDraw.Draw(img1)
    draw_story_header(d1, img1, 1, "@Eraof_Ai // AI NEWS", f"NEW FROM {lab.upper()}")
    card_text(d1, [(60, 360), (width - 60, 940)], "[!] JUST ANNOUNCED", sem_danger_fg, sem_danger_bg,
              title, get_font(52, bold=True), 64, 7)
    card_text(d1, [(60, 970), (width - 60, 1480)], "[•] THE SHORT VERSION", tag_fg_default, tag_bg_default,
              hook or title, get_font(36), 50, 7)
    draw_story_tap_indicator(d1, ">> TAP FOR HOW IT WORKS >>")
    path1 = STAGING_DIR / f"{output_prefix}_slide1.png"
    img1.save(path1, "PNG")
    slide_paths.append(str(path1))

    # STORY SLIDE 2/3: how it works + numbers (grounded)
    img2 = base_wallpaper.copy()
    d2 = ImageDraw.Draw(img2)
    draw_story_header(d2, img2, 2, "@Eraof_Ai // HOW IT WORKS", "FROM THE ANNOUNCEMENT")
    card_text(d2, [(60, 360), (width - 60, 1000)], "[•] HOW IT WORKS", tag_fg_default, tag_bg_default,
              points["mechanism"], get_font(36), 50, 10)
    card_text(d2, [(60, 1030), (width - 60, 1480)], "[+] BY THE NUMBERS", sem_ok_fg, sem_ok_bg,
              points["proof"], get_font(34), 48, 6)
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
              question, get_font(44, bold=True), 58, 5)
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
    d3.text((95, 1320), "Facts from official lab announcements. AI-generated visuals.", fill=text_muted, font=get_font(22))
    draw_story_tap_indicator(d3, ">> REPLY WITH YOUR TAKE >>")
    path3 = STAGING_DIR / f"{output_prefix}_slide3.png"
    img3.save(path3, "PNG")
    slide_paths.append(str(path3))

    return slide_paths


if __name__ == "__main__":
    test_directive = {
        "title": "Gemini 2.5 Flash: Autonomous SWE-bench Leap",
        "hook_narration": "Gemini 2.5 Flash just shattered SWE-bench coding benchmarks with a verified +14.2% gain!",
        "body_narration": "DeepMind confirmed real-time multimodal reasoning and native coding automation inside Gemini 2.5. Benchmark data shows significant gains across complex multi-file repo edits and automated tests.",
        "call_to_action": "Will multimodal test-time compute make all single-pass code models obsolete?"
    }
    slides = generate_carousel_deck(test_directive, "test_7page_deck")
    print(f"Generated {len(slides)} poster pages successfully:")
    for s in slides:
        print(" -", s)
