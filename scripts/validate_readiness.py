#!/usr/bin/env python3
"""
Readiness validator: checks what is really in place before the agents run.

It only READS. By default it makes no network calls at all; --online adds
read-only checks (the live site, the R2 public URL, platform token pings).
It never prints secret values, only whether they are set.

    .venv/bin/python scripts/validate_readiness.py            # offline
    .venv/bin/python scripts/validate_readiness.py --online   # + read-only network checks
    .venv/bin/python scripts/validate_readiness.py --json     # machine-readable

Exit code: 1 when any SAFETY check fails, otherwise 0.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, WARN, FAIL, INFO = "PASS", "WARN", "FAIL", "INFO"
AREAS = ["safety", "engine", "prep", "accounts", "growth", "income", "delivery"]
# Areas that must have no FAIL before any account is connected.
GATE_AREAS = ("safety", "engine", "prep")
LIVE_SITE = "https://ai-tech-broadcaster.vercel.app"
KNOWN_PLATFORMS = {"facebook", "instagram", "threads", "tiktok", "x", "youtube"}


@dataclass
class Check:
    area: str
    name: str
    status: str
    detail: str
    fix: str = ""


def read_env(path: Path) -> Dict[str, str]:
    """Parse KEY=VALUE lines. Later duplicates win (python-dotenv behaviour); duplicates are recorded."""
    env: Dict[str, str] = {}
    dupes: List[str] = []
    if not path.exists():
        return env
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s*(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=\s*(.*)$", line)
        if not m:
            continue
        key, val = m.group(1), m.group(2).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            val = val[1:-1]
        else:
            val = val.split(" #", 1)[0].strip()
        if key in env:
            dupes.append(key)
        env[key] = val
    env["__DUPLICATES__"] = ",".join(sorted(set(dupes)))
    return env


def is_set(env: Dict[str, str], key: str, min_len: int = 1) -> bool:
    v = env.get(key, "")
    return len(v) >= min_len and not any(p in v.upper() for p in ("YOUR_", "EXAMPLE", "CHANGEME", "PLACEHOLDER"))


# --------------------------------------------------------------------- safety
def safety_checks(env: Dict[str, str], root: Path) -> List[Check]:
    out: List[Check] = []
    mode = env.get("PUBLISH_MODE", "").strip().lower()
    if mode in ("", "simulate"):
        out.append(Check("safety", "Publish mode", PASS, f"PUBLISH_MODE={mode or 'unset'}: nothing is posted for real"))
    elif mode in ("live", "auto"):
        out.append(Check("safety", "Publish mode", WARN, f"PUBLISH_MODE={mode}: real posting is ON",
                         "Use simulate until accounts and a dry run are verified"))
    else:
        out.append(Check("safety", "Publish mode", FAIL, f"PUBLISH_MODE={mode!r} is not a known mode",
                         "Set exactly simulate, auto or live (some publishers treat typos as live)"))

    if env.get("TELEGRAM_MIRROR", "").lower() in ("1", "true", "yes") and mode in ("live", "auto"):
        out.append(Check("safety", "Telegram mirror", WARN, "Mirror is on and publishing is live: every post also goes to the channel",
                         "Set TELEGRAM_MIRROR=false unless that is intended"))

    admins = [a.strip() for a in env.get("TELEGRAM_ADMIN_IDS", "").split(",") if a.strip()]
    if admins and all(re.fullmatch(r"\d+", a) for a in admins):
        out.append(Check("safety", "Telegram admin", PASS, f"{len(admins)} private admin id(s) set"))
    else:
        out.append(Check("safety", "Telegram admin", FAIL, "TELEGRAM_ADMIN_IDS missing or not a private user id",
                         "Set it to your own numeric Telegram user id (alerts, approvals and buttons need it)"))

    secret = env.get("TELEGRAM_WEBHOOK_SECRET", "")
    if len(secret) >= 32:
        out.append(Check("safety", "Webhook secret", WARN, "Set locally; cannot verify it was rotated or that Vercel has the same value",
                         "Generate a new one, save it in config/.env AND Vercel, then re-register the webhook"))
    else:
        out.append(Check("safety", "Webhook secret", FAIL, "TELEGRAM_WEBHOOK_SECRET missing or shorter than 32 chars",
                         "openssl rand -hex 32"))

    tracked = _git(root, "ls-files", "config/.env")
    out.append(Check("safety", "Secrets not in git", PASS if not tracked else FAIL,
                     "config/.env is not tracked" if not tracked else "config/.env is tracked by git!",
                     "" if not tracked else "git rm --cached config/.env and rotate every key in it"))

    enabled = [p.strip().lower() for p in env.get("ENABLED_PLATFORMS", "").split(",") if p.strip()]
    if "linkedin" in enabled or any(k.startswith("LINKEDIN") for k in env):
        out.append(Check("safety", "LinkedIn excluded", FAIL, "LinkedIn is enabled or has keys", "Remove it (your rule)"))
    else:
        out.append(Check("safety", "LinkedIn excluded", PASS, "No LinkedIn platform or keys"))

    if (root / "tests" / "_netguard" / "sitecustomize.py").exists():
        out.append(Check("safety", "Test network block", PASS, "Tests cannot reach real accounts"))
    else:
        out.append(Check("safety", "Test network block", FAIL, "tests/_netguard is missing", "Restore it before running tests"))

    try:
        import inspect
        from src import platform_registry
        guarded = "live_publishing_allowed" in inspect.getsource(platform_registry.PlatformAdapter.publish)
    except Exception:  # noqa: BLE001
        guarded = False
    out.append(Check("safety", "Kill switch", PASS if guarded else FAIL,
                     "Every platform publish goes through the PUBLISH_MODE kill switch" if guarded
                     else "Platform registry is missing the kill switch", "" if guarded else "Restore it before anything runs"))

    if env.get("__DUPLICATES__"):
        out.append(Check("safety", "Duplicate .env keys", WARN, f"Set twice (last one wins): {env['__DUPLICATES__']}",
                         "Keep one line per key"))
    return out


# --------------------------------------------------------------------- engine
def _model_pool_check(env: Dict[str, str]) -> Check:
    """Free quota is per model: show both pools and which models are out for today."""
    from src import llm_client

    def pool(name: str, default) -> List[str]:
        return [m.strip() for m in (env.get(name) or "").split(",") if m.strip()] or list(default)

    writer = llm_client._dedup([(env.get("DIRECTOR_MODEL") or "").strip()]
                               + pool("LLM_WRITER_MODELS", llm_client.WRITER_MODELS))
    judge = llm_client._dedup(pool("LLM_JUDGE_MODELS", llm_client.JUDGE_MODELS))
    blocked = llm_client.blocked_models()
    def show(models: List[str]) -> str:
        return ", ".join(f"{m} ({'out: ' + blocked[m]['reason'] if m in blocked else 'ok'})" for m in models)
    free_w = [m for m in writer if m not in blocked]
    free_j = [m for m in judge if m not in blocked]
    detail = f"writer: {show(writer)} | judge: {show(judge)}"
    if not free_w or not free_j:
        return Check("engine", "AI model pool", FAIL, "every model in a pool is out of quota today. " + detail,
                     "Wait for the reset (midnight Pacific) or enable Gemini billing")
    return Check("engine", "AI model pool", PASS if len(free_w) > 1 and len(free_j) > 1 else WARN,
                 f"{len(free_w)} writer / {len(free_j)} judge models free today. " + detail,
                 "" if len(free_w) > 1 else "Only one writer model left today")


def engine_checks(env: Dict[str, str], root: Path) -> List[Check]:
    out: List[Check] = []
    if is_set(env, "GEMINI_API_KEY", 20):
        out.append(Check("engine", "Gemini key", PASS, f"Set; model {env.get('DIRECTOR_MODEL') or 'default'}"))
        out.append(_model_pool_check(env))
    else:
        out.append(Check("engine", "Gemini key", FAIL, "GEMINI_API_KEY missing: nothing can be written (fails closed)",
                         "Add the key to config/.env"))
    try:
        from src import llm_client
        limit = int(env.get("LLM_DAILY_CALL_LIMIT", "150") or 150)
        out.append(Check("engine", "AI call budget", PASS if limit else WARN,
                         f"cap {limit or 'OFF'} calls/day; {llm_client.calls_today()} used today",
                         "" if limit else "Set LLM_DAILY_CALL_LIMIT so a bug cannot run up the bill"))
    except Exception:  # noqa: BLE001
        pass
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        try:
            import imageio_ffmpeg
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:  # noqa: BLE001
            ffmpeg = None
    out.append(Check("engine", "Video encoder", PASS if ffmpeg else FAIL,
                     "ffmpeg available" if ffmpeg else "No ffmpeg: reels cannot be rendered",
                     "" if ffmpeg else "pip install imageio-ffmpeg or brew install ffmpeg"))

    try:
        from src.source_engine import SOURCES
        out.append(Check("engine", "News sources", PASS if len(SOURCES) >= 20 else WARN, f"{len(SOURCES)} official sources"))
    except Exception as exc:  # noqa: BLE001
        out.append(Check("engine", "News sources", FAIL, f"source engine failed to load: {str(exc)[:80]}"))

    r2_keys = ("CLOUDFLARE_R2_ACCOUNT_ID", "CLOUDFLARE_R2_ACCESS_KEY_ID", "CLOUDFLARE_R2_SECRET_ACCESS_KEY")
    public = env.get("CLOUDFLARE_R2_PUBLIC_URL", "").rstrip("/")
    if not all(is_set(env, k) for k in r2_keys):
        out.append(Check("engine", "Media hosting (R2)", FAIL, "R2 keys missing: Instagram/Threads/YouTube cannot fetch media",
                         "Create an R2 bucket + API token and fill the CLOUDFLARE_R2_* keys"))
    elif not public or "vercel.app" in public:
        out.append(Check("engine", "Media hosting (R2)", FAIL,
                         f"CLOUDFLARE_R2_PUBLIC_URL is {'unset' if not public else 'the Vercel site'}, not the bucket",
                         "Enable the bucket's public r2.dev URL (or a custom domain) and put that URL here"))
    else:
        out.append(Check("engine", "Media hosting (R2)", INFO, "Keys and public URL set; run --online to test them"))
    return out


# ------------------------------------------------------------------- accounts
def account_checks(env: Dict[str, str], online: bool, root: Path) -> List[Check]:
    out: List[Check] = []
    enabled = [p.strip().lower() for p in env.get("ENABLED_PLATFORMS", "facebook,instagram,threads,tiktok").split(",") if p.strip()]
    unknown = [p for p in enabled if p not in KNOWN_PLATFORMS]
    if unknown:
        out.append(Check("accounts", "Enabled platforms", FAIL, f"Unknown names: {unknown}", "Fix ENABLED_PLATFORMS"))
    try:
        from src.platform_connect import check_all
        results = check_all(env_path=root / "config" / ".env", live_ping=online)
    except Exception as exc:  # noqa: BLE001
        return out + [Check("accounts", "Account checks", FAIL, f"could not run: {str(exc)[:100]}")]

    needs = {
        "facebook": "Brand Page + Meta app; META_PAGE_ID and a long-lived META_PAGE_ACCESS_TOKEN",
        "instagram": "IG professional account linked to the Page; META_INSTAGRAM_ACCOUNT_ID (+ R2 media hosting)",
        "threads": "Threads profile + Threads API use case; THREADS_ACCESS_TOKEN",
        "tiktok": "Re-authorize with manage.py tiktok-auth; app audit for public posting (else private/inbox drafts)",
        "x": "X account + developer app with write access; X_* keys",
        "youtube": "YouTube channel + Google OAuth client; manage.py youtube-auth",
    }
    composio_ig = bool(env.get("COMPOSIO_API_KEY") and (env.get("COMPOSIO_USER_ID") or env.get("COMPOSIO_INSTAGRAM_ACCOUNT")))
    for name in sorted(KNOWN_PLATFORMS):
        r = results.get(name) or {}
        on = name in enabled
        label = f"{name.capitalize()}{'' if on else ' (not enabled)'}"
        if name == "instagram" and composio_ig:
            out.append(_composio_instagram_check(env, online, label))
            continue
        st = r.get("status", "unconfigured")
        if r.get("configured") and (r.get("valid") or not online):
            status = PASS if online else INFO
            detail = f"token set{', verified online' if online else '; run --online to verify'}"
            if name == "tiktok":
                method = env.get("TIKTOK_PUBLISH_METHOD", "").lower()
                status, detail = WARN, f"token set; method={method or 'auto'}. Unaudited apps post privately or as inbox drafts"
            if name in ("facebook", "instagram", "threads", "tiktok", "x", "youtube"):
                detail += ". Must be the brand account"
            out.append(Check("accounts", label, status, detail))
        elif r.get("configured"):
            out.append(Check("accounts", label, FAIL, f"token set but rejected ({st}): {str(r.get('note', ''))[:90]}", needs[name]))
        else:
            out.append(Check("accounts", label, FAIL if on else WARN, "not connected", needs[name]))

    return out


def _composio_instagram_check(env: Dict[str, str], online: bool, label: str) -> Check:
    if not online:
        return Check("accounts", label, INFO, "connected through Composio; run --online to verify")
    import os
    keys = ("COMPOSIO_API_KEY", "COMPOSIO_USER_ID", "COMPOSIO_INSTAGRAM_ACCOUNT")
    saved = {k: os.environ.get(k) for k in keys}
    try:
        for k in keys:
            if env.get(k):
                os.environ[k] = env[k]
        from src import publisher_composio
        snap = publisher_composio.fetch_account_snapshot()
        return Check("accounts", label, PASS, f"@{snap.get('username')} via Composio, {snap.get('followers')} followers")
    except Exception as exc:  # noqa: BLE001
        return Check("accounts", label, FAIL, f"Composio connection failed: {str(exc)[:120]}",
                     "Check COMPOSIO_API_KEY / COMPOSIO_USER_ID belong to the account holding the Instagram connection")
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# --------------------------------------------------------------------- growth
def growth_checks(env: Dict[str, str], root: Path) -> List[Check]:
    out: List[Check] = []
    db = root / env.get("DATABASE_PATH", "storage/published_history.db")
    if not db.exists():
        db = root / "storage" / "published_history.db"
    metrics = live7 = live_all = 0
    try:
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
            metrics = conn.execute("SELECT COUNT(*) FROM post_metrics").fetchone()[0]
            live_all = conn.execute("SELECT COUNT(*) FROM posts WHERE publish_status IN ('published','partial')").fetchone()[0]
            live7 = conn.execute("SELECT COUNT(*) FROM posts WHERE publish_status IN ('published','partial') "
                                 "AND created_at >= datetime('now','-7 days')").fetchone()[0]
    except sqlite3.Error as exc:
        out.append(Check("growth", "History database", FAIL, f"unreadable: {exc}"))
        return out
    out.append(Check("growth", "Real performance data", PASS if metrics else FAIL,
                     f"{metrics} metric snapshots" if metrics else "0 metric snapshots: the learning loop has nothing to learn from",
                     "" if metrics else "Connect accounts with insights scopes; the 6-hourly insights job then fills post_metrics"))
    out.append(Check("growth", "Posting cadence (7 days)", PASS if live7 >= 7 else WARN,
                     f"{live7} live posts in the last 7 days ({live_all} ever, mostly Telegram)"))
    goals = root / "config" / "goals.json"
    out.append(Check("growth", "Goals", PASS if goals.exists() else FAIL,
                     "config/goals.json sets weekly views/engagement targets" if goals.exists() else "config/goals.json missing"))
    out.append(Check("growth", "Comment replies", INFO,
                     "Reply drafts go to you on Telegram for approval; needs TELEGRAM_ADMIN_IDS and platform read scopes"))
    return out


# ----------------------------------------------------------------------- prep
def prep_checks(env: Dict[str, str], online: bool, root: Path, r2_probe: bool = False,
                fetch: Optional[Callable[[str, str], int]] = None) -> List[Check]:
    """Everything that must exist before the first new account is connected."""
    out: List[Check] = []
    chan = env.get("TELEGRAM_CHANNEL_ID", "").strip()
    if not chan:
        out.append(Check("prep", "Telegram channel", FAIL, "TELEGRAM_CHANNEL_ID is not set",
                         "Set it to the brand channel (@Eraof_Ai)"))
    elif online:
        from src import telegram_setup as ts
        st = ts.channel_status(chan, env.get("TELEGRAM_BOT_TOKEN"))
        ok = st.get("ok") and st.get("bot_can_post")
        out.append(Check("prep", "Telegram channel", PASS if ok else FAIL,
                         f"{st.get('channel_title') or chan}: bot can post" if ok else str(st.get("error") or "bot is not an admin with posting rights"),
                         "" if ok else "Add the bot as channel admin with 'Post messages'"))
        wh = ts.webhook_info(env.get("TELEGRAM_BOT_TOKEN"))
        out.append(Check("prep", "Telegram buttons (polling)", PASS if wh.get("ok") and not wh.get("webhook_set") else FAIL,
                         "no webhook: the local scheduler receives buttons" if wh.get("ok") and not wh.get("webhook_set")
                         else f"webhook still set ({wh.get('url_host') or wh.get('error')})",
                         "" if wh.get("ok") and not wh.get("webhook_set") else "manage.py telegram-setup --delete-webhook"))
    else:
        out.append(Check("prep", "Telegram channel", INFO, f"{chan} set; run --online to check the bot can post"))

    try:
        from src import dryrun
        passes = dryrun.latest_passes(root / "storage" / "dryruns")
    except Exception:  # noqa: BLE001
        passes = {}
    for fmt in ("reel", "post", "story"):
        run = passes.get(fmt)
        out.append(Check("prep", f"Dry run: {fmt}", PASS if run else FAIL,
                         f"passed in run {run} (review its index.html)" if run else "no passing dry run in the last 7 days",
                         "" if run else f"manage.py dryrun --format {fmt}"))

    if r2_probe:
        from src import r2_storage
        res = r2_storage.probe_r2()
        ok = res.get("uploaded") and res.get("public_ok") and res.get("cleaned_up")
        out.append(Check("prep", "R2 upload + public URL", PASS if ok else FAIL,
                         "test image uploaded, served publicly, deleted" if ok else str(res.get("error") or res),
                         "" if ok else "Fix the R2 keys / public bucket URL"))

    kit = root / "storage" / "brand_kit"
    have_kit = (kit / "profiles.md").exists() and (kit / "avatar_1080.png").exists()
    out.append(Check("prep", "Brand kit", PASS if have_kit else FAIL,
                     "images + bios ready in storage/brand_kit" if have_kit else "not built", "" if have_kit else "manage.py brand-kit"))

    plist = Path.home() / "Library" / "LaunchAgents"
    old = (plist / "com.eraofai.broadcaster.plist").exists()
    out.append(Check("prep", "Service definition", WARN if old else PASS,
                     "old com.eraofai.broadcaster.plist still installed (runs the legacy pipeline)" if old
                     else "scripts/ai.tech.broadcaster.plist runs `manage.py run`",
                     "Remove ~/Library/LaunchAgents/com.eraofai.broadcaster.plist; use scripts/setup_daemon.sh install later" if old else ""))

    if online:
        get = fetch or _http_status
        for path in ("/privacy", "/terms", "/data-deletion", "/links"):
            code = get("GET", LIVE_SITE + path)
            out.append(Check("prep", f"Live page {path}", PASS if code == 200 else FAIL, f"GET {path} -> {code}",
                             "" if code == 200 else "Push to main so Vercel deploys the new pages"))
    return out


# --------------------------------------------------------------------- income
def income_checks(env: Dict[str, str], root: Path) -> List[Check]:
    out: List[Check] = []
    built = (root / "src" / "newsletter.py").exists() and (root / "src" / "public_pages.py").exists()
    out.append(Check("income", "Newsletter + link page (code)", PASS if built else FAIL,
                     "weekly digest builder and /links page exist" if built else "missing"))
    nl = env.get("NEWSLETTER_URL", "").startswith("https://") or env.get("NEWSLETTER_EMBED_URL", "").startswith("https://")
    out.append(Check("income", "Beehiiv publication", PASS if nl else FAIL,
                     "NEWSLETTER_URL set" if nl else "no Beehiiv URL yet",
                     "" if nl else "Create the Beehiiv publication; put its subscribe URL in NEWSLETTER_URL (Vercel + .env)"))
    email = bool(env.get("CONTACT_EMAIL", "").strip())
    out.append(Check("income", "Contact email", PASS if email else WARN,
                     "set (legal pages + sponsors)" if email else "CONTACT_EMAIL not set; legal pages fall back to 'message us'",
                     "" if email else "Add a brand email (also needed for the Meta/TikTok app reviews)"))
    for name, fix in (("Affiliate links", "Later: disclosed links for tools you cover (per-program approval)"),
                      ("Sponsorship / media kit", "Later: auto media kit from real KPIs once there is an audience")):
        out.append(Check("income", name, WARN, "not built yet (needs an audience first)", fix))
    return out


# ------------------------------------------------------------------- delivery
def delivery_checks(env: Dict[str, str], online: bool, root: Path, run_tests: bool,
                    fetch: Optional[Callable[[str, str], int]] = None) -> List[Check]:
    out: List[Check] = []
    dirty = [ln for ln in _git(root, "status", "--porcelain", "--", "src", "tests", "scripts", "config").splitlines()
             if ln and "config/.env" not in ln]
    out.append(Check("delivery", "Code committed", PASS if not dirty else WARN,
                     "No uncommitted code" if not dirty else f"{len(dirty)} uncommitted code file(s)",
                     "" if not dirty else "Commit, then push when ready"))
    if _git(root, "rev-parse", "--verify", "-q", "origin/main"):
        diff = _git(root, "diff", "--stat", "origin/main", "HEAD", "--", "src", "tests", "api")
        out.append(Check("delivery", "Live site has this code", PASS if not diff.strip() else WARN,
                         "origin/main matches the committed code" if not diff.strip() else "Committed code differs from origin/main",
                         "" if not diff.strip() else "Push to main (Vercel deploys main)"))
    launchd = subprocess.run(["launchctl", "list"], capture_output=True, text=True).stdout if shutil.which("launchctl") else ""
    out.append(Check("delivery", "Local scheduler", INFO,
                     "running (launchd)" if "eraofai" in launchd.lower() else "not running; start it only after the dry run passes"))

    if online:
        get = fetch or _http_status
        checks = [("GET", "/", 200, "Site loads"), ("GET", "/api/logs", 503, "Admin API locked")]
        for method, path, want, label in checks:
            code = get(method, LIVE_SITE + path)
            out.append(Check("delivery", label, PASS if code == want else FAIL, f"{method} {path} -> {code} (want {want})"))
        public = env.get("CLOUDFLARE_R2_PUBLIC_URL", "").rstrip("/")
        if public and "vercel.app" not in public:
            code = get("GET", public + "/")
            out.append(Check("engine", "R2 public URL reachable", PASS if code and code < 500 else FAIL,
                             f"GET public URL -> {code}"))
    if run_tests:
        res = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=root,
                             capture_output=True, text=True)
        tail = [ln for ln in res.stdout.splitlines() if " passed" in ln or " failed" in ln]
        out.append(Check("delivery", "Test suite", PASS if res.returncode == 0 else FAIL, tail[-1] if tail else "no summary"))
    return out


def _http_status(method: str, url: str) -> int:
    import httpx
    try:
        return httpx.request(method, url, timeout=60.0, follow_redirects=False).status_code
    except httpx.HTTPError:
        return 0


def _git(root: Path, *args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def run(root: Path = ROOT, online: bool = False, run_tests: bool = False,
        env: Optional[Dict[str, str]] = None, r2_probe: bool = False) -> List[Check]:
    env = env if env is not None else read_env(root / "config" / ".env")
    return (safety_checks(env, root) + engine_checks(env, root) + prep_checks(env, online, root, r2_probe)
            + account_checks(env, online, root)
            + growth_checks(env, root) + income_checks(env, root) + delivery_checks(env, online, root, run_tests))


def score(checks: List[Check]) -> Dict[str, str]:
    """Per-area 'passed/total' over PASS/WARN/FAIL checks (INFO is not scored)."""
    out = {}
    for area in AREAS:
        scored = [c for c in checks if c.area == area and c.status != INFO]
        if scored:
            out[area] = f"{sum(c.status == PASS for c in scored)}/{len(scored)}"
    return out


def gate(checks: List[Check]) -> List[Check]:
    """Blocking items before connecting accounts: every FAIL in the gate areas."""
    return [c for c in checks if c.area in GATE_AREAS and c.status == FAIL]


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--online", action="store_true", help="add read-only network checks")
    ap.add_argument("--tests", action="store_true", help="also run the test suite")
    ap.add_argument("--r2-probe", action="store_true", help="upload, check and delete a tiny test image on R2")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    checks = run(online=args.online, run_tests=args.tests, r2_probe=args.r2_probe)
    blockers = gate(checks)
    if args.json:
        print(json.dumps({"checks": [asdict(c) for c in checks], "score": score(checks),
                          "ready_to_connect_accounts": not blockers and args.online}, indent=2))
    else:
        icon = {PASS: "✅", WARN: "⚠️ ", FAIL: "❌", INFO: "ℹ️ "}
        for area in AREAS:
            rows = [c for c in checks if c.area == area]
            print(f"\n== {area.upper()} ({score(checks).get(area, '-')}) ==")
            for c in rows:
                print(f"{icon[c.status]} {c.name}: {c.detail}")
                if c.fix and c.status in (FAIL, WARN):
                    print(f"     → {c.fix}")
        print("\nScore (passed/scored): " + ", ".join(f"{k} {v}" for k, v in score(checks).items()))
        if not args.online:
            print("READY TO CONNECT ACCOUNTS: unknown (run with --online --r2-probe)")
        elif blockers:
            print(f"READY TO CONNECT ACCOUNTS: NO, {len(blockers)} blocking item(s): " + "; ".join(c.name for c in blockers))
        else:
            print("READY TO CONNECT ACCOUNTS: YES")
    return 1 if any(c.area == "safety" and c.status == FAIL for c in checks) else 0


if __name__ == "__main__":
    sys.exit(main())
