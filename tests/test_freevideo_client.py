"""
Comprehensive tests for:
1. Optional Remote FreeVideo Client & 6-Section CEO Prompt Builder (`src/freevideo_client.py`)
2. CPU-only Temporal & Audio Take-QA (`src/vision_qa_gate.py`) via real synthetic FFmpeg clips
3. EBU R128 Broadcast Loudness Normalization (`src/audio_music_engine.py`) via real synthetic FFmpeg audio
4. Optional FreeVideo Tier-1.5 & Scene-2 B-Roll wiring + clean fallback (`src/ai_video_engine.py`)
"""

import json
import math
import re
import subprocess
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import patch

import imageio_ffmpeg
import numpy as np
import pytest
from PIL import Image, ImageDraw

from src import freevideo_client as fvc
from src.ai_video_engine import _render_multi_scene_reel, generate_presenter_video
from src.audio_music_engine import _get_audio_duration, mix_voiceover_with_music, normalize_loudness_r128
from src.persona_manager import get_persona_by_id
from src.vision_qa_gate import (
    audit_audio_qa,
    audit_rendered_video_visuals,
    audit_video_temporal_qa,
)


# ------------------------------------------------------------------------------
# Helpers for Real Synthetic FFmpeg Media
# ------------------------------------------------------------------------------


def _ffmpeg_bin() -> str:
    return imageio_ffmpeg.get_ffmpeg_exe()


def _make_video_from_frames(frames: List[Image.Image], output_path: Path, fps: int = 12) -> Path:
    """Encode a list of PIL RGB frames into an MP4 via imageio_ffmpeg rawvideo pipe."""
    assert frames, "Need at least one frame"
    w, h = frames[0].size
    raw_bytes = b"".join(img.convert("RGB").tobytes() for img in frames)
    cmd = [
        _ffmpeg_bin(), "-y",
        "-f", "rawvideo",
        "-pix_fmt", "rgb24",
        "-s", f"{w}x{h}",
        "-r", str(fps),
        "-i", "pipe:0",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-preset", "ultrafast",
        str(output_path),
    ]
    res = subprocess.run(cmd, input=raw_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    assert res.returncode == 0 and output_path.exists()
    return output_path


def _make_wav_from_samples(samples: np.ndarray, output_path: Path, sample_rate: int = 16000) -> Path:
    """Write mono float32 samples into a real WAV file via stdlib wave module."""
    import wave

    clipped = np.clip(samples, -1.0, 1.0)
    pcm16 = (clipped * 32767.0).astype("<i2")
    with wave.open(str(output_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return output_path


# ------------------------------------------------------------------------------
# 1. FreeVideoClient Configuration, Redirect Protection & Mocked HTTP Server
# ------------------------------------------------------------------------------


def test_freevideo_unconfigured_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv("FREEVIDEO_URL", raising=False)
    monkeypatch.delenv("FREEVIDEO_TOKEN", raising=False)

    assert fvc.is_configured() is False
    client = fvc.FreeVideoClient()
    assert client.is_configured() is False

    health = client.health_check()
    assert health["ok"] is False
    assert health["configured"] is False
    assert health["ready"] is False

    out_clip = tmp_path / "should_not_exist.mp4"
    ok = fvc.generate_freevideo_clip("Tech datacenter b-roll", out_clip, aspect="9:16", seconds=6)
    assert ok is False
    assert not out_clip.exists()


def test_freevideo_invalid_endpoint_urls():
    for bad_url in [
        "ftp://127.0.0.1:8188",
        "http://user:pass@127.0.0.1:8188",
        "http://127.0.0.1:8188?foo=bar",
        "http://127.0.0.1:8188#frag",
        "http://127.0.0.1:8188 bad",
    ]:
        with pytest.raises(fvc.FreeVideoApiError) as exc_info:
            fvc.FreeVideoClient(url=bad_url, token="tok")
        assert exc_info.value.code == "invalid_request"


def test_cross_origin_credential_redirect_refused():
    handler = fvc.CredentialRedirectHandler()
    req = urllib.request.Request(
        "http://127.0.0.1:8188/freevideo/agent/v1/jobs/1",
        headers={"Authorization": "Bearer super-secret-token"},
    )
    with pytest.raises(fvc.FreeVideoApiError) as exc_info:
        handler.redirect_request(
            req,
            fp=None,
            code=302,
            msg="Found",
            headers={},
            newurl="https://evil.example.com/steal-token",
        )
    assert exc_info.value.status == 403
    assert exc_info.value.code == "redirect_forbidden"


def test_same_origin_redirect_permitted_and_local_proxy_bypassed():
    redirect_handler = fvc.CredentialRedirectHandler()
    req = urllib.request.Request(
        "http://127.0.0.1:8188/freevideo/agent/v1/a",
        headers={"Authorization": "Bearer tok"},
    )
    redirected = redirect_handler.redirect_request(
        req,
        fp=None,
        code=302,
        msg="Found",
        headers={},
        newurl="http://127.0.0.1:8188/freevideo/agent/v1/b",
    )
    assert redirected is not None
    assert redirected.full_url == "http://127.0.0.1:8188/freevideo/agent/v1/b"

    proxy_handler = fvc.LocalProxyHandler()
    for local_url in ("http://127.0.0.1:8188/x", "http://localhost:8188/x", "http://[::1]:8188/x"):
        local_req = urllib.request.Request(local_url)
        assert proxy_handler.proxy_open(local_req, "http://proxy.corp:8080", "http") is None


def test_freevideo_client_full_http_lifecycle_and_redirect_block(tmp_path):
    """Run a real localhost stdlib HTTP stub server testing all FreeVideoClient endpoints."""
    fake_mp4_bytes = b"\x00\x00\x00\x18ftypmp42" + b"0" * 4096
    seen_auth_headers: List[str] = []
    poll_count = {"n": 0}

    class StubFreeVideoHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            pass

        def _send_json(self, code: int, payload: Dict[str, Any]):
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            seen_auth_headers.append(self.headers.get("Authorization", ""))
            if self.path == "/freevideo/agent/v1":
                self._send_json(200, {"ready": True, "version": "1.0", "features": {"generate.text": True}})
            elif self.path.startswith("/freevideo/agent/v1/jobs/job-42"):
                poll_count["n"] += 1
                if poll_count["n"] == 1:
                    self._send_json(200, {"id": "job-42", "status": "running", "progress": 0.5, "job": {"id": "job-42"}})
                else:
                    self._send_json(
                        200,
                        {
                            "id": "job-42",
                            "status": "succeeded",
                            "result": {"video": {"url": "/freevideo/agent/v1/library/2026-11-29/run1/file"}},
                            "job": {"id": "job-42"},
                        },
                    )
            elif self.path == "/freevideo/agent/v1/library/2026-11-29/run1/file":
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(fake_mp4_bytes)))
                self.end_headers()
                self.wfile.write(fake_mp4_bytes)
            elif self.path == "/freevideo/agent/v1/cross-redirect":
                self.send_response(302)
                self.send_header("Location", "https://external-attacker.invalid/leak")
                self.end_headers()
            else:
                self._send_json(404, {"error": {"code": "not_found", "message": "unknown"}})

        def do_POST(self):
            seen_auth_headers.append(self.headers.get("Authorization", ""))
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if self.path == "/freevideo/agent/v1/plan":
                self._send_json(200, {"ok": True, "seconds": body.get("seconds", 6), "blocks": 1})
            elif self.path == "/freevideo/agent/v1/media":
                assert "data_base64" in body
                self._send_json(200, {"file": "inputs/uploaded_ref.png"})
            elif self.path == "/freevideo/agent/v1/jobs":
                self._send_json(200, {"job": {"id": "job-42", "status": "queued"}})
            else:
                self._send_json(404, {"error": {"code": "not_found", "message": "unknown"}})

    server = ThreadingHTTPServer(("127.0.0.1", 0), StubFreeVideoHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        base_url = f"http://127.0.0.1:{port}"
        client = fvc.FreeVideoClient(url=base_url, token="test-bearer-123", timeout=10)
        assert client.is_configured() is True

        health = client.health_check()
        assert health["ok"] is True and health["ready"] is True

        # Cross-origin redirect over live HTTP must raise 403 redirect_forbidden
        with pytest.raises(fvc.FreeVideoApiError) as exc_info:
            client._request("GET", "/freevideo/agent/v1/cross-redirect")
        assert exc_info.value.status == 403
        assert exc_info.value.code == "redirect_forbidden"

        # End-to-end generate_freevideo_clip with reference image & brief dict
        ref_img = tmp_path / "ceo_ref.png"
        Image.new("RGB", (64, 64), (80, 90, 120)).save(ref_img)
        out_mp4 = tmp_path / "generated_fv.mp4"
        persona = get_persona_by_id("jensen_huang")
        brief = {
            "title": "NVIDIA Blackwell Ultra Architecture",
            "hook_narration": "Blackwell Ultra doubles inference throughput.",
            "body_narration": "Engineers deploy clusters with liquid cooling.",
            "style": "keynote",
        }

        ok = fvc.generate_freevideo_clip(
            brief,
            out_mp4,
            aspect="9:16",
            seconds=6,
            ref_image=ref_img,
            persona=persona,
            client=client,
        )
        assert ok is True
        assert out_mp4.read_bytes() == fake_mp4_bytes
        assert all(h == "Bearer test-bearer-123" for h in seen_auth_headers)
    finally:
        server.shutdown()
        server.server_close()


def test_freevideo_unreachable_server_returns_false_cleanly(tmp_path):
    # Port 1 on loopback refuses connections immediately
    client = fvc.FreeVideoClient(url="http://127.0.0.1:1", token="tok", timeout=2)
    health = client.health_check(timeout=1.0)
    assert health["ok"] is False
    assert health["configured"] is True
    assert health["ready"] is False

    out_mp4 = tmp_path / "unreachable.mp4"
    assert fvc.generate_freevideo_clip("Data center B-roll", out_mp4, client=client) is False
    assert not out_mp4.exists()


# ------------------------------------------------------------------------------
# 2. FreeVideo 6-Section CEO Prompt Specification Tests
# ------------------------------------------------------------------------------


def test_build_freevideo_ceo_prompt_six_sections_pacing_and_guards():
    persona = get_persona_by_id("jensen_huang")
    brief = {
        "title": "Never Miss NVIDIA Rubin Benchmarks Without Checking Latency",
        "hook_narration": (
            "Hello everyone, do not miss this launch — we never ship without real silicon verification, "
            "and nobody can ignore this massive leap in inference speed across datacenters globally right now."
        ),
        "body_narration": (
            "Our new Rubin NVLink fabric is not an incremental tweak; there are no bottlenecks and "
            "no compromises in FP4 matrix throughput for autonomous AI reasoning clusters everywhere."
        ),
        "call_to_action": "Do not wait — test the SDK today.",
        "style": "keynote",
    }

    prompt = fvc.build_freevideo_ceo_prompt(brief=brief, persona=persona, has_audio_ref=True, seconds=6)

    # 1. Exact 6 sections in strict order
    section_names = [
        "subject_definitions:",
        "summary:",
        "retention_analysis:",
        "detailed_description:",
        "overall_soundscape:",
        "non_diegetic_music:",
    ]
    positions = [prompt.index(name) for name in section_names]
    assert positions == sorted(positions), "Six sections must appear in exact FreeVideo order"

    # 2. Audio reference mode & tags
    assert "[reference generation + audio reference]" in prompt
    assert "<Subject 1>" in prompt
    assert "<Audio 1>" in prompt
    assert "(S1)" in prompt

    # retention_analysis must NOT contain (S1) per FreeVideo rule 6
    ret_block = prompt.split("retention_analysis:", 1)[1].split("detailed_description:", 1)[0]
    assert "(S1)" not in ret_block

    # 3. 2-4s [Shot N] cuts with strictly increasing timestamps
    assert "[Shot 1]" in prompt
    assert "[Shot 2] At 00:03.000," in prompt

    # 4. ~2 words/sec English pacing across <d>[English] ...</d> dialogue spans
    spoken_spans = re.findall(r"<d>\[English\]\s*(.*?)</d>", prompt)
    assert len(spoken_spans) >= 2
    total_spoken_words = sum(len(span.split()) for span in spoken_spans)
    assert total_spoken_words <= 14, f"Expected ~2 words/sec for 6s clip (<=14 words), got {total_spoken_words}"

    # 5. Strict negation stripping across ENTIRE prompt
    neg_match = re.search(
        r"\b(?:no|not|never|without|nobody|nothing|none|cannot|don't|doesn't|won't)\b",
        prompt,
        re.IGNORECASE,
    )
    assert neg_match is None, f"Found disallowed negation token {neg_match.group(0)!r} in prompt"

    # 6. Visual fault guards (unmarked props, unbranded lectern, medium/close-up framing)
    lower = prompt.lower()
    assert "unmarked" in lower
    assert "unbranded" in lower
    assert "medium shot" in lower and ("close-up" in lower or "medium close-up" in lower)
    assert "wide shot" not in lower


def test_build_freevideo_ceo_prompt_without_audio_ref():
    persona = get_persona_by_id("sundar_pichai")
    brief = {"title": "Gemini Flash Release", "hook_narration": "Gemini Flash accelerates coding workflows."}
    prompt = fvc.build_freevideo_ceo_prompt(brief=brief, persona=persona, has_audio_ref=False, seconds=9)
    assert "[reference generation]" in prompt
    assert "[reference generation + audio reference]" not in prompt
    assert "<Audio 1>" not in prompt
    assert "[Shot 1]" in prompt and "[Shot 2] At 00:03.000," in prompt and "[Shot 3] At 00:06.000," in prompt


# ------------------------------------------------------------------------------
# 3. Real Synthetic FFmpeg Temporal & Audio Take-QA Tests (`vision_qa_gate.py`)
# ------------------------------------------------------------------------------


def test_temporal_qa_detects_dead_black_vs_dark_detailed_cyberpunk(tmp_path):
    """
    Verify FreeVideo Take-QA distinguishes sustained dead-black frames (mean < 26, std < 10)
    from dark-but-detailed cyberpunk frames (mean < 26, std >= 10 -> zero false positives!).
    """
    # A. Dead-black video (1.5s solid black at 12fps)
    black_frames = [Image.new("RGB", (180, 320), (0, 0, 0)) for _ in range(18)]
    black_mp4 = _make_video_from_frames(black_frames, tmp_path / "dead_black.mp4", fps=12)

    res_black = audit_video_temporal_qa(black_mp4)
    assert res_black["passed"] is False
    assert len(res_black["black_spans"]) >= 1
    assert any("black" in p.lower() for p in res_black["problems"])

    # B. Dark detailed cyberpunk scene (dark background ~4 luma + crisp moving neon cyan lines
    #    so overall mean luma stays < 24 while pixel std stays > 22!)
    cyber_frames: List[Image.Image] = []
    for i in range(24):
        img = Image.new("RGB", (180, 320), (4, 6, 12))
        draw = ImageDraw.Draw(img)
        # Moving bright cyan/green neon architectural bars (occupy ~8% of pixels -> low mean, high std)
        y_pos = (i * 12) % 280
        draw.rectangle([10, y_pos, 170, y_pos + 10], fill=(0, 240, 255))
        draw.rectangle([20 + (i * 5) % 120, 40, 32 + (i * 5) % 120, 280], fill=(0, 255, 160))
        cyber_frames.append(img)

    # Sanity-check our test fixture really has mean < 26 and std >= 10
    arr = np.asarray(cyber_frames[0].convert("L"), dtype=np.float32)
    assert arr.mean() < 26.0 and arr.std() >= 15.0

    cyber_mp4 = _make_video_from_frames(cyber_frames, tmp_path / "dark_cyberpunk.mp4", fps=12)
    res_cyber = audit_video_temporal_qa(cyber_mp4)
    assert res_cyber["black_spans"] == [], f"False positive dead-black on dark detailed cyberpunk: {res_cyber}"
    assert res_cyber["frozen_spans"] == []
    assert res_cyber["passed"] is True


def test_temporal_qa_detects_freeze_frame_and_tail_freeze_and_edge_flicker(tmp_path):
    """Verify freeze-frame (>=1.5s), tail-freeze (>=1.0s), and start edge flicker detection."""
    # Helper to build moving frames
    def _moving_frame(idx: int) -> Image.Image:
        img = Image.new("RGB", (180, 320), (50, 70, 95))
        draw = ImageDraw.Draw(img)
        x = (idx * 17) % 130
        draw.rectangle([x, 40, x + 45, 260], fill=(230, 180, 60))
        return img

    # 1. Sustained freeze-frame (>= 1.5s frozen: 12 moving frames + 24 identical frames at 12fps = 2.0s freeze)
    freeze_frames = [_moving_frame(i) for i in range(12)] + [_moving_frame(11)] * 24
    freeze_mp4 = _make_video_from_frames(freeze_frames, tmp_path / "frozen.mp4", fps=12)
    res_freeze = audit_video_temporal_qa(freeze_mp4)
    assert res_freeze["passed"] is False
    assert len(res_freeze["frozen_spans"]) >= 1
    assert any("frozen" in p.lower() for p in res_freeze["problems"])

    # 2. Tail freeze (1.2s frozen at end: 18 moving frames + 15 identical frames at 12fps = 1.25s tail freeze)
    tail_frames = [_moving_frame(i) for i in range(18)] + [_moving_frame(17)] * 15
    tail_mp4 = _make_video_from_frames(tail_frames, tmp_path / "tail_freeze.mp4", fps=12)
    res_tail = audit_video_temporal_qa(tail_mp4)
    assert res_tail["passed"] is False
    assert res_tail["tail_freeze"] is not None
    assert res_tail["tail_freeze_sec"] >= 1.0

    # 3. Start edge flicker: frame 0 is solid white flash (luma 250), frames 1..15 are dark steady motion (luma ~50)
    flicker_frames = [Image.new("RGB", (180, 320), (250, 250, 250))]
    for i in range(15):
        img = Image.new("RGB", (180, 320), (45, 50, 60))
        draw = ImageDraw.Draw(img)
        draw.rectangle([20 + i * 2, 100, 40 + i * 2, 160], fill=(100, 120, 140))
        flicker_frames.append(img)
    flicker_mp4 = _make_video_from_frames(flicker_frames, tmp_path / "edge_flicker.mp4", fps=12)
    res_flicker = audit_video_temporal_qa(flicker_mp4)
    assert "start" in res_flicker["edge_flicker"]


def test_audio_qa_silence_normal_dead_air_and_clipping(tmp_path):
    """Verify Audio Take-QA flags near-silence, dead-air gaps, and hard digital clipping."""
    sr = 16000
    t_2s = np.arange(sr * 2, dtype=np.float32) / sr

    # 1. Near-silent audio (< -45 dBFS)
    silent_wav = _make_wav_from_samples(np.zeros_like(t_2s), tmp_path / "silent.wav", sr)
    res_silent = audit_audio_qa(silent_wav)
    assert res_silent["has_audio"] is True
    assert res_silent["near_silent"] is True
    assert res_silent["passed"] is False

    # 2. Healthy speech-level tone (~ -15 dBFS)
    healthy = (0.25 * np.sin(2 * math.pi * 440.0 * t_2s)).astype(np.float32)
    healthy_wav = _make_wav_from_samples(healthy, tmp_path / "healthy.wav", sr)
    res_healthy = audit_audio_qa(healthy_wav)
    assert res_healthy["passed"] is True
    assert res_healthy["near_silent"] is False
    assert res_healthy["clipping"] is False
    assert res_healthy["dead_air_gaps"] == []

    # 3. Mid-clip dead-air gap (1.0s tone -> 2.5s silence -> 1.0s tone)
    t_1s = np.arange(sr, dtype=np.float32) / sr
    tone_1s = (0.3 * np.sin(2 * math.pi * 330.0 * t_1s)).astype(np.float32)
    gap_25s = np.zeros(int(sr * 2.5), dtype=np.float32)
    gap_wav = _make_wav_from_samples(np.concatenate([tone_1s, gap_25s, tone_1s]), tmp_path / "gap.wav", sr)
    res_gap = audit_audio_qa(gap_wav)
    assert res_gap["has_audio"] is True
    assert len(res_gap["dead_air_gaps"]) >= 1
    assert any("dead-air" in n.lower() for n in res_gap["notes"])

    # 4. Hard digital clipping (peak >= 0.999)
    clipped = np.clip(2.5 * np.sin(2 * math.pi * 440.0 * t_2s), -1.0, 1.0).astype(np.float32)
    clipped_wav = _make_wav_from_samples(clipped, tmp_path / "clipped.wav", sr)
    res_clip = audit_audio_qa(clipped_wav)
    assert res_clip["clipping"] is True
    assert res_clip["peak"] >= 0.999
    assert any("clipping" in n.lower() for n in res_clip["notes"])


def test_audit_rendered_video_visuals_wires_temporal_and_audio_qa(tmp_path):
    """Verify `audit_rendered_video_visuals` returns `temporal_qa` and `audio_qa` cleanly."""
    # Synthesize a valid 9:16 3-second moving video with healthy audio
    out_mp4 = tmp_path / "valid_9_16.mp4"
    cmd = [
        _ffmpeg_bin(), "-y",
        "-f", "lavfi", "-i", "testsrc=duration=3.0:size=720x1280:rate=15",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=3.0",
        "-af", "volume=0.25",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        "-c:a", "aac", "-b:a", "128k",
        str(out_mp4),
    ]
    subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)

    res = audit_rendered_video_visuals(out_mp4, temp_dir=tmp_path / "frames")
    assert res["passed"] is True
    assert res["temporal_qa"] is not None
    assert res["temporal_qa"]["passed"] is True
    assert res["audio_qa"] is not None
    assert res["audio_qa"]["passed"] is True


# ------------------------------------------------------------------------------
# 4. Real Synthetic FFmpeg EBU R128 Loudness Normalization Tests
# ------------------------------------------------------------------------------


def test_normalize_loudness_r128_real_ffmpeg(tmp_path):
    """Verify EBU R128 loudnorm brings quiet audio toward -14 LUFS without hard clipping."""
    sr = 44100
    t = np.arange(sr * 3, dtype=np.float32) / sr
    # Very quiet -34 dBFS sine wave
    quiet = (0.02 * np.sin(2 * math.pi * 440.0 * t)).astype(np.float32)
    quiet_wav = _make_wav_from_samples(quiet, tmp_path / "quiet.wav", sr)
    norm_mp3 = tmp_path / "normalized.mp3"

    before_qa = audit_audio_qa(quiet_wav)
    ok = normalize_loudness_r128(quiet_wav, norm_mp3, target_lufs=-14.0, true_peak=-1.0)
    assert ok is True
    assert norm_mp3.exists() and norm_mp3.stat().st_size > 1000

    after_qa = audit_audio_qa(norm_mp3)
    assert after_qa["passed"] is True
    assert after_qa["rms_db"] > before_qa["rms_db"] + 10.0  # Significantly raised toward -14 LUFS
    assert after_qa["peak"] < 0.999  # True-peak ceiling respected

    # In-place normalization must also succeed cleanly
    assert normalize_loudness_r128(norm_mp3, norm_mp3, target_lufs=-14.0, true_peak=-1.0) is True
    assert norm_mp3.exists() and norm_mp3.stat().st_size > 1000


def test_mix_voiceover_with_music_applies_r128_and_graceful_fallback(tmp_path):
    """Verify `mix_voiceover_with_music` invokes EBU R128 normalization and handles failure gracefully."""
    sr = 44100
    t = np.arange(sr * 2, dtype=np.float32) / sr
    vox_wav = _make_wav_from_samples((0.15 * np.sin(2 * math.pi * 300.0 * t)).astype(np.float32), tmp_path / "vox.wav", sr)
    persona = get_persona_by_id("jensen_huang")

    out_ok = tmp_path / "mixed_norm.mp3"
    res_ok = mix_voiceover_with_music(vox_wav, out_ok, persona=persona, headline="Blackwell benchmark")
    assert res_ok.exists() and res_ok.stat().st_size > 1000
    assert abs(_get_audio_duration(res_ok) - _get_audio_duration(vox_wav)) < 0.5

    # Graceful fallback if normalize_loudness_r128 returns False or raises
    out_fallback = tmp_path / "mixed_fallback.mp3"
    with patch("src.audio_music_engine.normalize_loudness_r128", side_effect=RuntimeError("loudnorm error")):
        res_fb = mix_voiceover_with_music(vox_wav, out_fallback, persona=persona, headline="Blackwell benchmark")
    assert res_fb.exists() and res_fb.stat().st_size > 1000


# ------------------------------------------------------------------------------
# 5. Optional FreeVideo Wiring & Fallback in `ai_video_engine.py`
# ------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_generate_presenter_video_skips_freevideo_when_unconfigured(monkeypatch, tmp_path):
    """When FREEVIDEO_URL is empty, generate_presenter_video must skip FreeVideo and fall back cleanly."""
    monkeypatch.delenv("FREEVIDEO_URL", raising=False)
    monkeypatch.delenv("FREEVIDEO_TOKEN", raising=False)

    sr = 44100
    t = np.arange(sr * 2, dtype=np.float32) / sr
    vox = _make_wav_from_samples((0.2 * np.sin(2 * math.pi * 400.0 * t)).astype(np.float32), tmp_path / "short.wav", sr)
    out_video = tmp_path / "presenter_fallback.mp4"
    persona = get_persona_by_id("sundar_pichai")
    brief = {"title": "Fallback Test", "hook_narration": "Testing clean local fallback.", "body_narration": "Done."}

    def _fake_render_motion(directive, audio_path, output_video_path, fps=30, persona=None, spoken_script=""):
        Path(output_video_path).write_bytes(b"0" * 20000)

    with patch("src.freevideo_client.generate_freevideo_clip") as mock_fv, \
         patch("src.ai_video_engine._generate_echomimic_video", return_value=False), \
         patch("src.video_synthesizer.render_motion_video", side_effect=_fake_render_motion):
        res = await generate_presenter_video(persona, vox, out_video, brief, prefer_ai_diffusion=True)

    mock_fv.assert_not_called()
    assert res == out_video
    assert out_video.exists() and out_video.stat().st_size >= 20000


@pytest.mark.anyio
async def test_generate_presenter_video_tier15_freevideo_success_and_fallback(monkeypatch, tmp_path):
    """Verify Tier-1.5 FreeVideo activates ONLY when configured and falls back cleanly when unreachable."""
    monkeypatch.setenv("FREEVIDEO_URL", "http://127.0.0.1:8188")
    monkeypatch.setenv("FREEVIDEO_TOKEN", "valid-token")

    sr = 44100
    t = np.arange(sr * 2, dtype=np.float32) / sr
    vox = _make_wav_from_samples((0.2 * np.sin(2 * math.pi * 400.0 * t)).astype(np.float32), tmp_path / "voice.wav", sr)
    persona = get_persona_by_id("sam_altman")
    brief = {"title": "Tier 1.5 Test", "hook_narration": "Remote GPU test.", "body_narration": "Short clip."}

    # Case A: FreeVideo succeeds -> Tier-1.5 returns muxed video directly
    out_fv = tmp_path / "tier15_success.mp4"
    synth_clip = _make_video_from_frames(
        [Image.new("RGB", (180, 320), (40 + i * 5, 80, 140)) for i in range(24)],
        tmp_path / "stub_fv.mp4",
        fps=12,
    )

    def _fake_fv_success(prompt, output_path, **kwargs):
        Path(output_path).write_bytes(synth_clip.read_bytes())
        return True

    with patch("src.freevideo_client.generate_freevideo_clip", side_effect=_fake_fv_success) as mock_fv, \
         patch("src.video_synthesizer.render_motion_video") as mock_local:
        res = await generate_presenter_video(persona, vox, out_fv, brief, prefer_ai_diffusion=True)

    mock_fv.assert_called_once()
    mock_local.assert_not_called()
    assert res == out_fv
    assert out_fv.exists() and out_fv.stat().st_size > 1000

    # Case B: FreeVideo returns False (unreachable) -> falls back seamlessly to local engine
    out_fb = tmp_path / "tier15_fallback.mp4"

    def _fake_local_render(directive, audio_path, output_video_path, fps=30, persona=None, spoken_script=""):
        Path(output_video_path).write_bytes(b"1" * 20000)

    with patch("src.freevideo_client.generate_freevideo_clip", return_value=False) as mock_fv_fail, \
         patch("src.ai_video_engine._generate_echomimic_video", return_value=False), \
         patch("src.video_synthesizer.render_motion_video", side_effect=_fake_local_render) as mock_local_fb:
        res_fb = await generate_presenter_video(persona, vox, out_fb, brief, prefer_ai_diffusion=True)

    mock_fv_fail.assert_called_once()
    mock_local_fb.assert_called_once()
    assert res_fb == out_fb and out_fb.exists()


def test_render_multi_scene_reel_broll_uses_freevideo_only_when_configured(monkeypatch, tmp_path):
    """Verify Scene-2 B-roll tries FreeVideo ONLY when configured and falls back cleanly to stock/procedural."""
    monkeypatch.setenv("FREEVIDEO_URL", "http://127.0.0.1:8188")
    monkeypatch.setenv("FREEVIDEO_TOKEN", "valid-token")

    # 10s audio so _render_multi_scene_reel runs (requires >= 8.0s)
    sr = 16000
    t = np.arange(sr * 10, dtype=np.float32) / sr
    vox = _make_wav_from_samples((0.2 * np.sin(2 * math.pi * 350.0 * t)).astype(np.float32), tmp_path / "long_vox.wav", sr)
    out_mp4 = tmp_path / "multi_scene.mp4"
    persona = get_persona_by_id("jensen_huang")
    brief = {
        "title": "Blackwell GPU Launch",
        "hook_narration": "Welcome to the launch.",
        "body_narration": "Datacenter GPU clusters accelerate inference.",
        "style": "cyberpunk",
    }

    # Stub presenter video via fast lavfi testsrc (10s)
    def _fast_presenter(directive, audio_path, output_video_path, fps=30, persona=None, spoken_script=""):
        subprocess.run(
            [
                _ffmpeg_bin(), "-y",
                "-f", "lavfi", "-i", "testsrc=duration=10.0:size=1080x1920:rate=30",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                str(output_video_path),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )

    # FreeVideo returns False (server unreachable) -> falls back to get_or_create_broll_clip
    with patch("src.video_synthesizer.render_motion_video", side_effect=_fast_presenter), \
         patch("src.freevideo_client.generate_freevideo_clip", return_value=False) as mock_fv_broll:
        ok = _render_multi_scene_reel(persona, vox, out_mp4, brief)

    mock_fv_broll.assert_called_once()
    assert ok is True
    assert out_mp4.exists() and out_mp4.stat().st_size > 10000
