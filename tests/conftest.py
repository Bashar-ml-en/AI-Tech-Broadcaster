"""Shared pytest fixtures."""

import pytest


@pytest.fixture(autouse=True)
def _isolate_tiktok_cooldown(tmp_path, monkeypatch):
    """Keep TikTok dispatch-cooldown state out of the real storage/ directory."""
    monkeypatch.setenv("TIKTOK_COOLDOWN_PATH", str(tmp_path / "tiktok_cooldown.json"))
    # Experiment/KPI state (src/experiments.py, src/kpi.py) never touches real storage/.
    monkeypatch.setenv("EXPERIMENT_DB_PATH", str(tmp_path / "experiments.db"))
    monkeypatch.setenv("EXPERIMENT_POLICY_PATH", str(tmp_path / "experiment_policy.json"))
    monkeypatch.setenv("WEEKLY_REPORT_DIR", str(tmp_path / "reports"))
    monkeypatch.setenv("GOALS_PATH", str(tmp_path / "goals.json"))
    yield


@pytest.fixture(autouse=True)
def _isolate_runtime_state(tmp_path, monkeypatch):
    """Keep brain plans, editorial config, YouTube cooldown and experiment policy out of real paths."""
    monkeypatch.setenv("BRAIN_PLAN_PATH", str(tmp_path / "brain_plan.json"))
    monkeypatch.setenv("EDITORIAL_CONFIG_PATH", str(tmp_path / "editorial.json"))
    monkeypatch.setenv("YOUTUBE_COOLDOWN_PATH", str(tmp_path / "youtube_cooldown.json"))
    yield
