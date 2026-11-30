"""
Renderer format spec (reports/AI news social format playbook.md):
4:5 carousels with all text inside the 3:4 grid crop, variable deck length,
standalone slide 2, "03/08" numbering, three layout families, one CTA,
the daily Story brief, and reel hook / safe-zone / loop rules.
"""

import re
import subprocess
import threading
from pathlib import Path

import imageio_ffmpeg
import numpy as np
import pytest
from PIL import Image, ImageDraw

import src.carousel_generator as cg
from src.carousel_generator import (
    BRIEF_SAFE_X0, BRIEF_SAFE_X1, BRIEF_SAFE_Y0, BRIEF_SAFE_Y1,
    CTA_VARIANTS, GRID_SAFE_X0, GRID_SAFE_X1, LAYOUT_FAMILIES,
    generate_carousel_deck, generate_daily_story_brief, plan_carousel, story_summary,
)

PROOF = "The model card reports 71.2% on SWE-bench Verified and 48.5% on Terminal-Bench."
HOOK = "Anthropic's new model now fixes most real GitHub issues in the SWE-bench Verified test set."
SEND = "If you maintain a big codebase, an agent can now take the boring refactors off your plate."
KEY_POINTS = [
    "The model plans multi-file edits, runs the test suite in a sandbox and retries failed steps before it hands back a patch.",
    "It keeps a scratchpad of what it already tried, so long tasks do not lose context halfway through a refactor.",
    "Tool calls are batched, so the agent can read many files in one step instead of separate round trips.",
    "It is available in the API and in Claude Code today, at the same price as the previous Opus model.",
    "Teams can hand longer refactors and migration chores to an agent and review a finished pull request.",
    "Google DeepMind opened its video model to developers through the Gemini API with per-second pricing.",
    "OpenAI added scheduled tasks to its agents platform, so an agent can wake up and file a ticket.",
    "Mistral published a coding model under Apache 2.0 that fits on a single workstation GPU.",
    "Hugging Face launched a hosted evaluation service that reruns public leaderboards on your checkpoints.",
]
_COUNTER = re.compile(r"^\d{2}/\d{2}$")


def _directive(**kw):
    d = {
        "title": "Claude Opus 5.5 lifts agentic coding scores",
        "hook_narration": HOOK,
        "send_line": SEND,
        "technical_mechanism": KEY_POINTS[0],
        "engineering_implication": KEY_POINTS[4],
        "body_narration": "The model plans multi-file edits and runs tests. It is available in the API today.",
        "proof_text": PROOF,
        "call_to_action": "Would you let an agent ship a refactor? [A] Yes [B] Not yet",
        "source_url": "https://www.anthropic.com/news/claude-opus-5-5",
        "style": "keynote",
    }
    d.update(kw)
    return d


class _Spy:
    """Records (slide_or_frame_index, bbox, text) for every ImageDraw.text call on this thread."""

    def __init__(self, monkeypatch):
        self.calls = []
        self.current = 0
        orig = ImageDraw.ImageDraw.text
        tid = threading.get_ident()
        spy = self

        def text(self_d, xy, txt, *a, **k):
            if threading.get_ident() == tid:
                try:
                    bb = self_d.textbbox(xy, str(txt), font=k.get("font"))
                except Exception:
                    bb = (xy[0], xy[1], xy[0], xy[1])
                spy.calls.append((spy.current, bb, str(txt)))
            return orig(self_d, xy, txt, *a, **k)

        monkeypatch.setattr(ImageDraw.ImageDraw, "text", text)

    def texts(self, idx=None):
        return [t for i, _, t in self.calls if idx is None or i == idx]


def _deck_with_slide_index(monkeypatch, tmp_path, directive, prefix="deck"):
    """Render a deck while tagging every text call with the slide number it lands on."""
    monkeypatch.setattr(cg, "STAGING_DIR", tmp_path)
    spy = _Spy(monkeypatch)
    spy.current = 1
    orig_save = cg._DeckRenderer._save

    def save(self, img, n):
        orig_save(self, img, n)
        spy.current = n + 1

    monkeypatch.setattr(cg._DeckRenderer, "_save", save)
    slides = generate_carousel_deck(directive, output_prefix=prefix)
    return slides, spy


# ---------------------------------------------------------------------------
# Carousel
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("family", LAYOUT_FAMILIES)
@pytest.mark.parametrize("deck_type", ["breaking", "explainer", "roundup"])
def test_deck_is_4x5_and_all_text_inside_grid_crop(monkeypatch, tmp_path, family, deck_type):
    d = _directive(deck_type=deck_type, layout_family=family, key_points=KEY_POINTS)
    slides, spy = _deck_with_slide_index(monkeypatch, tmp_path, d)
    for sp in slides:
        with Image.open(sp) as im:
            assert im.size == (1080, 1350)
            assert im.mode == "RGB"
    assert spy.calls
    for idx, (x0, y0, x1, y1), txt in spy.calls:
        assert GRID_SAFE_X0 <= x0 and x1 <= GRID_SAFE_X1, f"slide {idx} text {txt!r} x {x0}..{x1} outside grid crop"
        assert 0 <= y0 and y1 <= 1350, f"slide {idx} text {txt!r} off canvas"


def test_carousel_size_env_allows_3x4(monkeypatch, tmp_path):
    monkeypatch.setenv("CAROUSEL_SIZE", "1080x1440")
    monkeypatch.setattr(cg, "STAGING_DIR", tmp_path)
    slides = generate_carousel_deck(_directive(deck_type="breaking"), output_prefix="tall")
    with Image.open(slides[0]) as im:
        assert im.size == (1080, 1440)
    monkeypatch.setenv("CAROUSEL_SIZE", "garbage")
    assert cg.carousel_size() == (1080, 1350)


def test_slide_counts_per_deck_type_and_never_padded():
    rich = _directive(key_points=KEY_POINTS)
    assert len(plan_carousel(dict(rich, deck_type="breaking"))["slides"]) == 4
    assert len(plan_carousel(dict(rich, deck_type="explainer"))["slides"]) == 8
    assert len(plan_carousel(dict(rich, deck_type="roundup"))["slides"]) == 10
    # Thin brief: fewer good slides instead of filler, minimum 3.
    thin = {"title": "Small model update ships", "hook_narration": "A lab shipped a small update today."}
    for deck_type in ("breaking", "explainer", "roundup", None):
        plan = plan_carousel(dict(thin, deck_type=deck_type))
        assert len(plan["slides"]) == 3
        assert [s["kind"] for s in plan["slides"]] == ["cover", "hook", "cta"]
    # Breaking with grounded numbers leads its single body slot with the stat slide.
    kinds = [s["kind"] for s in plan_carousel(dict(rich, deck_type="breaking"))["slides"]]
    assert kinds == ["cover", "hook", "stat", "cta"]
    # No filler copy is ever generated.
    for s in plan_carousel(dict(thin, deck_type="roundup"))["slides"]:
        assert "No benchmark numbers" not in s.get("text", "")


def test_cover_headline_and_slide2_standalone(monkeypatch, tmp_path):
    d = _directive(deck_type="explainer", layout_family="cards", key_points=KEY_POINTS)
    plan = plan_carousel(d)
    cover = plan["slides"][0]["text"]
    assert 6 <= len(cover.split()) <= 10
    slides, spy = _deck_with_slide_index(monkeypatch, tmp_path, d)
    s2 = " ".join(spy.texts(2))
    for w in ("GitHub", "SWE-bench"):
        assert w in s2, "slide 2 must restate the hook"
    assert "refactors" in s2 and "codebase" in s2, "slide 2 must carry the send line"
    # Cover headline drawn at >= 90 px.
    big = [bb for i, bb, t in spy.calls if i == 1 and t.strip() and t.split()[0] in cover]
    assert big and max(b[3] - b[1] for b in big) >= 60  # cap height of >=90 px Arial is ~65 px


def test_numbering_format_and_source_line(monkeypatch, tmp_path):
    d = _directive(deck_type="explainer", layout_family="data", key_points=KEY_POINTS)
    slides, spy = _deck_with_slide_index(monkeypatch, tmp_path, d)
    total = len(slides)
    for n in range(2, total + 1):
        assert f"{n:02d}/{total:02d}" in spy.texts(n), f"slide {n} lacks '{n:02d}/{total:02d}' numbering"
    for n in range(3, total):
        assert any(t.startswith("Source: anthropic.com") for t in spy.texts(n))
    # Cover carries no counter.
    assert not any(_COUNTER.match(t) for t in spy.texts(1))


def test_three_layout_families_render_distinctly(monkeypatch, tmp_path):
    monkeypatch.setattr(cg, "STAGING_DIR", tmp_path)
    arrays = {}
    for fam in LAYOUT_FAMILIES:
        slides = generate_carousel_deck(_directive(deck_type="explainer", layout_family=fam, key_points=KEY_POINTS),
                                        output_prefix=f"fam_{fam}")
        with Image.open(slides[2]) as im:
            arrays[fam] = np.asarray(im, dtype=np.float32)
    fams = list(arrays)
    for i in range(len(fams)):
        for j in range(i + 1, len(fams)):
            diff = float(np.abs(arrays[fams[i]] - arrays[fams[j]]).mean())
            assert diff > 12.0, f"{fams[i]} vs {fams[j]} too similar ({diff:.1f})"
    # Default family is deterministic per title.
    d = _directive()
    assert cg.resolve_layout_family(d) == cg.resolve_layout_family(dict(d))
    assert cg.resolve_layout_family(dict(d, layout_family="editorial")) == "editorial"


@pytest.mark.parametrize("variant", ["send", "save"])
def test_last_slide_has_exactly_one_cta(monkeypatch, tmp_path, variant):
    d = _directive(deck_type="breaking", layout_family="editorial", cta_variant=variant)
    slides, spy = _deck_with_slide_index(monkeypatch, tmp_path, d)
    last = " ".join(spy.texts(len(slides)))
    other = "save" if variant == "send" else "send"
    assert " ".join(CTA_VARIANTS[variant].split()[:2]) in last
    assert CTA_VARIANTS[other].split()[0] + " this" not in last
    assert "@Eraof_Ai" in last
    for banned in ("Comment", "[A]", "Follow"):
        assert banned not in last
    assert "AI-generated" in last


def test_deck_numbers_stay_grounded(monkeypatch, tmp_path):
    d = _directive(deck_type="explainer", layout_family="data", key_points=KEY_POINTS[:5])
    slides, spy = _deck_with_slide_index(monkeypatch, tmp_path, d)
    brief = " ".join(str(v) for v in d.values())
    for _, _, t in spy.calls:
        if _COUNTER.match(t):
            continue
        for num in re.findall(r"\d+(?:[.,]\d+)*", t):
            assert num in brief, f"drew {num!r} ({t!r}) not in brief"


# ---------------------------------------------------------------------------
# Daily Story brief
# ---------------------------------------------------------------------------

def _items(n):
    base = [
        {"title": "Claude Opus 5.5 lifts agentic coding scores", "lab": "Anthropic",
         "summary": "The model card reports 71.2% on SWE-bench Verified. It plans multi-file edits and retries failed steps.",
         "source_url": "https://www.anthropic.com/news/claude-opus-5-5"},
        {"title": "Gemini API opens video generation", "lab": "Google DeepMind",
         "summary": "Developers can now call the video model through the Gemini API with per-second pricing.",
         "source_url": "https://deepmind.google/discover/blog/video"},
        {"title": "Mistral ships an Apache 2.0 coding model", "lab": "Mistral AI",
         "summary": "It fits on a single workstation GPU.", "source_url": "https://mistral.ai/news/codestral"},
        {"title": "Hugging Face launches hosted evals", "lab": "Hugging Face",
         "summary": "Rerun public leaderboards on your own checkpoints.", "source_url": "https://huggingface.co/blog/evals"},
    ]
    return base[:n]


POLL = {"question": "Would you let an agent open pull requests?", "options": ["Yes, with review", "Not yet"]}
TEASER = {"title": "How Opus 5.5 runs your tests before it ships a patch"}


def test_daily_brief_frame_count_rules(monkeypatch, tmp_path):
    monkeypatch.setattr(cg, "STAGING_DIR", tmp_path)
    assert len(generate_daily_story_brief(_items(3), POLL, TEASER, "Which would you try?", "b1")) == 6
    assert len(generate_daily_story_brief(_items(4), POLL, TEASER, "Which would you try?", "b2")) == 7
    assert len(generate_daily_story_brief(_items(6), POLL, TEASER, "Which would you try?", "b3")) == 7  # max 4 stories
    assert len(generate_daily_story_brief(_items(2), None, None, "Reply below", "b4")) == 3
    with pytest.raises(ValueError):
        generate_daily_story_brief(_items(1), None, None, "Reply below", "b5")
    for p in generate_daily_story_brief(_items(3), POLL, None, "Reply", "b6"):
        with Image.open(p) as im:
            assert im.size == (1080, 1920)


def test_daily_brief_safe_zone_story_first_and_no_fake_percentages(monkeypatch, tmp_path):
    monkeypatch.setattr(cg, "STAGING_DIR", tmp_path)
    logo_calls = []
    monkeypatch.setattr(cg, "get_circular_logo", lambda *a, **k: logo_calls.append(1))
    spy = _Spy(monkeypatch)
    frame = {"n": 1}
    orig_save = Image.Image.save

    def save(self, fp, *a, **k):
        r = orig_save(self, fp, *a, **k)
        if str(fp).startswith(str(tmp_path)):
            frame["n"] += 1
            spy.current = frame["n"]
        return r

    monkeypatch.setattr(Image.Image, "save", save)
    spy.current = 1
    paths = generate_daily_story_brief(_items(3), POLL, TEASER, "Which story should we explain next?", "safe")
    assert len(paths) == 6
    for idx, (x0, y0, x1, y1), txt in spy.calls:
        assert BRIEF_SAFE_X0 <= x0 and x1 <= BRIEF_SAFE_X1, f"frame {idx} {txt!r} x {x0}..{x1}"
        assert BRIEF_SAFE_Y0 <= y0 and y1 <= BRIEF_SAFE_Y1, f"frame {idx} {txt!r} y {y0}..{y1}"
    # F1 is the strongest story itself, not a logo/intro card.
    f1 = " ".join(spy.texts(1))
    assert "Claude Opus 5.5" in f1 and "agentic" in f1
    assert not logo_calls
    # Poll frame: question + both options, no percentages.
    poll_txt = " ".join(spy.texts(4))
    assert "pull requests" in poll_txt and "Yes, with review" in poll_txt and "Not yet" in poll_txt
    assert "%" not in poll_txt
    assert "Opus 5.5 runs your tests" in " ".join(spy.texts(5))
    assert "Which story" in " ".join(spy.texts(6))


def test_daily_brief_summary_capped_at_25_words(monkeypatch, tmp_path):
    long = ("Anthropic released a model that plans edits across many files and runs the full test suite in a sandbox "
            "before proposing a patch, which keeps long refactors on track ZZZTAILWORD.")
    assert len(story_summary(long).split()) <= 25
    assert "ZZZTAILWORD" not in story_summary(long)
    monkeypatch.setattr(cg, "STAGING_DIR", tmp_path)
    spy = _Spy(monkeypatch)
    items = _items(2)
    items[0] = dict(items[0], summary=long)
    generate_daily_story_brief(items, POLL, None, "Reply", "cap")
    assert not any("ZZZTAILWORD" in t for t in spy.texts())


# ---------------------------------------------------------------------------
# Reel
# ---------------------------------------------------------------------------

def _wav(path: Path, seconds: float) -> Path:
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-f", "lavfi", "-i",
                    f"sine=frequency=330:sample_rate=44100:duration={seconds}", "-ac", "2", str(path)],
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    return path


def _frame_png(video: Path, out: Path, sseof: bool = False) -> np.ndarray:
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    args = [ff, "-y"] + (["-sseof", "-0.04"] if sseof else []) + ["-i", str(video), "-frames:v", "1", str(out)]
    subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    with Image.open(out) as im:
        return np.asarray(im.convert("RGB"), dtype=np.float32)


def test_reel_hook_at_frame_zero_safe_zones_verdict_and_loop(monkeypatch, tmp_path):
    import src.video_synthesizer as vs

    monkeypatch.setattr(vs, "STAGING_DIR", tmp_path)
    spy = _Spy(monkeypatch)
    orig_wf = vs.imageio_ffmpeg.write_frames

    class _Counting:
        def __init__(self, gen):
            self.gen = gen

        def send(self, x):
            r = self.gen.send(x)
            if x is not None:
                spy.current += 1
            return r

        def close(self):
            return self.gen.close()

    monkeypatch.setattr(vs.imageio_ffmpeg, "write_frames", lambda *a, **k: _Counting(orig_wf(*a, **k)))
    caption_boxes = []
    orig_subs = vs.draw_kinetic_subtitles

    def subs(*a, **k):
        caption_boxes.append((k["y_pos"], k.get("margin", 22)))
        return orig_subs(*a, **k)

    monkeypatch.setattr(vs, "draw_kinetic_subtitles", subs)

    d = {
        "title": "Claude Opus 5.5 lifts agentic coding scores",
        "hook_narration": "Anthropic's new model scores 71.2% on SWE-bench Verified.",
        "body_narration": "The model plans multi-file edits and runs tests in a sandbox.",
        "proof_text": PROOF,
        "send_line": SEND,
        "call_to_action": "Would you let an agent ship a refactor? [A] Yes [B] Not yet",
        "style": "news_desk",
    }
    out = vs.render_motion_video(d, _wav(tmp_path / "a.wav", 3.0), tmp_path / "reel.mp4", fps=5)
    assert Path(out).exists()

    frame0 = " ".join(spy.texts(0))
    assert "71.2%" in frame0 and "SWE-bench" in frame0, "hook must be on screen at frame 0"
    n_frames = spy.current
    assert n_frames >= 14
    late = " ".join(t for i, _, t in spy.calls if i >= int(n_frames * 0.78))
    assert "boring" in late and "refactors" in late, "send_line verdict beat missing near the end"

    for idx, (x0, y0, x1, y1), txt in spy.calls:
        assert vs.REEL_SAFE_X0 <= x0 and x1 <= vs.REEL_SAFE_X1, f"frame {idx} {txt!r} x {x0}..{x1}"
        assert vs.REEL_SAFE_Y0 <= y0 and y1 <= vs.REEL_SAFE_Y1, f"frame {idx} {txt!r} y {y0}..{y1}"
    k = 1080 / float(vs.LAYOUT_W)
    for y_pos, margin in caption_boxes:
        assert (y_pos - 8) * k >= vs.REEL_CAPTION_Y0 and (y_pos + 68) * k <= vs.REEL_CAPTION_Y1
        assert margin * k >= vs.REEL_SAFE_X0

    first = _frame_png(Path(out), tmp_path / "first.png")
    last = _frame_png(Path(out), tmp_path / "last.png", sseof=True)
    assert float(np.abs(first - last).mean()) < 4.0, "last frame must match the opening frame (loop)"
