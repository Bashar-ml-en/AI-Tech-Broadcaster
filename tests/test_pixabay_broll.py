"""Pixabay b-roll: search parsing, key redaction, source order, and experiment recording. No network."""

import logging

import httpx

from src import experiments, open_video_models as ovm, stock_video_client as svc


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), timeout=svc.STOCK_TIMEOUT_S)


HITS = {"hits": [
    {"id": 1, "duration": 12, "videos": {"large": {"url": "https://cdn/l1.mp4", "width": 1920, "height": 1080},
                                         "medium": {"url": "https://cdn/m1.mp4", "width": 1280, "height": 720}}},
    {"id": 2, "duration": 9, "videos": {"large": {"url": "", "width": 0, "height": 0},
                                        "medium": {"url": "https://cdn/m2.mp4", "width": 1280, "height": 720}}},
    {"id": 3, "duration": 20, "videos": {"large": {"url": "https://cdn/l3.mp4", "width": 640, "height": 360},
                                         "medium": {"url": "https://cdn/m3.mp4", "width": 480, "height": 270}}},
    {"id": 4, "duration": 3, "videos": {"large": {"url": "https://cdn/l4.mp4", "width": 3840, "height": 2160}}},
]}


def test_search_picks_large_then_medium_and_drops_short_or_small():
    seen = {}

    def handler(req):
        seen.update(dict(req.url.params))
        return httpx.Response(200, json=HITS)
    out = svc.search_pixabay_videos("gpu chip", per_page=1, api_key="k", min_duration=6, client=_client(handler))
    assert [v["url"] for v in out] == ["https://cdn/l1.mp4", "https://cdn/m2.mp4"]
    assert all(v["source"] == "pixabay" and v["height"] >= 720 for v in out)
    assert seen["per_page"] == "3"  # clamped to Pixabay's minimum
    assert seen["q"] == "gpu chip"


def test_search_fails_soft_and_never_logs_the_key(caplog):
    caplog.set_level(logging.WARNING)

    def boom(req):
        raise httpx.ConnectError(f"cannot reach {req.url}")
    assert svc.search_pixabay_videos("ai", api_key="SECRET123", client=_client(boom)) == []
    assert svc.search_pixabay_videos("ai", api_key="SECRET123",
                                     client=_client(lambda r: httpx.Response(429, text="rate"))) == []
    assert "SECRET123" not in caplog.text and "Pixabay" in caplog.text


def test_search_needs_a_key(monkeypatch):
    monkeypatch.setattr(svc, "PIXABAY_API_KEY", "")
    assert svc.search_pixabay_videos("ai", client=_client(lambda r: 1 / 0)) == []


def _no_ai_no_procedural(monkeypatch):
    monkeypatch.setattr(ovm, "generate_ai_broll", lambda prompt, out: False)
    monkeypatch.setattr(svc, "generate_procedural_tech_broll", lambda theme, out, duration=6.0: True)


def test_order_pexels_then_pixabay_then_procedural(monkeypatch, tmp_path):
    _no_ai_no_procedural(monkeypatch)
    monkeypatch.setattr(svc, "PEXELS_API_KEY", "p")
    monkeypatch.setattr(svc, "PIXABAY_API_KEY", "x")
    monkeypatch.setattr(svc, "search_pexels_videos", lambda q, **k: [{"url": "pex"}])
    monkeypatch.setattr(svc, "search_pixabay_videos", lambda q, **k: [{"url": "pix"}])
    monkeypatch.setattr(svc, "download_and_format_broll", lambda url, out, target_duration=6.0: True)
    assert svc.get_broll_with_source("t", ["gpu"], tmp_path / "a.mp4", ai_prompt="x")[1] == "pexels"

    # Pexels key paused / missing -> Pixabay
    monkeypatch.setattr(svc, "PEXELS_API_KEY", "")
    assert svc.get_broll_with_source("t", ["gpu"], tmp_path / "b.mp4", ai_prompt="x")[1] == "pixabay"

    # Pexels finds clips but downloads fail -> Pixabay
    monkeypatch.setattr(svc, "PEXELS_API_KEY", "p")
    monkeypatch.setattr(svc, "download_and_format_broll", lambda url, out, target_duration=6.0: url == "pix")
    assert svc.get_broll_with_source("t", ["gpu"], tmp_path / "c.mp4")[1] == "pixabay"

    # nothing works -> procedural
    monkeypatch.setattr(svc, "download_and_format_broll", lambda url, out, target_duration=6.0: False)
    assert svc.get_broll_with_source("t", ["gpu"], tmp_path / "d.mp4")[1] == "procedural"


def test_stock_search_is_bounded(monkeypatch, tmp_path):
    _no_ai_no_procedural(monkeypatch)
    monkeypatch.setattr(svc, "PEXELS_API_KEY", "")
    monkeypatch.setattr(svc, "PIXABAY_API_KEY", "x")
    queries, downloads = [], []
    monkeypatch.setattr(svc, "search_pixabay_videos", lambda q, **k: queries.append(q) or [{"url": q}] * 5)
    monkeypatch.setattr(svc, "download_and_format_broll",
                        lambda url, out, target_duration=6.0: downloads.append(url) and False)
    svc.get_broll_with_source("t", [f"k{i}" for i in range(8)], tmp_path / "e.mp4")
    assert len(queries) == svc.MAX_STOCK_QUERIES
    assert len(downloads) == svc.MAX_STOCK_QUERIES * svc.MAX_DOWNLOADS_PER_QUERY


def test_unlisted_licence_is_never_queried(monkeypatch, tmp_path):
    _no_ai_no_procedural(monkeypatch)
    monkeypatch.setattr(svc, "PEXELS_API_KEY", "")
    monkeypatch.setattr(svc, "PIXABAY_API_KEY", "x")
    monkeypatch.delitem(svc.STOCK_SOURCE_LICENCES, "pixabay")
    monkeypatch.setattr(svc, "search_pixabay_videos", lambda q, **k: 1 / 0)
    assert svc.get_broll_with_source("t", ["gpu"], tmp_path / "f.mp4")[1] == "procedural"


def test_broll_source_is_its_own_experiment_dimension(tmp_path):
    assert "broll_source" in experiments.DIMENSIONS and "video_engine" in experiments.DIMENSIONS
    db = tmp_path / "x.db"
    import sqlite3
    sqlite3.connect(db).close()
    arms = experiments.record_post_variants(7, {"video_engine": "v1", "broll_source": "pixabay"}, db_path=db)
    assert arms.get("broll_source") == "pixabay" and arms.get("video_engine") == "v1"
