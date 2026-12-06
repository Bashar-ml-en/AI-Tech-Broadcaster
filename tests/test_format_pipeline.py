"""Pipeline side of the format spec: deck planning, daily Story brief (renderers: test_format_spec.py)."""
import json
import sqlite3
from datetime import datetime, timezone

from src import pipeline, story_brief

CANON = {
    "title": "DeepSeek releases V5 with open weights", "core_hook": "DeepSeek just put V5 on Hugging Face.",
    "technical_mechanism": "V5 is a mixture-of-experts model.",
    "engineering_implication": "Developers can self-host it with vLLM.",
    "benchmark_or_proof": "The model card reports 71.2% on SWE-bench Verified.",
    "forward_question": "Would you self-host it? [A] Yes [B] Not yet",
    "key_points": ["V5 activates a fraction of its parameters per token.", "It scores 99% on everything.",
                   "Weights are on Hugging Face under MIT.", "V5 activates a fraction of its parameters per token."],
    "send_line": "You can run a frontier-class coding model on your own hardware now.",
}
CAND = {"headline": "DeepSeek releases V5", "url": "https://huggingface.co/deepseek-ai/DeepSeek-V5",
        "summary": "DeepSeek released V5.", "signal_type": "model_release", "age_hours": 2.0}


def test_plan_deck_grounds_points_and_picks_type(monkeypatch):
    monkeypatch.setenv("EXPERIMENT_EXPLORATION", "0")
    d = pipeline._plan_deck(CANON, CAND)
    assert d["deck_type"] == "breaking"
    assert d["key_points"] == [CANON["key_points"][0], CANON["key_points"][2]]  # invented number + duplicate dropped
    assert d["send_line"] == CANON["send_line"]
    assert d["layout_family"] in ("cards", "editorial", "data") and d["cta_variant"] in ("send", "save")
    d2 = pipeline._plan_deck({**CANON, "send_line": "It is 10x cheaper."}, {**CAND, "signal_type": "method"})
    assert d2["deck_type"] == "explainer" and d2["send_line"] == CANON["engineering_implication"]


def test_route_briefs_carry_spec_fields():
    briefs = pipeline.route_format_briefs(CANON, CAND, format_target="post")
    for k in ("deck_type", "key_points", "layout_family", "cta_variant", "send_line"):
        assert k in briefs["post"]
    assert CANON["send_line"] in briefs["reel"]["body_narration"]
    caps = briefs["post"]["platform_captions"]
    assert "https://" not in caps["facebook"] and caps["facebook_first_comment"].startswith("Source: https://")


def _db(tmp_path, rows):
    db = tmp_path / "p.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, source_url TEXT, headline TEXT, format_type TEXT,"
                  " hook_narration TEXT, body_narration TEXT, call_to_action TEXT, publish_status TEXT,"
                  " post_payload TEXT, created_at TEXT)")
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        c.executemany("INSERT INTO posts (source_url, headline, format_type, hook_narration, body_narration,"
                      " call_to_action, publish_status, post_payload, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                      [(*r, now) for r in rows])
    return str(db)


def test_brief_uses_only_todays_public_items_and_renders(monkeypatch, tmp_path):
    from src import carousel_generator as cg
    rows = [("https://openai.com/a", "OpenAI ships GPT-7", "reel", "OpenAI shipped GPT-7 for agents.", "",
             "Will you try it? [A] Yes [B] Later", "published", json.dumps({"curation": {"total": 34}})),
            ("https://deepmind.google/b", "DeepMind paper", "post", "A new method.", "", "", "partial", "{}"),
            ("https://x.ai/c", "Blocked one", "reel", "x", "", "", "blocked", "{}"),
            ("https://x.ai/d", "TikTok draft", "reel", "x", "", "", "draft", "{}")]
    monkeypatch.setenv("DATABASE_PATH", _db(tmp_path, rows))
    b = story_brief.build_brief()
    assert [i["title"] for i in b["items"]] == ["OpenAI ships GPT-7", "DeepMind paper"]
    assert b["poll"] == {"question": "Will you try it?", "a": "Yes", "b": "Later"}
    monkeypatch.setattr(cg, "STAGING_DIR", tmp_path)
    assert len(cg.generate_daily_story_brief(b["items"], b["poll"], b["reel_teaser"], b["cta"])) == 5


def test_brief_skips_quiet_day(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_PATH", _db(tmp_path, []))
    assert story_brief.run_daily_brief()["status"] == "skipped"


def test_scheduler_story_brief_once_per_day_after_hour(monkeypatch, tmp_path):
    from src import scheduler
    monkeypatch.setenv("STORY_MODE", "daily_brief")
    monkeypatch.setenv("STORY_BRIEF_EARLIEST_HOUR_UTC", "15")
    calls = []
    monkeypatch.setattr(story_brief, "run_daily_brief", lambda now=None: calls.append(now) or {"status": "published", "post_id": 9})
    s = scheduler.Scheduler(scheduler.SchedulerState(tmp_path / "s.json"))
    morning, evening = (datetime(2026, 11, 30, h, tzinfo=timezone.utc).timestamp() for h in (9, 18))
    assert s.run_format("story", morning)["status"] == "waiting"
    assert s.run_format("story", evening)["post_id"] == 9
    assert s.run_format("story", evening + 3600)["status"] == "done_today" and len(calls) == 1
