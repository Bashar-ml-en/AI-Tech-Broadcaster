"""Evaluator sub-agents: grades from real data, two-day escalation, bounded strategist, reports."""

import json
import sqlite3
from datetime import datetime, timezone

import pytest

from src import brain
from src.evaluators import agent_health, performance, runner, strategist

NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc).timestamp()
GOALS = {"growth_plan": {"start_date": "2026-12-04", "baseline": {"instagram": {"followers": 6, "monthly_views": 0}},
                         "milestones": {"instagram": {"followers": {"30": 150}, "monthly_views": {"30": 10000}}}}}


def _db(tmp_path, posts):
    db = str(tmp_path / "h.db")
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, format_type TEXT, publish_status TEXT, last_error TEXT, "
                  "post_payload TEXT, publish_results_json TEXT, created_at TEXT)")
        c.execute("CREATE TABLE post_metrics (post_id INT, platform TEXT, views INT, data_source TEXT)")
        for i, p in enumerate(posts, 1):
            c.execute("INSERT INTO posts VALUES (?,?,?,?,?,?,?)", (i, p["fmt"], p.get("status", "published"), p.get("err"),
                      json.dumps({"brief": {"hook_score": p.get("hook", 8)}}), json.dumps(p.get("results", [])), p["at"]))
            if p.get("views") is not None:
                c.execute("INSERT INTO post_metrics VALUES (?,?,?,?)", (i, "instagram", p["views"], "real"))
    return db


def at(days_ago):
    return datetime.fromtimestamp(NOW - days_ago * 86400, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def test_performance_flags_view_drop_and_drivers(tmp_path):
    posts = [{"fmt": "reel", "at": at(10), "views": 1000}, {"fmt": "post", "at": at(9), "views": 1000}]
    posts += [{"fmt": "reel", "at": at(d), "views": 300} for d in (1, 2, 3)]
    posts += [{"fmt": "post", "at": at(d), "views": 50} for d in (1, 2, 3)]
    out = performance.evaluate(NOW, _db(tmp_path, posts), GOALS)
    assert out["views_wow"] == pytest.approx(-0.475, abs=0.01)
    assert out["grade"] == "fail" and any("down" in f["text"] for f in out["findings"])
    assert out["drivers"]["best_format"] == "reel" and out["drivers"]["worst_format"] == "post"


def test_agent_health_grades_and_escalates_on_second_failing_day(tmp_path):
    bad = [{"fmt": "reel", "at": at(0.1), "status": "blocked", "err": "numeric_grounding failed"} for _ in range(3)]
    bad.append({"fmt": "post", "at": at(0.1), "results": [{"platform": "instagram", "mode": "live", "status": "failed",
                                                             "error_code": "COMPOSIO_ERROR"}]})
    db = _db(tmp_path, bad)
    first = agent_health.evaluate(NOW, db)
    assert first["stages"]["quality_gate"]["grade"] == "fail"
    assert "numeric_grounding" in first["stages"]["quality_gate"]["top_reason"]
    assert first["stages"]["publishing"]["top_errors"] == ["instagram:COMPOSIO_ERROR"]
    assert first["escalate"] == []
    second = agent_health.evaluate(NOW, db)
    assert "quality_gate" in second["escalate"] and "publishing" in second["escalate"]


def test_strategist_moves_one_step_within_bounds_and_brain_reads_it(monkeypatch):
    perf = {"by_format": {"reel": {"posts": 6, "avg_views": 900}, "post": {"posts": 6, "avg_views": 300}}, "findings": []}
    d = strategist.decide(perf, {"reel": 2, "post": 1})
    assert d["targets"] == {"reel": 3, "post": 0} and d["changes"]
    assert brain.editorial_config()["daily_targets"]["reel"] == 3
    d2 = strategist.decide(perf, {"reel": 3, "post": 0})
    assert not d2["changes"] and d2["proposals"]  # at its bound: proposal only


def test_strategist_needs_samples_and_a_clear_gap():
    few = {"by_format": {"reel": {"posts": 2, "avg_views": 900}, "post": {"posts": 6, "avg_views": 300}}}
    close = {"by_format": {"reel": {"posts": 9, "avg_views": 330}, "post": {"posts": 9, "avg_views": 300}}}
    assert not strategist.decide(few, {"reel": 2, "post": 1}, apply=False)["changes"]
    assert not strategist.decide(close, {"reel": 2, "post": 1}, apply=False)["changes"]


def test_overrides_are_clamped(monkeypatch, tmp_path):
    p = tmp_path / "o.json"
    p.write_text(json.dumps({"daily_targets": {"reel": 99, "post": -3, "story": 5}}))
    monkeypatch.setenv("EDITORIAL_OVERRIDES_PATH", str(p))
    assert strategist.load_overrides() == {"daily_targets": {"reel": 3, "post": 0}}


def test_runner_saves_reports_and_sends_once(tmp_path, monkeypatch):
    monkeypatch.setenv("WEEKLY_REPORT_DIR", str(tmp_path / "r"))
    db = _db(tmp_path, [{"fmt": "reel", "at": at(1), "views": 100}])
    sent = []
    card = runner.run_daily(NOW, db, notify=True, sender=lambda t: sent.append(t) or {"sent": True})
    assert card["report"].endswith(".md") and "Daily evaluation" in open(card["report"]).read()
    assert len(sent) == 1 and "Agents:" in sent[0]
    wk = runner.run_weekly(NOW, db, notify=False, apply=False)
    assert "Weekly strategy" in open(wk["report"]).read()
