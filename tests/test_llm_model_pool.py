"""The free-quota model pool: roll over on a DAILY quota only, never on other failures."""
import json

import httpx
import pytest

from src import llm_client

DAILY = {"error": {"details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]},
                                {"retryDelay": "3600s"}]}}
OK = {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]}


@pytest.fixture(autouse=True)
def _pool(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.delenv("DIRECTOR_MODEL", raising=False)
    monkeypatch.setenv("LLM_WRITER_MODELS", "w1,w2,w3")
    monkeypatch.setenv("LLM_JUDGE_MODELS", "j1,j2")
    llm_client.reset_models_used()


def _factory(responses, seen):
    """responses: model -> list of httpx.Response (popped in order; last one repeats)."""
    def handler(request):
        model = request.url.path.split("/models/")[1].split(":")[0]
        seen.append(model)
        queue = responses[model]
        return queue.pop(0) if len(queue) > 1 else queue[0]
    return lambda: httpx.Client(transport=httpx.MockTransport(handler))


def _call(factory, **kw):
    return llm_client.generate_json("p", client_factory=factory, sleep=lambda s: None, **kw)


def test_daily_quota_rolls_over_to_next_model():
    seen = []
    f = _factory({"w1": [httpx.Response(429, json=DAILY)], "w2": [httpx.Response(200, json=OK)]}, seen)
    assert _call(f, purpose="script") == {"ok": True}
    assert seen == ["w1", "w2"]
    assert llm_client.model_blocked_until("w1") and not llm_client.model_blocked_until("w2")
    assert llm_client.models_used() == {"script": "w2"}
    # The next call skips the blocked model without asking it again.
    seen.clear()
    _call(f, purpose="script")
    assert seen == ["w2"]


@pytest.mark.parametrize("first", [httpx.Response(429, json={"error": "PerMinute"}), httpx.Response(503)])
def test_minute_limit_or_5xx_retries_same_model(first):
    seen = []
    f = _factory({"w1": [first, httpx.Response(200, json=OK)]}, seen)
    assert _call(f, purpose="script") == {"ok": True}
    assert seen == ["w1", "w1"] and not llm_client.model_blocked_until("w1")


@pytest.mark.parametrize("bad", ['"just text"', '{"other": 1}'])
def test_bad_output_raises_without_trying_other_models(bad):
    seen = []
    body = {"candidates": [{"content": {"parts": [{"text": bad}]}}]}
    f = _factory({"w1": [httpx.Response(200, json=body)], "w2": [httpx.Response(200, json=OK)]}, seen)
    with pytest.raises(llm_client.LLMError):
        _call(f, purpose="script", required_keys=("ok",))
    assert seen == ["w1"]


def test_all_models_out_raises_quota_and_pipeline_sees_it():
    seen = []
    f = _factory({m: [httpx.Response(429, json=DAILY)] for m in ("w1", "w2", "w3")}, seen)
    with pytest.raises(llm_client.LLMQuotaExhausted):
        _call(f, purpose="script")
    assert seen == ["w1", "w2", "w3"]
    assert llm_client.quota_blocked_until()
    with pytest.raises(llm_client.LLMQuotaExhausted):
        _call(f, purpose="script")
    assert len(seen) == 3  # nothing asked once every model is out


def test_judges_use_their_own_pool():
    seen = []
    f = _factory({"j1": [httpx.Response(200, json=OK)]}, seen)
    _call(f, purpose="reality_judge")
    assert seen == ["j1"]
    assert llm_client.models_for("reality_judge")[0] != llm_client.models_for("script")[0]


def test_default_pools_start_on_different_models(monkeypatch):
    monkeypatch.delenv("LLM_WRITER_MODELS")
    monkeypatch.delenv("LLM_JUDGE_MODELS")
    monkeypatch.setenv("DIRECTOR_MODEL", "gemini-3-flash-preview")
    assert llm_client.models_for("script")[0] == "gemini-3-flash-preview"
    assert llm_client.models_for("hook_judge")[0] != "gemini-3-flash-preview"


def test_explicit_model_disables_pool():
    seen = []
    f = _factory({"x": [httpx.Response(429, json=DAILY)], "w1": [httpx.Response(200, json=OK)]}, seen)
    with pytest.raises(llm_client.LLMQuotaExhausted):
        _call(f, model="x", purpose="script")
    assert seen == ["x"]


def test_not_found_model_is_skipped_for_a_day():
    seen = []
    f = _factory({"w1": [httpx.Response(404)], "w2": [httpx.Response(200, json=OK)]}, seen)
    assert _call(f, purpose="script") == {"ok": True}
    assert llm_client.blocked_models()["w1"]["reason"] == "not_found"


def test_thinking_config_rejected_is_retried_without_it(monkeypatch):
    monkeypatch.setenv("GEMINI_THINKING_BUDGET", "512")
    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if "thinkingConfig" in body["generationConfig"]:
            return httpx.Response(400, json={"error": {"message": "Thinking is not supported"}})
        return httpx.Response(200, json=OK)

    f = lambda: httpx.Client(transport=httpx.MockTransport(handler))  # noqa: E731
    assert _call(f, purpose="script") == {"ok": True}
    assert len(bodies) == 2 and "thinkingConfig" not in bodies[1]["generationConfig"]


def test_old_quota_file_format_still_read(tmp_path, monkeypatch):
    import time
    path = tmp_path / "q.json"
    path.write_text(json.dumps({"model": "w1", "until": time.time() + 600}))
    monkeypatch.setenv("LLM_QUOTA_STATE_PATH", str(path))
    assert llm_client.model_blocked_until("w1")
    assert llm_client.quota_blocked_until() is None  # w2, w3 still free


def test_daily_budget_cap_still_stops_everything(monkeypatch):
    monkeypatch.setenv("LLM_DAILY_CALL_LIMIT", "1")
    seen = []
    f = _factory({"w1": [httpx.Response(429, json=DAILY)], "w2": [httpx.Response(200, json=OK)]}, seen)
    with pytest.raises(llm_client.LLMQuotaExhausted, match="budget"):
        _call(f, purpose="script")
    assert seen == ["w1"]


def test_cycle_skips_when_only_the_judge_pool_is_spent(monkeypatch, tmp_path):
    import time
    from src import pipeline
    for m in ("j1", "j2"):
        llm_client._block_model(m, 3600, "quota")
    assert llm_client.quota_blocked_until() is None          # writers still free
    assert llm_client.quota_blocked_until(purpose="reality_judge") > time.time()
    monkeypatch.setattr(pipeline, "CYCLE_LOCK_PATH", tmp_path / "l")
    monkeypatch.setattr(pipeline, "harvest_candidate_stories", lambda: pytest.fail("must not harvest"))
    assert pipeline.execute_broadcast_cycle("reel")["status"] == "llm_quota_exhausted"
