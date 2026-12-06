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


# --------------------------------------------------------------------------- word-exact captions

def _words(pairs, step=300):
    """[(text, start_ms)] -> TTS-style word timings."""
    return [{"text": t, "startMs": s, "endMs": s + step - 20} for t, s in pairs]


def test_align_exact_and_split_numbers():
    tokens = ["Lumen", "scores", "61.2%,", "up", "3x."]
    timings = _words([("Lumen", 0), ("scores", 300), ("61.2", 600), ("%", 900), ("up", 1200), ("3x", 1500)])
    times, coverage = v2.align_words(tokens, timings)
    assert coverage == 1.0
    assert times[2] == (600, 1180)  # "61.2%," spans two boundary words
    assert times[4][0] == 1500


def test_align_several_tokens_in_one_boundary():
    tokens = ["state-of-the", "art", "model"]
    timings = _words([("stateoftheart", 0), ("model", 600)], step=600)
    times, coverage = v2.align_words(tokens, timings)
    assert coverage == 1.0
    assert times[0][0] == 0 and times[1][1] == 580 and times[2][0] == 600


def test_align_resyncs_after_an_extra_word():
    tokens = ["one", "two", "three", "four"]
    timings = _words([("one", 0), ("uh", 300), ("two", 600), ("three", 900), ("four", 1200)])
    times, coverage = v2.align_words(tokens, timings)
    assert coverage == 1.0
    assert times[1][0] == 600


def test_word_captions_drive_props_and_cta(brief):
    parts = v2.narration_parts(brief)
    tokens = [w for _, t in parts for w in t.split()]
    timings = _words([(w.strip(".,!?"), 150 + i * 280) for i, w in enumerate(tokens)])
    audio_s = (150 + len(tokens) * 280) / 1000 + 0.5
    props = v2.build_reel_props(brief, audio_seconds=audio_s, word_timings=timings)
    assert props["captionTiming"] == "words"
    caps = props["captions"]
    assert caps[0]["startMs"] == 150
    starts = {t["startMs"] for t in timings}
    assert all(c["startMs"] in starts for c in caps)  # every phrase starts exactly on a spoken word
    cta_first = 150 + (len(tokens) - len(parts[-1][1].split())) * 280
    assert props["scenes"][-1]["from"] <= int(cta_first / 1000 * 30) + 1
    assert v2.ungrounded_numbers(props, brief) == []


def test_word_captions_fall_back_when_timings_do_not_match(brief):
    timings = _words([("completely", 0), ("different", 300), ("words", 600)])
    props = v2.build_reel_props(brief, audio_seconds=25.0, word_timings=timings)
    assert props["captionTiming"] == "estimate"
    assert props["captions"]


def test_scale_word_timings_uses_measured_ratio_or_filter_factor():
    from src.video_synthesizer import _scale_word_timings
    words = [{"text": "hi", "startMs": 1000.0, "endMs": 1500.0}]
    assert _scale_word_timings(words, 10.0, 9.0, 0.9)[0]["startMs"] == 900      # measured agrees
    assert _scale_word_timings(words, 10.0, 12.0, 0.9)[0]["startMs"] == 900     # measured off by >5%: implied wins
    assert _scale_word_timings(words, None, None, 1.0)[0]["endMs"] == 1500


def test_synthesize_audio_returns_scaled_word_timings(monkeypatch, tmp_path):
    import asyncio
    from src import video_synthesizer as vs

    class FakeCommunicate:
        def __init__(self, text, voice, rate="+0%", boundary="SentenceBoundary"):
            assert boundary == "WordBoundary"

        async def stream(self):
            yield {"type": "audio", "data": b"\x01" * 4000}
            yield {"type": "WordBoundary", "offset": 1_000_000, "duration": 2_000_000, "text": "Hello"}
            yield {"type": "WordBoundary", "offset": 4_000_000, "duration": 2_000_000, "text": "world"}

    def fake_ffmpeg(cmd, **kw):
        Path(cmd[-1]).write_bytes(b"\x02" * 4000)
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    durations = {}
    monkeypatch.setattr(vs.edge_tts, "Communicate", FakeCommunicate)
    monkeypatch.setattr(vs.subprocess, "run", fake_ffmpeg)
    monkeypatch.setattr(vs, "_probe_duration", lambda p: durations.setdefault("raw" if "raw_tts" in str(p) else "out",
                                                                              10.0 if "raw_tts" in str(p) else 9.6))
    words = []
    persona = {"voice_profile": {"pitch_factor": 1.0, "tempo": 1.04}}
    asyncio.run(vs.synthesize_audio("Hello world", tmp_path / "v.mp3", persona=persona, word_timings=words))
    assert [w["text"] for w in words] == ["Hello", "world"]
    assert words[0]["startMs"] == 96 and words[1]["startMs"] == 384  # 100 / 400 ms scaled by 0.96


def test_render_passes_word_timings_into_props(monkeypatch, brief, audio, tmp_path):
    _stub_render_env(monkeypatch)
    seen = {}

    def fake_run(cmd, timeout):
        props_arg = next(a for a in cmd if a.startswith("--props="))
        seen["props"] = json.loads(Path(props_arg.split("=", 1)[1]).read_text())
        Path(cmd[6]).write_bytes(b"\x00" * 20_000)
        return 0, ""

    monkeypatch.setattr(v2, "_run", fake_run)
    parts = v2.narration_parts(brief)
    tokens = [w for _, t in parts for w in t.split()]
    timings = _words([(w, 100 + i * 250) for i, w in enumerate(tokens)])
    assert v2.render_reel_v2(brief, audio, tmp_path / "o.mp4", word_timings=timings)
    assert seen["props"]["captionTiming"] == "words"


# --------------------------------------------------------------------------- render speed

def test_backdrop_is_preblurred_at_card_size(tmp_path):
    from PIL import Image
    Image.new("RGB", (1600, 1000), (240, 240, 240)).save(tmp_path / "source.png")
    name = v2._make_backdrop(tmp_path, "source.png")
    assert name == "source_bg.jpg"
    bg = Image.open(tmp_path / name)
    assert bg.size == v2.SOURCE_CARD
    assert max(bg.getpixel((480, 380))) < 160  # darkened like the old CSS brightness(0.55)


def test_backdrop_skipped_without_image(tmp_path):
    assert v2._make_backdrop(tmp_path, None) is None
    assert v2._make_backdrop(tmp_path, "missing.png") is None


def test_gl_flag_defaults_to_angle_and_can_be_turned_off(monkeypatch):
    monkeypatch.delenv("VIDEO_V2_GL", raising=False)
    assert v2._gl_flags() == ["--gl=angle"]
    monkeypatch.setenv("VIDEO_V2_GL", "default")
    assert v2._gl_flags() == []
    monkeypatch.setenv("VIDEO_V2_GL", "swangle")
    assert v2._gl_flags() == ["--gl=swangle"]


def test_render_command_uses_gl_flag_and_backdrop(monkeypatch, brief, audio, tmp_path):
    from PIL import Image
    monkeypatch.setattr(v2, "remotion_available", lambda: True)
    monkeypatch.setattr(v2, "_audio_seconds", lambda p: 25.0)
    monkeypatch.delenv("VIDEO_V2_GL", raising=False)
    img = tmp_path / "hero.png"
    Image.new("RGB", (800, 500), (10, 200, 180)).save(img)
    b = dict(brief, source_image_path=str(img), source_image_credit="Image: lab")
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
    assert v2.render_reel_v2(b, audio, tmp_path / "o.mp4")
    assert "--gl=angle" in seen["cmd"]
    assert seen["props"]["sourceBackdrop"] == "source_bg.jpg"
    assert seen["public"] == ["narration.mp3", "source.png", "source_bg.jpg"]


# --------------------------------------------------------------------------- karaoke captions

def test_word_captions_carry_per_word_times(brief):
    parts = v2.narration_parts(brief)
    tokens = [w for _, t in parts for w in t.split()]
    timings = _words([(w, 100 + i * 250) for i, w in enumerate(tokens)])
    props = v2.build_reel_props(brief, audio_seconds=(100 + len(tokens) * 250) / 1000 + 0.5, word_timings=timings)
    for cap in props["captions"]:
        assert " ".join(w["text"] for w in cap["words"]) == cap["text"]
        assert cap["words"][0]["startMs"] == cap["startMs"]
        assert [w["startMs"] for w in cap["words"]] == sorted(w["startMs"] for w in cap["words"])


def test_estimated_captions_have_no_word_highlight(brief):
    props = v2.build_reel_props(brief, audio_seconds=25.0)
    assert all("words" not in c for c in props["captions"])


def test_ungrounded_check_covers_karaoke_words(brief):
    parts = v2.narration_parts(brief)
    tokens = [w for _, t in parts for w in t.split()]
    timings = _words([(w, 100 + i * 250) for i, w in enumerate(tokens)])
    props = v2.build_reel_props(brief, audio_seconds=(100 + len(tokens) * 250) / 1000 + 0.5, word_timings=timings)
    props["captions"][0]["words"][0]["text"] = "77%"
    assert v2.ungrounded_numbers(props, brief) == ["77"]
