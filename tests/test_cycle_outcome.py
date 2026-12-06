from src import ops


def _sender(box):
    def send(text):
        box.append(text)
        return {"sent": True}
    return send


def test_outcome_words():
    assert ops.cycle_outcome({"status": "success", "post_id": 1, "dispatch_result": {"overall": "blocked"}}) == "blocked"
    assert ops.cycle_outcome({"status": "success", "post_id": 1, "dispatch_result": {"overall": "published"}}) == "published"
    assert ops.cycle_outcome({"status": "success", "post_id": 1, "dispatch_result": {"overall": "failed"}}) == "failed"
    assert ops.cycle_outcome({"status": "render_failed"}) == "failed"
    assert ops.cycle_outcome({"status": "llm_quota_exhausted"}) == "skipped"
    assert ops.cycle_outcome({"status": "published", "post_id": 3}) == "published"  # story brief shape
    assert ops.cycle_outcome(None) == "skipped"


def test_three_blocks_in_a_row_pause_and_publish_resets():
    box = []
    blocked = {"status": "success", "post_id": 9, "dispatch_result": {"overall": "blocked", "reason": "reality 7.0"}}
    ops.record_cycle("reel", blocked, sender=_sender(box))
    ops.record_cycle("reel", {"status": "success", "post_id": 10, "dispatch_result": {"overall": "published"}},
                     sender=_sender(box))
    ops.record_cycle("reel", blocked, sender=_sender(box))
    ops.record_cycle("reel", blocked, sender=_sender(box))
    assert not ops.paused()
    out = ops.record_cycle("reel", blocked, sender=_sender(box))
    assert out["auto_paused"] and ops.paused()
    assert "blocked" in ops.paused()["reason"]


def test_block_does_not_reset_failure_counter():
    box = []
    ops.record_cycle("reel", {"status": "error"}, sender=_sender(box))
    ops.record_cycle("reel", {"status": "error"}, sender=_sender(box))
    ops.record_cycle("reel", {"status": "success", "post_id": 2, "dispatch_result": {"overall": "blocked"}},
                     sender=_sender(box))
    out = ops.record_cycle("reel", {"status": "error"}, sender=_sender(box))
    assert out.get("auto_paused")


def test_recent_cycles_keep_reason():
    ops.record_cycle("reel", {"status": "success", "post_id": 4, "selected_story": "Qwen 4",
                              "dispatch_result": {"overall": "blocked", "reason": "overclaim"}}, sender=_sender([]))
    last = ops.recent_cycles()[-1]
    assert last["outcome"] == "blocked" and last["reason"] == "overclaim" and last["story"] == "Qwen 4"


def test_blocked_post_does_not_use_daily_cap(monkeypatch, tmp_path):
    from src import pipeline, scheduler
    monkeypatch.setattr(pipeline, "execute_broadcast_cycle", lambda **k: {
        "status": "success", "post_id": 7, "dispatch_result": {"overall": "blocked"}})
    s = scheduler.Scheduler(scheduler.SchedulerState(path=tmp_path / "s.json"))
    res = s._run_cycle("reel", 1_800_000_000.0)
    assert res["outcome"] == "blocked"
    assert s.state.count("reel", 1_800_000_000.0) == 0
