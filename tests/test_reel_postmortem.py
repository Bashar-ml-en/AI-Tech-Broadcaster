"""Reel post-mortem on the real 2026-12-08 numbers: Mistral Vibe 117 views / 63% skipped vs
vLLM 9 views / 89% skipped, both ~6 s average watch."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src import lessons
from src.evaluators import reel_postmortem as pm

PUB_A = datetime(2026, 12, 6, 10, 52, tzinfo=timezone.utc)
PUB_B = datetime(2026, 12, 8, 13, 34, tzinfo=timezone.utc)


def _ts(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "p.db"
    monkeypatch.setenv("POSTMORTEM_STATE_PATH", str(tmp_path / "pm.json"))
    with sqlite3.connect(path) as c:
        c.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, headline TEXT, hook_narration TEXT, body_narration TEXT,"
                  " post_payload TEXT, published_at TEXT, created_at TEXT, format_type TEXT, publish_status TEXT)")
        c.execute("CREATE TABLE post_metrics (post_id INTEGER, platform TEXT, collected_at TEXT, views INTEGER,"
                  " avg_watch_sec REAL, skip_rate REAL, data_source TEXT)")
        c.execute("INSERT INTO posts VALUES (10719, 'Mistral Vibe: The Agent for Chonky Codebases',"
                  " 'Mistral AI just released Vibe, a coding agent designed to navigate and edit complex repositories.',"
                  " 'It edits large codebases.', ?, ?, ?, 'reel', 'published')",
                  (json.dumps({"brief": {"hook_pattern": "breaking"}}), PUB_A.strftime("%Y-%m-%d %H:%M:%S"), ""))
        c.execute("INSERT INTO posts VALUES (10721, 'vLLM v0.35.0: Blackwell Support and Massive Speedups',"
                  " '2.63x faster decode and verify speeds are now possible using Qwen4Exp Blackwell FP8 QSA.',"
                  " 'Fused all-reduce and RMSNorm on Hopper; disaggregated serving on Blackwell.', ?, ?, ?, 'reel', 'published')",
                  (json.dumps({"brief": {"hook_pattern": "stat"}}), PUB_B.strftime("%Y-%m-%d %H:%M:%S"), ""))
        rows = [(10719, _ts(PUB_A + timedelta(hours=23)), 95, 5.9, 63.0),
                (10719, _ts(PUB_A + timedelta(hours=72)), 117, 5.9, 63.0),
                (10721, _ts(PUB_B + timedelta(hours=13)), 7, 6.0, 88.9),
                (10721, _ts(PUB_B + timedelta(hours=25)), 9, 6.0, 88.9)]
        c.executemany("INSERT INTO post_metrics VALUES (?, 'instagram', ?, ?, ?, ?, 'real')", rows)
    return str(path)


def test_jargon_and_topic_detection():
    assert pm.jargon_terms("2.63x faster decode using Qwen4Exp Blackwell FP8 QSA.") == ["Qwen4Exp", "FP8", "QSA"]
    assert pm.jargon_terms("Mistral AI just released Vibe, a coding agent for big repos.") == []
    assert pm.topic_breadth("disaggregated serving with FP8 kernels on Blackwell") == "infrastructure"
    assert pm.topic_breadth("a coding agent for complex repositories") == "broad"


def test_compares_at_equal_age_and_explains_the_loser(db):
    reels = {r["post_id"]: r for r in pm.load_reels(db)}
    a = pm.analyse(reels[10721], [reels[10719]], hours=24)
    assert a["views"] == 9 and a["median_views"] == 95          # 24h vs 24h, not 117 at 3 days
    assert a["verdict"] == "below" and a["early_signal"]
    causes = {f["cause"] for f in a["findings"]}
    assert {"hook", "jargon", "retention", "topic"} <= causes
    assert any("89% swiped away" in f["evidence"] and "63%" in f["evidence"] for f in a["findings"])


def test_run_once_per_age_proposes_lessons_and_feeds_the_planner(db, monkeypatch):
    proposed = []
    monkeypatch.setattr(lessons, "propose", lambda text, source, evidence="", notify=True:
                        proposed.append((text, source)) or len(proposed))
    sent = []
    now = (PUB_B + timedelta(hours=26)).timestamp()
    out = pm.run(now=now, db_path=db, sender=lambda text, **k: sent.append(text) or {"ok": True})
    keys = {(r["post_id"], r["hours"]) for r in out["reports"]}
    assert (10721, 24.0) in keys and (10719, 72.0) in keys
    assert any(src == "performance:jargon" for _, src in proposed)
    assert pm.run(now=now + 3600, db_path=db, notify=False)["analysed"] == 0   # no repeats
    assert "vLLM v0.35.0" in pm.planner_brief() and "skipped" in pm.planner_brief()


def test_lessons_propose_dedupes(monkeypatch, tmp_path):
    monkeypatch.setenv("TRACE_DB_PATH", str(tmp_path / "t.db"))
    a = lessons.propose("Keep the hook to at most one technical term.", "performance:jargon", notify=False)
    b = lessons.propose("Keep the hook to at most one technical term, explained.", "performance:jargon", notify=False)
    assert a and a == b


def test_jargon_hook_loses_to_a_plain_one(monkeypatch):
    from src import hook_engine, llm_client
    monkeypatch.setattr(llm_client, "is_configured", lambda: True)

    def fake(prompt, **kw):
        if kw.get("purpose") == "hook_generate":
            return {"hooks": [{"pattern": "stat", "text": "2.63x faster decode using Qwen4Exp Blackwell FP8 QSA kernels."},
                              {"pattern": "consequence", "text": "vLLM now serves big models 2.63x faster on new GPUs."}]}
        return {"scores": [{"index": 0, "overall": 8.5}, {"index": 1, "overall": 7.8}]}
    monkeypatch.setattr(llm_client, "generate_json", fake)
    script = {"title": "vLLM v0.35.0", "core_hook": "", "technical_mechanism": "x", "engineering_implication": "y",
              "benchmark_or_proof": "2.63x faster decode"}
    src = "vLLM v0.35.0 delivers 2.63x faster decode with Qwen4Exp Blackwell FP8 QSA kernels on new GPUs; serves big models."
    out = hook_engine.improve_hook(script, src, fmt="reel")
    assert out["hook_pattern"] == "consequence"
