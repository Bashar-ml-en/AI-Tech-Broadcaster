"""
Telegram Human-in-the-Loop (HITL) Reply Approval Gate for AI Tech Broadcaster (@Eraof_Ai).

STRICT APPROVAL INVARIANT:
- Every follower reply MUST pass through explicit human approval in Telegram:
    * `[✅ Send]`    -> `reply:send:<inbox_id>`
    * `[✏️ Edit]`    -> `reply:edit:<inbox_id>`  -> human replies to card with custom text
    * `[❌ Discard]` -> `reply:discard:<inbox_id>`
- Spam cards clearly display `⚠️ FLAGGED AS SPAM (not auto-deleted)` and default to
  `[❌ Discard / Ignore]`. Comments are NEVER auto-deleted or auto-hidden.
- Human edits and discards are persisted with diffs in `community_inbox` so
  `repair_engine.py` can learn from editorial corrections via `get_reply_edit_lessons()`.
"""

from __future__ import annotations

import difflib
import json
import logging
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import httpx
from dotenv import load_dotenv

from src.comment_clients import post_reply
from src.community_engine import (
    BRAND_HANDLE,
    contains_ceo_impersonation,
    ensure_community_schema,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=ROOT_DIR / "config" / ".env")

logger = logging.getLogger("telegram_reply_gate")

TELEGRAM_API_BASE = "https://api.telegram.org"


def _get_bot_token(override: Optional[str] = None) -> str:
    raw = override if override is not None else os.getenv("TELEGRAM_BOT_TOKEN", "")
    return (raw or "").strip()


def private_admin_chat_id(override: Optional[str] = None) -> str:
    """
    The only chat internal messages (reports, alerts, approval cards) may go to: a
    one-to-one chat, whose Telegram id is a POSITIVE number. Channels and groups have
    negative ids ("-100...") or @handles and are refused, because TELEGRAM_CHAT_ID was
    once set to the public channel's numeric id and internal reports were published.
    """
    raw = override if override is not None else ",".join(
        (os.getenv("TELEGRAM_CHAT_ID", ""), os.getenv("TELEGRAM_ADMIN_IDS", "")))
    return next((part.strip() for part in (raw or "").split(",") if part.strip().isdigit()), "")


def _get_admin_chat_id(override: Optional[str] = None) -> str:
    return private_admin_chat_id(override)


def get_telegram_admin_ids() -> frozenset:
    """
    Allowlisted Telegram user/chat IDs (strings) permitted to run bot commands, submit URLs
    and press approval buttons. Read from TELEGRAM_ADMIN_IDS (comma-separated), defaulting
    to TELEGRAM_CHAT_ID. Empty set means nobody is authorised (fail closed).
    """
    raw = os.getenv("TELEGRAM_ADMIN_IDS", "").strip() or os.getenv("TELEGRAM_CHAT_ID", "").strip()
    # Positive ids only: allowlisting a channel/group id would make every member an admin.
    return frozenset(part.strip() for part in raw.split(",") if part.strip().isdigit())


def is_telegram_admin(update_obj: Dict[str, Any]) -> bool:
    """
    True when a Telegram `message` or `callback_query` object comes from an allowlisted
    sender (`from.id`) or was sent in an allowlisted chat (`chat.id`, e.g. a private
    admin group). Anything else, including updates with no IDs, is rejected.
    """
    if not isinstance(update_obj, dict):
        return False
    admin_ids = get_telegram_admin_ids()
    if not admin_ids:
        logger.warning("[telegram_reply_gate] TELEGRAM_ADMIN_IDS/TELEGRAM_CHAT_ID unset: rejecting all Telegram actions.")
        return False
    from_id = (update_obj.get("from") or {}).get("id")
    chat = update_obj.get("chat")
    if chat is None:
        chat = (update_obj.get("message") or {}).get("chat")
    chat_id = (chat or {}).get("id")
    candidates = {str(v).strip() for v in (from_id, chat_id) if v is not None}
    return bool(candidates & admin_ids)


@contextmanager
def _http_client(
    client: Optional[httpx.Client] = None, timeout: float = 15.0
) -> Iterator[httpx.Client]:
    if client is not None:
        yield client
    else:
        with httpx.Client(timeout=timeout) as c:
            yield c


def _tg_send_message(
    chat_id: Any,
    text: str,
    reply_markup: Optional[Dict[str, Any]] = None,
    reply_to_message_id: Optional[int] = None,
    bot_token: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    token = _get_bot_token(bot_token)
    if not token or not chat_id:
        return {"ok": False, "note": "TELEGRAM_NOT_CONFIGURED"}

    payload: Dict[str, Any] = {"chat_id": chat_id, "text": text}
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    if reply_to_message_id is not None:
        payload["reply_to_message_id"] = reply_to_message_id

    url = f"{TELEGRAM_API_BASE}/bot{token}/sendMessage"
    try:
        with _http_client(client) as c:
            resp = c.post(url, json=payload)
            if resp.status_code == 200:
                body = resp.json()
                msg_id = (body.get("result") or {}).get("message_id")
                return {"ok": True, "message_id": msg_id, "result": body}
            return {"ok": False, "status_code": resp.status_code, "note": resp.text[:200]}
    except Exception as exc:
        logger.warning("[telegram_reply_gate] sendMessage failed: %s", exc)
        return {"ok": False, "note": str(exc)}


def _tg_answer_callback(
    query_id: Optional[str],
    text: str,
    bot_token: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> bool:
    token = _get_bot_token(bot_token)
    if not token or not query_id:
        return False
    url = f"{TELEGRAM_API_BASE}/bot{token}/answerCallbackQuery"
    try:
        with _http_client(client) as c:
            resp = c.post(url, json={"callback_query_id": query_id, "text": text[:200]})
            return resp.status_code == 200
    except Exception as exc:
        logger.warning("[telegram_reply_gate] answerCallbackQuery failed: %s", exc)
        return False


def _tg_edit_message(
    chat_id: Any,
    message_id: Optional[int],
    text: str,
    reply_markup: Optional[Dict[str, Any]] = None,
    bot_token: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> bool:
    token = _get_bot_token(bot_token)
    if not token or not chat_id or not message_id:
        return False
    url = f"{TELEGRAM_API_BASE}/bot{token}/editMessageText"
    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "message_id": int(message_id),
        "text": text,
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    try:
        with _http_client(client) as c:
            resp = c.post(url, json=payload)
            return resp.status_code == 200
    except Exception as exc:
        logger.warning("[telegram_reply_gate] editMessageText failed: %s", exc)
        return False


def format_reply_card(
    row: Dict[str, Any], post_headline: Optional[str] = None
) -> Tuple[str, List[List[Dict[str, str]]]]:
    """
    Build the Telegram approval card text and inline keyboard markup for a `community_inbox` row.

    - Normal / VIP comments receive `[✅ Send]`, `[✏️ Edit]`, `[❌ Discard]`.
    - SPAM comments display `⚠️ FLAGGED AS SPAM (not auto-deleted)` and default to
      `[❌ Discard / Ignore]`.
    """
    inbox_id = row["id"]
    platform = str(row.get("platform") or "").upper()
    author = str(row.get("author") or "unknown")
    followers = int(row.get("author_followers") or 0)
    comment_text = str(row.get("comment_text") or "").strip()
    intent = str(row.get("intent") or "QUESTION").upper()
    is_spam = bool(row.get("is_spam")) or intent == "SPAM"
    is_vip = bool(row.get("is_vip")) or intent == "VIP"
    draft_reply = str(row.get("draft_reply") or "").strip()

    follower_suffix = f" ({followers:,} followers)" if followers > 0 else ""
    headline_line = f"Post: {post_headline}\n" if post_headline else ""

    if is_spam:
        text = (
            f"⚠️ FLAGGED AS SPAM (not auto-deleted)\n"
            f"Inbox #{inbox_id} | {platform} | @{author}{follower_suffix}\n"
            f"{headline_line}\n"
            f"Comment:\n\"{comment_text}\"\n\n"
            f"Action required: Review and discard/ignore. No auto-delete or auto-reply was performed."
        )
        buttons = [
            [
                {
                    "text": "❌ Discard / Ignore",
                    "callback_data": f"reply:discard:{inbox_id}",
                }
            ]
        ]
        return text, buttons

    vip_prefix = "⭐ VIP " if is_vip else ""
    text = (
        f"💬 {vip_prefix}COMMUNITY REPLY APPROVAL (#{inbox_id})\n"
        f"Platform: {platform} | Intent: {intent}\n"
        f"Author: @{author}{follower_suffix}\n"
        f"{headline_line}\n"
        f"Comment:\n\"{comment_text}\"\n\n"
        f"Draft ({BRAND_HANDLE}):\n\"{draft_reply}\""
    )
    buttons = [
        [
            {"text": "✅ Send", "callback_data": f"reply:send:{inbox_id}"},
            {"text": "✏️ Edit", "callback_data": f"reply:edit:{inbox_id}"},
            {"text": "❌ Discard", "callback_data": f"reply:discard:{inbox_id}"},
        ]
    ]
    return text, buttons


def _lookup_post_headline(conn: sqlite3.Connection, post_id: Optional[int]) -> Optional[str]:
    if not post_id:
        return None
    try:
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='posts'"
        ).fetchone()
        if not tbl:
            return None
        row = conn.execute("SELECT headline FROM posts WHERE id = ?", (post_id,)).fetchone()
        if row:
            return str(row["headline"] or "") or None
    except Exception:
        return None
    return None


def send_pending_reply_cards(
    db_path: Optional[Path] = None,
    limit: int = 5,
    chat_id: Optional[str] = None,
    bot_token: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> List[Dict[str, Any]]:
    """
    Send Telegram approval cards for pending `community_inbox` rows that have not yet
    been delivered (`status='pending' AND tg_message_id IS NULL`).

    Saves the returned Telegram `message_id` into `community_inbox.tg_message_id` so
    `reply:edit:<id>` follow-up replies can be correlated accurately.
    """
    resolved_db = ensure_community_schema(db_path)
    target_chat = _get_admin_chat_id(chat_id)
    token = _get_bot_token(bot_token)

    sent_cards: List[Dict[str, Any]] = []

    with sqlite3.connect(resolved_db) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT * FROM community_inbox
            WHERE status = 'pending' AND tg_message_id IS NULL
            ORDER BY is_vip DESC, is_spam ASC, id ASC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()

        for row in rows:
            item = dict(row)
            inbox_id = item["id"]
            headline = _lookup_post_headline(conn, item.get("post_id"))
            card_text, buttons = format_reply_card(item, post_headline=headline)
            reply_markup = {"inline_keyboard": buttons}

            if not token or not target_chat:
                sent_cards.append(
                    {
                        "inbox_id": inbox_id,
                        "platform": item["platform"],
                        "intent": item.get("intent"),
                        "is_spam": bool(item.get("is_spam")),
                        "ok": False,
                        "tg_message_id": None,
                        "text": card_text,
                        "buttons": buttons,
                        "note": "TELEGRAM_NOT_CONFIGURED",
                    }
                )
                continue

            tg_res = _tg_send_message(
                chat_id=target_chat,
                text=card_text,
                reply_markup=reply_markup,
                bot_token=token,
                client=client,
            )
            msg_id = tg_res.get("message_id")
            if tg_res.get("ok") and msg_id is not None:
                conn.execute(
                    "UPDATE community_inbox SET tg_message_id = ? WHERE id = ?",
                    (int(msg_id), inbox_id),
                )
                conn.commit()

            sent_cards.append(
                {
                    "inbox_id": inbox_id,
                    "platform": item["platform"],
                    "intent": item.get("intent"),
                    "is_spam": bool(item.get("is_spam")),
                    "ok": bool(tg_res.get("ok")),
                    "tg_message_id": int(msg_id) if msg_id is not None else None,
                    "text": card_text,
                    "buttons": buttons,
                    "note": tg_res.get("note", "OK"),
                }
            )

    return sent_cards


def handle_reply_callback(
    callback_query: Dict[str, Any],
    db_path: Optional[Path] = None,
    bot_token: Optional[str] = None,
    publish_mode: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """
    Process Telegram inline button callbacks for community reply approval:
    - `reply:send:<id>`    -> posts approved draft via `post_reply()`, marks `status='sent'`
    - `reply:edit:<id>`    -> marks `status='awaiting_edit'` and prompts human to reply to the card
    - `reply:discard:<id>` -> marks `status='discarded'` (never deletes/hides original comment)
    """
    data = str(callback_query.get("data") or "").strip()
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != "reply" or parts[1] not in ("send", "edit", "discard"):
        return {"ok": False, "handled": False, "error": "UNRECOGNIZED_CALLBACK"}

    action = parts[1]
    try:
        inbox_id = int(parts[2])
    except ValueError:
        return {"ok": False, "handled": False, "error": "INVALID_INBOX_ID"}

    if not is_telegram_admin(callback_query):
        logger.warning(
            "[telegram_reply_gate] Rejected %s for inbox #%s from non-admin user=%s chat=%s",
            data, inbox_id,
            (callback_query.get("from") or {}).get("id"),
            ((callback_query.get("message") or {}).get("chat") or {}).get("id"),
        )
        return {"ok": False, "handled": True, "action": action, "inbox_id": inbox_id, "error": "UNAUTHORIZED"}

    query_id = callback_query.get("id")
    msg_obj = callback_query.get("message") or {}
    chat_id = (msg_obj.get("chat") or {}).get("id")
    msg_id = msg_obj.get("message_id")
    from_obj = callback_query.get("from") or {}
    actor = from_obj.get("first_name") or from_obj.get("username") or "Editor"

    resolved_db = ensure_community_schema(db_path)

    with sqlite3.connect(resolved_db) as conn:
        conn.row_factory = sqlite3.Row
        row_obj = conn.execute(
            "SELECT * FROM community_inbox WHERE id = ?", (inbox_id,)
        ).fetchone()
        if not row_obj:
            _tg_answer_callback(query_id, f"Inbox #{inbox_id} not found.", bot_token=bot_token, client=client)
            return {
                "ok": False,
                "handled": True,
                "action": action,
                "inbox_id": inbox_id,
                "error": "NOT_FOUND",
            }

        row = dict(row_obj)
        current_status = str(row.get("status") or "pending")

        if current_status in ("sent", "edited", "discarded"):
            _tg_answer_callback(
                query_id,
                f"Already {current_status}.",
                bot_token=bot_token,
                client=client,
            )
            return {
                "ok": False,
                "handled": True,
                "action": action,
                "inbox_id": inbox_id,
                "status": current_status,
                "note": "ALREADY_DECIDED",
            }

        if action == "send":
            draft_text = str(row.get("draft_reply") or "").strip()
            if not draft_text:
                _tg_answer_callback(
                    query_id,
                    "Draft is empty — tap Edit to compose a reply.",
                    bot_token=bot_token,
                    client=client,
                )
                return {
                    "ok": False,
                    "handled": True,
                    "action": "send",
                    "inbox_id": inbox_id,
                    "status": current_status,
                    "error": "EMPTY_DRAFT",
                }

            if contains_ceo_impersonation(draft_text):
                _tg_answer_callback(
                    query_id,
                    "Blocked: reply violates @Eraof_Ai brand voice policy.",
                    bot_token=bot_token,
                    client=client,
                )
                return {
                    "ok": False,
                    "handled": True,
                    "action": "send",
                    "inbox_id": inbox_id,
                    "status": current_status,
                    "error": "CEO_IMPERSONATION_BLOCKED",
                }

            post_res = post_reply(
                platform=row["platform"],
                comment_id=row["comment_id"],
                reply_text=draft_text,
                publish_mode=publish_mode,
                client=client,
            )
            if not post_res.get("ok"):
                err_note = post_res.get("error") or post_res.get("note") or "POST_REPLY_FAILED"
                _tg_answer_callback(
                    query_id,
                    f"Reply failed: {err_note[:100]}",
                    bot_token=bot_token,
                    client=client,
                )
                return {
                    "ok": False,
                    "handled": True,
                    "action": "send",
                    "inbox_id": inbox_id,
                    "status": current_status,
                    "error": err_note,
                    "post_result": post_res,
                }

            conn.execute(
                """
                UPDATE community_inbox
                SET status = 'sent',
                    final_reply = ?,
                    decided_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (draft_text, inbox_id),
            )
            conn.commit()

            _tg_answer_callback(query_id, "✅ Reply sent!", bot_token=bot_token, client=client)
            _tg_edit_message(
                chat_id=chat_id,
                message_id=msg_id or row.get("tg_message_id"),
                text=(
                    f"✅ REPLY SENT by {actor} (#{inbox_id})\n"
                    f"Platform: {str(row['platform']).upper()} | Mode: {post_res.get('mode', 'live')}\n"
                    f"To: @{row.get('author', 'unknown')}\n\n"
                    f"Sent ({BRAND_HANDLE}):\n\"{draft_text}\"\n\n"
                    f"Remote Reply ID: {post_res.get('remote_reply_id', 'n/a')}"
                ),
                bot_token=bot_token,
                client=client,
            )
            return {
                "ok": True,
                "handled": True,
                "action": "send",
                "inbox_id": inbox_id,
                "platform": row["platform"],
                "status": "sent",
                "final_reply": draft_text,
                "post_result": post_res,
            }

        if action == "edit":
            effective_msg_id = msg_id if msg_id is not None else row.get("tg_message_id")
            conn.execute(
                """
                UPDATE community_inbox
                SET status = 'awaiting_edit',
                    tg_message_id = COALESCE(tg_message_id, ?)
                WHERE id = ?
                """,
                (effective_msg_id, inbox_id),
            )
            conn.commit()

            _tg_answer_callback(
                query_id,
                "✏️ Reply directly to this card with your custom text.",
                bot_token=bot_token,
                client=client,
            )
            _tg_edit_message(
                chat_id=chat_id,
                message_id=effective_msg_id,
                text=(
                    f"✏️ AWAITING EDIT (#{inbox_id}) — requested by {actor}\n"
                    f"Platform: {str(row['platform']).upper()} | Author: @{row.get('author', 'unknown')}\n\n"
                    f"Comment:\n\"{row.get('comment_text', '')}\"\n\n"
                    f"Current Draft ({BRAND_HANDLE}):\n\"{row.get('draft_reply') or ''}\"\n\n"
                    f"👉 Reply directly to THIS card with your custom {BRAND_HANDLE} reply text."
                ),
                bot_token=bot_token,
                client=client,
            )
            return {
                "ok": True,
                "handled": True,
                "action": "edit",
                "inbox_id": inbox_id,
                "platform": row["platform"],
                "status": "awaiting_edit",
                "tg_message_id": effective_msg_id,
            }

        # action == "discard"
        conn.execute(
            """
            UPDATE community_inbox
            SET status = 'discarded',
                decided_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (inbox_id,),
        )
        conn.commit()

        _tg_answer_callback(
            query_id,
            "❌ Discarded (original comment untouched).",
            bot_token=bot_token,
            client=client,
        )
        _tg_edit_message(
            chat_id=chat_id,
            message_id=msg_id or row.get("tg_message_id"),
            text=(
                f"❌ DISCARDED by {actor} (#{inbox_id})\n"
                f"Platform: {str(row['platform']).upper()} | Author: @{row.get('author', 'unknown')}\n"
                f"No reply sent; original comment was left untouched."
            ),
            bot_token=bot_token,
            client=client,
        )
        return {
            "ok": True,
            "handled": True,
            "action": "discard",
            "inbox_id": inbox_id,
            "platform": row["platform"],
            "status": "discarded",
        }


def _compute_edit_diff(draft: str, final: str) -> Dict[str, Any]:
    """Compute a compact structured diff between original draft and human-edited reply."""
    draft_clean = (draft or "").strip()
    final_clean = (final or "").strip()
    unified = list(
        difflib.unified_diff(
            draft_clean.splitlines(),
            final_clean.splitlines(),
            fromfile="draft",
            tofile="final",
            lineterm="",
        )
    )
    return {
        "draft": draft_clean,
        "final": final_clean,
        "changed": draft_clean != final_clean,
        "unified_diff": "\n".join(unified),
    }


def handle_reply_edit_message(
    message: Dict[str, Any],
    db_path: Optional[Path] = None,
    bot_token: Optional[str] = None,
    publish_mode: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> Optional[Dict[str, Any]]:
    """
    Detect when a human operator replies to an `awaiting_edit` Telegram card
    (via `reply_to_message.message_id`), save `final_reply`, post it via `post_reply()`,
    mark `status='edited'`, and log the draft->final diff for learning.

    Returns None when the message is NOT a reply to an `awaiting_edit` card.
    """
    reply_to = message.get("reply_to_message")
    if not isinstance(reply_to, dict):
        return None
    replied_msg_id = reply_to.get("message_id")
    if replied_msg_id is None:
        return None

    if not is_telegram_admin(message):
        logger.warning(
            "[telegram_reply_gate] Ignored reply-edit message from non-admin user=%s chat=%s",
            (message.get("from") or {}).get("id"), (message.get("chat") or {}).get("id"),
        )
        return None

    resolved_db = ensure_community_schema(db_path)

    with sqlite3.connect(resolved_db) as conn:
        conn.row_factory = sqlite3.Row
        row_obj = conn.execute(
            """
            SELECT * FROM community_inbox
            WHERE tg_message_id = ? AND status = 'awaiting_edit'
            LIMIT 1
            """,
            (int(replied_msg_id),),
        ).fetchone()
        if not row_obj:
            return None

        row = dict(row_obj)
        inbox_id = row["id"]
        chat_id = (message.get("chat") or {}).get("id")
        from_obj = message.get("from") or {}
        actor = from_obj.get("first_name") or from_obj.get("username") or "Editor"
        custom_text = str(message.get("text") or "").strip()

        if not custom_text:
            _tg_send_message(
                chat_id=chat_id,
                text="Edited reply text cannot be empty. Please reply to the card with text.",
                reply_to_message_id=message.get("message_id"),
                bot_token=bot_token,
                client=client,
            )
            return {
                "ok": False,
                "handled": True,
                "action": "edited",
                "inbox_id": inbox_id,
                "status": "awaiting_edit",
                "error": "EMPTY_EDIT_TEXT",
            }

        if contains_ceo_impersonation(custom_text):
            _tg_send_message(
                chat_id=chat_id,
                text=(
                    f"⚠️ Blocked: replies must use the {BRAND_HANDLE} brand voice and "
                    "never impersonate real CEOs. Please reply again in brand voice."
                ),
                reply_to_message_id=message.get("message_id"),
                bot_token=bot_token,
                client=client,
            )
            return {
                "ok": False,
                "handled": True,
                "action": "edited",
                "inbox_id": inbox_id,
                "status": "awaiting_edit",
                "error": "CEO_IMPERSONATION_BLOCKED",
            }

        post_res = post_reply(
            platform=row["platform"],
            comment_id=row["comment_id"],
            reply_text=custom_text,
            publish_mode=publish_mode,
            client=client,
        )
        if not post_res.get("ok"):
            err_note = post_res.get("error") or post_res.get("note") or "POST_REPLY_FAILED"
            _tg_send_message(
                chat_id=chat_id,
                text=f"⚠️ Failed to post edited reply for #{inbox_id}: {err_note[:160]}",
                reply_to_message_id=message.get("message_id"),
                bot_token=bot_token,
                client=client,
            )
            return {
                "ok": False,
                "handled": True,
                "action": "edited",
                "inbox_id": inbox_id,
                "status": "awaiting_edit",
                "error": err_note,
                "post_result": post_res,
            }

        conn.execute(
            """
            UPDATE community_inbox
            SET final_reply = ?,
                status = 'edited',
                decided_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (custom_text, inbox_id),
        )
        conn.commit()

    diff_info = _compute_edit_diff(row.get("draft_reply") or "", custom_text)
    logger.info(
        json.dumps(
            {
                "event": "community_reply_human_edit",
                "inbox_id": inbox_id,
                "platform": row["platform"],
                "intent": row.get("intent"),
                "draft_reply": diff_info["draft"],
                "final_reply": diff_info["final"],
                "changed": diff_info["changed"],
            }
        )
    )

    _tg_edit_message(
        chat_id=chat_id,
        message_id=int(replied_msg_id),
        text=(
            f"✅ EDITED REPLY SENT by {actor} (#{inbox_id})\n"
            f"Platform: {str(row['platform']).upper()} | Mode: {post_res.get('mode', 'live')}\n"
            f"To: @{row.get('author', 'unknown')}\n\n"
            f"Final ({BRAND_HANDLE}):\n\"{custom_text}\"\n\n"
            f"Remote Reply ID: {post_res.get('remote_reply_id', 'n/a')}"
        ),
        bot_token=bot_token,
        client=client,
    )

    return {
        "ok": True,
        "handled": True,
        "action": "edited",
        "inbox_id": inbox_id,
        "platform": row["platform"],
        "status": "edited",
        "draft_reply": diff_info["draft"],
        "final_reply": custom_text,
        "diff": diff_info,
        "post_result": post_res,
    }
