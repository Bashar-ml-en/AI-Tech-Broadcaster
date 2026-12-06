"""Lessons engine: blocks become rules, duplicates reinforce, approval gates, bad lessons retire."""

import json

import pytest

from src import lessons, llm_client, runlog

BLOCK = [{"name": "attribution", "passed": False, "detail": "instagram: 'Source: DeepSeek' but the source is Mistral AI"},
         {"name": "duplicate_guard", "passed": False, "detail": "dupe"}]


def _drafter(text):
    return lambda check, detail, headline: text


def test_block_becomes_a_proposed_lesson_and_needs_approval(monkeypatch):
    sent = []
    monkeypatch.setattr("src.ops.alert", lambda t, **kw: sent.append(t) or {"sent": True})
    ids = lessons.learn_from_block(10719, BLOCK, "Mistral Vibe",
                                   drafter=_drafter("Credit only the lab named on the source page, never a similar lab."))
    assert len(ids) == 1  # duplicate_guard is not a writing mistake
    assert lessons.listing()[0]["status"] == "proposed" and "/approve" in sent[0]
    assert lessons.active_for_prompt() == []  # not used until approved
    assert lessons.telegram_command(f"/approve {ids[0]}") == f"Lesson #{ids[0]} is now active."
    assert "Credit only the lab" in lessons.prompt_block()


def test_similar_lesson_reinforces_instead_of_duplicating(monkeypatch):
    monkeypatch.setenv("LESSONS_AUTO_APPROVE", "true")
    a = lessons.learn_from_block(1, BLOCK, drafter=_drafter("Credit only the lab named on the source page."))
    b = lessons.learn_from_block(2, BLOCK, drafter=_drafter("Credit only the lab that is named on the source page."))
    assert a == b and lessons.listing()[0]["seen"] == 2


def test_lesson_that_keeps_failing_retires_itself(monkeypatch):
    monkeypatch.setenv("LESSONS_AUTO_APPROVE", "true")
    [lid] = lessons.learn_from_block(1, BLOCK, drafter=_drafter("Always state the exact source lab name in the caption."))
    for post in range(100, 105):
        with runlog.run_context("cycle"):
            assert "exact source lab" in lessons.prompt_block()
            lessons.record_use(post, lessons.take_pending())
        lessons.score_post(post, BLOCK)  # the same check failed again: harmful
    row = lessons.listing(("retired",))[0]
    assert row["id"] == lid and row["harmful"] == 5 and row["helpful"] == 0


def test_helpful_lesson_stays_active(monkeypatch):
    monkeypatch.setenv("LESSONS_AUTO_APPROVE", "true")
    [lid] = lessons.learn_from_block(1, BLOCK, drafter=_drafter("Use the lab name exactly as the source writes it."))
    for post in range(200, 206):
        lessons.record_use(post, [lid])
        lessons.score_post(post, [{"name": "attribution", "passed": True}])
    assert lessons.listing(("active",))[0]["helpful"] == 6


def test_telegram_commands():
    assert lessons.telegram_command("/lessons").startswith("No lessons yet")
    assert lessons.telegram_command("/approve") == "Usage: /approve <lesson number>"
    assert lessons.telegram_command("/reject 999") == "No lesson #999."
    assert lessons.telegram_command("/status") is None


def test_eval_calls_have_their_own_budget_and_never_eat_posting_budget(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_EVAL_CALL_LIMIT", "2")
    monkeypatch.setenv("LLM_DAILY_CALL_LIMIT", "100")
    llm_client._take_budget("eval:lesson")
    llm_client._take_budget("eval:lesson")
    with pytest.raises(llm_client.LLMQuotaExhausted):
        llm_client._take_budget("eval:lesson")
    assert llm_client.calls_today() == 0  # posting budget untouched
    for _ in range(71):
        llm_client._take_budget("scriptwriter:reel")
    monkeypatch.setenv("LLM_EVAL_CALL_LIMIT", "50")
    with pytest.raises(llm_client.LLMQuotaExhausted, match="reserved for posting"):
        llm_client._take_budget("eval:lesson")
