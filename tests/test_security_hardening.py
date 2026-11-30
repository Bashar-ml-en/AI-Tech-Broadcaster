"""
Security hardening tests for the FastAPI control plane and Telegram bot surface.

Covers:
- ADMIN_API_KEY gate on mutating/control endpoints (fail closed when unset)
- Telegram webhook X-Telegram-Bot-Api-Secret-Token verification
- TELEGRAM_ADMIN_IDS allowlist for commands, URL submissions and button callbacks
- /api/lock/clear refusing to unlink an actively held fcntl cycle lock
- No hard-coded HMAC fallback secret
"""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src import webhook_server
from src.community_engine import ensure_community_schema

ADMIN_KEY = "unit-test-admin-key-0123456789"
WEBHOOK_SECRET = "unit-test-webhook-secret_abc"
ADMIN_TG_ID = 424242
OUTSIDER_TG_ID = 13371337


@pytest.fixture
def client():
    return TestClient(webhook_server.app)


@pytest.fixture(autouse=True)
def _security_env(monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", ADMIN_KEY)
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", WEBHOOK_SECRET)
    monkeypatch.setenv("TELEGRAM_ADMIN_IDS", str(ADMIN_TG_ID))
    # Never talk to the real Telegram API from these tests.
    monkeypatch.setattr(webhook_server, "TELEGRAM_BOT_TOKEN", "")


@pytest.fixture
def no_side_effects(monkeypatch):
    """Replace the broadcast cycle and background threads with recorders."""
    from src import pipeline

    calls = {"cycles": [], "threads": []}

    def fake_cycle(target_format=None, **kwargs):
        calls["cycles"].append(target_format)
        return None

    class FakeThread:
        def __init__(self, target=None, daemon=None, **kwargs):
            self._target = target
            calls["threads"].append(target)

        def start(self):
            pass

    monkeypatch.setattr(pipeline, "execute_broadcast_cycle", fake_cycle)
    monkeypatch.setattr(webhook_server.threading, "Thread", FakeThread)
    return calls


PROTECTED = [
    ("post", "/api/platforms/configure", {"json": {"platform": "telegram", "credentials": {"x": "y"}}}),
    ("post", "/api/mcp/execute", {"json": {"tool": "clear_cycle_lock"}}),
    ("post", "/api/broadcast/trigger", {"json": {"format": "reel"}}),
    ("post", "/api/scan", {}),
    ("post", "/api/lock/clear", {}),
    ("put", "/api/posts/1", {"json": {"headline": "pwned"}}),
    ("post", "/api/posts/1/approve", {}),
    ("post", "/api/sidecar/toggle", {}),
    ("post", "/api/cron/story", {}),
    ("get", "/api/cron/reel", {}),
    ("get", "/api/cron/post/", {}),
    ("get", "/api/platforms/meta/diagnose", {}),
    ("get", "/api/platforms/tiktok/diagnose", {}),
    ("get", "/api/logs", {}),
    ("get", "/api/posts/1/verify-social", {}),
]


# ---------------------------------------------------------------------------
# 1. Admin API key gate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("method,path,kwargs", PROTECTED)
def test_protected_endpoint_without_key_is_401(client, no_side_effects, method, path, kwargs):
    resp = getattr(client, method)(path, **kwargs)
    assert resp.status_code == 401
    assert no_side_effects["cycles"] == [] and no_side_effects["threads"] == []


@pytest.mark.parametrize("method,path,kwargs", PROTECTED)
def test_protected_endpoint_with_wrong_key_is_401(client, no_side_effects, method, path, kwargs):
    resp = getattr(client, method)(path, headers={"Authorization": "Bearer nope"}, **kwargs)
    assert resp.status_code == 401
    resp = getattr(client, method)(path, headers={"X-API-Key": ADMIN_KEY + "x"}, **kwargs)
    assert resp.status_code == 401


@pytest.mark.parametrize("method,path,kwargs", PROTECTED)
def test_protected_endpoint_fails_closed_when_key_unset(client, monkeypatch, no_side_effects, method, path, kwargs):
    monkeypatch.delenv("ADMIN_API_KEY", raising=False)
    # Even a request that "guesses" an empty bearer must not get through.
    resp = getattr(client, method)(path, headers={"Authorization": "Bearer "}, **kwargs)
    assert resp.status_code == 503


def test_cron_with_bearer_key_runs_cycle(client, no_side_effects, monkeypatch):
    monkeypatch.setenv("ALLOW_REMOTE_CRON", "true")  # remote cron is opt-in (single scheduler)
    resp = client.post("/api/cron/story", headers={"Authorization": f"Bearer {ADMIN_KEY}"})
    assert resp.status_code == 200
    assert resp.json()["target_format"] == "story"
    # Background task executes synchronously inside TestClient with the mocked pipeline.
    assert no_side_effects["cycles"] == ["story"]


def test_configure_with_x_api_key_allowed(client, monkeypatch):
    from src import publishing_subagent

    seen = {}

    def fake_configure(self, platform, credentials):
        seen["platform"] = platform
        return {"status": "configured", "platform": platform}

    monkeypatch.setattr(
        publishing_subagent.PublishingSubagentOrchestrator, "configure_platform_credentials", fake_configure
    )
    resp = client.post(
        "/api/platforms/configure",
        json={"platform": "telegram", "credentials": {"TELEGRAM_BOT_TOKEN": "x"}},
        headers={"X-API-Key": ADMIN_KEY},
    )
    assert resp.status_code == 200
    assert seen["platform"] == "telegram"


def test_mcp_execute_with_key_allowed(client):
    resp = client.post(
        "/api/mcp/execute",
        json={"tool": "query_posts", "params": {"limit": 1}},
        headers={"X-API-Key": ADMIN_KEY},
    )
    assert resp.status_code == 200
    assert resp.json()["jsonrpc"] == "2.0"


def test_read_only_pages_stay_open(client):
    assert client.get("/health").status_code == 200
    assert client.get("/api/status").status_code == 200
    dash = client.get("/")
    assert dash.status_code == 200
    assert "aegis_admin_api_key" in dash.text  # fetch shim attaches the key for dashboard actions


def test_posts_listing_hides_hmac_tokens(client):
    resp = client.get("/api/posts")
    assert resp.status_code == 200
    assert all("verification_token" not in p for p in resp.json())


def test_tiktok_callback_escapes_error_html(client):
    resp = client.get("/api/auth/tiktok/callback", params={"error_description": "<script>alert(1)</script>"})
    assert resp.status_code == 400
    assert "<script>alert(1)</script>" not in resp.text
    assert "&lt;script&gt;" in resp.text


def test_log_redaction():
    line = "HTTP Request: POST https://api.telegram.org/bot123456789:AAHfakefakefakefakefakefakefake12/sendMessage"
    red = webhook_server._redact_secrets(line)
    assert "AAHfakefake" not in red
    assert "access_token=<redacted>" in webhook_server._redact_secrets("GET /x?access_token=abcdef123")


# ---------------------------------------------------------------------------
# 2. Telegram webhook secret header
# ---------------------------------------------------------------------------


def test_telegram_webhook_missing_secret_header_rejected(client, no_side_effects):
    resp = client.post("/api/telegram/webhook", json={"message": {"chat": {"id": ADMIN_TG_ID}, "text": "/now"}})
    assert resp.status_code == 401
    assert no_side_effects["threads"] == []


def test_telegram_webhook_bad_secret_rejected(client, no_side_effects):
    resp = client.post(
        "/api/telegram/webhook",
        json={"message": {"chat": {"id": ADMIN_TG_ID}, "text": "/now"}},
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
    )
    assert resp.status_code == 401
    assert no_side_effects["threads"] == []


def test_telegram_webhook_does_not_accept_admin_api_key_instead(client):
    resp = client.post("/api/telegram/webhook", json={}, headers={"X-API-Key": ADMIN_KEY})
    assert resp.status_code == 401


def test_telegram_webhook_fails_closed_without_configured_secret(client, monkeypatch):
    monkeypatch.delenv("TELEGRAM_WEBHOOK_SECRET", raising=False)
    resp = client.post("/api/telegram/webhook", json={}, headers={"X-Telegram-Bot-Api-Secret-Token": ""})
    assert resp.status_code == 503


def test_telegram_webhook_valid_secret_admin_command(client, no_side_effects):
    resp = client.post(
        "/api/telegram/webhook",
        json={"message": {"chat": {"id": ADMIN_TG_ID}, "from": {"id": ADMIN_TG_ID}, "text": "/now"}},
        headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert len(no_side_effects["threads"]) == 1  # admin may trigger broadcasts


# ---------------------------------------------------------------------------
# 3. Telegram admin allowlist (webhook + long-polling share these handlers)
# ---------------------------------------------------------------------------


def test_non_admin_webhook_command_ignored(client, no_side_effects):
    resp = client.post(
        "/api/telegram/webhook",
        json={"message": {"chat": {"id": OUTSIDER_TG_ID}, "from": {"id": OUTSIDER_TG_ID}, "text": "/now"}},
        headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
    )
    assert resp.status_code == 200
    assert no_side_effects["threads"] == []
    assert no_side_effects["cycles"] == []


@pytest.mark.parametrize("text", ["/now", "/reel", "/status", "https://openai.com/index/some-news"])
def test_non_admin_polling_message_ignored(monkeypatch, no_side_effects, text):
    sent = []
    monkeypatch.setattr(webhook_server.httpx, "post", lambda *a, **k: sent.append((a, k)))
    monkeypatch.setattr(webhook_server, "TELEGRAM_BOT_TOKEN", "123:fake")
    res = webhook_server.process_telegram_message(
        {"chat": {"id": OUTSIDER_TG_ID}, "from": {"id": OUTSIDER_TG_ID, "first_name": "Eve"}, "text": text}
    )
    assert res is None
    assert sent == []
    assert no_side_effects["threads"] == []


def test_admin_ids_default_to_chat_id(monkeypatch, no_side_effects):
    monkeypatch.delenv("TELEGRAM_ADMIN_IDS", raising=False)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "777")
    webhook_server.process_telegram_message({"chat": {"id": 777}, "text": "/now"})
    assert len(no_side_effects["threads"]) == 1
    webhook_server.process_telegram_message({"chat": {"id": 778}, "from": {"id": 778}, "text": "/now"})
    assert len(no_side_effects["threads"]) == 1


def test_no_admin_ids_configured_rejects_everyone(monkeypatch, no_side_effects):
    monkeypatch.setenv("TELEGRAM_ADMIN_IDS", "")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "")
    webhook_server.process_telegram_message({"chat": {"id": ADMIN_TG_ID}, "text": "/now"})
    assert no_side_effects["threads"] == []


def test_non_admin_approve_callback_rejected():
    res = webhook_server.process_telegram_callback(
        {
            "id": "cb",
            "from": {"id": OUTSIDER_TG_ID},
            "message": {"message_id": 5, "chat": {"id": OUTSIDER_TG_ID}},
            "data": "approve:deadbeef:1",
        }
    )
    assert res["error"] == "UNAUTHORIZED"


def _seed_reply(db_path: Path) -> int:
    ensure_community_schema(db_path)
    with sqlite3.connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO community_inbox (
                post_id, platform, remote_post_id, comment_id, author, comment_text,
                intent, draft_reply, status, tg_message_id
            ) VALUES (1, 'instagram', 'rp', 'c1', 'eve', 'hi', 'QUESTION', 'Hi from @Eraof_Ai.', 'pending', 900)
            """
        )
        conn.commit()
        return int(cur.lastrowid)


def test_reply_callback_from_non_admin_rejected(tmp_path, monkeypatch):
    from src import telegram_reply_gate

    db_path = tmp_path / "inbox.db"
    inbox_id = _seed_reply(db_path)

    def boom(**kwargs):
        raise AssertionError("post_reply must not be called for non-admin callbacks")

    monkeypatch.setattr(telegram_reply_gate, "post_reply", boom)
    res = telegram_reply_gate.handle_reply_callback(
        {
            "id": "cb",
            "from": {"id": OUTSIDER_TG_ID},
            "message": {"message_id": 900, "chat": {"id": OUTSIDER_TG_ID}},
            "data": f"reply:send:{inbox_id}",
        },
        db_path=db_path,
    )
    assert res["ok"] is False and res["error"] == "UNAUTHORIZED"
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT status FROM community_inbox WHERE id = ?", (inbox_id,)).fetchone()[0] == "pending"


def test_reply_callback_via_webhook_from_non_admin_rejected(client, tmp_path, monkeypatch):
    from src import telegram_reply_gate

    monkeypatch.setattr(
        telegram_reply_gate, "post_reply", lambda **k: (_ for _ in ()).throw(AssertionError("must not send"))
    )
    resp = client.post(
        "/api/telegram/webhook",
        json={
            "callback_query": {
                "id": "cb",
                "from": {"id": OUTSIDER_TG_ID},
                "message": {"message_id": 900, "chat": {"id": OUTSIDER_TG_ID}},
                "data": "reply:send:1",
            }
        },
        headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
    )
    assert resp.status_code == 200
    assert resp.json()["reply_callback"]["error"] == "UNAUTHORIZED"


def test_reply_edit_message_from_non_admin_ignored(tmp_path, monkeypatch):
    from src import telegram_reply_gate

    db_path = tmp_path / "inbox.db"
    inbox_id = _seed_reply(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE community_inbox SET status = 'awaiting_edit' WHERE id = ?", (inbox_id,))
        conn.commit()
    monkeypatch.setattr(
        telegram_reply_gate, "post_reply", lambda **k: (_ for _ in ()).throw(AssertionError("must not send"))
    )
    res = telegram_reply_gate.handle_reply_edit_message(
        {
            "message_id": 1,
            "chat": {"id": OUTSIDER_TG_ID},
            "from": {"id": OUTSIDER_TG_ID},
            "reply_to_message": {"message_id": 900},
            "text": "attacker text",
        },
        db_path=db_path,
    )
    assert res is None
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT status FROM community_inbox WHERE id = ?", (inbox_id,)).fetchone()[0] == "awaiting_edit"


# ---------------------------------------------------------------------------
# 4. Cycle lock clearing
# ---------------------------------------------------------------------------


def test_lock_clear_refused_while_held(client, tmp_path, monkeypatch, no_side_effects):
    lock_path = tmp_path / ".cycle.lock"
    monkeypatch.setattr(webhook_server, "CYCLE_LOCK_PATH", lock_path)
    auth = {"X-API-Key": ADMIN_KEY}

    holder = open(lock_path, "a+")
    fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        resp = client.post("/api/lock/clear", headers=auth)
        assert resp.status_code == 409
        assert lock_path.exists()

        forced = client.post("/api/broadcast/trigger", json={"format": "reel", "force": True}, headers=auth)
        assert forced.status_code == 409
        assert lock_path.exists()
        assert no_side_effects["threads"] == []
    finally:
        fcntl.flock(holder, fcntl.LOCK_UN)
        holder.close()

    resp = client.post("/api/lock/clear", headers=auth)
    assert resp.status_code == 200
    assert resp.json()["status"] == "cleared"
    assert not lock_path.exists()
    assert client.post("/api/lock/clear", headers=auth).json()["status"] == "not_found"


# ---------------------------------------------------------------------------
# 5. HMAC secret has no hard-coded fallback
# ---------------------------------------------------------------------------


def test_hmac_without_env_uses_random_secret_not_literal(monkeypatch):
    monkeypatch.delenv("TELEGRAM_WEBHOOK_SECRET", raising=False)
    monkeypatch.setattr(webhook_server, "_EPHEMERAL_HMAC_SECRET", None)
    token = webhook_server.generate_hmac_token("https://example.com/a", 7)
    legacy = hmac.new(
        b"_".join((b"antigravity", b"hitl", b"cryptographic", b"hmac", b"secret", b"2026")), b"https://example.com/a:7", hashlib.sha256
    ).hexdigest()[:24]
    assert token != legacy
    assert webhook_server.verify_hmac_token("https://example.com/a", 7, token)
    assert not webhook_server.verify_hmac_token("https://example.com/a", 8, token)


def test_hmac_uses_configured_secret(monkeypatch):
    expected = hmac.new(WEBHOOK_SECRET.encode(), b"u:3", hashlib.sha256).hexdigest()[:24]
    assert webhook_server.generate_hmac_token("u", 3) == expected


def test_route_classifier_exempts_only_telegram_webhook():
    assert webhook_server._route_requires_admin("POST", "/api/telegram/webhook") is False
    assert webhook_server._route_requires_admin("POST", "/api/anything-new") is True
    assert webhook_server._route_requires_admin("DELETE", "/api/posts/1") is True
    assert webhook_server._route_requires_admin("GET", "/api/status") is False
