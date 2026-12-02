"""Tests for src/runlog.py run/cycle correlation ids."""

import io
import logging
import re
import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor

from src import runlog
from src import publisher_autonomous as pa
from src import publisher_x

ID_RE = re.compile(r"^[a-z0-9]{1,3}-\d{8}-\d{4}-[0-9a-f]{4}$")


def test_ids_are_well_formed_and_unique():
    ids = [runlog.make_run_id("cycle") for _ in range(3000)]
    assert len(set(ids)) == len(ids)
    assert all(ID_RE.match(i) for i in ids)
    assert ids[0].startswith("cyc-")
    assert runlog.make_run_id("dispatch").startswith("dis-")
    assert runlog.make_run_id("").startswith("run-")


def test_run_context_sets_and_restores():
    assert runlog.current_run_id() is None
    with runlog.run_context("cycle") as outer:
        assert runlog.current_run_id() == outer
        assert runlog.current_run_kind() == "cycle"
        with runlog.run_context("heal") as inner:
            assert runlog.current_run_id() == inner != outer
        assert runlog.current_run_id() == outer
        with runlog.ensure_run("dispatch") as reused:
            assert reused == outer
    assert runlog.current_run_id() is None
    with runlog.run_context("cycle", run_id="cyc-fixed") as rid:
        assert rid == "cyc-fixed"


def test_new_run_sets_current_context():
    def body():
        rid = runlog.new_run("cycle")
        assert runlog.current_run_id() == rid
        return rid
    # Run in a thread so the test's own context stays clean.
    with ThreadPoolExecutor(1) as ex:
        rid = ex.submit(body).result()
    assert ID_RE.match(rid)
    assert runlog.current_run_id() is None


def test_isolation_across_threads():
    barrier = threading.Barrier(4)
    seen = {}

    def worker(n):
        with runlog.run_context("cycle") as rid:
            barrier.wait()  # all four runs active at the same time
            seen[n] = (rid, runlog.current_run_id())

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(rid == cur for rid, cur in seen.values())
    assert len({rid for rid, _ in seen.values()}) == 4


def test_threadpool_needs_context_copy():
    with runlog.run_context("cycle") as rid:
        with ThreadPoolExecutor(2) as ex:
            plain = ex.submit(runlog.current_run_id).result()
            carried = [runlog.submit_in_context(ex, runlog.current_run_id) for _ in range(4)]
            carried = [f.result() for f in carried]
    assert plain is None
    assert carried == [rid] * 4


def test_filter_injects_run_id():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    runlog.install(handler)
    log = logging.getLogger("test_runlog.filter")
    log.propagate = False
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    try:
        log.info("outside")
        with runlog.run_context("cycle") as rid:
            log.info("inside")
    finally:
        log.removeHandler(handler)
    lines = stream.getvalue().splitlines()
    assert "[-]" in lines[0] and "outside" in lines[0]
    assert f"[{rid}]" in lines[1] and "inside" in lines[1]


def test_filter_object_and_formatter_patching():
    rec = logging.LogRecord("n", logging.INFO, __file__, 1, "m", None, None)
    rec.run_id = None
    with runlog.run_context("cycle") as rid:
        assert runlog.RunIdFilter().filter(rec) is True
    assert rec.run_id == rid

    stream = io.StringIO()
    h = logging.StreamHandler(stream)
    h.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    root = logging.getLogger("test_runlog.patch")
    root.propagate = False
    root.addHandler(h)
    try:
        runlog.install(root)
        runlog.install(root)  # idempotent
        assert h.formatter._fmt == "%(levelname)s [%(run_id)s] %(message)s"
        assert sum(isinstance(f, runlog.RunIdFilter) for f in h.filters) == 1
        with runlog.run_context("cycle") as rid:
            root.warning("hello")
    finally:
        root.removeHandler(h)
    assert stream.getvalue().strip() == f"WARNING [{rid}] hello"


def test_record_factory_gives_every_record_run_id():
    runlog.install()
    with runlog.run_context("cycle") as rid:
        rec = logging.getLogger("x").makeRecord("x", logging.INFO, __file__, 1, "m", None, None)
    assert rec.run_id == rid


def test_worker_results_carry_run_id(monkeypatch):
    monkeypatch.setattr(publisher_x, "publish_to_x",
                        lambda rec, media_refs=None: {"platform": "x", "status": "simulated", "mode": "simulated"})
    assert "run_id" not in pa._run_platform_worker("x", {"format_type": "post"}, [], "simulate")
    with runlog.run_context("cycle") as rid:
        res = pa._run_platform_worker("x", {"format_type": "post"}, [], "simulate")
        skipped = pa._run_platform_worker("youtube", {"format_type": "post"}, [], "simulate")
    assert res["run_id"] == rid
    assert skipped["run_id"] == rid


def _isolate_dispatch(monkeypatch, prior=None):
    monkeypatch.setattr(pa, "get_prior_platform_results", lambda post_id: dict(prior or {}))
    fake_pipeline = types.ModuleType("src.pipeline")
    fake_pipeline.update_publish_outcome = lambda pid, res: None
    monkeypatch.setitem(sys.modules, "src.pipeline", fake_pipeline)
    import src.r2_storage as r2
    monkeypatch.setattr(r2, "sync_state_to_cloud", lambda *a, **k: None)
    monkeypatch.setenv("TELEGRAM_MIRROR", "false")
    monkeypatch.setenv("PUBLISH_MODE", "simulate")


def test_dispatch_results_carry_caller_run_id(monkeypatch, caplog):
    _isolate_dispatch(monkeypatch, prior={"threads": {"platform": "threads", "status": "published", "mode": "live"}})
    monkeypatch.setenv("ENABLED_PLATFORMS", "x,threads")
    monkeypatch.setenv("PUBLISH_MODE", "auto")  # x is faked and the network is blocked
    seen_in_worker = []

    def fake_x(rec, media_refs=None):
        seen_in_worker.append(runlog.current_run_id())
        logging.getLogger("publisher_x").info("worker log line")
        return {"platform": "x", "status": "simulated", "mode": "simulated"}
    monkeypatch.setattr(publisher_x, "publish_to_x", fake_x)

    caplog.set_level(logging.INFO)
    with runlog.run_context("cycle") as rid:
        res = pa.dispatch_autonomous_broadcast(11, {"format_type": "post"}, [])
    assert seen_in_worker == [rid]  # context reached the ThreadPool worker
    assert [r["run_id"] for r in res["results"]] == [rid, rid]
    assert {r["note"] for r in res["results"] if r["platform"] == "threads"} == {"already_published"}
    worker_records = [r for r in caplog.records if r.getMessage() == "worker log line"]
    assert worker_records and worker_records[0].run_id == rid
    dispatch_logs = [r for r in caplog.records if '"platform_dispatch"' in r.getMessage()]
    assert dispatch_logs and all(rid in r.getMessage() for r in dispatch_logs)


def test_dispatch_opens_its_own_run_when_none_active(monkeypatch):
    _isolate_dispatch(monkeypatch)
    monkeypatch.setenv("ENABLED_PLATFORMS", "x")
    monkeypatch.setattr(publisher_x, "publish_to_x",
                        lambda rec, media_refs=None: {"platform": "x", "status": "simulated", "mode": "simulated"})
    res = pa.dispatch_autonomous_broadcast(12, {"format_type": "post"}, [])
    assert res["results"][0]["run_id"].startswith("dis-")
    assert runlog.current_run_id() is None
