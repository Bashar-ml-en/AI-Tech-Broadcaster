"""
Audience questions: real questions people are asking about AI right now.

Reach used to open every reel from the news ("<Lab> just shipped X"). Viewers stop for a question
they already have. This module gathers REAL questions (never invented ones) so the editor can pair
a news story with a question it answers, and the scriptwriter can open on that question.

Sources (public, no keys):
  1. Our own Instagram/Telegram comments classified as QUESTION (community_inbox) -- our audience.
  2. Hacker News stories whose title is a question ("Ask HN: ..." or ending in "?"), last 21 days,
     about AI, ranked by points + comments; brand-unsafe topics are dropped.
  (Reddit blocks unauthenticated and server traffic, so it is not used.)

Results are cached in storage/audience_questions.json for QUESTIONS_TTL_HOURS (default 6). If the
network is down the last cache is used. Never raises: questions are an add-on, never a blocker.
ENABLE_AUDIENCE_QUESTIONS=false turns it off.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import httpx

logger = logging.getLogger("audience_questions")

ROOT_DIR = Path(__file__).resolve().parent.parent
HN_SEARCH = "https://hn.algolia.com/api/v1/search"  # relevance + popularity, filtered to the window
HN_QUERIES = ("AI", "LLM", "ChatGPT", "OpenAI", "Claude", "Gemini", "agents", "coding agent", "Cursor",
              "Copilot", "local model", "RAG", "fine-tuning", "prompt", "open source model", "GPU")
MIN_HN_SCORE = 10  # points + comments: a question nobody engaged with is not an audience signal

# Brand safety: never open a reel on these topics, however popular the question.
_UNSAFE_RE = re.compile(
    r"\b(cocaine|drugs?|heroin|meth|weapons?|guns?|bombs?|suicid\w*|self[- ]harm|porn\w*|nsfw|sex\w*|nud\w+|"
    r"kill\w*|murder\w*|nazi\w*|terror\w*|racis\w*|rape|abuse\w*|gambl\w*|casino|crypto ?scam|hack(?:ed|ing)? into)\b",
    re.I)

_STOP = set("""
what when where which while who whom whose why how does doing done have having will would could
should can cant can't about above after again against all also and any are aren't because been
before being below between both but did didn't doesn't don't down during each few for from further
had has hasn't haven't her here hers him his into isn't its it's just like more most much must
my no nor not now off once only other our ours out over own same she some such than that the
their theirs them then there these they this those through too under until very was wasn't were
weren't with you your yours really still ever even anyone someone everyone people thing things
think using use used way ways good best better worth need want know make makes made get gets
going new now today ask tell show hn ai a.i. llm llms model models tool tools work works working
year years time times day days actually anything something else lot lots many one two
""".split())


def enabled() -> bool:
    return os.getenv("ENABLE_AUDIENCE_QUESTIONS", "true").strip().lower() in ("1", "true", "yes", "on")


def _cache_path() -> Path:
    return Path(os.getenv("AUDIENCE_QUESTIONS_PATH", str(ROOT_DIR / "storage" / "audience_questions.json")))


def clean_question(title: str) -> str:
    t = re.sub(r"^\s*(ask|tell)\s+hn\s*[:\-]\s*", "", title or "", flags=re.I).strip()
    return re.sub(r"\s+", " ", t)


def brand_safe(text: str) -> bool:
    return not _UNSAFE_RE.search(text or "")


def is_question(title: str) -> bool:
    t = (title or "").strip()
    return t.endswith("?") or bool(re.match(r"^\s*ask\s+hn\b", t, re.I))


def key_terms(text: str) -> set:
    words = re.findall(r"[a-z0-9][a-z0-9.+\-]*[a-z0-9+]|[a-z]", (text or "").lower())
    return {w for w in words if len(w) >= 3 and w not in _STOP}


def question_matches_story(question: str, story: Dict[str, Any]) -> bool:
    """Deterministic sanity check behind the editor's pick: the question and the story must share
    at least one specific term (a product, a lab, a concept), not just 'AI'."""
    story_text = f"{story.get('headline', '')} {story.get('summary', '')} {story.get('org', '')}"
    return bool(key_terms(question) & key_terms(story_text))


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------

def fetch_hn_questions(client: httpx.Client, now: float, days: int = 21) -> List[Dict[str, Any]]:
    from src.source_engine import _AI_TOPIC_RE

    since = int(now - days * 86400)
    seen: Dict[str, Dict[str, Any]] = {}
    for q in HN_QUERIES:
        resp = client.get(HN_SEARCH, params={"query": q, "tags": "story", "hitsPerPage": 100,
                                              "numericFilters": f"created_at_i>{since}"})
        resp.raise_for_status()
        for hit in resp.json().get("hits", []):
            title = (hit.get("title") or "").strip()
            oid = str(hit.get("objectID") or "")
            if not oid or oid in seen or not is_question(title) or not _AI_TOPIC_RE.search(title) \
                    or not brand_safe(title):
                continue
            points, comments = int(hit.get("points") or 0), int(hit.get("num_comments") or 0)
            if points + comments < MIN_HN_SCORE:
                continue
            text = clean_question(title)
            if len(text.split()) < 4:
                continue
            seen[oid] = {"text": text, "source": "Hacker News", "points": points, "comments": comments,
                         "url": f"https://news.ycombinator.com/item?id={oid}",
                         "created_at": hit.get("created_at"), "weight": points + 2 * comments}
    return sorted(seen.values(), key=lambda x: x["weight"], reverse=True)


def inbox_questions(days: int = 30, db_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Questions our own followers asked in comments (classified QUESTION, not spam)."""
    from src.community_engine import resolve_db_path

    path = resolve_db_path(db_path)
    if not path.exists():
        return []
    try:
        with sqlite3.connect(path) as conn:
            rows = conn.execute(
                "SELECT platform, comment_text, created_at FROM community_inbox WHERE intent='QUESTION' "
                "AND COALESCE(is_spam,0)=0 AND created_at >= datetime('now', ?) ORDER BY created_at DESC LIMIT 20",
                (f"-{int(days)} days",)).fetchall()
    except sqlite3.Error:
        return []  # no inbox table yet
    out = []
    for platform, text, created in rows:
        text = re.sub(r"\s+", " ", str(text or "")).strip()
        if len(text.split()) >= 4 and "?" in text and brand_safe(text):
            # follower comments always rank first: they are OUR audience
            out.append({"text": text[:200], "source": f"our {platform} comments", "url": "",
                        "created_at": created, "weight": 10_000})
    return out


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _load_cache() -> Dict[str, Any]:
    try:
        return json.loads(_cache_path().read_text())
    except (OSError, ValueError):
        return {}


def gather(now: Optional[float] = None, limit: int = 15, client: Optional[httpx.Client] = None,
           force: bool = False) -> List[Dict[str, Any]]:
    """Top real audience questions, best first. Cached; never raises."""
    if not enabled():
        return []
    now = now or time.time()
    ttl = float(os.getenv("QUESTIONS_TTL_HOURS", "6")) * 3600
    cache = _load_cache()
    if not force and cache.get("questions") is not None and now - float(cache.get("fetched_at", 0)) < ttl:
        return cache["questions"][:limit]
    questions: List[Dict[str, Any]] = []
    try:
        questions += inbox_questions()
    except Exception as exc:  # noqa: BLE001
        logger.debug("[Questions] inbox unavailable: %s", exc)
    try:
        own = client or httpx.Client(timeout=15.0, headers={"User-Agent": "era-of-ai-reach/1.0"})
        try:
            questions += fetch_hn_questions(own, now)
        finally:
            if client is None:
                own.close()
    except Exception as exc:  # noqa: BLE001 - offline: fall back to the last good list
        logger.warning("[Questions] could not fetch questions (%s); using the cached list.", type(exc).__name__)
        return (cache.get("questions") or [])[:limit]
    questions = _dedupe(questions)[:limit]
    try:
        path = _cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"fetched_at": now, "questions": questions}, indent=2))
        tmp.replace(path)
    except OSError as exc:
        logger.warning("[Questions] could not save cache: %s", exc)
    logger.info("[Questions] %d audience questions gathered.", len(questions))
    return questions


def _dedupe(items: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out, seen = [], set()
    for q in sorted(items, key=lambda x: x.get("weight", 0), reverse=True):
        k = " ".join(sorted(key_terms(q["text"]))) or q["text"].lower()
        if k in seen:
            continue
        seen.add(k)
        out.append(q)
    return out


def prompt_block(question: Dict[str, Any]) -> str:
    """Scriptwriter instructions for a slot paired with a real audience question."""
    return (f"\n\nAUDIENCE QUESTION (a real question people asked on {question.get('source', 'the web')}):\n"
            f"\"{question.get('text', '')}\"\n"
            "Open core_hook with this question in plain, short words (keep its meaning; you may shorten it), "
            "then answer it in the script using ONLY facts in CONTENT. Never invent who asked it, never add "
            "facts from the question itself, and if CONTENT does not actually answer it, ignore it.\n")
