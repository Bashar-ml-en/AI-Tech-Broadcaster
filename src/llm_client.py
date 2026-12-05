"""
Shared LLM client for the broadcaster (curation, scriptwriting, judging).

One place for: the model id (DIRECTOR_MODEL), the API key (GEMINI_API_KEY),
timeouts, retries with exponential backoff on 429/5xx/network errors, and JSON
parsing. It FAILS CLOSED: callers get an exception, never invented text, so
the pipeline can refuse to publish instead of falling back to templates.
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import httpx

logger = logging.getLogger("llm_client")

GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
RETRY_STATUS = {408, 429, 500, 502, 503, 504}


class LLMUnavailable(RuntimeError):
    """No LLM is configured (missing/placeholder API key)."""


class LLMError(RuntimeError):
    """The LLM was configured but the call failed after retries or returned unusable output."""


class LLMQuotaExhausted(LLMError):
    """The provider's DAILY quota is used up; retrying is pointless until it resets."""


def _quota_path() -> Path:
    return Path(os.getenv("LLM_QUOTA_STATE_PATH",
                          str(Path(__file__).resolve().parent.parent / "storage" / "llm_quota.json")))


def quota_blocked_until(now: Optional[float] = None) -> Optional[float]:
    """Timestamp until which the current model is out of daily quota, or None."""
    try:
        data = json.loads(_quota_path().read_text())
        until = float(data["until"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return until if data.get("model") == default_model() and until > (now or time.time()) else None


def _record_daily_quota(res: httpx.Response, model: str) -> bool:
    """If this 429 is a per-DAY limit, remember when to try again and return True."""
    if res.status_code != 429 or "PerDay" not in res.text:
        return False
    delay = 3600.0
    m = re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', res.text)
    if m:
        delay = min(max(float(m.group(1)), 300.0), 86400.0)
    try:
        path = _quota_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"model": model, "until": time.time() + delay}))
    except OSError as exc:
        logger.warning("[LLM] could not save quota state: %s", exc)
    return True


_USAGE_LOCK = threading.Lock()


def _usage_path() -> Path:
    return Path(os.getenv("LLM_USAGE_PATH",
                          str(Path(__file__).resolve().parent.parent / "storage" / "llm_usage.json")))


def daily_call_limit() -> int:
    """Hard cap on LLM HTTP calls per UTC day (protects the bill). 0 disables the cap."""
    try:
        return max(0, int(os.getenv("LLM_DAILY_CALL_LIMIT", "150")))
    except ValueError:
        return 150


def calls_today(now: Optional[float] = None) -> int:
    day = time.strftime("%Y-%m-%d", time.gmtime(now or time.time()))
    try:
        data = json.loads(_usage_path().read_text())
        return int(data.get(day, 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return 0


def _take_budget(purpose: str) -> None:
    """Count one call against today's budget, or raise when the budget is spent."""
    limit = daily_call_limit()
    day = time.strftime("%Y-%m-%d", time.gmtime())
    with _USAGE_LOCK:
        path = _usage_path()
        try:
            data = json.loads(path.read_text())
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        used = int(data.get(day, 0))
        if limit and used >= limit:
            raise LLMQuotaExhausted(f"daily LLM budget of {limit} calls is used up ({purpose}); "
                                    "raise LLM_DAILY_CALL_LIMIT to allow more")
        data = {k: v for k, v in data.items() if k >= time.strftime("%Y-%m-%d", time.gmtime(time.time() - 7 * 86400))}
        data[day] = used + 1
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data))
        except OSError as exc:
            logger.warning("[LLM] could not save usage: %s", exc)


def _api_key() -> str:
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key or "YOUR_" in key.upper():
        return ""
    return key


def default_model() -> str:
    return os.getenv("DIRECTOR_MODEL", "gemini-3.8-flash").strip()


def is_configured() -> bool:
    return bool(_api_key())


def allow_template_fallback() -> bool:
    """Template scripts are only allowed when explicitly enabled (e.g. for local demos)."""
    return os.getenv("ALLOW_TEMPLATE_SCRIPTS", "false").strip().lower() in ("1", "true", "yes", "on")


def _parse_json(text: str) -> Dict[str, Any]:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.DOTALL)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        m = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not m:
            raise LLMError(f"LLM returned non-JSON output: {text[:120]!r}") from exc
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError as exc2:
            raise LLMError(f"LLM returned malformed JSON: {text[:120]!r}") from exc2
    # Gemini sometimes wraps the object in a one-element list: accept exactly that, nothing looser.
    if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
        data = data[0]
    if not isinstance(data, dict):
        raise LLMError(f"LLM JSON output is not an object (got {type(data).__name__})")
    return data


def generate_json(
    prompt: str,
    *,
    system: Optional[str] = None,
    temperature: float = 0.25,
    model: Optional[str] = None,
    timeout: float = 45.0,
    max_attempts: int = 3,
    thinking_budget: Optional[int] = None,
    required_keys: tuple = (),
    purpose: str = "llm",
    client_factory: Optional[Callable[[], httpx.Client]] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """Call the configured LLM and return a parsed JSON object, or raise."""
    key = _api_key()
    if not key:
        raise LLMUnavailable("GEMINI_API_KEY is not configured")
    used_model = model or default_model()
    if used_model == default_model() and quota_blocked_until():
        raise LLMQuotaExhausted(f"daily quota for {used_model} is used up (free tier is 20 requests/day)")

    gen_cfg: Dict[str, Any] = {"temperature": temperature, "response_mime_type": "application/json"}
    budget = thinking_budget if thinking_budget is not None else int(os.getenv("GEMINI_THINKING_BUDGET", "0") or 0)
    if budget > 0:
        gen_cfg["thinkingConfig"] = {"thinkingBudget": budget}
    payload: Dict[str, Any] = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": gen_cfg}
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}

    url = GEMINI_ENDPOINT.format(model=used_model)
    make_client = client_factory or (lambda: httpx.Client(timeout=timeout))
    last_err: Optional[str] = None

    for attempt in range(1, max_attempts + 1):
        _take_budget(purpose)  # every HTTP attempt counts, retries included
        try:
            with make_client() as client:
                # Key goes in a header, never in the URL (keeps it out of logs).
                res = client.post(url, json=payload, headers={"x-goog-api-key": key})
            if res.status_code == 200:
                try:
                    text = res.json()["candidates"][0]["content"]["parts"][0]["text"]
                except (KeyError, IndexError, ValueError) as exc:
                    raise LLMError(f"Unexpected LLM response shape ({purpose})") from exc
                data = _parse_json(text)
                missing = [k for k in required_keys if not str(data.get(k, "")).strip()]
                if missing:
                    raise LLMError(f"LLM output missing keys {missing} ({purpose})")
                return data
            if _record_daily_quota(res, used_model):
                raise LLMQuotaExhausted(f"daily quota for {used_model} is used up ({purpose})")
            last_err = f"HTTP {res.status_code}"
            if res.status_code not in RETRY_STATUS:
                break  # 400/401/403/404: retrying won't help
        except LLMError:
            raise
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_err = f"{type(exc).__name__}"
        if attempt < max_attempts:
            delay = min(20.0, (2 ** (attempt - 1)) * 1.5) + random.uniform(0, 0.5)
            logger.warning("[LLM] %s attempt %d/%d failed (%s); retrying in %.1fs",
                           purpose, attempt, max_attempts, last_err, delay)
            sleep(delay)

    raise LLMError(f"LLM call failed for {purpose}: {last_err}")
