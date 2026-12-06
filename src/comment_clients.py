"""
Platform Comment Ingestion & Reply Clients for AI Tech Broadcaster (@Eraof_Ai).

Supported platforms:
- instagram: Meta Graph API (/{media_id}/comments, /{comment_id}/replies)
- facebook:  Meta Graph API (/{object_id}/comments, /{comment_id}/comments)
- threads:   Threads Graph API v1.0 (/{media_id}/replies, 2-step reply publish)
- x:         X API v2 (/2/tweets/search/recent, /2/tweets reply) with graceful
             publish-only tier handling (HTTP 403/402 -> X_TIER_PUBLISH_ONLY)
- tiktok:    Explicitly UNSUPPORTED (TikTok public API exposes no comment read/reply)

Safety invariants:
- NEVER auto-deletes or auto-hides comments (no moderation mutation endpoints).
- Respects PUBLISH_MODE=simulate: never contacts live APIs in simulate mode.
- Live replies are only sent when publish_mode in ('live', 'auto') AND credentials
  are configured — and are exclusively invoked after human Telegram approval.
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import httpx
from dotenv import load_dotenv

from src.publisher_x import build_oauth1_header

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=ROOT_DIR / "config" / ".env")

logger = logging.getLogger("comment_clients")

SUPPORTED_COMMENT_PLATFORMS = ("instagram", "facebook", "threads", "x")
THREADS_GRAPH_BASE = "https://graph.threads.net/v1.0"
X_API_BASE = "https://api.x.com/2"


def _meta_graph_base() -> str:
    version = os.getenv("META_GRAPH_VERSION", "v20.0").strip() or "v20.0"
    return f"https://graph.facebook.com/{version}"


def _get_publish_mode(override: Optional[str] = None) -> str:
    from src.publish_types import live_publishing_allowed
    raw = override if override is not None else os.getenv("PUBLISH_MODE", "simulate")
    mode = (raw or "simulate").strip().lower()
    # PUBLISH_MODE is the master switch: a caller can ask for less (simulate), never more.
    if mode in ("live", "auto") and not live_publishing_allowed():
        return "simulate"
    return mode


def _get_meta_token() -> str:
    return os.getenv("META_PAGE_ACCESS_TOKEN", "").strip()


def _is_meta_token_valid(token: str) -> bool:
    return bool(token and "YOUR_" not in token and "META" not in token and len(token) > 20)


def _get_threads_credentials() -> tuple[str, str]:
    token = os.getenv("THREADS_ACCESS_TOKEN", "").strip()
    user_id = os.getenv("THREADS_USER_ID", "").strip()
    return token, user_id


def _is_threads_token_valid(token: str) -> bool:
    return bool(token and "YOUR_" not in token and "THREADS" not in token and len(token) > 20)


def _get_x_credentials() -> Dict[str, str]:
    return {
        "api_key": os.getenv("X_API_KEY", "").strip(),
        "api_secret": os.getenv("X_API_SECRET", "").strip(),
        "access_token": os.getenv("X_ACCESS_TOKEN", "").strip(),
        "access_token_secret": os.getenv("X_ACCESS_TOKEN_SECRET", "").strip(),
        "bearer_token": os.getenv("X_BEARER_TOKEN", "").strip(),
    }


def _has_x_oauth1(creds: Dict[str, str]) -> bool:
    return bool(
        creds["api_key"]
        and "YOUR_" not in creds["api_key"]
        and len(creds["api_key"]) >= 10
        and creds["api_secret"]
        and "YOUR_" not in creds["api_secret"]
        and len(creds["api_secret"]) >= 20
        and creds["access_token"]
        and "YOUR_" not in creds["access_token"]
        and len(creds["access_token"]) >= 20
        and creds["access_token_secret"]
        and "YOUR_" not in creds["access_token_secret"]
        and len(creds["access_token_secret"]) >= 20
    )


def _has_x_bearer(creds: Dict[str, str]) -> bool:
    return bool(
        creds["bearer_token"]
        and "YOUR_" not in creds["bearer_token"]
        and len(creds["bearer_token"]) >= 20
    )


def _instagram_via_composio() -> bool:
    from src import publisher_composio
    return publisher_composio.is_composio_instagram_configured()


def _is_platform_configured(platform: str) -> bool:
    if platform == "instagram" and _instagram_via_composio():
        return True
    if platform in ("instagram", "facebook"):
        return _is_meta_token_valid(_get_meta_token())
    if platform == "threads":
        tok, _ = _get_threads_credentials()
        return _is_threads_token_valid(tok)
    if platform == "x":
        creds = _get_x_credentials()
        return _has_x_oauth1(creds) or _has_x_bearer(creds)
    return False


@contextmanager
def _http_client(
    client: Optional[httpx.Client] = None, timeout: float = 15.0
) -> Iterator[httpx.Client]:
    if client is not None:
        yield client
    else:
        with httpx.Client(timeout=timeout) as c:
            yield c


def _build_simulated_comments(platform: str, post_remote_id: str) -> List[Dict[str, Any]]:
    """Generate deterministic realistic mock comments strictly for simulate-mode testing."""
    return [
        {
            "comment_id": f"sim_cmt_{platform}_{post_remote_id}",
            "post_remote_id": str(post_remote_id),
            "platform": platform,
            "author": "ml_systems_eng",
            "author_followers": 1450,
            "comment_text": (
                "How does this architecture affect KV-cache memory overhead "
                "compared to standard dense attention?"
            ),
            "created_at": "2026-11-27T08:00:00Z",
            "like_count": 3,
        }
    ]


def _normalize_comment(
    platform: str,
    post_remote_id: str,
    comment_id: str,
    author: str,
    comment_text: str,
    created_at: str = "",
    like_count: int = 0,
    author_followers: int = 0,
) -> Dict[str, Any]:
    return {
        "comment_id": str(comment_id),
        "post_remote_id": str(post_remote_id),
        "platform": platform,
        "author": (author or "unknown").strip().lstrip("@"),
        "author_followers": int(author_followers or 0),
        "comment_text": (comment_text or "").strip(),
        "created_at": str(created_at or ""),
        "like_count": int(like_count or 0),
    }


def _passes_since_filter(created_at: str, since: Optional[str]) -> bool:
    if not since or not created_at:
        return True
    # Safe lexicographical comparison when both timestamps share ISO-8601 prefix YYYY-MM-DD
    if len(since) >= 10 and len(created_at) >= 10 and since[4:5] == "-" and created_at[4:5] == "-":
        return created_at >= since
    return True


def fetch_new_comments(
    platform: str,
    post_remote_id: str,
    since: Optional[str] = None,
    allow_simulated: bool = False,
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """
    Fetch recent follower comments/replies for a published post on a supported platform.

    Returns:
        {
            "ok": bool,
            "platform": str,
            "supported": bool,
            "comments": List[Dict[str, Any]],
            "note": str,
        }
    """
    norm_platform = (platform or "").strip().lower()

    if norm_platform == "tiktok":
        return {
            "ok": False,
            "platform": "tiktok",
            "supported": False,
            "comments": [],
            "note": "UNSUPPORTED_BY_TIKTOK_API",
        }

    if norm_platform not in SUPPORTED_COMMENT_PLATFORMS:
        return {
            "ok": False,
            "platform": norm_platform,
            "supported": False,
            "comments": [],
            "note": "UNSUPPORTED_PLATFORM",
        }

    remote_id = (post_remote_id or "").strip()
    if not remote_id:
        return {
            "ok": False,
            "platform": norm_platform,
            "supported": True,
            "comments": [],
            "note": "MISSING_POST_REMOTE_ID",
        }

    publish_mode = _get_publish_mode()

    # Never contact live APIs in simulate mode
    if publish_mode == "simulate":
        if allow_simulated:
            return {
                "ok": True,
                "platform": norm_platform,
                "supported": True,
                "comments": _build_simulated_comments(norm_platform, remote_id),
                "note": "SIMULATED_COMMENTS",
            }
        return {
            "ok": True,
            "platform": norm_platform,
            "supported": True,
            "comments": [],
            "note": "SIMULATE_MODE_NO_LIVE_FETCH",
        }

    # Check platform credentials in live / auto mode
    if not _is_platform_configured(norm_platform):
        if publish_mode == "auto" and allow_simulated:
            return {
                "ok": True,
                "platform": norm_platform,
                "supported": True,
                "comments": _build_simulated_comments(norm_platform, remote_id),
                "note": "AUTO_UNCONFIGURED_SIMULATED",
            }
        return {
            "ok": False,
            "platform": norm_platform,
            "supported": True,
            "comments": [],
            "note": f"{norm_platform.upper()}_NOT_CONFIGURED",
        }

    try:
        with _http_client(client) as c:
            if norm_platform == "instagram":
                return _fetch_instagram_comments(c, remote_id, since)
            if norm_platform == "facebook":
                return _fetch_facebook_comments(c, remote_id, since)
            if norm_platform == "threads":
                return _fetch_threads_replies(c, remote_id, since)
            if norm_platform == "x":
                return _fetch_x_replies(c, remote_id, since)
    except Exception as exc:
        logger.warning("[comment_clients] Error fetching %s comments for %s: %s", norm_platform, remote_id, exc)
        return {
            "ok": False,
            "platform": norm_platform,
            "supported": True,
            "comments": [],
            "note": f"NETWORK_ERROR: {exc}",
        }

    return {
        "ok": False,
        "platform": norm_platform,
        "supported": False,
        "comments": [],
        "note": "UNSUPPORTED_PLATFORM",
    }


def _fetch_instagram_comments(
    client: httpx.Client, media_id: str, since: Optional[str]
) -> Dict[str, Any]:
    if _instagram_via_composio():
        from src import publisher_composio
        items = publisher_composio.fetch_comments(media_id)
        comments = [
            _normalize_comment(
                platform="instagram", post_remote_id=media_id, comment_id=str(i.get("id")),
                author=str(i.get("username") or "instagram_user"), comment_text=str(i.get("text") or "").strip(),
                created_at=str(i.get("timestamp") or ""), like_count=int(i.get("like_count") or 0), author_followers=0,
            )
            for i in items
            if i.get("id") and str(i.get("text") or "").strip() and _passes_since_filter(str(i.get("timestamp") or ""), since)
        ]
        return {"ok": True, "platform": "instagram", "supported": True, "comments": comments, "note": "OK_COMPOSIO"}
    token = _get_meta_token()
    url = f"{_meta_graph_base()}/{media_id}/comments"
    params: Dict[str, Any] = {
        "fields": "id,text,username,timestamp,like_count",
        "access_token": token,
    }
    if since:
        params["since"] = since

    resp = client.get(url, params=params)
    if resp.status_code != 200:
        return {
            "ok": False,
            "platform": "instagram",
            "supported": True,
            "comments": [],
            "note": f"IG_API_ERROR_{resp.status_code}: {resp.text[:160]}",
        }

    raw_items = resp.json().get("data", []) or []
    comments: List[Dict[str, Any]] = []
    for item in raw_items:
        cid = str(item.get("id") or "").strip()
        text = str(item.get("text") or "").strip()
        created_at = str(item.get("timestamp") or "")
        if not cid or not text or not _passes_since_filter(created_at, since):
            continue
        author = item.get("username") or (item.get("from") or {}).get("username") or "instagram_user"
        comments.append(
            _normalize_comment(
                platform="instagram",
                post_remote_id=media_id,
                comment_id=cid,
                author=str(author),
                comment_text=text,
                created_at=created_at,
                like_count=int(item.get("like_count") or 0),
                author_followers=int(item.get("author_followers") or 0),
            )
        )

    return {
        "ok": True,
        "platform": "instagram",
        "supported": True,
        "comments": comments,
        "note": "OK",
    }


def _fetch_facebook_comments(
    client: httpx.Client, object_id: str, since: Optional[str]
) -> Dict[str, Any]:
    token = _get_meta_token()
    url = f"{_meta_graph_base()}/{object_id}/comments"
    params: Dict[str, Any] = {
        "fields": "id,message,from,created_time,like_count",
        "access_token": token,
    }
    if since:
        params["since"] = since

    resp = client.get(url, params=params)
    if resp.status_code != 200:
        return {
            "ok": False,
            "platform": "facebook",
            "supported": True,
            "comments": [],
            "note": f"FB_API_ERROR_{resp.status_code}: {resp.text[:160]}",
        }

    raw_items = resp.json().get("data", []) or []
    comments: List[Dict[str, Any]] = []
    for item in raw_items:
        cid = str(item.get("id") or "").strip()
        text = str(item.get("message") or "").strip()
        created_at = str(item.get("created_time") or "")
        if not cid or not text or not _passes_since_filter(created_at, since):
            continue
        from_obj = item.get("from") or {}
        author = from_obj.get("name") or from_obj.get("id") or "facebook_user"
        comments.append(
            _normalize_comment(
                platform="facebook",
                post_remote_id=object_id,
                comment_id=cid,
                author=str(author),
                comment_text=text,
                created_at=created_at,
                like_count=int(item.get("like_count") or 0),
                author_followers=0,
            )
        )

    return {
        "ok": True,
        "platform": "facebook",
        "supported": True,
        "comments": comments,
        "note": "OK",
    }


def _fetch_threads_replies(
    client: httpx.Client, media_id: str, since: Optional[str]
) -> Dict[str, Any]:
    token, _ = _get_threads_credentials()
    url = f"{THREADS_GRAPH_BASE}/{media_id}/replies"
    params: Dict[str, Any] = {
        "fields": "id,text,username,timestamp",
        "access_token": token,
    }
    if since:
        params["since"] = since

    resp = client.get(url, params=params)
    if resp.status_code != 200:
        return {
            "ok": False,
            "platform": "threads",
            "supported": True,
            "comments": [],
            "note": f"THREADS_API_ERROR_{resp.status_code}: {resp.text[:160]}",
        }

    raw_items = resp.json().get("data", []) or []
    comments: List[Dict[str, Any]] = []
    for item in raw_items:
        cid = str(item.get("id") or "").strip()
        text = str(item.get("text") or "").strip()
        created_at = str(item.get("timestamp") or "")
        if not cid or not text or not _passes_since_filter(created_at, since):
            continue
        author = item.get("username") or "threads_user"
        comments.append(
            _normalize_comment(
                platform="threads",
                post_remote_id=media_id,
                comment_id=cid,
                author=str(author),
                comment_text=text,
                created_at=created_at,
                like_count=int(item.get("like_count") or 0),
                author_followers=0,
            )
        )

    return {
        "ok": True,
        "platform": "threads",
        "supported": True,
        "comments": comments,
        "note": "OK",
    }


def _build_x_auth_header(
    method: str,
    url: str,
    creds: Dict[str, str],
    params: Optional[Dict[str, Any]] = None,
    prefer_bearer: bool = False,
) -> Optional[str]:
    if prefer_bearer and _has_x_bearer(creds):
        return f"Bearer {creds['bearer_token']}"
    if _has_x_oauth1(creds):
        return build_oauth1_header(
            method=method,
            url=url,
            params=params,
            api_key=creds["api_key"],
            api_secret=creds["api_secret"],
            token=creds["access_token"],
            token_secret=creds["access_token_secret"],
        )
    if _has_x_bearer(creds):
        return f"Bearer {creds['bearer_token']}"
    return None


def _fetch_x_replies(
    client: httpx.Client, tweet_id: str, since: Optional[str]
) -> Dict[str, Any]:
    creds = _get_x_credentials()
    url = f"{X_API_BASE}/tweets/search/recent"
    params: Dict[str, Any] = {
        "query": f"conversation_id:{tweet_id} is:reply",
        "tweet.fields": "author_id,created_at,public_metrics,in_reply_to_user_id",
        "expansions": "author_id",
        "user.fields": "username,public_metrics",
    }
    if since:
        params["start_time"] = since

    auth_header = _build_x_auth_header("GET", url, creds, params=params, prefer_bearer=True)
    headers = {"Authorization": auth_header} if auth_header else {}

    resp = client.get(url, params=params, headers=headers)
    if resp.status_code in (402, 403):
        logger.info("[comment_clients] X search/recent returned HTTP %s (publish-only tier).", resp.status_code)
        return {
            "ok": False,
            "platform": "x",
            "supported": False,
            "comments": [],
            "note": "X_TIER_PUBLISH_ONLY",
        }

    if resp.status_code != 200:
        return {
            "ok": False,
            "platform": "x",
            "supported": True,
            "comments": [],
            "note": f"X_API_ERROR_{resp.status_code}: {resp.text[:160]}",
        }

    payload = resp.json()
    users_by_id: Dict[str, Dict[str, Any]] = {}
    for user in (payload.get("includes") or {}).get("users") or []:
        uid = str(user.get("id") or "")
        if uid:
            users_by_id[uid] = user

    comments: List[Dict[str, Any]] = []
    for item in payload.get("data") or []:
        cid = str(item.get("id") or "").strip()
        text = str(item.get("text") or "").strip()
        created_at = str(item.get("created_at") or "")
        if not cid or not text or not _passes_since_filter(created_at, since):
            continue
        author_id = str(item.get("author_id") or "")
        user_info = users_by_id.get(author_id, {})
        author = user_info.get("username") or author_id or "x_user"
        user_metrics = user_info.get("public_metrics") or {}
        tweet_metrics = item.get("public_metrics") or {}
        comments.append(
            _normalize_comment(
                platform="x",
                post_remote_id=tweet_id,
                comment_id=cid,
                author=str(author),
                comment_text=text,
                created_at=created_at,
                like_count=int(tweet_metrics.get("like_count") or 0),
                author_followers=int(user_metrics.get("followers_count") or 0),
            )
        )

    return {
        "ok": True,
        "platform": "x",
        "supported": True,
        "comments": comments,
        "note": "OK",
    }


def _resolve_threads_user_id(client: httpx.Client, token: str, existing_uid: str) -> Optional[str]:
    if existing_uid and "YOUR_" not in existing_uid:
        return existing_uid
    try:
        resp = client.get(
            f"{THREADS_GRAPH_BASE}/me",
            params={"fields": "id,username", "access_token": token},
        )
        if resp.status_code == 200:
            uid = resp.json().get("id")
            if uid:
                return str(uid)
    except Exception as exc:
        logger.warning("[comment_clients] Failed to resolve Threads user_id: %s", exc)
    return None


def post_reply(
    platform: str,
    comment_id: str,
    reply_text: str,
    publish_mode: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """
    Post a human-approved reply to a follower comment on a supported platform.

    - Live API requests occur ONLY when publish_mode in ('live', 'auto') AND
      the target platform credentials are configured.
    - In 'simulate' mode (or unconfigured 'auto' mode), returns a deterministic
      simulated receipt without touching external APIs.
    - TikTok explicitly returns UNSUPPORTED_BY_TIKTOK_API.
    """
    norm_platform = (platform or "").strip().lower()

    if norm_platform == "tiktok":
        return {
            "ok": False,
            "platform": "tiktok",
            "supported": False,
            "mode": "unsupported",
            "error": "UNSUPPORTED_BY_TIKTOK_API",
            "note": "UNSUPPORTED_BY_TIKTOK_API",
        }

    if norm_platform not in SUPPORTED_COMMENT_PLATFORMS:
        return {
            "ok": False,
            "platform": norm_platform,
            "supported": False,
            "mode": "unsupported",
            "error": "UNSUPPORTED_PLATFORM",
            "note": "UNSUPPORTED_PLATFORM",
        }

    cid = (comment_id or "").strip()
    clean_text = (reply_text or "").strip()
    effective_mode = _get_publish_mode(publish_mode)

    if not cid or not clean_text:
        return {
            "ok": False,
            "platform": norm_platform,
            "supported": True,
            "mode": effective_mode,
            "error": "EMPTY_COMMENT_OR_REPLY",
            "note": "Both comment_id and reply_text are required.",
        }

    # Simulation mode never performs outbound platform calls
    if effective_mode == "simulate":
        return {
            "ok": True,
            "platform": norm_platform,
            "mode": "simulated",
            "remote_reply_id": f"sim_{norm_platform}_{int(time.time())}",
            "text": clean_text,
        }

    if effective_mode not in ("live", "auto"):
        return {
            "ok": False,
            "platform": norm_platform,
            "mode": effective_mode,
            "error": "INVALID_PUBLISH_MODE",
            "note": f"Unsupported publish_mode: {effective_mode}",
        }

    if not _is_platform_configured(norm_platform):
        if effective_mode == "auto":
            return {
                "ok": True,
                "platform": norm_platform,
                "mode": "simulated",
                "remote_reply_id": f"sim_{norm_platform}_{int(time.time())}",
                "text": clean_text,
                "note": "AUTO_FALLBACK_SIMULATED",
            }
        return {
            "ok": False,
            "platform": norm_platform,
            "mode": "live",
            "error": "NOT_CONFIGURED",
            "note": f"{norm_platform.upper()}_NOT_CONFIGURED",
        }

    try:
        with _http_client(client) as c:
            if norm_platform == "instagram":
                return _post_instagram_reply(c, cid, clean_text)
            if norm_platform == "facebook":
                return _post_facebook_reply(c, cid, clean_text)
            if norm_platform == "threads":
                return _post_threads_reply(c, cid, clean_text)
            if norm_platform == "x":
                return _post_x_reply(c, cid, clean_text)
    except Exception as exc:
        logger.warning("[comment_clients] Reply post exception on %s (%s): %s", norm_platform, cid, exc)
        return {
            "ok": False,
            "platform": norm_platform,
            "mode": "live",
            "error": "NETWORK_ERROR",
            "note": str(exc),
        }

    return {
        "ok": False,
        "platform": norm_platform,
        "supported": False,
        "mode": "unsupported",
        "error": "UNSUPPORTED_PLATFORM",
        "note": "UNSUPPORTED_PLATFORM",
    }


def _post_instagram_reply(
    client: httpx.Client, comment_id: str, reply_text: str
) -> Dict[str, Any]:
    if _instagram_via_composio():
        from src import publisher_composio
        try:
            rid = publisher_composio.reply_to_comment(comment_id, reply_text)
        except publisher_composio.ComposioError as exc:
            return {"ok": False, "platform": "instagram", "mode": "live", "error": "IG_REPLY_COMPOSIO", "note": str(exc)[:200]}
        return {"ok": True, "platform": "instagram", "mode": "live", "remote_reply_id": rid, "text": reply_text}
    token = _get_meta_token()
    url = f"{_meta_graph_base()}/{comment_id}/replies"
    resp = client.post(url, data={"message": reply_text, "access_token": token})
    if resp.status_code != 200:
        return {
            "ok": False,
            "platform": "instagram",
            "mode": "live",
            "error": f"IG_REPLY_HTTP_{resp.status_code}",
            "note": resp.text[:200],
        }
    rid = str(resp.json().get("id") or "")
    return {
        "ok": True,
        "platform": "instagram",
        "mode": "live",
        "remote_reply_id": rid,
        "text": reply_text,
    }


def _post_facebook_reply(
    client: httpx.Client, comment_id: str, reply_text: str
) -> Dict[str, Any]:
    token = _get_meta_token()
    url = f"{_meta_graph_base()}/{comment_id}/comments"
    resp = client.post(url, data={"message": reply_text, "access_token": token})
    if resp.status_code != 200:
        return {
            "ok": False,
            "platform": "facebook",
            "mode": "live",
            "error": f"FB_REPLY_HTTP_{resp.status_code}",
            "note": resp.text[:200],
        }
    rid = str(resp.json().get("id") or "")
    return {
        "ok": True,
        "platform": "facebook",
        "mode": "live",
        "remote_reply_id": rid,
        "text": reply_text,
    }


def _post_threads_reply(
    client: httpx.Client, comment_id: str, reply_text: str
) -> Dict[str, Any]:
    token, raw_uid = _get_threads_credentials()
    user_id = _resolve_threads_user_id(client, token, raw_uid)
    if not user_id:
        return {
            "ok": False,
            "platform": "threads",
            "mode": "live",
            "error": "THREADS_USER_ID_MISSING",
            "note": "Could not resolve THREADS_USER_ID for Threads reply publish.",
        }

    bounded_text = reply_text[:500]
    create_url = f"{THREADS_GRAPH_BASE}/{user_id}/threads"
    create_resp = client.post(
        create_url,
        data={
            "media_type": "TEXT",
            "text": bounded_text,
            "reply_to_id": comment_id,
            "access_token": token,
        },
    )
    if create_resp.status_code != 200:
        return {
            "ok": False,
            "platform": "threads",
            "mode": "live",
            "error": f"THREADS_CONTAINER_HTTP_{create_resp.status_code}",
            "note": create_resp.text[:200],
        }

    creation_id = create_resp.json().get("id")
    if not creation_id:
        return {
            "ok": False,
            "platform": "threads",
            "mode": "live",
            "error": "THREADS_MISSING_CREATION_ID",
            "note": create_resp.text[:200],
        }

    pub_url = f"{THREADS_GRAPH_BASE}/{user_id}/threads_publish"
    pub_resp = client.post(
        pub_url,
        data={"creation_id": creation_id, "access_token": token},
    )
    if pub_resp.status_code != 200:
        return {
            "ok": False,
            "platform": "threads",
            "mode": "live",
            "error": f"THREADS_PUBLISH_HTTP_{pub_resp.status_code}",
            "note": pub_resp.text[:200],
        }

    rid = str(pub_resp.json().get("id") or "")
    return {
        "ok": True,
        "platform": "threads",
        "mode": "live",
        "remote_reply_id": rid,
        "text": bounded_text,
    }


def _post_x_reply(
    client: httpx.Client, comment_id: str, reply_text: str
) -> Dict[str, Any]:
    creds = _get_x_credentials()
    url = f"{X_API_BASE}/tweets"
    bounded_text = reply_text[:280]
    payload = {
        "text": bounded_text,
        "reply": {"in_reply_to_tweet_id": str(comment_id)},
    }
    auth_header = _build_x_auth_header("POST", url, creds, prefer_bearer=False)
    headers = {"Content-Type": "application/json"}
    if auth_header:
        headers["Authorization"] = auth_header

    resp = client.post(url, json=payload, headers=headers)
    if resp.status_code in (402, 403):
        return {
            "ok": False,
            "platform": "x",
            "mode": "live",
            "error": "X_TIER_RESTRICTED",
            "note": resp.text[:200],
        }
    if resp.status_code not in (200, 201):
        return {
            "ok": False,
            "platform": "x",
            "mode": "live",
            "error": f"X_REPLY_HTTP_{resp.status_code}",
            "note": resp.text[:200],
        }

    rid = str((resp.json().get("data") or {}).get("id") or "")
    return {
        "ok": True,
        "platform": "x",
        "mode": "live",
        "remote_reply_id": rid,
        "text": bounded_text,
    }
