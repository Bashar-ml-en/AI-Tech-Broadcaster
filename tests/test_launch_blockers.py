"""Launch blockers: hosting, JPEG, multi-frame Stories, AI labels, AI-call budget. All HTTP is mocked."""
import json

import httpx
import pytest
from PIL import Image

from src import llm_client, pipeline, publisher_meta as meta, publisher_x, r2_storage


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture
def ig(monkeypatch):
    monkeypatch.setattr(meta, "get_instagram_id", lambda c=None: "ig1")
    monkeypatch.setattr(meta, "fetch_permalink", lambda *a: "https://instagram.com/p/x")
    calls = []

    def handler(req):
        form = dict(httpx.QueryParams(req.content.decode())) if req.content else {}
        calls.append((req.url.path.rsplit("/", 1)[-1], form))
        return httpx.Response(200, json={"id": f"id{len(calls)}"})
    return calls, _client(handler)


def test_png_becomes_jpeg_and_unverified_links_are_not_hosted(monkeypatch, tmp_path):
    src = tmp_path / "slide.png"
    Image.new("RGBA", (1080, 1350), (10, 20, 30, 128)).save(src)
    monkeypatch.setattr(r2_storage, "STAGING_DIR", tmp_path)
    monkeypatch.setattr(r2_storage, "PUBLIC_URL", "https://site.example")
    monkeypatch.setattr(r2_storage, "is_r2_configured", lambda: True)
    put = []
    monkeypatch.setattr(r2_storage, "get_s3_client", lambda: type("C", (), {"put_object": lambda s, **k: put.append(k)})())
    monkeypatch.setattr(r2_storage, "verify_public_url", lambda u, **k: False)
    ref = r2_storage.stage_media_asset(str(src), "renders/slide.png")
    assert ref["hosted"] is False and ref["public_url"] is None  # used to claim a dead link was hosted
    monkeypatch.setattr(r2_storage, "verify_public_url", lambda u, **k: True)
    ref = r2_storage.stage_media_asset(str(src), "renders/slide.png")
    assert ref["hosted"] and ref["public_url"].endswith("/renders/slide.jpg")
    assert put[-1]["ContentType"] == "image/jpeg" and Image.open(ref["local_path"]).format == "JPEG"


def test_web_page_is_not_mistaken_for_media(monkeypatch):
    real = httpx.Client
    for ctype, ok in (("text/html", False), ("image/jpeg", True)):
        monkeypatch.setattr(r2_storage.httpx, "Client", lambda ctype=ctype, **k: real(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, headers={"content-type": ctype}))))
        assert r2_storage.verify_public_url("https://x.example/a.jpg") is ok


def test_instagram_story_publishes_every_frame_in_order(ig):
    calls, client = ig
    urls = [f"https://cdn/f{i}.jpg" for i in range(6)]
    res = meta.publish_instagram_story_frames(urls, client=client)
    assert res["status"] == "published" and res["note"] == "story_frames:6/6"
    assert [f["image_url"] for p, f in calls if "image_url" in f] == urls


def test_story_stops_at_first_failure_and_is_honest(monkeypatch):
    n = {"i": 0}

    def fake(url, client=None):
        n["i"] += 1
        return {"status": "published", "remote_id": "a"} if n["i"] < 3 else {"status": "failed", "error_code": "E"}
    monkeypatch.setattr(meta, "publish_instagram_story", fake)
    res = meta.publish_instagram_story_frames(["u"] * 6)
    assert res["note"].startswith("story_frames:2/6 stopped") and n["i"] == 3
    n["i"] = 5
    assert meta.publish_instagram_story_frames(["u"])["status"] == "failed"


def test_ai_label_on_parent_only_and_incomplete_decks_never_publish(ig):
    calls, client = ig
    assert meta.publish_instagram_carousel(["https://c/1.jpg", "https://c/2.jpg"], "cap", client=client)["status"] == "published"
    kids = [f for _, f in calls if f.get("is_carousel_item")]
    parent = next(f for _, f in calls if f.get("media_type") == "CAROUSEL")
    assert parent["is_ai_generated"] == "true" and not any("is_ai_generated" in k for k in kids)
    seen = []

    def one_bad(req):
        seen.append(req.url.path)
        return httpx.Response(400 if len(seen) == 2 else 200, json={"id": "x"})
    res = meta.publish_instagram_carousel([f"https://c/{i}.jpg" for i in range(4)], "cap", client=_client(one_bad))
    assert res["status"] == "failed" and not any("media_publish" in p for p in seen)


def test_facebook_gets_all_slides_and_label():
    from src.first_comment import label_facebook_ai
    calls = []

    def handler(req):
        calls.append((str(req.url.path), dict(httpx.QueryParams(req.content.decode()))))
        return httpx.Response(200, json={"id": f"p{len(calls)}"})
    res = meta.publish_facebook_multi_photo([f"https://c/{i}.jpg" for i in range(4)], "cap", client=_client(handler))
    feed = calls[-1][1]
    assert res["status"] == "published" and sum(k.startswith("attached_media") for k in feed) == 4
    import os
    os.environ["META_PAGE_ACCESS_TOKEN"] = "fake"
    assert label_facebook_ai({"status": "published", "mode": "live", "remote_id": "1_2"}, _client(handler)) == "ai_label:ok"
    assert calls[-1][0] == "/v27.0/1_2" and calls[-1][1]["is_ai_generated"] == "true"
    assert label_facebook_ai({"status": "simulated", "mode": "simulated", "remote_id": "1"}) is None


def test_x_and_threads_send_label():
    import inspect
    from src import publisher_threads
    assert 'tweet_payload["made_with_ai"] = True' in inspect.getsource(publisher_x.publish_to_x)
    src = inspect.getsource(publisher_threads.publish_to_threads)
    assert src.count('"is_made_with_ai": "true"') == 4
    child = src[src.index("child_payload = {"):src.index("child_resp")]
    assert "is_made_with_ai" not in child


DAILY = {"error": {"details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]},
                                {"retryDelay": "3189s"}]}}


def test_daily_quota_fails_fast_and_is_remembered(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("DIRECTOR_MODEL", "only-model")
    monkeypatch.setenv("LLM_WRITER_MODELS", "only-model")
    hits = []
    factory = lambda: _client(lambda r: hits.append(1) or httpx.Response(429, json=DAILY))  # noqa: E731
    for _ in range(2):
        with pytest.raises(llm_client.LLMQuotaExhausted):
            llm_client.generate_json("p", client_factory=factory, sleep=lambda s: pytest.fail("must not retry"))
    assert len(hits) == 1 and llm_client.quota_blocked_until()
    monkeypatch.setenv("DIRECTOR_MODEL", "another-model")
    assert llm_client.quota_blocked_until() is None


def test_cycle_stops_before_work_when_quota_gone(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setattr(pipeline, "CYCLE_LOCK_PATH", tmp_path / "l")
    monkeypatch.setattr(llm_client, "quota_blocked_until", lambda now=None: 1.0)
    monkeypatch.setattr(pipeline, "harvest_candidate_stories", lambda: pytest.fail("must not harvest"))
    assert pipeline.execute_broadcast_cycle("post")["status"] == "llm_quota_exhausted"


@pytest.mark.parametrize("override,expected", [(False, 3), (True, 0)])
def test_curation_call_budget(monkeypatch, tmp_path, override, expected):
    monkeypatch.setenv("ALLOW_TEMPLATE_SCRIPTS", "true")
    monkeypatch.setattr(pipeline, "CYCLE_LOCK_PATH", tmp_path / "l")
    monkeypatch.setattr(pipeline, "is_already_covered", lambda *a: False)
    cands = [{"url": f"https://openai.com/{i}", "headline": f"H{i}", "summary": "s", "tier": 1} for i in range(20)]
    monkeypatch.setattr(pipeline, "harvest_candidate_stories", lambda: cands)
    calls = []
    monkeypatch.setattr(pipeline, "score_story_curation", lambda *a: calls.append(1) or {"scores": {"total": 1}})

    class Stop(Exception):
        pass

    def stop(*a, **k):
        raise Stop
    monkeypatch.setattr(pipeline, "fetch_story_content", stop)
    try:
        pipeline.execute_broadcast_cycle("post", candidates_override=cands[:1] if override else None)
    except Stop:
        pass
    assert len(calls) == expected
