"""Tests for official announcement visuals (network fully mocked)."""

import io

import httpx
import numpy as np
from PIL import Image

from src import source_visuals as sv


def _photo_bytes(w=1600, h=900, fmt="JPEG") -> bytes:
    # Structured "product art": diagonal gradients plus a little noise.
    rng = np.random.default_rng(0)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    arr = np.stack([xx / w * 255, yy / h * 255, (xx + yy) / (w + h) * 255], axis=-1)
    arr = np.clip(arr + rng.normal(0, 8, arr.shape), 0, 255).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, fmt)
    return buf.getvalue()


def _client(routes: dict, calls: list) -> httpx.Client:
    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        body = routes.get(str(req.url))
        if body is None:
            return httpx.Response(404)
        if isinstance(body, str):
            return httpx.Response(200, text=body, headers={"content-type": "text/html"})
        return httpx.Response(200, content=body, headers={"content-type": "image/jpeg"})
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


PAGE = "https://www.anthropic.com/news/claude-opus-5-5"
IMG = "https://www.anthropic.com/images/opus-hero.jpg"
HTML = f'<html><head><meta property="og:image" content="{IMG}"><title>x</title></head></html>'


def test_fetches_og_image_from_official_domain_and_caches(tmp_path):
    calls = []
    client = _client({PAGE: HTML, IMG: _photo_bytes()}, calls)
    p = sv.get_source_visual(PAGE, client=client, cache_dir=tmp_path)
    assert p is not None and p.exists() and p.parent == tmp_path
    with Image.open(p) as im:
        assert min(im.size) >= 600
    assert sv.visual_credit(PAGE) == "Image: Anthropic"
    # Second call is served from cache: no more requests.
    n = len(calls)
    assert sv.get_source_visual(PAGE, client=client, cache_dir=tmp_path) == p
    assert len(calls) == n


def test_rejects_non_lab_domains_and_kill_switch(tmp_path, monkeypatch):
    calls = []
    press = "https://techcrunch.com/2026/11/29/story"
    client = _client({press: HTML, IMG: _photo_bytes()}, calls)
    assert sv.get_source_visual(press, client=client, cache_dir=tmp_path) is None
    assert sv.get_source_visual("https://evil.example.com/x", client=client, cache_dir=tmp_path) is None
    assert calls == []  # never fetched

    monkeypatch.setenv("SOURCE_IMAGES", "false")
    client2 = _client({PAGE: HTML, IMG: _photo_bytes()}, calls)
    assert sv.get_source_visual(PAGE, client=client2, cache_dir=tmp_path) is None
    assert calls == []


def test_rejects_small_logo_and_person_hinted_images(tmp_path):
    calls = []
    small = _photo_bytes(400, 300)
    client = _client({PAGE: HTML, IMG: small}, calls)
    assert sv.get_source_visual(PAGE, client=client, cache_dir=tmp_path / "a") is None

    flat = io.BytesIO()
    Image.new("RGB", (1200, 630), (20, 20, 20)).save(flat, "PNG")
    client = _client({PAGE: HTML, IMG: flat.getvalue()}, calls)
    assert sv.get_source_visual(PAGE, client=client, cache_dir=tmp_path / "b") is None

    team_img = "https://www.anthropic.com/images/team-portrait.jpg"
    html = f'<meta property="og:image" content="{team_img}">'
    client = _client({PAGE: html, team_img: _photo_bytes()}, calls)
    assert sv.get_source_visual(PAGE, client=client, cache_dir=tmp_path / "c") is None
    assert team_img not in calls  # skipped before download


def test_size_cap_and_errors_never_raise(tmp_path):
    def boom(req):
        raise httpx.ConnectError("down")
    client = httpx.Client(transport=httpx.MockTransport(boom))
    assert sv.get_source_visual(PAGE, client=client, cache_dir=tmp_path / "x") is None

    huge = b"\xff" * (sv.MAX_BYTES + 10)
    client = _client({PAGE: HTML, IMG: huge}, [])
    assert sv.get_source_visual(PAGE, client=client, cache_dir=tmp_path / "y") is None


def test_huggingface_model_card_first_image(tmp_path):
    calls = []
    model = "https://huggingface.co/acme-ai/Acme-7B"
    readme = (
        "[![badge](https://img.shields.io/badge/x-y-blue.svg)](https://x)\n"
        "# Acme\n![architecture](assets/arch.png)\n"
    )
    img_url = "https://huggingface.co/acme-ai/Acme-7B/resolve/main/assets/arch.png"
    client = _client({
        "https://huggingface.co/acme-ai/Acme-7B/raw/main/README.md": readme,
        img_url: _photo_bytes(fmt="PNG"),
    }, calls)
    p = sv.get_source_visual(model, client=client, cache_dir=tmp_path)
    assert p is not None
    assert img_url in calls
    assert not any("shields.io" in c for c in calls)
    assert sv.visual_credit(model) == "Image: acme-ai on Hugging Face"


def test_no_network_under_pytest_without_client(tmp_path, monkeypatch):
    def fail(*a, **k):
        raise AssertionError("network used under pytest")
    monkeypatch.setattr(httpx, "Client", fail)
    assert sv.get_source_visual(PAGE, cache_dir=tmp_path) is None
