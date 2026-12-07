"""2026-12-07: the Mac slept overnight (lid closed, on battery) and woke for ~45 s an hour with no
network. Every wake fired every job, all failed, and one wake saved an EMPTY 6-hour editor plan that
then vetoed every reel. The daily Story brief also never posted: it needed 2 published items in one
UTC day while the caps allow 2 reels and most days publish 1."""

import json
import sqlite3
import time
from datetime import datetime, timezone

import pytest

from src import brain, pipeline, scheduler, source_engine, story_brief


@pytest.fixture(autouse=True)
def _paths(monkeypatch, tmp_path):
    monkeypatch.setenv("BRAIN_PLAN_PATH", str(tmp_path / "plan.json"))
    monkeypatch.setenv("EDITORIAL_CONFIG_PATH", str(tmp_path / "editorial.json"))
    monkeypatch.setattr(pipeline, "is_already_covered", lambda *a, **k: False)


def _obs(**kw):
    o = {"radar": [], "coverage": [], "kpis": {}, "policy": {}, "accounts": {},
         "budget": {"reel": 2, "post": 0, "story": 1, "total": 3}, "editorial": dict(brain.DEFAULT_EDITORIAL)}
    o.update(kw)
    return o


def test_harvest_with_every_source_failing_is_offline():
    bad = [source_engine.SourceReport("a", False, error="ConnectError"),
           source_engine.SourceReport("b", False, error="ConnectError")]
    assert source_engine.HarvestResult(reports=bad).offline
    mixed = bad + [source_engine.SourceReport("c", True)]
    assert not source_engine.HarvestResult(reports=mixed).offline
    assert not source_engine.HarvestResult().offline


def test_offline_plan_is_not_saved_and_keeps_the_old_one(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    brain.save_plan({"expires_at": time.time() + 3600, "slots": [], "radar_size": 5, "radar_ok": True})
    res = brain.make_plan(obs=_obs(radar_offline=True))
    assert res["mode"] == "offline"
    assert brain.load_plan()["radar_size"] == 5  # untouched


def test_plan_from_before_the_fix_with_no_news_does_not_veto(monkeypatch, tmp_path):
    """The live 13:01 plan: radar_size 0, no radar_ok marker. The reel must run normally."""
    monkeypatch.setenv("ENABLE_BRAIN", "true")
    brain.save_plan({"expires_at": time.time() + 3600, "slots": [], "rejected": [], "radar_size": 0})
    ran = []
    monkeypatch.setattr(pipeline, "execute_broadcast_cycle", lambda **k: ran.append(k) or {"status": "no_new_stories"})
    s = scheduler.Scheduler(scheduler.SchedulerState(tmp_path / "s.json"))
    assert s.run_format("reel", time.time()).get("status") != "editor_skipped"
    assert ran


def test_offline_tick_skips_network_jobs_without_marking_them(monkeypatch, tmp_path):
    monkeypatch.setattr(scheduler, "network_online", lambda timeout=4.0: False)
    monkeypatch.setattr(pipeline, "execute_broadcast_cycle", lambda **k: pytest.fail("no cycle while offline"))
    s = scheduler.Scheduler(scheduler.SchedulerState(tmp_path / "s.json"))
    out = s.tick(time.time())
    assert out["offline"]["status"] == "offline"
    for job in ("plan", "radar", "reel", "story", "engage", "insights"):
        assert s.state.last(job) is None, job  # fires as soon as the network is back


def test_offline_plan_retries_in_ten_minutes(monkeypatch, tmp_path):
    monkeypatch.setattr(scheduler, "network_online", lambda timeout=4.0: True)
    monkeypatch.setenv("ENABLE_BRAIN", "true")
    monkeypatch.setattr(brain, "make_plan", lambda now=None: {"mode": "offline", "slots": [], "rejected": []})
    s = scheduler.Scheduler(scheduler.SchedulerState(tmp_path / "s.json"))
    now = time.time()
    for job in ("radar", "engage", "insights", "review", "evaluate", "strategy"):
        s.state.mark(job, now)
    monkeypatch.setattr(scheduler, "chrono_gate_allows", lambda *a, **k: (False, "off_peak"))
    s.tick(now)
    iv = scheduler.intervals()["plan"]
    assert now - s.state.last("plan") == pytest.approx(iv - 600, abs=1)


def test_network_check_can_be_disabled(monkeypatch):
    monkeypatch.setenv("SCHEDULER_NETWORK_CHECK", "false")
    assert scheduler.network_online() is True


def _db(tmp_path, rows):
    db = tmp_path / "p.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, source_url TEXT, headline TEXT, format_type TEXT,"
                  " hook_narration TEXT, body_narration TEXT, call_to_action TEXT, publish_status TEXT,"
                  " post_payload TEXT, created_at TEXT)")
        c.executemany("INSERT INTO posts (source_url, headline, format_type, hook_narration, body_narration,"
                      " call_to_action, publish_status, post_payload, created_at) VALUES (?,?,?,?,?,?,?,?,?)", rows)
    return str(db)


def _at(hours_ago):
    return datetime.fromtimestamp(time.time() - hours_ago * 3600, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def test_story_brief_runs_on_one_reel_from_the_last_24_hours(monkeypatch, tmp_path):
    monkeypatch.delenv("STORY_BRIEF_MIN_ITEMS", raising=False)
    rows = [("https://mistral.ai/news/vibe", "Mistral Vibe", "reel", "Mistral shipped Vibe.", "", "", "published", "{}", _at(10)),
            ("https://openai.com/old", "Old news", "reel", "Old.", "", "", "published", "{}", _at(30))]
    monkeypatch.setenv("DATABASE_PATH", _db(tmp_path, rows))
    b = story_brief.build_brief()
    assert b and [i["title"] for i in b["items"]] == ["Mistral Vibe"]


def test_format_status_is_logged_once_per_change(monkeypatch, tmp_path, caplog):
    s = scheduler.Scheduler(scheduler.SchedulerState(tmp_path / "s.json"))
    out = {"reel": {"status": "editor_skipped", "reason": "no reel worth publishing"}}
    with caplog.at_level("INFO", logger="scheduler"):
        s._log_format_status(out, 1.0)
        s._log_format_status(out, 2.0)
    assert sum("reel: editor_skipped" in r.message for r in caplog.records) == 1
    assert s.state.data["format_status"]["reel"]["reason"] == "no reel worth publishing"
