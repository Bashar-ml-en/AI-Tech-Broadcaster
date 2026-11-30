"""
Multi-Style Visual Rotator & Performance-Weighted Bandit Engine for AI Tech Broadcaster.

Provides:
- Canonical `STYLES` tuple and `STYLE_THEMES` structured visual theme table shared by
  `carousel_generator.py` (1080x1350 carousels & 1080x1920 stories) and
  `video_synthesizer.py` (1080x1920 30fps stabilized CEO presenter reels).
- `pick_style()`: SQLite-backed rotation with a strict non-repetition rule (NEVER repeats
  either of the last 2 styles on the same platform) and performance-weighted bandit
  selection with a >=15% exploration floor when real `post_metrics` exist.
- `record_style_use()` and `get_style_stats()` for analytics & `manage.py styles --stats`.
"""

from __future__ import annotations

import math
import os
import random
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / "config" / ".env")

DATABASE_PATH = Path(os.getenv("DATABASE_PATH", str(ROOT_DIR / "storage" / "published_history.db")))

STYLES: Tuple[str, ...] = ("keynote", "cyberpunk", "minimalist", "news_desk")
MIN_EXPLORE_RATE: float = 0.15

STYLE_THEMES: Dict[str, Dict[str, Any]] = {
    "keynote": {
        "name": "keynote",
        "badge_label": "KEYNOTE STAGE",
        "hud_accent_style": "spotlight_glass",
        "lower_third_tag": "AI News Brief",
        "bg_gradient_top": (16, 26, 54),
        "bg_gradient_bottom": (8, 14, 32),
        "grid_color": (32, 48, 86),
        "stage_tint_rgb": (24, 52, 112),
        "stage_tint_alpha": 0.08,
        "card_fill": (255, 255, 255),
        "card_sub_fill": (244, 247, 252),
        "card_outline": (203, 213, 225),
        "card_shadow": (14, 18, 44),
        "hud_fill": (12, 20, 38),
        "hud_outline": (56, 189, 248),
        "hud_accent_rgb": (56, 189, 248),
        "hud_text_rgb": (255, 255, 255),
        "hud_muted_rgb": (168, 182, 204),
        "accent_rgb": (14, 165, 233),
        "secondary_accent_rgb": (99, 102, 241),
        "text_rgb": (15, 23, 42),
        "muted_text_rgb": (71, 85, 105),
        "title_on_bg_rgb": (255, 255, 255),
        "title_shadow_rgb": (8, 12, 24),
        "caption_highlight_rgb": (37, 99, 235),
        "caption_text_rgb": (255, 255, 255),
        "caption_bg_rgb": (8, 12, 24),
        "tag_bg_rgb": (238, 242, 255),
        "tag_text_rgb": (67, 56, 202),
    },
    "cyberpunk": {
        "name": "cyberpunk",
        "badge_label": "CYBERNETIC LAB",
        "hud_accent_style": "neon_grid",
        "lower_third_tag": "Cybernetic Architecture Signal",
        "bg_gradient_top": (10, 8, 28),
        "bg_gradient_bottom": (24, 8, 46),
        "grid_color": (38, 28, 76),
        "stage_tint_rgb": (0, 180, 216),
        "stage_tint_alpha": 0.12,
        "card_fill": (17, 20, 38),
        "card_sub_fill": (26, 30, 56),
        "card_outline": (0, 229, 255),
        "card_shadow": (5, 4, 14),
        "hud_fill": (12, 10, 28),
        "hud_outline": (0, 229, 255),
        "hud_accent_rgb": (0, 229, 255),
        "hud_text_rgb": (240, 253, 255),
        "hud_muted_rgb": (148, 196, 212),
        "accent_rgb": (0, 229, 255),
        "secondary_accent_rgb": (236, 72, 153),
        "text_rgb": (241, 245, 249),
        "muted_text_rgb": (172, 188, 212),
        "title_on_bg_rgb": (240, 253, 255),
        "title_shadow_rgb": (4, 4, 12),
        "caption_highlight_rgb": (236, 72, 153),
        "caption_text_rgb": (255, 255, 255),
        "caption_bg_rgb": (8, 6, 20),
        "tag_bg_rgb": (22, 34, 62),
        "tag_text_rgb": (0, 229, 255),
    },
    "minimalist": {
        "name": "minimalist",
        "badge_label": "SWISS EDITORIAL",
        "hud_accent_style": "swiss_hairline",
        "lower_third_tag": "Minimalist Tech Brief",
        "bg_gradient_top": (244, 246, 250),
        "bg_gradient_bottom": (224, 230, 240),
        "grid_color": (210, 218, 230),
        "stage_tint_rgb": (214, 224, 238),
        "stage_tint_alpha": 0.10,
        "card_fill": (255, 255, 255),
        "card_sub_fill": (246, 248, 251),
        "card_outline": (30, 41, 59),
        "card_shadow": (176, 186, 202),
        "hud_fill": (24, 28, 36),
        "hud_outline": (203, 213, 225),
        "hud_accent_rgb": (226, 232, 240),
        "hud_text_rgb": (248, 250, 252),
        "hud_muted_rgb": (186, 196, 210),
        "accent_rgb": (30, 64, 175),
        "secondary_accent_rgb": (15, 23, 42),
        "text_rgb": (15, 23, 42),
        "muted_text_rgb": (71, 85, 105),
        "title_on_bg_rgb": (15, 23, 42),
        "title_shadow_rgb": (226, 232, 240),
        "caption_highlight_rgb": (245, 247, 250),
        "caption_text_rgb": (15, 23, 42),
        "caption_bg_rgb": (18, 22, 30),
        "tag_bg_rgb": (226, 232, 240),
        "tag_text_rgb": (15, 23, 42),
    },
    "news_desk": {
        "name": "news_desk",
        "badge_label": "BREAKING DESK",
        "hud_accent_style": "broadcast_ticker",
        "lower_third_tag": "Breaking AI News Desk",
        "bg_gradient_top": (12, 22, 46),
        "bg_gradient_bottom": (22, 36, 70),
        "grid_color": (32, 50, 92),
        "stage_tint_rgb": (18, 42, 92),
        "stage_tint_alpha": 0.14,
        "card_fill": (250, 251, 254),
        "card_sub_fill": (238, 242, 250),
        "card_outline": (220, 38, 38),
        "card_shadow": (8, 14, 30),
        "hud_fill": (14, 24, 48),
        "hud_outline": (245, 158, 11),
        "hud_accent_rgb": (251, 191, 36),
        "hud_text_rgb": (255, 255, 255),
        "hud_muted_rgb": (203, 213, 225),
        "accent_rgb": (220, 38, 38),
        "secondary_accent_rgb": (245, 158, 11),
        "text_rgb": (15, 23, 42),
        "muted_text_rgb": (64, 78, 102),
        "title_on_bg_rgb": (255, 255, 255),
        "title_shadow_rgb": (8, 14, 30),
        "caption_highlight_rgb": (220, 38, 38),
        "caption_text_rgb": (255, 255, 255),
        "caption_bg_rgb": (10, 18, 38),
        "tag_bg_rgb": (254, 226, 226),
        "tag_text_rgb": (185, 28, 28),
    },
}


def get_style_theme(style: Optional[str] = None) -> Dict[str, Any]:
    """Return the structured visual theme dict for `style`, defaulting safely to `'keynote'`."""
    key = (style or "keynote").strip().lower()
    if key not in STYLE_THEMES:
        key = "keynote"
    return STYLE_THEMES[key]


def _resolve_db_path(db_path: Optional[Path] = None) -> Path:
    resolved = Path(db_path) if db_path is not None else DATABASE_PATH
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return resolved


def ensure_style_history_schema(db_path: Optional[Path] = None) -> Path:
    """Idempotently create the `style_history` SQLite table and index."""
    resolved = _resolve_db_path(db_path)
    with sqlite3.connect(resolved) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS style_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                platform TEXT,
                format_type TEXT,
                style TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_style_history_platform_id
                ON style_history(platform, id DESC)
            """
        )
        # Readers below query post_metrics; make sure it exists (no-op if it does).
        from src.insights_collector import apply_metrics_schema

        apply_metrics_schema(conn)
        conn.commit()
    return resolved


def _get_recent_styles(conn: sqlite3.Connection, platform: str, count: int = 2) -> List[str]:
    """
    Return up to `count` most recent styles used on `platform`, collapsing consecutive
    duplicate inserts (e.g. if a caller invokes both `pick_style()` and `record_style_use()`).
    """
    rows = conn.execute(
        """
        SELECT style FROM style_history
        WHERE LOWER(platform) = ?
        ORDER BY id DESC
        LIMIT 16
        """,
        (platform,),
    ).fetchall()

    recent: List[str] = []
    for (raw_style,) in rows:
        s_norm = (raw_style or "").strip().lower()
        if s_norm not in STYLES:
            continue
        if not recent or recent[-1] != s_norm:
            recent.append(s_norm)
        if len(recent) >= count:
            break
    return recent


def _compute_row_performance(
    views: float,
    reach: float,
    likes: float,
    comments: float,
    shares: float,
    saves: float,
    avg_watch_sec: float,
) -> Tuple[float, float]:
    """
    Return `(engagement_rate, composite_score)` for a single real `post_metrics` row.
    Matches the weighted engagement formula `(likes + 2*comments + 3*shares + 3*saves) / max(views, reach, 1)`.
    """
    denom = max(float(views), float(reach), 1.0)
    weighted_eng = float(likes) + 2.0 * float(comments) + 3.0 * float(shares) + 3.0 * float(saves)
    eng_rate = weighted_eng / denom
    watch_bonus = 0.002 * min(max(float(avg_watch_sec), 0.0), 60.0)
    reach_scale = 1.0 + 0.15 * math.log1p(denom)
    composite = eng_rate * reach_scale + watch_bonus + 1e-4 * math.log1p(denom)
    return eng_rate, composite


def _load_real_style_performance(
    conn: sqlite3.Connection,
    platform: Optional[str] = None,
) -> Dict[str, Dict[str, float]]:
    """
    Query `post_metrics` for rows where `data_source = 'real'` and aggregate per style.
    Returns `{}` if `post_metrics` does not exist or has zero real rows.
    """
    tbl = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='post_metrics'"
    ).fetchone()
    if not tbl:
        return {}

    cols_info = conn.execute("PRAGMA table_info(post_metrics)").fetchall()
    col_names = {row[1].lower() for row in cols_info}
    if "style" not in col_names or "data_source" not in col_names:
        return {}

    def _col(name: str) -> str:
        return name if name in col_names else f"0 AS {name}"

    plat_expr = "platform" if "platform" in col_names else "'' AS platform"
    query = f"""
        SELECT
            LOWER(TRIM(style)) AS style,
            LOWER(TRIM(COALESCE({plat_expr}, ''))) AS platform,
            COALESCE({_col('views')}, 0),
            COALESCE({_col('reach')}, 0),
            COALESCE({_col('likes')}, 0),
            COALESCE({_col('comments')}, 0),
            COALESCE({_col('shares')}, 0),
            COALESCE({_col('saves')}, 0),
            COALESCE({_col('avg_watch_sec')}, 0.0)
        FROM post_metrics
        WHERE LOWER(TRIM(COALESCE(data_source, ''))) = 'real'
          AND style IS NOT NULL
          AND TRIM(style) != ''
    """
    rows = conn.execute(query).fetchall()
    if not rows:
        return {}

    valid_rows = [r for r in rows if r[0] in STYLES]
    if not valid_rows:
        return {}

    # Prefer platform-specific metrics if that platform already has real samples;
    # otherwise fall back to cross-platform real metrics.
    selected_rows = valid_rows
    if platform:
        plat_norm = platform.strip().lower()
        plat_rows = [r for r in valid_rows if r[1] == plat_norm]
        if plat_rows:
            selected_rows = plat_rows

    buckets: Dict[str, List[Tuple[float, float, float, float, float, float, float, float, float]]] = {}
    for style_val, _plat, views, reach, likes, comments, shares, saves, watch_sec in selected_rows:
        eng_rate, score = _compute_row_performance(views, reach, likes, comments, shares, saves, watch_sec)
        buckets.setdefault(style_val, []).append(
            (float(views), float(reach), float(likes), float(comments), float(shares), float(saves), float(watch_sec), eng_rate, score)
        )

    summary: Dict[str, Dict[str, float]] = {}
    for style_val, items in buckets.items():
        n = float(len(items))
        summary[style_val] = {
            "samples": int(len(items)),
            "avg_views": sum(x[0] for x in items) / n,
            "avg_reach": sum(x[1] for x in items) / n,
            "avg_likes": sum(x[2] for x in items) / n,
            "avg_comments": sum(x[3] for x in items) / n,
            "avg_shares": sum(x[4] for x in items) / n,
            "avg_saves": sum(x[5] for x in items) / n,
            "avg_watch_sec": sum(x[6] for x in items) / n,
            "avg_engagement_rate": sum(x[7] for x in items) / n,
            "avg_performance_score": sum(x[8] for x in items) / n,
        }
    return summary


def record_style_use(
    style: str,
    platform: str = "instagram",
    format_type: str = "reel",
    db_path: Optional[Path] = None,
) -> None:
    """Persist a style usage event into SQLite table `style_history`."""
    style_norm = (style or "").strip().lower()
    if style_norm not in STYLES:
        raise ValueError(f"Unsupported style {style!r}; expected one of {STYLES}")

    plat_norm = (platform or "instagram").strip().lower()
    fmt_norm = (format_type or "reel").strip().lower()
    resolved = ensure_style_history_schema(db_path)

    with sqlite3.connect(resolved) as conn:
        conn.execute(
            "INSERT INTO style_history (platform, format_type, style) VALUES (?, ?, ?)",
            (plat_norm, fmt_norm, style_norm),
        )
        conn.commit()


def pick_style(
    platform: str = "instagram",
    format_type: str = "reel",
    db_path: Optional[Path] = None,
    explore_rate: float = 0.20,
    rng: Optional[random.Random] = None,
    record: bool = True,
) -> str:
    """
    Choose the next visual style for `(platform, format_type)`.

    Rules:
    1. HARD RULE: Never repeats either of the last 2 styles used on the same `platform`
       (unless fewer than 3 styles exist).
    2. When `post_metrics` exists and has `data_source='real'` rows for styles, applies
       performance-weighted bandit selection with an exploration floor >= 15%
       (`max(0.15, explore_rate)`).
    3. Otherwise cycles cleanly across `STYLES` so consecutive renders rotate smoothly.
    4. Records the selected style in `style_history` when `record=True` (default).
    """
    plat_norm = (platform or "instagram").strip().lower()
    fmt_norm = (format_type or "reel").strip().lower()
    resolved = ensure_style_history_schema(db_path)

    with sqlite3.connect(resolved) as conn:
        recent = _get_recent_styles(conn, plat_norm, count=2)

        if len(STYLES) >= 3:
            blocked = set(recent[:2])
        elif len(STYLES) == 2:
            blocked = set(recent[:1])
        else:
            blocked = set()

        eligible = [s for s in STYLES if s not in blocked]
        if not eligible:
            eligible = list(STYLES)

        perf_map = _load_real_style_performance(conn, platform=plat_norm)

        if perf_map:
            eff_explore = max(MIN_EXPLORE_RATE, min(1.0, float(explore_rate)))
            observed_scores = [v["avg_performance_score"] for v in perf_map.values()]
            mean_obs = sum(observed_scores) / len(observed_scores)
            max_obs = max(observed_scores)
            # Untested styles get a modest prior below the proven leader so winners are
            # favored while new styles stay competitive during exploration.
            untested_prior = min(mean_obs, max_obs * 0.5) if max_obs > 0 else 0.0

            raw_scores = [
                perf_map[s]["avg_performance_score"] if s in perf_map else untested_prior
                for s in eligible
            ]
            max_elig = max(raw_scores) if raw_scores else 0.0
            if max_elig > 0.0:
                sharpened = [(sc / max_elig) ** 2 for sc in raw_scores]
                denom = sum(sharpened)
                exploit_probs = [w / denom for w in sharpened]
            else:
                exploit_probs = [1.0 / len(eligible)] * len(eligible)

            uniform = 1.0 / len(eligible)
            final_probs = [
                (1.0 - eff_explore) * ep + eff_explore * uniform
                for ep in exploit_probs
            ]

            _rng = rng if rng is not None else random.Random()
            roll = _rng.random()
            cumulative = 0.0
            chosen = eligible[-1]
            for s, p in zip(eligible, final_probs):
                cumulative += p
                if roll <= cumulative:
                    chosen = s
                    break
        else:
            # Clean deterministic rotation across distinct styles
            if not recent:
                chosen = eligible[0]
            else:
                last_idx = STYLES.index(recent[0])
                chosen = eligible[0]
                for offset in range(1, len(STYLES) + 1):
                    cand = STYLES[(last_idx + offset) % len(STYLES)]
                    if cand in eligible:
                        chosen = cand
                        break

        if record:
            conn.execute(
                "INSERT INTO style_history (platform, format_type, style) VALUES (?, ?, ?)",
                (plat_norm, fmt_norm, chosen),
            )
            conn.commit()

    return chosen


def get_style_stats(db_path: Optional[Path] = None) -> Dict[str, Any]:
    """
    Return usage counts and average real performance metrics per style
    (used by `manage.py styles --stats` and diagnostic tools).
    """
    resolved = ensure_style_history_schema(db_path)

    usage_counts: Dict[str, int] = {s: 0 for s in STYLES}
    usage_by_platform: Dict[str, Dict[str, int]] = {s: {} for s in STYLES}

    with sqlite3.connect(resolved) as conn:
        rows = conn.execute(
            """
            SELECT LOWER(TRIM(style)), LOWER(TRIM(COALESCE(platform, 'unknown'))), COUNT(*)
            FROM style_history
            GROUP BY LOWER(TRIM(style)), LOWER(TRIM(COALESCE(platform, 'unknown')))
            """
        ).fetchall()
        for style_val, plat_val, cnt in rows:
            if style_val in usage_counts:
                usage_counts[style_val] += int(cnt)
                usage_by_platform[style_val][plat_val] = (
                    usage_by_platform[style_val].get(plat_val, 0) + int(cnt)
                )

        real_perf = _load_real_style_performance(conn, platform=None)

    styles_summary: Dict[str, Dict[str, Any]] = {}
    total_real_samples = 0
    best_style: Optional[str] = None
    best_score = -1.0

    for s in STYLES:
        perf = real_perf.get(s)
        samples = int(perf["samples"]) if perf else 0
        total_real_samples += samples
        avg_score = round(perf["avg_performance_score"], 4) if perf else 0.0
        if perf and samples > 0 and perf["avg_performance_score"] > best_score:
            best_score = perf["avg_performance_score"]
            best_style = s

        styles_summary[s] = {
            "usage_count": usage_counts[s],
            "usage_by_platform": usage_by_platform[s],
            "real_metric_samples": samples,
            "avg_views": round(perf["avg_views"], 1) if perf else 0.0,
            "avg_reach": round(perf["avg_reach"], 1) if perf else 0.0,
            "avg_likes": round(perf["avg_likes"], 1) if perf else 0.0,
            "avg_comments": round(perf["avg_comments"], 1) if perf else 0.0,
            "avg_shares": round(perf["avg_shares"], 1) if perf else 0.0,
            "avg_saves": round(perf["avg_saves"], 1) if perf else 0.0,
            "avg_engagement_rate": round(perf["avg_engagement_rate"], 4) if perf else 0.0,
            "avg_performance_score": avg_score,
            "badge_label": STYLE_THEMES[s]["badge_label"],
        }

    return {
        "styles": styles_summary,
        "total_uses": sum(usage_counts.values()),
        "total_real_samples": total_real_samples,
        "bandit_active": total_real_samples > 0,
        "top_style": best_style,
    }


def format_style_stats_table(stats: Dict[str, Any]) -> str:
    """Format `get_style_stats()` output as a clean terminal ASCII table."""
    lines = [
        "STYLE         | USES | REAL N | AVG VIEWS | ENG RATE | SCORE  | BADGE",
        "--------------+------+--------+-----------+----------+--------+----------------",
    ]
    styles_map = stats.get("styles", {})
    for s in STYLES:
        entry = styles_map.get(s, {})
        lines.append(
            f"{s:<13} | {entry.get('usage_count', 0):>4} | {entry.get('real_metric_samples', 0):>6} | "
            f"{entry.get('avg_views', 0.0):>9.1f} | {entry.get('avg_engagement_rate', 0.0) * 100:>7.2f}% | "
            f"{entry.get('avg_performance_score', 0.0):>6.3f} | {entry.get('badge_label', '')}"
        )
    mode = "PERFORMANCE BANDIT (>=15% explore)" if stats.get("bandit_active") else "CLEAN ROTATION (no real metrics yet)"
    lines.append(f"\nMode: {mode} | Total Uses: {stats.get('total_uses', 0)} | Top Style: {stats.get('top_style') or 'N/A'}")
    return "\n".join(lines)
