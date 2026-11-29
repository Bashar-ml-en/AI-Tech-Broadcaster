"""Offline tests for the Lab Radar source engine (all HTTP is mocked)."""

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest

from src import source_engine as se

NOW = datetime.now(timezone.utc)


def _iso(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).isoformat().replace("+00:00", "Z")


def _rfc(hours_ago: float) -> str:
    return format_datetime(NOW - timedelta(hours=hours_ago))


RSS = f"""<?xml version="1.0"?><rss><channel>
<item><title>Introducing GPT-7</title><link>https://openai.com/index/gpt-7</link>
<description>&lt;p&gt;Our newest model.&lt;/p&gt;</description><pubDate>{_rfc(2)}</pubDate></item>
<item><title>Old research note</title><link>https://openai.com/index/old</link><pubDate>{_rfc(200)}</pubDate></item>
</channel></rss>"""

ATOM_RELEASES = f"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>v5.1.0: New model Kimi-K4</title><link rel="alternate" href="https://github.com/huggingface/transformers/releases/tag/v5.1.0"/><updated>{_iso(3)}</updated></entry>
<entry><title>v5.0.3</title><link rel="alternate" href="https://github.com/huggingface/transformers/releases/tag/v5.0.3"/><updated>{_iso(4)}</updated></entry>
<entry><title>v5.2.0rc1</title><link rel="alternate" href="https://github.com/huggingface/transformers/releases/tag/v5.2.0rc1"/><updated>{_iso(1)}</updated></entry>
</feed>"""

HF_ORG = [
    {"id": "deepseek-ai/DeepSeek-V5", "createdAt": _iso(5), "likes": 900, "downloads": 10, "pipeline_tag": "text-generation", "tags": ["license:mit"]},
    {"id": "deepseek-ai/DeepSeek-V5-GGUF", "createdAt": _iso(5), "likes": 1, "tags": []},
    {"id": "deepseek-ai/DeepSeek-V3", "createdAt": _iso(5000), "likes": 9000, "tags": []},
]

HN = {"hits": [
    {"title": "Show HN: an open LLM agent", "url": "https://example.dev/agent", "points": 400, "created_at": _iso(3), "objectID": "1", "num_comments": 50},
    {"title": "A new bread recipe", "url": "https://example.dev/bread", "points": 900, "created_at": _iso(3), "objectID": "2"},
    {"title": "Small AI thing", "url": "https://example.dev/small", "points": 10, "created_at": _iso(3), "objectID": "3"},
]}

HTML_V1 = """<html><body>
<a href="/news/claude-opus-6">Introducing Claude Opus 6, our most capable model</a>
<a href="/news/announcements">Announcements</a>
</body></html>"""
HTML_V2 = HTML_V1.replace("<body>", '<body><a href="/news/claude-haiku-6">Claude Haiku 6 is now available</a>')


SOURCES = [
    se.Source("t_rss", "Test OpenAI", "OpenAI", "rss", "https://feeds.test/openai.xml"),
    se.Source("t_gh", "Test Transformers", "Hugging Face", "gh_releases",
              "https://github.com/huggingface/transformers/releases.atom", tier=2, category="tooling",
              only_minor_releases=True),
    se.Source("t_hf", "Test DeepSeek HF", "DeepSeek", "hf_org", "https://hf.test/deepseek", category="open_weights"),
    se.Source("t_hn", "Test HN", "Hacker News", "hn_front", "https://hn.test/front", tier=2,
              category="community", min_points=120),
    se.Source("t_html", "Test Anthropic", "Anthropic", "html_links", "https://www.anthropic.com/news",
              link_pattern=r"^/news/[a-z0-9-]+/?$", exclude_pattern=r"^/news/announcements/?$"),
    se.Source("t_broken", "Broken", "Nobody", "rss", "https://broken.test/feed"),
]


def make_factory(html_body: str):
    routes = {
        "https://feeds.test/openai.xml": (200, RSS),
        "https://github.com/huggingface/transformers/releases.atom": (200, ATOM_RELEASES),
        "https://hn.test/front": (200, HN),
        "https://hf.test/deepseek": (200, HF_ORG),
        "https://www.anthropic.com/news": (200, html_body),
        "https://broken.test/feed": (500, "boom"),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        status, body = routes[str(request.url)]
        if isinstance(body, (dict, list)):
            return httpx.Response(status, json=body)
        return httpx.Response(status, text=body)

    return lambda: httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture
def store(tmp_path):
    return se.SeenStore(tmp_path / "seen.db")


def _run(store, html=HTML_V1):
    return se.harvest(sources=SOURCES, max_age_hours=72, seen_store=store, client_factory=make_factory(html))


def test_freshness_and_parsing(store):
    res = _run(store)
    urls = {s["url"] for s in res.signals}
    assert "https://openai.com/index/gpt-7" in urls
    assert "https://openai.com/index/old" not in urls  # older than 72h
    assert "https://huggingface.co/deepseek-ai/DeepSeek-V5" in urls
    assert not any("GGUF" in u for u in urls)  # quantized derivatives skipped
    assert "https://huggingface.co/deepseek-ai/DeepSeek-V3" not in urls  # old model
    gpt = next(s for s in res.signals if s["url"].endswith("gpt-7"))
    assert gpt["summary"] == "Our newest model."
    assert gpt["signal_type"] == "model_release"
    assert gpt["is_breaking"] is True
    # pipeline-compatible shape
    for key in ("tier", "source_name", "headline", "url", "summary", "score"):
        assert key in gpt


def test_github_release_filters(store):
    res = _run(store)
    gh = [s for s in res.signals if s["source_id"] == "t_gh"]
    assert [s["headline"] for s in gh] == ["v5.1.0: New model Kimi-K4"]


def test_hn_threshold_and_ai_filter(store):
    res = _run(store)
    hn = [s["url"] for s in res.signals if s["source_id"] == "t_hn"]
    assert hn == ["https://example.dev/agent"]


def test_html_bootstrap_then_detects_only_new_items(store):
    first = _run(store, HTML_V1)
    assert not [s for s in first.signals if s["source_id"] == "t_html"]  # seeding run only
    second = _run(store, HTML_V2)
    html_sigs = [s for s in second.signals if s["source_id"] == "t_html"]
    assert [s["url"] for s in html_sigs] == ["https://www.anthropic.com/news/claude-haiku-6"]
    assert html_sigs[0]["is_breaking"] is True
    third = _run(store, HTML_V2)
    assert not [s for s in third.signals if s["source_id"] == "t_html"]  # already seen


def test_failing_source_is_isolated(store):
    res = _run(store)
    broken = next(r for r in res.reports if r.source_id == "t_broken")
    assert broken.ok is False and "500" in broken.error
    assert res.signals  # others still delivered


def test_ranking_prefers_official_model_release(store):
    res = _run(store)
    assert res.signals[0]["category"] in ("lab", "open_weights")
    scores = [s["score"] for s in res.signals]
    assert scores == sorted(scores, reverse=True)


@pytest.mark.parametrize("title,expected", [
    ("Introducing GPT-7", "model_release"),
    ("Claude Opus 6 is now available", "model_release"),
    ("Qwen4-72B released with open weights", "model_release"),
    ("Mistral releases new reasoning model", "model_release"),
    ("Introducing the llama.cpp benchmark dashboard", "product_launch"),
    ("Anthropic prices initial public offering", "company"),
    ("A novel distillation technique for small models", "method"),
])
def test_classify_signal(title, expected):
    assert se.classify_signal(title) == expected


def test_x_source_requires_opt_in_and_token(monkeypatch):
    monkeypatch.delenv("X_BEARER_TOKEN", raising=False)
    monkeypatch.setenv("ENABLE_X_SOURCES", "true")
    assert not any(s.kind == "x_api" for s in se.active_sources())
    monkeypatch.setenv("X_BEARER_TOKEN", "test-token")
    monkeypatch.setenv("ENABLE_X_SOURCES", "false")
    assert not any(s.kind == "x_api" for s in se.active_sources())
    monkeypatch.setenv("ENABLE_X_SOURCES", "true")
    assert any(s.kind == "x_api" for s in se.active_sources())


def test_no_linkedin_and_official_domains_allowlisted():
    assert not any("linkedin" in s.url for s in se.SOURCES)
    from src.quality_gate import ALLOWED_FEED_DOMAINS
    for domain in ("x.ai", "deepmind.google", "machinelearning.apple.com", "platform.claude.com", "blogs.nvidia.com"):
        assert domain in ALLOWED_FEED_DOMAINS


def test_pipeline_uses_engine(monkeypatch):
    from src import pipeline
    monkeypatch.setenv("ENABLE_SOURCE_ENGINE", "true")
    monkeypatch.setenv("ENABLE_AGENT_REACH", "false")
    fake = [
        {"tier": 3, "source_name": "b", "headline": "low", "url": "https://x/1", "summary": "", "score": 10.0},
        {"tier": 1, "source_name": "a", "headline": "high", "url": "https://x/2", "summary": "", "score": 90.0},
    ]
    monkeypatch.setattr(se, "harvest_candidates", lambda **kw: list(fake))
    cands = pipeline.harvest_candidate_stories()
    assert [c["headline"] for c in cands] == ["high", "low"]
