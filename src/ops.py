"""
Unattended operation: pause switch, auto-pause after repeated failures, alerts and a
daily heartbeat to the admin's PRIVATE Telegram chat (kpi._send_telegram refuses
channels and groups).

The pause flag lives in its own file (storage/scheduler_pause.json) so `manage.py pause`
works while the scheduler is running: the scheduler re-reads it on every tick.
While paused, nothing is planned, rendered or published; comment ingestion and the
insights job keep running so data keeps flowing.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger("ops")

ROOT = Path(__file__).resolve().parent.parent
FAILURE_STATUSES = {"error", "failed", "llm_failed", "llm_unavailable", "render_failed"}


def _pause_path() -> Path:
    return Path(os.getenv("SCHEDULER_PAUSE_PATH", str(ROOT / "storage" / "scheduler_pause.json")))


def _ops_path() -> Path:
    return Path(os.getenv("OPS_STATE_PATH", str(ROOT / "storage" / "ops_state.json")))


def _read(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path, data: Dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(path)
    except OSError as exc:
        logger.warning("[Ops] could not write %s: %s", path.name, exc)


# ---------------------------------------------------------------- pause switch
def paused() -> Optional[Dict[str, Any]]:
    data = _read(_pause_path())
    return data if data.get("paused") else None


def pause(reason: str, by: str = "manual") -> Dict[str, Any]:
    data = {"paused": True, "reason": reason[:300], "by": by, "at": time.time()}
    _write(_pause_path(), data)
    return data


def resume() -> None:
    _write(_pause_path(), {"paused": False, "at": time.time()})
    state = _read(_ops_path())
    state["consecutive_failures"] = 0
    state["consecutive_blocks"] = 0
    _write(_ops_path(), state)


# ---------------------------------------------------------------------- alerts
def alert(text: str, key: Optional[str] = None, min_gap_s: float = 3600.0,
          sender=None) -> Dict[str, Any]:
    """Send `text` to the admin's private chat; identical keys are rate-limited."""
    state = _read(_ops_path())
    sent = state.setdefault("alerts", {})
    k = key or text[:80]
    if time.time() - float(sent.get(k, 0)) < min_gap_s:
        return {"sent": False, "reason": "rate_limited"}
    if sender is None:
        from src.kpi import _send_telegram as sender
    res = sender(text)
    if res.get("sent"):
        sent[k] = time.time()
        state["alerts"] = {a: t for a, t in sent.items() if time.time() - float(t) < 7 * 86400}
        _write(_ops_path(), state)
    return res


PUBLISHED_OVERALL = {"published", "partial", "simulated", "draft"}


def cycle_outcome(res: Optional[Dict[str, Any]]) -> str:
    """One word for what a cycle achieved: published | blocked | failed | skipped.

    A cycle that wrote a post the quality gate then stopped is "blocked", not a success:
    only "published" may use up a daily cap or reset the failure counters.
    """
    res = res or {}
    status = str(res.get("status") or "")
    overall = str(((res.get("dispatch_result") or {}).get("overall")) or "")
    if status in FAILURE_STATUSES or overall == "failed":
        return "failed"
    if overall == "blocked" or status == "blocked":
        return "blocked"
    if res.get("post_id") and (overall in PUBLISHED_OVERALL or status in PUBLISHED_OVERALL
                               or (not overall and status == "success")):
        return "published"
    return "skipped"


def _remember(state: Dict[str, Any], fmt: str, res: Dict[str, Any], outcome: str) -> None:
    """Keep the last 20 cycle outcomes for the live dashboard."""
    if outcome == "skipped" and not res.get("post_id"):
        return
    disp = res.get("dispatch_result") or {}
    recent = state.setdefault("recent_cycles", [])
    recent.append({
        "at": time.time(), "format": fmt, "outcome": outcome, "status": res.get("status"),
        "post_id": res.get("post_id"), "story": str(res.get("selected_story") or res.get("story") or "")[:140],
        "reason": str(disp.get("reason") or res.get("message") or res.get("error") or res.get("reason") or "")[:240],
    })
    del recent[:-20]


def record_cycle(fmt: str, res: Optional[Dict[str, Any]], sender=None) -> Dict[str, Any]:
    """Track outcomes; alert on failures and blocks; auto-pause after N failures or N blocks in a row."""
    res = res or {}
    status = str(res.get("status") or "")
    overall = str(((res.get("dispatch_result") or {}).get("overall")) or "")
    outcome = cycle_outcome(res)
    state = _read(_ops_path())
    _remember(state, fmt, res, outcome)
    out: Dict[str, Any] = {"status": status, "outcome": outcome}
    if outcome == "failed":
        n = int(state.get("consecutive_failures", 0)) + 1
        state["consecutive_failures"] = n
        state.setdefault("failures_today", {})
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        state["failures_today"] = {day: int(state["failures_today"].get(day, 0)) + 1}
        _write(_ops_path(), state)
        detail = res.get("message") or res.get("error") or overall or status
        limit = int(os.getenv("AUTO_PAUSE_AFTER_FAILURES", "3"))
        if limit and n >= limit and not paused():
            pause(f"{n} failed cycles in a row (last: {fmt} {status}: {detail})"[:300], by="auto")
            alert(f"⏸️ Publishing PAUSED after {n} failed cycles in a row.\nLast: {fmt} → {status}: {str(detail)[:200]}\n"
                  "Fix the cause, then run: manage.py resume", key="auto_pause", min_gap_s=0, sender=sender)
            out["auto_paused"] = True
        else:
            alert(f"⚠️ {fmt} cycle failed ({status}): {str(detail)[:200]}", key=f"fail:{fmt}:{status}", sender=sender)
        return out
    if status == "llm_quota_exhausted":
        alert("🧮 AI budget or quota for today is used up; publishing waits until it resets.",
              key="llm_budget", min_gap_s=6 * 3600, sender=sender)
    if outcome == "blocked":
        n = int(state.get("consecutive_blocks", 0)) + 1
        state["consecutive_blocks"] = n
        _write(_ops_path(), state)
        reason = str((res.get("dispatch_result") or {}).get("reason") or "")[:200]
        limit = int(os.getenv("AUTO_PAUSE_AFTER_BLOCKS", "3"))
        if limit and n >= limit and not paused():
            pause(f"{n} posts in a row blocked by the quality gate (last: {fmt}: {reason})"[:300], by="auto")
            alert(f"⏸️ Publishing PAUSED: the quality gate blocked {n} posts in a row.\nLast reason: {reason}\n"
                  "Check the scripts, then run: manage.py resume", key="auto_pause_blocks", min_gap_s=0, sender=sender)
            out["auto_paused"] = True
        else:
            alert(f"🛑 Quality gate blocked a {fmt}: {str(res.get('selected_story', ''))[:120]}\n{reason}",
                  key=f"blocked:{res.get('post_id')}", sender=sender)
        return out
    if outcome == "published":
        state["consecutive_failures"] = 0
        state["consecutive_blocks"] = 0
    _write(_ops_path(), state)
    return out


def recent_cycles() -> list:
    return list(_read(_ops_path()).get("recent_cycles") or [])


def heartbeat_due(now: Optional[float] = None) -> bool:
    now = now or time.time()
    dt = datetime.fromtimestamp(now, tz=timezone.utc)
    hour = int(os.getenv("HEARTBEAT_HOUR_UTC", "20"))
    return dt.hour >= hour and _read(_ops_path()).get("heartbeat_day") != dt.strftime("%Y-%m-%d")


def heartbeat(day_counts: Dict[str, Any], now: Optional[float] = None, sender=None) -> Dict[str, Any]:
    """Daily status: what went out, failures, AI calls, publish mode, pause state."""
    now = now or time.time()
    day = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")
    from src import llm_client
    from src.publish_types import effective_publish_mode
    state = _read(_ops_path())
    p = paused()
    lines = [f"💓 Daily status {day}",
             f"Mode: {effective_publish_mode()}" + (f" · PAUSED ({p.get('reason', '')[:80]})" if p else ""),
             "Published today: " + (", ".join(f"{k} {v}" for k, v in sorted(day_counts.items()) if k != "total")
                                   or "nothing"),
             f"Failures today: {int((state.get('failures_today') or {}).get(day, 0))}",
             f"AI calls today: {llm_client.calls_today(now)}/{llm_client.daily_call_limit() or '∞'}"]
    res = alert("\n".join(lines), key=f"heartbeat:{day}", min_gap_s=0, sender=sender)
    state = _read(_ops_path())
    state["heartbeat_day"] = day
    _write(_ops_path(), state)
    return res
