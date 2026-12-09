"""2026-12-08: a vLLM release "with Blackwell support" was captioned "NVIDIA vLLM v0.35.0" (reel 10721)
and the Story brief recapping it was blocked by the fact judge for the same false credit (10722)."""

from src import source_engine
from src.persona_manager import detect_persona

VLLM = "https://github.com/vllm-project/vllm/releases/tag/v0.35.0"


def test_github_release_publisher_is_the_tracked_project():
    assert source_engine.publisher_for_url(VLLM) == "vLLM"
    assert source_engine.publisher_for_url("https://github.com/anthropics/claude-code/releases/tag/v3") == "Anthropic"
    assert source_engine.publisher_for_url("https://github.com/someone/random") is None


def test_hardware_word_never_credits_nvidia():
    p = detect_persona("vLLM v0.35.0: Blackwell Support and Massive Speedups", VLLM)
    assert p["lab"] == "vLLM"
    p2 = detect_persona("Blackwell FP8 kernels land in a new serving stack", "https://news.ycombinator.com/item?id=1")
    assert p2["lab"] != "NVIDIA"


def test_company_name_still_credits_the_company():
    assert detect_persona("NVIDIA releases Nemotron 5", "")["lab"] == "NVIDIA"
    assert detect_persona("Mistral ships Vibe", "https://mistral.ai/news/vibe")["lab"] == "Mistral AI"
