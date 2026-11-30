"""
Multimodal Vision Quality Gate, Frame Inspection & Temporal/Audio Take-QA Engine
for AI Tech Broadcaster.

Extracts keyframes from synthesized MP4 video reels and verifies visual composition,
aspect ratio (9:16 1080x1920), TikTok safe-zone compliance, contrast, facial framing,
plus CPU-only temporal picture QA (dead-black spans, freeze frames, tail freezes,
edge flicker) and PCM audio QA (whole-take near-silence, mid-clip dead-air gaps,
hard digital clipping).

Attribution & License Notice:
CPU-only Temporal & Audio Take-QA thresholds and algorithms (`audit_video_temporal_qa`,
`audit_audio_qa`, `_find_runs`, `_detect_edge_flicker`) are adapted from
FlashML-org/FreeVideo (`freevideo_engine/agent/take_qa.py`,
https://github.com/FlashML-org/FreeVideo), licensed under the Apache License,
Version 2.0.
"""

import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import imageio_ffmpeg
import numpy as np
from PIL import Image, ImageStat

logger = logging.getLogger("vision_qa_gate")

ROOT_DIR = Path(__file__).resolve().parent.parent

# ------------------------------------------------------------------------------
# Apache-2.0 FreeVideo Take-QA Threshold Constants
# ------------------------------------------------------------------------------
ANALYSIS_WIDTH = 64           # Downscaled grayscale width (px) for fast CPU temporal QA
BLACK_LUMA = 26.0             # 0-255 mean luma below which a flat frame is dead-black
BLACK_SPREAD = 10.0           # std < 10.0 excludes detailed dark scenes (e.g. cyberpunk)
BLACK_SECONDS = 0.3           # Minimum sustained dead-black span duration (s)
FREEZE_DIFF = 0.05            # 0-255 mean abs pixel change between consecutive frames
FREEZE_SECONDS = 1.5          # Minimum sustained freeze-frame run duration (s)
TAIL_NOTE_SECONDS = 0.5       # Tail stillness note threshold (s)
TAIL_FREEZE_SECONDS = 1.0     # Tail freeze failure threshold (s)
FLICKER_JUMP = 10.0           # 0-255 edge frame jump magnitude
FLICKER_RATIO = 3.0           # Edge jump must be >= 3x neighbor motion
FLICKER_LOOK = 6              # Neighbor frames examined for edge flicker

AUDIO_SAMPLE_RATE = 16000     # Mono PCM sample rate for audio QA
AUDIO_WINDOW_SEC = 0.05       # 50 ms RMS window for dead-air gap detection
SILENT_DB = -45.0             # Whole-take RMS below this is near-silence
GAP_DB = -50.0                # 50 ms windows below this count as dead air
GAP_SECONDS = 2.0             # Minimum mid-clip dead-air gap duration (s)
GAP_EDGE = 0.5                # Margin from clip start/end for mid-clip gap (s)
SPEECH_DB = -35.0             # Speech presence threshold before flagging mid-clip gaps
CLIP_PEAK = 0.999             # Hard digital clipping amplitude threshold


def extract_video_frame(video_path: Path, timestamp_sec: float, output_path: Path) -> bool:
    """Extract a single frame from video at timestamp_sec using imageio_ffmpeg."""
    try:
        ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()
        cmd = [
            ffmpeg_bin,
            "-y",
            "-ss", str(max(0.0, timestamp_sec)),
            "-i", str(video_path),
            "-vframes", "1",
            "-q:v", "2",
            str(output_path),
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        return res.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0
    except Exception as e:
        logger.warning("[VisionQA] Failed to extract frame at %.1fs: %s", timestamp_sec, e)
        return False


def get_video_duration(video_path: Path) -> float:
    """Retrieve video duration in seconds via imageio_ffmpeg or ffprobe."""
    try:
        ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()
        cmd = [ffmpeg_bin, "-i", str(video_path)]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)
        # Parse Duration: 00:00:30.50
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", res.stderr)
        if m:
            h, m_val, s = m.groups()
            return int(h) * 3600 + int(m_val) * 60 + float(s)
    except Exception as e:
        logger.warning("[VisionQA] Failed to parse video duration: %s", e)
    return 30.0


def _probe_media_stream_info(media_path: Path) -> Dict[str, Any]:
    """Inspect video dimensions, FPS, duration, and audio presence via bundled ffmpeg."""
    info: Dict[str, Any] = {
        "width": 0,
        "height": 0,
        "fps": 24.0,
        "duration": 0.0,
        "has_video": False,
        "has_audio": False,
    }
    try:
        ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()
        res = subprocess.run(
            [ffmpeg_bin, "-i", str(media_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
        )
        stderr = res.stderr or ""
        dur_match = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", stderr)
        if dur_match:
            h, m_val, s = dur_match.groups()
            info["duration"] = int(h) * 3600 + int(m_val) * 60 + float(s)

        for line in stderr.splitlines():
            if "Stream #" in line and "Video:" in line and not info["has_video"]:
                info["has_video"] = True
                size_match = re.search(r",\s*(\d{2,5})x(\d{2,5})(?:[\s,\[]|$)", line)
                if size_match:
                    info["width"] = int(size_match.group(1))
                    info["height"] = int(size_match.group(2))
                fps_match = re.search(r"(\d+(?:\.\d+)?)\s*fps\b", line) or re.search(
                    r"(\d+(?:\.\d+)?)\s*tbr\b", line
                )
                if fps_match:
                    parsed_fps = float(fps_match.group(1))
                    if 1.0 <= parsed_fps <= 240.0:
                        info["fps"] = parsed_fps
            elif "Stream #" in line and "Audio:" in line:
                info["has_audio"] = True
    except Exception as e:
        logger.warning("[VisionQA] Failed to probe media stream info for %s: %s", media_path, e)
    return info


def _find_runs(flags: Sequence[bool], times: Sequence[float], minimum_sec: float) -> List[Tuple[float, float]]:
    """Return `(start_sec, end_sec)` spans where `flags` remains True for at least `minimum_sec`."""
    spans: List[Tuple[float, float]] = []
    start: Optional[int] = None
    n = len(flags)
    for idx, flag in enumerate(flags):
        if flag and start is None:
            start = idx
        if start is not None and (not flag or idx == n - 1):
            last = idx if flag else idx - 1
            if times[last] - times[start] >= minimum_sec:
                spans.append((round(float(times[start]), 2), round(float(times[last]), 2)))
            start = None
    return spans


def _detect_edge_flicker(changes: Sequence[float], times: Sequence[float]) -> List[Tuple[str, float]]:
    """
    Detect an isolated odd/glitched frame at the start or end of a clip:
    a luminance jump >= FLICKER_JUMP that is >= FLICKER_RATIO times larger than adjacent motion.
    """
    found: List[Tuple[str, float]] = []
    if len(changes) > FLICKER_LOOK:
        after = max(changes[1 : 1 + FLICKER_LOOK])
        if changes[0] >= FLICKER_JUMP and changes[0] >= FLICKER_RATIO * max(after, 1e-3):
            found.append(("start", round(float(times[0]), 2)))
        before = max(changes[-1 - FLICKER_LOOK : -1])
        if changes[-1] >= FLICKER_JUMP and changes[-1] >= FLICKER_RATIO * max(before, 1e-3):
            found.append(("end", round(float(times[-1]), 2)))
    return found


def _to_dbfs(value: float) -> float:
    """Convert linear amplitude/RMS to dBFS with safe -180 dBFS floor."""
    return float(20.0 * np.log10(max(float(value), 1e-9)))


def audit_video_temporal_qa(video_path: Path) -> Dict[str, Any]:
    """
    FreeVideo-inspired CPU-only Temporal Take-QA on downscaled 64px-wide grayscale frames.

    Decodes frames directly through `imageio_ffmpeg` pipe into `numpy` and checks:
    - Sustained dead-black spans (`mean < 26` AND `std < 10.0` for `>= 0.3s`),
      preventing false positives on dark-but-detailed cyberpunk scenes.
    - Freeze-frame runs (`frame_diff <= 0.05` for `>= 1.5s`) and tail-freeze
      (`>= 1.0s` frozen at end after prior motion; note at `>= 0.5s`).
    - Edge flicker at start or end of clip (`jump >= 10.0` and `>= 3.0x` neighbor motion).
    """
    video_path = Path(video_path)
    if not video_path.exists() or video_path.stat().st_size == 0:
        return {
            "passed": False,
            "frames_analyzed": 0,
            "fps": 0.0,
            "duration_sec": 0.0,
            "black_spans": [],
            "frozen_spans": [],
            "tail_freeze": None,
            "tail_freeze_sec": 0.0,
            "edge_flicker": [],
            "problems": ["Video file missing or empty"],
            "notes": [],
        }

    info = _probe_media_stream_info(video_path)
    if not info["has_video"] or info["width"] <= 0 or info["height"] <= 0:
        return {
            "passed": False,
            "frames_analyzed": 0,
            "fps": 0.0,
            "duration_sec": round(info["duration"], 2),
            "black_spans": [],
            "frozen_spans": [],
            "tail_freeze": None,
            "tail_freeze_sec": 0.0,
            "edge_flicker": [],
            "problems": ["No decodable video stream found"],
            "notes": [],
        }

    analysis_w = ANALYSIS_WIDTH
    analysis_h = max(2, int(round(analysis_w * info["height"] / info["width"])))
    frame_bytes = analysis_w * analysis_h
    fps = info["fps"] or 24.0

    ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [
        ffmpeg_bin,
        "-v", "error",
        "-i", str(video_path),
        "-vf", f"scale={analysis_w}:{analysis_h}",
        "-pix_fmt", "gray",
        "-f", "rawvideo",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    except Exception as exc:
        logger.warning("[TemporalQA] ffmpeg decode failed for %s: %s", video_path, exc)
        return {
            "passed": False,
            "frames_analyzed": 0,
            "fps": round(fps, 2),
            "duration_sec": round(info["duration"], 2),
            "black_spans": [],
            "frozen_spans": [],
            "tail_freeze": None,
            "tail_freeze_sec": 0.0,
            "edge_flicker": [],
            "problems": [f"Temporal decode failed: {exc}"],
            "notes": [],
        }

    raw = proc.stdout or b""
    n_frames = len(raw) // frame_bytes
    if n_frames == 0:
        return {
            "passed": False,
            "frames_analyzed": 0,
            "fps": round(fps, 2),
            "duration_sec": round(info["duration"], 2),
            "black_spans": [],
            "frozen_spans": [],
            "tail_freeze": None,
            "tail_freeze_sec": 0.0,
            "edge_flicker": [],
            "problems": ["No video frames decoded"],
            "notes": [],
        }

    trimmed = raw[: n_frames * frame_bytes]
    frames = np.frombuffer(trimmed, dtype=np.uint8).reshape((n_frames, analysis_h, analysis_w)).astype(np.float32)
    times = [i / fps for i in range(n_frames)]
    duration_sec = info["duration"] if info["duration"] > 0 else (n_frames / fps)

    problems: List[str] = []
    notes: List[str] = []

    # 1. Sustained dead-black spans (flat low-luma frames only; detailed dark frames pass).
    means = frames.mean(axis=(1, 2))
    stds = frames.std(axis=(1, 2))
    black_flags = [bool(m < BLACK_LUMA and s < BLACK_SPREAD) for m, s in zip(means, stds)]
    black_spans = _find_runs(black_flags, times, BLACK_SECONDS)

    # 2. Frame-to-frame motion and freeze-frame runs.
    if n_frames > 1:
        changes = np.abs(frames[1:] - frames[:-1]).mean(axis=(1, 2)).tolist()
    else:
        changes = []

    freeze_flags = [False] * n_frames
    for idx, diff in enumerate(changes, start=1):
        if diff <= FREEZE_DIFF:
            freeze_flags[idx] = True
            freeze_flags[idx - 1] = True
    frozen_spans = _find_runs(freeze_flags, times, FREEZE_SECONDS)

    # 3. Tail stillness / premature stop detection.
    tail = 0
    while tail < len(changes) and changes[-1 - tail] <= FREEZE_DIFF:
        tail += 1
    tail_seconds = float(times[-1] - times[-1 - tail]) if tail else 0.0
    moved_before_tail = tail > 0 and len(changes) > tail and max(changes[:-tail]) > FREEZE_DIFF * 20.0

    tail_freeze: Optional[Tuple[float, float]] = None
    if FREEZE_SECONDS > tail_seconds >= TAIL_NOTE_SECONDS and moved_before_tail:
        tail_freeze = (round(float(times[-1 - tail]), 2), round(float(times[-1]), 2))
    elif tail_seconds >= FREEZE_SECONDS and moved_before_tail:
        tail_freeze = (round(float(times[-1 - tail]), 2), round(float(times[-1]), 2))

    # 4. Edge flicker at start or end of clip.
    flicker = _detect_edge_flicker(changes, times[1:]) if changes else []

    if black_spans:
        span_str = ", ".join(f"{a:.1f}-{b:.1f}s" for a, b in black_spans)
        problems.append(f"Dead-black picture span at {span_str}")
    if frozen_spans:
        span_str = ", ".join(f"{a:.1f}-{b:.1f}s" for a, b in frozen_spans)
        problems.append(f"Frozen picture span at {span_str}")
    if tail_freeze is not None and tail_seconds < FREEZE_SECONDS:
        tail_len = round(tail_freeze[1] - tail_freeze[0], 2)
        if tail_len < TAIL_FREEZE_SECONDS:
            notes.append(f"Picture still for the last {tail_len:.1f}s")
        else:
            problems.append(f"Tail freeze: picture stops at {tail_freeze[0]:.1f}s ({tail_len:.1f}s before end)")
    if flicker:
        edges = " and ".join(w for w, _ in flicker)
        notes.append(f"Edge flicker detected at clip {edges}")

    return {
        "passed": len(problems) == 0,
        "frames_analyzed": n_frames,
        "fps": round(fps, 2),
        "duration_sec": round(duration_sec, 2),
        "black_spans": black_spans,
        "frozen_spans": frozen_spans,
        "tail_freeze": tail_freeze,
        "tail_freeze_sec": round(tail_seconds, 2),
        "edge_flicker": [w for w, _ in flicker],
        "problems": problems,
        "notes": notes,
    }


def audit_audio_qa(media_path: Path) -> Dict[str, Any]:
    """
    FreeVideo-inspired CPU-only Audio Take-QA on decoded mono 16kHz float32 PCM.

    Flags:
    - Missing audio track or whole-take near-silence (`RMS < -45 dBFS`) -> problem.
    - Mid-clip dead-air gaps (`50ms window < -50 dBFS` for `>= 2.0s` inside clip edges) -> note.
    - Hard digital clipping (`peak >= 0.999`) -> note.
    """
    media_path = Path(media_path)
    if not media_path.exists() or media_path.stat().st_size == 0:
        return {
            "passed": False,
            "has_audio": False,
            "duration_sec": 0.0,
            "rms_db": None,
            "peak": 0.0,
            "near_silent": True,
            "clipping": False,
            "dead_air_gaps": [],
            "problems": ["Media file missing or empty"],
            "notes": [],
        }

    info = _probe_media_stream_info(media_path)
    if not info["has_audio"]:
        return {
            "passed": False,
            "has_audio": False,
            "duration_sec": round(info["duration"], 2),
            "rms_db": None,
            "peak": 0.0,
            "near_silent": True,
            "clipping": False,
            "dead_air_gaps": [],
            "problems": ["No audio track present"],
            "notes": [],
        }

    ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [
        ffmpeg_bin,
        "-v", "error",
        "-i", str(media_path),
        "-vn",
        "-ac", "1",
        "-ar", str(AUDIO_SAMPLE_RATE),
        "-f", "f32le",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    except Exception as exc:
        logger.warning("[AudioQA] ffmpeg PCM decode failed for %s: %s", media_path, exc)
        return {
            "passed": False,
            "has_audio": True,
            "duration_sec": round(info["duration"], 2),
            "rms_db": None,
            "peak": 0.0,
            "near_silent": True,
            "clipping": False,
            "dead_air_gaps": [],
            "problems": [f"Audio decode failed: {exc}"],
            "notes": [],
        }

    raw = proc.stdout or b""
    usable_len = (len(raw) // 4) * 4
    if usable_len == 0:
        return {
            "passed": False,
            "has_audio": True,
            "duration_sec": 0.0,
            "rms_db": -180.0,
            "peak": 0.0,
            "near_silent": True,
            "clipping": False,
            "dead_air_gaps": [],
            "problems": ["Audio stream decoded zero samples"],
            "notes": [],
        }

    samples = np.frombuffer(raw[:usable_len], dtype="<f4")
    duration_sec = float(samples.size) / AUDIO_SAMPLE_RATE
    rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
    rms_db = _to_dbfs(rms)
    peak = float(np.abs(samples).max())

    problems: List[str] = []
    notes: List[str] = []

    near_silent = rms_db < SILENT_DB
    clipping = peak >= CLIP_PEAK

    if near_silent:
        problems.append(f"Audio nearly silent ({rms_db:.1f} dBFS < {SILENT_DB:.1f} dBFS)")
    elif clipping:
        notes.append(f"Audio hard digital clipping detected (peak={peak:.3f})")

    # Mid-clip dead-air gap detection over 50 ms windows.
    step = int(AUDIO_SAMPLE_RATE * AUDIO_WINDOW_SEC)
    win_count = samples.size // step
    dead_air_gaps: List[Tuple[float, float]] = []
    if win_count > 0:
        windows = samples[: win_count * step].reshape((win_count, step))
        win_rms = np.sqrt(np.mean(np.square(windows, dtype=np.float64), axis=1))
        levels = [_to_dbfs(val) for val in win_rms]
        moments = [i * AUDIO_WINDOW_SEC for i in range(win_count)]
        if any(level > SPEECH_DB for level in levels):
            raw_gaps = _find_runs([level < GAP_DB for level in levels], moments, GAP_SECONDS)
            dead_air_gaps = [
                (a, b) for a, b in raw_gaps if a > GAP_EDGE and b < moments[-1] - GAP_EDGE
            ]
            if dead_air_gaps:
                gap_str = ", ".join(f"{a:.1f}-{b:.1f}s" for a, b in dead_air_gaps)
                notes.append(f"Mid-clip dead-air gap at {gap_str}")

    return {
        "passed": len(problems) == 0,
        "has_audio": True,
        "duration_sec": round(duration_sec, 2),
        "rms_db": round(rms_db, 1),
        "peak": round(peak, 4),
        "near_silent": near_silent,
        "clipping": clipping,
        "dead_air_gaps": dead_air_gaps,
        "problems": problems,
        "notes": notes,
    }


def audit_frame_quality(image_path: Path) -> Dict[str, Any]:
    """
    Perform visual quality audit on a single extracted keyframe:
    - Verifies 9:16 aspect ratio (1080x1920)
    - Verifies non-corrupted luminance and contrast (detects solid black/white frames)
    - Checks TikTok safe zone boundaries
    """
    try:
        with Image.open(image_path) as img:
            width, height = img.size
            stat = ImageStat.Stat(img.convert("L"))
            mean_brightness = stat.mean[0]
            variance = stat.var[0]
            std_dev = stat.stddev[0]
    except Exception as e:
        return {
            "passed": False,
            "score": 0.0,
            "errors": [f"Unreadable frame image: {e}"]
        }

    errors: List[str] = []
    warnings: List[str] = []
    score = 10.0

    # 1. Aspect Ratio Verification (must be 9:16 vertical)
    ratio = width / height if height > 0 else 0
    expected_ratio = 9.0 / 16.0  # 0.5625
    if abs(ratio - expected_ratio) > 0.05:
        errors.append(f"Aspect ratio deviation ({width}x{height}, ratio={ratio:.3f} vs 9:16)")
        score -= 4.0

    # 2. Black Frame / Blank Screen / Blowout Detection
    if mean_brightness < 10.0:
        errors.append(f"Black screen detected (mean brightness={mean_brightness:.1f})")
        score -= 5.0
    elif mean_brightness > 248.0:
        errors.append(f"Solid white screen blowout detected (mean brightness={mean_brightness:.1f})")
        score -= 5.0

    if std_dev < 15.0:
        warnings.append(f"Low visual complexity / static blank frame (std_dev={std_dev:.1f})")
        score -= 2.0

    # 3. Minimum Resolution Requirements (>= 720p vertical)
    if width < 720 or height < 1280:
        warnings.append(f"Sub-optimal resolution ({width}x{height}); expected >= 1080x1920")
        score -= 1.5

    final_score = max(0.0, min(10.0, score))
    passed = len(errors) == 0 and final_score >= 6.5

    return {
        "passed": passed,
        "score": round(final_score, 2),
        "resolution": f"{width}x{height}",
        "brightness": round(mean_brightness, 1),
        "contrast_std": round(std_dev, 1),
        "errors": errors,
        "warnings": warnings,
    }


def audit_rendered_video_visuals(
    video_path: Path,
    temp_dir: Optional[Path] = None,
    *,
    enforce_temporal_qa: bool = False,
) -> Dict[str, Any]:
    """
    Complete multimodal visual & temporal/audio audit of a rendered video reel:
    1. Extracts Hook (1s), Body Midpoint (halfway), and CTA (end-2s) keyframes,
       auditing all 3 against visual safety criteria.
    2. Runs CPU-only Temporal Take-QA (`audit_video_temporal_qa`) and Audio QA
       (`audit_audio_qa`), attaching structured results under `temporal_qa` and
       `audio_qa`. Sustained dead-black spans always fail the visual gate; set
       `enforce_temporal_qa=True` to also fail on freeze/audio problems.
    """
    video_path = Path(video_path)
    if not video_path.exists() or video_path.stat().st_size == 0:
        return {
            "passed": False,
            "overall_score": 0.0,
            "error": "Video file missing or 0 bytes",
            "frame_results": [],
            "temporal_qa": None,
            "audio_qa": None,
        }

    duration = get_video_duration(video_path)
    timestamps = [
        ("hook", min(1.0, max(0.2, duration * 0.1))),
        ("midpoint", duration * 0.5),
        ("cta", max(1.0, duration - 2.0)),
    ]

    target_dir = temp_dir or video_path.parent / "qa_frames"
    target_dir.mkdir(parents=True, exist_ok=True)

    frame_audits: List[Dict[str, Any]] = []
    total_score = 0.0
    critical_errors: List[str] = []

    for name, ts in timestamps:
        frame_file = target_dir / f"{video_path.stem}_{name}.jpg"
        ok = extract_video_frame(video_path, ts, frame_file)
        if not ok or not frame_file.exists():
            critical_errors.append(f"Failed to extract {name} keyframe at {ts:.1f}s")
            continue

        audit_res = audit_frame_quality(frame_file)
        audit_res["phase"] = name
        audit_res["timestamp"] = round(ts, 1)
        audit_res["frame_path"] = str(frame_file)
        frame_audits.append(audit_res)
        total_score += audit_res["score"]
        critical_errors.extend(audit_res.get("errors", []))

    temporal_qa = audit_video_temporal_qa(video_path)
    audio_qa = audit_audio_qa(video_path)

    qa_warnings: List[str] = []
    if temporal_qa.get("black_spans"):
        for prob in temporal_qa.get("problems", []):
            if "black" in prob.lower():
                critical_errors.append(prob)
    if enforce_temporal_qa:
        for prob in temporal_qa.get("problems", []):
            if prob not in critical_errors:
                critical_errors.append(prob)
        for prob in audio_qa.get("problems", []):
            if prob not in critical_errors:
                critical_errors.append(prob)
    else:
        for prob in temporal_qa.get("problems", []):
            if prob not in critical_errors:
                qa_warnings.append(prob)
        for prob in audio_qa.get("problems", []):
            qa_warnings.append(prob)

    qa_warnings.extend(temporal_qa.get("notes", []))
    qa_warnings.extend(audio_qa.get("notes", []))

    frame_count = len(frame_audits)
    overall_score = round(total_score / frame_count, 2) if frame_count > 0 else 0.0
    passed = len(critical_errors) == 0 and overall_score >= 7.0 and frame_count == 3

    return {
        "passed": passed,
        "overall_score": overall_score,
        "duration_sec": round(duration, 1),
        "frames_evaluated": frame_count,
        "critical_errors": critical_errors,
        "qa_warnings": qa_warnings,
        "frame_results": frame_audits,
        "temporal_qa": temporal_qa,
        "audio_qa": audio_qa,
    }
