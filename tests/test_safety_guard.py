"""The suite must be unable to reach real accounts. These run under tests/conftest.py's block."""
import os
import socket
import subprocess
import sys

import httpx
import pytest


def test_no_live_credentials_or_live_mode():
    import src.pipeline, src.publisher_tiktok, src.webhook_server  # noqa: F401,E401
    for name in ("TELEGRAM_BOT_TOKEN", "TIKTOK_ACCESS_TOKEN", "GEMINI_API_KEY", "META_PAGE_ACCESS_TOKEN"):
        assert not os.getenv(name)
    assert os.environ["PUBLISH_MODE"] == "simulate" and os.environ["TELEGRAM_MIRROR"] == "false"
    assert not src.webhook_server.TELEGRAM_BOT_TOKEN
    assert "published_history" not in str(src.webhook_server.DATABASE_PATH)


def test_network_is_refused_in_process():
    for url in ("https://api.telegram.org/", "https://open.tiktokapis.com/", "https://generativelanguage.googleapis.com/"):
        with pytest.raises((httpx.HTTPError, OSError)):
            httpx.get(url, timeout=3)
    with pytest.raises(OSError):
        socket.create_connection(("1.1.1.1", 443), timeout=3)


def test_network_is_refused_in_subprocess():
    code = "import socket\ntry:\n socket.create_connection(('1.1.1.1',443),3); print('OPEN')\nexcept OSError as e: print('BLOCKED', type(e).__name__)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20)
    assert out.stdout.startswith("BLOCKED NetworkBlocked"), out.stdout + out.stderr


@pytest.mark.parametrize("chat", ["-1001234567890", "@public_channel", "", "-42"])
def test_internal_messages_refuse_channels_and_groups(monkeypatch, chat):
    from src import kpi, telegram_reply_gate as gate
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:fake")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", chat)
    monkeypatch.delenv("TELEGRAM_ADMIN_IDS", raising=False)
    monkeypatch.setattr("httpx.post", lambda *a, **k: pytest.fail("sent an internal message to a public chat"))
    assert gate.private_admin_chat_id() == "" and gate.get_telegram_admin_ids() == frozenset()
    assert kpi._send_telegram("internal report")["sent"] is False


def test_internal_messages_use_private_admin(monkeypatch):
    from src import telegram_reply_gate as gate
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1001234567890")
    monkeypatch.setenv("TELEGRAM_ADMIN_IDS", "-100999, 555")
    assert gate.private_admin_chat_id() == "555"
