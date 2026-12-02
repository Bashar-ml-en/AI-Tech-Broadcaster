"""
Weekly newsletter digest (Beehiiv-ready) built only from posts that already went out.

Like the daily Story brief, it adds no new claims: every item is a post that passed
fact-grounding and the quality gate, with its official source link. Output is a
Markdown file and an HTML file to paste into Beehiiv; optionally a short notice goes
to the admin's PRIVATE Telegram chat (never the channel).
"""

from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.brand_kit import brand_name, links_url

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "storage" / "newsletter"
LIVE = ("published", "partial")


def _db() -> str:
    return os.getenv("DATABASE_PATH", str(ROOT / "storage" / "published_history.db"))


def _first_sentence(text: str, words: int = 40) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    w = first.split()
    return first if len(w) <= words else " ".join(w[:words]).rstrip(",;:") + "…"


def collect(days: int = 7, now: Optional[float] = None, include_simulated: bool = False,
            db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    """One item per source story published in the window, strongest first."""
    now = now or time.time()
    since = datetime.fromtimestamp(now - days * 86400, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    statuses = LIVE + (("simulated",) if include_simulated else ())
    try:
        with sqlite3.connect(db_path or _db()) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id, source_url, headline, format_type, hook_narration, body_narration, publish_status, "
                "post_payload, created_at FROM posts WHERE created_at >= ? AND format_type IN ('reel','post') "
                "ORDER BY id DESC", (since,)).fetchall()
    except sqlite3.Error:
        return []
    items: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        if (r["publish_status"] or "") not in statuses:
            continue
        url = (r["source_url"] or "").split("#")[0]
        if not url.startswith("https://") or url in items:
            continue
        try:
            score = float(((json.loads(r["post_payload"] or "{}").get("curation") or {}).get("total")) or 0)
        except (TypeError, ValueError):
            score = 0.0
        items[url] = {"title": r["headline"], "summary": _first_sentence(r["hook_narration"] or r["body_narration"]),
                      "detail": _first_sentence(r["body_narration"], 45), "url": url, "score": score,
                      "date": (r["created_at"] or "")[:10]}
    return sorted(items.values(), key=lambda x: x["score"], reverse=True)


def render(items: List[Dict[str, Any]], now: Optional[float] = None) -> Dict[str, str]:
    now = now or time.time()
    end = datetime.fromtimestamp(now, tz=timezone.utc)
    start = end - timedelta(days=7)
    name = brand_name()
    title = f"{name} weekly: {len(items)} AI update{'s' if len(items) != 1 else ''} for builders"
    period = f"{start:%d %b} – {end:%d %b %Y}"
    md = [f"# {title}", "", f"_{period}. Every item links to its official source._", ""]
    h = [f"<h1>{html.escape(title)}</h1>", f"<p><em>{html.escape(period)}. Every item links to its official source.</em></p>"]
    for i, it in enumerate(items, 1):
        md += [f"## {i}. {it['title']}", "", it["summary"], ""]
        if it["detail"] and it["detail"] != it["summary"]:
            md += [it["detail"], ""]
        md += [f"Source: {it['url']}", ""]
        h += [f"<h2>{i}. {html.escape(it['title'])}</h2>", f"<p>{html.escape(it['summary'])}</p>"]
        if it["detail"] and it["detail"] != it["summary"]:
            h.append(f"<p>{html.escape(it['detail'])}</p>")
        h.append(f'<p><a href="{html.escape(it["url"], quote=True)}">Read the source</a></p>')
    footer = (f"Made with AI tools from official sources. Follow {name} everywhere: {links_url()}")
    md += ["---", footer]
    h += ["<hr>", f"<p>{html.escape(footer)}</p>"]
    return {"title": title, "markdown": "\n".join(md), "html": "\n".join(h)}


def build_weekly(now: Optional[float] = None, include_simulated: bool = False, out_dir: Path = OUT_DIR,
                 notify: bool = False, db_path: Optional[str] = None) -> Dict[str, Any]:
    items = collect(7, now, include_simulated, db_path)
    if not items:
        return {"status": "empty", "items": 0}
    doc = render(items[: int(os.getenv("NEWSLETTER_MAX_ITEMS", "8"))], now)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromtimestamp(now or time.time(), tz=timezone.utc).strftime("%Y-%m-%d")
    md_path, html_path = out_dir / f"digest-{stamp}.md", out_dir / f"digest-{stamp}.html"
    md_path.write_text(doc["markdown"], encoding="utf-8")
    html_path.write_text(doc["html"], encoding="utf-8")
    out = {"status": "ok", "items": len(items), "title": doc["title"], "markdown": str(md_path), "html": str(html_path)}
    if notify:
        from src import kpi
        out["telegram"] = kpi._send_telegram(  # private admin chat only; refuses channels and groups
            f"📰 Weekly newsletter draft ready: {doc['title']}\nPaste {html_path.name} into Beehiiv.")
    return out
