"""
AutoProdcaster - Faceless AI news reel engine.
1. Multi-scene storyboard with optional FreeVideo (abstract b-roll only), stock or procedural b-roll
2. Local faceless brand-anchor renderer (fallback)
POLICY: no archival CEO footage, no photo animation, no lip-synced talking heads.
"""

import os
import sys
import time
import shutil
import asyncio
import logging
import subprocess
from pathlib import Path
from typing import Dict, Any, Optional

import imageio_ffmpeg
from gradio_client import Client, handle_file

from src.video_synthesizer import FINAL_AAC_ARGS, FINAL_X264_ARGS, INTERMEDIATE_X264_ARGS

logger = logging.getLogger("ai_video_engine")
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

ROOT_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT_DIR / "storage" / "assets"
PERSONAS_DIR = ASSETS_DIR / "personas"
FULLBODY_DIR = PERSONAS_DIR / "fullbody"
VIDEOS_DIR = PERSONAS_DIR / "videos"

ECHOMIMIC_DEFAULT_SPACE = os.getenv("ECHOMIMIC_SPACE", "fffiloni/EchoMimic")
HF_TOKEN = os.getenv("HUGGINGFACE_TOKEN", os.getenv("HF_TOKEN", None))


def _get_audio_duration(audio_path: Path) -> float:
    """Return exact audio duration in seconds via FFmpeg."""
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [ffmpeg_exe, "-i", str(audio_path)]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for line in p.stderr.splitlines():
        if "Duration:" in line:
            try:
                part = line.split("Duration:")[1].split(",")[0].strip()
                h, m, s = part.split(":")
                return float(h) * 3600 + float(m) * 60 + float(s)
            except Exception:
                break
    return 15.0


def _transcode_to_broll(source_video: Path, output_path: Path, duration: float = 6.0) -> bool:
    """Format a remote video clip to 1080x1920 30fps yuv420p silent B-roll for concat."""
    if not source_video.exists() or source_video.stat().st_size == 0:
        return False
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [
        ffmpeg_exe, "-y",
        "-i", str(source_video),
        "-t", f"{duration:.2f}",
        "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,fps=30",
        "-an",
        *INTERMEDIATE_X264_ARGS,
        str(output_path),
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return res.returncode == 0 and output_path.exists() and output_path.stat().st_size > 1000
    except Exception as exc:
        logger.warning("Failed to transcode remote B-roll %s: %s", source_video.name, exc)
        return False


def _render_source_image_broll(
    hero,
    credit: str,
    theme: Dict[str, Any],
    output_path: Path,
    duration: float = 6.0,
    fps: int = 30,
    width: int = 1080,
    height: int = 1920,
    caption: str = "",
) -> bool:
    """
    Scene-2 b-roll from the official announcement image: blurred backdrop, a sharp
    card with a slow push-in, a "FROM THE ANNOUNCEMENT" tag and an "Image: <lab>" credit.
    Real product/UI art from the lab instead of stock or procedural footage.
    """
    try:
        import numpy as np
        from PIL import Image, ImageDraw
        from src.source_visuals import blurred_backdrop, cover_fit, rounded_mask
        from src.video_synthesizer import get_font

        from src.video_synthesizer import (REEL_SAFE_X0, REEL_SAFE_X1, REEL_SAFE_Y0, REEL_SAFE_Y1,
                                           wrap_text)
        bg = blurred_backdrop(hero, (width, height), darken=0.40, tint=theme["bg_gradient_top"], tint_alpha=0.40)
        sx0, sx1 = int(REEL_SAFE_X0 * width / 1080), int(REEL_SAFE_X1 * width / 1080)
        sy0, sy1 = int(REEL_SAFE_Y0 * height / 1920), int(REEL_SAFE_Y1 * height / 1920)
        card_w = sx1 - sx0
        cap_f = get_font(56, bold=True)
        cap_lines = wrap_text(caption, cap_f, card_w, ImageDraw.Draw(Image.new("RGB", (8, 8))))[:3] if caption else []
        cap_h = (60 + 72 * len(cap_lines)) if cap_lines else 0
        hw, hh = hero.size
        # tag (110 px above the card) + card + caption all inside the y safe zone
        max_card_h = (sy1 - sy0) - 120 - cap_h
        card_h = int(max(360, min(max_card_h, card_w * hh / float(max(1, hw)))))
        big = cover_fit(hero, (int(card_w * 1.06), int(card_h * 1.06)))
        mask = rounded_mask((card_w, card_h), 28)
        x0 = sx0
        y0 = sy0 + 120 + max(0, ((sy1 - sy0) - 120 - card_h - cap_h) // 2)
        accent = theme["accent_rgb"]

        static = bg.copy()
        d = ImageDraw.Draw(static)
        d.rounded_rectangle([(x0 + 8, y0 + 14), (x0 + card_w + 8, y0 + card_h + 14)], radius=28, fill=(0, 0, 0))
        tag_f = get_font(34, bold=True)
        tag = "FROM THE ANNOUNCEMENT"
        tb = d.textbbox((0, 0), tag, font=tag_f)
        d.rounded_rectangle([(x0, y0 - 110), (x0 + tb[2] - tb[0] + 56, y0 - 40)], radius=16, fill=(10, 14, 24),
                            outline=accent, width=3)
        d.text((x0 + 28, y0 - 92 - tb[1]), tag, fill=accent, font=tag_f)
        if cap_lines:
            cy = y0 + card_h + 60
            for line in cap_lines:
                d.text((x0 + 3, cy + 3), line, fill=(0, 0, 0), font=cap_f)
                d.text((x0, cy), line, fill=(248, 250, 252), font=cap_f)
                cy += 72

        n = max(1, int(duration * fps))
        writer = imageio_ffmpeg.write_frames(
            str(output_path), (width, height), fps=fps, codec="libx264", quality=None, macro_block_size=1,
            output_params=[a for a in INTERMEDIATE_X264_ARGS if a not in ("-c:v", "libx264", "-pix_fmt", "yuv420p")],
            ffmpeg_log_level="error",
        )
        writer.send(None)
        cred_f = get_font(28, bold=True)
        for i in range(n):
            f = i / float(max(1, n - 1))
            zoom = 1.06 - 0.06 * f  # slow push-in (never crops more than 6%)
            cw, ch = int(card_w * zoom), int(card_h * zoom)
            ox = (big.width - cw) // 2
            oy = (big.height - ch) // 2
            crop = big.crop((ox, oy, ox + cw, oy + ch)).resize((card_w, card_h), Image.Resampling.BILINEAR)
            frame = static.copy()
            frame.paste(crop, (x0, y0), mask)
            fd = ImageDraw.Draw(frame)
            fd.rounded_rectangle([(x0, y0), (x0 + card_w - 1, y0 + card_h - 1)], radius=28, outline=accent, width=4)
            if credit:
                cb = fd.textbbox((0, 0), credit, font=cred_f)
                cx1, cy1 = x0 + card_w - 24, y0 + card_h - 24
                fd.rounded_rectangle([(cx1 - (cb[2] - cb[0]) - 36, cy1 - 52), (cx1, cy1)], radius=12, fill=(10, 14, 24))
                fd.text((cx1 - (cb[2] - cb[0]) - 18, cy1 - 40 - cb[1]), credit, fill=(235, 240, 248), font=cred_f)
            writer.send(np.asarray(frame))
        writer.close()
        return output_path.exists() and output_path.stat().st_size > 1000
    except Exception as exc:
        logger.warning("Source-image b-roll failed: %s", exc)
        return False


def _render_multi_scene_reel(
    persona: Dict[str, Any],
    audio_path: Path,
    output_video_path: Path,
    brief: Dict[str, Any]
) -> bool:
    """
    Renders a dynamic, multi-scene vertical reel obeying the 3-Second Retention Rule:
    - Scene 1 (0.0s - 3.5s): Dramatic Hook Scene with Keynote Presenter & Push-In.
    - Scene 2 (3.5s - 9.5s): High-Def B-Roll Cutaway (Optional Remote FreeVideo -> Pexels -> Tech Procedural).
    - Scene 3 (9.5s - End): Technical Architecture & Call-to-Action Return.
    """
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    duration = _get_audio_duration(audio_path)
    if duration < 8.0:
        return False  # Video too short for multi-scene cutaways

    staging_dir = output_video_path.parent
    timestamp = int(time.time())
    style = brief.get("style", "keynote")
    headline = brief.get("title") or brief.get("headline") or ""
    body = brief.get("body_narration", "")

    from src.stock_video_client import extract_broll_keywords, get_or_create_broll_clip
    from src.video_synthesizer import render_motion_video

    # 1. Render the base presenter track for the full duration
    base_presenter_path = staging_dir / f"temp_base_presenter_{timestamp}.mp4"
    broll_clip_path = staging_dir / f"temp_broll_scene2_{timestamp}.mp4"
    fv_broll_raw = staging_dir / f"temp_fv_broll_{timestamp}.mp4"
    try:
        render_motion_video(
            directive=brief,
            audio_path=audio_path,
            output_video_path=base_presenter_path,
            fps=30,
            persona=persona,
            spoken_script=brief.get("hook_narration", "") + " " + body,
            final_encode=False,
        )
        if not base_presenter_path.exists() or base_presenter_path.stat().st_size < 10000:
            return False

        # 2. Extract B-roll clip for Scene 2 (6.0s duration):
        #    Try optional remote FreeVideo ONLY when configured; otherwise use Pexels/Procedural.
        keywords = extract_broll_keywords(f"{headline} {body}")
        broll_ready = False
        # Preferred: the official announcement image (product/UI art from the lab itself).
        try:
            from src.source_visuals import load_source_visual
            from src.style_rotator import get_style_theme
            hero, credit = load_source_visual(brief)
            if hero is not None:
                broll_ready = _render_source_image_broll(hero, credit, get_style_theme(style), broll_clip_path,
                                                         duration=6.0, caption=headline)
                if broll_ready:
                    logger.info("Scene-2 b-roll from official announcement image (%s)", credit)
        except Exception as src_err:
            logger.warning("Source-image b-roll unavailable: %s", src_err)
        try:
            from src import freevideo_client
            if not broll_ready and freevideo_client.is_configured():
                broll_prompt = f"{headline}. Visual focus: {', '.join(keywords)} in {style} studio lighting"
                logger.info("Attempting optional FreeVideo Scene-2 B-roll generation...")
                if freevideo_client.generate_freevideo_clip(
                    broll_prompt,
                    fv_broll_raw,
                    aspect="9:16",
                    seconds=6,
                ):
                    if _transcode_to_broll(fv_broll_raw, broll_clip_path, duration=6.0):
                        broll_ready = True
                        logger.info("FreeVideo Scene-2 B-roll ready: %s", broll_clip_path.name)
        except Exception as fv_broll_err:
            logger.warning(
                "Optional FreeVideo Scene-2 B-roll unavailable (%s); falling back to local/stock B-roll.",
                fv_broll_err,
            )

        if not broll_ready:
            from src.stock_video_client import get_broll_with_source
            ai_prompt = (f"Abstract cinematic visual about {', '.join(keywords[:3]) or 'artificial intelligence'}, "
                         f"no text, no logos, no people, dark tech studio, {style} lighting, vertical 9:16")
            _, broll_source = get_broll_with_source(theme=style, keywords=keywords, output_path=broll_clip_path,
                                                    duration=6.0, ai_prompt=ai_prompt)
            logger.info("Scene-2 B-roll source: %s", broll_source)
            brief["broll_source"] = broll_source  # recorded as experiment dimension `broll_source`

        if not broll_clip_path.exists() or broll_clip_path.stat().st_size < 1000:
            return False

        # 3. Stitch Scenes: Scene 1 (0-3.5s) -> Scene 2 B-Roll (6.0s) -> Scene 3 (9.5s to End)
        scene1_dur = 3.5
        scene2_dur = 6.0
        scene3_start = scene1_dur + scene2_dur

        concat_filter = (
            f"[0:v]trim=start=0:end={scene1_dur},setpts=PTS-STARTPTS[v1];"
            f"[1:v]trim=start=0:end={scene2_dur},setpts=PTS-STARTPTS[v2];"
            f"[0:v]trim=start={scene3_start},setpts=PTS-STARTPTS[v3];"
            "[v1][v2][v3]concat=n=3:v=1:a=0[vout]"
        )

        cmd = [
            ffmpeg_exe, "-y",
            "-i", str(base_presenter_path),
            "-i", str(broll_clip_path),
            "-i", str(audio_path),
            "-filter_complex", concat_filter,
            "-map", "[vout]",
            "-map", "2:a",
            *FINAL_X264_ARGS,
            "-r", "30",
            *FINAL_AAC_ARGS,
            "-shortest",
            str(output_video_path)
        ]

        p = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if p.returncode == 0 and output_video_path.exists() and output_video_path.stat().st_size > 10000:
            logger.info("Multi-scene dynamic storyboard successfully rendered: %s (Style: %s)", output_video_path.name, style.upper())
            return True
    except Exception as e:
        logger.warning("Multi-scene reel rendering failed: %s", e)
    finally:
        base_presenter_path.unlink(missing_ok=True)
        broll_clip_path.unlink(missing_ok=True)
        fv_broll_raw.unlink(missing_ok=True)

    return False


async def generate_presenter_video(
    persona: Dict[str, Any],
    audio_path: Path,
    output_video_path: Path,
    brief: Dict[str, Any],
    prefer_ai_diffusion: bool = True
) -> Path:
    """
    Main entry point for generating a faceless news reel.
    Cascades through:
    1. Multi-scene storyboard with b-roll and visual themes
    2. Local faceless brand-anchor renderer (fallback)
    No tier ever depicts, animates or voices a real person.
    """
    output_video_path.parent.mkdir(parents=True, exist_ok=True)
    ceo_id = persona.get("id", "default")
    headline = brief.get("title") or brief.get("headline") or ""

    # Mix voiceover with trending background music (includes EBU R128 loudness mastering)
    from src.audio_music_engine import mix_voiceover_with_music
    balanced_audio = audio_path.with_name(f"balanced_{audio_path.stem}.mp3")
    try:
        mix_voiceover_with_music(
            voiceover_path=audio_path,
            output_path=balanced_audio,
            persona=persona,
            headline=headline
        )
        if balanced_audio.exists() and balanced_audio.stat().st_size > 1000:
            audio_path = balanced_audio
    except Exception as mix_err:
        logger.warning("Audio mix error: %s; using raw voiceover.", mix_err)

    # Policy: no talking-head tiers (archival CEO loops, FreeVideo/EchoMimic photo animation).
    # The brand never animates or depicts real people.

    # Tier 2: Multi-Scene Dynamic Storyboard (The 3-Second Retention Rule)
    try:
        logger.info("Assembling dynamic multi-scene reel for %s (Theme: %s)...", ceo_id, brief.get("style", "keynote"))
        success = _render_multi_scene_reel(persona, audio_path, output_video_path, brief)
        if success and output_video_path.exists() and output_video_path.stat().st_size > 10000:
            return output_video_path
    except Exception as multi_err:
        logger.warning("Multi-scene reel rendering failed: %s; proceeding down cascade.", multi_err)

    # Fallback: local faceless brand-anchor renderer
    logger.info("Falling back to local brand-anchor renderer for %s...", ceo_id)
    from src.video_synthesizer import render_motion_video
    render_motion_video(
        directive=brief,
        audio_path=audio_path,
        output_video_path=output_video_path,
        fps=30,
        persona=persona,
        spoken_script=brief.get("hook_narration", "") + " " + brief.get("body_narration", "")
    )
    return output_video_path
