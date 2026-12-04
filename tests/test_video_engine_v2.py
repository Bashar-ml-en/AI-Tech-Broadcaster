"""Reel renderer v2 (Remotion bridge): props, grounding of numbers, fallback, engine choice.

No network and no real render: subprocess and Remotion are stubbed.
"""

import json
import random
import subprocess
from pathlib import Path

import pytest

from src import video_engine_v2 as v2

FIXTURE = Path(__file__).resolve().parent.parent / "video" / "remotion" / "fixtures" / "sample-brief.json"


@pytest.fixture
def brief():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def audio(tmp_path):
    p = tmp_path / "voice.mp3"
    p.write_bytes(b"\x00" * 4096)
    return p


# --------------------------------------------------------------------------- props

def test_props_shape_and_timeline(brief):
    props = v2.build_reel_props(brief, audio_seconds=24.0, image_file="source.jpg", image_credit="Image: lab")
    assert (props["width"], props["height"], props["fps"]) == (1080, 1920, 30)
    assert 20 * 30 <= props["durationInFrames"] <= 45 * 30
    scenes = props["scenes"]
    assert scenes[0] == {"kind": "hook", "from": 0, "duration": 45}
    assert scenes[-1]["kind"] == "cta"
    assert [s["kind"] for s in scenes] == ["hook", "source", "diagram", "stat", "cta"]
    for a, b in zip(scenes, scenes[1:]):  # contiguous, no gaps or overlaps
        assert a["from"] + a["duration"] == b["from"]
    assert scenes[-1]["from"] + scenes[-1]["duration"] == props["durationInFrames"]
    assert props["handle"] == "@Eraof_Ai"
    assert "AI-generated" in props["aiLabel"]
    assert props["sourceHost"] == "example.com"
    assert props["title"].startswith("Example Lab ships Lumen")


def test_short_narration_is_padded_to_20s_and_cta_is_not_bloated(brief):
    props = v2.build_reel_props(brief, audio_seconds=9.0)
    assert props["durationInFrames"] == 20 * 30
    cta = props["scenes"][-1]
    assert cta["duration"] <= v2.CTA_MAX_FRAMES


def test_long_narration_is_rejected(brief):
    with pytest.raises(ValueError):
        v2.build_reel_props(brief, audio_seconds=50.0)


def test_captions_follow_narration_and_stop_at_cta(brief):
    props = v2.build_reel_props(brief, audio_seconds=30.0)
    caps = props["captions"]
    assert caps, "captions expected"
    starts = [c["startMs"] for c in caps]
    assert starts == sorted(starts)
    assert all(c["endMs"] > c["startMs"] for c in caps)
    cta_ms = props["scenes"][-1]["from"] / 30 * 1000
    assert all(c["endMs"] <= cta_ms + 1 for c in caps)
    assert caps[0]["text"].split()[0] in brief["hook_narration"]
    assert caps[0]["startMs"] < 500  # first words land with the hook
    assert all(len(c["text"]) <= 40 for c in caps)


def test_points_come_from_the_brief(brief):
    props = v2.build_reel_props(brief, audio_seconds=25.0)
    assert props["points"] == brief["on_screen_points"]
    no_points = dict(brief, on_screen_points=[], technical_mechanism="Mechanism text.",
                     engineering_implication="Implication text.")
    assert v2.build_reel_props(no_points, 25.0)["points"] == ["Mechanism text.", "Implication text."]


# --------------------------------------------------------------------------- grounding

def test_stats_are_verbatim_from_the_brief(brief):
    stats = v2.extract_stats(brief)
    values = [s["value"] for s in stats]
    assert values == ["61.2%", "48.5%", "3x"]
    for st in stats:
        assert st["value"] in brief["proof_text"]
        assert st["label"].rstrip("…") in brief["proof_text"]


def test_no_numbers_beyond_the_brief(brief):
    props = v2.build_reel_props(brief, audio_seconds=30.0, image_file="source.jpg")
    assert v2.ungrounded_numbers(props, brief) == []
    # Every digit run anywhere in the on-screen text exists in the brief.
    reference = set(v2.numbers_in(v2.brief_text(brief)))
    shown = " ".join([props["title"], props["question"], *props["points"], *[c["text"] for c in props["captions"]],
                      *[s["value"] + " " + s["label"] for s in props["stats"]]])
    assert set(v2.numbers_in(shown)) <= reference


def test_brief_without_numbers_has_no_stat_card(brief):
    plain = dict(brief, title="Example Lab ships Lumen", proof_text="The lab published a technical report.",
                 hook_narration="Example Lab released Lumen today.",
                 body_narration="It reads a whole repository at once.", on_screen_points=["Reads whole repos"])
    props = v2.build_reel_props(plain, audio_seconds=22.0)
    assert props["stats"] == []
    assert "stat" not in [s["kind"] for s in props["scenes"]]
    shown = " ".join([props["title"], props["question"], *props["points"], *[c["text"] for c in props["captions"]]])
    assert v2.numbers_in(shown) == []


def test_version_numbers_and_years_are_not_stats():
    b = {"proof_text": "Gemini 3.8 ships in 2026 and GPT-5 follows; latency fell to 18 ms."}
    assert [s["value"] for s in v2.extract_stats(b)] == ["18 ms"]


def test_ungrounded_number_is_detected(brief):
    props = v2.build_reel_props(brief, audio_seconds=25.0)
    props["stats"].append({"value": "99%", "label": "invented"})
    assert v2.ungrounded_numbers(props, brief) == ["99"]


def test_render_refuses_ungrounded_numbers(monkeypatch, brief, audio, tmp_path):
    monkeypatch.setattr(v2, "remotion_available", lambda: True)
    monkeypatch.setattr(v2, "_audio_seconds", lambda p: 25.0)
    monkeypatch.setattr(v2, "_source_image", lambda b, d: (None, ""))
    real = v2.build_reel_props

    def tampered(*a, **k):
        props = real(*a, **k)
        props["title"] = "Up 400% overnight"
        return props

    monkeypatch.setattr(v2, "build_reel_props", tampered)
    called = []
    monkeypatch.setattr(v2, "_run", lambda cmd, timeout: called.append(cmd) or (0, ""))
    assert v2.render_reel_v2(brief, audio, tmp_path / "out.mp4") is None
    assert called == []


# --------------------------------------------------------------------------- fallback

def test_returns_none_when_node_or_remotion_missing(monkeypatch, brief, audio, tmp_path):
    monkeypatch.setattr(v2.shutil, "which", lambda name: None)
    assert v2.remotion_available() is False
    assert v2.render_reel_v2(brief, audio, tmp_path / "out.mp4") is None


def test_returns_none_when_node_modules_missing(monkeypatch, brief, audio, tmp_path):
    monkeypatch.setattr(v2, "REMOTION_DIR", tmp_path / "no_project")
    monkeypatch.setattr(v2.shutil, "which", lambda name: "/usr/bin/npx")
    assert v2.render_reel_v2(brief, audio, tmp_path / "out.mp4") is None


def test_returns_none_on_missing_audio(brief, tmp_path):
    assert v2.render_reel_v2(brief, tmp_path / "nope.mp3", tmp_path / "out.mp4") is None


def _stub_render_env(monkeypatch, seconds=25.0):
    monkeypatch.setattr(v2, "remotion_available", lambda: True)
    monkeypatch.setattr(v2, "_audio_seconds", lambda p: seconds)
    monkeypatch.setattr(v2, "_source_image", lambda b, d: (None, ""))


def test_returns_none_on_timeout(monkeypatch, brief, audio, tmp_path):
    _stub_render_env(monkeypatch)

    def slow(cmd, timeout):
        raise subprocess.TimeoutExpired(cmd, timeout)

    monkeypatch.setattr(v2, "_run", slow)
    monkeypatch.setenv("VIDEO_V2_TIMEOUT_S", "5")
    assert v2.render_reel_v2(brief, audio, tmp_path / "out.mp4") is None


def test_real_subprocess_timeout_is_caught(monkeypatch, brief, audio, tmp_path):
    """The process-group kill path: a real child that outlives the timeout."""
    _stub_render_env(monkeypatch)
    real_run = v2._run
    monkeypatch.setattr(v2, "REMOTION_DIR", tmp_path)
    monkeypatch.setattr(v2, "_run", lambda cmd, timeout: real_run(["sleep", "5"], 0.3))
    assert v2.render_reel_v2(brief, audio, tmp_path / "out.mp4") is None


def test_returns_none_on_render_error(monkeypatch, brief, audio, tmp_path):
    _stub_render_env(monkeypatch)
    monkeypatch.setattr(v2, "_run", lambda cmd, timeout: (1, "Error: boom"))
    assert v2.render_reel_v2(brief, audio, tmp_path / "out.mp4") is None


def test_returns_none_when_narration_too_long(monkeypatch, brief, audio, tmp_path):
    _stub_render_env(monkeypatch, seconds=60.0)
    called = []
    monkeypatch.setattr(v2, "_run", lambda cmd, timeout: called.append(cmd) or (0, ""))
    assert v2.render_reel_v2(brief, audio, tmp_path / "out.mp4") is None
    assert called == []


def test_successful_render_writes_props_and_output(monkeypatch, brief, audio, tmp_path):
    _stub_render_env(monkeypatch)
    seen = {}

    def fake_run(cmd, timeout):
        seen["cmd"] = cmd
        props_arg = next(a for a in cmd if a.startswith("--props="))
        seen["props"] = json.loads(Path(props_arg.split("=", 1)[1]).read_text())
        public = Path(next(a for a in cmd if a.startswith("--public-dir=")).split("=", 1)[1])
        seen["public"] = sorted(p.name for p in public.iterdir())
        Path(cmd[6]).write_bytes(b"\x00" * 20_000)
        return 0, ""

    monkeypatch.setattr(v2, "_run", fake_run)
    out = tmp_path / "reels" / "out.mp4"
    assert v2.render_reel_v2(brief, audio, out) == str(out)
    assert out.stat().st_size == 20_000
    assert seen["cmd"][:5] == ["npx", "--no", "remotion", "render", "src/index.ts"]
    assert seen["props"]["audio"] == "narration.mp3"
    assert seen["public"] == ["narration.mp3"]


# --------------------------------------------------------------------------- engine choice + experiment

def test_engine_defaults_to_v1(monkeypatch):
    monkeypatch.delenv("VIDEO_ENGINE", raising=False)
    assert v2.choose_video_engine() == "v1"
    monkeypatch.setenv("VIDEO_ENGINE", "v2")
    assert v2.choose_video_engine() == "v2"
    monkeypatch.setenv("VIDEO_ENGINE", "something-else")
    assert v2.choose_video_engine() == "v1"


def test_engine_ab_picks_both_arms(monkeypatch):
    monkeypatch.setenv("VIDEO_ENGINE", "ab")
    rng = random.Random(7)
    picks = {v2.choose_video_engine(rng=rng) for _ in range(40)}
    assert picks == {"v1", "v2"}


def test_video_engine_is_recorded_as_experiment_dimension():
    from src import experiments
    arms = experiments.record_post_variants(4242, {"format": "reel", "video_engine": "v2"})
    assert arms["video_engine"] == "v2"
    assert "video_engine" in experiments.DIMENSIONS
