"""
YouTube Shorts publisher (YouTube Data API v3).

- OAuth 2.0 with a long-lived refresh token (YOUTUBE_CLIENT_ID / _SECRET /
  _REFRESH_TOKEN). Run `python manage.py youtube-auth` once to obtain it.
- Reels only: a vertical MP4 <= 180s is published as a Short. Other formats are
  skipped (YouTube has no carousel/story API).
- Resumable upload with retries on 5xx; one token refresh on 401.
- Metadata comes from the caption writer's "youtube" caption (first line =
  title). "#Shorts" is added, the video is declared AI-generated
  (status.containsSyntheticMedia) and not made for kids.
- Quota: an upload costs ~1,600 of the default 10,000 daily units. On
  quotaExceeded / uploadLimitExceeded we pause YouTube until the quota resets
  (midnight Pacific) instead of retrying.
- Note: until Google verifies your OAuth app, uploads from it are forced to
  PRIVATE. The result's note says so when that happens.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from src.publish_types import MediaRef, PlatformResult

logger = logging.getLogger("publisher_youtube")

ROOT_DIR = Path(__file__).resolve().parent.parent
TOKEN_URL = "https://oauth2.googleapis.com/token"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"
CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"]
MAX_SHORT_SECONDS = 180
CHUNK = 8 * 1024 * 1024

_token_cache: Dict[str, Any] = {"token": None, "expires_at": 0.0}


# ---------------------------------------------------------------------------
# Config & auth
# ---------------------------------------------------------------------------

def _cfg(name: str) -> str:
    return os.getenv(name, "").strip()


def is_youtube_configured() -> bool:
    vals = [_cfg("YOUTUBE_CLIENT_ID"), _cfg("YOUTUBE_CLIENT_SECRET"), _cfg("YOUTUBE_REFRESH_TOKEN")]
    return all(v and "YOUR_" not in v.upper() for v in vals)


def build_auth_url(redirect_uri: str, state: str) -> str:
    from urllib.parse import urlencode

    return f"{AUTH_URL}?" + urlencode({
        "client_id": _cfg("YOUTUBE_CLIENT_ID"),
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",  # always return a refresh token
        "state": state,
    })


def exchange_code(code: str, redirect_uri: str, client: Optional[httpx.Client] = None) -> Dict[str, Any]:
    http = client or httpx.Client(timeout=20)
    try:
        r = http.post(TOKEN_URL, data={
            "code": code, "client_id": _cfg("YOUTUBE_CLIENT_ID"), "client_secret": _cfg("YOUTUBE_CLIENT_SECRET"),
            "redirect_uri": redirect_uri, "grant_type": "authorization_code",
        })
        data = r.json() if r.content else {}
        if r.status_code != 200 or not data.get("refresh_token"):
            return {"ok": False, "error": data.get("error_description") or data.get("error") or f"HTTP {r.status_code}"}
        return {"ok": True, "refresh_token": data["refresh_token"], "scope": data.get("scope", "")}
    finally:
        if client is None:
            http.close()


def get_access_token(client: httpx.Client, force: bool = False) -> Optional[str]:
    if not force and _token_cache["token"] and time.time() < _token_cache["expires_at"] - 60:
        return _token_cache["token"]
    r = client.post(TOKEN_URL, data={
        "client_id": _cfg("YOUTUBE_CLIENT_ID"), "client_secret": _cfg("YOUTUBE_CLIENT_SECRET"),
        "refresh_token": _cfg("YOUTUBE_REFRESH_TOKEN"), "grant_type": "refresh_token",
    })
    if r.status_code != 200:
        logger.warning("[YouTube] token refresh failed: HTTP %s", r.status_code)
        return None
    data = r.json()
    _token_cache.update(token=data.get("access_token"), expires_at=time.time() + int(data.get("expires_in", 3600)))
    return _token_cache["token"]


# ---------------------------------------------------------------------------
# Quota cooldown
# ---------------------------------------------------------------------------

def _cooldown_path() -> Path:
    return Path(os.getenv("YOUTUBE_COOLDOWN_PATH", str(ROOT_DIR / "storage" / "youtube_cooldown.json")))


def _next_pacific_midnight(now: Optional[datetime] = None) -> datetime:
    """YouTube quotas reset at midnight Pacific; use UTC-8 (conservative vs. PDT)."""
    now = now or datetime.now(timezone.utc)
    pacific = now.astimezone(timezone(timedelta(hours=-8)))
    reset = (pacific + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    return reset.astimezone(timezone.utc)


def set_cooldown(reason: str, until: Optional[datetime] = None) -> None:
    until = until or _next_pacific_midnight()
    try:
        p = _cooldown_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"until": until.timestamp(), "reason": reason}))
    except OSError as exc:
        logger.warning("[YouTube] could not persist cooldown: %s", exc)


def get_cooldown(now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    p = _cooldown_path()
    try:
        data = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    if float(data.get("until", 0)) <= (now or time.time()):
        p.unlink(missing_ok=True)
        return None
    return data


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------

_TAG_RE = re.compile(r"(?<!\w)#([A-Za-z][A-Za-z0-9_]{1,40})")


def build_metadata(post_record: Dict[str, Any]) -> Dict[str, Any]:
    headline = str(post_record.get("headline") or "AI update").strip()
    caption = ""
    try:
        caps = json.loads(post_record.get("captions_json") or "{}")
        if isinstance(caps, dict):
            caption = str(caps.get("youtube") or caps.get("short_form") or "")
    except (TypeError, ValueError):
        pass
    lines = [ln for ln in caption.splitlines()] if caption else []
    title = (lines[0].strip() if lines and lines[0].strip() else headline)
    description = "\n".join(lines[1:]).strip() if len(lines) > 1 else caption or headline

    title = _TAG_RE.sub("", title).strip()
    if len(title) > 100:
        title = title[:99].rsplit(" ", 1)[0] + "…"
    if "#shorts" not in title.lower() and len(title) + 8 <= 100:
        title = f"{title} #Shorts"
    if "#shorts" not in description.lower():
        description = f"{description}\n\n#Shorts".strip()
    if post_record.get("source_url") and post_record["source_url"] not in description:
        description += f"\n\nSource: {post_record['source_url']}"
    description = description[:4900]

    tags = []
    for t in ["AI", "AI news", "Era of AI", *_TAG_RE.findall(caption)]:
        if t.lower() not in (x.lower() for x in tags):
            tags.append(t)
    privacy = _cfg("YOUTUBE_PRIVACY").lower() or "public"
    if privacy not in ("public", "unlisted", "private"):
        privacy = "public"
    return {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags[:15],
            "categoryId": _cfg("YOUTUBE_CATEGORY_ID") or "28",  # Science & Technology
            "defaultLanguage": "en",
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": True,  # YouTube altered/synthetic content disclosure
        },
    }


def _video_duration(path: Path) -> Optional[float]:
    try:
        import imageio.v2 as iio

        meta = iio.get_reader(str(path)).get_meta_data()
        return float(meta.get("duration")) if meta.get("duration") else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Publish
# ---------------------------------------------------------------------------

def _result(status: str, mode: str, start: float, **kw: Any) -> PlatformResult:
    return PlatformResult(platform="youtube", status=status, mode=mode,  # type: ignore[typeddict-item]
                          attempts=kw.pop("attempts", 1), latency_ms=int((time.time() - start) * 1000), **kw)


def _quota_reason(resp: httpx.Response) -> Optional[str]:
    try:
        errors = resp.json().get("error", {}).get("errors", [])
    except ValueError:
        return None
    for e in errors:
        if e.get("reason") in ("quotaExceeded", "uploadLimitExceeded", "rateLimitExceeded", "dailyLimitExceeded"):
            return e["reason"]
    return None


def publish_to_youtube(
    post_record: Dict[str, Any],
    media: Optional[MediaRef] = None,
    client: Optional[httpx.Client] = None,
) -> PlatformResult:
    start = time.time()
    from src.publish_types import effective_publish_mode
    publish_mode = effective_publish_mode()
    fmt = str(post_record.get("format_type") or "post").lower()

    if fmt not in ("reel", "video"):
        return _result("skipped", "live" if publish_mode == "live" else "simulated", start, attempts=0,
                       error_code="UNSUPPORTED_FORMAT", note=f"youtube_shorts_only_reels (got {fmt})")

    path = Path(str((media or {}).get("local_path") or ""))
    if not path.is_file() or path.suffix.lower() != ".mp4":
        return _result("failed", "live" if publish_mode == "live" else "simulated", start,
                       error_code="NO_VIDEO", error_message="YouTube Shorts needs a local MP4 file.")

    metadata = build_metadata(post_record)
    if publish_mode == "simulate" or (publish_mode == "auto" and not is_youtube_configured()):
        return _result("simulated", "simulated", start, attempts=0, note="youtube_simulated",
                       request_preview={"metadata": metadata, "file": path.name, "bytes": path.stat().st_size})
    if not is_youtube_configured():
        return _result("failed", "live", start, error_code="NOT_CONFIGURED",
                       error_message="YOUTUBE_CLIENT_ID/SECRET/REFRESH_TOKEN missing.")

    cd = get_cooldown()
    if cd:
        until = datetime.fromtimestamp(float(cd["until"]), tz=timezone.utc).isoformat()
        return _result("skipped", "live", start, attempts=0, error_code="YOUTUBE_COOLDOWN",
                       error_message=f"Paused until {until} ({cd.get('reason')})")

    duration = _video_duration(path)
    if duration and duration > MAX_SHORT_SECONDS:
        return _result("failed", "live", start, error_code="TOO_LONG_FOR_SHORTS",
                       error_message=f"{duration:.0f}s > {MAX_SHORT_SECONDS}s")

    http = client or httpx.Client(timeout=httpx.Timeout(60.0, connect=15.0))
    attempts = 0
    try:
        token = get_access_token(http)
        if not token:
            return _result("failed", "live", start, error_code="AUTH_FAILED",
                           error_message="Could not refresh the YouTube access token (re-run manage.py youtube-auth).")
        size = path.stat().st_size

        # 1. Start resumable session (one 401 retry with a fresh token).
        for auth_try in range(2):
            attempts += 1
            init = http.post(
                UPLOAD_URL,
                params={"uploadType": "resumable", "part": "snippet,status"},
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8",
                         "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)},
                content=json.dumps(metadata),
            )
            if init.status_code == 401 and auth_try == 0:
                token = get_access_token(http, force=True)
                continue
            break
        if init.status_code != 200 or "location" not in {k.lower() for k in init.headers}:
            reason = _quota_reason(init)
            if reason:
                set_cooldown(reason)
                return _result("skipped", "live", start, attempts=attempts, error_code="YOUTUBE_QUOTA",
                               error_message=f"{reason}; paused until quota reset")
            return _result("failed", "live", start, attempts=attempts, error_code=f"HTTP_{init.status_code}",
                           error_message=init.text[:300])
        session_url = init.headers["location"]

        # 2. Upload in chunks; retry transient errors with backoff.
        offset, resp = 0, None
        with path.open("rb") as fh:
            while offset < size:
                fh.seek(offset)
                chunk = fh.read(CHUNK)
                end = offset + len(chunk) - 1
                for retry in range(4):
                    attempts += 1
                    try:
                        resp = http.put(session_url, content=chunk, headers={
                            "Authorization": f"Bearer {token}", "Content-Type": "video/mp4",
                            "Content-Range": f"bytes {offset}-{end}/{size}"})
                    except httpx.TransportError:
                        resp = None
                    if resp is not None and resp.status_code not in (500, 502, 503, 504):
                        break
                    time.sleep(min(30, 2 ** retry))
                if resp is None:
                    return _result("failed", "live", start, attempts=attempts, error_code="UPLOAD_NETWORK")
                if resp.status_code == 308:  # resume incomplete: server says what it has
                    rng = resp.headers.get("range", "")
                    offset = int(rng.split("-")[-1]) + 1 if rng else end + 1
                    continue
                break

        if resp is None or resp.status_code not in (200, 201):
            reason = _quota_reason(resp) if resp is not None else None
            if reason:
                set_cooldown(reason)
            return _result("failed", "live", start, attempts=attempts,
                           error_code=f"HTTP_{resp.status_code if resp is not None else 'NONE'}",
                           error_message=(resp.text[:300] if resp is not None else "no response"))

        video = resp.json()
        vid = video.get("id")
        privacy = (video.get("status") or {}).get("privacyStatus")
        wanted = metadata["status"]["privacyStatus"]
        note = "youtube_short_uploaded"
        if privacy and privacy != wanted:
            note = (f"youtube_forced_{privacy}: Google locks uploads from unverified API projects to private; "
                    "request OAuth app verification to publish publicly")
        status = "published" if privacy in ("public", "unlisted") else "draft"
        return _result(status, "live", start, attempts=attempts, remote_id=vid, video_id=vid,
                       permalink=f"https://youtube.com/shorts/{vid}" if status == "published" else None,
                       note=note)
    except (httpx.HTTPError, OSError, ValueError) as exc:
        logger.exception("[YouTube] upload error: %s", exc)
        return _result("failed", "live", start, attempts=max(attempts, 1), error_code="EXCEPTION",
                       error_message=str(exc)[:300])
    finally:
        if client is None:
            http.close()


def fetch_youtube_statistics(video_id: str, client: Optional[httpx.Client] = None) -> Optional[Dict[str, Any]]:
    """Real view/like/comment counts for a published Short (YouTube exposes no share count here)."""
    if not is_youtube_configured() or not video_id:
        return None
    http = client or httpx.Client(timeout=15)
    try:
        token = get_access_token(http)
        if not token:
            return None
        r = http.get(VIDEOS_URL, params={"part": "statistics", "id": video_id},
                     headers={"Authorization": f"Bearer {token}"})
        if r.status_code != 200:
            return None
        items = r.json().get("items") or []
        if not items:
            return None
        st = items[0].get("statistics") or {}
        views = int(st.get("viewCount", 0) or 0)
        return {"platform": "youtube", "remote_id": video_id, "views": views,
                "likes": int(st.get("likeCount", 0) or 0), "comments": int(st.get("commentCount", 0) or 0),
                "shares": 0, "saves": 0, "reach": views, "avg_watch_sec": 0.0, "data_source": "real"}
    except (httpx.HTTPError, ValueError):
        return None
    finally:
        if client is None:
            http.close()


def check_channel(client: Optional[httpx.Client] = None) -> Tuple[bool, str]:
    """Health check: confirm the token works and return the channel title."""
    if not is_youtube_configured():
        return False, "not configured"
    http = client or httpx.Client(timeout=15)
    try:
        token = get_access_token(http, force=True)
        if not token:
            return False, "token refresh failed"
        r = http.get(CHANNELS_URL, params={"part": "snippet", "mine": "true"},
                     headers={"Authorization": f"Bearer {token}"})
        items = (r.json().get("items") or []) if r.status_code == 200 else []
        if not items:
            return False, f"no channel (HTTP {r.status_code})"
        return True, items[0]["snippet"]["title"]
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        return False, str(exc)[:120]
    finally:
        if client is None:
            http.close()
