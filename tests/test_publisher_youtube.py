"""Tests for the YouTube Shorts publisher (all HTTP mocked)."""

import json
from pathlib import Path

import httpx
import pytest

from src import publisher_youtube as yt


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "cid-123456789")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "csecret-123456789")
    monkeypatch.setenv("YOUTUBE_REFRESH_TOKEN", "rtok-123456789")
    monkeypatch.setenv("PUBLISH_MODE", "live")
    monkeypatch.setenv("YOUTUBE_COOLDOWN_PATH", str(tmp_path / "yt_cd.json"))
    monkeypatch.setattr(yt, "_token_cache", {"token": None, "expires_at": 0.0})
    monkeypatch.setattr(yt, "_video_duration", lambda p: 30.0)
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"\x00" * 1000)
    return tmp_path, video


def _record(**kw):
    caps = {"youtube": "DeepSeek releases V5 with open weights\n\nDeepSeek put V5 on Hugging Face. #DeepSeek #AI"}
    rec = {"id": 7, "format_type": "reel", "headline": "DeepSeek V5", "captions_json": json.dumps(caps),
           "source_url": "https://huggingface.co/deepseek-ai/DeepSeek-V5"}
    rec.update(kw)
    return rec


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def _happy_handler(seen, privacy="public"):
    def handler(req):
        seen.append(req)
        if str(req.url).startswith(yt.TOKEN_URL):
            return httpx.Response(200, json={"access_token": "at-1", "expires_in": 3600})
        if req.method == "POST" and str(req.url).startswith(yt.UPLOAD_URL):
            return httpx.Response(200, headers={"Location": "https://upload.example/session/1"})
        if req.method == "PUT":
            return httpx.Response(200, json={"id": "abc123", "status": {"privacyStatus": privacy}})
        return httpx.Response(404)
    return handler


def test_metadata_shorts_title_disclosure_and_source():
    md = yt.build_metadata(_record())
    assert md["snippet"]["title"].startswith("DeepSeek releases V5")
    assert "#Shorts" in md["snippet"]["title"] and len(md["snippet"]["title"]) <= 100
    assert "#DeepSeek" not in md["snippet"]["title"]
    assert "Source: https://huggingface.co" in md["snippet"]["description"]
    assert md["status"]["containsSyntheticMedia"] is True
    assert md["status"]["selfDeclaredMadeForKids"] is False
    assert md["snippet"]["categoryId"] == "28"
    assert "DeepSeek" in md["snippet"]["tags"]


def test_live_upload_success(env):
    _, video = env
    seen = []
    res = yt.publish_to_youtube(_record(), media={"local_path": str(video)}, client=_client(_happy_handler(seen)))
    assert res["status"] == "published" and res["remote_id"] == "abc123"
    assert res["permalink"] == "https://youtube.com/shorts/abc123"
    init = next(r for r in seen if r.method == "POST" and "upload" in str(r.url))
    assert init.headers["Authorization"] == "Bearer at-1"
    assert json.loads(init.content)["status"]["containsSyntheticMedia"] is True
    put = next(r for r in seen if r.method == "PUT")
    assert put.headers["Content-Range"] == "bytes 0-999/1000"


def test_unverified_app_forced_private_is_draft(env):
    _, video = env
    res = yt.publish_to_youtube(_record(), media={"local_path": str(video)},
                                client=_client(_happy_handler([], privacy="private")))
    assert res["status"] == "draft" and res["permalink"] is None
    assert "unverified" in res["note"]


def test_quota_exceeded_sets_cooldown_and_skips(env):
    _, video = env

    def handler(req):
        if str(req.url).startswith(yt.TOKEN_URL):
            return httpx.Response(200, json={"access_token": "at", "expires_in": 3600})
        return httpx.Response(403, json={"error": {"errors": [{"reason": "quotaExceeded"}]}})

    res = yt.publish_to_youtube(_record(), media={"local_path": str(video)}, client=_client(handler))
    assert res["status"] == "skipped" and res["error_code"] == "YOUTUBE_QUOTA"
    assert yt.get_cooldown() is not None
    calls = []
    res2 = yt.publish_to_youtube(_record(), media={"local_path": str(video)},
                                 client=_client(lambda r: calls.append(r) or httpx.Response(500)))
    assert res2["error_code"] == "YOUTUBE_COOLDOWN" and calls == []


def test_401_refreshes_token_once(env):
    _, video = env
    state = {"init": 0}

    def handler(req):
        if str(req.url).startswith(yt.TOKEN_URL):
            return httpx.Response(200, json={"access_token": f"at-{state['init']}", "expires_in": 3600})
        if req.method == "POST":
            state["init"] += 1
            if state["init"] == 1:
                return httpx.Response(401, json={})
            return httpx.Response(200, headers={"Location": "https://upload.example/s"})
        return httpx.Response(201, json={"id": "v2", "status": {"privacyStatus": "public"}})

    res = yt.publish_to_youtube(_record(), media={"local_path": str(video)}, client=_client(handler))
    assert res["status"] == "published" and state["init"] == 2


def test_skips_non_reels_and_simulates(env, monkeypatch):
    _, video = env
    assert yt.publish_to_youtube(_record(format_type="post"), media={"local_path": str(video)})["status"] == "skipped"
    monkeypatch.setenv("PUBLISH_MODE", "simulate")
    res = yt.publish_to_youtube(_record(), media={"local_path": str(video)},
                                client=_client(lambda r: pytest.fail("no HTTP in simulate")))
    assert res["status"] == "simulated" and "rtok" not in json.dumps(res)


def test_too_long_rejected(env, monkeypatch):
    _, video = env
    monkeypatch.setattr(yt, "_video_duration", lambda p: 240.0)
    res = yt.publish_to_youtube(_record(), media={"local_path": str(video)},
                                client=_client(_happy_handler([])))
    assert res["error_code"] == "TOO_LONG_FOR_SHORTS"


def test_statistics_and_dispatcher_routing(env, monkeypatch):
    def handler(req):
        if str(req.url).startswith(yt.TOKEN_URL):
            return httpx.Response(200, json={"access_token": "at", "expires_in": 3600})
        return httpx.Response(200, json={"items": [{"statistics": {"viewCount": "1200", "likeCount": "88", "commentCount": "9"}}]})

    stats = yt.fetch_youtube_statistics("abc123", client=_client(handler))
    assert stats["views"] == 1200 and stats["likes"] == 88 and stats["data_source"] == "real"

    from src import publisher_autonomous
    called = {}
    monkeypatch.setattr(yt, "publish_to_youtube",
                        lambda rec, media=None: called.setdefault("media", media) or {"platform": "youtube", "status": "published"})
    _, video = env
    publisher_autonomous._run_platform_worker("youtube", _record(),
                                              [{"local_path": "slide.png"}, {"local_path": str(video)}], "live")
    assert called["media"]["local_path"] == str(video)
