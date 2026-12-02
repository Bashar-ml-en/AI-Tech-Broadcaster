"""The readiness validator must judge config correctly and never print secret values."""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("validate_readiness", ROOT / "scripts" / "validate_readiness.py")
vr = importlib.util.module_from_spec(spec)
sys.modules["validate_readiness"] = vr  # dataclasses need the module registered
spec.loader.exec_module(vr)


def _by_name(checks):
    return {c.name: c for c in checks}


def test_read_env_last_duplicate_wins_and_is_reported(tmp_path):
    p = tmp_path / ".env"
    p.write_text('A=1\nB="x y"\nA=2  # note\n')
    env = vr.read_env(p)
    assert env["A"] == "2" and env["B"] == "x y" and env["__DUPLICATES__"] == "A"


@pytest.mark.parametrize("mode,status", [("", "PASS"), ("simulate", "PASS"), ("auto", "WARN"),
                                         ("live", "WARN"), ("simluate", "FAIL")])
def test_publish_mode_judgement(mode, status):
    c = _by_name(vr.safety_checks({"PUBLISH_MODE": mode}, ROOT))["Publish mode"]
    assert c.status == status


def test_admin_ids_must_be_private_user_ids():
    assert _by_name(vr.safety_checks({"TELEGRAM_ADMIN_IDS": "-1001234"}, ROOT))["Telegram admin"].status == "FAIL"
    assert _by_name(vr.safety_checks({"TELEGRAM_ADMIN_IDS": "12345"}, ROOT))["Telegram admin"].status == "PASS"


def test_linkedin_is_flagged():
    c = _by_name(vr.safety_checks({"ENABLED_PLATFORMS": "tiktok,linkedin"}, ROOT))["LinkedIn excluded"]
    assert c.status == "FAIL"


def test_r2_public_url_must_be_the_bucket_not_the_site():
    env = {k: "k" * 32 for k in ("CLOUDFLARE_R2_ACCOUNT_ID", "CLOUDFLARE_R2_ACCESS_KEY_ID",
                                 "CLOUDFLARE_R2_SECRET_ACCESS_KEY")}
    env["CLOUDFLARE_R2_PUBLIC_URL"] = "https://ai-tech-broadcaster.vercel.app"
    assert _by_name(vr.engine_checks(env, ROOT))["Media hosting (R2)"].status == "FAIL"
    env["CLOUDFLARE_R2_PUBLIC_URL"] = "https://pub-abc.r2.dev"
    assert _by_name(vr.engine_checks(env, ROOT))["Media hosting (R2)"].status == "INFO"


def test_online_site_checks_use_injected_fetch():
    seen = []

    def fake(method, url):
        seen.append((method, url))
        return {"/": 200, "/api/logs": 503}[url.replace(vr.LIVE_SITE, "")]
    checks = _by_name(vr.delivery_checks({}, True, ROOT, False, fetch=fake))
    assert checks["Site loads"].status == "PASS" and checks["Admin API locked"].status == "PASS"
    assert all(m == "GET" for m, _ in seen)  # read-only


def test_report_never_contains_secret_values(tmp_path, capsys, monkeypatch):
    secret = "S3cr3t-value-that-must-not-leak-1234567890"
    env = {k: secret for k in ("GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_WEBHOOK_SECRET",
                               "CLOUDFLARE_R2_SECRET_ACCESS_KEY", "TIKTOK_ACCESS_TOKEN")}
    checks = vr.run(online=False, env=env)
    assert secret not in repr(checks)
    assert set(vr.score(checks)) <= set(vr.AREAS)
