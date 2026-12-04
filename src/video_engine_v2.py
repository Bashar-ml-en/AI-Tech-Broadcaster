"""
Reel renderer v2: a free Remotion (React) renderer for Era of AI reels.

The v1 engine (ffmpeg + PIL, `src/video_synthesizer.py`) stays the default and the
fallback. This module turns a reel brief plus its narration audio into a props JSON
for `video/remotion` and renders it with `npx remotion render`.

Contract
  * `render_reel_v2(brief, audio_path, out_path) -> Optional[str]` never raises: any
    problem (no Node, no node_modules, timeout, render error, narration too long)
    returns None so the caller falls back to v1.
  * Grounding: every number shown on screen is copied verbatim from the brief's own
    text. `build_reel_props` never computes, rounds or derives a figure, and the
    stat card is only scheduled when the brief itself contains numbers. The
    templates do not animate numbers (no count-up), so no in-between value is drawn.
  * The AI-made label is always on screen.
  * Nothing here publishes anything.

Engine selection (`VIDEO_ENGINE`): `v1` (default), `v2`, or `ab` (Thompson-sampled
through `src/experiments.py` on dimension `video_engine`; uniform until there is data).
The pipeline stores the engine actually used in `brief["video_engine"]`, which
`experiments.record_post_variants` records.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

logger = logging.getLogger("video_engine_v2")

ROOT_DIR = Path(__file__).resolve().parent.parent
REMOTION_DIR = ROOT_DIR / "video" / "remotion"
COMPOSITION_ID = "ReelV2"

FPS = 30
WIDTH, HEIGHT = 1080, 1920
MIN_SECONDS = 20.0
MAX_SECONDS = 45.0
HOOK_FRAMES = 45            # first 1.5 s: big bold title
CTA_MIN_FRAMES = int(3.5 * FPS)
CTA_MAX_FRAMES = int(6.0 * FPS)  # short narration padded to 20 s: stretch the middle, not the end card
TAIL_SECONDS = 1.2          # breathing room after the narration ends
HANDLE = "@Eraof_Ai"
AI_LABEL = "AI-generated video · facts from the official source"
DEFAULT_TIMEOUT_S = 600
ENGINES = ("v1", "v2")

# A number token as written in the source: optional currency, digits with , or .
# separators, optional unit. Matched case-insensitively.
_NUM = r"[$€£]?\d+(?:[.,]\d+)*"
_UNIT = (r"(?:\s?(?:%|×|x(?![a-z])|ms\b|s\b|seconds?\b|minutes?\b|hours?\b|k\b|m\b|b\b|bn\b|"
         r"thousand\b|million\b|billion\b|trillion\b|tokens?\b|params?\b|parameters?\b|gb\b|tb\b|"
         r"gw\b|mw\b|tflops\b|pflops\b|fps\b|languages?\b|points?\b|pp\b))?")
NUMBER_TOKEN = re.compile(rf"(?<![\w.]){_NUM}{_UNIT}", re.IGNORECASE)
DIGITS = re.compile(r"\d+(?:[.,]\d+)*")


# --------------------------------------------------------------------------- helpers

def _clean(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _shorten(text: str, limit: int) -> str:
    """Cut at a word boundary (never inside a number) and add an ellipsis."""
    text = _clean(text)
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(",;:-–— ")
    return f"{cut}…"


def brief_text(brief: Dict[str, Any]) -> str:
    """All brief text a reel may show or speak; the grounding reference for numbers."""
    keys = ("title", "headline", "hook_narration", "core_hook", "body_narration", "technical_mechanism",
            "engineering_implication", "proof_text", "benchmark_or_proof", "call_to_action",
            "forward_question", "send_line", "source_url")
    parts = [_clean(brief.get(k)) for k in keys]
    parts += [_clean(p) for p in (brief.get("on_screen_points") or []) if p]
    return " ".join(p for p in parts if p)


def numbers_in(text: str) -> List[str]:
    return DIGITS.findall(text or "")


def source_host(url: str) -> str:
    try:
        host = urlparse(url or "").netloc.lower()
    except Exception:
        return ""
    return host[4:] if host.startswith("www.") else host


def _is_stat(token: str, sentence: str, start: int) -> bool:
    """A figure worth a stat card: has a unit/currency, or is a large count. Not a
    version number ("Gemini 3.8") or a year."""
    tok = token.strip()
    has_unit = bool(re.search(r"[^\d.,\s]", tok))
    digits = re.sub(r"[^\d]", "", tok)
    if not has_unit:
        if re.fullmatch(r"(19|20)\d\d", digits):
            return False
        if "," not in tok and (not digits or int(digits) < 1000):
            return False
    # Preceded directly by a capitalised name ("GPT-5", "Llama 4"): a version, not a stat.
    before = sentence[:start].rstrip()
    if re.search(r"[A-Z][\w]*[- ]?$", sentence[:start]) and not has_unit:
        return False
    if before.endswith(("v", "V", "-")) and not has_unit:
        return False
    return True


def extract_stats(brief: Dict[str, Any], limit: int = 3) -> List[Dict[str, str]]:
    """[{value, label}] copied verbatim from the brief's proof text (then the other
    fields). Empty when the brief has no figures: the stat card is then skipped."""
    fields = [brief.get("proof_text"), brief.get("benchmark_or_proof"), brief.get("hook_narration"),
              brief.get("core_hook"), brief.get("technical_mechanism"), brief.get("engineering_implication"),
              brief.get("body_narration")]
    stats: List[Dict[str, str]] = []
    seen = set()
    for field in fields:
        text = _clean(field)
        if not text:
            continue
        for sentence in re.split(r"(?<=[.!?;])\s+", text):
            for m in NUMBER_TOKEN.finditer(sentence):
                value = m.group(0).strip()
                if value.lower() in seen or not _is_stat(value, sentence, m.start()):
                    continue
                seen.add(value.lower())
                stats.append({"value": value, "label": _stat_label(sentence, m.start(), m.end())})
                if len(stats) >= limit:
                    return stats
    return stats


def _stat_label(sentence: str, start: int, end: int, limit: int = 140) -> str:
    """The source sentence the figure comes from (shared by every figure in it),
    trimmed by whole words so no number is cut."""
    return _shorten(_clean(sentence).rstrip(".;"), limit)


def narration_parts(brief: Dict[str, Any]) -> List[Tuple[str, str]]:
    """(segment, text) in speaking order, mirroring `build_newsroom_script`."""
    hook = _clean(brief.get("hook_narration") or brief.get("core_hook"))
    body = _clean(brief.get("body_narration"))
    if not body:
        body = _clean(f"{_clean(brief.get('technical_mechanism'))} {_clean(brief.get('engineering_implication'))}")
    cta = _clean(brief.get("call_to_action") or brief.get("forward_question")) or "Follow Era of AI for daily AI updates."
    return [(seg, txt) for seg, txt in (("hook", hook), ("body", body), ("cta", cta)) if txt]


def _chunk_words(text: str, max_words: int = 4, max_chars: int = 24) -> List[str]:
    chunks: List[str] = []
    cur: List[str] = []
    for w in text.split():
        trial = " ".join(cur + [w])
        if cur and (len(cur) >= max_words or len(trial) > max_chars):
            chunks.append(" ".join(cur))
            cur = [w]
        else:
            cur.append(w)
        if re.search(r"[.!?;:,]$", w) and len(cur) >= 2:
            chunks.append(" ".join(cur))
            cur = []
    if cur:
        chunks.append(" ".join(cur))
    return chunks


def _weight(chunk: str) -> float:
    w = float(len(chunk)) + 2.0
    if re.search(r"[.!?]$", chunk):
        w += 9.0   # sentence pause
    elif re.search(r"[,;:]$", chunk):
        w += 4.0
    return w


def build_captions(parts: List[Tuple[str, str]], audio_seconds: float, lead: float = 0.12
                   ) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """Captions timed across the narration by spoken length (characters plus pauses).
    Returns (captions, {segment: start_ms})."""
    items: List[Tuple[str, str]] = []
    for seg, text in parts:
        items += [(seg, c) for c in _chunk_words(text)]
    if not items:
        return [], {}
    total_w = sum(_weight(c) for _, c in items)
    span = max(1.0, audio_seconds - lead - 0.1) * 1000.0
    t = lead * 1000.0
    caps: List[Dict[str, Any]] = []
    seg_start: Dict[str, int] = {}
    for seg, chunk in items:
        dur = span * _weight(chunk) / total_w
        seg_start.setdefault(seg, int(round(t)))
        caps.append({"text": chunk, "startMs": int(round(t)), "endMs": int(round(t + dur))})
        t += dur
    return caps, seg_start


def plan_scenes(total_frames: int, has_image: bool, has_stats: bool, cta_from: Optional[int]) -> List[Dict[str, Any]]:
    cta_start = total_frames - CTA_MIN_FRAMES
    if cta_from is not None:
        cta_start = min(cta_start, cta_from)
    cta_start = max(cta_start, total_frames - CTA_MAX_FRAMES)
    middle_kinds = (["source"] if has_image else []) + ["diagram"] + (["stat"] if has_stats else [])
    min_middle = 60 * len(middle_kinds)
    cta_start = max(cta_start, HOOK_FRAMES + min_middle)
    scenes = [{"kind": "hook", "from": 0, "duration": HOOK_FRAMES}]
    span = cta_start - HOOK_FRAMES
    start = HOOK_FRAMES
    for i, kind in enumerate(middle_kinds):
        end = HOOK_FRAMES + round(span * (i + 1) / len(middle_kinds))
        scenes.append({"kind": kind, "from": start, "duration": end - start})
        start = end
    scenes.append({"kind": "cta", "from": cta_start, "duration": total_frames - cta_start})
    return scenes


def build_reel_props(brief: Dict[str, Any], audio_seconds: float, audio_file: Optional[str] = "narration.mp3",
                     image_file: Optional[str] = None, image_credit: str = "") -> Dict[str, Any]:
    """Props for the ReelV2 composition. Raises ValueError when the narration does not fit 45 s."""
    if audio_seconds + 0.3 > MAX_SECONDS:
        raise ValueError(f"narration {audio_seconds:.1f}s is longer than the {MAX_SECONDS:.0f}s reel limit")
    seconds = min(MAX_SECONDS, max(MIN_SECONDS, audio_seconds + TAIL_SECONDS))
    total = int(math.ceil(seconds * FPS))

    title = _shorten(brief.get("title") or brief.get("headline") or "New from the lab", 110)
    hook = _clean(brief.get("hook_narration") or brief.get("core_hook"))
    raw_points = [p for p in (brief.get("on_screen_points") or []) if _clean(p)]
    if not raw_points:
        raw_points = [brief.get("technical_mechanism"), brief.get("engineering_implication")]
    points = [_shorten(p, 120) for p in raw_points if _clean(p)][:3] or [_shorten(hook or title, 120)]
    stats = extract_stats(brief)
    question = _shorten(brief.get("call_to_action") or brief.get("forward_question")
                        or "What would you build with this?", 160)

    parts = narration_parts(brief)
    captions, seg_start = build_captions(parts, audio_seconds)
    cta_from = None
    if "cta" in seg_start:
        cta_from = int(seg_start["cta"] / 1000.0 * FPS)
    scenes = plan_scenes(total, bool(image_file), bool(stats), cta_from)
    cta_ms = scenes[-1]["from"] / FPS * 1000.0
    # The CTA card shows the question itself; captions stop there to avoid doubling it.
    captions = [dict(c, endMs=int(min(c["endMs"], cta_ms))) for c in captions if c["startMs"] < cta_ms - 150]

    return {
        "version": 1,
        "fps": FPS,
        "width": WIDTH,
        "height": HEIGHT,
        "durationInFrames": total,
        "title": title,
        "hook": hook,
        "points": points,
        "stats": stats,
        "proofText": _clean(brief.get("proof_text") or brief.get("benchmark_or_proof")),
        "question": question,
        "sourceHost": source_host(brief.get("source_url") or ""),
        "sourceImage": image_file,
        "imageCredit": _clean(image_credit),
        "audio": audio_file,
        "captions": captions,
        "scenes": scenes,
        "handle": HANDLE,
        "aiLabel": AI_LABEL,
    }


def ungrounded_numbers(props: Dict[str, Any], brief: Dict[str, Any]) -> List[str]:
    """Numbers in the props' on-screen text that the brief does not contain (should be [])."""
    reference = set(numbers_in(brief_text(brief)))
    shown: List[str] = []
    for key in ("title", "hook", "proofText", "question", "imageCredit", "sourceHost", "handle", "aiLabel"):
        shown.append(str(props.get(key) or ""))
    shown += [str(p) for p in props.get("points") or []]
    for st in props.get("stats") or []:
        shown += [str(st.get("value")), str(st.get("label"))]
    shown += [str(c.get("text")) for c in props.get("captions") or []]
    return sorted({n for n in numbers_in(" ".join(shown)) if n not in reference})


# --------------------------------------------------------------------------- render

def remotion_available() -> bool:
    return bool(shutil.which("npx")) and (REMOTION_DIR / "node_modules" / "remotion").is_dir() \
        and (REMOTION_DIR / "node_modules" / "@remotion" / "cli").is_dir()


def _timeout() -> float:
    try:
        return float(os.getenv("VIDEO_V2_TIMEOUT_S", DEFAULT_TIMEOUT_S))
    except ValueError:
        return float(DEFAULT_TIMEOUT_S)


def _audio_seconds(audio_path: Path) -> float:
    from src.video_synthesizer import get_audio_duration
    return float(get_audio_duration(audio_path))


def _source_image(brief: Dict[str, Any], public_dir: Path) -> Tuple[Optional[str], str]:
    """Official hero image for the brief (cached, policy-filtered), or (None, "")."""
    explicit = brief.get("source_image_path")
    try:
        if explicit and Path(explicit).is_file():
            dest = public_dir / f"source{Path(explicit).suffix.lower() or '.png'}"
            shutil.copyfile(explicit, dest)
            return dest.name, _clean(brief.get("source_image_credit"))
        from src.source_visuals import load_source_visual
        img, credit = load_source_visual(brief)
        if img is None:
            return None, ""
        img.save(public_dir / "source.jpg", quality=92)
        return "source.jpg", credit
    except Exception as exc:  # noqa: BLE001
        logger.info("[VideoV2] no source image (%s)", exc)
        return None, ""


def _run(cmd: List[str], timeout: float) -> Tuple[int, str]:
    """Run in its own process group so a timeout kills node and Chrome too."""
    proc = subprocess.Popen(cmd, cwd=str(REMOTION_DIR), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, start_new_session=True)
    try:
        out, _ = proc.communicate(timeout=timeout)
        return proc.returncode, out or ""
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:  # noqa: BLE001
            proc.kill()
        proc.communicate()
        raise


def render_reel_v2(brief: Dict[str, Any], audio_path: Any, out_path: Any) -> Optional[str]:
    """Render a reel with Remotion. Returns the MP4 path, or None on any failure (caller falls back to v1)."""
    try:
        audio = Path(audio_path)
        out = Path(out_path)
        if not audio.is_file() or audio.stat().st_size < 1000:
            logger.warning("[VideoV2] narration audio missing: %s", audio)
            return None
        if not remotion_available():
            logger.warning("[VideoV2] Node/Remotion not installed in %s; falling back to v1.", REMOTION_DIR)
            return None
        with tempfile.TemporaryDirectory(prefix="era_v2_") as tmp:
            public_dir = Path(tmp) / "public"
            public_dir.mkdir()
            audio_name = f"narration{audio.suffix.lower() or '.mp3'}"
            shutil.copyfile(audio, public_dir / audio_name)
            image_name, credit = _source_image(brief, public_dir)
            props = build_reel_props(brief, _audio_seconds(audio), audio_name, image_name, credit)
            bad = ungrounded_numbers(props, brief)
            if bad:
                logger.error("[VideoV2] refusing to render numbers not in the brief: %s", bad)
                return None
            props_path = Path(tmp) / "props.json"
            props_path.write_text(json.dumps(props, ensure_ascii=False), encoding="utf-8")
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp_out = Path(tmp) / "reel.mp4"
            cmd = ["npx", "--no", "remotion", "render", "src/index.ts", COMPOSITION_ID, str(tmp_out),
                   f"--props={props_path}", f"--public-dir={public_dir}", "--log=error"]
            code, log = _run(cmd, _timeout())
            if code != 0 or not tmp_out.is_file() or tmp_out.stat().st_size < 10_000:
                logger.warning("[VideoV2] remotion render failed (exit %s): %s", code, log[-1500:])
                return None
            shutil.move(str(tmp_out), out)
        return str(out)
    except subprocess.TimeoutExpired:
        logger.warning("[VideoV2] remotion render timed out after %.0fs; falling back to v1.", _timeout())
        return None
    except Exception as exc:  # noqa: BLE001 - v2 must never break the reel
        logger.warning("[VideoV2] render failed (%s); falling back to v1.", exc)
        return None


# --------------------------------------------------------------------------- engine selection

def choose_video_engine(rng: Any = None) -> str:
    """`VIDEO_ENGINE`: v1 (default) | v2 | ab (experiment arm on dimension `video_engine`)."""
    mode = (os.getenv("VIDEO_ENGINE") or "v1").strip().lower()
    if mode in ENGINES:
        return mode
    if mode == "ab":
        try:
            from src import experiments
            arm = experiments.choose_arm("video_engine", list(ENGINES), rng=rng)
            return arm if arm in ENGINES else "v1"
        except Exception:  # noqa: BLE001
            return "v1"
    logger.warning("[VideoV2] unknown VIDEO_ENGINE=%r; using v1.", mode)
    return "v1"


async def synthesize_reel_v2(brief: Dict[str, Any], output_filename: str) -> Optional[str]:
    """Narrate the brief with the same TTS path as v1, then render with Remotion. None on failure."""
    try:
        from src.persona_manager import detect_persona
        from src.video_synthesizer import STAGING_DIR, build_newsroom_script, synthesize_audio
        headline = brief.get("title") or brief.get("headline") or ""
        persona = detect_persona(headline, f"{brief.get('hook_narration', '')} {brief.get('source_url', '')}")
        spoken = dict(brief)
        narration = build_newsroom_script(spoken, persona)  # same narration as v1
        audio_path = STAGING_DIR / f"voice_{output_filename}_v2.mp3"
        await synthesize_audio(narration, audio_path,
                               voice=persona.get("voice_profile", {}).get("edge_voice", "en-US-AndrewNeural"),
                               persona=persona)
        return render_reel_v2(spoken, audio_path, STAGING_DIR / f"{output_filename}.mp4")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[VideoV2] synthesis failed (%s); falling back to v1.", exc)
        return None
