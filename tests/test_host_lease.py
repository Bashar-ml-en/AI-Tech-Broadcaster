"""Only one machine runs Reach: the server holds an R2 lease; an opened Mac stays in standby."""

import time

import pytest

from src import host_lease, pipeline, scheduler


class FakeStore:
    def __init__(self, lease=None, fail=False):
        self.lease, self.fail, self.writes = lease, fail, 0

    def read(self):
        if self.fail:
            raise ConnectionError("r2 down")
        return dict(self.lease) if self.lease else None

    def write(self, lease):
        self.writes += 1
        self.lease = dict(lease)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setenv("REACH_HOST_ID", "mac")
    host_lease._reset_for_tests()
    yield
    host_lease._reset_for_tests()


def test_takes_a_free_lease_and_renews_it():
    store = FakeStore()
    ok, holder = host_lease.check(1000.0, store=store)
    assert ok and holder["host"] == "mac" and store.lease["host"] == "mac"
    host_lease.check(1000.0 + host_lease.RENEW_S + 1, store=store)
    assert store.lease["heartbeat"] == 1000.0 + host_lease.RENEW_S + 1


def test_standby_while_another_host_holds_a_fresh_lease():
    store = FakeStore({"host": "oracle", "pid": 7, "heartbeat": 1000.0})
    ok, holder = host_lease.check(1000.0 + 120, store=store)
    assert not ok and holder["host"] == "oracle" and store.writes == 0


def test_takes_over_a_stale_lease():
    store = FakeStore({"host": "oracle", "pid": 7, "heartbeat": 1000.0})
    ok, _ = host_lease.check(1000.0 + host_lease.TTL_S + 1, store=store)
    assert ok and store.lease["host"] == "mac"


def test_r2_error_keeps_the_last_decision():
    store = FakeStore({"host": "oracle", "pid": 7, "heartbeat": 1000.0})
    assert host_lease.check(1010.0, store=store)[0] is False
    store.fail = True
    assert host_lease.check(1010.0 + host_lease.RENEW_S + 1, store=store)[0] is False
    host_lease._reset_for_tests()
    assert host_lease.check(2000.0, store=FakeStore(fail=True))[0] is False  # fresh start waits


def test_release_frees_the_lease_for_the_next_host():
    store = FakeStore()
    host_lease.check(1000.0, store=store)
    host_lease.release(store=store)
    assert store.lease["heartbeat"] == 0
    assert host_lease.check(1001.0, store=FakeStore(store.lease), force=True)[0] is True


def test_scheduler_does_nothing_in_standby(monkeypatch, tmp_path):
    monkeypatch.setattr(host_lease, "check", lambda now=None, **k: (False, {"host": "oracle"}))
    monkeypatch.setattr(pipeline, "execute_broadcast_cycle", lambda **k: pytest.fail("standby must not publish"))
    s = scheduler.Scheduler(scheduler.SchedulerState(tmp_path / "s.json"))
    out = s.tick(time.time())
    assert out == {"standby": {"status": "standby", "holder": "oracle"}}
    assert s.state.last("reel") is None and s.state.last("plan") is None


def test_lease_off_means_always_run(monkeypatch):
    monkeypatch.setenv("HOST_LEASE", "false")
    assert host_lease.check(1.0) == (True, None)
    assert host_lease.holding() is True
