"""Tests for src/platform_registry.py and registry routing in the dispatcher."""

import sys
import types

import pytest

from src import platform_registry as reg
from src import publisher_autonomous as pa
from src import publisher_meta, publisher_threads, publisher_tiktok, publisher_x, publisher_youtube

PUBLISH_FNS = {
    "facebook": (publisher_meta, "publish_to_facebook"),
    "instagram": (publisher_meta, "publish_to_instagram"),
    "threads": (publisher_threads, "publish_to_threads"),
    "tiktok": (publisher_tiktok, "publish_to_tiktok"),
    "x": (publisher_x, "publish_to_x"),
    "youtube": (publisher_youtube, "publish_to_youtube"),
}
CONFIG_FNS = {
    "facebook": (publisher_meta, "is_meta_configured"),
    "instagram": (publisher_meta, "is_meta_configured"),
    "threads": (publisher_threads, "is_threads_configured"),
    "tiktok": (publisher_tiktok, "is_tiktok_configured"),
    "x": (publisher_x, "is_x_configured"),
    "youtube": (publisher_youtube, "is_youtube_configured"),
}


@pytest.fixture(autouse=True)
def _live_env(monkeypatch):
    """Routing tests need publishers to be reached. Every publisher is faked and the
    network is blocked by conftest, so PUBLISH_MODE=auto here cannot post anything."""
    monkeypatch.setenv("PUBLISH_MODE", "auto")


def _record(fmt="reel"):
    return {"id": 42, "headline": "Lab ships model", "format_type": fmt, "source_url": "https://example.com"}


@pytest.fixture
def recorder(monkeypatch):
    """Replace every publisher function with a recorder; nothing real is ever called."""
    calls = {}

    def make(name):
        def fake(rec, *args, **kwargs):
            calls[name] = {"args": args, "kwargs": kwargs}
            return {"platform": name, "status": "simulated", "mode": "simulated", "attempts": 1, "latency_ms": 1}
        return fake

    for name, (mod, attr) in PUBLISH_FNS.items():
        monkeypatch.setattr(mod, attr, make(name))
    return calls


def _set_configured(monkeypatch, value: bool):
    for mod, attr in CONFIG_FNS.values():
        monkeypatch.setattr(mod, attr, lambda v=value: v)


def test_registry_contents():
    assert set(reg.REGISTRY) == {"facebook", "instagram", "threads", "tiktok", "x", "youtube"}
    for name, adapter in reg.REGISTRY.items():
        assert adapter.name == name
        assert reg.get(name) is adapter
        assert reg.get(name.upper()) is adapter
    assert reg.get("myspace") is None
    assert reg.get("telegram") is None  # telegram is a mirror, not a dispatch platform
    assert reg.get("youtube").supports("reel") and not reg.get("youtube").supports("post")
    assert reg.get("tiktok").supports("post")  # via auto-MP4 conversion
    assert reg.get("facebook").supports("story")


def test_enabled_platforms_parsing(monkeypatch):
    monkeypatch.delenv("ENABLED_PLATFORMS", raising=False)
    assert reg.enabled_platforms() == ["facebook", "instagram", "threads", "tiktok"]
    monkeypatch.setenv("ENABLED_PLATFORMS", " X, youtube ,,Facebook,x ")
    assert reg.enabled_platforms() == ["x", "youtube", "facebook"]
    assert reg.enabled_platforms("") == []
    assert reg.enabled_platforms("tiktok,bogus") == ["tiktok", "bogus"]


def test_unsupported_format_is_skipped_without_calling_publisher(monkeypatch, recorder):
    _set_configured(monkeypatch, True)
    res = pa._run_platform_worker("youtube", _record("post"), [{"local_path": "a.png"}], "live")
    assert res["status"] == "skipped"
    assert res["error_code"] == "UNSUPPORTED_FORMAT"
    assert res["note"] == "youtube_shorts_only_reels (got post)"
    assert res["mode"] == "live" and res["attempts"] == 0
    assert "youtube" not in recorder

    res = pa._run_platform_worker("youtube", _record("story"), [], "simulate")
    assert res["status"] == "skipped" and res["mode"] == "simulated"


def test_unsupported_format_checked_before_config(monkeypatch, recorder):
    _set_configured(monkeypatch, False)
    res = pa._run_platform_worker("youtube", _record("post"), [], "live")
    assert res["error_code"] == "UNSUPPORTED_FORMAT"


@pytest.mark.parametrize("platform", sorted(PUBLISH_FNS))
def test_not_configured_in_live(monkeypatch, recorder, platform):
    _set_configured(monkeypatch, False)
    res = pa._run_platform_worker(platform, _record("reel"), [{"local_path": "v.mp4"}], "live")
    assert res["status"] == "failed"
    assert res["error_code"] == "NOT_CONFIGURED"
    assert res["mode"] == "live" and res["attempts"] == 1 and res["latency_ms"] == 0
    assert res["error_message"] == reg.get(platform).not_configured_message
    assert platform not in recorder


def test_unconfigured_in_auto_still_calls_publisher(monkeypatch, recorder):
    _set_configured(monkeypatch, False)
    for platform in PUBLISH_FNS:
        res = pa._run_platform_worker(platform, _record("reel"), [], "auto")
        assert res["status"] == "simulated", platform
    assert set(recorder) == set(PUBLISH_FNS)


@pytest.mark.parametrize("env_mode", [None, "simulate", "simluate", ""])
@pytest.mark.parametrize("caller_mode", ["simulate", "auto", "live"])
def test_kill_switch_never_calls_any_publisher(monkeypatch, recorder, env_mode, caller_mode):
    """PUBLISH_MODE is the master switch: even with tokens configured and a caller asking for
    live, no publisher function runs unless the environment says live or auto."""
    _set_configured(monkeypatch, True)
    if env_mode is None:
        monkeypatch.delenv("PUBLISH_MODE", raising=False)
    else:
        monkeypatch.setenv("PUBLISH_MODE", env_mode)
    for platform in PUBLISH_FNS:
        res = reg.get(platform).publish(_record("reel"), [{"local_path": "v.mp4"}], publish_mode=caller_mode)
        assert res["status"] == "simulated" and res["mode"] == "simulated", platform
    assert recorder == {}


def test_worker_routing_matches_previous_call_shapes(monkeypatch, recorder, tmp_path):
    _set_configured(monkeypatch, True)
    img = {"local_path": str(tmp_path / "slide.png")}
    vid = {"local_path": str(tmp_path / "clip.mp4")}
    media = [img, vid]
    for platform in PUBLISH_FNS:
        pa._run_platform_worker(platform, _record("reel"), media, "live")

    assert recorder["facebook"]["kwargs"] == {"media_refs": media}
    assert recorder["instagram"]["kwargs"] == {"media_refs": media}
    assert recorder["threads"]["kwargs"] == {"media": media}
    assert recorder["x"]["kwargs"] == {"media_refs": media}
    # TikTok: first media ref is primary; reels need no conversion.
    assert recorder["tiktok"]["kwargs"] == {"media": img, "allow_format_conversion": False}
    # YouTube: the first MP4 is picked.
    assert recorder["youtube"]["kwargs"] == {"media": vid}


def test_tiktok_non_reel_under_pytest_is_not_converted(monkeypatch, recorder):
    _set_configured(monkeypatch, True)
    pa._run_platform_worker("tiktok", _record("post"), [{"local_path": "x.png"}], "live")
    assert recorder["tiktok"]["kwargs"]["allow_format_conversion"] is False


def test_tiktok_non_reel_with_existing_mp4_allows_conversion(monkeypatch, recorder, tmp_path):
    _set_configured(monkeypatch, True)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    mp4 = tmp_path / "ready.mp4"
    mp4.write_bytes(b"\x00")
    ref = {"local_path": str(mp4)}
    pa._run_platform_worker("tiktok", _record("post"), [ref], "auto")
    assert recorder["tiktok"]["kwargs"] == {"media": ref, "allow_format_conversion": True}


def test_tiktok_non_reel_auto_synthesizes_mp4(monkeypatch, recorder, tmp_path):
    _set_configured(monkeypatch, True)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    out = tmp_path / "synth.mp4"
    out.write_bytes(b"\x00")
    fake_vs = types.ModuleType("src.video_synthesizer")
    fake_vs.synthesize_broadcast_video_sync = lambda brief, prefix: str(out)
    monkeypatch.setitem(sys.modules, "src.video_synthesizer", fake_vs)
    pa._run_platform_worker("tiktok", _record("post"), [{"local_path": "slide.png"}], "live")
    assert recorder["tiktok"]["kwargs"] == {
        "media": {"local_path": str(out), "hosted": False}, "allow_format_conversion": True,
    }


def test_tiktok_simulate_mode_never_synthesizes(monkeypatch, recorder):
    _set_configured(monkeypatch, True)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    fake_vs = types.ModuleType("src.video_synthesizer")

    def boom(*a, **k):
        raise AssertionError("must not synthesize in simulate mode")
    fake_vs.synthesize_broadcast_video_sync = boom
    monkeypatch.setitem(sys.modules, "src.video_synthesizer", fake_vs)
    monkeypatch.setenv("PUBLISH_MODE", "simulate")
    res = pa._run_platform_worker("tiktok", _record("post"), [], "simulate")
    assert res["status"] == "simulated" and "tiktok" not in recorder


def test_unknown_platform_and_worker_exception(monkeypatch):
    res = pa._run_platform_worker("myspace", _record(), [], "auto")
    assert res["status"] == "skipped" and res["error_code"] == "UNKNOWN_PLATFORM"

    def broken(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(publisher_x, "publish_to_x", broken)
    res = pa._run_platform_worker("x", _record(), [], "auto")
    assert res["status"] == "failed" and res["error_code"] == "WORKER_EXCEPTION"


def test_heal_path_routes_through_registry(monkeypatch, recorder):
    from src.publishing_subagent import _publish_single_platform
    img = {"local_path": "slide.png"}
    vid = {"local_path": "clip.mp4"}
    _publish_single_platform("facebook", _record("post"), [img])
    assert recorder["facebook"]["kwargs"] == {"media_refs": [img], "allow_local_binary": True}
    _publish_single_platform("tiktok", _record("reel"), [img, vid])
    assert recorder["tiktok"]["kwargs"] == {"media": vid, "allow_format_conversion": True}
    _publish_single_platform("tiktok", _record("reel"), [img])
    assert recorder["tiktok"]["kwargs"] == {"media": img, "allow_format_conversion": True}
    _publish_single_platform("instagram", _record("post"), [img])
    assert recorder["instagram"]["kwargs"] == {"media_refs": [img]}
    _publish_single_platform("threads", _record("post"), [img])
    assert recorder["threads"]["kwargs"] == {"media": [img]}
    res = _publish_single_platform("x", _record("post"), [img])
    assert recorder["x"]["kwargs"] == {"media_refs": [img]}
    assert res["run_id"].startswith("hea-")
    assert _publish_single_platform("myspace", _record(), []) is None


def test_accounts_overview(monkeypatch):
    import src.platform_connect as pc
    _set_configured(monkeypatch, False)
    monkeypatch.setattr(publisher_x, "is_x_configured", lambda: True)
    monkeypatch.setenv("ENABLED_PLATFORMS", "x,youtube")
    seen = {}

    def fake_check_all(live_ping=True, **kw):
        seen["live_ping"] = live_ping
        return {"x": {"status": "configured", "note": "ok", "account_name": "@acct"}}
    monkeypatch.setattr(pc, "check_all", fake_check_all)

    ov = reg.accounts_overview()
    assert seen["live_ping"] is False
    assert set(ov) == set(reg.REGISTRY)
    assert ov["x"] == {
        "configured": True, "enabled": True, "supports_formats": ["post", "reel", "story", "video"],
        "converts_formats": False, "health": "configured", "note": "ok", "account_name": "@acct",
    }
    assert ov["youtube"]["enabled"] is True and ov["youtube"]["configured"] is False
    assert ov["youtube"]["supports_formats"] == ["reel", "video"]
    assert ov["youtube"]["health"] == "unknown"
    assert ov["facebook"]["enabled"] is False
    assert ov["tiktok"]["converts_formats"] is True


def test_accounts_overview_survives_check_failure(monkeypatch):
    import src.platform_connect as pc

    def broken(**kw):
        raise RuntimeError("network down")
    monkeypatch.setattr(pc, "check_all", broken)
    ov = reg.accounts_overview()
    assert all(v["health"] == "unknown" for v in ov.values())


@pytest.fixture
def isolated_dispatch(monkeypatch):
    """Dispatcher with no DB reads, no persistence and no cloud sync."""
    monkeypatch.setattr(pa, "get_prior_platform_results", lambda post_id: {})
    persisted = {}
    fake_pipeline = types.ModuleType("src.pipeline")
    fake_pipeline.update_publish_outcome = lambda pid, res: persisted.setdefault(pid, res)
    monkeypatch.setitem(sys.modules, "src.pipeline", fake_pipeline)
    import src.r2_storage as r2
    monkeypatch.setattr(r2, "sync_state_to_cloud", lambda *a, **k: None)
    monkeypatch.setenv("TELEGRAM_MIRROR", "false")
    return persisted


def test_dispatch_through_registry(monkeypatch, recorder, isolated_dispatch):
    monkeypatch.setenv("PUBLISH_MODE", "simulate")
    monkeypatch.setenv("ENABLED_PLATFORMS", "facebook,instagram,threads,tiktok,x,youtube")
    res = pa.dispatch_autonomous_broadcast(7, _record("post"), [{"local_path": "s.png"}])
    by_plat = {r["platform"]: r for r in res["results"]}
    assert set(by_plat) == set(PUBLISH_FNS)
    assert by_plat["youtube"]["status"] == "skipped" and by_plat["youtube"]["error_code"] == "UNSUPPORTED_FORMAT"
    assert all(by_plat[p]["status"] == "simulated" for p in ("facebook", "instagram", "threads", "tiktok", "x"))
    assert res["overall"] == "simulated"
    assert isolated_dispatch[7] is res
    assert set(res) == {"post_id", "overall", "results", "timestamp"}
