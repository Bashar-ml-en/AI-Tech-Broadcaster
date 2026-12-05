"""Runs the evaluators, saves scorecards, and sends the admin a short summary."""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("evaluators")


def _reports_dir() -> Path:
    from src import kpi
    return kpi.reports_dir()


def _save(name: str, card: Dict[str, Any], lines: List[str], now: float) -> str:
    day = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")
    d = _reports_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}-{day}.json").write_text(json.dumps(card, indent=2, default=str))
    (d / f"{name}-{day}.md").write_text("\n".join(lines) + "\n")
    return str(d / f"{name}-{day}.md")


def _send(lines: List[str], key: str, sender=None) -> Dict[str, Any]:
    from src import ops
    return ops.alert("\n".join(lines)[:3500], key=key, min_gap_s=0, sender=sender)


def run_daily(now: Optional[float] = None, db_path: Optional[str] = None, notify: bool = True,
              sender=None) -> Dict[str, Any]:
    """Performance + agent health scorecards. Never raises."""
    now = now or time.time()
    from src import growth
    from src.evaluators import agent_health, performance
    card: Dict[str, Any] = {"at": now}
    try:
        card["performance"] = performance.evaluate(now, db_path)
    except Exception as exc:  # noqa: BLE001
        card["performance"] = {"grade": "error", "error": str(exc)[:200]}
    try:
        card["health"] = agent_health.evaluate(now, db_path)
    except Exception as exc:  # noqa: BLE001
        card["health"] = {"grade": "error", "error": str(exc)[:200]}

    perf, health = card["performance"], card["health"]
    icon = {"ok": "🟢", "warn": "🟡", "fail": "🔴", "no_data": "⚪", "error": "⚠️"}
    lines = ["📊 Daily evaluation"]
    if perf.get("pace"):
        lines += growth.summary_lines(perf["pace"])
    if perf.get("views_wow") is not None:
        lines.append(f"Views week over week: {perf['views_wow'] * 100:+.0f}%")
    if perf.get("drivers"):
        lines.append("Drivers: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in perf["drivers"].items()))
    lines += [f"• {f['text']}" for f in perf.get("findings") or []]
    lines.append("Agents: " + "  ".join(f"{icon.get(v['grade'], '')}{k}" for k, v in (health.get("stages") or {}).items()))
    if len(health.get("models_24h") or {}) > 1:
        lines.append("AI models used (quota pool rolled over): "
                     + ", ".join(f"{m} ×{n}" for m, n in health["models_24h"].items()))
    if health.get("escalate"):
        lines.append("🔴 Failing two days running: " + ", ".join(health["escalate"]))
    card["report"] = _save("evaluation", card, lines, now)
    if notify:
        card["telegram"] = _send(lines, key=f"eval:{int(now // 86400)}", sender=sender)
    return card


def run_weekly(now: Optional[float] = None, db_path: Optional[str] = None, notify: bool = True,
               apply: bool = True, sender=None) -> Dict[str, Any]:
    """Strategist: bounded format-mix change plus proposals. Never raises."""
    now = now or time.time()
    from src.evaluators import performance, strategist
    try:
        perf = performance.evaluate(now, db_path)
        decision = strategist.decide(perf, strategist.current_targets(), apply=apply)
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:200]}
    lines = ["🧭 Weekly strategy"]
    lines += [f"✅ Applied: {c}" for c in decision["changes"]] or ["No automatic change this week."]
    lines += [f"💡 Proposal: {p}" for p in decision["proposals"]]
    card = {"at": now, "performance": perf, "decision": decision}
    card["report"] = _save("strategy", card, lines, now)
    if notify:
        card["telegram"] = _send(lines, key=f"strategy:{int(now // 86400)}", sender=sender)
    return card
