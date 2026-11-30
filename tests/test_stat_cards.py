"""Stat cards: grounded metric extraction and 'every drawn number is in proof_text'."""

import re
import threading

from PIL import Image, ImageDraw

from src.carousel_generator import generate_carousel_deck, generate_story_slides, get_font
from src.stat_cards import draw_stat_card, extract_metrics

PROOF = "The model card reports 71.2% on SWE-bench Verified and 48.5% on Terminal-Bench."
_NUM = re.compile(r"\d+(?:[.,]\d+)*")


def test_extracts_value_and_label_verbatim():
    ms = extract_metrics(PROOF)
    assert [(m.value, m.label) for m in ms] == [("71.2%", "SWE-bench Verified"), ("48.5%", "Terminal-Bench")]
    for m in ms:
        assert m.value in PROOF and m.label in PROOF


def test_ignores_years_versions_and_bare_numbers():
    assert extract_metrics("GPT-5 and Llama 3.5 shipped in 2025 on March 3.") == []
    assert extract_metrics("No benchmark numbers were published in the announcement.") == []
    ms = extract_metrics("GPT-5 is 2x faster than before.")
    assert [m.value for m in ms] == ["2x"] and ms[0].label == "faster than before"
    hedged = extract_metrics("Up to 10x more tool calls per task.")
    assert hedged[0].value == "Up to 10x"


def _spy(monkeypatch):
    captured = []
    orig = ImageDraw.ImageDraw.text
    tid = threading.get_ident()

    def spy(self, xy, text, *a, **k):
        if threading.get_ident() == tid:
            captured.append(str(text))
        return orig(self, xy, text, *a, **k)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", spy)
    return captured


def _assert_numbers_grounded(texts, proof):
    for t in texts:
        for num in _NUM.findall(t):
            assert num in proof, f"drawn number {num!r} (in {t!r}) is not in proof_text"


def test_draw_stat_card_only_draws_numbers_from_proof(monkeypatch):
    captured = _spy(monkeypatch)
    for proof in (PROOF, "Inference is 3.5x cheaper.", "It runs 2x faster, uses 40% less memory and 120 ms latency."):
        captured.clear()
        img = Image.new("RGB", (900, 600))
        ok = draw_stat_card(ImageDraw.Draw(img), (40, 40, 860, 560), extract_metrics(proof),
                            font_fn=lambda s, b: get_font(s, bold=b), value_rgb=(255, 255, 255),
                            label_rgb=(200, 200, 200), track_rgb=(40, 40, 40), bar_rgb=(0, 200, 255))
        assert ok and captured
        _assert_numbers_grounded(captured, proof)
    assert draw_stat_card(ImageDraw.Draw(Image.new("RGB", (10, 10))), (0, 0, 10, 10), [],
                          font_fn=lambda s, b: get_font(s), value_rgb=(0, 0, 0), label_rgb=(0, 0, 0),
                          track_rgb=(0, 0, 0), bar_rgb=(0, 0, 0)) is False


def _directive():
    return {
        "title": "Claude Opus 5.5 lifts agentic coding scores",
        "hook_narration": "Anthropic released a new model focused on long-running coding agents.",
        "body_narration": "The model plans multi-file edits and runs tests. It is available in the API today.",
        "technical_mechanism": "The model plans multi-file edits, runs tests in a sandbox and retries failed steps.",
        "engineering_implication": "Teams can hand longer refactors to an agent.",
        "proof_text": PROOF,
        "call_to_action": "Would you let an agent ship a refactor? [A] Yes [B] Not yet",
        "style": "keynote",
    }


def test_carousel_numbers_slide_and_story_numbers_are_grounded(monkeypatch, tmp_path):
    monkeypatch.setattr("src.carousel_generator.STAGING_DIR", tmp_path)
    captured = _spy(monkeypatch)

    slides = generate_carousel_deck(_directive(), output_prefix="nums")
    assert 4 <= len(slides) <= 7
    # Slide 4 is drawn 4th; isolate its texts by re-rendering only through the deck spy.
    joined = "\n".join(captured)
    assert "71.2%" in joined and "48.5%" in joined and "SWE-bench Verified" in joined
    ui_counters = re.compile(r"^\d{2}/\d{2}$")  # "03/08" slide numbering
    deck_texts = [t for t in captured if not ui_counters.match(t)]
    # Every number drawn on the deck (apart from page counters) comes from the brief.
    brief_text = " ".join(str(v) for v in _directive().values())
    for t in deck_texts:
        for num in _NUM.findall(t):
            assert num in brief_text, f"deck drew {num!r} ({t!r}) not present in the brief"

    captured.clear()
    story = generate_story_slides(_directive(), output_prefix="nums_story")
    assert len(story) == 3
    story_counters = re.compile(r"^STORY \d/3$")
    for t in captured:
        if story_counters.match(t):
            continue
        for num in _NUM.findall(t):
            assert num in brief_text, f"story drew {num!r} ({t!r}) not present in the brief"
    assert any("71.2%" == t for t in captured)
