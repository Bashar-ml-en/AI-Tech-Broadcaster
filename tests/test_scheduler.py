"""Tests for the single scheduler: jobs, caps, fast lane, persistence, instance lock."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src import scheduler as sch

NOW = datetime(2026, 11, 29, 15, 0, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("ENABLE_CHRONO_SCHEDULER", "false")
    monkeypatch.setenv("ENABLE_BREAKING_LANE", "true")
    monkeypatch.setenv("STORY_MODE", "per_story")  # daily brief: test_format_pipeline.py
    monkeypatch.setenv("ENABLE_BRAIN", "false")  # mechanics tests; brain covered in test_brain.py
    for k in ("MAX_STORIES_PER_DAY", "MAX_REELS_PER_DAY", "MAX_POSTS_PER_DAY", "MAX_TOTAL_PER_DAY"):
        monkeypatch.delenv(k, raising=False)
    calls = []
    from src import community_engine, insights_collector, pipeline, r2_storage, repair_engine, source_engine, telegram_reply_gate

    def fake_cycle(target_format=None, candidates_override=None):
        calls.append(("cycle", target_format, bool(candidates_override)))
        return {"post_id": len(calls), "status": "published"}

    monkeypatch.setattr(pipeline, "execute_broadcast_cycle", fake_cycle)
    monkeypatch.setattr(pipeline, "is_already_covered", lambda url, h="": False)
    monkeypatch.setattr(community_engine, "ingest_and_queue_comments", lambda allow_simulated=False: calls.append(("ingest",)) or {})
    monkeypatch.setattr(telegram_reply_gate, "send_pending_reply_cards", lambda: calls.append(("cards",)) or [])
    monkeypatch.setattr(insights_collector, "collect_recent_insights", lambda: calls.append(("insights",)) or {})
    monkeypatch.setattr(repair_engine, "run_repair_cycle", lambda: calls.append(("repair",)) or {})
    monkeypatch.setattr(r2_storage, "sync_state_to_cloud", lambda: calls.append(("sync",)) or {})
    radar = SimpleNamespace(breaking=[], signals=[])
    monkeypatch.setattr(source_engine, "harvest", lambda max_age_hours=6: radar)
    state = sch.SchedulerState(tmp_path / "state.json")
    return SimpleNamespace(calls=calls, radar=radar, state=state, tmp=tmp_path)


def test_first_tick_runs_every_job_once(env):
    out = sch.Scheduler(env.state).tick(NOW)
    assert set(out) >= {"radar", "story", "reel", "post", "engage", "insights"}
    cycles = [c for c in env.calls if c[0] == "cycle"]
    assert {c[1] for c in cycles} == {"story", "reel", "post"}
    assert ("ingest",) in env.calls and ("insights",) in env.calls and ("sync",) in env.calls


def test_intervals_respected_and_state_persists(env):
    s1 = sch.Scheduler(env.state)
    s1.tick(NOW)
    n = len(env.calls)
    # A fresh scheduler (process restart) reading the same state file must not re-fire.
    s2 = sch.Scheduler(sch.SchedulerState(env.tmp / "state.json"))
    s2.tick(NOW + 60)
    assert len(env.calls) == n
    s2.tick(NOW + 16 * 60)  # story interval (15m) elapsed
    assert ("cycle", "story", False) in env.calls[n:]
    assert ("cycle", "post", False) not in env.calls[n:]


def test_daily_caps_stop_publishing(env, monkeypatch):
    monkeypatch.setenv("MAX_TOTAL_PER_DAY", "2")
    s = sch.Scheduler(env.state)
    out = s.tick(NOW)
    published = [c for c in env.calls if c[0] == "cycle"]
    assert len(published) == 2
    assert any(v.get("status") == "capped" for v in out.values() if isinstance(v, dict))


def test_breaking_fast_lane_publishes_once_with_override(env, monkeypatch):
    monkeypatch.setenv("BREAKING_FORMAT", "reel")
    sig = {"url": "https://openai.com/index/gpt-7", "headline": "Introducing GPT-7", "score": 92.0}
    env.radar.breaking = [sig]
    s = sch.Scheduler(env.state)
    res = s.run_radar(NOW)
    assert res["status"] == "published"
    assert ("cycle", "reel", True) in env.calls
    # Same signal never re-published; regular reel slot counts as used.
    assert s.run_radar(NOW + 3600)["status"] == "no_breaking"
    assert s.state.last("reel") == NOW


def test_breaking_lane_respects_gap_and_caps(env, monkeypatch):
    env.radar.breaking = [{"url": "https://a/1", "headline": "A", "score": 90.0}]
    s = sch.Scheduler(env.state)
    assert s.run_radar(NOW)["status"] == "published"
    env.radar.breaking = [{"url": "https://a/2", "headline": "B", "score": 90.0}]
    assert s.run_radar(NOW + 600)["status"] == "gap_wait"
    monkeypatch.setenv("MAX_REELS_PER_DAY", "1")
    assert s.run_radar(NOW + 3 * 3600)["status"] == "capped"


def test_failed_job_is_isolated(env, monkeypatch):
    from src import community_engine

    def boom(allow_simulated=False):
        raise RuntimeError("api down")

    monkeypatch.setattr(community_engine, "ingest_and_queue_comments", boom)
    out = sch.Scheduler(env.state).tick(NOW)
    assert out["engage"]["status"] == "error"
    assert ("insights",) in env.calls  # later jobs still ran


def test_chrono_gate(monkeypatch):
    from src import chrono_optimizer

    monkeypatch.setenv("ENABLE_CHRONO_SCHEDULER", "true")
    monkeypatch.setenv("ENABLED_PLATFORMS", "instagram")
    monkeypatch.setattr(chrono_optimizer, "is_peak_window", lambda p, format_type="reel", now=None: False)
    monkeypatch.setattr(chrono_optimizer, "next_slot",
                        lambda p, format_type="reel", now=None: datetime(2026, 11, 29, 17, 0, tzinfo=timezone.utc))
    ok, reason = sch.chrono_gate_allows("post", NOW, NOW - 3700, 60)
    assert ok is False and reason.startswith("deferred_until_")
    assert sch.chrono_gate_allows("post", NOW, NOW - 30, 60) == (False, "interval_not_elapsed")


def test_instance_lock_is_exclusive(tmp_path, monkeypatch):
    import fcntl

    path = tmp_path / ".scheduler.lock"
    other = open(path, "a+")
    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)  # simulate another process holding it
    monkeypatch.setattr(sch, "_instance_lock_file", None)
    try:
        with pytest.raises(sch.SchedulerAlreadyRunning):
            sch.acquire_instance_lock(path)
    finally:
        fcntl.flock(other, fcntl.LOCK_UN)
        other.close()


def test_remote_cron_disabled_by_default(monkeypatch):
    from fastapi.testclient import TestClient
    from src import webhook_server

    monkeypatch.setenv("ADMIN_API_KEY", "k")
    monkeypatch.delenv("ALLOW_REMOTE_CRON", raising=False)
    client = TestClient(webhook_server.app)
    r = client.post("/api/cron/reel", headers={"Authorization": "Bearer k"})
    assert r.status_code == 410
