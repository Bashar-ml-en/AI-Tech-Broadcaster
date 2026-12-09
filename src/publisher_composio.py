"""
Instagram publishing, insights and comments through Composio.

Composio holds the Instagram login (Instagram Login, no Meta developer app needed) and
uploads local files itself, so Instagram needs neither a Meta token nor R2 hosting.

Configuration (config/.env):
  COMPOSIO_API_KEY            project API key of the Composio account that holds the connection
  COMPOSIO_USER_ID            the Composio user the connection belongs to
  COMPOSIO_INSTAGRAM_ACCOUNT  optional connected-account id (ca_...) to pin one Instagram account

Safety: every publish passes `live_publishing_allowed()` first (the registry checks it too),
and a failed step never retries a publish that may already have gone out.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from src.publish_types import MediaRef, PlatformResult, live_publishing_allowed

logger = logging.getLogger("publisher_composio")

IG_USER = "me"
VIDEO_WAIT_S = 180
IMAGE_WAIT_S = 60


class ComposioError(RuntimeError):
    """A Composio tool call failed; `.data` holds the response (never secrets)."""

    def __init__(self, message: str, data: Any = None):
        super().__init__(message)
        self.data = data


def _env(name: str) -> str:
    return os.getenv(name, "").strip()


def is_composio_instagram_configured() -> bool:
    return bool(_env("COMPOSIO_API_KEY") and (_env("COMPOSIO_USER_ID") or _env("COMPOSIO_INSTAGRAM_ACCOUNT")))


def is_instagram_configured() -> bool:
    """Instagram can publish through Composio or, if a Meta token exists, the Graph API."""
    if is_composio_instagram_configured():
        return True
    from src import publisher_meta
    return bool(publisher_meta.is_meta_configured())


class ComposioClient:
    """Thin wrapper: execute(slug, arguments) -> data dict, or raise ComposioError."""

    def __init__(self, sdk: Any = None):
        if sdk is None:
            from composio import Composio
            sdk = Composio(api_key=_env("COMPOSIO_API_KEY"), auto_upload_download_files=True)
        self._sdk = sdk

    def execute(self, slug: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        kwargs: Dict[str, Any] = {"dangerously_skip_version_check": True}
        if _env("COMPOSIO_INSTAGRAM_ACCOUNT"):
            kwargs["connected_account_id"] = _env("COMPOSIO_INSTAGRAM_ACCOUNT")
        if _env("COMPOSIO_USER_ID"):
            kwargs["user_id"] = _env("COMPOSIO_USER_ID")
        res = self._sdk.tools.execute(slug, arguments, **kwargs)
        res = res if isinstance(res, dict) else getattr(res, "model_dump", lambda: dict(res))()
        if not res.get("successful", False):
            raise ComposioError(f"{slug} failed: {str(res.get('error') or 'unknown error')[:300]}", res.get("data"))
        data = res.get("data") or {}
        if isinstance(data, dict) and isinstance(data.get("error"), (dict, str)) and data.get("error"):
            raise ComposioError(f"{slug} returned an error: {str(data['error'])[:300]}", data)
        return data if isinstance(data, dict) else {"value": data}


ClientFactory = Callable[[], Any]
_client_factory: ClientFactory = ComposioClient


def _client(client: Any = None) -> Any:
    return client if client is not None else _client_factory()


# ------------------------------------------------------------------ helpers
def _local_paths(media_refs: Optional[List[MediaRef]], post_record: Dict[str, Any]) -> List[str]:
    paths = [str(m.get("local_path")) for m in (media_refs or []) if m.get("local_path") and Path(str(m["local_path"])).is_file()]
    if not paths:
        for key in ("video_path", "media_path"):
            p = post_record.get(key)
            if p and Path(str(p)).is_file():
                paths.append(str(p))
    return paths


def _jpeg(path: str) -> str:
    if path.lower().endswith((".jpg", ".jpeg")):
        return path
    from src.r2_storage import ensure_jpeg
    return str(ensure_jpeg(Path(path)))


def _caption(post_record: Dict[str, Any]) -> str:
    from src.publisher_meta import build_caption
    return build_caption(post_record.get("headline", ""), post_record.get("captions_json"), platform="instagram")


def _result(status: str, start: float, **kw: Any) -> PlatformResult:
    return PlatformResult(platform="instagram", status=status, mode="live" if status != "simulated" else "simulated",
                          attempts=kw.pop("attempts", 1), latency_ms=int((time.time() - start) * 1000), **kw)


def _quota_left(c: Any) -> Optional[int]:
    try:
        data = c.execute("INSTAGRAM_GET_IG_USER_CONTENT_PUBLISHING_LIMIT", {"ig_user_id": IG_USER})
        rows = data.get("data") if isinstance(data.get("data"), list) else [data]
        row = rows[0] if rows else {}
        total = int((row.get("config") or {}).get("quota_total") or 0)
        used = int(row.get("quota_usage") or 0)
        return total - used if total else None
    except (ComposioError, ValueError, TypeError) as exc:
        logger.warning("[IG/Composio] could not read the publishing limit: %s", exc)
        return None


def _publish_container(c: Any, creation_id: str, wait_s: int) -> str:
    data = c.execute("INSTAGRAM_POST_IG_USER_MEDIA_PUBLISH",
                     {"ig_user_id": IG_USER, "creation_id": creation_id, "max_wait_seconds": wait_s})
    media_id = str(data.get("id") or "")
    if not media_id:
        raise ComposioError("publish returned no media id", data)
    return media_id


def _permalink(c: Any, media_id: str) -> Optional[str]:
    try:
        return c.execute("INSTAGRAM_GET_IG_MEDIA", {"ig_media_id": media_id, "fields": "id,permalink"}).get("permalink")
    except ComposioError:
        return None


def _file(path: str) -> str:
    """With auto-upload enabled, the SDK uploads a local path given for a file field."""
    return str(Path(path).resolve())


def _public_urls(media_refs: Optional[List[MediaRef]]) -> Dict[str, str]:
    """Local file name (and stem) -> verified public https URL from R2 staging."""
    out: Dict[str, str] = {}
    for m in media_refs or []:
        url, local = str(m.get("public_url") or ""), str(m.get("local_path") or "")
        if url.startswith("https://") and local:
            out[Path(local).name] = url
            out[Path(local).stem] = url
    return out


def _media_arg(path: str, urls: Dict[str, str]) -> Dict[str, Any]:
    """Prefer the public URL (Instagram fetches it); fall back to the SDK's file upload."""
    is_video = path.lower().endswith((".mp4", ".mov"))
    url = urls.get(Path(path).name) or urls.get(Path(path).stem)
    if url:
        return {"video_url" if is_video else "image_url": url}
    return {"video_file" if is_video else "image_file": _file(path)}


# ------------------------------------------------------------------ publish
def publish_to_instagram_composio(post_record: Dict[str, Any], media_refs: Optional[List[MediaRef]] = None,
                                  client: Any = None) -> PlatformResult:
    start = time.time()
    fmt = str(post_record.get("format_type") or "post").lower()
    if not live_publishing_allowed():
        return _result("simulated", start, attempts=0, note="publish_mode_not_live")
    paths = _local_paths(media_refs, post_record)
    if not paths:
        return _result("skipped", start, error_code="NO_MEDIA", error_message="No local media file to upload.")
    caption = _caption(post_record)
    try:
        c = _client(client)
        left = _quota_left(c)
        if left is not None and left <= 0:
            return _result("failed", start, error_code="QUOTA_EXHAUSTED",
                           error_message="Instagram's 24-hour API publishing limit is used up.")
        videos = [p for p in paths if p.lower().endswith((".mp4", ".mov"))]
        images = [_jpeg(p) for p in paths if p.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))]

        urls = _public_urls(media_refs)
        if fmt == "story":
            return _publish_story(c, videos or images, start, urls)

        if fmt in ("reel", "video") or (videos and not images):
            if not videos:
                return _result("skipped", start, error_code="NO_VIDEO", error_message="A reel needs an MP4 file.")
            created = c.execute("INSTAGRAM_POST_IG_USER_MEDIA", {
                "ig_user_id": IG_USER, **_media_arg(videos[0], urls), "media_type": "REELS",
                "caption": caption, "share_to_feed": True})
            wait = VIDEO_WAIT_S
        elif len(images) >= 2:
            created = c.execute("INSTAGRAM_CREATE_CAROUSEL_CONTAINER", {
                "ig_user_id": IG_USER, "child_image_files": [_file(p) for p in images[:10]], "caption": caption})
            wait = IMAGE_WAIT_S
        elif images:
            args = {"ig_user_id": IG_USER, **_media_arg(images[0], urls), "caption": caption}
            alt = ((post_record.get("alt_texts") or [None])[0])
            if alt:
                args["alt_text"] = str(alt)[:1000]
            created = c.execute("INSTAGRAM_POST_IG_USER_MEDIA", args)
            wait = IMAGE_WAIT_S
        else:
            return _result("skipped", start, error_code="NO_MEDIA", error_message="No supported image or video.")

        creation_id = str(created.get("id") or "")
        if not creation_id:
            return _result("failed", start, error_code="NO_CONTAINER", error_message="Instagram returned no container id.")
        media_id = _publish_container(c, creation_id, wait)
        return _result("published", start, remote_id=media_id, permalink=_permalink(c, media_id),
                       note="via_composio")
    except ComposioError as exc:
        logger.error("[IG/Composio] publish failed: %s", exc)
        return _result("failed", start, error_code="COMPOSIO_ERROR", error_message=str(exc)[:300])
    except Exception as exc:  # noqa: BLE001 - SDK/network errors must not crash the dispatcher
        logger.exception("[IG/Composio] unexpected error: %s", exc)
        return _result("failed", start, error_code="COMPOSIO_EXCEPTION", error_message=f"{type(exc).__name__}: {exc}"[:300])


def _publish_story(c: Any, frames: List[str], start: float, urls: Optional[Dict[str, str]] = None) -> PlatformResult:
    """Stories take one frame per container; stop at the first failure so frames stay in order."""
    published: List[str] = []
    for path in frames[:10]:
        is_video = path.lower().endswith((".mp4", ".mov"))
        created = c.execute("INSTAGRAM_POST_IG_USER_MEDIA",
                            {"ig_user_id": IG_USER, **_media_arg(path, urls or {}), "media_type": "STORIES"})
        published.append(_publish_container(c, str(created.get("id") or ""), VIDEO_WAIT_S if is_video else IMAGE_WAIT_S))
    if not published:
        return _result("skipped", start, error_code="NO_MEDIA", error_message="No story frames.")
    return _result("published", start, remote_id=published[0], note=f"via_composio story_frames={len(published)}")


# ------------------------------------------------------------------ read side
POST_METRICS = ["views", "reach", "likes", "comments", "shares", "saved", "total_interactions"]


# Reel-only retention metrics: avg watch (ms), total watch (ms), % of viewers who swiped away in the
# first seconds. Instagram rejects them for photos/carousels, so those fall back to POST_METRICS.
REEL_METRICS = ["ig_reels_avg_watch_time", "ig_reels_video_view_total_time", "reels_skip_rate"]


def fetch_media_insights(media_id: str, client: Any = None) -> Dict[str, Any]:
    """Lifetime metrics for one post as {metric: value}; missing metrics are omitted."""
    c = _client(client)
    try:
        data = c.execute("INSTAGRAM_GET_IG_MEDIA_INSIGHTS",
                         {"ig_media_id": str(media_id), "metric": POST_METRICS + REEL_METRICS})
    except Exception:  # noqa: BLE001 - not a reel: retention metrics are invalid for it
        data = c.execute("INSTAGRAM_GET_IG_MEDIA_INSIGHTS", {"ig_media_id": str(media_id), "metric": POST_METRICS})
    out: Dict[str, Any] = {}
    for m in data.get("data") or []:
        vals = m.get("values") or []
        tv = m.get("total_value")
        val = (tv.get("value") if isinstance(tv, dict) else tv) if tv is not None else (vals[-1].get("value") if vals else None)
        if m.get("name") and val is not None:
            out[m["name"]] = val
    return out


def fetch_account_snapshot(client: Any = None) -> Dict[str, Any]:
    """Followers, following and post count for the connected account."""
    data = _client(client).execute("INSTAGRAM_GET_USER_INFO", {
        "ig_user_id": IG_USER, "fields": "id,user_id,username,followers_count,follows_count,media_count"})
    return {"username": data.get("username"), "followers": data.get("followers_count"),
            "following": data.get("follows_count"), "posts": data.get("media_count")}


def fetch_comments(media_id: str, client: Any = None, limit: int = 50) -> List[Dict[str, Any]]:
    data = _client(client).execute("INSTAGRAM_GET_IG_MEDIA_COMMENTS", {
        "ig_media_id": str(media_id), "fields": "id,text,username,timestamp", "limit": limit})
    return [c for c in (data.get("data") or []) if isinstance(c, dict)]


def reply_to_comment(comment_id: str, message: str, client: Any = None) -> str:
    """Post an approved reply (Instagram allows 300 chars, 4 hashtags, 1 URL). Returns the reply id."""
    if not live_publishing_allowed():
        raise ComposioError("PUBLISH_MODE is not live/auto: reply not sent")
    data = _client(client).execute("INSTAGRAM_POST_IG_COMMENT_REPLIES",
                                   {"ig_comment_id": str(comment_id), "message": message[:300]})
    return str(data.get("id") or "")
