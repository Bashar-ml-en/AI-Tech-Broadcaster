"""Tests for the per-platform caption writer and the hook engine."""

import pytest

from src import caption_writer as cw
from src import hook_engine, llm_client
from src.grounding import numbers_in, ungrounded_numbers

URL = "https://huggingface.co/deepseek-ai/DeepSeek-V5"
FIELDS = {
    "title": "DeepSeek releases V5 with open weights",
    "hook": "DeepSeek just put V5 on Hugging Face under an MIT license.",
    "mechanism": "V5 is a mixture-of-experts model that activates a fraction of its parameters per token.",
    "implication": "Developers can download the weights today and serve them with vLLM.",
    "proof": "The model card reports 71.2% on SWE-bench Verified.",
    "question": "Would you self-host it?",
}


def test_grounding_helpers():
    assert {"71.2", "1000", "2"} <= numbers_in("71.2% and 1,000 tokens at 2x speed")
    assert ungrounded_numbers("now 85% better", ["reports 71.2%"]) == ["85"]
    assert ungrounded_numbers("71.20% on SWE-bench", ["71.2%"]) == []


def test_markdown_stripped_and_tags_enforced():
    text = "**BIG NEWS** DeepSeek shipped V5. #Reels #Shorts #AI #DeepSeek #LLM #OpenSource #ML #Extra"
    out = cw.enforce("tiktok", text, url=URL, lab="DeepSeek", fmt="reel", base_tags=["#AINews"])
    assert "**" not in out and "#Reels" not in out and "#Shorts" not in out
    assert len(cw._TAG_RE.findall(out)) <= 5
    assert "http" not in out  # TikTok: no links
    assert len(out) <= 300
    assert "AI-generated video" in out


@pytest.mark.parametrize("platform", cw.PLATFORMS)
def test_deterministic_captions_respect_platform_rules(platform):
    out = cw.deterministic_caption(platform, FIELDS, url=URL, lab="DeepSeek", fmt="post")
    rules = cw.PLATFORM_RULES[platform]
    length = cw._x_len if platform == "x" else len
    assert length(out) <= rules["max_chars"]
    assert "**" not in out
    assert len(cw._TAG_RE.findall(out)) <= rules["hashtags"][1]
    if rules["link"] == "url":
        assert URL in out
    if rules["link"] == "none":
        assert "http" not in out
    assert ungrounded_numbers(out, [*FIELDS.values(), URL]) == []


def test_x_counts_urls_as_23_chars():
    long = "word " * 60
    out = cw.enforce("x", long, url=URL, lab="DeepSeek", fmt="post", base_tags=[])
    assert cw._x_len(out) <= 280 and URL in out


def test_llm_captions_with_invented_number_fall_back(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setattr(llm_client, "generate_json", lambda *a, **k: {
        "instagram": "DeepSeek V5 is 3x faster than GPT-5!! #AI",           # invented numbers
        "threads": "DeepSeek put V5 weights on Hugging Face. Would you self-host it?",
    })
    out = cw.write_captions(FIELDS, url=URL, lab="DeepSeek", fmt="post", platforms=["instagram", "threads"])
    assert "3x" not in out["instagram"]                 # replaced by deterministic copy
    assert out["threads"].startswith("DeepSeek put V5")  # grounded LLM copy kept
    assert out["short_form"] == out["instagram"] and out["microblog"] == out["threads"]


def test_hook_problems():
    g = list(FIELDS.values())
    assert hook_engine.hook_problems("DeepSeek just put V5 weights on Hugging Face", g) == []
    assert hook_engine.hook_problems("Hi everyone, DeepSeek here with a game changer", g)
    assert any("ungrounded" in p for p in hook_engine.hook_problems("DeepSeek V5 is 90% cheaper than everything", g))
    assert hook_engine.hook_problems("Too short", g)


def test_improve_hook_picks_best_valid_variant(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("EXPERIMENT_EXPLORATION", "0")  # no data + no exploration -> top score
    calls = []

    def fake(prompt, **kw):
        calls.append(kw.get("purpose"))
        if kw.get("purpose") == "hook_generate":
            return {"hooks": [
                {"pattern": "stat", "text": "71.2% on SWE-bench Verified, and the weights are free"},
                {"pattern": "breaking", "text": "Hi everyone, DeepSeek here with huge news"},      # rejected
                {"pattern": "consequence", "text": "You can now self-host a model scoring 95% on SWE-bench"},  # ungrounded
                {"pattern": "question", "text": "What happens when a top coding model ships with open weights?"},
            ]}
        # judge sees only the valid hooks (2 generated + scriptwriter original)
        return {"scores": [{"index": 0, "overall": 8.7}, {"index": 1, "overall": 7.1}, {"index": 2, "overall": 5.0}]}

    monkeypatch.setattr(llm_client, "generate_json", fake)
    script = {"title": FIELDS["title"], "core_hook": FIELDS["hook"], "benchmark_or_proof": FIELDS["proof"]}
    out = hook_engine.improve_hook(script, "DeepSeek V5, on Hugging Face, scores 71.2% on SWE-bench Verified.", fmt="reel")
    assert out["core_hook"].startswith("71.2%")
    assert out["hook_pattern"] == "stat"
    assert calls == ["hook_generate", "hook_judge"]
    rejected = [v for v in out["hook_variants"] if v.get("problems")]
    assert len(rejected) == 2


def test_improve_hook_noop_without_llm(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    s = {"core_hook": "x"}
    assert hook_engine.improve_hook(s, "src") is s and s["core_hook"] == "x"


def test_exploration_only_among_near_equal_hooks(monkeypatch):
    from src import experiments
    monkeypatch.setattr(experiments, "choose_arm", lambda dim, arms, **k: arms[-1])  # always "explore" the last
    ranked = [({"pattern": "stat", "text": "a"}, 9.1), ({"pattern": "question", "text": "b"}, 8.4),
              ({"pattern": "scriptwriter", "text": "c"}, 7.0)]
    chosen, score, _ = hook_engine._select_variant(ranked, 6.5)
    assert score >= 8.1  # 7.0 is more than 1 point below the best, so never chosen


def test_facebook_threads_link_moves_to_first_comment():
    out = cw.write_captions(FIELDS, url=URL, lab="DeepSeek", fmt="post", platforms=["facebook", "threads", "instagram"])
    assert URL not in out["facebook"] and URL not in out["threads"]
    assert out["facebook_first_comment"] == f"Source: {URL}" == out["threads_first_comment"]
    assert "instagram_first_comment" not in out


def test_first_comment_posted_only_after_live_publish():
    import json as _json
    import httpx as _httpx
    from src.first_comment import post_first_comment

    seen = []
    client = _httpx.Client(transport=_httpx.MockTransport(lambda r: seen.append(r) or _httpx.Response(200, json={"id": "c1"})))
    rec = {"captions_json": _json.dumps({"facebook_first_comment": f"Source: {URL}"})}
    import os
    os.environ["META_PAGE_ACCESS_TOKEN"] = "tok-test"
    try:
        assert post_first_comment("facebook", {"status": "simulated", "mode": "simulated", "remote_id": "1"}, rec, client) is None
        assert seen == []
        assert post_first_comment("facebook", {"status": "published", "mode": "live", "remote_id": "123_456"}, rec, client) == "first_comment:ok"
        assert "/123_456/comments" in str(seen[0].url)
    finally:
        del os.environ["META_PAGE_ACCESS_TOKEN"]
