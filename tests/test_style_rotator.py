"""
Unit Tests for Multi-Style Visual Rotator, Styled Story/Carousel Generators,
and Stabilized Styled CEO Presenter Video Rendering.
"""

from collections import Counter
import inspect
import random
import sqlite3
import subprocess
from pathlib import Path

import imageio_ffmpeg
import numpy as np
import pytest
from PIL import Image, ImageDraw

from src.carousel_generator import (
    STORY_SAFE_Y_MAX,
    STORY_SAFE_Y_MIN,
    generate_carousel_deck,
    generate_story_slides,
)
from src.style_rotator import (
    MIN_EXPLORE_RATE,
    STYLES,
    STYLE_THEMES,
    format_style_stats_table,
    get_style_stats,
    get_style_theme,
    pick_style,
    record_style_use,
)
from src.video_synthesizer import (
    _build_stage_tint_overlay,
    draw_kinetic_subtitles,
    render_motion_video,
)


def _create_post_metrics_table(db_path: Path) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS post_metrics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                post_id INTEGER,
                platform TEXT,
                remote_id TEXT,
                collected_at TEXT,
                views INTEGER DEFAULT 0,
                likes INTEGER DEFAULT 0,
                comments INTEGER DEFAULT 0,
                shares INTEGER DEFAULT 0,
                saves INTEGER DEFAULT 0,
                reach INTEGER DEFAULT 0,
                avg_watch_sec REAL DEFAULT 0.0,
                posted_hour_utc INTEGER,
                weekday INTEGER,
                style TEXT,
                format_type TEXT,
                data_source TEXT DEFAULT 'real'
            )
            """
        )
        conn.commit()


def _sample_directive(style: str = "keynote") -> dict:
    return {
        "title": "Google Gemini 2.5 Pro: Autonomous Repo Reasoning Leap",
        "hook_narration": "Gemini 2.5 Pro delivers verified multi-file coding gains with lower inference latency.",
        "body_narration": "Engineering benchmarks show higher accuracy across complex software repositories.",
        "call_to_action": "Will test-time compute replace single-pass coding models?",
        "style": style,
    }


def _create_short_wav(wav_path: Path, duration: float = 1.0) -> Path:
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [
        ffmpeg_exe,
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:sample_rate=44100:duration={duration:.2f}",
        "-ac",
        "2",
        str(wav_path),
    ]
    subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    return wav_path


def _probe_video_resolution(video_path: Path) -> str:
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    res = subprocess.run([ffmpeg_exe, "-i", str(video_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return res.stderr


# =============================================================================
# (d) STYLE_THEMES COVERAGE & STRUCTURE
# =============================================================================


def test_style_themes_cover_all_four_styles_cleanly():
    assert STYLES == ("keynote", "cyberpunk", "minimalist", "news_desk")
    assert set(STYLE_THEMES.keys()) == set(STYLES)

    rgb_keys = (
        "bg_gradient_top",
        "bg_gradient_bottom",
        "grid_color",
        "stage_tint_rgb",
        "card_fill",
        "card_sub_fill",
        "card_outline",
        "card_shadow",
        "hud_fill",
        "hud_outline",
        "hud_accent_rgb",
        "hud_text_rgb",
        "hud_muted_rgb",
        "accent_rgb",
        "secondary_accent_rgb",
        "text_rgb",
        "muted_text_rgb",
        "title_on_bg_rgb",
        "title_shadow_rgb",
        "caption_highlight_rgb",
        "caption_text_rgb",
        "caption_bg_rgb",
        "tag_bg_rgb",
        "tag_text_rgb",
    )
    str_keys = ("name", "badge_label", "hud_accent_style", "lower_third_tag")

    badges = set()
    hud_styles = set()
    for style in STYLES:
        theme = STYLE_THEMES[style]
        for k in str_keys:
            assert isinstance(theme[k], str) and len(theme[k].strip()) > 0, f"Missing {k} in {style}"
        for k in rgb_keys:
            val = theme[k]
            assert isinstance(val, tuple) and len(val) == 3, f"Invalid RGB tuple for {style}.{k}"
            assert all(isinstance(c, int) and 0 <= c <= 255 for c in val), f"Out-of-range RGB in {style}.{k}"
        assert 0.0 < float(theme["stage_tint_alpha"]) <= 0.35
        badges.add(theme["badge_label"])
        hud_styles.add(theme["hud_accent_style"])

    # Every style has a distinct identity
    assert len(badges) == 4
    assert len(hud_styles) == 4

    # Unknown / None safely falls back to keynote
    assert get_style_theme(None)["name"] == "keynote"
    assert get_style_theme("nonexistent_style")["name"] == "keynote"
    assert get_style_theme("CYBERPUNK")["name"] == "cyberpunk"


# =============================================================================
# (a) 10 CONSECUTIVE pick_style CALLS NEVER REPEAT LAST 2 STYLES
# =============================================================================


def test_ten_consecutive_pick_style_never_repeats_last_two_same_platform(tmp_path):
    db = tmp_path / "style_rotator.db"
    picks = [pick_style(platform="instagram", format_type="reel", db_path=db) for _ in range(10)]

    assert len(picks) == 10
    assert all(s in STYLES for s in picks)

    for i in range(1, len(picks)):
        assert picks[i] != picks[i - 1], f"Immediate repeat at index {i}: {picks}"
    for i in range(2, len(picks)):
        assert picks[i] not in {picks[i - 1], picks[i - 2]}, (
            f"Repeated one of last 2 styles at index {i}: {picks}"
        )

    # Clean cycling rotates across all 4 distinct styles when no metrics exist
    assert set(picks[:4]) == set(STYLES)

    # Independent platform maintains its own non-repeating history
    tiktok_picks = [pick_style(platform="tiktok", format_type="reel", db_path=db) for _ in range(6)]
    for i in range(2, len(tiktok_picks)):
        assert tiktok_picks[i] not in {tiktok_picks[i - 1], tiktok_picks[i - 2]}


def test_explicit_record_style_use_enforces_no_repeat_window(tmp_path):
    db = tmp_path / "manual_record.db"
    record_style_use("keynote", platform="facebook", format_type="post", db_path=db)
    record_style_use("cyberpunk", platform="facebook", format_type="post", db_path=db)

    next_style = pick_style(platform="facebook", format_type="post", db_path=db)
    assert next_style not in {"keynote", "cyberpunk"}
    assert next_style in {"minimalist", "news_desk"}

    # Even if caller calls record_style_use right after pick_style, last-2 rule still holds
    record_style_use(next_style, platform="facebook", format_type="post", db_path=db)
    following = pick_style(platform="facebook", format_type="post", db_path=db)
    assert following not in {"cyberpunk", next_style}

    with pytest.raises(ValueError):
        record_style_use("invalid_theme", platform="facebook", db_path=db)


# =============================================================================
# (b) BANDIT SELECTION WITH REAL post_metrics & EXPLORATION FLOOR
# =============================================================================


def test_bandit_activates_on_real_metrics_and_respects_explore_floor(tmp_path):
    db = tmp_path / "bandit.db"
    _create_post_metrics_table(db)

    # 1. Non-real rows (heuristic/simulated) MUST NOT activate bandit
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            INSERT INTO post_metrics (post_id, platform, views, likes, comments, shares, saves, reach, avg_watch_sec, style, format_type, data_source)
            VALUES (1, 'instagram', 50000, 10000, 500, 1000, 2000, 60000, 25.0, 'cyberpunk', 'reel', 'heuristic')
            """
        )
        conn.commit()
    stats_pre = get_style_stats(db_path=db)
    assert stats_pre["bandit_active"] is False
    assert stats_pre["total_real_samples"] == 0

    # 2. Insert real metrics where 'cyberpunk' drastically outperforms the other 3 styles
    with sqlite3.connect(db) as conn:
        for i in range(6):
            conn.execute(
                """
                INSERT INTO post_metrics (post_id, platform, views, likes, comments, shares, saves, reach, avg_watch_sec, style, format_type, data_source)
                VALUES (?, 'instagram', 20000, 2600, 280, 520, 900, 24000, 22.0, 'cyberpunk', 'reel', 'real')
                """,
                (100 + i,),
            )
        for idx, weaker in enumerate(("keynote", "minimalist", "news_desk")):
            for j in range(6):
                conn.execute(
                    """
                    INSERT INTO post_metrics (post_id, platform, views, likes, comments, shares, saves, reach, avg_watch_sec, style, format_type, data_source)
                    VALUES (?, 'instagram', 2000, 25, 2, 1, 2, 2400, 6.0, ?, 'reel', 'real')
                    """,
                    (200 + idx * 10 + j, weaker),
                )
        conn.commit()

    stats_post = get_style_stats(db_path=db)
    assert stats_post["bandit_active"] is True
    assert stats_post["top_style"] == "cyberpunk"
    assert stats_post["styles"]["cyberpunk"]["real_metric_samples"] == 6

    # 3. Run 120 sequential picks on the same platform: HARD RULE + bandit leader preference
    rng = random.Random(42)
    seq_picks = [
        pick_style(platform="instagram", format_type="reel", db_path=db, explore_rate=0.20, rng=rng)
        for _ in range(120)
    ]
    for i in range(2, len(seq_picks)):
        assert seq_picks[i] not in {seq_picks[i - 1], seq_picks[i - 2]}

    counts = Counter(seq_picks)
    # Cyberpunk must be the #1 most picked style, while all 4 styles remain represented
    assert counts["cyberpunk"] > counts["keynote"]
    assert counts["cyberpunk"] > counts["minimalist"]
    assert counts["cyberpunk"] > counts["news_desk"]
    assert set(counts.keys()) == set(STYLES)

    # 4. Verify >=15% exploration floor even when caller requests explore_rate=0.0
    rng_floor = random.Random(12345)
    db_floor = tmp_path / "bandit_floor.db"
    _create_post_metrics_table(db_floor)
    with sqlite3.connect(db_floor) as conn:
        conn.execute(
            """
            INSERT INTO post_metrics (post_id, platform, views, likes, comments, shares, saves, reach, avg_watch_sec, style, format_type, data_source)
            VALUES (1, 'instagram', 50000, 12000, 1000, 2000, 3000, 60000, 25.0, 'cyberpunk', 'reel', 'real')
            """
        )
        for pid, s in enumerate(("keynote", "minimalist", "news_desk"), start=2):
            conn.execute(
                """
                INSERT INTO post_metrics (post_id, platform, views, likes, comments, shares, saves, reach, avg_watch_sec, style, format_type, data_source)
                VALUES (?, 'instagram', 1000, 1, 0, 0, 0, 1000, 2.0, ?, 'reel', 'real')
                """,
                (pid, s),
            )
        conn.commit()

    assert MIN_EXPLORE_RATE >= 0.15
    unconstrained = [
        pick_style(platform="instagram", format_type="reel", db_path=db_floor, explore_rate=0.0, rng=rng_floor, record=False)
        for _ in range(500)
    ]
    floor_counts = Counter(unconstrained)
    non_top_share = (500 - floor_counts["cyberpunk"]) / 500.0
    # 15% uniform exploration across 4 arms yields 15% * (3/4) = 11.25% expected non-top picks
    assert floor_counts["cyberpunk"] > 350
    assert non_top_share >= 0.08
    assert all(floor_counts[s] > 0 for s in STYLES)

    # Verify stats table formatter runs cleanly
    table_text = format_style_stats_table(get_style_stats(db_path=db))
    assert "cyberpunk" in table_text
    assert "PERFORMANCE BANDIT" in table_text


# =============================================================================
# (c) STORY SLIDES: ZERO FAKE PERCENTAGES, 1080x1920, SAFE ZONES, ROTATING STYLES
# =============================================================================


def test_story_slides_zero_fake_percentages_safe_zones_and_all_styles(monkeypatch, tmp_path):
    monkeypatch.setattr("src.carousel_generator.STAGING_DIR", tmp_path)

    import threading

    captured_calls = []
    orig_text = ImageDraw.ImageDraw.text
    test_thread = threading.get_ident()

    def spy_text(self, xy, text, *args, **kwargs):
        # Only record draws from this test's thread; background cycles from other tests must not leak in.
        if threading.get_ident() == test_thread:
            captured_calls.append((xy, str(text)))
        return orig_text(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", spy_text)

    mean_colors = {}
    for style in STYLES:
        captured_calls.clear()
        directive = _sample_directive(style=style)
        slides = generate_story_slides(directive, output_prefix=f"story_{style}", style=style)

        assert len(slides) == 3
        for sp in slides:
            p = Path(sp)
            assert p.exists()
            with Image.open(p) as im:
                assert im.size == (1080, 1920)
                assert im.mode == "RGB"
                if sp.endswith("_slide3.png"):
                    mean_colors[style] = tuple(float(v) for v in np.array(im).mean(axis=(0, 1)))

        all_drawn_texts = [txt for _, txt in captured_calls]
        joined = "\n".join(all_drawn_texts)

        # CRITICAL: ZERO fabricated percentages anywhere in Story slides
        for banned in ("81%", "19%", "84%", "16%"):
            assert banned not in joined, f"Fabricated percentage {banned!r} found in story ({style})"

        # Clean un-voted interactive poll slots present
        assert any("Game changer" in t for t in all_drawn_texts)
        assert any("Not convinced yet" in t for t in all_drawn_texts)

        # STRICT IG/TikTok Story safe zones: ALL text y inside [260, 1580]
        for (x, y), txt in captured_calls:
            assert STORY_SAFE_Y_MIN <= y <= STORY_SAFE_Y_MAX, (
                f"Story text {txt!r} at y={y} violates safe zone [{STORY_SAFE_Y_MIN}, {STORY_SAFE_Y_MAX}] in style {style}"
            )

    # Confirm rotating styles produce visibly distinct renders (e.g. cyberpunk dark vs minimalist light)
    cp_lum = sum(mean_colors["cyberpunk"]) / 3.0
    min_lum = sum(mean_colors["minimalist"]) / 3.0
    assert min_lum - cp_lum > 80.0


def test_carousel_deck_applies_styles_and_has_no_fake_percentages(monkeypatch, tmp_path):
    monkeypatch.setattr("src.carousel_generator.STAGING_DIR", tmp_path)

    captured_texts = []
    orig_text = ImageDraw.ImageDraw.text

    def spy_text(self, xy, text, *args, **kwargs):
        captured_texts.append(str(text))
        return orig_text(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", spy_text)

    # Style read from directive["style"] when explicit `style` arg omitted
    directive_news = _sample_directive(style="news_desk")
    slides_news = generate_carousel_deck(directive_news, output_prefix="deck_news")
    # Variable-length 4:5 deck: cover, standalone hook, one grounded body slide, CTA (never padded).
    assert len(slides_news) == 4
    for sp in slides_news:
        with Image.open(sp) as im:
            assert im.size == (1080, 1350)

    joined = "\n".join(captured_texts)
    for banned in ("81%", "19%", "84%", "16%"):
        assert banned not in joined
    assert "BREAKING DESK" in joined

    # Explicit style override works and visually differs from news_desk
    slides_cyber = generate_carousel_deck(directive_news, output_prefix="deck_cyber", style="cyberpunk")
    assert len(slides_cyber) == len(slides_news)
    with Image.open(slides_news[0]) as im_n, Image.open(slides_cyber[0]) as im_c:
        diff = float(np.abs(np.array(im_n, dtype=np.float32) - np.array(im_c, dtype=np.float32)).mean())
        assert diff > 15.0


# =============================================================================
# VIDEO SYNTHESIZER STABILIZED STYLE INTEGRATION
# =============================================================================


def test_video_synthesizer_applies_style_theme_stably(monkeypatch, tmp_path):
    # Verify NO frame-shaking variables were introduced into render_motion_video
    src_code = inspect.getsource(render_motion_video)
    for forbidden in ("head_bob_y", "head_sway_x", "tilt_deg"):
        assert forbidden not in src_code

    # Verify tint overlays build cleanly and differ across all 4 styles
    overlays = {}
    for style in STYLES:
        layer, mask = _build_stage_tint_overlay(544, 960, STYLE_THEMES[style])
        assert layer.size == (544, 960) and layer.mode == "RGB"
        assert mask.size == (544, 960) and mask.mode == "L"
        overlays[style] = tuple(float(v) for v in np.array(layer).mean(axis=(0, 1)))
    assert len(set(overlays.values())) == 4

    # Verify draw_kinetic_subtitles uses custom caption highlight colors cleanly
    canvas = Image.new("RGB", (544, 960), (0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    draw_kinetic_subtitles(
        draw=draw,
        words=["Gemini", "architecture", "delivers", "verified", "coding", "gains"],
        progress=0.1,
        width=544,
        y_pos=812,
        accent_color=STYLE_THEMES["cyberpunk"]["caption_highlight_rgb"],
        font_sub=ImageDraw.ImageFont.load_default(),
        bg_color=STYLE_THEMES["cyberpunk"]["caption_bg_rgb"],
        active_text_color=STYLE_THEMES["cyberpunk"]["caption_text_rgb"],
    )
    # Neon magenta highlight pixels must appear in subtitle band
    sub_band = np.array(canvas)[800:890, :, :]
    target_rgb = np.array(STYLE_THEMES["cyberpunk"]["caption_highlight_rgb"])
    matches = np.all(sub_band == target_rgb, axis=-1).sum()
    assert matches > 50

    # End-to-end stabilized 1080x1920 render for cyberpunk style (fast 6fps input muxed to 30fps 1080x1920)
    monkeypatch.setattr("src.video_synthesizer.STAGING_DIR", tmp_path)
    wav_path = _create_short_wav(tmp_path / "balanced_short.wav", duration=1.0)
    out_mp4 = tmp_path / "styled_cyberpunk_ceo.mp4"

    result_path = render_motion_video(
        directive=_sample_directive(style="cyberpunk"),
        audio_path=wav_path,
        output_video_path=out_mp4,
        fps=5,
    )
    assert Path(result_path).exists()
    assert Path(result_path).stat().st_size > 10000

    probe = _probe_video_resolution(Path(result_path))
    assert "1080x1920" in probe
    assert "30 fps" in probe
