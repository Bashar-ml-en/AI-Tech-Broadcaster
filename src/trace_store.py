"""
Trace store: every LLM call and every quality-gate check, kept in SQLite for 30 days.

This is what the evaluator, the lessons engine and the weak-point finder read. Rows are
linked by the cycle's run id (src/runlog.py), so one post's curator, scriptwriter, judges
and gate checks can be read back together.

Writing a trace must never break the agent: every function swallows its own errors.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger("trace_store")

ROOT = Path(__file__).resolve().parent.parent
KEEP_DAYS = 30
_LOCK = threading.Lock()
_ready: set = set()

SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    run_id TEXT,
    purpose TEXT,
    model TEXT,
    attempt INTEGER,
    status TEXT,            -- ok | http_<code> | quota | not_found | transport | bad_output
    latency_ms INTEGER,
    prompt_hash TEXT,
    response TEXT,          -- first 2,000 characters
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_llm_calls_at ON llm_calls(at);
CREATE INDEX IF NOT EXISTS idx_llm_calls_run ON llm_calls(run_id);
CREATE TABLE IF NOT EXISTS gate_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    run_id TEXT,
    post_id INTEGER,
    format TEXT,
    check_name TEXT,
    passed INTEGER,
    score REAL,
    detail TEXT,
    commit_sha TEXT
);
CREATE INDEX IF NOT EXISTS idx_gate_checks_at ON gate_checks(at);
CREATE INDEX IF NOT EXISTS idx_gate_checks_name ON gate_checks(check_name);
"""


def db_path() -> str:
    return os.getenv("TRACE_DB_PATH") or os.getenv("DATABASE_PATH") or str(ROOT / "storage" / "published_history.db")


def _connect() -> sqlite3.Connection:
    path = db_path()
    conn = sqlite3.connect(path, timeout=5.0)
    if path not in _ready:
        conn.executescript(SCHEMA)
        _ready.add(path)
    return conn


def _run_id() -> Optional[str]:
    try:
        from src import runlog
        return runlog.current_run_id()
    except Exception:  # noqa: BLE001
        return None


_SHA: Optional[str] = None


def commit_sha() -> str:
    """Short git commit of the running code (so block rates can be split by deploy)."""
    global _SHA
    if _SHA is None:
        try:
            head = (ROOT / ".git" / "HEAD").read_text().strip()
            if head.startswith("ref: "):
                head = (ROOT / ".git" / head[5:]).read_text().strip()
            _SHA = head[:7]
        except OSError:
            _SHA = "unknown"
    return _SHA


def record_llm_call(*, purpose: str, model: str, attempt: int, status: str, latency_ms: int,
                    prompt: str = "", response: str = "", error: str = "") -> None:
    try:
        with _LOCK, _connect() as conn:
            conn.execute(
                "INSERT INTO llm_calls (at, run_id, purpose, model, attempt, status, latency_ms, prompt_hash, response, error)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (time.time(), _run_id(), purpose, model, attempt, status, int(latency_ms),
                 hashlib.sha1(prompt.encode("utf-8", "ignore")).hexdigest()[:12] if prompt else None,
                 (response or "")[:2000] or None, (error or "")[:300] or None))
    except Exception as exc:  # noqa: BLE001 - tracing must never break a call
        logger.debug("[Trace] llm call not recorded: %s", exc)


def _score(check: Dict[str, Any]) -> Optional[float]:
    import re
    m = re.search(r"Score:\s*([0-9.]+)", str(check.get("detail") or ""))
    return float(m.group(1)) if m else None


def record_gate(post_id: Optional[int], fmt: str, checks: Iterable[Dict[str, Any]]) -> None:
    try:
        now, rid, sha = time.time(), _run_id(), commit_sha()
        rows = [(now, rid, post_id, fmt, str(c.get("name")), 1 if c.get("passed") else 0, _score(c),
                 str(c.get("detail") or "")[:600], sha) for c in checks]
        with _LOCK, _connect() as conn:
            conn.executemany(
                "INSERT INTO gate_checks (at, run_id, post_id, format, check_name, passed, score, detail, commit_sha)"
                " VALUES (?,?,?,?,?,?,?,?,?)", rows)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[Trace] gate checks not recorded: %s", exc)


def prune(now: Optional[float] = None, keep_days: int = KEEP_DAYS) -> int:
    cutoff = (now or time.time()) - keep_days * 86400
    try:
        with _LOCK, _connect() as conn:
            n = conn.execute("DELETE FROM llm_calls WHERE at < ?", (cutoff,)).rowcount
            n += conn.execute("DELETE FROM gate_checks WHERE at < ?", (cutoff,)).rowcount
        return n
    except Exception as exc:  # noqa: BLE001
        logger.debug("[Trace] prune failed: %s", exc)
        return 0


def check_stats(since: float, now: Optional[float] = None) -> List[Dict[str, Any]]:
    """Per gate check: runs, failures, fail rate and the latest failure detail since `since`."""
    try:
        with _connect() as conn:
            rows = conn.execute(
                "SELECT check_name, COUNT(*), SUM(1 - passed) FROM gate_checks WHERE at >= ? GROUP BY check_name",
                (since,)).fetchall()
            out = []
            for name, total, failed in rows:
                last = conn.execute(
                    "SELECT detail FROM gate_checks WHERE check_name = ? AND passed = 0 AND at >= ?"
                    " ORDER BY at DESC LIMIT 1", (name, since)).fetchone()
                out.append({"check": name, "runs": total, "failed": failed or 0,
                            "fail_rate": round((failed or 0) / total, 3) if total else 0.0,
                            "last_failure": (last[0][:200] if last else None)})
        return sorted(out, key=lambda r: (-r["fail_rate"], -r["runs"]))
    except Exception as exc:  # noqa: BLE001
        logger.debug("[Trace] check stats failed: %s", exc)
        return []


def llm_stats(since: float) -> List[Dict[str, Any]]:
    """Per purpose: calls, errors and median-ish latency since `since`."""
    try:
        with _connect() as conn:
            rows = conn.execute(
                "SELECT purpose, COUNT(*), SUM(status != 'ok'), AVG(latency_ms) FROM llm_calls WHERE at >= ?"
                " GROUP BY purpose ORDER BY COUNT(*) DESC", (since,)).fetchall()
        return [{"purpose": p, "calls": n, "errors": e or 0, "avg_ms": int(a or 0)} for p, n, e, a in rows]
    except Exception as exc:  # noqa: BLE001
        logger.debug("[Trace] llm stats failed: %s", exc)
        return []
