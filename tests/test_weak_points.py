"""Weak-point finder: names the worst check, catches post-deploy regressions, alerts once."""

import time

from src import trace_store
from src.evaluators import weak_points


import pytest


@pytest.fixture(autouse=True)
def _reset_sha():
    yield
    trace_store._SHA = None


def _checks(sha, name, results):
    trace_store._SHA = sha
    for i, ok in enumerate(results):
        trace_store.record_gate(i, "reel", [{"name": name, "passed": ok, "detail": "Reality Score: 6/10" if not ok else "ok"}])


def test_names_the_check_that_fails_most():
    _checks("aaa1111", "reality_judge", [False, False, True, True])
    _checks("aaa1111", "caption_limits", [True, True, True, True])
    r = weak_points.evaluate()
    assert r["weakest"]["what"] == "reality_judge" and "50%" in r["weakest"]["why"]
    assert r["regressions"] == []


def test_catches_a_regression_after_a_deploy_and_alerts():
    _checks("old0001", "attribution", [True, True, True, True])
    time.sleep(0.01)
    _checks("new0002", "attribution", [False, False, False, True])
    r = weak_points.evaluate()
    assert r["weakest"]["kind"] == "regression" and r["weakest"]["what"] == "attribution"
    sent = []
    res = weak_points.alert_if_needed(r, sender=lambda t: (sent.append(t), {"sent": True})[1])
    assert res["sent"] and "attribution: 0% -> 75% after new0002" in sent[0]


def test_flaky_llm_purpose_is_named():
    for st in ("ok", "transport", "transport", "transport"):
        trace_store.record_llm_call(purpose="scriptwriter:reel", model="m", attempt=1, status=st, latency_ms=5)
    r = weak_points.evaluate()
    assert r["weakest"]["kind"] == "llm" and r["weakest"]["what"] == "scriptwriter:reel"


def test_empty_traces_report_nothing():
    assert weak_points.evaluate()["weakest"] is None


def test_nightly_golden_run_reports_pass(monkeypatch, tmp_path):
    import subprocess
    from src import scheduler
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "6 passed in 0.5s\n", ""))
    monkeypatch.setattr(scheduler.Path, "write_text", lambda self, t: None)
    out = scheduler.run_golden_set()
    assert out["ok"] is True and out["summary"] == "6 passed in 0.5s"
