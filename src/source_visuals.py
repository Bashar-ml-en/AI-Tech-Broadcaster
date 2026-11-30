"""
Official announcement visuals ("real visuals from the source").

Given a brief's `source_url`, fetch the page and pull its official hero image
(`og:image` / `twitter:image`). For Hugging Face model pages we take the first
image in the model card instead (the social thumbnail can carry user avatars).

POLICY
  * Only pages on official lab domains (from `source_engine.official_domains()`
    minus press / aggregator / social hosts) are used. Press photos and social
    previews often show people; lab hero images are mostly product, UI and
    diagram art.
  * We cannot reliably detect faces without a model, so we also skip images
    whose URL or alt text suggests a person (team, portrait, ceo, ...), and
    `SOURCE_IMAGES=false` turns the whole feature off.
  * Never raises. Any failure returns None and callers fall back to the
    existing brand visuals.
  * Never touches the network while pytest is running unless a client is
    passed in explicitly (tests use httpx.MockTransport).
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import time
from pathlib import Path
from typing import Optional, Tuple
from urllib.parse import urljoin, urlparse

import httpx
from PIL import Image, ImageEnhance, ImageFilter, ImageStat

logger = logging.getLogger("source_visuals")

ROOT_DIR = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT_DIR / "storage" / "staging" / "source_visuals"

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
TIMEOUT_S = 10.0
MAX_BYTES = 5 * 1024 * 1024
MIN_SHORT_SIDE = 600
NEGATIVE_CACHE_TTL_S = 6 * 3600

# Registered sources that are NOT lab channels: press photos, social cards and
# repo previews (owner avatars) are likely to show people.
NON_LAB_HOSTS = {
    "arstechnica.com", "techcrunch.com", "venturebeat.com", "the-decoder.com",
    "producthunt.com", "news.ycombinator.com", "x.com", "github.com",
}

# Words in an image URL / alt text that suggest a photo of a person.
_PERSON_HINTS = re.compile(
    r"(?i)(?:^|[^a-z])(team|portrait|headshot|ceo|founder|cofounder|speaker|interview|"
    r"people|person|avatar|author|staff|employee|keynote|selfie|photo-of|profile|"
    r"face|faces|man|woman|men|women|host|panel|fireside)(?:[^a-z]|$)"
)



def looks_like_person(text: str) -> bool:
    """Cheap URL/alt-text heuristic for photos of people (no face model available)."""
    t = re.sub(r"(?i)hugging[-_ ]?face", "hf", text or "")
    return bool(_PERSON_HINTS.search(t))


_LAB_CREDITS = {
    "anthropic.com": "Anthropic",
    "docs.claude.com": "Anthropic",
    "platform.claude.com": "Anthropic",
    "openai.com": "OpenAI",
    "blog.google": "Google",
    "developers.googleblog.com": "Google",
    "deepmind.google": "Google DeepMind",
    "blogs.nvidia.com": "NVIDIA",
    "developer.nvidia.com": "NVIDIA",
    "microsoft.com": "Microsoft",
    "mistral.ai": "Mistral AI",
    "huggingface.co": "Hugging Face",
    "aws.amazon.com": "AWS",
    "machinelearning.apple.com": "Apple",
    "x.ai": "xAI",
    "together.ai": "Together AI",
    "api-docs.deepseek.com": "DeepSeek",
}


# ---------------------------------------------------------------------------
# Domain policy
# ---------------------------------------------------------------------------

def _host(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def allowed_domains() -> set:
    try:
        from src.source_engine import official_domains
        doms = set(official_domains())
    except Exception:  # pragma: no cover - defensive
        doms = set(_LAB_CREDITS)
    doms.add("huggingface.co")
    return {d for d in doms if d not in NON_LAB_HOSTS}


def is_allowed_source(url: str) -> bool:
    host = _host(url)
    if not host or urlparse(url).scheme not in ("http", "https"):
        return False
    if any(_matches(host, bad) for bad in NON_LAB_HOSTS):
        return False
    return any(_matches(host, d) for d in allowed_domains())


def _hf_model_repo(url: str) -> Optional[str]:
    """'org/model' for a Hugging Face model page, else None."""
    if not _matches(_host(url), "huggingface.co"):
        return None
    parts = [p for p in urlparse(url).path.split("/") if p]
    reserved = {"blog", "papers", "docs", "datasets", "spaces", "models", "learn", "posts",
                "collections", "organizations", "settings", "join", "login", "pricing", "tasks"}
    if len(parts) >= 2 and parts[0] not in reserved:
        return f"{parts[0]}/{parts[1]}"
    return None


def visual_credit(source_url: str) -> str:
    """On-screen attribution text, e.g. 'Image: Anthropic'."""
    repo = _hf_model_repo(source_url)
    if repo:
        return f"Image: {repo.split('/')[0]} on Hugging Face"
    host = _host(source_url)
    for dom, name in _LAB_CREDITS.items():
        if _matches(host, dom):
            return f"Image: {name}"
    return f"Image: {host}" if host else "Image: official source"


def source_images_enabled() -> bool:
    return os.getenv("SOURCE_IMAGES", "true").strip().lower() not in ("0", "false", "no", "off")


# ---------------------------------------------------------------------------
# Fetch helpers
# ---------------------------------------------------------------------------

def _get_capped(client: httpx.Client, url: str) -> Optional[Tuple[bytes, str]]:
    """GET with a hard byte cap. Returns (body, final_url) or None."""
    try:
        with client.stream("GET", url) as resp:
            if resp.status_code != 200:
                return None
            declared = resp.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > MAX_BYTES:
                return None
            buf = bytearray()
            for chunk in resp.iter_bytes():
                buf.extend(chunk)
                if len(buf) > MAX_BYTES:
                    return None
            return bytes(buf), str(resp.url)
    except Exception as exc:
        logger.debug("fetch failed %s: %s", url, exc)
        return None


_META_RE = re.compile(r"<meta\b[^>]*>", re.I)
_ATTR_RE = re.compile(r'([a-zA-Z:_-]+)\s*=\s*("([^"]*)"|\'([^\']*)\')')


def _meta_tags(html: str) -> dict:
    out: dict = {}
    for tag in _META_RE.findall(html):
        attrs = {m.group(1).lower(): (m.group(3) if m.group(3) is not None else m.group(4) or "")
                 for m in _ATTR_RE.finditer(tag)}
        key = (attrs.get("property") or attrs.get("name") or "").strip().lower()
        if key and "content" in attrs and key not in out:
            out[key] = attrs["content"].strip()
    return out


def extract_hero_image_url(html: str, page_url: str) -> Tuple[Optional[str], str]:
    """(absolute og:image / twitter:image URL or None, alt text)."""
    meta = _meta_tags(html or "")
    for key in ("og:image:secure_url", "og:image", "og:image:url", "twitter:image", "twitter:image:src"):
        val = meta.get(key)
        if val:
            alt = meta.get("og:image:alt") or meta.get("twitter:image:alt") or ""
            return urljoin(page_url, val.replace("&amp;", "&")), alt
    return None, ""


_MD_IMG_RE = re.compile(r"!\[([^\]]*)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_HTML_IMG_RE = re.compile(r"<img\b[^>]*?\bsrc\s*=\s*[\"']([^\"']+)[\"'][^>]*>", re.I)
_HTML_ALT_RE = re.compile(r"\balt\s*=\s*[\"']([^\"']*)[\"']", re.I)
_BADGE_RE = re.compile(r"(?i)(shields\.io|badge|\.svg(\?|$)|img\.shields|discord|twitter\.com|x\.com/|"
                       r"wechat|qr[-_]?code|logo|icon|favicon|button)")


def extract_model_card_image(readme: str, repo: str) -> Tuple[Optional[str], str]:
    """First non-badge image in a model card README, resolved to an absolute URL."""
    found = []
    for m in _MD_IMG_RE.finditer(readme or ""):
        found.append((m.start(), m.group(2), m.group(1)))
    for m in _HTML_IMG_RE.finditer(readme or ""):
        alt_m = _HTML_ALT_RE.search(m.group(0))
        found.append((m.start(), m.group(1), alt_m.group(1) if alt_m else ""))
    base = f"https://huggingface.co/{repo}/resolve/main/"
    for _, src, alt in sorted(found):
        if _BADGE_RE.search(src) or _BADGE_RE.search(alt or ""):
            continue
        if src.startswith("data:"):
            continue
        url = src if src.startswith(("http://", "https://")) else urljoin(base, src.lstrip("./"))
        url = url.replace("/blob/main/", "/resolve/main/")
        return url, alt
    return None, ""


def validate_image_bytes(data: bytes) -> Optional[Image.Image]:
    """Open + sanity-check an image. Rejects small, extreme-aspect and flat (logo-like) images."""
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
        if getattr(im, "is_animated", False):
            im.seek(0)
        im = im.convert("RGB")
    except Exception:
        return None
    w, h = im.size
    if min(w, h) < MIN_SHORT_SIDE:
        return None
    aspect = w / float(h)
    if aspect < 0.45 or aspect > 2.6:
        return None
    small = im.resize((64, 64))
    stat = ImageStat.Stat(small.convert("L"))
    if stat.stddev[0] < 6.0:  # essentially a flat colour tile
        return None
    if len(set(small.tobytes()[i:i + 3] for i in range(0, 64 * 64 * 3, 3))) < 24:  # few flat colours: logo
        return None
    return im


def _cache_paths(source_url: str, cache_dir: Path) -> Tuple[Path, Path]:
    key = hashlib.sha1(source_url.strip().encode("utf-8")).hexdigest()
    return cache_dir / f"{key}.jpg", cache_dir / f"{key}.none"


def get_source_visual(
    source_url: str,
    *,
    client: Optional[httpx.Client] = None,
    cache_dir: Optional[Path] = None,
) -> Optional[Path]:
    """
    Return a cached JPEG of the announcement's official hero image, or None.
    Never raises; never hits the network under pytest unless `client` is given.
    """
    try:
        if not source_url or not source_images_enabled() or not is_allowed_source(source_url):
            return None
        cache_dir = Path(cache_dir or CACHE_DIR)
        jpg, neg = _cache_paths(source_url, cache_dir)
        if jpg.exists() and jpg.stat().st_size > 1000:
            return jpg
        if neg.exists() and (time.time() - neg.stat().st_mtime) < NEGATIVE_CACHE_TTL_S:
            return None
        if client is None and os.getenv("PYTEST_CURRENT_TEST"):
            return None

        own_client = client is None
        if own_client:
            client = httpx.Client(timeout=TIMEOUT_S, follow_redirects=True,
                                  headers={"User-Agent": USER_AGENT, "Accept": "text/html,image/*;q=0.9,*/*;q=0.5"})
        try:
            img = _resolve_and_download(client, source_url)
        finally:
            if own_client:
                client.close()

        cache_dir.mkdir(parents=True, exist_ok=True)
        if img is None:
            try:
                neg.write_text(str(int(time.time())))
            except Exception:
                pass
            return None
        if max(img.size) > 2048:
            img.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
        img.save(jpg, "JPEG", quality=92)
        return jpg
    except Exception as exc:
        logger.warning("source visual unavailable for %s: %s", source_url, exc)
        return None


def _resolve_and_download(client: httpx.Client, source_url: str) -> Optional[Image.Image]:
    repo = _hf_model_repo(source_url)
    if repo:
        got = _get_capped(client, f"https://huggingface.co/{repo}/raw/main/README.md")
        if not got:
            return None
        img_url, alt = extract_model_card_image(got[0].decode("utf-8", "replace"), repo)
    else:
        got = _get_capped(client, source_url)
        if not got:
            return None
        body, final_url = got
        if not is_allowed_source(final_url):  # redirected off the official domain
            return None
        img_url, alt = extract_hero_image_url(body.decode("utf-8", "replace"), final_url)
    if not img_url or looks_like_person(urlparse(img_url).path) or looks_like_person(alt):
        return None
    got_img = _get_capped(client, img_url)
    if not got_img:
        return None
    return validate_image_bytes(got_img[0])


def load_source_visual(directive: dict) -> Tuple[Optional[Image.Image], str]:
    """(RGB image or None, credit text) for a brief. Never raises."""
    url = (directive or {}).get("source_url") or ""
    path = get_source_visual(url)
    if not path:
        return None, ""
    try:
        return Image.open(path).convert("RGB"), visual_credit(url)
    except Exception:
        return None, ""


# ---------------------------------------------------------------------------
# Compositing helpers shared by carousel, story and reel renderers
# ---------------------------------------------------------------------------

def cover_fit(img: Image.Image, size: Tuple[int, int], focus_y: float = 0.5) -> Image.Image:
    """Scale to fill `size` and centre-crop (keeps aspect)."""
    tw, th = size
    w, h = img.size
    scale = max(tw / w, th / h)
    nw, nh = max(tw, int(round(w * scale))), max(th, int(round(h * scale)))
    im = img.resize((nw, nh), Image.Resampling.LANCZOS)
    x0 = (nw - tw) // 2
    y0 = int((nh - th) * focus_y)
    return im.crop((x0, y0, x0 + tw, y0 + th))


def contain_fit(img: Image.Image, max_size: Tuple[int, int]) -> Image.Image:
    """Scale to fit inside `max_size` (keeps aspect)."""
    mw, mh = max_size
    w, h = img.size
    scale = min(mw / w, mh / h)
    return img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)


def blurred_backdrop(img: Image.Image, size: Tuple[int, int], darken: float = 0.42,
                     blur: int = 36, tint: Optional[Tuple[int, int, int]] = None,
                     tint_alpha: float = 0.35) -> Image.Image:
    """Full-bleed blurred + darkened backdrop from a hero image."""
    small = cover_fit(img, (max(1, size[0] // 4), max(1, size[1] // 4)))
    small = small.filter(ImageFilter.GaussianBlur(radius=max(2, blur // 4)))
    bg = small.resize(size, Image.Resampling.BICUBIC)
    bg = ImageEnhance.Brightness(bg).enhance(darken)
    bg = ImageEnhance.Color(bg).enhance(0.85)
    if tint is not None:
        bg = Image.blend(bg, Image.new("RGB", size, tint), tint_alpha)
    return bg


def rounded_mask(size: Tuple[int, int], radius: int) -> Image.Image:
    from PIL import ImageDraw
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).rounded_rectangle([(0, 0), (size[0] - 1, size[1] - 1)], radius=radius, fill=255)
    return m


def paste_card(canvas: Image.Image, img: Image.Image, box: Tuple[int, int, int, int], radius: int = 22,
               outline: Optional[Tuple[int, int, int]] = None, outline_w: int = 3, fit: str = "cover") -> Tuple[int, int, int, int]:
    """Paste `img` as a sharp rounded card into `box`. Returns the box actually used."""
    from PIL import ImageDraw
    x0, y0, x1, y1 = box
    if fit == "contain":
        card = contain_fit(img, (x1 - x0, y1 - y0))
        cx0 = x0 + ((x1 - x0) - card.width) // 2
        cy0 = y0 + ((y1 - y0) - card.height) // 2
    else:
        card = cover_fit(img, (x1 - x0, y1 - y0))
        cx0, cy0 = x0, y0
    cw, ch = card.size
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle([(cx0 + 6, cy0 + 10), (cx0 + cw + 6, cy0 + ch + 10)], radius=radius, fill=(0, 0, 0))
    canvas.paste(card, (cx0, cy0), rounded_mask((cw, ch), radius))
    if outline is not None:
        d.rounded_rectangle([(cx0, cy0), (cx0 + cw - 1, cy0 + ch - 1)], radius=radius, outline=outline, width=outline_w)
    return cx0, cy0, cx0 + cw, cy0 + ch
