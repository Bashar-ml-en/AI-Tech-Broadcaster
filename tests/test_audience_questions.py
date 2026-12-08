"""Reels can open on a REAL question people are asking (never an invented one)."""

import json
import time

import httpx
import pytest

from src import audience_questions as aq
from src import brain, hook_engine, llm_client, pipeline

NOW = 1_765_000_000.0


@pytest.fixture(autouse=True)
def _on(monkeypatch, tmp_path):
    monkeypatch.setenv("ENABLE_AUDIENCE_QUESTIONS", "true")
    monkeypatch.setenv("AUDIENCE_QUESTIONS_PATH", str(tmp_path / "q.json"))
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "none.db"))
    monkeypatch.setenv("BRAIN_PLAN_PATH", str(tmp_path / "plan.json"))
    monkeypatch.setenv("EDITORIAL_CONFIG_PATH", str(tmp_path / "editorial.json"))
    monkeypatch.setattr(pipeline, "is_already_covered", lambda *a, **k: False)


def _hn_client(hits, calls=None):
    def handler(request):
        if calls is not None:
            calls.append(str(request.url))
        return httpx.Response(200, json={"hits": hits})
    return httpx.Client(transport=httpx.MockTransport(handler))


HITS = [
    {"objectID": "1", "title": "Ask HN: Is Claude Code worth it for solo developers?", "points": 80, "num_comments": 60,
     "created_at": "2026-12-05T10:00:00Z"},
    {"objectID": "2", "title": "Show HN: My new LLM wrapper", "points": 300, "num_comments": 90},        # not a question
    {"objectID": "3", "title": "Why is my sourdough flat?", "points": 200, "num_comments": 50},            # not AI
    {"objectID": "4", "title": "Ask HN: Do LLM agents work?", "points": 2, "num_comments": 1},            # no engagement
    {"objectID": "5", "title": "Can open-weight models replace GPT for coding agents?", "points": 40, "num_comments": 30},
    {"objectID": "6", "title": "Would AI agents buy cocaine from the dark web?", "points": 500, "num_comments": 400},  # unsafe
]


def test_hn_keeps_only_engaged_ai_questions_ranked():
    qs = aq.fetch_hn_questions(_hn_client(HITS), NOW)
    assert [q["text"] for q in qs] == ["Is Claude Code worth it for solo developers?",
                                       "Can open-weight models replace GPT for coding agents?"]
    assert qs[0]["url"] == "https://news.ycombinator.com/item?id=1" and qs[0]["source"] == "Hacker News"


def test_gather_caches_and_falls_back_when_offline():
    calls = []
    first = aq.gather(NOW, client=_hn_client(HITS, calls))
    assert len(first) == 2 and calls
    n = len(calls)
    assert aq.gather(NOW + 60, client=_hn_client(HITS, calls)) == first and len(calls) == n  # cached

    def down(request):
        raise httpx.ConnectError("offline")
    offline = httpx.Client(transport=httpx.MockTransport(down))
    assert aq.gather(NOW + 7 * 3600, client=offline) == first  # stale cache beats nothing


def test_disabled_returns_nothing(monkeypatch):
    monkeypatch.setenv("ENABLE_AUDIENCE_QUESTIONS", "false")
    assert aq.gather(NOW, client=_hn_client(HITS)) == []


def test_match_needs_a_shared_specific_term():
    story = {"headline": "Anthropic ships Claude Code 3", "summary": "Faster agents in the terminal.", "org": "Anthropic"}
    assert aq.question_matches_story("Is Claude Code worth it for solo developers?", story)
    assert not aq.question_matches_story("Will AI take my job?", story)  # only generic words


RADAR = [{"headline": "Anthropic ships Claude Code 3", "url": "https://anthropic.com/news/cc3",
          "summary": "Claude Code 3 runs agents in the terminal.", "org": "Anthropic", "signal_type": "product_launch",
          "score": 90.0, "category": "lab", "tier": 1, "source_name": "Anthropic News"},
         {"headline": "Mistral releases Vibe", "url": "https://mistral.ai/news/vibe", "summary": "A coding CLI.",
          "org": "Mistral", "signal_type": "product_launch", "score": 85.0, "category": "lab", "tier": 1,
          "source_name": "Mistral News"}]
QUESTIONS = [{"text": "Is Claude Code worth it for solo developers?", "source": "Hacker News",
              "url": "https://news.ycombinator.com/item?id=1"},
             {"text": "Will AI take my job?", "source": "Hacker News", "url": "https://news.ycombinator.com/item?id=9"}]


def _obs():
    return {"radar": list(RADAR), "questions": list(QUESTIONS), "coverage": [], "kpis": {}, "policy": {},
            "accounts": {}, "budget": {"reel": 2, "post": 1, "story": 1, "total": 4},
            "editorial": dict(brain.DEFAULT_EDITORIAL)}


def test_plan_pairs_a_real_question_and_drops_bad_pairings():
    raw = {"slots": [
        {"story_index": 0, "format": "reel", "priority": 1, "question_index": 0},
        {"story_index": 1, "format": "reel", "priority": 2, "question_index": 1},   # off-topic: dropped, slot kept
    ]}
    plan = brain.validate_plan(raw, _obs())
    assert len(plan["slots"]) == 2
    assert plan["slots"][0]["audience_question"]["text"] == QUESTIONS[0]["text"]
    assert plan["slots"][1]["audience_question"] is None

    reuse = brain.validate_plan({"slots": [{"story_index": 0, "format": "reel", "question_index": 0},
                                           {"story_index": 1, "format": "reel", "question_index": 0},
                                           ]}, _obs())
    assert reuse["slots"][1]["audience_question"] is None  # one question, one reel
    bad = brain.validate_plan({"slots": [{"story_index": 0, "format": "reel", "question_index": 7}]}, _obs())
    assert bad["slots"][0]["audience_question"] is None


def test_question_reaches_the_candidate_and_the_planner_prompt(monkeypatch):
    plan = brain.validate_plan({"slots": [{"story_index": 0, "format": "reel", "question_index": 0}]}, _obs())
    cand = brain.candidate_from_slot(plan["slots"][0])
    assert cand["audience_question"]["text"].startswith("Is Claude Code")

    seen = {}
    monkeypatch.setattr(llm_client, "generate_json", lambda prompt, **k: seen.update(p=prompt) or {"slots": []})
    brain._llm_plan(_obs())
    assert "[Q0] (Hacker News) Is Claude Code worth it" in seen["p"] and "question_index" in seen["p"]


def test_scriptwriter_and_hooks_use_the_question(monkeypatch):
    prompts = []

    def fake(prompt, **kw):
        prompts.append((kw.get("purpose"), prompt))
        if kw.get("purpose") == "hook_generate":
            return {"hooks": [{"pattern": "audience_question", "text": "Is Claude Code worth it for solo developers now?"}]}
        if kw.get("purpose") == "hook_judge":
            return {"scores": [{"index": 0, "overall": 9}, {"index": 1, "overall": 5}]}
        return {"title": "Claude Code 3 ships", "core_hook": "Anthropic ships Claude Code 3 for the terminal.",
                "technical_mechanism": "Claude Code 3 runs agents in the terminal.", "engineering_implication": "x y z",
                "benchmark_or_proof": "Runs agents in the terminal.", "forward_question": "Will you try it?",
                "send_line": "Agents in your terminal."}
    monkeypatch.setattr(llm_client, "is_configured", lambda: True)
    monkeypatch.setattr(llm_client, "generate_json", fake)
    monkeypatch.setattr(pipeline, "_revise_for_fidelity", lambda script, *a, **k: script)
    monkeypatch.setenv("HOOK_MIN_SCORE", "6.5")
    cand = {"headline": RADAR[0]["headline"], "url": RADAR[0]["url"], "audience_question": QUESTIONS[0]}
    script = pipeline.generate_canonical_script(cand, "Anthropic ships Claude Code 3. Claude Code 3 runs agents "
                                                      "in the terminal for solo developers.", "reel")
    writer = next(p for purpose, p in prompts if str(purpose).startswith("scriptwriter"))
    gen = next(p for purpose, p in prompts if purpose == "hook_generate")
    assert "AUDIENCE QUESTION" in writer and "Is Claude Code worth it" in writer
    assert "audience_question:" in gen
    assert script["audience_question"]["source"] == "Hacker News"
    assert script["hook_pattern"] == "audience_question" and script["core_hook"].startswith("Is Claude Code")
