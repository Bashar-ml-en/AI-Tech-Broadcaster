"""Performance evaluator: are the posts growing the accounts, and what is driving it?"""

from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src import growth

DROP_ALERT = -0.40      # week-over-week views change that raises a finding
MIN_POSTS_FOR_CAUSE = 3


def _views_by(conn: sqlite3.Connection, column: str, start: str, end: str) -> Dict[str, Dict[str, float]]:
    """{value: {posts, views}} over posts created in [start, end), latest real snapshot per post."""
    rows = conn.execute(
        f"""SELECT {column} AS k, COUNT(*) AS n, COALESCE(SUM(v), 0) AS views FROM (
                SELECT p.id, p.{column}, MAX(m.views) AS v FROM posts p JOIN post_metrics m ON m.post_id = p.id
                WHERE m.data_source = 'real' AND p.created_at >= ? AND p.created_at < ?
                GROUP BY p.id) GROUP BY k""", (start, end)).fetchall()
    return {str(r[0]): {"posts": int(r[1]), "views": float(r[2])} for r in rows}


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def evaluate(now: Optional[float] = None, db_path: Optional[str] = None,
             goals: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    now = now or time.time()
    db = db_path or growth._db()
    pace = growth.pace(now=now, db_path=db, goals=goals)
    findings: List[Dict[str, str]] = []
    for plat, m in (pace.get("platforms") or {}).items():
        for metric in ("followers", "monthly_views"):
            st = m[metric]["status"]
            if st == "behind":
                findings.append({"level": "warn", "area": plat,
                                 "text": f"{plat} {metric.replace('_', ' ')} behind plan: "
                                         f"{m[metric]['actual']} vs {m[metric]['target']} expected today"})

    by_format: Dict[str, Any] = {}
    wow: Optional[float] = None
    try:
        with sqlite3.connect(db) as conn:
            cur = _views_by(conn, "format_type", _iso(now - 7 * 86400), _iso(now))
            prev = _views_by(conn, "format_type", _iso(now - 14 * 86400), _iso(now - 7 * 86400))
        tot_cur = sum(v["views"] for v in cur.values())
        tot_prev = sum(v["views"] for v in prev.values())
        wow = round((tot_cur - tot_prev) / tot_prev, 3) if tot_prev else None
        by_format = {k: {"posts": v["posts"], "avg_views": round(v["views"] / v["posts"], 1)}
                     for k, v in cur.items() if v["posts"]}
    except sqlite3.Error:
        pass
    if wow is not None and wow <= DROP_ALERT:
        findings.append({"level": "fail", "area": "views",
                         "text": f"views down {abs(wow) * 100:.0f}% week over week"})

    cause = None
    measured = {k: v for k, v in by_format.items() if v["posts"] >= MIN_POSTS_FOR_CAUSE}
    if len(measured) >= 2:
        best = max(measured, key=lambda k: measured[k]["avg_views"])
        worst = min(measured, key=lambda k: measured[k]["avg_views"])
        if best != worst:
            cause = {"best_format": best, "worst_format": worst}
    try:
        from src import experiments
        for dim, key in (("hook_pattern", "best_hook"), ("video_engine", "best_video_engine"),
                         ("broll_source", "best_broll_source")):
            arms = {k: v for k, v in experiments.arm_stats(dim, db_path=db).items() if (v.get("n") or 0) >= MIN_POSTS_FOR_CAUSE}
            if arms:
                cause = dict(cause or {}, **{key: max(arms, key=lambda k: arms[k].get("mean") or 0)})
    except Exception:  # noqa: BLE001 - experiments data is optional
        pass

    return {"pace": pace, "views_wow": wow, "by_format": by_format, "drivers": cause, "findings": findings,
            "grade": "fail" if any(f["level"] == "fail" for f in findings) else "warn" if findings else "ok"}
