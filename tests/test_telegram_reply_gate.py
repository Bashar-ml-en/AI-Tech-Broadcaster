"""
Unit tests for `src/telegram_reply_gate.py`.

Covers:
- `send_pending_reply_cards`: normal/VIP inline buttons (`reply:send:<id>`, `reply:edit:<id>`,
  `reply:discard:<id>`), SPAM card warning (`⚠️ FLAGGED AS SPAM (not auto-deleted)`) with
  `[❌ Discard / Ignore]`, priority ordering, `tg_message_id` persistence, idempotency
- `handle_reply_callback`: `reply:send:<id>`, `reply:edit:<id>`, `reply:discard:<id>`,
  double-click guard, brand-voice anti-impersonation guard, non-reply callback passthrough
- `handle_reply_edit_message`: `reply_to_message.message_id` correlation, `post_reply` dispatch,
  `status='edited'`, `final_reply` persistence, structured diff logging, and learning feedback
  export via `get_reply_edit_lessons()`
- Strict approval invariant: zero autonomous replies, zero auto-delete on spam
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from src.community_engine import ensure_community_schema, get_reply_edit_lessons
from src.telegram_reply_gate import (
    handle_reply_callback,
    handle_reply_edit_message,
    send_pending_reply_cards,
)


@pytest.fixture(autouse=True)
def _telegram_admin_allowlist(monkeypatch):
    """Callbacks/edits in these tests come from the operator chats used below."""
    monkeypatch.setenv("TELEGRAM_ADMIN_IDS", "999000111,1")


def _seed_inbox(db_path: Path, rows: list[dict]) -> list[int]:
    ensure_community_schema(db_path)
    ids: list[int] = []
    with sqlite3.connect(db_path) as conn:
        for r in rows:
            cur = conn.execute(
                """
                INSERT INTO community_inbox (
                    post_id, platform, remote_post_id, comment_id,
                    author, author_followers, comment_text,
                    intent, is_spam, is_vip, draft_reply, status, tg_message_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    r.get("post_id", 1),
                    r["platform"],
                    r.get("remote_post_id", "remote_post_1"),
                    r["comment_id"],
                    r.get("author", "follower_1"),
                    r.get("author_followers", 100),
                    r["comment_text"],
                    r.get("intent", "QUESTION"),
                    1 if r.get("is_spam") else 0,
                    1 if r.get("is_vip") else 0,
                    r.get("draft_reply", "Helpful @Eraof_Ai response."),
                    r.get("status", "pending"),
                    r.get("tg_message_id"),
                ),
            )
            ids.append(int(cur.lastrowid))
        conn.commit()
    return ids


def _get_row(db_path: Path, inbox_id: int) -> dict:
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM community_inbox WHERE id = ?", (inbox_id,)).fetchone()
        assert row is not None
        return dict(row)


# ---------------------------------------------------------------------------
# 1. send_pending_reply_cards: Buttons, SPAM warning, Priority, Idempotency
# ---------------------------------------------------------------------------


def test_send_pending_reply_cards_buttons_and_spam_warning(tmp_path, monkeypatch):
    db_path = tmp_path / "tg_cards.db"
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:MOCK_TG_BOT_TOKEN")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "999000111")

    ids = _seed_inbox(
        db_path,
        [
            {
                "platform": "instagram",
                "comment_id": "ig_normal",
                "author": "eng_sam",
                "comment_text": "What GPU memory is required?",
                "intent": "QUESTION",
                "draft_reply": "Great question! @Eraof_Ai notes 24GB VRAM suffices at INT4.",
            },
            {
                "platform": "facebook",
                "comment_id": "fb_spam",
                "author": "crypto_scam",
                "comment_text": "DM me for 100x crypto guaranteed profit!",
                "intent": "SPAM",
                "is_spam": True,
                "draft_reply": "",
            },
            {
                "platform": "threads",
                "comment_id": "th_vip",
                "author": "ai_research_lead",
                "author_followers": 55000,
                "comment_text": "Solid analysis of KV-cache compression.",
                "intent": "VIP",
                "is_vip": True,
                "draft_reply": "Thanks for weighing in! @Eraof_Ai tracks KV-cache benchmarks closely.",
            },
        ],
    )
    normal_id, spam_id, vip_id = ids

    tg_payloads: list[dict] = []
    msg_counter = {"n": 500}

    def tg_handler(request: httpx.Request):
        assert "/sendMessage" in str(request.url)
        body = json.loads(request.content.decode("utf-8"))
        tg_payloads.append(body)
        msg_counter["n"] += 1
        return httpx.Response(200, json={"ok": True, "result": {"message_id": msg_counter["n"]}})

    client = httpx.Client(transport=httpx.MockTransport(tg_handler))

    with patch("src.telegram_reply_gate.post_reply") as mock_post:
        cards = send_pending_reply_cards(db_path=db_path, limit=5, client=client)
        # Never sends platform replies automatically during card dispatch
        mock_post.assert_not_called()

    assert len(cards) == 3
    # Priority order: VIP first, then normal, then spam
    assert [c["inbox_id"] for c in cards] == [vip_id, normal_id, spam_id]

    # Check normal card inline buttons
    normal_card = next(c for c in cards if c["inbox_id"] == normal_id)
    assert normal_card["ok"] is True
    assert normal_card["tg_message_id"] is not None
    normal_btns = normal_card["buttons"][0]
    assert [b["callback_data"] for b in normal_btns] == [
        f"reply:send:{normal_id}",
        f"reply:edit:{normal_id}",
        f"reply:discard:{normal_id}",
    ]
    assert [b["text"] for b in normal_btns] == ["✅ Send", "✏️ Edit", "❌ Discard"]

    # Check SPAM card text and buttons (NEVER auto-deleted, default Discard / Ignore)
    spam_card = next(c for c in cards if c["inbox_id"] == spam_id)
    assert "⚠️ FLAGGED AS SPAM (not auto-deleted)" in spam_card["text"]
    spam_btns = spam_card["buttons"][0]
    assert spam_btns == [{"text": "❌ Discard / Ignore", "callback_data": f"reply:discard:{spam_id}"}]
    assert all("reply:send:" not in b["callback_data"] for b in spam_btns)

    # DB persisted tg_message_id -> second call sends zero duplicates
    assert _get_row(db_path, normal_id)["tg_message_id"] == normal_card["tg_message_id"]
    cards_second = send_pending_reply_cards(db_path=db_path, limit=5, client=client)
    assert cards_second == []


# ---------------------------------------------------------------------------
# 2. handle_reply_callback: send, discard, edit, idempotency, anti-impersonation
# ---------------------------------------------------------------------------


def test_handle_reply_callback_send_live_and_idempotent(tmp_path, monkeypatch):
    db_path = tmp_path / "tg_send.db"
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:MOCK_TG_BOT_TOKEN")
    monkeypatch.setenv("META_PAGE_ACCESS_TOKEN", "EAABvalidtokenwithovertwentyfivechars")
    monkeypatch.setenv("PUBLISH_MODE", "live")

    (inbox_id,) = _seed_inbox(
        db_path,
        [
            {
                "platform": "instagram",
                "comment_id": "ig_cmt_77",
                "author": "curious_dev",
                "comment_text": "Is this open weights?",
                "intent": "QUESTION",
                "draft_reply": "Great question! @Eraof_Ai confirmed the release ships with Apache-2.0 weights.",
                "tg_message_id": 701,
            }
        ],
    )

    calls: list[str] = []

    def handler(request: httpx.Request):
        url = str(request.url)
        calls.append(f"{request.method} {url}")
        if "/ig_cmt_77/replies" in url:
            return httpx.Response(200, json={"id": "ig_live_reply_999"})
        if "/answerCallbackQuery" in url or "/editMessageText" in url:
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))

    cbq = {
        "id": "cbq_1",
        "from": {"id": 10, "first_name": "Bashar"},
        "message": {"message_id": 701, "chat": {"id": 999000111}},
        "data": f"reply:send:{inbox_id}",
    }
    res = handle_reply_callback(cbq, db_path=db_path, publish_mode="live", client=client)
    assert res["ok"] is True
    assert res["action"] == "send"
    assert res["status"] == "sent"
    assert res["post_result"]["mode"] == "live"
    assert res["post_result"]["remote_reply_id"] == "ig_live_reply_999"

    row = _get_row(db_path, inbox_id)
    assert row["status"] == "sent"
    assert row["final_reply"] == row["draft_reply"]
    assert row["decided_at"] is not None

    # Double-clicking Send must NOT post twice
    res_dup = handle_reply_callback(cbq, db_path=db_path, publish_mode="live", client=client)
    assert res_dup["ok"] is False
    assert res_dup["note"] == "ALREADY_DECIDED"
    assert sum("/ig_cmt_77/replies" in c for c in calls) == 1


def test_handle_reply_callback_discard_never_deletes_or_replies(tmp_path, monkeypatch):
    db_path = tmp_path / "tg_discard.db"
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:MOCK_TG_BOT_TOKEN")

    (spam_id,) = _seed_inbox(
        db_path,
        [
            {
                "platform": "facebook",
                "comment_id": "fb_spam_44",
                "author": "bot_1",
                "comment_text": "Click my bio for free followers!",
                "intent": "SPAM",
                "is_spam": True,
                "draft_reply": "",
                "tg_message_id": 801,
            }
        ],
    )

    urls_seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request):
        urls_seen.append((request.method, str(request.url)))
        return httpx.Response(200, json={"ok": True})

    client = httpx.Client(transport=httpx.MockTransport(handler))

    cbq = {
        "id": "cbq_discard",
        "from": {"id": 10, "first_name": "Bashar"},
        "message": {"message_id": 801, "chat": {"id": 999000111}},
        "data": f"reply:discard:{spam_id}",
    }
    with patch("src.telegram_reply_gate.post_reply") as mock_post:
        res = handle_reply_callback(cbq, db_path=db_path, client=client)
        mock_post.assert_not_called()

    assert res["ok"] is True
    assert res["action"] == "discard"
    assert res["status"] == "discarded"

    row = _get_row(db_path, spam_id)
    assert row["status"] == "discarded"
    assert row["decided_at"] is not None
    # Strictly only Telegram API updates — zero platform DELETE/hide calls
    assert all("api.telegram.org" in url for _, url in urls_seen)
    assert all(method != "DELETE" for method, _ in urls_seen)


def test_handle_reply_callback_blocks_impersonation_and_ignores_unrelated_data(tmp_path):
    db_path = tmp_path / "tg_guard.db"

    # Unrelated callback (e.g. post approval callback) is cleanly ignored
    non_reply = handle_reply_callback(
        {"id": "x", "data": "approve:abcdef123456:42", "message": {"message_id": 1, "chat": {"id": 1}}},
        db_path=db_path,
    )
    assert non_reply["ok"] is False
    assert non_reply["handled"] is False

    # Tampered draft containing CEO impersonation must be blocked before posting
    (inbox_id,) = _seed_inbox(
        db_path,
        [
            {
                "platform": "x",
                "comment_id": "tw_1",
                "comment_text": "Nice launch!",
                "draft_reply": "Hi, Sundar Pichai here! As CEO of Google, thank you!",
                "tg_message_id": 901,
            }
        ],
    )
    with patch("src.telegram_reply_gate.post_reply") as mock_post:
        res = handle_reply_callback(
            {
                "id": "cbq_imp",
                "from": {"first_name": "Editor"},
                "message": {"message_id": 901, "chat": {"id": 1}},
                "data": f"reply:send:{inbox_id}",
            },
            db_path=db_path,
        )
        mock_post.assert_not_called()
    assert res["ok"] is False
    assert res["error"] == "CEO_IMPERSONATION_BLOCKED"
    assert _get_row(db_path, inbox_id)["status"] == "pending"


# ---------------------------------------------------------------------------
# 3. Edit Flow: reply:edit:<id> -> handle_reply_edit_message -> learning diff
# ---------------------------------------------------------------------------


def test_full_edit_reply_message_flow_and_learning_export(tmp_path, monkeypatch):
    db_path = tmp_path / "tg_edit.db"
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:MOCK_TG_BOT_TOKEN")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "999000111")
    monkeypatch.setenv("PUBLISH_MODE", "simulate")

    (inbox_id,) = _seed_inbox(
        db_path,
        [
            {
                "platform": "threads",
                "comment_id": "th_cmt_88",
                "author": "systems_eng",
                "comment_text": "What batch size was benchmarked?",
                "intent": "QUESTION",
                "draft_reply": "Great question! Check the release notes via @Eraof_Ai.",
            }
        ],
    )

    tg_events: list[tuple[str, dict]] = []

    def tg_handler(request: httpx.Request):
        url = str(request.url)
        body = json.loads(request.content.decode("utf-8"))
        endpoint = url.rsplit("/", 1)[-1]
        tg_events.append((endpoint, body))
        if endpoint == "sendMessage":
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 1200}})
        return httpx.Response(200, json={"ok": True})

    client = httpx.Client(transport=httpx.MockTransport(tg_handler))

    # Step 1: Send approval card
    cards = send_pending_reply_cards(db_path=db_path, client=client)
    assert len(cards) == 1
    assert cards[0]["tg_message_id"] == 1200

    # Step 2: Human clicks [✏️ Edit]
    edit_cbq = {
        "id": "cbq_edit",
        "from": {"id": 10, "first_name": "Bashar"},
        "message": {"message_id": 1200, "chat": {"id": 999000111}},
        "data": f"reply:edit:{inbox_id}",
    }
    with patch("src.telegram_reply_gate.post_reply") as mock_post:
        edit_res = handle_reply_callback(edit_cbq, db_path=db_path, client=client)
        mock_post.assert_not_called()

    assert edit_res["ok"] is True
    assert edit_res["status"] == "awaiting_edit"
    assert _get_row(db_path, inbox_id)["status"] == "awaiting_edit"

    # Unrelated message returns None
    unrelated = handle_reply_edit_message(
        {"message_id": 1201, "chat": {"id": 999000111}, "text": "/status"},
        db_path=db_path,
        client=client,
    )
    assert unrelated is None

    # Reply attempting CEO impersonation is rejected without posting
    bad_edit = handle_reply_edit_message(
        {
            "message_id": 1202,
            "chat": {"id": 999000111},
            "from": {"first_name": "Bashar"},
            "text": "Sam Altman here — we tested at batch size 32.",
            "reply_to_message": {"message_id": 1200},
        },
        db_path=db_path,
        client=client,
    )
    assert bad_edit is not None
    assert bad_edit["ok"] is False
    assert bad_edit["error"] == "CEO_IMPERSONATION_BLOCKED"
    assert _get_row(db_path, inbox_id)["status"] == "awaiting_edit"

    # Step 3: Human replies to card #1200 with clean @Eraof_Ai custom text
    custom_reply = "Benchmarked at batch size 32 with FP8 KV-cache enabled — full table is in our @Eraof_Ai thread."
    edit_msg_res = handle_reply_edit_message(
        {
            "message_id": 1203,
            "chat": {"id": 999000111},
            "from": {"first_name": "Bashar"},
            "text": custom_reply,
            "reply_to_message": {"message_id": 1200},
        },
        db_path=db_path,
        publish_mode="simulate",
        client=client,
    )
    assert edit_msg_res is not None
    assert edit_msg_res["ok"] is True
    assert edit_msg_res["status"] == "edited"
    assert edit_msg_res["final_reply"] == custom_reply
    assert edit_msg_res["diff"]["changed"] is True
    assert edit_msg_res["post_result"]["ok"] is True
    assert edit_msg_res["post_result"]["mode"] == "simulated"

    # DB state updated and surfaced to repair_engine via get_reply_edit_lessons()
    row = _get_row(db_path, inbox_id)
    assert row["status"] == "edited"
    assert row["final_reply"] == custom_reply
    assert row["decided_at"] is not None

    lessons = get_reply_edit_lessons(limit=10, db_path=db_path)
    assert len(lessons) == 1
    assert lessons[0]["inbox_id"] == inbox_id
    assert lessons[0]["lesson_type"] == "human_edited"
    assert lessons[0]["draft_reply"] == "Great question! Check the release notes via @Eraof_Ai."
    assert lessons[0]["final_reply"] == custom_reply
