"""
Unit tests for src/chrono_optimizer.py.
Covers 5x3 platform/format baseline matrices, UTC/UTC+8 operator display,
smooth Bayesian slot learning at >= 8 real post_metrics rows, and zero YouTube references.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.chrono_optimizer import (
    MIN_EMPIRICAL_SAMPLES,
    OPERATOR_TZ,
    PEAK_THRESHOLD,
    SUPPORTED_FORMATS,
    blend_slot_score,
    compute_epv,
    format_heatmap_ascii,
    heatmap,
    is_peak_window,
    next_slot,
    to_operator_time,
)
from src.insights_collector import SUPPORTED_PLATFORMS, ensure_metrics_schema

REPO_ROOT = Path(__file__).resolve().parent.parent


def _insert_slot_metrics(
    db_path: Path,
    platform: str,
    weekday: int,
    hour_utc: int,
    count: int,
    *,
    views: int = 1000,
    likes: int = 120,
    comments: int = 25,
    shares: int = 40,
    saves: int = 50,
    data_source: str = "real",
    post_id_offset: int = 1,
) -> None:
    ensure_metrics_schema(db_path)
    with sqlite3.connect(db_path) as conn:
        for i in range(count):
            pid = post_id_offset + i
            conn.execute(
                """
                INSERT INTO post_metrics (
                    post_id, platform, remote_id, collected_at,
                    views, likes, comments, shares, saves, reach,
                    avg_watch_sec, posted_hour_utc, weekday, style,
                    format_type, data_source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 12.0, ?, ?, 'keynote', 'reel', ?)
                """,
                (
                    pid,
                    platform,
                    f"{platform}_live_{pid}",
                    f"2026-11-27T{i % 24:02d}:{i % 60:02d}:00Z",
                    views,
                    likes,
                    comments,
                    shares,
                    saves,
                    views,
                    hour_utc,
                    weekday,
                    data_source,
                ),
            )
        conn.commit()


def test_all_platform_format_heatmaps_have_valid_7x24_shape(tmp_path: Path):
    empty_db = tmp_path / "empty.db"
    assert set(SUPPORTED_PLATFORMS) == {"facebook", "instagram", "threads", "tiktok", "x", "youtube"}
    assert set(SUPPORTED_FORMATS) == {"reel", "story", "post"}

    for platform in SUPPORTED_PLATFORMS:
        for fmt in SUPPORTED_FORMATS:
            grid = heatmap(platform, format_type=fmt, db_path=empty_db)
            assert len(grid) == 7
            assert all(len(row) == 24 for row in grid)
            flat = [val for row in grid for val in row]
            assert all(0.0 <= val <= 1.0 for val in flat)
            assert max(flat) >= PEAK_THRESHOLD, f"{platform}/{fmt} missing peak slot"
            assert min(flat) < 0.40, f"{platform}/{fmt} missing off-peak trough"


def test_unsupported_platforms_are_rejected(tmp_path: Path):
    db_path = tmp_path / "empty.db"
    for bad in ("snapchat", "myspace", ""):
        with pytest.raises(ValueError):
            heatmap(bad, "reel", db_path=db_path)
        with pytest.raises(ValueError):
            next_slot(bad, "reel", db_path=db_path)
        with pytest.raises(ValueError):
            is_peak_window(bad, "reel", db_path=db_path)
        with pytest.raises(ValueError):
            format_heatmap_ascii(bad, "reel", db_path=db_path)

    with pytest.raises(ValueError):
        heatmap("instagram", "livestream", db_path=db_path)

    # YouTube Shorts is a supported destination with its own priors.
    assert len(heatmap("youtube", "reel", db_path=db_path)) == 7


def test_epv_formula_matches_specification():
    # (likes + 2*comments + 3*shares + 3*saves) / max(views, 1)
    assert compute_epv(views=1000, likes=50, comments=10, shares=5, saves=15) == pytest.approx(0.13)
    # Zero views uses max(views, 1) == 1 cleanly
    assert compute_epv(views=0, likes=4, comments=2, shares=1, saves=1) == pytest.approx(14.0)


def test_is_peak_window_and_next_slot_baseline_utc_and_operator_tz(tmp_path: Path):
    db_path = tmp_path / "baseline.db"
    # Wednesday (weekday=2) 04:15 UTC is dead off-peak across global US/EU tech audiences
    off_peak_now = datetime(2026, 11, 25, 4, 15, tzinfo=timezone.utc)
    assert off_peak_now.weekday() == 2
    assert is_peak_window("instagram", "reel", now=off_peak_now, db_path=db_path) is False

    # Wednesday 15:00 UTC is global US East + EU afternoon super-peak
    peak_now = datetime(2026, 11, 25, 15, 0, tzinfo=timezone.utc)
    assert is_peak_window("instagram", "reel", now=peak_now, db_path=db_path) is True
    assert is_peak_window("x", "post", now=peak_now, db_path=db_path) is True

    # TikTok reels peak strongly during US evening (23:00 UTC)
    tiktok_evening = datetime(2026, 11, 25, 23, 0, tzinfo=timezone.utc)
    assert is_peak_window("tiktok", "reel", now=tiktok_evening, db_path=db_path) is True

    # next_slot returns timezone-aware UTC datetime strictly in the future and in peak window
    slot = next_slot("instagram", "reel", now=off_peak_now, db_path=db_path)
    assert slot.tzinfo == timezone.utc
    assert slot > off_peak_now
    assert is_peak_window("instagram", "reel", now=slot, db_path=db_path) is True

    # Passing UTC+8 operator datetime normalizes cleanly to UTC
    op_now = off_peak_now.astimezone(OPERATOR_TZ)
    slot_from_op = next_slot("instagram", "reel", now=op_now, db_path=db_path)
    assert slot_from_op == slot
    assert to_operator_time(slot).utcoffset() == timedelta(hours=8)


def test_bayesian_slot_learning_activates_at_8_real_samples_and_smoothly_shifts(tmp_path: Path):
    db_path = tmp_path / "bayes.db"
    # Wednesday (weekday=2), 04:00 UTC is an off-peak baseline slot on Instagram reel
    wd, hr = 2, 4
    base_score = heatmap("instagram", "reel", db_path=db_path)[wd][hr]
    assert base_score < 0.30

    # Insert 7 real samples (below MIN_EMPIRICAL_SAMPLES=8) -> MUST stay pure baseline prior
    _insert_slot_metrics(
        db_path,
        platform="instagram",
        weekday=wd,
        hour_utc=hr,
        count=MIN_EMPIRICAL_SAMPLES - 1,
        views=1000,
        likes=150,
        comments=30,
        shares=50,
        saves=60,
        data_source="real",
        post_id_offset=1,
    )
    score_at_7 = heatmap("instagram", "reel", db_path=db_path)[wd][hr]
    assert score_at_7 == base_score
    assert is_peak_window("instagram", "reel", now=datetime(2026, 11, 25, hr, 0, tzinfo=timezone.utc), db_path=db_path) is False

    # Insert 8th real sample -> Bayesian empirical blend activates!
    _insert_slot_metrics(
        db_path,
        platform="instagram",
        weekday=wd,
        hour_utc=hr,
        count=1,
        views=1000,
        likes=150,
        comments=30,
        shares=50,
        saves=60,
        data_source="real",
        post_id_offset=100,
    )
    score_at_8 = heatmap("instagram", "reel", db_path=db_path)[wd][hr]
    assert score_at_8 > base_score + 0.40
    assert score_at_8 >= PEAK_THRESHOLD
    assert is_peak_window("instagram", "reel", now=datetime(2026, 11, 25, hr, 0, tzinfo=timezone.utc), db_path=db_path) is True

    # next_slot from Wednesday 03:15 UTC should now choose the empirically promoted 04:00 UTC slot!
    chosen = next_slot("instagram", "reel", now=datetime(2026, 11, 25, 3, 15, tzinfo=timezone.utc), db_path=db_path)
    assert chosen == datetime(2026, 11, 25, 4, 0, tzinfo=timezone.utc)

    # Insert 12 more real samples (total 20) -> smooth weight shifts even closer to empirical score
    _insert_slot_metrics(
        db_path,
        platform="instagram",
        weekday=wd,
        hour_utc=hr,
        count=12,
        views=1000,
        likes=150,
        comments=30,
        shares=50,
        saves=60,
        data_source="real",
        post_id_offset=200,
    )
    score_at_20 = heatmap("instagram", "reel", db_path=db_path)[wd][hr]
    assert score_at_20 > score_at_8


def test_bayesian_learning_demotes_underperforming_peak_and_ignores_non_real(tmp_path: Path):
    db_path = tmp_path / "demote.db"
    # Wednesday 15:00 UTC is normally a super-peak on X post
    wd, hr = 2, 15
    dt_peak = datetime(2026, 11, 25, hr, 0, tzinfo=timezone.utc)
    base_score = heatmap("x", "post", db_path=db_path)[wd][hr]
    assert base_score >= PEAK_THRESHOLD
    assert is_peak_window("x", "post", now=dt_peak, db_path=db_path) is True

    # Insert 15 heuristic/simulated rows -> MUST NOT affect heatmap
    _insert_slot_metrics(
        db_path,
        platform="x",
        weekday=wd,
        hour_utc=hr,
        count=15,
        views=5000,
        likes=0,
        comments=0,
        shares=0,
        saves=0,
        data_source="heuristic",
        post_id_offset=1,
    )
    assert heatmap("x", "post", db_path=db_path)[wd][hr] == base_score

    # Insert 10 real low-engagement rows -> demotes slot below peak threshold
    _insert_slot_metrics(
        db_path,
        platform="x",
        weekday=wd,
        hour_utc=hr,
        count=10,
        views=5000,
        likes=2,
        comments=0,
        shares=0,
        saves=0,
        data_source="real",
        post_id_offset=100,
    )
    demoted_score = heatmap("x", "post", db_path=db_path)[wd][hr]
    assert demoted_score < 0.35
    assert is_peak_window("x", "post", now=dt_peak, db_path=db_path) is False


def test_blend_slot_score_monotonic_weight():
    s7 = blend_slot_score(0.20, [0.30] * 7)
    s8 = blend_slot_score(0.20, [0.30] * 8)
    s16 = blend_slot_score(0.20, [0.30] * 16)
    s40 = blend_slot_score(0.20, [0.30] * 40)
    assert s7 == pytest.approx(0.20)
    assert s7 < s8 < s16 < s40 < 1.0


def test_format_heatmap_ascii_renders_utc_and_utc8_cleanly(tmp_path: Path):
    db_path = tmp_path / "ascii.db"
    ref_now = datetime(2026, 11, 25, 4, 0, tzinfo=timezone.utc)
    rendered = format_heatmap_ascii("instagram", "reel", db_path=db_path, now=ref_now)

    assert "INSTAGRAM (reel)" in rendered
    assert "UTC   |" in rendered
    assert "UTC+8 |" in rendered
    assert "Next optimal slot:" in rendered
    assert "UTC+8)" in rendered
    for day in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"):
        assert f"{day}   |" in rendered
    # Ensure pure ASCII output for universal terminal compatibility
    rendered.encode("ascii")


def test_audience_timezone_moves_peaks_to_malaysia_evening(monkeypatch, tmp_path):
    """AUDIENCE_UTC_OFFSET_HOURS=8: reels peak at Malaysian lunch and evening, never at 3am MYT."""
    from datetime import datetime, timezone
    from src import chrono_optimizer as co
    monkeypatch.setenv("AUDIENCE_UTC_OFFSET_HOURS", "8")
    db = tmp_path / "none.db"
    wed = lambda h: datetime(2026, 12, 9, h, tzinfo=timezone.utc)  # a Wednesday, hour in UTC
    assert co.is_peak_window("instagram", "reel", now=wed(13), db_path=db)      # 21:00 MYT
    assert co.is_peak_window("instagram", "reel", now=wed(4), db_path=db)       # 12:00 MYT
    assert not co.is_peak_window("instagram", "reel", now=wed(19), db_path=db)  # 03:00 MYT
    assert not co.is_peak_window("instagram", "reel", now=wed(2), db_path=db)   # 10:00 MYT
    nxt = co.next_slot("instagram", "reel", now=wed(19), db_path=db)
    assert 12 <= (nxt.hour + 8) % 24 <= 22  # next slot lands in a Malaysian lunch/evening hour


def test_audience_timezone_unset_keeps_global_baseline(monkeypatch):
    from src import chrono_optimizer as co
    monkeypatch.delenv("AUDIENCE_UTC_OFFSET_HOURS", raising=False)
    assert co.baseline_matrix("instagram", "reel") is co.BASELINE_MATRICES[("instagram", "reel")]
    monkeypatch.setenv("AUDIENCE_UTC_OFFSET_HOURS", "banana")
    assert co.audience_utc_offset() is None


def test_story_brief_hour_follows_the_audience(monkeypatch):
    from src.scheduler import story_brief_earliest_hour_utc as h
    monkeypatch.delenv("STORY_BRIEF_EARLIEST_HOUR_UTC", raising=False)
    assert h() == 15                                   # no audience set: old default
    monkeypatch.setenv("AUDIENCE_UTC_OFFSET_HOURS", "8")
    assert h() == 11                                   # 19:00 in Malaysia
    monkeypatch.setenv("STORY_BRIEF_LOCAL_HOUR", "12")
    assert h() == 4                                    # lunch in Malaysia
    monkeypatch.setenv("STORY_BRIEF_EARLIEST_HOUR_UTC", "9")
    assert h() == 9                                    # explicit setting wins
