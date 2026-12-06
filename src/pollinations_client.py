"""
Pollinations.ai Free Generative AI Client
Provides 100% free, unlimited, zero-key image generation using FLUX.1 Schnell & SDXL.
Generates ultra-photorealistic visuals for:
- 7-Page Poster Carousels (1080x1080)
- 9:16 Vertical Video Motion Backgrounds (1080x1920)
- 9:16 Ephemeral Story Decks (1080x1920)
"""

import os
import sys
import time
import random
import logging
from pathlib import Path
from typing import Optional
from urllib.parse import quote
import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
STAGING_DIR = ROOT_DIR / "storage" / "staging"
STAGING_DIR.mkdir(parents=True, exist_ok=True)

logger = logging.getLogger("pollinations_client")


def generate_pollinations_image(
    prompt: str,
    output_filename: str,
    width: int = 1080,
    height: int = 1080,
    model: str = "flux",
    seed: Optional[int] = None
) -> Optional[Path]:
    """
    Fetch a photorealistic image from Pollinations.ai free API.
    Zero API key required, unlimited usage.
    """
    seed_val = seed if seed is not None else random.randint(1000, 999999)
    encoded_prompt = quote(prompt.strip())
    url = f"https://image.pollinations.ai/prompt/{encoded_prompt}?width={width}&height={height}&model={model}&nologo=true&seed={seed_val}"

    out_path = STAGING_DIR / f"{output_filename}.jpg"

    logger.info("Generating free FLUX image via Pollinations.ai: '%s' [%dx%d]", prompt[:60] + "...", width, height)

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AI-Tech-Broadcaster/2.0"
    }
    token = os.getenv("POLLINATIONS_API_KEY", "").strip()
    if token:  # optional free key: fewer throttles; sent as a header, never in the URL
        headers["Authorization"] = f"Bearer {token}"

    for attempt in range(2):
        try:
            with httpx.Client(timeout=45.0, follow_redirects=True) as client:
                resp = client.get(url, headers=headers)
                if resp.status_code == 200 and len(resp.content) > 5000:
                    with open(out_path, "wb") as f:
                        f.write(resp.content)
                    logger.info("Pollinations FLUX image saved: %s (%d bytes)", out_path.name, len(resp.content))
                    return out_path
                else:
                    logger.warning("Pollinations.ai returned status %s on attempt %d", resp.status_code, attempt + 1)
                    time.sleep(1.5)
                    # Retry with alternate seed
                    seed_val = random.randint(1000, 999999)
                    url = f"https://image.pollinations.ai/prompt/{encoded_prompt}?width={width}&height={height}&model={model}&nologo=true&seed={seed_val}"
        except Exception as e:
            logger.warning("Error fetching Pollinations image (attempt %d): %s", attempt + 1, e)
            time.sleep(1.5)
    return None


# Scene families for the backdrop: an abstract, concrete subject per kind of story. FLUX follows
# plain descriptive sentences far better than keyword piles ("8k, masterpiece, Unreal Engine").
_SCENES = [
    ("a single translucent glass processor die resting on dark slate, thin lines of cyan light "
     "running through its circuits like water"),
    ("rows of quiet server racks in a dark hall, one rack glowing softly in teal while the rest stay dim"),
    ("an abstract web of fine glowing threads converging on one bright node, suspended in dark space"),
    ("a stack of thin illuminated glass panes, each etched with faint grid patterns, floating above a dark floor"),
]


def _stable_int(text: str) -> int:
    import hashlib
    return int(hashlib.sha1((text or "").encode("utf-8", "ignore")).hexdigest()[:8], 16)


def build_scene_brief(headline: str, aspect_ratio: str = "1:1") -> str:
    """A sentence-style FLUX scene brief: subject, setting, light, mood, camera, framing, exclusions.

    The story only steers the mood; the image never shows text, logos, people or real products,
    because the facts are drawn on top by our own renderer.
    """
    topic = (headline.split(":")[0] if ":" in headline else headline).strip()[:80]
    scene = _SCENES[_stable_int(topic) % len(_SCENES)]
    framing = ("vertical 9:16 composition with calm empty space in the upper and lower thirds for text"
               if aspect_ratio == "9:16" else "square composition with calm empty space around the subject")
    return (
        f"A quiet, editorial technology photograph evoking {topic}: {scene}. "
        "Deep navy and charcoal tones with restrained cyan and amber accents. "
        "Soft directional key light from the left, gentle falloff into shadow, subtle haze. "
        "Shot on a 50mm lens at f/2.8, shallow depth of field, sharp focus on the subject. "
        f"{framing.capitalize()}. "
        "No text, no letters, no logos, no watermarks, no people, no faces, no real brand products."
    )


def generate_visual_for_story(
    headline: str,
    category: str = "core_chip",
    aspect_ratio: str = "1:1",
    seed: Optional[int] = None
) -> Optional[Path]:
    """
    Generate an AI backdrop for the story topic (FLUX.1 schnell via Pollinations, Apache-2.0).
    Aspect ratios:
    - '1:1' -> 1080x1080 (Square for Carousel Deck)
    - '9:16' -> 1080x1920 (Vertical for Reels & Stories)
    The seed is fixed per headline, so a re-render of the same story gives the same image.
    """
    width, height = (1080, 1080) if aspect_ratio == "1:1" else (1080, 1920)
    prompt = build_scene_brief(headline, aspect_ratio)
    seed_val = seed if seed is not None else 1000 + _stable_int(headline) % 998000
    safe_name = f"flux_visual_{int(time.time())}_{seed_val % 100:02d}"

    return generate_pollinations_image(
        prompt=prompt,
        output_filename=safe_name,
        width=width,
        height=height,
        model="flux",
        seed=seed_val
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print("Testing Pollinations.ai FLUX generation...")
    test_img = generate_visual_for_story("Claude 3.7 Sonnet: Hybrid Reasoning Architecture", aspect_ratio="1:1")
    if test_img and test_img.exists():
        print(f"SUCCESS: Generated {test_img} (Size: {test_img.stat().st_size} bytes)")
    else:
        print("FAILED to generate image.")
