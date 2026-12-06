"""Tests for the editor-in-chief brain: plan -> validate -> execute."""

import json
import time
from types import SimpleNamespace

import pytest

from src import brain, llm_client

RADAR = [
    {"headline": "Introducing GPT-7", "url": "https://openai.com/index/gpt-7", "summary": "OpenAI releases GPT-7 with a 2M context window.",
     "org": "OpenAI", "signal_type": "model_release", "score": 91.0, "category": "lab", "tier": 1, "source_name": "OpenAI News"},
    {"headline": "OpenAI ships Codex update", "url": "https://openai.com/index/codex", "summary": "Codex gets faster.",
     "org": "OpenAI", "signal_type": "product_launch", "score": 80.0, "category": "lab", "tier": 1, "source_name": "OpenAI News"},
    {"headline": "OpenAI policy note", "url": "https://openai.com/index/policy", "summary": "A policy note.",
     "org": "OpenAI", "signal_type": "company", "score": 50.0, "category": "lab", "tier": 1, "source_name": "OpenAI News"},
    {"headline": "A new distillation method", "url": "https://huggingface.co/papers/1", "summary": "Distillation that keeps 95% quality.",
     "org": "Hugging Face", "signal_type": "method", "score": 70.0, "category": "research", "tier": 2, "source_name": "HF Papers"},
]


def _obs(**kw):
    o = {"radar": list(RADAR), "coverage": [], "kpis": {}, "policy": {}, "accounts": {},
         "budget": {"reel": 2, "post": 1, "story": 2, "total": 4},
         "editorial": dict(brain.DEFAULT_EDITORIAL, daily_targets={"reel": 3, "post": 2, "story": 3})}
    o.update(kw)
    return o


@pytest.fixture(autouse=True)
def paths(monkeypatch, tmp_path):
    monkeypatch.setenv("BRAIN_PLAN_PATH", str(tmp_path / "plan.json"))
    monkeypatch.setenv("EDITORIAL_CONFIG_PATH", str(tmp_path / "editorial.json"))
    from src import pipeline
    monkeypatch.setattr(pipeline, "is_already_covered", lambda url, h="": False)


def test_validation_enforces_radar_caps_diversity_and_grounding():
    raw = {"slots": [
        {"story_index": 0, "format": "reel", "angle": "The 2M context window is the headline for builders.", "priority": 1},
        {"story_index": 0, "format": "story", "angle": "", "priority": 2},                       # duplicate story
        {"story_index": 1, "format": "reel", "angle": "Codex is now 3x faster.", "priority": 2},  # ungrounded "3"
        {"story_index": 1, "format": "story", "angle": "", "priority": 3},
        {"story_index": 2, "format": "story", "angle": "", "priority": 4},                       # 3rd OpenAI item
        {"story_index": 3, "format": "post", "angle": "Keeps 95% quality.", "priority": 2},
        {"story_index": 3, "format": "post", "angle": "", "priority": 5},                        # dup
        {"story_index": 99, "format": "reel"},                                                  # not in radar
        {"story_index": 0, "format": "podcast"},
    ]}
    plan = brain.validate_plan(raw, _obs())
    accepted = [(s["story"]["url"].rsplit("/", 1)[-1], s["format"]) for s in plan["slots"]]
    assert accepted == [("gpt-7", "reel"), ("1", "post"), ("codex", "story")]
    reasons = " | ".join(r["reason"] for r in plan["rejected"])
    for expected in ("already planned", "numbers not in the story", "too many OpenAI", "not in radar", "unknown format"):
        assert expected in reasons


def test_budget_exhaustion_rejects():
    raw = {"slots": [{"story_index": 0, "format": "reel"}, {"story_index": 3, "format": "reel"}]}
    plan = brain.validate_plan(raw, _obs(budget={"reel": 1, "post": 0, "story": 0, "total": 1}))
    assert len(plan["slots"]) == 1 and "no reel budget" in plan["rejected"][0]["reason"]


def test_deterministic_plan_without_llm(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    plan = brain.make_plan(obs=_obs())
    assert plan["mode"] == "deterministic"
    fmts = {s["story"]["url"]: s["format"] for s in plan["slots"]}
    assert fmts["https://openai.com/index/gpt-7"] == "reel"
    assert fmts["https://huggingface.co/papers/1"] == "post"


def test_llm_plan_used_and_validated(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setattr(llm_client, "generate_json", lambda *a, **k: {
        "slots": [{"story_index": 3, "format": "post", "angle": "Why distillation matters", "priority": 1, "why": "fresh method"},
                  {"story_index": 7, "format": "reel"}],
        "notes": "Research focus today."})
    plan = brain.make_plan(obs=_obs())
    assert plan["mode"] == "llm" and len(plan["slots"]) == 1 and plan["notes"] == "Research focus today."


def test_llm_failure_falls_back(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")

    def boom(*a, **k):
        raise llm_client.LLMError("503")

    monkeypatch.setattr(llm_client, "generate_json", boom)
    assert brain.make_plan(obs=_obs())["mode"] == "deterministic"


def test_slot_claim_complete_and_expiry(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    brain.make_plan(obs=_obs())
    slot = brain.next_slot_for("reel")
    assert slot and slot["story"]["url"].endswith("gpt-7")
    cand = brain.candidate_from_slot(slot)
    assert cand["url"].endswith("gpt-7") and "editorial_angle" in cand
    brain.complete_slot(slot["index"], {"post_id": 42})
    plan = json.loads(open(brain._plan_path()).read())
    assert plan["slots"][slot["index"]]["status"] == "done"
    # the second reel slot is the Codex launch; claiming again never returns the done slot
    nxt = brain.next_slot_for("reel")
    assert nxt is None or nxt["index"] != slot["index"]
    assert brain.load_plan(now=time.time() + 7 * 3600) is None  # expired after plan_ttl_hours


def test_scheduler_uses_plan_slot(monkeypatch, tmp_path):
    from src import pipeline, scheduler

    monkeypatch.setenv("ENABLE_BRAIN", "true")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    brain.make_plan(obs=_obs())
    seen = {}

    def fake_cycle(target_format=None, candidates_override=None):
        seen["override"] = candidates_override
        return {"post_id": 7, "status": "published"}

    monkeypatch.setattr(pipeline, "execute_broadcast_cycle", fake_cycle)
    s = scheduler.Scheduler(scheduler.SchedulerState(tmp_path / "s.json"))
    res = s.run_format("reel", time.time())
    assert res["planned"] is True
    assert seen["override"][0]["url"].endswith("gpt-7")


def test_deterministic_editor_skips_chatter_and_respects_targets(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    chatter = [{"headline": f"Opinion piece {i}", "url": f"https://news.example/{i}", "summary": "s", "org": f"Press{i}",
                "signal_type": "other", "score": 45.0, "category": "press", "tier": 3, "source_name": "Press"}
               for i in range(6)]
    plan = brain.make_plan(obs=_obs(radar=chatter + list(RADAR)))
    urls = [s["story"]["url"] for s in plan["slots"]]
    assert not any("news.example" in u for u in urls)
    ed = dict(brain.DEFAULT_EDITORIAL, daily_targets={"reel": 1, "post": 0, "story": 0})
    plan2 = brain.make_plan(obs=_obs(editorial=ed))
    assert [s["format"] for s in plan2["slots"]] == ["reel"]


def test_scheduler_skips_format_when_plan_has_nothing(monkeypatch, tmp_path):
    from src import pipeline, scheduler

    monkeypatch.setenv("ENABLE_BRAIN", "true")
    monkeypatch.setenv("STORY_MODE", "per_story")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    brain.make_plan(obs=_obs(radar=[]))  # quiet day: empty but valid plan
    monkeypatch.setattr(pipeline, "execute_broadcast_cycle",
                        lambda **k: pytest.fail("must not run a filler cycle"))
    s = scheduler.Scheduler(scheduler.SchedulerState(tmp_path / "s.json"))
    assert s.run_format("story", time.time())["status"] == "editor_skipped"


def test_failed_slot_is_retried_once_after_a_network_drop():
    """2026-12-06: the 'Ash' reel slot failed on a ConnectError at 21:04 and was never retried."""
    import time as _t
    from src import brain
    brain.save_plan({"expires_at": _t.time() + 3600, "slots": [
        {"format": "reel", "status": "running", "story": {"url": "https://x.test/a", "headline": "Ash"}}]})
    net = {"status": "llm_failed", "reason": "LLM call failed for scriptwriter:reel on m: ConnectError"}
    brain.complete_slot(0, net)
    slot = brain.load_plan()["slots"][0]
    assert slot["status"] == "pending" and slot["retries"] == 1
    slot_running = brain.load_plan()
    slot_running["slots"][0]["status"] = "running"
    brain.save_plan(slot_running)
    brain.complete_slot(0, net)  # second failure: give up
    assert brain.load_plan()["slots"][0]["status"] == "failed:llm_failed"


def test_gate_block_is_not_retried():
    import time as _t
    from src import brain
    brain.save_plan({"expires_at": _t.time() + 3600, "slots": [
        {"format": "reel", "status": "running", "story": {"url": "https://x.test/b", "headline": "B"}}]})
    brain.complete_slot(0, {"status": "blocked", "reason": "[reality_judge] 6/10"})
    assert brain.load_plan()["slots"][0]["status"] == "failed:blocked"
