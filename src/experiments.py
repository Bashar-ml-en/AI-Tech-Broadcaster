"""
Experiment framework: which hook / style / format / hour / source category works?

Every published post records the *arm* it used on each experiment dimension
(`record_post_variants`). Once real metrics arrive, `post_outcome` turns them
into a 0..1 score, and `choose_arm` runs Thompson sampling over those outcomes so
the content pipeline gradually prefers what works while still exploring.

Outcome metric (`post_outcome`):
  For each platform the post went live on, take the LATEST real `post_metrics`
  snapshot and compute
      engagement_rate = (likes + 2*comments + 3*shares + 2*saves) / max(views, 1)
  Both engagement_rate and views are turned into percentiles against the latest
  real snapshot of every post on the same platform+format whose reference time
  (published_at, else created_at, else first snapshot) is in the last 30 days
  (the post itself is always part of its cohort; ties count half). The platform
  score is the mean of the two percentiles; the post score is the mean across
  platforms. None if the post has no real metrics or is younger than 24h.

Bandit (`choose_arm`):
  Beta(1,1) prior per arm, nudged by the active weekly policy (pseudo-counts,
  EXPERIMENT_PRIOR_STRENGTH, default 2). Each post with an outcome adds
  success = outcome >= 0.5, weighted by 0.5 ** (age_days / 30). With probability
  EXPERIMENT_EXPLORATION (default 0.15) the arm is chosen uniformly at random.
  With no data and no policy: uniform (or `default` when the caller passes one).

Weekly policy (`update_policy` / `policy`):
  JSON at EXPERIMENT_POLICY_PATH (default storage/experiment_policy.json) with,
  per dimension, posterior-mean weights for arms with n >= EXPERIMENT_MIN_SAMPLES
  (default 5) and the preferred arms; dimensions without such arms report
  status "insufficient data". Expires after EXPERIMENT_POLICY_TTL_DAYS (default 14).

Storage paths: `db_path` argument > EXPERIMENT_DB_PATH > DATABASE_PATH >
storage/published_history.db. Nothing here ever raises into the caller.
"""

from __future__ import annotations

import json
import logging
import os
import random
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger("experiments")

ROOT_DIR = Path(__file__).resolve().parent.parent

DIMENSIONS: Tuple[str, ...] = ("hook_pattern", "style", "format", "hour_bucket", "source_category", "video_engine",
                               "broll_source")
HOUR_BUCKETS: Tuple[str, ...] = ("00-05", "06-11", "12-17", "18-23")
OUTCOME_WINDOW_DAYS = 30
DECAY_HALF_LIFE_DAYS = 30.0
MIN_POST_AGE_HOURS = 24
SUCCESS_THRESHOLD = 0.5


# --------------------------------------------------------------------------- config

def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def exploration_rate() -> float:
    return max(0.0, min(1.0, _env_float("EXPERIMENT_EXPLORATION", 0.15)))


def min_samples() -> int:
    return max(1, int(_env_float("EXPERIMENT_MIN_SAMPLES", 5)))


def policy_ttl_days() -> float:
    return max(0.0, _env_float("EXPERIMENT_POLICY_TTL_DAYS", 14))


def prior_strength() -> float:
    return max(0.0, _env_float("EXPERIMENT_PRIOR_STRENGTH", 2.0))


def resolve_db_path(db_path: Optional[Any] = None) -> Path:
    if db_path is not None:
        return Path(db_path)
    raw = (os.getenv("EXPERIMENT_DB_PATH") or os.getenv("DATABASE_PATH") or "storage/published_history.db").strip()
    p = Path(raw or "storage/published_history.db")
    return p if p.is_absolute() else ROOT_DIR / p


def resolve_policy_path(policy_path: Optional[Any] = None) -> Path:
    if policy_path is not None:
        return Path(policy_path)
    raw = (os.getenv("EXPERIMENT_POLICY_PATH") or "storage/experiment_policy.json").strip()
    p = Path(raw)
    return p if p.is_absolute() else ROOT_DIR / p


# --------------------------------------------------------------------------- helpers

def _now(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    return now if now.tzinfo else now.replace(tzinfo=timezone.utc)


def parse_ts(raw: Any) -> Optional[datetime]:
    """Parse SQLite/ISO timestamps (naive values are treated as UTC)."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        return _now(raw)
    if isinstance(raw, (int, float)):
        try:
            return datetime.fromtimestamp(float(raw), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(raw).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        try:
            dt = datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    return _now(dt)


def hour_bucket(dt: Optional[datetime] = None) -> str:
    return HOUR_BUCKETS[_now(dt).hour // 6]


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _columns(conn: sqlite3.Connection, table: str) -> set:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _connect_readonly(db_path: Optional[Any]) -> Optional[sqlite3.Connection]:
    path = resolve_db_path(db_path)
    if not path.exists():
        return None
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def engagement_score(row: Dict[str, Any]) -> float:
    """Weighted engagement rate used by the outcome metric."""
    def g(k: str) -> float:
        try:
            return float(row.get(k) or 0)
        except (TypeError, ValueError):
            return 0.0
    num = g("likes") + 2 * g("comments") + 3 * g("shares") + 2 * g("saves")
    return num / max(g("views"), 1.0)


def _percentile(value: float, population: List[float]) -> float:
    if not population:
        return 0.5
    less = sum(1 for v in population if v < value)
    equal = sum(1 for v in population if v == value)
    return (less + 0.5 * equal) / len(population)


# --------------------------------------------------------------------------- schema / recording

def ensure_schema(db_path: Optional[Any] = None) -> Path:
    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(path)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS experiment_assignments (
                post_id INTEGER,
                dimension TEXT,
                arm TEXT,
                assigned_at TEXT,
                PRIMARY KEY (post_id, dimension)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_experiment_assignments_dim "
            "ON experiment_assignments(dimension, arm)"
        )
    return path


def record_post_variants(post_id: int, brief: Dict[str, Any], db_path: Optional[Any] = None,
                         now: Optional[datetime] = None) -> Dict[str, str]:
    """Record the arm used on each dimension for `post_id`. Returns {dimension: arm}. Never raises."""
    try:
        brief = brief or {}
        ts = _now(now)
        arms: Dict[str, str] = {}
        candidates = {
            "hook_pattern": brief.get("hook_pattern"),
            "style": brief.get("style"),
            "format": brief.get("format") or brief.get("format_type"),
            "hour_bucket": hour_bucket(ts),
            "source_category": brief.get("source_category"),
            "layout_family": brief.get("layout_family"),
            "cta_variant": brief.get("cta_variant"),
            "deck_type": brief.get("deck_type"),
            "video_engine": brief.get("video_engine"),  # v1 (ffmpeg/PIL) vs v2 (Remotion)
            "broll_source": brief.get("broll_source"),  # ai / pexels / pixabay / procedural (v1 reels only)
        }
        for dim, val in candidates.items():
            if val is None or str(val).strip() == "":
                continue
            arms[dim] = str(val).strip().lower()
        if not arms:
            return {}
        path = ensure_schema(db_path)
        with sqlite3.connect(str(path)) as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO experiment_assignments(post_id, dimension, arm, assigned_at) "
                "VALUES (?, ?, ?, ?)",
                [(int(post_id), d, a, ts.isoformat()) for d, a in arms.items()],
            )
        return arms
    except Exception as exc:  # noqa: BLE001 - recording must never break publishing
        logger.warning("[Experiments] could not record variants for post %s: %s", post_id, exc)
        return {}


# --------------------------------------------------------------------------- outcomes

def _load_outcome_inputs(conn: sqlite3.Connection) -> Tuple[List[Dict[str, Any]], Dict[int, Dict[str, Any]]]:
    """Latest real metrics per (post, platform) plus per-post reference time/format."""
    if not _table_exists(conn, "post_metrics"):
        return [], {}
    metrics = [dict(r) for r in conn.execute(
        """
        WITH ranked AS (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY post_id, platform
                                         ORDER BY collected_at DESC, id DESC) AS rn
            FROM post_metrics WHERE data_source = 'real'
        )
        SELECT post_id, platform, collected_at, views, likes, comments, shares, saves, format_type
        FROM ranked WHERE rn = 1
        """
    ).fetchall()]
    posts: Dict[int, Dict[str, Any]] = {}
    if _table_exists(conn, "posts"):
        cols = _columns(conn, "posts")
        sel = ["id"] + [c for c in ("format_type", "created_at", "published_at") if c in cols]
        ids = sorted({int(m["post_id"]) for m in metrics if m.get("post_id") is not None})
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            q = f"SELECT {', '.join(sel)} FROM posts WHERE id IN ({','.join('?' * len(chunk))})"
            for r in conn.execute(q, chunk).fetchall():
                posts[int(r["id"])] = dict(r)
    first_seen: Dict[int, datetime] = {}
    for m in metrics:
        ts = parse_ts(m.get("collected_at"))
        pid = int(m["post_id"])
        if ts and (pid not in first_seen or ts < first_seen[pid]):
            first_seen[pid] = ts
    info: Dict[int, Dict[str, Any]] = {}
    for pid in {int(m["post_id"]) for m in metrics}:
        p = posts.get(pid, {})
        ref = parse_ts(p.get("published_at")) or parse_ts(p.get("created_at")) or first_seen.get(pid)
        info[pid] = {"ref": ref, "format": (p.get("format_type") or "").strip().lower()}
    for m in metrics:
        pid = int(m["post_id"])
        fmt = (m.get("format_type") or info[pid]["format"] or "unknown").strip().lower()
        m["_fmt"] = fmt
        m["_eng"] = engagement_score(m)
        m["_views"] = float(m.get("views") or 0)
        m["platform"] = (m.get("platform") or "").strip().lower()
    return metrics, info


class _OutcomeCalculator:
    """Computes post outcomes from one DB snapshot (shared cohorts, no N+1 queries)."""

    def __init__(self, conn: Optional[sqlite3.Connection], now: datetime):
        self.now = now
        self.metrics, self.info = _load_outcome_inputs(conn) if conn is not None else ([], {})
        cutoff = now - timedelta(days=OUTCOME_WINDOW_DAYS)
        self.cohorts: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        self.by_post: Dict[int, List[Dict[str, Any]]] = {}
        for m in self.metrics:
            pid = int(m["post_id"])
            self.by_post.setdefault(pid, []).append(m)
            ref = self.info.get(pid, {}).get("ref")
            if ref is not None and cutoff <= ref <= now:
                self.cohorts.setdefault((m["platform"], m["_fmt"]), []).append(m)

    def ref_time(self, post_id: int) -> Optional[datetime]:
        return self.info.get(int(post_id), {}).get("ref")

    def outcome(self, post_id: int) -> Optional[float]:
        pid = int(post_id)
        rows = self.by_post.get(pid)
        ref = self.ref_time(pid)
        if not rows or ref is None or self.now - ref < timedelta(hours=MIN_POST_AGE_HOURS):
            return None
        scores = []
        for m in rows:
            cohort = [c for c in self.cohorts.get((m["platform"], m["_fmt"]), []) if int(c["post_id"]) != pid]
            cohort.append(m)
            eng_pct = _percentile(m["_eng"], [c["_eng"] for c in cohort])
            view_pct = _percentile(m["_views"], [c["_views"] for c in cohort])
            scores.append((eng_pct + view_pct) / 2.0)
        return round(sum(scores) / len(scores), 4) if scores else None


def post_outcome(post_id: int, db_path: Optional[Any] = None, now: Optional[datetime] = None) -> Optional[float]:
    """0..1 performance score for a post (see module docstring); None if not measurable yet."""
    try:
        conn = _connect_readonly(db_path)
        if conn is None:
            return None
        with conn:
            return _OutcomeCalculator(conn, _now(now)).outcome(post_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Experiments] post_outcome(%s) failed: %s", post_id, exc)
        return None


def outcomes_for_posts(post_ids: Iterable[int], db_path: Optional[Any] = None,
                       now: Optional[datetime] = None) -> Dict[int, Optional[float]]:
    """Batch version of post_outcome."""
    ids = [int(p) for p in post_ids]
    try:
        conn = _connect_readonly(db_path)
        if conn is None:
            return {p: None for p in ids}
        with conn:
            calc = _OutcomeCalculator(conn, _now(now))
            return {p: calc.outcome(p) for p in ids}
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Experiments] outcomes_for_posts failed: %s", exc)
        return {p: None for p in ids}


# --------------------------------------------------------------------------- stats

def _observations(dimension: str, db_path: Optional[Any], now: datetime) -> List[Dict[str, Any]]:
    """[{post_id, arm, assigned_at, outcome, ref}] for one dimension."""
    conn = _connect_readonly(db_path)
    if conn is None:
        return []
    with conn:
        if not _table_exists(conn, "experiment_assignments"):
            return []
        rows = [dict(r) for r in conn.execute(
            "SELECT post_id, arm, assigned_at FROM experiment_assignments WHERE dimension = ?",
            (dimension,),
        ).fetchall()]
        if not rows:
            return []
        calc = _OutcomeCalculator(conn, now)
        for r in rows:
            r["outcome"] = calc.outcome(r["post_id"])
            r["ref"] = calc.ref_time(r["post_id"]) or parse_ts(r.get("assigned_at"))
    return rows


def arm_stats(dimension: str, db_path: Optional[Any] = None, now: Optional[datetime] = None) -> Dict[str, Dict[str, Any]]:
    """{arm: {n, successes, mean, last_seen, assigned}}; n counts posts with a measurable outcome."""
    try:
        ts = _now(now)
        out: Dict[str, Dict[str, Any]] = {}
        for r in _observations(dimension, db_path, ts):
            s = out.setdefault(r["arm"], {"n": 0, "successes": 0, "mean": None, "last_seen": None,
                                          "assigned": 0, "_sum": 0.0})
            s["assigned"] += 1
            if r.get("assigned_at") and (s["last_seen"] is None or str(r["assigned_at"]) > s["last_seen"]):
                s["last_seen"] = str(r["assigned_at"])
            if r["outcome"] is not None:
                s["n"] += 1
                s["_sum"] += r["outcome"]
                s["successes"] += int(r["outcome"] >= SUCCESS_THRESHOLD)
        for s in out.values():
            s["mean"] = round(s["_sum"] / s["n"], 4) if s["n"] else None
            s.pop("_sum")
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Experiments] arm_stats(%s) failed: %s", dimension, exc)
        return {}


# --------------------------------------------------------------------------- bandit

def _posteriors(dimension: str, arms: List[str], db_path: Optional[Any], now: datetime
                ) -> Tuple[Dict[str, List[float]], bool]:
    """Beta(alpha, beta) per arm and whether any evidence (data or policy) exists."""
    post = {a: [1.0, 1.0] for a in arms}
    evidence = False
    weights = (policy(db_path=db_path, now=now).get("dimensions", {}).get(dimension, {}) or {}).get("weights") or {}
    if weights:
        top = max(weights.values()) or 1.0
        k = prior_strength()
        for a in arms:
            if a in weights:
                rel = max(0.0, min(1.0, float(weights[a]) / top))
                post[a][0] += k * rel
                post[a][1] += k * (1.0 - rel)
                evidence = True
    for r in _observations(dimension, db_path, now):
        a = r["arm"]
        if a not in post or r["outcome"] is None:
            continue
        ref = r.get("ref") or now
        age_days = max(0.0, (now - ref).total_seconds() / 86400.0)
        w = 0.5 ** (age_days / DECAY_HALF_LIFE_DAYS)
        success = 1.0 if r["outcome"] >= SUCCESS_THRESHOLD else 0.0
        post[a][0] += w * success
        post[a][1] += w * (1.0 - success)
        evidence = True
    return post, evidence


def choose_arm(dimension: str, arms: List[str], db_path: Optional[Any] = None,
               rng: Optional[random.Random] = None, default: Optional[str] = None,
               now: Optional[datetime] = None) -> str:
    """
    Thompson-sample an arm for `dimension`. With probability EXPERIMENT_EXPLORATION pick
    uniformly. With no data and no active policy: `default` if given, else uniform.
    Never raises (returns `default`/first arm on internal errors).
    """
    rng = rng or random.Random()
    clean: List[str] = []
    for a in arms or []:
        s = str(a).strip().lower()
        if s and s not in clean:
            clean.append(s)
    if not clean:
        return default if default is not None else ""
    if len(clean) == 1:
        return clean[0]
    try:
        if rng.random() < exploration_rate():
            return rng.choice(clean)
        post, evidence = _posteriors(dimension, clean, db_path, _now(now))
        if not evidence:
            return default.strip().lower() if default else rng.choice(clean)
        draws = {a: rng.betavariate(ab[0], ab[1]) for a, ab in post.items()}
        return max(clean, key=lambda a: draws[a])
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Experiments] choose_arm(%s) failed: %s", dimension, exc)
        return default.strip().lower() if default else clean[0]


# --------------------------------------------------------------------------- policy

def policy(db_path: Optional[Any] = None, now: Optional[datetime] = None,
           policy_path: Optional[Any] = None) -> Dict[str, Any]:
    """Return the active policy, or {} if missing, corrupt or expired."""
    try:
        path = resolve_policy_path(policy_path)
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        exp = parse_ts(data.get("expires_at"))
        if not isinstance(data, dict) or exp is None or exp <= _now(now):
            return {}
        return data
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Experiments] policy unreadable: %s", exc)
        return {}


def update_policy(now: Optional[datetime] = None, db_path: Optional[Any] = None,
                  policy_path: Optional[Any] = None) -> Dict[str, Any]:
    """Rebuild the weekly policy from arm statistics and save it. Never raises."""
    ts = _now(now)
    need = min_samples()
    doc: Dict[str, Any] = {
        "generated_at": ts.isoformat(),
        "expires_at": (ts + timedelta(days=policy_ttl_days())).isoformat(),
        "min_samples": need,
        "dimensions": {},
    }
    try:
        for dim in DIMENSIONS:
            stats = arm_stats(dim, db_path=db_path, now=ts)
            eligible = {a: s for a, s in stats.items() if s["n"] >= need}
            entry: Dict[str, Any] = {
                "arms": {a: {"n": s["n"], "successes": s["successes"], "mean": s["mean"]} for a, s in stats.items()},
            }
            if not eligible:
                entry.update(status="insufficient data", preferred=[], weights={})
            else:
                post_mean = {a: (s["successes"] + 1.0) / (s["n"] + 2.0) for a, s in eligible.items()}
                total = sum(post_mean.values()) or 1.0
                weights = {a: round(v / total, 4) for a, v in sorted(post_mean.items(), key=lambda x: -x[1])}
                best = max(post_mean.values())
                preferred = [a for a, v in sorted(post_mean.items(), key=lambda x: -x[1]) if v >= best - 0.05]
                entry.update(status="ok", preferred=preferred, weights=weights)
            doc["dimensions"][dim] = entry
        path = resolve_policy_path(policy_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".policy_", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Experiments] update_policy failed: %s", exc)
        doc["error"] = str(exc)
    return doc
