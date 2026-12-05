"""Free AI b-roll: daily cap, licence allowlist, and fallback that never blocks a reel."""

import pytest

from src import open_video_models as ovm, stock_video_client as svc


@pytest.fixture
def hf(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "hf_test")
    monkeypatch.setenv("WAN_SPACE", "Wan-AI/Wan2.1")
    monkeypatch.setenv("HF_BROLL_DAILY_MAX", "1")


def test_needs_token_and_allowlisted_licence(monkeypatch, hf):
    assert ovm.ai_broll_available()
    monkeypatch.setenv("WAN_SPACE", "someone/non-commercial-model")
    assert not ovm.ai_broll_available()
    monkeypatch.delenv("HF_TOKEN")
    monkeypatch.setenv("WAN_SPACE", "Wan-AI/Wan2.1")
    assert not ovm.ai_broll_available()


def test_daily_cap_counts_attempts_even_when_they_fail(monkeypatch, hf, tmp_path):
    calls = []

    async def fake_wan(prompt, out, space_name, timeout_sec):
        calls.append(prompt)
        return False
    monkeypatch.setattr(ovm, "generate_wan_scene", fake_wan)
    assert ovm.generate_ai_broll("p", tmp_path / "a.mp4") is False
    assert ovm.generate_ai_broll("p", tmp_path / "b.mp4") is False
    assert calls == ["p"]  # second call refused by the cap


def test_broll_order_ai_then_pexels_then_procedural(monkeypatch, hf, tmp_path):
    monkeypatch.setattr(ovm, "generate_ai_broll", lambda prompt, out: True)
    assert svc.get_broll_with_source("t", ["gpu"], tmp_path / "c.mp4", ai_prompt="x")[1] == "ai"
    monkeypatch.setattr(ovm, "generate_ai_broll", lambda prompt, out: False)
    monkeypatch.setattr(svc, "PEXELS_API_KEY", "")
    monkeypatch.setattr(svc, "PIXABAY_API_KEY", "")
    made = []
    monkeypatch.setattr(svc, "generate_procedural_tech_broll", lambda theme, out, duration: made.append(out))
    assert svc.get_broll_with_source("t", ["gpu"], tmp_path / "d.mp4", ai_prompt="x")[1] == "procedural" and made


def test_ai_errors_never_raise(monkeypatch, hf, tmp_path):
    def boom(*a, **k):
        raise RuntimeError("space down")
    monkeypatch.setattr(ovm, "generate_ai_broll", boom)
    monkeypatch.setattr(svc, "PEXELS_API_KEY", "")
    monkeypatch.setattr(svc, "PIXABAY_API_KEY", "")
    monkeypatch.setattr(svc, "generate_procedural_tech_broll", lambda theme, out, duration: None)
    assert svc.get_broll_with_source("t", [], tmp_path / "e.mp4", ai_prompt="x")[1] == "procedural"
