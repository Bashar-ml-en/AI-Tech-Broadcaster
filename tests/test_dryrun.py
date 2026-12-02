"""Dry-run studio: the child environment can never publish, and the verdict rules hold."""

import json
import os
import time

import pytest

from src import dryrun


def test_child_env_forces_simulate_and_throwaway_state(tmp_path):
    base = {"PUBLISH_MODE": "live", "TELEGRAM_MIRROR": "true", "DATABASE_PATH": "storage/published_history.db"}
    env = dryrun.child_env(tmp_path / "run", base)
    assert env["PUBLISH_MODE"] == "simulate" and env["TELEGRAM_MIRROR"] == "false"
    assert env["CLOUD_SYNC_DISABLED"] == "true"
    for key in ("DATABASE_PATH", "SOURCE_SEEN_DB", "EXPERIMENT_DB_PATH", "BRAIN_PLAN_PATH"):
        assert env[key].startswith(str(tmp_path)), key


def test_child_refuses_when_live(monkeypatch, tmp_path):
    monkeypatch.setenv("PUBLISH_MODE", "auto")
    monkeypatch.setenv("CLOUD_SYNC_DISABLED", "true")
    monkeypatch.setenv("DRYRUN_DIR", str(tmp_path))
    assert dryrun.child_main(["reel"], None) == 2


def test_evaluate_rules():
    row = {"captions_json": json.dumps({"instagram": "x"}), "publish_status": "simulated", "publish_results_json": "[]"}
    good = dryrun.evaluate("reel", {"status": "success", "dispatch_result": {"results": [{"mode": "simulated"}]}},
                           row, ["media_reel/a.mp4"])
    assert good["passed"]
    live = dryrun.evaluate("reel", {"status": "success", "dispatch_result": {"results": [{"mode": "live"}]}},
                           row, ["m.mp4"])
    assert not live["passed"] and any("SAFETY" in p for p in live["problems"])
    blocked = dryrun.evaluate("post", {"status": "success"}, dict(row, publish_status="blocked", last_error="dup"), ["a.png"])
    assert not blocked["passed"]
    assert not dryrun.evaluate("post", {"status": "llm_quota_exhausted"}, None, [])["passed"]


def test_index_page_and_latest_passes(tmp_path):
    run = tmp_path / "20261202-120000"
    run.mkdir()
    row = {"headline": "<b>Lab</b> ships", "source_url": "https://openai.com/x", "hook_narration": "h",
           "captions_json": json.dumps({"x": "cap"}),
           "post_payload": json.dumps({"hook_variants": [{"pattern": "stat", "score": 8, "text": "t"}]})}
    dryrun._render_index(run, [{"format": "reel", "row": row, "media": ["media_reel/a.mp4"],
                                "verdict": {"passed": True, "problems": []}}])
    page = (run / "index.html").read_text()
    assert "&lt;b&gt;Lab&lt;/b&gt;" in page and "<video" in page and "stat" in page
    (run / "dryrun_ok.json").write_text(json.dumps({"passed_formats": ["reel"]}))
    got = dryrun.latest_passes(tmp_path)
    assert got["reel"] == run.name and got["post"] is None
    old = time.time() - 9 * 86400
    os.utime(run / "dryrun_ok.json", (old, old))
    assert dryrun.latest_passes(tmp_path)["reel"] is None
