"""
Unit tests for Agent-Reach Tier-A Zero-Login Research Client (`src/agent_reach_client.py`).
"""

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src import agent_reach_client as arc


def _make_proc(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=["agent-reach"], returncode=returncode, stdout=stdout, stderr=stderr)


# ------------------------------------------------------------------------------
# 1. Strict Tier-A Allowlist & Zero-YouTube Security Tests
# ------------------------------------------------------------------------------


def test_allowed_channels_strict_tier_a():
    assert arc.ALLOWED_CHANNELS == frozenset({"web", "github"})
    assert "youtube" not in arc.ALLOWED_CHANNELS
    assert "twitter" not in arc.ALLOWED_CHANNELS
    assert "instagram" not in arc.ALLOWED_CHANNELS
    assert "facebook" not in arc.ALLOWED_CHANNELS
    assert "reddit" not in arc.ALLOWED_CHANNELS
    assert "browser" not in arc.ALLOWED_CHANNELS
    assert "login" not in arc.ALLOWED_CHANNELS


@pytest.mark.parametrize(
    "bad_channel",
    ["youtube", "YOUTUBE", "twitter", "x", "instagram", "facebook", "reddit", "browser", "login", "setup", "tiktok"],
)
def test_run_reach_rejects_disallowed_channels_without_subprocess(bad_channel):
    with patch("src.agent_reach_client.subprocess.run") as mock_run:
        with pytest.raises(arc.DisallowedChannelError):
            arc.run_reach(bad_channel, "search", ["test query"])
        mock_run.assert_not_called()


@pytest.mark.parametrize(
    "channel,bad_action",
    [("web", "login"), ("web", "browser"), ("github", "login"), ("github", "delete")],
)
def test_run_reach_rejects_disallowed_actions(channel, bad_action):
    with patch("src.agent_reach_client.subprocess.run") as mock_run:
        with pytest.raises(arc.DisallowedChannelError):
            arc.run_reach(channel, bad_action, ["arg"])
        mock_run.assert_not_called()


@pytest.mark.parametrize("bad_args", [["https://example.com", "--backend", "cloak"], ["q", "--backend=browser"]])
def test_run_reach_rejects_browser_backends(bad_args):
    with patch("src.agent_reach_client.subprocess.run") as mock_run:
        with pytest.raises(arc.DisallowedChannelError):
            arc.run_reach("web", "read", bad_args)
        mock_run.assert_not_called()


@pytest.mark.parametrize(
    "yt_url",
    [
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://youtube.com/shorts/abc123",
        "https://youtu.be/dQw4w9WgXcQ",
        "https://m.youtube.com/watch?v=abc",
    ],
)
def test_read_url_rejects_youtube_urls(yt_url):
    with patch("src.agent_reach_client.subprocess.run") as mock_run:
        with pytest.raises(arc.DisallowedChannelError):
            arc.read_url(yt_url)
        mock_run.assert_not_called()


# ------------------------------------------------------------------------------
# 2. Pinned Local CLI Installation & Zero-Browser Verification
# ------------------------------------------------------------------------------


def test_local_pinned_agent_reach_available_and_no_browser_dir():
    binary = arc.resolve_binary()
    assert binary is not None, "Pinned agent-reach binary must be installed in PATH or ~/.local/bin"
    assert arc.is_available() is True
    assert not (Path.home() / ".agent-reach" / "browser").exists()


# ------------------------------------------------------------------------------
# 3. Subprocess Envelope Parsing & Graceful Error Handling (No Retry Storms)
# ------------------------------------------------------------------------------


def test_is_available_false_when_missing_or_invalid():
    with patch("src.agent_reach_client.resolve_binary", return_value=None):
        assert arc.is_available() is False

    with patch("src.agent_reach_client.resolve_binary", return_value=Path("/usr/bin/agent-reach")):
        with patch("src.agent_reach_client.subprocess.run", return_value=_make_proc(stdout="not json")):
            assert arc.is_available() is False

        with patch(
            "src.agent_reach_client.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd=["agent-reach", "version"], timeout=5),
        ):
            assert arc.is_available() is False


def test_run_reach_missing_binary_returns_envelope():
    with patch("src.agent_reach_client.resolve_binary", return_value=None):
        res = arc.run_reach("web", "search", ["blackwell gpu"])
    assert res["schema_version"] == 1
    assert res["ok"] is False
    assert res["error"]["code"] == "MISSING_BINARY"
    assert res["items"] == []


@pytest.mark.parametrize("error_code", ["RATE_LIMITED", "PLATFORM_BLOCKED", "TIMEOUT"])
def test_run_reach_handles_terminal_errors_without_retry_storm(error_code):
    envelope = json.dumps(
        {
            "schema_version": 1,
            "ok": False,
            "channel": "web",
            "action": "search",
            "backend": None,
            "items": [],
            "meta": {"elapsed_ms": 120, "attempts": []},
            "error": {"code": error_code, "message": f"Simulated {error_code}", "hint": "Back off"},
        }
    )
    with patch("src.agent_reach_client.resolve_binary", return_value=Path("/fake/agent-reach")):
        with patch("src.agent_reach_client.subprocess.run", return_value=_make_proc(stdout=envelope, returncode=1)) as mock_run:
            res = arc.run_reach("web", "search", ["nvidia rubin"], timeout=15.0)
            assert mock_run.call_count == 1  # Strictly single-shot, zero retry storms
    assert res["schema_version"] == 1
    assert res["ok"] is False
    assert res["error"]["code"] == error_code
    assert res["items"] == []


def test_run_reach_handles_subprocess_timeout_without_retry():
    with patch("src.agent_reach_client.resolve_binary", return_value=Path("/fake/agent-reach")):
        with patch(
            "src.agent_reach_client.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd=["agent-reach"], timeout=10),
        ) as mock_run:
            res = arc.run_reach("github", "search", ["llm"], timeout=10.0)
            assert mock_run.call_count == 1
    assert res["schema_version"] == 1
    assert res["ok"] is False
    assert res["error"]["code"] == "TIMEOUT"


def test_run_reach_handles_non_json_stdout():
    with patch("src.agent_reach_client.resolve_binary", return_value=Path("/fake/agent-reach")):
        with patch("src.agent_reach_client.subprocess.run", return_value=_make_proc(stdout="<html>oops</html>", returncode=1)):
            res = arc.run_reach("web", "read", ["https://example.com"])
    assert res["ok"] is False
    assert res["error"]["code"] == "INVALID_RESPONSE"


# ------------------------------------------------------------------------------
# 4. High-Level Helper Tests
# ------------------------------------------------------------------------------


def test_read_url_success_and_failure():
    ok_env = json.dumps(
        {
            "schema_version": 1,
            "ok": True,
            "channel": "web",
            "action": "read",
            "backend": "jina",
            "items": [
                {
                    "title": "Anthropic Engineering Blog",
                    "url": "https://www.anthropic.com/engineering/test",
                    "author": "Anthropic",
                    "published_at": "2026-10-01",
                    "text": "Detailed architectural overview.",
                    "raw": None,
                }
            ],
            "meta": {"elapsed_ms": 210, "attempts": []},
            "error": None,
        }
    )
    with patch("src.agent_reach_client.resolve_binary", return_value=Path("/fake/agent-reach")):
        with patch("src.agent_reach_client.subprocess.run", return_value=_make_proc(stdout=ok_env)) as mock_run:
            item = arc.read_url("https://www.anthropic.com/engineering/test", timeout=22.0)
            cmd = mock_run.call_args[0][0]
            assert cmd[:3] == ["/fake/agent-reach", "web", "read"]
            assert "https://www.anthropic.com/engineering/test" in cmd
    assert item is not None
    assert item["title"] == "Anthropic Engineering Blog"

    err_env = json.dumps({"schema_version": 1, "ok": False, "items": [], "error": {"code": "PLATFORM_BLOCKED", "message": "blocked"}})
    with patch("src.agent_reach_client.resolve_binary", return_value=Path("/fake/agent-reach")):
        with patch("src.agent_reach_client.subprocess.run", return_value=_make_proc(stdout=err_env, returncode=1)):
            assert arc.read_url("https://example.com/blocked") is None


def test_search_web_and_github_and_research_topic():
    web_env = json.dumps(
        {
            "schema_version": 1,
            "ok": True,
            "channel": "web",
            "action": "search",
            "backend": "exa",
            "items": [
                {"title": "Web Result 1", "url": "https://openai.com/news/1", "text": "Summary 1"},
                {"title": "Web Result 2", "url": "https://deepmind.google/news/2", "text": "Summary 2"},
            ],
            "meta": {"elapsed_ms": 150, "attempts": []},
            "error": None,
        }
    )
    gh_env = json.dumps(
        {
            "schema_version": 1,
            "ok": True,
            "channel": "github",
            "action": "search",
            "backend": "github-api",
            "items": [
                {"title": "org/ai-agent", "url": "https://github.com/org/ai-agent", "text": "Agent SDK"},
            ],
            "meta": {"elapsed_ms": 180, "attempts": []},
            "error": None,
        }
    )

    def _side_effect(cmd, **kwargs):
        if cmd[1] == "web":
            return _make_proc(stdout=web_env)
        return _make_proc(stdout=gh_env)

    with patch("src.agent_reach_client.resolve_binary", return_value=Path("/fake/agent-reach")):
        with patch("src.agent_reach_client.subprocess.run", side_effect=_side_effect):
            web_items = arc.search_web("autonomous agents", limit=2)
            assert len(web_items) == 2
            gh_items = arc.search_github_ai("autonomous agents", limit=2)
            assert len(gh_items) == 1
            bundle = arc.research_topic("autonomous agents", limit=2)

    assert bundle["query"] == "autonomous agents"
    assert len(bundle["web_results"]) == 2
    assert len(bundle["github_results"]) == 1
    assert bundle["total_results"] == 3
    assert bundle["available"] is True


def test_read_github_repo():
    repo_env = json.dumps(
        {
            "schema_version": 1,
            "ok": True,
            "channel": "github",
            "action": "read",
            "backend": "github-api",
            "items": [
                {
                    "title": "FlashML-org/FreeVideo",
                    "url": "https://github.com/FlashML-org/FreeVideo",
                    "author": "FlashML-org",
                    "text": "# FreeVideo README",
                    "raw": {"license": "Apache-2.0"},
                }
            ],
            "meta": {"elapsed_ms": 95, "attempts": []},
            "error": None,
        }
    )
    with patch("src.agent_reach_client.resolve_binary", return_value=Path("/fake/agent-reach")):
        with patch("src.agent_reach_client.subprocess.run", return_value=_make_proc(stdout=repo_env)) as mock_run:
            repo = arc.read_github_repo("FlashML-org/FreeVideo")
            assert mock_run.call_args[0][0][:4] == ["/fake/agent-reach", "github", "read", "FlashML-org/FreeVideo"]
    assert repo is not None
    assert repo["title"] == "FlashML-org/FreeVideo"
    assert repo["raw"]["license"] == "Apache-2.0"
