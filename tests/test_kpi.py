"""Tests for weekly KPIs and the weekly review (src/kpi.py)."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src import experiments, kpi, llm_client
from src.insights_collector import apply_metrics_schema

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


def _ts(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "hist.db"
    (tmp_path / "goals.json").write_text(json.dumps({
        "_doc": {"x": "ignored"}, "weekly_views_target": 2000,
        "posts_per_week": {"default": 2}, "min_engagement_rate": 0.03, "max_failure_rate": 0.1,
    }))
    monkeypatch.setenv("GOALS_PATH", str(tmp_path / "goals.json"))
    monkeypatch.setattr(llm_client, "is_configured", lambda: False)

    def res(*entries):
        return json.dumps([dict(platform=p, status=s, mode=m, **({"note": n} if n else {}))
                           for p, s, m, n in entries])

    posts = [
        # id, format, published, results
        (1, "reel", NOW - timedelta(days=3), res(("instagram", "published", "live", None),
                                                 ("tiktok", "draft", "live", None),
                                                 ("x", "failed", "live", None))),
        (2, "post", NOW - timedelta(days=2), res(("facebook", "published", "live", None),
                                                 ("instagram", "published", "live", None),
                                                 ("youtube", "simulated", "simulated", None))),
        (3, "reel", NOW - timedelta(days=10), res(("instagram", "published", "live", None))),
        (4, "reel", NOW - timedelta(days=20), res(("instagram", "published", "live", None))),  # outside both weeks
    ]
    metrics = [
        (1, "instagram", 1000, 50, 10, 5, 5, "real"),
        (1, "instagram", 999999, 9, 9, 9, 9, "simulated"),  # never counted
        (2, "facebook", 200, 2, 0, 0, 0, "real"),
        (2, "instagram", 500, 10, 0, 0, 0, "real"),
        (3, "instagram", 400, 4, 0, 0, 0, "real"),
    ]
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, format_type TEXT, headline TEXT, "
                     "created_at TEXT, published_at TEXT, publish_results_json TEXT, post_payload TEXT)")
        apply_metrics_schema(conn)
        for pid, fmt, when, results in posts:
            conn.execute("INSERT INTO posts VALUES (?,?,?,?,?,?,?)",
                         (pid, fmt, f"Headline {pid}", _ts(when), _ts(when), results,
                          json.dumps({"hook_pattern": "contrast"}) if pid == 2 else "{}"))
        for i, (pid, plat, v, l, c, s, sv, src) in enumerate(metrics):
            when = dict((p[0], p[2]) for p in posts)[pid] + timedelta(hours=30, minutes=i)
            conn.execute("INSERT INTO post_metrics (post_id, platform, collected_at, views, likes, comments, shares, "
                         "saves, format_type, data_source) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (pid, plat, when.isoformat(), v, l, c, s, sv, dict((p[0], p[1]) for p in posts)[pid], src))
    experiments.ensure_schema(path)
    experiments.record_post_variants(1, {"hook_pattern": "stat", "format": "reel"}, db_path=path, now=NOW)
    return path


def test_weekly_kpis_on_fixture(db):
    k = kpi.weekly_kpis(now=NOW, db_path=db)
    cur, prev = k["current"], k["previous"]
    ig = cur["platforms"]["instagram"]
    assert (ig["published"], ig["views"], ig["likes"], ig["comments"], ig["shares"], ig["saves"]) == (2, 1500, 60, 10, 5, 5)
    assert ig["engagement_rate"] == pytest.approx(80 / 1500, abs=1e-4)
    assert cur["platforms"]["tiktok"]["drafts"] == 1 and cur["platforms"]["tiktok"]["published"] == 0
    assert cur["platforms"]["x"]["failures"] == 1
    assert cur["platforms"]["youtube"]["published"] == 0  # simulated never counts
    t = cur["totals"]
    assert (t["posts"], t["published"], t["drafts"], t["failures"], t["views"]) == (2, 3, 1, 1, 1700)
    assert t["engagement_rate"] == pytest.approx(82 / 1700, abs=1e-4)
    assert t["failure_rate"] == pytest.approx(0.2)
    assert prev["totals"]["views"] == 400 and prev["totals"]["published"] == 1
    assert k["change"]["views"] == pytest.approx(3.25)
    # outcomes: post 1 beats post 3 in its ig/reel cohort (0.75); post 2 is alone in its cohorts (0.5)
    assert cur["best_post"]["post_id"] == 1 and cur["best_post"]["outcome"] == pytest.approx(0.75)
    assert cur["worst_post"]["post_id"] == 2 and cur["worst_post"]["outcome"] == pytest.approx(0.5)
    assert cur["by_format"]["reel"]["views"] == 1000 and cur["by_format"]["post"]["views"] == 700
    assert set(cur["by_hook_pattern"]) == {"stat", "contrast"}  # assignment table + payload fallback
    g = k["goals"]
    assert g["weekly_views"] == {"actual": 1700, "target": 2000, "progress": 0.85, "met": False}
    assert g["posts_per_week"]["instagram"]["met"] and not g["posts_per_week"]["facebook"]["met"]
    assert g["min_engagement_rate"]["met"] and not g["max_failure_rate"]["met"]


def test_weekly_kpis_degrades_without_db(tmp_path):
    k = kpi.weekly_kpis(now=NOW, db_path=tmp_path / "missing.db")
    assert k["current"]["totals"]["published"] == 0 and k["current"]["best_post"] is None
    assert k["goals"]["weekly_views"]["met"] is False


def test_default_goals_when_file_missing(tmp_path):
    g = kpi.load_goals(tmp_path / "nope.json")
    assert g["weekly_views_target"] == kpi.DEFAULT_GOALS["weekly_views_target"]
    assert "posts_per_week" in g


def test_weekly_review_saves_report_and_sends_to_admin_only(db, tmp_path, monkeypatch):
    sent = []

    class R:
        status_code = 200

    monkeypatch.setattr("httpx.post", lambda url, json=None, timeout=None: sent.append((url, json)) or R())
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "4242")
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "@public_channel")
    out = kpi.weekly_review(send_telegram=True, now=NOW, db_path=db)
    path = tmp_path / "reports" / "weekly_2026-11-29.md"
    assert out["report_path"] == str(path) and path.exists()
    text = path.read_text()
    assert "Views: 1700" in text and "instagram: 2/0/0" in text and "hook_pattern: insufficient data" in text
    assert out["telegram"]["sent"] is True
    assert len(sent) == 1 and sent[0][1]["chat_id"] == "4242"
    assert (tmp_path / "experiment_policy.json").exists()  # update_policy ran (isolated path)

    # refuses to post when the "admin" chat is actually the public channel
    sent.clear()
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "@public_channel")
    out = kpi.weekly_review(send_telegram=True, now=NOW, db_path=db)
    assert out["telegram"]["sent"] is False and sent == []


def test_weekly_review_llm_suggestions_grounded(db, monkeypatch):
    prompts = []
    monkeypatch.setattr(llm_client, "is_configured", lambda: True)

    def fake(prompt, **kw):
        prompts.append(prompt)
        return {"lines": ["Post more on facebook (1/2).", "Fix x failures (1).", "Keep reels: outcome 0.75."]}

    monkeypatch.setattr(llm_client, "generate_json", fake)
    out = kpi.weekly_review(now=NOW, db_path=db)
    assert len(prompts) == 1 and "1700" in prompts[0] and "ONLY the numbers" in prompts[0]
    assert "What to change next week" in out["report"] and "Fix x failures (1)." in out["report"]
    assert out["telegram"] is None

    def boom(prompt, **kw):
        raise llm_client.LLMError("down")

    monkeypatch.setattr(llm_client, "generate_json", boom)
    out = kpi.weekly_review(now=NOW, db_path=db)
    assert out["report_path"] and "What to change" not in out["report"]
