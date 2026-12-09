"""
Autonomous Broadcast Engine Pipeline for AI Tech Broadcaster
Implements:
1. Multi-Tier Harvesting (Tier 1 AI Labs, Tier 2 ArXiv/GitHub, Tier 3 Tech Press)
2. 14-Day Deterministic Deduplication against storage/published_history.db
3. Technical Qualification Filtering (>5% benchmark leaps, public weights, developer tooling)
4. Format Routing: Video (Veo 3.1 9:16) vs. Text_Image (Imagen 3.0 1:1)
5. Strict JSON Director Output Generation (Gemini 2.0 Flash)
6. Asset Generation & Cloudflare R2 Staging
7. Cryptographically Verified Telegram HITL Approval Gate Dispatch
8. 3-Hour Antigravity Sidecar Cron Orchestration
"""

import os
import re
import sys
import json
import time
import inspect
import sqlite3
import hashlib
import logging
import argparse
import warnings
from pathlib import Path
from urllib.parse import urlparse
from typing import Dict, Any, List, Optional
import httpx
import xml.etree.ElementTree as ET
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
import fcntl
from dotenv import load_dotenv

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

# Ensure root directory is on sys.path
root_dir = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root_dir))

from src.r2_storage import upload_media_to_r2, stage_media_asset
from src.publish_types import MediaRef, DispatchResult
from src.quality_gate import evaluate as evaluate_quality_gate
from src.publisher_autonomous import dispatch_autonomous_broadcast
from src.webhook_server import (
    DATABASE_PATH,
    generate_hmac_token,
    init_db
)
from src.mcp_social_server import (
    tool_sqlite_read_query,
    tool_sqlite_write_query,
    tool_web_fetch,
    tool_upload_media_to_r2,
    tool_send_telegram_approval
)
from src.carousel_generator import generate_carousel_deck, generate_story_slides
from src.video_synthesizer import synthesize_broadcast_video
from src.telegram_broadcaster import (
    dispatch_three_variants_to_telegram,
    send_telegram_post_carousel,
    send_telegram_story_deck,
    send_telegram_reel,
    TELEGRAM_CHANNEL_ID,
    TELEGRAM_CHAT_ID
)
from src.persona_manager import detect_persona
from src.repair_engine import get_active_learned_rules
from src import agent_reach_client
import asyncio

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

env_path = root_dir / "config" / ".env"
load_dotenv(dotenv_path=env_path)

logger = logging.getLogger("broadcast_pipeline")
log_file = root_dir / "storage" / "logs" / "broadcaster.log"
log_file.parent.mkdir(parents=True, exist_ok=True)
from src.log_setup import file_handler as _shared_file_handler  # noqa: E402
file_handler = _shared_file_handler()
if file_handler not in logger.handlers and file_handler not in logging.getLogger().handlers:
    logger.addHandler(file_handler)  # the web app's root logger may already write here
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
try:  # tag every log line with the current run/cycle id for end-to-end tracing
    from src import runlog
    runlog.install()
except Exception:
    pass

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
DIRECTOR_MODEL = os.getenv("DIRECTOR_MODEL", "gemini-3.8-flash")

from src import llm_client


class ScriptUnavailable(RuntimeError):
    """Raised when no grounded LLM script can be produced; the cycle must not publish."""

# Appended to every scriptwriter prompt. Credibility is the product.
NEWSROOM_INTEGRITY_RULES = """

NEWSROOM INTEGRITY RULES (override everything above):
- You are the Era of AI news desk. Report in the third person ("OpenAI released...").
- NEVER speak as, quote as, or impersonate any real person (CEOs, founders, researchers).
- NEVER greet as a company representative ("Hi everyone, X here at Y" is forbidden).
- Every number you write must appear verbatim in CONTENT. Never invent benchmarks, percentages, or speedups.
- No hype words the source does not support ("revolutionary", "breaks every benchmark", "SOTA") .
- Name only companies, products, people and organisations that appear in CONTENT, HEADLINE or
  PUBLISHER. Never add a parent company, partner or rival the source does not name.
- Match the source's certainty. If CONTENT says something "reduces" or "improves" a problem, do not
  write that it "eliminates" or "solves" it, or that it happens "without" the problem. Avoid absolute
  words (eliminates, zero, never, proves, guarantees, completely, final fix) unless CONTENT uses them.
- Describe the work in CONTENT's own terms: training vs serving/inference, research vs product,
  preview vs general availability, hardware spec vs software result. Never swap one for the other.
"""
STAGING_DIR = root_dir / "storage" / "staging"
STAGING_DIR.mkdir(parents=True, exist_ok=True)

# Curated Primary Feeds conforming strictly to Section 2 of Constitution & Direct AI Labs
FEED_SOURCES = [
    # Tier 1: Primary AI Labs (Direct Company Feeds & APIs)
    {"tier": 1, "name": "OpenAI News", "url": "https://openai.com/news/rss.xml", "type": "rss"},
    {"tier": 1, "name": "Google AI Blog", "url": "https://blog.google/technology/ai/rss/", "type": "rss"},
    {"tier": 1, "name": "Google DeepMind", "url": "https://deepmind.google/blog/", "type": "html"},
    {"tier": 1, "name": "Anthropic Research", "url": "https://www.anthropic.com/news", "type": "html"},
    {"tier": 1, "name": "Mistral AI", "url": "https://mistral.ai/news/rss", "type": "rss"},
    {"tier": 1, "name": "DeepSeek Models (HF)", "url": "https://huggingface.co/api/models?sort=lastModified&direction=-1&author=deepseek-ai&limit=5", "type": "json_hf_models", "author": "DeepSeek"},
    {"tier": 1, "name": "Qwen Models (HF)", "url": "https://huggingface.co/api/models?sort=lastModified&direction=-1&author=Qwen&limit=5", "type": "json_hf_models", "author": "Qwen"},
    {"tier": 1, "name": "Meta AI Blog", "url": "https://ai.meta.com/blog/", "type": "html"},
    {"tier": 1, "name": "Hugging Face Daily Papers", "url": "https://huggingface.co/api/daily_papers", "type": "json_hf_papers"},
    {"tier": 1, "name": "Hugging Face Blog", "url": "https://huggingface.co/blog/feed.xml", "type": "rss"},
    # Real-Time Dynamic AI Intelligence Feeds
    {"tier": 1, "name": "HackerNews AI", "url": "https://hn.algolia.com/api/v1/search_by_date?tags=story&query=AI+OR+LLM+OR+DeepSeek+OR+Gemini&hitsPerPage=20", "type": "json_hn"},
    {"tier": 1, "name": "Google News AI", "url": "https://news.google.com/rss/search?q=Artificial+Intelligence+LLM+OR+DeepSeek+OR+OpenAI+when:1d&hl=en-US&gl=US&ceid=US:en", "type": "rss"},
    # Tier 2: Academic Preprints & Core Runtime Releases
    {"tier": 2, "name": "ArXiv cs.CL (LLMs)", "url": "https://rss.arxiv.org/rss/cs.CL", "type": "rss"},
    {"tier": 2, "name": "ArXiv cs.AI Recent", "url": "https://rss.arxiv.org/rss/cs.AI", "type": "rss"},
    {"tier": 2, "name": "ArXiv cs.CV (Vision & Video)", "url": "https://rss.arxiv.org/rss/cs.CV", "type": "rss"},
    {"tier": 2, "name": "vLLM Releases", "url": "https://github.com/vllm-project/vllm/releases.atom", "type": "atom"},
    {"tier": 2, "name": "Ollama Releases", "url": "https://github.com/ollama/ollama/releases.atom", "type": "atom"},
    # Tier 3: Tier-1 Tech Publications
    {"tier": 3, "name": "TechCrunch AI", "url": "https://techcrunch.com/category/artificial-intelligence/feed/", "type": "rss"},
    {"tier": 3, "name": "VentureBeat AI", "url": "https://venturebeat.com/category/ai/feed", "type": "rss"},
    {"tier": 3, "name": "Ars Technica AI", "url": "https://arstechnica.com/tag/ai/feed/", "type": "rss"}
]


# ---------------------------------------------------------------------------
# Step 1: Deterministic Deduplication Check (14-Day Window)
# ---------------------------------------------------------------------------

def is_already_covered(source_url: str, headline_candidate: str = "") -> bool:
    """
    Check if URL or story was processed within the last 14 days.
    Constitutional Invariant: Strictly deduplicate against storage/published_history.db.
    Ensures every news item is published exactly ONCE.
    """
    from urllib.parse import urlparse, urlunparse

    parsed = urlparse(source_url)
    clean_url = urlunparse((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", "", ""))

    with sqlite3.connect(DATABASE_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        # Check exact and normalized source_url match
        cursor.execute("SELECT id, headline, approval_status, publish_status, publish_attempts, source_url FROM posts")
        all_posts = cursor.fetchall()

        for post in all_posts:
            # Check if this post failed with attempts remaining (< 3)
            p_status = post["publish_status"] or post["approval_status"]
            p_attempts = post["publish_attempts"] or 0
            if p_status == "failed" and p_attempts < 3:
                # Eligible for retry, do not mark as covered
                continue

            p_parsed = urlparse(post["source_url"] or "")
            p_clean = urlunparse((p_parsed.scheme, p_parsed.netloc, (p_parsed.path or "").rstrip("/"), "", "", ""))
            if clean_url == p_clean:
                logger.info("Deduplication Hit: URL already in history (ID %s, status=%s, pub_status=%s): %s", post["id"], post["approval_status"], post["publish_status"], source_url)
                return True

        # Token overlap deduplication: strictly flag duplicate if headlines share >= 50% distinctive terms
        if headline_candidate:
            cand_tokens = set(re.findall(r"\b[a-z0-9]{3,}\b", headline_candidate.lower()))
            common_stops = {"the", "and", "for", "with", "this", "that", "from", "how", "what", "are", "new", "ai", "model", "models", "announces", "introduces", "releases"}
            cand_distinct = cand_tokens - common_stops

            if cand_distinct:
                for post in all_posts:
                    p_status = post["publish_status"] or post["approval_status"]
                    p_attempts = post["publish_attempts"] or 0
                    if p_status == "failed" and p_attempts < 3:
                        continue

                    p_headline = post["headline"] or ""
                    p_tokens = set(re.findall(r"\b[a-z0-9]{3,}\b", p_headline.lower()))
                    p_distinct = p_tokens - common_stops
                    if not p_distinct:
                        continue

                    intersection = cand_distinct.intersection(p_distinct)
                    union = cand_distinct.union(p_distinct)
                    similarity = len(intersection) / len(union) if union else 0.0

                    if similarity >= 0.50:
                        logger.info("Deduplication Hit: Story overlap (%.0f%%) with ID %s (%s)", similarity * 100, post["id"], p_headline)
                        return True

        # Semantic Vector Collision Check
        if headline_candidate:
            try:
                from src.semantic_memory import SemanticMemoryEngine
                semantic_engine = SemanticMemoryEngine()
                collided, match = semantic_engine.check_semantic_collision(
                    candidate_headline=headline_candidate,
                    threshold=0.75
                )
                if collided and match:
                    logger.info(
                        "Deduplication Hit: Semantic memory collision (score=%.2f) with Post #%s ('%s')",
                        match["similarity_score"], match["matched_post_id"], match["matched_headline"]
                    )
                    return True
            except Exception as sem_err:
                logger.debug("Semantic deduplication check skipped: %s", sem_err)

    return False


# ---------------------------------------------------------------------------
# Step 2: Information Harvesting
# ---------------------------------------------------------------------------

def harvest_candidate_stories() -> List[Dict[str, Any]]:
    """
    Scrape and query Tier 1, 2, and 3 sources.
    Returns prioritized candidate story metadata.
    """
    candidates = []
    use_engine = os.getenv("ENABLE_SOURCE_ENGINE", "true").strip().lower() in ("true", "1", "yes", "on")
    if use_engine:
        logger.info("Beginning harvest via Lab Radar source engine (official lab channels)...")
        try:
            from src import source_engine
            candidates = source_engine.harvest_candidates()
        except Exception as engine_err:
            logger.warning("Source engine failed (%s); falling back to legacy feeds.", engine_err)
            candidates = []
            use_engine = False
    if not use_engine:
        logger.info("Beginning harvest across Tier 1, 2, and 3 feeds...")

    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AI-Tech-Broadcaster/2.0"}

    for feed in ([] if use_engine else FEED_SOURCES):
        try:
            with httpx.Client(timeout=15.0, follow_redirects=True) as client:
                resp = client.get(feed["url"], headers=headers)
                if resp.status_code != 200:
                    continue

                found_links = set()

                if feed["type"] == "json_hn":
                    try:
                        data = resp.json()
                        for hit in data.get("hits", [])[:6]:
                            title = hit.get("title", "").strip()
                            url = hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID')}"
                            if title and url and url not in found_links:
                                found_links.add(url)
                                candidates.append({
                                    "tier": feed["tier"],
                                    "source_name": feed["name"],
                                    "headline": title,
                                    "url": url,
                                    "summary": title
                                })
                    except Exception:
                        pass

                elif feed["type"] == "json_hf_papers":
                    try:
                        data = resp.json()
                        for item in data[:8]:
                            p = item.get("paper", {})
                            pid = p.get("id") or item.get("id")
                            title = item.get("title") or p.get("title", "")
                            summary = item.get("summary") or p.get("summary", "")
                            url = f"https://huggingface.co/papers/{pid}" if pid else ""
                            if title and url and url not in found_links:
                                found_links.add(url)
                                candidates.append({
                                    "tier": feed["tier"],
                                    "source_name": feed["name"],
                                    "headline": title.strip(),
                                    "url": url,
                                    "summary": summary[:600]
                                })
                    except Exception:
                        pass

                elif feed["type"] == "json_hf_models":
                    try:
                        data = resp.json()
                        author = feed.get("author", "AI Lab")
                        for m in data[:5]:
                            mid = m.get("id")
                            if not mid:
                                continue
                            url = f"https://huggingface.co/{mid}"
                            model_name = mid.split("/")[-1]
                            headline = f"{author} Releases {model_name} Model Weights"
                            if url not in found_links:
                                found_links.add(url)
                                candidates.append({
                                    "tier": feed["tier"],
                                    "source_name": feed["name"],
                                    "headline": headline,
                                    "url": url,
                                    "summary": f"Official model weights release of {mid} on Hugging Face Hub."
                                })
                    except Exception:
                        pass

                elif feed["type"] == "atom":
                    try:
                        root = ET.fromstring(resp.content)
                        ns = {"atom": "http://www.w3.org/2005/Atom"}
                        entries = root.findall(".//atom:entry", ns) or root.findall(".//entry")
                        for entry in entries[:4]:
                            title_el = entry.find("atom:title", ns) if ns else entry.find("title")
                            link_el = entry.find("atom:link", ns) if ns else entry.find("link")
                            title = title_el.text.strip() if title_el is not None and title_el.text else ""
                            link = link_el.get("href", "").strip() if link_el is not None else ""
                            if title and link and link not in found_links:
                                found_links.add(link)
                                candidates.append({
                                    "tier": feed["tier"],
                                    "source_name": feed["name"],
                                    "headline": title,
                                    "url": link,
                                    "summary": title
                                })
                    except Exception:
                        pass

                elif feed["type"] == "rss":
                    try:
                        root = ET.fromstring(resp.content)
                        items = root.findall(".//item")
                        for item in items[:6]:
                            title_el = item.find("title")
                            link_el = item.find("link")
                            desc_el = item.find("description")
                            title = title_el.text.strip() if title_el is not None and title_el.text else ""
                            link = link_el.text.strip() if link_el is not None and link_el.text else ""
                            description = desc_el.text.strip() if desc_el is not None and desc_el.text else ""
                            if title and link and link not in found_links:
                                found_links.add(link)
                                candidates.append({
                                    "tier": feed["tier"],
                                    "source_name": feed["name"],
                                    "headline": title,
                                    "url": link,
                                    "summary": description[:600]
                                })
                    except Exception:
                        # Fallback to BeautifulSoup if XML malformed
                        soup = BeautifulSoup(resp.text, "html.parser")
                        for item in soup.find_all("item")[:6]:
                            title = item.title.text.strip() if item.title else ""
                            link = ""
                            if item.link:
                                link = item.link.text.strip() or (item.link.next_sibling and str(item.link.next_sibling).strip())
                            description = item.description.text.strip() if item.description else ""
                            if title and link and link not in found_links:
                                found_links.add(link)
                                candidates.append({
                                    "tier": feed["tier"],
                                    "source_name": feed["name"],
                                    "headline": title,
                                    "url": link,
                                    "summary": description[:600]
                                })

                else:
                    soup = BeautifulSoup(resp.text, "html.parser")
                    # HTML link parsing
                    for a in soup.find_all("a", href=True):
                        href = a["href"]
                        text = a.get_text(strip=True)
                        if len(text) < 15 or len(text) > 140:
                            continue
                        # Normalize relative URL
                        if href.startswith("/"):
                            from urllib.parse import urljoin
                            href = urljoin(feed["url"], href)
                        elif not href.startswith("http"):
                            continue

                        # Filter for technical content
                        keywords = ["model", "benchmark", "release", "weights", "agent", "reasoning", "breakthrough", "architecture", "vlm", "llm", "arxiv"]
                        if any(kw in text.lower() or kw in href.lower() for kw in keywords):
                            if href not in found_links:
                                found_links.add(href)
                                candidates.append({
                                    "tier": feed["tier"],
                                    "source_name": feed["name"],
                                    "headline": text,
                                    "url": href,
                                    "summary": text
                                })
                        if len(found_links) >= 3:
                            break
        except Exception as e:
            logger.debug("Failed harvesting %s: %s", feed["name"], e)

    # Optional Tier-A GitHub AI breakthrough harvesting via Agent-Reach (zero browser, zero YouTube)
    enable_reach = os.getenv("ENABLE_AGENT_REACH", "true").strip().lower() in ("true", "1", "yes", "on")
    if enable_reach:
        try:
            if agent_reach_client.is_available():
                seen_urls = {c.get("url") for c in candidates if c.get("url")}
                gh_queries = (
                    "LLM inference engine",
                    "AI agent framework",
                    "video generation AI model",
                )
                for query in gh_queries:
                    repos = agent_reach_client.search_github_ai(query, limit=3)
                    for item in repos:
                        url = (item.get("url") or "").strip()
                        title = (item.get("title") or "").strip()
                        if not url or not title or url in seen_urls:
                            continue
                        host = (urlparse(url).hostname or "").lower()
                        if "youtube.com" in host or host == "youtu.be":
                            continue
                        if host not in ("github.com", "www.github.com"):
                            continue

                        raw_meta = item.get("raw") if isinstance(item.get("raw"), dict) else {}
                        desc = (item.get("text") or raw_meta.get("description") or "").strip()
                        stars = raw_meta.get("stargazers_count")
                        lang = raw_meta.get("language")
                        headline = (
                            f"GitHub AI Breakthrough: {title} — {desc[:90]}"
                            if desc
                            else f"GitHub AI Breakthrough: {title}"
                        )
                        meta_bits = [
                            bit
                            for bit in (
                                f"{stars:,} stars" if isinstance(stars, int) else None,
                                lang if isinstance(lang, str) and lang else None,
                            )
                            if bit
                        ]
                        meta_suffix = f" ({', '.join(meta_bits)})" if meta_bits else ""
                        summary = f"{desc or title}{meta_suffix}".strip()

                        seen_urls.add(url)
                        candidates.append({
                            "tier": 2,
                            "source_name": "Agent-Reach GitHub",
                            "headline": headline,
                            "url": url,
                            "summary": summary[:600],
                        })
        except Exception as gh_err:
            logger.debug("Optional Agent-Reach GitHub harvesting skipped: %s", gh_err)

    # Engine signals carry a 0-100 score and rank first; legacy items keep tier order.
    candidates.sort(key=lambda x: (0, -float(x["score"])) if "score" in x else (x["tier"], 0.0))
    logger.info("Harvested %d candidate stories from primary sources.", len(candidates))
    return candidates


# ---------------------------------------------------------------------------
# Step 3: Technical Verification & Qualification Threshold
# ---------------------------------------------------------------------------

def qualify_candidate_story(candidate: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Fetch raw documentation and strictly verify qualification thresholds:
    - Quantifiable Capability Leap (>5% benchmark advancement)
    - Public Weight / Endpoint Availability
    - Breakthrough Developer Tooling
    """
    url = candidate["url"]
    if is_already_covered(url, candidate["headline"]):
        return None

    # Fetch primary documentation via MCP web-fetcher
    try:
        fetch_data = tool_web_fetch(url)
    except Exception as e:
        logger.warning("Qualify candidate fetch exception for %s: %s", url, e)
        fetch_data = {}

    content = fetch_data.get("content", "")
    if len(content) < 200:
        content = candidate.get("summary", "")
        if len(content) < 40:
            logger.debug("Source content too brief for verification: %s", url)
            return None

    content_lower = content.lower()

    # Criteria 1: Quantifiable Capability Leap
    has_benchmark_leap = bool(
        re.search(r"(\b\d{1,2}(?:\.\d+)?%|\b\+\d{1,2}(?:\.\d+)?%)\s+(?:gain|improvement|increase|higher|better|swe-bench|mmlu|gsm8k|math)", content_lower)
        or ("benchmark" in content_lower and ("outperform" in content_lower or "state-of-the-art" in content_lower or "sota" in content_lower))
    )

    # Criteria 2: Public Weight / Endpoint Availability
    has_public_release = bool(
        "open weights" in content_lower
        or "huggingface.co" in content_lower
        or "github.com" in content_lower
        or "api general availability" in content_lower
        or "checkpoints available" in content_lower
        or "weights released" in content_lower
    )

    # Criteria 3: Breakthrough Developer Tooling
    has_tooling_breakthrough = bool(
        "developer framework" in content_lower
        or "open-source framework" in content_lower
        or "inference engine" in content_lower
        or "agent framework" in content_lower
        or "compiler" in content_lower
        or "context window" in content_lower
    )

    if not (has_benchmark_leap or has_public_release or has_tooling_breakthrough):
        logger.debug("Candidate rejected: Does not meet technical qualification thresholds (%s)", url)
        return None

    logger.info("QUALIFIED STORY: '%s' (Tier %s) [Leap=%s, Release=%s, Tooling=%s]",
                candidate["headline"], candidate["tier"], has_benchmark_leap, has_public_release, has_tooling_breakthrough)

    return {
        "candidate": candidate,
        "raw_content": content,
        "title": fetch_data.get("title", candidate["headline"]),
        "has_benchmark_leap": has_benchmark_leap,
        "has_public_release": has_public_release,
        "has_tooling_breakthrough": has_tooling_breakthrough
    }


# ---------------------------------------------------------------------------
# Step 4: AI-News Video Agent Prompt Architecture
# [Step 1: CURATOR] -> [Step 2: SCRIPTWRITER] -> [Step 3: FORMAT ROUTER]
# ---------------------------------------------------------------------------

def score_story_curation(headline: str, summary: str, url: str) -> Dict[str, Any]:
    """
    Agent Step 1: CURATOR
    Scores raw AI update across 4 dimensions (0-10 each).
    Threshold: total_score >= 25/40 required to qualify for broadcast.
    """
    prompt = f"""You are the Curator for AI Tech Broadcaster.
Score the following raw AI update on four strict dimensions (0-10 each):
- technical_consequence: Does this change how systems are built or frontier architectures operate?
- breadth_of_impact: How many developers, AI engineers, and researchers does this touch?
- visual_explainability: Can the core mechanism be demonstrated visually in under 5 seconds?
- novelty_recency: Is this genuinely new / verified release or an incremental marketing rehash?

HEADLINE: {headline}
SUMMARY: {summary}
SOURCE: {url}

Respond ONLY with a JSON object:
{{
  "scores": {{
    "technical_consequence": 8,
    "breadth_of_impact": 7,
    "visual_explainability": 8,
    "novelty_recency": 8,
    "total": 31
  }},
  "qualifies": true,
  "justification": "Verified architectural breakthrough with public developer tooling implications."
}}
"""
    try:
        parsed = llm_client.generate_json(prompt, temperature=0.1, timeout=25.0, purpose="curator")
        if isinstance(parsed.get("scores"), dict):
            return parsed
    except llm_client.LLMUnavailable:
        pass
    except llm_client.LLMError as e:
        logger.warning("Curator LLM failed: %s. Using heuristic curator.", e)

    # Heuristic Fallback
    text_lower = f"{headline} {summary}".lower()
    score_tech = 8 if any(k in text_lower for k in ["reasoning", "swe-bench", "sota", "architecture", "tpu", "transformer", "latency"]) else 6
    score_breadth = 8 if any(k in text_lower for k in ["deepmind", "openai", "anthropic", "google", "meta", "gemini", "claude", "deepseek"]) else 6
    score_visual = 8 if any(k in text_lower for k in ["benchmark", "radar", "multimodal", "code", "agent", "workflow"]) else 6
    score_novelty = 9 if any(k in text_lower for k in ["breakthrough", "releases", "launches", "verified", "2.5", "3.7", "flash"]) else 7
    total = score_tech + score_breadth + score_visual + score_novelty
    return {
        "scores": {
            "technical_consequence": score_tech,
            "breadth_of_impact": score_breadth,
            "visual_explainability": score_visual,
            "novelty_recency": score_novelty,
            "total": total
        },
        "qualifies": total >= 25,
        "justification": f"Heuristic qualification: High-signal AI update with total score {total}/40."
    }


# ---------------------------------------------------------------------------
# Step 4: AI-News Video Agent Prompt Architecture & Format Affinity Scoring
# [Step 1: CURATOR] -> [Step 2: SCRIPTWRITER] -> [Step 3: FORMAT ROUTER]
# ---------------------------------------------------------------------------

def compute_format_affinity_score(candidate: Dict[str, Any], format_type: str) -> float:
    """
    Compute format affinity score for a candidate story.
    - reel: Prioritizes high-velocity leaps, speed/latency improvements, frontier models, demo capabilities.
    - post: Prioritizes deep architectural breakdowns, systems design, preprints, benchmarks, open weights.
    - story: Prioritizes controversies, debates, polls, community comparisons, and daily flashes.
    """
    scores = candidate.get("curation_scores", {})
    base = float(scores.get("total", 25))
    headline = (candidate.get("headline") or "").lower()
    summary = (candidate.get("summary") or "").lower()
    text = f"{headline} {summary}"

    bonus = 0.0
    fmt = format_type.lower().strip()
    if fmt in ["reel", "reels", "video"]:
        bonus += scores.get("visual_explainability", 0) * 1.0
        bonus += scores.get("novelty_recency", 0) * 0.6
        if any(k in text for k in ["claude", "gemini", "openai", "gpt", "deepseek", "qwen", "groq", "breakthrough", "releases", "launches", "shatters"]):
            bonus += 5.0
        if any(k in text for k in ["latency", "speed", "faster", "real-time", "video", "multimodal", "agent", "sub-second"]):
            bonus += 4.0

    elif fmt in ["post", "posts", "carousel"]:
        bonus += scores.get("technical_consequence", 0) * 1.0
        bonus += scores.get("breadth_of_impact", 0) * 0.6
        if any(k in text for k in ["architecture", "weights", "open-source", "arxiv", "paper", "pre-training", "attention", "quantization", "vllm", "framework"]):
            bonus += 5.0
        if any(k in text for k in ["benchmark", "swe-bench", "eval", "throughput", "vram", "hardware", "serving", "parameter"]):
            bonus += 4.0

    elif fmt in ["story", "stories"]:
        if any(k in text for k in ["vs", "compare", "leaderboard", "debate", "controversy", "poll", "which", "frontier"]):
            bonus += 6.0
        bonus += scores.get("breadth_of_impact", 0) * 0.8

    return base + bonus


FIDELITY_FIELDS = ("title", "core_hook", "technical_mechanism", "engineering_implication",
                   "benchmark_or_proof", "send_line", "key_points")


def _revise_for_fidelity(script: Dict[str, Any], prompt: str, raw_content: str, names_text: str,
                         script_keys: tuple, fmt: str) -> Dict[str, Any]:
    """One rewrite when the draft overstates the source or names a company it doesn't mention.

    Costs one extra AI call only when there is a problem. If the rewrite fails or is no better, the
    draft goes on and the reality judge decides; this never publishes anything by itself.
    """
    from src.grounding import fidelity_issues
    fields = {k: (" ".join(map(str, script[k])) if isinstance(script.get(k), list) else script.get(k))
              for k in FIDELITY_FIELDS if script.get(k)}
    issues = fidelity_issues(fields, raw_content, names_text)
    if not issues:
        return script
    logger.info("[Script] fidelity problems, asking for one rewrite: %s", "; ".join(issues))
    revise = (prompt + "\n\nYOUR PREVIOUS DRAFT:\n" + json.dumps(script, ensure_ascii=False)
              + "\n\nFIX ONLY THESE PROBLEMS (say exactly what CONTENT says, no stronger; keep everything else):\n"
              + "\n".join(f"- {i}" for i in issues) + "\nReturn the full corrected JSON object.")
    try:
        revised = llm_client.generate_json(
            revise,
            system="You are the Era of AI news desk. You report on AI labs in the third person. Output strictly valid JSON.",
            temperature=0.1, required_keys=script_keys, purpose=f"scriptwriter_revise:{fmt}",
        )
    except (llm_client.LLMUnavailable, llm_client.LLMError) as exc:
        logger.warning("[Script] fidelity rewrite failed (%s); keeping the draft for the judges", exc)
        return script
    rfields = {k: (" ".join(map(str, revised[k])) if isinstance(revised.get(k), list) else revised.get(k))
               for k in FIDELITY_FIELDS if revised.get(k)}
    left = fidelity_issues(rfields, raw_content, names_text)
    if len(left) >= len(issues):
        logger.info("[Script] rewrite did not reduce the problems; keeping the draft for the judges")
        return script
    if left:
        logger.info("[Script] after rewrite, still: %s", "; ".join(left))
    return revised


def _script_as_record(script: Dict[str, Any], url: str) -> Dict[str, Any]:
    body = " ".join(str(script.get(k) or "") for k in ("technical_mechanism", "engineering_implication",
                                                         "benchmark_or_proof", "send_line"))
    return {"headline": script.get("title", ""), "hook_narration": script.get("core_hook", ""),
            "body_narration": body, "call_to_action": script.get("forward_question", ""), "source_url": url}


def _prejudge_and_repair(script: Dict[str, Any], prompt: str, raw_content: str, url: str,
                         script_keys: tuple, fmt: str) -> Dict[str, Any]:
    """Run the fact-check judge on the SCRIPT before anything is rendered. If it finds unsupported
    claims, rewrite once removing exactly those, and keep the rewrite only if the judge scores it
    higher. The full quality gate still runs after rendering; nothing here lowers it.

    2026-12-08: reel 10723 was rendered, then blocked for two words ('real-time', 'VRAM') the
    source never said. Fixing the script first saves the reel and a 6-minute render.
    PREGATE_FACT_CHECK=false turns this off."""
    if os.getenv("PREGATE_FACT_CHECK", "true").strip().lower() not in ("1", "true", "yes", "on"):
        return script
    if fmt not in ("reel", "video", "general", "post", "posts", "carousel") or not llm_client.is_configured():
        return script
    from src.quality_gate import SUPER_QUALITY_THRESHOLD, judge_resource_reality
    try:
        first = judge_resource_reality(_script_as_record(script, url), raw_content, url)
    except Exception as exc:  # noqa: BLE001 - the real gate still runs later
        logger.warning("[Script] pre-render fact check skipped: %s", exc)
        return script
    if first["score"] >= SUPER_QUALITY_THRESHOLD:
        script["prejudge_score"] = first["score"]
        return script
    problems = list(first.get("details") or []) or [first.get("notes") or "unsupported claims"]
    logger.info("[Script] pre-render fact check %.1f; one rewrite to remove: %s", first["score"], "; ".join(problems))
    revise = (prompt + "\n\nYOUR PREVIOUS DRAFT:\n" + json.dumps(script, ensure_ascii=False, default=str)
              + "\n\nA FACT CHECKER FOUND THESE CLAIMS ARE NOT IN CONTENT. Remove or reword each so it says only "
              + "what CONTENT says; keep everything else, including the hook if it is supported:\n"
              + "\n".join(f"- {x}" for x in problems) + "\nReturn the full corrected JSON object.")
    try:
        revised = llm_client.generate_json(
            revise, system="You are the Era of AI news desk. You report on AI labs in the third person. "
                           "Output strictly valid JSON.",
            temperature=0.1, required_keys=script_keys, purpose=f"scriptwriter_repair:{fmt}")
        for k in ("hook_variants", "hook_pattern", "hook_score", "hook_selection", "audience_question"):
            if k in script and k not in revised:
                revised[k] = script[k]
        second = judge_resource_reality(_script_as_record(revised, url), raw_content, url)
    except (llm_client.LLMUnavailable, llm_client.LLMError) as exc:
        logger.warning("[Script] repair rewrite failed (%s); keeping the draft for the gate", exc)
        return script
    if second["score"] > first["score"]:
        logger.info("[Script] repair raised the fact score %.1f -> %.1f", first["score"], second["score"])
        revised["prejudge_score"] = second["score"]
        revised["prejudge_repaired"] = True
        return revised
    logger.info("[Script] repair did not help (%.1f -> %.1f); keeping the draft for the gate",
                first["score"], second["score"])
    script["prejudge_score"] = first["score"]
    return script


def generate_canonical_script(candidate: Dict[str, Any], raw_content: str, format_target: str = "general") -> Dict[str, Any]:
    """
    Agent Step 2: SCRIPTWRITER
    Produces format-specialized script object conforming strictly to Master Orchestrator rules:
    - Post: Deep architectural mechanics, system bottlenecks, memory/compute efficiency, blueprint for 7-slide carousel.
    - Reels: High-velocity spoken video script, 1.5s sound-off hook, fast pacing for 9:16 vertical motion video.
    - Story: Ephemeral 24H flash signal with interactive community poll.
    """
    headline = candidate.get("headline", "")
    url = candidate.get("url", "")
    fmt = format_target.lower().strip()

    if fmt in ["post", "posts", "carousel"]:
        prompt = f"""You are the Principal AI Architect and Lead Infographic Writer for AI Tech Broadcaster.
Write an authoritative ARCHITECTURAL POST BRIEF for a 7-slide technical carousel deck based on this AI update:
HEADLINE: {headline}
URL: {url}
CONTENT:
{raw_content[:4000]}

STRICT RULES:
1. Under 110 words across the 6 text fields; key_points may add up to 200 more words.
2. Tone: Senior Staff AI Architect writing for engineering teams and ML researchers.
3. Focus deeply on internal architectural mechanics, system bottlenecks solved, memory/compute efficiency, and deployment specs.
4. Title: Authoritative engineering title (e.g., "[Architecture] DeepSeek-R1 Latent Attention Mechanics" or "Technical Breakdown: Claude 3.7 Reasoning Graph").
5. Core Hook: The scaling or memory bottleneck in previous systems that this breakthrough solves.
6. Technical Mechanism: Concrete explanation of internal mechanics (e.g. KV cache, MoE routing, tensor parallelism, FP8 quantization).
7. Engineering Implication: Serving footprint, VRAM requirements, or framework deployment.
8. Benchmark: Numbers copied exactly from CONTENT. If CONTENT has no numbers, state the capability without numbers.
9. Forward Question: An architectural tradeoff question driving comments from software engineers.

Respond with ONLY a valid JSON object matching this schema:
{{
  "title": "Authoritative engineering title (5-8 words)",
  "core_hook": "Architectural problem and thesis statement (1-2 sentences)",
  "technical_mechanism": "Internal mechanism and algorithmic leap (1-2 sentences)",
  "engineering_implication": "Serving footprint, VRAM requirements, and framework integration",
  "benchmark_or_proof": "Measured numbers from CONTENT only, or concrete capability if none",
  "forward_question": "Architectural tradeoff question driving technical comments",
  "key_points": ["3-8 short points, ONE idea each (15-40 words), only facts from CONTENT, in reading order"],
  "send_line": "One plain-language sentence: what this means for the viewer (something people forward to a friend)"
}}
"""
    elif fmt in ["story", "stories"]:
        prompt = f"""You are the Community Story Editor for AI Tech Broadcaster.
Write a 3-SLIDE EPHEMERAL STORY BRIEF with an interactive poll based on this AI update:
HEADLINE: {headline}
URL: {url}
CONTENT:
{raw_content[:4000]}

STRICT RULES:
1. Under 70 words total.
2. Formatted for fast 24-hour flash news and mobile tap engagement.
3. Title: Flash headline (e.g., "⚡ 24H AI Flash: [Topic]").
4. Core Hook: Breaking signal sentence.
5. Technical Mechanism: Single sentence takeaway on the mechanism.
6. Engineering Implication: Immediate developer impact.
7. Benchmark: A metric copied exactly from CONTENT, or the key capability if no metric is published.
8. Forward Question: An interactive A/B poll question (e.g. "Will you test this today? [A] Yes [B] No").

Respond with ONLY a valid JSON object matching this schema:
{{
  "title": "Flash update headline (5-8 words)",
  "core_hook": "Urgent 24-hour flash signal statement",
  "technical_mechanism": "Single sentence takeaway on the mechanism",
  "engineering_implication": "Immediate developer impact",
  "benchmark_or_proof": "Metric from CONTENT, or key capability if none",
  "forward_question": "Interactive A/B poll question",
  "send_line": "One plain-language sentence: what this means for the viewer"
}}
"""
    else:  # reel / video / general
        prompt = f"""You are the Lead Video Broadcaster for AI Tech Broadcaster.
Write a HIGH-VELOCITY VIDEO REEL SCRIPT for a 30-second 9:16 vertical motion video based on this AI update:
HEADLINE: {headline}
URL: {url}
CONTENT:
{raw_content[:4000]}

STRICT RULES:
1. 90-120 words total across the spoken fields (a 35-55 second video). Never exceed 130 words.
2. Written for the ear: spoken-word pacing, urgent rhythm, zero throat-clearing (never say 'Today' or 'In this video').
3. Sound-off hook: The first beat MUST be visual/text readable in 1.5 seconds.
4. Title: High-energy headline that is literally true for this update (no exaggeration beyond CONTENT).
5. Core Hook: 1.5s visual hook that immediately stops the scroll.
6. Technical Mechanism: Spoken explanation of why this leap matters in plain, powerful developer terms.
7. Engineering Implication: What developers can build or automate with this today.
8. Benchmark: The most striking number that appears verbatim in CONTENT; if none exists, the most concrete capability claim.
9. Forward Question: A specific question about this update that invites comments.

Respond with ONLY a valid JSON object matching this schema:
{{
  "title": "High-impact video headline (5-8 words)",
  "core_hook": "Scroll-stopping 1.5s hook, readable without sound, stating a fact from CONTENT",
  "technical_mechanism": "Spoken-word punchy explanation of the breakthrough",
  "engineering_implication": "What this immediately changes for software developers today",
  "benchmark_or_proof": "Benchmark stat copied from CONTENT, or concrete capability if none",
  "forward_question": "Specific question about this update that invites comments",
  "send_line": "One quotable plain-language verdict: what this means for the viewer (spoken near the end)"
}}
"""
    editorial_angle = str(candidate.get("editorial_angle") or "").strip()
    if editorial_angle:
        prompt += (f"\n\nEDITORIAL ANGLE (from the editor-in-chief; emphasise this, using ONLY facts in CONTENT):\n"
                   f"{editorial_angle}\n")
    audience_question = candidate.get("audience_question") or None
    if isinstance(audience_question, dict) and str(audience_question.get("text") or "").strip():
        from src import audience_questions
        prompt += audience_questions.prompt_block(audience_question)

    learned_directives = get_active_learned_rules()
    if learned_directives:
        rules_text = "\n".join(f"- {d}" for d in learned_directives)  # already ranked & capped
        prompt += f"\n\nLEARNED AUDIENCE REACH DIRECTIVES (Avoid past drop-off mistakes):\n{rules_text}\n"
    try:
        from src import lessons
        prompt += lessons.prompt_block()
    except Exception as les_err:  # noqa: BLE001 - lessons are an add-on, never a blocker
        logger.debug("Lessons unavailable: %s", les_err)

    # Newsroom voice: the brand reports ON the labs; it never speaks AS a real person.
    from src.persona_manager import detect_persona
    persona = detect_persona(headline, candidate.get("url", ""))
    company_name = persona.get("lab", "the lab")
    from src.source_engine import publisher_for_url
    publisher = publisher_for_url(url) or ""
    if publisher:
        prompt += f"\nPUBLISHER (verified owner of this source; you may name it): {publisher}\n"
    prompt += NEWSROOM_INTEGRITY_RULES

    script_keys = ("title", "core_hook", "technical_mechanism", "engineering_implication",
                   "benchmark_or_proof", "forward_question")
    try:
        script = llm_client.generate_json(
            prompt,
            system="You are the Era of AI news desk. You report on AI labs in the third person. Output strictly valid JSON.",
            temperature=0.25,
            thinking_budget=int(os.getenv("GEMINI_THINKING_BUDGET", "2048") or 0),
            required_keys=script_keys,
            purpose=f"scriptwriter:{fmt}",
        )
        script = _revise_for_fidelity(script, prompt, raw_content, f"{headline}\n{publisher}", script_keys, fmt)
        if isinstance(audience_question, dict) and audience_question.get("text"):
            script["audience_question"] = dict(audience_question)
        from src import hook_engine
        script = hook_engine.improve_hook(script, raw_content, fmt="carousel" if fmt in ("post", "posts", "carousel") else fmt)
        return _prejudge_and_repair(script, prompt, raw_content, url, script_keys, fmt)
    except (llm_client.LLMUnavailable, llm_client.LLMError) as e:
        if not llm_client.allow_template_fallback():
            # Fail closed: no LLM-grounded script means nothing gets published.
            raise ScriptUnavailable(str(e)) from e
        logger.warning("Scriptwriter LLM unavailable (%s); ALLOW_TEMPLATE_SCRIPTS=true so using extractive template.", e)

    # Tier 3: Grounded newsroom script built only from the article's own sentences.
    clean_title = " ".join(headline.split()[:10]).rstrip(".,;:")
    sentences = [
        s.strip()
        for s in re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", raw_content or ""))
        if len(s.strip()) > 35 and not s.strip().lower().startswith("http")
    ]
    s1 = sentences[0] if len(sentences) > 0 else f"{company_name} has published an update: {clean_title}."
    s2 = sentences[1] if len(sentences) > 1 else "Full technical details are in the official announcement."
    metric_match = re.search(r"\b(\d+(?:\.\d+)?%\s*(?:accuracy|improvement|reduction|latency|gain|speedup|throughput)?)", raw_content or "", re.IGNORECASE)
    # Only quote a metric that literally appears in the source; never assert unverified SOTA claims.
    proof_text = f"The announcement reports {metric_match.group(1).strip()}." if metric_match else "No benchmark numbers were published in the announcement."

    if fmt in ["post", "posts", "carousel"]:
        hook = f"{company_name} just published: {clean_title}. Here is how it works."
        question = "Which part of this would you use first?"
    elif fmt in ["story", "stories"]:
        hook = f"New from {company_name}: {clean_title}."
        question = "Will you try this? [A] Yes [B] Not yet"
    else:
        hook = f"{company_name} just shipped {clean_title}."
        question = "Useful or overhyped? Tell us below."
    return {
        "title": clean_title,
        "core_hook": hook,
        "technical_mechanism": s1,
        "engineering_implication": s2,
        "benchmark_or_proof": proof_text,
        "forward_question": question,
    }


produce_canonical_script = generate_canonical_script


def curate_and_rank_stories(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Filter already-covered stories, score with Curator, and rank descending."""
    curated: List[Dict[str, Any]] = []
    for cand in candidates:
        url = cand.get("url", "")
        headline = cand.get("headline", "")
        if is_already_covered(url, headline):
            continue

        scoring_res = score_story_curation(headline, cand.get("summary", ""), url)
        scores = scoring_res.get("scores", {})
        total_score = scores.get("total", 0)
        logger.info(
            "Curator Score for '%s': %s/40 (Qualifies: %s)",
            headline[:50],
            total_score,
            scoring_res.get("qualifies", False),
        )

        if total_score >= 25 or scoring_res.get("qualifies", False):
            enriched = dict(cand)
            enriched["curation_scores"] = scores
            enriched["curation_justification"] = scoring_res.get("justification", "")
            curated.append(enriched)

    curated.sort(
        key=lambda c: float((c.get("curation_scores") or {}).get("total", 0)),
        reverse=True,
    )
    return curated


def _is_reach_error_page(text: str) -> bool:
    """Detect obvious 404 or error interstitial pages returned by readers."""
    snippet = (text or "")[:1500]
    if re.search(r"(?m)^#+\s*404(?:\s|$)", snippet):
        return True
    if re.search(r"\b(?:404\s+not\s+found|page\s+not\s+found|error\s+404)\b", snippet, re.IGNORECASE):
        return True
    return False


def fetch_story_content(cand: Dict[str, Any]) -> str:
    """
    Fetch primary story content for a candidate dict:
    - Respects `ENABLE_AGENT_REACH` (default "true").
    - Never invokes YouTube or browser channels.
    - If URL is `github.com`, tries `agent_reach_client.read_github_repo(url)` first.
    - Otherwise calls `tool_web_fetch(url)`; if fetched text is < 400 chars, empty,
      or errors/blocks, upgrades automatically via `agent_reach_client.read_url(url)`.
    """
    raw = (cand.get("summary") or "").strip()
    url = (cand.get("url") or "").strip()
    if not url:
        return raw

    host = (urlparse(url).hostname or "").lower()
    if host in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be") or host.endswith(".youtube.com"):
        logger.warning("Blocked YouTube URL in fetch_story_content: %s", url)
        return raw

    enable_reach = os.getenv("ENABLE_AGENT_REACH", "true").strip().lower() in ("true", "1", "yes", "on")
    try:
        reach_timeout = float(os.getenv("AGENT_REACH_TIMEOUT_SEC", "25"))
    except ValueError:
        reach_timeout = 25.0

    is_github = host in ("github.com", "www.github.com")
    if is_github and enable_reach:
        try:
            gh_item = agent_reach_client.read_github_repo(url, timeout=reach_timeout)
            gh_text = (gh_item.get("text") or "").strip() if isinstance(gh_item, dict) else ""
            if gh_text and not _is_reach_error_page(gh_text) and (len(gh_text) >= 50 or len(gh_text) > len(raw)):
                return gh_text[:12000]
        except Exception as gh_err:
            logger.warning("Agent-Reach GitHub read failed for %s: %s. Falling back.", url, gh_err)

    fetched_text = ""
    fetch_failed = False
    try:
        fetch_res = tool_web_fetch(url)
        if isinstance(fetch_res, dict):
            fetched_text = (fetch_res.get("content") or "").strip()
            status_code = fetch_res.get("status", 200)
            fetch_failed = bool(fetch_res.get("error")) or (isinstance(status_code, int) and status_code >= 400)
        else:
            fetch_failed = True
    except Exception as e:
        fetch_failed = True
        logger.warning("Web fetch failed for %s: %s. Trying fallback.", url, e)

    if enable_reach and not is_github and (fetch_failed or not fetched_text or len(fetched_text) < 400):
        try:
            reach_item = agent_reach_client.read_url(url, timeout=reach_timeout)
            reach_text = (reach_item.get("text") or "").strip() if isinstance(reach_item, dict) else ""
            if reach_text and not _is_reach_error_page(reach_text) and (len(reach_text) > len(fetched_text) or len(reach_text) >= 200):
                return reach_text[:12000]
        except Exception as reach_err:
            logger.warning("Agent-Reach web read failed for %s: %s. Using fallback.", url, reach_err)

    if not fetch_failed and len(fetched_text) >= 200:
        return fetched_text[:12000]
    if not fetch_failed and fetched_text and len(fetched_text) > len(raw):
        return fetched_text[:12000]
    return raw


def _resolve_render_style(
    directive: Dict[str, Any],
    format_type: str,
    platform: str = "instagram",
    record: bool = True,
) -> str:
    """Return existing `directive['style']` or pick one via `style_rotator`."""
    existing = (directive.get("style") or "").strip().lower()
    if existing:
        directive["style"] = existing
        return existing
    try:
        from src.style_rotator import pick_style
        chosen = pick_style(
            platform=platform,
            format_type=format_type,
            db_path=Path(DATABASE_PATH),
            record=record,
        )
    except Exception as exc:
        logger.debug("Style rotator fallback to keynote: %s", exc)
        chosen = "keynote"
    directive["style"] = chosen
    return chosen


def _render_deck_with_style(
    render_fn,
    directive: Dict[str, Any],
    output_prefix: str,
    style: str,
) -> List[str]:
    """Invoke deck renderer passing `style` when supported (keeps 2-arg mocks compatible)."""
    directive["style"] = style
    try:
        sig = inspect.signature(render_fn)
        accepts_style = any(
            name == "style" or param.kind == inspect.Parameter.VAR_KEYWORD
            for name, param in sig.parameters.items()
        )
    except (TypeError, ValueError):
        accepts_style = False

    if accepts_style:
        return render_fn(directive, output_prefix, style=style)
    return render_fn(directive, output_prefix)


def _plan_deck(canonical: Dict[str, Any], candidate: Dict[str, Any]) -> Dict[str, Any]:
    """Deck type, grounded key points, send line, layout family and CTA variant for a story."""
    import hashlib
    from src.grounding import ungrounded_numbers

    grounded = [str(candidate.get("summary") or ""), str(candidate.get("headline") or ""),
                *(str(canonical.get(k) or "") for k in ("title", "core_hook", "technical_mechanism",
                                                          "engineering_implication", "benchmark_or_proof"))]

    def ok(text: str) -> bool:
        return bool(text and text.strip()) and not ungrounded_numbers(text, grounded)

    raw_points = canonical.get("key_points") or []
    if isinstance(raw_points, str):
        raw_points = [raw_points]
    points = [str(x).strip() for x in raw_points if isinstance(x, (str, int, float)) and ok(str(x))]
    if not points:  # fall back to the grounded script fields
        points = [x for x in (canonical.get("technical_mechanism"), canonical.get("engineering_implication"),
                              canonical.get("benchmark_or_proof")) if x and ok(str(x))]
    points = [p for i, p in enumerate(points) if p.lower() not in (q.lower() for q in points[:i])][:8]

    send_line = str(canonical.get("send_line") or "").strip()
    if not ok(send_line):
        send_line = str(canonical.get("engineering_implication") or "").strip()

    age = candidate.get("age_hours")
    sig = str(candidate.get("signal_type") or "")
    if sig in ("model_release", "product_launch") and (age is None or float(age) <= 6):
        deck_type = "breaking"
    elif candidate.get("is_roundup") or len(points) >= 8:
        deck_type = "roundup"
    else:
        deck_type = "explainer"

    seed = int(hashlib.sha1(str(canonical.get("title") or candidate.get("url") or "").encode()).hexdigest(), 16)
    families = ["cards", "editorial", "data"]
    layout = families[seed % 3]
    cta = "send" if seed % 2 == 0 else "save"
    try:  # let the bandit learn which layouts / CTAs grow the account (falls back to the hash)
        from src import experiments
        layout = experiments.choose_arm("layout_family", families, default=layout) or layout
        cta = experiments.choose_arm("cta_variant", ["send", "save"], default=cta) or cta
    except Exception:
        pass
    return {"deck_type": deck_type, "key_points": points, "send_line": send_line,
            "layout_family": layout, "cta_variant": cta}


def route_format_briefs(
    canonical: Dict[str, Any],
    candidate: Dict[str, Any],
    format_target: str = "all",
    style: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Agent Step 3: FORMAT ROUTER
    Produces format-tailored production briefs with distinct captions, angles, and hashtags:
    - Post: 7-poster carousel deck with technical blueprint captions and engineering specs
    - Reels: 9:16 vertical motion video with spoken voiceover pacing and viral tags
    - Story: 3-slide 9:16 ephemeral sequence with community poll tags
    """
    title = canonical.get("title") or candidate.get("headline", "AI Architecture Leap")
    hook = canonical.get("core_hook", "")
    mechanism = canonical.get("technical_mechanism", "")
    implication = canonical.get("engineering_implication", "")
    proof = canonical.get("benchmark_or_proof", "")
    question = canonical.get("forward_question", "")
    url = candidate.get("url", "")
    explicit_style = (style or canonical.get("style") or candidate.get("style") or "").strip().lower() or None

    body_combined = f"{mechanism} {implication} {proof}"
    
    post_brief = {
        "format": "post",
        "title": title,
        "source_url": url,
        "hook_narration": hook,
        "body_narration": body_combined,
        "technical_mechanism": mechanism,
        "engineering_implication": implication,
        "proof_text": proof,
        "call_to_action": question,
        "platform_captions": {
            "short_form": (
                f"📰 **POST // ARCHITECTURE BRIEFING**\n\n"
                f"**{title}**\n\n"
                f"💡 {hook}\n\n"
                f"[•] **Architecture Leap:**\n{mechanism}\n\n"
                f"[+] **Systems & Engineering:**\n{implication}\n\n"
                f"[*] **By the numbers (from the source):**\n{proof}\n\n"
                f"💬 **Engineering Debate:**\n{question}\n\n"
                f"🔗 Source: {url}\n"
                f"Join @Eraof_Ai on Telegram for daily deep AI engineering breakdowns.\n\n"
                f"#AIArchitecture #DeepLearning #SystemDesign #SoftwareEngineering #MachineLearning #EraOfAI"
            ),
            "microblog": f"{title}: {hook} Source: {url}"
        }
    }
    
    reels_brief = {
        "format": "reel",
        "title": title,
        "source_url": url,
        "hook_narration": hook,
        "body_narration": f"{mechanism} {implication}",
        "on_screen_points": [mechanism, implication],
        "proof_text": proof,
        "call_to_action": question,
        "platform_captions": {
            "short_form": (
                f"🎬 **REELS // BREAKING AI INTEL**\n\n"
                f"**{title}**\n\n"
                f"⚡ {hook}\n\n"
                f"🔥 {mechanism}\n"
                f"📊 {proof}\n\n"
                f"🔗 Source: {url}\n"
                f"AI-generated video. Facts from the official announcement.\n\n"
                f"💬 {question}\n\n"
                f"Follow @Eraof_Ai for 30-second AI developer breakthroughs daily!\n\n"
                f"#AI #Reels #TechReels #Coding #AItools #Developers #EraOfAI #Shorts"
            ),
            "microblog": f"Watch 30s breakdown: {title}. Source: {url}"
        }
    }
    
    story_brief = {
        "format": "story",
        "title": title,
        "source_url": url,
        "hook_narration": hook,
        "body_narration": f"{mechanism} {implication}",
        "technical_mechanism": mechanism,
        "engineering_implication": implication,
        "proof_text": proof,
        "call_to_action": question,
        "platform_captions": {
            "short_form": (
                f"⚡ **24H AI STORY // FLASH SIGNAL**\n\n"
                f"**{title}**\n\n"
                f"{hook}\n\n"
                f"📊 {mechanism}\n\n"
                f"Tap sticker to vote in the community poll or reply with your take!\n"
                f"@Eraof_Ai\n\n"
                f"#AIStory #TechNews #CommunityPoll #EraOfAI"
            ),
            "microblog": f"24H Story: {title}. Tap to vote."
        }
    }

    if explicit_style:
        post_brief["style"] = explicit_style
        reels_brief["style"] = explicit_style
        story_brief["style"] = explicit_style

    for _b in (post_brief, reels_brief, story_brief):
        _b["source_category"] = candidate.get("category") or candidate.get("source_category")

    # Researched format spec (reports/AI news social format playbook.md): variable decks,
    # a forwardable "send line", rotating layout families and single-CTA endings.
    deck = _plan_deck(canonical, candidate)
    for _b in (post_brief, reels_brief, story_brief):
        _b["send_line"] = deck["send_line"]
    post_brief.update({k: deck[k] for k in ("deck_type", "key_points", "layout_family", "cta_variant")})
    reels_brief["on_screen_points"] = (deck["key_points"][:2] or reels_brief.get("on_screen_points"))
    if deck["send_line"] and deck["send_line"].strip().lower() not in reels_brief["body_narration"].lower():
        reels_brief["body_narration"] = f"{reels_brief['body_narration']} {deck['send_line']}".strip()

    # Per-platform captions (replaces the shared markdown template), only for formats being produced.
    from src.caption_writer import post_pillar, write_captions
    lab = detect_persona(title, url).get("lab", "AI")
    fields = {"title": title, "hook": hook, "mechanism": mechanism, "implication": implication,
              "proof": proof, "question": question, "send_line": deck["send_line"]}
    fields["pillar"] = post_pillar(fields)  # Launches / How it works / Tools (config/editorial.json)
    for _b in (post_brief, reels_brief, story_brief):
        _b["pillar"] = fields["pillar"]
    wanted = (format_target or "all").lower()
    for fmt_key, brief in (("post", post_brief), ("reel", reels_brief), ("story", story_brief)):
        if wanted in ("all", "", fmt_key) or (wanted in ("posts", "carousel") and fmt_key == "post") \
                or (wanted in ("stories",) and fmt_key == "story") or (wanted == "video" and fmt_key == "reel"):
            try:
                brief["platform_captions"] = write_captions(fields, url=url, lab=lab, fmt=fmt_key)
            except Exception as cap_err:  # never block a render on caption polish
                logger.warning("Caption writer failed for %s (%s); keeping template captions.", fmt_key, cap_err)
            brief["hook_variants"] = canonical.get("hook_variants", [])
            brief["hook_pattern"] = canonical.get("hook_pattern")

    return {
        "post": post_brief,
        "reel": reels_brief,
        "story": story_brief
    }


def generate_director_directive(qualified: Dict[str, Any], target_format: Optional[str] = None) -> Dict[str, Any]:
    """Produce Director Output matching target format brief."""
    candidate = qualified["candidate"]
    raw_content = qualified.get("raw_content", "")
    tf = (target_format or "reel").lower().strip()
    fmt_target = "post" if tf in ["post", "posts", "text_image", "carousel"] else ("story" if tf in ["story", "stories"] else "reel")
    canonical = generate_canonical_script(candidate, raw_content, format_target=fmt_target)
    briefs = route_format_briefs(canonical, candidate, format_target=fmt_target)
    res = briefs[fmt_target]
    _resolve_render_style(res, fmt_target, record=False)
    res["visual_prompt"] = "9:16 vertical modern high-contrast luminous tech canvas"
    return res


# ---------------------------------------------------------------------------
# Step 5: Media Asset Rendering & Cloudflare R2 Staging
# ---------------------------------------------------------------------------

def stage_rendered_asset(directive: Dict[str, Any]) -> str:
    """
    Render output media (real 9:16 vertical MP4 video with neural voiceover,
    7-page poster carousel deck, or 3-slide ephemeral story deck).
    """
    fmt = directive.get("format", "post")
    timestamp = int(time.time())
    norm_fmt = "reel" if fmt in ["video", "reel"] else ("story" if fmt == "story" else "post")
    style = _resolve_render_style(directive, norm_fmt)

    if fmt in ["video", "reel"]:
        try:
            import asyncio
            from src.video_synthesizer import synthesize_broadcast_video
            filename = f"output_clip_{timestamp}.mp4"
            logger.info("Synthesizing real 9:16 vertical motion video for Reel: %s (Style: %s)", filename, style)
            rendered_path = asyncio.run(synthesize_broadcast_video(directive, f"output_clip_{timestamp}"))
            file_path = Path(rendered_path)
        except Exception as e:
            logger.exception("Video synthesis error, falling back to carousel: %s", e)
            slides = _render_deck_with_style(generate_carousel_deck, directive, f"output_reel_{timestamp}", style)
            file_path = Path(slides[0])
            filename = file_path.name
    elif fmt == "story":
        logger.info("Generating 3-Slide Ephemeral Story Deck for Story: %s (Style: %s)", directive.get("title"), style)
        slides = _render_deck_with_style(generate_story_slides, directive, f"output_story_{timestamp}", style)
        file_path = Path(slides[0])
        filename = file_path.name
    else:
        logger.info("Generating 7-Page Poster Carousel Deck for Post: %s (Style: %s)", directive.get("title"), style)
        slides = _render_deck_with_style(generate_carousel_deck, directive, f"output_carousel_{timestamp}", style)
        file_path = Path(slides[0])
        filename = file_path.name

    # Upload to Cloudflare R2 / Public CDN
    upload_res = tool_upload_media_to_r2(str(file_path), f"renders/{filename}")
    return upload_res["media_url"]


def _with_llm_models(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Note which model answered each AI step so far (the model pool can roll over mid-day)."""
    used = llm_client.models_used()
    if used and isinstance(payload, dict) and "llm_models" not in payload:
        payload = {**payload, "llm_models": used}
    return payload


def _record_post_in_db_raw(
    source_url: str,
    headline: str,
    format_type: str,
    media_url: str,
    hook: str,
    body: str,
    cta: str,
    captions: Dict[str, Any],
    payload: Dict[str, Any]
) -> Optional[int]:
    """Helper to insert or update rendered broadcast candidate into SQLite DB without UNIQUE constraint crashes."""
    try:
        content_hash = hashlib.sha256(f"{source_url}:{format_type}:{headline}".encode()).hexdigest()
        params = {
            "source_url": source_url,
            "headline": headline,
            "format_type": format_type,
            "media_url": media_url,
            "content_hash": content_hash,
            "hook": hook,
            "body": body,
            "cta": cta,
            "visual": f"Autonomous {format_type} broadcast asset",
            "captions": json.dumps(captions),
            "payload": json.dumps(_with_llm_models(payload))
        }
        with sqlite3.connect(DATABASE_PATH) as conn:
            conn.row_factory = sqlite3.Row
            existing = conn.execute("SELECT id FROM posts WHERE source_url = ?", (source_url,)).fetchone()
            if existing:
                post_id = existing["id"]
                conn.execute(
                    """UPDATE posts SET
                        headline = :headline,
                        format_type = :format_type,
                        media_url = :media_url,
                        approval_status = 'auto',
                        publish_status = 'rendered',
                        content_hash = :content_hash,
                        hook_narration = :hook,
                        body_narration = :body,
                        call_to_action = :cta,
                        visual_prompt = :visual,
                        captions_json = :captions,
                        post_payload = :payload,
                        last_error = NULL
                    WHERE id = :id""",
                    {**params, "id": post_id}
                )
                conn.commit()
                return post_id

        write_res = tool_sqlite_write_query(
            """INSERT INTO posts (
                source_url, headline, format_type, media_url, approval_status,
                publish_status, content_hash, hook_narration, body_narration,
                call_to_action, visual_prompt, captions_json, post_payload
            ) VALUES (
                :source_url, :headline, :format_type, :media_url, 'auto',
                'rendered', :content_hash, :hook, :body,
                :cta, :visual, :captions, :payload
            )""",
            params
        )
        return write_res.get("last_row_id")
    except Exception as db_err:
        logger.warning("Database insert/upsert failed for %s (%s): %s", headline, format_type, db_err)
        return None


def _record_post_in_db(source_url: str, headline: str, format_type: str, media_url: str, hook: str,
                       body: str, cta: str, captions: Dict[str, Any], payload: Dict[str, Any]) -> Optional[int]:
    """Record the post, then register its experiment variants (hook pattern, style, format, hour)."""
    post_id = _record_post_in_db_raw(source_url, headline, format_type, media_url, hook, body, cta, captions, payload)
    if post_id and "error" not in (payload or {}):
        try:
            from src import experiments
            brief = dict((payload or {}).get("brief") or {})
            brief.setdefault("format", format_type)
            experiments.record_post_variants(int(post_id), brief)
        except Exception as exp_err:  # learning layer must never break publishing
            logger.debug("Experiment assignment skipped for post %s: %s", post_id, exp_err)
    return post_id


def update_publish_outcome(post_id: int, dispatch_result: Dict[str, Any]) -> None:
    """Update SQLite record with the aggregated dispatch outcome."""
    overall = dispatch_result.get("overall", "failed")
    results = dispatch_result.get("results", [])
    errors = [
        r.get("error_message") or r.get("error_code")
        for r in results
        if r.get("status") == "failed" and (r.get("error_message") or r.get("error_code"))
    ]
    last_error = "; ".join(str(e) for e in errors) if errors else None

    with sqlite3.connect(DATABASE_PATH) as conn:
        if overall in ("published", "partial"):
            conn.execute(
                """UPDATE posts SET
                    publish_status = ?,
                    approval_status = 'published',
                    publish_results_json = ?,
                    publish_attempts = coalesce(publish_attempts, 0) + 1,
                    last_error = ?,
                    published_at = CURRENT_TIMESTAMP
                WHERE id = ?""",
                (overall, json.dumps(results), last_error, post_id)
            )
        else:
            conn.execute(
                """UPDATE posts SET
                    publish_status = ?,
                    publish_results_json = ?,
                    publish_attempts = coalesce(publish_attempts, 0) + 1,
                    last_error = ?
                WHERE id = ?""",
                (overall, json.dumps(results), last_error, post_id)
            )
        conn.commit()
    logger.info("Updated post #%s outcome: publish_status=%s (attempts incremented)", post_id, overall)


# ---------------------------------------------------------------------------
# Step 6: Full Broadcast Lifecycle Execution
# ---------------------------------------------------------------------------

CYCLE_LOCK_PATH = root_dir / "storage" / ".cycle.lock"
HARD_GATE_CHECKS = frozenset({"attribution", "banned_content", "duplicate_guard", "media_validation",
                              "numeric_grounding", "reality_judge", "source_tier"})


def _evaluate_and_dispatch_asset(
    post_id: int,
    source_url: str,
    headline: str,
    format_type: str,
    hook: str,
    body: str,
    cta: str,
    captions: Dict[str, Any],
    media_refs: List[MediaRef],
    source_text: str,
    target_chats: List[Any],
    deck_type: str = "",
) -> DispatchResult:
    """Pre-publish quality gate check followed by omnichannel autonomous dispatch."""
    post_record = {
        "deck_type": deck_type,
        "id": post_id,
        "source_url": source_url,
        "headline": headline,
        "format_type": format_type,
        "hook_narration": hook,
        "body_narration": body,
        "call_to_action": cta,
        "captions_json": json.dumps(captions)
    }

    # 1. Automated Pre-publish Quality Gate Evaluation
    gate_mode = os.getenv("QUALITY_GATE_MODE", "auto").strip().lower()
    gate_res = evaluate_quality_gate(post_record, source_text=source_text, media=media_refs)
    from src import lessons, trace_store
    trace_store.record_gate(post_id, format_type, gate_res.get("checks") or [])
    try:
        lessons.record_use(post_id, lessons.take_pending())
        lessons.score_post(post_id, gate_res.get("checks") or [])
    except Exception as les_err:  # noqa: BLE001
        logger.debug("Lesson scoring skipped: %s", les_err)
    if gate_res["decision"] == "block":
        reason = gate_res.get("reason") or "Quality gate check failed"
        # Hard invariants: never publish scams, duplicates, broken media, unofficial sources,
        # numbers missing from the source, or anything the fact-check judge could not clear.
        is_hard_violation = any(
            c.get("name") in HARD_GATE_CHECKS and not c.get("passed")
            for c in gate_res.get("checks", [])
        )
        if gate_mode == "strict" or is_hard_violation:
            logger.warning("[Quality Gate] BLOCKED post #%s: %s", post_id, reason)
            try:
                lessons.learn_from_block(post_id, gate_res.get("checks") or [], post_record.get("headline", ""))
            except Exception as les_err:  # noqa: BLE001
                logger.debug("No lesson learned: %s", les_err)
            with sqlite3.connect(DATABASE_PATH) as conn:
                conn.execute(
                    "UPDATE posts SET publish_status = 'blocked', last_error = ? WHERE id = ?",
                    (reason, post_id)
                )
                conn.commit()

            # Passive Telegram alert if TELEGRAM_MIRROR is on (admin alert only, never public channel)
            telegram_mirror = os.getenv("TELEGRAM_MIRROR", "false").lower() in ("true", "1", "yes")
            from src.telegram_reply_gate import private_admin_chat_id
            admin_chat = private_admin_chat_id()
            bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
            if telegram_mirror and admin_chat and bot_token:
                try:
                    alert_text = f"🛑 *QUALITY GATE BLOCKED BROADCAST*\nPost #{post_id} ({headline})\nReason: `{reason}`"
                    httpx.post(
                        f"https://api.telegram.org/bot{bot_token}/sendMessage",
                        json={"chat_id": admin_chat, "text": alert_text, "parse_mode": "Markdown"},
                        timeout=10.0
                    )
                except Exception as tg_err:
                    logger.warning("Failed to send quality gate Telegram alert: %s", tg_err)

            return {
                "post_id": post_id,
                "overall": "blocked",
                "reason": reason,
                "results": [],
                "timestamp": int(time.time()),
                "scorecard": gate_res.get("scorecard")
            }
        else:
            logger.info("[Quality Gate] Soft warning on post #%s: %s. Proceeding to omnichannel broadcast under mode '%s'...", post_id, reason, gate_mode)

    # 2. Gate Passed: Autonomous Omnichannel Broadcast
    scorecard = gate_res.get("scorecard")
    comp_score = scorecard.get("composite_score", 9.0) if scorecard else 9.0
    logger.info("[Quality Gate] PASSED post #%s (Composite Score: %s/10). Dispatching to enabled platforms...", post_id, comp_score)
    dispatch_res = dispatch_autonomous_broadcast(post_id, post_record, media=media_refs)

    # 3. Direct Telegram Channel Delivery (Live Broadcast)
    # Single Telegram path: when the dispatcher's TELEGRAM_MIRROR already posted, don't post again.
    tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chan = os.getenv("TELEGRAM_CHANNEL_ID", "").strip()
    mirror_already_sent = os.getenv("TELEGRAM_MIRROR", "false").lower() in ("true", "1", "yes")
    # The public channel is a platform like any other: only post there when it is enabled.
    telegram_enabled = "telegram" in [p.strip().lower() for p in os.getenv("ENABLED_PLATFORMS", "").split(",")]
    if tg_token and tg_chan and telegram_enabled and not mirror_already_sent:
        try:
            caption_text = captions.get("telegram") or captions.get("short_form", f"{headline}\n\n#AI #EraOfAI")
            local_files = [m.get("local_path") for m in media_refs if m.get("local_path")]
            if format_type == "post" and local_files:
                tg_res = send_telegram_post_carousel(tg_chan, local_files, caption_text, bot_token=tg_token)
            elif format_type == "reel" and local_files and Path(local_files[0]).exists():
                tg_res = send_telegram_reel(tg_chan, local_files[0], caption_text, bot_token=tg_token)
            elif format_type == "story" and local_files:
                tg_res = send_telegram_story_deck(tg_chan, local_files, caption_text, bot_token=tg_token)
            else:
                tg_res = {"status": "skipped"}

            logger.info("[Telegram Channel] Broadcast to %s result: %s", tg_chan, tg_res.get("status"))
            if tg_res.get("status") == "success":
                tg_msg_id = tg_res.get("result", {}).get("message_id")
                dispatch_res["results"].append({
                    "platform": "telegram",
                    "status": "published",
                    "mode": "live",
                    "remote_id": str(tg_msg_id or "tg_live"),
                    "permalink": f"https://t.me/{tg_chan.lstrip('@')}" if tg_chan.startswith('@') else None,
                    "attempts": 1,
                    "latency_ms": 150
                })
                # Re-aggregate so e.g. TikTok draft + Telegram published reads "partial", not "draft".
                try:
                    from src.publisher_autonomous import compute_overall_status
                    dispatch_res["overall"] = compute_overall_status(dispatch_res["results"])
                except Exception as agg_err:
                    logger.debug("Overall status re-aggregation skipped: %s", agg_err)
                try:
                    with sqlite3.connect(DATABASE_PATH) as conn:
                        conn.execute(
                            "UPDATE posts SET telegram_message_id = ?, publish_results_json = ?, publish_status = ? WHERE id = ?",
                            (str(tg_msg_id) if tg_msg_id else None, json.dumps(dispatch_res["results"]),
                             dispatch_res.get("overall"), post_id)
                        )
                        conn.commit()
                except Exception as db_err:
                    logger.warning("[Telegram] Failed to update post DB with Telegram outcome: %s", db_err)
        except Exception as tg_err:
            logger.warning("[Telegram Channel] Direct delivery failed: %s", tg_err)

    return dispatch_res


# A full post needs roughly this many AI calls (curator, script, revise, hooks, captions, judges).
CALLS_PER_POST = 10


def _ai_budget_problem() -> Optional[str]:
    """Why a new post should not start: today's call budget or the judge pool can't finish it."""
    if not llm_client.is_configured() or llm_client.allow_template_fallback():
        return None
    limit = llm_client.daily_call_limit()
    if limit and llm_client.calls_today() + CALLS_PER_POST > limit:
        return f"only {max(0, limit - llm_client.calls_today())} AI calls left today; a post needs about {CALLS_PER_POST}"
    if llm_client.quota_blocked_until() or llm_client.quota_blocked_until(purpose="reality_judge"):
        return "the writer or judge model pool is out of daily quota"
    return None


def execute_broadcast_cycle(
    target_format: Optional[str] = None,
    candidates_override: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Run 5-stage autonomous broadcast cycle conforming strictly to prompt architecture:
    [MCP/Harvest] -> [1. CURATOR] -> [2. SCRIPTWRITER] -> [3. FORMAT ROUTER] -> [4. QUALITY GATE] -> [5. AUTONOMOUS DISPATCH]

    Differentiates Post vs Reels vs Story:
    - If target_format == 'post': Curates top architectural candidate, generates 7-page carousel deck, streams Post only.
    - If target_format == 'reel': Curates top high-velocity candidate, synthesizes 9:16 vertical video, streams Reel only.
    - If target_format == 'story': Curates top poll/debate candidate, generates 3-slide story deck, streams Story only.
    - If target_format in (None, 'all'): Selects DISTINCT candidates for Reel, Post, and Story.
    """
    # Per-cycle file lock to prevent overlapping runs
    CYCLE_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        lock_file = open(CYCLE_LOCK_PATH, "a+")
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, OSError):
        logger.warning("Broadcast cycle locked by another active process (storage/.cycle.lock).")
        print("cycle locked")
        return {"status": "locked", "message": "Broadcast cycle already running (cycle locked)."}

    try:
        if not llm_client.is_configured() and not llm_client.allow_template_fallback():
            logger.error("Broadcast cycle skipped: no LLM configured (set GEMINI_API_KEY). Failing closed; nothing published.")
            return {"status": "llm_unavailable", "message": "No LLM configured; refusing to publish template content."}
        # Skip when either pool is spent: without the judges every post would be written, rendered and then blocked.
        budget_problem = _ai_budget_problem()
        if budget_problem:
            logger.error("Broadcast cycle skipped: %s. Nothing published.", budget_problem)
            return {"status": "llm_quota_exhausted", "message": f"Skipped: {budget_problem}; retrying after it resets."}
        llm_client.reset_models_used()
        logger.info("=== STARTING 5-STAGE AUTONOMOUS BROADCAST CYCLE (target_format=%s) ===", target_format)
        # The breaking-news fast lane hands over specific, already-ranked official signals.
        candidates = list(candidates_override) if candidates_override else harvest_candidate_stories()

        if not candidates:
            logger.info("No candidates harvested in this cycle. Skipping broadcast.")
            return None

        # Stage 1: Curator Scoring & Deduplication Check
        # AI-call budget: stories the editor or fast lane already chose need no scoring, and
        # otherwise only the best-ranked few are scored (it used to score every candidate).
        curated_candidates = []
        scored = 0
        curator_limit = int(os.getenv("CURATOR_LLM_LIMIT", "3"))
        for cand in candidates:
            if not candidates_override and scored >= curator_limit:
                break
            if is_already_covered(cand["url"], cand["headline"]):
                continue
            scored += 1
            if candidates_override:
                scoring_res = {"scores": {"total": 30}, "qualifies": True,
                               "justification": "selected by the editor plan / breaking-news lane"}
            else:
                scoring_res = score_story_curation(cand["headline"], cand.get("summary", ""), cand["url"])
            scores = scoring_res.get("scores", {})
            total_score = scores.get("total", 0)
            logger.info("Curator Score for '%s': %s/40 (Qualifies: %s)", cand["headline"][:50], total_score, scoring_res.get("qualifies", False))

            # Fast-lane signals are official lab launches already vetted by the source engine.
            if candidates_override or total_score >= 25 or scoring_res.get("qualifies", False):
                cand["curation_scores"] = scores
                cand["curation_justification"] = scoring_res.get("justification", "")
                curated_candidates.append(cand)

        if not curated_candidates:
            logger.info("Deterministic Deduplication: All harvested items have already been covered in history or scored below quality threshold. Skipping broadcast to strictly enforce 1-time-only publishing.")
            return None

        target_chats = []
        if TELEGRAM_CHANNEL_ID:
            target_chats.append(TELEGRAM_CHANNEL_ID)
        if TELEGRAM_CHAT_ID and TELEGRAM_CHAT_ID not in target_chats:
            target_chats.append(TELEGRAM_CHAT_ID)

        tf = (target_format or "").lower().strip()
        timestamp = int(time.time())
        telegram_mirror = os.getenv("TELEGRAM_MIRROR", "false").lower() in ("true", "1", "yes")

        # -------------------------------------------------------------------------
        # BRANCH 1: Target format is explicitly "post"
        # -------------------------------------------------------------------------
        if tf in ["post", "posts", "carousel"]:
            selected = max(curated_candidates, key=lambda c: compute_format_affinity_score(c, "post"))
            if is_already_covered(selected["url"], selected["headline"]):
                logger.warning("Safety Intercept: Story already covered: %s", selected["headline"])
                return None

            logger.info("Selected Top Story for POST (Score %s): %s", compute_format_affinity_score(selected, "post"), selected["headline"])
            content = fetch_story_content(selected)
            post_script = generate_canonical_script(selected, content, format_target="post")
            briefs = route_format_briefs(post_script, selected, format_target="post")
            post_brief = briefs["post"]
            post_style = _resolve_render_style(post_brief, "post")
            if llm_client.quota_blocked_until(purpose="reality_judge"):
                # The judges can't clear it today: don't spend a render on a post that would be blocked.
                logger.error("post not rendered: the judge model pool ran out of quota mid-cycle.")
                return {"status": "llm_quota_exhausted", "message": "Judge pool out of quota before render; nothing rendered."}

            logger.info("Generating 7-Page Poster Carousel Deck for **POST** (Style Theme: %s)...", post_style.upper())
            post_slides = _render_deck_with_style(generate_carousel_deck, post_brief, f"post_deck_{timestamp}", post_style)

            # Media staging
            media_refs = [stage_media_asset(slide, f"renders/{Path(slide).name}") for slide in post_slides]
            primary_url = media_refs[0].get("public_url") or f"/media/{Path(post_slides[0]).name}"

            post_id = _record_post_in_db(
                source_url=selected["url"],
                headline=post_script["title"],
                format_type="post",
                media_url=primary_url,
                hook=post_script["core_hook"],
                body=f"{post_script['technical_mechanism']} {post_script['engineering_implication']}",
                cta=post_script["forward_question"],
                captions=post_brief["platform_captions"],
                payload={
                    "curation": selected.get("curation_scores", {}),
                    "script": post_script,
                    "brief": post_brief,
                    "media_slides": post_slides,
                    "alt_texts": post_brief.get("alt_texts", []),
                    "pillar": post_brief.get("pillar"),
                }
            )

            dispatch_res = _evaluate_and_dispatch_asset(
                post_id=post_id,
                source_url=selected["url"],
                headline=post_script["title"],
                format_type="post",
                hook=post_script["core_hook"],
                body=f"{post_script['technical_mechanism']} {post_script['engineering_implication']}",
                cta=post_script["forward_question"],
                captions=post_brief["platform_captions"],
                media_refs=media_refs,
                source_text=content,
                target_chats=target_chats
            )

            return {
                "status": "success",
                "format": "post",
                "post_id": post_id,
                "selected_story": selected["headline"],
                "media": post_slides,
                "dispatch_result": dispatch_res
            }

        # -------------------------------------------------------------------------
        # BRANCH 2: Target format is explicitly "reel"
        # -------------------------------------------------------------------------
        elif tf in ["reel", "reels", "video"]:
            selected = max(curated_candidates, key=lambda c: compute_format_affinity_score(c, "reel"))
            if is_already_covered(selected["url"], selected["headline"]):
                logger.warning("Safety Intercept: Story already covered: %s", selected["headline"])
                return None

            logger.info("Selected Top Story for REEL (Score %s): %s", compute_format_affinity_score(selected, "reel"), selected["headline"])
            content = fetch_story_content(selected)
            reel_script = generate_canonical_script(selected, content, format_target="reel")
            briefs = route_format_briefs(reel_script, selected, format_target="reel")
            reel_brief = briefs["reel"]
            reel_style = _resolve_render_style(reel_brief, "reel")
            if llm_client.quota_blocked_until(purpose="reality_judge"):
                # The judges can't clear it today: don't spend a render on a post that would be blocked.
                logger.error("reel not rendered: the judge model pool ran out of quota mid-cycle.")
                return {"status": "llm_quota_exhausted", "message": "Judge pool out of quota before render; nothing rendered."}

            logger.info("Synthesizing 9:16 Vertical Motion Video for **REELS** (Style Theme: %s)...", reel_style.upper())
            reel_video_path = ""
            # VIDEO_ENGINE=v1 (default) | v2 (Remotion) | ab. v2 falls back to v1 on any failure;
            # the engine actually used is recorded as experiment dimension `video_engine`.
            from src.video_engine_v2 import choose_video_engine, synthesize_reel_v2
            video_engine = choose_video_engine()
            if video_engine == "v2":
                try:
                    reel_video_path = asyncio.run(synthesize_reel_v2(reel_brief, f"reel_clip_{timestamp}_v2")) or ""
                except Exception as vid_err:
                    logger.warning("Reel v2 synthesis exception: %s", vid_err)
                if not reel_video_path:
                    logger.warning("Reel v2 renderer unavailable or failed; falling back to v1.")
                    video_engine = "v1"
            if not reel_video_path:
                try:
                    reel_video_path = asyncio.run(synthesize_broadcast_video(reel_brief, f"reel_clip_{timestamp}"))
                except Exception as vid_err:
                    logger.warning("Reel synthesis exception: %s", vid_err)
            reel_brief["video_engine"] = video_engine

            if not reel_video_path or not Path(reel_video_path).exists():
                logger.warning("Reel synthesis produced no file. Recording failed render.")
                post_id = _record_post_in_db(
                    source_url=selected["url"],
                    headline=reel_script["title"],
                    format_type="reel",
                    media_url="",
                    hook=reel_script["core_hook"],
                    body=f"{reel_script['technical_mechanism']} {reel_script['engineering_implication']}",
                    cta=reel_script["forward_question"],
                    captions=reel_brief["platform_captions"],
                    payload={"script": reel_script, "brief": reel_brief, "error": "RENDER_FAILED"}
                )
                with sqlite3.connect(DATABASE_PATH) as conn:
                    conn.execute("UPDATE posts SET publish_status = 'failed', last_error = 'RENDER_FAILED' WHERE id = ?", (post_id,))
                    conn.commit()
                return {
                    "status": "failed",
                    "format": "reel",
                    "post_id": post_id,
                    "error": "RENDER_FAILED",
                    "dispatch_result": {"post_id": post_id, "overall": "failed", "results": [], "timestamp": timestamp}
                }

            media_ref = stage_media_asset(reel_video_path, f"renders/{Path(reel_video_path).name}")
            media_refs = [media_ref]
            media_url = media_ref.get("public_url") or f"/media/{Path(reel_video_path).name}"

            post_id = _record_post_in_db(
                source_url=selected["url"],
                headline=reel_script["title"],
                format_type="reel",
                media_url=media_url,
                hook=reel_script["core_hook"],
                body=f"{reel_script['technical_mechanism']} {reel_script['engineering_implication']}",
                cta=reel_script["forward_question"],
                captions=reel_brief["platform_captions"],
                payload={
                    "curation": selected.get("curation_scores", {}),
                    "script": reel_script,
                    "brief": reel_brief,
                    "video_path": reel_video_path
                }
            )

            dispatch_res = _evaluate_and_dispatch_asset(
                post_id=post_id,
                source_url=selected["url"],
                headline=reel_script["title"],
                format_type="reel",
                hook=reel_script["core_hook"],
                body=f"{reel_script['technical_mechanism']} {reel_script['engineering_implication']}",
                cta=reel_script["forward_question"],
                captions=reel_brief["platform_captions"],
                media_refs=media_refs,
                source_text=content,
                target_chats=target_chats
            )

            return {
                "status": "success",
                "format": "reel",
                "post_id": post_id,
                "selected_story": selected["headline"],
                "media": reel_video_path,
                "dispatch_result": dispatch_res
            }

        # -------------------------------------------------------------------------
        # BRANCH 3: Target format is explicitly "story"
        # -------------------------------------------------------------------------
        elif tf in ["story", "stories"]:
            selected = max(curated_candidates, key=lambda c: compute_format_affinity_score(c, "story"))
            if is_already_covered(selected["url"], selected["headline"]):
                logger.warning("Safety Intercept: Story already covered: %s", selected["headline"])
                return None

            logger.info("Selected Top Story for STORY (Score %s): %s", compute_format_affinity_score(selected, "story"), selected["headline"])
            content = fetch_story_content(selected)
            story_script = generate_canonical_script(selected, content, format_target="story")
            briefs = route_format_briefs(story_script, selected, format_target="story")
            story_brief = briefs["story"]
            story_style = _resolve_render_style(story_brief, "story")

            logger.info("Generating 3-Slide Ephemeral Story Deck for **STORY** (Style Theme: %s)...", story_style.upper())
            story_slides = _render_deck_with_style(generate_story_slides, story_brief, f"story_deck_{timestamp}", story_style)

            media_refs = [stage_media_asset(slide, f"renders/{Path(slide).name}") for slide in story_slides]
            media_url = media_refs[0].get("public_url") or f"/media/{Path(story_slides[0]).name}"

            post_id = _record_post_in_db(
                source_url=selected["url"],
                headline=story_script["title"],
                format_type="story",
                media_url=media_url,
                hook=story_script["core_hook"],
                body=f"{story_script['technical_mechanism']} {story_script['engineering_implication']}",
                cta=story_script["forward_question"],
                captions=story_brief["platform_captions"],
                payload={
                    "curation": selected.get("curation_scores", {}),
                    "script": story_script,
                    "brief": story_brief,
                    "story_slides": story_slides
                }
            )

            dispatch_res = _evaluate_and_dispatch_asset(
                post_id=post_id,
                source_url=selected["url"],
                headline=story_script["title"],
                format_type="story",
                hook=story_script["core_hook"],
                body=f"{story_script['technical_mechanism']} {story_script['engineering_implication']}",
                cta=story_script["forward_question"],
                captions=story_brief["platform_captions"],
                media_refs=media_refs,
                source_text=content,
                target_chats=target_chats
            )

            return {
                "status": "success",
                "format": "story",
                "post_id": post_id,
                "selected_story": selected["headline"],
                "media": story_slides,
                "dispatch_result": dispatch_res
            }

        # -------------------------------------------------------------------------
        # BRANCH 4: Full Multi-Variant Scan (target_format is None / "all")
        # Decouples Post vs Reel with DISTINCT stories or distinct angles!
        # -------------------------------------------------------------------------
        logger.info("Executing Full Multi-Variant Broadcast Cycle with Candidate Diversification...")
        available = list(curated_candidates)

        # 1. Select distinct story for Reel
        cand_reel = max(available, key=lambda c: compute_format_affinity_score(c, "reel"))
        available = [c for c in available if c["url"] != cand_reel["url"]]

        # 2. Select distinct story for Post
        if available:
            cand_post = max(available, key=lambda c: compute_format_affinity_score(c, "post"))
            available = [c for c in available if c["url"] != cand_post["url"]]
        else:
            cand_post = cand_reel

        # 3. Select distinct story for Story
        if available:
            cand_story = max(available, key=lambda c: compute_format_affinity_score(c, "story"))
        else:
            cand_story = cand_post

        logger.info("Multi-Variant Story Decoupling:")
        logger.info("  -> REEL Story: '%s'", cand_reel["headline"][:50])
        logger.info("  -> POST Story: '%s'", cand_post["headline"][:50])
        logger.info("  -> STORY Story: '%s'", cand_story["headline"][:50])

        dispatch_results_list = []

        # A. Execute POST
        content_post = fetch_story_content(cand_post)
        script_post = generate_canonical_script(cand_post, content_post, format_target="post")
        brief_post = route_format_briefs(script_post, cand_post, format_target="post")["post"]
        post_style = _resolve_render_style(brief_post, "post")
        post_slides = _render_deck_with_style(generate_carousel_deck, brief_post, f"post_deck_{timestamp}", post_style)
        media_refs_post = [stage_media_asset(slide, f"renders/{Path(slide).name}") for slide in post_slides]
        media_url_post = media_refs_post[0].get("public_url") or f"/media/{Path(post_slides[0]).name}"

        id_post = _record_post_in_db(
            source_url=cand_post["url"],
            headline=script_post["title"],
            format_type="post",
            media_url=media_url_post,
            hook=script_post["core_hook"],
            body=f"{script_post['technical_mechanism']} {script_post['engineering_implication']}",
            cta=script_post["forward_question"],
            captions=brief_post["platform_captions"],
            payload={"script": script_post, "brief": brief_post, "slides": post_slides,
                     "alt_texts": brief_post.get("alt_texts", []), "pillar": brief_post.get("pillar")}
        )
        res_post = _evaluate_and_dispatch_asset(
            post_id=id_post,
            source_url=cand_post["url"],
            headline=script_post["title"],
            format_type="post",
            hook=script_post["core_hook"],
            body=f"{script_post['technical_mechanism']} {script_post['engineering_implication']}",
            cta=script_post["forward_question"],
            captions=brief_post["platform_captions"],
            media_refs=media_refs_post,
            source_text=content_post,
            target_chats=target_chats
        )
        dispatch_results_list.append(res_post)

        # B. Execute STORY
        content_story = fetch_story_content(cand_story)
        script_story = generate_canonical_script(cand_story, content_story, format_target="story")
        brief_story = route_format_briefs(script_story, cand_story, format_target="story")["story"]
        story_style = _resolve_render_style(brief_story, "story")
        story_slides = _render_deck_with_style(generate_story_slides, brief_story, f"story_deck_{timestamp}", story_style)
        media_refs_story = [stage_media_asset(slide, f"renders/{Path(slide).name}") for slide in story_slides]
        media_url_story = media_refs_story[0].get("public_url") or f"/media/{Path(story_slides[0]).name}"

        id_story = _record_post_in_db(
            source_url=cand_story["url"],
            headline=script_story["title"],
            format_type="story",
            media_url=media_url_story,
            hook=script_story["core_hook"],
            body=f"{script_story['technical_mechanism']} {script_story['engineering_implication']}",
            cta=script_story["forward_question"],
            captions=brief_story["platform_captions"],
            payload={"script": script_story, "brief": brief_story, "slides": story_slides}
        )
        res_story = _evaluate_and_dispatch_asset(
            post_id=id_story,
            source_url=cand_story["url"],
            headline=script_story["title"],
            format_type="story",
            hook=script_story["core_hook"],
            body=f"{script_story['technical_mechanism']} {script_story['engineering_implication']}",
            cta=script_story["forward_question"],
            captions=brief_story["platform_captions"],
            media_refs=media_refs_story,
            source_text=content_story,
            target_chats=target_chats
        )
        dispatch_results_list.append(res_story)

        # C. Execute REELS
        content_reel = fetch_story_content(cand_reel)
        script_reel = generate_canonical_script(cand_reel, content_reel, format_target="reel")
        brief_reel = route_format_briefs(script_reel, cand_reel, format_target="reel")["reel"]
        _resolve_render_style(brief_reel, "reel")
        reel_video_path = ""
        try:
            reel_video_path = asyncio.run(synthesize_broadcast_video(brief_reel, f"reel_clip_{timestamp}"))
        except Exception as e:
            logger.warning("Reel error: %s", e)

        if not reel_video_path or not Path(reel_video_path).exists():
            id_reel = _record_post_in_db(
                source_url=cand_reel["url"],
                headline=script_reel["title"],
                format_type="reel",
                media_url="",
                hook=script_reel["core_hook"],
                body=f"{script_reel['technical_mechanism']} {script_reel['engineering_implication']}",
                cta=script_reel["forward_question"],
                captions=brief_reel["platform_captions"],
                payload={"script": script_reel, "brief": brief_reel, "error": "RENDER_FAILED"}
            )
            with sqlite3.connect(DATABASE_PATH) as conn:
                conn.execute("UPDATE posts SET publish_status = 'failed', last_error = 'RENDER_FAILED' WHERE id = ?", (id_reel,))
                conn.commit()
            dispatch_results_list.append({"post_id": id_reel, "overall": "failed", "results": [], "timestamp": timestamp})
        else:
            media_ref_reel = stage_media_asset(reel_video_path, f"renders/{Path(reel_video_path).name}")
            media_url_reel = media_ref_reel.get("public_url") or f"/media/{Path(reel_video_path).name}"

            id_reel = _record_post_in_db(
                source_url=cand_reel["url"],
                headline=script_reel["title"],
                format_type="reel",
                media_url=media_url_reel,
                hook=script_reel["core_hook"],
                body=f"{script_reel['technical_mechanism']} {script_reel['engineering_implication']}",
                cta=script_reel["forward_question"],
                captions=brief_reel["platform_captions"],
                payload={"script": script_reel, "brief": brief_reel, "video_path": reel_video_path}
            )
            res_reel = _evaluate_and_dispatch_asset(
                post_id=id_reel,
                source_url=cand_reel["url"],
                headline=script_reel["title"],
                format_type="reel",
                hook=script_reel["core_hook"],
                body=f"{script_reel['technical_mechanism']} {script_reel['engineering_implication']}",
                cta=script_reel["forward_question"],
                captions=brief_reel["platform_captions"],
                media_refs=[media_ref_reel],
                source_text=content_reel,
                target_chats=target_chats
            )
            dispatch_results_list.append(res_reel)

        return {
            "status": "success",
            "format": "multi_variant_diversified",
            "post_id": id_post,
            "reel_id": id_reel,
            "story_id": id_story,
            "reel_story": cand_reel["headline"],
            "post_story": cand_post["headline"],
            "story_story": cand_story["headline"],
            "dispatch_results": dispatch_results_list,
            "media_generated": {
                "post_slides_count": len(post_slides),
                "reel_video": reel_video_path,
                "story_slides_count": len(story_slides)
            }
        }

    except ScriptUnavailable as script_err:
        logger.error("Broadcast cycle aborted: no grounded script (%s). Nothing published.", script_err)
        return {"status": "llm_failed", "message": str(script_err)}

    finally:
        try:
            from src.storage_manager import purge_staging_directory
            purge_staging_directory(max_age_hours=48)
        except Exception as purge_err:
            logger.debug("Automatic staging purge error: %s", purge_err)

        try:
            fcntl.flock(lock_file, fcntl.LOCK_UN)
        except Exception:
            pass
        lock_file.close()


def run_scheduled_sidecar(interval_hours: Optional[int] = None):
    """
    Legacy entry point (launchd `pipeline.py --sidecar`, `manage.py sidecar`).
    Delegates to the single scheduler; `interval_hours` is ignored (cadences
    come from SCHEDULE_* env vars). Exits if another scheduler already runs.
    """
    from src import scheduler

    if interval_hours is not None:
        logger.info("--interval is ignored; cadences are configured via SCHEDULE_* env vars.")
    try:
        scheduler.run_forever()
    except scheduler.SchedulerAlreadyRunning as exc:
        logger.warning("Scheduler not started: %s", exc)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AI Tech Broadcaster Pipeline Engine")
    parser.add_argument("--run-once", action="store_true", help="Execute single cycle and exit")
    parser.add_argument("--sidecar", action="store_true", help="Run scheduled background loop")
    parser.add_argument("--interval", type=int, default=None, help="Sidecar loop interval in hours (default: 1)")
    parser.add_argument("--format", choices=["post", "reel", "story", "all"], default="all", help="Target broadcast format")
    args = parser.parse_args()

    init_db()

    if args.sidecar:
        run_scheduled_sidecar(args.interval)
    else:
        execute_broadcast_cycle(target_format=args.format)

