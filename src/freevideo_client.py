"""
Optional Remote FreeVideo Agent API Client for AI Tech Broadcaster.

Attribution & License Notice:
HTTP client protocol, cross-origin credential redirect guard, and 6-section
audiovisual prompt specification adapted from FlashML-org/FreeVideo
(https://github.com/FlashML-org/FreeVideo), licensed under the Apache License,
Version 2.0.

Design & Safety Invariants:
- Pure Python standard-library HTTP client (zero Torch/CUDA/local ML deps).
- Configured exclusively via `FREEVIDEO_URL` and `FREEVIDEO_TOKEN` environment
  variables (or explicit constructor arguments). Both default to empty strings
  so `is_configured()` is False on CPU-only / Intel Mac hosts.
- Cross-origin redirect protection refuses sending `Authorization`,
  `X-freevideo-agent`, or `Cookie` headers across origins.
- Localhost/loopback requests bypass outbound HTTP proxies.
- `generate_freevideo_clip()` returns False immediately when unconfigured or
  unreachable so the broadcaster falls back cleanly to the local Multi-Scene
  CEO Presenter Engine.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import logging
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

logger = logging.getLogger("freevideo_client")

API_PREFIX = "/freevideo/agent/v1"
CLIENT_NAME = "ai-tech-broadcaster"
DONE_STATUSES: Tuple[str, ...] = ("succeeded", "failed", "cancelled", "interrupted")

# Upload limits matching FreeVideo's agent API contract.
MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB
MAX_JSON_UPLOAD_BYTES = 96 * 1024 * 1024   # 96 MiB

# Positive-only prompt sanitizer patterns (FreeVideo film-script rule 8).
_POSITIVE_REWRITES: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:do\s+not|don't|does\s+not|doesn't)\s+miss\b", re.IGNORECASE), "catch"),
    (re.compile(r"\b(?:do\s+not|don't|does\s+not|doesn't)\s+stop\b", re.IGNORECASE), "continue"),
    (re.compile(r"\bwithout\s+delay\b", re.IGNORECASE), "immediately"),
    (re.compile(r"\bwithout\s+limits?\b", re.IGNORECASE), "at full scale"),
    (re.compile(r"\bwithout\s+effort\b", re.IGNORECASE), "effortlessly"),
    (re.compile(r"\bwithout\s+", re.IGNORECASE), "clear of "),
    (re.compile(r"\bno\s+(?:text|subtitles?|captions?|logos?|watermarks?)\b", re.IGNORECASE), "clean unmarked surface"),
    (re.compile(r"\bnobody\b", re.IGNORECASE), "every listener"),
    (re.compile(r"\bnothing\b", re.IGNORECASE), "minimal stillness"),
    (re.compile(r"\bnever\s+before\b", re.IGNORECASE), "for the first time"),
)

_NEGATION_WORDS_RE = re.compile(
    r"\b(?:no|not|never|without|nobody|nothing|none|neither|nor|cannot|"
    r"can't|don't|doesn't|didn't|won't|wouldn't|shouldn't|couldn't|"
    r"isn't|aren't|wasn't|weren't|hasn't|haven't|hadn't)\b",
    re.IGNORECASE,
)

# Visual wardrobe/stage presets per CEO persona (unmarked & unbranded per visual fault guards 1 & 4).
# (Real-person visual-look table removed by policy: FreeVideo renders abstract b-roll only.)


class FreeVideoApiError(Exception):
    """Structured error raised by FreeVideoClient on HTTP, redirect, or API failures."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.status = int(status)
        self.code = str(code)
        self.message = str(message)
        self.details = dict(details or {})
        super().__init__(f"[{self.code}] (HTTP {self.status}) {self.message}")


def _validate_endpoint_url(value: str) -> str:
    """Validate and normalize a FreeVideo server base URL (matching FreeVideo client.py)."""
    try:
        parsed = urllib.parse.urlsplit(value)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.port == 0
            or any(ch.isspace() for ch in value)
            or "\\" in value
        ):
            raise ValueError("Malformed endpoint URL")
        _ = parsed.port  # Validates port range 1..65535
    except (TypeError, ValueError, AttributeError) as exc:
        raise FreeVideoApiError(422, "invalid_request", f"Invalid FreeVideo endpoint URL: {value!r}") from exc
    return value.rstrip("/")


def _origin(url: str) -> Tuple[str, str, int]:
    """Return canonical `(scheme, hostname_lower, port)` tuple for origin comparison."""
    base = url.split("?", 1)[0].split("#", 1)[0]
    parsed = urllib.parse.urlsplit(_validate_endpoint_url(base))
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return parsed.scheme, (parsed.hostname or "").lower(), port


def _one_job(answer: Dict[str, Any]) -> Dict[str, Any]:
    """Return single-job view without redundant nested `'job'` copy."""
    return {k: v for k, v in answer.items() if k != "job"}


class LocalProxyHandler(urllib.request.ProxyHandler):
    """Bypass outbound HTTP proxies for loopback/localhost targets (FreeVideo parity)."""

    def proxy_open(self, req: urllib.request.Request, proxy: str, type: str):  # noqa: A002
        host = urllib.parse.urlsplit(req.full_url).hostname or ""
        try:
            addr = ipaddress.ip_address(host)
            is_local = addr.is_loopback or bool(
                getattr(addr, "ipv4_mapped", None) and addr.ipv4_mapped.is_loopback
            )
        except ValueError:
            is_local = host.lower() == "localhost"
        if is_local:
            return None
        return super().proxy_open(req, proxy, type)


class CredentialRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse cross-origin redirects when credential headers are attached (FreeVideo parity)."""

    _CREDENTIAL_HEADERS: Tuple[str, ...] = ("Authorization", "X-freevideo-agent", "Cookie")

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        credentialed = any(req.has_header(k) for k in self._CREDENTIAL_HEADERS)
        if credentialed and _origin(req.full_url) != _origin(newurl):
            raise FreeVideoApiError(403, "redirect_forbidden", "Cross-origin redirect refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _controlled_opener() -> urllib.request.OpenerDirector:
    """Build stdlib urllib opener with local proxy bypass and cross-origin redirect guard."""
    return urllib.request.build_opener(LocalProxyHandler(), CredentialRedirectHandler())


def is_configured(url: Optional[str] = None, token: Optional[str] = None) -> bool:
    """
    Return True ONLY when both `FREEVIDEO_URL` and `FREEVIDEO_TOKEN` are non-empty
    and `FREEVIDEO_URL` is a syntactically valid http(s) endpoint.
    """
    resolved_url = (os.environ.get("FREEVIDEO_URL", "") if url is None else url).strip()
    resolved_token = (os.environ.get("FREEVIDEO_TOKEN", "") if token is None else token).strip()
    if not resolved_url or not resolved_token:
        return False
    try:
        _validate_endpoint_url(resolved_url)
    except FreeVideoApiError:
        return False
    return True


class FreeVideoClient:
    """Pure-stdlib HTTP client for a remote FreeVideo server (`/freevideo/agent/v1/*`)."""

    def __init__(
        self,
        url: Optional[str] = None,
        token: Optional[str] = None,
        timeout: float = 60,
        *,
        name: str = CLIENT_NAME,
    ) -> None:
        raw_url = (os.environ.get("FREEVIDEO_URL", "") if url is None else url).strip()
        raw_token = (os.environ.get("FREEVIDEO_TOKEN", "") if token is None else token).strip()

        self.url: str = _validate_endpoint_url(raw_url) if raw_url else ""
        self.token: str = raw_token
        self.timeout: float = float(timeout)
        self.name: str = name
        self.opener: urllib.request.OpenerDirector = _controlled_opener()

    def is_configured(self) -> bool:
        """Return True iff both remote endpoint URL and bearer token are set."""
        return bool(self.url and self.token)

    def _relative_url(self, path: str) -> str:
        if not self.url:
            raise FreeVideoApiError(0, "not_configured", "FREEVIDEO_URL is not configured.")
        if not isinstance(path, str) or not path.startswith("/") or path.startswith("//") or "\\" in path:
            raise FreeVideoApiError(422, "invalid_request", f"Expected a relative API path, got {path!r}")
        return self.url + path

    def _request(
        self,
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
        *,
        query: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
        encoded: Any = None,
        content_type: Optional[str] = None,
        content_length: Optional[int] = None,
    ) -> Dict[str, Any]:
        if not self.is_configured():
            raise FreeVideoApiError(0, "not_configured", "FreeVideo URL or token is not configured.")

        full_url = self._relative_url(path)
        if query:
            filtered_q = {k: v for k, v in query.items() if v is not None}
            if filtered_q:
                full_url = f"{full_url}?{urllib.parse.urlencode(filtered_q)}"

        if encoded is not None:
            data = encoded
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
        else:
            data = None

        headers: Dict[str, str] = {
            "Authorization": f"Bearer {self.token}",
            "X-FreeVideo-Client": self.name,
        }
        if data is not None:
            headers["Content-Type"] = content_type or "application/json"
        if content_length is not None:
            headers["Content-Length"] = str(content_length)

        req = urllib.request.Request(full_url, data=data, method=method, headers=headers)
        try:
            with self.opener.open(req, timeout=timeout or self.timeout) as resp:
                raw_payload = resp.read()
        except FreeVideoApiError:
            raise
        except urllib.error.HTTPError as err:
            err_body = err.read()
            try:
                parsed = json.loads(err_body)
                problem = parsed.get("error") or {}
            except (ValueError, AttributeError):
                problem = {}
            code = str(problem.get("code") or f"http_{err.code}")
            msg = str(problem.get("message") or err_body.decode("utf-8", "replace")[:500])
            extra = {k: v for k, v in problem.items() if k not in ("code", "message")}
            raise FreeVideoApiError(err.code, code, msg, extra) from None
        except urllib.error.URLError as err:
            raise FreeVideoApiError(
                0,
                "unreachable",
                f"The FreeVideo server could not be reached: {err.reason}",
            ) from None
        except TimeoutError as err:
            raise FreeVideoApiError(0, "timeout", f"FreeVideo request timed out: {err}") from None

        if not raw_payload:
            return {}
        try:
            decoded = json.loads(raw_payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise FreeVideoApiError(502, "invalid_json", f"Invalid JSON from FreeVideo server: {exc}") from None
        return decoded if isinstance(decoded, dict) else {"data": decoded}

    # --- Public FreeVideo Agent API v1 Methods ---

    def health_check(self, timeout: Optional[float] = None) -> Dict[str, Any]:
        """
        Query `GET /freevideo/agent/v1` to verify server reachability and readiness.
        Never raises on unconfigured or unreachable servers.
        """
        if not self.is_configured():
            return {
                "ok": False,
                "configured": False,
                "ready": False,
                "error": "not_configured",
            }
        try:
            data = self._request("GET", API_PREFIX, timeout=timeout or min(10.0, self.timeout))
            return {
                "ok": True,
                "configured": True,
                "ready": bool(data.get("ready", True)),
                "capabilities": data,
            }
        except FreeVideoApiError as err:
            return {
                "ok": False,
                "configured": True,
                "ready": False,
                "error": err.message,
                "code": err.code,
                "status": err.status,
            }

    def plan(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        """Validate a generation spec and preview frame/chain plan (`POST /freevideo/agent/v1/plan`)."""
        return self._request("POST", f"{API_PREFIX}/plan", body=spec)

    def upload(self, local_path: Union[str, Path]) -> Dict[str, Any]:
        """
        Read a local file and upload its content via `POST /freevideo/agent/v1/media`.
        Never exposes local filesystem paths to the remote server.
        """
        source = Path(local_path).expanduser()
        if not source.is_file():
            raise FreeVideoApiError(422, "invalid_media", f"Readable local file not found: {source}")

        size = source.stat().st_size
        if size <= 0:
            raise FreeVideoApiError(422, "invalid_media", f"Local media file is empty: {source}")
        if size > MAX_UPLOAD_BYTES:
            raise FreeVideoApiError(413, "too_large", f"File exceeds {MAX_UPLOAD_BYTES} byte upload limit.")

        # Small/normal files use JSON base64 upload; large files use streaming multipart.
        if size * 4 // 3 + 4096 <= MAX_JSON_UPLOAD_BYTES:
            encoded_b64 = base64.b64encode(source.read_bytes()).decode("ascii")
            return self._request(
                "POST",
                f"{API_PREFIX}/media",
                body={"name": source.name, "data_base64": encoded_b64},
                timeout=max(self.timeout, 120.0),
            )

        suffix = source.suffix.lower()
        if not suffix or not suffix[1:].isalnum():
            raise FreeVideoApiError(422, "invalid_media", "Invalid media file extension.")

        boundary = "freevideo-" + secrets.token_hex(16)
        prefix = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="media{suffix}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("ascii")
        ending = f"\r\n--{boundary}--\r\n".encode("ascii")

        with source.open("rb") as stream:
            payload_bytes = prefix + stream.read() + ending

        return self._request(
            "POST",
            f"{API_PREFIX}/media",
            encoded=payload_bytes,
            content_type=f"multipart/form-data; boundary={boundary}",
            content_length=len(payload_bytes),
            timeout=max(self.timeout, 600.0),
        )

    def submit(self, spec: Dict[str, Any], takes: int = 1) -> Dict[str, Any]:
        """Submit a generation job (`POST /freevideo/agent/v1/jobs`) and return the job dict."""
        payload = dict(spec, takes=takes) if takes != 1 else dict(spec)
        resp = self._request("POST", f"{API_PREFIX}/jobs", body=payload)
        job = resp.get("job")
        return job if isinstance(job, dict) else resp

    def job(self, job_id: str, wait: float = 0) -> Dict[str, Any]:
        """Fetch job status (`GET /freevideo/agent/v1/jobs/{job_id}`) with optional long-poll."""
        clamped_wait = max(0.0, min(25.0, float(wait)))
        query = {"wait": round(clamped_wait, 2)} if clamped_wait > 0 else None
        resp = self._request(
            "GET",
            f"{API_PREFIX}/jobs/{urllib.parse.quote(str(job_id), safe='')}",
            query=query,
            timeout=max(self.timeout, clamped_wait + 5.0),
        )
        return _one_job(resp)

    def wait(
        self,
        job_id: str,
        timeout: float = 300,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        """
        Poll `GET /freevideo/agent/v1/jobs/{job_id}?wait=...` until the job reaches
        a terminal state (`succeeded`, `failed`, `cancelled`, `interrupted`) or timeout expires.
        """
        deadline = None if timeout is None else time.monotonic() + float(timeout)
        while True:
            left = 25.0 if deadline is None else max(0.0, min(25.0, deadline - time.monotonic()))
            view = self.job(job_id, wait=left)
            if on_progress is not None:
                on_progress(view)
            status = view.get("status")
            if status in DONE_STATUSES or (deadline is not None and time.monotonic() >= deadline):
                return view
            poll_ms = view.get("poll_after_ms")
            if isinstance(poll_ms, (int, float)) and poll_ms > 0 and left == 0:
                time.sleep(min(2.0, poll_ms / 1000.0))

    def download(self, view: Dict[str, Any], target_path: Union[str, Path]) -> Path:
        """
        Download a finished video/asset view via authenticated HTTP to `target_path`.
        Accepts either `{"url": "/freevideo/agent/v1/..."}` or a job dict with `result.video.url`.
        """
        if not self.is_configured():
            raise FreeVideoApiError(0, "not_configured", "FreeVideo URL or token is not configured.")

        rel_url = view.get("url")
        if not rel_url and isinstance(view.get("result"), dict):
            video_meta = view["result"].get("video")
            if isinstance(video_meta, dict):
                rel_url = video_meta.get("url")
        if not rel_url:
            raise FreeVideoApiError(422, "invalid_request", "Download view is missing a relative 'url' field.")

        target = Path(target_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        full_url = self._relative_url(str(rel_url))
        req = urllib.request.Request(
            full_url,
            method="GET",
            headers={
                "Authorization": f"Bearer {self.token}",
                "X-FreeVideo-Client": self.name,
            },
        )
        try:
            with self.opener.open(req, timeout=max(self.timeout, 300.0)) as resp, target.open("wb") as out:
                while True:
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
        except FreeVideoApiError:
            target.unlink(missing_ok=True)
            raise
        except urllib.error.HTTPError as err:
            target.unlink(missing_ok=True)
            raise FreeVideoApiError(err.code, "asset_unavailable", f"Asset download failed (HTTP {err.code}).") from None
        except urllib.error.URLError as err:
            target.unlink(missing_ok=True)
            raise FreeVideoApiError(0, "unreachable", f"Asset download server unreachable: {err.reason}") from None

        return target


# ------------------------------------------------------------------------------
# FreeVideo 6-Section CEO Prompt Builder (Apache-2.0 FreeVideo Spec Parity)
# ------------------------------------------------------------------------------


def _sanitize_positive_text(text: str) -> str:
    """
    Convert negative phrasing to positive phrasing and remove negation tokens
    (`no`, `not`, `never`, `without`, `nobody`, contractions) per FreeVideo rule 8.
    """
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    for pattern, replacement in _POSITIVE_REWRITES:
        cleaned = pattern.sub(replacement, cleaned)
    cleaned = _NEGATION_WORDS_RE.sub("", cleaned)
    # Remove stray quotes inside spoken/visual text so FreeVideo never renders spurious captions.
    cleaned = cleaned.replace('"', "").replace("“", "").replace("”", "")
    # Collapse duplicate whitespace and tidy punctuation spacing.
    cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    cleaned = re.sub(r"^[,;:\-]+\s*", "", cleaned).strip()
    return cleaned


def _pace_english_speech(text: str, duration_sec: float, words_per_sec: float = 2.0) -> str:
    """
    Enforce FreeVideo's ~2 words/second English speech pacing budget so lines
    fit comfortably within a shot without rushing or mid-word cutoff.
    """
    cleaned = _sanitize_positive_text(text)
    if not cleaned:
        return ""
    words = cleaned.split()
    max_words = max(2, int(round(duration_sec * words_per_sec)))
    if len(words) <= max_words:
        result = " ".join(words)
    else:
        trimmed = words[:max_words]
        # Prefer ending cleanly if punctuation occurs near the boundary.
        result = " ".join(trimmed).rstrip(",;:-")
    if result and result[-1] not in ".!?":
        result += "."
    return result


def _format_timestamp(seconds: float) -> str:
    """Format cut timestamp as `MM:SS.mmm` (FreeVideo `[Shot N] At 00:03.000` contract)."""
    mins = int(seconds // 60)
    secs = seconds - mins * 60
    return f"{mins:02d}:{secs:06.3f}"


def _plan_shot_windows(total_seconds: int) -> List[Tuple[float, float]]:
    """
    Split `total_seconds` into consecutive 2.0s-4.0s shot windows matching
    FreeVideo's cut pacing guideline.
    """
    dur = max(4, min(20, int(total_seconds)))
    n_shots = max(2, min(dur // 2, int(round(dur / 3.0))))
    step = dur / n_shots
    windows: List[Tuple[float, float]] = []
    for idx in range(n_shots):
        start = round(idx * step, 3)
        end = round(dur if idx == n_shots - 1 else (idx + 1) * step, 3)
        windows.append((start, end))
    return windows


def _split_dialogue_across_shots(brief: Dict[str, Any], windows: List[Tuple[float, float]]) -> List[str]:
    """Allocate paced English spoken lines (~2 words/sec) across planned shots."""
    raw_segments = [
        str(brief.get("hook_narration") or "").strip(),
        str(brief.get("body_narration") or "").strip(),
        str(brief.get("call_to_action") or "").strip(),
    ]
    headline = str(brief.get("title") or brief.get("headline") or "New AI architecture release").strip()
    non_empty = [_sanitize_positive_text(s) for s in raw_segments if _sanitize_positive_text(s)]
    if not non_empty:
        non_empty = [_sanitize_positive_text(headline)]

    # Flatten into words and budget strictly <= 2 words/sec per shot.
    all_words = " ".join(non_empty).split()
    lines: List[str] = []
    cursor = 0
    for idx, (start, end) in enumerate(windows):
        shot_dur = max(2.0, end - start)
        budget = max(2, int(round(shot_dur * 2.0)))
        if cursor < len(all_words):
            chunk_words = all_words[cursor : cursor + budget]
            cursor += len(chunk_words)
            line = _pace_english_speech(" ".join(chunk_words), shot_dur)
        else:
            fallback_src = non_empty[min(idx, len(non_empty) - 1)]
            line = _pace_english_speech(fallback_src, shot_dur)
        lines.append(line)
    return lines


def _build_broll_prompt(text: str, seconds: int = 6) -> str:
    """Ensure direct string B-roll prompts obey positive-only & unmarked-prop guards."""
    cleaned = _sanitize_positive_text(text)
    if "detailed_description:" in cleaned or "integrated_multimodal_description:" in cleaned:
        return cleaned
    windows = _plan_shot_windows(seconds)
    cut_ts = _format_timestamp(windows[1][0]) if len(windows) > 1 else "00:03.000"
    return (
        f"integrated_multimodal_description: [Shot 1] Live-action, cinematic high-definition vertical footage "
        f"depicting {cleaned}. Smooth unmarked matte surfaces, neutral unbranded hardware, crisp volumetric studio lighting, "
        f"camera glides forward with small amplitude at slow speed. "
        f"[Shot 2] At {cut_ts}, camera arcs smoothly into a detailed close-up of glowing optical circuits and "
        f"clean architectural reflections with sharp depth of field.\n\n"
        "overall_soundscape: Subtle low-frequency datacenter hum and clean ambient studio air.\n\n"
        "non_diegetic_music: N/A"
    )


def generate_freevideo_clip(
    prompt_or_brief: Union[str, Dict[str, Any]],
    output_path: Path,
    aspect: str = "9:16",
    seconds: int = 6,
    ref_image: Optional[Path] = None,
    ref_audio: Optional[Path] = None,
    *,
    persona: Optional[Dict[str, Any]] = None,
    client: Optional[FreeVideoClient] = None,
    wait_timeout: float = 300.0,
) -> bool:
    """
    Generate a video clip via a remote FreeVideo GPU server and save it to `output_path`.

    Returns `False` immediately whenever `FREEVIDEO_URL`/`FREEVIDEO_TOKEN` are unset
    or the remote server is unreachable/unready, enabling seamless local fallback.
    """
    fv = client if client is not None else FreeVideoClient()
    if not fv.is_configured():
        logger.debug("[FreeVideo] Not configured (FREEVIDEO_URL/FREEVIDEO_TOKEN empty); skipping.")
        return False

    health = fv.health_check()
    if not health.get("ok") or not health.get("ready"):
        logger.info(
            "[FreeVideo] Server unavailable or not ready (%s); falling back locally.",
            health.get("error", "unready"),
        )
        return False

    has_audio = bool(ref_audio and Path(ref_audio).is_file())
    if ref_image is not None or has_audio:
        # Policy: never animate a still image or lip-sync narration (talking-head deepfakes).
        logger.warning("[FreeVideo] Refusing reference image/audio: only abstract b-roll is allowed.")
        return False
    if isinstance(prompt_or_brief, dict):
        headline = str(prompt_or_brief.get("title") or prompt_or_brief.get("headline") or "AI technology")
        prompt_text = _build_broll_prompt(headline, seconds=seconds)
    else:
        prompt_text = _build_broll_prompt(str(prompt_or_brief), seconds=seconds)

    spec: Dict[str, Any] = {
        "prompt": prompt_text,
        "aspect": str(aspect),
        "seconds": int(seconds),
    }

    try:
        references: List[Dict[str, Any]] = []
        if ref_image is not None and Path(ref_image).is_file():
            uploaded_img = fv.upload(Path(ref_image))
            if uploaded_img.get("file"):
                references.append({"file": uploaded_img["file"]})
        if ref_audio is not None and Path(ref_audio).is_file():
            uploaded_aud = fv.upload(Path(ref_audio))
            if uploaded_aud.get("file"):
                references.append({"file": uploaded_aud["file"]})
        if references:
            spec["media"] = {"references": references}

        # Validate plan before submitting GPU job.
        fv.plan(spec)

        job = fv.submit(spec)
        job_id = job.get("id")
        if not job_id:
            logger.warning("[FreeVideo] Submit response missing job id: %r", job)
            return False

        done = fv.wait(str(job_id), timeout=wait_timeout)
        if done.get("status") != "succeeded":
            logger.warning(
                "[FreeVideo] Job %s ended with status=%r; falling back locally.",
                job_id,
                done.get("status"),
            )
            return False

        video_view = (done.get("result") or {}).get("video") if isinstance(done.get("result"), dict) else None
        if not isinstance(video_view, dict) or not video_view.get("url"):
            logger.warning("[FreeVideo] Succeeded job %s missing downloadable video view.", job_id)
            return False

        target = Path(output_path)
        fv.download(video_view, target)
        return target.exists() and target.stat().st_size > 0
    except FreeVideoApiError as err:
        logger.warning("[FreeVideo] Remote generation failed (%s); falling back locally.", err)
        return False
    except Exception as exc:  # noqa: BLE001
        logger.warning("[FreeVideo] Unexpected error during clip generation (%s); falling back locally.", exc)
        return False
