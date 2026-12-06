"""
Unit tests for `src/comment_clients.py` and `src/community_engine.py`.

Covers:
- SQLite `community_inbox` schema creation and idempotency
- Platform fetch & reply clients for Instagram, Facebook, Threads, X (mocked HTTP)
- TikTok explicit UNSUPPORTED response
- X Free-tier graceful degradation (HTTP 403 / 402 -> X_TIER_PUBLISH_ONLY)
- PUBLISH_MODE=simulate safety (never touches live APIs)
- Comment intent classification across all 6 categories (QUESTION, TECH_DEBATE, PRAISE, CRITICISM, SPAM, VIP)
- Strict @Eraof_Ai brand-voice anti-impersonation guard (Gemini + deterministic fallback)
- Spam flagged only, NEVER auto-deleted or auto-replied
- Ingestion idempotency via UNIQUE(platform, comment_id)
- Human edit/discard lessons export for `repair_engine.py`
- Zero YouTube references across all owned source modules
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from src.comment_clients import fetch_new_comments, post_reply
from src.community_engine import (
    BRAND_HANDLE,
    classify_comment,
    contains_ceo_impersonation,
    draft_brand_reply,
    ensure_community_schema,
    get_reply_edit_lessons,
    ingest_and_queue_comments,
)


def _create_posts_db(db_path: Path, posts: list[dict]) -> None:
    """Create a minimal `posts` table matching production schema for isolated tests."""
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_url TEXT UNIQUE NOT NULL,
                headline TEXT NOT NULL,
                format_type TEXT NOT NULL,
                approval_status TEXT DEFAULT 'published',
                hook_narration TEXT,
                body_narration TEXT,
                call_to_action TEXT,
                publish_status TEXT DEFAULT 'published',
                publish_results_json TEXT
            );
            """
        )
        for p in posts:
            conn.execute(
                """
                INSERT INTO posts (
                    source_url, headline, format_type, hook_narration,
                    body_narration, call_to_action, publish_results_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    p["source_url"],
                    p["headline"],
                    p.get("format_type", "reel"),
                    p.get("hook_narration", ""),
                    p.get("body_narration", ""),
                    p.get("call_to_action", ""),
                    json.dumps(p["publish_results"]),
                ),
            )
        conn.commit()


# ---------------------------------------------------------------------------
# 1. Comment Clients: TikTok, Simulate, Live Mocked HTTP, X Free Tier
# ---------------------------------------------------------------------------


def test_tiktok_returns_explicit_unsupported(monkeypatch):
    monkeypatch.setenv("PUBLISH_MODE", "live")
    fetch_res = fetch_new_comments("tiktok", "tt_video_12345", allow_simulated=True)
    assert fetch_res["ok"] is False
    assert fetch_res["platform"] == "tiktok"
    assert fetch_res["supported"] is False
    assert fetch_res["comments"] == []
    assert fetch_res["note"] == "UNSUPPORTED_BY_TIKTOK_API"

    reply_res = post_reply("tiktok", "tt_cmt_1", "Thanks for watching!", publish_mode="live")
    assert reply_res["ok"] is False
    assert reply_res["supported"] is False
    assert reply_res["note"] == "UNSUPPORTED_BY_TIKTOK_API"


def test_simulate_mode_never_hits_live_apis(monkeypatch):
    monkeypatch.setenv("PUBLISH_MODE", "simulate")
    monkeypatch.setenv("META_PAGE_ACCESS_TOKEN", "EAABvalidlookingtokenwithover20chars")

    called = {"count": 0}

    def fail_if_called(request: httpx.Request):
        called["count"] += 1
        return httpx.Response(500, json={"error": "should never hit network"})

    client = httpx.Client(transport=httpx.MockTransport(fail_if_called))

    # Default allow_simulated=False returns empty comments and zero HTTP calls
    res_default = fetch_new_comments("instagram", "ig_media_1", client=client)
    assert res_default["ok"] is True
    assert res_default["supported"] is True
    assert res_default["comments"] == []
    assert called["count"] == 0

    # Explicit allow_simulated=True returns realistic mock test comment without network
    res_sim = fetch_new_comments("instagram", "ig_media_1", allow_simulated=True, client=client)
    assert res_sim["ok"] is True
    assert len(res_sim["comments"]) == 1
    assert res_sim["comments"][0]["comment_id"] == "sim_cmt_instagram_ig_media_1"
    assert called["count"] == 0

    # post_reply in simulate mode returns simulated receipt without network
    rep = post_reply("instagram", "cmt_1", "Great question!", client=client)
    assert rep["ok"] is True
    assert rep["mode"] == "simulated"
    assert rep["remote_reply_id"].startswith("sim_")
    assert rep["text"] == "Great question!"
    assert called["count"] == 0


def test_instagram_facebook_threads_live_fetch_and_reply(monkeypatch):
    monkeypatch.setenv("PUBLISH_MODE", "live")
    monkeypatch.setenv("META_PAGE_ACCESS_TOKEN", "EAABtesttokenwithmorethan25chars")
    monkeypatch.setenv("META_GRAPH_VERSION", "v20.0")
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "THAAtestthreadstokenwithover25chars")
    monkeypatch.setenv("THREADS_USER_ID", "9988776655")

    requests_seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request):
        url = str(request.url)
        requests_seen.append((request.method, url))
        if request.method == "GET" and "/ig_media_99/comments" in url:
            assert "fields=id%2Ctext%2Cusername%2Ctimestamp%2Clike_count" in url
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "ig_c1",
                            "text": "How fast is FP8 quantization here?",
                            "username": "dev_alice",
                            "timestamp": "2026-11-27T07:00:00Z",
                            "like_count": 7,
                        }
                    ]
                },
            )
        if request.method == "GET" and "/fb_post_88/comments" in url:
            assert "fields=id%2Cmessage%2Cfrom%2Ccreated_time%2Clike_count" in url
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "fb_c1",
                            "message": "Awesome breakdown of SWE-bench!",
                            "from": {"id": "u1", "name": "Bob Builder"},
                            "created_time": "2026-11-27T07:10:00Z",
                            "like_count": 2,
                        }
                    ]
                },
            )
        if request.method == "GET" and "graph.threads.net/v1.0/th_post_77/replies" in url:
            assert "fields=id%2Ctext%2Cusername%2Ctimestamp" in url
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "th_c1",
                            "text": "Dense vs MoE latency tradeoff is huge in prod.",
                            "username": "infra_carol",
                            "timestamp": "2026-11-27T07:15:00Z",
                        }
                    ]
                },
            )
        if request.method == "POST" and "/ig_c1/replies" in url:
            return httpx.Response(200, json={"id": "ig_reply_501"})
        if request.method == "POST" and "/fb_c1/comments" in url:
            return httpx.Response(200, json={"id": "fb_reply_502"})
        if request.method == "POST" and "graph.threads.net/v1.0/9988776655/threads" in url and "threads_publish" not in url:
            body = request.content.decode("utf-8")
            assert "reply_to_id=th_c1" in body
            return httpx.Response(200, json={"id": "th_container_1"})
        if request.method == "POST" and "graph.threads.net/v1.0/9988776655/threads_publish" in url:
            return httpx.Response(200, json={"id": "th_reply_503"})
        return httpx.Response(404, json={"error": f"Unhandled {request.method} {url}"})

    client = httpx.Client(transport=httpx.MockTransport(handler))

    ig_fetch = fetch_new_comments("instagram", "ig_media_99", client=client)
    assert ig_fetch["ok"] is True
    assert len(ig_fetch["comments"]) == 1
    assert ig_fetch["comments"][0]["author"] == "dev_alice"

    fb_fetch = fetch_new_comments("facebook", "fb_post_88", client=client)
    assert fb_fetch["ok"] is True
    assert len(fb_fetch["comments"]) == 1
    assert fb_fetch["comments"][0]["author"] == "Bob Builder"

    th_fetch = fetch_new_comments("threads", "th_post_77", client=client)
    assert th_fetch["ok"] is True
    assert len(th_fetch["comments"]) == 1
    assert th_fetch["comments"][0]["author"] == "infra_carol"

    ig_rep = post_reply("instagram", "ig_c1", "FP8 cuts VRAM nearly in half!", publish_mode="live", client=client)
    assert ig_rep["ok"] is True
    assert ig_rep["mode"] == "live"
    assert ig_rep["remote_reply_id"] == "ig_reply_501"

    fb_rep = post_reply("facebook", "fb_c1", "Thanks Bob!", publish_mode="live", client=client)
    assert fb_rep["ok"] is True
    assert fb_rep["remote_reply_id"] == "fb_reply_502"

    th_rep = post_reply("threads", "th_c1", "Totally agree on memory bandwidth!", publish_mode="live", client=client)
    assert th_rep["ok"] is True
    assert th_rep["remote_reply_id"] == "th_reply_503"

    # Ensure zero DELETE requests ever occurred
    assert all(method != "DELETE" for method, _ in requests_seen)


@pytest.mark.parametrize("status_code", [403, 402])
def test_x_free_tier_graceful_degradation(monkeypatch, status_code):
    monkeypatch.setenv("PUBLISH_MODE", "live")
    monkeypatch.setenv("X_BEARER_TOKEN", "AAAAAAAAAAAAAAAAAAAAAMockBearerToken12345")

    def handler(request: httpx.Request):
        assert "api.x.com/2/tweets/search/recent" in str(request.url)
        return httpx.Response(status_code, json={"title": "Client Forbidden", "detail": "Free tier publish-only"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = fetch_new_comments("x", "1900123456789", client=client)
    assert res["ok"] is False
    assert res["platform"] == "x"
    assert res["supported"] is False
    assert res["comments"] == []
    assert res["note"] == "X_TIER_PUBLISH_ONLY"


def test_x_live_fetch_and_reply(monkeypatch):
    monkeypatch.setenv("PUBLISH_MODE", "live")
    monkeypatch.setenv("X_BEARER_TOKEN", "AAAAAAAAAAAAAAAAAAAAAMockBearerToken12345")

    def handler(request: httpx.Request):
        url = str(request.url)
        if request.method == "GET" and "api.x.com/2/tweets/search/recent" in url:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "tw_reply_10",
                            "text": "What is the context window latency on TPU v6?",
                            "author_id": "u_99",
                            "created_at": "2026-11-27T07:30:00Z",
                            "public_metrics": {"like_count": 12},
                        }
                    ],
                    "includes": {
                        "users": [
                            {
                                "id": "u_99",
                                "username": "tpu_researcher",
                                "public_metrics": {"followers_count": 45000},
                            }
                        ]
                    },
                },
            )
        if request.method == "POST" and "api.x.com/2/tweets" in url:
            body = json.loads(request.content.decode("utf-8"))
            assert body["reply"]["in_reply_to_tweet_id"] == "tw_reply_10"
            return httpx.Response(201, json={"data": {"id": "tw_sent_20"}})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))

    res = fetch_new_comments("x", "1900123456789", client=client)
    assert res["ok"] is True
    assert len(res["comments"]) == 1
    assert res["comments"][0]["author"] == "tpu_researcher"
    assert res["comments"][0]["author_followers"] == 45000

    rep = post_reply("x", "tw_reply_10", "Sub-second TTFT at 128k context!", publish_mode="live", client=client)
    assert rep["ok"] is True
    assert rep["mode"] == "live"
    assert rep["remote_reply_id"] == "tw_sent_20"


# ---------------------------------------------------------------------------
# 2. Classifier & Brand Voice Anti-Impersonation Guard
# ---------------------------------------------------------------------------


def test_classify_comment_all_six_intents():
    spam = classify_comment("DM me on WhatsApp for 100x crypto guaranteed profit airdrop!")
    assert spam["intent"] == "SPAM"
    assert spam["is_spam"] is True
    assert spam["is_vip"] is False

    vip = classify_comment("Interesting inference benchmark results.", author_followers=25_000)
    assert vip["intent"] == "VIP"
    assert vip["is_vip"] is True
    assert vip["is_spam"] is False

    question = classify_comment("How much VRAM is needed to run this locally at FP8?")
    assert question["intent"] == "QUESTION"
    assert question["is_spam"] is False

    debate = classify_comment(
        "Actually MoE routing creates a real-world memory bandwidth bottleneck compared to dense models in production."
    )
    assert debate["intent"] == "TECH_DEBATE"

    criticism = classify_comment("This is clickbait and completely wrong, your benchmark number is inaccurate.")
    assert criticism["intent"] == "CRITICISM"

    praise = classify_comment("Awesome breakdown! Super clear explanation, thanks!")
    assert praise["intent"] == "PRAISE"


def test_brand_voice_blocks_ceo_impersonation(monkeypatch):
    # Direct pattern checks
    assert contains_ceo_impersonation("Hi everyone, Sundar Pichai here at Google.") is True
    assert contains_ceo_impersonation("As CEO of OpenAI, I am thrilled to share this!") is True
    assert contains_ceo_impersonation("I'm Sam Altman and we built this for developers.") is True
    assert contains_ceo_impersonation("Our team at Anthropic worked hard on this release.") is True
    assert contains_ceo_impersonation("Thanks for asking!\n— Jensen Huang") is True
    # Third-person factual reference is NOT impersonation
    assert contains_ceo_impersonation(
        "In the keynote, Sundar Pichai highlighted Gemini latency reductions. Full breakdown on @Eraof_Ai."
    ) is False

    # Mock Gemini returning an impersonation response — must be blocked & replaced with @Eraof_Ai fallback
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaMockGeminiTestKey1234567890")

    def evil_gemini_handler(request: httpx.Request):
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": "Hi! Sundar Pichai here. As CEO of Google, our team at Google is proud of Gemini!"
                                }
                            ]
                        }
                    }
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(evil_gemini_handler))
    post_ctx = {
        "headline": "Gemini 2.5 Pro Reasoning Update",
        "source_url": "https://blog.google/gemini",
        "hook_narration": "Hi everyone, Sundar Pichai here at Google. Gemini 2.5 slashes KV-cache usage.",
        "body_narration": "Gemini 2.5 improves long-context reasoning throughput by 2x.",
    }
    reply = draft_brand_reply("How fast is the new context window?", "QUESTION", post_ctx, client=client)
    assert contains_ceo_impersonation(reply) is False
    assert "Sundar Pichai here" not in reply
    assert "As CEO of" not in reply
    assert BRAND_HANDLE in reply


def test_draft_brand_reply_clean_gemini_response_and_deterministic_fallback(monkeypatch):
    # Clean Gemini response passes through brand-voice sanitizer
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaMockGeminiTestKey1234567890")

    def clean_gemini(request: httpx.Request):
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": '{"reply": "Great question! Per the @Eraof_Ai breakdown, FP8 cuts KV-cache VRAM usage roughly in half."}'
                                }
                            ]
                        }
                    }
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(clean_gemini))
    post_ctx = {
        "headline": "OpenAI o3 Coding Benchmark",
        "source_url": "https://openai.com/o3",
        "hook_narration": "Hey everyone, Sam Altman here from OpenAI. Test-time compute is scaling rapidly.",
    }
    gemini_reply = draft_brand_reply("How much VRAM does FP8 save?", "QUESTION", post_ctx, client=client)
    assert "FP8 cuts KV-cache VRAM" in gemini_reply
    assert contains_ceo_impersonation(gemini_reply) is False

    # Deterministic fallback without GEMINI_API_KEY strips CEO intro from post_context
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    reply = draft_brand_reply("Does it run locally?", "QUESTION", post_ctx)
    assert contains_ceo_impersonation(reply) is False
    assert "Sam Altman here" not in reply
    assert BRAND_HANDLE in reply

    # SPAM never gets a drafted engagement reply
    assert draft_brand_reply("DM me for crypto profit!", "SPAM", post_ctx) == ""


def test_ingest_simulate_mode_respects_allow_simulated_flag(tmp_path, monkeypatch):
    db_path = tmp_path / "sim_ingest.db"
    monkeypatch.setenv("PUBLISH_MODE", "simulate")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    _create_posts_db(
        db_path,
        [
            {
                "source_url": "https://deepmind.google/gemini",
                "headline": "Gemini 2.5 Flash Latency",
                "body_narration": "Sub-second multimodal streaming.",
                "publish_results": [
                    {"platform": "instagram", "status": "simulated", "remote_id": "ig_sim_42"},
                ],
            }
        ],
    )

    res_disabled = ingest_and_queue_comments(db_path=db_path, allow_simulated=False)
    assert res_disabled["queued"] == 0

    res_enabled = ingest_and_queue_comments(db_path=db_path, allow_simulated=True)
    assert res_enabled["queued"] == 1

    res_repeat = ingest_and_queue_comments(db_path=db_path, allow_simulated=True)
    assert res_repeat["queued"] == 0
    assert res_repeat["duplicates_skipped"] == 1


def test_post_reply_auto_and_live_unconfigured_handling(monkeypatch):
    monkeypatch.delenv("META_PAGE_ACCESS_TOKEN", raising=False)
    monkeypatch.setenv("PUBLISH_MODE", "live")  # unconfigured: nothing can be sent anyway
    auto_res = post_reply("instagram", "cmt_99", "Thanks!", publish_mode="auto")
    assert auto_res["ok"] is True
    assert auto_res["mode"] == "simulated"

    live_res = post_reply("instagram", "cmt_99", "Thanks!", publish_mode="live")
    assert live_res["ok"] is False
    assert live_res["error"] == "NOT_CONFIGURED"


# ---------------------------------------------------------------------------
# 3. Ingestion Idempotency, Zero Auto-Reply, Zero Auto-Delete, Lessons Export
# ---------------------------------------------------------------------------


def test_ingest_and_queue_comments_idempotent_and_never_auto_replies(tmp_path, monkeypatch):
    db_path = tmp_path / "community_test.db"
    monkeypatch.setenv("PUBLISH_MODE", "live")
    monkeypatch.setenv("META_PAGE_ACCESS_TOKEN", "EAABvalidtokenwithovertwentyfivechars")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    _create_posts_db(
        db_path,
        [
            {
                "source_url": "https://anthropic.com/claude",
                "headline": "Claude 3.7 Sonnet Hybrid Reasoning",
                "body_narration": "Hits 70.3% on SWE-bench Verified with selectable reasoning budgets.",
                "publish_results": [
                    {"platform": "instagram", "status": "published", "remote_id": "ig_post_1"},
                    {"platform": "tiktok", "status": "published", "remote_id": "tt_post_1"},
                ],
            }
        ],
    )

    methods_seen: list[str] = []

    def handler(request: httpx.Request):
        methods_seen.append(request.method)
        if "/ig_post_1/comments" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "ig_cmt_100",
                            "text": "How does hybrid reasoning budget work?",
                            "username": "eng_dan",
                            "timestamp": "2026-11-27T07:45:00Z",
                            "like_count": 5,
                        },
                        {
                            "id": "ig_cmt_spam",
                            "text": "DM me for guaranteed crypto forex 100x profits!",
                            "username": "scam_bot_99",
                            "timestamp": "2026-11-27T07:46:00Z",
                            "like_count": 0,
                        },
                    ]
                },
            )
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))

    with patch("src.comment_clients.post_reply") as mock_post_reply:
        res1 = ingest_and_queue_comments(db_path=db_path, client=client)
        assert res1["ok"] is True
        assert res1["queued"] == 2
        assert res1["spam_flagged"] == 1
        assert res1["duplicates_skipped"] == 0
        assert any(u["platform"] == "tiktok" and u["note"] == "UNSUPPORTED_BY_TIKTOK_API" for u in res1["unsupported"])

        # Re-run ingestion on identical remote comments -> strict idempotency
        res2 = ingest_and_queue_comments(db_path=db_path, client=client)
        assert res2["queued"] == 0
        assert res2["duplicates_skipped"] == 2

        # STRICT INVARIANTS: zero autonomous replies, zero DELETE/POST requests
        mock_post_reply.assert_not_called()
        assert all(m == "GET" for m in methods_seen)

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM community_inbox ORDER BY id ASC").fetchall()
        assert len(rows) == 2
        assert all(r["status"] == "pending" for r in rows)
        spam_row = next(r for r in rows if r["comment_id"] == "ig_cmt_spam")
        assert spam_row["is_spam"] == 1
        assert spam_row["intent"] == "SPAM"
        assert spam_row["draft_reply"] == ""


def test_get_reply_edit_lessons_returns_edited_and_discarded_only(tmp_path):
    db_path = tmp_path / "lessons.db"
    ensure_community_schema(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.executemany(
            """
            INSERT INTO community_inbox (
                post_id, platform, remote_post_id, comment_id, author,
                comment_text, intent, is_spam, draft_reply, final_reply, status, decided_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """,
            [
                (1, "instagram", "p1", "c1", "u1", "Question?", "QUESTION", 0, "Draft 1", "Edited Human Reply 1", "edited"),
                (1, "facebook", "p2", "c2", "u2", "Spam!", "SPAM", 1, "", None, "discarded"),
                (1, "threads", "p3", "c3", "u3", "Nice!", "PRAISE", 0, "Draft 3", "Draft 3", "sent"),
                (1, "instagram", "p1", "c4", "u4", "Still waiting?", "QUESTION", 0, "Draft 4", None, "pending"),
            ],
        )
        conn.commit()

    lessons = get_reply_edit_lessons(limit=10, db_path=db_path)
    cids = {l["comment_id"] for l in lessons}
    assert cids == {"c1", "c2"}
    edited_lesson = next(l for l in lessons if l["comment_id"] == "c1")
    assert edited_lesson["lesson_type"] == "human_edited"
    assert edited_lesson["draft_reply"] == "Draft 1"
    assert edited_lesson["final_reply"] == "Edited Human Reply 1"
    discarded_lesson = next(l for l in lessons if l["comment_id"] == "c2")
    assert discarded_lesson["lesson_type"] == "human_discarded"


# ---------------------------------------------------------------------------
# 4. Zero YouTube References Across Owned Modules
# ---------------------------------------------------------------------------


def test_zero_youtube_references_and_unsupported_rejection():
    root = Path(__file__).resolve().parent.parent
    owned_src_files = [
        root / "src" / "comment_clients.py",
        root / "src" / "community_engine.py",
        root / "src" / "telegram_reply_gate.py",
    ]
    for path in owned_src_files:
        text = path.read_text(encoding="utf-8").lower()
        assert "youtube" not in text, f"Unexpected disallowed platform reference in {path.name}"

    res_fetch = fetch_new_comments("youtube", "vid_123")
    assert res_fetch["ok"] is False
    assert res_fetch["supported"] is False
    assert res_fetch["note"] == "UNSUPPORTED_PLATFORM"

    res_reply = post_reply("youtube", "cmt_123", "Hello")
    assert res_reply["ok"] is False
    assert res_reply["supported"] is False
    assert res_reply["note"] == "UNSUPPORTED_PLATFORM"
