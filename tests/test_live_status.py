import json
import time

from fastapi.testclient import TestClient

from src import live_status, ops


def test_build_has_core_fields(monkeypatch):
    ops.record_cycle("reel", {"status": "success", "post_id": 1, "dispatch_result": {"overall": "blocked", "reason": "r"}},
                     sender=lambda t: {"sent": True})
    st = live_status.build({"daily": {}, "last_run": {"reel": time.time() - 60}}, include_slow=False)
    assert st["heartbeat"] and st["pid"]
    assert st["today"]["blocked"] == 1
    assert st["recent_cycles"][0]["outcome"] == "blocked"
    assert "pools" in st["quota"] and st["quota"]["pools"]["judge"]
    assert isinstance(st["next_due_s"]["reel"], int)
    assert "pace" not in st


def test_build_never_raises(monkeypatch):
    from src import growth
    monkeypatch.setattr(growth, "pace", lambda: 1 / 0)
    st = live_status.build({}, include_slow=True)
    assert "error" in st["pace"]


def test_publish_writes_local_file_and_skips_upload_without_r2(tmp_path, monkeypatch):
    monkeypatch.setattr(live_status, "_last_upload", 0.0)
    out = live_status.publish({}, time.time())
    assert out["written"] and not out.get("uploaded")
    data = json.loads(live_status._local_path().read_text())
    assert data["heartbeat"]


def test_publish_disabled_in_dry_run(monkeypatch):
    monkeypatch.setenv("CLOUD_SYNC_DISABLED", "1")
    assert live_status.publish({}) == {"note": "disabled (dry run)"}


def test_healthcheck_ping_uses_log_when_paused(monkeypatch):
    calls = []

    class C:
        def post(self, url, content, timeout):
            calls.append(url)
    monkeypatch.setenv("HEALTHCHECK_URL", "https://hc-ping.com/abc")
    assert live_status.ping_healthcheck({"paused": True}, client=C())
    assert live_status.ping_healthcheck({"paused": False}, client=C())
    assert calls == ["https://hc-ping.com/abc/log", "https://hc-ping.com/abc"]
    monkeypatch.setenv("HEALTHCHECK_URL", "http://insecure")
    assert not live_status.ping_healthcheck({}, client=C())


def test_read_remote_marks_stale(monkeypatch):
    now = time.time()
    live_status._local_path().write_text(json.dumps({"heartbeat": now - 3600}))
    out = live_status.read_remote(now=now)
    assert out["available"] and out["stale"] and out["source"] == "local"
    live_status._local_path().write_text(json.dumps({"heartbeat": now - 30}))
    assert not live_status.read_remote(now=now)["stale"]


def test_read_remote_from_r2_on_vercel(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("CLOUDFLARE_R2_PUBLIC_URL", "https://media.example.com")
    seen = []

    class R:
        status_code = 200

        def json(self):
            return {"heartbeat": time.time()}

    out = live_status.read_remote(fetch=lambda u: seen.append(u) or R())
    assert out["source"] == "r2" and seen[0].startswith("https://media.example.com/state/status.json")
    monkeypatch.setenv("CLOUDFLARE_R2_PUBLIC_URL", "https://ai-tech-broadcaster.vercel.app")
    assert live_status.read_remote(fetch=lambda u: R())["available"] is False


def _client():
    from src import webhook_server
    webhook_server._LIVE_CACHE.clear()
    return TestClient(webhook_server.app, base_url="https://testserver")


def test_dashboard_token_gate(monkeypatch):
    monkeypatch.setenv("DASHBOARD_TOKEN", "dash-secret-123")
    c = _client()
    assert c.get("/api/live").status_code == 401
    assert c.get("/api/posts").status_code == 401
    assert c.get("/").status_code == 401
    assert c.get("/privacy").status_code == 200
    assert c.get("/api/health").status_code == 200
    r = c.get("/api/live?token=dash-secret-123")
    assert r.status_code == 200 and "eoa_dash" in r.headers.get("set-cookie", "")
    assert c.get("/api/posts").status_code == 200  # cookie now set


def test_no_token_configured_keeps_routes_open():
    assert _client().get("/api/live").status_code == 200


def test_brand_host_serves_public_home(monkeypatch):
    monkeypatch.setenv("PUBLIC_SITE_URL", "https://eraofai.example")
    monkeypatch.setenv("DASHBOARD_TOKEN", "dash-secret-123")
    c = _client()
    r = c.get("/", headers={"host": "eraofai.example"})
    assert r.status_code == 200 and "Private dashboard" not in r.text and "<h1>" in r.text
    assert c.get("/", headers={"host": "dashboard.eraofai.example"}).status_code == 401
