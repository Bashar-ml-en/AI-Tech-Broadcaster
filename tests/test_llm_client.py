"""Tests for the shared fail-closed LLM client."""

import json

import httpx
import pytest

from src import llm_client


def _factory(responses, seen):
    it = iter(responses)

    def handler(request):
        seen.append(request)
        status, body = next(it)
        return httpx.Response(status, json=body) if isinstance(body, dict) else httpx.Response(status, text=body)

    return lambda: httpx.Client(transport=httpx.MockTransport(handler))


def _ok(obj):
    return (200, {"candidates": [{"content": {"parts": [{"text": json.dumps(obj)}]}}]})


def test_unconfigured_raises(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert not llm_client.is_configured()
    with pytest.raises(llm_client.LLMUnavailable):
        llm_client.generate_json("hi")
    monkeypatch.setenv("GEMINI_API_KEY", "YOUR_GEMINI_KEY")
    assert not llm_client.is_configured()


def test_retries_then_succeeds_and_key_in_header(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k-123")
    seen, sleeps = [], []
    out = llm_client.generate_json(
        "p", client_factory=_factory([(429, {}), (503, {}), _ok({"a": 1})], seen), sleep=sleeps.append,
    )
    assert out == {"a": 1}
    assert len(seen) == 3 and len(sleeps) == 2
    assert all("key=" not in str(r.url) for r in seen)
    assert seen[0].headers["x-goog-api-key"] == "k-123"


def test_non_retryable_status_fails_fast(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    seen = []
    with pytest.raises(llm_client.LLMError):
        llm_client.generate_json("p", client_factory=_factory([(403, {})], seen), sleep=lambda s: None)
    assert len(seen) == 1


def test_missing_required_keys_and_fenced_json(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    fenced = (200, {"candidates": [{"content": {"parts": [{"text": '```json\n{"title": "x"}\n```'}]}}]})
    assert llm_client.generate_json("p", client_factory=_factory([fenced], []))["title"] == "x"
    with pytest.raises(llm_client.LLMError):
        llm_client.generate_json("p", required_keys=("title", "core_hook"),
                                 client_factory=_factory([_ok({"title": "x"})], []))


def test_judges_fail_closed_when_configured_llm_errors(monkeypatch):
    from src import quality_gate

    monkeypatch.setenv("GEMINI_API_KEY", "k")

    def _boom(*a, **k):
        raise llm_client.LLMError("HTTP 500")

    monkeypatch.setattr(llm_client, "generate_json", _boom)
    rec = {"headline": "h", "hook_narration": "hook", "body_narration": "b", "call_to_action": "q?"}
    assert quality_gate.judge_resource_reality(rec, "src", "https://openai.com")["score"] == 0.0
    assert quality_gate.judge_content_super_quality(rec)["score"] == 0.0
