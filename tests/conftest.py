"""Shared pytest fixtures and the safety block every test runs under.

Until 2026-11-30 tests loaded config/.env (PUBLISH_MODE=auto, real tokens) and posted
to the public Telegram channel, uploaded TikTok drafts and spent Gemini quota. This
block runs BEFORE any src module is imported:
  * config/.env is never loaded and live credentials are stripped from the environment
  * PUBLISH_MODE=simulate, Telegram mirror off, a throwaway database
  * all non-loopback network access is refused, in subprocesses too
"""

import os
import re
import sys
import tempfile
from pathlib import Path

_GUARD_DIR = Path(__file__).resolve().parent / "_netguard"
_TMP = Path(tempfile.mkdtemp(prefix="era_tests_"))
_SECRET = re.compile(r"(_KEY|_TOKEN|_SECRET|_PASSWORD|_OPEN_ID)$|^TELEGRAM_|^META_|^THREADS_|^TIKTOK_|^X_|^YOUTUBE_"
                     r"|^CLOUDFLARE_|^R2_|^AYRSHARE_|^COMPOSIO_|^FREEVIDEO_|^GEMINI_API|^PEXELS|^PIXABAY|^ELEVENLABS|^POSTIZ"
                     r"|^LLM_WRITER_MODELS$|^LLM_JUDGE_MODELS$")
for _name in [n for n in os.environ if _SECRET.search(n)]:
    del os.environ[_name]
os.environ.update({
    "PYTHON_DOTENV_DISABLED": "1",  # python-dotenv >= 1.2: load_dotenv() becomes a no-op
    "PUBLISH_MODE": "simulate",
    "TELEGRAM_MIRROR": "false",
    "DATABASE_PATH": str(_TMP / "tests.db"),
    "BROADCASTER_LOG_PATH": str(_TMP / "broadcaster.log"),  # tests never write the agent's real log
    "ERA_TEST_NETGUARD": "1",
    "ERA_TEST_NETGUARD_LOG": str(_TMP / "blocked.log"),
    "PYTHONPATH": os.pathsep.join(filter(None, [str(_GUARD_DIR), os.environ.get("PYTHONPATH", "")])),
})
sys.path.insert(0, str(_GUARD_DIR))
import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location("era_netguard", _GUARD_DIR / "sitecustomize.py")
_spec.loader.exec_module(importlib.util.module_from_spec(_spec))

import dotenv  # noqa: E402
import pytest  # noqa: E402

dotenv.load_dotenv = lambda *a, **k: False  # belt and braces, before any src import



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
    monkeypatch.setenv("LLM_QUOTA_STATE_PATH", str(tmp_path / "llm_quota.json"))
    monkeypatch.setenv("LLM_USAGE_PATH", str(tmp_path / "llm_usage.json"))
    monkeypatch.setenv("SCHEDULER_PAUSE_PATH", str(tmp_path / "scheduler_pause.json"))
    monkeypatch.setenv("OPS_STATE_PATH", str(tmp_path / "ops_state.json"))
    monkeypatch.setenv("EVALUATOR_STATE_PATH", str(tmp_path / "evaluator_state.json"))
    monkeypatch.setenv("HF_BROLL_USAGE_PATH", str(tmp_path / "hf_broll_usage.json"))
    monkeypatch.setenv("EDITORIAL_OVERRIDES_PATH", str(tmp_path / "editorial_overrides.json"))
    monkeypatch.setenv("BRAIN_PLAN_PATH", str(tmp_path / "brain_plan.json"))
    monkeypatch.setenv("EDITORIAL_CONFIG_PATH", str(tmp_path / "editorial.json"))
    monkeypatch.setenv("YOUTUBE_COOLDOWN_PATH", str(tmp_path / "youtube_cooldown.json"))
    monkeypatch.setenv("LIVE_STATUS_PATH", str(tmp_path / "live_status.json"))
    monkeypatch.setenv("SCHEDULER_NETWORK_CHECK", "false")  # tests have no network; offline mode has its own tests
    monkeypatch.setenv("HOST_LEASE", "false")  # no R2 in tests; the lease has its own tests
    monkeypatch.setenv("ENABLE_AUDIENCE_QUESTIONS", "false")  # no network in tests; own tests enable it
    monkeypatch.setenv("AUDIENCE_QUESTIONS_PATH", str(tmp_path / "audience_questions.json"))
    monkeypatch.setenv("TRACE_DB_PATH", str(tmp_path / "traces.db"))
    monkeypatch.delenv("HEALTHCHECK_URL", raising=False)
    monkeypatch.delenv("DASHBOARD_TOKEN", raising=False)
    monkeypatch.delenv("AUDIENCE_UTC_OFFSET_HOURS", raising=False)
    yield


@pytest.fixture(scope="session", autouse=True)
def _throwaway_database():
    from src.webhook_server import init_db
    init_db()
    yield


def pytest_terminal_summary(terminalreporter):
    log = _TMP / "blocked.log"
    if log.exists():
        hosts = {}
        for line in log.read_text().splitlines():
            hosts.setdefault(line.split("\t")[-1], set()).add(line.split("\t")[0].split(" ")[0])
        terminalreporter.write_sep("-", "network attempts blocked during tests")
        for h, t in sorted(hosts.items()):
            terminalreporter.write_line(f"{h}: {', '.join(sorted(t))[:300]}")


@pytest.fixture(autouse=True)
def _restore_environment():
    """Some code under test writes os.environ directly (e.g. token refresh); undo it after each test."""
    before = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(before)
