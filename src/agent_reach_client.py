"""
Agent-Reach Tier-A Zero-Login Research Client for AI Tech Broadcaster.

Wraps the locally pinned `agent-reach` CLI strictly for Tier-A, zero-login,
non-browser research channels (`web` and `github`).

Security & Scope Invariants:
- ONLY `web` and `github` channels are allowlisted (`ALLOWED_CHANNELS`).
- Explicitly rejects `youtube`, `twitter`, `instagram`, `facebook`, `reddit`,
  `browser`, `login`, and all other non-allowlisted channels or actions.
- Zero YouTube integration anywhere (including URL host guards in `read_url`).
- Never invokes browser setup, CloakBrowser, OpenCLI, or interactive login.
- Single-shot CLI invocation: handles `RATE_LIMITED`, `PLATFORM_BLOCKED`,
  `TIMEOUT`, and missing binary gracefully with zero retry storms.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Sequence
from urllib.parse import urlparse

logger = logging.getLogger("agent_reach_client")

SCHEMA_VERSION = 1

# Tier-A zero-login allowlist ONLY.
ALLOWED_CHANNELS: FrozenSet[str] = frozenset({"web", "github"})

ALLOWED_ACTIONS: Dict[str, FrozenSet[str]] = {
    "web": frozenset({"read", "search"}),
    "github": frozenset({"read", "search"}),
}

# Explicitly forbidden channel/command names (defense-in-depth documentation & validation).
EXPLICITLY_DISALLOWED_CHANNELS: FrozenSet[str] = frozenset(
    {
        "youtube",
        "twitter",
        "x",
        "instagram",
        "facebook",
        "reddit",
        "browser",
        "login",
        "logout",
        "setup",
        "add",
        "remove",
        "configure",
        "tiktok",
        "bilibili",
        "xiaohongshu",
        "linkedin",
        "boss",
    }
)

# Forbidden URL hosts for `read_url` (zero YouTube policy).
BLOCKED_URL_HOSTS: FrozenSet[str] = frozenset(
    {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtu.be",
    }
)

# Error codes that must never trigger retries.
NON_RETRYABLE_ERROR_CODES: FrozenSet[str] = frozenset(
    {
        "RATE_LIMITED",
        "PLATFORM_BLOCKED",
        "TIMEOUT",
        "MISSING_BINARY",
        "NEED_LOGIN",
        "NEED_SETUP",
        "NOT_FOUND",
        "BAD_INPUT",
        "UPSTREAM_BROKEN",
        "BUSY",
        "INVALID_RESPONSE",
    }
)

# Allowed `--backend` overrides if explicitly passed by a caller.
_ALLOWED_BACKENDS: FrozenSet[str] = frozenset({"jina", "exa", "gh", "github-api", "public-web"})


class DisallowedChannelError(ValueError):
    """Raised when a caller requests a disallowed channel, action, or blocked host."""


def _error_envelope(
    channel: Optional[str],
    action: Optional[str],
    code: str,
    message: str,
    hint: str = "",
) -> Dict[str, Any]:
    """Construct a schema_version=1 error envelope matching agent-reach's contract."""
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": False,
        "channel": channel,
        "action": action,
        "backend": None,
        "items": [],
        "meta": {"elapsed_ms": 0, "attempts": []},
        "error": {
            "code": code,
            "message": message,
            "hint": hint,
        },
    }


def resolve_binary() -> Optional[Path]:
    """
    Resolve the `agent-reach` executable path.
    Checks PATH via `shutil.which("agent-reach")`, then falls back to `~/.local/bin/agent-reach`.
    """
    found = shutil.which("agent-reach")
    if found:
        candidate = Path(found)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate

    local_bin = Path.home() / ".local" / "bin" / "agent-reach"
    if local_bin.is_file() and os.access(local_bin, os.X_OK):
        return local_bin

    return None


def _parse_json_envelope(stdout: str) -> Optional[Dict[str, Any]]:
    """Parse the single JSON object printed to stdout by `agent-reach`."""
    raw = (stdout or "").strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # Fallback: scan lines from the end in case a stray log line leaked to stdout.
    for line in reversed(raw.splitlines()):
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue
    return None


def _validate_channel_and_action(channel: str, action: str, args: Sequence[str]) -> tuple[str, str]:
    """Enforce the Tier-A zero-login allowlist before touching subprocess."""
    ch = (channel or "").strip().lower()
    act = (action or "").strip().lower()

    if ch not in ALLOWED_CHANNELS:
        raise DisallowedChannelError(
            f"Channel '{channel}' is disallowed. Only Tier-A zero-login channels "
            f"{sorted(ALLOWED_CHANNELS)} are permitted."
        )

    allowed_acts = ALLOWED_ACTIONS.get(ch, frozenset())
    if act not in allowed_acts:
        raise DisallowedChannelError(
            f"Action '{action}' is disallowed for channel '{ch}'. "
            f"Permitted actions: {sorted(allowed_acts)}."
        )

    # Guard against sneaking browser/cloak backends via CLI flags.
    arg_list = list(args)
    for idx, token in enumerate(arg_list):
        low = str(token).strip().lower()
        if low == "--backend" and idx + 1 < len(arg_list):
            backend_val = str(arg_list[idx + 1]).strip().lower()
            if backend_val not in _ALLOWED_BACKENDS:
                raise DisallowedChannelError(
                    f"Backend '{backend_val}' is disallowed; permitted: {sorted(_ALLOWED_BACKENDS)}."
                )
        elif low.startswith("--backend="):
            backend_val = low.split("=", 1)[1]
            if backend_val not in _ALLOWED_BACKENDS:
                raise DisallowedChannelError(
                    f"Backend '{backend_val}' is disallowed; permitted: {sorted(_ALLOWED_BACKENDS)}."
                )

    return ch, act


def _validate_url_allowed(url: str) -> str:
    """Validate URL is http(s) and not on the blocked host list (zero YouTube policy)."""
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError("URL must be a non-empty string")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Invalid http(s) URL: {cleaned!r}")
    host = parsed.hostname.lower()
    if host in BLOCKED_URL_HOSTS or host.endswith(".youtube.com"):
        raise DisallowedChannelError(
            f"URL host '{host}' is disallowed under the zero-YouTube policy."
        )
    return cleaned


def is_available(timeout: float = 5.0) -> bool:
    """
    Verify that the `agent-reach` binary exists and responds to `agent-reach version`
    with a valid JSON envelope (`schema_version == 1`, `ok == True`).
    """
    binary = resolve_binary()
    if binary is None:
        return False

    try:
        proc = subprocess.run(
            [str(binary), "version"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError, ValueError) as exc:
        logger.debug("[AgentReach] Availability check failed: %s", exc)
        return False

    payload = _parse_json_envelope(proc.stdout)
    if not payload:
        return False
    return bool(payload.get("ok") is True and payload.get("schema_version") == SCHEMA_VERSION)


def run_reach(
    channel: str,
    action: str,
    args: List[str],
    timeout: float = 25.0,
) -> Dict[str, Any]:
    """
    Execute an allowlisted `agent-reach <channel> <action> [args]` command once
    and return the normalized JSON envelope (`schema_version=1`).

    Raises:
        DisallowedChannelError: If `channel` is not in `ALLOWED_CHANNELS` (`web`, `github`),
            or if `action` / `--backend` is disallowed.

    Never retries on `RATE_LIMITED`, `PLATFORM_BLOCKED`, `TIMEOUT`, or missing binary.
    """
    ch, act = _validate_channel_and_action(channel, action, args)

    binary = resolve_binary()
    if binary is None:
        logger.warning("[AgentReach] Binary not found; returning MISSING_BINARY envelope.")
        return _error_envelope(
            channel=ch,
            action=act,
            code="MISSING_BINARY",
            message="agent-reach executable not found in PATH or ~/.local/bin/agent-reach",
            hint="Install from the audited local clone with uv tool install.",
        )

    cli_args = [str(a) for a in args]
    has_timeout_flag = any(
        a == "--timeout" or a.startswith("--timeout=") for a in cli_args
    )
    cmd = [str(binary), ch, act, *cli_args]
    if not has_timeout_flag:
        cmd.extend(["--timeout", f"{float(timeout):.1f}"])

    # Give subprocess slightly more wall-clock headroom than the CLI's internal timeout.
    proc_timeout = max(1.0, float(timeout)) + 5.0

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=proc_timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        logger.warning("[AgentReach] %s %s timed out after %.1fs (no retry).", ch, act, timeout)
        return _error_envelope(
            channel=ch,
            action=act,
            code="TIMEOUT",
            message=f"agent-reach {ch} {act} timed out after {timeout:.1f}s",
            hint="Do not retry in a loop; fall back to existing RSS/feed sources.",
        )
    except FileNotFoundError:
        logger.warning("[AgentReach] Binary disappeared during execution: %s", binary)
        return _error_envelope(
            channel=ch,
            action=act,
            code="MISSING_BINARY",
            message=f"agent-reach executable not found at {binary}",
        )
    except OSError as exc:
        logger.warning("[AgentReach] Subprocess OS error for %s %s: %s", ch, act, exc)
        return _error_envelope(
            channel=ch,
            action=act,
            code="UPSTREAM_BROKEN",
            message=f"Failed to launch agent-reach: {exc}",
        )

    payload = _parse_json_envelope(proc.stdout)
    if payload is None:
        stderr_snippet = (proc.stderr or "").strip()[:300]
        logger.warning(
            "[AgentReach] Non-JSON stdout from %s %s (rc=%s): %s",
            ch,
            act,
            proc.returncode,
            stderr_snippet,
        )
        return _error_envelope(
            channel=ch,
            action=act,
            code="INVALID_RESPONSE",
            message=f"agent-reach returned non-JSON output (exit {proc.returncode})"
            + (f": {stderr_snippet}" if stderr_snippet else ""),
        )

    # Normalize envelope fields while preserving schema_version=1 contract.
    schema_ver = payload.get("schema_version")
    if schema_ver != SCHEMA_VERSION:
        logger.warning(
            "[AgentReach] Unexpected schema_version=%r from %s %s (expected %d).",
            schema_ver,
            ch,
            act,
            SCHEMA_VERSION,
        )

    normalized: Dict[str, Any] = {
        "schema_version": schema_ver if schema_ver is not None else SCHEMA_VERSION,
        "ok": bool(payload.get("ok", False)),
        "channel": payload.get("channel") or ch,
        "action": payload.get("action") or act,
        "backend": payload.get("backend"),
        "items": list(payload.get("items") or []) if isinstance(payload.get("items"), list) else [],
        "meta": payload.get("meta") if isinstance(payload.get("meta"), dict) else {"elapsed_ms": 0, "attempts": []},
        "error": payload.get("error"),
    }

    if not normalized["ok"]:
        err = normalized.get("error") or {}
        err_code = err.get("code", "UPSTREAM_BROKEN") if isinstance(err, dict) else "UPSTREAM_BROKEN"
        err_msg = err.get("message", "Unknown agent-reach error") if isinstance(err, dict) else str(err)
        if not isinstance(normalized["error"], dict):
            normalized["error"] = {"code": err_code, "message": err_msg, "hint": ""}
        if err_code in ("RATE_LIMITED", "PLATFORM_BLOCKED", "TIMEOUT"):
            logger.warning(
                "[AgentReach] Halting without retry on %s for %s %s: %s",
                err_code,
                ch,
                act,
                err_msg,
            )
        else:
            logger.info("[AgentReach] %s %s failed (%s): %s", ch, act, err_code, err_msg)

    return normalized


def read_url(url: str, timeout: float = 25.0) -> Optional[Dict[str, Any]]:
    """
    Read a public web article as clean text via `agent-reach web read <url>`.
    Returns the first normalized item dict or None on failure.
    Rejects YouTube URLs with `DisallowedChannelError`.
    """
    validated = _validate_url_allowed(url)
    res = run_reach("web", "read", [validated], timeout=timeout)
    if res.get("ok") and res.get("items"):
        item = res["items"][0]
        return item if isinstance(item, dict) else None
    return None


def search_web(query: str, limit: int = 5, timeout: float = 20.0) -> List[Dict[str, Any]]:
    """
    Search the public web via `agent-reach web search <query> --limit <limit>`.
    Returns a list of normalized item dicts (empty list on error/rate-limit).
    """
    cleaned = (query or "").strip()
    if not cleaned:
        return []
    bounded_limit = max(1, min(25, int(limit)))
    res = run_reach("web", "search", [cleaned, "--limit", str(bounded_limit)], timeout=timeout)
    if not res.get("ok"):
        return []
    return [item for item in res.get("items", []) if isinstance(item, dict)][:bounded_limit]


def search_github_ai(query: str, limit: int = 5, timeout: float = 20.0) -> List[Dict[str, Any]]:
    """
    Search GitHub AI/tech repositories via `agent-reach github search <query> --limit <limit>`.
    Returns a list of normalized repository item dicts (empty list on error/rate-limit).
    """
    cleaned = (query or "").strip()
    if not cleaned:
        return []
    bounded_limit = max(1, min(25, int(limit)))
    res = run_reach("github", "search", [cleaned, "--limit", str(bounded_limit)], timeout=timeout)
    if not res.get("ok"):
        return []
    return [item for item in res.get("items", []) if isinstance(item, dict)][:bounded_limit]


def read_github_repo(target: str, timeout: float = 20.0) -> Optional[Dict[str, Any]]:
    """
    Read a GitHub repository (metadata + README) or issue/PR via `agent-reach github read <target>`.
    `target` may be `owner/repo` or a `https://github.com/owner/repo` URL.
    Returns the normalized item dict or None on failure.
    """
    cleaned = (target or "").strip()
    if not cleaned:
        return None
    res = run_reach("github", "read", [cleaned], timeout=timeout)
    if res.get("ok") and res.get("items"):
        item = res["items"][0]
        return item if isinstance(item, dict) else None
    return None


def research_topic(query: str, limit: int = 5) -> Dict[str, Any]:
    """
    Combine Tier-A `web search` and `github search` for a given AI/tech topic.
    Gracefully degrades if either source is rate-limited or unavailable.
    """
    cleaned = (query or "").strip()
    if not cleaned:
        return {
            "query": "",
            "web_results": [],
            "github_results": [],
            "total_results": 0,
            "available": is_available(),
        }

    web_results = search_web(cleaned, limit=limit)
    github_results = search_github_ai(cleaned, limit=limit)
    return {
        "query": cleaned,
        "web_results": web_results,
        "github_results": github_results,
        "total_results": len(web_results) + len(github_results),
        "available": bool(web_results or github_results) or is_available(),
    }
