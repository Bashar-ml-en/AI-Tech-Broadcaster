"""The fact-check judge sees the posted caption and must quote real source text as evidence."""

import json

from src import llm_client, quality_gate

SOURCE = ("Mistral AI today released Vibe, a coding agent designed to navigate and edit large "
          "repositories. Vibe uses Mistral Large 4 for long-horizon tasks.")


def _rec():
    caption = ("Mistral released Vibe for huge codebases.\n\nIt runs on Mistral Large 4.\n\n"
               "Source: Mistral AI (mistral.ai)\nAI-generated video.\n\n#MistralAI #AI")
    return {"headline": "Mistral Vibe", "hook_narration": "Mistral released Vibe.", "body_narration": "",
            "source_url": "https://mistral.ai/news/vibe", "captions_json": json.dumps({"instagram": caption})}


def _fake(answer, seen):
    def gen(prompt, **kw):
        seen.append(prompt)
        return answer
    return gen


def test_judge_sees_caption_prose_but_not_hashtags(monkeypatch):
    seen = []
    monkeypatch.setattr(llm_client, "is_configured", lambda: True)
    monkeypatch.setattr(llm_client, "generate_json", _fake({"reality_score": 9.5, "unsupported_claims": [],
        "evidence": [{"claim": "Vibe released", "quote": "Mistral AI today released Vibe, a coding agent"}]}, seen))
    res = quality_gate.judge_resource_reality(_rec(), SOURCE)
    assert "Caption (as posted): Mistral released Vibe for huge codebases. It runs on Mistral Large 4." in seen[0]
    assert "#MistralAI" not in seen[0].split("CANDIDATE BROADCAST CLAIMS:")[1].split("SOURCE URL")[0]
    assert res["score"] == 9.5


def test_fabricated_evidence_quote_caps_the_score(monkeypatch):
    monkeypatch.setattr(llm_client, "is_configured", lambda: True)
    monkeypatch.setattr(llm_client, "generate_json", _fake({"reality_score": 9.5, "unsupported_claims": [],
        "evidence": [{"claim": "2x faster", "quote": "Vibe is twice as fast as any other coding agent"}]}, []))
    res = quality_gate.judge_resource_reality(_rec(), SOURCE)
    assert res["score"] == 7.0 and "quoted evidence not found" in res["details"][0]


def test_quote_matching_ignores_punctuation_and_case():
    assert quality_gate._quote_in_source("vibe uses Mistral Large 4, for long-horizon tasks", SOURCE)
    assert not quality_gate._quote_in_source("Vibe", SOURCE)


def test_elided_quote_is_checked_piece_by_piece():
    # Live false block (post 10720): the judge joined two table cells with "..." and a true post
    # was capped at 7. Each piece must be in the source; an invented piece still fails.
    table = "Params 1.46B (59.7% fewer) | Latency 7.1 s (2.4× faster) on a Raspberry Pi 5"
    assert quality_gate._quote_in_source("1.46B (59.7% fewer)... 7.1 s (2.4× faster)", table)
    assert quality_gate._quote_in_source("Params 1.46B … on a Raspberry Pi 5", table)
    assert not quality_gate._quote_in_source("1.46B (59.7% fewer)... 9.9 s (5× faster)", table)
    assert not quality_gate._quote_in_source("Params 1.46B ... runs on any phone without a GPU", table)
