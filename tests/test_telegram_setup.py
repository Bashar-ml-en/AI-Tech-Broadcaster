"""Telegram setup helpers: read-only checks, never post, never leak the token."""

import httpx
import pytest

from src import telegram_setup as ts

TOKEN = "123456:" + "A" * 35


def _client(routes, seen):
    def handler(request):
        method = request.url.path.rsplit("/", 1)[-1]
        seen.append(method)
        body = routes.get(method, {"ok": False, "description": "unexpected"})
        return httpx.Response(200, json=body)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_channel_status_reports_post_rights():
    seen = []
    c = _client({"getMe": {"ok": True, "result": {"id": 9, "username": "brandbot"}},
                 "getChat": {"ok": True, "result": {"title": "Brand", "type": "channel", "username": "brand"}},
                 "getChatMember": {"ok": True, "result": {"status": "administrator", "can_post_messages": True}}}, seen)
    res = ts.channel_status("@brand", TOKEN, c)
    assert res["ok"] and res["bot_can_post"] and res["channel_title"] == "Brand"
    assert set(seen) == {"getMe", "getChat", "getChatMember"}  # read-only methods only


def test_member_without_post_right_is_flagged():
    c = _client({"getMe": {"ok": True, "result": {"id": 9}}, "getChat": {"ok": True, "result": {}},
                 "getChatMember": {"ok": True, "result": {"status": "member"}}}, [])
    assert ts.channel_status("@brand", TOKEN, c)["bot_can_post"] is False


def test_webhook_info_and_whoami():
    c = _client({"getWebhookInfo": {"ok": True, "result": {"url": "https://site.example/api/telegram/webhook"}},
                 "getUpdates": {"ok": True, "result": [
                     {"message": {"chat": {"type": "channel"}, "from": {"id": 1}}},
                     {"message": {"chat": {"type": "private"}, "from": {"id": 4242, "first_name": "Me"}}}]}}, [])
    wh = ts.webhook_info(TOKEN, c)
    assert wh["webhook_set"] and wh["url_host"] == "site.example"
    assert ts.latest_private_sender(TOKEN, c)["user_id"] == 4242


def test_errors_never_contain_the_token():
    def boom(request):
        raise httpx.ConnectError(f"failed for {request.url}")
    c = httpx.Client(transport=httpx.MockTransport(boom))
    res = ts.webhook_info(TOKEN, c)
    assert not res["ok"] and TOKEN not in str(res)


@pytest.mark.parametrize("fn", [ts.webhook_info, ts.delete_webhook, ts.latest_private_sender])
def test_missing_token(monkeypatch, fn):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    assert fn()["ok"] is False
