"""
Chrono Optimizer for AI Tech Broadcaster.

Provides platform x format optimal posting-window heatmaps calibrated for a
global US/EU technical audience with UTC+8 operator display, enhanced by a
smooth Bayesian empirical blend driven by real `post_metrics` rows.

Supported platforms ONLY: facebook, instagram, threads, tiktok, x.
Supported formats: reel, story, post.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from src.insights_collector import (
    SUPPORTED_PLATFORMS,
    apply_metrics_schema,
    resolve_db_path,
)

logger = logging.getLogger("chrono_optimizer")

SUPPORTED_FORMATS: Tuple[str, ...] = ("reel", "story", "post")
WEEKDAY_LABELS: Tuple[str, ...] = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

MIN_EMPIRICAL_SAMPLES: int = 8
PRIOR_WEIGHT: float = 2.0
EPV_MIDPOINT: float = 0.03
PEAK_THRESHOLD: float = 0.75

OPERATOR_UTC_OFFSET_HOURS: int = 8
OPERATOR_TZ = timezone(timedelta(hours=OPERATOR_UTC_OFFSET_HOURS))


def _validate_platform_format(platform: str, format_type: str) -> Tuple[str, str]:
    plat = (platform or "").strip().lower()
    fmt = (format_type or "reel").strip().lower()
    if plat not in SUPPORTED_PLATFORMS:
        raise ValueError(
            f"Unsupported platform '{platform}'. Supported platforms: {', '.join(SUPPORTED_PLATFORMS)}"
        )
    if fmt not in SUPPORTED_FORMATS:
        raise ValueError(
            f"Unsupported format_type '{format_type}'. Supported formats: {', '.join(SUPPORTED_FORMATS)}"
        )
    return plat, fmt


def _normalize_utc(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def to_operator_time(dt: datetime) -> datetime:
    """Convert any UTC (or aware/naive) datetime into operator UTC+8 display time."""
    return _normalize_utc(dt).astimezone(OPERATOR_TZ)


def compute_epv(
    views: int,
    likes: int,
    comments: int,
    shares: int,
    saves: int,
) -> float:
    """
    Compute weighted engagement-per-view:
      (likes + 2*comments + 3*shares + 3*saves) / max(views, 1)
    """
    numerator = (
        max(0, int(likes))
        + 2 * max(0, int(comments))
        + 3 * max(0, int(shares))
        + 3 * max(0, int(saves))
    )
    return numerator / max(int(views), 1)


def normalize_epv(epv: float, midpoint: float = EPV_MIDPOINT) -> float:
    """Smoothly map non-negative empirical EPV onto [0.0, 1.0)."""
    if epv <= 0.0:
        return 0.0
    return epv / (epv + midpoint)


def blend_slot_score(
    prior: float,
    epv_values: List[float],
    min_samples: int = MIN_EMPIRICAL_SAMPLES,
    prior_weight: float = PRIOR_WEIGHT,
) -> float:
    """
    Smooth Bayesian empirical blend for a single (platform, weekday, hour_utc) slot.

    - For fewer than `min_samples` (default 8) real rows, keeps 100% baseline prior
      so small-sample noise cannot destabilize scheduling.
    - Once `n >= min_samples`, smoothly shifts weight w = n / (n + prior_weight)
      toward the normalized empirical engagement-per-view score.
    """
    n = len(epv_values)
    if n < min_samples:
        return round(max(0.0, min(1.0, prior)), 4)

    mean_epv = sum(epv_values) / n
    emp_score = normalize_epv(mean_epv)
    w_emp = n / (n + prior_weight)
    blended = ((1.0 - w_emp) * prior) + (w_emp * emp_score)
    return round(max(0.0, min(1.0, blended)), 4)


def _build_matrix(
    hourly_utc: Tuple[float, ...],
    weekday_mult: Tuple[float, ...],
    weekend_override: Optional[Tuple[float, ...]] = None,
) -> List[List[float]]:
    if len(hourly_utc) != 24:
        raise ValueError("hourly_utc must have 24 entries")
    if len(weekday_mult) != 7:
        raise ValueError("weekday_mult must have 7 entries")
    matrix: List[List[float]] = []
    for wd in range(7):
        profile = weekend_override if (weekend_override is not None and wd >= 5) else hourly_utc
        mult = weekday_mult[wd]
        row = [round(max(0.08, min(0.98, val * mult)), 4) for val in profile]
        matrix.append(row)
    return matrix


# Calibrated 24h UTC profiles for Global US/EU Tech Audiences:
#   00-02 UTC: US Evening (19-21 EST / 16-18 PST)
#   03-06 UTC: US Late Night / EU Pre-Dawn (Global trough)
#   07-10 UTC: EU Morning Commute & Desk Check (08-11 CET)
#   13-16 UTC: US East Morning + EU Afternoon Overlap (Global Tech Super-Peak)
#   16-19 UTC: Silicon Valley Morning + US East Lunch
#   20-23 UTC: US Late Afternoon / Early Evening
_BASELINE_SPEC: Dict[Tuple[str, str], Tuple[Tuple[float, ...], Tuple[float, ...], Optional[Tuple[float, ...]]]] = {
    # ---------------- INSTAGRAM ----------------
    ("instagram", "reel"): (
        # 00    01    02    03    04    05    06    07    08    09    10    11
        # 12    13    14    15    16    17    18    19    20    21    22    23
        (
            0.80, 0.72, 0.45, 0.22, 0.16, 0.18, 0.26, 0.44, 0.62, 0.64, 0.56, 0.58,
            0.68, 0.78, 0.90, 0.94, 0.90, 0.84, 0.72, 0.65, 0.66, 0.74, 0.84, 0.86,
        ),
        (0.95, 1.02, 1.04, 1.02, 0.98, 0.96, 0.94),
        (
            0.76, 0.66, 0.42, 0.20, 0.15, 0.16, 0.22, 0.34, 0.48, 0.56, 0.60, 0.64,
            0.70, 0.76, 0.84, 0.88, 0.90, 0.88, 0.84, 0.78, 0.74, 0.76, 0.80, 0.80,
        ),
    ),
    ("instagram", "story"): (
        (
            0.76, 0.62, 0.38, 0.20, 0.15, 0.18, 0.30, 0.55, 0.76, 0.72, 0.60, 0.64,
            0.78, 0.86, 0.88, 0.82, 0.74, 0.82, 0.84, 0.72, 0.66, 0.70, 0.78, 0.82,
        ),
        (0.98, 1.02, 1.02, 1.00, 0.98, 0.95, 0.94),
        None,
    ),
    ("instagram", "post"): (
        (
            0.54, 0.44, 0.28, 0.16, 0.14, 0.16, 0.26, 0.48, 0.68, 0.70, 0.62, 0.64,
            0.74, 0.86, 0.94, 0.92, 0.86, 0.78, 0.66, 0.58, 0.56, 0.60, 0.64, 0.60,
        ),
        (0.96, 1.04, 1.05, 1.03, 0.95, 0.86, 0.84),
        None,
    ),
    # ---------------- FACEBOOK ----------------
    ("facebook", "reel"): (
        (
            0.72, 0.58, 0.36, 0.18, 0.15, 0.18, 0.28, 0.46, 0.62, 0.64, 0.58, 0.62,
            0.72, 0.80, 0.88, 0.92, 0.88, 0.82, 0.74, 0.70, 0.72, 0.78, 0.82, 0.78,
        ),
        (0.94, 1.00, 1.03, 1.02, 1.00, 0.98, 0.96),
        None,
    ),
    ("facebook", "story"): (
        (
            0.66, 0.52, 0.32, 0.18, 0.15, 0.18, 0.28, 0.50, 0.68, 0.66, 0.58, 0.64,
            0.76, 0.84, 0.88, 0.86, 0.80, 0.74, 0.72, 0.78, 0.80, 0.76, 0.70, 0.68,
        ),
        (0.96, 1.00, 1.02, 1.00, 0.98, 0.94, 0.92),
        None,
    ),
    ("facebook", "post"): (
        (
            0.48, 0.38, 0.24, 0.15, 0.14, 0.16, 0.28, 0.50, 0.68, 0.70, 0.64, 0.68,
            0.78, 0.88, 0.92, 0.90, 0.82, 0.72, 0.64, 0.58, 0.56, 0.58, 0.56, 0.52,
        ),
        (0.94, 1.02, 1.04, 1.03, 0.98, 0.86, 0.82),
        None,
    ),
    # ---------------- THREADS ----------------
    ("threads", "reel"): (
        (
            0.74, 0.62, 0.38, 0.20, 0.15, 0.16, 0.26, 0.48, 0.66, 0.68, 0.60, 0.62,
            0.72, 0.82, 0.90, 0.92, 0.88, 0.84, 0.76, 0.68, 0.68, 0.74, 0.80, 0.78,
        ),
        (0.98, 1.03, 1.04, 1.02, 0.96, 0.90, 0.88),
        None,
    ),
    ("threads", "story"): (
        (
            0.68, 0.56, 0.34, 0.18, 0.15, 0.18, 0.28, 0.52, 0.70, 0.68, 0.60, 0.64,
            0.74, 0.84, 0.88, 0.86, 0.82, 0.78, 0.72, 0.68, 0.70, 0.76, 0.78, 0.72,
        ),
        (0.98, 1.02, 1.02, 1.00, 0.96, 0.90, 0.88),
        None,
    ),
    ("threads", "post"): (
        (
            0.58, 0.46, 0.28, 0.16, 0.14, 0.16, 0.28, 0.54, 0.76, 0.78, 0.66, 0.66,
            0.76, 0.88, 0.94, 0.94, 0.90, 0.84, 0.74, 0.66, 0.64, 0.68, 0.70, 0.64,
        ),
        (1.00, 1.04, 1.04, 1.02, 0.96, 0.84, 0.82),
        None,
    ),
    # ---------------- TIKTOK ----------------
    ("tiktok", "reel"): (
        (
            0.90, 0.88, 0.76, 0.46, 0.24, 0.18, 0.22, 0.36, 0.52, 0.56, 0.52, 0.56,
            0.64, 0.70, 0.76, 0.80, 0.86, 0.90, 0.86, 0.78, 0.74, 0.78, 0.86, 0.92,
        ),
        (0.94, 0.98, 1.00, 1.02, 1.04, 1.04, 1.02),
        (
            0.92, 0.90, 0.80, 0.52, 0.28, 0.20, 0.22, 0.32, 0.46, 0.54, 0.58, 0.62,
            0.68, 0.74, 0.80, 0.84, 0.88, 0.90, 0.88, 0.84, 0.82, 0.84, 0.88, 0.94,
        ),
    ),
    ("tiktok", "story"): (
        (
            0.84, 0.78, 0.58, 0.34, 0.20, 0.16, 0.22, 0.38, 0.54, 0.56, 0.52, 0.58,
            0.66, 0.72, 0.78, 0.82, 0.86, 0.86, 0.82, 0.74, 0.72, 0.76, 0.82, 0.86,
        ),
        (0.96, 0.98, 1.00, 1.00, 1.02, 1.02, 1.00),
        None,
    ),
    ("tiktok", "post"): (
        (
            0.80, 0.74, 0.52, 0.30, 0.18, 0.16, 0.22, 0.40, 0.56, 0.58, 0.54, 0.58,
            0.66, 0.74, 0.80, 0.84, 0.86, 0.84, 0.78, 0.72, 0.70, 0.74, 0.80, 0.82,
        ),
        (0.96, 1.00, 1.02, 1.00, 1.00, 0.98, 0.96),
        None,
    ),
    # ---------------- YOUTUBE SHORTS ----------------
    # Heuristic priors (UTC): afternoon/evening Americas + Europe evening; replaced by
    # Bayesian learning from real post_metrics once enough Shorts exist.
    ("youtube", "reel"): (
        (
            0.78, 0.70, 0.56, 0.38, 0.24, 0.18, 0.20, 0.30, 0.42, 0.50, 0.52, 0.58,
            0.66, 0.74, 0.82, 0.88, 0.92, 0.94, 0.92, 0.88, 0.86, 0.88, 0.90, 0.86,
        ),
        (0.96, 0.98, 1.00, 1.00, 1.02, 1.06, 1.06),
        None,
    ),
    ("youtube", "story"): (
        (
            0.70, 0.62, 0.48, 0.32, 0.20, 0.16, 0.18, 0.28, 0.40, 0.48, 0.50, 0.54,
            0.62, 0.70, 0.78, 0.84, 0.88, 0.88, 0.86, 0.82, 0.80, 0.82, 0.84, 0.78,
        ),
        (0.96, 0.98, 1.00, 1.00, 1.02, 1.04, 1.04),
        None,
    ),
    ("youtube", "post"): (
        (
            0.66, 0.58, 0.44, 0.30, 0.20, 0.16, 0.18, 0.28, 0.40, 0.48, 0.52, 0.56,
            0.62, 0.70, 0.76, 0.82, 0.84, 0.84, 0.80, 0.76, 0.74, 0.76, 0.78, 0.72,
        ),
        (0.96, 0.98, 1.00, 1.00, 1.00, 1.02, 1.02),
        None,
    ),
    # ---------------- X ----------------
    ("x", "reel"): (
        (
            0.60, 0.48, 0.30, 0.18, 0.14, 0.16, 0.28, 0.52, 0.72, 0.74, 0.64, 0.66,
            0.74, 0.84, 0.92, 0.94, 0.90, 0.86, 0.76, 0.68, 0.66, 0.68, 0.68, 0.64,
        ),
        (1.00, 1.04, 1.04, 1.02, 0.96, 0.82, 0.80),
        None,
    ),
    ("x", "story"): (
        (
            0.56, 0.44, 0.28, 0.16, 0.14, 0.16, 0.30, 0.54, 0.74, 0.72, 0.62, 0.64,
            0.76, 0.86, 0.90, 0.88, 0.84, 0.78, 0.70, 0.68, 0.74, 0.76, 0.68, 0.60,
        ),
        (1.00, 1.02, 1.02, 1.00, 0.94, 0.82, 0.80),
        None,
    ),
    ("x", "post"): (
        (
            0.52, 0.42, 0.26, 0.15, 0.13, 0.16, 0.30, 0.58, 0.78, 0.80, 0.68, 0.68,
            0.78, 0.90, 0.96, 0.96, 0.92, 0.86, 0.74, 0.66, 0.64, 0.66, 0.64, 0.56,
        ),
        (1.00, 1.04, 1.05, 1.03, 0.95, 0.80, 0.78),
        None,
    ),
}

BASELINE_MATRICES: Dict[Tuple[str, str], List[List[float]]] = {
    key: _build_matrix(hourly, wd_mult, wknd)
    for key, (hourly, wd_mult, wknd) in _BASELINE_SPEC.items()
}


# Local-time profiles for a single-timezone audience (e.g. Malaysia, UTC+8): Instagram
# use there peaks at lunch (12-14) and in the evening (19-22), is low from 01-06, and
# is a little softer at weekends. Index = the audience's LOCAL hour, 0..23.
_LOCAL_SPEC: Dict[str, Tuple[Tuple[float, ...], Tuple[float, ...]]] = {
    "reel": (
        (0.42, 0.26, 0.16, 0.10, 0.10, 0.14, 0.28, 0.50, 0.60, 0.56, 0.52, 0.62,
         0.82, 0.84, 0.66, 0.58, 0.60, 0.66, 0.74, 0.84, 0.92, 0.94, 0.86, 0.62),
        (0.98, 1.00, 1.03, 1.03, 1.00, 0.97, 0.96),
    ),
    "story": (
        (0.40, 0.24, 0.15, 0.10, 0.10, 0.16, 0.34, 0.62, 0.80, 0.68, 0.56, 0.60,
         0.82, 0.82, 0.64, 0.56, 0.58, 0.66, 0.76, 0.84, 0.90, 0.88, 0.76, 0.56),
        (0.98, 1.00, 1.02, 1.02, 1.00, 0.97, 0.96),
    ),
    "post": (
        (0.36, 0.22, 0.14, 0.10, 0.10, 0.14, 0.28, 0.50, 0.62, 0.62, 0.58, 0.64,
         0.84, 0.82, 0.64, 0.56, 0.56, 0.62, 0.70, 0.80, 0.88, 0.86, 0.72, 0.50),
        (0.98, 1.02, 1.04, 1.03, 0.98, 0.92, 0.90),
    ),
}


def audience_utc_offset() -> Optional[int]:
    """AUDIENCE_UTC_OFFSET_HOURS (e.g. 8 for Malaysia). Unset = the global US/EU baseline."""
    raw = os.getenv("AUDIENCE_UTC_OFFSET_HOURS", "").strip()
    try:
        off = int(raw)
    except ValueError:
        return None
    return off if -12 <= off <= 14 else None


def _local_matrix(format_type: str, offset: int) -> List[List[float]]:
    """The local-time profile laid out on the UTC weekday x hour grid."""
    hourly, wd_mult = _LOCAL_SPEC[format_type]
    out: List[List[float]] = []
    for wd in range(7):
        row = []
        for hr in range(24):
            local = wd * 24 + hr + offset
            lwd, lhr = (local // 24) % 7, local % 24
            row.append(round(max(0.08, min(0.98, hourly[lhr] * wd_mult[lwd])), 4))
        out.append(row)
    return out


def baseline_matrix(platform: str, format_type: str) -> List[List[float]]:
    offset = audience_utc_offset()
    if offset is not None and format_type in _LOCAL_SPEC:
        return _local_matrix(format_type, offset)
    return BASELINE_MATRICES[(platform, format_type)]


def _load_empirical_slot_epvs(
    platform: str,
    db_path: Optional[Path] = None,
) -> Dict[Tuple[int, int], List[float]]:
    """Load real post_metrics EPV observations grouped by (weekday, posted_hour_utc)."""
    resolved_db = resolve_db_path(db_path)
    if not resolved_db.exists():
        return {}

    slots: Dict[Tuple[int, int], List[float]] = {}
    try:
        with sqlite3.connect(resolved_db) as conn:
            apply_metrics_schema(conn)

            rows = conn.execute(
                """
                SELECT weekday, posted_hour_utc, views, likes, comments, shares, saves
                FROM post_metrics
                WHERE platform = ?
                  AND data_source = 'real'
                  AND weekday IS NOT NULL
                  AND posted_hour_utc IS NOT NULL
                """,
                (platform,),
            ).fetchall()
            for wd, hr, views, likes, comments, shares, saves in rows:
                wd_i = int(wd)
                hr_i = int(hr)
                if 0 <= wd_i <= 6 and 0 <= hr_i <= 23:
                    epv = compute_epv(
                        views=int(views or 0),
                        likes=int(likes or 0),
                        comments=int(comments or 0),
                        shares=int(shares or 0),
                        saves=int(saves or 0),
                    )
                    slots.setdefault((wd_i, hr_i), []).append(epv)
    except sqlite3.Error as exc:
        logger.warning("[Chrono] Failed loading empirical metrics for %s: %s", platform, exc)
        return {}

    return slots


def heatmap(
    platform: str,
    format_type: str = "reel",
    db_path: Optional[Path] = None,
) -> List[List[float]]:
    """
    Return a 7x24 matrix (weekday 0=Mon..6=Sun x hour_utc 0..23) of slot scores
    in [0.0, 1.0], blending the US/EU tech baseline prior with empirical real
    `post_metrics` EPV whenever a slot has >= 8 real observations.
    """
    plat, fmt = _validate_platform_format(platform, format_type)
    base = baseline_matrix(plat, fmt)
    empirical = _load_empirical_slot_epvs(plat, db_path=db_path)

    result: List[List[float]] = []
    for wd in range(7):
        row: List[float] = []
        for hr in range(24):
            prior = base[wd][hr]
            epvs = empirical.get((wd, hr), [])
            row.append(blend_slot_score(prior, epvs))
        result.append(row)
    return result


def is_peak_window(
    platform: str,
    format_type: str = "reel",
    now: Optional[datetime] = None,
    db_path: Optional[Path] = None,
) -> bool:
    """Return True if `now` (UTC) falls inside an optimal peak posting window."""
    now_utc = _normalize_utc(now)
    grid = heatmap(platform, format_type=format_type, db_path=db_path)
    return grid[now_utc.weekday()][now_utc.hour] >= PEAK_THRESHOLD


def next_slot(
    platform: str,
    format_type: str = "reel",
    now: Optional[datetime] = None,
    db_path: Optional[Path] = None,
) -> datetime:
    """
    Return the next optimal UTC datetime (timezone-aware, strictly after `now`)
    for publishing `format_type` on `platform`.

    Scans forward hour-by-hour up to 7 days, locates the soonest contiguous
    peak window (score >= PEAK_THRESHOLD), and selects the highest-scoring hour
    within that window. Falls back to the global weekly argmax if all slots
    fall below threshold.
    """
    now_utc = _normalize_utc(now)
    grid = heatmap(platform, format_type=format_type, db_path=db_path)

    start = now_utc.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)

    in_window = False
    window_candidates: List[Tuple[float, datetime]] = []
    best_fallback: Tuple[float, datetime] = (-1.0, start)

    for offset in range(168):
        cand = start + timedelta(hours=offset)
        score = grid[cand.weekday()][cand.hour]
        if score > best_fallback[0]:
            best_fallback = (score, cand)

        if score >= PEAK_THRESHOLD:
            in_window = True
            window_candidates.append((score, cand))
        elif in_window:
            break

    if window_candidates:
        best_score, best_dt = max(window_candidates, key=lambda item: item[0])
        _ = best_score
        return best_dt

    return best_fallback[1]


def _score_to_ascii_glyph(score: float) -> str:
    if score >= PEAK_THRESHOLD:
        return "##"
    if score >= 0.55:
        return "++"
    if score >= 0.35:
        return "::"
    return ".."


def format_heatmap_ascii(
    platform: str,
    format_type: str = "reel",
    db_path: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> str:
    """
    Render a terminal-ready ASCII 7x24 heatmap showing both UTC hours and
    UTC+8 operator display hours, empirical learning coverage, and next optimal slot.
    """
    plat, fmt = _validate_platform_format(platform, format_type)
    grid = heatmap(plat, format_type=fmt, db_path=db_path)
    empirical = _load_empirical_slot_epvs(plat, db_path=db_path)
    learned_slots = sum(1 for vals in empirical.values() if len(vals) >= MIN_EMPIRICAL_SAMPLES)

    ref_now = _normalize_utc(now)
    nxt_utc = next_slot(plat, format_type=fmt, now=ref_now, db_path=db_path)
    nxt_op = to_operator_time(nxt_utc)

    utc_hdr = " ".join(f"{h:02d}" for h in range(24))
    op_hdr = " ".join(f"{(h + OPERATOR_UTC_OFFSET_HOURS) % 24:02d}" for h in range(24))

    lines = [
        f"=== Chrono Optimizer Heatmap: {plat.upper()} ({fmt}) ===",
        "Calibration: Global US/EU Tech Audience | Operator Display: UTC+8",
        f"UTC   | {utc_hdr}",
        f"UTC+8 | {op_hdr}",
        "------+" + ("-" * (len(utc_hdr) + 1)),
    ]

    for wd, label in enumerate(WEEKDAY_LABELS):
        cells = " ".join(_score_to_ascii_glyph(grid[wd][hr]) for hr in range(24))
        lines.append(f"{label:<5} | {cells}")

    lines.extend(
        [
            "------+" + ("-" * (len(utc_hdr) + 1)),
            f"Legend: .. low (<0.35)  :: mid (0.35-0.55)  ++ good (0.55-0.75)  ## peak (>={PEAK_THRESHOLD:.2f})",
            f"Empirical Bayesian slots active (n>={MIN_EMPIRICAL_SAMPLES}): {learned_slots}/168",
            (
                f"Next optimal slot: {nxt_utc.strftime('%Y-%m-%d %H:%M UTC')} "
                f"({nxt_op.strftime('%Y-%m-%d %H:%M UTC+8')})"
            ),
        ]
    )
    return "\n".join(lines)
