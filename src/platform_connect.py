"""
Platform Connection Manager & Credential Diagnostics for AI Tech Broadcaster.

Supported platforms ONLY:
- Core publishers: facebook, instagram, threads, tiktok, x
- Messaging / HITL gate: telegram
- Optional AI & tooling: gemini, agent_reach, freevideo

Provides:
- `check_all()`: live/offline health checks across all supported platforms
- `exchange_meta_long_lived_page_token()`: short-lived User Token -> permanent Page Token + IG auto-discovery
- `update_env_atomic()`: atomic `.env` updates preserving comments/keys with `.env.bak` backup (0o600)
- `format_status_table()`: clean ASCII terminal table for CLI diagnostics
- `interactive_setup()`: guided `getpass`-secured interactive credential wizard
"""

from __future__ import annotations

import builtins
import getpass
import logging
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import httpx
from dotenv import dotenv_values

from src.publisher_tiktok import (
    ensure_tiktok_token,
    is_tiktok_configured,
    load_persisted_token,
)
from src.publisher_x import build_oauth1_header

logger = logging.getLogger("platform_connect")

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH = ROOT_DIR / "config" / ".env"

SUPPORTED_PLATFORMS: Tuple[str, ...] = (
    "facebook",
    "instagram",
    "threads",
    "tiktok",
    "x",
    "youtube",
    "telegram",
    "gemini",
    "agent_reach",
    "freevideo",
)

DEFAULT_META_GRAPH_VERSION = "v20.0"
THREADS_GRAPH_BASE = "https://graph.threads.net/v1.0"
TIKTOK_API_BASE = "https://open.tiktokapis.com/v2"
X_API_BASE = "https://api.x.com/2"
TELEGRAM_API_BASE = "https://api.telegram.org"

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SECRET_QUERY_RE = re.compile(
    r"(access_token|client_secret|fb_exchange_token|token|api_key)=([^&\s\"']+)",
    flags=re.IGNORECASE,
)
_TELEGRAM_BOT_URL_RE = re.compile(r"/bot([^/\s\"']+)/")


# ---------------------------------------------------------------------------
# Internal Helpers
# ---------------------------------------------------------------------------


def _is_non_placeholder(value: Optional[str], min_len: int = 1) -> bool:
    """Return True when value is present, meets min_len, and is not a template placeholder."""
    clean = (value or "").strip()
    if len(clean) < min_len:
        return False
    upper = clean.upper()
    placeholder_markers = (
        "YOUR_",
        "REPLACE_ME",
        "CHANGEME",
        "PLACEHOLDER",
        "EXAMPLE_TOKEN",
        "META_PAGE_ACCESS_TOKEN",
        "THREADS_ACCESS_TOKEN",
        "GEMINI_API_KEY",
    )
    if any(marker in upper for marker in placeholder_markers):
        return False
    if upper in ("NONE", "NULL", "EMPTY", "TODO", "XXX"):
        return False
    return True


def _redact_secrets(text: str, secrets_list: Iterable[Optional[str]] = ()) -> str:
    """Strip any secret tokens or token-bearing URL fragments from diagnostic text."""
    redacted = str(text or "")
    for secret in secrets_list:
        s = (secret or "").strip()
        if len(s) >= 6:
            redacted = redacted.replace(s, "[REDACTED]")
    redacted = _SECRET_QUERY_RE.sub(r"\1=[REDACTED]", redacted)
    redacted = _TELEGRAM_BOT_URL_RE.sub("/bot[REDACTED]/", redacted)
    return redacted


def _format_unix_expiry(expires_at: Any) -> Optional[str]:
    """Convert a Unix timestamp (or 0 for permanent) into ISO-8601 UTC or 'never'."""
    if expires_at is None:
        return None
    if isinstance(expires_at, bool):
        return None
    if isinstance(expires_at, (int, float)):
        if expires_at == 0:
            return "never"
        if expires_at > 0:
            return datetime.fromtimestamp(int(expires_at), tz=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
    return None


def _extract_http_error(resp: httpx.Response, secrets_list: Iterable[Optional[str]] = ()) -> str:
    """Extract a concise, secret-redacted error message from an HTTP response."""
    detail = f"HTTP {resp.status_code}"
    try:
        payload = resp.json()
        if isinstance(payload, dict):
            err = payload.get("error")
            if isinstance(err, dict):
                msg = err.get("message") or err.get("code") or err.get("type")
                if msg:
                    detail = f"HTTP {resp.status_code}: {msg}"
            elif isinstance(err, str) and err:
                detail = f"HTTP {resp.status_code}: {err}"
            elif payload.get("description"):
                detail = f"HTTP {resp.status_code}: {payload['description']}"
            elif payload.get("detail"):
                detail = f"HTTP {resp.status_code}: {payload['detail']}"
            elif payload.get("title"):
                detail = f"HTTP {resp.status_code}: {payload['title']}"
    except Exception:
        snippet = (resp.text or "").strip()[:160]
        if snippet:
            detail = f"HTTP {resp.status_code}: {snippet}"
    return _redact_secrets(detail, secrets_list)


def _load_env_map(env_path: Optional[Path] = None) -> Dict[str, str]:
    """
    Load environment key/value pairs.

    - When `env_path` is explicitly provided, reads strictly from that file so callers
      and tests remain isolated from host environment variables.
    - When `env_path` is None, reads `DEFAULT_ENV_PATH` (if present) and overlays
      current `os.environ` values on top.
    """
    if env_path is not None:
        target = Path(env_path)
        if not target.exists():
            return {}
        raw = dotenv_values(target)
        return {k: (v or "").strip() for k, v in raw.items() if k}

    merged: Dict[str, str] = {}
    if DEFAULT_ENV_PATH.exists():
        raw = dotenv_values(DEFAULT_ENV_PATH)
        for k, v in raw.items():
            if k:
                merged[k] = (v or "").strip()
    for k, v in os.environ.items():
        merged[k] = v.strip()
    return merged


def _make_result(
    *,
    configured: bool,
    valid: bool,
    scopes: Optional[List[str]] = None,
    expires_at: Optional[str] = None,
    account_name: Optional[str] = None,
    note: str = "",
    mode: str = "simulated",
    status: Optional[str] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Construct a standardized platform check result dictionary."""
    resolved_status = status
    if resolved_status is None:
        if mode == "optional_offline":
            resolved_status = "optional_offline"
        elif not configured:
            resolved_status = "unconfigured"
        elif valid:
            resolved_status = "online" if mode != "configured" else "configured"
        else:
            resolved_status = "invalid"

    result: Dict[str, Any] = {
        "configured": bool(configured),
        "valid": bool(valid),
        "status": resolved_status,
        "scopes": list(scopes or []),
        "expires_at": expires_at,
        "account_name": account_name,
        "note": note,
        "mode": mode,
    }
    if extra:
        result.update(extra)
    return result


# ---------------------------------------------------------------------------
# Per-Platform Checkers
# ---------------------------------------------------------------------------


def _check_meta_platforms(
    env_map: Dict[str, str],
    live_ping: bool,
    client: httpx.Client,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Check Facebook Page and Instagram Business account via Meta Graph API."""
    token = env_map.get("META_PAGE_ACCESS_TOKEN", "").strip()
    page_id = env_map.get("META_PAGE_ID", "").strip()
    ig_id_cfg = env_map.get("META_INSTAGRAM_ACCOUNT_ID", "").strip()
    app_id = env_map.get("META_APP_ID", "").strip()
    app_secret = env_map.get("META_APP_SECRET", "").strip()
    graph_version = env_map.get("META_GRAPH_VERSION", "").strip() or DEFAULT_META_GRAPH_VERSION
    graph_base = f"https://graph.facebook.com/{graph_version}"

    if not _is_non_placeholder(token, min_len=15):
        fb = _make_result(
            configured=False,
            valid=False,
            note="META_PAGE_ACCESS_TOKEN not set; Facebook runs in simulated mode.",
            mode="simulated",
            status="unconfigured",
        )
        ig = _make_result(
            configured=False,
            valid=False,
            note="META_PAGE_ACCESS_TOKEN not set; Instagram runs in simulated mode.",
            mode="simulated",
            status="unconfigured",
        )
        return fb, ig

    if not live_ping:
        fb = _make_result(
            configured=True,
            valid=True,
            account_name=page_id or None,
            note="META_PAGE_ACCESS_TOKEN present (live ping skipped).",
            mode="configured",
            status="configured",
        )
        ig = _make_result(
            configured=True,
            valid=True,
            account_name=ig_id_cfg or None,
            note="Meta credentials present (live ping skipped).",
            mode="configured",
            status="configured",
        )
        return fb, ig

    secrets = (token, app_secret)
    fb_valid = False
    fb_id = page_id
    fb_name: Optional[str] = None
    fb_error = ""
    scopes: List[str] = []
    expires_at: Optional[str] = None

    # 1. Lightweight identity check: GET /me?fields=id,name
    try:
        me_resp = client.get(
            f"{graph_base}/me",
            params={"fields": "id,name", "access_token": token},
        )
        if me_resp.status_code == 200:
            me_data = me_resp.json()
            resolved_id = str(me_data.get("id", "")).strip()
            fb_name = (me_data.get("name") or "").strip() or None
            if resolved_id and not fb_id:
                fb_id = resolved_id
            fb_valid = bool(resolved_id or fb_name)
        else:
            fb_error = _extract_http_error(me_resp, secrets)
    except Exception as exc:
        fb_error = _redact_secrets(str(exc), secrets)

    # 2. Token metadata inspection: GET /debug_token
    try:
        inspect_token = f"{app_id}|{app_secret}" if (app_id and app_secret) else token
        dbg_resp = client.get(
            f"{graph_base}/debug_token",
            params={"input_token": token, "access_token": inspect_token},
        )
        if dbg_resp.status_code == 200:
            dbg_data = dbg_resp.json().get("data", {})
            if isinstance(dbg_data, dict):
                raw_scopes = dbg_data.get("scopes")
                if isinstance(raw_scopes, list):
                    scopes = [str(s) for s in raw_scopes if s]
                if "expires_at" in dbg_data:
                    expires_at = _format_unix_expiry(dbg_data.get("expires_at"))
                if dbg_data.get("is_valid") is False:
                    fb_valid = False
                    if not fb_error:
                        fb_error = "Meta /debug_token reported is_valid=false."
    except Exception:
        # /debug_token is best-effort; do not fail a valid /me check
        pass

    if fb_valid:
        fb_res = _make_result(
            configured=True,
            valid=True,
            scopes=scopes,
            expires_at=expires_at,
            account_name=fb_name or fb_id or None,
            note=f"Connected to Facebook Page {fb_name or fb_id} (Graph {graph_version}).",
            mode="live",
            status="online",
            extra={"page_id": fb_id or None},
        )
    else:
        fb_res = _make_result(
            configured=True,
            valid=False,
            scopes=scopes,
            expires_at=expires_at,
            account_name=fb_name or fb_id or None,
            note=f"Meta Graph API validation failed: {fb_error or 'invalid token'}",
            mode="invalid",
            status="invalid",
            extra={"page_id": fb_id or None},
        )

    # 3. Instagram Business Account lookup
    if not fb_valid:
        ig_res = _make_result(
            configured=True,
            valid=False,
            scopes=scopes,
            expires_at=expires_at,
            account_name=ig_id_cfg or None,
            note=f"Meta token invalid; cannot verify Instagram account ({fb_error or 'auth error'}).",
            mode="invalid",
            status="invalid",
            extra={"instagram_account_id": ig_id_cfg or None},
        )
        return fb_res, ig_res

    discovered_ig_id = ig_id_cfg
    ig_username: Optional[str] = None
    ig_lookup_err = ""

    if fb_id:
        try:
            page_resp = client.get(
                f"{graph_base}/{fb_id}",
                params={
                    "fields": "instagram_business_account{id,username},connected_instagram_account{id,username}",
                    "access_token": token,
                },
            )
            if page_resp.status_code == 200:
                body = page_resp.json()
                ig_obj = (
                    body.get("instagram_business_account")
                    or body.get("connected_instagram_account")
                    or {}
                )
                if isinstance(ig_obj, dict):
                    if ig_obj.get("id"):
                        discovered_ig_id = str(ig_obj["id"]).strip()
                    if ig_obj.get("username"):
                        ig_username = str(ig_obj["username"]).strip()
            else:
                ig_lookup_err = _extract_http_error(page_resp, secrets)
        except Exception as exc:
            ig_lookup_err = _redact_secrets(str(exc), secrets)

    # If IG ID is known (configured or discovered) without username, query /{ig_id}
    if discovered_ig_id and not ig_username:
        try:
            ig_resp = client.get(
                f"{graph_base}/{discovered_ig_id}",
                params={"fields": "id,username,name", "access_token": token},
            )
            if ig_resp.status_code == 200:
                ig_data = ig_resp.json()
                ig_username = (ig_data.get("username") or ig_data.get("name") or "").strip() or None
                if ig_data.get("id"):
                    discovered_ig_id = str(ig_data["id"]).strip()
        except Exception:
            pass

    if discovered_ig_id:
        ig_display = f"@{ig_username.lstrip('@')}" if ig_username else discovered_ig_id
        ig_res = _make_result(
            configured=True,
            valid=True,
            scopes=scopes,
            expires_at=expires_at,
            account_name=ig_display,
            note=f"Connected to Instagram Business account {ig_display} (ID: {discovered_ig_id}).",
            mode="live",
            status="online",
            extra={"instagram_account_id": discovered_ig_id},
        )
    else:
        detail = f" ({ig_lookup_err})" if ig_lookup_err else ""
        ig_res = _make_result(
            configured=bool(ig_id_cfg),
            valid=False,
            scopes=scopes,
            expires_at=expires_at,
            account_name=None,
            note=f"Meta token valid, but no linked Instagram Business Account found{detail}.",
            mode="simulated",
            status="unlinked",
            extra={"instagram_account_id": None},
        )

    return fb_res, ig_res


def _check_threads(
    env_map: Dict[str, str],
    live_ping: bool,
    client: httpx.Client,
) -> Dict[str, Any]:
    """Check Meta Threads credentials via https://graph.threads.net/v1.0/me?fields=id,username."""
    token = env_map.get("THREADS_ACCESS_TOKEN", "").strip()
    user_id = env_map.get("THREADS_USER_ID", "").strip()

    if not _is_non_placeholder(token, min_len=15):
        return _make_result(
            configured=False,
            valid=False,
            note="THREADS_ACCESS_TOKEN not set; Threads runs in simulated mode.",
            mode="simulated",
            status="unconfigured",
        )

    if not live_ping:
        return _make_result(
            configured=True,
            valid=True,
            account_name=user_id or None,
            note="THREADS_ACCESS_TOKEN present (live ping skipped).",
            mode="configured",
            status="configured",
        )

    try:
        resp = client.get(
            f"{THREADS_GRAPH_BASE}/me",
            params={"fields": "id,username", "access_token": token},
        )
        if resp.status_code == 200:
            data = resp.json()
            uid = str(data.get("id", "")).strip() or user_id
            username = (data.get("username") or "").strip()
            display = f"@{username.lstrip('@')}" if username else (uid or None)
            return _make_result(
                configured=True,
                valid=True,
                scopes=["threads_basic", "threads_content_publish"],
                expires_at=None,
                account_name=display,
                note=f"Connected to Threads {display or ''} (ID: {uid}).".strip(),
                mode="live",
                status="online",
                extra={"user_id": uid or None},
            )
        err = _extract_http_error(resp, (token,))
        return _make_result(
            configured=True,
            valid=False,
            account_name=user_id or None,
            note=f"Threads /me validation failed: {err}",
            mode="invalid",
            status="invalid",
        )
    except Exception as exc:
        return _make_result(
            configured=True,
            valid=False,
            account_name=user_id or None,
            note=f"Threads connection error: {_redact_secrets(str(exc), (token,))}",
            mode="invalid",
            status="invalid",
        )


def _check_tiktok(
    env_map: Dict[str, str],
    env_path: Optional[Path],
    live_ping: bool,
    client: httpx.Client,
) -> Dict[str, Any]:
    """Check TikTok configuration via existing is_tiktok_configured() + creator_info ping."""
    if env_path is None:
        configured = bool(is_tiktok_configured())
        persisted = load_persisted_token()
        persisted_access = str(persisted.get("access_token") or "").strip()
        if len(persisted_access) < 12 or persisted_access == "tok_123":
            persisted_access = ""
        access_token = persisted_access or env_map.get("TIKTOK_ACCESS_TOKEN", "").strip()
        refresh_token = (
            str(persisted.get("refresh_token") or "").strip()
            or env_map.get("TIKTOK_REFRESH_TOKEN", "").strip()
        )
        open_id = (
            str(persisted.get("open_id") or "").strip()
            or env_map.get("TIKTOK_OPEN_ID", "").strip()
        )
        expires_at = _format_unix_expiry(persisted.get("expires_at"))
        raw_scope = str(persisted.get("scope") or "").strip()
        scopes = [s.strip() for s in raw_scope.split(",") if s.strip()] if raw_scope else []
    else:
        client_key = env_map.get("TIKTOK_CLIENT_KEY", "").strip()
        access_token = env_map.get("TIKTOK_ACCESS_TOKEN", "").strip()
        refresh_token = env_map.get("TIKTOK_REFRESH_TOKEN", "").strip()
        open_id = env_map.get("TIKTOK_OPEN_ID", "").strip()
        configured = _is_non_placeholder(client_key, min_len=5) and (
            _is_non_placeholder(access_token, min_len=5)
            or _is_non_placeholder(refresh_token, min_len=5)
        )
        expires_at = None
        scopes = []

    if not configured:
        return _make_result(
            configured=False,
            valid=False,
            note="TikTok OAuth credentials not set; TikTok runs in simulated mode.",
            mode="simulated",
            status="unconfigured",
        )

    if not live_ping:
        return _make_result(
            configured=True,
            valid=True,
            scopes=scopes,
            expires_at=expires_at,
            account_name=open_id or None,
            note="TikTok credentials present (live ping skipped).",
            mode="configured",
            status="configured",
        )

    if not _is_non_placeholder(access_token, min_len=5):
        return _make_result(
            configured=True,
            valid=True,
            scopes=scopes or ["video.publish", "video.upload"],
            expires_at=expires_at,
            account_name=open_id or None,
            note="TikTok refresh token present; access token will rotate automatically on publish.",
            mode="live",
            status="online",
        )

    def _query_creator(tok: str) -> httpx.Response:
        return client.post(
            f"{TIKTOK_API_BASE}/post/publish/creator_info/query/",
            headers={
                "Authorization": f"Bearer {tok}",
                "Content-Type": "application/json; charset=UTF-8",
            },
            json={},
        )

    try:
        resp = _query_creator(access_token)
        if (
            env_path is None
            and _is_non_placeholder(refresh_token, min_len=5)
            and (resp.status_code == 401 or "access_token_invalid" in (resp.text or ""))
        ):
            refreshed_tok = ensure_tiktok_token(client=client, force_refresh=True)
            if refreshed_tok and _is_non_placeholder(refreshed_tok, min_len=5):
                access_token = refreshed_tok
                persisted_after = load_persisted_token()
                expires_at = _format_unix_expiry(persisted_after.get("expires_at")) or expires_at
                resp = _query_creator(access_token)
        if resp.status_code == 200:
            body = resp.json()
            err_obj = body.get("error", {}) if isinstance(body, dict) else {}
            if err_obj.get("code") == "ok":
                cdata = body.get("data", {}) if isinstance(body, dict) else {}
                username = (cdata.get("creator_username") or "").strip()
                nickname = (cdata.get("creator_nickname") or "").strip()
                privacy = cdata.get("privacy_level_options", []) or []
                display = f"@{username.lstrip('@')}" if username else (nickname or open_id or None)
                privacy_desc = ", ".join(privacy) if privacy else "SELF_ONLY"
                return _make_result(
                    configured=True,
                    valid=True,
                    scopes=scopes or ["video.publish", "video.upload"],
                    expires_at=expires_at,
                    account_name=display,
                    note=f"Connected to TikTok {display or 'creator'} (privacy: {privacy_desc}).",
                    mode="live",
                    status="online",
                )
            err_msg = _redact_secrets(
                f"{err_obj.get('code', 'ERROR')}: {err_obj.get('message', '')}".strip(": "),
                (access_token, refresh_token),
            )
            return _make_result(
                configured=True,
                valid=False,
                scopes=scopes,
                expires_at=expires_at,
                account_name=open_id or None,
                note=f"TikTok creator_info rejected token: {err_msg}",
                mode="invalid",
                status="invalid",
            )
        err = _extract_http_error(resp, (access_token, refresh_token))
        return _make_result(
            configured=True,
            valid=False,
            scopes=scopes,
            expires_at=expires_at,
            account_name=open_id or None,
            note=f"TikTok creator_info failed: {err}",
            mode="invalid",
            status="invalid",
        )
    except Exception as exc:
        return _make_result(
            configured=True,
            valid=False,
            scopes=scopes,
            expires_at=expires_at,
            account_name=open_id or None,
            note=f"TikTok connection error: {_redact_secrets(str(exc), (access_token, refresh_token))}",
            mode="invalid",
            status="invalid",
        )


def _build_x_auth_headers(
    method: str,
    url: str,
    env_map: Dict[str, str],
    params: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Build OAuth 1.0a or Bearer Authorization headers for X API v2 requests."""
    api_key = env_map.get("X_API_KEY", "").strip()
    api_secret = env_map.get("X_API_SECRET", "").strip()
    access_token = env_map.get("X_ACCESS_TOKEN", "").strip()
    access_token_secret = env_map.get("X_ACCESS_TOKEN_SECRET", "").strip()
    bearer = env_map.get("X_BEARER_TOKEN", "").strip()

    has_oauth1 = (
        _is_non_placeholder(api_key, min_len=10)
        and _is_non_placeholder(api_secret, min_len=20)
        and _is_non_placeholder(access_token, min_len=20)
        and _is_non_placeholder(access_token_secret, min_len=20)
    )
    if has_oauth1:
        return {
            "Authorization": build_oauth1_header(
                method=method,
                url=url,
                params=params,
                api_key=api_key,
                api_secret=api_secret,
                token=access_token,
                token_secret=access_token_secret,
            )
        }
    return {"Authorization": f"Bearer {bearer}"}


def _check_x(
    env_map: Dict[str, str],
    live_ping: bool,
    client: httpx.Client,
) -> Dict[str, Any]:
    """
    Check X API v2 credentials via `/2/users/me` and auto-detect whether mention-reading
    is permitted vs publish-only Free tier (`read_mentions_supported: bool`).
    """
    api_key = env_map.get("X_API_KEY", "").strip()
    api_secret = env_map.get("X_API_SECRET", "").strip()
    access_token = env_map.get("X_ACCESS_TOKEN", "").strip()
    access_token_secret = env_map.get("X_ACCESS_TOKEN_SECRET", "").strip()
    bearer = env_map.get("X_BEARER_TOKEN", "").strip()
    username_cfg = env_map.get("X_USERNAME", "").strip().lstrip("@")

    has_oauth1 = (
        _is_non_placeholder(api_key, min_len=10)
        and _is_non_placeholder(api_secret, min_len=20)
        and _is_non_placeholder(access_token, min_len=20)
        and _is_non_placeholder(access_token_secret, min_len=20)
    )
    has_bearer = _is_non_placeholder(bearer, min_len=20)
    configured = has_oauth1 or has_bearer

    if not configured:
        return _make_result(
            configured=False,
            valid=False,
            note="X API credentials not set; X runs in simulated mode.",
            mode="simulated",
            status="unconfigured",
            extra={"read_mentions_supported": False},
        )

    if not live_ping:
        return _make_result(
            configured=True,
            valid=True,
            account_name=f"@{username_cfg}" if username_cfg else None,
            note="X credentials present (live ping skipped).",
            mode="configured",
            status="configured",
            extra={"read_mentions_supported": False},
        )

    secrets = (api_key, api_secret, access_token, access_token_secret, bearer)
    me_url = f"{X_API_BASE}/users/me"

    try:
        me_headers = _build_x_auth_headers("GET", me_url, env_map)
        me_resp = client.get(me_url, headers=me_headers)
        if me_resp.status_code != 200:
            err = _extract_http_error(me_resp, secrets)
            return _make_result(
                configured=True,
                valid=False,
                account_name=f"@{username_cfg}" if username_cfg else None,
                note=f"X /2/users/me validation failed: {err}",
                mode="invalid",
                status="invalid",
                extra={"read_mentions_supported": False},
            )

        me_body = me_resp.json()
        data = me_body.get("data", {}) if isinstance(me_body, dict) else {}
        user_id = str(data.get("id", "")).strip()
        username = (data.get("username") or username_cfg).strip().lstrip("@")
        display = f"@{username}" if username else (user_id or None)
    except Exception as exc:
        return _make_result(
            configured=True,
            valid=False,
            account_name=f"@{username_cfg}" if username_cfg else None,
            note=f"X connection error: {_redact_secrets(str(exc), secrets)}",
            mode="invalid",
            status="invalid",
            extra={"read_mentions_supported": False},
        )

    # Probe mention-reading permission cleanly without failing the X connection.
    read_mentions_supported = False
    mode = "publish_only"
    scopes = ["tweet.write", "users.read"]
    note = f"Connected to X {display or ''} (Free tier / publish-only: mention reading disabled).".strip()

    if user_id:
        mentions_url = f"{X_API_BASE}/users/{user_id}/mentions"
        mentions_params = {"max_results": "5"}
        try:
            m_headers = _build_x_auth_headers("GET", mentions_url, env_map, params=mentions_params)
            m_resp = client.get(mentions_url, params=mentions_params, headers=m_headers)
            if m_resp.status_code == 200:
                read_mentions_supported = True
                mode = "live"
                scopes = ["tweet.read", "tweet.write", "users.read"]
                note = f"Connected to X {display or ''} (publish + mention reading enabled).".strip()
            elif m_resp.status_code in (401, 402, 403):
                read_mentions_supported = False
                mode = "publish_only"
                scopes = ["tweet.write", "users.read"]
                note = (
                    f"Connected to X {display or ''} "
                    f"(Free tier / publish-only: mentions HTTP {m_resp.status_code})."
                ).strip()
            else:
                read_mentions_supported = False
                mode = "publish_only"
                note = (
                    f"Connected to X {display or ''} "
                    f"(publish ready; mentions probe returned HTTP {m_resp.status_code})."
                ).strip()
        except Exception:
            read_mentions_supported = False
            mode = "publish_only"
            note = (
                f"Connected to X {display or ''} "
                "(publish ready; mentions probe could not be confirmed)."
            ).strip()

    return _make_result(
        configured=True,
        valid=True,
        scopes=scopes,
        expires_at=None,
        account_name=display,
        note=note,
        mode=mode,
        status="online",
        extra={
            "read_mentions_supported": read_mentions_supported,
            "user_id": user_id or None,
        },
    )


def _check_telegram(
    env_map: Dict[str, str],
    live_ping: bool,
    client: httpx.Client,
) -> Dict[str, Any]:
    """Check Telegram Bot token via /getMe."""
    token = env_map.get("TELEGRAM_BOT_TOKEN", "").strip()
    channel_id = env_map.get("TELEGRAM_CHANNEL_ID", "").strip()

    if not _is_non_placeholder(token, min_len=15):
        return _make_result(
            configured=False,
            valid=False,
            note="TELEGRAM_BOT_TOKEN not set; Telegram mirror/approval gate offline.",
            mode="offline",
            status="unconfigured",
        )

    if not live_ping:
        return _make_result(
            configured=True,
            valid=True,
            account_name=channel_id or None,
            note="TELEGRAM_BOT_TOKEN present (live ping skipped).",
            mode="configured",
            status="configured",
        )

    try:
        resp = client.get(f"{TELEGRAM_API_BASE}/bot{token}/getMe")
        if resp.status_code == 200:
            body = resp.json()
            if isinstance(body, dict) and body.get("ok") is True:
                bot = body.get("result", {}) or {}
                username = (bot.get("username") or "").strip()
                first_name = (bot.get("first_name") or "").strip()
                display = f"@{username.lstrip('@')}" if username else (first_name or "telegram_bot")
                extra_chan = f" (channel: {channel_id})" if channel_id else ""
                return _make_result(
                    configured=True,
                    valid=True,
                    scopes=["bot"],
                    expires_at="never",
                    account_name=display,
                    note=f"Connected to Telegram bot {display}{extra_chan}.",
                    mode="live",
                    status="online",
                )
        err = _extract_http_error(resp, (token,))
        return _make_result(
            configured=True,
            valid=False,
            note=f"Telegram /getMe failed: {err}",
            mode="invalid",
            status="invalid",
        )
    except Exception as exc:
        return _make_result(
            configured=True,
            valid=False,
            note=f"Telegram connection error: {_redact_secrets(str(exc), (token,))}",
            mode="invalid",
            status="invalid",
        )


def _check_youtube(env_map: Dict[str, str], live_ping: bool, client: httpx.Client) -> Dict[str, Any]:
    """YouTube Shorts: refresh-token OAuth; optional live ping resolves the channel title."""
    keys = ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN")
    if not all(_is_non_placeholder(env_map.get(k, "").strip(), min_len=8) for k in keys):
        return _make_result(configured=False, valid=False, scopes=[], note=(
            "YouTube not configured: set YOUTUBE_CLIENT_ID/SECRET, then run `python manage.py youtube-auth`."),
            mode="simulated", status="offline")
    if not live_ping:
        return _make_result(configured=True, valid=True, scopes=["youtube.upload"],
                            note="YouTube credentials present (not pinged).", mode="live", status="configured")
    try:
        tok = client.post("https://oauth2.googleapis.com/token", data={
            "client_id": env_map["YOUTUBE_CLIENT_ID"], "client_secret": env_map["YOUTUBE_CLIENT_SECRET"],
            "refresh_token": env_map["YOUTUBE_REFRESH_TOKEN"], "grant_type": "refresh_token"})
        if tok.status_code != 200:
            return _make_result(configured=True, valid=False, scopes=[], mode="live", status="auth_error",
                                note=f"YouTube token refresh failed (HTTP {tok.status_code}); re-run youtube-auth.")
        access = tok.json().get("access_token", "")
        ch = client.get("https://www.googleapis.com/youtube/v3/channels",
                        params={"part": "snippet", "mine": "true"}, headers={"Authorization": f"Bearer {access}"})
        items = ch.json().get("items", []) if ch.status_code == 200 else []
        title = items[0]["snippet"]["title"] if items else None
        return _make_result(configured=True, valid=bool(title), scopes=tok.json().get("scope", "").split(),
                            account_name=title, mode="live", status="online" if title else "no_channel",
                            note="YouTube Shorts ready." if title else "Token works but no YouTube channel found.")
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        return _make_result(configured=True, valid=False, scopes=[], mode="live", status="error",
                            note=f"YouTube check error: {str(exc)[:100]}")


def _check_gemini(env_map: Dict[str, str]) -> Dict[str, Any]:
    """Check GEMINI_API_KEY configuration."""
    api_key = env_map.get("GEMINI_API_KEY", "").strip()
    model = env_map.get("DIRECTOR_MODEL", "").strip() or "gemini"
    if _is_non_placeholder(api_key, min_len=15):
        return _make_result(
            configured=True,
            valid=True,
            scopes=["genai"],
            expires_at=None,
            account_name=model,
            note="GEMINI_API_KEY configured (AI Director & QA enabled).",
            mode="live",
            status="online",
        )
    return _make_result(
        configured=False,
        valid=False,
        scopes=[],
        expires_at=None,
        account_name=None,
        note="GEMINI_API_KEY not set; falling back to heuristic curator.",
        mode="heuristic",
        status="optional_offline",
    )


def _check_agent_reach() -> Dict[str, Any]:
    """Check agent-reach CLI availability via PATH or ~/.local/bin/agent-reach."""
    binary = shutil.which("agent-reach")
    if not binary:
        candidate = Path.home() / ".local" / "bin" / "agent-reach"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            binary = str(candidate)

    if binary:
        return _make_result(
            configured=True,
            valid=True,
            scopes=["web", "github"],
            expires_at=None,
            account_name=binary,
            note="agent-reach CLI available (Tier-A web/github channels).",
            mode="local_cli",
            status="online",
        )

    return _make_result(
        configured=False,
        valid=False,
        scopes=[],
        expires_at=None,
        account_name=None,
        note="agent-reach CLI not installed (optional; standard RSS/HTTP discovery active).",
        mode="optional_offline",
        status="optional_offline",
    )


def _check_freevideo(
    env_map: Dict[str, str],
    live_ping: bool,
    client: httpx.Client,
) -> Dict[str, Any]:
    """Check optional FreeVideo server configuration (FREEVIDEO_URL + FREEVIDEO_TOKEN)."""
    url = env_map.get("FREEVIDEO_URL", "").strip()
    token = env_map.get("FREEVIDEO_TOKEN", "").strip()

    if not _is_non_placeholder(url, min_len=8):
        return _make_result(
            configured=False,
            valid=False,
            scopes=[],
            expires_at=None,
            account_name=None,
            note="Optional FreeVideo GPU offline; using local multi-scene fallback.",
            mode="optional_offline",
            status="optional_offline",
        )

    has_token = _is_non_placeholder(token, min_len=1)
    if not live_ping:
        return _make_result(
            configured=True,
            valid=True,
            scopes=["video.generate"],
            expires_at=None,
            account_name=url,
            note="FREEVIDEO_URL configured (live ping skipped; local multi-scene fallback ready).",
            mode="configured",
            status="configured",
        )

    headers: Dict[str, str] = {}
    if has_token:
        headers["Authorization"] = f"Bearer {token}"

    health_url = f"{url.rstrip('/')}/freevideo/agent/v1"
    try:
        resp = client.get(health_url, headers=headers)
        if resp.status_code == 200:
            auth_desc = "bearer auth" if has_token else "no token"
            return _make_result(
                configured=True,
                valid=True,
                scopes=["video.generate"],
                expires_at=None,
                account_name=url,
                note=f"FreeVideo remote server reachable ({auth_desc}).",
                mode="live",
                status="online",
            )
        err = _extract_http_error(resp, (token,))
        return _make_result(
            configured=True,
            valid=False,
            scopes=[],
            expires_at=None,
            account_name=url,
            note=f"FreeVideo server unreachable ({err}); using local multi-scene fallback.",
            mode="optional_offline",
            status="optional_offline",
        )
    except Exception as exc:
        err = _redact_secrets(str(exc), (token,))
        return _make_result(
            configured=True,
            valid=False,
            scopes=[],
            expires_at=None,
            account_name=url,
            note=f"FreeVideo server unreachable ({err}); using local multi-scene fallback.",
            mode="optional_offline",
            status="optional_offline",
        )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def check_all(
    env_path: Optional[Path] = None,
    live_ping: bool = True,
    client: Optional[httpx.Client] = None,
) -> Dict[str, Dict[str, Any]]:
    """
    Check all supported platforms and optional integrations:
    `facebook`, `instagram`, `threads`, `tiktok`, `x`, `telegram`,
    `gemini`, `agent_reach`, `freevideo`.

    Each entry contains `{configured, valid, scopes, expires_at, account_name, note, mode}`
    plus `status` (and `read_mentions_supported: bool` on `x`).
    """
    env_map = _load_env_map(env_path)

    owns_client = client is None
    http_client = client if client is not None else httpx.Client(timeout=10.0)
    try:
        fb_res, ig_res = _check_meta_platforms(env_map, live_ping, http_client)
        threads_res = _check_threads(env_map, live_ping, http_client)
        tiktok_res = _check_tiktok(env_map, env_path, live_ping, http_client)
        x_res = _check_x(env_map, live_ping, http_client)
        youtube_res = _check_youtube(env_map, live_ping, http_client)
        telegram_res = _check_telegram(env_map, live_ping, http_client)
        gemini_res = _check_gemini(env_map)
        agent_reach_res = _check_agent_reach()
        freevideo_res = _check_freevideo(env_map, live_ping, http_client)
    finally:
        if owns_client:
            http_client.close()

    return {
        "facebook": fb_res,
        "instagram": ig_res,
        "threads": threads_res,
        "tiktok": tiktok_res,
        "x": x_res,
        "youtube": youtube_res,
        "telegram": telegram_res,
        "gemini": gemini_res,
        "agent_reach": agent_reach_res,
        "freevideo": freevideo_res,
    }


def exchange_meta_long_lived_page_token(
    user_token: str,
    app_id: str,
    app_secret: str,
    page_id: Optional[str] = None,
    graph_version: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """
    Exchange a short-lived Meta User Access Token for a long-lived Page Access Token
    and auto-discover `META_PAGE_ID` and `META_INSTAGRAM_ACCOUNT_ID`
    (`/{page_id}?fields=instagram_business_account`).
    """
    clean_user_token = (user_token or "").strip()
    clean_app_id = (app_id or "").strip()
    clean_app_secret = (app_secret or "").strip()
    target_page_id = (page_id or "").strip() or None

    if not clean_user_token or not clean_app_id or not clean_app_secret:
        raise ValueError("user_token, app_id, and app_secret must all be non-empty.")

    version = (
        (graph_version or "").strip()
        or os.getenv("META_GRAPH_VERSION", "").strip()
        or DEFAULT_META_GRAPH_VERSION
    )
    graph_base = f"https://graph.facebook.com/{version}"
    secrets_to_redact = [clean_user_token, clean_app_secret]

    owns_client = client is None
    http_client = client if client is not None else httpx.Client(timeout=15.0)
    try:
        # Step 1: Exchange short-lived user token for ~60-day long-lived user token
        oauth_resp = http_client.get(
            f"{graph_base}/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": clean_app_id,
                "client_secret": clean_app_secret,
                "fb_exchange_token": clean_user_token,
            },
        )
        if oauth_resp.status_code != 200:
            return {
                "ok": False,
                "error": f"Long-lived user token exchange failed: {_extract_http_error(oauth_resp, secrets_to_redact)}",
                "page_access_token": None,
                "page_id": None,
                "page_name": None,
                "instagram_account_id": None,
                "instagram_username": None,
                "expires_at": None,
                "env_updates": {},
            }

        oauth_data = oauth_resp.json()
        long_lived_user_token = (oauth_data.get("access_token") or "").strip()
        user_expires_in = oauth_data.get("expires_in")
        if not long_lived_user_token:
            return {
                "ok": False,
                "error": "Meta /oauth/access_token response did not contain access_token.",
                "page_access_token": None,
                "page_id": None,
                "page_name": None,
                "instagram_account_id": None,
                "instagram_username": None,
                "expires_at": None,
                "env_updates": {},
            }
        secrets_to_redact.append(long_lived_user_token)

        # Step 2: Obtain permanent Page Access Token & resolve META_PAGE_ID
        page_token: Optional[str] = None
        resolved_page_id: Optional[str] = target_page_id
        page_name: Optional[str] = None

        if target_page_id:
            direct_resp = http_client.get(
                f"{graph_base}/{target_page_id}",
                params={
                    "fields": "id,name,access_token",
                    "access_token": long_lived_user_token,
                },
            )
            if direct_resp.status_code == 200:
                d_data = direct_resp.json()
                if d_data.get("access_token"):
                    page_token = str(d_data["access_token"]).strip()
                    resolved_page_id = str(d_data.get("id", target_page_id)).strip()
                    page_name = (d_data.get("name") or "").strip() or None

        if not page_token:
            acc_resp = http_client.get(
                f"{graph_base}/me/accounts",
                params={
                    "fields": "id,name,access_token",
                    "access_token": long_lived_user_token,
                },
            )
            if acc_resp.status_code != 200:
                return {
                    "ok": False,
                    "error": f"Fetching /me/accounts failed: {_extract_http_error(acc_resp, secrets_to_redact)}",
                    "page_access_token": None,
                    "page_id": None,
                    "page_name": None,
                    "instagram_account_id": None,
                    "instagram_username": None,
                    "expires_at": None,
                    "env_updates": {},
                }

            accounts = acc_resp.json().get("data", [])
            if not accounts:
                return {
                    "ok": False,
                    "error": "No managed Facebook Pages found under /me/accounts.",
                    "page_access_token": None,
                    "page_id": None,
                    "page_name": None,
                    "instagram_account_id": None,
                    "instagram_username": None,
                    "expires_at": None,
                    "env_updates": {},
                }

            chosen = None
            if target_page_id:
                chosen = next(
                    (a for a in accounts if str(a.get("id", "")).strip() == target_page_id),
                    None,
                )
            if chosen is None:
                chosen = accounts[0]

            page_token = (chosen.get("access_token") or "").strip() or None
            resolved_page_id = str(chosen.get("id", "")).strip() or resolved_page_id
            page_name = (chosen.get("name") or "").strip() or None

        if not page_token or not resolved_page_id:
            return {
                "ok": False,
                "error": "Could not obtain Page Access Token from Meta Graph API.",
                "page_access_token": None,
                "page_id": resolved_page_id,
                "page_name": page_name,
                "instagram_account_id": None,
                "instagram_username": None,
                "expires_at": None,
                "env_updates": {},
            }
        secrets_to_redact.append(page_token)

        # Step 3: Auto-discover linked Instagram Business Account via /{page_id}?fields=instagram_business_account
        ig_account_id: Optional[str] = None
        ig_username: Optional[str] = None
        ig_resp = http_client.get(
            f"{graph_base}/{resolved_page_id}",
            params={
                "fields": "instagram_business_account",
                "access_token": page_token,
            },
        )
        if ig_resp.status_code == 200:
            ig_body = ig_resp.json()
            ig_obj = (
                ig_body.get("instagram_business_account")
                or ig_body.get("connected_instagram_account")
                or {}
            )
            if isinstance(ig_obj, dict) and ig_obj.get("id"):
                ig_account_id = str(ig_obj["id"]).strip()
                ig_username = (ig_obj.get("username") or "").strip() or None

        env_updates: Dict[str, str] = {
            "META_PAGE_ACCESS_TOKEN": page_token,
            "META_PAGE_ID": resolved_page_id,
        }
        if ig_account_id:
            env_updates["META_INSTAGRAM_ACCOUNT_ID"] = ig_account_id

        logger.info(
            "Exchanged Meta long-lived Page token for page_id=%s (ig_discovered=%s)",
            resolved_page_id,
            bool(ig_account_id),
        )

        return {
            "ok": True,
            "page_access_token": page_token,
            "page_id": resolved_page_id,
            "page_name": page_name,
            "instagram_account_id": ig_account_id,
            "instagram_username": ig_username,
            "expires_at": "never",
            "user_token_expires_in": user_expires_in,
            "graph_version": version,
            "env_updates": env_updates,
        }
    except Exception as exc:
        return {
            "ok": False,
            "error": f"Meta token exchange error: {_redact_secrets(str(exc), secrets_to_redact)}",
            "page_access_token": None,
            "page_id": None,
            "page_name": None,
            "instagram_account_id": None,
            "instagram_username": None,
            "expires_at": None,
            "env_updates": {},
        }
    finally:
        if owns_client:
            http_client.close()


def _format_env_value(value: str) -> str:
    """Format an env value safely for `.env` files while keeping simple tokens unquoted."""
    if any(ch in value for ch in ("\n", "\r")):
        raise ValueError("Environment variable values must not contain newline characters.")
    if value == "":
        return ""
    if any(ch in value for ch in (" ", "\t", "#", '"', "'")):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def _write_secure_file(path: Path, content: str) -> None:
    """Write content atomically to `path` with strict 0o600 permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def update_env_atomic(
    updates: Dict[str, str],
    env_path: Optional[Path] = None,
) -> Path:
    """
    Atomically update `.env` keys while preserving all comments and untouched keys.

    - Validates key names and rejects multiline values.
    - Backs up existing `.env` to `.env.bak` with permissions `0o600`.
    - Writes updated `.env` via atomic rename with permissions `0o600`.
    - NEVER prints or logs secret values.
    """
    target = Path(env_path) if env_path is not None else DEFAULT_ENV_PATH
    target.parent.mkdir(parents=True, exist_ok=True)

    normalized: Dict[str, str] = {}
    for key, raw_val in updates.items():
        clean_key = str(key).strip()
        if not _ENV_KEY_RE.match(clean_key):
            raise ValueError(f"Invalid environment variable name: {clean_key!r}")
        if raw_val is None:
            continue
        clean_val = str(raw_val).strip()
        if "\n" in clean_val or "\r" in clean_val:
            raise ValueError(f"Value for {clean_key} must not contain newline characters.")
        normalized[clean_key] = _format_env_value(clean_val)

    existing_content = ""
    if target.exists():
        existing_content = target.read_text(encoding="utf-8")
        backup_path = target.parent / f"{target.name}.bak"
        _write_secure_file(backup_path, existing_content)

    existing_lines = existing_content.splitlines(keepends=True) if existing_content else []
    new_lines: List[str] = []
    written_keys: set[str] = set()

    for line in existing_lines:
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            new_lines.append(line)
            continue

        lhs, _ = stripped.split("=", 1)
        leading_ws = line[: len(line) - len(stripped)]
        export_prefix = ""
        key_candidate = lhs.strip()
        if key_candidate.startswith("export "):
            export_prefix = "export "
            key_candidate = key_candidate[len("export ") :].strip()

        if key_candidate in normalized:
            if key_candidate not in written_keys:
                new_lines.append(
                    f"{leading_ws}{export_prefix}{key_candidate}={normalized[key_candidate]}\n"
                )
                written_keys.add(key_candidate)
            # Drop duplicate occurrences of the same updated key
            continue

        new_lines.append(line)

    remaining = [k for k in normalized if k not in written_keys]
    if remaining:
        if new_lines and not new_lines[-1].endswith("\n"):
            new_lines[-1] = new_lines[-1] + "\n"
        for key in remaining:
            new_lines.append(f"{key}={normalized[key]}\n")

    final_content = "".join(new_lines)
    _write_secure_file(target, final_content)

    logger.info(
        "Atomically updated %d key(s) in %s (%s)",
        len(normalized),
        target.name,
        ", ".join(normalized.keys()) if normalized else "no changes",
    )
    return target


def _status_label(entry: Dict[str, Any]) -> str:
    """Derive a concise ASCII status badge for `format_status_table`."""
    status = str(entry.get("status") or "").lower()
    mode = str(entry.get("mode") or "").lower()
    if status == "optional_offline" or mode == "optional_offline":
        return "OPTIONAL_OFFLINE"
    if not entry.get("configured"):
        return "UNCONFIGURED"
    if entry.get("valid"):
        if mode == "configured":
            return "CONFIGURED"
        if mode == "publish_only":
            return "OK (PUBLISH_ONLY)"
        return "OK"
    return "INVALID"


def format_status_table(results: Dict[str, Dict[str, Any]]) -> str:
    """Render a clean ASCII/terminal status table for `manage.py connect --check` and `doctor`."""
    headers = ("Platform", "Status", "Mode", "Account", "Expires", "Notes")
    ordered_keys = [k for k in SUPPORTED_PLATFORMS if k in results] + [
        k for k in results if k not in SUPPORTED_PLATFORMS
    ]

    rows: List[Tuple[str, str, str, str, str, str]] = []
    live_ready = 0
    optional_offline = 0

    for platform in ordered_keys:
        entry = results.get(platform, {}) or {}
        status = _status_label(entry)
        mode = str(entry.get("mode") or "-")
        account = str(entry.get("account_name") or "-")
        expires = str(entry.get("expires_at") or "-")
        note = str(entry.get("note") or "-")
        if len(note) > 76:
            note = note[:73] + "..."

        if entry.get("configured") and entry.get("valid"):
            live_ready += 1
        if status == "OPTIONAL_OFFLINE":
            optional_offline += 1

        rows.append((platform, status, mode, account, expires, note))

    widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    def _sep(char: str = "-") -> str:
        return "+" + "+".join(char * (w + 2) for w in widths) + "+"

    def _fmt(cols: Tuple[str, ...]) -> str:
        return "| " + " | ".join(col.ljust(widths[i]) for i, col in enumerate(cols)) + " |"

    lines = [
        _sep("="),
        _fmt(headers),
        _sep("="),
    ]
    for row in rows:
        lines.append(_fmt(row))
    lines.append(_sep("-"))
    lines.append(
        f"Summary: {live_ready}/{len(rows)} ready | "
        f"Optional offline: {optional_offline}"
    )
    return "\n".join(lines)


def interactive_setup(
    platform: Optional[str] = None,
    env_path: Optional[Path] = None,
    input_fn: Optional[Callable[[str], str]] = None,
    secret_fn: Optional[Callable[[str], str]] = None,
    output_fn: Optional[Callable[[str], None]] = None,
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """
    Interactive CLI wizard for connecting supported platforms.

    - Uses `getpass.getpass` for all secret prompts.
    - Runs `exchange_meta_long_lived_page_token()` when Meta token exchange is chosen.
    - Persists credentials atomically via `update_env_atomic()` (0o600 + `.env.bak`).
    - Runs live validation via `check_all()` and prints a formatted status table.
    """
    prompt_input = input_fn or builtins.input
    prompt_secret = secret_fn or getpass.getpass
    emit = output_fn or print

    target_env = Path(env_path) if env_path is not None else DEFAULT_ENV_PATH

    menu_choices = {
        "1": "meta",
        "2": "threads",
        "3": "tiktok",
        "4": "x",
        "5": "telegram",
        "6": "gemini",
        "7": "freevideo",
        "8": "agent_reach",
    }

    selected = (platform or "").strip().lower()
    if not selected:
        emit("\nAI Tech Broadcaster — Platform Connection Wizard")
        emit("  1) Meta (Facebook Page + Instagram Business)")
        emit("  2) Threads")
        emit("  3) TikTok")
        emit("  4) X (Twitter)")
        emit("  5) Telegram")
        emit("  6) Gemini API")
        emit("  7) FreeVideo (optional remote GPU)")
        emit("  8) Agent-Reach (optional local CLI check)")
        choice = prompt_input("Select platform [1-8 or name, q to quit]: ").strip().lower()
        if choice in ("", "q", "quit", "exit"):
            return {
                "ok": False,
                "cancelled": True,
                "platform": None,
                "updated_keys": [],
                "validation": {},
            }
        selected = menu_choices.get(choice, choice)

    if selected in ("facebook", "instagram", "meta"):
        normalized = "meta"
    elif selected in ("threads", "tiktok", "x", "telegram", "gemini", "freevideo", "agent_reach"):
        normalized = selected
    else:
        msg = (
            f"Unsupported platform '{selected}'. "
            f"Supported: meta (facebook/instagram), threads, tiktok, x, telegram, gemini, freevideo, agent_reach."
        )
        emit(msg)
        return {
            "ok": False,
            "platform": selected,
            "updated_keys": [],
            "validation": {},
            "error": msg,
        }

    updates: Dict[str, str] = {}
    exchange_result: Optional[Dict[str, Any]] = None

    if normalized == "meta":
        default_page_id = _load_env_map(target_env).get("META_PAGE_ID", "").strip()
        page_prompt_suffix = f" [default: {default_page_id}]" if default_page_id else " (optional, Enter to auto-discover)"
        emit("\n[Meta Setup — Facebook Page & Instagram Business]")
        emit("  1) Open: https://developers.facebook.com/tools/explorer/")
        emit("  2) Select your App and grant: pages_show_list, pages_read_engagement, pages_manage_posts,")
        emit("     pages_manage_engagement, instagram_basic, instagram_content_publish, instagram_manage_comments")
        emit("  3) Click 'Generate Access Token' -> keep User Token (Y below) or pick Page Access Token (n below)")
        use_exchange = (
            prompt_input("Exchange a short-lived User Token for a permanent Page Token? [Y/n]: ")
            .strip()
            .lower()
        )
        if use_exchange in ("", "y", "yes"):
            app_id = prompt_input("Meta App ID: ").strip()
            app_secret = prompt_secret("Meta App Secret (hidden): ").strip()
            user_token = prompt_secret("Short-lived Meta User Access Token (hidden): ").strip()
            page_id = prompt_input(f"Meta Page ID{page_prompt_suffix}: ").strip() or default_page_id or None
            if not (app_id and app_secret and user_token):
                msg = "Meta token exchange requires App ID, App Secret, and User Access Token."
                emit(msg)
                return {
                    "ok": False,
                    "platform": normalized,
                    "updated_keys": [],
                    "validation": {},
                    "error": msg,
                }
            exchange_result = exchange_meta_long_lived_page_token(
                user_token=user_token,
                app_id=app_id,
                app_secret=app_secret,
                page_id=page_id,
                client=client,
            )
            if not exchange_result.get("ok"):
                err = str(exchange_result.get("error") or "Meta token exchange failed.")
                emit(f"Exchange failed: {err}")
                return {
                    "ok": False,
                    "platform": normalized,
                    "updated_keys": [],
                    "validation": {},
                    "error": err,
                }
            updates.update(exchange_result.get("env_updates", {}))
            emit(
                f"Discovered Page ID: {exchange_result.get('page_id')} | "
                f"Instagram Account ID: {exchange_result.get('instagram_account_id') or 'not linked'}"
            )
        else:
            page_token = prompt_secret("Meta Page Access Token (hidden): ").strip()
            page_id = prompt_input(f"Meta Page ID{page_prompt_suffix}: ").strip() or default_page_id
            ig_id = prompt_input("Meta Instagram Business Account ID (optional): ").strip()
            if page_token:
                updates["META_PAGE_ACCESS_TOKEN"] = page_token
            if page_id:
                updates["META_PAGE_ID"] = page_id
            if ig_id:
                updates["META_INSTAGRAM_ACCOUNT_ID"] = ig_id

    elif normalized == "threads":
        emit("\n[Threads Setup]")
        token = prompt_secret("Threads Access Token (hidden): ").strip()
        uid = prompt_input("Threads User ID (optional, auto-discovered on verify): ").strip()
        if token:
            updates["THREADS_ACCESS_TOKEN"] = token
        if uid:
            updates["THREADS_USER_ID"] = uid

    elif normalized == "tiktok":
        emit("\n[TikTok Content Posting API v2 Setup]")
        client_key = prompt_input("TikTok Client Key: ").strip()
        client_secret = prompt_secret("TikTok Client Secret (hidden): ").strip()
        access_token = prompt_secret("TikTok Access Token (hidden, optional): ").strip()
        refresh_token = prompt_secret("TikTok Refresh Token (hidden, optional): ").strip()
        open_id = prompt_input("TikTok Open ID (optional): ").strip()
        if client_key:
            updates["TIKTOK_CLIENT_KEY"] = client_key
        if client_secret:
            updates["TIKTOK_CLIENT_SECRET"] = client_secret
        if access_token:
            updates["TIKTOK_ACCESS_TOKEN"] = access_token
        if refresh_token:
            updates["TIKTOK_REFRESH_TOKEN"] = refresh_token
        if open_id:
            updates["TIKTOK_OPEN_ID"] = open_id

    elif normalized == "x":
        emit("\n[X API v2 Setup]")
        api_key = prompt_secret("X API Key / Consumer Key (hidden, Enter to skip): ").strip()
        if api_key:
            api_secret = prompt_secret("X API Secret (hidden): ").strip()
            access_token = prompt_secret("X Access Token (hidden): ").strip()
            access_token_secret = prompt_secret("X Access Token Secret (hidden): ").strip()
            updates["X_API_KEY"] = api_key
            if api_secret:
                updates["X_API_SECRET"] = api_secret
            if access_token:
                updates["X_ACCESS_TOKEN"] = access_token
            if access_token_secret:
                updates["X_ACCESS_TOKEN_SECRET"] = access_token_secret
        bearer = prompt_secret("X Bearer Token (hidden, optional): ").strip()
        username = prompt_input("X Username without @ (optional): ").strip().lstrip("@")
        if bearer:
            updates["X_BEARER_TOKEN"] = bearer
        if username:
            updates["X_USERNAME"] = username

    elif normalized == "telegram":
        emit("\n[Telegram Bot Setup]")
        bot_token = prompt_secret("Telegram Bot Token (hidden): ").strip()
        chat_id = prompt_input("Telegram Admin Chat ID (optional): ").strip()
        channel_id = prompt_input("Telegram Channel ID or @handle (optional): ").strip()
        if bot_token:
            updates["TELEGRAM_BOT_TOKEN"] = bot_token
        if chat_id:
            updates["TELEGRAM_CHAT_ID"] = chat_id
        if channel_id:
            updates["TELEGRAM_CHANNEL_ID"] = channel_id

    elif normalized == "gemini":
        emit("\n[Gemini API Setup]")
        api_key = prompt_secret("Gemini API Key (hidden): ").strip()
        if api_key:
            updates["GEMINI_API_KEY"] = api_key

    elif normalized == "freevideo":
        emit("\n[FreeVideo Optional Remote GPU Setup]")
        url = prompt_input("FreeVideo Server URL (leave blank to stay offline): ").strip()
        token = prompt_secret("FreeVideo Bearer Token (hidden, optional): ").strip()
        updates["FREEVIDEO_URL"] = url
        if token or not url:
            updates["FREEVIDEO_TOKEN"] = token

    elif normalized == "agent_reach":
        emit("\n[Agent-Reach Local CLI Status]")

    written_path = target_env
    if updates:
        written_path = update_env_atomic(updates, env_path=target_env)
        emit(f"Saved {len(updates)} key(s) to {written_path} (chmod 600): {', '.join(updates.keys())}")

    all_status = check_all(env_path=written_path, live_ping=True, client=client)
    relevant_keys = ("facebook", "instagram") if normalized == "meta" else (normalized,)

    # Persist auto-discovered IDs if verified live
    auto_updates: Dict[str, str] = {}
    if normalized == "threads" and not updates.get("THREADS_USER_ID"):
        discovered_uid = all_status["threads"].get("user_id")
        if discovered_uid:
            auto_updates["THREADS_USER_ID"] = str(discovered_uid)
    if normalized == "meta" and not updates.get("META_INSTAGRAM_ACCOUNT_ID"):
        discovered_ig = all_status["instagram"].get("instagram_account_id")
        if discovered_ig:
            auto_updates["META_INSTAGRAM_ACCOUNT_ID"] = str(discovered_ig)
    if auto_updates:
        update_env_atomic(auto_updates, env_path=written_path)
        updates.update(auto_updates)

    subset = {k: all_status[k] for k in relevant_keys}
    table = format_status_table(subset)
    emit(table)

    # Consider overall setup successful if the primary platform validated (or optional_offline for FreeVideo blank)
    if normalized == "freevideo" and not updates.get("FREEVIDEO_URL"):
        is_ok = True
    elif normalized == "meta":
        is_ok = bool(all_status["facebook"]["valid"])
    else:
        is_ok = bool(all_status[normalized]["valid"])

    result: Dict[str, Any] = {
        "ok": is_ok,
        "platform": normalized,
        "env_path": str(written_path),
        "updated_keys": list(updates.keys()),
        "validation": subset,
        "table": table,
    }
    if exchange_result is not None:
        # Expose only non-secret discovery metadata
        result["meta_exchange"] = {
            "page_id": exchange_result.get("page_id"),
            "page_name": exchange_result.get("page_name"),
            "instagram_account_id": exchange_result.get("instagram_account_id"),
            "expires_at": exchange_result.get("expires_at"),
        }
    return result
