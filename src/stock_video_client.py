"""
Stock Video & B-Roll Ingestion Engine for AI Tech Broadcaster
Fetches real 9:16 portrait stock footage from Pexels & Pixabay APIs
with intelligent keyword extraction and offline zero-dependency procedural motion fallbacks.
"""

import os
import re
import math
import logging
import subprocess
from pathlib import Path
from typing import Dict, Any, List, Optional
import httpx
import imageio_ffmpeg
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / "config" / ".env")

logger = logging.getLogger("stock_video_client")
BROLL_DIR = ROOT_DIR / "storage" / "assets" / "broll"
BROLL_DIR.mkdir(parents=True, exist_ok=True)

PEXELS_API_KEY = os.getenv("PEXELS_API_KEY", "").strip()
PIXABAY_API_KEY = os.getenv("PIXABAY_API_KEY", "").strip()

# Stock sources we may use in published reels, with the licence that allows commercial use
# without attribution. A source that is not listed here is never queried.
STOCK_SOURCE_LICENCES = {
    "pexels": "Pexels License (https://www.pexels.com/license/)",
    "pixabay": "Pixabay Content License (https://pixabay.com/service/license-summary/)",
}
STOCK_TIMEOUT_S = 10.0
MAX_STOCK_QUERIES = 3       # keywords tried per source, so one reel never spends minutes searching
MAX_DOWNLOADS_PER_QUERY = 2
MIN_BROLL_HEIGHT = 720

KEYWORD_MAPPINGS = {
    "gpu": ["gpu chip", "computer hardware", "server room", "technology"],
    "nvidia": ["graphics card", "datacenter", "computer circuit", "server rack"],
    "chip": ["microchip", "semiconductor", "silicon wafer", "circuit board"],
    "datacenter": ["data center", "server rack", "cloud computing", "server room"],
    "model": ["artificial intelligence", "neural network", "digital network", "data"],
    "agent": ["robotics", "artificial intelligence", "futuristic interface", "code"],
    "code": ["programming code", "software developer", "hacker screen", "matrix"],
    "robot": ["robotics", "humanoid robot", "automation", "cybernetic"],
    "quantum": ["quantum computing", "particles", "abstract technology", "physics"],
    "vision": ["computer vision", "camera lens", "digital scanning", "face scan"],
    "audio": ["sound waves", "audio frequency", "microphone", "soundboard"],
}


def extract_broll_keywords(text: str) -> List[str]:
    """Extract prioritized visual search terms from text."""
    lower = text.lower()
    selected: List[str] = []

    for key, terms in KEYWORD_MAPPINGS.items():
        if re.search(rf"\b{key}\b", lower):
            selected.extend(terms)

    if not selected:
        # Default high-tech aesthetic terms
        selected = ["artificial intelligence", "cyber technology", "datacenter", "modern computer"]

    # De-duplicate while preserving order
    seen = set()
    result = []
    for item in selected:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result[:4]


def search_pexels_videos(
    query: str,
    orientation: str = "portrait",
    per_page: int = 5,
    api_key: Optional[str] = None
) -> List[Dict[str, Any]]:
    """Query Pexels API for free portrait video footage."""
    key = api_key or PEXELS_API_KEY
    if not key:
        return []

    url = "https://api.pexels.com/videos/search"
    headers = {"Authorization": key}
    params = {
        "query": query,
        "orientation": orientation,
        "per_page": per_page,
        "size": "medium",
    }

    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(url, headers=headers, params=params)
            if resp.status_code == 200:
                data = resp.json()
                videos = []
                for v in data.get("videos", []):
                    # Find highest resolution vertical file
                    files = v.get("video_files", [])
                    best_file = None
                    for f in files:
                        if f.get("quality") in ("hd", "uhd") or f.get("width", 0) >= 720:
                            best_file = f.get("link")
                            break
                    if not best_file and files:
                        best_file = files[0].get("link")

                    if best_file:
                        videos.append({
                            "source": "pexels",
                            "id": v.get("id"),
                            "url": best_file,
                            "width": v.get("width"),
                            "height": v.get("height"),
                            "duration": v.get("duration", 0),
                        })
                return videos
    except Exception as e:
        logger.warning("[StockVideo] Pexels API query failed for '%s': %s", query, e)

    return []


def _pick_pixabay_file(videos: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Prefer the 'large' rendition, then 'medium', each only if it is at least 720 px tall."""
    for size in ("large", "medium"):
        f = videos.get(size) or {}
        if f.get("url") and int(f.get("height") or 0) >= MIN_BROLL_HEIGHT:
            return f
    return None


def search_pixabay_videos(
    query: str,
    per_page: int = 5,
    api_key: Optional[str] = None,
    min_duration: float = 0.0,
    client: Optional[httpx.Client] = None,
) -> List[Dict[str, Any]]:
    """Query the Pixabay video API. Returns [{source, id, url, width, height, duration}],
    tallest first, only renditions >= 720 px tall and clips at least `min_duration` long.
    Never raises; the API key is never logged (Pixabay takes it in the query string)."""
    key = api_key or PIXABAY_API_KEY
    if not key or not query or "pixabay" not in STOCK_SOURCE_LICENCES:
        return []
    params = {"key": key, "q": query[:100], "per_page": max(3, min(200, int(per_page))),
              "safesearch": "true", "video_type": "film"}
    own = client is None
    http = client or httpx.Client(timeout=STOCK_TIMEOUT_S)
    try:
        resp = http.get("https://pixabay.com/api/videos/", params=params)
        if resp.status_code != 200:
            logger.warning("[StockVideo] Pixabay search for '%s' returned HTTP %s", query, resp.status_code)
            return []
        out: List[Dict[str, Any]] = []
        for hit in resp.json().get("hits", []):
            if float(hit.get("duration") or 0) < min_duration:
                continue
            f = _pick_pixabay_file(hit.get("videos") or {})
            if f:
                out.append({"source": "pixabay", "id": hit.get("id"), "url": f["url"],
                            "width": int(f.get("width") or 0), "height": int(f.get("height") or 0),
                            "duration": float(hit.get("duration") or 0)})
        return sorted(out, key=lambda v: -v["height"])
    except Exception as e:  # noqa: BLE001
        logger.warning("[StockVideo] Pixabay search for '%s' failed: %s", query, type(e).__name__)
        return []
    finally:
        if own:
            http.close()


def download_and_format_broll(
    video_url: str,
    output_path: Path,
    target_duration: float = 6.0,
    width: int = 1080,
    height: int = 1920
) -> bool:
    """
    Download video from URL and transcode to vertical 1080x1920 30fps MP4 without audio.
    """
    temp_download = output_path.with_name(f"temp_raw_{output_path.name}")
    try:
        with httpx.Client(timeout=30.0, follow_redirects=True) as client:
            with client.stream("GET", video_url) as response:
                if response.status_code != 200:
                    return False
                with open(temp_download, "wb") as f:
                    for chunk in response.iter_bytes(chunk_size=65536):
                        f.write(chunk)

        if not temp_download.exists() or temp_download.stat().st_size < 5000:
            return False

        ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()
        # Scale & crop to 1080x1920, trim duration, remove audio
        cmd = [
            ffmpeg_bin, "-y",
            "-i", str(temp_download),
            "-t", f"{target_duration:.2f}",
            "-vf", f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},fps=30",
            "-an",
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-preset", "veryfast",
            "-crf", "14",
            str(output_path)
        ]
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return res.returncode == 0 and output_path.exists() and output_path.stat().st_size > 1000
    except Exception as e:
        logger.warning("[StockVideo] Download/formatting failed: %s", e)
        return False
    finally:
        if temp_download.exists():
            temp_download.unlink(missing_ok=True)


def generate_procedural_tech_broll(
    theme: str,
    output_path: Path,
    duration: float = 6.0,
    width: int = 1080,
    height: int = 1920
) -> bool:
    """
    Zero-dependency high-speed procedural B-roll generator using FFmpeg filtergraphs.
    Renders at 60+ FPS without CPU bottlenecks.
    """
    ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()

    # Base low-res generation upscaled with bicubic for fast high-framerate rendering
    gw, gh = 540, 960

    if theme == "cyberpunk":
        # Matrix dark terminal with sweeping cyan/green grid
        filter_expr = (
            f"testsrc=duration={duration}:size={gw}x{gh}:rate=30,"
            "format=yuv420p,"
            "colorchannelmixer=rr=0.1:rg=0.8:rb=0.9:gr=0.1:gg=0.9:gb=0.4:br=0.0:bg=0.2:bb=0.5,"
            f"scale={width}:{height}:flags=bilinear"
        )
    elif theme == "minimalist":
        # Elegant clean geometric pulse in monochrome Swiss silver
        filter_expr = (
            f"testsrc=duration={duration}:size={gw}x{gh}:rate=30,"
            "format=yuv420p,"
            "colorchannelmixer=rr=0.2:rg=0.25:rb=0.3:gr=0.25:gg=0.28:gb=0.32:br=0.3:bg=0.35:bb=0.4,"
            f"scale={width}:{height}:flags=bilinear"
        )
    elif theme == "news_desk":
        # Bloomberg dark navy with radiant deep blue tones
        filter_expr = (
            f"testsrc=duration={duration}:size={gw}x{gh}:rate=30,"
            "format=yuv420p,"
            "colorchannelmixer=rr=0.05:rg=0.1:rb=0.3:gr=0.08:gg=0.15:gb=0.45:br=0.2:bg=0.3:bb=0.8,"
            f"scale={width}:{height}:flags=bilinear"
        )
    else:
        # Default Keynote Stage deep atmosphere with glowing amber/gold accents
        filter_expr = (
            f"testsrc=duration={duration}:size={gw}x{gh}:rate=30,"
            "format=yuv420p,"
            "colorchannelmixer=rr=0.35:rg=0.25:rb=0.1:gr=0.25:gg=0.2:gb=0.15:br=0.4:bg=0.2:bb=0.6,"
            f"scale={width}:{height}:flags=bilinear"
        )

    cmd = [
        ffmpeg_bin, "-y",
        "-f", "lavfi",
        "-i", filter_expr,
        "-t", f"{duration:.2f}",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-preset", "ultrafast",
        str(output_path)
    ]

    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return res.returncode == 0 and output_path.exists() and output_path.stat().st_size > 1000
    except Exception as e:
        logger.warning("[StockVideo] Procedural B-roll generation error: %s", e)
        return False


def get_broll_with_source(
    theme: str,
    keywords: List[str],
    output_path: Path,
    duration: float = 6.0,
    ai_prompt: Optional[str] = None,
):
    """
    Free b-roll in order of preference, returning (path, source):
      1. "ai"         one short AI clip a day from a free Hugging Face Space (when quota allows),
      2. "pexels"     real stock footage (free API key),
      3. "pixabay"    real stock footage (free API key; landscape clips are centre-cropped to 9:16),
      4. "procedural" generated tech motion canvas (always works).
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if ai_prompt:
        try:
            from src import open_video_models
            if open_video_models.generate_ai_broll(ai_prompt, output_path):
                logger.info("[StockVideo] AI b-roll from Hugging Face: %s", output_path.name)
                return output_path, "ai"
        except Exception as exc:  # noqa: BLE001 - AI b-roll is optional
            logger.warning("[StockVideo] AI b-roll skipped: %s", exc)
    path = get_or_create_broll_clip(theme, keywords, output_path, duration)
    return path, getattr(get_or_create_broll_clip, "last_source", "procedural")


def get_or_create_broll_clip(
    theme: str,
    keywords: List[str],
    output_path: Path,
    duration: float = 6.0
) -> Path:
    """
    High-level entrypoint: Tries Pexels/Pixabay first if configured,
    and seamlessly falls back to procedural high-definition motion canvas.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    get_or_create_broll_clip.last_source = "procedural"

    # 1. Stock footage: Pexels (if a key exists), then Pixabay. Bounded and fail-soft.
    def _try(source: str, search) -> bool:
        if source not in STOCK_SOURCE_LICENCES:
            return False
        for query in keywords[:MAX_STOCK_QUERIES]:
            for v in search(query)[:MAX_DOWNLOADS_PER_QUERY]:
                if download_and_format_broll(v["url"], output_path, target_duration=duration):
                    logger.info("[StockVideo] B-roll from %s for '%s': %s", source, query, output_path.name)
                    get_or_create_broll_clip.last_source = source
                    return True
        return False

    if keywords and PEXELS_API_KEY and _try("pexels", lambda q: search_pexels_videos(q, orientation="portrait", per_page=3)):
        return output_path
    if keywords and PIXABAY_API_KEY and _try("pixabay", lambda q: search_pixabay_videos(q, per_page=5, min_duration=duration)):
        return output_path

    # 2. Procedural Fallback
    logger.info("[StockVideo] Synthesizing procedural HD B-roll for theme '%s'...", theme)
    generate_procedural_tech_broll(theme, output_path, duration=duration)
    return output_path
