"""2026-12-08: the daily Story brief (10722) was blocked: the fact judge saw only one-line summaries,
the quality judge used the reel rubric (Depth 5), and the brief was re-rendered every 15 minutes."""

import json
import sqlite3
import time
from datetime import datetime, timezone

import pytest

from src import llm_client, ops, pipeline, quality_gate, scheduler, story_brief

VLLM = "https://github.com/vllm-project/vllm/releases/tag/v0.35.0"


def _db(tmp_path, rows):
    db = tmp_path / "p.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, source_url TEXT, headline TEXT, format_type TEXT,"
                  " hook_narration TEXT, body_narration TEXT, call_to_action TEXT, publish_status TEXT,"
                  " post_payload TEXT, created_at TEXT)")
        c.executemany("INSERT INTO posts (id, source_url, headline, format_type, hook_narration, body_narration,"
                      " call_to_action, publish_status, post_payload, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
    return str(db)


def _now_sql(hours_ago=2):
    return datetime.fromtimestamp(time.time() - hours_ago * 3600, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


ROW = (10721, VLLM, "vLLM v0.35.0: Blackwell Support and Massive Speedups", "reel",
       "2.63x faster decode and verify speeds are now possible using Qwen4Exp Blackwell FP8 QSA.",
       "The vLLM project released version 0.35.0.", "Will you upgrade?", "published",
       json.dumps({"brief": {"send_line": "vLLM 0.35 makes serving big models much faster on new GPUs.",
                             "proof_text": "2.63x faster decode", "on_screen_points": ["Blackwell support"]}}),
       None)


def test_items_credit_the_project_use_plain_words_and_carry_verified_text(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_PATH", _db(tmp_path, [ROW[:-1] + (_now_sql(),)]))
    item = story_brief.todays_items()[0]
    assert item["lab"] == "vLLM"
    assert item["summary"].startswith("vLLM 0.35 makes serving")
    assert "Publisher: vLLM" in item["verified_text"] and "2.63x faster decode" in item["verified_text"]


def test_brief_is_gated_on_the_recapped_reels_with_the_story_rubric(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_PATH", _db(tmp_path, [ROW[:-1] + (_now_sql(),)]))
    from src import carousel_generator
    monkeypatch.setattr(carousel_generator, "generate_daily_story_brief", lambda *a, **k: ["/tmp/f1.png"], raising=False)
    monkeypatch.setattr(pipeline, "stage_media_asset", lambda f, key: {"public_url": "https://media.x/f1.jpg"})
    monkeypatch.setattr(pipeline, "_record_post_in_db", lambda **k: 42)
    import src.caption_writer as cw
    monkeypatch.setattr(cw, "write_captions", lambda *a, **k: {"instagram": "x"})
    seen = {}
    monkeypatch.setattr(pipeline, "_evaluate_and_dispatch_asset",
                        lambda **k: seen.update(k) or {"overall": "published"})
    story_brief.run_daily_brief()
    assert seen["deck_type"] == "daily_brief"
    assert "vLLM v0.35.0" in seen["source_text"] and "Publisher: vLLM" in seen["source_text"]


def test_daily_brief_uses_the_story_rubric(monkeypatch):
    prompts = []
    monkeypatch.setattr(llm_client, "is_configured", lambda: True)
    monkeypatch.setattr(llm_client, "generate_json", lambda p, **k: prompts.append(k["purpose"]) or
                        {"quality_score": 8.6, "clarity": 9, "recap_fidelity": 9, "poll_cta": 8})
    out = quality_gate.judge_content_super_quality({"deck_type": "daily_brief", "headline": "AI Daily Brief"}, "story")
    assert prompts == ["quality_judge_brief"] and out["score"] == 8.6


def test_blocked_brief_retries_only_on_new_content_and_at_most_twice(monkeypatch, tmp_path):
    monkeypatch.setenv("STORY_BRIEF_EARLIEST_HOUR_UTC", "0")
    s = scheduler.Scheduler(scheduler.SchedulerState(tmp_path / "s.json"))
    items = [{"post_id": 1}]
    monkeypatch.setattr(story_brief, "todays_items", lambda now=None: list(items))
    calls = []
    monkeypatch.setattr(story_brief, "run_daily_brief", lambda now=None: calls.append(1) or {"status": "blocked"})
    monkeypatch.setattr(ops, "cycle_outcome", lambda res: "blocked")
    now = time.time()
    s.run_story_brief(now)
    assert s.run_story_brief(now + 900)["status"] == "waiting" and len(calls) == 1   # same content: no re-render
    items.append({"post_id": 2})                                                    # a new reel published
    s.run_story_brief(now + 1800)
    assert len(calls) == 2
    items.append({"post_id": 3})
    assert s.run_story_brief(now + 2700)["status"] == "gave_up_today" and len(calls) == 2
