"""
Post the source link as the first comment (Facebook) or first reply (Threads).

Research basis: Meta's own guidance says captions perform best without links, so
the caption writer keeps Facebook/Threads captions link-free and emits
`<platform>_first_comment`; this module posts it right after a live publish.
Never raises; returns a short status string recorded on the platform result.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Dict, Optional

import httpx

logger = logging.getLogger("first_comment")


def _comment_text(post_record: Dict[str, Any], platform: str) -> Optional[str]:
    try:
        caps = json.loads(post_record.get("captions_json") or "{}")
    except (TypeError, ValueError):
        return None
    text = caps.get(f"{platform}_first_comment") if isinstance(caps, dict) else None
    return str(text).strip() if text else None


def _facebook(post_id: str, text: str, client: httpx.Client) -> str:
    token = os.getenv("META_PAGE_ACCESS_TOKEN", "").strip()
    ver = os.getenv("META_GRAPH_VERSION", "v20.0").strip()
    if not token:
        return "first_comment:no_token"
    r = client.post(f"https://graph.facebook.com/{ver}/{post_id}/comments",
                    data={"message": text, "access_token": token})
    return "first_comment:ok" if r.status_code == 200 else f"first_comment:http_{r.status_code}"


def _threads(media_id: str, text: str, client: httpx.Client) -> str:
    token = os.getenv("THREADS_ACCESS_TOKEN", "").strip()
    user = os.getenv("THREADS_USER_ID", "").strip()
    if not token or not user:
        return "first_comment:no_token"
    base = "https://graph.threads.net/v1.0"
    r = client.post(f"{base}/{user}/threads", data={"media_type": "TEXT", "text": text,
                                                     "reply_to_id": media_id, "access_token": token})
    if r.status_code != 200 or not r.json().get("id"):
        return f"first_comment:http_{r.status_code}"
    time.sleep(float(os.getenv("THREADS_REPLY_DELAY_SEC", "2")))  # container must be ready
    pub = client.post(f"{base}/{user}/threads_publish",
                      data={"creation_id": r.json()["id"], "access_token": token})
    return "first_comment:ok" if pub.status_code == 200 else f"first_comment:http_{pub.status_code}"


def label_facebook_ai(result: Dict[str, Any], client: Optional[httpx.Client] = None) -> Optional[str]:
    """Facebook documents is_ai_generated only for editing an existing post (Graph v27.0+). Best effort."""
    if result.get("status") != "published" or result.get("mode") != "live" or not result.get("remote_id"):
        return None
    token = os.getenv("META_PAGE_ACCESS_TOKEN", "").strip()
    if not token:
        return None
    http = client or httpx.Client(timeout=20)
    try:
        r = http.post(f"https://graph.facebook.com/v27.0/{result['remote_id']}",
                      data={"is_ai_generated": "true", "access_token": token})
        return "ai_label:ok" if r.status_code == 200 else f"ai_label:http_{r.status_code}"
    except httpx.HTTPError:
        return "ai_label:error"
    finally:
        if client is None:
            http.close()


def post_first_comment(platform: str, result: Dict[str, Any], post_record: Dict[str, Any],
                       client: Optional[httpx.Client] = None) -> Optional[str]:
    """If `result` is a live publish and a first comment is defined, post it. Returns a status note."""
    if platform not in ("facebook", "threads"):
        return None
    if result.get("status") != "published" or result.get("mode") != "live" or not result.get("remote_id"):
        return None
    text = _comment_text(post_record, platform)
    if not text:
        return None
    http = client or httpx.Client(timeout=20)
    try:
        fn = _facebook if platform == "facebook" else _threads
        return fn(str(result["remote_id"]), text, http)
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("[FirstComment] %s failed: %s", platform, exc)
        return "first_comment:error"
    finally:
        if client is None:
            http.close()
