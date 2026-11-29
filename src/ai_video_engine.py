"""
AutoProdcaster - Photorealistic AI Video Presenter Engine
Integrates free AI video generation & authentic archival keynote splicing:
1. Tier 1: Authentic Archival Keynote Video Looping (Real 4K footage of CEO on stage)
2. Tier 1.5 (Optional): Remote FreeVideo GPU Server (`/freevideo/agent/v1/*`, active ONLY when FREEVIDEO_URL + FREEVIDEO_TOKEN are configured)
3. Tier 2: Local Multi-Scene Dynamic Storyboard with Optional FreeVideo / Stock / Procedural B-Roll
4. Tier 3: EchoMimic / LivePortrait Audio-Driven Neural Video Diffusion (Hugging Face Spaces API)
5. Tier 4: Local Full-Body Keynote Compositor with Active Arm Gesturing & Viseme Articulation (Zero-Downtime Fallback)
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
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-preset", "veryfast",
        "-b:v", "4000k",
        str(output_path),
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return res.returncode == 0 and output_path.exists() and output_path.stat().st_size > 1000
    except Exception as exc:
        logger.warning("Failed to transcode remote B-roll %s: %s", source_video.name, exc)
        return False


def _mux_remote_video_with_audio(remote_video: Path, audio_path: Path, output_path: Path) -> bool:
    """Standardize a remote FreeVideo CEO clip to 1080x1920 30fps and mux with mastered audio."""
    if not remote_video.exists() or remote_video.stat().st_size == 0:
        return False
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    duration = _get_audio_duration(audio_path)
    cmd = [
        ffmpeg_exe, "-y",
        "-stream_loop", "-1",
        "-i", str(remote_video),
        "-i", str(audio_path),
        "-t", f"{duration:.2f}",
        "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,fps=30",
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-b:v", "4500k",
        "-c:a", "aac",
        "-b:a", "192k",
        "-shortest",
        str(output_path),
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return res.returncode == 0 and output_path.exists() and output_path.stat().st_size > 1000
    except Exception as exc:
        logger.warning("Failed to mux remote FreeVideo clip %s: %s", remote_video.name, exc)
        return False


async def _generate_echomimic_video(
    image_path: Path,
    audio_path: Path,
    output_path: Path,
    space_name: str = ECHOMIMIC_DEFAULT_SPACE,
    timeout_sec: float = 90.0
) -> bool:
    """
    Call EchoMimic Hugging Face Space to generate an audio-synchronized photorealistic video.
    """
    logger.info("Attempting EchoMimic audio-driven neural video diffusion via Space '%s'...", space_name)

    def _sync_echomimic():
        client = Client(space_name, token=HF_TOKEN, verbose=False)
        result = client.predict(
            uploaded_img=handle_file(str(image_path)),
            uploaded_audio=handle_file(str(audio_path)),
            width=512,
            height=512,
            length=1200,
            seed=420,
            facemask_dilation_ratio=0.1,
            facecrop_dilation_ratio=0.5,
            context_frames=12,
            context_overlap=3,
            cfg=2.5,
            steps=25,
            sample_rate=16000,
            fps=24,
            device="cuda",
            api_name="/generate_video"
        )
        return result

    try:
        loop = asyncio.get_running_loop()
        res_video = await asyncio.wait_for(loop.run_in_executor(None, _sync_echomimic), timeout=timeout_sec)
        if res_video and Path(res_video).exists() and Path(res_video).stat().st_size > 5000:
            ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
            # Transcode to 1080x1920 30fps vertical format
            cmd = [
                ffmpeg_exe, "-y",
                "-i", str(res_video),
                "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920",
                "-r", "30",
                "-c:v", "libx264",
                "-pix_fmt", "yuv420p",
                "-b:v", "4500k",
                str(output_path)
            ]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            logger.info("EchoMimic neural video successfully generated: %s (%d bytes)", output_path.name, output_path.stat().st_size)
            return True
    except asyncio.TimeoutError:
        logger.warning("EchoMimic Hugging Face Space timed out after %ds (queue busy)", timeout_sec)
    except Exception as e:
        logger.warning("EchoMimic video generation failed: %s", e)

    return False


def _render_archival_loop_video(
    video_loop_path: Path,
    audio_path: Path,
    output_path: Path
) -> bool:
    """
    Loop real archival 4K/HD keynote footage of the CEO walking/talking on stage
    for the exact duration of the audio, and mux with the cloned speech track.
    """
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    duration = _get_audio_duration(audio_path)
    logger.info("Muxing real archival keynote footage for %s (%.1fs duration)...", video_loop_path.name, duration)

    cmd = [
        ffmpeg_exe, "-y",
        "-stream_loop", "-1",
        "-i", str(video_loop_path),
        "-i", str(audio_path),
        "-t", f"{duration:.2f}",
        "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-b:v", "4500k",
        "-c:a", "aac",
        "-b:a", "192k",
        str(output_path)
    ]
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        if output_path.exists() and output_path.stat().st_size > 10000:
            logger.info("Archival keynote video successfully rendered: %s", output_path.name)
            return True
    except Exception as e:
        logger.warning("Archival keynote video rendering failed: %s", e)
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
            spoken_script=brief.get("hook_narration", "") + " " + body
        )
        if not base_presenter_path.exists() or base_presenter_path.stat().st_size < 10000:
            return False

        # 2. Extract B-roll clip for Scene 2 (6.0s duration):
        #    Try optional remote FreeVideo ONLY when configured; otherwise use Pexels/Procedural.
        keywords = extract_broll_keywords(f"{headline} {body}")
        broll_ready = False
        try:
            from src import freevideo_client
            if freevideo_client.is_configured():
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
            get_or_create_broll_clip(theme=style, keywords=keywords, output_path=broll_clip_path, duration=6.0)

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
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-preset", "veryfast",
            "-b:v", "4000k",
            "-c:a", "aac",
            "-b:a", "192k",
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
    Main entry point for generating the CEO Presenter Reel.
    Cascades through:
    1. Tier 1: Real Archival Keynote Video Footage (if available in storage/assets/personas/videos/)
    2. Tier 1.5 (Optional): Remote FreeVideo GPU Server (ONLY when FREEVIDEO_URL + FREEVIDEO_TOKEN configured)
    3. Tier 2: Local Multi-Scene Dynamic Storyboard with Real/FreeVideo/Procedural B-Roll & Visual Themes
    4. Tier 3: Audio-Driven Neural Video Diffusion via EchoMimic
    5. Tier 4: Local FullBodyKeynotePresenter Classic Fallback
    """
    output_video_path.parent.mkdir(parents=True, exist_ok=True)
    ceo_id = persona.get("id", "sundar_pichai")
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

    # Tier 1: Check for real archival video loop
    archival_video = VIDEOS_DIR / f"{ceo_id}_keynote_loop.mp4"
    if archival_video.exists() and archival_video.stat().st_size > 50000:
        success = _render_archival_loop_video(archival_video, audio_path, output_video_path)
        if success and output_video_path.exists() and output_video_path.stat().st_size > 10000:
            return output_video_path

    # Tier 1.5 (Optional): Remote FreeVideo CEO generator (ONLY when configured & reachable)
    if prefer_ai_diffusion:
        try:
            from src import freevideo_client
            if freevideo_client.is_configured():
                logger.info("Attempting Tier-1.5 FreeVideo remote CEO clip generation for %s...", ceo_id)
                candidate_images = [
                    FULLBODY_DIR / f"{ceo_id}_stage_center.png",
                    FULLBODY_DIR / f"{ceo_id}_stage_center.jpg",
                    PERSONAS_DIR / f"{ceo_id}.png",
                    PERSONAS_DIR / persona.get("avatar_file", "sundar_pichai.png"),
                ]
                source_image = next((p for p in candidate_images if p.exists() and p.stat().st_size > 2000), None)
                clip_seconds = max(4, min(15, int(round(_get_audio_duration(audio_path)))))
                fv_prompt = freevideo_client.build_freevideo_ceo_prompt(
                    brief=brief,
                    persona=persona,
                    has_audio_ref=True,
                    seconds=clip_seconds,
                )
                raw_fv_path = output_video_path.with_name(f"temp_fv_ceo_{output_video_path.stem}.mp4")
                try:
                    loop = asyncio.get_running_loop()
                    fv_ok = await loop.run_in_executor(
                        None,
                        lambda: freevideo_client.generate_freevideo_clip(
                            fv_prompt,
                            raw_fv_path,
                            aspect="9:16",
                            seconds=clip_seconds,
                            ref_image=source_image,
                            ref_audio=audio_path,
                        ),
                    )
                    if fv_ok and raw_fv_path.exists() and raw_fv_path.stat().st_size > 1000:
                        if _mux_remote_video_with_audio(raw_fv_path, audio_path, output_video_path):
                            logger.info("Tier-1.5 FreeVideo CEO reel generated: %s", output_video_path.name)
                            return output_video_path
                finally:
                    raw_fv_path.unlink(missing_ok=True)
        except Exception as fv_err:
            logger.warning(
                "Tier-1.5 FreeVideo generation unavailable (%s); falling back to local Multi-Scene engine.",
                fv_err,
            )

    # Tier 2: Multi-Scene Dynamic Storyboard (The 3-Second Retention Rule)
    try:
        logger.info("Assembling dynamic multi-scene reel for %s (Theme: %s)...", ceo_id, brief.get("style", "keynote"))
        success = _render_multi_scene_reel(persona, audio_path, output_video_path, brief)
        if success and output_video_path.exists() and output_video_path.stat().st_size > 10000:
            return output_video_path
    except Exception as multi_err:
        logger.warning("Multi-scene reel rendering failed: %s; proceeding down cascade.", multi_err)

    # Tier 3: Audio-Driven Neural Video Diffusion via EchoMimic
    if prefer_ai_diffusion:
        candidate_images = [
            FULLBODY_DIR / f"{ceo_id}_stage_center.png",
            FULLBODY_DIR / f"{ceo_id}_stage_center.jpg",
            PERSONAS_DIR / f"{ceo_id}.png",
            PERSONAS_DIR / persona.get("avatar_file", "sundar_pichai.png")
        ]
        source_image = next((p for p in candidate_images if p.exists() and p.stat().st_size > 2000), None)
        if source_image:
            success = await _generate_echomimic_video(
                image_path=source_image,
                audio_path=audio_path,
                output_path=output_video_path,
                timeout_sec=50.0
            )
            if success and output_video_path.exists() and output_video_path.stat().st_size > 10000:
                return output_video_path

    # Tier 4: Classic FullBodyKeynotePresenter Fallback
    logger.info("Falling back to local FullBodyKeynotePresenter engine for %s...", ceo_id)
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
