"""
Per-platform caption writer.

Before: one markdown-heavy template ("**POST // ARCHITECTURE BRIEFING**", literal
asterisks on IG/TikTok, #Reels #Shorts on TikTok) was sent everywhere.

Now each platform gets copy written for how people read it there, then a
deterministic enforcer applies the hard rules (length, hashtag count, no markdown,
source credit, AI-generated label for video, grounded numbers). If the LLM is
unavailable or its copy breaks a rule, a clean deterministic caption is used for
that platform instead.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from src import llm_client
from src.grounding import ungrounded_numbers

logger = logging.getLogger("caption_writer")

BRAND_HANDLE = "@Eraof_Ai"

PLATFORM_RULES: Dict[str, Dict[str, Any]] = {
    "instagram": {"max_chars": 2200, "hashtags": (3, 5), "link": "domain",
                  "style": "First line names the model/company (search keywords) and hooks; then 2-4 short paragraphs, the 'what this means for you' line, a question, then 3-5 specific hashtags. Links are not clickable."},
    "facebook": {"max_chars": 1500, "hashtags": (0, 3), "link": "comment",
                 "style": "Conversational, 2-3 short paragraphs, a question. No link in the text (it goes in the first comment)."},
    "tiktok": {"max_chars": 300, "hashtags": (3, 5), "link": "none",
               "style": "One punchy line plus one supporting line. Searchable keywords. No links."},
    "threads": {"max_chars": 500, "hashtags": (0, 1), "link": "comment",
                "style": "Conversational take in 2-3 sentences, ends with a question. One topic tag max. No link (it goes in a reply)."},
    "x": {"max_chars": 280, "hashtags": (0, 2), "link": "url",
          "style": "One tight sentence with the key fact, then the source link. URLs count as 23 chars."},
    "telegram": {"max_chars": 1000, "hashtags": (0, 2), "link": "url",
                 "style": "Newsy summary: headline line, 2-3 bullet-like lines using '•', source link."},
    "youtube": {"max_chars": 900, "hashtags": (2, 3), "link": "url",
                "style": "First line is a search-friendly title (<= 90 chars), then 2-3 lines, source link, hashtags."},
}
PLATFORMS = tuple(PLATFORM_RULES)

# Tags that are wrong on a platform (cross-posting tells).
BANNED_TAGS = {
    "tiktok": {"#reels", "#shorts", "#instagram", "#youtubeshorts"},
    "instagram": {"#shorts", "#tiktok", "#fyp", "#foryou", "#youtubeshorts"},
    "youtube": {"#reels", "#tiktok", "#fyp"},
    "facebook": {"#fyp", "#tiktok", "#shorts"},
    "threads": {"#fyp", "#reels", "#shorts"},
    "x": {"#fyp", "#reels", "#shorts"},
    "telegram": {"#fyp", "#reels", "#shorts"},
}

_MD_RE = [
    (re.compile(r"\*\*(.+?)\*\*", re.S), r"\1"), (re.compile(r"__(.+?)__", re.S), r"\1"),
    (re.compile(r"(?<!\w)\*(?!\s)(.+?)(?<!\s)\*(?!\w)"), r"\1"), (re.compile(r"`([^`]*)`"), r"\1"),
    (re.compile(r"^\s{0,3}#{1,6}\s+", re.M), ""), (re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)"), r"\1 \2"),
]
_TAG_RE = re.compile(r"(?<!\w)#[A-Za-z][A-Za-z0-9_]{1,40}")
_URL_RE = re.compile(r"https?://\S+")


def strip_markdown(text: str) -> str:
    for rx, rep in _MD_RE:
        text = rx.sub(rep, text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _domain(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _x_len(text: str) -> int:
    """X counts every URL as 23 characters."""
    return len(_URL_RE.sub("x" * 23, text))


def _truncate(text: str, limit: int, length=len) -> str:
    if length(text) <= limit:
        return text
    words = text.split(" ")
    while words and length(" ".join(words) + "…") > limit:
        words.pop()
    return (" ".join(words).rstrip(" ,;:-") + "…") if words else text[: max(0, limit - 1)] + "…"


def enforce(platform: str, text: str, *, url: str, lab: str, fmt: str, base_tags: List[str],
            prefer_base: bool = False) -> str:
    """Apply a platform's hard rules to a caption body. `prefer_base` puts `base_tags` ahead of tags in the text."""
    rules = PLATFORM_RULES[platform]
    text = strip_markdown(text or "")

    # Hashtags: pull them out, dedupe, drop banned, top up from base tags, cap.
    tags: List[str] = []
    found = _TAG_RE.findall(text)
    for t in (base_tags + found if prefer_base else found + base_tags):
        tl = t.lower()
        if tl in BANNED_TAGS.get(platform, set()) or tl in (x.lower() for x in tags):
            continue
        tags.append(t)
    body = _TAG_RE.sub("", text)
    body = re.sub(r"[ \t]+\n", "\n", re.sub(r"[ \t]{2,}", " ", body)).strip()
    lo, hi = rules["hashtags"]
    tags = tags[:hi]

    # Links: platform-appropriate form, exactly once. Source line, AI label and
    # hashtags form a protected tail; only the body is ever shortened.
    body = _URL_RE.sub("", body).strip() if (rules["link"] != "url" or url) else body
    # "comment": Meta/Threads favour link-free captions; the link is posted as the first comment/reply.
    tail: List[str] = []
    if rules["link"] == "url" and url:
        tail.append(url if platform == "x" else f"Source: {url}")
    elif rules["link"] == "domain" and url and _domain(url):
        tail.append(f"Source: {lab} ({_domain(url)})")
    if fmt == "reel" and "ai-generated" not in body.lower():
        tail.append("AI-generated video.")

    tag_line = " ".join(tags) if len(tags) >= lo else ""
    compact = platform in ("tiktok", "x")
    joiner = " " if compact else "\n"
    block_sep = " " if compact else "\n\n"
    tail_text = joiner.join(tail)
    suffix = "".join(part for part in (
        (block_sep + tail_text) if tail_text else "",
        (block_sep + tag_line) if tag_line else "",
    ))
    length = _x_len if platform == "x" else len
    body = _truncate(body, max(20, rules["max_chars"] - length(suffix)), length)
    return (body + suffix).strip()


def _base_tags(lab: str, fmt: str) -> List[str]:
    lab_tag = "#" + re.sub(r"[^A-Za-z0-9]", "", lab or "AI")
    tags = [lab_tag, "#AI", "#AINews", "#EraOfAI", "#TechNews"]
    return [t for i, t in enumerate(tags) if t.lower() not in (x.lower() for x in tags[:i])]


def post_pillar(f: Dict[str, str]) -> str:
    """The post's content pillar: `f["pillar"]` when given, else classified from its title and summary."""
    from src import pillars
    given = str(f.get("pillar") or "").strip()
    if given in pillars.pillars():
        return given
    summary = " ".join(str(f.get(k) or "") for k in ("hook", "mechanism", "implication"))
    return pillars.classify(str(f.get("title") or ""), summary)


def platform_tags(platform: str, f: Dict[str, str], *, lab: str, fmt: str) -> List[str]:
    """Base hashtags for one platform. Instagram uses the post's pillar set (led by the lab's tag)."""
    if platform != "instagram":
        return _base_tags(lab, fmt)
    from src import pillars
    lab_tag = _base_tags(lab, fmt)[0]
    hi = PLATFORM_RULES["instagram"]["hashtags"][1]
    picked = pillars.pick_hashtags(post_pillar(f), str(f.get("title") or ""), hi + 3, lead=[lab_tag])
    banned = BANNED_TAGS.get("instagram", set())
    return [t for t in picked if t.lower() not in banned][:hi]


def deterministic_caption(platform: str, f: Dict[str, str], *, url: str, lab: str, fmt: str) -> str:
    title, hook = f.get("title", ""), f.get("hook", "")
    mech, impl, proof, q = f.get("mechanism", ""), f.get("implication", ""), f.get("proof", ""), f.get("question", "")
    proof_line = proof if proof and not proof.lower().startswith("no benchmark") else ""
    if platform == "x":
        text = hook or title
    elif platform == "tiktok":
        text = f"{hook or title} {impl}".strip()
    elif platform == "threads":
        text = " ".join(x for x in (hook or title, impl, q) if x)
    elif platform == "telegram":
        lines = [title, "", *(f"• {x}" for x in (mech, impl, proof_line) if x)]
        text = "\n".join(lines)
    elif platform == "youtube":
        text = "\n".join(x for x in (title[:90], "", hook, impl, proof_line) if x is not None)
    else:  # instagram / facebook
        send = f.get("send_line", "")
        text = "\n\n".join(x for x in (hook or title, mech, proof_line, send or impl, q) if x)
    return enforce(platform, text, url=url, lab=lab, fmt=fmt, base_tags=platform_tags(platform, f, lab=lab, fmt=fmt),
                   prefer_base=platform == "instagram")


def _llm_captions(f: Dict[str, str], *, url: str, lab: str, fmt: str, platforms: List[str]) -> Dict[str, str]:
    specs = "\n".join(f"- {p}: max {PLATFORM_RULES[p]['max_chars']} chars, hashtags "
                      f"{PLATFORM_RULES[p]['hashtags'][0]}-{PLATFORM_RULES[p]['hashtags'][1]}. {PLATFORM_RULES[p]['style']}"
                      for p in platforms)
    prompt = f"""Write social captions for an AI news {fmt} from the Era of AI news desk.
Use ONLY these facts. Third person. No markdown, no asterisks, no hype words, no emojis spam (max 2).
Every number you use must appear in the FACTS. Never write as the company or any person.
For instagram and facebook, end the body with one short line that names who to send it to
(for example: "Send this to a friend who ships with ChatGPT."). Make it specific to this story, never generic.

FACTS:
title: {f.get('title')}
hook: {f.get('hook')}
how it works: {f.get('mechanism')}
why it matters: {f.get('implication')}
numbers: {f.get('proof')}
question for the audience: {f.get('question')}
what this means for you (forwardable line): {f.get('send_line')}
lab: {lab}
source: {url}

PLATFORMS:
{specs}

Respond with JSON mapping each platform name to its caption text: {{"instagram": "...", ...}}"""
    data = llm_client.generate_json(prompt, temperature=0.6, purpose="captions", timeout=60.0)
    return {p: str(data[p]) for p in platforms if isinstance(data.get(p), str) and data[p].strip()}


def _newsletter_line() -> str:
    """Optional newsletter CTA appended to link-in-comment posts (only when a newsletter exists)."""
    if not os.getenv("NEWSLETTER_URL", "").strip().startswith("https://"):
        return ""
    from src.brand_kit import links_url
    return f"\nWeekly AI brief by email: {links_url()}"


def write_captions(fields: Dict[str, str], *, url: str, lab: str, fmt: str,
                   platforms: Optional[List[str]] = None, source_text: str = "") -> Dict[str, str]:
    """
    Return {platform: caption} for every platform, plus legacy keys
    `short_form` (= instagram) and `microblog` (= threads) for older publishers.
    """
    platforms = list(platforms or PLATFORMS)
    grounded = [source_text, *fields.values(), url, lab]
    drafted: Dict[str, str] = {}
    if llm_client.is_configured():
        try:
            drafted = _llm_captions(fields, url=url, lab=lab, fmt=fmt, platforms=platforms)
        except (llm_client.LLMError, llm_client.LLMUnavailable) as exc:
            logger.warning("[Captions] LLM captions unavailable (%s); using deterministic captions.", exc)

    out: Dict[str, str] = {}
    for p in platforms:
        text = drafted.get(p)
        if text:
            final = enforce(p, text, url=url, lab=lab, fmt=fmt, base_tags=platform_tags(p, fields, lab=lab, fmt=fmt),
                            prefer_base=p == "instagram")
            bad = ungrounded_numbers(final, grounded)
            if not bad:
                out[p] = final
                continue
            logger.info("[Captions] %s caption had ungrounded numbers %s; using deterministic copy.", p, bad)
        out[p] = deterministic_caption(p, fields, url=url, lab=lab, fmt=fmt)

    # Link-in-comment platforms get their source link as a separate first comment/reply.
    for p in platforms:
        if PLATFORM_RULES[p]["link"] == "comment" and url:
            out[f"{p}_first_comment"] = f"Source: {url}" + _newsletter_line()
    out["short_form"] = out.get("instagram") or next(iter(out.values()), "")
    out["microblog"] = out.get("threads") or out.get("x") or out["short_form"]
    return out
