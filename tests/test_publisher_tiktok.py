"""
Tests for Native TikTok Content Posting API v2 Publisher using httpx.MockTransport.
"""

from pathlib import Path
import httpx
from src.publisher_tiktok import (
    publish_to_tiktok,
    calculate_chunks,
    build_tiktok_title,
    resolve_tiktok_permalink,
    diagnose_tiktok_connection,
)


def test_tiktok_skips_non_reel_formats():
    res_post = publish_to_tiktok({"format_type": "post", "headline": "Test Post"})
    assert res_post["status"] == "skipped"
    assert res_post["error_code"] == "FORMAT_UNSUPPORTED"

    res_story = publish_to_tiktok({"format_type": "story", "headline": "Test Story"})
    assert res_story["status"] == "skipped"
    assert res_story["error_code"] == "FORMAT_UNSUPPORTED"


def test_tiktok_calculate_chunks_math():
    # Small file (under 64MB) -> 1 chunk
    chunk_size, total_chunks = calculate_chunks(15 * 1024 * 1024)
    assert total_chunks == 1
    assert chunk_size == 15 * 1024 * 1024

    # Large file (80MB) -> chunked by 10MB
    chunk_size, total_chunks = calculate_chunks(80 * 1024 * 1024)
    assert total_chunks == 8
    assert chunk_size == 10 * 1024 * 1024


def test_tiktok_simulation_mode(monkeypatch):
    monkeypatch.setenv("PUBLISH_MODE", "simulate")
    post = {"format_type": "reel", "headline": "Simulated TikTok Reel"}
    res = publish_to_tiktok(post, media=None)
    assert res["status"] == "simulated"
    assert res["platform"] == "tiktok"
    assert res["request_preview"]["video_init"]["post_info"]["is_aigc"] is True


def test_tiktok_mock_transport_unaudited_fallback(monkeypatch, tmp_path):
    monkeypatch.setenv("PUBLISH_MODE", "live")
    monkeypatch.setattr("src.publisher_tiktok.TOKEN_STORAGE_PATH", tmp_path / "tiktok_token.json")
    monkeypatch.setattr("src.publisher_tiktok.env_path", tmp_path / ".env")
    monkeypatch.setattr("src.publisher_tiktok.TIKTOK_CLIENT_KEY", "tt_client_key_123")
    monkeypatch.setattr("src.publisher_tiktok.TIKTOK_ACCESS_TOKEN", "tt_access_token_123")
    monkeypatch.delenv("TIKTOK_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("TIKTOK_REFRESH_TOKEN", raising=False)
    monkeypatch.delenv("TIKTOK_CLIENT_KEY", raising=False)
    monkeypatch.delenv("TIKTOK_CLIENT_SECRET", raising=False)

    # Create small test mp4 file
    test_video = tmp_path / "test.mp4"
    test_video.write_bytes(b"\x00" * 1024 * 1024)  # 1MB dummy bytes

    def mock_handler(request: httpx.Request):
        url = str(request.url)
        if "/creator_info/query/" in url:
            # Unaudited app returns only SELF_ONLY
            return httpx.Response(200, json={
                "data": {
                    "privacy_level_options": ["SELF_ONLY"],
                    "duet_disabled": False
                },
                "error": {"code": "ok", "message": ""}
            })
        if "/video/init/" in url:
            return httpx.Response(200, json={
                "data": {
                    "publish_id": "v_pub_tiktok_777",
                    "upload_url": "https://upload.tiktok.com/put_bytes"
                },
                "error": {"code": "ok", "message": ""}
            })
        if "put_bytes" in url and request.method == "PUT":
            return httpx.Response(200)
        if "/status/fetch/" in url:
            return httpx.Response(200, json={
                "data": {"status": "PUBLISH_COMPLETE"},
                "error": {"code": "ok", "message": ""}
            })
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(mock_handler))
    media = {"local_path": str(test_video), "hosted": False}
    post = {"format_type": "reel", "headline": "Live TikTok Reel"}

    res = publish_to_tiktok(post, media=media, client=client)
    assert res["status"] == "published"
    assert res["remote_id"] == "v_pub_tiktok_777"
    assert res["note"] == "private_unaudited_app"


def test_resolve_tiktok_permalink_and_diagnose(monkeypatch, tmp_path):
    monkeypatch.setattr("src.publisher_tiktok.TOKEN_STORAGE_PATH", tmp_path / "tiktok_token.json")
    monkeypatch.setattr("src.publisher_tiktok.env_path", tmp_path / ".env")
    monkeypatch.setattr("src.publisher_tiktok.TIKTOK_CLIENT_KEY", "sb_test_client_key_123")
    monkeypatch.setattr("src.publisher_tiktok.TIKTOK_CLIENT_SECRET", "tt_test_secret_123")
    monkeypatch.setattr("src.publisher_tiktok.TIKTOK_REFRESH_TOKEN", "rft_test_refresh_token_12345")
    monkeypatch.setattr("src.publisher_tiktok.TIKTOK_ACCESS_TOKEN", "act_test_access_token_12345")
    monkeypatch.delenv("TIKTOK_REFRESH_TOKEN", raising=False)
    monkeypatch.delenv("TIKTOK_ACCESS_TOKEN", raising=False)

    url1 = resolve_tiktok_permalink("v_pub_file~v2-1.7697546097510467605", "eraofai8")
    assert url1 == "https://www.tiktok.com/@eraofai8/video/7697546097510467605"

    url2 = resolve_tiktok_permalink("v_pub_tiktok_777", None, ["999888777"])
    assert url2 == "https://www.tiktok.com/video/999888777"

    def mock_diag_handler(request: httpx.Request):
        if "/creator_info/query/" in str(request.url):
            return httpx.Response(200, json={
                "data": {
                    "creator_username": "eraofai8",
                    "creator_nickname": "Ai_updats",
                    "privacy_level_options": ["FOLLOWER_OF_CREATOR", "SELF_ONLY"],
                    "max_video_post_duration_sec": 3600
                },
                "error": {"code": "ok", "message": ""}
            })
        return httpx.Response(200, json={"access_token": "act_refreshed_valid_token_987654"})

    client = httpx.Client(transport=httpx.MockTransport(mock_diag_handler))
    diag = diagnose_tiktok_connection(client=client)
    assert diag["configured"] is True
    assert diag["username"] == "eraofai8"
    assert diag["is_permanent"] is True


def test_load_persisted_token_strips_mock_tok123_and_refreshes_with_env(monkeypatch, tmp_path):
    import json
    from src.publisher_tiktok import ensure_tiktok_token, load_persisted_token

    tok_file = tmp_path / "tiktok_token.json"
    env_file = tmp_path / ".env"
    tok_file.write_text(
        json.dumps({
            "access_token": "tok_123",
            "refresh_token": "rft.real_refresh_token_123456789012345",
            "expires_at": 9999999999,
            "open_id": "-000open_id",
        }),
        encoding="utf-8",
    )
    env_file.write_text(
        "\n".join([
            "TIKTOK_CLIENT_KEY=sb_real_key_123456",
            "TIKTOK_CLIENT_SECRET=real_secret_1234567890",
            "TIKTOK_ACCESS_TOKEN=act.old_real_access_token_1234567890",
            "TIKTOK_REFRESH_TOKEN=rft.real_refresh_token_123456789012345",
            "TIKTOK_OPEN_ID=-000open_id",
        ]) + "\n",
        encoding="utf-8",
    )

    monkeypatch.setattr("src.publisher_tiktok.TOKEN_STORAGE_PATH", tok_file)
    monkeypatch.setattr("src.publisher_tiktok.env_path", env_file)
    monkeypatch.setattr("src.publisher_tiktok.TIKTOK_CLIENT_KEY", "")
    monkeypatch.setattr("src.publisher_tiktok.TIKTOK_CLIENT_SECRET", "")
    monkeypatch.setattr("src.publisher_tiktok.TIKTOK_ACCESS_TOKEN", "")
    monkeypatch.setattr("src.publisher_tiktok.TIKTOK_REFRESH_TOKEN", "")
    for key in ("TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET", "TIKTOK_ACCESS_TOKEN", "TIKTOK_REFRESH_TOKEN"):
        monkeypatch.delenv(key, raising=False)

    cleaned = load_persisted_token()
    assert "access_token" not in cleaned
    assert "expires_at" not in cleaned
    assert cleaned["refresh_token"] == "rft.real_refresh_token_123456789012345"

    def mock_refresh(request: httpx.Request):
        assert "/v2/oauth/token/" in str(request.url)
        return httpx.Response(200, json={
            "access_token": "act.new_fresh_access_token_987654321",
            "refresh_token": "rft.new_rotated_refresh_token_987654321",
            "open_id": "-000open_id",
            "expires_in": 86400,
            "refresh_expires_in": 31536000,
        })

    client = httpx.Client(transport=httpx.MockTransport(mock_refresh))
    refreshed = ensure_tiktok_token(client=client, force_refresh=True)
    assert refreshed == "act.new_fresh_access_token_987654321"

    saved_tok = json.loads(tok_file.read_text(encoding="utf-8"))
    assert saved_tok["access_token"] == "act.new_fresh_access_token_987654321"
    assert saved_tok["refresh_token"] == "rft.new_rotated_refresh_token_987654321"

    updated_env = env_file.read_text(encoding="utf-8")
    assert "TIKTOK_ACCESS_TOKEN=act.new_fresh_access_token_987654321" in updated_env
    assert "TIKTOK_REFRESH_TOKEN=rft.new_rotated_refresh_token_987654321" in updated_env

