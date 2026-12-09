"""
Hook engine: the first 1.5 seconds decide whether a short is watched.

Flow (only when an LLM is configured; otherwise the scriptwriter hook stays):
  1. GENERATE  N hook variants in distinct proven patterns, from grounded facts only.
  2. FILTER    deterministically: length, banned clichés, impersonation, ungrounded numbers.
  3. JUDGE     with a *separate* LLM call (generator != judge), scored on scroll-stop,
               specificity and truth.
  4. PICK      among variants scoring >= HOOK_MIN_SCORE via the hook_pattern experiment
               bandit (src/experiments.py; top score when it has no opinion); keep all
               variants on the script for later A/B analysis.

Patterns are described abstractly (no copied creator lines) so the model writes
fresh hooks every time.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, List, Optional

from src import llm_client
from src.grounding import overstated_terms, unsupported_orgs, ungrounded_numbers

logger = logging.getLogger("hook_engine")

HOOK_PATTERNS = {
    "breaking": "Lead with the newest fact and who shipped it, present tense (\"<Lab> just <did X>\").",
    "stat": "Open on the single most striking number from the source, then what it measures.",
    "consequence": "Lead with what changes for the viewer today because of this release.",
    "contrast": "Old way vs new way in one line, using only facts from the source.",
    "question": "A sharp, specific question the release answers (not a vague 'did you know').",
    "myth": "Name a common belief the source directly contradicts, then the fact.",
}

BANNED_PHRASES = [
    r"\bgame[- ]?changer\b", r"\brevolutionar", r"\byou won'?t believe\b", r"\bin this video\b",
    r"^\s*today\b", r"\bmind[- ]?blowing\b", r"\binsane\b", r"\bbreaks the internet\b",
    r"\bchanges everything\b", r"\bsota\b", r"\bhere at\b", r"\bhi everyone\b", r"\bhello everyone\b",
    r"\bwe(?:'re| are) (?:launching|announcing|excited)\b", r"\bour (?:team|model|engineers)\b",
]
_BANNED_RE = re.compile("|".join(BANNED_PHRASES), re.I)


def hook_problems(hook: str, grounded: List[str]) -> List[str]:
    """Deterministic checks every hook must pass."""
    problems = []
    words = len(hook.split())
    if words < 5 or words > 20:
        problems.append(f"length {words} words (want 5-20)")
    if _BANNED_RE.search(hook):
        problems.append("cliché or first-person/impersonation phrasing")
    bad_nums = ungrounded_numbers(hook, grounded)
    if bad_nums:
        problems.append(f"ungrounded numbers {bad_nums}")
    if hook.count("!") > 1:
        problems.append("too many exclamation marks")
    # grounded[0] is the source text: absolute words and company names must come from it
    # (company names may also come from the script's own grounded fields, e.g. the title).
    source = grounded[0] if grounded else ""
    over = overstated_terms(hook, source)
    if over:
        problems.append(f"states more than the source ({', '.join(over)})")
    orgs = unsupported_orgs(hook, "\n".join(grounded))
    if orgs:
        problems.append(f"names companies the source doesn't ({', '.join(orgs)})")
    return problems


def _patterns_for(script: Dict[str, Any]) -> Dict[str, str]:
    """The proven patterns, plus `audience_question` when the editor paired a real viewer question."""
    patterns = dict(HOOK_PATTERNS)
    q = script.get("audience_question")
    text = str((q or {}).get("text") or "").strip() if isinstance(q, dict) else ""
    if text:
        patterns["audience_question"] = (
            f"Open with this REAL question viewers are asking, in short plain words (keep its meaning): "
            f"\"{text}\" -- then hint at the answer using only facts from SOURCE.")
    return patterns


def _generate(script: Dict[str, Any], source: str, fmt: str, n: int) -> List[Dict[str, str]]:
    patterns = "\n".join(f"- {k}: {v}" for k, v in _patterns_for(script).items())
    prompt = f"""Write {n} different opening hooks for a {fmt} about this AI update.
Each hook is the first line a viewer reads/hears (5-16 words). Use ONLY facts from SOURCE and FACTS.
Report in the third person; never speak as the company or any person. No clichés, no hype words.

PATTERNS (use a different one for each hook):
{patterns}

FACTS:
title: {script.get('title', '')}
mechanism: {script.get('technical_mechanism', '')}
implication: {script.get('engineering_implication', '')}
numbers: {script.get('benchmark_or_proof', '')}

SOURCE:
{source[:3000]}

Respond with JSON: {{"hooks": [{{"pattern": "<pattern name>", "text": "<hook>"}}, ...]}}"""
    data = llm_client.generate_json(prompt, temperature=0.9, purpose="hook_generate", required_keys=("hooks",))
    out = []
    for h in data.get("hooks") or []:
        if isinstance(h, dict) and str(h.get("text", "")).strip():
            out.append({"pattern": str(h.get("pattern", "unknown")), "text": str(h["text"]).strip().strip('"')})
    return out


def _judge(candidates: List[Dict[str, str]], script: Dict[str, Any], fmt: str) -> List[float]:
    listing = "\n".join(f"{i}. {c['text']}" for i, c in enumerate(candidates))
    prompt = f"""You are a strict short-form editor for an AI news channel. Format: {fmt}.
Story: {script.get('title', '')}

Score each hook 0-10 on: would a tech viewer scrolling fast STOP and understand it in 1.5 seconds
(scroll_stop: plain words win; a wall of model codes or acronyms like "FP8 QSA" loses them), is it
concrete and specific (specificity), and is it strictly true to the story with no exaggeration (truth).
Overall = scroll_stop*0.45 + specificity*0.25 + truth*0.30, and any hook with truth < 8 gets overall <= 4.

HOOKS:
{listing}

Respond with JSON: {{"scores": [{{"index": <i>, "overall": <number>}}, ...]}}"""
    data = llm_client.generate_json(prompt, temperature=0.0, purpose="hook_judge", required_keys=("scores",))
    scores = [0.0] * len(candidates)
    for row in data.get("scores") or []:
        try:
            i = int(row["index"])
            if 0 <= i < len(candidates):
                scores[i] = max(0.0, min(10.0, float(row["overall"])))
        except (KeyError, TypeError, ValueError):
            continue
    return scores


def _select_variant(ranked: List[tuple], min_score: float) -> tuple:
    """
    Pick among judge-eligible variants (score >= min_score) with the experiment bandit
    over hook patterns, so winning patterns get used more while others keep being
    tested. Falls back to the top-scored variant when the bandit has no opinion,
    fails, or fewer than two patterns are eligible. Returns (variant, score, selection).
    """
    top, top_score = ranked[0]
    # Only explore among near-equals: never trade a clearly better hook for a test.
    margin = float(os.getenv("HOOK_EXPLORE_MARGIN", "1.0"))
    # A lower-judged pattern may still win if real posts have proven it better than the top one.
    floor = max(min_score, top_score - margin)

    def _proven(variant: Dict[str, Any]) -> bool:
        try:
            from src import experiments
            stats = experiments.arm_stats("hook_pattern")
            mine = stats.get(str(variant.get("pattern") or "").strip().lower()) or {}
            best = stats.get(str(top.get("pattern") or "").strip().lower()) or {}
            need = int(os.getenv("EXPERIMENT_MIN_SAMPLES", "5"))
            return mine.get("n", 0) >= need and (mine.get("mean") or 0) > (best.get("mean") or 0)
        except Exception:  # noqa: BLE001 - no evidence means no exception to the margin
            return False

    eligible = [(c, s) for c, s in ranked if s >= floor or (s >= min_score and _proven(c))]
    patterns = []
    for c, _ in eligible:
        p = str(c.get("pattern") or "").strip().lower()
        if p and p not in patterns:
            patterns.append(p)
    if len(patterns) < 2:
        return top, top_score, "top_score"
    try:
        from src import experiments
        default = str(top.get("pattern") or "").strip().lower() or None
        arm = experiments.choose_arm("hook_pattern", patterns, default=default)
    except Exception as exc:  # noqa: BLE001 - selection must never break scripting
        logger.warning("[Hooks] experiment selection failed: %s", exc)
        return top, top_score, "top_score"
    for c, s in eligible:  # ranked order: best-scored variant of the chosen pattern
        if str(c.get("pattern") or "").strip().lower() == arm:
            return c, s, ("top_score" if c is top else "experiment")
    return top, top_score, "top_score"


def improve_hook(script: Dict[str, Any], source_text: str, fmt: str = "reel",
                 n: Optional[int] = None) -> Dict[str, Any]:
    """
    Return the script with `core_hook` replaced by the best grounded variant.
    Adds `hook_variants` (all scored candidates) and `hook_pattern`. Never raises.
    """
    if not llm_client.is_configured() or os.getenv("ENABLE_HOOK_ENGINE", "true").lower() not in ("1", "true", "yes", "on"):
        return script
    n = n or int(os.getenv("HOOK_VARIANTS", "6"))
    n = max(n, len(_patterns_for(script)))  # room for every pattern, incl. a paired audience question
    grounded = [source_text or "", *(str(script.get(k, "")) for k in
                ("title", "technical_mechanism", "engineering_implication", "benchmark_or_proof"))]
    original = str(script.get("core_hook", "")).strip()
    try:
        cands = _generate(script, source_text, fmt, n)
        if original:
            cands.append({"pattern": "scriptwriter", "text": original})
        valid = [c for c in cands if not hook_problems(c["text"], grounded)]
        rejected = [dict(c, problems=hook_problems(c["text"], grounded)) for c in cands if c not in valid]
        if not valid:
            logger.info("[Hooks] no variant passed checks; keeping scriptwriter hook")
            script["hook_variants"] = rejected
            return script
        scores = _judge(valid, script, fmt)
        # Measured 2026-12-08: the jargon hook ("...Qwen4Exp Blackwell FP8 QSA") lost 89% of viewers in
        # the first seconds vs 63% for a plain one. Two or more unexplained codes cost the hook 2 points.
        from src.evaluators.reel_postmortem import jargon_terms
        scores = [sc - 2.0 if len(jargon_terms(c["text"])) >= 2 else sc for c, sc in zip(valid, scores)]
        ranked = sorted(zip(valid, scores), key=lambda x: x[1], reverse=True)
        min_score = float(os.getenv("HOOK_MIN_SCORE", "6.5"))
        best, best_score, selection = _select_variant(ranked, min_score)
        script["hook_variants"] = [dict(c, score=s) for c, s in ranked] + rejected
        script["hook_pattern"] = best["pattern"]
        script["hook_score"] = best_score
        script["hook_selection"] = selection
        if best_score >= min_score:
            script["core_hook"] = best["text"]
            logger.info("[Hooks] picked %s hook (%.1f, %s): %s", best["pattern"], best_score, selection, best["text"])
        return script
    except (llm_client.LLMError, llm_client.LLMUnavailable) as exc:
        logger.warning("[Hooks] hook optimisation skipped: %s", exc)
        return script
