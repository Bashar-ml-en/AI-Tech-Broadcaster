"""Tests for the experiment framework (src/experiments.py) and its hook-engine integration."""

import json
import random
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src import experiments as ex
from src import hook_engine, llm_client
from src.insights_collector import apply_metrics_schema

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


def _db(tmp_path):
    path = tmp_path / "exp.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, format_type TEXT, headline TEXT, "
                     "created_at TEXT, published_at TEXT, publish_results_json TEXT, post_payload TEXT)")
        apply_metrics_schema(conn)
    ex.ensure_schema(path)
    return path


def _add_post(path, pid, published, fmt="reel", metrics=(), arms=None):
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO posts (id, format_type, headline, created_at, published_at) VALUES (?,?,?,?,?)",
                     (pid, fmt, f"post {pid}", published.strftime("%Y-%m-%d %H:%M:%S"),
                      published.strftime("%Y-%m-%d %H:%M:%S")))
        for i, m in enumerate(metrics):
            row = dict(platform="instagram", views=0, likes=0, comments=0, shares=0, saves=0,
                       data_source="real", collected_at=(published + timedelta(hours=30 + i)).isoformat())
            row.update(m)
            conn.execute("INSERT INTO post_metrics (post_id, platform, collected_at, views, likes, comments, shares, "
                         "saves, format_type, data_source) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (pid, row["platform"], row["collected_at"], row["views"], row["likes"], row["comments"],
                          row["shares"], row["saves"], fmt, row["data_source"]))
        for dim, arm in (arms or {}).items():
            conn.execute("INSERT OR REPLACE INTO experiment_assignments VALUES (?,?,?,?)",
                         (pid, dim, arm, published.isoformat()))


def _two_arm_history(path, n=30, good="good", bad="bad", dim="hook_pattern"):
    pid = 1
    for i in range(n):
        when = NOW - timedelta(days=2 + (i % 20))
        _add_post(path, pid, when, metrics=[{"views": 5000 + i, "likes": 400, "shares": 50}], arms={dim: good})
        pid += 1
        _add_post(path, pid, when, metrics=[{"views": 100 + i, "likes": 1}], arms={dim: bad})
        pid += 1


def test_record_post_variants(tmp_path):
    path = _db(tmp_path)
    brief = {"hook_pattern": "Stat", "style": "keynote", "format": "reel", "source_category": None}
    arms = ex.record_post_variants(7, brief, db_path=path, now=NOW.replace(hour=14))
    assert arms == {"hook_pattern": "stat", "style": "keynote", "format": "reel", "hour_bucket": "12-17"}
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM experiment_assignments WHERE post_id=7").fetchone()[0] == 4
    # never raises, even with an unusable path
    assert ex.record_post_variants(8, brief, db_path=tmp_path) == {}
    assert ex.record_post_variants(9, None, db_path=path) == {"hour_bucket": ex.hour_bucket()}


def test_hour_buckets():
    assert [ex.hour_bucket(NOW.replace(hour=h)) for h in (0, 5, 6, 11, 12, 17, 18, 23)] == \
        ["00-05", "00-05", "06-11", "06-11", "12-17", "12-17", "18-23", "18-23"]


def test_post_outcome_none_without_real_data_or_too_young(tmp_path):
    path = _db(tmp_path)
    assert ex.post_outcome(1, db_path=tmp_path / "missing.db") is None
    _add_post(path, 1, NOW - timedelta(days=3))  # no metrics
    _add_post(path, 2, NOW - timedelta(days=3), metrics=[{"views": 100, "data_source": "simulated"}])
    _add_post(path, 3, NOW - timedelta(hours=10), metrics=[{"views": 100, "collected_at": NOW.isoformat()}])
    assert ex.post_outcome(1, db_path=path, now=NOW) is None
    assert ex.post_outcome(2, db_path=path, now=NOW) is None
    assert ex.post_outcome(3, db_path=path, now=NOW) is None


def test_post_outcome_percentiles(tmp_path):
    path = _db(tmp_path)
    _add_post(path, 1, NOW - timedelta(days=3), metrics=[{"views": 1000, "likes": 100}])
    _add_post(path, 2, NOW - timedelta(days=3), metrics=[{"views": 10, "likes": 0}])
    # latest snapshot wins: post 3's first snapshot is huge, the latest is middling
    _add_post(path, 3, NOW - timedelta(days=3), metrics=[{"views": 99999, "likes": 9999}, {"views": 500, "likes": 20}])
    # different format is a different cohort
    _add_post(path, 4, NOW - timedelta(days=3), fmt="post", metrics=[{"views": 1}])
    o = {pid: ex.post_outcome(pid, db_path=path, now=NOW) for pid in (1, 2, 3, 4)}
    assert o[1] > o[3] > o[2]
    assert o[1] == pytest.approx((5 / 6 + 5 / 6) / 2, abs=1e-4)
    assert o[4] == 0.5  # alone in its cohort -> neutral
    # cross-platform average
    _add_post(path, 5, NOW - timedelta(days=3), metrics=[{"views": 2000, "likes": 300},
                                                          {"platform": "x", "views": 5, "likes": 0}])
    assert 0 < ex.post_outcome(5, db_path=path, now=NOW) < 1


def test_choose_arm_uniform_without_data(tmp_path, monkeypatch):
    path = _db(tmp_path)
    rng = random.Random(1)
    counts = {"a": 0, "b": 0, "c": 0}
    for _ in range(1500):
        counts[ex.choose_arm("hook_pattern", ["a", "b", "c"], db_path=path, rng=rng)] += 1
    assert all(400 < c < 600 for c in counts.values())
    monkeypatch.setenv("EXPERIMENT_EXPLORATION", "0")
    assert ex.choose_arm("hook_pattern", ["a", "b"], db_path=path, rng=rng, default="b") == "b"
    assert ex.choose_arm("hook_pattern", [], db_path=path) == ""
    assert ex.choose_arm("hook_pattern", ["only"], db_path=path) == "only"


def test_thompson_converges_to_better_arm(tmp_path, monkeypatch):
    monkeypatch.setenv("EXPERIMENT_EXPLORATION", "0")
    path = _db(tmp_path)
    _two_arm_history(path)
    stats = ex.arm_stats("hook_pattern", db_path=path, now=NOW)
    assert stats["good"]["n"] == 30 and stats["good"]["successes"] == 30
    assert stats["bad"]["successes"] == 0 and stats["bad"]["mean"] < 0.5
    rng = random.Random(42)
    picks = [ex.choose_arm("hook_pattern", ["good", "bad"], db_path=path, rng=rng, now=NOW) for _ in range(300)]
    assert picks.count("good") / len(picks) > 0.95


def test_exploration_floor_holds(tmp_path, monkeypatch):
    monkeypatch.setenv("EXPERIMENT_EXPLORATION", "0.3")
    path = _db(tmp_path)
    _two_arm_history(path)
    rng = random.Random(7)
    picks = [ex.choose_arm("hook_pattern", ["good", "bad"], db_path=path, rng=rng, now=NOW) for _ in range(1000)]
    share_bad = picks.count("bad") / len(picks)
    assert 0.10 < share_bad < 0.20  # ~0.3 / 2


def test_policy_update_expiry_and_min_samples(tmp_path, monkeypatch):
    pol_path = tmp_path / "policy.json"
    monkeypatch.setenv("EXPERIMENT_POLICY_PATH", str(pol_path))
    path = _db(tmp_path)
    _two_arm_history(path, n=6)
    _add_post(path, 900, NOW - timedelta(days=3), metrics=[{"views": 50}], arms={"style": "keynote"})
    doc = ex.update_policy(now=NOW, db_path=path)
    assert json.loads(pol_path.read_text())["generated_at"] == doc["generated_at"]
    hook = doc["dimensions"]["hook_pattern"]
    assert hook["status"] == "ok" and hook["preferred"] == ["good"]
    assert hook["weights"]["good"] > hook["weights"]["bad"]
    assert doc["dimensions"]["style"]["status"] == "insufficient data"  # n=1 < 5
    assert doc["dimensions"]["format"]["status"] == "insufficient data"
    assert ex.policy(now=NOW + timedelta(days=13))["generated_at"] == doc["generated_at"]
    assert ex.policy(now=NOW + timedelta(days=15)) == {}  # expired (TTL 14d)
    pol_path.write_text("{not json")
    assert ex.policy(now=NOW) == {}


def test_policy_acts_as_prior(tmp_path, monkeypatch):
    monkeypatch.setenv("EXPERIMENT_EXPLORATION", "0")
    monkeypatch.setenv("EXPERIMENT_PRIOR_STRENGTH", "20")
    pol_path = tmp_path / "policy.json"
    monkeypatch.setenv("EXPERIMENT_POLICY_PATH", str(pol_path))
    path = _db(tmp_path)
    pol_path.write_text(json.dumps({
        "generated_at": NOW.isoformat(), "expires_at": (NOW + timedelta(days=7)).isoformat(),
        "dimensions": {"style": {"status": "ok", "preferred": ["neon"], "weights": {"neon": 0.8, "swiss": 0.2}}},
    }))
    rng = random.Random(3)
    picks = [ex.choose_arm("style", ["neon", "swiss"], db_path=path, rng=rng, now=NOW) for _ in range(400)]
    assert picks.count("neon") > 300
    # expired policy is ignored -> no evidence -> default
    later = NOW + timedelta(days=8)
    assert ex.choose_arm("style", ["neon", "swiss"], db_path=path, rng=rng, default="swiss", now=later) == "swiss"


def _fake_hooks(prompt, **kw):
    if kw.get("purpose") == "hook_generate":
        return {"hooks": [
            {"pattern": "stat", "text": "71.2% on SWE-bench Verified, and the weights are free"},
            {"pattern": "question", "text": "What happens when a top coding model ships with open weights?"},
        ]}
    return {"scores": [{"index": 0, "overall": 8.7}, {"index": 1, "overall": 7.1}, {"index": 2, "overall": 5.0}]}


def test_hook_engine_uses_bandit_among_eligible(tmp_path, monkeypatch):
    path = _db(tmp_path)
    monkeypatch.setenv("EXPERIMENT_DB_PATH", str(path))
    monkeypatch.setenv("EXPERIMENT_EXPLORATION", "0")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setattr(llm_client, "generate_json", _fake_hooks)
    now = datetime.now(timezone.utc)
    pid = 1
    for i in range(20):  # "question" hooks have performed far better than "stat" hooks
        when = now - timedelta(days=2 + i % 10)
        _add_post(path, pid, when, metrics=[{"views": 9000, "likes": 900}], arms={"hook_pattern": "question"})
        _add_post(path, pid + 1, when, metrics=[{"views": 50}], arms={"hook_pattern": "stat"})
        pid += 2
    script = {"title": "DeepSeek releases V5 with open weights", "core_hook": "DeepSeek just put V5 on Hugging Face.",
              "benchmark_or_proof": "The model card reports 71.2% on SWE-bench Verified."}
    out = hook_engine.improve_hook(script, "DeepSeek V5 scores 71.2% on SWE-bench Verified.")
    assert out["hook_pattern"] == "question" and out["core_hook"].startswith("What happens")
    assert out["hook_selection"] == "experiment"
    # below-threshold variants are never eligible, whatever the bandit thinks
    monkeypatch.setenv("HOOK_MIN_SCORE", "8")
    out = hook_engine.improve_hook(dict(script), "DeepSeek V5 scores 71.2% on SWE-bench Verified.")
    assert out["hook_pattern"] == "stat" and out["hook_selection"] == "top_score"
