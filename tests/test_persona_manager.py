"""Policy tests: the persona layer is lab themes only, never real people."""

from src.persona_manager import (
    PERSONA_REGISTRY,
    detect_persona,
    get_circular_avatar,
    get_persona_by_id,
    get_persona_portrait,
    get_persona_stage_background,
)

REAL_PEOPLE = [
    "pichai", "hassabis", "altman", "huang", "amodei", "zuckerberg", "wenfeng", "musk", "nadella",
]


def test_lab_routing():
    cases = [
        ("OpenAI Unveils GPT-7 Frontier Model", "https://openai.com/blog", "openai"),
        ("NVIDIA Blackwell Ultra AI Clusters Ship", "https://nvidianews.nvidia.com", "nvidia"),
        ("Meta Releases Llama 5 Open Weights", "https://ai.meta.com", "meta"),
        ("xAI Grok 5 Reasoning Engine", "https://x.ai/news", "xai"),
        ("Anthropic Claude Opus 6 Multi-Agent Reasoning", "https://anthropic.com/news", "anthropic"),
        ("Microsoft Copilot Studio Azure Integration", "https://blogs.microsoft.com", "microsoft"),
        ("DeepSeek V5 Open Weights", "https://deepseek.com", "deepseek"),
        ("Google DeepMind AlphaProof Solves Geometry", "https://deepmind.google", "deepmind"),
        ("Gemini 4 launches in Google AI Studio", "https://blog.google", "google"),
        ("A new study on reasoning", "", "default"),
    ]
    for headline, url, expected in cases:
        assert detect_persona(headline, url)["id"] == expected, headline


def test_no_real_person_anywhere():
    blob = repr(PERSONA_REGISTRY).lower()
    for name in REAL_PEOPLE:
        assert name not in blob, f"real person reference '{name}' found in persona registry"
    for theme in PERSONA_REGISTRY.values():
        p = detect_persona(theme["lab"])
        assert p["is_real_person"] is False
        assert p["portrait_file"] is None and p["avatar_file"] is None
        assert p["intro_greeting"] == "" and p["quote"] == ""
        assert p["name"] == "Era of AI Desk"


def test_legacy_ids_resolve_to_lab_themes():
    for legacy, theme in [("sam_altman", "openai"), ("jensen_huang", "nvidia"), ("sundar_pichai", "google"),
                          ("default_titan", "default"), ("unknown", "default")]:
        p = get_persona_by_id(legacy)
        assert p["id"] == theme and p["is_real_person"] is False


def test_images_are_brand_marks_and_stages():
    p = detect_persona("OpenAI news")
    assert get_persona_portrait(p, (100, 120)).size == (100, 120)
    av = get_circular_avatar(p.get("avatar_file"), size=40)
    assert av is not None and av.size == (40, 40)
    assert get_persona_stage_background(p, (544, 960)).size == (544, 960)


def test_shared_open_weights_theme_credits_the_real_lab():
    """Regression: a Mistral story was captioned 'Source: DeepSeek' (#DeepSeek) on 2026-12-06."""
    cases = [
        ("Mistral Vibe: The coding agent for chonky codebases", "https://mistral.ai/news/vibe", "Mistral AI"),
        ("Qwen 4 tops the coding leaderboard", "", "Qwen"),
        ("Kimi K3 ships a 2M context window", "", "Moonshot AI"),
        ("GLM-5 released with open weights", "", "Zhipu AI"),
        ("MiniMax M3 agent model", "", "MiniMax"),
        ("A new open weights reasoning model", "", "AI Labs"),
        ("DeepSeek V5 Open Weights", "https://deepseek.com", "DeepSeek"),
    ]
    for headline, url, lab in cases:
        p = detect_persona(headline, url)
        assert p["id"] == "deepseek", headline  # same visual theme
        assert p["lab"] == lab and p["company"] == lab, (headline, p["lab"])


def test_caption_source_line_uses_the_real_lab():
    from src.caption_writer import deterministic_caption
    lab = detect_persona("Mistral Vibe: The coding agent for chonky codebases", "https://mistral.ai/news/vibe")["lab"]
    f = {"title": "Mistral Vibe", "hook": "Mistral released Vibe.", "mechanism": "It edits large repos.",
         "implication": "Agents for big codebases.", "proof": "", "question": "", "send_line": ""}
    cap = deterministic_caption("instagram", f, url="https://mistral.ai/news/vibe", lab=lab, fmt="reel")
    assert "DeepSeek" not in cap
    assert "Mistral AI (mistral.ai)" in cap
