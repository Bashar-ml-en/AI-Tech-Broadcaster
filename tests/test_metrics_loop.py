"""
End-to-end tests for the performance-tracking loop:
schema auto-creation, TikTok draft status, TikTok dispatch cooldown,
insights time-series + rollup, and simulated-ID refusal.

All DBs live in tmp_path; all HTTP goes through httpx.MockTransport.
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from src import publisher_tiktok
from src.chrono_optimizer import _load_empirical_slot_epvs
from src.insights_collector import (
    collect_recent_insights,
    get_latest_metrics_for_post,
    get_style_performance_summary,
)
from src.publish_types import is_draft_result, is_live_published_result
from src.publisher_autonomous import compute_overall_status
from src.publishing_subagent import classify_post_for_platform
from src.style_rotator import STYLES, pick_style
from tests.test_insights_collector import _clear_platform_tokens, _create_posts_table


def _has_post_metrics(db_path: Path) -> bool:
    with sqlite3.connect(db_path) as conn:
        return bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='post_metrics'"
            ).fetchone()
        )


def _insert_post(db_path: Path, post_id: int, results: list, published_at: str, fmt: str = "reel") -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO posts (id, source_url, headline, format_type, approval_status, publish_status,
                               publish_results_json, post_payload, published_at)
            VALUES (?, ?, ?, ?, 'published', 'partial', ?, ?, ?)
            """,
            (
                post_id,
                f"https://example.com/{post_id}",
                f"Post {post_id}",
                fmt,
                json.dumps(results),
                json.dumps({"style": "cyberpunk"}),
                published_at,
            ),
        )
        conn.commit()


# ---------------------------------------------------------------------------
# 1. Schema auto-creation
# ---------------------------------------------------------------------------


def test_schema_auto_created_by_collector_on_fresh_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db = tmp_path / "fresh.db"
    assert not db.exists()
    summary = collect_recent_insights(db_path=db, publish_mode="simulate")
    assert summary["status"] == "skipped"
    assert _has_post_metrics(db)
    # Idempotent second run
    collect_recent_insights(db_path=db, publish_mode="simulate")
    assert _has_post_metrics(db)


def test_readers_create_missing_table_instead_of_failing(tmp_path: Path):
    db = tmp_path / "readers.db"
    _create_posts_table(db)
    assert not _has_post_metrics(db)

    assert get_latest_metrics_for_post(1, db_path=db) == []
    assert _has_post_metrics(db)

    db2 = tmp_path / "readers2.db"
    _create_posts_table(db2)
    assert get_style_performance_summary(db_path=db2) == {}
    assert _has_post_metrics(db2)

    db3 = tmp_path / "readers3.db"
    _create_posts_table(db3)
    assert _load_empirical_slot_epvs("instagram", db_path=db3) == {}
    assert _has_post_metrics(db3)

    db4 = tmp_path / "readers4.db"
    _create_posts_table(db4)
    assert pick_style(platform="instagram", db_path=db4) in STYLES
    assert _has_post_metrics(db4)


# ---------------------------------------------------------------------------
# 2. TikTok draft status
# ---------------------------------------------------------------------------


def _tiktok_live_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("PUBLISH_MODE", "live")
    monkeypatch.setenv("TIKTOK_PUBLISH_METHOD", "auto")
    monkeypatch.delenv("TIKTOK_PRIVACY_LEVEL", raising=False)
    monkeypatch.setattr("src.publisher_tiktok.TOKEN_STORAGE_PATH", tmp_path / "tiktok_token.json")
    monkeypatch.setattr("src.publisher_tiktok.env_path", tmp_path / ".env")
    monkeypatch.setattr("src.publisher_tiktok.TIKTOK_CLIENT_KEY", "tt_client_key_123")
    monkeypatch.setattr("src.publisher_tiktok.TIKTOK_ACCESS_TOKEN", "tt_access_token_123")
    for key in ("TIKTOK_ACCESS_TOKEN", "TIKTOK_REFRESH_TOKEN", "TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("src.publisher_tiktok._notify_telegram_inbox_caption", lambda *a, **k: None)
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"\x00" * 1024)
    return video


def _unaudited_handler(inbox_mode: str, calls: list):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if "/creator_info/query/" in url:
            return httpx.Response(200, json={
                "data": {"creator_username": "eraofai8", "privacy_level_options": ["SELF_ONLY"]},
                "error": {"code": "ok", "message": ""},
            })
        if "/inbox/video/init/" in url:
            if inbox_mode == "spam":
                return httpx.Response(403, json={"error": {
                    "code": "spam_risk_too_many_pending_share",
                    "message": "too many pending shares",
                }})
            return httpx.Response(200, json={
                "data": {"publish_id": "v_inbox_file~v2-1.7600000000000000001",
                         "upload_url": "https://upload.tiktok.com/put_bytes"},
                "error": {"code": "ok", "message": ""},
            })
        if "/video/init/" in url:
            return httpx.Response(403, json={"error": {
                "code": "unaudited_client_can_only_post_to_private_accounts",
                "message": "unaudited_client_can_only_post_to_private_accounts",
            }})
        if "put_bytes" in url and request.method == "PUT":
            return httpx.Response(201)
        if "/status/fetch/" in url:
            return httpx.Response(200, json={
                "data": {"status": "SEND_TO_USER_INBOX"},
                "error": {"code": "ok", "message": ""},
            })
        return httpx.Response(404)
    return handler


def test_tiktok_inbox_upload_is_draft_not_published(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    video = _tiktok_live_env(monkeypatch, tmp_path)
    calls: list = []
    client = httpx.Client(transport=httpx.MockTransport(_unaudited_handler("ok", calls)))
    res = publisher_tiktok.publish_to_tiktok(
        {"format_type": "reel", "headline": "Draft Reel"},
        media={"local_path": str(video), "hosted": False},
        client=client,
    )
    assert res["status"] == "draft"
    assert res["permalink"] is None
    assert res["remote_id"].startswith("v_inbox")
    assert is_draft_result(res) and not is_live_published_result(res)
    # A successful draft is not a backoff trigger
    assert publisher_tiktok.get_tiktok_cooldown() is None


def test_draft_never_counted_as_published():
    tg = {"platform": "telegram", "status": "published", "mode": "live", "remote_id": "55"}
    draft = {"platform": "tiktok", "status": "draft", "mode": "live", "remote_id": "v_inbox_1"}
    legacy = {"platform": "tiktok", "status": "published", "mode": "live",
              "remote_id": "v_inbox_2", "note": "inbox_draft_public_account"}
    failed = {"platform": "facebook", "status": "failed", "mode": "live"}

    assert compute_overall_status([draft]) == "draft"
    assert compute_overall_status([legacy]) == "draft"
    assert compute_overall_status([draft, failed]) == "draft"
    assert compute_overall_status([tg, draft]) == "partial"
    assert compute_overall_status([tg, legacy]) == "partial"
    assert compute_overall_status([
        {"platform": "tiktok", "status": "skipped", "mode": "live", "note": "already_drafted"}
    ]) == "draft"

    row = {"id": 7, "headline": "h", "format_type": "reel",
           "publish_results_json": json.dumps([legacy])}
    entry = classify_post_for_platform(row, "tiktok")
    assert entry["reached"] is False
    assert entry["platform_status"] == "draft"
    assert entry["permalink"] is None


# ---------------------------------------------------------------------------
# 3. TikTok cooldown
# ---------------------------------------------------------------------------


def test_tiktok_cooldown_set_respected_and_expires(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    video = _tiktok_live_env(monkeypatch, tmp_path)
    monkeypatch.setenv("TIKTOK_COOLDOWN_HOURS", "12")
    calls: list = []
    client = httpx.Client(transport=httpx.MockTransport(_unaudited_handler("spam", calls)))
    post = {"format_type": "reel", "headline": "Spam Reel"}
    media = {"local_path": str(video), "hosted": False}

    first = publisher_tiktok.publish_to_tiktok(post, media=media, client=client)
    assert first["status"] == "failed"
    cd = publisher_tiktok.get_tiktok_cooldown()
    assert cd is not None
    assert cd["hours"] == 12.0
    assert cd["until"] - time.time() == pytest.approx(12 * 3600, abs=60)
    inbox_calls = sum(1 for u in calls if "/inbox/video/init/" in u)
    assert inbox_calls == 1  # never retried in a loop

    calls.clear()
    second = publisher_tiktok.publish_to_tiktok(post, media=media, client=client)
    assert second["status"] == "skipped"
    assert second["error_code"] == "TIKTOK_COOLDOWN"
    assert "paused until" in second["error_message"]
    assert calls == []  # no TikTok HTTP at all while cooling down

    # Expiry: cooldown lapses once `until` is in the past
    assert publisher_tiktok.get_tiktok_cooldown(now=cd["until"] + 1) is None
    assert publisher_tiktok.get_tiktok_cooldown() is None  # expired file was cleared


def test_tiktok_cooldown_not_applied_in_simulate_or_for_format_skip(monkeypatch: pytest.MonkeyPatch):
    publisher_tiktok.set_tiktok_cooldown("test", error_code="spam_risk_too_many_pending_share")
    monkeypatch.setenv("PUBLISH_MODE", "simulate")
    assert publisher_tiktok.publish_to_tiktok({"format_type": "reel", "headline": "x"})["status"] == "simulated"
    res = publisher_tiktok.publish_to_tiktok({"format_type": "post", "headline": "x"})
    assert res["error_code"] == "FORMAT_UNSUPPORTED"
    publisher_tiktok.clear_tiktok_cooldown()
    assert publisher_tiktok.get_tiktok_cooldown() is None


# ---------------------------------------------------------------------------
# 4/5. Insights time series + rollup + simulated/draft skipping
# ---------------------------------------------------------------------------


def test_insights_time_series_and_rollup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _clear_platform_tokens(monkeypatch)
    monkeypatch.setenv("PUBLISH_MODE", "live")
    monkeypatch.setenv("META_PAGE_ACCESS_TOKEN", "EAA_valid_meta_token_1234567890")
    monkeypatch.setenv("TIKTOK_ACCESS_TOKEN", "act.valid_tiktok_token_1234567890")
    db = tmp_path / "series.db"
    _create_posts_table(db)
    recent = (datetime.now(timezone.utc) - timedelta(hours=5)).strftime("%Y-%m-%d %H:%M:%S")
    _insert_post(db, 1, [
        {"platform": "instagram", "status": "published", "mode": "live", "remote_id": "ig_live_9"},
        {"platform": "tiktok", "status": "draft", "mode": "live", "remote_id": "v_inbox_9"},
        {"platform": "telegram", "status": "published", "mode": "live", "remote_id": "77"},
    ], recent)
    _insert_post(db, 2, [
        {"platform": "instagram", "status": "simulated", "mode": "simulated", "remote_id": "ig_sim_1"},
        {"platform": "facebook", "status": "published", "mode": "live", "remote_id": "fb_sim_2"},
        {"platform": "tiktok", "status": "published", "mode": "live", "remote_id": "v_inbox_old",
         "note": "inbox_draft_public_account"},
    ], recent)

    state = {"views": 100, "likes": 10}
    seen_urls: list = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen_urls.append(url)
        if "ig_live_9/insights" in url:
            return httpx.Response(200, json={"data": [
                {"name": "views", "values": [{"value": state["views"]}]},
                {"name": "reach", "values": [{"value": state["views"]}]},
                {"name": "likes", "values": [{"value": state["likes"]}]},
                {"name": "comments", "values": [{"value": 2}]},
                {"name": "shares", "values": [{"value": 3}]},
            ]})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        s1 = collect_recent_insights(max_age_days=7, db_path=db, client=client)
        # Force a distinct collected_at for the second snapshot
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE post_metrics SET collected_at = '2000-01-01T00:00:00Z'")
            conn.commit()
        state.update(views=250, likes=30)
        s2 = collect_recent_insights(max_age_days=7, db_path=db, client=client)

    assert s1["instagram"] == {"fetched": 1, "stored": 1, "errors": 0, "skipped": 1}
    assert s1["platforms"]["tiktok"]["fetched"] == 0
    assert s1["platforms"]["tiktok"]["skipped"] == 2  # new-style and legacy drafts
    assert s1["platforms"]["facebook"]["skipped"] == 1  # simulated id refused
    assert s2["by_platform"]["instagram"] == 1
    # No request ever went to TikTok or for simulated ids
    assert not any("tiktokapis" in u or "_sim_" in u or "v_inbox" in u for u in seen_urls)

    with sqlite3.connect(db) as conn:
        series = conn.execute(
            "SELECT views, likes FROM post_metrics WHERE post_id = 1 AND platform = 'instagram' ORDER BY collected_at"
        ).fetchall()
        assert series == [(100, 10), (250, 30)]  # growth preserved
        rollup = conn.execute(
            "SELECT views_count, likes_count, comments_count, shares_count FROM posts WHERE id = 1"
        ).fetchone()
        assert rollup == (250, 30, 2, 3)  # latest snapshot rolled up
        assert conn.execute("SELECT COUNT(*) FROM post_metrics WHERE post_id = 2").fetchone()[0] == 0
        assert conn.execute(
            "SELECT views_count FROM posts WHERE id = 2"
        ).fetchone()[0] == 0


def test_collect_recent_insights_no_args_backward_compatible(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db = tmp_path / "noargs.db"
    monkeypatch.setenv("DATABASE_PATH", str(db))
    monkeypatch.setenv("PUBLISH_MODE", "simulate")
    summary = collect_recent_insights()
    assert summary["status"] == "skipped"
    assert set(summary["platforms"]) == {"facebook", "instagram", "threads", "tiktok", "x", "youtube"}
    assert _has_post_metrics(db)


def test_tiktok_insights_use_video_id_not_publish_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _clear_platform_tokens(monkeypatch)
    monkeypatch.setenv("PUBLISH_MODE", "live")
    monkeypatch.setenv("TIKTOK_ACCESS_TOKEN", "act.valid_tiktok_token_1234567890")
    db = tmp_path / "tt.db"
    _create_posts_table(db)
    recent = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
    _insert_post(db, 1, [{"platform": "tiktok", "status": "published", "mode": "live",
                          "remote_id": "v_pub_file~v2-1.123", "video_id": "7300000000000000001"}], recent)
    _insert_post(db, 2, [{"platform": "tiktok", "status": "published", "mode": "live",
                          "remote_id": "v_pub_file~v2-1.456", "note": "private_unaudited_app"}], recent)
    bodies: list = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content or b"{}"))
        return httpx.Response(200, json={"data": {"videos": [{
            "id": "7300000000000000001", "view_count": 42, "like_count": 4,
            "comment_count": 1, "share_count": 0}]}, "error": {"code": "ok"}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        summary = collect_recent_insights(db_path=db, client=client)

    assert bodies == [{"filters": {"video_ids": ["7300000000000000001"]}}]
    assert summary["tiktok"]["stored"] == 1
    assert summary["tiktok"]["skipped"] == 1  # publish_id without video id
