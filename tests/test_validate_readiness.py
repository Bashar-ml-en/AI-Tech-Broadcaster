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


def test_r2_probe_reports_each_stage(monkeypatch):
    from src import r2_storage as r2
    monkeypatch.setattr(r2, "is_r2_configured", lambda: True)
    monkeypatch.setattr(r2, "PUBLIC_URL", "https://pub-x.r2.dev")
    monkeypatch.setattr(r2, "SECRET_ACCESS_KEY", "supersecretvalue123")
    calls = []

    class S3:
        def put_object(self, **kw):
            calls.append(("put", kw["Key"], kw["ContentType"]))

        def delete_object(self, **kw):
            calls.append(("delete", kw["Key"]))

    ok = r2.probe_r2(client=S3(), verify=lambda url: url.startswith("https://pub-x.r2.dev/_probe/"))
    assert ok["uploaded"] and ok["public_ok"] and ok["cleaned_up"] and "error" not in ok
    assert [c[0] for c in calls] == ["put", "delete"] and calls[0][2] == "image/jpeg"

    bad = r2.probe_r2(client=S3(), verify=lambda url: False)
    assert bad["uploaded"] and not bad["public_ok"] and bad["cleaned_up"] and "public access" in bad["error"]

    class Broken(S3):
        def put_object(self, **kw):
            raise RuntimeError("denied for supersecretvalue123")
    err = r2.probe_r2(client=Broken())
    assert not err["uploaded"] and "supersecretvalue123" not in err["error"]


def test_r2_probe_refuses_website_url(monkeypatch):
    from src import r2_storage as r2
    monkeypatch.setattr(r2, "is_r2_configured", lambda: True)
    monkeypatch.setattr(r2, "PUBLIC_URL", "https://ai-tech-broadcaster.vercel.app")
    assert "website" in r2.probe_r2(client=object())["error"]


def test_gate_blocks_on_missing_channel_and_dry_runs(tmp_path):
    names = {c.name for c in vr.gate(vr.prep_checks({}, False, tmp_path))}
    assert "Telegram channel" in names and "Dry run: reel" in names and "Brand kit" in names
    kept = {c.name: c for c in vr.prep_checks({"TELEGRAM_CHANNEL_ID": "@Eraof_Ai"}, False, tmp_path)}
    assert kept["Telegram channel"].status == "INFO"  # the existing channel is the brand channel


def test_live_pages_checked_with_get_only():
    seen = []
    # Empty channel id skips the Telegram calls; only the page fetches run.
    pages = [c for c in vr.prep_checks({"TELEGRAM_CHANNEL_ID": ""}, True, ROOT,
                                       fetch=lambda m, u: seen.append(m) or 200)
             if c.name.startswith("Live page")]
    assert len(pages) == 4 and all(c.status == "PASS" for c in pages) and set(seen) == {"GET"}


def test_kill_switch_check_passes_on_this_code():
    assert {c.name: c for c in vr.safety_checks({}, ROOT)}["Kill switch"].status == "PASS"


def test_instagram_counts_as_connected_through_composio(monkeypatch):
    env = {"COMPOSIO_API_KEY": "k", "COMPOSIO_USER_ID": "u", "ENABLED_PLATFORMS": "instagram"}
    checks = {c.name: c for c in vr.account_checks(env, False, ROOT)}
    assert checks["Instagram"].status == "INFO" and "Composio" in checks["Instagram"].detail
    from src import publisher_composio
    monkeypatch.setattr(publisher_composio, "fetch_account_snapshot", lambda: {"username": "eraof_ai20", "followers": 6})
    monkeypatch.setattr(vr, "KNOWN_PLATFORMS", {"instagram"})
    from src import platform_connect
    monkeypatch.setattr(platform_connect, "check_all", lambda **kw: {})
    online = {c.name: c for c in vr.account_checks(env, True, ROOT)}
    assert online["Instagram"].status == "PASS" and "eraof_ai20" in online["Instagram"].detail
