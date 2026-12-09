"""
Reel post-mortem: why did this reel win or lose, and what should change?

2026-12-08: two reels, 117 vs 9 views. Nothing compared them. Instagram's own numbers told the story
once we asked for them: 63% vs 89% of viewers swiped away in the first seconds, and both were watched
for ~6 s of ~40. The hook decided it.

For each published reel once it is POSTMORTEM_AFTER_HOURS (24) old, and once more at 72 h:
  1. MEASURE at equal age: views at ~24 h (the snapshot nearest that age, never a 3-day-old count
     against a 13-hour-old one), skip rate, average watch time.
  2. COMPARE with the median of the other reels at the same age.
  3. EXPLAIN with deterministic, evidence-backed findings (no free-form guessing):
       - skip rate above the median -> the first 1.5 s lost viewers (hook);
       - jargon in the hook (unexplained acronyms / model codes) -> hook too technical;
       - average watch under 25% of the reel -> the middle loses people (pacing/length);
       - narrow infrastructure topic vs a broad builder topic;
       - posting hour (MYT) and weekday, reported, never concluded from < 5 reels.
  4. ACT: each finding with a clear direction becomes a PROPOSED lesson (source performance:<post>)
     that the admin approves in Telegram (/approve N). Approved lessons go into the scriptwriter
     prompt. A Telegram summary goes out per reel. Fewer than MIN_REELS_FOR_CONFIDENCE reels are
     flagged "early signal" -- one comparison is a hint, not proof.

Runs inside the 6-hourly insights job, right after fresh metrics are collected. Never raises.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import statistics
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("reel_postmortem")

ROOT = Path(__file__).resolve().parent.parent.parent
MIN_REELS_FOR_CONFIDENCE = 5
MYT = timezone(timedelta(hours=8))

_COMMON_ACRONYMS = {"AI", "API", "GPU", "CPU", "LLM", "LLMS", "AGI", "UI", "US", "UK", "EU", "CEO", "IDE",
                    "CLI", "APP", "SDK", "PC", "TV", "OK", "NEW", "GPT", "VS", "MCP", "PDF"}
_INFRA_RE = re.compile(r"\b(kernel|kernels|inference serving|serving|decode|throughput|latency|fp8|fp4|int4|"
                       r"quantiz\w*|cuda|blackwell|hopper|tpu|cluster|disaggregated|kv[- ]cache|tensor parallel\w*|"
                       r"vllm|sglang|triton|rmsnorm|all-reduce|mxfp\w*)\b", re.I)


def _db() -> str:
    raw = os.getenv("DATABASE_PATH", "storage/published_history.db")
    p = Path(raw)
    return str(p if p.is_absolute() else ROOT / p)


def _state_path() -> Path:
    return Path(os.getenv("POSTMORTEM_STATE_PATH", str(ROOT / "storage" / "postmortem_state.json")))


def jargon_terms(text: str) -> List[str]:
    """Tokens a general tech viewer can't parse in 1.5 s: acronyms (FP8, QSA), model codes (Qwen4Exp),
    version-ish codes (v0.35.0 is fine; mxfp4_mla is not)."""
    out = []
    for tok in re.findall(r"[A-Za-z][A-Za-z0-9_\-]*[A-Za-z0-9]|[A-Z]{2,}", text or ""):
        bare = tok.strip("-_")
        if bare.upper() in _COMMON_ACRONYMS:
            continue
        acronym = re.fullmatch(r"[A-Z0-9]{2,6}", bare) and re.search(r"[A-Z]", bare)
        mixed_code = re.search(r"[a-z][A-Z]|[A-Za-z]\d+[A-Za-z]|_", bare)  # Qwen4Exp, mxfp4_mla
        if acronym or mixed_code:
            out.append(bare)
    return out


def topic_breadth(text: str) -> str:
    return "infrastructure" if len(set(m.lower() for m in _INFRA_RE.findall(text or ""))) >= 2 else "broad"


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

def _parse(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def load_reels(db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    db = db_path or _db()
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        cols = {r[1] for r in conn.execute("PRAGMA table_info(post_metrics)").fetchall()}
        skip_col = "m.skip_rate" if "skip_rate" in cols else "NULL"
        posts = conn.execute(
            "SELECT id, headline, hook_narration, body_narration, post_payload, published_at, created_at "
            "FROM posts WHERE format_type='reel' AND publish_status='published'").fetchall()
        reels = []
        for p in posts:
            snaps = conn.execute(
                f"SELECT m.collected_at, m.views, m.avg_watch_sec, {skip_col} AS skip_rate FROM post_metrics m "
                "WHERE m.post_id=? AND m.platform='instagram' AND m.data_source='real' ORDER BY m.collected_at",
                (p["id"],)).fetchall()
            if not snaps:
                continue
            try:
                payload = json.loads(p["post_payload"] or "{}")
            except ValueError:
                payload = {}
            brief = payload.get("brief") or {}
            reels.append({
                "post_id": p["id"], "headline": p["headline"] or "", "hook": p["hook_narration"] or "",
                "body": p["body_narration"] or "",
                "published_at": _parse(p["published_at"] or p["created_at"]),
                "hook_pattern": brief.get("hook_pattern"), "style": brief.get("style"),
                "audience_question": bool((payload.get("script") or {}).get("audience_question")),
                "snaps": [{"at": _parse(s["collected_at"]), "views": int(s["views"] or 0),
                           "watch": float(s["avg_watch_sec"] or 0), "skip": s["skip_rate"]} for s in snaps],
            })
    return reels


def at_age(reel: Dict[str, Any], hours: float, tolerance_h: float = 12.0) -> Optional[Dict[str, Any]]:
    """The snapshot taken closest to `hours` after publishing (within tolerance), else None."""
    pub = reel.get("published_at")
    if not pub:
        return None
    best, best_gap = None, None
    for s in reel["snaps"]:
        if not s["at"]:
            continue
        age = (s["at"] - pub).total_seconds() / 3600
        gap = abs(age - hours)
        if gap <= tolerance_h and (best_gap is None or gap < best_gap):
            best, best_gap = dict(s, age_h=round(age, 1)), gap
    return best


def latest(reel: Dict[str, Any]) -> Dict[str, Any]:
    s = reel["snaps"][-1]
    age = ((s["at"] - reel["published_at"]).total_seconds() / 3600) if s["at"] and reel["published_at"] else None
    return dict(s, age_h=round(age, 1) if age is not None else None)


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------

def _median(xs: List[float]) -> Optional[float]:
    xs = [x for x in xs if x is not None]
    return float(statistics.median(xs)) if xs else None


def analyse(reel: Dict[str, Any], others: List[Dict[str, Any]], hours: float = 24.0,
            reel_seconds: float = 40.0) -> Dict[str, Any]:
    me = at_age(reel, hours) or latest(reel)
    peers = [at_age(o, hours) for o in others]
    peers = [p for p in peers if p]
    if not peers:  # nobody measured at that age yet: compare latest numbers, and say so
        peers = [latest(o) for o in others]
    med_views = _median([p["views"] for p in peers])
    med_skip = _median([p["skip"] for p in peers if p.get("skip") is not None])
    jargon = jargon_terms(reel["hook"])
    breadth = topic_breadth(f"{reel['headline']} {reel['hook']} {reel['body']}")
    pub_myt = reel["published_at"].astimezone(MYT) if reel.get("published_at") else None
    n = len(others) + 1
    findings: List[Dict[str, str]] = []

    if me.get("skip") is not None and med_skip is not None and me["skip"] >= med_skip + 10:
        findings.append({"cause": "hook", "evidence": f"{me['skip']:.0f}% swiped away in the first seconds "
                         f"(other reels: {med_skip:.0f}%)",
                         "lesson": "Open with plain words a general tech viewer understands in 1.5 seconds; "
                                   "name what changed for them before any model codes or specs."})
    elif me.get("skip") is not None and me["skip"] >= 80:
        findings.append({"cause": "hook", "evidence": f"{me['skip']:.0f}% swiped away in the first seconds",
                         "lesson": "Open with plain words a general tech viewer understands in 1.5 seconds; "
                                   "name what changed for them before any model codes or specs."})
    if len(jargon) >= 2:
        findings.append({"cause": "jargon", "evidence": f"hook used {len(jargon)} technical codes: {', '.join(jargon[:5])}",
                         "lesson": "Keep the hook to at most one technical term, and explain it in everyday words."})
    if me.get("watch") and me["watch"] < 0.25 * reel_seconds:
        findings.append({"cause": "retention", "evidence": f"average watch {me['watch']:.1f}s of a ~{reel_seconds:.0f}s reel",
                         "lesson": "Give a new visual or fact every 3-4 seconds and cut any sentence that repeats the hook."})
    if breadth == "infrastructure":
        findings.append({"cause": "topic", "evidence": "narrow infrastructure topic (serving, kernels, GPUs)",
                         "lesson": "For infrastructure releases, lead with the result a builder feels (faster, cheaper) "
                                   "instead of the hardware or kernel names."})
    verdict = "no_baseline"
    if med_views:
        ratio = me["views"] / med_views if med_views else 0
        verdict = "above" if ratio >= 1.3 else "below" if ratio <= 0.7 else "typical"
    return {
        "post_id": reel["post_id"], "headline": reel["headline"], "hours": hours,
        "views": me["views"], "age_h": me.get("age_h"), "skip_rate": me.get("skip"), "avg_watch": me.get("watch"),
        "median_views": med_views, "median_skip": med_skip, "verdict": verdict,
        "jargon": jargon, "breadth": breadth, "hook_pattern": reel.get("hook_pattern"),
        "audience_question": reel.get("audience_question"),
        "posted_myt": pub_myt.strftime("%a %H:%M") if pub_myt else None,
        "findings": findings if verdict != "above" else [f for f in findings if f["cause"] == "retention"],
        "early_signal": n < MIN_REELS_FOR_CONFIDENCE, "reels_compared": n,
    }


def summary_lines(a: Dict[str, Any]) -> List[str]:
    arrow = {"above": "🟢 above", "below": "🔴 below", "typical": "🟡 typical", "no_baseline": "⚪ first"}[a["verdict"]]
    lines = [f"🎬 Reel post-mortem ({a['hours']:.0f}h): {a['headline'][:70]}",
             f"{a['views']} views at {a['age_h']}h — {arrow}"
             + (f" (median {a['median_views']:.0f})" if a.get("median_views") else "")]
    stats = []
    if a.get("skip_rate") is not None:
        stats.append(f"skipped {a['skip_rate']:.0f}%")
    if a.get("avg_watch"):
        stats.append(f"avg watch {a['avg_watch']:.1f}s")
    if a.get("posted_myt"):
        stats.append(f"posted {a['posted_myt']} MYT")
    if stats:
        lines.append(" · ".join(stats))
    for f in a["findings"]:
        lines.append(f"• Likely why ({f['cause']}): {f['evidence']}")
    if a["early_signal"]:
        lines.append(f"⚠️ Early signal: only {a['reels_compared']} reels so far, so treat this as a hint.")
    return lines


def run(now: Optional[float] = None, db_path: Optional[str] = None, notify: bool = True,
        propose_lessons: bool = True, sender=None) -> Dict[str, Any]:
    """Analyse every reel that has crossed 24 h (and again 72 h) since the last run. Never raises."""
    now = now or time.time()
    try:
        reels = load_reels(db_path)
    except sqlite3.Error as exc:
        return {"status": "error", "error": str(exc)[:200]}
    try:
        state = json.loads(_state_path().read_text())
    except (OSError, ValueError):
        state = {}
    done = state.setdefault("done", {})
    after = [float(h) for h in os.getenv("POSTMORTEM_AFTER_HOURS", "24,72").split(",") if h.strip()]
    reports = []
    for reel in reels:
        pub = reel.get("published_at")
        if not pub:
            continue
        age_h = (now - pub.timestamp()) / 3600
        for h in after:
            key = f"{reel['post_id']}:{int(h)}"
            if age_h < h or key in done:
                continue
            others = [r for r in reels if r["post_id"] != reel["post_id"]]
            a = analyse(reel, others, hours=h)
            lines = summary_lines(a)
            lesson_ids = []
            if propose_lessons and h == after[0]:
                lesson_ids = _propose(a)
                if lesson_ids:
                    lines.append("💡 Proposed lessons: " + ", ".join(f"#{i}" for i in lesson_ids)
                                 + " (reply /approve N or /reject N)")
            a["lesson_ids"] = lesson_ids
            if notify:
                try:
                    from src import ops
                    ops.alert("\n".join(lines)[:3500], key=f"postmortem:{key}", min_gap_s=0, sender=sender)
                except Exception as exc:  # noqa: BLE001
                    logger.info("[PostMortem] summary not sent: %s", exc)
            done[key] = now
            reports.append(a)
            recent = state.setdefault("recent", [])
            recent.append({"post_id": a["post_id"], "headline": a["headline"][:80], "hours": h,
                           "views": a["views"], "skip_rate": a["skip_rate"], "verdict": a["verdict"],
                           "breadth": a["breadth"], "jargon": len(a["jargon"]),
                           "causes": [f"{f['cause']}: {f['evidence']}" for f in a["findings"]]})
            state["recent"] = recent[-8:]
            logger.info("[PostMortem] %s", " | ".join(lines))
    try:
        p = _state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(state, indent=2))
    except OSError as exc:
        logger.warning("[PostMortem] state not saved: %s", exc)
    return {"status": "ok", "analysed": len(reports), "reports": reports}


def planner_brief(limit: int = 6) -> str:
    """What recent reels taught us, for the editor-in-chief's planning prompt."""
    try:
        recent = json.loads(_state_path().read_text()).get("recent") or []
    except (OSError, ValueError):
        return ""
    lines = []
    for r in recent[-limit:]:
        skip = f", {r['skip_rate']:.0f}% skipped" if r.get("skip_rate") is not None else ""
        why = ("; ".join(r.get("causes") or []) or "no clear problem")[:220]
        lines.append(f"- {r['headline']} ({r['breadth']} topic): {r['views']} views at {int(r['hours'])}h, "
                     f"{r['verdict']} median{skip}. {why}")
    return "\n".join(lines)


def _propose(a: Dict[str, Any]) -> List[int]:
    try:
        from src import lessons
    except Exception:  # noqa: BLE001
        return []
    ids = []
    for f in a["findings"]:
        lid = lessons.propose(f["lesson"], source=f"performance:{f['cause']}",
                              evidence=f"post {a['post_id']} ({a['views']} views at {a['age_h']}h): {f['evidence']}",
                              notify=False)
        if lid:
            ids.append(lid)
    return ids
