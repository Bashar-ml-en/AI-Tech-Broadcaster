"""
Unit tests for src/insights_collector.py and real-vs-heuristic upgrades in src/analytics_engine.py.
Uses isolated tmp SQLite DBs and mocked httpx transports (zero real network calls).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest

from src.analytics_engine import diagnose_post_reach, diagnose_recent_history
from src.insights_collector import (
    SUPPORTED_PLATFORMS,
    collect_recent_insights,
    ensure_metrics_schema,
    fetch_facebook_insights,
    fetch_instagram_insights,
    fetch_platform_insights,
    fetch_threads_insights,
    fetch_tiktok_insights,
    fetch_x_insights,
    get_latest_metrics_for_post,
    get_style_performance_summary,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _create_posts_table(db_path: Path) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_url TEXT UNIQUE NOT NULL,
                headline TEXT NOT NULL,
                format_type TEXT NOT NULL,
                media_url TEXT,
                approval_status TEXT NOT NULL DEFAULT 'pending',
                hook_narration TEXT,
                body_narration TEXT,
                call_to_action TEXT,
                visual_prompt TEXT,
                captions_json TEXT,
                post_payload TEXT,
                telegram_message_id INTEGER,
                verification_token TEXT,
                views_count INTEGER DEFAULT 0,
                likes_count INTEGER DEFAULT 0,
                comments_count INTEGER DEFAULT 0,
                shares_count INTEGER DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                published_at DATETIME,
                ayrshare_post_id TEXT,
                notes TEXT,
                publish_status TEXT DEFAULT 'rendered',
                publish_results_json TEXT,
                publish_attempts INTEGER DEFAULT 0,
                last_error TEXT,
                content_hash TEXT
            );
            """
        )
        conn.commit()


def _clear_platform_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "META_PAGE_ACCESS_TOKEN",
        "THREADS_ACCESS_TOKEN",
        "TIKTOK_ACCESS_TOKEN",
        "TIKTOK_CLIENT_KEY",
        "TIKTOK_CLIENT_SECRET",
        "TIKTOK_REFRESH_TOKEN",
        "X_BEARER_TOKEN",
        "X_API_KEY",
        "X_API_SECRET",
        "X_ACCESS_TOKEN",
        "X_ACCESS_TOKEN_SECRET",
    ):
        monkeypatch.delenv(key, raising=False)


def test_ensure_metrics_schema_is_idempotent(tmp_path: Path):
    db_path = tmp_path / "metrics.db"
    p1 = ensure_metrics_schema(db_path)
    p2 = ensure_metrics_schema(db_path)
    assert p1 == db_path and p2 == db_path

    with sqlite3.connect(db_path) as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(post_metrics)").fetchall()]
        expected = [
            "id",
            "post_id",
            "platform",
            "remote_id",
            "collected_at",
            "views",
            "likes",
            "comments",
            "shares",
            "saves",
            "reach",
            "avg_watch_sec",
            "posted_hour_utc",
            "weekday",
            "style",
            "format_type",
            "data_source",
        ]
        for col in expected:
            assert col in cols, f"Missing column {col}"

        indexes = [r[1] for r in conn.execute("PRAGMA index_list(post_metrics)").fetchall()]
        assert any("idx_post_metrics_slot" in idx for idx in indexes)
        assert any("idx_post_metrics_post_platform" in idx for idx in indexes)

        # Verify UNIQUE(post_id, platform, collected_at) constraint
        conn.execute(
            "INSERT INTO post_metrics (post_id, platform, remote_id, collected_at, views, data_source) "
            "VALUES (1, 'instagram', 'ig_1', '2026-11-27T12:00:00Z', 100, 'real')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO post_metrics (post_id, platform, remote_id, collected_at, views, data_source) "
                "VALUES (1, 'instagram', 'ig_1', '2026-11-27T12:00:00Z', 200, 'real')"
            )


def test_simulate_mode_never_fetches_or_writes_real_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "sim.db"
    _create_posts_table(db_path)
    monkeypatch.setenv("PUBLISH_MODE", "simulate")
    monkeypatch.setenv("META_PAGE_ACCESS_TOKEN", "EAA_real_looking_meta_token_1234567890")
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "THQ_real_looking_threads_token_1234567890")
    monkeypatch.setenv("TIKTOK_ACCESS_TOKEN", "act.real_looking_tiktok_token_1234567890")
    monkeypatch.setenv("X_BEARER_TOKEN", "AAAA_real_looking_x_bearer_token_1234567890")

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    results_json = json.dumps(
        [
            {"platform": "instagram", "status": "published", "mode": "live", "remote_id": "179000111"},
            {"platform": "x", "status": "published", "mode": "live", "remote_id": "189000222"},
        ]
    )
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO posts (source_url, headline, format_type, approval_status, publish_status, publish_results_json, published_at) "
            "VALUES ('https://example.com/1', 'Live Test Post', 'reel', 'published', 'published', ?, ?)",
            (results_json, now_iso),
        )
        conn.commit()

    called = False

    def fail_if_called(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        raise AssertionError(f"Unexpected HTTP call in simulate mode: {request.url}")

    client = httpx.Client(transport=httpx.MockTransport(fail_if_called))
    try:
        assert fetch_instagram_insights("179000111", client=client) is None
        assert fetch_facebook_insights("179000112", client=client) is None
        assert fetch_threads_insights("179000113", client=client) is None
        assert fetch_tiktok_insights("7123456789", client=client) is None
        assert fetch_x_insights("189000222", client=client) is None

        summary = collect_recent_insights(days=7, db_path=db_path, client=client)
        assert summary["status"] == "skipped"
        assert summary["reason"] == "PUBLISH_MODE=simulate"
        assert summary["metrics_written"] == 0
        assert called is False
    finally:
        client.close()

    with sqlite3.connect(db_path) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM post_metrics").fetchone()[0]
        assert cnt == 0


def test_missing_tokens_gracefully_returns_none_without_fabricating(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "notokens.db"
    _create_posts_table(db_path)
    _clear_platform_tokens(monkeypatch)
    monkeypatch.setenv("PUBLISH_MODE", "live")

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    results_json = json.dumps(
        [
            {"platform": "facebook", "status": "published", "mode": "live", "remote_id": "fb_999001"},
            {"platform": "instagram", "status": "published", "mode": "live", "remote_id": "ig_999002"},
            {"platform": "threads", "status": "published", "mode": "live", "remote_id": "th_999003"},
            {"platform": "tiktok", "status": "published", "mode": "live", "remote_id": "7999004"},
            {"platform": "x", "status": "published", "mode": "live", "remote_id": "1999005"},
        ]
    )
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO posts (source_url, headline, format_type, approval_status, publish_status, publish_results_json, published_at) "
            "VALUES ('https://example.com/2', 'Missing Tokens Post', 'reel', 'published', 'published', ?, ?)",
            (results_json, now_iso),
        )
        conn.commit()

    def fail_if_called(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Should not call HTTP when token missing: {request.url}")

    client = httpx.Client(transport=httpx.MockTransport(fail_if_called))
    try:
        summary = collect_recent_insights(days=7, db_path=db_path, client=client)
        assert summary["status"] == "ok"
        assert summary["posts_scanned"] == 1
        assert summary["metrics_written"] == 0
        assert summary["posts_updated"] == 0
    finally:
        client.close()

    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM post_metrics").fetchone()[0] == 0


def test_fetch_instagram_insights_with_400_metric_fallback(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PUBLISH_MODE", "live")
    monkeypatch.setenv("META_PAGE_ACCESS_TOKEN", "EAA_valid_ig_token_1234567890")
    monkeypatch.setenv("META_GRAPH_VERSION", "v20.0")

    calls: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        metric = request.url.params.get("metric", "")
        if "ig_reels_avg_watch_time" in metric:
            return httpx.Response(400, json={"error": {"message": "metric unsupported for media type"}})
        return httpx.Response(
            200,
            json={
                "data": [
                    {"name": "reach", "values": [{"value": 4200}]},
                    {"name": "views", "values": [{"value": 5100}]},
                    {"name": "saved", "values": [{"value": 110}]},
                    {"name": "shares", "values": [{"value": 65}]},
                    {"name": "likes", "values": [{"value": 340}]},
                    {"name": "comments", "values": [{"value": 28}]},
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res = fetch_instagram_insights("179888777", client=client)

    assert res is not None
    assert len(calls) == 2
    assert "/v20.0/179888777/insights" in calls[0]
    assert res["platform"] == "instagram"
    assert res["views"] == 5100
    assert res["reach"] == 4200
    assert res["likes"] == 340
    assert res["comments"] == 28
    assert res["shares"] == 65
    assert res["saves"] == 110
    assert res["data_source"] == "real"


def test_fetch_facebook_insights_video_and_post(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PUBLISH_MODE", "live")
    monkeypatch.setenv("META_PAGE_ACCESS_TOKEN", "EAA_valid_fb_token_1234567890")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/video_insights"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"name": "total_video_views", "values": [{"value": 3200}]},
                        {"name": "total_video_impressions_unique", "values": [{"value": 2900}]},
                        {"name": "total_video_avg_time_watched", "values": [{"value": 9450}]},
                        {"name": "total_video_reactions_by_type_total", "values": [{"value": {"like": 80, "love": 25}}]},
                        {"name": "total_video_stories_by_action_type", "values": [{"value": {"comment": 14, "share": 19}}]},
                    ]
                },
            )
        if request.url.path.endswith("/insights"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"name": "post_impressions", "values": [{"value": 1800}]},
                        {"name": "post_impressions_unique", "values": [{"value": 1500}]},
                        {"name": "post_reactions_by_type_total", "values": [{"value": {"like": 40, "wow": 10}}]},
                    ]
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        reel_res = fetch_facebook_insights("fb_vid_101", format_type="reel", client=client)
        post_res = fetch_facebook_insights("fb_post_202", format_type="post", client=client)

    assert reel_res is not None
    assert reel_res["views"] == 3200
    assert reel_res["reach"] == 2900
    assert reel_res["likes"] == 105
    assert reel_res["comments"] == 14
    assert reel_res["shares"] == 19
    assert reel_res["avg_watch_sec"] == 9.45
    assert reel_res["data_source"] == "real"

    assert post_res is not None
    assert post_res["views"] == 1800
    assert post_res["reach"] == 1500
    assert post_res["likes"] == 50
    assert post_res["data_source"] == "real"


def test_fetch_threads_tiktok_and_x_insights(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PUBLISH_MODE", "live")
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "THQ_valid_threads_token_1234567890")
    monkeypatch.setenv("TIKTOK_ACCESS_TOKEN", "act.valid_tiktok_token_1234567890")
    monkeypatch.setenv("X_BEARER_TOKEN", "AAAA_valid_x_bearer_token_1234567890")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "graph.threads.net/v1.0/th_555/insights" in url:
            assert request.url.params.get("metric") == "views,likes,replies,reposts,quotes"
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"name": "views", "values": [{"value": 1400}]},
                        {"name": "likes", "total_value": {"value": 95}},
                        {"name": "replies", "total_value": {"value": 12}},
                        {"name": "reposts", "total_value": {"value": 18}},
                        {"name": "quotes", "total_value": {"value": 4}},
                    ]
                },
            )
        if url.startswith("https://open.tiktokapis.com/v2/video/query/"):
            assert request.method == "POST"
            body = json.loads(request.content.decode("utf-8"))
            assert body == {"filters": {"video_ids": ["7333444555"]}}
            return httpx.Response(
                200,
                json={
                    "data": {
                        "videos": [
                            {
                                "id": "7333444555",
                                "view_count": 9200,
                                "like_count": 610,
                                "comment_count": 47,
                                "share_count": 83,
                            }
                        ]
                    },
                    "error": {"code": "ok", "message": ""},
                },
            )
        if "api.x.com/2/tweets/1900112233" in url:
            assert request.url.params.get("tweet.fields") == "public_metrics"
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "1900112233",
                        "public_metrics": {
                            "impression_count": 2600,
                            "like_count": 130,
                            "reply_count": 15,
                            "retweet_count": 22,
                            "quote_count": 6,
                            "bookmark_count": 41,
                        },
                    }
                },
            )
        if "api.x.com/2/tweets/1900999999" in url:
            return httpx.Response(403, json={"title": "Forbidden", "detail": "Free tier publish-only"})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        th = fetch_threads_insights("th_555", client=client)
        tt = fetch_tiktok_insights("7333444555", client=client)
        x_ok = fetch_x_insights("1900112233", client=client)
        x_forbidden = fetch_x_insights("1900999999", client=client)

    assert th is not None
    assert th["views"] == 1400 and th["likes"] == 95 and th["comments"] == 12 and th["shares"] == 22
    assert th["data_source"] == "real"

    assert tt is not None
    assert tt["views"] == 9200 and tt["likes"] == 610 and tt["comments"] == 47 and tt["shares"] == 83
    assert tt["data_source"] == "real"

    assert x_ok is not None
    assert x_ok["views"] == 2600 and x_ok["likes"] == 130 and x_ok["comments"] == 15
    assert x_ok["shares"] == 28 and x_ok["saves"] == 41
    assert x_ok["data_source"] == "real"

    assert x_forbidden is None


def test_fetch_x_insights_oauth1_and_timeout_resilience(monkeypatch: pytest.MonkeyPatch):
    _clear_platform_tokens(monkeypatch)
    monkeypatch.setenv("PUBLISH_MODE", "live")
    monkeypatch.setenv("X_API_KEY", "consumer_key_12345")
    monkeypatch.setenv("X_API_SECRET", "consumer_secret_1234567890")
    monkeypatch.setenv("X_ACCESS_TOKEN", "access_token_1234567890")
    monkeypatch.setenv("X_ACCESS_TOKEN_SECRET", "access_secret_1234567890")

    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization", "")
        assert auth.startswith("OAuth ")
        if "timeout_id" in str(request.url):
            raise httpx.ReadTimeout("timed out")
        return httpx.Response(
            200,
            json={
                "data": {
                    "id": "1900555666",
                    "public_metrics": {
                        "impression_count": 900,
                        "like_count": 45,
                        "reply_count": 5,
                        "retweet_count": 7,
                        "quote_count": 2,
                        "bookmark_count": 11,
                    },
                }
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        ok = fetch_x_insights("1900555666", client=client)
        timed_out = fetch_x_insights("timeout_id", client=client)

    assert ok is not None
    assert ok["views"] == 900
    assert ok["shares"] == 9
    assert ok["saves"] == 11
    assert ok["data_source"] == "real"
    assert timed_out is None


def test_collect_recent_insights_updates_posts_and_skips_simulated_and_old(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db_path = tmp_path / "collect.db"
    _create_posts_table(db_path)

    monkeypatch.setenv("PUBLISH_MODE", "live")
    monkeypatch.setenv("META_PAGE_ACCESS_TOKEN", "EAA_valid_meta_token_1234567890")
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "THQ_valid_threads_token_1234567890")
    monkeypatch.setenv("TIKTOK_ACCESS_TOKEN", "act.valid_tiktok_token_1234567890")
    monkeypatch.setenv("X_BEARER_TOKEN", "AAAA_valid_x_bearer_token_1234567890")

    recent_dt = datetime.now(timezone.utc) - timedelta(days=1)
    recent_str = recent_dt.strftime("%Y-%m-%d %H:%M:%S")
    old_str = (datetime.now(timezone.utc) - timedelta(days=20)).strftime("%Y-%m-%d %H:%M:%S")

    live_results = json.dumps(
        [
            {"platform": "facebook", "status": "published", "mode": "live", "remote_id": "fb_live_1"},
            {"platform": "instagram", "status": "published", "mode": "live", "remote_id": "ig_live_1"},
            {"platform": "threads", "status": "published", "mode": "live", "remote_id": "th_live_1"},
            {"platform": "tiktok", "status": "published", "mode": "live", "remote_id": "tt_live_1"},
            {"platform": "x", "status": "published", "mode": "live", "remote_id": "x_live_1"},
        ]
    )
    sim_results = json.dumps(
        [
            {"platform": "instagram", "status": "simulated", "mode": "simulated", "remote_id": "ig_sim_12345"},
            {"platform": "x", "status": "simulated", "mode": "simulated", "remote_id": "191912345", "note": "simulated_x_v2_tweet"},
        ]
    )

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO posts (id, source_url, headline, format_type, approval_status, publish_status,
                               publish_results_json, post_payload, published_at)
            VALUES (1, 'https://example.com/live', 'Live AI Launch', 'reel', 'published', 'published', ?, ?, ?)
            """,
            (live_results, json.dumps({"style": "cyberpunk"}), recent_str),
        )
        conn.execute(
            """
            INSERT INTO posts (id, source_url, headline, format_type, approval_status, publish_status,
                               publish_results_json, published_at)
            VALUES (2, 'https://example.com/sim', 'Simulated Post', 'reel', 'published', 'simulated', ?, ?)
            """,
            (sim_results, recent_str),
        )
        conn.execute(
            """
            INSERT INTO posts (id, source_url, headline, format_type, approval_status, publish_status,
                               publish_results_json, published_at)
            VALUES (3, 'https://example.com/old', 'Old Post', 'reel', 'published', 'published', ?, ?)
            """,
            (live_results, old_str),
        )
        conn.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "fb_live_1/video_insights" in url:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"name": "total_video_views", "values": [{"value": 1000}]},
                        {"name": "total_video_impressions_unique", "values": [{"value": 900}]},
                        {"name": "total_video_reactions_by_type_total", "values": [{"value": {"like": 50}}]},
                        {"name": "total_video_stories_by_action_type", "values": [{"value": {"comment": 5, "share": 10}}]},
                    ]
                },
            )
        if "ig_live_1/insights" in url:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"name": "views", "values": [{"value": 2000}]},
                        {"name": "reach", "values": [{"value": 1800}]},
                        {"name": "likes", "values": [{"value": 120}]},
                        {"name": "comments", "values": [{"value": 15}]},
                        {"name": "shares", "values": [{"value": 25}]},
                        {"name": "saved", "values": [{"value": 40}]},
                        {"name": "ig_reels_avg_watch_time", "values": [{"value": 12500}]},
                    ]
                },
            )
        if "graph.threads.net/v1.0/th_live_1/insights" in url:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"name": "views", "values": [{"value": 500}]},
                        {"name": "likes", "total_value": {"value": 30}},
                        {"name": "replies", "total_value": {"value": 4}},
                        {"name": "reposts", "total_value": {"value": 6}},
                        {"name": "quotes", "total_value": {"value": 2}},
                    ]
                },
            )
        if "open.tiktokapis.com/v2/video/query/" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "videos": [
                            {
                                "id": "tt_live_1",
                                "view_count": 3000,
                                "like_count": 200,
                                "comment_count": 20,
                                "share_count": 30,
                            }
                        ]
                    },
                    "error": {"code": "ok"},
                },
            )
        if "api.x.com/2/tweets/x_live_1" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "x_live_1",
                        "public_metrics": {
                            "impression_count": 1500,
                            "like_count": 80,
                            "reply_count": 10,
                            "retweet_count": 12,
                            "quote_count": 3,
                            "bookmark_count": 18,
                        },
                    }
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        summary = collect_recent_insights(days=7, db_path=db_path, client=client)

    assert summary["status"] == "ok"
    assert summary["posts_scanned"] == 1
    assert summary["metrics_written"] == 5
    assert summary["posts_updated"] == 1
    for p in ("facebook", "instagram", "threads", "tiktok", "x"):
        assert summary["by_platform"][p] == 1
    assert summary["by_platform"]["youtube"] == 0  # fixture has no YouTube upload

    latest = get_latest_metrics_for_post(1, db_path=db_path)
    assert len(latest) == 5
    assert all(row["data_source"] == "real" for row in latest)
    assert all(row["style"] == "cyberpunk" for row in latest)
    assert all(row["posted_hour_utc"] == recent_dt.hour for row in latest)
    assert all(row["weekday"] == recent_dt.weekday() for row in latest)

    # Simulated & old posts must have zero metrics rows
    assert get_latest_metrics_for_post(2, db_path=db_path) == []
    assert get_latest_metrics_for_post(3, db_path=db_path) == []

    # Aggregate counts updated on posts table:
    # views = 1000+2000+500+3000+1500 = 8000
    # likes = 50+120+30+200+80 = 480
    # comments = 5+15+4+20+10 = 54
    # shares = 10+25+8+30+15 = 88
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT views_count, likes_count, comments_count, shares_count FROM posts WHERE id = 1"
        ).fetchone()
        assert row == (8000, 480, 54, 88)


def test_get_style_performance_summary_deduplicates_and_filters_real_only(tmp_path: Path):
    db_path = tmp_path / "styles.db"
    ensure_metrics_schema(db_path)

    with sqlite3.connect(db_path) as conn:
        # Older snapshot for post 1 (cyberpunk) - should be superseded by newer snapshot
        conn.execute(
            """
            INSERT INTO post_metrics (post_id, platform, remote_id, collected_at, views, likes, comments, shares, saves, reach, avg_watch_sec, style, format_type, data_source)
            VALUES (1, 'instagram', 'ig_1', '2026-11-26T10:00:00Z', 100, 1, 0, 0, 0, 90, 2.0, 'cyberpunk', 'reel', 'real')
            """
        )
        # Newer snapshot for post 1 (cyberpunk) - high engagement
        conn.execute(
            """
            INSERT INTO post_metrics (post_id, platform, remote_id, collected_at, views, likes, comments, shares, saves, reach, avg_watch_sec, style, format_type, data_source)
            VALUES (1, 'instagram', 'ig_1', '2026-11-27T10:00:00Z', 4000, 320, 40, 80, 90, 3800, 14.0, 'cyberpunk', 'reel', 'real')
            """
        )
        # Keynote post - lower engagement
        conn.execute(
            """
            INSERT INTO post_metrics (post_id, platform, remote_id, collected_at, views, likes, comments, shares, saves, reach, avg_watch_sec, style, format_type, data_source)
            VALUES (2, 'instagram', 'ig_2', '2026-11-27T10:00:00Z', 500, 10, 1, 1, 2, 480, 5.0, 'keynote', 'reel', 'real')
            """
        )
        # Non-real heuristic row for minimalist - MUST be ignored
        conn.execute(
            """
            INSERT INTO post_metrics (post_id, platform, remote_id, collected_at, views, likes, comments, shares, saves, reach, avg_watch_sec, style, format_type, data_source)
            VALUES (3, 'instagram', 'ig_3', '2026-11-27T10:00:00Z', 99999, 9999, 999, 999, 999, 99999, 25.0, 'minimalist', 'reel', 'heuristic')
            """
        )
        conn.commit()

    summary = get_style_performance_summary(db_path=db_path)
    assert "cyberpunk" in summary
    assert "keynote" in summary
    assert "minimalist" not in summary

    assert summary["cyberpunk"]["sample_count"] == 1.0
    assert summary["cyberpunk"]["avg_views"] == 4000.0
    assert summary["cyberpunk"]["score"] > summary["keynote"]["score"]
    for stats in summary.values():
        assert all(isinstance(v, float) for v in stats.values())


def test_analytics_engine_diagnose_post_reach_real_vs_heuristic(tmp_path: Path):
    db_path = tmp_path / "analytics.db"
    _create_posts_table(db_path)
    ensure_metrics_schema(db_path)

    post_record = {
        "id": 42,
        "format_type": "reel",
        "headline": "DeepSeek FP8 MoE KV-Cache Architecture",
        "hook_narration": "FP8 quantization slashes KV-cache VRAM footprint in half.",
        "body_narration": "Measured throughput and latency benchmarks across MoE weights confirm 2.1x speedups.",
        "call_to_action": "Would you deploy FP8 MoE or dense weights in production?",
        "captions_json": "{}",
    }

    # 1. No post_metrics rows -> heuristic
    h_diag = diagnose_post_reach(post_record, db_path=db_path)
    assert h_diag["data_source"] == "heuristic"
    assert h_diag["post_id"] == 42

    # 2. Simulated/non-real row in post_metrics -> MUST stay heuristic
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO post_metrics (post_id, platform, remote_id, collected_at, views, likes, comments, shares, saves, reach, style, format_type, data_source)
            VALUES (42, 'instagram', 'ig_sim_42', '2026-11-27T08:00:00Z', 50, 0, 0, 0, 0, 50, 'keynote', 'reel', 'simulated')
            """
        )
        conn.commit()
    still_heuristic = diagnose_post_reach(post_record, db_path=db_path)
    assert still_heuristic["data_source"] == "heuristic"

    # 3. Insert REAL metrics across IG + X -> switches to data_source='real'
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO post_metrics (post_id, platform, remote_id, collected_at, views, likes, comments, shares, saves, reach, avg_watch_sec, style, format_type, data_source)
            VALUES (42, 'instagram', 'ig_42', '2026-11-27T12:00:00Z', 6000, 420, 35, 95, 110, 5400, 18.0, 'cyberpunk', 'reel', 'real')
            """
        )
        conn.execute(
            """
            INSERT INTO post_metrics (post_id, platform, remote_id, collected_at, views, likes, comments, shares, saves, reach, avg_watch_sec, style, format_type, data_source)
            VALUES (42, 'x', 'x_42', '2026-11-27T12:00:00Z', 2000, 100, 10, 20, 30, 2000, 0.0, 'cyberpunk', 'reel', 'real')
            """
        )
        conn.commit()

    r_diag = diagnose_post_reach(post_record, db_path=db_path)
    assert r_diag["data_source"] == "real"
    assert r_diag["views"] == 8000
    assert r_diag["reach"] == 7400
    assert r_diag["impressions"] == 7400
    assert r_diag["shares"] == 115
    assert r_diag["saves"] == 140
    # Total interactions = (420+100) + (35+10) + (95+20) + (110+30) = 820; 820 / 8000 * 100 = 10.25%
    assert r_diag["engagement_rate_pct"] == pytest.approx(10.25, abs=0.01)
    assert r_diag["distribution_tier"] == "viral"
    assert set(r_diag["platforms_measured"]) == {"instagram", "x"}

    # 4. Real suppressed post with poor watch time triggers REAL_EARLY_DROPOFF
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO posts (id, source_url, headline, format_type, hook_narration, body_narration, call_to_action)
            VALUES (43, 'https://example.com/43', 'Weak Real Post', 'reel',
                    'FP8 quantization slashes KV-cache VRAM footprint in half.',
                    'Benchmarks confirm latency and throughput gains.',
                    'Dense vs MoE for edge deployments?')
            """
        )
        conn.execute(
            """
            INSERT INTO post_metrics (post_id, platform, remote_id, collected_at, views, likes, comments, shares, saves, reach, avg_watch_sec, style, format_type, data_source)
            VALUES (43, 'instagram', 'ig_43', '2026-11-27T12:00:00Z', 120, 1, 0, 0, 0, 110, 1.8, 'keynote', 'reel', 'real')
            """
        )
        conn.commit()

    history = diagnose_recent_history(limit=5, db_path=db_path)
    assert len(history) == 1
    assert history[0]["post_id"] == 43
    assert history[0]["data_source"] == "real"
    assert history[0]["distribution_tier"] == "suppressed"
    assert any("REAL_EARLY_DROPOFF" in b for b in history[0]["diagnosed_bottlenecks"])


def test_youtube_insights_supported_but_never_fabricated(monkeypatch: pytest.MonkeyPatch):
    """YouTube Shorts is a publishing destination; metrics come only from real uploads."""
    assert "youtube" in SUPPORTED_PLATFORMS
    monkeypatch.setenv("PUBLISH_MODE", "simulate")
    assert fetch_platform_insights("youtube", "yt_12345") is None
    monkeypatch.setenv("PUBLISH_MODE", "live")
    monkeypatch.delenv("YOUTUBE_REFRESH_TOKEN", raising=False)
    assert fetch_platform_insights("youtube", "abc123") is None  # not configured -> no data
