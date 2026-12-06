"""
Strategist: turns the evaluators' findings into small, bounded changes.

It may only move the daily format mix by one step toward the format that earns more views,
inside hard bounds, and only with enough measured posts. Everything else is a proposal for
the owner. Changes are written to storage/editorial_overrides.json, which brain.editorial_config()
merges over config/editorial.json, so deleting that file undoes them.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parent.parent.parent
BOUNDS = {"reel": (1, 3), "post": (0, 2)}
MIN_POSTS = 5
MIN_GAP = 1.25  # best format must average >= 25% more views than the other


def overrides_path() -> Path:
    return Path(os.getenv("EDITORIAL_OVERRIDES_PATH", str(ROOT / "storage" / "editorial_overrides.json")))


def load_overrides() -> Dict[str, Any]:
    try:
        data = json.loads(overrides_path().read_text())
    except (OSError, ValueError):
        return {}
    targets = data.get("daily_targets") if isinstance(data, dict) else None
    clean = {}
    for fmt, (lo, hi) in BOUNDS.items():
        if isinstance(targets, dict) and isinstance(targets.get(fmt), int):
            clean[fmt] = max(lo, min(hi, targets[fmt]))
    return {"daily_targets": clean} if clean else {}


def decide(performance: Dict[str, Any], current_targets: Dict[str, int], apply: bool = True) -> Dict[str, Any]:
    by_format = performance.get("by_format") or {}
    changes, proposals = [], []
    r, p = by_format.get("reel"), by_format.get("post")
    new = dict(current_targets)
    if r and p and r["posts"] >= MIN_POSTS and p["posts"] >= MIN_POSTS and min(r["avg_views"], p["avg_views"]) > 0:
        if r["avg_views"] >= p["avg_views"] * MIN_GAP:
            up, down = "reel", "post"
        elif p["avg_views"] >= r["avg_views"] * MIN_GAP:
            up, down = "post", "reel"
        else:
            up = down = None
        if up:
            cand_up, cand_down = new.get(up, 0) + 1, new.get(down, 0) - 1
            if cand_up <= BOUNDS[up][1] and cand_down >= BOUNDS[down][0]:
                new[up], new[down] = cand_up, cand_down
                changes.append(f"daily {up}s {current_targets.get(up, 0)}→{cand_up}, "
                               f"{down}s {current_targets.get(down, 0)}→{cand_down} "
                               f"({up} averages {by_format[up]['avg_views']:.0f} views vs {by_format[down]['avg_views']:.0f})")
            else:
                proposals.append(f"{up}s keep outperforming {down}s but the mix is at its bound; consider changing the bounds")
    for f in performance.get("findings") or []:
        if f["level"] in ("warn", "fail") and "behind plan" in f["text"]:
            proposals.append(f"{f['text']}: consider an extra reel per day or a collab/cross-post push")
    if changes and apply:
        overrides_path().parent.mkdir(parents=True, exist_ok=True)
        overrides_path().write_text(json.dumps({"daily_targets": {k: new[k] for k in BOUNDS}}, indent=2))
    return {"changes": changes, "proposals": proposals, "targets": {k: new.get(k) for k in BOUNDS}}


def current_targets() -> Dict[str, int]:
    from src import brain
    t = brain.editorial_config().get("daily_targets") or {}
    return {k: int(t.get(k, 0)) for k in BOUNDS}
