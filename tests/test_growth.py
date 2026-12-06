"""90-day growth plan: interpolation, pace status, snapshots stored once per day."""

import sqlite3
from datetime import datetime, timezone

import pytest

from src import growth

PLAN = {"growth_plan": {
    "start_date": "2026-12-04",
    "baseline": {"instagram": {"followers": 6, "monthly_views": 0}},
    "milestones": {"instagram": {"followers": {"30": 150, "60": 450, "90": 1000},
                                 "monthly_views": {"30": 10000, "60": 25000, "90": 50000}},
                   "default": {"followers": {"30": 100, "60": 250, "90": 500}}}}}


def ts(day):
    return datetime(2026, 12, 4, 12, tzinfo=timezone.utc).timestamp() + day * 86400


def test_expected_interpolates_and_caps():
    p = PLAN["growth_plan"]
    assert growth.expected(p, "instagram", "followers", 0) == 6
    assert growth.expected(p, "instagram", "followers", 15) == pytest.approx(78)
    assert growth.expected(p, "instagram", "followers", 45) == pytest.approx(300)
    assert growth.expected(p, "instagram", "followers", 200) == 1000
    assert growth.expected(p, "x", "followers", 30) == 100  # default milestones


def test_snapshot_once_per_day_and_pace(tmp_path):
    db = str(tmp_path / "h.db")
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, created_at TEXT)")
        c.execute("CREATE TABLE post_metrics (post_id INT, platform TEXT, views INT, data_source TEXT)")
    snaps = {"instagram": lambda: {"followers": 40, "following": 31, "posts": 3},
             "x": lambda: None,
             "tiktok": lambda: (_ for _ in ()).throw(RuntimeError("down"))}
    out = growth.snapshot_accounts(ts(10), db, snaps)
    assert out["instagram"]["status"] == "ok" and out["x"]["status"] == "not_connected" and out["tiktok"]["status"] == "error"
    growth.snapshot_accounts(ts(10), db, {"instagram": lambda: {"followers": 45}})
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT COUNT(*), MAX(followers) FROM account_metrics").fetchone() == (1, 45)
    pc = growth.pace(["instagram", "x"], ts(10), db, PLAN)
    ig = pc["platforms"]["instagram"]["followers"]
    assert pc["day"] == 10 and ig["target"] == 54 and ig["status"] == "behind"
    assert pc["platforms"]["x"]["followers"]["status"] == "no_data"
    assert any("instagram" in line for line in growth.summary_lines(pc))


@pytest.mark.parametrize("actual,target,status", [(110, 100, "ahead"), (95, 100, "on_track"), (80, 100, "behind"), (None, 5, "no_data")])
def test_status(actual, target, status):
    assert growth._status(actual, target) == status


def test_real_goals_file_has_the_plan():
    from src import kpi
    from pathlib import Path
    g = kpi.load_goals(Path(__file__).resolve().parent.parent / "config" / "goals.json")
    assert growth.expected(g["growth_plan"], "instagram", "followers", 90) == 1000
