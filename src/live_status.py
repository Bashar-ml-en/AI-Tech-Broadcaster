"""
Live agent status for the Vercel dashboard.

Every scheduler tick builds a small, non-secret snapshot (heartbeat, pause, today's posts and
blocks, model quota, growth pace, latest evaluation, last live post). It is written locally to
storage/live_status.json, uploaded to R2 as state/status.json every couple of minutes, and an
optional dead-man's-switch URL (HEALTHCHECK_URL, e.g. healthchecks.io) is pinged so you hear
about it when the Mac sleeps or the agent dies.

Nothing here may raise into the scheduler: every part degrades to an "error" field.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger("live_status")

ROOT = Path(__file__).resolve().parent.parent
R2_KEY = "state/status.json"
STALE_AFTER_S = 15 * 60

_last_upload = 0.0
_last_ping = 0.0


def _local_path() -> Path:
    return Path(os.getenv("LIVE_STATUS_PATH", str(ROOT / "storage" / "live_status.json")))


def _db_path() -> str:
    return os.getenv("DATABASE_PATH", str(ROOT / "storage" / "published_history.db"))


def _safe(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - status must never break the agent
        return {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}


def _quota(now: float) -> Dict[str, Any]:
    from src import llm_client
    blocked = llm_client.blocked_models(now)
    pools = {"writer": llm_client.models_for("script"), "judge": llm_client.models_for("reality_judge")}
    return {
        "calls_today": llm_client.calls_today(now),
        "call_limit": llm_client.daily_call_limit(),
        "pools": {role: [{"model": m, "blocked_until": (blocked.get(m) or {}).get("until"),
                          "reason": (blocked.get(m) or {}).get("reason")} for m in models]
                  for role, models in pools.items()},
        "writer_exhausted": bool(llm_client.quota_blocked_until(now)),
        "judge_exhausted": bool(llm_client.quota_blocked_until(now, purpose="reality_judge")),
    }


def _last_live_post() -> Optional[Dict[str, Any]]:
    path = _db_path()
    if not Path(path).exists():
        return None
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT id, headline, format_type, published_at, created_at, publish_results_json FROM posts "
            "WHERE publish_status IN ('published', 'partial') ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        return None
    link = None
    try:
        for r in json.loads(row["publish_results_json"] or "[]") or []:
            if isinstance(r, dict) and r.get("status") == "published":
                link = r.get("permalink") or r.get("url") or r.get("post_url")
                if link:
                    break
    except (ValueError, TypeError):
        pass
    return {"id": row["id"], "headline": row["headline"], "format": row["format_type"],
            "at": row["published_at"] or row["created_at"], "link": link}


def _latest_evaluation() -> Optional[Dict[str, Any]]:
    from src import kpi
    files = sorted(Path(kpi.reports_dir()).glob("evaluation-*.json"))
    if not files:
        return None
    card = json.loads(files[-1].read_text())
    perf, health = card.get("performance") or {}, card.get("health") or {}
    return {"day": files[-1].stem.replace("evaluation-", ""),
            "performance": perf.get("grade"), "health": health.get("grade"),
            "stages": {k: v.get("grade") for k, v in (health.get("stages") or {}).items()},
            "findings": [f.get("text") for f in (perf.get("findings") or [])][:5]}


def _weak_points() -> Dict[str, Any]:
    from src.evaluators import weak_points
    r = weak_points.evaluate()
    return {"weakest": r["weakest"], "checks": r["checks"], "regressions": r["regressions"],
            "llm": r["llm"], "funnel": r["funnel"]}


def _next_due(state_data: Dict[str, Any], now: float) -> Dict[str, Any]:
    from src import scheduler
    iv = scheduler.intervals()
    out = {}
    for job in ("reel", "post", "story", "radar", "insights"):
        last = (state_data.get("last_run") or {}).get(job)
        out[job] = None if last is None else max(0, int(last + iv.get(job, 0) - now))
    return out


def build(state_data: Optional[Dict[str, Any]] = None, now: Optional[float] = None,
          include_slow: bool = True) -> Dict[str, Any]:
    """The status snapshot. `include_slow` adds growth pace and DB lookups (done on upload only)."""
    now = now or time.time()
    state_data = state_data or {}
    from src import ops
    from src.publish_types import effective_publish_mode

    day = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")
    recent = _safe(ops.recent_cycles) or []
    recent = recent if isinstance(recent, list) else []
    today = [c for c in recent if datetime.fromtimestamp(c.get("at", 0), tz=timezone.utc).strftime("%Y-%m-%d") == day]
    pause = _safe(ops.paused)
    caps = _safe(lambda: __import__("src.scheduler", fromlist=["daily_caps"]).daily_caps())
    status: Dict[str, Any] = {
        "heartbeat": now,
        "heartbeat_iso": datetime.fromtimestamp(now, tz=timezone.utc).isoformat(timespec="seconds"),
        "pid": os.getpid(),
        "publish_mode": _safe(effective_publish_mode),
        "platforms": [p.strip() for p in os.getenv("ENABLED_PLATFORMS", "").split(",") if p.strip()],
        "paused": bool(pause) and not (isinstance(pause, dict) and pause.get("error")),
        "pause_reason": (pause or {}).get("reason") if isinstance(pause, dict) else None,
        "published_today": (state_data.get("daily") or {}).get(day, {}),
        "caps": caps,
        "today": {"published": sum(1 for c in today if c.get("outcome") == "published"),
                  "blocked": sum(1 for c in today if c.get("outcome") == "blocked"),
                  "failed": sum(1 for c in today if c.get("outcome") == "failed")},
        "recent_cycles": recent[-10:][::-1],
        "quota": _safe(lambda: _quota(now)),
        "next_due_s": _safe(lambda: _next_due(state_data, now)),
        "format_status": {k: {"status": v.get("status"), "reason": v.get("reason"), "at": v.get("at")}
                          for k, v in ((state_data or {}).get("format_status") or {}).items()},
    }
    if include_slow:
        from src import growth
        status["pace"] = _safe(growth.pace)
        status["evaluation"] = _safe(_latest_evaluation)
        status["last_live_post"] = _safe(_last_live_post)
        status["weak_points"] = _safe(_weak_points)
        status["golden"] = _safe(lambda: json.loads((ROOT / "storage" / "golden_status.json").read_text()))
    return status


def _r2_public_ok() -> bool:
    from src import r2_storage
    return r2_storage.is_r2_configured() and "vercel.app" not in r2_storage.PUBLIC_URL


def upload(status: Dict[str, Any]) -> bool:
    if not _r2_public_ok():
        return False
    from src import r2_storage
    r2_storage.get_s3_client().put_object(
        Bucket=r2_storage.BUCKET_NAME, Key=R2_KEY, Body=json.dumps(status, default=str).encode(),
        ContentType="application/json", CacheControl="no-cache, max-age=0")
    return True


def ping_healthcheck(status: Dict[str, Any], client: Any = None) -> bool:
    """Dead-man's switch: healthchecks.io (or similar) alerts you when pings stop."""
    url = os.getenv("HEALTHCHECK_URL", "").strip()
    if not url.startswith("https://"):
        return False
    import httpx
    if status.get("paused"):
        url = url.rstrip("/") + "/log"  # alive but paused: log it without marking the check down
    (client or httpx).post(url, content=f"mode={status.get('publish_mode')} paused={status.get('paused')}",
                           timeout=10.0)
    return True


def publish(state_data: Optional[Dict[str, Any]] = None, now: Optional[float] = None) -> Dict[str, Any]:
    """Called on every tick: write locally, upload and ping when due. Never raises."""
    global _last_upload, _last_ping
    now = now or time.time()
    out: Dict[str, Any] = {}
    if os.getenv("CLOUD_SYNC_DISABLED", "").strip().lower() in ("1", "true", "yes", "on"):
        return {"note": "disabled (dry run)"}
    upload_due = now - _last_upload >= int(os.getenv("LIVE_STATUS_UPLOAD_SECONDS", "120"))
    try:
        status = build(state_data, now, include_slow=upload_due)
        path = _local_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(status, indent=1, default=str))
        tmp.replace(path)
        out["written"] = True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[LiveStatus] build/write failed: %s", exc)
        return {"error": str(exc)[:200]}
    if upload_due:
        _last_upload = now
        try:
            out["uploaded"] = upload(status)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[LiveStatus] upload failed: %s", exc)
    if now - _last_ping >= int(os.getenv("HEALTHCHECK_PING_SECONDS", "300")):
        _last_ping = now
        try:
            out["pinged"] = ping_healthcheck(status)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[LiveStatus] healthcheck ping failed: %s", exc)
    return out


def read_remote(fetch: Optional[Callable[[str], Any]] = None, now: Optional[float] = None) -> Dict[str, Any]:
    """For the web app: the latest status from R2 (or the local file when running on the Mac)."""
    now = now or time.time()
    status: Optional[Dict[str, Any]] = None
    source = None
    if not os.getenv("VERCEL") and _local_path().exists():
        status, source = json.loads(_local_path().read_text()), "local"
    else:
        public = os.getenv("CLOUDFLARE_R2_PUBLIC_URL", "").rstrip("/")
        if public and "vercel.app" not in public:
            import httpx
            resp = (fetch or (lambda u: httpx.get(u, timeout=8.0, headers={"Cache-Control": "no-cache"})))(
                f"{public}/{R2_KEY}?t={int(now // 30)}")
            if resp.status_code == 200:
                status, source = resp.json(), "r2"
    if not status:
        return {"available": False, "stale": True,
                "reason": "no status yet: the agent has not uploaded one, or CLOUDFLARE_R2_PUBLIC_URL is not the bucket"}
    age = now - float(status.get("heartbeat") or 0)
    return {**status, "available": True, "source": source, "age_s": int(age), "stale": age > STALE_AFTER_S}
