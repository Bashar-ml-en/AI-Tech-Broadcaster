"""
Weekly KPIs and the weekly review report.

`weekly_kpis()` compares the last 7 days with the 7 before them:
  - per platform: live posts (publish_types.is_live_published_result), drafts,
    failures, and views/likes/comments/shares/saves from the LATEST real
    post_metrics snapshot per post+platform, plus engagement rate
    = (likes + comments + shares + saves) / views (None when views == 0)
  - best/worst post by experiments.post_outcome
  - per-format and per-hook-pattern performance
  - goal progress against config/goals.json (GOALS_PATH overrides; built-in
    defaults below are used when the file is missing or unreadable)

A post belongs to a week by published_at (else created_at). All numbers are
deterministic; only the optional "what to change next week" lines come from an LLM
and that prompt contains nothing but the computed numbers.

`weekly_review()` computes KPIs, refreshes the experiment policy, writes
storage/reports/weekly_<date>.md (WEEKLY_REPORT_DIR overrides) and optionally sends
the report to the ADMIN chat (TELEGRAM_CHAT_ID), never the public channel.

CLI:  python -m src.kpi [--send-telegram]
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src import experiments
from src.publish_types import is_draft_result, is_live_published_result

logger = logging.getLogger("kpi")

ROOT_DIR = Path(__file__).resolve().parent.parent

DEFAULT_GOALS: Dict[str, Any] = {
    "weekly_views_target": 25000,
    "posts_per_week": {"default": 14},
    "min_engagement_rate": 0.03,
    "max_failure_rate": 0.1,
}

TELEGRAM_MAX_CHARS = 4000


# --------------------------------------------------------------------------- config

def _resolve(env: str, default: str) -> Path:
    raw = (os.getenv(env) or default).strip() or default
    p = Path(raw)
    return p if p.is_absolute() else ROOT_DIR / p


def goals_path() -> Path:
    return _resolve("GOALS_PATH", "config/goals.json")


def reports_dir() -> Path:
    return _resolve("WEEKLY_REPORT_DIR", "storage/reports")


def load_goals(path: Optional[Any] = None) -> Dict[str, Any]:
    """Goals from JSON merged over DEFAULT_GOALS (missing/corrupt file -> defaults)."""
    goals = json.loads(json.dumps(DEFAULT_GOALS))
    p = Path(path) if path is not None else goals_path()
    try:
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k, v in data.items():
                    if k.startswith("_"):
                        continue
                    if k == "posts_per_week" and isinstance(v, dict):
                        goals["posts_per_week"].update(v)
                    else:
                        goals[k] = v
    except Exception as exc:  # noqa: BLE001
        logger.warning("[KPI] goals file unreadable (%s); using defaults", exc)
    return goals


# --------------------------------------------------------------------------- data

def _rate(num: float, den: float) -> Optional[float]:
    return round(num / den, 4) if den else None


def _change(cur: Optional[float], prev: Optional[float]) -> Optional[float]:
    if cur is None or prev is None or prev == 0:
        return None
    return round((cur - prev) / prev, 4)


def _load_posts(conn: sqlite3.Connection, start: datetime, end: datetime) -> List[Dict[str, Any]]:
    if not experiments._table_exists(conn, "posts"):
        return []
    cols = experiments._columns(conn, "posts")
    want = [c for c in ("id", "format_type", "headline", "created_at", "published_at",
                        "publish_results_json", "post_payload") if c in cols]
    out = []
    for r in conn.execute(f"SELECT {', '.join(want)} FROM posts").fetchall():
        d = dict(r)
        ref = experiments.parse_ts(d.get("published_at")) or experiments.parse_ts(d.get("created_at"))
        if ref is None or not (start <= ref < end):
            continue
        d["_ref"] = ref
        try:
            results = json.loads(d.get("publish_results_json") or "[]")
        except (TypeError, ValueError):
            results = []
        d["_results"] = results if isinstance(results, list) else []
        out.append(d)
    return out


def _latest_metrics(conn: sqlite3.Connection, post_ids: List[int], as_of: datetime) -> Dict[Tuple[int, str], Dict]:
    if not post_ids or not experiments._table_exists(conn, "post_metrics"):
        return {}
    out: Dict[Tuple[int, str], Dict] = {}
    for i in range(0, len(post_ids), 500):
        chunk = post_ids[i:i + 500]
        rows = conn.execute(
            f"""SELECT post_id, platform, collected_at, views, likes, comments, shares, saves
                FROM post_metrics WHERE data_source = 'real'
                AND post_id IN ({','.join('?' * len(chunk))})""",
            chunk,
        ).fetchall()
        for r in rows:
            d = dict(r)
            ts = experiments.parse_ts(d.get("collected_at"))
            if ts is not None and ts > as_of:
                continue
            key = (int(d["post_id"]), (d.get("platform") or "").strip().lower())
            if key not in out or str(d.get("collected_at")) > str(out[key].get("collected_at")):
                out[key] = d
    return out


def _hook_patterns(conn: sqlite3.Connection, posts: List[Dict[str, Any]]) -> Dict[int, str]:
    out: Dict[int, str] = {}
    if experiments._table_exists(conn, "experiment_assignments") and posts:
        ids = [p["id"] for p in posts]
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for r in conn.execute(
                f"SELECT post_id, arm FROM experiment_assignments WHERE dimension='hook_pattern' "
                f"AND post_id IN ({','.join('?' * len(chunk))})", chunk,
            ).fetchall():
                out[int(r["post_id"])] = r["arm"]
    for p in posts:
        if p["id"] in out:
            continue
        try:
            payload = json.loads(p.get("post_payload") or "{}")
            hp = payload.get("hook_pattern") if isinstance(payload, dict) else None
            if hp:
                out[p["id"]] = str(hp).strip().lower()
        except (TypeError, ValueError):
            pass
    return out


def _empty_totals() -> Dict[str, Any]:
    return {"posts": 0, "views": 0, "likes": 0, "comments": 0, "shares": 0, "saves": 0}


def _finish(t: Dict[str, Any]) -> Dict[str, Any]:
    t["engagement_rate"] = _rate(t["likes"] + t["comments"] + t["shares"] + t["saves"], t["views"])
    return t


def _window(conn: Optional[sqlite3.Connection], start: datetime, end: datetime,
            db_path: Optional[Any]) -> Dict[str, Any]:
    posts = _load_posts(conn, start, end) if conn is not None else []
    metrics = _latest_metrics(conn, [p["id"] for p in posts], end) if conn is not None else {}
    hooks = _hook_patterns(conn, posts) if conn is not None else {}
    outcomes = experiments.outcomes_for_posts([p["id"] for p in posts], db_path=db_path, now=end)

    platforms: Dict[str, Dict[str, Any]] = {}
    for p in posts:
        for entry in p["_results"]:
            if not isinstance(entry, dict):
                continue
            plat = str(entry.get("platform") or "unknown").strip().lower()
            s = platforms.setdefault(plat, dict(_empty_totals(), published=0, drafts=0, failures=0))
            if is_live_published_result(entry):
                s["published"] += 1
            elif is_draft_result(entry):
                s["drafts"] += 1
            elif str(entry.get("status") or "").strip().lower() == "failed":
                s["failures"] += 1
    for (pid, plat), m in metrics.items():
        s = platforms.setdefault(plat, dict(_empty_totals(), published=0, drafts=0, failures=0))
        for k in ("views", "likes", "comments", "shares", "saves"):
            s[k] += int(m.get(k) or 0)
    for s in platforms.values():
        s["posts"] = s["published"]
        _finish(s)

    totals = dict(_empty_totals(), published=0, drafts=0, failures=0)
    for s in platforms.values():
        for k in ("published", "drafts", "failures", "views", "likes", "comments", "shares", "saves"):
            totals[k] += s[k]
    totals["posts"] = len(posts)
    _finish(totals)
    dispatches = totals["published"] + totals["drafts"] + totals["failures"]
    totals["failure_rate"] = _rate(totals["failures"], dispatches)

    def group(key_fn) -> Dict[str, Dict[str, Any]]:
        g: Dict[str, Dict[str, Any]] = {}
        for p in posts:
            key = key_fn(p)
            if not key:
                continue
            s = g.setdefault(key, dict(_empty_totals(), outcomes=[]))
            s["posts"] += 1
            for (pid, _plat), m in metrics.items():
                if pid == p["id"]:
                    for k in ("views", "likes", "comments", "shares", "saves"):
                        s[k] += int(m.get(k) or 0)
            if outcomes.get(p["id"]) is not None:
                s["outcomes"].append(outcomes[p["id"]])
        for s in g.values():
            o = s.pop("outcomes")
            s["measured"] = len(o)
            s["mean_outcome"] = round(sum(o) / len(o), 4) if o else None
            _finish(s)
        return dict(sorted(g.items()))

    by_format = group(lambda p: (p.get("format_type") or "unknown").strip().lower())
    by_hook = group(lambda p: hooks.get(p["id"]))

    scored = [(p, outcomes[p["id"]]) for p in posts if outcomes.get(p["id"]) is not None]
    scored.sort(key=lambda x: (x[1], -x[0]["id"]))

    def brief(item):
        if not item:
            return None
        p, o = item
        return {"post_id": p["id"], "outcome": o, "format": p.get("format_type"),
                "headline": (p.get("headline") or "")[:120]}

    return {
        "start": start.isoformat(), "end": end.isoformat(),
        "platforms": dict(sorted(platforms.items())),
        "totals": totals,
        "by_format": by_format,
        "by_hook_pattern": by_hook,
        "best_post": brief(scored[-1] if scored else None),
        "worst_post": brief(scored[0] if len(scored) > 1 else None),
        "measured_posts": len(scored),
    }


def _goal_progress(cur: Dict[str, Any], goals: Dict[str, Any]) -> Dict[str, Any]:
    totals = cur["totals"]
    ppw = goals.get("posts_per_week") or {}
    default_ppw = ppw.get("default")
    platforms = sorted(set(cur["platforms"]) | {k for k in ppw if k != "default"})
    per_platform = {}
    for plat in platforms:
        target = ppw.get(plat, default_ppw)
        actual = cur["platforms"].get(plat, {}).get("published", 0)
        per_platform[plat] = {"actual": actual, "target": target,
                              "progress": _rate(actual, target) if target else None,
                              "met": bool(target) and actual >= target}
    views_target = goals.get("weekly_views_target")
    min_er = goals.get("min_engagement_rate")
    max_fr = goals.get("max_failure_rate")
    er, fr = totals.get("engagement_rate"), totals.get("failure_rate")
    return {
        "weekly_views": {"actual": totals["views"], "target": views_target,
                         "progress": _rate(totals["views"], views_target) if views_target else None,
                         "met": bool(views_target) and totals["views"] >= views_target},
        "posts_per_week": per_platform,
        "min_engagement_rate": {"actual": er, "target": min_er,
                                "met": (er is not None and min_er is not None and er >= min_er)},
        "max_failure_rate": {"actual": fr, "target": max_fr,
                             "met": (fr is None or max_fr is None or fr <= max_fr)},
    }


def weekly_kpis(now: Optional[datetime] = None, db_path: Optional[Any] = None) -> Dict[str, Any]:
    """KPIs for [now-7d, now) vs [now-14d, now-7d). Never raises."""
    end = experiments._now(now)
    mid, start = end - timedelta(days=7), end - timedelta(days=14)
    result: Dict[str, Any] = {"generated_at": end.isoformat()}
    try:
        conn = experiments._connect_readonly(db_path)
        try:
            cur = _window(conn, mid, end, db_path)
            prev = _window(conn, start, mid, db_path)
        finally:
            if conn is not None:
                conn.close()
        ct, pt = cur["totals"], prev["totals"]
        result.update(
            current=cur,
            previous=prev,
            change={k: _change(ct.get(k), pt.get(k))
                    for k in ("published", "views", "likes", "comments", "shares", "engagement_rate")},
            goals=_goal_progress(cur, load_goals()),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[KPI] weekly_kpis failed: %s", exc)
        result["error"] = str(exc)
    return result


# --------------------------------------------------------------------------- report

def _pct(v: Optional[float]) -> str:
    return "n/a" if v is None else f"{v * 100:.1f}%"


def _delta(v: Optional[float]) -> str:
    return "" if v is None else f" ({'+' if v >= 0 else ''}{v * 100:.0f}% vs prev)"


def build_report(kpis: Dict[str, Any], pol: Dict[str, Any]) -> str:
    if "current" not in kpis:
        return f"Era of AI weekly review ({kpis.get('generated_at', '')[:10]})\nKPIs unavailable: {kpis.get('error')}"
    cur, ch, g = kpis["current"], kpis["change"], kpis["goals"]
    t = cur["totals"]
    lines = [
        f"Era of AI weekly review ({cur['start'][:10]} to {cur['end'][:10]})",
        "",
        f"Live posts: {t['published']}{_delta(ch.get('published'))} | drafts {t['drafts']} | failures {t['failures']}",
        f"Views: {t['views']}{_delta(ch.get('views'))} | likes {t['likes']} | comments {t['comments']} | shares {t['shares']}",
        f"Engagement rate: {_pct(t['engagement_rate'])} | measured posts: {cur['measured_posts']}",
        "",
        "Per platform (live / drafts / failed, views, ER):",
    ]
    for plat, s in cur["platforms"].items():
        lines.append(f"- {plat}: {s['published']}/{s['drafts']}/{s['failures']}, {s['views']} views, ER {_pct(s['engagement_rate'])}")
    if not cur["platforms"]:
        lines.append("- no posts this week")
    for title, key in (("Per format", "by_format"), ("Per hook pattern", "by_hook_pattern")):
        if cur[key]:
            lines += ["", f"{title} (posts, views, ER, mean outcome):"]
            for k, s in cur[key].items():
                mo = "n/a" if s["mean_outcome"] is None else f"{s['mean_outcome']:.2f}"
                lines.append(f"- {k}: {s['posts']}, {s['views']} views, ER {_pct(s['engagement_rate'])}, outcome {mo}")
    for label, key in (("Best", "best_post"), ("Worst", "worst_post")):
        p = cur.get(key)
        if p:
            lines.append(f"{label} post: #{p['post_id']} ({p['format']}, outcome {p['outcome']:.2f}) {p['headline']}")
    lines += ["", "Goals:"]
    v = g["weekly_views"]
    lines.append(f"- views {v['actual']}/{v['target']} ({_pct(v['progress'])}) {'MET' if v['met'] else 'not met'}")
    e = g["min_engagement_rate"]
    lines.append(f"- engagement {_pct(e['actual'])} vs min {_pct(e['target'])} {'MET' if e['met'] else 'not met'}")
    f = g["max_failure_rate"]
    lines.append(f"- failure rate {_pct(f['actual'])} vs max {_pct(f['target'])} {'MET' if f['met'] else 'not met'}")
    behind = [f"{p} {s['actual']}/{s['target']}" for p, s in g["posts_per_week"].items() if not s["met"]]
    lines.append("- posting cadence: " + ("all platforms on target" if not behind else "behind on " + ", ".join(behind)))
    lines += ["", "Experiment policy:"]
    for dim, entry in (pol.get("dimensions") or {}).items():
        if entry.get("status") == "ok":
            lines.append(f"- {dim}: prefer {', '.join(entry['preferred'])}")
        else:
            lines.append(f"- {dim}: insufficient data")
    return "\n".join(lines)


def _llm_suggestions(kpis: Dict[str, Any], pol: Dict[str, Any]) -> List[str]:
    from src import llm_client
    if not llm_client.is_configured():
        return []
    facts = {
        "current_week": {k: kpis["current"][k] for k in ("totals", "platforms", "by_format", "by_hook_pattern")},
        "previous_week_totals": kpis["previous"]["totals"],
        "change": kpis["change"],
        "goals": kpis["goals"],
        "experiment_policy": {d: {"status": e.get("status"), "preferred": e.get("preferred")}
                              for d, e in (pol.get("dimensions") or {}).items()},
    }
    prompt = (
        "You advise an autonomous AI-news social account. Using ONLY the numbers in DATA, write 3 to 5 short "
        "lines (max 25 words each) on what to change next week. Cite the specific numbers you rely on. Do not "
        "invent metrics, platforms, causes or numbers not in DATA. If data is too thin, say which data to "
        "collect instead.\n\nDATA:\n" + json.dumps(facts, default=str)[:12000] +
        '\n\nRespond with JSON: {"lines": ["...", "..."]}'
    )
    try:
        data = llm_client.generate_json(prompt, temperature=0.2, purpose="weekly_review", required_keys=("lines",))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[KPI] LLM suggestions skipped: %s", exc)
        return []
    lines = [str(x).strip() for x in (data.get("lines") or []) if str(x).strip()]
    return [ln[:240] for ln in lines[:5]] if len(lines) >= 3 else []


def _send_telegram(text: str) -> Dict[str, Any]:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    channel = os.getenv("TELEGRAM_CHANNEL_ID", "").strip()
    if not token or not chat:
        return {"sent": False, "reason": "telegram not configured"}
    if chat.startswith("@") or (channel and chat == channel):
        return {"sent": False, "reason": "TELEGRAM_CHAT_ID looks like the public channel; refusing"}
    import httpx
    try:
        res = httpx.post(f"https://api.telegram.org/bot{token}/sendMessage",
                         json={"chat_id": chat, "text": text[:TELEGRAM_MAX_CHARS],
                               "disable_web_page_preview": True},
                         timeout=15.0)
        ok = res.status_code == 200
        return {"sent": ok, "status_code": res.status_code}
    except Exception as exc:  # noqa: BLE001
        return {"sent": False, "reason": type(exc).__name__}


def weekly_review(send_telegram: bool = False, now: Optional[datetime] = None,
                  db_path: Optional[Any] = None) -> Dict[str, Any]:
    """Compute KPIs, refresh the experiment policy, save (and optionally send) the report. Never raises."""
    out: Dict[str, Any] = {"report_path": None, "telegram": None, "suggestions": []}
    try:
        ts = experiments._now(now)
        kpis = weekly_kpis(now=ts, db_path=db_path)
        pol = experiments.update_policy(now=ts, db_path=db_path)
        report = build_report(kpis, pol)
        if "current" in kpis:
            suggestions = _llm_suggestions(kpis, pol)
            if suggestions:
                report += "\n\nWhat to change next week (AI-suggested, from the numbers above):\n"
                report += "\n".join(f"- {s}" for s in suggestions)
            out["suggestions"] = suggestions
        out.update(kpis=kpis, policy=pol, report=report)
        try:
            d = reports_dir()
            d.mkdir(parents=True, exist_ok=True)
            path = d / f"weekly_{ts.date().isoformat()}.md"
            path.write_text(report + "\n", encoding="utf-8")
            out["report_path"] = str(path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[KPI] could not save weekly report: %s", exc)
        if send_telegram:
            out["telegram"] = _send_telegram(report)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[KPI] weekly_review failed: %s", exc)
        out["error"] = str(exc)
    return out


if __name__ == "__main__":  # pragma: no cover
    import argparse
    from dotenv import load_dotenv

    load_dotenv(ROOT_DIR / "config" / ".env")
    ap = argparse.ArgumentParser(description="Era of AI weekly KPI review")
    ap.add_argument("--send-telegram", action="store_true", help="send to the admin chat (TELEGRAM_CHAT_ID)")
    args = ap.parse_args()
    res = weekly_review(send_telegram=args.send_telegram)
    print(res.get("report", res.get("error")))
    print(f"\nSaved: {res.get('report_path')}")
