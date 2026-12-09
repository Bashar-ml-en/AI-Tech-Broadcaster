"""2026-12-08: reel 10723 was rendered, then blocked for two claims the source never made.
The script is now fact-checked and repaired once BEFORE rendering; the full gate still runs after."""

from datetime import datetime, timedelta, timezone

import pytest

from src import llm_client, pipeline, quality_gate, scheduler

SCRIPT = {"title": "Seoul Drive Model", "core_hook": "Real streets become programmable driving worlds.",
          "technical_mechanism": "It streams real-time signal data.", "engineering_implication": "Cuts VRAM limits.",
          "benchmark_or_proof": "Built from street data.", "forward_question": "Would you train on it?",
          "send_line": "Real streets, simulated."}
KEYS = tuple(k for k in SCRIPT if k != "send_line")


@pytest.fixture
def judge(monkeypatch):
    monkeypatch.setattr(llm_client, "is_configured", lambda: True)
    monkeypatch.setattr(quality_gate, "SUPER_QUALITY_THRESHOLD", 8.0)  # the live threshold
    scores = []

    def fake_judge(record, source, url=""):
        bad = [w for w in ("real-time", "VRAM") if w in record["body_narration"]]
        s = 7.0 if bad else 9.5
        scores.append(s)
        return {"score": s, "details": [f"'{w}' not in source" for w in bad], "notes": ""}
    monkeypatch.setattr(quality_gate, "judge_resource_reality", fake_judge)
    return scores


def test_unsupported_claims_are_repaired_before_render(monkeypatch, judge):
    asked = []
    fixed = dict(SCRIPT, technical_mechanism="It turns street data into driving worlds.",
                 engineering_implication="Teams can program the worlds.")
    monkeypatch.setattr(llm_client, "generate_json", lambda p, **k: asked.append(p) or dict(fixed))
    out = pipeline._prejudge_and_repair(dict(SCRIPT, hook_pattern="stat"), "PROMPT", "source", "https://x", KEYS, "reel")
    assert out["prejudge_repaired"] and out["prejudge_score"] == 9.5 and judge == [7.0, 9.5]
    assert "'real-time' not in source" in asked[0] and out["hook_pattern"] == "stat"


def test_a_repair_that_does_not_help_keeps_the_draft(monkeypatch, judge):
    monkeypatch.setattr(llm_client, "generate_json", lambda p, **k: dict(SCRIPT))
    out = pipeline._prejudge_and_repair(dict(SCRIPT), "PROMPT", "source", "https://x", KEYS, "reel")
    assert "prejudge_repaired" not in out and out["prejudge_score"] == 7.0


def test_clean_script_costs_one_check_and_no_rewrite(monkeypatch, judge):
    monkeypatch.setattr(llm_client, "generate_json", lambda p, **k: pytest.fail("no rewrite needed"))
    clean = dict(SCRIPT, technical_mechanism="ok", engineering_implication="ok")
    assert pipeline._prejudge_and_repair(clean, "P", "s", "u", KEYS, "reel")["prejudge_score"] == 9.5


def test_can_be_turned_off(monkeypatch, judge):
    monkeypatch.setenv("PREGATE_FACT_CHECK", "false")
    assert pipeline._prejudge_and_repair(dict(SCRIPT), "P", "s", "u", KEYS, "reel") == SCRIPT and judge == []


def test_off_peak_fallback_waits_when_a_peak_is_near(monkeypatch):
    monkeypatch.setenv("ENABLE_CHRONO_SCHEDULER", "true")
    monkeypatch.setenv("ENABLED_PLATFORMS", "instagram")
    from src import chrono_optimizer
    now = datetime(2026, 12, 9, 8, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(chrono_optimizer, "is_peak_window", lambda *a, **k: False)
    last = now.timestamp() - 10 * 3600
    monkeypatch.setattr(chrono_optimizer, "next_slot", lambda *a, **k: now + timedelta(hours=3))
    assert scheduler.chrono_gate_allows("reel", now.timestamp(), last, 30)[0] is False
    monkeypatch.setattr(chrono_optimizer, "next_slot", lambda *a, **k: now + timedelta(hours=9))
    ok, why = scheduler.chrono_gate_allows("reel", now.timestamp(), last, 30)
    assert ok and why.startswith("max_defer_fallback")
