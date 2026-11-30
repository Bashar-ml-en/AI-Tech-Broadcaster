"""
Comprehensive unit tests for src/platform_connect.py.

Covers:
- check_all() with mocked httpx transports across all 9 supported platforms
- Meta Graph API /me, /debug_token, and Instagram Business Account discovery
- Threads /v1.0/me, TikTok is_tiktok_configured() + creator_info, Telegram /getMe
- X /2/users/me + Free-tier publish-only vs full mention-reading auto-detection
- Gemini, Agent-Reach (PATH & ~/.local/bin), and FreeVideo optional_offline fallback
- exchange_meta_long_lived_page_token() + META_PAGE_ID / META_INSTAGRAM_ACCOUNT_ID discovery
- update_env_atomic(): preserves comments/keys, creates .env.bak, 0o600 perms, zero secret leaks
- format_status_table(): clean ASCII output
- interactive_setup(): getpass secret prompting, Meta exchange, atomic persistence, live verify
- Strict ZERO YouTube integration invariant
"""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path
from typing import Dict, List

import httpx
import pytest

from src import platform_connect as pc
from src.platform_connect import (
    SUPPORTED_PLATFORMS,
    check_all,
    exchange_meta_long_lived_page_token,
    format_status_table,
    interactive_setup,
    update_env_atomic,
)


REQUIRED_RESULT_KEYS = {
    "configured",
    "valid",
    "scopes",
    "expires_at",
    "account_name",
    "note",
    "mode",
}


# ---------------------------------------------------------------------------
# 1. Scope & Zero YouTube Invariant
# ---------------------------------------------------------------------------


def test_supported_platforms_exact():
    # YouTube is a publishing destination (Shorts). YouTube as a *news source* stays blocked in agent_reach.
    expected = (
        "facebook",
        "instagram",
        "threads",
        "tiktok",
        "x",
        "youtube",
        "telegram",
        "gemini",
        "agent_reach",
        "freevideo",
    )
    assert SUPPORTED_PLATFORMS == expected


def test_interactive_setup_rejects_youtube(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("PUBLISH_MODE=simulate\n", encoding="utf-8")
    emitted: List[str] = []

    res = interactive_setup(
        platform="youtube",
        env_path=env_file,
        output_fn=emitted.append,
    )
    assert res["ok"] is False
    assert "Unsupported platform" in res["error"]
    assert not (tmp_path / ".env.bak").exists()


# ---------------------------------------------------------------------------
# 2. check_all() — Full Online Mocked Transport
# ---------------------------------------------------------------------------


def test_check_all_all_platforms_live_online(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "META_GRAPH_VERSION=v20.0",
                "META_PAGE_ID=1399811016543093",
                "META_PAGE_ACCESS_TOKEN=EAAG_valid_meta_page_token_1234567890",
                "META_APP_ID=9988776655",
                "META_APP_SECRET=super_secret_meta_app_key_999",
                "THREADS_ACCESS_TOKEN=THQW_valid_threads_token_1234567890",
                "YOUTUBE_CLIENT_ID=yt_client_id_live_123",
                "YOUTUBE_CLIENT_SECRET=yt_client_secret_live_123",
                "YOUTUBE_REFRESH_TOKEN=yt_refresh_token_live_123",
                "TIKTOK_CLIENT_KEY=tt_client_key_live",
                "TIKTOK_ACCESS_TOKEN=tt_access_token_live_1234567890",
                "X_API_KEY=x_consumer_key_12345",
                "X_API_SECRET=x_consumer_secret_12345678901234567890",
                "X_ACCESS_TOKEN=x_access_token_12345678901234567890",
                "X_ACCESS_TOKEN_SECRET=x_access_secret_12345678901234567890",
                "TELEGRAM_BOT_TOKEN=123456789:AAH_valid_telegram_bot_secret_token",
                "TELEGRAM_CHANNEL_ID=@eraof_ai20",
                "GEMINI_API_KEY=AIzaSyMockValidGeminiKey1234567890",
                "DIRECTOR_MODEL=gemini-3.8-flash",
                "FREEVIDEO_URL=https://gpu.example.internal",
                "FREEVIDEO_TOKEN=fv_secret_token_987654321",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    seen_auth_headers: Dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        path = request.url.path

        if "graph.facebook.com/v20.0/me" in url:
            return httpx.Response(200, json={"id": "1399811016543093", "name": "Era of AI"})
        if "graph.facebook.com/v20.0/debug_token" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "is_valid": True,
                        "expires_at": 0,
                        "scopes": [
                            "pages_manage_posts",
                            "pages_read_engagement",
                            "instagram_basic",
                            "instagram_content_publish",
                        ],
                    }
                },
            )
        if "graph.facebook.com/v20.0/1399811016543093" in url:
            return httpx.Response(
                200,
                json={
                    "id": "1399811016543093",
                    "instagram_business_account": {
                        "id": "17841400001234567",
                        "username": "eraof_ai20",
                    },
                },
            )
        if "graph.threads.net/v1.0/me" in url:
            return httpx.Response(200, json={"id": "77889900", "username": "eraof_ai_threads"})
        if "open.tiktokapis.com/v2/post/publish/creator_info/query/" in url:
            return httpx.Response(
                200,
                json={
                    "error": {"code": "ok", "message": ""},
                    "data": {
                        "creator_username": "eraofai8",
                        "creator_nickname": "Era of AI",
                        "privacy_level_options": ["PUBLIC_TO_EVERYONE", "SELF_ONLY"],
                    },
                },
            )
        if url.startswith("https://api.x.com/2/users/me"):
            seen_auth_headers["x_me"] = request.headers.get("Authorization", "")
            return httpx.Response(
                200,
                json={"data": {"id": "445566", "username": "Eraof_Ai", "name": "Era of AI"}},
            )
        if "api.x.com/2/users/445566/mentions" in url:
            seen_auth_headers["x_mentions"] = request.headers.get("Authorization", "")
            return httpx.Response(200, json={"data": [], "meta": {"result_count": 0}})
        if "api.telegram.org/bot123456789:AAH_valid_telegram_bot_secret_token/getMe" in url:
            return httpx.Response(
                200,
                json={"ok": True, "result": {"id": 123456789, "username": "EraOfAiBot", "first_name": "EraOfAI"}},
            )
        if url.startswith("https://oauth2.googleapis.com/token"):
            return httpx.Response(200, json={"access_token": "yt_at", "expires_in": 3600,
                                             "scope": "https://www.googleapis.com/auth/youtube.upload"})
        if url.startswith("https://www.googleapis.com/youtube/v3/channels"):
            return httpx.Response(200, json={"items": [{"snippet": {"title": "Era of AI"}}]})
        if url == "https://gpu.example.internal/freevideo/agent/v1":
            seen_auth_headers["freevideo"] = request.headers.get("Authorization", "")
            return httpx.Response(200, json={"status": "ok", "version": "1.0"})

        return httpx.Response(404, json={"error": f"Unhandled mock path: {path}"})

    monkeypatch.setattr("shutil.which", lambda cmd: "/usr/local/bin/agent-reach" if cmd == "agent-reach" else None)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        results = check_all(env_path=env_file, live_ping=True, client=client)

    assert tuple(results.keys()) == SUPPORTED_PLATFORMS
    for platform, entry in results.items():
        assert REQUIRED_RESULT_KEYS.issubset(entry.keys()), f"Missing keys on {platform}"
        assert entry["configured"] is True, f"{platform} should be configured"
        assert entry["valid"] is True, f"{platform} should be valid: {entry}"

    assert results["facebook"]["account_name"] == "Era of AI"
    assert results["facebook"]["expires_at"] == "never"
    assert "pages_manage_posts" in results["facebook"]["scopes"]
    assert results["instagram"]["account_name"] == "@eraof_ai20"
    assert results["instagram"]["instagram_account_id"] == "17841400001234567"
    assert results["threads"]["account_name"] == "@eraof_ai_threads"
    assert results["tiktok"]["account_name"] == "@eraofai8"
    assert results["x"]["account_name"] == "@Eraof_Ai"
    assert results["x"]["read_mentions_supported"] is True
    assert results["x"]["mode"] == "live"
    assert seen_auth_headers["x_me"].startswith("OAuth ")
    assert seen_auth_headers["x_mentions"].startswith("OAuth ")
    assert results["telegram"]["account_name"] == "@EraOfAiBot"
    assert results["gemini"]["account_name"] == "gemini-3.8-flash"
    assert results["agent_reach"]["mode"] == "local_cli"
    assert results["freevideo"]["mode"] == "live"
    assert seen_auth_headers["freevideo"] == "Bearer fv_secret_token_987654321"


# ---------------------------------------------------------------------------
# 3. check_all() — Empty Env, FreeVideo optional_offline, Agent-Reach fallback
# ---------------------------------------------------------------------------


def test_check_all_unconfigured_and_freevideo_optional_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    env_file = tmp_path / ".env"
    env_file.write_text("# empty config\nPUBLISH_MODE=simulate\n", encoding="utf-8")

    monkeypatch.setattr("shutil.which", lambda _cmd: None)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    def fail_if_called(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"No HTTP calls expected for empty config, got {request.url}")

    with httpx.Client(transport=httpx.MockTransport(fail_if_called)) as client:
        results = check_all(env_path=env_file, live_ping=True, client=client)

    assert tuple(results.keys()) == SUPPORTED_PLATFORMS
    for name in ("facebook", "instagram", "threads", "tiktok", "x", "telegram", "gemini", "agent_reach", "freevideo"):
        assert results[name]["configured"] is False
        assert results[name]["valid"] is False

    fv = results["freevideo"]
    assert fv["status"] == "optional_offline"
    assert fv["mode"] == "optional_offline"
    assert "local multi-scene fallback" in fv["note"].lower()
    assert results["x"]["read_mentions_supported"] is False


def test_check_all_agent_reach_local_bin_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")

    local_bin = tmp_path / ".local" / "bin"
    local_bin.mkdir(parents=True)
    fake_cli = local_bin / "agent-reach"
    fake_cli.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    os.chmod(fake_cli, 0o755)

    monkeypatch.setattr("shutil.which", lambda _cmd: None)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    results = check_all(env_path=env_file, live_ping=False)
    ar = results["agent_reach"]
    assert ar["configured"] is True
    assert ar["valid"] is True
    assert ar["mode"] == "local_cli"
    assert str(fake_cli) in ar["account_name"]


def test_check_all_freevideo_unreachable_falls_back_gracefully(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "FREEVIDEO_URL=https://offline-gpu.example\nFREEVIDEO_TOKEN=secret_fv_tok_12345\n",
        encoding="utf-8",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Service Unavailable secret_fv_tok_12345")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        results = check_all(env_path=env_file, live_ping=True, client=client)

    fv = results["freevideo"]
    assert fv["configured"] is True
    assert fv["valid"] is False
    assert fv["status"] == "optional_offline"
    assert fv["mode"] == "optional_offline"
    assert "local multi-scene fallback" in fv["note"].lower()
    assert "secret_fv_tok_12345" not in fv["note"]


def test_check_all_live_ping_false_makes_zero_http_calls(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "META_PAGE_ACCESS_TOKEN=EAAG_valid_meta_token_1234567890",
                "META_PAGE_ID=12345",
                "THREADS_ACCESS_TOKEN=THQW_valid_threads_token_1234567890",
                "TIKTOK_CLIENT_KEY=tt_key_live",
                "TIKTOK_ACCESS_TOKEN=tt_tok_live",
                "X_BEARER_TOKEN=AAAA_valid_x_bearer_token_1234567890",
                "TELEGRAM_BOT_TOKEN=123456789:AAH_valid_bot_token_12345",
                "FREEVIDEO_URL=https://fv.example",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    def fail_if_called(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"live_ping=False must not make HTTP calls: {request.url}")

    with httpx.Client(transport=httpx.MockTransport(fail_if_called)) as client:
        results = check_all(env_path=env_file, live_ping=False, client=client)

    for p in ("facebook", "instagram", "threads", "tiktok", "x", "telegram", "freevideo"):
        assert results[p]["configured"] is True
        assert results[p]["mode"] == "configured"


# ---------------------------------------------------------------------------
# 4. X Free-Tier Auto-Detection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mentions_status", [403, 402])
def test_x_free_tier_publish_only_auto_detection(tmp_path: Path, mentions_status: int):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "X_BEARER_TOKEN=AAAA_valid_x_bearer_token_1234567890\nX_USERNAME=Eraof_Ai\n",
        encoding="utf-8",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        assert request.headers.get("Authorization") == "Bearer AAAA_valid_x_bearer_token_1234567890"
        if url == "https://api.x.com/2/users/me":
            return httpx.Response(200, json={"data": {"id": "9001", "username": "Eraof_Ai"}})
        if "api.x.com/2/users/9001/mentions" in url:
            return httpx.Response(
                mentions_status,
                json={"title": "Client Forbidden", "detail": "Not enrolled in Basic/Pro tier"},
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        results = check_all(env_path=env_file, live_ping=True, client=client)

    x_res = results["x"]
    assert x_res["configured"] is True
    assert x_res["valid"] is True  # Must NOT fail on Free tier!
    assert x_res["read_mentions_supported"] is False
    assert x_res["mode"] == "publish_only"
    assert x_res["account_name"] == "@Eraof_Ai"
    assert "publish-only" in x_res["note"].lower()


def test_x_invalid_credentials_marks_invalid(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("X_BEARER_TOKEN=AAAA_bad_bearer_token_1234567890\n", encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"title": "Unauthorized", "detail": "Invalid token"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        results = check_all(env_path=env_file, live_ping=True, client=client)

    x_res = results["x"]
    assert x_res["configured"] is True
    assert x_res["valid"] is False
    assert x_res["read_mentions_supported"] is False
    assert x_res["mode"] == "invalid"
    assert "AAAA_bad_bearer_token_1234567890" not in x_res["note"]


# ---------------------------------------------------------------------------
# 5. TikTok is_tiktok_configured() Integration & Meta Version/Redaction
# ---------------------------------------------------------------------------


def test_check_all_uses_is_tiktok_configured_when_env_path_none(monkeypatch: pytest.MonkeyPatch):
    # Isolate DEFAULT_ENV_PATH and env vars so only TikTok runs live
    monkeypatch.setattr(pc, "DEFAULT_ENV_PATH", Path("/nonexistent/.env"))
    for key in (
        "META_PAGE_ACCESS_TOKEN",
        "THREADS_ACCESS_TOKEN",
        "X_API_KEY",
        "X_BEARER_TOKEN",
        "TELEGRAM_BOT_TOKEN",
        "GEMINI_API_KEY",
        "FREEVIDEO_URL",
    ):
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setattr(pc, "is_tiktok_configured", lambda: True)
    monkeypatch.setattr(
        pc,
        "load_persisted_token",
        lambda: {
            "access_token": "tt_persisted_access_token_xyz",
            "open_id": "open_123",
            "expires_at": 1800000000,
            "scope": "video.publish,video.upload",
        },
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "creator_info/query" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "error": {"code": "ok"},
                    "data": {
                        "creator_username": "eraofai_persisted",
                        "privacy_level_options": ["SELF_ONLY"],
                    },
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        results = check_all(env_path=None, live_ping=True, client=client)

    tt = results["tiktok"]
    assert tt["configured"] is True
    assert tt["valid"] is True
    assert tt["account_name"] == "@eraofai_persisted"
    assert tt["expires_at"] == "2027-01-15T08:00:00Z"
    assert "video.publish" in tt["scopes"]


def test_check_all_meta_graph_version_and_secret_redaction_on_errors(tmp_path: Path):
    meta_secret = "EAAG_super_secret_expired_meta_token_999"
    tg_secret = "987654321:AAH_super_secret_telegram_token_999"
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"META_GRAPH_VERSION=v21.0\nMETA_PAGE_ACCESS_TOKEN={meta_secret}\nTELEGRAM_BOT_TOKEN={tg_secret}\n",
        encoding="utf-8",
    )

    seen_urls: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if "graph.facebook.com/v21.0/me" in str(request.url):
            return httpx.Response(
                400,
                json={"error": {"message": f"Expired token {meta_secret}", "code": 190}},
            )
        if "api.telegram.org" in str(request.url):
            raise httpx.ConnectError(f"Failed connecting to https://api.telegram.org/bot{tg_secret}/getMe")
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        results = check_all(env_path=env_file, live_ping=True, client=client)

    assert any("/v21.0/me" in u for u in seen_urls)
    assert results["facebook"]["valid"] is False
    assert meta_secret not in results["facebook"]["note"]
    assert results["telegram"]["valid"] is False
    assert tg_secret not in results["telegram"]["note"]
    assert "[REDACTED]" in results["telegram"]["note"]


# ---------------------------------------------------------------------------
# 6. exchange_meta_long_lived_page_token()
# ---------------------------------------------------------------------------


def test_exchange_meta_long_lived_page_token_auto_discovers_page_and_ig():
    calls: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if "/oauth/access_token" in url:
            assert request.url.params.get("grant_type") == "fb_exchange_token"
            assert request.url.params.get("client_id") == "app_123"
            assert request.url.params.get("client_secret") == "app_secret_xyz"
            assert request.url.params.get("fb_exchange_token") == "short_user_tok_abc"
            return httpx.Response(
                200,
                json={"access_token": "long_lived_user_tok_60d", "token_type": "bearer", "expires_in": 5184000},
            )
        if "/me/accounts" in url:
            assert request.url.params.get("access_token") == "long_lived_user_tok_60d"
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "1399811016543093",
                            "name": "Era of AI Page",
                            "access_token": "EAAG_permanent_page_token_never_expires",
                        }
                    ]
                },
            )
        if "/1399811016543093" in url:
            assert request.url.params.get("fields") == "instagram_business_account"
            assert request.url.params.get("access_token") == "EAAG_permanent_page_token_never_expires"
            return httpx.Response(
                200,
                json={
                    "id": "1399811016543093",
                    "instagram_business_account": {"id": "178414555666777"},
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res = exchange_meta_long_lived_page_token(
            user_token="short_user_tok_abc",
            app_id="app_123",
            app_secret="app_secret_xyz",
            page_id=None,
            graph_version="v20.0",
            client=client,
        )

    assert res["ok"] is True
    assert res["page_access_token"] == "EAAG_permanent_page_token_never_expires"
    assert res["page_id"] == "1399811016543093"
    assert res["page_name"] == "Era of AI Page"
    assert res["instagram_account_id"] == "178414555666777"
    assert res["expires_at"] == "never"
    assert res["env_updates"] == {
        "META_PAGE_ACCESS_TOKEN": "EAAG_permanent_page_token_never_expires",
        "META_PAGE_ID": "1399811016543093",
        "META_INSTAGRAM_ACCOUNT_ID": "178414555666777",
    }
    assert len(calls) == 3


def test_exchange_meta_long_lived_page_token_with_explicit_page_id():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/oauth/access_token" in url:
            return httpx.Response(200, json={"access_token": "long_user_tok", "expires_in": 5184000})
        if "/999000111" in url and request.url.params.get("fields") == "id,name,access_token":
            return httpx.Response(
                200,
                json={"id": "999000111", "name": "Direct Page", "access_token": "perm_page_tok_999"},
            )
        if "/999000111" in url and request.url.params.get("fields") == "instagram_business_account":
            return httpx.Response(
                200,
                json={"id": "999000111", "instagram_business_account": {"id": "1784999"}},
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res = exchange_meta_long_lived_page_token(
            user_token="short_tok",
            app_id="app_1",
            app_secret="secret_1",
            page_id="999000111",
            client=client,
        )

    assert res["ok"] is True
    assert res["page_id"] == "999000111"
    assert res["page_access_token"] == "perm_page_tok_999"
    assert res["instagram_account_id"] == "1784999"


def test_exchange_meta_long_lived_page_token_validation_and_redaction():
    with pytest.raises(ValueError):
        exchange_meta_long_lived_page_token("", "app", "secret")

    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"error": {"message": "Invalid client_secret=very_secret_meta_val and short_tok_secret"}},
        )

    with httpx.Client(transport=httpx.MockTransport(fail_handler)) as client:
        res = exchange_meta_long_lived_page_token(
            user_token="short_tok_secret",
            app_id="app_123",
            app_secret="very_secret_meta_val",
            client=client,
        )

    assert res["ok"] is False
    assert "very_secret_meta_val" not in res["error"]
    assert "short_tok_secret" not in res["error"]


# ---------------------------------------------------------------------------
# 7. update_env_atomic()
# ---------------------------------------------------------------------------


def test_update_env_atomic_preserves_comments_creates_backup_chmod_600_no_leak(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
):
    env_file = tmp_path / ".env"
    original_content = (
        "# Top-level broadcaster config\n"
        "PUBLISH_MODE=simulate\n"
        "\n"
        "# Meta Credentials\n"
        "META_PAGE_ID=old_page_id\n"
        "META_PAGE_ACCESS_TOKEN=old_token_value\n"
        "export UNTOUCHED_KEY=keep_me_intact\n"
    )
    env_file.write_text(original_content, encoding="utf-8")
    os.chmod(env_file, 0o644)  # Deliberately start looser to prove hardening

    secret_val = "ULTRA_SECRET_DO_NOT_LOG_OR_PRINT_987654321"
    with caplog.at_level(logging.DEBUG, logger="platform_connect"):
        out_path = update_env_atomic(
            {
                "META_PAGE_ACCESS_TOKEN": secret_val,
                "META_INSTAGRAM_ACCOUNT_ID": "178414000999",
            },
            env_path=env_file,
        )

    assert out_path == env_file

    # Check backup exists, matches original content, and has 0o600 permissions
    bak_file = tmp_path / ".env.bak"
    assert bak_file.exists()
    assert bak_file.read_text(encoding="utf-8") == original_content
    assert stat.S_IMODE(bak_file.stat().st_mode) == 0o600

    # Check updated .env preserves comments, untouched keys, updates in-place, appends new key, and has 0o600
    updated_text = env_file.read_text(encoding="utf-8")
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    assert "# Top-level broadcaster config" in updated_text
    assert "# Meta Credentials" in updated_text
    assert "PUBLISH_MODE=simulate" in updated_text
    assert "META_PAGE_ID=old_page_id" in updated_text
    assert "export UNTOUCHED_KEY=keep_me_intact" in updated_text
    assert f"META_PAGE_ACCESS_TOKEN={secret_val}" in updated_text
    assert "META_INSTAGRAM_ACCOUNT_ID=178414000999" in updated_text
    assert "old_token_value" not in updated_text

    # No stray temp files left behind
    leftovers = [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []

    # ZERO secret leakage in stdout, stderr, or logs
    captured = capsys.readouterr()
    assert secret_val not in captured.out
    assert secret_val not in captured.err
    assert secret_val not in caplog.text


def test_update_env_atomic_creates_new_file_and_validates_inputs(tmp_path: Path):
    new_env = tmp_path / "subdir" / ".env"
    result_path = update_env_atomic({"TELEGRAM_CHAT_ID": "123456"}, env_path=new_env)

    assert result_path == new_env
    assert new_env.exists()
    assert stat.S_IMODE(new_env.stat().st_mode) == 0o600
    assert not (tmp_path / "subdir" / ".env.bak").exists()
    assert new_env.read_text(encoding="utf-8") == "TELEGRAM_CHAT_ID=123456\n"

    with pytest.raises(ValueError):
        update_env_atomic({"BAD KEY": "val"}, env_path=new_env)
    with pytest.raises(ValueError):
        update_env_atomic({"GOOD_KEY": "line1\nINJECTED=1"}, env_path=new_env)


# ---------------------------------------------------------------------------
# 8. format_status_table()
# ---------------------------------------------------------------------------


def test_format_status_table_clean_ascii_output():
    sample = {
        "facebook": {
            "configured": True,
            "valid": True,
            "status": "online",
            "mode": "live",
            "account_name": "Era of AI",
            "expires_at": "never",
            "scopes": ["pages_manage_posts"],
            "note": "Connected to Facebook Page Era of AI.",
        },
        "x": {
            "configured": True,
            "valid": True,
            "status": "online",
            "mode": "publish_only",
            "account_name": "@Eraof_Ai",
            "expires_at": None,
            "scopes": ["tweet.write"],
            "read_mentions_supported": False,
            "note": "Connected to X @Eraof_Ai (Free tier / publish-only).",
        },
        "freevideo": {
            "configured": False,
            "valid": False,
            "status": "optional_offline",
            "mode": "optional_offline",
            "account_name": None,
            "expires_at": None,
            "scopes": [],
            "note": "Optional FreeVideo GPU server offline; using local multi-scene fallback.",
        },
        "threads": {
            "configured": False,
            "valid": False,
            "status": "unconfigured",
            "mode": "simulated",
            "account_name": None,
            "expires_at": None,
            "scopes": [],
            "note": "THREADS_ACCESS_TOKEN not set.",
        },
    }

    table = format_status_table(sample)
    assert all(ord(ch) < 128 for ch in table), "Table should be clean ASCII"
    assert "Platform" in table
    assert "facebook" in table
    assert "Era of AI" in table
    assert "OK (PUBLISH_ONLY)" in table
    assert "OPTIONAL_OFFLINE" in table
    assert "UNCONFIGURED" in table
    assert "Summary: 2/4 ready" in table


# ---------------------------------------------------------------------------
# 9. interactive_setup()
# ---------------------------------------------------------------------------


def test_interactive_setup_meta_exchange_uses_getpass_persists_and_validates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
):
    env_file = tmp_path / ".env"
    env_file.write_text("# existing\nPUBLISH_MODE=auto\n", encoding="utf-8")

    inputs = iter(["y", "app_id_555", ""])
    secrets = iter(["meta_secret_top_secret_abc", "short_user_tok_secret_xyz"])
    secret_prompts_seen: List[str] = []

    def fake_input(prompt: str = "") -> str:
        return next(inputs)

    def fake_getpass(prompt: str = "") -> str:
        secret_prompts_seen.append(prompt)
        return next(secrets)

    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.setattr("getpass.getpass", fake_getpass)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/oauth/access_token" in url:
            return httpx.Response(200, json={"access_token": "long_user_tok_hidden_777", "expires_in": 5184000})
        if "/me/accounts" in url:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "555000111",
                            "name": "Era of AI Official",
                            "access_token": "EAAG_perm_page_secret_token_888999",
                        }
                    ]
                },
            )
        if "/555000111" in url and "instagram_business_account" in url:
            return httpx.Response(
                200,
                json={
                    "id": "555000111",
                    "instagram_business_account": {"id": "17841400888", "username": "eraof_ai20"},
                },
            )
        if "/v20.0/me" in url:
            return httpx.Response(200, json={"id": "555000111", "name": "Era of AI Official"})
        if "/debug_token" in url:
            return httpx.Response(
                200,
                json={"data": {"is_valid": True, "expires_at": 0, "scopes": ["pages_manage_posts"]}},
            )
        return httpx.Response(404)

    with caplog.at_level(logging.DEBUG, logger="platform_connect"):
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            res = interactive_setup(platform="meta", env_path=env_file, client=client)

    assert res["ok"] is True
    assert res["platform"] == "meta"
    assert len(secret_prompts_seen) == 2
    assert "META_PAGE_ACCESS_TOKEN" in res["updated_keys"]
    assert "META_PAGE_ID" in res["updated_keys"]
    assert "META_INSTAGRAM_ACCOUNT_ID" in res["updated_keys"]
    assert res["validation"]["facebook"]["valid"] is True
    assert res["validation"]["instagram"]["valid"] is True

    # Verify atomic persistence, backup, and 0o600 permissions
    assert (tmp_path / ".env.bak").exists()
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / ".env.bak").stat().st_mode) == 0o600
    persisted = env_file.read_text(encoding="utf-8")
    assert "META_PAGE_ACCESS_TOKEN=EAAG_perm_page_secret_token_888999" in persisted
    assert "META_PAGE_ID=555000111" in persisted
    assert "META_INSTAGRAM_ACCOUNT_ID=17841400888" in persisted
    assert "# existing" in persisted

    # Verify ZERO secret values leaked to stdout/stderr/logs/table
    captured = capsys.readouterr()
    combined_output = captured.out + captured.err + caplog.text + res["table"]
    for leaked in (
        "meta_secret_top_secret_abc",
        "short_user_tok_secret_xyz",
        "long_user_tok_hidden_777",
        "EAAG_perm_page_secret_token_888999",
    ):
        assert leaked not in combined_output


def test_interactive_setup_threads_auto_discovers_and_persists_user_id(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("PUBLISH_MODE=auto\n", encoding="utf-8")

    inputs = iter([""])  # leave THREADS_USER_ID blank for auto-discovery
    secrets = iter(["THQW_live_threads_secret_token_12345"])
    emitted: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "graph.threads.net/v1.0/me" in str(request.url):
            return httpx.Response(200, json={"id": "99881122", "username": "eraof_ai"})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res = interactive_setup(
            platform="threads",
            env_path=env_file,
            input_fn=lambda _p: next(inputs),
            secret_fn=lambda _p: next(secrets),
            output_fn=emitted.append,
            client=client,
        )

    assert res["ok"] is True
    assert "THREADS_ACCESS_TOKEN" in res["updated_keys"]
    assert "THREADS_USER_ID" in res["updated_keys"]
    assert "THREADS_USER_ID=99881122" in env_file.read_text(encoding="utf-8")
    assert "THQW_live_threads_secret_token_12345" not in "\n".join(emitted)


def test_interactive_setup_menu_cancel(tmp_path: Path):
    emitted: List[str] = []
    res = interactive_setup(
        platform=None,
        env_path=tmp_path / ".env",
        input_fn=lambda _p: "q",
        output_fn=emitted.append,
    )
    assert res["ok"] is False
    assert res["cancelled"] is True


def test_check_tiktok_auto_refreshes_on_401_and_ignores_mock_tok123(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(pc, "DEFAULT_ENV_PATH", Path("/nonexistent/.env"))
    monkeypatch.setattr(pc, "is_tiktok_configured", lambda: True)
    monkeypatch.setattr(
        pc,
        "load_persisted_token",
        lambda: {
            "access_token": "tok_123",
            "refresh_token": "rft_valid_refresh_token_123456",
            "open_id": "open_123",
        },
    )
    monkeypatch.setenv("TIKTOK_ACCESS_TOKEN", "act_expired_real_token_123456")
    monkeypatch.setenv("TIKTOK_REFRESH_TOKEN", "rft_valid_refresh_token_123456")

    def fake_ensure(client=None, force_refresh=False):
        assert force_refresh is True
        return "act_refreshed_fresh_token_987654"

    monkeypatch.setattr(pc, "ensure_tiktok_token", fake_ensure)

    seen_auths: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization", "")
        seen_auths.append(auth)
        if auth == "Bearer act_expired_real_token_123456":
            return httpx.Response(401, json={"error": {"code": "access_token_invalid", "message": "expired"}})
        if auth == "Bearer act_refreshed_fresh_token_987654":
            return httpx.Response(
                200,
                json={
                    "error": {"code": "ok"},
                    "data": {"creator_username": "eraofai8", "privacy_level_options": ["PUBLIC_TO_EVERYONE"]},
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res = pc._check_tiktok(
            {
                "TIKTOK_ACCESS_TOKEN": "act_expired_real_token_123456",
                "TIKTOK_REFRESH_TOKEN": "rft_valid_refresh_token_123456",
            },
            env_path=None,
            live_ping=True,
            client=client,
        )

    assert seen_auths == [
        "Bearer act_expired_real_token_123456",
        "Bearer act_refreshed_fresh_token_987654",
    ]
    assert res["valid"] is True
    assert res["account_name"] == "@eraofai8"


def test_interactive_setup_meta_prefills_existing_page_id_on_enter(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("META_PAGE_ID=1399811016543093\n", encoding="utf-8")

    # Direct Page Token flow ('n'), empty Enter for Page ID -> uses 1399811016543093, empty IG -> auto-discovers
    inputs = iter(["n", "", ""])
    secrets = iter(["EAAG_direct_page_token_secret_123456"])
    prompts_seen: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/v20.0/me" in url:
            return httpx.Response(200, json={"id": "1399811016543093", "name": "Era of AI"})
        if "/debug_token" in url:
            return httpx.Response(200, json={"data": {"is_valid": True, "expires_at": 0, "scopes": ["pages_manage_posts"]}})
        if "/1399811016543093" in url:
            return httpx.Response(
                200,
                json={
                    "id": "1399811016543093",
                    "instagram_business_account": {"id": "17841400999", "username": "eraof_ai20"},
                },
            )
        return httpx.Response(404)

    def capture_input(p: str) -> str:
        prompts_seen.append(p)
        return next(inputs)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res = interactive_setup(
            platform="facebook",
            env_path=env_file,
            input_fn=capture_input,
            secret_fn=lambda _p: next(secrets),
            output_fn=lambda _m: None,
            client=client,
        )

    assert res["ok"] is True
    assert any("1399811016543093" in p for p in prompts_seen)
    saved = env_file.read_text(encoding="utf-8")
    assert "META_PAGE_ID=1399811016543093" in saved
    assert "META_INSTAGRAM_ACCOUNT_ID=17841400999" in saved
