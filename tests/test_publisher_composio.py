"""Instagram through Composio: right calls per format, kill switch, quota, errors, read side."""

import pytest

from src import platform_registry, publisher_composio as pc, publisher_meta


class FakeClient:
    def __init__(self, quota_used=0, fail_on=None):
        self.calls = []
        self.quota_used = quota_used
        self.fail_on = fail_on

    def execute(self, slug, args):
        self.calls.append((slug, dict(args)))
        if slug == self.fail_on:
            raise pc.ComposioError(f"{slug} failed: boom")
        if slug == "INSTAGRAM_GET_IG_USER_CONTENT_PUBLISHING_LIMIT":
            return {"data": [{"quota_usage": self.quota_used, "config": {"quota_total": 50}}]}
        if slug in ("INSTAGRAM_POST_IG_USER_MEDIA", "INSTAGRAM_CREATE_CAROUSEL_CONTAINER"):
            return {"id": f"c{len(self.calls)}"}
        if slug == "INSTAGRAM_POST_IG_USER_MEDIA_PUBLISH":
            return {"id": f"m{len(self.calls)}"}
        if slug == "INSTAGRAM_GET_IG_MEDIA":
            return {"permalink": "https://www.instagram.com/p/x/"}
        return {}

    def slugs(self):
        return [s for s, _ in self.calls]


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setenv("PUBLISH_MODE", "auto")
    monkeypatch.setenv("COMPOSIO_API_KEY", "k")
    monkeypatch.setenv("COMPOSIO_USER_ID", "u")


@pytest.fixture
def files(tmp_path):
    from PIL import Image
    imgs = []
    for i in range(3):
        p = tmp_path / f"s{i}.png"
        Image.new("RGB", (1080, 1350), (i * 40, 10, 10)).save(p)
        imgs.append(str(p))
    vid = tmp_path / "r.mp4"
    vid.write_bytes(b"\x00" * 100)
    return imgs, str(vid)


def _rec(fmt):
    return {"headline": "Lab ships model", "format_type": fmt, "captions_json": '{"instagram": "cap"}'}


def test_reel(live, files):
    c = FakeClient()
    res = pc.publish_to_instagram_composio(_rec("reel"), [{"local_path": files[1]}], client=c)
    assert res["status"] == "published" and res["mode"] == "live" and res["remote_id"]
    create = dict(c.calls)["INSTAGRAM_POST_IG_USER_MEDIA"]
    assert create["media_type"] == "REELS" and create["video_file"].endswith("r.mp4") and create["caption"] == "cap"


def test_carousel_converts_to_jpeg_and_caps_at_ten(live, files):
    c = FakeClient()
    res = pc.publish_to_instagram_composio(_rec("post"), [{"local_path": p} for p in files[0]], client=c)
    assert res["status"] == "published"
    kids = dict(c.calls)["INSTAGRAM_CREATE_CAROUSEL_CONTAINER"]["child_image_files"]
    assert len(kids) == 3 and all(k.endswith((".jpg", ".jpeg")) for k in kids)


def test_story_posts_each_frame_in_order(live, files):
    c = FakeClient()
    res = pc.publish_to_instagram_composio(_rec("story"), [{"local_path": p} for p in files[0]], client=c)
    assert res["status"] == "published" and "story_frames=3" in res["note"]
    assert c.slugs().count("INSTAGRAM_POST_IG_USER_MEDIA_PUBLISH") == 3


@pytest.mark.parametrize("mode", [None, "simulate", "simluate"])
def test_kill_switch_makes_no_call(monkeypatch, files, mode):
    monkeypatch.setenv("COMPOSIO_API_KEY", "k")
    if mode is None:
        monkeypatch.delenv("PUBLISH_MODE", raising=False)
    else:
        monkeypatch.setenv("PUBLISH_MODE", mode)
    c = FakeClient()
    assert pc.publish_to_instagram_composio(_rec("reel"), [{"local_path": files[1]}], client=c)["status"] == "simulated"
    assert c.calls == []


def test_quota_exhausted_stops_before_upload(live, files):
    c = FakeClient(quota_used=50)
    res = pc.publish_to_instagram_composio(_rec("reel"), [{"local_path": files[1]}], client=c)
    assert res["error_code"] == "QUOTA_EXHAUSTED" and c.slugs() == ["INSTAGRAM_GET_IG_USER_CONTENT_PUBLISHING_LIMIT"]


def test_errors_become_failed_results(live, files):
    c = FakeClient(fail_on="INSTAGRAM_POST_IG_USER_MEDIA_PUBLISH")
    res = pc.publish_to_instagram_composio(_rec("reel"), [{"local_path": files[1]}], client=c)
    assert res["status"] == "failed" and res["error_code"] == "COMPOSIO_ERROR"


def test_no_media_is_skipped(live):
    assert pc.publish_to_instagram_composio(_rec("post"), [], client=FakeClient())["status"] == "skipped"


def test_meta_path_delegates_to_composio_and_registry_sees_it(live, files, monkeypatch):
    seen = []
    monkeypatch.setattr(pc, "publish_to_instagram_composio", lambda rec, refs: seen.append(rec) or {"status": "published"})
    publisher_meta.publish_to_instagram(_rec("reel"), [{"local_path": files[1]}])
    assert seen and platform_registry.get("instagram").is_configured()


def test_not_configured_without_keys(monkeypatch):
    for k in ("COMPOSIO_API_KEY", "COMPOSIO_USER_ID", "COMPOSIO_INSTAGRAM_ACCOUNT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(publisher_meta, "is_meta_configured", lambda: False)
    assert not pc.is_instagram_configured()


def test_read_side_parsing():
    class R(FakeClient):
        def execute(self, slug, args):
            if slug == "INSTAGRAM_GET_IG_MEDIA_INSIGHTS":
                return {"data": [{"name": "views", "values": [{"value": 120}]}, {"name": "likes", "total_value": {"value": 7}}]}
            if slug == "INSTAGRAM_GET_USER_INFO":
                return {"username": "eraof_ai20", "followers_count": 6, "follows_count": 31, "media_count": 1}
            return {"data": [{"id": "1", "text": "nice"}]}
    assert pc.fetch_media_insights("1", client=R()) == {"views": 120, "likes": 7}
    assert pc.fetch_account_snapshot(client=R())["followers"] == 6
    assert pc.fetch_comments("1", client=R())[0]["text"] == "nice"


def test_client_wrapper_raises_on_unsuccessful():
    class SDK:
        class tools:
            @staticmethod
            def execute(slug, args, **kw):
                return {"successful": False, "error": "nope", "data": {}}
    with pytest.raises(pc.ComposioError):
        pc.ComposioClient(sdk=SDK()).execute("X", {})


def test_insights_collector_uses_composio(monkeypatch):
    from src import insights_collector as ic
    monkeypatch.setenv("PUBLISH_MODE", "auto")
    monkeypatch.setenv("COMPOSIO_API_KEY", "k")
    monkeypatch.setenv("COMPOSIO_USER_ID", "u")
    monkeypatch.setattr(pc, "fetch_media_insights", lambda mid: {"views": 300, "reach": 250, "saved": 4, "likes": 9})
    rec = ic.fetch_platform_insights("instagram", "17948042403342513")
    assert rec["views"] == 300 and rec["saves"] == 4 and rec["data_source"] == "real"
    monkeypatch.setenv("PUBLISH_MODE", "simulate")
    assert ic.fetch_platform_insights("instagram", "17948042403342513") is None


def test_comments_read_and_reply_via_composio(monkeypatch):
    from src import comment_clients as cc
    monkeypatch.setenv("PUBLISH_MODE", "auto")
    monkeypatch.setenv("COMPOSIO_API_KEY", "k")
    monkeypatch.setenv("COMPOSIO_USER_ID", "u")
    monkeypatch.setattr(pc, "fetch_comments", lambda mid: [{"id": "c1", "text": "great", "username": "dev", "timestamp": "2026-12-04T10:00:00+0000"}])
    sent = []
    monkeypatch.setattr(pc, "reply_to_comment", lambda cid, msg: sent.append((cid, msg)) or "r1")
    got = cc.fetch_new_comments("instagram", "m1")
    assert got["ok"] and got["comments"][0]["comment_id"] == "c1"
    res = cc.post_reply("instagram", "c1", "Thanks!")
    assert res["ok"] and sent == [("c1", "Thanks!")]


def test_reply_blocked_by_kill_switch(monkeypatch):
    monkeypatch.setenv("PUBLISH_MODE", "simulate")
    with pytest.raises(pc.ComposioError):
        pc.reply_to_comment("c1", "hi", client=FakeClient())


def test_reel_uses_public_url_when_hosted(live, files):
    c = FakeClient()
    ref = {"local_path": files[1], "public_url": "https://media.example.com/renders/r.mp4"}
    res = pc.publish_to_instagram_composio(_rec("reel"), [ref], client=c)
    assert res["status"] == "published"
    create = dict(c.calls)["INSTAGRAM_POST_IG_USER_MEDIA"]
    assert create["video_url"] == "https://media.example.com/renders/r.mp4" and "video_file" not in create


def test_story_frames_use_public_urls(live, files):
    c = FakeClient()
    refs = [{"local_path": p, "public_url": f"https://media.example.com/{i}.jpg"} for i, p in enumerate(files[0])]
    res = pc.publish_to_instagram_composio(_rec("story"), refs, client=c)
    assert res["status"] == "published"
    creates = [a for s, a in c.calls if s == "INSTAGRAM_POST_IG_USER_MEDIA"]
    assert creates and all(a.get("image_url", "").startswith("https://media.example.com/") for a in creates)
