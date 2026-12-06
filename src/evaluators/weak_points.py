"""
Weak-point finder: which part of the agent fails most, and did a deploy make something worse?

Reads the trace tables (src/trace_store.py) and the posts table, never calls an LLM:
- gate checks: fail rate per check over 7 days, with the latest failure reason
- regressions: a check whose fail rate jumped on the current commit vs the previous one
- LLM: errors per purpose over 24 hours (network drops, bad JSON, quota)
- funnel: posts created -> passed the gate -> published, over 7 days
The single weakest point is named first, so the dashboard and alerts can lead with it.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any, Dict, List, Optional

from src import trace_store

MIN_RUNS = 3            # don't rank a check on fewer runs than this
JUMP = 0.25             # fail-rate increase on a new commit that counts as a regression


def _regressions(since: float) -> List[Dict[str, Any]]:
    try:
        with trace_store._connect() as conn:
            rows = conn.execute(
                "SELECT check_name, commit_sha, COUNT(*), SUM(1 - passed), MIN(at) FROM gate_checks"
                " WHERE at >= ? GROUP BY check_name, commit_sha", (since,)).fetchall()
    except sqlite3.Error:
        return []
    by_check: Dict[str, List[tuple]] = {}
    for name, sha, n, failed, first in rows:
        by_check.setdefault(name, []).append((first, sha, n, failed or 0))
    out = []
    for name, commits in by_check.items():
        commits.sort()
        if len(commits) < 2:
            continue
        (_, old_sha, old_n, old_f), (_, new_sha, new_n, new_f) = commits[-2], commits[-1]
        if old_n < MIN_RUNS or new_n < MIN_RUNS:
            continue
        before, after = old_f / old_n, new_f / new_n
        if after - before >= JUMP:
            out.append({"check": name, "before": round(before, 2), "after": round(after, 2),
                        "old_commit": old_sha, "new_commit": new_sha})
    return out


def _funnel(since: float, db_path: Optional[str]) -> Dict[str, int]:
    from datetime import datetime, timezone
    cutoff = datetime.fromtimestamp(since, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    try:
        with sqlite3.connect(db_path or trace_store.db_path()) as conn:
            rows = dict(conn.execute(
                "SELECT publish_status, COUNT(*) FROM posts WHERE created_at >= ? GROUP BY publish_status",
                (cutoff,)).fetchall())
    except sqlite3.Error:
        return {}
    created = sum(rows.values())
    blocked = rows.get("blocked", 0)
    published = rows.get("published", 0) + rows.get("partial", 0)
    return {"created": created, "passed_gate": created - blocked, "blocked": blocked, "published": published}


def evaluate(now: Optional[float] = None, db_path: Optional[str] = None) -> Dict[str, Any]:
    now = now or time.time()
    week, day = now - 7 * 86400, now - 86400
    checks = [c for c in trace_store.check_stats(week) if c["runs"] >= MIN_RUNS]
    llm = trace_store.llm_stats(day)
    regressions = _regressions(week)
    funnel = _funnel(week, db_path)

    weakest = None
    if regressions:
        r = regressions[0]
        weakest = {"kind": "regression", "what": r["check"],
                   "why": f"fail rate rose {r['before']:.0%} -> {r['after']:.0%} after commit {r['new_commit']}"}
    elif checks and checks[0]["fail_rate"] > 0:
        c = checks[0]
        weakest = {"kind": "gate_check", "what": c["check"],
                   "why": f"fails {c['fail_rate']:.0%} of {c['runs']} runs; last: {c['last_failure'] or '-'}"}
    bad_llm = sorted((x for x in llm if x["calls"] >= MIN_RUNS and x["errors"]), key=lambda x: -x["errors"] / x["calls"])
    if bad_llm and (weakest is None or bad_llm[0]["errors"] / bad_llm[0]["calls"] > 0.3):
        x = bad_llm[0]
        weakest = {"kind": "llm", "what": x["purpose"], "why": f"{x['errors']} of {x['calls']} calls failed in 24 h"}
    return {"at": now, "weakest": weakest, "checks": checks[:6], "regressions": regressions,
            "llm": llm[:8], "funnel": funnel}


def alert_if_needed(report: Dict[str, Any], sender=None) -> Optional[Dict[str, Any]]:
    """Telegram the admin when a deploy made a gate check fail much more often."""
    if not report.get("regressions"):
        return None
    from src import ops
    lines = [f"- {r['check']}: {r['before']:.0%} -> {r['after']:.0%} after {r['new_commit']}" for r in report["regressions"]]
    return ops.alert("Reach weak point: a check started failing more after a deploy\n" + "\n".join(lines),
                     key="weak_points:" + ",".join(r["check"] + r["new_commit"] for r in report["regressions"]),
                     min_gap_s=12 * 3600, sender=sender)
