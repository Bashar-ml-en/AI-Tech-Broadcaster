"""
Brand kit for the new accounts: one name, one handle, per-platform bios within each
platform's limit, and profile images / banners at each platform's size.

Everything is derived from three settings so the accounts stay consistent:
  BRAND_NAME    (default "Era of AI")
  BRAND_HANDLE  (default "@Eraof_Ai"; also printed on every carousel slide)
  PUBLIC_SITE_URL (default the Vercel site); the bio link is <site>/links

Bios make no claims about audience size and say plainly that AI tools are used.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, Tuple

ROOT = Path(__file__).resolve().parent.parent
LOGO = ROOT / "storage" / "era_of_ai_logo.jpg"
OUT_DIR = ROOT / "storage" / "brand_kit"

# Character limits the bios must respect (platform UI limits).
LIMITS: Dict[str, Dict[str, int]] = {
    "telegram": {"title": 64, "description": 255},
    "instagram": {"name_field": 64, "bio": 150},
    "threads": {"bio": 150},
    "facebook": {"page_name": 75, "about": 255},
    "tiktok": {"bio": 80},
    "youtube": {"name": 100, "description": 1000},
    "x": {"name": 50, "bio": 160},
}

# name -> (width, height). Avatars are square; banners keep text inside the safe centre.
IMAGE_SIZES: Dict[str, Tuple[int, int]] = {
    "avatar_1080": (1080, 1080),
    "avatar_400": (400, 400),
    "youtube_banner": (2560, 1440),
    "x_header": (1500, 500),
    "facebook_cover": (1640, 624),
}

BG = (12, 14, 20)
ACCENT = (94, 234, 212)
INK = (236, 238, 242)
MUTED = (150, 156, 168)


def brand_name() -> str:
    return os.getenv("BRAND_NAME", "Era of AI").strip() or "Era of AI"


def brand_handle() -> str:
    h = os.getenv("BRAND_HANDLE", "@Eraof_Ai").strip() or "@Eraof_Ai"
    return h if h.startswith("@") else f"@{h}"


def site_url() -> str:
    return (os.getenv("PUBLIC_SITE_URL", "https://ai-tech-broadcaster.vercel.app").strip().rstrip("/")
            or "https://ai-tech-broadcaster.vercel.app")


def links_url() -> str:
    return f"{site_url()}/links"


def profiles() -> Dict[str, Dict[str, str]]:
    name, link = brand_name(), links_url()
    short_link = link.replace("https://", "")
    return {
        "telegram": {
            "title": f"{name} | AI updates for builders",
            "description": (f"Daily AI updates from official lab and company sources, explained for developers "
                            f"and builders. Reels, carousels and a daily brief, each with its source link. "
                            f"Made with AI tools.\n{short_link}"),
            "pinned_message": (f"Welcome to {name}.\n\nEvery day: the AI releases that matter to people who build, "
                               f"taken from official sources and explained in under a minute.\n\n"
                               f"• Reels: what shipped and why it matters\n• Carousels: how it works\n"
                               f"• Daily brief: the day in five frames\n\nEvery post links to its source. "
                               f"Weekly email + all channels: {link}"),
        },
        "instagram": {
            "name_field": f"{name} | AI updates",
            "bio": "AI updates for builders, from official sources only.\nDaily reels + how-it-works carousels.\n"
                   "Made with AI tools. Newsletter 👇",
            "link_text": short_link,
            "category": "Science, Technology & Engineering",
        },
        "threads": {
            "bio": "AI updates for builders, from official sources only. What shipped, how it works, "
                   "why it matters. Made with AI tools.",
            "link": link,
        },
        "facebook": {
            "page_name": name,
            "about": (f"{name} explains new AI releases for developers and builders, using official lab and "
                      f"company sources only. Daily reels and carousels, each with its source. Made with AI tools."),
            "category": "Science, Technology & Engineering",
        },
        "tiktok": {"bio": "AI updates for builders. Official sources only 👇", "category": "Science & Education"},
        "youtube": {
            "name": name,
            "description": (f"{name}: short, sourced explanations of new AI releases for developers and builders.\n\n"
                            f"Every Short covers one update from an official lab or company source and links to it "
                            f"in the description. Scripts and visuals are made with AI tools; every number comes "
                            f"from the linked source.\n\nWeekly email and all channels: {link}"),
        },
        "x": {"name": name, "bio": f"AI updates for builders, from official sources only. Made with AI tools. {short_link}"},
    }


def limit_problems(p: Dict[str, Dict[str, str]]) -> Dict[str, int]:
    """{platform.field: length} for every field over its limit (empty = all fine)."""
    out = {}
    for platform, fields in LIMITS.items():
        for field, limit in fields.items():
            n = len(p.get(platform, {}).get(field, ""))
            if n > limit:
                out[f"{platform}.{field}"] = n
    return out


def _font(size: int, bold: bool = True):
    from src.carousel_generator import get_font
    return get_font(size, bold=bold)


def render_image(kind: str, size: Tuple[int, int], logo_path: Path = LOGO):
    from PIL import Image, ImageDraw, ImageOps
    w, h = size
    logo = Image.open(logo_path).convert("RGB") if logo_path.exists() else None
    bg = logo.getpixel((2, 2)) if logo is not None else BG  # blend the logo's square into the background
    canvas = Image.new("RGB", (w, h), bg)
    if kind.startswith("avatar"):
        if logo is None:
            d = ImageDraw.Draw(canvas)
            d.ellipse((w * .1, h * .1, w * .9, h * .9), outline=ACCENT, width=max(4, w // 60))
            return canvas
        # Circle crops cut the corners: keep the logo inside the inscribed circle.
        inner = int(w * 0.78)
        canvas.paste(ImageOps.fit(logo, (inner, inner)), ((w - inner) // 2, (h - inner) // 2))
        return canvas
    d = ImageDraw.Draw(canvas)
    # Banners: content inside the safe centre (YouTube shows ~1546x423 on every device).
    safe_h = min(h, 423 if kind == "youtube_banner" else int(h * 0.7))
    top = (h - safe_h) // 2
    logo_side = int(safe_h * 0.8)
    text_left = w // 2 - int(safe_h * 1.3)
    if logo is not None:
        lx = text_left - logo_side - safe_h // 6
        canvas.paste(ImageOps.fit(logo, (logo_side, logo_side)), (max(10, lx), top + (safe_h - logo_side) // 2))
    title_f, sub_f = _font(int(safe_h * 0.26)), _font(int(safe_h * 0.11), bold=False)
    d.text((text_left, top + int(safe_h * 0.16)), brand_name(), fill=INK, font=title_f)
    d.text((text_left, top + int(safe_h * 0.50)), "AI updates for builders. Official sources only.", fill=MUTED, font=sub_f)
    d.text((text_left, top + int(safe_h * 0.70)), brand_handle(), fill=ACCENT, font=sub_f)
    return canvas


def build(out_dir: Path = OUT_DIR, logo_path: Path = LOGO) -> Dict[str, str]:
    """Write every image plus profiles.md (copy-paste sheet). Returns {name: path}."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: Dict[str, str] = {}
    for kind, size in IMAGE_SIZES.items():
        path = out_dir / f"{kind}.png"
        render_image(kind, size, logo_path).save(path, "PNG")
        written[kind] = str(path)
    p = profiles()
    lines = [f"# {brand_name()} brand kit", "", f"Handle everywhere: **{brand_handle()}**  ",
             f"Bio link everywhere: {links_url()}", ""]
    for platform, fields in p.items():
        lines.append(f"## {platform.capitalize()}")
        for field, value in fields.items():
            limit = LIMITS.get(platform, {}).get(field)
            lines += [f"**{field}** ({len(value)}{'/' + str(limit) if limit else ''} chars)", "", "```", value, "```", ""]
    md = out_dir / "profiles.md"
    md.write_text("\n".join(lines), encoding="utf-8")
    written["profiles"] = str(md)
    return written
