"""Agent health evaluator: grades every pipeline stage from what the agents actually did."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src import growth

ROOT = Path(__file__).resolve().parent.parent.parent

# stage -> (warn below, fail below) on a 0..1 score; for "rate of bad things" stages the score is 1 - rate.
THRESHOLDS = {
    "curation": (0.6, 0.3),       # posts produced / daily target
    "scripting": (0.8, 0.5),      # cycles without script/LLM failure
    "hooks": (0.7, 0.6),          # mean selected hook score / 10
    "quality_gate": (0.6, 0.4),   # share of posts not blocked
    "publishing": (0.9, 0.7),     # live platform results not failed
    "ai_budget": (0.2, 0.05),     # share of today's AI budget still free
}


def _state_path() -> Path:
    return Path(os.getenv("EVALUATOR_STATE_PATH", str(ROOT / "storage" / "evaluator_state.json")))


def _grade(stage: str, score: Optional[float]) -> str:
    if score is None:
        return "no_data"
    warn, fail = THRESHOLDS[stage]
    return "fail" if score < fail else "warn" if score < warn else "ok"


def _daily_target() -> int:
    try:
        from src import brain
        t = brain.editorial_config().get("daily_targets") or {}
        return max(1, sum(int(v) for k, v in t.items() if k in ("reel", "post")))
    except Exception:  # noqa: BLE001
        return 3


def evaluate(now: Optional[float] = None, db_path: Optional[str] = None) -> Dict[str, Any]:
    now = now or time.time()
    since = datetime.fromtimestamp(now - 86400, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    rows: List[Dict[str, Any]] = []
    try:
        with sqlite3.connect(db_path or growth._db()) as conn:
            conn.row_factory = sqlite3.Row
            rows = [dict(r) for r in conn.execute(
                "SELECT format_type, publish_status, last_error, post_payload, publish_results_json "
                "FROM posts WHERE created_at >= ?", (since,))]
    except sqlite3.Error:
        pass

    content = [r for r in rows if r.get("format_type") in ("reel", "post")]
    statuses = Counter(r.get("publish_status") or "" for r in rows)
    blocked = statuses.get("blocked", 0)
    script_fail = sum(1 for r in rows if "llm" in str(r.get("last_error") or "").lower())
    hook_scores, results = [], []
    models: Counter = Counter()
    for r in rows:
        try:
            payload = json.loads(r.get("post_payload") or "{}")
            models.update((payload.get("llm_models") or {}).values())
            brief = (payload.get("brief") or {})
            if isinstance(brief.get("hook_score"), (int, float)):
                hook_scores.append(float(brief["hook_score"]))
        except (TypeError, ValueError):
            pass
        try:
            results += [x for x in json.loads(r.get("publish_results_json") or "[]") if isinstance(x, dict)]
        except (TypeError, ValueError):
            pass
    live = [x for x in results if x.get("mode") == "live"]
    failed = [x for x in live if x.get("status") == "failed"]
    try:
        from src import llm_client
        limit = llm_client.daily_call_limit()
        budget_free = (1 - llm_client.calls_today(now) / limit) if limit else 1.0
    except Exception:  # noqa: BLE001
        budget_free = None

    scores = {
        "curation": min(1.0, len(content) / _daily_target()),
        "scripting": (1 - script_fail / len(rows)) if rows else None,
        "hooks": (sum(hook_scores) / len(hook_scores) / 10) if hook_scores else None,
        "quality_gate": (1 - blocked / len(rows)) if rows else None,
        "publishing": (1 - len(failed) / len(live)) if live else None,
        "ai_budget": budget_free,
    }
    stages = {k: {"score": round(v, 3) if v is not None else None, "grade": _grade(k, v)} for k, v in scores.items()}
    top_block = Counter(str(r.get("last_error") or "")[:80] for r in rows if r.get("publish_status") == "blocked").most_common(1)
    if top_block:
        stages["quality_gate"]["top_reason"] = top_block[0][0]
    fail_codes = Counter(f"{x.get('platform')}:{x.get('error_code')}" for x in failed).most_common(3)
    if fail_codes:
        stages["publishing"]["top_errors"] = [c for c, _ in fail_codes]

    # Escalate only a stage that fails on two daily runs in a row (one bad day can be noise).
    state = {}
    try:
        state = json.loads(_state_path().read_text())
    except (OSError, ValueError):
        pass
    prev = state.get("last_grades", {})
    escalate = [k for k, v in stages.items() if v["grade"] == "fail" and prev.get(k) == "fail"]
    try:
        _state_path().parent.mkdir(parents=True, exist_ok=True)
        _state_path().write_text(json.dumps({"last_grades": {k: v["grade"] for k, v in stages.items()},
                                             "at": now}))
    except OSError:
        pass
    grades = [v["grade"] for v in stages.values()]
    # Informational only: several models in a day means the free-quota pool rolled over.
    return {"stages": stages, "escalate": escalate, "posts_24h": len(rows), "models_24h": dict(models),
            "grade": "fail" if "fail" in grades else "warn" if "warn" in grades else "ok"}
