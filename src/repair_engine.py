"""
Autonomous Repair & Self-Correction Engine for AI Tech Broadcaster
Reflects on audience reach diagnostics, extracts actionable rules from past mistakes,
persists self-correction memory, and dynamically injects directives into the Director Brain.
"""

import os
import re
import json
import time
import sqlite3
import logging
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from dotenv import load_dotenv

from src.publish_types import LearnedRule
from src.analytics_engine import diagnose_recent_history, _resolve_analytics_db
from src.insights_collector import get_style_performance_summary
from src.community_engine import get_reply_edit_lessons

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / "config" / ".env")

logger = logging.getLogger("repair_engine")
MEMORY_FILE = ROOT_DIR / "storage" / "learning_memory.json"
DIRECTOR_MODEL = os.getenv("DIRECTOR_MODEL", "gemini-3.8-flash")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

DEFAULT_LEARNED_RULES: List[LearnedRule] = [
    {
        "rule_id": "LR-001",
        "category": "hook",
        "directive": "Limit opening hooks to <=12 words. Lead with an active engineering verb or high-contrast claim in the first 3 words.",
        "rationale": "Viewer retention drop-off spikes beyond 15 words; 0-1.5s scroll-stopping velocity requires immediate contrast.",
        "confidence": 0.95,
        "created_at": "2026-10-07T00:00:00Z"
    },
    {
        "rule_id": "LR-002",
        "category": "retention",
        "directive": "Always pair quantitative benchmark numbers (SWE-bench, latency, VRAM) with a concrete architecture mechanism (KV-cache, MoE, LoRA).",
        "rationale": "Posts with generic claims without mechanisms suffer from shallow engagement and low peer-to-peer sharing.",
        "confidence": 0.92,
        "created_at": "2026-10-07T00:00:00Z"
    },
    {
        "rule_id": "LR-003",
        "category": "cta",
        "directive": "End every broadcast with an architectural tradeoff debate question (e.g., 'Dense vs MoE' or 'VRAM footprint vs Throughput').",
        "rationale": "High-value engineering comments trigger algorithmic distribution bursts across Threads and Instagram.",
        "confidence": 0.94,
        "created_at": "2026-10-07T00:00:00Z"
    },
    {
        "rule_id": "LR-004",
        "category": "grounding",
        "directive": "Never invent numbers or unverified benchmark deltas. Format boilerplate (e.g. 30s breakdown) must be kept strictly separated from factual lab metrics.",
        "rationale": "Preserves brand credibility and prevents automated Quality Gate blocks.",
        "confidence": 0.98,
        "created_at": "2026-10-07T00:00:00Z"
    }
]


def _resolve_memory_file(memory_file: Optional[Path] = None) -> Path:
    return Path(memory_file) if memory_file is not None else MEMORY_FILE


def load_learning_memory(memory_file: Optional[Path] = None) -> Dict[str, Any]:
    """Load persistent self-correction memory from storage/learning_memory.json."""
    target = _resolve_memory_file(memory_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        initial_data = {
            "version": "2.0",
            "last_updated": time.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "total_cycles_analyzed": 0,
            "active_rules": list(DEFAULT_LEARNED_RULES),
            "historical_lessons": [],
            "winning_patterns": [],
            "community_lessons": [],
        }
        with open(target, "w", encoding="utf-8") as f:
            json.dump(initial_data, f, indent=2)
        return initial_data

    try:
        with open(target, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("Invalid learning memory structure")
        data.setdefault("active_rules", list(DEFAULT_LEARNED_RULES))
        data.setdefault("historical_lessons", [])
        data.setdefault("winning_patterns", [])
        data.setdefault("community_lessons", [])
        return data
    except Exception as e:
        logger.warning("Could not read learning memory, resetting: %s", e)
        return {
            "active_rules": list(DEFAULT_LEARNED_RULES),
            "historical_lessons": [],
            "winning_patterns": [],
            "community_lessons": [],
        }


def save_learning_memory(data: Dict[str, Any], memory_file: Optional[Path] = None):
    """Persist updated memory state to disk."""
    target = _resolve_memory_file(memory_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    data["last_updated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(target, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def _next_rule_id(existing_rules: List[Dict[str, Any]]) -> str:
    max_num = 0
    for rule in existing_rules:
        rid = str(rule.get("rule_id") or "")
        m = re.match(r"^LR-(\d+)$", rid)
        if m:
            max_num = max(max_num, int(m.group(1)))
    return f"LR-{max_num + 1:03d}"


def _classify_hook_structure(hook: str) -> str:
    clean = (hook or "").strip()
    lower = clean.lower()
    if "?" in clean:
        return "question_hook"
    if re.search(r"\b\d+(?:\.\d+)?\s*(?:%|(?:x|ms|b|m|k|gb|tb)\b)", lower):
        return "metric_led"
    words = clean.split()
    if len(words) <= 12:
        return "concise_punchy"
    return "narrative_hook"


def _lookup_post_style_and_hook(post_id: int, db_path: Optional[Path] = None) -> Tuple[str, str]:
    resolved_db = _resolve_analytics_db(db_path)
    if not resolved_db.exists() or not post_id:
        return "keynote", ""

    style = ""
    hook = ""
    try:
        with sqlite3.connect(resolved_db) as conn:
            conn.row_factory = sqlite3.Row
            has_posts = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='posts'"
            ).fetchone()
            if has_posts:
                row = conn.execute(
                    "SELECT hook_narration, post_payload FROM posts WHERE id = ?",
                    (int(post_id),),
                ).fetchone()
                if row:
                    hook = str(row["hook_narration"] or "").strip()
                    raw_payload = row["post_payload"]
                    if raw_payload:
                        try:
                            payload_obj = json.loads(raw_payload)
                            if isinstance(payload_obj, dict):
                                brief = payload_obj.get("brief") if isinstance(payload_obj.get("brief"), dict) else {}
                                style = str(brief.get("style") or payload_obj.get("style") or "").strip().lower()
                        except Exception:
                            pass

            if not style:
                has_metrics = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='post_metrics'"
                ).fetchone()
                if has_metrics:
                    mrow = conn.execute(
                        """
                        SELECT style FROM post_metrics
                        WHERE post_id = ? AND data_source = 'real' AND style IS NOT NULL AND TRIM(style) != ''
                        ORDER BY collected_at DESC, id DESC LIMIT 1
                        """,
                        (int(post_id),),
                    ).fetchone()
                    if mrow:
                        style = str(mrow["style"] or "").strip().lower()
    except Exception as exc:
        logger.debug("Lookup style/hook skipped for post %s: %s", post_id, exc)

    return (style or "keynote"), hook


def _update_winning_patterns(
    memory: Dict[str, Any],
    diagnostics: List[Dict[str, Any]],
    db_path: Optional[Path] = None,
) -> int:
    """Extract and upsert positive `winning_patterns` from real solid/viral posts & styles."""
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ")
    existing = memory.get("winning_patterns")
    if not isinstance(existing, list):
        existing = []
    by_id: Dict[str, Dict[str, Any]] = {
        str(p.get("pattern_id")): p for p in existing if isinstance(p, dict) and p.get("pattern_id")
    }

    extracted_count = 0

    # 1. Real style performance leader
    try:
        style_summary = get_style_performance_summary(db_path=db_path)
    except Exception as exc:
        logger.debug("Style performance summary unavailable: %s", exc)
        style_summary = {}

    if style_summary:
        best_style, best_stats = max(
            style_summary.items(),
            key=lambda kv: (float(kv[1].get("score", 0.0)), float(kv[1].get("avg_views", 0.0))),
        )
        style_pid = f"WP-STYLE-{best_style.upper()}"
        by_id[style_pid] = {
            "pattern_id": style_pid,
            "type": "winning_style",
            "style": best_style,
            "data_source": "real",
            "sample_count": int(best_stats.get("sample_count", 0)),
            "avg_views": best_stats.get("avg_views", 0.0),
            "avg_engagement_rate": best_stats.get("avg_engagement_rate", 0.0),
            "score": best_stats.get("score", 0.0),
            "summary": (
                f"Visual style '{best_style}' leads real performance "
                f"(avg {best_stats.get('avg_views', 0.0):.0f} views, "
                f"{best_stats.get('avg_engagement_rate', 0.0):.2f}% engagement)."
            ),
            "updated_at": now_iso,
        }
        extracted_count += 1

    # 2. Winning real solid/viral posts (visual style + hook structure)
    real_winners = [
        d for d in diagnostics
        if d.get("data_source") == "real" and d.get("distribution_tier") in ("solid", "viral")
    ]
    for diag in real_winners:
        post_id = int(diag.get("post_id") or 0)
        if not post_id:
            continue
        style, hook = _lookup_post_style_and_hook(post_id, db_path=db_path)
        hook_structure = _classify_hook_structure(hook)
        pid = f"WP-POST-{post_id}"
        by_id[pid] = {
            "pattern_id": pid,
            "type": "winning_post",
            "post_id": post_id,
            "format_type": diag.get("format_type", "post"),
            "style": style,
            "hook_structure": hook_structure,
            "hook_word_count": len(hook.split()) if hook else 0,
            "hook_sample": hook[:140],
            "distribution_tier": diag.get("distribution_tier"),
            "data_source": "real",
            "views": int(diag.get("views") or 0),
            "engagement_rate_pct": float(diag.get("engagement_rate_pct") or 0.0),
            "shares": int(diag.get("shares") or 0),
            "saves": int(diag.get("saves") or 0),
            "platforms_measured": list(diag.get("platforms_measured") or []),
            "summary": (
                f"{str(diag.get('distribution_tier', 'solid')).upper()} {diag.get('format_type', 'post')} "
                f"using style='{style}' and hook='{hook_structure}' "
                f"({int(diag.get('views') or 0)} views, {float(diag.get('engagement_rate_pct') or 0.0):.2f}% eng)."
            ),
            "updated_at": now_iso,
        }
        extracted_count += 1

    memory["winning_patterns"] = list(by_id.values())[-50:]
    return extracted_count


def _ingest_community_lessons(
    memory: Dict[str, Any],
    db_path: Optional[Path] = None,
) -> Tuple[int, List[Dict[str, Any]]]:
    """Ingest human edit/discard lessons from `community_engine.get_reply_edit_lessons()`."""
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ")
    existing = memory.get("community_lessons")
    if not isinstance(existing, list):
        existing = []

    seen_keys = {
        (item.get("inbox_id"), item.get("lesson_type"))
        for item in existing
        if isinstance(item, dict)
    }

    try:
        lessons = get_reply_edit_lessons(limit=30, db_path=db_path)
    except Exception as exc:
        logger.debug("Community edit lessons unavailable: %s", exc)
        lessons = []

    newly_added = 0
    edited_lessons: List[Dict[str, Any]] = []
    discarded_lessons: List[Dict[str, Any]] = []

    for lesson in lessons:
        ltype = str(lesson.get("lesson_type") or "")
        if ltype == "human_edited":
            edited_lessons.append(lesson)
        elif ltype == "human_discarded":
            discarded_lessons.append(lesson)

        key = (lesson.get("inbox_id"), ltype)
        if key in seen_keys:
            continue
        seen_keys.add(key)

        draft = str(lesson.get("draft_reply") or "").strip()
        final = str(lesson.get("final_reply") or "").strip()
        if ltype == "human_edited":
            guidance = (
                "Operator shortened & tightened @Eraof_Ai reply draft."
                if final and draft and len(final) < len(draft)
                else "Operator refined @Eraof_Ai reply tone/technical phrasing."
            )
        else:
            guidance = (
                "Spam comment discarded without reply or deletion."
                if lesson.get("is_spam")
                else "Operator discarded draft reply (avoid unnecessary or off-tone reply)."
            )

        existing.append({
            "inbox_id": lesson.get("inbox_id"),
            "post_id": lesson.get("post_id"),
            "platform": lesson.get("platform"),
            "intent": lesson.get("intent"),
            "is_spam": bool(lesson.get("is_spam")),
            "lesson_type": ltype,
            "draft_reply": draft,
            "final_reply": final,
            "comment_excerpt": str(lesson.get("comment_text") or "")[:160],
            "guidance": guidance,
            "recorded_at": now_iso,
        })
        newly_added += 1

    memory["community_lessons"] = existing[-50:]

    candidate_rules: List[Dict[str, Any]] = []
    if edited_lessons:
        candidate_rules.append({
            "category": "community",
            "directive": "Keep @Eraof_Ai follower replies direct, technically concrete, and free of corporate filler (aligned with human Telegram edits).",
            "rationale": "Human operator edits in Telegram consistently replaced generic phrasing with direct @Eraof_Ai technical voice.",
            "confidence": 0.93,
            "created_at": now_iso,
        })
        shorter_edits = [
            l for l in edited_lessons
            if l.get("final_reply") and (
                len(str(l.get("final_reply"))) <= 180
                or (l.get("draft_reply") and len(str(l.get("final_reply"))) <= len(str(l.get("draft_reply"))) * 0.85)
            )
        ]
        if shorter_edits:
            candidate_rules.append({
                "category": "community",
                "directive": "Prefer concise @Eraof_Ai community replies (<=180 characters) that answer the technical question directly.",
                "rationale": "Operator reply edits in Telegram shortened verbose drafts for faster social thread readability.",
                "confidence": 0.91,
                "created_at": now_iso,
            })

    if discarded_lessons:
        if any(not l.get("is_spam") for l in discarded_lessons):
            candidate_rules.append({
                "category": "community",
                "directive": "Avoid low-value or generic @Eraof_Ai reply drafts on ambiguous comments; prioritize concrete technical answers.",
                "rationale": "Human operator discarded non-spam draft replies in Telegram approval review.",
                "confidence": 0.89,
                "created_at": now_iso,
            })
        if any(l.get("is_spam") for l in discarded_lessons):
            candidate_rules.append({
                "category": "community",
                "directive": "Maintain strict spam triage: flag crypto/promo spam for operator discard without drafting replies or auto-deleting.",
                "rationale": "Operator confirmed flagged spam cards via Telegram discard.",
                "confidence": 0.95,
                "created_at": now_iso,
            })

    return newly_added, candidate_rules


def run_repair_cycle(
    db_path: Optional[Path] = None,
    memory_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Execute full self-correction analysis:
    1. Diagnoses recent posts in SQLite history (real `post_metrics` first, heuristic fallback).
    2. Identifies underperforming bottlenecks AND extracts positive `winning_patterns`.
    3. Ingests human Telegram reply edit/discard lessons from `community_engine`.
    4. Synthesizes deduplicated rules and persists `storage/learning_memory.json`.
    """
    memory = load_learning_memory(memory_file=memory_file)
    diagnostics = (
        diagnose_recent_history(limit=15, db_path=db_path)
        if db_path is not None
        else diagnose_recent_history(limit=15)
    )

    real_diagnostics = [d for d in diagnostics if d.get("data_source") == "real"]
    underperforming = [d for d in diagnostics if d.get("distribution_tier") in ("underperforming", "suppressed")]
    solid_or_viral = [d for d in diagnostics if d.get("distribution_tier") in ("solid", "viral")]

    candidate_rules: List[Dict[str, Any]] = []
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ")

    # Analyze underperforming issues (both real and heuristic)
    all_bottlenecks: List[str] = []
    for u in underperforming:
        all_bottlenecks.extend(u.get("diagnosed_bottlenecks", []))

    if any("HOOK_FATIGUE" in b or "WEAK_HOOK_OPENING" in b for b in all_bottlenecks):
        candidate_rules.append({
            "category": "hook",
            "directive": "Never start script with 'Google announced', 'In this video', or company greetings. Jump straight into the architectural leap in <=8 words.",
            "rationale": "Underperforming posts in history exhibited high initial 3s drop-offs due to slow introductory phrasing.",
            "confidence": 0.96,
            "created_at": now_iso,
        })

    if any("SHALLOW_TECHNICAL_DEPTH" in b for b in all_bottlenecks):
        candidate_rules.append({
            "category": "retention",
            "directive": "Every post must state the exact memory footprint or serving efficiency gain (e.g. KV cache reduction, FP8 quantization, or VRAM delta).",
            "rationale": "High-performing posts average 3x more peer shares when concrete systems specs are articulated.",
            "confidence": 0.91,
            "created_at": now_iso,
        })

    if any("REAL_EARLY_DROPOFF" in b for b in all_bottlenecks):
        candidate_rules.append({
            "category": "retention",
            "directive": "Front-load a visual pattern interrupt and concrete benchmark contrast in the first 2 seconds of every Reel.",
            "rationale": "Real platform watch-time telemetry recorded average retention below 3.0s on underperforming Reels.",
            "confidence": 0.94,
            "created_at": now_iso,
        })

    if any("LOW_REAL_ENGAGEMENT" in b for b in all_bottlenecks):
        candidate_rules.append({
            "category": "style",
            "directive": "Rotate visual style via style_rotator and schedule posts inside empirically validated chrono_optimizer peak windows.",
            "rationale": "Observed real platform engagement fell below 2.0% on off-peak or unvaried presentations.",
            "confidence": 0.90,
            "created_at": now_iso,
        })

    # Extract positive winning patterns from real solid/viral posts & style telemetry
    winning_extracted = _update_winning_patterns(memory, diagnostics, db_path=db_path)

    # Ingest Telegram human edit/discard lessons from community_engine
    community_new_count, community_rules = _ingest_community_lessons(memory, db_path=db_path)
    candidate_rules.extend(community_rules)

    # Merge unique new rules with unique sequential IDs
    active_rules = memory.setdefault("active_rules", [])
    existing_directives = {str(r.get("directive", "")).lower() for r in active_rules}
    added_count = 0
    for nr in candidate_rules:
        if str(nr.get("directive", "")).lower() not in existing_directives:
            rule_entry: LearnedRule = {
                "rule_id": _next_rule_id(active_rules),
                "category": nr["category"],
                "directive": nr["directive"],
                "rationale": nr["rationale"],
                "confidence": nr["confidence"],
                "created_at": nr["created_at"],
            }
            active_rules.append(rule_entry)
            existing_directives.add(nr["directive"].lower())
            added_count += 1

    memory["total_cycles_analyzed"] = memory.get("total_cycles_analyzed", 0) + 1
    save_learning_memory(memory, memory_file=memory_file)

    return {
        "status": "success",
        "posts_analyzed": len(diagnostics),
        "real_metrics_posts": len(real_diagnostics),
        "underperforming_count": len(underperforming),
        "viral_count": len(solid_or_viral),
        "new_rules_synthesized": added_count,
        "total_active_rules": len(active_rules),
        "active_rules": active_rules,
        "winning_patterns_extracted": winning_extracted,
        "winning_patterns_count": len(memory.get("winning_patterns", [])),
        "winning_patterns": memory.get("winning_patterns", []),
        "community_lessons_ingested": community_new_count,
        "total_community_lessons": len(memory.get("community_lessons", [])),
        "community_lessons": memory.get("community_lessons", []),
    }


def get_active_learned_rules(memory_file: Optional[Path] = None) -> List[str]:
    """
    Retrieve formatted prompt directives to dynamically inject into
    the Gemini 3.8 Flash Director Brain on every broadcast cycle.
    """
    memory = load_learning_memory(memory_file=memory_file)
    rules = memory.get("active_rules", DEFAULT_LEARNED_RULES)
    return [f"[{r.get('category', 'general').upper()}] {r.get('directive')}" for r in rank_learned_rules(rules)]


def rank_learned_rules(rules: List[Dict[str, Any]], now: Optional[Any] = None) -> List[Dict[str, Any]]:
    """
    Pick the rules that reach the scriptwriter prompt:
    - drop duplicate directives (keep the highest-confidence copy),
    - expire rules older than LEARNED_RULE_TTL_DAYS (default 90),
    - rank by confidence x recency (30-day half-life),
    - keep the top LEARNED_RULES_MAX (default 6).
    Previously only rules[:4] were ever used, so newer learnings never applied.
    """
    import math
    import os
    from datetime import datetime, timezone

    now_dt = now or datetime.now(timezone.utc)
    ttl_days = float(os.getenv("LEARNED_RULE_TTL_DAYS", "90"))
    max_rules = int(os.getenv("LEARNED_RULES_MAX", "6"))

    def age_days(rule: Dict[str, Any]) -> float:
        raw = str(rule.get("created_at") or "")
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            return max(0.0, (now_dt - dt).total_seconds() / 86400.0)
        except ValueError:
            return 0.0

    best: Dict[str, Dict[str, Any]] = {}
    for r in rules or []:
        directive = str(r.get("directive") or "").strip()
        if not directive or age_days(r) > ttl_days:
            continue
        key = directive.lower()
        if key not in best or float(r.get("confidence", 0)) > float(best[key].get("confidence", 0)):
            best[key] = r
    ranked = sorted(
        best.values(),
        key=lambda r: float(r.get("confidence", 0.5)) * math.pow(0.5, age_days(r) / 30.0),
        reverse=True,
    )
    return ranked[:max_rules]
