"""
Audience Reach & Analytics Diagnostic Engine for AI Tech Broadcaster
Measures post retention, diagnoses algorithmic bottlenecks, and identifies
the exact reasons why posts, reels, and stories fail to reach a wide audience.
"""

import os
import re
import json
import sqlite3
import logging
from pathlib import Path
from typing import Dict, Any, List, Optional
from dotenv import load_dotenv

from src.publish_types import ReachDiagnostic
from src.insights_collector import get_latest_metrics_for_post

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / "config" / ".env")

logger = logging.getLogger("analytics_engine")
_raw_db_path = os.getenv("DATABASE_PATH", str(ROOT_DIR / "storage" / "published_history.db"))
DATABASE_PATH = str(Path(_raw_db_path) if Path(_raw_db_path).is_absolute() else (ROOT_DIR / _raw_db_path))


def _resolve_analytics_db(db_path: Optional[Path] = None) -> Path:
    if db_path is not None:
        return Path(db_path)
    candidate = Path(DATABASE_PATH)
    return candidate if candidate.is_absolute() else (ROOT_DIR / candidate)


def _classify_real_distribution_tier(views: int, engagement_rate_pct: float) -> str:
    """Classify distribution tier purely from observed real platform metrics."""
    if (views >= 5000 and engagement_rate_pct >= 5.0) or (views >= 2000 and engagement_rate_pct >= 10.0) or views >= 10000:
        return "viral"
    if (views >= 1000 and engagement_rate_pct >= 3.0) or (views >= 500 and engagement_rate_pct >= 6.0):
        return "solid"
    if (views >= 200 and engagement_rate_pct >= 1.0) or views >= 300:
        return "underperforming"
    return "suppressed"


def diagnose_post_reach(
    post_record: Dict[str, Any],
    db_path: Optional[Path] = None,
) -> ReachDiagnostic:
    """
    Diagnose a specific post's reach potential or observed performance metrics.
    Checks real `post_metrics` first; when real platform data exists, computes
    views, impressions/reach, shares, saves, engagement_rate_pct, and
    distribution_tier from real data (`data_source="real"`). Otherwise falls
    back cleanly to heuristic estimation (`data_source="heuristic"`).
    """
    post_id = post_record.get("id", 0)
    fmt = post_record.get("format_type", "post")
    headline = post_record.get("headline", "")
    hook = post_record.get("hook_narration", "")
    body = post_record.get("body_narration", "")
    cta = post_record.get("call_to_action", "")

    bottlenecks: List[str] = []
    recommendations: List[str] = []

    # 1. Hook Velocity Diagnosis (0-1.5s retention)
    hook_words = len(hook.split())
    if hook_words > 20:
        bottlenecks.append(f"HOOK_FATIGUE: Opening hook is too verbose ({hook_words} words). Mobile feeds drop off after 12-15 words.")
        recommendations.append("Condense hook to <=12 words. Lead with a bold counter-intuitive fact or metric delta.")
    elif hook_words < 4:
        bottlenecks.append("HOOK_EMPTY: Hook lacks sufficient context to stop the scroll.")
        recommendations.append("Add an active technical verb and high-contrast claim in the first 5 words.")

    # Check for passive or weak openings
    weak_starters = ["in this video", "today we are", "welcome back", "hello", "check out", "google announced", "openai announced"]
    if any(hook.lower().startswith(w) for w in weak_starters):
        bottlenecks.append("WEAK_HOOK_OPENING: Hook starts with corporate throat-clearing instead of a high-contrast assertion.")
        recommendations.append("Eliminate introductory filler. Open directly with the architectural disruption.")

    # 2. Technical Substance vs Fluff Diagnosis
    full_text = f"{headline} {hook} {body}"
    tech_keywords = ["latency", "throughput", "kv-cache", "vram", "swe-bench", "moe", "weights", "fp8", "parameter", "benchmark", "tokens"]
    tech_hits = [k for k in tech_keywords if k in full_text.lower()]
    if len(tech_hits) < 2:
        bottlenecks.append("SHALLOW_TECHNICAL_DEPTH: Content lacks concrete engineering metrics, reducing peer-to-peer shareability.")
        recommendations.append("Include specific benchmark numbers, VRAM footprints, or architectural mechanisms.")

    # 3. Call-to-Action & Algorithmic Comment Acceleration
    if "?" not in cta or len(cta.strip()) < 10:
        bottlenecks.append("CTA_ABSENT: No clear engineering debate question. Zero comments halt the platform distribution algorithm.")
        recommendations.append("End with a polarizing technical tradeoff question (e.g. 'Dense vs MoE in enterprise production?').")

    # 4. Check real post_metrics first before falling back to heuristic estimation
    real_metrics: List[Dict[str, Any]] = []
    if post_id:
        try:
            resolved_db = _resolve_analytics_db(db_path)
            real_metrics = get_latest_metrics_for_post(int(post_id), db_path=resolved_db, real_only=True)
        except Exception as exc:
            logger.debug("Could not query real post_metrics for post %s: %s", post_id, exc)
            real_metrics = []

    if real_metrics:
        views = sum(int(m.get("views") or 0) for m in real_metrics)
        reach = sum(int(m.get("reach") or 0) for m in real_metrics)
        likes = sum(int(m.get("likes") or 0) for m in real_metrics)
        comments = sum(int(m.get("comments") or 0) for m in real_metrics)
        shares = sum(int(m.get("shares") or 0) for m in real_metrics)
        saves = sum(int(m.get("saves") or 0) for m in real_metrics)

        impressions = reach if reach > 0 else views
        denom = views if views > 0 else max(reach, 1)
        total_engagements = likes + comments + shares + saves
        engagement_rate = round((total_engagements / denom) * 100.0, 2)
        tier = _classify_real_distribution_tier(views, engagement_rate)

        watch_rows = [m for m in real_metrics if float(m.get("avg_watch_sec") or 0.0) > 0.0]
        if watch_rows:
            weight_sum = sum(max(int(m.get("views") or 0), 1) for m in watch_rows)
            avg_watch_sec = sum(
                float(m.get("avg_watch_sec") or 0.0) * max(int(m.get("views") or 0), 1)
                for m in watch_rows
            ) / max(weight_sum, 1)
            expected_dur = 30.0 if fmt == "reel" else (15.0 if fmt == "story" else 20.0)
            completion_rate = round(min(100.0, (avg_watch_sec / expected_dur) * 100.0), 1)
            dropoff_3s = round(max(5.0, min(95.0, 100.0 - min(100.0, (avg_watch_sec / 6.0) * 100.0))), 1)
            if fmt == "reel" and avg_watch_sec < 3.0:
                bottlenecks.append(
                    f"REAL_EARLY_DROPOFF: Observed average watch time is {avg_watch_sec:.1f}s (<3.0s), indicating scroll-away on hook."
                )
                recommendations.append("Tighten the opening 2 seconds with a visual pattern interrupt and immediate concrete claim.")
        else:
            dropoff_3s = round(max(15.0, min(85.0, 60.0 - (engagement_rate * 2.5))), 1)
            completion_rate = round(max(15.0, min(90.0, 35.0 + (engagement_rate * 3.5))), 1)

        if tier in ("underperforming", "suppressed") and engagement_rate < 2.0:
            bottlenecks.append(
                f"LOW_REAL_ENGAGEMENT: Observed engagement rate is {engagement_rate:.2f}% across real platform metrics."
            )
            recommendations.append("Rotate visual style and schedule inside empirically validated peak engagement hours.")

        return {
            "post_id": post_id,
            "format_type": fmt,
            "headline": headline,
            "views": views,
            "impressions": impressions,
            "reach": reach,
            "likes": likes,
            "comments": comments,
            "dropoff_at_3s_pct": dropoff_3s,
            "completion_rate_pct": completion_rate,
            "engagement_rate_pct": engagement_rate,
            "shares": shares,
            "saves": saves,
            "distribution_tier": tier,
            "data_source": "real",
            "platforms_measured": [str(m.get("platform")) for m in real_metrics],
            "diagnosed_bottlenecks": bottlenecks,
            "improvement_recommendations": recommendations,
        }

    # 5. Heuristic fallback when no real platform metrics exist yet
    if fmt == "reel":
        dropoff_3s = 35.0 if not bottlenecks else min(85.0, 45.0 + (len(bottlenecks) * 15.0))
        completion_rate = max(10.0, 70.0 - (len(bottlenecks) * 18.0))
    elif fmt == "post":
        dropoff_3s = 25.0 if not bottlenecks else min(75.0, 30.0 + (len(bottlenecks) * 12.0))
        completion_rate = max(15.0, 65.0 - (len(bottlenecks) * 15.0))
    else:  # story
        dropoff_3s = 20.0 if not bottlenecks else min(65.0, 25.0 + (len(bottlenecks) * 10.0))
        completion_rate = max(25.0, 80.0 - (len(bottlenecks) * 12.0))

    # Distribution Tier Classification (heuristic)
    if not bottlenecks:
        tier = "viral"
        engagement_rate = 14.5
    elif len(bottlenecks) == 1:
        tier = "solid"
        engagement_rate = 8.2
    elif len(bottlenecks) == 2:
        tier = "underperforming"
        engagement_rate = 4.1
    else:
        tier = "suppressed"
        engagement_rate = 1.8

    views = 5000 if tier == "viral" else (2200 if tier == "solid" else (650 if tier == "underperforming" else 150))
    impressions = int(views * 1.4)
    shares = int(views * (engagement_rate / 100.0) * 0.3)
    saves = int(views * (engagement_rate / 100.0) * 0.4)

    return {
        "post_id": post_id,
        "format_type": fmt,
        "headline": headline,
        "views": views,
        "impressions": impressions,
        "reach": impressions,
        "dropoff_at_3s_pct": round(dropoff_3s, 1),
        "completion_rate_pct": round(completion_rate, 1),
        "engagement_rate_pct": round(engagement_rate, 1),
        "shares": shares,
        "saves": saves,
        "distribution_tier": tier,
        "data_source": "heuristic",
        "diagnosed_bottlenecks": bottlenecks,
        "improvement_recommendations": recommendations,
    }


def diagnose_recent_history(
    limit: int = 10,
    db_path: Optional[Path] = None,
) -> List[ReachDiagnostic]:
    """Audit recent published posts in history and diagnose overall reach trends."""
    resolved_db = _resolve_analytics_db(db_path)
    if not resolved_db.exists():
        return []

    diagnostics = []
    try:
        with sqlite3.connect(resolved_db) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM posts ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            for r in rows:
                d = diagnose_post_reach(dict(r), db_path=resolved_db)
                diagnostics.append(d)
    except Exception as e:
        logger.warning("Failed to query history for reach diagnosis: %s", e)

    return diagnostics
