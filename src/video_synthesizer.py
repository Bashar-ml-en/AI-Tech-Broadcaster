"""
Faceless 9:16 Full HD (1080x1920 @ 30fps) news reel engine.

Renders short-form AI news clips (Reels, TikTok, Shorts) narrated by the
original "Era of AI Desk" voice over an abstract, audio-reactive brand anchor,
with HUD cards and kinetic subtitles built only from the grounded script.
POLICY: never depicts, animates, voices or quotes a real person.
"""

import os
import re
import sys
import json
import math
import time
import asyncio
import subprocess
from pathlib import Path
from typing import Dict, Any, Optional, List, Tuple
from urllib.parse import quote
import httpx
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageEnhance
import imageio_ffmpeg
import edge_tts

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.persona_manager import (
    detect_persona,
    get_persona_portrait,
    get_circular_avatar,
    PORTRAITS_DIR,
)
from src.google_veo_client import generate_veo_broll
from src.style_rotator import STYLE_THEMES, get_style_theme

STAGING_DIR = ROOT_DIR / "storage" / "staging"
STAGING_DIR.mkdir(parents=True, exist_ok=True)
ASSETS_DIR = ROOT_DIR / "storage" / "assets"


def get_font(size: int, bold: bool = False):
    font_names = [
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "segoeuib.ttf" if bold else "segoeui.ttf",
        "arialbd.ttf" if bold else "arial.ttf",
        "calibrib.ttf" if bold else "calibri.ttf",
        # Linux server (apt: fonts-liberation): Arial metrics, so text fits the same boxes.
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


def wrap_text(text: str, font: ImageFont.ImageFont, max_width: int, draw: ImageDraw.ImageDraw) -> List[str]:
    words = text.split()
    lines = []
    curr = []
    for w in words:
        curr.append(w)
        test = " ".join(curr)
        bbox = draw.textbbox((0, 0), test, font=font)
        if (bbox[2] - bbox[0]) > max_width and len(curr) > 1:
            curr.pop()
            lines.append(" ".join(curr))
            curr = [w]
    if curr:
        lines.append(" ".join(curr))
    return lines


def get_circular_logo(size: int = 36) -> Optional[Image.Image]:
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


def draw_card_with_shadow(
    draw: ImageDraw.ImageDraw,
    bbox: tuple,
    radius: int = 16,
    fill: tuple = (15, 23, 42),
    outline: tuple = (51, 65, 85),
    width: int = 2
):
    """Draw a sleek executive dark-glass or light card with subtle drop-shadow."""
    if len(bbox) == 2 and isinstance(bbox[0], (tuple, list)):
        x0, y0 = bbox[0]
        x1, y1 = bbox[1]
    else:
        x0, y0, x1, y1 = bbox
    draw.rounded_rectangle([(x0 + 3, y0 + 4), (x1 + 3, y1 + 4)], radius=radius, fill=(5, 10, 22))
    draw.rounded_rectangle([(x0, y0), (x1, y1)], radius=radius, fill=fill, outline=outline, width=width)


def _clean_legacy_boilerplate(text: str) -> str:
    """Remove any legacy hardcoded template phrases from older database rows."""
    if not text:
        return ""
    cleaned = text
    patterns = [
        r"Stop writing single-pass prompts\.?\s*",
        r"\s*Shuts Down Legacy Benchmarks\.?",
        r"^(⚡\s*24H Signal:|Architecture Deep Dive:)\s*",
        r"just changed the game\.?",
        r"Native test-time compute lets the model reason through complex bugs in real time\.?",
        r"Developers can now run autonomous coding loops that verify their own code before execution\.?",
    ]
    for pat in patterns:
        cleaned = re.sub(pat, " ", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip(" .,;-")


def build_newsroom_script(directive: Dict[str, Any], persona: Dict[str, Any]) -> str:
    """
    Turn a broadcast directive into third-person news-desk narration.
    POLICY: never speaks as a real person and never adds claims that are not in
    the directive (which is itself grounded in the source by the scriptwriter).
    """
    company = persona.get("lab", "the lab")
    raw_title = (directive.get("title") or directive.get("headline") or "").strip()
    clean_title = _clean_legacy_boilerplate(raw_title) or f"New {company} update"
    hook = _clean_legacy_boilerplate(directive.get("hook_narration") or "")
    body = _clean_legacy_boilerplate(directive.get("body_narration") or "")
    cta = _clean_legacy_boilerplate(directive.get("call_to_action") or "") or "Follow Era of AI for daily AI updates."

    if not hook or hook.lower() == clean_title.lower():
        hook = f"{company} just announced {clean_title}."

    directive["title"] = clean_title
    directive["headline"] = clean_title
    directive["hook_narration"] = hook
    directive["body_narration"] = body
    directive["call_to_action"] = cta

    parts = [hook]
    if body:
        parts.append(body)
    parts.append(cta)
    return " ".join(p.strip() for p in parts if p and p.strip())


# Backward-compatible alias (old name); now produces newsroom narration only.
build_ceo_first_person_script = build_newsroom_script


def _split_text_for_tts(text: str, max_chars: int = 175) -> List[str]:
    """Split text into natural sentence/phrase chunks under `max_chars`."""
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    chunks: List[str] = []
    for sent in sentences:
        if not sent:
            continue
        if len(sent) <= max_chars:
            chunks.append(sent)
        else:
            words = sent.split()
            curr: List[str] = []
            for w in words:
                curr.append(w)
                if len(" ".join(curr)) > max_chars and len(curr) > 1:
                    curr.pop()
                    chunks.append(" ".join(curr))
                    curr = [w]
            if curr:
                chunks.append(" ".join(curr))
    return chunks


def _probe_duration(audio_path: Path) -> Optional[float]:
    """Audio length in seconds from ffmpeg's header read, or None (no 12 s default)."""
    try:
        result = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-i", str(audio_path)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=20)
        m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", result.stderr)
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return None


def _audio_bytes(data) -> bytes:
    """Gemini TTS returns audio as raw bytes or as base64 text, depending on the SDK version."""
    if isinstance(data, (bytes, bytearray)):
        return bytes(data)
    import base64
    return base64.b64decode(str(data))


def _pcm_rate(mime: str) -> str:
    import re as _re
    m = _re.search(r"rate=(\d+)", mime or "")
    return m.group(1) if m else "24000"


def _scale_word_timings(words: List[Dict[str, Any]], raw_seconds: Optional[float],
                        final_seconds: Optional[float], expected: float) -> List[Dict[str, Any]]:
    """Map Edge-TTS word times onto the final audio. The DSP is a uniform time stretch, so
    one factor applies: the measured duration ratio, unless it disagrees with the factor the
    filter chain implies (then the implied factor wins)."""
    factor = expected
    if raw_seconds and final_seconds and raw_seconds > 0:
        measured = final_seconds / raw_seconds
        if expected <= 0 or abs(measured - expected) / expected <= 0.05:
            factor = measured
    return [{"text": w["text"], "startMs": int(round(w["startMs"] * factor)),
             "endMs": int(round(w["endMs"] * factor))} for w in words if str(w.get("text", "")).strip()]


async def synthesize_audio(
    narration_text: str,
    output_path: Path,
    voice: str = "en-IN-PrabhatNeural",
    persona: Optional[Dict[str, Any]] = None,
    word_timings: Optional[List[Dict[str, Any]]] = None,
):
    """
    Synthesize brand-narrator voiceover with a 3-tier vocal persona engine:
    Tier 1: Gemini 3.8 Flash TTS (`gemini-3.8-flash-tts` Voice Design) when GEMINI_API_KEY is set
    Tier 2: Microsoft Edge-TTS Neural Voice (`en-IN-PrabhatNeural`, `en-GB-RyanNeural`, `en-US-RogerNeural`, etc.)
    Tier 3: Multi-Accent Google Neural Speech (`en-IN`, `en-GB`, `en-US`, `en-ZA`, `en-SG`)
            + FFmpeg Executive Vocal Formant, Pitch & Broadcast EQ Sculpting (Zero Robotic Fallback)

    word_timings: pass an empty list to receive per-word times when the Edge-TTS tier
    speaks: [{"text", "startMs", "endMs"}] on the FINAL audio's clock (the pitch/tempo
    DSP stretch is applied). Left empty for tiers without word timings (Gemini, Google).
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    vp = (persona or {}).get("voice_profile", {})
    edge_voice = vp.get("edge_voice") or voice
    accent_tld = vp.get("accent_tld") or "en-US"
    pitch_factor = float(vp.get("pitch_factor", 0.96))
    tempo = float(vp.get("tempo", 1.04))
    eq_filter = vp.get(
        "eq_filter",
        "equalizer=f=220:width_type=o:width=1.5:g=3.5,equalizer=f=3200:width_type=o:width=1.2:g=2.5",
    )

    # Tier 1: Gemini 3.8 Flash TTS with narrator voice design (if GEMINI_API_KEY configured)
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if gemini_key and "YOUR_" not in gemini_key:
        try:
            from google import genai
            client = genai.Client(api_key=gemini_key)
            if hasattr(client, "interactions"):
                voice_desc = vp.get("gemini_voice_design", "Clear, energetic original news-desk narrator voice.")
                interaction = client.interactions.create(
                    model="gemini-3.8-flash-tts",
                    input=f"[Voice Design: {voice_desc}] {narration_text}",
                )
                if hasattr(interaction, "output_audio") and interaction.output_audio:
                    raw_wav = output_path.with_suffix(".wav")
                    audio = interaction.output_audio
                    raw_wav.write_bytes(_audio_bytes(audio.data))
                    mime = str(getattr(audio, "mime_type", "") or "").lower()
                    # Raw PCM (audio/L16 or audio/pcm) has no header, so ffmpeg must be told its format.
                    in_fmt = (["-f", "s16le", "-ar", _pcm_rate(mime), "-ac", "1"]
                              if ("l16" in mime or "pcm" in mime) else [])
                    subprocess.run(
                        [ffmpeg_exe, "-y", *in_fmt, "-i", str(raw_wav), "-c:a", "libmp3lame", "-b:a", "192k", str(output_path)],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        check=False,
                    )
                    if raw_wav.exists():
                        raw_wav.unlink()
                    if output_path.exists() and output_path.stat().st_size > 2000:
                        return
        except Exception as gem_err:
            print(f"[NarratorVoice] Gemini 3.8 TTS fallback: {gem_err}")

    # (Voice cloning tier removed by policy: the brand never clones real voices.)

    # Tier 3: Edge-TTS Neural Voiceover
    raw_tts_path = output_path.with_name(f"raw_tts_{output_path.stem}.mp3")
    raw_words: List[Dict[str, Any]] = []
    try:
        if word_timings is None:
            communicate = edge_tts.Communicate(narration_text, edge_voice, rate="+4%")
            await communicate.save(str(raw_tts_path))
        else:
            communicate = edge_tts.Communicate(narration_text, edge_voice, rate="+4%", boundary="WordBoundary")
            with open(raw_tts_path, "wb") as raw_fh:
                async for chunk in communicate.stream():
                    if chunk.get("type") == "audio":
                        raw_fh.write(chunk["data"])
                    elif chunk.get("type") == "WordBoundary":
                        start = chunk["offset"] / 10_000.0  # 100 ns ticks -> ms
                        raw_words.append({"text": chunk.get("text", ""), "startMs": start,
                                          "endMs": start + chunk.get("duration", 0) / 10_000.0})
    except Exception as edge_err:
        raw_words = []
        print(f"[NarratorVoice] Edge-TTS unavailable ({edge_err}); engaging Multi-Accent Neural TTS + Formant DSP...")

    # Tier 3: Multi-Accent Google Neural Speech + FFmpeg Executive Vocal Formant/Pitch/EQ Sculpting
    if not raw_tts_path.exists() or raw_tts_path.stat().st_size < 1500:
        raw_words = []  # Google tier: no word timings
        try:
            chunks = _split_text_for_tts(narration_text, max_chars=175)
            audio_segments: List[bytes] = []
            headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
            with httpx.Client(timeout=15.0, follow_redirects=True) as client:
                for chunk in chunks:
                    q = quote(chunk)
                    url = f"https://translate.googleapis.com/translate_tts?ie=UTF-8&client=tw-ob&tl={accent_tld}&q={q}"
                    resp = client.get(url, headers=headers)
                    if resp.status_code == 200 and len(resp.content) > 500:
                        audio_segments.append(resp.content)
            if audio_segments:
                raw_tts_path.write_bytes(b"".join(audio_segments))
        except Exception as gtts_err:
            print(f"[NarratorVoice] Multi-accent neural TTS error: {gtts_err}")

    # Apply Executive Vocal Formant, Pitch & Keynote Studio EQ DSP via FFmpeg
    if raw_tts_path.exists() and raw_tts_path.stat().st_size > 1000:
        try:
            # Compensate tempo when shifting sample-rate pitch so speech speed matches the narrator's cadence
            effective_tempo = max(0.85, min(1.30, tempo / pitch_factor))
            raw_seconds = _probe_duration(raw_tts_path) if raw_words else None
            af_chain = (
                f"asetrate=24000*{pitch_factor:.3f},"
                f"aresample=44100,"
                f"atempo={effective_tempo:.3f},"
                f"{eq_filter},"
                f"acompressor=threshold=-16dB:ratio=2.4:attack=8:release=90"
            )
            subprocess.run(
                [
                    ffmpeg_exe,
                    "-y",
                    "-i", str(raw_tts_path),
                    "-af", af_chain,
                    "-c:a", "libmp3lame",
                    "-ar", "44100",
                    "-ac", "2",
                    "-b:a", "192k",
                    str(output_path),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=30,
                check=False,
            )
            stretched = True
            if not output_path.exists() or output_path.stat().st_size < 1000:
                raw_tts_path.replace(output_path)
                stretched = False
            elif raw_tts_path.exists():
                raw_tts_path.unlink()
            if output_path.exists() and output_path.stat().st_size > 1000:
                if raw_words and word_timings is not None:
                    expected = 1.0 / (pitch_factor * effective_tempo) if stretched else 1.0
                    word_timings.extend(_scale_word_timings(raw_words, raw_seconds,
                                                            _probe_duration(output_path), expected))
                return
        except Exception as dsp_err:
            print(f"[NarratorVoice] Vocal DSP warning: {dsp_err}")
            if raw_tts_path.exists():
                raw_tts_path.replace(output_path)
                if raw_words and word_timings is not None:
                    word_timings.extend(_scale_word_timings(raw_words, None, None, 1.0))
                return

    # Final Emergency Fallback: Synthesized Harmonic Audio Bed
    word_count = max(20, len(narration_text.split()))
    est_duration = max(10.0, min(25.0, word_count / 3.0))
    subprocess.run(
        [
            ffmpeg_exe,
            "-y",
            "-f", "lavfi",
            "-i", f"sine=frequency=220:sample_rate=44100:duration={est_duration:.1f}",
            "-af", "volume=0.08",
            "-c:a", "aac",
            "-b:a", "128k",
            str(output_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=20,
        check=False,
    )


def get_audio_duration(audio_path: Path) -> float:
    """Use FFmpeg to get exact audio duration in seconds."""
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [ffmpeg_exe, "-i", str(audio_path)]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for line in result.stderr.splitlines():
        if "Duration:" in line:
            try:
                parts = line.split("Duration:")[1].split(",")[0].strip().split(":")
                return float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])
            except Exception:
                pass
    return 12.0


def extract_audio_envelope(audio_path: Path, total_frames: int, fps: int = 30) -> np.ndarray:
    """
    Decode audio track into mono 8kHz PCM samples and compute per-frame RMS vocal energy
    normalized to [0.0, 1.0] for frame-accurate 30fps lip/jaw articulation and voice aura pulsing.
    """
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    try:
        cmd = [
            ffmpeg_exe,
            "-i", str(audio_path),
            "-f", "s16le",
            "-ac", "1",
            "-ar", "8000",
            "-v", "quiet",
            "-",
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        pcm = np.frombuffer(res.stdout, dtype=np.int16).astype(np.float32)
        if pcm.size < 100:
            raise ValueError("Empty PCM stream")

        samples_per_frame = max(1, len(pcm) // max(1, total_frames))
        env = np.zeros(total_frames, dtype=np.float32)
        for i in range(total_frames):
            start = i * samples_per_frame
            end = min(len(pcm), start + samples_per_frame)
            if end > start:
                env[i] = float(np.sqrt(np.mean(np.square(pcm[start:end]))))

        p95 = float(np.percentile(env, 95)) if env.size > 0 else 1.0
        if p95 > 1.0:
            env = np.clip(env / p95, 0.0, 1.0)
        # Apply noise gate so silent pauses close the mouth cleanly
        env = np.where(env < 0.12, 0.0, (env - 0.12) / 0.88)
        # Smooth with a 3-tap kernel for natural jaw inertia
        if total_frames >= 3:
            env = np.convolve(env, np.array([0.25, 0.50, 0.25], dtype=np.float32), mode="same")
        return env
    except Exception:
        t = np.linspace(0, total_frames / fps, total_frames)
        return np.clip(0.5 + 0.45 * np.sin(t * 14.0) * np.cos(t * 3.5), 0.0, 1.0).astype(np.float32)


def draw_kinetic_subtitles(
    draw: ImageDraw.ImageDraw,
    words: List[str],
    progress: float,
    width: int,
    y_pos: int,
    accent_color: Tuple[int, int, int],
    font_sub: ImageFont.ImageFont,
    bg_color: Tuple[int, int, int] = (8, 12, 24),
    active_text_color: Tuple[int, int, int] = (255, 255, 255),
    margin: int = 22,
):
    """
    Render viral TikTok/Reels word-by-word highlighted kinetic subtitles (max 2 lines).
    Displays a 6-word window centered on the currently spoken word, highlighting the active word.
    """
    if not words:
        return
    total_w = len(words)
    curr_idx = min(total_w - 1, max(0, int(progress * total_w)))
    chunk_size = 6
    chunk_start = (curr_idx // chunk_size) * chunk_size
    chunk_words = words[chunk_start: chunk_start + chunk_size]
    active_in_chunk = curr_idx - chunk_start

    # Lay out words across 1 or 2 centered lines
    line1 = chunk_words[:3]
    line2 = chunk_words[3:]

    # Subtitle backdrop pill
    draw.rounded_rectangle(
        [(margin, y_pos - 8), (width - margin, y_pos + (68 if line2 else 38))],
        radius=14,
        fill=bg_color,
        outline=accent_color,
        width=1,
    )

    for line_idx, line_words in enumerate([line1, line2]):
        if not line_words:
            continue
        ly = y_pos + line_idx * 30
        # Measure total line width
        word_widths = []
        space_w = 8
        for w_str in line_words:
            bb = draw.textbbox((0, 0), w_str.upper(), font=font_sub)
            word_widths.append(bb[2] - bb[0])
        total_line_w = sum(word_widths) + space_w * max(0, len(line_words) - 1)
        curr_x = (width - total_line_w) // 2

        for w_i, w_str in enumerate(line_words):
            global_in_chunk = line_idx * 3 + w_i
            w_up = w_str.upper()
            ww = word_widths[w_i]
            if global_in_chunk == active_in_chunk:
                draw.rounded_rectangle(
                    [(curr_x - 5, ly - 2), (curr_x + ww + 5, ly + 24)],
                    radius=6,
                    fill=accent_color,
                )
                draw.text((curr_x, ly), w_up, fill=active_text_color, font=font_sub)
            elif global_in_chunk < active_in_chunk:
                draw.text((curr_x, ly), w_up, fill=(226, 232, 240), font=font_sub)
            else:
                draw.text((curr_x, ly), w_up, fill=(148, 163, 184), font=font_sub)
            curr_x += ww + space_w


def _build_stage_tint_overlay(
    width: int,
    height: int,
    theme: Dict[str, Any],
) -> Tuple[Image.Image, Image.Image]:
    """
    Precompute a stabilized atmospheric stage backdrop tint layer + soft radial mask.
    Tints the outer stage atmosphere with `STYLE_THEMES[style]` while keeping the center
    brand-anchor presenter crisp and natural with ZERO frame shaking.
    """
    top_rgb = np.array(theme["bg_gradient_top"], dtype=np.float32)
    tint_rgb = np.array(theme["stage_tint_rgb"], dtype=np.float32)
    y_ratio = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None, None]
    grad = top_rgb * (1.0 - y_ratio) + tint_rgb * y_ratio
    tint_arr = np.broadcast_to(grad, (height, width, 3)).astype(np.uint8).copy()
    tint_layer = Image.fromarray(tint_arr, mode="RGB")

    # Gentle radial attenuation over presenter center so skin tones stay authentic
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    dx = (xx - width * 0.5) / max(1.0, width * 0.42)
    dy = (yy - height * 0.48) / max(1.0, height * 0.36)
    radial = np.clip(np.sqrt(dx * dx + dy * dy), 0.0, 1.0)
    base_alpha = float(theme.get("stage_tint_alpha", 0.10))
    alpha_grid = base_alpha * (0.30 + 0.70 * radial)
    tint_mask = Image.fromarray(np.clip(alpha_grid * 255.0, 0, 255).astype(np.uint8), mode="L")
    return tint_layer, tint_mask


def _draw_themed_hud_card(
    draw: ImageDraw.ImageDraw,
    bbox: List[Tuple[int, int]],
    theme: Dict[str, Any],
    radius: int = 12,
    width: int = 2,
    outline_override: Optional[Tuple[int, int, int]] = None,
):
    """Draw a stabilized video HUD card styled according to `theme['hud_accent_style']`."""
    (x0, y0), (x1, y1) = bbox
    hud_fill = theme["hud_fill"]
    hud_outline = outline_override or theme["hud_outline"]
    hud_style = theme.get("hud_accent_style", "spotlight_glass")

    if hud_style == "swiss_hairline":
        draw.rounded_rectangle([(x0, y0), (x1, y1)], radius=max(4, radius // 2), fill=hud_fill, outline=hud_outline, width=1)
        draw.rectangle([(x0 + 3, y0 + 6), (x0 + 6, y1 - 6)], fill=theme["hud_accent_rgb"])
    elif hud_style == "neon_grid":
        draw.rounded_rectangle([(x0, y0), (x1, y1)], radius=radius, fill=hud_fill, outline=hud_outline, width=width)
        sec = theme["secondary_accent_rgb"]
        arm = 12
        draw.line([(x0, y0 + arm), (x0, y0), (x0 + arm, y0)], fill=sec, width=2)
        draw.line([(x1 - arm, y1), (x1, y1), (x1, y1 - arm)], fill=sec, width=2)
    elif hud_style == "broadcast_ticker":
        draw.rounded_rectangle([(x0, y0), (x1, y1)], radius=max(6, radius - 2), fill=hud_fill, outline=hud_outline, width=width)
        draw.rectangle([(x0 + 6, y0 + 1), (x1 - 6, y0 + 4)], fill=theme["accent_rgb"])
    else:
        draw.rounded_rectangle([(x0, y0), (x1, y1)], radius=radius, fill=hud_fill, outline=hud_outline, width=width)


# ---------------------------------------------------------------------------
# Encode settings
# ---------------------------------------------------------------------------
# Final, platform-facing reels: 1080x1920 H.264 High, CRF 18 with a VBV cap so
# Instagram/TikTok re-encodes start from a clean, high-bitrate master.
FINAL_X264_ARGS = [
    "-c:v", "libx264", "-profile:v", "high", "-preset", os.getenv("REEL_X264_PRESET", "medium"),
    "-crf", "18", "-maxrate", "10M", "-bufsize", "20M", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
]
FINAL_AAC_ARGS = ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
# Intermediate clips that get re-encoded later (b-roll, the base anchor track):
# near-lossless and fast so the final pass is the only real quality loss.
INTERMEDIATE_X264_ARGS = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-pix_fmt", "yuv420p"]

REEL_W, REEL_H = 1080, 1920
# Spec safe zones on the 1080x1920 canvas: all text inside x 90..990, y 260..1660;
# burned-in captions (max 2 lines) inside y 1150..1500.
REEL_SAFE_X0, REEL_SAFE_X1 = 90, 990
REEL_SAFE_Y0, REEL_SAFE_Y1 = 260, 1660
REEL_CAPTION_Y0, REEL_CAPTION_Y1 = 1150, 1500
LOOP_CROSSFADE_SEC = 0.4   # end crossfades into the opening frame (loop test)
VERDICT_END = 0.92         # 78%..92%: verdict (send_line) beat; then the follow CTA
LAYOUT_W, LAYOUT_H = 544, 960  # logical layout grid; drawn at native resolution via _ScaledDraw


class _ScaledDraw:
    """
    ImageDraw proxy: layout code works in the 544x960 logical grid while every
    primitive is drawn at native 1080x1920, so text and edges are rendered sharp
    instead of being upscaled. Fonts passed in must already be native-size.
    """

    def __init__(self, draw: ImageDraw.ImageDraw, k: float):
        self._d = draw
        self.k = k

    def _xy(self, xy):
        k = self.k
        if isinstance(xy, (list, tuple)) and xy and isinstance(xy[0], (list, tuple)):
            return [(p[0] * k, p[1] * k) for p in xy]
        return [v * k for v in xy]

    def _w(self, kw):
        if "width" in kw and kw["width"]:
            kw["width"] = max(1, int(round(kw["width"] * self.k)))
        return kw

    def rectangle(self, xy, **kw):
        return self._d.rectangle(self._xy(xy), **self._w(kw))

    def rounded_rectangle(self, xy, radius=0, **kw):
        return self._d.rounded_rectangle(self._xy(xy), radius=radius * self.k, **self._w(kw))

    def ellipse(self, xy, **kw):
        return self._d.ellipse(self._xy(xy), **self._w(kw))

    def line(self, xy, **kw):
        return self._d.line(self._xy(xy), **self._w(kw))

    def text(self, xy, text, **kw):
        return self._d.text((xy[0] * self.k, xy[1] * self.k), text, **kw)

    def textbbox(self, xy, text, **kw):
        bb = self._d.textbbox((xy[0] * self.k, xy[1] * self.k), text, **kw)
        return tuple(v / self.k for v in bb)


def render_motion_video(
    directive: Dict[str, Any],
    audio_path: Path,
    output_video_path: Path,
    width: int = REEL_W,
    height: int = REEL_H,
    fps: int = 30,
    persona: Optional[Dict[str, Any]] = None,
    spoken_script: Optional[str] = None,
    final_encode: bool = True,
) -> str:
    """
    Render a 9:16 faceless news reel across 4 animated scenes, drawn natively at
    1080x1920 (layout authored on a 544x960 grid) and encoded once at 30fps:
    - Applies `STYLE_THEMES[directive.get("style", "keynote")]` to stage tint, HUD cards,
      lower-third tag, and kinetic subtitle highlight color while keeping the brand-anchor presenter
      fully stabilized (zero box/head shaking).
    - Scene 1 (0% - 26%): the hook as large text from frame 0 (no fade-in) + brand anchor;
      official announcement image (when available) as backdrop and inset card with credit.
    - Scene 2 (26% - 52%): "How it works" HUD + anchor beacon; announcement image inset.
    - Scene 3 (52% - 78%): "By the numbers" stat card built only from numbers in `proof_text`.
    - Scene 4 (78% - 92%): verdict beat = `send_line` (falls back to the CTA question),
      then (92% - end) the follow CTA; the last ~0.4 s crossfades back to frame 0 (loop).
    All text stays inside x 90..990 / y 260..1660; captions (max 2 lines) in y 1150..1500.
    `final_encode=False` writes a near-lossless intermediate (for callers that re-encode).
    """
    duration = get_audio_duration(audio_path)
    # Video and audio are encoded in one pass with -shortest, so render exactly the
    # audio's length (ffmpeg stops reading once the audio ends).
    total_frames = max(fps, int(math.ceil(duration * fps)))

    style_name = (directive.get("style") or "keynote").strip().lower()
    theme = get_style_theme(style_name)

    raw_headline = directive.get("title") or directive.get("headline") or "Frontier AI Breakthrough"
    raw_hook = directive.get("hook_narration") or ""
    raw_body = directive.get("body_narration") or ""
    source_url = directive.get("source_url") or ""

    if persona is None:
        persona = detect_persona(raw_headline, f"{raw_hook} {raw_body} {source_url}")
    if not spoken_script:
        spoken_script = build_newsroom_script(directive, persona)

    headline = directive.get("title") or directive.get("headline") or raw_headline
    hook = directive.get("hook_narration") or headline
    body = directive.get("body_narration") or ""
    cta = directive.get("call_to_action") or f"Let us know what you're building with {persona['lab']} next!"

    script_words = spoken_script.split()
    audio_env = extract_audio_envelope(audio_path, total_frames, fps=fps)

    # Style-driven visual palette (keeps high-contrast HUD & caption aesthetics per style)
    accent_clr = theme["hud_accent_rgb"]
    sec_clr = theme["secondary_accent_rgb"]
    hud_fill = theme["hud_fill"]
    hud_outline = theme["hud_outline"]
    hud_text = theme["hud_text_rgb"]
    hud_muted = theme["hud_muted_rgb"]
    caption_hi = theme["caption_highlight_rgb"]
    caption_bg = theme["caption_bg_rgb"]
    caption_fg = theme["caption_text_rgb"]
    badge_label = theme["badge_label"]
    lower_third_tag = theme["lower_third_tag"]

    # Layout is authored on the 544x960 grid; k maps it to the native canvas.
    k = width / float(LAYOUT_W)
    lw, lh = LAYOUT_W, int(round(height / k))

    def sx(v: float) -> int:
        return int(round(v * k))

    # Pre-compute stabilized atmospheric stage backdrop tint (zero per-frame shaking)
    tint_layer, tint_mask = _build_stage_tint_overlay(width, height, theme)

    # Mix narrator voiceover with background music up front so video + audio encode in one pass.
    balanced_audio_path = STAGING_DIR / f"balanced_{output_video_path.stem}.aac"
    if audio_path.stem.startswith("balanced_"):
        final_audio = audio_path
    else:
        from src.audio_music_engine import mix_voiceover_with_music
        try:
            mix_voiceover_with_music(
                voiceover_path=audio_path,
                output_path=balanced_audio_path,
                persona=persona,
                headline=headline
            )
            final_audio = balanced_audio_path if balanced_audio_path.exists() and balanced_audio_path.stat().st_size > 1000 else audio_path
        except Exception as mix_err:
            print(f"[MusicEngine] Audio mix error ({mix_err}); using voiceover alone.")
            final_audio = audio_path

    output_video_path.parent.mkdir(parents=True, exist_ok=True)
    if output_video_path.exists():
        output_video_path.unlink()
    enc_args = (FINAL_X264_ARGS + FINAL_AAC_ARGS) if final_encode else (INTERMEDIATE_X264_ARGS + ["-c:a", "aac", "-b:a", "192k"])
    enc_args = [a for a in enc_args if a not in ("-c:v", "libx264", "-pix_fmt", "yuv420p")]
    writer = imageio_ffmpeg.write_frames(
        str(output_video_path),
        (width, height),
        fps=fps,
        codec="libx264",
        quality=None,
        macro_block_size=1,
        pix_fmt_in="rgb24",
        pix_fmt_out="yuv420p",
        audio_path=str(final_audio),
        output_params=enc_args + ["-r", "30", "-shortest"],
        ffmpeg_log_level="error",
    )
    writer.send(None)

    # Native-size fonts for logical sizes.
    def font(size: int, bold: bool = False):
        return get_font(max(6, int(round(size * k))), bold=bold)

    font_brand = font(16, bold=True)
    font_brand_sub = font(10, bold=True)
    font_hl = font(22, bold=True)
    font_name = font(20, bold=True)
    font_badge = font(12, bold=True)
    font_code = font(12, bold=False)
    font_sub = font(15, bold=True)
    font_small = font(11, bold=False)
    font_credit = font(10, bold=True)

    logo_icon = get_circular_logo(size=sx(32))

    # Faceless brand-anchor presenter, rendered at native resolution
    from src.presenter_engine import FullBodyKeynotePresenter
    presenter_inst = FullBodyKeynotePresenter(persona, width=width, height=height)

    clean_hl = _clean_legacy_boilerplate(headline) or headline

    # Grounded HUD text: taken from the scriptwriter output (itself sourced from the article).
    _measure = _ScaledDraw(ImageDraw.Draw(Image.new("RGB", (8, 8))), k)
    _hud_w = (int(math.floor(REEL_SAFE_X1 / k)) - 1) - 236 - 28
    _points = [p for p in (directive.get("on_screen_points") or []) if p] or [body]
    point_lines: List[str] = []
    for pt in _points:
        for ln in wrap_text(_clean_legacy_boilerplate(pt) or pt, font_small, _hud_w, _measure)[:2]:
            point_lines.append(ln)
    proof_src = (directive.get("proof_text") or "").strip() or "See the official announcement for full details."
    proof_lines = wrap_text(proof_src, font_code, _hud_w, _measure)[:5]

    # Stat card metrics: numbers that appear verbatim in proof_text only.
    from src.stat_cards import extract_metrics, draw_stat_card
    metrics = extract_metrics(directive.get("proof_text") or "")

    # Official announcement image (None under pytest / when unavailable / SOURCE_IMAGES=false)
    hero_backdrop = None
    hero_card = None
    hero_credit = ""
    try:
        from src.source_visuals import load_source_visual, blurred_backdrop, cover_fit, rounded_mask
        hero_img, hero_credit = load_source_visual(directive)
        if hero_img is not None:
            hero_backdrop = blurred_backdrop(hero_img, (width, height), darken=0.42,
                                             tint=theme["bg_gradient_top"], tint_alpha=0.40)
            hw, hh = hero_img.size
            card_lw = lw - 2 * (int(math.ceil(REEL_SAFE_X0 / k)) + 1)
            card_lh = int(max(150, min(200, card_lw * hh / float(max(1, hw)))))
            cw, ch = sx(card_lw), sx(card_lh)
            pad = 1.06  # slow Ken Burns pan inside an oversized crop
            hero_card = {
                "big": cover_fit(hero_img, (int(cw * pad), int(ch * pad))),
                "size": (cw, ch),
                "mask": rounded_mask((cw, ch), sx(12)),
                "lh": card_lh,
            }
    except Exception as hero_err:
        print(f"[SourceVisuals] hero image unavailable ({hero_err}); using stage visuals.")
        hero_backdrop = hero_card = None

    def paste_hero(img: Image.Image, d: "_ScaledDraw", ly0: int, t_rel: float) -> Tuple[int, int]:
        """Sharp hero card at logical y=ly0 with slow pan; returns logical (y0, y1)."""
        big = hero_card["big"]
        cw, ch = hero_card["size"]
        max_dx, max_dy = big.width - cw, big.height - ch
        f = max(0.0, min(1.0, t_rel))
        crop = big.crop((int(max_dx * f), int(max_dy * 0.5), int(max_dx * f) + cw, int(max_dy * 0.5) + ch))
        ly1 = ly0 + hero_card["lh"]
        m = int(math.ceil(REEL_SAFE_X0 / k)) + 1
        d.rounded_rectangle([(m + 3, ly0 + 4), (lw - m + 3, ly1 + 4)], radius=12, fill=(4, 8, 16))
        img.paste(crop, (sx(m), sx(ly0)), hero_card["mask"])
        d.rounded_rectangle([(m, ly0), (m + cw / k, ly1)], radius=12, outline=theme["accent_rgb"], width=2)
        if hero_credit:
            bb = d.textbbox((0, 0), hero_credit, font=font_credit)
            tw = bb[2] - bb[0]
            d.rounded_rectangle([(lw - m - 8 - tw - 14, ly1 - 26), (lw - m - 8, ly1 - 8)], radius=6, fill=(10, 14, 24))
            d.text((lw - m - 8 - tw - 7, ly1 - 23), hero_credit, fill=(235, 240, 248), font=font_credit)
        return ly0, ly1

    stat_font_fn = lambda size, bold: font(size, bold)  # noqa: E731

    # ---- Safe-zone layout (logical grid) --------------------------------
    LX0 = int(math.ceil(REEL_SAFE_X0 / k)) + 1
    LX1 = int(math.floor(REEL_SAFE_X1 / k)) - 1
    LY0 = int(math.ceil(REEL_SAFE_Y0 / k)) + 1
    LY1 = int(math.floor(REEL_SAFE_Y1 / k)) - 1
    HUD_X0 = 236
    CAP_Y = int(math.ceil(REEL_CAPTION_Y0 / k)) + 60  # 2-line caption pill sits inside y 1150..1500
    NAME_Y = CAP_Y + 82
    FOOT_Y0, FOOT_Y1 = LY1 - 40, LY1 - 4
    ORB_CENTER = (lw // 2, 470)
    ORB_POINT = (120, 290)
    orb_r_native = int(min(width, height) * 0.12)

    # Hook / verdict / follow text (grounded brief only; on screen from frame 0, never faded in)
    hook_text = " ".join(str(directive.get("on_screen_hook") or hook or clean_hl).split())
    hook_words = hook_text.split()
    if len(hook_words) > 18:
        hook_text = " ".join(hook_words[:18]).rstrip(" ,;:-") + "…"
    send_line = " ".join(str(directive.get("send_line") or "").split())
    question = (cta.split("[A]")[0].strip() or cta)
    verdict_text = send_line or question
    verdict_tag = "WHAT THIS MEANS FOR YOU" if send_line else "YOUR TAKE?"
    follow_text = "Follow @Eraof_Ai for the AI news that matters"

    def fit_lines(text: str, max_lines: int, start: int, minimum: int, max_w: int):
        size = start
        while True:
            fnt = font(size, bold=True)
            lines = wrap_text(text, fnt, max_w, _measure)
            if len(lines) <= max_lines or size <= minimum:
                return fnt, lines[:max_lines], size
            size -= 1

    hook_fit = fit_lines(hook_text, 4, 30, 22, (LX1 - LX0) - 28)
    verdict_fit = fit_lines(verdict_text, 5, 26, 20, (LX1 - LX0) - 28)
    follow_fit = fit_lines(follow_text, 3, 28, 22, (LX1 - LX0) - 28)

    def stage_plate(pose: str, t: float, amp: float, backdrop, pointing: bool):
        """Stage + brand anchor at safe-zone-aware positions; returns (frame, pointer_xy)."""
        if backdrop is not None and backdrop.size == (presenter_inst.w, presenter_inst.h):
            base = backdrop.convert("RGBA")
        else:
            if presenter_inst._stage_cache is None:
                from src.persona_manager import get_persona_stage_background
                presenter_inst._stage_cache = get_persona_stage_background(
                    persona, target_size=(presenter_inst.w, presenter_inst.h)).convert("RGBA")
            base = presenter_inst._stage_cache.copy()
        cx, cy = ORB_POINT if pointing else ORB_CENTER
        presenter_inst.draw_presenter(base, sx(cx), sx(cy), pose, t, amp)
        return base.convert("RGB"), (sx(cx) + orb_r_native, sx(cy))

    def text_card(d: "_ScaledDraw", y0: int, fit, color) -> int:
        fnt, lines, size = fit
        lh_ = int(round(size * 1.18))
        card_h = lh_ * len(lines) + 22
        _draw_themed_hud_card(d, [(LX0, y0), (LX1, y0 + card_h)], theme, radius=10, width=1)
        y = y0 + 10
        for l_str in lines:
            d.text((LX0 + 15, y + 1), l_str, fill=(0, 0, 0), font=fnt)
            d.text((LX0 + 14, y), l_str, fill=color, font=fnt)
            y += lh_
        return y0 + card_h

    fade_frames = max(1, int(round(LOOP_CROSSFADE_SEC * fps)))
    fade_start = total_frames - fade_frames if total_frames > 2 * fade_frames else total_frames
    first_frame: Optional[Image.Image] = None

    for f_idx in range(total_frames):
        t = f_idx / fps
        progress = f_idx / total_frames
        amp = float(audio_env[f_idx]) if f_idx < len(audio_env) else 0.3
        use_hero = hero_card is not None and progress < 0.52
        centre_scene = progress < 0.26 or progress >= 0.78

        # 1. Stage plate + brand anchor (stabilized, theme-tinted)
        backdrop = hero_backdrop if use_hero else None
        if centre_scene:
            pose_req = "GREETING" if progress < 0.26 else "INVITE"
            img, finger_xy = stage_plate(pose_req, t, amp, backdrop, pointing=False)
        else:
            img, finger_xy = stage_plate("POINT", t, amp, backdrop, pointing=True)
        if img.mode != "RGB":
            img = img.convert("RGB")
        img = Image.composite(tint_layer, img, tint_mask)
        draw = _ScaledDraw(ImageDraw.Draw(img), k)

        # 2. Header (inside the safe zone)
        draw.rectangle([(0, 0), (lw // 2, 5)], fill=theme["accent_rgb"])
        draw.rectangle([(lw // 2, 0), (lw, 5)], fill=sec_clr)
        draw_card_with_shadow(draw, [(LX0, LY0), (LX0 + 236, LY0 + 36)], radius=12, fill=hud_fill, outline=hud_outline, width=1)
        if logo_icon:
            img.paste(logo_icon, (sx(LX0 + 4), sx(LY0 + 2)), mask=logo_icon)
        draw.text((LX0 + 42, LY0 + 3), "ERA OF AI", fill=hud_text, font=font_brand)
        draw.text((LX0 + 42, LY0 + 21), f"{persona['lab'].upper()} • {badge_label}"[:34], fill=accent_clr, font=font_brand_sub)
        live_pill = [(LX1 - 150, LY0 + 2), (LX1, LY0 + 34)]
        draw.rounded_rectangle(live_pill, radius=16, fill=hud_fill, outline=hud_outline, width=1)
        dot_r = 6 if amp > 0.25 else 4
        draw.ellipse([(LX1 - 136 - dot_r, LY0 + 18 - dot_r), (LX1 - 136 + dot_r, LY0 + 18 + dot_r)], fill=(239, 68, 68))
        draw.text((LX1 - 122, LY0 + 10), "AI NEWS DESK", fill=hud_text, font=font_badge)
        bar_y = LY0 + 42
        bar_w = int((LX1 - LX0) * progress)
        draw.rectangle([(LX0, bar_y), (LX1, bar_y + 4)], fill=hud_fill)
        draw.rectangle([(LX0, bar_y), (LX0 + bar_w, bar_y + 4)], fill=accent_clr)
        tag_y = bar_y + 10
        body_y = tag_y + 30

        # 3. Scenes
        if centre_scene:
            if progress < 0.26:
                scene_tag, fit, color = f"{badge_label} // TODAY IN AI", hook_fit, hud_text
            elif progress < VERDICT_END:
                scene_tag, fit, color = f"{badge_label} // {verdict_tag}", verdict_fit, hud_text
            else:
                scene_tag, fit, color = f"{badge_label} // DAILY AI NEWS", follow_fit, hud_text
            draw.rounded_rectangle([(LX0, tag_y), (LX0 + 300, tag_y + 24)], radius=8, fill=hud_fill, outline=hud_outline, width=1)
            draw.text((LX0 + 10, tag_y + 5), scene_tag[:44], fill=accent_clr, font=font_badge)
            card_end = text_card(draw, body_y, fit, color)
            if use_hero:
                paste_hero(img, draw, max(card_end + 14, 372), progress / 0.26)

            # Lower-third nameplate (brand desk, never a person) below the captions
            _draw_themed_hud_card(draw, [(lw // 2 - 200, NAME_Y), (lw // 2 + 200, NAME_Y + 46)], theme, radius=14, width=2)
            draw.rectangle([(lw // 2 - 190, NAME_Y + 8), (lw // 2 - 184, NAME_Y + 38)], fill=theme["accent_rgb"])
            draw.text((lw // 2 - 174, NAME_Y + 6), persona["name"].upper(), fill=hud_text, font=font_name)
            plate_sub = f"{persona['title']}  •  {lower_third_tag}"
            if draw.textbbox((0, 0), plate_sub, font=font_badge)[2] > 360:
                plate_sub = str(persona["title"])
            draw.text((lw // 2 - 174, NAME_Y + 28), plate_sub, fill=hud_muted, font=font_badge)

        elif progress < 0.52:
            # SCENE 2: anchor stage-left pointing at the "how it works" HUD
            draw.rounded_rectangle([(LX0, tag_y), (LX0 + 300, tag_y + 24)], radius=8, fill=hud_fill, outline=hud_outline, width=1)
            draw.text((LX0 + 10, tag_y + 5), f"{badge_label} // {persona['lab'].upper()} ARCH"[:44], fill=accent_clr, font=font_badge)
            screen_x0, screen_x1 = HUD_X0, LX1
            sy0 = body_y
            _draw_themed_hud_card(draw, [(screen_x0, sy0), (screen_x1, sy0 + 156)], theme, radius=12, width=2)
            draw.text((screen_x0 + 14, sy0 + 10), "HOW IT WORKS", fill=hud_text, font=font_badge)
            n1_x, n2_x, n3_x = screen_x0 + 34, screen_x0 + 130, screen_x0 + 226
            node_y = sy0 + 54
            draw.line([(n1_x, node_y), (n3_x, node_y)], fill=(51, 65, 85), width=2)
            pkt_x = int(n1_x + (n3_x - n1_x) * ((t * 0.95) % 1.0))
            for nx, nlabel, nclr in ((n1_x, "INPUT", accent_clr), (n2_x, "CORE", sec_clr), (n3_x, "VERIFY", (16, 185, 129))):
                pulse_r = 14 + int(2 * abs(math.sin(t * 4 + nx)))
                draw.ellipse([(nx - pulse_r, node_y - pulse_r), (nx + pulse_r, node_y + pulse_r)], fill=hud_fill, outline=nclr, width=2)
                draw.ellipse([(nx - 5, node_y - 5), (nx + 5, node_y + 5)], fill=nclr)
                draw.text((nx - 16, node_y + 18), nlabel, fill=hud_text, font=font_small)
            draw.ellipse([(pkt_x - 5, node_y - 5), (pkt_x + 5, node_y + 5)], fill=(255, 255, 255))
            for li, line in enumerate(point_lines[:3]):
                draw.text((screen_x0 + 14, sy0 + 92 + li * 20), line, fill=hud_text, font=font_small)
            if use_hero:
                paste_hero(img, draw, sy0 + 172, (progress - 0.26) / 0.26)
            presenter_inst.draw_interactive_optical_beacon(
                base_canvas=img, finger_xy=finger_xy, target_xy=(sx(screen_x0), sx(node_y)), t=t,
            )

        else:
            # SCENE 3: anchor stage-left pointing at the grounded numbers
            draw.rounded_rectangle([(LX0, tag_y), (LX0 + 300, tag_y + 24)], radius=8, fill=hud_fill, outline=hud_outline, width=1)
            draw.text((LX0 + 10, tag_y + 5), f"{badge_label} // BY THE NUMBERS"[:44], fill=accent_clr, font=font_badge)
            screen_x0, screen_x1 = HUD_X0, LX1
            sy0 = body_y
            if metrics:
                card_y1 = min(CAP_Y - 24, sy0 + (366 if len(metrics) > 1 else 296))
                _draw_themed_hud_card(draw, [(screen_x0, sy0), (screen_x1, card_y1)], theme, radius=12, width=2)
                draw.text((screen_x0 + 14, sy0 + 10), "FROM THE ANNOUNCEMENT", fill=hud_text, font=font_badge)
                draw_stat_card(
                    draw, (screen_x0 + 16, sy0 + 36, screen_x1 - 16, card_y1 - 16), metrics,
                    font_fn=stat_font_fn,
                    value_rgb=accent_clr, label_rgb=hud_text, track_rgb=hud_outline,
                    bar_rgb=theme["accent_rgb"], bar_alt_rgb=sec_clr,
                    big_size=72, row_value_size=40, label_size=15,
                )
                target_xy = (sx(screen_x0), sx(sy0 + (card_y1 - sy0) // 2))
            else:
                _draw_themed_hud_card(draw, [(screen_x0, sy0), (screen_x1, sy0 + 156)], theme, radius=12, width=2)
                draw.text((screen_x0 + 14, sy0 + 10), "FROM THE ANNOUNCEMENT", fill=hud_text, font=font_badge)
                reveal = min(len(proof_lines), 1 + int(max(0.0, progress - 0.52) / 0.06))
                for li, line in enumerate(proof_lines[:reveal]):
                    draw.text((screen_x0 + 14, sy0 + 38 + li * 22), line, fill=hud_text, font=font_code)
                target_xy = (sx(screen_x0), sx(sy0 + 38 + max(0, reveal - 1) * 22 + 8))
            presenter_inst.draw_interactive_optical_beacon(
                base_canvas=img, finger_xy=finger_xy, target_xy=target_xy, t=t,
            )

        # 4. Burned-in captions: max 2 lines, inside y 1150..1500
        draw_kinetic_subtitles(
            draw=draw,
            words=script_words,
            progress=progress,
            width=lw,
            y_pos=CAP_Y,
            accent_color=caption_hi,
            font_sub=font_sub,
            bg_color=caption_bg,
            active_text_color=caption_fg,
            margin=LX0,
        )

        # 5. Footer with AI-generation disclosure
        draw.rounded_rectangle([(LX0, FOOT_Y0), (LX1, FOOT_Y1)], radius=10, fill=hud_fill, outline=hud_outline, width=1)
        draw.text((LX0 + 12, FOOT_Y0 + 11), f"Source: {persona['lab']}  •  @Eraof_Ai"[:40], fill=hud_text, font=font_small)
        ai_lbl = "AI-generated • Era of AI"
        ab = draw.textbbox((0, 0), ai_lbl, font=font_small)
        draw.text((LX1 - 12 - (ab[2] - ab[0]), FOOT_Y0 + 11), ai_lbl, fill=hud_muted, font=font_small)

        # 6. Loop ending: the last ~0.4 s crossfades back to the opening frame
        if first_frame is None:
            first_frame = img.copy()
        elif f_idx >= fade_start:
            alpha = (f_idx - fade_start + 1) / float(fade_frames)
            img = Image.blend(img, first_frame, min(1.0, alpha))

        try:
            writer.send(np.asarray(img))
        except (OSError, BrokenPipeError):
            break  # encoder already reached the end of the audio (-shortest)

    # Close the encoder (flushes the moov atom; +faststart moves it to the front)
    try:
        writer.close()
    except (OSError, BrokenPipeError):
        pass

    balanced_audio_path.unlink(missing_ok=True)

    return str(output_video_path)


async def synthesize_broadcast_video(
    directive: Dict[str, Any],
    output_filename: str,
    use_veo: bool = False
) -> str:
    """
    End-to-end CEO Character Keynote Video synthesis pipeline:
    1. Detect company CEO persona (Sundar Pichai for Google, Sam Altman for OpenAI, etc.)
    2. Compose first-person CEO keynote script
    3. Synthesize CEO-matched neural voiceover (accent + vocal formant/pitch/EQ profile)
    4. Render 30fps audio-synchronized talking CEO character + 4 dynamic scenes in Full HD 1080x1920
    """
    headline = directive.get("title") or directive.get("headline") or "Frontier AI Breakthrough"
    hook_text = (directive.get("hook_narration") or "").strip()
    body_text = (directive.get("body_narration") or "").strip()
    source_url = (directive.get("source_url") or "").strip()

    persona = detect_persona(headline, f"{hook_text} {body_text} {source_url}")
    narration = build_newsroom_script(directive, persona)

    audio_path = STAGING_DIR / f"voice_{output_filename}.mp3"
    video_path = STAGING_DIR / f"{output_filename}.mp4"

    # Step 1: Synthesize CEO-matched neural speech
    await synthesize_audio(
        narration,
        audio_path,
        voice=persona.get("voice_profile", {}).get("edge_voice", "en-US-AndrewNeural"),
        persona=persona,
    )

    # Step 2: Optional Gemini Omni 1.1 Flash / Veo 3.1 cloud video generation
    if use_veo:
        try:
            # Abstract b-roll only: no people, no likenesses, no first-frame portraits.
            generate_veo_broll(
                f"Abstract cinematic technology b-roll illustrating: {headline}. "
                "Glowing data streams, circuit patterns and UI motion graphics. No people, no faces, no logos.",
                first_frame_path=None,
            )
        except Exception as e:
            print(f"[CEOVideoEngine] Cloud Veo/Omni skipped ({e}); rendering via 30fps CEO Character Animator.")

    # Step 3: Render 9:16 Full HD 1080x1920 30fps animated brand-anchor presenter video
    try:
        from src.ai_video_engine import generate_presenter_video
        await generate_presenter_video(
            persona=persona,
            audio_path=audio_path,
            output_video_path=video_path,
            brief=directive,
            prefer_ai_diffusion=True
        )
    except Exception as e:
        print(f"[CEOVideoEngine] AI video engine error ({e}); falling back to local motion renderer.")
        render_motion_video(
            directive,
            audio_path,
            video_path,
            fps=30,
            persona=persona,
            spoken_script=narration,
        )

    return str(video_path)


def synthesize_broadcast_video_sync(
    directive: Dict[str, Any],
    output_filename: str,
    use_veo: bool = False
) -> str:
    """Thread-safe synchronous wrapper for synthesize_broadcast_video."""
    import concurrent.futures
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(asyncio.run, synthesize_broadcast_video(directive, output_filename, use_veo=use_veo))
            return future.result(timeout=180)
    else:
        return asyncio.run(synthesize_broadcast_video(directive, output_filename, use_veo=use_veo))


if __name__ == "__main__":
    test_d = {
        "title": "Google Gemini 3.8 Flash: Real-Time Autonomous Coding & Multimodal Reasoning",
        "hook_narration": "Gemini 3.8 Flash just shattered SWE-bench coding benchmarks with a verified 14.8% leap in autonomous repository engineering.",
        "body_narration": "Our new sparse mixture-of-experts architecture combines sub-second 18 millisecond latency with native multi-file AST verification and live tool execution across Google Cloud and Android.",
        "call_to_action": "Will autonomous test-time compute make single-pass code assistants obsolete? Drop your thoughts in the comments!",
    }
    out = asyncio.run(synthesize_broadcast_video(test_d, "test_google_ceo_sundar_pichai_reel"))
    print("CEO Keynote Video rendered successfully:", out, "Size:", os.path.getsize(out), "bytes")
