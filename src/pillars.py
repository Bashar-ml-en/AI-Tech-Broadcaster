"""
Content pillars for Era of AI: Launches, How it works, Tools you can use.

The pillars, their keywords and their hashtag sets live in config/editorial.json
under "pillars" (the defaults below are used when the file has none). A post's
pillar is chosen deterministically: every keyword is matched on word boundaries,
a match in the title counts twice, a match in the summary once, and a tie goes to
the pillar listed first. No match at all means "launches", the account's main beat.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_PILLAR = "launches"
TAG_RE = re.compile(r"^#[A-Za-z][A-Za-z0-9_]{1,40}$")

DEFAULT_PILLARS: Dict[str, Dict[str, Any]] = {
    "launches": {
        "name": "Launches",
        "purpose": "What an AI lab or company just shipped, from its own announcement, and who can use it.",
        "highlight": "Launches",
        "keywords": ["launch", "launches", "launched", "release", "released", "introduces", "announces",
                     "now available", "rolls out", "ships", "new model", "preview", "beta"],
        "hashtags": ["#AINews", "#AI", "#ArtificialIntelligence", "#GenerativeAI", "#LLM", "#TechNews",
                     "#AIUpdates", "#MachineLearning", "#EraOfAI"],
    },
    "how_it_works": {
        "name": "How it works",
        "purpose": "The method behind a release or paper, explained step by step without hype.",
        "highlight": "Explainers",
        "keywords": ["how", "explained", "research", "paper", "architecture", "method", "training",
                     "benchmark", "under the hood", "mechanism", "reasoning"],
        "hashtags": ["#AIExplained", "#MachineLearning", "#DeepLearning", "#AIResearch", "#LLM",
                     "#NeuralNetworks", "#DataScience", "#LearnAI", "#ComputerScience", "#EraOfAI"],
    },
    "tools": {
        "name": "Tools you can use",
        "purpose": "Tools, SDKs, APIs and open-source projects a builder can try today, with what they do.",
        "highlight": "Tools",
        "keywords": ["tool", "tools", "sdk", "api", "library", "open source", "plugin", "cli", "framework",
                     "github", "integration", "agent", "agents", "developers"],
        "hashtags": ["#AITools", "#DevTools", "#Developers", "#OpenSource", "#Programming", "#Coding",
                     "#SoftwareEngineering", "#BuildWithAI", "#AIAgents", "#Productivity", "#EraOfAI"],
    },
}


def _config_path() -> Path:
    return Path(os.getenv("EDITORIAL_CONFIG_PATH", str(ROOT_DIR / "config" / "editorial.json")))


@lru_cache(maxsize=4)
def _load(path_str: str, mtime: float) -> Dict[str, Dict[str, Any]]:
    try:
        cfg = json.loads(Path(path_str).read_text())
        pillars = cfg.get("pillars")
        if isinstance(pillars, dict) and pillars:
            return pillars
    except (OSError, ValueError):
        pass
    return DEFAULT_PILLARS


def pillars() -> Dict[str, Dict[str, Any]]:
    """{pillar_key: {name, purpose, highlight, keywords, hashtags}} in priority order."""
    path = _config_path()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return DEFAULT_PILLARS
    return _load(str(path), mtime)


def _pattern(keyword: str) -> re.Pattern:
    words = [re.escape(w) for w in keyword.lower().split()]
    return re.compile(r"(?<![a-z0-9])" + r"[\s\-]+".join(words) + r"(?![a-z0-9])")


def scores(title: str, summary: str = "") -> Dict[str, int]:
    """Keyword score per pillar (title matches count twice)."""
    t, s = (title or "").lower(), (summary or "").lower()
    out: Dict[str, int] = {}
    for key, p in pillars().items():
        total = 0
        for kw in p.get("keywords", []):
            rx = _pattern(kw)
            total += 2 * len(rx.findall(t)) + len(rx.findall(s))
        out[key] = total
    return out


def classify(title: str, summary: str = "") -> str:
    """The pillar key for a post. Deterministic; ties go to the first pillar in the config."""
    sc = scores(title, summary)
    if not sc:
        return DEFAULT_PILLAR
    if max(sc.values()) == 0:
        return DEFAULT_PILLAR if DEFAULT_PILLAR in sc else next(iter(sc))
    best = max(sc.values())
    return next(k for k, v in sc.items() if v == best)


def hashtags(pillar: str) -> List[str]:
    """The pillar's full hashtag set, as configured."""
    p = pillars().get(pillar) or pillars().get(DEFAULT_PILLAR) or next(iter(pillars().values()))
    return [t for t in p.get("hashtags", []) if TAG_RE.match(t)]


def pick_hashtags(pillar: str, seed: str, n: int, lead: Optional[List[str]] = None) -> List[str]:
    """
    `n` tags for one post: the `lead` tags (e.g. the lab's own tag) first, then the
    pillar's first tag, then the rest of the pillar set rotated by a stable hash of
    `seed`, so posts in the same pillar do not all carry the identical set.
    """
    pool = hashtags(pillar)
    if not pool:
        return list(lead or [])[:n]
    head, rest = pool[:1], pool[1:]
    if rest:
        k = int(hashlib.md5(seed.encode("utf-8")).hexdigest()[:8], 16) % len(rest)
        rest = rest[k:] + rest[:k]
    out: List[str] = []
    for t in list(lead or []) + head + rest:
        if t.lower() not in (x.lower() for x in out):
            out.append(t)
    return out[:n]


def describe() -> List[Tuple[str, str, str]]:
    """(key, name, purpose) for every pillar."""
    return [(k, p.get("name", k), p.get("purpose", "")) for k, p in pillars().items()]
