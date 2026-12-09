"""
Lab Theme & Brand Narrator Manager for AI Tech Broadcaster.

POLICY (hard rule, enforced here so every renderer inherits it):
  The brand reports ON AI labs. It never speaks AS, depicts, or voices a real
  person. There are no CEO portraits, no likeness assets, no voice clones and
  no attributed quotes anywhere in this module.

`detect_persona()` keeps its historical name and return shape so the video,
carousel and audio engines keep working, but what it returns is a *lab theme*
(accent colours, stage backdrop, lab name) narrated by one original brand
voice: the "Era of AI Desk".
"""

import json
import re
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from PIL import Image, ImageDraw

ROOT_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT_DIR / "storage" / "assets"
PERSONAS_DIR = ASSETS_DIR / "personas"      # kept for backward-compatible imports
PORTRAITS_DIR = PERSONAS_DIR / "portraits"  # intentionally empty: no real-person portraits
STAGES_DIR = ASSETS_DIR / "stages"
LOGOS_DIR = ROOT_DIR / "storage" / "logos"
BRAND_LOGO = ROOT_DIR / "storage" / "era_of_ai_logo.jpg"
STAGES_DIR.mkdir(parents=True, exist_ok=True)

NARRATOR_NAME = "Era of AI Desk"
NARRATOR_ROLE = "AI News Desk"

# One original, clearly synthetic brand narrator voice (not modelled on anyone).
NARRATOR_VOICE_PROFILE: Dict[str, Any] = {
    "accent_tld": "en-US",
    "edge_voice": "en-US-AndrewNeural",
    "pitch_factor": 1.0,
    "tempo": 1.05,
    "eq_filter": "",
    "gemini_voice_design": (
        "Clear, energetic, friendly news-desk narrator for a technology channel. "
        "Original synthetic voice; must not imitate any real person."
    ),
}


def _theme(
    theme_id: str,
    lab: str,
    keywords: list,
    stage: str,
    accent: Tuple[int, int, int],
    secondary: Tuple[int, int, int],
    glow: Tuple[int, int, int],
    tag_bg: Tuple[int, int, int],
) -> Dict[str, Any]:
    return {
        "id": theme_id,
        "name": NARRATOR_NAME,
        "title": f"{NARRATOR_ROLE} • {lab}",
        "role": NARRATOR_ROLE,
        "lab": lab,
        "keywords": keywords,
        "is_real_person": False,
        "intro_greeting": "",
        "default_quote": "",
        "avatar_file": None,
        "portrait_file": None,
        "stage_bg_file": stage,
        "accent_color": accent,
        "secondary_color": secondary,
        "glow_color": glow,
        "tag_bg": tag_bg,
        "voice_profile": dict(NARRATOR_VOICE_PROFILE),
    }


PERSONA_REGISTRY: Dict[str, Dict[str, Any]] = {
    "google": _theme("google", "Google",
                     ["google", "gemini", "alphabet", "tpu", "vertex ai", "android", "notebooklm",
                      "google cloud", "gemma", "veo", "imagen", "antigravity"],
                     "google_stage.jpg", (66, 133, 244), (234, 67, 53), (52, 168, 83), (232, 240, 254)),
    "deepmind": _theme("deepmind", "Google DeepMind",
                       ["deepmind", "alphafold", "alphageometry", "alphagenome", "alphaproof", "alphadev"],
                       "google_stage.jpg", (99, 102, 241), (14, 165, 233), (129, 140, 248), (238, 242, 255)),
    "openai": _theme("openai", "OpenAI",
                     ["openai", "gpt", "chatgpt", "sora", "codex", "devday", "o1", "o3", "o4"],
                     "openai_stage.jpg", (16, 163, 127), (99, 102, 241), (45, 212, 191), (236, 253, 245)),
    "nvidia": _theme("nvidia", "NVIDIA",
                     ["nvidia", "cuda", "blackwell", "rubin", "nemotron", "dgx"],
                     "nvidia_stage.jpg", (118, 185, 0), (34, 197, 94), (163, 230, 53), (240, 253, 244)),
    "anthropic": _theme("anthropic", "Anthropic",
                        ["anthropic", "claude", "sonnet", "opus", "haiku", "claude code"],
                        "anthropic_stage.jpg", (217, 119, 87), (245, 158, 11), (251, 146, 60), (255, 247, 237)),
    "meta": _theme("meta", "Meta AI",
                   ["meta", "llama", "pytorch", "meta ai"],
                   "meta_stage.jpg", (0, 129, 251), (99, 102, 241), (56, 189, 248), (239, 246, 255)),
    "deepseek": _theme("deepseek", "DeepSeek",
                       ["deepseek", "qwen", "kimi", "glm", "minimax", "mistral", "open-weights", "open weights"],
                       "deepseek_stage.jpg", (77, 107, 254), (14, 165, 233), (96, 165, 250), (238, 242, 255)),
    "xai": _theme("xai", "xAI",
                  ["xai", "grok", "colossus"],
                  "xai_stage.jpg", (226, 232, 240), (148, 163, 184), (203, 213, 225), (241, 245, 249)),
    "microsoft": _theme("microsoft", "Microsoft",
                        ["microsoft", "copilot", "azure", "phi-4", "phi-5"],
                        "microsoft_stage.jpg", (0, 120, 212), (16, 124, 16), (80, 230, 255), (239, 246, 255)),
    "default": _theme("default", "AI Labs", [], "google_stage.jpg",
                      (99, 102, 241), (14, 165, 233), (129, 140, 248), (238, 242, 255)),
}

# Legacy persona ids (removed real-person personas) map to lab themes so old
# stored records and callers keep working without ever resolving to a person.
_LEGACY_ID_TO_THEME = {
    "sundar_pichai": "google", "demis_hassabis": "deepmind", "sam_altman": "openai",
    "jensen_huang": "nvidia", "dario_amodei": "anthropic", "mark_zuckerberg": "meta",
    "liang_wenfeng": "deepseek", "elon_musk": "xai", "satya_nadella": "microsoft",
    "default_titan": "default",
}


# Labs that share the "deepseek" open-weights visual theme. A story about one of them
# must be credited to that lab, never to DeepSeek; "open weights" alone names no lab.
SHARED_THEME_LABS = {
    "qwen": "Qwen", "kimi": "Moonshot AI", "glm": "Zhipu AI", "minimax": "MiniMax", "mistral": "Mistral AI",
}


# Platform/hardware words name a THEME but not the maker: a vLLM release "with Blackwell support"
# is not an NVIDIA release. These never decide the lab credited in captions.
PLATFORM_KEYWORDS = {"cuda", "blackwell", "rubin", "dgx", "tpu", "azure", "pytorch", "android",
                     "vertex ai", "google cloud"}


def _publisher_in(*texts: str) -> Optional[str]:
    """The maker behind the first source URL in the texts, from our own verified source list."""
    try:
        from src.source_engine import SOURCES, publisher_for_url
    except Exception:  # noqa: BLE001
        return None
    # Only makers (labs, projects, research groups) are credited; a press or community source
    # reports on someone else's work.
    makers = {src.org for src in SOURCES if src.category not in ("press", "community")}
    for t in texts:
        for m in re.finditer(r"https?://[^\s)\]>\"']+", t or ""):
            pub = publisher_for_url(m.group(0))
            if pub and pub in makers:
                return pub
    return None


def _has_word(haystack: str, kw: str) -> bool:
    # A version number may follow straight on ("qwen3", "llama4"); other letters may not ("metal").
    return bool(re.search(r"\b" + re.escape(kw.lower()) + r"(?![a-z])", haystack))


def _finalize(theme: Dict[str, Any], lab: Optional[str] = None) -> Dict[str, Any]:
    res = dict(theme)
    res["voice_profile"] = dict(theme["voice_profile"])
    if lab:
        res["lab"] = lab
        res["title"] = f"{NARRATOR_ROLE} • {lab}"
    res["company"] = res["lab"]
    res["quote"] = ""
    return res


LAB_DOMAINS_PATH = Path(__file__).resolve().parent.parent / "config" / "lab_domains.json"
_LAB_DOMAINS: Optional[Dict[str, Dict[str, str]]] = None
_URL_HOST = re.compile(r"https?://([a-z0-9.-]+)", re.I)


def lab_domains() -> Dict[str, Dict[str, str]]:
    global _LAB_DOMAINS
    if _LAB_DOMAINS is None:
        try:
            raw = json.loads(LAB_DOMAINS_PATH.read_text())
            _LAB_DOMAINS = {k.lower(): v for k, v in raw.items() if not k.startswith("_") and isinstance(v, dict)}
        except (OSError, ValueError):
            _LAB_DOMAINS = {}
    return _LAB_DOMAINS


def lab_for_host(host: str) -> Optional[Dict[str, str]]:
    """The lab an official source domain belongs to (host or any parent domain), else None."""
    host = (host or "").lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    table = lab_domains()
    parts = host.split(".")
    for i in range(len(parts) - 1):
        hit = table.get(".".join(parts[i:]))
        if hit:
            return hit
    return None


def lab_for_url(*texts: str) -> Optional[Dict[str, str]]:
    """The lab of the first official-lab URL found in the given texts (source URL first)."""
    for t in texts:
        for host in _URL_HOST.findall(t or ""):
            hit = lab_for_host(host)
            if hit:
                return hit
    return None


def detect_persona(text: str, context: str = "") -> Dict[str, Any]:
    """Return the lab theme for a story. Never a person.

    An official lab source URL decides first (a mistral.ai post is Mistral AI, whatever words it
    uses); otherwise keywords in the headline, then in the context, pick the theme.
    """
    by_domain = lab_for_url(context, text)
    if by_domain:
        return _finalize(PERSONA_REGISTRY.get(by_domain.get("theme"), PERSONA_REGISTRY["default"]),
                         by_domain.get("lab"))
    # Our verified source list names the publisher (vLLM, TechCrunch, Ollama...): that is who gets
    # credited. Keywords below only choose the visual theme.
    publisher = _publisher_in(context, text)
    primary = (text or "").lower()
    secondary = (context or "").lower()
    order = ["deepmind", "anthropic", "openai", "nvidia", "meta", "deepseek", "xai", "microsoft", "google"]
    for haystack in (primary, secondary):
        if not haystack:
            continue
        for tid in order:
            hit = next((kw for kw in PERSONA_REGISTRY[tid]["keywords"] if _has_word(haystack, kw)), None)
            if hit:
                if publisher:
                    return _finalize(PERSONA_REGISTRY[tid], publisher)
                if tid == "deepseek" and hit != "deepseek":
                    # The open-weights theme is shared: credit the lab that actually matched.
                    return _finalize(PERSONA_REGISTRY[tid], SHARED_THEME_LABS.get(hit, PERSONA_REGISTRY["default"]["lab"]))
                if hit in PLATFORM_KEYWORDS:
                    # A platform word alone names no maker: keep the look, credit no company.
                    return _finalize(PERSONA_REGISTRY[tid], PERSONA_REGISTRY["default"]["lab"])
                return _finalize(PERSONA_REGISTRY[tid])
    return _finalize(PERSONA_REGISTRY["default"], publisher)


get_persona = detect_persona
get_persona_for_lab = detect_persona


def get_persona_by_id(persona_id: str) -> Dict[str, Any]:
    """Resolve a theme id (or a legacy persona id) to a lab theme."""
    tid = _LEGACY_ID_TO_THEME.get(persona_id, persona_id)
    return _finalize(PERSONA_REGISTRY.get(tid, PERSONA_REGISTRY["default"]))


def _brand_mark(size: Tuple[int, int]) -> Image.Image:
    """Era of AI brand logo (or a plain brand tile if the logo file is missing)."""
    if BRAND_LOGO.exists():
        try:
            return Image.open(BRAND_LOGO).convert("RGB").resize(size, Image.Resampling.LANCZOS)
        except Exception:
            pass
    img = Image.new("RGB", size, (15, 23, 42))
    d = ImageDraw.Draw(img)
    w, h = size
    d.ellipse([(w * 0.2, h * 0.2), (w * 0.8, h * 0.8)], outline=(99, 102, 241), width=max(2, w // 30))
    return img


def get_persona_portrait(persona: Dict[str, Any], target_size: Tuple[int, int] = (520, 620)) -> Image.Image:
    """Faceless: returns the brand mark, never a photograph of a person."""
    return _brand_mark(target_size)


def get_circular_avatar(key_or_filename: Optional[str], size: int = 54) -> Optional[Image.Image]:
    """Circular brand logo badge. Real-person avatars no longer exist."""
    im = _brand_mark((size, size)).convert("RGBA")
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse([(0, 0), (size, size)], fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(im, (0, 0), mask=mask)
    return out


def get_persona_stage_background(persona: Dict[str, Any], target_size: Tuple[int, int] = (544, 960)) -> Image.Image:
    """Lab-coloured stage backdrop (no people)."""
    stage_file = persona.get("stage_bg_file") or "google_stage.jpg"
    candidates = [
        STAGES_DIR / (stage_file.replace(".jpg", "_544.jpg") if target_size[0] <= 544 else stage_file),
        STAGES_DIR / stage_file,
        STAGES_DIR / "google_stage.jpg",
    ]
    for p in candidates:
        if p.exists():
            try:
                return Image.open(p).convert("RGB").resize(target_size, Image.Resampling.LANCZOS)
            except Exception:
                continue
    return Image.new("RGB", target_size, (10, 16, 30))
