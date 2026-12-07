"""
Host lease: only ONE machine runs Reach at a time, across machines.

The per-machine file lock (scheduler.acquire_instance_lock) cannot see another computer. When the
engine moves to a server, a Mac that is opened again (launchd restarts it at login) would otherwise
plan and publish too -- the same failure as the old Vercel scheduler that caused duplicate posts.

The lease is a tiny JSON object in R2 (`ops/scheduler_lease.json`: host, pid, heartbeat).
- The holder renews it every RENEW_S seconds while it runs.
- Another host that sees a fresh lease (heartbeat < TTL_S old) stays in STANDBY: no planning,
  publishing, Telegram polling or dashboard updates. It logs why, once.
- If the holder dies, its lease goes stale after TTL_S and the next host takes over.
- If R2 cannot be read, the last decision stands (a fresh start waits in standby).

REACH_HOST_ID names this machine (default: hostname). HOST_LEASE=false turns the lease off.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

logger = logging.getLogger("host_lease")

LEASE_KEY = "ops/scheduler_lease.json"
TTL_S = 600
RENEW_S = 60

_lock = threading.Lock()
_state: Dict[str, Any] = {"holding": None, "checked_at": 0.0, "holder": None, "logged": None}


def host_id() -> str:
    return (os.getenv("REACH_HOST_ID") or socket.gethostname() or "unknown").strip()


def enabled() -> bool:
    if os.getenv("HOST_LEASE", "true").strip().lower() in ("0", "false", "no", "off"):
        return False
    from src import r2_storage
    return r2_storage.is_r2_configured()


class R2LeaseStore:
    """Reads and writes the lease object in the R2 bucket."""

    def _client(self):
        from src import r2_storage
        return r2_storage.get_s3_client(), r2_storage.BUCKET_NAME

    def read(self) -> Optional[Dict[str, Any]]:
        s3, bucket = self._client()
        try:
            body = s3.get_object(Bucket=bucket, Key=LEASE_KEY)["Body"].read()
        except Exception as exc:  # noqa: BLE001
            if "NoSuchKey" in type(exc).__name__ or "NoSuchKey" in str(exc) or "404" in str(exc):
                return None
            raise
        return json.loads(body or b"null")

    def write(self, lease: Dict[str, Any]) -> None:
        s3, bucket = self._client()
        s3.put_object(Bucket=bucket, Key=LEASE_KEY, Body=json.dumps(lease).encode(),
                      ContentType="application/json", CacheControl="no-cache, max-age=0")


def check(now: Optional[float] = None, store: Any = None, force: bool = False) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """(may_run, current_holder). Called on every scheduler tick; talks to R2 at most every RENEW_S."""
    now = now if now is not None else time.time()
    if store is None and not enabled():
        return True, None
    me = host_id()
    with _lock:
        if not force and _state["holding"] is not None and now - _state["checked_at"] < RENEW_S:
            return _state["holding"], _state["holder"]
        store = store or R2LeaseStore()
        try:
            lease = store.read()
            fresh = bool(lease) and now - float(lease.get("heartbeat") or 0) < TTL_S
            if fresh and lease.get("host") != me:
                holding, holder = False, lease
            else:
                holder = {"host": me, "pid": os.getpid(), "heartbeat": now,
                          "since": (lease or {}).get("since") if (lease or {}).get("host") == me else now}
                store.write(holder)
                holding = True
        except Exception as exc:  # noqa: BLE001 - keep the last decision on a network/R2 error
            logger.warning("[HostLease] lease check failed (%s); keeping last decision.", type(exc).__name__)
            return bool(_state["holding"]), _state["holder"]
        _state.update(holding=holding, checked_at=now, holder=holder)
        key = f"{holding}|{holder.get('host')}"
        if _state["logged"] != key:
            _state["logged"] = key
            if holding:
                logger.info("[HostLease] %s holds the lease; this machine runs Reach.", me)
            else:
                logger.warning("[HostLease] STANDBY: lease held by %s (pid %s). This machine (%s) will not "
                               "plan, publish or poll Telegram.", holder.get("host"), holder.get("pid"), me)
        return holding, holder


def holding() -> bool:
    """Cached decision for other threads (Telegram polling). True when the lease is off."""
    if not enabled():
        return True
    return bool(_state["holding"])


def release(store: Any = None) -> None:
    """On clean shutdown: give the lease up so another host can take over at once."""
    if store is None and not enabled():
        return
    try:
        store = store or R2LeaseStore()
        lease = store.read()
        if lease and lease.get("host") == host_id():
            lease["heartbeat"] = 0
            store.write(lease)
    except Exception:  # noqa: BLE001
        pass
    _state.update(holding=None, checked_at=0.0)


def _reset_for_tests() -> None:
    _state.update(holding=None, checked_at=0.0, holder=None, logged=None)
