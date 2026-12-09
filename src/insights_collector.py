"""
Real Platform Insights Collector for AI Tech Broadcaster.

Collects real engagement and distribution metrics from live platform APIs for
the 5 supported platforms ONLY:
  - facebook  (Meta Graph API video_insights / post insights)
  - instagram (Meta Graph API /{media_id}/insights)
  - threads   (Threads Graph API v1.0 /{id}/insights)
  - tiktok    (TikTok Content API v2 /video/query/)
  - x         (X API v2 /2/tweets/{id}?tweet.fields=public_metrics)

Strict truthfulness invariant:
  - NEVER fabricate or store simulated metrics with data_source='real'.
  - In PUBLISH_MODE=simulate or when platform credentials are missing/invalid,
    skip network calls cleanly and write zero synthetic rows.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from dotenv import load_dotenv

from src.publish_types import is_draft_result, is_live_published_result

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / "config" / ".env")

logger = logging.getLogger("insights_collector")

SUPPORTED_PLATFORMS: Tuple[str, ...] = (
    "facebook",
    "instagram",
    "threads",
    "tiktok",
    "x",
    "youtube",
)

DEFAULT_TIMEOUT_SEC: float = 15.0
THREADS_GRAPH_BASE = "https://graph.threads.net/v1.0"
TIKTOK_VIDEO_QUERY_URL = "https://open.tiktokapis.com/v2/video/query/"
X_API_BASE = "https://api.x.com/2"

_SIMULATED_ID_PREFIXES = (
    "ig_sim_",
    "fb_sim_",
    "th_sim_",
    "tt_sim_",
    "x_sim_",
    "sim_",
    "ayr_sim_",
)

_PLACEHOLDER_MARKERS = (
    "YOUR_",
    "PLACEHOLDER",
    "CHANGEME",
    "REPLACE_ME",
)

_EXACT_PLACEHOLDERS = frozenset(
    {
        "META_PAGE_ACCESS_TOKEN",
        "THREADS_ACCESS_TOKEN",
        "TIKTOK_ACCESS_TOKEN",
        "X_BEARER_TOKEN",
        "X_API_KEY",
        "X_API_SECRET",
        "X_ACCESS_TOKEN",
        "X_ACCESS_TOKEN_SECRET",
    }
)


def resolve_db_path(db_path: Optional[Path] = None) -> Path:
    """Resolve SQLite database path from explicit argument or DATABASE_PATH env."""
    if db_path is not None:
        return Path(db_path)
    raw = os.getenv("DATABASE_PATH", "storage/published_history.db").strip()
    if not raw:
        raw = "storage/published_history.db"
    candidate = Path(raw)
    return candidate if candidate.is_absolute() else (ROOT_DIR / candidate)


def _effective_publish_mode(publish_mode: Optional[str] = None) -> str:
    mode = publish_mode if publish_mode is not None else os.getenv("PUBLISH_MODE", "simulate")
    return (mode or "simulate").strip().lower()


def _is_valid_secret(value: Optional[str], min_len: int = 10) -> bool:
    if not value:
        return False
    cleaned = value.strip()
    if len(cleaned) < min_len:
        return False
    if cleaned.startswith("<") and cleaned.endswith(">"):
        return False
    upper = cleaned.upper()
    if upper in _EXACT_PLACEHOLDERS:
        return False
    return not any(marker in upper for marker in _PLACEHOLDER_MARKERS)


def _is_simulated_remote_id(remote_id: Optional[str]) -> bool:
    if not remote_id:
        return True
    rid = str(remote_id).strip().lower()
    if not rid:
        return True
    if any(rid.startswith(prefix) for prefix in _SIMULATED_ID_PREFIXES):
        return True
    if "_sim_" in rid or rid.startswith("simulated"):
        return True
    return False


def _to_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, dict):
        total = 0
        for v in value.values():
            total += _to_int(v, 0)
        return total
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _to_float(value: Any, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _parse_utc_datetime(raw: Optional[str]) -> Optional[datetime]:
    """Parse SQLite or ISO-8601 timestamp into timezone-aware UTC datetime."""
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _extract_meta_metric_map(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Extract {metric_name: value} from Meta/Threads Graph API insights payload."""
    result: Dict[str, Any] = {}
    items = payload.get("data")
    if not isinstance(items, list):
        return result
    for entry in items:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not name:
            continue
        if isinstance(entry.get("total_value"), dict) and "value" in entry["total_value"]:
            result[name] = entry["total_value"]["value"]
            continue
        values = entry.get("values")
        if isinstance(values, list) and values:
            picked = None
            for item in reversed(values):
                if isinstance(item, dict) and "value" in item and item["value"] is not None:
                    picked = item["value"]
                    break
            if picked is not None:
                result[name] = picked
    return result


def apply_metrics_schema(conn: sqlite3.Connection) -> None:
    """
    Idempotently create the `post_metrics` time-series table and indexes on an open
    connection. One row per (post_id, platform, collected_at) snapshot, so growth
    over time is preserved; `posts.*_count` holds the latest rolled-up totals.
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS post_metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            post_id INTEGER,
            platform TEXT,
            remote_id TEXT,
            collected_at TEXT,
            views INTEGER DEFAULT 0,
            likes INTEGER DEFAULT 0,
            comments INTEGER DEFAULT 0,
            shares INTEGER DEFAULT 0,
            saves INTEGER DEFAULT 0,
            reach INTEGER DEFAULT 0,
            avg_watch_sec REAL DEFAULT 0.0,
            posted_hour_utc INTEGER,
            weekday INTEGER,
            style TEXT,
            format_type TEXT,
            data_source TEXT DEFAULT 'real',
            UNIQUE(post_id, platform, collected_at)
        );
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_post_metrics_post_platform "
        "ON post_metrics(post_id, platform, collected_at);"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_post_metrics_slot "
        "ON post_metrics(platform, weekday, posted_hour_utc, data_source);"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_post_metrics_style "
        "ON post_metrics(style, data_source);"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_post_metrics_collected_at "
        "ON post_metrics(collected_at);"
    )
    cols = {r[1] for r in conn.execute("PRAGMA table_info(post_metrics)").fetchall()}
    if "skip_rate" not in cols:  # % of viewers who swiped away in the first seconds (reels)
        conn.execute("ALTER TABLE post_metrics ADD COLUMN skip_rate REAL")


def ensure_metrics_schema(db_path: Optional[Path] = None) -> Path:
    """Idempotently create the post_metrics SQLite table and supporting indexes."""
    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        apply_metrics_schema(conn)
        conn.commit()
    return path


def ensure_metrics_schema_if_exists(db_path: Path) -> bool:
    """Create post_metrics on an existing DB so readers never hit a missing table."""
    if not db_path.exists():
        return False
    try:
        with sqlite3.connect(db_path) as conn:
            apply_metrics_schema(conn)
            conn.commit()
        return True
    except sqlite3.Error as exc:
        logger.warning("[Insights] Could not ensure post_metrics schema on %s: %s", db_path, exc)
        return False


def _meta_graph_base(graph_version: Optional[str] = None) -> str:
    version = (graph_version or os.getenv("META_GRAPH_VERSION", "v20.0")).strip() or "v20.0"
    return f"https://graph.facebook.com/{version}"


def _instagram_insights_via_composio(media_id: str) -> Optional[Dict[str, Any]]:
    """Same record shape as the Graph path, read through the Composio Instagram connection."""
    from src import publisher_composio
    try:
        m = publisher_composio.fetch_media_insights(media_id)
    except Exception as exc:  # noqa: BLE001 - one failed post must not stop the collection run
        logger.warning("[Insights][instagram] Composio read failed for %s: %s", media_id, exc)
        return None
    if not m:
        return None
    return {
        "platform": "instagram",
        "remote_id": str(media_id),
        "views": _to_int(m.get("views")),
        "likes": _to_int(m.get("likes")),
        "comments": _to_int(m.get("comments")),
        "shares": _to_int(m.get("shares")),
        "saves": _to_int(m.get("saved")),
        "reach": _to_int(m.get("reach")),
        # Instagram reports watch time in milliseconds.
        "avg_watch_sec": round(_to_float(m.get("ig_reels_avg_watch_time")) / 1000.0, 2),
        "skip_rate": round(_to_float(m.get("reels_skip_rate")), 2) if m.get("reels_skip_rate") is not None else None,
        "data_source": "real",
    }


def fetch_instagram_insights(
    media_id: str,
    access_token: Optional[str] = None,
    graph_version: Optional[str] = None,
    client: Optional[httpx.Client] = None,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    publish_mode: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Fetch real Instagram media insights via Meta Graph API /{media_id}/insights."""
    if _effective_publish_mode(publish_mode) == "simulate":
        logger.debug("[Insights][instagram] Skipping live fetch in simulate mode.")
        return None
    if _is_simulated_remote_id(media_id):
        return None

    from src import publisher_composio
    if access_token is None and publisher_composio.is_composio_instagram_configured():
        return _instagram_insights_via_composio(media_id)

    token = (access_token if access_token is not None else os.getenv("META_PAGE_ACCESS_TOKEN", "")).strip()
    if not _is_valid_secret(token):
        logger.debug("[Insights][instagram] META_PAGE_ACCESS_TOKEN missing or invalid.")
        return None

    base_url = _meta_graph_base(graph_version)
    url = f"{base_url}/{media_id}/insights"
    metric_sets = (
        "reach,views,plays,saved,shares,likes,comments,ig_reels_avg_watch_time",
        "reach,views,saved,shares,likes,comments",
        "reach,plays,saved,shares,likes,comments",
    )

    owns_client = client is None
    http = client or httpx.Client(timeout=timeout)
    try:
        payload: Optional[Dict[str, Any]] = None
        for metrics_param in metric_sets:
            resp = http.get(
                url,
                params={"metric": metrics_param, "access_token": token},
            )
            if resp.status_code == 200:
                payload = resp.json()
                break
            if resp.status_code != 400:
                logger.warning(
                    "[Insights][instagram] HTTP %s for media %s",
                    resp.status_code,
                    media_id,
                )
                return None
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            return None

        m = _extract_meta_metric_map(payload)
        views = _to_int(m.get("views")) or _to_int(m.get("plays")) or _to_int(m.get("video_views"))
        reach = _to_int(m.get("reach"))
        likes = _to_int(m.get("likes")) or _to_int(m.get("like_count"))
        comments = _to_int(m.get("comments")) or _to_int(m.get("comments_count"))
        shares = _to_int(m.get("shares"))
        saves = _to_int(m.get("saved")) or _to_int(m.get("saves"))

        raw_watch = m.get("ig_reels_avg_watch_time")
        if raw_watch is not None:
            watch_val = _to_float(raw_watch)
            avg_watch_sec = round(watch_val / 1000.0, 2) if watch_val > 100.0 else round(watch_val, 2)
        else:
            avg_watch_sec = round(_to_float(m.get("avg_watch_sec")), 2)

        return {
            "platform": "instagram",
            "remote_id": str(media_id),
            "views": views,
            "likes": likes,
            "comments": comments,
            "shares": shares,
            "saves": saves,
            "reach": reach,
            "avg_watch_sec": avg_watch_sec,
            "data_source": "real",
        }
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("[Insights][instagram] Request error for %s: %s", media_id, exc)
        return None
    finally:
        if owns_client:
            http.close()


def fetch_facebook_insights(
    remote_id: str,
    format_type: str = "reel",
    access_token: Optional[str] = None,
    graph_version: Optional[str] = None,
    client: Optional[httpx.Client] = None,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    publish_mode: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Fetch real Facebook insights via Meta Graph API video_insights or post insights."""
    if _effective_publish_mode(publish_mode) == "simulate":
        logger.debug("[Insights][facebook] Skipping live fetch in simulate mode.")
        return None
    if _is_simulated_remote_id(remote_id):
        return None

    token = (access_token if access_token is not None else os.getenv("META_PAGE_ACCESS_TOKEN", "")).strip()
    if not _is_valid_secret(token):
        logger.debug("[Insights][facebook] META_PAGE_ACCESS_TOKEN missing or invalid.")
        return None

    base_url = _meta_graph_base(graph_version)
    is_video = (format_type or "").strip().lower() == "reel"

    endpoints: List[Tuple[str, Dict[str, str]]] = []
    if is_video:
        endpoints.append(
            (
                f"{base_url}/{remote_id}/video_insights",
                {
                    "metric": (
                        "total_video_views,total_video_impressions_unique,"
                        "total_video_avg_time_watched,"
                        "total_video_reactions_by_type_total,"
                        "total_video_stories_by_action_type"
                    ),
                    "access_token": token,
                },
            )
        )
    endpoints.append(
        (
            f"{base_url}/{remote_id}/insights",
            {
                "metric": (
                    "post_impressions,post_impressions_unique,"
                    "post_reactions_by_type_total,post_engaged_users"
                ),
                "access_token": token,
            },
        )
    )

    owns_client = client is None
    http = client or httpx.Client(timeout=timeout)
    try:
        payload: Optional[Dict[str, Any]] = None
        for url, params in endpoints:
            resp = http.get(url, params=params)
            if resp.status_code == 200:
                payload = resp.json()
                break
            if resp.status_code not in (400, 404):
                logger.warning(
                    "[Insights][facebook] HTTP %s for object %s",
                    resp.status_code,
                    remote_id,
                )
                return None

        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            return None

        m = _extract_meta_metric_map(payload)
        views = (
            _to_int(m.get("total_video_views"))
            or _to_int(m.get("blue_reels_play_count"))
            or _to_int(m.get("post_video_views"))
            or _to_int(m.get("post_impressions"))
            or _to_int(m.get("views"))
        )
        reach = (
            _to_int(m.get("total_video_impressions_unique"))
            or _to_int(m.get("post_impressions_unique"))
            or _to_int(m.get("reach"))
            or views
        )
        likes = (
            _to_int(m.get("total_video_reactions_by_type_total"))
            or _to_int(m.get("post_reactions_by_type_total"))
            or _to_int(m.get("likes"))
        )

        actions = m.get("total_video_stories_by_action_type")
        if isinstance(actions, dict):
            comments = _to_int(actions.get("comment")) or _to_int(m.get("comments"))
            shares = _to_int(actions.get("share")) or _to_int(m.get("shares"))
            if likes == 0:
                likes = _to_int(actions.get("like"))
        else:
            comments = _to_int(m.get("comments"))
            shares = _to_int(m.get("shares"))

        saves = _to_int(m.get("saved")) or _to_int(m.get("saves"))

        raw_watch = m.get("total_video_avg_time_watched") or m.get("post_video_avg_time_watched")
        if raw_watch is not None:
            watch_val = _to_float(raw_watch)
            avg_watch_sec = round(watch_val / 1000.0, 2) if watch_val > 100.0 else round(watch_val, 2)
        else:
            avg_watch_sec = round(_to_float(m.get("avg_watch_sec")), 2)

        return {
            "platform": "facebook",
            "remote_id": str(remote_id),
            "views": views,
            "likes": likes,
            "comments": comments,
            "shares": shares,
            "saves": saves,
            "reach": reach,
            "avg_watch_sec": avg_watch_sec,
            "data_source": "real",
        }
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("[Insights][facebook] Request error for %s: %s", remote_id, exc)
        return None
    finally:
        if owns_client:
            http.close()


def fetch_threads_insights(
    media_id: str,
    access_token: Optional[str] = None,
    client: Optional[httpx.Client] = None,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    publish_mode: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Fetch real Threads insights via graph.threads.net/v1.0/{id}/insights."""
    if _effective_publish_mode(publish_mode) == "simulate":
        logger.debug("[Insights][threads] Skipping live fetch in simulate mode.")
        return None
    if _is_simulated_remote_id(media_id):
        return None

    token = (access_token if access_token is not None else os.getenv("THREADS_ACCESS_TOKEN", "")).strip()
    if not _is_valid_secret(token):
        logger.debug("[Insights][threads] THREADS_ACCESS_TOKEN missing or invalid.")
        return None

    url = f"{THREADS_GRAPH_BASE}/{media_id}/insights"
    owns_client = client is None
    http = client or httpx.Client(timeout=timeout)
    try:
        resp = http.get(
            url,
            params={
                "metric": "views,likes,replies,reposts,quotes",
                "access_token": token,
            },
        )
        if resp.status_code != 200:
            logger.warning("[Insights][threads] HTTP %s for media %s", resp.status_code, media_id)
            return None
        payload = resp.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            return None

        m = _extract_meta_metric_map(payload)
        views = _to_int(m.get("views"))
        likes = _to_int(m.get("likes"))
        comments = _to_int(m.get("replies")) + _to_int(m.get("comments"))
        shares = _to_int(m.get("reposts")) + _to_int(m.get("quotes"))
        saves = _to_int(m.get("saves")) or _to_int(m.get("saved"))
        reach = _to_int(m.get("reach")) or views

        return {
            "platform": "threads",
            "remote_id": str(media_id),
            "views": views,
            "likes": likes,
            "comments": comments,
            "shares": shares,
            "saves": saves,
            "reach": reach,
            "avg_watch_sec": 0.0,
            "data_source": "real",
        }
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("[Insights][threads] Request error for %s: %s", media_id, exc)
        return None
    finally:
        if owns_client:
            http.close()


def _resolve_tiktok_access_token(
    explicit_token: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> str:
    if explicit_token is not None:
        return explicit_token.strip()
    env_tok = os.getenv("TIKTOK_ACCESS_TOKEN", "").strip()
    if _is_valid_secret(env_tok):
        return env_tok
    if _is_valid_secret(os.getenv("TIKTOK_CLIENT_KEY", ""), min_len=5):
        try:
            from src.publisher_tiktok import ensure_tiktok_token

            refreshed = ensure_tiktok_token(client=client)
            if refreshed and _is_valid_secret(refreshed):
                return refreshed.strip()
        except Exception as exc:
            logger.debug("[Insights][tiktok] Token resolver fallback skipped: %s", exc)
    return ""


def fetch_tiktok_insights(
    video_id: str,
    access_token: Optional[str] = None,
    client: Optional[httpx.Client] = None,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    publish_mode: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Fetch real TikTok video metrics via POST https://open.tiktokapis.com/v2/video/query/."""
    if _effective_publish_mode(publish_mode) == "simulate":
        logger.debug("[Insights][tiktok] Skipping live fetch in simulate mode.")
        return None
    if _is_simulated_remote_id(video_id):
        return None

    owns_client = client is None
    http = client or httpx.Client(timeout=timeout)
    try:
        token = _resolve_tiktok_access_token(explicit_token=access_token, client=http)
        if not _is_valid_secret(token):
            logger.debug("[Insights][tiktok] TIKTOK_ACCESS_TOKEN missing or invalid.")
            return None

        resp = http.post(
            TIKTOK_VIDEO_QUERY_URL,
            params={"fields": "id,view_count,like_count,comment_count,share_count"},
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json={"filters": {"video_ids": [str(video_id)]}},
        )
        if resp.status_code != 200:
            logger.warning("[Insights][tiktok] HTTP %s for video %s", resp.status_code, video_id)
            return None

        payload = resp.json()
        if not isinstance(payload, dict):
            return None
        err = payload.get("error")
        if isinstance(err, dict):
            code = str(err.get("code", "")).strip().lower()
            if code and code != "ok":
                logger.warning("[Insights][tiktok] API error %s for video %s", code, video_id)
                return None

        videos = (payload.get("data") or {}).get("videos")
        if not isinstance(videos, list) or not videos:
            return None

        vid = next(
            (v for v in videos if isinstance(v, dict) and str(v.get("id", "")) == str(video_id)),
            videos[0],
        )
        if not isinstance(vid, dict):
            return None

        views = _to_int(vid.get("view_count"))
        likes = _to_int(vid.get("like_count"))
        comments = _to_int(vid.get("comment_count"))
        shares = _to_int(vid.get("share_count"))
        saves = _to_int(vid.get("collect_count")) or _to_int(vid.get("save_count"))

        return {
            "platform": "tiktok",
            "remote_id": str(video_id),
            "views": views,
            "likes": likes,
            "comments": comments,
            "shares": shares,
            "saves": saves,
            "reach": views,
            "avg_watch_sec": round(_to_float(vid.get("avg_watch_sec")), 2),
            "data_source": "real",
        }
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("[Insights][tiktok] Request error for %s: %s", video_id, exc)
        return None
    finally:
        if owns_client:
            http.close()


def _build_x_auth_header(
    url: str,
    params: Dict[str, str],
    bearer_token: Optional[str] = None,
) -> Optional[str]:
    bearer = (bearer_token if bearer_token is not None else os.getenv("X_BEARER_TOKEN", "")).strip()
    if _is_valid_secret(bearer):
        return f"Bearer {bearer}"

    api_key = os.getenv("X_API_KEY", "").strip()
    api_secret = os.getenv("X_API_SECRET", "").strip()
    access_token = os.getenv("X_ACCESS_TOKEN", "").strip()
    access_secret = os.getenv("X_ACCESS_TOKEN_SECRET", "").strip()
    if (
        _is_valid_secret(api_key)
        and _is_valid_secret(api_secret, min_len=15)
        and _is_valid_secret(access_token, min_len=15)
        and _is_valid_secret(access_secret, min_len=15)
    ):
        from src.publisher_x import build_oauth1_header

        return build_oauth1_header(
            method="GET",
            url=url,
            params=params,
            api_key=api_key,
            api_secret=api_secret,
            token=access_token,
            token_secret=access_secret,
        )
    return None


def fetch_x_insights(
    tweet_id: str,
    bearer_token: Optional[str] = None,
    client: Optional[httpx.Client] = None,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    publish_mode: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Fetch real X public_metrics via GET https://api.x.com/2/tweets/{id}?tweet.fields=public_metrics."""
    if _effective_publish_mode(publish_mode) == "simulate":
        logger.debug("[Insights][x] Skipping live fetch in simulate mode.")
        return None
    if _is_simulated_remote_id(tweet_id):
        return None

    url = f"{X_API_BASE}/tweets/{tweet_id}"
    params = {"tweet.fields": "public_metrics"}
    auth_header = _build_x_auth_header(url, params, bearer_token=bearer_token)
    if not auth_header:
        logger.debug("[Insights][x] X credentials missing or invalid.")
        return None

    owns_client = client is None
    http = client or httpx.Client(timeout=timeout)
    try:
        resp = http.get(
            url,
            params=params,
            headers={"Authorization": auth_header},
        )
        if resp.status_code in (401, 402, 403):
            logger.warning(
                "[Insights][x] Read access unavailable (HTTP %s) for tweet %s.",
                resp.status_code,
                tweet_id,
            )
            return None
        if resp.status_code != 200:
            logger.warning("[Insights][x] HTTP %s for tweet %s", resp.status_code, tweet_id)
            return None

        payload = resp.json()
        if not isinstance(payload, dict):
            return None
        data = payload.get("data")
        if not isinstance(data, dict):
            return None
        pm = data.get("public_metrics")
        if not isinstance(pm, dict):
            return None

        impressions = _to_int(pm.get("impression_count"))
        likes = _to_int(pm.get("like_count"))
        comments = _to_int(pm.get("reply_count"))
        shares = _to_int(pm.get("retweet_count")) + _to_int(pm.get("quote_count"))
        saves = _to_int(pm.get("bookmark_count"))

        return {
            "platform": "x",
            "remote_id": str(tweet_id),
            "views": impressions,
            "likes": likes,
            "comments": comments,
            "shares": shares,
            "saves": saves,
            "reach": impressions,
            "avg_watch_sec": 0.0,
            "data_source": "real",
        }
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("[Insights][x] Request error for %s: %s", tweet_id, exc)
        return None
    finally:
        if owns_client:
            http.close()


def fetch_platform_insights(
    platform: str,
    remote_id: str,
    format_type: str = "reel",
    client: Optional[httpx.Client] = None,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    publish_mode: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Dispatch real insight retrieval for any supported platform."""
    plat = (platform or "").strip().lower()
    if plat not in SUPPORTED_PLATFORMS:
        logger.debug("[Insights] Ignoring unsupported platform: %s", platform)
        return None
    if plat == "instagram":
        return fetch_instagram_insights(
            remote_id, client=client, timeout=timeout, publish_mode=publish_mode
        )
    if plat == "facebook":
        return fetch_facebook_insights(
            remote_id,
            format_type=format_type,
            client=client,
            timeout=timeout,
            publish_mode=publish_mode,
        )
    if plat == "threads":
        return fetch_threads_insights(
            remote_id, client=client, timeout=timeout, publish_mode=publish_mode
        )
    if plat == "tiktok":
        return fetch_tiktok_insights(
            remote_id, client=client, timeout=timeout, publish_mode=publish_mode
        )
    if plat == "x":
        return fetch_x_insights(
            remote_id, client=client, timeout=timeout, publish_mode=publish_mode
        )
    if plat == "youtube":
        if _effective_publish_mode(publish_mode) == "simulate" or _is_simulated_remote_id(remote_id):
            return None
        from src.publisher_youtube import fetch_youtube_statistics
        return fetch_youtube_statistics(remote_id, client=client)
    return None


def _extract_post_style(row: Dict[str, Any]) -> str:
    """Resolve visual style from post row or nested payload JSON."""
    direct = row.get("style")
    if isinstance(direct, str) and direct.strip():
        return direct.strip().lower()

    for field in ("post_payload", "captions_json", "notes"):
        raw = row.get(field)
        if not raw or not isinstance(raw, str):
            continue
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(parsed, dict):
            continue
        for candidate in (
            parsed.get("style"),
            parsed.get("visual_style"),
            (parsed.get("directive") or {}).get("style") if isinstance(parsed.get("directive"), dict) else None,
            (parsed.get("script") or {}).get("style") if isinstance(parsed.get("script"), dict) else None,
        ):
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip().lower()
    return "keynote"


def _classify_platform_targets(
    publish_results_json: Optional[str],
) -> Tuple[List[Tuple[str, str]], List[Tuple[str, str]]]:
    """
    Split publish results into (live_targets, skipped) where live_targets are
    (platform, remote_id) pairs that were genuinely live-published and skipped are
    (platform, reason) pairs for supported platforms that must not be queried
    (drafts, simulations, simulated IDs, TikTok publish_ids without a video id).
    """
    if not publish_results_json:
        return [], []
    try:
        items = json.loads(publish_results_json)
    except (TypeError, ValueError):
        return [], []
    if not isinstance(items, list):
        return [], []

    seen: set[str] = set()
    targets: List[Tuple[str, str]] = []
    skipped: List[Tuple[str, str]] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        plat = str(entry.get("platform", "")).strip().lower()
        if plat not in SUPPORTED_PLATFORMS or plat in seen:
            continue
        mode = str(entry.get("mode", "")).strip().lower()
        note = str(entry.get("note") or "").strip().lower()
        remote_id = entry.get("remote_id")

        if is_draft_result(entry):
            skipped.append((plat, "draft"))
            continue
        if mode == "simulated" or "simulated" in note:
            skipped.append((plat, "simulated"))
            continue
        if not is_live_published_result(entry):
            continue
        if plat == "tiktok":
            # TikTok insights need the public video id; a publish_id is not queryable.
            video_id = entry.get("video_id")
            if video_id:
                remote_id = video_id
            elif str(remote_id or "").strip().lower().startswith("v_pub"):
                skipped.append((plat, "no_public_video_id"))
                continue
        if _is_simulated_remote_id(remote_id):
            skipped.append((plat, "simulated_id"))
            continue

        seen.add(plat)
        targets.append((plat, str(remote_id).strip()))
    return targets, skipped


def _iter_live_platform_targets(publish_results_json: Optional[str]) -> List[Tuple[str, str]]:
    """Extract (platform, remote_id) pairs that were genuinely live-published."""
    return _classify_platform_targets(publish_results_json)[0]


def _update_post_aggregate_counts(conn: sqlite3.Connection, post_id: int) -> bool:
    """Update posts aggregate columns from latest real post_metrics per platform."""
    agg = conn.execute(
        """
        WITH ranked AS (
            SELECT
                views, likes, comments, shares,
                ROW_NUMBER() OVER (
                    PARTITION BY platform
                    ORDER BY collected_at DESC, id DESC
                ) AS rn
            FROM post_metrics
            WHERE post_id = ? AND data_source = 'real'
        )
        SELECT
            COUNT(*) AS cnt,
            COALESCE(SUM(views), 0) AS total_views,
            COALESCE(SUM(likes), 0) AS total_likes,
            COALESCE(SUM(comments), 0) AS total_comments,
            COALESCE(SUM(shares), 0) AS total_shares
        FROM ranked
        WHERE rn = 1
        """,
        (post_id,),
    ).fetchone()
    if not agg or agg[0] == 0:
        return False
    conn.execute(
        """
        UPDATE posts
        SET views_count = ?, likes_count = ?, comments_count = ?, shares_count = ?
        WHERE id = ?
        """,
        (int(agg[1]), int(agg[2]), int(agg[3]), int(agg[4]), post_id),
    )
    return True


def _empty_platform_stats() -> Dict[str, Dict[str, int]]:
    return {p: {"fetched": 0, "stored": 0, "errors": 0, "skipped": 0} for p in SUPPORTED_PLATFORMS}


def collect_recent_insights(
    days: int = 7,
    db_path: Optional[Path] = None,
    publish_mode: Optional[str] = None,
    client: Optional[httpx.Client] = None,
    max_age_days: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Scheduler entry point. Scan posts published in the last `max_age_days`
    (alias of `days`, default 7) with live `publish_results_json` remote_ids,
    fetch real metrics, append one timestamped snapshot row per (post, platform)
    to `post_metrics` (data_source='real'), and roll the latest snapshot per
    platform up into posts.views_count/likes_count/comments_count/shares_count.

    Returns a summary dict. Per-platform stats are available both under
    `summary["platforms"][platform]` and directly as `summary[platform]`:
    {"fetched": n_api_calls, "stored": n_rows, "errors": n_failed, "skipped": n_not_queried}.
    `by_platform` (rows stored per platform) is kept for backward compatibility.

    Never fabricates or stores synthetic metrics when in PUBLISH_MODE=simulate,
    when platform tokens are unavailable, for simulated IDs, or for drafts.
    """
    if max_age_days is not None:
        days = max_age_days
    resolved_db = ensure_metrics_schema(db_path)
    mode = _effective_publish_mode(publish_mode)
    platform_stats = _empty_platform_stats()
    if mode == "simulate":
        logger.info("[Insights] PUBLISH_MODE=simulate — skipping live metrics collection.")
        skipped_summary: Dict[str, Any] = {
            "status": "skipped",
            "reason": "PUBLISH_MODE=simulate",
            "days": days,
            "posts_scanned": 0,
            "metrics_written": 0,
            "posts_updated": 0,
            "by_platform": {},
            "platforms": platform_stats,
            "errors": [],
        }
        skipped_summary.update(platform_stats)
        return skipped_summary

    cutoff = datetime.now(timezone.utc) - timedelta(days=max(0, int(days)))
    collected_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    summary: Dict[str, Any] = {
        "status": "ok",
        "days": days,
        "posts_scanned": 0,
        "metrics_written": 0,
        "posts_updated": 0,
        "by_platform": {p: 0 for p in SUPPORTED_PLATFORMS},
        "platforms": platform_stats,
        "errors": [],
    }
    summary.update(platform_stats)

    owns_client = client is None
    http = client or httpx.Client(timeout=DEFAULT_TIMEOUT_SEC)
    try:
        with sqlite3.connect(resolved_db) as conn:
            conn.row_factory = sqlite3.Row
            has_posts = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='posts'"
            ).fetchone()
            if not has_posts:
                return summary

            rows = conn.execute(
                """
                SELECT * FROM posts
                WHERE publish_results_json IS NOT NULL
                  AND TRIM(publish_results_json) != ''
                ORDER BY id DESC
                """
            ).fetchall()

            for r in rows:
                row = dict(r)
                pub_dt = _parse_utc_datetime(row.get("published_at") or row.get("created_at"))
                if pub_dt is not None and pub_dt < cutoff:
                    continue

                targets, skipped_targets = _classify_platform_targets(row.get("publish_results_json"))
                for skipped_platform, _reason in skipped_targets:
                    platform_stats[skipped_platform]["skipped"] += 1
                if not targets:
                    continue

                summary["posts_scanned"] += 1
                post_id = int(row["id"])
                fmt = str(row.get("format_type") or "post").strip().lower()
                style = _extract_post_style(row)
                posted_hour_utc = pub_dt.hour if pub_dt is not None else None
                weekday = pub_dt.weekday() if pub_dt is not None else None

                wrote_for_post = False
                for platform, remote_id in targets:
                    platform_stats[platform]["fetched"] += 1
                    try:
                        metrics = fetch_platform_insights(
                            platform=platform,
                            remote_id=remote_id,
                            format_type=fmt,
                            client=http,
                            publish_mode=mode,
                        )
                    except Exception as exc:
                        platform_stats[platform]["errors"] += 1
                        summary["errors"].append(f"{platform}:{post_id}:{exc}")
                        continue

                    if not metrics or metrics.get("data_source") != "real":
                        platform_stats[platform]["errors"] += 1
                        summary["errors"].append(f"{platform}:{post_id}:no_data")
                        continue

                    conn.execute(
                        """
                        INSERT INTO post_metrics (
                            post_id, platform, remote_id, collected_at,
                            views, likes, comments, shares, saves, reach,
                            avg_watch_sec, posted_hour_utc, weekday, style,
                            format_type, skip_rate, data_source
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'real')
                        ON CONFLICT(post_id, platform, collected_at) DO UPDATE SET
                            skip_rate = excluded.skip_rate,
                            remote_id = excluded.remote_id,
                            views = excluded.views,
                            likes = excluded.likes,
                            comments = excluded.comments,
                            shares = excluded.shares,
                            saves = excluded.saves,
                            reach = excluded.reach,
                            avg_watch_sec = excluded.avg_watch_sec,
                            posted_hour_utc = excluded.posted_hour_utc,
                            weekday = excluded.weekday,
                            style = excluded.style,
                            format_type = excluded.format_type,
                            data_source = 'real'
                        """,
                        (
                            post_id,
                            platform,
                            remote_id,
                            collected_at,
                            _to_int(metrics.get("views")),
                            _to_int(metrics.get("likes")),
                            _to_int(metrics.get("comments")),
                            _to_int(metrics.get("shares")),
                            _to_int(metrics.get("saves")),
                            _to_int(metrics.get("reach")),
                            _to_float(metrics.get("avg_watch_sec")),
                            posted_hour_utc,
                            weekday,
                            style,
                            fmt,
                            metrics.get("skip_rate"),
                        ),
                    )
                    summary["metrics_written"] += 1
                    summary["by_platform"][platform] += 1
                    platform_stats[platform]["stored"] += 1
                    wrote_for_post = True

                if wrote_for_post and _update_post_aggregate_counts(conn, post_id):
                    summary["posts_updated"] += 1

            conn.commit()
    finally:
        if owns_client:
            http.close()

    return summary


def get_latest_metrics_for_post(
    post_id: int,
    db_path: Optional[Path] = None,
    real_only: bool = True,
) -> List[Dict[str, Any]]:
    """Return the most recent post_metrics row per platform for a given post_id."""
    resolved_db = resolve_db_path(db_path)
    if not resolved_db.exists():
        return []

    try:
        with sqlite3.connect(resolved_db) as conn:
            conn.row_factory = sqlite3.Row
            apply_metrics_schema(conn)

            source_clause = "AND data_source = 'real'" if real_only else ""
            rows = conn.execute(
                f"""
                WITH ranked AS (
                    SELECT
                        *,
                        ROW_NUMBER() OVER (
                            PARTITION BY platform
                            ORDER BY collected_at DESC, id DESC
                        ) AS rn
                    FROM post_metrics
                    WHERE post_id = ? {source_clause}
                )
                SELECT
                    id, post_id, platform, remote_id, collected_at,
                    views, likes, comments, shares, saves, reach,
                    avg_watch_sec, posted_hour_utc, weekday, style,
                    format_type, data_source
                FROM ranked
                WHERE rn = 1
                ORDER BY platform ASC
                """,
                (post_id,),
            ).fetchall()
            return [dict(r) for r in rows]
    except sqlite3.Error as exc:
        logger.warning("[Insights] Failed reading latest metrics for post %s: %s", post_id, exc)
        return []


def get_style_performance_summary(
    db_path: Optional[Path] = None,
) -> Dict[str, Dict[str, float]]:
    """
    Aggregate real post performance grouped by visual style for style_rotator
    and repair_engine. Uses only the latest real snapshot per (post_id, platform).
    """
    resolved_db = resolve_db_path(db_path)
    if not resolved_db.exists():
        return {}

    try:
        with sqlite3.connect(resolved_db) as conn:
            conn.row_factory = sqlite3.Row
            apply_metrics_schema(conn)

            rows = conn.execute(
                """
                WITH ranked AS (
                    SELECT
                        post_id, platform, style, views, likes, comments,
                        shares, saves, reach, avg_watch_sec,
                        ROW_NUMBER() OVER (
                            PARTITION BY post_id, platform
                            ORDER BY collected_at DESC, id DESC
                        ) AS rn
                    FROM post_metrics
                    WHERE data_source = 'real'
                      AND style IS NOT NULL
                      AND TRIM(style) != ''
                )
                SELECT style, views, likes, comments, shares, saves, reach, avg_watch_sec
                FROM ranked
                WHERE rn = 1
                """
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("[Insights] Failed computing style performance summary: %s", exc)
        return {}

    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        style_key = str(r["style"]).strip().lower()
        buckets.setdefault(style_key, []).append(dict(r))

    summary: Dict[str, Dict[str, float]] = {}
    for style_key, entries in sorted(buckets.items()):
        n = len(entries)
        total_views = sum(_to_int(e["views"]) for e in entries)
        total_reach = sum(_to_int(e["reach"]) for e in entries)
        total_watch = sum(_to_float(e["avg_watch_sec"]) for e in entries)

        eng_rates: List[float] = []
        weighted_epvs: List[float] = []
        for e in entries:
            v = _to_int(e["views"])
            likes = _to_int(e["likes"])
            comments = _to_int(e["comments"])
            shares = _to_int(e["shares"])
            saves = _to_int(e["saves"])
            denom = max(v, 1)
            eng_rates.append(((likes + comments + shares + saves) / denom) * 100.0)
            weighted_epvs.append((likes + 2 * comments + 3 * shares + 3 * saves) / denom)

        avg_views = total_views / n
        avg_reach = total_reach / n
        avg_eng_rate = sum(eng_rates) / n
        avg_weighted_epv = sum(weighted_epvs) / n
        avg_watch_sec = total_watch / n
        # Smooth [0, 1] normalized score combining weighted engagement-per-view and scale
        epv_component = avg_weighted_epv / (avg_weighted_epv + 0.03) if avg_weighted_epv > 0 else 0.0
        views_component = avg_views / (avg_views + 1000.0) if avg_views > 0 else 0.0
        composite_score = 0.70 * epv_component + 0.30 * views_component

        summary[style_key] = {
            "sample_count": float(n),
            "avg_views": round(avg_views, 2),
            "avg_reach": round(avg_reach, 2),
            "avg_engagement_rate": round(avg_eng_rate, 4),
            "avg_weighted_engagement": round(avg_weighted_epv, 6),
            "avg_watch_sec": round(avg_watch_sec, 2),
            "total_views": float(total_views),
            "score": round(composite_score, 4),
        }

    return summary
