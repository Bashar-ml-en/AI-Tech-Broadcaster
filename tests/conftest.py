"""Shared pytest fixtures."""

import pytest


@pytest.fixture(autouse=True)
def _isolate_tiktok_cooldown(tmp_path, monkeypatch):
    """Keep TikTok dispatch-cooldown state out of the real storage/ directory."""
    monkeypatch.setenv("TIKTOK_COOLDOWN_PATH", str(tmp_path / "tiktok_cooldown.json"))
    yield
