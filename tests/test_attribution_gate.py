"""Attribution: the lab a post credits must match the lab that owns the source domain."""

import json

from src.persona_manager import detect_persona, lab_for_url
from src.quality_gate import check_attribution

# The caption that went out on 2026-12-06 for a mistral.ai story (post 10719), before the fix.
MISTRAL_AS_DEEPSEEK = (
    "Mistral AI released Vibe, a coding agent designed to navigate and edit complex repositories.\n\n"
    "Send this to a developer managing large-scale repositories.\n\n"
    "Source: DeepSeek (mistral.ai)\nAI-generated video.\n\n"
    "#DeepSeek #AITools #Developers #OpenSource #Programming"
)


def _rec(url, caption):
    return {"source_url": url, "captions_json": json.dumps({"instagram": caption})}


def test_blocks_the_mistral_story_credited_to_deepseek():
    res = check_attribution(_rec("https://mistral.ai/news/vibe", MISTRAL_AS_DEEPSEEK))
    assert res["passed"] is False
    assert "Source: DeepSeek" in res["detail"] and "#DeepSeek" in res["detail"] and "Mistral AI" in res["detail"]


def test_passes_when_the_right_lab_is_credited():
    fixed = MISTRAL_AS_DEEPSEEK.replace("#DeepSeek", "#MistralAI").replace("DeepSeek", "Mistral AI")
    assert check_attribution(_rec("https://mistral.ai/news/vibe", fixed))["passed"] is True


def test_news_sites_are_not_forced_to_one_lab():
    cap = "OpenAI ships a thing.\nSource: OpenAI (techcrunch.com)\n#OpenAI #AI"
    assert check_attribution(_rec("https://techcrunch.com/2026/12/06/x", cap))["passed"] is True


def test_other_labs_may_be_mentioned_in_the_body():
    cap = "Anthropic compares Claude with GPT and Gemini.\nSource: Anthropic (anthropic.com)\n#Anthropic #OpenAI"
    assert check_attribution(_rec("https://www.anthropic.com/news/x", cap))["passed"] is True


def test_source_domain_decides_the_persona_title_and_lab():
    p = detect_persona("Mistral Vibe: The coding agent for chonky codebases", "https://mistral.ai/news/vibe")
    assert p["lab"] == "Mistral AI" and p["title"].endswith("Mistral AI") and "DeepSeek" not in p["title"]
    # A domain beats a misleading keyword: an OpenAI post that mentions Gemini is still OpenAI.
    assert detect_persona("Codex now runs Gemini-style long context", "https://openai.com/index/x")["lab"] == "OpenAI"
    assert lab_for_url("https://blogs.nvidia.com/blog/x")["lab"] == "NVIDIA"
    assert lab_for_url("https://techcrunch.com/x") is None


def test_generic_words_no_longer_name_a_lab():
    for headline in ("New GPU kernels speed up training", "Workspace tools for agents",
                     "Windows of opportunity for open models", "The operator pattern in agents"):
        assert detect_persona(headline, "https://techcrunch.com/x")["lab"] == "AI Labs", headline


def test_version_numbers_still_match_keywords():
    assert detect_persona("Qwen3 tops the leaderboard")["lab"] == "Qwen"
    assert detect_persona("Metal shader compiler")["lab"] == "AI Labs"
