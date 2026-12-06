"""Instagram account enhancements: pillars, pillar hashtags, alt text, Start-here and highlight assets."""

import json
import math
import re
from pathlib import Path

import pytest
from PIL import Image

from src import alt_text, caption_writer, pillars
from src.grounding import ungrounded_numbers

ROOT = Path(__file__).resolve().parent.parent
SPAM_TAGS = {"#fyp", "#foryou", "#foryoupage", "#viral", "#explorepage", "#explore", "#instagood",
             "#follow", "#followme", "#follow4follow", "#followforfollow", "#like4like", "#likeforlike",
             "#l4l", "#f4f", "#trending", "#photooftheday", "#instadaily"}


@pytest.fixture(autouse=True)
def _no_llm(monkeypatch):
    monkeypatch.setattr(caption_writer.llm_client, "is_configured", lambda: False)


# ------------------------------------------------------------------ config + classifier
def test_editorial_config_has_three_pillars_with_purpose_and_8_to_12_clean_tags():
    cfg = json.loads((ROOT / "config" / "editorial.json").read_text())
    ps = cfg["pillars"]
    assert [p["name"] for p in ps.values()] == ["Launches", "How it works", "Tools you can use"]
    banned = caption_writer.BANNED_TAGS["instagram"] | SPAM_TAGS
    for key, p in ps.items():
        assert p["purpose"].strip() and "\n" not in p["purpose"], key
        tags = p["hashtags"]
        assert 8 <= len(tags) <= 12, (key, len(tags))
        assert len({t.lower() for t in tags}) == len(tags), key
        assert all(pillars.TAG_RE.match(t) for t in tags), key
        assert not {t.lower() for t in tags} & banned, key
        assert p["keywords"], key


@pytest.mark.parametrize("title,summary,expected", [
    ("OpenAI releases GPT-5.5, now available in the API", "", "launches"),
    ("Google DeepMind introduces a new model for video", "Rolling out in preview today.", "launches"),
    ("How speculative decoding works", "The method behind faster inference, explained.", "how_it_works"),
    ("Inside the architecture of a mixture-of-experts model", "A research paper on training.", "how_it_works"),
    ("A new open-source SDK for building agents", "Install the CLI from GitHub.", "tools"),
    ("Hugging Face library adds an integration for developers", "", "tools"),
])
def test_classifier_picks_the_expected_pillar(title, summary, expected):
    assert pillars.classify(title, summary) == expected
    assert pillars.classify(title, summary) == pillars.classify(title, summary)  # deterministic


def test_classifier_defaults_and_word_boundaries():
    assert pillars.classify("", "") == "launches"
    assert pillars.classify("Quarterly earnings call", "") == "launches"  # no keyword → default pillar
    # "tools" must not match inside "toolset"-like words, nor "api" inside "rapid"
    assert pillars.scores("Rapid toolsets", "")["tools"] == 0
    # title matches count twice
    assert pillars.scores("research", "")["how_it_works"] == 2
    assert pillars.scores("", "research")["how_it_works"] == 1


def test_pick_hashtags_leads_with_lab_and_stays_in_pillar_set():
    tags = pillars.pick_hashtags("tools", "Some title", 5, lead=["#OpenAI"])
    assert tags[0] == "#OpenAI" and len(tags) == 5
    assert set(tags[1:]) <= set(pillars.hashtags("tools"))
    assert pillars.pick_hashtags("tools", "Some title", 5, lead=["#OpenAI"]) == tags


# ------------------------------------------------------------------ captions
FIELDS = {
    "title": "OpenAI releases a new open-source SDK for building agents",
    "hook": "OpenAI shipped an agents SDK you can install today.",
    "mechanism": "It wraps tool calls, handoffs and tracing in one Python package.",
    "implication": "Developers can prototype multi-step agents with less glue code.",
    "proof": "No benchmark numbers were published.",
    "question": "Would you switch your agent stack?",
    "send_line": "Send this to the person maintaining your agent glue code.",
}
URL = "https://openai.com/index/new-tools-for-building-agents/"


def _tags(text):
    return re.findall(r"(?<!\w)#[A-Za-z][A-Za-z0-9_]{1,40}", text)


def test_instagram_caption_uses_pillar_hashtags_within_limits():
    caps = caption_writer.write_captions(dict(FIELDS), url=URL, lab="OpenAI", fmt="post")
    ig = caps["instagram"]
    lo, hi = caption_writer.PLATFORM_RULES["instagram"]["hashtags"]
    tags = _tags(ig)
    assert lo <= len(tags) <= hi
    pillar = caption_writer.post_pillar(FIELDS)
    assert pillar == "tools"
    assert set(tags) <= set(pillars.hashtags(pillar)) | {"#OpenAI"}
    assert "Source: OpenAI (openai.com)" in ig  # domain credit kept as before
    assert len(ig) <= 2200


def test_instagram_pillar_tags_win_over_llm_tags(monkeypatch):
    monkeypatch.setattr(caption_writer.llm_client, "is_configured", lambda: True)
    monkeypatch.setattr(caption_writer, "_llm_captions",
                        lambda f, **kw: {"instagram": "OpenAI shipped an agents SDK. #Random #Stuff #More #Tags #Here"})
    ig = caption_writer.write_captions(dict(FIELDS), url=URL, lab="OpenAI", fmt="post",
                                       platforms=["instagram"])["instagram"]
    assert set(_tags(ig)) <= set(pillars.hashtags("tools")) | {"#OpenAI"}


def test_instagram_caption_stays_under_2200_chars_with_a_huge_body():
    fields = dict(FIELDS, mechanism="word " * 1500)
    ig = caption_writer.write_captions(fields, url=URL, lab="OpenAI", fmt="reel")["instagram"]
    assert len(ig) <= 2200
    assert "AI-generated video." in ig and _tags(ig)


def test_other_platforms_keep_their_old_tags():
    caps = caption_writer.write_captions(dict(FIELDS), url=URL, lab="OpenAI", fmt="post")
    base = caption_writer._base_tags("OpenAI", "post")
    for p in ("facebook", "tiktok", "threads", "x", "telegram", "youtube"):
        assert caption_writer.platform_tags(p, FIELDS, lab="OpenAI", fmt="post") == base, p
        assert set(_tags(caps[p])) <= set(base), p


# ------------------------------------------------------------------ alt text
DIRECTIVE = {
    "title": "Anthropic releases Claude with a 1M token context window",
    "hook_narration": "Claude now reads 1M tokens in one request.",
    "technical_mechanism": "The model keeps 1M tokens of context and scores 71.2% on SWE-bench Verified.",
    "engineering_implication": "Whole repositories fit in a single prompt for code review.",
    "proof_text": "71.2% on SWE-bench Verified and 2x faster than the previous model.",
    "body_narration": "It is available in the API today. Pricing is unchanged for prompts under 200K tokens.",
    "send_line": "Send this to whoever owns your code review bot.",
    "source_url": "https://www.anthropic.com/news/claude",
    "deck_type": "explainer",
}


def test_alt_text_has_no_numbers_absent_from_its_slide():
    from src.carousel_generator import BRAND_HANDLE, CTA_NOTE, plan_carousel
    slides = plan_carousel(dict(DIRECTIVE))["slides"]
    alts = alt_text.alt_texts(slides, handle=BRAND_HANDLE, note=CTA_NOTE)
    assert len(alts) == len(slides)
    assert any(s["kind"] == "stat" for s in slides)
    for s, a in zip(slides, alts):
        assert a and len(a) <= alt_text.ALT_TEXT_MAX_CHARS
        assert ungrounded_numbers(a, [alt_text.slide_text(s, BRAND_HANDLE, CTA_NOTE)]) == [], (s, a)


def test_generate_carousel_deck_puts_alt_texts_on_the_directive():
    from src.carousel_generator import generate_carousel_deck
    d = dict(DIRECTIVE, layout_family="editorial")
    paths = generate_carousel_deck(d, "test_alt_deck")
    assert len(d["alt_texts"]) == len(paths) >= 3


def test_start_here_alt_texts_are_grounded_and_number_free():
    from src import ig_assets
    slides = ig_assets.start_here_plan()
    alts = ig_assets.start_here_alt_texts(slides)
    assert len(slides) == len(alts) == 5
    for s, a in zip(slides, alts):
        assert ungrounded_numbers(a, [alt_text.slide_text(s, ig_assets.IG_HANDLE, ig_assets.CTA_NOTE)]) == []
    # slide copy itself carries no numbers (nothing to invent); the handle is the only digit run
    copy = " ".join(str(v) for s in ig_assets.START_HERE_SLIDES for k, v in s.items() if k != "variant")
    assert not re.search(r"\d", copy)


# ------------------------------------------------------------------ rendered assets
def test_start_here_carousel_renders_five_portrait_slides(tmp_path):
    from src import ig_assets
    out = ig_assets.build_start_here(tmp_path)
    assert len(out["slides"]) == 5
    for p in out["slides"]:
        assert Image.open(p).size == (1080, 1350)
    manifest = json.loads(Path(out["manifest"]).read_text())
    assert manifest["account"] == "@eraof_ai20" and len(manifest["alt_texts"]) == 5


@pytest.mark.parametrize("key", ["launches", "explainers", "tools"])
def test_highlight_icon_sits_inside_the_centre_safe_circle(key):
    from src import ig_assets
    W, H = ig_assets.COVER_SIZE
    mask = ig_assets.ICONS[key](W, W / 2, H / 2, 215, None)
    assert mask.size == (W, H)
    x0, y0, x1, y1 = mask.getbbox()
    for x, y in ((x0, y0), (x1, y0), (x0, y1), (x1, y1)):
        assert math.hypot(x - W / 2, y - H / 2) <= ig_assets.SAFE_RADIUS + 1, (key, (x, y))
    img = ig_assets.highlight_cover(key, k=1)
    assert img.size == (1080, 1920)
