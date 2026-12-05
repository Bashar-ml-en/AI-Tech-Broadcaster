"""Scripts may not say more than the source, or name companies the source doesn't."""
import pytest

from src import grounding, hook_engine, pipeline
from src.source_engine import publisher_for_url

SOURCE = ("Ironwood batch-split scheduling reduces TensorCore idle time during pre-training. "
          "Throughput still decreases as batch size drops, but less than before.")


@pytest.mark.parametrize("text,term", [
    ("It eliminates idle time.", "eliminat"),
    ("Scale without the traditional drop-off.", "without the"),
    ("Google proved MoE scaling works.", "prove"),
    ("This is the final fix for MoE.", "final fix"),
])
def test_overstated_terms_flagged(text, term):
    assert term in grounding.overstated_terms(text, SOURCE)


def test_wording_the_source_uses_is_fine():
    assert grounding.overstated_terms("It reduces idle time.", SOURCE) == []
    assert grounding.overstated_terms("It eliminates stalls.", "The scheduler eliminates stalls.") == []


def test_added_company_names_flagged_unless_publisher_or_source():
    assert grounding.unsupported_orgs("Alibaba drops Qwen4", "Qwen4 model card") == ["Alibaba"]
    assert grounding.unsupported_orgs("Alibaba drops Qwen4", "Qwen4 model card\nQwen (Alibaba)") == []
    assert grounding.unsupported_orgs("Google scales Ironwood", "Google Cloud engineers") == []
    # "Meta" inside another word is not the company
    assert grounding.unsupported_orgs("metadata parsing", "x") == []


def test_publisher_lookup():
    assert publisher_for_url("https://huggingface.co/Qwen/Qwen4-35B-A3B") == "Qwen (Alibaba)"
    assert publisher_for_url("https://huggingface.co/random-user/model") is None
    assert publisher_for_url("https://openai.com/index/x") == "OpenAI"


def test_hook_problems_catch_overstatement_and_added_names():
    probs = hook_engine.hook_problems("Alibaba just eliminated idle time on Ironwood chips", [SOURCE])
    assert any("states more" in p for p in probs) and any("Alibaba" in p for p in probs)
    assert hook_engine.hook_problems("Ironwood scheduling reduces TensorCore idle time in pre-training", [SOURCE]) == []


KEYS = ("title", "core_hook", "technical_mechanism", "engineering_implication",
        "benchmark_or_proof", "forward_question")


def _script(**kw):
    base = {k: "Ironwood scheduling reduces idle time" for k in KEYS}
    base.update(kw)
    return base


def test_clean_draft_needs_no_rewrite(monkeypatch):
    monkeypatch.setattr(pipeline.llm_client, "generate_json", lambda *a, **k: pytest.fail("no rewrite expected"))
    s = _script()
    assert pipeline._revise_for_fidelity(s, "P", SOURCE, "Google", KEYS, "reel") is s


def test_overstated_draft_gets_one_rewrite(monkeypatch):
    calls = []

    def fake(prompt, **kw):
        calls.append((prompt, kw["purpose"]))
        return _script()

    monkeypatch.setattr(pipeline.llm_client, "generate_json", fake)
    out = pipeline._revise_for_fidelity(_script(core_hook="It eliminates idle time"), "P", SOURCE, "", KEYS, "reel")
    assert out["core_hook"] == "Ironwood scheduling reduces idle time"
    assert len(calls) == 1 and calls[0][1] == "scriptwriter_revise:reel" and "eliminat" in calls[0][0]


def test_rewrite_that_is_no_better_keeps_draft(monkeypatch):
    bad = _script(core_hook="It eliminates idle time")
    monkeypatch.setattr(pipeline.llm_client, "generate_json", lambda *a, **k: dict(bad))
    assert pipeline._revise_for_fidelity(bad, "P", SOURCE, "", KEYS, "reel") is bad


def test_rewrite_failure_keeps_draft(monkeypatch):
    def boom(*a, **k):
        raise pipeline.llm_client.LLMError("x")

    monkeypatch.setattr(pipeline.llm_client, "generate_json", boom)
    bad = _script(title="Alibaba drops it")
    assert pipeline._revise_for_fidelity(bad, "P", SOURCE, "", KEYS, "reel") is bad


def test_prompt_rules_present():
    rules = pipeline.NEWSROOM_INTEGRITY_RULES
    assert "PUBLISHER" in rules and "certainty" in rules and "training vs serving" in rules
