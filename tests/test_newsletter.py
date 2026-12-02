"""Weekly digest: only already-published, sourced posts; one item per story; no new claims."""

import json
import sqlite3
import time

from src import caption_writer, newsletter


def _db(tmp_path, rows):
    db = tmp_path / "h.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, source_url TEXT, headline TEXT, format_type TEXT, "
                  "hook_narration TEXT, body_narration TEXT, publish_status TEXT, post_payload TEXT, created_at TEXT)")
        for r in rows:
            c.execute("INSERT INTO posts (source_url, headline, format_type, hook_narration, body_narration, "
                      "publish_status, post_payload, created_at) VALUES (?,?,?,?,?,?,?,datetime('now'))", r)
    return str(db)


def test_digest_uses_only_live_sourced_posts(tmp_path):
    pay = lambda s: json.dumps({"curation": {"total": s}})
    db = _db(tmp_path, [
        ("https://openai.com/a", "A ships", "reel", "A shipped X. More text.", "Body A.", "published", pay(5)),
        ("https://openai.com/a", "A again", "post", "dup", "dup", "published", pay(9)),
        ("https://lab.example/b", "B ships", "post", "B hook.", "B body.", "partial", pay(8)),
        ("https://lab.example/c", "C draft", "reel", "c", "c", "simulated", pay(1)),
        ("https://lab.example/d", "D blocked", "reel", "d", "d", "blocked", pay(1)),
        ("http://insecure.example/e", "E", "reel", "e", "e", "published", pay(1)),
    ])
    items = newsletter.collect(db_path=db)
    assert [i["url"] for i in items] == ["https://openai.com/a", "https://lab.example/b"]
    assert len(newsletter.collect(db_path=db, include_simulated=True)) == 3


def test_build_writes_files_with_sources(tmp_path):
    db = _db(tmp_path, [("https://openai.com/a", "A ships", "reel", "A shipped X.", "Body.", "published", "{}")])
    res = newsletter.build_weekly(out_dir=tmp_path / "out", db_path=db)
    md = open(res["markdown"]).read()
    assert res["status"] == "ok" and "Source: https://openai.com/a" in md and "Made with AI tools" in md
    assert "<h2>1. A ships</h2>" in open(res["html"]).read()
    (tmp_path / "empty").mkdir()
    assert newsletter.build_weekly(out_dir=tmp_path / "o2", db_path=_db(tmp_path / "empty", []))["status"] == "empty"


def test_first_comment_gets_newsletter_line_only_when_configured(monkeypatch):
    monkeypatch.delenv("NEWSLETTER_URL", raising=False)
    assert caption_writer._newsletter_line() == ""
    monkeypatch.setenv("NEWSLETTER_URL", "https://brand.beehiiv.com")
    assert "/links" in caption_writer._newsletter_line()
