"""
AI Tech Broadcaster - Unified Data Types and Platform Contracts
Shared type definitions for autonomous publishing across Meta, Threads, TikTok, and media staging.
"""

import os
from typing import TypedDict, Literal, Optional, List, Dict, Any

# Platform publishing status states.
# "draft" = content was delivered somewhere the creator must still act on (e.g. TikTok
# Creator Inbox). It is NOT live, has no public permalink, and must never be counted
# as published or have insights collected for it.
Status = Literal["published", "draft", "simulated", "skipped", "failed"]
OverallStatus = Literal["published", "partial", "draft", "simulated", "failed", "blocked"]

STATUS_PUBLISHED = "published"
STATUS_DRAFT = "draft"
STATUS_SIMULATED = "simulated"
STATUS_SKIPPED = "skipped"
STATUS_FAILED = "failed"

# Legacy rows (before STATUS_DRAFT existed) recorded TikTok inbox drafts as
# status="published" with one of these notes.
_LEGACY_DRAFT_NOTE_PREFIXES = ("inbox_draft",)


def effective_publish_mode() -> str:
    """PUBLISH_MODE as live/auto when explicitly set so; anything else (unset, typo) is simulate."""
    mode = os.getenv("PUBLISH_MODE", "simulate").strip().lower()
    return mode if mode in ("live", "auto") else "simulate"


def live_publishing_allowed() -> bool:
    """True only when PUBLISH_MODE is explicitly live or auto; unset or unknown means simulate."""
    return effective_publish_mode() != "simulate"


def is_draft_result(entry: Optional[Dict[str, Any]]) -> bool:
    """True when a platform result is a draft (new STATUS_DRAFT or legacy inbox-draft note)."""
    if not isinstance(entry, dict):
        return False
    status = str(entry.get("status") or "").strip().lower()
    if status == STATUS_DRAFT:
        return True
    note = str(entry.get("note") or "").strip().lower()
    if status in (STATUS_PUBLISHED, STATUS_SKIPPED) and note.startswith(_LEGACY_DRAFT_NOTE_PREFIXES):
        return True
    return status == STATUS_SKIPPED and note == "already_drafted"


def is_live_published_result(entry: Optional[Dict[str, Any]]) -> bool:
    """True only for genuinely live-published platform results (drafts/simulations excluded)."""
    if not isinstance(entry, dict) or is_draft_result(entry):
        return False
    status = str(entry.get("status") or "").strip().lower()
    note = str(entry.get("note") or "").strip().lower()
    mode = str(entry.get("mode") or "live").strip().lower()
    if mode == "simulated":
        return False
    return status == STATUS_PUBLISHED or (status == STATUS_SKIPPED and note == "already_published")


PlatformName = Literal["facebook", "instagram", "threads", "tiktok", "telegram", "x", "youtube"]


class MediaRef(TypedDict, total=False):
    """Reference to local and staged media assets."""
    local_path: str
    public_url: Optional[str]
    hosted: bool
    content_type: str
    duration_sec: Optional[float]
    width: Optional[int]
    height: Optional[int]


class PlatformResult(TypedDict, total=False):
    """Result of dispatching to a single platform."""
    platform: PlatformName
    status: Status
    mode: Literal["live", "simulated"]
    remote_id: Optional[str]
    # Platform-native public content id when known (e.g. TikTok video id, distinct
    # from the publish_id stored in remote_id). Used for insights lookups.
    video_id: Optional[str]
    permalink: Optional[str]
    error_code: Optional[str]
    error_message: Optional[str]
    attempts: int
    latency_ms: int
    note: Optional[str]
    request_preview: Optional[Dict[str, Any]]
    # Correlation id of the run/cycle that produced this result (src/runlog.py).
    run_id: Optional[str]


class DispatchResult(TypedDict):
    """Aggregated outcome from the master autonomous dispatcher."""
    post_id: int
    overall: OverallStatus
    results: List[PlatformResult]
    timestamp: int


class QualityCheckItem(TypedDict):
    name: str
    passed: bool
    detail: str


class JudgeBreakdown(TypedDict, total=False):
    score: float
    grounded: bool
    source_tier: Optional[str]
    hook_strength: Optional[float]
    technical_depth: Optional[float]
    retention_pacing: Optional[float]
    debate_cta: Optional[float]
    notes: Optional[str]
    details: Optional[List[str]]


class JudgeScorecard(TypedDict, total=False):
    reality_score: float
    quality_score: float
    composite_score: float
    passed: bool
    reality_judge: JudgeBreakdown
    quality_judge: JudgeBreakdown
    summary: str


class GateResult(TypedDict):
    decision: Literal["pass", "block"]
    checks: List[QualityCheckItem]
    reason: Optional[str]
    scorecard: Optional[JudgeScorecard]


class ReachDiagnostic(TypedDict, total=False):
    post_id: int
    format_type: str
    headline: str
    views: int
    impressions: int
    dropoff_at_3s_pct: float
    completion_rate_pct: float
    engagement_rate_pct: float
    shares: int
    saves: int
    distribution_tier: Literal["viral", "solid", "underperforming", "suppressed"]
    diagnosed_bottlenecks: List[str]
    improvement_recommendations: List[str]


class LearnedRule(TypedDict, total=False):
    rule_id: str
    category: Literal["hook", "retention", "cta", "visual", "timing", "grounding"]
    directive: str
    rationale: str
    confidence: float
    discovered_from_post_id: Optional[int]
    created_at: str

