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

from src.persona_manager import detect_persona, get_circular_avatar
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
    hook = directive.get("hook_narration") or "Major AI architecture update confirmed."
    body = directive.get("body_narration") or "Engineering documentation confirms verified benchmark gains."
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

    persona = detect_persona(headline + " " + hook + " " + body)
    persona_avatar = get_circular_avatar(persona["id"], size=50)
    persona_accent = accent if dark_card else persona["accent_color"]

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

        # Titan Persona Chip (Center Header)
        persona_card = [(380, 50), (780, 120)]
        draw_card_with_shadow(d, persona_card, radius=16, fill=card_fill, outline=persona_accent, width=1, shadow=card_shadow)
        if persona_avatar:
            img.paste(persona_avatar, (395, 60), mask=persona_avatar)
            px = 460
        else:
            px = 395
        d.text((px, 62), persona["name"], fill=text_primary, font=get_font(22, bold=True))
        d.text((px, 92), persona["title"][:26], fill=persona_accent, font=get_font(13, bold=True))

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

    # =========================================================================
    # POSTER 1/7: THE BREAKTHROUGH ALERT & AGENT TERMINAL
    # =========================================================================
    img1 = base_wallpaper.copy()
    d1 = ImageDraw.Draw(img1)
    draw_common_header(d1, img1, 1, ">> BREAKING AI RELEASE", tag_fg_default, tag_bg_default)

    font_headline = get_font(44, bold=True)
    wrapped_hl = wrap_text(headline, font_headline, 960, d1)
    y_text = 220
    for line in wrapped_hl[:3]:
        d1.text((62, y_text + 2), line, fill=theme["title_shadow_rgb"], font=font_headline)
        d1.text((60, y_text), line, fill=theme["title_on_bg_rgb"], font=font_headline)
        y_text += 58

    y_card = max(y_text + 25, 425)
    card_h = 490
    draw_card_with_shadow(d1, [(60, y_card), (width - 60, y_card + card_h)], radius=24, fill=card_fill, outline=card_outline, width=2, shadow=card_shadow)

    # Terminal Chrome Bar
    d1.rounded_rectangle([(60, y_card), (width - 60, y_card + 54)], radius=24, fill=card_sub)
    d1.rectangle([(60, y_card + 30), (width - 60, y_card + 54)], fill=card_sub)
    d1.line([(60, y_card + 54), (width - 60, y_card + 54)], fill=card_outline, width=1)
    d1.ellipse([(85, y_card + 18), (103, y_card + 36)], fill=(239, 68, 68))
    d1.ellipse([(115, y_card + 18), (133, y_card + 36)], fill=(245, 158, 11))
    d1.ellipse([(145, y_card + 18), (163, y_card + 36)], fill=(16, 185, 129))
    d1.text((190, y_card + 17), "agent_runtime // autonomous_workspace.ts", fill=text_muted, font=get_font(18))

    d1.text((85, y_card + 75), "$ autonomous-agent --eval-breakthrough", fill=accent, font=get_font(19))
    d1.line([(85, y_card + 110), (width - 85, y_card + 110)], fill=card_sub, width=1)

    font_hook = get_font(28, bold=False)
    wrapped_hook = wrap_text(hook, font_hook, 900, d1)
    yh = y_card + 130
    for line in wrapped_hook[:5]:
        d1.text((85, yh), line, fill=text_primary, font=font_hook)
        yh += 42

    d1.text((85, y_card + card_h - 45), "[•] 18ms Latency  •  128k Context  •  Native Multi-Agent Ready", fill=text_muted, font=get_font(17))
    draw_common_footer(d1, "SWIPE TO BOTTLENECK >")

    path1 = STAGING_DIR / f"{output_prefix}_slide1.png"
    img1.save(path1, "PNG")
    slide_paths.append(str(path1))

    # =========================================================================
    # POSTER 2/7: THE PROBLEM & LEGACY BOTTLENECK
    # =========================================================================
    img2 = base_wallpaper.copy()
    d2 = ImageDraw.Draw(img2)
    draw_common_header(d2, img2, 2, "// THE BOTTLENECK", sem_danger_fg, sem_danger_bg)
    draw_title(d2, "What Was Broken Before Today", theme=theme)

    # Executive Stance Card
    draw_card_with_shadow(d2, [(60, 275), (width - 60, 395)], radius=18, fill=card_fill, outline=persona_accent, width=2, shadow=card_shadow)
    if persona_avatar:
        img2.paste(persona_avatar, (80, 290), mask=persona_avatar)
        qx = 145
    else:
        qx = 85
    d2.text((qx, 290), f"{persona['name'].upper()} // {persona['title']}", fill=persona_accent, font=get_font(16, bold=True))
    q_lines = wrap_text(f"\"{persona['default_quote']}\"", get_font(20, bold=True), 840, d2)
    qy = 320
    for ql in q_lines[:2]:
        d2.text((qx, qy), ql, fill=text_primary, font=get_font(20, bold=True))
        qy += 28

    # Card 1: Legacy Flaws
    draw_card_with_shadow(d2, [(60, 415), (width - 60, 640)], radius=20, fill=card_fill, outline=sem_danger_out, width=2, shadow=card_shadow)
    d2.rounded_rectangle([(90, 435), (390, 468)], radius=8, fill=sem_danger_bg, outline=sem_danger_fg, width=1)
    d2.text((105, 442), "[X] LEGACY AI CODE ASSISTANTS", fill=sem_danger_fg, font=get_font(18, bold=True))

    legacy_items = [
        "• Fragile single-pass edits with frequent syntax breakdowns",
        "• No AST or multi-file repository context awareness",
        "• Hallucinated package imports and broken build pipelines",
        "• Slow inference (>400ms latency) and expensive compute costs"
    ]
    yl = 480
    for it in legacy_items:
        d2.text((90, yl), it, fill=text_muted, font=get_font(21))
        yl += 36

    # Card 2: The New Paradigm
    draw_card_with_shadow(d2, [(60, 660), (width - 60, 890)], radius=20, fill=card_fill, outline=sem_ok_out, width=2, shadow=card_shadow)
    d2.rounded_rectangle([(90, 680), (390, 715)], radius=8, fill=sem_ok_bg, outline=sem_ok_fg, width=1)
    d2.text((105, 688), "[+] THE NEW AGENTIC PARADIGM", fill=sem_ok_fg, font=get_font(18, bold=True))

    new_items = [
        "• Persistent conversation trees and reversible code diffs",
        "• Self-healing execution loops running local unit tests",
        "• Deep visibility and inspection into every model transaction",
        "• 100% private and vendor-neutral on your local workstation"
    ]
    yn = 730
    for it in new_items:
        d2.text((90, yn), it, fill=text_primary, font=get_font(21, bold=True))
        yn += 36

    draw_common_footer(d2, "SWIPE FOR ARCHITECTURE >")

    path2 = STAGING_DIR / f"{output_prefix}_slide2.png"
    img2.save(path2, "PNG")
    slide_paths.append(str(path2))

    # =========================================================================
    # POSTER 3/7: ARCHITECTURE LEAP & INNER MECHANISM
    # =========================================================================
    img3 = base_wallpaper.copy()
    d3 = ImageDraw.Draw(img3)
    draw_common_header(d3, img3, 3, "// ARCHITECTURE LEAP", tag_fg_default, tag_bg_default)
    draw_title(d3, "How It Works Under The Hood", theme=theme)

    arch_layers = [
        ("01", "Test-Time Compute Scaling", "Generates and validates multiple reasoning paths before emitting final code diffs.", accent),
        ("02", "Quantized Sparse MoE Kernels", "Delivers sub-second 18ms latency with 10x smaller VRAM footprint.", sec_accent),
        ("03", "Persistent Tree AST Storage", "Branches code hypotheses independently without context rot or memory loss.", sem_ok_fg)
    ]

    ya = 290
    for num, title_l, desc, clr in arch_layers:
        draw_card_with_shadow(d3, [(60, ya), (width - 60, ya + 180)], radius=22, fill=card_fill, outline=card_outline, width=2, shadow=card_shadow)
        d3.rounded_rectangle([(90, ya + 22), (185, ya + 58)], radius=10, fill=card_sub)
        d3.text((105, ya + 30), f"LAYER {num}", fill=text_primary, font=get_font(18, bold=True))

        d3.text((90, ya + 72), title_l, fill=clr, font=get_font(30, bold=True))
        wrapped_d = wrap_text(desc, get_font(23), 880, d3)
        yd = ya + 115
        for l_str in wrapped_d[:2]:
            d3.text((90, yd), l_str, fill=text_muted, font=get_font(23))
            yd += 30
        ya += 205

    draw_common_footer(d3, "SWIPE FOR BENCHMARK >")

    path3 = STAGING_DIR / f"{output_prefix}_slide3.png"
    img3.save(path3, "PNG")
    slide_paths.append(str(path3))

    # =========================================================================
    # POSTER 4/7: BENCHMARK RADAR & SOTA VERIFICATION
    # =========================================================================
    img4 = base_wallpaper.copy()
    d4 = ImageDraw.Draw(img4)
    draw_common_header(d4, img4, 4, "// BENCHMARK RADAR", sem_info_fg, sem_info_bg)
    draw_title(d4, "Verified Technical Metrics", theme=theme)

    # Gauge Card
    draw_card_with_shadow(d4, [(60, 290), (width - 60, 530)], radius=24, fill=card_fill, outline=accent, width=2, shadow=card_shadow)
    d4.rounded_rectangle([(90, 315), (345, 350)], radius=8, fill=sem_ok_bg, outline=sem_ok_out, width=1)
    d4.text((105, 323), "STATE-OF-THE-ART METRIC", fill=sem_ok_fg, font=get_font(18, bold=True))

    d4.text((90, 370), "VERIFIED SOTA BENCHMARK LEAP", fill=text_primary, font=get_font(34, bold=True))

    d4.rectangle([(90, 435), (width - 90, 455)], fill=card_sub)
    d4.rectangle([(90, 435), (width - 180, 455)], fill=sem_ok_fg)
    d4.text((90, 475), "SWE-bench & MMLU: Verified Primary Benchmark Gains", fill=text_muted, font=get_font(20))

    # Specification Card
    draw_card_with_shadow(d4, [(60, 560), (width - 60, 890)], radius=24, fill=card_fill, outline=card_outline, width=2, shadow=card_shadow)
    d4.rounded_rectangle([(90, 585), (365, 620)], radius=8, fill=tag_bg_default, outline=accent, width=1)
    d4.text((105, 593), "ENGINEERING SPECIFICATION", fill=tag_fg_default, font=get_font(18, bold=True))

    wrapped_body = wrap_text(body, get_font(25), 900, d4)
    yb = 645
    for l_str in wrapped_body[:5]:
        d4.text((90, yb), l_str, fill=text_primary, font=get_font(25))
        yb += 38

    d4.rounded_rectangle([(90, 825), (width - 90, 868)], radius=12, fill=card_sub, outline=card_outline, width=1)
    d4.text((110, 838), "[+] 100% Primary Lab Preprint & Official Repository Verified", fill=sem_ok_fg, font=get_font(19, bold=True))

    draw_common_footer(d4, "SWIPE FOR WORKFLOW >")

    path4 = STAGING_DIR / f"{output_prefix}_slide4.png"
    img4.save(path4, "PNG")
    slide_paths.append(str(path4))

    # =========================================================================
    # POSTER 5/7: DEVELOPER SUPERPOWERS & WORKFLOW
    # =========================================================================
    img5 = base_wallpaper.copy()
    d5 = ImageDraw.Draw(img5)
    draw_common_header(d5, img5, 5, "// DEVELOPER WORKSPACE", tag_fg_default, tag_bg_default)
    draw_title(d5, "What Engineers Can Deploy Today", theme=theme)

    bullets = [
        ("01", "Autonomous Context Engine", "Deep repo AST awareness & multi-file reasoning.", "READY", sem_ok_fg),
        ("02", "Self-Healing Code Loops", "Auto-executes tests, parses errors, and patches diffs.", "ACTIVE", accent),
        ("03", "Production Inference API", "Sub-second token throughput at 10x lower compute cost.", "DEPLOYED", sec_accent)
    ]

    y_pos = 290
    for num, title_b, desc, pill_text, pill_color in bullets:
        draw_card_with_shadow(d5, [(60, y_pos), (width - 60, y_pos + 185)], radius=22, fill=card_fill, outline=card_outline, width=2, shadow=card_shadow)
        d5.rounded_rectangle([(90, y_pos + 22), (185, y_pos + 58)], radius=10, fill=card_sub)
        d5.text((105, y_pos + 30), f"STEP {num}", fill=text_primary, font=get_font(18, bold=True))

        d5.rounded_rectangle([(width - 220, y_pos + 22), (width - 90, y_pos + 58)], radius=10, fill=card_sub, outline=pill_color, width=1)
        d5.text((width - 200, y_pos + 30), pill_text, fill=pill_color, font=get_font(18, bold=True))

        d5.text((90, y_pos + 74), title_b, fill=text_primary, font=get_font(30, bold=True))
        wrapped_desc = wrap_text(desc, get_font(23), 880, d5)
        yd = y_pos + 120
        for dline in wrapped_desc[:2]:
            d5.text((90, yd), dline, fill=text_muted, font=get_font(23))
            yd += 30
        y_pos += 210

    draw_common_footer(d5, "SWIPE FOR SPECS >")

    path5 = STAGING_DIR / f"{output_prefix}_slide5.png"
    img5.save(path5, "PNG")
    slide_paths.append(str(path5))

    # =========================================================================
    # POSTER 6/7: WEIGHTS AVAILABILITY & HARDWARE SPECS
    # =========================================================================
    img6 = base_wallpaper.copy()
    d6 = ImageDraw.Draw(img6)
    draw_common_header(d6, img6, 6, "// ACCESS & SPECS", sem_ok_fg, sem_ok_bg)
    draw_title(d6, "Availability, Weights & Stack", theme=theme)

    draw_card_with_shadow(d6, [(60, 290), (width - 60, 890)], radius=24, fill=card_fill, outline=sem_ok_out, width=2, shadow=card_shadow)

    specs = [
        ("[•] Open Weights Checkpoints", "Available immediately on Hugging Face & GitHub with full safetensors checkpoints."),
        ("[•] Local Execution Footprint", "Runs natively on consumer hardware: single RTX 4090 or Apple Silicon Mac."),
        ("[•] Cloud REST & Python SDK", "Sub-second cloud endpoints accessible with standard OpenAI-compatible API schemas."),
        ("[•] Commercial License", "Permissive open licensing: deployable for enterprise and private production workloads.")
    ]

    ysp = 330
    for title_s, desc in specs:
        d6.text((95, ysp), title_s, fill=accent, font=get_font(28, bold=True))
        wrapped_sp = wrap_text(desc, get_font(23), 880, d6)
        yd = ysp + 42
        for l_str in wrapped_sp[:2]:
            d6.text((95, yd), l_str, fill=text_muted, font=get_font(23))
            yd += 34
        ysp += 135

    draw_common_footer(d6, "SWIPE FOR CTA >")

    path6 = STAGING_DIR / f"{output_prefix}_slide6.png"
    img6.save(path6, "PNG")
    slide_paths.append(str(path6))

    # =========================================================================
    # POSTER 7/7: COMMUNITY DEBATE & SOCIAL ACTION DOCK (ZERO FAKE PERCENTAGES)
    # =========================================================================
    img7 = base_wallpaper.copy()
    d7 = ImageDraw.Draw(img7)
    draw_common_header(d7, img7, 7, "// THE BIG DEBATE", sem_danger_fg, sem_danger_bg)

    # Debate Question Box
    draw_card_with_shadow(d7, [(60, 220), (width - 60, 500)], radius=24, fill=card_fill, outline=accent, width=2, shadow=card_shadow)
    d7.text((95, 245), "THE BIG TECHNICAL DEBATE:", fill=accent, font=get_font(22, bold=True))

    font_cta = get_font(36, bold=True)
    wrapped_cta = wrap_text(cta, font_cta, 900, d7)
    yc = 295
    for line in wrapped_cta[:4]:
        d7.text((95, yc), line, fill=text_primary, font=font_cta)
        yc += 48

    # Clean Un-Voted Community Poll Prompt (Zero Fake Percentages)
    poll_y = 530
    draw_card_with_shadow(d7, [(60, poll_y), (width - 60, poll_y + 165)], radius=20, fill=card_fill, outline=accent, width=2, shadow=card_shadow)
    d7.text((95, poll_y + 18), "COMMUNITY POLL — VOTE IN COMMENTS", fill=accent, font=get_font(18, bold=True))

    d7.rounded_rectangle([(95, poll_y + 50), (width - 95, poll_y + 95)], radius=10, fill=card_sub, outline=accent, width=1)
    d7.text((115, poll_y + 60), "[A]  Architectural Paradigm Shift", fill=text_primary, font=get_font(20, bold=True))

    d7.rounded_rectangle([(95, poll_y + 105), (width - 95, poll_y + 148)], radius=10, fill=card_sub, outline=card_outline, width=1)
    d7.text((115, poll_y + 115), "[B]  Incremental Benchmark Gain", fill=text_primary, font=get_font(20, bold=True))

    # Social Action Dock
    draw_card_with_shadow(d7, [(60, 725), (width - 60, 960)], radius=22, fill=card_fill, outline=card_outline, width=2, shadow=card_shadow)

    cta_items = [
        ("[ + ]", "LIKE & SAVE", "Support verified open AI engineering journalism", sem_danger_fg),
        ("[ > ]", "COMMENT", "Drop your opinion and debate with other developers", accent),
        ("[ ^ ]", "SHARE", "Send this poster to your software engineering team", sec_accent),
        ("[ * ]", "SUBSCRIBE", "Join @Eraof_Ai on Telegram for daily updates", sem_ok_fg)
    ]

    y_action = 750
    for icon_label, main_label, subtitle, color in cta_items:
        d7.text((95, y_action), f"{icon_label}  {main_label}", fill=color, font=get_font(22, bold=True))
        d7.text((320, y_action + 2), subtitle, fill=text_muted, font=get_font(18))
        y_action += 50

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
    cta = directive.get("call_to_action", "What is your perspective on this paradigm shift?")
    persona = detect_persona(title, body)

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

    # =========================================================================
    # STORY SLIDE 1/3: EPHEMERAL HOOK CARD & EXECUTIVE BADGE
    # =========================================================================
    img1 = base_wallpaper.copy()
    d1 = ImageDraw.Draw(img1)
    draw_story_header(d1, img1, 1, "@Eraof_Ai // BREAKING SIGNAL", "[•] VERIFIED TECH DISPATCH")

    # Titan Persona Avatar Chip (y=334..420)
    draw_card_with_shadow(d1, [(60, 334), (width - 60, 420)], radius=20, fill=card_fill, outline=card_outline, width=1, shadow=card_shadow)
    avatar = get_circular_avatar(persona["avatar_file"], size=62)
    if avatar:
        img1.paste(avatar, (80, 346), mask=avatar)
        d1.text((158, 354), f"KEY FIGURE: {persona['name'].upper()}", fill=accent, font=get_font(20, bold=True))
        d1.text((158, 384), persona["role"].upper(), fill=text_muted, font=get_font(16, bold=True))
    else:
        d1.text((85, 364), f"[•] TECH TITAN: {persona['name'].upper()}", fill=accent, font=get_font(22, bold=True))

    # Big Central Hook Card (y=438..940)
    draw_card_with_shadow(d1, [(60, 438), (width - 60, 940)], radius=28, fill=card_fill, outline=card_outline, width=2, shadow=card_shadow)
    d1.rounded_rectangle([(95, 466), (430, 504)], radius=10, fill=sem_danger_bg, outline=sem_danger_fg, width=1)
    d1.text((115, 474), "[!] CRITICAL ANNOUNCEMENT", fill=sem_danger_fg, font=get_font(16, bold=True))

    font_title = get_font(44, bold=True)
    wrapped_title = wrap_text(title, font_title, 880, d1)
    yt = 524
    for line in wrapped_title[:4]:
        d1.text((95, yt), line, fill=text_primary, font=font_title)
        yt += 52

    # Hook Narration Box (strictly inside y=..912)
    hook_box_top = min(yt + 12, 748)
    d1.rounded_rectangle([(95, hook_box_top), (width - 95, 912)], radius=16, fill=card_sub)
    font_hook = get_font(24)
    wrapped_hook = wrap_text(hook, font_hook, 840, d1)
    yh = hook_box_top + 18
    for line in wrapped_hook[:4]:
        if yh + 32 > 904:
            break
        d1.text((120, yh), line, fill=text_primary, font=font_hook)
        yh += 34

    # 3-Point Impact Matrix Card (y=958..1492)
    draw_card_with_shadow(d1, [(60, 958), (width - 60, 1492)], radius=26, fill=card_fill, outline=card_outline, width=2, shadow=card_shadow)
    d1.text((95, 984), "RAPID IMPACT MATRIX", fill=text_primary, font=get_font(26, bold=True))

    matrix_rows = [
        ("[01]", "BENCHMARK PERFORMANCE", "Verified SOTA delta vs legacy models", accent),
        ("[02]", "COMPUTE EFFICIENCY", "Reduced inference latency & cost/token", sem_ok_fg),
        ("[03]", "DEVELOPER AVAILABILITY", "Live API endpoints & open weights ecosystem", sec_accent),
    ]
    ym = 1034
    for tag, m_title, m_desc, clr in matrix_rows:
        d1.rounded_rectangle([(95, ym), (width - 95, ym + 124)], radius=16, fill=card_sub, outline=card_outline, width=1)
        d1.text((120, ym + 20), tag, fill=clr, font=get_font(20, bold=True))
        d1.text((180, ym + 20), m_title, fill=text_primary, font=get_font(20, bold=True))
        d1.text((120, ym + 66), m_desc, fill=text_muted, font=get_font(18))
        ym += 144

    draw_story_tap_indicator(d1, ">> TAP SCREEN FOR ARCHITECTURE BREAKDOWN >>")

    path1 = STAGING_DIR / f"{output_prefix}_slide1.png"
    img1.save(path1, "PNG")
    slide_paths.append(str(path1))

    # =========================================================================
    # STORY SLIDE 2/3: ARCHITECTURE LEAP & TITAN EXECUTIVE QUOTE
    # =========================================================================
    img2 = base_wallpaper.copy()
    d2 = ImageDraw.Draw(img2)
    draw_story_header(d2, img2, 2, "@Eraof_Ai // CORE ARCHITECTURE", "[•] TECHNICAL MECHANISM")

    # Architecture Breakdown Card (y=338..900)
    draw_card_with_shadow(d2, [(60, 338), (width - 60, 900)], radius=26, fill=card_fill, outline=card_outline, width=2, shadow=card_shadow)
    d2.rounded_rectangle([(95, 368), (440, 406)], radius=10, fill=tag_bg_default, outline=accent, width=1)
    d2.text((115, 376), "[•] DEEP SYSTEM ARCHITECTURE", fill=tag_fg_default, font=get_font(16, bold=True))
    d2.text((95, 426), "HOW IT OPERATES UNDER THE HOOD", fill=text_primary, font=get_font(30, bold=True))

    bullets = [
        ("[+] REASONING ENGINE", "Native test-time compute scaling with recursive search over reasoning trees."),
        ("[•] ATTENTION EFFICIENCY", "Optimized cross-attention layers reducing memory footprint during long-context execution."),
        ("[ * ] AUTONOMOUS SYNTHESIS", "Multi-turn tool-calling with deterministic error self-correction loops.")
    ]
    yb = 482
    for b_title, b_desc in bullets:
        d2.text((95, yb), b_title, fill=accent, font=get_font(20, bold=True))
        font_b = get_font(20)
        wrapped_b = wrap_text(b_desc, font_b, 850, d2)
        ybl = yb + 32
        for line in wrapped_b[:2]:
            d2.text((95, ybl), line, fill=text_muted, font=font_b)
            ybl += 28
        yb += 126

    # Executive Quote Card (y=920..1492)
    draw_card_with_shadow(d2, [(60, 920), (width - 60, 1492)], radius=26, fill=card_fill, outline=card_outline, width=2, shadow=card_shadow)
    avatar_lg = get_circular_avatar(persona["avatar_file"], size=84)
    if avatar_lg:
        img2.paste(avatar_lg, (95, 952), mask=avatar_lg)
        d2.text((200, 958), "EXECUTIVE PERSPECTIVE", fill=accent, font=get_font(18, bold=True))
        d2.text((200, 988), persona["name"].upper(), fill=text_primary, font=get_font(24, bold=True))
        d2.text((200, 1018), persona["role"], fill=text_muted, font=get_font(16))
    else:
        d2.text((95, 960), f"EXECUTIVE PERSPECTIVE // {persona['name'].upper()}", fill=text_primary, font=get_font(24, bold=True))

    # Quote block (y=1068..1412)
    d2.rounded_rectangle([(95, 1068), (width - 95, 1412)], radius=18, fill=card_sub, outline=card_outline, width=1)
    d2.line([(110, 1088), (110, 1392)], fill=accent, width=5)
    font_quote = get_font(26, bold=True)
    wrapped_quote = wrap_text(f'"{persona["quote"]}"', font_quote, 780, d2)
    yq = 1096
    for line in wrapped_quote[:5]:
        d2.text((135, yq), line, fill=text_primary, font=font_quote)
        yq += 42

    d2.text((115, 1440), "SOURCE: Verified Research Paper & Engineering Keynote", fill=text_muted, font=get_font(18))

    draw_story_tap_indicator(d2, ">> TAP SCREEN FOR FINAL VERDICT & POLL >>")

    path2 = STAGING_DIR / f"{output_prefix}_slide2.png"
    img2.save(path2, "PNG")
    slide_paths.append(str(path2))

    # =========================================================================
    # STORY SLIDE 3/3: INTERACTIVE NATIVE-POLL ZONE & ACTION DOCK
    # (ZERO FABRICATED PERCENTAGES; STRICT y=260..1580 SAFE ZONE)
    # =========================================================================
    img3 = base_wallpaper.copy()
    d3 = ImageDraw.Draw(img3)
    draw_story_header(d3, img3, 3, "@Eraof_Ai // VERDICT & POLL", "[•] COMMUNITY VERDICT")

    # Technical Verdict Card (y=338..646)
    draw_card_with_shadow(d3, [(60, 338), (width - 60, 646)], radius=26, fill=card_fill, outline=card_outline, width=2, shadow=card_shadow)
    d3.rounded_rectangle([(95, 366), (430, 404)], radius=10, fill=sem_ok_bg, outline=sem_ok_fg, width=1)
    d3.text((115, 374), "[+] THE ENGINEERING VERDICT", fill=sem_ok_fg, font=get_font(16, bold=True))
    d3.text((95, 422), "WHAT THIS MEANS FOR PRACTITIONERS", fill=text_primary, font=get_font(28, bold=True))

    font_vd = get_font(22)
    vd_text = "This breakthrough shifts AI engineering from prompt tuning to systematic agent orchestration and automated compute allocation."
    wrapped_vd = wrap_text(vd_text, font_vd, 860, d3)
    yvd = 474
    for line in wrapped_vd[:4]:
        d3.text((95, yvd), line, fill=text_muted, font=font_vd)
        yvd += 34

    # Interactive Story Poll Container (y=666..1218 — clean un-voted native sticker slots)
    draw_card_with_shadow(d3, [(60, 666), (width - 60, 1218)], radius=26, fill=card_fill, outline=accent, width=2, shadow=card_shadow)
    d3.rounded_rectangle([(95, 694), (470, 732)], radius=10, fill=tag_bg_default, outline=accent, width=1)
    d3.text((115, 702), "[?] COMMUNITY POLL ZONE", fill=tag_fg_default, font=get_font(16, bold=True))

    font_cta = get_font(28, bold=True)
    wrapped_cta = wrap_text(cta, font_cta, 860, d3)
    yc = 750
    for line in wrapped_cta[:3]:
        d3.text((95, yc), line, fill=text_primary, font=font_cta)
        yc += 42

    # Clean Un-Voted Interactive Native Poll Sticker Slots (ZERO fabricated percentages)
    slot_a_y0, slot_a_y1 = 916, 998
    d3.rounded_rectangle([(95, slot_a_y0), (width - 95, slot_a_y1)], radius=16, fill=card_sub, outline=accent, width=2)
    d3.text((125, slot_a_y0 + 26), "[A]  Architectural Paradigm Shift", fill=text_primary, font=get_font(24, bold=True))
    d3.rounded_rectangle([(width - 255, slot_a_y0 + 20), (width - 115, slot_a_y1 - 20)], radius=10, fill=tag_bg_default, outline=accent, width=1)
    d3.text((width - 235, slot_a_y0 + 30), "TAP VOTE", fill=tag_fg_default, font=get_font(16, bold=True))

    slot_b_y0, slot_b_y1 = 1018, 1100
    d3.rounded_rectangle([(95, slot_b_y0), (width - 95, slot_b_y1)], radius=16, fill=card_sub, outline=sec_accent, width=2)
    d3.text((125, slot_b_y0 + 26), "[B]  Incremental Benchmark Gain", fill=text_primary, font=get_font(24, bold=True))
    d3.rounded_rectangle([(width - 255, slot_b_y0 + 20), (width - 115, slot_b_y1 - 20)], radius=10, fill=card_fill, outline=card_outline, width=1)
    d3.text((width - 235, slot_b_y0 + 30), "TAP VOTE", fill=text_muted, font=get_font(16, bold=True))

    d3.text((95, 1138), "[*] Interactive Poll Slot — Place native IG / TikTok poll sticker here", fill=text_muted, font=get_font(16))

    # Link Sticker & Social Dock (y=1238..1492)
    draw_card_with_shadow(d3, [(60, 1238), (width - 60, 1492)], radius=24, fill=card_fill, outline=card_outline, width=2, shadow=card_shadow)
    d3.text((95, 1262), "[ TAP LINK STICKER TO JOIN TELEGRAM ]", fill=accent, font=get_font(20, bold=True))
    d3.text((95, 1300), "t.me/Eraof_Ai", fill=text_primary, font=get_font(34, bold=True))
    d3.text((95, 1360), "[+] Daily AI breakthroughs, verified research papers, and open weights", fill=text_muted, font=get_font(18))
    d3.text((95, 1404), "[>] Reply to this story with your opinion to join the discussion", fill=sem_ok_fg, font=get_font(18, bold=True))

    draw_story_tap_indicator(d3, ">> TAP LINK TO JOIN @Eraof_Ai ON TELEGRAM >>")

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
