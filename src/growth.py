"""
Growth targets and pace: are the accounts on track for the 90-day plan?

- `config/goals.json` → "growth_plan": start date, baseline and day-30/60/90 milestones per platform
  (followers and monthly views). Unlisted platforms use the "default" milestones once they go live.
- `account_metrics` table: one follower snapshot per platform per day (Instagram via Composio today;
  other platforms plug in through SNAPSHOTTERS once connected).
- `pace()`: expected value today by straight-line interpolation between milestones, the actual value,
  and a status: ahead (>= 110 %), on_track (>= 90 %), behind (< 90 %), or no_data.

Read-only toward the platforms; never posts anything.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("growth")

ROOT = Path(__file__).resolve().parent.parent


def _db() -> str:
    raw = os.getenv("DATABASE_PATH", "storage/published_history.db")
    p = Path(raw)
    return str(p if p.is_absolute() else ROOT / p)


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS account_metrics (
            platform TEXT NOT NULL,
            day TEXT NOT NULL,
            followers INTEGER,
            following INTEGER,
            posts INTEGER,
            captured_at TEXT NOT NULL,
            PRIMARY KEY (platform, day)
        )"""
    )


# ------------------------------------------------------------------ snapshots
def _instagram_snapshot() -> Optional[Dict[str, Any]]:
    from src import publisher_composio
    if not publisher_composio.is_composio_instagram_configured():
        return None
    return publisher_composio.fetch_account_snapshot()


SNAPSHOTTERS: Dict[str, Callable[[], Optional[Dict[str, Any]]]] = {"instagram": _instagram_snapshot}


def snapshot_accounts(now: Optional[float] = None, db_path: Optional[str] = None,
                      snapshotters: Optional[Dict[str, Callable[[], Optional[Dict[str, Any]]]]] = None) -> Dict[str, Any]:
    """Store today's follower counts for every connected platform. Never raises."""
    now = now or time.time()
    day = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")
    out: Dict[str, Any] = {}
    for platform, fn in (snapshotters or SNAPSHOTTERS).items():
        try:
            snap = fn()
        except Exception as exc:  # noqa: BLE001 - one platform failing must not stop the others
            out[platform] = {"status": "error", "error": str(exc)[:200]}
            continue
        if not snap or snap.get("followers") is None:
            out[platform] = {"status": "not_connected"}
            continue
        try:
            with sqlite3.connect(db_path or _db()) as conn:
                ensure_schema(conn)
                conn.execute(
                    "INSERT OR REPLACE INTO account_metrics (platform, day, followers, following, posts, captured_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (platform, day, int(snap["followers"]), snap.get("following"), snap.get("posts"),
                     datetime.fromtimestamp(now, tz=timezone.utc).isoformat()))
            out[platform] = {"status": "ok", "followers": int(snap["followers"])}
        except sqlite3.Error as exc:
            out[platform] = {"status": "error", "error": str(exc)[:200]}
    return out


def latest_followers(platform: str, db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    try:
        with sqlite3.connect(db_path or _db()) as conn:
            ensure_schema(conn)
            row = conn.execute("SELECT day, followers FROM account_metrics WHERE platform = ? ORDER BY day DESC LIMIT 1",
                               (platform,)).fetchone()
    except sqlite3.Error:
        return None
    return {"day": row[0], "followers": row[1]} if row else None


def monthly_views(platform: str, now: Optional[float] = None, db_path: Optional[str] = None) -> int:
    """Views over the last 30 days: latest real snapshot per post published in that window."""
    now = now or time.time()
    since = datetime.fromtimestamp(now - 30 * 86400, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    try:
        with sqlite3.connect(db_path or _db()) as conn:
            row = conn.execute(
                """SELECT COALESCE(SUM(v), 0) FROM (
                       SELECT m.post_id, MAX(m.views) AS v FROM post_metrics m JOIN posts p ON p.id = m.post_id
                       WHERE m.platform = ? AND m.data_source = 'real' AND p.created_at >= ?
                       GROUP BY m.post_id)""", (platform, since)).fetchone()
    except sqlite3.Error:
        return 0
    return int(row[0] or 0)


# ------------------------------------------------------------------ pace
def plan(goals: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if goals is None:
        from src import kpi
        goals = kpi.load_goals()
    return goals.get("growth_plan") or {}


def _milestones(p: Dict[str, Any], platform: str, metric: str) -> Dict[int, float]:
    per = (p.get("milestones") or {})
    raw = (per.get(platform) or per.get("default") or {}).get(metric) or {}
    return {int(k): float(v) for k, v in raw.items()}


def expected(p: Dict[str, Any], platform: str, metric: str, day_n: int) -> Optional[float]:
    """Straight-line target for day `day_n` from the baseline through each milestone."""
    ms = _milestones(p, platform, metric)
    if not ms:
        return None
    base = float(((p.get("baseline") or {}).get(platform) or {}).get(metric, 0))
    points = [(0, base)] + sorted(ms.items())
    if day_n >= points[-1][0]:
        return points[-1][1]
    for (d0, v0), (d1, v1) in zip(points, points[1:]):
        if d0 <= day_n <= d1:
            return v0 + (v1 - v0) * (day_n - d0) / (d1 - d0)
    return base


def _status(actual: Optional[float], target: Optional[float]) -> str:
    if actual is None or target is None:
        return "no_data"
    if target <= 0:
        return "on_track"
    r = actual / target
    return "ahead" if r >= 1.10 else "on_track" if r >= 0.90 else "behind"


def pace(platforms: Optional[List[str]] = None, now: Optional[float] = None, db_path: Optional[str] = None,
         goals: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    p = plan(goals)
    start = p.get("start_date")
    if not start:
        return {"error": "no growth_plan in goals.json"}
    today = datetime.fromtimestamp(now or time.time(), tz=timezone.utc).date()
    day_n = max(0, (today - date.fromisoformat(start)).days)
    plats = platforms or sorted(set((p.get("milestones") or {}).keys()) - {"default"} | set(SNAPSHOTTERS))
    out: Dict[str, Any] = {"day": day_n, "of": max((max(_milestones(p, x, "followers") or {0: 0})) for x in plats) if plats else 90,
                           "platforms": {}}
    for plat in plats:
        snap = latest_followers(plat, db_path)
        f_target = expected(p, plat, "followers", day_n)
        v_target = expected(p, plat, "monthly_views", day_n)
        views = monthly_views(plat, now, db_path) if snap else None
        out["platforms"][plat] = {
            "followers": {"actual": snap["followers"] if snap else None,
                          "target": round(f_target) if f_target is not None else None,
                          "status": _status(snap["followers"] if snap else None, f_target)},
            "monthly_views": {"actual": views, "target": round(v_target) if v_target is not None else None,
                              "status": _status(views, v_target)},
        }
    return out


def summary_lines(pc: Dict[str, Any]) -> List[str]:
    if pc.get("error"):
        return [pc["error"]]
    icon = {"ahead": "🟢", "on_track": "🟢", "behind": "🔴", "no_data": "⚪"}
    lines = [f"Day {pc['day']} of {pc['of']}"]
    for plat, m in pc["platforms"].items():
        f, v = m["followers"], m["monthly_views"]
        lines.append(f"{icon[f['status']]} {plat}: followers {f['actual'] if f['actual'] is not None else '–'}"
                     f"/{f['target'] if f['target'] is not None else '–'} · views 30d "
                     f"{v['actual'] if v['actual'] is not None else '–'}/{v['target'] if v['target'] is not None else '–'}")
    return lines
