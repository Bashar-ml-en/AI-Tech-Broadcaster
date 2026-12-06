"""
Shared LLM client for the broadcaster (curation, scriptwriting, judging).

One place for: the model pools (DIRECTOR_MODEL first, then LLM_WRITER_MODELS / LLM_JUDGE_MODELS;
a model whose free daily quota is used up is skipped for the next), the API key (GEMINI_API_KEY),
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


# Free quota is counted per model, so each role has a pool of models; when one model's daily quota
# is used up the next one is tried. Judges start on a different model from the writer.
# Full models first; lite models only for the writer (judges keep the stronger models and fail
# closed when those are all used up, rather than fact-checking with a weaker one).
WRITER_MODELS = ("gemini-3-flash-preview", "gemini-3.5-flash", "gemini-3.6-flash", "gemini-3.7-flash",
                 "gemini-3.8-flash", "gemini-flash-latest", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite")
JUDGE_MODELS = ("gemini-3.5-flash", "gemini-3.6-flash", "gemini-3.7-flash", "gemini-3.8-flash",
                "gemini-3-flash-preview", "gemini-flash-latest")
JUDGE_PURPOSES = {"hook_judge", "quality_judge", "reality_judge"}


def _env_list(name: str) -> list:
    return [m.strip() for m in os.getenv(name, "").split(",") if m.strip()]


def _dedup(items) -> list:
    out = []
    for m in items:
        if m and m not in out:
            out.append(m)
    return out


def role_for(purpose: str) -> str:
    return "judge" if purpose in JUDGE_PURPOSES else "writer"


def models_for(purpose: str = "llm") -> list:
    """The ordered model pool for this purpose (LLM_WRITER_MODELS / LLM_JUDGE_MODELS override)."""
    if role_for(purpose) == "judge":
        return _dedup(_env_list("LLM_JUDGE_MODELS") or JUDGE_MODELS)
    director = os.getenv("DIRECTOR_MODEL", "").strip()
    return _dedup([director] + (_env_list("LLM_WRITER_MODELS") or list(WRITER_MODELS)))


def _load_blocks() -> Dict[str, Dict[str, Any]]:
    """{model: {"until": ts, "reason": "quota"|"not_found"}}; reads the old single-model format too."""
    try:
        data = json.loads(_quota_path().read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    if "models" in data and isinstance(data["models"], dict):
        out = {}
        for m, v in data["models"].items():
            try:
                if isinstance(v, dict):
                    out[m] = {"until": float(v["until"]), "reason": str(v.get("reason", "quota"))}
                else:
                    out[m] = {"until": float(v), "reason": "quota"}
            except (KeyError, TypeError, ValueError):
                continue
        return out
    try:
        return {str(data["model"]): {"until": float(data["until"]), "reason": "quota"}}
    except (KeyError, TypeError, ValueError):
        return {}


def model_blocked_until(model: str, now: Optional[float] = None) -> Optional[float]:
    b = _load_blocks().get(model)
    return b["until"] if b and b["until"] > (now or time.time()) else None


def blocked_models(now: Optional[float] = None) -> Dict[str, Dict[str, Any]]:
    now = now or time.time()
    return {m: b for m, b in _load_blocks().items() if b["until"] > now}


def _block_model(model: str, seconds: float, reason: str) -> None:
    now = time.time()
    blocks = {m: b for m, b in _load_blocks().items() if b["until"] > now}
    blocks[model] = {"until": now + seconds, "reason": reason}
    try:
        path = _quota_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"models": blocks}))
    except OSError as exc:
        logger.warning("[LLM] could not save quota state: %s", exc)


def quota_blocked_until(now: Optional[float] = None, purpose: str = "llm") -> Optional[float]:
    """When EVERY model in the pool is blocked, the time the first one frees up; otherwise None."""
    untils = [model_blocked_until(m, now) for m in models_for(purpose)]
    if untils and all(untils):
        return min(untils)
    return None


def _record_daily_quota(res: httpx.Response, model: str) -> bool:
    """If this 429 is a per-DAY limit, remember when to try this model again and return True."""
    if res.status_code != 429 or "PerDay" not in res.text:
        return False
    delay = 3600.0
    m = re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', res.text)
    if m:
        delay = min(max(float(m.group(1)), 300.0), 86400.0)
    _block_model(model, delay, "quota")
    return True


_USED_LOCK = threading.Lock()
_USED: Dict[str, str] = {}


def reset_models_used() -> None:
    with _USED_LOCK:
        _USED.clear()


def models_used() -> Dict[str, str]:
    """purpose -> model that answered, since the last reset (the pipeline resets it per cycle)."""
    with _USED_LOCK:
        return dict(_USED)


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


EVAL_RESERVE_FOR_POSTS = 30  # eval calls stop when fewer than this many main calls are left


def eval_call_limit() -> int:
    try:
        return max(0, int(os.getenv("LLM_EVAL_CALL_LIMIT", "30")))
    except ValueError:
        return 30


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
        cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 7 * 86400))
        data = {k: v for k, v in data.items() if k[:10] >= cutoff}
        if purpose.startswith("eval:"):
            # Evaluation/learning calls have their own small budget and never eat into posting:
            # they stop once the day's main budget is nearly spent.
            ekey, eused, elimit = f"{day}:eval", int(data.get(f"{day}:eval", 0)), eval_call_limit()
            if eused >= elimit:
                raise LLMQuotaExhausted(f"daily eval budget of {elimit} calls is used up ({purpose})")
            if limit and used >= limit - EVAL_RESERVE_FOR_POSTS:
                raise LLMQuotaExhausted(f"eval call skipped: the main budget is reserved for posting ({purpose})")
            data[ekey] = eused + 1
        else:
            if limit and used >= limit:
                raise LLMQuotaExhausted(f"daily LLM budget of {limit} calls is used up ({purpose}); "
                                        "raise LLM_DAILY_CALL_LIMIT to allow more")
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
    """Call the LLM and return a parsed JSON object, or raise.

    Without an explicit `model`, the purpose's model pool is used: a model whose DAILY quota is
    used up (or that no longer exists) is skipped and the next one is tried. Any other failure
    raises at once, so a bad prompt never burns through the whole pool.
    """
    key = _api_key()
    if not key:
        raise LLMUnavailable("GEMINI_API_KEY is not configured")
    pool = [model] if model else models_for(purpose)
    available = [m for m in pool if not model_blocked_until(m)]
    if not available:
        raise LLMQuotaExhausted(f"all models in the {role_for(purpose)} pool are out of daily quota ({purpose})")

    gen_cfg: Dict[str, Any] = {"temperature": temperature, "response_mime_type": "application/json"}
    budget = thinking_budget if thinking_budget is not None else int(os.getenv("GEMINI_THINKING_BUDGET", "0") or 0)
    if budget > 0:
        gen_cfg["thinkingConfig"] = {"thinkingBudget": budget}
    base: Dict[str, Any] = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": gen_cfg}
    if system:
        base["systemInstruction"] = {"parts": [{"text": system}]}
    make_client = client_factory or (lambda: httpx.Client(timeout=timeout))

    skipped = []
    for i, used_model in enumerate(available):
        try:
            data = _call_model(used_model, base, key, make_client, max_attempts, required_keys, purpose, sleep)
        except _SkipModel as exc:
            skipped.append(f"{used_model}: {exc}")
            nxt = available[i + 1] if i + 1 < len(available) else None
            logger.warning("[LLM] %s %s; %s", used_model, exc,
                           f"trying {nxt}" if nxt else "no model left in the pool")
            continue
        with _USED_LOCK:
            _USED[purpose] = used_model
        if skipped:
            logger.info("[LLM] %s answered by %s after skipping %d model(s)", purpose, used_model, len(skipped))
        return data

    if all("daily quota" in s for s in skipped):
        raise LLMQuotaExhausted(f"all models in the {role_for(purpose)} pool are out of daily quota ({purpose})")
    raise LLMError(f"no model in the {role_for(purpose)} pool could answer ({purpose}): " + "; ".join(skipped))


def _prompt_text(base: Dict[str, Any]) -> str:
    try:
        sys_txt = ((base.get("systemInstruction") or {}).get("parts") or [{}])[0].get("text", "")
        return sys_txt + "\n" + base["contents"][0]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError):
        return ""


def _trace_call(**kw: Any) -> None:
    try:
        from src import trace_store
        trace_store.record_llm_call(**kw)
    except Exception:  # noqa: BLE001 - tracing never breaks a call
        pass


class _SkipModel(Exception):
    """This model can't serve today (daily quota used up, or the id no longer exists)."""


def _call_model(used_model, base, key, make_client, max_attempts, required_keys, purpose, sleep):
    url = GEMINI_ENDPOINT.format(model=used_model)
    payload = json.loads(json.dumps(base))
    last_err: Optional[str] = None
    dropped_thinking = False
    attempt = 0
    while attempt < max_attempts:
        attempt += 1
        _take_budget(purpose)  # every HTTP attempt counts, retries included
        t0 = time.time()
        text = ""

        def _trace(status: str, error: str = "") -> None:
            _trace_call(purpose=purpose, model=used_model, attempt=attempt, status=status,
                        latency_ms=int((time.time() - t0) * 1000), prompt=_prompt_text(base),
                        response=text, error=error)
        try:
            with make_client() as client:
                # Key goes in a header, never in the URL (keeps it out of logs).
                res = client.post(url, json=payload, headers={"x-goog-api-key": key})
            if res.status_code == 200:
                try:
                    text = res.json()["candidates"][0]["content"]["parts"][0]["text"]
                except (KeyError, IndexError, ValueError) as exc:
                    _trace("bad_output", "unexpected response shape")
                    raise LLMError(f"Unexpected LLM response shape ({purpose})") from exc
                try:
                    data = _parse_json(text)
                except Exception as exc:
                    _trace("bad_output", f"{type(exc).__name__}: {exc}")
                    raise
                missing = [k for k in required_keys if not str(data.get(k, "")).strip()]
                if missing:
                    _trace("bad_output", f"missing keys {missing}")
                    raise LLMError(f"LLM output missing keys {missing} ({purpose})")
                _trace("ok")
                return data
            if _record_daily_quota(res, used_model):
                _trace("quota", "daily quota used up")
                raise _SkipModel("daily quota used up")
            if res.status_code == 404:
                _trace("not_found")
                _block_model(used_model, 86400.0, "not_found")
                raise _SkipModel("not found (model id retired?)")
            if (res.status_code == 400 and not dropped_thinking
                    and "thinkingConfig" in payload["generationConfig"] and "thinking" in res.text.lower()):
                payload["generationConfig"].pop("thinkingConfig")
                dropped_thinking = True
                attempt -= 1  # the same attempt again, without the thinking setting
                continue
            last_err = f"HTTP {res.status_code}"
            _trace(f"http_{res.status_code}", res.text[:200])
            if res.status_code not in RETRY_STATUS:
                break  # 400/401/403: retrying won't help
        except (LLMError, _SkipModel):
            raise
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_err = f"{type(exc).__name__}"
            _trace("transport", last_err)
        if attempt < max_attempts:
            delay = min(20.0, (2 ** (attempt - 1)) * 1.5) + random.uniform(0, 0.5)
            logger.warning("[LLM] %s attempt %d/%d on %s failed (%s); retrying in %.1fs",
                           purpose, attempt, max_attempts, used_model, last_err, delay)
            sleep(delay)

    raise LLMError(f"LLM call failed for {purpose} on {used_model}: {last_err}")
