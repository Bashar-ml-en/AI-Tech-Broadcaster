"""
Daily Story brief (research spec: Stories retain followers; 5-8 frames/day).

Instead of one 3-slide Story per news item, the account posts ONE daily brief:
  F1 strongest story (no logo intro), F2-F4 one story each (<=25 words),
  F5 native poll, F6 "today's Reel" teaser, F7 reply/DM prompt.

It only summarises posts that were already published today, so every line has
already passed fact-grounding and the quality gate; the brief adds no new claims.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("story_brief")

ROOT_DIR = Path(__file__).resolve().parent.parent
LIVE_STATUSES = ("published", "partial")  # drafts are not public yet


def _live_statuses() -> tuple:
    # Dry runs have no live posts; they may brief simulated ones (never set in production).
    if os.getenv("STORY_BRIEF_INCLUDE_SIMULATED", "").strip().lower() in ("1", "true", "yes"):
        return LIVE_STATUSES + ("simulated",)
    return LIVE_STATUSES


def _db() -> str:
    return os.getenv("DATABASE_PATH", str(ROOT_DIR / "storage" / "published_history.db"))


def _trim_words(text: str, n: int = 25) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    words = first.split()
    return first if len(words) <= n else " ".join(words[:n]).rstrip(",;:") + "…"


def todays_items(now: Optional[float] = None, limit: int = 4) -> List[Dict[str, Any]]:
    """Reels/posts published in the last STORY_BRIEF_WINDOW_HOURS (24), strongest first.
    A rolling window, not the UTC calendar day: the brief posts in the audience's evening, and a
    UTC day boundary in the middle of their day used to hide the morning's reel."""
    now = now or time.time()
    hours = float(os.getenv("STORY_BRIEF_WINDOW_HOURS", "24"))
    since = datetime.fromtimestamp(now - hours * 3600, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    try:
        with sqlite3.connect(_db()) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id, source_url, headline, format_type, hook_narration, body_narration, call_to_action, "
                "publish_status, post_payload, created_at FROM posts "
                "WHERE format_type IN ('reel','post') AND created_at >= ? ORDER BY id DESC",
                (since,),
            ).fetchall()
    except sqlite3.Error:
        return []
    items = []
    for r in rows:
        if (r["publish_status"] or "") not in _live_statuses():
            continue
        try:
            payload = json.loads(r["post_payload"] or "{}")
        except (TypeError, ValueError):
            payload = {}
        score = float(((payload.get("curation") or {}).get("total")) or 0)
        from src.persona_manager import detect_persona
        brief = payload.get("brief") or {}
        # The plain-language verdict reads better in a 2-second Story frame than the reel's hook,
        # which may lean on jargon (10722: "Qwen4Exp Blackwell FP8 QSA").
        plain = str(brief.get("send_line") or "").strip()
        items.append({
            "post_id": r["id"], "format": r["format_type"], "title": r["headline"],
            "summary": _trim_words(plain or r["hook_narration"] or r["body_narration"] or r["headline"]),
            "verified_text": _verified_text(r, brief),
            "lab": detect_persona(r["headline"], r["source_url"]).get("lab", "AI"),
            "source_url": r["source_url"], "question": r["call_to_action"] or "", "score": score,
        })
    items.sort(key=lambda x: x["score"], reverse=True)
    return items[:limit]


def _verified_text(row: Any, brief: Dict[str, Any]) -> str:
    """Everything the recapped reel said, which already passed the quality gate. The brief only
    restates it, so this is what the brief's own fact check must compare against."""
    from src.source_engine import publisher_for_url
    parts = [row["headline"], row["hook_narration"], row["body_narration"], row["call_to_action"],
             brief.get("send_line"), brief.get("proof_text"), " ".join(brief.get("on_screen_points") or [])]
    pub = publisher_for_url(row["source_url"] or "")
    if pub:
        parts.append(f"Publisher: {pub}")
    parts.append(f"Source: {row['source_url']}")
    return "\n".join(str(p) for p in parts if p)


def _poll_for(item: Dict[str, Any]) -> Dict[str, str]:
    q = item.get("question") or ""
    m = re.search(r"^(.*?)\[A\]\s*(.+?)\s*\[B\]\s*(.+)$", q)
    if m:
        return {"question": m.group(1).strip() or "Your take?", "a": m.group(2).strip()[:30], "b": m.group(3).strip()[:30]}
    return {"question": f"Will you try this? {item['title'][:60]}", "a": "Yes, today", "b": "Not yet"}


def build_brief(now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    items = todays_items(now)
    if len(items) < int(os.getenv("STORY_BRIEF_MIN_ITEMS", "1")):
        return None
    reel = next((i for i in items if i["format"] == "reel"), None)
    return {
        "items": items[:4],
        "poll": _poll_for(items[0]),
        "reel_teaser": {"title": reel["title"]} if reel else None,
        "cta": "Reply with the AI update you want explained next.",
    }


def run_daily_brief(now: Optional[float] = None) -> Dict[str, Any]:
    """Render and dispatch today's Story brief. Never raises."""
    now = now or time.time()
    brief = build_brief(now)
    if not brief:
        return {"status": "skipped", "reason": "fewer than STORY_BRIEF_MIN_ITEMS published today"}
    try:
        from src import carousel_generator, pipeline
        from src.caption_writer import write_captions

        render = getattr(carousel_generator, "generate_daily_story_brief", None)
        if render is None:
            return {"status": "skipped", "reason": "daily brief renderer unavailable"}
        day = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")
        frames = render(brief["items"], brief["poll"], brief["reel_teaser"], brief["cta"],
                        output_prefix=f"story_brief_{day}")
        if not frames:
            return {"status": "skipped", "reason": "renderer returned no frames"}
        media_refs = [pipeline.stage_media_asset(f, f"renders/{Path(f).name}") for f in frames]
        top = brief["items"][0]
        title = f"AI Daily Brief: {top['title']}"
        summaries = " ".join(i["summary"] for i in brief["items"])
        verified = "\n\n".join(i.get("verified_text") or i["summary"] for i in brief["items"])
        captions = write_captions(
            {"title": title, "hook": top["summary"], "mechanism": "", "implication": "",
             "proof": "", "question": brief["poll"]["question"], "send_line": ""},
            url=top["source_url"], lab=top["lab"], fmt="story")
        source_url = f"{top['source_url']}#daily-brief-{day}"  # unique per day; domain stays allowlisted
        post_id = pipeline._record_post_in_db(
            source_url=source_url, headline=title, format_type="story",
            media_url=media_refs[0].get("public_url") or f"/media/{Path(frames[0]).name}",
            hook=top["summary"], body=summaries, cta=brief["cta"], captions=captions,
            payload={"brief": {"format": "story", "deck_type": "daily_brief"}, "story_brief": brief, "frames": frames},
        )
        if not post_id:
            return {"status": "failed", "reason": "db_record_failed"}
        res = pipeline._evaluate_and_dispatch_asset(
            post_id=post_id, source_url=source_url, headline=title, format_type="story",
            hook=top["summary"], body=summaries, cta=brief["cta"], captions=captions,
            media_refs=media_refs, source_text=verified, target_chats=[], deck_type="daily_brief",
        )
        return {"status": (res or {}).get("overall", "unknown"), "post_id": post_id, "frames": len(frames)}
    except Exception as exc:
        logger.exception("[StoryBrief] failed: %s", exc)
        return {"status": "error", "error": str(exc)[:200]}
