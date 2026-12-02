"""The daily LLM call budget stops spending before a bug can run up a bill."""

import httpx
import pytest

from src import llm_client


def _ok_client():
    def handler(request):
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"a": 1}'}]}}]})
    return lambda: httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k" * 39)


def test_budget_blocks_after_limit(monkeypatch):
    monkeypatch.setenv("LLM_DAILY_CALL_LIMIT", "2")
    for _ in range(2):
        assert llm_client.generate_json("p", client_factory=_ok_client()) == {"a": 1}
    with pytest.raises(llm_client.LLMQuotaExhausted, match="budget"):
        llm_client.generate_json("p", client_factory=_ok_client())
    assert llm_client.calls_today() == 2


def test_retries_count_against_the_budget(monkeypatch):
    monkeypatch.setenv("LLM_DAILY_CALL_LIMIT", "10")
    def handler(request):
        return httpx.Response(503)
    with pytest.raises(llm_client.LLMError):
        llm_client.generate_json("p", max_attempts=3, sleep=lambda s: None,
                                 client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    assert llm_client.calls_today() == 3


def test_zero_disables_the_cap(monkeypatch):
    monkeypatch.setenv("LLM_DAILY_CALL_LIMIT", "0")
    for _ in range(3):
        llm_client.generate_json("p", client_factory=_ok_client())
    assert llm_client.calls_today() == 3
