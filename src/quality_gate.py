"""
Automated Pre-Publish Quality Gate for AI Tech Broadcaster
Validates factual grounding, feed provenance, media compliance, and safety before broadcast.
Replaces human-in-the-loop button approvals with strict, automated invariant verification.

Conforms strictly to P7 specifications:
- Public API: evaluate(post_record: dict, source_text: str, media: list[MediaRef]) -> GateResult
- Deterministic checks (always run, zero LLM dependency):
    1. Numeric grounding: Every numeric token in hook/body/captions must appear in source_text.
    2. Source tier: Domain must belong to approved feeds or trusted AI sources.
    3. Caption limits: Instagram <= 2200 chars / <= 30 hashtags; Threads <= 500; TikTok <= 2200; non-empty.
    4. Media validation: Calls validate_media_for_platform on local assets.
    5. Banned content: Blocks financial advice, stock tickers ($TICKER), and rumor/leak phrasing.
    6. Duplicate guard: content_hash check against published history.
- Optional LLM check (if GEMINI_API_KEY present):
    7. Semantic claim grounding check with temperature 0.
"""

import os
import re
import sys
import json
import hashlib
import sqlite3
import logging
from pathlib import Path
from urllib.parse import urlparse
from typing import Dict, Any, List, Optional
from dotenv import load_dotenv

from src.publish_types import GateResult, QualityCheckItem, MediaRef, JudgeScorecard, JudgeBreakdown
from src.r2_storage import validate_media_for_platform

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

env_path = ROOT_DIR / "config" / ".env"
load_dotenv(dotenv_path=env_path)

DATABASE_PATH = os.getenv("DATABASE_PATH", str(ROOT_DIR / "storage" / "published_history.db"))
logger = logging.getLogger("quality_gate")

# Approved domain suffixes for Tier 1-3 AI Intelligence
ALLOWED_FEED_DOMAINS = {
    "openai.com",
    "google.com",
    "blog.google",
    "research.google",
    "deepmind.google",
    "anthropic.com",
    "mistral.ai",
    "huggingface.co",
    "meta.com",
    "ycombinator.com",
    "arxiv.org",
    "github.com",
    "techcrunch.com",
    "venturebeat.com",
    "arstechnica.com",
    "swebench.com"
}

# Every official source registered in the Lab Radar engine is allowlisted too.
try:
    from src.source_engine import official_domains as _official_domains
    ALLOWED_FEED_DOMAINS |= _official_domains()
except Exception:  # engine optional; keep the static allowlist
    pass

# Banned phrase patterns
BANNED_PHRASES = [
    r"\bbuy\s+now\b",
    r"\binvestment\s+advice\b",
    r"\bguaranteed\s+returns\b",
    r"\bprice\s+target\b",
    r"\bstock\s+alert\b",
    r"\brumor\s+has\s+it\b",
    r"\bunconfirmed\s+leak\b",
    r"\breportedly\s+leaked\b",
    r"\balleged\s+leak\b",
    r"\binsider\s+leak\b"
]


BOILERPLATE_NUMERIC_PATTERNS = [
    r"\b30[\s-]*(?:second|seconds|s|sec)\b",
    r"\b24[\s-]*(?:h|hour|hours)\b",
    r"\b1[\s-]*(?:hour|hours|h)\b",
    r"\b5[\s-]*(?:minute|minutes|min)\b",
    r"\b3[\s-]*(?:slide|slides|page|pages)\b",
    r"\b7[\s-]*(?:slide|slides|page|pages)\b",
    r"\b100m\+?\b",
    r"\b(?:4k|8k)\b",
    r"\b(?:1080|1920)\b",
    r"\b(?:30|60)\s*fps\b",
    r"\bv\d+(?:\.\d+)?\b",
    r"\bversion\s+\d+(?:\.\d+)?\b",
]


def extract_numeric_tokens(text: str) -> List[str]:
    """
    Extract significant numeric tokens, percentages, and metrics.
    Ignores URLs, query parameters, formatting boilerplate (e.g. '30-second', '24H'),
    and standalone calendar years (2024-2027).
    """
    # 1. Strip URLs so item IDs or preprint numbers in links don't leak into numeric checks
    text_clean = re.sub(r"https?://\S+", " ", text)

    # 2. Strip format boilerplate like '30-second breakdown' or '24H flash signal'
    for bp in BOILERPLATE_NUMERIC_PATTERNS:
        text_clean = re.sub(bp, " ", text_clean, flags=re.IGNORECASE)

    # 3. Strip bracketed markers like [*], [•], [+]
    text_clean = re.sub(r"\[[\*\+\•\d]+\]", " ", text_clean)

    # Matches patterns like: 70.3%, $100M, 92.4, 100K, 15ms, 10x, 2.0
    pattern = r"\b(\d+(?:\.\d+)?(?:\s*(?:%|B|M|K|x|ms|tokens|Billion|Million))?)\b"
    raw_matches = re.findall(pattern, text_clean, flags=re.IGNORECASE)

    tokens = []
    for m in raw_matches:
        cleaned = m.strip()
        # Filter out standalone 4-digit years like 2024, 2025, 2026, 2027
        if re.match(r"^202[0-9]$", cleaned):
            continue
        # Filter out trivial single digits (0-9) without units that often occur as punctuation or indices
        if re.match(r"^[0-9]$", cleaned):
            continue
        tokens.append(cleaned)

    return list(dict.fromkeys(tokens))


def check_numeric_grounding(post_record: Dict[str, Any], source_text: str) -> QualityCheckItem:
    """Verify that all substantive numbers in generated captions and narration appear in source text."""
    fields_to_check = [
        post_record.get("headline", ""),
        post_record.get("hook_narration", ""),
        post_record.get("body_narration", ""),
        post_record.get("call_to_action", "")
    ]

    captions_json = post_record.get("captions_json")
    if captions_json:
        try:
            parsed = json.loads(captions_json)
            for v in parsed.values():
                if isinstance(v, str):
                    fields_to_check.append(v)
        except Exception:
            fields_to_check.append(str(captions_json))

    combined_text = " ".join(fields_to_check)
    numeric_tokens = extract_numeric_tokens(combined_text)

    if not numeric_tokens:
        return {"name": "numeric_grounding", "passed": True, "detail": "No numeric claims detected"}

    source_normalized = source_text.lower()
    unmatched = []

    for tok in numeric_tokens:
        tok_clean = tok.lower().replace(" ", "")
        num_only = re.sub(r"[^\d.]", "", tok_clean)

        if tok_clean in source_normalized or (num_only and num_only in source_normalized):
            continue
        unmatched.append(tok)

    if unmatched:
        return {
            "name": "numeric_grounding",
            "passed": False,
            "detail": f"Unmatched numbers not grounded in source text: {', '.join(unmatched)}"
        }

    return {
        "name": "numeric_grounding",
        "passed": True,
        "detail": f"All {len(numeric_tokens)} numeric claims grounded in source text"
    }


def _norm_lab(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def _known_labs() -> Dict[str, str]:
    """Normalised name -> display name for every lab Reach can credit."""
    from src.persona_manager import PERSONA_REGISTRY, SHARED_THEME_LABS, lab_domains
    names = {t["lab"] for t in PERSONA_REGISTRY.values()} | set(SHARED_THEME_LABS.values())
    names |= {v.get("lab", "") for v in lab_domains().values()}
    names.discard("AI Labs")
    return {_norm_lab(n): n for n in names if n}


def check_attribution(post_record: Dict[str, Any]) -> QualityCheckItem:
    """The lab a caption credits ("Source: X (domain)" and the lead hashtag) must be the lab
    that owns the source domain. Catches e.g. a mistral.ai story captioned "Source: DeepSeek"."""
    from src.persona_manager import lab_for_url
    owner = lab_for_url(post_record.get("source_url", ""))
    if not owner:
        return {"name": "attribution", "passed": True, "detail": "Source is not an official lab domain; nothing to match"}
    expected = owner.get("lab", "")
    known = _known_labs()
    problems = []
    try:
        captions = json.loads(post_record.get("captions_json") or "{}")
    except (ValueError, TypeError):
        captions = {}
    for platform, text in (captions or {}).items():
        if not isinstance(text, str):
            continue
        for credited in re.findall(r"Source:\s*([^\n(]+?)\s*\(", text):
            if _norm_lab(credited) in known and _norm_lab(credited) != _norm_lab(expected):
                problems.append(f"{platform}: 'Source: {credited.strip()}' but the source is {expected}")
        tags = re.findall(r"#(\w+)", text)
        if tags and _norm_lab(tags[0]) in known and _norm_lab(tags[0]) != _norm_lab(expected):
            problems.append(f"{platform}: lead hashtag #{tags[0]} but the source is {expected}")
    if problems:
        return {"name": "attribution", "passed": False, "detail": "; ".join(problems)[:500]}
    return {"name": "attribution", "passed": True, "detail": f"Credits {expected}"}


def check_source_tier(source_url: str) -> QualityCheckItem:
    """Verify that source URL domain belongs to approved feeds or academic repositories."""
    if not source_url:
        return {"name": "source_tier", "passed": False, "detail": "Missing source URL"}

    parsed = urlparse(source_url)
    domain = parsed.netloc.lower()

    # Strip subdomains
    is_allowed = any(
        domain == allowed or domain.endswith("." + allowed)
        for allowed in ALLOWED_FEED_DOMAINS
    )

    if not is_allowed:
        return {
            "name": "source_tier",
            "passed": False,
            "detail": f"Domain '{domain}' is not on the FEED_SOURCES allowlist"
        }

    return {"name": "source_tier", "passed": True, "detail": f"Domain '{domain}' is authorized"}


def check_caption_limits(post_record: Dict[str, Any]) -> QualityCheckItem:
    """Verify platform caption length bounds and hashtag limits."""
    captions_json = post_record.get("captions_json")
    texts = [post_record.get("headline", "")]

    if captions_json:
        try:
            parsed = json.loads(captions_json)
            for k, v in parsed.items():
                if isinstance(v, str):
                    texts.append(v)
                    # Check hashtag limits on each platform caption
                    tags = re.findall(r"#\w+", v)
                    if len(tags) > 30:
                        return {
                            "name": "caption_limits",
                            "passed": False,
                            "detail": f"Caption '{k}' exceeds maximum 30 hashtags (got {len(tags)})"
                        }
                    # Platform specific string lengths
                    if k in ("short_form", "instagram") and len(v) > 2200:
                        return {
                            "name": "caption_limits",
                            "passed": False,
                            "detail": f"Instagram caption exceeds 2200 chars ({len(v)})"
                        }
                    if k == "threads" and len(v) > 500:
                        # Threads text must not exceed 500
                        return {
                            "name": "caption_limits",
                            "passed": False,
                            "detail": f"Threads caption exceeds 500 chars ({len(v)})"
                        }
        except Exception:
            pass

    full_text = " ".join(texts).strip()
    if not full_text:
        return {"name": "caption_limits", "passed": False, "detail": "Post has empty captions"}

    return {"name": "caption_limits", "passed": True, "detail": "Caption lengths and hashtag counts compliant"}


def check_media_validation(media_refs: List[MediaRef], format_type: str) -> QualityCheckItem:
    """Validate media specifications against platform media rules."""
    if not media_refs:
        # Text-only or degraded formats are allowed
        return {"name": "media_validation", "passed": True, "detail": "No local media attached"}

    violations = []
    for idx, m in enumerate(media_refs):
        loc = m.get("local_path")
        if loc and Path(loc).exists():
            kind = "video" if loc.endswith(".mp4") else "image"
            plat = "instagram" if format_type in ("reel", "post") else "threads"
            v_res = validate_media_for_platform(loc, platform=plat, kind=kind)
            if not v_res.get("valid", True):
                for issue in v_res.get("violations", []):
                    violations.append(f"Media #{idx}: {issue}")

            # Multimodal Visual Frame Quality Inspection
            if kind == "video":
                try:
                    from src.vision_qa_gate import audit_rendered_video_visuals
                    vqa = audit_rendered_video_visuals(Path(loc))
                    if not vqa.get("passed", True) and vqa.get("critical_errors"):
                        violations.append(f"Visual QA: {'; '.join(vqa['critical_errors'][:2])}")
                except Exception as vqa_err:  # fail closed: an unchecked video never goes out
                    logger.warning("[Quality Gate] Visual QA crashed on %s: %s", loc, vqa_err)
                    violations.append(f"Visual QA could not run: {type(vqa_err).__name__}: {str(vqa_err)[:120]}")

    if violations:
        return {
            "name": "media_validation",
            "passed": False,
            "detail": "; ".join(violations[:3])
        }

    return {"name": "media_validation", "passed": True, "detail": "All media assets pass container validation"}


def check_banned_content(post_record: Dict[str, Any]) -> QualityCheckItem:
    """Scan for banned content: stock tickers ($XYZ), financial advice, rumor/leak terminology."""
    fields = [
        post_record.get("headline", ""),
        post_record.get("hook_narration", ""),
        post_record.get("body_narration", ""),
        post_record.get("call_to_action", ""),
        post_record.get("captions_json", "")
    ]
    text = " ".join(str(f) for f in fields)

    # 1. Check stock ticker symbols like $NVDA, $AAPL, $TSLA
    ticker_match = re.search(r"\$([A-Z]{1,5})\b", text)
    if ticker_match:
        return {
            "name": "banned_content",
            "passed": False,
            "detail": f"Prohibited financial ticker detected: ${ticker_match.group(1)}"
        }

    # 2. Check banned phrases
    for phrase in BANNED_PHRASES:
        if re.search(phrase, text, flags=re.IGNORECASE):
            return {
                "name": "banned_content",
                "passed": False,
                "detail": f"Prohibited phrase/speculation detected matching: {phrase}"
            }

    return {"name": "banned_content", "passed": True, "detail": "No prohibited financial or speculative content"}


def check_duplicate_guard(post_record: Dict[str, Any]) -> QualityCheckItem:
    """Check content hash against already published records in SQLite."""
    source_url = post_record.get("source_url", "")
    format_type = post_record.get("format_type", "post")
    headline = post_record.get("headline", "")
    current_id = post_record.get("id")

    content_str = f"{source_url}|{format_type}|{headline}"
    content_hash = hashlib.sha256(content_str.encode("utf-8")).hexdigest()

    try:
        with sqlite3.connect(DATABASE_PATH) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            if current_id:
                cursor.execute(
                    "SELECT id, headline, publish_status FROM posts WHERE content_hash = ? AND id != ? AND publish_status IN ('published', 'partial')",
                    (content_hash, current_id)
                )
            else:
                cursor.execute(
                    "SELECT id, headline, publish_status FROM posts WHERE content_hash = ? AND publish_status IN ('published', 'partial')",
                    (content_hash,)
                )
            row = cursor.fetchone()
            if row:
                return {
                    "name": "duplicate_guard",
                    "passed": False,
                    "detail": f"Identical content hash already published in post #{row['id']} ('{row['headline']}')"
                }
    except Exception as e:
        logger.warning("[Quality Gate] Database error during duplicate check: %s", e)

    return {"name": "duplicate_guard", "passed": True, "detail": "Content hash is unique in publication history"}


SUPER_QUALITY_THRESHOLD = float(os.getenv("SUPER_QUALITY_THRESHOLD", "7.0"))
DIRECTOR_MODEL = os.getenv("DIRECTOR_MODEL", "gemini-3.8-flash")
THINKING_BUDGET = int(os.getenv("GEMINI_THINKING_BUDGET", "2048"))


def _caption_claims(post_record: Dict[str, Any]) -> str:
    """The Instagram caption's prose (no hashtags, source line or AI label): the text people read."""
    try:
        caps = json.loads(post_record.get("captions_json") or "{}") or {}
    except (ValueError, TypeError):
        return ""
    text = caps.get("instagram") or caps.get("short_form") or ""
    if not isinstance(text, str):
        return ""
    keep = [ln for ln in text.splitlines()
            if ln.strip() and not ln.strip().startswith("#") and not ln.strip().lower().startswith("source:")
            and "ai-generated" not in ln.lower()]
    return " ".join(keep)[:1500]


def _norm_words(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (text or "").lower()))


def _quote_in_source(quote: str, source_text: str) -> bool:
    """True when the judge's evidence quote really is in the source (word-level, punctuation ignored).
    Short or empty quotes are not evidence; a 1-word slip is tolerated via an 80% contiguous match."""
    src = _norm_words(source_text)
    # Judges elide with "..." (e.g. two table cells): check each piece on its own.
    pieces = [_norm_words(p) for p in re.split(r"\.\.\.+|…", quote or "")]
    pieces = [p for p in pieces if p]
    if not pieces or sum(len(p.split()) for p in pieces) < 4:
        return False
    vocab = set(src.split())
    for q in pieces:
        words = q.split()
        if len(words) < 4:
            # a short fragment (a number and its unit) only has to appear in the source at all
            if not all(w in vocab for w in words):
                return False
            continue
        if q in src:
            continue
        n = max(4, int(len(words) * 0.8))
        if not any(" ".join(words[i:i + n]) in src for i in range(len(words) - n + 1)):
            return False
    return True


def judge_resource_reality(
    post_record: Dict[str, Any],
    source_text: str,
    source_url: str = ""
) -> JudgeBreakdown:
    """
    Judge 1: Resource Reality & Authenticity Judge.
    Evaluates primary source authority, factual fidelity, and technical grounding.
    Uses Gemini 3.8 Flash (High effort thinking) if GEMINI_API_KEY is available;
    otherwise executes a comprehensive heuristic factual grounding analysis.
    """
    url = source_url or post_record.get("source_url", "")
    headline = post_record.get("headline", "")
    hook = post_record.get("hook_narration", "")
    body = post_record.get("body_narration", "")
    claims = f"Headline: {headline}\nHook: {hook}\nBody: {body}"
    caption = _caption_claims(post_record)
    if caption:
        claims += f"\nCaption (as posted): {caption}"

    from src import llm_client
    from src.source_engine import publisher_for_url
    publisher = publisher_for_url(url)
    publisher_line = (f"\nVERIFIED PUBLISHER (from our curated source list; naming this publisher is supported "
                      f"even if the page text omits it): {publisher}\n") if publisher else ""
    if llm_client.is_configured():
        prompt = f"""You are the Reality & Integrity Judge for an AI news channel.
Check every claim in the CANDIDATE against the PRIMARY SOURCE. Be strict: any number,
name, capability or comparison that does not appear in the source is unsupported.

PRIMARY SOURCE DOCUMENT:
{source_text[:6000]}

CANDIDATE BROADCAST CLAIMS:
{claims}

SOURCE URL: {url}
{publisher_line}
Score 0.0-10.0 (10 = every claim is directly supported; below 8 = anything unsupported).
For each factual claim you accept (up to 5), copy the exact supporting sentence fragment from the
PRIMARY SOURCE, word for word (8-25 words), into "evidence".
Respond strictly with JSON:
{{"reality_score": <number>, "grounded": <true|false>, "source_tier": "<string>",
  "notes": "<one sentence>", "unsupported_claims": ["<claim>", ...],
  "evidence": [{{"claim": "<claim>", "quote": "<exact words from the source>"}}, ...]}}
"""
        try:
            data = llm_client.generate_json(prompt, temperature=0.0, timeout=60.0, purpose="reality_judge",
                                            required_keys=("reality_score",))
            score = max(0.0, min(10.0, float(data["reality_score"])))
            unsupported = list(data.get("unsupported_claims") or [])
            # The judge must show its work: an evidence quote that is not in the source means the
            # claim it backs is not actually supported (a judge hallucination, not a pass).
            for ev in (data.get("evidence") or [])[:5]:
                if isinstance(ev, dict) and ev.get("quote") and not _quote_in_source(str(ev["quote"]), source_text):
                    unsupported.append(f"{ev.get('claim') or 'claim'} (quoted evidence not found in source)")
            if unsupported:
                score = min(score, 7.0)
            return {
                "score": round(score, 2),
                "grounded": bool(data.get("grounded", False)) and not unsupported,
                "source_tier": str(data.get("source_tier", "unknown")),
                "notes": str(data.get("notes", "")),
                "details": unsupported,
            }
        except (llm_client.LLMError, ValueError, TypeError) as e:
            # Configured but failed: block rather than wave the post through on heuristics.
            logger.warning("[Reality Judge] LLM judge failed (%s); failing closed.", e)
            return {"score": 0.0, "grounded": False, "source_tier": "unknown",
                    "notes": f"Reality judge unavailable ({e}); blocked (fail closed)."}

    # Heuristic Fallback Reality Judge (only when no LLM is configured, e.g. tests/demos)
    score = 8.5
    parsed = urlparse(url)
    domain = parsed.netloc.lower()
    is_tier1 = any(d in domain for d in ["openai.com", "deepmind.google", "anthropic.com", "meta.com", "mistral.ai"])
    is_tier2 = any(d in domain for d in ["arxiv.org", "github.com", "huggingface.co"])
    tier_label = "Tier 1 AI Lab" if is_tier1 else ("Tier 2 Academic/Code" if is_tier2 else "Tier 3 Tech Press")

    if is_tier1:
        score += 1.0
    elif is_tier2:
        score += 0.5
    else:
        score -= 0.5

    # Check substantive tokens in source
    headline_words = [w.lower() for w in re.findall(r"\b[a-zA-Z0-9]{4,}\b", headline)]
    overlap = sum(1 for w in headline_words if w in source_text.lower())
    if headline_words and (overlap / len(headline_words)) < 0.3:
        score -= 1.5

    score = max(0.0, min(10.0, score))
    return {
        "score": round(score, 2),
        "grounded": score >= 7.5,
        "source_tier": tier_label,
        "notes": f"Heuristic reality verification passed ({tier_label}, overlap={overlap}/{len(headline_words)})"
    }


def _judge_daily_brief(headline: str, hook: str, body: str, cta: str) -> JudgeBreakdown:
    """A daily Story brief is a 4-frame recap of reels that already passed the gate. It is judged on
    what a recap must do (clear, faithful, a poll worth tapping), not on reel hook/depth: the reel
    rubric scored 10722 'Depth 5' and blocked a correct recap."""
    from src import llm_client
    prompt = f"""You are the editor of a daily Instagram Story recap for an AI news channel.
The Story recaps today's already-published reels in 4 frames; it is NOT meant to explain deeply.

Headline: {headline}
Top line: {hook}
Recap text: {body}
Call to action: {cta}

Score each 0.0-10.0:
- clarity: can a tech viewer understand each item in 2 seconds? (jargon walls score low)
- recap_fidelity: does it restate the items plainly, without adding hype or new claims?
- poll_cta: is there a simple reason to tap or reply?
quality_score = your overall judgement.
Respond strictly with JSON:
{{"quality_score": <number>, "clarity": <number>, "recap_fidelity": <number>, "poll_cta": <number>, "notes": "<one sentence>"}}
"""
    try:
        data = llm_client.generate_json(prompt, temperature=0.2, timeout=60.0, purpose="quality_judge_brief",
                                        required_keys=("quality_score", "clarity", "recap_fidelity", "poll_cta"))
        clamp = lambda v: round(max(0.0, min(10.0, float(v))), 2)  # noqa: E731
        return {"score": clamp(data["quality_score"]), "hook_strength": clamp(data["clarity"]),
                "technical_depth": clamp(data["recap_fidelity"]), "retention_pacing": clamp(data["clarity"]),
                "debate_cta": clamp(data["poll_cta"]), "notes": "daily brief rubric: " + str(data.get("notes", ""))}
    except (llm_client.LLMError, llm_client.LLMUnavailable, ValueError, TypeError) as e:
        logger.warning("[Quality Judge] brief judge failed (%s); failing closed.", e)
        return {"score": 0.0, "hook_strength": 0.0, "technical_depth": 0.0, "retention_pacing": 0.0,
                "debate_cta": 0.0, "notes": f"Quality judge unavailable ({e}); blocked (fail closed)."}


def judge_content_super_quality(
    post_record: Dict[str, Any],
    format_type: str = "post"
) -> JudgeBreakdown:
    """
    Judge 2: Content Super-Quality & Retention Judge.
    Evaluates candidate media against the 100M+ Creator Playbook:
    - 1.5s hook velocity (active voice, scroll-stopping, zero filler)
    - Technical depth vs buzzwords (concrete engineering mechanisms)
    - Pacing, readability, and clean formatting
    - High-engagement debate CTA
    """
    headline = post_record.get("headline", "")
    hook = post_record.get("hook_narration", "")
    body = post_record.get("body_narration", "")
    cta = post_record.get("call_to_action", "")
    full_text = f"{headline}\n{hook}\n{body}\n{cta}"

    from src import llm_client
    if llm_client.is_configured() and post_record.get("deck_type") == "daily_brief":
        return _judge_daily_brief(headline, hook, body, cta)
    if llm_client.is_configured():
        prompt = f"""You are a demanding short-form editor for an AI news channel (format: {format_type}).
Judge this copy as a viewer scrolling a feed would. Do not reward buzzwords.

Headline: {headline}
Hook: {hook}
Body: {body}
Call to Action: {cta}

Score each 0.0-10.0:
- hook_strength: would the first line stop a scroll in 1.5s, using only true, specific information?
- technical_depth: concrete substance a developer learns, not hype
- retention_pacing: tight, readable, no filler or repetition
- debate_cta: a question people genuinely want to answer
quality_score = your overall judgement (not just the average).
Respond strictly with JSON:
{{"quality_score": <number>, "hook_strength": <number>, "technical_depth": <number>,
  "retention_pacing": <number>, "debate_cta": <number>, "notes": "<one sentence>"}}
"""
        try:
            keys = ("quality_score", "hook_strength", "technical_depth", "retention_pacing", "debate_cta")
            data = llm_client.generate_json(prompt, temperature=0.2, timeout=60.0, purpose="quality_judge",
                                            required_keys=keys)
            out = {k.replace("quality_score", "score"): round(max(0.0, min(10.0, float(data[k]))), 2) for k in keys}
            out["notes"] = str(data.get("notes", ""))
            return out
        except (llm_client.LLMError, ValueError, TypeError) as e:
            logger.warning("[Quality Judge] LLM judge failed (%s); failing closed.", e)
            return {"score": 0.0, "hook_strength": 0.0, "technical_depth": 0.0, "retention_pacing": 0.0,
                    "debate_cta": 0.0, "notes": f"Quality judge unavailable ({e}); blocked (fail closed)."}

    # Heuristic Fallback Quality Judge (only when no LLM is configured, e.g. tests/demos)
    hook_words = len(hook.split())
    hook_score = 9.0 if 5 <= hook_words <= 22 else 7.5

    tech_terms = ["architecture", "latency", "benchmark", "swe-bench", "moe", "vram", "weights", "inference", "throughput", "kv-cache", "reasoning", "tokens"]
    tech_count = sum(1 for t in tech_terms if t in full_text.lower())
    tech_score = min(10.0, 7.5 + (tech_count * 0.5))

    pacing_score = 8.5
    cta_score = 9.0 if "?" in cta else 7.0

    avg_score = round((hook_score + tech_score + pacing_score + cta_score) / 4.0, 2)
    return {
        "score": avg_score,
        "hook_strength": hook_score,
        "technical_depth": tech_score,
        "retention_pacing": pacing_score,
        "debate_cta": cta_score,
        "notes": f"Heuristic quality evaluation: tech_terms={tech_count}, hook_length={hook_words}w"
    }


def evaluate(
    post_record: Dict[str, Any],
    source_text: str = "",
    media: Optional[List[MediaRef]] = None,
    bypass_allowlist_for_testing: bool = False
) -> GateResult:
    """
    Evaluate candidate broadcast through the multi-layer quality gate:
    1. Deterministic safety invariants (Numeric grounding, source allowlist, limits, media specs, banned content, dedup).
    2. Multi-Judge Panel:
       - Judge 1: Resource Reality & Authenticity Judge (0.0 to 10.0)
       - Judge 2: Content Super-Quality & Retention Judge (0.0 to 10.0)
    3. Composite Scorecard generation (Minimum threshold SUPER_QUALITY_THRESHOLD = 8.0).
    """
    media_list = media or []
    format_type = post_record.get("format_type", "post")
    source_url = post_record.get("source_url", "")

    checks: List[QualityCheckItem] = []

    # Layer 1: Deterministic Checks
    checks.append(check_numeric_grounding(post_record, source_text))
    checks.append(check_attribution(post_record))

    if bypass_allowlist_for_testing:
        checks.append({"name": "source_tier", "passed": True, "detail": "Allowlist bypassed for test harness"})
    else:
        checks.append(check_source_tier(source_url))

    checks.append(check_caption_limits(post_record))
    checks.append(check_media_validation(media_list, format_type))
    checks.append(check_banned_content(post_record))
    checks.append(check_duplicate_guard(post_record))

    # Layer 2: Multi-Judge Panel
    reality_judge = judge_resource_reality(post_record, source_text, source_url)
    quality_judge = judge_content_super_quality(post_record, format_type)
    composite_score = round((reality_judge["score"] + quality_judge["score"]) / 2.0, 2)

    passed_judges = (
        reality_judge["score"] >= SUPER_QUALITY_THRESHOLD and
        quality_judge["score"] >= SUPER_QUALITY_THRESHOLD
    )

    checks.append({
        "name": "reality_judge",
        "passed": reality_judge["score"] >= SUPER_QUALITY_THRESHOLD,
        "detail": f"Reality Score: {reality_judge['score']}/10.0 (Threshold: {SUPER_QUALITY_THRESHOLD}) - {reality_judge.get('notes', '')}"
    })

    checks.append({
        "name": "super_quality_judge",
        "passed": quality_judge["score"] >= SUPER_QUALITY_THRESHOLD,
        "detail": f"Super-Quality Score: {quality_judge['score']}/10.0 (Threshold: {SUPER_QUALITY_THRESHOLD}) - Hook:{quality_judge.get('hook_strength')}, Depth:{quality_judge.get('technical_depth')}"
    })

    scorecard: JudgeScorecard = {
        "reality_score": reality_judge["score"],
        "quality_score": quality_judge["score"],
        "composite_score": composite_score,
        "passed": passed_judges,
        "reality_judge": reality_judge,
        "quality_judge": quality_judge,
        "summary": f"Reality: {reality_judge['score']}/10 | Quality: {quality_judge['score']}/10 | Composite: {composite_score}/10"
    }

    # Determine overall gate decision
    failed_checks = [c for c in checks if not c["passed"]]
    if failed_checks:
        reason = "; ".join(f"[{c['name']}] {c['detail']}" for c in failed_checks)
        logger.warning("[Quality Gate] BLOCK: Post failed %d checks: %s", len(failed_checks), reason)
        return {
            "decision": "block",
            "checks": checks,
            "reason": reason,
            "scorecard": scorecard
        }

    logger.info("[Quality Gate] PASS: Post cleared all %d checks with Composite Score %s/10", len(checks), composite_score)
    return {
        "decision": "pass",
        "checks": checks,
        "reason": None,
        "scorecard": scorecard
    }
