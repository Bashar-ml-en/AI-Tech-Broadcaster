"""
The Brain: editor-in-chief for the Era of AI accounts.

Architecture: PLAN -> VALIDATE -> EXECUTE (not a free-running tool loop).
An autonomous account publishing to real audiences should never let a model
call "publish" directly. So:

  1. OBSERVE  read-only "tools" gather the situation: fresh Lab Radar signals,
              what we already covered this week, KPIs, experiment policy,
              account health, remaining daily caps.
  2. PLAN     the LLM (when configured) acts as editor-in-chief and returns a
              content plan: which stories, which format, what angle, and why.
              Without an LLM a deterministic editor produces the plan.
  3. VALIDATE every slot is checked in code: the story must exist in the radar
              list and be uncovered, formats/caps/diversity limits hold, and the
              angle may not contain numbers absent from the story.
  4. EXECUTE  the scheduler consumes plan slots when a format is due
              (`next_slot_for`), passing the chosen story + angle to the pipeline,
              which still runs the full fact-grounded script -> gate -> dispatch.

Editorial targets live in config/editorial.json (created with defaults).
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src import llm_client
from src.grounding import ungrounded_numbers

logger = logging.getLogger("brain")

ROOT_DIR = Path(__file__).resolve().parent.parent
FORMATS = ("reel", "post", "story")

DEFAULT_EDITORIAL: Dict[str, Any] = {
    "mission": "Fast, accurate, visual AI updates for developers and builders. Official sources only.",
    "daily_targets": {"reel": 3, "post": 1, "story": 0},  # stories = one daily brief (scheduler), not planned slots
    "max_per_org_per_day": 2,
    "format_rules": {
        "reel": "model launches and product releases people can try; strongest visual hook",
        "post": "methods, research and technical deep-dives that reward a 7-slide explanation",
        "story": "quick updates, tooling releases, community-trending items, polls",
    },
    "avoid": ["funding/IPO/lawsuit news unless it changes what developers can use", "pure marketing posts"],
    "plan_ttl_hours": 6,
}


def _plan_path() -> Path:
    return Path(os.getenv("BRAIN_PLAN_PATH", str(ROOT_DIR / "storage" / "brain_plan.json")))


def _editorial_path() -> Path:
    return Path(os.getenv("EDITORIAL_CONFIG_PATH", str(ROOT_DIR / "config" / "editorial.json")))


def editorial_config() -> Dict[str, Any]:
    path = _editorial_path()
    if not path.exists():
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(DEFAULT_EDITORIAL, indent=2))
        except OSError:
            pass
        return dict(DEFAULT_EDITORIAL)
    try:
        cfg = {**DEFAULT_EDITORIAL, **json.loads(path.read_text())}
    except (OSError, ValueError):
        cfg = dict(DEFAULT_EDITORIAL)
    try:  # bounded format-mix changes made by the weekly strategist (delete the file to undo)
        from src.evaluators.strategist import load_overrides
        over = load_overrides().get("daily_targets")
        if over:
            cfg["daily_targets"] = {**(cfg.get("daily_targets") or {}), **over}
    except Exception:  # noqa: BLE001 - overrides are optional
        pass
    return cfg


# ---------------------------------------------------------------------------
# 1. OBSERVE: read-only tools
# ---------------------------------------------------------------------------

_LAST_RADAR_OFFLINE = False


def tool_radar(max_age_hours: float = 48.0, limit: int = 25) -> List[Dict[str, Any]]:
    """Fresh, uncovered official signals, best first."""
    global _LAST_RADAR_OFFLINE
    from src import pipeline, source_engine

    harvest = source_engine.harvest(max_age_hours=max_age_hours)
    _LAST_RADAR_OFFLINE = bool(getattr(harvest, "offline", False))
    signals = harvest.signals
    out = []
    for s in signals:
        if pipeline.is_already_covered(s["url"], s["headline"]):
            continue
        out.append(s)
        if len(out) >= limit:
            break
    return out


def tool_recent_coverage(days: int = 7) -> List[Dict[str, Any]]:
    """What we published recently (headline, format, created_at) so the plan avoids repetition."""
    import sqlite3

    db = os.getenv("DATABASE_PATH", str(ROOT_DIR / "storage" / "published_history.db"))
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    try:
        with sqlite3.connect(db) as conn:
            rows = conn.execute(
                "SELECT headline, format_type, created_at FROM posts WHERE created_at >= ? ORDER BY id DESC LIMIT 60",
                (cutoff,),
            ).fetchall()
        return [{"headline": h, "format": f, "created_at": c} for h, f, c in rows]
    except sqlite3.Error:
        return []


def tool_kpis() -> Dict[str, Any]:
    try:
        from src import kpi

        return kpi.weekly_kpis()
    except Exception as exc:  # optional layer; never block planning
        return {"status": "unavailable", "reason": str(exc)[:120]}


def tool_experiment_policy() -> Dict[str, Any]:
    try:
        from src import experiments

        return experiments.policy()
    except Exception as exc:
        return {"status": "unavailable", "reason": str(exc)[:120]}


def tool_accounts() -> Dict[str, Any]:
    try:
        from src import platform_registry

        return platform_registry.accounts_overview(live_ping=False)
    except Exception as exc:
        return {"status": "unavailable", "reason": str(exc)[:120]}


def tool_budget(now: Optional[float] = None) -> Dict[str, int]:
    """Remaining publishes allowed today per format (scheduler caps minus what ran)."""
    from src import scheduler

    now = now or time.time()
    st = scheduler.SchedulerState()
    caps = scheduler.daily_caps()
    remaining_total = max(0, caps["total"] - st.count("total", now))
    return {f: max(0, min(caps[f] - st.count(f, now), remaining_total)) for f in FORMATS} | {"total": remaining_total}


def tool_audience_questions(now: Optional[float] = None) -> List[Dict[str, Any]]:
    """Real questions people are asking about AI (our comments first, then Hacker News)."""
    try:
        from src import audience_questions
        return audience_questions.gather(now)
    except Exception as exc:  # noqa: BLE001 - an add-on, never a blocker
        logger.warning("[Brain] audience questions unavailable: %s", exc)
        return []


def observe(now: Optional[float] = None) -> Dict[str, Any]:
    radar = tool_radar()
    return {
        "radar": radar,
        "questions": tool_audience_questions(now),
        "radar_offline": _LAST_RADAR_OFFLINE,
        "coverage": tool_recent_coverage(),
        "kpis": tool_kpis(),
        "policy": tool_experiment_policy(),
        "accounts": tool_accounts(),
        "budget": tool_budget(now),
        "editorial": editorial_config(),
    }


# ---------------------------------------------------------------------------
# 2. PLAN
# ---------------------------------------------------------------------------

def _compact_radar(radar: List[Dict[str, Any]]) -> str:
    lines = []
    for i, s in enumerate(radar):
        age = f"{s['age_hours']:.0f}h" if s.get("age_hours") is not None else "new"
        lines.append(f"[{i}] ({s.get('org')}, {s.get('signal_type')}, score {s.get('score')}, {age}) "
                     f"{s.get('headline')} :: {str(s.get('summary', ''))[:160]}")
    return "\n".join(lines)


def _reel_lessons() -> str:
    try:
        from src.evaluators import reel_postmortem
        return reel_postmortem.planner_brief() or "(no reel analysed yet)"
    except Exception:  # noqa: BLE001
        return "(unavailable)"


def _compact_questions(questions: List[Dict[str, Any]]) -> str:
    return "\n".join(f"[Q{i}] ({q.get('source')}) {q.get('text')}" for i, q in enumerate(questions)) or "(none)"


def _llm_plan(obs: Dict[str, Any]) -> Dict[str, Any]:
    ed = obs["editorial"]
    kpis = obs["kpis"]
    kpi_brief = json.dumps(kpis, default=str)[:1500]
    policy_brief = json.dumps(obs["policy"], default=str)[:800]
    coverage = "\n".join(f"- {c['format']}: {c['headline']}" for c in obs["coverage"][:30]) or "(nothing yet)"
    prompt = f"""You are the editor-in-chief of "Era of AI", an AI news brand on short-form social.
MISSION: {ed['mission']}

Choose today's content from the RADAR (official sources, freshest first). Rules:
- Budget left today per format: {json.dumps(obs['budget'])}. Never exceed it.
- At most {ed['max_per_org_per_day']} items about the same organisation today. Prefer variety across labs.
- Format fit: {json.dumps(ed['format_rules'])}
- Avoid: {'; '.join(ed['avoid'])}
- Do not repeat anything in RECENT COVERAGE.
- angle = one sentence telling the scriptwriter what to emphasise for viewers. Use only facts in the radar item; no new numbers.
- Use KPIs and experiment results to bias formats/angles that perform, but keep exploring.
- AUDIENCE QUESTIONS are real questions people are asking. When a radar story genuinely answers one,
  set "question_index" on that slot: the reel will open on the viewer's own question. Use each question
  at most once, prefer reels, and never force a match (null when nothing fits).

RECENT COVERAGE (last 7 days):
{coverage}

WHAT OUR RECENT REELS TAUGHT US (same-age views, skip rate = viewers lost in the first seconds):
{_reel_lessons()}
Prefer stories a broad builder audience feels; for niche infrastructure news, choose an angle about the result.

KPIs (last 7 days vs previous):
{kpi_brief}

EXPERIMENT POLICY:
{policy_brief}

AUDIENCE QUESTIONS:
{_compact_questions(obs.get('questions') or [])}

RADAR:
{_compact_radar(obs['radar'])}

Respond with JSON:
{{"slots": [{{"story_index": <int>, "format": "reel|post|story", "angle": "<sentence>", "priority": <1-5>, "why": "<short>", "question_index": <int or null>}}],
  "skipped": [{{"story_index": <int>, "reason": "<short>"}}],
  "notes": "<2 sentences: today's editorial focus>"}}"""
    return llm_client.generate_json(prompt, temperature=0.4, timeout=90.0, purpose="brain_plan",
                                    required_keys=("slots",))


def _deterministic_plan(obs: Dict[str, Any]) -> Dict[str, Any]:
    fmt_for = {"model_release": "reel", "product_launch": "reel", "tooling_release": "story",
               "method": "post", "research": "post"}
    min_score = float(os.getenv("BRAIN_MIN_SCORE_SECONDARY", "60"))
    slots = []
    for i, s in enumerate(obs["radar"]):
        weak_type = s.get("signal_type") in ("other", "company")
        secondary = s.get("category") in ("press", "community")
        if weak_type and (secondary or float(s.get("score") or 0) < min_score):
            continue  # a quiet day should publish less, not fill slots with chatter
        if secondary and float(s.get("score") or 0) < min_score:
            continue
        fmt = fmt_for.get(s.get("signal_type"), "story")
        slots.append({"story_index": i, "format": fmt, "priority": 3,
                      "angle": "", "why": f"{s.get('signal_type')} from {s.get('org')} (score {s.get('score')})"})
    return {"slots": slots, "skipped": [], "notes": "Deterministic plan (no LLM): best radar items, format by signal type."}


# ---------------------------------------------------------------------------
# 3. VALIDATE
# ---------------------------------------------------------------------------

def validate_plan(raw: Dict[str, Any], obs: Dict[str, Any]) -> Dict[str, Any]:
    radar = obs["radar"]
    ed = obs["editorial"]
    targets = ed.get("daily_targets") or {}
    budget = dict(obs["budget"])
    for f in FORMATS:  # editorial targets can only lower the scheduler's hard caps
        if f in targets:
            budget[f] = min(budget.get(f, 0), int(targets[f]))
    per_org: Counter = Counter()
    used_idx: set = set()
    questions = obs.get("questions") or []
    used_q: set = set()
    accepted, rejected = [], []

    slots = sorted(raw.get("slots") or [], key=lambda s: int(s.get("priority", 3) or 3))
    for slot in slots:
        try:
            idx = int(slot.get("story_index"))
        except (TypeError, ValueError):
            rejected.append({**slot, "reason": "bad story_index"})
            continue
        fmt = str(slot.get("format", "")).lower()
        if not (0 <= idx < len(radar)):
            rejected.append({**slot, "reason": "story not in radar"})
            continue
        story = radar[idx]
        org = story.get("org", "?")
        angle = str(slot.get("angle") or "").strip()
        if fmt not in FORMATS:
            reason = f"unknown format {fmt!r}"
        elif idx in used_idx:
            reason = "story already planned"
        elif budget.get(fmt, 0) <= 0 or budget.get("total", 0) <= 0:
            reason = f"no {fmt} budget left today"
        elif per_org[org] >= int(ed.get("max_per_org_per_day", 2)):
            reason = f"too many {org} items today"
        elif angle and ungrounded_numbers(angle, [story.get("headline", ""), story.get("summary", "")]):
            reason = "angle contains numbers not in the story"
        else:
            reason = ""
        if reason:
            rejected.append({**slot, "reason": reason})
            continue
        used_idx.add(idx)
        per_org[org] += 1
        budget[fmt] -= 1
        budget["total"] -= 1
        question = _paired_question(slot, story, questions, used_q)
        accepted.append({
            "format": fmt, "angle": angle, "why": str(slot.get("why") or "")[:200],
            "audience_question": question,
            "story": {k: story.get(k) for k in ("tier", "source_name", "headline", "url", "summary", "org",
                                                 "category", "signal_type", "score", "published_at")},
            "status": "pending", "post_id": None,
        })
    return {"slots": accepted, "rejected": rejected, "notes": str(raw.get("notes") or "")[:400]}


def _paired_question(slot: Dict[str, Any], story: Dict[str, Any], questions: List[Dict[str, Any]],
                     used: set) -> Optional[Dict[str, Any]]:
    """The audience question the editor paired with this slot, if it is real, unused and on topic.
    A bad pairing drops the question, never the slot."""
    from src import audience_questions

    qi = slot.get("question_index")
    if qi is None or qi == "":
        return None
    try:
        qi = int(qi)
    except (TypeError, ValueError):
        return None
    if not (0 <= qi < len(questions)) or qi in used:
        return None
    q = questions[qi]
    if not audience_questions.question_matches_story(q.get("text", ""), story):
        logger.info("[Brain] dropped question pairing (no shared topic): %r -> %r",
                    q.get("text"), story.get("headline"))
        return None
    used.add(qi)
    return {k: q.get(k) for k in ("text", "source", "url")}


# ---------------------------------------------------------------------------
# Plan lifecycle
# ---------------------------------------------------------------------------

def make_plan(now: Optional[float] = None, obs: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    now = now or time.time()
    obs = obs or observe(now)
    if obs.get("radar_offline") and not obs["radar"]:
        # Every news source failed: a plan built now would be empty and would veto every slot for
        # its whole lifetime. Keep the current plan and let the scheduler retry soon.
        logger.warning("[Brain] all news sources unreachable; plan not replaced (will retry).")
        return {"mode": "offline", "slots": [], "rejected": [], "notes": "news sources unreachable",
                "radar_size": 0}
    mode = "deterministic"
    raw: Dict[str, Any]
    if obs["radar"] and llm_client.is_configured():
        try:
            raw = _llm_plan(obs)
            mode = "llm"
        except (llm_client.LLMError, llm_client.LLMUnavailable) as exc:
            logger.warning("[Brain] LLM planning failed (%s); using deterministic editor.", exc)
            raw = _deterministic_plan(obs)
    else:
        raw = _deterministic_plan(obs)
    plan = validate_plan(raw, obs)
    ttl_h = float(obs["editorial"].get("plan_ttl_hours", 6))
    plan.update({
        "mode": mode,
        "generated_at": datetime.fromtimestamp(now, tz=timezone.utc).isoformat(),
        "expires_at": now + ttl_h * 3600,
        "radar_size": len(obs["radar"]),
        "radar_ok": not obs.get("radar_offline", False),
        "budget": obs["budget"],
    })
    save_plan(plan)
    logger.info("[Brain] %s plan: %d slots accepted, %d rejected. %s",
                mode, len(plan["slots"]), len(plan["rejected"]), plan["notes"])
    return plan


def save_plan(plan: Dict[str, Any]) -> None:
    path = _plan_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(plan, indent=2, default=str))
        tmp.replace(path)
    except OSError as exc:
        logger.warning("[Brain] could not save plan: %s", exc)


def load_plan(now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    try:
        plan = json.loads(_plan_path().read_text())
    except (OSError, ValueError):
        return None
    if float(plan.get("expires_at", 0)) <= (now or time.time()):
        return None
    return plan


def next_slot_for(fmt: str, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """The next pending plan slot for `fmt`, claimed (status=running). None if no valid plan/slot."""
    from src import pipeline

    plan = load_plan(now)
    if not plan:
        return None
    for i, slot in enumerate(plan["slots"]):
        if slot["format"] != fmt or slot["status"] != "pending":
            continue
        story = slot["story"]
        if pipeline.is_already_covered(story["url"], story["headline"]):
            slot["status"] = "covered_elsewhere"
            continue
        slot["status"] = "running"
        slot["claimed_at"] = time.time()
        save_plan(plan)
        return {"index": i, **slot}
    save_plan(plan)
    return None


def complete_slot(index: int, result: Dict[str, Any]) -> None:
    plan = load_plan()
    if not plan or not (0 <= index < len(plan["slots"])):
        return
    slot = plan["slots"][index]
    slot["post_id"] = result.get("post_id")
    slot["status"] = "done" if result.get("post_id") else f"failed:{result.get('status', 'unknown')}"
    if not result.get("post_id") and _transient_failure(result) and int(slot.get("retries", 0)) < SLOT_RETRIES:
        # A network drop or model error says nothing about the story: give it one more go.
        slot["retries"] = int(slot.get("retries", 0)) + 1
        slot["status"] = "pending"
    save_plan(plan)


SLOT_RETRIES = 1


def _transient_failure(result: Dict[str, Any]) -> bool:
    """True for failures caused by the plumbing (LLM/network/render), not by the story or the gate."""
    from src import ops
    if ops.cycle_outcome(result) != "failed":
        return False  # blocked by the quality gate, skipped or capped: retrying would not help
    return str(result.get("status") or "") in ("llm_failed", "llm_unavailable", "error", "render_failed") \
        or any(w in str(result.get("reason") or result.get("error") or "")
               for w in ("ConnectError", "Timeout", "HTTP 5", "Transport"))


def candidate_from_slot(slot: Dict[str, Any]) -> Dict[str, Any]:
    cand = dict(slot["story"])
    cand["editorial_angle"] = slot.get("angle") or ""
    if slot.get("audience_question"):
        cand["audience_question"] = slot["audience_question"]
    cand["source_category"] = cand.get("category")
    return cand


def status() -> Dict[str, Any]:
    plan = load_plan()
    if not plan:
        return {"plan": None}
    counts = Counter(s["status"].split(":")[0] for s in plan["slots"])
    return {"plan": {"mode": plan["mode"], "generated_at": plan["generated_at"], "notes": plan["notes"],
                     "slots": len(plan["slots"]), "by_status": dict(counts), "rejected": len(plan["rejected"])}}
