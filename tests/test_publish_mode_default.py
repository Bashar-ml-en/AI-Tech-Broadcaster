"""PUBLISH_MODE is a hard stop: unset, simulate or a typo must never publish, even with force_live."""

import os
import sqlite3

import pytest

from src import publishing_subagent as ps

NOT_LIVE = [None, "simulate", "simluate", ""]


def _set_mode(monkeypatch, mode):
    if mode is None:
        monkeypatch.delenv("PUBLISH_MODE", raising=False)
    else:
        monkeypatch.setenv("PUBLISH_MODE", mode)


@pytest.fixture
def orch(tmp_path, monkeypatch):
    db = tmp_path / "posts.db"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE posts (id INTEGER PRIMARY KEY, headline TEXT, format_type TEXT, source_url TEXT, "
            "hook_narration TEXT, body_narration TEXT, captions_json TEXT, media_url TEXT, publish_status TEXT, "
            "approval_status TEXT, publish_results_json TEXT, publish_attempts INTEGER, last_error TEXT, "
            "published_at TEXT, created_at TEXT)")
        conn.execute("INSERT INTO posts (id, headline, format_type, publish_status) VALUES (1, 'h', 'post', 'published')")
    o = ps.PublishingSubagentOrchestrator(db_path=db)
    calls = []

    def fake_publish(platform, record, refs):
        calls.append(os.environ.get("PUBLISH_MODE"))
        return ps.PlatformResult(platform=platform, status="published", mode="live", remote_id="1",
                                 attempts=1, latency_ms=1)

    monkeypatch.setattr(ps, "_publish_single_platform", fake_publish)
    monkeypatch.setattr(o, "_ensure_post_media_assets", lambda row, p: ([], None, "post"))
    monkeypatch.setattr("src.r2_storage.sync_state_to_cloud", lambda *a, **k: None)
    o.calls = calls
    return o


def _row(o):
    with sqlite3.connect(o.db_path) as conn:
        return conn.execute("SELECT * FROM posts WHERE id = 1").fetchone()


@pytest.mark.parametrize("mode", NOT_LIVE)
@pytest.mark.parametrize("force", [True, False])
def test_heal_never_publishes_unless_live(orch, monkeypatch, mode, force):
    _set_mode(monkeypatch, mode)
    before = _row(orch)
    res = orch.heal_and_publish_post(1, "telegram", force_live=force)
    assert res["result"]["status"] == "simulated"
    assert orch.calls == []
    assert _row(orch) == before  # a dry run must not overwrite the real record
    assert os.environ.get("PUBLISH_MODE") == mode  # and must not switch the process to live


@pytest.mark.parametrize("mode,force,seen", [("auto", True, "live"), ("auto", False, "auto"), ("live", False, "live")])
def test_explicit_live_modes_still_publish(orch, monkeypatch, mode, force, seen):
    _set_mode(monkeypatch, mode)
    res = orch.heal_and_publish_post(1, "telegram", force_live=force)
    assert res["result"]["status"] == "published"
    assert orch.calls == [seen]
    assert os.environ["PUBLISH_MODE"] == mode


@pytest.mark.parametrize("mode", NOT_LIVE)
def test_batch_sync_never_publishes_unless_live(orch, monkeypatch, mode):
    _set_mode(monkeypatch, mode)
    monkeypatch.setattr(orch, "get_platform_reach_ledger", lambda p: {"unreached_posts": [{"id": 1}], "summary": {}})
    assert orch.sync_unreached_queue("telegram")["newly_reached"] == 0
    assert orch.calls == []


@pytest.mark.parametrize("mode", NOT_LIVE)
def test_telegram_sender_is_simulated_unless_live(monkeypatch, mode):
    _set_mode(monkeypatch, mode)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x" * 40)
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "@test")
    monkeypatch.setattr(ps, "send_telegram_post_carousel", lambda *a, **k: pytest.fail("sent"))
    assert ps.publish_to_telegram_channel({"headline": "h"}, [{"local_path": __file__}])["status"] == "simulated"
    assert ps.get_platform_connection_state("telegram")["mode"] == "simulated"


# --- Telegram: the functions that really send ---

class _Sent(list):
    """Stands in for httpx and records every request."""

    def post(self, url, **kw):
        self.append(url)

        class R:
            status_code = 200
            text = "{}"

            @staticmethod
            def json():
                return {"ok": True, "result": {"message_id": 7}}
        return R()

    def client(self, *a, **k):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def sent(monkeypatch):
    import httpx
    box = _Sent()
    monkeypatch.setattr(httpx, "post", box.post)
    monkeypatch.setattr(httpx, "Client", box.client)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x" * 40)
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "@test")
    return box


@pytest.fixture
def media(tmp_path):
    f = tmp_path / "a.png"
    f.write_bytes(b"x" * 300)
    return str(f)


def _all_senders(media):
    from src import telegram_broadcaster as tb
    return [
        lambda: tb.send_telegram_media_group("@test", [media], "c"),
        lambda: tb.send_telegram_post_carousel("@test", [media], "c"),
        lambda: tb.send_telegram_story_deck("@test", [media], "c"),
        lambda: tb.send_telegram_reel("@test", media, "c"),
    ]


@pytest.mark.parametrize("mode", NOT_LIVE)
def test_telegram_broadcaster_sends_nothing_unless_live(sent, media, monkeypatch, mode):
    _set_mode(monkeypatch, mode)
    assert [s()["status"] for s in _all_senders(media)] == ["simulated"] * 4
    assert sent == []


@pytest.mark.parametrize("mode", ["auto", "live"])
def test_telegram_broadcaster_still_sends_when_live(sent, media, monkeypatch, mode):
    _set_mode(monkeypatch, mode)
    assert [s()["status"] for s in _all_senders(media)] == ["success"] * 4
    assert len(sent) == 4


@pytest.mark.parametrize("mode,count", [(m, 0) for m in NOT_LIVE] + [("auto", 1), ("live", 1)])
def test_telegram_mirror_follows_publish_mode(sent, monkeypatch, mode, count):
    from src import publisher_autonomous, webhook_server
    monkeypatch.setattr(webhook_server, "TELEGRAM_BOT_TOKEN", "x" * 40)
    monkeypatch.setattr(webhook_server, "TELEGRAM_CHANNEL_ID", "@test")
    _set_mode(monkeypatch, mode)
    publisher_autonomous.mirror_to_telegram({"headline": "h"}, {"post_id": 1, "results": []})
    assert len(sent) == count


@pytest.mark.parametrize("mode,count", [(m, 0) for m in NOT_LIVE] + [("auto", 1)])
def test_pipeline_direct_telegram_follows_publish_mode(sent, media, tmp_path, monkeypatch, mode, count):
    from src import pipeline
    _set_mode(monkeypatch, mode)
    monkeypatch.setenv("TELEGRAM_MIRROR", "false")
    monkeypatch.setenv("ENABLED_PLATFORMS", "instagram,telegram")
    monkeypatch.setattr(pipeline, "evaluate_quality_gate", lambda *a, **k: {"decision": "pass"})
    monkeypatch.setattr(pipeline, "dispatch_autonomous_broadcast",
                        lambda *a, **k: {"overall": "simulated", "results": [], "timestamp": 0})
    monkeypatch.setattr(pipeline, "DATABASE_PATH", str(tmp_path / "x.db"))
    res = pipeline._evaluate_and_dispatch_asset(
        post_id=1, source_url="https://openai.com/x", headline="h", format_type="post", hook="h", body="b", cta="c",
        captions={"telegram": "t"}, media_refs=[{"local_path": media}], source_text="s", target_chats=[])
    assert len(res["results"]) == count  # a dry run is never recorded as a Telegram publish
    assert len(sent) == count


def test_pipeline_skips_telegram_channel_when_not_enabled(sent, media, tmp_path, monkeypatch):
    from src import pipeline
    _set_mode(monkeypatch, "auto")
    monkeypatch.setenv("TELEGRAM_MIRROR", "false")
    monkeypatch.setenv("ENABLED_PLATFORMS", "instagram")
    monkeypatch.setattr(pipeline, "evaluate_quality_gate", lambda *a, **k: {"decision": "pass"})
    monkeypatch.setattr(pipeline, "dispatch_autonomous_broadcast",
                        lambda *a, **k: {"overall": "failed", "results": [], "timestamp": 0})
    monkeypatch.setattr(pipeline, "DATABASE_PATH", str(tmp_path / "x.db"))
    res = pipeline._evaluate_and_dispatch_asset(
        post_id=1, source_url="https://openai.com/x", headline="h", format_type="reel", hook="h", body="b", cta="c",
        captions={"telegram": "t"}, media_refs=[{"local_path": media}], source_text="s", target_chats=[])
    assert res["results"] == [] and len(sent) == 0  # Instagram only: the public channel stays untouched


def test_no_new_unguarded_telegram_media_sender():
    """A new file that uploads media to Telegram must be reviewed and gated before joining this list."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    files = {str(p.relative_to(root)) for p in (root / "src").rglob("*.py")
             if re.search(r"\}/send(Video|Photo|MediaGroup|Document|Animation)\"", p.read_text())}
    assert files == {
        "src/telegram_broadcaster.py",  # gated by live_publishing_allowed()
        "src/webhook_server.py",        # gated by live_publishing_allowed()
        "src/mcp_social_server.py",     # approval cards, private admin chat only
    }


# --- Kill switch on paths that bypass the platform registry ---

@pytest.mark.parametrize("mode", NOT_LIVE)
@pytest.mark.parametrize("fn", ["publish_to_instagram", "publish_to_facebook"])
def test_meta_direct_publish_is_simulated_unless_live(sent, monkeypatch, media, mode, fn):
    from src import publisher_meta
    _set_mode(monkeypatch, mode)
    monkeypatch.setattr(publisher_meta, "is_meta_configured", lambda: True)
    res = getattr(publisher_meta, fn)({"headline": "h", "format_type": "post"},
                                      media_refs=[{"local_path": media, "public_url": "https://x/a.jpg", "hosted": True}],
                                      client=sent)
    assert res["status"] == "simulated" and res["mode"] == "simulated"
    assert sent == []


@pytest.mark.parametrize("mode", NOT_LIVE)
@pytest.mark.parametrize("asked", ["live", "auto"])
def test_comment_reply_cannot_be_forced_live(sent, monkeypatch, mode, asked):
    from src import comment_clients
    _set_mode(monkeypatch, mode)
    monkeypatch.setenv("META_PAGE_ACCESS_TOKEN", "t" * 40)
    res = comment_clients.post_reply("instagram", "c1", "Thanks!", publish_mode=asked, client=sent)
    assert res["mode"] == "simulated"
    assert sent == []


@pytest.mark.parametrize("mode", NOT_LIVE)
def test_every_publisher_reads_the_normalized_mode(monkeypatch, mode):
    """A typo in PUBLISH_MODE must look like simulate to every publisher."""
    from src.publish_types import effective_publish_mode
    _set_mode(monkeypatch, mode)
    assert effective_publish_mode() == "simulate"


@pytest.mark.parametrize("mode", NOT_LIVE)
def test_profile_changes_and_ayrshare_are_simulated_unless_live(sent, monkeypatch, mode):
    from src import profile_manager, webhook_server
    _set_mode(monkeypatch, mode)
    monkeypatch.setattr(profile_manager, "TELEGRAM_BOT_TOKEN", "x" * 40)
    monkeypatch.setattr(profile_manager, "TELEGRAM_CHANNEL_ID", "@test")
    monkeypatch.setattr(profile_manager, "META_PAGE_ACCESS_TOKEN", "t" * 40)
    out = profile_manager.apply_profile_updates(profiles_data={"telegram": {}, "facebook": {}})
    assert out["telegram"]["status"] == "simulated" and out["facebook"]["status"] == "simulated"
    monkeypatch.setattr(webhook_server, "AYRSHARE_API_KEY", "k" * 30)
    assert webhook_server.publish_to_ayrshare({"headline": "h"})["simulated"] is True
    assert sent == []


@pytest.mark.parametrize("check", ["numeric_grounding", "reality_judge", "source_tier"])
def test_fact_check_failures_block_even_in_auto_gate_mode(sent, media, tmp_path, monkeypatch, check):
    """Found by the first real dry run: an ungrounded number was only a 'soft warning'."""
    from src import pipeline
    monkeypatch.setenv("QUALITY_GATE_MODE", "auto")
    dispatched = []
    monkeypatch.setattr(pipeline, "evaluate_quality_gate", lambda *a, **k: {
        "decision": "block", "reason": f"{check} failed", "checks": [{"name": check, "passed": False}]})
    monkeypatch.setattr(pipeline, "dispatch_autonomous_broadcast", lambda *a, **k: dispatched.append(1))
    db = tmp_path / "x.db"
    import sqlite3
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, publish_status TEXT, last_error TEXT)")
        c.execute("INSERT INTO posts (id) VALUES (1)")
    monkeypatch.setattr(pipeline, "DATABASE_PATH", str(db))
    res = pipeline._evaluate_and_dispatch_asset(
        post_id=1, source_url="https://openai.com/x", headline="h", format_type="reel", hook="h", body="b", cta="c",
        captions={}, media_refs=[{"local_path": media}], source_text="s", target_chats=[])
    assert res["overall"] == "blocked" and dispatched == []
