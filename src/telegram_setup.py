"""
Telegram setup checks for the brand channel and the admin chat.

Read-only except `delete_webhook()`, which only removes the Vercel webhook so the local
scheduler can receive button presses by polling. Nothing here posts to any chat.
Bot tokens never appear in return values or errors.
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, Optional

import httpx

API = "https://api.telegram.org"


def _token(token: Optional[str] = None) -> str:
    return (token or os.getenv("TELEGRAM_BOT_TOKEN", "")).strip()


def _call(method: str, token: str, client: Optional[httpx.Client] = None, **params: Any) -> Dict[str, Any]:
    c = client or httpx.Client(timeout=15.0)
    try:
        resp = c.post(f"{API}/bot{token}/{method}", data=params or None)
        body = resp.json() if resp.content else {}
        return body if isinstance(body, dict) else {"ok": False, "description": "bad response"}
    except (httpx.HTTPError, ValueError) as exc:
        return {"ok": False, "description": re.sub(re.escape(token), "<token>", str(exc)) if token else str(exc)}
    finally:
        if client is None:
            c.close()


def webhook_info(token: Optional[str] = None, client: Optional[httpx.Client] = None) -> Dict[str, Any]:
    """Whether a webhook is registered (if so, polling cannot receive updates)."""
    tok = _token(token)
    if not tok:
        return {"ok": False, "error": "TELEGRAM_BOT_TOKEN not set"}
    body = _call("getWebhookInfo", tok, client)
    if not body.get("ok"):
        return {"ok": False, "error": str(body.get("description", "request failed"))[:200]}
    res = body.get("result") or {}
    url = res.get("url") or ""
    return {"ok": True, "webhook_set": bool(url), "url_host": re.sub(r"^https?://([^/]+).*$", r"\1", url) if url else "",
            "pending_updates": res.get("pending_update_count", 0), "last_error": res.get("last_error_message") or ""}


def delete_webhook(token: Optional[str] = None, client: Optional[httpx.Client] = None) -> Dict[str, Any]:
    """Remove the webhook (keeps pending updates) so local polling handles buttons and commands."""
    tok = _token(token)
    if not tok:
        return {"ok": False, "error": "TELEGRAM_BOT_TOKEN not set"}
    body = _call("deleteWebhook", tok, client, drop_pending_updates="false")
    return {"ok": bool(body.get("ok")), "error": "" if body.get("ok") else str(body.get("description", ""))[:200]}


def channel_status(channel: Optional[str] = None, token: Optional[str] = None,
                   client: Optional[httpx.Client] = None) -> Dict[str, Any]:
    """Is the bot an admin of the brand channel with permission to post? (read-only)"""
    tok = _token(token)
    chan = (channel or os.getenv("TELEGRAM_CHANNEL_ID", "")).strip()
    if not tok or not chan:
        return {"ok": False, "error": "TELEGRAM_BOT_TOKEN or TELEGRAM_CHANNEL_ID not set"}
    me = _call("getMe", tok, client)
    if not me.get("ok"):
        return {"ok": False, "error": "bot token rejected"}
    bot = me.get("result") or {}
    chat = _call("getChat", tok, client, chat_id=chan)
    if not chat.get("ok"):
        return {"ok": False, "bot": bot.get("username"), "error": f"channel not reachable: {chat.get('description', '')}"[:200]}
    info = chat.get("result") or {}
    member = _call("getChatMember", tok, client, chat_id=chan, user_id=bot.get("id"))
    m = member.get("result") or {}
    can_post = m.get("status") == "creator" or (m.get("status") == "administrator" and m.get("can_post_messages", False))
    return {"ok": True, "bot": bot.get("username"), "channel_title": info.get("title"), "channel_type": info.get("type"),
            "username": info.get("username"), "bot_status": m.get("status"), "bot_can_post": bool(can_post)}


def latest_private_sender(token: Optional[str] = None, client: Optional[httpx.Client] = None) -> Dict[str, Any]:
    """The numeric id of whoever last messaged the bot in a private chat (for TELEGRAM_ADMIN_IDS).

    Uses getUpdates without an offset, so nothing is acknowledged or consumed."""
    tok = _token(token)
    if not tok:
        return {"ok": False, "error": "TELEGRAM_BOT_TOKEN not set"}
    body = _call("getUpdates", tok, client, limit="100")
    if not body.get("ok"):
        return {"ok": False, "error": str(body.get("description", ""))[:200]}
    for upd in reversed(body.get("result") or []):
        msg = upd.get("message") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") == "private" and (msg.get("from") or {}).get("id"):
            sender = msg["from"]
            return {"ok": True, "user_id": sender["id"], "first_name": sender.get("first_name", "")}
    return {"ok": False, "error": "no private message found: send /start to the bot first, then retry"}
