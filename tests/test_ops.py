"""Unattended operation: pause, auto-pause, alerts and heartbeat (admin chat only)."""

from src import ops
from src.scheduler import Scheduler, SchedulerState


def _sender(box):
    def send(text):
        box.append(text)
        return {"sent": True}
    return send


def test_auto_pause_after_three_failures(monkeypatch):
    monkeypatch.setenv("AUTO_PAUSE_AFTER_FAILURES", "3")
    box = []
    for _ in range(2):
        ops.record_cycle("reel", {"status": "llm_failed", "message": "boom"}, sender=_sender(box))
    assert ops.paused() is None
    out = ops.record_cycle("reel", {"status": "error", "message": "boom"}, sender=_sender(box))
    assert out.get("auto_paused") and ops.paused()["by"] == "auto"
    assert any("PAUSED" in t for t in box)
    ops.resume()
    assert ops.paused() is None


def test_success_resets_failure_count(monkeypatch):
    box = []
    ops.record_cycle("post", {"status": "error"}, sender=_sender(box))
    ops.record_cycle("post", {"status": "success", "post_id": 5}, sender=_sender(box))
    ops.record_cycle("post", {"status": "error"}, sender=_sender(box))
    ops.record_cycle("post", {"status": "error"}, sender=_sender(box))
    assert ops.paused() is None  # only 2 in a row since the success


def test_alerts_are_rate_limited():
    box = []
    assert ops.alert("same", key="k", sender=_sender(box))["sent"]
    assert ops.alert("same", key="k", sender=_sender(box))["reason"] == "rate_limited"
    assert len(box) == 1


def test_paused_scheduler_runs_no_publishing_jobs(monkeypatch, tmp_path):
    ops.pause("test")
    sched = Scheduler(SchedulerState(tmp_path / "state.json"))
    called = []
    monkeypatch.setattr(sched, "run_format", lambda f, now: called.append(f))
    monkeypatch.setattr(sched, "run_radar", lambda now: called.append("radar"))
    monkeypatch.setattr(Scheduler, "run_plan", staticmethod(lambda now: called.append("plan")))
    monkeypatch.setattr(Scheduler, "run_engage", staticmethod(lambda: {"ok": True}))
    monkeypatch.setattr(Scheduler, "run_insights", staticmethod(lambda: {"ok": True}))
    monkeypatch.setattr(Scheduler, "run_review", staticmethod(lambda: {"ok": True}))
    out = sched.tick(now=10_000_000)
    assert called == [] and out["paused"]["status"] == "paused" and "engage" in out


def test_heartbeat_once_per_day(monkeypatch):
    monkeypatch.setenv("HEARTBEAT_HOUR_UTC", "0")
    box = []
    assert ops.heartbeat_due()
    ops.heartbeat({"reel": 2, "total": 2}, sender=_sender(box))
    assert not ops.heartbeat_due() and "reel 2" in box[0] and "Mode: simulate" in box[0]
