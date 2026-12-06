"""
Community Engagement & Inbox Engine for AI Tech Broadcaster (@Eraof_Ai).

Responsibilities:
- Manage SQLite `community_inbox` schema with strict (platform, comment_id) deduplication.
- Classify incoming comments into QUESTION | TECH_DEBATE | PRAISE | CRITICISM | SPAM | VIP.
- Draft concise, technically grounded replies strictly in the `@Eraof_Ai` brand voice,
  with hard guards blocking first-person CEO impersonation.
- Ingest new comments from recent published posts into `pending` human-review status ONLY.
- Export human-edited and human-discarded reply lessons for `repair_engine.py`.

Safety invariants:
- NEVER replies autonomously — all ingested rows start in `status='pending'`.
- NEVER auto-deletes or auto-hides spam — spam is flagged for human review only.
- NEVER impersonates real-world CEOs or lab employees in follower comments.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import httpx
from dotenv import load_dotenv

from src.comment_clients import SUPPORTED_COMMENT_PLATFORMS, fetch_new_comments

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=ROOT_DIR / "config" / ".env")

logger = logging.getLogger("community_engine")

BRAND_HANDLE = "@Eraof_Ai"
VIP_FOLLOWER_THRESHOLD = 10_000
VALID_INTENTS = ("QUESTION", "TECH_DEBATE", "PRAISE", "CRITICISM", "SPAM", "VIP")

# Real-world tech CEOs / founders that must NEVER be impersonated in comments
CEO_NAMES = (
    "Sundar Pichai",
    "Demis Hassabis",
    "Sam Altman",
    "Jensen Huang",
    "Dario Amodei",
    "Daniela Amodei",
    "Mark Zuckerberg",
    "Liang Wenfeng",
    "Elon Musk",
    "Satya Nadella",
    "Tim Cook",
    "Lisa Su",
    "Andy Jassy",
    "Mustafa Suleyman",
    "Arthur Mensch",
    "Greg Brockman",
    "Ilya Sutskever",
)

_CEO_ALT = "|".join(re.escape(name).replace(r"\ ", r"\s+") for name in CEO_NAMES)

_IMPERSONATION_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(rf"\b(?:{_CEO_ALT})\s+(?:here|speaking)\b", re.IGNORECASE),
    re.compile(
        rf"\b(?:i\s+am|i'm|this\s+is|my\s+name\s+is|speaking\s+as)\s+(?:{_CEO_ALT})\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?:^|[\n—–\-~])\s*(?:{_CEO_ALT})\s*$",
        re.IGNORECASE | re.MULTILINE,
    ),
    re.compile(
        r"\bas\s+(?:the\s+)?(?:ceo|founder|co-founder|president|chairman)\s+of\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bi(?:'m|\s+am)\s+(?:the\s+)?(?:ceo|founder|co-founder|president|chairman)\s+of\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bspeaking\s+as\s+(?:the\s+)?(?:ceo|founder|co-founder|president|chairman)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:my|our)\s+(?:team|engineers|researchers|company|lab)\s+at\s+"
        r"(?:google|deepmind|openai|anthropic|nvidia|meta|deepseek|xai|microsoft|apple|amd)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bhere\s+at\s+(?:google|deepmind|openai|anthropic|nvidia|meta|deepseek|xai|microsoft)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bwe\s+at\s+(?:google|deepmind|openai|anthropic|nvidia|meta|deepseek|xai|microsoft)\b",
        re.IGNORECASE,
    ),
)

_SPAM_PHRASES = (
    "dm me",
    "whatsapp",
    "telegram me",
    "crypto",
    "forex",
    "guaranteed profit",
    "100x",
    "airdrop",
    "click my bio",
    "link in bio",
    "check my bio",
    "free followers",
    "buy followers",
    "promo code",
    "make money fast",
    "earn $",
    "cashapp",
    "investment opportunity",
    "binary options",
    "recover your account",
    "hacked account",
    "send me a message for",
    "t.me/",
    "wa.me/",
    "bit.ly/",
    "tinyurl.com/",
)

_CRITICISM_PHRASES = (
    "clickbait",
    "inaccurate",
    "completely wrong",
    "you got this wrong",
    "this is wrong",
    "this is false",
    "misleading",
    "garbage",
    "trash",
    "nonsense",
    "terrible",
    "bad take",
    "stop posting",
    "fake news",
    "biased",
    "overrated",
    "disappointed",
    "error in slide",
    "wrong benchmark",
    "wrong number",
)

_PRAISE_PHRASES = (
    "great breakdown",
    "great post",
    "great video",
    "awesome",
    "love this",
    "amazing",
    "super helpful",
    "very helpful",
    "helpful",
    "thank you",
    "thanks",
    "solid breakdown",
    "best explanation",
    "well explained",
    "brilliant",
    "insightful",
    "keep it up",
    "super clear",
    "clear explanation",
    "followed",
    "🔥",
    "👏",
    "🙌",
)

_TECH_TERMS = (
    "kv-cache",
    "kv cache",
    "vram",
    "latency",
    "throughput",
    "moe",
    "dense",
    "fp8",
    "int4",
    "quantization",
    "transformer",
    "attention",
    "flashattention",
    "fine-tuning",
    "lora",
    "rag",
    "benchmark",
    "swe-bench",
    "inference",
    "scaling",
    "context window",
    "tpu",
    "cuda",
    "gpu",
    "weights",
    "open weights",
    "distillation",
    "reasoning",
    "tokens",
    "flops",
    "memory bandwidth",
    "architecture",
    "agentic",
    "mcp",
)

_DEBATE_MARKERS = (
    " vs ",
    "versus",
    "actually",
    "however",
    "disagree",
    "tradeoff",
    "trade-off",
    "bottleneck",
    "overhead",
    "still beats",
    "outperforms",
    "doesn't scale",
    "does not scale",
    "in production",
    "real-world",
    "real world",
    "overhyped",
    "better than",
    "worse than",
    "compared to",
)

_QUESTION_STARTERS = (
    "how ",
    "what ",
    "why ",
    "when ",
    "where ",
    "which ",
    "who ",
    "does ",
    "do ",
    "can ",
    "could ",
    "is ",
    "are ",
    "will ",
    "would ",
    "any link",
    "source?",
    "paper?",
)


def resolve_db_path(db_path: Optional[Path] = None) -> Path:
    """Resolve SQLite database path cleanly from explicit argument or environment."""
    if db_path is not None:
        return Path(db_path)
    raw = os.getenv("DATABASE_PATH", "storage/published_history.db").strip() or "storage/published_history.db"
    candidate = Path(raw)
    if candidate.is_absolute():
        return candidate
    return ROOT_DIR / candidate


def ensure_community_schema(db_path: Optional[Path] = None) -> Path:
    """Idempotently create the `community_inbox` table and supporting indexes."""
    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS community_inbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                post_id INTEGER,
                platform TEXT NOT NULL,
                remote_post_id TEXT,
                comment_id TEXT NOT NULL,
                author TEXT,
                author_followers INTEGER DEFAULT 0,
                comment_text TEXT NOT NULL,
                intent TEXT,
                is_spam INTEGER DEFAULT 0,
                is_vip INTEGER DEFAULT 0,
                draft_reply TEXT,
                final_reply TEXT,
                status TEXT DEFAULT 'pending',
                tg_message_id INTEGER,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                decided_at DATETIME,
                UNIQUE(platform, comment_id)
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_community_inbox_status ON community_inbox(status);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_community_inbox_platform ON community_inbox(platform);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_community_inbox_post_id ON community_inbox(post_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_community_inbox_tg_msg ON community_inbox(tg_message_id);")
        conn.commit()
    return path


def contains_ceo_impersonation(text: str) -> bool:
    """Return True if text contains first-person CEO or AI-lab employee impersonation."""
    if not text:
        return False
    return any(pattern.search(text) for pattern in _IMPERSONATION_PATTERNS)


def classify_comment(text: str, author_followers: int = 0) -> Dict[str, Any]:
    """
    Classify a follower comment into:
        QUESTION | TECH_DEBATE | PRAISE | CRITICISM | SPAM | VIP

    Returns:
        {
            "intent": str,
            "is_spam": bool,
            "is_vip": bool,
            "confidence": float,
            "reason": str,
        }
    """
    clean = (text or "").strip()
    lower = clean.lower()
    followers = max(0, int(author_followers or 0))
    is_vip_account = followers >= VIP_FOLLOWER_THRESHOLD

    # 1. SPAM detection (checked first; flagged only, never auto-deleted)
    if not clean:
        return {
            "intent": "SPAM",
            "is_spam": True,
            "is_vip": False,
            "confidence": 0.90,
            "reason": "Empty comment flagged for review (never auto-deleted).",
        }

    spam_hits = [phrase for phrase in _SPAM_PHRASES if phrase in lower]
    url_count = len(re.findall(r"https?://\S+", lower))
    if spam_hits or (url_count >= 2 and any(k in lower for k in ("free", "win", "join", "earn", "click", "offer"))):
        hit_label = ", ".join(spam_hits[:3]) if spam_hits else "multi-link promo"
        return {
            "intent": "SPAM",
            "is_spam": True,
            "is_vip": False,
            "confidence": 0.95,
            "reason": f"Flagged spam signal ({hit_label}); requires human review, never auto-deleted.",
        }

    # 2. VIP creator / high-follower account priority
    if is_vip_account:
        return {
            "intent": "VIP",
            "is_spam": False,
            "is_vip": True,
            "confidence": 0.92,
            "reason": f"High-reach account ({followers:,} followers) prioritized for {BRAND_HANDLE} reply.",
        }

    tech_hits = [term for term in _TECH_TERMS if term in lower]
    debate_hits = [marker for marker in _DEBATE_MARKERS if marker in lower]
    criticism_hits = [phrase for phrase in _CRITICISM_PHRASES if phrase in lower]
    praise_hits = [phrase for phrase in _PRAISE_PHRASES if phrase in lower]
    has_question = "?" in clean or any(lower.startswith(starter) for starter in _QUESTION_STARTERS)

    # 3. Direct CRITICISM (explicit negative feedback or factual challenge)
    if criticism_hits and not (has_question and len(tech_hits) >= 2 and not any(k in lower for k in ("clickbait", "trash", "garbage", "fake", "stop posting"))):
        return {
            "intent": "CRITICISM",
            "is_spam": False,
            "is_vip": False,
            "confidence": 0.86,
            "reason": f"Detected critical feedback ({', '.join(criticism_hits[:2])}).",
        }

    # 4. TECH_DEBATE vs QUESTION
    if tech_hits and debate_hits and not has_question:
        return {
            "intent": "TECH_DEBATE",
            "is_spam": False,
            "is_vip": False,
            "confidence": 0.88,
            "reason": f"Substantive technical tradeoff discussion ({', '.join(tech_hits[:2])}).",
        }

    if has_question:
        return {
            "intent": "QUESTION",
            "is_spam": False,
            "is_vip": False,
            "confidence": 0.89,
            "reason": "Direct follower question detected.",
        }

    if len(tech_hits) >= 2 or (tech_hits and debate_hits):
        return {
            "intent": "TECH_DEBATE",
            "is_spam": False,
            "is_vip": False,
            "confidence": 0.82,
            "reason": f"Technical architecture discussion ({', '.join(tech_hits[:3])}).",
        }

    # 5. PRAISE
    if praise_hits:
        return {
            "intent": "PRAISE",
            "is_spam": False,
            "is_vip": False,
            "confidence": 0.87,
            "reason": f"Positive community feedback ({', '.join(praise_hits[:2])}).",
        }

    # 6. Fallback
    if tech_hits:
        return {
            "intent": "TECH_DEBATE",
            "is_spam": False,
            "is_vip": False,
            "confidence": 0.65,
            "reason": f"General technical comment mentioning {tech_hits[0]}.",
        }

    return {
        "intent": "PRAISE",
        "is_spam": False,
        "is_vip": False,
        "confidence": 0.55,
        "reason": "General community engagement comment.",
    }


def _safe_context_snippet(post_context: Dict[str, Any]) -> str:
    """Extract a concise, impersonation-free technical snippet from post context."""
    for field in ("summary", "body_narration", "hook_narration"):
        raw = str(post_context.get(field) or "").strip()
        if not raw:
            continue
        # Remove any video-script CEO intro sentences before using as grounding
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", raw) if s.strip()]
        safe_sentences = [s for s in sentences if not contains_ceo_impersonation(s)]
        if safe_sentences:
            snippet = safe_sentences[0]
            if len(snippet) > 150:
                snippet = snippet[:147].rsplit(" ", 1)[0].rstrip(".,;:") + "..."
            return snippet
    return ""


def _deterministic_brand_reply(
    comment_text: str, intent: str, post_context: Dict[str, Any]
) -> str:
    """Build a clean, concise, technically grounded `@Eraof_Ai` brand-voice reply."""
    norm_intent = (intent or "QUESTION").strip().upper()
    if norm_intent == "SPAM":
        return ""

    headline = str(post_context.get("headline") or "this release").strip()
    if len(headline) > 80:
        headline = headline[:77].rsplit(" ", 1)[0] + "..."
    source_url = str(post_context.get("source_url") or "").strip()
    snippet = _safe_context_snippet(post_context)
    platform = str(post_context.get("platform") or "").strip().lower()
    max_len = 260 if platform == "x" else 420

    if norm_intent == "QUESTION":
        core = f"Great question! In our {BRAND_HANDLE} coverage of {headline}, "
        if snippet:
            reply = f"{core}{snippet}"
        else:
            reply = f"{core}we focus on the published engineering specs and benchmarks."
        if source_url and len(reply) + len(source_url) + 12 <= max_len:
            reply = f"{reply} Source: {source_url}"
    elif norm_intent == "TECH_DEBATE":
        reply = (
            f"Sharp architectural point — from our {BRAND_HANDLE} breakdown of {headline}, "
            f"{snippet if snippet else 'the real production tradeoff comes down to throughput vs memory footprint.'} "
            "Curious what bottlenecks you are seeing in practice?"
        )
    elif norm_intent == "CRITICISM":
        reply = (
            f"Appreciate the candid pushback! At {BRAND_HANDLE} we ground every breakdown in primary lab releases "
            f"for {headline} and welcome corrections if a metric needs nuance."
        )
        if source_url and len(reply) + len(source_url) + 12 <= max_len:
            reply = f"{reply} Source: {source_url}"
    elif norm_intent == "VIP":
        reply = (
            f"Thanks for weighing in! Our {BRAND_HANDLE} breakdown of {headline} highlights "
            f"{snippet if snippet else 'how these architecture shifts impact real-world engineering teams.'} "
            "Would love to hear your take on how this scales."
        )
    else:  # PRAISE or other
        reply = (
            f"Thanks for the support from the {BRAND_HANDLE} community! "
            f"Glad the breakdown of {headline} was useful — let us know which AI architecture you want covered next."
        )

    reply = re.sub(r"\s+", " ", reply).strip()
    if len(reply) > max_len:
        reply = reply[: max_len - 3].rsplit(" ", 1)[0].rstrip(".,;:") + "..."

    # Final hard invariant check
    if contains_ceo_impersonation(reply):
        reply = (
            f"Thanks for joining the discussion on {BRAND_HANDLE}! "
            "We track primary AI engineering releases and benchmarks — happy to share the source link if helpful."
        )
    return reply


def _sanitize_reply_candidate(
    candidate: str,
    comment_text: str,
    intent: str,
    post_context: Dict[str, Any],
) -> str:
    """Enforce `@Eraof_Ai` brand-voice invariant and block any CEO impersonation."""
    cleaned = (candidate or "").strip()
    # Strip markdown fences or surrounding quotes
    cleaned = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", cleaned).strip()
    cleaned = cleaned.strip('"').strip("'").strip()
    cleaned = re.sub(r"\s+", " ", cleaned)

    if not cleaned:
        return _deterministic_brand_reply(comment_text, intent, post_context)

    if contains_ceo_impersonation(cleaned):
        logger.warning(
            "[community_engine] Blocked CEO impersonation phrase in draft reply; using %s fallback.",
            BRAND_HANDLE,
        )
        return _deterministic_brand_reply(comment_text, intent, post_context)

    platform = str(post_context.get("platform") or "").strip().lower()
    max_len = 260 if platform == "x" else 420
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3].rsplit(" ", 1)[0].rstrip(".,;:") + "..."
    return cleaned


@contextmanager
def _http_client(
    client: Optional[httpx.Client] = None, timeout: float = 20.0
) -> Iterator[httpx.Client]:
    if client is not None:
        yield client
    else:
        with httpx.Client(timeout=timeout) as c:
            yield c


def draft_brand_reply(
    comment_text: str,
    intent: str,
    post_context: Dict[str, Any],
    client: Optional[httpx.Client] = None,
) -> str:
    """
    Draft a concise, technically grounded `@Eraof_Ai` brand-voice reply.

    - Uses Gemini REST API when GEMINI_API_KEY is configured.
    - Falls back cleanly to a deterministic grounded reply otherwise.
    - Strictly blocks first-person CEO impersonation (e.g. "Sundar Pichai here", "As CEO of").
    - Returns empty string for SPAM (never drafts engagement replies to spam).
    """
    norm_intent = (intent or "QUESTION").strip().upper()
    if norm_intent == "SPAM":
        return ""

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("DIRECTOR_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    has_key = bool(api_key and "YOUR_GEMINI" not in api_key and "YOUR_" not in api_key and len(api_key) > 10)

    if has_key:
        headline = str(post_context.get("headline") or "").strip()
        source_url = str(post_context.get("source_url") or "").strip()
        snippet = _safe_context_snippet(post_context)
        platform = str(post_context.get("platform") or "social").strip().lower()
        char_limit = 240 if platform == "x" else 360

        prompt = (
            f"You are the community editor for {BRAND_HANDLE}, an independent AI & engineering news channel.\n"
            f"Write ONE concise, helpful, technically grounded, respectful reply (max {char_limit} characters).\n"
            "STRICT RULES:\n"
            f"- Speak ONLY as {BRAND_HANDLE} (an independent tech media channel).\n"
            "- NEVER impersonate any real CEO, founder, or AI lab employee.\n"
            "- NEVER write phrases like 'Sundar Pichai here', 'Sam Altman here', 'As CEO of...', or 'our team at Google/OpenAI/Anthropic/NVIDIA'.\n"
            "- Do not invent benchmark numbers not present in the post context.\n"
            "- Output plain text only (no quotes, no markdown).\n\n"
            f"Post Headline: {headline}\n"
            f"Post Grounding: {snippet}\n"
            f"Primary Source: {source_url}\n"
            f"Comment Intent: {norm_intent}\n"
            f"Follower Comment: {comment_text}\n"
        )
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.3, "maxOutputTokens": 180},
        }
        try:
            with _http_client(client, timeout=20.0) as c:
                resp = c.post(endpoint, json=payload)
                if resp.status_code == 200:
                    data = resp.json()
                    candidates = data.get("candidates") or []
                    if candidates:
                        parts = ((candidates[0].get("content") or {}).get("parts") or [])
                        text_out = "".join(str(p.get("text") or "") for p in parts).strip()
                        if text_out:
                            return _sanitize_reply_candidate(text_out, comment_text, norm_intent, post_context)
                else:
                    logger.warning("[community_engine] Gemini reply draft HTTP %s; falling back.", resp.status_code)
        except Exception as exc:
            logger.warning("[community_engine] Gemini reply draft error: %s; using deterministic fallback.", exc)

    return _deterministic_brand_reply(comment_text, norm_intent, post_context)


def _extract_remote_posts(publish_results_json: Optional[str]) -> List[Tuple[str, str, str]]:
    """
    Parse `posts.publish_results_json` into [(platform, remote_id, status), ...].
    Supports both list[PlatformResult] and dict[platform, result] shapes.
    """
    if not publish_results_json:
        return []
    try:
        parsed = json.loads(publish_results_json)
    except Exception:
        return []

    out: List[Tuple[str, str, str]] = []
    if isinstance(parsed, list):
        for item in parsed:
            if not isinstance(item, dict):
                continue
            plat = str(item.get("platform") or "").strip().lower()
            rid = str(item.get("remote_id") or "").strip()
            status = str(item.get("status") or "").strip().lower()
            if plat and rid:
                out.append((plat, rid, status))
    elif isinstance(parsed, dict):
        for plat_key, val in parsed.items():
            plat = str(plat_key).strip().lower()
            if isinstance(val, dict):
                rid = str(val.get("remote_id") or val.get("id") or "").strip()
                status = str(val.get("status") or "published").strip().lower()
            else:
                rid = str(val or "").strip()
                status = "published"
            if plat and rid:
                out.append((plat, rid, status))
    return out


def ingest_and_queue_comments(
    db_path: Optional[Path] = None,
    allow_simulated: bool = False,
    limit_posts: int = 20,
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """
    Poll recent published posts for new comments, deduplicate via UNIQUE(platform, comment_id),
    classify intent, draft `@Eraof_Ai` replies, and insert `pending` rows into `community_inbox`.

    STRICT APPROVAL INVARIANT:
    - NEVER posts any reply to any platform.
    - NEVER deletes or hides spam comments.
    """
    resolved_db = ensure_community_schema(db_path)

    summary: Dict[str, Any] = {
        "ok": True,
        "posts_scanned": 0,
        "comments_fetched": 0,
        "queued": 0,
        "duplicates_skipped": 0,
        "spam_flagged": 0,
        "vip_flagged": 0,
        "unsupported": [],
        "errors": [],
    }

    with sqlite3.connect(resolved_db) as conn:
        conn.row_factory = sqlite3.Row

        # Verify `posts` table exists before querying
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='posts'"
        ).fetchone()
        if not tbl:
            return summary

        posts_rows = conn.execute(
            """
            SELECT * FROM posts
            WHERE publish_results_json IS NOT NULL AND publish_results_json != ''
            ORDER BY id DESC
            LIMIT ?
            """,
            (int(limit_posts),),
        ).fetchall()

        for row in posts_rows:
            post = dict(row)
            post_id = post.get("id")
            targets = _extract_remote_posts(post.get("publish_results_json"))
            if not targets:
                continue

            summary["posts_scanned"] += 1

            for platform, remote_id, pub_status in targets:
                if pub_status == "simulated" and not allow_simulated:
                    continue
                if pub_status not in ("published", "simulated", "skipped", ""):
                    continue
                if not allow_simulated and (pub_status != "published" or "_sim_" in str(remote_id)):
                    # Skipped/simulated results carry fake ids (ig_sim_*): never query the API for them.
                    continue

                if platform == "tiktok":
                    tt_res = fetch_new_comments("tiktok", remote_id, allow_simulated=allow_simulated, client=client)
                    summary["unsupported"].append(
                        {"post_id": post_id, "platform": "tiktok", "note": tt_res["note"]}
                    )
                    continue

                if platform not in SUPPORTED_COMMENT_PLATFORMS:
                    summary["unsupported"].append(
                        {"post_id": post_id, "platform": platform, "note": "UNSUPPORTED_PLATFORM"}
                    )
                    continue

                fetch_res = fetch_new_comments(
                    platform=platform,
                    post_remote_id=remote_id,
                    allow_simulated=allow_simulated,
                    client=client,
                )

                if not fetch_res.get("supported", True):
                    summary["unsupported"].append(
                        {"post_id": post_id, "platform": platform, "note": fetch_res.get("note", "")}
                    )
                    continue

                if not fetch_res.get("ok"):
                    summary["errors"].append(
                        {"post_id": post_id, "platform": platform, "note": fetch_res.get("note", "")}
                    )
                    continue

                fetched = fetch_res.get("comments") or []
                summary["comments_fetched"] += len(fetched)

                for cmt in fetched:
                    cid = str(cmt.get("comment_id") or "").strip()
                    ctext = str(cmt.get("comment_text") or "").strip()
                    if not cid or not ctext:
                        continue

                    existing = conn.execute(
                        "SELECT id FROM community_inbox WHERE platform = ? AND comment_id = ?",
                        (platform, cid),
                    ).fetchone()
                    if existing:
                        summary["duplicates_skipped"] += 1
                        continue

                    author = str(cmt.get("author") or "unknown")
                    followers = int(cmt.get("author_followers") or 0)
                    cls = classify_comment(ctext, author_followers=followers)

                    post_ctx = {
                        "post_id": post_id,
                        "platform": platform,
                        "headline": post.get("headline", ""),
                        "source_url": post.get("source_url", ""),
                        "hook_narration": post.get("hook_narration", ""),
                        "body_narration": post.get("body_narration", ""),
                    }
                    draft = draft_brand_reply(ctext, cls["intent"], post_ctx, client=client)

                    cursor = conn.execute(
                        """
                        INSERT OR IGNORE INTO community_inbox (
                            post_id, platform, remote_post_id, comment_id,
                            author, author_followers, comment_text,
                            intent, is_spam, is_vip, draft_reply, status
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')
                        """,
                        (
                            post_id,
                            platform,
                            remote_id,
                            cid,
                            author,
                            followers,
                            ctext,
                            cls["intent"],
                            1 if cls["is_spam"] else 0,
                            1 if cls["is_vip"] else 0,
                            draft,
                        ),
                    )
                    if cursor.rowcount == 1:
                        summary["queued"] += 1
                        if cls["is_spam"]:
                            summary["spam_flagged"] += 1
                        if cls["is_vip"]:
                            summary["vip_flagged"] += 1
                    else:
                        summary["duplicates_skipped"] += 1

        conn.commit()

    return summary


def get_reply_edit_lessons(
    limit: int = 20, db_path: Optional[Path] = None
) -> List[Dict[str, Any]]:
    """
    Return rows where the human operator edited or discarded a drafted reply so
    `repair_engine.py` can learn from human editorial corrections.
    """
    resolved_db = ensure_community_schema(db_path)
    with sqlite3.connect(resolved_db) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT * FROM community_inbox
            WHERE status IN ('edited', 'discarded')
               OR (final_reply IS NOT NULL AND final_reply != '' AND final_reply != COALESCE(draft_reply, ''))
            ORDER BY COALESCE(decided_at, created_at) DESC, id DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()

    lessons: List[Dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        status = item.get("status") or ""
        lesson_type = "human_discarded" if status == "discarded" else "human_edited"
        lessons.append(
            {
                "inbox_id": item["id"],
                "post_id": item.get("post_id"),
                "platform": item["platform"],
                "comment_id": item["comment_id"],
                "author": item.get("author") or "",
                "comment_text": item.get("comment_text") or "",
                "intent": item.get("intent") or "",
                "is_spam": bool(item.get("is_spam")),
                "is_vip": bool(item.get("is_vip")),
                "draft_reply": item.get("draft_reply") or "",
                "final_reply": item.get("final_reply") or "",
                "status": status,
                "lesson_type": lesson_type,
                "decided_at": item.get("decided_at"),
                "created_at": item.get("created_at"),
            }
        )
    return lessons
