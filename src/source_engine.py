"""
AI Update Source Engine ("Lab Radar").

Watches the official channels of the AI labs (company blogs, release notes,
Hugging Face org pages, GitHub releases) plus a small set of high-signal
community radars, and returns a ranked list of *fresh* signals.

Design rules:
  * Primary sources first. Every source has a tier and a category; official
    lab channels always outrank press and community.
  * Freshness is mandatory. RSS/Atom/HF items carry real timestamps and are
    dropped past SOURCE_MAX_AGE_HOURS. HTML pages without dates use a
    first-seen store, so an item only counts as fresh the first time we see it
    (the very first crawl of a page only seeds the store, it never floods).
  * No logins, no scraping of social networks. X/Twitter is reached only via
    the official API and only when X_BEARER_TOKEN is set and
    ENABLE_X_SOURCES=true. LinkedIn is never used.
  * Output dicts are drop-in compatible with pipeline candidates
    (tier, source_name, headline, url, summary) plus extra signal fields.
"""

from __future__ import annotations

import logging
import math
import os
import re
import sqlite3
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

logger = logging.getLogger("source_engine")

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_SEEN_DB = ROOT_DIR / "storage" / "source_seen.db"

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130 Safari/537.36 AI-Tech-Broadcaster-LabRadar/1.0"
)

# Category base weights (how much a signal from this kind of source matters).
CATEGORY_WEIGHT = {
    "lab": 1.00,          # official company blog / newsroom / release notes
    "open_weights": 0.95, # official org on Hugging Face
    "tooling": 0.70,      # official GitHub releases of core AI tooling
    "research": 0.60,     # curated research (HF daily papers, lab research blogs)
    "community": 0.55,    # HN front page, HF trending, Product Hunt
    "press": 0.45,        # tier-1 tech press (corroboration, not origination)
}

SIGNAL_BOOST = {
    "model_release": 1.00,
    "product_launch": 0.85,
    "method": 0.75,
    "tooling_release": 0.65,
    "research": 0.55,
    "company": 0.35,
    "other": 0.30,
}

_MODEL_FAMILY = (
    r"(?:gpt|o|sora|claude|opus|sonnet|haiku|gemini|gemma|veo|imagen|llama|qwen|deepseek|grok|"
    r"mistral|mixtral|codestral|magistral|devstral|phi|nemotron|kimi|glm|minimax|flux|"
    r"stable diffusion|whisper|granite|olmo|command|jamba|hunyuan|ernie|seedream|seedance|kling|wan)"
)
# A family name that carries a version ("GPT-6", "Claude Opus 5", "Qwen3.8") or is
# followed by "model" — so "llama.cpp dashboard" is not mistaken for a model launch.
_MODEL_NAME_RE = re.compile(
    rf"\b{_MODEL_FAMILY}(?:[ -]?(?:[a-z]+[ -])?v?\d+(?:\.\d+)?\b|\s+(?:\w+\s+){{0,3}}models?\b)",
    re.I,
)
_RELEASE_VERB_RE = re.compile(
    r"\b(introduc\w*|launch\w*|releas\w*|announc\w*|unveil\w*|now available|available now|"
    r"open[- ]sourc\w*|open weights|weights|general availability|\bGA\b|preview|debut\w*|ships?)\b",
    re.I,
)
_METHOD_RE = re.compile(
    r"\b(technique|method|approach|architecture|we propose|novel|framework for|"
    r"scaling law|reasoning|distill\w*|reinforcement learning|\bRL\b|fine-?tun\w*|"
    r"quantiz\w*|mixture[- ]of[- ]experts|\bMoE\b|attention|tokeni[sz]er|benchmark)\b",
    re.I,
)
_COMPANY_RE = re.compile(
    r"\b(ipo|initial public offering|public offering|funding|raises|acquir\w*|partnership|hires|appoints|roadshow|s-1|lawsuit|"
    r"policy|fund\b|grant|office|expands to)\b",
    re.I,
)
_DERIVATIVE_MODEL_RE = re.compile(r"(gguf|awq|gptq|-mlx|exl2|-int[48]|bnb|-4bit|-8bit)", re.I)
_PATCH_VERSION_RE = re.compile(r"^(?:v|rust-v|release[- ])?\d+\.\d+\.(?!0\b)\d+\S*$", re.I)
_PRERELEASE_RE = re.compile(r"(nightly|alpha|beta|\brc\d*|-rc|\.dev|canary|snapshot)", re.I)
_AI_TOPIC_RE = re.compile(
    r"\b(ai|a\.i\.|llm|llms|gpt|openai|anthropic|claude|gemini|deepmind|llama|mistral|"
    r"deepseek|qwen|grok|xai|nvidia|model|agent\w*|transformer|diffusion|neural)\b",
    re.I,
)


# ---------------------------------------------------------------------------
# Source registry
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Source:
    id: str
    name: str
    org: str
    kind: str                    # rss | atom | html_links | html_dated | hf_org | hf_trending | hf_papers | gh_releases | hn_front | x_api
    url: str
    tier: int = 1
    category: str = "lab"
    max_items: int = 8
    link_pattern: str = ""       # html_links: regex the href must match
    exclude_pattern: str = ""    # html_links: regex for hrefs to skip
    only_minor_releases: bool = False
    min_points: int = 0          # hn_front threshold
    ai_filter: bool = False      # require AI topic words in the title
    enabled_env: str = ""        # if set, source is enabled only when this env is truthy


def _hf_org(org_id: str, org_name: str, category: str = "open_weights") -> Source:
    return Source(
        id=f"hf_{org_id.lower()}",
        name=f"{org_name} on Hugging Face",
        org=org_name,
        kind="hf_org",
        url=(
            "https://huggingface.co/api/models?author="
            f"{org_id}&sort=createdAt&direction=-1&limit=10"
            "&expand[]=createdAt&expand[]=likes&expand[]=downloads&expand[]=pipeline_tag&expand[]=tags"
        ),
        tier=1,
        category=category,
        max_items=5,
    )


def _gh(repo: str, org: str, name: str, only_minor: bool = True, category: str = "tooling") -> Source:
    return Source(
        id=f"gh_{repo.replace('/', '_').lower()}",
        name=name,
        org=org,
        kind="gh_releases",
        url=f"https://github.com/{repo}/releases.atom",
        tier=2,
        category=category,
        max_items=3,
        only_minor_releases=only_minor,
    )


SOURCES: List[Source] = [
    # --- Official lab newsrooms & blogs (Tier 1) ---------------------------
    Source("openai_news", "OpenAI News", "OpenAI", "rss", "https://openai.com/news/rss.xml"),
    Source("google_ai_blog", "Google AI Blog", "Google", "rss", "https://blog.google/technology/ai/rss/"),
    Source("google_deepmind", "Google DeepMind Blog", "Google DeepMind", "rss", "https://deepmind.google/blog/rss.xml"),
    Source("google_developers", "Google Developers Blog", "Google", "rss", "https://developers.googleblog.com/rss/", ai_filter=True),
    Source(
        "anthropic_news", "Anthropic Newsroom", "Anthropic", "html_links", "https://www.anthropic.com/news",
        link_pattern=r"^/news/[a-z0-9-]+/?$",
        exclude_pattern=r"^/news/(announcements|features|product|policy|research|company)/?$",
    ),
    Source(
        "claude_release_notes", "Claude Platform Release Notes", "Anthropic", "html_dated",
        "https://platform.claude.com/docs/en/release-notes/overview", max_items=4,
    ),
    Source("xai_news", "xAI News", "xAI", "html_links", "https://x.ai/news", link_pattern=r"^/news/[a-z0-9-]+/?$"),
    Source("mistral_news", "Mistral AI News", "Mistral AI", "rss", "https://mistral.ai/news/rss"),
    Source(
        "deepseek_news", "DeepSeek API News", "DeepSeek", "html_links", "https://api-docs.deepseek.com/",
        link_pattern=r"/news/news\d+/?$", max_items=3,
    ),
    Source("nvidia_blog", "NVIDIA Blog", "NVIDIA", "rss", "https://blogs.nvidia.com/feed/", ai_filter=True),
    Source("nvidia_developer", "NVIDIA Technical Blog", "NVIDIA", "atom", "https://developer.nvidia.com/blog/feed", category="research", ai_filter=True),
    Source("apple_ml", "Apple Machine Learning Research", "Apple", "rss", "https://machinelearning.apple.com/rss.xml", category="research"),
    Source("microsoft_research", "Microsoft Research", "Microsoft", "rss", "https://www.microsoft.com/en-us/research/feed/", category="research", ai_filter=True),
    Source("aws_ml", "AWS Machine Learning Blog", "Amazon", "rss", "https://aws.amazon.com/blogs/machine-learning/feed/", tier=2, ai_filter=True),
    Source("huggingface_blog", "Hugging Face Blog", "Hugging Face", "rss", "https://huggingface.co/blog/feed.xml"),
    Source("together_blog", "Together AI Blog", "Together AI", "rss", "https://www.together.ai/blog/rss.xml", tier=2, category="research"),

    # --- Official open-weights orgs on Hugging Face (Tier 1) ---------------
    _hf_org("deepseek-ai", "DeepSeek"),
    _hf_org("Qwen", "Qwen (Alibaba)"),
    _hf_org("meta-llama", "Meta Llama"),
    _hf_org("facebook", "Meta AI"),
    _hf_org("google", "Google"),
    _hf_org("mistralai", "Mistral AI"),
    _hf_org("microsoft", "Microsoft"),
    _hf_org("nvidia", "NVIDIA"),
    _hf_org("openai", "OpenAI"),
    _hf_org("moonshotai", "Moonshot AI (Kimi)"),
    _hf_org("zai-org", "Zhipu AI (GLM)"),
    _hf_org("MiniMaxAI", "MiniMax"),
    _hf_org("black-forest-labs", "Black Forest Labs"),
    _hf_org("stabilityai", "Stability AI"),
    _hf_org("allenai", "Allen Institute for AI"),
    _hf_org("ibm-granite", "IBM Granite"),
    _hf_org("apple", "Apple"),
    _hf_org("tencent", "Tencent Hunyuan"),
    _hf_org("xai-org", "xAI"),

    # --- Official tooling releases (Tier 2) --------------------------------
    _gh("huggingface/transformers", "Hugging Face", "Transformers Releases (new model architectures)"),
    _gh("anthropics/claude-code", "Anthropic", "Claude Code Releases"),
    _gh("openai/codex", "OpenAI", "OpenAI Codex CLI Releases"),
    _gh("google-gemini/gemini-cli", "Google", "Gemini CLI Releases"),
    _gh("ollama/ollama", "Ollama", "Ollama Releases"),
    _gh("vllm-project/vllm", "vLLM", "vLLM Releases"),

    # --- Research radar ----------------------------------------------------
    Source("hf_daily_papers", "Hugging Face Daily Papers", "Hugging Face", "hf_papers",
           "https://huggingface.co/api/daily_papers", tier=2, category="research", max_items=6),

    # --- Community velocity radars (detect what's blowing up) -------------
    Source("hf_trending_models", "Hugging Face Trending Models", "Hugging Face", "hf_trending",
           "https://huggingface.co/api/models?sort=trendingScore&limit=15"
           "&expand[]=createdAt&expand[]=likes&expand[]=downloads&expand[]=pipeline_tag&expand[]=trendingScore",
           tier=2, category="community", max_items=8),
    Source("hn_front_page", "Hacker News Front Page (AI)", "Hacker News", "hn_front",
           "https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=50",
           tier=2, category="community", min_points=120, max_items=6),
    Source("producthunt_ai", "Product Hunt AI", "Product Hunt", "atom",
           "https://www.producthunt.com/feed?category=artificial-intelligence",
           tier=3, category="community", max_items=4),

    # --- Press corroboration (Tier 3) --------------------------------------
    Source("techcrunch_ai", "TechCrunch AI", "TechCrunch", "rss", "https://techcrunch.com/category/artificial-intelligence/feed/", tier=3, category="press", max_items=5),
    Source("the_decoder", "The Decoder", "The Decoder", "rss", "https://the-decoder.com/feed/", tier=3, category="press", max_items=5),
    Source("venturebeat_ai", "VentureBeat AI", "VentureBeat", "rss", "https://venturebeat.com/category/ai/feed", tier=3, category="press", max_items=5),
    Source("arstechnica_ai", "Ars Technica AI", "Ars Technica", "rss", "https://arstechnica.com/tag/ai/feed/", tier=3, category="press", max_items=4),

    # --- Official lab X accounts via the official X API (opt-in, paid) ----
    Source("x_official_labs", "Official AI Lab X Accounts", "X API", "x_api",
           "https://api.x.com/2/tweets/search/recent", tier=1, category="lab", max_items=10,
           enabled_env="ENABLE_X_SOURCES"),
]

# Official X handles watched when ENABLE_X_SOURCES=true.
X_OFFICIAL_HANDLES = [
    "OpenAI", "OpenAIDevs", "AnthropicAI", "claudeai", "GoogleDeepMind", "GoogleAI",
    "GeminiApp", "AIatMeta", "MistralAI", "deepseek_ai", "Alibaba_Qwen", "xai",
    "nvidia", "huggingface", "Kimi_Moonshot", "Zai_org",
]


def publisher_for_url(url: str) -> Optional[str]:
    """The curated publisher of an article URL (e.g. huggingface.co/Qwen/... -> 'Qwen (Alibaba)').

    This is our own verified source list, so the scriptwriter and the reality judge may both
    treat the publisher's name as supported even when the page text omits it.
    """
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return None
    host = (parsed.netloc or "").lower().removeprefix("www.")
    first = (parsed.path or "/").strip("/").split("/")[0].lower()
    if host == "github.com":
        # A tracked repo's releases belong to that project (github.com/vllm-project/vllm -> vLLM),
        # never to a company whose hardware the release notes mention.
        repo = "/".join((parsed.path or "/").strip("/").split("/")[:2]).lower()
        for s in SOURCES:
            if s.kind == "gh_releases" and f"github.com/{repo}/" in s.url.lower():
                return s.org
        return None
    if host == "huggingface.co":
        for s in SOURCES:
            if s.kind == "hf_org":
                m = re.search(r"author=([^&]+)", s.url)
                if m and m.group(1).lower() == first:
                    return s.org
        if first != "blog":
            return None
    for s in SOURCES:
        if s.kind in ("hf_org", "hf_trending", "hf_papers", "hn_front", "x_api", "gh_releases"):
            continue
        if (urlparse(s.url).netloc or "").lower().removeprefix("www.") == host:
            return s.org
    return None


def official_domains() -> set:
    """Domains of every registered source, for quality-gate allowlisting."""
    out = set()
    for s in SOURCES:
        host = (urlparse(s.url).hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        if host and host not in ("api.x.com", "hn.algolia.com"):
            out.add(host)
    out.update({"x.com", "news.ycombinator.com", "platform.claude.com", "docs.claude.com"})
    return out


# ---------------------------------------------------------------------------
# First-seen store (gives HTML sources a reliable "is this new?" signal)
# ---------------------------------------------------------------------------

class SeenStore:
    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path or os.getenv("SOURCE_SEEN_DB", DEFAULT_SEEN_DB))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.execute(
                "CREATE TABLE IF NOT EXISTS source_seen ("
                " url TEXT PRIMARY KEY, source_id TEXT NOT NULL, first_seen TEXT NOT NULL)"
            )
            c.execute("CREATE INDEX IF NOT EXISTS idx_seen_source ON source_seen(source_id)")

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.path), timeout=10)

    def has_source(self, source_id: str) -> bool:
        with self._conn() as c:
            return c.execute("SELECT 1 FROM source_seen WHERE source_id=? LIMIT 1", (source_id,)).fetchone() is not None

    def first_seen(self, url: str) -> Optional[datetime]:
        with self._conn() as c:
            row = c.execute("SELECT first_seen FROM source_seen WHERE url=?", (url,)).fetchone()
        return _parse_iso(row[0]) if row else None

    def mark(self, url: str, source_id: str, when: datetime) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT OR IGNORE INTO source_seen(url, source_id, first_seen) VALUES (?,?,?)",
                (url, source_id, when.isoformat()),
            )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _parse_any_date(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    value = value.strip()
    dt = _parse_iso(value)
    if dt:
        return dt
    try:
        dt = parsedate_to_datetime(value)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, IndexError):
        pass
    for fmt in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _clean_text(html_or_text: str, limit: int = 600) -> str:
    if not html_or_text:
        return ""
    text = BeautifulSoup(html_or_text, "html.parser").get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text)[:limit]


def classify_signal(title: str, summary: str = "", category: str = "") -> str:
    text = f"{title} {summary[:200]}"
    if category == "open_weights":
        return "model_release"
    if category == "tooling":
        return "tooling_release"
    has_model = bool(_MODEL_NAME_RE.search(text))
    has_release = bool(_RELEASE_VERB_RE.search(title))
    if has_model and has_release:
        return "model_release"
    if _COMPANY_RE.search(title):
        return "company"
    if has_release:
        return "product_launch"
    if _METHOD_RE.search(text):
        return "method"
    if category == "research":
        return "research"
    return "other"


def _norm_entity_tokens(title: str) -> set:
    tokens = re.findall(r"[a-z0-9][a-z0-9.\-]{2,}", title.lower())
    stop = {"the", "and", "for", "with", "new", "now", "our", "your", "introducing", "announcing", "from", "into", "how", "what"}
    return {t for t in tokens if t not in stop}


# ---------------------------------------------------------------------------
# Parsers (each returns raw items: title, url, summary, published_at, extras)
# ---------------------------------------------------------------------------

RawItem = Dict[str, Any]


def _parse_rss(src: Source, resp: httpx.Response) -> List[RawItem]:
    root = ET.fromstring(resp.content)
    items: List[RawItem] = []
    for it in root.findall(".//item")[: src.max_items * 3]:
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        if not title or not link:
            continue
        pub = it.findtext("pubDate") or it.findtext("{http://purl.org/dc/elements/1.1/}date")
        items.append({
            "title": title,
            "url": link,
            "summary": _clean_text(it.findtext("description") or ""),
            "published_at": _parse_any_date(pub),
        })
    return items


def _parse_atom(src: Source, resp: httpx.Response) -> List[RawItem]:
    ns = {"a": "http://www.w3.org/2005/Atom"}
    root = ET.fromstring(resp.content)
    items: List[RawItem] = []
    for e in root.findall("a:entry", ns)[: src.max_items * 4]:
        title = (e.findtext("a:title", default="", namespaces=ns) or "").strip()
        link_el = e.find("a:link[@rel='alternate']", ns)
        if link_el is None:  # Element truthiness depends on children; compare to None
            link_el = e.find("a:link", ns)
        link = (link_el.get("href") if link_el is not None else "") or ""
        if not title or not link:
            continue
        summary = e.findtext("a:summary", default="", namespaces=ns) or e.findtext("a:content", default="", namespaces=ns) or ""
        pub = e.findtext("a:published", default="", namespaces=ns) or e.findtext("a:updated", default="", namespaces=ns)
        items.append({"title": title, "url": link, "summary": _clean_text(summary), "published_at": _parse_any_date(pub)})
    return items


def _parse_gh_releases(src: Source, resp: httpx.Response) -> List[RawItem]:
    out = []
    repo = src.url.split("github.com/")[1].rsplit("/releases", 1)[0]
    for item in _parse_atom(src, resp):
        tag = item["url"].rstrip("/").rsplit("/", 1)[-1]
        title = item["title"]
        if _PRERELEASE_RE.search(tag) or _PRERELEASE_RE.search(title):
            continue
        if src.only_minor_releases and _PATCH_VERSION_RE.match(tag) and _PATCH_VERSION_RE.match(title.strip()):
            continue  # pure patch bump with no descriptive title
        if title.strip() == tag:
            title = f"{repo} {tag} released"
        out.append({**item, "title": title})
    return out


def _parse_html_links(src: Source, resp: httpx.Response) -> List[RawItem]:
    soup = BeautifulSoup(resp.text, "html.parser")
    inc = re.compile(src.link_pattern) if src.link_pattern else None
    exc = re.compile(src.exclude_pattern) if src.exclude_pattern else None
    seen, items = set(), []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if inc and not inc.search(href):
            continue
        if exc and exc.search(href):
            continue
        url = urljoin(src.url, href).split("#")[0]
        if url in seen:
            continue
        text = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        slug = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
        slug_date = re.search(r"news(\d{2})(\d{2})(\d{2})$", slug)
        if len(text) < 12:
            if not slug_date:
                continue
            text = f"{src.org} official news update"
        seen.add(url)
        date_match = re.search(r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \d{1,2}, 20\d\d", text)
        published = _parse_any_date(date_match.group(0)) if date_match else None
        if published is None and slug_date:
            yy, mm, dd = (int(x) for x in slug_date.groups())
            try:
                published = datetime(2000 + yy, mm, dd, tzinfo=timezone.utc)
            except ValueError:
                published = None
        title = re.sub(r"^(?:[A-Z][a-z]+ · )?(?:[A-Z][a-z]{2} \d{1,2}, 20\d\d\s*)", "", text).strip()
        items.append({
            "title": title[:160],
            "url": url,
            "summary": text[:400],
            "published_at": published,
        })
        if len(items) >= src.max_items * 2:
            break
    return items


def _parse_html_dated(src: Source, resp: httpx.Response) -> List[RawItem]:
    """Release-notes pages: date headings followed by bullet content."""
    soup = BeautifulSoup(resp.text, "html.parser")
    items = []
    for h in soup.find_all(["h2", "h3"]):
        heading = h.get_text(" ", strip=True)
        dt = _parse_any_date(heading)
        if not dt:
            continue
        parts = []
        for sib in h.find_next_siblings():
            if sib.name in ("h2", "h3"):
                break
            parts.append(sib.get_text(" ", strip=True))
            if sum(len(p) for p in parts) > 700:
                break
        body = re.sub(r"\s+", " ", " ".join(parts)).strip()
        if not body:
            continue
        first = re.split(r"(?<=[.!?])\s", body, maxsplit=1)[0]
        anchor = h.get("id") or re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-")
        items.append({
            "title": f"{src.org} update ({heading}): {first[:120]}",
            "url": f"{src.url}#{anchor}",
            "summary": body[:600],
            "published_at": dt,
        })
        if len(items) >= src.max_items:
            break
    return items


def _parse_hf_models(src: Source, resp: httpx.Response, trending: bool = False) -> List[RawItem]:
    items = []
    for m in resp.json():
        mid = m.get("id") or m.get("modelId")
        if not mid or _DERIVATIVE_MODEL_RE.search(mid):
            continue
        org, _, model = mid.partition("/")
        tags = m.get("tags") or []
        license_tag = next((t.split(":", 1)[1] for t in tags if t.startswith("license:")), "")
        task = m.get("pipeline_tag") or ""
        likes = int(m.get("likes") or 0)
        downloads = int(m.get("downloads") or 0)
        bits = [b for b in (task, f"license {license_tag}" if license_tag else "", f"{likes:,} likes", f"{downloads:,} downloads") if b]
        org_label = src.org if not trending else org
        title = (
            f"{org_label} publishes {model} on Hugging Face"
            if not trending
            else f"Trending on Hugging Face: {mid}"
        )
        items.append({
            "title": title,
            "url": f"https://huggingface.co/{mid}",
            "summary": f"Official model repository {mid} ({', '.join(bits)}).",
            "published_at": _parse_iso(m.get("createdAt")),
            "popularity": likes + (float(m.get("trendingScore") or 0) * 10 if trending else 0),
            "model_org": org,
        })
    return items


def _parse_hf_papers(src: Source, resp: httpx.Response) -> List[RawItem]:
    items = []
    for row in resp.json():
        p = row.get("paper") or {}
        pid = p.get("id")
        title = (row.get("title") or p.get("title") or "").strip()
        if not pid or not title:
            continue
        items.append({
            "title": title,
            "url": f"https://huggingface.co/papers/{pid}",
            "summary": _clean_text(row.get("summary") or p.get("summary") or ""),
            "published_at": _parse_iso(row.get("publishedAt") or p.get("publishedAt")),
            "popularity": float(p.get("upvotes") or 0),
        })
    items.sort(key=lambda x: x.get("popularity", 0), reverse=True)
    return items


def _parse_hn_front(src: Source, resp: httpx.Response) -> List[RawItem]:
    items = []
    for hit in resp.json().get("hits", []):
        title = (hit.get("title") or "").strip()
        points = int(hit.get("points") or 0)
        if not title or points < src.min_points or not _AI_TOPIC_RE.search(title):
            continue
        url = hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID')}"
        items.append({
            "title": title,
            "url": url,
            "summary": f"{title} ({points} points, {hit.get('num_comments') or 0} comments on Hacker News).",
            "published_at": _parse_iso(hit.get("created_at")),
            "popularity": float(points),
            "discussion_url": f"https://news.ycombinator.com/item?id={hit.get('objectID')}",
        })
    return items


def _fetch_x_api(src: Source, client: httpx.Client) -> List[RawItem]:
    token = os.getenv("X_BEARER_TOKEN", "").strip()
    if not token:
        return []
    query = "(" + " OR ".join(f"from:{h}" for h in X_OFFICIAL_HANDLES) + ") -is:retweet -is:reply"
    resp = client.get(
        src.url,
        params={
            "query": query,
            "max_results": max(10, min(src.max_items * 2, 100)),
            "tweet.fields": "created_at,public_metrics,author_id",
            "expansions": "author_id",
            "user.fields": "username",
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    resp.raise_for_status()
    data = resp.json()
    users = {u["id"]: u.get("username", "") for u in data.get("includes", {}).get("users", [])}
    items = []
    for t in data.get("data", []):
        handle = users.get(t.get("author_id"), "")
        text = re.sub(r"\s+", " ", t.get("text", "")).strip()
        metrics = t.get("public_metrics") or {}
        items.append({
            "title": f"@{handle}: {text[:140]}",
            "url": f"https://x.com/{handle}/status/{t['id']}",
            "summary": text[:600],
            "published_at": _parse_iso(t.get("created_at")),
            "popularity": float(metrics.get("like_count", 0) + 3 * metrics.get("retweet_count", 0)),
            "org_override": handle,
        })
    return items


PARSERS: Dict[str, Callable[[Source, httpx.Response], List[RawItem]]] = {
    "rss": _parse_rss,
    "atom": _parse_atom,
    "gh_releases": _parse_gh_releases,
    "html_links": _parse_html_links,
    "html_dated": _parse_html_dated,
    "hf_org": _parse_hf_models,
    "hf_trending": lambda s, r: _parse_hf_models(s, r, trending=True),
    "hf_papers": _parse_hf_papers,
    "hn_front": _parse_hn_front,
}


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

@dataclass
class SourceReport:
    source_id: str
    ok: bool
    raw: int = 0
    fresh: int = 0
    error: str = ""


@dataclass
class HarvestResult:
    signals: List[Dict[str, Any]] = field(default_factory=list)
    reports: List[SourceReport] = field(default_factory=list)

    @property
    def breaking(self) -> List[Dict[str, Any]]:
        return [s for s in self.signals if s.get("is_breaking")]

    @property
    def offline(self) -> bool:
        """Every source failed (no network, e.g. a Mac waking for a minute from sleep): the empty
        result says nothing about the news, so callers must not treat it as a quiet day."""
        return bool(self.reports) and not any(r.ok for r in self.reports)


def _env_true(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def active_sources(sources: Optional[Iterable[Source]] = None) -> List[Source]:
    out = []
    for s in sources or SOURCES:
        if s.enabled_env and not _env_true(s.enabled_env):
            continue
        if s.kind == "x_api" and not os.getenv("X_BEARER_TOKEN", "").strip():
            continue
        out.append(s)
    return out


def _score(sig: Dict[str, Any], src: Source, age_h: Optional[float], max_age_h: float) -> float:
    base = CATEGORY_WEIGHT.get(src.category, 0.4) * (1.15 if src.tier == 1 else 1.0 if src.tier == 2 else 0.85)
    boost = SIGNAL_BOOST.get(sig["signal_type"], 0.3)
    # Freshness half-life of 12h; unknown age (first-seen HTML) is treated as ~1h old.
    age = 1.0 if age_h is None else max(age_h, 0.0)
    fresh = 0.5 ** (age / 12.0)
    pop = sig.get("popularity") or 0.0
    pop_term = min(math.log10(1 + pop) / 3.0, 1.0)  # 0..1, saturates ~1000
    return round(100 * (0.40 * base + 0.30 * boost + 0.20 * fresh + 0.10 * pop_term), 2)


def _fetch_source(src: Source, client: httpx.Client) -> List[RawItem]:
    if src.kind == "x_api":
        return _fetch_x_api(src, client)
    resp = client.get(src.url)
    resp.raise_for_status()
    return PARSERS[src.kind](src, resp)


def harvest(
    sources: Optional[Iterable[Source]] = None,
    max_age_hours: Optional[float] = None,
    seen_store: Optional[SeenStore] = None,
    max_workers: int = 12,
    timeout: float = 20.0,
    client_factory: Optional[Callable[[], httpx.Client]] = None,
) -> HarvestResult:
    """Fetch all active sources concurrently and return ranked fresh signals."""
    max_age_h = float(max_age_hours if max_age_hours is not None else os.getenv("SOURCE_MAX_AGE_HOURS", "72"))
    breaking_h = float(os.getenv("SOURCE_BREAKING_HOURS", "6"))
    store = seen_store or SeenStore()
    now = _now()
    srcs = active_sources(sources)
    result = HarvestResult()

    def make_client() -> httpx.Client:
        if client_factory:
            return client_factory()
        return httpx.Client(timeout=timeout, follow_redirects=True, headers={"User-Agent": USER_AGENT})

    raw_by_source: Dict[str, List[RawItem]] = {}
    with make_client() as client, ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_fetch_source, s, client): s for s in srcs}
        for fut in as_completed(futures):
            s = futures[fut]
            try:
                raw_by_source[s.id] = fut.result() or []
            except Exception as exc:  # isolate every source
                msg = f"{type(exc).__name__}: {str(exc)[:160]}"
                logger.warning("[SourceEngine] %s failed: %s", s.id, msg)
                result.reports.append(SourceReport(s.id, ok=False, error=msg))

    seen_urls: set = set()
    for s in srcs:
        if s.id not in raw_by_source:
            continue
        raw = raw_by_source[s.id]
        # First crawl of any source only seeds the first-seen store for dateless items.
        bootstrap = not store.has_source(s.id)
        fresh_count = 0
        for item in raw:
            url = item["url"]
            title = item["title"]
            if not url or not title or url in seen_urls:
                continue
            if s.ai_filter and not _AI_TOPIC_RE.search(f"{title} {item.get('summary', '')[:200]}"):
                continue
            prior = store.first_seen(url)
            store.mark(url, s.id, now)
            published = item.get("published_at")
            if published is None:
                if bootstrap or prior is not None:
                    continue  # seeding run, or already seen before: not new
                age_h = None
            else:
                age_h = (now - published).total_seconds() / 3600.0
                if age_h > max_age_h:
                    continue
            sig_type = classify_signal(title, item.get("summary", ""), s.category)
            sig = {
                # pipeline-compatible fields
                "tier": s.tier,
                "source_name": s.name,
                "headline": title,
                "url": url,
                "summary": item.get("summary") or title,
                # signal fields
                "source_id": s.id,
                "org": item.get("org_override") or s.org,
                "category": s.category,
                "signal_type": sig_type,
                "published_at": published.isoformat() if published else None,
                "age_hours": round(age_h, 2) if age_h is not None else None,
                "popularity": item.get("popularity", 0.0),
            }
            if item.get("discussion_url"):
                sig["discussion_url"] = item["discussion_url"]
            sig["score"] = _score(sig, s, age_h, max_age_h)
            sig["is_breaking"] = (
                s.tier == 1
                and s.category in ("lab", "open_weights")
                and sig_type in ("model_release", "product_launch")
                and (age_h is None or age_h <= breaking_h)
            )
            seen_urls.add(url)
            result.signals.append(sig)
            fresh_count += 1
            if fresh_count >= s.max_items:
                break
        result.reports.append(SourceReport(s.id, ok=True, raw=len(raw), fresh=fresh_count))

    _apply_corroboration(result.signals)
    result.signals.sort(key=lambda x: x["score"], reverse=True)
    logger.info(
        "[SourceEngine] %d sources ok / %d failed -> %d fresh signals (%d breaking)",
        sum(r.ok for r in result.reports), sum(not r.ok for r in result.reports),
        len(result.signals), len(result.breaking),
    )
    return result


def _apply_corroboration(signals: List[Dict[str, Any]]) -> None:
    """Boost a story when other independent sources cover the same entity."""
    token_sets = [_norm_entity_tokens(s["headline"]) for s in signals]
    for i, s in enumerate(signals):
        if not token_sets[i]:
            continue
        others = set()
        for j, other in enumerate(signals):
            if i == j or other["source_id"] == s["source_id"]:
                continue
            inter = token_sets[i] & token_sets[j]
            if len(inter) >= 2 and any(_MODEL_NAME_RE.search(t) or re.search(r"\d", t) for t in inter):
                others.add(other["source_id"])
        if others:
            s["corroborated_by"] = sorted(others)
            s["score"] = round(s["score"] + min(len(others), 3) * 4.0, 2)


def harvest_candidates(**kwargs: Any) -> List[Dict[str, Any]]:
    """Pipeline entry point: ranked, fresh, pipeline-compatible candidates."""
    return harvest(**kwargs).signals
