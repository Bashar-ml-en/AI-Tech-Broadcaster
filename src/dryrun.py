"""
Dry-run studio: run the REAL content cycle on one real official story, publish nothing,
and produce a review folder with every asset, caption and quality decision.

Safety: `launch()` starts the cycle in a child process whose environment forces
PUBLISH_MODE=simulate, the Telegram mirror off, cloud sync off, and throwaway copies of
every database. load_dotenv never overrides variables that are already set, so
config/.env cannot switch any of that back on. The child also refuses to start unless
the kill switch reports simulate, and the run fails if any result says "live".

It does call Gemini (about 6-8 calls per format, counted in the daily budget) and
reads the official news sources.
"""

from __future__ import annotations

import html
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
RUNS_DIR = ROOT / "storage" / "dryruns"
FORMATS = ("reel", "post", "story")


# ---------------------------------------------------------------- parent side
def child_env(run_dir: Path, base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = dict(base if base is not None else os.environ)
    work = run_dir / "_work"
    work.mkdir(parents=True, exist_ok=True)
    real_db = ROOT / "storage" / "published_history.db"
    db = work / "history.db"
    if real_db.exists():
        shutil.copy2(real_db, db)
    seen = ROOT / "storage" / "source_seen.db"
    if seen.exists():
        shutil.copy2(seen, work / "source_seen.db")
    env.update({
        "PUBLISH_MODE": "simulate",
        "TELEGRAM_MIRROR": "false",
        "CLOUD_SYNC_DISABLED": "true",
        "DATABASE_PATH": str(db),
        "SOURCE_SEEN_DB": str(work / "source_seen.db"),
        "EXPERIMENT_DB_PATH": str(work / "experiments.db"),
        "EXPERIMENT_POLICY_PATH": str(work / "experiment_policy.json"),
        "BRAIN_PLAN_PATH": str(work / "brain_plan.json"),
        "TIKTOK_COOLDOWN_PATH": str(work / "tiktok_cooldown.json"),
        "YOUTUBE_COOLDOWN_PATH": str(work / "youtube_cooldown.json"),
        "STORY_BRIEF_INCLUDE_SIMULATED": "true",
        "STORY_BRIEF_MIN_ITEMS": "1",
        "DRYRUN_DIR": str(run_dir),
    })
    return env


def launch(fmt: str = "all", url: Optional[str] = None, runs_dir: Path = RUNS_DIR) -> Dict[str, Any]:
    fmts = list(FORMATS) if fmt == "all" else [fmt]
    if any(f not in FORMATS for f in fmts):
        raise ValueError(f"format must be one of {FORMATS} or 'all'")
    run_id = time.strftime("%Y%m%d-%H%M%S")
    run_dir = runs_dir / run_id
    env = child_env(run_dir)
    cmd = [sys.executable, "-m", "src.dryrun", "--child", ",".join(fmts)] + (["--url", url] if url else [])
    proc = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=3600)
    (run_dir / "log.txt").write_text(proc.stdout[-200000:] + "\n--- stderr ---\n" + proc.stderr[-200000:])
    summary_path = run_dir / "summary.json"
    if not summary_path.exists():
        return {"ok": False, "run_dir": str(run_dir), "error": f"child exited {proc.returncode}; see log.txt"}
    summary = json.loads(summary_path.read_text())
    shutil.rmtree(run_dir / "_work", ignore_errors=True)
    return summary


def latest_passes(runs_dir: Path = RUNS_DIR, max_age_days: float = 7.0) -> Dict[str, Optional[str]]:
    """Most recent passing run id per format within max_age_days (for the validator)."""
    out: Dict[str, Optional[str]] = {f: None for f in FORMATS}
    if not runs_dir.exists():
        return out
    cutoff = time.time() - max_age_days * 86400
    for ok in sorted(runs_dir.glob("*/dryrun_ok.json"), reverse=True):
        if ok.stat().st_mtime < cutoff:
            continue
        try:
            passed = json.loads(ok.read_text()).get("passed_formats", [])
        except (OSError, ValueError):
            continue
        for f in passed:
            if f in out and out[f] is None:
                out[f] = ok.parent.name
    return out


# ----------------------------------------------------------------- child side
def _pick_candidate(url: Optional[str]) -> List[Dict[str, Any]]:
    from src import source_engine
    signals = source_engine.harvest(max_age_hours=float(os.getenv("DRYRUN_MAX_AGE_HOURS", "72"))).signals
    if url:
        match = [s for s in signals if s.get("url", "").rstrip("/") == url.rstrip("/")]
        if not match:
            raise SystemExit(f"{url} is not among the fresh official-source signals; pick one from `manage.py sources`")
        return match[:1]
    if not signals:
        raise SystemExit("no fresh official-source signals right now")
    return signals[:3]


def _rows_after(db: str, last_id: int) -> List[Dict[str, Any]]:
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute("SELECT * FROM posts WHERE id > ? ORDER BY id", (last_id,))]


def _max_id(db: str) -> int:
    try:
        with sqlite3.connect(db) as conn:
            return int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM posts").fetchone()[0])
    except sqlite3.Error:
        return 0


def _collect_media(paths: List[str], dest: Path) -> List[str]:
    dest.mkdir(parents=True, exist_ok=True)
    out = []
    for p in paths:
        src = Path(str(p))
        if src.is_file():
            shutil.copy2(src, dest / src.name)
            out.append(f"{dest.name}/{src.name}")
    return out


def evaluate(fmt: str, res: Optional[Dict[str, Any]], row: Optional[Dict[str, Any]], media: List[str]) -> Dict[str, Any]:
    """Pass/fail rules for one format. A dry run passes only if a reviewer could approve it."""
    problems: List[str] = []
    res = res or {}
    status = res.get("status")
    if status not in ("success",) and not (fmt == "story" and res.get("post_id")):
        problems.append(f"cycle status {status!r}: {res.get('message') or res.get('error') or res.get('reason') or ''}".strip())
    if not media:
        problems.append("no media was produced")
    results = []
    if row:
        try:
            results = json.loads(row.get("publish_results_json") or "[]")
        except ValueError:
            results = []
    disp = (res.get("dispatch_result") or {}).get("results") or results
    if any((r or {}).get("mode") == "live" for r in disp):
        problems.append("SAFETY: a platform result says live")
    if res.get("overall") == "blocked" or (res.get("dispatch_result") or {}).get("overall") == "blocked":
        problems.append("quality gate blocked it")
    if row and (row.get("publish_status") == "blocked"):
        problems.append(f"quality gate blocked it: {row.get('last_error')}")
    captions = {}
    if row:
        try:
            captions = json.loads(row.get("captions_json") or "{}")
        except ValueError:
            captions = {}
    if row and not captions:
        problems.append("no captions")
    return {"format": fmt, "passed": not problems, "problems": problems}


def _render_index(run_dir: Path, items: List[Dict[str, Any]]) -> None:
    def esc(x: Any) -> str:
        return html.escape(str(x if x is not None else ""))

    cards = []
    for it in items:
        row = it.get("row") or {}
        payload = {}
        try:
            payload = json.loads(row.get("post_payload") or "{}")
        except ValueError:
            pass
        captions = {}
        try:
            captions = json.loads(row.get("captions_json") or "{}")
        except ValueError:
            pass
        media_html = []
        for m in it["media"]:
            if m.lower().endswith(".mp4"):
                media_html.append(f'<video src="{esc(m)}" controls preload="metadata"></video>')
            else:
                media_html.append(f'<img src="{esc(m)}" loading="lazy" alt="">')
        hooks = (payload.get("hook_variants") or (payload.get("brief") or {}).get("hook_variants")
                 or (payload.get("script") or {}).get("hook_variants") or [])
        hook_rows = "".join(
            f"<tr><td>{esc(h.get('pattern'))}</td><td>{esc(h.get('score', ''))}</td><td>{esc(h.get('text'))}</td>"
            f"<td>{esc('; '.join(h.get('problems', [])))}</td></tr>" for h in hooks if isinstance(h, dict))
        cap_rows = "".join(f"<tr><th>{esc(k)}</th><td><pre>{esc(v)}</pre></td></tr>"
                           for k, v in captions.items() if isinstance(v, str))
        verdict = it["verdict"]
        badge = "pass" if verdict["passed"] else "fail"
        probs = "".join(f"<li>{esc(p)}</li>" for p in verdict["problems"])
        cards.append(f"""
<section class="card">
  <h2>{esc(it['format'].upper())} <span class="badge {badge}">{'PASS' if verdict['passed'] else 'FAIL'}</span></h2>
  <p class="headline">{esc(row.get('headline'))}</p>
  <p class="src">Source: <a href="{esc(row.get('source_url'))}">{esc(row.get('source_url'))}</a></p>
  {'<ul class="problems">' + probs + '</ul>' if probs else ''}
  <div class="media">{''.join(media_html)}</div>
  <h3>Hook</h3><p class="hook">{esc(row.get('hook_narration'))}</p>
  {'<h3>Hook candidates</h3><table><tr><th>Pattern</th><th>Score</th><th>Text</th><th>Rejected for</th></tr>' + hook_rows + '</table>' if hook_rows else ''}
  <h3>Captions per platform</h3><table>{cap_rows}</table>
</section>""")
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Dry run {esc(run_dir.name)}</title>
<style>
body{{font:15px/1.5 system-ui,sans-serif;margin:0;padding:24px;background:#f6f6f4;color:#1d1d1b}}
h1{{font-size:22px;margin:0 0 4px}} .sub{{color:#666;margin:0 0 24px}}
.card{{background:#fff;border:1px solid #e3e3df;border-radius:10px;padding:20px;margin:0 0 24px}}
.badge{{font-size:12px;padding:2px 8px;border-radius:99px;vertical-align:middle}}
.pass{{background:#e3f4e8;color:#14612d}} .fail{{background:#fbe5e3;color:#8c1d14}}
.media{{display:flex;gap:10px;overflow-x:auto;padding:8px 0}}
.media img,.media video{{height:360px;border-radius:6px;border:1px solid #ddd}}
table{{border-collapse:collapse;width:100%;font-size:13px}} td,th{{border-top:1px solid #eee;padding:6px;text-align:left;vertical-align:top}}
pre{{white-space:pre-wrap;margin:0;font:inherit}} .headline{{font-weight:600;font-size:17px}} .src{{color:#555}}
.problems{{color:#8c1d14}} .hook{{font-size:16px}}
</style></head><body>
<h1>Dry run {esc(run_dir.name)}</h1>
<p class="sub">Nothing was published. PUBLISH_MODE was forced to simulate; databases were throwaway copies.</p>
{''.join(cards)}
</body></html>"""
    (run_dir / "index.html").write_text(page, encoding="utf-8")


def child_main(fmts: List[str], url: Optional[str]) -> int:
    from src.publish_types import live_publishing_allowed
    if live_publishing_allowed() or os.getenv("CLOUD_SYNC_DISABLED") != "true":
        print("REFUSING: dry run must run with PUBLISH_MODE=simulate and cloud sync off", file=sys.stderr)
        return 2
    run_dir = Path(os.environ["DRYRUN_DIR"])
    db = os.environ["DATABASE_PATH"]
    from src import pipeline

    items: List[Dict[str, Any]] = []
    candidates = _pick_candidate(url)
    for fmt in fmts:
        before = _max_id(db)
        try:
            if fmt == "story":
                from src import story_brief
                res = story_brief.run_daily_brief()
            else:
                res = pipeline.execute_broadcast_cycle(fmt, candidates_override=candidates)
        except Exception as exc:  # noqa: BLE001 - record the failure in the report
            res = {"status": "error", "message": f"{type(exc).__name__}: {exc}"[:300]}
        rows = _rows_after(db, before)
        row = rows[-1] if rows else None
        paths = list((res or {}).get("media") or [])
        if row:
            try:
                payload = json.loads(row.get("post_payload") or "{}")
                paths += [p for p in (payload.get("frames") or []) if p not in paths]
            except ValueError:
                pass
            for key in ("media_url",):
                name = Path(str(row.get(key) or "")).name
                staged = ROOT / "storage" / "staging" / name
                if name and staged.is_file() and str(staged) not in paths:
                    paths.append(str(staged))
        media = _collect_media(paths, run_dir / f"media_{fmt}")
        verdict = evaluate(fmt, res, row, media)
        items.append({"format": fmt, "row": row, "media": media, "verdict": verdict,
                      "result_status": (res or {}).get("status")})

    _render_index(run_dir, items)
    passed = [i["format"] for i in items if i["verdict"]["passed"]]
    summary = {"ok": len(passed) == len(items), "run_dir": str(run_dir), "index": str(run_dir / "index.html"),
               "formats": {i["format"]: i["verdict"] for i in items}, "passed_formats": passed}
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    if passed:
        (run_dir / "dryrun_ok.json").write_text(json.dumps({"passed_formats": passed, "at": time.time()}))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--child", required=True)
    ap.add_argument("--url")
    a = ap.parse_args()
    sys.exit(child_main(a.child.split(","), a.url))
