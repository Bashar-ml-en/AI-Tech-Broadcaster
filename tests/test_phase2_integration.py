"""
Phase-2 Integration Tests for AI Tech Broadcaster.
Verifies end-to-end wiring across:
- src/pipeline.py (Agent-Reach GitHub/web upgrade, GitHub harvesting, style routing)
- src/agents/swarm_coordinator.py (CommunityManagerAgent, InsightsAgent, EditorialAgent style_rotator)
- src/repair_engine.py (real post_metrics winning_patterns + Telegram reply edit/discard lessons)
- src/webhook_server.py (reply:* callbacks, awaiting_edit reply messages, chrono & multi-cadence sidecar)
- manage.py (connect, engage, insights, styles, research, doctor, zero-YouTube rejection)
- config/.env.example (required keys, empty FreeVideo defaults, zero YouTube)
"""

import json
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent


def _init_full_test_db(db_path: Path) -> None:
    """Create posts, post_metrics, community_inbox, and style_history tables in tmp SQLite."""
    from src.insights_collector import ensure_metrics_schema
    from src.community_engine import ensure_community_schema
    from src.style_rotator import ensure_style_history_schema

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_url TEXT UNIQUE,
                headline TEXT,
                format_type TEXT DEFAULT 'post',
                media_url TEXT,
                approval_status TEXT DEFAULT 'auto',
                publish_status TEXT DEFAULT 'published',
                publish_results_json TEXT,
                publish_attempts INTEGER DEFAULT 0,
                last_error TEXT,
                content_hash TEXT,
                hook_narration TEXT,
                body_narration TEXT,
                call_to_action TEXT,
                visual_prompt TEXT,
                captions_json TEXT,
                post_payload TEXT,
                telegram_message_id TEXT,
                ayrshare_post_id TEXT,
                views INTEGER DEFAULT 0,
                likes INTEGER DEFAULT 0,
                comments INTEGER DEFAULT 0,
                notes TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                published_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.commit()
    ensure_metrics_schema(db_path)
    ensure_community_schema(db_path)
    ensure_style_history_schema(db_path)


# ------------------------------------------------------------------------------
# 1. Pipeline: fetch_story_content, GitHub harvesting & style routing
# ------------------------------------------------------------------------------


def test_fetch_story_content_github_and_web_upgrade(monkeypatch):
    from src import pipeline

    monkeypatch.setenv("ENABLE_AGENT_REACH", "true")

    # 1a. GitHub URL routes through agent_reach_client.read_github_repo first
    gh_mock = MagicMock(
        return_value={
            "title": "vllm-project/vllm",
            "url": "https://github.com/vllm-project/vllm",
            "text": "High-throughput and memory-efficient inference engine for LLMs with PagedAttention. " * 4,
        }
    )
    web_fetch_mock = MagicMock()
    monkeypatch.setattr(pipeline.agent_reach_client, "read_github_repo", gh_mock)
    monkeypatch.setattr(pipeline, "tool_web_fetch", web_fetch_mock)

    content = pipeline.fetch_story_content(
        {"url": "https://github.com/vllm-project/vllm", "summary": "fallback summary"}
    )
    gh_mock.assert_called_once()
    web_fetch_mock.assert_not_called()
    assert "PagedAttention" in content

    # 1b. GitHub fallback to tool_web_fetch when read_github_repo returns None
    monkeypatch.setattr(pipeline.agent_reach_client, "read_github_repo", lambda u, timeout=25: None)
    monkeypatch.setattr(
        pipeline,
        "tool_web_fetch",
        lambda u: {"status": 200, "content": "Fallback GitHub HTML readme content " * 10},
    )
    fb_content = pipeline.fetch_story_content(
        {"url": "https://github.com/org/fallback-repo", "summary": "short"}
    )
    assert "Fallback GitHub HTML readme content" in fb_content

    # 1c. Thin (<400 chars) tool_web_fetch upgrades via agent_reach_client.read_url
    read_url_mock = MagicMock(
        return_value={
            "title": "Anthropic Engineering",
            "url": "https://www.anthropic.com/news/test",
            "text": "Full architectural deep-dive from Jina Reader with 42% latency reduction. " * 12,
        }
    )
    monkeypatch.setattr(pipeline, "tool_web_fetch", lambda u: {"status": 200, "content": "Short snippet"})
    monkeypatch.setattr(pipeline.agent_reach_client, "read_url", read_url_mock)

    upgraded = pipeline.fetch_story_content(
        {"url": "https://www.anthropic.com/news/test", "summary": "Short summary"}
    )
    read_url_mock.assert_called_once()
    assert "42% latency reduction" in upgraded

    # 1d. Failed/HTTP-blocked tool_web_fetch upgrades via agent_reach_client.read_url
    read_url_mock.reset_mock()
    monkeypatch.setattr(pipeline, "tool_web_fetch", lambda u: {"error": "HTTP 403", "content": ""})
    upgraded_403 = pipeline.fetch_story_content(
        {"url": "https://openai.com/news/blocked", "summary": "Short summary"}
    )
    read_url_mock.assert_called_once()
    assert "Full architectural deep-dive" in upgraded_403

    # 1e. Dense (>=400 chars) tool_web_fetch does NOT invoke agent_reach_client.read_url
    read_url_mock.reset_mock()
    long_html = "Verified SOTA systems benchmark breakdown. " * 20
    monkeypatch.setattr(pipeline, "tool_web_fetch", lambda u: {"status": 200, "content": long_html})
    direct = pipeline.fetch_story_content(
        {"url": "https://deepmind.google/blog/test", "summary": "Short"}
    )
    read_url_mock.assert_not_called()
    assert direct == long_html.strip()

    # 1f. ENABLE_AGENT_REACH=false skips agent_reach_client completely
    monkeypatch.setenv("ENABLE_AGENT_REACH", "false")
    read_url_mock.reset_mock()
    monkeypatch.setattr(pipeline, "tool_web_fetch", lambda u: {"status": 200, "content": "Only 250 chars " * 20})
    disabled_res = pipeline.fetch_story_content(
        {"url": "https://openai.com/news/disabled-reach", "summary": "Short"}
    )
    read_url_mock.assert_not_called()
    assert "Only 250 chars" in disabled_res

    # 1g. YouTube URLs are never fetched via agent_reach_client or tool_web_fetch
    monkeypatch.setenv("ENABLE_AGENT_REACH", "true")
    monkeypatch.setattr(pipeline, "tool_web_fetch", web_fetch_mock)
    web_fetch_mock.reset_mock()
    yt_res = pipeline.fetch_story_content(
        {"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "summary": "summary only"}
    )
    web_fetch_mock.assert_not_called()
    assert yt_res == "summary only"


def test_harvest_candidate_stories_github_optional_and_zero_youtube(monkeypatch):
    from src import pipeline

    monkeypatch.setenv("ENABLE_AGENT_REACH", "true")
    monkeypatch.setenv("ENABLE_SOURCE_ENGINE", "false")  # legacy path; no live network
    monkeypatch.setattr(pipeline, "FEED_SOURCES", [])
    monkeypatch.setattr(pipeline.agent_reach_client, "is_available", lambda: True)
    monkeypatch.setattr(
        pipeline.agent_reach_client,
        "search_github_ai",
        lambda q, limit=3: [
            {
                "title": "deepseek-ai/DeepSeek-V3",
                "url": "https://github.com/deepseek-ai/DeepSeek-V3",
                "text": "Open-weights MoE inference engine",
                "raw": {"stargazers_count": 50000, "language": "Python"},
            },
            {
                "title": "bad/youtube-link",
                "url": "https://youtube.com/watch?v=123",
                "text": "Should be excluded",
            },
        ],
    )

    cands = pipeline.harvest_candidate_stories()
    assert len(cands) == 1
    assert cands[0]["source_name"] == "Agent-Reach GitHub"
    assert cands[0]["tier"] == 2
    assert cands[0]["url"] == "https://github.com/deepseek-ai/DeepSeek-V3"
    assert "50,000 stars" in cands[0]["summary"]
    assert all("youtube" not in c["url"].lower() for c in cands)


def test_pipeline_style_routing_passes_style_to_decks(monkeypatch, tmp_path):
    from src import pipeline

    monkeypatch.setattr(pipeline, "DATABASE_PATH", str(tmp_path / "style_pipe.db"))
    story_slide = tmp_path / "story_1.png"
    story_slide.write_bytes(b"png")

    captured = {}

    def fake_story_gen(directive, output_prefix, style=None):
        captured["directive_style"] = directive.get("style")
        captured["kwarg_style"] = style
        return [str(story_slide)]

    monkeypatch.setattr(pipeline, "generate_story_slides", fake_story_gen)
    monkeypatch.setattr(
        pipeline,
        "tool_upload_media_to_r2",
        lambda path, key: {"status": "success", "media_url": f"https://cdn.example/{key}"},
    )

    url = pipeline.stage_rendered_asset({"format": "story", "title": "Test Story", "style": "cyberpunk"})
    assert url.startswith("https://cdn.example/")
    assert captured["directive_style"] == "cyberpunk"
    assert captured["kwarg_style"] == "cyberpunk"


# ------------------------------------------------------------------------------
# 2. SwarmCoordinator & EditorialAgent style_rotator
# ------------------------------------------------------------------------------


def test_swarm_coordinator_registers_community_and_insights_and_editorial_rotates(monkeypatch, tmp_path):
    from src.agents.swarm_coordinator import SwarmCoordinator
    from src.agents.base_agent import AgentState
    from src import pipeline

    db_path = tmp_path / "swarm.db"
    _init_full_test_db(db_path)

    coordinator = SwarmCoordinator()
    status = coordinator.get_swarm_status()

    for key in ("ingestion", "editorial", "quality", "distribution", "community", "insights"):
        assert key in status
        assert status[key]["state"] == AgentState.IDLE

    assert coordinator.community_agent.name == "CommunityManagerAgent"
    assert coordinator.insights_agent.name == "InsightsAgent"

    # Verify EditorialAgent rotates styles via style_rotator without repeating last 2 styles
    monkeypatch.setattr(
        pipeline,
        "curate_and_rank_stories",
        lambda cands: [
            {
                "tier": 1,
                "source_name": "Test Lab",
                "headline": "DeepSeek Open-Source Weights Release",
                "url": "https://huggingface.co/deepseek-ai/test",
                "summary": "MoE release",
                "curation_scores": {"total": 34},
            }
        ],
    )
    monkeypatch.setattr(pipeline, "fetch_story_content", lambda c: "MoE release details " * 30)
    monkeypatch.setattr(
        pipeline,
        "generate_canonical_script",
        lambda c, content, format_target="reel": {
            "title": "DeepSeek MoE Release",
            "core_hook": "MoE architecture cuts KV-cache 40%.",
            "technical_mechanism": "Sparse routing activates 37B params.",
            "engineering_implication": "Runs on 8xH100 nodes.",
            "benchmark_or_proof": "40% memory reduction.",
            "forward_question": "MoE or dense for your stack?",
        },
    )
    monkeypatch.setattr(
        "src.semantic_memory.SemanticMemoryEngine.check_semantic_collision",
        lambda self, h, threshold=0.75: (False, None),
    )

    styles_seen = []
    for _ in range(4):
        res = coordinator.editorial_agent.execute(
            {
                "candidates": [{"headline": "DeepSeek", "url": "https://huggingface.co/deepseek-ai/test"}],
                "target_format": "reel",
                "platform": "instagram",
                "db_path": db_path,
                "dry_run": False,
            }
        )
        assert res["status"] == "success"
        styles_seen.append(res["data"]["style"])
        assert res["data"]["brief"]["style"] == res["data"]["style"]

    assert len(set(styles_seen[:3])) == 3

    # dry_run=True must NOT insert into style_history
    with sqlite3.connect(db_path) as conn:
        before_cnt = conn.execute("SELECT COUNT(*) FROM style_history").fetchone()[0]
    dry_res = coordinator.editorial_agent.execute(
        {
            "candidates": [{"headline": "DeepSeek", "url": "https://huggingface.co/deepseek-ai/test"}],
            "target_format": "reel",
            "platform": "instagram",
            "db_path": db_path,
            "dry_run": True,
        }
    )
    assert dry_res["status"] == "success"
    with sqlite3.connect(db_path) as conn:
        after_cnt = conn.execute("SELECT COUNT(*) FROM style_history").fetchone()[0]
    assert after_cnt == before_cnt

    # Verify CommunityManagerAgent & InsightsAgent execute cleanly in simulate mode
    monkeypatch.setenv("PUBLISH_MODE", "simulate")
    comm_res = coordinator.community_agent.execute({"db_path": db_path, "send_cards": False})
    assert comm_res["status"] == "success"
    assert comm_res["data"]["mode"] == "telegram_approval"

    ins_res = coordinator.insights_agent.execute(
        {"db_path": db_path, "publish_mode": "simulate", "run_repair": False}
    )
    assert ins_res["status"] == "success"
    assert ins_res["data"]["insights"]["status"] == "skipped"


# ------------------------------------------------------------------------------
# 3. Repair Engine: winning_patterns + community edit/discard lessons
# ------------------------------------------------------------------------------


def test_repair_engine_stores_winning_patterns_and_community_lessons(tmp_path):
    from src.repair_engine import run_repair_cycle, load_learning_memory

    db_path = tmp_path / "repair_real.db"
    mem_path = tmp_path / "learning_memory.json"
    _init_full_test_db(db_path)

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO posts (
                id, source_url, headline, format_type, hook_narration,
                body_narration, call_to_action, post_payload, publish_status
            ) VALUES (
                1, 'https://openai.com/news/flash-kv', 'FlashKV Cuts VRAM 48%',
                'reel', 'FlashKV cuts inference VRAM 48% on H100.',
                'Quantized KV-cache architecture achieves higher throughput.',
                'Dense or MoE in production?',
                ?, 'published'
            )
            """,
            (json.dumps({"brief": {"style": "cyberpunk"}}),),
        )
        # Real viral post_metrics row
        conn.execute(
            """
            INSERT INTO post_metrics (
                post_id, platform, remote_id, collected_at,
                views, likes, comments, shares, saves, reach,
                avg_watch_sec, posted_hour_utc, weekday, style,
                format_type, data_source
            ) VALUES (
                1, 'instagram', 'ig_123', '2026-11-29T12:00:00Z',
                12000, 720, 95, 140, 210, 11000,
                18.5, 14, 2, 'cyberpunk', 'reel', 'real'
            )
            """
        )
        # Human edited reply & human discarded reply in community_inbox
        conn.execute(
            """
            INSERT INTO community_inbox (
                post_id, platform, remote_post_id, comment_id,
                author, comment_text, intent, is_spam,
                draft_reply, final_reply, status, decided_at
            ) VALUES
            (
                1, 'instagram', 'ig_123', 'c_edit_1',
                'dev_alex', 'Does FlashKV support FP8?', 'QUESTION', 0,
                'Great question! In our @Eraof_Ai coverage we explain all the extensive details of FlashKV and more benchmarks.',
                'Yes — FlashKV supports FP8 KV-cache out of the box via @Eraof_Ai.',
                'edited', '2026-11-29T12:10:00Z'
            ),
            (
                1, 'threads', 'th_123', 'c_disc_1',
                'spam_bot', 'Buy 100x crypto airdrop link in bio', 'SPAM', 1,
                '', '', 'discarded', '2026-11-29T12:11:00Z'
            )
            """
        )
        conn.commit()

    res = run_repair_cycle(db_path=db_path, memory_file=mem_path)
    assert res["status"] == "success"
    assert res["real_metrics_posts"] == 1
    assert res["viral_count"] == 1
    assert res["winning_patterns_count"] >= 2
    assert res["community_lessons_ingested"] == 2

    saved = load_learning_memory(memory_file=mem_path)
    assert any(p.get("style") == "cyberpunk" and p.get("data_source") == "real" for p in saved["winning_patterns"])
    assert any(p.get("type") == "winning_post" and p.get("hook_structure") == "metric_led" for p in saved["winning_patterns"])
    assert len(saved["community_lessons"]) == 2
    assert any(r.get("category") == "community" for r in saved["active_rules"])

    # Re-running cycle must be idempotent (no duplicate lessons or rules)
    res2 = run_repair_cycle(db_path=db_path, memory_file=mem_path)
    assert res2["community_lessons_ingested"] == 0
    assert res2["total_community_lessons"] == 2
    assert res2["total_active_rules"] == res["total_active_rules"]


# ------------------------------------------------------------------------------
# 4. Webhook Server: Telegram reply:* callbacks, edit-reply messages, sidecar
# ------------------------------------------------------------------------------


def test_webhook_server_routes_reply_callbacks_and_edit_messages(monkeypatch, tmp_path):
    from src import webhook_server

    db_path = tmp_path / "webhook_reply.db"
    _init_full_test_db(db_path)
    monkeypatch.setenv("DATABASE_PATH", str(db_path))
    monkeypatch.setenv("PUBLISH_MODE", "simulate")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "test-webhook-secret")
    monkeypatch.setenv("TELEGRAM_ADMIN_IDS", "9999")
    tg_headers = {"X-Telegram-Bot-Api-Secret-Token": "test-webhook-secret"}

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO community_inbox (
                id, post_id, platform, remote_post_id, comment_id,
                author, comment_text, intent, draft_reply, status, tg_message_id
            ) VALUES
            (1, 10, 'instagram', 'ig_post_10', 'cmt_1', 'alice', 'How fast is vLLM?', 'QUESTION', 'vLLM cuts latency with PagedAttention via @Eraof_Ai.', 'pending', 501),
            (2, 10, 'threads', 'th_post_10', 'cmt_2', 'bob', 'Link to paper?', 'QUESTION', 'Draft link reply from @Eraof_Ai.', 'pending', 502)
            """
        )
        conn.commit()

    client = TestClient(webhook_server.app)

    # 1. reply:send:1 via POST /api/telegram/webhook
    resp_send = client.post(
        "/api/telegram/webhook",
        headers=tg_headers,
        json={
            "callback_query": {
                "id": "cb_1",
                "from": {"first_name": "Bashar"},
                "message": {"message_id": 501, "chat": {"id": 9999}},
                "data": "reply:send:1",
            }
        },
    )
    assert resp_send.status_code == 200
    body_send = resp_send.json()
    assert body_send["ok"] is True
    assert body_send["reply_callback"]["ok"] is True
    assert body_send["reply_callback"]["status"] == "sent"

    # 2. reply:edit:2 via POST /api/telegram/webhook -> sets awaiting_edit
    resp_edit = client.post(
        "/api/telegram/webhook",
        headers=tg_headers,
        json={
            "callback_query": {
                "id": "cb_2",
                "from": {"first_name": "Bashar"},
                "message": {"message_id": 502, "chat": {"id": 9999}},
                "data": "reply:edit:2",
            }
        },
    )
    assert resp_edit.status_code == 200
    assert resp_edit.json()["reply_callback"]["status"] == "awaiting_edit"

    # 3. User replies to Telegram card 502 with custom text (even if it includes a URL!)
    resp_msg = client.post(
        "/api/telegram/webhook",
        headers=tg_headers,
        json={
            "message": {
                "message_id": 601,
                "chat": {"id": 9999},
                "from": {"first_name": "Bashar"},
                "reply_to_message": {"message_id": 502},
                "text": "Here is the benchmark paper via @Eraof_Ai: https://arxiv.org/abs/2501.00001",
            }
        },
    )
    assert resp_msg.status_code == 200
    body_msg = resp_msg.json()
    assert body_msg["ok"] is True
    assert body_msg["reply_edit"]["ok"] is True
    assert body_msg["reply_edit"]["status"] == "edited"

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        r1 = conn.execute("SELECT status, final_reply FROM community_inbox WHERE id = 1").fetchone()
        r2 = conn.execute("SELECT status, final_reply FROM community_inbox WHERE id = 2").fetchone()
        assert r1["status"] == "sent"
        assert "@Eraof_Ai" in r1["final_reply"]
        assert r2["status"] == "edited"
        assert "arxiv.org/abs/2501.00001" in r2["final_reply"]


def test_webhook_sidecar_chrono_gating_engage_and_insights(monkeypatch):
    from src import webhook_server, pipeline, chrono_optimizer, community_engine, telegram_reply_gate, insights_collector, repair_engine, r2_storage

    now_ts = datetime(2026, 11, 29, 15, 0, tzinfo=timezone.utc).timestamp()

    # Chrono defers when not in peak window & interval elapsed (< max_defer)
    monkeypatch.setenv("ENABLE_CHRONO_SCHEDULER", "true")
    monkeypatch.setenv("ENABLED_PLATFORMS", "instagram")
    monkeypatch.setattr(chrono_optimizer, "is_peak_window", lambda p, format_type="reel", now=None: False)
    monkeypatch.setattr(
        chrono_optimizer,
        "next_slot",
        lambda p, format_type="reel", now=None: datetime(2026, 11, 29, 17, 0, tzinfo=timezone.utc),
    )

    allowed, reason = webhook_server._chrono_gate_allows("post", now_ts, now_ts - 3700, 60)
    assert allowed is False
    assert reason.startswith("deferred_until_")

    # Chrono allows when in peak window
    monkeypatch.setattr(chrono_optimizer, "is_peak_window", lambda p, format_type="reel", now=None: True)
    allowed_peak, reason_peak = webhook_server._chrono_gate_allows("post", now_ts, now_ts - 3700, 60)
    assert allowed_peak is True
    assert reason_peak == "peak_window"

    # Minimum interval safety prevents rapid re-fire even in peak window
    allowed_fast, reason_fast = webhook_server._chrono_gate_allows("post", now_ts, now_ts - 30, 60)
    assert allowed_fast is False
    assert reason_fast == "interval_not_elapsed"

    # Full run_sidecar_tick invokes community ingest + cards + insights + repair + sync_state_to_cloud
    calls = []
    monkeypatch.setattr(pipeline, "execute_broadcast_cycle", lambda target_format=None: calls.append(("broadcast", target_format)) or {"post_id": 1})
    monkeypatch.setattr(community_engine, "ingest_and_queue_comments", lambda allow_simulated=False: calls.append(("ingest", allow_simulated)) or {"queued": 1})
    monkeypatch.setattr(telegram_reply_gate, "send_pending_reply_cards", lambda: calls.append(("cards", True)) or [])
    monkeypatch.setattr(insights_collector, "collect_recent_insights", lambda: calls.append(("insights", True)) or {"status": "ok"})
    monkeypatch.setattr(repair_engine, "run_repair_cycle", lambda: calls.append(("repair", True)) or {"status": "success"})
    monkeypatch.setattr(r2_storage, "sync_state_to_cloud", lambda: calls.append(("sync", True)) or {"seed_synced": True})

    monkeypatch.setattr(webhook_server, "last_story_time", now_ts - 2000)
    monkeypatch.setattr(webhook_server, "last_reel_time", now_ts - 2000)
    monkeypatch.setattr(webhook_server, "last_post_time", now_ts - 4000)
    monkeypatch.setattr(webhook_server, "last_engage_time", now_ts - 1000)
    monkeypatch.setattr(webhook_server, "last_insights_time", now_ts - 22000)

    webhook_server.run_sidecar_tick(now=now_ts)

    assert ("broadcast", "story") in calls
    assert ("broadcast", "reel") in calls
    assert ("broadcast", "post") in calls
    assert ("ingest", False) in calls
    assert ("cards", True) in calls
    assert ("insights", True) in calls
    assert ("repair", True) in calls
    assert ("sync", True) in calls


# ------------------------------------------------------------------------------
# 5. manage.py CLI Subcommands & config/.env.example Invariants
# ------------------------------------------------------------------------------


def _run_manage(*args: str, env_overrides=None) -> subprocess.CompletedProcess:
    import os

    env = os.environ.copy()
    env["PUBLISH_MODE"] = "simulate"
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        [sys.executable, str(ROOT_DIR / "manage.py"), *args],
        cwd=str(ROOT_DIR),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_manage_cli_subcommands_and_zero_youtube_rejection(monkeypatch, capsys, tmp_path):
    import manage
    from src import agent_reach_client, platform_connect

    # 1. connect --check (mocked HTTP-free check_all via manage.main)
    monkeypatch.setattr(
        platform_connect,
        "check_all",
        lambda live_ping=True: {
            "facebook": {"configured": False, "valid": False, "mode": "simulated", "account_name": None, "expires_at": None, "note": "Unconfigured"},
            "instagram": {"configured": False, "valid": False, "mode": "simulated", "account_name": None, "expires_at": None, "note": "Unconfigured"},
            "threads": {"configured": False, "valid": False, "mode": "simulated", "account_name": None, "expires_at": None, "note": "Unconfigured"},
            "tiktok": {"configured": False, "valid": False, "mode": "simulated", "account_name": None, "expires_at": None, "note": "Unconfigured"},
            "x": {"configured": False, "valid": False, "mode": "simulated", "account_name": None, "expires_at": None, "note": "Unconfigured"},
            "telegram": {"configured": False, "valid": False, "mode": "simulated", "account_name": None, "expires_at": None, "note": "Unconfigured"},
            "gemini": {"configured": False, "valid": False, "mode": "simulated", "account_name": None, "expires_at": None, "note": "Unconfigured"},
            "agent_reach": {"configured": True, "valid": True, "mode": "live", "account_name": "web,github", "expires_at": None, "note": "Available"},
            "freevideo": {"configured": False, "valid": False, "mode": "optional_offline", "account_name": None, "expires_at": None, "note": "Optional offline"},
        },
    )
    rc_conn = manage.main(["connect", "--check"])
    assert rc_conn == 0
    out_conn = capsys.readouterr().out
    assert "Platform" in out_conn
    assert "agent_reach" in out_conn
    assert "youtube" not in out_conn.lower()

    # 2. insights --heatmap instagram
    proc_hm = _run_manage("insights", "--heatmap", "instagram")
    assert proc_hm.returncode == 0, proc_hm.stderr
    assert "Chrono Optimizer Heatmap: INSTAGRAM" in proc_hm.stdout
    assert "UTC+8" in proc_hm.stdout

    # 3. styles --stats
    proc_styles = _run_manage("styles", "--stats")
    assert proc_styles.returncode == 0, proc_styles.stderr
    assert "STYLE" in proc_styles.stdout
    assert "keynote" in proc_styles.stdout

    # 4. doctor
    proc_doc = _run_manage("doctor")
    assert proc_doc.returncode == 0, proc_doc.stderr
    assert "DIAGNOSTIC HEALTH CHECK (DOCTOR)" in proc_doc.stdout
    assert "FreeVideo Remote GPU Client" in proc_doc.stdout
    assert "youtube" not in proc_doc.stdout.lower()

    # 5. research (mocked via manage.main)
    monkeypatch.setattr(
        agent_reach_client,
        "research_topic",
        lambda topic, limit=5: {
            "query": topic,
            "web_results": [{"title": "Article", "url": "https://example.com"}],
            "github_results": [],
            "total_results": 1,
            "available": True,
        },
    )
    rc_res = manage.main(["research", "FlashAttention", "--limit", "2"])
    assert rc_res == 0
    out_res = capsys.readouterr().out
    assert '"query": "FlashAttention"' in out_res

    # 6. YouTube rejection across CLI commands
    proc_bad_conn = _run_manage("connect", "--platform", "youtube")
    assert proc_bad_conn.returncode != 0

    proc_bad_hm = _run_manage("insights", "--heatmap", "youtube")
    assert proc_bad_hm.returncode != 0

    proc_bad_res = _run_manage("research", "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert proc_bad_res.returncode != 0


def test_env_example_phase2_invariants():
    env_example = (ROOT_DIR / "config" / ".env.example").read_text(encoding="utf-8")
    assert "youtube" not in env_example.lower()
    assert "ENABLED_PLATFORMS=facebook,instagram,threads,tiktok,x" in env_example
    assert "COMMUNITY_MODE=telegram_approval" in env_example
    assert "ENABLE_CHRONO_SCHEDULER=true" in env_example
    assert "X_API_KEY=" in env_example
    assert "X_API_SECRET=" in env_example
    assert "X_ACCESS_TOKEN=" in env_example
    assert "X_ACCESS_TOKEN_SECRET=" in env_example
    assert "X_BEARER_TOKEN=" in env_example
    assert "ENABLE_AGENT_REACH=true" in env_example
    assert "AGENT_REACH_ALLOWED_CHANNELS=web,github" in env_example
    assert "AGENT_REACH_TIMEOUT_SEC=25" in env_example
    assert "\nFREEVIDEO_URL=\n" in env_example
    assert "\nFREEVIDEO_TOKEN=" in env_example
    # Confirm FREEVIDEO_URL and FREEVIDEO_TOKEN are explicitly empty
    for key in ("FREEVIDEO_URL", "FREEVIDEO_TOKEN"):
        matching = [line.strip() for line in env_example.splitlines() if line.strip().startswith(f"{key}=")]
        assert matching == [f"{key}="]
