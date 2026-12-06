"""
Single account / platform registry for the distribution layer.

Every publishing destination is a ``PlatformAdapter`` in ``REGISTRY``. The adapter wraps
the existing publisher module function (behaviour unchanged) and knows:

- ``is_configured()``   credentials present (the publisher module's own check)
- ``supports(fmt)``     whether the platform can take this format_type (natively or by conversion)
- ``publish(post_record, media_refs, publish_mode=None, **opts)``  call the raw publisher
- ``health(live_ping=False)``  the platform_connect health entry for this platform

Publisher functions are resolved lazily (``getattr(module, name)`` on each call) so
monkeypatching ``src.publisher_x.publish_to_x`` etc. keeps working in tests.

The generic NOT_CONFIGURED / unsupported-format handling lives in
``src.publisher_autonomous._run_platform_worker``; ``publish()`` itself is the raw call.
"""

from __future__ import annotations

import importlib
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Optional

from src.publish_types import MediaRef, PlatformResult

logger = logging.getLogger("platform_registry")

DEFAULT_ENABLED_PLATFORMS = "facebook,instagram,threads,tiktok"
ALL_FORMATS: FrozenSet[str] = frozenset({"reel", "video", "post", "story"})

InvokeFn = Callable[["PlatformAdapter", Dict[str, Any], List[MediaRef], str, Dict[str, Any]], PlatformResult]


def _resolve(dotted: str) -> Callable[..., Any]:
    module_name, attr = dotted.rsplit(":", 1)
    return getattr(importlib.import_module(module_name), attr)


def normalize_format(post_record: Dict[str, Any]) -> str:
    return str(post_record.get("format_type") or "post").lower()


@dataclass
class PlatformAdapter:
    name: str
    publish_fn: str                      # "module:function"
    configured_fn: str                   # "module:function"
    formats: FrozenSet[str]              # formats the platform takes natively
    invoke: InvokeFn
    not_configured_message: str
    converts_formats: bool = False       # can convert other formats (TikTok auto-MP4)
    unsupported_note: str = "{name}_unsupported_format (got {fmt})"
    options: Dict[str, Any] = field(default_factory=dict)

    def is_configured(self) -> bool:
        try:
            return bool(_resolve(self.configured_fn)())
        except Exception as exc:  # a broken credential check must never crash dispatch
            logger.warning("[Registry] %s configuration check failed: %s", self.name, exc)
            return False

    def supports(self, format_type: Optional[str]) -> bool:
        fmt = str(format_type or "post").lower()
        return fmt in self.formats or self.converts_formats

    def publish(
        self,
        post_record: Dict[str, Any],
        media_refs: Optional[List[MediaRef]] = None,
        publish_mode: Optional[str] = None,
        **opts: Any,
    ) -> PlatformResult:
        from src.publish_types import live_publishing_allowed
        if not live_publishing_allowed():
            # Kill switch: PUBLISH_MODE is the master switch. A caller-supplied mode can
            # never turn it on, and the real publisher is never called.
            return PlatformResult(
                platform=self.name,  # type: ignore[typeddict-item]
                status="simulated",
                mode="simulated",
                attempts=0,
                latency_ms=0,
                note="publish_mode_not_live",
            )
        mode = (publish_mode or os.getenv("PUBLISH_MODE", "simulate")).strip().lower()
        result = self.invoke(self, post_record, list(media_refs or []), mode, opts)
        try:  # link-in-first-comment for platforms whose captions are link-free
            from src.first_comment import post_first_comment
            note = post_first_comment(self.name, dict(result or {}), post_record)
            if self.name == "facebook":
                from src.first_comment import label_facebook_ai
                note = " ".join(x for x in (note, label_facebook_ai(dict(result or {}))) if x)
            if note and isinstance(result, dict):
                result["note"] = f"{result.get('note') or ''} {note}".strip()
        except Exception:  # never let the comment affect the publish result
            pass
        return result

    def health(self, live_ping: bool = False) -> Dict[str, Any]:
        try:
            from src.platform_connect import check_all
            return dict(check_all(live_ping=live_ping).get(self.name) or {})
        except Exception as exc:
            return {"status": "unknown", "note": f"health check unavailable: {str(exc)[:120]}"}

    def unsupported_result(self, fmt: str, publish_mode: str) -> PlatformResult:
        return PlatformResult(
            platform=self.name,  # type: ignore[typeddict-item]
            status="skipped",
            mode="live" if publish_mode == "live" else "simulated",
            error_code="UNSUPPORTED_FORMAT",
            attempts=0,
            latency_ms=0,
            note=self.unsupported_note.format(name=self.name, fmt=fmt),
        )

    def not_configured_result(self) -> PlatformResult:
        return PlatformResult(
            platform=self.name,  # type: ignore[typeddict-item]
            status="failed",
            mode="live",
            error_code="NOT_CONFIGURED",
            error_message=self.not_configured_message,
            attempts=1,
            latency_ms=0,
        )


# ---------------------------------------------------------------------------
# Per-platform invocation (exact call shapes of the previous dispatcher)
# ---------------------------------------------------------------------------

def _invoke_facebook(a: PlatformAdapter, rec: Dict[str, Any], media: List[MediaRef], mode: str,
                     opts: Dict[str, Any]) -> PlatformResult:
    fn = _resolve(a.publish_fn)
    if opts.get("allow_local_binary"):
        return fn(rec, media_refs=media, allow_local_binary=True)
    return fn(rec, media_refs=media)


def _invoke_media_refs(a: PlatformAdapter, rec: Dict[str, Any], media: List[MediaRef], mode: str,
                       opts: Dict[str, Any]) -> PlatformResult:
    return _resolve(a.publish_fn)(rec, media_refs=media)


def _invoke_threads(a: PlatformAdapter, rec: Dict[str, Any], media: List[MediaRef], mode: str,
                    opts: Dict[str, Any]) -> PlatformResult:
    return _resolve(a.publish_fn)(rec, media=media)


def _invoke_youtube(a: PlatformAdapter, rec: Dict[str, Any], media: List[MediaRef], mode: str,
                    opts: Dict[str, Any]) -> PlatformResult:
    video = next((m for m in media if str(m.get("local_path", "")).lower().endswith(".mp4")), None)
    return _resolve(a.publish_fn)(rec, media=video)


def _invoke_tiktok(a: PlatformAdapter, rec: Dict[str, Any], media: List[MediaRef], mode: str,
                   opts: Dict[str, Any]) -> PlatformResult:
    """
    Dispatcher path (default): first media ref is primary; in live/auto with TikTok
    configured, a non-reel post is auto-compiled to MP4 (or an existing MP4 is used)
    and conversion is allowed. publish_to_tiktok itself enforces the cooldown.

    ``allow_format_conversion=True`` (heal path): media was already prepared; prefer the
    first MP4 ref, else the first ref, and skip the auto-compile step.
    """
    fn = _resolve(a.publish_fn)
    if opts.get("allow_format_conversion"):
        primary = next((m for m in media if str(m.get("local_path", "")).endswith(".mp4")), None)
        if not primary and media:
            primary = media[0]
        return fn(rec, media=primary, allow_format_conversion=True)

    primary_media: Optional[MediaRef] = media[0] if media else None
    allow_conv = False
    if (
        "PYTEST_CURRENT_TEST" not in os.environ
        and mode in ("live", "auto")
        and a.is_configured()
        and rec.get("format_type") != "reel"
    ):
        has_mp4 = bool(
            primary_media
            and primary_media.get("local_path")
            and str(primary_media["local_path"]).lower().endswith(".mp4")
            and Path(primary_media["local_path"]).exists()
        )
        if not has_mp4:
            try:
                from src.video_synthesizer import synthesize_broadcast_video_sync
                pid = rec.get("id", int(time.time()))
                headline = rec.get("headline", "AI Tech Broadcast")
                summary = rec.get("summary_text") or headline
                brief_data = {
                    "headline": headline,
                    "hook_narration": headline,
                    "body_narration": summary,
                    "call_to_action": "Follow for daily AI updates.",
                }
                mp4_path = synthesize_broadcast_video_sync(brief_data, f"auto_tt_reel_{pid}_{int(time.time())}")
                if mp4_path and Path(mp4_path).exists():
                    primary_media = {"local_path": mp4_path, "hosted": False}
                    allow_conv = True
            except Exception as synth_err:
                logger.warning("[Dispatcher] TikTok auto-video compilation failed: %s", synth_err)
        else:
            allow_conv = True

    return fn(rec, media=primary_media, allow_format_conversion=allow_conv)


REGISTRY: Dict[str, PlatformAdapter] = {
    "facebook": PlatformAdapter(
        name="facebook",
        publish_fn="src.publisher_meta:publish_to_facebook",
        configured_fn="src.publisher_meta:is_meta_configured",
        formats=ALL_FORMATS,
        invoke=_invoke_facebook,
        not_configured_message="Meta credentials missing in live mode.",
    ),
    "instagram": PlatformAdapter(
        name="instagram",
        publish_fn="src.publisher_meta:publish_to_instagram",
        configured_fn="src.publisher_composio:is_instagram_configured",  # Composio or Meta token
        formats=ALL_FORMATS,
        invoke=_invoke_media_refs,
        not_configured_message="Meta credentials missing in live mode.",
    ),
    "threads": PlatformAdapter(
        name="threads",
        publish_fn="src.publisher_threads:publish_to_threads",
        configured_fn="src.publisher_threads:is_threads_configured",
        formats=ALL_FORMATS,  # unknown formats fall back to TEXT inside the publisher
        invoke=_invoke_threads,
        not_configured_message="Threads credentials missing in live mode.",
    ),
    "tiktok": PlatformAdapter(
        name="tiktok",
        publish_fn="src.publisher_tiktok:publish_to_tiktok",
        configured_fn="src.publisher_tiktok:is_tiktok_configured",
        formats=frozenset({"reel"}),
        converts_formats=True,  # non-reels: auto-MP4 when live/auto+configured, else FORMAT_UNSUPPORTED skip
        invoke=_invoke_tiktok,
        not_configured_message="TikTok credentials missing in live mode.",
    ),
    "x": PlatformAdapter(
        name="x",
        publish_fn="src.publisher_x:publish_to_x",
        configured_fn="src.publisher_x:is_x_configured",
        formats=ALL_FORMATS,
        invoke=_invoke_media_refs,
        not_configured_message="X (Twitter) credentials missing in live mode.",
    ),
    "youtube": PlatformAdapter(
        name="youtube",
        publish_fn="src.publisher_youtube:publish_to_youtube",
        configured_fn="src.publisher_youtube:is_youtube_configured",
        formats=frozenset({"reel", "video"}),
        invoke=_invoke_youtube,
        not_configured_message="YOUTUBE_CLIENT_ID/SECRET/REFRESH_TOKEN missing.",
        unsupported_note="youtube_shorts_only_reels (got {fmt})",
    ),
}


def get(name: str) -> Optional[PlatformAdapter]:
    return REGISTRY.get(str(name or "").strip().lower())


def enabled_platforms(raw: Optional[str] = None) -> List[str]:
    """ENABLED_PLATFORMS parsed in order (lowercased, blanks dropped, duplicates removed).

    Unknown names are kept so the dispatcher can report them as UNKNOWN_PLATFORM.
    """
    value = raw if raw is not None else os.getenv("ENABLED_PLATFORMS", DEFAULT_ENABLED_PLATFORMS)
    out: List[str] = []
    for part in value.split(","):
        p = part.strip().lower()
        if p and p not in out:
            out.append(p)
    return out


def accounts_overview(live_ping: bool = False) -> Dict[str, Dict[str, Any]]:
    """Per-platform {configured, enabled, supports_formats, converts_formats, health, note, account_name}.

    ``configured`` is the publisher module's own check (what the dispatcher uses); the
    health fields come from platform_connect.check_all (secrets already redacted there).
    """
    enabled = set(enabled_platforms())
    try:
        from src.platform_connect import check_all
        checks = check_all(live_ping=live_ping)
    except Exception as exc:
        logger.warning("[Registry] platform_connect.check_all failed: %s", exc)
        checks = {}

    overview: Dict[str, Dict[str, Any]] = {}
    for name, adapter in REGISTRY.items():
        chk = checks.get(name) or {}
        overview[name] = {
            "configured": adapter.is_configured(),
            "enabled": name in enabled,
            "supports_formats": sorted(adapter.formats),
            "converts_formats": adapter.converts_formats,
            "health": chk.get("status", "unknown"),
            "note": chk.get("note", "" if chk else "health check unavailable"),
            "account_name": chk.get("account_name"),
        }
    return overview
