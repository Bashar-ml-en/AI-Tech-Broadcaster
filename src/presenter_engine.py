"""
Faceless Brand Anchor Presenter for AI Tech Broadcaster.

Replaces the former photoreal CEO presenter. POLICY: no human likeness is ever
rendered. The on-stage "presenter" is an abstract, audio-reactive brand anchor
(a pulsing orb with waveform rings in the lab's accent colour) that can still
"point" at HUD elements via the optical beacon, so the existing scene layouts
in video_synthesizer keep working.

`FullBodyKeynotePresenter` is kept as an alias of `BrandAnchorPresenter` for
backward compatibility with existing imports.
"""

import math
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from PIL import Image, ImageDraw, ImageFilter

ROOT_DIR = Path(__file__).resolve().parent.parent
FULLBODY_DIR = ROOT_DIR / "storage" / "assets" / "personas" / "fullbody"  # legacy path; intentionally unused


class BrandAnchorPresenter:
    def __init__(self, persona: Dict[str, Any], width: int = 544, height: int = 960):
        self.persona = persona
        self.w = width
        self.h = height
        self.accent_color = tuple(persona.get("accent_color", (99, 102, 241)))
        self.secondary_color = tuple(persona.get("secondary_color", (14, 165, 233)))
        self.glow_color = tuple(persona.get("glow_color", self.secondary_color))

    # ------------------------------------------------------------------
    # Stage plate
    # ------------------------------------------------------------------
    def get_stage_plate(self, pose: str, t: float, amp: float) -> Tuple[Image.Image, Tuple[int, int]]:
        """Lab stage backdrop with the brand anchor; returns (frame, pointer_xy)."""
        from src.persona_manager import get_persona_stage_background

        base = get_persona_stage_background(self.persona, target_size=(self.w, self.h)).convert("RGBA")
        pointing = pose.upper() in ("POINT", "POINT_ARCHITECTURE", "POINT_BENCHMARKS")
        cx = int(self.w * (0.22 if pointing else 0.5))
        cy = int(self.h * (0.30 if pointing else 0.36))
        pointer = self.draw_presenter(base, cx, cy, pose, t, amp)
        if pointing:
            pointer = (int(self.w * 0.904), int(self.h * 0.2875))  # stable HUD anchor point
        return base.convert("RGB"), pointer

    # ------------------------------------------------------------------
    # Anchor drawing
    # ------------------------------------------------------------------
    def draw_stage_shadow(self, draw: ImageDraw.ImageDraw, center_x: int, floor_y: int,
                          radius_x: int = 110, radius_y: int = 22, opacity: int = 160):
        draw.ellipse([(center_x - radius_x, floor_y - radius_y), (center_x + radius_x, floor_y + radius_y)],
                     fill=(6, 10, 18, opacity))

    def draw_presenter(
        self,
        base_canvas: Image.Image,
        center_x: int,
        base_y: int,
        pose: str,
        t: float,
        amp: float,
        target_xy: Optional[Tuple[int, int]] = None,
        scale: float = 1.0,
    ) -> Tuple[int, int]:
        """Draw the audio-reactive orb anchor centred at (center_x, base_y). Returns pointer xy."""
        amp = max(0.0, min(float(amp), 1.0))
        r = int((min(self.w, self.h) * 0.12) * scale * (1.0 + 0.18 * amp))

        glow = Image.new("RGBA", base_canvas.size, (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        for i, alpha in enumerate((60, 40, 22)):
            rr = int(r * (1.5 + 0.45 * i))
            gd.ellipse([(center_x - rr, base_y - rr), (center_x + rr, base_y + rr)], fill=(*self.glow_color, alpha))
        glow = glow.filter(ImageFilter.GaussianBlur(radius=max(4, r // 3)))
        base_canvas.alpha_composite(glow) if base_canvas.mode == "RGBA" else base_canvas.paste(glow, (0, 0), glow)

        d = ImageDraw.Draw(base_canvas, "RGBA")
        d.ellipse([(center_x - r, base_y - r), (center_x + r, base_y + r)], fill=(*self.accent_color, 235))
        inner = int(r * 0.62)
        d.ellipse([(center_x - inner, base_y - inner), (center_x + inner, base_y + inner)],
                  fill=(255, 255, 255, 40))

        # Waveform rings driven by speech amplitude
        for k in range(3):
            phase = (t * 1.6 + k / 3.0) % 1.0
            rr = int(r * (1.15 + 1.1 * phase))
            alpha = int(170 * (1.0 - phase) * (0.35 + amp))
            d.ellipse([(center_x - rr, base_y - rr), (center_x + rr, base_y + rr)],
                      outline=(*self.secondary_color, max(0, min(alpha, 255))), width=2)

        # Equalizer bars across the orb
        bars = 7
        bw = max(2, r // 14)
        gap = bw * 2
        for i in range(bars):
            h = int(r * 0.42 * (0.2 + 0.8 * amp * abs(math.sin(t * 9.0 + i * 0.9))))
            x = center_x - (bars * gap) // 2 + i * gap + bw // 2
            d.rounded_rectangle([(x, base_y - h), (x + bw, base_y + h)], radius=bw // 2, fill=(255, 255, 255, 220))

        if target_xy is not None:
            tx, ty = target_xy
            ang = math.atan2(ty - base_y, tx - center_x)
            return (int(center_x + r * math.cos(ang)), int(base_y + r * math.sin(ang)))
        return (center_x + r, base_y)

    def draw_interactive_optical_beacon(self, base_canvas: Image.Image, finger_xy: Tuple[int, int],
                                        target_xy: Tuple[int, int], t: float):
        """Glowing beam from the anchor to an on-screen HUD element."""
        draw = ImageDraw.Draw(base_canvas, "RGBA")
        fx, fy = finger_xy
        tx, ty = target_xy
        if math.hypot(tx - fx, ty - fy) < 5:
            return
        draw.line([(fx, fy), (tx, ty)], fill=(*self.accent_color, 120), width=2)
        prog = (t * 2.2) % 1.0
        px, py = int(fx + (tx - fx) * prog), int(fy + (ty - fy) * prog)
        draw.ellipse([(px - 4, py - 4), (px + 4, py + 4)], fill=(255, 255, 255, 220))
        impact = 10 + int(4 * math.sin(t * 8.0))
        draw.ellipse([(tx - impact, ty - impact), (tx + impact, ty + impact)],
                     outline=(*self.accent_color, 200), width=2)


FullBodyKeynotePresenter = BrandAnchorPresenter
