"""Every LLM attempt and every gate check is traced; tracing never breaks the agent."""

import time

import httpx

from src import llm_client, runlog, trace_store


def _client_returning(status, body):
    def handler(request):
        return httpx.Response(status, json=body)
    return lambda: httpx.Client(transport=httpx.MockTransport(handler))


def _ok_body(text):
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


def test_llm_call_is_traced_with_run_id(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    with runlog.run_context("cycle") as rid:
        out = llm_client.generate_json("say hi", purpose="scriptwriter:reel", model="m-1",
                                       client_factory=_client_returning(200, _ok_body('{"a": 1}')))
    assert out == {"a": 1}
    stats = trace_store.llm_stats(time.time() - 60)
    assert stats == [{"purpose": "scriptwriter:reel", "calls": 1, "errors": 0, "avg_ms": stats[0]["avg_ms"]}]
    with trace_store._connect() as c:
        row = c.execute("SELECT run_id, model, status, response, prompt_hash FROM llm_calls").fetchone()
    assert row[0] == rid and row[1] == "m-1" and row[2] == "ok" and '"a"' in row[3] and len(row[4]) == 12


def test_failed_attempts_are_traced(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    try:
        llm_client.generate_json("x", purpose="judge", model="m-1", max_attempts=2, sleep=lambda s: None,
                                 client_factory=_client_returning(503, {"error": "busy"}))
    except llm_client.LLMError:
        pass
    with trace_store._connect() as c:
        statuses = [r[0] for r in c.execute("SELECT status FROM llm_calls ORDER BY id")]
    assert statuses == ["http_503", "http_503"]


def test_gate_checks_stats_rank_the_weakest_check():
    trace_store.record_gate(1, "reel", [
        {"name": "reality_judge", "passed": False, "detail": "Reality Score: 7.0/10.0 - weak"},
        {"name": "caption_limits", "passed": True, "detail": "ok"}])
    trace_store.record_gate(2, "reel", [
        {"name": "reality_judge", "passed": True, "detail": "Reality Score: 9.0/10.0"},
        {"name": "caption_limits", "passed": True, "detail": "ok"}])
    stats = trace_store.check_stats(time.time() - 60)
    assert stats[0]["check"] == "reality_judge" and stats[0]["fail_rate"] == 0.5
    assert "7.0" in stats[0]["last_failure"]
    with trace_store._connect() as c:
        assert c.execute("SELECT score FROM gate_checks WHERE post_id=1 AND check_name='reality_judge'").fetchone()[0] == 7.0


def test_prune_drops_old_rows_and_tracing_never_raises(monkeypatch):
    trace_store.record_gate(3, "post", [{"name": "x", "passed": True}])
    assert trace_store.prune(now=time.time() + 31 * 86400) >= 1
    monkeypatch.setenv("TRACE_DB_PATH", "/nonexistent/dir/traces.db")
    trace_store._ready.clear()
    trace_store.record_gate(4, "post", [{"name": "x", "passed": True}])  # no exception
    trace_store.record_llm_call(purpose="p", model="m", attempt=1, status="ok", latency_ms=1)
